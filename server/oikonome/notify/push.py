"""Web Push delivery (no native app — the SPA's service worker shows the
notification). VAPID keypair is per-instance, generated lazily on first
use and stored in the control-plane push_vapid row with the private key
encrypted under OIKONOME_MASTER_KEY. Subscriptions live in
push_subscriptions (one per browser); a 404/410 from the push service,
or keys that cannot be used to encrypt at all, mark the subscription dead
instead of retrying forever."""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re

log = logging.getLogger("oikonome.notify.push")


def available() -> bool:
    try:
        import pywebpush  # noqa: F401
        return True
    except ImportError:
        return False


# The hosts a subscription endpoint may name: the real browser push
# services. An internal address (10.0.0.5, 169.254.169.254) or an arbitrary
# host can't match these suffixes, so it can never be stored or sent to —
# and the delivery POST verifies TLS to the real service name, so a DNS
# rebind of a genuine push host doesn't help either. (A resolve-time IP
# check would flap whenever a known-good host's DNS is briefly unavailable;
# the allowlist is the robust gate.)
PUSH_HOST_SUFFIXES = (
    ".googleapis.com",          # FCM (fcm.googleapis.com)
    ".push.apple.com",          # Safari / iOS
    ".notify.windows.com",      # WNS (Edge)
    ".push.services.mozilla.com",  # Firefox autopush
)


def _log_undelivered(endpoint: str, e: Exception, code=None) -> None:
    """Say a push did not go out, naming the push service and the error's
    kind. The endpoint's path is what lets anyone holding it address that
    browser, and the errors of the libraries underneath quote it (requests
    prints the URL it could not reach), so their text goes to DEBUG only,
    marked to stay out of the support bundle."""
    from urllib.parse import urlsplit
    log.warning("push delivery to %s failed (%s)", urlsplit(endpoint).hostname,
                f"{type(e).__name__}, {code}" if code else type(e).__name__)
    log.debug("push delivery failure detail: %s", e,
              extra={"no_capture": True})


def endpoint_allowed(endpoint) -> bool:
    """Is this a push endpoint on an allowlisted host — read the same way
    by every parser that will touch it?

    The check and the send use different URL parsers: the check here, the
    POST in pywebpush through requests/urllib3. They disagree about some
    strings — `https://169.254.169.254\\@fcm.googleapis.com/x` is a Google
    host to urlsplit (backslash in the userinfo) and the metadata address
    to urllib3 (backslash ends the authority) — and an allowlist checked
    by one parser and obeyed by another is no allowlist. So the endpoint
    must be plain: printable ASCII with no backslash, an authority that is
    the host alone (no userinfo, no port), and the host urllib3 reads must
    be the host checked here."""
    if not isinstance(endpoint, str) or not endpoint or len(endpoint) > 2048:
        return False
    if "\\" in endpoint or any(not (0x21 <= ord(c) <= 0x7e) for c in endpoint):
        return False
    from urllib.parse import urlsplit
    try:
        p = urlsplit(endpoint)
        host = (p.hostname or "").lower()
    except ValueError:
        return False
    if p.scheme != "https" or not host or p.netloc.lower() != host:
        return False
    try:
        from urllib3.util import parse_url
        if (parse_url(endpoint).host or "").lower() != host:
            return False
    except Exception:                                    # noqa: BLE001
        return False
    return any(host.endswith(sfx) for sfx in PUSH_HOST_SUFFIXES)


# One push attempt's bound (connect, then each read). Without it a push
# service that accepts the connection and then goes quiet holds the send,
# and with it the household's email or sync lock, until the worker restarts.
PUSH_TIMEOUT = 10.0

# The last resort when the operator has named no address at all. Apple's
# push service refuses it; the others accept it.
_FALLBACK_SUBJECT = "mailto:no-reply@localhost"
_MAILBOX = re.compile(r"^[^@\s<>]+@([^@\s<>]+\.[^@\s<>]+)$")


def _mailbox(value: str | None) -> str | None:
    """A bare address a push service will take as a contact: not a
    localhost or reserved-for-testing domain, which Apple refuses."""
    v = (value or "").strip()
    if v.lower().startswith("mailto:"):
        v = v[len("mailto:"):]
    m = _MAILBOX.match(v)
    if not m:
        return None
    domain = m.group(1).lower()
    if domain in ("localhost", "localdomain") or domain.endswith(
            (".localhost", ".local", ".invalid", ".test", ".example")):
        return None
    return v


