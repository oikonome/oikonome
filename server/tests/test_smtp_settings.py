"""Web-configured SMTP: settings round-trip (write-only
password, clear-by-emptying-host), resolve precedence (tenant config
over env), and the test-send endpoint."""

import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.web import report

from .util import _ensure_db, make_db


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_env_fallback_and_config_precedence(self):
        with mock.patch.dict("os.environ",
                             {"OIKONOME_SMTP_HOST": "env.example"}):
            self.assertEqual(report.resolve_smtp(self.conn)["host"],
                             "env.example")
        from oikonome.db import crypto
        from oikonome.engine import budget
        cfg = budget.load_config(self.conn)
        cfg.update({"smtp_host": "cfg.example", "smtp_port": 2525,
                    "smtp_user": "u@cfg.example",
                    "smtp_password": crypto.encrypt(self.conn, "s3cret"),
                    "smtp_from": "money@cfg.example"})
        budget.save_config(self.conn, cfg)
        with mock.patch.dict("os.environ",
                             {"OIKONOME_SMTP_HOST": "env.example"}):
            s = report.resolve_smtp(self.conn)
        self.assertEqual((s["host"], s["port"], s["user"], s["password"],
                          s["sender"], s["configured"]),
                         ("cfg.example", 2525, "u@cfg.example", "s3cret",
                          "money@cfg.example", True))

    def test_unconfigured_everywhere(self):
        with mock.patch.dict("os.environ", {"OIKONOME_SMTP_HOST": ""}):
            self.assertFalse(report.resolve_smtp(self.conn)["configured"])


class SmtpSettingsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web.app import app
        cls.client = TestClient(app)
        cls.client.post("/api/signup", data={
            "email": f"smtp-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        # repointing mail, the AI endpoint or the daily report is a step-up act
        cls.client.post("/api/auth/elevate",
                        json={"password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]

    def setUp(self):
        # every test leaves the household without a relay, passing or
        # not: the mail health probe dials every active household's relay
        # on the shared test database
        self.addCleanup(self.client.post, "/api/settings",
                        json={"smtp_host": ""})

    def test_roundtrip_password_writeonly_and_clear(self):
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_port": "465",
            "smtp_user": "u@test", "smtp_password": "hunter2-hunter2",
            "smtp_from": "money@test"})
        self.assertEqual(r.status_code, 200)
        v = r.json()
        self.assertEqual((v["smtp_host"], v["smtp_port"], v["smtp_from"]),
                         ("smtp.test", 465, "money@test"))
        self.assertTrue(v["smtp_user_set"])
        self.assertTrue(v["smtp_password_set"])
        self.assertNotIn("smtp_password", v)     # write-only
        # stored encrypted, resolves back to plaintext
        conn = tenancy.tenant_connect(self.tid)
        try:
            s = report.resolve_smtp(conn)
        finally:
            conn.close()
        self.assertEqual(s["password"], "hunter2-hunter2")
        # empty password on re-save keeps the stored one
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_password": ""})
        self.assertTrue(r.json()["smtp_password_set"])
        # bad port rejected
        self.assertEqual(self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_port": "no"}).status_code, 400)
        # clearing the host clears the whole group
        r = self.client.post("/api/settings", json={"smtp_host": ""})
        v = r.json()
        self.assertIsNone(v["smtp_host"])
        self.assertFalse(v["smtp_password_set"])

    def _stored_login(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return report.resolve_smtp(conn)["user"]
        finally:
            conn.close()

    def test_the_relay_login_is_write_only_like_the_password(self):
        # some relays take their server token as the login, so the read
        # carries a masked form, and posting that form back changes nothing
        login = "relay-token-0000-invented-9z8y"
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": login,
            "smtp_password": login, "smtp_from": "money@test"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(login, r.text)
        got = self.client.get("/api/settings")
        self.assertNotIn(login, got.text)
        view = got.json()
        self.assertTrue(view["smtp_user_set"])
        # the whole document posted back as read keeps the login
        echo = {k: view[k] for k in ("smtp_host", "smtp_port", "smtp_user",
                                     "smtp_from")}
        # both cards send the switch as shown: on unless stored off
        echo["smtp_starttls"] = view["smtp_starttls"] is not False
        self.assertEqual(self.client.post("/api/settings",
                                          json=echo).status_code, 200)
        self.assertEqual(self._stored_login(), login)
        # a new login replaces it; an empty one clears it
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": "other-login"})
        self.assertEqual(self._stored_login(), "other-login")
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": ""})
        self.assertFalse(r.json()["smtp_user_set"])
        self.client.post("/api/settings", json={"smtp_host": ""})

    def test_a_masked_login_with_nothing_stored_is_refused(self):
        # the relay was cleared (nothing stored), but a form still holds the
        # mask it read before: saving it must not set up a relay with no
        # login and say nothing
        login = "relay-token-1111-invented-7x6w"
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": login,
            "smtp_from": "money@test"})
        mask = self.client.get("/api/settings").json()["smtp_user"]
        r = self.client.post("/api/settings", json={"smtp_host": ""})
        self.assertFalse(r.json()["smtp_user_set"])
        self.assertIn(r.json()["smtp_user"], (None, ""))
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": mask,
            "smtp_password": "pw-invented-2222", "smtp_from": "money@test"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("username", r.json()["detail"])
        self.assertIsNone(self.client.get("/api/settings").json()["smtp_host"])

    def test_a_new_relay_host_never_inherits_the_stored_credentials(self):
        # the stored login and password were given for one relay: pointing
        # the host elsewhere with the masked login and a blank password
        # must not carry them there, in the save or in a test send
        login, pw = "relay-token-3333-invented-5v4u", "pw-invented-4444"
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": login,
            "smtp_password": pw, "smtp_from": "money@test"})
        mask = self.client.get("/api/settings").json()["smtp_user"]
        with mock.patch("smtplib.SMTP") as smtp_cls, \
                mock.patch("smtplib.SMTP_SSL") as ssl_cls:
            for body in (
                    {"smtp_host": "relay.elsewhere.test", "smtp_user": mask,
                     "smtp_password": ""},
                    {"smtp_host": "relay.elsewhere.test"},
                    {"smtp_host": "relay.elsewhere.test",
                     "smtp_user": "new-login", "smtp_password": ""}):
                with self.subTest(body=body):
                    r = self.client.post("/api/settings", json=body)
                    self.assertEqual(r.status_code, 400)
                    self.assertIn("type its username and password again",
                                  r.json()["detail"])
            smtp_cls.assert_not_called()
            ssl_cls.assert_not_called()
        self.assertEqual(self.client.get("/api/settings")
                         .json()["smtp_host"], "smtp.test")
        with mock.patch("oikonome.web.report.send") as send:
            self.client.post("/api/settings/smtp-test")
        for call in send.call_args_list:
            self.assertEqual(call.kwargs["smtp"]["host"], "smtp.test")
        # typed again for the new relay, the move is taken
        r = self.client.post("/api/settings", json={
            "smtp_host": "relay.elsewhere.test", "smtp_user": "new-login",
            "smtp_password": "pw-invented-5555"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._stored_login(), "new-login")
        self.client.post("/api/settings", json={"smtp_host": ""})

    def test_the_same_relay_or_another_encrypted_port_keeps_them(self):
        login = "relay-token-6666-invented-3t2s"
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_port": 587, "smtp_user": login,
            "smtp_password": "pw-invented-7777", "smtp_from": "money@test"})
        mask = self.client.get("/api/settings").json()["smtp_user"]
        # same host, the form echoed back: kept
        r = self.client.post("/api/settings", json={
            "smtp_host": "SMTP.test", "smtp_user": mask, "smtp_password": ""})
        self.assertEqual(r.status_code, 200)
        # a port move that stays encrypted (STARTTLS to implicit TLS) is
        # the same server under the same protection: kept
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_port": 465, "smtp_user": mask})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._stored_login(), login)
        # dropping to a plain connection would send them in the clear
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_port": 25,
            "smtp_starttls": False, "smtp_user": mask})
        self.assertEqual(r.status_code, 400)
        self.client.post("/api/settings", json={"smtp_host": ""})

    def test_typing_after_the_masked_login_is_refused_not_kept(self):
        # the box is seeded with the mask; a person who types on after the
        # dots meant a new login, so the stored one must not stay with
        # "saved"
        login = "relay-token-8888-invented-1r0q"
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": login,
            "smtp_password": "pw-invented-9999", "smtp_from": "money@test"})
        mask = self.client.get("/api/settings").json()["smtp_user"]
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": mask + "me@mail.test"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("clear the box and type the username",
                      r.json()["detail"])
        self.assertEqual(self._stored_login(), login)
        # the mask exactly as read still keeps it
        r = self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_user": mask})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._stored_login(), login)
        self.client.post("/api/settings", json={"smtp_host": ""})

    def test_smtp_test_endpoint(self):
        with mock.patch.dict("os.environ", {"OIKONOME_SMTP_HOST": ""}):
            r = self.client.post("/api/settings/smtp-test")
            self.assertEqual(r.status_code, 400)   # nothing configured
        self.client.post("/api/settings", json={
            "smtp_host": "smtp.test", "smtp_from": "money@test"})
        with mock.patch("oikonome.web.report.send") as send:
            r = self.client.post("/api/settings/smtp-test")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["via"], "smtp.test")
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["smtp"]["host"], "smtp.test")
        # leave the tenant clean for other suites
        self.client.post("/api/settings", json={"smtp_host": ""})


