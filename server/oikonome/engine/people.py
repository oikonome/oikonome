"""The people of a household, whom its money is for (specs/person-attribution.md).

`household_members` holds them; Shared is not a row, it is the absence of
a person. Every write to the list goes through this module, under one
household lock, so the bounds (live people, names unique ignoring case and
spaces, one person per tax role) hold however many tabs write at once.
A person's request takes that lock through `lock_for_request`, which gives
up within a bound ("busy, try again") rather than waiting out a restore;
the restore and the workers take `_lock` and wait as long as it takes.
The locks are always taken in one order: storage, pairing, identity, this
lock, then rows, then the tenant_settings row (specs/person-attribution.md,
"Locks").

Nothing by person is shown, or written, until the household lists two
active people (`shown`, the one place that rule is written).

Errors are `PeopleError` with words a person can act on and the HTTP
status the door answers with.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import re
import uuid
from typing import NamedTuple

NAME_MAX = 40
LIVE_MAX = 24
TOTAL_MAX = 100
ROLES = ("primary", "spouse")
# The colours a new person is given in turn; any #rrggbb is accepted.
PALETTE = ("#5b8def", "#e0794a", "#4caf7d", "#b36bd6", "#d6a93a",
           "#3fb6c4", "#d65b7a", "#7a8a99")
# Labels that mean everyone in the household: the old owner labels spelled
# this way became Shared, not a person.
SHARED_WORDS = frozenset({"joint", "shared", "household", "family", "both",
                          "ours"})

_HEX = re.compile(r"^#[0-9a-f]{6}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# the household lock every write takes (pg_advisory_xact_lock's two-key
# form: this constant and the household's own hash)
_LOCK = 74210241


class PeopleError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# what a name may carry at its ends without showing: zero-width spaces
# and byte-order marks (a zero-width joiner inside an emoji stays)
_EDGE = "\u200b\ufeff"


def tidy_name(raw) -> str:
    """A name as stored: runs of whitespace one space, and whitespace and
    zero-width spaces trimmed from both ends, so two names that print
    alike are one name."""
    s = " ".join(str(raw or "").split())
    while s and (s[0] in _EDGE or s[-1] in _EDGE or s != s.strip()):
        s = s.strip().strip(_EDGE)
    return s


def fold(name) -> str:
    """What makes two names the same name: case and runs of spaces."""
    return tidy_name(name).lower()


def _name(raw) -> str:
    if raw is not None and not isinstance(raw, str):
        raise PeopleError("a name is text")
    if raw and _CONTROL.search(str(raw).replace("\n", " ")
                               .replace("\t", " ").replace("\r", " ")):
        raise PeopleError("a name cannot hold control characters")
    name = tidy_name(raw)
    if not name:
        raise PeopleError("a name is needed")
    if len(name) > NAME_MAX:
        raise PeopleError(f"a name is at most {NAME_MAX} characters")
    return name


def _colour(raw) -> str:
    c = str(raw or "").strip().lower()
    if not _HEX.match(c):
        raise PeopleError("a colour is written #rrggbb")
    return c


def parse_id(raw) -> uuid.UUID:
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        raise PeopleError("no such person", 404) from None


def _lock(conn) -> None:
    """The household's people lock, waited on as long as it takes: for the
    restore, the conversion of old labels and the workers. A person's
    request takes `lock_for_request` instead."""
    conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext("
                 "current_setting('app.tenant_id', true)))", (_LOCK,))


def lock_for_request(conn) -> None:
    """The people lock for a person's request, inside its transaction:
    waited on at most the request bound, then LockNotAvailable, which the
    app answers 409 "busy, try again" — so a door never pins a pooled
    connection for a restore's minutes."""
    from ..sync import reanchor
    with reanchor.bounded_lock_wait(conn):
        _lock(conn)


# the words a stale tab's by-person write is refused with
NOT_SHOWN = ("By person needs two people in the household — add a second "
             "person under Settings → Household.")


def shown(conn) -> bool:
    """Whether anything by person is shown: the household lists two or
    more active people. People, not logins — a person keeping the books
    alone turns it on by adding a second person, who needs no login."""
    return bool(conn.execute(
        "SELECT count(*) >= 2 AS on FROM household_members "
        "WHERE archived_at IS NULL").fetchone()["on"])


def require_shown(conn) -> None:
    """A by-person write's check, made after the people lock: below two
    active people it is refused with words (a tab left open while someone
    was archived)."""
    if not shown(conn):
        raise PeopleError(NOT_SHOWN, 409)


_COLS = "id, name, colour, sort, archived_at"


def _row(r) -> dict:
    return {"id": str(r["id"]), "name": r["name"], "colour": r["colour"],
            "sort": r["sort"], "archived": r["archived_at"] is not None}


def list_people(conn, *, include_archived: bool = True) -> list[dict]:
    """The people in their order: the live ones by sort then name, the
    archived ones after them."""
    q = f"SELECT {_COLS} FROM household_members"
    if not include_archived:
        q += " WHERE archived_at IS NULL"
    q += " ORDER BY archived_at IS NOT NULL, sort, lower(name), id"
    return [_row(r) for r in conn.execute(q).fetchall()]


def _get(conn, pid: uuid.UUID, *, lock: bool = False):
    r = conn.execute(
        f"SELECT {_COLS} FROM household_members WHERE id = %s"
        + (" FOR UPDATE" if lock else ""), (pid,)).fetchone()
    if not r:
        raise PeopleError("no such person", 404)
    return r


def archived_words(name: str) -> str:
    """The refusal for giving an archived person something new."""
    return f"{name} is archived — unarchive them first"


def live_person(conn, raw) -> uuid.UUID:
    """A live person's id from a door's value, refused with words when it
    names no one or someone archived (a stale tab)."""
    r = _get(conn, parse_id(raw))
    if r["archived_at"] is not None:
        raise PeopleError(archived_words(r["name"]), 409)
    return r["id"]


def _name_taken(conn, name: str, but: uuid.UUID | None = None) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM household_members WHERE archived_at IS NULL "
        "AND lower(regexp_replace(btrim(name), '\\s+', ' ', 'g')) = %s "
        "AND id IS DISTINCT FROM %s", (fold(name), but)).fetchone())


def _next_colour(conn) -> str:
    used = {r["colour"] for r in conn.execute(
        "SELECT colour FROM household_members WHERE archived_at IS NULL")}
    for c in PALETTE:
        if c not in used:
            return c
    n = conn.execute("SELECT count(*) AS n FROM household_members"
                     ).fetchone()["n"]
    return PALETTE[n % len(PALETTE)]


def add(conn, name, colour=None) -> dict:
    """A new live person, last in the order."""
    return add_counted(conn, name, colour)[0]


def add_counted(conn, name, colour=None) -> tuple[dict, bool]:
    """`add`, and whether this person is the household's second active
    one — the add that opens the short setup. Counted under the people
    lock, so of two tabs adding at once only one is told so."""
    name = _name(name)
    colour = _colour(colour) if colour not in (None, "") else None
    with conn.transaction():
        lock_for_request(conn)
        counts = conn.execute(
            "SELECT count(*) FILTER (WHERE archived_at IS NULL) AS live, "
            "count(*) AS total FROM household_members").fetchone()
        if counts["live"] >= LIVE_MAX:
            raise PeopleError(f"a household lists at most {LIVE_MAX} people "
                              "— archive someone first", 409)
        if counts["total"] >= TOTAL_MAX:
            raise PeopleError(f"a household keeps at most {TOTAL_MAX} people, "
                              "archived ones included", 409)
        if _name_taken(conn, name):
            raise PeopleError(f"{name} is already in the list", 409)
        r = conn.execute(
            "INSERT INTO household_members (name, colour, sort) "
            "VALUES (%s, %s, COALESCE((SELECT max(sort) + 1 FROM "
            "household_members WHERE archived_at IS NULL), 1)) "
            f"RETURNING {_COLS}",
            (name, colour or _next_colour(conn))).fetchone()
    return _row(r), counts["live"] == 1


def update(conn, raw_id, *, name=None, colour=None) -> dict:
    """Rename and/or recolour. An archived person may be recoloured and
    renamed too: their past figures still carry the name."""
    pid = parse_id(raw_id)
    new_name = _name(name) if name is not None else None
    new_colour = _colour(colour) if colour is not None else None
    with conn.transaction():
        lock_for_request(conn)
        r = _get(conn, pid, lock=True)
        if (new_name is not None and r["archived_at"] is None
                and _name_taken(conn, new_name, pid)):
            raise PeopleError(f"{new_name} is already in the list", 409)
        r = conn.execute(
            "UPDATE household_members SET name = COALESCE(%s, name), "
            "colour = COALESCE(%s, colour) WHERE id = %s "
            f"RETURNING {_COLS}",
            (new_name, new_colour, pid)).fetchone()
    return _row(r)


