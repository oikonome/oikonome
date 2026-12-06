"""The MCP endpoint over HTTP: off until switched on, a read token only,
one household, and a JSON-RPC answer for everything.

What breaks if these fail: the endpoint answers on an instance that never
turned it on (or tells a stranger it exists); a push token, a sign-in
cookie or another household's token reads the books; a malformed or
oversized request takes the server down instead of getting a JSON-RPC
error; one token can call it without bound; the tools a client is shown
are not marked read-only.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.web import mcp

from .util import TODAY, _ensure_db, add_txn, seed_accounts, write_config

PW = "correct-horse-battery"
PATH = "/api/integrations/mcp"
ON = {"OIKONOME_MCP_ENABLED": "1"}


def _app():
    os.environ["OIKONOME_DEV"] = "1"
    _ensure_db()
    import oikonome.web.app as appmod
    appmod.DEV_MODE = True
    return appmod.app


def _household(app, merchant: str, amount: float):
    owner = TestClient(app)
    owner.post("/api/signup", data={
        "email": f"mcp-{uuid.uuid4().hex[:8]}@example.dev", "password": PW})
    tid = owner.get("/api/me").json()["tenant_id"]
    conn = tenancy.tenant_connect(tid)
    try:
        seed_accounts(conn)
        write_config(conn)
        add_txn(conn, TODAY - dt.timedelta(days=2), amount, merchant,
                primary="FOOD_AND_DRINK")
    finally:
        conn.close()
    return owner, tid


def _rpc(method, params=None, rid=1):
    m = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        m["params"] = params
    return m


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        cls.owner, cls.tid = _household(cls.app, "MAPLE BAKERY", 23.0)
        cls.other_owner, cls.other_tid = _household(cls.app, "QUINCE DELI",
                                                    41.0)

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        p = mock.patch.dict(os.environ, ON)
        p.start()
        self.addCleanup(p.stop)

    def _mint(self, owner, scope="read"):
        r = owner.post("/api/tokens", json={"name": "assistant", "scope": scope,
                                            "password": PW})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["token"]

    def _client(self, token):
        c = TestClient(self.app)
        c.headers["Authorization"] = f"Bearer {token}"
        c.headers["Accept"] = "application/json, text/event-stream"
        return c

    def _call(self, c, tool, args=None, rid=7):
        r = c.post(PATH, json=_rpc("tools/call", {"name": tool,
                                                  "arguments": args or {}}, rid))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class SwitchTests(Base):

    def test_off_by_default_every_method_is_a_404_before_auth(self):
        with mock.patch.dict(os.environ, {"OIKONOME_MCP_ENABLED": ""}):
            bare = TestClient(self.app)
            unknown = "/api/integrations/no-such-door"
            for verb in ("POST", "GET", "DELETE", "PUT", "PATCH", "HEAD",
                         "OPTIONS"):
                r = bare.request(verb, PATH)
                self.assertEqual(r.status_code, 404, verb)
                self.assertEqual(r.status_code,
                                 bare.request(verb, unknown).status_code, verb)
                if verb != "HEAD":
                    self.assertEqual(r.json(), {"detail": "Not Found"})
            c = self._client(self._mint(self.owner))
            self.assertEqual(c.post(PATH, json=_rpc("ping")).status_code, 404)

    def test_off_a_cross_origin_request_is_still_a_404(self):
        with mock.patch.dict(os.environ, {"OIKONOME_MCP_ENABLED": ""}):
            bare = TestClient(self.app)
            for verb in ("POST", "PUT", "PATCH", "DELETE"):
                r = bare.request(verb, PATH,
                                 headers={"Origin": "https://elsewhere.example"})
                self.assertEqual(r.status_code, 404, verb)

    def test_on_a_cross_origin_browser_request_is_refused_in_json_rpc(self):
        c = self._client(self._mint(self.owner))
        for claim in ({"Origin": "https://elsewhere.example"},
                      {"Origin": "null"},
                      {"Referer": "https://elsewhere.example/page"}):
            r = c.post(PATH, json=_rpc("ping"), headers=claim)
            self.assertEqual(r.status_code, 403, claim)
            self.assertIn("browser", r.json()["error"]["message"])
        # the same host, or no claim at all, is no browser elsewhere
        same = c.post(PATH, json=_rpc("ping"),
                      headers={"Origin": "http://testserver"})
        self.assertEqual(same.json()["result"], {})

    def test_other_routes_keep_the_cross_origin_refusal(self):
        r = self.owner.post("/api/tokens", json={"name": "x", "scope": "read",
                                                 "password": PW},
                            headers={"Origin": "https://elsewhere.example"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json(), {"detail": "cross-origin write blocked"})

    def test_on_it_asks_for_a_credential_in_json_rpc(self):
        r = TestClient(self.app).post(PATH, json=_rpc("ping"))
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["jsonrpc"], "2.0")
        self.assertIn("not signed in", r.json()["error"]["message"])
        self.assertTrue(r.headers.get("www-authenticate", "").startswith("Bearer"))


class CredentialTests(Base):

    def test_a_push_token_is_refused_as_on_the_read_doors(self):
        r = self._client(self._mint(self.owner, "push")).post(
            PATH, json=_rpc("ping"))
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn("push-scoped", r.text)

    def test_a_signed_in_session_is_refused(self):
        r = self.owner.post(PATH, json=_rpc("ping"))
        self.assertEqual(r.status_code, 403, r.text)
        self.assertIn("read-scoped API token", r.json()["error"]["message"])

    def test_a_revoked_token_stops(self):
        tok = self.owner.post("/api/tokens", json={
            "name": "gone", "scope": "read", "password": PW}).json()
        self.owner.post("/api/tokens/revoke", json={"id": tok["id"],
                                                    "password": PW})
        r = self._client(tok["token"]).post(PATH, json=_rpc("ping"))
        self.assertEqual(r.status_code, 401)

    def test_a_token_reads_its_own_household_and_never_another(self):
        a = self._client(self._mint(self.owner))
        b = self._client(self._mint(self.other_owner))
        got_a = self._call(a, "search_transactions")["result"]["structuredContent"]
        got_b = self._call(b, "search_transactions")["result"]["structuredContent"]
        self.assertEqual([t["payee"] for t in got_a["transactions"]],
                         ["MAPLE BAKERY"])
        self.assertEqual([t["payee"] for t in got_b["transactions"]],
                         ["QUINCE DELI"])
        self.assertEqual((got_a["totals"]["out"], got_b["totals"]["out"]),
                         (23.0, 41.0))
        # an account id from the other household names nothing here
        other_ids = [x["id"] for x in self._call(b, "get_overview")[
            "result"]["structuredContent"]["accounts"]]
        r = self._call(a, "search_transactions", {"account_ids": other_ids[:1]})
        self.assertEqual(r["error"]["code"], mcp.BAD_PARAMS)
        # and no argument can name a household
        r = self._call(a, "search_transactions", {"tenant_id": self.other_tid})
        self.assertIn("unknown argument", r["error"]["message"])


class ProtocolTests(Base):

    def setUp(self):
        super().setUp()
        self.c = self._client(self._mint(self.owner))

    def test_initialize_answers_a_known_revision_and_the_newest_otherwise(self):
        r = self.c.post(PATH, json=_rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "probe", "version": "1"}}))
        res = r.json()["result"]
        self.assertEqual(res["protocolVersion"], "2025-06-18")
        self.assertEqual(res["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(res["serverInfo"]["name"], "oikonome")
        self.assertNotIn("mcp-session-id", {k.lower() for k in r.headers})
        res = self.c.post(PATH, json=_rpc("initialize", {
            "protocolVersion": "1999-01-01"})).json()["result"]
        self.assertEqual(res["protocolVersion"], mcp.PROTOCOL_VERSIONS[0])

    def test_a_notification_is_accepted_with_no_body(self):
        r = self.c.post(PATH, json={"jsonrpc": "2.0",
                                    "method": "notifications/initialized"})
        self.assertEqual((r.status_code, r.content), (202, b""))

    def test_ping(self):
        r = self.c.post(PATH, json=_rpc("ping", rid="p1")).json()
        self.assertEqual(r, {"jsonrpc": "2.0", "id": "p1", "result": {}})

    def test_tools_list_marks_every_tool_read_only(self):
        tools = self.c.post(PATH, json=_rpc("tools/list")).json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"get_overview", "search_transactions"})
        for t in tools:
            self.assertTrue(t["title"])
            self.assertIs(t["annotations"]["readOnlyHint"], True)
            self.assertIs(t["annotations"]["destructiveHint"], False)
            self.assertIn("positive for money out", t["description"])
            self.assertEqual(t["inputSchema"]["type"], "object")

    def test_each_tool_answers_with_text_and_structured_content(self):
        for tool in ("get_overview", "search_transactions"):
            res = self._call(self.c, tool)["result"]
            self.assertIs(res["isError"], False)
            self.assertEqual(json.loads(res["content"][0]["text"]),
                             res["structuredContent"])
        ov = self._call(self.c, "get_overview")["result"]["structuredContent"]
        self.assertEqual({a["name"] for a in ov["accounts"]},
                         {"Test Checking", "Test Card"})

    def test_bad_arguments_are_a_json_rpc_error_in_words(self):
        r = self._call(self.c, "search_transactions",
                       {"start_date": "2026-05-10", "end_date": "2026-05-01"})
        self.assertEqual(r["error"], {"code": mcp.BAD_PARAMS,
                                      "message": "end_date is before start_date"})
        r = self._call(self.c, "search_transactions", {"limit": 500})
        self.assertIn("at most 100", r["error"]["message"])
        r = self._call(self.c, "no_such_tool")
        self.assertIn("unknown tool", r["error"]["message"])

    def test_an_empty_search_is_a_success(self):
        res = self._call(self.c, "search_transactions",
                         {"query": "nothing like this"})["result"]
        self.assertEqual(res["structuredContent"]["totals"]["count"], 0)

    def test_malformed_requests(self):
        r = self.c.post(PATH, content=b"{not json",
                        headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], mcp.PARSE_ERROR)
        r = self.c.post(PATH, json={"id": 1, "method": "ping"})
        self.assertEqual(r.json()["error"]["code"], mcp.INVALID_REQUEST)
        r = self.c.post(PATH, json=[_rpc("ping")])
        self.assertIn("batches", r.json()["error"]["message"])
        r = self.c.post(PATH, json=_rpc("resources/list"))
        self.assertEqual(r.json()["error"]["code"], mcp.NO_METHOD)
        r = self.c.post(PATH, json=_rpc("ping", rid=None))
        self.assertEqual(r.status_code, 400)

    def test_an_oversized_body_is_refused(self):
        big = json.dumps(_rpc("ping", {"pad": "x" * (mcp.BODY_MAX + 10)}))
        r = self.c.post(PATH, content=big.encode(),
                        headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 413)
        self.assertIn("larger than", r.json()["error"]["message"])

    def test_no_stream_and_no_session(self):
        self.assertEqual(self.c.get(PATH).status_code, 405)
        self.assertEqual(self.c.delete(PATH).status_code, 405)
        r = self.c.post(PATH, json=_rpc("ping"),
                        headers={"Accept": "text/event-stream"})
        self.assertEqual(r.status_code, 406)
        self.assertIn("does not stream", r.json()["error"]["message"])
        r = self.c.post(PATH, json=_rpc("ping"),
                        headers={"MCP-Protocol-Version": "1999-01-01"})
        self.assertEqual(r.status_code, 400)

    def test_one_tool_call_at_a_time_per_household(self):
        # rotating tokens would escape the per-token budget; the household
        # lock does not care which token asks
        held = tenancy.tenant_connect(self.tid)
        self.addCleanup(held.close)
        held.execute("SELECT pg_advisory_lock(%s, hashtext(%s))",
                     (mcp.LOCK_CLASS, str(self.tid)))
        try:
            r = self._call(self.c, "search_transactions")
            self.assertEqual(r["error"]["code"], mcp.SERVER_ERROR)
            self.assertIn("busy", r["error"]["message"])
            # another household is not held up
            other = self._client(self._mint(self.other_owner))
            self.assertIn("result", self._call(other, "get_overview"))
            # and a ping needs no tool slot
            self.assertIn("result", self.c.post(PATH, json=_rpc("ping")).json())
        finally:
            held.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))",
                         (mcp.LOCK_CLASS, str(self.tid)))
        self.assertIn("result", self._call(self.c, "search_transactions"))

    def test_a_failing_tool_logs_no_argument_values(self):
        from oikonome.engine import ledger_read
        boom = ValueError("value 4321 and the query maple")
        with mock.patch.dict(ledger_read.TOOLS,
                             {"search_transactions": mock.Mock(side_effect=boom)}), \
                self.assertLogs("oikonome.mcp", "INFO") as logs:
            r = self._call(self.c, "search_transactions", {"query": "maple"})
        self.assertEqual(r["error"]["code"], mcp.INTERNAL)
        text = " ".join(logs.output)
        self.assertIn("ValueError", text)
        self.assertNotIn("value 4321", text)
        self.assertNotIn("maple", text)

    def test_out_of_range_arguments_are_bad_params_not_a_failure(self):
        for args in ({"start_date": "0001-01-01"}, {"min_amount": 10 ** 400},
                     {"query": "a\u0000b"}):
            r = self._call(self.c, "search_transactions", args)
            self.assertEqual(r["error"]["code"], mcp.BAD_PARAMS, args)

    def test_a_call_that_runs_too_long_says_to_narrow_it(self):
        from oikonome.engine import ledger_read

        def slow(conn, args):
            conn.execute("SELECT pg_sleep(1)")
            return {}
        with mock.patch.object(ledger_read, "STATEMENT_TIMEOUT_MS", 50), \
                mock.patch.dict(ledger_read.TOOLS, {"search_transactions": slow}):
            r = self._call(self.c, "search_transactions")
        self.assertEqual(r["error"]["code"], mcp.SERVER_ERROR)
        self.assertIn("narrow", r["error"]["message"])
        self.assertIn("result", self._call(self.c, "get_overview"))

    def test_a_tool_cannot_write(self):
        from oikonome.engine import ledger_read

        def writes(conn, args):
            conn.execute("UPDATE accounts SET name = name")
            return {}
        with mock.patch.dict(ledger_read.TOOLS, {"search_transactions": writes}):
            r = self._call(self.c, "search_transactions")
        self.assertEqual(r["error"]["code"], mcp.INTERNAL)

    def test_one_token_is_rate_limited(self):
        n, _w = mcp.RATE
        with mock.patch.object(mcp, "RATE", (3, 60.0)):
            codes = [self.c.post(PATH, json=_rpc("ping")).status_code
                     for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
        last = self.c.post(PATH, json=_rpc("ping"))
        self.assertEqual(last.status_code, 200)   # back on the real budget
        self.assertGreater(n, 3)

    def test_the_log_line_carries_no_amounts_or_query_text(self):
        with self.assertLogs("oikonome.mcp", "INFO") as logs:
            self._call(self.c, "search_transactions", {"query": "maple"})
        line = " ".join(logs.output)
        self.assertIn("tool=search_transactions", line)
        self.assertNotIn("maple", line.lower())
        self.assertNotIn("23", line.split("ms=")[0])


class FirstReadTests(Base):
    """The tools answer for a household in any first-run state. The first
    read may store the household's derived starting budget, exactly as
    opening the app does; nothing inside a tool call writes."""

    def _fresh(self, *, months_closed: int, settings: dict | None):
        owner = TestClient(self.app)
        owner.post("/api/signup", data={
            "email": f"mcp-first-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        tid = owner.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            if settings is not None:
                conn.execute("INSERT INTO tenant_settings (config) VALUES (%s)"
                             " ON CONFLICT (tenant_id) DO UPDATE"
                             " SET config = EXCLUDED.config",
                             (json.dumps(settings),))
            first = dt.date.today().replace(day=1)
            for back in range(months_closed):
                day = (first - dt.timedelta(days=1 + 31 * back)).replace(day=10)
                add_txn(conn, day, 60.0, "BIRCH MARKET", primary="FOOD_AND_DRINK")
                add_txn(conn, day, 40.0, "ELM HARDWARE")
            if not months_closed:
                add_txn(conn, dt.date.today(), 25.0, "BIRCH MARKET",
                        primary="FOOD_AND_DRINK")
        finally:
            conn.close()
        return self._client(self._mint(owner))

    def _both(self, c):
        for tool in ("get_overview", "search_transactions"):
            r = self._call(c, tool)
            self.assertIn("result", r, f"{tool}: {r}")

    def test_empty_settings_and_two_closed_months_of_spend(self):
        self._both(self._fresh(months_closed=2, settings={}))

    def test_a_brand_new_empty_household(self):
        c = self._client(self._mint(_household_bare(self.app)))
        self._both(c)

    def test_mid_month_with_nothing_closed(self):
        self._both(self._fresh(months_closed=0, settings={}))


class SettingsReadTests(Base):
    """The settings read before the snapshot is held to the same statement
    limit as the tool call, and the limit stays with that read."""

    def test_a_slow_settings_read_is_cut_off_as_too_long(self):
        from oikonome.engine import ledger_read
        import sys
        real = mcp.budget.load_config

        def slow(conn, **kw):
            # only the endpoint's own read before the snapshot: sign-in
            # and the tools read the settings too, the tools inside the
            # snapshot where the limit always held
            if sys._getframe(1).f_globals.get("__name__") == mcp.__name__:
                conn.execute("SELECT pg_sleep(1)")
            return real(conn, **kw)

        c = self._client(self._mint(self.owner))
        with mock.patch.object(ledger_read, "STATEMENT_TIMEOUT_MS", 200), \
                mock.patch.object(mcp.budget, "load_config", slow):
            r = self._call(c, "get_overview")
        self.assertIn("error", r, r)
        self.assertIn("took too long", r["error"]["message"])

    def test_the_limit_does_not_ride_the_connection_back_to_the_pool(self):
        real = tenancy.tenant_connect
        seen = []

        def show(conn):
            return conn.execute("SHOW statement_timeout").fetchone()[
                "statement_timeout"]

        def checkout(*a, **kw):
            conn = real(*a, **kw)
            before = show(conn)
            close = conn.close

            def close_and_record():
                seen.append((before, show(conn)))
                close()
            conn.close = close_and_record
            return conn

        c = self._client(self._mint(self.owner))
        with mock.patch.object(mcp.tenancy, "tenant_connect", checkout):
            r = self._call(c, "get_overview")
        self.assertIn("result", r, r)
        self.assertTrue(seen)
        for before, after in seen:
            self.assertEqual(after, before)


class FirstReadRaceTests(Base):
    """Two first tool calls at once, for a household whose starting budget
    has never been stored: both answer, and the budget is stored once,
    with what either would have stored."""

    def test_two_first_calls_racing_the_starting_budget_both_answer(self):
        import threading
        from oikonome.engine import budget
        owner = TestClient(self.app)
        owner.post("/api/signup", data={
            "email": f"mcp-race-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        tid = owner.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            first = dt.date.today().replace(day=1)
            for back in range(2):
                day = (first - dt.timedelta(days=1 + 31 * back)).replace(day=10)
                add_txn(conn, day, 70.0, "ASPEN GROCER",
                        primary="FOOD_AND_DRINK")
                add_txn(conn, day, 30.0, "CEDAR SUPPLY")
        finally:
            conn.close()
        token = self._mint(owner)
        real = budget._seed_config
        both_seeded = threading.Barrier(2, timeout=10)
        waiting = []

        def seed_then_wait(*a, **kw):
            out = real(*a, **kw)
            if len(waiting) < 2:
                # the first two seeds meet here, so neither stores before
                # the other has computed its own
                waiting.append(1)
                both_seeded.wait()
            return out

        replies = [None, None]

        def call(i):
            replies[i] = self._client(token).post(
                PATH, json=_rpc("tools/call", {"name": "get_overview",
                                               "arguments": {}}, i))

        with mock.patch.object(budget, "_seed_config", seed_then_wait):
            threads = [threading.Thread(target=call, args=(i,))
                       for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        self.assertEqual(len(waiting), 2)
        for i, r in enumerate(replies):
            self.assertIsNotNone(r, i)
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            # one may meet the other's busy lock; neither may fail
            if "error" in body:
                self.assertIn("busy", body["error"]["message"], body)
            else:
                self.assertIn("result", body, body)
        conn = tenancy.tenant_connect(tid)
        try:
            rows = conn.execute("SELECT config FROM tenant_settings").fetchall()
            want = real(conn, excluded=[], today=dt.date.today())
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        stored = rows[0]["config"]
        # the race reached the store: a starting budget worth storing
        self.assertGreater(want.get("food_monthly") or 0, 0)
        for key in ("food_monthly", "other_monthly"):
            self.assertEqual(stored.get(key), want.get(key), key)


class StarvedPoolTests(Base):
    """A tool call that cannot get a connection answers the web layer's
    busy reply (503 with Retry-After), wherever in the call the pool ran
    dry, rather than a JSON-RPC 'the tool failed'."""

    def _starve(self, where):
        from psycopg_pool import PoolTimeout
        c = self._client(self._mint(self.owner))
        if where == "settings":
            patch = mock.patch.object(mcp, "_settle_settings",
                                      side_effect=PoolTimeout("starved"))
        else:
            real = mcp._settle_settings
            patch = mock.patch.object(
                mcp, "_settle_settings",
                side_effect=lambda tid: (real(tid), _starve_next())[0])

            def _starve_next():
                p = mock.patch.object(mcp.tenancy, "tenant_connect",
                                      side_effect=PoolTimeout("starved"))
                p.start()
                self.addCleanup(p.stop)
        with patch:
            return c.post(PATH, json=_rpc("tools/call",
                                          {"name": "get_overview",
                                           "arguments": {}}))

    def test_a_starved_pool_at_the_settings_read_is_a_503(self):
        r = self._starve("settings")
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.headers.get("retry-after"), "15")

    def test_a_starved_pool_at_the_snapshot_is_a_503(self):
        r = self._starve("snapshot")
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(r.headers.get("retry-after"), "15")


class OneViewTests(Base):
    """A tool call reads the accounts the money math ignores from its own
    snapshot, not from the moment its connection was checked out."""

    def test_an_account_hidden_after_checkout_is_ignored_by_the_sql_too(self):
        from oikonome.engine import ledger_read
        admin = tenancy.admin_connect()
        self.addCleanup(admin.close)
        acct = admin.execute(
            "SELECT id FROM accounts WHERE tenant_id = %s "
            "AND user_removed_at IS NULL ORDER BY id LIMIT 1",
            (self.tid,)).fetchone()["id"]
        self.addCleanup(admin.execute,
                        "UPDATE accounts SET user_removed_at = NULL "
                        "WHERE id = %s AND tenant_id = %s", (acct, self.tid))
        real_snapshot = ledger_read.one_snapshot

        def hide_then_snapshot(conn):
            # committed after the checkout, before the snapshot begins
            admin.execute("UPDATE accounts SET user_removed_at = now() "
                          "WHERE id = %s AND tenant_id = %s",
                          (acct, self.tid))
            return real_snapshot(conn)

        def probe(conn, args):
            row = conn.execute(
                "SELECT current_setting('app.shadow_ids', true) AS s, ("
                + tenancy.shadow_ids_sql() + ") AS snap").fetchone()
            return {"session": sorted((row["s"] or "").split(",")),
                    "snapshot": sorted((row["snap"] or "").split(","))}

        c = self._client(self._mint(self.owner))
        with mock.patch.object(ledger_read, "one_snapshot",
                               hide_then_snapshot), \
                mock.patch.dict(ledger_read.TOOLS, {"get_overview": probe}):
            r = self._call(c, "get_overview")
        got = r["result"]["structuredContent"]
        self.assertIn(acct, got["snapshot"])
        self.assertEqual(got["session"], got["snapshot"])


class PrefixTests(Base):
    """Mounted under a path prefix, the endpoint keeps its promises: off,
    every request is a 404 (a cross-origin one too); on, a cross-origin
    request is refused in JSON-RPC. The middleware's exemption is the
    route exactly, with or without the prefix."""

    def _bare(self, prefix):
        return TestClient(self.app, root_path=prefix)

    def test_off_a_cross_origin_post_is_a_404_behind_a_prefix(self):
        with mock.patch.dict(os.environ, {"OIKONOME_MCP_ENABLED": ""}):
            for prefix in ("", "/money"):
                r = self._bare(prefix).post(
                    prefix + PATH, json=_rpc("ping"),
                    headers={"Origin": "https://elsewhere.example"})
                self.assertEqual(r.status_code, 404, prefix)

    def test_on_a_cross_origin_post_is_refused_in_json_rpc_behind_a_prefix(self):
        c = TestClient(self.app, root_path="/money")
        c.headers["Authorization"] = f"Bearer {self._mint(self.owner)}"
        c.headers["Accept"] = "application/json"
        r = c.post("/money" + PATH, json=_rpc("ping"),
                   headers={"Origin": "https://elsewhere.example"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("browser", r.json()["error"]["message"])

    def test_the_exemption_is_no_wider_than_the_route(self):
        with mock.patch.dict(os.environ, {"OIKONOME_MCP_ENABLED": ""}):
            near_misses = {
                "": (PATH + "/", PATH.upper(), PATH + "x", "/money" + PATH),
                "/money": ("/money" + PATH + "/", "/money" + PATH.upper(),
                           "/money" + PATH + "x", "/moneyx" + PATH,
                           "/MONEY" + PATH),
            }
            for prefix, paths in near_misses.items():
                for path in paths:
                    r = self._bare(prefix).post(
                        path, json=_rpc("ping"),
                        headers={"Origin": "https://elsewhere.example"})
                    self.assertEqual(r.status_code, 403, (prefix, path))
                    self.assertEqual(r.json(),
                                     {"detail": "cross-origin write blocked"})


class PrefixFallbackTests(PrefixTests):
    """The same promises when the framework's own route-path helper is
    missing (a private name a framework upgrade may drop) and the
    middleware reduces the path itself."""

    def setUp(self):
        super().setUp()
        from oikonome.web import security
        p = mock.patch.object(security, "_route_path",
                              security._route_path_from_scope)
        p.start()
        self.addCleanup(p.stop)


class RoutePathFallbackTests(unittest.TestCase):
    """The fallback reduction never exempts a path the framework's helper
    would not, and a framework without the helper still boots."""

    def test_the_fallback_exempts_nothing_the_helper_would_not(self):
        from starlette._utils import get_route_path
        from oikonome.web import security
        exempt = security.ORIGIN_CHECKED_IN_ROUTE
        roots = ("", "/money", "/money/", "/m", "/api", "/api/integrations",
                 PATH, PATH + "/")
        paths = (PATH, PATH + "/", PATH + "x", "/money" + PATH,
                 "/money/" + PATH, "/moneyx" + PATH, "/MONEY" + PATH,
                 "/m" + PATH, "/money", "", "/", PATH + PATH,
                 "/api" + PATH, "/api/integrations" + PATH)
        for root in roots:
            for path in paths:
                scope = {"type": "http", "path": path, "root_path": root}
                mine = security._route_path_from_scope(scope)
                theirs = get_route_path(scope)
                if mine in exempt:
                    self.assertIn(theirs, exempt, (root, path))
                self.assertEqual(mine, theirs, (root, path))
        self.assertNotIn(security._route_path_from_scope({"type": "http"}),
                         exempt)

    def test_without_the_private_helper_the_module_imports_and_falls_back(self):
        import subprocess
        import sys
        # the web framework imports the helper too: load it first, so the
        # probe asks only whether this module starts without the name
        probe = (
            "import fastapi  # noqa\n"
            "import starlette._utils as u\n"
            "del u.get_route_path\n"
            "from oikonome.web import security as s\n"
            "assert s._route_path is s._route_path_from_scope\n"
            "print('fell back')\n")
        # run from the server directory, so `-c` finds the package there
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        r = subprocess.run([sys.executable, "-c", probe], cwd=here,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        self.assertIn("fell back", r.stdout)


def _household_bare(app):
    owner = TestClient(app)
    owner.post("/api/signup", data={
        "email": f"mcp-bare-{uuid.uuid4().hex[:8]}@example.dev", "password": PW})
    return owner


if __name__ == "__main__":
    unittest.main()
