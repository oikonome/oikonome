"""The people of a household, whom its money is for: the list, its order,
archiving, and which person each tax role is (specs/person-attribution.md).
Routes register on the shared API router (api_common.router); api.py
imports this module at a fixed point so the route order is preserved
(specs/api-routers.md). Every rule lives in engine/people.py; a door reads
its body, calls it, and turns a PeopleError into its status and words.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import re

from fastapi import Depends, HTTPException, Request

from ..engine import people as _people
from ..engine.compat import jsonb
from . import demoguard
from .api_common import _conn, _may_edit, _user, router
from .fields import Fields, json_fields
from .schemas import documented
from .schemas.people import (AccountPersonInput, AccountPersonSet,
                             AmazonAccountInput, AmazonAccountSet,
                             CardUserInput, CardUserSet, People,
                             PeopleAccounts, PeopleAmazonAccounts,
                             PeopleCardUsers, PeopleOrder,
                             PeopleRoleSet,
                             PeopleRolesSaved,
                             PeopleRuleEnabled, PeopleRuleInput,
                             PeopleRuleSaved, PeopleRules, PeopleSaved,
                             PersonAdd, PersonEdit, PersonRemoved,
                             PersonSaved, TxnPeopleInput, TxnPeopleSet)
from .security import limit


@contextlib.contextmanager
def _words():
    try:
        yield
    except _people.PeopleError as e:
        raise HTTPException(e.status, str(e)) from None


# Every people door shares one per-address write budget. A count (a
# dry run) saves nothing, and the bill form takes one per store the bill
# pays as soon as a person is picked, so counts have their own, larger
# budget: naming whose the bills are never spends the writes dry.
_people_write = limit("people", 120, 3600)
_people_count = limit("people_count", 600, 3600)


def _people_rate(request: Request, body: Fields = Depends(json_fields)):
    """The budget a door with a dry run charges: the count's or the
    write's, by the body it was sent."""
    (_people_count if body.flag("dry_run", False) else _people_write)(
        request)


def _listing(conn) -> dict:
    shown = _people.shown(conn)
    out = {"people": _people.list_people(conn),
           **_people.role_listing(conn),
           "shown": shown,
           "palette": list(_people.PALETTE),
           "bounds": {"name_max": _people.NAME_MAX,
                      "live_max": _people.LIVE_MAX}}
    # what the short setup would still ask: only while by person is shown
    if shown:
        out["open"] = {"accounts": _people.open_accounts(conn),
                       "card_users": _people.open_card_users(conn)}
    return out


@router.get("/people")
@documented(response=People)
def people_list(user: dict = Depends(_user())):
    conn = _conn(user)
    try:
        return _listing(conn)
    finally:
        conn.close()


@router.post("/people", dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PersonSaved, body=PersonAdd)
def people_add(user: dict = Depends(_user()),
               body: Fields = Depends(json_fields)):
    _may_edit(user)
    demoguard.deny(user)
    name = body.text("name", 200, strip=False)
    colour = body.text("colour", 20)
    conn = _conn(user)
    try:
        with _words():
            person, second = _people.add_counted(conn, name, colour)
            return {"ok": True, "person": person, "setup": second}
    finally:
        conn.close()


@router.post("/people/order",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PeopleSaved, body=PeopleOrder)
def people_order(user: dict = Depends(_user()),
                 body: Fields = Depends(json_fields)):
    _may_edit(user)
    demoguard.deny(user)
    ids = body.list_of("ids", str, _people.TOTAL_MAX) or []
    conn = _conn(user)
    try:
        with _words():
            _people.reorder(conn, list(ids))
        return {"ok": True, **_listing(conn)}
    finally:
        conn.close()


@router.post("/people/roles", dependencies=[Depends(_people_rate)])
@documented(response=PeopleRolesSaved, body=PeopleRoleSet)
def people_roles(user: dict = Depends(_user()),
                 body: Fields = Depends(json_fields)):
    _may_edit(user)
    demoguard.deny(user)
    dry_run = bool(body.flag("dry_run", False))
    kw = _role_request(body)
    conn = _conn(user)
    try:
        with _words():
            got = _people.change_roles(conn, dry_run=dry_run, **kw)
        out = {"ok": True, **_listing(conn)}
        if dry_run:
            n = _pay_moved(conn, got)
            out.update(saved=False, would_move=n, would_move_text=(
                "No pay deposit changes person." if not n else
                "1 pay deposit changes person." if n == 1 else
                f"{n} pay deposits change person."))
        return out
    finally:
        conn.close()


def _pay_moved(conn, change: dict) -> int:
    """How many pay deposits a role change moves to another person: every
    deposit answered as a role's pay, decided with the timelines as they
    are and as the change leaves them. Read with no lock."""
    from ..engine import attribution, paychecks
    first = conn.execute("SELECT min(date) AS d FROM transactions "
                         "WHERE removed = 0 AND amount < 0").fetchone()["d"]
    if first is None or not _people.shown(conn):
        return 0
    today = _people._today(conn)
    memo: dict = {}
    pay = paychecks.deposit_people(
        conn, range(first.year, today.year + 1), today, memo=memo)
    ids = sorted(t for t, said in pay.items() if said in _people.ROLES)
    was = attribution.context(
        conn, roles={r: list(b) for r, (b, _a) in change.items()}, memo=memo)
    now = attribution.context(
        conn, roles={r: list(a) for r, (_b, a) in change.items()}, memo=memo)
    n = 0
    for i in range(0, len(ids), attribution.BATCH):
        chunk = ids[i:i + attribution.BATCH]
        n += len(attribution.moved(
            attribution.shares_for(conn, chunk, ctx=was),
            attribution.shares_for(conn, chunk, ctx=now)))
    return n


def _role_from(body: Fields, key: str):
    """A step's `from`: left out, "start", or an ISO date."""
    v = body.text(key, 10)
    if not v:
        return None
    if v == _people.START:
        return _people.START
    return body.date(key, msg=f'{key} is "start" or a date')


def _role_member(body: Fields, key: str):
    v = body.ident(key, 64)
    if v in ("", "none"):
        return None
    return str(_people.parse_id(v))