def reorder(conn, raw_ids) -> list[dict]:
    """The live people in a new order: every live id exactly once."""
    if not isinstance(raw_ids, list):
        raise PeopleError("ids is a list of the people in their new order")
    ids = [parse_id(i) for i in raw_ids]
    with conn.transaction():
        lock_for_request(conn)
        live = {r["id"] for r in conn.execute(
            "SELECT id FROM household_members WHERE archived_at IS NULL")}
        if len(ids) != len(set(ids)) or set(ids) != live:
            raise PeopleError("the order must name every person in the list "
                              "once — reload and try again", 409)
        for n, pid in enumerate(ids, 1):
            conn.execute("UPDATE household_members SET sort = %s "
                         "WHERE id = %s", (n, pid))
    return list_people(conn)


# Where a person can be named, as (kind, query). Each step that names a
# person (a role, a rule, a hand edit) adds its table here, so a person it
# names is archived rather than deleted. A role is asked first: it is the
# one a person can move from the Household card, so its words name it.
_HISTORY = (
    ("role", "SELECT 1 FROM member_roles WHERE member_id = %(id)s"),
    ("account", "SELECT 1 FROM accounts WHERE default_member_id = %(id)s"),
    ("card user", "SELECT 1 FROM card_users WHERE member_id = %(id)s"),
    ("rule", "SELECT 1 FROM person_rules WHERE shares @> "
     "jsonb_build_array(jsonb_build_object('member', %(id)s::text))"),
    ("charge", "SELECT 1 FROM transactions WHERE people_override @> "
     "jsonb_build_array(jsonb_build_object('member', %(id)s::text))"),
    ("line", "SELECT 1 FROM transaction_splits WHERE people @> "
     "jsonb_build_array(jsonb_build_object('member', %(id)s::text))"),
)

ROLE_WORDS = {"primary": "primary earner", "spouse": "spouse"}


def history_of(conn, pid: uuid.UUID) -> str | None:
    """The kind of the first place that names this person, or None."""
    for kind, q in _HISTORY:
        if conn.execute(q + " LIMIT 1", {"id": pid}).fetchone():
            return kind
    return None


def has_history(conn, pid: uuid.UUID) -> bool:
    return history_of(conn, pid) is not None


def archive(conn, raw_id) -> dict:
    """Retire a person: their figures stay theirs and nothing new is
    offered them. The role periods they held stay theirs until someone
    moves them."""
    pid = parse_id(raw_id)
    with conn.transaction():
        lock_for_request(conn)
        _get(conn, pid, lock=True)
        r = conn.execute(
            "UPDATE household_members SET archived_at = COALESCE("
            "archived_at, now()) WHERE id = %s "
            f"RETURNING {_COLS}",
            (pid,)).fetchone()
    return _row(r)


def unarchive(conn, raw_id) -> dict:
    return unarchive_counted(conn, raw_id)[0]


def unarchive_counted(conn, raw_id) -> tuple[dict, bool]:
    """`unarchive`, and whether it made the household's second active
    person — which opens the short setup, as an add would."""
    pid = parse_id(raw_id)
    with conn.transaction():
        lock_for_request(conn)
        r = _get(conn, pid, lock=True)
        if r["archived_at"] is None:
            return _row(r), False
        live = conn.execute("SELECT count(*) AS n FROM household_members "
                            "WHERE archived_at IS NULL").fetchone()["n"]
        if live >= LIVE_MAX:
            raise PeopleError(f"a household lists at most {LIVE_MAX} people "
                              "— archive someone first", 409)
        if _name_taken(conn, r["name"], pid):
            raise PeopleError(f"someone else is named {r['name']} now — "
                              "rename one of them first", 409)
        r = conn.execute(
            "UPDATE household_members SET archived_at = NULL, sort = "
            "COALESCE((SELECT max(sort) + 1 FROM household_members WHERE "
            "archived_at IS NULL), 1) WHERE id = %s "
            f"RETURNING {_COLS}",
            (pid,)).fetchone()
    return _row(r), live == 1


def remove(conn, raw_id) -> None:
    """Delete a person no figure, default or rule names; anyone else is
    archived instead."""
    pid = parse_id(raw_id)
    with conn.transaction():
        lock_for_request(conn)
        r = _get(conn, pid, lock=True)
        kind = history_of(conn, pid)
        if kind == "role":
            held = sorted({x["role"] for x in conn.execute(
                "SELECT role FROM member_roles WHERE member_id = %s",
                (pid,))}, key=ROLES.index)
            what = " and ".join(ROLE_WORDS[x] for x in held)
            raise PeopleError(
                f"{r['name']} holds the {what} role"
                + ("s" if len(held) > 1 else "")
                + " — give " + ("those roles'" if len(held) > 1 else
                                "that role's")
                + f" periods to someone else first, or archive "
                f"{r['name']} instead", 409)
        if kind is not None:
            raise PeopleError(f"{r['name']} has history — archive them "
                              "instead", 409)
        conn.execute("DELETE FROM household_members WHERE id = %s", (pid,))


# ---- the tax roles: one timeline per role --------------------------------
# Each role (primary earner, spouse) is a list of periods: a start (the
# start of history, or a date) and a holder (a person, live or archived,
# or no one), each running until the next starts. A `member_roles` row is
# one period start; `since` NULL is the opening period, `member_id` NULL
# no one. A stored timeline is always in normal form: no two neighbouring
# periods with one holder, and no opening "no one" — so a role nobody
# holds on any day is no rows, and "never set" and "cleared" are one
# state. The one write is `change_roles`: a request of steps applied to a
# working copy of both timelines, normalised once, judged once (one
# person never both roles on a day; an archived person only keeps or
# lengthens a period they held), then written as the difference
# (specs/person-attribution.md, "Roles").

START = "start"
# the version of a role that holds no rows: what a client that only asks
# about an empty role sends, so a role set meanwhile is never overwritten
NO_VERSION = "none"
# what the old two-role body is given for a role left out of it
KEEP = object()

FUTURE = ("A move can start today at the latest — pick today or an "
          "earlier date")
NO_SEEN = ("Reload — this change does not say which version of the role "
           "it was made on")
SWAP_AFTER_LAST = ("Swap from a date works after the last move — change "
                   "the later moves first")


def _key(since):
    return (since is not None, since or dt.date.min)


def timeline(conn, role: str) -> list[tuple]:
    """A role's stored periods as [(since or None, member id or None)],
    the opening period first."""
    return [(r["since"], str(r["member_id"]) if r["member_id"] else None)
            for r in conn.execute(
                "SELECT since, member_id FROM member_roles WHERE role = %s "
                "ORDER BY since NULLS FIRST", (role,))]


def timelines(conn) -> dict:
    """Both roles' stored periods, {role: timeline}: the read every page
    that splits pay by role reads, with `holder_on` and `periods`."""
    out = {r: [] for r in ROLES}
    for r in conn.execute("SELECT role, since, member_id FROM member_roles "
                          "ORDER BY role, since NULLS FIRST"):
        out[r["role"]].append(
            (r["since"], str(r["member_id"]) if r["member_id"] else None))
    return out


def normal(rows) -> list[tuple]:
    """A timeline in normal form: in date order, each period's holder
    different from the one before it, the start of history counting as
    no one — so an equal neighbour runs on and an opening no one goes."""
    out, prev = [], None
    for since, member in sorted(rows, key=lambda p: _key(p[0])):
        if member == prev:
            continue
        out.append((since, member))
        prev = member
    return out


def holder_on(rows, day) -> str | None:
    """Who holds a role on `day` (None: the start of history): the period
    that started last on or before it, else the opening one, else no
    one."""
    best = None
    for since, member in sorted(rows, key=lambda p: _key(p[0])):
        if since is None or (day is not None and since <= day):
            best = member
        else:
            break
    return best


def period_on(rows, day) -> tuple[bool, str | None]:
    """(whether a stored period holds `day`, its holder): a role nobody
    set yet on that day — an empty timeline, or a day before its first
    dated period — is (False, None); a period someone set to no one is
    (True, None)."""
    held, member = False, None
    for since, m in sorted(rows, key=lambda p: _key(p[0])):
        if since is None or since <= day:
            held, member = True, m
        else:
            break
    return held, member


