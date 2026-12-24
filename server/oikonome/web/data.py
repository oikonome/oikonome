"""Management/data layer behind the web routes — thin wrappers over the same
engine modules the email uses; no duplicate business logic.

Covers the parts that are product features: transactions browse/search,
recategorize, reimbursements, account detail, config knobs. Single-machine
plumbing (systemd job triggers, watched file mtimes, a connection-source
table) is deliberately absent — hosted jobs go through arq, see jobs/.
"""

from __future__ import annotations

import dataclasses
import datetime as dt

from ..engine import budget, links, merchant_dedup, merchant_sql, reporting
from ..engine import categories as _cats
from ..engine.compat import PLAIN_NUMBER_RE_SQL, as_date

_ACCT_FULL = budget.ACCT_LABEL_SQL   # single definition, shared with _spend_rows

# The one shadow predicate (reporting._NOT_SHADOW, the same fragment books.py
# and selfemploy.py import) rather than a fifth hand-rolled copy: a real-world
# account reached through two aggregators is two account rows carrying one
# history, and a ledger that lists both shows every transaction twice and
# reports double the total. Reads the app.shadow_ids session var, set per
# tenant_connect and refreshed by links.set_shadow_scope after a link change.
_NOT_SHADOW = reporting._NOT_SHADOW.format(col="t.account_id")

# Merchant naming is ONE fact: the canonical map keys on what a row DISPLAYS
# (outlet first — see merchant_dedup.MC_JOIN's rationale), and every surface
# here resolves through the same imported fragments. Keyed differently, a
# user rename would show the new name on the Merchants page while the
# ledger and the bulk-category write still used the old one.
_MC_JOIN = merchant_dedup.MC_JOIN
_DISPLAY_MERCHANT = merchant_dedup.DISPLAY_MERCHANT
# the row's identity key — what the canonical map is keyed BY, so a search
# on a renamed name finds the rows the rename actually moved
_RAW_KEY = merchant_sql.RAW_KEY


def _merchant_join_for(alias: str, mc: str, mm: str) -> tuple[str, str]:
    """The display join and display name for a SECOND transactions alias.

    A query naming two transaction rows at once — a reimbursement pair is
    a charge and its deposit — cannot use the shared fragments twice: they
    are written for `t`/`mc`/`mm`. The key itself still comes from
    merchant_sql.raw_key, so only the join's shape is restated here and both
    sides of such a pair still read one definition of the merchant."""
    key = merchant_sql.raw_key(alias)
    join = (f"LEFT JOIN merchant_canonical {mc} ON {mc}.raw_merchant = {key} "
            f"LEFT JOIN merchants {mm} ON {mm}.id = {alias}.merchant_id")
    return join, f"COALESCE({mm}.name, {mc}.canonical, {key})"


def _as_array(expr: str) -> str:
    """SQL for reading a JSONB value that is SUPPOSED to be an array.

    `jsonb_array_elements` does not skip a row whose value is an object or
    a number — it raises, and the raise aborts the whole statement. A
    ledger search runs over every row in the household, so one order whose
    items landed as `{"note":1}` would take out the search for all of them,
    identically on every retry, with nothing the reader could do about it.
    Guarded this way a row with the wrong shape simply contributes no items
    and stays findable by everything else it says about itself.
    """
    return (f"CASE WHEN jsonb_typeof({expr}) = 'array' "
            f"THEN {expr} ELSE '[]'::jsonb END")


# The business a row belongs to — its own entity_id (an equity movement
# assigned from a personal account) or its ACCOUNT's (a business-entity
# account). Rendered as a named pill on the ledger so a business account's
# rows read as the business's money, distinct from the Schedule C `biz`
# flag on a personal card. NULL for household rows, which is the common
# case and costs nothing. `t`/`a` are the transactions/accounts aliases.
_ENTITY_NAME = """(SELECT e.name FROM business_entity e
                   WHERE e.id = COALESCE(t.entity_id, a.entity_id))"""

# The scope of a personal-ledger listing: 'all' lists household AND
# business-entity rows (each business row carries its `entity`); 'personal'
# is the household-only view every aggregate uses (budget.PERSONAL_ONLY_SQL,
# so the combined toggle is honoured); 'business' is its complement, so a
# business account's own transactions are reachable from the Accounts page.
def _scope_sql(scope: str) -> str:
    if scope == "personal":
        return budget.PERSONAL_ONLY_SQL
    if scope == "business":
        # the plain complement of the personal predicate — spelled out
        # rather than negated, because the combined toggle turns the
        # personal one into a no-op and its negation would list nothing
        return """
  AND (t.entity_id IS NOT NULL
       OR (NULLIF(current_setting('app.entity_account_ids', true), '') IS NOT NULL
           AND t.account_id = ANY(string_to_array(
                   current_setting('app.entity_account_ids', true), ','))))"""
    return ""


# the Transactions-page row shape — ONE field list so every surface that
# renders ledger rows (the page, the Today recent pane) carries identical
# pills/flags and cannot drift. Every query that formats this MUST also
# carry _MC_JOIN: payee resolves through the canonical map so a user
# rename is visible on the ledger, not only on the Merchants page.
from ..engine.splits import SPLITTABLE_SQL as _SPLITTABLE_SQL  # noqa: E402
from ..engine.llm_categorize import ANSWER_NOTE_SQL as _CHECK_ANSWER_SQL  # noqa: E402

# Whether the verdict counts a row as spending: budget.SPEND_ONLY_SQL and
# PERSONAL_ONLY_SQL verbatim, minus the accounts its spend rows leave out.
# Each copy takes the excluded-account list as one positional parameter.
_COUNTS_AS_SPEND = (f"TRUE{budget.SPEND_ONLY_SQL}{budget.PERSONAL_ONLY_SQL}"
                    " AND NOT (t.account_id = ANY(%s::text[]))")
_COUNTS_AS_SPEND_2 = _COUNTS_AS_SPEND


def _spend_excluded(conn) -> list[str]:
    """The accounts whose rows the verdict never counts as spending — the
    Accounts page's exclusions plus linked shadows and hidden accounts, the
    same list budget._spend_rows filters on. The ledger's per-row spend
    flag and figure, and the search's spend totals, read it so a day
    subtotal or a search average cannot disagree with the month hero."""
    return (budget.excluded_account_ids(budget.load_config(conn))
            + links.shadow_ids(conn))


def _txn_args(conn) -> list:
    """The parameters _TXN_FIELDS itself takes, in order — they lead every
    query that selects it, since the field list comes first."""
    ex = _spend_excluded(conn)
    return [ex, ex]


_TXN_FIELDS = f"""t.id, t.date, t.amount, {_DISPLAY_MERCHANT} AS payee,
                  {merchant_dedup.MERCHANT_LOGO} AS merchant_logo,
                  {merchant_dedup.MERCHANT_ID} AS merchant_id,
                  -- whether the verdict counts this row as spending. The
                  -- client renders day subtotals from this flag, so it is
                  -- budget.SPEND_ONLY_SQL verbatim (imported, not restated)
                  -- and can never disagree with the verdict's own math.
                  -- (and business-entity money is never HOUSEHOLD spend
                  -- — the verdict carries PERSONAL_ONLY_SQL, so a day
                  -- subtotal must too, or listing a business account's
                  -- rows would inflate the day they sit in)
                  -- The Accounts page's "excl" toggle, linked shadows and
                  -- hidden accounts (see _spend_excluded)
                  -- leave the verdict too, so they leave here as well.
                  ({_COUNTS_AS_SPEND}) AS counts_as_spend,
                  -- what the row adds to the day's spending: the verdict's
                  -- own figure (net of a partial reimbursement), 0 for a
                  -- row the verdict does not count. Clients sum THIS, not
                  -- `amount`, so a day subtotal agrees with the month hero.
                  -- The figure is budget.NET_AMOUNT, or under
                  -- the search's category filter the matching split
                  -- parts' share of it — the same expression the search's
                  -- spend_sum totals, so a day header cannot show the
                  -- whole charge beside a hero that counts only the share.
                  (CASE WHEN {_COUNTS_AS_SPEND_2} THEN {{spend}}
                        ELSE 0 END) AS spend_amount,
                  -- DISPLAY form: the override is prettified like the primary
                  -- (a picked standard category is stored as its raw key), so
                  -- no consumer — page, email, mobile — sees FOOD_AND_DRINK
                  REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category,
                  {_ENTITY_NAME} AS entity,
                  EXISTS(SELECT 1 FROM reimbursements r
                         WHERE r.expense_id=t.id OR r.reimburse_id=t.id) AS reimb,
                  EXISTS(SELECT 1 FROM reimburse_flags f
                         WHERE f.txn_id=t.id) AS reimb_flag,
                  EXISTS(SELECT 1 FROM business_flags b
                         WHERE b.txn_id=t.id) AS biz_flag,
                  EXISTS(SELECT 1 FROM receipts rc
                         WHERE rc.txn_id=t.id) AS has_receipt,
                  (SELECT note FROM transaction_notes tn
                   WHERE tn.txn_id=t.id) AS note,
                  COALESCE(t.owner_override, a.owner) AS owner,
                  -- What was actually bought, for the one merchant whose name
                  -- never says: every Amazon charge posts as "AMAZON.COM", so
                  -- the order's summary rides here. NULL for everything else,
                  -- which keeps this a display nicety rather than a schema
                  -- assumption: no order data, no change.
                  -- The store keeps one order record per payment, each
                  -- with the WHOLE order's items, so the charges of an
                  -- order paid in parts all read the same items: each says
                  -- it is one of N — the order's purchase records on the
                  -- same Amazon account matched to a live charge. A refund
                  -- is never one of its charges and never says so. The map of
                  -- such records is uncorrelated, so it is worked out once
                  -- per query, not once per row.
                  COALESCE(
                    (SELECT s.summary
                            || COALESCE(' · one of ' || ((
                                 SELECT jsonb_object_agg(o.dedup_key, g.k)
                                   FROM amazon_orders o
                                   JOIN (SELECT o2.account, o2.order_number,
                                                COUNT(DISTINCT o2.dedup_key) AS k
                                           FROM amazon_orders o2
                                          WHERE o2.order_number <> ''
                                            AND o2.is_refund = 0
                                            AND EXISTS (
                                              SELECT 1 FROM amazon_matches m2
                                                JOIN transactions t2
                                                  ON t2.id = m2.transaction_id
                                                 AND t2.removed = 0
                                               WHERE m2.dedup_key = o2.dedup_key)
                                          GROUP BY 1, 2
                                         HAVING COUNT(DISTINCT o2.dedup_key) > 1
                                        ) g USING (account, order_number)
                                  WHERE o.is_refund = 0
                               ) ->> am.dedup_key)
                               || ' charges for this order', '')
                       FROM amazon_matches am
                       JOIN amazon_summaries s ON s.dedup_key = am.dedup_key
                      WHERE am.transaction_id = t.id),
                    -- a Costco receipt's breakdown by what was bought
                    -- ("groceries $180 · household $60"), the same slot
                    (SELECT NULLIF(cr.summary, '') FROM costco_matches cm
                      JOIN costco_receipts cr ON cr.dedup_key = cm.dedup_key
                      WHERE cm.transaction_id = t.id)) AS item_summary,
                  t.pending, {{acct}} AS account, a.mask,
                  -- what the aggregator knows (migration 098) — the row's
                  -- chips and its detail panel; NULL where a source has none
                  t.check_number, t.payment_channel, t.payment_processor,
                  t.location_city, t.location_region, t.location_address,
                  t.location_lat, t.location_lon, t.location_store,
                  t.mcc, t.authorized_date,
                  t.raw->>'original_description' AS bank_text,
                  -- the category's provenance: who set the primary, and
                  -- whether an override (a person / a bill / Amazon) sits
                  -- on top — the detail panel says WHY in words from these
                  t.category_source, t.category_override,
                  t.category_primary AS category_key,
                  t.category_detailed, t.category_plaid,
                  t.category_plaid_detailed, t.category_plaid_confidence,
                  mcat.bill_id AS override_bill_id,
                  (SELECT b.payee FROM bills b WHERE b.id = mcat.bill_id) AS override_bill,
                  -- a companion charge (the fee that rides with a bill's
                  -- payment) is stamped by the bill too; the ledger says so
                  EXISTS (SELECT 1 FROM bills b,
                                 jsonb_array_elements(""" + _as_array("b.raw->'companions'") + """) c
                           WHERE b.id = mcat.bill_id
                             AND abs(abs(t.amount) - (c->>'amount')::numeric)
                                 <= GREATEST(0.5, (c->>'amount')::numeric * 0.25))
                    AS override_is_fee,
                  -- a person's answer AND a category to show for it: a
                  -- CLEARED row carries their kind over a NULL override
                  -- (they answered "no category"), and "you set it" would
                  -- be a lie about a category nobody set
                  (t.category_override IS NOT NULL
                   AND (t.override_source = 'user'
                        OR (mcat.transaction_id IS NOT NULL
                            AND mcat.bill_id IS NULL))) AS override_manual,
                  -- a hand split of this charge across categories: the
                  -- parts, in order, as a list of category + amount — stored keys,
                  -- the client labels them; NULL for an unsplit row. The
                  -- row's `category` above stays the whole row's own (what
                  -- the split overlays); the rollups read the parts.
                  (SELECT jsonb_agg(jsonb_build_object('category', sp.category,
                                                       'amount', sp.amount)
                                    ORDER BY sp.line)
                     FROM transaction_splits sp WHERE sp.txn_id = t.id) AS split,
                  -- whose parts: 'user' for a hand split, the store's kind
                  -- ('amazon' / 'costco') for a receipt's reading; NULL
                  -- when the row is not split
                  (SELECT sp.source FROM transaction_splits sp
                     WHERE sp.txn_id = t.id ORDER BY sp.line LIMIT 1) AS split_source,
                  -- would the split door take this row: the spend test
                  -- the rollups use, so a client offers Split exactly
                  -- where the server will accept it
                  (""" + _SPLITTABLE_SQL + """) AS splittable,
                  -- a written check still under Checks with no answer:
                  -- no "paid to …" note, no payee read off its image (nor
                  -- an image still being read), no person's category. An
                  -- answer stays; a pass re-files the check from it
                  -- (specs/ledger-figures.md).
                  (t.category_source = 'check'
                   AND t.category_override IS NULL
                   AND NOT EXISTS (SELECT 1 FROM transaction_notes tn2
                                    WHERE tn2.txn_id = t.id
                                      AND tn2.note ~* '""" + _CHECK_ANSWER_SQL + """')
                   AND NOT EXISTS (SELECT 1 FROM receipts rc2
                                    WHERE rc2.txn_id = t.id
                                      AND rc2.kind = 'check'
                                      AND (rc2.status = 'uploaded'
                                           OR NULLIF(rc2.parsed->>'payee', '')
                                              IS NOT NULL))) AS needs_payee,
                  -- whom a written check paid, as its read image says:
                  -- the bank's line only ever says "CHECK PAID"
                  (SELECT NULLIF(rc3.parsed->>'payee', '') FROM receipts rc3
                    WHERE rc3.txn_id = t.id AND rc3.kind = 'check'
                      AND rc3.status = 'parsed'
                    ORDER BY rc3.parsed_at DESC NULLS LAST LIMIT 1)
                    AS check_payee"""


def _txn_fields(spend: str | None = None) -> str:
    """_TXN_FIELDS ready to select. `spend` replaces the row's spend figure
    (its %s parameters follow _txn_args); the default is the verdict's
    whole-row net amount."""
    return _TXN_FIELDS.format(acct=_ACCT_FULL, spend=spend or budget.NET_AMOUNT)


# the manual_categories join every ledger query needs for provenance
_TXN_JOINS = "LEFT JOIN manual_categories mcat ON mcat.transaction_id = t.id"


def transactions_by_ids(conn, ids: list[str]):
    """Ledger rows (the Transactions-page shape) for specific ids — the
    Today recent pane renders the same table component as the page."""
    if not ids:
        return []
    q = f"""SELECT {_txn_fields()}
           FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
                LEFT JOIN items i ON i.id = a.item_id
                {_MC_JOIN} {_TXN_JOINS}
           WHERE t.removed = 0 AND t.id = ANY(%s)
           ORDER BY t.date DESC, ABS(t.amount) DESC, t.id"""
    return conn.execute(q, [*_txn_args(conn), ids]).fetchall()


# reimbursement-related rows: a linked pair (either side) or an
# awaiting-reimbursement flag — the Transactions page's quick filter
_REIMB_ONLY = """ AND (EXISTS(SELECT 1 FROM reimbursements pr
                        WHERE pr.expense_id=t.id OR pr.reimburse_id=t.id)
                  OR EXISTS(SELECT 1 FROM reimburse_flags pf
                            WHERE pf.txn_id=t.id))"""


def _like(term: str) -> str:
    """`%term%` with the user's own `%`, `_` and `\\` neutralised — a search
    for "100%" or "A_B" must match those characters, not act as wildcards."""
    t = (term or "").lower().replace("\\", "\\\\")
    t = t.replace("%", "\\%").replace("_", "\\_")
    return f"%{t}%"


def transactions(conn, year: int, month: int, *, search: str = "",
                 account_id: str | None = None, pending_only: bool = False,
                 reimb_only: bool = False, owner: str | None = None,
                 scope: str = "all", person: str | None = None):
    start = dt.date(year, month, 1)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    # Business-entity rows are LISTED (labelled by `entity`) unless the
    # caller narrows the scope; they never count as household spend
    # (counts_as_spend), so the day and month figures stay personal. Same
    # rule in both modes of this page.
    q = f"""SELECT {_txn_fields()}
           FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
                LEFT JOIN items i ON i.id = a.item_id
                {_MC_JOIN} {_TXN_JOINS}
           WHERE t.removed = 0{_scope_sql(scope)}
             AND t.date >= %s AND t.date < %s"""
    args: list = [*_txn_args(conn), start, end]
    if account_id:
        q += " AND t.account_id = %s"
        args.append(account_id)
    else:
        # hidden accounts count toward nothing, and the ledger is part of
        # nothing — but asking for one by id still shows its history
        q += (" AND t.account_id NOT IN (SELECT id FROM accounts"
              " WHERE user_removed_at IS NOT NULL)")
        # …and neither does a linked non-primary: its rows are the SAME
        # real transactions the primary already carries. The session var
        # covers hidden accounts too, but only tenant_connect sets it, so
        # the unconditional subquery above stays as the floor.
        q += _NOT_SHADOW
    if owner:
        # filter by the EFFECTIVE owner (per-txn override, else the
        # account's owner). A display filter only — never touches the budget.
        q += " AND COALESCE(t.owner_override, a.owner) = %s"
        args.append(owner)
    if person:
        # whose the charge is (any of its lines); a row the worker has
        # not answered yet is decided in memory, never stored from here
        from ..engine import attribution
        frag, fargs = attribution.filter_sql(conn, person, start, end)
        q += " AND " + frag
        args += list(fargs)
    if pending_only:
        q += " AND t.pending = 1"
    if reimb_only:
        # reimbursement quick filter: linked pairs
        # (either side) + awaiting flags
        q += _REIMB_ONLY
    if search:
        # categories are DISPLAYED underscore-replaced — match both forms;
        # receipt line items match too ("shampoo" finds the run); the
        # canonical is what a RENAMED row displays as its payee, so the new
        # name has to find it
        q += f""" AND (t.search_text LIKE %s
                 OR {_RAW_KEY} IN (
                        SELECT mcs.raw_merchant FROM merchant_canonical mcs
                         WHERE LOWER(mcs.canonical) LIKE %s)
                 OR t.merchant_id IN (SELECT mmm.id FROM merchants mmm
                                      WHERE LOWER(mmm.name) LIKE %s)
                 OR t.id IN (SELECT rc2.txn_id FROM receipts rc2
                             JOIN receipt_items ri ON ri.receipt_id = rc2.id
                            WHERE LOWER(ri.description) LIKE %s))"""
        args += [_like(search)] * 4
    q += " ORDER BY t.date DESC, ABS(t.amount) DESC, t.id"
    return conn.execute(q, args).fetchall()


# household ownership attribution — an account's default owner, a
# per-transaction override, and the distinct owner labels for the filter axis.
# Pure attribution/display; the verdict + spend-exclusion math never read it.

def _label_person(conn, owner: str | None):
    """What an old owner label says of an account's or a charge's person,
    for the old owner doors an older client still calls: ("person", id),
    ("shared", None) for a word meaning everyone, ("cleared", None) for a
    label removed, or (None, None) when it names no one — and always that
    below two active people, where nothing by person is written."""
    from ..engine import people as _people
    if not _people.shown(conn):
        return None, None
    if not owner:
        return "cleared", None
    if _people.fold(owner) in _people.SHARED_WORDS:
        return "shared", None
    m = _people.member_for_label(conn, owner)
    return ("person", m) if m else (None, None)


# the words an older client's account label naming no one is refused with
LABEL_NAMES_NO_ONE = ("This household answers accounts by person now — "
                      "update the app to choose this account's person.")


def set_account_owner(conn, account_id: str, owner: str | None) -> int:
    """Set (or clear, owner=None/'') an account's default owner label.
    With two or more people, a label naming a person (or everyone) sets
    the account's person too, answered now; a label removed leaves the
    account never answered, to be asked again — an older client that took
    a label away said "no owner", not "Shared on purpose". A label naming
    no one is refused there (PeopleError 409): nothing reads it once
    accounts are answered by person."""
    from ..engine import people as _people
    with conn.transaction():
        # whether the label decides a person is judged once, under the
        # people lock (bounded): judged before it, a second person added
        # meanwhile would leave the label naming no one
        _people.lock_for_request(conn)
        kind, member = _label_person(conn, owner)
        if kind is None and owner and _people.shown(conn):
            raise _people.PeopleError(LABEL_NAMES_NO_ONE, 409)
        if kind is not None:
            # the person is the account's linked group's, as the person
            # door writes it: every member, in id order
            group = _people.link_members(conn, account_id)
            conn.execute("SELECT 1 FROM accounts WHERE id = ANY(%s) "
                         "ORDER BY id FOR UPDATE", (group,))
            conn.execute(
                "UPDATE accounts SET default_member_id = %s, "
                "default_member_set_at = CASE WHEN %s THEN NULL ELSE now() "
                "END WHERE id = ANY(%s)",
                (member, kind == "cleared", group))
        cur = conn.execute("UPDATE accounts SET owner=%s WHERE id=%s",
                           (owner or None, account_id))
    return cur.rowcount


def set_txn_owner(conn, txn_id: str, owner: str | None) -> int:
    """Per-transaction owner override (owner=None/'' clears → inherit
    account). With two or more people, a label naming a person (or
    everyone) is that person's hand edit of the charge too, and clearing
    clears the edit; below two only the label is written. The caller
    holds the charge's pairing lock; the people lock comes next, and
    whether the label decides a person is judged once, under it."""
    from ..engine import attribution
    from ..engine.compat import jsonb
    from ..engine import people as _people
    _people.lock_for_request(conn)
    kind, member = _label_person(conn, owner)
    if kind is not None:
        # a label is one person; it may stand in for no edit or a
        # one-person edit, never over a person's % split (nor clear one)
        held = conn.execute("SELECT people_override FROM transactions "
                            "WHERE id = %s", (txn_id,)).fetchone()
        parts = attribution._as_parts(held["people_override"]) if held \
            else None
        if parts and len(parts) > 1:
            raise _people.PeopleError(
                "this charge is split between people by percent — update "
                "the app to change this charge's people", 409)
    edit = (None if kind == "cleared" else
            jsonb(attribution.stored_shares(((member, 100),))))
    cur = conn.execute(
        "UPDATE transactions SET owner_override=%s, people_override = CASE "
        "WHEN %s THEN %s ELSE people_override END WHERE id=%s AND removed=0",
        (owner or None, kind is not None, edit, txn_id))
    return cur.rowcount


def live_edit_ids(conn, ids: list[str]) -> dict[str, str]:
    """Inside the caller's transaction: take the pairing lock in shared
    mode, then map each id to the live row a person's edit of it belongs
    on — the row itself, or the posted row a settled pending hold became.
    Ids with neither are left out.

    A settlement holds the lock exclusively from carrying a hold's user
    state onto its posted row to retiring the hold. An edit that checked
    the hold outside the lock could commit between the two and land on a
    row every read hides; under it, the edit either commits first and is
    carried, or waits and is sent to the posted row."""
    # a person's edit gives up after a few seconds behind a restore
    # (reanchor.bounded_lock_wait) rather than pin a pooled connection
    from ..sync.reanchor import bounded_lock_wait
    with bounded_lock_wait(conn):
        conn.execute(_REIMB_LOCK.replace(
            "pg_advisory_xact_lock(", "pg_advisory_xact_lock_shared(", 1))
    # which posted row a hold became is engine.live_txn's one rule
    from ..engine import live_txn
    return live_txn.resolve(conn, ids)


def list_owners(conn) -> list[str]:
    """The owner filter's choices an older client offers: the live people
    of the household once by person is shown (two or more), else the
    distinct owner labels in use (account defaults and per-txn
    overrides), as before there were people."""
    from ..engine import people as _people
    if _people.shown(conn):
        return [r["name"] for r in conn.execute(
            "SELECT name FROM household_members WHERE archived_at IS NULL "
            "ORDER BY sort, lower(name)")]
    rows = conn.execute("""
        SELECT DISTINCT owner FROM (
            SELECT owner FROM accounts WHERE owner IS NOT NULL AND owner <> ''
            UNION
            SELECT owner_override FROM transactions
            WHERE owner_override IS NOT NULL AND owner_override <> ''
        ) o ORDER BY owner
    """).fetchall()
    return [r["owner"] for r in rows]


SHARED_OWNER = "Shared"      # the owner a Shared account or charge reads as


def account_owner_words(conn) -> dict[str, str] | None:
    """Each account's owner as a reader prints it once people are shown:
    the name of its person (its linked group's, people.group_person),
    "Shared" for one Shared on purpose, and no entry for one never
    answered. None below two active people, where the account's own
    owner label is still what a reader prints."""
    from ..engine import people as _people
    if not _people.shown(conn):
        return None
    names = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM household_members")}
    out = {}
    for aid, p in _people.group_person(conn).items():
        if p.state == "shared":
            out[aid] = SHARED_OWNER
        elif p.state == "person" and p.member in names:
            out[aid] = names[p.member]
    return out


def owner_people(conn, owner: str | None):
    """Whose money an owner a READER was handed names, once people are
    shown: ("person", their ids) for a person's name — a former member's
    too, since their accounts and charges still print it — ("shared",
    {None}) for a word meaning everyone, and (None, empty) for words
    naming no one, and always below two active people. The doors that
    WRITE a label keep `_label_person`: nothing new is given to a former
    member."""
    from ..engine import people as _people
    none = (None, frozenset())
    if not owner or not _people.shown(conn):
        return none
    if _people.fold(owner) in _people.SHARED_WORDS:
        return "shared", frozenset({None})
    k = _people.fold(owner)[:_people.NAME_MAX].strip()
    if not k:
        return none
    ids = frozenset(r["id"] for r in conn.execute(
        "SELECT id FROM household_members WHERE "
        "lower(regexp_replace(btrim(name), '\\s+', ' ', 'g')) = %s", (k,)))
    return ("person", ids) if ids else none


