"""FastAPI skeleton — auth flow + health checks + one real engine endpoint.

Connection discipline:
  * control-plane (users/sessions/tenants) → plain app-role connection
  * everything tenant-scoped → tenancy.tenant_connect(tenant_id) so RLS +
    ambient tenant_id apply. NEVER run engine code on an unscoped conn
    (it sees zero rows — by design).

Session middleware, signup/login/logout and the account-security doors
live here; the React SPA (webapp/) consumes /api/*. Both connection kinds
are pooled (tenancy.py owns the pools and the connection budget).
"""

import contextlib
import contextvars
import datetime as dt
import time
import html as _htmlmod
import json
import logging
import os
import re
import uuid

from fastapi import Body, Depends, FastAPI, Form, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware


def _html_escape(s) -> str:
    """Escape a value going into a hand-built HTML mail body. Addresses and
    notes are user-supplied; an unescaped one lets a crafted address inject
    markup into a mail the recipient trusts."""
    return _htmlmod.escape(str(s or ""))

from ..auth import api_tokens, device_tokens, email_verify, login_unlock, \
    passwords, posture, reset as reset_mod, sessions, signup_invites, \
    widget_tokens
from ..db import crypto, tenancy
from ..engine import budget
# `FLAG=0` has to mean off: compose materializes every declared key, and a
# bare os.environ.get() reads the string "0" as true — which on these gates
# is the difference between a closed instance and an open one
from ..envnum import env_flag
from .. import ext
from ..jobs import unverified as _unverified
from .schemas import Ok, documented
from .schemas import auth as auth_shapes
from .schemas import devices as device_shapes
from .schemas import doctor as doctor_shapes
from .schemas import household as household_shapes
from . import demoguard
from . import permissions
from . import security
from . import turnstile
# the widget's form field is hyphenated, so every handler that reads it needs
# the name as a Form alias — evaluated at def time, hence a module import
_TS_FIELD = turnstile.FIELD
# the one signed-in-user dependency; the checks it runs are
# _resolve_current_user below
from .session_user import current_user  # noqa: F401
from .security import AutoBanMiddleware, BodySizeLimitMiddleware, \
    SignedOutUploadMiddleware, \
    OriginCheckMiddleware, TrailingNewlineMiddleware, forwarded_host, limit, \
    request_scheme

# Per-client-IP backstops on the two credential doors. Turnstile is the bot
# gate and the per-address caps (account lockout, per-mailbox mail quotas)
# stop a targeted attack; these only bound one address's raw volume. They are
# sized for a carrier's CGNAT, where a crowd of phones shares one public IP:
# a cap of a few signups an hour would refuse most of a crowd sharing one
# carrier address.
_SIGNUP_PER_IP = (30, 3600)
_LOGIN_PER_IP = (40, 300)

# Precomputed once so an unknown-email login runs exactly ONE argon2
# verify — same work as a known email. Hashing "dummy" per request would be
# two argon2 ops (hash + verify) and a timing/cost oracle for user enumeration.
_DUMMY_HASH = passwords.hash_password("dummy")

# no mailbox address is longer (RFC 5321 path limit); a longer field is
# junk, refused before it reaches a limiter, a query or a log line
EMAIL_MAX = 254

log = logging.getLogger("oikonome.auth")

# ---- security headers ------------------------------------------------------
# ONE strict policy everywhere — script-src 'self', no inline
# script on either surface (the Jinja pages' handlers live in
# static/pages.js, data-attribute driven). style-src keeps 'unsafe-inline'
# by design: the email-shared templates and React both use inline style
# attributes, and nonce-ing styles buys little against XSS once scripts
# are locked down. No external hosts anywhere.
# Merchant logos come through the instance's own /api/logo cache (web/
# logos.py) — the browser never fetches plaid.com, so no image host needs
# opening here.
_CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'; script-src 'self'")

# Turnstile is the ONE exception to "no external hosts", and only
# while it is configured — an unconfigured instance serves _CSP verbatim.
# Three directives have to open, and all three are load-bearing: the widget
# loads api.js (script-src), renders the challenge inside an IFRAME
# (frame-src — which otherwise falls back to default-src 'self'), and posts
# the result back to Cloudflare (connect-src). Missing any one of them and
# the widget silently never produces a token, so every login 403s while the
# server-side check itself looks perfectly healthy — curl sees a correct
# page and a correct 403, because only a real browser enforces CSP.
_TS_HOST = "https://challenges.cloudflare.com"
_CSP_TURNSTILE = (
    f"default-src 'self'; style-src 'self' 'unsafe-inline'; "
    f"img-src 'self' data:; connect-src 'self' {_TS_HOST}; font-src 'self'; "
    f"object-src 'none'; frame-ancestors 'none'; base-uri 'self'; "
    f"form-action 'self'; script-src 'self' {_TS_HOST}; "
    f"frame-src {_TS_HOST}")


def _csp() -> str:
    return _CSP_TURNSTILE if turnstile.enabled() else _CSP


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        # when the request ARRIVED: a door that reads a large body before
        # its check (a whole-ledger restore) judges a time window as of
        # this moment, so the upload's own length does not spend it
        request.state.arrived_at = time.monotonic()
        resp = await call_next(request)
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # HSTS only over HTTPS (a plain-http LAN install must stay
        # reachable — sending it there would pin browsers to https for a
        # year with no cert). X-Forwarded-Proto only counts from a
        # trusted proxy — taken blind, one forged header on a cleartext
        # install would brick plain-http access for a year.
        if request_scheme(request) == "https":
            h.setdefault("Strict-Transport-Security",
                         "max-age=31536000; includeSubDomains")
        h.setdefault("Content-Security-Policy", _csp())
        # API replies are a household's own figures, freshly computed: no
        # HTTP cache may keep them. A browser leaves an uncached reply in
        # memory, but a phone's HTTP stack writes cacheable GETs to disk,
        # where they outlive sign-out. A route that does want caching
        # sets its own header and keeps it — the polls that answer 304 to
        # a matching ETag say "private, no-cache" (store, but always ask
        # again first), and a merchant logo is an immutable image.
        if _never_cached(security.route_path(request)):
            h.setdefault("Cache-Control", "no-store")
        return resp


# Every path whose reply carries a household's (or the operator's) data,
# not only the JSON API: the export downloads (a whole ledger in one
# file), the one-click mail actions, the operator console and the metrics
# scrape. Each prefix also covers everything beneath it.
NO_STORE_PREFIXES = ("/api", "/export", "/act", "/admin/console", "/metrics")


def _never_cached(path: str) -> bool:
    return any(path == p or path.startswith(p + "/")
               for p in NO_STORE_PREFIXES)


DEV_MODE = os.environ.get("OIKONOME_DEV") == "1"

# The OpenAPI schema maps every route
# incl. every sensitive path — free recon for an attacker. Docs UIs are
# off, and so is the schema on anything but dev. Gated on DEV_MODE
# rather than a bare truthiness test on the variable: OIKONOME_DEV=0 reads
# as a non-empty (true) string, which would publish the schema on every box
# whose operator wrote the obvious spelling of "not a dev box".
app = FastAPI(title="Oikonome", docs_url=None, redoc_url=None,
              openapi_url="/openapi.json" if DEV_MODE else None)
# A hosted instance says how it bills before it serves a request: with the
# add-on, or with OIKONOME_HOSTED_BILLING=none. Without this check a hosted
# instance missing its add-on would be indistinguishable from the documented
# no-billing mode and would bill nobody, silently (ext.require_hosted_billing).
from .. import ext as _ext  # noqa: E402
_ext.require_hosted_billing()
# Compress responses. A reverse proxy may compress on its own, but
# a self-hoster who points a browser straight at uvicorn, or
# fronts it with a proxy that does not compress, would otherwise download
# the SPA's main chunk raw — and every JSON page payload too. Innermost, so
# the security headers and the timing ring see the real response.
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(OriginCheckMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
# /api request timings feed the infra-stress sampler (p95 via a
# small in-process ring, summarized to Redis — see reqmetrics.py)
from .reqmetrics import RequestTimingMiddleware  # noqa: E402
app.add_middleware(RequestTimingMiddleware)


def _upload_signed_in(request: Request) -> bool:
    with _control_conn() as conn:
        return sessions.lookup_session(
            conn, request.cookies.get(sessions.COOKIE_NAME, "")) is not None


app.add_middleware(SignedOutUploadMiddleware, signed_in=_upload_signed_in,
                   cookie=sessions.COOKIE_NAME)
# Body-size ceiling, added just under the ban check — an oversized
# body must be refused before any middleware buffers it, but a banned IP
# should still be shed first (cheaper).
app.add_middleware(BodySizeLimitMiddleware)
# above everything that reads the path, so no gate and no list of doors can
# name a different route than the router serves
app.add_middleware(TrailingNewlineMiddleware)
# added LAST → outermost: a banned IP is rejected here before any other
# middleware, routing, or DB work runs (sheds bot load on a small host).
app.add_middleware(AutoBanMiddleware)


class ReauthRefused(HTTPException):
    """A 401 that refuses a credential on a form (a wrong password, a
    missing or spent one-time code, a refused passkey), as opposed to a
    session or token that is gone. Both are 401, and a client that signs
    the person out on the first kind wipes the screen holding the message
    they needed. The JSON body carries `"error": "reauth"` beside the
    unchanged `detail`, so clients decide on a stable field instead of the
    wording."""

    def __init__(self, detail, headers=None):
        super().__init__(401, detail, headers=headers)


def _passkey_refused(route: str, e: Exception) -> None:
    """One security line saying WHY a passkey was turned away.

    The person is told only that it did not work, and the detailed line
    below each call is kept out of the feedback log, so without this an
    operator cannot tell a key the server has never seen from an app
    build whose signing origin is missing from the trusted list — and the
    second one refuses every person on that build. `kind` is the exception
    type; `why` is its message, which for an origin mismatch begins with
    the origin that was presented. Neither is a strike toward a ban."""
    security._sec_event("passkey_refused", security.current_ip() or "-",
                        route=route, kind=type(e).__name__, why=str(e))


def _control_conn():
    # pooled — a per-request unpooled TLS connect here would be the
    # concurrency knee under load (see tenancy.control_connect and
    # the connection budget above it).
    return tenancy.control_connect()


# Who may change what lives in `permissions` — one module, because the
# rule is enforced both here (every mutating request goes through this
# dependency) and inside the settings save. These names are re-exported so
# the gate below, and the tests that pin its prefix boundaries, keep
# reading as one piece of policy.
VIEWER_WRITE_OK = permissions.SELF_WRITE_OK
path_within = permissions.path_within

# writes a hosted account may make WHILE it still has no strong
# factor — exactly the enrollment surface (TOTP/passkey), plus logout.
# Everything else is blocked until a factor exists (an SPA-only
# gate would be bypassable by a non-SPA client).
NEEDS_2FA_OK = ("/api/logout", "/api/totp", "/api/passkeys", "/api/recovery",
                # email verification is part of getting set up — a hosted
                # user resends/clicks it before (or while) enrolling a factor
                "/api/verify-email", "/verify-email",
                # account-security doors that RE-AUTH on their own (password
                # +/- TOTP): self-guarded, so the enrollment gate is
                # redundant — and these are legitimate onboarding actions
                "/api/password/change", "/api/email/change",
                # signing out must never require enrolling first — that
                # holds for the mobile door exactly as for the web one
                "/api/sessions/revoke", "/api/devices/revoke",
                # a member leaving the household re-auths the same way; a
                # factorless leftover session must be able to leave rather
                # than be forced to enroll on an account it was invited
                # to by mistake
                "/api/account/leave",
                # and an owner erasing the account it no longer wants owes
                # no enrollment first: the door demands its own fresh
                # elevation, and the erasure is the person's due
                "/api/account/delete",
                # ending the support access somebody granted only takes
                # access away, so nothing is owed for it first; granting
                # it, one path up, stays gated
                "/api/support-access/revoke",
                # the step-up assertion IS presenting the strong factor —
                # gating it behind "have a strong factor" is circular, and
                # the self-guarded doors above accept its ticket
                "/api/stepup",
                # the "sudo" window itself: it IS the proof the doors
                # above read, so an account still enrolling its first
                # factor has to be able to open it
                "/api/auth",
                # Resolving an account's standing is not a posture change,
                # and the enrollment doors have to stay reachable under
                # every lockout. Otherwise the two allowlists are disjoint
                # on the escape road: a standing that freezes everything
                # but /api/billing (so no factor can be enrolled) meets a
                # gate that blocks /api/billing (so the standing cannot be
                # resolved), and a session that has enrolled nothing has no
                # reachable door at all. Every billing write is
                # owner-gated, demo-gated, rate-limited and talks only to
                # the installed gate, so it changes nothing an unenrolled
                # session could turn against the account.
                "/api/billing")

# a PUBLIC demo instance (OIKONOME_DEMO=1) closes every pre-auth
# door that could create accounts or rewrite the shared credential — the
# tenant-level demoguard can't cover pre-auth paths. 404 (not 403) so the
# demo box doesn't advertise which doors exist.
def _not_demo_instance():
    if env_flag("OIKONOME_DEMO"):
        raise HTTPException(404, "not found")


# The writes a tenant under a read-only standing may still make are one
# declared table of exact (method, path) pairs, permissions.READ_ONLY_EXITS:
# the caller's own account, proving it is them, and the ways out of the
# household. Reads stay open: read-only is the whole penalty, and it never
# destroys records. The one family left here is an installed add-on's
# billing namespace — resolving the standing is the add-on's own door, and
# the product cannot name what the add-on mounts under it. Neither moves
# the household's money.
BILLING_WRITE_OK = ("/api/billing",)


def billing_write_ok(method: str, path: str) -> bool:
    """Does this write stay open while the household is read-only for
    billing?"""
    return (path_within(path, BILLING_WRITE_OK)
            or permissions.read_only_exit(method, path))

# The tenant statuses that freeze a household out of the app COMPLETELY —
# reads included, unlike the billing read-only state. Sign-out always stays
# open so a browser is never stuck holding a dead session, and each status
# names whatever else it must leave open to be escapable at all.
#
# One table because more than one door has to agree on the set: current_user
# below enforces it, and GET /login must not shortcut a frozen session into
# an app that will refuse it every page. A second hand-written list would
# drift from this one.
#
#   status -> (HTTP status, message, paths that stay open beyond sign-out)
LOCKOUT_STATUSES: dict[str, tuple[int, str, tuple[str, ...]]] = {
    # operator suspension is the abuse/support lever: nothing but sign-out,
    # and only support can lift it.
    "suspended": (
        403, "this account is suspended — contact support", ()),
    # a tenant scheduled for deletion (grace window open) is frozen the
    # same way, with a message that says it is recoverable until the window
    # lapses.
    "pending_delete": (
        403, "this account is scheduled for deletion — contact support "
             "to cancel before the grace period ends", ()),
    # a signup nobody ever confirmed, frozen by the nightly sweep
    # (jobs/unverified.py) with a fresh link in the owner's inbox. The
    # resend door stays open: the way out is the click, and a frozen
    # session must still be able to ask for the link again.
    _unverified.STATUS: (
        403, "this account was never confirmed — click the confirmation "
             "link we emailed you, or resend it; unconfirmed accounts are "
             "deleted when the grace period ends",
        ("/api/verify-email/resend",)),
    # An installed add-on may freeze a household under statuses of its own
    # and name the doors that stay open so the state can be escaped from
    # inside the app.
    **ext.gate.lockout_statuses(),
}
LOCKED_OUT_STATUSES = tuple(LOCKOUT_STATUSES)


def lockout_for(status) -> tuple[int, str, tuple[str, ...]] | None:
    """The lockout a tenant status puts a household under, or None — the
    ONE question every standing check asks (current_user, write_refusal,
    the script-token door, the device-mint standing check, the share-link
    join check and GET /login), so none of them can answer it differently.

    A status neither the product nor the installed gate names is the
    gate's to judge (Gate.unknown_status_lockout). An add-on that loaded
    names every status it sets, so the default lets such a status through;
    when a hosted instance's add-on failed to load, the stand-in judges
    every one of them locked, so a household the add-on froze stays frozen
    rather than getting its whole ledger back while the add-on is down."""
    if not status or status == "active":
        return None
    hit = LOCKOUT_STATUSES.get(status)
    if hit is not None:
        return hit
    return ext.gate.unknown_status_lockout()


def _has_passkey(user_id) -> bool:
    with _control_conn() as conn:
        return conn.execute("SELECT 1 FROM passkeys WHERE user_id=%s LIMIT 1",
                            (user_id,)).fetchone() is not None


def _burn_totp_counter(conn, user_id, counter: int) -> bool:
    """Claim a TOTP counter for this user. True = it was OURS to claim.

    The accept/reject decision has to ride the UPDATE's rowcount, not the
    SELECT that preceded it. Two requests arriving with the SAME code inside
    its ~90 s window both read the old counter, both get a match out of
    `verify_used`, and both reach here. Only the WHERE clause makes exactly
    one of the writes stick, so reading the rowcount is what makes the
    single-use guard hold under precisely the concurrency an attacker
    replaying an observed code would create: 0 rows affected means "already
    spent", i.e. reject.

    Same shape as `recovery.redeem`."""
    return conn.execute(
        "UPDATE users SET totp_last_counter=%s WHERE id=%s "
        "AND (totp_last_counter IS NULL OR totp_last_counter < %s)",
        (counter, user_id, counter)).rowcount == 1


def _reserve_login_guess(email: str):
    """Take one of the account's second-factor guesses before verifying
    one at a door outside any session, or refuse (429) when none are left.
    Checking the lock first and counting the miss only after the slow
    verify would let a concurrent burst of wrong codes all be verified (see
    security.reserve_login_guess). A right answer hands the slot back
    (security.release_login_guess); a wrong one keeps it, which is the
    count — the caller does not also record the failure."""
    slot = security.reserve_login_guess(email)
    if slot is None:
        _raise_login_locked(email)
    return slot


def _raise_login_locked(email: str):
    """429 for a sign-in the account's second-factor lock refuses, saying
    how long it really holds (the lock escalates to hours)."""
    left = security.login_lock_remaining(email) or security._ACCT_FAIL_WINDOW
    raise HTTPException(
        429, "too many failed attempts on this account — try again in "
             f"{security.wait_words(left)}, or reset your password from "
             "the sign-in page",
        headers={"Retry-After": str(int(left) + 1)})


def _step_up_factor_miss(user_id, email: str, route: str,
                         slot=None) -> None:
    """A wrong second factor offered from INSIDE a session. It counts —
    against this session's own step-up lock, plus the per-IP strike and the
    human-check mark — so a cookie thief cannot grind the code at a posture
    door where nothing watches. It never feeds the account's login lock:
    that one is checked before sign-in verifies anything, and letting a
    session fill it would let whoever holds one cookie keep the real owner
    out of sign-in, elevation and reset (see security.step_up_locked).
    A guess that reserved its `slot` up front has already been counted."""
    if slot is None:
        security.record_step_up_failure(user_id)
    security.record_auth_failure(security.current_ip() or "-", email,
                                 route=route)


def _refuse_if_step_up_locked(user_id) -> None:
    """A session that has spent its guesses takes no code — not even the
    right one, or the lock would only slow a grind down. Another session of
    the same user, and the sign-in door, are unaffected."""
    if security.step_up_locked(user_id):
        _raise_step_up_locked(user_id)


def _raise_step_up_locked(user_id):
    """429 for a session whose step-up lock holds, saying how long (the
    lock escalates to hours)."""
    left = (security.step_up_lock_remaining(user_id)
            or security._STEP_UP_FAIL_WINDOW)
    raise HTTPException(
        429, "too many failed attempts from this session — try again in "
             f"{security.wait_words(left)}",
        headers={"Retry-After": str(int(left) + 1)})


def _reserve_step_up_guess(user_id):
    """Take one of this session's step-up guesses before verifying one, or
    refuse (429) when none are left. Reading the count first and adding a
    miss only after the slow verify would let a concurrent burst of wrong
    guesses all be verified (see security.reserve_step_up_guess). The
    caller hands the slot back on a right answer
    (security.release_step_up_guess) and passes it to
    `_step_up_factor_miss` on a wrong one."""
    slot = security.reserve_step_up_guess(user_id)
    if slot is None:
        _raise_step_up_locked(user_id)
    return slot


def _verify_holding_guess(slot, hashed: str, password: str) -> bool:
    """verify_password for a caller already holding a guess slot. A busy
    hasher (passwords.HasherBusy, answered 503 "try again") verified
    nothing, so it is no guess: the slot goes back before the refusal
    travels on. Kept, every 503 of a sign-in burst would count as a wrong
    password against the session's step-up lock."""
    try:
        return passwords.verify_password(hashed, password)
    except passwords.HasherBusy:
        security.release_step_up_guess(slot)
        raise


def _sign_in_verify(email: str, hashed: str, password: str) -> bool:
    """verify_password at a sign-in door whose human check has already
    passed. That check may have been answered by spending the account's
    emailed unlock — the only way through it a native app has. A busy
    hasher (passwords.HasherBusy, answered 503 "try again") verified
    nothing, so the attempt the unlock paid for never happened: the unlock
    this request spent is put back before the refusal travels on. Kept
    spent, every 503 of a burst would cost the person another unlock mail,
    and those are capped per hour."""
    try:
        return passwords.verify_password(hashed, password)
    except passwords.HasherBusy:
        _unspend_unlock(email)
        raise


def _unspend_unlock(email: str) -> None:
    """Re-arm the emailed unlock THIS request spent at its human check
    (turnstile.spent_unlocks) — exactly those rows, so a concurrent
    attempt's spend (one that reached a wrong password) stays spent, and a
    request that passed by a token or by no challenge re-arms nothing.
    Unlike `turnstile.refund_unlock` this leaves `refunded_at` alone: that
    one refund belongs to the two-step TOTP sign-in, and an attempt the
    hasher never ran must not use it up. Best-effort — failing here leaves
    the unlock spent, which is what happened before."""
    ids = turnstile.spent_unlocks()
    if not email or not ids:
        return
    try:
        with _control_conn() as conn:
            conn.execute(
                """UPDATE login_unlocks u SET consumed_at = NULL
                    WHERE u.id = ANY(%s)
                      AND u.consumed_at IS NOT NULL
                      AND u.unlocked_until IS NOT NULL
                      AND u.unlocked_until > now()""", (list(ids),))
        turnstile.forget_spent_unlocks()
    except Exception:                    # noqa: BLE001 — best-effort
        log.warning("could not re-arm an emailed unlock after a busy "
                    "hasher", exc_info=True)


_UNLOCK_COOKIE = "oikonome_unlock"
_UNLOCK_PROOF_MAX = 128


def _unlock_proof(request: Request, field: str = "") -> str:
    """The emailed unlock's proof this sign-in carries: the sign-in code a
    native app sends in the form, else the cookie /unlock/confirm set in
    the confirming browser. Without one the unlock cannot be spent."""
    # a door called as a plain function (not through the router) passes
    # its Form() default object, which is no proof
    if not isinstance(field, str):
        field = ""
    proof = (field or request.cookies.get(_UNLOCK_COOKIE, "") or "").strip()
    return proof[:_UNLOCK_PROOF_MAX]


def _set_unlock_cookie(resp, request: Request, proof: str,
                       ttl: dt.timedelta) -> None:
    # HttpOnly: page script never needs it, the sign-in posts carry it.
    # SameSite=Strict: only this site's own forms and fetches send it.
    # Secure on https only, by the session cookie's rule (a Secure cookie
    # on a plain-http LAN install silently vanishes).
    from . import security
    resp.set_cookie(_UNLOCK_COOKIE, proof, httponly=True,
                    secure=(security.request_scheme(request) == "https")
                    and not DEV_MODE,
                    samesite="strict", path="/",
                    max_age=int(ttl.total_seconds()))


def _in_session_password_ok(user_id, row, password: str, email: str,
                            route: str) -> bool:
    """Verify a password offered from INSIDE a session — at elevate, at a
    legacy per-request step-up, or at a door that re-proves the password in
    its own body (password change, email change, account delete/leave).

    Whoever holds only a stolen cookie is exactly the person who does not
    know the password, so every such door is a place to guess it; a door
    that counted a miss only as an IP strike would be a free oracle for
    anyone on the LAN or behind a loopback proxy, where strikes never land.
    So a wrong password spends this session's step-up budget, the same one
    a wrong code does (the two halves of a step-up cannot then be ground in
    turn), and a session that has spent it is refused before anything is
    verified — even the right password. An empty password is the prompt
    for one, not a guess: it keeps the plain strike it always had.
    `row` carries password_hash, or is None for a vanished user, which
    verifies against the dummy hash so timing stays uniform."""
    if not password:
        # The prompt is answered before the budget is consulted: a session
        # that has spent its guesses must still be told a password is
        # needed (401), not that it is locked (429), and asking spends
        # nothing from the budget.
        security.record_auth_failure(security.current_ip() or "-", email,
                                     route=route)
        return False
    slot = _reserve_step_up_guess(user_id)
    ok = _verify_holding_guess(
        slot, row["password_hash"] if row else _DUMMY_HASH, password)
    if row and ok:
        security.release_step_up_guess(slot)
        return True
    _step_up_factor_miss(user_id, email, route, slot)
    return False


def _totp_consume(user_id, secret_enc, code: str,
                  route: str = "step_up") -> bool:
    """Verify a TOTP code for a step-up / posture change AND burn it.

    Login uses `verify_used` + `users.totp_last_counter`, so a code cannot
    be replayed inside its ~90s window. Every OTHER door — password change,
    TOTP re-enroll/disable, recovery regenerate, account erasure, email
    change — must do the same. The bare `verify()` checks the code and
    consumes nothing, which leaves a ~90-second window in which one observed
    code opens the same door repeatedly, and lets a code already spent at
    login still open all of them.
    These are precisely the endpoints that change credentials, so they are
    the ones where a replayed factor matters most.

    Returns True and advances the counter; False on no-match or replay.
    A door that must tell the two apart uses `_totp_check`.
    """
    return _totp_check(user_id, secret_enc, code, route) == "ok"


_TOTP_CODE_USED_MSG = ("code_used: that one-time code has already been used — wait "
                       "for the next code in your authenticator app")


def _totp_check(user_id, secret_enc, code: str,
                route: str = "step_up") -> str:
    """`_totp_consume`, with the outcome spelled out: "ok" (verified and
    burnt), "miss" (not a code of this authenticator at all) or "replay"
    (a real code of a step this account has already spent).

    The two refusals are charged differently. A miss is a guess at a factor
    whoever holds this session may not have, so it spends the session's
    step-up budget. A replay is not a guess — the code was right, just
    spent — and the ordinary way to make one is innocent: a door refuses an
    unelevated request, the elevation sheet burns the authenticator's
    current step, and the client resends the code typed before the sheet,
    which can only be from that step or an earlier one. Charging that as a
    guess would walk the owner toward a lock for following the UI, so a
    replay costs only the per-IP strike login gives a spent code, and the
    caller can say "wait for the next code" instead of blaming the clock.
    """
    if not secret_enc:
        return "miss"
    from ..auth import totp as totp_mod
    with _control_conn() as conn:
        row = conn.execute(
            "SELECT email FROM users WHERE id=%s", (user_id,)).fetchone()
        email = (row or {}).get("email") or ""
        # A wrong code is a guess at the factor whoever holds this session
        # does not have: it counts toward this session's step-up lock, and
        # a locked session takes no code here either.
        slot = _reserve_step_up_guess(user_id)
        # Matched against NO prior counter: whether the step is still
        # unspent is decided by the conditional UPDATE below, which is also
        # what keeps two concurrent uses of one code down to a single win.
        matched = totp_mod.verify_used(crypto.decrypt_cp(secret_enc), code,
                                       None)
        if matched is None:
            _step_up_factor_miss(user_id, email, route, slot)
            return "miss"
        security.release_step_up_guess(slot)
        if not _burn_totp_counter(conn, user_id, matched):
            # a replay of a spent code: a strike, as at login, but not a
            # guess at an unknown code
            security.record_auth_failure(security.current_ip() or "-",
                                         email, route=route)
            return "replay"
        return "ok"


def _require_passkey_stepup(user_id, totp_secret,
                            recovery_code: str) -> str | None:
    """For a passkey-only hosted account the password is NOT a
    sufficient factor for a destructive posture change (login already
    refuses password-only for it). The passkey can't be asserted inline in
    these form/JSON endpoints, so require a RECOVERY CODE — which a
    session-thief holding only the password does not have. No-op for TOTP
    accounts (their caller verifies the code) and self-host.

    Returns the id of the passkey that proved it, when a passkey did — the
    one key a credential rotation may keep. None on every other road,
    including the recovery-code fallback, where no key has been proved and
    a rotation must therefore keep none."""
    if (env_flag("OIKONOME_HOSTED") and not totp_secret
            and _has_passkey(user_id)):
        from ..auth import passkeys, recovery
        with _control_conn() as rconn:
            # the passkey itself is the preferred proof — an inline
            # WebAuthn assertion (/api/stepup/passkey) mints a short-lived
            # ticket that rides this same field. Recovery code stays as the
            # lost-key fallback.
            ok, pk_id = passkeys.redeem_stepup_ticket(rconn, user_id,
                                                      recovery_code or "")
            if ok:
                return pk_id
            email, slot = "", None
            if recovery_code:
                # a supplied code is a guess at the factor; an empty one
                # is only the prompt for it and counts for nothing
                erow = rconn.execute("SELECT email FROM users WHERE id=%s",
                                     (user_id,)).fetchone()
                email = (erow or {}).get("email") or ""
                slot = _reserve_step_up_guess(user_id)
            if recovery.redeem(rconn, user_id, recovery_code or ""):
                security.release_step_up_guess(slot)
            else:
                if recovery_code:
                    _step_up_factor_miss(user_id, email, "step_up", slot)
                raise ReauthRefused(
                    "recovery_required: this account signs in with a "
                    "passkey — confirm with your passkey (or a "
                    "recovery code) to make this change")
    return None


def _passkey_only_login_blocked(u) -> bool:
    """A hosted user who satisfies forced-2FA with ONLY a passkey (no
    TOTP) would be protected by PASSWORD ALONE on the email+password login
    path — that path only ever challenges TOTP, so the passkey never
    participates. Block password-only login for such accounts;
    they must sign in via the passkey (WebAuthn) flow, where the factor is
    actually presented. Hosted-only (forced-2FA is hosted-only, and a
    self-host user losing a passkey must not be locked out of password login
    in their own LAN trust domain)."""
    return (env_flag("OIKONOME_HOSTED")
            and not u["totp_secret"] and _has_passkey(u["id"]))


def _billing_write_blocked(sess: dict) -> bool:
    """True when the installed gate says this tenant may read but not
    write. Always False on an instance with no gate."""
    return ext.gate.write_blocked(sess["tenant_id"])


def _lacks_second_factor(sess: dict) -> bool:
    """True for a hosted account that has enrolled no strong factor and
    holds no waiver — the account the forced-2FA gate refuses writes to.
    `sess` carries `has_totp`, `second_factor_waived` and `user_id`; only
    a TOTP-less account pays the passkey lookup."""
    if (not env_flag("OIKONOME_HOSTED") or sess.get("has_totp")
            or sess.get("second_factor_waived")):
        return False
    with _control_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM passkeys WHERE user_id=%s LIMIT 1",
            (sess["user_id"],)).fetchone() is None


def write_refusal(sess: dict) -> tuple[int, str] | None:
    """`(HTTP status, message)` when this account may not change the
    household right now, else None — the account-standing gates
    `current_user` applies to a write (total lockout, the billing
    read-only state, forced 2FA), for a door that authenticates some
    other way. The emailed action links are that door: a token minted
    while the household was in good standing must not outlive the
    standing, and a mail cannot be recalled once sent. No exemption
    applies there — none of the doors a lockout leaves open is a write to
    the household's money. `sess` is shaped like a session row
    (tenant_id, user_id, tenant_status, has_totp, second_factor_waived)."""
    frozen = lockout_for(sess.get("tenant_status"))
    if frozen is not None:
        return frozen[0], frozen[1]
    if _billing_write_blocked(sess):
        return 402, "this account is read-only right now"
    if _lacks_second_factor(sess):
        return 403, ("enroll a second factor (authenticator or passkey) "
                     "before making changes")
    return None


def exit_refusal(sess: dict) -> tuple[int, str] | None:
    """`write_refusal` for a door that is a way out
    (permissions.READ_ONLY_EXITS): the billing read-only state does not
    hold it, exactly as current_user lets it through; a lockout and the
    forced-2FA gate still do."""
    frozen = lockout_for(sess.get("tenant_status"))
    if frozen is not None:
        return frozen[0], frozen[1]
    if _lacks_second_factor(sess):
        return 403, ("enroll a second factor (authenticator or passkey) "
                     "before making changes")
    return None


# The exact doors a script token may open — push-only, as
# docs/community-scripts.md promises ("push through the import endpoints
# and update a manual account balance — nothing else"). A
# startswith("/api/import") prefix would also match rollback, bulk
# analyze/run and the batch list — so a leaked collector token could
# UNDO imports and read import history, not just push rows. Exact
# (method, path) pairs; extending it is a deliberate one-line act.
#
# The hub `/api/import` route stays reachable — a community script can
# push CSVs through it with a token — but
# a `.zip` upload there is a FULL-LEDGER RESTORE (restore.restore_zip), so
# the restore branch itself refuses script-token callers (see
# pages.dispatch_import). The allowlist blocks rollback/history PATHS;
# that refusal closes the restore CONTENT hole it alone couldn't see.
SCRIPT_TOKEN_ALLOW = frozenset({
    ("POST", "/api/import"),            # import hub (single file; no ZIP)
    ("POST", "/api/import/mapped"),     # hub fallback: explicit mapping
    ("POST", "/api/import/plan-activity"),  # endpoint door (plan CSV collector)
    ("POST", "/api/import/coinbase"),   # endpoint door
    ("POST", "/api/import/amazon"),     # endpoint door
    ("POST", "/api/import/costco"),     # endpoint door
    ("POST", "/api/accounts/balance"),  # manual-account balance push
})

# The push/import doors are rate-limited like everything else. A
# script token is an hourly cron credential — a generous per-IP budget
# stops a leaked token (or a runaway collector) from hammering the doors
# while never tripping legitimate nightly pushes. Enforced centrally here
# so every allowlisted door is covered without decorating each route.
SCRIPT_TOKEN_RATE = (60, 3600.0)     # (requests, window seconds)

# A READ-scoped token is the other half: the summary, metrics and query
# doors and nothing else — it cannot import a row or touch a setting. The
# doors are the integrations router's, matched by prefix at a segment
# boundary, plus the Prometheus text endpoint. GET only: a read token
# that could POST anywhere would be a write credential by another name.
READ_TOKEN_PREFIXES = ("/api/integrations",)
# The one POST a read token may make: the MCP endpoint's JSON-RPC door,
# which dispatches to read tools only (web/mcp.py) and answers 404 until
# OIKONOME_MCP_ENABLED is set.
READ_TOKEN_EXACT = frozenset({("GET", "/metrics"),
                              ("POST", "/api/integrations/mcp")})
# A scraper polls every 15-60 s and a sensor refreshes on its own clock,
# so the read budget is ten times the push one — still a bound, so a
# leaked read token cannot be used to hammer the summary computation.
READ_TOKEN_RATE = (600, 3600.0)

# The one door a home-screen widget token opens: the glance payload
# (today's verdict, the allowance left, the day bar, the bucket chips).
# Everything else — the full Today page, the ledger, the device roster —
# needs the device token behind the biometric gate.
WIDGET_TOKEN_DOOR = ("GET", "/api/today/glance")


def _read_token_allowed(method: str, path: str) -> bool:
    if (method, path) in READ_TOKEN_EXACT:
        return True
    if method != "GET":
        return False
    return any(path == p or path.startswith(p + "/")
               for p in READ_TOKEN_PREFIXES)


def _script_token_ratelimit(request: Request, scope: str = "push") -> None:
    n, window = READ_TOKEN_RATE if scope == "read" else SCRIPT_TOKEN_RATE
    key = (f"script-token-{scope}",
           security.rate_key(security.client_ip(request)))
    store = security._shared_store()
    ok = store.check(key, n, window) if store else None
    if ok is None:                       # no Redis, or Redis down
        ok = security._limiter.check(key, n, window)
    if not ok:
        raise HTTPException(429, "too many requests — try again later")


def _resolve_current_user(request: Request) -> dict:
    # What the `current_user` dependency (web/session_user.py) runs for
    # every request.
    auth = request.headers.get("authorization", "")
    if api_tokens.carries_script_token(auth):
        # The door check needs the token's scope, and the scope is on the
        # row — but an unauthenticated caller must not be able to make the
        # lookup do work on a path no scope could ever reach, so the union
        # of both allowlists is checked BEFORE the lookup and the exact
        # scope after it.
        #
        # The path is the one the router matches, read by the same helper
        # the Origin check uses: mounted under a prefix, the door the
        # Origin check exempts and the door authorized here are one.
        method, path = request.method, security.route_path(request)
        pushable = (method, path) in SCRIPT_TOKEN_ALLOW
        readable = _read_token_allowed(method, path)
        if not (pushable or readable):
            raise HTTPException(
                403, "script tokens are limited to the import push endpoints "
                     "(push scope) and the integrations read endpoints "
                     "(read scope)")
        with _control_conn() as conn:
            row = api_tokens.lookup(conn, auth[len("Bearer "):])
            scope = (row or {}).get("scope") or "push"
            _script_token_ratelimit(request, scope)
            if row is not None and not (pushable if scope == "push"
                                        else readable):
                raise HTTPException(
                    403, "this token is push-scoped: it can only import"
                    if scope == "push" else
                    "this token is read-scoped: it can only read the "
                    "integrations endpoints")
            # The script-token branch enforces every lockout the cookie
            # path enforces below. Returning before them would leave a
            # suspended, pending-delete or read-only
            # tenant a fully working WRITE path through the collector doors
            # forever, unable even to revoke the token once its session was
            # locked out. A credential minted while in good standing must not
            # outlive the standing that justified it.
            status = None
            if row is not None:
                status = (conn.execute(
                    "SELECT coalesce(status, 'active') AS s FROM tenants "
                    "WHERE id = %s", (row["tenant_id"],)).fetchone()
                    or {}).get("s")
        if row is None:
            raise HTTPException(401, "invalid or revoked token")
        frozen = lockout_for(status)
        if frozen is not None:
            raise HTTPException(frozen[0], frozen[1])
        # the billing read-only state stops WRITES; a read token reads,
        # exactly as a signed-in session still can in that state
        if scope == "push" and _billing_write_blocked(
                {"tenant_id": row["tenant_id"]}):
            raise HTTPException(402, "this account is read-only until "
                                     "billing is resolved")
        # a push token acts as the owner on its doors (an import is an
        # owner act); a read token is a viewer — it may look and nothing
        # more, and every write gate already refuses that role
        return {"user_id": row["created_by"], "tenant_id": row["tenant_id"],
                "email": f"script:{row['name']}",
                "role": "owner" if scope == "push" else "viewer",
                "script_token": True, "token_scope": scope,
                "token_id": str(row["id"])}
    # Every gate below names a door by the path the router matches: with a
    # mount prefix left on, none of their lists would match anything.
    path = security.route_path(request)
    if auth.startswith("Bearer " + widget_tokens.PREFIX):
        # a home-screen widget token is a CHILD of a device token that
        # can reach one door — the glance payload — and nothing else. The
        # path check comes before the lookup so an unauthenticated caller
        # cannot make the lookup do work on a path no widget could reach,
        # and the per-IP budget is the read-token one: a widget polls on
        # the OS's clock, and a leaked token must not become a way to
        # hammer the Today computation.
        if (request.method, path) != WIDGET_TOKEN_DOOR:
            raise HTTPException(
                403, "widget tokens can only read the glance payload")
        _script_token_ratelimit(request, "read")
        with _control_conn() as conn:
            sess = widget_tokens.lookup(conn, auth[len("Bearer "):])
        if sess is None:
            raise HTTPException(401, "invalid or revoked widget token")
    elif auth.startswith("Bearer " + device_tokens.PREFIX):
        # a mobile device token is a full session equivalent (it was
        # minted BY an authenticated session, so every login defense
        # already ran) — resolve it to the same row shape and fall
        # through the identical lockout/role/billing/2FA checks below
        with _control_conn() as conn:
            sess = device_tokens.lookup(conn, auth[len("Bearer "):])
        if sess is None:
            raise HTTPException(401, "invalid or revoked device token")
    else:
        token = request.cookies.get(sessions.COOKIE_NAME, "")
        with _control_conn() as conn:
            sess = sessions.lookup_session(conn, token)
        if sess is None:
            raise HTTPException(401, "not signed in")
    # Total lockout (reads too — unlike the billing read-only state) for
    # every status in LOCKOUT_STATUSES, which is where the set, the code and
    # the wording live so /login can consult the same one.
    frozen = lockout_for(sess.get("tenant_status"))
    if frozen is not None:
        code, message, still_open = frozen
        if (path not in ("/api/logout", "/logout")
                and not permissions.lockout_open(request.method, path,
                                                 still_open)):
            raise HTTPException(code, message)
    # Three gates below ask "is this a write?", and they do NOT all mean
    # the same thing by it.
    #
    # `mutating` is the method: anything that is not a safe verb. That is
    # what the billing read-only state and the forced-2FA enrollment gate
    # are about — both are about the ACCOUNT's standing, not about who is
    # asking, and a body-carrying read still costs the operator money and
    # still comes from an account that has enrolled no factor.
    #
    # The ROLE gate is the one that needs the exemption. Its policy is
    # "everybody in a household reads everything", so refusing a viewer a
    # door that carries a body and only SELECTs (permissions.READ_POST_OK)
    # contradicts it — a viewer would be told to ask the owner for
    # permission to ask a question.
    #
    # One predicate for all three would mean adding /api/assistant to
    # READ_POST_OK for the role gate silently opens the other two: a
    # billing-lapsed tenant would keep unmetered access to the one endpoint
    # that costs per call, and a hosted account with zero factors reach it.
    mutating = request.method not in ("GET", "HEAD", "OPTIONS")
    role_write = mutating and not permissions.read_only_route(path)
    if role_write and not permissions.can_write(sess["role"], path):
        raise HTTPException(
            403, permissions.denial(sess["role"], path))
    if mutating and permissions.credential_door(path):
        demoguard.deny_shared_credentials(sess)
    if mutating and permissions.people_door(path):
        demoguard.deny_shared_grant(sess)
    if (mutating
            and not billing_write_ok(request.method, path)
            and _billing_write_blocked(sess)):
        raise HTTPException(402, "this account is read-only right now")
    # Server enforcement of the forced-2FA-enrollment gate. Enforced in
    # the SPA alone it would be no gate at all — a non-SPA client with a
    # valid cookie could WRITE without ever enrolling a factor. So here:
    # a hosted account with no strong factor — viewers included —
    # may not perform writes until it enrolls TOTP or a
    # passkey. Reads (their own data) are allowed; the enrollment/logout
    # endpoints stay open (NEEDS_2FA_OK) so they can actually enroll.
    # has_totp rides the session row; only TOTP-less users pay the passkey
    # lookup.
    if (mutating
            and not path_within(path, NEEDS_2FA_OK)
            and _lacks_second_factor(sess)):
        raise HTTPException(
            403, "enroll a second factor (authenticator or passkey) "
                 "before making changes")
    return sess


@app.get("/")
def index():
    from fastapi.responses import RedirectResponse
    from . import setup as setup_mod
    # a HOSTED instance is never claimed through the self-host
    # /setup token wizard — accounts arrive by invite (/signup). So an
    # unclaimed hosted box sends visitors to /login (invite recipients
    # use their direct link), NOT to a setup form that 403s them.
    if env_flag("OIKONOME_HOSTED"):
        return RedirectResponse("/login", status_code=303)
    with _control_conn() as conn:
        fresh = not setup_mod.instance_has_users(conn)
    return RedirectResponse("/setup" if fresh else "/app/", status_code=303)


def _setup_token_check(request: Request, form_token: str = "") -> str:
    """First-boot gate: when the installer generated OIKONOME_SETUP_TOKEN,
    the wizard only answers to the link that carries it — anyone else who
    can reach the port before the owner claims the instance gets a 403,
    not a signup form. An empty env var keeps the wizard open to anyone
    who can reach it. Returns the token for re-embedding in the form."""
    import secrets as secrets_mod
    tok = os.environ.get("OIKONOME_SETUP_TOKEN", "")
    if not tok:
        return ""
    supplied = form_token or request.query_params.get("token", "")
    # A pre-auth trap: compare_digest raises TypeError on non-ASCII str,
    # so GET /setup?token=café would 500 instead of 403. Hashing both
    # sides makes the compare fixed-length and total.
    import hashlib as _hl
    _d = lambda s: _hl.sha256(s.encode()).digest()   # noqa: E731
    if not secrets_mod.compare_digest(_d(supplied), _d(tok)):
        raise HTTPException(
            403, "setup needs its one-time link — run ./oikonome.sh status "
                 "on the server to print it")
    return tok


@app.get("/setup")
def setup_page(request: Request):
    from fastapi.responses import HTMLResponse, RedirectResponse
    from . import setup as setup_mod, todayview
    # /setup is a self-host-only flow — a hosted instance bounces
    # to /login so nobody hits the token 403 there either
    if env_flag("OIKONOME_HOSTED"):
        return RedirectResponse("/login", status_code=303)
    with _control_conn() as conn:
        if setup_mod.instance_has_users(conn):
            # claimed instance: send humans to the app (login handles the
            # rest) instead of a raw JSON 403
            return RedirectResponse("/app/", status_code=303)
    token = _setup_token_check(request)
    return HTMLResponse(todayview._env.get_template("setup.html").render(
        title="Setup", error=None, token=token, centered=False))


@app.post("/setup", dependencies=[Depends(limit("setup", 5, 3600))])
def setup_submit(request: Request, email: str = Form(..., max_length=EMAIL_MAX),
                 password: str = Form(...),
                 simplefin_token: str = Form(""),
                 plaid_client_id: str = Form(""),
                 plaid_secret: str = Form(""),
                 plaid_env: str = Form("production"),
                 llm_url: str = Form(""),
                 llm_model: str = Form(""),
                 llm_api_key: str = Form(""),
                 token: str = Form("")):
    from urllib.parse import quote

    from fastapi.responses import HTMLResponse
    from . import setup as setup_mod, todayview
    # /setup is a self-host-only flow — hosted uses invite-gated signup. Mirror
    # GET /setup's guard so the POST can't bootstrap a first user on hosted
    # (defense in depth alongside the setup-token check).
    if env_flag("OIKONOME_HOSTED"):
        raise HTTPException(404)
    with _control_conn() as conn:
        if setup_mod.instance_has_users(conn):
            raise HTTPException(403, "instance is already set up")
    _setup_token_check(request, token)
    try:
        r = setup_mod.bootstrap(email, password, simplefin_token,
                                plaid_client_id=plaid_client_id,
                                plaid_secret=plaid_secret,
                                plaid_env=plaid_env,
                                llm_url=llm_url, llm_model=llm_model,
                                llm_api_key=llm_api_key)
    except ValueError as e:
        # re-render with what the user typed — except the Plaid secret and
        # the LLM API key, which are never echoed back into HTML
        return HTMLResponse(todayview._env.get_template("setup.html").render(
            title="Setup", error=str(e), email=email,
            simplefin_token=simplefin_token,
            plaid_client_id=plaid_client_id, plaid_env=plaid_env,
            llm_url=llm_url, llm_model=llm_model, token=token,
            centered=False),
            status_code=400)
    resp = _login_response(r["user_id"], r["tenant_id"],
                           request.headers.get("user-agent", ""),
                           request=request)
    resp.status_code = 303
    if r.get("sync_error"):
        # SimpleFIN failed: land on the retry form (keys, if any, are saved)
        resp.headers["location"] = "/accounts?msg=" + quote(r["sync_error"])
    elif r.get("plaid_saved"):
        # the wizard's first step is Accounts, where the Plaid button lives
        resp.headers["location"] = "/app/welcome?msg=" + quote(
            "Plaid keys saved — connect your first bank with the "
            "Plaid button.")
    else:
        # land in the guided setup wizard, not on a bare page
        resp.headers["location"] = "/app/welcome"
    return resp


@app.get("/login")
def login_page(request: Request):
    from fastapi.responses import HTMLResponse, RedirectResponse
    from . import security, todayview, turnstile
    # a valid session skips the form. Browsers learn /login from repeated
    # sign-ins and then autocomplete every later visit straight to it,
    # where an already-signed-in person would be asked to sign in again —
    # which reads as "my session didn't stick" while the abandoned sessions
    # sit valid in the DB, and every extra sign-in reinforces the
    # autocomplete.
    # Two exceptions keep the form: an email-flow arrival (?reset/?verified/
    # ?unlocked — the link may belong to a DIFFERENT account than the
    # machine's cookie, and on a shared machine bouncing into the stale
    # account would hide that), and a frozen tenant (the app would only
    # bounce them back out). Frozen means every status current_user locks
    # out — suspended, scheduled for deletion, and whatever an installed
    # gate adds — read from
    # that one table rather than named again here, because a second list
    # is a list that drifts.
    email_flow = any(request.query_params.get(k)
                     for k in ("reset", "verified", "unlocked"))
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    if token and not email_flow:
        with _control_conn() as conn:
            sess = sessions.lookup_session(conn, token)
        # a frozen tenant keeps the form — with one exception. A lockout
        # that leaves doors open (LOCKOUT_STATUSES' third element) is meant
        # to be escaped from inside the app, so bouncing that session to a
        # sign-in form would hide the way out instead of showing it.
        frozen = (lockout_for(sess.get("tenant_status"))
                  if sess is not None else None)
        if sess is not None and not (frozen is not None and not frozen[2]):
            return RedirectResponse("/app/", status_code=303)
    notice = ("Password updated — sign in with your new password."
              if request.query_params.get("reset") else None)
    if request.query_params.get("unlocked"):
        notice = ("Security check cleared for this sign-in — "
                  "enter your password as usual.")
    if request.query_params.get("verified"):
        notice = "Email confirmed — sign in to continue."
    challenged = turnstile.required_for_login(security.client_ip(request))
    return HTMLResponse(todayview._env.get_template("login.html").render(
        centered=True, title="Sign in", error=None, email="", notice=notice,
        # only offer the emailed way past the check when a check is
        # actually being asked for. Advertising it to everyone would train
        # users to reach for an email round-trip they do not need.
        show_unlock=challenged and turnstile.enabled(),
        turnstile_key=turnstile.render_key(),
        # The widget still renders for everyone (a token waiting in the form
        # costs nothing and makes the challenge seamless if risk rises
        # mid-session). This only tells pages.js whether it must WAIT for
        # one: a clean client posts immediately, so a blocked script adds no
        # delay to a sign-in that does not need it.
        turnstile_wait=challenged))


@app.post("/login", dependencies=[Depends(limit("login", *_LOGIN_PER_IP))])
def login_form(request: Request, email: str = Form(..., max_length=EMAIL_MAX),
               password: str = Form(...), totp_code: str = Form(""),
               cf_token: str = Form("", alias=_TS_FIELD),
               unlock_proof: str = Form("")):
    from fastapi.responses import HTMLResponse
    from ..auth import totp as totp_mod
    from . import security, todayview
    # Human check before the password is touched — but only for an attempt
    # with recent failures behind it (see turnstile.verify_login). No-JS
    # door: one submit, one token. A rejected token re-renders the form
    # rather than 4xx-ing, so the widget gets a fresh challenge.
    if not turnstile.verify_login(cf_token, security.client_ip(request), email,
                                  _unlock_proof(request, unlock_proof)):
        # show_unlock is load-bearing HERE above all: this is the
        # response a user gets when they cannot complete the widget — script
        # blocked, JS off, corporate proxy — so omitting it leaves exactly
        # that user with no visible route to /unlock. Jinja's default
        # environment renders an undefined as false silently, so the escape
        # hatch would simply never draw on the one page built to offer it.
        return HTMLResponse(todayview._env.get_template("login.html").render(
            centered=True, title="Sign in", email=email,
            turnstile_key=turnstile.render_key(), turnstile_wait=True,
            show_unlock=turnstile.enabled(),
            error="Please complete the human check and try again."),
            status_code=403)
    # account-scoped lockout: stops a distributed TOTP/password brute at
    # one account regardless of source IP
    def _locked_page():
        left = (security.login_lock_remaining(email)
                or security._ACCT_FAIL_WINDOW)
        return HTMLResponse(todayview._env.get_template("login.html").render(
            centered=True, title="Sign in", email=email,
            turnstile_key=turnstile.render_key(),
            turnstile_wait=turnstile.required_for_login(
                security.client_ip(request), email),
            show_unlock=turnstile.enabled() and turnstile.required_for_login(
                security.client_ip(request), email),
            error="Too many failed attempts on this account — try again "
                  f"in {security.wait_words(left)}, or reset your password "
                  "with “Forgot password”."), status_code=429,
            headers={"Retry-After": str(int(left) + 1)})
    if security.account_login_locked(email):
        return _locked_page()
    _slot = None
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT id, tenant_id, password_hash, totp_secret, "
            "totp_last_counter FROM users WHERE email=%s",
            (email.strip().lower(),)).fetchone()
    ok = _sign_in_verify(email, u["password_hash"] if u else _DUMMY_HASH,
                         password)
    err = None
    # Only reveal that TOTP is needed AFTER the password verifies —
    # showing the code field on a wrong password (for a known email) is an
    # enrollment oracle.
    need_totp = False
    _totp_counter = None
    redeemed = None         # the id of the recovery code spent, if any
    if not u or not ok:
        err = "Wrong email or password."
    elif _passkey_only_login_blocked(u):
        # A passkey-only account can't complete password-only login.
        # But a lost-passkey owner must still have an escape — accept
        # a one-time recovery code (entered in the code field), the same
        # lockout net TOTP accounts get. Otherwise steer them to the passkey.
        from ..auth import recovery
        if totp_code:
            # the guess's slot in the account lock is taken before it is
            # checked, as at /api/login
            _slot = security.reserve_login_guess(email)
            if _slot is None:
                return _locked_page()
        with _control_conn() as _c:
            redeemed = totp_code and recovery.redeem_id(_c, u["id"],
                                                        totp_code)
        if redeemed:
            security.release_login_guess(_slot)
        if not redeemed:
            if totp_code:
                pass                    # the kept slot is the count
            else:
                # The password step of this two-phase form spent the
                # emailed unlock the recovery-code step still needs —
                # re-arm it, as /api/login does for the same case.
                turnstile.refund_unlock(email)
            if totp_code:
                # only a supplied-but-wrong recovery code is a failure; an
                # empty one is the right password reaching the passkey
                # step, which /api/login answers passkey_required without
                # a strike. Counted, it would arm a human check this
                # no-JS form cannot pass after a few ordinary sign-ins.
                security.record_auth_failure(security.client_ip(request),
                                             email)
            return HTMLResponse(
                todayview._env.get_template("login.html").render(
                    centered=True, title="Sign in", email=email,
                    passkey_only=True, turnstile_key=turnstile.render_key(),
                    turnstile_wait=turnstile.required_for_login(
                        security.client_ip(request), email),
                    show_unlock=turnstile.enabled()
                    and turnstile.required_for_login(
                        security.client_ip(request), email),
                    error="This account signs in with a passkey — use “Sign "
                          "in with a passkey”, or enter a recovery code."),
                status_code=401)
    elif u["totp_secret"]:
        if totp_code:
            # a supplied code is a second-factor guess: its slot in the
            # account lock is taken before it is checked, as at /api/login
            _slot = security.reserve_login_guess(email)
            if _slot is None:
                return _locked_page()
        _totp_counter = totp_mod.verify_used(
            crypto.decrypt_cp(u["totp_secret"]), totp_code,
            u["totp_last_counter"])
        if _totp_counter is None:
            # accept a one-time recovery code here too (lost-phone
            # escape), only after the TOTP check fails
            from ..auth import recovery
            with _control_conn() as _c:
                redeemed = totp_code and recovery.redeem_id(
                    _c, u["id"], totp_code)
            if not redeemed:
                err = ("Enter the 6-digit code from your authenticator (or "
                       "a recovery code)." if not totp_code
                       else "That code didn't match.")
                need_totp = True
    if not err and _totp_counter is not None:
        # burn the accepted TOTP step BEFORE minting a session — if another
        # request already spent this code, this login does not happen
        # (see _burn_totp_counter).
        with _control_conn() as _c:
            if not _burn_totp_counter(_c, u["id"], _totp_counter):
                err = "That code has already been used — wait for the next one."
                need_totp = True
                # a concurrent request already spent this code: a right
                # code, not a guess, so its slot goes back (as /api/login)
                security.release_login_guess(_slot)
                _slot = None
    if err:
        # Count ONLY a SUPPLIED-but-wrong second
        # factor toward the account lock. A wrong PASSWORD (email-only DoS)
        # OR an EMPTY code (the normal first step of this two-phase
        # form) must never lock a valid account. Mirrors
        # /api/login, which treats an absent code as "totp_required".
        # A supplied code already holds its slot in that lock, taken before
        # it was checked, and keeping the slot is the count (a right code
        # another request spent first gave its slot back above).
        if need_totp and not totp_code:
            # The Jinja twin of /api/login's totp_required: the
            # password step of the two-phase form spent the emailed unlock
            # this same sign-in still needs for its code step — re-arm it
            turnstile.refund_unlock(email)
        # any wrong-password / wrong-code attempt is a strike toward auto-ban
        # (catches credential-stuffing that stays under the per-IP limit by
        # spraying many emails); a human fat-fingering won't reach 20/10min.
        # It also arms the human check for the next attempt from this IP or
        # against this account. The right password with no code yet is not
        # an attempt that failed — it is step one of a TOTP sign-in, which
        # /api/login answers totp_required without a strike — so it is not
        # counted: three ordinary sign-ins behind one address would
        # otherwise demand a human check this no-JS form cannot run.
        if not (need_totp and not totp_code):
            security.record_auth_failure(security.client_ip(request), email)
        return HTMLResponse(todayview._env.get_template("login.html").render(
            centered=True, title="Sign in", error=err, email=email,
            need_totp=need_totp, turnstile_key=turnstile.render_key(),
            turnstile_wait=turnstile.required_for_login(
                security.client_ip(request), email),
            # recomputed AFTER record_auth_failure above, so a user who just
            # crossed the challenge threshold is offered the way past it on
            # the very render that starts demanding one
            show_unlock=turnstile.enabled() and turnstile.required_for_login(
                security.client_ip(request), email)), status_code=401)
    security.release_login_guess(_slot)
    security.clear_login_failures(email)
    security.clear_challenge_risk(security.client_ip(request), email)
    resp = _login_response(u["id"], u["tenant_id"],
                           request.headers.get("user-agent", ""),
                           request=request,
                           proof=_password_proof(u, redeemed or None))
    resp.status_code = 303
    resp.headers["location"] = "/app/"
    return resp


# ---- password reset --------------------------------------------------------

FORGOT_MSG = "If that address exists, a reset link was sent."


def _log_link(kind: str, email: str, path: str) -> None:
    """The emailed-link log fallback IS the delivery mechanism on a
    self-host box with no SMTP — keep the full link there. On HOSTED the
    operator always has email and shared ops logs shouldn't carry a live
    token, so redact to a short hash. Always no_capture (never in the
    feedback bundle).

    Every caller reaches this line only when the mail did NOT go out (no
    SMTP, send raised, or the recipient is blocked) — so the hosted line
    must never read as a delivery receipt; it records that a link went
    unsent and that the console is the way to resend it."""
    # keep `kind` in the format-string literal (log filters/greps key on
    # it); escape any % so a note with a percent can't break rendering
    safe = kind.replace("%", "%%")
    if env_flag("OIKONOME_HOSTED"):
        import hashlib
        d = hashlib.sha256(path.encode()).hexdigest()[:12]
        log.warning(safe + " for %s: NOT emailed [link redacted %s] — "
                    "resend from the admin console once mail works",
                    email, d, extra={"no_capture": True})
    else:
        log.warning(safe + " for %s: %s", email, path,
                    extra={"no_capture": True})


def _smtp_for(email: str, tenant_id=None):
    """The relay for an account-recovery mail to an address, or None. Never
    raises — every caller is an out-of-band delivery whose response must not
    vary with what happened in here.

    `tenant_id` names the household when the address no longer does — the
    notice to the address an account just moved away from.

    The operator's own relay whenever one is configured, and the
    household's Settings relay only on an instance that has none. These
    mails (a reset link, an unlock link, the factor-cleared notices) are
    how an owner takes the account back from whoever holds it, and the
    Settings relay is something that holder can have pointed at their own
    server — before any recovery has completed, so before any outbound
    pause exists to stop it."""
    if DEV_MODE:
        return None
    from . import report as _report
    from ..db import tenancy as _tn
    try:
        env = _report._env_smtp()
        if env["configured"]:
            return env
    except Exception:                            # noqa: BLE001
        pass
    try:
        if tenant_id is None:
            with _control_conn() as _c:
                row = _c.execute("SELECT tenant_id FROM users WHERE email=%s",
                                 (email,)).fetchone()
            if not row:
                return None
            tenant_id = row["tenant_id"]
        tc = _tn.tenant_connect(tenant_id)
        try:
            return _report.resolve_smtp(tc)
        finally:
            tc.close()
    except Exception:                            # noqa: BLE001
        return None


def _stored_cfg(tc) -> dict:
    """The household's settings exactly as stored, read on a tenant
    connection the caller holds. Not `budget.load_config`: that seeds a
    first-run budget from a scan of the ledger and may write it, which a
    mail on its way out has no business doing."""
    row = tc.execute("SELECT config FROM tenant_settings").fetchone()
    cfg = row["config"] if row else None
    return cfg if isinstance(cfg, dict) else {}


def _household_cfg(tenant_id) -> dict:
    """A household's settings for choosing a mail's face, or {} when they
    cannot be read. NEVER raises: every caller is on its way to a mail
    that must go out anyway, in the default face."""
    try:
        tc = tenancy.tenant_connect(tenant_id)
        try:
            return _stored_cfg(tc)
        finally:
            tc.close()
    except Exception:                            # noqa: BLE001
        return {}


def _login_face(email: str, tenant_id=None, *, cfg: dict | None = None) -> str:
    """The face of a mail to one sign-in address: its household's theme,
    or plain text when that address asked for it. "dark" when there is no
    such account or anything about it cannot be read. NEVER raises.
    `cfg`: the household's stored settings when the caller already holds
    them (read inside its own transaction)."""
    from ..notify import mailstyle
    try:
        if tenant_id is None:
            with _control_conn() as _c:
                row = _c.execute("SELECT tenant_id FROM users WHERE email=%s",
                                 (email,)).fetchone()
            if not row:
                return mailstyle.DARK
            tenant_id = row["tenant_id"]
        return mailstyle.face_for(
            cfg if cfg is not None else _household_cfg(tenant_id), email)
    except Exception:                            # noqa: BLE001
        return mailstyle.DARK


def _tenant_face(tenant_id) -> str:
    """The designed face of mail a household sends to an address that is
    not one of its own (an invitation): its theme, never plain text.
    NEVER raises."""
    from ..notify import mailstyle
    return mailstyle.theme_face(_household_cfg(tenant_id))


# The face an address had just before its mail choices moved to another
# address. A change of sign-in email moves the choices first and mails the
# address left behind afterwards, from a thread, so that notice cannot ask
# the household any more: it is asked beforehand and carried here.
_face_before_move: contextvars.ContextVar = contextvars.ContextVar(
    "face_before_move", default=None)


def _deliver_in_face(face, deliver, *args) -> None:
    """Run one notice sender, on its own thread, with the face its address
    had before the move. Around the sender rather than an argument to it,
    so each sender keeps the arguments it has always been called with."""
    _face_before_move.set(face)
    deliver(*args)


def _deliver_unlock(email: str, token: str) -> None:
    """Email the one-time link that lets this account answer the human
    check without JavaScript. Same out-of-band discipline and same
    pinned-base rule as the reset mail — see _deliver_reset for why the
    base URL is never derived from request headers."""
    path = f"/unlock?token={token}"
    from . import report as _report
    from ..notify import mailkit
    smtp = _smtp_for(email)
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    if smtp and smtp["configured"] and not base:
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived unlock link")
    if smtp and smtp["configured"] and base:
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading="Sign-in help",
                paragraphs=[
                    "Open this link, then sign in as usual. It does not "
                    "sign you in by itself: you will still need your "
                    "password."],
                action=("Open the sign-in page", f"{base}{path}"),
                after=["The link is valid for 30 minutes and works once."],
                not_you="If you did not ask for sign-in help, ignore this "
                        "mail; nothing changes."),
                _login_face(email))
            _report.send("Sign-in help — Oikonome", plain, html, [email],
                         smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("unlock email to %s failed; logging the link "
                          "instead", email)
    _log_link("sign-in unlock link", email, path)


def _deliver_reset(email: str, token: str) -> None:
    """Email the link when SMTP is configured AND OIKONOME_BASE_URL is
    pinned; otherwise (self-hosted default, DEV, or unpinned base) log it
    server-side — operators read logs. NEVER raises: the /forgot response
    must be identical no matter what happened."""
    path = f"/reset?token={token}"
    from . import report as _report
    from ..notify import mailkit
    smtp = _smtp_for(email)
    # OIKONOME_BASE_URL pins the emailed link's origin. Deriving it
    # from the Host / X-Forwarded-Proto headers would let a forged /forgot
    # mail a REAL one-time token on an attacker-domain link (takeover).
    # Same policy as invite emails: no pinned base → no email, ever — the
    # link still lands in the server log below so the operator can recover.
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    if smtp and smtp["configured"] and not base:
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived reset link; set "
                    "OIKONOME_BASE_URL to enable reset emails")
    if smtp and smtp["configured"] and base:
        try:
            # The link is the whole purpose of this mail, so it is a
            # button on a line of its own under a heading and a sentence:
            # a link inside a one-line body is easy to take for a heading,
            # and a mail client's own header panel can sit on top of it.
            plain, html = mailkit.render(mailkit.Message(
                heading="Reset your password",
                paragraphs=["Someone asked to reset the password on your "
                            "Oikonome account."],
                action=("Reset your password", f"{base}{path}"),
                after=["The link is valid for 1 hour and works once."],
                not_you="If this wasn't you, ignore this mail; your "
                        "password stays as it is."),
                _login_face(email))
            _report.send("Reset your password — Oikonome", plain, html, [email],
                         smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("password-reset email to %s failed; "
                          "logging the link instead", email)
    # WARNING, not INFO: with default logging config INFO never reaches the
    # console, and on a no-SMTP install this line IS the reset delivery
    _log_link("password reset link", email, path)


def _deliver_welcome(email: str, token: str) -> None:
    """Operator-provisioned account (admin console "Create an
    instance"). Same one-time set-password mechanics as a reset, but the
    recipient never asked for anything — "someone requested a password
    reset" reads like phishing for an account they didn't know they had.
    Welcome copy instead; link TTL is the 7-day WELCOME_TTL."""
    path = f"/reset?token={token}"
    from . import report as _report
    from ..notify import mailkit
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    smtp = _report._env_smtp()
    if smtp["configured"] and base:
        try:
            # whose account, what to do, how long the link lives, and a
            # line for the person who expected none of it
            plain, html = mailkit.render(mailkit.Message(
                heading="Welcome to Oikonome",
                paragraphs=["Your Oikonome account is ready. Choose a "
                            "password to start using it."],
                action=("Choose your password", f"{base}{path}"),
                after=["The link is valid for 7 days and works once."],
                not_you="If you were not expecting an account, ignore "
                        "this mail; it stays unused without the link."),
                _login_face(email))
            _report.send("Welcome to Oikonome — set your password",
                         plain, html, [email], smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("welcome email to %s failed; logging the link",
                          email)
    _log_link("welcome set-password link", email, path)


@app.get("/forgot", dependencies=[Depends(_not_demo_instance)])
def forgot_page(request: Request):
    from fastapi.responses import HTMLResponse
    from . import security, todayview
    return HTMLResponse(todayview._env.get_template("forgot.html").render(
        centered=True, title="Reset password", sent=False,
        turnstile_key=turnstile.render_key(),
        turnstile_wait=turnstile.required_for_login(
            security.client_ip(request))))


# How many reset mails one ADDRESS may receive per hour, whatever IP asks.
# The route's other throttle, `limit("forgot", 5, 3600)`, is per-IP — so on
# its own a distributed caller (or anyone with a phone and a laptop) could
# mint unbounded reset mail into a chosen victim's inbox. Nothing about
# the flow needs more than a couple of tries an hour, and the sibling
# login-unlock door is already capped per address for the same reason.
#
# Counted off password_resets, which already exists and is already keyed on
# the user: no new table, and it counts what was actually MINTED rather than
# what was requested.
_RESET_PER_HOUR = 3


def _reset_send_allowed(conn, user_id) -> bool:
    """False when this account has already been mailed its hourly quota.

    The caller must behave IDENTICALLY either way — the response is the same
    "if that address exists we've sent a link" page, and the send is
    off-thread — or this becomes an oracle for which addresses have accounts,
    which is the exact property the out-of-band delivery below protects.
    """
    try:
        n = conn.execute(
            "SELECT count(*) AS n FROM password_resets "
            "WHERE user_id = %s AND created_at > now() - interval '1 hour'",
            (user_id,)).fetchone()["n"]
    except Exception:                                # noqa: BLE001
        return True          # never let a counter failure block a real reset
    if n >= _RESET_PER_HOUR:
        log.warning("password reset suppressed — %s already minted this hour",
                    _RESET_PER_HOUR)
        return False
    return True


@app.post("/forgot", dependencies=[Depends(limit("forgot", 5, 3600)),
                              Depends(_not_demo_instance)])
def forgot_submit(request: Request, email: str = Form(..., max_length=EMAIL_MAX),
                  cf_token: str = Form("", alias=_TS_FIELD),
                  unlock_proof: str = Form("")):
    from fastapi.responses import HTMLResponse
    from . import security, todayview
    # /forgot sits inside the human-check perimeter. Outside it, with only
    # a 5/hr per-IP limit, a botnet could drive unlimited outbound reset
    # mail — sender-reputation damage for the instance, mail-bombing for the victim.
    #
    # Gated on the IP and INSTANCE buckets only, never the per-account one:
    # this is the password-recovery door, and letting anyone arm a challenge
    # against a specific address by guessing at their login would put the
    # blocked-script dead end in front of the exact user who needs the door.
    # The residual is a purely distributed flood with no login failures behind
    # it, which stays bounded by the per-IP limit.
    ip = security.client_ip(request)
    email_in = email.strip().lower()
    if not turnstile.verify_login(cf_token, ip):
        # The emailed unlock must answer /forgot too. Calling verify_login
        # with no email means _spend_unlock can never fire, and with no way
        # to mint one from forgot.html a no-JS user is locked out of
        # password recovery entirely the moment the site-wide bucket arms.
        # Spend-only, for the SUBMITTED address — the
        # per-account RISK bucket deliberately stays out of this gate (see
        # the comment above), so nobody can arm a challenge against a
        # stranger by guessing at their login here.
        if not turnstile.spend_unlock(email_in,
                                      _unlock_proof(request, unlock_proof),
                                      ip):
            return HTMLResponse(
                todayview._env.get_template("forgot.html").render(
                    centered=True, title="Reset password", sent=False,
                    turnstile_key=turnstile.render_key(), turnstile_wait=True,
                    show_unlock=turnstile.enabled(),
                    error="Please complete the human check and try again."),
                status_code=403)
    email = email.strip().lower()
    with _control_conn() as conn:
        u = conn.execute("SELECT id FROM users WHERE email=%s",
                         (email,)).fetchone()
        token = None
        if u:
            # atomic check-and-mint: the per-account hourly cap is the only
            # thing bounding reset mail to one inbox, and a bare
            # count-then-insert would let concurrent requests each read under
            # the cap before any committed (the same race login_unlock guards).
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(hashtext("
                             "'oikonome:pwreset:' || %s))", (str(u["id"]),))
                if _reset_send_allowed(conn, u["id"]):
                    token = reset_mod.create_reset(conn, u["id"])
        if token:
            # deliver OUT-OF-BAND: a synchronous SMTP send is a timing
            # oracle for account existence
            import threading
            threading.Thread(target=_deliver_reset,
                             args=(email, token),
                             daemon=True).start()
    # identical response whether or not the account exists — no enumeration
    return HTMLResponse(todayview._env.get_template("forgot.html").render(
        centered=True, title="Reset password", sent=True, message=FORGOT_MSG))


UNLOCK_MSG = ("If that address exists, a sign-in link was sent. Open it, "
              "then sign in as usual.")


@app.get("/unlock", dependencies=[Depends(_not_demo_instance)])
def unlock_page(request: Request, token: str = ""):
    """The way past a human check the browser cannot answer.

    Without a token: the request form, for a user staring at a challenge
    they cannot answer. With one: follow it, which opens a short exemption
    for THAT ACCOUNT and sends them back to sign in normally.

    Deliberately carries no human check of its own — gating the escape
    hatch behind the very thing being escaped is a third locked door. The
    abuse it must not enable is mail-bombing, and that is capped per
    address in login_unlock, where a botnet's many IPs buy it nothing.
    """
    from fastapi.responses import HTMLResponse
    from . import todayview
    if not token:
        return HTMLResponse(todayview._env.get_template("unlock.html").render(
            centered=True, title="Sign-in help", sent=False))
    # PEEK only. Following here would burn the one-time token whenever
    # a mail scanner or prefetcher fetched the link — and the users this
    # hatch exists for (corporate proxies, locked-down browsers) are exactly
    # the ones whose mail is prescanned. The real use is the POST below.
    with _control_conn() as conn:
        row = login_unlock.peek(conn, token)
    if not row:
        return HTMLResponse(todayview._env.get_template("unlock.html").render(
            centered=True, title="Sign-in help", sent=False,
            error="That link has expired or was already used. "
                  "Request a new one below."), status_code=400)
    return HTMLResponse(todayview._env.get_template("unlock.html").render(
        centered=True, title="Sign-in help", confirm_token=token,
        email=row["email"]))


@app.post("/unlock/confirm", dependencies=[Depends(limit("unlock", 10, 3600)),
                                           Depends(_not_demo_instance)])
def unlock_confirm(request: Request, token: str = Form("")):
    """The explicit human action that actually spends the link — the only
    place the unlock's proof is handed out, because it is the only step
    that proves the mailbox. The confirming browser gets it as a cookie;
    the page shows its short form, the sign-in code, for the app."""
    from fastapi.responses import HTMLResponse
    from . import todayview
    with _control_conn() as conn:
        row = login_unlock.follow(conn, token)
    if not row:
        return HTMLResponse(todayview._env.get_template("unlock.html").render(
            centered=True, title="Sign-in help", sent=False,
            error="That link has expired or was already used. "
                  "Request a new one below."), status_code=400)
    # NOT a sign-in: no session is created here. The password (and any
    # second factor) is still required — that is the whole difference
    # between this and a magic link.
    resp = HTMLResponse(todayview._env.get_template("unlock.html").render(
        centered=True, title="Sign-in help", unlocked_code=row["code"],
        email=row["email"]))
    _set_unlock_cookie(resp, request, row["proof"], login_unlock.UNLOCK_TTL)
    # a sign-in code on the page: nothing about it may be cached or kept
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/unlock", dependencies=[Depends(limit("unlock", 5, 3600)),
                                   Depends(_not_demo_instance)])
def unlock_submit(request: Request, email: str = Form(..., max_length=EMAIL_MAX)):
    from fastapi.responses import HTMLResponse
    from . import todayview
    email = email.strip().lower()
    with _control_conn() as conn:
        u = conn.execute("SELECT id FROM users WHERE email=%s",
                         (email,)).fetchone()
        token = login_unlock.create(conn, u["id"]) if u else None
    if token:
        # out-of-band, like the reset mail: a synchronous send is a timing
        # oracle for account existence
        import threading
        threading.Thread(target=_deliver_unlock, args=(email, token),
                         daemon=True).start()
    # identical response whether the account exists, or existed and was over
    # its hourly cap — neither the prober nor the mail-bomber learns anything
    # Nothing usable goes back to the asker: anyone may ask for any
    # address, so only the confirm step (the mailbox) hands out the proof.
    return HTMLResponse(todayview._env.get_template("unlock.html").render(
        centered=True, title="Sign-in help", sent=True, message=UNLOCK_MSG))


def _reset_needs_recovery(conn, row) -> bool:
    """A password reset must not be the way around the second factor.
    reset.consume strips EVERY factor — passkeys and the TOTP secret alike
    (a hijacker may have planted either) — so without a second proof the
    reset would turn "I control the inbox" into "I own the account". For an
    account with any strong factor enrolled, the reset also takes one of
    the recovery codes that factor minted — the same step-up every other
    posture change demands. This holds for TOTP accounts as much as
    passkey-only ones: the secret does not survive the reset either.

    There are NO exemptions, and there is no second flavour of reset link.
    A waiver for links minted by the signup-reclaim door would have to rest
    on reading `verified_at` as "this household never proved a mailbox",
    and it does not mean that: `verified_at` can be empty on a
    long-established, fully verified household, so such a waiver would read
    a real, long-lived account as an unproven squat and let a reset strip every
    factor with no recovery code — whoever receives mail at the new address
    could then take it. The rule is unconditional, which is the only form
    of it that cannot be misread at a call site.
    """
    user_id = row["user_id"]
    u = conn.execute(
        "SELECT totp_secret, (SELECT count(*) FROM passkeys "
        "WHERE user_id = %s) AS n_pk FROM users WHERE id = %s",
        (user_id, user_id)).fetchone()
    if not u:
        return False
    if not (u["totp_secret"] or u["n_pk"]):
        return False
    # The one thing that stands in for the code: a cooling-off request
    # that has LANDED. It was asked for from a reset page (inbox proven),
    # the account was told on every channel it has, a week passed, and
    # nobody cancelled it or signed in. That is not inbox control alone —
    # see auth/factor_reset.py — so the rule above still holds.
    from ..auth import factor_reset
    return factor_reset.matured(conn, user_id) is None


@app.get("/reset", dependencies=[Depends(_not_demo_instance)])
def reset_page(token: str = ""):
    from fastapi.responses import HTMLResponse
    from . import todayview
    with _control_conn() as conn:
        row = reset_mod.lookup_reset(conn, token)
        needs = bool(row) and _reset_needs_recovery(conn, row)
    if row is None:
        return HTMLResponse(todayview._env.get_template("reset.html").render(
            centered=True, title="Reset password", token=None,
            error="That reset link is invalid, expired, or already used."),
            status_code=400)
    return HTMLResponse(todayview._env.get_template("reset.html").render(
        centered=True, title="Reset password", token=token, error=None,
        needs_recovery=needs, support_email=support_email()))


@app.post("/reset", dependencies=[Depends(limit("reset", 10, 3600)),
                             Depends(_not_demo_instance)])
def reset_submit(token: str = Form(...), password: str = Form(...),
                 recovery_code: str = Form("")):
    from fastapi.responses import HTMLResponse, RedirectResponse
    from . import todayview
    # Three short checkouts rather than one long one: the slow parts of a
    # reset — the breached-password lookup (a network call on hosted) and
    # the argon2 hash — run with no control connection held, because that
    # pool is the one every request's session lookup draws from.
    with _control_conn() as conn:
        row = reset_mod.lookup_reset(conn, token)
        needs = bool(row) and _reset_needs_recovery(conn, row)
    if row is None:
        return HTMLResponse(
            todayview._env.get_template("reset.html").render(
                centered=True, title="Reset password", token=None,
                error="That reset link is invalid, expired, or already "
                      "used."), status_code=400)
    err = passwords.password_error(password)
    if err:
        return HTMLResponse(
            todayview._env.get_template("reset.html").render(
                centered=True, title="Reset password", token=token,
                error=err.capitalize() + ".", needs_recovery=needs,
                support_email=support_email()),
            status_code=400)
    # Hashed before the recovery code is redeemed: a busy hasher answers
    # 503 "try again", and a retry must find the code it carried still
    # unused — redeemed first, the code would be gone for good while
    # nothing was reset, and the retry would be told it did not match.
    new_hash = passwords.hash_password(password)
    # the code is redeemed BEFORE the reset consumes anything: a wrong
    # code leaves the link live (the person can try another code), and
    # a right one is burned exactly like it would be at sign-in
    from ..auth import recovery
    slot = None
    if needs and recovery_code:
        # the code's slot is taken before it is checked, as at sign-in —
        # from the reset link's own plain budget, not the escalating
        # sign-in lock (see security.reserve_reset_guess): the mailbox must
        # be able to reset while that lock holds
        slot = security.reserve_reset_guess(row["email"])
        if slot is None:
            left = (security.reset_lock_remaining(row["email"])
                    or security._RESET_FAIL_WINDOW)
            return HTMLResponse(
                todayview._env.get_template("reset.html").render(
                    centered=True, title="Reset password", token=token,
                    needs_recovery=True, support_email=support_email(),
                    error="Too many recovery codes tried on this link — "
                          f"try again in {security.wait_words(left)}."),
                status_code=429,
                headers={"Retry-After": str(int(left) + 1)})
    if needs:
        with _control_conn() as conn:
            redeemed = recovery.redeem(conn, row["user_id"],
                                       recovery_code or "")
        if not redeemed:
            if recovery_code:
                # the mailbox is the first factor here; a wrong code is a
                # guess at the second, counted as one at sign-in is — the
                # kept slot is the account-lock count
                security.record_auth_failure(
                    security.current_ip() or "-", row["email"],
                    route="reset")
            return HTMLResponse(
                todayview._env.get_template("reset.html").render(
                    centered=True, title="Reset password", token=token,
                    needs_recovery=True, support_email=support_email(),
                    error="This account has a second factor, so the reset "
                          "also needs one of its recovery codes — that one "
                          "did not match."), status_code=401)
    # a right code is not a guess: its slot goes back
    security.release_login_guess(slot)
    from ..auth import factor_reset

    def still_needs_no_code(tx) -> bool:
        # `needs` was read before the slow part of this request, and a
        # code-less reset rests on it. Re-prove it here, inside the
        # transaction that strips the factors: either the landed
        # request is still live and is spent now, or the account still
        # has no factor at all. Otherwise the owner cancelled (or
        # enrolled) in the gap, and the reset must stop.
        if factor_reset.claim_matured(tx, row["user_id"]):
            return True
        return not _reset_needs_recovery(tx, row)

    with _control_conn() as conn:
        try:
            ok = reset_mod.consume(
                conn, row["id"], row["user_id"], new_hash,
                gate=None if needs else still_needs_no_code)
        except reset_mod.SecondProofWithdrawn:
            return HTMLResponse(
                todayview._env.get_template("reset.html").render(
                    centered=True, title="Reset password", token=token,
                    needs_recovery=True, support_email=support_email(),
                    error="This account has a second factor, so the reset "
                          "also needs one of its recovery codes."),
                status_code=401)
        if not ok:
            return HTMLResponse(
                todayview._env.get_template("reset.html").render(
                    centered=True, title="Reset password", token=None,
                    error="That reset link is invalid, expired, or already "
                          "used."), status_code=400)
        # a code-less reset spent its landed request inside the gate; a
        # coded reset on an account with a request still cooling cancels
        # the clock too — whoever holds a code does not need the door
        if needs:
            factor_reset.cancel_for_user(conn, row["user_id"], reason="reset")
    # the password a second-factor lock was holding off no longer works
    security.lift_login_lock(row["email"])
    return RedirectResponse("/login?reset=1", status_code=303)


# ---- lost everything: the cooling-off reset ----------------------------


def _recover_page(**ctx):
    from fastapi.responses import HTMLResponse
    from . import todayview
    status = ctx.pop("status", 200)
    return HTMLResponse(todayview._env.get_template("recover.html").render(
        centered=True, title="Account recovery", support_email=support_email(),
        **ctx), status_code=status)


@app.post("/recover", dependencies=[Depends(limit("recover", 5, 3600)),
                                Depends(_not_demo_instance)])
def recover_request(request: Request, token: str = Form(...)):
    """Start the cooling-off clock. The proof of the inbox is the live
    reset token the person is holding — this door opens only from the
    reset page that just demanded a recovery code they do not have. The
    reset link itself is left live and unused: it expires on its own hour,
    and consuming it here would take the password hostage for a week."""
    from ..auth import factor_reset
    from .security import client_ip
    with _control_conn() as conn:
        row = reset_mod.lookup_reset(conn, token)
        if row is None:
            return _recover_page(
                state="bad_link", status=400,
                error="That reset link is invalid, expired, or already used. "
                      "Request a new one and start again.")
        if not _reset_needs_recovery(conn, row):
            # nothing to cool off — the reset works as it is, either because
            # the account has no factor or because an earlier request has
            # already landed (asking again must not restart THAT clock)
            landed = factor_reset.matured(conn, row["user_id"]) is not None
            return _recover_page(state="landed" if landed else "not_needed",
                                 token=token)
        try:
            req, cancel = factor_reset.request(conn, row["user_id"],
                                               ip=client_ip(request))
        except HTTPException as e:
            # an email change undone days ago holds this door shut: the
            # person asked from a page, so the reason is shown on that page
            if (isinstance(e.detail, dict)
                    and e.detail.get("error") == "recently_reverted"):
                return _recover_page(error=e.detail["message"], status=403)
            raise
        u = conn.execute("SELECT tenant_id FROM users WHERE id=%s",
                         (row["user_id"],)).fetchone()
    import threading
    threading.Thread(target=_deliver_factor_reset_notice,
                     args=(row["email"], str(u["tenant_id"]), req["lands_at"],
                           cancel), daemon=True).start()
    return _recover_page(state="requested", lands_at=req["lands_at"])


@app.get("/recover/cancel", dependencies=[Depends(_not_demo_instance)])
def recover_cancel_page(token: str = ""):
    """The mailed link lands here side-effect-free (mail scanners follow
    links); the cancel itself is the explicit POST below."""
    from ..auth import factor_reset
    with _control_conn() as conn:
        row = factor_reset.lookup_cancel(conn, token)
    if row is None:
        return _recover_page(
            state="cancel_gone", status=400,
            # a third case: the link is sound but the wait it announced
            # has passed. Saying only "already done its work" leaves the
            # person holding it with a refusal and no route forward, which
            # matters because this is the door back into a locked account.
            error="This link has already done its work, or the waiting "
                  "period it was sent for has passed, or the request it "
                  "belonged to is no longer pending. If a recovery is "
                  "still running, use the link in the most recent email "
                  "we sent you — or just sign in, which cancels it.")
    return _recover_page(state="cancel_confirm", token=token,
                         lands_at=row["lands_at"], email=row["email"])


@app.post("/recover/cancel", dependencies=[Depends(limit("recover", 30, 3600)),
                                       Depends(_not_demo_instance)])
def recover_cancel(token: str = Form("")):
    from ..auth import factor_reset
    with _control_conn() as conn:
        row = factor_reset.cancel_by_token(conn, token)
    if row is None:
        return _recover_page(
            state="cancel_gone", status=400,
            # a third case: the link is sound but the wait it announced
            # has passed. Saying only "already done its work" leaves the
            # person holding it with a refusal and no route forward, which
            # matters because this is the door back into a locked account.
            error="This link has already done its work, or the waiting "
                  "period it was sent for has passed, or the request it "
                  "belonged to is no longer pending. If a recovery is "
                  "still running, use the link in the most recent email "
                  "we sent you — or just sign in, which cancels it.")
    return _recover_page(state="cancelled")


@app.post("/api/recovery/cancel-pending",
          dependencies=[Depends(limit("recover_cancel_pending", 30, 3600))])
@documented(response=auth_shapes.RecoveryCancelled)
def recover_cancel_pending(user: dict = Depends(current_user)):
    """Stop a factor-clearing recovery from inside the app.

    The notice for a pending recovery tells the account to sign in or use
    the mailed link. Someone who is ALREADY signed in — an open browser, the
    phone app — makes no new sign-in, and the mailed link is in the very
    inbox the request may have come from; without this door the one person
    the notice reaches is sent to a screen with no way to stop the clock.

    Deliberately NOT the automatic effect of using a session: someone who
    really has lost every factor may still have an old tab open, and its
    background polling would cancel their own recovery forever. A click
    is a person saying "that was not me". Cancelling is the safe
    direction, so no step-up: the worst a stolen session can do here is
    keep the account's factors where they are."""
    if user.get("script_token"):
        raise HTTPException(403, "a script token cannot act on the account")
    demoguard.deny_shared_login(user)
    from ..auth import factor_reset
    with _control_conn() as conn:
        n = factor_reset.cancel_for_user(conn, user["user_id"],
                                         reason="in-app")
    return {"ok": True, "cancelled": n}


# Where a security notice's web push opens: the Security section, which
# holds the pending-recovery cancel. Bare /app/settings opens the first
# section on a wide screen, which says nothing about it.
_SECURITY_SETTINGS_URL = "/app/settings/security"


def _security_fan_out(email: str, tenant_id, title: str, short: str, *,
                      neutral: str | None = None,
                      what: str = "security") -> None:
    """Carry an account-security notice to the account's push channels and
    the household's verified SMS number. NEVER raises.

    Push goes to THIS account's own browsers and devices. Only it can act
    on the notice, and the rest of the household reading about someone
    else's factors would take it as an attack on their own account.

    `neutral`, when given, is the household fallback: with no push
    destination of its own the household's devices get that line instead,
    and the SMS carries it whenever the account is not the sole owner's.
    That is for a notice whose silence is the worse answer (a recovery
    still able to land). Without it, a notice about a change already made
    reaches the account's own devices and, only for the sole owner, the
    owner's phone — the mail to the account address is the main channel."""
    sole_owner = False
    try:
        from ..auth import device_tokens as _devices
        from ..notify import push as _push
        from ..notify import push_native as _native
        own_web = own_native = False
        muted_ids: list = []
        # Who to tell is read here; the sends below open their own
        # connections only around their database steps. Each push waits on
        # an outside service, and holding a control connection across them
        # takes it from every signed-in request's session check.
        with _control_conn() as cc:
            me = cc.execute(
                "SELECT id, role FROM users WHERE tenant_id=%s "
                "AND lower(email)=lower(%s)", (tenant_id, email)).fetchone()
            if me is not None:
                sole_owner = me["role"] == "owner" and cc.execute(
                    "SELECT count(*) AS n FROM users WHERE tenant_id=%s "
                    "AND role='owner'", (tenant_id,)).fetchone()["n"] == 1
                own_web = cc.execute(
                    "SELECT 1 FROM push_subscriptions WHERE tenant_id=%s "
                    f"AND user_id=%s AND {_push.LIVE} LIMIT 1",
                    (tenant_id, me["id"])).fetchone() is not None
                own_native = bool(_devices.push_targets(cc, tenant_id,
                                                        me["id"]))
            if neutral is not None:
                # The household send skips anyone who turned the
                # household's push off (users.push_muted). That switch is
                # for the daily verdict, alerts and reports; a warning that
                # a reset can still land is not one of them, so each muted
                # person is reached by name, which the mute never filters.
                muted_ids = [r["id"] for r in cc.execute(
                    "SELECT id FROM users WHERE tenant_id=%s AND push_muted",
                    (tenant_id,)).fetchall()]
        if own_web:
            _push.send_tenant(None, tenant_id, title, short,
                              url=_SECURITY_SETTINGS_URL,
                              user_id=me["id"], connect=_control_conn)
        if own_native:
            _native.send_security(None, tenant_id, user_id=me["id"],
                                  connect=_control_conn)
        # A browser subscription on the account is not proof the
        # account's owner will see it: whoever held the session could
        # have added their own browser. So only the account's own
        # phones stand in for the household notice; without one, the
        # household's devices get the neutral line as well.
        if neutral is not None and not own_native:
            _push.send_tenant(None, tenant_id, "Security notice", neutral,
                              url=_SECURITY_SETTINGS_URL,
                              connect=_control_conn)
            # the rest of the household gets the plain alert, never the
            # security event: the relay's line for that one speaks of "your
            # account" and its tap opens the reader's own Security screen,
            # where nothing of theirs is pending
            _native.send_tenant(None, tenant_id, "alert",
                                connect=_control_conn)
            for uid in muted_ids:
                _push.send_tenant(None, tenant_id, "Security notice", neutral,
                                  url=_SECURITY_SETTINGS_URL, user_id=uid,
                                  connect=_control_conn)
                _native.send_tenant(None, tenant_id, "alert", user_id=uid,
                                    connect=_control_conn)
    except Exception:                                    # noqa: BLE001
        log.warning("%s push notice failed", what, exc_info=True)
    if neutral is None and not sole_owner:
        return
    try:
        from ..engine import budget
        from ..notify import sms as _sms
        tconn = tenancy.tenant_connect(tenant_id)
        try:
            phone = budget.load_config(tconn).get("notify_phone")
        finally:
            tconn.close()
        # An account-security notice to a number an owner verified; not
        # one of the opt-in summary programs. The number is the owner's
        # phone, so it carries the full notice only when the account is
        # the sole owner's; for anyone else (a co-owner, a member) it
        # carries the neutral line, which still tells the household's
        # owner to look.
        if isinstance(phone, dict) and phone.get("verified") \
                and phone.get("number"):
            _sms.send(phone["number"], short if sole_owner else neutral)
    except Exception:                                    # noqa: BLE001
        log.warning("%s SMS notice failed", what, exc_info=True)


def _not_you_line() -> str:
    return (f"write to {support_email()} straight away." if support_email()
            else "tell whoever runs this instance straight away.")


# What each account-security change is called in its notice. The sentence
# is what the person did (or someone holding their session did); the
# advice after it is the same for all of them.
_SECURITY_CHANGES = {
    "password": "The password on your Oikonome account was changed.",
    "totp_enrolled": "An authenticator app was set up as a sign-in code "
                     "for your Oikonome account.",
    "totp_replaced": "The authenticator app that gives your Oikonome "
                     "sign-in codes was replaced with a new one.",
    # the old printed sheet dies with the authenticator it stood in for
    "totp_replaced_reissued": "The authenticator app that gives your "
                              "Oikonome sign-in codes was replaced with a "
                              "new one, and a new set of recovery codes "
                              "was made: the old ones no longer work.",
    "totp_disabled": "Sign-in codes from an authenticator app were turned "
                     "off on your Oikonome account.",
    "passkey_added": "A passkey was added to your Oikonome account.",
    "passkey_enrolled": "A passkey was added to your Oikonome account.",
    "passkey_removed": "A passkey was removed from your Oikonome account.",
    "recovery_codes": "A new set of recovery codes was made for your "
                      "Oikonome account, and the old ones no longer work.",
    # a factor removed while another stays voids the printed sheet too:
    # the owner must learn here that the codes they kept are dead
    "totp_disabled_reissued": "Sign-in codes from an authenticator app "
                              "were turned off on your Oikonome account, "
                              "and a new set of recovery codes was made: "
                              "the old ones no longer work.",
    "passkey_removed_reissued": "A passkey was removed from your Oikonome "
                                "account, and a new set of recovery codes "
                                "was made: the old ones no longer work.",
    # hosted, when the change is asked for: the rotation happens then, and
    # withdrawing the request would leave nothing pending to notice it by
    "email_change_requested": "A new sign-in email was asked for on your "
                              "Oikonome account. The address you sign in "
                              "with stays the same until the new one is "
                              "confirmed, but passkeys on the account were "
                              "removed now, except one that is its only "
                              "second factor.",
    "email_change_requested_reissued": "A new sign-in email was asked for "
                              "on your Oikonome account, and a new set of "
                              "recovery codes was made: the old ones no "
                              "longer work. The address you sign in with "
                              "stays the same until the new one is "
                              "confirmed, but passkeys on the account were "
                              "removed now, except one that is its only "
                              "second factor.",
    "password_reissued": "The password on your Oikonome account was "
                         "changed, and a new set of recovery codes was "
                         "made: the old ones no longer work.",
    # credential-grade acts that are not sign-in factors: each hands out,
    # or takes in, something that reaches the household's data
    "api_token_created": "A script access token was made for your Oikonome "
                         "account.",
    "connections_exported": "The connection credentials on your Oikonome "
                            "account were exported to a sealed file.",
    "connections_imported": "A connections file was imported into your "
                            "Oikonome account; it can change where AI and "
                            "mail settings send data.",
    "ai_route_changed": "The AI service your Oikonome household sends its "
                        "transactions, receipts and questions to was "
                        "changed in Settings.",
    "ai_route_restored": "The AI service your Oikonome household sends its "
                         "transactions, receipts and questions to was "
                         "changed by restoring an exported archive.",
    # not a change: the one sign that the password is known to someone
    "second_factor_failed": "Someone signed in to your Oikonome account "
                            "with its password and then failed the second "
                            "step (the sign-in code) again and again, so "
                            "signing in with the password is paused for a "
                            "while. A password reset (“Forgot password” on "
                            "the sign-in page) still works while it is "
                            "paused, and lifts the pause.",
    # the same sign from inside a signed-in session: someone holding it
    # tried to confirm a sensitive change and kept failing
    "step_up_failed": "Someone using a signed-in browser or device on your "
                      "Oikonome account tried again and again to confirm "
                      "it is you (the password, sign-in code or passkey "
                      "asked before a sensitive change) and failed, so "
                      "that browser or device cannot confirm for a while.",
}

# The changes whose door leaves the account's other sign-ins as they were
# (a passkey added beside a factor, or removed without a reissue), so
# their notice does not claim a sign-out that never happened.
_KEEPS_OTHER_SIGN_INS = frozenset({"passkey_added", "passkey_removed",
                                   "api_token_created",
                                   "connections_exported",
                                   "connections_imported",
                                   "ai_route_changed",
                                   "ai_route_restored",
                                   "second_factor_failed",
                                   "step_up_failed"})


def _deliver_security_notice(email: str, tenant_id, change: str) -> None:
    """Tell the account, at its own address, that one of its sign-in
    credentials just changed. A change made from a hijacked session is
    otherwise silent: the owner finds out only when a sign-in fails. No
    link in it — the remedy is a reset, which the person starts from the
    sign-in page they already know, never from a mail. NEVER raises."""
    from . import report as _report
    first = _SECURITY_CHANGES.get(change)
    if not first or not email:
        return
    from ..notify import mailkit
    signed_out = ("" if change in _KEEPS_OTHER_SIGN_INS else
                  " Other signed-in browsers and devices were signed out.")
    smtp = _smtp_for(email, tenant_id)
    sent = False
    if smtp and smtp["configured"]:
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading="Security change on your account",
                paragraphs=[f"{first}{signed_out}",
                            "If this was you, there is nothing to do."],
                not_you="If it was NOT you, open Oikonome and choose "
                        "Forgot password on the sign-in page to set a new "
                        "password now, then " + _not_you_line()),
                _login_face(email, tenant_id))
            _report.send("Security change on your account — Oikonome", plain,
                         html, [email], smtp=smtp, bcc=False)
            sent = True
        except Exception:                                # noqa: BLE001
            log.exception("security notice (%s) to %s failed", change, email)
    if not sent:
        log.warning("security change (%s) on %s: no mail sent", change, email)
    _security_fan_out(email, tenant_id, "Security change",
                      "Oikonome: " + first + " Not you? Reset your password.",
                      what="security-change")


def _reaper_day_counts() -> dict:
    from ..jobs import reaper as _reaper
    try:
        return _reaper.client_day_counts()
    except Exception:                            # noqa: BLE001
        return {}


def _notify_security_change(user: dict, change: str) -> None:
    """Hand the notice to a daemon thread, after the change committed: the
    response must not wait on a relay, and must not vary with it."""
    import threading
    threading.Thread(target=_deliver_security_notice,
                     args=(user.get("email") or "", user.get("tenant_id"),
                           change), daemon=True).start()


def _notify_second_factor_lockout(email: str) -> None:
    """security.reserve_login_guess calls this when the second-factor lock
    trips after a verified password (at most once a day per account): the
    owner hears that the password is known, on the security notice's
    channels. Off the request, like every security notice. NEVER raises."""
    import threading

    def _run():
        addr = (email or "").strip().lower()
        try:
            with _control_conn() as c:
                row = c.execute("SELECT tenant_id FROM users WHERE email=%s",
                                (addr,)).fetchone()
        except Exception:                                # noqa: BLE001
            log.exception("second-factor lockout notice: account lookup "
                          "failed")
            return
        if row:
            _deliver_security_notice(addr, row["tenant_id"],
                                     "second_factor_failed")
    threading.Thread(target=_run, daemon=True).start()


security.on_second_factor_lockout = _notify_second_factor_lockout


def _notify_step_up_lockout(user_id: str) -> None:
    """security calls this when a credential's step-up lock trips (at most
    once a day per user): the account the confirmations were asked of gets
    the failed sign-in's notice, on the same channels and under the same
    rules (_deliver_security_notice). Off the request. NEVER raises."""
    import threading

    def _run():
        try:
            with _control_conn() as c:
                row = c.execute(
                    "SELECT email, tenant_id FROM users WHERE id::text = %s",
                    (str(user_id or ""),)).fetchone()
        except Exception:                                # noqa: BLE001
            log.exception("step-up lockout notice: account lookup failed")
            return
        if row and row["email"]:
            _deliver_security_notice(row["email"], row["tenant_id"],
                                     "step_up_failed")
    threading.Thread(target=_run, daemon=True).start()


security.on_step_up_lockout = _notify_step_up_lockout


def _deliver_email_change_notice(old_email: str, new_email: str, tenant_id,
                                 token: str | None) -> None:
    """Tell the address the account just LEFT that it left, with the one
    link that undoes it (none when that address was never verified: it is
    told, but has no say). The old inbox is the one place a hijacker who
    moved the account cannot silence. The new address is shown masked:
    whoever reads the old inbox learns enough to recognise the change, not
    the account's new login name. Same link doctrine as the reset mail —
    a pinned base URL or no link in the mail, the log line as the
    link's delivery when it cannot be mailed. NEVER raises."""
    from ..auth import email_revert
    from . import report as _report
    path = f"/account/email-revert?token={token}"
    shown = email_revert.mask(new_email)
    hours = int(email_revert.REVERT_TTL.total_seconds() // 3600)
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    smtp = _smtp_for(old_email, tenant_id)
    configured = bool(smtp and smtp["configured"])
    mailed = maybe_mailed = False
    if token is not None and configured and not base:
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived email-revert link")
    from ..notify import mailkit
    changed = ["The sign-in email of the Oikonome account that used this "
               "address was changed to ", mailkit.bold(shown),
               ". This address no longer signs in to it."]
    heading = "Your sign-in email was changed"
    # this address's own choice of format moved to the new address with
    # the person, so the face is the one read before that move
    face = _face_before_move.get() or _login_face(old_email, tenant_id)
    if token is not None and configured and base:
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading=heading,
                paragraphs=[
                    changed, "If this was you, there is nothing to do.",
                    "If it was NOT you, put the account back on this "
                    "address. That signs every browser and device out and "
                    "sends a password reset here."],
                action=("Put the account back on this address",
                        f"{base}{path}"),
                after=[f"The link is valid for {hours} hours and works "
                       "once.", "Then " + _not_you_line()]),
                face)
            _report.send("Your sign-in email was changed — Oikonome", plain,
                         html, [old_email], smtp=smtp, bcc=False)
            mailed = True
        except Exception as e:                           # noqa: BLE001
            # a failure during or after the hand-over may still have
            # delivered the link mail; the plain notice must not follow it
            maybe_mailed = bool(getattr(e, "maybe_delivered", False))
            log.exception("email-change notice to %s failed; logging the "
                          "revert link instead", old_email)
    if configured and not mailed and not maybe_mailed:
        # No link could go out (never-verified address, no pinned public
        # address, or the link mail failed): the old inbox is still told,
        # because it is the one place a hijacker cannot silence. When a
        # revert link exists it is in the log, so whoever runs the
        # instance can hand it over.
        ask = (f" Ask them for the link that puts the account back on "
               f"this address (valid {hours} hours, one use)."
               if token is not None else "")
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading=heading,
                paragraphs=[
                    changed,
                    "If this was you, there is nothing to do. If it was "
                    "NOT you, " + _not_you_line() + ask]),
                face)
            _report.send("Your sign-in email was changed — Oikonome",
                         plain, html, [old_email], smtp=smtp, bcc=False)
        except Exception:                                # noqa: BLE001
            log.exception("email-change notice to %s failed", old_email)
    if token is not None and not mailed:
        _log_link("email-change revert link", old_email, path)
    _security_fan_out(new_email, tenant_id, "Sign-in email changed",
                      f"Oikonome: your sign-in email was changed to "
                      f"{shown}. Not you? Use the link sent to your old "
                      f"address.", what="email-change")


def _deliver_email_reverted_notice(gone_email: str, tenant_id) -> None:
    """The address the account was moved TO hears that it was moved back:
    if the change was the owner's own (away from an inbox someone else
    reads), this is how they learn that inbox undid it. NEVER raises."""
    from . import report as _report
    from ..notify import mailkit
    smtp = _smtp_for(gone_email, tenant_id)
    if smtp and smtp["configured"]:
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading="Your sign-in email was changed back",
                paragraphs=[
                    "The Oikonome account that used this address was moved "
                    "back to its previous sign-in email, using the link "
                    "sent there, and every browser and device was signed "
                    "out. This address no longer signs in to it."],
                not_you="If you did not expect this, " + _not_you_line()),
                # this address no longer belongs to the account and its
                # choices went back with the person: the face it had
                # before that, or the household's theme when none was read
                _face_before_move.get() or _tenant_face(tenant_id))
            _report.send("Your sign-in email was changed back — Oikonome",
                         plain, html, [gone_email], smtp=smtp, bcc=False)
            return
        except Exception:                                # noqa: BLE001
            log.exception("email-revert notice to %s failed", gone_email)
    log.warning("sign-in email of an account on %s reverted (no mail sent)",
                gone_email)


def _deliver_factor_cleared_notice(email: str) -> None:
    """After the operator clears an account's second factor: the account is
    told, so a clear the person did not ask for is not silent. NEVER
    raises; mail-less installs log the fact."""
    from . import report as _report
    from ..notify import mailkit
    smtp = _smtp_for(email)
    # the page that mails a reset link, never a token: safe to put in a
    # notice, and only under the pinned origin, as every mailed link is.
    # A mail that tells the person to reset carries the way to do it.
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    forgot = f"{base}/forgot" if base else ""
    if smtp and smtp["configured"]:
        try:
            plain, html = mailkit.render(mailkit.Message(
                heading="Your second factor was removed",
                paragraphs=[
                    "The second factor on your Oikonome account — "
                    "authenticator, passkeys and recovery codes — was "
                    "removed by the instance operator, and every signed-in "
                    "session and device was signed out.",
                    "If you asked for this, reset your password to set a "
                    "new one (no code is needed now), then enrol a new "
                    "authenticator." if forgot else
                    "If you asked for this, use Forgot password on the "
                    "sign-in page to set a new password (no code is needed "
                    "now), then enrol a new authenticator."],
                action=("Reset your password", forgot) if forgot else None,
                after=(["You will be sent a link to choose a new "
                        "password."] if forgot else []),
                not_you="If you did NOT ask for this, " + _not_you_line()),
                _login_face(email))
            _report.send("Your second factor was removed — Oikonome", plain,
                         html, [email], smtp=smtp, bcc=False)
            return
        except Exception:                                # noqa: BLE001
            log.exception("second-factor-cleared notice to %s failed", email)
    log.warning("second factor cleared for %s (no mail sent)", email)


def _deliver_factor_reset_notice(email: str, tenant_id: str, lands_at,
                                 cancel_token: str) -> None:
    """Tell the account, on every channel it has, that a factor-clearing
    reset is coming and how to stop it. Email carries the cancel link;
    push and SMS carry the fact and point at the mail. NEVER raises —
    out-of-band, like every other notice; a channel that is not configured
    is simply skipped, and the mail-less fallback is the server log."""
    when = lands_at.strftime("%b %d, %Y at %H:%M UTC")
    path = f"/recover/cancel?token={cancel_token}"
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    from . import report as _report
    smtp = _smtp_for(email)
    mailed = False
    if smtp and smtp["configured"] and base:
        try:
            from ..notify import mailkit
            plain, html = mailkit.render(mailkit.Message(
                heading="Account recovery requested",
                paragraphs=[
                    "Someone holding a password-reset link for this "
                    "Oikonome account said they have lost the authenticator "
                    "and the recovery codes too, and asked for a reset that "
                    "removes them.",
                    [mailkit.bold("Nothing has changed yet."),
                     " That reset becomes possible on ", mailkit.bold(when),
                     ". If this was you, nothing to do — request a fresh "
                     "reset link after that date and it will work without "
                     "a code."],
                    "If this was NOT you, cancel it with one click (or "
                    "simply sign in, which also cancels it)."],
                action=("Cancel the reset", f"{base}{path}")),
                _login_face(email, tenant_id))
            _report.send("Account recovery requested — Oikonome", plain,
                         html, [email], smtp=smtp, bcc=False)
            mailed = True
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("factor-reset notice to %s failed; logging the "
                          "cancel link instead", email)
    if not mailed:
        _log_link("factor-reset cancel link", email, path)
    short = (f"Oikonome: a reset that removes your authenticator and "
             f"recovery codes was requested and lands {when}. Not you? "
             f"Cancel it in Settings, or with the link in the email we sent.")
    neutral = ("Oikonome: a security action on a household account needs "
               "attention. Open Settings to check it.")
    _security_fan_out(email, tenant_id, "Account recovery requested",
                      short, neutral=neutral, what="factor-reset")


# ---- signup page + email verification -----------------------------


def _verification_message(url: str):
    """The confirmation mail. Super simple, the invite mail's shape: a
    heading, one sentence, one button, one sentence of reassurance. It
    deliberately does NOT explain what the daily verdict will be — that
    belongs in the app's setup wizard, which the person is about to walk
    through, not between them and the link. Clicking the link IS the
    confirmation (no button on the other side)."""
    from ..notify import mailkit
    return mailkit.Message(
        heading="Confirm your email",
        paragraphs=["Confirm this address to finish setting up your "
                    "Oikonome account."],
        action=("Confirm your email address", url),
        after=["The link is valid for 7 days and works once."],
        not_you="If you did not open an Oikonome account, ignore this "
                "mail; the address is never confirmed without the link.")


# How many reclaim mails one ADDRESS may receive per hour, whatever IP asks.
# The route's only throttle is the signup limit (_SIGNUP_PER_IP), which
# security.limit keys on (route, client IP) — so a distributed caller could mint an unbounded
# number of these into a chosen victim's inbox: the instance's sender
# reputation and mail allowance burnt, and a live one-hour link kept permanently fresh in an
# inbox the caller is hoping someone clicks. Every sibling mail door already
# carries this cap for the same reason (/forgot's _RESET_PER_HOUR,
# login_unlock's SEND_MAX_PER_HOUR). Counted off signup_reclaims, which
# already exists and is already keyed on the user, so it counts what was
# actually MINTED rather than what was asked for.
_RECLAIM_PER_HOUR = 3


def _reclaim_send_allowed(admin, user_id) -> bool:
    """False when this address has already been mailed its hourly quota.

    The caller must behave IDENTICALLY either way — the taken branch's 409
    is the same word for word — or the cap becomes an oracle for which
    addresses are sitting unconfirmed, the exact residual the shared 409
    exists to hide. Suppressing the mail also suppresses the MINT, so the
    link already in the inbox stays the live one instead of being burnt by
    a flood of new ones.

    The count runs in its own SAVEPOINT because the caller is inside
    signup's writing transaction and the very next statement mints the
    reclaim. A statement failure aborts the whole transaction in
    PostgreSQL, and catching it in Python does not un-abort it — so
    returning True from a bare except would have handed the caller a dead
    transaction, turning "the counter is broken, send the mail anyway" into
    a 500 on a door whose two answers must be indistinguishable. The
    savepoint is what makes fail-open actually mean fail-open.
    """
    try:
        with admin.transaction():
            n = admin.execute(
                "SELECT count(*) AS n FROM signup_reclaims "
                "WHERE user_id = %s "
                "AND created_at > now() - interval '1 hour'",
                (user_id,)).fetchone()["n"]
    except Exception:                                # noqa: BLE001
        log.warning("reclaim rate count failed; sending", exc_info=True)
        return True          # a counter failure must never block a real one
    if n >= _RECLAIM_PER_HOUR:
        log.warning("signup reclaim mail suppressed — %s already minted "
                    "for this address this hour", _RECLAIM_PER_HOUR)
        return False
    return True


def _deliver_reclaim(email: str, token: str) -> None:
    """Mail the link that finishes a signup for an address that exists
    but was never proven. The INSTANCE's mail settings only, never the
    existing row's tenant: that tenant may be the squatter's, and its
    SMTP relay would receive the very link that hands the address back.
    Same base-URL pin and log-line fallback as the reset mail. NEVER
    raises."""
    from . import spamdefense
    if spamdefense.recipient_blocked(email):
        return
    path = f"/signup/reclaim?token={token}"
    from . import report as _report
    smtp = None if DEV_MODE else _report._env_smtp()
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    if smtp and smtp["configured"] and base:
        url = f"{base}{path}"
        # The mail promises only what the door can always deliver: a page
        # that states its own act. Which act depends on what the existing
        # household holds, and that can change in the hour this link
        # lives — so the outcomes are listed, none of them is promised,
        # and the page (which re-derives the answer at the moment of the
        # click) is where the commitment is made. Every outcome named
        # here must be one the code actually performs — copy that promises
        # a road the door does not take is worse than no copy at all.
        try:
            from ..notify import mailkit
            plain, html = mailkit.render(mailkit.Message(
                heading="Finish creating your account",
                paragraphs=[
                    "Someone — probably you — started creating an Oikonome "
                    "account for this address, which already has an "
                    "unconfirmed one. Open the link to finish; you'll "
                    "choose your password as part of it, and the page says "
                    "exactly what it will do before you press anything."],
                action=("Finish creating your account", url),
                after=[
                    "The link is valid for 1 hour and works once.",
                    ["What finishing does depends on what that unconfirmed "
                     "account holds. If it holds nothing, finishing ",
                     mailkit.bold("replaces"), " it. If this address was "
                     "only added to someone else's household, it is ",
                     mailkit.bold("moved out"), " into a new, empty "
                     "household of your own, and that household's records "
                     "stay where they are. And if that unconfirmed account "
                     "holds ", mailkit.bold("anything at all"), " — "
                     "records, a subscription, or other people — the page "
                     "will not act: nothing is deleted and nothing is "
                     "handed over, and it tells you how to reach us "
                     "instead."]],
                not_you="If this wasn't you, ignore this mail; nothing "
                        "changes without the link."),
                # a fixed face: the existing row's household may be a
                # squatter's, and nothing of it is read here, its theme
                # included
                "dark")
            _report.send("Finish creating your account — Oikonome",
                         plain, html, [email], smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("reclaim email to %s failed; logging the link",
                          email)
    _log_link("signup reclaim link", email, path)


def _deliver_referral(inviter_tenant_id) -> None:
    """Hand a redeemed referral to the installed gate to settle. NEVER
    raises: this runs on a thread on behalf of a DIFFERENT tenant than
    the one signing up, and the redemption is already recorded, so a
    failure here is a delayed thank-you the nightly sweep retries — not
    anything the new account should ever hear about."""
    try:
        ext.gate.deliver_referral(inviter_tenant_id)
        log.info("referral delivery for %s done", inviter_tenant_id)
    except Exception:                                  # noqa: BLE001
        log.exception("referral delivery thread failed for %s",
                      inviter_tenant_id)


def _deliver_verification(email: str, token: str, tenant_id) -> None:
    """Email the verification link — the _deliver_reset doctrine: tenant
    SMTP (env fallback) via resolve_smtp, links only under a PINNED
    OIKONOME_BASE_URL (never a Host-derived origin), and the
    server-log line IS the delivery on a mail-less install. NEVER raises."""
    from . import spamdefense
    if spamdefense.recipient_blocked(email):
        log.info("skipping verification email to blocked recipient %s", email)
        return
    path = f"/verify-email?token={token}"
    from . import report as _report
    from ..notify import mailkit, mailstyle
    smtp = None
    # the face follows the same road as the relay: read from the household
    # where a connection is opened for it anyway, the default otherwise
    face = mailstyle.DARK
    if not DEV_MODE and env_flag("OIKONOME_HOSTED"):
        # hosted always sends through the operator's relay, and a household
        # created a moment ago has no relay of its own — so no database
        # connection is needed, and a busy pool cannot stop this mail.
        smtp = _report._env_smtp()
    elif not DEV_MODE:
        try:
            tc = tenancy.tenant_connect(tenant_id)
            try:
                smtp = _report.resolve_smtp(tc)
                try:
                    face = mailstyle.face_for(_stored_cfg(tc), email)
                except Exception:                # noqa: BLE001
                    face = mailstyle.DARK
            finally:
                tc.close()
        except Exception:                        # noqa: BLE001
            # the household's relay could not be read (pool starved, the
            # database refusing connections): the operator's relay still
            # carries the mail. Said loudly — an unsent confirmation leaves
            # a signup half-finished with nothing on screen to show it.
            log.exception("verification email to %s: could not read the "
                          "household's mail settings; using the operator "
                          "relay", email)
            smtp = _report._env_smtp()
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    if smtp and smtp["configured"] and not base:
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived verification link")
    if smtp and smtp["configured"] and base:
        url = f"{base}{path}"
        try:
            plain, html = mailkit.render(_verification_message(url), face)
            _report.send("Confirm your email — Oikonome",
                         plain, html, [email], smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("verification email to %s failed; "
                          "logging the link instead", email)
    _log_link("email verification link", email, path)


def _recipient_invite_message(url: str, inviter: str | None):
    """The invite mail — written for a person who did not ask for it.

    This is the only mail Oikonome sends to someone who has no account and
    may want nothing to do with one, so the shape is: say who is asking and
    what it is, in the first sentence; make declining as easy as accepting;
    claim nothing about them. It deliberately does NOT pitch the product —
    a person deciding whether to receive their partner's balances is not a
    lead, and treating them like one is how this becomes the kind of mail
    people report.

    The address is not enrolled by this message arriving. Nothing else is
    ever sent to it unless the link is opened."""
    from ..notify import mailkit
    asked = ([mailkit.bold(inviter), " invited you to receive their daily "
              "Oikonome summary."] if inviter else
             "You were invited to receive a household's daily Oikonome "
             "summary.")
    return mailkit.Message(
        heading="An invitation to a daily summary",
        paragraphs=[
            asked,
            "It's one short email each morning: are they on budget today, "
            "and the one number to hit if they're not. It contains their "
            "real balances and spending, so it only starts if you say yes."],
        action=("Say yes or no", url),
        after=["The link is valid for 14 days and works once.",
               "Until you answer, nothing else is sent to this address. "
               "There is no account to create, we don't track opens, and "
               "we never send marketing."],
        not_you="If you don't know who this is, ignore this email — one "
                "message is all that arrives.")


# What `_tenant_smtp` answers when the relay settings could not be READ:
# not "no mail here" (None), where a logged link is the delivery, but
# "unknown" — mail may well exist, so nothing may claim to have delivered.
SMTP_UNRESOLVED: dict = {"configured": False, "unresolved": True}


def smtp_unresolved(smtp) -> bool:
    return bool(smtp) and bool(smtp.get("unresolved"))


def _tenant_smtp(tenant_id):
    """Resolve a tenant's SMTP settings once, on one pooled connection.

    Every invite in a single save goes to the SAME tenant, so resolving
    per address buys nothing and costs one pooled checkout each. A
    failure to read them answers `SMTP_UNRESOLVED`, which no sender may
    read as a mail-less install."""
    if DEV_MODE:
        return None
    try:
        tc = tenancy.tenant_connect(tenant_id)
        try:
            return _report_mod().resolve_smtp(tc)
        finally:
            tc.close()
    except Exception:                            # noqa: BLE001
        log.exception("could not resolve SMTP settings for tenant %s",
                      tenant_id)
        return SMTP_UNRESOLVED


def _report_mod():
    from . import report as _report
    return _report


def _is_an_owner_address(email: str) -> bool:
    """Does any household on this instance have this address as an owner?
    Never raises; an unreadable answer reads as yes, so the caller skips a
    record that could hold someone's own mail rather than writing it."""
    try:
        with _control_conn() as c:
            return c.execute(
                "SELECT 1 FROM users WHERE lower(email)=lower(%s) "
                "AND role='owner' LIMIT 1", (email,)).fetchone() is not None
    except Exception:                            # noqa: BLE001
        log.exception("owner lookup failed for %s", email)
        return True


def record_unbuildable_link(email: str) -> None:
    """SMTP is configured but OIKONOME_BASE_URL is not, so no invitation
    link can be mailed. Record it the same way a refused send is recorded,
    so the row says "not arriving" and names the fix — Resend works once
    the base URL is set.

    The delivery record is shared by every send to the address and holds
    all of its scheduled mail. A missing base URL says nothing about the
    mailbox, and an account owner's own scheduled mail needs no link, so
    it is never recorded against an owner — in any household on the
    instance."""
    if _is_an_owner_address(email):
        return
    from ..notify import delivery as _delivery
    _delivery.record_failure(
        email, state="bouncing", bounce_type="Unconfigured",
        reason="OIKONOME_BASE_URL is not set, so the invitation "
               "link could not be built — set it and use Resend.")


def _deliver_recipient_invite(email: str, token: str, tenant_id,
                              inviter: str | None = None,
                              smtp: dict | None = None,
                              resolved: bool = False,
                              face: str | None = None) -> tuple[bool, str]:
    """Send one invite. Same out-of-band doctrine as _deliver_verification:
    tenant SMTP, links only under a PINNED OIKONOME_BASE_URL, the
    server-log line IS the delivery on a mail-less self-host, and it NEVER
    raises — a household must not fail to save its settings because a
    relay is down.

    Answers `(delivered, how)`, so Resend can tell the owner the truth:
    `(True, "sent")` when the relay took it, `(True, "logged")` on an
    install with no mail at all (the log line is the delivery there), and
    `(False, "blocked" | "no_mail" | "undelivered" | "error")` when
    nothing reached anyone — a blocked address, a link that cannot be
    built, a refusal, or relay settings that could not be read (the link
    is logged, but an install whose settings are unreadable is not one
    without mail, so the log line is no receipt).

    A refused send is recorded in the delivery state, which is what puts
    "not arriving" on the row in Settings instead of leaving the owner
    watching an invite that never had a chance.

    `smtp`/`resolved` let a caller sending several invites for one tenant
    resolve the settings once instead of once per address — `resolved=True`
    means "this IS the answer", including when it is None. `face` is the
    inviting household's designed face when the caller already knows it;
    otherwise it is read here. The invited address has no say in it yet,
    so it is never plain text."""
    from . import spamdefense
    if spamdefense.recipient_blocked(email):
        log.info("skipping recipient invite to blocked recipient %s", email)
        return False, "blocked"
    path = f"/recipient-invite?token={token}"
    _report = _report_mod()
    if not resolved:
        smtp = _tenant_smtp(tenant_id)
    if smtp_unresolved(smtp):
        _log_link("recipient invite link", email, path)
        return False, "error"
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    if smtp and smtp["configured"] and not base:
        # The refusal is right — a Host-derived link in outbound mail is a
        # forgery vector — but it must not be SILENT. Silently, the address
        # keeps the "invited" badge and the owner is told the invite was
        # sent, while the only copy of the link goes to the server log; on
        # an SMTP-configured install nobody reads that log, so the person
        # could never accept and never learn why.
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived invite link")
        record_unbuildable_link(email)
    if smtp and smtp["configured"] and base:
        url = f"{base}{path}"
        subject = (f"{inviter} invited you to their daily Oikonome summary"
                   if inviter else
                   "You've been invited to a daily Oikonome summary")
        try:
            from ..notify import mailkit
            plain, html = mailkit.render(
                _recipient_invite_message(url, inviter),
                face or _tenant_face(tenant_id))
            _report.send(subject, plain, html, [email], smtp=smtp, bcc=False)
            from ..notify import delivery as _delivery
            _delivery.note_accepted()
            return True, "sent"
        except Exception as exc:                 # noqa: BLE001
            log.exception("recipient invite to %s failed; "
                          "logging the link instead", email)
            from ..notify import delivery as _delivery
            _delivery.record_send_failure(email, exc)
            _log_link("recipient invite link", email, path)
            return False, "undelivered"
    _log_link("recipient invite link", email, path)
    if smtp and smtp["configured"]:
        # mail exists here, so a link in the log reaches nobody
        return False, "no_mail"
    return True, "logged"


def _invite_answered_or_unknown(token: str):
    """The page for a link that did not resolve to a live invitation.

    A spent link keeps its hash (see `recipient_invites.answered`), so the
    common case — someone re-opening their own invite mail — can be told what
    they already chose. Only a genuinely unknown or expired token falls
    through to the error page. A single message for the whole branch will
    not do: it would tell a recipient who had DECLINED to ask the household
    to add them again, which `invite()` will never act on.
    """
    from fastapi.responses import HTMLResponse
    from . import todayview
    from ..notify import recipient_invites
    tpl = todayview._env.get_template("recipient_invite.html")
    prev = recipient_invites.answered(token)
    if prev is not None:
        return HTMLResponse(tpl.render(
            title="Daily email", state=prev["state"], email=prev["email"],
            again=True))
    return HTMLResponse(
        tpl.render(title="Daily email", state="unknown",
                   error="That invitation link is invalid or expired."),
        status_code=400)


def _unsubscribe_page(state: str, email: str = "", token: str = "",
                      status: int = 200):
    from fastapi.responses import HTMLResponse
    from . import todayview
    return HTMLResponse(
        todayview._env.get_template("unsubscribe.html").render(
            title="Unsubscribe", state=state, email=email, token=token),
        status_code=status)


@app.get("/unsubscribe",
         dependencies=[Depends(limit("unsubscribe", 30, 3600))])
def unsubscribe_page(token: str = ""):
    """The footer link of every household email. PEEKS ONLY: a mail scanner
    that prefetches links must not silence a person who did nothing. The
    mute is the POST below — one button on this page."""
    from ..notify import unsubscribe as _unsub
    got = _unsub.parse(token)
    if got is None:
        return _unsubscribe_page("unknown", status=400)
    return _unsubscribe_page("confirm", email=got[1], token=token)


@app.post("/unsubscribe",
          dependencies=[Depends(limit("unsubscribe", 30, 3600))])
async def unsubscribe_act(request: Request):
    """Mute the address the token names, for every household email. Two
    callers: the button on the page above (form field `token`) and a mail
    client's own Unsubscribe button — RFC 8058 one-click, which POSTs
    `List-Unsubscribe=One-Click` to the header URL, token in the query.
    Both are a person pressing a button, so both act."""
    from ..notify import unsubscribe as _unsub
    token = request.query_params.get("token", "")
    form_token = ""
    try:
        form = await request.form()
        form_token = str(form.get("token") or "")
    except Exception:                                      # noqa: BLE001
        pass
    got = _unsub.parse(form_token or token)
    if got is None:
        return _unsubscribe_page("unknown", status=400)
    tid, email = got
    # the write runs off the event loop (a tenant checkout and an update)
    if not await run_in_threadpool(_unsub.apply, tid, email):
        return _unsubscribe_page("failed", email=email, status=503)
    return _unsubscribe_page("done", email=email)


def _act_page(state: str, *, sentence: str = "", button: str = "",
              email: str = "", token: str = "", status: int = 200):
    from fastapi.responses import HTMLResponse
    from . import todayview
    from ..notify import mailact
    from .report import mailable_base
    return HTMLResponse(
        todayview._env.get_template("mailact.html").render(
            title="From your email", state=state, sentence=sentence,
            button=button, email=email, token=token,
            app_base=mailable_base(), ttl_days=mailact.TTL_DAYS),
        status_code=status)


def _act_token(token: str):
    """`(statement, state)` — the parsed token, or the page state that
    explains why there is none."""
    from ..notify import mailact
    tok = mailact.parse(token)
    if tok is not None:
        return tok, None
    return None, ("expired" if mailact.expired(token) else "unknown")


@app.get("/act", dependencies=[Depends(limit("mailact", 60, 3600))])
def act_page(token: str = ""):
    """A button in the daily email. PEEKS ONLY: says what the button will
    do and shows it; a mail scanner that prefetches links must not confirm
    a bill for someone who did nothing. The change is the POST below."""
    from ..notify import mailact
    tok, bad = _act_token(token)
    if bad:
        return _act_page(bad, status=400)
    got = mailact.describe(tok)
    st = got["state"]
    return _act_page(st, sentence=got.get("sentence", ""),
                     button=got.get("button", ""), email=tok["email"],
                     token=token,
                     status=200 if st in ("confirm", "already") else
                     got.get("code", 403) if st == "blocked" else
                     403 if st == "forbidden" else
                     503 if st == "failed" else 400)


@app.post("/act", dependencies=[Depends(limit("mailact", 60, 3600))])
async def act_do(request: Request):
    """Do what the emailed button says — approve or reject a proposed
    bill, file an uncategorized charge, mute an alert — for the address
    the token names, if it still holds an owner or member account and
    that account may write right now (`write_refusal`)."""
    from ..notify import mailact
    form_token = ""
    try:
        form = await request.form()
        form_token = str(form.get("token") or "")
    except Exception:                                      # noqa: BLE001
        pass
    tok, bad = _act_token(form_token or request.query_params.get("token", ""))
    if bad:
        return _act_page(bad, status=400)
    # approving a bill from mail opens a tenant connection: off the loop
    got = await run_in_threadpool(mailact.apply, tok)
    st = got["state"]
    return _act_page(st, sentence=got.get("sentence", ""), email=tok["email"],
                     status=200 if st in ("done", "already") else
                     got.get("code", 403) if st == "blocked" else
                     403 if st == "forbidden" else
                     503 if st == "failed" else 400)


@app.get("/recipient-invite",
         dependencies=[Depends(limit("recipient_invite", 30, 3600))])
def recipient_invite_page(token: str = ""):
    """The invited person's landing page. PEEKS ONLY — see `lookup`: a mail
    scanner that prefetches this link must not be able to consent to
    someone's financial mail on their behalf, so both answers are the POST
    below (the same peek/act split as /verify-email)."""
    from fastapi.responses import HTMLResponse
    from . import todayview
    from ..notify import recipient_invites
    row = recipient_invites.lookup(token)
    if row is None:
        return _invite_answered_or_unknown(token)
    return HTMLResponse(
        todayview._env.get_template("recipient_invite.html").render(
            title="Daily email", state="invited", token=token,
            email=row["email"], invited_by=row["invited_by_email"]))


@app.post("/recipient-invite",
          dependencies=[Depends(limit("recipient_invite", 30, 3600))])
def recipient_invite_answer(token: str = Form(""), answer: str = Form("")):
    """Accept or decline. The two are one door because they are one
    decision, and because a decline that is harder to reach than an accept
    is not really an offer."""
    from fastapi.responses import HTMLResponse
    from . import todayview
    from ..notify import recipient_invites
    # An unrecognised answer is NOT treated as yes. Defaulting to accept
    # would mean any POST that reaches here without the button's value —
    # a replay, a rewriting proxy, a hand-rolled form — enrols somebody by
    # accident, which is the failure this whole feature exists to remove.
    # Declining is FINAL for both sides — `invite()` refuses to re-ask an
    # address that said no, deliberately, so that re-adding someone cannot
    # nag them. That makes a misclick unrecoverable by anyone: the person
    # cannot undo it and the household cannot fix it either. Accepting is
    # reversible (ask to be removed), so only this one gets a confirm step.
    if answer == "decline":
        from fastapi.responses import HTMLResponse as _HTML
        from ..notify import recipient_invites as _inv
        row = _inv.lookup(token)
        if row is None:
            return _invite_answered_or_unknown(token)
        return _HTML(todayview._env.get_template(
            "recipient_invite.html").render(
                title="Daily email", state="confirm_decline", token=token,
                email=row["email"], invited_by=row["invited_by_email"]))
    declining = answer == "decline_confirmed"
    row = None
    if answer in ("accept", "decline_confirmed"):
        row = (recipient_invites.decline(token) if declining
               else recipient_invites.accept(token))
    if row is None:
        return _invite_answered_or_unknown(token)
    if not declining:
        # someone just proved this mailbox receives mail and opened
        # a link from it — any bounce recorded against it is stale. Same
        # reasoning as /verify-email, and it matters more here: the invite
        # is the FIRST mail this address ever got from this instance, so a stale row
        # would pause the very cadence they just agreed to.
        from ..notify import delivery as _delivery
        _delivery.clear(row["email"])
    return HTMLResponse(
        todayview._env.get_template("recipient_invite.html").render(
            title="Daily email",
            state="declined" if declining else "accepted",
            email=row["email"]))


def _signup_needs_invite() -> bool:
    """Whether the signup FORM should ask for an invite code.

    The same condition /api/signup enforces, kept out of that handler so
    both read it. Left inside, opening signup (OIKONOME_OPEN_SIGNUP=1)
    lets anyone through the door while the page in front of it still says
    signup is invite-only and demands a code — and only a browser catches
    that, because the API says signup is open and only the rendered page
    disagrees."""
    return env_flag("OIKONOME_HOSTED") and not env_flag("OIKONOME_OPEN_SIGNUP")


@app.get("/signup", dependencies=[Depends(_not_demo_instance)])
def signup_page(invite: str = "", email: str = "", ref: str = ""):
    """Invite-landing page (the link `oikonome invite` prints). Hosted
    only — a self-hosted instance bootstraps through its setup link and
    stays single-household (the same doctrine /api/signup enforces). Optional
    `ref` is a referral token an installed add-on interprets."""
    from fastapi.responses import HTMLResponse, RedirectResponse
    from . import todayview
    if not env_flag("OIKONOME_HOSTED") and not DEV_MODE:
        return RedirectResponse("/login", status_code=303)
    return HTMLResponse(todayview._env.get_template("signup.html").render(
        centered=True, title="Create your account", invite=invite, email=email,
        ref=ref, turnstile_key=turnstile.render_key(),
        invite_required=_signup_needs_invite()))


@app.post("/signup", dependencies=[Depends(limit("signup", *_SIGNUP_PER_IP)),
                              Depends(_not_demo_instance)])
def signup_submit(request: Request, email: str = Form(..., max_length=EMAIL_MAX),
                  password: str = Form(...), invite: str = Form(""),
                  ref: str = Form(""),
                  cf_token: str = Form("", alias=_TS_FIELD)):
    """Form flavor of /api/signup: same gate, same limiter bucket; errors
    re-render the form instead of raw JSON."""
    from fastapi.responses import HTMLResponse
    from . import todayview
    busy = False
    try:
        try:
            resp = signup(request, email=email, password=password,
                          invite=invite, ref=ref, cf_token=cf_token)
        except Exception as e:                   # noqa: BLE001
            # the server out of capacity (database slots, a starved pool,
            # password hashing queued out) keeps what was typed and says
            # to submit again, rather than a 500 that loses the form
            if isinstance(e, (PoolTimeout, passwords.HasherBusy)) \
                    or _db_unreachable(e):
                busy = True
                raise HTTPException(
                    503, "The server is briefly busy — wait a few seconds "
                    "and submit again.", headers={"Retry-After": "15"})
            raise
    except HTTPException as e:
        # 503 is the capacity wall and nothing else on this door: the
        # template then renders the sentence with its mail link live,
        # instead of a bare red line that reads as an outage.
        return HTMLResponse(
            todayview._env.get_template("signup.html").render(
                centered=True, title="Create your account", invite=invite,
                email=email, ref=ref, error=e.detail,
                at_capacity=(e.status_code == 503 and not busy),
                support_email=support_email(),
                turnstile_key=turnstile.render_key(),
                invite_required=_signup_needs_invite()),
            status_code=e.status_code, headers=e.headers)
    resp.status_code = 303
    # every signup is a brand-new tenant — send them to the setup wizard
    # rather than straight to the dashboard, which is how an invited user
    # skips the wizard entirely.
    resp.headers["location"] = "/app/welcome"
    return resp


def _reclaim_page(token: str, error: str | None = None, email: str = "",
                  status: int = 200, road: str = "replace"):
    from fastapi.responses import HTMLResponse
    from . import todayview
    return HTMLResponse(
        todayview._env.get_template("signup_reclaim.html").render(
            centered=True, title="Finish creating your account",
            token=token, email=email, error=error, road=road,
            support_email=support_email()),
        status_code=status)


_RECLAIM_GONE = ("That link is invalid, expired, or already used — start "
                 "the signup again to get a fresh one.")

# Said only after the erasure committed and the replacement did not. The
# address is genuinely free at this point, so signing up again is a real
# road out rather than a suggestion to try the dead link once more.
_RECLAIM_HALF_DONE = (
    "The empty, unconfirmed account under this address was removed, but "
    "creating the new one failed. The address is free now — start the "
    "signup again.")


# Tables that carry tenant_id but whose rows are NOT evidence that anybody
# is using the household. Everything else counts, because the erasure this
# guards is itself discovered generically (tenancy.delete_tenant_rows walks
# every tenant_id column): a hand-written list of what to PROTECT drifts
# away from the list of what gets DESTROYED the moment a migration adds a
# table, and it drifts in the direction that loses somebody's records.
#
# Excluding rather than enumerating also fails safe. A table added later is
# counted by default, so at worst a household reads "in use" when it is not
# — which costs a wipe that nobody needed, not a household that somebody
# did. The reverse mistake is unrecoverable.
_RECLAIM_NOT_OCCUPANCY = frozenset({
    # provisioning writes this for every household ever created; it is
    # inspected on its own terms below instead
    "tenant_settings",
    # identity, not records: other PEOPLE are counted separately, and a
    # squatter's own sign-ins must never count (that is the squat)
    "users", "sessions", "device_tokens",
    # credential bookkeeping for the login address (spent or live undo
    # links), not anything the household made; the replace road burns
    # every live one before the row moves
    "email_change_reverts",
    # machinery the server writes on a household's behalf. A shell account
    # accumulates worker runs, sync attempts, snapshots and its per-tenant
    # key while nobody touches it, so none of it says the account is used.
    "job_runs", "job_progress", "sync_log", "script_heartbeats",
    "alerts_log", "tenant_keys",
    "budget_snapshots", "networth_snapshot", "categorizer_model",
    "forecast_learned", "forecast_nights",
}) | ext.gate.machinery_tables()

# The settings keys provisioning itself writes. Anything else in the config
# is the budget somebody built — manual assets, savings goals, envelopes,
# category overrides — and lives nowhere else.
_RECLAIM_PROVISIONED_SETTINGS = frozenset({"today_view"})


def _reclaim_occupied_table(admin, tenant_id) -> str | None:
    """The name of the first tenant-scoped table holding a row for this
    household, or None when every one of them is empty. Discovered the same
    way the erasure discovers what it deletes."""
    from psycopg import sql
    rows = admin.execute(
        """SELECT DISTINCT table_name FROM information_schema.columns
           WHERE table_schema='public' AND column_name='tenant_id'"""
    ).fetchall()
    names = sorted({r["table_name"] for r in rows} - _RECLAIM_NOT_OCCUPANCY)
    if not names:
        return None
    probe = sql.SQL(" UNION ALL ").join(
        sql.SQL("SELECT {name} AS t WHERE EXISTS "
                "(SELECT 1 FROM {tbl} WHERE tenant_id = %s)").format(
                    name=sql.Literal(n), tbl=sql.Identifier(n))
        for n in names)
    row = admin.execute(
        sql.SQL(" ").join([probe, sql.SQL("LIMIT 1")]),
        [tenant_id] * len(names)).fetchone()
    return row["t"] if row else None


def _reclaim_holdings(admin, tenant_id, user_id) -> dict:
    """What the address's existing, never-confirmed household HOLDS.

    "Unverified" is not evidence of emptiness. Hosted signup returns a
    session immediately, so an account whose owner never opened the
    verification mail — spam folder, deferred, read on a phone that lost
    the tab — is otherwise a fully working household: banks linked, years
    of transactions, receipts, a hand-built budget, an invited partner.
    The reclaim below erases a tenant and releases what it holds at
    external services, which no backup restores, so the door has to be
    able to tell that household apart from the empty shell a squatter
    parks on an address.

    Returns {table, settings, billing, people}: which table holds a row,
    whether the budget config has been touched, whether money is attached,
    and how many OTHER people are in the household (an invited spouse or
    viewer, with their own password, authenticator and passkeys, whom the
    erasure's cascade would delete along with everything else).
    """
    # whether money is attached to the household is the installed gate's
    # to know about
    attached = ext.gate.money_attached(admin, tenant_id)
    cfg = admin.execute(
        "SELECT config FROM tenant_settings WHERE tenant_id = %s",
        (tenant_id,)).fetchone()
    config = (cfg or {}).get("config")
    if isinstance(config, (str, bytes)):
        import json as _json
        try:
            config = _json.loads(config)
        except ValueError:
            config = {}
    keys = set(config) if isinstance(config, dict) else set()
    people = admin.execute(
        "SELECT count(*) AS n FROM users WHERE tenant_id = %s AND id <> %s",
        (tenant_id, user_id)).fetchone()["n"]
    return {"table": _reclaim_occupied_table(admin, tenant_id),
            "settings": bool(keys - _RECLAIM_PROVISIONED_SETTINGS),
            "billing": attached,
            "people": people}


def _reclaim_household_in_use(h: dict) -> bool:
    """True when that household is somebody's real records, not a shell.

    Rows, money and other people are the test. A second factor deliberately
    is NOT: enrolling one on an address you do not own is precisely how a
    squat is held — it is the reason this whole door exists — so counting it
    as occupancy would hand every squatter a permanent claim on an address.
    A brand-new household has none of these (provisioning writes the tenant,
    one settings row with one key, and whatever standing row the installed
    gate opens), so an account that has genuinely never been used still
    reads as empty.

    This question is asked ONLY about a household the click would erase —
    i.e. of an owner. It says nothing about whether a MEMBER row may move
    out of somebody else's household, and must never be used to decide
    that: see `_reclaim_road`.
    """
    return bool(h.get("table") or h.get("settings") or h.get("billing")
                or h.get("people"))


def _reclaim_road(admin, r) -> str:
    """Which of the three answers this token leads to. The confirm page
    renders it and the POST performs it off this one function, so the page
    can never promise a different act than the button takes.

    "replace"  — the address OWNS a household that holds nothing. It is
                 erased and a fresh, already-verified account takes its
                 place.

    "move_out" — the address is a MEMBER row inside somebody else's
                 household. It is moved out into a household of its own,
                 with its planted credentials burnt. Occupancy has no say
                 here and must not be consulted: the move-out erases
                 nothing — the other household keeps every row it has, and
                 the person moved out is exactly the person who just proved
                 the mailbox. Gating this on occupancy would be a takeover
                 in its own right: anyone can mint a family invite and claim
                 it as victim@example.com (`/api/invite/claim` asks for no
                 mailbox proof), and then the attacker's own transactions
                 make the household "in use", so the door would hand the
                 victim a password reset INSIDE the attacker's tenant —
                 the victim's future bank links and transactions landing
                 where the attacker still has an owner session.

    "blocked"  — the address owns a household that holds ANYTHING, or has
                 any other user in it. Refused: nothing is erased, nothing
                 is handed over, and the person is told to write to the operator.

    There is deliberately no fourth answer between the last two. Handing
    an owner alone in a household that holds records a password reset
    against that same account — on the reasoning that the clicker proved
    the mailbox and the account never did — hides a takeover in every
    corner, not least because "never proved a mailbox" would be read off
    `verified_at`, which can be empty on a fully verified household. An
    in-use household gets one answer, and it is no.
    """
    if (r["role"] or "owner") != "owner":
        return "move_out"
    h = _reclaim_holdings(admin, r["tenant_id"], r["user_id"])
    return "replace" if not _reclaim_household_in_use(h) else "blocked"


@app.get("/signup/reclaim", dependencies=[Depends(limit("reclaim", 30, 3600)),
                                          Depends(_not_demo_instance)])
def signup_reclaim_page(token: str = ""):
    """The emailed link lands on a confirm page; the POST behind its one
    button is what spends the token. A GET must not perform the reclaim:
    a mail scanner prefetching the link would wipe the earlier account
    and open a session in the scanner's hands (the /reset doctrine).

    The page also says WHICH road the button takes — replace an empty
    shell, move a member row out of a stranger's household, or refuse
    outright — so nobody presses a button expecting a different one."""
    from ..auth import signup_reclaim
    admin = tenancy.admin_connect()
    try:
        r = signup_reclaim.lookup(admin, token)
        road = _reclaim_road(admin, r) if r is not None else "replace"
    finally:
        admin.close()
    if r is None or r["verified_at"] is not None:
        return _reclaim_page(token, error=_RECLAIM_GONE, status=400)
    return _reclaim_page(token, email=r["email"], road=road)


@app.post("/signup/reclaim", dependencies=[Depends(limit("reclaim", 30, 3600)),
                                           Depends(_not_demo_instance)])
def signup_reclaim_finish(request: Request, token: str = Form(""),
                          password: str = Form("")):
    """Spend the token and perform the reclaim the mailbox just
    authorised. Under the per-email signup lock and the per-tenant
    member lock (the order invites.claim uses), so a concurrent signup or
    claim cannot interleave; the wipe alone re-takes the member lock after
    the settings row, the order every rotation keeps, and re-checks the
    household there. `_reclaim_road` names the act; the three are
    described there and each one is performed below.

    An unverified OWNER of an EMPTY household has its tenant wiped whole,
    on the same contract as the other erasure doors — invites, tokens,
    push subscriptions, external holdings released and recorded. An
    unverified MEMBER of someone else's household is moved out into a
    fresh tenant with its persistence burnt, leaving that household
    untouched. In both the new account is created already verified: the
    click is that proof, and the password is the CLICKER's — never the one
    parked with the form, which may have been typed by someone who does
    not own the mailbox.

    The WIPE is reserved for a household that holds NOTHING. An address can
    be unverified and still be someone's real records (the mail went to
    spam and the app kept working), and the wipe releases what the
    household holds at external services before it drops the rows, so no backup
    brings such a household back. For a household that holds ANYTHING this
    door does nothing at all and says so. The clever alternative — handing
    the clicker a password reset against that account — is an account
    takeover in several different disguises. There is no automated answer
    for an in-use household; there is a human one."""
    from ..auth import signup_reclaim
    admin = tenancy.admin_connect()
    # SESSION-level locks, not transaction-scoped: this door commits more
    # than once (the wipe, then the spend-and-provision) and the exclusion
    # has to span all of them. Same keys and the same email-then-tenant
    # order every other door uses. Released in the finally below.
    locked: list[str] = []

    def _lock(key: str) -> None:
        admin.execute("SELECT pg_advisory_lock(hashtext(%s))", (key,))
        locked.append(key)

    try:
        with admin.transaction():
            r = signup_reclaim.lookup(admin, token)
            if r is None:
                return _reclaim_page(token, error=_RECLAIM_GONE, status=400)
            email = r["email"]
        _lock("oikonome:signup:" + email)
        with admin.transaction():
            # re-read under the lock: the row may have been verified by
            # its owner since, in which case a reclaim would be the
            # takeover this whole door exists to prevent
            r = signup_reclaim.lookup(admin, token)
            if r is None or r["verified_at"] is not None:
                return _reclaim_page(token, error=_RECLAIM_GONE, status=400)
        uid, old_tid = r["user_id"], str(r["tenant_id"])
        _lock("oikonome:tenant-members:" + old_tid)
        is_owner = (r["role"] or "owner") == "owner"
        # Decided FIRST, under both locks and before the token is spent, so
        # nothing irreversible has happened yet when the answer is "not
        # this door". Re-derived here rather than trusted from the confirm
        # page: the household can have gained a row, attached money or a
        # second person since the GET rendered.
        road = _reclaim_road(admin, r)
        if road == "blocked":
            # Refused, and the token is deliberately NOT spent: nothing
            # happened, so the link stays as valid (and as inert) as it was.
            log.info("signup reclaim: the household on this address is in "
                     "use — refusing")
            return _reclaim_page(token, email=email, road="blocked",
                                 status=409)
        # Both remaining roads create an account with this password, so it
        # is validated for both.
        err = passwords.password_error(password)
        if err:
            return _reclaim_page(token, email=email, error=err, status=400)
        # Hashed here, before the spend and the wipe: a busy hasher
        # (passwords.HasherBusy, answered "try again") must find nothing
        # irreversible done yet, or the retry meets a spent link and, on
        # the owner road, an account already erased.
        password_hash = passwords.hash_password(password)
        wiped = False
        if is_owner:
            # Spending here, before the wipe, is forced: signup_reclaims
            # cascades off users, so the wipe below deletes this very row
            # and a spend afterwards would find nothing to burn. Committed
            # on its own so a twin request cannot re-enter the erasure.
            with admin.transaction():
                if not signup_reclaim.spend(admin, r["id"]):
                    return _reclaim_page(token, error=_RECLAIM_GONE,
                                         status=400)
            # The member lock goes BEFORE anything below waits. The wipe
            # deletes the settings row, and an owner's rotation holds that
            # row while it waits for this very lock (the settings row comes
            # before the member lock, see erasure.WRITER_LOCKS): holding the
            # one while queueing for the other is a cycle Postgres breaks
            # by killing a side, here the erasure half way through. The
            # wipe takes it back after the settings row and re-checks the
            # household under both.
            member_key = "oikonome:tenant-members:" + old_tid
            admin.execute("SELECT pg_advisory_unlock(hashtext(%s))",
                          (member_key,))
            locked.remove(member_key)
            # the locks the other erasure doors take: the domain tables
            # have no FK to tenants, so a writer in flight would happily
            # upsert rows for a tenant whose erasure already committed
            from .. import erasure as _erasure_locks
            for key in _erasure_locks.writer_lock_keys(old_tid):
                _lock(key)
            # The wipe is the point of no return and it stands ALONE, on
            # the autocommit connection — never inside the provisioning
            # transaction. Releasing what the household holds at external
            # services cannot be rolled back, so a later failure in
            # provisioning must not revert the DB half of the wipe (nor,
            # worse, the pending-release marker that is the retry handle
            # for a release that did not land). The self-serve delete
            # door commits in the same order for the same reason.
            from .. import erasure as _erasure
            # Asked again here: the writer locks can be a long wait, and
            # the household has been unguarded since the member lock went.
            # One that came into use meanwhile keeps its bank links rather
            # than losing them to a wipe that will then not happen.
            if _reclaim_road(admin, r) != "replace":
                log.warning("signup reclaim: tenant %s came into use before "
                            "it was erased — left in place", old_tid)
                return _reclaim_page(token, email=email, road="blocked",
                                     status=409)
            try:
                released = _erasure.release_external(old_tid)
                retry_ids = _erasure.collect_retry_ids(old_tid)
                _erasure.record_pending_release(admin, old_tid, released,
                                                retry_ids)
            except ext.GateUnavailable:
                raise            # nothing released, and nothing may be wiped
            except Exception:                            # noqa: BLE001
                log.warning("signup reclaim: external release of tenant %s "
                            "failed", old_tid, exc_info=True)
            with admin.transaction():
                admin.execute("SELECT 1 FROM tenant_settings "
                              "WHERE tenant_id=%s FOR UPDATE", (old_tid,))
                admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                              (member_key,))
                # the household went unguarded between the decision and
                # here: a claim may have seated a person, or a row may
                # have landed. Under both locks now, so this answer holds
                # until the delete commits.
                still = _reclaim_road(admin, r)
                if still == "replace":
                    tenancy.delete_tenant_rows(admin, old_tid)
                    wiped = True
            if not wiped:
                # its banks were already removed at the provider: said on
                # the Accounts page, not left looking connected
                from ..jobs.worker import archive_released_plaid_items
                archived = archive_released_plaid_items(old_tid)
                log.warning("signup reclaim: tenant %s came into use while "
                            "it was being erased — left in place, %d "
                            "released bank link(s) archived", old_tid,
                            archived)
                return _reclaim_page(token, email=email, road="blocked",
                                     status=409)
        try:
            with admin.transaction():
                inv = (signup_invites.lookup(admin, r["invite"], email)
                       if r["invite"] else None)

                def before_user():
                    if is_owner:
                        return                # already wiped, above
                    # The household being left keeps the member's
                    # questions to the assistant but stops naming them,
                    # the same as every other way of leaving. Their row
                    # is locked first: an answer still being recorded
                    # holds it (record_turn), so this waits for that row
                    # to land and then blanks it too, and an answer that
                    # comes later waits for the move and finds them gone.
                    # the factor lock before the row lock (auth/posture lock
                    # order): a reissue still under it commits first and
                    # its batch is deleted below; one that starts now waits
                    # for this move and finds its caller signed out
                    _lock_user_factors(admin, uid)
                    admin.execute("SELECT 1 FROM users WHERE id=%s "
                                  "FOR UPDATE", (uid,))
                    from ..engine import assistant as _assistant
                    prev = admin.execute(
                        "SELECT current_setting('app.tenant_id', true) "
                        "AS t").fetchone()["t"]
                    _assistant.forget_asker(admin, old_tid, uid)
                    # forget_asker pins the OLD household for the rest of
                    # the transaction; the rows provisioned after this
                    # take their tenant from that setting's default
                    admin.execute("SELECT set_config('app.tenant_id', %s, "
                                  "true)", (prev or "",))
                    # The MOVE_OUT rotation (auth/posture): every session,
                    # passkey, device token and challenge, the recovery
                    # sheet (under this row lock, without the code lock —
                    # posture lock rule 3), push, script tokens, the hooks
                    # and support grants they made in the household being
                    # left, unused invites, and every link still on its way to this
                    # row: reset links, sign-in unlocks, verifications, the
                    # way back to an address it left, and a cooling-off
                    # recovery, which would otherwise follow the person into
                    # the new household and land on credentials set here.
                    posture.rotate(admin, None, {"user_id": uid},
                                   posture.MOVE_OUT, reason="moved")

                if not is_owner and not signup_reclaim.spend(admin, r["id"]):
                    # Nothing irreversible happens on the member road — the
                    # stranger's household is untouched and the move-out
                    # rolls back with this transaction — so the burn rides
                    # WITH the provisioning instead of ahead of it. A crash
                    # in between then leaves the link live rather than
                    # leaving the person with neither household nor link.
                    return _reclaim_page(token, error=_RECLAIM_GONE,
                                         status=400)
                new_uid, tid, owed_to, _ = _provision_household(
                    admin, email=email,
                    password_hash=password_hash,
                    hosted=True, inv=inv, ref=None,
                    move_uid=None if is_owner else uid, verified=True,
                    before_user=before_user)
                if not is_owner and inv is None:
                    # The move-out takes a seat: the member row occupied
                    # none (the cap counts households), and the household
                    # it leaves keeps its own. Only the replace road hands
                    # a seat back as it takes one. Same binding check,
                    # same late spot, as the signup it stands in for; a
                    # refusal rolls the move-out and the token spend back,
                    # so the link still works once there is room.
                    _intake_check_exact(admin)
                elif is_owner and inv is None:
                    # The replace road gives a seat back only when the
                    # shell it erased still held one; a signup left
                    # unconfirmed past its hold held none, and its
                    # replacement arrives already confirmed. So it is the
                    # same case as a confirmation link clicked late, and it
                    # gets the same answer: the installed gate seats it, or
                    # puts it on the list behind the households already
                    # waiting. The erasure has committed, so a refusal here
                    # would strand the person with no account at all.
                    ext.gate.wait_for_seat(admin, tid)
        except HTTPException as e:
            if wiped or e.status_code != 503:
                raise
            return _reclaim_page(token, email=email, road=road,
                                 error=e.detail, status=503)
        except Exception:                                # noqa: BLE001
            if not wiped:
                raise
            # The erasure committed and the replacement did not. The
            # address is free now, so the way out is a fresh signup — say
            # that, rather than letting a bare 500 leave someone believing
            # their account is in limbo.
            log.exception("signup reclaim: provisioning failed after the "
                          "wipe of tenant %s", old_tid)
            return _reclaim_page("", error=_RECLAIM_HALF_DONE, status=500)
    finally:
        for key in locked:
            try:
                admin.execute("SELECT pg_advisory_unlock(hashtext(%s))",
                              (key,))
            except Exception:                            # noqa: BLE001
                log.warning("signup reclaim: could not release %s", key)
        admin.close()
    _audit_control("signup_reclaim", email)
    # the other door a household can be born at: the signup that parked
    # this token answered 409 and notified nobody
    _operator_signup_notice(email, str(tid), reclaimed=True)
    resp = _login_response(new_uid, tid, request=request)
    resp.status_code = 303
    resp.headers["location"] = "/app/welcome"
    return resp


def _audit_control(action: str, target: str,
                   detail: str | None = None) -> None:
    """A control-plane audit line, best-effort."""
    try:
        admin = tenancy.admin_connect()
        try:
            admin.execute(
                "INSERT INTO admin_audit (action, target, detail, ip) "
                "VALUES (%s, %s, to_jsonb(%s::text), NULL)",
                (action, target, detail))
        finally:
            admin.close()
    except Exception:                                    # noqa: BLE001
        log.warning("audit line %s failed", action, exc_info=True)


def _notify_operator_signup(email: str, tenant_id: str,
                            reclaimed: bool = False) -> None:
    """Email the operator (OIKONOME_OPERATOR_EMAIL) that a household just
    signed up, with the address. Same delivery doctrine as every other
    operator notice: env SMTP, NEVER raises, runs out-of-band. There is no action
    link, so this one does not need OIKONOME_BASE_URL — the operator acts
    from the admin console, which is not reachable at the public base URL
    anyway.

    `reclaimed` marks the second door: an address parked as unverified,
    then claimed by whoever proved the mailbox. The operator sees two
    notices for that address on purpose — they are two different people,
    and the second one wiped or moved out of the first one's household."""
    from . import mailguard, report as _report
    operator = mailguard.operator_addresses()
    smtp = _report._env_smtp()
    what = "reclaimed signup" if reclaimed else "signup"
    if operator and smtp["configured"]:
        # the address is UNAUTH attacker input landing in the operator's
        # mailbox — escape it before it touches HTML, exactly as every
        # other operator notice does (the plain part is inert text)
        import html as _html
        e_esc = _html.escape(email)
        plain = (f"New {what}:\n\n  {email}\n\nHousehold: {tenant_id}\n\n"
                 f"Manage it from the admin console.")
        html = (f"<p>New {what}:</p><p><b>{e_esc}</b></p>"
                f"<p>Household: <code>{tenant_id}</code></p>"
                f"<p>Manage it from the admin console.</p>")
        try:
            _report.send(f"New {what} — Oikonome", plain, html, operator,
                         smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001 — fall through to log
            log.exception("operator signup notice failed; logging instead")
    # the mail-less fallback, like every other operator notice: record that
    # the signup happened where the operator can still find it. Carries an
    # address, so it stays out of the feedback bundle.
    log.info("new %s: %s (household %s) — operator NOT emailed", what, email,
             tenant_id, extra={"no_capture": True})


def operator_notice_muted(email: str) -> bool:
    """Whether this signup address is the operator's own automation.

    An instance driven by automated sign-ups mints a household on every
    run, and each one mails the operator about a person who does not exist.
    The notice is worth having, so the answer is not to drop it but to let
    the operator name the addresses that are theirs:
    OIKONOME_OPERATOR_NOTICE_SKIP holds comma-separated shell globs matched
    against the whole address (`bot+*@example.com`, `*@test.invalid`).
    Empty — the default, and every self-host — mutes nothing."""
    pats = [p.strip().lower()
            for p in os.environ.get("OIKONOME_OPERATOR_NOTICE_SKIP", "").split(",")
            if p.strip()]
    if not pats:
        return False
    import fnmatch
    addr = (email or "").strip().lower()
    return any(fnmatch.fnmatch(addr, p) for p in pats)


def _operator_signup_notice(email: str, tenant_id: str,
                            reclaimed: bool = False) -> None:
    """Fire the notice off the request — one SMTP round trip must not sit
    in the path of a new household's first page load, and a relay that is
    down must not fail the signup. No operator address configured means no
    notice and no thread (self-host, and every tenant the suite mints)."""
    if not os.environ.get("OIKONOME_OPERATOR_EMAIL", "").strip():
        return
    if operator_notice_muted(email):
        return
    import threading
    threading.Thread(target=_notify_operator_signup,
                     args=(email, tenant_id, reclaimed), daemon=True).start()


def _household_invite_message(url: str, inviter: str):
    """The mail that invites someone to join a household: who is asking
    comes first, because an invitation from nobody is the shape of a
    phishing mail, and the last line is for the person who has no idea
    who that is."""
    from ..notify import mailkit
    return mailkit.Message(
        heading="You're invited to Oikonome",
        paragraphs=[
            [mailkit.bold(inviter), " invited you to join their household "
             "in Oikonome."] if inviter else
            "You were invited to join a household in Oikonome.",
            "Create your account to see it."],
        action=("Create your account", url),
        after=["The link is valid for 7 days and works once."],
        not_you="If you don't know who this is, ignore this mail; no "
                "account is created without the link.")


def _deliver_invite(email: str, signup_path: str) -> None:
    """Email a freshly minted invite to the requester. Same doctrine as
    every other mail; log line is the fallback delivery."""
    from . import spamdefense
    if spamdefense.recipient_blocked(email):
        log.info("skipping invite email to blocked recipient %s", email)
        return
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    from . import report as _report
    smtp = _report._env_smtp()
    if smtp["configured"] and base:
        try:
            from ..notify import mailkit
            plain, html = mailkit.render(mailkit.Message(
                heading="Your Oikonome invite",
                paragraphs=["You're in! Create your Oikonome account with "
                            "the link below."],
                action=("Create your account", f"{base}{signup_path}"),
                after=["The link is valid for 14 days and works once."],
                not_you="If you did not ask for an invite, ignore this "
                        "mail; no account is created without the link."),
                "dark")
            _report.send("Your Oikonome invite", plain, html, [email],
                         smtp=smtp, bcc=False)
            return
        except Exception:                # noqa: BLE001
            log.exception("invite email to %s failed; logging", email)
    _log_link("signup invite", email, signup_path)


def _verify_email_act(token: str, reopen: bool = False):
    """Spend the verification link and say so. Shared by the emailed GET
    and the POST (the reopen button, older mails and no-JS forms).

    Verification is the one emailed action that is SAFE to spend on a
    GET, unlike /reset and /unlock: all it proves is that the mailbox
    receives this instance's mail, and a mail scanner prefetching the link proves the
    same thing. What must never happen is the human being told the
    link was "already used" — so a spent-but-unexpired link for a
    verified user renders the same confirmed page as a fresh one. The
    page then forwards itself to sign-in (Refresh header: the strict CSP
    allows no inline script) so a click in the mail is the whole task.

    Reopening a household the nightly sweep froze is the one thing this
    link does NOT do on a GET — that act is `reopen`, reached only by the
    button on the confirmed page (jobs/unverified.py explains why). The
    page therefore has two endings: the ordinary "confirmed, off to sign
    in", and, for a frozen household, "confirmed — now reopen it", which
    does not forward anywhere because the person has something to press."""
    from fastapi.responses import HTMLResponse
    from . import todayview
    with _control_conn() as conn:
        row = email_verify.lookup(conn, token)
        spent = None if row else email_verify.lookup_spent(conn, token)
    ok, reopened = False, None
    admin = tenancy.admin_connect()
    try:
        if row is not None:
            ok = _unverified.confirm(admin, row["id"], row["user_id"])
            if not ok:                            # lost a race to a twin GET
                with _control_conn() as conn:
                    spent = email_verify.lookup_spent(conn, token)
        if not ok and not (spent and spent["verified"]):
            return HTMLResponse(
                todayview._env.get_template("login.html").render(
                    centered=True, title="Verify email",
                    error="That verification link is invalid, expired, or "
                          "already used — sign in and use “Resend” to get a "
                          "fresh one."),
                status_code=400)
        user_id = (row or spent)["user_id"]
        if reopen:
            try:
                reopened = _unverified.reopen(admin, user_id)
            except ext.GateUnavailable:
                # Whether the household's trial ran out while it sat frozen
                # is the billing add-on's to say, and it is not loaded.
                # Nothing was changed (the reopen rolled back) and the
                # same link works again once it is.
                return HTMLResponse(
                    todayview._env.get_template("login.html").render(
                        centered=True, title="Verify email",
                        error="Your email is confirmed, but reopening the "
                              "account is unavailable right now — try "
                              "this link again in a few minutes."),
                    status_code=503)
        frozen = None if reopened else _unverified.frozen_household(
            admin, user_id)
    finally:
        admin.close()
    if reopened:
        # the installed gate paused what would keep charging a frozen
        # household; outside the transaction, like the console's restore
        word = ext.gate.on_tenant_restored(reopened)
        if word in ext.RESTORE_UNFINISHED:
            # the pause may still stand: on record for the operator, whose
            # Restore button asks the add-on again
            log.warning("reopen of %s: billing not resumed (%s)", reopened,
                        word)
            _audit_control("tenant_delete_restored_billing", str(reopened),
                           detail=f"release={word}")
    email = (row or spent)["email"]
    if ok:
        # someone just proved this mailbox receives mail, so any bounce
        # recorded against it is stale — clear it, and lift the
        # provider's own suppression too. Without the second half a
        # corrected address stays dead upstream however clean the local table is.
        from ..notify import delivery as _delivery
        _delivery.clear(email)
    headers = {} if frozen else {"Refresh": "4; url=/login?verified=1"}
    return HTMLResponse(
        todayview._env.get_template("unlock.html").render(
            centered=True,
            title="Reopen this account" if frozen else "Email confirmed",
            confirmed=True, email=email, reopened=bool(reopened),
            # the same token the form posts back: the page is reached by
            # holding it, and it stays valid until it expires, so the
            # button needs nothing else to identify the household
            reopen_token=token if frozen else "",
            deletes_on=_unverified.notice_date(frozen["delete_after"])
            if frozen and frozen["delete_after"] else ""),
        headers=headers)


@app.get("/verify-email", dependencies=[Depends(limit("verify_email", 30, 3600))])
def verify_email(token: str = ""):
    """The emailed link: confirms the address on the click — no confirm
    button. Burns the token and stamps users.verified_at on the ADMIN
    connection — the app role deliberately cannot write verified_at
    (column scope). See _verify_email_act for why a GET may spend this
    particular token, and why it may not reopen a frozen household."""
    return _verify_email_act(token)


@app.post("/verify-email",
          dependencies=[Depends(limit("verify_email", 30, 3600))])
def verify_email_confirm(token: str = Form("")):
    """The POST behind the confirmed page's "Reopen this account" button,
    and the no-JS twin of the GET.

    It takes an emailed token — typically the one the GET that drew the
    button just spent, but any unexpired link that mailbox was sent
    counts, a spent one included (jobs/unverified.reopen says why).
    What it may reopen is only that token's own household, only while
    that household is frozen, and only once its user is verified. Its defence against a
    forged cross-site submit is the app's Origin check on every write,
    which is also the whole of the reclaim door's."""
    return _verify_email_act(token, reopen=True)


# Keyed on the ACCOUNT, with a wide per-address backstop: a carrier's CGNAT
# puts a crowd of new households on one public address, and a tight
# per-address cap would leave a household behind a shared address unable to
# get a second link after the first went to spam — and with it unable to
# connect a bank.
_VERIFY_RESEND_PER_ACCOUNT = (3, 3600)


@app.post("/api/verify-email/resend",
          dependencies=[Depends(limit("verify_resend", 30, 3600))])
@documented(response=auth_shapes.VerifyResent)
def verify_email_resend(user: dict = Depends(current_user)):
    """Mail a fresh confirmation link.

    `verified` answers "is there anything left for this account to do
    here?", not "is the column set" — and for a household frozen for
    never confirming there always is, even when the address itself is
    already verified. That pairing is not exotic: a mail scanner that
    fetched the last link, or a person who opened it and closed the page
    without pressing the button, leaves exactly it. Answering "already
    verified, nothing sent" there would dead-end the ONE door a frozen
    session may open, on a household that is days from being erased —
    so a frozen household is always mailed a fresh link."""
    security.account_limit_or_429(
        ("verify_resend", str(user["user_id"])), *_VERIFY_RESEND_PER_ACCOUNT,
        what="too many confirmation emails")
    with _control_conn() as conn:
        u = conn.execute("SELECT verified_at FROM users WHERE id=%s",
                         (user["user_id"],)).fetchone()
        frozen = _unverified.frozen_household(conn, user["user_id"])
        if u and u["verified_at"] and frozen is None:
            return {"ok": True, "verified": True}
        token = email_verify.create(conn, user["user_id"])
    import threading
    threading.Thread(target=_deliver_verification,
                     args=(user["email"], token, user["tenant_id"]),
                     daemon=True).start()
    return {"ok": True, "verified": False}


# A classical garnish under the functional message —
# οἰκονόμος is a Greek word, so the error pages wink in Greek. Every quote
# is genuinely classical with a checkable source (nothing apocryphal: the
# famous one-liner "I know that I know nothing" is NOT ancient in that
# form, so the Apology's actual wording is used instead). Greek first,
# translation beneath; picked at render time.
_ERROR_QUOTES = {
    404: [  # pages that moved on, hid, wandered, or could not be reached
        ("πάντα χωρεῖ καὶ οὐδὲν μένει",
         "Everything flows and nothing stays.",
         "Heraclitus (Plato, Cratylus 402a)"),
        ("φύσις κρύπτεσθαι φιλεῖ",
         "Nature loves to hide.",
         "Heraclitus, DK B123"),
        ("ἐὰν μὴ ἔλπηται ἀνέλπιστον, οὐκ ἐξευρήσει",
         "If you do not expect the unexpected, you will not find it.",
         "Heraclitus, DK B18"),
        ("ψυχῆς πείρατα ἰὼν οὐκ ἂν ἐξεύροιο, πᾶσαν ἐπιπορευόμενος ὁδόν",
         "You could travel every road and never find the limits of the "
         "soul.",
         "Heraclitus, DK B45"),
        ("ἄνδρα μοι ἔννεπε, Μοῦσα, πολύτροπον, ὃς μάλα πολλὰ πλάγχθη",
         "Sing to me, Muse, of the man of many turns, who wandered far "
         "and wide.",
         "Homer, Odyssey 1.1"),
        ("Οὖτις ἐμοί γ᾽ ὄνομα",
         "Nobody — that is my name.",
         "Odysseus to the Cyclops — Homer, Odyssey 9.366"),
        ("οὐ μὰν ἐκλελάθοντ᾽, ἀλλ᾽ οὐκ ἐδύναντ᾽ ἐπίκεσθαι",
         "Like the sweet apple high on the topmost bough: not forgotten — "
         "the pickers could not reach it.",
         "Sappho, fr. 105a"),
        ("ἄνθρωπον ζητῶ",
         "I am looking for a human being.",
         "Diogenes, lantern in hand (Diogenes Laertius 6.41)"),
    ],
    429: [  # asked to slow down, not turned away
        ("μηδὲν ἄγαν",
         "Nothing in excess.",
         "Delphic maxim (Plato, Protagoras 343b)"),
        ("σπεῦδε βραδέως",
         "Make haste slowly.",
         "Augustus, in Suetonius, Divus Augustus 25"),
    ],
    500: [  # Stoic composure while the operator reads the logs
        ("ταράσσει τοὺς ἀνθρώπους οὐ τὰ πράγματα, ἀλλὰ τὰ περὶ τῶν "
         "πραγμάτων δόγματα",
         "It is not events that disturb people, but their judgments "
         "about them.",
         "Epictetus, Enchiridion 5"),
        ("μὴ ζήτει τὰ γινόμενα γίνεσθαι ὡς θέλεις, ἀλλὰ θέλε τὰ γινόμενα "
         "ὡς γίνεται",
         "Do not demand that things happen as you wish; wish them to "
         "happen as they do.",
         "Epictetus, Enchiridion 8"),
        ("τὰ δέ μοι παθήματα ἐόντα ἀχάριτα μαθήματα γέγονε",
         "My sufferings, unwelcome as they were, have become my lessons.",
         "Croesus, in Herodotus, Histories 1.207"),
        ("ἆρον τὴν ὑπόληψιν, ἦρται τὸ βέβλαμμαι",
         "Take away the judgment “I am harmed,” and the harm "
         "is taken away.",
         "Marcus Aurelius, Meditations 4.7"),
    ],
}


def _error_page(status: int, heading: str, message: str,
                headers: dict | None = None):
    """Branded dark-theme error page (templates/error.html on the same
    Jinja shell as login/signup — the base brand header included)."""
    import random

    from fastapi.responses import HTMLResponse

    from . import todayview
    return HTMLResponse(
        todayview._env.get_template("error.html").render(
            title=heading, heading=heading, message=message,
            quote=random.choice(_ERROR_QUOTES[status])
                  if status in _ERROR_QUOTES else None),
        status_code=status, headers=headers)


# Registered for STARLETTE's HTTPException on purpose: the router's own
# 404 for an unknown path raises the starlette class directly, which a
# fastapi-subclass registration does not match — so a bad browser URL
# would reach FastAPI's raw {"detail": "Not Found"} JSON.
def _machine_path(path: str) -> bool:
    """A route a program reads, never a browser: the JSON API, and the
    Prometheus text door — a scraper handed a 303 to /login reads a
    login page as its metrics and reports the target down without ever
    saying why."""
    return path.startswith("/api") or path == "/metrics"


@app.exception_handler(StarletteHTTPException)
async def _auth_redirect(request: Request, exc: StarletteHTTPException):
    """Page routes bounce anonymous users to /login instead of raw JSON
    and render branded 404s; API routes keep JSON errors — the SPA and
    integrations parse them."""
    from fastapi.responses import JSONResponse, RedirectResponse
    page = not _machine_path(security.route_path(request))
    if (exc.status_code == 401 and page
            and not security.route_path(request).startswith("/login")):
        return RedirectResponse(
            (request.scope.get("root_path") or "").rstrip("/") + "/login",
            status_code=303)
    if exc.status_code == 404 and page:
        return _error_page(404, "404",
                           "There's nothing at this address — the link may "
                           "be stale or mistyped.")
    if exc.status_code == 429 and page:
        # the limiter is a dependency, so it fires BEFORE a form route's own
        # error re-render — without this a person who signs up too often
        # from one connection reads raw JSON
        return _error_page(429, "Slow down",
                           "Too many attempts from your connection in a short "
                           "time — wait a few minutes and try again.",
                           headers={"Retry-After": "300"})
    body = {"detail": exc.detail}
    if isinstance(exc.detail, dict):
        # A structured refusal (elevation_required) is keyed on by three
        # clients written against "the JSON has `error`"; FastAPI nests
        # detail, so mirror the fields at the top level and nobody has to
        # guess which spelling the server chose.
        body = {**exc.detail, "detail": exc.detail}
    if isinstance(exc, ReauthRefused):
        body["error"] = "reauth"
    return JSONResponse(body, status_code=exc.status_code,
                        headers=getattr(exc, "headers", None))


# load shed: a starved pool (control or tenant) means the DB
# connection budget is exhausted — every further request would only queue
# and then 500. Answer 503 + Retry-After instead: an honest brown-out
# signal that clients can back off on and that an edge proxy's maintenance
# page can key on (those trigger on 502/503/504, never on "slow", so a
# brown-out serving raw 500s would sail past one).
import psycopg  # noqa: E402
from psycopg_pool import PoolTimeout  # noqa: E402
from psycopg import DataError  # noqa: E402
from psycopg.errors import InvalidTextRepresentation  # noqa: E402


@app.exception_handler(PoolTimeout)
@app.exception_handler(passwords.HasherBusy)
async def _pool_starved(request: Request, exc: Exception):
    from fastapi.responses import JSONResponse
    if _machine_path(security.route_path(request)):
        return JSONResponse(
            {"detail": "server busy — try again shortly"},
            status_code=503, headers={"Retry-After": "15"})
    return _error_page(503, "Catching our breath",
                       "The server is briefly over capacity. Wait a few "
                       "seconds and reload.",
                       headers={"Retry-After": "15"})


# A control connection waits on a lock only so long (tenancy's control
# limits). Running out of that wait means another change to the same
# account or record was in progress: the wait was rolled back, and the same
# request sent again shortly will go through.
#
# Which status a contended request gets, one rule: a 409 is said by a route
# that read the record and can say what changed, because that is what every
# client takes it for — a merge reads it as "this suggestion changed", a
# sign-in as "pick a device to sign out". The handlers here never know what
# changed, only that the server could not get to it, so they answer 503
# with Retry-After, which every client offers or makes again.
from psycopg.errors import (DeadlockDetected,  # noqa: E402
                             LockNotAvailable, QueryCanceled,
                             UniqueViolation)


@app.exception_handler(DeadlockDetected)
async def _deadlocked(request: Request, exc: DeadlockDetected):
    """Two writers each held a row the other needed, and Postgres rolled
    this one back. The same request sent again goes through, so it is shed
    like a starved pool: a 503 (the rule above). Two writers taking rows in opposite
    orders is a defect worth finding, so the route is logged: its pattern,
    since the path itself can name a row."""
    route = getattr(request.scope.get("route"), "path", "(no route)")
    log.warning("deadlock: rolled back %s %s", request.method, route)
    return await _pool_starved(request, exc)


@app.exception_handler(LockNotAvailable)
async def _lock_busy(request: Request, exc: LockNotAvailable):
    from fastapi.responses import JSONResponse
    if _machine_path(security.route_path(request)):
        return JSONResponse(
            {"error": "busy",
             "detail": "another change to this account is in progress — "
                       "try again in a moment"},
            status_code=503, headers={"Retry-After": "2"})
    return _error_page(503, "One moment",
                       "Another change to this account is in progress. "
                       "Wait a moment and try again.",
                       headers={"Retry-After": "2"})


from ..engine.budget import ConfigTooLarge  # noqa: E402


@app.exception_handler(ConfigTooLarge)
async def _config_full(request: Request, exc: ConfigTooLarge):
    """A settings write that would grow the household's settings document
    past its bound is the caller's to fix (remove saved entries), not a
    fault: nothing was written, and every door that writes the document
    answers the same way without catching it itself."""
    from fastapi.responses import JSONResponse
    if _machine_path(security.route_path(request)):
        return JSONResponse({"detail": str(exc)}, status_code=413)
    return _error_page(413, "Settings are full", str(exc))


def _db_unreachable(exc: BaseException) -> bool:
    """An OperationalError that means "no connection to be had right now":
    the server out of slots (class 53, 53300 too_many_connections), the
    server starting up or shutting down (57P03 and kin), a connection
    exception (class 08), or a failure before the server said anything at
    all (no sqlstate: refused, timed out, reset). Any of them clears up on
    its own; none is a bug in the request."""
    import psycopg
    if not isinstance(exc, psycopg.OperationalError):
        return False
    code = getattr(exc, "sqlstate", None)
    return (code is None or code.startswith(("53", "08"))
            or code in ("57P01", "57P02", "57P03"))


@app.exception_handler(psycopg.OperationalError)
async def _db_refused(request: Request, exc: psycopg.OperationalError):
    """The unpooled admin connections (signup, email confirmation, reclaim)
    meet a full database as a raised OperationalError at connect, where a
    pooled request meets a PoolTimeout — the same brown-out, so the same
    503 with Retry-After. Any other operational error is a real fault and
    is re-raised to the 500 handler and the log."""
    if not _db_unreachable(exc):
        raise exc
    log.warning("database refused a connection on %s: %s",
                request.url.path, exc)
    if request.method not in ("GET", "HEAD") and _db_went_away(exc):
        return _outcome_unknown(request)
    return await _pool_starved(request, exc)


def _db_went_away(exc: BaseException) -> bool:
    """The connection broke while it was in use, so the statement it was
    carrying, a commit among them, may have been done. A connection that
    was never made (refused, no slot, still starting) carried nothing."""
    code = getattr(exc, "sqlstate", None)
    if code is not None:
        return code.startswith("08") or code in ("57P01", "57P02")
    return not (isinstance(exc, psycopg.errors.ConnectionTimeout)
                or str(exc).startswith((
                    "connection failed", "connection timeout",
                    "connection is bad", "failed to resolve host")))


def _outcome_unknown(request: Request):
    """The answer to a change whose connection broke under it. Never the
    503 above: that one promises nothing was written, and a client keeps
    what it holds (the old recovery codes) on the strength of it."""
    from fastapi.responses import JSONResponse
    if _machine_path(security.route_path(request)):
        return JSONResponse(
            {"detail": "the connection was lost while this was being saved — "
                       "check whether it went through before trying again"},
            status_code=504)
    return _error_page(504, "Check whether that went through",
                       "The connection was lost while this was being saved. "
                       "Look at the page again before you repeat it.")


# A statement stopped by its time cap is the load-shed case, not a bug in
# the request: answered like a starved pool.
@app.exception_handler(QueryCanceled)
async def _statement_capped(request: Request, exc: QueryCanceled):
    return await _pool_starved(request, exc)


@app.exception_handler(InvalidTextRepresentation)
async def _bad_literal(request: Request, exc: InvalidTextRepresentation):
    """A path or query id Postgres cannot even cast (sqlstate 22P02 —
    almost always a uuid column fed a non-uuid string) identifies nothing:
    that is the caller's 4xx, not a server 500. Only a handful of routes coerce
    ids by hand (_require_record_id); without this every other uuid-taking
    route surfaces a bare 500 on '/api/thing/not-a-uuid'. One handler covers
    the class; a uuid miss reads as 404 (the id names no record), any
    other bad literal as 400."""
    if _machine_path(security.route_path(request)):
        from fastapi.responses import JSONResponse
        if "uuid" in str(exc):
            return JSONResponse({"detail": "no such record"}, status_code=404)
        return JSONResponse({"detail": "invalid value"}, status_code=400)
    return _error_page(404, "Not found",
                       "That link doesn't point at anything here.")


_NUL_MSG = "text contains a NUL character"


def _is_nul_refusal(exc: Exception) -> bool:
    """PostgreSQL text cannot hold U+0000. The driver refuses to bind one
    (a bare DataError naming NUL) and the server refuses one inside jsonb
    (22P05, untranslatable character); both mean the request carried it."""
    from psycopg.errors import UntranslatableCharacter
    if isinstance(exc, UntranslatableCharacter):
        return True
    msg = str(exc)
    return "NUL" in msg or "0x00" in msg or "\\u0000" in msg


@app.exception_handler(DataError)
async def _bad_text(request: Request, exc: DataError):
    """A NUL character in a search box, a form or a JSON field is the
    caller's bad input, and every route that binds text would otherwise
    surface it as a 500 — so it is answered once, here: 400 on machine
    paths, the error page elsewhere. Any other data error is a real fault
    and is re-raised, so it still reaches the 500 handler and the log."""
    if not _is_nul_refusal(exc):
        raise exc
    if _machine_path(security.route_path(request)):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": _NUL_MSG}, status_code=400)
    return _error_page(400, "Can't use that text",
                       "Something you entered contains a NUL character, "
                       "which can't be stored. Remove it and try again.")


_SURROGATE_MSG = "text contains an invalid character"


@app.exception_handler(UnicodeEncodeError)
async def _bad_surrogate(request: Request, exc: UnicodeEncodeError):
    """JSON can spell half a surrogate pair (a client that cuts text through
    an emoji sends one), and the string it parses to cannot be encoded for
    the database, the password hasher or the response. It is the caller's
    bad input wherever it surfaces, so it is answered once, here, like a
    NUL. Any other encoding failure says nothing about what the caller sent
    and is re-raised to the 500 handler and the log."""
    if exc.reason != "surrogates not allowed":
        raise exc
    if _machine_path(security.route_path(request)):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": _SURROGATE_MSG}, status_code=400)
    return _error_page(400, "Can't use that text",
                       "Something you entered contains a character that "
                       "can't be stored. Remove it and try again.")


@app.exception_handler(Exception)
async def _unhandled_error(request: Request, exc: Exception):
    """Browser routes render a branded 500 instead of Starlette's bare
    text. ServerErrorMiddleware re-raises after this response is sent, so
    the traceback still reaches the logs — the page's "it's been logged"
    stays true. API routes keep the plain-text body clients already treat
    as opaque."""
    if _machine_path(security.route_path(request)):
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse("Internal Server Error", status_code=500)
    return _error_page(500, "Something went wrong",
                       "The error has been logged. Try again in a moment — "
                       "if it keeps happening, tell the operator.")


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/.well-known/assetlinks.json")
def assetlinks():
    """Digital Asset Links for the Android app. Android fetches this
    anonymously from whatever domain the app signs in against, so it is
    unauthenticated, tenant-free, and served on EVERY install — the app
    is the same package whether the server is hosted or self-hosted.
    The statement only names public cert fingerprints; it grants nothing
    by itself (passkey login still runs the full WebAuthn verify)."""
    from ..auth import passkeys
    return passkeys.android_assetlinks()


@app.get("/.well-known/apple-app-site-association")
def apple_app_site_association():
    """The iOS half of what ``assetlinks`` is for Android: Apple fetches
    this anonymously (through its own CDN) from every domain the app
    lists in its associated-domains entitlement, and only then offers
    that domain's passkeys inside the app. No extension, JSON body,
    unauthenticated, tenant-free — Apple's rules."""
    from ..auth import passkeys
    return passkeys.apple_app_site_association()


@app.get("/api/access")
@documented(response=auth_shapes.AccessInfo)
def access_info():
    """How a person WITHOUT an account gets one on this instance — read by
    the native app's sign-in screen (and anyone) before any login, so it
    carries no secrets and no per-instance detail beyond the public doors:
    self-service signup (OIKONOME_OPEN_SIGNUP, the open-signup switch), or
    none — in which case the operator's site is the door. Self-host has no signup door at all
    (accounts are made by the operator's setup link / invites)."""
    from . import todayview
    hosted = env_flag("OIKONOME_HOSTED")
    # the demo box closes every account-creating door with a 404
    # (_not_demo_instance); advertising one here would send the native
    # sign-in screen's "Create one" at a door that does not exist
    demo = env_flag("OIKONOME_DEMO")
    signup = hosted and not demo and env_flag("OIKONOME_OPEN_SIGNUP")
    return {"hosted": hosted,
            "signup_open": signup,
            "signup_path": "/signup" if signup else None,
            # older builds of the phone app read these two keys, so they
            # stay in the answer, always empty
            "request_access_open": False,
            "request_access_path": None,
            # the operator's own site, when they publish one
            "site_url": site_url() if hosted else None,
            # where a locked-out person can write; the sign-in screens'
            # recovery prompts name it next to the self-serve door
            "support_email": (support_email() or None) if hosted else None,
            # where a tester gets THIS instance's Android build — a Play
            # internal-testing link, an App Tester invite, anything the
            # operator chooses (OIKONOME_ANDROID_TEST_URL). Unset on an
            # instance with no test build; the sign-in screen then shows
            # nothing. Only https links are offered.
            "android_test_url": todayview.android_test_url()}


@app.get("/readyz")
def readyz():
    try:
        with _control_conn() as conn:
            conn.execute("SELECT 1")
            n = conn.execute("SELECT COUNT(*) AS n FROM schema_migrations").fetchone()
        return {"ok": True, "migrations": n["n"]}
    except Exception as e:               # noqa: BLE001 — readiness must not 500
        return Response(f'{{"ok": false, "error": "{type(e).__name__}"}}',
                        status_code=503, media_type="application/json")


# one generic message for EVERY invite failure mode (absent,
# bogus, expired, burned, bound to a different email) — a probe learns
# nothing about which check failed, or whether the address has an account
INVITE_MSG = ("signup is by invitation — check your invite link, or ask "
              "for a new one")

# One answer for every taken address, verified or not. It has to read
# correctly in both worlds: for the owner of a live account it says sign
# in; for someone whose earlier signup was never confirmed — or whose
# address someone else registered and abandoned — it points at the mail
# that has just been sent. Saying which case it is would tell a prober
# whether the address is sitting unconfirmed, which is exactly the
# pretext a phishing copy of that mail would need.
TAKEN_MSG = ("this address already has an account — sign in, or if you "
             "never confirmed it, check your email for a link to finish "
             "creating it")

# Where a person who is locked out, turned away or confused can write. No
# default: an operator names their inbox in OIKONOME_SUPPORT_EMAIL, and an
# instance with none configured simply names no address anywhere.
SUPPORT_EMAIL_DEFAULT = ""


def support_email() -> str:
    return (os.environ.get("OIKONOME_SUPPORT_EMAIL") or "").strip() \
        or SUPPORT_EMAIL_DEFAULT


def site_url() -> str | None:
    """The operator's public site, if they publish one — the sign-in page's
    "No account?" door when signup is closed."""
    return (os.environ.get("OIKONOME_SITE_URL") or "").strip() or None


def privacy_url() -> str | None:
    """The operator's privacy policy, linked from the sign-in page when set."""
    return (os.environ.get("OIKONOME_PRIVACY_URL") or "").strip() or None


def capacity_msg() -> str:
    """What a signup hears when the instance's account ceiling is reached.

    "At capacity" on its own reads as a broken product, so the installed
    gate writes the sentence: that the ceiling is temporary and where to
    write. Asked on every call, never cached and never a number written
    here, because the operator raises the cap by changing the
    environment, not by shipping code."""
    return ext.gate.capacity_message()

# How intake is counted: registered accounts PLUS the live unclaimed
# invites, which are seats already promised. Both mint doors count the same
# way, so a signup and a mint can never both pass on one remaining seat.
_INTAKE_LOCK = "oikonome:intake-mint"


def _intake_seats_taken(admin) -> int:
    promised = admin.execute(
        "SELECT count(*) AS n FROM signup_invites "
        "WHERE used_at IS NULL AND expires_at > now()").fetchone()["n"]
    return ext.gate.accounts_used(admin) + promised


def _intake_full_advisory(admin, email: str) -> bool:
    """A cheap, LOCK-FREE read of the intake ceiling, for refusing before
    the expensive part of a signup.

    Deliberately approximate: it is here so an instance at its ceiling
    answers without paying for an argon2id hash (~100 ms, 64 MiB), not to
    decide anything. The binding decision is `_intake_check_exact` below,
    which runs under the instance-wide lock inside the writing transaction.

    An address that already has an account is never refused here — that
    signup mints no tenant, it parks a reclaim. The reclaim door answers
    for the seat itself: replacing an empty household takes none, while
    moving a member out into a household of its own takes one and is
    checked there.
    """
    if admin.execute("SELECT 1 FROM users WHERE email=%s",
                     (email,)).fetchone():
        return False
    try:
        return ext.gate.at_cap(_intake_seats_taken(admin))
    except Exception:                                    # noqa: BLE001
        # Safe to swallow HERE and nowhere else on this path: the
        # connection is autocommit and no transaction is open, so a failed
        # statement takes nothing else with it. A counting failure must not
        # turn a real person away — the binding check below still runs.
        log.warning("intake pre-check failed; admitting", exc_info=True)
        return False


def _intake_check_exact(admin) -> None:
    """The binding capacity decision, taken as LATE as possible inside the
    writing transaction and raising 503 to roll the whole signup back.

    The lock has to be instance-wide — different addresses do contend for
    one ceiling, which the per-email lock cannot express — and an xact lock
    is held until COMMIT. That is why nothing expensive may sit behind it:
    with the hash and the tenant/settings/billing/user writes in front of
    it, every hosted signup queues behind one argon2id plus a full write,
    each waiting request holding an unpooled connection open, so arrivals
    pile up raw backends until Postgres refuses new ones — which takes out
    every other admin_connect() door, sign-in unlock and email verification
    included, not just signup.

    Exactness survives the move: the count runs after this transaction's
    own INSERT and while the lock is held, so a concurrent signup either
    has not committed and is not counted yet by anyone, or has committed
    and released the lock and IS counted here. What is traded is
    concurrency of the refusal, not its accuracy — hashes and inserts now
    overlap, and a request that passed the advisory check above can still
    be turned away here.
    """
    admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                  (_INTAKE_LOCK,))
    # The count runs inside a SAVEPOINT because this transaction has
    # already written the whole household and still has to COMMIT it.
    # PostgreSQL aborts a transaction at the failed statement; catching the
    # exception in Python does not un-abort it, so a bare try/except around
    # a counting query here would convert any statement-level failure — a
    # query cancelled mid-deploy, `out of shared memory` from
    # max_locks_per_transaction on a busy box, a container rolled ahead of
    # its migrations — into a 500 on the COMMIT, for a signup the guard
    # meant to wave through. With the savepoint, the failure is contained
    # and the transaction is still committable.
    #
    # this transaction's own tenant is already inserted and visible to it,
    # so the count includes the seat about to be taken
    try:
        with admin.transaction():
            taken = _intake_seats_taken(admin)
    except Exception:                                    # noqa: BLE001
        # Fail OPEN, like the pre-check: the ceiling is a soft operator
        # limit, and a counting failure is not a reason to refuse someone
        # an account. The refusal below is the only thing skipped.
        log.warning("intake count failed; admitting this signup",
                    exc_info=True)
        return
    if ext.gate.at_cap(taken - 1):
        raise HTTPException(503, capacity_msg())


def _provision_household(admin, *, email: str, password_hash: str,
                         hosted: bool, inv: dict | None, ref: str | None,
                         move_uid=None, verified: bool = False,
                         before_user=None):
    """Everything a new household is made of, inside the caller's
    transaction (under the per-email signup lock): the tenant, its
    settings, the invite's one use, the owner row (inserted — or, on a
    reclaim, the existing unverified row moved in), whatever standing the
    installed gate opens for a new account, and the
    verification token when the mailbox is not yet proven. Shared by
    signup and by the reclaim click so the two can never drift.
    Returns (user_id, tenant_id, owed_to_inviter, verification_token)."""
    owed_to = None
    tid = tenancy.create_tenant(admin, email)
    # a new account opens on the DETAIL face of Today; the toggle can
    # still put it back. Set explicitly
    # here rather than by changing the absent-means default, so
    # existing accounts keep the face they have.
    admin.execute(
        """INSERT INTO tenant_settings (tenant_id, config)
           VALUES (%s, '{"today_view": "detail"}'::jsonb)
           ON CONFLICT (tenant_id) DO UPDATE SET config =
             tenant_settings.config || '{"today_view": "detail"}'::jsonb""",
        (tid,))
    if inv is not None and not signup_invites.consume(
            admin, inv["id"], tid):
        # lost a race on the invite's one use — the transaction
        # rolls the tenant back with it
        raise HTTPException(403, INVITE_MSG)
    if before_user is not None:
        # the reclaim's wipe / move-out, once the invite is consumed and
        # nothing can refuse any more — the user row below needs the
        # address free (wipe) or the row itself (move)
        before_user()
    now = dt.datetime.now(dt.timezone.utc)
    if move_uid is not None:
        # the reclaimed row moves into the fresh tenant as its owner,
        # credentials replaced, verified by the click that got us here
        moved = admin.execute(
            """UPDATE users SET tenant_id=%s, role='owner',
                      password_hash=%s, totp_secret=NULL,
                      totp_last_counter=NULL, verified_at=%s
                WHERE id=%s""",
            (tid, password_hash, now if verified else None,
             move_uid)).rowcount
        if not moved:
            # the row went while we were working — the household that
            # held it erased itself (that door takes a different lock).
            # Refuse rather than return a user id nothing points at: the
            # session insert would 500 and leave an orphaned tenant.
            raise HTTPException(409, "that account was removed while this "
                                     "was in flight — start again")
        row = {"id": move_uid}
    else:
        # hosted accounts start unverified — verified_at is stamped by
        # the emailed link (or by the reclaim click, which IS that
        # proof). Self-host/DEV signups (test suite, wizard-adjacent)
        # are operator-typed addresses and stay verified so no banner
        # nags them.
        row = admin.execute(
            """INSERT INTO users (tenant_id, email, password_hash,
                                  verified_at)
               VALUES (%s,%s,%s,%s) RETURNING id""",
            (tid, email, password_hash,
             now if (verified or not hosted) else None)).fetchone()
    if hosted:
        # the installed gate writes whatever standing it dictates for a
        # new account inside this same transaction; it records only —
        # anything that talks to an outside service runs off the request
        # afterwards
        try:
            owed_to = ext.gate.provision(admin, tid, invite=inv, ref=ref,
                                         verified=verified,
                                         reclaim=move_uid is not None)
        except ext.GateUnavailable as e:
            # The billing add-on is not loaded, and a household created now
            # would have no billing record. Raised inside the caller's
            # transaction, so the whole creation rolls back; the person is
            # told to come back rather than shown an error page.
            log.error("signup refused: %s", e)
            raise HTTPException(503, "We can't create new accounts right "
                                     "now — please try again shortly.")
    vtoken = (email_verify.create(admin, row["id"])
              if hosted and not verified else None)
    return row["id"], tid, owed_to, vtoken


# How long after a signup the same address and password, sent again, are
# read as the same person repeating the form (see `signup`).
_SIGNUP_REPEAT_WINDOW = dt.timedelta(minutes=15)


@app.post("/api/signup", dependencies=[Depends(limit("signup", *_SIGNUP_PER_IP)),
                                  Depends(_not_demo_instance)])
@documented(response=auth_shapes.SignedIn)
def signup(request: Request, email: str = Form(..., max_length=EMAIL_MAX),
           password: str = Form(...), invite: str = Form(""),
           ref: str = Form(""),
           cf_token: str = Form("", alias=_TS_FIELD)):
    # Human check first: a fake-signup bot costs a whole tenant, and this
    # runs before the password rules, the invite lookup, and the spam-defense
    # network call — nothing expensive happens for a request that fails it.
    if not turnstile.verify(cf_token, security.client_ip(request)):
        raise HTTPException(403, "Please complete the human check and try "
                                 "again.")
    email = email.strip().lower()
    # the login address is also where the household's mail goes; one
    # mailbox, or the To header fans it out to a second nobody verified
    from .mailguard import valid_address
    if not valid_address(email):
        raise HTTPException(400, "enter a valid email address")
    err = passwords.password_error(password)
    if err:
        raise HTTPException(400, err)
    # On a self-hosted box, /api/signup would otherwise let ANY
    # network-reachable visitor create a tenant + owner — and an owner can
    # stream the RLS-bypassing full-DB dump of EVERY household. A gate that
    # fires only once the instance is CLAIMED leaves the install window
    # open: before the operator opens the printed setup link, signup would
    # still answer and hand ownership to whoever asked first, so
    # OIKONOME_SETUP_TOKEN would buy nothing. Self-host bootstraps through the
    # /setup wizard (token-gated) and stays single-household after, so signup
    # is 403 off-hosted whether or not the instance is claimed. Open signup is
    # a hosted-SaaS need only. DEV_MODE is exempt (the multi-tenant test suite
    # mints tenants via signup); production self-host never sets OIKONOME_DEV.
    hosted = env_flag("OIKONOME_HOSTED")
    if not hosted and not DEV_MODE:
        raise HTTPException(
            403, "this instance is claimed through its setup link; open "
                 "signup is a hosted-only feature")
    # the invite-only gate. OIKONOME_HOSTED alone would open
    # signup to the whole internet — hosted signup therefore requires an
    # operator-minted invite bound to this email, unless the operator
    # EXPLICITLY opens it (OIKONOME_OPEN_SIGNUP=1). Invite-required is the
    # safe default.
    invite_gate = hosted and _signup_needs_invite()
    # Defense-in-depth on top of the invite gate: a blocklisted/flagged domain
    # is rejected with the same generic response as a missing invite (no
    # enumeration). Matters most if OIKONOME_OPEN_SIGNUP is ever set.
    from . import spamdefense
    if spamdefense.check("signup", email)["blocked"]:
        raise HTTPException(403, INVITE_MSG)
    # set when this signup redeemed someone's referral; settled off the
    # request once the tenant is committed
    owed_to = None
    # set when this request repeats a signup that has just succeeded
    repeat = False
    admin = tenancy.admin_connect()
    try:
        # Capacity first, cheaply and outside every lock, so an instance at
        # its ceiling turns people away without paying for the hash below.
        # Only a signup WITHOUT an invite can hit the ceiling at all — an
        # invited one already has its seat, and a gated instance answers
        # the invite gate first, as it always did.
        if hosted and not invite_gate and not invite \
                and _intake_full_advisory(admin, email):
            raise HTTPException(503, capacity_msg())
        # The password hash is the expensive part of a signup (argon2id,
        # ~100 ms and 64 MiB by design) and it is computed ONCE, here,
        # before any advisory lock is held: inside the instance-wide intake
        # lock it would serialize every hosted signup on the box. Every road
        # out of this handler pays this hash at the same point, and every
        # taken address one more check against the stored hash, so the
        # taken-address answers stay indistinguishable from each other.
        password_hash = passwords.hash_password(password)
        # The check and the insert must not straddle a TOCTOU window — two
        # concurrent signups for one email would both pass the exists-check,
        # both mint a tenant, and the loser hit the users.email UNIQUE index
        # with a 500 and leave its tenant orphaned. Serialize the claim per
        # email (not one global lock: unrelated hosted signups shouldn't
        # queue) and do the whole thing — check, tenant, user — inside it.
        with admin.transaction():
            admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                          ("oikonome:signup:" + email,))
            # An invite is honoured whenever one is presented — the open
            # switch only decides whether signing up WITHOUT one is
            # allowed. Looking the invite up only behind the gate would
            # mean that the day OIKONOME_OPEN_SIGNUP flips, every invite
            # still in someone's inbox silently loses whatever standing it
            # carried.
            inv = None
            if hosted and invite:
                inv = signup_invites.lookup(admin, invite, email)
            # On a gated instance the one invite-less request that may go
            # on is the same form sent twice: the first request spent this
            # very invite on the household it created. Anything else that
            # carries a spent invite gets the gate's answer below, after
            # the repeat check has had its say.
            spent_for = None
            if invite_gate and inv is None:
                spent_for = signup_invites.spent_by(admin, invite, email) \
                    if invite else None
                if spent_for is None:
                    raise HTTPException(403, INVITE_MSG)
            existing = admin.execute(
                "SELECT u.id, u.tenant_id, u.verified_at, u.password_hash, "
                "(u.created_at > now() - %s) AS fresh, "
                "(u.totp_secret IS NULL AND NOT EXISTS (SELECT 1 FROM "
                " passkeys p WHERE p.user_id = u.id)) AS factorless "
                "FROM users u WHERE u.email=%s",
                (_SIGNUP_REPEAT_WINDOW, email)).fetchone()
            # Every taken address pays the same second hash, verified or
            # not, so the two 409s below stay as alike in time as they are
            # in words; the answer it feeds is only ever different for a
            # caller who typed this account's own password.
            same_password = existing is not None and \
                passwords.verify_password(existing["password_hash"], password)
            if (existing is not None and hosted
                    and existing["verified_at"] is None and same_password
                    and existing["fresh"] and existing["factorless"]
                    and (spent_for is None
                         or spent_for == existing["tenant_id"])):
                # The same form sent twice. A double click, or a second
                # submit after the human check refused the first one's
                # spent token, reaches here a moment after the first
                # request created this very account: same address, same
                # password, minutes old, nothing enrolled yet. That is the
                # person who just signed up, and they get the session the
                # first answer would have given them — not "this address
                # is taken" and a reclaim mail about their own account.
                # Knowing the password is what the sign-in door asks too,
                # and an account with a second factor still goes through
                # that door, never this one.
                taken, pending, repeat = False, None, True
                row, tid, owed_to, vtoken = (
                    {"id": existing["id"]}, existing["tenant_id"], None,
                    None)
            elif spent_for is not None:
                # a spent invite that is not a repeat of its own signup
                # admits nothing: the gate's answer, as before
                raise HTTPException(403, INVITE_MSG)
            elif existing is not None and hosted and existing["verified_at"] is None:
                # Taken but never proven. NOTHING is created and no
                # session is opened: any immediate reclaim — resetting
                # the row's credentials, or wiping its tenant and starting
                # over — is a takeover of whatever that account holds by
                # anyone who merely knows the address, and "unverified" is
                # the normal state of a household that has not clicked
                # its link yet, 2FA enrolled and banks connected. The
                # signup is parked under a one-shot token and the address
                # is mailed; the click proves the mailbox, and only then
                # does /signup/reclaim perform the reclaim.
                #
                # The ANSWER is the same 409 a verified address gets, word
                # for word: the reply must not say which of the two a
                # prober hit. A distinct 200 would tell them the address
                # exists AND is sitting unconfirmed — the pretext a phishing
                # clone of the very mail just sent would want.
                from ..auth import signup_reclaim
                # the password typed here is NOT kept: the clicker sets
                # one on the confirm page, because the person who fills
                # this form and the person who reads that mailbox are
                # different parties in the case this exists for
                pending = None
                if _reclaim_send_allowed(admin, existing["id"]):
                    rtoken = signup_reclaim.create(
                        admin, existing["id"], email, invite, ref)
                    pending = (email, rtoken)
                taken = True
                row, tid, owed_to, vtoken = {"id": None}, None, None, None
            elif existing is not None:
                # a VERIFIED address: the same answer, no mail. The
                # residual (that the address has SOME account) is
                # accepted — the reset door discloses it anyway.
                taken, pending = True, None
            else:
                taken, pending = False, None
                # The instance's account ceiling. Both invite-MINT doors refuse
                # at it, but this is the only door that actually INSERTS a
                # tenant — and the one OIKONOME_OPEN_SIGNUP throws open —
                # so without it the cap bounds the invites and not the
                # accounts. The per-email lock above serializes nothing
                # here: two different addresses never contend, so N
                # concurrent visitors would all provision past the
                # ceiling. Take the same
                # instance-wide lock the mint doors take, and count the
                # same way they do (accounts plus the live unclaimed
                # invites, which are seats already promised), so a signup
                # and a mint can no longer both pass on one remaining seat.
                #
                # An INVITED signup is never refused: minting that invite
                # already claimed its seat, so turning the claim away would
                # spend the seat on nobody. The reclaim door takes its
                # own check where it moves a member into a new household.
                uid, tid, owed_to, vtoken = _provision_household(
                    admin, email=email, password_hash=password_hash,
                    hosted=hosted, inv=inv, ref=ref)
                row = {"id": uid}
                if hosted and inv is None:
                    # LAST, and cheap: the instance-wide lock is held only
                    # from here to the commit a few statements away, and a
                    # refusal rolls the tenant above back with it.
                    _intake_check_exact(admin)
    finally:
        admin.close()
    if owed_to:
        # off the signup request, like the verification mail: a round trip
        # to an outside service and one email on someone ELSE's behalf
        # must not sit in the path of this person's first page load
        import threading
        threading.Thread(target=_deliver_referral, args=(owed_to,),
                         daemon=True).start()
    if taken:
        # Both taken branches answer HERE, after the same work. The pair
        # that has to be indistinguishable is verified-409 against
        # unverified-409: a prober already knows the address exists by
        # then, and what must not leak is whether a live reclaim mail is
        # sitting in that inbox — the pretext a phishing copy of it would
        # want. argon2 dominates the branch that parks (it also writes two
        # rows), and BOTH branches paid for it at the same point above,
        # before any lock, so neither answers sooner than the other.
        if pending is not None:
            import threading
            threading.Thread(target=_deliver_reclaim, args=pending,
                             daemon=True).start()
        raise HTTPException(409, TAKEN_MSG)
    if repeat:
        # the first request already mailed the link and told the operator
        return _login_response(row["id"], tid, request=request)
    if vtoken:
        # out-of-band like the reset mail: a synchronous SMTP send would
        # add a timing oracle and slow every signup on a wobbly relay
        import threading
        threading.Thread(target=_deliver_verification,
                         args=(email, vtoken, tid), daemon=True).start()
    # reached only on the branch that actually provisioned a household —
    # the taken branches raised above, so a prober cannot make the
    # operator's mailbox echo an address that already had an account
    _operator_signup_notice(email, str(tid))
    return _login_response(row["id"], tid, request=request)


@app.post("/api/login", dependencies=[Depends(limit("login", *_LOGIN_PER_IP))])
@documented(response=auth_shapes.SignedIn)
def login(request: Request, email: str = Form(..., max_length=EMAIL_MAX), password: str = Form(...),
          totp_code: str = Form(""),
          cf_token: str = Form("", alias=_TS_FIELD),
          unlock_proof: str = Form("")):
    from ..auth import totp as totp_mod
    from . import security
    # EVERY call is checked, not just the first step. Both steps carry the
    # password, so verifying only the code-less step would let a brute force
    # skip the challenge by always sending a junk totp_code. Tokens are
    # single-use, so pages.js resets the widget after each response.
    # Risk-gated: an IP and account with no recent failures are not asked for
    # a token at all (turnstile.verify_login).
    if not turnstile.verify_login(cf_token, security.client_ip(request), email,
                                  _unlock_proof(request, unlock_proof)):
        raise HTTPException(403, "human_check_failed")
    # account-scoped lockout: source-IP-
    # independent brute defense — see security.account_login_locked
    if security.account_login_locked(email):
        _raise_login_locked(email)
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT id, tenant_id, password_hash, totp_secret, "
            "totp_last_counter FROM users WHERE email=%s",
            (email.strip().lower(),)).fetchone()
    # verify against a dummy hash on unknown users — uniform timing
    ok = _sign_in_verify(email, u["password_hash"] if u else _DUMMY_HASH,
                         password)
    if not u or not ok:
        # NB: a wrong PASSWORD does NOT feed the account lock (that would
        # let anyone with the email DoS the owner) — only second-factor
        # failures below do. Wrong passwords are held by the per-IP limit,
        # an auto-ban strike, and the human-check risk mark (a challenge on
        # the next attempt, which is recoverable in a way a lock is not).
        security.record_auth_failure(security.client_ip(request), email)
        raise ReauthRefused("bad credentials")
    code_id = None          # the recovery code spent, when one was
    if _passkey_only_login_blocked(u):
        # Passkey-only account — the SPA routes this to the
        # WebAuthn sign-in, where the factor is actually presented.
        # A lost-passkey owner escapes with a one-time recovery
        # code (supplied in the code field), the same net TOTP users get.
        if totp_code:
            from ..auth import recovery
            slot = _reserve_login_guess(email)
            with _control_conn() as conn2:
                code_id = recovery.redeem_id(conn2, u["id"], totp_code)
            if code_id is not None:
                security.release_login_guess(slot)
                security.clear_login_failures(email)
                security.clear_challenge_risk(
                    security.client_ip(request), email)
                return _login_response(
                    u["id"], u["tenant_id"],
                    request.headers.get("user-agent", ""), request=request,
                    proof=_password_proof(u, code_id))
            # the kept slot is the account-lock count for this miss
            security.record_auth_failure(security.client_ip(request), email)
            # a code was typed and did not redeem: say so, as the TOTP step
            # does. Answering passkey_required again reads to every client
            # as "no code yet" — the web form re-prompts for the passkey
            # this person has lost, and each retry counts toward the lock
            # without ever saying the code was wrong.
            raise ReauthRefused("bad one-time code")
        if not totp_code:
            # Same as totp_required below: the password step
            # spent the unlock this flow still needs — with a supplied-but-
            # wrong recovery code the spend stays spent
            turnstile.refund_unlock(email)
        raise ReauthRefused("passkey_required")
    if u["totp_secret"]:
        if not totp_code:
            # This request PASSED the human check (possibly by
            # spending the emailed unlock) and the password verified — the
            # flow just isn't finished. Re-arm the exemption so the code
            # step of this same sign-in can pass the check too.
            turnstile.refund_unlock(email)
            raise ReauthRefused("totp_required")
        # password already verified — every code from here on IS a
        # second-factor guess, and its slot in the account lock is taken
        # before it is checked
        slot = _reserve_login_guess(email)
        matched = totp_mod.verify_used(crypto.decrypt_cp(u["totp_secret"]),
                                       totp_code, u["totp_last_counter"])
        if matched is None:
            # a lost-authenticator escape — the same field also
            # accepts a one-time recovery code (burned on use). Only tried
            # when the TOTP check failed, so normal 2FA is unaffected.
            from ..auth import recovery
            with _control_conn() as conn2:
                code_id = recovery.redeem_id(conn2, u["id"], totp_code)
                if code_id is None:
                    # the kept slot is the account-lock count for this miss
                    security.record_auth_failure(
                        security.client_ip(request), email)
                    raise ReauthRefused("bad one-time code")
        else:                            # burn the accepted TOTP step
            with _control_conn() as conn3:
                if not _burn_totp_counter(conn3, u["id"], matched):
                    # a concurrent request already spent this code: a
                    # right code, not a guess, so its slot goes back
                    security.release_login_guess(slot)
                    security.record_auth_failure(
                        security.client_ip(request), email)
                    raise ReauthRefused("bad one-time code")
        security.release_login_guess(slot)
    security.clear_login_failures(email)
    security.clear_challenge_risk(security.client_ip(request), email)
    return _login_response(u["id"], u["tenant_id"],
                           request.headers.get("user-agent", ""),
                           request=request,
                           proof=_password_proof(u, code_id))


def _demo_login_payload(nusers: int, cfg: dict | None) -> dict:
    """Decide what /api/demo-login may reveal. Credentials only when the
    whole instance is ONE user whose tenant is demo-locked — a demo-seeded
    box, where the seeder already printed them and every door is locked.
    Any other shape (multi-user, hosted, real install) gets a bare
    {"demo": false}, so nothing leaks even if a tenant plants a
    demo_login key in its own config."""
    login = (cfg or {}).get("demo_login") or {}
    if (nusers == 1 and (cfg or {}).get("demo_mode")
            and login.get("email") and login.get("password")):
        return {"demo": True, "email": login["email"],
                "password": login["password"]}
    return {"demo": False}


@app.get("/api/demo-login",
         dependencies=[Depends(limit("demo_login", 30, 3600))])
@documented(response=auth_shapes.DemoLogin)
def demo_login():
    """Pre-auth: the demo instance's printed credentials, so the login
    page can pre-fill them."""
    with _control_conn() as conn:
        rows = conn.execute("SELECT tenant_id FROM users LIMIT 2").fetchall()
    cfg = None
    if len(rows) == 1:
        admin = tenancy.admin_connect()
        try:
            row = admin.execute(
                "SELECT config FROM tenant_settings WHERE tenant_id = %s",
                (rows[0]["tenant_id"],)).fetchone()
        finally:
            admin.close()
        cfg = row["config"] if row else None
    return _demo_login_payload(len(rows), cfg)


def _password_proof(u: dict, recovery_code_id=None) -> dict:
    """What a password sign-in verified against (see _proof_still_stands):
    the hash it checked, the TOTP secret it did or did not ask for, and
    the recovery code it spent in place of a factor, when it spent one."""
    proof = {"password_hash": u["password_hash"],
             "totp_secret": u["totp_secret"]}
    if recovery_code_id is not None:
        proof["recovery_code_id"] = recovery_code_id
    return proof


def _proof_still_stands(conn, user_id, proof: dict) -> bool:
    """Whether the credential a sign-in verified is still the account's,
    asked under the factor lock just before the session is written.

    `proof` holds what the sign-in checked against: the `password_hash`
    and `totp_secret` it read, the `recovery_code_id` it spent in place of
    a factor, and/or the `passkey_id` that signed the assertion. A
    reissue deletes the sheet a spent code came from, and a password change or reset rewrites the hash, a factor
    clear or TOTP change rewrites the secret, and every rotation evicts
    the passkeys it does not keep — so a sign-in that verified against
    what a rotation has since replaced finds a mismatch here."""
    row = conn.execute("SELECT password_hash, totp_secret FROM users "
                       "WHERE id=%s", (user_id,)).fetchone()
    if row is None:
        return False
    for col in ("password_hash", "totp_secret"):
        if col in proof and row[col] != proof[col]:
            return False
    # A bare password passed only because the account had no passkey when
    # it was asked (_passkey_only_login_blocked): one enrolled since makes
    # it as short of a factor as an authenticator would, and the rotation
    # that came with it could not see this session. Read on this
    # connection; _has_passkey would take a second one.
    if (env_flag("OIKONOME_HOSTED") and "password_hash" in proof
            and not row["totp_secret"] and not proof.get("passkey_id")
            and proof.get("recovery_code_id") is None
            and conn.execute("SELECT 1 FROM passkeys WHERE user_id=%s "
                             "LIMIT 1", (user_id,)).fetchone()):
        return False
    if proof.get("passkey_id") and conn.execute(
            "SELECT 1 FROM passkeys WHERE id=%s AND user_id=%s",
            (proof["passkey_id"], user_id)).fetchone() is None:
        return False
    # a code from a sheet that a reissue voided meanwhile: the reissue has
    # swept every session it could see, and this one it could not
    if proof.get("recovery_code_id") is not None:
        from ..auth import recovery
        if not recovery.still_issued(conn, user_id,
                                     proof["recovery_code_id"]):
            return False
    return True


def _set_signin_passkey(conn, passkey_id) -> None:
    """Name the passkey a sign-in was signed by for the rest of the
    caller's transaction. The sessions and device_tokens rows inserted in
    it take that id through their signin_passkey_id default (migration
    187), so removing the key can end them; None or no call leaves it
    NULL. Transaction-local, so a pooled connection never carries it on."""
    conn.execute("SELECT set_config('oikonome.signin_passkey', %s, true)",
                 (str(passkey_id) if passkey_id else "",))


def _login_response(user_id, tenant_id, user_agent: str = "",
                    request: Request | None = None,
                    proof: dict | None = None) -> Response:
    # record where the session was opened from, under the same
    # trusted-proxy policy as the rate limiter — X-Forwarded-For only
    # counts when the peer passes client_ip's trust gate; taking the
    # header blind would let any client write a forged address into its
    # own session row, and the sessions panel would show the lie as fact.
    ip = ""
    if request is not None:
        from .security import client_ip
        ip = client_ip(request)
        ip = "" if ip == "?" else ip
    # One checkout for both writes: login is the hottest auth path and a
    # small host's connection budget is tight, so the ticket rides the
    # session's connection rather than taking a second one.
    #
    # The session and the mint ticket are bearer credentials, so they are
    # planted the way every other one is: in one transaction that takes
    # the per-user factor lock first. The sign-in verified its password,
    # code or passkey before this, with no lock held (argon2 is slow by
    # design), and a password change, reset or factor clear can commit in
    # that gap — revoking every session and ticket it can see, which does
    # not yet include this one. Under the lock the two are ordered: a
    # sign-in that gets here first is revoked by the rotation behind it,
    # and one that gets here second re-checks its `proof` and finds the
    # credential it verified is no longer the account's.
    with _control_conn() as conn, conn.transaction():
        _lock_user_factors(conn, user_id)
        if proof is not None and not _proof_still_stands(conn, user_id,
                                                         proof):
            raise ReauthRefused("bad credentials")
        # The key that signed this sign-in is written on the session it
        # opens, so removing the key can end it (passkey_delete). The
        # column's default reads it from this transaction-local setting.
        _set_signin_passkey(conn, (proof or {}).get("passkey_id"))
        token = sessions.create_session(conn, user_id, tenant_id, user_agent,
                                        ip=ip)
        ticket = device_tokens.issue_mint_ticket(conn, user_id, token)
        # Whoever can sign in does not need a factor-clearing reset, and if
        # it was not them who asked for one, it must not land: every live
        # sign-in cancels a pending cooling-off request (auth/factor_reset).
        from ..auth import factor_reset
        if factor_reset.cancel_for_user(conn, user_id, reason="sign-in"):
            log.info("pending factor reset cancelled by sign-in")
    # Secure only when the request actually arrived over https — a Secure
    # cookie on http://192.168.x.x silently vanishes and bricks LAN
    # installs. Reverse proxies must forward X-Forwarded-Proto AND pass
    # the same trust gate as client_ip (listed in OIKONOME_TRUSTED_PROXIES,
    # or the host forwarder of a loopback-only bind) — a client's own
    # forged proto must not shape its cookie
    scheme = request_scheme(request) if request is not None else "http"
    # A native app cannot rely on the cookie above: iOS exposes no
    # Set-Cookie to the app's fetch and its jar does not carry the session
    # to the very next request, so a sign-in there authenticates and then
    # fails to mint its device token — a login that will not stick, with
    # nothing wrong on either side that a log could show. So the
    # response also carries an explicit one-shot ticket good for exactly
    # that exchange (issued above, on the session's own connection).
    # Browsers ignore it and keep using the cookie.
    resp = Response(json.dumps({"ok": True, "mint_ticket": ticket}),
                    media_type="application/json")
    resp.set_cookie(sessions.COOKIE_NAME, token, httponly=True,
                    secure=(scheme == "https") and not DEV_MODE,
                    samesite="lax",
                    max_age=int(sessions.SESSION_TTL.total_seconds()))
    return resp


def _clear_session_cookie(resp: Response, request: Request) -> None:
    # deletion must carry the SAME attributes the cookie was
    # set with — browsers key cookies on (name, domain, path) plus the
    # secure partition, so a mismatched delete can be ignored and leave a
    # dead session cookie behind.
    resp.delete_cookie(
        sessions.COOKIE_NAME, httponly=True,
        secure=(request_scheme(request) == "https") and not DEV_MODE,
        samesite="lax")


@app.post("/api/logout")
@documented(response=Ok, body=auth_shapes.LogoutBody)
def logout(request: Request, body: dict | None = Body(None)):
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    # The browser names its own web-push endpoint when it has one. A push
    # subscription is not tied to a session, so without this it outlives
    # the sign-out: on a shared browser the next person to use it keeps
    # getting this household's verdict text and alert titles.
    push_endpoint = (str(body.get("push_endpoint") or "")
                     if isinstance(body, dict) else "")
    with _control_conn() as conn:
        # Signing out must also void the mint ticket the login response
        # carried: it is a bearer that turns into a 90-day device token,
        # and on a shared machine the next person can read it out of the
        # login response after the cookie is long gone.
        sess = sessions.lookup_session(conn, token)
        if sess is not None:
            device_tokens.revoke_mint_tickets(conn, sess["user_id"])
            if push_endpoint:
                # only this user's row for this browser — the endpoint is
                # the browser's, the other devices' subscriptions stay
                conn.execute("DELETE FROM push_subscriptions "
                             "WHERE user_id=%s AND endpoint=%s",
                             (sess["user_id"], push_endpoint))
        sessions.revoke_session(conn, token)
        # A phone signs out with its device token rather than a cookie.
        # Logout is reachable under every lockout, so this is the one door
        # a frozen or not-yet-enrolled account's phone can use to leave
        # without its 90-day bearer (and the widget token under it)
        # staying live on the server.
        auth = request.headers.get("authorization", "")
        if auth.startswith("Bearer " + device_tokens.PREFIX):
            device_tokens.revoke_by_token(conn, auth[len("Bearer "):])
    resp = Response('{"ok": true}', media_type="application/json")
    _clear_session_cookie(resp, request)
    return resp


def _started_by_a_person(request: Request) -> bool:
    """True when this GET is someone following a link or typing the URL,
    rather than a page pulling the route in as a sub-resource.

    The app's CSRF model (web/security.py) checks Origin/Referer on
    POST/PUT/PATCH/DELETE and treats GET as safe. Sign-out by GET is not
    safe: it revokes the session and burns every unspent mint ticket, and
    SameSite=Lax still attaches the cookie to cross-site GETs, so an
    `<img src="https://…/logout">` on any page would sign a visitor out
    and hand them a sign-in form a phishing page can imitate.

    Fetch metadata is the instrument that fits. Referer cannot carry this
    alone: a page can strip it (rel=noreferrer, a meta refresh) and an
    ABSENT claim has to stay allowed, or curl and old browsers lose the
    only door a frozen account has. Sec-Fetch-* are forbidden header
    names, so page script can neither forge nor remove them. A real
    sign-out is a top-level document navigation the person started —
    mode=navigate, dest=document, and a site of none (typed or
    bookmarked), same-origin, or same-site (a link from the marketing
    domain). An image, script, XHR, prefetch or cross-site redirect
    fails at least one of the three.

    A request carrying no fetch metadata at all falls back to the same
    Origin/Referer host check the write middleware uses, absent claim
    allowed included — that is the pre-Sec-Fetch browser and the typed
    URL, both of which must keep working."""
    dest = request.headers.get("sec-fetch-dest", "").lower()
    mode = request.headers.get("sec-fetch-mode", "").lower()
    site = request.headers.get("sec-fetch-site", "").lower()
    if dest or mode or site:
        return (mode == "navigate" and dest == "document"
                and site in ("", "none", "same-origin", "same-site"))
    claim = (request.headers.get("origin")
             or request.headers.get("referer") or "")
    if claim:
        # claim_netloc answers None for a claim that does not parse; that
        # is a claim naming some other host, so it compares unequal.
        return security.claim_netloc(claim) == request.headers.get("host", "")
    return True


@app.get("/logout")
def logout_page(request: Request):
    """Sign out from a plain link, then land on the sign-in form.

    `current_user` carves this path out three times — an account under
    any lockout status is frozen out of everything
    EXCEPT logout, so the route it names has to exist or those doors
    answer 404 and the browser keeps its dead session. It is also the
    only way to reach the sign-in form once /login redirects a live
    session into the app: signing in as someone else is sign out, then
    sign in."""
    if not _started_by_a_person(request):
        from fastapi.responses import JSONResponse
        security._sec_event("cross_origin_logout",
                            security.current_ip() or "-", route="/logout")
        return JSONResponse({"detail": "cross-origin sign-out blocked"},
                            status_code=403)
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    if token:
        with _control_conn() as conn:
            sess = sessions.lookup_session(conn, token)
            if sess is not None:
                device_tokens.revoke_mint_tickets(conn, sess["user_id"])
            sessions.revoke_session(conn, token)
    from fastapi.responses import RedirectResponse
    resp = RedirectResponse("/login", status_code=303)
    _clear_session_cookie(resp, request)
    return resp


def _proved_passkey_or_refuse(user_id, keep_passkey_id):
    """The passkey id a caller's proof names, but only while that passkey
    still exists. Returns it, or None when nothing was named; raises the
    ordinary elevation refusal when the name is dangling.

    The name can outlive the credential. `sessions.elevated_passkey_id` is
    deliberately NOT a foreign key (migration 120), and nothing clears it
    when a key is deleted, so: elevate with passkey A, delete A on the
    Security page (allowed while B remains), then change the password
    inside the same ten-minute window. The rotation would keep "A" and
    delete every other key — B included — leaving an account with no
    passkey and no TOTP, password-only login re-enabled, and a response
    reporting a key kept that does not exist. A step-up TICKET minted
    against A and redeemed after A was deleted names it the same way.

    So a name whose row is gone is not a proof of anything, and the
    rotation is refused rather than run without a factor to keep. Same
    answer the caller who never elevated gets, so the clients open the
    same sheet — and re-proving with a key they still have then works.

    Checked BEFORE the caller mutates anything: these connections are
    autocommit, so a refusal raised later would leave a half-rotated
    account behind.
    """
    if not keep_passkey_id:
        return None
    with _control_conn() as conn:
        alive = conn.execute(
            "SELECT 1 FROM passkeys WHERE id=%s AND user_id=%s",
            (keep_passkey_id, user_id)).fetchone()
    if alive:
        return keep_passkey_id
    raise HTTPException(403, detail={"error": "elevation_required",
                                     "fresh": False})


# THE CANONICAL LOCK ORDER for every account-security door, and the one
# thing to keep straight when adding another.
#
#     1. the per-user factor lock, "oikonome:passkeys:<user id>"
#     2. the household's `tenant_settings` row, when the door pauses the
#        SMS number (reset._unverify_sms_number / _drop_sms_number)
#     3. only then any write to that user's `users` row
#
# An OWNER's rotation then takes the household-member lock (after the
# settings row) and, under it, the factor lock of each member it removes
# (reset.evict_invite_footholds). That is the one place a factor lock is
# taken second, so a member's own door — which holds its factor lock from
# step 1 — never asks for the household-member lock: it removes nobody,
# and asking would close a cycle with the owner removing that member
# (reset._cancel_invites_and_read_invitees).
#
# Step 2 comes before step 3 because of a cycle the deadlock detector
# cannot see. A settings save holds `tenant_settings` on a TENANT
# connection and, still inside that lock, a legacy step-up burns the TOTP
# counter — an UPDATE of the `users` row — on a separate CONTROL
# connection. A rotation that had already written `users` and then waited
# on `tenant_settings` would close the loop through two connections of one
# request; PostgreSQL sees one of them merely idle in transaction, so it
# reports no deadlock and both requests would wait for good. With the
# settings row taken first, the rotation waits holding no `users` row, the
# counter burn goes through, the save commits, and the rotation follows.
# The rule, stated generally: never wait on `tenant_settings` while
# holding a `users` row. (The control pool's lock wait is capped as well —
# tenancy's control limits — so a cycle missed here ends in a 409, not a
# hang; the order is what keeps it from happening at all.)
#
# Both are real locks in one lock manager — an advisory lock and the
# row-exclusive lock an UPDATE takes are interchangeable as far as
# PostgreSQL's deadlock detector is concerned — so two doors that take them
# in opposite orders deadlock, and the loser is aborted with 40P01 (an
# uncaught 500). It is not hypothetical: the web Settings tab and the
# mobile Security screen are two clients on one account, and a double
# submit is one client on its own.
#
# The TOTP doors take the lock first because their whole question ("would
# this leave the account with no factor?") has to be asked under it. A
# password- or email-change door that updated `users` first and reached
# the lock later, inside its rotation (auth/posture), would invert that
# order — and since each rotation runs as ONE transaction, the row lock is
# held until COMMIT and the cycle is real. Every door here takes the factor lock as
# the first statement of its transaction, so the order is the same
# everywhere and no cycle exists.
#
# `pg_advisory_xact_lock` is re-entrant within a transaction, so a caller
# that takes it here and a callee that takes it again is fine.
def _lock_user_factors(conn, user_id) -> None:
    """Take the per-user factor lock. FIRST, before touching `users` —
    see the canonical lock order above. The key lives with the reset,
    which takes the same lock before it evicts anything."""
    reset_mod.lock_user_factors(conn, user_id)


def _wants_reissue(value) -> bool:
    """The opt-in a client sends to say it shows a reissued recovery sheet
    (form field or JSON value). Read leniently — a spelling a client got
    wrong must not silently leave the old sheet standing."""
    return value is True or value == 1 or (
        isinstance(value, str) and value.strip().lower() in ("1", "true"))


def _caller_still_signed_in(conn, user) -> None:
    """Under the per-user factor lock, in the transaction that plants a
    factor or a bearer credential: refuse with 401 when the session or
    device token this caller authenticated with is gone (see
    auth/posture.caller_still_signed_in). Script and widget tokens never
    reach these doors."""
    posture.caller_still_signed_in(conn, user)


@contextlib.contextmanager
def _still_signed_in_under_factor_lock(user):
    """For a door whose write lands on ANOTHER connection (a tenant one, for
    a table under row-level security): hold the per-user factor lock, on a
    control connection, for as long as the block runs, after refusing with
    401 if the caller's session is already gone.

    The write inside the block commits while the lock is still held, so the
    order against a reset is the one `_caller_still_signed_in` describes —
    the reset, which takes the same lock first, either finds the row and
    removes or pauses it, or has already removed the caller's session and
    the door writes nothing.

    Only the re-check and the write belong inside. The lock and its
    control connection are shared with every door of this account, and
    the connection with every request on the instance, so anything slow —
    resolving a caller-supplied hostname, an argon2 hash, mail — is done
    before the block opens. A hostname check the write repeats on its way
    to the database is answered from what the door already resolved
    (netguard.no_lookups), never from a nameserver."""
    from . import netguard
    with _control_conn() as conn, conn.transaction():
        _lock_user_factors(conn, user["user_id"])
        _caller_still_signed_in(conn, user)
        with netguard.no_lookups():
            yield


@app.post("/api/password/change",
          dependencies=[Depends(limit("password_change", 5, 3600))])
@documented(response=auth_shapes.PasswordChanged, body=auth_shapes.PasswordChangeBody)
def password_change(request: Request, user: dict = Depends(current_user),
                    body: dict = Body(...)):
    """Change the signed-in user's password. Re-verifies the current
    password (argon2 — constant-time by construction) and, when 2FA is
    enrolled, the current TOTP code; then swaps the hash and revokes every
    OTHER session (mirror of the TOTP-confirm pattern: a hijacked session
    must not survive a credential change). The calling session stays alive."""
    demoguard.deny_shared_login(user)
    current = str(body.get("current_password") or "")
    new = str(body.get("new_password") or "")
    code = str(body.get("totp_code") or "")
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT password_hash, totp_secret FROM users WHERE id=%s",
            (user["user_id"],)).fetchone()
    # verify against a dummy hash if the row vanished — uniform timing
    # A wrong password at this door is a password guess like any other,
    # or a session thief could grind it here and then walk through every
    # password-only door; it spends the session's step-up budget.
    if not _in_session_password_ok(user["user_id"], u, current,
                                   user.get("email", ""), "password_change"):
        raise ReauthRefused("wrong password")
    # Validate the NEW password BEFORE burning single-use factors.
    # password_error includes the HIBP breached-password lookup on hosted —
    # a result no client can predict — so consuming the TOTP counter or a
    # one-time recovery code first would make each rejected candidate
    # silently cost a passkey-only user one of their eight codes and walk
    # them toward lockout.
    err = passwords.password_error(new)
    if err:
        raise HTTPException(400, err)
    recovery_code = str(body.get("recovery_code") or "")
    # the ONE key the eviction below may keep — the credential that proved
    # this caller, not merely one that was used recently
    keep_passkey = None
    # argon2id is ~100 ms and 64 MiB by design, so it is paid before the
    # rotation's transaction opens: nothing expensive runs while a lock is
    # held.
    new_hash = None
    if "totp_code" in body or "recovery_code" in body:
        # LEGACY: the store apps send the code / recovery-code KEY with
        # the change (empty until their totp_required prompt fills it) —
        # run the same checks, with the same 401s, as before
        if u["totp_secret"] and not code:
            raise ReauthRefused("totp_required")
        # Hashed before any of those one-time proofs is spent, for the
        # reason the new password is validated first: a busy hasher
        # answers 503 "try again", and the retry must find the
        # authenticator step, recovery code or passkey ticket it carries
        # still unspent.
        new_hash = passwords.hash_password(new)
        if u["totp_secret"]:
            if not _totp_consume(user["user_id"], u["totp_secret"], code):
                raise ReauthRefused("bad one-time code")
        # passkey-only accounts present a recovery code instead of TOTP
        keep_passkey = _require_passkey_stepup(
            user["user_id"], u["totp_secret"], recovery_code)
    elif u["totp_secret"] or (env_flag("OIKONOME_HOSTED")
                              and _has_passkey(user["user_id"])):
        # The current password above is the change's own input, and for a
        # plain account it was the whole re-auth. An account with a second
        # factor owed that factor here too; the elevation window is where
        # it was collected. A session+password thief on such an account
        # therefore still cannot rotate the password.
        _require_elevation(user)
        keep_passkey = _elevation_passkey(user)
    # A proof that names a passkey which is no longer there is no proof —
    # refuse before a single row is written (see _proved_passkey_or_refuse).
    keep_passkey = _proved_passkey_or_refuse(user["user_id"], keep_passkey)
    if new_hash is None:
        # the elevation road spends nothing single-use, so its hash waits
        # until the window has been checked — a refused elevation pays none
        new_hash = passwords.hash_password(new)
    # A client that shows a reissued recovery sheet says so; an older build
    # keeps the sheet it has, which it could otherwise lose unseen. The
    # batch rides an unpooled admin connection, opened here, before the
    # lock, when there is a sheet to void or one to mint.
    reissue = _wants_reissue(body.get("reissue_codes"))
    from ..auth import recovery
    with recovery.issue_staged(
            tenancy.admin_connect,
            reissue or _has_recovery_sheet(user["user_id"])) as batch:
      with _control_conn() as conn:
        # ONE transaction for the whole rotation. The new password and the
        # eviction of everything the old one could still reach are a
        # single act, and a rotation that half happens is worse than one
        # that does not: the eviction can still REFUSE (a passkey deleted
        # between the pre-flight check and its lock), and inside the
        # transaction that refusal rolls the whole act back, so the answer
        # is true either way.
        with conn.transaction():
            # The CREDENTIAL rotation (auth/posture): the factor lock
            # first, the caller re-checked, the household's settings row,
            # then sessions, devices, tickets, passkeys (the one that
            # proved this caller kept), script tokens, support grants,
            # webhooks, push (this browser's kept), pending recoveries, and
            # the sheet voided or reissued. The password after it: the
            # users row comes last in the lock order.
            rotated = posture.rotate(
                conn, batch, user, posture.CREDENTIAL, mint=reissue,
                keep_passkey=keep_passkey,
                keep_push_endpoint=str(body.get("keep_push_endpoint") or ""))
            conn.execute("UPDATE users SET password_hash=%s WHERE id=%s",
                         (new_hash, user["user_id"]))
    _notify_security_change(
        user, posture.notice("password", posture.CREDENTIAL, rotated))
    # The counts let the client say what the rotation actually cost —
    # a passkey that stops working with no explanation reads as a bug.
    return {"ok": True, **rotated}


def _has_recovery_sheet(user_id) -> bool:
    """Whether the account holds a recovery sheet a rotation may void —
    the cheap read that decides whether a door opens its admin connection
    before the lock (the rotation asks again under it)."""
    with _control_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM recovery_codes WHERE user_id=%s LIMIT 1",
            (user_id,)).fetchone() is not None


def _members_public(members: list[dict]) -> list[dict]:
    """The removed members as a rotation door answers them."""
    return posture.members_public(members)


def _check_password(user_id: str, password: str,
                    route: str = "step_up") -> dict:
    """The password half of a step-up: verify it (constant-time, dummy hash
    for a vanished row) and return the user row; a miss is a 401 that also
    counts as an auth failure at the login door. Nothing is consumed, so
    it is safe to call once before a ceremony and again after it. `route`
    names the door in the strike log (elevate vs. a legacy per-request
    step-up), nothing else changes with it."""
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT email, password_hash, totp_secret FROM users WHERE id=%s",
            (user_id,)).fetchone()
    # A wrong password here is a guess from inside the session: it spends
    # the session's step-up budget, and a locked session is refused first.
    if not _in_session_password_ok(user_id, u, password,
                                   (u or {}).get("email", ""), route):
        raise ReauthRefused("password_required: confirm your password "
                            "to change two-factor settings")
    return u


def _step_up_precheck(user_id: str, password: str, totp_code: str) -> None:
    """The step-up, checked BEFORE a WebAuthn registration ceremony — and
    without consuming anything, so the real step-up on the route that
    persists the key (`_step_up` + `_require_live_totp`) still runs on the
    same password and the same code.

    Why both: the browser asks the authenticator to CREATE the credential
    between /api/passkeys/options and /api/passkeys. A password manager or
    platform authenticator saves that credential the moment the user
    approves the prompt — so were the password only found wrong at
    persist time, the server would store nothing but the person would be left with a
    passkey in their vault that never worked. Refusing to mint the challenge
    on a wrong password (or a wrong live code) means the ceremony never
    starts, and the only passkeys that exist are ones the server kept."""
    u = _check_password(user_id, password)
    if u["totp_secret"]:
        if not totp_code:
            raise ReauthRefused("totp_required")
        from ..auth import totp as totp_mod
        slot = _reserve_step_up_guess(user_id)
        if not totp_mod.verify(crypto.decrypt_cp(u["totp_secret"]),
                               totp_code):
            # nothing is consumed here, but a wrong code is still a guess
            _step_up_factor_miss(user_id, u["email"], "step_up", slot)
            raise ReauthRefused("bad one-time code")
        security.release_step_up_guess(slot)


def _step_up(user_id: str, password: str, recovery_code: str = "",
             route: str = "step_up") -> None:
    """Re-verify the account password for a security-posture change.

    Were adding a second factor to need only a LIVE SESSION, a stolen one
    could enroll its own TOTP or passkey and then revoke the real owner's
    sessions — theft escalated into lockout, using the 2FA machinery as
    the weapon. Re-auth breaks that: a session thief has the cookie, not
    the password.

    Guards the FIRST factor on enroll/confirm — once TOTP exists, those
    routes demand a code from the current authenticator instead, which is a
    stronger proof than the password and is checked by the callers. Turning
    2FA OFF is the exception: disable requires BOTH this password check and
    a live code, because it's a downgrade, not a rotation.

    Mirrors password_change: argon2 is constant-time by construction, and a
    vanished row verifies against a dummy hash so timing can't distinguish
    "no such user" from "wrong password".
    """
    u = _check_password(user_id, password, route=route)
    # A passkey-only account signs in with a possession factor, so the
    # password is NOT sufficient proof for ANY posture change — including
    # passkey add/remove. Exempting the passkey-management surface would
    # let a session+password thief strip the owner's only passkey (dropping
    # the account to zero factors → password-only login re-enabled →
    # durable takeover) or graft on their own key. Every posture change
    # demands a recovery code for such accounts. First-factor bootstrap
    # still works: with no passkey/TOTP yet, _require_passkey_stepup is a
    # no-op.
    _require_passkey_stepup(user_id, u["totp_secret"], recovery_code)


def _require_live_totp(user_id: str, totp_code: str) -> None:
    """The caller-side half of a posture-change step-up on a TOTP account:
    require + verify a LIVE code from the current authenticator (mirrors
    password_change / totp_disable). _step_up guards the password + the
    passkey-only recovery path; a TOTP account additionally owes a live code
    here, or a password+session thief could rotate recovery codes / enroll a
    passkey and bypass the second factor. No-op when TOTP isn't enrolled."""
    with _control_conn() as conn:
        u = conn.execute("SELECT totp_secret FROM users WHERE id=%s",
                         (user_id,)).fetchone()
    if u and u["totp_secret"]:
        if not totp_code:
            raise ReauthRefused("totp_required")
        if not _totp_consume(user_id, u["totp_secret"], totp_code):
            raise ReauthRefused("bad one-time code")


# ---- session elevation ("sudo mode") ---------------------------------------
# Demanding the password (+ live TOTP / passkey step-up) at every
# account-security door on EVERY request costs Settings a password field
# per card. Identity is re-proved ONCE instead — by exactly the proofs
# those doors demand — and stamped on THIS session row; inside the window
# the doors
# read the stamp. The threat model is unchanged: a SESSION THIEF (cookie,
# no password/passkey) still cannot elevate, and cannot borrow the owner's
# other session's stamp because it lives on the row, not the user.
ELEVATION_TTL = dt.timedelta(minutes=10)
# the most of a request's own upload time the elevation check forgives
ELEVATION_ARRIVAL_CREDIT_MAX = dt.timedelta(minutes=30)


def _elevation_row(user: dict) -> dict | None:
    """(elevated_at, db_now) for the principal's OWN session row — the
    cookie session or the mobile device token, which is a session by
    another name. None for a script token: it has no session, and a
    long-lived collector credential must never become a sudo window.
    The clock is the database's on both reads and the stamp, so the
    window cannot drift with the app host's."""
    if user.get("script_token"):
        return None
    # The id comes off the row current_user just resolved for THIS
    # request's credential; the user_id clause is belt and braces so no
    # future caller can hand this a foreign session id.
    if user.get("device_id"):
        sql = ("SELECT elevated_at, elevated_passkey_id, now() AS db_now "
               "FROM device_tokens "
               "WHERE id = %s AND user_id = %s AND revoked_at IS NULL")
        key = user["device_id"]
    elif user.get("session_id"):
        sql = ("SELECT elevated_at, elevated_passkey_id, now() AS db_now "
               "FROM sessions WHERE id = %s AND user_id = %s")
        key = user["session_id"]
    else:
        return None
    with _control_conn() as conn:
        return conn.execute(sql, (key, user["user_id"])).fetchone()


def _elevation_passkey(user: dict) -> str | None:
    """The passkey that opened THIS session's still-open window, if a
    passkey opened it. None when the window is shut or the proof was a
    password or a recovery code — in which case a credential rotation keeps
    no key at all."""
    row = _elevation_row(user)
    if not row or not row["elevated_at"] or not row["elevated_passkey_id"]:
        return None
    if row["db_now"] - row["elevated_at"] >= ELEVATION_TTL:
        return None
    return str(row["elevated_passkey_id"])


def _elevation_age(user: dict) -> dt.timedelta | None:
    """How old this session's proof is; None when it never proved. A
    principal with no session row (script token) is refused outright."""
    row = _elevation_row(user)
    if row is None:
        raise HTTPException(
            403, "elevation needs a signed-in session — a script token "
                 "cannot re-prove identity")
    if not row["elevated_at"]:
        return None
    return row["db_now"] - row["elevated_at"]


def _elevation_state(user: dict) -> dict:
    """The shape GET /api/auth/elevation and a successful elevate return:
      {"elevated": bool, "until": iso | null,
       "methods": ["passkey"] | ["passkey", "password"] | ["password"]
                  | ["passkey", "recovery+password"],
       "totp": bool}
    `methods` names the proofs the client may collect, preferred first:
    the passkey where one exists; the password too when the account ALSO
    has TOTP (a device without the key falls back to password + code
    instead of burning a recovery code) — but NOT for a passkey-only
    hosted account, where the password is not a factor (the rule
    _require_passkey_stepup enforces). Such an account's lost-key
    fallback is a recovery code TOGETHER with the password,
    "recovery+password", so the client collects both; `totp` says a live
    code goes with the password."""
    row = _elevation_row(user)
    if row is None:
        raise HTTPException(
            403, "elevation needs a signed-in session — a script token "
                 "cannot re-prove identity")
    at = row["elevated_at"]
    elevated = bool(at) and row["db_now"] - at < ELEVATION_TTL
    has_totp = bool(user.get("has_totp"))
    methods = ["password"]
    if _has_passkey(user["user_id"]):
        methods = ["passkey"]
        if has_totp or not env_flag("OIKONOME_HOSTED"):
            methods.append("password")
        else:
            methods.append("recovery+password")
    return {"elevated": elevated,
            "until": (at + ELEVATION_TTL).isoformat() if elevated else None,
            "methods": methods, "totp": has_totp}


def _stamp_elevation(user: dict, passkey_id: str | None = None) -> None:
    """Open the window on THIS row only, recording WHICH passkey proved it.

    Always written, never merged: an elevation re-proved with a password or
    a recovery code must CLEAR the key an earlier one recorded, or the
    rotation that follows would spare a key nobody proved in this window."""
    with _control_conn() as conn:
        if user.get("device_id"):
            conn.execute("UPDATE device_tokens SET elevated_at = now(), "
                         "elevated_passkey_id = %s WHERE id = %s",
                         (passkey_id, user["device_id"]))
        else:
            conn.execute("UPDATE sessions SET elevated_at = now(), "
                         "elevated_passkey_id = %s WHERE id = %s",
                         (passkey_id, user["session_id"]))


def _require_elevation(user: dict, *, fresh_seconds: int | None = None,
                       password: str = "", totp_code: str = "",
                       recovery_code: str = "",
                       as_of_arrival: "Request | None" = None) -> None:
    """The re-auth gate every account-security door now calls.

    LEGACY first: when the request carries a password (or a recovery
    code / step-up ticket) it is an older store app build that still
    re-proves per request — run exactly the checks the door ran before (`_step_up`
    + a live code on a TOTP account), so those clients keep working and
    a wrong proof fails exactly as it did.

    Otherwise the session must be inside its window — and inside
    `fresh_seconds` when the door is irreversible enough that a
    minutes-old proof is too stale (account delete, the everything
    export). The refusal is a 403 with a structured detail the clients
    key on to run the elevate sheet and retry; it is NOT a 401, which the
    SPA reads as a lost session. A TOTP account's live code was collected
    at elevate time and is not asked for again inside the window.

    Nothing here weakens the door: an unelevated call with no proof in
    the body is refused, which is precisely what a session thief sends."""
    if password or recovery_code:
        _step_up(user["user_id"], password, recovery_code)
        _require_live_totp(user["user_id"], totp_code)
        return
    age = _elevation_age(user)
    if age is not None and as_of_arrival is not None:
        # judged as of the request's arrival: the body it carried (a
        # 500 MB archive on a slow uplink) must not spend the window
        arrived = getattr(as_of_arrival.state, "arrived_at", None)
        if arrived is not None:
            # capped: a body stretched on purpose must not hold a window
            # open for hours; the cap is the longest a capped upload can
            # legitimately take on a slow uplink
            credit = min(max(0.0, time.monotonic() - arrived),
                         ELEVATION_ARRIVAL_CREDIT_MAX.total_seconds())
            age = max(dt.timedelta(0), age - dt.timedelta(seconds=credit))
    limit_ = ELEVATION_TTL
    if fresh_seconds is not None:
        limit_ = min(limit_, dt.timedelta(seconds=fresh_seconds))
    if age is None or age >= limit_:
        raise HTTPException(403, detail={"error": "elevation_required",
                                         "fresh": bool(fresh_seconds)})


@app.get("/api/auth/elevation")
@documented(response=auth_shapes.Elevation)
def elevation_status(user: dict = Depends(current_user)):
    """Is this session inside its sudo window, and what proof opens it."""
    return _elevation_state(user)


# 10 per hour: the doors this window opens throttle their per-request
# proofs at 5–10/h each (password_change, account_delete, totp_disable…),
# and one window opens all of them, so the guess budget is the tightest of
# the set, not login's 10 per 5 minutes.
@app.post("/api/auth/elevate",
          dependencies=[Depends(limit("elevate", 10, 3600))])
@documented(response=auth_shapes.Elevation, body=auth_shapes.ElevateBody)
def elevate(user: dict = Depends(current_user), body: dict = Body(...)):
    """Open the window on this session. Returns the GET shape. Exactly the
    proofs the doors take per request:
      {"password", "totp_code"}     — password accounts (code when enrolled)
      {"password", "recovery_code"} — a TOTP account whose authenticator
                                      is lost: the code stands in for the
                                      second factor, as at login
      {"stepup_ticket"}             — the WebAuthn assertion's ticket
                                      (/api/stepup/passkey); the passkey IS
                                      the factor, no password needed
      {"password", "recovery_code"} — lost-KEY fallback on a hosted
                                      passkey-only account: the code
                                      stands in for the passkey and the
                                      password still has to be proved, so
                                      one leaked sheet of codes plus a
                                      live session opens nothing. A
                                      recovery code is a stand-in for a
                                      factor, never for the whole proof —
                                      alone it opens nothing anywhere
    This door takes a password guess, and a wrong one — password or code —
    counts as a login failure so the lock bucket and auto-ban see it. The
    stamp is written only after the proof — a session thief who reaches
    this door leaves with nothing."""
    if _elevation_row(user) is None:
        raise HTTPException(
            403, "elevation needs a signed-in session — a script token "
                 "cannot re-prove identity")
    ticket = str(body.get("stepup_ticket") or "")
    recovery_code = str(body.get("recovery_code") or "")
    password = str(body.get("password") or "")
    totp_code = str(body.get("totp_code") or "")
    # legacy clients send the ticket in the recovery_code field; they keep
    # working
    if not ticket and recovery_code.startswith("pkstep-"):
        ticket, recovery_code = recovery_code, ""
    proved_by_passkey = None
    # Set when the proof included a real second factor — a passkey, a live
    # authenticator code or a recovery code. Whoever holds one does not
    # need a factor-clearing recovery, and if it was not them who asked for
    # it, it must not land. A bare password on a factorless account proves
    # nothing a recovery would take away, so it stops nothing.
    proved_factor = False
    if ticket:
        from ..auth import passkeys
        with _control_conn() as conn:
            ok, proved_by_passkey = passkeys.redeem_stepup_ticket(
                conn, user["user_id"], ticket)
        if not ok:
            security.record_auth_failure(security.current_ip() or "-",
                                         user.get("email", ""),
                                         route="elevate")
            raise ReauthRefused(
                "passkey check failed: that confirmation is expired "
                "or already used — confirm with your passkey again")
        proved_factor = True
    elif recovery_code and _passkey_only_hosted(user["user_id"]):
        if "password" not in body:
            # A store build older than the password-beside-the-code rule
            # sends the code alone and has no field to collect a password.
            # Its error mapper turns anything naming a password, a code or
            # a recovery into "That password didn't match", which the
            # person can do nothing about — so this refusal avoids those
            # words and is shown as written. It still names the passkey,
            # which both clients read as "try again", never "signed out".
            # Current clients always send the password key on this path.
            _refuse_if_step_up_locked(user["user_id"])
            raise ReauthRefused(OLD_CLIENT_RECOVERY_REFUSAL)
        _require_elevate_password(user, password)
        _redeem_recovery_or_fail(user, recovery_code)
        proved_factor = True
    elif password:
        u = _check_password(user["user_id"], password, route="elevate")
        if u["totp_secret"]:
            if recovery_code:
                _redeem_recovery_or_fail(user, recovery_code)
            elif not totp_code:
                raise ReauthRefused("totp_required")
            elif not _totp_consume(user["user_id"], u["totp_secret"],
                                   totp_code, route="elevate"):
                # the miss was counted inside, lock bucket included
                raise ReauthRefused("bad one-time code")
            proved_factor = True
        # for a passkey-only hosted account this refuses (recovery_required)
        # exactly as every door did: the password is not the factor such an
        # account signs in with, and password + recovery code is handled above
        _require_passkey_stepup(user["user_id"], u["totp_secret"], "")
    elif recovery_code:
        # not a passkey-only hosted account: the code is only ever a
        # stand-in for the second factor, and the first is missing
        raise ReauthRefused(
            "password_required: a recovery code stands in for "
            "your authenticator — send it with your password")
    else:
        raise ReauthRefused(
            "password_required: confirm your password or passkey to "
            "continue")
    _stamp_elevation(user, proved_by_passkey)
    if proved_factor:
        from ..auth import factor_reset
        with _control_conn() as conn:
            if factor_reset.cancel_for_user(conn, user["user_id"],
                                            reason="step-up"):
                log.info("pending factor reset cancelled by a step-up")
    return _elevation_state(user)


OLD_CLIENT_RECOVERY_REFUSAL = (
    "This account now confirms a lost passkey with its password as well "
    "as the printed code, and this version of the app has no field for "
    "the password. Confirm with your passkey, confirm on the web, or "
    "update the app.")


def _passkey_only_hosted(user_id) -> bool:
    """A hosted account whose only strong factor is a passkey — the one
    whose lost-key fallback at elevate is a recovery code."""
    if not env_flag("OIKONOME_HOSTED"):
        return False
    with _control_conn() as conn:
        u = conn.execute("SELECT totp_secret FROM users WHERE id=%s",
                         (user_id,)).fetchone()
    return bool(u) and not u["totp_secret"] and _has_passkey(user_id)


def _require_elevate_password(user: dict, password: str) -> None:
    """The password half of a recovery-code elevation on a passkey-only
    hosted account. Every other posture door on such an account wants a
    live passkey; a recovery code is a thing that gets written down,
    so on its own it would let whoever found the sheet and holds a session
    open every door. A wrong password is a guess made from inside the
    session and counts toward the same per-session step-up lock as a
    wrong code, so the two cannot be ground in alternation; a locked
    session is refused before anything is checked. An empty password is
    the prompt for one and counts for nothing — so it is answered before
    the lock is consulted: a spent session must still be told a password
    is needed (401), not that it is locked (429)."""
    if not password:
        raise ReauthRefused(
            "password_required: a recovery code stands in for your "
            "passkey — send it with your password")
    _refuse_if_step_up_locked(user["user_id"])
    with _control_conn() as conn:
        u = conn.execute("SELECT email, password_hash FROM users "
                         "WHERE id=%s", (user["user_id"],)).fetchone()
    slot = _reserve_step_up_guess(user["user_id"])
    if not _verify_holding_guess(
            slot, u["password_hash"] if u else _DUMMY_HASH, password):
        _step_up_factor_miss(user["user_id"],
                             (u or {}).get("email", "") or
                             user.get("email", ""), "elevate", slot)
        raise ReauthRefused("password_required: that password is not "
                            "right")
    security.release_step_up_guess(slot)


def _redeem_recovery_or_fail(user: dict, recovery_code: str) -> None:
    """Burn one recovery code for the elevate door; a miss is a
    second-factor guess, counted toward this session's step-up lock."""
    from ..auth import recovery
    slot = _reserve_step_up_guess(user["user_id"])
    with _control_conn() as conn:
        ok = recovery.redeem(conn, user["user_id"], recovery_code)
    if ok:
        security.release_step_up_guess(slot)
    else:
        _step_up_factor_miss(user["user_id"], user.get("email", ""),
                             "elevate", slot)
        raise ReauthRefused(
            "recovery_required: that recovery code is not valid — "
            "each one works once")


def _drop_web_push(conn, user_id, keep_endpoint: str = "",
                   keep_session_id=None) -> int:
    """Drop the user's browser push subscriptions but the requesting
    browser's own: what "sign out everywhere else" ends with the sessions
    (auth/posture closes them for every rotation)."""
    return posture._drop_web_push(conn, user_id, keep_endpoint,
                                  keep_session_id)


@app.post("/api/totp/enroll",
          dependencies=[Depends(limit("totp_enroll", 10, 3600))])
@documented(response=auth_shapes.TotpEnrollment)
def totp_enroll(request: Request, user: dict = Depends(current_user),
                current_code: str = Form(""), password: str = Form(""),
                recovery_code: str = Form("")):
    """Start enrollment: returns the secret + otpauth URI (render as a QR
    client-side). The EXISTING secret stays active until /api/totp/confirm
    proves possession of the new one — enrollment never downgrades 2FA.
    When 2FA is already on, starting a
    re-enrollment requires the CURRENT code; when it is NOT, the account
    password (see _step_up)."""
    demoguard.deny_shared_login(user)
    from ..auth import totp as totp_mod
    with _control_conn() as conn:
        u = conn.execute("SELECT totp_secret FROM users WHERE id=%s",
                         (user["user_id"],)).fetchone()
    if u and u["totp_secret"]:
        if current_code or password:
            # LEGACY: a code from the current authenticator, per request —
            # a password without one is a legacy client's first try, and it
            # prompts on this 401 (a 403 would read to it as an error)
            if not current_code:
                raise ReauthRefused("current one-time code required to "
                                    "re-enroll")
            # the password first, as on every other step-up door: a code
            # guessed here then always follows a verified first factor,
            # never a bare cookie
            _check_password(user["user_id"], password)
            if not _totp_consume(user["user_id"], u["totp_secret"],
                                 current_code):
                raise ReauthRefused("current one-time code required to "
                                    "re-enroll")
        else:
            _require_elevation(user)
    else:
        _require_elevation(user, password=password,
                           recovery_code=recovery_code)
    secret = totp_mod.new_secret()
    # Return a scannable QR (SVG data URI) + the base32 secret for manual
    # entry — NOT the raw otpauth:// string, which embeds the seed as
    # plain text.
    uri = totp_mod.provisioning_uri(secret, user["email"])
    return {"secret": secret, "qr": totp_mod.qr_svg_data_uri(uri)}


@app.post("/api/totp/confirm",
          dependencies=[Depends(limit("totp_enroll", 10, 3600))])
@documented(response=auth_shapes.TotpConfirmed)
def totp_confirm(request: Request, user: dict = Depends(current_user),
                 secret: str = Form(...), code: str = Form(...),
                 current_code: str = Form(""), password: str = Form(""),
                 recovery_code: str = Form("")):
    """Prove possession → atomically bind the new secret and revoke every
    other session (a hijacked session must not survive a 2FA change).
    When 2FA is ALREADY active, rebinding also demands a code from the
    EXISTING authenticator — otherwise confirm bypasses enroll's guard
    and a hijacked session could silently swap the secret."""
    demoguard.deny_shared_login(user)
    from ..auth import totp as totp_mod
    with _control_conn() as conn0:
        row0 = conn0.execute("SELECT totp_secret FROM users WHERE id=%s",
                             (user["user_id"],)).fetchone()
    if row0 and row0["totp_secret"]:
        if current_code or password:
            # LEGACY: a code from the current authenticator, per request
            # (same first-try-then-prompt shape as enroll, and the same
            # password-before-code order)
            if current_code:
                _check_password(user["user_id"], password)
            if not current_code or not _totp_consume(
                    user["user_id"], row0["totp_secret"], current_code):
                raise ReauthRefused(
                    "totp_required: enter a code from your CURRENT "
                    "authenticator to replace it")
        else:
            _require_elevation(user)
    else:
        # Confirm is the route that BINDS the secret and revokes other
        # sessions, so guarding only enroll would leave the real door open
        _require_elevation(user, password=password,
                           recovery_code=recovery_code)
    # possession of the NEW secret. verify_used against no prior counter is
    # just a verify, but it hands back the matched step so we can stamp it
    # below — otherwise the very code that confirmed enrollment stays valid
    # for a login a few seconds later. Every door that accepts a code
    # burns it.
    new_counter = totp_mod.verify_used(secret, code, None)
    if new_counter is None:
        raise HTTPException(400, "code doesn't match — check your app's clock")
    # The recovery batch is minted on an ADMIN connection (the app role
    # cannot insert codes), which is unpooled — a fresh connect per call.
    # Open it BEFORE the lock below, and only when the cheap read says a
    # batch will probably be needed, so the critical section holds a
    # pooled control connection and the per-user lock across a handful of
    # statements, never across a TLS handshake.
    maybe_batch = bool(row0 and row0["totp_secret"]) or not _has_passkey(
        user["user_id"])
    from ..auth import recovery
    # committed after the control transaction below, never before it: see
    # recovery.issue_staged
    with recovery.issue_staged(tenancy.admin_connect, maybe_batch) as batch:
      with _control_conn() as conn, conn.transaction():
        # "Is this the FIRST strong factor?" is decided, written and acted
        # on under the same per-user advisory lock passkey_register and
        # the last-factor removals serialise on. Decided outside it, two
        # concurrent enrolments (TOTP here, a passkey on the phone, or a
        # retried request) would each see "no factor yet" and each mint a
        # recovery batch — and recovery.issue replaces, so the loser's
        # codes, already shown to the user, would die silently.
        _lock_user_factors(conn, user["user_id"])
        _caller_still_signed_in(conn, user)
        cur = conn.execute(
            "SELECT totp_secret, (SELECT count(*) FROM passkeys "
            "WHERE user_id = %s) AS n_pk FROM users WHERE id = %s",
            (user["user_id"], user["user_id"])).fetchone()
        first_factor = not (cur and (cur["totp_secret"] or cur["n_pk"]))
        replacing = bool(cur and cur["totp_secret"])
        # The FACTOR rotation (auth/posture): every other session and
        # device, script tokens, webhooks, the household's outbound
        # settings and SMS number, invites and recent members, support
        # grants, push and pending recoveries — a device token is a full
        # session that never prompts TOTP, and the owner closes a hijack
        # here in good faith. The first strong factor mints a recovery
        # sheet so a lost authenticator is not a lockout; replacing one
        # mints too, since the old codes bypass the new authenticator; a
        # TOTP added beside a passkey keeps the sheet that passkey minted.
        rotated = posture.rotate(conn, batch, user, posture.FACTOR,
                                 mint=first_factor or replacing)
        # the seed is encrypted at rest — a DB dump must not be a
        # 2FA-seed dump. totp_last_counter is per-SECRET: stamp the step
        # the confirming code matched, which also burns that code. The
        # users row last, after the rotation's settings row.
        conn.execute("UPDATE users SET totp_secret=%s, "
                     "totp_last_counter=%s WHERE id=%s",
                     (crypto.encrypt_cp(secret), new_counter,
                      user["user_id"]))
    _notify_security_change(
        # a first factor's sheet voids none, so only a replacement says the
        # old codes are dead
        user, posture.notice("totp_replaced", posture.FACTOR, rotated)
        if replacing else "totp_enrolled")
    return {"ok": True, **rotated}


@app.post("/api/totp/recovery-regenerate",
          dependencies=[Depends(limit("totp_enroll", 10, 3600))])
@documented(response=auth_shapes.RecoveryRegenerated)
def recovery_regenerate(user: dict = Depends(current_user),
                        password: str = Form(""), totp_code: str = Form(""),
                        recovery_code: str = Form("")):
    """Mint a fresh batch of recovery codes (shown once), voiding the old
    set. Step-up gated — password AND, on a TOTP account, a live code: the
    fresh codes are TOTP-bypass primitives, so minting them must demand the
    second factor, exactly like password_change / totp_disable."""
    demoguard.deny_shared_login(user)
    _require_elevation(user, password=password, totp_code=totp_code,
                       recovery_code=recovery_code)
    from ..auth import recovery
    # the batch commits after the sweep does (recovery.issue_staged)
    with recovery.issue_staged(tenancy.admin_connect) as batch:
        # The SHEET rotation (auth/posture), minted under the factor lock
        # with the caller re-checked, so a reset landing meanwhile either
        # finds this batch and drops it or stops this door first.
        # Regenerating is how an owner shuts out whoever holds the old
        # sheet, so it signs out what that sheet could have signed in, and
        # ends pending recoveries, which would void the fresh batch when
        # they landed. It is the owner's routine "running low" door, so it
        # stops at sign-in: tokens, webhooks, invites and members are the
        # hijack doors' to take.
        with _control_conn() as conn, conn.transaction():
            rotated = posture.rotate(conn, batch, user, posture.SHEET)
    _notify_security_change(user, posture.notice("recovery_codes",
                                                 posture.SHEET))
    return {"ok": True, **rotated}


# Same throttle reasoning as password_change/account_delete — this door
# takes a password guess, so leaving it unthrottled would hand a stolen
# session an offline-speed oracle against the password.
@app.post("/api/totp/disable",
          dependencies=[Depends(limit("totp_disable", 5, 3600))])
@documented(response=auth_shapes.TotpDisabled)
def totp_disable(request: Request, user: dict = Depends(current_user),
                 code: str = Form(...), password: str = Form(""),
                 reissue_codes: str = Form("")):
    """Turning 2FA OFF demands the password AND a live code. A code
    alone would mean one shoulder-surfed 6-digit number plus a stolen
    session could strip the second factor and keep that session — weaker than
    enroll and passkey-delete, which both re-verify the password. The
    elevation window stands in for the password half only: the live code
    is owed every time, because a window opened by a passkey (on an
    account with both) would otherwise turn TOTP off with no code at
    all, and a downgrade must present the factor it removes."""
    # removing a factor can't lock another holder of a shared login
    # out — it is how one enrolled by mistake is undone — so plain deny
    demoguard.deny(user)
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT totp_secret, second_factor_waived FROM users WHERE id=%s",
            (user["user_id"],)).fetchone()
    # Every check below runs with no control connection held: each of them
    # takes one of its own (and the step-up an argon2 hash), and a request
    # that holds one connection while it waits for another is how a few
    # concurrent calls empty the four-connection pool for every household.
    if not u or not u["totp_secret"]:
        return {"ok": True, "sms_number_needs_verify": False}
    # Same last-factor refusal as passkey_delete: while hosted
    # forced-2FA is in effect, an account whose ONLY strong factor is
    # TOTP must not be able to turn it off — otherwise a captured
    # password + session + one live code becomes a permanent downgrade
    # to password-only login. A passkey on file means a factor
    # remains; an operator waiver means forced-2FA never applied to
    # this account, so the guard steps aside. Checked BEFORE the
    # password and live-code verification so nothing is consumed by a
    # refused disable.
    if (env_flag("OIKONOME_HOSTED") and not u["second_factor_waived"]
            and not _has_passkey(user["user_id"])):
        raise HTTPException(
            400, "last_factor: this is your only two-factor method — add "
                 "another passkey or an authenticator app before removing "
                 "it")
    if password:
        # LEGACY: password + live code, per request
        _step_up(user["user_id"], password)
    else:
        # checked BEFORE the code is consumed, so an unelevated
        # request burns nothing
        _require_elevation(user)
    outcome = _totp_check(user["user_id"], u["totp_secret"], code)
    if outcome == "replay":
        # the code typed on the card before the elevation sheet burnt
        # its step: same status the clients already handle, but a
        # distinct answer, so they ask for the next code
        raise ReauthRefused(_TOTP_CODE_USED_MSG)
    if outcome != "ok":
        raise ReauthRefused("bad one-time code")
    # A passkey staying means a factor stays, and the recovery sheet would
    # stand in for it: re-minted below — but only for a client that says
    # it shows the new sheet. An older app build ignores the field, so
    # voiding its sheet would leave the owner with codes that no longer
    # work and none they have seen; it keeps the sheet it has. The batch
    # is minted on an unpooled ADMIN connection (the app role cannot
    # insert codes), opened here, before the lock, so the critical section
    # never waits on a connect.
    reissue = _wants_reissue(reissue_codes)
    from ..auth import recovery
    # committed after the control transaction below (issue_staged)
    with recovery.issue_staged(
            tenancy.admin_connect,
            reissue and _has_passkey(user["user_id"])) as batch:
      with _control_conn() as conn:
        # The check above ran before the argon2/TOTP work, on a stale
        # read: a concurrent passkey_delete can have removed the fallback
        # passkey in the meantime, and each request's own guard would have
        # passed. Re-check under the SAME per-user advisory lock
        # passkey_delete serializes on, in one transaction with the
        # write, so the pair cannot interleave down to zero factors.
        with conn.transaction():
            _lock_user_factors(conn, user["user_id"])
            row = conn.execute(
                "SELECT second_factor_waived, (SELECT count(*) FROM passkeys "
                "WHERE user_id = %s) AS n_pk FROM users WHERE id = %s",
                (user["user_id"], user["user_id"])).fetchone()
            if (env_flag("OIKONOME_HOSTED") and row
                    and not row["second_factor_waived"]
                    and not row["n_pk"]):
                raise HTTPException(
                    400, "last_factor: this is your only two-factor method "
                         "— add another passkey or an authenticator app "
                         "before removing it")
            _caller_still_signed_in(conn, user)
            # Dropping 2FA is a security-posture change: the FACTOR
            # rotation (auth/posture) — every OTHER session and device and
            # everything a hijacked session could have planted, so it
            # cannot quietly persist after the owner turns it off. A
            # passkey remains, so the account keeps a factor and the old
            # sheet would sign in past it: re-minted, for a client that
            # shows the new sheet. With no factor left (a waived or
            # self-hosted account) nothing is minted.
            rotated = posture.rotate(
                conn, batch, user, posture.FACTOR,
                mint=bool(reissue and row and row["n_pk"]))
            # clears the secret the code was checked against and no other:
            # a re-enrolment that committed in between bound a new one,
            # which this request's code says nothing about. The users row
            # after the rotation's settings row (lock order); a refusal
            # here rolls the rotation and the staged batch back.
            if not conn.execute(
                    "UPDATE users SET totp_secret=NULL, "
                    "totp_last_counter=NULL WHERE id=%s AND totp_secret=%s",
                    (user["user_id"], u["totp_secret"])).rowcount:
                raise HTTPException(
                    409, "your authenticator changed while this was in "
                         "flight — reload and try again")
    _notify_security_change(
        user, posture.notice("totp_disabled", posture.FACTOR, rotated))
    return {"ok": True, **rotated}


def _delivery_state_for(email: str) -> dict | None:
    """The SPA's view of "is our mail reaching you". Shaped for a human
    sentence, not for a dashboard: the state, the provider's own words for
    why, and — when the address looks like a typo of a big provider — the
    address they probably meant, so the fix is one click and not a puzzle.

    Best-effort: /api/me runs on every page load and must never fail
    because a delivery lookup did."""
    try:
        from ..notify import delivery, emailhint
        row = delivery.state_for(email)
        if not row:
            return None
        return {"state": row["state"],
                "bounce_type": row["bounce_type"],
                "reason": row["reason"],
                "suppressed": bool(row["suppressed"]),
                "since": (row["first_seen"].isoformat()
                          if row["first_seen"] else None),
                "did_you_mean": emailhint.suggest(email)}
    except Exception:                            # noqa: BLE001
        log.exception("delivery state lookup failed")
        return None


@app.get("/api/me")
@documented(response=household_shapes.Me)
def me(user: dict = Depends(current_user)):
    with _control_conn() as conn:
        pending_change = _pending_email_change(conn, user["user_id"])
        u = conn.execute(
            "SELECT totp_secret, verified_at, created_at, "
            "second_factor_waived, push_muted FROM users "
            "WHERE id=%s", (user["user_id"],)).fetchone()
        # the date the nightly sweep freezes a never-confirmed household —
        # read here while the control connection is open
        verify_deadline = (_unverified.deadline(conn, user["tenant_id"])
                           if u and not u["verified_at"] else None)
        n_passkeys = conn.execute(
            "SELECT count(*) n FROM passkeys WHERE user_id=%s",
            (user["user_id"],)).fetchone()["n"]
        from ..auth import recovery
        recovery_left = recovery.remaining(conn, user["user_id"])
        from ..auth import factor_reset as _factor_reset
        pending_reset = _factor_reset.pending(conn, user["user_id"])
        # operator broadcast banner (set from the admin console)
        # a reboot broadcast whose deadline passed >5 min ago is OVER —
        # never serve it (the worker's sweep deletes it on its own cadence,
        # but the UX must not depend on that racing the reboot)
        bc = conn.execute(
            """SELECT message, severity, deadline FROM broadcast
               WHERE id = 1 AND (deadline IS NULL
                                 OR deadline > now() - interval '5 minutes')
            """).fetchone()
    # a "strong factor" is TOTP or at least one passkey
    # (or an operator-set per-user waiver)
    has_factor = bool((u and (u["totp_secret"] or u["second_factor_waived"]))
                      or n_passkeys)
    # entitlement tier + feature flags, as the installed gate reports
    # them, so the SPA can gate features. None (no gate installed) → the
    # SPA treats every feature as available. Best-effort; a lookup
    # failure must never break /api/me.
    plan = None
    features: dict = {}
    try:
        from ..db import tenancy as _ten
        tc = _ten.tenant_connect(user["tenant_id"])
        try:
            if ext.gate.billing_enabled():
                try:
                    plan = ext.gate.effective_tier(tc)
                    # plaid_recurring is the name the nightly pass asks
                    # the gate before calling that billed product, so a
                    # client hiding its Settings toggle reads the same
                    # answer the worker acts on
                    features = {f: ext.gate.tier_allows(tc, f) for f in
                                ("investments", "liabilities", "sms",
                                 "priority_sync", "business", "enrich",
                                 "plaid_recurring")}
                except Exception:                # noqa: BLE001
                    plan, features = None, {}
            # The institution allowance is published whenever the server
            # WOULD ENFORCE it, which is not the same question as whether
            # the gate's payment rail is configured. Riding inside the
            # billing branch, an instance with no rail would show the
            # clients no cap while `sync.base.institution_cap` went on
            # refusing at the instance default. A household at the cap would then be
            # shown a live "Connect an account" button, pick their bank,
            # sign in at the bank, and have the token exchange refuse AFTER
            # Plaid had authorized it: the post-authorization refusal the
            # cap lines exist to prevent. Ask the same function the ADD
            # door asks, on
            # the same connection, so the figure on screen and the refusal
            # can never disagree. None means genuinely uncapped (self-host,
            # or an operator override of 0) — the key is then absent and
            # the clients render no allowance, which is the truth.
            from ..sync import base as _sync_base
            _cap = _sync_base.institution_cap(tc)
            if _cap is not None:
                features["institution_cap"] = _cap
                # …and how many of them are spent. The cap alone can only
                # be rendered as a promise ("up to N"); without the count,
                # the one number a household actually needs — "how many do
                # I have left" — is nowhere in the product.
                # Counted the way the refusal counts: a platform Item
                # released within the hold window still holds its place,
                # so "N left" on screen is the number the ADD door allows.
                features["institutions_used"] = \
                    _sync_base.institutions_held(tc)
            # Whether the cap is 0 for the one reason a confirmed address
            # lifts. The clients close their add-a-bank doors on this, not
            # on "unconfirmed": a household that pays may be unconfirmed
            # and still connect, and an uncapped one always may.
            features["bank_awaits_confirm"] = (
                _cap == 0 and bool(ext.gate.bank_awaits_confirm(tc)))
            # the line under the add-a-bank buttons: how many more banks,
            # and "several in one go" only when the next link would really
            # ask Plaid for several (pages.link_offer, which the start obeys)
            from .pages import link_offer as _link_offer
            try:
                _line = _link_offer(user, tc)["line"]
            except Exception:                    # noqa: BLE001
                # a failed offer costs the line, never the rest of the
                # answer (the start door decides afresh either way)
                _line = None
            if _line:
                features["bank_link_line"] = _line
            # an operator's opt-out of the per-request Plaid products turns
            # them off on every instance and plan, so their controls hide
            # (self-host included, where no plan gate answers)
            from ..sync import plaid as _plaid
            for f, prod in (("enrich", "enrich"),
                            ("plaid_recurring", "recurring")):
                if not _plaid.plaid_product_allowed(tc, prod):
                    features[f] = False
        finally:
            tc.close()
    except Exception:                            # noqa: BLE001
        plan, features = None, {}
    # does this tenant actually run a business? The Business tab is
    # hidden until they set one up in the wizard — most
    # households never will, and a permanently empty top-level tab is clutter
    # that makes the app look like it is for someone else. Counted, not
    # listed: /api/me is on every page load and the payload should not grow
    # with the number of entities. Archived entities still count — someone who
    # closed their LLC keeps the tab, because their books and past Schedule C
    # data are still in there and hiding the way back to them would be worse
    # than one extra tab. Best-effort: a failure here hides the tab rather
    # than breaking /api/me, and the route stays reachable either way.
    has_business = False
    # the household's daily-email schedule and whether THIS login is muted
    # from it — a viewer's own delivery control; the
    # schedule itself stays the owner's to set
    from ..notify import email_prefs as _email_prefs
    daily_email = {"on": True, "hour": 7, "summary": False, "muted": False,
                   "prefs": _email_prefs.view({}, ""),
                   "cadences": {"daily": True}}
    merchant_logos = True
    from .. import localtime as _localtime
    _tz_name, _tz_source = _localtime.instance_tz_name(), "instance"
    _tz_declined = False
    try:
        from ..db import tenancy as _ten
        tc = _ten.tenant_connect(user["tenant_id"])
        try:
            has_business = bool(tc.execute(
                "SELECT 1 FROM business_entity LIMIT 1").fetchone())
            cfg = budget.load_config(tc)
            merchant_logos = cfg.get("merchant_logos", True) is not False
            if _localtime.valid_zone(cfg.get("timezone")):
                _tz_name, _tz_source = cfg["timezone"], "household"
            _tz_declined = cfg.get("timezone_declined") is True
            from ..notify.schedule import effective_email_schedule
            _sched = effective_email_schedule(cfg)
            d = (_sched.get("daily") or {})
            if not isinstance(d, dict):
                d = {}
            muted = cfg.get("email_muted") or []
            if isinstance(muted, str):
                muted = [x for x in muted.split(",") if x.strip()]
            # hour 0 is midnight, a real choice — only a value that is
            # not an hour at all (a restored or hand-edited config) reads
            # as the 7am default, and it does not cost the rest of the card
            try:
                _hour = int(d.get("hour", 7))
            except (TypeError, ValueError):
                _hour = 7
            daily_email = {
                "on": bool(d.get("on", True)),
                "hour": _hour if 0 <= _hour <= 23 else 7,
                "summary": bool(d.get("summary", False)),
                "muted": (user.get("email") or "").strip().lower() in
                         {str(m).strip().lower() for m in muted},
                # which kinds of the household's mail reach this inbox,
                # and which cadences the household sends at all
                "prefs": _email_prefs.view(cfg, user.get("email")),
                "cadences": {c: bool(isinstance(_sched.get(c), dict)
                                     and _sched[c].get("on"))
                             for c in ("daily", "monthly", "yearly")}}
        finally:
            tc.close()
    except Exception:                            # noqa: BLE001
        pass
    # "Support development" link. Points at the project donate page.
    # Shown by default on self-host, hidden by default on hosted. Env
    # OIKONOME_DONATE_URL overrides (set a URL to force-show; "off"/"" hides).
    # NB: compose passes OIKONOME_DONATE_URL="" when unset (the `:-` default),
    # so an empty string means "not configured" → fall through to the default;
    # only the literal "off" hides, and any real URL force-shows it.
    _donate_env = (os.environ.get("OIKONOME_DONATE_URL") or "").strip()
    if _donate_env.lower() == "off":
        donate_url = None
    elif _donate_env:
        donate_url = _donate_env
    else:
        donate_url = (None if env_flag("OIKONOME_HOSTED")
                      else "https://oikonome.com/donate")
    return {"email": user["email"], "tenant_id": str(user["tenant_id"]),
            # entitlement tier, or null when no gate is installed
            "plan": plan, "features": features,
            # the day counts the clients print (reap after failures, slot
            # kept after a disconnect): one source, not a constant per screen
            "day_counts": _reaper_day_counts(),
            # true once a business exists → the SPA shows the
            # Business tab. False hides the TAB only, never the route.
            "has_business": has_business,
            # merchant logos on/off (Settings; default on) — every ledger
            # surface reads it here so the row component needs no extra fetch
            "merchant_logos": merchant_logos,
            # donate/support link (null → hide the SPA footer link)
            "donate_url": donate_url,
            # additive: lets the SPA Settings card show enrollment state
            "totp_enabled": bool(u and u["totp_secret"]),
            # hosted accounts verify their email; the SPA nags
            # (banner + resend) while false and hosted
            "verified": bool(u and u["verified_at"]),
            # account age (ISO) so the SPA can HOLD the verify
            # banner until day 3 — a fresh signup shouldn't be nagged on
            # its first login; only surface it once ≥3 days still unverified
            "created_at": (u["created_at"].isoformat()
                           if u and u["created_at"] else None),
            # when the nightly sweep freezes this household unless someone
            # confirms (ISO) — the banner names the date. null when the
            # sweep is off, not hosted, or anyone here ever confirmed.
            "verify_deadline": (verify_deadline.isoformat()
                                if verify_deadline else None),
            # a login-email change waiting for its new mailbox: the address
            # asked for and when the link to it lapses (ISO). null when
            # there is none — the account is still on "email" until the
            # link mailed to the new address is confirmed.
            "pending_email": (pending_change["new_email"]
                              if pending_change else None),
            "pending_email_expires_at": (
                pending_change["expires_at"].isoformat()
                if pending_change else None),
            # null while there is no reason to think this address
            # is broken. Non-null means the mail provider has reported it
            # could not deliver, the scheduled sends are HELD, and the SPA
            # escalates the calm verify nudge into a warning that names the
            # provider's own reason. This one overrides the day-3 hold: a
            # recorded bounce is not a guess about a new account, it is a
            # fact about an address, and waiting three days to mention it
            # is three more mornings of silence.
            "email_delivery": _delivery_state_for(user["email"]),
            "daily_email": daily_email,
            # this login's own switch for the household's push notices
            # (POST /api/me/push); account notices still arrive
            "push_muted": bool(u and u["push_muted"]),
            # hosted accounts must enroll a second factor (TOTP or
            # passkey) before using the app — the SPA renders a blocking
            # enrollment gate while this is true. Viewers INCLUDED: a
            # household member is prompted like the owner on first login —
            # they read the same money and hold a standing credential to
            # it. Hosted-only (self-host LAN-http
            # can't do passkeys; TOTP still works but is not forced).
            "needs_2fa": env_flag("OIKONOME_HOSTED") and not has_factor,
            # unused recovery codes remaining (Settings shows this
            # + a regenerate control; a low count is a nudge to regenerate)
            "recovery_codes_left": recovery_left,
            # a factor-clearing recovery someone asked for on this account
            # and when it lands (ISO), or null. Settings shows it with a
            # cancel button: the notice sends a person who is already
            # signed in there, and a session that is already open is not
            # the new sign-in that would otherwise cancel it.
            "factor_reset_pending": (pending_reset["lands_at"].isoformat()
                                     if pending_reset else None),
            # viewers get read-only chrome; members get the editing chrome
            # without the owner's account controls (connections, exports,
            # the household roster, billing)
            "role": user["role"],
            # operator broadcast — SPA renders a dismissible
            # banner while set (maintenance heads-up etc.)
            "broadcast": ({"message": bc["message"],
                           "severity": bc["severity"],
                           "deadline": (bc["deadline"].isoformat()
                                        if bc["deadline"] else None)}
                          if bc else None),
            # git describe from install time (SPA footer)
            "version": os.environ.get("OIKONOME_VERSION") or "dev",
            # hosted product swaps the provider grid's copy
            "hosted": env_flag("OIKONOME_HOSTED"),
            # the zone every scheduled hour is kept in, and whether it is
            # the household's own or the instance's default — clients
            # name it beside the hour pickers, and offer to set it when a
            # household has none and the device's zone differs
            "timezone": _tz_name,
            "timezone_source": _tz_source,
            # the owner chose the instance's zone by hand: no client adopts
            # its device's zone over that choice
            "timezone_declined": _tz_declined,
            "instance_timezone": _localtime.instance_tz_name(),
            # hosted one-door bank linking — true when the
            # PLATFORM aggregator credentials are present (env-resolved;
            # tenants never see or choose an aggregator on hosted). The
            # SPA's "Connect your accounts" card keys off this, showing
            # an honest not-yet-live note while false.
            "bank_link": env_flag("OIKONOME_HOSTED")
            and bool(os.environ.get("OIKONOME_PLAID_CLIENT_ID")
                     and os.environ.get("OIKONOME_PLAID_SECRET")),
            # demo instances render data doors + account
            # security disabled (server 403s back them up)
            "demo": demoguard.is_demo(user["tenant_id"]),
            # the shared demonstration login (an owner whose password is
            # handed out) is refused at every door that changes the
            # login's own posture or grants something that outlives it;
            # clients hide or disable those controls rather than render
            # buttons that can only answer 403
            "shared_login": demoguard.is_shared_login(user)}


# ---- family members: invites + member management -----------------

def _owner_only(user: dict) -> None:
    if user["role"] != "owner":
        raise HTTPException(403, "owner only")


@app.post("/api/invites",
          dependencies=[Depends(limit("invite_create", 10, 3600))])
@documented(response=household_shapes.InviteCreated, body=household_shapes.InviteCreate)
def invite_create(request: Request, user: dict = Depends(current_user),
                  body: dict = Body(...)):
    """Mint a one-time share-link. Also emails it when the label is an
    address and SMTP is configured — but the URL in the response is the
    primary delivery (share it any way you like)."""
    demoguard.deny_shared_grant(user)
    from ..auth import invites
    _owner_only(user)
    # Minting a family invite is a
    # durable grant — a stolen session could add an attacker as a member
    # who survives the owner's password change. Password step-up + a rate
    # limit make a hijacked cookie insufficient, matching the 2FA doors.
    # And on a TOTP account, a LIVE code — the passkey_register
    # rationale applies verbatim here: a password+session thief must not be
    # able to mint themselves a durable member principal (claimable at their
    # own address, verified_at=now) without ever presenting the second
    # factor. Both proofs ride the elevation window.
    _require_elevation(user, password=str(body.get("password") or ""),
                       totp_code=str(body.get("totp_code") or ""),
                       recovery_code=str(body.get("recovery_code") or ""))
    label = str(body.get("label") or "")
    hosted = env_flag("OIKONOME_HOSTED")
    with _control_conn() as conn:
        try:
            # a reset landing during the step-up deletes the account's
            # unclaimed invites; one minted after it would stay claimable,
            # so it is written under the reset's own lock
            with conn.transaction():
                _lock_user_factors(conn, user["user_id"])
                _caller_still_signed_in(conn, user)
                inv = invites.create(
                    conn, user["tenant_id"], user["user_id"],
                    role=str(body.get("role") or permissions.DEFAULT_ROLE),
                    label=label)
        except ValueError as e:
            raise HTTPException(400, str(e))
    # The control connection is back in the pool before any mail is sent:
    # an SMTP conversation can run for tens of seconds, and that pool is
    # the one every request's session lookup draws from.
    #
    # The copy-paste URL in the response may be Host-derived (the owner
    # sees it in their own browser — no forgery leverage). Emailing a
    # link is different: a forged Host header would mail an
    # attacker-domain link to a real recipient. So only EMAIL when
    # OIKONOME_BASE_URL is pinned (mirrors the password-reset rule).
    pinned = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    base = pinned \
        or f"{request.headers.get('x-forwarded-proto', request.url.scheme)}://{request.headers.get('host', request.url.netloc)}"
    # Mint the SPA claim URL directly. The /invite/{token} form
    # 303-bounces through the server, landing the live credential in TWO
    # access-log lines (path form, then query form) per click; the direct
    # form is one request. The path route stays for shared links.
    url = f"{base}/app/invite?token={inv['token']}"
    emailed = False
    to = invites.bound_address(inv["label"])
    if to and pinned:
        url = f"{pinned}/app/invite?token={inv['token']}"  # pinned origin
        from . import report
        from ..notify import mailkit, mailstyle
        tconn = tenancy.tenant_connect(user["tenant_id"])
        try:
            smtp = report.resolve_smtp(tconn)
            # the inviting household's designed face: the invited address
            # has no account yet, so it has chosen nothing
            face = mailstyle.theme_face(_stored_cfg(tconn))
        finally:
            tconn.close()
        if smtp["configured"]:
            try:
                plain, html = mailkit.render(_household_invite_message(
                    url, str(user.get("email") or "").strip()), face)
                report.send(
                    "You're invited to Oikonome", plain, html,
                    # single-recipient transactional mail: To=the
                    # invitee. The bcc default would put To=sender +
                    # Bcc=invitee, sending the invite TWICE — once to
                    # the invitee and once to the sending mailbox
                    [to], smtp=smtp, bcc=False)
                emailed = True
            except Exception:                     # noqa: BLE001
                logging.getLogger("oikonome.web").exception(
                    "invite email failed")
    if hosted:
        # On hosted, DELIVERY is what proves the mailbox — the claim
        # door has no other proof, and `auth/invites` binds the account
        # it creates to this address on the strength of it. So the link
        # must reach that mailbox and nowhere else: it is never handed
        # back to the minter (who would otherwise be able to claim a
        # stranger's address themselves), and an invite that could not be
        # sent is destroyed rather than left lying in the table as a
        # token only the sending failure knows.
        if not emailed:
            with _control_conn() as conn:
                invites.revoke(conn, user["tenant_id"], inv["token_hash"])
            raise HTTPException(
                502, "couldn't email the invite — check the address and "
                     "try again in a minute")
        url = None
    return {"url": url, "role": inv["role"], "label": inv["label"],
            "expires_at": inv["expires_at"], "emailed": emailed}


@app.get("/api/invites")
@documented(response=household_shapes.Invites)
def invite_list(user: dict = Depends(current_user)):
    from ..auth import invites
    _owner_only(user)
    if demoguard.people_hidden(user):
        # a pending invite's label is the invitee's address
        return {"invites": [], "hidden": True}
    with _control_conn() as conn:
        return {"invites": invites.pending(conn, user["tenant_id"])}


@app.delete("/api/invites/{token_hash}")
@documented(response=Ok)
def invite_revoke(token_hash: str, user: dict = Depends(current_user)):
    demoguard.deny(user)
    from ..auth import invites
    _owner_only(user)
    with _control_conn() as conn:
        n = invites.revoke(conn, user["tenant_id"], token_hash)
    if not n:
        raise HTTPException(404, "no such pending invite")
    return {"ok": True}


@app.get("/api/users")
@documented(response=household_shapes.HouseholdUsers)
def users_list(user: dict = Depends(current_user)):
    """Household members — visible to everyone (shared truth), managed
    by the owner. The shared demonstration login sees only itself: every
    visitor holds it, so the roster would hand each of them the address of
    anyone the household ever added."""
    if demoguard.people_hidden(user):
        with _control_conn() as conn:
            rows = conn.execute(
                "SELECT id, email, role, created_at FROM users "
                "WHERE id = %s", (user["user_id"],)).fetchall()
        return {"users": [{**r, "id": str(r["id"]), "me": True}
                          for r in rows],
                "assignable_roles": list(permissions.ASSIGNABLE_ROLES),
                "hidden": True}
    with _control_conn() as conn:
        rows = conn.execute(
            """SELECT id, email, role, created_at, verified_at, push_muted
               FROM users WHERE tenant_id = %s ORDER BY created_at""",
            (user["tenant_id"],)).fetchall()
    # what each person receives (email + push switches, devices) — the
    # owner manages every member's from the roster; everyone else is
    # shown their own row's only, the rest of the household's switches
    # being the owner's to see
    notify: dict = {}
    try:
        tc = tenancy.tenant_connect(user["tenant_id"])
        try:
            cfg = budget.load_config(tc)
            mailed = _mailed_addresses(tc, user["tenant_id"])
        finally:
            tc.close()
        with _control_conn() as cc:
            notify = _member_notify(cc, cfg, user["tenant_id"], rows, mailed)
    except Exception:                            # noqa: BLE001
        log.exception("member notify state failed")
    mine = str(user["user_id"])
    return {"users": [{"id": str(r["id"]), "email": r["email"],
                       "role": r["role"], "created_at": r["created_at"],
                       "me": str(r["id"]) == mine,
                       "notify": notify.get(str(r["id"]))
                       if (user.get("role") == "owner"
                           or str(r["id"]) == mine) else None}
                      for r in rows],
            # what the owner may pick in the roster, named by the server so
            # the two clients cannot drift from the policy or each other
            "assignable_roles": list(permissions.ASSIGNABLE_ROLES)}


@app.post("/api/users/{user_id}/role",
          dependencies=[Depends(limit("user_role", 20, 3600))])
@documented(response=household_shapes.UserRoleChanged, body=household_shapes.UserRoleSet)
def user_set_role(user_id: str, user: dict = Depends(current_user),
                  body: dict = Body(...)):
    """Move a household member between 'member' (can edit) and 'viewer'.

    Step-up, at the same bar as minting an invite or evicting somebody:
    handing edit rights to an account is a durable grant, and a stolen
    owner cookie must not be able to make one. The owner's own role is not
    editable here — there is one owner, and passing the account to
    somebody else is a different act than changing what a member may do.
    """
    demoguard.deny_shared_grant(user)
    _owner_only(user)
    import uuid as uuid_mod
    try:
        target = uuid_mod.UUID(str(user_id))
    except ValueError:
        raise HTTPException(404, "no such member")
    role = str(body.get("role") or "").strip().lower()
    if role not in permissions.ASSIGNABLE_ROLES:
        raise HTTPException(
            400, "role must be one of "
                 + ", ".join(permissions.ASSIGNABLE_ROLES))
    # The door is a read-only exit so the owner can make somebody
    # view-only in a household held read-only; handing out edit rights is
    # a grant, and stays refused there. Decided before the step-up.
    if role != "viewer" and _billing_write_blocked(user):
        raise HTTPException(402, "this account is read-only right now")
    # Every refusal is decided BEFORE the step-up, so a request that could
    # never change anything cannot spend a single-use recovery code or burn
    # the TOTP counter (as on the member-removal door) — an owner target
    # (a second owner a restore brought back) included.
    if str(target) == str(user["user_id"]):
        raise HTTPException(400, "you can't change your own role")
    admin = tenancy.admin_connect()
    try:
        row = admin.execute("SELECT role FROM users WHERE id = %s "
                            "AND tenant_id = %s",
                            (target, user["tenant_id"])).fetchone()
    finally:
        admin.close()
    if not row:
        raise HTTPException(404, "no such member")
    if row["role"] == "owner":
        raise HTTPException(400, "an owner's role can't be changed here")
    _require_elevation(user, password=str(body.get("password") or ""),
                       totp_code=str(body.get("totp_code") or ""),
                       recovery_code=str(body.get("recovery_code") or ""))
    # ADMIN connection, like every other write to a users column that
    # confers privilege: the app role's UPDATE grant is column-scoped
    # precisely so an injected statement cannot rewrite this one. Widening
    # that grant to add `role` would hand SQLi a promotion path; the
    # authorization above is what makes this write legitimate.
    admin = tenancy.admin_connect()
    try:
        n = admin.execute(
            "UPDATE users SET role = %s WHERE id = %s AND tenant_id = %s "
            # the owner row is excluded in SQL as well as above: the check
            # there is about the CALLER, this one is about the TARGET, and
            # a second owner (a restored one) must
            # not be demotable by whoever holds the other owner session
            "AND role <> 'owner'",
            (role, target, user["tenant_id"])).rowcount
    finally:
        admin.close()
    if not n:
        raise HTTPException(404, "no such member")
    return {"ok": True, "role": role}


@app.delete("/api/users/{user_id}",
            dependencies=[Depends(limit("user_remove", 10, 3600))])
@documented(response=Ok, body=household_shapes.UserRemove)
def user_remove(user_id: str, user: dict = Depends(current_user),
                body: dict = Body(default=None)):
    """Remove a member (sessions cascade). Not yourself — an instance
    must never delete its last owner by accident. Step-up (password) like
    the other sensitive account changes: a stolen owner session shouldn't
    be able to evict the household's other members."""
    demoguard.deny_shared_grant(user)
    _owner_only(user)
    # A non-UUID id can never name a member — 404 before the step-up so a
    # single-use recovery code / passkey ticket is not consumed by a
    # request that could not remove anyone. Left to the DELETE's %s::uuid
    # cast, garbage would raise in Postgres as a 500 after the proof was spent.
    import uuid as uuid_mod
    try:
        target_uuid = uuid_mod.UUID(str(user_id))
    except ValueError:
        raise HTTPException(404, "no such member")
    # Refusing yourself is as doomed as a malformed id — decided before the
    # step-up for the same reason: a request that can never remove anyone
    # must not redeem a single-use recovery code or burn the TOTP counter.
    if str(target_uuid) == str(user["user_id"]):
        raise HTTPException(400, "you can't remove your own account")
    # Same bar as minting an invite: evicting a member is a durable change
    # to who can see the household, and a session-plus-password thief must
    # not be able to make it without the second factor.
    _require_elevation(
        user, password=str((body or {}).get("password") or ""),
        totp_code=str((body or {}).get("totp_code") or ""),
        recovery_code=str((body or {}).get("recovery_code") or ""))
    with _control_conn() as conn, conn.transaction():
        # The webhook pause below looks its user up by id alone, so an id
        # from another household must be turned away before anything runs.
        if conn.execute(
                "SELECT 1 FROM users WHERE id = %s AND tenant_id = %s "
                "FOR UPDATE", (target_uuid, user["tenant_id"])
                ).fetchone() is None:
            raise HTTPException(404, "no such member")
        # A script token outlives its maker's row (created_by is SET NULL
        # on delete) and a push token acts as the owner, so a removed
        # person — a second owner included — would keep a working door
        # into the household. Their tokens end with their membership; the
        # tenant scope keeps a wrong id from touching another household.
        conn.execute(
            "UPDATE api_tokens SET revoked_at = now() WHERE created_by = %s "
            "AND tenant_id = %s AND revoked_at IS NULL",
            (target_uuid, user["tenant_id"]))
        # The same holds for their unclaimed invites and their webhooks:
        # an invite they minted would let them rejoin through their own
        # share link, and a hook they made keeps posting the household's
        # rows to their URL. Both must go BEFORE the users row does — the
        # SET NULL foreign keys erase the maker link, after which no later
        # rotation door can find these rows again.
        conn.execute(
            "DELETE FROM invites WHERE created_by = %s AND tenant_id = %s "
            "AND used_at IS NULL", (target_uuid, user["tenant_id"]))
        from ..notify import webhooks as _webhooks
        _webhooks.pause_for_rotation(conn, target_uuid,
                                     reason=_webhooks.REMOVED_REASON)
        gone = conn.execute(
            "DELETE FROM users WHERE id = %s AND tenant_id = %s "
            "RETURNING email",
            (target_uuid, user["tenant_id"])).fetchone()
        if gone is None:
            # nothing removed, so nothing revoked either
            raise HTTPException(404, "no such member")
        # the assistant's log keeps what they asked — the household's
        # record — but stops naming someone who no longer belongs here
        from ..engine import assistant as _assistant
        _assistant.forget_asker(conn, user["tenant_id"], target_uuid)
    # Membership was their only reason to get the household's mail; leaving
    # them on the recipient list would keep the balances and spending going
    # to someone who no longer holds an account here (on self-host no
    # membership filter stands in the way). Same as leaving on their own.
    _drop_from_mail_lists(user["tenant_id"], gone["email"])
    return {"ok": True}


def _without_mailbox(lst, mine: str) -> tuple[list, bool]:
    """A stored mail list minus one mailbox, and whether it named it.

    An entry stored before addresses were checked one by one (`Name <a>`,
    `a;b`) is the mailboxes it names, and the sender splits it the same
    way — matched only as a whole string, it would keep mailing the person.
    A joined entry keeps its other mailboxes."""
    from . import mailguard
    lst = lst or []
    if isinstance(lst, str):
        lst = [lst]
    kept, hit = [], False
    for m in lst:
        boxes, bad = mailguard.split_mailboxes([m])
        if not any(b.strip().lower() == mine for b in boxes):
            kept.append(m)
            continue
        hit = True
        kept.extend(b for b in boxes if b.strip().lower() != mine)
        kept.extend(bad)
    return kept, hit


def _recipients_without(tenant_id, cfg: dict, mine: str,
                        owners: set[str] | None = None) -> bool:
    """Drop `mine` from the configured recipient list in `cfg`; whether
    an entry named it. `owners`: the owners' addresses as the caller's
    own transaction sees them, when it has just moved one.

    A configured list means "the owner plus these people", and an absent
    one means "every verified user of the household" — so a drop that
    empties the list must not leave it empty, or the next send widens to
    everyone. It is left as the owners' own addresses instead: `[owner]`
    is how a household already keeps its mail to the owner alone
    (mailguard.refuse_owner_added), and the owner is mailed by
    construction, so nobody gains or loses mail but the person dropped."""
    from . import mailguard
    stored = cfg.get("email_recipients")
    kept, hit = _without_mailbox(stored, mine)
    if not hit:
        return False
    if not kept:
        if owners is None:
            owners = mailguard.owner_addresses(tenant_id)
        kept = sorted(owners - {mine})
    # with no owner left to fall back on there is nothing safe to store:
    # an emptied list would widen, so the entry stays rather than that
    if kept:
        cfg["email_recipients"] = kept
        return True
    return False


def _drop_from_mail_lists(tenant_id, email) -> None:
    """Take an address off the household's recipient and mute lists (tenant
    config, under its row lock) — the person no longer belongs here."""
    mine = (email or "").strip().lower()
    if not mine:
        return
    tc = tenancy.tenant_connect(tenant_id)
    try:
        with budget.config_txn(tc) as cfg:
            _recipients_without(tenant_id, cfg, mine)
            cfg["email_muted"], _ = _without_mailbox(cfg.get("email_muted"),
                                                     mine)
            from ..notify import email_prefs
            email_prefs.without(cfg, mine)
            # and remember that they left, so a settings page loaded
            # before this cannot save them back onto the list
            _api.remember_removed_address(cfg, mine)
    finally:
        tc.close()


def _refuse_listed_address_unless_owner(user: dict, email) -> None:
    """409 when someone other than an owner asks to take an address that
    is a mailbox on the household's recipient or mute list. Those lists
    are the owner's; the email change carries the caller's entry along,
    so holding a listed address would hand them that entry."""
    from . import mailguard
    if user.get("role") == "owner":
        return
    mine = (email or "").strip().lower()
    tc = tenancy.tenant_connect(user["tenant_id"])
    try:
        cfg = budget.load_config(tc)
    finally:
        tc.close()
    for key in ("email_recipients", "email_muted"):
        if mine in mailguard.stored_mailboxes(cfg.get(key))[0]:
            raise HTTPException(
                409, "that address is on the household's mail list — ask "
                     "the account owner to change it")


def _hold_household_settings(admin, tenant_id) -> dict | None:
    """Lock the household's settings row in a login-address door's admin
    transaction, and return the document as stored (None: the household
    has none yet). Taken right after the factor lock — its place in the
    canonical order (auth/posture: address lock → factor lock →
    tenant_settings → users rows) — so the door never waits on it while
    holding a `users` row. The admin role bypasses row-level security, so
    the row is named by tenant id."""
    # a household with no settings row yet gets an empty one, as the
    # settings transaction would make: the move must still record the
    # address it left, so a tab loaded before the change cannot save it back
    admin.execute(
        "INSERT INTO tenant_settings (tenant_id, config) VALUES (%s, '{}')"
        " ON CONFLICT (tenant_id) DO NOTHING", (tenant_id,))
    row = admin.execute(
        "SELECT config FROM tenant_settings WHERE tenant_id=%s FOR UPDATE",
        (tenant_id,)).fetchone()
    return dict(row["config"] or {}) if row else None


def _move_mail_lists(admin, tenant_id, old_email,
                     new_email) -> tuple[bool, str | None]:
    """A person's login address changed from `old_email` to `new_email`.

    Run in the door's admin transaction, after its `users` write, so the
    address and everything keyed by it move in ONE commit: a settings save
    forgets the mail switches of an address that is neither on the list nor
    signs in here, and a save landing between a committed address and a
    later move would see the old address nowhere and forget the person's
    switches before the move could carry them.

    Their mute moves with them: it is their own "do not mail me", and left
    under the old address it would stop applying the moment they changed.
    A recipient-list entry under the old address is DROPPED, not moved —
    the old mailbox is one they moved away from and may no longer read,
    and the new one has not agreed to the household's mail, so neither may
    be mailed on the old address's consent; the owner re-adds the new
    address and that invite asks again. The old address is remembered as
    gone, so a settings page loaded before the change cannot save it back.

    Returns whether a recipient entry was dropped, so the reply can say,
    and the face of a mail to the old address read BEFORE its choices
    moved (None when there was nothing to read: the caller asks the
    household as usual)."""
    old = (old_email or "").strip().lower()
    new = (new_email or "").strip().lower()
    if not old or old == new:
        return False, None
    cfg = _hold_household_settings(admin, tenant_id)
    if cfg is None:
        return False, None
    left_face = _login_face(old, tenant_id, cfg=cfg)
    before = json.loads(json.dumps(cfg))
    # the owners as this transaction sees them: one of them may be the
    # person moving, whose new address is not committed yet
    owners = {str(r["email"]).strip().lower() for r in admin.execute(
        "SELECT email FROM users WHERE tenant_id=%s AND role='owner'",
        (tenant_id,)).fetchall() if r["email"]}
    dropped = _recipients_without(tenant_id, cfg, old, owners=owners)
    muted, was_muted = _without_mailbox(cfg.get("email_muted"), old)
    if was_muted:
        if not any(str(m).strip().lower() == new for m in muted):
            muted.append(new)
        cfg["email_muted"] = muted
    # so do their choices of which mail they receive
    from ..notify import email_prefs
    email_prefs.move(cfg, old, new)
    _api.remember_removed_address(cfg, old)
    if cfg != before:
        from ..engine.compat import jsonb
        admin.execute(
            "UPDATE tenant_settings SET config=%s, updated_at=now() "
            "WHERE tenant_id=%s", (jsonb(cfg), tenant_id))
    return dropped, left_face


@app.get("/invite/{token}")
def invite_landing(token: str):
    """The share-link target: hand off to the SPA claim page."""
    from urllib.parse import quote
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"/app/invite?token={quote(token, safe='')}",
                            status_code=303)


@app.get("/api/invite/peek")
@documented(response=auth_shapes.InvitePeek)
def invite_peek(token: str = ""):
    """Claim-page greeting: is this link still good, and for which role?"""
    from ..auth import invites
    with _control_conn() as conn:
        inv = invites.peek(conn, token)
    if inv is None:
        raise HTTPException(404, "invalid, used, or expired invite")
    # `email` is the address this invite may be claimed by, "" when it names
    # none (self-host share links). The claim page fills and locks its field
    # from it, so the binding the server enforces is the one the person sees.
    return {"role": inv["role"], "label": inv["label"],
            "email": inv["email"]}


def _assert_tenant_accepts_members(conn, tenant_id) -> None:
    """The standing gates every write meets in current_user, applied to a
    claim — which is pre-auth and so never reaches them. A claim plants a
    verified viewer on the live ledger; an account that is suspended,
    scheduled for deletion, frozen or read-only must not grow
    a new member off a leftover share link, and a demo tenant never gets
    a real account at all. Device mint and script tokens already refuse
    this class for the same reason."""
    row = conn.execute("SELECT status FROM tenants WHERE id = %s",
                       (tenant_id,)).fetchone()
    status = row["status"] if row else None
    blocked = (lockout_for(status) is not None
               or _billing_write_blocked({"tenant_id": tenant_id})
               or demoguard.is_demo(tenant_id))
    if blocked:
        raise HTTPException(403, "this household is not accepting new "
                                 "members right now — ask the owner")


@app.post("/api/invite/claim",
          dependencies=[Depends(limit("invite_claim", 10, 3600))])
@documented(response=auth_shapes.SignedIn, body=auth_shapes.InviteClaimBody)
def invite_claim(request: Request, body: dict = Body(...)):
    from ..auth import invites
    with _control_conn() as conn:
        # Standing is checked BEFORE the burn, so a link a suspended
        # household hands out is refused rather than spent — it works
        # again the moment the household does.
        inv = invites.peek(conn, str(body.get("token") or ""))
        if inv is not None:
            _assert_tenant_accepts_members(conn, inv["tenant_id"])
            # A link the shared demonstration login minted (before its
            # invite door was closed, or by any road not yet found) must not
            # turn into a member account: that account would outlive the
            # rotation of the shared password, which is the operator's only
            # remedy for a leaked one.
            if invites.minted_by_shared_login(
                    conn, str(body.get("token") or "")):
                raise HTTPException(403, "this household is not accepting "
                                         "new members right now — ask the "
                                         "owner")
        if len(str(body.get("email") or "")) > EMAIL_MAX:
            raise HTTPException(400, "that is not an email address")
        try:
            r = invites.claim(conn, str(body.get("token") or ""),
                              str(body.get("email") or ""),
                              str(body.get("password") or ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
    if r.get("verify_token"):
        # Hosted claims are created unverified (the claim form takes any
        # address, so verified_at must be earned by the mailbox owner) —
        # send the confirmation link out-of-band, like signup does.
        import threading
        threading.Thread(target=_deliver_verification,
                         args=(r["email"], r["verify_token"], r["tenant_id"]),
                         daemon=True).start()
    resp = _login_response(r["user_id"], r["tenant_id"],
                           request.headers.get("user-agent", ""),
                           request=request)
    return resp


# ---- passkeys (optional WebAuthn upgrade) --------------------------

def _require_hosted() -> None:
    """Passkey sign-in is offered when the instance runs in hosted mode —
    a real domain + cert + a public login, where phishing-resistance
    matters. A self-hosted LAN instance has no public login to protect and
    stays on password (+ optional TOTP); WebAuthn needs HTTPS anyway.
    These routes 404 off the hosted flag, so the feature is fully absent
    there."""
    if not env_flag("OIKONOME_HOSTED"):
        raise HTTPException(404, "not found")


def _rp(request: Request) -> tuple[str, str]:
    """(rp_id, origin) for WebAuthn.

    Hosted installs pin both to OIKONOME_BASE_URL when set — reverse-proxy
    header gaps (missing X-Forwarded-Proto) otherwise yield origin
    ``http://app…`` while the browser signs ``https://app…``, and every
    assertion fails verify. Self-host / unset base still uses the
    trust-gated Host/X-Forwarded-* path."""
    base = (os.environ.get("OIKONOME_BASE_URL") or "").rstrip("/")
    if base:
        from urllib.parse import urlsplit
        u = urlsplit(base)
        if u.hostname and u.scheme in ("http", "https"):
            return u.hostname, f"{u.scheme}://{u.hostname}" + (
                f":{u.port}" if u.port and u.port not in (80, 443) else "")
    host = forwarded_host(request)
    scheme = request_scheme(request)
    return host.split(":")[0], f"{scheme}://{host}"


@app.post("/api/passkeys/options",
          dependencies=[Depends(limit("passkey_options", 30, 3600))])
@documented(response=auth_shapes.PasskeyRegisterOptions, body=auth_shapes.PasskeyOptionsBody)
def passkey_register_options(request: Request,
                             user: dict = Depends(current_user),
                             body: dict = Body(default={})):
    """Mint the registration challenge — only once the password (and, on a
    TOTP account, a current code) has been checked. The authenticator
    creates and SAVES the credential between this call and /api/passkeys,
    so a wrong password caught only at persist time leaves the person with
    a passkey in their vault that the server never kept. Rate-limited in
    its own bucket since a challenge mint is a password check (the wrong
    password also counts at the login door, via _check_password)."""
    demoguard.deny_shared_login(user)
    _require_hosted()
    if body.get("password"):
        # LEGACY: per-request password (+ code), checked without consuming
        _step_up_precheck(user["user_id"], str(body.get("password") or ""),
                          str(body.get("totp_code") or ""))
    else:
        # the window is the same non-consuming check: refusing to mint the
        # challenge here is what keeps a never-persisted key out of the
        # user's vault
        _require_elevation(user)
    from ..auth import passkeys
    rp_id, _ = _rp(request)
    with _control_conn() as conn:
        return passkeys.register_options(conn, user["user_id"],
                                         user["email"], rp_id)


@app.post("/api/passkeys",
          dependencies=[Depends(limit("passkey_manage", 10, 3600))])
@documented(response=auth_shapes.PasskeyAdded, body=auth_shapes.PasskeyRegisterBody)
def passkey_register(request: Request, user: dict = Depends(current_user),
                     body: dict = Body(...)):
    """Enrolling a passkey is a security-posture change — a stolen
    session could otherwise add its own key and keep access after the owner
    changes their password. Re-auth on the route that PERSISTS the key
    (options only mints a challenge, which is worthless without this)."""
    demoguard.deny_shared_login(user)
    _require_hosted()
    # a TOTP account must ALSO present a live code to bind a NEW passkey —
    # otherwise a password+session thief enrolls their own key and bypasses
    # TOTP forever (passkey login stands in for the whole factor). Mirrors
    # totp_confirm's bind-time guard; the window collected both proofs.
    _require_elevation(user, password=str(body.get("password") or ""),
                       totp_code=str(body.get("totp_code") or ""),
                       recovery_code=str(body.get("recovery_code") or ""))
    from ..auth import passkeys
    rp_id, origin = _rp(request)
    # A passkey can be a user's FIRST strong factor (no TOTP). Like
    # totp_confirm, minting the first factor issues one-time recovery codes so
    # a lost passkey isn't a lockout AND so posture-change step-up has a factor
    # to redeem (_require_passkey_stepup). Decided under the same per-user
    # advisory lock totp_confirm and the last-factor removals hold, in the
    # transaction that inserts the key: decided on a plain read, a TOTP
    # enrolment on another session could land between the read and the
    # insert and both requests would mint a recovery batch — recovery.issue
    # replaces, so the codes one of them had already shown would die silently.
    # A SESSION-level advisory lock (not a transaction one) on purpose:
    # register_verify burns the single-use WebAuthn challenge before it
    # verifies, and that burn has to COMMIT even when verification fails —
    # inside one transaction a failed verify would roll the burn back and
    # the challenge stay replayable for its whole TTL. Autocommit statements
    # under a session lock keep the burn and still serialise the first-
    # factor decision against totp_confirm and the last-factor removals
    # (session and transaction advisory locks share one lock space). A
    # first factor binds inside the transaction its eviction runs in, which
    # commits the burn on a refusal before answering (see below).
    # pg_advisory_unlock_all in `finally` so a pooled connection can never
    # carry the lock back to the pool.
    with _control_conn() as c0:
        no_totp = (c0.execute(
            "SELECT totp_secret FROM users WHERE id=%s",
            (user["user_id"],)).fetchone() or {}).get("totp_secret") is None
    # asked after c0 is back in the pool: _has_passkey takes a connection
    # of its own, and a request holding one control connection while it
    # waits for a second is how four of them empty the pool for everyone
    maybe_first = no_totp and not _has_passkey(user["user_id"])
    from ..auth import recovery
    # The first key mints a recovery sheet, staged on an unpooled admin
    # connection opened here, before the lock, and committed after the
    # key's own transaction (recovery.issue_staged): committed first, a
    # failure in the enrolment would leave a batch standing that no reply
    # ever showed.
    with recovery.issue_staged(tenancy.admin_connect, maybe_first) as batch:
      with _control_conn() as conn:
        tenancy.take_lock(conn, "SELECT pg_advisory_lock(hashtext(%s))",
                          ("oikonome:passkeys:" + str(user["user_id"]),))
        try:
            # a reset that landed during the step-up has signed this
            # caller out; the key must not be stored after it
            _caller_still_signed_in(conn, user)
            cur = conn.execute(
                "SELECT totp_secret, (SELECT count(*) FROM passkeys "
                "WHERE user_id = %s) AS n_pk FROM users WHERE id = %s",
                (user["user_id"], user["user_id"])).fetchone()
            first_factor = not (cur and (cur["totp_secret"] or cur["n_pk"]))

            def bind() -> dict:
                try:
                    return passkeys.register_verify(
                        conn, user["user_id"],
                        str(body.get("challenge_id") or ""),
                        body.get("credential") or {}, rp_id, origin,
                        label=str(body.get("label") or ""))
                except ValueError as e:
                    _passkey_refused("passkey_register", e)
                    raise HTTPException(400, str(e))
                except Exception as e:            # noqa: BLE001 — lib errors
                    _passkey_refused("passkey_register", e)
                    raise HTTPException(
                        400, f"passkey rejected: {type(e).__name__}")

            if not first_factor:
                result = bind()
                # an added key is a re-enrolment like the first one: a
                # recovery still waiting to land would strip it with the
                # rest (the first-factor path does this in its rotation)
                posture.end_pending_recoveries(conn, user["user_id"])
            else:
                # The first strong factor is the same posture change as
                # totp_confirm and gets the same FACTOR rotation
                # (auth/posture), minting the first recovery sheet: every
                # other session, device token, script token and mint ticket
                # a hijacker could be holding dies here, or the passkey the
                # owner just added to close a hijack closes nothing.
                #
                # The sheet's code lock and household re-check come before
                # the key is written (posture lock rule 3): the key's
                # foreign key share-locks the users row, which a reclaim
                # moving this account out may be queued for.
                posture.hold_sheet(conn, batch, user)
                # The key and the rotation are ONE transaction. Committed
                # apart, a failure half way through the eviction would
                # answer 500 with the key already bound — and a retry would
                # see a passkey, treat the new one as a second key, and
                # never evict or mint recovery codes again.
                #
                # A key the verifier refuses still has to burn its
                # challenge (see above), so a refusal is answered after
                # the transaction commits that burn, not by unwinding it.
                # A database error inside the bind leaves nothing to
                # commit and goes out through the rollback.
                from psycopg.pq import TransactionStatus
                refused = None
                with conn.transaction():
                    try:
                        result = bind()
                    except HTTPException as e:
                        if (conn.info.transaction_status
                                == TransactionStatus.INERROR):
                            raise
                        refused = e
                    if refused is None:
                        rotated = posture.rotate(conn, batch, user,
                                                 posture.FACTOR, mint=True)
                if refused is not None:
                    raise refused
                result = {**result, **rotated}
        finally:
            conn.execute("SELECT pg_advisory_unlock_all()")
    _notify_security_change(
        user, "passkey_enrolled" if first_factor else "passkey_added")
    return result


@app.get("/api/passkeys")
@documented(response=auth_shapes.Passkeys)
def passkey_list(user: dict = Depends(current_user)):
    _require_hosted()
    with _control_conn() as conn:
        rows = conn.execute(
            """SELECT id, label, transports, created_at, last_used
               FROM passkeys WHERE user_id = %s ORDER BY created_at""",
            (user["user_id"],)).fetchall()
    return {"passkeys": [{**r, "id": str(r["id"])} for r in rows]}


@app.delete("/api/passkeys/{pk_id}",
            dependencies=[Depends(limit("passkey_manage", 10, 3600))])
@documented(response=auth_shapes.PasskeyRemoved, body=auth_shapes.PasskeyDeleteBody)
def passkey_delete(pk_id: str, user: dict = Depends(current_user),
                   body: dict = Body(default=None)):
    """Removing a factor is a posture change too — a stolen session must
    not be able to strip the owner's keys off the account.

    For a passkey-only account this is the takeover linchpin: deleting the
    last passkey drops the account to zero strong factors, which re-enables
    password-only login (_passkey_only_login_blocked goes False) and hands
    a session+password thief durable access. So step-up demands a recovery
    code for passkey-only accounts (no exemption), AND removing the LAST
    strong factor is refused while forced-2FA is in effect — the account
    must always keep at least one passkey or TOTP."""
    # removing a factor can't lock another holder of a shared login
    # out — it is how one enrolled by mistake is undone — so plain deny
    demoguard.deny(user)
    _require_hosted()
    # A non-UUID id can never name a passkey, so answer 404 up front —
    # before the guard and, crucially, before _step_up, which consumes a
    # single-use recovery code / passkey ticket. Left to the DELETE's
    # %s::uuid cast, garbage would raise in Postgres as a 500 after the proof
    # was already spent on an operation that could not happen.
    import uuid as uuid_mod
    try:
        pk_uuid = uuid_mod.UUID(str(pk_id))
    except ValueError:
        raise HTTPException(404, "no such passkey")
    # last-factor guard BEFORE step-up so a recovery code / passkey ticket
    # is not burned when the delete would be refused. An operator-waived
    # account (forced-2FA never applied to it) may drop its last passkey —
    # the same exemption the device-mint standing check already grants.
    with _control_conn() as conn:
        row = conn.execute(
            "SELECT totp_secret, second_factor_waived, "
            "(SELECT count(*) FROM passkeys WHERE user_id = %s) AS n_pk "
            "FROM users WHERE id = %s",
            (user["user_id"], user["user_id"])).fetchone()
        if (row and not row["totp_secret"]
                and not row["second_factor_waived"] and row["n_pk"] <= 1):
            raise HTTPException(
                400, "last_factor: this is your only two-factor method — add "
                     "another passkey or an authenticator app before removing "
                     "it")
    # Same extra factor as enroll: a session+password thief must not
    # strip the owner's passkeys (passkey-only accounts owe the ticket /
    # recovery code, at elevate time or in the legacy body).
    _require_elevation(
        user, password=str((body or {}).get("password") or ""),
        totp_code=str((body or {}).get("totp_code") or ""),
        recovery_code=str((body or {}).get("recovery_code") or ""))
    # Removing a key while another factor stays re-mints the recovery
    # sheet (below), for a client that says it shows the new sheet; an
    # older build omits the field and keeps the sheet it has, which it
    # could otherwise lose unseen. The batch goes in on an unpooled ADMIN
    # connection, opened here, before the lock, when the pre-check says a
    # factor will remain — so the critical section never waits on a
    # connect.
    reissue = _wants_reissue((body or {}).get("reissue_codes"))
    rotated = posture.blank_report()
    from ..auth import recovery
    # committed after the control transaction below (issue_staged)
    with recovery.issue_staged(
            tenancy.admin_connect,
            bool(reissue and row
                 and (row["totp_secret"] or row["n_pk"] > 1))) as batch:
      with _control_conn() as conn:
        # The pre-check above ran on another connection, before an argon2
        # verify, so two deletes of two different keys can each have seen
        # "two passkeys" and both proceed — leaving zero and re-enabling
        # password-only login. Re-check and delete under a per-user
        # advisory lock in ONE transaction, so the two serialize and the
        # second sees the first's delete.
        with conn.transaction():
            _lock_user_factors(conn, user["user_id"])
            # this door can mint a recovery batch: a session an eviction
            # removed while it waited must not receive one
            _caller_still_signed_in(conn, user)
            row = conn.execute(
                "SELECT totp_secret, second_factor_waived, "
                "(SELECT count(*) FROM passkeys WHERE user_id = %s) AS n_pk "
                "FROM users WHERE id = %s",
                (user["user_id"], user["user_id"])).fetchone()
            if (row and not row["totp_secret"]
                    and not row["second_factor_waived"] and row["n_pk"] <= 1):
                raise HTTPException(
                    400, "last_factor: this is your only two-factor method "
                         "— add another passkey or an authenticator app "
                         "before removing it")
            exists = conn.execute(
                "SELECT 1 FROM passkeys WHERE id = %s AND user_id = %s",
                (pk_uuid, user["user_id"])).fetchone() is not None
            # Asked before the key goes: if the caller's own session or
            # device token was opened by this key, the removal ends it too,
            # and the client must say so rather than meet a bare 401 on its
            # next request.
            signed_out = exists and _caller_signed_in_by(conn, user,
                                                         pk_uuid)
            # Another factor stays (the authenticator, or another key), and
            # the old recovery sheet keeps working past it: a batch a
            # hijacker minted with the key being removed, or a photographed
            # sheet, would sign in past what is left. So, for a client that
            # shows the new sheet, the sheet is reissued with the FACTOR
            # rotation (auth/posture): every OTHER session and device is
            # signed out with the old sheet, and everything it could have
            # planted goes with them, as turning 2FA off does — one a
            # hijacker opened with a code from it could otherwise elevate
            # and regenerate the new batch away. First, before anything is
            # written, so the sheet's household re-check holds no row a
            # move is queued behind (posture lock rule 3). Without the
            # field, nobody else is signed out: the old sheet stays valid,
            # so a sweep would close nothing (a deliberate asymmetry). A key
            # that was not there changes nothing and mints nothing.
            if (reissue and exists and row
                    and (row["totp_secret"] or row["n_pk"] > 1)):
                rotated = posture.rotate(conn, batch, user, posture.FACTOR,
                                         mint=True)
            # what this key signed in goes with it, and every elevation
            # stamp that names it — key-scoped, see the helper
            n = posture.revoke_passkey(conn, user["user_id"],
                                       pk_uuid) if exists else 0
    if not n:
        raise HTTPException(404, "no such passkey")
    _notify_security_change(
        user, posture.notice("passkey_removed",
                             posture.FACTOR if rotated["recovery_codes"]
                             else None, rotated))
    return {**rotated, "ok": True, "signed_out": signed_out}


# Inline step-up assertion for destructive actions on a passkey
# account. options → navigator.credentials.get() → verify mints a 5-minute
# single-use ticket the SPA passes in the recovery_code field of whatever
# destructive call it was making. The ticket is worthless without the
# physical authenticator (UV enforced on the signed response).
@app.post("/api/stepup/passkey/options",
          dependencies=[Depends(limit("stepup_passkey", 20, 3600))])
@documented(response=auth_shapes.PasskeyAssertOptions)
def stepup_passkey_options(request: Request,
                           user: dict = Depends(current_user)):
    _require_hosted()
    from ..auth import passkeys
    rp_id, _ = _rp(request)
    with _control_conn() as conn:
        try:
            return passkeys.stepup_options(conn, user["user_id"], rp_id)
        except ValueError as e:
            raise HTTPException(400, str(e))


@app.post("/api/stepup/passkey",
          dependencies=[Depends(limit("stepup_passkey", 20, 3600))])
@documented(response=auth_shapes.StepUpTicket, body=auth_shapes.WebAuthnAssertionBody)
def stepup_passkey(request: Request, user: dict = Depends(current_user),
                   body: dict = Body(...)):
    _require_hosted()
    from ..auth import passkeys
    rp_id, origin = _rp(request)
    with _control_conn() as conn:
        try:
            ticket = passkeys.stepup_verify(
                conn, user["user_id"], str(body.get("challenge_id") or ""),
                body.get("credential") or {}, rp_id, origin)
        except ValueError as e:
            _passkey_refused("stepup_passkey", e)
            raise ReauthRefused(str(e))
        except Exception as e:                    # noqa: BLE001 — lib errors
            _passkey_refused("stepup_passkey", e)
            raise ReauthRefused(f"passkey check failed: "
                                f"{type(e).__name__}")
    return {"stepup_ticket": ticket}


# Per address only as a wide backstop (a CGNAT crowd signs in from one
# address); the sign-in itself is counted per account in `passkey_login`.
@app.post("/api/login/passkey/options",
          dependencies=[Depends(limit("passkey_login", 120, 3600))])
@documented(response=auth_shapes.PasskeyAssertOptions, body=auth_shapes.PasskeyLoginOptionsBody)
def passkey_login_options(request: Request, body: dict = Body(default=None)):
    """email is optional. Empty → discoverable (usernameless) passkey login;
    with email → allow-list that user's credentials (helps non-resident keys)."""
    _require_hosted()
    from ..auth import passkeys
    rp_id, _ = _rp(request)
    with _control_conn() as conn:
        return passkeys.login_options(conn, rp_id,
                                      email=str((body or {}).get("email") or ""))


@app.post("/api/login/passkey",
          dependencies=[Depends(limit("passkey_login", 120, 3600))])
@documented(response=auth_shapes.SignedIn, body=auth_shapes.WebAuthnAssertionBody)
def passkey_login(request: Request, body: dict = Body(...)):
    _require_hosted()
    from ..auth import passkeys
    rp_id, origin = _rp(request)
    with _control_conn() as conn:
        try:
            r = passkeys.login_verify(
                conn, str(body.get("challenge_id") or ""),
                body.get("credential") or {}, rp_id, origin)
        except ValueError as e:
            log.warning("passkey login rejected (ValueError): %s rp_id=%s origin=%s",
                        e, rp_id, origin, extra={"no_capture": True})
            _passkey_refused("login_passkey", e)
            raise ReauthRefused(str(e))
        except Exception as e:                    # noqa: BLE001 — lib errors
            # Surface the exception type + short message so the login page
            # can show something actionable (origin/rp mismatch etc.) without
            # leaking crypto material.
            msg = f"{type(e).__name__}: {e}"
            log.warning("passkey login failed: %s rp_id=%s origin=%s",
                        msg[:200], rp_id, origin, extra={"no_capture": True})
            _passkey_refused("login_passkey", e)
            raise ReauthRefused(f"passkey sign-in failed: "
                                f"{type(e).__name__}")
    security.account_limit_or_429(
        ("passkey_login", str(r["user_id"])), 20, 3600,
        what="too many passkey sign-ins")
    return _login_response(r["user_id"], r["tenant_id"],
                           request.headers.get("user-agent", ""),
                           request=request,
                           proof={"passkey_id": r["passkey_id"]})


# ---- session management ----------------------------------------------------

@app.get("/api/sessions")
@documented(response=auth_shapes.AuthSessions)
def sessions_list(request: Request, user: dict = Depends(current_user)):
    """The user's live sessions. Exposes the surrogate UUID id only —
    token hashes never leave the server."""
    # Demo instances expose NOTHING about who is signed in. The demo
    # account is shared, so the session list is a
    # roster of strangers — their browsers, their activity times, and a
    # revoke button pointed at each other. Empty list, not 403: the SPA
    # hides the card, and an empty roster is the honest answer for an
    # instance where sessions are nobody's business. The shared
    # demonstration login in a real tenant is the same roster of strangers.
    if demoguard.roster_hidden(user):
        return {"sessions": [], "hidden": True}
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    with _control_conn() as conn:
        rows = sessions.list_sessions(conn, user["user_id"], token)
    return {"sessions": [{
        "id": str(r["id"]),
        "created_at": r["created_at"].isoformat(),
        "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None,
        # both clients print these on every row; leaving them out crashes
        # the native Security screen on a fresh account
        "expires_at": r["expires_at"].isoformat() if r.get("expires_at") else None,
        "ip": r.get("ip"),
        "user_agent": r["user_agent"] or "",
        "current": bool(r["current"]),
    } for r in rows]}


# Throttled like every other password-verifying door — unthrottled it is
# one more re-auth surface a session thief can grind.
@app.post("/api/sessions/revoke",
          dependencies=[Depends(limit("sessions_revoke", 10, 3600))])
@documented(response=auth_shapes.SessionsRevoked, body=auth_shapes.SessionRevokeBody)
def sessions_revoke(request: Request, user: dict = Depends(current_user),
                    body: dict = Body(...)):
    """{"all_others": true} — sign out everywhere else;
    {"id": "<uuid>"} — revoke one session (own sessions only)."""
    # The list is empty on demo; revoke must not still kick every
    # concurrent explorer on the shared account.
    demoguard.deny_shared_login(user)
    import uuid as uuid_mod
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    # The step-up runs with no control connection held — it takes its own,
    # and the password path an argon2 hash — and each door below holds one
    # connection only for its short locked transaction. Holding one while
    # the step-up waited for a second let a handful of concurrent calls
    # empty the pool every request's session lookup draws from.
    if body.get("all_others"):
        # "sign out everywhere
        # else" is destructive (a thief could kick the real owner to
        # hold an exclusive window) — gate it on the password like the
        # other posture changes. Revoking ONE named session stays
        # frictionless (you managing your own device list).
        # A TOTP account owes a live code here too, exactly as it does
        # for passkey add/remove: kicking every other session is how a
        # password+session thief locks the owner out of their own
        # account, and the password alone is precisely the thing the
        # second factor exists to stop being sufficient.
        _require_elevation(
            user, password=str(body.get("password") or ""),
            totp_code=str(body.get("totp_code") or ""),
            recovery_code=str(body.get("recovery_code") or ""))
        # One transaction under the per-user factor lock, the order every
        # rotation door uses: a phone redeeming a mint ticket takes the
        # same lock, so it either commits first (and its device token is
        # revoked below) or finds its ticket burned. Unlocked, the
        # revoke cannot see a redeem still in flight and the ticket burn
        # then finds nothing, leaving a fresh device token behind.
        from ..auth import recovery
        with recovery.issue_staged(tenancy.admin_connect, False) as batch, \
                _control_conn() as conn, conn.transaction():
            _lock_user_factors(conn, user["user_id"])
            n = sessions.revoke_all_others(conn, user["user_id"], token)
            # a pending change of the sign-in address asked for from THIS
            # session, which whoever copied its cookie could have made
            posture.end_email_requests(conn, batch, user["user_id"])
            # The Settings card lists phones next to browsers and the
            # bulk button is "everywhere else" — leaving oikd_ tokens
            # live after this click is the same session the user just
            # thought they kicked.
            device_tokens.revoke_all_for_user(
                conn, user["user_id"],
                keep_device_id=user.get("device_id"))
            # ...and the unspent mint ticket from any of those logins: a
            # 5-minute bearer that plants a fresh 90-day device token, so
            # left alive it survives the very click meant to evict it.
            # Script tokens are deliberately NOT touched here: they are
            # not sessions, they are listed and revoked one by one under
            # Settings → Connections, and a password change already kills
            # them all.
            device_tokens.revoke_mint_tickets(conn, user["user_id"])
            # "everywhere else" includes the other browsers' push: the
            # requesting browser names its own endpoint to keep it
            _drop_web_push(conn, user["user_id"],
                           str(body.get("keep_push_endpoint") or ""))
    elif body.get("id"):
        try:
            sid = uuid_mod.UUID(str(body["id"]))
        except ValueError:
            raise HTTPException(400, "bad session id")
        with _control_conn() as conn:
            cur = conn.execute("SELECT id FROM sessions WHERE token_hash=%s",
                               (sessions._h(token),)).fetchone()
        own = bool(cur and cur["id"] == sid)
        # Revoking ANOTHER session is the same destructive
        # "kick the owner to hold an exclusive window" action as
        # all_others — a session-only thief could otherwise LOOP per-id
        # revokes (the list endpoint hands out every id) to reproduce it,
        # bypassing the all_others step-up. Gate it the same way. Revoking
        # your OWN current session is just logout — stays frictionless.
        if not own:
            # Same live-code requirement as all_others — otherwise the
            # per-id loop is a password-only route to the identical
            # outcome, which is the hole the all_others step-up closed.
            _require_elevation(
                user, password=str(body.get("password") or ""),
                totp_code=str(body.get("totp_code") or ""),
                recovery_code=str(body.get("recovery_code") or ""))
        with _control_conn() as conn:
            # Same mint-ticket burn as all_others, under the same lock and
            # in one transaction with the revoke — the per-id route must
            # not be the weaker of the two doors to the same outcome; and
            # revoking your OWN session is a logout, which burns it too.
            with conn.transaction():
                _lock_user_factors(conn, user["user_id"])
                n = sessions.revoke_by_id(conn, user["user_id"], sid)
                device_tokens.revoke_mint_tickets(conn, user["user_id"])
            # A push subscription is not tied to a session, so the kicked
            # browser's cannot be singled out: kicking ANOTHER session
            # drops every subscription but this browser's own. The one
            # someone reaches for after spotting a stranger's session must
            # not be the door that leaves that stranger's push alive.
            if not own:
                _drop_web_push(conn, user["user_id"],
                               str(body.get("keep_push_endpoint") or ""))
    else:
        raise HTTPException(400, "pass all_others: true or id")
    return {"ok": True, "revoked": n}


# A session that just proved the account credentials vouches for itself
# for this long; past it, planting persistence takes the password again.
_DEVICE_MINT_FRESH_AUTH = dt.timedelta(minutes=5)


def _mint_ticket_passkey(conn, ticket: str):
    """The passkey that signed in the session this mint ticket was issued
    with, or None (another kind of sign-in, or no such ticket)."""
    if not ticket.startswith(device_tokens.MINT_TICKET_PREFIX):
        return None
    row = conn.execute(
        "SELECT s.signin_passkey_id FROM webauthn_challenges c "
        "JOIN sessions s ON s.token_hash = c.session_hash "
        "WHERE c.purpose='device-mint-ticket' AND c.challenge=%s",
        (device_tokens._h(ticket),)).fetchone()
    return row["signin_passkey_id"] if row else None


def _caller_signed_in_by(conn, user, passkey_id) -> bool:
    """Whether the session or device token this caller authenticated with
    was opened by `passkey_id` — the credential posture.revoke_passkey
    is about to end."""
    if user.get("device_id"):
        row = conn.execute(
            "SELECT signin_passkey_id FROM device_tokens WHERE id=%s",
            (user["device_id"],)).fetchone()
    elif user.get("session_id"):
        row = conn.execute(
            "SELECT signin_passkey_id FROM sessions WHERE id=%s",
            (user["session_id"],)).fetchone()
    else:
        return False
    return bool(row and row["signin_passkey_id"]
                and str(row["signin_passkey_id"]) == str(passkey_id))


# Per address only as a wide backstop — every app sign-in mints one, and a
# carrier address carries many phones; the mint is counted per account
# below (the ticket's owner, or the signed-in user).
_DEVICE_MINT_PER_ACCOUNT = (20, 3600)


@app.post("/api/devices",
          dependencies=[Depends(limit("device_mint", 120, 3600))])
@documented(response=device_shapes.DeviceMinted, body=device_shapes.DeviceMint)
def device_mint_ticketed(request: Request, body: dict = Body(...)):
    """The cookie-free half of the mint, for native apps.

    A `mint_ticket` from the login response stands in for the fresh
    session the cookie path proves: same freshness window, same one
    grant, and single-use — so it authenticates this request by itself
    and never reaches `current_user`. Without a ticket the request falls
    through to the session-cookie path below, which is what browsers and
    every existing client use.
    """
    ticket = body.get("mint_ticket")
    if not isinstance(ticket, str) or not ticket:
        user = current_user(request)
        security.account_limit_or_429(
            ("device_mint", str(user["user_id"])), *_DEVICE_MINT_PER_ACCOUNT)
        return _device_mint_session(request, user, body)
    # One transaction for the whole exchange. Redeeming is a DELETE, so
    # anything that raises below — a closed account, the device ceiling,
    # a dropped connection — rolls the redemption back and the phone can
    # simply retry. A ticket must never be spent by a mint that did not
    # happen: its owner would be told to sign in again with nothing wrong
    # at their end.
    #
    # The factor lock comes FIRST, as on every door that plants a bearer
    # credential: a password or email change, a second-factor enrol and
    # "sign out everywhere" each take it, revoke this user's device tokens
    # and burn their tickets in one transaction. Without it, a redeem that
    # has not committed yet is invisible to the revoke and then holds the
    # ticket row the burn waits on — the rotation reports every device
    # gone while the new 90-day token commits behind it. Under the lock the
    # two are ordered: a mint that wins commits first and the rotation
    # revokes the token it made; one that loses finds its ticket burned.
    # The ticket's owner is read (no row lock) to name the lock, then the
    # redeem re-checks it under the lock.
    with _control_conn() as conn:
        owner = device_tokens.mint_ticket_owner_hint(conn, ticket)
        if owner is not None:
            security.account_limit_or_429(
                ("device_mint", str(owner)), *_DEVICE_MINT_PER_ACCOUNT)
        with conn.transaction():
            if owner is not None:
                _lock_user_factors(conn, owner)
            # read before the redeem spends the ticket and closes its
            # session: a passkey sign-in passes its key on to the device
            # token minted from it
            _set_signin_passkey(conn, _mint_ticket_passkey(conn, ticket))
            user_id = device_tokens.redeem_mint_ticket(conn, ticket)
            if user_id is None or str(user_id) != str(owner):
                raise HTTPException(401, "sign in again on the device")
            row = conn.execute(
                """SELECT u.id, u.tenant_id, u.role,
                          (u.totp_secret IS NOT NULL
                           OR u.second_factor_waived) AS has_totp,
                          u.second_factor_waived,
                          coalesce(t.status, 'active') AS tenant_status
                     FROM users u JOIN tenants t ON t.id = u.tenant_id
                    WHERE u.id = %s""", (user_id,)).fetchone()
            if row is None:
                raise HTTPException(401, "sign in again on the device")
            user = {"user_id": str(row["id"]),
                    "tenant_id": str(row["tenant_id"])}
            demoguard.deny(user)
            _assert_standing_allows_device(conn, row)
            _replace_device(conn, user["user_id"], body,
                            shared=bool(row["second_factor_waived"]))
            minted = device_tokens.mint(
                conn, user["user_id"], user["tenant_id"],
                str(body.get("device_name") or ""),
                str(body.get("platform") or ""))
            if minted is None:
                raise _device_limit_error(conn, user["user_id"])
    token, drow = minted
    return {"token": token, "id": str(drow["id"]),
            "device_name": drow["device_name"]}


@app.post("/api/devices/abandon",
          dependencies=[Depends(limit("device_mint_abandon", 20, 3600))])
@documented(response=Ok, body=device_shapes.DeviceMintAbandon)
def device_mint_abandon(body: dict = Body(...)):
    """Give up a sign-in the phone will not finish: spend its mint ticket
    without minting, which closes the session that login opened.

    A phone keeps a device token, never the login's session, and on a
    platform whose fetch neither sees nor sends the cookie the ticket is
    its only handle on that session. Without this, a login the phone
    walks away from (cancel at the device picker, a refused mint, a
    fallback re-login) leaves a full session open until it idles out.

    The ticket is the whole credential and this door can only close the
    one session it was issued with, so it takes nothing else. It answers
    the same whatever the ticket was — unknown, spent, expired or good —
    so it is no oracle for tickets."""
    ticket = body.get("mint_ticket")
    if isinstance(ticket, str) and ticket:
        with _control_conn() as conn:
            # The factor lock first, then the redeem — the documented order
            # and the one the ticketed mint uses. Redeeming deletes the
            # ticket row and then the login's session row; every rotation
            # deletes sessions and then tickets under this lock. Without
            # it the two would take those rows in opposite orders and a
            # phone cancelling its sign-in while the owner changes their
            # password could abort the password change as a deadlock.
            owner = device_tokens.mint_ticket_owner_hint(conn, ticket)
            with conn.transaction():
                if owner is not None:
                    _lock_user_factors(conn, owner)
                device_tokens.redeem_mint_ticket(conn, ticket)
    return {"ok": True}


class _MintRefused(Exception):
    """Internal: unwinds the mint transaction so a rolled-back swap is
    reported with the roster as it stands AFTER the rollback."""


def _device_limit_error(conn, user_id) -> HTTPException:
    """The ceiling refusal, WITH the roster needed to act on it.

    A bare sentence — "revoke an unused device in Settings first" —
    reaches a phone sitting on a sign-in screen it cannot get past, so the
    Settings it names are on the other side of the door and the only way
    through is to find another device. The list travels with the error
    instead, and the phone offers to sign one out
    and carry on; nothing here is a secret the caller has not already
    proved they own (they completed a full login seconds ago), and it is
    the same roster /api/devices serves that account.
    """
    rows = device_tokens.list_for_user(conn, user_id)
    return HTTPException(409, {
        "error": "device_limit",
        "message": (f"You're signed in on {len(rows)} devices, which is the "
                    f"limit. Sign one out to add this one."),
        "limit": device_tokens.MAX_ACTIVE,
        "devices": [{"id": str(r["id"]),
                     "device_name": r["device_name"],
                     "platform": r["platform"],
                     "created_at": r["created_at"].isoformat(),
                     "last_seen": (r["last_seen"].isoformat()
                                   if r["last_seen"] else None)}
                    for r in rows],
    })


def _replace_device(conn, user_id, body: dict, shared: bool = False) -> None:
    """Sign out one of this user's devices to make room for this one.

    Revoking someone else's device normally takes a password step-up (and
    a live code with TOTP on) — the "kick a device" posture change. This
    door is exempt on purpose and the exemption is narrow: the caller has
    just completed a FULL login on this device, second factor included,
    which is strictly more than the step-up re-proves, and the revoke runs
    in the same transaction as the mint that motivated it — so a mint that
    still fails takes the revocation back with it and nobody loses a
    device for nothing.

    The exemption does not hold for a shared demonstration login: its
    second factor is waived and its credentials are published, so that
    "full login" proves nothing about whose phone is being signed out.
    Such a login never needs to name one either — at the ceiling the mint
    itself retires the stalest device.
    """
    replace = body.get("replace")
    if not replace:
        return
    if shared:
        raise HTTPException(403, demoguard.SHARED_DENIED)
    if not isinstance(replace, str):
        raise HTTPException(400, "replace must be a device id")
    try:
        uuid.UUID(replace)
    except ValueError:
        raise HTTPException(400, "replace must be a device id")
    # scoped to the owner inside revoke_by_id — an id from another
    # account revokes nothing and is reported as not found rather than
    # silently succeeding, which would read as "I signed that out" about
    # a device that is still live
    if not device_tokens.revoke_by_id(conn, user_id, replace):
        raise HTTPException(404, "that device is not on your account")


def _assert_standing_allows_device(conn, row) -> None:
    """The account-standing gates `current_user` applies to every other
    write, applied here too.

    The ticket authenticates the request by itself and so never reaches
    `current_user` — which is where suspension, pending deletion, every
    standing an installed gate enforces and the hosted second-factor
    requirement are all applied. A device token is durable, 90-day,
    full-access persistence, so minting one is exactly the act those
    gates exist to stop; skipping them would let an account that may not
    write at all walk away holding a standing credential.

    Which statuses those are is read from LOCKOUT_STATUSES, not spelled
    out again here: a second hand-written list of frozen states drifts
    from the first, and naming only suspension and pending deletion left
    every later lockout — the product's own freeze of a signup nobody
    confirmed, and whatever an installed add-on freezes a household
    under — minting durable credentials while every cookie of that
    household was being refused.

    A lockout that leaves DOORS OPEN is the exception, and for the same
    reason /login lets such a session through to the app: it is meant to
    be escaped from inside, and the phone keeps no cookie, so the device
    token is the only credential it can knock on those doors with. That
    token is not a way around the lockout — `current_user` confines it to
    exactly those paths for as long as the status holds, and it dies with
    the household if the freeze runs its course. Refusing it would leave
    a phone that signed in during a lapsed trial or a never-confirmed
    freeze unable to reach the one screen that ends it.
    """
    frozen = lockout_for(row["tenant_status"])
    if frozen is not None and not frozen[2]:
        raise HTTPException(frozen[0], frozen[1])
    # A read-only standing does NOT refuse the mint. The phone keeps no
    # cookie, so a fresh sign-in on the phone is the ONLY way its holder
    # reaches /api/billing — and current_user already confines a token
    # from such an account to exactly that door (402 everywhere else).
    # Refusing here would leave a phone that was away when the standing
    # lapsed with no way to resolve it at all.
    if env_flag("OIKONOME_HOSTED") and not row["has_totp"]:
        has_passkey = conn.execute(
            "SELECT 1 FROM passkeys WHERE user_id=%s LIMIT 1",
            (row["id"],)).fetchone() is not None
        if not has_passkey:
            raise HTTPException(
                403, "enroll a second factor (authenticator or passkey) "
                     "before adding a device")


def _device_mint_session(request: Request, user: dict, body: dict):
    """Mint a mobile device token for the signed-in user. Browser-session
    callers only: a device token minting further device tokens would be
    self-propagating persistence (revoking the phone should end the
    phone), and script tokens never reach here (path allowlist). The
    plaintext is returned exactly once.

    A device token is durable full-access persistence — the same class of
    grant as a script token, whose mint takes a password step-up because a
    stolen session could otherwise convert a dying cookie into a credential
    that outlives it. The one caller that must stay frictionless is the
    mobile app, which mints immediately after a full credential login and
    sends no password with the mint: a session still inside its first
    minutes IS the credential proof. Anything older owes the same
    _step_up as every other persistence-planting door."""
    demoguard.deny(user)
    if user.get("script_token") or user.get("device_id"):
        raise HTTPException(403, "sign in on the device to add it")
    token = request.cookies.get(sessions.COOKIE_NAME, "")
    with _control_conn() as conn:
        row = conn.execute(
            "SELECT created_at > now() - %s AS fresh FROM sessions "
            "WHERE token_hash=%s",
            (_DEVICE_MINT_FRESH_AUTH, sessions._h(token))).fetchone()
    if not (row and row["fresh"]):
        # Same extra factor as script-token mint: a session+password
        # thief must not convert a dying cookie into a 90-day bearer
        # that never asks TOTP again.
        _require_elevation(
            user, password=str(body.get("password") or ""),
            totp_code=str(body.get("totp_code") or ""),
            recovery_code=str(body.get("recovery_code") or ""))
    minted = None
    err = None
    with _control_conn() as conn:
        # one transaction, same reason as the ticket path: a swap that
        # ends in a refused mint must not leave a device signed out for
        # nothing. The refusal is built INSIDE the transaction (it reads
        # the roster) and raised outside it, so the rollback happens
        # first and the list the caller receives is the one that is
        # still true afterwards.
        try:
            with conn.transaction():
                _lock_user_factors(conn, user["user_id"])
                _caller_still_signed_in(conn, user)
                # a token minted from a passkey's session answers to that
                # key, exactly as the session does
                srow = conn.execute(
                    "SELECT signin_passkey_id FROM sessions "
                    "WHERE token_hash=%s", (sessions._h(token),)).fetchone()
                _set_signin_passkey(
                    conn, srow["signin_passkey_id"] if srow else None)
                _replace_device(
                    conn, user["user_id"], body,
                    shared=bool(user.get("second_factor_waived")))
                minted = device_tokens.mint(
                    conn, user["user_id"], user["tenant_id"],
                    str(body.get("device_name") or ""),
                    str(body.get("platform") or ""))
                if minted is None:
                    err = _device_limit_error(conn, user["user_id"])
                    raise _MintRefused()
        except _MintRefused:
            pass
    if err is not None:
        raise err
    token, row = minted
    return {"token": token, "id": str(row["id"]),
            "device_name": row["device_name"]}


@app.get("/api/devices")
@documented(response=device_shapes.MobileDevices)
def devices_list(request: Request, user: dict = Depends(current_user)):
    """The user's live mobile devices — surrogate ids only, same contract
    as the sessions list (and the same demo-instance silence: the shared
    account's device roster is nobody's business)."""
    # the shared demonstration login in a real tenant is the same case:
    # every visitor holds it, so its roster is a list of strangers' phones
    if demoguard.roster_hidden(user):
        return {"devices": [], "hidden": True}
    auth = request.headers.get("authorization", "")
    current = auth[len("Bearer "):] \
        if auth.startswith("Bearer " + device_tokens.PREFIX) else ""
    with _control_conn() as conn:
        rows = device_tokens.list_for_user(conn, user["user_id"], current)
    return {"devices": [{
        "id": str(r["id"]),
        "device_name": r["device_name"],
        "platform": r["platform"],
        "created_at": r["created_at"].isoformat(),
        "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None,
        "current": bool(r["current"]),
        "push": r["push_state"],       # "on" | "dead" | None (never asked)
    } for r in rows]}


@app.post("/api/devices/widget",
          dependencies=[Depends(limit("device_widget", 30, 3600))])
@documented(response=device_shapes.WidgetToken)
def device_widget_mint(request: Request, user: dict = Depends(current_user)):
    """Mint this device's home-screen widget token — the lesser
    credential the widget polls the glance door with while the device
    token stays behind the biometric gate. Device-token callers only:
    the widget belongs to the phone that shows it, and hanging the token
    off the caller's own device row means revoking the device (sessions
    panel, password change, idling out) blanks the widget too. A widget
    token cannot mint one (it never reaches this door), and neither can
    a browser session — a browser has no home screen. One per device:
    minting again replaces the previous token."""
    demoguard.deny(user)
    if not user.get("device_id") or user.get("widget"):
        raise HTTPException(403, "sign in from the mobile app to set up "
                                 "the home-screen widget")
    with _control_conn() as conn:
        token = widget_tokens.mint(conn, user["user_id"], user["tenant_id"],
                                   user["device_id"])
    return {"token": token}


@app.post("/api/devices/push",
          dependencies=[Depends(limit("device_push", 30, 3600))])
@documented(response=device_shapes.DevicePushSaved, body=device_shapes.DevicePushSet)
def device_push_register(request: Request, user: dict = Depends(current_user),
                         body: dict = Body(...)):
    """{"token": "<platform push token>", "platform": "fcm"|"apns"} —
    register this device's native push routing token, or clear it with
    {"token": null}. Device-token callers only: the push token belongs
    to the device that the platform issued it to, and binding it to the
    caller's own row means revoking the device also silences it.

    Refused to the shared demonstration login: a registered push token is
    an outbound channel that carries the household's notices to whichever
    phone registered it, for as long as that device row lives — the same
    durable destination the browser's push subscription is refused for.
    Clearing ({"token": null}) plants nothing and stays open."""
    demoguard.deny(user)
    if body.get("token") is not None:
        demoguard.deny_shared_grant(user)
    if not user.get("device_id"):
        raise HTTPException(403, "sign in from the mobile app to register "
                                 "for push")
    token = body.get("token")
    if token is None:
        with _control_conn() as conn:
            device_tokens.set_push(conn, user["user_id"],
                                   user["device_id"], None)
        return {"ok": True, "registered": False}
    if not isinstance(token, str) or not 10 <= len(token) <= 4096:
        raise HTTPException(400, "bad push token")
    platform = str(body.get("platform") or "")
    if platform not in ("fcm", "apns"):
        raise HTTPException(400, "platform must be fcm or apns")
    # Enforce the platform's token alphabet at the door: APNs tokens are
    # hex, FCM tokens are URL-safe. The token later travels to the push
    # relay, which splices it into vendor URLs — a "token" carrying path or
    # query syntax must never get that far. The relay independently
    # enforces the same shape; this is the first of the two fences.
    shape = (r"[0-9a-fA-F]{16,200}" if platform == "apns"
             else r"[A-Za-z0-9_\-:.~%]{10,4096}")
    if not re.fullmatch(shape, token):
        raise HTTPException(400, "malformed token")
    with _control_conn() as conn:
        n = device_tokens.set_push(conn, user["user_id"],
                                   user["device_id"], token, platform)
    if not n:
        raise HTTPException(404, "device not found")
    return {"ok": True, "registered": True}


@app.post("/api/devices/revoke",
          dependencies=[Depends(limit("devices_revoke", 10, 3600))])
@documented(response=device_shapes.DeviceRevoked, body=device_shapes.DeviceRevoke)
def devices_revoke(request: Request, user: dict = Depends(current_user),
                   body: dict = Body(...)):
    """{"id": "<uuid>"} — revoke one device (own devices only). The
    device revoking ITSELF (mobile sign-out) is frictionless; revoking
    any other is the same "kick the owner's device" posture change as
    session revocation, so it takes the password step-up — plus a live
    authenticator code when TOTP is enrolled."""
    demoguard.deny(user)
    if user.get("script_token"):
        raise HTTPException(403, "script tokens cannot manage devices")
    import uuid as uuid_mod
    try:
        did = uuid_mod.UUID(str(body.get("id") or ""))
    except ValueError:
        raise HTTPException(400, "bad device id")
    if str(user.get("device_id") or "") != str(did):
        # a shared demonstration login signs out its own phone freely, but
        # kicking another holder's phone is theirs to decide, not this one's
        demoguard.deny_shared_login(user)
        # A phone is a signed-in session by another name, so kicking one
        # carries the same live-code requirement as session revocation.
        _require_elevation(
            user, password=str(body.get("password") or ""),
            totp_code=str(body.get("totp_code") or ""),
            recovery_code=str(body.get("recovery_code") or ""))
    with _control_conn() as conn:
        n = device_tokens.revoke_by_id(conn, user["user_id"], did)
    return {"ok": True, "revoked": n}


# ---- account deletion (the CCPA path) ---------------------------------------

# lives in tenancy.delete_tenant_rows (the demo hourly reset shares it);
# this alias serves existing callers/tests
_delete_tenant_rows = tenancy.delete_tenant_rows


# Same throttle as password_change — both take a password guess, and
# a stolen session could otherwise brute the password offline-speed against
# the single most destructive endpoint (full tenant wipe).
@app.post("/api/account/delete",
          dependencies=[Depends(limit("account_delete", 5, 3600))])
@documented(response=auth_shapes.AccountDeleted)
def account_delete(request: Request, user: dict = Depends(current_user),
                   password: str = Form(""), totp_code: str = Form(""),
                   recovery_code: str = Form("")):
    """Full erasure: a FRESH elevation (seconds old — an irreversible act
    must not ride a minutes-old proof), or the legacy in-body password
    (and the current TOTP code when 2FA is on); then deletes every tenant
    row across all tenant tables plus the control-plane user/sessions,
    atomically.

    While the billing add-on is registered but not loaded the rows cannot
    go. The request is then recorded as a deletion that is due (`pending`
    in the answer): the household is locked like any other waiting to be
    deleted, nothing is released, and the nightly purge erases it once the
    add-on loads. Refusing would leave the person to come back and ask
    again for an erasure they are owed."""
    demoguard.deny_shared_login(user)
    # viewers are already stopped by current_user's write gate
    # (this path isn't in VIEWER_WRITE_OK), but household erasure must not
    # depend on a path-prefix allowlist staying correct — gate it here too.
    _owner_only(user)
    if password or recovery_code:
        # LEGACY: the store apps re-prove in the body; the checks and their
        # wording are exactly what they were
        with _control_conn() as conn:
            u = conn.execute(
                "SELECT password_hash, totp_secret FROM users WHERE id=%s",
                (user["user_id"],)).fetchone()
        if not _in_session_password_ok(user["user_id"], u, password,
                                       user.get("email", ""),
                                       "account_delete"):
            raise ReauthRefused("wrong password")
        # The seed is stored encrypted at rest — decrypt before
        # verifying, like every other TOTP site. Verifying the raw
        # ciphertext would make erasure a permanent 401 for any 2FA user
        # on a keyed install, and invisibly so: without a master key
        # decrypt_cp passes plaintext straight through.
        if u["totp_secret"] and not _totp_consume(
                user["user_id"], u["totp_secret"], totp_code):
            raise ReauthRefused("current one-time code required")
        # Irreversible wipe — a passkey-only account must present a
        # recovery code (password alone is insufficient, login refuses it)
        _require_passkey_stepup(user["user_id"], u["totp_secret"],
                                recovery_code)
    else:
        _require_elevation(user, fresh_seconds=60)
    # the status it is taken from is kept, so calling the deletion off
    # puts the household back where it stood
    schedule = (
        "UPDATE tenants SET status_before_delete = CASE WHEN "
        "status='pending_delete' THEN status_before_delete ELSE status END, "
        "status='pending_delete', delete_after=now() WHERE id=%s")
    try:
        ext.gate.require_available("deleting an account")
    except ext.GateUnavailable as e:
        log.error("account deletion of %s recorded, to be finished by the "
                  "nightly purge: %s", user["tenant_id"], e)
        from .adminconsole import _audit
        admin = tenancy.admin_connect()
        try:
            with admin.transaction():
                admin.execute(schedule, (user["tenant_id"],))
                _audit(admin, "tenant_delete_scheduled",
                       target=str(user["tenant_id"]),
                       detail="asked for by the owner; the billing add-on "
                              "is not loaded, the nightly purge finishes it",
                       ip=security.client_ip(request))
        finally:
            admin.close()
        resp = Response('{"ok": true, "pending": true}',
                        media_type="application/json")
        _clear_session_cookie(resp, request)
        return resp
    # Release everything held at external services BEFORE the rows go —
    # aggregator items, the platform-side aggregator user, whatever an
    # installed gate holds. Best-effort: a vendor outage must not block an erasure the
    # user is legally owed. (SMS holds no per-tenant state at the provider
    # — see erasure.release_external, which records that the channel was
    # considered; that module's docstring is the erasure contract.)
    from .. import erasure as _erasure
    # the receipt's face is read now: after the wipe there is no household
    # left to ask which theme, or which format, this address chose
    receipt_face = _login_face(user.get("email") or "", user["tenant_id"])
    admin = tenancy.admin_connect()
    try:
        # An in-flight sync resurrects erased data: the domain tables
        # (items/accounts/transactions/…) have no FK to tenants — only the
        # explicit delete sweep removes their rows — so a sync that started
        # before the wipe happily upserts rows for a tenant whose erasure
        # already committed, with no owner left to notice. Two defenses:
        # take the tenant off 'active' first (delete_after=now() so the
        # nightly purge finishes the job if anything below fails), so the
        # worker's next sweep never picks it up; then BLOCK on every
        # per-tenant lock a background writer holds (the sync doors, the
        # categorize pass after a pull or an import, the nightly sweep — see
        # erasure.WRITER_LOCKS) — a writer already running finishes and
        # releases before the first row is deleted, and any new one's
        # try-lock fails until the wipe is committed.
        admin.execute(schedule, (user["tenant_id"],))
        _erasure.hold_writers(admin, user["tenant_id"])
        released = _erasure.release_external(user["tenant_id"])
        # Capture the non-secret retry identifiers WHILE the rows still
        # exist, then durably audit the release outcome (admin_audit
        # survives the wipe) — a transient vendor outage cannot
        # silently orphan a live external record with no trace and no
        # retry handle.
        retry_ids = _erasure.collect_retry_ids(user["tenant_id"])
        _erasure.audit_release(admin, user["tenant_id"], released, retry_ids)
        try:
            _delete_tenant_rows(admin, user["tenant_id"])
        except Exception:
            # the nightly purge finishes the job, but an operator may
            # restore the household first: its removed banks must not look
            # connected then
            from ..jobs.worker import archive_released_plaid_items
            archive_released_plaid_items(user["tenant_id"])
            raise
    finally:
        # explicit unlock — close() below would release it too (admin
        # connections are not pooled), but a failed erasure retried on this
        # connection must not stack lock acquisitions
        _erasure.release_writers(admin, user["tenant_id"])
        admin.close()
    # the one mail that outlives the account: a receipt that the erasure
    # happened, to the address that asked for it (best-effort). An
    # installed gate appends whatever its own rails could NOT release, so
    # the receipt names anything the holder still has to cancel
    # themselves.
    from ..notify import account_mail
    xp, xh = ext.gate.erasure_receipt(None, user["tenant_id"], released)
    account_mail.account_deleted(user.get("email") or "",
                                 extra_plain=xp, extra_html=xh,
                                 face=receipt_face)
    resp = Response('{"ok": true, "pending": false}',
                    media_type="application/json")
    _clear_session_cookie(resp, request)
    return resp


@app.post("/api/me/email",
          dependencies=[Depends(limit("me_email", 30, 3600))])
@documented(response=household_shapes.MeEmailChanged, body=household_shapes.MeEmailSet)
def me_email(user: dict = Depends(current_user), body: dict = Body(...)):
    """This login's own daily-email delivery: mute or unmute MY address in
    the household's `email_muted` list. Viewers may do this (it is in
    VIEWER_WRITE_OK): a household member controls whether the daily
    verdict reaches their own inbox; the schedule — hour, verdict-only vs
    full — stays the owner's. Nothing else in config is
    touched; the row lock in config_txn keeps a concurrent owner save
    from being lost."""
    demoguard.deny(user)
    mine = (user.get("email") or "").strip().lower()
    if "kind" in body:
        # one kind of mail on or off for my own address — the same change
        # the owner makes from the household grid, through the door every
        # role holds
        if not mine:
            raise HTTPException(400, "no email on this account")
        tc = tenancy.tenant_connect(user["tenant_id"])
        try:
            with budget.config_txn(tc) as cfg:
                _api._apply_email_pref(
                    cfg, {"address": mine, "kind": body.get("kind"),
                          "on": body.get("on")}, user)
                from ..notify import email_prefs
                prefs = email_prefs.view(cfg, mine)
        finally:
            tc.close()
        return {"ok": True, "prefs": prefs}
    if "muted" not in body or not isinstance(body["muted"], bool):
        raise HTTPException(400, "muted must be true or false")
    if not mine:
        raise HTTPException(400, "no email on this account")
    tc = tenancy.tenant_connect(user["tenant_id"])
    try:
        with budget.config_txn(tc) as cfg:
            muted = cfg.get("email_muted") or []
            if isinstance(muted, str):
                muted = [x.strip() for x in muted.split(",") if x.strip()]
            muted = [m for m in muted if str(m).strip().lower() != mine]
            if body["muted"]:
                muted.append(mine)
            cfg["email_muted"] = muted
    finally:
        tc.close()
    return {"ok": True, "muted": body["muted"]}


@app.post("/api/me/push",
          dependencies=[Depends(limit("me_push", 30, 3600))])
@documented(response=household_shapes.MePushChanged, body=household_shapes.MePushSet)
def me_push(user: dict = Depends(current_user), body: dict = Body(...)):
    """This login's own switch for the household's push notices — the
    daily verdict, alerts and reports stop reaching MY browsers and phones
    (users.push_muted, read by both push fan-outs). Every role holds it
    (SELF_WRITE_OK): whether a notice reaches a person's own devices is
    theirs, like their address in the mail mute list. The devices stay
    registered, so notices about the person's own account still arrive and
    unmuting needs no re-enrolment."""
    demoguard.deny(user)
    if "muted" not in body or not isinstance(body["muted"], bool):
        raise HTTPException(400, "muted must be true or false")
    _set_push_muted(user["user_id"], user["tenant_id"], body["muted"])
    return {"ok": True, "muted": body["muted"]}


def _set_push_muted(user_id, tenant_id, muted: bool) -> bool:
    """Write the switch under the ADMIN connection: the app role's UPDATE
    on users is column-scoped to the login factors, on purpose. Returns
    whether a row in this household was written."""
    admin = tenancy.admin_connect()
    try:
        return admin.execute(
            "UPDATE users SET push_muted = %s WHERE id = %s AND tenant_id = %s",
            (muted, user_id, tenant_id)).rowcount == 1
    finally:
        admin.close()


def _mailed_addresses(tc, tenant_id) -> set[str]:
    """Who the household's scheduled mail goes to, before each person's own
    mute: the sender's own list (worker._recipient_lists), so the roster's
    "on the mail" cannot claim someone the sender skips — an invite never
    accepted, an address with no account here on hosted, a paused one."""
    from ..jobs import worker as _worker
    return {str(e).strip().lower() for e in
            _worker._recipient_lists(tc, str(tenant_id),
                                     honour_mute=False)[0]}


def _member_notify(cc, cfg: dict, tenant_id, rows: list[dict],
                   mailed: set[str]) -> dict:
    """What each member of the household receives, keyed by user id:
    their email switches (the address's place in the household's
    recipient and mute lists, and which kinds reach it) and their push
    switch with the devices it governs. The roster reads this for the
    owner, who manages every member's notices from one place. `mailed` is
    _mailed_addresses: whether a person is on the mail at all is the
    scheduled sender's answer, not a second copy of its rules."""
    from ..notify import email_prefs as _email_prefs
    from ..notify import push as _push
    muted = cfg.get("email_muted") or []
    if isinstance(muted, str):
        muted = [x.strip() for x in muted.split(",") if x.strip()]
    muted_set = {str(m).strip().lower() for m in muted
                 if isinstance(m, str)} if isinstance(muted, list) else set()
    browsers = {str(r["user_id"]): r["n"] for r in cc.execute(
        "SELECT user_id, count(*) AS n FROM push_subscriptions "
        f"WHERE tenant_id=%s AND {_push.LIVE} GROUP BY user_id",
        (tenant_id,)).fetchall()}
    phones = {str(r["user_id"]): r["n"] for r in cc.execute(
        """SELECT d.user_id, count(*) AS n FROM device_tokens d
           WHERE d.tenant_id = %s AND d.revoked_at IS NULL
                 AND d.expires_at > now() AND d.push_token IS NOT NULL
                 AND d.push_dead_at IS NULL GROUP BY d.user_id""",
        (tenant_id,)).fetchall()}
    from . import mailguard
    configured = cfg.get("email_recipients") or []
    # every shape a list was ever stored in (`Name <a@x>`, `a@x;b@y`)
    listed_set = {e.strip().lower()
                  for e in mailguard.split_mailboxes(configured)[0]}
    out = {}
    for r in rows:
        email = str(r["email"] or "").strip().lower()
        uid = str(r["id"])
        # on the mail: exactly whom the scheduled sender would mail
        on_mail = email in mailed
        out[uid] = {
            "on_mail": on_mail,
            # on the household's list but not mailed yet (an invite not
            # accepted, mail paused, an owner not verified): the roster
            # says so and keeps the switches, rather than "add them"
            # the owner is on the list by construction, and with no list
            # configured every verified person is: an unverified member
            # is waiting on confirmation, not on being added
            "mail_listed": (on_mail or email in listed_set
                            or r.get("role") == "owner" or not configured),
            "email_muted": email in muted_set,
            "email_prefs": _email_prefs.view(cfg, email),
            "push_muted": bool(r["push_muted"]),
            "push_browsers": int(browsers.get(uid, 0)),
            "push_phones": int(phones.get(uid, 0)),
        }
    return out


@app.post("/api/users/{user_id}/notify",
          dependencies=[Depends(limit("user_notify", 60, 3600))])
@documented(response=household_shapes.UserNotifyChanged, body=household_shapes.UserNotifySet)
def user_set_notify(user_id: str, user: dict = Depends(current_user),
                    body: dict = Body(...)):
    """The owner sets what one household member receives: their push
    switch (`push_muted`), their email switch (`email_muted` — the
    address in or out of the household's mute list) and one kind of mail
    on or off (`email_pref: {kind, on}`). The same switches the member
    flips for themselves through /api/me/push and /api/me/email, written
    to the same places, so the two views can never disagree. Owner-only
    (/api/users is in OWNER_ONLY; stated here too). No step-up: these are
    the owner's own household-mail switches, which the settings save
    already writes for any address without one."""
    demoguard.deny(user)
    _owner_only(user)
    import uuid as uuid_mod
    try:
        target = uuid_mod.UUID(str(user_id))
    except ValueError:
        raise HTTPException(404, "no such member")
    with _control_conn() as conn:
        row = conn.execute(
            "SELECT id, email FROM users WHERE id = %s AND tenant_id = %s",
            (target, user["tenant_id"])).fetchone()
    if not row:
        raise HTTPException(404, "no such member")
    email = str(row["email"] or "").strip().lower()
    # Every part of the body is checked before anything is written, and
    # the push switch (its own autocommit write) goes last, after the mail
    # half has committed or refused inside its config transaction — a 400
    # must mean nothing changed, not "the push half did".
    if "push_muted" in body and not isinstance(body["push_muted"], bool):
        raise HTTPException(400, "push_muted must be true or false")
    if "email_muted" in body and not isinstance(body["email_muted"], bool):
        raise HTTPException(400, "email_muted must be true or false")
    if "email_pref" in body and not isinstance(body["email_pref"], dict):
        raise HTTPException(400, "email_pref must be {kind, on}")
    if ("email_muted" in body or "email_pref" in body) and not email:
        raise HTTPException(400, "that login has no email address")
    if not ("push_muted" in body or "email_muted" in body
            or "email_pref" in body):
        raise HTTPException(
            400, "nothing to change: push_muted, email_muted or email_pref")
    if "email_muted" in body or "email_pref" in body:
        tc = tenancy.tenant_connect(user["tenant_id"])
        try:
            with budget.config_txn(tc) as cfg:
                if "email_muted" in body:
                    muted = cfg.get("email_muted") or []
                    if isinstance(muted, str):
                        muted = [x.strip() for x in muted.split(",")
                                 if x.strip()]
                    muted = [m for m in muted
                             if str(m).strip().lower() != email]
                    if body["email_muted"]:
                        muted.append(email)
                    cfg["email_muted"] = muted
                if "email_pref" in body:
                    pref = body["email_pref"]
                    _api._apply_email_pref(
                        cfg, {"address": email, "kind": pref.get("kind"),
                              "on": pref.get("on")}, user)
        finally:
            tc.close()
    if "push_muted" in body:
        _set_push_muted(target, user["tenant_id"], body["push_muted"])
    # the row as the roster now shows it
    with _control_conn() as cc:
        urow = cc.execute(
            "SELECT id, email, role, verified_at, push_muted FROM users "
            "WHERE id = %s", (target,)).fetchone()
    tc = tenancy.tenant_connect(user["tenant_id"])
    try:
        cfg = budget.load_config(tc)
        mailed = _mailed_addresses(tc, user["tenant_id"])
    finally:
        tc.close()
    with _control_conn() as cc:
        notify = _member_notify(cc, cfg, user["tenant_id"], [urow], mailed)
    return {"ok": True, "notify": notify[str(target)]}


@app.post("/api/account/leave",
          dependencies=[Depends(limit("account_leave", 5, 3600))])
@documented(response=Ok)
def account_leave(request: Request, user: dict = Depends(current_user),
                  password: str = Form(""), totp_code: str = Form(""),
                  recovery_code: str = Form("")):
    """A household MEMBER deletes their own login. The
    owner's account and every tenant row stay exactly as they are — only
    this user's row goes (sessions, passkeys, device tokens, recovery
    codes cascade with it) plus their address off the household's mail
    lists. Same re-auth as the owner's erasure door. Owners cannot use
    it: an owner leaving would orphan the household — that is
    /api/account/delete."""
    demoguard.deny_shared_login(user)
    if user["role"] == "owner":
        raise HTTPException(400, "the owner deletes the account under "
                                 "Settings → Your account")
    if password or recovery_code:
        # LEGACY: in-body re-proof, checks and wording unchanged
        with _control_conn() as conn:
            u = conn.execute(
                "SELECT password_hash, totp_secret FROM users WHERE id=%s",
                (user["user_id"],)).fetchone()
        if not _in_session_password_ok(user["user_id"], u, password,
                                       user.get("email", ""),
                                       "account_leave"):
            raise ReauthRefused("wrong password")
        if u["totp_secret"] and not _totp_consume(
                user["user_id"], u["totp_secret"], totp_code):
            raise ReauthRefused("current one-time code required")
        _require_passkey_stepup(user["user_id"], u["totp_secret"],
                                recovery_code)
    else:
        _require_elevation(user)
    admin = tenancy.admin_connect()
    try:
        with admin.transaction():
            # the script tokens this person made end with them. First: the
            # row's delete NULLs created_by, after which they cannot be
            # found (see user_remove). One transaction, so a refused
            # delete (an owner) revokes nothing.
            admin.execute(
                "UPDATE api_tokens SET revoked_at = now() "
                "WHERE created_by = %s AND tenant_id = %s "
                "AND revoked_at IS NULL AND EXISTS (SELECT 1 FROM users "
                "WHERE id = %s AND role != 'owner')",
                (user["user_id"], user["tenant_id"], user["user_id"]))
            # and so do any invites or webhooks left from a time this
            # person held a role that could make them (same reason, same
            # SET NULL keys — see user_remove)
            still_member = admin.execute(
                "SELECT 1 FROM users WHERE id = %s AND tenant_id = %s "
                "AND role != 'owner' FOR UPDATE",
                (user["user_id"], user["tenant_id"])).fetchone()
            if still_member:
                admin.execute(
                    "DELETE FROM invites WHERE created_by = %s "
                    "AND tenant_id = %s AND used_at IS NULL",
                    (user["user_id"], user["tenant_id"]))
                from ..notify import webhooks as _webhooks
                _webhooks.pause_for_rotation(
                    admin, user["user_id"], reason=_webhooks.REMOVED_REASON)
            gone = admin.execute(
                "DELETE FROM users WHERE id=%s AND role != 'owner' "
                "RETURNING email",
                (user["user_id"],)).fetchone()
            if gone:
                # their questions stay in the household's log, without
                # their name (the same as a member the owner removes)
                from ..engine import assistant as _assistant
                _assistant.forget_asker(admin, user["tenant_id"],
                                        user["user_id"])
    finally:
        admin.close()
    # Off the mail lists only AFTER the row is gone, as user_remove does.
    # Dropped first, a settings page loaded earlier could save them back in
    # the gap — they are still a member then, so the stale-save rule lets
    # them through — and a refused delete (an owner) would have cost them
    # their mail for a leave that never happened.
    if gone:
        _drop_from_mail_lists(user["tenant_id"], gone["email"])
    resp = Response('{"ok": true}', media_type="application/json")
    _clear_session_cookie(resp, request)
    return resp


# `verify_sent` on a pending change's answer. The installed store apps from
# before the address waited for its new mailbox read `verify_sent: true` as
# "the sign-in address moved and is now unverified": they mark the cached
# account unverified and raise a verify banner about the OLD address, whose
# Resend then answers "already verified". A pending change leaves the
# sign-in address where it was, still verified, and current clients read
# `pending_email` instead — so the answer says no verification went to the
# sign-in address, which is also simply true.
_PENDING_VERIFY_SENT = False


@app.post("/api/email/change",
          dependencies=[Depends(limit("email_change", 5, 3600))])
@documented(response=household_shapes.EmailChanged)
def email_change(request: Request, user: dict = Depends(current_user),
                 new_email: str = Form(..., max_length=EMAIL_MAX), password: str = Form(""),
                 totp_code: str = Form(""), recovery_code: str = Form(""),
                 keep_push_endpoint: str = Form(""),
                 reissue_codes: str = Form("")):
    """Change the account email (= the login username). Re-auth like the
    other account-security doors (password + TOTP when enrolled). The write
    goes through the ADMIN connection on purpose: the app role is
    column-scoped OUT of users.email precisely so injected SQL cannot
    rewrite it, so this legitimate path uses admin and nothing reopens that
    grant.

    On a hosted instance the address does not move here. The request is
    recorded and the confirmation link mailed to the NEW address; the
    account moves when that link's confirm button is pressed
    (`email_change_confirm_finish`), so no account can hold an address
    whose mailbox it never proved. The rotation below — sessions, tokens,
    devices, passkeys, push, invites — still happens now: the caller has
    just proved full step-up to move the login, and what it revokes is
    only ever taken away. A self-hosted instance (one household, often no
    mail at all) moves at once, as it always did.

    The confirmation mail is capped (see `_email_change_mail_wait`), and
    the answer is honest about it: past the account's own cap a 429 with
    the real wait and nothing recorded or rotated; past the recipient's
    cap the request is recorded WITHOUT the rotation, and the 429 says a
    confirmation went to that address recently and when to ask again
    (`POST /api/email/change/resend` then mails it and runs the rotation).
    Asking again for the address this credential's live request already
    mailed is a resend: a fresh link, and nothing rotated a second time."""
    demoguard.deny_shared_login(user)
    new_email = new_email.strip().lower()
    from .mailguard import valid_address
    if not valid_address(new_email):
        raise HTTPException(400, "that doesn't look like an email address")
    # LEGACY: the store apps re-prove in the body, with the checks and
    # wording they were built against; anything else reads the window
    legacy = bool(password or recovery_code)
    with _control_conn() as conn:
        u = conn.execute(
            "SELECT password_hash, totp_secret, email FROM users WHERE id=%s",
            (user["user_id"],)).fetchone()
    if legacy and not _in_session_password_ok(
            user["user_id"], u, password, (u or {}).get("email", ""),
            "email_change"):
        # a wrong password here is a guess from inside the session
        raise ReauthRefused("wrong password")
    if not u:
        raise HTTPException(401, "not signed in")
    if new_email == u["email"]:
        return {"ok": True, "email": new_email}   # no-op, not an error
    # Refuse the predictable failures BEFORE burning single-use factors.
    # Consuming the TOTP counter or a one-time recovery code and THEN
    # answering 409 for an address already in use would cost a passkey-only
    # user one of their eight codes on every attempt at a taken address.
    # Best-effort here; the authoritative check
    # re-runs under the advisory lock below (TOCTOU).
    with _control_conn() as conn:
        if conn.execute("SELECT 1 FROM users WHERE email=%s AND id!=%s",
                        (new_email, user["user_id"])).fetchone():
            raise HTTPException(409, "that email is already in use")
    # The household's recipient and mute lists are keyed by address and
    # are the owner's to edit, while this door follows the person's own
    # entry from the old address to the new one. A member or viewer who
    # could take an address the owner put on those lists would then hold
    # its entry: change away and it is dropped, mute and it is silenced.
    # So only an owner may move onto an address already on either list.
    _refuse_listed_address_unless_owner(user, new_email)
    from ..auth import recovery
    hosted = env_flag("OIKONOME_HOSTED")
    if hosted:
        from ..auth import email_change as _email_change
        admin = tenancy.admin_connect()
        try:
            live = _email_change.live(admin, user["user_id"])
            # Changing to it again while its mail is out is asking for the
            # mail again. A second full rotation would only cost the owner
            # the passkeys and devices they re-added since the first one.
            if (live is not None and live["mail_sent_at"] is not None
                    and live["new_email"].lower() == new_email
                    and _email_change_asked_by(live, user)):
                return _resend_email_change(
                    request, user, keep_push_endpoint, new_email=new_email,
                    reissue=_wants_reissue(reissue_codes))
            # Before any single-use factor is spent. The authoritative
            # count re-runs under the address lock below.
            kind, wait = _email_change_mail_wait(admin, user["user_id"],
                                                 new_email)
        finally:
            admin.close()
        if kind == "account" or (kind and legacy):
            # (a recipient-capped request from a store app that re-proves
            # per request is not recorded: recording it would cost the
            # caller a one-time code for a mail that cannot go yet)
            raise _email_change_cap_refusal(kind, wait)
    # The email IS the login identifier and the verdict-email /
    # recovery channel — rotating it is a posture change. For a passkey-only
    # account the password alone is insufficient (mirrors password_change /
    # account_delete); demand a recovery code so a session+password thief
    # can't redirect the account's mail to themselves.
    if legacy:
        if u["totp_secret"] and not _totp_consume(
                user["user_id"], u["totp_secret"], totp_code):
            raise ReauthRefused("current one-time code required")
        keep_passkey = _require_passkey_stepup(
            user["user_id"], u["totp_secret"], recovery_code)
    else:
        _require_elevation(user)
        # the ONE key the eviction below may keep — the credential that
        # proved this caller, not merely one that was used recently
        keep_passkey = _elevation_passkey(user)
    # …and only while that key still exists: a name whose row was deleted
    # in the meantime would evict every OTHER key and leave none.
    keep_passkey = _proved_passkey_or_refuse(user["user_id"], keep_passkey)
    if hosted and not (user.get("session_id") or user.get("device_id")):
        # the pending change lives as long as the credential that asked
        raise HTTPException(
            403, "change the sign-in email from a signed-in browser or "
                 "the app")
    # ONE transaction for the whole rotation, on ONE connection — the same
    # rule password_change records, for the same reason. The email IS the
    # login identifier, so changing it and evicting everything the old one
    # could still reach are a single act, and a rotation that half happens
    # is worse than one that does not. The eviction below can still REFUSE
    # (a passkey deleted between the pre-flight check and its lock), and
    # split across two autocommit connections that refusal would arrive
    # AFTER the address had already changed: the caller told 403 while
    # their login email was in fact new, their other sessions gone, and
    # their tokens, devices, push subscriptions and pending invites still
    # live. In one transaction the refusal rolls the whole act back, so
    # the answer is true either way.
    #
    # It is the ADMIN connection that carries both halves, because the
    # two halves are not symmetric: the app role is column-scoped OUT of
    # users.email (see db/migrate — so injected SQL cannot rewrite a login
    # identifier), while the owner role it connects as holds every
    # privilege the revocations need. Only the higher level can do all of
    # it, so the two halves need one connection at ONE level, not two.
    # Every table touched here is control-plane with no RLS, so the admin
    # connection reads and writes exactly the rows the app role would; and
    # every statement is a parameter-bound write keyed on this user's id,
    # so nothing user-supplied reaches the elevated session as SQL.
    admin = tenancy.admin_connect()
    try:
        # Serialize on the target address under the key signup and the
        # invite claim take, so a change, a signup and a claim aiming at one
        # address queue behind each other instead of all passing the
        # taken-address check and racing to the unique index. (A key of its
        # own here would only serialize changes against changes.)
        with admin.transaction():
            admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                          ("oikonome:signup:" + new_email,))
            # and the per-user factor lock BEFORE the users write, the
            # canonical order — the rotation below takes it, and
            # reaching it only after this transaction held the users row
            # would invert the order the TOTP doors use.
            _lock_user_factors(admin, user["user_id"])
            # the household's settings next, in the canonical order: the
            # move below rewrites the mail lists in this same transaction
            _hold_household_settings(admin, user["tenant_id"])
            _caller_still_signed_in(admin, user)
            if admin.execute("SELECT 1 FROM users WHERE email=%s AND id!=%s",
                             (new_email, user["user_id"])).fetchone():
                raise HTTPException(409, "that email is already in use")
            withheld = None
            if hosted:
                # counted before this request's own row, under the address
                # lock, so two racing requests cannot both read "room left"
                kind, wait = _email_change_mail_wait(
                    admin, user["user_id"], new_email)
                if kind == "account":
                    raise _email_change_cap_refusal(kind, wait)
                if kind:
                    withheld = (kind, wait)
            from ..auth import email_change as _email_change
            if withheld:
                # Recorded, so the settings card shows it and the resend
                # door can mail it once the cap allows — but no rotation:
                # nothing was sent, the address cannot move yet, and the
                # resend runs the rotation when it does send the link.
                _email_change.request(
                    admin, user["user_id"], u["email"], new_email,
                    session_id=None if user.get("device_id")
                    else user.get("session_id"),
                    device_id=user.get("device_id"), mail_sent=False)
            else:
                # The CREDENTIAL rotation (auth/posture), before the users
                # row changes: the email IS the login identifier and the
                # recovery channel, so it is rotated like a credential —
                # sessions, devices, tickets, passkeys (the proving one
                # kept), tokens, webhooks (recorded under the address their
                # maker had), outbound settings, the SMS number, invites and
                # members, support grants, push (this browser's kept),
                # pending recoveries, and the sheet voided or — for a client
                # that shows the new one — reissued. The batch rides this
                # same admin connection (recovery.issue_here), so it commits
                # with the change and the address write never waits on it.
                rotated = posture.rotate(
                    admin, recovery.issue_here(admin), user,
                    posture.CREDENTIAL, mint=_wants_reissue(reissue_codes),
                    keep_passkey=keep_passkey,
                    keep_push_endpoint=keep_push_endpoint)
                if hosted:
                    # the address waits for its mailbox (docstring); the
                    # request answers only while the credential making it
                    # stays signed in
                    change_token = _email_change.request(
                        admin, user["user_id"], u["email"], new_email,
                        session_id=None if user.get("device_id")
                        else user.get("session_id"),
                        device_id=user.get("device_id"))
                    revert_token = None
                else:
                    change_token = None
                    revert_token = _move_login_email(
                        admin, user["user_id"], u["email"], new_email)
                    moved = _move_mail_lists(
                        admin, user["tenant_id"], u["email"], new_email)
    except UniqueViolation as e:
        # a writer that does not take the address lock (an operator's own
        # edit, a future door) got there first: still the caller's 409,
        # never a 500 after a full step-up
        if "email" not in (e.diag.constraint_name or ""):
            raise
        raise HTTPException(409, "that email is already in use")
    finally:
        admin.close()
    if withheld:
        raise _email_change_cap_refusal(*withheld)
    rotated = _rotated_answer(new_email, rotated)
    if change_token is not None:
        _notify_security_change(user, posture.notice(
            "email_change_requested", posture.CREDENTIAL, rotated))
        _send_email_change_confirm(new_email, change_token,
                                   user["tenant_id"])
        # "email" is still the sign-in address: nothing moved yet
        return {"ok": True, "email": u["email"], "pending_email": new_email,
                "verify_sent": _PENDING_VERIFY_SENT,
                "mail_list_entry_dropped": False, **rotated}
    mail_list_entry_dropped = _after_login_email_moved(
        user["tenant_id"], u["email"], new_email, revert_token, moved,
        proven=False)
    return {"ok": True, "email": new_email, "pending_email": None,
            "verify_sent": False,
            "mail_list_entry_dropped": mail_list_entry_dropped, **rotated}


def _move_login_email(admin, user_id, old_email: str, new_email: str):
    """Write the new login address, verified, inside the caller's
    transaction (address lock and factor lock already held). Returns the
    raw revert token for the address being left, or None when that
    address never proved its mailbox."""
    # read before the write: whether the address being left ever proved
    # its mailbox decides if it gets a way back
    before = admin.execute(
        "SELECT verified_at IS NOT NULL AS v, tenant_id FROM users "
        "WHERE id=%s", (user_id,)).fetchone()
    old_verified = before["v"]
    # the gate hears of the move while the row still holds the address
    # being left (and whether it was verified)
    ext.gate.on_login_email_moved(admin, before["tenant_id"], user_id,
                                  old_email, new_email)
    # Verified on both roads: self-host trusts its one household, and on
    # hosted this runs only from the new mailbox's own confirm button.
    admin.execute(
        "UPDATE users SET email=%s, verified_at=now(), "
        "first_verified_at=coalesce(first_verified_at, now()) WHERE id=%s",
        (new_email, user_id))
    ext.gate.on_email_verified(admin, before["tenant_id"], user_id)
    # Every recovery still on its way to the address being left ends with
    # the move: a reset link or a cooling-off factor reset minted to that
    # mailbox while a hosted change waited for its confirm would otherwise
    # land on the account at its new address and strip its credentials.
    posture.end_pending_recoveries(admin, user_id)
    # the address is the account's now; nothing else may still be on its
    # way to it
    from ..auth import email_change as _email_change
    _email_change.cancel(admin, user_id)
    # and the way back, for the address being left: minted in the same
    # transaction, so a change that commits always has one. Only for an
    # address that proved its mailbox: a typo made at signup or an inbox
    # since handed to someone else is told the account left, but must not
    # be able to take it back.
    from ..auth import email_revert
    return email_revert.create(admin, user_id, old_email, new_email) \
        if old_verified else None


def _after_login_email_moved(tenant_id, old_email: str, new_email: str,
                             revert_token, moved, *, proven: bool) -> bool:
    """What follows a committed move of the login address, outside the
    transaction: the delivery record and the notice (with its undo link)
    to the address left behind. `moved`: what `_move_mail_lists` answered
    inside the transaction. `proven`: the new mailbox has just answered a
    link. Returns whether a mail-list entry was dropped."""
    # whatever was recorded about the OLD address is now irrelevant to
    # this account, and the new one starts with a clean slate — a stale row
    # from a previous owner of the same address would otherwise pause the
    # first send before it was ever tried. Upstream reactivation only when
    # the mailbox has answered a link: reactivating on an address merely
    # typed into a form would hand anyone a way to scrub the provider's
    # suppression list.
    #
    # `email_delivery_state` is keyed on the ADDRESS with no tenant column,
    # so this clear is global. That it cannot wipe somebody ELSE's live
    # failure row rests on two guards that are not obviously about this:
    # `users.email` is UNIQUE instance-wide (so no other account can hold
    # this address), and hosted recipients must be members. If either ever
    # relaxes — per-tenant email uniqueness, free-form recipients on a
    # multi-tenant box — this line starts clearing a bounce that belongs to
    # a different household, and their mail resumes to a dead address until
    # it bounces again. Scope the table before relaxing either.
    #
    # A spam complaint is kept even so. Only the person who complained can
    # take it back, and typing an address into this form proves nothing
    # about who reads it: an address someone else receives mail at (a
    # household's daily-email recipient, say) must not have its complaint
    # wiped by an account that merely renamed itself to it.
    from ..notify import delivery as _delivery
    _delivery.clear(new_email, reactivate=proven, keep_complaint=True)
    # the household's mail lists moved with the address, in its
    # transaction; the face of the notice below was read there, before the
    # old address's plain-text choice went away with the person
    dropped, left_face = moved
    if left_face is None:
        left_face = _login_face(old_email, tenant_id)
    # The old address hears about it, with the link that undoes it. The
    # change revoked everything else the old login reached, so a change
    # made from a hijacked session would otherwise be silent: the owner is
    # simply signed out, and the address they know names no account.
    import threading
    threading.Thread(target=_deliver_in_face,
                     args=(left_face, _deliver_email_change_notice,
                           old_email, new_email, tenant_id, revert_token),
                     daemon=True).start()
    return dropped


def _pending_email_change(conn, user_id) -> dict | None:
    """The account's login-email change waiting for its new mailbox, or
    None. Read on the caller's pooled control connection, through the app
    role's column grant (never the token): /api/me runs on every page load
    and must not open a connection of its own. A request whose mail a send
    cap held back is not waiting for anything the person can act on, so it
    is not reported (see `email_change.pending`)."""
    if not env_flag("OIKONOME_HOSTED"):
        return None
    from ..auth import email_change as _email_change
    row = _email_change.pending(conn, user_id)
    return row if row is not None and row["mailed"] else None


@app.post("/api/email/change/cancel")
@documented(response=household_shapes.EmailChangeCancelled)
def email_change_cancel(user: dict = Depends(current_user)):
    """Withdraw a pending login-email change. Only takes something away,
    so it asks for no step-up."""
    demoguard.deny_shared_login(user)
    from ..auth import email_change as _email_change
    admin = tenancy.admin_connect()
    try:
        n = _email_change.cancel(admin, user["user_id"])
    finally:
        admin.close()
    return {"ok": True, "cancelled": n > 0}


@app.post("/api/email/change/resend",
          dependencies=[Depends(limit("email_change_resend", 5, 3600))])
@documented(response=household_shapes.EmailChanged)
def email_change_resend(request: Request,
                        user: dict = Depends(current_user),
                        keep_push_endpoint: str = Form(""),
                        reissue_codes: str = Form("")):
    """Mail the pending login-email change's confirmation link again — for
    a first mail that went to spam or never arrived, so the fix is not
    pressing Change again. Only from the browser or app that asked (the
    request lives as long as that credential). The same caps as the change
    door, with the same honest 429s. The new mail carries a fresh link and
    the earlier one stops working.

    A request whose first mail a cap withheld was recorded without the
    credential rotation; mailing it now runs that rotation, so it needs
    the same open step-up window the change door does (403
    `elevation_required` otherwise) and answers the same rotation fields.
    Answers `{ok, email, pending_email, verify_sent: false, resent: true,
    …rotation counts}`; 409 when no change is waiting."""
    demoguard.deny_shared_login(user)
    if not env_flag("OIKONOME_HOSTED"):
        raise HTTPException(409, "there is no email change waiting to be "
                                 "confirmed")
    return _resend_email_change(request, user, keep_push_endpoint,
                                reissue=_wants_reissue(reissue_codes))


def _email_change_asked_by(live: dict, user: dict) -> bool:
    """Whether this caller is the credential the live request was made
    from (a phone's device token, else the browser session)."""
    if live["device_id"] is not None:
        return str(live["device_id"]) == str(user.get("device_id") or "")
    return (live["session_id"] is not None and not user.get("device_id")
            and str(live["session_id"]) == str(user.get("session_id") or ""))


def _resend_email_change(request: Request, user: dict,
                         keep_push_endpoint: str = "", *,
                         new_email: str | None = None,
                         reissue: bool = False) -> dict:
    """The resend door's body, shared with the change door's "same address
    again" case. `new_email`: the address the caller asked for, which the
    live request must still name. `reissue`: the client shows a reissued
    recovery sheet (only a rotation this mail runs reissues one)."""
    from ..auth import email_change as _email_change
    from ..auth import recovery
    uid = user["user_id"]
    gone = HTTPException(409, "there is no email change waiting to be "
                              "confirmed")
    rotated = None
    admin = tenancy.admin_connect()
    try:
        with admin.transaction():
            live = _email_change.live(admin, uid)
            if live is None or (new_email is not None
                                and live["new_email"].lower() != new_email):
                raise gone
            if not _email_change_asked_by(live, user):
                raise HTTPException(
                    409, "send it again from the browser or app that asked "
                         "for the change")
            # the change door's lock order: the address, then the factors
            admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                          ("oikonome:signup:" + live["new_email"].lower(),))
            _lock_user_factors(admin, uid)
            _caller_still_signed_in(admin, user)
            again = _email_change.live(admin, uid, for_update=True)
            if again is None or again["id"] != live["id"]:
                raise gone
            if admin.execute(
                    "SELECT 1 FROM users WHERE lower(email)=lower(%s) "
                    "AND id<>%s", (live["new_email"], uid)).fetchone():
                raise HTTPException(409, "that email is already in use")
            kind, wait = _email_change_mail_wait(admin, uid,
                                                 live["new_email"])
            if kind:
                raise _email_change_cap_refusal(kind, wait)
            if live["mail_sent_at"] is None:
                # never mailed, so never rotated: the change door's rotation,
                # proved the way that door proves it
                _require_elevation(user)
                keep_passkey = _proved_passkey_or_refuse(
                    uid, _elevation_passkey(user))
                # the change door's CREDENTIAL rotation (see there)
                rotated = _rotated_answer(live["new_email"], posture.rotate(
                    admin, recovery.issue_here(admin), user,
                    posture.CREDENTIAL, mint=reissue,
                    keep_passkey=keep_passkey,
                    keep_push_endpoint=keep_push_endpoint))
                change_token = _email_change.resend(admin, live)
            else:
                change_token = _email_change.resend(admin, live)
    finally:
        admin.close()
    if rotated is not None:
        _notify_security_change(user, posture.notice(
            "email_change_requested", posture.CREDENTIAL, rotated))
    _send_email_change_confirm(live["new_email"], change_token,
                               user["tenant_id"])
    return {"ok": True, "email": live["old_email"],
            "pending_email": live["new_email"],
            "verify_sent": _PENDING_VERIFY_SENT,
            "resent": True, "mail_list_entry_dropped": False,
            **(rotated or _rotated_answer(live["new_email"]))}


def _rotated_answer(new_email: str, rotated: dict | None = None) -> dict:
    """What a login-email change answers about the rotation it ran (the
    posture report; all zeros when it ran none)."""
    from ..notify import emailhint as _emailhint
    return {**(rotated if rotated is not None else posture.blank_report()),
            # an earlier request this one replaced is what was asked for,
            # not news
            "email_change_withdrawn": None,
            # a "did you mean…?" for an address that looks like a typo of a
            # major provider. Advisory ONLY — a form that refuses your own
            # email is worse than a rare undelivered message, and some real
            # domains do look like typos of big ones.
            "hint": _emailhint.suggest(new_email)}


def _send_email_change_confirm(new_email: str, token: str,
                               tenant_id) -> None:
    import threading
    threading.Thread(target=_deliver_email_change_confirm,
                     args=(new_email, token, tenant_id),
                     daemon=True).start()


# The confirmation goes to an address the caller TYPED, which may belong to
# anyone. Like the reset and reclaim mail, it is capped per recipient — so
# neither a pool of IPs nor a pool of throwaway accounts can mail-bomb one
# inbox through the instance's relay — and per account, so one account
# cannot spray the mail at a list of strangers. Generous for a person
# fixing a typo: three tries in an hour.
#
# Only mail that was SENT counts (`email_change_requests.mail_sent_at`): a
# withheld request is not a mail. The recipient cap never counts the
# caller's own account — its own mail is the account cap's business — or
# another household could fill it with five requests and silence the
# address's real owner for a day. What it still tells a caller is that
# someone had that address mailed several times in the last hour or day;
# the refusal reads the same whoever that was.
_CHANGE_MAIL_PER_RECIPIENT_HOUR = 3
_CHANGE_MAIL_PER_RECIPIENT_DAY = 5
_CHANGE_MAIL_PER_ACCOUNT_DAY = 5


def _email_change_mail_wait(admin, user_id,
                            new_email: str) -> tuple[str | None, int]:
    """Whether one more confirmation mail to `new_email` may go out for
    this account: (None, 0) when it may, else ("account" | "recipient",
    seconds until it may). The change door runs it again inside its
    transaction, under the target address's lock."""
    import math
    e = new_email.strip().lower()
    rows = admin.execute(
        """SELECT user_id = %(u)s AS own, lower(new_email) = %(e)s AS to_e,
                  extract(epoch FROM now() - mail_sent_at)::float AS age
             FROM email_change_requests
            WHERE mail_sent_at > now() - interval '24 hours'
              AND (user_id = %(u)s OR lower(new_email) = %(e)s)""",
        {"e": e, "u": user_id}).fetchall()

    def wait(ages, cap, window):
        # until enough of the oldest mails leave the window to make room
        if len(ages) < cap:
            return 0
        ages = sorted(ages, reverse=True)
        return max(1, math.ceil(window - ages[len(ages) - cap]))

    own = [r["age"] for r in rows if r["own"]]
    w = wait(own, _CHANGE_MAIL_PER_ACCOUNT_DAY, 86400)
    if w:
        return "account", w
    theirs = [r["age"] for r in rows if r["to_e"] and not r["own"]]
    w = max(wait([a for a in theirs if a < 3600],
                 _CHANGE_MAIL_PER_RECIPIENT_HOUR, 3600),
            wait(theirs, _CHANGE_MAIL_PER_RECIPIENT_DAY, 86400))
    return ("recipient", w) if w else (None, 0)


def _wait_words(seconds: int) -> str:
    minutes = -(-seconds // 60)
    if minutes <= 1:
        return "a minute"
    if minutes < 90:
        return f"{minutes} minutes"
    return f"about {round(minutes / 60)} hours"


def _email_change_cap_refusal(kind: str, wait: int) -> HTTPException:
    """The 429 a capped confirmation mail answers, with the real wait."""
    if kind == "account":
        text = ("this account has asked for as many confirmation emails as "
                "it may in a day — you can ask again in "
                f"{_wait_words(wait)}")
    else:
        # The recipient cap counts only OTHER accounts' mail to the
        # address (the caller's own is the account cap's business), so
        # nothing in that inbox is this caller's: say none was sent,
        # never "check that inbox".
        text = ("that address has been sent as many confirmation emails "
                "as it may for now, so none was sent for this change — you "
                f"can ask again in {_wait_words(wait)}")
    return HTTPException(429, text, headers={"Retry-After": str(wait)})


def _deliver_email_change_confirm(new_email: str, token: str,
                                  tenant_id) -> None:
    """Mail the confirm link to the address the account asked to move to —
    the _deliver_reset doctrine (the operator's relay first, a pinned base
    URL or no link in the mail, the log line as the delivery when it
    cannot be mailed). Written for a reader who may not have asked: the
    one thing a stranger must not do is press the button. NEVER raises."""
    from ..auth import email_change as _email_change
    from . import report as _report
    from . import spamdefense
    # the intake gate signup runs, not just the list lookup: the address
    # here is typed by the caller, exactly like a signup's. Off the request
    # path (this runs on its own thread), so its live check costs no one.
    if spamdefense.check("email_change", new_email)["blocked"]:
        log.info("skipping email-change confirmation to blocked recipient "
                 "%s", new_email)
        return
    path = f"/account/email-change?token={token}"
    hours = int(_email_change.CHANGE_TTL.total_seconds() // 3600)
    base = os.environ.get("OIKONOME_BASE_URL", "").rstrip("/")
    smtp = _smtp_for(new_email, tenant_id)
    if smtp and smtp["configured"] and not base:
        log.warning("SMTP is configured but OIKONOME_BASE_URL is not set — "
                    "refusing to email a Host-derived email-change link")
    if smtp and smtp["configured"] and base:
        try:
            from ..notify import mailkit
            plain, html = mailkit.render(mailkit.Message(
                heading="Confirm your new sign-in email",
                paragraphs=["Someone asked to make this address the "
                            "sign-in email of an Oikonome account. If it "
                            "was you, confirm it."],
                action=("Confirm the new email", f"{base}{path}"),
                after=[f"The link is valid for {hours} hours and works "
                       "once."],
                not_you="If it was not you, ignore this mail: nothing "
                        "changes unless the button on that page is "
                        "pressed."),
                # the address is not the account's yet, so the account's
                # household theme decides, not a choice stored for it
                _tenant_face(tenant_id))
            _report.send("Confirm your new sign-in email — Oikonome", plain,
                         html, [new_email], smtp=smtp, bcc=False)
            return
        except Exception:                                # noqa: BLE001
            log.exception("email-change confirmation to %s failed; logging "
                          "the link instead", new_email)
    _log_link("email-change confirmation link", new_email, path)


def _email_change_page(**ctx):
    from fastapi.responses import HTMLResponse
    from . import todayview
    status = ctx.pop("status", 200)
    return HTMLResponse(
        todayview._env.get_template("email_change_confirm.html").render(
            centered=True, title="Confirm your new sign-in email",
            support_email=support_email(), **ctx), status_code=status)


_EMAIL_CHANGE_GONE = (
    "This link is invalid, has expired, or has already been used — or the "
    "change was withdrawn. Sign in and ask for the change again.")


@app.get("/account/email-change",
         dependencies=[Depends(limit("email_change_confirm", 30, 3600)),
                       Depends(_not_demo_instance)])
def email_change_confirm_page(token: str = ""):
    """The mailed link lands on a confirm page; the POST behind its one
    button is what moves the account. A mail scanner fetches every link in
    a message, and a GET that moved the login would let one confirm, for
    a stranger's account, the address it is guarding."""
    from ..auth import email_change as _email_change
    from ..auth import email_revert
    admin = tenancy.admin_connect()
    try:
        r = _email_change.lookup(admin, token)
    finally:
        admin.close()
    if r is None:
        return _email_change_page(state="gone", error=_EMAIL_CHANGE_GONE,
                                  status=400)
    return _email_change_page(state="confirm", token=token,
                              new_email=r["new_email"],
                              shown=email_revert.mask(r["old_email"]))


@app.post("/account/email-change",
          dependencies=[Depends(limit("email_change_confirm", 30, 3600)),
                        Depends(_not_demo_instance)])
def email_change_confirm_finish(token: str = Form("")):
    """Move the account onto the address this link was mailed to. The
    press proves the mailbox, so the address arrives verified; the address
    left behind is told and gets its undo link, exactly as a self-hosted
    change does.

    One transaction under the address lock signup, the claim and the
    revert take, then the per-user factor lock (the canonical order), and
    the request re-read under both: an address someone signed up with in
    the meantime is theirs, and a request the account has since ended
    (a reset, a revert, the session that asked signed out) moves nothing."""
    from ..auth import email_change as _email_change
    from ..auth import email_revert
    admin = tenancy.admin_connect()
    try:
        with admin.transaction():
            r = _email_change.lookup(admin, token)
            if r is None:
                return _email_change_page(state="gone",
                                          error=_EMAIL_CHANGE_GONE,
                                          status=400)
            new = r["new_email"]
            admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                          ("oikonome:signup:" + new.lower(),))
            _lock_user_factors(admin, r["user_id"])
            _hold_household_settings(admin, r["tenant_id"])
            r = _email_change.lookup(admin, token, for_update=True)
            if r is None or not _email_change.spend(admin, r["id"]):
                return _email_change_page(state="gone",
                                          error=_EMAIL_CHANGE_GONE,
                                          status=400)
            if admin.execute(
                    "SELECT 1 FROM users WHERE lower(email)=lower(%s) "
                    "AND id<>%s", (new, r["user_id"])).fetchone():
                # spent, so the refusal is final: the address went to
                # whoever proved it first
                return _email_change_page(state="taken", new_email=new,
                                          status=409)
            revert_token = _move_login_email(
                admin, r["user_id"], r["old_email"], new)
            moved = _move_mail_lists(admin, r["tenant_id"], r["old_email"],
                                     new)
    except UniqueViolation as e:
        # a writer that does not take the address lock got there first
        if "email" not in (e.diag.constraint_name or ""):
            raise
        return _email_change_page(state="taken", new_email=r["new_email"],
                                  status=409)
    except ext.GateUnavailable:
        # rolled back whole, the link unspent: pressing again later works
        return _email_change_page(
            state="confirm", token=token, new_email=r["new_email"],
            shown=email_revert.mask(r["old_email"]),
            error="This can't be done right now — please try again in a "
                  "few minutes.", status=503)
    finally:
        admin.close()
    _after_login_email_moved(r["tenant_id"], r["old_email"], new,
                             revert_token, moved, proven=True)
    return _email_change_page(state="done", new_email=new)


def _email_revert_page(**ctx):
    from fastapi.responses import HTMLResponse
    from . import todayview
    status = ctx.pop("status", 200)
    return HTMLResponse(todayview._env.get_template("email_revert.html").render(
        centered=True, title="Undo an email change",
        support_email=support_email(), **ctx), status_code=status)


_EMAIL_REVERT_GONE = (
    "This link is invalid, has expired, or has already been used — or the "
    "account is already back on this address. If you still cannot sign "
    "in, use Reset password on the sign-in page.")


@app.get("/account/email-revert",
         dependencies=[Depends(limit("email_revert", 30, 3600)),
                       Depends(_not_demo_instance)])
def email_revert_page(token: str = ""):
    """The mailed link lands on a confirm page; the POST behind its one
    button is what spends the token. Mail scanners follow links, and a GET
    that signed the account out would let any of them undo a change the
    owner meant to make."""
    from ..auth import email_revert
    admin = tenancy.admin_connect()
    try:
        r = email_revert.lookup(admin, token)
    finally:
        admin.close()
    if r is None:
        return _email_revert_page(state="gone", error=_EMAIL_REVERT_GONE,
                                  status=400)
    return _email_revert_page(state="confirm", token=token,
                              old_email=r["old_email"],
                              removes_members=bool(
                                  reset_mod._recovery_member_window_days()),
                              shown=email_revert.mask(r["current_email"]))


@app.post("/account/email-revert",
          dependencies=[Depends(limit("email_revert", 30, 3600)),
                        Depends(_not_demo_instance)])
def email_revert_finish(token: str = Form("")):
    """Put the account back on the address the link was mailed to, sign
    every session and device out, and mail that address a password reset.

    What it deliberately does NOT do is touch a factor. The old inbox may
    be exactly why the owner moved away from it, so reading it must not
    amount to owning the account: the reset this starts keeps the usual
    rule (an account with a second factor also needs a recovery code), and
    it is the reset, once completed, that clears whatever a hijacker
    enrolled. Everything else here only takes access away — sessions,
    devices, script tokens, push, webhooks, a support window, a pending
    recovery, pending invites, the members who joined through this owner's
    invites since the change — which is the safe direction for whoever clicks.

    One transaction under the address lock signup and the email change
    take, then the per-user factor lock (the canonical order), so a signup
    or a second change aimed at the same address queues behind it."""
    from ..auth import email_revert
    admin = tenancy.admin_connect()
    try:
        with admin.transaction():
            r = email_revert.lookup(admin, token)
            if r is None:
                return _email_revert_page(state="gone",
                                          error=_EMAIL_REVERT_GONE,
                                          status=400)
            old = r["old_email"]
            admin.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                          ("oikonome:signup:" + old.lower(),))
            _lock_user_factors(admin, r["user_id"])
            _hold_household_settings(admin, r["tenant_id"])
            # re-read under the locks: a twin click, or a change that
            # landed meanwhile, decides what this one finds
            r = email_revert.lookup(admin, token, for_update=True)
            if r is None or not email_revert.spend(admin, r["id"]):
                return _email_revert_page(state="gone",
                                          error=_EMAIL_REVERT_GONE,
                                          status=400)
            # and every link minted after this one: those went to
            # addresses the account only held after the change being
            # undone, which is where a hijacker's second change sends its
            # link — left live, it would move the account back again and
            # void the reset this mails. Burnt even when the refusal below
            # ends the revert, for the same reason.
            email_revert.burn_later(admin, r["id"])
            if admin.execute(
                    "SELECT 1 FROM users WHERE lower(email)=lower(%s) "
                    "AND id<>%s", (old, r["user_id"])).fetchone():
                # Another account holds the address now. Taking it from
                # that account is not something a link to it can decide;
                # the token is spent so the refusal is final, and the
                # operator is who can sort it out.
                return _email_revert_page(
                    state="taken", old_email=old, status=409)
            uid = r["user_id"]
            # The REVERT rotation (auth/posture), before the users row:
            # every session and device (no caller to spare — this is a
            # link), mint tickets, script tokens, webhooks, support grants,
            # push, pending invites and the members who joined through them
            # since the change being undone (never an earlier one), and
            # any reset link or cooling-off recovery started meanwhile by
            # whoever held the account — before the fresh reset below is
            # minted, so that one is the only one that works. No factor
            # and not the sheet: the reset asks for one.
            posture.rotate(admin, None, {"user_id": uid}, posture.REVERT,
                           since=r["changed_at"])
            # the address the revert leaves is reported like any other
            # move, but the undo of a hijack never waits on the add-on: a
            # gate that cannot record it — absent, or failing in the
            # database — is logged, not fatal. A savepoint, so a failed
            # statement inside the hook rolls back only the hook's own
            # writes and leaves this transaction usable.
            try:
                with admin.transaction():
                    left = admin.execute(
                        "SELECT email FROM users WHERE id=%s",
                        (uid,)).fetchone()
                    ext.gate.on_login_email_moved(
                        admin, r["tenant_id"], uid,
                        left["email"] if left else None, old)
            except Exception as e:                       # noqa: BLE001
                log.warning("email revert: address left not recorded: %s", e)
            # the click proves this mailbox, so the address is verified
            admin.execute("UPDATE users SET email=%s, verified_at=now() "
                          "WHERE id=%s", (old, uid))
            # same rule for the verification hook: the undo of a hijack
            # never fails on the add-on's bookkeeping
            try:
                with admin.transaction():
                    ext.gate.on_email_verified(admin, r["tenant_id"], uid)
            except Exception as e:                       # noqa: BLE001
                log.warning("email revert: verification not recorded: %s", e)
            reset_token = reset_mod.create_reset(admin, uid)
            # the person's own mute follows them back, as it followed them
            # away, in the same commit as the address; the face of the
            # notice is the one the address being left had chosen, read
            # before that choice goes back with the person
            _dropped, left_face = _move_mail_lists(
                admin, r["tenant_id"], r["current_email"], old)
    except UniqueViolation as e:
        # a writer that does not take the address lock got there first
        if "email" not in (e.diag.constraint_name or ""):
            raise
        return _email_revert_page(state="taken", old_email=r["old_email"],
                                  status=409)
    finally:
        admin.close()
    if left_face is None:
        left_face = _login_face(r["current_email"], r["tenant_id"])
    import threading
    threading.Thread(target=_deliver_reset, args=(old, reset_token),
                     daemon=True).start()
    threading.Thread(target=_deliver_in_face,
                     args=(left_face, _deliver_email_reverted_notice,
                           r["current_email"], r["tenant_id"]),
                     daemon=True).start()
    return _email_revert_page(state="done", old_email=old)


@app.get("/today")
def today_page(user: dict = Depends(current_user)):
    # Jinja page retired: the SPA owns the UI (today_body.html lives on
    # as the daily email's template — see todayview.render_email)
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/app/", status_code=303)


@app.post("/alerts/dismiss")
def alerts_dismiss(request: Request, user: dict = Depends(current_user),
                   kind: str = Form(...), message: str = Form(...),
                   back: str = Form("/today")):
    from fastapi.responses import RedirectResponse
    from ..engine import alerts as alerts_mod
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        alerts_mod.dismiss(conn, kind, message)
    finally:
        conn.close()
    dest = (back if back.startswith("/") and not back.startswith("//")
            and "\\" not in back else "/today")
    return RedirectResponse(dest, status_code=303)


@app.post("/alerts/restore")
def alerts_restore(request: Request, user: dict = Depends(current_user),
                   kind: str = Form(...), message: str = Form(...),
                   back: str = Form("/today")):
    from fastapi.responses import RedirectResponse
    from ..engine import alerts as alerts_mod
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        alerts_mod.restore(conn, kind, message)
    finally:
        conn.close()
    dest = (back if back.startswith("/") and not back.startswith("//")
            and "\\" not in back else "/today")
    return RedirectResponse(dest, status_code=303)


@app.get("/doctor")
def doctor_page(user: dict = Depends(current_user)):
    # Jinja page retired: the SPA owns the UI
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/app/doctor", status_code=303)


@app.get("/api/doctor")
@documented(response=doctor_shapes.DoctorReport)
def doctor_api(user: dict = Depends(current_user)):
    """The same named checks the Jinja /doctor page renders, plus an
    overall verdict — the SPA Doctor page consumes this."""
    from . import doctor
    checks = doctor.checks(str(user["tenant_id"]),
                           owner=user.get("role") == "owner")
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


@app.get("/api/doctor/bundle")
@documented(response=doctor_shapes.DoctorBundle)
def doctor_bundle(user: dict = Depends(current_user)):
    from . import doctor
    return doctor.bundle(str(user["tenant_id"]),
                         owner=user.get("role") == "owner")


@app.get("/api/doctor/scripts")
@documented(response=doctor_shapes.ScriptHeartbeats)
def doctor_scripts(user: dict = Depends(current_user)):
    """Push-heartbeats for the Doctor page's Data-collectors panel: one
    row per script-fed source with a computed fresh/stale/off status."""
    from ..sync import heartbeat
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        return {"scripts": heartbeat.panel(conn)}
    finally:
        conn.close()


@app.post("/api/doctor/scripts/{source}")
@documented(response=Ok, body=doctor_shapes.ScriptWatchSet)
def doctor_scripts_update(source: str, user: dict = Depends(current_user),
                          body: dict = Body(...)):
    """Watch settings for one source: expected_hours (0 = never warn)
    and/or alerts (opt-in stale email). Clearing the alert edge on any
    change lets a re-armed alert fire again."""
    sets, vals = [], []
    if "expected_hours" in body:
        try:
            hours = int(body["expected_hours"])
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(422, "expected_hours must be an integer")
        if not 0 <= hours <= 24 * 90:
            raise HTTPException(422, "expected_hours out of range")
        sets += ["expected_hours=%s"]
        vals += [hours]
    if "alerts" in body:
        sets += ["alerts=%s"]
        vals += [1 if body["alerts"] else 0]
    if not sets:
        raise HTTPException(422, "nothing to update")
    sets += ["alerted_at=NULL"]
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        n = conn.execute(
            f"UPDATE script_heartbeats SET {', '.join(sets)} WHERE source=%s",
            (*vals, source)).rowcount
    finally:
        conn.close()
    if not n:
        raise HTTPException(404, "unknown source")
    return {"ok": True}


@app.get("/api/today")
@documented(response=household_shapes.MonthVerdict)
def today(user: dict = Depends(current_user)):
    """The verdict — the product's core loop, straight from the engine."""
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        from .. import localtime
        st = budget.month_status(
            conn, localtime.now_local(budget.load_config(conn)).date())
    finally:
        conn.close()
    b = st["buckets"]
    return {
        "verdict": st["verdict"],
        "variance": round(st["variance"], 2),
        "variable_actual": round(st["variable_actual"], 2),
        "variable_expected": round(st["variable_expected"], 2),
        "reasons": st["reasons"],
        "buckets": {k: {"actual": round(v["actual"], 2),
                        "expected": round(v["expected"], 2),
                        "month_budget": round(v["month_budget"], 2)}
                    for k, v in b.items()},
        "days_in_month": st["days_in_month"],
    }


# management API (JSON, SPA-facing) — imported last; its modules take
# current_user from web/session_user.py, never from here
from . import api as _api  # noqa: E402
from . import pages as _pages  # noqa: E402
from . import testing as _testing  # noqa: E402

app.include_router(_api.router)
from . import reporting_api as _rapi  # noqa: E402
app.include_router(_rapi.router)
# the read doors a read-scoped token may reach, /metrics, and the
# owner's webhook management
from . import integrations as _integrations  # noqa: E402
app.include_router(_integrations.router)
# the MCP endpoint over HTTP; 404 on every method until OIKONOME_MCP_ENABLED
from . import mcp as _mcp  # noqa: E402
app.include_router(_mcp.router)
from . import help as _help  # noqa: E402
app.include_router(_help.router)
from . import logos as _logos  # noqa: E402
app.include_router(_logos.router)
app.include_router(_pages.router)
app.include_router(_testing.router)
from . import adminconsole as _adminconsole  # noqa: E402
app.include_router(_adminconsole.router)
# routers an installed add-on registers; none on a plain instance
for _r in ext.routers():
    app.include_router(_r)
from . import plaid_webhook as _plaid_webhook  # noqa: E402
app.include_router(_plaid_webhook.router)
# the mail provider reporting that a message bounced. Every route on it
# 404s unless OIKONOME_EMAIL_WEBHOOK_TOKEN is set, so a self-host install
# with a local relay exposes nothing.
from . import postmark_webhook as _postmark_webhook  # noqa: E402
app.include_router(_postmark_webhook.router)

# feedback packages include the app's recent log lines — start capturing
# them now (in-process ring buffer; container logs aren't reachable)
from . import feedback as _feedback  # noqa: E402

_feedback.install_ring_logger()

# ---- SPA (webapp/dist) at /app — static assets + client-route fallback ----
from pathlib import Path as _Path  # noqa: E402

def _find_spa_dist() -> "_Path | None":
    import os as _os
    cands = [_Path(_os.environ["OIKONOME_SPA_DIST"])] if _os.environ.get(
        "OIKONOME_SPA_DIST") else []
    cands += [_Path(__file__).resolve().parents[3] / "webapp" / "dist",
              _Path.cwd() / "webapp" / "dist"]
    for c in cands:
        if (c / "index.html").exists():
            return c
    return None


# the server-rendered pages' shared JS (static/pages.js) — an unhashed
# filename, so no-cache like the SPA shell: heuristic caching otherwise
# serves week-old code across deploys.

from fastapi.staticfiles import StaticFiles as _StaticFiles  # noqa: E402


class _PageStatic(_StaticFiles):
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        return resp


app.mount("/static", _PageStatic(directory=_Path(__file__).parent / "static"),
          name="pages-static")

_SPA_DIST = _find_spa_dist()
if _SPA_DIST is not None:
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    class _HashedAssets(StaticFiles):
        """Vite content-hashes every filename under assets/ — a given URL's
        bytes can never change, so tell browsers to keep them for a year."""
        def file_response(self, *args, **kwargs):
            resp = super().file_response(*args, **kwargs)
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return resp

    app.mount("/app/assets", _HashedAssets(directory=_SPA_DIST / "assets"),
              name="spa-assets")

    # the shell (index.html + PWA files) is UNhashed — with no
    # Cache-Control, browsers heuristically cache it across deploys and go
    # on loading last week's bundle, which also blunts the service-worker
    # purge (that only runs once a NEW shell loads). no-cache = always
    # revalidate (304 when unchanged via ETag), never serve blind from
    # cache.
    _SHELL_CACHE = "no-cache, must-revalidate"

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        # Browsers (and bookmark managers) fetch /favicon.ico
        # unconditionally, regardless of the <link rel="icon"> — a 404 here
        # leaves bare bookmarks showing a blank globe. Serve the same SVG
        # mark every page already links (/app/icon.svg); SVG favicons are
        # fine under any filename when the type is right.
        return FileResponse(_SPA_DIST / "icon.svg",
                            media_type="image/svg+xml",
                            headers={"Cache-Control": _SHELL_CACHE})

    @app.get("/app{rest:path}")
    def spa(rest: str = ""):
        f = (_SPA_DIST / rest.lstrip("/")) if rest.strip("/") else None
        if f and f.is_file() and _SPA_DIST in f.resolve().parents:
            # theme-boot.js is render-blocking in <head> (it pins the theme
            # before first paint), so no-cache would put a revalidation
            # round trip in front of EVERY paint. Let the browser paint from
            # its copy
            # and revalidate behind the paint; index.html cannot get the
            # same treatment because it names hashed assets a deploy
            # replaces, and a stale shell would 404 its own bundle.
            cc = ("max-age=0, stale-while-revalidate=86400"
                  if f.name == "theme-boot.js" else _SHELL_CACHE)
            return FileResponse(f, headers={"Cache-Control": cc})
        return FileResponse(_SPA_DIST / "index.html",
                            headers={"Cache-Control": _SHELL_CACHE})