def _period_start(rows, day):
    """The start of the period holding `day` (None: the opening one, or
    the never-set part before a first dated period)."""
    start = None
    for since, _m in sorted(rows, key=lambda p: _key(p[0])):
        if since is not None and since <= day:
            start = since
    return start


def periods(rows) -> list[tuple]:
    """A timeline's periods as [(first day, day after the last, member)],
    the start of history as date.min and an open end as date.max."""
    rows = sorted(rows, key=lambda p: _key(p[0]))
    return [(since or dt.date.min,
             rows[i + 1][0] if i + 1 < len(rows) else dt.date.max, m)
            for i, (since, m) in enumerate(rows)]


def first_overlap(a, b):
    """(member, first day) of the earliest day one person holds both of
    two role timelines, or None."""
    best = None
    for s1, e1, m1 in periods(a):
        for s2, e2, m2 in periods(b):
            if m1 is not None and m1 == m2 and s1 < e2 and s2 < e1:
                day = max(s1, s2)
                if best is None or day < best[1]:
                    best = (m1, day)
    return best


def both_on_a_day(a, b) -> bool:
    return first_overlap(a, b) is not None


def holder_words(conn, rows, days) -> str:
    """Who holds a role over `days` (a pay series' own deposit dates), in
    words: "Sam", "Alex until 06/30/2026, Sam from 07/01/2026", "no one
    from 08/01/2026 — follows the rules", "not set — Shared"."""
    if not rows:
        return "not set — Shared"
    days = sorted(days)
    lo = days[0] if days else _today(conn)
    hi = days[-1] if days else lo
    names = _names(conn)
    rows = sorted(rows, key=lambda p: _key(p[0]))
    # the periods the days fall in, in date order
    seen = []
    for i, (since, member) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else None
        if (end is not None and end <= lo) or (since is not None
                                               and since > hi):
            continue
        seen.append((since, end, member))
    if rows[0][0] is not None and lo < rows[0][0]:
        seen.insert(0, (None, rows[0][0], "unset"))
    out = []
    for i, (since, end, member) in enumerate(seen):
        who = ("not set — Shared" if member == "unset" else
               "no one" if member is None else
               names.get(member, ("someone", False))[0])
        if len(seen) == 1:
            out.append(who + (" — follows the rules" if member is None
                              else ""))
        elif i == 0:
            out.append(f"{who} until "
                       f"{_d(end - dt.timedelta(days=1))}")
        else:
            out.append(f"{who} from {_d(since)}"
                       + (" — follows the rules" if member is None else ""))
    return ", ".join(out)


def version(rows) -> str:
    """The opaque version a person was shown of one role: "none" for an
    empty one, else a digest of its periods."""
    if not rows:
        return NO_VERSION
    text = "|".join(f"{s.isoformat() if s else START}:{m or '-'}"
                    for s, m in sorted(rows, key=lambda p: _key(p[0])))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _today(conn) -> dt.date:
    from .. import localtime
    return localtime.household_day(conn)


def roles(conn, *, today: dt.date | None = None,
          lines: dict | None = None) -> dict:
    """{primary, spouse}: the person holding each role on the household's
    today, archived included, or None."""
    day = today or _today(conn)
    lines = timelines(conn) if lines is None else lines
    return {r: holder_on(lines[r], day) for r in ROLES}


def _d(day: dt.date) -> str:
    return day.strftime("%m/%d/%Y")


def role_listing(conn) -> dict:
    """What GET /people says of the roles: today's holders, each role's
    periods (a role first held from a date opens with its never-set part
    as a line of its own), each role's version and the roles set."""
    lines = timelines(conn)
    archived = {str(r["id"]) for r in conn.execute(
        "SELECT id FROM household_members WHERE archived_at IS NOT NULL")}
    shown = {}
    for role, rows in lines.items():
        out = []
        if rows and rows[0][0] is not None:
            out.append({"from": START, "member": None, "archived": False})
        out += [{"from": s.isoformat() if s else START, "member": m,
                 "archived": m in archived} for s, m in rows]
        shown[role] = out
    return {"roles": roles(conn, lines=lines),
            "role_timeline": shown,
            "role_version": {r: version(lines[r]) for r in ROLES},
            "roles_set": [r for r in ROLES if lines[r]]}


def assign(role, member, frm=None) -> tuple:
    """A step: from `frm` (None: the start of the period holding today;
    START: the opening period; or a date) until the role's next period
    start, the holder is `member` (a person's id, None for no one)."""
    return ("assign", role, member, frm)


def redate(role, frm: dt.date, to: dt.date) -> tuple:
    """A step: the move dated `frm` starts on `to` instead; every holder
    stays as it is."""
    return ("redate", role, frm, to)


def _names(conn) -> dict:
    return {str(r["id"]): (r["name"], r["archived_at"] is not None)
            for r in conn.execute(
                "SELECT id, name, archived_at FROM household_members")}


def _apply(copy: dict, step: tuple, today: dt.date, names: dict) -> None:
    kind, role = step[0], step[1]
    rows = copy[role]
    if kind == "assign":
        member, frm = step[2], step[3]
        if member is not None and member not in names:
            raise PeopleError("no such person", 404)
        if frm is None:
            key = _period_start(rows.items(), today)
        elif frm == START:
            key = None
        else:
            # a period already starting on a later date (only a restore
            # brings one) can still be changed or removed
            if frm > today and frm not in rows:
                raise PeopleError(FUTURE)
            key = frm
        rows[key] = member
        return
    frm, to = step[2], step[3]
    if frm is None or frm not in rows:
        raise PeopleError("That move is not there any more — reload", 409)
    if to == frm:
        return
    if to > today:
        raise PeopleError(FUTURE)
    keys = sorted(rows, key=_key)
    i = keys.index(frm)
    lower = keys[i - 1] if i > 0 else None
    upper = keys[i + 1] if i + 1 < len(keys) else None
    if (lower is not None and to <= lower) or (upper is not None
                                              and to >= upper):
        if lower is not None and upper is not None:
            raise PeopleError(f"The new date must fall between {_d(lower)} "
                              f"and {_d(upper)} — the moves either side")
        if lower is not None:
            raise PeopleError(f"The new date must fall after {_d(lower)} "
                              "— the move before it")
        raise PeopleError(f"The new date must fall before {_d(upper)} — "
                          "the move after it")
    rows[to] = rows.pop(frm)


def _judge_archived(before: dict, final: dict, names: dict) -> None:
    """An archived person may hold a period only where it overlaps one
    they held in the same role before the request: a write may lengthen
    or shorten their period, never give them a new one."""
    for role in ROLES:
        had = periods(before[role])
        for s, e, m in periods(final[role]):
            if m is None or not names[m][1]:
                continue
            if not any(m2 == m and s < e2 and s2 < e
                       for s2, e2, m2 in had):
                raise PeopleError(archived_words(names[m][0]), 409)


def _judge_both(before: dict, final: dict, names: dict) -> None:
    """One person never holds both roles on any day, judged on the two
    timelines the request leaves. The words name the role the person
    already held and the way out."""
    hit = first_overlap(final["primary"], final["spouse"])
    if hit is None:
        return
    member, day = hit
    on = None if day == dt.date.min else day
    held = next((r for r in ROLES if holder_on(before[r], on) == member),
                None)
    if held is None:
        # the request itself named one person for both roles
        raise PeopleError(f"{names[member][0]} — one person cannot be both "
                          "the primary earner and the spouse", 409)
    other = "spouse" if held == "primary" else "primary"
    name = names[member][0]
    if on is None:
        raise PeopleError(
            f"{name} is the {ROLE_WORDS[held]} — one person cannot be both. "
            f"Use “Swap primary and spouse…”, or set the {ROLE_WORDS[other]} "
            "to no one first", 409)
    raise PeopleError(
        f"{name} is the {ROLE_WORDS[held]} from {_d(on)} — one person cannot "
        f"be both. Use “Swap primary and spouse…” from {_d(on)}, or set the "
        f"{ROLE_WORDS[other]} to no one from {_d(on)} first", 409)


def _swap_steps(swap_from, before: dict, today: dt.date,
                names: dict) -> list:
    on = None if swap_from == START else swap_from
    if on is not None and any(s is not None and s > on
                              for r in ROLES for s, _m in before[r]):
        raise PeopleError(SWAP_AFTER_LAST)
    held = {r: holder_on(before[r], on) for r in ROLES}
    for r in ROLES:
        if held[r] is None:
            raise PeopleError(f"Nobody is the {ROLE_WORDS[r]} on that day — "
                              "set it first, then swap", 409)
        if names[held[r]][1]:
            raise PeopleError(archived_words(names[held[r]][0]), 409)
    return [assign("primary", held["spouse"], swap_from),
            assign("spouse", held["primary"], swap_from)]


