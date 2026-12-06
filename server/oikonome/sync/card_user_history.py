"""Who used a card, read again for charges already stored
(specs/person-attribution.md, "Card users" → "History read again").

A charge stored before the sync kept its cardholder has none, and the
stored row cannot say who made it: the bank has to be asked again. For
each credit card on a live Plaid connection this reads the feed's history
by date range (a read: no cursor moves, no live pull is forced) and
writes ONE column, `transactions.card_user`, on rows the household
already holds, matched by the feed's own transaction id on the same
account. It adds no row, removes none, and changes no date, amount, name,
category or merchant; a row that already has a card user keeps it, and a
row a person gave people to by hand (the charge or any line of its split)
is left exactly as it is.

Nothing is recomputed afterwards because nothing is stored: every reader
asks `attribution.shares_for`, which reads `card_user` off the row, and
the update itself marks the ledger written for the response caches — a
row tagged here reads exactly as one the sync tagged.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import secrets

import psycopg

from . import plaid
from .account_sources import key_mark
from .base import get_access_token, txn_id_secret

log = logging.getLogger("oikonome.sync.card_user_history")

# rows per read: the most the endpoint returns at once
PAGE = 500
# a history that never ends is a broken answer, not a long one (500 rows
# x 200 reads is far past any card's history)
MAX_PAGES = 200
# a posted charge is dated by the feed, which may move it a few days
# after it was stored: the read starts this far before the earliest row
MARGIN_DAYS = 10
# job_runs key of a card whose history was read to the end, once
MARK = "card-user-history:"
# the automatic read is spread over sync passes: this many cards a pass
AUTO_CARDS_PER_PASS = 2
# a card whose read keeps failing for a passing reason is given up on
# after this many tries; any other failure, at once
MAX_TRIES = 3
# the operator's switch for the automatic read (the command always runs)
SWITCH = "OIKONOME_CARD_USER_HISTORY"
_OFF = frozenset({"off", "0", "false", "no", "none"})
# the write lost a race with another writer of the same rows, or the
# database was briefly not there: a reason that passes, under this code
DATABASE_BUSY = "DATABASE_BUSY"
_BUSY = (psycopg.errors.TransactionRollback,     # deadlock, serialization
         psycopg.errors.LockNotAvailable,
         psycopg.errors.QueryCanceled,
         psycopg.OperationalError)

_COUNTS = ("accounts", "accounts_skipped", "rows_read", "rows_tagged",
           "rows_unmatched", "rows_already", "rows_edited", "rows_removed",
           "errors")


def automatic() -> bool:
    """Does the sync read each card's history on its own? Yes unless the
    operator's switch says off; unset or empty is on."""
    return (os.environ.get(SWITCH) or "").strip().lower() not in _OFF

# a row a person answered by hand: the charge, or any line of its split
_EDITED = ("(t.people_override IS NOT NULL OR EXISTS (SELECT 1 FROM "
           "transaction_splits s WHERE s.txn_id = t.id "
           "AND s.people IS NOT NULL))")


def cards(conn, item_ids=None) -> list[dict]:
    """Every credit card on a live Plaid connection (of `item_ids` only,
    when given): {id, item_id}, by connection then card."""
    return conn.execute(
        "SELECT a.id, a.item_id FROM accounts a JOIN items i "
        "ON i.id = a.item_id WHERE i.aggregator = 'plaid' "
        "AND COALESCE(i.status, '') NOT IN ('archived', 'restored') "
        "AND i.access_token IS NOT NULL AND a.type = 'credit' "
        + ("AND a.item_id = ANY(%s) " if item_ids is not None else "")
        + "ORDER BY a.item_id, a.id",
        ((list(item_ids),) if item_ids is not None else ())).fetchall()


def _card_key(conn, dry_run: bool) -> tuple[bytes, str]:
    """The household's secret and its mark. A dry run never creates one:
    with none, its tokens are counted under a key made for this run and
    thrown away with it."""
    secret = txn_id_secret(conn, create=not dry_run)
    if secret is None:
        secret = secrets.token_bytes(32)
    return secret, key_mark(secret)


def _earliest_untagged(conn, account_id: str) -> dt.date | None:
    row = conn.execute(
        "SELECT min(t.date) AS d FROM transactions t WHERE t.account_id = %s "
        f"AND t.card_user IS NULL AND t.removed = 0 AND NOT {_EDITED}",
        (account_id,)).fetchone()
    d = row["d"] if row else None
    return d.date() if isinstance(d, dt.datetime) else d