def printed_owners(conn) -> list[str]:
    """Every owner a reader may print, so one handed back can be resolved
    to its stored spelling: once people are shown every person's name
    (former members too) and "Shared", else the owner labels in use."""
    from ..engine import people as _people
    if not _people.shown(conn):
        return list_owners(conn)
    return [r["name"] for r in conn.execute(
        "SELECT name FROM household_members ORDER BY sort, lower(name)")
        ] + [SHARED_OWNER]


def accounts_of_owner(conn, owner: str, account_ids) -> set[str] | None:
    """Which of `account_ids` are the owner's once people are shown: the
    accounts answered as the person the label names (a former member
    included), or the ones Shared on purpose for a word meaning everyone.
    None when the label keeps its old reading — below two active people,
    or naming no one."""
    from ..engine import people as _people
    kind, members = owner_people(conn, owner)
    if kind is None:
        return None
    whose = _people.group_person(conn, account_ids)
    return {a for a in account_ids
            if (p := whose.get(a)) is not None and p.state == kind
            and (kind == "shared" or p.member in members)}


UNCATEGORIZED = "?"          # the category filter's name for "has none"


@dataclasses.dataclass(frozen=True)
class Narrow:
    """Filters the universal search takes on top of its own, each one more
    AND. `account_ids` names several accounts the way `account_id` names
    one (asking for an account explicitly reaches it even when hidden);
    `owners` are owners as a reader prints them (any of them): once
    people are shown a person's name or a word meaning everyone, read by
    whose the charge is over a stated range of dates (`_owners_sql`),
    else the owner label; `merchants` are names a row is SHOWN under, matched
    exactly, so a name a grouping returned finds exactly its rows;
    `amount_min` / `amount_max` bound the size of the charge or deposit
    (ABS(amount)); `direction` is "out" (amount > 0, Plaid's sign) or
    "in"; and `spending_only` keeps the rows the verdict counts as
    spending."""
    account_ids: tuple[str, ...] | None = None
    owners: tuple[str, ...] | None = None
    merchants: tuple[str, ...] | None = None
    amount_min: float | None = None
    amount_max: float | None = None
    direction: str | None = None
    spending_only: bool = False


_OWNER_LABEL_SQL = ("COALESCE(t.owner_override, (SELECT ao.owner FROM "
                    "accounts ao WHERE ao.id = t.account_id)) = ANY(%s)")


# the longest range an owner filter decides by person: a year's rows
OWNER_FILTER_DAYS = 366

OWNER_NEEDS_DATES = (
    "a search by owner needs both start_date and end_date, at most "
    f"{OWNER_FILTER_DAYS} days apart: whose each charge is gets decided "
    "row by row, so it reads a stated range and never the whole history")
OWNER_NAMES_NO_ONE = (
    "owner must be one person's name as get_overview lists them (or a "
    "former member's, as a row prints it) or Shared; a charge divided "
    "between people is found under each of their names")


class OwnerFilterError(ValueError):
    """An owner filter that cannot be answered by person, in words."""


def _owner_rows(conn, owners, date_from, date_to, category=None
                ) -> tuple[set, set] | None:
    """The rows dated in [date_from, date_to] an owner filter finds, and
    which of them are DIVIDED: partly someone else's, so a figure that
    counts the row whole counts more than the owner's part. None below
    two active people, where the filter is the owner label, as ever.
    Once people are shown every owner must name a person (a former
    member included) or mean everyone, and both dates must be given, at
    most OWNER_FILTER_DAYS apart (OwnerFilterError otherwise): it finds
    the rows any of whose lines are theirs (or Shared), decided as every
    reader decides them (attribution.shares_for) over the rows of those
    dates. Under a `category` filter a hand-split row is theirs only
    when a line of that category is, so the part the sums then count is
    never only another person's line — and only those lines say whether
    the row is divided."""
    from ..engine import people as _people
    if not _people.shown(conn):
        return None
    whose: set = set()
    for o in owners:
        kind, members = owner_people(conn, o)
        if kind is None:
            raise OwnerFilterError(OWNER_NAMES_NO_ONE)
        whose |= members
    if not date_from or not date_to:
        raise OwnerFilterError(OWNER_NEEDS_DATES)
    first, last = as_date(date_from), as_date(date_to)
    if (last - first).days > OWNER_FILTER_DAYS:
        raise OwnerFilterError(OWNER_NEEDS_DATES)
    from ..engine import attribution
    answers = attribution.shares_for(
        conn, where="t.removed = 0 AND t.date >= %s AND t.date <= %s",
        params=(first, last))
    theirs = {key for key, a in answers.items()
              if any(m in whose for m, _f in a.parts)}
    hits = {t for t, _ln in theirs}
    lines: dict[str, list] = {}
    if category and category != UNCATEGORIZED and hits:
        for r in conn.execute(
                "SELECT txn_id, line, category FROM transaction_splits "
                "WHERE txn_id = ANY(%s)", (sorted(hits),)):
            lines.setdefault(r["txn_id"], []).append(
                (r["line"], r["category"]))
        hits = {t for t in hits if t not in lines or any(
            cat == category and (t, ln) in theirs for ln, cat in lines[t])}
    # the lines of a row the figures count: all of them, or under a
    # category filter a split row's lines of that category
    counted = {(t, ln) for t, ln in answers if t in hits and (
        t not in lines or any(
            x == ln and cat == category for x, cat in lines[t]))}
    divided = {t for t, ln in counted
               if (t, ln) not in theirs
               or any(m not in whose for m, _f in answers[(t, ln)].parts)}
    return hits, divided


def _owners_sql(conn, owners, date_from, date_to, category=None
                ) -> tuple[str, list]:
    """The owner filter over `transactions t` dated in [date_from,
    date_to]: the owner label below two active people, else the rows
    `_owner_rows` finds."""
    got = _owner_rows(conn, owners, date_from, date_to, category)
    if got is None:
        return _OWNER_LABEL_SQL, [list(owners)]
    return "t.id = ANY(%s)", [sorted(got[0])]


def _narrow_sql(conn, narrow: Narrow, date_from=None, date_to=None,
                category=None, divided: list | None = None
                ) -> tuple[list[str], list]:
    """The WHERE clauses and parameters a Narrow adds (accounts aside).
    The dates and the category are the search's own: the owner filter
    decides whose each row is over no more rows than the search can
    match, by the line the category filter counts. A caller that hands
    in `divided` (a list) gets the ids of the rows an owner filter by
    person finds that are partly someone else's appended to it."""
    where: list[str] = []
    args: list = []
    if narrow.owners:
        got = _owner_rows(conn, narrow.owners, date_from, date_to, category)
        if got is None:
            where.append(_OWNER_LABEL_SQL)
            args.append(list(narrow.owners))
        else:
            where.append("t.id = ANY(%s)")
            args.append(sorted(got[0]))
            if divided is not None:
                divided.append(sorted(got[1]))
    if narrow.merchants:
        join, shown = _merchant_join_for("tn", "tnmc", "tnmm")
        where.append(f"""t.id IN (SELECT tn.id FROM transactions tn {join}
                                  WHERE tn.removed = 0
                                    AND {shown} = ANY(%s))""")
        args.append(list(narrow.merchants))
    if narrow.amount_min is not None:
        where.append("ABS(t.amount) >= %s"); args.append(narrow.amount_min)
    if narrow.amount_max is not None:
        where.append("ABS(t.amount) <= %s"); args.append(narrow.amount_max)
    if narrow.direction == "out":
        where.append("t.amount > 0")
    elif narrow.direction == "in":
        where.append("t.amount < 0")
    if narrow.spending_only:
        where.append(_COUNTS_AS_SPEND); args.append(_spend_excluded(conn))
    return where, args


def shown_merchant_names(conn, fragment: str, limit: int = 500) -> list[str]:
    """The distinct names rows are SHOWN under that contain `fragment`
    (case-insensitive) — the candidates a caller holding a name in some
    other spelling (cut, re-spaced) resolves it against."""
    join, shown = _merchant_join_for("tn", "tnmc", "tnmm")
    return [r["n"] for r in conn.execute(
        f"""SELECT DISTINCT {shown} AS n FROM transactions tn {join}
             WHERE tn.removed = 0 AND LOWER({shown}) LIKE %s ESCAPE '\\'
             LIMIT %s""", (_like(fragment), limit))]


def account_date_ranges(conn) -> dict[str, tuple[dt.date, dt.date]]:
    """Each account's first and last live transaction date — where its
    history in this ledger begins and ends."""
    return {r["account_id"]: (r["first"], r["last"]) for r in conn.execute(
        """SELECT account_id, MIN(date) AS first, MAX(date) AS last
             FROM transactions WHERE removed = 0 GROUP BY account_id""")}


def search_transactions(conn, search: str, *, account_id: str | None = None,
                        date_from: str | None = None, date_to: str | None = None,
                        category: str | None = None, reimb_only: bool = False,
                        page: int = 1, per_page: int = 100,
                        scope: str = "all", channel: str | None = None,
                        checks_only: bool = False,
                        ids: list[str] | None = None, chunk: int = 0,
                        flows: bool = False, narrow: Narrow | None = None,
                        offset: int | None = None, groups: int = 0):
    """Universal search: EVERY account, the FULL history, newest first,
    PAGINATED. Returns (rows, total_count, amount_sum, amazon_items) —
    amount_sum is the Plaid-signed sum over the WHOLE result set;
    amazon_items is {count, sum} of matching Amazon order items (per-item
    prices, not transaction totals), or None when the search matched no
    Amazon item; spend is {count, sum} over the whole result set counting
    only what the verdict counts as spending, so the caller can state a
    per-transaction average. A sixth element lists the accounts the term
    matched by name (either the user's rename or the bank's own name),
    each with `rows_listed`: their rows are the result only when no row's
    own text matched the term (see below).

    `ids` restricts the result to exactly those transaction ids, in place
    of the account visibility rules (see below). It is how a caller that
    already KNOWS its row set — the budget engine, handing over the rows
    behind one of its bucket tiles — gets that set back in the shape the
    search surface renders.

    `chunk` > 0 makes the first element a generator of row lists, each
    at most `chunk` rows, in the same order, fetched only as it is read.
    A download asks for every page at once; holding all of those wide
    rows together is what would size its memory, so it reads them a
    slice at a time on the caller's still-open connection instead.

    `flows` adds the result set's money in / out / net to the spend dict
    ("flows"), by reporting.flows — Cash Flow's definitions over the
    matched rows, so a date range reads as Cash Flow does for the same
    days. None under the business scope: those figures are the
    household's, and a business-only listing has none.

    `narrow` adds the filters of `Narrow`; `offset` starts the page at
    that row instead of at `page`; `groups` > 0 adds the result set's
    money by month, spending by category and that many top merchants to
    the spend dict ("groups", reporting.match_groups — None under the
    business scope, like `flows`). With `groups` the in / out figures and
    the groupings are filtered by the search's own predicate in SQL, not
    by its id list, which on a whole-ledger result is the expensive part;
    and the per-day figures, which only the page's dividers read, are
    skipped."""
    search = (search or "").strip()
    account_hits: list[dict] = []
    # Business-entity rows are listed with their `entity` name unless the
    # scope narrows them out; the spend aggregates below stay household-only
    # regardless (the verdict's rule), so a business account's rows can be
    # FOUND here without moving the personal figures. The Business page has
    # its own predicate (books._BIZ_TXN) and is unaffected.
    where = ["t.removed = 0" + _scope_sql(scope)]
    args: list = []
    # what each matched row contributes to the sums: the whole charge,
    # unless a category filter narrows a split row to one of its parts
    amount_expr, amount_args = "t.amount", []
    # …and what it contributes to the SPEND figures: the verdict's own
    # amount (net of a partial reimbursement), or the matching part's share
    # of it when the category filter narrows a split row
    spend_expr, spend_args = budget.NET_AMOUNT, []
    # An explicit id list is the caller saying WHICH rows these are — the
    # budget engine handing over the rows behind one of its own numbers.
    # It is the whole predicate: the hidden/shadow filters below would
    # silently drop rows the number already counted, and the listing would
    # no longer add up to the tile it was opened from.
    if ids is not None:
        where.append("t.id = ANY(%s)")
        args.append(list(ids))
    elif narrow is not None and narrow.account_ids is not None:
        where.append("t.account_id = ANY(%s)"); args.append(list(narrow.account_ids))
    elif account_id:
        where.append("t.account_id = %s"); args.append(account_id)
    else:
        # A HIDDEN account contributes to nothing (see links.shadow_ids), and
        # the ledger is part of "nothing". Asking for that account explicitly
        # still works — that is how its history stays reachable.
        where.append(
            "t.account_id NOT IN (SELECT id FROM accounts "
            "WHERE user_removed_at IS NOT NULL)")
        # Same for a linked non-primary — one real account reached through
        # two aggregators. Without this, `total`, `amount_sum` and the
        # spend average the page renders as trusted figures all read
        # double, and every matching row is listed twice.
        where.append("TRUE" + _NOT_SHADOW)
    if category == UNCATEGORIZED:
        # "?" is what every category surface DISPLAYS for a row with no
        # category (reporting.EFF_CAT coalesces to it), so it is also what
        # comes back as a filter — and no row stores it, so equality would
        # match nothing and the link would look broken.
        # A split row's parts all carry real categories, and the rollups
        # count it under those alone, so it is never "uncategorised".
        where.append("COALESCE(t.category_override, t.category_primary, '') = ''"
                     " AND NOT EXISTS (SELECT 1 FROM transaction_splits sp"
                     " WHERE sp.txn_id = t.id)")
    elif category:
        # A hand-split row belongs to its parts' categories and ONLY those:
        # the rollups (categories.PART_CAT) count each part under its own
        # category and nothing under the row's original one, so the label
        # that opens the rows behind a number must find exactly those rows,
        # and the sums below count only the matching part.
        where.append("((NOT EXISTS (SELECT 1 FROM transaction_splits sp "
                     "WHERE sp.txn_id = t.id) "
                     "AND COALESCE(t.category_override, t.category_primary, '') = %s) "
                     "OR EXISTS (SELECT 1 FROM transaction_splits sp "
                     "WHERE sp.txn_id = t.id AND sp.category = %s))")
        args.extend([category, category])
        amount_expr = ("COALESCE((SELECT SUM(sp.amount) FROM transaction_splits sp"
                       " WHERE sp.txn_id = t.id AND sp.category = %s), t.amount)")
        amount_args = [category]
        spend_expr = ("COALESCE((SELECT SUM("
                      + _cats.part_net(budget.NET_AMOUNT)
                      + ") FROM transaction_splits sp"
                      " WHERE sp.txn_id = t.id AND sp.category = %s), "
                      + budget.NET_AMOUNT + ")")
        spend_args = [category]
    if date_from:
        where.append("t.date >= %s"); args.append(as_date(date_from))
    if date_to:
        where.append("t.date <= %s"); args.append(as_date(date_to))
    if reimb_only:
        where.append(_REIMB_ONLY.replace(" AND ", "", 1))
    if channel:
        # in store | online | other — Plaid's payment_channel
        where.append("t.payment_channel = %s"); args.append(channel)
    if checks_only:
        where.append("t.check_number IS NOT NULL")
    # the rows an owner filter by person found that are partly someone
    # else's: [ids] once such a filter ran, else empty
    owner_divided: list = []
    if narrow is not None:
        n_where, n_args = _narrow_sql(conn, narrow, date_from, date_to,
                                       category, owner_divided)
        where += n_where; args += n_args
    # the search group must stay the LAST clause: the account-name hits
    # below re-open it by position
    if search:
        like = _like(search)
        # One precomputed column for everything the row itself says (name,
        # merchant, outlet, category both ways, the bank's own statement
        # line, check number, city, payment processor — migration 111), and
        # set-membership tests for what other tables say about the row: the
        # canonical map ("doordash" finds a truncated "Doordas" spelling), the merchant row's
        # name, receipt line items, Amazon order items and summaries. Each
        # of those is evaluated ONCE per query as a hashed sub-select, never
        # once per ledger row, which on a large ledger costs seconds. '%q%'
        # on search_text rides the trigram index where pg_trgm exists.
        clauses = ["t.search_text LIKE %s",
                   f"""{_RAW_KEY} IN (
                          SELECT mcs.raw_merchant FROM merchant_canonical mcs
                           WHERE LOWER(mcs.canonical) LIKE %s)""",
                   """t.merchant_id IN (SELECT mmm.id FROM merchants mmm
                                        WHERE LOWER(mmm.name) LIKE %s)""",
                   """t.id IN (SELECT rc2.txn_id FROM receipts rc2
                               JOIN receipt_items ri ON ri.receipt_id = rc2.id
                              WHERE LOWER(ri.description) LIKE %s)""",
                   # a check finds by the payee its image was read as
                   """t.id IN (SELECT rc4.txn_id FROM receipts rc4
                              WHERE rc4.kind = 'check'
                                AND LOWER(rc4.parsed->>'payee') LIKE %s)""",
                   """t.id IN (SELECT am.transaction_id FROM amazon_matches am
                               JOIN amazon_orders ao ON ao.dedup_key = am.dedup_key
                              WHERE EXISTS (SELECT 1
                                       FROM jsonb_array_elements(
                                            """ + _as_array('ao.items_json') + """) it
                                       WHERE LOWER(it->>'title') LIKE %s)
                                 OR EXISTS (SELECT 1 FROM amazon_summaries s
                                        WHERE s.dedup_key = am.dedup_key
                                          AND LOWER(s.summary) LIKE %s))""",
                   """t.id IN (SELECT cm.transaction_id FROM costco_matches cm
                               JOIN costco_receipts cr ON cr.dedup_key = cm.dedup_key
                              WHERE EXISTS (SELECT 1
                                       FROM jsonb_array_elements(
                                            """ + _as_array('cr.items_json') + """) it
                                       WHERE LOWER(it->>'title') LIKE %s
                                          OR LOWER(it->>'description') LIKE %s))"""]
        args += [like] * 9
        # An account is findable by EITHER of its names — the user's rename
        # ("Everyday card") or the bank's own ("CREDIT CARD"). search_text is
        # a generated column and cannot reference the accounts table, so the
        # name match is resolved once on the (tiny) accounts table and the
        # ids joined in — migration 111's cross-table form, never a per-row
        # sub-select. The hits ride back to the caller so a row matched only
        # via the bank's name can explain itself on screen.
        account_hits = [dict(r) for r in conn.execute(
            f"""SELECT a.id, {_ACCT_FULL} AS label, a.name AS bank_name,
                       (a.display_name IS NOT NULL
                        AND LOWER(COALESCE(a.name,'')) LIKE %s) AS via_bank
                  FROM accounts a JOIN items i ON i.id = a.item_id
                 WHERE a.user_removed_at IS NULL
                   AND (LOWER(COALESCE(a.display_name,'')) LIKE %s
                        OR LOWER(COALESCE(a.name,'')) LIKE %s)""",
            (like, like, like)).fetchall()]
        cleaned = search.replace(",", "").replace("$", "")
        try:
            float(cleaned)
            # float() accepts digit separators, so "1_0" reaches here and
            # its underscore would match any character in the rendered
            # amount — the typed digits must stay literal
            clauses.append("to_char(ABS(t.amount), 'FM999999990.00')"
                           " LIKE %s ESCAPE '\\'")
            args.append(_like(cleaned))
        except ValueError:
            pass
        where.append("(" + " OR ".join(clauses) + ")")
    where_sql = " AND ".join(where)
    # the same predicate with the matching accounts' rows let in too: the
    # search group is the last clause, and its account test the last
    # parameter
    acct_sql = (" AND ".join(where[:-1] + [
        "(" + where[-1] + " OR t.account_id = ANY(%s))"])
        if account_hits else "")
    order = "ORDER BY t.date DESC, ABS(t.amount) DESC, t.id"
    first_row = (max(0, (page - 1) * per_page) if offset is None
                 else max(0, offset))
    # with `groups` the figures read the predicate, so the id list is only
    # the page: it is fetched no further than the page's last row
    if groups > 0:
        order += f" LIMIT {int(first_row + per_page)}"
    # spend_n / spend_sum ride along so the caller can state an AVERAGE. They
    # are computed over the WHOLE result set, like the count and sum beside
    # them — averaging the 100 rows of page one would answer a question nobody
    # asked, and would change as you paged. "Spending" is the verdict's own
    # rule (budget.SPEND_ONLY_SQL), not every matched row: a search for a
    # merchant you also transfer money to would otherwise average a payment
    # against a purchase.
    # The headline total is HOUSEHOLD money like every other figure on the
    # page: a business entity's rows are listed for reference and counted
    # (biz_count) but never summed into the personal total — unless the
    # caller asked for the business scope, where they are the whole set.
    money_scope = "" if scope == "business" else budget.PERSONAL_ONLY_SQL
    # The predicate is evaluated ONCE: the ordered id list of every matching
    # row. The aggregates, the Amazon item stats and the page then read by
    # primary key from that list instead of each re-running the whole match
    # (three full passes would cost three times the predicate). The page is a
    # slice of the ordered ids, so ORDER BY below only re-sorts 100 rows.
    ids = [r["id"] for r in conn.execute(
        f"SELECT t.id FROM transactions t WHERE {where_sql} {order}",
        args).fetchall()]
    # A term the rows' own text matches lists those rows only: "amazon"
    # is the merchant, and every coffee on a card NAMED after it would
    # turn the count and the average into the card's. The matching
    # accounts still come back (rows_listed false) so the page can offer
    # their rows as a link of their own. A term no row's text matches is
    # about an account ("Groceries card", the bank's "CREDIT CARD"), and
    # then the accounts' rows are the result (rows_listed true). The search
    # group is the last clause appended, so its account test joins it as
    # the final parameter.
    if account_hits:
        listed = not ids
        if listed:
            ids = [r["id"] for r in conn.execute(
                f"SELECT t.id FROM transactions t WHERE {acct_sql} {order}",
                (*args, [r["id"] for r in account_hits])).fetchall()]
        for h in account_hits:
            h["rows_listed"] = listed
    # The spend figures also drop the accounts the verdict drops (the
    # Accounts page's exclusions, shadows, hidden accounts): a search scoped
    # to an excluded card lists its rows, but they are not spending.
    excl = _spend_excluded(conn)
    # with `groups` every figure below reads the search's predicate rather
    # than its id list (see the docstring); the rows are the same ones
    match = None
    if groups > 0:
        match = ((acct_sql, (*args, [h["id"] for h in account_hits]))
                 if account_hits and account_hits[0]["rows_listed"]
                 else (where_sql, tuple(args)))
    rows_sql, rows_args = (("t.id = ANY(%s)", (ids,)) if match is None
                           else (f"({match[0]})", match[1]))
    row = conn.execute(
        f"SELECT COUNT(*) AS n, "
        f"       COALESCE(SUM({amount_expr}) FILTER (WHERE TRUE {money_scope}), 0) AS s, "
        f"       COUNT(*) FILTER (WHERE NOT (TRUE {budget.PERSONAL_ONLY_SQL})) AS biz_n, "
        f"       COUNT(*) FILTER (WHERE {_COUNTS_AS_SPEND}) AS spend_n, "
        f"       COALESCE(SUM({spend_expr}) FILTER "
        f"                (WHERE {_COUNTS_AS_SPEND}), 0) AS spend_sum "
        f"FROM transactions t WHERE {rows_sql}",
        (*amount_args, excl, *spend_args, excl, *rows_args)).fetchone()
    total, amount_sum = row["n"], row["s"]
    spend_n = row["spend_n"]
    spend_sum = round(float(row["spend_sum"]), 2)
    biz_n = row["biz_n"]
    # When the search term names an Amazon ITEM, the transaction sum
    # overstates the answer — a $90 box with $40 of honey in it counts all
    # $90. So alongside it: the true per-item total, summed from the order's
    # item prices, over the whole result set. None when nothing matches, so
    # non-Amazon searches carry no extra chrome.
    amazon_items = None
    if search and ids:
        # `unpriced` = matched items whose price is absent or unparsable;
        # they are IN the count but cannot be in the sum, and the UI must
        # say so — "$40 on 2 items" with one priceless item reads as if
        # the $40 covered both
        arow = conn.execute(
            """SELECT COUNT(*) AS n,
                       COUNT(*) FILTER (WHERE NOT
                           it->>'price' ~ """ + PLAIN_NUMBER_RE_SQL + """
                           OR it->>'price' IS NULL) AS unpriced,
                       COALESCE(SUM(CASE WHEN it->>'price' ~ """ + PLAIN_NUMBER_RE_SQL + """
                                         THEN (it->>'price')::numeric END), 0) AS s
                  FROM amazon_matches am
                  JOIN amazon_orders ao ON ao.dedup_key = am.dedup_key
                  CROSS JOIN LATERAL jsonb_array_elements(
                           """ + _as_array("ao.items_json") + """) it
                 WHERE am.transaction_id = ANY(%s) AND LOWER(it->>'title') LIKE %s""",
            (ids, _like(search))).fetchone()
        if arow["n"]:
            amazon_items = {"count": arow["n"],
                            "sum": round(float(arow["s"]), 2),
                            "unpriced": arow["unpriced"]}
    page_ids = ids[first_row:first_row + per_page]
    # Each row's spend_amount is its share by the SAME expression spend_sum
    # just totalled, so under a category filter a split row's day subtotal
    # carries the matching part, not the whole charge.
    page_sql = f"""SELECT {_txn_fields(spend_expr if spend_args else None)}
            FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
                 LEFT JOIN items i ON i.id = a.item_id
                 {_MC_JOIN} {_TXN_JOINS}
            WHERE t.id = ANY(%s)
            ORDER BY t.date DESC, ABS(t.amount) DESC, t.id"""
    lead = (*_txn_args(conn), *spend_args)
    if chunk > 0:
        def _chunks(ids_left=page_ids, step=chunk):
            for i in range(0, len(ids_left), step):
                yield conn.execute(page_sql,
                                   (*lead, ids_left[i:i + step])).fetchall()
        rows = _chunks()
    else:
        rows = conn.execute(page_sql, (*lead, page_ids)).fetchall() \
            if page_ids else []
    window = grouped = None
    part_cat = (category if category and category != UNCATEGORIZED
                else None)
    if match is not None and scope != "business":
        window = reporting.flows(conn, where=match, category=part_cat)
        grouped = reporting.match_groups(conn, *match, category=category,
                                         top=groups)
    elif flows and scope != "business":
        window = reporting.flows(conn, ids=ids, category=part_cat)
    # under an owner filter by person every figure counts a matched row
    # whole: how many of the matched rows are divided between people
    by_owner = {}
    if owner_divided:
        by_owner["owner_divided"] = conn.execute(
            f"SELECT COUNT(*) AS n FROM transactions t WHERE {rows_sql} "
            "AND t.id = ANY(%s)",
            (*rows_args, owner_divided[0])).fetchone()["n"] \
            if owner_divided[0] else 0
    return (rows, total, round(amount_sum, 2), amazon_items,
            {"count": spend_n, "sum": spend_sum, "biz_count": biz_n,
             "flows": window, "groups": grouped, **by_owner,
             **_whole_days(conn, ids, page_ids, spend_expr, spend_args,
                           excl, skip=chunk > 0 or groups > 0)},
            account_hits)


