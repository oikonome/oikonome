"""Reconnecting a bank ONTO the accounts a restore brought back.

A restored item is a shell: the export carries no access token (it never
should), so there is nothing for Plaid's update mode to repair and the
only way forward is a fresh link. But Plaid's ids are item-scoped, so a
fresh link mints a new account id for the same real account and a new
transaction id for every charge it backfills. Left alone the tenant ends
up with two of each account, and — across the ~24 months Plaid replays on
link — two of most of their recent transactions, because the upsert keys
on the id and these ids have never been seen before.

So the link ADOPTS instead of duplicating:

  * an incoming account is matched to a restored one by institution, mask
    and type, and the restored row's id is REWRITTEN to the incoming
    Plaid id. Afterwards the tenant looks exactly like a normal Plaid
    tenant — the sync path carries no permanent indirection, and the
    history, the bills pointing at it, the holdings and the entity
    assignment all still point at the same row;
  * the backfill that follows is filtered against what the restore already
    holds: anything well older than the account's last restored transaction
    is dropped outright, and anything in the overlapping days goes through
    the same one-to-one, name-aware matcher the file importers use. The
    overlap has a FAR edge as well as a near one — the restore holds
    nothing dated after that last transaction, so a charge further past it
    than the matcher's reach happened after the backup and is never
    examined at all;
  * a row dropped by that matcher hands its incoming Plaid id to the
    restored copy it duplicated — the same rename, one table down. Plaid's
    later `removed` and `modified` deltas name the id the new link minted,
    so without the hand-over a reversal or a correction arrives for an id
    this tenant has never stored and quietly does nothing. That hand-over
    only happens when the receiving row is PROVABLY the one the matcher
    consumed, because moving a live charge's identity onto the wrong row is
    worse than never moving it.

Both halves are deliberately conservative. Two candidate accounts with the
same mask means no adoption at all — merging somebody's chequing into
their savings is far worse than an extra account they can link by hand.
And the drop-what-we-have rule is a one-shot: it ends once the backfill has
settled, because leaving it on would start silently discarding Plaid's later
CORRECTIONS to old rows. What stays on for good is narrower: a correction to
a charge the guard dropped goes to the restored row that stands for it, and is
never inserted as a new charge (`correct_copies`).
"""

from __future__ import annotations

import datetime as dt
import logging
import math

import psycopg

log = logging.getLogger(__name__)

# How long the guard stays open after an adoption. NOT "until the first
# sync finishes": Plaid keeps delivering for days after a link, and a charge
# that was PENDING when the backup was taken comes back later as a
# different transaction entirely. One sync is not the width of the
# overlap; the pending window is.
RECONCILE_DAYS = 14

# Below this, a backfilled row is certainly already held by the restore
# and is dropped without asking. Above it, the row is close enough to the
# seam that it gets matched properly instead.
DEEP_BACKFILL_DAYS = 30

# What one sync of a backfill learned has to hold for the next one (each
# is its own `filter_incoming` call, over every page that sync read: the
# bank delivers a backfill over several), and it is kept on the adoption
# row (`account_adoptions.guard_ledger`), never on the transactions: the
# bank's `modified` restates a row's raw record wholesale, and a copy the
# guard dropped without carrying its id has no row to write on at all.
#   absorbed — incoming id -> the restored row it was dropped as a copy of
#     (the same id when the id was carried onto that row). The row stands
#     for that one charge and absorbs no other; a later delivery of the
#     same incoming id is the copy again and is dropped without matching.
#     It is also how the bank's later word about the charge finds the row,
#     however long after the guard has closed: see `carry_named`.
#   unmatched — incoming ids dropped by their date alone, which no restored
#     row could be paired with. What the bank says of one later has no row
#     to land on.
#   paired — on every adoption since the two above are kept for all the
#     guard drops. Without it the ledger is silent about most of them, so an
#     id it does not know may be one of theirs.
#   guessed — ids given a row by a match made when the bank spoke, or by a
#     ledger without `paired`, which never had to be right about the row: a
#     withdrawal then spares a guessed row, and tells.
#   lost — id -> the day the bank first said something of a charge that
#     landed on nothing: what the connection's own line tells the household
#     (`lost_changes`).
#   awaiting — the restored holds a merge retired. The bank's posted
#     charge for each is still to come, and is not a copy of anything the
#     restore holds as posted.
#   settled — hold id -> the settlement that claimed it. The settlement is
#     inserted by this backfill inside the restored span, and must not
#     absorb a restored charge's own re-delivery on a later page. Delivered
#     again itself (the run died before it was stored), it is kept again.
#   feed_to — the newest day the feed's own restored rows reach, written
#     when the account is adopted and only when a file import reaches
#     further. The date-only drop ends there: between it and the file's
#     rows the restore may hold nothing.
# A new adoption has a new row, so it always starts clean.

# raw keys an earlier version of the guard left on rows; cleared on every
# new adoption so an archive taken mid-guard does not carry them forward
_LEGACY_GUARD_KEYS = ["_carried_from", "_awaits_settlement", "_settled_by"]


# A transaction this account's new link delivered itself, as SQL over the
# alias t: the feed's raw record names the account it was delivered for,
# and a restored row's names the account the restore brought back. Only
# restored rows may absorb an incoming charge.
_NEW_LINKS_ROW = "COALESCE(t.raw->>'account_id' = t.account_id, FALSE)"


def _new_ledger(hold_ids: list, feed_to, newest):
    """The guard ledger a new adoption starts with."""
    from psycopg.types.json import Jsonb
    ledger: dict = {"paired": True}
    if hold_ids:
        ledger["awaiting"] = hold_ids
    if feed_to is not None and newest is not None and feed_to < newest:
        ledger["feed_to"] = feed_to.isoformat()
    return Jsonb(ledger)


def _clear_guard_marks(conn, account_id: str) -> None:
    """Strip the raw notes an earlier version of the guard left on these
    rows. Nothing reads them any more; an export carries raw, so without
    this they would ride along into every later archive."""
    keys = _LEGACY_GUARD_KEYS
    conn.execute("UPDATE transactions SET raw = raw - %s::text[]"
                 " WHERE account_id = %s AND raw ?| %s::text[]",
                 (keys, account_id, keys))

# Every column that points at accounts.id, from information_schema rather
# than memory. A missed one would orphan the rows it holds — the bills
# still pointing at a renamed account are the difference between a
# recurring charge that keeps matching and one that silently stops.
ACCOUNT_REFS = (
    ("transactions", "account_id"),
    ("account_adoptions", "account_id"),
    ("liabilities", "account_id"),
    ("account_links", "account_id"),
    ("bills", "account_id"),
    ("holdings", "account_id"),
    ("crypto_holdings", "account_id"),
    ("import_batches", "account_id"),
    ("business_entity", "tax_reserve_account_id"),
    # no foreign key (its rows outlive an account a restore has not landed
    # yet), but a source row left on a moved id leads to its account only
    # through the move's record, and to none once that record cannot say
    # which of two cards it meant
    ("account_sources", "account_id"),
    # who uses the card: folded onto the staying row first where both
    # accounts hold one cardholder (_fold_card_users)
    ("card_users", "account_id"),
    # what the cash forecast said each night names the checking account it
    # walked: a night left on the old id is graded against an account that
    # no longer exists (specs/forecast-grading.md, "An account that moves").
    # Its card shares are keyed by account id inside `pace`, carried by
    # _carry_forecast_nights beside this list
    ("forecast_nights", "checking_id"),
)

# Columns whose name says "account" but that do not hold accounts.id, and
# why — the account-reference coverage test reads this beside ACCOUNT_REFS,
# so a new column that does hold one cannot be left out by forgetting it.
NOT_ACCOUNT_REFS = {
    ("account_adoptions", "old_account_id"):
        "the id the account stood under BEFORE a move: the record of the "
        "move itself, which rewriting would erase",
    ("amazon_orders", "account"):
        "the store login the order was collected under, not an account row",
    ("costco_receipts", "account"):
        "the store membership the receipt was collected under, not an "
        "account row",
    ("forecast_nights", "start_checking"): "a balance, not an id",
    ("transactions", "card_user"):
        "the token of the cardholder who made the charge, not an account",
    ("plaid_link_sessions", "manage_accounts"): "a flag, not an id",
}


def _fold_card_users(conn, old_id: str, new_id: str) -> None:
    """A cardholder both accounts know is one row on the account that
    stays, before the rest move: its person is the staying row's answer
    unless that one was never given, then the moving row's (the two
    columns as one pair), and it was first seen when either first saw it.
    The caller holds the people lock."""
    conn.execute(
        "UPDATE card_users n SET "
        "member_id = CASE WHEN n.named_at IS NULL THEN o.member_id "
        "ELSE n.member_id END, "
        "named_at = CASE WHEN n.named_at IS NULL THEN o.named_at "
        "ELSE n.named_at END, "
        "first_seen = LEAST(n.first_seen, o.first_seen) "
        "FROM card_users o WHERE n.account_id = %s AND o.account_id = %s "
        "AND o.token = n.token", (new_id, old_id))
    conn.execute(
        "DELETE FROM card_users o WHERE o.account_id = %s AND EXISTS "
        "(SELECT 1 FROM card_users n WHERE n.account_id = %s "
        "AND n.token = o.token)", (old_id, new_id))


def _carry_loan_links(conn, old_id: str, new_id: str) -> None:
    """A bill names the loan it pays down inside its raw document
    (bills.LOAN_LINK_KEY), where no foreign key reaches: the move carries
    it as it carries `bills.account_id`, or the Debt page silently stops
    walking that loan at the bill's pace."""
    from ..engine.bills import LOAN_LINK_KEY
    conn.execute(
        "UPDATE bills SET raw = jsonb_set(raw, %s, to_jsonb(%s::text)) "
        "WHERE raw->>%s = %s",
        ([LOAN_LINK_KEY], new_id, LOAN_LINK_KEY, old_id))


def _carry_forecast_nights(conn, old_id: str, new_id: str) -> None:
    """Rename `old_id` inside the kept forecast nights' JSON. The one place a
    night holds an account id there is `pace.shares`, the pace's spending
    share per walked card keyed by card id ("checking" is a bucket, not an
    id); the walks are per scenario and the inputs name a card by its name.
    A share already on `new_id` (a merge of two copies of the same card) is
    added to, so the shares still sum to one. Idempotent: a second run finds
    no `old_id` key. `checking_id` itself is in ACCOUNT_REFS."""
    conn.execute(
        """UPDATE forecast_nights
              SET pace = jsonb_set(pace, '{shares}',
                    ((pace->'shares') - %(old)s::text) || jsonb_build_object(
                      %(new)s::text,
                      CASE WHEN jsonb_typeof(pace->'shares'->%(new)s::text)
                                = 'number'
                            AND jsonb_typeof(pace->'shares'->%(old)s::text)
                                = 'number'
                           THEN to_jsonb(
                                  (pace->'shares'->>%(new)s::text)::numeric
                                  + (pace->'shares'->>%(old)s::text)::numeric)
                           ELSE COALESCE(pace->'shares'->%(new)s::text,
                                         pace->'shares'->%(old)s::text)
                      END))
            WHERE jsonb_typeof(pace->'shares') = 'object'
              AND pace->'shares' ? %(old)s::text""",
        {"old": old_id, "new": new_id})


def account_id_without_comma(aid: str) -> str:
    """An incoming account id in the form the database accepts.

    Two per-connection settings carry sets of account ids comma-joined and
    split back on ',' by the SQL that reads them, so accounts.id refuses a
    comma. Sources do not promise that: a SimpleFIN bridge's id is any
    string, and an archive may carry one written before the rule. Every
    comma becomes '-' — the same rename the database migration applied to
    ids already stored, so a later pull of that account lands on the
    renamed row instead of minting a second account beside it. Keep the
    two in step.

    Pure, so it cannot see the one case where that name is already taken
    by a different account; a door holding a connection resolves through
    `stored_account_id` instead."""
    return aid.replace(",", "-")


def account_id_when_taken(aid: str) -> str:
    """The comma-free name for an id whose plain rename belongs to another
    account already: the plain rename plus eight hex digits of the md5 of
    the ORIGINAL id. Derived from the id alone, so the migration that moves
    such an account and every later pull of it compute the same name
    without anything recorded in between; the migration spells it
    `replace(id, ',', '-') || '-' || left(md5(id), 8)`. Keep the two in
    step."""
    import hashlib
    return (account_id_without_comma(aid) + "-"
            + hashlib.md5(aid.encode()).hexdigest()[:8])


def stored_account_id(conn, aid: str, cache: dict | None = None) -> str:
    """The id an incoming account is stored under.

    An id without a comma is itself. One with a comma was renamed, either
    the plain way or, when the plain name already belonged to a different
    account, to `account_id_when_taken`; the second is looked up first, so
    the pull of `a,b` reaches the account moved off it rather than the
    unrelated `a-b` that caused the move. `cache` spares a whole-pull
    caller one lookup per transaction."""
    if "," not in aid:
        return aid
    if cache is not None and aid in cache:
        return cache[aid]
    taken = account_id_when_taken(aid)
    out = (taken if conn.execute("SELECT 1 FROM accounts WHERE id=%s",
                                 (taken,)).fetchone()
           else account_id_without_comma(aid))
    if cache is not None:
        cache[aid] = out
    return out


def _candidates(conn, institution_id, institution_name, new_item_id):
    """Accounts on a TOKENLESS item of the same institution — or of the
    Item, at any institution, that named this link as its replacement.

    Keyed on having no access token rather than on `status = 'restored'`,
    which would adopt almost nothing in practice: a restored item only
    wears that status until the next hourly sync tries it and stamps
    `error:NO_TOKEN`. Tokenlessness is the property
    that actually matters, and it is also true of an item the reaper
    disconnected after 30 days of failure, which is the same predicament
    from the other direction: history kept, credentials gone, reconnect
    means a fresh link.

    An item that still holds a token is syncing (or fixable in place), and
    stealing its accounts would break a working connection to fix nothing.

    Having no token proves a connection dead only where a live one holds
    one, which is a Plaid Item. A SimpleFIN bank hangs off its bridge, and
    the bridge holds the token; an MX member syncs through the household's
    MX user. Both are tokenless while working, so adopting from them would
    move a live feed onto the new link and archive it, and the second
    source the household meant to add would replace the first instead. They
    qualify only once they are archived or restored, or once the bridge or
    the MX user that fed them is gone. Every other tokenless item (manual
    accounts, file imports, collector pushes) is not a bank connection a
    link could replace, and is never a donor.
    """
    from ..engine import budget
    cfg = budget.load_config(conn)
    mx_live = bool(cfg.get("mx_user_guid") and cfg.get("mx_client_id")
                   and cfg.get("mx_api_key"))
    return conn.execute(
        """SELECT a.id, a.mask, a.type, a.subtype, a.name, a.item_id,
                  a.type_user_set, a.raw->>'type' AS feed_type
             FROM accounts a JOIN items i ON i.id = a.item_id
            -- tokenless, or the one Item THIS link replaced (a relink for
            -- more history) that kept its token for a release Plaid has
            -- not yet confirmed: archived never syncs, and its accounts
            -- are what the new link should carry on
            WHERE (COALESCE(i.access_token, '') = ''
                   OR (i.aggregator = 'plaid'
                       AND COALESCE(i.status, '') = 'archived'
                       AND i.raw->>'relinked_by' = %s))
              AND i.id <> %s
              AND (i.aggregator = 'plaid'
                   OR (i.aggregator IN ('simplefin-org', 'mx')
                       AND (COALESCE(i.status, '') IN ('archived', 'restored')
                            OR (i.aggregator = 'simplefin-org'
                                AND NOT EXISTS (
                                    SELECT 1 FROM items b
                                     WHERE b.aggregator = 'simplefin'
                                       AND left(i.id, length(b.id) + 1)
                                           = b.id || ':'
                                       AND COALESCE(b.access_token, '') <> ''
                                       AND COALESCE(b.status, '')
                                           NOT IN ('archived', 'restored')))
                            OR (i.aggregator = 'mx' AND NOT %s))))
              -- the Item that named THIS link as its replacement is a
              -- donor whatever its bank: a login that moved to another
              -- institution (a bank bought the card book) was settled as
              -- a relink on the strength of its masked accounts, and the
              -- institution test below would never let it through.
              -- Otherwise institution_id FIRST and on its own when we
              -- have one: names drift between what a restore carries and
              -- what Plaid returns for the same bank ('Acme' vs 'Acme
              -- Bank'), so a name comparison quietly half-works. The name
              -- is only a fallback for a restored item old enough to have
              -- no id recorded.
              AND (i.raw->>'relinked_by' = %s
                   OR (CASE WHEN %s::text IS NOT NULL
                                 AND i.institution_id IS NOT NULL
                            THEN i.institution_id = %s::text
                            ELSE lower(i.institution_name)
                                 = lower(%s::text) END))
              AND a.user_removed_at IS NULL""",
        (new_item_id, new_item_id, mx_live, new_item_id, institution_id,
         institution_id, institution_name)).fetchall()