def _role_request(body: Fields) -> dict:
    """The body as change_roles' arguments: one step, a swap, or the older
    two-role form (no `role`), which compares with today's holder instead
    of a version."""
    if body.present("swap_from"):
        frm = _role_from(body, "swap_from")
        if frm is None:
            raise HTTPException(400, 'swap_from is "start" or a date')
        seen = {r: body.text(f"seen_{r}", 64) for r in _people.ROLES}
        if not all(seen.values()):
            raise HTTPException(400, _people.NO_SEEN)
        return {"swap": frm, "seen": seen}
    if not body.present("role"):
        if not any(body.present(r) for r in _people.ROLES):
            raise HTTPException(400, "send a role and who holds it, or "
                                     "swap_from")
        old = {}
        for r in _people.ROLES:
            if body.present(r):
                with _words():
                    old[r] = _role_member(body, r)
        return {"old": old}
    role = body.one_of("role", _people.ROLES, required=True)
    seen = body.text("seen", 64)
    if not seen:
        raise HTTPException(400, _people.NO_SEEN)
    if body.present("to"):
        if body.present("member"):
            raise HTTPException(400, "send member (who holds the role) or "
                                     "to (a move's new date), not both")
        frm = _role_from(body, "from")
        to = body.date("to", msg="to must be a date")
        if not isinstance(frm, dt.date) or to is None:
            raise HTTPException(400, "a move's date changes from the date "
                                     "it has (from) to a new one (to)")
        return {"steps": [_people.redate(role, frm, to)],
                "seen": {role: seen}}
    if not body.present("member"):
        raise HTTPException(400, "send member: a person's id, or null for "
                                 "no one")
    with _words():
        member = _role_member(body, "member")
    return {"steps": [_people.assign(role, member,
                                     _role_from(body, "from"))],
            "seen": {role: seen}}


# ---- whose each charge is: hand edits, rules and account defaults ------
# Every decision is attribution.shares_for's, made when a row is read;
# these doors only record what a person said, and a rule's or a default's
# door says how many charges it moves (attribution.moved).
#
# Each door takes its locks in the one order (specs/person-attribution.md,
# "Locks"): a charge's pairing lock first, then the people lock through
# people.lock_for_request (bounded: a restore holding it answers "busy"),
# then the rows. Under the people lock it checks that by person is shown
# (two active people) and that the people it names are live — a tab left
# open while someone was archived is refused with words. Nothing is
# counted while the people lock is held: a count runs before it.

def _shares_body(conn, split, has_member: bool, member: str, *,
                 live: bool = True):
    """{people: [{member, pct}]} or {member}: the parts, refused with
    words unless they add to exactly 100. `live` refuses an archived
    person (asked again under the people lock)."""
    from ..engine import attribution
    if split is not None:
        return attribution.parse_shares(conn, split, live=live)
    if has_member:
        return attribution.parse_shares(
            conn, [{"member": member or None, "pct": 100}], live=live)
    raise HTTPException(400, "send people (a list of {member, pct}) or a "
                             "member")


# A store receipt's lines are the receipt's reading, rewritten on every
# match run: a person says whose the whole charge is there, never a line.
_STORE_LINES = ("this charge's lines come from a store receipt — say whose "
                "the whole charge is instead")


def _edit_line(conn, live: str, line: int, stored) -> None:
    """Write (or, with `stored` None, clear) one line's people. Called
    under the people lock; the charge's row is held next, as every writer
    of a split's lines holds it (a re-split, a removal, the stale sweep),
    so the line read here is the line written — never one deleted and
    written again meanwhile, answered "saved" for nothing."""
    conn.execute("SELECT 1 FROM transactions WHERE id = %s FOR UPDATE",
                 (live,))
    src = conn.execute("SELECT source FROM transaction_splits WHERE "
                       "txn_id = %s AND line = %s", (live, line)).fetchone()
    if not src:
        raise HTTPException(404, "no such split line")
    if src["source"] != "user":
        raise HTTPException(409, _STORE_LINES)
    cur = conn.execute("UPDATE transaction_splits SET people = %s "
                       "WHERE txn_id = %s AND line = %s", (stored, live, line))
    if not cur.rowcount:
        raise HTTPException(404, "no such split line")


@router.post("/transactions/{txn_id:path}/people",
             dependencies=[Depends(limit("txn_people", 600, 3600))])
@documented(response=TxnPeopleSet, body=TxnPeopleInput)
def txn_people_set(txn_id: str, user: dict = Depends(_user()),
                   body: Fields = Depends(json_fields)):
    """A person's hand edit of whose a charge is — the whole charge, or
    one line of a split the person made. It outranks every rule: no rule
    change moves it."""
    from ..engine import attribution
    from . import api_ledger
    _may_edit(user)
    line = body.int_in("line", 0, 10_000) or 0
    split = body.opaque_rows("people", 10)
    has_member, member = body.present("member"), body.ident("member", 64)
    conn = _conn(user)
    try:
        with _words():
            # the body's shape is judged before any lock; whether the
            # people it names are live is judged under the people lock
            _shares_body(conn, split, has_member, member, live=False)
            with conn.transaction():
                live = api_ledger._live_txn_for_edit(conn, txn_id)
                if not live:
                    raise HTTPException(404, "transaction not found")
                _people.lock_for_request(conn)
                _people.require_shown(conn)
                parts = _shares_body(conn, split, has_member, member)
                stored = jsonb(attribution.stored_shares(parts))
                if line:
                    _edit_line(conn, live, line, stored)
                else:
                    conn.execute("UPDATE transactions SET people_override "
                                 "= %s WHERE id = %s", (stored, live))
            return {"ok": True, "id": live,
                    "people": attribution.row_people(conn, [live]).get(live)}
    finally:
        conn.close()


@router.delete("/transactions/{txn_id:path}/people",
               dependencies=[Depends(limit("txn_people", 600, 3600))])
@documented(response=TxnPeopleSet)
def txn_people_clear(txn_id: str, line: int = 0,
                     user: dict = Depends(_user())):
    """Clear a hand edit: the rules decide the charge (or the line) again."""
    from ..engine import attribution
    from . import api_ledger
    _may_edit(user)
    if line < 0 or line > 10_000:
        raise HTTPException(400, "line is a split line's number")
    conn = _conn(user)
    try:
        with _words(), conn.transaction():
            live = api_ledger._live_txn_for_edit(conn, txn_id)
            if not live:
                raise HTTPException(404, "transaction not found")
            _people.lock_for_request(conn)
            _people.require_shown(conn)
            if line:
                _edit_line(conn, live, line, None)
            else:
                conn.execute("UPDATE transactions SET people_override = NULL"
                             " WHERE id = %s", (live,))
        return {"ok": True, "id": live,
                "people": attribution.row_people(conn, [live]).get(live)}
    finally:
        conn.close()