def _whole_days(conn, ids: list[str], page_ids: list[str], spend_expr: str,
                spend_args: list, excl: list[str], *, skip: bool) -> dict:
    """The spend dict's `by_day` and `day_rows`: each page day's whole spend
    and its whole row count over the result set (_whole_day_spend), or
    both empty where the page has no day dividers (a download, a grouped
    read)."""
    if skip:
        return {"by_day": {}, "day_rows": {}}
    by_day, day_rows = _whole_day_spend(conn, ids, page_ids, spend_expr,
                                        spend_args, excl)
    return {"by_day": by_day, "day_rows": day_rows}


def _whole_day_spend(conn, ids: list[str], page_ids: list[str],
                     spend_expr: str, spend_args: list,
                     excl: list[str]
                     ) -> tuple[dict[str, float], dict[str, int]]:
    """What each day on this page spent across the WHOLE result set, by the
    rule each row's spend_amount follows (the same expression and the same
    counts-as-spend test), and how many of the result's rows that day
    holds: a day the page boundary cuts in two still reads its whole total
    on its divider, and says it shows only part of its rows. Both keyed by
    ISO date, for the page's days only."""
    if not page_ids:
        return {}, {}
    rows = conn.execute(
        f"SELECT t.date AS d, COALESCE(SUM({spend_expr}) FILTER "
        f"           (WHERE {_COUNTS_AS_SPEND}), 0) AS s, COUNT(*) AS n "
        f"FROM transactions t WHERE t.id = ANY(%s) AND t.date IN "
        f"     (SELECT p.date FROM transactions p WHERE p.id = ANY(%s)) "
        f"GROUP BY t.date",
        (*spend_args, excl, ids, page_ids)).fetchall()
    return ({str(r["d"])[:10]: round(float(r["s"]), 2) for r in rows},
            {str(r["d"])[:10]: int(r["n"]) for r in rows})


def day_spend(rows: list[dict]) -> dict[str, float]:
    """Each listed day's spending: the rows' spend_amount summed per date —
    the figure a Transactions day divider prints, whatever part of the day
    the page has shown so far."""
    out: dict[str, float] = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        out[d] = out.get(d, 0.0) + (r.get("spend_amount") or 0)
    return {d: round(v, 2) for d, v in out.items()}


def day_rows(rows: list[dict]) -> dict[str, int]:
    """How many of the listed rows each day holds — what a day divider
    that shows only part of its day names as the whole."""
    out: dict[str, int] = {}
    for r in rows:
        d = str(r.get("date") or "")[:10]
        out[d] = out.get(d, 0) + 1
    return out


def listed_spend(conn, rows: list[dict]) -> dict:
    """What a filtered month's listed rows spent, and whose money it is.

    Rows that are ALL a business's — by the household test the aggregates
    use (budget.PERSONAL_ONLY_SQL: the row's entity, or an account in
    app.entity_account_ids) — count the business's spending: the verdict's
    spending rule (budget.SPEND_ONLY_SQL, net of a partial reimbursement,
    the excluded accounts left out) with that household test turned round.
    Anything else, a mixed set or none at all, counts the household's
    spending, the rows' spend_amount (business rows count nothing). Under
    the combined toggle every row is household money."""
    household = {"amount": round(sum(r.get("spend_amount") or 0
                                     for r in rows), 2),
                 "scope": "household"}
    ids = [r["id"] for r in rows]
    if not ids:
        return household
    row = conn.execute(
        f"SELECT COUNT(*) FILTER (WHERE TRUE {budget.PERSONAL_ONLY_SQL}) AS hh, "
        f"       COALESCE(SUM({budget.NET_AMOUNT}) FILTER (WHERE TRUE "
        f"           {budget.SPEND_ONLY_SQL} AND NOT (t.account_id = ANY(%s::text[]))), 0) AS biz "
        f"FROM transactions t WHERE t.id = ANY(%s)",
        (_spend_excluded(conn), ids)).fetchone()
    if row["hh"]:
        return household
    return {"amount": round(float(row["biz"]), 2), "scope": "business"}


def person_listed_spend(conn, person: str, rows: list[dict], year: int,
                        month: int, *, whole_month: bool
                        ) -> tuple[float, dict[str, float]]:
    """What one person's (an id, or "shared") filtered month spent, and
    each listed day's part of it: THEIR part of each charge, never the
    whole charge any part of which is theirs.

    The figure is Spending by person's own cut (attribution.by_person_cut
    over the Spending tab's scope, by category), so it matches that page
    to the cent. `whole_month` says the list holds every row of the month
    any part of which is theirs; otherwise (a narrowed list) only the
    listed rows are cut. The days divide that figure by each day's own cut,
    so the dividers add up to the line."""
    import uuid as _uuid
    from decimal import Decimal
    from ..engine import attribution
    member = None if person == attribution.SHARED else _uuid.UUID(person)
    start = dt.date(year, month, 1)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    where, params = reporting._spend_scope(conn, start, end)
    if not whole_month:
        where = f"{where} AND t.id = ANY(%s)"
        params = (*params, [r["id"] for r in rows])
    ctx = attribution.context(conn)
    total = attribution.by_person_cut(conn, where, params,
                                      ctx=ctx).totals().get(member, 0)
    per_day = attribution.by_person_cut(
        conn, where, params, printed={},
        group="to_char(t.date, 'YYYY-MM-DD')", ctx=ctx).per_group
    days = {str(r.get("date") or "")[:10]: 0 for r in rows}
    weights = {d: per.get(member, 0) for d, per in per_day.items()
               if per.get(member, 0)}
    whole = sum(weights.values())
    if total and whole:
        order = sorted(weights)
        for d, c in zip(order, attribution.allocate(
                total, [Decimal(weights[d]) / whole for d in order])):
            days[d] = c
    return total / 100, {d: round(c / 100, 2) for d, c in days.items()}


# The longest category name any door writes. The rename door keeps it too,
# so a name too long to set cannot arrive by renaming another into it.
CATEGORY_MAX_LEN = 64


def all_categories(conn) -> list[str]:
    """Every category in use on LIVE rows — the filter dropdown. A retired
    row (removed=1) must not keep a name in the list."""
    cats = {r["category_primary"] for r in conn.execute(
        "SELECT DISTINCT category_primary FROM transactions "
        "WHERE removed = 0 AND category_primary IS NOT NULL").fetchall()}
    cats |= {r["category_override"] for r in conn.execute(
        "SELECT DISTINCT category_override FROM transactions "
        "WHERE removed = 0 AND category_override IS NOT NULL").fetchall()}
    # a split part is where the rollups count its share, so a category that
    # only a part names still has rows behind it and must be filterable
    cats |= {r["category"] for r in conn.execute(
        "SELECT DISTINCT sp.category FROM transaction_splits sp "
        "JOIN transactions t ON t.tenant_id = sp.tenant_id AND t.id = sp.txn_id "
        "WHERE t.removed = 0").fetchall()}
    return sorted(cats)


def category_in_use(conn, name: str) -> bool:
    """Does any live row, or any split of one, already carry this category?
    The same places all_categories reads, as one existence probe."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM transactions WHERE removed = 0
                            AND (category_primary = %(n)s
                                 OR category_override = %(n)s))
               OR EXISTS (SELECT 1 FROM transaction_splits sp
                          JOIN transactions t ON t.tenant_id = sp.tenant_id
                                             AND t.id = sp.txn_id
                          WHERE t.removed = 0 AND sp.category = %(n)s)
               AS used""", {"n": name}).fetchone()["used"]


def all_accounts(conn):
    """Every account for the search dropdown: de-doubled full label +
    institution, live accounts first."""
    return conn.execute(
        f"""SELECT a.id, a.item_id, {_ACCT_FULL} AS label,
                   i.institution_name AS inst, a.balance_current AS bal
            FROM accounts a JOIN items i ON i.id=a.item_id
            ORDER BY (a.balance_current IS NULL), i.institution_name,
                     COALESCE(a.display_name, a.name)""").fetchall()


def accounts_detail(conn, *, counts: bool = True):
    """Every account with its connection, branding and card figures.
    `counts=False` leaves `txns` NULL: the per-account row count is an
    index walk over each account's whole history, and a reader that
    never shows it (the integrations summary) should not pay for it."""
    txns = ("""(SELECT COUNT(*) FROM transactions t
                   WHERE t.account_id=a.id AND t.removed=0)"""
            if counts else "NULL::bigint")
    return conn.execute(
        """SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask,
                  -- the aggregator's own name, kept under any rename so the
                  -- editor can show it and offer a revert
                  a.name AS bank_name,
                  COALESCE(a.type,'') || '/' || COALESCE(a.subtype,'') AS kind,
                  a.balance_current, a.balance_available, a.item_id, a.owner,
                  a.entity_id, a.user_removed_at, i.institution_name, i.status,
                  i.aggregator,
                  -- institution branding (Plaid optional metadata): a base64
                  -- PNG the client renders inline, brand colour for the monogram
                  CASE WHEN i.logo IS NOT NULL
                       THEN '/api/institutions/' || i.id || '/logo' END
                    AS inst_logo_url,
                  i.brand_color AS inst_color, i.url AS inst_url,
                  """ + txns + """ AS txns,
                  -- a card's next due date + statement balance, straight
                  -- from the liabilities pull — shown beside the card row
                  l.raw ->> 'next_payment_due_date' AS card_due,
                  -- what card_due_words reads to tell a paid card from a
                  -- past-due one once that date has gone by
                  l.raw ->> 'last_payment_date' AS card_paid_on,
                  l.raw ->> 'last_statement_issue_date' AS card_statement_on,
                  l.raw ->> 'is_overdue' AS card_overdue,
                  -- cast only what is a number: a restored ZIP can carry
                  -- "N/A" here, and a bare cast on it failed the whole
                  -- Accounts page (same guard as forecast.build)
                  CASE WHEN l.raw ->> 'last_statement_balance'
                            ~ """ + PLAIN_NUMBER_RE_SQL + """
                       THEN (l.raw ->> 'last_statement_balance')::double precision
                  END AS card_statement
           FROM accounts a JOIN items i ON i.id=a.item_id
           LEFT JOIN liabilities l ON l.account_id = a.id
                                      AND a.type = 'credit'
           ORDER BY i.institution_name""").fetchall()


def _iso_day(v) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


# how far before a due date a statement is taken to have been issued when
# the bank sends no issue date (a card's grace period is three weeks or more)
CARD_STATEMENT_LEAD_DAYS = 25


def card_due_words(conn, rows: list[dict], today: dt.date) -> None:
    """Each card row's `card_due_text`, the words beside its balance:
    "due 11/25" while the due date is ahead; once it has passed, "paid
    11/14" when a payment came in after the statement was issued (the
    bank's last payment date, or a credit on the card in the ledger),
    else "past due since 11/15" — never "due" a date already gone. No
    words without a due date or with nothing owed (as before). The
    helper fields are dropped from the rows.

    A credit in the ledger counts only when it is shaped like a payment
    (a card payment, or a payment or transfer in) and has posted: a
    refund, cashback or a pending credit lowers the balance without
    paying the statement. When the bank sends its last payment date,
    that date alone decides."""
    cards = [r for r in rows if r.get("card_due")]
    credits: dict[str, dt.date] = {}
    if cards:
        credits = {x["account_id"]: x["d"] for x in conn.execute(
            """SELECT t.account_id, MAX(t.date) AS d FROM transactions t
                WHERE t.removed = 0 AND t.amount < 0
                  AND t.account_id = ANY(%s)
                  AND COALESCE(t.pending, 0) = 0
                  AND (t.category_detailed = 'LOAN_PAYMENTS_CREDIT_CARD_PAYMENT'
                       OR """ + _cats.EFFECTIVE_SQL + """
                          IN ('LOAN_PAYMENTS', 'TRANSFER_IN'))
                  AND t.date >= %s AND t.date <= %s
                GROUP BY t.account_id""",
            ([r["id"] for r in cards], today - dt.timedelta(days=90),
             today)).fetchall()}
    for r in rows:
        due = _iso_day(r.get("card_due"))
        paid_on = _iso_day(r.pop("card_paid_on", None))
        issued = _iso_day(r.pop("card_statement_on", None))
        overdue = r.pop("card_overdue", None)
        r["card_due_text"] = None
        if due is None or (r.get("balance_current") or 0) <= 0.5:
            continue
        if due >= today:
            r["card_due_text"] = f"due {due:%m/%d}"
            continue
        since = issued or (due - dt.timedelta(days=CARD_STATEMENT_LEAD_DAYS))
        seen = paid_on if paid_on is not None else credits.get(r["id"])
        paid = seen if seen is not None and since <= seen <= today else None
        if paid is not None and str(overdue).lower() != "true":
            r["card_due_text"] = f"paid {paid:%m/%d}"
        else:
            r["card_due_text"] = f"past due since {due:%m/%d}"


# a holdings snapshot older than this is not listed: the feed refreshes
# holdings on its own clock, and positions months old read as today's
HOLDINGS_FRESH_DAYS = 2
# How far above its balance an account's positions may add up and still be
# listed. Positions are priced when the feed last reported them and the
# balance is today's, so on any day the market fell they sit a little above
# it; that is the account, a day behind, and is shown with its date. Past
# this the two are not describing the same holdings.
HOLDINGS_BALANCE_TOLERANCE = 0.03


def fresh_holdings(rows: list[dict], today: dt.date, *,
                   limit: int = 60) -> dict:
    """The Accounts page's Top holdings (specs/honest-figures.md): the
    positions whose snapshot is at most HOLDINGS_FRESH_DAYS old, of accounts
    whose listed positions do not add up to more than
    HOLDINGS_BALANCE_TOLERANCE above the account's balance. Each listed
    position says the day it was priced (`priced_text`) and its quantity as
    printed (`qty_text`, null when the feed sent none). `as_of_text` dates
    what is listed ("holdings as of 11/16/26", the oldest snapshot shown);
    `hidden_text` names each account left out with its own reason."""
    by_acct: dict[str, list] = {}
    # account label -> why its positions are not listed
    why: dict[str, str] = {}
    last_priced: dict[str, dt.date | None] = {}
    for r in rows:
        # an account restored without a name still needs a label to list
        r["acct"] = r.get("acct") or "an account"
        day = r["as_of"].date() if hasattr(r.get("as_of"), "date") else None
        if day is None or (today - day).days > HOLDINGS_FRESH_DAYS:
            seen = last_priced.get(r["acct"])
            if day is not None and (seen is None or day > seen):
                seen = day
            last_priced[r["acct"]] = seen
            continue
        r["_day"] = day
        by_acct.setdefault(r["account_id"], []).append(r)
    # why[acct] = (the reason, said once for every account it holds
    # back, then the account's own detail)
    stale = f"priced more than {HOLDINGS_FRESH_DAYS} days ago"
    for acct, day in last_priced.items():
        why[acct] = ((stale, f"last priced {day:%m/%d}") if day
                     else ("the feed has not dated them", None))
    keep = []
    for acct_rows in by_acct.values():
        bal = acct_rows[0]["bal"]
        total = sum(float(r["value"] or 0) for r in acct_rows)
        if bal is not None:
            bal = float(bal)
            over = total - bal
            if over > max(HOLDINGS_BALANCE_TOLERANCE * bal,
                          0.01 * len(acct_rows)):
                why[acct_rows[0]["acct"]] = (
                    "they add up to more than the account's balance",
                    f"{round(100 * over / bal)}% over" if bal > 0 else None)
                continue
        keep.extend(acct_rows)
    keep.sort(key=lambda r: -float(r["value"] or 0))
    keep = keep[:limit]
    oldest = min((r["_day"] for r in keep), default=None)
    out = [{"acct": r["acct"], "symbol": r["symbol"], "fund": r["fund"],
            "qty": r["qty"], "price": r["price"], "value": r["value"],
            "as_of": r["_day"].isoformat(),
            "priced_text": f"priced {r['_day']:%m/%d}",
            "qty_text": (f"{float(r['qty']):,.3f}"
                         if r["qty"] is not None else None)} for r in keep]
    listed = {r["acct"] for r in keep}
    # one reason said once, the accounts it holds back listed before it:
    # five accounts over their balance read as five copies of a sentence
    groups: dict[str, list[str]] = {}
    for acct in sorted(why):
        if acct in listed:
            continue
        reason, detail = why[acct]
        groups.setdefault(reason, []).append(
            f"{acct} ({detail})" if detail else acct)
    hidden = [f"{', '.join(accts)} — {reason}"
              for reason, accts in groups.items()]
    return {"holdings": out,
            "as_of_text": (f"holdings as of {oldest:%m/%d/%y}"
                           if oldest else None),
            "hidden_text": ("Holdings not shown: " + "; ".join(hidden)
                            if hidden else None)}


def items_health(conn):
    return conn.execute(
        """SELECT i.id, i.institution_name, i.status,
                  (SELECT MAX(ran_at) FROM sync_log s
                   WHERE s.item_id=i.id AND s.error IS NULL) AS last_ok,
                  (SELECT error FROM sync_log s WHERE s.item_id=i.id
                   ORDER BY ran_at DESC LIMIT 1) AS last_error
           FROM items i ORDER BY i.institution_name""").fetchall()


def set_account_display_name(conn, account_id: str, name: str) -> int:
    """User rename — a display_name override that sync never touches.
    Empty clears it (revert to the aggregator name).

    Returns rows written so the door can tell a rename from a write that
    landed on nothing: a reconnect adoption renames account ids, so an
    edit racing one can address an id that no longer exists, and
    answering ok for it reports success for a change nobody will ever
    see.

    A full card number typed into the name keeps only its last four, as
    a new account's name does: the rename is on every page and in every
    export; cut as every account door stores a name
    (account_sources.stored_account_name), so a number spaced by
    underscores or en dashes is cut too."""
    from ..sync.account_sources import stored_account_name
    return conn.execute("UPDATE accounts SET display_name=%s WHERE id=%s",
                        (stored_account_name(name.strip()) or None,
                         account_id)).rowcount


NOTE_MAX = 2000


def set_note(conn, txn_id: str, note: str) -> str:
    """Set (or clear) a free-text note on a transaction. Empty clears it.
    Returns the stored note (''). A per-transaction annotation like the
    business flag — sync never touches it."""
    note = (note or "").strip()[:NOTE_MAX]
    if not note:
        conn.execute("DELETE FROM transaction_notes WHERE txn_id=%s", (txn_id,))
        return ""
    conn.execute(
        "INSERT INTO transaction_notes (txn_id, note) VALUES (%s,%s) "
        "ON CONFLICT (tenant_id, txn_id) DO UPDATE SET note=EXCLUDED.note, "
        "updated_at=now()", (txn_id, note))
    return note


# ---- abandoned pending authorizations -------------------------------------

# How long a hold may sit at pending=1 before a person may retire it by
# hand. Card authorizations expire in days, so a row still pending after
# two weeks is one the bank abandoned and will never post — but nothing in
# the ledger can PROVE that, which is why this is a person's call rather
# than a sweep. The window is what keeps the button off a row that is
# merely slow: a hold released tomorrow would otherwise be deleted today
# and then re-arrive as a duplicate when it posted.
PENDING_STUCK_DAYS = 14

PENDING_TOO_YOUNG = ("still settling — a pending charge is only retired "
                     "after 14 days")
NOT_PENDING = ("that charge has already posted — only a pending "
               "authorization can be retired")


def retire_pending(conn, txn_id: str, today: dt.date | None = None) -> dict:
    """Retire a pending hold the bank left behind, so it stops counting.

    A pending row is real spending until it posts or vanishes, and the
    connectors retire the ones their source stops carrying
    (sync.base.reconcile_vanished_pendings). A hold from a source with no
    removal delta — a file import, a dead connection, an issuer that simply
    forgets — has nobody to retire it, and it counts against the verdict
    every day forever.

    Retiring is `removed=1` plus a `retired_at` stamp: the same soft
    retirement every connector uses, marked as the person's so the next
    sync's upsert (which un-removes a row the feed still reports) leaves
    it retired. It
    the row leaves every read (they all filter `removed = 0`) but keeps its
    id, so a hold that does eventually post is recognised as the same
    transaction instead of arriving twice, and the retirement is reversible
    by flipping one column back.

    Raises LookupError when the id is not a live transaction, and
    ValueError when the row is posted or still inside the window — the
    caller turns those into 404 and 400.
    """
    row = conn.execute(
        "SELECT id, date, pending FROM transactions WHERE id=%s AND removed=0",
        (txn_id,)).fetchone()
    if row is None:
        raise LookupError("transaction not found")
    if not row["pending"]:
        raise ValueError(NOT_PENDING)
    from ..localtime import household_day
    # the household's day, like the engine: west of UTC in the evening the
    # process clock is already tomorrow
    age = (today or household_day(conn)) - as_date(row["date"])
    if age.days < PENDING_STUCK_DAYS:
        raise ValueError(PENDING_TOO_YOUNG)
    # every writer that retires a row takes the pairing lock first, so a
    # link being made on this row lands on the live twin, not on a row
    # that is about to leave every read
    #
    # The checks above ran outside the lock, and the lock can wait behind a
    # sync that is settling this very hold under the same id. The UPDATE
    # re-checks that the row is still a live hold, so a charge that posted
    # meanwhile is never retired as one: a person's retirement outlives
    # every later sync, and the posted charge would stay hidden for good.
    with conn.transaction():
        from ..sync.reanchor import hold_pairing_lock_for_request
        hold_pairing_lock_for_request(conn)
        done = conn.execute(
            "UPDATE transactions SET removed=1, retired_at=now() "
            "WHERE id=%s AND removed=0 AND pending=1", (txn_id,)).rowcount
    if not done:
        live = conn.execute(
            "SELECT 1 FROM transactions WHERE id=%s AND removed=0",
            (txn_id,)).fetchone()
        if live is None:
            raise LookupError("transaction not found")
        raise ValueError(NOT_PENDING)
    return {"id": txn_id}


# ---- categorization overrides ---------------------------------------------


def _relabel_buckets(cfg: dict, old: str, new: str) -> int:
    """Replace the category name `old` with `new` in the config's custom
    buckets (bucket name and category matchers), in place. Returns how many
    entries changed."""
    lst = cfg.get("custom_buckets")
    if not isinstance(lst, list) or not lst:
        return 0
    changed = 0
    out = []
    # the bucket takes the new name only where the settings door would
    # accept it (1-40 chars, not reserved, not another bucket's): a name it
    # refuses would make every later save of the plan fail
    taken = {str(b.get("name") or "").lower() for b in lst
             if isinstance(b, dict) and (b.get("name") or "") != old}
    name_ok = (len(new) <= 40 and new.lower() not in taken
               and new.lower() not in budget.RESERVED_BUCKET_NAMES)
    for b in lst:
        if not isinstance(b, dict):
            out.append(b)
            continue
        bb = dict(b)
        if (bb.get("name") or "") == old and name_ok:
            bb["name"] = new
            changed += 1
        cats = bb.get("categories")
        if isinstance(cats, list) and old in cats:
            bb["categories"] = [new if c == old else c for c in cats]
            changed += 1
        out.append(bb)
    if changed:
        cfg["custom_buckets"] = out
    return changed


def _relabel_snapshots(conn, old: str, new: str) -> None:
    """Carry a category rename into every frozen month.

    A closed month is not stored as a verdict: it is recomputed from the
    live ledger under the settings and bill rows frozen for it. The ledger
    rows now carry the new name, so a snapshot still matching on the old one
    would show its custom bucket and category envelopes at $0 and push the
    spend into everything else. The snapshot freezes the budget, not the
    spelling of a category, so this is a pure relabel: amounts, caps and
    the bill schedule stay exactly as the month closed under them."""
    from ..engine.compat import jsonb
    for snap in conn.execute(
            "SELECT year, month, config, bills FROM budget_snapshots "
            "ORDER BY year, month FOR UPDATE").fetchall():
        cfg, sched = snap["config"], snap["bills"]
        new_cfg = new_sched = None
        if isinstance(cfg, dict):
            c = dict(cfg)
            if _relabel_buckets(c, old, new):
                new_cfg = c
        if isinstance(sched, dict) and isinstance(sched.get("rows"), list):
            rows, moved = [], False
            for r in sched["rows"]:
                if isinstance(r, dict):
                    rr = dict(r)
                    if rr.get("category") == old:
                        rr["category"] = new
                        moved = True
                    raw = rr.get("raw")
                    if isinstance(raw, dict) \
                            and raw.get("txn_category") == old:
                        rr["raw"] = {**raw, "txn_category": new}
                        moved = True
                    r = rr
                rows.append(r)
            if moved:
                new_sched = {**sched, "rows": rows}
        # each column is written only when it changed, so a snapshot
        # frozen before bill rows were frozen keeps its NULL schedule
        if new_cfg is not None:
            conn.execute(
                "UPDATE budget_snapshots SET config=%s "
                "WHERE year=%s AND month=%s",
                (jsonb(new_cfg), snap["year"], snap["month"]))
        if new_sched is not None:
            conn.execute(
                "UPDATE budget_snapshots SET bills=%s "
                "WHERE year=%s AND month=%s",
                (jsonb(new_sched), snap["year"], snap["month"]))