def _write(conn, before: dict, final: dict) -> None:
    """The difference between the stored rows and the final copy: the
    rows that went, the periods whose holder changed, the new starts."""
    for role in ROLES:
        old, new = dict(before[role]), dict(final[role])
        for since in old:
            if since not in new:
                conn.execute("DELETE FROM member_roles WHERE role = %s AND "
                             "since IS NOT DISTINCT FROM %s", (role, since))
        for since, member in new.items():
            if since in old and old[since] != member:
                conn.execute("UPDATE member_roles SET member_id = %s, "
                             "set_at = now() WHERE role = %s AND since IS "
                             "NOT DISTINCT FROM %s", (member, role, since))
        for since, member in new.items():
            if since not in old:
                conn.execute("INSERT INTO member_roles (role, member_id, "
                             "since) VALUES (%s, %s, %s)",
                             (role, member, since))


def change_roles(conn, steps=(), *, seen: dict | None = None, swap=None,
                 old: dict | None = None, dry_run: bool = False) -> dict:
    """One request over the role timelines, in one transaction under the
    people lock: the steps (or a swap from a date, or the old two-role
    body) applied in order to a working copy of both timelines with no
    normalising between them, then normal form once, then the two rules
    once on what the request leaves, then the difference written. One
    step failing refuses the whole request. `seen` is {role: version} as
    the person was shown it (None for the old body, which compares with
    today's holder instead, and is refused when both roles differ and one
    has a dated move). A dry run takes no lock and writes nothing.
    Returns {role: (before, after)}."""
    today = _today(conn)
    hold = contextlib.nullcontext() if dry_run else conn.transaction()
    with hold:
        if not dry_run:
            lock_for_request(conn)
        names = _names(conn)
        before = timelines(conn)
        for role, v in (seen or {}).items():
            if v != version(before[role]):
                raise PeopleError(f"The {ROLE_WORDS[role]} changed "
                                  "meanwhile — reload", 409)
        steps = list(steps)
        if swap is not None:
            steps += _swap_steps(swap, before, today, names)
        if old is not None:
            # a role the old body posts back as it is writes nothing (an
            # archived holder the old select cannot show included)
            differ = [r for r in ROLES if old.get(r, KEEP) is not KEEP
                      and old[r] != holder_on(before[r], today)]
            # an older page changes one role a tap and posts the other as
            # it last read it: both differing means what it read is stale,
            # and it is refused where a role has a dated move to lose
            if len(differ) > 1 and any(s is not None for r in differ
                                       for s, _m in before[r]):
                raise PeopleError("The roles changed meanwhile — reload",
                                  409)
            steps += [assign(r, old[r]) for r in differ]
        copy = {r: dict(before[r]) for r in ROLES}
        for step in steps:
            _apply(copy, step, today, names)
        final = {r: normal(copy[r].items()) for r in ROLES}
        _judge_archived(before, final, names)
        _judge_both(before, final, names)
        if not dry_run:
            _write(conn, before, final)
    return {r: (before[r], final[r]) for r in ROLES}


def set_roles(conn, primary, spouse) -> dict:
    """The two-role form: who holds each role (a person's id, None for no
    one, or KEEP for a role left as it is). Each role whose holder today
    differs is assigned from the start of its current period."""
    old = {}
    for role, raw in (("primary", primary), ("spouse", spouse)):
        if raw is not KEEP:
            old[role] = None if raw in (None, "") else str(parse_id(raw))
    change_roles(conn, old=old)
    return roles(conn)


# ---- a tax year's wages by person ---------------------------------------
# The year's household wages as Reported income prints them, cut between
# the people: each role's W-2 wages go to whoever held that role. A year
# in which a role changed hands is split by the dollars of that role's
# answered pay received either side of the change (by days when no such
# pay is on the ledger); the stretch before a role was first set is
# Shared; a stretch someone set to no one goes to whoever the rules gave
# its pay. What the two roles' wages leave of the printed figure is
# Shared (specs/person-attribution.md, "Wages by person").

WAGES_DIFFER = "W-2 wages differ from the return's"


def _role_segments(rows, first: dt.date, last: dt.date) -> list[tuple]:
    """A role's stretches over [first, last]: [(start, end inclusive,
    state)] with state a person's id, "none" (set to no one) or "unset"
    (before the role was first set, or never set)."""
    cuts = sorted({s for s, _m in rows
                   if s is not None and first < s <= last})
    starts = [first] + cuts
    out = []
    for i, start in enumerate(starts):
        end = (starts[i + 1] - dt.timedelta(days=1)
               if i + 1 < len(starts) else last)
        held, member = period_on(rows, start)
        out.append((start, end, member if member else
                    "none" if held else "unset"))
    return out


class _WageReads:
    """What every year's wage line reads, read once however many years
    are asked: each role's periods, the people listed, and — only when a
    year needs its answered pay — one attribution context whose memo
    holds the paycheck history."""

    def __init__(self, conn):
        self._conn = conn
        self._lines = self._ctx = self._members = None

    @property
    def lines(self) -> dict:
        if self._lines is None:
            self._lines = timelines(self._conn)
        return self._lines

    @property
    def ctx(self):
        if self._ctx is None:
            from . import attribution
            self._ctx = attribution.context(self._conn, roles=self.lines)
        return self._ctx

    @property
    def members(self) -> list:
        if self._members is None:
            self._members = self._conn.execute(
                "SELECT id, name, colour, archived_at FROM household_members "
                "ORDER BY sort, lower(name), id").fetchall()
        return self._members


def _wage_rows_sql() -> str:
    from . import reporting as R
    return (f"SELECT year, {R.REPORTED_WAGES_SQL} AS printed, primary_wages, "
            "spouse_wages FROM income_annual ")


def wages_by_person(conn, year: int, today: dt.date, *,
                    in_progress: bool = False) -> dict | None:
    """{total, parts: [{member, name, colour, amount}], note} for `year`,
    the parts adding up to `total` to the cent — or None when by person
    is not shown or the year has no wages to print. `in_progress` (the
    tax estimate only) reads a year with no W-2 wages yet from the pay
    each role has received so far (`paychecks.received`)."""
    if not shown(conn):
        return None
    row = conn.execute(_wage_rows_sql() + "WHERE year = %s", (year,)
                       ).fetchone()
    return _wages_of(conn, year, today, row, _WageReads(conn),
                     in_progress=in_progress)


def wages_by_person_years(conn, years, today: dt.date) -> dict:
    """{year: its `wages_by_person`} for the `years` that have a line.
    The wage rows, the roles and the people are read once for all of
    them, and the paycheck history once for the years that need it."""
    years = sorted({int(y) for y in years})
    if not years or not shown(conn):
        return {}
    rows = {r["year"]: r for r in conn.execute(
        _wage_rows_sql() + "WHERE year = ANY(%s)", (years,))}
    reads = _WageReads(conn)
    out = {}
    for year in years:
        got = _wages_of(conn, year, today, rows.get(year), reads)
        if got is not None:
            out[year] = got
    return out