# a merchant rule's key is the merchant's id as Postgres prints it; a key
# of any other shape names no merchant (and is never cast to one)
_MERCHANT_KEY = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
_NO_MERCHANT = "a merchant no longer listed"


def _merchant_names(conn, keys) -> dict:
    """{key: name} for the merchant keys that name a listed merchant, in
    one read by id."""
    ids = sorted({k for k in keys if re.fullmatch(_MERCHANT_KEY, k)})
    if not ids:
        return {}
    return {r["id"]: r["name"] for r in conn.execute(
        "SELECT id::text AS id, name FROM merchants "
        "WHERE id = ANY(%s::uuid[])", (ids,))}


def _rule_label(conn, kind: str, key: str) -> str:
    if kind == "merchant":
        return _merchant_names(conn, [key]).get(key, _NO_MERCHANT)
    return key


# Which rules reach no live charge, in one query: a merchant rule whose
# merchant holds none, a category rule whose category no charge or line
# carries. Such a rule is shown as matching nothing, never silently dead.
# Each kind is its own arm with one NOT EXISTS, so the planner runs each
# as an anti-join, whatever the number of rules: the merchant arm compares
# ids as ids, the category arm reads the ledger once and tidies each
# distinct stored category once.
_REACHES_NOTHING = f"""
SELECT r.id FROM person_rules r
 WHERE r.kind = 'merchant' AND NOT EXISTS (
            SELECT 1 FROM transactions t
             WHERE t.removed = 0 AND t.merchant_id =
                   CASE WHEN r.key ~ '{_MERCHANT_KEY}'
                        THEN r.key::uuid END)
UNION ALL
SELECT r.id FROM person_rules r
 WHERE r.kind = 'category' AND NOT EXISTS (
            SELECT 1 FROM (
                SELECT DISTINCT COALESCE(sp.category, t.category_override,
                                         t.category_primary) AS stored
                  FROM transactions t
                  LEFT JOIN transaction_splits sp ON sp.txn_id = t.id
                 WHERE t.removed = 0) c
             WHERE btrim(regexp_replace(replace(c.stored, '_', ' '),
                                        '\\s+', ' ', 'g')) = r.key)"""


def _rule_out(conn, r, names, dead: set, *, label: str | None = None
              ) -> dict:
    """A rule as the list shows it. `label`, when the caller already read
    the store's name, saves reading it again."""
    from ..engine import attribution
    parts = attribution._as_parts(r["shares"]) or ()
    a = attribution.Answer(attribution._fractions(parts), r["kind"], r["id"])
    j = attribution._answer_json(a, names)
    return {"id": str(r["id"]), "kind": r["kind"], "key": r["key"],
            "label": (label if label is not None
                      else _rule_label(conn, r["kind"], r["key"])),
            "people": attribution.stored_shares(parts),
            "enabled": r["enabled"], "words": j["words"],
            "matches_nothing": r["id"] in dead,
            "disabled_reason": r.get("disabled_reason"),
            "reason_seen": bool(r.get("reason_seen")),
            "version": _rule_version(r)}


def _rule_version(r) -> str:
    """What a rule decides, as one short string: its id, key, shares and
    whether it is on. Read from the row itself, so every writer (a door,
    a merge, a fold, a restore) moves it without having to stamp it."""
    raw = json.dumps([str(r["id"]), r["kind"], r["key"], r["shares"],
                      bool(r["enabled"])], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# a change sent from what a tab showed before another tab changed it
_STALE = "This rule changed in another tab — reload to see it as it is now"


def _seen_version(r, version: str) -> None:
    """Refuse a change made from a version the rule no longer has (the
    row `r`, or None when it was deleted). An empty version is an older
    caller's and is not checked."""
    if not version:
        return
    if r is None:
        raise HTTPException(409, "This rule was deleted in another tab — "
                                 "reload to see the rules as they are now")
    if _rule_version(r) != version:
        raise HTTPException(409, _STALE)


def _rule_at(conn, kind: str, key: str, *, lock: bool = False):
    return conn.execute(
        "SELECT id, kind, key, shares, enabled FROM person_rules "
        "WHERE kind = %s AND key = %s" + (" FOR UPDATE" if lock else ""),
        (kind, key)).fetchone()


def _as_seen(conn, kind: str, key: str, version: str, new: bool, *,
             lock: bool = False) -> None:
    """A rule save is made from what the person saw: `version` names the
    rule they edited (deleted or changed since → 409, never recreated),
    `new` an add that must find no rule there."""
    if not version and not new:
        return
    r = _rule_at(conn, kind, key, lock=lock)
    if new and r is not None:
        raise HTTPException(409, "This already has a rule — reload to see "
                                 "it, then change it there")
    if not new:
        _seen_version(r, version)


def _rule_one(conn, rid) -> dict:
    from ..engine import attribution
    r = conn.execute("SELECT id, kind, key, shares, enabled, disabled_reason,"
                     " reason_seen FROM person_rules WHERE id = %s",
                     (rid,)).fetchone()
    dead = {x["id"] for x in conn.execute(
        f"SELECT x.id FROM ({_REACHES_NOTHING}) x WHERE x.id = %s", (rid,))}
    return _rule_out(conn, r, attribution._names(conn), dead)


def _would_move(conn, kind: str, key: str, parts, *, remove=False) -> int:
    """How many charges the rule change moves (attribution.moved): the
    rows the rule's key reaches, decided with the change and without it."""
    from ..engine import attribution
    rules = attribution._rules(conn)
    after = dict(rules)
    rid = rules.get((kind, key), (None,))[0]
    if remove or parts is None:
        after.pop((kind, key), None)
    else:
        after[(kind, key)] = (rid, parts)
    if kind == "merchant":
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM transactions WHERE removed = 0 "
            "AND merchant_id::text = %s", (key,))]
    else:
        ids = [r["id"] for r in conn.execute(
            "SELECT DISTINCT t.id FROM transactions t LEFT JOIN "
            "transaction_splits sp ON sp.txn_id = t.id WHERE t.removed = 0 "
            "AND btrim(regexp_replace(replace(COALESCE(sp.category, "
            "t.category_override, t.category_primary), '_', ' '), "
            "'\\s+', ' ', 'g')) = %s", (key,))]
    # a refund takes its person from its purchase: it moves with it
    ids = attribution.with_followers(conn, ids)
    return attribution.count_moved(conn, ids, before={"rules": rules},
                                   after={"rules": after})


