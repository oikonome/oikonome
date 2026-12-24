"""An upload slot is a shared resource; a client must not decide how long it
holds one.

The ingest cap exists so that only a bounded number of multipart bodies are
resident at once. It is a process-wide counter, which makes it something every
tenant depends on — and therefore something an attacker wants. Two properties
keep it from becoming the denial-of-service it was meant to prevent:

  * a slot is reclaimed when the body stops arriving, so a connection that
    opens a request and then dribbles cannot park one forever;
  * a slot is only ever taken for a route that actually accepts a file, so a
    slow POST to a Form(...) door like /login spends none of the capacity.

Both are driven here through the raw ASGI interface, because that is the only
place a body can be fed one chunk at a time. A test client hands the whole
body over at once and would prove neither.
"""

import asyncio
import unittest

from oikonome.web import security

MULTIPART = "multipart/form-data; boundary=x"


def _scope(path, app=None, ip="192.0.2.44", ctype=MULTIPART):
    return {"type": "http", "method": "POST", "path": path,
            "headers": [(b"content-type", ctype.encode())],
            "client": (ip, 40000), "app": app}


class _Reader:
    """The inner app: drains the body, then answers 200. It records the
    in-flight count seen while the body was arriving — which is the number
    the tests are actually about."""

    def __init__(self):
        self.peak_inflight = 0
        self.chunks = 0

    async def __call__(self, scope, receive, send):
        while True:
            msg = await receive()
            if msg["type"] != "http.request":
                break
            self.chunks += 1
            self.peak_inflight = max(self.peak_inflight,
                                     security._ingest_inflight)
            if not msg.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})


def _two_chunks(body=b"--x--\r\n"):
    """A body in two parts, so the slot is observably held while the second
    is still outstanding — a one-chunk body is already complete by the time
    the app sees it, and the slot is correctly gone."""
    state = {"n": 0}

    async def receive():
        state["n"] += 1
        return {"type": "http.request", "body": body,
                "more_body": state["n"] == 1}
    return receive


def _stops_after_first(body=b"--x\r\n"):
    """One chunk, then silence — the shape of the attack: the request is
    open, the parser is waiting, and nothing more is ever sent."""
    state = {"n": 0}

    async def receive():
        state["n"] += 1
        if state["n"] == 1:
            return {"type": "http.request", "body": body, "more_body": True}
        await asyncio.Event().wait()
    return receive


def _dribbles(gap=0.01, body=b"a"):
    """Never stalls, never finishes — one byte at a time, forever."""
    async def receive():
        await asyncio.sleep(gap)
        return {"type": "http.request", "body": body, "more_body": True}
    return receive


def _drive(scope, receive, inner, timeout=5.0):
    """Run the middleware to completion and return the messages it sent.

    The outer timeout is the point: an unbounded slot means this never
    returns, and a test that hangs is a test that has failed.
    """
    sent = []

    async def send(msg):
        sent.append(msg)

    async def go():
        mw = security.BodySizeLimitMiddleware(inner)
        await asyncio.wait_for(mw(scope, receive, send), timeout)

    asyncio.run(go())
    return sent


def _status(sent):
    for msg in sent:
        if msg["type"] == "http.response.start":
            return msg["status"]
    return None