def rename_category(conn, old: str, new: str) -> dict:
    """Rename a **user/custom** category everywhere it appears.

    Custom categories are not a registry — they are free-form strings on
    ``category_override``, merchant rules, and budget carve-outs (from
    *✎ custom category…*). This rewrites that string in one shot:

      * transactions.category_override and category_primary (exact match)
      * manual_categories.category
      * merchant_categories.category_primary
      * transaction_splits.category (hand-split parts)
      * bills.category (a category-pool envelope's matcher)
      * config custom_buckets name + categories[] matchers
      * the same bucket matchers and bill rows frozen in budget_snapshots

    **Standard Plaid primaries are not renamable** (FOOD_AND_DRINK,
    TRANSFER_OUT, … — the full ``PLAID_PRIMARIES`` set). Renaming those
    would scramble bank-sourced labels and spend-exclusion flow guards.
    The *new* name may be a Plaid SPEND primary (e.g. fold a custom label
    into FOOD_AND_DRINK) but never a flow one: this rewrites merchant rules
    too, and a rule is never allowed to name a transfer / income / loan
    payment — the categorizer's user pass writes a rule's category over
    whatever the aggregator said, so a rule naming TRANSFER_OUT would turn a
    merchant's spend into transfers on the next sync. Per-row overrides may
    still be flow (set_category); only the rule-writing doors refuse.
    Returns counts so the UI can confirm the blast radius.
    """
    from ..engine import budget, categories as cat_mod

    old = (old or "").strip()
    new = (new or "").strip()
    if not old or not new:
        raise ValueError("both the current and new names are required")
    # the cap is for a name that does not exist yet: folding into one the
    # household already uses, however long, is allowed
    if len(new) > CATEGORY_MAX_LEN and not category_in_use(conn, new):
        raise ValueError(f"new name is too long (max {CATEGORY_MAX_LEN} "
                         "characters)")
    if new in cat_mod.FLOW:
        raise ValueError(
            f"'{new}' is a transfer / income category — a custom category "
            "can only be folded into a spend category (mark individual "
            "transactions as transfers instead)")
    if old == new:
        return {"old": old, "new": new, "overrides": 0, "primaries": 0,
                "manual": 0, "rules": 0, "splits": 0, "buckets": 0}
    # Exact match against the canonical Plaid primary set (case-sensitive —
    # custom names like "food and drink" stay free; FOOD_AND_DRINK does not).
    if old in cat_mod.PLAID_PRIMARIES:
        raise ValueError(
            f"'{old}' is a standard Plaid category — only custom names "
            "you created can be renamed")

    with conn.transaction():
        # The people lock first (the one order: people, then rows): a
        # rename carries person rules and split lines' people with it
        from ..engine import people as _people
        _people.lock_for_request(conn)
        # The bills that stamp the old name are locked before any charge is
        # rewritten, in id order: an approval holds its bill while it
        # stamps that bill's charges, so a rename that rewrote the charges
        # first and reached for the bill after would close a cycle with it.
        conn.execute("SELECT 1 FROM bills WHERE raw->>'txn_category' = %s "
                     "OR category = %s ORDER BY id FOR UPDATE", (old, old))
        # a person rule on the category follows it, read before the rows
        # move so the charges that carried the old name are known
        from ..engine import attribution
        attribution.follow_category(conn, old, new)
        overrides = conn.execute(
            "UPDATE transactions SET category_override=%s "
            "WHERE category_override=%s", (new, old)).rowcount
        primaries = conn.execute(
            "UPDATE transactions SET category_primary=%s "
            "WHERE category_primary=%s", (new, old)).rowcount
        manual = conn.execute(
            "UPDATE manual_categories SET category=%s WHERE category=%s",
            (new, old)).rowcount
        # the category a link replaced is put back on unlink: it follows
        # the rename, or the unlink would restore the retired name
        conn.execute(
            "UPDATE manual_categories SET link_prior=%s WHERE link_prior=%s",
            (new, old))
        # classified_at=now() marks the labeled set as moved: the nightly
        # overlay retrain's staleness check reads only COUNT(*) and
        # MAX(classified_at), and a rename changes neither — without the
        # refresh the categorizer would keep serving the old name forever
        rules = conn.execute(
            "UPDATE merchant_categories SET category_primary=%s, "
            "classified_at=now() "
            "WHERE category_primary=%s", (new, old)).rowcount
        # a bill that stamps this category on its charges follows the
        # rename too — else its next pass reverts every mark (name no
        # longer equal) and restamps the OLD name, undoing the rename
        conn.execute(
            """UPDATE bills SET raw = COALESCE(raw, '{}'::jsonb) || jsonb_build_object('txn_category', %s::text)
                WHERE raw->>'txn_category' = %s""", (new, old))
        # a category-pool envelope claims the rows whose effective category
        # equals its own: the rows were just renamed, so a bill left on the
        # old name would stop claiming any of them and its charges would
        # fall to variable spend. Exact match, like every rewrite above —
        # the envelope keeps claiming exactly the rows that moved.
        conn.execute("UPDATE bills SET category=%s WHERE category=%s",
                     (new, old))
        splits = _rename_split_parts(conn, old, new)

        buckets = 0
        with budget.config_txn(conn) as cfg:
            buckets = _relabel_buckets(cfg, old, new)
        _relabel_snapshots(conn, old, new)

    return {"old": old, "new": new, "overrides": overrides,
            "primaries": primaries, "manual": manual, "rules": rules,
            "splits": splits, "buckets": buckets}


def _merge_line_people(conn, old: str, new: str) -> None:
    """For each charge whose hand-made split has a line under `old` and one
    under `new`, give the `new` line the amount-weighted people of both
    (each line's own edit, else the charge's, else a share that follows
    the rules). Lines that say nothing of their own are left saying
    nothing."""
    from decimal import Decimal

    from ..engine import attribution
    from ..engine.compat import jsonb
    for r in conn.execute(
            """SELECT n.txn_id, n.line, o.amount AS o_amt, o.people AS o_p,
                      n.amount AS n_amt, n.people AS n_p, t.people_override
                 FROM transaction_splits o
                 JOIN transaction_splits n ON n.txn_id = o.txn_id
                  AND n.category = %s AND n.source = 'user'
                 JOIN transactions t ON t.id = o.txn_id
                WHERE o.category = %s AND o.source = 'user'
                  AND (o.people IS NOT NULL OR n.people IS NOT NULL)""",
            (new, old)).fetchall():
        parts = attribution.weighted_people([
            (Decimal(str(abs(r["o_amt"] or 0))),
             attribution._contribution(r["o_p"], r["people_override"])),
            (Decimal(str(abs(r["n_amt"] or 0))),
             attribution._contribution(r["n_p"], r["people_override"]))])
        if parts:
            conn.execute("UPDATE transaction_splits SET people = %s WHERE "
                         "txn_id = %s AND line = %s",
                         (jsonb(attribution.stored_shares(parts)),
                          r["txn_id"], r["line"]))


def _rename_split_parts(conn, old: str, new: str) -> int:
    """Carry a category rename into hand-split parts. Returns the parts
    renamed or merged.

    A split part is the category that wins for its share of the charge, so
    a part left under the old name would keep the old category alive in
    every rollup after the rename said it was gone. A split never names one
    category twice, so where the row already has a part under the new name
    the old part's amount folds into it; a split that folds down to a single
    part is the whole row in that category, which is what an override says,
    so the split gives way to one.

    Only a PERSON's parts (source 'user'). A store's split is its matcher's
    reading of the receipt, recomputed from scratch on every run, so one
    naming the old category is dropped whole for the matcher to read again
    — the row meanwhile counts under its whole-row category, renamed above.
    Renamed in place instead, a merge could fold a store split to one part
    and pin the row as the person's answer, an edit they never made.

    The charges whose parts name the old category are locked first, in id
    order, before any part is touched — the standing order of every split
    writer (transactions, then their transaction_splits). A fold below
    pins its charge's row after rewriting its parts; with the parts taken
    first, a store matcher holding that row and reaching for the parts
    would close a cycle with the rename."""
    conn.execute(
        """SELECT 1 FROM transactions WHERE id IN (
               SELECT txn_id FROM transaction_splits WHERE category = %s)
            ORDER BY id FOR UPDATE""", (old,))
    conn.execute(
        """DELETE FROM transaction_splits s
            WHERE s.source <> 'user' AND s.txn_id IN (
                  SELECT o.txn_id FROM transaction_splits o
                   WHERE o.category = %s AND o.source <> 'user')""", (old,))
    # Two of a charge's own lines about to become one: the line that stays
    # takes both lines' people, weighted by amount, before the other goes
    # — a rename is not an act on whose a charge is
    _merge_line_people(conn, old, new)
    merged = conn.execute(
        """WITH o AS (
               DELETE FROM transaction_splits s
                WHERE s.category = %s AND s.source = 'user' AND EXISTS (
                      SELECT 1 FROM transaction_splits n
                       WHERE n.txn_id = s.txn_id AND n.category = %s
                         AND n.source = 'user')
            RETURNING s.txn_id, s.amount)
           UPDATE transaction_splits n
              SET amount = round((n.amount + o.amount)::numeric, 2)::float8
             FROM o
            WHERE n.txn_id = o.txn_id AND n.category = %s
              AND n.source = 'user'
        RETURNING n.txn_id""", (old, new, new)).fetchall()
    renamed = conn.execute(
        "UPDATE transaction_splits SET category=%s WHERE category=%s "
        "AND source = 'user'", (new, old)).rowcount
    for r in merged:
        left = conn.execute(
            "SELECT count(*) AS n FROM transaction_splits WHERE txn_id=%s",
            (r["txn_id"],)).fetchone()["n"]
        if left < 2:
            # the lines' people outlive the lines
            from ..engine import attribution
            attribution.keep_lines_as_charge(conn, [r["txn_id"]])
            conn.execute("DELETE FROM transaction_splits WHERE txn_id=%s",
                         (r["txn_id"],))
            # the override stands in for a split a person made, so it is
            # their answer and is pinned the way set_category pins one: a
            # bare override reads as unclaimed to the bill and store passes,
            # which would stamp over it with the split already gone
            conn.execute(
                """INSERT INTO manual_categories (transaction_id, category,
                                                  set_at, bill_id)
                   VALUES (%s,%s,now(),NULL)
                   ON CONFLICT (tenant_id, transaction_id)
                   DO UPDATE SET category=EXCLUDED.category, set_at=now(),
                                 bill_id=NULL, link_made=FALSE,
                                 link_prior=NULL""",
                (r["txn_id"], new))
            conn.execute(
                "UPDATE transactions SET category_override=%s, "
                "override_source='user' WHERE id=%s",
                (new, r["txn_id"]))
    return len(merged) + renamed


def _drop_store_parts(conn, txn_id: str) -> None:
    """A person's whole-row answer replaces a store's split of the row.
    The parts outrank the row's category in every rollup, so left in place
    the answer reads as ignored until the next match run — which, seeing
    the row pinned, would drop them anyway. A person's own split stays:
    it is theirs to remove.

    The charge's row is locked before its parts are touched: every writer
    of a split (splits.set_split, splits.clear_split, the store matcher)
    takes the row first and the parts after, and a person's edit taking
    them the other way round deadlocks against a receipt push re-matching
    the same charge — with the edit as the likely victim. Called inside
    the caller's transaction, so the lock is held through its own
    `transactions` UPDATE."""
    _drop_store_parts_of(conn, [txn_id])


def _drop_store_parts_of(conn, txn_ids: list[str]) -> None:
    """_drop_store_parts over a selection: the rows are locked in id
    order, so two writers over overlapping sets take their shared rows in
    the same order and one waits for the other instead of deadlocking."""
    conn.execute("SELECT 1 FROM transactions WHERE id = ANY(%s) "
                 "ORDER BY id FOR UPDATE", (list(txn_ids),))
    conn.execute("DELETE FROM transaction_splits WHERE txn_id = ANY(%s) "
                 "AND source <> 'user'", (list(txn_ids),))


def set_category(conn, txn_id: str, category: str,
                 scope: str = "one") -> dict | None:
    """Permanent single-transaction override; survives every sync.

    `scope` decides whether the correction also teaches the MERCHANT:

      "one" — this row only. No rule is written, so nothing appears on the
              Rules page. The right answer for a payee that is not one
              thing: "Check Paid" is every cheque you write, "<name>
              Transfer" is every transfer you make.
      "all" — write/refresh the user rule and re-apply it across the
              merchant.

    Unconditional teaching means a single correction on ONE row silently
    claims every row sharing that payee: correcting one "Check Paid" would
    pin every cheque ever written to the same category, from one edit.
    Default is "one": the narrow reading is recoverable, the broad one
    rewrites history.

    Returns None for "one" (and for an "all" that writes no rule — a flow
    category, or a row with no merchant); otherwise the same shape the
    history page's bulk write returns: the canonical taught and an `undo`
    reference to the snapshot the server holds, which
    undo_merchant_category spends. The teach deletes duplicate-spelling
    user rules (_write_user_rule), so without a snapshot that delete would
    be silent and unrecoverable from this door.
    """
    if scope not in ("one", "all"):
        raise ValueError(f"unknown category scope: {scope!r}")
    from ..engine import llm_categorize as _llm
    teaches = scope == "all" and bool(category) \
        and category not in _cats.FLOW
    # One transaction for the row and the teach: the canonical is resolved
    # and the snapshot taken under the same identity lock the write holds,
    # and the per-row answer never commits without the teach it asked for.
    with conn.transaction():
        if teaches:
            # The merchant-identity lock FIRST, before the row's lock below:
            # the documented order is pairing, then identity, then rows. A
            # rename or merge holds identity and then locks this merchant's
            # rows and rules; a teach that held this row and then wrote the
            # rule and re-filed the rows outside identity crossed that
            # writer, and one side was killed as a deadlock. The pairing
            # lock the route took before calling in holds no row, so
            # identity here is still second.
            _lock_identity_first(conn)
        _drop_store_parts(conn, txn_id)
        conn.execute(
            # bill_id NULL: this is a PERSON's answer now, even if a bill's
            # transaction category had stamped the row before — the bill
            # pass leaves it alone from here on
            """INSERT INTO manual_categories (transaction_id, category, set_at,
                                              bill_id)
               VALUES (%s,%s,now(),NULL)
               ON CONFLICT (tenant_id, transaction_id)
               DO UPDATE SET category=EXCLUDED.category, set_at=now(),
                             bill_id=NULL, link_made=FALSE,
                             link_prior=NULL""",
            (txn_id, category))
        conn.execute("UPDATE transactions SET category_override=%s, "
                     "override_source='user' WHERE id=%s", (category, txn_id))
        if teaches:
            return _teach_merchant(conn, txn_id, category, _llm)
    return None


def _teach_merchant(conn, txn_id: str, category: str, _llm) -> dict | None:
    """set_category's scope="all" half, inside its transaction and under
    the identity lock it took first.

    A correction teaches the merchant map, merchant-WIDE — every past row
    of this merchant updates right now (apply() below) and every future row
    lands pre-categorized, even where the aggregator had its own sharp
    idea. Custom category names propagate the same way. Flow categories
    never get here (the spend-exclusion machinery's domain), and rows
    carrying their own per-transaction override stay sacred."""
    # "Whole merchant" is the merchant this row is FILED under — the one
    # the page shows beside it, read through the display join, never a
    # string retyped from the row's columns. Retyped, the two part company
    # for exactly the rows identity work has touched: a fuel arm's row
    # would hand its parent brand's name to the write (the brand's own rows
    # recategorized, the pump's left alone), and a renamed merchant would
    # be taught under the name it no longer displays as. The display name
    # IS the bucket key _merchant_targets matches on, so it needs no second
    # resolution.
    row = conn.execute(
        f"""SELECT {_DISPLAY_MERCHANT} AS m
              FROM transactions t {_MC_JOIN} WHERE t.id=%s""",
        (txn_id,)).fetchone()
    if not (row and row["m"]):
        return None
    canon = row["m"]
    # Snapshot BEFORE the write, exactly as set_merchant_category does for
    # the history page: the rows this teach will move and every rule
    # resolving to the canonical (including the duplicate spellings
    # _write_user_rule is about to delete), so the caller gets a real undo
    # instead of a silent, unrecoverable rule delete. The corrected row
    # itself is not in `affected` — it carries a per-row override now, so
    # undoing the teach leaves the single-row correction alone.
    affected = [{"id": r["id"], "prev": r["category_primary"]}
                for r in _merchant_targets(conn, canon)
                if r["category_primary"] != category]
    prior = conn.execute(
        "SELECT category_primary, source, disabled "
        "FROM merchant_categories WHERE merchant=%s",
        (canon,)).fetchone()
    rules_snap = [{"merchant": pr["merchant"], "prior": dict(pr)}
                  for pr in conn.execute(
                      f"""SELECT merchant, category_primary, source, disabled
                            FROM merchant_categories AS m
                           WHERE {_llm._RULE_CANON} = %s""",
                      (canon,)).fetchall()]
    _write_user_rule(conn, canon, category)
    # scoped: the full-table sweep runs minutes on a big ledger and this
    # HTTP request waits on it
    _llm.apply(conn, canon=canon)
    return {"merchant": canon,
            "undo": _hold_undo(conn, {
                "canons": [{"canon": canon,
                            "prior_rule": dict(prior) if prior else None}],
                "rules": rules_snap, "affected": affected,
                "category": category})}


# bulk category override from a merchant's summary page — set a
# category once and every past + future transaction for THAT merchant (by
# its canonical) follows. Scoped to the history page's token-subset
# view — every canonical whose raw names the page's charge list matches —
# because the write must cover exactly what the page shows (truncated
# descriptors split one store across canonicals, and a canonical-only write
# skips charges sitting right on the page); the affected COUNT is shown
# before the write so the user consents to the true, merchant-wide scope.
# Rows with their own per-transaction override are never touched;
# flow-labelled rows ARE — a user rule outranks the aggregator's transfer
# label, see llm_categorize.apply. Highest-blast-radius write in the app → owner-only
# + undoable. _merchant_targets() drives the preview COUNT and the undo
# snapshot, but the actual write is apply()'s user pass: the two predicates
# must select the same rows, or apply() rewrites rows the preview never
# counted and the undo cannot restore.
from ..engine.categories import FLOW as _BULK_FLOW  # noqa: E402 — ONE flow list
from ..sync.flowmap import CC_PAYMENT_DETAILED as _CARD_PAYMENT  # noqa: E402
# derived, never written twice: the preview's refusal count, the bulk path's
# consequence count and this guard must name the same categories
_BULK_FLOW_SQL = "(" + ",".join(f"'{c}'" for c in _BULK_FLOW) + ")"


def _canonical_of(conn, payee: str) -> str:
    r = conn.execute("SELECT canonical FROM merchant_canonical "
                     "WHERE raw_merchant=%s", (payee,)).fetchone()
    return r["canonical"] if r else payee


def _canonicals_of(conn, payees) -> dict[str, str]:
    """`_canonical_of` for many names in one lookup: name -> canonical, a
    name with no alias row standing for itself."""
    names = sorted({p for p in payees if p})
    out = {p: p for p in names}
    if names:
        for r in conn.execute(
                "SELECT raw_merchant, canonical FROM merchant_canonical "
                "WHERE raw_merchant = ANY(%s)", (names,)).fetchall():
            out[r["raw_merchant"]] = r["canonical"]
    return out


def _merchant_rows_of(conn, canons: list[str]) -> list[dict]:
    """`_merchant_rows` for a whole set of canonicals in ONE ledger scan.
    The display key cannot be served by an index, so a per-canonical loop
    costs a full scan of the ledger per member of the family, inside the
    transaction that holds the merchant-identity lock. A row has exactly one
    display key, so the union never repeats a row."""
    if not canons:
        return []
    return conn.execute(f"""
        SELECT t.id, t.category_primary, t.category_override,
               COALESCE(t.category_detailed, '') = '{_CARD_PAYMENT}'
                   AS card_payment
        FROM transactions t
        {_MC_JOIN}
        WHERE t.removed = 0 AND {_DISPLAY_MERCHANT} = ANY(%s)
    """, (sorted(set(canons)),)).fetchall()


def _merchant_rows(conn, canon: str) -> list[dict]:
    """Every live transaction of the canonical merchant, with its category
    and per-row override. Grouped by the DISPLAY key (outlet first, via the
    imported fragments), because the write must never match differently
    than the page: keyed on merchant_name, an outlet row (a fuel arm of a
    parent brand) or a rename keyed on the outlet string resolves a
    different canonical here than the page displayed, so the preview counts
    and the undo snapshots a different set of rows than the user is looking
    at.

    The ONE merchant-scan predicate: the preview's count, its flow /
    override disclosure and the undo snapshot all derive from this list,
    so they cannot drift apart."""
    return _merchant_rows_of(conn, [canon])


def _merchant_targets(conn, canon: str) -> list[dict]:
    """Non-overridden transactions of the canonical merchant — the exact
    rows a bulk category change (via the user rule + apply) will move."""
    # Flow-labelled rows ARE targets: a user's merchant rule reaches them
    # in apply()'s user pass — a Venmo/Zelle payment to a person
    # is TRANSFER_OUT to the aggregator and whatever the household says it
    # is. Only per-row overrides are left alone. Preview, undo snapshot and
    # write must count the same rows, so this mirrors that pass exactly.
    return [r for r in _merchant_rows(conn, canon)
            if r["category_override"] is None]


def _write_user_rule(conn, canon: str, category: str) -> list[dict]:
    """The user's merchant-wide answer, keyed on the canonical, and NO
    other live user rule saying the same merchant under another spelling.

    Every door that teaches a merchant (the single-row "apply to whole
    merchant" correction, the history page's bulk set) goes through here:
    a raw-keyed survivor ("Venmo — Casey Example" beside "Venmo Casey
    Example") would make the Rules page list one merchant as two, and when
    its category differs it breaks apply()'s unanimity gate so the user's
    new rule silently does nothing. The canonical-keyed rule covers every
    variant, so the duplicates go. Disabled rules are left alone — a
    disable is the user's own call and does not participate in the gate.

    Returns the rows it deleted, so a caller building an undo snapshot can
    prove its pre-write snapshot covered them (both teach doors snapshot
    every rule resolving to the canonical before calling here)."""
    from ..engine import llm_categorize as _llm
    _llm.upsert_user_rule(conn, canon, category)
    return [dict(r) for r in conn.execute(
        f"""DELETE FROM merchant_categories AS m
             WHERE source='user' AND NOT disabled
               AND m.merchant <> %s
               AND {_llm._RULE_CANON} = %s
         RETURNING m.merchant, m.category_primary, m.source, m.disabled""",
        (canon, canon)).fetchall()]


# Merchant matching in SQL is ONE definition, and it lives next to the Python
# matchers it has to agree with (budget.merchant_matcher / _tokens): the
# history page narrows its ledger scans with the same fragments this module
# writes with, and a second spelling here is a second thing to keep in step.
_tokens_sql = budget.tokens_match_sql
_merchant_match_sql = budget.merchant_match_sql


def _page_match_sql(conn, payee: str) -> tuple[str, list] | None:
    """The EXACT predicate bills.merchant_history uses for this payee, so
    the bulk write can never match looser than what the page shows.

    Three modes, in the page's own order. A name that is a live DISPLAY
    bucket — a merchant the catalog lists, which is what the ledger's
    payee now resolves to — is exactly its own raw strings and nothing
    else; without this a fuel arm's rows would be swept into the parent
    brand's write, and a renamed merchant would match by words it no
    longer has. Otherwise a BILL payee matches via its merchant matcher
    (phrase / alternatives / token forms — 'Nova Mobile' is a
    word-boundary phrase, so its lone ≥4-letter token 'mobile' must NOT
    sweep T-Mobile); an arbitrary merchant matches by token subset.
    Returns None when nothing can match (the page would list no rows).

    A SQL fragment rather than a Python predicate because the caller's job
    is to ask the ledger which descriptors match: as a callable it would have to
    pull every distinct descriptor across the whole ledger into Python and
    tokenize each one."""
    from ..engine import budget, merchant_dedup
    raws = merchant_dedup.raw_strings_for(conn, payee)
    if raws:
        # A live display bucket is EXACTLY its own raw strings — the page
        # compares the row's display name, so the write compares the row's
        # raw merchant key, whole, never as a substring of the descriptor.
        # A substring form would find a short name inside every longer
        # name that happens to contain it, so one short merchant name would
        # preview rows belonging to unrelated payees.
        #
        # The identity key itself, then — the very column raw_strings_for
        # read these strings from. The match TEXT is the key followed by
        # the bank line, so it never equals a bare key and compared to one
        # selects nothing.
        return f"{_RAW_KEY} = ANY(%s)", [sorted(set(raws))]
    row = conn.execute("SELECT merchant, raw FROM bills WHERE payee=%s LIMIT 1",
                       (payee,)).fetchone()
    key = budget._key_token(payee)
    if row is not None:
        # a bill with an identity IS its merchants' rows (the page's own
        # rule, bills.merchant_history); one without matches by its text
        ids = budget.bill_merchant_ids(
            conn, [{"payee": payee, "raw": row["raw"]}]).get(payee)
        if ids is not None:
            if not ids:
                return None
            return "t.merchant_id::text = ANY(%s)", [sorted(ids)]
        return _merchant_match_sql(row["merchant"], key)
    toks = budget._tokens(payee) or ({key} if key else set())
    if not toks:
        return None
    return _tokens_sql(toks)


def _token_family(conn, payee: str) -> list[str]:
    """The distinct merchant identity keys the history page counts as this
    payee — the page's own match (see _page_match_sql). The bulk write must
    cover exactly what the page shows: truncated descriptors register one
    real store under several names/canonicals (the same shop reaching the
    ledger with its words in a different order), and a canonical-only write
    skips charges sitting right on the page.

    The IDENTITY KEY (merchant_sql, outlet first), not the aggregator's
    name: the alias map these strings are looked up in is keyed by it, so a
    fuel arm's row read by its brand name would resolve the brand's
    canonical — the write would then teach, count and undo a merchant the
    page never showed."""
    from ..engine import merchant_dedup
    # a live display bucket resolves in SQL: the raw strings displaying
    # under the name, no ledger scan
    if merchant_dedup.display_in_use(conn, payee):
        return merchant_dedup.raw_strings_for(conn, payee) or [payee]
    # and so does everything else: the match is a predicate over the row's
    # own text, so the database can answer which descriptors satisfy it.
    # Walking the DISTINCT list in Python instead would ship every descriptor
    # in the ledger to the app and re-tokenize it there, once per bulk
    # preview.
    match = _page_match_sql(conn, payee)
    if match is None:
        return [payee]
    where, params = match
    fam = [r["m"] for r in conn.execute(
        f"""SELECT DISTINCT {_RAW_KEY} AS m
              FROM transactions t {_MC_JOIN}
             WHERE t.removed = 0 AND {where}""", params).fetchall() if r["m"]]
    return sorted(set(fam)) or [payee]


def _family_canons(conn, payee: str) -> list[str]:
    # one alias lookup for the whole family, not one per raw descriptor
    return sorted(set(_canonicals_of(
        conn, [*_token_family(conn, payee), payee]).values()))


