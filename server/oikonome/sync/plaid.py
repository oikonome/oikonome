"""Plaid connector — an instance's own Plaid app, or a tenant's own
client_id/secret held in its config. Rules:
  * Plaid amounts are ALREADY the engine convention (positive = money out)
    — no flip, unlike SimpleFIN/CSV/OFX.
  * /transactions/sync cursor is persisted ONLY after full pagination —
    a mid-pagination failure must re-run the whole page set (Plaid's
    documented mutation-recovery rule).
  * removed transactions are flagged, never deleted.
  * category_override untouched; personal_finance_category → primary/
    detailed columns; full object in raw.

Credentials resolve per tenant: config plaid_client_id/plaid_secret (the
tenant's own keys) → env OIKONOME_PLAID_CLIENT_ID/SECRET (the instance's
keys). Environment via config/env plaid_env: production | sandbox.
"""

from __future__ import annotations

import hashlib
import logging
import datetime as dt
import math
import os
from ..envnum import env_flag
import time

import httpx
import psycopg

from ..engine import budget
from ..engine.compat import MAX_AMOUNT, as_date, jsonb
from .base import GONE_LEDGER_REASON, HISTORY_MONTHS, RELEASED_HOLD_DAYS, \
    RELINK_LEDGER_REASON, \
    Account, ImportOverlapGuard, Transaction, check_institution_cap, \
    filter_import_duplicates, get_access_token, instance_release_is_free, \
    log_sync, mark_removed, \
    upsert_accounts, upsert_item, upsert_transactions

log = logging.getLogger(__name__)

DAYS_REQUESTED = 730


def history_months_from_days(days) -> int | None:
    """The history choice an Item's stored ``days_requested`` came from
    (days_requested): 1, 3, 6 or 12 months, or None for everything — a
    window not made by this app (an Item older than the choice, a hand
    edit) reads as everything too, the widest it could be."""
    try:
        n = int(days)
    except (TypeError, ValueError, OverflowError):
        return None
    for months in HISTORY_MONTHS:
        if n == months * 31:
            return months
    return None


def days_requested(conn=None) -> int:
    """How much history a new link asks Plaid to backfill. A household that
    chose a shorter history window (Settings, the setup wizard) asks for
    that many months, counted generously at 31 days so the window's first
    month is never cut short; Plaid's own two-year ceiling still caps it.
    No tenant connection, or no choice made, keeps the full two years."""
    if conn is None:
        return DAYS_REQUESTED
    from .base import history_months_of
    row = conn.execute("SELECT config->'history_months' AS months"
                       "  FROM tenant_settings").fetchone()
    n = history_months_of({"history_months": row["months"]} if row else None)
    return DAYS_REQUESTED if n is None else min(DAYS_REQUESTED, n * 31)
ENV_URLS = {"production": "https://production.plaid.com",
            "sandbox": "https://sandbox.plaid.com"}
# Separately-billed per-Item subscriptions: requesting one attaches it.
BILLED_PRODUCTS = ("liabilities", "investments")
# The spelling that turns the extra products OFF. It is a WORD and not the
# empty string because compose declares every key it forwards, so a variable
# the operator left commented out reaches the container as "" — empty and
# absent are one state there, and only one of them can mean "off".
PRODUCTS_OPT_OUT = "none"
# The other settings beside this one are switched off with these words, so
# an operator writes them here too; they mean the same.
_OPT_OUT_WORDS = frozenset({PRODUCTS_OPT_OUT, "off", "0", "false", "no"})
# the settings already warned about: every sync reads this one
_products_warned: set[str] = set()


def _env_products() -> list[str] | None:
    """OIKONOME_PLAID_PRODUCTS_EXTRA as product names: None when it is not
    set, [] when it opts out. A name that is no billed product is left out
    and logged: sent on, Plaid would refuse every new bank link with an
    error that never names the setting."""
    raw = (os.environ.get("OIKONOME_PLAID_PRODUCTS_EXTRA") or "").strip()
    if not raw:
        return None
    if raw.lower() in _OPT_OUT_WORDS:
        return []
    names = [p.strip().lower() for p in raw.split(",") if p.strip()]
    unknown = [p for p in names if p not in BILLED_PRODUCTS]
    if unknown and raw not in _products_warned:
        _products_warned.add(raw)
        log.warning("OIKONOME_PLAID_PRODUCTS_EXTRA: ignored %s (it takes %s, "
                    "or %s)", ", ".join(unknown),
                    " and ".join(BILLED_PRODUCTS), PRODUCTS_OPT_OUT)
    return [p for p in BILLED_PRODUCTS if p in names]


def extra_products(conn=None) -> list[str]:
    """The non-transactions Plaid products an Item is linked with.

    Liabilities and Investments are separately-billed per-Item
    subscriptions, so attaching them is a policy decision an installed
    add-on may want to answer per household (``ext.gate.plaid_products``)
    — asked through that hook rather than against any table of its own, so
    core has nothing to keep in step with it. The failure mode when it goes
    wrong is silent: no holdings and no liability detail.

    Falls back to the OIKONOME_PLAID_PRODUCTS_EXTRA env (the
    per-deployment answer) when there's no tenant conn or the add-on
    defers. With OIKONOME_HOSTED unset, a variable nobody set means BOTH:
    this is the one answer the link doors and ``sync_products`` share, and
    that sync pulls liabilities and holdings on the instance's own Plaid
    account. A
    link that did not ask for consent while the sync asks for the product
    every day earns ADDITIONAL_CONSENT_REQUIRED on every Item, which the
    Accounts page then reports as "card due dates not shared" beside a grant
    button whose update session carried the same empty list — a prompt that
    could not be satisfied. ``OIKONOME_PLAID_PRODUCTS_EXTRA=none`` is the
    opt-out, and it silences the sync too, so the two halves cannot
    disagree."""
    if conn is not None:
        try:
            from .. import ext
            plan_products = ext.gate.plaid_products(conn)
            if plan_products is not None:
                return plan_products
        except Exception:                   # noqa: BLE001 — fall back to env
            pass
    # Empty and unset are ONE state here: compose materialises every key it
    # declares, so the documented self-host default — the variable left
    # commented out in the operator's .env — arrives as "". Same rule as
    # `envnum`: empty means "the code's default", and the opt-out is a word.
    named = _env_products()
    if named is None:
        return [] if env_flag("OIKONOME_HOSTED") else list(BILLED_PRODUCTS)
    return named


# Billed per request rather than attached to the Item, so no link asks
# consent for them and extra_products never lists them: Plaid's recurring
# streams (the nightly bills cross-check) and Enrich (imported history,
# person-initiated, inside its own monthly cap).
BILLED_PER_REQUEST = ("recurring", "enrich")


def plaid_product_allowed(conn, product: str) -> bool:
    """May this instance call the billed Plaid product `product` now?

    The ONE question every billed call asks before it goes out. The
    per-Item products follow ``extra_products`` exactly (link consent and
    sync must agree). The per-request ones are on unless the operator wrote
    the opt-out word, which promises nothing billed beyond transactions;
    a household setting or a plan may still narrow them further, never
    widen them past this. An unknown name raises: a new billed call must
    be named here, not slip through as "allowed"."""
    if product in BILLED_PRODUCTS:
        return product in extra_products(conn)
    if product in BILLED_PER_REQUEST:
        raw = (os.environ.get("OIKONOME_PLAID_PRODUCTS_EXTRA") or "").strip()
        return raw.lower() not in _OPT_OUT_WORDS
    raise ValueError(f"unknown billed Plaid product {product!r}")


class PlaidError(Exception):
    def __init__(self, payload: dict, status: int):
        self.code = payload.get("error_code", "UNKNOWN")
        self.type = payload.get("error_type", "UNKNOWN")
        self.message = payload.get("error_message", str(payload))
        # request_id is what Plaid support asks for — carry it on every
        # error so it lands in sync_log / logs alongside the failure
        self.request_id = payload.get("request_id")
        self.status = status
        rid = f" [request_id {self.request_id}]" if self.request_id else ""
        super().__init__(f"{self.code}: {self.message}{rid}")

    def public(self) -> dict:
        """The fields a link page may show: Plaid's own error code and
        message, and the request id support asks for. Built from the
        typed fields, never from the exception's text, so nothing about
        the transport or the stack rides along."""
        out = {"error": f"{self.code}: {self.message}", "error_code": self.code}
        if self.request_id:
            out["request_id"] = self.request_id
        return out


# The code a request that never got an answer from Plaid carries.
TRANSPORT_CODE = "HTTP_TRANSPORT"


class LinkRefused(ValueError):
    """A bank link the household may not keep: the institution cap, a
    repeated login, a bank-link hold, keys that changed mid-link, a row
    that would not save. `reason` is the sentence the page shows — a
    fixed, user-facing string chosen here, never exception text — so a
    link door answers with it rather than with str(e)."""
    def __init__(self, reason: str, kind: str | None = None):
        self.reason = reason
        # what refused it, for a caller that counts: "cap", "repeat"
        self.kind = kind
        super().__init__(reason)


class PlaidTransportError(PlaidError):
    """No answer from Plaid: the connection failed, was reset, or timed out.

    Raised by `Client.post` in place of the bare httpx error, so every
    caller that handles a Plaid failure handles this one too. A bare
    httpx error would bypass every `except PlaidError` in the link and
    sync paths: a timeout after the public token is exchanged would turn
    a link that created an Item into a 500, and a retry would re-exchange
    the single-use token and report a failed link.

    `sent` says whether the request may have reached Plaid (a read
    timeout, a reset mid-answer) as opposed to never connecting — a
    billed or state-changing call whose outcome is unknown is not the
    same as one that never left. The message names only the failure's
    kind: the httpx text carries hosts and addresses."""

    def __init__(self, exc: Exception):
        super().__init__({"error_code": TRANSPORT_CODE,
                          "error_type": "API_ERROR",
                          "error_message": "no answer from Plaid "
                                           f"({type(exc).__name__})"}, 0)
        self.cause = exc
        self.sent = not isinstance(exc, (httpx.ConnectError,
                                         httpx.ConnectTimeout,
                                         httpx.PoolTimeout))


def instance_env() -> str:
    """The instance's Plaid environment from OIKONOME_PLAID_ENV — exactly
    one of ENV_URLS' keys; unset or empty means production. Anything else
    is refused rather than read as production: a typo'd or retired name
    would otherwise send sandbox keys to production.plaid.com, where every
    link fails with an error that never mentions the environment."""
    raw = os.environ.get("OIKONOME_PLAID_ENV") or "production"
    if raw not in ENV_URLS:
        raise PlaidError({
            "error_code": "UNKNOWN_ENVIRONMENT", "error_type": "CONFIG",
            "error_message": "OIKONOME_PLAID_ENV must be one of: "
                             + ", ".join(ENV_URLS)
                             + f" (got {raw[:40]!r})"}, 0)
    return raw


def tenant_env(cfg: dict) -> str:
    """The environment a household's Plaid calls use: its own choice only
    alongside its own keys, otherwise the instance's. A restored export
    can carry plaid_env=sandbox (secrets are scrubbed on restore, this key
    is not), and production keys must never be sent to sandbox."""
    own = cfg.get("plaid_env") if cfg.get("plaid_client_id") else None
    return own if own in ENV_URLS else instance_env()


def _release_env(cfg: dict) -> str:
    """tenant_env for an /item/remove. A release must never wait on a
    configuration typo: an erasure or reset that could not release would
    wipe the only copy of the access token while the Item keeps billing. So
    an unrecognised instance value is logged and the documented default is
    used here, while every other Plaid call refuses it."""
    try:
        return tenant_env(cfg)
    except PlaidError as e:
        log.error("%s — releasing under the documented default, production",
                  e.message)
        return "production"


def credentials(conn) -> tuple[str, str, str]:
    """(client_id, secret, base_url) for the current tenant: BYO config
    first, product env second."""
    return _credentials(conn, tenant_env)


def _credentials(conn, env_of) -> tuple[str, str, str]:
    from ..db import crypto
    cfg = budget.load_config(conn)
    client_id = cfg.get("plaid_client_id") or os.environ.get("OIKONOME_PLAID_CLIENT_ID")
    # secret is encrypted at rest (Settings + connections-bundle import store
    # enc:v1:… ); decrypt on read. crypto.decrypt passes untagged values
    # through untouched, so env creds and legacy/dev-mode plaintext still work.
    secret = crypto.decrypt(conn, cfg.get("plaid_secret")) \
        or os.environ.get("OIKONOME_PLAID_SECRET")
    if not client_id or not secret:
        raise PlaidError({"error_code": "NO_CREDENTIALS", "error_type": "CONFIG",
                          "error_message": "no Plaid credentials configured"}, 0)
    return client_id, secret, ENV_URLS[env_of(cfg)]