def _wages_of(conn, year: int, today: dt.date, row, reads: _WageReads, *,
              in_progress: bool = False) -> dict | None:
    """One year's wage line from its stored wage `row` (None: no row)."""
    from decimal import Decimal

    from . import attribution, paychecks
    from . import reporting as R
    cols = {}
    if row is not None and row["printed"] and row["printed"] > 0:
        printed = Decimal(str(row["printed"]))
        cols = {r: Decimal(str(row[f"{r}_wages"])) for r in ROLES
                if row[f"{r}_wages"] is not None}
    elif in_progress and year == today.year:
        cols = {r: Decimal(str(paychecks.received(conn, r, year,
                                                  today)["total"]))
                for r in ROLES}
        printed = sum(cols.values(), Decimal(0))
        if printed <= 0:
            return None
    else:
        return None
    first, last = dt.date(year, 1, 1), dt.date(year, 12, 31)
    lines = reads.lines
    segs = {r: _role_segments(lines[r], first, last) for r in cols}
    exact: dict = {}
    moved = []

    def give(member, amount):
        exact[member] = exact.get(member, Decimal(0)) + amount

    # the year's answered pay, read only when a role changes hands inside
    # the year or holds no one in it
    need = any(len(sg) > 1 or sg[0][2] == "none" for sg in segs.values())
    pay, rows, answers = {}, {}, {}
    if need:
        ctx = reads.ctx
        pay = paychecks.deposit_people(conn, {year}, today, memo=ctx.memo)
        ids = [t for t, said in pay.items() if said in cols]
        rows = {r["id"]: r for r in conn.execute(
            f"SELECT t.id, t.date, ({R.INCOME_NET})::numeric AS amt "
            "FROM transactions t WHERE t.id = ANY(%s)", (ids,))}
        if any(st == "none" for sg in segs.values() for _a, _b, st in sg):
            answers = attribution.shares_for(conn, ids, ctx=ctx)
    for role, sg in segs.items():
        mine = [rows[t] for t, said in pay.items()
                if said == role and t in rows]
        dollars = [sum((Decimal(r["amt"] or 0) for r in mine
                        if a <= r["date"] <= b), Decimal(0))
                   for a, b, _st in sg]
        whole = sum(dollars, Decimal(0))
        days = [Decimal((b - a).days + 1) for a, b, _st in sg]
        weights = ([d / whole for d in dollars] if whole > 0
                   else [d / sum(days) for d in days])
        if len(sg) > 1:
            moved += [a for a, _b, _st in sg[1:]]
        for (a, b, state), w in zip(sg, weights):
            share = cols[role] * w
            if state == "unset":
                give(None, share)
            elif state != "none":
                give(uuid.UUID(state), share)
            else:
                # set to no one: to whoever the rules gave this stretch's pay
                got: dict = {}
                for r in mine:
                    if not a <= r["date"] <= b:
                        continue
                    for (tid, _line), ans in answers.items():
                        if tid != r["id"]:
                            continue
                        for m, f in ans.parts:
                            got[m] = got.get(m, Decimal(0)) + Decimal(
                                r["amt"] or 0) * f
                        break
                total = sum(got.values(), Decimal(0))
                if total > 0:
                    for m, v in got.items():
                        give(m, share * v / total)
                else:
                    give(None, share)
    note = []
    held = sum(cols.values(), Decimal(0))
    if held < printed:
        give(None, printed - held)
    elif held > printed:
        note.append(WAGES_DIFFER)
    if moved:
        note.insert(0, "split at the role move ("
                    + ", ".join(sorted({d.strftime("%m/%d") for d in moved}))
                    + ")")
    members = [m for m in exact if exact[m] > 0] or [None]
    whole = sum((exact.get(m, Decimal(0)) for m in members), Decimal(0))
    cents = attribution.allocate(
        attribution._cents(printed),
        [exact[m] / whole for m in members] if whole > 0 else [Decimal(1)])
    by = dict(zip(members, cents))
    out = []
    for r in reads.members:
        if r["id"] in by or r["archived_at"] is None:
            out.append({"member": str(r["id"]), "name": r["name"],
                        "colour": r["colour"],
                        "amount": by.get(r["id"], 0) / 100})
    out.append({"member": None, "name": "Shared", "colour": None,
                "amount": by.get(None, 0) / 100})
    said = " · ".join(f"{p['name']} ${p['amount']:,.2f}" for p in out
                      if p["amount"])
    return {"total": float(printed), "parts": out,
            "text": said + (f" ({'; '.join(note)})" if note else ""),
            "note": "; ".join(note) or None}


# ---- an account's person ------------------------------------------------
# Every account stores one answer, the pair (default_member_id,
# default_member_set_at): a person; Shared on purpose (no person, a stamp);
# or never answered (neither). A linked group of accounts has ONE person,
# decided by `group_person` from every member's stored answer — never from
# which member ranks first, is hidden, or has the live feed. So linking,
# unlinking, a reorder, a hide, a failover or a restore changes no stored
# answer and needs nothing copied: what the group reads follows from what
# its members hold.

ACCOUNT_STATES = ("person", "shared", "unanswered")


class AccountPerson(NamedTuple):
    """An account's person as every reader reads it: its group's verdict.
    `at` is when the deciding answer was given; `disagree` is true when
    the group's answered members name different people (the Doctor asks
    once, and meanwhile the most recently answered member's answer reads)."""
    state: str
    member: uuid.UUID | None
    at: dt.datetime | None
    disagree: bool


NEVER_ANSWERED = AccountPerson("unanswered", None, None, False)
_EARLIEST = dt.datetime.min.replace(tzinfo=dt.timezone.utc)


def group_person(conn, account_ids=None) -> dict[str, AccountPerson]:
    """THE one decision of whose an account's charges are by default, for
    each account in `account_ids` (every account when None) and the other
    members of its linked group. An account in no group is a group of one.

    From the members' stored answers (Shared on purpose is an answer):
    none answered → never answered; all answered members agree → that;
    they disagree → the answer of the member answered most recently, and
    `disagree` set. Every reader goes through this — the charges'
    account step, the door's count, the account list and its count, the
    Doctor, the old labels' conversion."""
    if account_ids is None:
        rows = conn.execute(
            "SELECT a.id, a.default_member_id AS m, "
            "a.default_member_set_at AS s, l.group_id FROM accounts a "
            "LEFT JOIN account_links l ON l.account_id = a.id").fetchall()
    else:
        ids = sorted({str(a) for a in account_ids if a is not None})
        if not ids:
            return {}
        rows = conn.execute(
            "SELECT a.id, a.default_member_id AS m, "
            "a.default_member_set_at AS s, l.group_id FROM accounts a "
            "LEFT JOIN account_links l ON l.account_id = a.id "
            "WHERE a.id = ANY(%s) OR l.group_id IN (SELECT group_id FROM "
            "account_links WHERE account_id = ANY(%s))", (ids, ids)
        ).fetchall()
    groups: dict = {}
    for r in rows:
        groups.setdefault(r["group_id"] or ("one", r["id"]), []).append(r)
    out: dict[str, AccountPerson] = {}
    for members in groups.values():
        verdict = _verdict(members)
        for m in members:
            out[m["id"]] = verdict
    return out


def _verdict(answers) -> AccountPerson:
    """One verdict from several stored answers (each {m: member or None,
    s: when answered or None, id}): none answered → never answered; all
    agree → that; they disagree → the most recent, marked. An account's
    linked group and a card user on a linked card are both decided so."""
    answered = [a for a in answers if a["s"] is not None or a["m"] is not None]
    if not answered:
        return NEVER_ANSWERED
    latest = max(answered, key=lambda a: (a["s"] or _EARLIEST, a["id"]))
    return AccountPerson("person" if latest["m"] is not None else "shared",
                         latest["m"], latest["s"],
                         len({a["m"] for a in answered}) > 1)


def link_members(conn, account_id: str) -> list[str]:
    """Every member of `account_id`'s linked group in id order (the
    account alone when it is in none), read fresh: the accounts a
    group's answer is written on."""
    ids = {r["account_id"] for r in conn.execute(
        "SELECT account_id FROM account_links WHERE group_id = (SELECT "
        "group_id FROM account_links WHERE account_id = %s)",
        (account_id,))}
    return sorted(ids | {account_id})


def _excluded_accounts(conn) -> list[str]:
    """The Accounts page's "left out of the budget" list, through its one
    reader (budget.excluded_account_ids)."""
    from . import budget
    r = conn.execute("SELECT config->'excluded_accounts' AS v FROM "
                     "tenant_settings").fetchone()
    return budget.excluded_account_ids(
        {"excluded_accounts": r["v"] if r else None})


# an account the household counts as someone's: not a business's, not
# hidden, not left out of the budget (judged per account, over alias a)
_COUNTED = ("a.entity_id IS NULL AND a.user_removed_at IS NULL "
            "AND a.id <> ALL(%s)")


def group_face(conn) -> dict[str, str | None]:
    """Each linked account's FACE: the member its group is listed under —
    the first-ranked (home_rank, account id) member the household counts
    (`_COUNTED`); None for a group with no counted member, which is in no
    list. It names the group's row only; it never decides the group's
    person (`group_person` does). An account in no group is its own face
    (and not in the map). Read fresh, never from a memo."""
    rows = conn.execute(
        "SELECT l.group_id, l.account_id, "
        f"({_COUNTED}) AS counted FROM account_links l JOIN accounts a ON "
        "a.id = l.account_id ORDER BY l.group_id, l.home_rank, "
        "l.account_id", (_excluded_accounts(conn),)).fetchall()
    groups: dict = {}
    for r in rows:
        groups.setdefault(r["group_id"], []).append(r)
    out = {}
    for members in groups.values():
        counted = [m for m in members if m["counted"]]
        face = counted[0]["account_id"] if counted else None
        for m in members:
            out[m["account_id"]] = face
    return out