def merchant_category_preview(conn, payee: str, category: str,
                              family: bool = True) -> dict:
    """How many transactions a bulk set would recategorize (rows of every
    canonical the page's token match covers, whose category differs), plus
    the raw name variants so the confirm can state its scope.

    `family` picks which WRITE is being previewed, because the two teach
    doors have different scopes and the confirm's count must match the
    write behind it: True (the default) is the history page's bulk set
    (set_merchant_category — token-family scoped); False is the ledger
    row's "apply to whole merchant" (set_category scope="all" — the row's
    single merchant only).

    `payee` is the name the client is looking at, which for the row door is
    the row's DISPLAY merchant — already the bucket key, so the narrow
    scope takes such a name as it stands. Resolved once more through the
    alias map it could land on another merchant's rows, and the count would
    then be a promise about rows the write never touches. A payee that is
    NOT a live display name is a raw descriptor, and that still resolves
    through the map to the bucket it displays under."""
    if family:
        canons = _family_canons(conn, payee)
    else:
        canons = ([payee] if merchant_dedup.display_in_use(conn, payee)
                  else [_canonical_of(conn, payee)])
    # one scan for every canonical; the count, the flow / override
    # disclosure below and the undo snapshot all read this one row list
    rows = _merchant_rows_of(conn, canons)
    seen: set[str] = set()
    n = 0
    for r in rows:
        if r["category_override"] is None and r["id"] not in seen \
                and r["category_primary"] != category:
            seen.add(r["id"])
            n += 1
    # The write is canonical-granular (rules key on the canonical), so it can
    # move sibling descriptors of a covered canonical that the page's own
    # match never displayed (a wallet-prefixed descriptor pulling in the
    # store's plain one via their shared canonical). The confirm must NAME that full
    # scope, not just the token-matched names — the count already includes it.
    # The names are the rows' IDENTITY KEYS, the strings the write is keyed
    # by: the aggregator's name on a fuel-arm row is its PARENT brand's, and
    # naming that in the confirm would promise a merchant the write does not
    # touch.
    variants = set(_token_family(conn, payee)) if family else {payee}
    for r in conn.execute(
            f"""SELECT DISTINCT {_RAW_KEY} AS m
               FROM transactions t
               {_MC_JOIN}
               WHERE t.removed = 0
                 AND {_DISPLAY_MERCHANT} = ANY(%s)""", (canons,)).fetchall():
        if r["m"]:
            variants.add(r["m"])
    # What the write will NOT touch (a per-row override is a decision
    # someone already made by hand), and what it WILL touch that deserves a
    # word: rows the aggregator labelled as a transfer / income / loan
    # payment. A user's merchant rule reaches those — a payment-app transfer to a
    # tutor is TRANSFER_OUT to the aggregator and education to the household,
    # and refusing them leaves every new payment landing as a transfer — but
    # moving a transfer into spend changes the budget math, so the confirm
    # names the count instead of doing it quietly. Refusing SILENTLY is what
    # makes "apply to all" look broken. A card payment is counted apart: it
    # moves like the rest and stays out of spending whatever its category
    # (budget.SPEND_ONLY_SQL), since the purchases on the card already
    # count, so promising that it starts counting would be false.
    flow_rows = skipped_override = card_payments = 0
    counted: set[str] = set()
    for r in rows:
        if r["id"] in counted:
            continue
        counted.add(r["id"])
        if r["category_override"] is not None:
            if r["category_override"] != category:
                skipped_override += 1
        elif r["id"] in seen and r["card_payment"]:
            card_payments += 1
        elif r["id"] in seen and (r["category_primary"] or "") in _BULK_FLOW:
            flow_rows += 1
    # the merchant the confirm names is the one the write will be keyed on
    return {"merchant": _canonical_of(conn, payee) if family else canons[0],
            "count": n,
            "variants": sorted(variants),
            "flow_rows": flow_rows,
            "card_payments": card_payments,
            "skipped_override": skipped_override}


def bulk_apply(conn, ids: list[str], action: str,
               category: str = "") -> dict:
    """Apply one action to an EXPLICIT list of transactions.

    The merchant-wide write refuses flow rows (transfers, income, loan
    payments) because a rule inferred from one correction must not silently
    reclassify money movement as spending — that guard stands. This path is
    different in kind: the user selected these rows individually, which is
    consent to exactly them, and no rule is written, so nothing propagates to
    future transactions or to the Rules page. Selecting a transfer and saying
    "this is rent" is a statement about that transfer.

    Returns per-row results so the caller can report honestly rather than
    claim a blanket success.
    """
    if action not in ("category", "biz_on", "biz_off",
                      "reimb_flag", "reimb_unflag"):
        raise ValueError(f"unknown bulk action: {action!r}")
    if action == "category" and not category:
        raise ValueError("a category is required")
    ids = [i for i in dict.fromkeys(ids) if i]      # de-dup, keep order
    if not ids:
        return {"applied": 0, "missing": 0, "flow": 0, "card_payments": 0}
    live = {r["id"]: r for r in conn.execute(
        "SELECT id, COALESCE(category_primary,'') AS prim, "
        "COALESCE(category_detailed,'') = %s AS card_payment "
        "FROM transactions WHERE id = ANY(%s) AND removed = 0",
        (_CARD_PAYMENT, ids)).fetchall()}
    applied = 0
    with conn.transaction():
        if action == "category":
            return _bulk_set_category(conn, ids, live, category)
        for tid in ids:
            row = live.get(tid)
            if row is None:
                continue
            if action == "biz_on":
                flag_business(conn, tid)
            elif action == "biz_off":
                unflag_business(conn, tid)
            elif action == "reimb_flag":
                # an already-repaid charge is not awaiting anything, and a
                # flag already there keeps the expectation it records
                if flag_reimbursement(conn, tid, keep=True):
                    continue
            else:
                unflag_reimbursement(conn, tid)
            applied += 1
    return {"applied": applied, "missing": len(ids) - len(live), "flow": 0,
            "card_payments": 0}


def _bulk_set_category(conn, ids: list[str], live: dict,
                       category: str) -> dict:
    """bulk_apply's category action, inside its transaction.

    The same answer as the row's own picker, taken in the same order: each
    row before its pin (as set_category and clear_category do, through
    _drop_store_parts), and the rows by id rather than in the order the
    client listed them, so a selection crossing another category writer
    waits for it instead of being killed as a deadlock with the whole
    selection rolled back. The store's split parts go with the rows' old
    answer: they outrank the row's category in every rollup."""
    if live:
        mine = sorted(live)
        _drop_store_parts_of(conn, mine)
        conn.execute(
            # bill_id NULL: a person's answer, as on the single row
            """INSERT INTO manual_categories
                   (transaction_id, category, set_at, bill_id)
               SELECT u, %s, now(), NULL
                 FROM unnest(%s::text[]) AS u ORDER BY u
               ON CONFLICT (tenant_id, transaction_id)
               DO UPDATE SET category=EXCLUDED.category, set_at=now(),
                             bill_id=NULL, link_made=FALSE,
                             link_prior=NULL""",
            (category, mine))
        conn.execute(
            "UPDATE transactions SET category_override=%s, "
            "override_source='user' WHERE id = ANY(%s)", (category, mine))
    return {"applied": len(live), "missing": len(ids) - len(live),
            # allowed, but worth telling them; a card payment is told
            # apart, because it still counts nowhere
            "flow": sum(1 for r in live.values()
                        if r["prim"] in _BULK_FLOW and not r["card_payment"]),
            "card_payments": sum(1 for r in live.values()
                                 if r["card_payment"])}


def _lock_identity_first(conn) -> None:
    """Take the household merchant-identity lock, for the rest of the
    enclosing transaction, before a merchant-wide category write touches a
    rule or a ledger row — the order every rename and merge keeps."""
    from ..engine import merchant_identity
    merchant_identity._lock_identity(conn)


def set_merchant_category(conn, payee: str, category: str,
                          family: bool = True) -> dict:
    """Apply `category` to every canonical the page's token match covers,
    past + future. Returns the affected count and an undo snapshot (prior
    categories + each canonical's prior rule) for a one-click undo.

    `family=False` narrows the write to the one merchant `payee` resolves
    to — the Rules page's edit of a single rule. That page hands over the
    rule's stored key, which is often not a name the history page
    displays, and the token family of such a key is a word match over the
    whole ledger: a rule keyed on a chain's bare name would sweep in the
    chain's other arms, recategorizing and teaching merchants the person
    never touched."""
    from ..engine import categories as _cats, llm_categorize as _llm
    if not category or category in _cats.FLOW:
        raise ValueError("a bulk category must be a spend category")
    with conn.transaction():
        # The merchant-identity lock before any rule or ledger row: a rename
        # takes identity, moves the rows, and locks the rules last, so a
        # write that took a rule and then the rows would cross it on that
        # pair and one side would be killed as a deadlock. Holding identity
        # first, the two take turns.
        _lock_identity_first(conn)
        canon = _canonical_of(conn, payee)
        # narrow: the rule's merchant under every casing the ledger files
        # it by — the Rules page counts a rule's rows case-insensitively,
        # so that is the scope the person saw — and nothing wider
        canons = (_family_canons(conn, payee) if family
                  else _display_names_of(conn, canon))
        seen: set[str] = set()
        affected = []
        for r in _merchant_rows_of(conn, canons):
            if r["category_override"] is None and r["id"] not in seen \
                    and r["category_primary"] != category:
                seen.add(r["id"])
                affected.append({"id": r["id"],
                                 "prev": r["category_primary"]})
        priors = []
        rules_snap = []
        for c in canons:
            prior = conn.execute(
                "SELECT category_primary, source, disabled "
                "FROM merchant_categories WHERE merchant=%s", (c,)).fetchone()
            priors.append({"canon": c,
                           "prior_rule": (dict(prior) if prior else None)})
            # "Resolve on write": the user's merchant-wide
            # choice is authoritative, so snapshot EVERY user rule that resolves
            # to this canonical and force the live ones to agree — otherwise a
            # raw-keyed split survivor with a different category makes
            # apply()'s user-pass unanimity gate (COUNT(DISTINCT)=1) silently
            # veto the write while the API still claims success. Disabled rules
            # don't participate in the gate, so they're snapshotted but never
            # re-enabled here (that would reverse the user's own disable).
            for pr in conn.execute(
                    f"""SELECT merchant, category_primary, source, disabled
                        FROM merchant_categories AS m
                        WHERE {_llm._RULE_CANON} = %s""", (c,)).fetchall():
                rules_snap.append({"merchant": pr["merchant"],
                                   "prior": dict(pr)})
            # canonical rule → target; duplicate spellings go (the undo
            # snapshot above already holds them)
            _write_user_rule(conn, c, category)
        # past rows now, every canonical in one sweep: each rule is written
        # by here, so the single pass lands the same answers a pass per
        # canonical would, without re-scanning the ledger once per member
        _llm.apply(conn, canons=canons)
        # Honest count: rows that ACTUALLY landed on the new category, not a
        # pre-write estimate — success is never reported when nothing moved.
        ids = [a["id"] for a in affected]
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM transactions "
            "WHERE id = ANY(%s) AND category_primary=%s "
            "AND category_override IS NULL", (ids, category)
        ).fetchone()["n"] if ids else 0
        # `category` names what this write set, so an undo can tell its
        # own write apart from a later one it must not clobber. Held on the
        # server in the write's own transaction: no snapshot without the
        # write, and no write whose undo was lost.
        undo = _hold_undo(conn, {"canons": priors, "rules": rules_snap,
                                 "affected": affected, "category": category})
    return {"merchant": canon, "count": count, "undo": undo}


def _display_names_of(conn, canon: str) -> list[str]:
    """The display names the ledger files `canon`'s rows under — the same
    name, however the feed happened to case it."""
    names = {r["m"] for r in conn.execute(
        f"""SELECT DISTINCT {_DISPLAY_MERCHANT} AS m
              FROM transactions t {_MC_JOIN}
             WHERE t.removed = 0 AND lower({_DISPLAY_MERCHANT}) = lower(%s)""",
        (canon,)).fetchall() if r["m"]}
    return sorted(names | {canon})


# every source merchant_categories.source can hold — the Rules page shows
# them all, model-written rules included
RULE_SOURCES = ("user", "llm", "seed", "model")
# a page of the Rules table: every row carries a category picker, so a
# page is kept to what reads at a glance; search finds the rest
RULES_PER_PAGE = 25


def list_rules(conn, source: str | None = None, q: str = "",
               page: int = 1, per_page: int = RULES_PER_PAGE) -> dict:
    """The categorization rules the system is applying, with provenance
    (user / llm / seed) and how many of the ledger's transactions each rule
    reaches. The page shows three provenance groups loaded lazily, so this
    filters by `source`, searches merchant+category (`q`), and paginates
    (~50/page — a mature ledger has thousands of rules and nothing may render
    them all at once). `counts` carries the q-filtered per-source totals for
    every group, so collapsed headers can show counts without loading
    rows."""
    # merchant_categories is aliased `m` throughout, the alias
    # llm_categorize._RULE_CANON is written for — the rule side of the match
    # is that module's, not a second reading of it here.
    from ..engine import llm_categorize as _llm
    where, params = "TRUE", []
    if (q or "").strip():
        # The search box takes literal text, not a pattern: percent,
        # underscore and backslash must match themselves. Unescaped, a
        # lone percent would return every rule and make the collapsed
        # per-source headers report unfiltered counts, and an underscore would
        # match anything. ESCAPE pins the
        # escape character instead of trusting the server default.
        # A category is also matched the way the page shows it, with its
        # underscores as spaces, so typing the label on screen finds it.
        where += (" AND (m.merchant ILIKE %s ESCAPE '\\'"
                  " OR m.category_primary ILIKE %s ESCAPE '\\'"
                  " OR replace(m.category_primary, '_', ' ')"
                  " ILIKE %s ESCAPE '\\')")
        params += [_like(q.strip())] * 3
    counts = {s: 0 for s in RULE_SOURCES}
    for r in conn.execute(
            f"""SELECT m.source, COUNT(*) AS n FROM merchant_categories m
                WHERE {where} GROUP BY m.source""", params).fetchall():
        if r["source"] in counts:
            counts[r["source"]] = r["n"]
    if source:
        where += " AND m.source = %s"
        params = params + [source]
    total = conn.execute(
        f"SELECT COUNT(*) AS n FROM merchant_categories m WHERE {where}",
        params).fetchone()["n"]
    page = max(1, int(page or 1))
    per_page = max(1, min(int(per_page or RULES_PER_PAGE), 200))
    # The count is the rows the rule REACHES, so both sides of the join are
    # the sides apply() matches on: the rule resolved through the alias map
    # (_RULE_CANON), the row by the merchant it is filed under (the display
    # join). Re-deriving the row's merchant from merchant_name instead
    # reported nothing for every rule on a merchant identity work has
    # touched — a renamed one, a chain's fuel arm, a spelling folded into a
    # canonical — so a live rule quietly moving rows read as a dead one.
    # Case-insensitively because a rule reaches its merchant ROW by
    # lower(name) there; case-distinct buckets do not survive a rename,
    # which folds a re-cased name into the existing merchant.
    rows = conn.execute(f"""
        SELECT m.merchant, m.category_primary, m.source, m.disabled,
               COALESCE(c.n, 0) AS count
        FROM merchant_categories m
        LEFT JOIN (
            SELECT lower({_DISPLAY_MERCHANT}) AS disp, COUNT(*) AS n
            FROM transactions t
            {_MC_JOIN}
            WHERE t.removed = 0
            GROUP BY 1
        ) c ON c.disp = lower({_llm._RULE_CANON})
        WHERE {where}
        ORDER BY m.source = 'user' DESC, m.disabled, m.merchant
        LIMIT %s OFFSET %s""",
        params + [per_page, (page - 1) * per_page]).fetchall()
    return {"rules": [dict(r) for r in rows], "total": total,
            "page": page, "per_page": per_page, "counts": counts,
            "counts_text": rule_counts_text(counts, _llm.configured(conn))}


def rule_counts_text(counts: dict, ai_set_up: bool) -> str:
    """Where the rules came from, in the words every client prints
    (specs/settings-status-lines.md). "Model" alone named two things —
    the AI pass and the household's own trained classifier — so neither
    is called that: "340 from an AI pass (none set up now) · 45 from
    your household's trained model"."""
    parts = [f"{counts.get('user', 0):,} yours"]
    if counts.get("llm"):
        parts.append(f"{counts['llm']:,} from an AI pass"
                     + ("" if ai_set_up else " (none set up now)"))
    if counts.get("model"):
        parts.append(f"{counts['model']:,} from your household's "
                     "trained model")
    parts.append(f"{counts.get('seed', 0):,} built-in")
    return " · ".join(parts)


def set_rule_disabled(conn, merchant: str, disabled: bool) -> None:
    """Toggle a rule on/off. Disabling stops it categorizing going forward
    (past rows it already set keep their category until re-synced), and it
    PROMOTES the rule to source='user' — the person made a call about it,
    so it moves to "Your rules" and the Model-learned group stays purely
    untouched inferences. Re-enabling keeps source='user'."""
    with conn.transaction():
        # identity before the rule and the rows it re-files: a rename moves
        # rows and then locks rules (see set_merchant_category)
        _lock_identity_first(conn)
        if disabled:
            conn.execute("UPDATE merchant_categories "
                         "SET disabled=true, source='user' "
                         "WHERE merchant=%s", (merchant,))
        else:
            conn.execute("UPDATE merchant_categories SET disabled=false "
                         "WHERE merchant=%s", (merchant,))
        if not disabled:
            from ..engine import llm_categorize as _llm
            # re-enabling re-sweeps past rows (scoped to this rule's merchant)
            _llm.apply(conn, canon=_canonical_of(conn, merchant))


def delete_rule(conn, merchant: str) -> int:
    cur = conn.execute("DELETE FROM merchant_categories WHERE merchant=%s",
                       (merchant,))
    return cur.rowcount


# A merchant-wide write's undo is held on the server (category_undo): the
# write stores its full snapshot and answers with {"ref", "category"}, and
# the undo loads the snapshot back by that ref. The snapshot is as large as
# the merchant is — one entry per moved row, the merchant's own name — so
# it is never bounded: a cap on the snapshot would hand a large merchant's
# write an undo the undo door then rejects, and a cap on the write would
# reject the edit itself.
#
# A snapshot posted INLINE is still accepted: a client may hold a response
# that carries one rather than a reference. That one is client-held state
# with nothing tying it to a prior apply, so it is validated like any other
# body — a wrong shape is a 400, not a 500, and every value it writes is
# bounded to what an inline snapshot may hold.
UNDO_MAX_AFFECTED = 5000
UNDO_MAX_RULES = 200
UNDO_MAX_CANONS = 200
_NAME_MAX = 200

# How long a held undo lasts, and how many a household keeps: the toast
# that offers it is gone long before either bound bites.
UNDO_KEEP_DAYS = 7
UNDO_KEEP_NEWEST = 20

# the current household, spelled out beside RLS: the prune and the lookup
# must never reach another household's snapshots, whatever role runs them
_THIS_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"


class UndoNotFound(LookupError):
    """An undo reference this household does not hold (never issued here,
    pruned, or another household's) — the API's 404."""


def _hold_undo(conn, snapshot: dict) -> dict:
    """Store a write's undo snapshot and return what the client is handed:
    an opaque reference plus the category the write set. Called inside the
    write's transaction. Prunes as it goes, so the table stays a handful of
    rows per household."""
    import json
    row = conn.execute(
        "INSERT INTO category_undo (payload) VALUES (%s::jsonb) "
        "RETURNING id", (json.dumps(snapshot),)).fetchone()
    conn.execute(
        f"""DELETE FROM category_undo
             WHERE tenant_id = {_THIS_TENANT}
               AND (created_at < now() - make_interval(days => %s)
                    OR id IN (SELECT id FROM category_undo
                               WHERE tenant_id = {_THIS_TENANT}
                               ORDER BY created_at DESC, id DESC
                               OFFSET %s))""",
        (UNDO_KEEP_DAYS, UNDO_KEEP_NEWEST))
    return {"ref": str(row["id"]), "category": snapshot.get("category")}


def held_undo(conn, undo: dict) -> dict:
    """The snapshot a write's `undo` reference names, read without spending
    it — what the undo would restore. Raises UndoNotFound when this
    household holds no such reference."""
    import json
    import uuid
    row = conn.execute(
        f"""SELECT payload FROM category_undo
             WHERE tenant_id = {_THIS_TENANT} AND id = %s""",
        (str(uuid.UUID(str(undo["ref"]))),)).fetchone()
    if not row:
        raise UndoNotFound("undo: no such change to undo")
    p = row["payload"]
    return json.loads(p) if isinstance(p, str) else p


def _claim_undo(conn, ref) -> dict:
    """Load a held snapshot by its reference and spend it, in the caller's
    transaction (so a refused undo leaves it unspent). Raises UndoNotFound
    for a reference this household does not hold, ValueError for a
    malformed or already-used one."""
    import uuid
    if not isinstance(ref, str):
        raise ValueError("undo: ref must be a string")
    try:
        ref = str(uuid.UUID(ref))
    except ValueError:
        raise ValueError("undo: ref is not a valid reference") from None
    row = conn.execute(
        f"""SELECT payload, used_at FROM category_undo
             WHERE tenant_id = {_THIS_TENANT} AND id = %s
             FOR UPDATE""", (ref,)).fetchone()
    if not row:
        raise UndoNotFound("undo: no such change to undo")
    if row["used_at"] is not None:
        raise ValueError("undo: this change was already undone")
    conn.execute(f"UPDATE category_undo SET used_at = now() "
                 f"WHERE tenant_id = {_THIS_TENANT} AND id = %s", (ref,))
    payload = row["payload"]
    if isinstance(payload, str):
        import json
        payload = json.loads(payload)
    return payload


def _undo_name(v, what: str, max_len: int | None = _NAME_MAX) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ValueError(f"undo: {what} must be a non-empty string")
    if max_len is not None and len(v) > max_len:
        raise ValueError(f"undo: {what} too long ({max_len} chars max)")
    if any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in v):
        raise ValueError(f"undo: {what} contains control characters")
    return v


def _undo_rule_prior(p, what: str, default_source: str = "user",
                     max_len: int | None = _NAME_MAX) -> dict:
    """A snapshotted rule row: a bounded category name, provenance from the
    known set (a forged `source` would dress a user's rule up as the
    aggregator's or the model's), and a boolean disabled flag.

    The category gets SHAPE checks only (length, control characters):
    restoring what the rule table held before the write is always
    legitimate, and refusing by content would make genuine snapshots
    un-undoable: a flow-named rule or an over-long custom label sits in
    the snapshot because it sat in the table. A restored flow-named rule
    is inert anyway: apply() refuses to
    act on flow-named rules outright (llm_categorize's rules CTE), so
    putting one back cannot turn spend into transfers."""
    if not isinstance(p, dict):
        raise ValueError(f"undo: {what} must be an object")
    cat_name = _undo_name(p.get("category_primary"),
                          f"{what}.category_primary", max_len)
    source = p.get("source", default_source)
    if source not in RULE_SOURCES:
        raise ValueError(f"undo: {what}.source must be one of "
                         f"{', '.join(RULE_SOURCES)}")
    return {"category_primary": cat_name, "source": source,
            "disabled": bool(p.get("disabled"))}


def _validate_undo(conn, undo, caps: bool = True
                   ) -> tuple[list[dict], list[dict], list[dict] | None]:
    """Normalise an undo body into (canons, affected, rules) — every entry
    a dict of the expected keys with known-good values — or raise
    ValueError. Accepts the multi-canonical shape ({"canons": [...]}, the
    token-family write) and the legacy single-canon shape.

    `caps` bounds counts and name lengths: on for a snapshot the client
    posted, off for one the server held (written by the server itself, as
    large as the merchant is — still shape-checked, never trusted blind)."""
    name_max = _NAME_MAX if caps else None
    if not isinstance(undo, dict):
        raise ValueError("undo must be an object")
    canons_in = undo.get("canons")
    if canons_in is None and undo.get("canon"):
        canons_in = [{"canon": undo.get("canon"),
                      "prior_rule": undo.get("prior_rule")}]
    canons_in = canons_in or []
    affected_in = undo.get("affected") or []
    rules_in = undo.get("rules")
    for name, lst, cap in (("canons", canons_in, UNDO_MAX_CANONS),
                           ("affected", affected_in, UNDO_MAX_AFFECTED),
                           ("rules", rules_in if rules_in is not None else [],
                            UNDO_MAX_RULES)):
        if not isinstance(lst, list):
            raise ValueError(f"undo: {name} must be a list")
        if caps and len(lst) > cap:
            raise ValueError(f"undo: too many {name} ({cap} max)")

    canons: list[dict] = []
    for i, entry in enumerate(canons_in):
        if not isinstance(entry, dict):
            raise ValueError(f"undo: canons[{i}] must be an object")
        c = _undo_name(entry.get("canon"), f"canons[{i}].canon", name_max)
        prior = entry.get("prior_rule")
        if prior is not None:
            prior = _undo_rule_prior(prior, f"canons[{i}].prior_rule", "llm",
                                     name_max)
        canons.append({"canon": c, "prior_rule": prior})
    canon_set = {c["canon"] for c in canons}

    rules: list[dict] | None = None
    if rules_in is not None:
        # One alias lookup for the whole set (a held snapshot is as large as
        # the merchant's rule family); the loop below still checks entries
        # in order, so the first bad entry is the one reported.
        names = []
        for r in rules_in:
            try:
                names.append(_undo_name(r.get("merchant"), "", name_max))
            except (AttributeError, ValueError):
                pass
        rule_canon = _canonicals_of(conn, names)
        rules = []
        for i, r in enumerate(rules_in):
            if not isinstance(r, dict):
                raise ValueError(f"undo: rules[{i}] must be an object")
            merchant = _undo_name(r.get("merchant"), f"rules[{i}].merchant",
                                  name_max)
            # a snapshot only ever holds rules that resolve to a touched
            # canonical; anything else is not this undo's to restore
            if rule_canon[merchant] not in canon_set:
                raise ValueError(
                    f"undo: rules[{i}] does not belong to a touched merchant")
            rules.append({"merchant": merchant,
                          "prior": _undo_rule_prior(r.get("prior"),
                                                    f"rules[{i}].prior",
                                                    max_len=name_max)})

    # A prior category is RESTORED, not authored: the write displaced it,
    # so putting it back is always legitimate, flow categories included
    # (restoring TRANSFER_OUT to a row the write moved into spend is the
    # point of undo). Shape checks only — a membership test against
    # "known" categories would reject genuine snapshots: a custom label that
    # lives only on the moved rows exists nowhere else once the write
    # lands, so its own undo would 400.
    affected: list[dict] = []
    for i, a in enumerate(affected_in):
        if not isinstance(a, dict):
            raise ValueError(f"undo: affected[{i}] must be an object")
        tid = _undo_name(a.get("id"), f"affected[{i}].id", name_max)
        prev = a.get("prev")
        if prev is not None:
            prev = _undo_name(prev, f"affected[{i}].prev", name_max)
        affected.append({"id": tid, "prev": prev})
    return canons, affected, rules


def _undo_written(undo, caps: bool = True) -> str | None:
    """The category the undone write set, or None for a snapshot minted
    before snapshots carried it (those undo unconditionally, as before)."""
    wrote = undo.get("category") if isinstance(undo, dict) else None
    return None if wrote is None else _undo_name(
        wrote, "category", _NAME_MAX if caps else None)