class Client:
    """Thin Plaid HTTP client.

    COST RULE: NEVER call /transactions/refresh — Plaid bills each call
    PER REQUEST, on top of the per-Item subscription. Every sync,
    including any future "sync now" button, uses /transactions/sync only
    (included in the Transactions subscription). test_plaid_product_gating
    asserts this module has no code path touching the endpoint — keep it
    that way."""

    def __init__(self, client_id: str, secret: str,
                 base_url: str = ENV_URLS["production"], transport=None):
        self._auth = {"client_id": client_id, "secret": secret}
        self.base_url = base_url
        self._http = httpx.Client(base_url=base_url, transport=transport,
                                  timeout=httpx.Timeout(120, connect=10))

    def webhook_url(self) -> str:
        """The webhook to register on this client's Items, or "".

        The receiver (web/plaid_webhook.py) verifies every delivery with a
        key fetched under the INSTANCE's Plaid credentials — the only ones
        it has outside a tenant's context. An Item made under a tenant's own
        keys signs its webhooks with that tenant's Plaid account, so the
        receiver can never verify them and refuses each one: registering
        the URL there buys nothing but a steady stream of 401s at Plaid.
        Such Items stay on the poll."""
        url = os.environ.get("OIKONOME_PLAID_WEBHOOK_URL") or ""
        platform = os.environ.get("OIKONOME_PLAID_CLIENT_ID")
        if not url or not platform \
                or not os.environ.get("OIKONOME_PLAID_SECRET") \
                or self._auth["client_id"] != platform:
            return ""
        return url

    @classmethod
    def for_tenant(cls, conn, transport=None) -> "Client":
        cid, secret, url = credentials(conn)
        return cls(cid, secret, url, transport=transport)

    @classmethod
    def for_platform(cls, transport=None) -> "Client | None":
        """The instance's own keys (OIKONOME_PLAID_CLIENT_ID/SECRET), or
        None when it has none — for a link session made under them after
        the household's keys changed or went."""
        cid = os.environ.get("OIKONOME_PLAID_CLIENT_ID")
        secret = os.environ.get("OIKONOME_PLAID_SECRET")
        if not cid or not secret:
            return None
        return cls(cid, secret, ENV_URLS[_release_env({})],
                   transport=transport)

    @classmethod
    def for_release(cls, conn, transport=None) -> "Client":
        """for_tenant for a path that only releases Items (_release_env)."""
        cid, secret, url = _credentials(conn, _release_env)
        return cls(cid, secret, url, transport=transport)

    # RATE_LIMIT_EXCEEDED is the one error class Plaid documents as purely
    # transient on OUR side — brief in-run backoff beats failing the item
    # and waiting a whole poll cycle. Bounded (2 retries); everything else
    # (institution outages, re-auth states) is the hourly sweep's job.
    RETRY_SLEEPS = (1.0, 2.0)
    _sleep = staticmethod(time.sleep)                   # test-injectable

    def post(self, path: str, body: dict | None = None) -> dict:
        for attempt in range(len(self.RETRY_SLEEPS) + 1):
            try:
                r = self._http.post(path,
                                    json={**self._auth, **(body or {})})
            except httpx.TransportError as e:
                raise PlaidTransportError(e) from e
            try:
                payload = r.json()
            except ValueError:         # non-JSON body from a 502/504 gateway
                raise PlaidError({"error_code": f"HTTP_{r.status_code}",
                                  "error_type": "API_ERROR",
                                  "error_message": r.text[:200]},
                                 r.status_code)
            # 2xx: /user/create answers 201 Created
            if 200 <= r.status_code < 300:
                return payload
            err = PlaidError(payload, r.status_code)
            if err.type == "RATE_LIMIT_EXCEEDED" \
                    and attempt < len(self.RETRY_SLEEPS):
                self._sleep(self.RETRY_SLEEPS[attempt])
                continue
            raise err
        raise err                      # unreachable; keeps linters honest

    # -- linking ----------------------------------------------------------

    def create_hosted_link(self, tenant_id: str, *, client_name: str,
                           access_token: str | None = None,
                           account_selection: bool = False,
                           completion_redirect: str | None = None,
                           conn=None, multi_item: bool = False) -> dict:
        """Hosted Link session (no local web server needed). With an
        access_token, runs in update/re-auth mode;
        account_selection additionally shows the shared-accounts checklist,
        which is the ONLY lever that stops Plaid billing a per-account
        subscription product for an unwanted account — a local hide cannot
        change what the Item shares.

        `multi_item` (a new link only, never update mode) lets the person
        connect several banks before leaving Link: the token carries
        ``enable_multi_item_link`` and the household's Plaid user
        (sync/plaid_user.py). Whether the token really allows it is the
        answer's ``multi_item``: off by the deployment switch, with no
        Plaid user to be had, or refused by Plaid (asked once more as an
        ordinary token, so linking never breaks on it), it is False."""
        body = {
            "client_name": client_name,
            "language": "en",
            "country_codes": ["US"],
            "user": {"client_user_id": tenant_id},
            "hosted_link": {"url_lifetime_seconds": 1800},
        }
        if completion_redirect:
            body["hosted_link"]["completion_redirect_uri"] = completion_redirect
        # webhook-driven sync: when the deployment exposes the receiver
        # (web/plaid_webhook.py), every new/re-linked Item registers it —
        # SYNC_UPDATES_AVAILABLE then triggers a scoped sync instead of
        # waiting for the hourly poll. Unset = polling only (unchanged).
        webhook_url = self.webhook_url()
        if webhook_url:
            body["webhook"] = webhook_url
        if access_token:
            body["access_token"] = access_token
            if account_selection:
                body["update"] = {"account_selection_enabled": True}
            # an Item linked before a billed product was asked for has
            # no consent for it, and every later /liabilities/get answers
            # ADDITIONAL_CONSENT_REQUIRED forever — update mode is the only
            # door that can add the consent, so ask for it here. Only for
            # products the institution supports: unlike link creation's
            # required_if_supported_products, update mode hard-rejects an
            # unsupported one (INVALID_FIELD, e.g. investments at a
            # card-only issuer)
            extra = extra_products(conn)
            if extra:
                try:
                    item = self.get_item(access_token)
                    inst = self.get_institution(
                        item["item"]["institution_id"])
                    supported = set(
                        inst["institution"].get("products") or [])
                    extra = [p for p in extra if p in supported]
                except Exception:
                    # lookup failure keeps the full request — the Link
                    # error names the product, which beats silently never
                    # repairing a missing consent
                    pass
            if extra:
                body["additional_consented_products"] = extra
        else:
            body["products"] = ["transactions"]
            window = days_requested(conn)
            body["transactions"] = {"days_requested": window}
            # extra billed products attach only when extra_products says
            # so (an add-on's answer, or OIKONOME_PLAID_PRODUCTS_EXTRA).
            extra = extra_products(conn)
            if extra:
                body["required_if_supported_products"] = extra
            created, multi = self._create_new_link(body, conn, multi_item)
            # Plaid fixes the backfill here, once: the window this token
            # asked for is handed back so the session can carry it to the
            # exchange (link_item's window_asked). Read again at the
            # exchange, a history choice saved while Link was open would
            # be recorded for an Item that backfills the other window.
            if isinstance(created, dict):
                created = {**created, "days_requested": window,
                           "multi_item": multi}
            return created
        return self.post("/link/token/create", body)

    def _create_new_link(self, body: dict, conn,
                         multi_item: bool) -> tuple[dict, bool]:
        """/link/token/create for a new link: with several banks allowed
        when asked for and possible, else exactly `body`. Returns the
        answer and whether the token allows several banks."""
        from . import plaid_user
        user = (plaid_user.ensure(conn, self)
                if multi_item and conn is not None and plaid_user.enabled()
                else None)
        if not user:
            return self.post("/link/token/create", body), False
        uid, cuid = user
        try:
            got = self.post("/link/token/create",
                            {**body, "user": {"client_user_id": cuid},
                             "enable_multi_item_link": True,
                             "user_id": uid})
        except PlaidTransportError:
            raise
        except PlaidError as e:
            if e.status != 400:
                raise
            # a request Plaid refuses as asked (the multi-bank flag, a
            # user it no longer knows): the ordinary token is the request
            # every earlier link made, so it is asked for once more as that
            log.warning("plaid refused a several-bank link token (%s) — "
                        "asking for a one-bank token", e.code)
            created = self.post("/link/token/create", body)
            # the ordinary token went through, so it was the user (or the
            # flag) Plaid refused: twice in a row and the user is dropped
            plaid_user.note_outcome(conn, self, accepted=False)
            return created, False
        plaid_user.note_outcome(conn, self, accepted=True)
        return got, True

    def get_link_session(self, link_token: str) -> dict:
        return self.post("/link/token/get", {"link_token": link_token})

    def exchange_public_token(self, public_token: str) -> dict:
        return self.post("/item/public_token/exchange", {"public_token": public_token})

    # -- data (beyond balances/transactions) --------------------------------

    def get_item(self, access_token: str) -> dict:
        return self.post("/item/get", {"access_token": access_token})

    def remove_item(self, access_token: str) -> dict:
        """Releases the Item on Plaid's side — this is what frees a slot
        on limited plans; deleting locally alone never does."""
        return self.post("/item/remove", {"access_token": access_token})

    def get_institution(self, institution_id: str, *, branding: bool = False) -> dict:
        """`branding=True` asks for the optional metadata — logo (base64
        PNG), primary_color, url — for the Accounts page's institution
        chip; off by default because it makes the payload much larger."""
        body = {"institution_id": institution_id, "country_codes": ["US"]}
        if branding:
            body["options"] = {"include_optional_metadata": True}
        return self.post("/institutions/get_by_id", body)

    def get_transactions(self, access_token: str, start, end, *,
                         account_ids: list[str] | None = None,
                         count: int = 500, offset: int = 0) -> dict:
        """A page of the Item's history between two days, as Plaid holds
        it: a read out of Plaid's own copy, included in the Transactions
        subscription. It moves no sync cursor and forces no pull from the
        bank (see the cost rule above)."""
        options: dict = {"count": count, "offset": offset}
        if account_ids:
            options["account_ids"] = account_ids
        return self.post("/transactions/get", {
            "access_token": access_token,
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "options": options})

    def get_liabilities(self, access_token: str) -> dict:
        return self.post("/liabilities/get", {"access_token": access_token})

    def get_investment_holdings(self, access_token: str) -> dict:
        return self.post("/investments/holdings/get",
                         {"access_token": access_token})


def stamp_ledger_removed(item_id: str, reason: str) -> None:
    """Stamp plaid_item_ledger.removed_at/removed_reason for an Item just
    released at Plaid. Written via the ADMIN role — the ledger is append-only
    for the app role by design (migrate.py revokes app UPDATE). Best-effort:
    a ledger write must never fail the release it records. Idempotent via
    'removed_at IS NULL'. The documented audit invariant (rows without
    removed_at should match the live Plaid dashboard count) then holds on
    EVERY release path — reaper, user disconnect, and tenant erasure."""
    from ..db import tenancy
    try:
        admin = tenancy.admin_connect()
        try:
            # a repeat link's row keeps the reason it was written with
            # whichever path releases it: that reason is what keeps it out
            # of the institution cap (base.released_count)
            admin.execute(
                "UPDATE plaid_item_ledger SET removed_at=now(), "
                "removed_reason=CASE WHEN removed_reason IN (%s, %s, %s) "
                "THEN removed_reason ELSE %s END "
                "WHERE item_id=%s AND removed_at IS NULL",
                (REPEAT_LEDGER_REASON, RELINK_LEDGER_REASON,
                 OVERSHOOT_LEDGER_REASON, reason, item_id))
        finally:
            admin.close()
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid ledger removal stamp failed item=%s: %s",
                    item_id, e)


class ReleaseCount(int):
    """How many Items /item/remove actually released — an int, because the
    audit lines and every caller count it as one — that also carries what
    the count alone hid: how many Items there WERE (`expected`) and the ids
    of the ones that did not release (`failed_ids`). With only the number,
    a Plaid outage at delete-time would read as "released 0", the rows (and
    the only access tokens) would be wiped anyway, and the Items would keep
    billing with no in-DB handle. The failed ids ride into the
    pending-erasure marker."""
    expected: int = 0
    failed_ids: tuple = ()

    def __new__(cls, released: int, expected: int = 0,
                failed_ids: tuple | list = ()):
        self = super().__new__(cls, released)
        self.expected = int(expected)
        self.failed_ids = tuple(failed_ids)
        return self


def _release_client(conn) -> "Client":
    """The client a release path removes Items with: for_tenant, except
    that an unrecognised OIKONOME_PLAID_ENV falls back to the documented
    default (_release_env) instead of refusing the release."""
    try:
        return Client.for_tenant(conn)
    except PlaidError as e:
        if e.code != "UNKNOWN_ENVIRONMENT":
            raise
        return Client.for_release(conn)


def release_tenant_items(tenant_id, reason: str = "erasure") -> ReleaseCount:
    """Best-effort /item/remove for every Plaid Item of a tenant — the
    CCPA delete-account door and the admin console's tenant-delete call
    this BEFORE wiping rows, so no live access_token (and no Plaid
    billing) outlives the account. Includes archived items: a disconnect
    whose remove call failed still holds a token server-side, and
    /item/remove on an already-removed Item is a harmless error. Per-Item
    failures never raise — releasing must not block an erasure the user is
    owed — but a failure to even open the tenant connection DOES propagate:
    swallowed, it would read as ReleaseCount(0) with expected=0, which the
    caller cannot tell apart from "the tenant held no Items", and the wipe
    would go ahead with no failed-service marker. The caller's outer except turns the
    raise into plaid_failed='all'. The return is an int (released count)
    that also names the Items that did NOT release, so the caller can
    leave a retry handle before the wipe."""
    from ..db import tenancy
    released = 0
    failed: list = []
    conn = tenancy.tenant_connect(tenant_id)
    try:
        rows = conn.execute(
            "SELECT id FROM items WHERE aggregator='plaid' "
            "AND access_token IS NOT NULL").fetchall()
        if not rows:
            return ReleaseCount(0)
        try:
            client = _release_client(conn)
        except PlaidError:
            # no creds configured — nothing can be released, and every
            # Item that still holds a token is a straggler to report
            return ReleaseCount(0, len(rows), [r["id"] for r in rows])
        for r in rows:
            token = None
            try:
                token = get_access_token(conn, r["id"])
                if not token:
                    continue
                try:
                    client.remove_item(token)
                except PlaidError as e:
                    # already gone at Plaid = released, as on every other
                    # release path
                    if e.code != "ITEM_NOT_FOUND":
                        raise
                released += 1
                # stamp the audit ledger on the erasure release path too
                # (and on a data reset, which names itself as the reason)
                stamp_ledger_removed(r["id"], reason)
            except Exception as e:                         # noqa: BLE001
                failed.append(r["id"])
                log.warning("plaid release failed tenant=%s item=%s: %s",
                            tenant_id, r["id"], e)
                if token:
                    queue_release(tenant_id, r["id"], token, client, reason,
                                  getattr(e, "code", None)
                                  or type(e).__name__)
    finally:
        conn.close()
    return ReleaseCount(released, len(rows), failed)


# The reason a token is queued under while its link is still being saved:
# a hold, not a failed release. The link drops it once the Item is either
# in the items table or handed back; the nightly retry releases one only
# when it has outlived any link still in flight (jobs.reaper).
LINK_HOLD_REASON = "link-in-flight"


def _drop_link_hold(item_id: str) -> None:
    """Remove the in-flight hold queued for `item_id` once the link has
    settled it. Best-effort: a hold left behind for an Item the household
    holds is dropped by the nightly retry, which never releases a held
    Item."""
    from ..db import tenancy
    try:
        admin = tenancy.admin_connect()
        try:
            admin.execute("DELETE FROM plaid_release_queue WHERE item_id=%s "
                          "AND reason=%s", (item_id, LINK_HOLD_REASON))
        finally:
            admin.close()
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid link hold not cleared item=%s: %s", item_id, e)


def queue_release(tenant_id, item_id: str, token: str, client: "Client",
                  reason: str, error: str | None = None) -> bool:
    """Keep a failed release's access token, encrypted under the master
    key, in plaid_release_queue so the nightly retry
    (jobs.reaper.retry_queued_releases) can remove the Item later.

    The callers are about to delete the household's rows — the only other
    copy of the token — so without this one timeout at erasure time left
    the Item billing at Plaid with nothing anywhere able to remove it. The
    keys the Item was made under are recorded with it, because a token
    works only with them; a household's own secret is kept too (encrypted),
    since it is deleted along with the household. The retry first checks
    that no household still holds the Item, so a purge abandoned after its
    release does not lose a connection the household kept. Best-effort,
    never raises; True when the row was written."""
    from ..db import crypto, tenancy
    try:
        platform = os.environ.get("OIKONOME_PLAID_CLIENT_ID")
        cid = client._auth.get("client_id") or ""
        secret = None if platform and cid == platform \
            else crypto.encrypt_cp(client._auth.get("secret"))
        admin = tenancy.admin_connect()
        try:
            admin.execute(
                "INSERT INTO plaid_release_queue (item_id, tenant, "
                "access_token, client_id, secret, base_url, reason, "
                "last_error) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (item_id) DO UPDATE SET "
                "access_token=EXCLUDED.access_token, "
                "client_id=EXCLUDED.client_id, secret=EXCLUDED.secret, "
                "base_url=EXCLUDED.base_url, reason=EXCLUDED.reason, "
                "last_error=EXCLUDED.last_error",
                (item_id, str(tenant_id), crypto.encrypt_cp(token), cid,
                 secret, client.base_url, reason, (error or "")[:64]))
        finally:
            admin.close()
        return True
    except Exception as e:                                 # noqa: BLE001
        log.error("plaid release could not be queued for retry item=%s: "
                  "%s", item_id, e)
        return False


def release_live_items(tenant_id, reason: str) -> int:
    """/item/remove every LIVE Plaid Item of a tenant and archive the rows
    (status archived, archived_reason=reason, access_token cleared, slot
    ledger stamped) — the shape an instance needs when it must stop
    syncing a household but keep its books: the accounts and history
    stay, the connections are gone and stop billing,
    the Accounts page shows them as removed-pending-reconnect. Returns the
    number released; an Item that fails to release keeps its token so the
    reaper's straggler pass finds it. Never raises."""
    from ..db import tenancy
    released = 0
    try:
        conn = tenancy.tenant_connect(tenant_id)
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid release: no tenant connection for %s: %s",
                    tenant_id, e)
        return 0
    try:
        rows = conn.execute(
            "SELECT id FROM items WHERE aggregator='plaid' "
            "AND COALESCE(status,'') != 'archived' "
            "AND access_token IS NOT NULL").fetchall()
        if not rows:
            return 0
        try:
            client = _release_client(conn)
        except PlaidError:
            return 0
        for r in rows:
            try:
                token = get_access_token(conn, r["id"])
                if token:
                    try:
                        client.remove_item(token)
                    except PlaidError as e:
                        # Already gone at Plaid = released. A prior partial
                        # run (removed at Plaid, then the local UPDATE
                        # failed), a user's own disconnect, or a duplicate
                        # cancellation can all leave a token whose Item no
                        # longer exists; the sweep runs nightly, so treating
                        # that as a failure repeats forever and the row
                        # never converges to archived. Same tolerance as
                        # the reaper's release paths.
                        if e.code != "ITEM_NOT_FOUND":
                            raise
                conn.execute(
                    "UPDATE items SET status='archived', archived_reason=%s, "
                    "archived_at=now(), access_token=NULL WHERE id=%s",
                    (reason, r["id"]))
                stamp_ledger_removed(r["id"], reason)
                released += 1
            except Exception as e:                         # noqa: BLE001
                log.warning("plaid release (%s) failed tenant=%s item=%s: %s",
                            reason, tenant_id, r["id"], e)
    finally:
        conn.close()
    return released