def _rule_row(conn, rid, *, lock: bool = False):
    """The rule a door names, refused 404 when there is none; `lock`
    holds its row (taken after the people lock)."""
    from ..engine import attribution
    r = conn.execute(
        "SELECT id, kind, key, shares, enabled FROM person_rules "
        "WHERE id = %s "
        "AND kind = ANY(%s)" + (" FOR UPDATE" if lock else ""),
        (rid, list(attribution.RULE_KINDS))).fetchone()
    if not r:
        raise HTTPException(404, "no such rule")
    return r


def _merged_words(old: str, into: str) -> str:
    return f"{old} was merged into {into} — change {into}'s person instead"


def _category_carried(conn, key: str) -> bool:
    """Whether any live charge or line carries the category `key` — a read
    of the whole ledger (the category is an expression no index covers),
    so a dry run answers from the read made before the people lock
    (`_merge_seen`); a save reads it again under the lock."""
    return conn.execute(
        f"SELECT 1 FROM ({_REACHES_NOTHING}) x JOIN person_rules p ON "
        "p.id = x.id WHERE p.kind = 'category' AND p.key = %s", (key,)
    ).fetchone() is None


def _cat_note(conn, key: str) -> str | None:
    r = conn.execute(
        "SELECT disabled_reason FROM person_rules WHERE kind = 'category' "
        "AND key = %s", (key,)).fetchone()
    return r["disabled_reason"] if r else None


def _merge_seen(conn, kind: str, key: str):
    """Read before the people lock: for a category rule, its merge note
    and whether the category is still carried; None for a merchant (its
    check is a key read, made under the lock)."""
    from ..engine import attribution
    if kind != "category":
        return None
    key = attribution.category_key(key)
    note = _cat_note(conn, key)
    if not note or not attribution.MERGE_NOTE.match(note):
        return (note, True)
    return (note, _category_carried(conn, key))


def _merged_away(conn, kind: str, key: str, seen=None) -> str | None:
    """The words a rule's door is refused with when the merchant or the
    category the rule names has been merged into another, or None. A
    merged merchant points at its survivor, followed to where it lives
    today; a merged category is one whose rule a merge set aside (its
    note names where it went, kept current as that category merges on)
    and that no charge or line carries any more. Re-enabling or editing
    such a rule would save a rule that decides nothing. Asked under the
    people lock, which every merge holds; `seen` is `_merge_seen`'s read
    from before the lock, used only there."""
    from ..engine import attribution
    if kind == "merchant":
        m = conn.execute("SELECT name, merged_into FROM merchants WHERE "
                         "id::text = %s", (key,)).fetchone()
        if not m or m["merged_into"] is None:
            return None
        from ..engine import merchant_identity
        sid = merchant_identity._survivor(conn, m["merged_into"])
        s = sid and conn.execute("SELECT name FROM merchants WHERE id = %s",
                                 (sid,)).fetchone()
        return _merged_words(m["name"], s["name"] if s else "another store")
    note = _cat_note(conn, key)
    hit = note and attribution.MERGE_NOTE.match(note)
    if not hit:
        return None
    # `seen` only for the read made before the lock (a dry run's answer);
    # under the lock it is read again: a category can come back without
    # any note changing (a re-category, a rename into it, a sync)
    carried = seen[1] if seen is not None else _category_carried(conn, key)
    if carried:
        return None
    return _merged_words(key, hit.group(1))


def _rule_key(conn, kind: str, key: str, seen=None) -> str:
    """The key a rule is stored under. A merchant rule's merchant must be
    listed: checked before the count and again under the people lock,
    because a merge or a fold holding that lock can retire it between."""
    from ..engine import attribution
    if kind == "merchant":
        try:
            mid = str(_people.parse_id(key))
        except _people.PeopleError:
            raise HTTPException(400, "a merchant rule names a merchant id")
        if not conn.execute("SELECT 1 FROM merchants WHERE id = %s",
                            (mid,)).fetchone():
            raise HTTPException(404, "That store is no longer listed — "
                                     "delete this rule instead")
        gone = _merged_away(conn, "merchant", mid)
        if gone:
            raise HTTPException(409, gone)
        return mid
    key = attribution.category_key(key)
    if not key:
        raise HTTPException(400, "a category rule names a category")
    gone = _merged_away(conn, "category", key, seen)
    if gone:
        raise HTTPException(409, gone)
    return key


def _one_answer(r) -> str | None:
    """A store rule's answer as one value: a person's id, "shared", or
    None for no rule in force or a split between people."""
    from ..engine import attribution
    if r is None or not r["enabled"]:
        return None
    parts = attribution._as_parts(r["shares"]) or ()
    if len(parts) != 1:
        return None
    return str(parts[0][0]) if parts[0][0] else attribution.SHARED


def _split_answer(r) -> tuple | None:
    """A rule in force that splits between people, as its parts in one
    order (so two rules saying the same split compare equal), else None."""
    from ..engine import attribution
    if r is None or not r["enabled"]:
        return None
    parts = attribution._as_parts(r["shares"]) or ()
    if len(parts) < 2:
        return None
    return tuple(sorted(((str(m) if m else "", p) for m, p in parts)))


# The distinct stored categories of live rows and split lines. The rows'
# are read by stepping through the category index (migration 250) from
# one category to the next — a lookup per distinct category, however
# many rows carry each — rather than grouping every live row; the index
# keys the same expression under the same `removed = 0`, so the planner
# can use it. It is a CASE and not COALESCE because under row-level
# security a comparison bounds an index scan only when the planner can
# prove it leaks nothing, which it does for CASE but not for COALESCE.
# Split lines are few and read whole.
_CAT = ("CASE WHEN t.category_override IS NOT NULL "
        "THEN t.category_override ELSE t.category_primary END")