def undo_merchant_category(conn, undo: dict) -> int:
    """Reverse a set_merchant_category (or set_category's teach): restore
    each row's prior category and every touched canonical's prior rule (or
    remove a rule that didn't exist).

    `undo` is what the write answered: {"ref": ..., "category": ...}, whose
    snapshot the server holds and spends here, once. A snapshot posted
    inline (the multi-canonical {"canons": [...]} shape or the legacy
    single-canon one) is still accepted through the capped path. A
    malformed body raises ValueError (the API's 400), an unknown ref
    UndoNotFound (404), never a 500."""
    if isinstance(undo, dict) and "ref" in undo:
        with conn.transaction():
            # identity first, as every merchant-wide write; the held row
            # is spent in the same transaction as the restore it drives
            _lock_identity_first(conn)
            snapshot = _claim_undo(conn, undo.get("ref"))
            return _apply_undo(conn, snapshot, caps=False)
    return _apply_undo(conn, undo, caps=True)


# Rows restored per statement: large enough that a merchant of thousands of
# rows is a handful of round trips, small enough that one array parameter
# stays modest.
_UNDO_SLICE = 5_000


def _restore_rows(conn, affected: list[dict], wrote: str | None) -> int:
    """Put each affected row's prior category back, set-based.

    A held snapshot is as large as the merchant, and this runs inside the
    transaction holding the identity and rule locks, so one statement per
    row would hold those locks for as long as the round trips take. The
    guards are the per-row ones: a row someone overrode by hand is never
    touched, and (when the snapshot knows what the write set) a row that no
    longer holds that category belongs to a later change and stays put.

    The prior category's provenance was not snapshotted, so it reads as a
    rule (which is what a merchant-wide write always displaces).

    A row id repeated in the snapshot is applied in snapshot order, one
    pass per repetition, so the outcome and the count match restoring the
    entries one at a time."""
    passes: list[tuple[list[str], list[str | None]]] = []
    seen: dict[str, int] = {}
    for a in affected:
        k = seen.get(a["id"], 0)
        seen[a["id"]] = k + 1
        if k == len(passes):
            passes.append(([], []))
        passes[k][0].append(a["id"])
        passes[k][1].append(a["prev"])
    sql = ("UPDATE transactions AS t SET category_primary=u.prev, "
           "category_source=COALESCE(t.category_source, 'rule') "
           "FROM unnest(%s::text[], %s::text[]) AS u(id, prev) "
           "WHERE t.id=u.id AND t.category_override IS NULL"
           + (" AND t.category_primary=%s" if wrote is not None else ""))
    restored = 0
    for ids, prevs in passes:
        for at in range(0, len(ids), _UNDO_SLICE):
            restored += conn.execute(
                sql, (ids[at:at + _UNDO_SLICE], prevs[at:at + _UNDO_SLICE])
                + ((wrote,) if wrote is not None else ())).rowcount
    return restored


def _apply_undo(conn, undo, caps: bool) -> int:
    from ..engine import llm_categorize as _llm
    canons, affected, rules = _validate_undo(conn, undo, caps=caps)
    wrote = _undo_written(undo, caps=caps)
    if not canons:
        return 0
    restored = 0
    with conn.transaction():
        # identity before the rules and the rows, as set_merchant_category
        _lock_identity_first(conn)
        # The snapshot is client-held and has no expiry, so by the time
        # Undo is pressed someone else — another member, the other app, the
        # categorizer — may have moved on from this write. Undo reverses
        # THIS write only: a row that no longer holds the category it set,
        # and a merchant whose rule no longer says it, belong to the later
        # change and are left alone. Without the check a stale Undo would
        # wipe that later change wholesale.
        superseded: set[str] = set()
        if wrote is not None:
            for entry in canons:
                cur = conn.execute(
                    "SELECT category_primary FROM merchant_categories "
                    "WHERE merchant=%s AND source='user' FOR UPDATE",
                    (entry["canon"],)).fetchone()
                if not cur or cur["category_primary"] != wrote:
                    superseded.add(entry["canon"])
        restored += _restore_rows(conn, affected, wrote)
        canons = [c for c in canons if c["canon"] not in superseded]
        # The write snapshots EVERY user rule resolving to a touched canonical
        # (`rules`), so undo restores the exact prior rule set: wipe every
        # current user rule under each canonical, then re-insert the snapshot.
        # A rule the write CREATED is absent from the snapshot, so it stays
        # gone; overwritten/reset rules return to their prior category and
        # disabled state. Old payloads carry no `rules` → the legacy
        # canonical-only restore below still applies.
        if rules is not None:
            for entry in canons:
                conn.execute(
                    f"""DELETE FROM merchant_categories AS m
                        WHERE source='user' AND {_llm._RULE_CANON} = %s""",
                    (entry["canon"],))
            rule_canon = (_canonicals_of(conn, [r["merchant"] for r in rules])
                          if superseded else {})
            for r in rules:
                if superseded and rule_canon[r["merchant"]] in superseded:
                    continue
                p = r["prior"]
                conn.execute(
                    """INSERT INTO merchant_categories
                           (merchant, category_primary, source, disabled)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT (tenant_id, merchant) DO UPDATE SET
                           category_primary=EXCLUDED.category_primary,
                           source=EXCLUDED.source, classified_at=now(),
                           disabled=EXCLUDED.disabled""",
                    (r["merchant"], p["category_primary"], p["source"],
                     p["disabled"]))
            # No apply() here: the affected rows were already restored to their
            # exact prior categories above; re-running categorization would
            # re-clobber them from the just-restored (possibly un-applied)
            # rules. Restoring the rule table to its prior state is enough.
            return restored if wrote is not None else len(affected)
        for entry in canons:
            canon = entry["canon"]
            prior = entry["prior_rule"]
            if prior:
                # Restore `disabled` too: set_merchant_category re-enables the
                # rule (upsert_user_rule forces disabled=false), so an undo
                # that omits it would leave a previously-disabled rule live —
                # silently reversing the user's disable and re-clobbering the
                # categories on the next apply.
                conn.execute(
                    """INSERT INTO merchant_categories
                           (merchant, category_primary, source, disabled)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT (tenant_id, merchant) DO UPDATE SET
                           category_primary=EXCLUDED.category_primary,
                           source=EXCLUDED.source, classified_at=now(),
                           disabled=EXCLUDED.disabled""",
                    (canon, prior["category_primary"], prior["source"],
                     prior["disabled"]))
            else:
                conn.execute("DELETE FROM merchant_categories "
                             "WHERE merchant=%s AND source='user'", (canon,))
    return restored if wrote is not None else len(affected)


# A person's answer of "no category at all". manual_categories.category is
# NOT NULL, so the empty string is the only way to spell it — and it is the
# spelling the door already uses (POST .../category with an empty category IS
# the clear). What the marker buys is the row itself: an unstamped
# manual_categories row with bill_id NULL says "a person decided this",
# which is exactly the condition every automatic stamper skips. Without a
# row there is nothing to distinguish "the user cleared this" from "nobody
# ever categorized it", and the bill and store passes restamp the second one.
_CLEARED = ""


def clear_category(conn, txn_id: str) -> None:
    """Undo an override — the row falls back to the aggregator's native
    category.

    Undoing YOUR OWN pin is a true reset: the pin goes, the kind goes, and
    the automatic layers have the row back. Undoing an override an
    automatic layer wrote — a bill's stamp, an Amazon/Costco item match,
    or a store's "Unmatched" placeholder — cannot be, because that layer
    re-runs within the hour and writes the same override again. So there
    the reset is recorded as the person's own answer of "no category": the
    empty pin (`_CLEARED`, bill_id NULL) over a NULL override carrying
    their kind, which outranks every automatic writer. The row then reads
    as the aggregator's own category — read through the NULL override, so
    a later merchant rule still improves it, where an override frozen at
    today's primary would have hidden every improvement — and the reset
    stays reset.

    Clearing an already-cleared row is a no-op for the same reason:
    deleting the empty pin would hand the row straight back."""
    with conn.transaction():
        row = conn.execute(
            """SELECT m.transaction_id IS NOT NULL AS pinned, m.bill_id,
                      m.category AS pin, t.override_source
                 FROM transactions t
                 LEFT JOIN manual_categories m ON m.transaction_id = t.id
                WHERE t.id=%s""", (txn_id,)).fetchone()
        if row is None:
            return
        mine = row["pinned"] and not row["bill_id"]
        if mine and row["pin"] == _CLEARED:
            return
        _drop_store_parts(conn, txn_id)
        if not mine and (row["bill_id"]
                         or row["override_source"] not in (None, "user")):
            conn.execute(
                """INSERT INTO manual_categories (transaction_id, category,
                                                  set_at, bill_id)
                   VALUES (%s,%s,now(),NULL)
                   ON CONFLICT (tenant_id, transaction_id)
                   DO UPDATE SET category=EXCLUDED.category, set_at=now(),
                                 bill_id=NULL, link_made=FALSE,
                                 link_prior=NULL""",
                (txn_id, _CLEARED))
            conn.execute("UPDATE transactions SET category_override=NULL, "
                         "override_source='user' WHERE id=%s", (txn_id,))
            return
        conn.execute("DELETE FROM manual_categories WHERE transaction_id=%s",
                     (txn_id,))
        conn.execute("UPDATE transactions SET category_override=NULL, "
                     "override_source=NULL WHERE id=%s", (txn_id,))


# ---- reimbursement pairing: EXPLICIT only — the user picks the expense,
# then the reimbursing deposit; no pattern rules


# The one lock every write to reimbursement pairs takes. Keyed on the
# tenant because advisory locks ignore RLS; xact-scoped, so it only guards
# anything inside an explicit `conn.transaction()` block (these are
# autocommit connections — see budget.config_txn).
_REIMB_LOCK = ("SELECT pg_advisory_xact_lock(hashtext(COALESCE("
               "current_setting('app.tenant_id', true), '')), "
               "hashtext('reimbursement-link'))")

# A full link repays the charge with the WHOLE deposit, so the whole deposit
# leaves income. When the deposit is bigger than what it repays by more
# than rounding, the rest is money that really did come in — a paycheck
# that carried one expense back with it, or interest on a late repayment —
# and a full link would erase it. Such a deposit is linked as partial
# instead, and the rest stays income.
#
# Both sides get the same absolute allowance and nothing proportional: on a
# large check even a small fraction is hundreds of dollars, which a full
# pair would drop out of income (long side) or out of spend (short side)
# without a word. Only rounding may be waved through.
_FULL_LINK_SLACK_ABS = budget.REIMB_FULL_SLACK_ABS


def _pair_rows(conn, ids: list[str]) -> dict:
    """The live rows among `ids`, with what decides whether they may pair:
    the business they belong to (their own entity, else their account's)
    and whether their account is one the money math ignores — hidden, or
    the non-primary copy of an account reached through two connections."""
    shadows = links.shadow_ids(conn)
    return {r["id"]: r for r in conn.execute(
        """SELECT t.id, t.amount,
                  COALESCE(t.entity_id, a.entity_id)::text AS entity,
                  (a.user_removed_at IS NOT NULL
                   OR t.account_id = ANY(%s)) AS ignored
           FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
           WHERE t.id = ANY(%s) AND t.removed = 0""",
        (shadows, list(ids))).fetchall()}


def _pair_refusal(a: dict, b: dict) -> str | None:
    """Why two rows may not be a reimbursement pair, or None when they may.
    The same rules reimbursement_candidates lists by, enforced here because
    the list is only what the client was shown, not what it sends."""
    if (a["amount"] > 0) == (b["amount"] > 0):
        return ("pick one charge and one deposit — both rows flow the same "
                "direction")
    if a["ignored"] or b["ignored"]:
        return ("that transaction is in a hidden account or is the duplicate "
                "copy of a linked account — pair the visible copy instead")
    if a["entity"] != b["entity"]:
        return ("a household charge and a business's deposit (or the "
                "reverse) cannot repay each other — personal and business "
                "money stay separate")
    return None


def _deposit_fully_applied(conn, dep_id: str) -> bool:
    """Does the deposit count for nothing but repayments? True when its
    partial links add up to all of it, or — with a full pair on it — when
    what its links repay leaves no more of it over than rounding (the same
    allowance _link_locked grants when it makes one).

    A full pair alone is not enough: one check repaying two charges, one
    fully paired and one partly, still has the second charge's share to
    account for once that link is removed, and reading the check as a
    whole transfer then would drop that share from income."""
    row = conn.execute(
        """SELECT ABS(t.amount) AS amt,
                  EXISTS (SELECT 1 FROM reimbursements f
                          WHERE f.reimburse_id = t.id AND f.partial = 0) AS full,
                  COALESCE((SELECT SUM(e.amount) FROM reimbursements f
                            JOIN transactions e ON e.id = f.expense_id
                            WHERE f.reimburse_id = t.id AND f.partial = 0
                              AND e.removed = 0), 0) AS repaid,
                  COALESCE((SELECT SUM(p.amount) FROM reimbursements p
                            JOIN transactions pe ON pe.id = p.expense_id
                            WHERE p.reimburse_id = t.id AND p.partial = 1
                              AND pe.removed = 0), 0)
                      AS applied
           FROM transactions t WHERE t.id = %s""", (dep_id,)).fetchone()
    if row is None:
        return False
    amt, applied = float(row["amt"]), float(row["applied"])
    if not row["full"]:
        return applied >= amt - 0.005
    cover = float(row["repaid"]) + applied
    return round(amt - cover, 2) <= _FULL_LINK_SLACK_ABS


def _stamp_link_category(conn, txn_id: str, category: str) -> None:
    """Give one side of a link its pass-through category.

    The link writes a pin (bill_id NULL), so every automatic writer leaves
    it alone, marked link_made so unlink can tell it from a person's own
    answer: every person-facing writer clears the mark, so a category
    chosen after the link is theirs and survives an unlink. A person's pin
    the link replaces is kept in link_prior for unlink to put back; without
    it, unlinking a mistaken pair would silently lose that choice. A row
    that already carries this category as a person's pin is left as it is
    — a transfer set by hand before any link stays theirs — and a pin
    already link-made keeps what it remembered."""
    row = conn.execute(
        """SELECT t.category_override AS cur, m.category AS pin, m.bill_id,
                  m.link_made, m.link_prior,
                  m.transaction_id IS NOT NULL AS pinned
             FROM transactions t
             LEFT JOIN manual_categories m ON m.transaction_id = t.id
            WHERE t.id = %s""", (txn_id,)).fetchone()
    if row is None:
        return
    persons = bool(row["pinned"]) and not row["bill_id"] \
        and not row["link_made"]
    if persons and row["cur"] == category:
        return
    if row["pinned"] and row["link_made"] and row["cur"] == category:
        return
    if persons:
        prior = row["pin"]
    elif row["pinned"] and row["link_made"]:
        prior = row["link_prior"]
    else:
        prior = None
    # the same pin write as a person's single-row edit, then marked as
    # the link's own
    set_category(conn, txn_id, category)
    conn.execute("UPDATE manual_categories SET link_made=TRUE, "
                 "link_prior=%s WHERE transaction_id=%s", (prior, txn_id))


def classify_link_made_pins(conn, only_ids: list[str]) -> int:
    """Mark as link-made the transfer pins among `only_ids` that predate
    the mark (an older archive being restored): a transfer pin set at or
    after its row's first link on that side — the rule the migration that
    added the mark applied to live ledgers. Returns how many were marked.

    Always scoped to the pins the caller just wrote, never the whole
    household. A restore merges into a live ledger whose own pins already
    carry the mark exactly; re-deriving it from dates would re-flag a
    person's category chosen after linking (a hand pin is stamped at the
    moment it is set, so it is always dated after the link) and the next
    unlink would then delete it."""
    return conn.execute(
        """UPDATE manual_categories m SET link_made = TRUE
            WHERE m.transaction_id = ANY(%s)
              AND m.bill_id IS NULL AND NOT m.link_made
              AND m.category IN ('TRANSFER_OUT', 'TRANSFER_IN')
              AND EXISTS (
                  SELECT 1 FROM reimbursements r
                   WHERE r.tenant_id = m.tenant_id
                     AND CASE m.category
                           WHEN 'TRANSFER_OUT'
                               THEN r.expense_id = m.transaction_id
                           ELSE r.reimburse_id = m.transaction_id END)
              AND m.set_at >= (
                  SELECT MIN(r.created_at) FROM reimbursements r
                   WHERE r.tenant_id = m.tenant_id
                     AND (r.expense_id = m.transaction_id
                          OR r.reimburse_id = m.transaction_id))""",
        (list(only_ids),)).rowcount


def _release_link_category(conn, txn_id: str, category: str) -> None:
    """Undo what _stamp_link_category wrote, and nothing else: only a pin
    still marked link-made and still carrying the link's category is
    touched. It goes back to the person's own pin the link replaced when
    there was one, else it is removed and the row falls back to the
    automatic layers. A category anyone chose since the link — or a
    transfer set by hand before it — stays.

    The row is locked before the pin is read or written, the order every
    category writer keeps: a person's edit takes the row and then its pin,
    and an unlink rewriting the pin first deadlocked against it. The read
    is its own statement after the lock, so it sees what such an edit
    committed while this waited."""
    conn.execute("SELECT 1 FROM transactions WHERE id=%s FOR UPDATE",
                 (txn_id,))
    row = conn.execute(
        """SELECT t.category_override AS cur, m.link_made, m.link_prior,
                  m.bill_id
             FROM transactions t
             JOIN manual_categories m ON m.transaction_id = t.id
            WHERE t.id = %s""", (txn_id,)).fetchone()
    if (row is None or not row["link_made"] or row["bill_id"]
            or row["cur"] != category):
        return
    prior = row["link_prior"]
    if prior is None:
        clear_category(conn, txn_id)
        return
    conn.execute(
        "UPDATE manual_categories SET category=%s, set_at=now(), "
        "link_made=FALSE, link_prior=NULL WHERE transaction_id=%s",
        (prior, txn_id))
    # the empty pin is a person's "no category": the override reads NULL
    conn.execute("UPDATE transactions SET category_override=%s, "
                 "override_source='user' WHERE id=%s",
                 (prior if prior != _CLEARED else None, txn_id))


# What a full link that was turned into a partial one tells the person.
_DOWNGRADE_NOTE = ("Linked as partial: the deposit covers more than this "
                   "charge; the rest stays income")
_SHORT_DEPOSIT_NOTE = ("Linked as partial: what is left of the deposit "
                       "does not cover this whole charge; the rest stays "
                       "spend")
_ALREADY_REPAID_NOTE = ("Linked as partial: part of this charge was already "
                        "repaid by another deposit")


def link_reimbursement(conn, txn_id: str, other_id: str,
                       partial: bool = False) -> dict:
    """Pair an expense with the deposit that reimburses it. Direction is
    auto-oriented by sign (positive = money out = the expense).

    Only rows reimbursement_candidates could have offered may pair: one
    charge and one deposit, both in accounts the money math counts (not
    hidden, not the duplicate copy of a linked account), and both the
    household's or both the same business's. The client's list is not
    trusted to have enforced that.

    FULL pair: both sides get pass-through semantics — expense →
    TRANSFER_OUT, deposit → TRANSFER_IN — so spend/income math treat the
    pair as the user's own money moving. The whole deposit leaves income,
    so when the deposit is materially bigger than every charge it repays
    together, a full link would erase money that really came in; such a
    link is made PARTIAL instead and says so in `note`. That is the common
    case from a charge's own page — one insurance check covering several
    charges, linked one charge at a time — and it is also right: each
    charge nets to zero, and once the links use the whole check up, the
    check is a transfer. The other way round, a full pair must not claim
    more than the deposit has left or repay a charge other deposits
    already partly repaid: such a link records what really came back, as
    a partial link, and says so. Linking a pair that is already linked
    writes nothing and answers with `existing`.

    PARTIAL pair: only a fraction came back (co-pay + insurance check), or
    one expense rode back inside a bigger deposit. The expense KEEPS its
    category — spend math nets the received amount off the row
    (reporting.NET_AMOUNT) and the remainder stays real spend. The deposit
    keeps its category too, until its links account for all of it: only
    then is it TRANSFER_IN, because until then the part no charge claimed
    is still income, and a category is all-or-nothing. Several partial
    deposits can pair to one charge, and one deposit can split across
    several charges: each link records min(charge's remaining need,
    deposit's remaining balance), so link amounts never sum past either
    side (both caps are enforced below). The awaiting flag clears only once
    the received total covers the flag's expected value (or the whole
    charge when no expectation was recorded).

    Every link — full or partial — runs as ONE transaction under ONE
    per-tenant lock, so concurrent links serialize and a half-written pair
    is never visible.

    The partial caps below are check-then-act (read a SUM, compare,
    INSERT): two concurrent links sharing either side would each read the
    pre-insert total, both pass, and both insert — a deposit credited past
    its balance or a charge netted below zero, exactly what the caps exist
    to refuse.

    A single per-tenant lock covers both the full and the partial path.
    The full path needs the transaction too: its INSERT must not commit
    ahead of the category writes, or spend math could see a pair whose
    expense is still ordinary spend and count it twice. Per-row locks would
    impose a lock order that one new call site could turn into a deadlock;
    a tenant lock has no order to get wrong. Linking is a hand-driven
    action a household performs a few times a month, so serializing it
    costs nothing worth measuring.

    The explicit transaction block is load-bearing: these are autocommit
    connections (see budget.config_txn), so outside it an xact-scoped lock
    would release the instant the statement returned and guard nothing."""
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        rows = _pair_rows(conn, [txn_id, other_id])
        return _link_locked(conn, rows, txn_id, other_id, partial)


def _link_locked(conn, rows: dict, txn_id: str, other_id: str,
                 partial: bool, rooms: dict | None = None) -> dict:
    """One link, with the lock held and the request's rows already read
    (`rows` holds the anchor, this counterpart and, for a multi-select,
    every other counterpart in the same request).

    `rooms` is the request's memo of what each selected charge still
    needs. A deposit anchoring N charges weighs every one of them on every
    link, and reading each charge's room from the database each time is
    N² queries under the tenant lock. A charge's room can only change by
    being linked, and a charge linked in this request is left out of the
    weighing from then on, so the first reading holds for the request."""
    if txn_id not in rows or other_id not in rows or txn_id == other_id:
        return {"error": "transaction not found"}
    a, b = rows[txn_id], rows[other_id]
    refusal = _pair_refusal(a, b)
    if refusal:
        return {"error": refusal}
    expense = a if a["amount"] > 0 else b
    reimb = b if expense is a else a
    # The pair is already linked: a double-tap, a retry, a second device
    # or the same id twice in one request. Answer with what is there and
    # write nothing — re-running the full path would stamp both sides as
    # a full pair over a row that is really partial, and unlink would then
    # leave the charge's TRANSFER_OUT pin behind for good.
    have = conn.execute(
        "SELECT partial, amount FROM reimbursements "
        "WHERE expense_id = %s AND reimburse_id = %s",
        (expense["id"], reimb["id"])).fetchone()
    if have is not None:
        out = {"expense": expense["id"], "reimburse": reimb["id"],
               "existing": True}
        if have["partial"]:
            out["partial"] = True
            out["received"] = float(have["amount"] or 0)
        return out
    if partial:
        return _link_partial(conn, expense, reimb)
    # A deposit with nothing left, or a charge nothing is owed on, is
    # refused whatever the weighing below would say — skip it: a deposit
    # anchoring many charges is used up after the first few, and weighing
    # every later one against the whole request is the expensive part.
    if (_deposit_left(conn, reimb) <= 0.005
            or _charge_room(conn, expense)[0] <= 0.005):
        return _link_partial(conn, expense, reimb)
    # What the whole deposit would repay: the charges already fully paired
    # to it, this one, and — when the deposit is the anchor of a
    # multi-select — the other charges in the same request that may pair
    # with it. Partial links already drawn from it count too.
    # The other selected charges count only for what they still need: one
    # already repaid elsewhere will be refused or drawn down, so weighing
    # its whole amount would let this link pass as a full pair and erase
    # income the deposit never spent.
    covered = {expense["id"]}
    covered |= {r["expense_id"] for r in conn.execute(
        "SELECT expense_id FROM reimbursements "
        "WHERE reimburse_id = %s AND partial = 0",
        (reimb["id"],)).fetchall()}
    cover = float(conn.execute(
        """SELECT COALESCE(SUM(amount), 0) AS s FROM transactions
           WHERE id = ANY(%s) AND removed = 0""",
        (sorted(covered),)).fetchone()["s"])
    if reimb["id"] == txn_id:
        # A charge already partial-linked to this deposit is counted once,
        # through the partial sum below — adding its room too would weigh
        # the deposit against money it has already given.
        linked_here = {r["expense_id"] for r in conn.execute(
            "SELECT expense_id FROM reimbursements WHERE reimburse_id = %s",
            (reimb["id"],)).fetchall()}
        if rooms is None:
            rooms = {}
        for i, r in rows.items():
            if (i not in covered and i not in linked_here and r["amount"] > 0
                    and _pair_refusal(r, reimb) is None):
                if i not in rooms:
                    rooms[i] = max(_charge_room(conn, r)[0], 0.0)
                cover += rooms[i]
    cover = float(cover) + float(conn.execute(
        "SELECT COALESCE(SUM(amount),0) AS s FROM reimbursements "
        "WHERE reimburse_id = %s AND partial = 1 AND expense_id <> %s",
        (reimb["id"], expense["id"])).fetchone()["s"])
    dep_amt = abs(float(reimb["amount"]))
    # A full pair takes the whole charge out of spend, so it is only true
    # when what is left of the deposit can pay the whole charge, and the
    # charge has not already been partly repaid by other deposits.
    # Otherwise the link records what really came back, as a partial link
    # does, and says so; when either side has nothing left, _link_partial
    # refuses it the same way it refuses a partial request.
    room, got = _charge_room(conn, expense)
    dep_left = _deposit_left(conn, reimb)
    if got > 0.005 or round(room - dep_left, 2) > _FULL_LINK_SLACK_ABS:
        out = _link_partial(conn, expense, reimb)
        if "error" not in out:
            out["note"] = (_ALREADY_REPAID_NOTE if got > 0.005
                           else _SHORT_DEPOSIT_NOTE)
        return out
    if round(dep_amt - cover, 2) > _FULL_LINK_SLACK_ABS:
        out = _link_partial(conn, expense, reimb)
        if "error" not in out:
            out["note"] = _DOWNGRADE_NOTE
        return out
    made = conn.execute(
        "INSERT INTO reimbursements (expense_id, reimburse_id) "
        "VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING expense_id",
        (expense["id"], reimb["id"])).fetchone()
    if made is None:
        # nothing was written, so there is nothing to stamp
        return {"expense": expense["id"], "reimburse": reimb["id"],
                "existing": True}
    _stamp_link_category(conn, expense["id"], "TRANSFER_OUT")
    _stamp_link_category(conn, reimb["id"], "TRANSFER_IN")
    # a matched charge is no longer awaiting — clear any flags
    conn.execute("DELETE FROM reimburse_flags WHERE txn_id IN (%s,%s)",
                 (expense["id"], reimb["id"]))
    return {"expense": expense["id"], "reimburse": reimb["id"]}


