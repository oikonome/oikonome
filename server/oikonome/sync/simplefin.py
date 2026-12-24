"""SimpleFIN Bridge connector (US/CA; the user holds their own
bridge.simplefin.org subscription; the app never touches bank credentials).

Protocol (https://www.simplefin.org/protocol.html):
  1. user pastes a one-time SETUP TOKEN (base64 of a claim URL)
  2. POST the claim URL once → the permanent ACCESS URL
     (https://user:pass@bridge.../simplefin) — this is the item's
     access_token, stored encrypted
  3. GET {access}/accounts?start-date=<unix> → accounts + transactions

Conventions handled at this boundary:
  * SimpleFIN amounts are bank-signed strings (negative = money out) →
    flipped to the engine's Plaid convention (positive = out).
  * txn ids namespaced "sfin:<account>:<id>".
  * balances: SimpleFIN reports debt as a NEGATIVE balance; the engine
    expects the amount owed positive (Plaid) → flipped for every debt type
    (base.DEBT_TYPES: cards and loans), heuristically detected from the
    account name until the user classifies (setup wizard asks). Once the
    user has classified the account (accounts.type_user_set), the persisted
    type decides the flip — the name heuristic never says "loan", so a
    mortgage is only ever signed right because that classification is
    honoured here as well as at the classify door.

Testable: pass `transport=` (httpx.MockTransport) — no live HTTP in tests.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import math
import re
import time
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx

from ..engine.compat import MAX_AMOUNT, as_date, jsonb, key_fits
from . import feed_dates
from .adopt import stored_account_id
from .base import DEBT_TYPES, DELETED_ACCOUNTS_KEY, Account, \
    Transaction, _finite_or_none, \
    bound_first_pull, \
    filter_import_duplicates, log_sync, reconcile_vanished_pendings, \
    upsert_accounts, upsert_item, upsert_transactions, user_set_types

log = logging.getLogger(__name__)


def _url_auth(url: str) -> tuple[str, tuple[str, str] | None]:
    """Split a SimpleFIN credentialed URL (https://user:pass@host/...) into a
    clean URL + a Basic-auth tuple. The bearer secret is the URL userinfo, and
    httpx echoes request.url verbatim in EVERY transport/status exception — so
    leaving it in the URL leaks it into logs, redirect query strings and
    tracebacks, one sink at a time. Carrying it in an Authorization header
    instead means no exception, log line, or redirect can ever contain it —
    the credential is removed at the source."""
    p = urlsplit(url)
    if not p.username:
        return url, None
    host = p.hostname or ""
    if p.port:
        host = f"{host}:{p.port}"
    clean = urlunsplit((p.scheme, host, p.path, p.query, p.fragment))
    return clean, (unquote(p.username), unquote(p.password or ""))

CREDIT_HINTS = ("credit", "card", "visa", "mastercard", "amex",
                "american express")
# whole-word match so "card" doesn't classify "Cardinal Savings" as credit
_CREDIT_RE = re.compile(r"\b(" + "|".join(CREDIT_HINTS) + r")\b")


def _guard(url: str, what: str) -> str:
    """Netguard a SimpleFIN URL, raising ValueError the callers already
    handle. Both URLs in this flow are attacker-influenced."""
    from ..web.netguard import BlockedURL, check_url
    try:
        check_url(url, what=what)
    except BlockedURL as e:
        raise ValueError(str(e))
    return url


# Both SimpleFIN servers are whichever the setup token names, so a reply is
# read with a ceiling on its size and on the whole exchange, not only on
# each read: a server sending gigabytes, or one byte a minute, would
# otherwise hold the hourly sync (and every household queued behind it) or
# the worker's memory. The claim answers with one URL; a fetch carries up
# to two years of every bank on the bridge.
CLAIM_READ_MAX = 16 * 1024
CLAIM_DEADLINE = 30.0
FETCH_READ_MAX = 64 * 1024 * 1024
FETCH_DEADLINE = 180.0


class ReplyTooLarge(ValueError):
    """The bridge's reply ran past its ceiling."""


class LoginRequired(httpx.HTTPStatusError):
    """The bridge refused the access token. The class name is the status
    its items are stored under, here and by the worker: an error, so a
    linked backup takes over at once, and one jobs/link_alert tells the
    owner about."""


def _client(transport, deadline: float) -> httpx.Client:
    """A client whose every socket operation shares one wall-clock
    deadline (the webhook sender's own mechanism). A test's transport is
    used as given."""
    c = httpx.Client(transport=transport or _pinned(),
                     timeout=min(60.0, deadline - time.monotonic()))
    if transport is None:
        from ..notify.webhooks import _with_deadline
        _with_deadline(c, deadline)
    return c


def _read(r: httpx.Response, cap: int, deadline: float, what: str) -> bytes:
    """The decoded body, at most `cap` bytes (decoded, so a compressed
    reply cannot inflate past it) and only while the deadline lasts."""
    got = bytearray()
    for chunk in r.iter_bytes():
        got += chunk
        if len(got) > cap:
            raise ReplyTooLarge(f"{what} is larger than {cap} bytes")
        if time.monotonic() > deadline:
            # an outage's class (plaid.TRANSIENT_CODES): the next pull is
            # the fix, not a new token
            raise httpx.ReadTimeout(f"{what} took too long to arrive")
    return bytes(got)


def _pinned():
    """both SimpleFIN URLs are tenant-supplied, so on hosted the
    fetch pins DNS (see netguard.pinned_transport). Explicit `transport=`
    (tests) wins at every call site."""
    from ..web.netguard import pinned_transport
    return pinned_transport()


def claim_setup_token(setup_token: str, transport=None) -> str:
    """One-time exchange: setup token → permanent access URL."""
    claim_url = base64.b64decode(setup_token.strip()).decode()
    # The token decodes to a URL we POST to — on hosted, block claim
    # URLs that resolve to internal addresses (SSRF). Self-host allows a
    # private SimpleFIN bridge; the metadata IP is always blocked.
    _guard(claim_url, "the SimpleFIN claim URL")
    post_url, auth = _url_auth(claim_url)
    deadline = time.monotonic() + CLAIM_DEADLINE
    with _client(transport, deadline) as c:
        # The claim secret is a PATH segment of the claim URL, and every
        # httpx error names the URL — a refused or unreachable bridge would
        # otherwise put a still-unclaimed token into the app log (and the
        # feedback bundle built from it) through the callers' traceback.
        # The replacement names the status only, and `from None` keeps the
        # original exception out of the chained traceback too.
        try:
            with c.stream("POST", post_url, auth=auth) as r:
                if r.is_error:
                    raise ValueError("the SimpleFIN bridge refused the claim "
                                     f"(HTTP {r.status_code})")
                body = _read(r, CLAIM_READ_MAX, deadline,
                             "the SimpleFIN claim reply")
        except httpx.HTTPError as e:
            raise ValueError("the SimpleFIN claim request failed "
                             f"({type(e).__name__})") from None
        # The claim RESPONSE is the access URL we will hit on every sync
        # forever — checking only the claim URL guarded the door we knock on,
        # not the address that door hands back. A public claim endpoint could
        # answer "http://169.254.169.254/…" and we would have persisted it.
        return _guard(body.decode("utf-8", "replace").strip(),
                      "the SimpleFIN access URL")


def _classify(acct: dict, type_hint: str | None) -> tuple[str, str | None]:
    if type_hint:
        return (type_hint, "credit card" if type_hint == "credit" else None)
    # SimpleFIN carries no account type — heuristic on the account name AND
    # the institution/org name: a card account is often named "Alex Rivera (1234)"
    # while its org is "Discover Credit Card" / "American Express", so the
    # org name is the stronger signal for credit/investment.
    org = (acct.get("org") or {})
    name = " ".join((
        acct.get("name") or "",
        org.get("name") or "", org.get("domain") or "")).lower()
    if _CREDIT_RE.search(name):
        return "credit", "credit card"
    sub = _investment_subtype(name)
    if sub:
        return "investment", sub
    return "depository", "checking"


# name token → the subtype the engine keys tax treatment on (the retirement
# sim's buckets, the net-worth asset classes). Roth decides first whatever
# the plan wrapper; a plan that names no wrapper is still pre-tax money.
#
# Each hint is a TOKEN pattern, never a bare substring, because the two
# coincidences banks actually produce are "ira" inside an ordinary word
# (Vanguard's Admiral share class; a holder's first name, "Amira Patel
# (1234)") and a plan number inside a masked last-4 ("Brokerage ...4013").
# The subtype decides whether the retirement sim withdraws the money
# pre-tax, Roth or taxable, so a hit on a coincidence is a wrong tax bill,
# not a wrong label. Plan numbers therefore accept a following letter or
# bracket (401A, 401(k), 403B) but refuse a further digit — the extra digit
# is exactly what distinguishes an account mask from a plan number. The
# boundaries are drawn against the token's OWN kind of character: a word
# token may not sit inside letters, a plan number may not sit inside
# digits — but letters and digits may touch, because administrators glue
# them ("Roth401k", "Retirement401k"), and `\b` sees no boundary there.
_W, _WE = r"(?<![a-z])", r"(?![a-z])"          # word token: not inside letters
_D, _DE = r"(?<!\d)", r"(?!\d)"                # plan number: not inside digits
_SUBTYPE_TOKENS = ((_W + r"roth" + _WE, "roth"), (_D + r"401" + _DE, "401k"),
                   (_D + r"403" + _DE, "403b"), (_D + r"457" + _DE, "457b"),
                   (_W + r"iras?" + _WE, "ira"), (_W + r"hsa" + _WE, "hsa"),
                   (_D + r"529" + _DE, "529"), (_W + r"brokerage" + _WE, "brokerage"),
                   (_W + r"ret\.?\s*plan" + _WE, "retirement"),
                   (_W + r"retirement" + _WE, "retirement"),
                   (_W + r"pension" + _WE, "retirement"))
_SUBTYPE_RE = tuple((re.compile(p), sub) for p, sub in _SUBTYPE_TOKENS)


def _investment_subtype(name: str) -> str | None:
    """SimpleFIN carries no subtype, so the account's own name must say
    how the money is taxed. A flat stamp would put a pre-tax 401(k) in
    the taxable bucket, where every withdrawal takes a capital-gains
    haircut on ordinary-income money.

    None when the name says nothing about a wrapper — which is also how
    `_classify` decides the account is not an investment at all, so the
    type and the subtype can never disagree about what the name said. A
    name with an investment word but no wrapper ("Vanguard Brokerage")
    still answers here; one with neither falls through to depository, where
    the user's own classification is the fix and is sacred once made."""
    for pattern, sub in _SUBTYPE_RE:
        if pattern.search(name):
            return sub
    return None


def fetch(access_url: str, since: dt.date | None = None,
          transport=None) -> dict:
    """GET the accounts payload (accounts + transactions since `since`).

    Re-guards the URL on EVERY request, not just at claim time — the
    access URL is persisted and replayed hourly, and it can also arrive from
    a restore or a `.oikx` import that never passed through claim_setup_token.
    """
    _guard(access_url, "the SimpleFIN access URL")
    params = {}
    if since:
        params["start-date"] = int(dt.datetime.combine(
            since, dt.time.min, dt.timezone.utc).timestamp())
    get_url, auth = _url_auth(access_url.rstrip("/") + "/accounts")
    deadline = time.monotonic() + FETCH_DEADLINE
    with _client(transport, deadline) as c:
        with c.stream("GET", get_url, params=params, auth=auth) as r:
            # A refusal is raised on its status alone and its body is never
            # read: reading it decodes it whole, and a compressed error
            # page could inflate past any memory the worker has.
            try:
                r.raise_for_status()
            except httpx.HTTPStatusError as e:
                if r.status_code in (401, 403):
                    raise LoginRequired(str(e), request=e.request,
                                        response=e.response) from None
                raise
            body = _read(r, FETCH_READ_MAX, deadline,
                         "the SimpleFIN bridge reply")
    try:
        payload = _read_json(body)
    except ValueError:
        # a maintenance page answered 200: an outage's class, as in _read
        raise httpx.RemoteProtocolError(
            "the SimpleFIN bridge reply is not JSON") from None
    return _well_formed(payload)


def _read_json(body: bytes):
    """The reply read as JSON; ValueError when it cannot be."""
    try:
        return json.loads(body, parse_float=_finite, parse_int=_finite_int,
                          parse_constant=lambda _: None)
    except RecursionError:
        raise ValueError("nested past what the reader can follow") from None


# No bank nests a record past a handful of levels
_MAX_NESTING = 64


def _storable(v, depth: int = 0) -> bool:
    """Whether the database can hold `v`: no key with a U+0000 in it (one
    in a value is dropped on the way in), no half of a surrogate pair, and
    no nesting too deep for the code that walks it."""
    if isinstance(v, str):
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if depth > _MAX_NESTING:
        return False
    if isinstance(v, dict):
        return all("\x00" not in k and _storable(k) and
                   _storable(x, depth + 1) for k, x in v.items())
    if isinstance(v, list):
        return all(_storable(x, depth + 1) for x in v)
    return True


def _finite(s: str) -> float | None:
    """A JSON number, or nothing where it is past what a double holds:
    `1e999` reads as infinity, which the account's or the row's raw record
    cannot store, and the write it fails is every bank's on the bridge."""
    n = float(s)
    return n if math.isfinite(n) else None


def _finite_int(s: str) -> int | None:
    """The same for a whole number, however many digits it is written in
    (Python refuses to read one of some thousands, and the reply with it)."""
    return int(s) if _finite(s) is not None else None


def _text(v) -> str | None:
    """A bridge text field as a string: a number is spelled as one (an id
    of 42 is the id "42"), anything else (an object, a list, a boolean) is
    absent. Everything downstream — the last-4 regex, the type heuristic,
    the text columns — assumes a string, and a bridge URL is the tenant's
    own, so the reply's types are not ours to trust."""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    return None


def _texts(d: dict, keys) -> dict:
    """`d` with each of `keys` it carries passed through _text."""
    return {**d, **{k: _text(d[k]) for k in keys if k in d}}


def _well_formed(payload) -> dict:
    """The reply with every account that has no id, and every account or
    row that is not an object, left out, and every text field it reads
    spelled as a string or dropped. One bridge token carries every bank,
    so one malformed entry must cost that entry, not the pull."""
    if not isinstance(payload, dict):
        raise ValueError("the SimpleFIN bridge reply is not an object")
    accounts = []
    raw_accounts = payload.get("accounts")
    for a in raw_accounts if isinstance(raw_accounts, list) else []:
        aid = _text(a.get("id")) if isinstance(a, dict) else None
        if not aid or not key_fits(aid) or not _storable(
                {k: v for k, v in a.items() if k != "transactions"}):
            log.warning("SimpleFIN account skipped (malformed)")
            continue
        rows = a.get("transactions")
        rows = [_texts(t, ("id", "description", "payee"))
                for t in rows if isinstance(t, dict) and _storable(t)] \
            if isinstance(rows, list) else []
        a = {**_texts(a, ("name", "currency")), "id": aid,
             "transactions": rows}
        org = a.get("org")
        a["org"] = (_texts(org, ("name", "domain"))
                    if isinstance(org, dict) else {})
        accounts.append(a)
    return {**payload, "accounts": accounts}


def _amount(v) -> float | None:
    """A bridge balance as a finite number, or None (unknown) for anything
    else: a non-numeric string is not a reason to fail the pull, and NaN or
    infinity would poison every sum and reply that reads the account."""
    if v is None or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: a JSON integer too wide for a double
        return None
    return n if math.isfinite(n) else None


# Depth of an institution's FIRST pull — the same window the claim-time
# call sites (setup wizard, connect/reconnect doors) request. One bridge
# token returns EVERY institution the user added at bridge.simplefin.org,
# and a bank added there later just appears in the payload of a routine
# sync — no new claim happens on our side. Without a one-time deep pull,
# that bank's history older than the routine window (30 days) would never
# be fetched by anything, ever.
FIRST_PULL_DAYS = 90


def _child_item(item_id: str, org: dict,
                institution_name: str) -> tuple[str, str]:
    """(child item id, display name) for a bank not seen before, by the
    name the bridge gives it."""
    name = (org or {}).get("name") or (org or {}).get("domain") \
        or institution_name
    slug = "".join(c if c.isalnum() else "-" for c in name.lower())[:40]
    return f"{item_id}:{slug}", name


def _children(conn, item_id: str, payload: dict,
              institution_name: str) -> dict[str, tuple[str, str]]:
    """{account id: (child item id, display name)} for every account in the
    payload — the one answer the first-pull marks, the gap a returning bank
    is owed and sync()'s writes all use, so they can never disagree about
    which bank an account is at.

    A bank's item is named after the organisation, and the bridge can
    respell that ("Example Bank" one day, "Example Bank, N.A." the next).
    Read by name alone, a respelled bank is a new one: one the owner
    disconnected, or deleted with its history, would come back by itself.
    So an account goes where it is known to be, by its own id, which does
    not change:

      * at a disconnected bank, when that bank holds it, the owner
        deleted it there, or a new link took it over from there and keeps
        it under an id of its own (account_adoptions);
      * at the live bank holding it, when every account the payload has
        for that bank moved to one other name together, which is a new
        name for the bank. Accounts given different names were several
        banks filed as one, and part by name.

    An account nothing is known of goes with the others of its named
    organisation when those all have one answer, else by name — except
    where the name is that of a bank deleted with its history and none of
    the accounts deleted there is still sent. The bridge gives new ids to a
    bank added to it again, which is how the owner starts one over, so this
    is a new bank and gets a row of its own. The deleted one's row stays: it
    is what keeps its old accounts out should they be sent again.

    An account the owner asked back (add_back) is new by their word, so
    neither the deleted row nor another disconnected one takes it. That row
    goes on keeping out what a new link took over from it, and says nothing
    any more of an account not known."""
    accounts = payload.get("accounts") or []
    named = {a["id"]: _child_item(item_id, a.get("org") or {},
                                  institution_name) for a in accounts}
    cache: dict[str, str] = {}
    ids = {a["id"]: stored_account_id(conn, str(a["id"]), cache)
           for a in accounts}
    banks = {r["id"]: r for r in conn.execute(
        "SELECT id, status, raw, archived_reason FROM items "
        "WHERE aggregator='simplefin-org' AND starts_with(id, %s) "
        "ORDER BY id", (item_id + ":",)).fetchall()}
    holds = {r["id"]: r["item_id"] for r in conn.execute(
        "SELECT id, item_id FROM accounts WHERE id = ANY(%s)",
        (list(ids.values()),)).fetchall() if r["item_id"] in banks}
    gone = {i: b["id"] for b in banks.values() if b["status"] == "archived"
            for i in _deleted_accounts(b["raw"])}
    taken_over = {r["old_account_id"] for r in conn.execute(
        "SELECT old_account_id FROM account_adoptions "
        "WHERE old_account_id = ANY(%s)",
        (list(ids.values()),)).fetchall()}
    # The record of a takeover names the new link, not the bank it was at.
    # A bank marked as replaced comes first, but one the owner had
    # disconnected before carries no such mark; any disconnected bank keeps
    # the account out as well.
    out_banks = sorted((b for b in banks.values()
                        if b["status"] == "archived"),
                       key=lambda b: not _was_replaced(b))
    wanted = {i for b in banks.values() if b["status"] == "archived"
              for i in _ids_under(b["raw"], ADDED_BACK_KEY)}
    # deleted banks all of whose accounts were asked back
    answered = {b["id"] for b in banks.values() if b["status"] == "archived"
                and _ids_under(b["raw"], ADDED_BACK_KEY)
                and not _deleted_accounts(b["raw"])}
    out_ids = {b["id"] for b in out_banks}
    emptied = {b["id"] for b in banks.values()
               if b["status"] == "archived" and not _was_replaced(b)}
    if emptied:
        emptied -= {r["item_id"] for r in conn.execute(
            "SELECT DISTINCT item_id FROM accounts WHERE item_id = ANY(%s)",
            (list(emptied),)).fetchall()}
    names_of: dict[str, set[str]] = {}
    for pid, aid in ids.items():
        if aid in holds:
            names_of.setdefault(holds[aid], set()).add(named[pid][0])
    known: dict[str, str] = {}
    for pid, aid in ids.items():
        bank = holds.get(aid)
        if bank is None:
            if aid in gone:
                known[pid] = gone[aid]
            elif aid in taken_over and out_banks:
                own = named[pid][0]
                known[pid] = (own if any(b["id"] == own for b in out_banks)
                              else out_banks[0]["id"])
        elif banks[bank]["status"] == "archived" or len(names_of[bank]) == 1:
            known[pid] = bank
        else:
            known[pid] = named[pid][0]
    of_org: dict[str, set[str]] = {}
    for pid, bank in known.items():
        if bank in answered:
            continue
        of_org.setdefault(named[pid][0], set()).add(bank)
    out = {}
    for a in accounts:
        by_name, name = named[a["id"]]
        org = a.get("org") or {}
        bank = known.get(a["id"])
        back = bank is None and ids[a["id"]] in wanted
        if bank is None and (org.get("name") or org.get("domain")):
            others = of_org.get(by_name, set()) - (out_ids if back else set())
            bank = next(iter(others)) if len(others) == 1 else None
        if back and bank is None:
            bank = _first_free(by_name, out_ids)
        elif bank is None and by_name not in of_org.get(by_name, ()):
            bank = _first_free(by_name, answered | {
                b for b in emptied if _deleted_accounts(banks[b]["raw"])})
        out[a["id"]] = (bank or by_name, name)
    return out


def _first_free(child: str, taken: set[str]) -> str:
    """The row for a bank of this name that is not a deleted one: the
    name's own, or the first after it not taken. "~" is in no name's id, so
    it is never another bank's."""
    n, at = 1, child
    while at in taken:
        n += 1
        at = f"{child}~{n}"
    return at


def _note_deleted_accounts(conn, item_id: str,
                           child_of: dict[str, tuple[str, str]]) -> None:
    """Every account the bridge sends that is kept out because its bank was
    deleted joins that bank's list of deleted accounts: one opened since,
    which came with the old ones, and all of them at a bank deleted before
    its row kept a list. Known by its own id, each stays out on a day it is
    sent alone, when by name it would read as the bank added again.

    Whether the bridge still sends any of them is kept beside the list, for
    the line that offers the bank back (kept_out_banks)."""
    sent: dict[str, set[str]] = {}
    for pid, (child, _name) in child_of.items():
        sent.setdefault(child, set()).add(stored_account_id(conn, str(pid)))
    adopted = {r["old_account_id"] for r in conn.execute(
        "SELECT old_account_id FROM account_adoptions "
        "WHERE old_account_id = ANY(%s)",
        ([i for ids in sent.values() for i in ids],)).fetchall()}
    for bank in conn.execute(
            "SELECT id, raw, archived_reason FROM items i "
            "WHERE starts_with(id, %s) AND status='archived' "
            "AND aggregator='simplefin-org' AND NOT EXISTS "
            "(SELECT 1 FROM accounts a WHERE a.item_id=i.id)",
            (item_id + ":",)).fetchall():
        if _was_replaced(bank):
            continue
        ids = sent.get(bank["id"], set())
        kept = _deleted_accounts(bank["raw"])
        # with no list yet, a bank whose accounts moved to a new link looks
        # the same as a deleted one
        new = ([] if not kept and ids & adopted
               else sorted(ids - adopted - set(kept)))
        still = bool((ids - adopted) & {*kept, *new})
        was = (isinstance(bank["raw"], dict)
               and bank["raw"].get(STILL_SENT_KEY) is True)
        if not new and still == was:
            continue
        conn.execute(
            "UPDATE items SET raw = CASE WHEN jsonb_typeof(raw)='object' "
            "THEN raw ELSE '{}'::jsonb END || jsonb_build_object("
            "%s::text, to_jsonb(%s::text[]), %s::text, %s::boolean) "
            "WHERE id=%s",
            (DELETED_ACCOUNTS_KEY, kept + new, STILL_SENT_KEY, still,
             bank["id"]))


# Beside a deleted bank's list of deleted accounts (items.raw): whether the
# last pull still carried one of them, and those the owner has asked back
STILL_SENT_KEY = "still_sent"
ADDED_BACK_KEY = "added_back"

_KEPT_OUT_WHERE = (
    "aggregator='simplefin-org' AND status='archived' "
    "AND raw->%(sent)s = 'true'::jsonb "
    "AND NOT starts_with(COALESCE(archived_reason,''), 'reconnected') "
    "AND NOT EXISTS (SELECT 1 FROM accounts a WHERE a.item_id=items.id) "
    "AND EXISTS (SELECT 1 FROM items b WHERE b.aggregator='simplefin' "
    "            AND b.status <> 'archived' "
    "            AND starts_with(items.id, b.id || ':'))")


def kept_out_banks(conn) -> list[dict]:
    """The banks the bridge still sends that stay out because the owner
    deleted them here."""
    return [dict(r) for r in conn.execute(
        "SELECT id, institution_name FROM items WHERE " + _KEPT_OUT_WHERE
        + " ORDER BY institution_name, id",
        {"sent": STILL_SENT_KEY}).fetchall()]


def add_back(conn, child: str) -> bool:
    """The owner wants a bank they deleted: its accounts are no longer kept
    out, and the next pull brings them as a new connection. False when no
    such bank is being kept out."""
    row = conn.execute(
        "SELECT raw FROM items WHERE id=%(id)s AND " + _KEPT_OUT_WHERE
        + " FOR UPDATE", {"id": child, "sent": STILL_SENT_KEY}).fetchone()
    if row is None:
        return False
    back = _ids_under(row["raw"], ADDED_BACK_KEY)
    back += [i for i in _deleted_accounts(row["raw"]) if i not in back]
    conn.execute(
        "UPDATE items SET raw = (raw - %s) || jsonb_build_object("
        "%s::text, '[]'::jsonb, %s::text, to_jsonb(%s::text[])) WHERE id=%s",
        (STILL_SENT_KEY, DELETED_ACCOUNTS_KEY, ADDED_BACK_KEY, back, child))
    return True


def _was_replaced(bank: dict) -> bool:
    """Whether a new link took over this disconnected bank's accounts
    (adopt.DONOR_RETIRED)."""
    return (bank["archived_reason"] or "").startswith("reconnected")


def _deleted_accounts(raw) -> list[str]:
    return _ids_under(raw, DELETED_ACCOUNTS_KEY)


def _ids_under(raw, key: str) -> list[str]:
    kept = raw.get(key) if isinstance(raw, dict) else None
    return [i for i in kept if isinstance(i, str)] \
        if isinstance(kept, list) else []


# Which accounts still wait for their first pull, kept on the bank's item
# (items.raw) as {account id: state}. The account's row alone cannot say:
# it is written before its transactions are, so a pull that stopped between
# the two, or one the bridge answered before the bank's rows were ready,
# would read as done and the days before the routine window never be
# fetched.
FIRST_PULL_KEY = "first_pull"
_OWED = "owed"       # no pull has finished for it: go deep
_EMPTY = "empty"     # pulled, and no row has ever come: go deep once one does

# An empty account's late rows can all be older than the routine window (a
# savings account that sees one deposit a quarter), and then no routine
# pull ever shows that they came. So while a bank has an empty account it is
# looked at in full again now and then; the day of the last full look is
# kept beside the marks.
FIRST_PULL_LOOK_KEY = "first_pull_looked"
FIRST_PULL_LOOK_DAYS = 7

# The bridge answers a token 24 times a day, which is one routine pull an
# hour. So the look IS that hour's pull, asked for once with the longer
# window, never a second request beside it. When it fails, the routine pull
# is made after all, and the bridge's row notes that this used the next
# hour's turn, which that hour's scheduled pull then gives up. A person's
# own "sync now" never does: it would look like a sync that did nothing.
TURN_TAKEN_KEY = "turn_taken_at"
TURN_TAKEN_FOR = dt.timedelta(minutes=90)


class _Marks(dict):
    """{child item id: {account id: state}}, and in `looked` the day each
    child was last pulled in full, as stored."""

    def __init__(self):
        super().__init__()
        self.looked: dict[str, str] = {}

    def raw(self, child: str) -> dict:
        """The child's items.raw."""
        if not self.get(child):
            return {}
        looked = self.looked.get(child)
        return {FIRST_PULL_KEY: self[child],
                **({FIRST_PULL_LOOK_KEY: looked} if looked else {})}


def _live_banks(conn, item_id: str) -> list[dict]:
    return conn.execute(
        "SELECT id, raw, resync_from FROM items "
        "WHERE aggregator='simplefin-org' AND starts_with(id, %s) "
        "AND COALESCE(status,'') != 'archived'", (item_id + ":",)).fetchall()


def _marks_of(raw) -> dict:
    kept = raw.get(FIRST_PULL_KEY) if isinstance(raw, dict) else None
    return kept if isinstance(kept, dict) else {}


def _looks_due(conn, item_id: str) -> list[str]:
    """The live banks holding an account no row has ever come for that were
    last looked at in full FIRST_PULL_LOOK_DAYS ago or more."""
    due = []
    for r in _live_banks(conn, item_id):
        if _EMPTY not in _marks_of(r["raw"]).values():
            continue
        try:
            last = dt.date.fromisoformat(r["raw"].get(FIRST_PULL_LOOK_KEY))
        except (TypeError, ValueError):
            last = None
        if last is None or (abs((dt.date.today() - last).days)
                            >= FIRST_PULL_LOOK_DAYS):
            due.append(r["id"])
    return due


def _stamp_looks(conn, banks: list[str], day: dt.date) -> None:
    conn.execute(
        "UPDATE items SET raw = raw || jsonb_build_object(%s::text, %s::text)"
        " WHERE id = ANY(%s) AND jsonb_typeof(raw) = 'object'",
        (FIRST_PULL_LOOK_KEY, day.isoformat(), banks))


def _turn_noted(conn, item_id: str) -> str | None:
    row = conn.execute("SELECT raw->>%s AS at FROM items WHERE id=%s",
                       (TURN_TAKEN_KEY, item_id)).fetchone()
    return (row["at"] or None) if row else None


def _give_up_a_taken_turn(conn, item_id: str) -> bool:
    """Whether the pull before this one used this one's request too. Asked
    once: the note is taken off. A bank waiting for days it is owed is
    never kept waiting by it."""
    noted = _turn_noted(conn, item_id)
    if noted is None:
        return False
    if any(r["resync_from"] or _OWED in _marks_of(r["raw"]).values()
           for r in _live_banks(conn, item_id)):
        return False
    conn.execute("UPDATE items SET raw = raw - %s WHERE id=%s",
                 (TURN_TAKEN_KEY, item_id))
    try:
        ago = (dt.datetime.now(dt.timezone.utc)
               - dt.datetime.fromisoformat(noted))
    except (TypeError, ValueError):
        return False
    return dt.timedelta(0) <= ago < TURN_TAKEN_FOR


def _first_pull_marks(conn, item_id: str, payload: dict,
                      child_of: dict[str, tuple[str, str]]) -> _Marks:
    """The marks of every live bank in the payload, a new bank's accounts
    and a known bank's new ones marked as owed. A disconnected bank is left
    out: nothing of it is stored."""
    children = {r["id"]: r for r in conn.execute(
        "SELECT id, status, raw FROM items WHERE starts_with(id, %s)",
        (item_id + ":",)).fetchall()}
    cache: dict[str, str] = {}
    ids = {a["id"]: stored_account_id(conn, str(a["id"]), cache)
           for a in payload.get("accounts") or []}
    stored = {r["id"] for r in conn.execute(
        "SELECT id FROM accounts WHERE id = ANY(%s)",
        (list(ids.values()),)).fetchall()}
    marks = _Marks()
    for a in payload.get("accounts") or []:
        child = child_of[a["id"]][0]
        known = children.get(child)
        if known is not None and known["status"] == "archived":
            continue
        if child not in marks:
            raw = (known["raw"] or {}) if known else {}
            kept = raw.get(FIRST_PULL_KEY)
            marks[child] = dict(kept) if isinstance(kept, dict) else {}
            if isinstance(raw.get(FIRST_PULL_LOOK_KEY), str):
                marks.looked[child] = raw[FIRST_PULL_LOOK_KEY]
        if known is None or ids[a["id"]] not in stored:
            marks[child].setdefault(str(a["id"]), _OWED)
    return marks


def _first_pull_since(conn, item_id: str, payload: dict,
                      since: dt.date | None,
                      child_of: dict[str, tuple[str, str]]
                      ) -> dt.date | None:
    """The deep first-pull date when an account in the payload still needs
    its first pull (see _first_pull_marks) and the requested window is
    shallower than that. None when none does, or when the caller already
    asked for a full/deep window. An account no row has ever come for asks
    only once the bridge sends one, so an account that is simply empty does
    not double every hourly pull (see _looks_due for the rest)."""
    if since is None:
        return None                       # unbounded pull is already deep
    deep = dt.date.today() - dt.timedelta(days=FIRST_PULL_DAYS)
    if since <= deep:
        return None                       # caller's window is deep enough
    marks = _first_pull_marks(conn, item_id, payload, child_of)
    for a in payload.get("accounts") or []:
        child = child_of[a["id"]][0]
        state = marks.get(child, {}).get(str(a["id"]))
        if state == _OWED or (state == _EMPTY and a.get("transactions")):
            return deep
    return None


def _first_pulls_done(conn, payload: dict, marks: _Marks,
                      child_of: dict[str, tuple[str, str]],
                      in_full: bool) -> None:
    """Settle the marks of the accounts this pull stored: gone for one the
    bridge sent rows for, else still waiting for its first row. `in_full`:
    this pull reached the whole first-pull window."""
    for a in payload.get("accounts") or []:
        child = child_of[a["id"]][0]
        waiting = marks.get(child, {})
        if str(a["id"]) in waiting:
            if a.get("transactions"):
                del waiting[str(a["id"])]
            else:
                waiting[str(a["id"])] = _EMPTY
    for child in marks:
        if in_full:
            marks.looked[child] = dt.date.today().isoformat()
        raw = jsonb(marks.raw(child))
        conn.execute(
            "UPDATE items SET raw=%s WHERE id=%s AND raw IS DISTINCT FROM %s",
            (raw, child, raw))


# How far before a disconnect a bank brought back by a new setup token
# reaches on its next pull, so the days either side of the gap overlap.
# The mark is items.resync_from. The migration that added that column
# describes only MX's reconnect door, which wrote it first; both
# aggregators write it now, each reading back only its own items.
RESYNC_OVERLAP = dt.timedelta(days=7)


def _resync_owed(conn, item_id: str, child_of: dict[str, tuple[str, str]]
                 ) -> tuple[dt.date | None, list[str]]:
    """The earliest day a bank brought back by a new token still needs, and
    which of its children asked — only those this payload actually
    carries. The bridge takes one start-date for every bank, so a gap owed
    to a bank the bridge no longer returns must not deepen every routine
    pull for ever; it waits until that bank is back in the payload."""
    rows = conn.execute(
        "SELECT id, resync_from FROM items WHERE aggregator='simplefin-org' "
        "AND starts_with(id, %s) AND resync_from IS NOT NULL "
        "AND COALESCE(status,'') != 'archived'",
        (item_id + ":",)).fetchall()
    if not rows:
        return None, []
    present = {child for child, _name in child_of.values()}
    owed = [r for r in rows if r["id"] in present]
    if not owed:
        return None, []
    return min(r["resync_from"] for r in owed), [r["id"] for r in owed]


def _write_bank_signed_balances(conn, account_id: str, bal, avail) -> None:
    """Store the bank-signed balances under the account's type AS IT IS
    NOW, decided in the statement that writes them.

    The sign the pull computes above comes from a read of the classified
    types taken at the start of the pull. A person classifying the account
    while the pull runs re-signs the stored balance in the classify
    statement; a balance this pull then wrote with the sign it chose from
    its earlier read would undo that, leaving a card read as an asset (or
    a deposit as a debt) until the next pull. Decided here, from the row's
    type at write time, the two orders give one answer: a classify that
    commits first is read here, and one that commits after re-signs what
    this wrote. A hidden account keeps no balance, as upsert_accounts
    keeps none."""
    bal = _finite_or_none(bal, account_id)
    avail = _finite_or_none(avail, account_id)
    conn.execute(
        "UPDATE accounts SET "
        "balance_current = CASE WHEN type = ANY(%(debt)s) "
        "    THEN -(%(bal)s::double precision) "
        "    ELSE %(bal)s::double precision END, "
        "balance_available = CASE WHEN type = ANY(%(debt)s) "
        "    THEN -(%(avail)s::double precision) "
        "    ELSE %(avail)s::double precision END "
        "WHERE id = %(id)s AND user_removed_at IS NULL",
        {"debt": list(DEBT_TYPES), "bal": bal, "avail": avail,
         "id": account_id})


def sync(conn, item_id: str, access_url: str, *, since: dt.date | None = None,
         institution_name: str = "SimpleFIN",
         account_types: dict[str, str] | None = None,
         transport=None, scheduled: bool = False) -> dict:
    """Full pull → normalized upserts. `account_types` = optional user
    classification {account_id: 'depository'|'credit'|...} from the setup
    wizard; unclassified accounts get the name heuristic.

    A routine (30-day) sync that meets a bank or an account still owed its
    first pull re-fetches ONCE with the deep first-pull window, so one
    added later at the bridge still gets its initial history. The
    upserts are idempotent, so the extra depth for already-known orgs in
    the same payload is harmless.

    `scheduled` is the hourly sweep's own pull: the only one that gives up
    its turn after a failed look (TURN_TAKEN_KEY). A pull somebody asked
    for is always made."""
    # the household's history window bounds a deep pull (the claim's first
    # pull, an unbounded one, a bank's first appearance), as it bounds a
    # Plaid link's backfill; a routine refresh is left as asked
    since = bound_first_pull(conn, since)
    # this pull rewrites the bridge's row, and one somebody asked for leaves
    # the turn to be given up to the scheduled pull after it
    turn_taken = None if scheduled else _turn_noted(conn, item_id)
    whole = bound_first_pull(
        conn, dt.date.today() - dt.timedelta(days=FIRST_PULL_DAYS))
    routine = since is not None and since > whole
    if scheduled and routine and _give_up_a_taken_turn(conn, item_id):
        return {"accounts": 0, "transactions": 0, "removed": 0,
                "skipped_import_duplicates": 0, "errors": []}
    try:
        payload = None
        looks = _looks_due(conn, item_id) if routine else []
        if looks:
            # Written before the request, as due again tomorrow: a look
            # that fails, or never returns, is not made again today.
            today = dt.date.today()
            _stamp_looks(conn, looks, today - dt.timedelta(
                days=FIRST_PULL_LOOK_DAYS - 1))
            try:
                payload = fetch(access_url, since=whole, transport=transport)
                since = whole
                _stamp_looks(conn, looks, today)
            except Exception as e:                   # noqa: BLE001
                if isinstance(e, httpx.HTTPStatusError) and \
                        e.response.status_code in (401, 403, 429):
                    raise        # the routine pull would be refused as well
                log.warning("SimpleFIN full look failed (%s); making the "
                            "routine pull", type(e).__name__)
                turn_taken = dt.datetime.now(dt.timezone.utc).isoformat()
        if payload is None:
            payload = fetch(access_url, since=since, transport=transport)
        child_of = _children(conn, item_id, payload, institution_name)
        deep = _first_pull_since(conn, item_id, payload, since, child_of)
        if deep is not None:
            deep = bound_first_pull(conn, deep)
            if since is not None and deep >= since:
                deep = None         # the window is no deeper than this pull
        # a bank a new token brought back reaches back over the time it was
        # disconnected, which the routine window never would
        owed, owed_items = _resync_owed(conn, item_id, child_of)
        # the bridge takes one start date for every bank, so the gap is
        # filled only as far back as the household's history window: past
        # it, every other bank's pre-window rows would land as well
        if owed is not None:
            owed = bound_first_pull(conn, owed)
        if (owed is not None and since is not None
                and owed < (deep or since)):
            deep = owed
        if deep is not None:
            payload = fetch(access_url, since=deep, transport=transport)
            child_of = _children(conn, item_id, payload, institution_name)
    except Exception as e:                       # noqa: BLE001
        log_sync(conn, item_id, 0, error=f"{type(e).__name__}: {e}")
        # mark the bridge AND its per-org child items (accounts hang off the
        # org items, and links health reads the account's own item) so a
        # dead token fails over immediately instead of after 48h stale.
        # A disconnected (archived) child or bridge keeps its status: an
        # error stamp would drop it out of the archived set the next good
        # pull skips, and that pull would bring the bank back with its
        # history. A restored shell keeps its status for the reason the
        # worker's own error write gives.
        conn.execute(
            "UPDATE items SET status=%s "
            "WHERE (id=%s OR starts_with(id, %s)) "
            "AND COALESCE(status,'') NOT IN ('archived', 'restored')",
            (f"error:{type(e).__name__}", item_id, item_id + ":"))
        raise
    # One SimpleFIN bridge token returns EVERY institution the user added
    # there — hanging them all under one item makes the first institution
    # swallow every other one's accounts. The bridge item keeps the
    # token + health; each org gets a child item (aggregator
    # 'simplefin-org', no token — the worker's sync loop skips it) and
    # accounts hang off their org, so the UI groups by real institution.
    upsert_item(conn, item_id, "simplefin", "SimpleFIN bridge", access_url,
                raw={TURN_TAKEN_KEY: turn_taken} if turn_taken else None,
                keep_archived=True)

    # a DISCONNECTED per-bank child stays disconnected: upsert_item resets
    # status='ok', so archived children must be skipped entirely (no item
    # resurrect, no accounts, no transactions) even though the bridge
    # payload still carries their data
    archived = {r["id"] for r in conn.execute(
        "SELECT id FROM items WHERE aggregator='simplefin-org' "
        "AND status='archived'").fetchall()}

    _note_deleted_accounts(conn, item_id, child_of)

    # the first pulls still owed, stored with the bank and settled only
    # after its transactions are
    first_pulls = _first_pull_marks(conn, item_id, payload, child_of)

    def _org_item(pid: str) -> str:
        child, name = child_of[pid]
        if child not in archived:
            upsert_item(conn, child, "simplefin-org", name, None,
                        raw=first_pulls.raw(child),
                        keep_archived=True)
        return child

    # user-classified accounts: persisted type wins over the name heuristic
    # (both for what upsert keeps and for the balance sign flip below)
    pinned = user_set_types(conn)
    accounts, txns = [], []
    pulled_ids: set[str] = set()
    org_of: dict[str, str] = {}
    renamed_ids: dict[str, str] = {}
    # the balances as the bank signed them, written last by
    # _write_bank_signed_balances, which decides the sign at write time
    bank_signed: dict[str, tuple[float | None, float | None]] = {}
    for a in payload.get("accounts") or []:
        # the bridge's id is any string; a comma would be refused by the
        # accounts table and fail this whole pull, so it is spelled the way
        # the account is stored (adopt.stored_account_id). The transaction
        # ids below keep the bridge's own spelling — they are what the next
        # pull dedups on.
        aid = stored_account_id(conn, str(a["id"]), renamed_ids)
        types = account_types or {}
        typ, sub = _classify(a, types.get(aid, types.get(a["id"])))
        bal = _amount(a.get("balance"))
        avail = _amount(a.get("available-balance"))
        bank_signed[aid] = (bal, avail)
        if pinned.get(aid, typ) in DEBT_TYPES:
            # SimpleFIN reports debt negative (a card's and a loan's alike);
            # the engine wants the amount owed positive
            bal = -bal if bal is not None else None
            avail = -avail if avail is not None else None
        org_of[aid] = _org_item(a["id"])
        # SimpleFIN has no mask field, but banks put the last-4 in the
        # account NAME ("Spending Account (1234)") — extract it, or the
        # cross-provider auto-link suggestions (mask + type match) can
        # never see a SimpleFIN account and duplicates go unnoticed
        name = a.get("name") or a["id"]
        digits = re.findall(r"\((\d{2,})\)", name)
        accounts.append(Account(
            id=aid, name=name, type=typ, subtype=sub,
            mask=digits[-1][-4:] if digits else None,
            balance_current=bal, balance_available=avail,
            currency=a.get("currency"),
            raw={k: v for k, v in a.items() if k != "transactions"}))
        for t in a.get("transactions") or []:
            # the FEED carried this row whatever happens below — recorded
            # before the date check so an undated-but-present pending is
            # never mistaken for one the source dropped
            if t.get("id"):
                pulled_ids.add(f"sfin:{a['id']}:{t['id']}")
            posted = t.get("posted") or t.get("transacted_at")
            if not posted:
                # legal for a SimpleFIN pending; epoch-0 would date it
                # 1970-01-01 and poison every "history starts" MIN(date)
                log.warning("SimpleFIN row skipped (no date): %s/%s",
                            a["id"], t.get("id"))
                continue
            # a timestamp beyond what the platform can convert (Overflow/
            # OSError) or a year the app cannot read (0001, 9999) is one bad
            # row: skip it rather than abort the pull or store a date every
            # later reader raises on
            try:
                posted_on = as_date(feed_dates.epoch_day(posted))
            except (TypeError, ValueError, OverflowError, OSError):
                # TypeError: a date that is a list or an object
                log.warning("SimpleFIN row skipped (date out of range): "
                            "%s/%s", a["id"], t.get("id"))
                continue
            # one row with no id or no usable amount is one skipped row:
            # raised out of here it would fail the pull for every bank on
            # the bridge, every hour, for as long as the row stays in the
            # window (the same isolation the MX syncer gives its rows)
            try:
                if (t.get("id") in (None, "")
                        or not key_fits(f"sfin:{a['id']}:{t['id']}")):
                    raise KeyError("id")
                amount = -float(t["amount"])     # bank sign → Plaid sign
                # a value too wide for a double raises OverflowError; one
                # that converts to infinity or past any real sum would fail
                # every cents conversion later in the pull
                if not math.isfinite(amount) or abs(amount) > MAX_AMOUNT:
                    raise ValueError("amount")
            except (KeyError, TypeError, ValueError, OverflowError):
                log.warning("SimpleFIN row skipped (no id or bad amount): "
                            "%s/%.80s", a["id"], t.get("id"))
                continue
            txns.append(Transaction(
                id=f"sfin:{a['id']}:{t['id']}",
                account_id=aid,
                date=posted_on,
                amount=amount,
                name=t.get("description") or "?",
                merchant_name=t.get("payee"),
                pending=bool(t.get("pending")),
                raw=t))
    accounts = [a for a in accounts if org_of[a.id] not in archived]
    txns = [t for t in txns if org_of.get(t.account_id) not in archived]
    for a in accounts:
        upsert_accounts(conn, org_of[a.id], [a])
        _write_bank_signed_balances(conn, a.id, *bank_signed[a.id])
    # reverse dedup: rows already covered by earlier FILE IMPORTS (window-
    # scoped, one-to-one — see base.ImportOverlapGuard) must not re-insert
    txns, skipped_imports = filter_import_duplicates(conn, txns)
    added = upsert_transactions(conn, txns)
    # the window this pull covered, against the whole first-pull window as
    # the household's history bounds it
    served = deep or since
    _first_pulls_done(conn, payload, first_pulls, child_of,
                      in_full=served is None or served <= whole)
    # SimpleFIN is a stateless full pull with no removal delta: a pending
    # hold the feed no longer carries was cancelled/expired at the bank —
    # retire it or it double-counts spend forever. The window is whatever
    # this pull actually covered; with no dated rows at all the window is
    # unknowable, so nothing is touched.
    eff_since = deep or since or (min((t.date for t in txns), default=None))
    retired = (reconcile_vanished_pendings(
        conn, [a.id for a in accounts], pulled_ids, "sfin:", eff_since)
        if eff_since else [])
    log_sync(conn, item_id, added, removed=len(retired))
    # stamp the per-institution child items too — the Accounts page
    # and the wizard show last-sync per CONNECTION (the org children), and
    # with only the bridge stamped every SimpleFIN bank read "never synced"
    per_child: dict[str, int] = {}
    for t in txns:
        cid = org_of.get(t.account_id)
        if cid:
            per_child[cid] = per_child.get(cid, 0) + 1
    removed_per_child: dict[str, int] = {}
    for r in retired:
        cid = org_of.get(r["account_id"])
        if cid:
            removed_per_child[cid] = removed_per_child.get(cid, 0) + 1
    for cid in set(org_of.values()) - archived:
        log_sync(conn, cid, per_child.get(cid, 0),
                 removed=removed_per_child.get(cid, 0))
    # the owner may have disconnected the bridge while this pull ran
    conn.execute("UPDATE items SET status='ok' WHERE id=%s "
                 "AND COALESCE(status,'') != 'archived'", (item_id,))
    if owed_items:
        # the gap is filled; later pulls go back to the usual window
        conn.execute("UPDATE items SET resync_from=NULL WHERE id = ANY(%s) "
                     "AND COALESCE(status,'') != 'archived'", (owed_items,))
    return {"accounts": len(accounts), "transactions": added,
            "removed": len(retired),
            "skipped_import_duplicates": skipped_imports,
            "errors": payload.get("errors") or []}
