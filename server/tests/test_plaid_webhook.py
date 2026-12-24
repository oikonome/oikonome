"""Plaid webhook receiver: JWT verification (real ES256 signatures against
a mocked /webhook_verification_key/get), SYNC_UPDATES_AVAILABLE enqueue,
ITEM status recording, and the link-token webhook-URL wiring."""

import base64
import hashlib
import json
import os
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import \
    decode_dss_signature

from oikonome.sync import base as sync_base
from oikonome.sync import plaid
from oikonome.web import plaid_webhook

from .util import make_db, write_config

KID = "test-kid-1"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class _Signer:
    """A stand-in for Plaid's signing side: P-256 key, JWK, JOSE JWTs."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())

    def jwk(self, expired_at=None) -> dict:
        nums = self.key.public_key().public_numbers()
        return {"alg": "ES256", "crv": "P-256", "kty": "EC", "use": "sig",
                "kid": KID, "created_at": int(time.time()) - 1000,
                "expired_at": expired_at,
                "x": _b64url(nums.x.to_bytes(32, "big")),
                "y": _b64url(nums.y.to_bytes(32, "big"))}

    def jwt(self, body: bytes, *, alg="ES256", kid=KID, iat=None,
            sha=None) -> str:
        header = _b64url(json.dumps({"alg": alg, "kid": kid,
                                     "typ": "JWT"}).encode())
        claims = _b64url(json.dumps({
            "iat": int(time.time()) if iat is None else iat,
            "request_body_sha256": sha if sha is not None
            else hashlib.sha256(body).hexdigest()}).encode())
        signing_input = f"{header}.{claims}".encode()
        der = self.key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"{header}.{claims}.{_b64url(sig)}"


def _key_transport(jwk: dict, hits: list | None = None):
    def handler(request):
        if request.url.path == "/webhook_verification_key/get":
            if hits is not None:
                hits.append(json.loads(request.content.decode())["key_id"])
            return httpx.Response(200, text=json.dumps({"key": jwk}))
        return httpx.Response(404, text="{}")
    return httpx.MockTransport(handler)


class WebhookBase(unittest.TestCase):
    ENV = {"OIKONOME_PLAID_CLIENT_ID": "cid",
           "OIKONOME_PLAID_SECRET": "sec",
           "OIKONOME_PLAID_ENV": "sandbox"}

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from oikonome.web.app import app
        cls.http = TestClient(app)

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in self.ENV}
        os.environ.update(self.ENV)
        self.signer = _Signer()
        plaid_webhook._KEY_CACHE.clear()
        plaid_webhook._NEG_CACHE.clear()
        plaid_webhook._TRANSPORT = _key_transport(self.signer.jwk())
        from oikonome.web import security
        security._limiter._hits.clear()

    def tearDown(self):
        plaid_webhook._TRANSPORT = None
        plaid_webhook._KEY_CACHE.clear()
        plaid_webhook._NEG_CACHE.clear()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def post(self, body: bytes, jwt: str | None = None):
        headers = {}
        if jwt is not None:
            headers["Plaid-Verification"] = jwt
        return self.http.post("/api/plaid/webhook", content=body,
                              headers=headers)


class VerificationTests(WebhookBase):
    BODY = json.dumps({"webhook_type": "TRANSACTIONS",
                       "webhook_code": "SYNC_UPDATES_AVAILABLE",
                       "item_id": "no-such-item"}).encode()

    def test_valid_signature_accepted(self):
        r = self.post(self.BODY, self.signer.jwt(self.BODY))
        self.assertEqual(r.status_code, 200)

    def test_missing_header_401(self):
        self.assertEqual(self.post(self.BODY).status_code, 401)

    def test_forged_key_401(self):
        """JWT signed by a DIFFERENT key than the one Plaid serves."""
        forger = _Signer()
        r = self.post(self.BODY, forger.jwt(self.BODY))
        self.assertEqual(r.status_code, 401)

    def test_alg_confusion_401(self):
        r = self.post(self.BODY, self.signer.jwt(self.BODY, alg="HS256"))
        self.assertEqual(r.status_code, 401)
        r = self.post(self.BODY, self.signer.jwt(self.BODY, alg="none"))
        self.assertEqual(r.status_code, 401)

    def test_stale_iat_401(self):
        r = self.post(self.BODY, self.signer.jwt(
            self.BODY, iat=int(time.time()) - 600))
        self.assertEqual(r.status_code, 401)

    def test_tampered_body_401(self):
        """Signature valid for the ORIGINAL body; a different body must
        fail the request_body_sha256 claim check."""
        jwt = self.signer.jwt(self.BODY)
        tampered = self.BODY.replace(b"no-such-item", b"another-item")
        self.assertEqual(self.post(tampered, jwt).status_code, 401)

    def test_expired_key_401(self):
        plaid_webhook._TRANSPORT = _key_transport(
            self.signer.jwk(expired_at=int(time.time()) - 10))
        r = self.post(self.BODY, self.signer.jwt(self.BODY))
        self.assertEqual(r.status_code, 401)

    def test_key_cached_across_requests(self):
        hits: list = []
        plaid_webhook._TRANSPORT = _key_transport(self.signer.jwk(), hits)
        self.post(self.BODY, self.signer.jwt(self.BODY))
        self.post(self.BODY, self.signer.jwt(self.BODY))
        self.assertEqual(hits, [KID])            # one fetch, then cache

    def _key_answers(self, *answers):
        """Plaid answers each key fetch with the next of `answers` (the
        last one repeats); None is a failed fetch."""
        self.left = list(answers)

        def handler(request):
            jwk = self.left.pop(0) if len(self.left) > 1 else self.left[0]
            if jwk is None:
                return httpx.Response(500, text="{}")
            return httpx.Response(200, text=json.dumps({"key": jwk}))
        plaid_webhook._TRANSPORT = httpx.MockTransport(handler)

    def _later(self, hours):
        """The webhook module's elapsed-time clock, hours on; the wall
        clock the token's freshness is judged by stays where it is."""
        at = time.monotonic() + hours * 3600
        return mock.patch.object(plaid_webhook, "time", SimpleNamespace(
            time=time.time, monotonic=lambda: at))

    def _signed(self):
        return self.post(self.BODY, self.signer.jwt(self.BODY)).status_code

    def test_a_key_plaid_retires_after_its_first_use_stops_being_trusted(
            self):
        """Plaid says a key expired only when asked for it again, so a key
        in the cache has to be asked about again."""
        self._key_answers(self.signer.jwk(),
                          self.signer.jwk(expired_at=int(time.time())))
        self.assertEqual(self._signed(), 200)
        with self._later(2):
            self.assertEqual(self._signed(), 401)

    def test_a_failed_recheck_keeps_the_key_only_for_a_while(self):
        self._key_answers(self.signer.jwk(), None)
        self.assertEqual(self._signed(), 200)
        with self._later(2):
            self.assertEqual(self._signed(), 200)
            self.assertEqual(self._signed(), 200, "between two tries too")
        with self._later(24):
            self.assertEqual(self._signed(), 401)

    def test_unknown_kid_negative_cached_no_refetch(self):
        """An attacker spraying novel `kid`s must not turn each request
        into a fresh outbound fetch to Plaid. The first unknown kid fetches
        once (and fails 401); the second is absorbed by the negative cache."""
        hits: list = []

        def handler(request):
            if request.url.path == "/webhook_verification_key/get":
                kid = json.loads(request.content.decode())["key_id"]
                hits.append(kid)
                jwk = self.signer.jwk() if kid == KID else None
                return httpx.Response(200, text=json.dumps({"key": jwk}))
            return httpx.Response(404, text="{}")
        plaid_webhook._TRANSPORT = httpx.MockTransport(handler)
        bogus = self.signer.jwt(self.BODY, kid="bogus-kid-xyz")
        self.assertEqual(self.post(self.BODY, bogus).status_code, 401)
        self.assertEqual(self.post(self.BODY, bogus).status_code, 401)
        self.assertEqual(hits, ["bogus-kid-xyz"])   # one fetch, then negative

    def test_negative_cache_expires(self):
        """The negative cache is short — a kid that becomes resolvable is
        picked up once the TTL passes (no permanent poisoning)."""
        hits: list = []
        plaid_webhook._TRANSPORT = _key_transport(self.signer.jwk(), hits)
        # seed a stale negative entry for KID
        plaid_webhook._NEG_CACHE[KID] = time.monotonic() - 1
        r = self.post(self.BODY, self.signer.jwt(self.BODY))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(hits, [KID])                # expired neg → refetched

    def test_verify_is_async(self):
        import inspect
        self.assertTrue(inspect.iscoroutinefunction(plaid_webhook.verify))

    def test_no_platform_creds_401(self):
        os.environ.pop("OIKONOME_PLAID_CLIENT_ID")
        r = self.post(self.BODY, self.signer.jwt(self.BODY))
        self.assertEqual(r.status_code, 401)

    def test_oversized_body_413(self):
        r = self.post(b"x" * (plaid_webhook._MAX_BODY + 1))
        self.assertEqual(r.status_code, 413)


