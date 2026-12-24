"""MX connector — BYO credentials, same self-host philosophy
as Plaid: the user creates an MX developer account, pastes client_id +
api_key in the GUI (encrypted at rest in tenant config), links banks
through MX's Connect widget, and the hourly worker pulls.

MX Platform API model: one MX *user* per tenant → *members* (bank
connections made in the widget) → accounts → transactions. Each member
becomes an item (id mx-<member_guid>, aggregator 'mx') so the UI groups
by institution and links rank it as the richest source tier
after Plaid.

Environments: production api.mx.com; the free developer sandbox is
int-api.mx.com (test credentials like mxuser/anyname work there).
Auth: HTTP Basic client_id:api_key, versioned Accept header.

Sign convention: MX transactions carry type DEBIT/CREDIT with positive
amounts — engine wants positive = money out, so DEBIT stays positive
and CREDIT flips negative."""

from __future__ import annotations

import datetime as dt
import logging

import httpx

from ..db import crypto
from ..engine.budget import FEED_REMOVED_KEY
from ..engine.categories import PLAID_PRIMARIES
from ..engine.compat import as_date, jsonb
from . import flowmap, simplefin
from .base import DEBT_TYPES, ENRICHED_RAW_KEYS, ROUTINE_PULL_DAYS, Account, Transaction, bound_first_pull, \
    filter_import_duplicates, log_sync, \
    reconcile_vanished_pendings, upsert_item, upsert_transactions, \
    upsert_accounts

BASES = {"production": "https://api.mx.com",
         "sandbox": "https://int-api.mx.com"}
ACCEPT = "application/vnd.mx.api.v1+json"
PAGE = 250

log = logging.getLogger(__name__)

# how far before the disconnect a reconnected member's next pull reaches,
# so the days either side of the gap overlap (see reconnect)
RESYNC_OVERLAP = dt.timedelta(days=7)

# What a member's connection_status says of it. Three kinds decide; every
# other value (a sign-in under way, a refresh MX is still trying) says
# neither that a broken member works again nor that a working one broke, so
# it leaves the item as it was: see _broken_members.
#
# the one value that says MX is signed in and reading the bank
CONNECTED = "CONNECTED"
# MX refreshes nothing until the person signs in again or acts at the
# bank's own site
NEEDS_PERSON = frozenset({
    "PREVENTED", "DENIED", "REJECTED", "LOCKED", "IMPEDED", "RECONNECTED",
    "IMPORTED", "EXPIRED", "IMPAIRED"})
# The status such a member's item is stored under, the one a refused
# SimpleFIN token or Coinbase key gets: an error, so a linked backup takes
# over at once, and one jobs/link_alert tells the owner about.
SIGN_IN_NEEDED = "error:LoginRequired"
# MX has had nothing from the bank for weeks, no longer offers it, or the
# member was closed. Kept apart from a refused sign-in, which is not what
# happened, but no more healthy than one.
LOST = frozenset({"DISCONNECTED", "DISCONTINUED", "CLOSED"})
CONNECTION_LOST = "error:ConnectionLost"
# the statuses a member's item keeps until MX says CONNECTED, and what the
# sync log says of a pull that found it still in one
BROKEN = {
    SIGN_IN_NEEDED: "LoginRequired: the bank needs a new sign-in at MX",
    CONNECTION_LOST: "ConnectionLost: MX no longer gets data from this bank",
}

# What is kept of an MX object in `raw`, plaintext that rides /export and
# the portable archive. A list of what may stay, not of what must go: MX
# decides what it sends, and a field nobody here has met (a person's name on
# an insurance account, an address, a full account or routing number) must
# not be stored because nobody named it. The last-4 mask has its own column.
ACCOUNT_RAW = frozenset({
    "guid", "member_guid", "institution_code", "name", "type", "subtype",
    "currency_code", "balance", "available_balance", "available_credit",
    "credit_limit", "apr", "apy", "interest_rate", "minimum_payment",
    "minimum_balance", "payment_due_at", "day_payment_is_due",
    "last_payment", "last_payment_at", "original_balance",
    "payoff_balance", "statement_balance", "started_on", "matures_on",
    "is_closed", "is_hidden", "created_at", "updated_at"})
TRANSACTION_RAW = frozenset({
    "guid", "account_guid", "member_guid", "amount", "currency_code",
    "type", "status", "date", "transacted_at", "posted_at", "description",
    "original_description", "category", "category_guid",
    "top_level_category", "merchant_guid", "merchant_category_code",
    "check_number", "check_number_string", "is_bill_pay",
    "is_direct_deposit", "is_expense", "is_fee", "is_income",
    "is_international", "is_overdraft_fee", "is_payroll_advance",
    "is_recurring", "is_subscription", "created_at", "updated_at"})


def _kept(obj: dict, fields: frozenset) -> dict:
    return {k: v for k, v in obj.items() if k in fields}


# The same rule for rows stored, or archived, before it: what MX sent is cut
# to the list, what the app noted on the row stays (its keys start with an
# underscore; the withdrawal stamp is the one that does not), and so does
# what Plaid Enrich wrote on a row it answered for. `stored_kept` is the rule
# for a restore, _UNLISTED/_LISTED the same in SQL for `oikonome migrate`.
_STORED_RAW = {"accounts": ("mx-", ACCOUNT_RAW),
               "transactions": ("mx:", TRANSACTION_RAW | {FEED_REMOVED_KEY})}


def stored_kept(table: str, row_id, raw: dict) -> dict:
    """The raw record of a stored row of `accounts` or `transactions`, cut
    if the row is MX's."""
    prefix, fields = _STORED_RAW[table]
    if not str(row_id or "").startswith(prefix):
        return raw
    if "_enriched_at" in raw:
        fields = fields | set(ENRICHED_RAW_KEYS)
    return {k: v for k, v in raw.items() if k in fields or k[:1] == "_"}