# ---- normalization ---------------------------------------------------------

# The fields of a Plaid object that identify an account or a person, kept
# out of every raw the app stores: raw leaves the instance verbatim through
# /export and the portability archive, and nothing the app computes reads
# them. A loan's own number (account_number) and, on a student loan, the
# payment reference number, which is normally that same number; a
# mortgage's property address (the household's home); a transaction's
# account owner and an account's owners (names, addresses, phones). A check
# number stays: it is a ledger fact the app shows and searches. The ONE
# list: the write paths below, export.py on the way out, the restore and
# migration 214 for rows stored earlier all cut exactly these keys.
PLAID_RAW_IDENTIFIERS: tuple[str, ...] = (
    "account_number", "payment_reference_number", "property_address",
    "account_owner", "owners")


def scrub_raw(obj):
    """A stored raw without the PLAID_RAW_IDENTIFIERS keys at its top
    level; anything that is not an object passes through unchanged."""
    if not isinstance(obj, dict):
        return obj
    return {k: v for k, v in obj.items() if k not in PLAID_RAW_IDENTIFIERS}


def _norm_accounts(payload: dict) -> list[Account]:
    out = []
    for a in payload.get("accounts") or []:
        b = a.get("balances") or {}
        out.append(Account(
            id=a["account_id"], name=a.get("name") or a["account_id"],
            type=a.get("type") or "depository", subtype=a.get("subtype"),
            mask=a.get("mask"), balance_current=b.get("current"),
            balance_available=b.get("available"),
            currency=b.get("iso_currency_code"), raw=scrub_raw(a)))
    return out


def card_user_token(card_key: tuple[bytes, str], name) -> str | None:
    """The token of the cardholder `name` names under the household's
    secret (`card_key`: the secret and its key mark): "u:<mark>:<hmac>".
    The name folded for case and spaces is a local value only — it is
    never kept, logged or returned. None for no name."""
    import hashlib
    import hmac as _hmac

    from ..engine.people import fold
    if not isinstance(name, str):
        return None
    folded = fold(name)
    if not folded:
        return None
    secret, mark = card_key
    return f"u:{mark}:" + _hmac.new(
        secret, ("card_user|" + folded).encode("utf-8"),
        hashlib.sha256).hexdigest()[:32]


def _norm_txn(t: dict, card_key: tuple[bytes, str] | None = None
              ) -> Transaction:
    """One Plaid transaction as a row. With `card_key` (the household's
    secret and its mark), the cardholder Plaid names on it is kept as a
    token; without, the row has no card user."""
    pfc = t.get("personal_finance_category") or {}
    primary = pfc.get("primary")
    detailed = pfc.get("detailed")
    conf = pfc.get("confidence_level")
    return Transaction(
        id=t["transaction_id"], account_id=t.get("account_id"),
        date=as_date(t.get("date")),
        amount=t.get("amount"),               # Plaid sign IS the engine sign
        name=t.get("name") or "?",
        merchant_name=t.get("merchant_name"),
        pending=bool(t.get("pending")),
        category_primary=primary,
        category_detailed=detailed,
        # Immutable-by-us mirror of PFC (sync refreshes; seed/LLM do not)
        category_plaid=primary,
        category_plaid_detailed=detailed,
        category_plaid_confidence=conf,
        raw=scrub_raw(t),
        card_user=(card_user_token(card_key, t.get("account_owner"))
                   if card_key else None))


# ---- item lifecycle --------------------------------------------------------


def link_lock(conn) -> None:
    """Take the per-tenant lock a new Item's row is written under, for the
    rest of the caller's transaction. The doors that swap or clear the
    household's Plaid keys take it too: an access token works only with the
    client that minted it, so a key swap landing between a link's token
    exchange and its insert would leave a token nothing can sync or release.
    Serialised, either the Item is in the table before the swap looks for
    live connections, or the link sees the keys it exchanged under are gone
    and hands the Item back."""
    tid = conn.execute(
        "SELECT current_setting('app.tenant_id', true) AS t"
    ).fetchone()["t"]
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                 (f"oikonome:instcap:{tid}",))


def _keys_unchanged(conn, client: "Client") -> bool:
    """True while the household's Plaid credentials are still the ones
    `client` was built from."""
    try:
        cid, _, url = credentials(conn)
    except PlaidError:
        return False
    return cid == client._auth["client_id"] and url == client.base_url


# What a link refused as a second copy of a connection already here says.
ALREADY_LINKED = ("this bank is already connected, with the same accounts — "
                  "the second connection was not kept. To repair the one "
                  "you have, use Reconnect on it")

# What a repeat of a held login says once the household has used up its
# refused repeats for the window: it was exchanged (so it could be handed
# back) and found to be a repeat, and from here on it holds a place under
# the cap like any refused link.
TOO_MANY_REPEATS = ("this bank is already connected, and the second "
                    "connection was not kept — too many repeated bank links "
                    "were made this month, so linking it again will not "
                    "help. To repair the one you have, use Reconnect on it")

# The same two sentences for several banks at once (a session's summary
# groups banks refused for one reason).
PLURAL_REASONS = {
    ALREADY_LINKED: ("these banks are already connected, with the same "
                     "accounts — the second connections were not kept. To "
                     "repair the ones you have, use Reconnect on them"),
    TOO_MANY_REPEATS: ("these banks are already connected, and the second "
                       "connections were not kept — too many repeated bank "
                       "links were made this month, so linking them again "
                       "will not help. To repair the ones you have, use "
                       "Reconnect on them"),
}

# How many freshly linked banks a household may have handed back in a day
# (refused at the cap, as a repeat, past a session's room) before new
# bank links are refused until the day is out — and before a several-bank
# session still open keeps any more of the banks it brings (each is handed
# back as it arrives, and several banks per sign-in pause). Each is a real
# Item at Plaid for the minutes before it is removed. Plaid's own "add
# another bank" cannot be stopped from here, so this bounds what a sitting
# can KEEP and when the next one may start, not how many banks a person
# signs in to inside a window already open.
HANDED_BACK_PER_DAY = 6
TOO_MANY_HANDED_BACK = ("Too many banks were linked and handed back today — "
                        "connect more banks tomorrow")


def handed_back_today(conn, tenant_id: str | None = None) -> int:
    """Freshly linked banks this household had handed back in the last
    day (the ledger's refusal reasons). A failed read counts none."""
    try:
        if tenant_id is None:
            tenant_id = conn.execute(
                "SELECT current_setting('app.tenant_id', true) AS t"
            ).fetchone()["t"]
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM plaid_item_ledger WHERE tenant = %s "
            "AND created_at >= now() - interval '24 hours' "
            "AND (removed_reason IN (%s, %s) "
            "     OR removed_reason LIKE 'link refused%%')",
            (tenant_id, REPEAT_LEDGER_REASON, "overshoot")).fetchone()
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid handed-back count failed: %s", e)
        return 0
    return int(row["n"])

# The ledger reason a refused repeat link's Item is written with. Plaid
# created (and bills) the Item, so it stays in the slot ledger; but the
# household reached for nothing new, so it holds no place under the
# institution cap (base.released_count leaves it out).
REPEAT_LEDGER_REASON = "repeat"

# How many refused repeats a household may make inside REPEAT_WINDOW_HOURS
# that hold no place under the institution cap. Each refused repeat is an
# Item Plaid created and bills for the month, so the window is the hold's
# own (RELEASED_HOLD_DAYS): a day's window would refill every morning and
# let a client a few repeats a day run a month's bill past the cap that
# never moves. Past the limit a repeat is
# still exchanged and handed back (an unexchanged token's Item could never
# be removed), but it is ledgered as an ordinary refusal, which holds its
# place for RELEASED_HOLD_DAYS — so a client stuck relinking the same login
# runs into the cap instead of minting billed Items without end.
REPEAT_LIMIT = 3
REPEAT_WINDOW_HOURS = RELEASED_HOLD_DAYS * 24

# The ledger reason of a bank handed back because a several-bank session
# went past the institution cap. Handed back within minutes and never
# synced, it holds no place under the cap (base.released_count) — the
# household did not churn a connection, it reached one bank too far in one
# sitting. Bounded: past OVERSHOOT_FREE_LIMIT such refusals inside the
# hold window (RELEASED_HOLD_DAYS) a cap refusal is ledgered as an
# ordinary one again, so repeated sessions past the cap hold places.
OVERSHOOT_LEDGER_REASON = "overshoot"
OVERSHOOT_FREE_LIMIT = 2


def _overshoot_free(conn, tenant_id: str) -> bool:
    """True while the household has had fewer than OVERSHOOT_FREE_LIMIT
    banks handed back as a session's overshoot inside the hold window. A
    ledger hiccup reads as no allowance: the ordinary hold is the safe
    side."""
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM plaid_item_ledger WHERE tenant = %s "
            "AND removed_reason = %s "
            "AND created_at >= now() - make_interval(days => %s)",
            (tenant_id, OVERSHOOT_LEDGER_REASON,
             RELEASED_HOLD_DAYS)).fetchone()
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid overshoot count failed: %s", e)
        return False
    return int(row["n"]) < OVERSHOOT_FREE_LIMIT


def repeats_exhausted(conn, tenant_id: str | None = None) -> bool:
    """True when the household has had REPEAT_LIMIT links refused as a
    repeat of a connection it already holds inside the window. The ledger
    is the record: each refused repeat wrote a row with
    REPEAT_LEDGER_REASON. Best-effort reads count as not exhausted — a
    ledger hiccup must not refuse a real link."""
    try:
        if tenant_id is None:
            tenant_id = conn.execute(
                "SELECT current_setting('app.tenant_id', true) AS t"
            ).fetchone()["t"]
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM plaid_item_ledger "
            "WHERE tenant = %s AND removed_reason = %s "
            "AND created_at >= now() - make_interval(hours => %s)",
            (tenant_id, REPEAT_LEDGER_REASON,
             REPEAT_WINDOW_HOURS)).fetchone()
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid repeat-link count failed: %s", e)
        return False
    return int(row["n"]) >= REPEAT_LIMIT


# A held connection in one of these states is not one a fresh link can
# repeat: the person withdrew consent (or never granted the accounts), and
# a fresh link is the only way back, so it must be kept. A login that only
# needs signing in again (ITEM_LOGIN_REQUIRED and the like) still counts as
# held — Reconnect repairs that one in place.
_FRESH_LINK_CODES = frozenset({"USER_PERMISSION_REVOKED",
                               "ACCESS_NOT_GRANTED"})


def _relinkable(status: str | None) -> bool:
    """True when a connection's status says only a fresh link restores it."""
    st = (status or "").strip()
    if not st:
        return False
    if status_kind(st) == "gone":
        return True
    code = _WEBHOOK_WORDS.get(st) or (
        st.split(":", 1)[1] if st.startswith("error:") else st.upper())
    return code in _FRESH_LINK_CODES


def _live_items(conn, item_id: str, inst_id: str,
                ignore: str | None = None) -> list[dict]:
    """The household's other Plaid Items at `inst_id` that a fresh link
    could repeat: holding a token, not archived, consent not withdrawn.
    `synced` says whether any of its accounts are stored yet. `ignore` is
    the Item a relink is replacing: the new login IS that login, on
    purpose, and is released the moment the new Item is saved."""
    rows = conn.execute(
        "SELECT i.id, i.status, i.webhook_status, EXISTS (SELECT 1 FROM "
        "accounts a WHERE a.item_id = i.id) AS synced FROM items i "
        "WHERE i.aggregator='plaid' AND i.id<>%s "
        "AND i.institution_id=%s "
        "AND COALESCE(i.access_token,'')<>'' "
        "AND COALESCE(i.status,'') <> 'archived' "
        "AND i.id IS DISTINCT FROM %s",
        (item_id, inst_id, ignore)).fetchall()
    return [dict(r) for r in rows
            if not _relinkable(r["status"])
            and not _relinkable(r["webhook_status"])]


def _masked_accounts(client: "Client", token: str) -> list:
    """(type, mask) of every masked account Plaid reports for a token.

    A list, not a set: two accounts sharing a type and a mask must stay
    two, or a check that asks whether a mask names ONE account (the
    unknown-type fallback of the repeat check) would see one and call it
    unique where adoption refuses to pair it."""
    return [(a.type, a.mask) for a in _norm_accounts(
        client.post("/accounts/get", {"access_token": token})) if a.mask]


def _repeat_inputs(conn, client: "Client", access_token: str,
                   item_id: str, inst_id: str,
                   ignore: str | None = None) -> dict | None:
    """What the repeat check needs from Plaid, gathered BEFORE the link
    lock is taken — so no other link or key swap in the household waits on
    Plaid's network time. None when the link cannot be a repeat (no
    institution). Otherwise {"token": the new Item's token, "fresh": its
    masked (type, mask) list, or None while nothing here made it worth
    asking, "held": {item id: (type, mask) list}} for held Items whose first
    sync has not landed. Plaid is asked only when the institution already
    has a live Item here. Any trouble reads as "not a repeat"."""
    if not inst_id:
        return None
    ctx = {"token": access_token, "fresh": None, "held": {}}
    try:
        with conn.transaction():
            live = _live_items(conn, item_id, inst_id, ignore)
    except Exception as e:                               # noqa: BLE001
        log.warning("plaid link: repeat check skipped item=%s: %s",
                    item_id, e)
        return None
    if live:
        _fetch_held(conn, client, ctx,
                    [r["id"] for r in live if not r["synced"]])
    return ctx


def _fetch_held(conn, client: "Client", ctx: dict, ids) -> None:
    """Outside the link lock: ask Plaid for the new Item's accounts (once)
    and for those of held Items whose first sync has not landed. An answer
    that cannot be had counts as no accounts, so it never refuses a link
    and is never asked twice."""
    if ctx["fresh"] is None:
        try:
            ctx["fresh"] = _masked_accounts(client, ctx["token"])
        except Exception as e:                           # noqa: BLE001
            log.warning("plaid link: new item accounts unread: %s", e)
            ctx["fresh"] = []
    if not ctx["fresh"]:
        return
    for iid in ids:
        ctx["held"].setdefault(iid, [])
        try:
            token = get_access_token(conn, iid)
            if token:
                ctx["held"][iid] = _masked_accounts(client, token)
        except Exception as e:                           # noqa: BLE001
            log.warning("plaid link: held item accounts unread item=%s: "
                        "%s", iid, e)


def _already_linked(conn, item_id: str, inst_id: str,
                    ctx: dict | None, ignore: str | None = None):
    """Under the link lock, and without calling Plaid: does the new Item
    repeat a login this household already holds?

    The rule: the new Item is a repeat when EVERY masked account it holds
    is already held at the same institution by another live Plaid Item
    (same type and mask). A login that brings even one account not held
    here is kept — a spouse's login sharing a joint account with the first
    is a different login, and its copy of the joint account is offered
    for linking as one account (account_links), never refused.

    * Live: holding a token, not archived, consent not withdrawn. An Item
      whose consent was revoked (or whose accounts were never granted), or
      that is gone at Plaid, is repaired only by a fresh link, so it does
      not count. One that needs signing in again does — Reconnect fixes it.
    * A held account the person removed still counts as held: the login
      it came through is here.
    * A type the person reclassified by hand no longer says what Plaid
      calls the account, so a held account is compared by the bank's own
      type (`adopt.feed_identity`, read from the feed's raw record). Where
      that is unknown the mask alone decides, and only when it names one
      account on each side.
    * Accounts without a mask are never compared.
    * A held Item whose first sync has not landed is judged by the
      accounts Plaid reported for it before the lock (`ctx["held"]`).

    Returns True (repeat), False (keep), or a list — the ids of live,
    unsynced Items not yet asked of Plaid (empty when only the new Item's
    accounts are missing, because nothing was held when `ctx` was
    gathered): the caller fetches those outside the lock and asks again.
    That second look is what catches two taps on the same link, the
    second waiting on the lock while the first commits."""
    if not ctx or not inst_id:
        return False
    live = _live_items(conn, item_id, inst_id, ignore)
    if not live:
        return False
    if ctx["fresh"] is not None and not ctx["fresh"]:
        return False
    missing = [r["id"] for r in live
               if not r["synced"] and r["id"] not in ctx["held"]]
    if missing or ctx["fresh"] is None:
        return missing
    from .adopt import feed_identity
    held: set = set()
    untyped: list = []
    for iid in (r["id"] for r in live if not r["synced"]):
        held |= set(ctx["held"].get(iid, ()))
    ids = [r["id"] for r in live if r["synced"]]
    if ids:
        for r in conn.execute(
                "SELECT type, mask, type_user_set, raw->>'type' AS feed_type "
                "FROM accounts "
                "WHERE item_id = ANY(%s) AND COALESCE(mask,'')<>''",
                (ids,)).fetchall():
            typ, mask = feed_identity(r)
            if typ is None:
                untyped.append(mask)
            else:
                held.add((typ, mask))
    fresh_masks = [m for _t, m in ctx["fresh"]]

    def covered(acct) -> bool:
        typ, mask = acct
        if ((typ or "").strip().lower(), mask) in held:
            return True
        # a held account whose bank type is unknown answers for a mask
        # only when the mask names one account on each side — the same
        # fallback adoption pairs by (`adopt.pair_accounts`)
        return untyped.count(mask) == 1 and fresh_masks.count(mask) == 1
    return all(covered(acct) for acct in ctx["fresh"])


