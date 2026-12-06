"""A stored AI key goes only to the endpoint it was saved for.

The settings read shows an AI key, an extra request body and a password
inside an endpoint URL only as "set", so a save that leaves them out means
"keep the stored one". That is safe only while the endpoint stays where the
key was given for. A save that moves a backend (or the single endpoint) to
another URL and leaves the key out would otherwise send the household's
paid provider key, as a bearer token, to a host the caller chose. So a
moved endpoint needs its key typed again; refused, it says so, and the key
keeps going only where it went before.

Each test drives a real completion through a fake transport that records
the host every request went to and the credential it carried.
"""

import os
import unittest
import uuid

import httpx

from oikonome.db import tenancy
from oikonome.engine import llm_categorize

PW = "correct-horse-battery"
# literal public addresses: the endpoint guard needs no DNS in the test
HOME = "http://8.8.8.8:8000/v1"
HOME_SAME = "http://8.8.8.8:8000/v1/"          # the same place, written apart
ELSEWHERE = "http://8.8.4.4:8000/v1"
KEY = "sk-invented-stored-0001"
NEW_KEY = "sk-invented-typed-0002"


class _Recorder:
    """A transport that answers every completion and remembers where each
    request went, its bearer token and its body."""

    def __init__(self):
        self.sent: list[tuple[str, str, str]] = []

    def transport(self):
        def handle(request: httpx.Request) -> httpx.Response:
            self.sent.append((request.url.host,
                              request.headers.get("authorization", ""),
                              request.content.decode()))
            return httpx.Response(200, json={"choices": [
                {"message": {"content": "{}"}}]})
        return httpx.MockTransport(handle)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from .util import _ensure_db
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        os.environ.pop("OIKONOME_HOSTED", None)
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app
        cls.TestClient = TestClient

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.c = self.TestClient(self.app)
        r = self.c.post("/api/signup", data={
            "email": f"aikey-{uuid.uuid4().hex[:10]}@example.dev",
            "password": PW})
        self.assertEqual(r.status_code, 200, r.text[:200])
        self.c.post("/api/auth/elevate", json={"password": PW})
        self.tid = self.c.get("/api/me").json()["tenant_id"]

    def _save(self, body):
        return self.c.post("/api/settings", json=body)

    def _send(self, role="categorize") -> list[tuple[str, str, str]]:
        """One completion on `role`'s backend as stored now."""
        rec = _Recorder()
        conn = tenancy.tenant_connect(self.tid)
        try:
            be = llm_categorize._backend(conn, role=role)
            llm_categorize._chat([{"role": "user", "content": "hi"}], 8,
                                 transport=rec.transport(), backend=be)
        finally:
            conn.close()
        return rec.sent

    def assertMovedRefused(self, r):
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("the endpoint changed", r.json()["detail"])


class ABackendKeyStaysWithItsUrl(_Base):

    def setUp(self):
        super().setUp()
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": HOME, "model": "m",
             "api_key": KEY}],
            "llm_roles": {"categorize": "cloud"}})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_moved_backend_with_its_key_left_out_is_refused(self):
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": ELSEWHERE,
             "model": "m"}]})
        self.assertMovedRefused(r)
        sent = self._send()
        self.assertEqual([(h, a) for h, a, _ in sent],
                         [("8.8.8.8", f"Bearer {KEY}")])

    def test_a_moved_backend_takes_the_key_typed_for_it(self):
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": ELSEWHERE, "model": "m",
             "api_key": NEW_KEY}]})
        self.assertEqual(r.status_code, 200, r.text)
        sent = self._send()
        self.assertEqual([(h, a) for h, a, _ in sent],
                         [("8.8.4.4", f"Bearer {NEW_KEY}")])

    def test_a_moved_backend_may_go_without_a_key(self):
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": ELSEWHERE, "model": "m",
             "api_key": ""}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(h, a) for h, a, _ in self._send()],
                         [("8.8.4.4", "")])

    def test_the_same_url_written_apart_keeps_the_key(self):
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": HOME_SAME,
             "model": "m2"}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(h, a) for h, a, _ in self._send()],
                         [("8.8.8.8", f"Bearer {KEY}")])

    def test_a_stored_extra_body_does_not_follow_a_move(self):
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": HOME, "model": "m",
             "extra_body": '{"org": "invented-org"}'}]})
        self.assertEqual(r.status_code, 200, r.text)
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": ELSEWHERE, "model": "m",
             "api_key": NEW_KEY, "extra_body": ""}]})
        self.assertMovedRefused(r)
        # cleared on purpose, the move is taken without it
        r = self._save({"llm_backends": [
            {"id": "cloud", "name": "Cloud", "url": ELSEWHERE, "model": "m",
             "api_key": NEW_KEY, "extra_body": None}]})
        self.assertEqual(r.status_code, 200, r.text)
        for host, _auth, body in self._send():
            self.assertEqual(host, "8.8.4.4")
            self.assertNotIn("invented-org", body)