def _unlisted(table: str) -> str:
    """SQL: a row of MX's whose raw holds a field that is not kept."""
    prefix, _ = _STORED_RAW[table]
    return f"""(starts_with(id, '{prefix}')
        AND CASE WHEN jsonb_typeof(raw) = 'object' THEN EXISTS (
            SELECT 1 FROM jsonb_object_keys(raw - %({table})s::text[]) k
             WHERE NOT starts_with(k, '_')
               AND NOT (raw ? '_enriched_at' AND k = ANY(%(enriched)s)))
            ELSE false END)"""


STORED_RAW_ARGS = {"enriched": list(ENRICHED_RAW_KEYS),
                   **{t: sorted(f) for t, (_, f) in _STORED_RAW.items()}}
UNLISTED_TENANTS_SQL = " UNION ".join(
    f"SELECT tenant_id FROM {t} WHERE {_unlisted(t)}" for t in _STORED_RAW)


def cut_stored_raws(conn, batch: int = 1000) -> int:
    """Cut the household's stored MX records to what a pull keeps today.
    Runs from `oikonome migrate`: a pull reaches back a month, and a
    disconnected bank has none. Returns the rows written.

    A batch a statement, so no write holds many rows for long, and inside
    the database: read here and written back, a figure too long for a
    double would come back as another figure."""
    done = 0
    for table in _STORED_RAW:
        where = _unlisted(table)
        ids = [r["id"] for r in conn.execute(
            f"SELECT id FROM {table} WHERE {where}",
            STORED_RAW_ARGS).fetchall()]
        for i in range(0, len(ids), batch):
            done += conn.execute(
                f"""UPDATE {table} SET raw = (
                        SELECT COALESCE(jsonb_object_agg(e.key, e.value),
                                        '{{}}'::jsonb)
                          FROM jsonb_each(raw) e
                         WHERE e.key = ANY(%({table})s)
                            OR starts_with(e.key, '_')
                            OR (raw ? '_enriched_at'
                                AND e.key = ANY(%(enriched)s)))
                     WHERE id = ANY(%(ids)s) AND {where}""",
                {**STORED_RAW_ARGS, "ids": ids[i:i + batch]}).rowcount
    return done


TYPE_MAP = {  # MX account types → engine (type, subtype)
    "CHECKING": ("depository", "checking"),
    "SAVINGS": ("depository", "savings"),
    "CREDIT_CARD": ("credit", "credit card"),
    "LOAN": ("loan", None), "MORTGAGE": ("loan", "mortgage"),
    "INVESTMENT": ("investment", "brokerage"),
    "RETIREMENT": ("investment", "retirement"),
    # borrowed money: the balance is what is owed, never cash
    "LINE_OF_CREDIT": ("loan", "line of credit"),
    "CHECKING_LINE_OF_CREDIT": ("loan", "line of credit"),
    "PREPAID": ("depository", "prepaid"), "CASH": ("depository", "cash"),
    "PROPERTY": ("other", "property"), "INSURANCE": ("other", "insurance"),
}
# A type not named above is no checking account: the cash forecast starts
# from one, and an account nobody can place must not be it.
UNKNOWN_TYPE = ("other", None)

# MX files every retirement, health and education account under the type
# INVESTMENT and says which it is in `subtype`. These are the names the
# engine places by tax treatment (retirement.bucket_of) and asset class: a
# 401(k) left as a brokerage is taxed as capital gains, and a child's 529
# is spent as retirement money.
INVESTMENT_SUBTYPES = {
    "PLAN_401_K": "401k", "PLAN_ROTH_401_K": "roth 401k",
    "PLAN_401_A": "401a",
    "PLAN_403_B": "403b", "PLAN_ROTH_403_B": "roth 403b",
    "PLAN_457": "457b", "THRIFT_SAVINGS_PLAN": "thrift savings plan",
    "IRA": "ira", "ROLLOVER_IRA": "ira", "SPOUSAL_IRA": "ira",
    "INHERITED_TRADITIONAL_IRA": "ira", "SEPP_IRA": "ira",
    "FIXED_ANNUITY_TRADITIONAL_IRA": "ira",
    "VARIABLE_ANNUITY_TRADITIONAL_IRA": "ira",
    "SIMPLIFIED_EMPLOYEE_PENSION": "sep ira", "SIMPLE_IRA": "simple ira",
    "SARSEP_IRA": "sarsep",
    "ROTH_IRA": "roth ira", "SPOUSAL_ROTH_IRA": "roth ira",
    "INHERITED_ROTH_IRA": "roth ira", "ROTH_CONVERSION": "roth ira",
    "FIXED_ANNUITY_ROTH_IRA": "roth ira",
    "VARIABLE_ANNUITY_ROTH_IRA": "roth ira",
    "KEOUGH_PLAN": "keogh",                      # MX's own spelling
    "PROFIT_SHARING_PLAN": "profit sharing plan",
    "PENSION": "pension", "DEFINED_BENEFIT_PLAN": "pension",
    "REGISTERED_PENSION_PLAN": "pension",
    "DEFINED_CONTRIBUTION_PLAN": "retirement",
    "MONEY_PURCHASE_PLAN": "retirement",
    "EMPLOYEE_STOCK_OWNERSHIP_PLAN": "retirement",
    "FIXED_ANNUITY": "fixed annuity", "VARIABLE_ANNUITY": "variable annuity",
    "INDEXED_ANNUITY": "other annuity", "INHERITED_ANNUITY": "other annuity",
    "HSA": "hsa", "HRA": "hra",
    "PLAN_529": "529", "COVERDELL": "education savings account",
    "UNIFORM_GIFTS_TO_MINORS_ACT": "ugma",
    "UNIFORM_TRANSFER_TO_MINORS_ACT": "utma",
    # the Canadian plans
    "TAX_FREE_SAVINGS_ACCOUNT": "tfsa",
    "REGISTERED_RETIREMENT_SAVINGS_PLAN": "rrsp",
    "GROUP_RETIREMENT_SAVINGS_PLAN": "rrsp",
    "REGISTERED_RETIREMENT_INCOME_FUND": "rrif",
    "REGISTERED_EDUCATION_SAVINGS_PLAN": "resp",
    "REGISTERED_DISABILITY_SAVINGS_PLAN": "rdsp",
    "LIFE_INCOME_FUND": "lif",
    # ordinary taxable accounts, whatever their name says
    "BROKERAGE": "brokerage", "BROKERAGE_MARGIN": "brokerage",
    "TAXABLE": "brokerage", "INDIVIDUAL": "brokerage",
}