class _RepeatRefetch(Exception):
    """Raised inside the link lock to leave it, fetch the accounts of held
    Items the repeat check has not seen yet, and take it again."""

    def __init__(self, item_ids):
        super().__init__("held items to fetch")
        self.item_ids = item_ids


def _is_days(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _same_accounts(conn, client: "Client", access_token: str,
                   old_id: str) -> bool:
    """Every masked account the new token reports is held by `old_id`
    (same type and mask). A Plaid failure here is no evidence."""
    try:
        fresh = set(_masked_accounts(client, access_token))
    except PlaidError:
        return False
    if not fresh:
        return False
    # held accounts by the bank's type: one the person retyped by hand
    # still answers for the feed's word; one whose bank type is unknown
    # answers for nothing, so it can only keep the old Item, never release it
    from .adopt import feed_identity
    held = set()
    for r in conn.execute(
            "SELECT type, mask, type_user_set, raw->>'type' AS feed_type "
            "FROM accounts WHERE item_id=%s AND COALESCE(mask,'')<>''",
            (old_id,)).fetchall():
        typ, mask = feed_identity(r)
        if typ is not None:
            held.add((typ, mask))
    return {((t or "").strip().lower(), (m or "").strip())
            for t, m in fresh} <= held


# A status a login can no longer get past: Plaid's login-required, the
# consent codes only a fresh link restores, and an Item that is gone. The
# other re-auth words (new accounts available, consent expiring soon,
# disconnect pending) ride on Items that still sign in and sync, so they
# never make a connection "dead" for the moved-login test.
_MOVED_LOGIN_CODES = frozenset({"ITEM_LOGIN_REQUIRED"}) | _FRESH_LINK_CODES


def _cannot_sign_in(status: str | None) -> bool:
    """True when `status` (an Item's own, or the webhook's) says the login
    is dead: only a fresh sign-in brings the connection back."""
    st = (status or "").strip()
    if not st:
        return False
    if status_kind(st) == "gone":
        return True
    code = _WEBHOOK_WORDS.get(st) or (
        st.split(":", 1)[1] if st.startswith("error:") else st.upper())
    return code in _MOVED_LOGIN_CODES


def _moved_login(conn, client: "Client", access_token: str, inst_id: str,
                 only: str | None = None) -> str | None:
    """The connection a sign-in at ANOTHER bank continues, if any.

    Banks merge, and a card book moves to the buyer's login: the person's
    old connection stops signing in,
    and the only way forward is a fresh link at the new bank — which Plaid
    sees as a different institution, so nothing here would otherwise tie
    the two together. Left alone the new link mints a second copy of the
    same account and backfills two years of charges the old one already
    holds.

    So a new login is the old connection MOVED when, and only when:

    * the old connection is a Plaid Item here at a different institution
      that can no longer sign in: its status, or the webhook's, carries a
      code only a fresh login clears (login required, consent revoked or
      never granted) or says the Item is gone. Not the flags a working
      Item wears while it syncs (new accounts available, consent expiring,
      disconnect pending) — a connection that still signs in is never
      adopted away from, whatever a new login shows;
    * the masked accounts line up: EVERY account of the old connection
      the person still keeps reappears at the new login (type and mask;
      an account whose type the person set by hand is compared by the
      bank's type, and the pairing is `adopt.pair_accounts` itself, so a
      connection released here is one adoption carries over whole; one
      they removed by hand is not part of the connection — adoption skips
      it too). Extra
      accounts at the new bank (the buyer's own) do not break it; a kept
      account the new login does not show does — a connection that still
      serves an account elsewhere is not moved, and the new bank is an
      ordinary add;
    * exactly one old connection matches. Two would mean a coincidence of
      masks, and welding the wrong history onto a live feed is far worse
      than the duplicate account a person can merge by hand.

    `only` restricts the search to one Item (the relink door's binding).
    Plaid is asked for the new login's accounts only when a candidate
    exists. Any trouble reads as "nothing moved"."""
    if not inst_id:
        return None                 # another bank cannot be told from this one
    rows = conn.execute(
        "SELECT i.id, i.status, i.webhook_status FROM items i "
        "WHERE i.aggregator='plaid' "
        "AND COALESCE(i.status,'') <> 'archived' "
        "AND COALESCE(i.access_token,'') <> '' "
        "AND i.institution_id IS NOT NULL AND i.institution_id <> %s "
        "AND (%s::text IS NULL OR i.id = %s::text)",
        (inst_id, only, only)).fetchall()
    dead = [r["id"] for r in rows
            if _cannot_sign_in(r["status"])
            or _cannot_sign_in(r["webhook_status"])]
    if not dead:
        return None
    from .adopt import pair_accounts
    try:
        # a list (as `_masked_accounts` keeps too): two accounts at the new
        # login sharing a type and a mask must stay two, or the pairing
        # below would see one and call it unique where adoption refuses
        fresh = [{"type": a.type, "mask": a.mask} for a in _norm_accounts(
            client.post("/accounts/get", {"access_token": access_token}))
            if a.mask]
    except PlaidError:
        return None
    if not fresh:
        return None
    matched = []
    for old_id in dead:
        held = conn.execute(
            "SELECT id, type, mask, type_user_set, raw->>'type' AS feed_type "
            "FROM accounts "
            "WHERE item_id=%s AND COALESCE(mask,'')<>'' "
            "AND user_removed_at IS NULL", (old_id,)).fetchall()
        # the identity rule adoption carries the accounts over by: a
        # connection released here whose accounts adoption would then
        # leave behind strands their history on a released Item
        paired = {c["id"] for _a, c in pair_accounts(held, fresh)}
        if held and all(r["id"] in paired for r in held):
            matched.append(old_id)
    if len(matched) != 1:
        if matched:
            log.info("link at %s matches %d dead connections by mask — "
                     "none carried over", inst_id, len(matched))
        return None
    log.info("link at %s continues the connection item=%s (login moved "
             "banks): its accounts are carried over", inst_id, matched[0])
    return matched[0]


def _gone_at_plaid(conn, item_id: str) -> bool:
    row = conn.execute(
        "SELECT COALESCE(NULLIF(status, 'ok'), webhook_status) AS status "
        "FROM items WHERE id=%s", (item_id,)).fetchone()
    return row is not None and status_kind(row["status"]) == "gone"


def place_freed(conn, item_id: str) -> int:
    """How many places under the institution cap a link replacing this Item
    frees: 1, except where the Item is gone at Plaid and the household has
    had its full set of free replacements. Its release then holds the place
    it gives up (base.released_count), as it would had the nightly pass
    found the bank gone first."""
    return int(not _gone_at_plaid(conn, item_id)
               or instance_release_is_free(conn))


def _settle_relink(conn, old_id: str, new_id: str, same_bank: bool) -> None:
    """The new Item is held: release the one it replaces (the same bank,
    or a login that moved banks — `_moved_login`) under the relink reason,
    or under the nightly pass's own when it is gone at Plaid (that one is
    bounded: a bank that dies again and again is billed again every time),
    or leave it live (another bank — an ordinary add).
    Either way the binding on the old row is spent. The old Item's
    accounts come across to the new one at its first pull (adopt), which
    is why the release comes first: adoption takes from a tokenless Item.
    A release Plaid did not confirm keeps the token for the nightly retry
    and archives the row (disconnect_item), so no two Items sync at once.
    Best-effort: the new link is already live, nothing here may fail it."""
    from .base import disconnect_item
    reason = RELINK_LEDGER_REASON
    try:
        if same_bank:
            # read first: the release overwrites the status
            if _gone_at_plaid(conn, old_id):
                reason = GONE_LEDGER_REASON
            # the old Item names its replacement, so adoption at the new
            # Item's first pull takes from THIS archived donor even when
            # the release left it its token (adopt._candidates)
            conn.execute(
                "UPDATE items SET raw = COALESCE(raw,'{}'::jsonb) || %s "
                "WHERE id=%s", (jsonb({"relinked_by": new_id}), old_id))
            r = disconnect_item(conn, old_id, reason=reason)
            if r.get("release_failed"):
                # archived locally with its token kept for the nightly
                # retry (disconnect_item); the ledger gets its reason NOW,
                # so the retry's own stamp does not replace it and a swap
                # is never counted as a disconnect
                log.warning("relink: Plaid did not confirm the release of "
                            "item=%s (replaced by %s); retry queued",
                            old_id, new_id)
                stamp_ledger_removed(old_id, reason)
        else:
            log.info("relink of item=%s linked another bank (%s): the old "
                     "connection stays", old_id, new_id)
        conn.execute(
            "UPDATE items SET raw = COALESCE(raw,'{}'::jsonb) - 'relink_session' "
            "WHERE id=%s", (old_id,))
    except Exception as e:                               # noqa: BLE001
        log.warning("relink settle failed old=%s new=%s: %s", old_id, new_id, e)
        if same_bank:
            # never two live Items of one login: archive the old one the
            # way a failed disconnect does, and the reaper retries its
            # release
            try:
                conn.execute(
                    "UPDATE items SET status='archived', "
                    "archived_reason='disconnect-release-failed', "
                    "archived_at=COALESCE(archived_at, now()), "
                    "raw = COALESCE(raw,'{}'::jsonb) - 'relink_session' "
                    "WHERE id=%s", (old_id,))
                stamp_ledger_removed(old_id, reason)
            except Exception as e2:                      # noqa: BLE001
                log.warning("relink archive fallback failed old=%s: %s",
                            old_id, e2)


def link_item(conn, public_token: str, institution_name: str = "",
              link_session_id: str | None = None, transport=None,
              outcome: dict | None = None, on_saved=None,
              first_sync: bool = True,
              window_asked: int | None = None,
              relink_of: str | None = None,
              several: bool = False, client: "Client | None" = None) -> str:
    """Exchange a public token (from a completed Link session) → item row
    (access token encrypted at rest) → first sync. With no caller-supplied
    institution_name, resolves the real name via /item/get +
    /institutions/get_by_id — best-effort, falls back to 'Plaid'.

    What the caller can rely on, because a public token is single-use:

    * PlaidError (a transport failure included) before or AT the
      exchange — nothing was created that this instance can see; the
      exchange may be tried again only when the error is a
      PlaidTransportError (Plaid's answer was lost, so it is unknown
      whether the token was spent).
    * ValueError — the exchange succeeded but the Item could not be kept
      (the institution cap, a key swap, a bank-link hold, a repeat of a
      login already held, or the row failing to save); it has been handed
      back to Plaid already. Every refusal comes AFTER the exchange: an
      Item whose token was never exchanged could never be removed.
    * A return — the Item is in the items table. Nothing after the
      insert can fail the link: the first sync, the products pull, the
      branding and the slot ledger are each best-effort, and
      ``outcome["first_sync"]`` says whether the first pull landed
      ("ok") or is left to the hourly sync ("pending").

    ``on_saved(item_id)`` is called the moment the items row commits,
    before the first sync: a caller that records the token's outcome there
    has a record even if this process dies during the sync, so nothing
    afterwards exchanges the spent token again and reports a connected
    bank as a failed link.

    ``several``: the token came from a session that could add several
    banks, so a cap refusal is that session's overshoot
    (OVERSHOOT_LEDGER_REASON, within its daily allowance).

    ``window_asked`` is the backfill the session's link token asked
    Plaid for (create_hosted_link's ``days_requested``); a new Item records
    it as its window. Only a caller that has none falls back to reading the
    household's choice now, which can differ from what the token asked.

    ``first_sync=False`` stops at the saved Item and leaves the first pull
    and the products pull to the caller (``outcome["first_sync"]`` is then
    "pending"). The web poll uses it: a first pull of a multi-year ledger
    runs for minutes, and run inside a request it holds a pooled database
    connection and the household's sync lock long after the browser's edge
    proxy has given up on the answer, so the poll queues it on the worker
    instead (``jobs.worker.queue_first_sync``).

    Plaid launch-checklist identifier retention: institution_id and the
    Hosted Link session's link_session_id persist on the item row — with
    item_id and the request_ids in sync_log these are what Plaid support
    and the dashboard Activity Log key on."""
    outcome = outcome if outcome is not None else {}
    # `client`: the keys the session's link token was made under — the
    # only ones its public token can be exchanged (and its Item removed)
    # with; a key swap since then is refused below and handed back
    client = client or Client.for_tenant(conn, transport=transport)
    # read before the exchange: a refused link whose hand-back fails has
    # to queue the token under the household, and by then the connection
    # may be the reason it failed
    tenant_id = conn.execute(
        "SELECT current_setting('app.tenant_id', true) AS t"
    ).fetchone()["t"]
    # Whether a token repeats a held login can only be known after the
    # exchange, so the repeat limit is read now and applied only to a token
    # that turns out to be a repeat: a new bank in the same session as
    # repeats is kept, and a repeat past the limit is still exchanged and
    # handed back, ledgered so that it holds a place under the cap.
    exhausted = repeats_exhausted(conn, tenant_id)
    ex = client.exchange_public_token(public_token)
    item_id = ex["item_id"]
    # From the exchange until the items row commits, the access token lives
    # only in this frame — and the institution lookup below is network
    # time. A process killed there leaves a billing Item that nothing can
    # find: the retried public token is already spent, and no row names
    # the session. So the token is held (encrypted) in the release queue
    # first; the hold is dropped once the Item is saved or handed back,
    # and a hold that outlives any link in flight is released nightly.
    queue_release(tenant_id, item_id, ex["access_token"], client,
                  LINK_HOLD_REASON)
    inst_id = ""
    if not institution_name:
        inst_id, institution_name = _institution_ids(client,
                                                     ex["access_token"])
    # The hosted institution cap is enforced HERE, where
    # the item row is actually created. Checking it only when the Link session
    # OPENS is advisory — a tenant sitting at the cap can open several
    # sessions before completing any, then complete them all and land well
    # over. An item_id we already hold is a re-auth/update, exempt exactly as
    # it is at the start door.
    #
    # Count and insert together under a per-tenant advisory lock, or two
    # exchanges finishing at once both read the pre-insert count and both pass.
    #
    # Refusing means handing the Item BACK: the token exchange has already
    # happened, so the Item is live and billing at Plaid, and abandoning it
    # would burn a plan slot (plaid_item_ledger never refunds) for a
    # connection the tenant never received.
    #
    # The same lock makes the insert and a key swap take turns, and under
    # it the keys are checked again: a token minted under keys that have
    # since been replaced is handed back rather than stored.
    existing = False
    capped = False
    repeated = False
    # The repeat check's Plaid calls happen here, before the lock: under it
    # only the database is read, so no other link in the household waits
    # on Plaid's network time.
    # A relink for a wider history window replaces `relink_of`: the old
    # Item stays live (syncing, counted) until this one is saved, then is
    # released under the relink reason the institution cap ignores. That
    # holds only when the new login is the SAME bank — any other bank is
    # an ordinary add that takes its own place under the cap, and the old
    # Item is left exactly as it was.
    same_bank = False
    if relink_of:
        old_row = conn.execute(
            "SELECT institution_id, institution_name FROM items WHERE id=%s "
            "AND aggregator='plaid' AND COALESCE(status,'') <> 'archived'",
            (relink_of,)).fetchone()
        if old_row:
            # ids when both are known; else the names (a bank restored
            # before ids were recorded); a new Item whose bank Plaid did
            # not name at all is taken as the one the door was opened for
            # — the person asked to replace it, and two live Items of one
            # login would count every account twice
            if inst_id and old_row["institution_id"]:
                same_bank = old_row["institution_id"] == inst_id
            elif institution_name and institution_name != "Plaid" \
                    and old_row["institution_name"]:
                same_bank = (institution_name.lower()
                             == old_row["institution_name"].lower())
            else:
                # Plaid did not say which bank this is (a transient
                # /item/get failure): the evidence is the accounts — the
                # new login's masked accounts all held by the Item being
                # replaced is the same login. Without that the old Item
                # stays and this one is an ordinary add.
                same_bank = _same_accounts(conn, client, ex["access_token"],
                                           relink_of)
    # A sign-in at another bank whose accounts are those of a connection
    # here that can no longer sign in is that connection MOVED (a bank
    # bought the book): it is settled exactly like a relink of the same
    # bank — the old Item released and named as the donor, so the first
    # pull carries its accounts and history onto the new ids instead of
    # minting copies (adopt). From the relink door only the bound Item is
    # considered; from a plain add, any.
    if not same_bank:
        moved = _moved_login(conn, client, ex["access_token"], inst_id,
                             only=relink_of)
        if moved:
            relink_of, same_bank = moved, True
    repeat = _repeat_inputs(conn, client, ex["access_token"], item_id,
                            inst_id, relink_of if same_bank else None)
    for attempt in range(3):
        try:
            with conn.transaction():
                link_lock(conn)
                existing = conn.execute("SELECT 1 FROM items WHERE id=%s",
                                        (item_id,)).fetchone() is not None
                if not _keys_unchanged(conn, client):
                    raise LinkRefused(
                        "the Plaid keys changed while this bank was linking — "
                        "link it again")
                # a bank-link hold armed after this link's session started
                # (a recovery landing mid-link): the login already reached the
                # client, but a new Item is handed back below rather than kept
                # on a client the owner has not confirmed, and an Item already
                # held is left exactly as it was
                from ..notify import outbound_pause
                hold_cfg = budget.load_config(conn)
                if outbound_pause.links_held(hold_cfg, "plaid"):
                    raise LinkRefused(outbound_pause.hold_message(hold_cfg,
                                                                  "plaid"))
                # the backfill window this Item was created with: an
                # update-mode relink asks for no new window, but the save
                # below rewrites raw, so the original is carried across it
                if existing:
                    window = conn.execute(
                        "SELECT raw->'days_requested' AS d FROM items "
                        "WHERE id=%s", (item_id,)).fetchone()["d"]
                elif _is_days(window_asked):
                    window = window_asked
                else:
                    window = days_requested(conn)
                if not existing:
                    verdict = _already_linked(conn, item_id, inst_id, repeat,
                                              relink_of if same_bank else None)
                    if isinstance(verdict, list) and attempt < 2:
                        # a held Item appeared (or lost its accounts) since
                        # the check's inputs were gathered: fetch its
                        # accounts with the lock released, then ask again
                        raise _RepeatRefetch(verdict)
                    if verdict is True:
                        # a second Item for a login the household already
                        # holds — two taps on the same link, or a client that
                        # did not see its first link finish. Kept, it would
                        # sync every account twice. It is handed back; its
                        # ledger row is a repeat — a billed Item, counted
                        # toward the repeat limit, but no place under the
                        # institution cap, since the login it repeats
                        # already holds one.
                        repeated = True
                        raise LinkRefused(TOO_MANY_REPEATS if exhausted
                                          else ALREADY_LINKED, "repeat")
                    try:
                        # the Item being replaced frees its place as this
                        # one is saved, so it counts as free here
                        check_institution_cap(
                            conn, spare=place_freed(conn, relink_of)
                            if same_bank else 0)
                    except ValueError:
                        capped = True
                        # the cap's sentence is the one Settings shows;
                        # read back from the gate rather than from the
                        # exception, so the page gets a fixed string
                        from .. import ext
                        from .base import institution_cap, institutions_held
                        raise LinkRefused(ext.gate.institution_cap_message(
                            institution_cap(conn), institutions_held(conn)),
                            "cap")
                # the hash of the public token that made it: a finisher that
                # lost its record of this exchange finds the Item by its
                # token, even when one session made several
                held_raw = {"link_token_key": hashlib.sha256(
                    public_token.encode()).hexdigest()}
                if _is_days(window):
                    held_raw["days_requested"] = window
                upsert_item(conn, item_id, "plaid",
                            institution_name or "Plaid", ex["access_token"],
                            raw=held_raw)
                # in the same commit as the row, so the Item can be found by
                # the session that made it from the moment it exists (a
                # finisher that lost its record of the exchange looks it up
                # this way); a savepoint, so failing to note the identifiers
                # never costs the link
                try:
                    with conn.transaction():
                        conn.execute(
                            "UPDATE items SET institution_id=COALESCE("
                            "NULLIF(%s,''), institution_id), link_session_id="
                            "COALESCE(%s, link_session_id) WHERE id=%s",
                            (inst_id, link_session_id, item_id))
                except Exception as e:                       # noqa: BLE001
                    log.warning("plaid link identifiers not recorded item=%s: "
                                "%s", item_id, e)
            break
        except _RepeatRefetch as r:
            _fetch_held(conn, client, repeat, r.item_ids)
            continue
        except Exception as e:
            refused = isinstance(e, ValueError)
            if not refused:
                # The row did not save (a database error, a lost connection).
                # The token is spent and lives nowhere but this frame, so
                # keeping the Item is impossible: hand it back like a refusal,
                # and say "link again" rather than leave it billing unseen.
                log.error("plaid link: item row not saved item=%s: %s",
                          item_id, e)
            # a re-auth of an Item already held is that Item, not a new one to
            # hand back: removing it would end the connection it repairs
            if not existing:
                # Refused at the cap, the exchange has still created the Item,
                # and Plaid bills it for the month whether or not we keep it.
                # It goes into the slot ledger, so the released-Item hold
                # counts it: otherwise every refused link is a free billed
                # Item, and a household completing sessions past the cap mints
                # them without limit. The ledger write comes before the
                # release, because the release stamp only updates a row that
                # already exists. (A link refused by a bank-link hold or a key
                # swap is not the household reaching for one more bank, and
                # stays out of the ledger as before.)
                overshoot = (capped and several and not relink_of
                             and _overshoot_free(conn, tenant_id))
                if overshoot:
                    _record_slot(conn, item_id, client=client,
                                 reason=OVERSHOOT_LEDGER_REASON)
                elif capped:
                    _record_slot(conn, item_id, client=client)
                elif repeated:
                    _record_slot(conn, item_id, client=client,
                                 reason=None if exhausted
                                 else REPEAT_LEDGER_REASON)
                try:
                    client.remove_item(ex["access_token"])
                except Exception as e2:           # noqa: BLE001 - best effort
                    # left unstamped: the ledger's live rows must keep matching
                    # what Plaid still holds, and this one is still held. The
                    # token lives nowhere but this frame, so it is queued for
                    # the nightly retry — dropped, the Item would bill at Plaid
                    # with nothing here able to remove it. Queued over the
                    # in-flight hold, which it replaces.
                    log.warning("item/remove after link refusal failed "
                                "item=%s: %s", item_id, e2)
                    queue_release(tenant_id, item_id, ex["access_token"],
                                  client, "link-refused",
                                  getattr(e2, "code", None)
                                  or type(e2).__name__)
                else:
                    if capped:
                        # a cap refusal from the relink door is a sign-in
                        # at ANOTHER bank (the same bank has its spare
                        # slot), so it counts like every refused link —
                        # stamped as a relink it would mint a billed Item
                        # per pass, uncounted
                        # …unless Plaid could not name the bank at all: a
                        # transient failure must not shut this bank's
                        # relink door for a month, so that one is bounded
                        # like a repeat instead of holding a slot
                        stamp_ledger_removed(
                            item_id, REPEAT_LEDGER_REASON
                            if relink_of and not inst_id
                            else "link refused at the cap")
                    elif repeated:
                        stamp_ledger_removed(
                            item_id, "link refused: repeat past the limit"
                            if exhausted else REPEAT_LEDGER_REASON)
                    _drop_link_hold(item_id)
            else:
                _drop_link_hold(item_id)
            if refused:
                raise
            raise LinkRefused("the bank link could not be saved — link it "
                               "again") from e
    # From here on the Item is held: nothing below may fail the link, or
    # a caller retrying the (spent) public token would report a failure
    # for a bank that is connected. The in-flight hold goes now; it cannot
    # share the row's commit (the queue is admin-only), and a hold left by
    # a crash in between names a held Item, which the retry drops unused.
    _drop_link_hold(item_id)
    if on_saved is not None:
        try:
            on_saved(item_id)
        except Exception as e:                           # noqa: BLE001
            log.warning("plaid link saved-callback failed item=%s: %s",
                        item_id, e)
    # after the exchange is on record: a Plaid round-trip (the release)
    # ahead of that record would widen the window a crash leaves the
    # single-use token unaccounted for. The session is marked done only
    # once link_item returns, so no client lists both Items either way.
    if relink_of:
        _settle_relink(conn, relink_of, item_id, same_bank)
    try:
        refresh_branding(conn, item_id, client=client)
    except Exception as e:                               # noqa: BLE001
        log.info("plaid link branding skipped item=%s: %s", item_id, e)
    # the client that minted the Item names its keys, exactly as on the
    # refusal path above — a settings re-read could disagree with it
    try:
        _record_slot(conn, item_id, client=client)
    except Exception as e:                               # noqa: BLE001
        log.warning("plaid slot ledger skipped item=%s: %s", item_id, e)
    # First sync is best-effort: the Item is already live (and billing). A
    # product/API miss or no answer at all must not strand the waiting
    # page in a 500 poll loop — the hourly sync / "sync now" will retry.
    outcome["first_sync"] = "pending"
    if not first_sync:
        return item_id
    try:
        sync(conn, item_id, transport=transport)
        outcome["first_sync"] = "ok"
    except Exception as e:                               # noqa: BLE001
        log.warning("plaid first sync failed item=%s: %s", item_id, e)
    # Holdings/liabilities are a separate daily product pull, but a brand-
    # new brokerage Item must not wait up to 20h for the first positions.
    # Best-effort — never fail the link on product miss.
    try:
        sync_products(conn, item_id, transport=transport)
    except Exception as e:                               # noqa: BLE001
        log.warning("plaid first products failed item=%s: %s", item_id, e)
    return item_id


def _record_slot(conn, item_id: str, client: "Client | None" = None,
                 reason: str | None = None) -> None:
    """Append one plaid_item_ledger row (slot accounting): Plaid's
    limited plans consume a slot per Item CREATED and deletion never
    refunds it, so the burn count must survive the item row vanishing
    (tenant deletion cascades). The ledger is append-only (app role has no
    UPDATE/DELETE); no screen or setting counts it against a plan, so an
    operator on a limited one reads the table. Best-effort — ledger
    trouble must never fail a link.

    `client` is the one that minted the Item. When given, the credential
    source is read from it rather than re-derived from the household's
    settings, so the row names the keys the Item was actually made
    under, whatever the settings say by the time it is written.

    `reason` pre-writes removed_reason for an Item that is being handed
    back as it is created (REPEAT_LEDGER_REASON); the release stamp keeps
    it."""
    cfg = budget.load_config(conn)
    # the environment the keys actually went to: the minting client's own
    # base URL when there is one, else the same rule credentials() applies
    env = next((k for k, url in ENV_URLS.items()
                if client is not None and client.base_url == url), None)
    if env is None:
        try:
            env = tenant_env(cfg)
        except PlaidError:
            env = "production"   # ledger trouble must never fail a link
    source = "byo" if cfg.get("plaid_client_id") else "platform"
    if client is not None:
        platform = os.environ.get("OIKONOME_PLAID_CLIENT_ID")
        source = ("platform" if platform
                  and client._auth.get("client_id") == platform else "byo")
    try:
        tid = conn.execute(
            "SELECT current_setting('app.tenant_id', true) AS t"
        ).fetchone()["t"]
        conn.execute(
            "INSERT INTO plaid_item_ledger (item_id, environment, "
            "credential_source, tenant, removed_reason) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (item_id) DO NOTHING",
            (item_id, env, source, tid, reason))
    except Exception as e:                                 # noqa: BLE001
        log.warning("plaid slot ledger append failed item=%s: %s",
                    item_id, e)


def recurring_streams(conn, item_id: str, transport=None) -> list[dict]:
    """Plaid's own recurring-transaction detection for one item —
    /transactions/recurring/get — as a flat list of streams, both directions.
    A cross-check for our detection: Plaid sees the merchant entity across
    spellings and its cadence model has more history than one instance's
    lookback. Best-effort: an item whose plan/products cannot serve it (or
    any Plaid error) yields [] and a log line, never a failed nightly."""
    if not plaid_product_allowed(conn, "recurring"):
        return []
    token = get_access_token(conn, item_id)
    if not token:
        return []
    client = Client.for_tenant(conn, transport=transport)
    try:
        r = client.post("/transactions/recurring/get", {"access_token": token})
    except Exception as e:                                   # noqa: BLE001
        # "never a failed nightly" has to mean the network too: a reset
        # connection or a read timeout is exactly as survivable as a Plaid
        # error.
        log.info("recurring streams unavailable item=%s: %s", item_id, e)
        return []
    out = []
    for direction, key in (("outflow", "outflow_streams"), ("inflow", "inflow_streams")):
        for st in r.get(key) or []:
            avg = (st.get("average_amount") or {}).get("amount")
            last = (st.get("last_amount") or {}).get("amount")
            # one stream with an amount that is not a usable number is one
            # stream left out, not the whole cross-check
            try:
                amt = abs(float(avg if avg is not None else (last or 0)))
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(amt) or amt > MAX_AMOUNT:
                continue
            pfc = st.get("personal_finance_category") or {}
            out.append({
                "stream_id": st.get("stream_id"), "direction": direction,
                "merchant": st.get("merchant_name") or st.get("description") or "",
                "description": st.get("description") or "",
                "amount": round(amt, 2),
                "frequency": st.get("frequency"),
                "first_date": st.get("first_date"), "last_date": st.get("last_date"),
                "predicted_next_date": st.get("predicted_next_date"),
                "is_active": bool(st.get("is_active", True)),
                "status": st.get("status") or "",
                "category": pfc.get("primary"),
                "transaction_ids": list(st.get("transaction_ids") or []),
                "item_id": item_id,
            })
    return out


# ---- Plaid Enrich for imported history ------------------------------------
# History imported from files and SimpleFIN has none of Plaid's merchant
# resolution. /transactions/enrich returns the same
# entity id, logo, website, counterparties, location, channel, check
# number and PFC for an arbitrary description — billed per transaction, so
# it runs only when a person asks (Settings → Connections), inside a
# monthly cap, newest rows first.

ENRICH_BATCH = 100
ENRICH_CAP_DEFAULT = 2000          # rows per calendar month, per tenant


# Rows Plaid never described. A Plaid-linked account is excluded on
# purpose: /transactions/sync already returns the merchant entity, logo and
# PFC for everything it carries, so a Plaid row that arrived without a
# category is one Plaid itself could not resolve — paying per row to hand
# the same descriptor back to the same resolver buys nothing. Everything
# else (files, SimpleFIN, OFX, the collectors) is what Enrich is for.
# The outcome-unknown mark is read only when it is a valid timestamp: a
# file import stores its source row as raw, keyed by the file's own
# headers, so a column of that name can carry anything, and a failed cast
# would break the candidate query for the whole household.
_CANDIDATE_WHERE = """
            WHERE t.removed = 0 AND t.amount <> 0
              AND a.type IN ('depository', 'credit')
              AND NOT (t.raw ? 'personal_finance_category')
              AND (t.raw->>'_enriched_at') IS NULL
              AND CASE WHEN jsonb_typeof(t.raw->'_enrich_unknown_at')
                                = 'string'
                            AND pg_input_is_valid(
                                  t.raw->>'_enrich_unknown_at', 'timestamptz')
                       THEN (t.raw->>'_enrich_unknown_at')::timestamptz
                              < now() - interval '1 day'
                       ELSE true END
              AND NOT EXISTS (SELECT 1 FROM items i
                               WHERE i.id = a.item_id
                                 AND i.aggregator = 'plaid')"""


# What Enrich writes into a row's raw, as (Plaid's field, raw key). Kept
# here beside the writer; base.ENRICHED_RAW_KEYS names the same keys for the
# upsert that must not drop them, and a test holds the two together.
ENRICH_FIELDS = (("merchant_name", "merchant_name"), ("website", "website"),
                 ("logo_url", "logo_url"), ("check_number", "check_number"),
                 ("payment_channel", "payment_channel"),
                 ("entity_id", "merchant_entity_id"),
                 ("counterparties", "counterparties"),
                 ("location", "location"),
                 ("personal_finance_category", "personal_finance_category"))


def enrich_candidates(conn, limit: int | None = None) -> list[dict]:
    """Rows Plaid never described: no PFC in raw and not enriched yet, on a
    depository/credit account that is not itself a Plaid connection, newest
    first."""
    q = ("""SELECT t.id, t.name, t.merchant_name, t.amount, t.date,
                   a.type AS acct_type
              FROM transactions t JOIN accounts a ON a.id = t.account_id"""
         + _CANDIDATE_WHERE + " ORDER BY t.date DESC, t.id")
    args: list = []
    if limit is not None:
        q += " LIMIT %s"; args.append(int(limit))
    return conn.execute(q, args).fetchall()


def enrich_candidate_count(conn) -> int:
    """How many rows Enrich could still describe — the Settings card's
    number. Shares `_CANDIDATE_WHERE` with the selection itself so the
    figure a person is shown can never be a count of a different set than
    the one their click would send."""
    return conn.execute(
        "SELECT count(*) AS n FROM transactions t "
        "JOIN accounts a ON a.id = t.account_id" + _CANDIDATE_WHERE
    ).fetchone()["n"]


def _cap_from(cfg) -> int:
    # 0 is a real answer ("off"), so only an ABSENT key falls back to the
    # default — `or` would silently turn the operator's 0 back into 2000.
    # Clamped at READ time to the same ceiling the settings door enforces:
    # a legacy oversized value written before the door clamped would
    # otherwise keep authorizing the operator's Plaid spend until the
    # tenant happened to save settings again. The DEFAULT goes through the
    # same clamp: most households never save a cap at all, and the
    # operator's ceiling (0 = OFF) must hold for them as much as for anyone.
    v = cfg.get("plaid_enrich_cap")
    base = ENRICH_CAP_DEFAULT if v is None else int(v)
    from ..web.api import _enrich_cap_ceiling
    return max(0, min(base, _enrich_cap_ceiling()))


def enrich_usage(conn) -> dict:
    """{cap, used, month, remaining} from config (plaid_enrich_cap /
    plaid_enrich_used[YYYY-MM])."""
    cfg = budget.load_config(conn)
    month = dt.date.today().strftime("%Y-%m")
    cap = _cap_from(cfg)
    used = int((cfg.get("plaid_enrich_used") or {}).get(month) or 0)
    return {"cap": cap, "used": used, "month": month,
            "remaining": max(0, cap - used)}


def _enrich_reserve(conn, month: str, want: int) -> int:
    """Charge `want` rows to this month's cap BEFORE Plaid is asked, and
    return how many of them the cap actually had room for.

    The read of what is left and the write of what is spent have to be one
    atomic step. Read-then-spend let two callers who clicked Enrich at the
    same moment each see the whole month's cap as free and each spend it —
    real money, twice the ceiling, and the ceiling is the only thing
    standing between a large imported ledger and a large Plaid bill.
    `config_txn` takes the settings row lock, so the second caller reads
    what the first already reserved.
    """
    with budget.config_txn(conn) as cfg:
        cap = _cap_from(cfg)
        used = dict(cfg.get("plaid_enrich_used") or {})
        have = int(used.get(month) or 0)
        room = max(0, min(int(want), cap - have))
        if room:
            used[month] = have + room
            cfg["plaid_enrich_used"] = used
    return room


def _enrich_refund(conn, month: str, n: int) -> None:
    """Give back rows that were reserved but never left — a chunk aborted
    by a Plaid or network error was never billed, so it must not stay
    charged against the month."""
    if n <= 0:
        return
    with budget.config_txn(conn) as cfg:
        used = dict(cfg.get("plaid_enrich_used") or {})
        used[month] = max(0, int(used.get(month) or 0) - int(n))
        cfg["plaid_enrich_used"] = used


def enrich_rows(conn, *, limit: int = ENRICH_BATCH, transport=None) -> dict:
    """Send up to `limit` unenriched imported rows to Plaid Enrich, merge
    what comes back into each row's raw record in Plaid's own shape, then
    let the resolver and the enrichment columns pick it up. Returns
    counters; a Plaid error is reported, not raised.

    Plaid bills per row SENT, not per row it manages to describe, so the
    cap is charged on the way out and only the rows that never left are
    refunded. One run per tenant at a time (advisory lock): two clicks
    would otherwise select the same candidates — nothing marks a row until
    the answer comes back — and pay for both."""
    stats = {"sent": 0, "enriched": 0, "cap_hit": False, "error": None}
    if not plaid_product_allowed(conn, "enrich"):
        stats["error"] = "turned off on this instance"
        return stats
    tid = conn.execute(
        "SELECT current_setting('app.tenant_id', true) AS t").fetchone()["t"]
    from ..db import tenancy
    lock = f"oikonome:enrich:{tid}"
    if not tenancy.take_lock(
            conn, "SELECT pg_try_advisory_lock(hashtext(%s)) AS ok",
            (lock,))["ok"]:
        stats["error"] = "already running"
        return stats
    try:
        return _enrich_locked(conn, limit, transport, stats)
    finally:
        # Session-level, so it outlives the statement and MUST be released:
        # tenant connections are pooled, and a lock left on one is inherited
        # by whoever borrows it next.
        # a connection that goes back to the pool still holding the lock
        # answers "already running" to every later Enrich for this tenant
        # until the backend dies — release_lock drops it instead
        tenancy.release_lock(conn, lock)


def _enrich_outcome_unknown(e: Exception) -> bool:
    """A transport failure after the request may have gone out (a read
    timeout, a reset mid-answer) — as opposed to one that never connected,
    or an answer Plaid actually gave."""
    if isinstance(e, PlaidTransportError):
        return e.sent
    if not isinstance(e, httpx.TransportError):
        return False
    return not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout,
                              httpx.PoolTimeout))


