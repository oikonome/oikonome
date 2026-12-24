"""A browser extension's request carries an Origin the instance does not
own, and the Origin check refuses such a write before any credential is
read. The store-orders push door is the one door an extension pushes to,
so a request there that carries a script token passes the Origin check;
everything else about it is decided as before (the token, its scope, the
rate limit). A cookie never rides through the exemption, no other door has
it, and the instance sends no CORS header, so a web page still cannot use
the door (specs/store-orders-by-order.md, "The Origin rule").
"""
import datetime as dt
import os
import unittest
import uuid

from fastapi.testclient import TestClient

from oikonome.db import tenancy

from .util import _ensure_db, write_config

PW = "correct-horse-battery"
DOOR = "/api/import/amazon"
OTHER_DOOR = "/api/import/costco"
EXTENSION = {"Origin": "chrome-extension://" + "abcdefghijklmnop" * 2}
BLOCKED = {"detail": "cross-origin write blocked"}
DAY = dt.date.today().isoformat()


def _orders(key):
    return {"orders": [{"dedup_key": key, "account": "main", "date": DAY,
                        "amount": -12.5, "order_number": "900-0000001-0000001",
                        "items": [{"title": "Fabrikam desk lamp",
                                   "price": 12.5}]}]}


RECEIPTS = {"receipts": [{"dedup_key": "rc-" + uuid.uuid4().hex[:8],
                          "date": DAY, "amount": -8.0,
                          "receipt_type": "warehouse"}]}