def _account_kind(a: dict) -> tuple[str, str | None]:
    """(type, subtype) of an MX account in the engine's words. An
    investment whose subtype is absent or unknown is read by its name, the
    way a feed that sends no subtype at all is."""
    typ, sub = TYPE_MAP.get(str(a.get("type") or "").upper(), UNKNOWN_TYPE)
    if typ != "investment":
        return typ, sub
    known = INVESTMENT_SUBTYPES.get(str(a.get("subtype") or "").upper())
    named = simplefin._investment_subtype(str(a.get("name") or "").lower())
    if named == "brokerage":
        named = None                    # says nothing the type does not
    return typ, known or named or sub

# MX's top-level category names → the primaries every reader of the ledger
# keys on (budget.FOOD_SQL wants the literal FOOD_AND_DRINK). Transfer,
# Income and Investments depend on the direction (see _category); a name
# not here, "Uncategorized" included, is left to the categorizer.
_TOP_LEVEL = {
    "auto & transport": "TRANSPORTATION",
    "bills & utilities": "RENT_AND_UTILITIES",
    "business services": "GENERAL_SERVICES",
    "education": "GENERAL_SERVICES",
    "entertainment": "ENTERTAINMENT",
    "fees & charges": "BANK_FEES",
    "financial": "GENERAL_SERVICES",
    "food & dining": "FOOD_AND_DRINK",
    "gifts & donations": "GENERAL_MERCHANDISE",
    "health & fitness": "MEDICAL",
    "home": "HOME_IMPROVEMENT",
    "kids": "GENERAL_MERCHANDISE",
    "personal care": "PERSONAL_CARE",
    "pets": "GENERAL_MERCHANDISE",
    "shopping": "GENERAL_MERCHANDISE",
    "taxes": "GOVERNMENT_AND_NON_PROFIT",
    "travel": "TRAVEL",
}
# ...and the narrower names that belong somewhere else than their parent
_CATEGORY = {
    "babysitter & daycare": "GENERAL_SERVICES",
    "charity": "GOVERNMENT_AND_NON_PROFIT",
    "child support": "GENERAL_SERVICES",
    "gym": "PERSONAL_CARE",
    "home insurance": "GENERAL_SERVICES",
    "mortgage & rent": "RENT_AND_UTILITIES",
    "pet grooming": "GENERAL_SERVICES",
    "veterinary": "MEDICAL",
}
# Under "Taxes": the taxes on what a person earns. The business books keep
# the owner's own tax off the P&L, and count it as tax already paid, by the
# detailed label alone (books._is_owner_tax). Property and sales tax are
# costs and get no such label.
_INCOME_TAX = {"", "taxes", "federal tax", "state tax", "local tax"}


def _category(category, top_level, amount: float, name: str | None = None
              ) -> tuple[str | None, str | None]:
    """(category_primary, category_detailed) of an MX row, in the ledger's
    vocabulary. The flow names go through the importers' shared table
    (flowmap): stored under MX's own words, a transfer or a card payment is
    spending or income to every reader. `amount` is signed as the engine
    signs it (positive = out)."""
    cat = str(category or "").strip().lower()
    top = str(top_level or "").strip().lower()
    if cat == "mortgage payment":
        # MX files it under Transfer, but the money leaves the household
        return "LOAN_PAYMENTS", "LOAN_PAYMENTS_MORTGAGE_PAYMENT"
    for word in (cat, top):
        # a reimbursement sits under Income and is not pay
        if word == "income" and cat == "reimbursement":
            continue
        primary, detailed = flowmap.flow_category(word, amount, name)
        if primary:
            return primary, detailed
    if top == "investments":
        # a trade or a move to the brokerage is the household's own money
        # changing form; a dividend is money earned
        if amount < 0 and cat.startswith("dividend"):
            return "INCOME", None
        return flowmap.transfer_category(amount), None
    if top == "taxes" and cat in _INCOME_TAX:
        if amount < 0:
            return "INCOME", "INCOME_TAX_REFUND"
        return ("GOVERNMENT_AND_NON_PROFIT",
                "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT")
    return _CATEGORY.get(cat) or _TOP_LEVEL.get(top), None


def repair_stored_categories(conn) -> int:
    """Re-read the category of every MX row still stored under MX's own
    top-level name (upper-cased, "FOOD_&_DINING"), and of every tax row
    stored with no detail, from the names its raw record keeps; the number
    corrected. A pull reaches back only a month, so older rows are never
    sent again. A row some rule, pass or person has since categorized no
    longer carries that name or that source and is left alone, and
    category_override is never written. A household that never linked a
    bank through MX is not scanned."""
    settled = [p for p in PLAID_PRIMARIES if p != "INCOME"]
    fixes = []
    for r in conn.execute(
            """SELECT id, amount, name, category_primary, category_detailed,
                      raw->>'category' AS cat,
                      raw->>'top_level_category' AS top
                 FROM transactions
                WHERE EXISTS (SELECT 1 FROM items WHERE aggregator = 'mx')
                  AND id LIKE %s AND category_primary IS NOT NULL
                  AND COALESCE(category_source, 'import') = 'import'
                  AND ((NOT (category_primary = ANY(%s))
                        AND category_primary = replace(
                              upper(raw->>'top_level_category'), ' ', '_'))
                       OR (category_primary = 'GOVERNMENT_AND_NON_PROFIT'
                           AND category_detailed IS NULL
                           AND lower(raw->>'top_level_category') = 'taxes'))
            """,
            ("mx:%", settled)).fetchall():
        primary, detailed = _category(r["cat"], r["top"], r["amount"],
                                      r["name"])
        if (primary, detailed) != (r["category_primary"],
                                   r["category_detailed"]):
            fixes.append((r["id"], r["category_primary"], primary, detailed))
    if not fixes:
        return 0
    return conn.execute(
        """UPDATE transactions t
              SET category_primary = f.new, category_detailed = f.detailed,
                  category_source = CASE WHEN f.new IS NULL THEN NULL
                                         ELSE 'import' END
             FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[])
                  AS f(id, old, new, detailed)
            WHERE t.id = f.id AND t.category_primary = f.old""",
        tuple(list(c) for c in zip(*fixes))).rowcount