def feed_identity(row: dict) -> tuple[str | None, str]:
    """(type, mask) of a held account as the BANK names it.

    A type the person set by hand is theirs, not the feed's: the feed
    keeps sending its own, and comparing the two would never match. The
    sync rewrites `raw` from the feed even while it leaves a hand-set
    `type` alone, so `raw->>'type'` (selected as `feed_type`) is still the
    bank's word. Where the person has not set the type, the column is the
    feed's. None when the bank's type is not known (a row from before
    `raw` was kept, or a source whose raw carries no type)."""
    mask = (row.get("mask") or "").strip()
    typ = row.get("feed_type") if row.get("type_user_set") else row.get("type")
    typ = (typ or "").strip().lower() or None
    return typ, mask


def pair_accounts(pool: list, incoming: list) -> list[tuple[dict, dict]]:
    """Pair incoming feed accounts with the held accounts they continue.

    Every incoming account is weighed before any is paired, so which one
    happens to come first can never decide where a history goes.

    1. Exact: the bank's type and the mask agree, and that pair is unique
       on BOTH sides. Two held accounts (or two incoming ones) sharing a
       mask and a type are a coincidence, and picking either could weld
       the wrong history onto a live feed, so neither is paired.
    2. Fallback, only for a held account whose bank type is unknown: its
       mask appears exactly once among all incoming accounts and exactly
       once in the whole pool, whatever the types. A mask that occurs
       twice on either side cannot say which account it means.

    A held account whose bank type IS known never pairs on its mask alone:
    a hand-retyped card must not take a checking account that happens to
    share its last digits. Returns (incoming, held) pairs."""
    inc = []
    for a in incoming:
        mask = (a.get("mask") or "").strip()
        if mask:
            inc.append((a, (a.get("type") or "").strip().lower() or None,
                        mask))
    held = [(c,) + feed_identity(c) for c in pool]
    held = [h for h in held if h[2]]

    def count(seq, key):
        n: dict = {}
        for k in map(key, seq):
            n[k] = n.get(k, 0) + 1
        return n

    inc_exact = count(inc, lambda x: (x[1], x[2]))
    held_exact = count(held, lambda h: (h[1], h[2]))
    inc_mask = count(inc, lambda x: x[2])
    held_mask = count(held, lambda h: h[2])
    pairs: list[tuple[dict, dict]] = []
    paired_held: set[int] = set()
    paired_inc: set[int] = set()
    for i, (a, typ, mask) in enumerate(inc):
        if typ is None or inc_exact[(typ, mask)] != 1:
            continue
        if held_exact.get((typ, mask)) != 1:
            if held_exact.get((typ, mask), 0) > 1:
                log.info("reconnect: %s candidates share mask %s — not "
                         "adopting", held_exact[(typ, mask)], mask)
            continue
        j = next(j for j, h in enumerate(held) if (h[1], h[2]) == (typ, mask))
        pairs.append((a, held[j][0]))
        paired_held.add(j)
        paired_inc.add(i)
    for j, (c, typ, mask) in enumerate(held):
        if typ is not None or j in paired_held:
            continue
        if held_mask[mask] != 1 or inc_mask.get(mask) != 1:
            continue
        i = next(i for i, x in enumerate(inc) if x[2] == mask)
        if i in paired_inc:
            continue
        pairs.append((inc[i][0], c))
        paired_held.add(j)
        paired_inc.add(i)
    return pairs


def _rewrite_account_id_in_config(conn, old_id: str, new_id: str) -> list[str]:
    """Carry the rename into the settings document.

    `ACCOUNT_REFS` covers every column that DECLARES a foreign key to
    accounts.id. The settings blob (`tenant_settings.config`, JSONB) names
    accounts too, by plain string, and no constraint connects the two — so
    the rename leaves those pointers naming an id that no longer exists,
    and every one of them fails OPEN and SILENTLY:

      * `excluded_accounts` is the Accounts page's 'excl' toggle, read as
        `t.account_id = ANY(...)` by the budget engine. A stale id excludes
        nothing, so an account the household deliberately kept out of the
        budget starts counting toward spend again — in Today, in the
        verdict, in every chart — with no notice that anything changed;
      * `checking_account_id` is the primary-checking pin the forecast and
        the cash views resolve first. A stale id falls back to "whichever
        depository account we find", which is a different account's balance
        presented as the same number;
      * `savings_goals[].account_id` pins a goal to the account it
        accumulates in (`t.account_id = %s`). A stale id matches zero rows
        for ever, so a goal that was tracking real progress reports nothing
        and never errors;
      * `link_dismissed` remembers "these two accounts are NOT the same
        one" as a `"idA|idB"` pair. A stale half stops suppressing the
        suggestion, so a pairing the household already rejected starts
        nagging again — and the reconnect is exactly when it would, since
        the adopted account is now on a different item from the one it was
        compared against.
      * `debt_plan.debts` holds the debt planner's overrides keyed by
        account id. A stale key loses the APR, minimum payment or skip the
        household typed in, and the payoff plan changes with no notice.

    `budget_snapshots.config` holds a frozen copy of this document per
    closed month and gets the same rewrite. A closed month's verdict is
    not stored, it is recomputed from the ledger under that month's frozen
    settings, and the ledger rows just moved to the new id: a snapshot
    still naming the old one would stop excluding the account the month
    was judged without, and every past month would start counting its
    spending. The account is the same one under a new name, so the
    snapshot still records the budget the month closed under.

    Enumerated rather than a blind walk of the document replacing every
    string equal to `old_id`: account ids are opaque strings, and a walk
    would happily rewrite a bucket name, a dismissed-hint key or a merchant
    token that happened to collide. The keys that hold an account id are a
    short, knowable list — the same argument that makes ACCOUNT_REFS a list
    rather than a scan for TEXT columns.

    Returns the keys it changed, for the log line.
    """
    from ..engine import budget
    from ..engine.compat import jsonb
    with budget.config_txn(conn) as cfg:
        touched = _rewrite_account_keys(cfg, old_id, new_id)
    for snap in conn.execute(
            "SELECT year, month, config FROM budget_snapshots "
            "ORDER BY year, month FOR UPDATE").fetchall():
        frozen = snap["config"]
        if not isinstance(frozen, dict):
            continue
        frozen = dict(frozen)
        if _rewrite_account_keys(frozen, old_id, new_id):
            conn.execute(
                "UPDATE budget_snapshots SET config=%s "
                "WHERE year=%s AND month=%s",
                (jsonb(frozen), snap["year"], snap["month"]))
            if "budget_snapshots" not in touched:
                touched.append("budget_snapshots")
    return touched


def _rewrite_account_keys(cfg: dict, old_id: str, new_id: str) -> list[str]:
    """Rename `old_id` to `new_id` in the settings keys that hold an account
    id, in place. Returns the keys it changed."""
    touched: list[str] = []
    excl = cfg.get("excluded_accounts")
    if isinstance(excl, list) and old_id in excl:
        # de-dup on the way through: an id can only be excluded once,
        # and the new id may already be listed if the account was
        # linked, excluded and restored around the same reconnect
        seen, out = set(), []
        for a in excl:
            a = new_id if a == old_id else a
            if a not in seen:
                seen.add(a)
                out.append(a)
        cfg["excluded_accounts"] = out
        touched.append("excluded_accounts")
    if cfg.get("checking_account_id") == old_id:
        cfg["checking_account_id"] = new_id
        touched.append("checking_account_id")
    goals = cfg.get("savings_goals")
    if isinstance(goals, list):
        for g in goals:
            if isinstance(g, dict) and g.get("account_id") == old_id:
                g["account_id"] = new_id
                if "savings_goals" not in touched:
                    touched.append("savings_goals")
    dis = cfg.get("link_dismissed")
    if isinstance(dis, list):
        # each entry is the two account ids sorted and joined — rebuild
        # the key the same way the suggester does, or the rewritten one
        # would not be the key it looks up
        out = {"|".join(sorted(new_id if p == old_id else p
                               for p in str(k).split("|")))
               for k in dis}
        if out != set(dis):
            cfg["link_dismissed"] = sorted(out)
            touched.append("link_dismissed")
    # the debt planner's hand-entered overrides (APR, minimum payment,
    # skip) are keyed by account id; a stale key drops them on the floor
    # and the plan silently falls back to issuer figures or estimates. An
    # override the household already set on the new id is the newer word
    # and is kept.
    plan = cfg.get("debt_plan")
    debts = plan.get("debts") if isinstance(plan, dict) else None
    if isinstance(debts, dict) and old_id in debts:
        moved = debts.pop(old_id)
        debts.setdefault(new_id, moved)
        touched.append("debt_plan")
    return touched


def _rewrite_account_id(conn, old_id: str, new_id: str,
                        new_item_id: str) -> bool:
    """Move an account row, and everything pointing at it, to the new id.

    Copy-repoint-delete rather than a plain UPDATE of accounts.id: the
    children reference the account with a plain foreign key (ON DELETE
    CASCADE, no ON UPDATE), so renaming the parent while they still point
    at the old key is refused, and re-pointing them first is refused too
    because the new key does not exist yet. Making the new row first
    satisfies both ends, and dropping the old one at the finish leaves
    exactly one account where there was one before.

    All of it in ONE transaction, because the connection is autocommit and
    the statements below are a single move, not a dozen: a crash partway
    (deploy, OOM, dropped connection) between the insert and the delete
    leaves the tenant holding BOTH accounts with the children split across
    them, which double-counts or drops the account in every money aggregate
    with nothing raised. `_rewrite_txn_id` follows the same rule.

    The settings document points at accounts too, by plain string with no
    foreign key to keep the two honest, and it is rewritten by the CALLER
    at the end of the same transaction — `_rewrite_account_id_in_config`,
    see the comment at that call site for why it goes last rather than
    here. A caller that renames an account without it leaves the budget
    pointing at an id the tenant no longer has.

    False when the old row is gone by the time the lock is taken — there is
    then no account to adopt and nothing to record.
    """
    with conn.transaction():
        # LOCK the row being renamed before reading it — the same window the
        # transaction half of this rename closes, one table up. The insert
        # below is a SNAPSHOT copy and the delete at the end drops whatever
        # the row holds at that moment, so a web edit committing in between
        # — a display-name rename, an owner reassignment, a type/subtype
        # classification — is copied by neither and destroyed by the delete.
        # This runs on the synchronous link-exchange path while the
        # household is using the app, so "in between" is a real window, and
        # the loss is silent: the API already answered 200.
        #
        # FOR UPDATE makes that writer wait for the rename and then find no
        # such id. What it is TOLD then still varies by door — the owner
        # door re-checks its rowcount and answers 404, but /accounts/rename
        # and /accounts/classify answer 200 for an id that no longer exists.
        # Making those two honest is a web-layer fix; the lock is what stops
        # the edit landing on a doomed row in the first place.
        if not conn.execute(
                "SELECT 1 FROM accounts WHERE id = %s FOR UPDATE",
                (old_id,)).fetchone():
            return False
        conn.execute(
            """INSERT INTO accounts (id, item_id, name, display_name,
                   official_name, type, subtype, type_user_set, mask,
                   balance_current, balance_available, balance_limit,
                   currency, updated_at, raw, entity_id, user_removed_at,
                   owner, default_member_id, default_member_set_at)
               SELECT %s, %s, name, display_name, official_name, type,
                      subtype, type_user_set, mask, balance_current,
                      balance_available, balance_limit, currency, now(),
                      raw, entity_id, user_removed_at, owner,
                      default_member_id, default_member_set_at
                 FROM accounts WHERE id = %s""",
            (new_id, new_item_id, old_id))
        _fold_card_users(conn, old_id, new_id)
        for table, col in ACCOUNT_REFS:
            conn.execute(
                f"UPDATE {table} SET {col} = %s WHERE {col} = %s",
                (new_id, old_id))
        _carry_forecast_nights(conn, old_id, new_id)
        _carry_loan_links(conn, old_id, new_id)
        # a file row's note that a feed set its copy aside names the feed
        # account by id inside raw, where no foreign key reaches
        from .base import carry_stood_in_accounts
        carry_stood_in_accounts(conn, old_id, new_id)
        conn.execute("DELETE FROM accounts WHERE id = %s", (old_id,))
        # the entity scope stamped at checkout still names the old id
        from ..db import tenancy
        tenancy.set_entity_scope(conn)
    return True


# The columns to copy and every column pointing at transactions.id, read
# from the catalog rather than a hand-list, and cached for the process
# because the schema does not move under a running server. A missed child
# column would be CASCADE-DELETED along with the row it points at, taking
# a person's note, receipt or reimbursement pairing with it — the same
# hazard ACCOUNT_REFS exists to close, one table down.
_TXN_SHAPE: tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None = None


def _txn_shape(conn):
    global _TXN_SHAPE
    if _TXN_SHAPE is None:
        cols = tuple(
            r["column_name"] for r in conn.execute(
                """SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'transactions'
                      AND is_generated = 'NEVER'
                      AND column_name <> 'id'
                    ORDER BY ordinal_position""").fetchall())
        refs = tuple(
            (r["tbl"], r["col"]) for r in conn.execute(
                """SELECT cl.relname AS tbl, src.attname AS col
                     FROM pg_constraint c
                     JOIN pg_class cl ON cl.oid = c.conrelid
                     CROSS JOIN LATERAL
                          unnest(c.conkey, c.confkey) AS k(s, f)
                     JOIN pg_attribute src ON src.attrelid = c.conrelid
                                          AND src.attnum = k.s
                     JOIN pg_attribute tgt ON tgt.attrelid = c.confrelid
                                          AND tgt.attnum = k.f
                    WHERE c.contype = 'f'
                      AND c.confrelid = 'transactions'::regclass
                      AND tgt.attname = 'id'""").fetchall())
        _TXN_SHAPE = (cols, refs)
    return _TXN_SHAPE


def _rewrite_txn_id(conn, old_id: str, new_id: str) -> bool:
    """Move a transaction row, and everything pointing at it, to the id
    the aggregator uses for the same charge.

    The account half of adoption renames the restored row into the
    incoming Plaid id so the sync path afterwards carries no indirection.
    Transactions need the same thing for the same reason: Plaid's later
    `removed` and `modified` deltas name the id the new link minted, and
    a restored row still wearing its old id is not there to be found —
    a reversed charge silently stays on the books.

    Copy-repoint-delete for the same reason `_rewrite_account_id` uses it:
    the children reference the row with a plain foreign key (no ON UPDATE),
    so neither end can move first.

    False when the new id is already held — then there is nothing to carry
    and renaming would collide with a row we have — and False when the old
    row is gone by the time the lock is taken.

    The one-pair case of `rewrite_txn_ids`, so there is one list of what
    follows a row, not two."""
    return rewrite_txn_ids(conn, [(old_id, new_id)])[0]