class AnUploadSlotIsReclaimedFromAStalledClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("OIKONOME_DEV", "1")
        import oikonome.web.app as appmod
        cls.app = appmod.app

    def setUp(self):
        security._reset_ingest_slots()
        security._limiter._hits.clear()
        self._clocks = (security.UPLOAD_STALL_TIMEOUT,
                        security.UPLOAD_INGEST_DEADLINE,
                        security.RESTORE_INGEST_DEADLINE,
                        security.RESTORE_MIN_RATE,
                        security.RESTORE_RATE_WINDOW)

    def tearDown(self):
        (security.UPLOAD_STALL_TIMEOUT,
         security.UPLOAD_INGEST_DEADLINE,
         security.RESTORE_INGEST_DEADLINE,
         security.RESTORE_MIN_RATE,
         security.RESTORE_RATE_WINDOW) = self._clocks
        security._reset_ingest_slots()
        security._limiter._hits.clear()

    def test_an_upload_route_takes_a_slot_while_its_body_arrives(self):
        """The control: every assertion below is meaningless on a server
        that never takes a slot at all."""
        reader = _Reader()
        sent = _drive(_scope("/api/import", self.app), _two_chunks(), reader)
        self.assertEqual(_status(sent), 200)
        self.assertEqual(reader.peak_inflight, 1)
        self.assertEqual(security._ingest_inflight, 0)

    def test_a_client_that_stops_sending_loses_its_slot_and_gets_408(self):
        security.UPLOAD_STALL_TIMEOUT = 0.05
        reader = _Reader()
        sent = _drive(_scope("/api/import", self.app),
                      _stops_after_first(), reader)
        self.assertEqual(reader.peak_inflight, 1)   # it was held…
        self.assertEqual(_status(sent), 408)                 # …then reclaimed
        self.assertEqual(security._ingest_inflight, 0)

    def test_dribbling_forever_does_not_beat_the_stall_timer(self):
        """A byte every so often keeps a stall timer happy indefinitely, so
        the slot also carries an absolute ceiling."""
        security.UPLOAD_STALL_TIMEOUT = 30.0
        security.UPLOAD_INGEST_DEADLINE = 0.1
        reader = _Reader()
        sent = _drive(_scope("/api/import", self.app), _dribbles(), reader)
        self.assertEqual(_status(sent), 408)
        self.assertEqual(security._ingest_inflight, 0)

    def _steady(self, path, chunks, body=b"a" * 1_000, gap=0.02):
        """`chunks` pieces, one every `gap` seconds, through `path`."""
        state = {"n": 0}

        async def receive():
            await asyncio.sleep(gap)
            state["n"] += 1
            return {"type": "http.request", "body": body,
                    "more_body": state["n"] < chunks}
        return _drive(_scope(path, self.app), receive, _Reader())

    def test_a_restore_that_keeps_arriving_outlasts_the_ordinary_deadline(
            self):
        """An export ZIP may be eight times the size of any other upload, so
        the clock sized for the others would end every restore of a large
        one at the same point, on every retry."""
        security.UPLOAD_INGEST_DEADLINE = 0.2
        security.RESTORE_INGEST_DEADLINE = 30.0
        security.RESTORE_MIN_RATE = 1_000
        security.RESTORE_RATE_WINDOW = 0.2
        for path in sorted(security.RESTORE_PATHS):
            self.assertEqual(_status(self._steady(path, 30)), 200, path)
        # any other upload keeps the ordinary clock, and is told it ran out
        sent = self._steady("/api/import/bulk/analyze", 30)
        self.assertEqual(_status(sent), 408)
        self.assertIn(b"still arriving", sent[-1]["body"])

    def test_a_restore_that_dribbles_is_cut_at_the_ordinary_deadline(self):
        security.UPLOAD_INGEST_DEADLINE = 0.2
        security.RESTORE_INGEST_DEADLINE = 30.0
        security.RESTORE_MIN_RATE = 1_000_000
        security.RESTORE_RATE_WINDOW = 0.1
        sent = self._steady("/api/import", 200)
        self.assertEqual(_status(sent), 408)
        self.assertEqual(security._ingest_inflight, 0)

    def test_a_fast_start_does_not_pay_for_a_dribble(self):
        """Most of an archive at once and then a byte now and then: the
        first bytes say nothing about whether the rest is coming."""
        security.UPLOAD_INGEST_DEADLINE = 0.2
        security.RESTORE_INGEST_DEADLINE = 30.0
        security.RESTORE_MIN_RATE = 1_000
        security.RESTORE_RATE_WINDOW = 0.2
        state = {"n": 0}

        async def receive():
            await asyncio.sleep(0.02)
            state["n"] += 1
            return {"type": "http.request", "more_body": state["n"] < 100,
                    "body": b"a" * (1_000_000 if state["n"] == 1 else 1)}
        sent = _drive(_scope("/api/import", self.app), receive, _Reader())
        self.assertEqual(_status(sent), 408)
        self.assertLess(state["n"], 40)

    def test_no_restore_outlasts_its_own_ceiling(self):
        security.UPLOAD_INGEST_DEADLINE = 0.1
        security.RESTORE_INGEST_DEADLINE = 0.3
        security.RESTORE_MIN_RATE = 1
        security.RESTORE_RATE_WINDOW = 1.0
        self.assertEqual(_status(self._steady("/api/import", 200)), 408)

    def test_a_full_restore_fits_an_ordinary_uplink(self):
        """At 5 Mbit/s the largest archive the door takes arrives before
        its time runs out."""
        seconds = security.RESTORE_BODY_LIMIT / (5_000_000 / 8)
        self.assertLess(seconds, security.RESTORE_INGEST_DEADLINE)
        self.assertGreater(5_000_000 / 8, security.RESTORE_MIN_RATE)

    def test_a_reclaimed_slot_is_usable_by_the_next_client(self):
        """A slot that is 'released' but never handed back would still lock
        the instance out, one stalled connection at a time."""
        security.UPLOAD_STALL_TIMEOUT = 0.05
        for _ in range(security.UPLOAD_INGEST_CONCURRENCY + 2):
            _drive(_scope("/api/import", self.app),
                   _stops_after_first(), _Reader())
        reader = _Reader()
        sent = _drive(_scope("/api/import", self.app), _two_chunks(), reader)
        self.assertEqual(_status(sent), 200)