def creds(conn) -> dict | None:
    """BYO MX credentials from tenant config (Settings/wizard writes
    them; api_key encrypted at rest)."""
    from ..engine import budget
    cfg = budget.load_config(conn)
    if not cfg.get("mx_client_id") or not cfg.get("mx_api_key"):
        return None
    return {"client_id": cfg["mx_client_id"],
            "api_key": crypto.decrypt(conn, cfg["mx_api_key"]),
            "env": cfg.get("mx_env") or "production",
            "user_guid": cfg.get("mx_user_guid")}


def _client(c: dict, transport=None) -> httpx.Client:
    return httpx.Client(
        base_url=BASES.get(c["env"], BASES["production"]),
        auth=(c["client_id"], c["api_key"]),
        headers={"Accept": ACCEPT}, timeout=60, transport=transport)


def validate(client_id: str, api_key: str, env: str,
             transport=None) -> bool:
    """Live key check (wizard gate): any authenticated 2xx will do —
    /users is the cheapest."""
    c = {"client_id": client_id, "api_key": api_key, "env": env}
    with _client(c, transport) as h:
        r = h.get("/users", params={"page": 1, "records_per_page": 1})
        if r.status_code == 401:
            return False
        r.raise_for_status()
        return True


def ensure_user(conn, transport=None) -> str:
    """The tenant's MX user (created on first use, guid kept in config)."""
    from ..engine import budget
    c = creds(conn)
    if c is None:
        raise ValueError("MX credentials are not configured")
    if c["user_guid"]:
        return c["user_guid"]
    with _client(c, transport) as h:
        r = h.post("/users", json={"user": {"metadata": "oikonome"}})
        r.raise_for_status()
        guid = r.json()["user"]["guid"]
    # The MX call stays OUTSIDE the lock — holding the settings row for the
    # length of an HTTP round-trip would be the trade config_txn's docstring
    # warns against. Only the write-back is locked: this runs on the first
    # sync after a tenant connects MX, concurrently with that same tenant
    # still clicking through the wizard's later steps.
    #
    # Which is exactly why the guid is re-read INSIDE the lock. Three doors
    # reach here unserialised, and the read at the top of this function is a
    # check-then-act across an HTTP round trip: two of them can both see no
    # guid, both create an MX user, and the second write overwrite the
    # first. The loser is not a wasted API call — it is an ORPHANED MX user
    # holding whatever the widget linked to it, invisible to us afterwards.
    with budget.config_txn(conn) as cfg:
        winner = cfg.get("mx_user_guid")
        if not winner:
            cfg["mx_user_guid"] = guid
            winner = guid
    if winner != guid:
        # somebody else got there first: release the one we just made rather
        # than leaving it behind at MX
        log.warning("mx: concurrent ensure_user — releasing the duplicate "
                    "user %s and keeping %s", guid, winner)
        try:
            with _client(c, transport) as h:
                h.delete(f"/users/{guid}")
        except Exception:                            # noqa: BLE001
            log.exception("mx: could not release duplicate user %s", guid)
    return winner


def release_tenant_user(tenant_id, transport=None) -> str:
    """Tenant erasure: DELETE the platform-side MX user — MX cascades
    the members/accounts/transactions it holds for us, which is real
    financial data living at MX, not just a credential. Called by
    erasure.release_external BEFORE the rows go (the config carrying
    creds + user_guid is only readable while the tenant exists).
    Best-effort, never raises. Returns 'none' / 'deleted' / 'error'."""
    from ..db import tenancy
    try:
        conn = tenancy.tenant_connect(tenant_id)
    except Exception as e:                                 # noqa: BLE001
        log.warning("mx release: no tenant connection for %s: %s",
                    tenant_id, e)
        return "error"
    try:
        try:
            c = creds(conn)
        except Exception as e:                             # noqa: BLE001
            log.warning("mx release: creds unreadable for %s: %s",
                        tenant_id, e)
            return "error"
    finally:
        conn.close()
    if c is None or not c.get("user_guid"):
        return "none"
    try:
        with _client(c, transport) as h:
            r = h.delete(f"/users/{c['user_guid']}")
            if r.status_code == 404:       # already gone — the goal state
                return "deleted"
            r.raise_for_status()
        return "deleted"
    except Exception as e:                                 # noqa: BLE001
        log.warning("mx release: delete user %s failed for %s: %s",
                    c["user_guid"], tenant_id, e)
        return "error"


def connect_widget_url(conn, transport=None) -> str:
    """A fresh Connect-widget URL — the user links (or fixes) banks
    there; the next sync picks the members up."""
    c = creds(conn)
    if c is None:
        raise ValueError("MX credentials are not configured")
    # the widget hands the bank login to the household's MX client, which
    # a credential rotation's bank-link hold has not confirmed yet; refused
    # before any MX user is created. Syncs are not held: they only read
    # with the user already held and send the client nothing new.
    from ..engine import budget
    from ..notify import outbound_pause
    outbound_pause.refuse_if_held(budget.load_config(conn), "mx")
    guid = ensure_user(conn, transport)
    with _client(c, transport) as h:
        r = h.post(f"/users/{guid}/widget_urls",
                   json={"widget_url": {"widget_type": "connect_widget"}})
        r.raise_for_status()
        url = r.json()["widget_url"]["url"]
    return url