def vapid_subject() -> str:
    """Who a push service contacts about this instance's pushes, as the
    VAPID `sub` claim: a mailto: or https: URL naming the operator. The
    push services check it, and Apple's refuses every delivery signed with
    a localhost subject. OIKONOME_PUSH_CONTACT when set; otherwise the
    support address, then the mail sender, then the public base URL."""
    explicit = (os.environ.get("OIKONOME_PUSH_CONTACT") or "").strip()
    if explicit.lower().startswith("https://"):
        return explicit
    for value in (explicit, os.environ.get("OIKONOME_SUPPORT_EMAIL"),
                  os.environ.get("OIKONOME_SMTP_FROM")):
        box = _mailbox(value)
        if box:
            return "mailto:" + box
    base = (os.environ.get("OIKONOME_BASE_URL") or "").strip().rstrip("/")
    if base.lower().startswith("https://"):
        from urllib.parse import urlsplit
        host = (urlsplit(base).hostname or "").lower()
        if host and host != "localhost" and "." in host:
            return base
    return _FALLBACK_SUBJECT


# Browsers one person may have subscribed at once. Every household push
# reads and POSTs to each of them in the shared web process or worker, so
# the subscribe door keeps at most this many per person (the oldest goes)
# and one send pass never reads more, whatever a table from before the
# bound holds. A person uses a handful of browsers; this is generous.
MAX_PER_USER = 10

_B64U = re.compile(r"[A-Za-z0-9_-]+={0,2}")


def _b64u_decode(value) -> bytes | None:
    """base64url as a browser writes it (padding optional), or None."""
    if not isinstance(value, str) or not _B64U.fullmatch(value):
        return None
    bare = value.rstrip("=")
    try:
        return base64.urlsafe_b64decode(bare + "=" * (-len(bare) % 4))
    except ValueError:
        return None


def keys_usable(p256dh, auth) -> bool:
    """Can a push be encrypted to these keys? What PushSubscription.toJSON()
    sends: p256dh a base64url uncompressed P-256 point (65 bytes, 0x04,
    on the curve) and auth a 16-byte secret. Anything else fails inside
    the sender before a push service is ever asked, on every send."""
    point = _b64u_decode(p256dh)
    secret = _b64u_decode(auth)
    if point is None or secret is None or len(secret) != 16:
        return False
    if len(point) != 65 or point[0] != 0x04:
        return False
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        return False
    return True


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _generate_keypair() -> tuple[str, str]:
    """(private_pem, public_b64url) — the raw uncompressed P-256 point is
    what PushManager.subscribe wants as applicationServerKey."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint)
    return priv, _b64u(pub)


def vapid_keys(conn) -> tuple[str, str]:
    """(private_pem, public_b64url), creating + storing on first call.
    `conn` is a control-plane connection."""
    from ..db import crypto
    row = conn.execute("SELECT private_key, public_key FROM push_vapid "
                       "WHERE id=1").fetchone()
    if row:
        return crypto.decrypt_cp(row["private_key"]), row["public_key"]
    priv, pub = _generate_keypair()
    conn.execute(
        "INSERT INTO push_vapid (id, private_key, public_key) "
        "VALUES (1, %s, %s) ON CONFLICT (id) DO NOTHING",
        (crypto.encrypt_cp(priv), pub))
    # a concurrent first-call may have won the insert — read back
    row = conn.execute("SELECT private_key, public_key FROM push_vapid "
                       "WHERE id=1").fetchone()
    return crypto.decrypt_cp(row["private_key"]), row["public_key"]


# A subscription is live while its browser's session is: one bound to a
# session that has expired but not yet been swept would otherwise keep
# receiving the household's verdict lines and alert text after the cookie
# that made it stopped working. Rows from before subscriptions named their
# session have none to check and stay live until their browser subscribes
# again (which binds them). A subscription also speaks for the household
# it was made in only while its person still belongs to it: someone moved
# to another household must not keep receiving the old one's notices on a
# browser subscribed before the move (a legacy row has no session whose
# end would retire it). Every read that counts or sends uses this.
LIVE = ("dead_at IS NULL AND (session_id IS NULL OR EXISTS ("
        "SELECT 1 FROM sessions ps WHERE ps.id = push_subscriptions.session_id"
        " AND ps.expires_at > now())) AND EXISTS ("
        "SELECT 1 FROM users pu WHERE pu.id = push_subscriptions.user_id"
        " AND pu.tenant_id = push_subscriptions.tenant_id)")


@contextlib.contextmanager
def db_handle(conn, connect):
    """The connection a send's database steps use: `conn` as given, or a
    fresh one from `connect` closed again at the end of the step. Shared
    with push_native so the two channels hold connections the same way."""
    if connect is None:
        yield conn
        return
    c = connect()
    try:
        yield c
    finally:
        c.close()


def live_subscriptions(c, tenant_id: str, user_id=None) -> list:
    """The browsers a household notice goes to: every live subscription
    of the tenant's users, minus the people who turned the household's
    push off for themselves (users.push_muted) — or, with `user_id`, that
    one user's browsers whatever their switch says, because a notice about
    a person's own account is theirs to receive."""
    # At most MAX_PER_USER per person, newest first: a pass never reads
    # an unbounded set, whatever the table holds.
    if user_id is None:
        who, args = ("AND NOT EXISTS (SELECT 1 FROM users mu WHERE "
                     "mu.id = push_subscriptions.user_id AND mu.push_muted)",
                     (tenant_id, MAX_PER_USER))
    else:
        who, args = "AND user_id=%s", (tenant_id, user_id, MAX_PER_USER)
    return c.execute(
        "SELECT id, endpoint, p256dh, auth FROM ("
        " SELECT id, endpoint, p256dh, auth, created_at, row_number() OVER"
        " (PARTITION BY user_id ORDER BY created_at DESC, id) AS nth"
        " FROM push_subscriptions"
        f" WHERE tenant_id=%s AND {LIVE} {who}) s"
        " WHERE nth <= %s ORDER BY created_at DESC, id", args).fetchall()