class ASignedOutUploadIsRefusedBeforeItsBody(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ["OIKONOME_DEV"] = "1"
        from .util import _ensure_db
        _ensure_db()
        import oikonome.web.app as appmod
        cls.app = appmod.app

    def setUp(self):
        security._reset_ingest_slots()
        security._limiter._hits.clear()

    tearDown = setUp

    def _post(self, path, *headers):
        """(status, chunks of the body the server asked for)"""
        read = []

        async def receive():
            read.append(security._ingest_inflight)
            return {"type": "http.request", "body": b"x" * 1_000,
                    "more_body": len(read) < 50}
        scope = dict(_scope(path, self.app), scheme="http",
                     query_string=b"", root_path="", http_version="1.1",
                     raw_path=path.encode(), server=("testserver", 80))
        scope["headers"] += [(b"host", b"testserver"), *headers]
        sent = []

        async def send(msg):
            sent.append(msg)
        asyncio.run(asyncio.wait_for(self.app(scope, receive, send), 20))
        return _status(sent), len(read)

    def test_no_upload_door_reads_a_strangers_file(self):
        for template in security.upload_route_paths(self.app):
            path = template.replace("{txn_id:path}", "abc")
            self.assertEqual(self._post(path), (401, 0), path)

    def test_a_made_up_session_reads_no_more(self):
        from oikonome.auth import sessions
        self.assertEqual(self._post(
            "/api/import",
            (b"cookie", f"{sessions.COOKIE_NAME}=made-up".encode())),
            (401, 0))

    def test_an_authorization_header_that_is_no_credential_reads_no_more(self):
        """Any value there would otherwise hold a slot for a stranger."""
        for value in ("x", "Basic eDp4", "Bearer junk", "Bearer oikd_junk",
                      "Bearer oik_junk", "Bearer oikw_junk"):
            self.assertEqual(self._post(
                "/api/import", (b"authorization", value.encode())),
                (401, 0), value)

    def test_a_live_token_is_read_and_a_revoked_one_is_not(self):
        """The phone's and a script's own credentials pass the edge without
        a cookie, and a proxy's Basic header does not hide the cookie."""
        import uuid

        from oikonome.auth import api_tokens, device_tokens, sessions
        from oikonome.db import tenancy
        name = f"upl-{uuid.uuid4().hex[:8]}"
        admin = tenancy.admin_connect()
        try:
            tid = tenancy.create_tenant(admin, name)
            uid = admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash) "
                "VALUES (%s, %s, 'x') RETURNING id",
                (tid, f"{name}@example.dev")).fetchone()["id"]
            cookie = sessions.create_session(admin, uid, tid)
            phone, _ = device_tokens.mint(admin, uid, tid)
            script, _ = api_tokens.mint(admin, tid, uid, "collector")

            def read(*headers):
                return self._post("/api/import", *headers)[1]
            for token in (phone, script):
                self.assertGreater(
                    read((b"authorization", f"Bearer {token}".encode())), 0)
            self.assertGreater(read(
                (b"authorization", b"Basic eDp4"),
                (b"cookie", f"{sessions.COOKIE_NAME}={cookie}".encode())), 0)
            admin.execute("UPDATE device_tokens SET revoked_at = now()"
                          " WHERE user_id = %s", (uid,))
            admin.execute("UPDATE api_tokens SET revoked_at = now()"
                          " WHERE tenant_id = %s", (tid,))
        finally:
            admin.close()
        for token in (phone, script):
            # and never read as the cookie beside it
            self.assertEqual(self._post(
                "/api/import",
                (b"authorization", f"Bearer {token}".encode()),
                (b"cookie", f"{sessions.COOKIE_NAME}={cookie}".encode())),
                (401, 0))

    def test_a_signed_in_upload_is_read(self):
        import io
        import uuid

        from fastapi.testclient import TestClient

        from oikonome.auth import sessions
        from oikonome.db import tenancy
        # signed in by hand: whether signup is open is another test's setting
        name = f"upl-{uuid.uuid4().hex[:8]}"
        admin = tenancy.admin_connect()
        try:
            tid = tenancy.create_tenant(admin, name)
            uid = admin.execute(
                "INSERT INTO users (tenant_id, email, password_hash) "
                "VALUES (%s, %s, 'x') RETURNING id",
                (tid, f"{name}@example.dev")).fetchone()["id"]
            token = sessions.create_session(admin, uid, tid)
        finally:
            admin.close()
        c = TestClient(self.app)
        r = c.post("/api/import", files={
            "file": ("a.txt", io.BytesIO(b"nothing"))},
            headers={"cookie": f"{sessions.COOKIE_NAME}={token}"})
        self.assertNotEqual(r.status_code, 401, r.text)