if __name__ == "__main__":
    unittest.main()


class ConnectionSettingsTests(unittest.TestCase):
    """Provider key presence in the settings view, the clear endpoints,
and the tenant llm_extra_body round-trip + backend use."""

    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        from oikonome.web.app import app
        cls.client = TestClient(app)
        cls.client.post("/api/signup", data={
            "email": f"conn-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        # repointing mail, the AI endpoint or the daily report is a step-up act
        cls.client.post("/api/auth/elevate",
                        json={"password": "correct-horse-battery"})
        cls.tid = cls.client.get("/api/me").json()["tenant_id"]

    def test_key_presence_and_clear(self):
        v = self.client.get("/api/settings").json()
        self.assertFalse(v["plaid_secret_set"])
        self.assertFalse(v["mx_api_key_set"])
        with mock.patch("oikonome.sync.mx.validate", return_value=True):
            self.client.post("/api/accounts/mx/keys", json={
                "client_id": "mx-cid", "api_key": "k", "env": "sandbox"})
        v = self.client.get("/api/settings").json()
        self.assertEqual(v["mx_client_id"], "mx-cid")
        self.assertTrue(v["mx_api_key_set"])
        self.assertNotIn("mx_api_key", v)          # write-only
        self.client.delete("/api/accounts/mx/keys")
        v = self.client.get("/api/settings").json()
        self.assertIsNone(v["mx_client_id"])
        self.assertFalse(v["mx_api_key_set"])

    def test_llm_extra_body_roundtrip_and_backend(self):
        r = self.client.post("/api/settings", json={
            "llm_url": "http://llm.test", "llm_model": "m",
            "llm_extra_body": '{"chat_template_kwargs": {"enable_thinking": false}}'})
        self.assertEqual(r.status_code, 200)
        # write-only, like the api_key beside it: presence, never the value
        self.assertEqual(r.json()["llm_extra_body"], "")
        self.assertTrue(r.json()["llm_extra_body_set"])
        # invalid JSON rejected
        self.assertEqual(self.client.post("/api/settings", json={
            "llm_url": "http://llm.test", "llm_model": "m",
            "llm_extra_body": "not json"}).status_code, 400)
        # the backend layer carries it into the request body
        from oikonome.engine import llm_categorize as llm
        conn = tenancy.tenant_connect(self.tid)
        try:
            be = llm._backend(conn)
        finally:
            conn.close()
        self.assertIn("enable_thinking", be["extra_body"])
        # clearing the url drops the whole group
        self.client.post("/api/settings", json={"llm_url": ""})
        v = self.client.get("/api/settings").json()
        self.assertFalse(v["llm_extra_body_set"])
