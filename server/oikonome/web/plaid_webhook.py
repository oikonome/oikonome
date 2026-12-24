"""Plaid webhook receiver — webhook-driven sync on top of the hourly poll.

POST /api/plaid/webhook has NO session auth (Plaid calls it); authenticity
is the Plaid-Verification header: a JWT signed ES256 by Plaid, validated
against the JWK fetched from /webhook_verification_key/get (Plaid's
documented webhook-verification scheme). The JWT's request_body_sha256
claim binds the signature to the exact raw body, and iat is capped at
5 minutes to stop replays. Anything unverified is a 401.

Verification runs under the PLATFORM env credentials
(OIKONOME_PLAID_CLIENT_ID/SECRET/ENV) — so the webhook URL is only ever
registered on Items linked under those same keys, and only when the
env-level OIKONOME_PLAID_WEBHOOK_URL is set (sync/plaid.Client.webhook_url).
An Item on a household's own keys stays on the poll. Without env creds the
endpoint rejects everything.

Handled events:
  * TRANSACTIONS / SYNC_UPDATES_AVAILABLE → resolve item_id → tenant
    (admin connection: items are per-tenant RLS rows) and enqueue a
    scoped arq `sync_item` job. Never sync inline in the request.
  * ITEM / ERROR, PENDING_EXPIRATION, PENDING_DISCONNECT,
    USER_PERMISSION_REVOKED, NEW_ACCOUNTS_AVAILABLE → record
    webhook_status on the item row (migration 041) for the re-auth UX
    and the future zombie-Item reaper. A later clean sync clears it,
    as does LOGIN_REPAIRED, which is Plaid saying the Item healed
    without the person doing anything.
  * LINK / SESSION_FINISHED, ITEM_ADD_RESULT → a Hosted Link add session
    the person finished. Resolve the link token to the household through
    its recorded session (jobs/plaid_links) and enqueue
    `plaid_link_finish`, which exchanges the public token on the worker —
    so a bank linked with no client left polling still arrives. The token
    in the payload is not used: the worker asks /link/token/get, the same
    answer the poll reads. Unknown or finished sessions are acknowledged
    and dropped; the worker's sweep is the floor under a lost webhook.

Like the other webhooks: per-IP rate limited and body-size capped before
buffering (unauthenticated endpoint, memory-DoS hygiene)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os

from ..envnum import env_float, env_int
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ..db import tenancy
from ..sync.plaid import ENV_URLS, PlaidError, instance_env
from .security import _sec_event, current_ip, limit

log = logging.getLogger(__name__)

router = APIRouter()

# Plaid webhook bodies are a few KB; cap before buffering — an unauthed
# endpoint must not read request.body() unbounded.
_MAX_BODY = 256 * 1024

# verified JWKs by kid. Plaid rotates keys rarely, and says a key has expired
# (expired_at set) only when asked for it, so a cached key is asked about
# again once it is _KEY_TTL old. A recheck that fails keeps it until it is
# _KEY_GRACE old: a short outage at Plaid refuses no webhook.
_KEY_CACHE: dict[str, dict] = {}
_KEY_TTL = 3600.0
_KEY_GRACE = 6 * 3600.0
# Both caches are keyed by a kid the REQUEST names, before any signature is
# checked — so an unauthenticated sender could grow them without bound.
# Plaid rotates keys rarely: a handful of live kids is the whole world, and
# clearing the table when it passes a small ceiling costs one extra key
# fetch, never correctness.
_CACHE_MAX = 64
# Plaid key ids are short opaque strings; anything longer is not one.
_KID_MAX = 256
_TRANSPORT = None            # tests inject an httpx.MockTransport here

# This endpoint is UNAUTHENTICATED and the
# key fetch happens BEFORE the signature check (the key is what checks the
# signature). Three defenses so an attacker spraying novel `kid`s can't turn
# each request into a blocking, authenticated round-trip to Plaid on the
# sole event loop:
#   1. the fetch is async (httpx.AsyncClient) and awaited — it never blocks
#      the loop while other requests wait;
#   2. a short NEGATIVE cache: a kid we just failed to resolve short-circuits
#      to 401 for _NEG_TTL seconds, so novel-kid spray can't re-fetch;
#   3. a global ceiling on CONCURRENT outbound key fetches — a burst can't
#      pile unbounded authenticated calls onto Plaid under the platform credentials.
_NEG_CACHE: dict[str, float] = {}       # kid -> monotonic expiry
_NEG_TTL = env_float("OIKONOME_PLAID_WEBHOOK_NEG_TTL", 60.0, lo=0.0)
_FETCH_CEILING = env_int("OIKONOME_PLAID_WEBHOOK_FETCH_CEILING", 4, lo=1)
# asyncio.Semaphore construction needs no running loop on 3.10+.
_FETCH_SEM = asyncio.Semaphore(_FETCH_CEILING)


def _platform_creds() -> tuple[str, str, str] | None:
    """The platform's keys and the environment they belong to, or None.
    An OIKONOME_PLAID_ENV naming no environment fetches no key (so every
    webhook is refused) rather than sending the keys to production."""
    cid = os.environ.get("OIKONOME_PLAID_CLIENT_ID")
    secret = os.environ.get("OIKONOME_PLAID_SECRET")
    if not cid or not secret:
        return None
    try:
        env = instance_env()
    except PlaidError:
        log.warning("plaid webhook: OIKONOME_PLAID_ENV names no Plaid "
                    "environment; no verification key is fetched")
        return None
    return cid, secret, ENV_URLS[env]


async def _fetch_key(kid: str) -> dict | None:
    """POST /webhook_verification_key/get — async, never raises, never
    blocks the event loop."""
    creds = _platform_creds()
    if not creds:
        return None
    cid, secret, base_url = creds
    try:
        async with httpx.AsyncClient(
                base_url=base_url, transport=_TRANSPORT,
                timeout=httpx.Timeout(10, connect=5)) as http:
            r = await http.post("/webhook_verification_key/get",
                                json={"client_id": cid, "secret": secret,
                                      "key_id": kid})
            if r.status_code != 200:
                return None
            key = r.json().get("key")
            return key if isinstance(key, dict) else None
    except Exception:                                      # noqa: BLE001
        return None


async def _key_for(kid: str) -> dict | None:
    jwk = _KEY_CACHE.get(kid)
    known = None             # what stands if it cannot be asked about now
    if jwk is not None and not jwk.get("expired_at"):
        age = time.monotonic() - jwk["fetched"]
        if age < _KEY_TTL:
            return jwk
        known = jwk if age < _KEY_GRACE else None
    # negative cache: a kid we recently failed to resolve costs no fetch
    exp = _NEG_CACHE.get(kid)
    if exp is not None:
        if exp > time.monotonic():
            return known
        _NEG_CACHE.pop(kid, None)
    # global ceiling: a concurrency burst must not pile authenticated fetches
    # onto Plaid. Exhaustion is transient (don't poison a legit kid) — fail
    # this one verification (401); the hourly poll remains the reconcile floor.
    if _FETCH_SEM.locked():
        return known
    async with _FETCH_SEM:
        jwk = await _fetch_key(kid)
    if jwk:
        if len(_KEY_CACHE) >= _CACHE_MAX:
            _KEY_CACHE.clear()
        jwk = _KEY_CACHE[kid] = {**jwk, "fetched": time.monotonic()}
        return jwk
    if len(_NEG_CACHE) >= _CACHE_MAX:
        _NEG_CACHE.clear()
    _NEG_CACHE[kid] = time.monotonic() + _NEG_TTL
    return known


def _b64url(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _refuse(why: str) -> bool:
    """Every 401 says why in the log — which stage refused, never the
    secret material. A webhook Plaid confirms it fired but the app turns
    away with a bare 401 is undiagnosable from the outside; the reason
    costs nothing and is what an operator needs.

    `why` is always one of a FIXED set of stage tokens, never a value from
    the JWT: this stream is parsed by a log-based banner, and the unauthenticated
    header's kid/alg would otherwise let anyone write a forged
    `event=autoban ip=…` record into it. _sec_event also sanitises every
    field, so a second record is unrepresentable either way."""
    _sec_event("plaid_webhook_refused", current_ip(), reason=why)
    return False


async def verify(header_jwt: str, body: bytes) -> bool:
    """True iff `header_jwt` (the Plaid-Verification header) is a valid,
    fresh Plaid ES256 JWT whose request_body_sha256 matches `body`. Async
    so the key fetch never blocks the sole event loop."""
    if not header_jwt:
        return _refuse("no_header")
    try:
        h_b64, p_b64, s_b64 = header_jwt.split(".")
        hdr = json.loads(_b64url(h_b64))
    except (ValueError, AttributeError):
        return _refuse("malformed")
    # The header is attacker-chosen JSON: it may decode to an array, a
    # number or a string, and its kid to anything at all. Only an object
    # with a short string kid is a header — the kid is a cache key and a
    # field in an outbound request, so it must be hashable and bounded.
    if not isinstance(hdr, dict):
        return _refuse("malformed")
    kid = hdr.get("kid")
    if not isinstance(kid, str) or not 0 < len(kid) <= _KID_MAX:
        return _refuse("malformed")
    # pin the algorithm — accepting attacker-chosen algs (none/HS256) is
    # the classic JWT verification bypass
    if hdr.get("alg") != "ES256":
        return _refuse("bad_alg")
    jwk = await _key_for(kid)
    if not jwk:
        # fetch failed, negative-cached, or at the fetch ceiling
        return _refuse("no_key")
    if jwk.get("expired_at") or jwk.get("kty") != "EC" \
            or jwk.get("crv") != "P-256":
        return _refuse("bad_key")
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import \
        encode_dss_signature
    try:
        pub = ec.EllipticCurvePublicNumbers(
            int.from_bytes(_b64url(jwk["x"]), "big"),
            int.from_bytes(_b64url(jwk["y"]), "big"),
            ec.SECP256R1()).public_key()
        sig = _b64url(s_b64)
        if len(sig) != 64:                       # JOSE raw r||s, not DER
            return _refuse("bad_sig")
        pub.verify(
            encode_dss_signature(int.from_bytes(sig[:32], "big"),
                                 int.from_bytes(sig[32:], "big")),
            f"{h_b64}.{p_b64}".encode(), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, KeyError, TypeError):
        return _refuse("bad_sig")
    try:
        claims = json.loads(_b64url(p_b64))
    except ValueError:
        return _refuse("bad_claims")
    if not isinstance(claims, dict):
        return _refuse("bad_claims")
    iat = claims.get("iat")
    if not isinstance(iat, (int, float)) or isinstance(iat, bool) \
            or abs(time.time() - iat) > 300:     # 5-min freshness (replay)
        return _refuse("stale")
    want = claims.get("request_body_sha256")
    if not isinstance(want, str):
        return _refuse("no_body_hash")
    if not hmac.compare_digest(want, hashlib.sha256(body).hexdigest()):
        return _refuse("body_hash_mismatch")
    return True


# ---- event handling --------------------------------------------------------


# How long a webhook write waits on an items row another transaction holds
# (a sync mid-write). Past it the write fails and Plaid redelivers, rather
# than a request thread waiting out whatever the holder is doing.
_LOCK_TIMEOUT = "5s"


def _admin():
    """The tenantless admin connection the webhook works on, with a bounded
    connect (tenancy) and a bounded wait on row locks."""
    admin = tenancy.admin_connect()
    try:
        admin.execute("SELECT set_config('lock_timeout', %s, false)",
                      (_LOCK_TIMEOUT,))
    except Exception:
        admin.close()
        raise
    return admin


def _tenant_for_item(item_id: str) -> str | None:
    """items rows are per-tenant (RLS); the webhook is tenantless, so the
    lookup runs on the admin connection."""
    admin = _admin()
    try:
        # suspended tenants don't sync (suspension is total — the hourly
        # sweep also skips them); a webhook must not sneak one in. Archived
        # items don't either: after disconnect (/item/remove + archive) a
        # late webhook must not enqueue a sync that would stamp
        # error:ITEM_NOT_FOUND over 'archived'.
        return _live_tenant(admin, item_id, active_only=True)
    finally:
        admin.close()


def _live_tenant(admin, item_id: str, *, active_only: bool = False) -> str | None:
    """The ONE tenant whose row for this Plaid item is the live connection.

    items is keyed (tenant_id, id), and a restore copies the source's Plaid
    item id into the destination household as a 'restored' shell with no
    token of its own — so an item id can name rows in several tenants.
    The webhook is tenantless and runs without RLS, so every read and write
    it makes must pin the one tenant the connection belongs to: the row
    holding an access token, never a restored shell or an archived row."""
    tenant_join = ("JOIN tenants t ON t.id = i.tenant_id AND t.status = 'active'"
                   if active_only else "")
    row = admin.execute(
        f"""SELECT i.tenant_id FROM items i {tenant_join}
            WHERE i.id=%s AND i.aggregator='plaid'
              AND COALESCE(i.status,'') NOT IN ('archived', 'restored')
            ORDER BY (i.access_token IS NULL), i.tenant_id
            LIMIT 1""",
        (item_id,)).fetchone()
    return str(row["tenant_id"]) if row else None


async def _enqueue_sync(tenant_id: str, item_id: str) -> bool:
    """Queue the scoped sync through arq — the webhook request must never
    run a sync inline — on the one pool the process keeps for its event
    loop. False (logged) when Redis is unreachable: the handler then
    answers 503 so Plaid delivers the event again.

    The job is a plain pull; one that reaches an Item no pull has touched
    yet does that Item's first pull instead (worker._sync_item_body), so a
    TRANSACTIONS webhook that beats the queued first-sync job neither
    announces the new bank's history as new charges nor leaves its
    holdings and liabilities behind."""
    from ..jobs import worker
    ok = await worker.enqueue_job("sync_item", tenant_id, item_id)
    if not ok:
        log.warning("plaid webhook: enqueue failed item=%s", item_id)
    return ok


# LINK webhook codes that mean an add session may have a token to exchange
_LINK_FINISHED = ("SESSION_FINISHED", "ITEM_ADD_RESULT")


def _link_tokens(event: dict) -> list[str]:
    """The public tokens a LINK webhook names: ITEM_ADD_RESULT's one,
    SESSION_FINISHED's list (Plaid's word on which banks the session
    made, reconciled against what was exchanged)."""
    raw = [event.get("public_token")]
    if isinstance(event.get("public_tokens"), list):
        raw += event["public_tokens"][:20]
    return [t for t in raw if isinstance(t, str) and 0 < len(t) <= 512]


async def _enqueue_link_finish(tenant_id: str, link_token: str,
                               tokens: list | None = None) -> bool:
    """Queue the server-side finish of a link session on the worker. False
    (logged) when Redis is unreachable; the handler answers 503 so Plaid
    tries again, and the sweep remains the floor."""
    from ..jobs import worker
    ok = await worker.enqueue_job("plaid_link_finish", tenant_id, link_token,
                                  *([tokens] if tokens else []))
    if not ok:
        log.warning("plaid webhook: link finish enqueue failed")
    return ok


def _queue_down() -> HTTPException:
    """An event this instance acted on but could not queue: a 503 asks
    Plaid to deliver it again, where a 200 would have dropped it for good
    (Plaid retries only an answer that is not a 200)."""
    return HTTPException(503, "queue unavailable — try again",
                         headers={"Retry-After": "30"})


def _error_code(evt: dict) -> str:
    """The event's error code, or UNKNOWN when the error is not an object
    carrying a string code — the status column takes it verbatim."""
    err = evt.get("error")
    code = err.get("error_code") if isinstance(err, dict) else None
    return code[:64] if isinstance(code, str) and code else "UNKNOWN"


# Plaid sends NEW_ACCOUNTS_AVAILABLE once, and only an update session with
# the shared-accounts checklist can act on it. The flag lives in
# webhook_status, which every other ITEM webhook also writes, so it must not
# be the slot a later, unrelated status lands in.
NEW_ACCOUNTS = "new_accounts"


# ITEM webhook codes we persist; everything else is acknowledged and
# dropped (the hourly poll discovers whatever state matters).
_ITEM_STATUS = {
    "ERROR": lambda evt: "error:" + _error_code(evt),
    "PENDING_EXPIRATION": lambda evt: "pending_expiration",
    # the sibling of PENDING_EXPIRATION: consent is about to lapse and
    # update mode is what prevents the disconnect, so it is surfaced
    # before the connection breaks.
    "PENDING_DISCONNECT": lambda evt: "pending_disconnect",
    "USER_PERMISSION_REVOKED": lambda evt: "revoked",
    # a bank the person opened a new account at. Plaid's guidance is to
    # prompt update mode so they can share it; ignoring this is why a
    # newly-opened account would simply never appear, with nothing on
    # screen suggesting the app knew.
    "NEW_ACCOUNTS_AVAILABLE": lambda evt: NEW_ACCOUNTS,
}

# The one that CLEARS rather than sets. Plaid fires LOGIN_REPAIRED when
# an Item healed without the person going through update mode (the bank
# resolved it, or they fixed credentials elsewhere), and its documented
# instruction is to stop showing the re-auth prompt. Without it the app
# keeps demanding a sign-in that is no longer needed until the next
# successful sync happens to clear the flag.
_ITEM_CLEARED = ("LOGIN_REPAIRED",)


def _clear_item_status(item_id: str) -> bool:
    """The Item healed on its own — drop the webhook flag AND an error
    status left by a failing sync, so the "needs attention" door closes
    at the moment Plaid says it should rather than an hour later.
    'archived' still wins: a disconnect must not be undone by a late
    webhook about the connection it released."""
    admin = _admin()
    try:
        tenant_id = _live_tenant(admin, item_id)
        if tenant_id is None:
            return False
        # …but not a new-accounts offer: the bank healing says nothing about
        # the accounts waiting to be shared, and Plaid never repeats it
        cur = admin.execute(
            "UPDATE items SET "
            "webhook_status = CASE WHEN webhook_status = %s "
            "THEN webhook_status END, "
            "webhook_status_at = CASE WHEN webhook_status = %s "
            "THEN webhook_status_at END, "
            "status='ok' WHERE id=%s AND tenant_id=%s AND aggregator='plaid' "
            "AND COALESCE(status,'') NOT IN ('archived', 'restored')",
            (NEW_ACCOUNTS, NEW_ACCOUNTS, item_id, tenant_id))
        return cur.rowcount > 0
    finally:
        admin.close()


def _breaks_the_item(status: str | None) -> bool:
    """An error or a revoked consent — the flags a working sync disproves,
    and the ones the connection's status can carry instead of the
    webhook slot."""
    return bool(status) and (status.startswith("error:")
                             or status == "revoked")


def _record_item_status(item_id: str, status: str) -> bool:
    """Record an ITEM webhook's flag without erasing a pending new-accounts
    offer.

    * An error or revoked consent arriving while new accounts wait goes on
      the connection's status instead, which the connections list shows
      first and a clean sync clears — so the person fixes the sign-in, and
      the update session that does it still carries the checklist.
    * The offer arriving over an error moves the error to the status the
      same way, rather than overwriting it.
    * An expiry warning while new accounts wait changes nothing: the
      update session the offer opens renews consent too.
    """
    admin = _admin()
    try:
        tenant_id = _live_tenant(admin, item_id)
        if tenant_id is None:
            return False
        with admin.transaction():
            row = admin.execute(
                "SELECT status, webhook_status FROM items "
                "WHERE id=%s AND tenant_id=%s AND aggregator='plaid' "
                "AND COALESCE(status,'') NOT IN ('archived', 'restored') "
                "FOR UPDATE", (item_id, tenant_id)).fetchone()
            if row is None:
                return False
            held = row["webhook_status"]
            new_status = row["status"]
            slot = status
            if held == NEW_ACCOUNTS and status != NEW_ACCOUNTS:
                if not _breaks_the_item(status):
                    return True
                new_status, slot = status, NEW_ACCOUNTS
            elif status == NEW_ACCOUNTS and _breaks_the_item(held) \
                    and (row["status"] or "ok") == "ok":
                new_status = held
            admin.execute(
                "UPDATE items SET status=%s, webhook_status=%s, "
                "webhook_status_at=now() WHERE id=%s AND tenant_id=%s",
                (new_status, slot, item_id, tenant_id))
        return True
    finally:
        admin.close()


@router.post("/api/plaid/webhook",
             dependencies=[Depends(limit("plaid_webhook", 120, 60))])
async def plaid_webhook(request: Request):
    """Plaid → us. Auth is the Plaid-Verification JWT, never a session."""
    clen = request.headers.get("content-length")
    if clen and clen.isdigit() and int(clen) > _MAX_BODY:
        raise HTTPException(413, "payload too large")
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > _MAX_BODY:
            raise HTTPException(413, "payload too large")
        chunks.append(chunk)
    payload = b"".join(chunks)
    if not await verify(request.headers.get("plaid-verification", ""),
                        payload):
        raise HTTPException(401, "webhook verification failed")
    try:
        event = json.loads(payload)
    except ValueError:
        raise HTTPException(400, "invalid payload")
    if not isinstance(event, dict):
        raise HTTPException(400, "invalid payload")
    wtype = event.get("webhook_type")
    wcode = event.get("webhook_code")
    item_id = event.get("item_id")
    item_id = item_id if isinstance(item_id, str) else ""
    disposition = "ignored"
    # INITIAL_UPDATE / HISTORICAL_UPDATE matter for the same reason as
    # SYNC_UPDATES_AVAILABLE: each says "more transactions are ready".
    # HISTORICAL_UPDATE especially — it fires when the full backfill
    # window has landed, and the sync it triggers records
    # HISTORICAL_UPDATE_COMPLETE on the item, which is what the setup
    # wizard's step-2 gate is waiting to see.
    if wtype == "TRANSACTIONS" and wcode in (
            "SYNC_UPDATES_AVAILABLE", "INITIAL_UPDATE",
            "HISTORICAL_UPDATE") and item_id:
        tenant_id = await asyncio.to_thread(_tenant_for_item, item_id)
        if tenant_id:
            if not await _enqueue_sync(tenant_id, item_id):
                raise _queue_down()
            disposition = "sync-enqueued"
        else:
            disposition = "unknown-item"
    elif wtype == "ITEM" and wcode in _ITEM_STATUS and item_id:
        status = _ITEM_STATUS[wcode](event)
        recorded = await asyncio.to_thread(_record_item_status, item_id,
                                           status)
        disposition = "status-recorded" if recorded else "unknown-item"
    elif wtype == "LINK" and wcode in _LINK_FINISHED:
        link_token = event.get("link_token")
        tenant_id = None
        if isinstance(link_token, str) and 0 < len(link_token) <= 512:
            from ..jobs import plaid_links
            tenant_id = await asyncio.to_thread(plaid_links.tenant_for_link,
                                                link_token)
        tokens = _link_tokens(event)
        if tenant_id:
            if not await _enqueue_link_finish(tenant_id, link_token,
                                              tokens):
                raise _queue_down()
            disposition = "link-finish-enqueued"
        else:
            if tokens:
                # a bank for a session past its window (or never ours):
                # the residual the window bounds — named by Plaid's
                # session id only, never by a token
                lsid = event.get("link_session_id")
                log.warning("plaid LINK %s for no open session (link "
                            "session %s)", wcode,
                            lsid[:64] if isinstance(lsid, str) else "?")
            disposition = "unknown-link"
    elif wtype == "ITEM" and wcode in _ITEM_CLEARED and item_id:
        cleared = await asyncio.to_thread(_clear_item_status, item_id)
        disposition = "status-cleared" if cleared else "unknown-item"
    return {"received": True, "disposition": disposition}