class MalformedTokenShapesTests(WebhookBase):
    """The webhook is unauthenticated, so every shape a token can take is
    attacker-chosen. Each one that is not a well-formed Plaid JWT is a
    clean 401 through the refusal path (which is what records it), never
    an unhandled error: JSON that decodes to an array or a number where an
    object belongs, a key id that is not a string, claims that are not an
    object. A verified body that is not an event object is a 400."""

    BODY = VerificationTests.BODY

    def _signed(self, header, claims) -> str:
        h = _b64url(json.dumps(header).encode())
        c = _b64url(json.dumps(claims).encode())
        der = self.signer.key.sign(f"{h}.{c}".encode(),
                                   ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return f"{h}.{c}.{_b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"

    def _claims(self, body=None):
        return {"iat": int(time.time()),
                "request_body_sha256": hashlib.sha256(
                    self.BODY if body is None else body).hexdigest()}

    def test_a_header_that_is_not_an_object_is_refused(self):
        for hdr in ([], [1, 2], 7, "ES256", None, True):
            with self.subTest(hdr=hdr), \
                    mock.patch.object(plaid_webhook, "_refuse",
                                      wraps=plaid_webhook._refuse) as refuse:
                r = self.post(self.BODY, self._signed(hdr, self._claims()))
                self.assertEqual(r.status_code, 401)
                refuse.assert_called_once()

    def test_a_kid_that_is_not_a_string_is_refused(self):
        for kid in ([1], {"a": 1}, 5, True, "k" * 1000):
            with self.subTest(kid=kid):
                r = self.post(self.BODY, self._signed(
                    {"alg": "ES256", "kid": kid}, self._claims()))
                self.assertEqual(r.status_code, 401)

    def test_claims_that_are_not_an_object_are_refused(self):
        for claims in ([], [1], 3, "x", None):
            with self.subTest(claims=claims):
                r = self.post(self.BODY, self._signed(
                    {"alg": "ES256", "kid": KID}, claims))
                self.assertEqual(r.status_code, 401)

    def test_a_verified_body_that_is_not_an_event_is_a_bad_request(self):
        for body in (b"[]", b"7", b'"x"', b"null"):
            with self.subTest(body=body):
                r = self.post(body, self._signed(
                    {"alg": "ES256", "kid": KID}, self._claims(body)))
                self.assertEqual(r.status_code, 400)

    def test_an_event_with_odd_field_shapes_is_acknowledged(self):
        body = json.dumps({"webhook_type": "ITEM", "webhook_code": "ERROR",
                           "item_id": ["x"], "error": ["no"]}).encode()
        r = self.post(body, self._signed({"alg": "ES256", "kid": KID},
                                         self._claims(body)))
        self.assertEqual(r.status_code, 200)


class EventTests(WebhookBase):
    def setUp(self):
        super().setUp()
        self.conn = make_db()
        self.tenant_id = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        # item ids are globally unique at Plaid; the shared test DB keeps
        # rows from past runs, so a fixed id would resolve to an old tenant
        self.item_id = f"pl-wh-{uuid.uuid4().hex[:10]}"
        sync_base.upsert_item(self.conn, self.item_id, "plaid", "Demo Bank",
                              "access-tok")

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def _post_event(self, event: dict):
        body = json.dumps(event).encode()
        return self.post(body, self.signer.jwt(body))

    def test_sync_updates_available_enqueues_scoped_sync(self):
        calls = []

        async def fake_enqueue(tenant_id, item_id):
            calls.append((tenant_id, item_id))
            return True
        with mock.patch.object(plaid_webhook, "_enqueue_sync", fake_enqueue):
            r = self._post_event({"webhook_type": "TRANSACTIONS",
                                  "webhook_code": "SYNC_UPDATES_AVAILABLE",
                                  "item_id": self.item_id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["disposition"], "sync-enqueued")
        self.assertEqual(calls, [(self.tenant_id, self.item_id)])

    def test_unknown_item_is_acknowledged_not_synced(self):
        calls = []

        async def fake_enqueue(tenant_id, item_id):
            calls.append((tenant_id, item_id))
            return True
        with mock.patch.object(plaid_webhook, "_enqueue_sync", fake_enqueue):
            r = self._post_event({"webhook_type": "TRANSACTIONS",
                                  "webhook_code": "SYNC_UPDATES_AVAILABLE",
                                  "item_id": "never-linked"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["disposition"], "unknown-item")
        self.assertEqual(calls, [])

    def _webhook_status(self):
        return self.conn.execute(
            "SELECT webhook_status, webhook_status_at FROM items "
            "WHERE id=%s", (self.item_id,)).fetchone()

    def test_item_error_recorded(self):
        r = self._post_event({
            "webhook_type": "ITEM", "webhook_code": "ERROR",
            "item_id": self.item_id,
            "error": {"error_type": "ITEM_ERROR",
                      "error_code": "ITEM_LOGIN_REQUIRED"}})
        self.assertEqual(r.json()["disposition"], "status-recorded")
        row = self._webhook_status()
        self.assertEqual(row["webhook_status"], "error:ITEM_LOGIN_REQUIRED")
        self.assertIsNotNone(row["webhook_status_at"])

    def test_pending_expiration_and_revoked_recorded(self):
        self._post_event({"webhook_type": "ITEM",
                          "webhook_code": "PENDING_EXPIRATION",
                          "item_id": self.item_id})
        self.assertEqual(self._webhook_status()["webhook_status"],
                         "pending_expiration")
        self._post_event({"webhook_type": "ITEM",
                          "webhook_code": "USER_PERMISSION_REVOKED",
                          "item_id": self.item_id})
        self.assertEqual(self._webhook_status()["webhook_status"], "revoked")

    def test_new_accounts_available_is_recorded(self):
        """The bank saying this household opened an account it has not
        shared. Ignoring it is why a newly-opened account would simply
        never appear, with nothing on screen suggesting we knew."""
        r = self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "NEW_ACCOUNTS_AVAILABLE",
                              "item_id": self.item_id})
        self.assertEqual(r.json()["disposition"], "status-recorded")
        self.assertEqual(self._webhook_status()["webhook_status"],
                         "new_accounts")

    def _restored_shell(self):
        """Another household holding a restored copy of this item: same
        Plaid item id, no token, status 'restored'."""
        other = make_db()
        sync_base.upsert_item(other, self.item_id, "plaid", "Demo Bank", None)
        other.execute("UPDATE items SET status='restored' WHERE id=%s",
                      (self.item_id,))
        return other

    def test_an_item_event_touches_only_the_live_households_row(self):
        """A restore copies a Plaid item id into another household. The
        webhook runs without RLS, so an event about the live connection
        must not stamp — or, on LOGIN_REPAIRED, reset to 'ok' — the copy."""
        other = self._restored_shell()
        try:
            self._post_event({
                "webhook_type": "ITEM", "webhook_code": "ERROR",
                "item_id": self.item_id,
                "error": {"error_code": "ITEM_LOGIN_REQUIRED"}})
            self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "LOGIN_REPAIRED",
                              "item_id": self.item_id})
            shell = other.execute(
                "SELECT status, webhook_status FROM items WHERE id=%s",
                (self.item_id,)).fetchone()
            self.assertEqual(shell["status"], "restored")
            self.assertIsNone(shell["webhook_status"])
        finally:
            other.close()

    def test_a_sync_event_is_queued_for_the_live_household(self):
        other = self._restored_shell()
        calls = []

        async def fake_enqueue(tenant_id, item_id):
            calls.append((tenant_id, item_id))
            return True
        try:
            with mock.patch.object(plaid_webhook, "_enqueue_sync",
                                   fake_enqueue):
                self._post_event({"webhook_type": "TRANSACTIONS",
                                  "webhook_code": "SYNC_UPDATES_AVAILABLE",
                                  "item_id": self.item_id})
            self.assertEqual(calls, [(self.tenant_id, self.item_id)])
        finally:
            other.close()

    def test_pending_disconnect_is_recorded(self):
        """PENDING_EXPIRATION's sibling: update mode PREVENTS the
        disconnect, so a warning that only arrives afterwards is no
        warning at all."""
        self._post_event({"webhook_type": "ITEM",
                          "webhook_code": "PENDING_DISCONNECT",
                          "item_id": self.item_id})
        self.assertEqual(self._webhook_status()["webhook_status"],
                         "pending_disconnect")

    def test_login_repaired_stops_the_reauth_prompt(self):
        """An Item can heal without the person doing anything. Plaid says
        so explicitly, and the app must stop demanding a sign-in that is no
        longer needed."""
        self.conn.execute(
            "UPDATE items SET status='error:ITEM_LOGIN_REQUIRED', "
            "webhook_status='error:ITEM_LOGIN_REQUIRED' WHERE id=%s",
            (self.item_id,))
        r = self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "LOGIN_REPAIRED",
                              "item_id": self.item_id})
        self.assertEqual(r.json()["disposition"], "status-cleared")
        row = self.conn.execute(
            "SELECT status, webhook_status FROM items WHERE id=%s",
            (self.item_id,)).fetchone()
        self.assertEqual(row["status"], "ok")
        self.assertIsNone(row["webhook_status"])

    def test_login_repaired_never_revives_a_disconnected_item(self):
        """A late heal must not undo a disconnect that already released
        the connection."""
        self.conn.execute("UPDATE items SET status='archived' WHERE id=%s",
                          (self.item_id,))
        self._post_event({"webhook_type": "ITEM",
                          "webhook_code": "LOGIN_REPAIRED",
                          "item_id": self.item_id})
        self.assertEqual(self.conn.execute(
            "SELECT status FROM items WHERE id=%s",
            (self.item_id,)).fetchone()["status"], "archived")

    def test_archived_item_webhook_not_synced(self):
        # post-disconnect race: a late
        # SYNC_UPDATES_AVAILABLE for a released Item must not enqueue a
        # sync — ITEM_NOT_FOUND would overwrite status='archived'
        self.conn.execute("UPDATE items SET status='archived' WHERE id=%s",
                          (self.item_id,))
        calls = []

        async def fake_enqueue(tenant_id, item_id):
            calls.append((tenant_id, item_id))
            return True
        with mock.patch.object(plaid_webhook, "_enqueue_sync", fake_enqueue):
            r = self._post_event({"webhook_type": "TRANSACTIONS",
                                  "webhook_code": "SYNC_UPDATES_AVAILABLE",
                                  "item_id": self.item_id})
        self.assertEqual(r.json()["disposition"], "unknown-item")
        self.assertEqual(calls, [])

    def test_sync_error_never_clobbers_archived(self):
        # the other half of the race: a sync already past the receiver's
        # filter (or the archive landing mid-sync) must leave 'archived'
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        self.conn.execute("UPDATE items SET status='archived' WHERE id=%s",
                          (self.item_id,))

        def handler(request):
            return httpx.Response(400, text=json.dumps(
                {"error_code": "ITEM_NOT_FOUND", "error_type": "ITEM_ERROR",
                 "error_message": "removed"}))
        with self.assertRaises(plaid.PlaidError):
            plaid.sync(self.conn, self.item_id,
                       transport=httpx.MockTransport(handler))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM items WHERE id=%s",
            (self.item_id,)).fetchone()["status"], "archived")

    def test_enqueued_job_skips_archived_item(self):
        # a sync_item job that was queued BEFORE the disconnect archives
        # the item runs after — the worker body must skip it
        from oikonome.jobs import worker as worker_mod
        self.conn.execute("UPDATE items SET status='archived' WHERE id=%s",
                          (self.item_id,))
        r = worker_mod._sync_item_body(self.tenant_id, self.item_id)
        self.assertEqual(r, {"skipped": "archived"})

    def _clean_sync(self, during=None):
        """One successful plaid.sync; `during` runs while it paginates, the
        way a webhook can land between the sync's start and its end."""
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        page = {"added": [], "modified": [], "removed": [],
                "has_more": False, "next_cursor": "c-1"}

        def handler(request):
            if request.url.path == "/accounts/get":
                return httpx.Response(200, text=json.dumps({"accounts": []}))
            if request.url.path == "/transactions/sync" and during:
                during()
            return httpx.Response(200, text=json.dumps(page))
        plaid.sync(self.conn, self.item_id,
                   transport=httpx.MockTransport(handler))

    def test_clean_sync_clears_an_error_flag(self):
        # a working pull disproves an ITEM ERROR: the connection works
        self._post_event({"webhook_type": "ITEM", "webhook_code": "ERROR",
                          "item_id": self.item_id,
                          "error": {"error_code": "ITEM_LOGIN_REQUIRED"}})
        self.conn.execute("UPDATE items SET webhook_status_at = "
                          "now() - interval '1 minute' WHERE id=%s",
                          (self.item_id,))
        self._clean_sync()
        row = self._webhook_status()
        self.assertIsNone(row["webhook_status"])
        self.assertIsNone(row["webhook_status_at"])

    def test_clean_sync_keeps_warnings_it_cannot_disprove(self):
        # Plaid sends these once. An expiring consent, a pending disconnect
        # and an unshared new account all still sync cleanly, so a clean
        # sync is no evidence any of them resolved — clearing them would
        # hide the re-auth door until the connection actually breaks.
        for code, word in (("PENDING_EXPIRATION", "pending_expiration"),
                           ("PENDING_DISCONNECT", "pending_disconnect"),
                           ("NEW_ACCOUNTS_AVAILABLE", "new_accounts")):
            with self.subTest(code=code):
                self._post_event({"webhook_type": "ITEM",
                                  "webhook_code": code,
                                  "item_id": self.item_id})
                self._clean_sync()
                row = self._webhook_status()
                self.assertEqual(row["webhook_status"], word)
                self.assertIsNotNone(row["webhook_status_at"])

    def test_error_flag_landing_mid_sync_survives_it(self):
        # the sync's success predates the event, so it proves nothing about it
        def webhook():
            self._post_event({"webhook_type": "ITEM", "webhook_code": "ERROR",
                              "item_id": self.item_id,
                              "error": {"error_code": "ITEM_LOGIN_REQUIRED"}})
        self._clean_sync(during=webhook)
        self.assertEqual(self._webhook_status()["webhook_status"],
                         "error:ITEM_LOGIN_REQUIRED")

    # NEW_ACCOUNTS_AVAILABLE is sent once and shares the webhook slot with
    # every other ITEM status, so no later, unrelated webhook may erase it.
    def _new_accounts(self):
        self._post_event({"webhook_type": "ITEM",
                          "webhook_code": "NEW_ACCOUNTS_AVAILABLE",
                          "item_id": self.item_id})

    def _error(self):
        self._post_event({"webhook_type": "ITEM", "webhook_code": "ERROR",
                          "item_id": self.item_id,
                          "error": {"error_code": "ITEM_LOGIN_REQUIRED"}})

    def _row(self):
        return self.conn.execute(
            "SELECT status, webhook_status FROM items WHERE id=%s",
            (self.item_id,)).fetchone()

    def test_an_error_after_new_accounts_keeps_the_offer(self):
        self._new_accounts()
        self._error()
        row = self._row()
        self.assertEqual(row["webhook_status"], "new_accounts")
        # the sign-in problem still shows first, on the status
        self.assertEqual(row["status"], "error:ITEM_LOGIN_REQUIRED")

    def test_new_accounts_after_an_error_keeps_the_error(self):
        self._error()
        self._new_accounts()
        row = self._row()
        self.assertEqual(row["webhook_status"], "new_accounts")
        self.assertEqual(row["status"], "error:ITEM_LOGIN_REQUIRED")

    def test_an_expiry_warning_or_a_heal_keeps_the_offer(self):
        self._new_accounts()
        for code in ("PENDING_EXPIRATION", "PENDING_DISCONNECT",
                     "LOGIN_REPAIRED"):
            self._post_event({"webhook_type": "ITEM", "webhook_code": code,
                              "item_id": self.item_id})
            self.assertEqual(self._row()["webhook_status"], "new_accounts",
                             code)
        self.assertEqual(self._row()["status"], "ok")

    def test_a_clean_sync_clears_the_error_and_keeps_the_offer(self):
        self._new_accounts()
        self._error()
        self.conn.execute("UPDATE items SET webhook_status_at = "
                          "now() - interval '1 minute' WHERE id=%s",
                          (self.item_id,))
        self._clean_sync()
        row = self._row()
        self.assertEqual((row["status"], row["webhook_status"]),
                         ("ok", "new_accounts"))

    def test_an_error_beside_the_offer_landing_mid_sync_survives_it(self):
        self._new_accounts()
        self.conn.execute("UPDATE items SET webhook_status_at = "
                          "now() - interval '1 minute' WHERE id=%s",
                          (self.item_id,))
        self._clean_sync(during=self._error)
        row = self._row()
        self.assertEqual((row["status"], row["webhook_status"]),
                         ("error:ITEM_LOGIN_REQUIRED", "new_accounts"))

    def test_unhandled_codes_acknowledged(self):
        """A code we deliberately do not act on is still a 200 — Plaid
        retries anything else, and a retry storm for an event that needs
        no action is worse than the event. WEBHOOK_UPDATE_ACKNOWLEDGED is
        Plaid's own confirmation that a webhook URL change landed; its
        documented handling is "no action needed". Ignoring a code that
        DOES need action is a different thing entirely — see
        NEW_ACCOUNTS_AVAILABLE, handled above."""
        r = self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "WEBHOOK_UPDATE_ACKNOWLEDGED",
                              "item_id": self.item_id})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["disposition"], "ignored")
        self.assertIsNone(self._webhook_status()["webhook_status"])