def _accounts(h: httpx.Client, guid: str) -> list[dict]:
    out, page = [], 1
    while True:
        r = h.get(f"/users/{guid}/accounts",
                  params={"page": page, "records_per_page": PAGE})
        r.raise_for_status()
        j = r.json()
        out += j.get("accounts") or []
        if page >= (j.get("pagination") or {}).get("total_pages", 1):
            return out
        page += 1


def _transactions(h: httpx.Client, guid: str, since: dt.date) -> list[dict]:
    out, page = [], 1
    while True:
        r = h.get(f"/users/{guid}/transactions",
                  params={"page": page, "records_per_page": PAGE,
                          "from_date": since.isoformat()})
        r.raise_for_status()
        j = r.json()
        out += j.get("transactions") or []
        if page >= (j.get("pagination") or {}).get("total_pages", 1):
            return out
        page += 1


def _day(stamp) -> dt.date | None:
    """The day of a time MX sent; None when it sent none it can be read
    from."""
    try:
        return as_date(str(stamp)[:10])
    except (ValueError, TypeError):
        return None


def _members(h: httpx.Client, guid: str) -> dict[str, dict]:
    """member guid -> {name (None when MX gives none), connection_status,
    refreshed (the day MX last read the bank, None when it does not say),
    reading (MX is reading it right now)}. Paginated like
    _accounts/_transactions — page-1-only would drop every member past
    the first page."""
    out: dict[str, dict] = {}
    page = 1
    while True:
        r = h.get(f"/users/{guid}/members",
                  params={"page": page, "records_per_page": PAGE})
        r.raise_for_status()
        j = r.json()
        for m in j.get("members") or []:
            out[m["guid"]] = {
                "name": m.get("name") or m.get("institution_code"),
                "connection_status": str(
                    m.get("connection_status") or "").upper(),
                "refreshed": _day(m.get("successfully_aggregated_at")),
                "reading": bool(m.get("is_being_aggregated"))}
        if page >= (j.get("pagination") or {}).get("total_pages", 1):
            return out
        page += 1


def reconnect(conn, item_id: str) -> dict:
    """Bring a disconnected MX member back, on the owner's word.

    Disconnecting only archives a member here — it lives on at MX, which
    keeps refreshing it — so nothing a sync sees can tell a bank the owner
    chose to bring back from one MX merely refreshed; only the owner can
    say. While it was archived its rows were skipped, and the usual 30-day
    refresh would never reach back over that gap, so the next pull for it
    starts RESYNC_OVERLAP before the disconnect (items.resync_from).
    Raises KeyError for no such MX item, ValueError when it is not
    disconnected."""
    it = conn.execute(
        "SELECT id, status, archived_at, archived_reason FROM items "
        "WHERE id=%s AND aggregator='mx'", (item_id,)).fetchone()
    if it is None:
        raise KeyError(item_id)
    if it["status"] != "archived":
        raise ValueError("this connection is not disconnected")
    if (it["archived_reason"] or "").startswith("reconnected"):
        # a newer link adopted this member's accounts; its next pull would
        # re-create each of them beside the one the new link now keeps
        raise ValueError("a newer connection now serves this bank's "
                         "accounts — reconnecting it would bring them in "
                         "twice")
    # on the same calendar the pull's own window is counted in (sync: the
    # server's local today)
    since = ((it["archived_at"] or dt.datetime.now(dt.timezone.utc))
             .astimezone() - RESYNC_OVERLAP).date()
    # A gap marked by an earlier reconnect that no pull has served yet is
    # still owed: a second disconnect-and-reconnect before that pull must
    # not move the start later, or the first gap is never fetched. LEAST
    # skips a NULL, so a first reconnect simply takes the new date.
    row = conn.execute(
        "UPDATE items SET status='ok', archived_at=NULL, "
        "archived_reason=NULL, resync_from=LEAST(resync_from, %s) "
        "WHERE id=%s AND status='archived' RETURNING resync_from",
        (since, item_id)).fetchone()
    if row is not None and row["resync_from"] is not None:
        since = row["resync_from"]
    return {"ok": True, "resync_from": since.isoformat()}


def _broken_members(conn, members: dict[str, dict]) -> dict[str, str]:
    """item id -> the BROKEN status it is stored under, for the members MX
    is not getting data for. One that broke stays broken until MX says it
    is connected: a repair passes through states that are neither, and MX
    may not answer for its members at all (none in `members`)."""
    out = {r["id"]: r["status"] for r in conn.execute(
        "SELECT id, status FROM items WHERE aggregator='mx' "
        "AND status = ANY(%s)", (list(BROKEN),)).fetchall()}
    for guid, m in members.items():
        said = m["connection_status"]
        if said == CONNECTED:
            out.pop(f"mx-{guid}", None)
        elif said in NEEDS_PERSON:
            out[f"mx-{guid}"] = SIGN_IN_NEEDED
        elif said in LOST:
            out[f"mx-{guid}"] = CONNECTION_LOST
    return out


def _has_read_the_gap(member: dict) -> bool:
    """Whether MX holds the days a repaired member was down. CONNECTED says
    only that the sign-in works: the bank is read after that, and until it
    has been, the time of MX's last good read is still the old one. Read
    within the last week is enough, since the routine window covers what is
    newer than that."""
    if member["connection_status"] not in ("", CONNECTED):
        return False
    if member["refreshed"] is None:
        return not member["reading"]
    return member["refreshed"] >= dt.date.today() - RESYNC_OVERLAP