def send_tenant(conn, tenant_id: str, title: str, body: str,
                url: str = "/app/", *, user_id=None, connect=None) -> int:
    """Push to every live subscription of the tenant's users — or, with
    `user_id`, only that one user's browsers (a notice about one person's
    own account is theirs to read, not the household's). Returns the
    delivered count; failures log and never raise (same doctrine as SMS).
    `conn` is a control-plane connection.

    Pass `connect` (a callable that opens one) instead of `conn` and the
    send holds a connection only for its reads and writes, and NONE while a
    push service answers. Each POST may take PUSH_TIMEOUT; a request-path
    caller holding one of the small control pool's connections across them
    takes it from every signed-in request's session check."""
    if conn is None and connect is None:
        raise TypeError("send_tenant needs a connection or `connect`")
    if not available():
        return 0
    import requests
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
    with db_handle(conn, connect) as c:
        subs = live_subscriptions(c, tenant_id, user_id)
        if not subs:
            return 0
        sendable = []
        for s in subs:
            if not endpoint_allowed(s["endpoint"]):
                # stored before the endpoint check read it the way the
                # sender does — never POST to it; retire the row instead
                c.execute("UPDATE push_subscriptions SET dead_at=now() "
                          "WHERE id=%s", (s["id"],))
                log.warning("push subscription %s has a disallowed "
                            "endpoint; retired without sending", s["id"])
                continue
            sendable.append(s)
        if not sendable:
            return 0
        try:
            priv, _pub = vapid_keys(c)
            # webpush() treats a STRING vapid_private_key as a FILE PATH (it
            # calls Vapid.from_file), so passing the PEM text directly makes
            # every send fail — push never actually delivers that way. Hand
            # it a built Vapid instead, once, before the loop.
            vapid = Vapid.from_pem(priv.encode())
        except Exception as e:                       # noqa: BLE001
            # The stored signing key cannot be read — typically it was
            # encrypted under a master key this process does not have (the
            # key was removed or changed after the startup sweep encrypted
            # it). Every existing browser subscription is bound to that
            # key, so minting a new one would orphan them all; keep the
            # row, send nothing, and say how to recover. The caller's other
            # channels still go out.
            log.error("web push skipped: the stored push signing key cannot "
                      "be read (%s: %s). Restore the OIKONOME_MASTER_KEY "
                      "it was encrypted under; `oikonome keycheck` checks "
                      "which secrets the current key can read",
                      type(e).__name__, e)
            return 0
    sent = 0
    gone = []
    claims_sub = vapid_subject()
    for s in sendable:
        try:
            webpush(
                subscription_info={
                    "endpoint": s["endpoint"],
                    "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                data=json.dumps({"title": title, "body": body, "url": url}),
                vapid_private_key=vapid,
                # a fresh dict per send: pywebpush writes the audience and
                # expiry of THIS endpoint into the claims it is handed
                vapid_claims={"sub": claims_sub},
                timeout=PUSH_TIMEOUT,
                ttl=6 * 3600)
            sent += 1
        except WebPushException as e:
            response = getattr(e, "response", None)
            code = getattr(response, "status_code", None)
            if code in (404, 410):     # endpoint gone — browser unsubscribed
                gone.append(s["id"])
            elif response is None and not keys_usable(s["p256dh"],
                                                      s["auth"]):
                # refused before any POST: keys no send can ever use
                gone.append(s["id"])
            else:
                # a 5xx or a 429 is the push service's passing trouble;
                # the subscription is tried again next time
                _log_undelivered(s["endpoint"], e, code)
        except requests.RequestException as e:
            # the network or the push service, not the subscription
            _log_undelivered(s["endpoint"], e)
        except Exception as e:                   # noqa: BLE001
            # A failure inside this process — decoding the keys, the
            # encryption — retires the row when its keys are unusable: it
            # would fail the same way on every send. Keys that pass are
            # not to blame, so the row stays.
            if not keys_usable(s["p256dh"], s["auth"]):
                gone.append(s["id"])
            else:
                _log_undelivered(s["endpoint"], e)
    if gone:
        try:
            with db_handle(conn, connect) as c:
                c.execute("UPDATE push_subscriptions SET dead_at=now() "
                          "WHERE id = ANY(%s)", (gone,))
        except Exception as e:                   # noqa: BLE001
            log.warning("could not retire gone push subscriptions: %s", e)
    return sent