def _charge_room(conn, expense: dict) -> tuple[float, float]:
    """(what of the charge is still unrepaid, what partial links already
    brought back). A partial pair nets the received money off the charge,
    so over-linking deposits would drive the row NEGATIVE — spend
    understated, a false UNDER BUDGET. Cumulative received may not exceed
    the charge. (reporting/budget also floor the net at 0.)"""
    # A full pair repays the charge with its whole deposit, so a charge
    # fully paired to a deposit at least its size has no room for a second
    # one — otherwise that deposit's whole amount would leave income for a
    # charge nothing is owed on. A full pair on a smaller deposit (made
    # before short deposits were linked as partial) repaid only that
    # deposit, and the rest of the charge is still owed.
    # A full pair within the dollar allowance repaid the whole charge; only
    # an older pair on a clearly smaller deposit leaves the rest owed.
    # The charge's amount is read from the row passed in, not the table:
    # a recheck weighs the amount a pending row is about to post at.
    row = conn.execute(
        f"""SELECT {budget.REIMB_RECEIVED} AS got
              FROM (SELECT %s::text AS id,
                           %s::double precision AS amount) t""",
        (expense["id"], float(expense["amount"]))).fetchone()
    got = float(row["got"])
    return round(float(expense["amount"]) - got, 2), got


def _anchor_room(conn, row: dict) -> tuple[float, float]:
    """(what a row still has to be matched for, what already came back to
    it): a charge's unrepaid rest (_charge_room), a deposit's unclaimed
    rest (_deposit_left). The awaiting list and the candidates door state
    the same figure (`left_amount`, never below 0)."""
    if row["amount"] > 0:
        return _charge_room(conn, row)
    return _deposit_left(conn, row), 0.0


def reimb_left(conn, row: dict) -> float:
    """What a row still has to be matched for, never below 0 — the
    `left_amount` the matcher counts a selection against."""
    return round(max(_anchor_room(conn, row)[0], 0.0), 2)


def _deposit_left(conn, reimb: dict) -> float:
    """What of the deposit no link has claimed yet.

    Without this cap one $100 deposit partial-linked to N different $100
    charges would record the FULL deposit N times, netting them ALL to $0
    (true economics: $100 out). What the deposit already repays can never
    exceed abs(deposit.amount), and that is its partial links AND the
    charges fully paired to it: a full pair spends the deposit on the
    whole charge, so a $1,000 deposit fully paired to a $980 charge has
    $20 left to give, not $1,000."""
    left = conn.execute(
        f"""SELECT {_DEPOSIT_LEFT} AS left_amount
              FROM (SELECT %s::text AS id,
                           %s::double precision AS amount) t""",
        (reimb["id"], round(abs(float(reimb["amount"])), 2))).fetchone()
    return round(float(left["left_amount"]), 2)


# What of a deposit (`t` = its transactions alias) no link has claimed:
# its face value less its partial links and the charges fully paired to it.
# A link to a charge that has left the ledger (the feed withdrew it) claims
# nothing, as in NET_AMOUNT.
# _deposit_left and the matcher's list read the same expression.
_DEPOSIT_LEFT = """(ABS(t.amount)
    - COALESCE((SELECT SUM(pl.amount) FROM reimbursements pl
                JOIN transactions pe ON pe.id = pl.expense_id
                WHERE pl.reimburse_id = t.id AND pl.partial = 1
                  AND pe.removed = 0), 0)
    - COALESCE((SELECT SUM(e.amount) FROM reimbursements fl
                JOIN transactions e ON e.id = fl.expense_id
                WHERE fl.reimburse_id = t.id AND fl.partial = 0
                  AND e.removed = 0), 0))"""


def _link_partial(conn, expense: dict, reimb: dict) -> dict:
    """The partial half of _link_locked (lock held)."""
    dep_amt = round(abs(reimb["amount"]), 2)
    room, got = _charge_room(conn, expense)
    if room <= 0.005:
        return {"error": (
            f"that charge is already fully reimbursed — "
            f"${float(got):,.2f} of ${float(expense['amount']):,.2f} "
            f"already came back")}
    dep_left = _deposit_left(conn, reimb)
    if dep_left <= 0.005:
        return {"error": (
            f"that deposit is already fully applied — all "
            f"${dep_amt:,.2f} of it reimburses other charges")}
    received = round(min(room, dep_left), 2)
    conn.execute(
        "INSERT INTO reimbursements (expense_id, reimburse_id, "
        "partial, amount) VALUES (%s,%s,1,%s) ON CONFLICT DO NOTHING",
        (expense["id"], reimb["id"], received))
    if _deposit_fully_applied(conn, reimb["id"]):
        _stamp_link_category(conn, reimb["id"], "TRANSFER_IN")
    conn.execute("DELETE FROM reimburse_flags WHERE txn_id=%s",
                 (reimb["id"],))
    # the charge stays awaiting until enough came back — "enough" never
    # more than the charge, since no link can bring back more than that
    flag = conn.execute(
        "SELECT expected FROM reimburse_flags WHERE txn_id=%s",
        (expense["id"],)).fetchone()
    if flag is not None:
        room, total = _charge_room(conn, expense)
        charge = abs(float(expense["amount"]))
        target = min(float(flag["expected"] or charge), charge)
        if room <= 0.005 or total >= target - 0.005:
            conn.execute("DELETE FROM reimburse_flags WHERE txn_id=%s",
                         (expense["id"],))
    return {"expense": expense["id"], "reimburse": reimb["id"],
            "partial": True, "received": received}


def link_reimbursements(conn, txn_id: str, other_ids: list[str],
                        partial: bool = False) -> dict:
    """Link several counterparts to one anchor in one shot — one check often
    covers many charges. Failures are reported in `errors`, not fatal.

    The whole request runs under one lock and reads its rows once, so a
    deposit anchoring several charges is weighed against all of them
    rather than against the first alone. A full link made partial because
    the deposit is bigger than what it repays is not a failure: it is
    counted in `linked`, and in `partial`, and explained in `notes`.
    `partial` (how many of the links are partial) and `notes` are present
    only when non-empty."""
    linked, errors, notes, n_partial = 0, [], [], 0
    with conn.transaction():
        from ..sync.reanchor import hold_pairing_lock_for_request
        hold_pairing_lock_for_request(conn)
        # a hold that settled since the list was read is linked as the
        # posted row it became, on either side; resolved under the lock
        # the settlement holds, so none retires in between
        live = live_edit_ids(conn, [txn_id, *other_ids])
        txn_id = live.get(txn_id, txn_id)
        # the same id twice is one link, not a second request for it
        other_ids = list(dict.fromkeys(live.get(i, i) for i in other_ids))
        rows = _pair_rows(conn, [txn_id, *other_ids])
        rooms: dict = {}
        for oid in other_ids:
            r = _link_locked(conn, rows, txn_id, oid, partial, rooms)
            if "error" in r:
                errors.append(r["error"])
                continue
            if r.get("existing"):
                continue
            linked += 1
            if r.get("partial"):
                n_partial += 1
            if r.get("note") and r["note"] not in notes:
                notes.append(r["note"])
    out = {"linked": linked, "errors": errors}
    if n_partial:
        out["partial"] = n_partial
    if notes:
        out["notes"] = notes
    return out


class _Undo(Exception):
    """Raised to roll a selection's trial link back."""


def _cents(x: float) -> str:
    return f"${x:,.2f}"


def reimbursement_selection(conn, txn_id: str, other_ids: list[str],
                            partial: bool = False) -> dict:
    """The matcher's line beside Pair: what linking these rows to the
    anchor would do, stated by the link rule itself. The link is made in
    a transaction that is rolled back, so the figures are those Pair
    would produce — the order the ids are sent, the dollar slack, a full
    link the server makes partial — and nothing is linked by asking.

    `selected` is what the ticked rows have left to give before the link,
    `need` what the anchor still needs (its face value once nothing is
    owed), and `line` the sentence both clients print as sent."""
    out: dict = {}
    try:
        with conn.transaction():
            from ..sync.reanchor import hold_pairing_lock_for_request
            hold_pairing_lock_for_request(conn)
            live = live_edit_ids(conn, [txn_id, *other_ids])
            txn_id = live.get(txn_id, txn_id)
            ids = [i for i in dict.fromkeys(live.get(i, i) for i in other_ids)
                   if i != txn_id]
            rows = _pair_rows(conn, [txn_id, *ids])
            anchor = rows.get(txn_id)
            if anchor is None:
                raise _Undo
            others = [rows[i] for i in ids if i in rows]
            left0 = reimb_left(conn, anchor)
            got0 = _anchor_room(conn, anchor)[1]
            sel = round(sum(reimb_left(conn, r) for r in others), 2)
            need = left0 if left0 > 0.005 else round(abs(float(anchor["amount"])), 2)
            res = link_reimbursements(conn, txn_id, ids, partial=partial)
            left1 = reimb_left(conn, anchor)
            rest = round(sum(reimb_left(conn, r) for r in others), 2)
            out = {"selected": sel, "need": need, "anchor_left": left1,
                   "others_left": rest, "linked": res["linked"],
                   "full": res["linked"] == 1 and not res.get("partial"),
                   "got": got0}
            raise _Undo
    except _Undo:
        pass
    if not out:
        return {}
    sel, need = out["selected"], out["need"]
    head = f"selected {_cents(sel)} of {_cents(need)}"
    charge = float(anchor["amount"]) > 0
    if charge and out["got"] > 0.005:
        head += " still owed"
    parts: list[str] = []
    if charge:
        owed, extra = out["anchor_left"], out["others_left"]
        gap = round(need - sel, 2)
        if (len(others) == 1 and out["full"] and owed < 0.005
                and gap >= 0.005):
            parts.append(f"{_cents(gap)} short, close enough: the whole "
                         "charge counts as repaid")
        else:
            if extra >= 0.005:
                parts.append(f"{_cents(extra)} over the charge; the rest "
                             "stays income")
            if owed >= 0.005:
                parts.append(f"{_cents(owed)} stays as spend")
    else:
        income, spend = out["anchor_left"], out["others_left"]
        if income >= 0.005:
            parts.append(f"{_cents(income)} of this deposit stays income")
        if spend >= 0.005:
            parts.append(f"{_cents(spend)} of those charges stays as spend")
    line = head + " — " + ("; ".join(parts) if parts else "exact ✓")
    return {"selected": sel, "need": need, "line": line}


def unlink_reimbursement(conn, expense_id: str, reimburse_id: str) -> bool:
    """Remove a pair; each side falls back to the native category unless
    another pair still references it. A partial pair never touched the
    expense's category, so only the deposit side falls back — and a
    deposit whose remaining links no longer account for all of it lets go
    of TRANSFER_IN, because the unclaimed part is income again. Its other
    full pairs then become the partial links they now are (_recheck_pairs):
    a full pair spends the whole deposit, so left full on a deposit that is
    income again it would count the charge's share twice — once repaid,
    once as income.

    Only what a link wrote is undone (_release_link_category): a transfer
    the person set by hand before linking stays a transfer.

    True when a pair was removed; False when there was none — a second
    tap, another device or a retry — so the caller does not report an
    unlink that did not happen.

    The same per-tenant lock as link_reimbursement, inside one
    transaction: the DELETE, the "is anything still paired" read and the
    category fallback are one step. Run as separate statements, a link
    committing between the read and the fallback would have the TRANSFER_IN
    it just wrote wiped by this unlink."""
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        return _unlink_locked(conn, expense_id, reimburse_id)


def _unlink_locked(conn, expense_id: str, reimburse_id: str) -> bool:
    """unlink_reimbursement with the lock held."""
    row = conn.execute(
        "DELETE FROM reimbursements WHERE expense_id=%s AND reimburse_id=%s "
        "RETURNING partial, created_at",
        (expense_id, reimburse_id)).fetchone()
    if row is None:
        return False
    was_partial = bool(row["partial"])
    # the charge left spend only through a FULL pair; partial receipts
    # still on it are netted off its own category, which it gets back
    if not was_partial:
        still = conn.execute(
            "SELECT 1 FROM reimbursements WHERE expense_id=%s "
            "AND partial=0 LIMIT 1", (expense_id,)).fetchone()
        if still is None:
            _release_link_category(conn, expense_id, "TRANSFER_OUT")
    _recheck_pairs(conn, [expense_id, reimburse_id])
    return True


def _full_to_partial(conn, expense_id: str, reimburse_id: str) -> None:
    """Turn one full pair into the partial link that records what the
    deposit really repays of the charge now, and give the charge back its
    own category when no other full pair still takes it out of spend.
    Lock held. A pair with nothing left to record is removed."""
    have = conn.execute(
        "UPDATE reimbursements SET partial = 1, amount = 0 "
        "WHERE expense_id = %s AND reimburse_id = %s AND partial = 0 "
        "RETURNING created_at", (expense_id, reimburse_id)).fetchone()
    if have is None:
        return
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, amount FROM transactions WHERE id = ANY(%s)",
        ([expense_id, reimburse_id],)).fetchall()}
    got = 0.0
    if expense_id in rows and reimburse_id in rows:
        room, _ = _charge_room(conn, rows[expense_id])
        got = round(min(room, _deposit_left(conn, rows[reimburse_id])), 2)
    if got > 0.005:
        conn.execute(
            "UPDATE reimbursements SET amount = %s "
            "WHERE expense_id = %s AND reimburse_id = %s",
            (got, expense_id, reimburse_id))
    else:
        conn.execute(
            "DELETE FROM reimbursements "
            "WHERE expense_id = %s AND reimburse_id = %s",
            (expense_id, reimburse_id))
    if conn.execute("SELECT 1 FROM reimbursements WHERE expense_id = %s "
                    "AND partial = 0 LIMIT 1", (expense_id,)).fetchone() is None:
        _release_link_category(conn, expense_id, "TRANSFER_OUT")


def _shrink_partials(conn, col: str, txn_id: str, over: float) -> list:
    """Take `over` back out of the newest partial links on one side of
    them (`col` is expense_id or reimburse_id). Lock held. Returns each
    link cut as (expense_id, reimburse_id, what it keeps), 0 for a link
    removed.

    Only a link whose other side is still on the ledger is cut: a link to
    a row the feed withdrew claims nothing (budget.REIMB_RECEIVED,
    _DEPOSIT_LEFT), so cutting it would leave `over` where it was."""
    other = "reimburse_id" if col == "expense_id" else "expense_id"
    cut_links = []
    for p in conn.execute(
            f"SELECT r.expense_id, r.reimburse_id, r.amount "
            f"FROM reimbursements r JOIN transactions o "
            f"ON o.id = r.{other} AND o.removed = 0 "
            f"WHERE r.{col} = %s AND r.partial = 1 "
            f"ORDER BY r.created_at DESC, r.expense_id DESC, "
            f"r.reimburse_id DESC",
            (txn_id,)).fetchall():
        if over <= 0.005:
            break
        cut = min(over, float(p["amount"] or 0))
        left = round(float(p["amount"] or 0) - cut, 2)
        if left > 0.005:
            conn.execute("UPDATE reimbursements SET amount = %s "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (left, p["expense_id"], p["reimburse_id"]))
        else:
            conn.execute("DELETE FROM reimbursements "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (p["expense_id"], p["reimburse_id"]))
        cut_links.append((p["expense_id"], p["reimburse_id"],
                          left if left > 0.005 else 0.0))
        over = round(over - cut, 2)
    return cut_links


def trim_partial_links_to_charges(conn, charge_ids) -> list:
    """trim_partial_links over these charges alone: no deposit's own limit
    is weighed."""
    return trim_partial_links(conn, charge_ids, ())


def trim_restored_links(conn, restored) -> list:
    """trim_partial_links over the charges and deposits the restored links
    `restored` ((expense_id, reimburse_id) pairs) name, with every link the
    household already held weighed before any restored one: a restored
    link takes only the room the household's own links leave, so a link
    the person made since the export is never cut or removed for an older
    one the archive brings back."""
    restored = set(restored)
    return _trim_links(conn, {e for e, _r in restored},
                       {r for _e, r in restored}, restored)


def trim_partial_links(conn, charge_ids, deposit_ids) -> list:
    """Cut the partial links on these charges and deposits back to the
    limits the link door keeps: what came back against a charge never past
    what it cost (_charge_room, budget.REIMB_RECEIVED: partial links plus
    full pairs), what a deposit's links claim never past what it brought in
    (_deposit_left: partial links plus the charges fully paired to it).
    Returns each link cut as (expense_id, reimburse_id, what it keeps), 0
    for a link removed. Lock held (a restore holds it for its whole
    transaction).

    Every partial link counted on a named charge or deposit is weighed in
    one pass, oldest first (created_at, then the ids): it keeps what it
    carries, or less where its charge's or its deposit's room has run out,
    and a link left with nothing is removed. On one side alone that is the
    excess cut newest first, as _shrink_partials cuts; across both, one
    pass is what lets a second run over the same links change nothing (a
    link removed for room an older link later gave back would otherwise
    come back next time). A link counts on a charge only while its deposit
    is on the ledger, and on a deposit only while its charge is, as the
    limits read them; one that counts nowhere named is not touched. A full
    pair is never touched. The part of a link a cut frees is spend again on
    its charge and income again on its deposit (NET_AMOUNT, INCOME_NET). A
    charge or deposit with no amount (an archive row restored at 0 for want
    of one) is left alone: its links wait for the amount the person puts
    back, as repair_pairs leaves them. See specs/restore-landers.md,
    "Payback past a charge"."""
    return _trim_links(conn, charge_ids, deposit_ids, frozenset())


def _trim_links(conn, charge_ids, deposit_ids, restored) -> list:
    """trim_partial_links, the links in `restored` weighed after every
    other (oldest first within each set)."""
    charges = sorted({i for i in charge_ids if i})
    deposits = sorted({i for i in deposit_ids if i})
    if not charges and not deposits:
        return []
    amounts = {r["id"]: abs(float(r["amount"])) for r in conn.execute(
        "SELECT id, amount FROM transactions WHERE id = ANY(%s) "
        "AND ABS(amount) > 0.005", (charges + deposits,)).fetchall()}
    charges = [c for c in charges if c in amounts]
    deposits = [d for d in deposits if d in amounts]
    if not charges and not deposits:
        return []
    links = conn.execute(
        """SELECT r.expense_id, r.reimburse_id, r.amount,
                  (r.expense_id = ANY(%(c)s) AND d.removed = 0) AS on_charge,
                  (r.reimburse_id = ANY(%(d)s) AND e.removed = 0)
                      AS on_deposit
             FROM reimbursements r
             JOIN transactions e ON e.id = r.expense_id
             JOIN transactions d ON d.id = r.reimburse_id
            WHERE r.partial = 1
              AND ((r.expense_id = ANY(%(c)s) AND d.removed = 0)
                   OR (r.reimburse_id = ANY(%(d)s) AND e.removed = 0))
            ORDER BY r.created_at, r.expense_id, r.reimburse_id""",
        {"c": charges, "d": deposits}).fetchall()
    if not links:
        return []
    # a link already held outranks a restored one (a stable sort keeps
    # oldest first within each)
    links.sort(key=lambda l: (l["expense_id"], l["reimburse_id"]) in restored)
    # the room each side leaves the links weighed here: the limits read
    # with those links set to nothing (the one definition of each limit),
    # then given back their amounts below
    keys = ([l["expense_id"] for l in links], [l["reimburse_id"] for l in links])
    conn.execute(
        "UPDATE reimbursements r SET amount = 0 FROM unnest(%s::text[], "
        "%s::text[]) AS k(e, d) WHERE r.expense_id = k.e "
        "AND r.reimburse_id = k.d", keys)
    room = {}
    for c in charges:
        room[("c", c)] = _charge_room(conn, {"id": c, "amount": amounts[c]})[0]
    for d in deposits:
        room[("d", d)] = _deposit_left(conn, {"id": d, "amount": amounts[d]})
    cut_links: list = []
    for l in links:
        have = round(float(l["amount"] or 0), 2)
        sides = ([("c", l["expense_id"])] if l["on_charge"] else []) + (
            [("d", l["reimburse_id"])] if l["on_deposit"] else [])
        if have <= 0.005:
            # a link recording nothing claims no room and is left as it was
            conn.execute("UPDATE reimbursements SET amount = %s "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (l["amount"], l["expense_id"], l["reimburse_id"]))
            continue
        keep = have
        for side in sides:
            if keep > room[side] + 0.005:
                keep = max(round(room[side], 2), 0.0)
        for side in sides:
            room[side] = round(room[side] - keep, 2)
        if keep > 0.005:
            conn.execute("UPDATE reimbursements SET amount = %s "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (keep if keep != have else l["amount"],
                          l["expense_id"], l["reimburse_id"]))
        else:
            conn.execute("DELETE FROM reimbursements "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (l["expense_id"], l["reimburse_id"]))
        if keep != have:
            cut_links.append((l["expense_id"], l["reimburse_id"],
                              keep if keep > 0.005 else 0.0))
    return cut_links


def _recheck_pairs(conn, txn_ids: list[str]) -> None:
    """Bring the pairs on these rows back in line with what the rows and
    their other links now say. Lock held.

    A link's full-or-partial choice and a partial link's amount were made
    from the amounts and links there were at the time. When one of those
    changes — a pending charge posts with a tip, a pending deposit posts
    for less, another link on the same deposit is removed — a pair left as
    it was can repay more than a side has, or keep a whole deposit out of
    income for charges that no longer use it up. So: a full pair whose
    deposit can no longer pay the whole charge becomes partial; partial
    links never add up past either side; and a deposit its links no longer
    use up turns its full pairs partial and lets go of the TRANSFER_IN its
    links wrote."""
    ids = list(dict.fromkeys(i for i in txn_ids if i))
    if not ids:
        return
    pairs = conn.execute(
        "SELECT expense_id, reimburse_id, partial FROM reimbursements "
        "WHERE expense_id = ANY(%s) OR reimburse_id = ANY(%s) "
        "ORDER BY created_at DESC", (ids, ids)).fetchall()
    amounts = {r["id"]: float(r["amount"]) for r in conn.execute(
        "SELECT id, amount FROM transactions WHERE id = ANY(%s)",
        (sorted(set(ids) | {p["expense_id"] for p in pairs}
                | {p["reimburse_id"] for p in pairs}),)).fetchall()}
    charges = [i for i in dict.fromkeys(
        [p["expense_id"] for p in pairs] + ids) if amounts.get(i, 0) > 0]
    deposits = [i for i in dict.fromkeys(
        [p["reimburse_id"] for p in pairs] + ids) if amounts.get(i, 0) < 0]
    # a full pair is only true while the deposit can pay the whole charge
    for p in pairs:
        if p["partial"]:
            continue
        e, dep = p["expense_id"], p["reimburse_id"]
        if e not in amounts or dep not in amounts:
            continue
        conn.execute("UPDATE reimbursements SET partial = 1, amount = 0 "
                     "WHERE expense_id = %s AND reimburse_id = %s",
                     (e, dep))
        room, got = _charge_room(conn, {"id": e, "amount": amounts[e]})
        left = _deposit_left(conn, {"id": dep, "amount": amounts[dep]})
        conn.execute("UPDATE reimbursements SET partial = 0, amount = NULL "
                     "WHERE expense_id = %s AND reimburse_id = %s",
                     (e, dep))
        if got > 0.005 or round(room - left, 2) > _FULL_LINK_SLACK_ABS:
            _full_to_partial(conn, e, dep)
    # partial links never repay more than a side has
    for c in charges:
        room, _ = _charge_room(conn, {"id": c, "amount": amounts[c]})
        if room < -0.005:
            _shrink_partials(conn, "expense_id", c, -room)
    for dep in deposits:
        left = _deposit_left(conn, {"id": dep, "amount": amounts[dep]})
        if left < -0.005:
            _shrink_partials(conn, "reimburse_id", dep, -left)
    # a deposit its links no longer use up is income again in the rest
    for dep in deposits:
        if _deposit_fully_applied(conn, dep):
            continue
        for f in conn.execute(
                "SELECT expense_id FROM reimbursements "
                "WHERE reimburse_id = %s AND partial = 0 "
                "ORDER BY created_at", (dep,)).fetchall():
            _full_to_partial(conn, f["expense_id"], dep)
        _release_link_category(conn, dep, "TRANSFER_IN")


def recheck_pairs(conn, txn_ids: list[str]) -> None:
    """_recheck_pairs under the pairing lock, for writers outside this
    module that change a paired row's amount (the pending→posted carry)."""
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        _recheck_pairs(conn, txn_ids)


def detach_pairs(conn, txn_ids: list[str]) -> int:
    """Remove every pair naming one of these rows the way unlink does, so
    the surviving side lets go of the transfer category its link wrote.
    For writers about to hard-delete rows: the pairs would go by cascade
    anyway, but a cascade cannot release the counterpart's TRANSFER_IN or
    TRANSFER_OUT pin, and that row would then read as a transfer — out of
    income or spend — for a pair that no longer exists. Returns how many
    pairs were removed."""
    ids = [i for i in dict.fromkeys(txn_ids) if i]
    if not ids:
        return 0
    n = 0
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        for p in conn.execute(
                "SELECT expense_id, reimburse_id FROM reimbursements "
                "WHERE expense_id = ANY(%s) OR reimburse_id = ANY(%s)",
                (ids, ids)).fetchall():
            n += _unlink_locked(conn, p["expense_id"], p["reimburse_id"])
    return n


# A row the bank feed withdrew (sync.base.mark_removed stamps it). `t` is
# the transactions alias.
_FEED_WITHDRAWN = (f"(t.removed <> 0 AND t.raw IS NOT NULL"
                   f" AND jsonb_typeof(t.raw) = 'object'"
                   f" AND t.raw ? '{budget.FEED_REMOVED_KEY}')")


def settle_pairs(conn, txn_ids: list[str], *,
                 returning: bool = False) -> None:
    """Make the stored links on these rows say what counts now
    (specs/counted-figures.md, "A withdrawn deposit repays nothing"), under
    the pairing lock. The one writer that holds links and the transfer
    stamps to the readers' rule: a link repays only while both its rows
    are on the ledger.

    * A full pair on a deposit the feed withdrew becomes the partial link
      that records what it repaid, and the charge lets go of the transfer
      stamp the pair wrote: a partial link on a withdrawn row claims
      nothing, so the charge is spend again at once, while the link stays
      where a re-numbered twin or the same id reported again can pick it
      up — and repays the same money again when one does, with the
      charge's own category, which needs no stamp put back.
    * `returning`: these rows have just come back to the ledger (the feed
      reported them again, or a twin took their links). Their own links
      take only the room the other side has left: what repaid the charge,
      or drew on the deposit, while they were gone keeps its claim.
    * Then every pair on the rows is brought back in line with both sides
      (_recheck_pairs): no side repaid or claimed past its amount, the
      newest link giving way."""
    ids = [i for i in dict.fromkeys(txn_ids or []) if i]
    if not ids:
        return
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        _settle_pairs_locked(conn, ids, returning=returning)