def _enrich_locked(conn, limit, transport, stats) -> dict:
    """The body of `enrich_rows`, under the per-tenant single-flight lock."""
    from ..engine import categories, merchant_identity
    from .base import enrichment_from_raw
    _jsonb = jsonb
    month = dt.date.today().strftime("%Y-%m")
    rows = enrich_candidates(conn, int(limit))
    if not rows:
        return stats
    reserved = _enrich_reserve(conn, month, len(rows))
    if reserved <= 0:
        stats["cap_hit"] = True
        return stats
    try:
        if reserved < len(rows):
            stats["cap_hit"] = True
            rows = rows[:reserved]
        client = Client.for_tenant(conn, transport=transport)
        by_type: dict[str, list] = {}
        for r in rows:
            by_type.setdefault(r["acct_type"], []).append(r)
        touched: list[str] = []
        for acct_type, group in by_type.items():
            for i in range(0, len(group), ENRICH_BATCH):
                chunk = group[i:i + ENRICH_BATCH]
                body = {"account_type": acct_type, "transactions": [
                    {"id": r["id"],
                     "description": (r["merchant_name"] or r["name"] or "")[:1000],
                     "amount": abs(float(r["amount"])),
                     "direction": "OUTFLOW" if float(r["amount"]) > 0 else "INFLOW",
                     "iso_currency_code": "USD",
                     "date_posted": r["date"].isoformat() if r["date"] else None}
                    for r in chunk]}
                try:
                    resp = client.post("/transactions/enrich", body)
                except Exception as e:                           # noqa: BLE001
                    # "reported, not raised" covers the network too: a reset
                    # connection or a read timeout must not escape as a 500
                    # and lose the record of the chunks that HAD gone out and
                    # been billed.
                    stats["error"] = str(e) or e.__class__.__name__
                    if _enrich_outcome_unknown(e):
                        # The request may have reached Plaid and been billed
                        # with only the answer lost. Its spend stays counted
                        # against the cap, and its rows are marked so the
                        # next runs leave them alone for a day instead of
                        # paying for them again on every click while Plaid
                        # is slow; after that they are offered once more,
                        # reserved like any other row.
                        stats["sent"] += len(chunk)
                        stats["unknown"] = stats.get("unknown", 0) + len(chunk)
                        mark = _jsonb({"_enrich_unknown_at":
                                       dt.datetime.now(dt.timezone.utc).isoformat()})
                        conn.execute(
                            "UPDATE transactions SET raw = COALESCE(raw, "
                            "'{}'::jsonb) || %s::jsonb WHERE id = ANY(%s)",
                            (mark, [r["id"] for r in chunk]))
                    break
                stats["sent"] += len(chunk)
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                for et in resp.get("enriched_transactions") or []:
                    en = et.get("enrichments") or {}
                    add = {"_enriched_at": now}
                    for src, dst in ENRICH_FIELDS:
                        if en.get(src) not in (None, "", [], {}):
                            add[dst] = en[src]
                    pfc = en.get("personal_finance_category") or {}
                    conn.execute(
                        """UPDATE transactions
                              SET raw = COALESCE(raw, '{}'::jsonb) || %s::jsonb,
                                  category_plaid = COALESCE(category_plaid, %s),
                                  category_plaid_detailed = COALESCE(category_plaid_detailed, %s),
                                  category_plaid_confidence = COALESCE(category_plaid_confidence, %s)
                            WHERE id = %s""",
                        (_jsonb(add), pfc.get("primary"), pfc.get("detailed"),
                         pfc.get("confidence_level"), et.get("id")))
                    # an imported row with no category (or a generic import one)
                    # takes Plaid's — the machine layers refine from there.
                    # Only a label from the known primaries, though: every other
                    # writer and the category picker work from that set, so a
                    # value Enrich invents outside it would be a bucket nothing
                    # can budget, group or offer as a choice. The mirror column
                    # above keeps whatever Plaid actually said.
                    if pfc.get("primary") in categories.PLAID_PRIMARIES:
                        conn.execute(
                            """UPDATE transactions
                                  SET category_primary = %s, category_detailed = %s,
                                      category_source = 'plaid'
                                WHERE id = %s AND category_override IS NULL
                                  AND (category_primary IS NULL
                                       OR category_source IN ('import') OR category_source IS NULL)
                                  AND COALESCE(category_primary, '')
                                      NOT IN ('TRANSFER_IN','TRANSFER_OUT','LOAN_PAYMENTS','INCOME')""",
                            (pfc.get("primary"), pfc.get("detailed"), et.get("id")))
                    touched.append(et.get("id"))
                    stats["enriched"] += 1
            if stats["error"]:
                break
        if touched:
            # the columns and the merchant row follow the new raw facts
            for r in conn.execute("SELECT id, raw FROM transactions WHERE id = ANY(%s)",
                                  (touched,)).fetchall():
                en = enrichment_from_raw(r["raw"])
                conn.execute(
                    """UPDATE transactions SET
                           check_number = COALESCE(check_number, %s),
                           payment_channel = COALESCE(payment_channel, %s),
                           payment_processor = COALESCE(payment_processor, %s),
                           location_city = COALESCE(location_city, %s),
                           location_region = COALESCE(location_region, %s),
                           location_address = COALESCE(location_address, %s),
                           location_postal = COALESCE(location_postal, %s),
                           location_lat = COALESCE(location_lat, %s),
                           location_lon = COALESCE(location_lon, %s),
                           location_store = COALESCE(location_store, %s)
                     WHERE id = %s""",
                    (en["check_number"], en["payment_channel"], en["payment_processor"],
                     en["location_city"], en["location_region"], en["location_address"],
                     en["location_postal"], en["location_lat"], en["location_lon"],
                     en["location_store"], r["id"]))
            merchant_identity.resolve_again(conn, touched)
    finally:
        # The spend was reserved up front; give back only what never went out.
        # A batch Plaid answers with no enrichments at all — the ordinary
        # answer for descriptors it cannot resolve — is still billed, so usage
        # follows rows sent, not rows touched. Give it back even when the
        # post-send bookkeeping (column updates, the merchant resolve)
        # raises — the rows never sent must not stay charged for the rest of
        # the month.
        _enrich_refund(conn, month, reserved - stats["sent"])
    return stats