def _read_once(client, token: str, account_id: str, start: dt.date,
               end: dt.date, card_key) -> tuple[int, dict[str, str], bool]:
    """One pass over the feed's rows for a card, by offset: rows read,
    {transaction id: card-user token}, and whether the feed's own total
    stood still throughout (a total that moved means rows shifted under
    the offsets, and some may have been stepped over)."""
    read, named, offset = 0, {}, 0
    first_total, steady = None, True
    for _ in range(MAX_PAGES):
        page = client.get_transactions(
            token, start, end, account_ids=[account_id],
            count=PAGE, offset=offset)
        rows = page.get("transactions") or []
        for t in rows:
            if t.get("account_id") != account_id or not t.get(
                    "transaction_id"):
                continue
            read += 1
            tok = plaid.card_user_token(card_key, t.get("account_owner"))
            if tok:
                named[t["transaction_id"]] = tok
        offset += len(rows)
        total = page.get("total_transactions")
        total = total if isinstance(total, int) else None
        if first_total is None:
            first_total = total
        elif total != first_total:
            steady = False
        # a short page is the end, and so is the latest total reached
        if len(rows) < PAGE or (total is not None and offset >= total):
            return read, named, steady
    raise plaid.PlaidError(
        {"error_code": "PAGINATION_RUNAWAY", "error_type": "SYNC",
         "error_message": "history read did not converge"}, 0)


def _read(client, token: str, account_id: str, start: dt.date,
          end: dt.date, card_key) -> tuple[int, dict[str, str]]:
    """The feed's rows for one card over [start, end]: how many were read,
    and {transaction id: card-user token} for those that name a
    cardholder. The name is a local value only. A feed whose total moved
    during the read is read once more, whole, and both readings count."""
    read, named, steady = _read_once(client, token, account_id, start, end,
                                     card_key)
    if not steady:
        read, again, _ = _read_once(client, token, account_id, start, end,
                                    card_key)
        named = {**named, **again}
    return read, named


def _tag(conn, account_id: str, named: dict[str, str],
         dry_run: bool) -> dict:
    """Write the card user on the stored rows `named` names; counts."""
    ids = sorted(named)
    held = {r["id"]: r for r in conn.execute(
        f"SELECT t.id, t.card_user IS NOT NULL AS has, {_EDITED} AS edited, "
        "t.removed <> 0 AS gone "
        "FROM transactions t WHERE t.account_id = %s AND t.id = ANY(%s)",
        (account_id, ids)).fetchall()}
    free = [r for r in held.values() if not r["has"]]
    out = {"rows_unmatched": sum(1 for i in ids if i not in held),
           "rows_already": len(held) - len(free),
           # a row no page shows is not tagged: its token would ask to be
           # named with no charge to recognise it by
           "rows_removed": sum(1 for r in free if r["gone"]),
           "rows_edited": sum(1 for r in free
                              if not r["gone"] and r["edited"]),
           "rows_tagged": 0}
    want = [i for i in ids if i in held and not held[i]["has"]
            and not held[i]["gone"] and not held[i]["edited"]]
    if dry_run or not want:
        out["rows_tagged"] = len(want)
        return out
    with conn.transaction():
        # the conditions are repeated in the write: a row a person or the
        # sync answered since the read above is left as they left it
        done = conn.execute(
            "UPDATE transactions t SET card_user = v.token "
            "FROM unnest(%s::text[], %s::text[]) AS v(id, token) "
            "WHERE t.id = v.id AND t.account_id = %s "
            f"AND t.card_user IS NULL AND t.removed = 0 AND NOT {_EDITED} "
            "RETURNING t.card_user",
            (want, [named[i] for i in want], account_id)).fetchall()
        out["rows_tagged"] = len(done)
        tokens = sorted({r["card_user"] for r in done})
        if tokens:
            # each card user the card has shown, once — as the sync does
            conn.execute(
                "INSERT INTO card_users (account_id, token) SELECT %s, t "
                "FROM unnest(%s::text[]) AS t ON CONFLICT (tenant_id, "
                "account_id, token) DO NOTHING", (account_id, tokens))
    return out


def _mark(conn, account_id: str, **note) -> None:
    """The card's marker: `state` done | retry | failed, with what the
    last try found. Never a name or the bank's own words."""
    from ..engine import alerts
    alerts.heartbeat(conn, MARK + account_id,
                     json.dumps(note, sort_keys=True))


def _note(raw) -> dict:
    """A marker's note as written by `_mark`; anything else reads as a
    card that was read."""
    try:
        got = json.loads(raw) if raw else None
    except ValueError:
        got = None
    return got if isinstance(got, dict) else {"state": "done"}


def _mark_failed(conn, account_id: str, code: str,
                 kind: str | None = None) -> None:
    """A read that failed: tried again later while the reason is one that
    passes and tries remain, else finished with its reason. A connection
    that needs its person to sign in again is waited for and uses up no
    try: the read is owed once they have. `kind` is the error's type —
    a rate limit is told by it, under whatever code."""
    row = conn.execute("SELECT note FROM job_runs WHERE job = %s",
                       (MARK + account_id,)).fetchone()
    was = _note(row["note"]) if row else {}
    tries = int(was.get("tries") or 0) if was.get("state") == "retry" else 0
    if code in plaid.REAUTH_CODES:
        _mark(conn, account_id, state="retry", tries=tries, error=code)
        return
    tries += 1
    again = (code in plaid.TRANSIENT_CODES or code == DATABASE_BUSY
             or kind == "RATE_LIMIT_EXCEEDED") and tries < MAX_TRIES
    _mark(conn, account_id, state="retry" if again else "failed",
          tries=tries, error=code)