# Pairs moved per transaction by `rewrite_txn_ids`. Each slice holds the
# pairing lock and its rows until it commits, so a slice is kept small
# enough that the matcher and a web edit wait a moment, not a whole re-id.
_REWRITE_SLICE = 1000


def _txn_children(refs) -> tuple[tuple[str, str], ...]:
    """Every column a row's id must follow it into: the declared foreign
    keys plus the references no catalog scan can see.

    transactions.pending_transaction_id is a plain TEXT self-reference,
    NOT a declared foreign key — and restore.py round-trips the column, so
    two restored rows in one ledger can point at each other through it.
    Without it the sibling's pointer would keep naming an id the rename
    just deleted. manual_categories.transaction_id is the pin that records
    "a person decided this category"; it is listed explicitly so a schema
    that drops its foreign key still carries it — left behind, the renamed
    row would lose its protection against re-stamping."""
    out = list(refs)
    for extra in (("transactions", "pending_transaction_id"),
                  ("manual_categories", "transaction_id")):
        if extra not in out:
            out.append(extra)
    return tuple(out)


def _independent_slices(pairs):
    """Cut `pairs` into runs, in order, in which no pair shares an id with
    an earlier pair of the same run.

    Inside such a run the moves cannot see one another — no move frees,
    takes or deletes an id another one reads — so carrying the run in one
    set of statements lands exactly where carrying it one pair at a time,
    in order, would. A pair that does share one (a chain a->b then b->c,
    a second move onto one new id) opens the next run, which runs after
    the first has landed, as it would have one at a time."""
    run: list[tuple[str, str]] = []
    seen: set[str] = set()
    for o, n in pairs:
        if len(run) >= _REWRITE_SLICE or o in seen or n in seen:
            yield run
            run, seen = [], set()
        run.append((o, n))
        seen.update((o, n))
    if run:
        yield run


def rewrite_txn_ids(conn, pairs) -> list[bool]:
    """Move many transaction rows, each with everything pointing at it,
    old id -> new id: `_rewrite_txn_id` for a list, with a constant number
    of statements per slice rather than a dozen per row.

    Per row, the carry costs a full-ledger scan (the pending pointer and
    the refused-receipt arrays have no index on the id), so a re-id of
    every file row of a long statement history one row at a time is
    moved x ledger work — and it runs while the deploy's migrate holds
    app start. Set-based, each slice is one pass per child table.

    Same outcome as calling `_rewrite_txn_id` on each pair in order (see
    `_independent_slices`), each slice in its own transaction. Returns,
    aligned with `pairs`, whether each pair moved."""
    pairs = list(pairs)
    done: list[bool] = []
    for run in _independent_slices(pairs):
        done.extend(_rewrite_txn_slice(conn, run))
    return done


def _rewrite_txn_slice(conn, run) -> list[bool]:
    news = [n for _, n in run]
    held = {r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE id = ANY(%s)",
        (news,)).fetchall()}
    want = [(o, n) for o, n in run if n not in held]
    if not want:
        return [False] * len(run)
    cols, refs = _txn_shape(conn)
    collist = ", ".join(cols)
    from_old = ", ".join(f"t.{c}" for c in cols)
    from .reanchor import hold_pairing_and_people_locks
    moved: set[str] = set()
    with conn.transaction():
        # The pairing lock first, before any row, as every carry takes it
        # (pairing lock, then rows): the rename moves a person's "not this
        # charge" onto the new id and deletes the old row, and a receipt
        # matcher running meanwhile — which read the refusal under the old
        # id — must either finish before the move or start after it, never
        # pair the receipt with the new id in between. The people lock
        # next: the copy carries each row's people and its lines' people.
        hold_pairing_and_people_locks(conn)
        # A held merchant-wide undo that names any of these rows is locked
        # BEFORE the rows, the order the undo door keeps (its own row, then
        # the rows it restores): the carry below rewrites that undo in this
        # transaction, and taking the rows first would let an undo claimed
        # meanwhile hold its row while waiting on ours, each waiting on the
        # other until one is aborted.
        conn.execute(
            "SELECT 1 FROM category_undo u WHERE EXISTS ("
            "  SELECT 1 FROM jsonb_array_elements("
            "    CASE WHEN jsonb_typeof(u.payload->'affected') = 'array'"
            "         THEN u.payload->'affected' ELSE '[]'::jsonb END) AS a(v)"
            "   WHERE jsonb_typeof(a.v) = 'object'"
            "     AND a.v->>'id' = ANY(%s)) FOR UPDATE",
            ([o for o, _ in want],))
        # LOCK the rows being renamed before reading them. The insert below
        # is a snapshot copy and the delete at the end drops whatever the
        # row holds at that moment, so a web edit committing in between (a
        # category override, an owner, a note) is copied by neither and
        # destroyed by the delete — silently, with a 200 already returned
        # for the write that vanished. This runs in the worker while the
        # owner is using the app, so "in between" is a real window.
        #
        # FOR UPDATE makes that writer wait for the rename and then see the
        # old id is gone. Every API door that mutates a transaction by id
        # re-checks existence and answers 404 for an id it cannot find, so
        # the person is told their edit did not land instead of being told
        # it did. Rows are locked in id order so two re-ids over
        # overlapping rows cannot deadlock on each other.
        moved = {r["id"] for r in conn.execute(
            "SELECT id FROM transactions WHERE id = ANY(%s) "
            "ORDER BY id FOR UPDATE",
            ([o for o, _ in want],)).fetchall()}
        go = [(o, n) for o, n in want if o in moved]
        if not go:
            return [False] * len(run)
        olds = [o for o, _ in go]
        news = [n for _, n in go]
        conn.execute(
            f"INSERT INTO transactions (id, {collist}) "
            f"SELECT m.new_id, {from_old} "
            "FROM unnest(%s::text[], %s::text[]) AS m(old_id, new_id) "
            "JOIN transactions t ON t.id = m.old_id",
            (olds, news))
        for table, col in _txn_children(refs):
            conn.execute(
                f"UPDATE {table} AS c SET {col} = m.new_id "
                "FROM unnest(%s::text[], %s::text[]) AS m(old_id, new_id) "
                f"WHERE c.{col} = m.old_id",
                (olds, news))
        # a person's "not this charge" names the charge by id and lives in
        # an array, which no foreign key scan can see: left on the old id,
        # the matcher would read the renamed row as a charge the receipt
        # was never refused and pair it straight back
        from .base import carry_undo_payloads, carry_unmatch_memory
        carry_unmatch_memory(conn, olds, news)
        # a held category undo names its rows by id too: moved here, in the
        # slice's own transaction, it is never seen naming a gone row
        carry_undo_payloads(conn, olds, news)
        conn.execute("DELETE FROM transactions WHERE id = ANY(%s)", (olds,))
    return [n not in held and o in moved for o, n in run]


# How many times an adoption may find the settings row busy and start over
# before it waits for the row up front instead. See `_adopt_one`.
_SETTINGS_TRIES = 3


def _settings_row_lock(conn, *, wait: bool) -> None:
    """Lock the household's settings row for the rest of the transaction.

    `wait=False` is a TRY: it raises LockNotAvailable rather than queue.
    No row means no document naming an account, and then there is nothing
    to lock — the rewrite's own `config_txn` seeds one if it needs to."""
    conn.execute("SELECT 1 FROM tenant_settings FOR UPDATE"
                 + ("" if wait else " NOWAIT"))


