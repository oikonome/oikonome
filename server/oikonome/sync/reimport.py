"""Re-importing a file after the importer's reading of it changed.

A file row's id is a hash of account|date|signed cents|masked name plus
its occurrence among identical rows (base.FileImportIds). When a rule
changes how a line is read — the sign a Debit/Credit column gives, the
year a statement's January line falls in, the sign a statement line's
wording or running balance gives — re-importing the same file computes a
new id for that line, and the upsert would add the corrected row beside
the one the earlier reading stored: the money counted twice, once each
way, or once in each year.

The repair here is deliberately narrow. The earlier id is recomputed
exactly (never guessed from content), the stored row must be proved to be
the same printed line, and the row is then RE-KEYED to the new id
(adopt.rewrite_txn_ids: the row and everything pointing at it move, the
old id stops existing). Keeping the old id instead would leave it on a
corrected row while it is also the new-rule id of a real, different line
— a refund and a purchase of one amount on one day, or last year's
January line — and a later file holding that line would upsert onto the
corrected row and overwrite it.

One reading is not repaired by a re-key: a statement name an earlier PDF
library spaced differently (pdfimport._adopt_respelled) leaves the stored
row where it is, name and id together, unless the spacing had also
changed its sign.

Where an earlier re-import already added the corrected row beside the old
one, the old one is retired onto it (adopt._retire_twin), carrying every
note, receipt and override across.
"""

from __future__ import annotations

import json
from collections import deque

from .base import (STOOD_IN_KEY, file_id_pattern, held_forms,
                   mask_file_raw)


def _cents(x) -> int | None:
    try:
        return round(float(x) * 100)
    except (TypeError, ValueError):
        return None


def _public(raw) -> dict | None:
    """raw without the keys the app adds after the import (batch tags,
    feed notes, enrichment markers — every one starts with '_'), in the
    shape JSONB gives back: a None key is "null", a tuple is a list."""
    if not isinstance(raw, dict):
        return None
    shaped = json.loads(json.dumps(raw, default=str))
    return {k: v for k, v in shaped.items() if not str(k).startswith("_")}


def same_line_raw(stored_raw, new_raw, name, merchant) -> bool:
    """True when a stored file row was read from the very cells `new_raw`
    holds. raw is the whole scrubbed source row, date and printed amount
    cells included, so equal raw is the same printed line. Both sides are
    masked before they are compared: the new one as the upsert will, and the
    stored one too, since it may have been written before the mask learned a
    form the new one is now cut for. A stored raw of an older shape simply
    fails to match, which leaves it alone."""
    a = _public(mask_file_raw(stored_raw, name, merchant))
    b = _public(mask_file_raw(new_raw, name, merchant))
    return a is not None and b is not None and a == b


def batch_owner_list(raw) -> list[str]:
    """The import batches that own a stored row, in the order they own it
    — the one reading every owner check follows (batches.py's SQL spells
    the same three cases):

    - `_batches` is a list: its batch ids. An empty list is a row NO batch
      owns (stored before batches, or by an import without one, and since
      written by imports that only matched it) and stays owned by nobody.
    - `_batches` is absent: a row from before owner lists, owned by the
      single `_batch` tag it carries, if any.
    - `_batches` is anything else: owned by nobody. Reading it as absent
      would hand the row to whichever import last wrote it, and undoing
      that import would delete a row it never added."""
    if not isinstance(raw, dict):
        return []
    if "_batches" not in raw:
        one = raw.get("_batch")
        return [one] if isinstance(one, str) and one else []
    arr = raw["_batches"]
    if not isinstance(arr, list):
        return []
    return list(dict.fromkeys(b for b in arr if isinstance(b, str) and b))


def batch_owners(raw) -> set[str]:
    """`batch_owner_list` as a set."""
    return set(batch_owner_list(raw))


def stored(conn, account_id: str, ids) -> dict[str, dict]:
    """The stored rows on `account_id` among `ids`, by the id asked for.
    A row re-id'd under the household's secret since an earlier import
    stored it answers to the id it was keyed from (base.held_forms), and
    keeps that id under "id" so the caller's proofs read as before; the id
    it is held under is "held_id", which land moves it from and a caller
    that keeps the row where it is must write it under."""
    held = held_forms(conn, ids, account_id)
    if not held:
        return {}
    rows = {r["id"]: dict(r) for r in conn.execute(
        "SELECT id, date, amount, raw, removed, retired_at,"
        "       raw->>'line' AS line"
        "  FROM transactions WHERE account_id = %s AND id = ANY(%s)",
        (account_id, sorted(set(held.values())))).fetchall()}
    return {asked: {**rows[real], "id": asked, "held_id": real}
            for asked, real in held.items() if real in rows}