class LinkTokenWebhookWiringTests(unittest.TestCase):
    def _create_body(self) -> dict:
        captured: dict = {}

        def handler(request):
            captured.update(json.loads(request.content.decode()))
            return httpx.Response(200, text=json.dumps(
                {"link_token": "lt", "hosted_link_url": "https://h"}))
        client = plaid.Client("cid", "sec", plaid.ENV_URLS["sandbox"],
                              transport=httpx.MockTransport(handler))
        client.create_hosted_link("t-1", client_name="Oikonome")
        return captured

    def test_webhook_url_env_wires_into_link_token(self):
        with mock.patch.dict(os.environ, {
                "OIKONOME_PLAID_WEBHOOK_URL":
                "https://app.example.com/api/plaid/webhook",
                "OIKONOME_PLAID_CLIENT_ID": "cid",
                "OIKONOME_PLAID_SECRET": "sec"}):
            body = self._create_body()
        self.assertEqual(body["webhook"],
                         "https://app.example.com/api/plaid/webhook")

    def test_an_item_on_the_tenants_own_keys_is_not_given_the_webhook(self):
        """The receiver can verify only deliveries signed for the
        instance's own Plaid account. An Item linked under a household's own
        keys would have every delivery refused, so it stays on the poll —
        with no instance keys at all, or with instance keys that are not
        the ones this Item was made with."""
        for platform in ({}, {"OIKONOME_PLAID_CLIENT_ID": "someone-else",
                              "OIKONOME_PLAID_SECRET": "other"}):
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith("OIKONOME_PLAID_")}
            env.update(platform)
            env["OIKONOME_PLAID_WEBHOOK_URL"] = \
                "https://app.example.com/api/plaid/webhook"
            with self.subTest(platform=bool(platform)), \
                    mock.patch.dict(os.environ, env, clear=True):
                self.assertNotIn("webhook", self._create_body())

    def test_no_env_no_webhook_param(self):
        env = {k: v for k, v in os.environ.items()
               if k != "OIKONOME_PLAID_WEBHOOK_URL"}
        with mock.patch.dict(os.environ, env, clear=True):
            body = self._create_body()
        self.assertNotIn("webhook", body)