def _settle_pairs_locked(conn, ids: list[str], *, returning: bool,
                         only: set | None = None) -> None:
    """settle_pairs with the lock held; `only` limits the returning links
    to these (expense, deposit) pairs — the ones a carry just moved."""
    for p in conn.execute(
            f"""SELECT r.expense_id, r.reimburse_id FROM reimbursements r
                  JOIN transactions t ON t.id = r.reimburse_id
                  JOIN transactions e ON e.id = r.expense_id
                       AND e.removed = 0
                 WHERE r.partial = 0 AND {_FEED_WITHDRAWN}
                   AND (r.expense_id = ANY(%s) OR r.reimburse_id = ANY(%s))
                 ORDER BY r.created_at""", (ids, ids)).fetchall():
        _full_to_partial(conn, p["expense_id"], p["reimburse_id"])
    if returning:
        _yield_returning(conn, ids, only)
    _recheck_pairs(conn, ids)


def _yield_returning(conn, ids: list[str], only: set | None = None) -> None:
    """Cut the partial links of rows back on the ledger (or, given `only`,
    those links) to the room their counterparts have left. Lock held."""
    live = {r["id"]: r for r in conn.execute(
        "SELECT id, amount FROM transactions WHERE id = ANY(%s) "
        "AND removed = 0", (ids,)).fetchall()}
    if not live:
        return
    back = sorted(live)
    for p in conn.execute(
            "SELECT r.expense_id, r.reimburse_id, r.amount, t.amount AS other"
            "  FROM reimbursements r JOIN transactions t"
            "    ON t.id = CASE WHEN r.reimburse_id = ANY(%s)"
            "                   THEN r.expense_id ELSE r.reimburse_id END"
            "   AND t.removed = 0"
            " WHERE r.partial = 1"
            "   AND (r.expense_id = ANY(%s) OR r.reimburse_id = ANY(%s))"
            " ORDER BY r.created_at DESC, r.expense_id, r.reimburse_id",
            (back, back, back)).fetchall():
        e, dep = p["expense_id"], p["reimburse_id"]
        if only is not None and (e, dep) not in only:
            continue
        if dep in live:
            room, _ = _charge_room(conn, {"id": e, "amount": p["other"]})
        else:
            room = _deposit_left(conn, {"id": dep, "amount": p["other"]})
        over = round(-room, 2)
        if over <= 0.005:
            continue
        left = round(float(p["amount"] or 0) - over, 2)
        if left > 0.005:
            conn.execute("UPDATE reimbursements SET amount = %s "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (left, e, dep))
        else:
            conn.execute("DELETE FROM reimbursements "
                         "WHERE expense_id = %s AND reimburse_id = %s",
                         (e, dep))


def returning_paired(conn, txn_ids: list[str]) -> list[str]:
    """The rows among `txn_ids` that are off the ledger and carry a link:
    read before a write that may bring them back, for settle_pairs to be
    given the ones that came back."""
    ids = [i for i in dict.fromkeys(txn_ids or []) if i]
    if not ids:
        return []
    return [r["id"] for r in conn.execute(
        """SELECT t.id FROM transactions t
            WHERE t.id = ANY(%s) AND t.removed <> 0
              AND EXISTS (SELECT 1 FROM reimbursements r
                           WHERE r.expense_id = t.id
                              OR r.reimburse_id = t.id)""",
        (ids,)).fetchall()]


def repair_pairs(conn) -> dict:
    """settle_pairs over every row of the household whose stored links
    disagree with what counts: a full pair still on a deposit the feed
    withdrew, and a live charge repaid, or a live deposit claimed, past its
    amount (a deposit the feed reported again before settle_pairs ran on
    it). Idempotent: a household in order is two reads. Run by the nightly
    sweep and after a restore, so closed months written before the rule,
    and an archive written then, end in the state a live ledger reaches.
    Here nothing says which link came back last, so the newest gives way.
    Returns {"stamps_released", "rows_rechecked"}: the full pairs turned
    partial and the over-repaid rows put back in line."""
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        full = [r["reimburse_id"] for r in conn.execute(
            f"""SELECT DISTINCT r.reimburse_id FROM reimbursements r
                  JOIN transactions t ON t.id = r.reimburse_id
                  JOIN transactions e ON e.id = r.expense_id
                       AND e.removed = 0
                 WHERE r.partial = 0 AND {_FEED_WITHDRAWN}
                 ORDER BY 1""").fetchall()]
        n_full = 0
        if full:
            n_full = conn.execute(
                "SELECT COUNT(*) AS n FROM reimbursements r "
                "JOIN transactions e ON e.id = r.expense_id "
                "AND e.removed = 0 WHERE r.partial = 0 "
                "AND r.reimburse_id = ANY(%s)", (full,)).fetchone()["n"]
            _settle_pairs_locked(conn, full, returning=False)
        over = [r["id"] for r in conn.execute(
            f"""SELECT t.id FROM transactions t
                 WHERE t.removed = 0 AND t.amount > 0
                   AND EXISTS (SELECT 1 FROM reimbursements x
                                WHERE x.expense_id = t.id)
                   AND {budget.REIMB_RECEIVED} > t.amount + 0.005
                UNION
                SELECT t.id FROM transactions t
                 WHERE t.removed = 0 AND t.amount < 0
                   AND EXISTS (SELECT 1 FROM reimbursements x
                                WHERE x.reimburse_id = t.id)
                   AND {_DEPOSIT_LEFT} < -0.005
                 ORDER BY 1""").fetchall()]
        if over:
            _recheck_pairs(conn, over)
    return {"stamps_released": int(n_full), "rows_rechecked": len(over)}


# What a flag on a charge nothing is owed on answers.
_ALREADY_REPAID_FLAG = ("that charge is already reimbursed — unlink its "
                        "match first to wait on it again")
NO_SUCH_FLAG_TXN = "transaction not found"


def flag_reimbursement(conn, txn_id: str, partial: bool = False,
                       expected: float | None = None, *,
                       keep: bool = False) -> str | None:
    """Mark a charge 'reimbursement expected later' — the awaiting list.
    Deliberately does NOT touch the category: the charge stays real spend
    until the deposit actually lands and is matched. `partial` marks a
    fraction-back expectation; `expected` (optional) is the value the
    awaiting badge waits for. `keep` leaves an existing flag's partial and
    expected as they are (the bulk action, which has no values to give).

    Returns None when the charge is flagged, else why not:
    NO_SUCH_FLAG_TXN when there is no such live row; a charge a full pair
    or its partial links already repay in full is not awaiting anything,
    and a flag sent from a list shown before the match was made would put
    it back on the awaiting list, counted in what is owed back; and an
    expectation above the charge could never be met — no link brings back
    more than the charge — so the flag would never clear. Under the
    pairing lock, so a link and a flag cannot interleave."""
    with conn.transaction():
        conn.execute(_REIMB_LOCK)
        row = conn.execute(
            "SELECT id, amount FROM transactions WHERE id=%s AND removed=0",
            (txn_id,)).fetchone()
        if row is None:
            return NO_SUCH_FLAG_TXN
        if row["amount"] > 0 and _charge_room(conn, row)[0] <= 0.005:
            return _ALREADY_REPAID_FLAG
        if (expected is not None and row["amount"] > 0
                and expected > round(float(row["amount"]), 2) + 0.005):
            return (f"expected can be at most the charge, "
                    f"${float(row['amount']):,.2f}")
        conn.execute(
            "INSERT INTO reimburse_flags (txn_id, partial, expected) "
            "VALUES (%s,%s,%s) ON CONFLICT (tenant_id, txn_id) DO "
            + ("NOTHING" if keep else
               "UPDATE SET partial=EXCLUDED.partial, "
               "expected=EXCLUDED.expected"),
            (txn_id, 1 if partial else 0, expected))
    return None


def unflag_reimbursement(conn, txn_id: str) -> bool:
    """Drop the awaiting flag; True when there was one to drop."""
    return conn.execute("DELETE FROM reimburse_flags WHERE txn_id=%s",
                        (txn_id,)).rowcount > 0


# reimb_left for every row of a list in the list's own query (`t` = its
# transactions alias): a charge's amount less what came back to it
# (_charge_room reads the same REIMB_RECEIVED), a deposit's unclaimed rest
# (_deposit_left reads the same _DEPOSIT_LEFT), never below 0.
_LEFT_AMOUNT = f"""ROUND(GREATEST(CASE WHEN t.amount > 0
        THEN t.amount - {budget.REIMB_RECEIVED}
        ELSE {_DEPOSIT_LEFT} END, 0)::numeric, 2)::double precision"""

def pending_reimbursements(conn) -> list:
    """Charges flagged as awaiting reimbursement, oldest first, every one
    of them. Each row carries `left_amount`, what it still has to be
    matched for (reimb_left's figure).

    Not those in a hidden account or on the duplicate copy of a linked
    account: no deposit can be linked to them (link_reimbursement refuses
    such rows), so listing them would ask for something that cannot be
    done — the flag stays and reappears if the account is shown again."""
    return conn.execute(
        f"""SELECT t.id, t.date, t.amount, t.pending,
                   {_DISPLAY_MERCHANT} AS payee,
                   REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category,
                   {_ACCT_FULL} AS account, f.flagged_at,
                   f.partial, f.expected,
                   {budget.REIMB_RECEIVED} AS received,
                   {_LEFT_AMOUNT} AS left_amount
            FROM reimburse_flags f
            JOIN transactions t ON t.id = f.txn_id AND t.removed = 0
            LEFT JOIN accounts a ON a.id = t.account_id
            LEFT JOIN items i ON i.id = a.item_id
            {_MC_JOIN}
            WHERE a.user_removed_at IS NULL
              AND NOT COALESCE(t.account_id = ANY(%s), false)
            ORDER BY t.date ASC, t.id ASC""",
        (links.shadow_ids(conn),)).fetchall()


def recent_reimbursement_pairs(conn, limit: int = 50, offset: int = 0,
                               q: str = "") -> list:
    """The tenant's linked pairs, newest CHARGE first — the UNDO surface.
    The list is read down its date column, which is the charge's date, so
    it is sorted by that date (the day a pair was made is not shown).

    A wrong match stamps both sides TRANSFER_* and the charge leaves the
    pending list, so without this the mistake is invisible everywhere the
    person would look; the matched list puts every pair one click from
    unlink_reimbursement.

    Both sides are named the way the ledger names them — a deposit shown by
    its bank descriptor while the rest of the app calls that merchant
    something else is a pair the person cannot recognize, which is the one
    thing this list exists to make possible.

    `offset` pages further back and `q` narrows to pairs whose charge or
    deposit carries the typed text (display name or bank descriptor): a
    wrong pair made months ago is otherwise past the newest page and can
    never be undone."""
    dep_join, dep_display = _merchant_join_for("d", "dmc", "dmm")
    where, args = "", []
    if q.strip():
        where = (f"WHERE (LOWER({_DISPLAY_MERCHANT}) LIKE %s ESCAPE '\\'"
                 " OR LOWER(t.name) LIKE %s ESCAPE '\\'"
                 f" OR LOWER({dep_display}) LIKE %s ESCAPE '\\'"
                 " OR LOWER(d.name) LIKE %s ESCAPE '\\')")
        args = [_like(q.strip())] * 4
    return conn.execute(
        f"""SELECT r.expense_id, r.reimburse_id, r.partial,
                  r.amount AS received, r.created_at,
                  t.date AS expense_date, t.amount AS expense_amount,
                  {_DISPLAY_MERCHANT} AS expense_payee,
                  d.date AS deposit_date, d.amount AS deposit_amount,
                  {dep_display} AS deposit_payee
           FROM reimbursements r
           JOIN transactions t ON t.id = r.expense_id
           JOIN transactions d ON d.id = r.reimburse_id
           {_MC_JOIN}
           {dep_join}
           {where}
           ORDER BY t.date DESC, r.created_at DESC,
                    r.expense_id, r.reimburse_id
           LIMIT %s OFFSET %s""",
        (*args, int(limit), max(0, int(offset)))).fetchall()


def household_today(conn) -> dt.date:
    """Today in the household's own zone — never the browser's clock or the
    instance's (a hosted box runs on UTC)."""
    from .. import localtime
    return localtime.now_local(budget.load_config(conn)).date()


def waited_label(date, today: dt.date) -> str:
    """How long a charge has been out of pocket, in the words the
    Reimbursements page prints: "today", "waiting 1 day", "waiting N
    days" — counted in the household's days."""
    n = max(0, (today - as_date(date)).days)
    return ("today" if n == 0 else "waiting 1 day" if n == 1
            else f"waiting {n} days")


# A deposit dated up to this many days before its charge is ordinary
# posting lag (a charge authorized on a Friday posts on the Monday, after
# the refund it is matched to): the allowance the savings pace grants a
# deposit that posts after a weekend (savings.PACE_POSTING_DAYS).
_AHEAD_POSTING_DAYS = 3


def pair_deposit_note(pair) -> str | None:
    """What the Matched list says beside a pair whose deposit is dated
    BEFORE the charge it repays: "9 days before the charge". Money can
    come in ahead — a friend paying a share before the tickets are bought,
    an advance — so such a pair is allowed (the candidate list offers
    deposits on both sides of the charge), but a line reading "paid back
    by X" on a day before anything was spent is either that or a wrong
    pick, and the person can only tell if it says so. Within the posting
    allowance (_AHEAD_POSTING_DAYS) it is an ordinary repayment: None."""
    ahead = (as_date(pair["expense_date"])
             - as_date(pair["deposit_date"])).days
    if ahead <= _AHEAD_POSTING_DAYS:
        return None
    return f"{ahead} days before the charge"


def pair_amount_label(pair) -> str:
    """What a matched pair nets, in words both clients print: the charge
    for a full match, "what came back of the charge" for a partial one —
    the charge's size is half of what a partial row says."""
    charge = abs(float(pair["expense_amount"] or 0))
    if pair["partial"]:
        got = abs(float(pair["received"] or 0))
        return f"${got:,.2f} of ${charge:,.2f}"
    return f"${charge:,.2f}"


def reimbursement_pairs(conn, txn_id: str) -> list:
    """Pairs this transaction participates in, with counterpart details."""
    return conn.execute(
        f"""SELECT r.expense_id, r.reimburse_id, r.partial, r.amount AS received,
                  CASE WHEN r.expense_id=%(t)s THEN r.reimburse_id
                       ELSE r.expense_id END AS other_id,
                  t.date, t.amount, {_DISPLAY_MERCHANT} AS payee
           FROM reimbursements r
           JOIN transactions t ON t.id = CASE WHEN r.expense_id=%(t)s
                                              THEN r.reimburse_id ELSE r.expense_id END
           {_MC_JOIN}
           WHERE r.expense_id=%(t)s OR r.reimburse_id=%(t)s
           ORDER BY t.date DESC""", {"t": txn_id}).fetchall()


def reimbursement_candidates(conn, txn_id: str, q: str = "", limit: int = 40):
    """Opposite-direction transactions near the anchor, best matches first
    (±180 days): an exact amount leads, then posted rows before pending
    ones, then the nearest in time, then the nearest in amount, and the
    row id last so equal rows always list in the same order. Date before
    amount because one deposit often repays several charges at once — one
    insurance check covering a clinic visit, a pharmacy fill and a lab
    bill — and against each of those charges the check is far off in
    amount but days away in time; ranked by amount alone, such a deposit
    would sort below every refund and transfer in the ±180-day window.
    Posted before pending because a pending row is replaced when the bank
    posts it; a pair made on it follows the charge to the posted row (the
    settlement carry in sync), but the posted row is the one to pick when
    both are there.

    Only rows that could pair are listed, whichever side is the anchor:
    none from a hidden account or from the duplicate copy of a linked
    account (the same real transactions the primary already lists — each
    deposit would show twice), and only rows belonging to the same party as
    the anchor — a household charge is never repaid by a business's
    deposit, nor the reverse. link_reimbursement enforces the same rules.

    Deposit-side candidates (anchor = a charge) come from EVERY checking
    and savings account the household has, plus the pinned primary
    checking (config `checking_account_id`) whatever its type, AND from
    the charge's own account, because a merchant refund is credited back
    to the card that was charged, never to checking; a card payment on
    that account is not a refund and is kept out by its category. The
    pin only ever widens the list: a pin naming an account that no longer
    exists (a re-linked institution mints new ids) must not narrow the
    deposit side to card refunds, and a reimbursement that lands in the
    household's other checking account is still a reimbursement. Charge-side candidates
    exclude investment/crypto internals and card settlements but KEEP
    already-TRANSFER_OUT charges selectable."""
    anchor = conn.execute(
        "SELECT t.id, t.date, t.amount, t.account_id, "
        "COALESCE(t.entity_id, a.entity_id)::text AS entity "
        "FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id "
        "WHERE t.id=%s AND t.removed=0", (txn_id,)).fetchone()
    if anchor is None:
        return None, []
    side = "t.amount < 0" if anchor["amount"] > 0 else "t.amount > 0"
    args: list = []
    if anchor["amount"] > 0:   # looking for the reimbursing deposit
        cfg = budget.load_config(conn)
        checking = ("t.account_id IN (SELECT a2.id FROM accounts a2"
                    " WHERE a2.type = 'depository'"
                    " AND a2.subtype IN ('checking', 'savings'))")
        acct = cfg.get("checking_account_id")
        if acct:
            checking = f"({checking} OR t.account_id = %s)"
            args.append(acct)
        # the charge's own account carries refunds; its settlements
        # (card payments) are credits too, and are not reimbursements
        side += (f" AND ({checking} OR (t.account_id = %s"
                 " AND COALESCE(t.category_override, t.category_primary, '')"
                 " NOT LIKE 'LOAN_PAYMENTS%%'))")
        args.append(anchor["account_id"])
    else:   # the charges a check covers: real spend surfaces only
        side += (" AND t.account_id IN (SELECT a2.id FROM accounts a2"
                 " WHERE a2.type IN ('credit','depository'))"
                 " AND COALESCE(t.category_override, t.category_primary, '')"
                 " NOT LIKE 'LOAN_PAYMENTS%%'")
    # Hidden accounts and linked duplicates, the same two filters as the
    # ledger listing: the session var covers both, but only tenant_connect
    # and a link change set it, so the hidden-account subquery stays as the
    # floor. A pinned or charged account is no exception — hiding it means
    # it counts toward nothing, pairs included.
    side += (" AND t.account_id NOT IN (SELECT id FROM accounts"
             " WHERE user_removed_at IS NOT NULL)" + _NOT_SHADOW)
    side += " AND COALESCE(t.entity_id, a.entity_id)::text IS NOT DISTINCT FROM %s"
    args.append(anchor["entity"])
    args += [anchor["date"], anchor["date"]]
    extra = ""
    if q.strip():
        # Matched against what the list SHOWS (the display merchant), or
        # against the bank's own descriptor: those are the two things a
        # person types. Against the aggregator's name alone, typing the
        # payee on screen finds nothing for a renamed merchant or a fuel
        # arm, and the deposit looks absent rather than differently named.
        # The typed filter is literal text — unescaped, a `%` would narrow
        # nothing and a `_` would widen the candidate list silently.
        extra = (f" AND (LOWER({_DISPLAY_MERCHANT}) LIKE %s ESCAPE '\\'"
                 " OR LOWER(t.name) LIKE %s ESCAPE '\\')")
        args += [_like(q.strip())] * 2
    # Matched on what each side has LEFT, not its face value: a deposit
    # other charges already used up cannot repay this one (the link would
    # be refused), and one half-spent is an exact match only for what
    # remains of it — so the used-up are not listed, and the rest rank by
    # their remainder against what the anchor still needs.
    left_sql = (_DEPOSIT_LEFT if anchor["amount"] > 0
                else f"(t.amount - {budget.REIMB_RECEIVED})")
    need, got = _anchor_room(conn, anchor)
    # The clients word each row and the selection by these same remainders
    # (what the anchor still needs, what already came back to it, what each
    # candidate has left) — by face value they would call a deposit that is
    # the exact match for what is still owed "$X short".
    anchor = {**anchor, "left_amount": max(need, 0.0),
              "received": round(got, 2)}
    if need <= 0.005:
        need = abs(float(anchor["amount"]))
    # ORDER BY placeholders: exact amount, then date, then amount
    args += [need, anchor["date"], need]
    rows = conn.execute(
        f"""SELECT id, date, amount, pending, payee, category, account,
                   ROUND(left_amount::numeric, 2)::float8 AS left_amount
            FROM (SELECT t.id, t.date, t.amount, t.pending,
                         {_DISPLAY_MERCHANT} AS payee,
                         REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category,
                         {_ACCT_FULL} AS account,
                         {left_sql} AS left_amount
                  FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id
                       LEFT JOIN items i ON i.id = a.item_id
                       {_MC_JOIN}
                  WHERE t.removed = 0 AND {side}
                    AND t.date >= %s - INTERVAL '180 days'
                    AND t.date <= %s + INTERVAL '180 days'{extra}) c
            WHERE c.left_amount > 0.005
            ORDER BY (ABS(c.left_amount - %s) < 0.005) DESC,
                     c.pending ASC,
                     ABS(c.date - %s) ASC,
                     ABS(c.left_amount - %s) ASC,
                     c.id ASC
            LIMIT {int(limit)}""", args).fetchall()
    return anchor, rows


def flag_business(conn, txn_id: str) -> None:
    """Tag a transaction as a business expense — a Schedule C marker,
    deliberately separate from categories; verdict math is unchanged
    (the money still left the account)."""
    row = conn.execute("SELECT 1 FROM transactions WHERE id=%s AND removed=0",
                       (txn_id,)).fetchone()
    if row is None:
        return
    conn.execute("INSERT INTO business_flags (txn_id) VALUES (%s) "
                 "ON CONFLICT DO NOTHING", (txn_id,))


def unflag_business(conn, txn_id: str) -> None:
    conn.execute("DELETE FROM business_flags WHERE txn_id=%s", (txn_id,))


def business_expenses(conn, year: int | None = None,
                      limit: int | None = None, offset: int = 0) -> dict:
    """Flagged transactions (newest first) + totals; year=None -> all years.
    Sign convention preserved: positive amount = money out = an expense;
    negative flagged rows (refunds of a business purchase) net against
    the total, which is exactly what a Schedule C wants.

    `limit`/`offset` page the rows (the on-screen worksheet); `total`,
    `count` and `years` always cover the WHOLE scope, so the headline
    numbers stay truthful on any page. limit=None returns everything —
    the CSV export is the full worksheet by definition."""
    where = "WHERE t.removed = 0"
    args: list = []
    if year is not None:
        where += " AND t.date >= %s AND t.date < %s"
        args += [dt.date(year, 1, 1), dt.date(year + 1, 1, 1)]
    page = ""
    if limit is not None:
        page = " LIMIT %s OFFSET %s"
        args = args + [int(limit), max(0, int(offset))]
    rows = conn.execute(
        f"""SELECT t.id, t.date, t.amount, t.pending,
                   {_DISPLAY_MERCHANT} AS payee,
                   REPLACE(COALESCE(t.category_override, t.category_primary,'?'),'_',' ') AS category,
                   (SELECT note FROM transaction_notes tn
                    WHERE tn.txn_id=t.id) AS note,
                   bf.flagged_at, {_ACCT_FULL} AS account
            FROM business_flags bf
            JOIN transactions t ON t.id = bf.txn_id
            LEFT JOIN accounts a ON a.id = t.account_id
            LEFT JOIN items i ON i.id = a.item_id
            {_MC_JOIN}
            {where}
            ORDER BY t.date DESC, t.id{page}""", args).fetchall()
    agg_args = args[:2] if year is not None else []
    agg = conn.execute(
        f"""SELECT COALESCE(SUM(t.amount), 0) AS total, COUNT(*) AS n
            FROM business_flags bf
            JOIN transactions t ON t.id = bf.txn_id
            {where}""", agg_args).fetchone()
    years = [r["y"] for r in conn.execute(
        """SELECT DISTINCT EXTRACT(YEAR FROM t.date)::int AS y
           FROM business_flags bf JOIN transactions t ON t.id = bf.txn_id
           WHERE t.removed = 0 ORDER BY y DESC""").fetchall()]
    return {"rows": rows,
            "total": round(float(agg["total"]), 2),
            "count": int(agg["n"]), "years": years}


def repair_pairs_preview(conn) -> dict:
    """What repair_pairs would change in this household, without changing
    it: the repair runs inside a transaction that is always rolled back.
    Counts and sums only, for a person to read off a copy of a real
    ledger before the nightly sweep touches it — no description, payee or
    id leaves this function.

    Returns {"links_settled": links added, removed or changed,
    "pins_restored": category pins added, removed or changed, "months":
    [{"month": "YYYY-MM", "in": change, "out": change}]} for each month a
    touched row is dated in, the changes in dollars (Cash Flow's
    month_flows; `in` is None for a month before the bank feed starts).

    Refuses a connection already inside a transaction: the rollback has to
    be the outermost one, or a caller's commit could keep the repair."""
    import psycopg

    from ..engine import reporting
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        raise RuntimeError("the preview must start outside a transaction")

    def links():
        return {(r["expense_id"], r["reimburse_id"]):
                (r["partial"], r["amount"]) for r in conn.execute(
                    "SELECT expense_id, reimburse_id, partial, amount "
                    "FROM reimbursements").fetchall()}

    def pins():
        return {r["transaction_id"]: (r["category"], r["bill_id"],
                                      r["link_made"], r["link_prior"])
                for r in conn.execute(
                    "SELECT transaction_id, category, bill_id::text AS bill_id,"
                    " link_made, link_prior FROM manual_categories").fetchall()}

    def changed(a: dict, b: dict) -> set:
        return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}

    def flows(months):
        return {m: reporting.month_flows(conn, *m) for m in months}

    l0, p0 = links(), pins()
    with conn.transaction() as tx:
        repair_pairs(conn)
        dl, dp = changed(l0, links()), changed(p0, pins())
        ids = sorted({i for k in dl for i in k} | dp)
        months = sorted({(r["d"].year, r["d"].month) for r in conn.execute(
            "SELECT date AS d FROM transactions WHERE id = ANY(%s)",
            (ids,)).fetchall()}) if ids else []
        after = flows(months)
        raise psycopg.Rollback(tx)
    before = flows(months)

    def delta(a, b):
        return None if a is None or b is None else round(b - a, 2)

    return {"links_settled": len(dl), "pins_restored": len(dp),
            "months": [{"month": f"{y:04d}-{m:02d}",
                        "in": delta(before[(y, m)]["in"], after[(y, m)]["in"]),
                        "out": delta(before[(y, m)]["out"],
                                     after[(y, m)]["out"])}
                       for y, m in months]}