# How many of a file's lines have their stored rows in memory at once while
# the two are compared (see _stored_by_line)
COMPARED_AT_ONCE = 25


def _stored_by_line(conn, account_id: str, lines):
    """Yield (line, stored rows) for each (line, earlier ids, its own ids)
    of `lines`, in order, passing over a line none of whose earlier ids is
    stored. The rows are what `stored` gives for both kinds of id.

    They are read a few lines at a time and let go of before the next ones:
    a stored row carries its whole source row, and all of a wide file's rows
    decoded at once weigh several times the file, on top of the file being
    imported. Which ids are stored at all is asked first, for ids only, so a
    file no earlier reading touched reads no row."""
    lines = list(lines)
    held = held_forms(conn, [i for _, earlier, _ in lines for i in earlier],
                      account_id)
    lines = [(line, [i for i in earlier if i in held], own)
             for line, earlier, own in lines
             if any(i in held for i in earlier)]
    for at in range(0, len(lines), COMPARED_AT_ONCE):
        part = lines[at:at + COMPARED_AT_ONCE]
        have = stored(conn, account_id,
                      [i for _, earlier, own in part
                       for i in (*earlier, *own)])
        for line, _, _ in part:
            yield line, have


def file_rows_on(conn, account_id: str, prefix: str, dates) -> list[dict]:
    """Every row importer `prefix` holds on `account_id` on any of `dates`,
    live rows first: what a line whose id finds nothing can be compared
    with by content."""
    dates = sorted(set(dates))
    if not dates:
        return []
    return [dict(r) for r in conn.execute(
        "SELECT id, date, amount, name, raw->>'line' AS line"
        "  FROM transactions"
        " WHERE account_id = %s AND id ~ %s AND date = ANY(%s)"
        " ORDER BY removed, id",
        (account_id, file_id_pattern(prefix, plain=True),
         dates)).fetchall()]


def same_file_batches(conn, account_id: str, source: str,
                      unchanged_ids) -> set[str]:
    """The batches that imported this same file before: every `source`
    batch on `account_id` that owns ALL of `unchanged_ids` — the rows of
    this file whose id the reading change did not move, which are
    already stored. Another file (last year's statement) cannot own this
    one's unmoved rows, so ownership of them identifies the file without
    a fingerprint. No unmoved row means no proof, and the set is empty."""
    ids = sorted(set(unchanged_ids))
    if not ids:
        return set()
    rows = conn.execute(
        "SELECT raw FROM transactions WHERE account_id = %s AND id = ANY(%s)",
        (account_id, ids)).fetchall()
    if len(rows) != len(ids):
        return set()
    common: set[str] | None = None
    for r in rows:
        own = batch_owners(r["raw"])
        common = own if common is None else common & own
        if not common:
            return set()
    return {r["id"] for r in conn.execute(
        "SELECT id FROM import_batches"
        " WHERE id = ANY(%s) AND source = %s AND account_id = %s",
        (sorted(common), source, account_id)).fetchall()}


def retirable(row) -> bool:
    """A stored row an earlier re-import left beside its corrected twin
    may be retired onto it — unless it is already out of the ledger, or
    a bank feed relies on it (base.STOOD_IN_KEY), which a retirement
    would hide from that feed's reconciliation."""
    raw = row.get("raw") if row else None
    return (row is not None and not row.get("removed")
            and row.get("retired_at") is None
            and not (isinstance(raw, dict) and STOOD_IN_KEY in raw))