class DatabaseWorkStaysOffTheLoopTests(WebhookBase):
    """The web server is one event loop: a blocking connect or row lock run
    inline stops every other request for as long as it waits. Each webhook
    branch's database work runs in a worker thread, the admin connection
    bounds its connect, and its row locks wait only so long."""

    @staticmethod
    def _on_loop() -> bool:
        import asyncio
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _post_event(self, event: dict):
        body = json.dumps(event).encode()
        return self.post(body, self.signer.jwt(body))

    def test_every_branch_runs_its_lookups_in_a_thread(self):
        seen = {}

        def record(name, result):
            def fake(*a):
                seen[name] = self._on_loop()
                return result
            return fake

        async def fake_enqueue(*a):
            return True
        with mock.patch.object(plaid_webhook, "_tenant_for_item",
                               record("tenant", "t")), \
                mock.patch.object(plaid_webhook, "_record_item_status",
                                  record("record", True)), \
                mock.patch.object(plaid_webhook, "_clear_item_status",
                                  record("clear", True)), \
                mock.patch.object(plaid_webhook, "_enqueue_sync",
                                  fake_enqueue):
            self._post_event({"webhook_type": "TRANSACTIONS",
                              "webhook_code": "SYNC_UPDATES_AVAILABLE",
                              "item_id": "itm"})
            self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "PENDING_EXPIRATION",
                              "item_id": "itm"})
            self._post_event({"webhook_type": "ITEM",
                              "webhook_code": "LOGIN_REPAIRED",
                              "item_id": "itm"})
        self.assertEqual(seen, {"tenant": False, "record": False,
                                "clear": False})

    def test_webhook_connection_waits_on_row_locks_only_briefly(self):
        make_db().close()
        admin = plaid_webhook._admin()
        try:
            got = admin.execute("SHOW lock_timeout").fetchone()
        finally:
            admin.close()
        self.assertEqual(list(got.values())[0], plaid_webhook._LOCK_TIMEOUT)


