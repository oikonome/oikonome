"""Request-security primitives: cross-origin write protection + rate
limiting.

CSRF stance: all auth is a SameSite=Lax cookie, so the remaining CSRF
vector is cross-site POSTs. Every modern browser attaches an Origin header
to cross-site POST/PUT/DELETE — the middleware rejects writes whose
Origin/Referer host differs from the request host. Non-browser clients
(curl, tests) send neither header and pass. This is the OWASP-recommended
origin-verification defense; per-form tokens can layer on later if a
threat model demands them.

Rate limiting: sliding window per (route, client IP).

 * Client IP — the socket peer by default. X-Forwarded-For is only
   honored when the peer is listed in OIKONOME_TRUSTED_PROXIES
   (comma-separated IPs/CIDRs): walk the chain right-to-left past
   trusted hops, take the first untrusted one. Unset (the default),
   the header is ignored entirely — an unproxied instance must never
   let a client pick its own bucket with a forged header. The one
   exception is a port published on loopback only
   (OIKONOME_BIND_ADDRESS=127.0.0.1): there the container's own
   address is the host's port forwarder and is trusted too (see
   _is_own_forwarder).
 * Store — Redis (REDIS_URL, already in compose for arq) when
   available, so limits hold across workers/processes; the in-memory
   window is the fallback (single-process self-host, or Redis down —
   degraded beats locked-out).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import sys
import threading
import time
import typing
from collections import deque
from contextvars import ContextVar
from urllib.parse import urlsplit

import anyio
from fastapi import HTTPException, Request
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import compile_path

_WRITE = {"POST", "PUT", "PATCH", "DELETE"}

# Security event log — ONE stable single-line format so an operator can point
# fail2ban (or any log tail) at it. Fields are space-separated key=value; ip is
# the app's RESOLVED client IP (past any trusted proxy / Cloudflare), so a
# host-side jail bans the real offender even when every packet arrives from a
# CF edge address. Never carries a password, token, or email — ip + route only.
#
# The app's other logs land in an in-process ring buffer (feedback
# observability), whose root handler would otherwise swallow these before they
# reach container stdout — where an external fail2ban jail actually reads. So
# give this logger its OWN stdout handler; propagation stays on so events still
# show up in the observability ring too.
_seclog = logging.getLogger("oikonome.security")
if not any(getattr(h, "_oikonome_sec", False) for h in _seclog.handlers):
    _sec_h = logging.StreamHandler(sys.stdout)
    _sec_h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    _sec_h._oikonome_sec = True
    _seclog.addHandler(_sec_h)
    _seclog.setLevel(logging.WARNING)


# Several password-verifying doors (/api/sessions/revoke, /api/tokens/revoke,
# DELETE /api/users/{id}) must feed a failed guess into the ban / lockout
# signals, but the helper that checks the password has no `request`, and
# threading one through every call site invites a miss.
# The middleware already resolves the client IP for every request, so stash
# it here and let the shared step-up helper read it.
_req_ip: ContextVar[str] = ContextVar("oikonome_req_ip", default="")


def current_ip() -> str:
    """The resolved client IP for the request in flight ("" outside one)."""
    return _req_ip.get()


# The step-up doors count a wrong second factor against the SESSION that
# offered it (see `record_step_up_failure`), and the helpers that verify the
# code are handed a user id, not the request. The same middleware that
# stashes the IP stashes a fingerprint of the credential the request rode
# in on — the session cookie or the bearer token — so the bucket can be
# keyed by it without threading `request` through every posture door.
_req_cred: ContextVar[str] = ContextVar("oikonome_req_cred", default="")


def credential_fingerprint(request) -> str:
    """A one-way digest of the credential carried by `request` ("" when it
    carries none). Never the credential itself: this ends up in limiter
    keys, which Redis holds in the clear."""
    import hashlib
    from ..auth import api_tokens, device_tokens, sessions, widget_tokens
    # The same rule the resolver uses to pick the credential: a bearer
    # header counts only when it carries a token kind the instance issues;
    # any other Authorization value is ignored and the cookie decides. Keying
    # the bucket on a header the caller can vary would let a cookie holder
    # reset their own step-up lock on every request.
    auth = request.headers.get("authorization", "")
    bearer = auth[len("Bearer "):] if auth.startswith("Bearer ") else ""
    known = bearer and bearer.startswith((api_tokens.PREFIX,
                                          device_tokens.PREFIX,
                                          widget_tokens.PREFIX))
    cred = bearer if known else request.cookies.get(sessions.COOKIE_NAME, "")
    if not cred:
        return ""
    return hashlib.sha256(cred.encode()).hexdigest()[:32]


def current_credential() -> str:
    """The credential fingerprint for the request in flight ("" outside
    one, or on a request that carried none)."""
    return _req_cred.get()


# These lines are PARSED BY fail2ban, which jails on
# `oikonome-security event=autoban ip=<HOST>` matched anywhere in the line.
# Several call sites pass request-controlled values — `path=` is the ASGI
# scope path, already percent-DECODED by the server — so a request to
# `/x event=autoban ip=8.8.8.8` would otherwise emit a line containing a
# second, forged record, letting an unauthenticated client pick which
# address the host's firewall bans, including the operator's own or a
# shared CDN egress. Log injection, and the log is a control plane.
#
# The separators ARE the grammar: space between fields, `=` between key and
# value. So a value may contain neither, and control characters (a raw
# newline would forge a whole line) are gone too. Everything outside the
# safe set collapses to `_`, which keeps the line readable and greppable
# while making a second record unrepresentable.
_SEC_UNSAFE = re.compile(r"[^A-Za-z0-9._:/@\[\]-]")
_SEC_MAXLEN = 120


def _sec_field(value) -> str:
    """One log field, rendered so it cannot become two."""
    out = _SEC_UNSAFE.sub("_", str(value))[:_SEC_MAXLEN]
    return out or "-"


def _sec_event(event: str, ip: str, **fields) -> None:
    parts = [f"event={_sec_field(event)}", f"ip={_sec_field(ip)}"]
    parts += [f"{_sec_field(k)}={_sec_field(v)}"
              for k, v in fields.items() if v is not None]
    _seclog.warning("oikonome-security " + " ".join(parts))


# A request BODY must be bounded. Starlette buffers the whole body to build
# `Body(...)`/`Form(...)` before a handler — or its auth dependency — runs,
# so a single POST of a multi-GB JSON string to an UNAUTHENTICATED route
# (/api/invite/claim, /login, /signup, /forgot,
# passkey options) would OOM the shared container, taking every tenant down
# with it. Webhooks and file uploads refuse to read unbounded; the ordinary
# JSON/form routes need the same treatment.
#
# Enforced at the ASGI edge rather than per route: a per-route check runs too
# late — by then the bytes are already in memory, which is the whole problem.
BODY_LIMIT = 1 * 1024 * 1024          # ordinary JSON / form POSTs
UPLOAD_BODY_LIMIT = 64 * 1024 * 1024   # multipart: MAX_UPLOAD (50MB) + headroom
# The two doors that take a whole-ledger archive get a ceiling sized to
# pages.RESTORE_MAX_UPLOAD (500 MB) — ONLY those two. The ceiling is a byte
# counter at the edge, but the server spools a multipart body to disk
# before the handler runs, so a wide ceiling on every upload route would
# let each receipt door spool 500 MB per request.
RESTORE_BODY_LIMIT = 512 * 1024 * 1024
RESTORE_PATHS = frozenset({"/import", "/api/import"})
# A folder analyze is NOT widened: its handler holds every file of the
# batch in memory while staging it, so the upload ceiling is the batch
# limit (bulk_import.MAX_BATCH_BYTES sits just under it).
BULK_ANALYZE_PATH = "/api/import/bulk/analyze"


def _is_upload(content_type: str) -> bool:
    return (content_type or "").lower().startswith("multipart/form-data")


def _body_limit_for(content_type: str, *, upload_route: bool = True) -> int:
    """The ceiling for one request: multipart AT A ROUTE THAT TAKES A FILE
    gets the upload budget; everything else gets a form's worth.

    Content-type alone is wrong in the expensive direction:
    `multipart/form-data` parses at every Form(...) door too, so /login and
    /signup — reachable with no account, no cookie and no Origin header —
    would each carry a 64 MB ceiling for a body whose largest legitimate
    field is a password, and a slowloris could push 64 MB into the parser
    per connection.

    `upload_route` comes from the same derived matcher the ingest cap uses
    (`_accepts_upload`), so the two agree by construction and neither can
    rot into a hand-kept path list (one that misses a route also swallows
    that route's own size message with a generic 413).
    It defaults True, and `_accepts_upload` answers True whenever it cannot
    read the router: an unreadable route table must widen the ceiling to
    the upload budget, never narrow it, or one bad derivation silently
    breaks every upload in the product.
    """
    if not _is_upload(content_type):
        return BODY_LIMIT
    return UPLOAD_BODY_LIMIT if upload_route else BODY_LIMIT


# Which PATHS actually accept a file, derived from the app's own routes.
#
# Content-type alone is not enough to decide that a request is an upload:
# `multipart/form-data` is accepted by the form parser at every Form(...)
# route too, /login included. Charging those to the upload budget below would
# let an anonymous client spend the whole instance's ingest capacity on a door
# that never stores a byte.
#
# The list is DERIVED, never hand-kept — walk the router, ask each endpoint
# whether any parameter is an UploadFile (directly, in a union, or inside a
# list) and compile the matching path templates. A hand-kept list of upload
# paths rots silently; a route added tomorrow is covered here the moment it is
# registered.
_UPLOAD_ROUTES_CACHE = "_oikonome_upload_route_matchers"


def _annotation_takes_upload(ann) -> bool:
    """True when an annotation mentions an UploadFile anywhere — plain,
    `UploadFile | None`, `list[UploadFile]`, or wrapped in Annotated."""
    if isinstance(ann, type) and issubclass(ann, StarletteUploadFile):
        return True
    return any(_annotation_takes_upload(a) for a in typing.get_args(ann))


def _endpoint_takes_upload(endpoint) -> bool:
    try:
        hints = typing.get_type_hints(endpoint)
    except Exception:
        # An unresolvable forward reference must not silently NARROW the
        # gate (that would hand an upload route back to the unmetered path),
        # so fall back to the raw annotations and match on the name.
        hints = dict(getattr(endpoint, "__annotations__", {}) or {})
    for ann in hints.values():
        if isinstance(ann, str):
            if "UploadFile" in ann:
                return True
        elif _annotation_takes_upload(ann):
            return True
    return False


def upload_route_paths(app) -> list[str]:
    """Every registered path template whose handler takes an UploadFile."""
    found: list[str] = []

    def walk(routes, prefix=""):
        for route in routes or ():
            # FastAPI 0.139 no longer copies an included router's routes into
            # the parent; it appends one lazy holder that keeps the original
            # and the prefix it was mounted under. Follow that, or every
            # /api route looks like it does not exist.
            included = getattr(route, "original_router", None)
            if included is not None:
                ctx = getattr(route, "include_context", None)
                walk(getattr(included, "routes", None),
                     prefix + (getattr(ctx, "prefix", "") or ""))
                continue
            sub = getattr(route, "routes", None)
            if sub:                       # a Mount / sub-application
                walk(sub, prefix + (getattr(route, "path", "") or ""))
                continue
            endpoint = getattr(route, "endpoint", None)
            path = getattr(route, "path", None)
            if endpoint is not None and path and _endpoint_takes_upload(
                    endpoint):
                found.append(prefix + path)

    walk(getattr(app, "routes", None))
    return found


def _upload_matchers(app):
    matchers = app.__dict__.get(_UPLOAD_ROUTES_CACHE)
    if matchers is None:
        matchers = [compile_path(p)[0] for p in upload_route_paths(app)]
        try:
            setattr(app, _UPLOAD_ROUTES_CACHE, matchers)
        except Exception:
            pass
    return matchers


def _accepts_upload(scope) -> bool:
    """Does this request's path belong to a route that takes a file?

    When no app is reachable from the scope (raw ASGI with no router), fall
    back to True: the gate is then as wide as the content-type check alone
    rather than silently off.
    """
    app = scope.get("app")
    if app is None:
        return True
    matchers = _upload_matchers(app)
    if not matchers:
        # A router shape we could not read would otherwise switch the whole
        # ingest cap off, silently and instance-wide — the loudest possible
        # failure of this derivation is the quietest possible bug. Fall back
        # to the content-type gate instead. (A test asserts the real app
        # never lands here.) The BODY CEILING reads the same answer, so the
        # fallback widens it to the full upload ceiling rather than
        # capping every real upload at a megabyte: a broken derivation must
        # fail open in both budgets, not half open.
        return True
    path = _route_path(scope)
    return any(rx.match(path) for rx in matchers)


# How many multipart bodies one client may push, and how many the process will
# take in at once.
#
# The upload ROUTES already carry per-route budgets, but a route dependency is
# solved after FastAPI has called `await request.form()` — so every refused
# request has still been received and materialized (Starlette spools parts over
# 1 MB to disk and keeps the rest resident). A budget that only refuses AFTER
# the expensive half is not a budget on the expensive half. These bound the
# ingest itself, before a byte is parsed:
#
#  * the per-IP window is far above any single upload route's own budget, so it
#    can never be the thing that stops a person importing a folder — it exists
#    to stop a loop.
#  * the in-flight cap is what actually bounds RESIDENT memory, which a rate
#    limit cannot: sixty allowed requests arriving together are still sixty
#    bodies in RAM. The slot is held only while the body streams in, not for
#    the parse and the work that follow.
#  * the PER-IP share of that cap is what stops the in-flight cap from being a
#    denial-of-service primitive in its own right. A single global counter is
#    an instance-wide shared resource that any one client can exhaust, and
#    every tenant's uploads are refused while it does.
UPLOAD_INGEST_LIMIT = 60
UPLOAD_INGEST_WINDOW = 60.0
UPLOAD_INGEST_CONCURRENCY = 8    # process-wide ceiling on bodies arriving
UPLOAD_INGEST_PER_IP = 3         # …of which one client may hold this many

# A slot must never be held on the client's schedule. Two clocks, because one
# alone is wrong in a different direction each way:
#
#  * STALL is the load-bearing one — a slot is forfeited when no body bytes
#    arrive for this long. It measures PROGRESS rather than total elapsed
#    time, so a genuine 50 MB import over a slow uplink (minutes, but always
#    moving) is never punished, while a connection that has simply stopped
#    delivering is reclaimed in seconds. A single total deadline sized for
#    that same slow uplink would have to be many minutes long, which is
#    exactly how long an attacker would then get to hold the slot.
#  * DEADLINE is the backstop for the client that keeps the stall timer
#    happy by dribbling one byte at a time. Sized so the smallest honest
#    connection still fits: the 64 MB ceiling in five minutes is a floor of
#    about 1.7 Mbit/s, and a 5 MB receipt has the whole five minutes to
#    itself.
#
# A whole-export restore may be eight times larger, so on RESTORE_PATHS the
# deadline moves with the bytes: past the five minutes a body keeps its slot
# only while each RESTORE_RATE_WINDOW brings its share at RESTORE_MIN_RATE,
# up to RESTORE_INGEST_DEADLINE (the time the step-up credits an upload for).
# Recent bytes and not the average: a fast start followed by a byte now and
# then would otherwise have paid for half an hour. The full 500 MB fits into
# it from about 2.3 Mbit/s.
#
# Both answer 408 and both give the slot back; without them, a handful of
# idle sockets could hold every slot and refuse every upload on the instance.
UPLOAD_STALL_TIMEOUT = 20.0
UPLOAD_INGEST_DEADLINE = 300.0
RESTORE_INGEST_DEADLINE = 1800.0
RESTORE_MIN_RATE = 100_000             # bytes a second…
RESTORE_RATE_WINDOW = 120.0            # …over each stretch this long

UPLOAD_TOO_SLOW = ("upload timed out — the file was still arriving when its "
                   "time ran out. Try again on a faster connection")

_ingest_lock = threading.Lock()
_ingest_inflight = 0
_ingest_by_ip: dict[str, int] = {}


def _take_ingest_slot(ip: str = "") -> bool:
    global _ingest_inflight
    ip = rate_key(ip)
    with _ingest_lock:
        if _ingest_inflight >= UPLOAD_INGEST_CONCURRENCY:
            return False
        if _ingest_by_ip.get(ip, 0) >= UPLOAD_INGEST_PER_IP:
            return False
        _ingest_inflight += 1
        _ingest_by_ip[ip] = _ingest_by_ip.get(ip, 0) + 1
        return True


def _free_ingest_slot(ip: str = "") -> None:
    global _ingest_inflight
    ip = rate_key(ip)
    with _ingest_lock:
        _ingest_inflight = max(0, _ingest_inflight - 1)
        held = _ingest_by_ip.get(ip, 0) - 1
        if held > 0:
            _ingest_by_ip[ip] = held
        else:
            _ingest_by_ip.pop(ip, None)


def _reset_ingest_slots() -> None:
    """Drop every in-flight accounting entry (tests; never on a live path —
    the counters are reconciled by the middleware's own finally block)."""
    global _ingest_inflight
    with _ingest_lock:
        _ingest_inflight = 0
        _ingest_by_ip.clear()


class BodySizeLimitMiddleware:
    """Reject oversized and over-budget request bodies before they are read.

    Raw ASGI (not BaseHTTPMiddleware) on purpose: BaseHTTPMiddleware wraps
    the receive stream in an anyio task that has already begun pulling the
    body, so counting there does not reliably prevent the buffering.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD"):
            return await self.app(scope, receive, send)
        ctype = ""
        declared = None
        for k, v in scope.get("headers") or ():
            if k == b"content-length":
                try:
                    declared = int(v)
                except ValueError:
                    declared = None
            elif k == b"content-type":
                ctype = v.decode("latin-1", "replace")
        # One question answers both budgets: does this path belong to a
        # route that actually takes a file? A multipart POST anywhere else
        # is just a form, so it gets a form's ceiling and spends none of
        # the ingest capacity.
        upload = _is_upload(ctype) and _accepts_upload(scope)
        limit = _body_limit_for(ctype, upload_route=upload)
        restore = upload and _route_path(scope) in RESTORE_PATHS
        if restore:
            limit = RESTORE_BODY_LIMIT
        if declared is not None and declared > limit:
            return await self._too_large(scope, send, limit)

        ip = ""
        if upload:
            ip = client_ip(Request(scope))
            # Like every other 429 (see `limit`), going over the upload
            # budget is not an auto-ban strike: the budget is per address,
            # and a carrier address shared by many phones sending receipt
            # photos would otherwise ban itself. `_refuse` still logs it.
            if not _dual("check", ("upload_ingest", rate_key(ip)),
                         UPLOAD_INGEST_LIMIT, UPLOAD_INGEST_WINDOW):
                return await self._refuse(
                    scope, send, 429,
                    "too many uploads — try again later", ip=ip,
                    event="upload_ingest_ratelimited")
            if not _take_ingest_slot(ip):
                return await self._refuse(
                    scope, send, 503,
                    "too many uploads in flight — try again in a moment",
                    ip=ip, event="upload_ingest_busy")

        # A chunked body has no content-length, so also count as it streams:
        # trusting the header alone would leave the actual hole open.
        seen = 0
        over = False
        held = upload
        began = time.monotonic()
        paid_at, paid_seen = None, 0     # a restore's last full share
        answered = False      # we answered ourselves; drop the app's late reply
        started = False       # …unless the app got a response out first

        def _time_left() -> float:
            allowed = UPLOAD_INGEST_DEADLINE
            if restore and paid_at is not None:
                allowed = max(allowed, min(
                    RESTORE_INGEST_DEADLINE,
                    paid_at - began + RESTORE_RATE_WINDOW))
            return max(0.0, began + allowed - time.monotonic())

        def _release():
            nonlocal held
            if held:
                held = False
                _free_ingest_slot(ip)

        async def guarded_send(msg):
            nonlocal started
            if answered:
                return
            if msg["type"] == "http.response.start":
                started = True
            await send(msg)

        async def counting_receive():
            nonlocal seen, over, answered, paid_at, paid_seen
            if held:
                # Only a HELD slot runs a clock. Once the body is in, the
                # slot is already back and the app may wait on receive() for
                # as long as its own work takes.
                left = _time_left()
                budget = min(UPLOAD_STALL_TIMEOUT, left)
                try:
                    with anyio.fail_after(budget):
                        msg = await receive()
                except TimeoutError:
                    _release()
                    if not started:
                        answered = True
                        await self._refuse(
                            scope, send, 408,
                            UPLOAD_TOO_SLOW if left < UPLOAD_STALL_TIMEOUT
                            else "upload timed out — the body stopped "
                                 "arriving",
                            ip=ip, event="upload_ingest_timeout")
                    # starve the app so it unwinds rather than waiting on a
                    # client we have already answered
                    return {"type": "http.disconnect"}
            else:
                msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body") or b"")
                if seen - paid_seen >= RESTORE_MIN_RATE * RESTORE_RATE_WINDOW:
                    paid_at, paid_seen = time.monotonic(), seen
                if seen > limit:
                    over = True
                    # starve the app rather than hand it more bytes
                    _release()
                    return {"type": "http.disconnect"}
                # the body is in — the slot bounds bytes ARRIVING, not the
                # parse and the work that follow, so hand it back here rather
                # than letting one slow analyze hold a door shut
                if not msg.get("more_body"):
                    _release()
            elif msg["type"] == "http.disconnect":
                _release()
            return msg

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            # We cut the body off after answering, so the form parser's
            # ClientDisconnect (FastAPI turns it into a 400) is our own doing,
            # not a fault to report. Anything else still propagates.
            if not answered:
                raise
        finally:
            _release()
        if over:
            _sec_event("body_too_large", "-", path=scope.get("path"),
                       limit=limit)

    async def _refuse(self, scope, send, status, detail, *, ip="-", event=""):
        """Turn a request away at the ASGI edge — before Starlette reads,
        spools or parses a single byte of its body."""
        if event:
            _sec_event(event, ip, path=scope.get("path"))
        body = json.dumps({"detail": detail}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length",
                                 str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def _too_large(self, scope, send, limit):
        _sec_event("body_too_large", "-", path=scope.get("path"), limit=limit)
        body = b'{"detail":"request body too large"}'
        if _route_path(scope) == BULK_ANALYZE_PATH:
            # A folder is one body, so its size is the batch's: say what to
            # do about it rather than the generic refusal.
            # The edge cannot see the file names, so it names the restore
            # door too: a single export ZIP this large belongs there.
            from .bulk_import import BATCH_TOO_LARGE, RESTORE_DOOR
            body = json.dumps({"detail": BATCH_TOO_LARGE,
                               "restore_door": RESTORE_DOOR}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length",
                                 str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def _upload_refused(request, signed_in, cookie: str) -> str | None:
    """Why an upload's caller is nobody the server knows, or None.

    The credential is picked as the sign-in check picks it: a bearer value
    of a kind this instance issues is judged alone, never by the cookie
    beside it, and any other Authorization value is no credential, so the
    cookie decides. What a known caller may do stays the route's to say."""
    from ..auth import api_tokens, device_tokens
    auth = request.headers.get("authorization", "")
    for scheme, lookup, said in (
            ("Bearer " + api_tokens.PREFIX, api_tokens.lookup,
             "invalid or revoked token"),
            ("Bearer " + device_tokens.PREFIX, device_tokens.lookup,
             "invalid or revoked device token")):
        if auth.startswith(scheme):
            from ..db import tenancy
            with tenancy.control_connect() as conn:
                known = lookup(conn, auth[len("Bearer "):]) is not None
            return None if known else said
    if request.cookies.get(cookie) and signed_in(request):
        return None
    return "not signed in"


class SignedOutUploadMiddleware:
    """Turn a signed-out upload away before its body is read.

    The framework parses a multipart body before any dependency runs, so the
    route's own sign-in check comes after the whole file has arrived, and
    until then a stranger holds an upload slot and disk for it. Every upload
    route needs a signed-in caller; `signed_in(request)` answers for a
    request's session cookie, and a token is looked up here. A header that
    merely claims one is worth nothing until it is."""

    def __init__(self, app, signed_in, cookie: str):
        self.app, self.signed_in, self.cookie = app, signed_in, cookie

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http" and scope["method"] not in ("GET", "HEAD")
                and scope.get("app") is not None):
            request = Request(scope)
            if (_is_upload(request.headers.get("content-type", ""))
                    and _accepts_upload(scope)):
                refused = None
                try:
                    refused = await run_in_threadpool(
                        _upload_refused, request, self.signed_in, self.cookie)
                except Exception:              # noqa: BLE001
                    # the database could not be asked: the route's own check
                    # answers, as it does for every other request
                    logging.getLogger("oikonome.security").warning(
                        "upload: caller not checked at the edge")
                if refused:
                    return await JSONResponse(
                        {"detail": refused}, 401)(scope, receive, send)
        return await self.app(scope, receive, send)


def claim_netloc(claim: str) -> str | None:
    """The host[:port] an Origin or Referer value names, or None when it
    does not parse. urlsplit raises on a malformed bracketed host
    ('http://[x'), and that value comes from any client: unguarded, it
    turns a same-origin check into a 500. Callers treat None as a claim
    that is not this host."""
    try:
        return urlsplit(claim).netloc
    except ValueError:
        return None


# The one write door that runs the Origin check itself (web/mcp.py): it
# must answer 404 for every request while it is switched off, and its
# refusal must be a JSON-RPC error, so the middleware leaves it to the
# route, which applies `cross_origin_write` first thing once switched on.
ORIGIN_CHECKED_IN_ROUTE = frozenset({"/api/integrations/mcp"})


def _route_path_from_scope(scope) -> str:
    """The path the router matches: the request path with the root_path the
    app is mounted under taken off, the router's own rule spelled out. Used
    when the framework's helper is not there. Anything it cannot read
    comes back as a path no exemption names, so the Origin check applies."""
    path = scope.get("path")
    root = scope.get("root_path") or ""
    if not isinstance(path, str) or not isinstance(root, str):
        return ""
    if not root or not path.startswith(root):
        return path
    if path == root:
        return ""
    # a prefix only at a segment boundary: /moneyx is not under /money
    return path[len(root):] if path[len(root)] == "/" else path


try:
    # the router's own reduction, a private name a framework upgrade may
    # drop; without it the copy above answers the same, and a missing
    # helper must not keep the server from starting
    from starlette._utils import get_route_path as _route_path
except ImportError:
    _route_path = _route_path_from_scope


def cross_origin_write(request) -> bool:
    """A write whose Origin (or Referer) claims another host."""
    if request.method not in _WRITE:
        return False
    origin = request.headers.get("origin") or ""
    referer = request.headers.get("referer") or ""
    claim = origin or referer
    if not claim:
        return False
    # A present-but-opaque Origin (the literal "null" a browser sends for
    # sandboxed iframes / data: / file: / some cross-origin redirects) has
    # no netloc, and an attacker-controlled opaque context must not be
    # able to POST. A claim that IS present but doesn't parse to THIS host
    # is cross-origin, full stop; only a genuinely absent claim (non-browser
    # client) stays allowed. One that does not parse at all (None) is not
    # this host either.
    return claim_netloc(claim) != request.headers.get("host", "")


def route_path(request) -> str:
    """The path the router matches for this request: any root_path the app
    is mounted under taken off exactly as the router takes it off. The one
    reading of the path for the Origin check's exemptions and for the
    script-token door check, so behind a prefix the two can never name
    different routes."""
    return _route_path(request.scope)


# The one door a browser extension may push to (the store-orders import). Its
# request carries the extension's own Origin, which is never this host.
# specs/store-orders-by-order.md, "The Origin rule".
SCRIPT_TOKEN_ORIGIN_EXEMPT = ("POST", "/api/import/amazon")


def script_token_push_from_anywhere(request) -> bool:
    """A push to the store-orders door that claims a script token.

    The Origin check protects the session cookie, which a browser attaches
    by itself to a foreign page's request. A bearer token is never attached
    by the browser, and a request that claims one is judged by the token
    alone: a bad one is refused, never read as the cookie beside it. So
    there is nothing here for the Origin check to protect, and the token
    check that follows decides everything else (validity, scope, the rate
    limit). No CORS header is sent, so a web page's own preflight for this
    request still fails; only an extension granted the host can send it."""
    from ..auth import api_tokens
    return ((request.method, route_path(request)) == SCRIPT_TOKEN_ORIGIN_EXEMPT
            and api_tokens.carries_script_token(
                request.headers.get("authorization", "")))


class OriginCheckMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # the path the router matches, with any root_path the app is
        # mounted under taken off exactly as the router takes it off, so
        # the exemption names the same route behind a prefix as without one
        if (route_path(request) not in ORIGIN_CHECKED_IN_ROUTE
                and cross_origin_write(request)
                and not script_token_push_from_anywhere(request)):
            from starlette.responses import JSONResponse
            return JSONResponse({"detail": "cross-origin write blocked"},
                                status_code=403)
        return await call_next(request)


# The in-process window store is keyed on (route, CLIENT IP) — a shape an
# untrusted client picks — so without eviction one entry per scanner IP
# would accumulate for the life of the process, in a process that also holds
# the SPA and the feedback ring buffer. A key costs roughly a kilobyte (a
# deque preallocates its first block), so an open /login taking internet
# background noise would cost tens of megabytes that never come back. Same
# class as an unbounded body: a shared resource whose size an anonymous
# client decides.
#
# Eviction is EXACT rather than heuristic. Each window remembers the moment
# it is provably empty (its last hit plus that window), so dropping it past
# that moment loses nothing — a read at that point would have trimmed the
# deque to zero anyway. The pass is amortised over the only thing that grows
# the table, a NEW key, and its period scales with the table, so it costs
# O(1) per request. No timer: a background thread in a library module is a
# lifecycle nobody remembers to shut down, and it would run on idle
# instances that have nothing to sweep.
_SWEEP_MIN_NEW_KEYS = 256    # never walk the table more often than this
_MAX_KEYS = 20_000           # backstop: ~20 MB of buckets, not a budget

# Bucket namespaces (key[0]) that are a security CONTROL rather than a
# courtesy limit: forgetting one is the attacker's objective, not a fairness
# cost he pays. Tripping a route limiter costs a bot a minute; erasing any of
# these hands it the thing the limiter existed to deny. So they are the LAST
# windows a full table gives up — see _sweep: they run the shortest windows
# in the table, so a purely expiry-ordered shed would take them first.
#
# Everything else in `_hits` is a per-route or per-token courtesy budget
# (`(route, ip)` from `limit()`, "script-token", "upload_ingest",
# "sms-acct"); losing one of those early re-opens at most an hourly quota.
_PROTECTED_NS = frozenset({
    "login-fail",   # per-account second-factor lockout: dropping it lifts
                    # the 15-attempt cap that stops a distributed TOTP brute
    "stepup-fail",  # per-session step-up lockout: the same cap for the
                    # codes a signed-in session offers at posture doors
    "lock-level",   # second-factor lock trip history: dropping it makes
                    # every trip a first one, so the lock never escalates
    "lock-day",     # second-factor misses over a day: dropping it hands a
                    # paced guesser its daily budget back
    "strike",       # the auto-ban's evidence — clear it and no repeat
                    # offender ever reaches the ban threshold
    "banhist",      # ban-escalation history: without it every offence is a
                    # first offence and the ban never grows past 15 minutes
    "risk-ip",      # human-check risk signal. Clearing any of the three
    "risk-acct",    # buys an attacker un-challenged sign-in attempts, which
    "risk-site",    # is exactly what the site-wide bucket exists to stop.
    "otp-verify",   # per-account budget on one-time codes (SMS verify):
                    # evicting it would hand back the guesses it spent
})


# A key is sized by the code, never by the client. Every per-account
# bucket keys on `account_key_part` — a fixed-size digest of the normalized
# address, never the address — because a sign-in door is anonymous and the
# email it was sent can be as long as the request body: stored as-is, each
# junk address would be a megabyte-sized key that the eviction protects
# (the risk and lockout namespaces above), and `_MAX_KEYS` would bound a
# count of keys that each cost whatever the client chose. Redis also holds
# key names in the clear, and an address is personal. `_small_key` is the
# backstop inside both stores: a part longer than `_KEY_PART_MAX` is
# replaced by its digest, so a future door that builds a key from client
# text cannot bring the class back. Short parts pass through untouched, so
# route/IP buckets keep their names.
_KEY_PART_MAX = 128


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def account_key_part(email: str) -> str:
    """The limiter-key form of an email: the same person (any case, any
    surrounding space) is always the same bucket, and the key is 32 hex
    characters whatever was typed."""
    return _digest((email or "").strip().lower())


def _small_key(key: tuple) -> tuple:
    if all(not isinstance(p, str) or len(p) <= _KEY_PART_MAX for p in key):
        return key
    return tuple("#" + _digest(p) if isinstance(p, str)
                 and len(p) > _KEY_PART_MAX else p for p in key)


class _Window(deque):
    """A sliding window that knows when it can no longer hold anything."""
    __slots__ = ("dead_at",)


class RateLimiter:
    def __init__(self):
        self._hits: dict[tuple, _Window] = {}
        self._blocks: dict[tuple, float] = {}   # key -> monotonic expiry
        self._lock = threading.Lock()
        self._new_keys = 0      # since the last sweep

    # ---- eviction (callers hold self._lock) --------------------------
    def _bucket(self, key: tuple, window_s: float, now: float) -> _Window:
        """The window for `key`, created if absent, kept alive for another
        `window_s` because the caller is about to write into it."""
        q = self._hits.get(key)
        if q is None:
            self._new_keys += 1
            self._sweep(now)
            q = self._hits[key] = _Window()
            q.dead_at = now + window_s
        else:
            # `max` because a key reached with a longer window must not be
            # forgotten on the shorter one's schedule. In practice a key
            # namespace carries one window, but the failure mode of getting
            # that wrong is a silently forgotten lockout, so don't rely on it
            q.dead_at = max(q.dead_at, now + window_s)
        return q

    def _sweep(self, now: float) -> None:
        """Drop every window that is provably empty; called only when a new
        key is about to be added, since that is the only growth."""
        if (self._new_keys < max(_SWEEP_MIN_NEW_KEYS, len(self._hits) // 4)
                and len(self._hits) < _MAX_KEYS):
            return
        self._new_keys = 0
        self._hits = {k: q for k, q in self._hits.items()
                      if q and q.dead_at > now}
        # expired hard-blocks are the same leak in miniature: `blocked()`
        # only pops one when someone asks about it, and a banned scanner
        # that never comes back is never asked about
        self._blocks = {k: exp for k, exp in self._blocks.items() if exp > now}
        if len(self._hits) < _MAX_KEYS:
            return
        # Every surviving key is live and the table is at its ceiling. What
        # gives way here is a security decision, not a memory one. Refusing
        # the new key's request would be a free denial of service — spray
        # fresh keys until the table is full and every other client's login
        # is refused — which is precisely what the limiter exists to
        # prevent. So the limiter FORGETS instead, and the direction of the
        # damage is a window that resets early rather than a door that
        # closes for everyone.
        #
        # WHAT it forgets is chosen by namespace first and by expiry only
        # within a namespace class. Ordering on `dead_at` alone reads like
        # "soonest to expire, so least missed", but `dead_at` is
        # now + window_s, so that order is really just WINDOW LENGTH — and
        # the security buckets have the SHORTEST windows in the table (a
        # 15-minute account lockout, a 10-minute strike count) while the
        # courtesy per-route limiters mostly run an hour. Ranked purely on
        # expiry, the lockout would go FIRST and /forgot's hourly counter
        # would outlive it: an attacker spraying long-window routes from a
        # few hundred addresses could reset a victim's second-factor
        # lockout to zero at will and brute-force past the 15-attempt cap.
        # Soonest natural expiry is not the same question as least
        # important, so the protected class is named rather than inferred.
        #
        # The exemption is "last", not "never". A ceiling that a protected
        # namespace can pin open is just the memory exhaustion moved to a
        # namespace an attacker can also fill — one strike bucket per source
        # IP — so once nothing routine is left, security buckets give way
        # too, still nearest-death first. Clearing the whole table instead
        # would turn the ceiling into the reset button for the limiter it
        # protects.
        by_death = sorted(self._hits, key=lambda k: self._hits[k].dead_at)
        quota = len(self._hits) - (_MAX_KEYS * 9 // 10)
        doomed = [k for k in by_death if k[0] not in _PROTECTED_NS][:quota]
        if len(doomed) < quota:
            doomed += [k for k in by_death
                       if k[0] in _PROTECTED_NS][:quota - len(doomed)]
        for k in doomed:
            del self._hits[k]

    def check(self, key: tuple, limit: int, window_s: float) -> bool:
        """True if the request is allowed; False when over the limit."""
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            q = self._bucket(key, window_s, now)
            while q and q[0] < now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True

    # account-lockout primitives (count/add/clear a bucket without the
    # check()-couples-count-and-add behavior) — see account_locked below
    def count(self, key: tuple, window_s: float) -> int:
        """Read-only, and it stays that way: an unknown key is not created
        (a count must never be able to grow the table) and one that has
        drained is dropped rather than left behind as a permanent entry."""
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                return 0
            while q and q[0] < now - window_s:
                q.popleft()
            if not q:
                del self._hits[key]
                return 0
            return len(q)

    def add(self, key: tuple, window_s: float) -> bool:
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            self._bucket(key, window_s, now).append(now)
        return True

    def clear(self, key: tuple) -> None:
        key = _small_key(key)
        with self._lock:
            self._hits.pop(key, None)

    def reserve(self, key: tuple, limit: int, window_s: float):
        """`check` that hands back the entry it added (a token for
        `release`), or False when over the limit."""
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            q = self._bucket(key, window_s, now)
            while q and q[0] < now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return now

    def release(self, key: tuple, token) -> None:
        """Take back one entry `reserve` added."""
        key = _small_key(key)
        with self._lock:
            q = self._hits.get(key)
            if q is None:
                return
            try:
                q.remove(token)
            except ValueError:
                pass

    # temporary hard-block primitives (auto-ban) — a marker with its own TTL,
    # independent of the sliding-window buckets above.
    def block(self, key: tuple, ttl_s: float) -> None:
        key = _small_key(key)
        with self._lock:
            self._blocks[key] = time.monotonic() + ttl_s

    def block_if_absent(self, key: tuple, ttl_s: float) -> bool:
        """Set the block only when none is active; True means THIS caller
        made the unblocked→blocked transition. The check and the set share
        one lock hold, so concurrent callers agree on exactly one winner —
        which is what lets ban escalation count offenses instead of
        requests."""
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            exp = self._blocks.get(key)
            if exp is not None and exp > now:
                return False
            self._blocks[key] = now + ttl_s
            return True

    def blocked(self, key: tuple) -> float | None:
        """Seconds remaining on an active block, else None."""
        key = _small_key(key)
        now = time.monotonic()
        with self._lock:
            exp = self._blocks.get(key)
            if exp is None:
                return None
            if exp <= now:
                self._blocks.pop(key, None)
                return None
            return exp - now

    def unblock(self, key: tuple) -> None:
        key = _small_key(key)
        with self._lock:
            self._blocks.pop(key, None)


_limiter = RateLimiter()


def _trusted_proxies() -> list:
    """Parsed OIKONOME_TRUSTED_PROXIES (re-read each call: cheap, and
    tests toggle it). Bad entries are ignored rather than fatal."""
    nets = []
    for part in os.environ.get("OIKONOME_TRUSTED_PROXIES", "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            pass
    return nets


def _is_trusted(ip: str, nets: list) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in nets)


# A published port bound to loopback (OIKONOME_BIND_ADDRESS=127.0.0.1) can
# only be reached by processes on the host — in practice the host's reverse
# proxy. Rootless Podman's port forwarder (pasta / rootlessport) then hands
# every such connection to the app with the CONTAINER'S OWN address as the
# peer, never the proxy's, so listing the proxy in OIKONOME_TRUSTED_PROXIES
# can never match. In that one layout the peer is trustworthy by
# construction: an own-address peer on a loopback-only port is either the
# forwarder carrying a host-local connection or a process inside this
# container. So the forwarded headers are believed from exactly those
# addresses — this container's own, and loopback — and only while the bind
# is loopback. A private range is never trusted wholesale: on an
# every-interface bind the same forwarder carries LAN clients too, and
# trusting their headers would let any of them pick their own address.
_own_addrs: frozenset | None = None
_own_addrs_lock = threading.Lock()


def _bind_is_loopback() -> bool:
    bind = (os.environ.get("OIKONOME_BIND_ADDRESS") or "").strip().strip("[]")
    if bind.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(bind).is_loopback
    except ValueError:
        return False


def _own_addresses() -> frozenset:
    """This container's own addresses plus loopback, enumerated once (the
    first time a loopback bind asks) and logged, so the operator can see
    what is trusted and why."""
    global _own_addrs
    if _own_addrs is not None:
        return _own_addrs
    with _own_addrs_lock:
        if _own_addrs is not None:
            return _own_addrs
        import socket
        found = {"127.0.0.1", "::1"}
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None):
                found.add(info[4][0].split("%", 1)[0])
        except OSError:
            pass
        _own_addrs = frozenset(found)
        _seclog.warning(
            "oikonome-security event=forwarder_trusted addrs=%s — "
            "OIKONOME_BIND_ADDRESS is loopback, so only host-local processes "
            "reach the app port; X-Forwarded-For / -Proto / -Host are "
            "believed from these addresses (the port forwarder presents "
            "host connections as this container's own address)",
            _sec_field(",".join(sorted(_own_addrs))))
        return _own_addrs


def _is_own_forwarder(request: Request, peer: str) -> bool:
    """True when the loopback bind makes this peer the host's forwarder:
    the peer is one of this container's own addresses (enumerated, or the
    local end of this very socket) and the port is published on loopback
    only."""
    if not _bind_is_loopback():
        return False
    try:
        peer = str(ipaddress.ip_address(peer))
    except ValueError:
        return False
    scope = getattr(request, "scope", None) or {}
    server = scope.get("server") or (None, None)
    return peer in _own_addresses() or (bool(server[0]) and peer == server[0])


def _peer_is_proxy(request: Request, nets: list) -> bool:
    """The one gate every forwarded header passes: the socket peer is a
    listed trusted proxy, or the loopback-bound forwarder above."""
    peer = request.client.host if request.client else "?"
    return (bool(nets) and _is_trusted(peer, nets)) \
        or _is_own_forwarder(request, peer)


def _forwarded(request: Request, name: str) -> list[str]:
    """The entries of a forwarding header, left to right, over EVERY line
    of that name. A proxy that adds its own line after the client's, rather
    than extending it, leaves two; `headers.get` answers only the first,
    which is the one the client wrote."""
    return ",".join(request.headers.getlist(name)).split(",")


def client_ip(request: Request) -> str:
    """The real client address. Socket peer unless that peer is a trusted
    proxy (a listed one, or the forwarder of a loopback-only port) — then
    the rightmost UNTRUSTED X-Forwarded-For hop (rightmost, because the
    client controls the left of the chain: a forged header arrives as
    `attacker-choice, real-client` after the proxy appends)."""
    peer = request.client.host if request.client else "?"
    nets = _trusted_proxies()
    if not _peer_is_proxy(request, nets):
        return peer
    hops = [h.strip() for h in _forwarded(request, "x-forwarded-for")
            if h.strip()]
    for hop in reversed(hops):
        if not _is_trusted(hop, nets):
            return hop
    return peer


def rate_key(ip: str) -> str:
    """The source a per-address budget is charged to.

    Every per-IP limit, auto-ban strike and human-check risk mark keys on
    this, never on the raw address. IPv6 is folded to its /64: that is the
    smallest block a provider hands one customer (a VPS, a home line, one
    phone on a carrier), and a host that owns a /64 can answer from any of
    its 2^64 addresses — keyed per address, it would spend one failure per
    address and never meet a cap, a ban or a challenge. IPv4 stays as it
    is, and an IPv4-mapped IPv6 spelling (::ffff:203.0.113.9) is folded to
    the plain v4 address first so the two spellings share one budget.
    Anything that does not parse (the test client, "-") is returned as is.
    """
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return ip
    if addr.version == 6:
        mapped = addr.ipv4_mapped
        if mapped is not None:
            return str(mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def request_scheme(request: Request) -> str:
    """Effective scheme for security-sensitive decisions (HSTS header,
    Secure cookie flag). X-Forwarded-Proto is only believed when the socket
    peer is a trusted proxy — the exact gate client_ip applies to
    X-Forwarded-For. Taken blind, any cleartext client could claim
    https and (a) pin an http-only LAN install under a year of HSTS or
    (b) earn a Secure cookie its own http connection then drops. Direct
    connections use the scheme the socket actually spoke."""
    if _peer_is_proxy(request, _trusted_proxies()):
        # standard proxies OVERWRITE this header (single value). If one
        # appended instead, the RIGHTMOST entry is the nearest trusted
        # hop's word — the left of a chain is client-forgeable, same
        # reasoning as client_ip's rightmost-untrusted walk
        fwd = _forwarded(request, "x-forwarded-proto")[-1].strip().lower()
        if fwd:
            return fwd
    return request.url.scheme


def forwarded_host(request: Request) -> str:
    """Effective host for building origins (WebAuthn rp_id/origin). Same
    trust gate as request_scheme: X-Forwarded-Host only counts when the
    socket peer is a trusted proxy, and only its RIGHTMOST entry (an
    appending proxy leaves client forgeries on the left). Everyone else
    gets the plain Host header — a direct client can rename itself but
    can't bind credentials to someone else's origin any more than it
    could by editing Host."""
    if _peer_is_proxy(request, _trusted_proxies()):
        fwd = _forwarded(request, "x-forwarded-host")[-1].strip()
        if fwd:
            return fwd
    return request.headers.get("host") or request.url.netloc


# Trim the window, count it, and record the hit only if there is room — as
# ONE server-side step. Split across two round trips (a read pipeline, then a
# write pipeline) every worker in a burst reads the same pre-write count,
# every one of them decides it is under the limit, and every one of them is
# admitted: the ceiling becomes "however many requests fit in the gap". That
# is the whole defense on /api/login/passkey and, through _account_limit, on
# the SMS caps that stop platform-billed toll fraud. Same reasoning as
# block_if_absent's SET NX — one operation, so the fleet agrees.
_WINDOW_SCRIPT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then
  return 0
end
redis.call('ZADD', KEYS[1], ARGV[3], ARGV[5])
redis.call('EXPIRE', KEYS[1], ARGV[4])
return 1
"""


class RedisRateLimiter:
    """Same sliding window over a Redis sorted set, shared across
    workers. check() returns None when Redis is unreachable so the
    caller can fall back — a Redis blip must degrade, not lock out."""

    def __init__(self, url: str):
        import redis
        self._r = redis.Redis.from_url(url, socket_timeout=1,
                                       socket_connect_timeout=1)

    def check(self, key: tuple, limit: int, window_s: float) -> bool | None:
        import redis
        now = time.time()
        try:
            return bool(self._r.eval(
                _WINDOW_SCRIPT, 1, self._k(key), now - window_s, limit, now,
                int(window_s) + 1,
                f"{now:.6f}:{os.urandom(4).hex()}"))
        except redis.RedisError:
            return None

    def _k(self, key: tuple) -> str:
        return "oikonome:rl:" + ":".join(str(p) for p in _small_key(key))

    def count(self, key: tuple, window_s: float) -> int | None:
        import redis
        now = time.time()
        try:
            pipe = self._r.pipeline()
            pipe.zremrangebyscore(self._k(key), 0, now - window_s)
            pipe.zcard(self._k(key))
            return pipe.execute()[1]
        except redis.RedisError:
            return None

    def add(self, key: tuple, window_s: float) -> bool | None:
        import redis
        now = time.time()
        try:
            pipe = self._r.pipeline()
            pipe.zadd(self._k(key), {f"{now:.6f}:{os.urandom(4).hex()}": now})
            pipe.expire(self._k(key), int(window_s) + 1)
            pipe.execute()
            return True
        except redis.RedisError:
            return None

    def clear(self, key: tuple) -> bool | None:
        import redis
        try:
            self._r.delete(self._k(key))
            return True
        except redis.RedisError:
            return None

    def reserve(self, key: tuple, limit: int, window_s: float):
        """`check` that hands back the member it added (a token for
        `release`), False when over the limit, None when unreachable."""
        import redis
        now = time.time()
        member = f"{now:.6f}:{os.urandom(4).hex()}"
        try:
            ok = self._r.eval(_WINDOW_SCRIPT, 1, self._k(key),
                              now - window_s, limit, now,
                              int(window_s) + 1, member)
        except redis.RedisError:
            return None
        return member if ok else False

    def release(self, key: tuple, token) -> None:
        import redis
        try:
            self._r.zrem(self._k(key), token)
        except redis.RedisError:
            pass

    # hard-block marker with a native key TTL (own namespace so it can't
    # collide with the sliding-window sorted sets).
    def _bk(self, key: tuple) -> str:
        return "oikonome:ban:" + ":".join(str(p) for p in _small_key(key))

    def block(self, key: tuple, ttl_s: float) -> bool | None:
        import redis
        try:
            self._r.set(self._bk(key), "1", ex=int(ttl_s) + 1)
            return True
        except redis.RedisError:
            return None

    def block_if_absent(self, key: tuple, ttl_s: float) -> bool | None:
        """SET NX: True when THIS caller made the unblocked→blocked
        transition, False when a block was already live, None on a Redis
        error (so _dual can fall back). Atomic in Redis, so every worker in
        the fleet agrees on one winner."""
        import redis
        try:
            return bool(self._r.set(self._bk(key), "1",
                                    ex=int(ttl_s) + 1, nx=True))
        except redis.RedisError:
            return None

    def blocked(self, key: tuple) -> float | None:
        """Seconds remaining on an active block, else None. Returns None on
        Redis error too — a store blip must never manufacture a block."""
        import redis
        try:
            ttl = self._r.ttl(self._bk(key))
            return float(ttl) if ttl and ttl > 0 else None
        except redis.RedisError:
            return None

    def unblock(self, key: tuple) -> bool | None:
        import redis
        try:
            self._r.delete(self._bk(key))
            return True
        except redis.RedisError:
            return None


_redis_limiter: RedisRateLimiter | None | bool = None   # None = not tried


def _shared_store() -> RedisRateLimiter | None:
    global _redis_limiter
    if _redis_limiter is None:
        from ..envurls import redis_url
        url = redis_url("")
        _redis_limiter = RedisRateLimiter(url) if url else False
    return _redis_limiter or None


def _dual(op: str, *a, **kw):
    """Run a store op on the Redis-shared limiter, falling back to the
    in-process one when Redis is absent OR answers None (down/errored).

    Without it, every call site would hand-roll this try-then-fall-back,
    each a little differently — `if store else None` here, `if store is None or
    store.add(...) is None` there. The failure mode of getting one wrong is
    silent and inverted: the operation quietly no-ops when Redis blips,
    which means a rate limit or a ban stops applying at exactly the moment
    the box is under the load that made Redis blip.

    Reads (`check`, `count`, `blocked`) and writes (`add`) all share this
    shape. `clear`/`unblock` deliberately do NOT — those must reach BOTH
    stores, not fall back to one (see _dual_clear).
    """
    store = _shared_store()
    if store is not None:
        r = getattr(store, op)(*a, **kw)
        if r is not None:
            return r
    return getattr(_limiter, op)(*a, **kw)


def _dual_clear(op: str, *a, **kw) -> None:
    """Clear/unblock in BOTH stores. Not a fallback: a key left behind in
    the in-process store would keep a lifted ban or a cleared failure count
    alive on that one worker."""
    store = _shared_store()
    if store is not None:
        getattr(store, op)(*a, **kw)
    getattr(_limiter, op)(*a, **kw)


def _account_limit(key: tuple, limit_n: int, window_s: float) -> bool:
    """Sliding-window check on an arbitrary key (e.g. an account id or a
    hashed destination), source-IP-independent — for throttles that IP
    rotation must not defeat (SMS toll-fraud guard). Redis-shared when
    available, in-process otherwise. Returns True when allowed."""
    return _dual("check", key, limit_n, window_s)


def wait_phrase(window_s: float) -> str:
    """How long a refused caller should wait, in words, for a sliding window
    of this size — "a few minutes" is only true of a short one."""
    if window_s <= 600:
        return "try again in a few minutes"
    if window_s <= 3600:
        return "try again within the hour"
    return "try again later today"


def account_limit_or_429(key: tuple, limit_n: int, window_s: float,
                         what: str = "too many requests") -> None:
    """`_account_limit` as a refusal: a 429 that says the real wait."""
    if not _account_limit(key, limit_n, window_s):
        _sec_event("ratelimited", current_ip() or "-", route=str(key[0]))
        raise HTTPException(429, f"{what} — {wait_phrase(window_s)}")


def limit(route: str, limit_n: int, window_s: float):
    """FastAPI dependency: per-client-IP sliding-window rate limit."""
    def dep(request: Request):
        ip = client_ip(request)
        key = (route, rate_key(ip))
        if not _dual("check", key, limit_n, window_s):
            # A 429 here is NOT an auto-ban strike. The limit already refuses
            # the excess, cheaply, and a per-IP bucket is shared by everyone
            # behind one address: a carrier's CGNAT puts a crowd of phones on
            # one public IP, so a burst of honest signups trips the limit;
            # counting those 429s as strikes would ban the whole carrier
            # address. Strikes come from evidence of abuse — failed
            # sign-ins and the like — never from being one of many. The event
            # is still logged so a hammering source stays visible.
            _sec_event("ratelimited", ip, route=route)
            raise HTTPException(
                429, f"too many requests — {wait_phrase(window_s)}")
    return dep


# ---- auto-ban: repeat offenders get a short, self-expiring hard block -------
# A client IP that keeps failing auth (or otherwise records strikes) is
# almost always a bot or scanner. A rate-limit 429 is not a strike — see
# `limit`. Once it piles up strikes we reject it FAST at the
# middleware, before any route or DB work — that sheds load on a small box and
# is the topology-independent complement to a Cloudflare edge rule: the ban
# keys on the app's RESOLVED client IP, so it works behind Cloudflare and for
# self-hosters with no edge at all. Deliberately conservative — only repeated
# abuse trips it, the ban is short and escalates only for persistent offenders,
# and it only ever targets GLOBAL (public) source IPs, so loopback, LAN, and
# the test client are never banned.
_STRIKE_WINDOW = 600          # count strikes over 10 minutes
_STRIKE_MAX = 20              # strikes in that window → a ban
_BAN_BASE = 900              # first ban: 15 minutes
_BAN_MAX = 86400             # escalation cap: 24 hours
_BAN_HISTORY_WINDOW = 86400   # remember prior bans for 24h (escalation)


def autoban_enabled() -> bool:
    """On by default: unset, or forwarded empty by compose, stays on. Any
    value actually written is read like every other on/off knob — only
    1/true/yes/on keep it on — because the documented rule is that
    anything else is off. Reading "not one of the off spellings" instead
    meant an operator who wrote `disabled` or `none` to stop banning their
    own proxy got the bans anyway."""
    raw = (os.environ.get("OIKONOME_AUTOBAN") or "").strip()
    from .. import envnum
    return envnum.env_flag("OIKONOME_AUTOBAN") if raw else True


def _bannable(ip: str) -> bool:
    """Only public IPs are eligible — never loopback/LAN/link-local, and never
    an unparseable host like the test client's 'testclient' or a bare '?'.
    Takes either a raw address or a `rate_key` (an IPv6 /64)."""
    try:
        addr = ipaddress.ip_network(ip, strict=False).network_address
    except ValueError:
        return False
    # a proxy/socket path can hand us the IPv4-mapped IPv6 spelling of a
    # public v4 client (::ffff:203.0.113.9); judge the embedded v4 form or
    # a repeat offender in that spelling is never classified bannable
    mapped = getattr(addr, "ipv4_mapped", None)
    return (mapped or addr).is_global


def blocked_seconds(ip: str) -> float | None:
    """Remaining auto-ban time for this resolved client IP, else None."""
    ip = rate_key(ip)
    if not _bannable(ip):
        return None
    return _dual("blocked", ("ip", ip))


def record_strike(ip: str, route: str | None = None,
                   event: str = "strike") -> None:
    """Add one strike for this IP; ban it once strikes cross the threshold.
    Safe to call on any suspicious event. `event` labels the log line —
    "auth_fail" (a bad login), etc. Strikes and the ban land on the
    address's `rate_key`, so an IPv6 host is judged as its whole /64."""
    if not autoban_enabled():
        return
    _sec_event(event, ip, route=route)
    ip = rate_key(ip)
    if not _bannable(ip):
        return
    skey = ("strike", ip)
    store = _shared_store()
    # record the strike, then read the running count from the same store
    if store is not None and store.add(skey, _STRIKE_WINDOW) is not None:
        n = store.count(skey, _STRIKE_WINDOW)
    else:
        _limiter.add(skey, _STRIKE_WINDOW)
        n = _limiter.count(skey, _STRIKE_WINDOW)
    if n is None or n < _STRIKE_MAX:
        return
    # threshold crossed → impose an escalating ban and reset the strike
    # bucket so the next window starts clean. A burst from one IP can land
    # here many times for ONE crossing — every request that read the count
    # at or past the threshold before any of them cleared the bucket — so
    # only the caller that actually flips the IP from unbanned to banned
    # records a ban in the history and escalates. Counting each such caller
    # as a prior ban would turn a first offense's 15 minutes into hours,
    # which for CGNAT users sharing the address is collateral damage, not
    # deterrence.
    bkey = ("ip", ip)
    if not _dual("block_if_absent", bkey, _BAN_BASE):
        (store or _limiter).clear(skey)
        return
    hkey = ("banhist", ip)
    if store is not None and store.add(hkey, _BAN_HISTORY_WINDOW) is not None:
        prior = store.count(hkey, _BAN_HISTORY_WINDOW) or 1
    else:
        _limiter.add(hkey, _BAN_HISTORY_WINDOW)
        prior = _limiter.count(hkey, _BAN_HISTORY_WINDOW)
    ttl = min(_BAN_MAX, _BAN_BASE * (2 ** (max(prior, 1) - 1)))
    if ttl > _BAN_BASE:
        # this caller owns the block it just set, so lengthening it to the
        # escalated ttl overwrites nobody else's ban
        _dual("block", bkey, ttl)
    (store or _limiter).clear(skey)
    _sec_event("autoban", ip, ban_seconds=int(ttl), prior_bans=prior, route=route)


def autoban_clear(ip: str) -> None:
    """Operator override — lift a ban and wipe the strike/history buckets."""
    ip = rate_key(ip)
    _dual_clear("unblock", ("ip", ip))
    for k in (("strike", ip), ("banhist", ip)):
        _dual_clear("clear", k)


# Rootless Podman (netavark + pasta) forwards every published-port
# connection through a user-space proxy, so the app sees its own
# container/pod-network address as the peer of EVERY client. Auto-ban, the
# per-IP limits and an OIKONOME_ADMIN_IPS allowlist then all act on one
# shared address: bans never fire (it is not a public address) and a LAN
# allowlist locks everyone out. The app cannot fix that from inside, but it
# can say so — once, on the first request that is not a loopback probe (the
# container healthcheck), and only when one of those features is on.
_POD_NETS = (ipaddress.ip_network("10.88.0.0/16"),
             ipaddress.ip_network("10.89.0.0/16"))
_pod_peer_checked = False
_pod_peer_lock = threading.Lock()


def _looks_like_pod_address(ip: str, own: str | None) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if own and ip == own:
        return True
    return any(addr in n for n in _POD_NETS)


def note_first_client(request: Request, ip: str) -> None:
    """Log one warning per process when the first real client resolves to a
    container/pod-network address while auto-ban or the admin allowlist is
    configured. Never changes how the request is handled."""
    global _pod_peer_checked
    if _pod_peer_checked:
        return
    try:
        if ipaddress.ip_address(ip).is_loopback:
            return          # healthcheck / in-container probe: not decisive
    except ValueError:
        pass
    with _pod_peer_lock:
        if _pod_peer_checked:
            return
        _pod_peer_checked = True
    admin_ips = (os.environ.get("OIKONOME_ADMIN_IPS") or "").strip()
    if not (autoban_enabled() or admin_ips):
        return
    server = request.scope.get("server") or (None, None)
    if not _looks_like_pod_address(ip, server[0]):
        return
    if _bind_is_loopback():
        # the forwarder is already trusted, so this request simply carried
        # no X-Forwarded-For: something on the host called the loopback
        # port directly instead of going through the proxy
        _seclog.warning(
            "oikonome-security event=client_address_hidden ip=%s — a "
            "request reached the loopback-bound app port without "
            "X-Forwarded-For, so auto-ban, per-IP limits and "
            "OIKONOME_ADMIN_IPS see the container's own address for it. "
            "Make sure the host reverse proxy sets X-Forwarded-For and "
            "that clients go through the proxy.", _sec_field(ip))
        return
    _seclog.warning(
        "oikonome-security event=client_address_hidden ip=%s — clients "
        "reach the app from the container network, so auto-ban, per-IP "
        "limits and OIKONOME_ADMIN_IPS all see this one address instead of "
        "the real client (typical of rootless Podman). Run the stack as "
        "root or under Docker, or set OIKONOME_BIND_ADDRESS=127.0.0.1 and "
        "front the app with a reverse proxy on the host that sets "
        "X-Forwarded-For: on a loopback-only port the app trusts the "
        "forwarder's address by itself, and OIKONOME_TRUSTED_PROXIES is "
        "not needed for it.", _sec_field(ip))


class TrailingNewlineMiddleware:
    """Answer 404 to a path that ends in a newline ("/settings/email%0A").

    The router matches a route with a pattern ending in "$", which in
    Python also matches before a final newline: it would serve such a path
    as the route without it, while every gate that names the route compares
    the path as sent and finds nothing. No route's address ends in one, so
    the request stops here, before anything reads its path."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http"
                and str(scope.get("path") or "").endswith("\n")):
            from starlette.responses import JSONResponse
            return await JSONResponse({"detail": "Not Found"}, 404)(
                scope, receive, send)
        return await self.app(scope, receive, send)


class AutoBanMiddleware(BaseHTTPMiddleware):
    """Reject a currently-banned IP immediately, before routing/DB work."""
    async def dispatch(self, request, call_next):
        _req_ip.set(client_ip(request))
        note_first_client(request, _req_ip.get())
        _req_cred.set(credential_fingerprint(request))
        if autoban_enabled():
            ip = client_ip(request)
            # blocked_seconds hits Redis synchronously; run it off the event
            # loop so a slow/blipping store (socket_timeout up to 1s) can't
            # stall every concurrent request on this worker.
            import asyncio
            rem = await asyncio.to_thread(blocked_seconds, ip)
            if rem:
                from starlette.responses import JSONResponse
                return JSONResponse(
                    {"detail": "temporarily blocked after repeated failed "
                               "requests — try again later"},
                    status_code=429,
                    headers={"Retry-After": str(int(rem) + 1)})
        return await call_next(request)


# ---- account-scoped login lockout ------------------------------------------
# The per-IP `limit` can't stop an attacker who already holds the victim's
# password and sprays TOTP guesses at ONE account from many source IPs
# (each IP its own bucket). This counts SECOND-FACTOR failures per account
# (email, source-IP-independent) and locks that account's login for a
# cooldown once they pile up — so the 6-digit second factor can't be
# distributed-bruted.
#
# CRITICAL: callers must feed ONLY post-password failures here (a wrong
# TOTP after a correct password). A wrong PASSWORD must never
# increment this bucket — otherwise anyone who knows the victim's email
# could lock them out (pre-auth DoS). Wrong passwords are covered by the
# per-IP limit + argon2 cost. Cleared on a fully successful sign-in.
_ACCT_FAIL_MAX = 15          # failures per account before lockout
_ACCT_FAIL_WINDOW = 900      # 15-minute sliding window / cooldown

# The lock ESCALATES. Once the misses already kept fill the window, the next
# attempt trips a hard lock on the bucket, and each trip in the last week doubles the
# next one (15 min, 30 min, 1 h, ... capped at a day). The trip history is
# NOT cleared by a successful sign-in — otherwise a daily-active owner
# would hand whoever holds the password a fresh first offence every day —
# and drains on its own a week after the last trip. Without escalation a
# paced attacker takes the full window every quarter hour, about 1,440
# codes a day, for as long as they like.
_LOCK_MAX = 86400            # escalation cap: 24 hours
_LOCK_HISTORY_WINDOW = 7 * 86400
_LOCK_ALERT_EVERY = 86400    # at most one owner notice a day per account
# The short window alone is not enough: one wrong code a minute keeps it at
# fourteen forever. Misses are also counted over a day, and that budget
# trips the same lock by itself. A slot handed back (the code was right)
# is not a miss in either.
_DAY_MISS_MAX = 30
_DAY_WINDOW = 86400

# The reset link's recovery-code step has its own plain budget, outside the
# escalating lock: the notice tells the owner to reset, and a lock an
# attacker tripped with the password must not stop the mailbox from doing
# it. It is no way around the lock for password sign-in — the link is
# minted only to the mailbox, and what it yields is a new password, not a
# session — and recovery codes are too long to guess fifteen at a time.
_RESET_FAIL_MAX = _ACCT_FAIL_MAX
_RESET_FAIL_WINDOW = _ACCT_FAIL_WINDOW

# Set by the web app: called with the account's email (from a daemon
# thread's point of view: it must not raise or block) the first time in a
# day that the second-factor lock trips after a verified password.
on_second_factor_lockout = None
# Set by the web app: called with the user id, at the same once-a-day rate,
# the first time a credential's step-up lock trips (_tell_of_step_up_lock).
on_step_up_lockout = None


def _acct_key(email: str) -> tuple:
    return ("login-fail", account_key_part(email))


def _lock_keys(key: tuple) -> tuple[tuple, tuple]:
    """The hard-lock marker and the trip history for one guess bucket."""
    return ("lock",) + key, ("lock-level",) + key


def _day_key(key: tuple) -> tuple:
    return ("lock-day",) + key


def _bucket_locked(key: tuple) -> bool:
    return bool(_dual("blocked", _lock_keys(key)[0]))


def _lock_remaining(key: tuple, window_s: float, limit: int) -> float:
    """Seconds until this bucket takes a guess again (0 when it does now):
    the lock's own TTL, else the window when the window is full."""
    left = _dual("blocked", _lock_keys(key)[0]) or 0
    if not left and (_dual("count", key, window_s) or 0) >= limit:
        left = window_s
    return float(left)


def login_lock_remaining(email: str) -> float:
    return _lock_remaining(_acct_key(email), _ACCT_FAIL_WINDOW,
                           _ACCT_FAIL_MAX)


def wait_words(seconds: float) -> str:
    """'about 12 minutes' / 'about 3 hours' for a refusal message."""
    import math
    mins = max(1, math.ceil(seconds / 60))
    if mins < 120:
        return f"about {mins} minute{'s' if mins != 1 else ''}"
    return f"about {math.ceil(mins / 60)} hours"


def lift_login_lock(email: str) -> None:
    """A completed password reset: the password the lock was holding off is
    gone, so the lock, its windows and its history go with it."""
    key = _acct_key(email)
    lock, hist = _lock_keys(key)
    _dual_clear("unblock", lock)
    for k in (key, hist, _day_key(key), _trips_today_key(key)):
        _dual_clear("clear", k)


def _reset_key(email: str) -> tuple:
    return ("login-fail", "reset", account_key_part(email))


def reserve_reset_guess(email: str):
    """One recovery-code guess on a reset link: the plain 15-per-window
    budget of its own bucket, never the escalating sign-in lock, and no
    owner notice (the reset mail already went to the mailbox)."""
    return _reserve_guess(_reset_key(email), _RESET_FAIL_MAX,
                          _RESET_FAIL_WINDOW)


def reset_lock_remaining(email: str) -> float:
    return _lock_remaining(_reset_key(email), _RESET_FAIL_WINDOW,
                           _RESET_FAIL_MAX)


def account_login_locked(email: str) -> bool:
    """Checked at the start of every password door: the kept misses trip
    the lock here as well as at the next guess, so the door refuses before
    it verifies anything."""
    locked, now = _evaluate_lock(_acct_key(email), _ACCT_FAIL_MAX,
                                 _ACCT_FAIL_WINDOW)
    if now:
        _tell_owner_of_lockout(email)
    return locked


def _tell_owner_of_lockout(email: str) -> None:
    """A trip that stands, after a verified password: at most one notice a
    day per account."""
    if on_second_factor_lockout is None:
        return
    alert = ("lock-alert", account_key_part(email))
    if _dual("block_if_absent", alert, _LOCK_ALERT_EVERY):
        try:
            on_second_factor_lockout(email)
        except Exception:                                # noqa: BLE001
            _seclog.exception("second-factor lockout notice failed")


def record_login_failure(email: str) -> None:
    key = _acct_key(email)
    _dual("add", key, _ACCT_FAIL_WINDOW)


def clear_login_failures(email: str) -> None:
    """A successful sign-in empties the short window. The trip history and
    a lock already in force stay: see _LOCK_MAX."""
    key = _acct_key(email)
    _dual_clear("clear", key)


def reserve_login_guess(email: str):
    """Spend one of this account's second-factor guesses BEFORE the guess
    is verified at a door outside any session (sign-in, the coded reset);
    None when none are left. The same reasoning as
    `reserve_step_up_guess`: checking the lock and adding the miss only
    after the slow verify lets a concurrent burst of wrong codes all be
    verified. A right answer hands the slot back through
    `release_login_guess`; a wrong one keeps it, and that kept slot IS the
    recorded failure. Once the kept misses fill the window or the day's
    budget, the next guess trips the escalating lock instead and, at most
    once a day, the owner is told."""
    tripped = []
    slot = _reserve_escalating(_acct_key(email), _ACCT_FAIL_MAX,
                               _ACCT_FAIL_WINDOW, tripped)
    if tripped:
        _tell_owner_of_lockout(email)
    return slot


def release_login_guess(slot) -> None:
    """Give back a slot `reserve_login_guess` took."""
    release_step_up_guess(slot)


def _trips_today_key(key: tuple) -> tuple:
    # in the protected trip-history namespace, but its own key: counting
    # the week's history over a day would prune the week's entries
    return ("lock-level", "24h") + key


def _trip_due(key: tuple, limit: int, window_s: float) -> bool:
    """Do the misses ALREADY KEPT trip the lock? A full short window does;
    so does the day's miss count reaching the next day threshold, which
    grows with every trip standing in the last day (30, then 60, ...) — the
    day's misses are never cleared, so a right code can never hand them
    back to whoever is guessing."""
    if (_dual("count", key, window_s) or 0) >= limit:
        return True
    trips = _dual("count", _trips_today_key(key), _DAY_WINDOW) or 0
    return ((_dual("count", _day_key(key), _DAY_WINDOW) or 0)
            >= _DAY_MISS_MAX * (trips + 1))


def _evaluate_lock(key: tuple, limit: int, window_s: float
                   ) -> tuple[bool, bool]:
    """(locked, tripped_now). The trip is decided only from misses already
    kept — every earlier slot that was not handed back — before the next
    guess takes its own, so a trip always stands: no right answer handed
    back later can be the guess that tripped it, and nothing has to be
    undone. Only the caller that sets the lock records it and escalates."""
    lock, hist = _lock_keys(key)
    if _dual("blocked", lock):
        return True, False
    if not _trip_due(key, limit, window_s):
        return False, False
    # a second past the window, so the misses that tripped it have left the
    # window when it lifts and do not trip it again on the spot
    base = window_s + 1
    if not _dual("block_if_absent", lock, base):
        return True, False           # a concurrent caller tripped it
    _dual("add", hist, _LOCK_HISTORY_WINDOW)
    _dual("add", _trips_today_key(key), _DAY_WINDOW)
    trips = _dual("count", hist, _LOCK_HISTORY_WINDOW) or 1
    ttl = min(_LOCK_MAX, window_s * (2 ** (max(trips, 1) - 1))) + 1
    if ttl > base:
        # this caller owns the lock it just set
        _dual("block", lock, ttl)
    _sec_event("second_factor_lock", current_ip() or "-",
               lock_seconds=int(ttl),
               prior_locks=trips - 1, route=key[0])
    return True, True


def _reserve_escalating(key: tuple, limit: int, window_s: float,
                        tripped: list | None = None):
    """`_reserve_guess` under the escalating lock: None while the lock is in
    force (appending True to `tripped` when this call set it); otherwise
    one slot in the short window and one in the day's misses. Handing the
    slot back (a right answer) returns exactly those two and nothing else."""
    locked, now = _evaluate_lock(key, limit, window_s)
    if now and tripped is not None:
        tripped.append(True)
    if locked:
        return None
    slot = _reserve_guess(key, limit, window_s)
    if slot is None:
        return None
    day = _reserve_guess(_day_key(key), 1 << 30, _DAY_WINDOW)
    return slot + ((day, None),)


def _reserve_guess(key: tuple, limit: int, window_s: float):
    """One slot of a guess budget, taken atomically: a (store, key, token)
    to release, or None when the budget is spent."""
    store = _shared_store()
    if store is not None:
        token = store.reserve(key, limit, window_s)
        if token is not None:
            return (store, key, token) if token is not False else None
    token = _limiter.reserve(key, limit, window_s)
    return (_limiter, key, token) if token is not False else None


# ---- session-scoped step-up lock --------------------------------------------
# The posture doors a signed-in session reaches — elevation, re-binding the
# authenticator, the per-request legacy step-up, the passkey precheck —
# accept the same six-digit code the sign-in form does, so a guess there
# must be counted too, or a cookie thief grinds the code where no lock
# watches. But it must NOT be counted in the account bucket above. That
# bucket is the LOGIN door's lock and it is checked before anything is
# verified, so feeding it from a session hands whoever holds one cookie a
# lever to keep the real owner out of sign-in, out of elevation and out of
# a coded reset for as long as they keep guessing — the very pre-auth
# lockout the account bucket's rule exists to forbid.
#
# So a step-up miss lands in a bucket keyed by user AND the credential that
# made the request, and only that credential's step-up doors consult it.
# The thief's session stops taking codes after the same fifteen misses the
# login door allows; the owner's own session, and every sign-in, are
# untouched. Multiplying credentials buys little: a new session costs a
# full sign-in, which is the door that already counts, and the device
# tokens a freshly signed-in session may mint are capped per user and per
# hour. The per-IP strike still lands on every miss as well.
_STEP_UP_FAIL_MAX = _ACCT_FAIL_MAX
_STEP_UP_FAIL_WINDOW = _ACCT_FAIL_WINDOW


def _step_up_key(user_id) -> tuple:
    # a request that carried no credential fingerprint is keyed by its
    # address: one shared "-" bucket would let any such caller lock every
    # other one out, and spend a budget meant to be theirs alone
    cred = current_credential() or f"ip:{current_ip() or '-'}"
    return ("stepup-fail", str(user_id or ""), cred)


def step_up_locked(user_id) -> bool:
    """True once the credential making this request has spent its step-up
    guesses at this user's factors, or while the escalating lock those
    guesses tripped is in force."""
    locked, now = _evaluate_lock(_step_up_key(user_id), _STEP_UP_FAIL_MAX,
                                 _STEP_UP_FAIL_WINDOW)
    if now:
        _tell_of_step_up_lock(user_id)
    return locked


def _tell_of_step_up_lock(user_id) -> None:
    """A step-up lock that stands: the account hears of it on the security
    notice's channel, as a failed sign-in's lock is told
    (_tell_owner_of_lockout) — once per lock, since only the caller that
    sets a lock gets here, and at most once a day per USER, whichever
    session tripped it, so a thief cannot fill the inbox by changing
    cookies."""
    if on_step_up_lockout is None:
        return
    alert = ("stepup-lock-alert", str(user_id or ""))
    if _dual("block_if_absent", alert, _LOCK_ALERT_EVERY):
        try:
            on_step_up_lockout(str(user_id or ""))
        except Exception:                                # noqa: BLE001
            _seclog.exception("step-up lockout notice failed")


def step_up_lock_remaining(user_id) -> float:
    return _lock_remaining(_step_up_key(user_id), _STEP_UP_FAIL_WINDOW,
                           _STEP_UP_FAIL_MAX)


def record_step_up_failure(user_id) -> None:
    _dual("add", _step_up_key(user_id), _STEP_UP_FAIL_WINDOW)


def reserve_step_up_guess(user_id):
    """Spend one of this credential's step-up guesses BEFORE the guess is
    verified; None when none are left.

    Counting a miss only after the (slow) verify is check-then-act: a burst
    of concurrent wrong guesses all read a count under the limit before any
    of them adds to it, so every one of them is verified. Taking the slot
    first, with the same atomic sliding-window step `limit` uses, means at
    most the limit can be in flight or spent. A right answer hands its slot
    back through `release_step_up_guess`; a wrong one simply keeps it.
    The call that trips the lock tells the account (_tell_of_step_up_lock)."""
    tripped = []
    slot = _reserve_escalating(_step_up_key(user_id), _STEP_UP_FAIL_MAX,
                               _STEP_UP_FAIL_WINDOW, tripped)
    if tripped:
        _tell_of_step_up_lock(user_id)
    return slot


def release_step_up_guess(slot) -> None:
    """Give back a slot `reserve_step_up_guess` took — the guess was right,
    or it was no guess at all. Only the guess's own slots go back: a lock
    is only ever tripped by misses already kept, so there is none to lift."""
    if slot is None:
        return
    store, key, token = slot[:3]
    store.release(key, token)
    if len(slot) > 3:
        day = slot[3][0]
        if day is not None:
            dstore, dkey, dtoken = day
            dstore.release(dkey, dtoken)


# ---- risk signal for the human check (risk-based gating) -----------
# Turnstile only earns its keep against something trying passwords it does not
# have. Somebody signing into their own account settles that question by
# getting the password right the first time — so the challenge is ENFORCED
# only once this source IP, or this account, has recent failures behind it.
# That is what keeps an ordinary sign-in from depending on whether a
# third-party script loaded: a lockout caused by a blocked challenge
# script can only reach someone who is already failing to sign in.
#
# Two deliberate differences from the buckets above:
#
#   * Unlike `record_login_failure`, this one DOES count wrong passwords. The
#     rule there — a wrong password must never touch an account-scoped bucket —
#     exists because its consequence is a LOCKOUT, and anyone who knew your
#     address could inflict it. The consequence here is a checkbox, so the
#     same reasoning does not carry. The residue is real but small: someone
#     who knows your address can spend `_RISK_ACCT_MAX` failures to make your
#     next sign-in show a challenge. Without the account bucket, a credential
#     stuffer spread across a botnet gets `_RISK_IP_MAX` free guesses per
#     source IP at one victim and never meets the challenge at all.
#   * Unlike `record_strike`, it counts for every client (LAN, loopback, the
#     test client) and ignores OIKONOME_AUTOBAN — an operator turning off
#     auto-bans must not silently turn off the human check too.
# The third bucket is the one that keeps the feature worth having. A stuffing
# run spread across a botnet AND across many accounts fills neither of the
# first two — every source IP is fresh, every account is hit once — which is
# precisely the attack Turnstile exists for. So the instance keeps a
# whole-site failure count: cross it and EVERY sign-in is challenged until the
# burst passes. Under attack, security wins and the blocked-script lockout is
# back on the table; the rest of the time nobody pays for it. A successful
# sign-in does NOT clear this one — one legitimate user must not disarm the
# instance. Tune _RISK_SITE_MAX up as the tenant count grows: it wants to sit
# well above the failed sign-ins a normal day produces. Deliberately not an
# env knob — it is the one bucket that challenges people who did nothing
# wrong, so moving it should be a code change with a test, not a config
# edit on a production box.
#
# The site-wide bucket measures BREADTH, not one source's depth. A source
# (an address's `rate_key`: an IPv4 address, or an IPv6 /64) adds to it only
# while that source is still under its own `_RISK_IP_MAX`; once the source is
# challenged, its further failures are its own bucket's business and do not
# also count toward challenging everybody else. Without that, one host could
# arm the site alone — and keep it armed — which puts a challenge in front of
# every sign-in, including the native apps, which cannot render one and are
# sent to the emailed unlock instead. So arming the site now takes failures
# from at least `_RISK_SITE_MAX / _RISK_IP_MAX` distinct sources (17), which
# is the distributed attack the bucket exists for, and no single host can do
# it. A real botnet can still arm it; that is the trade the comment above
# already makes, and the emailed unlock remains the way through.
#
# For this one bucket an IPv6 source is its /48, not its /64 (see
# `_risk_site_source`). A /64 is the smallest block one customer gets, not
# the largest: a free tunnel broker hands out a /48 and many ISPs and VPS
# providers a /56, so one host can answer from 256 to 65,536 /64s — plenty
# to be 17 "distinct" sources alone. Charging the site per /48 puts all of
# them in one source. The per-address limits, strikes, bans and the
# per-source challenge stay on the /64: those budgets only ever refuse the
# source that spent them, and a /48 can be a whole office or carrier pool
# that must not be challenged or banned for one of its customers.
#
# That leaves one gap the two rules above open between them: a host rotating
# /64s inside its /48 spends `_RISK_IP_MAX - 1` failures per /64, never meets
# the per-/64 challenge, and gives the site only its first `_RISK_IP_MAX` —
# tens of thousands of unchallenged guesses per window from one machine. So
# an IPv6 /48 is also a challenge source of its own, on a threshold set well
# above what a few customers sharing it mistype. Crossing it shows a
# checkbox to that /48 only — never a ban, never anyone outside it — which
# is the cost a shared office or carrier pool can bear when one of its
# members is spraying.
_RISK_WINDOW = 900          # 15 minutes, matching the account-lock window
_RISK_IP_MAX = 3            # failures from one IP before it must prove humanity
_RISK_IP48_MAX = 15         # failures from one IPv6 /48 before ditto
_RISK_ACCT_MAX = 5          # failures against one account before ditto
_RISK_SITE_MAX = 50         # failures across the whole instance → challenge all
_RISK_SITE_KEY = ("risk-site",)


def _risk_keys(ip: str, email: str = "") -> list[tuple]:
    """The buckets a single attempt touches. The site-wide one is always in."""
    keys = [(_RISK_SITE_KEY, _RISK_SITE_MAX)]
    if ip:
        keys.append((("risk-ip", rate_key(ip)), _RISK_IP_MAX))
        wide = _risk_wide_source(ip)
        if wide is not None:
            # kept in the "risk-ip" namespace so the limiter's eviction
            # protects it like the /64 bucket; the "/48" in the value means it
            # can never collide with a /64 or IPv4 key
            keys.append((("risk-ip", wide), _RISK_IP48_MAX))
    if email:
        keys.append((("risk-acct", account_key_part(email)), _RISK_ACCT_MAX))
    return keys


def _risk_count(key: tuple) -> int:
    return _dual("count", key, _RISK_WINDOW) or 0


def _risk_wide_source(ip: str) -> str | None:
    """An IPv6 address's /48, the wider challenge source; None for IPv4 and
    anything unparseable, where the per-address bucket already is the whole
    source."""
    wide = _risk_site_source(ip)
    return wide if wide != rate_key(ip) else None


def _risk_site_source(ip: str) -> str:
    """The source the site-wide bucket charges a failure to: an IPv4
    address, or an IPv6 address's /48 (the breadth rule above
    `_RISK_WINDOW` says why it is wider than `rate_key`)."""
    key = rate_key(ip)
    try:
        net = ipaddress.ip_network(key, strict=False)
    except ValueError:
        return key
    if net.version == 6:
        return str(net.supernet(new_prefix=48))
    return key


def record_challenge_risk(ip: str, email: str = "") -> None:
    """Mark one failed sign-in against this IP and this account — and against
    the site, unless this source (its /48, for IPv6) has already given the
    site its `_RISK_IP_MAX` (see the breadth rule above `_RISK_WINDOW`)."""
    site_src = None
    if ip:
        # kept in the "risk-site" namespace, so it is protected from the
        # limiter's eviction exactly as the site bucket is
        site_src = (_RISK_SITE_KEY[0], "src", _risk_site_source(ip))
    for key, _max in _risk_keys(ip, email):
        if key == _RISK_SITE_KEY and site_src is not None:
            if _risk_count(site_src) >= _RISK_IP_MAX:
                continue
            _dual("add", site_src, _RISK_WINDOW)
        _dual("add", key, _RISK_WINDOW)


def challenge_warranted(ip: str, email: str = "") -> bool:
    """True when this sign-in has to prove it is a human.

    `email` is optional: the login PAGE is rendered before we know who is
    signing in, so it asks on the IP alone.
    """
    return any(_risk_count(key) >= _max for key, _max in _risk_keys(ip, email))


def clear_challenge_risk(ip: str, email: str = "") -> None:
    """A successful sign-in settles it for THAT ACCOUNT — and only that account.

    It deliberately does not clear the per-IP or the site-wide bucket.

    Clearing the IP bucket here would launder the whole per-IP gate: anyone
    holding one valid credential (their own account) alternates two guesses
    at a victim with one successful self-login, and the IP counter is wiped
    before it ever reaches its threshold. The per-IP signal then never fires,
    leaving only the site-wide bucket — which slow-rate stuffing sits under
    comfortably.

    The cost of keeping it is small and lands on the right person: someone
    who genuinely failed `_RISK_IP_MAX` times in the window sees a checkbox
    on their next attempt even after getting in. They have just proved they
    have a working browser and the right password, so it is solvable — which
    is the whole distinction this feature is built on.
    """
    for key, _max in _risk_keys("", email):     # account bucket only
        if key == _RISK_SITE_KEY:
            continue
        _dual_clear("clear", key)


def record_auth_failure(ip: str, email: str = "", route: str = "login") -> None:
    """One failed sign-in: an auto-ban strike (per-IP) and a human-check risk
    mark (per-IP and per-account). One call so the two can never drift."""
    record_strike(ip, route=route, event="auth_fail")
    record_challenge_risk(ip, email)