_STORED_CATEGORIES = f"""
WITH RECURSIVE step AS (
    (SELECT {_CAT} AS c FROM transactions t
      WHERE t.removed = 0 AND {_CAT} IS NOT NULL ORDER BY 1 LIMIT 1)
    UNION ALL
    SELECT (SELECT {_CAT} FROM transactions t
             WHERE t.removed = 0 AND {_CAT} > step.c ORDER BY 1 LIMIT 1)
      FROM step WHERE step.c IS NOT NULL)
SELECT c FROM step WHERE c IS NOT NULL
UNION
SELECT sp.category FROM transaction_splits sp
  JOIN transactions t ON t.id = sp.txn_id WHERE t.removed = 0"""


def _pool_categories(conn, bills) -> dict[str, list[str]]:
    """{payee: the category rule keys its payments carry} for each bill
    that is a category pool (an envelope counting every charge of its
    category) — the keys a "whose bill is this" names when the bill pays
    no store. A pool compares categories loosely (budget._cat_norm) and a
    rule keys them as stored, so the keys are the stored spellings that
    read as the pool's category; the bill's own spelling where no charge
    carries one yet. One statement however many bills, and none for a
    household with no such bill; it reads the ledger's distinct
    categories by index (`_STORED_CATEGORIES`)."""
    from ..engine import attribution, budget
    from ..engine.compat import as_dict
    want: dict[str, str] = {}
    for b in bills:
        raw = as_dict(b["raw"])
        cat = b.get("category")
        if (raw.get("bill_type") == "envelope" and raw.get("match_category")
                and cat and budget._cat_norm(cat)):
            want[b["payee"]] = cat
    if not want:
        return {}
    norms = {budget._cat_norm(c) for c in want.values()}
    # the distinct stored categories only — a household has a few dozen —
    # read with no per-row spelling work; they are spelled out and
    # compared here. A split charge's own
    # category counts beside its lines', as the pool reads the charge.
    carried: dict[str, set] = {}
    for r in conn.execute(_STORED_CATEGORIES):
        k = attribution.category_key(r["c"])
        if k and budget._cat_norm(k) in norms:
            carried.setdefault(budget._cat_norm(k), set()).add(k)
    return {payee: (sorted(carried.get(budget._cat_norm(cat)) or ())
                    or [attribution.category_key(cat)])
            for payee, cat in want.items()}


def bill_stores(conn, bills) -> dict[str, dict]:
    """Whose each bill is, read from the store rules of the stores it pays
    (a bill names no one: its payments follow their store's rule like any
    charge there). {payee: {"person_stores", "person", "person_state",
    "person_split", "person_categories"}} for `bills` (rows with payee and
    raw; income rows are skipped): each store the bill's identity resolves
    to (budget.bill_merchant_ids), its name, its rule's answer
    (`_one_answer`) and the rule as the rules list shows it (its version
    is what a change sends back). A bill with no store that is a category
    pool (an envelope counting every charge of its category) names its
    category instead: `person_categories`, each with its category rule's
    answer and the rule, read the same way. `person_state` says what the
    stores (else the categories) say together: "person" or "shared"
    (`person` names it) when every rule is on and says it, "unset" when
    none has a rule, else "mixed" — rules that differ, a split or a
    paused rule — so a form never reads "mixed" as "not set". While every
    rule is on and says the same split, `person_split` is its parts and
    the form shows the split instead of "mixed".
    A bill matched by its words alone, no pool, has neither: an empty
    list, "unset". Empty below two people: nothing by person is shown. A
    fixed number of statements however many bills."""
    from ..engine import attribution, budget
    if not _people.shown(conn):
        return {}
    bills = [b for b in bills if (b["amount"] or 0) <= 0]
    ids = budget.bill_merchant_ids(conn, bills)
    every = sorted({i for s in ids.values() if s for i in s})
    # a category is named only by a bill that pays no store
    cats = _pool_categories(
        conn, [b for b in bills if not ids.get(b["payee"] or "")])
    cat_keys = sorted({k for ks in cats.values() for k in ks})
    names, rules, dead = {}, {}, set()
    if every:
        names = {r["id"]: r["name"] for r in conn.execute(
            "SELECT id::text AS id, name FROM merchants "
            "WHERE id::text = ANY(%s)", (every,))}
    if every or cat_keys:
        rows = conn.execute(
            "SELECT id, kind, key, shares, enabled, disabled_reason, "
            "reason_seen FROM person_rules WHERE (kind = 'merchant' "
            "AND key = ANY(%s)) OR (kind = 'category' AND key = ANY(%s))",
            (every, cat_keys)).fetchall()
        rules = {(r["kind"], r["key"]): r for r in rows}
        if rows:
            dead = {r["id"] for r in conn.execute(
                f"SELECT d.id FROM ({_REACHES_NOTHING}) d "
                "WHERE d.id = ANY(%s)", ([r["id"] for r in rows],))}
    who = attribution._names(conn) if rules else {}
    out: dict[str, dict] = {}
    for b in bills:
        mine = sorted(ids.get(b["payee"] or "") or (),
                      key=lambda i: (names.get(i, "").lower(), i))
        label = {i: names.get(i) or "a merchant no longer listed"
                 for i in mine}
        stores = [{"merchant_id": i, "name": label[i],
                   "answer": _one_answer(rules.get(("merchant", i))),
                   "rule": (_rule_out(conn, rules[("merchant", i)], who,
                                      dead, label=label[i])
                            if ("merchant", i) in rules else None)}
                  for i in mine]
        pool = [{"category": k,
                 "answer": _one_answer(rules.get(("category", k))),
                 "rule": (_rule_out(conn, rules[("category", k)], who, dead,
                                    label=k)
                          if ("category", k) in rules else None)}
                for k in cats.get(b["payee"] or "") or ()]
        named = stores or pool
        kind = "merchant" if stores else "category"
        key = "merchant_id" if stores else "category"
        said = {s["answer"] for s in named}
        splits = {_split_answer(rules.get((kind, s[key]))) for s in named}
        split = None
        if not any(s["rule"] for s in named):
            state = "unset"
        elif len(said) == 1 and None not in said:
            state = "shared" if said == {attribution.SHARED} else "person"
        else:
            # a split reads "mixed" to a client that knows no splits; one
            # every rule agrees on is said beside it
            state = "mixed"
            if len(splits) == 1 and None not in splits:
                split = named[0]["rule"]["people"]
        out[b["payee"]] = {
            "person_stores": stores, "person_state": state,
            "person": (next(iter(said)) if state in ("person", "shared")
                       else None)}
        if split:
            out[b["payee"]]["person_split"] = split
        if pool:
            out[b["payee"]]["person_categories"] = pool
    return out