def refresh_branding(conn, item_id: str, *, client: Client | None = None) -> bool:
    """Store the institution's logo / brand colour / url on the item —
    Plaid's optional institution metadata. Best-effort, never raises: an
    item without branding just shows a monogram. Skips items whose
    institution_id is unknown or that already carry a logo."""
    row = conn.execute(
        "SELECT institution_id, logo FROM items WHERE id=%s", (item_id,)).fetchone()
    if not row or not row["institution_id"] or row["logo"]:
        return False
    try:
        client = client or Client.for_tenant(conn)
        inst = client.get_institution(row["institution_id"], branding=True)["institution"]
    except Exception as e:                                   # noqa: BLE001
        log.info("institution branding unavailable item=%s: %s", item_id, e)
        return False
    conn.execute(
        "UPDATE items SET logo=%s, brand_color=%s, url=%s WHERE id=%s",
        (inst.get("logo"), inst.get("primary_color"), inst.get("url"), item_id))
    return True


def _institution_ids(client: Client, access_token: str) -> tuple[str, str]:
    """Best-effort (institution_id, institution_name) for a fresh item
    (never raises)."""
    # Exception, not PlaidError: this runs between a token exchange and
    # the insert of the Item it created, so anything escaping here would
    # leave a live, billed Item with no row and nobody holding its token
    try:
        item = client.get_item(access_token).get("item") or {}
        inst_id = item.get("institution_id")
        if not inst_id:
            return "", ""
        try:
            return inst_id, \
                client.get_institution(inst_id)["institution"]["name"]
        except Exception:                                # noqa: BLE001
            return inst_id, inst_id              # id beats nothing
    except Exception:                                    # noqa: BLE001
        return "", ""


def _correct_copies(conn, txns: list) -> tuple[list, int]:
    """`adopt.correct_copies` over one page's `modified` rows, account by
    account."""
    if not txns:
        return txns, 0
    from . import adopt as _adopt
    by_account: dict = {}
    for t in txns:
        by_account.setdefault(t.account_id, []).append(t)
    kept, dropped = [], 0
    for aid, group in by_account.items():
        k, n = _adopt.correct_copies(conn, aid, group)
        kept.extend(k)
        dropped += n
    return kept, dropped


# A sync of up to this many pages, storing up to this many rows, is stored
# in one step with its place in the stream. Beyond it the household's locks
# would be held for as long as thousands of rows take to write.
_ONE_STEP_PAGES = 2
_ONE_STEP_ROWS = 500


def _ready_named(conn, item_id: str, txns: list, removed: list,
                 removed_from: dict) -> list:
    """Before a page is stored: a restored row that stands for a charge the
    page takes back, or posts the hold of, takes that charge's id
    (`adopt.withdraw_copies`). Returns the removals to apply."""
    from . import adopt as _adopt
    spared = _adopt.withdraw_copies(
        conn, item_id, {i: removed_from.get(i) for i in removed},
        posted={p for t in txns if isinstance(t.raw, dict)
                and isinstance(p := t.raw.get("pending_transaction_id"),
                               str)},
        arriving={t.id for t in txns})
    return [i for i in removed if i not in spared]


def _reconnect_guard_open(conn, item_id: str) -> bool:
    """Is the backfill of any of this item's accounts still being checked
    against what a restore brought back?"""
    from . import adopt as _adopt
    return any(_adopt.pending(conn, r["id"]) for r in conn.execute(
        "SELECT id FROM accounts WHERE item_id = %s", (item_id,)).fetchall())