def account_eligible(conn, faces: dict | None = None) -> tuple[str, tuple]:
    """The accounts that can have a person, as a WHERE fragment over alias
    `a` and its parameters: an account the household counts, and of a
    linked group only its face — so a group is listed while ANY member is
    counted. The list, its count, the Doctor and the door all read this,
    so they cannot disagree."""
    faces = group_face(conn) if faces is None else faces
    others = sorted(a for a, f in faces.items() if a != f)
    return (f"{_COUNTED} AND a.id <> ALL(%s)",
            (_excluded_accounts(conn), others))


def _listed(conn) -> list[dict]:
    """Every eligible group (by its face) with its person, never answered
    first, then by name."""
    where, params = account_eligible(conn)
    rows = conn.execute(
        "SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask "
        f"FROM accounts a WHERE {where}", params).fetchall()
    whose = group_person(conn, [r["id"] for r in rows])
    out = [{**r, "p": whose.get(r["id"], NEVER_ANSWERED)} for r in rows]
    out.sort(key=lambda r: (r["p"].state != "unanswered",
                            (r["name"] or "").lower(), r["id"]))
    return out


def account_states(conn) -> list[dict]:
    """Every eligible account with its state, never answered first, then
    by name; a linked group is one row. `member` is set only for a person
    (who may be archived)."""
    return [{"id": r["id"], "name": r["name"] or "an account",
             "mask": r["mask"], "state": r["p"].state,
             "member": str(r["p"].member) if r["p"].member else None}
            for r in _listed(conn)]


def open_accounts(conn) -> int:
    """How many eligible accounts (a linked group once) were never
    answered: the setup's prompt."""
    return sum(r["p"].state == "unanswered" for r in _listed(conn))


def disagreeing_groups(conn) -> list[str]:
    """The names of the eligible linked groups whose answered members name
    different people: each reads its most recently answered member's
    answer, and the Doctor names it until the group is answered once."""
    return [r["name"] or "an account" for r in _listed(conn)
            if r["p"].disagree]


RELINKED = "this account was relinked or removed — reload"


def _why_not_counted(conn, account_id: str) -> str | None:
    r = conn.execute("SELECT entity_id, user_removed_at FROM accounts "
                     "WHERE id = %s", (account_id,)).fetchone()
    if r is None:
        return None
    if r["entity_id"] is not None:
        return ("This account belongs to a business — its charges are not "
                "anyone's in the household")
    if r["user_removed_at"] is not None:
        return ("This account is hidden — show it again under Accounts "
                "first")
    if account_id in _excluded_accounts(conn):
        return ("This account is left out of the budget — include it under "
                "Accounts first")
    return None


def _not_eligible(conn, account_id: str, group: list[str]) -> str | None:
    """Why the linked group `account_id` is in cannot have a person, or
    None: it can while ANY member is counted. The words are the named
    account's (else the first member's)."""
    if conn.execute(f"SELECT 1 FROM accounts a WHERE {_COUNTED} AND "
                    "a.id = ANY(%s)", (_excluded_accounts(conn), group)
                    ).fetchone():
        return None
    return (_why_not_counted(conn, account_id)
            or _why_not_counted(conn, group[0]))


def set_account_person(conn, account_id: str, member) -> list[str]:
    """The one door's write: the account's linked group gets `member` (a
    live person's id, or None for Shared on purpose), stamped as answered
    now, on every member in id order — so the group's members agree.
    Takes the people lock (bounded) first, inside its own transaction;
    nothing is counted here. Returns the members written."""
    with conn.transaction():
        lock_for_request(conn)
        require_shown(conn)
        if member is not None:
            member = live_person(conn, member)
        # links are made and undone only under this lock (links.create,
        # links.unlink), so the group read here is the group written
        group = link_members(conn, account_id)
        if not conn.execute("SELECT 1 FROM accounts WHERE id = %s",
                            (account_id,)).fetchone():
            raise PeopleError(RELINKED, 404)
        why = _not_eligible(conn, account_id, group)
        if why:
            raise PeopleError(why, 409)
        # EVERY member is written, counted or not: the group's person is
        # decided from every member's answer, so a member the household
        # does not count now (a business's, hidden, left out) left with an
        # older answer would make the group disagree — and outrank this
        # answer the day it is counted again
        conn.execute("SELECT 1 FROM accounts WHERE id = ANY(%s) ORDER BY id "
                     "FOR UPDATE", (group,))
        got = {r["id"] for r in conn.execute(
            "UPDATE accounts SET default_member_id = %s, "
            "default_member_set_at = now() WHERE id = ANY(%s) RETURNING id",
            (member, group))}
        # a relink between the count and here deleted the id: nothing is
        # "saved" on an account that is not there
        if account_id not in got:
            raise PeopleError(RELINKED, 404)
    return group


# ---- who uses each card --------------------------------------------------
# A bank can name the cardholder who made each charge on a shared card. The
# sync keeps a token for that name (never the name itself) on the charge
# and one `card_users` row per (account, token) it has seen. A person names
# each token once per card: a person, or Shared on purpose. A linked card
# has ONE set of card users: the tokens carry no account, so two copies of
# one card give a cardholder the same token, and a token's person is
# decided from every member's stored answer, as an account's is
# (`_verdict`). A card user's letter is read, never stored: a card's users
# in the order first seen across its group.

CARD_USER_STATES = ("person", "shared", "unnamed")
CARD_USER_GONE = "this card user is no longer on this card — reload"


def _card_groups(conn, account_ids) -> dict[str, list[str]]:
    """Each of `account_ids` with every member of its linked group (itself
    alone when in none)."""
    ids = sorted({str(a) for a in account_ids})
    out = {a: [a] for a in ids}
    if not ids:
        return out
    rows = conn.execute(
        "SELECT l.account_id AS a, m.account_id AS member FROM account_links "
        "l JOIN account_links m ON m.group_id = l.group_id "
        "WHERE l.account_id = ANY(%s) ORDER BY m.account_id", (ids,))
    linked: dict = {}
    for r in rows:
        linked.setdefault(r["a"], []).append(r["member"])
    out.update(linked)
    return out


def _card_rows(conn) -> list:
    return conn.execute(
        "SELECT c.account_id, c.token, c.member_id AS m, c.named_at AS s, "
        "c.first_seen, l.group_id FROM card_users c LEFT JOIN account_links "
        "l ON l.account_id = c.account_id").fetchall()


def card_user_people(conn) -> dict[tuple[str, str], AccountPerson]:
    """THE one decision of whose a card user's charges are: for every
    (account, token) of every linked group in which any member holds the
    token, the verdict from every member's stored answer for it. The
    charges' card-user step reads only this."""
    rows = _card_rows(conn)
    if not rows:
        return {}
    groups = _card_groups(conn, {r["account_id"] for r in rows})
    by: dict = {}
    for r in rows:
        key = (tuple(groups[r["account_id"]]), r["token"])
        by.setdefault(key, []).append({**r, "id": r["account_id"]})
    out: dict[tuple[str, str], AccountPerson] = {}
    for (members, token), answers in by.items():
        v = _verdict(answers)
        for a in members:
            out[(a, token)] = v
    return out


def card_key_mark(conn) -> str | None:
    """The mark of the household's own secret: a token written under any
    other came from another copy of the household (a restore from another
    instance), so the same cardholder's charges synced here carry another
    token. None while the household has no secret yet."""
    from ..sync.account_sources import key_mark
    from ..sync.base import txn_id_secret
    secret = txn_id_secret(conn)
    return key_mark(secret) if secret else None


def from_another_copy(token: str, mark: str | None) -> bool:
    return not token.startswith(f"u:{mark}:") if mark else True