@router.get("/people/rules")
@documented(response=PeopleRules)
def people_rules(user: dict = Depends(_user())):
    from ..engine import attribution
    conn = _conn(user)
    try:
        # below two active people nothing by person is listed
        if not _people.shown(conn):
            return {"rules": []}
        names = attribution._names(conn)
        dead = {r["id"] for r in conn.execute(_REACHES_NOTHING)}
        rows = conn.execute(
            "SELECT id, kind, key, shares, enabled, disabled_reason, "
            "reason_seen FROM person_rules WHERE kind = ANY(%s) "
            "ORDER BY kind, key",
            (list(attribution.RULE_KINDS),)).fetchall()
        stores = _merchant_names(
            conn, [r["key"] for r in rows if r["kind"] == "merchant"])
        return {"rules": [
            _rule_out(conn, r, names, dead,
                      label=(stores.get(r["key"], _NO_MERCHANT)
                             if r["kind"] == "merchant" else r["key"]))
            for r in rows]}
    finally:
        conn.close()


@router.post("/people/rules",
             dependencies=[Depends(_people_rate)])
@documented(response=PeopleRuleSaved, body=PeopleRuleInput)
def people_rule_set(user: dict = Depends(_user()),
                    body: Fields = Depends(json_fields)):
    """Set the rule for one merchant or category. With dry_run, only how
    many charges it would move; saved, it decides all history at once
    (whose a row is is decided when it is read)."""
    from ..engine import attribution
    _may_edit(user)
    demoguard.deny(user)
    kind = body.one_of("kind", attribution.RULE_KINDS)
    raw_key = body.ident("key", 200)
    dry = bool(body.flag("dry_run", False))
    enabled = body.flag("enabled", True)
    split = body.opaque_rows("people", 10)
    has_member, member = body.present("member"), body.ident("member", 64)
    # the rule as the person saw it (an edit), or an add that finds none
    version = body.ident("version", 64)
    new = bool(body.flag("new", False))
    if new and version:
        raise HTTPException(400, "send version (an edit) or new (an add), "
                                 "not both")
    conn = _conn(user)
    try:
        with _words():
            merge_seen = _merge_seen(conn, kind, raw_key)
            key = _rule_key(conn, kind, raw_key, merge_seen)
            _as_seen(conn, kind, key, version, new)
            if dry:
                _people.require_shown(conn)
            parts = _shares_body(conn, split, has_member, member,
                                 live=False)
            # counted before the people lock, never under it
            moving = _would_move(conn, kind, key,
                                 parts if enabled else None)
            if dry:
                return {"ok": True, "saved": False, "would_move": moving,
                        "rule": None}
            with conn.transaction():
                _people.lock_for_request(conn)
                _people.require_shown(conn)
                key = _rule_key(conn, kind, raw_key)
                _as_seen(conn, kind, key, version, new, lock=True)
                parts = _shares_body(conn, split, has_member, member)
                r = conn.execute(
                    "INSERT INTO person_rules (kind, key, shares, enabled) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT (tenant_id, kind, "
                    "key) DO UPDATE SET shares = EXCLUDED.shares, enabled = "
                    "EXCLUDED.enabled, disabled_reason = NULL, "
                    "updated_at = now() RETURNING id",
                    (kind, key, jsonb(attribution.stored_shares(parts)),
                     enabled)).fetchone()
            return {"ok": True, "saved": True, "would_move": moving,
                    "rule": _rule_one(conn, r["id"])}
    finally:
        conn.close()


@router.post("/people/rules/{rule_id}/enabled",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PeopleRuleSaved, body=PeopleRuleEnabled)
def people_rule_enabled(rule_id: str, user: dict = Depends(_user()),
                        body: Fields = Depends(json_fields)):
    from ..engine import attribution
    _may_edit(user)
    demoguard.deny(user)
    on = body.flag("enabled")
    if on is None:
        raise HTTPException(400, "enabled must be true or false")
    version = body.ident("version", 64)
    conn = _conn(user)
    try:
        with _words():
            rid = _people.parse_id(rule_id)
            seen = _rule_row(conn, rid)
            _seen_version(seen, version)
            # counted before the people lock, never under it
            moving = _would_move(conn, seen["kind"], seen["key"],
                                 attribution._as_parts(seen["shares"])
                                 if on else None)
            with conn.transaction():
                _people.lock_for_request(conn)
                _people.require_shown(conn)
                held = _rule_row(conn, rid, lock=True)
                _seen_version(held, version)
                # switching a rule on whose merchant or category was merged
                # away would save a rule that decides nothing
                gone = on and _merged_away(conn, held["kind"], held["key"])
                if gone:
                    raise HTTPException(409, gone)
                conn.execute(
                    "UPDATE person_rules SET enabled = %s, disabled_reason ="
                    " NULL, updated_at = now() WHERE id = %s", (on, rid))
            return {"ok": True, "saved": True, "would_move": moving,
                    "rule": _rule_one(conn, rid)}
    finally:
        conn.close()


@router.post("/people/rules/{rule_id}/seen",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PeopleRuleSaved)
def people_rule_seen(rule_id: str, user: dict = Depends(_user())):
    """The person has seen why a merge turned this rule off: the Doctor
    stops naming it; the rule and its reason stay as they are."""
    _may_edit(user)
    demoguard.deny(user)
    conn = _conn(user)
    try:
        with _words():
            rid = _people.parse_id(rule_id)
            with conn.transaction():
                _people.lock_for_request(conn)
                _people.require_shown(conn)
                if not conn.execute("UPDATE person_rules SET reason_seen = "
                                    "true WHERE id = %s RETURNING id",
                                    (rid,)).fetchone():
                    raise HTTPException(404, "no such rule")
            return {"ok": True, "saved": True, "would_move": 0,
                    "rule": _rule_one(conn, rid)}
    finally:
        conn.close()


@router.delete("/people/rules/{rule_id}",
               dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PeopleRuleSaved)