def _resync_from(conn, broken: dict[str, str],
                 members: dict[str, dict] | None
                 ) -> tuple[dt.date | None, list[str]]:
    """The earliest day a reconnected member still needs, and the items
    this pull settles that for. Archived members are left out: their rows
    are skipped. So are the `broken` ones: MX has nothing new of theirs
    until they are connected, and the days they were down are owed then.
    One MX has not read since (_has_read_the_gap) is asked for, but stays
    owed. So does every one when MX did not answer for its members (None).

    items.resync_from is not MX's alone, whatever the migration that added
    it says: a new SimpleFIN setup token writes it on every bank it brings
    back (web/setup.py, read by simplefin._resync_owed). Hence the
    aggregator filter here, and the same one there."""
    rows = conn.execute(
        "SELECT id, resync_from FROM items WHERE aggregator='mx' "
        "AND resync_from IS NOT NULL "
        "AND COALESCE(status,'') != 'archived' "
        "AND NOT (id = ANY(%s))", (list(broken),)).fetchall()
    if not rows:
        return None, []
    since = min(r["resync_from"] for r in rows)
    if members is None:
        return since, []
    unread = {f"mx-{guid}" for guid, m in members.items()
              if not _has_read_the_gap(m)}
    return since, [r["id"] for r in rows if r["id"] not in unread]


# how far back an account's first pull reaches; MX serves what it has
FIRST_PULL_DAYS = 730
# An account whose rows began to come while MX was still reading its bank is
# owed another deep pull, for the older ones MX had not read yet. Its mark is
# this prefix and the day that began; past the limit it settles all the same,
# so a bank MX never says it is done with does not keep every pull deep.
_READING = "reading:"
READING_LIMIT = dt.timedelta(days=1)


def _archived(conn) -> set[str]:
    """The items of the members the owner disconnected."""
    return {r["id"] for r in conn.execute(
        "SELECT id FROM items WHERE aggregator='mx' "
        "AND status='archived'").fetchall()}


def _first_pull_marks(conn, raw_accounts: list[dict]
                      ) -> dict[str, dict[str, str]]:
    """{item id: {account guid: state}} for the accounts still waiting for
    their first pull, in the states SimpleFIN's use (simplefin.FIRST_PULL_KEY
    on items.raw): owed until a deep pull has finished for it, then empty
    until a row of it comes. Kept per ACCOUNT: a card opened at a bank that
    has synced for months has a history of its own to fetch. Kept as a mark,
    not read off the ledger: an account that never has a row, a mortgage
    say, would look unpulled for ever."""
    items = {r["id"]: r["raw"] for r in conn.execute(
        "SELECT id, raw FROM items WHERE aggregator='mx'").fetchall()}
    ids = [f"mx-{a['guid']}" for a in raw_accounts]
    stored = {r["id"] for r in conn.execute(
        "SELECT id FROM accounts WHERE id = ANY(%s)", (ids,)).fetchall()}
    marks: dict[str, dict[str, str]] = {}
    unmarked = []
    for a in raw_accounts:
        item_id = f"mx-{a.get('member_guid') or '?'}"
        raw = items.get(item_id)
        kept = raw.get(simplefin.FIRST_PULL_KEY) \
            if isinstance(raw, dict) else None
        if item_id not in marks:
            marks[item_id] = dict(kept) if isinstance(kept, dict) else {}
        if f"mx-{a['guid']}" not in stored:
            marks[item_id].setdefault(a["guid"], simplefin._OWED)
        elif not isinstance(kept, dict):
            unmarked.append((item_id, a["guid"]))
    if unmarked:
        # an item last written before the marks were kept: its accounts had
        # their deep pull, and one with no row still waits for its first
        have = {r["account_id"] for r in conn.execute(
            "SELECT a.id AS account_id FROM accounts a WHERE a.id = ANY(%s) "
            "AND EXISTS (SELECT 1 FROM transactions t "
            "WHERE t.account_id = a.id AND t.id LIKE %s)",
            ([f"mx-{guid}" for _, guid in unmarked], "mx:%")).fetchall()}
        for item_id, guid in unmarked:
            if f"mx-{guid}" not in have:
                marks[item_id][guid] = simplefin._EMPTY
    return marks


def _in_state(marks: dict[str, dict[str, str]], state: str,
              raw_accounts: list[dict]) -> set[str]:
    """The accounts in that state, of those MX lists now. One it stopped
    listing keeps its mark for the day it is back, but nothing of it can
    come, so it must not deepen every pull until then."""
    listed = {a["guid"] for a in raw_accounts}
    return {guid for waiting in marks.values()
            for guid, s in waiting.items() if guid in listed and (
                s == state or (state == simplefin._OWED
                               and s.startswith(_READING)))}


def _first_pull_start(conn) -> dt.date:
    """The household's history window bounds the deep pull, as it bounds a
    Plaid link's backfill and every file import."""
    return bound_first_pull(
        conn, dt.date.today() - dt.timedelta(days=FIRST_PULL_DAYS))


def _first_pulls_done(conn, marks: dict[str, dict[str, str]],
                      listed: set[str], sent: set[str],
                      members: dict[str, dict] | None) -> None:
    """Settle the marks after a deep pull was stored: gone for an account
    MX sent rows for, else waiting for its first row. Not yet gone while MX
    reads the bank, or did not say whether it does (_READING)."""
    today = dt.date.today()
    for item_id, waiting in marks.items():
        reading = members is None or (
            members.get(item_id[len("mx-"):]) or {}).get("reading")
        left = {}
        for guid, state in waiting.items():
            if guid not in listed:
                left[guid] = state
            elif guid not in sent:
                left[guid] = simplefin._EMPTY
            elif reading:
                began = (_day(state[len(_READING):])
                         if state.startswith(_READING) else None) or today
                if today - began <= READING_LIMIT:
                    left[guid] = f"{_READING}{began}"
        if left != waiting:
            conn.execute(
                "UPDATE items SET raw=%s WHERE id=%s",
                (jsonb({simplefin.FIRST_PULL_KEY: left}), item_id))