class OnlyRoutesThatAcceptAFileSpendUploadCapacity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("OIKONOME_DEV", "1")
        import oikonome.web.app as appmod
        cls.app = appmod.app

    def setUp(self):
        security._reset_ingest_slots()
        security._limiter._hits.clear()

    tearDown = setUp

    def test_a_slow_multipart_at_a_form_route_takes_no_upload_slot(self):
        """/login parses multipart too, and it is reachable with no account,
        no cookie and no Origin header. Charging it to the ingest cap would
        let anyone refuse every upload on the instance from one host."""
        reader = _Reader()
        sent = _drive(_scope("/login", self.app), _two_chunks(), reader)
        self.assertEqual(reader.peak_inflight, 0)
        self.assertEqual(_status(sent), 200)
        self.assertEqual(security._ingest_inflight, 0)

    def test_the_upload_paths_are_read_off_the_router(self):
        """Hand-maintaining this list is how it rots. Derivation is only
        worth anything if it actually finds the routes."""
        paths = set(security.upload_route_paths(self.app))
        for expected in ("/api/import", "/api/transactions/{txn_id:path}/receipt",
                         "/api/import/bulk/analyze",
                         "/api/import/taxdoc/analyze",
                         "/api/connections/import", "/import"):
            self.assertIn(expected, paths)
        self.assertNotIn("/login", paths)
        self.assertNotIn("/signup", paths)
        # an empty derivation falls back to the content-type gate, so the cap
        # would still work — but the scoping would be gone and nothing would
        # say so. This is that alarm.
        self.assertTrue(paths)

    def test_every_upload_route_is_recognised_from_its_request_path(self):
        """The templates have to survive the trip through path matching —
        /api/transactions/{txn_id:path}/receipt is the one with a parameter,
        and its id may hold a slash (a file-import reference), which the
        server has already decoded by the time the path is matched."""
        for template in security.upload_route_paths(self.app):
            for txn in ("abc123", "ofx:card:2025/03/01-7"):
                concrete = template.replace("{txn_id:path}", txn)
                self.assertTrue(
                    security._accepts_upload({"app": self.app, "path": concrete}),
                    (template, concrete))

    def test_a_collector_push_door_is_not_an_upload_route(self):
        """The host-side collectors POST JSON to /api/import/<source>. They
        must never land in the multipart budget."""
        for path in ("/api/import/coinbase", "/api/import/amazon",
                     "/api/import/plan-activity"):
            self.assertFalse(
                security._accepts_upload({"app": self.app, "path": path}),
                path)


class NoSingleClientCanHoldEveryUploadSlot(unittest.TestCase):
    def setUp(self):
        security._reset_ingest_slots()

    tearDown = setUp

    def test_one_address_is_capped_below_the_process_ceiling(self):
        mine = [security._take_ingest_slot("198.51.100.7")
                for _ in range(security.UPLOAD_INGEST_CONCURRENCY)]
        self.assertEqual(sum(1 for t in mine if t),
                         security.UPLOAD_INGEST_PER_IP)
        self.assertLess(security.UPLOAD_INGEST_PER_IP,
                        security.UPLOAD_INGEST_CONCURRENCY)

    def test_another_client_still_gets_in(self):
        for _ in range(security.UPLOAD_INGEST_CONCURRENCY):
            security._take_ingest_slot("198.51.100.7")
        self.assertTrue(security._take_ingest_slot("203.0.113.19"))

    def test_the_process_ceiling_still_holds_across_clients(self):
        taken = 0
        for n in range(20):
            if security._take_ingest_slot(f"203.0.113.{n}"):
                taken += 1
        self.assertEqual(taken, security.UPLOAD_INGEST_CONCURRENCY)

    def test_releasing_frees_both_the_process_and_the_per_client_count(self):
        ip = "198.51.100.7"
        for _ in range(security.UPLOAD_INGEST_PER_IP):
            self.assertTrue(security._take_ingest_slot(ip))
        self.assertFalse(security._take_ingest_slot(ip))
        security._free_ingest_slot(ip)
        self.assertTrue(security._take_ingest_slot(ip))
        for _ in range(security.UPLOAD_INGEST_PER_IP):
            security._free_ingest_slot(ip)
        self.assertEqual(security._ingest_inflight, 0)
        self.assertEqual(security._ingest_by_ip, {})


if __name__ == "__main__":
    unittest.main()