def _card_listed(conn, *, counts: bool = True) -> list[dict]:
    """Every card user of every card that can have a person (a linked card
    once, under its face), lettered in the order first seen across the
    group, with its verdict, and (`counts`) its charge count and latest
    charge — the one read of the ledger, which the open count skips."""
    rows = _card_rows(conn)
    if not rows:
        return []
    faces = group_face(conn)
    where, params = account_eligible(conn, faces)
    eligible = {r["id"]: r for r in conn.execute(
        "SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask "
        f"FROM accounts a WHERE {where}", params)}
    groups = _card_groups(conn, {r["account_id"] for r in rows})
    by: dict = {}
    for r in rows:
        members = tuple(groups[r["account_id"]])
        face = faces.get(r["account_id"], r["account_id"])
        if face not in eligible:
            continue
        by.setdefault((face, members, r["token"]), []).append(
            {**r, "id": r["account_id"]})
    if not by:
        return []
    seen_by: dict = {}
    for r in (() if not counts else conn.execute(
            "SELECT DISTINCT ON (t.account_id, t.card_user) t.account_id, "
            "t.card_user AS token, count(*) OVER (PARTITION BY t.account_id, "
            "t.card_user) AS n, t.date, t.amount, COALESCE(m.name, "
            "t.merchant_name, t.name) AS what FROM transactions t LEFT JOIN "
            "merchants m ON m.id = t.merchant_id WHERE t.card_user IS NOT "
            "NULL AND t.removed = 0 AND t.account_id = ANY(%s) "
            "ORDER BY t.account_id, t.card_user, t.date DESC, t.id DESC",
            (sorted({a for _f, ms, _t in by for a in ms}),))):
        seen_by[(r["account_id"], r["token"])] = r
    out = []
    for (face, members, token), answers in by.items():
        seen = [seen_by[(a, token)] for a in members
                if (a, token) in seen_by]
        latest = max(seen, key=lambda r: (r["date"], r["account_id"]),
                     default=None)
        v = _verdict(answers)
        out.append({
            "face": face, "members": members, "token": token,
            "first_seen": min(a["first_seen"] for a in answers),
            "card": eligible[face]["name"] or "a card",
            "mask": eligible[face]["mask"],
            "charges": sum(int(r["n"]) for r in seen),
            "latest": ({"date": latest["date"],
                        "amount": float(latest["amount"] or 0),
                        "what": latest["what"] or "a charge"}
                       if latest else None),
            "v": v})
    # letters per card, in the order first seen (the token breaks a tie)
    by_card: dict = {}
    for r in out:
        by_card.setdefault(r["members"], []).append(r)
    for rs in by_card.values():
        rs.sort(key=lambda r: (r["first_seen"], r["token"]))
        for i, r in enumerate(rs):
            r["letter"] = _letter(i)
    out.sort(key=lambda r: (r["card"].lower(), r["face"], r["letter"]))
    return out


def _letter(i: int) -> str:
    """A, B, … Z, then AA, AB, …"""
    s = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        s = chr(65 + rem) + s
    return s


def card_user_states(conn) -> list[dict]:
    """Every card user of every card the household counts, named or not:
    the Household list and the setup's second step. A card user is shown
    by its letter on its card, never by the name the bank sent; one a
    restore brought from another copy of the household says so (the same
    cardholder's charges synced here carry another token)."""
    out = []
    mark = card_key_mark(conn)
    for r in _card_listed(conn):
        v = r["v"]
        other = (" (from another copy — name them again when they reappear)"
                 if from_another_copy(r["token"], mark) else "")
        out.append({
            "account_id": r["face"], "token": r["token"],
            "letter": r["letter"], "card": r["card"], "mask": r["mask"],
            "label": f"Card user {r['letter']} on {r['card']}{other}",
            "charges": r["charges"], "latest": r["latest"],
            "state": "unnamed" if v.state == "unanswered" else v.state,
            "member": str(v.member) if v.member else None})
    return out


def open_card_users(conn) -> int:
    """How many card users of counted cards are not named yet: read from
    card_users and the links alone, never the ledger."""
    return sum(r["v"].state == "unanswered"
               for r in _card_listed(conn, counts=False))


def card_letters(conn) -> dict[tuple[str, str], str]:
    """{(card name, token): letter} as the list letters them now: a
    restore or a merge compares it before and after, to say which cards'
    letters it renumbered."""
    return {(r["card"], r["token"]): r["letter"]
            for r in _card_listed(conn, counts=False)}


def renumbered_cards(before: dict, after: dict) -> list[str]:
    """The cards on which a card user held before now has another letter."""
    return sorted({card for (card, tok), letter in before.items()
                   if after.get((card, tok), letter) != letter})


def renumbered_notes(before: dict, after: dict) -> list[str]:
    return [f"card user letters on {card} were renumbered"
            for card in renumbered_cards(before, after)]


def card_unknown_accounts(conn) -> set[str]:
    """The accounts whose charges cannot say who used the card: a member
    of a linked card on which another member's feed names card users,
    holding none itself and fed by something other than Plaid (a file,
    another aggregator). Its charges say "card user not known on this
    copy" while its group's card users are known."""
    return {r["id"] for r in conn.execute(
        "SELECT l.account_id AS id FROM account_links l "
        "JOIN accounts a ON a.id = l.account_id "
        "LEFT JOIN items i ON i.id = a.item_id "
        "WHERE COALESCE(i.aggregator, '') <> 'plaid' "
        "AND NOT EXISTS (SELECT 1 FROM card_users c WHERE c.account_id = "
        "l.account_id) AND EXISTS (SELECT 1 FROM account_links o JOIN "
        "card_users c ON c.account_id = o.account_id WHERE o.group_id = "
        "l.group_id)")}


def card_users_known_from(conn) -> dt.date | None:
    """The earliest charge any card says the card user of: rows stored
    before the app kept card users carry none."""
    r = conn.execute("SELECT min(date) AS d FROM transactions WHERE "
                     "card_user IS NOT NULL").fetchone()
    return r["d"] if r else None


def set_card_user(conn, account_id: str, token: str, member) -> list[str]:
    """Name a card user: `member` (a live person's id, or None for Shared
    on purpose), stamped now, on every row of the token in the card's
    linked group in account order — so a linked card's copies agree.
    Takes the people lock (bounded) first, inside its own transaction.
    Returns the accounts written."""
    with conn.transaction():
        lock_for_request(conn)
        require_shown(conn)
        if member is not None:
            member = live_person(conn, member)
        group = link_members(conn, account_id)
        if not conn.execute("SELECT 1 FROM accounts WHERE id = %s",
                            (account_id,)).fetchone():
            raise PeopleError(RELINKED, 404)
        why = _not_eligible(conn, account_id, group)
        if why:
            raise PeopleError(why, 409)
        held = [r["account_id"] for r in conn.execute(
            "SELECT account_id FROM card_users WHERE account_id = ANY(%s) "
            "AND token = %s ORDER BY account_id FOR UPDATE", (group, token))]
        if not held:
            raise PeopleError(CARD_USER_GONE, 404)
        conn.execute(
            "UPDATE card_users SET member_id = %s, named_at = now() "
            "WHERE account_id = ANY(%s) AND token = %s",
            (member, held, token))
    return held


AMAZON_GONE = "this Amazon account is no longer listed — reload"


def amazon_label(raw, default: str = "") -> str:
    """An Amazon account's label as every writer keeps it: exactly as the
    order import was given it, never trimmed — the order import, the
    orders' restore, the naming door and the rules' restore all store it
    this way, so a name always finds its orders."""
    return default if raw is None or raw == "" else str(raw)
AMAZON_KIND = "amazon_account"


def _amazon_rules(conn) -> dict:
    """{account label: (shares as stored, first day or None)} of each
    Amazon account a person has named (a rule turned off names no one)."""
    return {r["key"]: (r["shares"], r["starts_on"]) for r in conn.execute(
        "SELECT key, shares, starts_on FROM person_rules "
        "WHERE kind = %s AND enabled", (AMAZON_KIND,))}


def amazon_account_states(conn) -> list[dict]:
    """Every Amazon account the household's orders came from, and every
    one a person has named, each once with its order and matched-charge
    counts and its state: a person, Shared on purpose, or not named yet,
    and the day the answer starts (None: every order).
    The Household list, unnamed first; the label is the account as the
    order import names it, never a person's name."""
    from .attribution import _as_parts
    named = _amazon_rules(conn)
    rows = {r["account"]: r for r in conn.execute(
        "SELECT o.account, count(DISTINCT o.dedup_key) AS orders, "
        "count(m.transaction_id) AS charges, max(o.date) AS latest "
        "FROM amazon_orders o LEFT JOIN amazon_matches m ON m.dedup_key = "
        "o.dedup_key GROUP BY o.account")}
    out = []
    for acct in sorted(set(rows) | set(named), key=lambda a: a.lower()):
        r = rows.get(acct) or {}
        shares, starts = named.get(acct, (None, None))
        parts = _as_parts(shares) if acct in named else None
        if not parts:
            state, member = "unnamed", None
        elif len(parts) == 1 and parts[0][0] is None:
            state, member = "shared", None
        else:
            state = "person"
            member = str(parts[0][0]) if len(parts) == 1 else None
        out.append({"account": acct, "orders": int(r.get("orders") or 0),
                    "charges": int(r.get("charges") or 0),
                    "latest": r["latest"].isoformat()
                    if r.get("latest") else None,
                    "state": state, "member": member,
                    "starts": starts.isoformat() if parts and starts
                    else None})
    out.sort(key=lambda a: a["state"] != "unnamed")
    return out