def _filter_adopted(conn, txns: list, *,
                    withdrawn: bool = False) -> tuple[list, int]:
    """Per-account pass of the reconnect guard over what one sync delivered.

    Grouped by account because the cutoff is a property of the account —
    one bank's chequing may have been restored to last Tuesday while its
    savings stops a year earlier."""
    if not txns:
        return txns, 0
    from . import adopt as _adopt
    by_account: dict = {}
    for t in txns:
        by_account.setdefault(getattr(t, "account_id", None), []).append(t)
    kept, dropped = [], 0
    for aid, group in by_account.items():
        if not aid:
            kept.extend(group)
            continue
        try:
            k, stats = _adopt.filter_incoming(conn, aid, group,
                                              withdrawn=withdrawn)
        except Exception:                                # noqa: BLE001
            log.warning("reconnect guard failed account=%s", aid,
                        exc_info=True)
            kept.extend(group)
            continue
        dropped += (stats.get("dropped_before_cutoff", 0)
                    + stats.get("deduped_overlap", 0))
        kept.extend(k)
    return kept, dropped


# The webhook flags a successful sync disproves, recorded before the run
# started (one parameter: the run's start time). A NULL stamp is an old row
# from before the stamp existed and is treated as before.
_DISPROVED_FLAG_SQL = (
    "((webhook_status LIKE 'error:%%' OR webhook_status = 'revoked') "
    "AND (webhook_status_at IS NULL OR webhook_status_at < %s))")


# An error the webhook door put on the status because new accounts were
# waiting in webhook_status (plaid_webhook._record_item_status), recorded
# after the run started (one parameter: the run's start time).
_ERROR_BESIDE_NEW_ACCOUNTS_SQL = (
    "(webhook_status = 'new_accounts' "
    "AND (status LIKE 'error:%%' OR status = 'revoked') "
    "AND webhook_status_at >= %s)")


def sync(conn, item_id: str, transport=None) -> dict:
    """Balances + cursor-based incremental transactions for one item.

    Account list + balances come from ``/accounts/get`` (included with the
    Transactions product). Never use ``/accounts/balance/get`` here — that
    is the separately-billed Balance product; production clients without
    Balance authorized get INVALID_PRODUCT and the link waiting page 500s.
    Cached balances on /accounts/get are sufficient for budgeting; real-time
    Balance is only needed for payment rails we do not run."""
    client = Client.for_tenant(conn, transport=transport)
    token = get_access_token(conn, item_id)
    if not token:
        raise PlaidError({"error_code": "NO_TOKEN", "error_type": "CONFIG",
                          "error_message": f"item {item_id} has no token"}, 0)
    # When this run began, on the database clock the webhook door stamps
    # webhook_status_at with: a flag recorded after it is news this run's
    # success cannot speak to.
    started = conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
    try:
        bal = client.post("/accounts/get", {"access_token": token})
        # Reconnecting after a restore: adopt the accounts the backup left
        # behind BEFORE they are upserted, so the rename lands the ordinary
        # upsert on the same row instead of creating a second copy of an
        # account the tenant already has. A no-op for every ordinary link.
        try:
            from . import adopt as _adopt
            inst = conn.execute(
                "SELECT institution_id, institution_name FROM items "
                "WHERE id=%s", (item_id,)).fetchone() or {}
            _adopt.adopt_accounts(
                conn, item_id=item_id,
                institution_id=inst.get("institution_id"),
                institution_name=inst.get("institution_name"),
                incoming=[{"account_id": a.get("account_id"),
                           "mask": a.get("mask"), "type": a.get("type")}
                          for a in (bal.get("accounts") or [])])
        except Exception:                                # noqa: BLE001
            # adoption is an optimisation over correctness-by-duplication:
            # if it fails the link still works, it just leaves the second
            # account the user can merge by hand
            log.warning("reconnect adoption failed item=%s", item_id,
                        exc_info=True)
        upsert_accounts(conn, item_id, _norm_accounts(bal))

        cursor = conn.execute("SELECT tx_cursor FROM items WHERE id=%s",
                              (item_id,)).fetchone()["tx_cursor"]
        # the household's secret, read once: each charge's cardholder is
        # kept as a token under it (card_user_token)
        from .account_sources import key_mark
        from .base import txn_id_secret
        secret = txn_id_secret(conn, create=True)
        card_key = (secret, key_mark(secret))
        added = modified = removed_n = 0
        skipped_adopted = 0
        next_cursor = cursor
        last_request_id = None
        update_status = None
        skipped_imports = 0
        # one overlap guard for the whole run: its one-to-one consumption
        # of legacy import rows must span the pages (see
        # filter_import_duplicates)
        overlap = ImportOverlapGuard(conn)
        # Rows are held back, by id, until the last page is in, so that they
        # and the cursor are stored in one step: a charge seen only in a
        # sync that was cut short, and withdrawn at the bank before the
        # next one, would otherwise stay here for good, since the bank
        # never mentions it again. A long run is the exception: past
        # _ONE_STEP_PAGES it goes page by page (None), because an import of
        # years has to show its progress and cannot hold the household's
        # locks for all of it.
        #
        # After a reconnect everything waits however long the run: the
        # guard decides over the whole of it. Page by page, a
        # new charge could be taken for a copy of yesterday's before the
        # page with yesterday's own re-delivery came: the new one was lost
        # and yesterday's kept twice.
        guard_open = _reconnect_guard_open(conn, item_id)
        held_back: dict | None = {}
        held_removals: list[str] = []
        removed_from: dict = {}       # removed id -> the account it names
        pages = 0
        while True:
            # bounded: a response that kept saying has_more would otherwise
            # hold this tenant's sync lock for ever (250 rows × 400 pages is
            # far past any real two-year backfill)
            pages += 1
            if pages > 400:
                raise PlaidError({"error_code": "PAGINATION_RUNAWAY",
                                  "error_type": "SYNC",
                                  "error_message": "sync did not converge"}, 0)

            # 250 a page, a long run applied PAGE BY PAGE (but for a
            # reconnect, whose rows are mostly dropped as already held: see
            # held_back). Plaid delivers the two-year backfill in one go, and applying it after the last page would
            # land it as one silent jump — the setup wizard's import bar
            # sitting still and then filling, instead of the steady progression
            # an import should show. Each page is upserted as it
            # arrives so the poll sees the count climb; a mid-pagination
            # failure leaves rows that the retry simply upserts again by
            # id, because the CURSOR still moves only after the last page
            # (the invariant Plaid asks for).
            page = client.post("/transactions/sync", {
                "access_token": token, "count": 250,
                **({"cursor": next_cursor} if next_cursor else {}),
                "options": {"include_original_description": True}})
            # HISTORICAL_UPDATE_COMPLETE means the full days_requested
            # window has been delivered; before that the item is still
            # backfilling and detection-quality features should wait.
            update_status = (page.get("transactions_update_status")
                             or update_status)
            page_txns = [_norm_txn(t, card_key)
                         for t in page.get("added") or []]
            # told apart from `added` while the page still says which is
            # which: a correction to a charge the reconnect guard dropped
            # belongs to the row that stands for it, and must not arrive
            # as a new one, however long ago that was
            corrections = [_norm_txn(t, card_key)
                           for t in page.get("modified") or []]
            if held_back:
                # one restating a row still held back takes its place: the
                # guard must see one row per charge, as last told
                held_back.update({t.id: t for t in corrections
                                  if t.id in held_back})
                corrections = [t for t in corrections
                               if t.id not in held_back]
            corrections, adopted_skips = _correct_copies(
                conn, corrections)
            skipped_adopted += adopted_skips
            page_txns += corrections
            page_removed = [r["transaction_id"]
                            for r in page.get("removed") or []]
            removed_from.update({r["transaction_id"]: r.get("account_id")
                                 for r in page.get("removed") or []})
            added += len(page.get("added") or [])
            modified += len(page.get("modified") or [])
            removed_n += len(page.get("removed") or [])
            # Reverse dedup first: rows already covered by earlier FILE
            # IMPORTS (window-scoped, one-to-one — base.ImportOverlapGuard)
            # must not re-insert; existing plaid ids (updates) always pass.
            page_txns, skipped = filter_import_duplicates(conn, page_txns,
                                                          guard=overlap)
            skipped_imports += skipped
            # Same idea one door along: on an account this item ADOPTED
            # from a restore, the backfill replays charges the restored
            # history already holds under their old ids. Drop what we
            # already have rather than shipping the tenant two of it.
            if held_back is not None:
                now = {t.id: t for t in page_txns}
                held_back.update(now)
                # one delivered again after it was taken back is there
                held_removals = [i for i in held_removals
                                 if i not in now] + page_removed
                if (guard_open or not page.get("has_more")
                        or pages < _ONE_STEP_PAGES):
                    page_txns, page_removed = [], []
                else:
                    page_txns, page_removed = (list(held_back.values()),
                                               held_removals)
                    held_back = None
            if held_back is None:
                page_removed = _ready_named(conn, item_id, page_txns,
                                            page_removed, removed_from)
                upsert_transactions(conn, page_txns)
                mark_removed(conn, page_removed)
            next_cursor = page.get("next_cursor")
            last_request_id = page.get("request_id") or last_request_id
            if not page.get("has_more"):
                break
        rows = list((held_back or {}).values())
        if guard_open:
            # One the bank took back in this same run chooses last, and only
            # among its own day's restored rows: taken for a neighbour, it
            # would hand that row its id and its withdrawal would take the
            # row off the ledger. A posted charge of the same day that no
            # standing row repeats is the one withdrawn, and goes with it.
            taken_back = set(held_removals)
            gone = [t for t in rows if t.id in taken_back and not t.pending]
            rows, adopted_skips = _filter_adopted(
                conn, [t for t in rows if t.id not in taken_back])
            skipped_adopted += adopted_skips
            skipped_adopted += _filter_adopted(conn, gone, withdrawn=True)[1]
        if held_back is None:
            held_removals = []
        held_removals = _ready_named(conn, item_id, rows, held_removals,
                                     removed_from)

        def store_rows():
            # stored in pages when many: one commit holds the household's
            # locks for as long as its rows take
            for i in range(0, len(rows), 250):
                upsert_transactions(conn, rows[i:i + 250])
            if held_removals:
                mark_removed(conn, held_removals)
        # the cursor is persisted ONLY after full pagination succeeded
        # A clean sync clears only the webhook flags a working pull
        # disproves — an ITEM ERROR or a revoked consent, and only one
        # recorded before this run began. PENDING_EXPIRATION,
        # PENDING_DISCONNECT and NEW_ACCOUNTS_AVAILABLE are sent once and
        # all still sync cleanly, so they stay until LOGIN_REPAIRED, an
        # update-mode completion or a relink clears them; dropping them here
        # would hide the re-auth door until the connection actually broke.
        # …and never resurrect an archived item: disconnect can land while
        # a sync is in flight, and 'archived' must win over both the 'ok'
        # here and the error stamp below
        # While new accounts wait to be shared, the webhook door records an
        # error on the status rather than over that one-time flag; an error
        # it recorded after this run began is news this success cannot
        # speak to, the same rule as the flags above.
        def store_place():
            conn.execute(
                "UPDATE items SET tx_cursor=%s, "
                "status = CASE WHEN " + _ERROR_BESIDE_NEW_ACCOUNTS_SQL +
                " THEN status ELSE 'ok' END, "
                "tx_update_status=COALESCE(%s, tx_update_status), "
                "webhook_status = CASE WHEN " + _DISPROVED_FLAG_SQL +
                " THEN NULL ELSE webhook_status END, "
                "webhook_status_at = CASE WHEN " + _DISPROVED_FLAG_SQL +
                " THEN NULL ELSE webhook_status_at END "
                "WHERE id=%s AND COALESCE(status,'') != 'archived'",
                (next_cursor, started, update_status, started, started,
                 item_id))
        if held_back is not None and len(rows) <= _ONE_STEP_ROWS:
            from ..engine import merchant_identity, people as _people
            from .reanchor import hold_pairing_lock
            try:
                with conn.transaction():
                    if rows or held_removals:
                        # every household lock a step below takes, in the
                        # one order all writers keep, before any row
                        hold_pairing_lock(conn)
                        merchant_identity._lock_identity(conn)
                        _people._lock(conn)
                        store_rows()
                    store_place()
            except psycopg.errors.InFailedSqlTransaction:
                # a best-effort step inside the store failed and was passed
                # over; on its own it costs nothing, but it has spoiled the
                # one step. Stored the long way rather than never.
                log.warning("sync of item %s stored in steps", item_id,
                            exc_info=True)
                store_rows()
                store_place()
        else:
            store_rows()
            store_place()
        log_sync(conn, item_id, added, request_id=last_request_id,
                 modified=modified, removed=removed_n)
        # Close the reconnect-adoption guard on demonstrated success: the
        # backfill window is fully delivered AND a complete pagination ran
        # without the seam matcher claiming anything — the re-delivery has
        # dried up, so keeping the duplicate matcher pointed at live data
        # for the rest of the 14-day clock is pure false-positive risk:
        # a genuine settlement can be absorbed as a "duplicate" of its own
        # pending twin and silently dropped. The clock stays as the
        # backstop for an item that never gets here.
        if (skipped_adopted == 0
                and (update_status or conn.execute(
                    "SELECT tx_update_status FROM items WHERE id=%s",
                    (item_id,)).fetchone()["tx_update_status"])
                == "HISTORICAL_UPDATE_COMPLETE"):
            from . import adopt as _adopt
            _adopt.mark_reconciled_if_settled(conn, item_id)
        # …and, from the same successful run, when the BANK last fed Plaid.
        # A sync that adds nothing is the common case, and this is the only
        # figure that says whether that means "nothing happened" or "Plaid
        # has not heard from your bank since this morning".
        record_bank_update(conn, client, token, item_id)
        record_institution_health(conn, client, item_id)
        # The guard is NOT closed here. Closing it after the first full
        # pagination would let duplicates through: Plaid keeps delivering
        # for days, and a charge that was pending when the backup was taken
        # returns later as a different transaction. The guard expires on
        # its own after adopt.RECONCILE_DAYS, which
        # is the width of that overlap rather than the width of one sync.
        return {"added": added, "modified": modified, "removed": removed_n,
                "skipped_import_duplicates": skipped_imports,
                "skipped_already_restored": skipped_adopted}
    except PlaidError as e:
        conn.execute("UPDATE items SET status=%s WHERE id=%s "
                     "AND COALESCE(status,'') != 'archived'",
                     (f"error:{e.code}", item_id))
        log_sync(conn, item_id, 0, error=str(e), request_id=e.request_id)
        raise


# ---- non-transaction products: liabilities + investment holdings -----------
#
# Holdings only, deliberately: investment TRANSACTIONS are budget-excluded
# anyway, and holdings alone back Net Worth / Top holdings / the fees
# estimate.
#
# Cadence: the worker's hourly sweep calls sync_products roughly once per
# DAY per tenant (job_runs heartbeat 'plaid-products', >20h stale ⇒ due):
# due dates and positions move daily at most, and /liabilities/get +
# /investments/holdings/get are per-request billed products.


# A failing connection is not one kind of thing: not every status that is
# not 'ok' deserves a red dot, "sync failing", and a Link update-mode
# button. Plaid documents
# these as transient — the bank is down or slow, and the next poll fixes
# it with no human involved — while only a second group actually needs
# the person to sign in again. Sending someone through re-auth for a bank
# that is merely down teaches them the warning means nothing, which is
# worse than showing no warning at all.
TRANSIENT_CODES = frozenset({
    "INSTITUTION_DOWN", "INSTITUTION_NOT_RESPONDING",
    "INSTITUTION_NOT_AVAILABLE", "INSTITUTION_STATUS_UNAVAILABLE",
    "INTERNAL_SERVER_ERROR", "PLANNED_MAINTENANCE", "RATE_LIMIT_EXCEEDED",
    "PRODUCT_NOT_READY",
    # no answer from Plaid at all (a timeout, a reset connection): the
    # next poll is the fix, never a re-link
    TRANSPORT_CODE,
    # no Plaid code: a SimpleFIN or MX pull that got no usable answer is
    # stored under the class of its error. HTTPStatusError is an answer
    # that was no sign-in refusal (that one is stored as such): a 5xx or a
    # rate limit nearly always. One that goes on for days is not left here
    # (web/pages._feed_status_kind).
    "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout",
    "ConnectError", "ReadError", "WriteError", "CloseError", "ProxyError",
    "RemoteProtocolError", "HTTPStatusError",
})