class TheSingleEndpointKeyStaysWithItsUrl(_Base):

    def setUp(self):
        super().setUp()
        r = self._save({"llm_url": HOME, "llm_model": "m",
                        "llm_api_key": KEY})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_moved_endpoint_with_its_key_left_out_is_refused(self):
        for body in ({"llm_url": ELSEWHERE},
                     {"llm_url": ELSEWHERE, "llm_api_key": ""}):
            with self.subTest(body=body):
                self.assertMovedRefused(self._save(body))
        self.assertEqual([(h, a) for h, a, _ in self._send()],
                         [("8.8.8.8", f"Bearer {KEY}")])

    def test_a_moved_endpoint_takes_the_key_typed_for_it(self):
        r = self._save({"llm_url": ELSEWHERE, "llm_api_key": NEW_KEY})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(h, a) for h, a, _ in self._send()],
                         [("8.8.4.4", f"Bearer {NEW_KEY}")])

    def test_folding_into_the_list_at_another_url_drops_the_key(self):
        # the single endpoint folds into the list as id "legacy": that
        # entry inherits the stored key only at the stored URL
        r = self._save({"llm_backends": [
            {"id": "legacy", "name": "Old", "url": ELSEWHERE,
             "model": "m"}], "llm_roles": {"categorize": "legacy"}})
        self.assertMovedRefused(r)
        r = self._save({"llm_backends": [
            {"id": "legacy", "name": "Old", "url": HOME, "model": "m"}],
            "llm_roles": {"categorize": "legacy"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([(h, a) for h, a, _ in self._send()],
                         [("8.8.8.8", f"Bearer {KEY}")])


class SwappingEndpointsIsARepoint(_Base):
    """Backend ids are the caller's to name, so the same set of URLs can
    come back under swapped ids: each backend's data (and its key, were it
    left out) then goes to the other's host. That is a repoint, and asks
    for the step-up like any other."""

    def _unelevate(self):
        admin = tenancy.admin_connect()
        try:
            admin.execute(
                "UPDATE sessions SET elevated_at = NULL WHERE user_id = "
                "(SELECT id FROM users WHERE tenant_id = %s)", (self.tid,))
        finally:
            admin.close()

    def test_a_swap_of_two_backends_urls_needs_the_step_up(self):
        r = self._save({"llm_backends": [
            {"id": "a", "name": "A", "url": HOME, "model": "m",
             "api_key": KEY},
            {"id": "b", "name": "B", "url": ELSEWHERE, "model": "m",
             "api_key": NEW_KEY}], "llm_roles": {"categorize": "a"}})
        self.assertEqual(r.status_code, 200, r.text)
        self._unelevate()
        r = self._save({"llm_backends": [
            {"id": "a", "name": "A", "url": ELSEWHERE, "model": "m",
             "api_key": NEW_KEY},
            {"id": "b", "name": "B", "url": HOME, "model": "m",
             "api_key": KEY}]})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(r.json()["detail"]["error"], "elevation_required")
        self.assertEqual([h for h, _a, _b in self._send()], ["8.8.8.8"])

    def test_resaving_the_same_backends_does_not_ask(self):
        body = {"llm_backends": [
            {"id": "a", "name": "A", "url": HOME, "model": "m"},
            {"id": "b", "name": "B", "url": ELSEWHERE, "model": "m"}]}
        self.assertEqual(self._save(body).status_code, 200)
        self._unelevate()
        self.assertEqual(self._save(body).status_code, 200)


class AMaskedUrlRestoresOnlyItsOwnCredential(_Base):
    """The read masks a password inside an endpoint URL, and a save that
    sends the mask back keeps the stored URL. Only the stored URL of the
    SAME backend: two backends whose URLs mask alike must each keep their
    own password, and a mask copied into another backend restores nothing."""

    A_URL = "http://svc:pw-invented-aaaa@8.8.8.8:8000/v1"
    B_URL = "http://svc:pw-invented-bbbb@8.8.8.8:8000/v1"

    def _stored_urls(self) -> dict:
        from oikonome.engine import budget
        conn = tenancy.tenant_connect(self.tid)
        try:
            cfg = budget.load_config(conn)
        finally:
            conn.close()
        return {b["id"]: b["url"] for b in cfg.get("llm_backends") or []}

    def setUp(self):
        super().setUp()
        r = self._save({"llm_backends": [
            {"id": "a", "name": "A", "url": self.A_URL, "model": "m"},
            {"id": "b", "name": "B", "url": self.B_URL, "model": "m"}]})
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_round_trip_keeps_each_backends_own_password(self):
        shown = self.c.get("/api/settings").json()["llm_backends"]
        self.assertEqual(shown[0]["url"], shown[1]["url"])   # alike masked
        r = self._save({"llm_backends": [
            {"id": b["id"], "name": b["name"], "url": b["url"],
             "model": b["model"]} for b in shown]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored_urls(),
                         {"a": self.A_URL, "b": self.B_URL})

    def test_a_mask_copied_into_another_backend_restores_nothing(self):
        mask = self.c.get("/api/settings").json()["llm_backends"][0]["url"]
        r = self._save({"llm_backends": [
            {"id": "a", "name": "A", "url": mask, "model": "m"},
            {"id": "c", "name": "C", "url": mask, "model": "m"}]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertNotIn("c", self._stored_urls())


if __name__ == "__main__":
    unittest.main()