def _adopt_one(conn, old: dict, new_id: str, item_id: str):
    """Rename one restored account onto the incoming id, record it, and
    carry the rename into the settings document — one transaction.

    Returns (moved, cutoff, touched).

    LOCK ORDER. Every door that writes both the settings document and an
    account row takes the tenant_settings row FIRST and the accounts row
    after (see `budget.config_txn`, where the order is written down). This
    move needs the two the other way round in time — the account row at
    the start, the document at the end — and it may not simply wait for
    the settings row while holding the account: a classify or a business
    assignment holding settings and waiting for this account is then a
    deadlock, and whichever side PostgreSQL aborts loses (the door answers
    500; a lost adoption leaves the duplicated history it exists to
    prevent).

    So it only ever TRIES the settings row out of order. A try never waits
    and so can never close a cycle. When the row is busy the whole move
    rolls back — releasing the account — waits for the settings writer to
    finish with nothing held, and starts again. The last attempt takes the
    settings row first, in the canonical order, so a household whose
    settings are saved continuously still gets its adoption.

    Why the document is not simply locked first every time: a lock taken
    inside a transaction is held until it commits, so taken first it spans
    the accounts DELETE, the pending sweep and the bookkeeping INSERT too.
    Every settings writer in the household (the settings page, the wizard,
    the budget seed) would queue behind row work that has nothing to do
    with the document, once per adopted account, on the synchronous
    link-exchange path. Taking it last keeps that wait to the
    read-modify-write it protects.
    """
    from .reanchor import hold_pairing_and_people_locks
    for attempt in range(_SETTINGS_TRIES):
        in_order = attempt == _SETTINGS_TRIES - 1
        touched: list[str] = []
        try:
            with conn.transaction():
                # the pending sweep below retires rows; the pairing lock
                # comes first, before the rename touches any of them (see
                # reanchor.hold_pairing_lock), then the people lock — the
                # rename copies the account's person — and only then the
                # settings row
                hold_pairing_and_people_locks(conn)
                if in_order:
                    _settings_row_lock(conn, wait=True)
                # The floor is where the FEED's own restored rows begin, not
                # the oldest row of any source: file-imported history from
                # years before the link says nothing about the months between
                # it and the first feed row, and a floor taken from it would
                # date-drop that whole gap as "certainly held". An account the
                # restore holds ONLY as file rows is held by them, so there the
                # oldest of those is the floor. The feed's newest row is
                # noted beside it for the same reason at the other end: a
                # statement imported after the old feed died says nothing
                # about the months between the two.
                from .base import FILE_IMPORT_ID_PREFIXES
                span = conn.execute(
                    "SELECT max(date) AS hi, min(date) AS lo_any,"
                    " min(date) FILTER (WHERE NOT (id LIKE ANY(%s))) AS lo,"
                    " max(date) FILTER (WHERE NOT (id LIKE ANY(%s)))"
                    "   AS feed_to"
                    " FROM transactions WHERE account_id = %s AND removed = 0",
                    (*[[pfx + "%" for pfx in FILE_IMPORT_ID_PREFIXES]] * 2,
                     old["id"])).fetchone()
                cutoff = span["hi"]
                history_from = span["lo"] or span["lo_any"]
                moved = _rewrite_account_id(conn, old["id"], new_id, item_id)
                if moved:
                    _clear_guard_marks(conn, new_id)
                    _retire_orphaned_pending(conn, new_id)
                    conn.execute(
                        """INSERT INTO account_adoptions
                               (account_id, old_account_id, item_id, cutoff_date,
                                history_from, guard_ledger)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (new_id, old["id"], item_id, cutoff, history_from,
                         _new_ledger([], span["feed_to"], cutoff)))
                    # The FK-less half of the rename, in the same
                    # transaction for the same reason as the rest: a
                    # settings document still naming the deleted id is a
                    # half-done rename that nothing ever revisits. Never
                    # before the rename: the row may be gone by now
                    # (`moved` False), and rewriting the config for a
                    # rename that did not happen would point the budget at
                    # an account this tenant does not have.
                    if not in_order:
                        _settings_row_lock(conn, wait=False)
                    touched = _rewrite_account_id_in_config(
                        conn, old["id"], new_id)
            return moved, cutoff, touched
        except psycopg.errors.LockNotAvailable:
            # wait for the settings writer with nothing held, then retry
            with conn.transaction():
                _settings_row_lock(conn, wait=True)
    raise AssertionError("unreachable: the last attempt waits in order")


def adopt_accounts(conn, *, item_id: str, institution_id: str | None,
                   institution_name: str | None,
                   incoming: list[dict]) -> list[dict]:
    """Adopt restored accounts onto a freshly linked item.

    `incoming` is Plaid's account list — dicts with at least
    `account_id`, `mask`, `type`. Returns one record per adoption.
    Call BEFORE the accounts are upserted: the rewrite renames the
    existing row into the incoming id, so the ordinary upsert then lands
    on that same row instead of inserting a second one.
    """
    pool = _candidates(conn, institution_id, institution_name, item_id)
    if not pool:
        # Nothing to adopt still leaves the successor question open: a
        # shell with no accounts left on it holds no history, and the live
        # link is what replaced it.
        retire_replaced_shells(conn, live_item_id=item_id, incoming=incoming)
        return []
    donors: set[str] = set()
    done: list[dict] = []
    for acct, old in pair_accounts(pool, incoming):
        new_id = str(acct.get("account_id") or "")
        mask = (acct.get("mask") or "").strip()
        if not new_id:
            continue                      # no id, nothing to rename onto
        if conn.execute("SELECT 1 FROM accounts WHERE id = %s",
                        (new_id,)).fetchone():
            continue                      # already ours; nothing to adopt
        # The rename and the row that RECORDS it are one move, not two.
        # The connection is autocommit, so with the bookkeeping outside the
        # rename's transaction a crash in the gap (deploy restart, OOM,
        # dropped connection) would leave the account wearing the incoming
        # Plaid id with no `account_adoptions` row behind it — and that
        # state is unrecoverable, not merely untidy: `_candidates` only
        # looks at TOKENLESS items, so the renamed account would sit on the
        # live item and never be revisited, while `filter_incoming`
        # keys entirely off `pending()` and short-circuits when there is no
        # adoption row. The very next page of the same backfill would then
        # insert two years of Plaid history alongside the restored copy of
        # it, under ids that collide with nothing. Committing them together
        # means the retry sees either both or neither.
        moved, cutoff, touched = _adopt_one(conn, old, new_id, item_id)
        if touched:
            log.info("reconnect: carried %s onto the new account id in %s",
                     old["id"], ", ".join(touched))
        if not moved:
            # The candidate was read on an autocommit connection, so it can
            # be removed between the scan and the lock. Nothing moved, so
            # record no adoption: an adoption row for an account that does
            # not exist would keep the one-shot backfill guard open on it.
            continue
        donors.add(old["item_id"])
        done.append({"account_id": new_id, "old_account_id": old["id"],
                     "name": old["name"], "mask": mask,
                     "cutoff_date": cutoff})
        log.info("reconnect: adopted %s onto %s (cutoff %s)",
                 old["id"], new_id, cutoff)
    _retire_donors(conn, donors)
    # and any other shell this link replaced: adopting nothing from a
    # connection does not mean the new link is not its successor — only
    # that the accounts arrived under ids we already held.
    retire_replaced_shells(conn, live_item_id=item_id, incoming=incoming)
    return done


def _opaque(tok: str) -> bool:
    """A bank-descriptor token rather than a merchant word: carries digits
    or is a long alphanumeric code ('a1b2c3d4e5f6g7h', 'xx1234')."""
    return any(ch.isdigit() for ch in tok) or len(tok) > 14


def dedupe_twins(conn, account_id: str, *, apply: bool = True) -> list[dict]:
    """Retire the second lineage of a transaction that reached one account
    twice under two ids — the seam a restore + reconnect leaves when the
    restored history and the fresh link's backfill both land on the same
    account without passing through the incoming guard (a link synced
    before the restore was adopted onto it).

    A twin is: same account, same date, same amount, different id, both
    live, and names that are NOT positively distinct (shared token, or an
    opaque descriptor on one side — the importers' own rule). Two real
    same-day charges with different merchants stay; two $4.50 coffees at
    the same shop on one day do NOT — the rule cannot tell a re-described
    charge from a repeated one. So this never runs on its own: a
    tenant-wide sweep proposes mostly real repeats (same-day bookings,
    recurring payroll and contribution lines land on one date at one
    amount all the time). It is an OPERATOR tool for one account whose
    seam is known, dry-run first, and the report is what says whether the
    pairs are twins.

    The survivor is the row a person would keep: posted over pending, the
    cleaner description over the raw descriptor, the one carrying user
    state (override / owner / entity) over the bare one, then a stable
    tie-break on id. The loser is flagged removed (never deleted), and any
    user state it alone carried moves to the survivor."""
    from .dedup import _tokens
    rows = conn.execute(
        """SELECT id, date, amount, name, merchant_name, pending,
                  category_override, override_source, owner_override,
                  people_override, entity_id, merchant_id
             FROM transactions
            WHERE account_id = %s AND removed = 0 AND amount IS NOT NULL
            ORDER BY date, amount, id""", (account_id,)).fetchall()
    cells: dict[tuple, list] = {}
    for r in rows:
        cells.setdefault((r["date"], round(float(r["amount"]) * 100)), []).append(dict(r))
    out: list[dict] = []
    from .dedup import _distinct_names as _dn  # local alias for the loop
    for group in cells.values():
        if len(group) < 2:
            continue
        live = list(group)
        # Find one non-distinct pair, retire the loser, then RESTART the
        # scan of what is left. Mutating the list mid-walk could compare a
        # survivor against itself — three rows [A, B, C] with A/C twins would
        # retire A and then match C against its own dict, deleting a genuine
        # transaction.
        changed = True
        while changed and len(live) > 1:
            changed = False
            for i in range(len(live)):
                for j in range(i + 1, len(live)):
                    a, b = live[i], live[j]
                    ta = _tokens(a["name"], a["merchant_name"])
                    tb = _tokens(b["name"], b["merchant_name"])
                    if _dn(ta, tb):
                        continue
                    keep, lose = _pick_survivor(a, ta, b, tb)
                    out.append({"account_id": account_id, "date": str(a["date"]),
                                "amount": a["amount"], "kept": keep["id"],
                                "kept_name": keep["name"], "removed": lose["id"],
                                "removed_name": lose["name"]})
                    if apply:
                        _retire_twin(conn, keep["id"], lose["id"])
                    live.remove(lose)
                    changed = True
                    break
                if changed:
                    break
    if out and apply:
        log.info("twins: retired %s duplicate lineage rows on %s", len(out), account_id)
    return out


def _retire_twin(conn, keep_id: str, lose_id: str) -> None:
    """Retire `lose_id` in favour of `keep_id`, losing nothing a person
    put on either row.

    User state (category / owner / entity) merges from the CURRENT row in
    the database, not from whatever was read when the scan started — an
    edit landing between the scan and the retirement must survive. And
    everything attached to the retired row by its id — notes, receipts,
    reimbursement and business flags, a hand split — moves to the survivor, because
    every read path filters removed = 0 and would otherwise hide them.

    One transaction under the pairing lock, taken before either row is
    written: a link being made on the retired row either commits first or
    waits and finds it retired, never lands on it afterwards."""
    from .reanchor import hold_pairing_and_people_locks
    with conn.transaction():
        # the people lock next: the retire carries the twin's people
        hold_pairing_and_people_locks(conn)
        _retire_twin_locked(conn, keep_id, lose_id)


def _retire_twin_locked(conn, keep_id: str, lose_id: str) -> None:
    # The losing row is retired first, because the move below only carries
    # from a retired row onto a live one, and then everything a person put
    # on it goes across through the same move the re-anchor sweep uses:
    # overrides with the kind that set them, notes, receipts and the
    # receipts they refused, flags, a hand split, store-order matches, the
    # Schedule C class, equity movements and reimbursement pairings. Only
    # an answer the survivor already holds differently stays behind.
    #
    # retired_at then makes the retirement a decision rather than the
    # feed's state: the losing id usually belongs to a live feed lineage,
    # which re-sends it inside its window, and the upsert brings back any
    # row the feed re-reports unless it carries the stamp. The same stamp
    # takes the row out of the re-anchor sweep, which is safe only because
    # the full move has already run here — what is left is exactly what
    # the sweep would leave too, since the survivor is the twin it finds.
    from .reanchor import _move
    was = conn.execute("SELECT removed FROM transactions WHERE id = %s",
                       (lose_id,)).fetchone()
    conn.execute("UPDATE transactions SET removed = 1 WHERE id = %s",
                 (lose_id,))
    if _move(conn, lose_id, keep_id) is None:
        # the survivor stopped being live after the scan chose it (a pull
        # restated the account); retiring onto it would hide both copies
        conn.execute("UPDATE transactions SET removed = %s WHERE id = %s",
                     (was["removed"] if was else 0, lose_id))
        return
    conn.execute("UPDATE transactions SET"
                 " retired_at = COALESCE(retired_at, now()) WHERE id = %s",
                 (lose_id,))


def _pick_survivor(a: dict, ta: set, b: dict, tb: set) -> tuple[dict, dict]:
    def score(r, toks):
        opaque = sum(1 for t in toks if _opaque(t))
        # an empty pin wearing a kind is "use automatic" — a person's answer
        # as much as a category is, so it counts as state
        state = int(bool(r["category_override"] or r["override_source"]
                         or r["owner_override"] or r["people_override"]
                         or r["entity_id"]))
        return (0 if r["pending"] else 1,          # posted beats pending
                -opaque,                           # cleaner name wins
                state,                             # user state wins
                1 if r["merchant_id"] else 0,      # resolved merchant wins
                r["id"] < (b["id"] if r is a else a["id"]))   # stable tie-break
    sa, sb = score(a, ta), score(b, tb)
    return (a, b) if sa >= sb else (b, a)


# archived_reason on a connection a new link adopted accounts from; every
# door that would bring a disconnected connection back refuses it
DONOR_RETIRED = "reconnected — accounts adopted by a new link"


def _retire_donors(conn, item_ids: set) -> None:
    """Archive a donor item once a reconnect has adopted from it.

    Retiring only a donor left completely EMPTY sounds careful and is
    wrong in practice. A reconnect frequently leaves something behind — a
    closed account from years ago, a lineage the new link no longer
    returns — and that shell then sits in the app saying "sync failing"
    forever, because it has no token and never will again.

    A donor is by definition the connection the new link REPLACED: its
    credentials are gone, nothing on it can ever sync, and the accounts it
    still holds are history. Archiving says exactly that — the Accounts
    page renders it quietly in the closed-lineage section, the connections
    query hides it from the health list, and it stops holding a slot
    against the institution cap.

    Archiving does NOT put its accounts out of reach: adoption keys on the
    absence of a token, not on status, so re-linking that bank later can
    still claim them.
    """
    for iid in item_ids:
        conn.execute(
            """UPDATE items SET status = 'archived',
                   archived_reason = %s,
                   archived_at = now()
               WHERE id = %s AND COALESCE(status,'') != 'archived'""",
            (DONOR_RETIRED, iid))
        # A SimpleFIN or MX bank that was already disconnected, with its
        # bridge or on its own, is archived, so the update above passes it
        # by — but whatever it was disconnected for, a new setup token or
        # the reconnect door could bring it back. Its next pull would then
        # re-create the accounts this link just adopted, every one a
        # duplicate; and left empty it would read as a bank the owner
        # deleted. The new link replaced it, so it is marked so. A Plaid
        # one keeps its reason: that is what lists it as removed by the
        # bank feed and replaced, and nothing brings it back.
        conn.execute(
            "UPDATE items SET archived_reason = %s "
            "WHERE id = %s AND aggregator IN ('simplefin-org', 'mx')",
            (DONOR_RETIRED, iid))
        log.info("reconnect: retired donor item %s", iid)


def _retire_orphaned_pending(conn, account_id: str) -> int:
    """Drop the account's PENDING rows as the reconnect lands.

    A pending transaction is a promise that its own item will post it
    later. After a restore that item is gone, so the promise can never be
    kept: the row will sit there for ever, and when the bank posts the
    real charge the fresh link delivers it under a NEW id that collides
    with nothing. That is the duplicate — a recurring payee appearing
    twice, once for each lineage.

    Retiring them here is honest: they are unresolvable, and the incoming
    backfill is about to supply the posted version of each. Under the
    pairing lock, like every retire; the adoption already holds it, and a
    session holding it gets it again at once.
    """
    from .reanchor import hold_pairing_lock
    with conn.transaction():
        hold_pairing_lock(conn)
        cur = conn.execute(
            "UPDATE transactions SET removed = 1 "
            "WHERE account_id = %s AND pending = 1 AND removed = 0",
            (account_id,))
    if cur.rowcount:
        log.info("reconnect: retired %s unresolvable pending rows on %s",
                 cur.rowcount, account_id)
    return cur.rowcount


def pending(conn, account_id: str) -> dict | None:
    """The live adoption for an account, if its backfill is still being
    reconciled."""
    return conn.execute(
        """SELECT account_id, adopted_at, cutoff_date, history_from,
                  live_from, guard_ledger
             FROM account_adoptions
            WHERE account_id = %s AND reconciled_at IS NULL
              AND adopted_at > now() - make_interval(days => %s)
            ORDER BY adopted_at DESC LIMIT 1""",
        (account_id, RECONCILE_DAYS)).fetchone()


def _within_reach(dates) -> list[dt.date]:
    """Every day the matcher can reach from these. Read as days, never as
    one span: a whole run's rows near both ends of the restored history
    would otherwise pull in the years between, which none of them can
    match, and run a large account past the pool's limit."""
    from .dedup import WINDOW_DAYS
    return sorted({d + dt.timedelta(days=k) for d in set(dates)
                   for k in range(-WINDOW_DAYS, WINDOW_DAYS + 1)})


class _Absorbed:
    """WHICH restored row absorbed an incoming one — when that is PROVABLE.

    The seam matcher answers whether an incoming charge is one the restore
    already holds; it does not say which row it matched, and the row is
    what the incoming Plaid id has to be carried onto. This re-identifies
    it, and the whole design question is what makes the answer safe to act
    on, because acting on a wrong one is not a missed repair — it moves a
    LIVE charge's identity onto a different charge, and every later
    `removed`/`modified` delta for both then lands on the wrong row or on
    nothing at all.

    Three conditions, all of which must hold:

      * the candidate is provably part of what the RESTORE brought back.
        The cutoff is `max(date)` over the account's live rows at the
        moment of adoption, so no restored row is dated after it — which
        makes `date <= cutoff` a proof, not a heuristic, that a candidate
        predates the reconnect. A restore merged onto an account the link
        had already filled records the day before the live lineage's first
        row instead (see `_merge_one`), so the same proof holds there. Without it the candidate set is every live
        row in the window, so a charge that arrives days AFTER the
        reconnect (still inside the 14-day guard) could be picked as "the
        row the matcher consumed" and have its Plaid id overwritten;
      * no other candidate could have been the match. Two rows a person
        could not tell apart are exactly where re-identification is a
        guess;
      * the one candidate shares a name TOKEN with the incoming row. The
        sibling `Deduper` will also claim on same-day amount alone when the
        names merely fail to contradict each other (an opaque bank
        descriptor is no evidence either way) — that is the right rule for
        DROPPING a duplicate, and the wrong one for deciding whose identity
        to move, because it rests on the absence of evidence rather than
        the presence of any.

    Anything short of all three carries nothing and the guard only drops the
    duplicate: a missed correction beats a corrupted row.
    """

    def __init__(self, conn, account_id: str, dates: list,
                 cutoff: dt.date, *, skip_ids: set | None = None,
                 spoken_for: set | None = None):
        from .dedup import MAX_CANDIDATES, _tokens
        self._cells: dict[tuple[int, dt.date], list[dict]] = {}
        # limit + 1 so the cap is DETECTED rather than silently applied —
        # the sibling `dedup.Deduper` fetches the same way. It raises;
        # this one cannot, because it runs inside a sync rather than a
        # re-runnable file import, and the carry is best-effort by design.
        # So it degrades explicitly: carry NOTHING and say so, instead of
        # matching against an arbitrary subset (LIMIT with no ORDER BY
        # returns whichever rows Postgres reached first) and renaming a
        # row on evidence that was never complete.
        rows = conn.execute(
            # spoken_for: rows earlier pages already accounted for (see
            # the guard ledger), which stand for one charge each
            """SELECT id, date, amount, name, merchant_name
                  FROM transactions t
                 WHERE account_id = %s AND removed = 0
                   AND amount IS NOT NULL
                   AND date <= %s
                   AND date = ANY(%s)
                   AND NOT (id = ANY(%s))
                   AND NOT """ + _NEW_LINKS_ROW + """
                 LIMIT %s""",
            (account_id, cutoff, _within_reach(dates),
             list(spoken_for or ()),
             MAX_CANDIDATES + 1)).fetchall()
        if len(rows) > MAX_CANDIDATES:
            log.warning("reconnect: account %s holds more than %s rows in "
                        "the adoption window — carrying no Plaid ids for "
                        "it (a missed correction beats a wrong rename)",
                        account_id, MAX_CANDIDATES)
            return
        for r in rows:
            # A row wearing an id this very backfill is delivering is a row
            # an earlier page already carried an id onto. Renaming it again
            # would strip the id Plaid has ALREADY started addressing it by.
            if skip_ids and r["id"] in skip_ids:
                continue
            cell = (round(float(r["amount"]) * 100), r["date"])
            self._cells.setdefault(cell, []).append(
                {"id": r["id"],
                 "tokens": _tokens(r["name"], r["merchant_name"])})

    def carries(self, claims: list) -> dict:
        """{handle: restored id to carry the incoming id onto} for the
        claims (handle, date, amount, tokens, paired id) the seam matcher
        made.

        A claim carries when the row it paired with is the ONE candidate
        in reach a person could take it for — none other of the same
        amount within WINDOW_DAYS whose name does not contradict — and
        that row shares a name token with it. A candidate another claim
        has already carried onto is accounted for and no longer counts
        against the rest. That is asked to a fixed point rather than in
        the order the claims arrived: carrying one row can only make
        another provable, never less, so every order reaches the same
        answer, where a single walk would carry more or less depending on
        which identical-looking charge happened to come first."""
        from .dedup import WINDOW_DAYS, _distinct_names
        out: dict = {}
        onto: set = set()
        changed = True
        while changed:
            changed = False
            for h, date, amount, tokens, paired in claims:
                if h in out:
                    continue
                cents = round(amount * 100)
                hits = [c for k in range(-WINDOW_DAYS, WINDOW_DAYS + 1)
                        for c in self._cells.get(
                            (cents, date + dt.timedelta(days=k)), ())
                        if c["id"] not in onto
                        and not _distinct_names(tokens, c["tokens"])]
                if (len(hits) == 1 and hits[0]["id"] == paired
                        and tokens & hits[0]["tokens"]):
                    out[h] = paired
                    onto.add(paired)
                    changed = True
        return out


def filter_incoming(conn, account_id: str, txns: list, *,
                    withdrawn: bool = False) -> tuple[list, dict]:
    """Drop the part of a backfill the restore already holds.

    `txns` are objects (or dicts) with .date/.amount/.name for one
    account: everything one sync delivered for it, called "the page" below,
    since only a decision over all of it pairs each charge with its own
    re-delivery. Returns (kept, stats). A no-op — same list, zero stats —
    when the account has no adoption awaiting reconciliation, so this is
    safe to call on every sync.

    `withdrawn` says the bank took these rows back within the same sync,
    and is asked after the rows that stand have been: one may then be only
    the restored row of its own day that none of those is, a charge the
    bank withdrew since the backup. A withdrawn new charge finds none.

    A row the guard drops has its incoming id carried onto the restored
    copy it duplicated, so the two identities meet permanently: Plaid's
    later `removed` and `modified` deltas name that id, and without the
    carry they land on nothing at all.
    """
    adopt = pending(conn, account_id)
    if not adopt or not adopt["cutoff_date"]:
        return txns, {}
    cutoff = adopt["cutoff_date"]
    if isinstance(cutoff, dt.datetime):
        cutoff = cutoff.date()
    history_from = adopt.get("history_from")
    if isinstance(history_from, dt.datetime):
        history_from = history_from.date()
    live_from = adopt.get("live_from")
    if isinstance(live_from, dt.datetime):
        live_from = live_from.date()

    def _f(t, name):
        return t.get(name) if isinstance(t, dict) else getattr(t, name, None)

    def _day(t):
        d = _f(t, "date")
        if isinstance(d, dt.datetime):
            return d.date()
        if isinstance(d, str):
            return dt.date.fromisoformat(d[:10])
        return d

    # An id we ALREADY hold is a correction to that row, never a second
    # copy of it: `modified` re-delivers a transaction under the id it was
    # first given. Dropping one — on the date rule or through the matcher,
    # which happily matches a row against itself — would discard the
    # correction silently, so the guard never looks at them.
    ids = [i for i in (_f(t, "id") for t in txns) if i]
    held = {r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE id = ANY(%s)", (ids,)).fetchall()
        } if ids else set()
    passthrough = [t for t in txns if _f(t, "id") in held]
    txns = [t for t in txns if _f(t, "id") not in held]

    # What earlier pages of this backfill accounted for (see the guard
    # ledger above). An id an earlier page already dropped as a copy is the
    # same copy again — a `modified` restating it, or the replay sending it
    # twice — and is dropped as it was, not matched afresh: a fresh match
    # would use up a second restored row, or the settlement of a hold.
    ledger = adopt.get("guard_ledger") or {}
    absorbed_ids: dict = dict(ledger.get("absorbed") or {})
    settled_by: dict = dict(ledger.get("settled") or {})
    awaiting = [h for h in ledger.get("awaiting") or ()
                if h not in settled_by]
    new_absorbed: dict = {}
    new_settled: dict = {}
    redelivered = [t for t in txns if _f(t, "id") in absorbed_ids]
    txns = [t for t in txns if _f(t, "id") not in absorbed_ids]
    spoken_for = set(absorbed_ids.values()) | set(settled_by.values())
    # a settlement an earlier delivery of this page already named, not
    # stored since: matched afresh it could go as a copy of a neighbour
    named = set(settled_by.values())
    passthrough += [t for t in txns if _f(t, "id") in named]
    txns = [t for t in txns if _f(t, "id") not in named]

    # Only the DEEP backfill is dropped on the date alone. Rows near the
    # seam are matched instead: blind-dropping everything below the cutoff
    # would let a row that Plaid re-delivered just under the line pass
    # unexamined on a later sync.
    #
    # And the seam has a FAR edge too. The
    # cutoff is the newest date the restore holds on this account, and the
    # matcher's reach is WINDOW_DAYS, so an incoming row dated further past
    # the cutoff than that cannot possibly be a duplicate of anything the
    # restore brought back — it is a charge that happened after the backup
    # was taken. The guard stays open for RECONCILE_DAYS, so without the
    # far edge every ordinary charge of the next fortnight would be
    # run through a duplicate matcher against the tenant's own live
    # history: two same-price coffees a few days apart, and the second is
    # claimed as a copy of the first.
    #
    # The deep drop has a FLOOR as well. "Certainly already held" is only
    # true inside the span the restore covers, and that span can be far
    # shorter than the backfill: a connection linked a few months before
    # the backup carries a few months, while the fresh link replays up to
    # two years. A row older than the oldest one the account brought with
    # it has no copy here at all, and dropping it would lose it for good,
    # since the cursor moves past it. So the date rule applies only from
    # `history_from` (the oldest restored row) up to `deep_before`; rows
    # within the matcher's reach of that floor are matched, and anything
    # older is kept as it is. An adoption recorded without the floor keeps
    # the old rule, which is the most it can prove. The drop's near end is
    # measured from the feed's own newest restored row for the same reason
    # (`feed_to`): a file imported later moves the cutoff, and the months
    # between the two are matched like the seam.
    from .base import is_file_import_id
    from .dedup import WINDOW_DAYS, _tokens
    certain_to = cutoff
    if ledger.get("feed_to"):
        certain_to = min(cutoff, dt.date.fromisoformat(ledger["feed_to"]))
    deep_before = certain_to - dt.timedelta(days=DEEP_BACKFILL_DAYS)
    seam_ends = cutoff + dt.timedelta(days=WINDOW_DAYS)
    if live_from is not None:
        # A restore merged onto a link that already held rows: from the
        # link's first day on, every row is the live lineage's own (the
        # days both covered were paired at the merge), so nothing dated
        # then may be matched against the restored days just before it —
        # a hold's settlement would go as a copy of yesterday's coffee.
        #
        # Nor anything dated after the newest restored day. The reach past
        # the cutoff exists for a second feed that dates a charge a day or
        # two differently; a merge only ever pairs a Plaid account with the
        # same bank's Plaid account, which dates a posted charge the same
        # whichever link delivers it, and the restore's own holds were
        # retired at the merge. So a row past the cutoff is a charge the
        # backup never held — typically the settlement of one of those
        # holds — and matching it would drop it and put its id on a
        # restored row, which the row's own re-delivery on a later page
        # then claims again: two charges, one row.
        seam_ends = min(seam_ends, live_from - dt.timedelta(days=1),
                        cutoff)
    before_history = (history_from - dt.timedelta(days=WINDOW_DAYS)
                      if history_from is not None else None)
    older, overlap, buckets = [], [], []
    kept_before_history = 0
    for t in txns:
        d = _day(t)
        if (d is not None and before_history is not None
                and d < before_history):
            kept_before_history += 1
            buckets.append((t, d, "after"))     # older than the restore
        elif (d is not None and d < deep_before
                and (history_from is None or d >= history_from)):
            older.append(t)
            buckets.append((t, None, "older"))
        elif d is not None and d > seam_ends:
            buckets.append((t, d, "after"))     # past the seam: untouched
        else:
            overlap.append(t)
            buckets.append((t, d, "overlap"))

    # The overlapping days are the only place a genuine new charge and a
    # restored one can be confused, so they get the real matcher rather
    # than a date rule: same amount, within three days, and a shared name
    # token, each existing row absorbing at most one incoming.
    #
    # Which restored row each incoming one is gets decided for the whole
    # page at once (`_seam_decisions`), never row by row in the order the
    # page arrived: Plaid promises no order, and a walk in arrival order
    # let a charge made the morning after the backup take the cutoff day's
    # restored row before that row's own re-delivery reached it.
    dates = [d for t, d, b in buckets if b == "overlap" and d is not None]
    kept, carried, settled_holds = [], 0, 0
    deduped = len(redelivered)
    # (date, amount) of every incoming row dropped as already held, and the
    # file rows a carried id landed on: see _note_file_rows_relied_on
    absorbed_by_held: list[tuple[dt.date, float]] = []
    renamed_file_rows: list[str] = []
    m = None
    if overlap:
        m = _seam_matcher(conn, account_id, dates, cutoff, spoken_for,
                          feed_only=withdrawn)
    holds = (_awaiting_settlement(conn, account_id, awaiting, dates)
             if awaiting and dates and not withdrawn else [])
    rows = [(i, d, float(_f(t, "amount")),
             _tokens(_f(t, "name"), _f(t, "merchant_name")))
            for i, (t, d, bucket) in enumerate(buckets)
            if bucket == "overlap" and d is not None
            and _f(t, "amount") is not None]
    claims, settles = _seam_decisions(
        m, holds, rows, cutoff,
        in_key=lambda i: (buckets[i][1], _f(buckets[i][0], "id") or "",
                          _f(buckets[i][0], "name") or "", i),
        pending=lambda i: bool(_f(buckets[i][0], "pending")),
        same_day_only=withdrawn)
    carries: dict = {}
    if dates and any(_f(buckets[i][0], "id") for i in claims):
        absorbed = _Absorbed(conn, account_id, dates, cutoff,
                             skip_ids=set(ids),
                             spoken_for=spoken_for)
        carries = absorbed.carries(
            [(i, d, amt, toks, claims[i]) for i, d, amt, toks in rows
             if i in claims and _f(buckets[i][0], "id")])
    for i, (t, d, bucket) in enumerate(buckets):
        if bucket == "older":
            continue
        amt = _f(t, "amount")
        if bucket == "after" or d is None or amt is None:
            kept.append(t)
            continue
        hold = settles.get(i)
        if hold is not None:
            # the posted charge of a hold the merge retired: a charge the
            # restore never held as posted, so it is the account's own
            if _f(t, "id"):
                new_settled[hold] = _f(t, "id")
            settled_holds += 1
            kept.append(t)
            continue
        used = claims.get(i)
        if used is None:
            kept.append(t)
            continue
        deduped += 1
        new_id = _f(t, "id")
        if new_id:
            # Which restored row this copy used up, so that no later page
            # offers it again. Rows the matcher cannot tell apart are
            # interchangeable to it, so naming any one of them is exactly
            # as good as naming the right one — for the pool. Moving an
            # identity onto it is a different matter, and waits for
            # `_Absorbed` to prove the row.
            new_absorbed[new_id] = used
        old_id = carries.get(i)
        # Carrying the id is a repair, not the job: if it fails the tenant
        # still gets one copy of the charge, which is what the guard is for.
        try:
            if old_id and _rewrite_txn_id(conn, old_id, new_id):
                # the row now wears the incoming id: that is the row this
                # charge used up
                new_absorbed[new_id] = new_id
                carried += 1
                if is_file_import_id(old_id):
                    renamed_file_rows.append(new_id)
                continue
        except Exception:                            # noqa: BLE001
            log.warning("reconnect: could not carry %s onto %s",
                        new_id, old_id, exc_info=True)
        absorbed_by_held.append((d, float(amt)))
    # The rows dropped by their date are held for certain, but WHICH row
    # holds each is still worth knowing: the bank goes on naming them by the
    # incoming id. They choose last, among what the seam left, and one that
    # finds no partner is dropped all the same.
    new_unmatched: list[str] = []
    if older:
        paired = _pair_dropped(
            conn, account_id, older, cutoff,
            spoken_for | set(claims.values()) | set(new_absorbed.values()),
            _f, _day, same_day_only=withdrawn)
        for i, t in enumerate(older):
            if i in paired and _f(t, "id"):
                new_absorbed[_f(t, "id")] = paired[i]
            elif _f(t, "id"):
                new_unmatched.append(_f(t, "id"))
    for t in older:
        d, amt = _day(t), _f(t, "amount")
        if d is not None and amt is not None:
            absorbed_by_held.append((d, float(amt)))
    _note_file_rows_relied_on(conn, account_id, absorbed_by_held,
                              renamed_file_rows)
    if new_absorbed or new_settled or new_unmatched:
        _remember(conn, adopt, new_absorbed, new_settled, new_unmatched)
    stats = {"dropped_before_cutoff": len(older), "deduped_overlap": deduped,
             "carried_plaid_ids": carried, "cutoff": str(cutoff),
             "kept_before_history": kept_before_history}
    if settled_holds:
        stats["kept_as_settlements"] = settled_holds
    if older or deduped:
        log.info("reconnect: account %s — dropped %s pre-cutoff (%s with no "
                 "restored row to pair), %s overlapping duplicates, carried "
                 "%s ids", account_id, len(older), len(new_unmatched),
                 deduped, carried)
    return passthrough + kept, stats


def _pair_dropped(conn, account_id: str, txns: list, cutoff: dt.date,
                  taken: set, _f, _day, same_day_only: bool = False) -> dict:
    """{position in txns: restored row it is a copy of}, for rows known to
    be copies. The seam's own decision over the rows still free; two rows
    nothing tells apart are taken in the order of their day and id, since
    a swap between identical charges changes nothing anyone can see."""
    from .dedup import _tokens
    rows = [(i, _day(t), float(_f(t, "amount")),
             _tokens(_f(t, "name"), _f(t, "merchant_name")))
            for i, t in enumerate(txns)
            if _day(t) is not None and _f(t, "amount") is not None]
    if not rows:
        return {}
    try:
        m = _seam_matcher(conn, account_id, [r[1] for r in rows], cutoff,
                          taken, feed_only=same_day_only)
    except ValueError:
        # too many rows to look through: dropped unpaired, as remembered
        log.warning("reconnect: account %s holds too much history to pair "
                    "%s dropped rows with", account_id, len(rows))
        return {}
    claims, _settles = _seam_decisions(
        m, [], rows, cutoff,
        in_key=lambda i: (_day(txns[i]), _f(txns[i], "id") or "",
                          _f(txns[i], "name") or "", i),
        pending=lambda i: bool(_f(txns[i], "pending")),
        same_day_only=same_day_only)
    return claims


def carry_named(conn, ids) -> set[str]:
    """Give each restored row the id the bank is now naming it by, where the
    guard ledger knows the row. Returns the ids moved.

    The guard drops a charge the restore already holds and keeps, in its
    ledger, which row that was. The bank goes on speaking of the charge by
    its own id, for years after the guard has closed: a correction, a
    withdrawal, the posted charge of a hold. Moved onto the row at that
    moment, the id makes all of them land as they do on any other row, with
    everything a person said about it still in place. Not moved before then,
    because most ids are never named again and each move rewrites the row."""
    ids = sorted({i for i in ids if i})
    if not ids:
        return set()
    known = conn.execute(
        """SELECT DISTINCT ON (g.key) a.account_id, g.key AS new_id,
                  g.value AS kept,
                  NOT COALESCE(a.guard_ledger ? 'paired', FALSE) AS unsure
             FROM account_adoptions a
            CROSS JOIN LATERAL jsonb_each_text(
                CASE WHEN jsonb_typeof(a.guard_ledger->'absorbed') = 'object'
                     THEN a.guard_ledger->'absorbed'
                     ELSE '{}'::jsonb END) AS g
            WHERE g.key = ANY(%s) AND g.value <> g.key
            ORDER BY g.key, a.adopted_at DESC""", (ids,)).fetchall()
    if not known:
        return set()
    from .base import carry_txn_mentions, is_file_import_id
    try:
        with conn.transaction():
            done = rewrite_txn_ids(
                conn, [(k["kept"], k["new_id"]) for k in known])
            moved = [k for k, ok in zip(known, done) if ok]
            carry_txn_mentions(
                conn, [(k["kept"], k["new_id"]) for k in moved])
            for aid in {k["account_id"] for k in moved if k["unsure"]}:
                _note_guessed(conn, aid, [
                    k["new_id"] for k in moved
                    if k["unsure"] and k["account_id"] == aid])
            for k in moved:
                if is_file_import_id(k["kept"]):
                    # the feed speaks through this row from now on
                    _note_file_rows_relied_on(conn, k["account_id"], [],
                                              [k["new_id"]])
    except psycopg.Error:
        # the word is then not applied, and told: never a second copy
        log.warning("reconnect: could not carry %s id(s) the bank named",
                    len(known), exc_info=True)
        return set()
    return {k["new_id"] for k in moved}


def _held(conn, ids: list) -> set[str]:
    return {r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE id = ANY(%s)", (ids,)).fetchall()}


def correct_copies(conn, account_id: str, txns: list) -> tuple[list, int]:
    """Ready the `modified` rows that restate a charge the reconnect guard
    dropped as a copy, so each lands on the restored row that stands for it.
    Returns (rows to store, how many could be given no row and are left
    out).

    The bank goes on restating those charges by the new link's id for years
    after the guard has closed, and the upsert, which has never seen the id,
    would insert each one as a second copy. So this has no closing time: it
    holds on every account that was ever adopted.

    A `modified` names a charge this link has delivered before; an id the
    ledger does not hold is therefore one that was dropped on arrival, and
    on this account the guard is what dropped it: its ledger names the id,
    or the date is inside the span it dropped by date (up to the cutoff, and
    no further below the oldest restored row than the matcher reaches, since
    anything older was kept). A charge that posts late is new to the link,
    so it comes as `added`, which this never looks at, whatever its date.

    The row is the one the guard remembered (`carry_named`). For an id it
    has none for, as most have on an account reconnected before it kept
    every pair, a row is taken only where it can be no other
    (`_only_candidates`). What still has no row is left out, since a stale
    detail is better than the charge twice or another charge restated, and
    remembered for the household (`lost_changes`)."""
    from .dedup import WINDOW_DAYS
    ids = [t.id for t in txns if t.id]
    if not ids:
        return txns, 0
    adoptions = conn.execute(
        """SELECT account_id, adopted_at, cutoff_date, history_from,
                  guard_ledger
             FROM account_adoptions WHERE account_id = %s
            ORDER BY adopted_at DESC""", (account_id,)).fetchall()
    if not adoptions:
        return txns, 0
    held = _held(conn, ids)
    if len(held) < len(set(ids)):
        held |= carry_named(conn, set(ids) - held)
    pairs: dict = {}
    unmatched: set = set()
    for a in adoptions:
        ledger = a["guard_ledger"] or {}
        pairs.update(ledger.get("absorbed") or {})
        unmatched |= set(ledger.get("unmatched") or {})
    reach = dt.timedelta(days=WINDOW_DAYS)

    def in_the_dropped_span(t) -> bool:
        return t.date is not None and any(
            a["cutoff_date"] is not None and t.date <= a["cutoff_date"]
            and (a["history_from"] is None
                 or t.date >= a["history_from"] - reach)
            for a in adoptions)

    homeless = [t for t in txns if t.id and t.id not in held
                and t.id not in pairs
                and (t.id in unmatched or in_the_dropped_span(t))]
    if homeless:
        late = _only_candidates(conn, account_id, homeless,
                                set(pairs.values()))
        if late:
            _remember(conn, adoptions[0], late, {})
            moved = carry_named(conn, late)
            _note_guessed(conn, account_id, moved)
            held |= moved
        homeless = [t for t in homeless if t.id not in held]
    # a pair whose row is gone since (purged, merged away) has nothing left
    # to correct: not stored, and nothing to tell
    gone = {t.id for t in txns if t.id not in held and t.id in pairs}
    out = gone | {t.id for t in homeless}
    if homeless:
        _note_lost(conn, account_id, [t.id for t in homeless])
    return [t for t in txns if not t.id or t.id not in out], len(out)


def _only_candidates(conn, account_id: str, txns: list,
                     taken: set) -> dict:
    """{incoming id: restored row}, for the rows that can be one charge
    here and no other: the same amount on the same day under a name they
    share, with no second row of that day the name could mean, whatever it
    cost, and no second incoming row that fits the same one.

    Stricter than the guard's own match, which had the whole backfill to
    decide over. Here one row stands alone, already restated: its amount or
    its day may be the very thing that changed, and what it matches then is
    another purchase at the same shop."""
    from .dedup import _distinct_names, _tokens
    days = sorted({t.date for t in txns if t.date is not None})
    by_day: dict = {}
    for r in conn.execute(
            """SELECT id, date, amount, name, merchant_name
                 FROM transactions t
                WHERE account_id = %s AND removed = 0 AND date = ANY(%s)
                  AND amount IS NOT NULL AND NOT (id = ANY(%s))
                  AND NOT """ + _NEW_LINKS_ROW,
            (account_id, days, list(taken))).fetchall():
        by_day.setdefault(r["date"], []).append(
            (r, _tokens(r["name"], r["merchant_name"])))
    out: dict = {}
    wanted: dict = {}
    for t in txns:
        if t.date is None or t.amount is None:
            continue
        toks = _tokens(t.name, t.merchant_name)
        near = [(r, c) for r, c in by_day.get(t.date, ())
                if not _distinct_names(toks, c)]
        for r, _c in near:
            wanted[r["id"]] = wanted.get(r["id"], 0) + 1
        if (len(near) == 1 and toks & near[0][1]
                and round(float(near[0][0]["amount"]) * 100)
                == round(float(t.amount) * 100)):
            out[t.id] = near[0][0]["id"]
    return {i: kept for i, kept in out.items() if wanted[kept] == 1}


def _note_guessed(conn, account_id: str, ids) -> None:
    """Remember that these ids were given their rows by a guess."""
    from psycopg.types.json import Jsonb
    if ids:
        conn.execute(
            """UPDATE account_adoptions a SET guard_ledger =
                   COALESCE(a.guard_ledger, '{}'::jsonb)
                   || jsonb_build_object('guessed', COALESCE(
                          a.guard_ledger->'guessed', '{}'::jsonb) || %s)
                WHERE a.account_id = %s AND a.adopted_at = (
                      SELECT max(b.adopted_at) FROM account_adoptions b
                       WHERE b.account_id = a.account_id)""",
            (Jsonb({i: True for i in ids}), account_id))


def _ledger_ids(conn, key: str, ids: list) -> dict[str, str]:
    """{id: account} for those of `ids` a guard ledger lists under `key`."""
    return {r["id"]: r["account_id"] for r in conn.execute(
        """SELECT DISTINCT u.id, a.account_id FROM account_adoptions a
            CROSS JOIN LATERAL jsonb_object_keys(
                CASE WHEN jsonb_typeof(a.guard_ledger->%s) = 'object'
                     THEN a.guard_ledger->%s ELSE '{}'::jsonb END) AS u(id)
            WHERE u.id = ANY(%s)""", (key, key, ids)).fetchall()}


def withdraw_copies(conn, item_id: str, removed: dict, *, posted=(),
                    arriving=()) -> set[str]:
    """Ready the ids the bank takes back (`removed`: id -> the account it
    names, or None) or posts the hold of (`posted`), before they are
    applied. Returns the ids that must NOT be taken off the ledger.

    Each restored row that stands for one takes its id (`carry_named`). Told
    to the household instead (`lost_changes`):

      * an id the guard dropped without a row;
      * on an account reconnected before the guard kept every pair, an id
        nothing here knows, `arriving` rows aside;
      * an id whose row was only guessed: taking it off could delete
        another charge. One extra row is told and can be removed by hand; a
        missing one is never noticed."""
    ids = [i for i in {*removed, *posted} if i]
    if not ids:
        return set()
    carry_named(conn, ids)
    gone = [i for i in removed if i and i not in set(posted)]
    if not gone:
        return set()
    lost: dict = {}
    held = _held(conn, gone)
    known = _ledger_ids(conn, "absorbed", gone)
    missing = [i for i in gone if i not in held and i not in set(arriving)
               and i not in known]
    if missing:
        lost.update(_ledger_ids(conn, "unmatched", missing))
        # accounts of this connection whose guard kept too little to say
        silent = [r["account_id"] for r in conn.execute(
            """SELECT DISTINCT a.account_id FROM account_adoptions a
                 JOIN accounts c ON c.id = a.account_id
                WHERE c.item_id = %s AND a.cutoff_date IS NOT NULL
                  AND NOT COALESCE(a.guard_ledger ? 'paired', FALSE)
                ORDER BY 1""", (item_id,)).fetchall()]
        for i in missing:
            if i not in lost and silent and (removed[i] or silent[0]) \
                    in silent:
                lost[i] = removed[i] or silent[0]
    spared = set(_ledger_ids(conn, "guessed", list(held)))
    if spared:
        lost.update({r["id"]: r["account_id"] for r in conn.execute(
            "SELECT id, account_id FROM transactions WHERE id = ANY(%s)",
            (list(spared),)).fetchall()})
    for aid in set(lost.values()):
        _note_lost(conn, aid, [i for i, a in lost.items() if a == aid])
    return spared


# How long the household is told that a change its bank made landed on
# nothing here.
LOST_DAYS = 30


def _note_lost(conn, account_id: str, ids: list) -> None:
    """Remember, by id, changes that landed on no charge here, each from the
    day it first came: a bank that says it again on every sync is not told
    about again."""
    from psycopg.types.json import Jsonb
    log.warning("reconnect: account %s, %d change(s) to charges no restored "
                "row could be paired with: %s", account_id, len(ids),
                ", ".join(sorted(ids)[:10]))
    conn.execute(
        """UPDATE account_adoptions a SET guard_ledger =
               COALESCE(a.guard_ledger, '{}'::jsonb) || jsonb_build_object(
                   'lost', %s::jsonb || COALESCE(a.guard_ledger->'lost',
                                                 '{}'::jsonb))
            WHERE a.account_id = %s AND a.adopted_at = (
                  SELECT max(b.adopted_at) FROM account_adoptions b
                   WHERE b.account_id = a.account_id)""",
        (Jsonb({i: str(dt.date.today()) for i in ids}), account_id))


def lost_changes(conn) -> dict[str, int]:
    """{connection: changes its bank made that landed on no charge here,
    each counted for LOST_DAYS}."""
    return {r["item_id"]: r["n"] for r in conn.execute(
        """SELECT c.item_id, count(DISTINCT e.key)::int AS n
             FROM account_adoptions a
             JOIN accounts c ON c.id = a.account_id
            CROSS JOIN LATERAL jsonb_each_text(
                CASE WHEN jsonb_typeof(a.guard_ledger->'lost') = 'object'
                     THEN a.guard_ledger->'lost' ELSE '{}'::jsonb END) AS e
            WHERE e.value >= %s
            GROUP BY c.item_id""",
        (str(dt.date.today() - dt.timedelta(days=LOST_DAYS)),)).fetchall()}


def _seam_matcher(conn, account_id: str, dates: list, cutoff: dt.date,
                  spoken_for: set, *, feed_only: bool = False):
    """The seam's duplicate matcher, with each candidate knowing its row.

    The file importers' `Deduper` holds no ids, only (cents, date) cells of
    name tokens; the guard needs the id of the row each claim used up, to
    remember it for the next page. So the pool is fetched here, once, in
    the shape the Deduper matches on plus the id, and the rows an earlier
    page already accounted for start used.

    max_date=cutoff: the matcher exists to recognize re-deliveries of what
    the RESTORE holds, and every restored row is dated at or before the
    cutoff by construction. Rows this same backfill inserted moments ago
    are left out whatever their date (`_NEW_LINKS_ROW`): as candidates, an
    earlier page's genuine charge could absorb a later page's distinct
    same-amount charge as a "duplicate" — a silent drop inside the sync's
    own stream. The bound is past the file-importer default
    because the seam of a busy account holds thousands of rows, while that
    default exists to stop a hand-picked CSV scanning a decade.

    `feed_only` leaves out the rows a file brought: what the bank withdraws
    is its own record of a charge, and says nothing of a statement's."""
    from .base import is_file_import_id
    from .dedup import Deduper, _tokens
    limit = 50_000
    m = Deduper(conn, account_id, "", [], max_candidates=limit)
    if not dates:
        return m
    rows = conn.execute(
        """SELECT id, date, amount, name, merchant_name FROM transactions t
            WHERE removed = 0 AND account_id = %s AND amount IS NOT NULL
              AND date <= %s AND date = ANY(%s)
              AND NOT """ + _NEW_LINKS_ROW + """
            LIMIT %s""",
        (account_id, cutoff, _within_reach(dates), limit + 1)).fetchall()
    if len(rows) > limit:
        raise ValueError("too much existing history in the adoption seam "
                         "to check for duplicates")
    for r in rows:
        m._by_cell.setdefault(
            (round(float(r["amount"]) * 100), r["date"]), []).append({
                "id": r["id"], "used": (r["id"] in spoken_for
                         or feed_only and is_file_import_id(r["id"])),
                "tokens": _tokens(r["name"], r["merchant_name"])})
    return m


def _seam_decisions(m, holds: list[dict], rows: list, cutoff: dt.date, *,
                    in_key, pending,
                    same_day_only: bool = False) -> tuple[dict, dict]:
    """({row: restored id it duplicates}, {row: hold id it settles}) for
    one page's overlap rows, decided for the page as a whole.

    `rows` are (handle, date, amount, tokens, ...) and `m` the seam pool
    (`_seam_matcher`). The rule per row is the importers' (`dedup.
    Deduper.claim`): a restored row of the same amount on the same day
    whose name shares a token (the very same name first), else one whose name merely does not
    contradict, else the nearest within WINDOW_DAYS sharing a token. What
    this adds is that the rule is applied to every row at once through
    `pairing.pair`, in three tiers:

      1. every same-day pair, before anything else — so a charge made the
         morning after the backup can never take the cutoff day's restored
         row from that row's own re-delivery, and a daily same-price run
         pairs day for day;
      2. what is left may be the posted charge of a hold the merge retired
         (the same amount, dated on or after the hold within the reach,
         sharing a name token), nearest first. The same bank's feed dates
         a posted charge the same day whichever link delivers it, so a row
         with a same-day restored twin is that twin's re-delivery and
         never reaches this tier;
      3. what is still left may be a restored row a few days off, nearest
         first. Never for a PENDING row dated after the cutoff: a hold the
         backup could not have held is a purchase made since, not a
         re-delivery, and claiming it would also hand the restored row the
         hold's id, which the hold's removal then deletes.

    `same_day_only` stops after the first tier.

    Ties go by the rows' own date and id, so the order the page arrived in
    never changes the answer."""
    from .dedup import SCAN_CEILING, WINDOW_DAYS, _distinct_names
    from .pairing import pair
    claims: dict = {}
    settles: dict = {}
    if not rows:
        return claims, settles
    cells = m._by_cell if m is not None else {}
    by_id: dict[str, tuple] = {}
    for (_cents, day), cs in cells.items():
        for c in cs:
            if c.get("id"):
                by_id[c["id"]] = (day, c)

    def cand_key(cid):
        return (by_id[cid][0], cid)

    # each cell's free rows in their fixed order, put in it once: nothing
    # is marked used before the page is decided
    ordered: dict[tuple, list[dict]] = {}

    def free(cell):
        if cell not in ordered:
            ordered[cell] = sorted(
                (c for c in cells.get(cell, ())
                 if not c["used"] and c.get("id")), key=lambda c: c["id"])
        return ordered[cell]

    def nearby(d, cents, deltas):
        # each row looks at no more than the importers' scan ceiling, in a
        # fixed order, so a pathological cell bounds the work the same way
        # whatever else the page holds
        seen = 0
        for delta in deltas:
            days = ((d,) if delta == 0
                    else (d - dt.timedelta(days=delta),
                          d + dt.timedelta(days=delta)))
            for day in days:
                for c in free((cents, day)):
                    seen += 1
                    if seen > SCAN_CEILING:
                        return
                    yield delta, c

    def keyed(r):
        return round(r[2] * 100)

    edges = []
    for r in rows:
        h, d, _amt, toks = r[0], r[1], r[2], r[3]
        for _delta, c in nearby(d, keyed(r), (0,)):
            if toks & c["tokens"]:
                edges.append((h, c["id"], 0, (0, toks != c["tokens"])))
            elif not _distinct_names(toks, c["tokens"]):
                edges.append((h, c["id"], 0, (1, True)))
    claims.update(pair(edges, in_key=in_key, cand_key=cand_key))
    taken = set(claims.values())

    rest = [r for r in rows if r[0] not in claims]
    if holds and rest:
        hold_by_id = {h["id"]: h for h in holds}
        edges = []
        for r in rest:
            h, d, toks = r[0], r[1], r[3]
            for hd in holds:
                lag = (d - hd["date"]).days
                if (not hd["used"] and hd["cents"] == keyed(r)
                        and 0 <= lag <= WINDOW_DAYS
                        and toks & hd["tokens"]):
                    edges.append((h, hd["id"], lag, ()))
        settles.update(pair(
            edges, in_key=in_key,
            cand_key=lambda hid: (hold_by_id[hid]["date"], hid)))
        for hid in settles.values():
            hold_by_id[hid]["used"] = True
        rest = [r for r in rest if r[0] not in settles]

    edges = []
    for r in () if same_day_only else rest:
        h, d, toks = r[0], r[1], r[3]
        if d > cutoff and pending(h):
            continue
        for delta, c in nearby(d, keyed(r), range(WINDOW_DAYS + 1)):
            if delta and c["id"] not in taken and toks & c["tokens"]:
                edges.append((h, c["id"], delta, (toks != c["tokens"],)))
    claims.update(pair(edges, in_key=in_key, cand_key=cand_key))
    for cid in claims.values():
        by_id[cid][1]["used"] = True
    return claims, settles


def _remember(conn, adopt: dict, absorbed: dict, settled: dict,
              unmatched: list | tuple = ()) -> None:
    """Add what this page accounted for to the adoption's guard ledger.
    Merged in SQL rather than written back whole, so the ledger a
    concurrent page wrote is extended, not overwritten."""
    from psycopg.types.json import Jsonb
    conn.execute(
        """UPDATE account_adoptions SET guard_ledger =
               COALESCE(guard_ledger, '{}'::jsonb)
               || jsonb_build_object(
                   'absorbed', COALESCE(guard_ledger->'absorbed', '{}')
                               || %s::jsonb,
                   'settled', COALESCE(guard_ledger->'settled', '{}')
                              || %s::jsonb,
                   'unmatched', COALESCE(guard_ledger->'unmatched', '{}')
                                || %s::jsonb)
            WHERE account_id = %s AND adopted_at = %s""",
        (Jsonb({k: v for k, v in absorbed.items() if v}), Jsonb(settled),
         Jsonb({i: True for i in unmatched}), adopt["account_id"], adopt["adopted_at"]))


def _awaiting_settlement(conn, account_id: str, hold_ids: list,
                         dates: list) -> list[dict]:
    """The holds a merge retired whose posted charge has not arrived yet,
    within reach of this page (see the guard ledger)."""
    from .dedup import WINDOW_DAYS, _tokens
    rows = conn.execute(
        """SELECT id, date, amount, name, merchant_name FROM transactions
            WHERE id = ANY(%s) AND account_id = %s AND removed = 1
              AND amount IS NOT NULL
              AND date BETWEEN %s::date - %s::int AND %s::date""",
        (list(hold_ids), account_id, min(dates), WINDOW_DAYS,
         max(dates))).fetchall()
    return [{"id": r["id"], "date": r["date"],
             "cents": round(float(r["amount"]) * 100), "used": False,
             "tokens": _tokens(r["name"], r["merchant_name"])} for r in rows]


def _note_file_rows_relied_on(conn, account_id: str,
                              dropped: list[tuple[dt.date, float]],
                              renamed: list[str]) -> None:
    """Note, on the file-import rows of this account, that the feed now
    relies on them (base.STOOD_IN_KEY) — the same note the import-overlap
    guard leaves. The adoption guard dropped these incoming rows as already
    held, and the feed's cursor moves past them; when what held them is an
    imported row, undoing that import must keep it, or the charge is in
    neither copy. Which held row absorbed a date-dropped row is not known,
    so every live file row on the account with the same amount within the
    matching window is noted: keeping a row too many on an undo is
    recoverable, losing the only copy is not. A file row that a carried id
    landed on is noted by that id."""
    from .base import (FILE_IMPORT_ID_PREFIXES, _feed_sources,
                       mark_stood_in)
    from .dedup import WINDOW_DAYS
    from ..engine.compat import MAX_AMOUNT
    dropped = [(d, a) for d, a in dropped
               if math.isfinite(a) and abs(a) <= MAX_AMOUNT]
    if not dropped and not renamed:
        return
    ids = set(renamed)
    if dropped:
        ids |= {r["id"] for r in conn.execute(
            """SELECT DISTINCT t.id FROM transactions t
                 JOIN unnest(%s::date[], %s::bigint[]) AS c(d, cents)
                   ON round(t.amount * 100) = c.cents
                  AND t.date BETWEEN c.d - %s::int AND c.d + %s::int
                WHERE t.account_id = %s AND t.removed = 0
                  AND t.id LIKE ANY(%s)""",
            ([d for d, _ in dropped], [round(a * 100) for _, a in dropped],
             WINDOW_DAYS, WINDOW_DAYS, account_id,
             [p + "%" for p in FILE_IMPORT_ID_PREFIXES])).fetchall()}
    if not ids:
        return
    source = _feed_sources(conn, {account_id}).get(account_id, "feed")
    mark_stood_in(conn, {i: [account_id] for i in ids}, source)


def mark_reconciled(conn, item_id: str) -> int:
    """End the one-shot guard for every account this item adopted.

    Called once the first sync for the item has landed. Leaving it on
    would start discarding Plaid's later corrections to old rows, which is
    the same silent data loss this exists to prevent, pointed the other
    way.
    """
    cur = conn.execute(
        "UPDATE account_adoptions SET reconciled_at = now() "
        "WHERE item_id = %s AND reconciled_at IS NULL", (item_id,))
    return cur.rowcount


def mark_reconciled_if_settled(conn, item_id: str, *,
                               min_age_hours: int = 48) -> int:
    """Close the guard early once the seam has demonstrably settled.

    Called from a successful sync whose backfill is complete and whose
    seam matcher claimed nothing. The age floor must COVER the re-delivery
    window it protects against: the aggregator keeps re-delivering for a
    day or two after HISTORICAL_UPDATE_COMPLETE, which is exactly the
    window the guard exists for — hence 48h, not 24. Without it every
    adoption would run the duplicate matcher against live data for the
    full 14-day clock."""
    cur = conn.execute(
        "UPDATE account_adoptions SET reconciled_at = now() "
        "WHERE item_id = %s AND reconciled_at IS NULL "
        "AND adopted_at < now() - make_interval(hours => %s)",
        (item_id, min_age_hours))
    if cur.rowcount:
        log.info("reconnect: guard closed on settled seam for item %s "
                 "(%d adoption(s))", item_id, cur.rowcount)
    return cur.rowcount


def retire_replaced_shells(conn, *, live_item_id: str,
                           incoming: list[dict]) -> int:
    """Archive the tokenless connections THIS link actually replaced.

    Adoption retires the shell it took accounts FROM, which covers the
    ordinary case. It does not cover a shell that was left behind for some
    other reason — no account matched, the link returned a different set,
    an older adoption. Those sit in the app saying
    "sync failing" on credentials that are gone, and hold a slot against
    the institution cap while they do it.

    A shell counts as replaced only when the new link SERVES everything it
    still holds: every account left on it comes back in the incoming list
    under the same mask and type (a shell with nothing left qualifies
    trivially — there is no account it could still be the home of). The
    weaker rule of "any tokenless item at this institution, once any live
    one exists" archives the wrong connection for a household with two
    logins at one bank: reconnecting the first would retire the second,
    whose accounts the new link never returned, hiding the very prompt
    telling them to re-link it. An account the new link does not return is
    a connection genuinely waiting for its own re-link.

    Institution is matched on institution_id rather than name: a restore
    carries whatever the bank was called when it was linked, and Plaid may
    return something else now ('Acme' / 'Acme Bank'), which is exactly how
    a shell survives a name-based sweep.
    """
    live = conn.execute(
        "SELECT institution_id, COALESCE(access_token, '') AS token "
        "FROM items WHERE id = %s", (live_item_id,)).fetchone()
    if not live or not live["institution_id"] or not live["token"]:
        return 0                    # nothing live here replaced anything
    # An account with no mask has no identity to match on, so it can never
    # be shown to be served — the shell holding it is left alone.
    served = {((a.get("mask") or "").strip(),
               (a.get("type") or "").strip().lower())
              for a in incoming if (a.get("mask") or "").strip()}
    shells = conn.execute(
        """SELECT id FROM items
            WHERE aggregator = 'plaid'
              AND COALESCE(access_token, '') = ''
              AND COALESCE(status, '') != 'archived'
              AND institution_id = %s
              AND id <> %s""",
        (live["institution_id"], live_item_id)).fetchall()
    n = 0
    for shell in shells:
        # compared by the bank's type: a hand-set type never comes back
        # from the feed. A held account whose bank type is unknown is never
        # shown to be served, so its shell stays — the safe way to be wrong.
        left = conn.execute(
            "SELECT mask, type, type_user_set, raw->>'type' AS feed_type "
            "FROM accounts "
            "WHERE item_id = %s AND user_removed_at IS NULL",
            (shell["id"],)).fetchall()
        if any(feed_identity(dict(r))[0] is None
               or feed_identity(dict(r))[::-1] not in served
               for r in left):
            continue                # a separate login, still waiting
        conn.execute(
            """UPDATE items SET status = 'archived',
                   archived_reason = 'reconnected — a new link now serves '
                                     'this institution',
                   archived_at = now()
               WHERE id = %s""", (shell["id"],))
        n += 1
        log.info("reconnect: retired replaced shell %s", shell["id"])
    return n


def list_adoptions(conn, item_id: str | None = None) -> list[dict]:
    sql = ("SELECT account_id, old_account_id, item_id, cutoff_date, "
           "adopted_at, reconciled_at FROM account_adoptions")
    args: tuple = ()
    if item_id:
        sql += " WHERE item_id = %s"
        args = (item_id,)
    return [dict(r) for r in
            conn.execute(sql + " ORDER BY adopted_at DESC", args).fetchall()]


# ---------------------------------------------------------------------------
# The other order: link first, restore second.
#
# Everything above runs on the LINK side and is triggered by an incoming
# account the household does not hold yet. When the bank was linked before
# the archive was restored, the live account already exists, so the link
# side has nothing to adopt ("already ours") and the restore then brings
# the same real account back under its old Plaid id beside it. Plaid ids are
# scoped to the Item, so nothing collides, and nothing else ever compares
# the two: the guard only filters FUTURE pages, the twin sweep is an
# operator tool, and retiring the shell only archives it — an archived
# connection's rows still count in every aggregate. So the restore
# reconciles from its own side, once its rows have landed.
# ---------------------------------------------------------------------------

# Bound on the rows compared when two lineages of one account are settled
# inside a restore; past it the account is left unmerged and the person is
# told, rather than settling it on a partial read.
_MERGE_MAX_ROWS = 200_000
# the most candidate pairs one merge weighs (identical rows on one day each
# offer every one of their twins)
_MERGE_MAX_EDGES = 500_000


def _same_bank_sql(alias_live: str, alias_rest: str) -> str:
    # institution_id when both carry one; the name only for an item old
    # enough to have none recorded — the same rule `_candidates` uses
    return (f"(CASE WHEN {alias_live}.institution_id IS NOT NULL"
            f"       AND {alias_rest}.institution_id IS NOT NULL"
            f"  THEN {alias_live}.institution_id = {alias_rest}.institution_id"
            f"  ELSE lower({alias_live}.institution_name)"
            f"       = lower({alias_rest}.institution_name) END)")


def _restored_twins(conn, restored_ids) -> tuple[list[tuple[dict, dict]],
                                                 list[dict]]:
    """Pair each restored Plaid account with the live account it duplicates.

    Returns (pairs, ambiguous). A pair is (restored, live) where the live
    account is the ONLY live one at that bank with the restored account's
    mask and type, and the restored account is the only one this restore
    brought back with that mask and type at that bank — the uniqueness
    `adopt_accounts` demands, asked from both ends, because welding a
    chequing history onto a savings feed is worse than an extra account.
    `ambiguous` lists the restored accounts that have a possible twin here
    but no unique one; they are left as they are and named to the person.

    A restored account the bank reports with no mask is never paired: with
    nothing to prove identity, two same-type accounts at one bank are as
    likely two real accounts as one account held twice. It is named as
    ambiguous whenever a live account of its type at that bank could be its
    twin (one with no mask either, or the only one of that type), so the
    copy the live link may now duplicate is never left unmentioned.
    """
    if not restored_ids:
        return [], []
    restored = [dict(r) for r in conn.execute(
        """SELECT a.id, a.name, a.mask, a.type, a.item_id,
                   a.type_user_set, a.raw->>'type' AS feed_type,
                   i.institution_id, i.institution_name
              FROM accounts a JOIN items i ON i.id = a.item_id
             WHERE a.id = ANY(%s)
               AND i.aggregator = 'plaid'
               AND COALESCE(i.access_token, '') = ''
               AND COALESCE(i.status, '') = 'restored'
               AND a.user_removed_at IS NULL""",
        (list(restored_ids),)).fetchall()]
    # Both sides are compared by the BANK's type (`feed_identity`): a type
    # the person set by hand on either copy is theirs, so the stored column
    # would never match the twin the feed still names the bank's way, and
    # the history would sit twice without even being reported. A side
    # whose bank type is unknown cannot be told apart from any type, so it
    # is never paired on — only named as a possible twin.
    for r in restored:
        r["_typ"], r["mask"] = feed_identity(r)
    unmasked = [r for r in restored if not r["mask"]]
    restored = [r for r in restored if r["mask"]]

    def could_be(typ, other) -> bool:
        return typ is None or other is None or typ == other

    pairs, ambiguous = [], []
    for r in unmasked:
        live = [dict(lv) for lv in conn.execute(
            f"""SELECT a.mask, a.type, a.type_user_set,
                       a.raw->>'type' AS feed_type
                  FROM accounts a JOIN items i ON i.id = a.item_id
                  JOIN items ri ON ri.id = %s
                 WHERE i.aggregator = 'plaid'
                   AND COALESCE(i.access_token, '') <> ''
                   AND COALESCE(i.status, '') NOT IN ('archived', 'restored')
                   AND {_same_bank_sql('i', 'ri')}
                   AND a.user_removed_at IS NULL""",
            (r["item_id"],)).fetchall()]
        live = [feed_identity(lv) for lv in live]
        live = [(t, m) for t, m in live if could_be(r["_typ"], t)]
        if len(live) == 1 or any(not m for _t, m in live):
            ambiguous.append(r)
    for r in restored:
        live = [dict(lv) for lv in conn.execute(
            f"""SELECT a.id, a.item_id, i.tx_update_status,
                       a.type, a.type_user_set, a.raw->>'type' AS feed_type
                  FROM accounts a JOIN items i ON i.id = a.item_id
                  JOIN items ri ON ri.id = %s
                 WHERE i.aggregator = 'plaid'
                   AND COALESCE(i.access_token, '') <> ''
                   AND COALESCE(i.status, '') NOT IN ('archived', 'restored')
                   AND {_same_bank_sql('i', 'ri')}
                   AND btrim(a.mask) = %s
                   AND a.user_removed_at IS NULL""",
            (r["item_id"], r["mask"])).fetchall()]
        live = [lv for lv in live
                if could_be(r["_typ"], feed_identity(lv)[0])]
        if not live:
            continue                  # nothing here it could duplicate
        siblings = [s for s in restored
                    if s["mask"] == r["mask"]
                    and could_be(s["_typ"], r["_typ"])
                    and ((s["institution_id"] or None,
                          (s["institution_name"] or "").lower())
                         == (r["institution_id"] or None,
                             (r["institution_name"] or "").lower()))]
        if (r["_typ"] is None or len(live) != 1 or len(siblings) != 1
                or feed_identity(live[0])[0] is None):
            ambiguous.append(r)
            continue
        lv = live[0]
        pairs.append((r, {"id": lv["id"], "item_id": lv["item_id"],
                          "tx_update_status": lv["tx_update_status"]}))
    # one live account never absorbs two restored ones
    seen: dict[str, int] = {}
    for _, lv in pairs:
        seen[lv["id"]] = seen.get(lv["id"], 0) + 1
    ambiguous += [r for r, lv in pairs if seen[lv["id"]] > 1]
    pairs = [(r, lv) for r, lv in pairs if seen[lv["id"]] == 1]
    return pairs, ambiguous


def _pair_overlap(conn, restored_id: str, live_id: str) -> list[tuple[str, str]] | None:
    """(restored row, live row) pairs that are one charge held twice.

    One-to-one ACROSS the two lineages, never within one: two same-price
    coffees on one day are two restored rows and two live rows, and pair
    off as two twins — whereas the operator twin sweep, which looks at one
    account's rows without knowing where each came from, would read them
    as one charge held twice. The match itself is the importers' rule
    (same amount within WINDOW_DAYS with a shared name token, or the same
    day with names that do not contradict), so a raw bank descriptor finds
    Plaid's cleaned name for the same charge — but every same-day pair is
    made before any off-day one, and a restored row dated outside the live
    lineage's days is only ever paired on its own day.

    Only the days both lineages cover are compared. None when the overlap
    is past the bound."""
    from .dedup import WINDOW_DAYS, _distinct_names, _tokens
    span = conn.execute(
        "SELECT min(date) AS lo, max(date) AS hi FROM transactions"
        " WHERE account_id = %s AND removed = 0", (live_id,)).fetchone()
    rspan = conn.execute(
        "SELECT min(date) AS lo, max(date) AS hi FROM transactions"
        " WHERE account_id = %s AND removed = 0", (restored_id,)).fetchone()
    if not span["lo"] or not rspan["lo"]:
        return []
    lo = max(span["lo"], rspan["lo"]) - dt.timedelta(days=WINDOW_DAYS)
    hi = min(span["hi"], rspan["hi"]) + dt.timedelta(days=WINDOW_DAYS)
    if lo > hi:
        return []

    def rows(aid):
        return conn.execute(
            """SELECT id, date, amount, name, merchant_name, pending
                 FROM transactions
                WHERE account_id = %s AND removed = 0
                  AND amount IS NOT NULL
                  AND date BETWEEN %s AND %s
                ORDER BY date, id LIMIT %s""",
            (aid, lo, hi, _MERGE_MAX_ROWS + 1)).fetchall()
    live, mine = rows(live_id), rows(restored_id)
    if len(live) > _MERGE_MAX_ROWS or len(mine) > _MERGE_MAX_ROWS:
        return None
    from .pairing import pair
    cells: dict[tuple[int, dt.date], list[dict]] = {}
    for r in live:
        cells.setdefault((round(float(r["amount"]) * 100), r["date"]),
                         []).append({"id": r["id"], "date": r["date"],
                                     "pending": bool(r["pending"]),
                                     "tokens": _tokens(r["name"],
                                                       r["merchant_name"])})
    mine = {r["id"]: (r, round(float(r["amount"]) * 100),
                      _tokens(r["name"], r["merchant_name"])) for r in mine}
    live_day = {r["id"]: r["date"] for r in live}
    # Every pair is chosen at once by `pairing.pair`, never row by row: the
    # same amount on the same day before anything off-day, so a recurring
    # charge held by both lineages (the same coffee every morning) pairs
    # day for day; a greedy nearest-day walk would let one morning's row
    # take the next morning's partner and shift the whole run by a day.
    #
    # Same-day: a shared name token first, then names that merely do not
    # contradict — and a posted live row before a pending one, whatever
    # the names: on the day the bank holds both a hold and the charge it
    # became, the restored copy is the posted charge, and paired with the
    # hold, everything a person put on it would follow the hold the bank
    # is about to remove.
    #
    # Off-day (the two feeds dated the charge differently): nearest day
    # first, on a shared name token, and only for a restored row inside
    # the days the live lineage covers — one dated before the link's first
    # row is history the link never held, and pairing it off-day would
    # retire a real charge.
    from .dedup import SCAN_CEILING
    # a pile of identical rows on one day bigger than the importers' scan
    # ceiling cannot be paired row for row without an edge list the size
    # of its square; it is refused before any edge is built (a slice would
    # leave the rows past it unpaired, and the merge would double them)
    if any(len(v) > SCAN_CEILING for v in cells.values()):
        return None
    edges = []
    for rid, (r, cents, toks) in mine.items():
        inside = span["lo"] <= r["date"] <= span["hi"]
        for delta in range(WINDOW_DAYS + 1 if inside else 1):
            days = ((r["date"],) if delta == 0
                    else (r["date"] - dt.timedelta(days=delta),
                          r["date"] + dt.timedelta(days=delta)))
            for d in days:
                for c in cells.get((cents, d), ()):
                    shared = bool(toks & c["tokens"])
                    if delta:
                        if shared:
                            edges.append((rid, c["id"], delta, (0, 0)))
                    elif shared or not _distinct_names(toks, c["tokens"]):
                        edges.append((rid, c["id"], 0,
                                      (int(c["pending"]), int(not shared))))
            if len(edges) > _MERGE_MAX_EDGES:
                # a pathological pile of identical rows: past the bound,
                # like an overlap too long to pair at all
                return None
    got = pair(edges, in_key=lambda rid: (mine[rid][0]["date"], rid),
               cand_key=lambda lid: (live_day[lid], lid))
    return sorted(got.items(), key=lambda p: (mine[p[0]][0]["date"], p[0]))


def _move_account_children(conn, old_id: str, new_id: str) -> None:
    """Point everything that names `old_id` at the existing `new_id`.

    The live account's own one-per-account state is the current truth:
    its liability record and its holdings come from the feed that is
    syncing now, so the restored snapshot of them is dropped wherever the
    live account already has its own, instead of colliding with it. A
    link-group membership the live account already has wins the same way.
    """
    for table in ("liabilities", "account_links", "holdings",
                  "crypto_holdings"):
        conn.execute(
            f"DELETE FROM {table} WHERE account_id = %s AND EXISTS"
            f" (SELECT 1 FROM {table} WHERE account_id = %s)",
            (old_id, new_id))
    # a source both accounts answer to (the same stored name, the same
    # card) is one row on the account that stays, not a duplicate key
    conn.execute(
        "DELETE FROM account_sources o WHERE o.account_id = %s AND EXISTS"
        " (SELECT 1 FROM account_sources n WHERE n.account_id = %s"
        "    AND n.door = o.door AND n.source_hmac = o.source_hmac)",
        (old_id, new_id))
    _fold_card_users(conn, old_id, new_id)
    for table, col in ACCOUNT_REFS:
        conn.execute(f"UPDATE {table} SET {col} = %s WHERE {col} = %s",
                     (new_id, old_id))
    _carry_forecast_nights(conn, old_id, new_id)
    _carry_loan_links(conn, old_id, new_id)
    from .base import carry_stood_in_accounts
    carry_stood_in_accounts(conn, old_id, new_id)


def _merge_one(conn, restored: dict, live: dict) -> dict | None:
    """Merge one restored account into the live account it duplicates —
    one transaction. None when either row is gone or the overlap is past
    the bound (nothing is changed then)."""
    from .base import FILE_IMPORT_ID_PREFIXES
    from .reanchor import hold_pairing_and_people_locks
    rid, lid = restored["id"], live["id"]
    with conn.transaction():
        # pairing lock, the people lock (the merge moves the account's
        # person and its rows' people), then the settings row, then
        # account rows: the order every writer of these uses (see
        # `_adopt_one`), taken up front — this runs in the restore job,
        # not on a request path
        hold_pairing_and_people_locks(conn)
        _settings_row_lock(conn, wait=True)
        held = conn.execute(
            "SELECT id, entity_id FROM accounts WHERE id = ANY(%s)"
            " ORDER BY id FOR UPDATE", ([rid, lid],)).fetchall()
        if len(held) != 2:
            return None
        booked = {r["id"]: r["entity_id"] for r in held}
        # the live lineage's first day, read before anything moves onto it:
        # every row dated earlier is one only the restore can have brought
        live_lo = conn.execute(
            "SELECT min(date) AS lo FROM transactions"
            " WHERE account_id = %s AND removed = 0", (lid,)).fetchone()["lo"]
        # The cutoff is the newest restored POSTED day: the restore's holds
        # are retired just below, and their settlements are told apart by
        # what is stamped on them, not by a date the backup happened to
        # hold a promise for.
        span = conn.execute(
            "SELECT max(date) FILTER (WHERE COALESCE(pending, 0) = 0) AS hi,"
            " min(date) AS lo_any,"
            " min(date) FILTER (WHERE NOT (id LIKE ANY(%s))) AS lo,"
            " max(date) FILTER (WHERE COALESCE(pending, 0) = 0"
            "                     AND NOT (id LIKE ANY(%s))) AS feed_to"
            " FROM transactions WHERE account_id = %s AND removed = 0",
            (*[[p + "%" for p in FILE_IMPORT_ID_PREFIXES]] * 2,
             rid)).fetchone()
        # A restored hold is a promise its own (gone) Item would have kept;
        # the live feed already carries the posted charge, or will.
        _clear_guard_marks(conn, rid)
        # Each is recorded as awaiting its settlement (on the adoption
        # below), so the backfill guard keeps that posted charge rather
        # than matching it against an earlier same-price charge the
        # restore holds.
        retired_holds = [r["id"] for r in conn.execute(
            "UPDATE transactions SET removed = 1"
            " WHERE account_id = %s AND pending = 1 AND removed = 0"
            " RETURNING id", (rid,)).fetchall()]
        pairs = _pair_overlap(conn, rid, lid)
        if pairs is None:
            raise _TooBig()
        # account-level answers a person gave on the old install, where the
        # fresh link has none of its own yet
        conn.execute(
            """UPDATE accounts l SET
                   display_name = COALESCE(l.display_name, r.display_name),
                   owner        = COALESCE(l.owner, r.owner),
                   entity_id    = COALESCE(l.entity_id, r.entity_id),
                   type    = CASE WHEN r.type_user_set AND NOT l.type_user_set
                                  THEN r.type ELSE l.type END,
                   subtype = CASE WHEN r.type_user_set AND NOT l.type_user_set
                                  THEN r.subtype ELSE l.subtype END,
                   type_user_set = l.type_user_set OR r.type_user_set,
                   -- the account's person and when it was answered move
                   -- as one pair, onto a live account never answered
                   default_member_id = CASE
                       WHEN l.default_member_id IS NULL
                        AND l.default_member_set_at IS NULL
                       THEN r.default_member_id ELSE l.default_member_id END,
                   default_member_set_at = CASE
                       WHEN l.default_member_id IS NULL
                        AND l.default_member_set_at IS NULL
                       THEN r.default_member_set_at
                       ELSE l.default_member_set_at END
              FROM accounts r WHERE l.id = %s AND r.id = %s""", (lid, rid))
        _move_account_children(conn, rid, lid)
        # The live row survives each pair: it wears the id the bank's later
        # `removed`/`modified` deltas will name. Everything a person put on
        # the restored copy — category and its kind, owner, notes, receipts,
        # splits, flags, pairings — goes across with the retirement.
        for old_txn, live_txn in pairs:
            _retire_twin_locked(conn, live_txn, old_txn)
        touched = _rewrite_account_id_in_config(conn, rid, lid)
        unpinned = False
        if booked[rid] and not booked[lid]:
            # it joined a business here, so it is no longer the household's
            # primary checking, as when a person assigns one
            # (entities.assign_account): the forecast ignores a pin on it
            # and both account editors refuse every later change to it
            from ..engine import budget
            with budget.config_txn(conn) as cfg:
                if (cfg.get("checking_account_id") == lid
                        and not cfg.get("combine_entities")):
                    cfg.pop("checking_account_id")
                    unpinned = True
        conn.execute("DELETE FROM accounts WHERE id = %s", (rid,))
        # The connection the account came on is archived in the same
        # transaction as the move: written afterwards, a job that died in
        # between left a 'restored' connection asking to be reconnected,
        # and no retry would archive it, because its account was gone.
        _retire_donors(conn, {restored["item_id"]})
        # The record of the old id is what a statement re-imported later
        # finds its file rows through. It arms the backfill guard only when
        # the live link is still replaying history: a finished backfill has
        # nothing left to filter. Read here, under the locks, so a sync that
        # finished the replay a moment ago is seen.
        status = conn.execute(
            "SELECT tx_update_status FROM items WHERE id = %s",
            (live["item_id"],)).fetchone()
        settled = bool(status) and (status["tx_update_status"]
                                    == "HISTORICAL_UPDATE_COMPLETE")
        history_from = span["lo"] or span["lo_any"]
        cutoff = span["hi"]
        if not settled and live_lo is not None and cutoff is not None:
            # The guard treats every row dated at or before the cutoff as
            # one the restore brought, and lets it absorb an incoming
            # charge. Here the live lineage already holds rows of its own —
            # pending ones included — so a cutoff at the newest restored day
            # would let a live coffee swallow a second, distinct one and a
            # live hold swallow its own settlement, which the bank then
            # retires: the charge would exist nowhere. The days both
            # lineages cover were already paired one to one above, so the
            # guard only has to cover what is older than the live lineage.
            cutoff = min(cutoff, live_lo - dt.timedelta(days=1))
            if history_from is not None and cutoff < history_from:
                # the restore holds nothing older than the live lineage:
                # nothing is left for the replay to duplicate
                settled = True
        conn.execute(
            """INSERT INTO account_adoptions
                   (account_id, old_account_id, item_id, cutoff_date,
                    history_from, live_from, guard_ledger, reconciled_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s, CASE WHEN %s THEN now() END)""",
            (lid, rid, live["item_id"], cutoff, history_from, live_lo,
             _new_ledger(retired_holds, span["feed_to"], span["hi"]),
             settled))
        from ..db import tenancy
        tenancy.set_entity_scope(conn)
    return {"account_id": lid, "old_account_id": rid,
            "item_id": restored["item_id"], "twins": len(pairs),
            "config": touched, "unpinned": unpinned}


class _TooBig(Exception):
    """The overlap is past the bound; the merge's transaction rolls back."""


def _label(r: dict) -> str:
    name = r.get('name') or 'an account'
    mask = (r.get('mask') or '').strip()
    # an account the bank reports with no mask is named by its name alone
    return f"{name} ••{mask}" if mask else name


def merge_restored_onto_live(conn, restored_ids) -> tuple[list[dict],
                                                          list[str]]:
    """After a restore: merge each restored Plaid account into the live
    account the household had already linked for it.

    Returns (merged, notes). Each merge is its own transaction, so one
    that fails leaves the others and the restore itself in place; the
    notes name every account that may now appear twice."""
    from ..engine import people as _people
    pairs, ambiguous = _restored_twins(conn, restored_ids)
    merged: list[dict] = []
    notes: list[str] = []
    # a merge folds two copies' card users into one, the earlier first
    # sighting kept: their letters can move, and the notes say on which card
    letters = _people.card_letters(conn) if pairs else {}
    left: list[dict] = list(ambiguous)
    for restored, live in pairs:
        try:
            rec = _merge_one(conn, restored, live)
        except _TooBig:
            rec = None
            log.warning("restore: %s holds too much history to merge onto "
                        "%s", restored["id"], live["id"])
        except Exception:                                # noqa: BLE001
            rec = None
            log.warning("restore: could not merge %s onto %s",
                        restored["id"], live["id"], exc_info=True)
        if rec is None:
            if conn.execute("SELECT 1 FROM accounts WHERE id = %s",
                            (restored["id"],)).fetchone():
                left.append(restored)
            continue
        merged.append(rec)
        log.info("restore: merged %s onto the linked %s (%s overlapping "
                 "rows held once)", rec["old_account_id"], rec["account_id"],
                 rec["twins"])
    if merged:
        notes.append(
            f"{len(merged)} restored account"
            f"{'s were' if len(merged) != 1 else ' was'} already linked "
            f"here and merged into the live connection, history and notes "
            f"included")
    if any(rec["unpinned"] for rec in merged):
        notes.append(
            "your primary checking account belongs to a business in the "
            "backup, so it is no longer pinned as primary checking. Check "
            "the Accounts page")
    if merged:
        notes.extend(_people.renumbered_notes(letters,
                                              _people.card_letters(conn)))
    if left:
        notes.append(
            "these restored accounts look like ones already linked here but "
            "could not be matched to exactly one, so they may now appear "
            "twice: " + ", ".join(_label(r) for r in left)
            + ". Check the Accounts page and link or remove the extra copy")
    return merged, notes