def read_card(conn, client, card: dict, card_key, *, dry_run: bool = False,
              today: dt.date | None = None) -> dict:
    """One card: read its history again and tag what it names. Raises
    PlaidError when the feed cannot be read; on a finished read that is
    not a dry run, the card is marked read."""
    out = dict.fromkeys(_COUNTS, 0)
    start = _earliest_untagged(conn, card["id"])
    if start is None:
        # every stored charge has a card user or a hand edit: nothing to
        # ask the bank
        out["accounts_skipped"] = 1
        if not dry_run:
            _mark(conn, card["id"], state="done", read=0, tagged=0)
        return out
    token = get_access_token(conn, card["item_id"])
    if not token:
        raise plaid.PlaidError(
            {"error_code": "NO_TOKEN", "error_type": "CONFIG",
             "error_message": "the connection has no token"}, 0)
    end = today or dt.date.today()
    read, named = _read(client, token, card["id"],
                        start - dt.timedelta(days=MARGIN_DAYS), end, card_key)
    out["rows_read"] = read
    if not named:
        # this card's feed names no cardholder
        out["accounts_skipped"] = 1
    else:
        out["accounts"] = 1
        out.update(_tag(conn, card["id"], named, dry_run))
    if not dry_run:
        _mark(conn, card["id"], state="done", read=read,
              tagged=out["rows_tagged"])
    return out


def run(conn, *, dry_run: bool = False, transport=None, item_ids=None,
        only_unread: bool = False, limit: int | None = None,
        today: dt.date | None = None) -> dict:
    """Read the card-user history of one household's cards (the
    connection's household) and tag the stored charges it names.

    Returns counts: `accounts` (cards whose feed names a cardholder),
    `accounts_skipped` (nothing left to tag, or a feed that names no
    one), `rows_read` (feed rows read), `rows_tagged`, `rows_unmatched`
    (feed rows naming a cardholder that the household does not hold under
    that id on that card), `rows_already` (held with a card user),
    `rows_edited` (held, answered by hand, left alone), `errors` (cards
    whose feed could not be read; the others still run). `dry_run`
    writes nothing and counts what a run would tag. Running it again tags
    nothing more.

    `only_unread` (the automatic path) leaves out cards already read to
    the end or given up on, and takes the rest never-tried first, then
    least recently tried; `limit` reads at most that many cards. A failed
    read is written on the card's marker: a reason that passes is tried
    again on a later pass, up to MAX_TRIES; any other finishes the card
    with its reason, so one card that cannot be read never holds the
    others up. Without `only_unread` every card is read whatever its
    marker says."""
    total = dict.fromkeys(_COUNTS, 0)
    total["dry_run"] = dry_run
    todo = cards(conn, item_ids)
    if only_unread and todo:
        seen = {r["job"]: r for r in conn.execute(
            "SELECT job, ran_at, note FROM job_runs WHERE job = ANY(%s)",
            ([MARK + c["id"] for c in todo],)).fetchall()}
        todo = [c for c in todo if MARK + c["id"] not in seen
                or _note(seen[MARK + c["id"]]["note"]).get("state")
                == "retry"]
        # never tried first, then least recently tried (sorted is
        # stable: the order within each is by connection then card)
        todo.sort(key=lambda c: (
            (1, seen[MARK + c["id"]]["ran_at"].timestamp())
            if MARK + c["id"] in seen else (0, 0.0)))
    if limit is not None:
        todo = todo[:limit]
    if not todo:
        return total
    client = plaid.Client.for_tenant(conn, transport=transport)
    card_key = _card_key(conn, dry_run)
    for card in todo:
        try:
            got = read_card(conn, client, card, card_key, dry_run=dry_run,
                            today=today)
        except Exception as e:                   # noqa: BLE001
            # one card's failure is its own: the others still run. The
            # code only is logged: never a name, an id or the bank's words
            total["errors"] += 1
            code = (DATABASE_BUSY if isinstance(e, _BUSY) else str(
                getattr(e, "code", None) or type(e).__name__)[:64])
            log.warning("card-user history not read for one card: %s", code)
            if not dry_run:
                _mark_failed(conn, card["id"], code,
                             getattr(e, "type", None))
            continue
        for k in _COUNTS:
            total[k] += got[k]
    return total


def after_sync(conn, item_ids) -> dict:
    """The automatic path, once per card: after a sync pass, read the
    history of a few cards of the connections that just synced cleanly and
    were never read (`run`, only_unread). Nothing when the operator's
    switch is off."""
    if not automatic():
        return dict.fromkeys(_COUNTS, 0)
    return run(conn, item_ids=list(item_ids), only_unread=True,
               limit=AUTO_CARDS_PER_PASS)