def _store_broken_member(conn, item_id: str, accounts: list[Account],
                         status: str, refreshed: dt.date | None) -> None:
    """Store what MX still lists for a member it gets no data for. It is
    the last MX could read, not a refresh, so an account already stored
    keeps the time of its last real one. The member owes the days since MX
    last read the bank (`refreshed`; from here on when MX does not say):
    the pull after the repair reaches back over them (resync_from), which
    the routine window would not once a month has passed."""
    seen = conn.execute(
        "SELECT id, updated_at FROM accounts WHERE id = ANY(%s)",
        ([a.id for a in accounts],)).fetchall()
    upsert_accounts(conn, item_id, accounts)
    for r in seen:
        conn.execute("UPDATE accounts SET updated_at=%s WHERE id=%s",
                     (r["updated_at"], r["id"]))
    conn.execute(
        "UPDATE items SET status=%s, resync_from=LEAST(resync_from, %s) "
        "WHERE id=%s AND COALESCE(status,'') != 'archived'",
        (status, min(refreshed or dt.date.today(), dt.date.today())
         - RESYNC_OVERLAP, item_id))


class KeyRefused(httpx.HTTPStatusError, ValueError):
    """MX refused the saved API key. Its text is what the person pressing
    Sync now is shown (the sync doors print a ValueError as it stands)."""


KEY_REFUSED = ("MX refused the saved API key. Save a working client_id and "
               "API key under Settings → Advanced → Data sources & keys → "
               "MX.")