def _landable(conn, moves: list[tuple[str, str]]
              ) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The moves that can land, as (onto a free id, onto an id another of
    them leaves). Every place a move can use is found by walking back from
    the free ids: the row leaving `o` for a free place frees `o`, which lets
    the row bound for `o` move, and so on. A move whose target is held by a
    row that stays, and rows that only wait on each other, are in neither."""
    ids = sorted({x for m in moves for x in m})
    stored_ids = {r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE id = ANY(%s)", (ids,)).fetchall()}
    old_for: dict[str, str] = {}            # new id -> the row bound for it
    seen: set[str] = set()
    for o, n in moves:
        if o in stored_ids and o not in seen and n not in old_for:
            seen.add(o)
            old_for[n] = o
    first = [(o, n) for n, o in old_for.items() if n not in stored_ids]
    after = []
    freed = deque(o for o, _ in first)
    while freed:
        n = freed.popleft()
        o = old_for.get(n)
        if o is not None:
            after.append((o, n))
            freed.append(o)
    return first, after


def _rekey(conn, moves: list[tuple[str, str]]) -> int:
    """Move every row of `moves` whose new id is or becomes free; how many.

    A move costs a pass over the ledger, so they go in batches
    (adopt.rewrite_txn_ids), which can only hold moves that do not touch
    each other's ids. Identical lines numbered one later make a chain, each
    bound for the id the next is leaving; the rows of a chain step aside
    onto ids of their own first, so it is three batches however long it is.
    One transaction: no reader and no failed import sees a row aside."""
    from .adopt import rewrite_txn_ids
    first, after = _landable(conn, moves)
    if not after:
        return sum(rewrite_txn_ids(conn, first))
    with conn.transaction():
        aside = [(o, n, f"moving:{n}") for o, n in after]
        went = rewrite_txn_ids(conn, [(o, via) for o, _, via in aside])
        done = sum(rewrite_txn_ids(conn, first))
        back = [(via, n) for (_, n, via), ok in zip(aside, went) if ok]
        if not all(rewrite_txn_ids(conn, back)):
            raise RuntimeError("a re-imported row's new id was taken while "
                               "the rows were being moved")
    return done + len(back)


def land(conn, moves: list[tuple[str, str]],
         retires: list[tuple[str, str]]) -> int:
    """Carry out re-keys (old id -> new id) and twin retirements (keep,
    lose); the number done.

    A re-key lands only on a free id, and one row's new id can be the id
    another row of the same file is moving off (two same-day lines of one
    amount numbered differently by the two readings). A move whose target
    never frees up is left undone, which is the state before this repair."""
    from .adopt import _retire_twin
    if not moves and not retires:
        return 0
    # the callers name a row by the id they recomputed for it; one re-id'd
    # under the household's secret is moved from the id it is held under
    held = held_forms(conn, [o for o, _ in moves]
                      + [x for pair in retires for x in pair])
    moves = [(held.get(o, o), n) for o, n in moves]
    retires = [(held.get(k, k), held.get(x, x)) for k, x in retires]
    done = _rekey(conn, moves) if moves else 0
    for keep, lose in retires:
        _retire_twin(conn, keep, lose)
        done += 1
    return done


def absorbing_row(conn, account_id: str, prefix: str, date, amount,
                  names, used: set[str]) -> str | None:
    """The live row of another source that covers a file line the
    cross-source dedup absorbed: same account, same signed cents, within
    the dedup window, preferred in the order the dedup prefers (nearest
    day first, a shared name token before a same-day amount-only match,
    and never two names that conflict outright). `used` holds rows
    already given another line in this pass; None when nothing fits."""
    from .dedup import WINDOW_DAYS, _distinct_names, _tokens
    cents = _cents(amount)
    if cents is None:
        return None
    rows = conn.execute(
        "SELECT id, date, amount, name, merchant_name FROM transactions"
        " WHERE account_id = %s AND removed = 0 AND id NOT LIKE %s"
        "   AND date BETWEEN %s::date - %s AND %s::date + %s"
        "   AND abs(amount - %s) < 0.005",
        (account_id, prefix + ":%", date, WINDOW_DAYS, date, WINDOW_DAYS,
         float(amount))).fetchall()
    mine = _tokens(*names)
    best = None
    for r in rows:
        if r["id"] in used or _cents(r["amount"]) != cents:
            continue
        delta = abs((r["date"] - date).days)
        theirs = _tokens(r["name"], r["merchant_name"])
        overlap = bool(mine & theirs)
        if not overlap and (delta or _distinct_names(mine, theirs)):
            continue
        key = (delta, 0 if overlap else 1, r["id"])
        if best is None or key < best:
            best = key
    return best[2] if best else None


def retire_absorbed(conn, account_id: str, prefix: str,
                    absorbed: list[tuple], *, taken=()) -> int:
    """Retire the row an earlier reading stored for each file line the
    cross-source dedup now absorbs; the number retired.

    A line read differently now (a flipped sign, a corrected year) can
    match a bank feed's row that the earlier reading missed, and the dedup
    then skips it before any re-key sees it: the earlier file row would
    stay beside the feed row, counting the money twice. Each entry is
    `(date, amount, names, cands, accept)`: the line as read now, its
    earlier-reading ids as `(id, amount)` pairs numbered exactly as that
    import numbered them, and `accept(stored_row)`, which proves the
    stored row is this printed line (and anything else the caller's
    reading requires). The first candidate that stands on this account
    at its reading's amount, is accepted and may be retired
    (`retirable`) goes onto the row that absorbed the line, carrying
    every note, receipt and override across. An id in `taken` (a row of
    this file stands under it now) is never retired."""
    taken = set(taken)
    used: set[str] = set()
    retires: list[tuple[str, str]] = []
    for (date, amount, names, cands, accept), have in _stored_by_line(
            conn, account_id,
            ((entry, [c for c, _ in entry[3] if c not in taken], ())
             for entry in absorbed)):
        for c, amt in cands:
            r = have.get(c)
            if (r is None or c in used or c in taken or not retirable(r)
                    or _cents(r["amount"]) != _cents(amt) or not accept(r)):
                continue
            keep = absorbing_row(conn, account_id, prefix, date, amount,
                                 names, used)
            if keep is None:
                break
            used |= {c, keep}
            retires.append((keep, c))
            break
    return land(conn, [], retires)


def adopt_rule_change(conn, account_id: str, txns: list, old_of: list,
                      *, same_line) -> int:
    """Move each row an earlier import stored under an OLD rule's id onto
    the id the current rule gives it; the number of rows corrected.

    `old_of[i]` lists row i's id(s) under the old rule — the hashed id and
    its pre-masking twin, numbered by their own FileImportIds counter over
    every row as that import numbered them — empty when the rule gives
    row i the same amount. An entry may be an `(id, amount)` pair, and
    then the stored row's amount must also be the old rule's amount.
    `same_line(stored_raw, txn)` proves the stored row was read from the
    same printed line; for a file whose raw is its source row, pass
    same_line_raw itself and it is applied to the txn's raw, name and
    merchant.

    A row is re-keyed only when its old id stands on this account, is the
    same printed line, is claimed by no other row, and the new id is not
    already this row's own. The old id may be another row's NEW id only
    when the stored row is provably this row's line and not that one's.
    When the corrected row already stands beside the old one (an earlier
    re-import added it), the old one is retired onto it.

    `txns` is not changed: its rows already carry their new ids. Call this
    after ids.resolve and before batches.tag, so the tag reads the moved
    row's batches."""
    if same_line is same_line_raw:
        # passed bare: a file whose raw is its source row
        def same_line(raw, t):
            return same_line_raw(raw, t.raw, t.name, t.merchant_name)
    cands: list[list[tuple[str, int | None]]] = []
    for olds in old_of:
        row = []
        for o in olds or ():
            oid, amt = o if isinstance(o, tuple) else (o, None)
            if oid:
                row.append((oid, None if amt is None else _cents(amt)))
        cands.append(row)
    if not any(cands):
        return 0
    new_of = {}
    for i, t in enumerate(txns):
        new_of.setdefault(t.id, i)
    claimed: set[str] = set()
    moves: list[tuple[str, str]] = []
    retires: list[tuple[str, str]] = []
    for i, have in _stored_by_line(
            conn, account_id,
            ((i, [c for c, _ in row if c != t.id], (t.id,))
             for i, (t, row) in enumerate(zip(txns, cands)))):
        t = txns[i]
        for oid, amt in cands[i]:
            r = have.get(oid)
            if r is None or oid == t.id or oid in claimed:
                continue
            if amt is not None and _cents(r["amount"]) != amt:
                continue
            if not same_line(r["raw"], t):
                continue
            j = new_of.get(oid)
            if j is not None and j != i and same_line(r["raw"], txns[j]):
                continue                   # that row's own line: not ours
            here = have.get(t.id)
            if here is not None and same_line(here["raw"], t):
                if retirable(r) and t.id not in claimed:
                    retires.append((t.id, oid))
                    claimed.add(oid)
                break
            moves.append((oid, t.id))
            claimed.add(oid)
            break
    return land(conn, moves, retires)