def people_rule_delete(rule_id: str, user: dict = Depends(_user()),
                       version: str = ""):
    """Remove a rule. `version`, the one the list showed: a rule changed
    since is refused 409 and stays."""
    _may_edit(user)
    demoguard.deny(user)
    conn = _conn(user)
    try:
        with _words():
            rid = _people.parse_id(rule_id)
            seen = _rule_row(conn, rid)
            _seen_version(seen, version[:64])
            # counted before the people lock, never under it
            moving = _would_move(conn, seen["kind"], seen["key"], None,
                                 remove=True)
            with conn.transaction():
                _people.lock_for_request(conn)
                _people.require_shown(conn)
                _seen_version(_rule_row(conn, rid, lock=True), version[:64])
                conn.execute("DELETE FROM person_rules WHERE id = %s", (rid,))
            return {"ok": True, "saved": True, "would_move": moving,
                    "rule": None}
    finally:
        conn.close()


@router.get("/people/accounts")
@documented(response=PeopleAccounts)
def people_accounts(user: dict = Depends(_user())):
    """Every account that can have a person, with its state. The setup's
    first step and the Household card's account list are this list."""
    conn = _conn(user)
    try:
        if not _people.shown(conn):
            return {"shown": False}
        return {"shown": True, "accounts": _people.account_states(conn)}
    finally:
        conn.close()


def _account_would_move(conn, group: list[str], member) -> int:
    """How many charges on the linked group's accounts change person when
    the group is given `member`: every member then holds it, so the group
    reads it. Counted before the people lock."""
    from ..engine import attribution
    now = _people.group_person(conn, group)
    before = {a: now.get(a, _people.NEVER_ANSWERED).member for a in group}
    after = {a: member for a in group}
    ids = attribution.with_followers(conn, [r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE removed = 0 AND "
        "account_id = ANY(%s)", (group,))])
    return attribution.count_moved(conn, ids, before={"defaults": before},
                                   after={"defaults": after})


@router.post("/accounts/{account_id:path}/person",
             dependencies=[Depends(_people_rate)])
@documented(response=AccountPersonSet, body=AccountPersonInput)
def account_person_set(account_id: str, user: dict = Depends(_user()),
                       body: Fields = Depends(json_fields)):
    """The person a charge on this account belongs to when nothing more
    specific says (a member id, or null / "shared" for Shared on purpose),
    for the account's whole linked group. With dry_run, only how many
    charges it would move; with count false, saved at once, uncounted."""
    _may_edit(user)
    demoguard.deny(user)
    raw = body.ident("member", 64)
    dry = bool(body.flag("dry_run", False))
    count = body.flag("count", True)
    if dry and not count:
        raise HTTPException(400, "a dry run is a count — leave count out")
    conn = _conn(user)
    try:
        with _words():
            if dry:
                _people.require_shown(conn)
            ((member, _pct),) = _shares_body(conn, None, True, raw,
                                             live=False)
            if not conn.execute("SELECT 1 FROM accounts WHERE id = %s",
                                (account_id,)).fetchone():
                raise HTTPException(404, "account not found")
            group = _people.link_members(conn, account_id)
            # counted before the people lock, never under it
            moving = (_account_would_move(conn, group, member)
                      if count else None)
            if dry:
                m = _people.group_person(conn, [account_id]).get(
                    account_id, _people.NEVER_ANSWERED).member
                return {"ok": True, "saved": False, "would_move": moving,
                        "member": str(m) if m else None}
            # the person and when it was answered move as one pair, on
            # every member of the group: Shared saved here is Shared on
            # purpose
            wrote = _people.set_account_person(conn, account_id, member)
            # a link or unlink between the count and the lock changed the
            # group: the count was of another group, so none is claimed
            if wrote != group:
                moving = None
            return {"ok": True, "saved": True, "would_move": moving,
                    "member": str(member) if member else None}
    finally:
        conn.close()


# ---- who uses each card ------------------------------------------------

@router.get("/people/card-users")
@documented(response=PeopleCardUsers)
def people_card_users(user: dict = Depends(_user())):
    """Every card user the app has found on a card the household counts,
    named or not — the setup's second step and the Household card's list.
    A card user is shown by its letter on its card, never by name."""
    conn = _conn(user)
    try:
        if not _people.shown(conn):
            return {"shown": False}
        known = _people.card_users_known_from(conn)
        return {"shown": True, "card_users": _people.card_user_states(conn),
                "known_from": known.isoformat() if known else None}
    finally:
        conn.close()


@router.post("/people/card-users",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=CardUserSet, body=CardUserInput)
def people_card_user_set(user: dict = Depends(_user()),
                         body: Fields = Depends(json_fields)):
    """Say who a card user is (a member id, or null / "shared" for Shared
    on purpose), once for the card: any copy of a linked card may be
    named, and the answer is the whole card's."""
    _may_edit(user)
    demoguard.deny(user)
    account_id = body.ident("account_id", 200)
    token = body.ident("token", 64)
    raw = body.ident("member", 64)
    if not account_id or not token:
        raise HTTPException(400, "send the card's account_id and the card "
                                 "user's token")
    conn = _conn(user)
    try:
        with _words():
            ((member, _pct),) = _shares_body(conn, None, True, raw,
                                             live=False)
            _people.set_card_user(conn, account_id, token, member)
            return {"ok": True, "saved": True,
                    "member": str(member) if member else None}
    finally:
        conn.close()


# ---- whose each Amazon account is -------------------------------------

@router.get("/people/amazon-accounts")
@documented(response=PeopleAmazonAccounts)
def people_amazon_accounts(user: dict = Depends(_user())):
    """Every Amazon account the household's orders came from, named or
    not — the Household card's list, the accounts not named yet first."""
    conn = _conn(user)
    try:
        if not _people.shown(conn):
            return {"shown": False}
        # the versions are read before the list: a save landing between
        # the two reads then makes the version older than the row shown
        # (a reload asked for), never newer (an overwrite let through)
        kept = {r["key"]: r for r in conn.execute(
            _AMAZON_ROWS, (_people.AMAZON_KIND,))}
        accounts = _people.amazon_account_states(conn)
        for a in accounts:
            a["version"] = _amazon_version(kept.get(a["account"]))
        return {"shown": True, "amazon_accounts": accounts}
    finally:
        conn.close()