def sync(conn, since: dt.date | None = None, transport=None) -> dict:
    """Full pull for the tenant's MX user → normalized upserts. One item
    per member (institution).

    MX takes ONE from_date for every member. The 30-day window is a refresh
    heuristic, not a history policy: an account still owed its first pull
    deepens it to FIRST_PULL_DAYS for this one pull (_first_pull_marks), or
    everything of it older than a month would never be fetched."""
    c = creds(conn)
    if c is None:
        raise ValueError("MX credentials are not configured")
    try:
        guid = ensure_user(conn, transport)
        with _client(c, transport) as h:
            raw_accounts = _accounts(h, guid)
            # A disconnected member lives on at MX, so the feed keeps
            # carrying its accounts and transactions. Skip them entirely —
            # no accounts, no rows, no deeper window, no pending
            # retirement, no sync log — as SimpleFIN skips an archived
            # bank, or data keeps arriving under a connection the owner
            # was told is closed.
            archived = _archived(conn)
            marks = _first_pull_marks(conn, [
                a for a in raw_accounts
                if f"mx-{a.get('member_guid') or '?'}" not in archived])
            deep = _first_pull_start(conn)
            routine = since is None
            if since is None:
                since = deep if _in_state(
                    marks, simplefin._OWED, raw_accounts) else (
                    dt.date.today() - dt.timedelta(days=ROUTINE_PULL_DAYS))
            # a failed _members call must NOT error the whole MX sync (and
            # flip healthy members to error). Best-effort: the names and
            # the statuses stay what was last known.
            try:
                members = _members(h, guid)
            except Exception:                     # noqa: BLE001
                members = None
            broken = _broken_members(conn, members or {})
            # MX takes ONE from_date for every member, so a reconnected
            # member's gap deepens the shared window for this pull — never
            # past the household's history window, or every other member's
            # rows from before it would land with the gap
            resync, resync_items = _resync_from(conn, broken, members)
            if resync is not None:
                since = min(since, bound_first_pull(conn, resync))
            raw_txns = _transactions(h, guid, since)
            if routine and since > deep and (
                    _in_state(marks, simplefin._EMPTY, raw_accounts)
                    & {t.get("account_guid") for t in raw_txns}):
                # the first rows of an account that had none when its deep
                # pull ran: what it holds older than this window comes now
                since = deep
                raw_txns = _transactions(h, guid, since)
    except Exception as e:                        # noqa: BLE001
        # a real auth failure (401/403) → 'login_required' so the
        # link_alert email fires (like Plaid ITEM_LOGIN_REQUIRED); transient
        # network/HTTP blips stay 'error:<type>' which link_alert treats as
        # self-healing (no break/recover spam per blip).
        refused = (isinstance(e, httpx.HTTPStatusError)
                   and e.response.status_code in (401, 403))
        status = ("login_required" if refused
                  else f"error:{type(e).__name__}")
        # a disconnected member stays disconnected, and a broken one
        # broken: this failure is not its repair, and nothing else
        # remembers that it waits
        conn.execute(
            "UPDATE items SET status=%s WHERE aggregator='mx' "
            "AND NOT (COALESCE(status,'') = ANY(%s))",
            (status, ["archived", *BROKEN]))
        if not refused:
            raise
        # A member waiting for its owner keeps that status, so with every
        # bank waiting nothing above says the key itself is the trouble,
        # and a sign-in at MX would not help. The log says it for each bank
        # and the sync door says it to the person.
        for r in conn.execute(
                "SELECT id FROM items WHERE aggregator='mx' "
                "AND COALESCE(status,'') != 'archived'").fetchall():
            log_sync(conn, r["id"], 0, error=f"login_required: {KEY_REFUSED}")
        raise KeyRefused(KEY_REFUSED, request=e.request,
                         response=e.response) from None

    # read again: the owner can disconnect a bank while the pull runs
    archived |= _archived(conn)
    let_go = {a["guid"] for a in raw_accounts
              if f"mx-{a.get('member_guid') or '?'}" in archived}
    raw_accounts = [a for a in raw_accounts if a["guid"] not in let_go]
    # Accounts are asked for first, so a bank linked while the pull runs can
    # send rows of an account that answer did not have. Such a row has no
    # account to stand on and would fail the whole pull; the next one meets
    # the account as new and reaches back for all of it.
    listed = {a["guid"] for a in raw_accounts}
    unlisted = sum(1 for t in raw_txns if t.get("account_guid")
                   and t["account_guid"] not in listed | let_go)
    if unlisted:
        log.warning("mx: %d row(s) of accounts MX did not list skipped",
                    unlisted)
    raw_txns = [t for t in raw_txns if t.get("account_guid") in listed]
    # the type a person set stands over MX's, as it does in the write
    set_types = {r["id"]: r["type"] for r in conn.execute(
        "SELECT id, type FROM accounts WHERE type_user_set "
        "AND id = ANY(%s)", ([f"mx-{g}" for g in listed],)).fetchall()}
    accounts_by_member: dict[str, list[Account]] = {}
    for a in raw_accounts:
        typ, sub = _account_kind(a)
        # A closed account keeps its history and no balance, as every closed
        # account does: MX may go on sending its last one, for money that
        # has since moved somewhere else. A card or loan is still owed after
        # it is closed, so its balance stays.
        emptied = (a.get("is_closed") and set_types.get(
            f"mx-{a['guid']}", typ) not in DEBT_TYPES)
        accounts_by_member.setdefault(a.get("member_guid") or "?", []).append(
            Account(
                id=f"mx-{a['guid']}", name=a.get("name") or a["guid"],
                type=typ, subtype=sub,
                mask=(a.get("account_number") or "")[-4:] or None,
                balance_current=None if emptied else a.get("balance"),
                balance_available=(None if emptied
                                   else a.get("available_balance")),
                currency=a.get("currency_code"),
                raw=_kept(a, ACCOUNT_RAW)))
    # a member MX gave no name for this time keeps the one it has: the
    # members call can fail on its own, and must not leave a household with
    # several banks all called "MX"
    named = {i["id"]: i["institution_name"] for i in conn.execute(
        "SELECT id, institution_name FROM items WHERE aggregator='mx'"
        ).fetchall()}
    for member_guid, accts in accounts_by_member.items():
        item_id = f"mx-{member_guid}"
        member = (members or {}).get(member_guid) or {}
        upsert_item(conn, item_id, "mx",
                    member.get("name") or named.get(item_id) or "MX", None,
                    raw={simplefin.FIRST_PULL_KEY: marks.get(item_id, {})},
                    keep_archived=True)
        if item_id in broken:
            _store_broken_member(conn, item_id, accts, broken[item_id],
                                 member.get("refreshed"))
            continue
        upsert_accounts(conn, item_id, accts)
        conn.execute("UPDATE items SET status='ok' WHERE id=%s "
                     "AND COALESCE(status,'') != 'archived'", (item_id,))

    # what the FEED carried, keyed BEFORE any local parsing or filtering:
    # a row skipped below for a transient parse glitch, or dropped by the
    # import guard, was still present at the source — treating it as
    # vanished would retire a real pending hold
    pulled_ids = {f"mx:{t['guid']}" for t in raw_txns if t.get("guid")}
    txns = []
    for t in raw_txns:
        if not t.get("account_guid"):
            continue
        # one malformed row (a missing/garbage date, a non-numeric amount)
        # must not abort the whole member's sync and flip healthy items to
        # error — skip it, keep the rest, and say so
        try:
            # MX: positive amounts + DEBIT/CREDIT type →
            # engine positive = out
            amount = (float(t.get("amount") or 0)
                      * (-1 if str(t.get("type")).upper() == "CREDIT" else 1))
            primary, detailed = _category(
                t.get("category"), t.get("top_level_category"), amount,
                t.get("description"))
            txns.append(Transaction(
                id=f"mx:{t['guid']}", account_id=f"mx-{t['account_guid']}",
                # as_date also refuses a year the app cannot read (0001,
                # 9999) as a ValueError, so such a row is skipped below
                date=as_date(str(t.get("transacted_at")
                                 or t.get("date"))[:10]),
                amount=amount,
                name=t.get("description") or "?",
                # `guid and description` yields False (a bool) when guid
                # is falsy — downstream expects str | None.
                merchant_name=(t.get("description") if t.get("merchant_guid")
                               else None),
                pending=str(t.get("status") or "").upper() == "PENDING",
                category_primary=primary, category_detailed=detailed,
                raw=_kept(t, TRANSACTION_RAW)))
        except (ValueError, TypeError, KeyError, OverflowError):
            # OverflowError: an amount too wide for a double
            log.warning("MX row skipped (unparseable): guid=%s",
                        t.get("guid"))
    txns, skipped = filter_import_duplicates(conn, txns)
    added = upsert_transactions(conn, txns)
    repair_stored_categories(conn)
    # MX is a stateless full pull with no removal delta: a pending hold
    # the feed no longer carries was cancelled/expired at the bank —
    # retire it or it double-counts spend forever.
    retired = reconcile_vanished_pendings(
        conn, [f"mx-{a['guid']}" for a in raw_accounts],
        pulled_ids, "mx:", since)
    # log the count PER member, not the batch total for everyone — a
    # shared `added` makes Doctor/history overstate each institution's pull.
    member_of = {a["guid"]: (a.get("member_guid") or "?") for a in raw_accounts}
    per_member: dict[str, int] = {}
    for t in txns:
        mg = member_of.get(t.account_id[len("mx-"):], "?")
        per_member[mg] = per_member.get(mg, 0) + 1
    removed_per_member: dict[str, int] = {}
    for r in retired:
        mg = member_of.get(r["account_id"][len("mx-"):], "?")
        removed_per_member[mg] = removed_per_member.get(mg, 0) + 1
    for member_guid in accounts_by_member:
        # a broken member logs no success: the time of the last good pull
        # is what the Accounts page shows
        log_sync(conn, f"mx-{member_guid}", per_member.get(member_guid, 0),
                 error=BROKEN.get(broken.get(f"mx-{member_guid}", "")),
                 removed=removed_per_member.get(member_guid, 0))
    if since <= deep:
        _first_pulls_done(conn, marks, listed,
                          {t["account_guid"] for t in raw_txns}, members)
    if resync_items:
        # the gap is filled; later pulls go back to the usual window. The
        # reconnect door takes the same sync lock as this pull, so no
        # member asked for a deeper pull while this one ran.
        conn.execute("UPDATE items SET resync_from=NULL WHERE id = ANY(%s)",
                     (resync_items,))
    return {"members": len(accounts_by_member),
            "accounts": len(raw_accounts), "transactions": added,
            "removed": len(retired),
            "skipped_import_duplicates": skipped}