class Base(unittest.TestCase):
    PREFIX = ""

    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app
        cls.owner = TestClient(cls.app, root_path=cls.PREFIX)
        cls.owner.post(cls.PREFIX + "/api/signup", data={
            "email": f"ext-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        cls.tid = cls.owner.get(cls.PREFIX + "/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(cls.tid)
        try:
            write_config(conn)
        finally:
            conn.close()
        cls.push = cls._mint("push")
        cls.read = cls._mint("read")

    @classmethod
    def _mint(cls, scope):
        r = cls.owner.post(cls.PREFIX + "/api/tokens", json={
            "name": "orders-" + scope, "scope": scope, "password": PW})
        assert r.status_code == 200, r.text
        return r.json()["token"]

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()

    def _bare(self):
        return TestClient(self.app, root_path=self.PREFIX)

    def _post(self, client, path, body, auth=None, headers=EXTENSION):
        h = dict(headers)
        if auth is not None:
            h["Authorization"] = auth
        return client.post(self.PREFIX + path, json=body, headers=h)

    def _stored(self, key):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return conn.execute(
                "SELECT count(*) AS n FROM amazon_orders WHERE dedup_key = %s",
                (key,)).fetchone()["n"]
        finally:
            conn.close()


class OrdersDoorFromAnExtensionTests(Base):

    def test_token_push_with_a_foreign_origin_reaches_the_orders_door(self):
        """A script token's push from an extension's origin is imported.
        Refused, an extension could never push at all."""
        key = "ext-" + uuid.uuid4().hex[:8]
        r = self._post(self._bare(), DOOR, _orders(key),
                       auth=f"Bearer {self.push}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(key), 1)

    def test_cookie_session_with_a_foreign_origin_is_still_refused_there(self):
        """The exemption is for a token only. A signed-in browser's cookie
        is sent by the browser itself, so a foreign page's write on the
        same path stays refused; passing it would be a forged request."""
        key = "ext-" + uuid.uuid4().hex[:8]
        r = self._post(self.owner, DOOR, _orders(key))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json(), BLOCKED)
        self.assertEqual(self._stored(key), 0)

    def test_token_push_with_a_foreign_origin_is_still_refused_at_another_push_door(self):
        """Only the one door has a browser caller; every other door a
        script token may open keeps the Origin refusal."""
        for path in (OTHER_DOOR, "/api/import/coinbase", "/api/import",
                     "/api/accounts/balance", DOOR + "/", DOOR + "x"):
            r = self._post(self._bare(), path, RECEIPTS,
                           auth=f"Bearer {self.push}")
            self.assertEqual(r.status_code, 403, path)
            self.assertEqual(r.json(), BLOCKED, path)
        for method in ("put", "patch", "delete"):
            r = getattr(self._bare(), method)(
                self.PREFIX + DOOR,
                headers={**EXTENSION, "Authorization": f"Bearer {self.push}"})
            self.assertEqual(r.status_code, 403, method)
            self.assertEqual(r.json(), BLOCKED, method)

    def test_a_bad_token_beside_a_valid_cookie_is_401_never_the_cookie(self):
        """A request that claims a script token is judged as a token and
        nothing else. Falling back to the cookie beside it would let a
        foreign page ride the exemption on a signed-in browser."""
        key = "ext-" + uuid.uuid4().hex[:8]
        r = self.owner.post(
            self.PREFIX + DOOR, json=_orders(key), follow_redirects=False,
            headers={**EXTENSION, "Authorization": "Bearer oik_" + "0" * 64})
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(self._stored(key), 0)

    def test_a_read_only_token_is_refused_at_the_orders_door(self):
        """Past the Origin check the token's scope still decides: a read
        token cannot import, from an extension or from anywhere."""
        key = "ext-" + uuid.uuid4().hex[:8]
        r = self._post(self._bare(), DOOR, _orders(key),
                       auth=f"Bearer {self.read}")
        self.assertEqual(r.status_code, 403)
        self.assertIn("read-scoped", r.json()["detail"])
        self.assertEqual(self._stored(key), 0)

    def test_a_lowercase_bearer_or_another_prefix_is_not_exempt(self):
        """The exemption reads the header exactly as the token check does.
        A spelling the token check would not take as a script token is
        decided by the cookie, so it must not pass the Origin check."""
        key = "ext-" + uuid.uuid4().hex[:8]
        for auth in (f"bearer {self.push}", f"BEARER {self.push}",
                     f"Bearer  {self.push}", f"Bearer {self.push.upper()}",
                     "Bearer oikd_" + "0" * 64, "Bearer oikw_" + "0" * 64,
                     f"Token {self.push}", self.push, "Bearer ", ""):
            for client in (self._bare(), self.owner):
                r = self._post(client, DOOR, _orders(key), auth=auth)
                self.assertEqual(r.status_code, 403, auth)
                self.assertEqual(r.json(), BLOCKED, auth)
        self.assertEqual(self._stored(key), 0)

    def test_no_cors_header_is_ever_sent_from_the_orders_door(self):
        """The instance never tells a browser that a foreign page may
        read the door. With such a header an ordinary web page could use
        a token it had been given; without one its preflight fails."""
        bare = self._bare()
        answers = [
            self._post(bare, DOOR, _orders("ext-" + uuid.uuid4().hex[:8]),
                       auth=f"Bearer {self.push}"),
            self._post(bare, DOOR, _orders("x"), auth="Bearer oik_" + "0" * 64),
            self._post(bare, DOOR, _orders("x")),
            bare.options(self.PREFIX + DOOR, headers={
                **EXTENSION, "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers":
                    "authorization,content-type"}),
        ]
        self.assertEqual(answers[0].status_code, 200, answers[0].text)
        for r in answers:
            cors = [h for h in r.headers if h.lower().startswith(
                "access-control-")]
            self.assertEqual(cors, [], r.status_code)


class BehindAPrefixTests(OrdersDoorFromAnExtensionTests):
    """The same promises when the app is mounted under a path prefix: the
    Origin check and the token check read one path, so the request the
    one exempts is the request the other authorizes."""
    PREFIX = "/money"

    def test_the_same_holds_when_the_app_is_mounted_under_a_prefix(self):
        """A path that only looks like the door behind the prefix is not
        the door: neither check may take it for one."""
        for path in ("/moneyx" + DOOR, "/MONEY" + DOOR,
                     "/money/money" + DOOR, "/money" + DOOR.upper()):
            r = self._bare().post(path, json=_orders("x"), headers={
                **EXTENSION, "Authorization": f"Bearer {self.push}"})
            self.assertEqual(r.status_code, 403, path)
            self.assertEqual(r.json(), BLOCKED, path)
        # and without any Origin the token opens the door behind the
        # prefix, as it does without one
        key = "ext-" + uuid.uuid4().hex[:8]
        r = self._post(self._bare(), DOOR, _orders(key),
                       auth=f"Bearer {self.push}", headers={})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored(key), 1)


class OnePredicateOnePathTests(unittest.TestCase):
    """The middleware and the token check share one reading of the header
    and one reading of the path; two spellings could drift apart."""

    def test_the_predicate_is_the_token_modules(self):
        from oikonome.auth import api_tokens
        yes = ("Bearer oik_abc", "Bearer oik_")
        no = ("bearer oik_abc", "Bearer  oik_abc", "Bearer OIK_abc",
              "Bearer oikd_abc", "Bearer oikw_abc", "oik_abc", "", None,
              "Basic oik_abc")
        for h in yes:
            self.assertTrue(api_tokens.carries_script_token(h), h)
        for h in no:
            self.assertFalse(api_tokens.carries_script_token(h), h)


if __name__ == "__main__":
    unittest.main()