# These end at Link's update mode (or, for a revoked consent, a fresh
# link). Plaid's own guidance per webhook code.
REAUTH_CODES = frozenset({
    "ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "PENDING_DISCONNECT",
    "USER_PERMISSION_REVOKED", "ACCESS_NOT_GRANTED", "ITEM_LOCKED",
    "NEW_ACCOUNTS_AVAILABLE",
    # no Plaid code: what an MX bank, a SimpleFIN token or a Coinbase key
    # that was refused stores
    "LoginRequired",
    # MX refused the household's API key
    "LOGIN_REQUIRED",
})

# The webhook receiver stores its own vocabulary on webhook_status; map
# both it and an `error:CODE` sync status through one function so the
# clients never have to know which door wrote the string.
_WEBHOOK_WORDS = {
    "pending_expiration": "PENDING_EXPIRATION",
    "pending_disconnect": "PENDING_DISCONNECT",
    "revoked": "USER_PERMISSION_REVOKED",
    "new_accounts": "NEW_ACCOUNTS_AVAILABLE",
}


def status_kind(status: str | None) -> str:
    """What a connection's status MEANS to the person looking at it.

    'ok'        — working.
    'retrying'  — the bank or Plaid is having trouble; the next poll
                  clears it and there is nothing to do. Never offer a fix
                  button here: update mode cannot repair an institution
                  outage, and the click that appears to work is what
                  makes the next real warning ignorable.
    'reauth'    — the person must sign in again (or share new accounts),
                  for a Plaid Item through Link's update mode.
    'gone'      — the Item no longer exists at Plaid; only a fresh link
                  brings it back.
    'attention' — an error we have not classified. Deliberately the
                  fallback so a new Plaid code surfaces rather than
                  silently reading as healthy.
    """
    st = (status or "ok").strip()
    if st in ("", "ok"):
        return "ok"
    if st in ("reaped", "plaid-gone"):
        return "gone"
    if st in ("restored", "stale"):
        return "retrying"
    code = _WEBHOOK_WORDS.get(st) or (
        st.split(":", 1)[1] if st.startswith("error:") else st.upper())
    if code in TRANSIENT_CODES:
        return "retrying"
    if code in REAUTH_CODES:
        return "reauth"
    if code in ("ITEM_NOT_FOUND", "NO_TOKEN"):
        return "gone"
    return "attention"


# How stale the cached institution health may get before the hourly sync
# spends a Plaid call refreshing it. Well under the 24 h the clients stop
# trusting it at, so the displayed value is never the throttle's fault.
HEALTH_MAX_AGE_H = 6


def _fresher_than(stamp: str, hours: int) -> bool:
    """True when an ISO stamp is younger than `hours`. An unreadable or
    future-dated stamp is treated as stale — refreshing once too often
    beats never refreshing again on one bad write."""
    try:
        seen = dt.datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=dt.timezone.utc)
    age = dt.datetime.now(dt.timezone.utc) - seen
    return dt.timedelta(0) <= age < dt.timedelta(hours=hours)


def record_institution_health(conn, client: "Client", item_id: str) -> None:
    """Cache Plaid's institution-wide login health on the item.

    The status dot is honest about the ITEM — but when a bank's own OAuth
    is degraded fleet-wide, the item still syncs and stays green while a
    reconnect attempt dies on the bank's error page with no context. The
    hourly sync stamps `institution_health` into items.raw so the clients
    can show "the bank is having trouble" without any new live call.
    Best-effort like record_bank_update: health that cannot be read must
    never fail a sync that landed rows."""
    try:
        row = conn.execute("SELECT institution_id, raw FROM items "
                           "WHERE id=%s", (item_id,)).fetchone()
        inst_id = row and row["institution_id"]
        if not inst_id:
            return
        # Throttled, because the sync it hangs off is hourly and this is
        # not: the display side only trusts the stored value for a day, so
        # re-fetching it twelve times a day buys nothing and adds one
        # /institutions/get_by_id per item per hour to the same client_id
        # rate limit the sweep's bucketing exists to protect. One local
        # read of what we already stored decides.
        prev = (row["raw"] or {}) if isinstance(row["raw"], dict) else {}
        as_of = ((prev.get("institution_health") or {}).get("as_of")
                 if isinstance(prev.get("institution_health"), dict) else None)
        if as_of and _fresher_than(as_of, HEALTH_MAX_AGE_H):
            return
        r = client.post("/institutions/get_by_id",
                        {"institution_id": inst_id, "country_codes": ["US"],
                         "options": {"include_status": True}})
        st = (((r.get("institution") or {}).get("status") or {})
              .get("item_logins") or {})
        if not st.get("status"):
            return
        conn.execute(
            "UPDATE items SET raw = COALESCE(raw,'{}'::jsonb) || %s "
            "WHERE id=%s",
            (jsonb({"institution_health": {
                "logins": st["status"],
                "as_of": dt.datetime.now(dt.timezone.utc).isoformat()}}),
             item_id))
    except Exception:                                    # noqa: BLE001
        log.debug("institution health read failed item=%s", item_id,
                  exc_info=True)


def record_bank_update(conn, client: "Client", token: str, item_id: str) -> None:
    """Stamp when the BANK last gave Plaid new data for this item.

    The distinction the UI could not draw before: `sync_log.ran_at` is when
    WE last asked Plaid, and Plaid answers out of its own copy. The copy
    refreshes on Plaid's schedule (a few times a day for most
    institutions), so a sync that returns nothing is usually correct
    rather than broken — the bank simply has not sent anything since.
    /item/get carries the real timestamp and is included in the
    Transactions subscription, unlike /transactions/refresh, which would
    force a live pull and is billed per request (never called; see the
    Client docstring).

    Best-effort by construction: a sync that landed rows must not be
    reported as a failure because a cosmetic timestamp could not be read.
    """
    try:
        got = client.get_item(token)
        st = (got.get("status") or {})
        tx = st.get("transactions") or {}
        conn.execute("UPDATE items SET bank_updated_at=%s, bank_failed_at=%s "
                     "WHERE id=%s AND COALESCE(status,'') != 'archived'",
                     (tx.get("last_successful_update"),
                      tx.get("last_failed_update"), item_id))
        # Same call, second job: an Item's webhook is registered on the
        # LINK TOKEN, so an Item linked before this deployment had a
        # webhook URL — or before the operator set one at all — never
        # receives SYNC_UPDATES_AVAILABLE and falls back to the hourly
        # poll forever, silently. Nothing else would ever notice. Since
        # /item/get already tells us what is registered, reconcile it
        # here rather than adding a sweep.
        want = client.webhook_url()
        have = (got.get("item") or {}).get("webhook") or ""
        if want and want != have:
            client.post("/item/webhook/update",
                        {"access_token": token, "webhook": want})
            log.info("item %s webhook re-registered (%s → %s)",
                     item_id, have or "none", want)
    except Exception:                                    # noqa: BLE001
        log.debug("item status unavailable item=%s", item_id, exc_info=True)


def _product_unavailable(e: PlaidError) -> bool:
    """True for 'this item/institution simply doesn't do that product'
    errors — skip quietly. Everything else raises."""
    return (e.type in ("INVALID_INPUT", "ITEM_ERROR")
            or "NOT_SUPPORTED" in e.code or "CONSENT" in e.code)


def _record_product_issue(conn, item_id: str, product: str,
                          e: "PlaidError | None") -> None:
    """Remember (or clear) WHY a billed product returns nothing for this
    item — items.raw → product_issues → {product: {cause, code}}.

    _product_unavailable lumps two very different refusals together: a
    CONSENT error means the user never granted the product and a re-link
    in update mode can attach it; anything else (NOT_SUPPORTED and kin)
    means the institution cannot provide it. The sync rightly skips both —
    but the forecast then quietly draws no autopay line for the card, and
    no surface could say which cause it was, or that anything was missing
    at all. The connection card reads this and says so. Cleared (pass
    e=None) the moment the product answers, so a granted consent heals
    the notice without a new code path."""
    if e is None:
        conn.execute(
            "UPDATE items SET raw = raw #- ARRAY['product_issues', %s] "
            "WHERE id=%s AND raw->'product_issues' ? %s",
            (product, item_id, product))
        return
    cause = "consent" if "CONSENT" in e.code else "not_supported"
    # `product_issues` is a map keyed by product, and the clear path above
    # deletes a key out of it — on any other shape that delete raises and
    # the connection can never be marked healthy again. COALESCE only
    # substitutes for a MISSING value, so the shape is checked as well:
    # a value that is not a map is replaced rather than concatenated onto.
    conn.execute(
        "UPDATE items SET raw = jsonb_set(COALESCE(raw,'{}'::jsonb), "
        "ARRAY['product_issues'], CASE WHEN jsonb_typeof("
        "raw->'product_issues') = 'object' THEN raw->'product_issues' "
        "ELSE '{}'::jsonb END || %s) WHERE id=%s",
        (jsonb({product: {"cause": cause, "code": e.code}}), item_id))


def sync_liabilities(conn, item_id: str, client: Client | None = None,
                     token: str | None = None, transport=None) -> int:
    """/liabilities/get → upsert one row per account into `liabilities`
    (raw keeps Plaid's full object; forecast.py reads
    next_payment_due_date / last_statement_balance out of it). Returns rows
    written; 0 when the product is unavailable for this item."""
    client = client or Client.for_tenant(conn, transport=transport)
    token = token or get_access_token(conn, item_id)
    if not token:
        return 0
    try:
        data = client.get_liabilities(token)
    except PlaidError as e:
        if _product_unavailable(e):
            _record_product_issue(conn, item_id, "liabilities", e)
            return 0
        raise
    _record_product_issue(conn, item_id, "liabilities", None)
    n = 0
    for kind in ("credit", "mortgage", "student"):
        for entry in (data.get("liabilities") or {}).get(kind) or []:
            if not entry.get("account_id"):
                continue
            conn.execute(
                """INSERT INTO liabilities (account_id, as_of, raw)
                   VALUES (%s, now(), %s)
                   ON CONFLICT (tenant_id, account_id)
                   DO UPDATE SET as_of=now(), raw=EXCLUDED.raw""",
                # the loan's number, its payment reference and the home
                # address have no use here and would otherwise sit in
                # plaintext and ride the export
                (entry["account_id"], jsonb(scrub_raw(entry))))
            n += 1
    return n


def sync_holdings(conn, item_id: str, client: Client | None = None,
                  token: str | None = None, transport=None) -> int:
    """/investments/holdings/get → replace the `holdings` rows of this
    item's investment accounts (delete-then-insert per account: a sold
    position must disappear). Skips items with no
    investment accounts without an API call. Returns holdings written."""
    # the item's investment accounts, plus any account of the item that
    # holds positions from an earlier sync whatever its type — those are
    # the rows this replace owns, and a sold position on one must go
    ours = {r["id"] for r in conn.execute(
        """SELECT a.id FROM accounts a WHERE a.item_id=%s
              AND (a.type='investment' OR EXISTS (
                    SELECT 1 FROM holdings h WHERE h.account_id = a.id))""",
        (item_id,))}
    if not ours:
        return 0
    client = client or Client.for_tenant(conn, transport=transport)
    token = token or get_access_token(conn, item_id)
    if not token:
        return 0
    try:
        hold = client.get_investment_holdings(token)
    except PlaidError as e:
        if _product_unavailable(e):
            _record_product_issue(conn, item_id, "investments", e)
            return 0
        raise
    _record_product_issue(conn, item_id, "investments", None)
    secs = {s["security_id"]: s for s in hold.get("securities") or []}

    def sym_name(sid):
        s = secs.get(sid, {})
        return (s.get("ticker_symbol") or s.get("cusip") or sid,
                s.get("name") or s.get("ticker_symbol") or sid)

    inv_accts = {a["account_id"] for a in hold.get("accounts") or []
                 if a.get("type") == "investment"}
    # The rows are built in full BEFORE the replace, and the replace is
    # one transaction: on an autocommit connection a per-account DELETE
    # would commit on its own, so a bad holding further down the
    # response would leave the account with no positions at all until the
    # next successful run, and every net-worth read in between would see $0
    # Holdings are one row per (account, symbol), and a feed can report one
    # symbol under two securities in the same account. Written one by one,
    # the second would overwrite the first under that key and the account's
    # positions would be short of what the feed reports; so positions that
    # share a symbol are added together first.
    merged: dict[tuple, dict] = {}
    for h in hold.get("holdings") or []:
        if not isinstance(h, dict) or not h.get("account_id"):
            continue
        sym, nm = sym_name(h.get("security_id"))
        m = merged.get((h["account_id"], sym))
        if m is None:
            merged[(h["account_id"], sym)] = {
                "name": nm, "quantity": h.get("quantity"),
                "price": h.get("institution_price"),
                "value": h.get("institution_value"), "raw": [scrub_raw(h)]}
            continue
        for k, src in (("quantity", "quantity"), ("value", "institution_value")):
            if h.get(src) is not None:
                m[k] = (m[k] or 0) + h[src]
        m["raw"].append(scrub_raw(h))
        # one price for the merged position, the one its value implies, so
        # quantity × price (what the net-worth history multiplies) still
        # equals the value the feed reported
        if m["quantity"] and m["value"] is not None:
            m["price"] = m["value"] / m["quantity"]
        elif m["price"] is None:
            m["price"] = h.get("institution_price")
    rows = [(aid, sym, m["name"], m["quantity"], m["price"], m["value"],
             jsonb(m["raw"][0] if len(m["raw"]) == 1
                   else _merged_raw(m["raw"])))
            for (aid, sym), m in merged.items()]
    # Replace covers every account we are about to WRITE, not just the
    # ones the response calls investment: a holding whose account Plaid
    # types as something else (or omits from `accounts` altogether) would
    # be inserted and then never deleted, so a position sold from it would
    # stay in net worth forever. Our own investment accounts join the set too,
    # so one that sold everything is cleared rather than left frozen.
    with conn.transaction():
        for aid in ours | inv_accts | {r[0] for r in rows}:
            conn.execute("DELETE FROM holdings WHERE account_id=%s", (aid,))
        for row in rows:
            conn.execute(
                """INSERT INTO holdings (account_id, symbol, name, quantity,
                       price, value, as_of, raw)
                   VALUES (%s,%s,%s,%s,%s,%s,now(),%s)
                   ON CONFLICT (tenant_id, account_id, symbol)
                   DO UPDATE SET name=EXCLUDED.name, quantity=EXCLUDED.quantity,
                       price=EXCLUDED.price, value=EXCLUDED.value,
                       as_of=now(), raw=EXCLUDED.raw""", row)
    return len(rows)


def _merged_raw(lots: list[dict]) -> dict:
    """The stored source record of a position merged from several lots.
    The P/L reader takes a holding's cost basis from the top level of its
    record, so the lots' bases are added up there: a lot without one counts
    at its value, the same "no basis means no gain" rule the reader applies
    to a single holding. With no basis on any lot the key is left out and
    the whole position reads that way."""
    out: dict = {"holdings": lots}
    if any(h.get("cost_basis") is not None for h in lots):
        out["cost_basis"] = sum(
            float(h["cost_basis"]) if h.get("cost_basis") is not None
            else float(h.get("institution_value") or 0) for h in lots)
    return out


def sync_products(conn, item_id: str, transport=None) -> dict:
    """Liabilities + holdings for one item, one shared client/token.
    The worker calls this daily; the per-item manual sync route calls it
    too so 'sync now' refreshes everything.

    What to pull is ``extra_products`` and nothing else — requesting
    /liabilities/get or /investments/holdings/get can ATTACH the billed
    product to the Item, so an instance that does not want them must never
    touch the endpoints, and a link door that asks the same question must
    get the same answer. With no add-on to narrow it, that answer is both
    products unless the owner opts out (their keys, their Plaid bill), so
    the sync never pulls products no link asked consent for."""
    want_liab = plaid_product_allowed(conn, "liabilities")
    want_inv = plaid_product_allowed(conn, "investments")
    if not (want_liab or want_inv):
        return {"liabilities": 0, "holdings": 0}
    client = Client.for_tenant(conn, transport=transport)
    token = get_access_token(conn, item_id)
    if not token:
        return {"liabilities": 0, "holdings": 0}
    return {
        "liabilities": sync_liabilities(conn, item_id, client, token)
        if want_liab else 0,
        "holdings": sync_holdings(conn, item_id, client, token)
        if want_inv else 0,
    }