class AnEventThatCannotBeQueuedIsDeliveredAgainTests(WebhookBase):
    """Plaid delivers a webhook again only when the answer is not a 200, so
    an event acted on but not queued (Redis down) must answer 503 — a 200
    dropped a new bank's first-sync trigger for good. And the queue is
    reached over one pool kept for the process, not a Redis connection
    opened and closed for every event."""

    def setUp(self):
        super().setUp()
        self.conn = make_db()
        self.tenant_id = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        self.item_id = f"pl-wh-{uuid.uuid4().hex[:10]}"
        sync_base.upsert_item(self.conn, self.item_id, "plaid", "Demo Bank",
                              "access-tok")
        from oikonome.jobs import worker
        worker._ASYNC_POOLS.clear()
        self.addCleanup(worker._ASYNC_POOLS.clear)

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def _post_event(self, event: dict):
        body = json.dumps(event).encode()
        return self.post(body, self.signer.jwt(body))

    def test_a_queue_that_is_down_answers_503(self):
        with mock.patch("arq.create_pool",
                        mock.AsyncMock(side_effect=OSError("down"))), \
                self.assertLogs("oikonome", level="WARNING"):
            r = self._post_event({"webhook_type": "TRANSACTIONS",
                                  "webhook_code": "INITIAL_UPDATE",
                                  "item_id": self.item_id})
        self.assertEqual(r.status_code, 503, r.text)
        self.assertIn("retry-after", {k.lower() for k in r.headers})

    def test_a_link_finish_that_cannot_be_queued_answers_503(self):
        async def down(*a):
            return False
        with mock.patch.object(plaid_webhook, "_enqueue_link_finish", down), \
                mock.patch("oikonome.jobs.plaid_links.tenant_for_link",
                           lambda lt: self.tenant_id):
            r = self._post_event({"webhook_type": "LINK",
                                  "webhook_code": "ITEM_ADD_RESULT",
                                  "link_token": "lt-x"})
        self.assertEqual(r.status_code, 503, r.text)

    def test_events_share_one_pool(self):
        import asyncio

        from oikonome.jobs import worker
        pool = mock.AsyncMock()
        create = mock.AsyncMock(return_value=pool)

        async def two():
            await worker.enqueue_job("sync_item", "t", "i1")
            await worker.enqueue_job("sync_item", "t", "i2")
        with mock.patch("arq.create_pool", create):
            asyncio.run(two())
        self.assertEqual(create.await_count, 1)
        self.assertEqual(pool.enqueue_job.await_count, 2)
        pool.close.assert_not_awaited()

    def test_a_broken_pool_is_rebuilt_by_the_next_event(self):
        import asyncio

        from oikonome.jobs import worker
        bad, good = mock.AsyncMock(), mock.AsyncMock()
        bad.enqueue_job.side_effect = ConnectionError("gone")
        create = mock.AsyncMock(side_effect=[bad, good])

        async def two():
            first = await worker.enqueue_job("sync_item", "t", "i1")
            second = await worker.enqueue_job("sync_item", "t", "i2")
            return first, second
        with mock.patch("arq.create_pool", create), \
                self.assertLogs("oikonome", level="WARNING"):
            self.assertEqual(asyncio.run(two()), (False, True))
        bad.close.assert_awaited()
        good.enqueue_job.assert_awaited_once_with("sync_item", "t", "i2")

    def test_a_late_failure_on_an_old_pool_leaves_the_rebuilt_one_alone(self):
        import asyncio

        from oikonome.jobs import worker
        old, fresh = mock.AsyncMock(), mock.AsyncMock()
        create = mock.AsyncMock(side_effect=[old, fresh])

        async def scenario():
            stuck = asyncio.Event()

            async def old_enqueue(job, *args, **kw):
                if args[1] == "slow":
                    await stuck.wait()
                raise ConnectionError("gone")
            old.enqueue_job.side_effect = old_enqueue
            # B starts on the old pool and is still waiting on it...
            b = asyncio.create_task(
                worker.enqueue_job("sync_item", "t", "slow"))
            await asyncio.sleep(0)
            # ...A fails on it, and the next event rebuilds the pool
            self.assertFalse(await worker.enqueue_job("sync_item", "t", "a"))
            self.assertTrue(await worker.enqueue_job("sync_item", "t", "c"))
            # B's failure arrives late: it must not close the rebuilt pool
            stuck.set()
            self.assertFalse(await b)
            self.assertTrue(await worker.enqueue_job("sync_item", "t", "d"))
        with mock.patch("arq.create_pool", create), \
                self.assertLogs("oikonome", level="WARNING"):
            asyncio.run(scenario())
        old.close.assert_awaited_once()
        fresh.close.assert_not_awaited()
        self.assertEqual(create.await_count, 2)
        self.assertEqual(fresh.enqueue_job.await_count, 2)


if __name__ == "__main__":
    unittest.main()