def set_amazon_account(conn, account: str, member, starts=None) -> None:
    """Name an Amazon account: every charge matched to one of its orders is
    `member`'s (a live person's id, or None for Shared on purpose), above
    the card user and every store, category and account rule, below a
    hand edit. With `starts` (a day), only the orders dated on or after
    it; earlier ones are decided as if the account were not named. The
    answer is replaced whole: saving without a day clears an earlier one.
    Kept as the account's rule (person_rules, kind amazon_account). Takes the people lock (bounded) first, inside its own
    transaction, then the rule's row."""
    from .attribution import stored_shares
    from .compat import jsonb
    with conn.transaction():
        lock_for_request(conn)
        require_shown(conn)
        if member is not None:
            member = live_person(conn, member)
        if not conn.execute(
                "SELECT 1 FROM amazon_orders WHERE account = %s UNION ALL "
                "SELECT 1 FROM person_rules WHERE kind = %s AND key = %s "
                "LIMIT 1", (account, AMAZON_KIND, account)).fetchone():
            raise PeopleError(AMAZON_GONE, 404)
        conn.execute(
            "INSERT INTO person_rules (kind, key, shares, enabled, "
            "starts_on) VALUES (%s, %s, %s, true, %s) "
            "ON CONFLICT (tenant_id, kind, key) "
            "DO UPDATE SET shares = EXCLUDED.shares, enabled = true, "
            "starts_on = EXCLUDED.starts_on, "
            "disabled_reason = NULL, updated_at = now()",
            (AMAZON_KIND, account,
             jsonb(stored_shares(((member, 100),))), starts))


def from_owner_labels(conn, accounts=None, txns=None) -> int:
    """The old free-text owner labels of this household as people, and each
    account's label as its default person: what the people migration does,
    for an archive written before it (the restore calls this when the
    archive brought no people, inside its one transaction). Returns how
    many people were added.

    `accounts` and `txns`, when given, are the only rows whose labels are
    read: the rows a restore landed. A label left on a row the household
    already held is its own leftover — its upgrade converted it, and the
    person may since have been renamed or archived — so it is never read
    again. A label naming any person, archived ones included, adds no one.

    The people lock comes first, before the labels are read (unbounded:
    no person is waiting on the answer), and is held until the caller's
    transaction ends — inside the restore's one transaction, which this
    never leaves (no savepoint of its own)."""
    _lock(conn)
    labels: dict[str, tuple] = {}
    for r in conn.execute(
            "SELECT owner AS l FROM accounts WHERE owner IS NOT NULL "
            "AND (%(a)s::text[] IS NULL OR id = ANY(%(a)s::text[])) "
            "UNION ALL SELECT owner_override FROM transactions "
            "WHERE owner_override IS NOT NULL "
            "AND (%(t)s::text[] IS NULL OR id = ANY(%(t)s::text[]))",
            {"a": _ids(accounts), "t": _ids(txns)}):
        name = tidy_name(r["l"])[:NAME_MAX].strip()
        k = name.lower()
        if not name or k in SHARED_WORDS:
            continue
        # the migration's choice of spelling: one not all in capitals
        # first, then the first in order
        rank = (name == name.upper() and name != name.lower(), name)
        if k not in labels or rank < labels[k]:
            labels[k] = rank
    added = 0
    for k in sorted(labels):
        name = labels[k][1]
        if _name_held(conn, name):
            continue
        conn.execute(
            "INSERT INTO household_members (name, colour, sort) "
            "VALUES (%s, %s, COALESCE((SELECT max(sort) + 1 FROM "
            "household_members WHERE archived_at IS NULL), 1))",
            (name, _next_colour(conn)))
        added += 1
    labels_as_answers(conn, accounts)
    return added


def _ids(rows) -> list[str] | None:
    """Row ids to limit a conversion to, or None for the whole household."""
    return None if rows is None else sorted({str(r) for r in rows})


def _name_held(conn, name: str) -> bool:
    """Whether any person, archived ones included, has this folded name."""
    return bool(conn.execute(
        "SELECT 1 FROM household_members WHERE "
        "lower(regexp_replace(btrim(name), '\\s+', ' ', 'g')) = %s",
        (fold(name),)).fetchone())


# when an answer an old label gave was given: before any answer a person
# gives, so a label never outranks one (the most recent answer reads)
LABEL_STAMP = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)


def labels_as_answers(conn, accounts=None) -> int:
    """Each account's old owner label as its answer — a live person, or
    Shared on purpose for a word meaning everyone — a FILL, as the
    restore's: only in a linked group holding no answer on any member, and
    only when the group's deciding labels agree (labels that disagree
    leave it unanswered, to be asked once). Stamped LABEL_STAMP. The
    caller holds the people lock; a restore runs it after the links land,
    over the accounts it landed (`accounts`). Returns how many accounts
    took an answer."""
    rows = conn.execute("SELECT id, owner FROM accounts WHERE owner IS NOT "
                        "NULL AND (%(a)s::text[] IS NULL OR id = "
                        "ANY(%(a)s::text[])) ORDER BY id",
                        {"a": _ids(accounts)}).fetchall()
    said: dict[str, uuid.UUID | None] = {}
    for r in rows:
        k = fold(r["owner"])[:NAME_MAX].strip()
        if k in SHARED_WORDS:
            said[r["id"]] = None
        elif k and (m := member_for_label(conn, k)) is not None:
            said[r["id"]] = m
    if not said:
        return 0
    whose = group_person(conn, said)
    groups: dict = {}
    for aid in said:
        if whose.get(aid, NEVER_ANSWERED).state != "unanswered":
            continue
        groups.setdefault(tuple(link_members(conn, aid)), []).append(aid)
    fill = []
    for ids in groups.values():
        if len({said[a] for a in ids}) == 1:
            fill += ids
    fill.sort()
    if not fill:
        return 0
    return conn.execute(
        "UPDATE accounts a SET default_member_id = v.m, "
        "default_member_set_at = %s FROM unnest(%s::text[], %s::uuid[]) "
        "AS v(id, m) WHERE a.id = v.id AND a.default_member_id IS NULL "
        "AND a.default_member_set_at IS NULL",
        (LABEL_STAMP, fill, [str(said[a]) if said[a] else None
                             for a in fill])).rowcount


def member_for_label(conn, label) -> uuid.UUID | None:
    """The live person an old owner label names (folded), or None — for
    the old owner filter, which keeps answering for older clients."""
    k = fold(label)[:NAME_MAX].strip()
    if not k:
        return None
    r = conn.execute(
        "SELECT id FROM household_members WHERE archived_at IS NULL AND "
        "lower(regexp_replace(btrim(name), '\\s+', ' ', 'g')) = %s",
        (k,)).fetchone()
    return r["id"] if r else None


def overrides_as_edits(conn, txns=None) -> int:
    """The old per-charge owner labels of this household as hand edits:
    a label naming a live person is that person at 100 %, one meaning
    everyone is Shared — what migration 242 does, for an archive written
    before it. A charge that already carries an edit keeps it. Returns
    how many charges took one. `txns`, when given, are the only charges
    read: the ones a restore landed (a label left on a charge the
    household already held is its own leftover, as from_owner_labels).
    Under the people lock, taken before the labels and the members are
    read (unbounded, as from_owner_labels)."""
    from .compat import jsonb
    _lock(conn)
    n = 0
    rows = conn.execute(
        "SELECT id, owner_override, account_id FROM transactions "
        "WHERE owner_override IS NOT NULL AND people_override IS NULL "
        "AND (%(t)s::text[] IS NULL OR id = ANY(%(t)s::text[]))",
        {"t": _ids(txns)}).fetchall()
    # the account's person is its linked group's (group_person)
    whose = group_person(conn, [r["account_id"] for r in rows])
    for r in rows:
        r = {**r, "default_member_id": whose.get(
            r["account_id"], NEVER_ANSWERED).member}
        label = fold(r["owner_override"])[:NAME_MAX].strip()
        if label in SHARED_WORDS:
            member = None
            # on an account already Shared it says nothing new
            if r["default_member_id"] is None:
                continue
        else:
            member = member_for_label(conn, label)
            # a label naming the account's own person keeps following
            # the rules
            if member is None or member == r["default_member_id"]:
                continue
        conn.execute("UPDATE transactions SET people_override = %s WHERE "
                     "id = %s", (jsonb([{"member": str(member) if member
                                         else None, "pct": 100}]), r["id"]))
        n += 1
    return n