_AMAZON_ROWS = ("SELECT key, shares, starts_on, enabled FROM person_rules "
                "WHERE kind = %s")


def _amazon_version(r) -> str:
    """An Amazon account's answer as one short string: its person, the
    day it starts and whether it is on, or none kept yet. Read from the
    rule row itself, so every writer (this door, a restore) moves it."""
    raw = json.dumps(None if r is None else
                     [r["shares"], r["starts_on"], bool(r["enabled"])],
                     sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _amazon_seen(conn, account: str, version: str, *,
                 lock: bool = False) -> None:
    """Refuse a save made from an answer the account no longer has: the
    two halves (person, start day) are saved together, so a tab that
    fills in the half it did not edit from an old list would undo a
    change made elsewhere. An empty version is an older caller's and is
    not checked."""
    if not version:
        return
    r = conn.execute(_AMAZON_ROWS + " AND key = %s"
                     + (" FOR UPDATE" if lock else ""),
                     (_people.AMAZON_KIND, account)).fetchone()
    if _amazon_version(r) != version:
        raise HTTPException(409, "This Amazon account's answer changed in "
                                 "another tab — reload to see it as it is "
                                 "now")


def _amazon_would_move(conn, account: str, parts, starts=None) -> int:
    """How many charges change person when the Amazon account `account`
    is named `parts` from the day `starts` (None: every order): the charges matched to its orders, and the credits
    that may give one of them back (same account and merchant), decided
    with the change and without it. Counted before the people lock."""
    from ..engine import attribution
    rules = attribution._rules(conn)
    after = dict(rules)
    key = (attribution.AMAZON, account)
    after[key] = (rules.get(key, (None,))[0], parts, starts)
    ids = attribution.with_followers(conn, [r["id"] for r in conn.execute(
        "SELECT t.id FROM transactions t JOIN amazon_matches m ON "
        "m.transaction_id = t.id JOIN amazon_orders o ON o.dedup_key = "
        "m.dedup_key WHERE t.removed = 0 AND o.account = %s", (account,))])
    return attribution.count_moved(conn, ids, before={"rules": rules},
                                   after={"rules": after})


@router.post("/people/amazon-accounts",
             dependencies=[Depends(_people_rate)])
@documented(response=AmazonAccountSet, body=AmazonAccountInput)
def people_amazon_account_set(user: dict = Depends(_user()),
                              body: Fields = Depends(json_fields)):
    """Say whose an Amazon account is (a member id, or null / "shared"
    for Shared on purpose): every charge matched to one of its orders is
    theirs — from the day `starts` (YYYY-MM-DD) when sent, the earlier
    orders decided as if the account were not named; null or absent, every
    order. With dry_run, only how many charges it would move."""
    _may_edit(user)
    demoguard.deny(user)
    account = _people.amazon_label(body.text("account", 200, strip=False))
    raw = body.ident("member", 64)
    starts = body.date("starts", msg="the start day must be a date "
                       "(YYYY-MM-DD)")
    dry = bool(body.flag("dry_run", False))
    # the answer as the person saw it; checked again under the people lock
    version = body.ident("version", 64)
    if not account:
        raise HTTPException(400, "send the Amazon account")
    conn = _conn(user)
    try:
        with _words():
            _amazon_seen(conn, account, version)
            if dry:
                _people.require_shown(conn)
            # a dry run refuses an archived person as the save does; the
            # save asks again under the people lock
            parts = _shares_body(conn, None, True, raw, live=dry)
            # counted before the people lock, never under it
            moving = _amazon_would_move(conn, account, parts, starts)
            ((member, _pct),) = parts
            if dry:
                return {"ok": True, "saved": False, "would_move": moving,
                        "member": str(member) if member else None,
                        "starts": starts.isoformat() if starts else None}
            # the people lock, then the account's rule row, then the save
            # (set_amazon_account takes the same lock again, held already)
            with conn.transaction():
                _people.lock_for_request(conn)
                _amazon_seen(conn, account, version, lock=True)
                _people.set_amazon_account(conn, account, member, starts)
                saved = _amazon_version(conn.execute(
                    _AMAZON_ROWS + " AND key = %s",
                    (_people.AMAZON_KIND, account)).fetchone())
            return {"ok": True, "saved": True, "would_move": moving,
                    "member": str(member) if member else None,
                    "starts": starts.isoformat() if starts else None,
                    "version": saved}
    finally:
        conn.close()


# The doors naming one person by id come last: /people/{person_id} would
# otherwise take the fixed paths above (/people/rules, /people/card-users,
# /people/amazon-accounts) as an id.

@router.post("/people/{person_id}",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PersonSaved, body=PersonEdit)
def people_edit(person_id: str, user: dict = Depends(_user()),
                body: Fields = Depends(json_fields)):
    _may_edit(user)
    demoguard.deny(user)
    # a field sent blank is refused by the rule (a name is needed), never
    # read as "left as it was"; only a field left out is
    name = (body.text("name", 200, strip=False)
            if body.present("name") else None)
    colour = body.text("colour", 20) if body.present("colour") else None
    conn = _conn(user)
    try:
        with _words():
            return {"ok": True, "person": _people.update(
                conn, person_id, name=name, colour=colour)}
    finally:
        conn.close()


@router.post("/people/{person_id}/archive",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PersonSaved)
def people_archive(person_id: str, user: dict = Depends(_user())):
    _may_edit(user)
    demoguard.deny(user)
    conn = _conn(user)
    try:
        with _words():
            return {"ok": True, "person": _people.archive(conn, person_id)}
    finally:
        conn.close()


@router.post("/people/{person_id}/unarchive",
             dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PersonSaved)
def people_unarchive(person_id: str, user: dict = Depends(_user())):
    _may_edit(user)
    demoguard.deny(user)
    conn = _conn(user)
    try:
        with _words():
            person, second = _people.unarchive_counted(conn, person_id)
            return {"ok": True, "person": person, "setup": second}
    finally:
        conn.close()


@router.delete("/people/{person_id}",
               dependencies=[Depends(limit("people", 120, 3600))])
@documented(response=PersonRemoved)
def people_remove(person_id: str, user: dict = Depends(_user())):
    _may_edit(user)
    demoguard.deny(user)
    conn = _conn(user)
    try:
        with _words():
            _people.remove(conn, person_id)
        return {"ok": True}
    finally:
        conn.close()
