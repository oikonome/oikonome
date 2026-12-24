"""MX member-sync robustness: the members call paginates, its
failure is non-fatal to the sync, per-member sync counts are logged,
and an auth failure flags the item login_required."""

import copy
import datetime as dt
import unittest
from unittest import mock

import httpx

from oikonome.engine import links
from oikonome.jobs import link_alert, worker
from oikonome.sync import mx

from .test_mx import PAYLOAD, _save_creds
from .util import accept_recipient_invite, make_db, write_config


def _routed(handler):
    return httpx.MockTransport(handler)


class MxMemberSyncTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        _save_creds(self.conn)

    def tearDown(self):
        self.conn.close()

    # ---- _members paginates ---------------------------------------
    def test_members_paginate(self):
        import copy
        pl = copy.deepcopy(PAYLOAD)
        # second account under a second member on members page 2
        pl["GET /users/USR-1/accounts"]["accounts"].append(
            {"guid": "ACT-9", "member_guid": "MBR-2", "name": "Savings",
             "type": "SAVINGS", "balance": 5.0, "currency_code": "USD"})

        def handler(req):
            key = f"{req.method} {req.url.path}"
            if key == "GET /users/USR-1/members":
                page = int(req.url.params.get("page", 1))
                if page == 1:
                    return httpx.Response(200, json={
                        "members": [{"guid": "MBR-1", "name": "Bank One"}],
                        "pagination": {"total_pages": 2}})
                return httpx.Response(200, json={
                    "members": [{"guid": "MBR-2", "name": "Bank Two"}],
                    "pagination": {"total_pages": 2}})
            body = pl.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        mx.sync(self.conn, transport=_routed(handler))
        names = {r["id"]: r["institution_name"] for r in self.conn.execute(
            "SELECT id, institution_name FROM items WHERE aggregator='mx'")}
        self.assertEqual(names.get("mx-MBR-1"), "Bank One")
        self.assertEqual(names.get("mx-MBR-2"), "Bank Two")  # page-2 name kept

    # ---- a failed _members doesn't kill the sync ---------------
    def test_members_failure_is_nonfatal(self):
        def handler(req):
            key = f"{req.method} {req.url.path}"
            if key == "GET /users/USR-1/members":
                return httpx.Response(500, json={"error": "boom"})
            body = PAYLOAD.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        r = mx.sync(self.conn, transport=_routed(handler))
        self.assertGreaterEqual(r["members"], 1)
        # item created with the "MX" fallback label, status ok
        row = self.conn.execute(
            "SELECT institution_name, status FROM items WHERE id='mx-MBR-1'"
        ).fetchone()
        self.assertEqual(row["institution_name"], "MX")
        self.assertEqual(row["status"], "ok")

    # ---- log_sync counts per member, not the batch total ---------
    def test_per_member_sync_count(self):
        # MBR-1 has 2 txns (1 real spend kept), give MBR-2 an account w/ txns
        import copy
        pl = copy.deepcopy(PAYLOAD)
        pl["GET /users/USR-1/accounts"]["accounts"].append(
            {"guid": "ACT-9", "member_guid": "MBR-2", "name": "Chk2",
             "type": "CHECKING", "balance": 5.0, "currency_code": "USD"})
        pl["GET /users/USR-1/members"]["members"].append(
            {"guid": "MBR-2", "name": "Bank Two"})
        pl["GET /users/USR-1/transactions"]["transactions"].append(
            {"guid": "TRN-9", "account_guid": "ACT-9", "amount": 7.0,
             "type": "DEBIT", "transacted_at": "2026-07-10T12:00:00Z",
             "description": "TEA", "status": "POSTED"})

        def handler(req):
            key = f"{req.method} {req.url.path}"
            body = pl.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        mx.sync(self.conn, transport=_routed(handler))
        rows = {r["item_id"]: r["added"] for r in self.conn.execute(
            "SELECT item_id, added FROM sync_log WHERE item_id LIKE 'mx-%'")}
        # MBR-2 got exactly its 1 txn, not the batch total (which is >1):
        # distinct per-member counts (MBR-1=2, MBR-2=1), never both showing
        # the batch total of 3, which a shared `added` counter would give
        self.assertEqual(rows.get("mx-MBR-2"), 1)
        self.assertEqual(rows.get("mx-MBR-1"), 2)

    # ---- auth failure → login_required (feeds link_alert) --------
    def test_auth_failure_sets_login_required(self):
        # first a good sync so an mx item exists
        mx.sync(self.conn, transport=_routed(
            lambda req: httpx.Response(
                200, json=PAYLOAD.get(f"{req.method} {req.url.path}") or {})
            if PAYLOAD.get(f"{req.method} {req.url.path}") is not None
            else httpx.Response(404, json={})))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM items WHERE id='mx-MBR-1'").fetchone()["status"],
            "ok")

        def handler(req):
            key = f"{req.method} {req.url.path}"
            if key == "GET /users/USR-1/accounts":
                return httpx.Response(401, json={"error": "unauthorized"})
            body = PAYLOAD.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        with self.assertRaises(Exception):
            mx.sync(self.conn, transport=_routed(handler))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM items WHERE id='mx-MBR-1'").fetchone()["status"],
            "login_required")


# neither connected nor waiting for anyone: a sign-in under way, or a
# refresh MX is still trying
BETWEEN = ("CREATED", "UPDATED", "DELAYED", "RESUMED", "CHALLENGED",
           "PENDING", "DEGRADED", "FAILED", "DISABLED")


class MxMemberNeedsSignInTests(unittest.TestCase):
    """MX keeps answering with the last accounts and rows it read of a
    member it can no longer sign in to; only the member's
    connection_status says so."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, email_recipients=["me@x.dev"])
        _save_creds(self.conn)
        self.pl = copy.deepcopy(PAYLOAD)
        self.pl["GET /users/USR-1/accounts"]["accounts"].append(
            {"guid": "ACT-9", "member_guid": "MBR-2", "name": "Savings",
             "type": "SAVINGS", "balance": 5.0, "currency_code": "USD"})
        self.pl["GET /users/USR-1/members"]["members"].append(
            {"guid": "MBR-2", "name": "Bank Two"})
        self.asked: list[dt.date] = []
        self.members_down = False

    def _says(self, status):
        self.pl["GET /users/USR-1/members"]["members"][0][
            "connection_status"] = status

    def _transport(self):
        def handler(req):
            key = f"{req.method} {req.url.path}"
            if key.endswith("/members") and self.members_down:
                return httpx.Response(500, json={})
            if key.endswith("/transactions"):
                self.asked.append(dt.date.fromisoformat(
                    req.url.params["from_date"]))
            body = self.pl.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        return _routed(handler)

    def _sync(self):
        return mx.sync(self.conn, transport=self._transport())

    def _item(self, guid="MBR-1"):
        return self.conn.execute(
            "SELECT i.status, i.resync_from, a.updated_at, "
            "(SELECT MAX(ran_at) FROM sync_log s WHERE s.item_id = i.id "
            " AND s.error IS NULL) AS last_ok "
            "FROM items i JOIN accounts a ON a.item_id = i.id "
            "WHERE i.id = %s ORDER BY a.id", (f"mx-{guid}",)).fetchone()

    def test_a_member_that_needs_its_owner_is_not_ok(self):
        self._says("CONNECTED")
        self._sync()
        good = self._item()
        self.assertEqual(good["status"], "ok")
        for said in ("PREVENTED", "DENIED", "REJECTED", "LOCKED", "IMPEDED",
                     "RECONNECTED", "IMPORTED", "EXPIRED", "IMPAIRED"):
            with self.subTest(status=said):
                self._says(said)
                self._sync()
                now = self._item()
                self.assertTrue(link_alert._is_link_issue(now["status"]))
                # the old balance is not passed off as a fresh one, and a
                # linked backup serves in its place
                self.assertEqual(now["updated_at"], good["updated_at"])
                self.assertEqual(now["last_ok"], good["last_ok"])
                self.assertFalse(links._healthy({
                    "status": now["status"], "aggregator": "mx",
                    "updated_at": now["updated_at"]}))
                self.assertEqual(self._item("MBR-2")["status"], "ok")

    def test_a_member_mx_is_still_working_on_stays_ok(self):
        for said in (None, "CONNECTED", *BETWEEN):
            with self.subTest(status=said):
                self._says(said)
                self._sync()
                self.assertEqual(self._item()["status"], "ok")

    def test_a_member_mx_gets_nothing_from_any_more_is_not_ok(self):
        self._says("CONNECTED")
        self._sync()
        good = self._item()
        for said in ("DISCONNECTED", "DISCONTINUED", "CLOSED"):
            with self.subTest(status=said):
                self._says(said)
                self._sync()
                now = self._item()
                self.assertTrue(link_alert._is_link_issue(now["status"]))
                # a new sign-in is not what is missing
                self.assertNotEqual(now["status"], mx.SIGN_IN_NEEDED)
                self.assertEqual(now["updated_at"], good["updated_at"])
                self.assertEqual(now["last_ok"], good["last_ok"])
                self.assertIsNotNone(now["resync_from"])
        self._says("CONNECTED")
        self._sync()
        self.assertEqual(self._item()["status"], "ok")

    def test_a_waiting_member_waits_until_mx_says_it_is_connected(self):
        self._says("CONNECTED")
        self._sync()
        good = self._item()
        for broken in ("EXPIRED", "DISCONNECTED"):
            self._says(broken)
            self._sync()
            waiting = self._item()
            for said in (None, *BETWEEN):
                with self.subTest(was=broken, now=said):
                    self._says(said)
                    self._sync()
                    self.assertEqual(self._item(), waiting)
                    self.assertEqual(waiting["last_ok"], good["last_ok"])
        self._says("CONNECTED")
        self._sync()
        now = self._item()
        self.assertEqual(now["status"], "ok")
        self.assertIsNone(now["resync_from"])
        self.assertGreater(now["last_ok"], good["last_ok"])

    def test_a_failed_pull_does_not_forget_who_is_waiting(self):
        for code in (503, 401):
            with self.subTest(code=code):
                self._says("DENIED")
                self._sync()

                def down(req):
                    return httpx.Response(code, json={})
                with self.assertRaises(httpx.HTTPStatusError):
                    mx.sync(self.conn, transport=_routed(down))
                self.assertNotEqual(self._item("MBR-2")["status"], "ok")
                self._says("CHALLENGED")
                self._sync()
                self.assertEqual(self._item()["status"], mx.SIGN_IN_NEEDED)
                self.assertEqual(self._item("MBR-2")["status"], "ok")

    def test_an_unanswered_members_call_leaves_the_status_as_it_was(self):
        self._says("DENIED")
        self._sync()
        self.members_down = True
        self._sync()
        self.assertTrue(link_alert._is_link_issue(self._item()["status"]))
        self.assertEqual(self._item("MBR-2")["status"], "ok")

    def test_the_days_it_was_down_are_fetched_after_the_repair(self):
        self._both_members_hold_rows()
        self._says("DENIED")
        self._sync()
        self._sync()
        today = dt.date.today()
        routine = today - dt.timedelta(days=mx.ROUTINE_PULL_DAYS)
        self.assertEqual(self.asked[1:], [routine, routine])
        # the break was fifty days ago
        broke = today - dt.timedelta(days=50)
        self.conn.execute("UPDATE items SET resync_from=%s "
                          "WHERE id='mx-MBR-1' AND resync_from IS NOT NULL",
                          (broke,))
        self._says("CONNECTED")
        self._sync()
        self.assertEqual(self.asked[-1], broke)
        self.assertEqual(self._item()["status"], "ok")
        self._sync()
        self.assertEqual(self.asked[-1], routine)

    def _both_members_hold_rows(self):
        """So the routine window applies to the pulls that follow."""
        self.pl["GET /users/USR-1/transactions"]["transactions"].append(
            {"guid": "TRN-9", "account_guid": "ACT-9", "amount": 7.0,
             "type": "DEBIT", "transacted_at": "2026-07-10T12:00:00Z",
             "description": "TEA", "status": "POSTED"})
        self._sync()

    def test_a_pull_during_the_repair_does_not_spend_the_days_owed(self):
        self._both_members_hold_rows()
        today = dt.date.today()
        broke = today - dt.timedelta(days=50)
        for said in (None, *BETWEEN):
            with self.subTest(status=said):
                self._says("DENIED")
                self._sync()
                self.conn.execute("UPDATE items SET resync_from=%s "
                                  "WHERE id='mx-MBR-1'", (broke,))
                self._says(said)
                self._sync()
                self.assertEqual(self._item()["resync_from"], broke)
                self._says("CONNECTED")
                self._sync()
                self.assertEqual(self.asked[-1], broke)
                self.assertIsNone(self._item()["resync_from"])

    def _repaired(self, **said):
        """A member fifty days down, signed in to again, pulled once."""
        self._both_members_hold_rows()
        broke = dt.date.today() - dt.timedelta(days=50)
        self._says("DENIED")
        self._sync()
        self.conn.execute("UPDATE items SET resync_from=%s "
                          "WHERE id='mx-MBR-1'", (broke,))
        self._says("CONNECTED")
        self.pl["GET /users/USR-1/members"]["members"][0].update(said)
        self._sync()
        self.assertEqual(self._item()["status"], "ok")
        return broke

    def test_a_signed_in_bank_mx_has_not_read_yet_still_owes_its_days(self):
        old = dt.date.today() - dt.timedelta(days=50)
        for said in ({"successfully_aggregated_at": f"{old}T08:00:00Z"},
                     {"successfully_aggregated_at": None,
                      "is_being_aggregated": True}):
            with self.subTest(said=said):
                broke = self._repaired(**said)
                self.assertEqual(self._item()["resync_from"], broke)
                self.pl["GET /users/USR-1/members"]["members"][0].update(
                    successfully_aggregated_at=f"{dt.date.today()}T08:00:00Z",
                    is_being_aggregated=False)
                self._sync()
                self.assertEqual(self.asked[-1], broke)
                self.assertIsNone(self._item()["resync_from"])

    def test_an_unanswered_members_call_settles_no_owed_days(self):
        old = dt.date.today() - dt.timedelta(days=50)
        broke = self._repaired(
            successfully_aggregated_at=f"{old}T08:00:00Z")
        self.members_down = True
        self._sync()
        self.assertEqual(self._item()["resync_from"], broke)

    def test_an_unanswered_members_call_keeps_the_bank_names(self):
        self._sync()
        self.members_down = True
        self._sync()
        self.assertEqual(
            {r["institution_name"] for r in self.conn.execute(
                "SELECT institution_name FROM items "
                "WHERE aggregator='mx'").fetchall()},
            {"Demo Credit Union", "Bank Two"})

    def test_a_refused_key_is_said_when_every_bank_is_waiting(self):
        for m in self.pl["GET /users/USR-1/members"]["members"]:
            m["connection_status"] = "DENIED"
        self._sync()
        with self.assertRaises(ValueError) as e:      # shown as it stands
            mx.sync(self.conn, transport=_routed(
                lambda req: httpx.Response(401, json={})))
        self.assertIn("refused the saved API key", str(e.exception))
        said = self.conn.execute(
            "SELECT DISTINCT ON (item_id) item_id, error FROM sync_log "
            "ORDER BY item_id, id DESC").fetchall()
        self.assertEqual({r["item_id"] for r in said},
                         {"mx-MBR-1", "mx-MBR-2"})
        for r in said:
            self.assertIn("refused the saved API key", r["error"])
        self.assertEqual(self._item()["status"], mx.SIGN_IN_NEEDED)

    def test_a_key_refused_before_any_bank_is_linked_is_said_too(self):
        with self.assertRaises(ValueError) as e:
            mx.sync(self.conn, transport=_routed(
                lambda req: httpx.Response(401, json={})))
        self.assertIn("refused the saved API key", str(e.exception))

    def test_rows_mx_reads_after_the_sign_in_are_not_lost(self):
        """The pull that first sees the bank connected can run before MX
        has read the days it was down; they come with a later one."""
        today = dt.date.today()
        old = today - dt.timedelta(days=50)
        member = self.pl["GET /users/USR-1/members"]["members"][0]
        self._repaired(successfully_aggregated_at=f"{old}T08:00:00Z",
                       is_being_aggregated=True)
        missed = today - dt.timedelta(days=40)
        feed = self.pl["GET /users/USR-1/transactions"]["transactions"]
        feed.append({"guid": "TRN-40", "account_guid": "ACT-1",
                     "amount": 9.0, "type": "DEBIT", "status": "POSTED",
                     "transacted_at": f"{missed}T12:00:00Z",
                     "description": "TEA"})
        member.update(successfully_aggregated_at=f"{today}T08:00:00Z",
                      is_being_aggregated=False)

        def handler(req):
            key = f"{req.method} {req.url.path}"
            body = self.pl[key]
            if key.endswith("/transactions"):      # as MX does, by date
                body = {**body, "transactions": [
                    t for t in feed
                    if t["transacted_at"][:10] >= req.url.params["from_date"]
                ]}
            return httpx.Response(200, json=body)
        mx.sync(self.conn, transport=_routed(handler))
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM transactions WHERE id='mx:TRN-40'").fetchone())
        self.assertIsNone(self._item()["resync_from"])

    def test_a_bank_brought_back_owes_its_gap_when_members_do_not_answer(self):
        self._both_members_hold_rows()
        self.conn.execute(
            "UPDATE items SET status='archived', archived_at=%s "
            "WHERE id='mx-MBR-1'",
            (dt.date.today() - dt.timedelta(days=60),))
        owed = dt.date.fromisoformat(
            mx.reconnect(self.conn, "mx-MBR-1")["resync_from"])
        self.members_down = True
        self._sync()
        self.assertEqual(self.asked[-1], owed)
        self.assertEqual(self._item()["resync_from"], owed)
        self.members_down = False
        self._sync()
        self.assertEqual(self.asked[-1], owed)
        self.assertIsNone(self._item()["resync_from"])

    def test_a_bank_brought_back_owes_its_gap_until_it_is_connected(self):
        self._both_members_hold_rows()
        away = dt.date.today() - dt.timedelta(days=60)
        self.conn.execute(
            "UPDATE items SET status='archived', archived_at=%s "
            "WHERE id='mx-MBR-1'", (away,))
        owed = dt.date.fromisoformat(
            mx.reconnect(self.conn, "mx-MBR-1")["resync_from"])
        self._says("UPDATED")
        self._sync()
        self.assertEqual(self._item()["resync_from"], owed)
        self._says("CONNECTED")
        self._sync()
        self.assertEqual(self.asked[-1], owed)
        self.assertIsNone(self._item()["resync_from"])

    def test_the_days_owed_start_at_the_last_refresh_mx_made(self):
        # MX calls a member disconnected only after weeks without one
        self._both_members_hold_rows()
        last = dt.date.today() - dt.timedelta(days=40)
        member = self.pl["GET /users/USR-1/members"]["members"][0]
        for told, start in ((f"{last}T08:00:00Z", last),
                            (None, dt.date.today()),
                            ("not a date", dt.date.today())):
            with self.subTest(told=told):
                self.conn.execute("UPDATE items SET resync_from=NULL")
                member["successfully_aggregated_at"] = told
                self._says("DISCONNECTED")
                self._sync()
                self.assertEqual(self._item()["resync_from"],
                                 start - mx.RESYNC_OVERLAP)

    def test_a_disconnected_member_stays_disconnected(self):
        self._sync()
        self.conn.execute("UPDATE items SET status='archived' "
                          "WHERE id='mx-MBR-1'")
        self._says("DENIED")
        self._sync()
        self.assertEqual(self._item()["status"], "archived")

    def test_the_owner_is_told_once(self):
        tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        accept_recipient_invite(tid, "me@x.dev")
        self._sync()
        real = mx.sync

        def sweep():
            with mock.patch.object(
                    mx, "sync", lambda conn: real(
                        conn, transport=self._transport())), \
                 mock.patch("oikonome.web.report.send") as send, \
                 mock.patch("oikonome.notify.push.send_tenant"), \
                 mock.patch("oikonome.notify.push_native.send_tenant"):
                worker.sync_tenant(tid)
            return send.call_args.args[0] if send.called else None
        self.assertIsNone(sweep())
        self._says("DENIED")
        self.assertIn("needs attention", sweep() or "")
        self.assertIsNone(sweep())
        # a sign-in started and not finished is no recovery, and the next
        # refusal no new break
        for said in ("CHALLENGED", "EXPIRED", "DEGRADED", "DISCONNECTED",
                     "UPDATED"):
            self._says(said)
            self.assertIsNone(sweep(), said)
        self._says("CONNECTED")
        self.assertIn("reconnected", sweep() or "")


class MxFirstPullTests(unittest.TestCase):
    """How far back a pull asks. MX takes one start date for every bank, so
    one account decides it for all of them: an account whose history was
    never fetched must deepen it, and one that never has any must not."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        _save_creds(self.conn)
        self.pl = copy.deepcopy(PAYLOAD)
        self.accounts = self.pl["GET /users/USR-1/accounts"]["accounts"]
        self.txns = self.pl["GET /users/USR-1/transactions"]["transactions"]
        self.members = self.pl["GET /users/USR-1/members"]["members"]
        self.asked: list[dt.date] = []
        today = dt.date.today()
        self.deep = today - dt.timedelta(days=mx.FIRST_PULL_DAYS)
        self.routine = today - dt.timedelta(days=mx.ROUTINE_PULL_DAYS)

    def _sync(self, **kw):
        """The dates this pull asked from."""
        self.asked.clear()

        def handler(req):
            key = f"{req.method} {req.url.path}"
            if key.endswith("/transactions"):
                self.asked.append(dt.date.fromisoformat(
                    req.url.params["from_date"]))
            body = self.pl.get(key)
            return httpx.Response(200 if body else 404, json=body or {})
        mx.sync(self.conn, transport=_routed(handler), **kw)
        return list(self.asked)

    def _account(self, guid, member="MBR-1", type_="SAVINGS"):
        self.accounts.append(
            {"guid": guid, "member_guid": member, "name": guid,
             "type": type_, "balance": 5.0, "currency_code": "USD"})

    def _row(self, guid, account):
        self.txns.append(
            {"guid": guid, "account_guid": account, "amount": 7.0,
             "type": "DEBIT", "transacted_at": "2026-07-10T12:00:00Z",
             "description": "TEA", "status": "POSTED"})

    def _stored(self, guid):
        return self.conn.execute("SELECT 1 FROM transactions WHERE id=%s",
                                 (f"mx:{guid}",)).fetchone() is not None

    def test_a_new_account_at_a_known_bank_gets_its_history(self):
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])
        self._account("ACT-9")
        self._row("TRN-9", "ACT-9")
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_an_account_without_rows_does_not_keep_every_pull_deep(self):
        self.members.append({"guid": "MBR-2", "name": "Loan Servicer"})
        self._account("ACT-9", "MBR-2", "MORTGAGE")
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_the_first_row_of_an_empty_account_brings_its_history(self):
        self._account("ACT-9")
        self._sync()
        self._row("TRN-9", "ACT-9")
        self.assertEqual(self._sync(), [self.routine, self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_a_disconnected_bank_does_not_keep_every_pull_deep(self):
        self.members.append({"guid": "MBR-2", "name": "Second Bank"})
        self._account("ACT-9", "MBR-2")
        self._row("TRN-9", "ACT-9")
        self._sync()
        self.conn.execute(
            "DELETE FROM transactions WHERE account_id='mx-ACT-9'")
        self.conn.execute("DELETE FROM accounts WHERE id='mx-ACT-9'")
        self.conn.execute(
            "UPDATE items SET status='archived' WHERE id='mx-MBR-2'")
        self.assertEqual(self._sync(), [self.routine])
        self.assertFalse(self._stored("TRN-9"))

    def test_a_first_pull_that_stopped_halfway_is_owed_again(self):
        with mock.patch.object(mx, "upsert_transactions",
                               side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                self._sync()
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_an_account_mx_stops_listing_does_not_keep_every_pull_deep(self):
        self._sync()
        self._account("ACT-9")
        self._row("TRN-9", "ACT-9")
        with mock.patch.object(mx, "upsert_transactions",
                               side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                self._sync()
        gone, row = self.accounts.pop(), self.txns.pop()
        self.assertEqual(self._sync(), [self.routine])
        # listed again, it is still owed its history
        self.accounts.append(gone)
        self.txns.append(row)
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_rows_that_come_while_mx_still_reads_the_bank_do_not_settle(self):
        self.members[0]["is_being_aggregated"] = True
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.deep])
        self.members[0]["is_being_aggregated"] = False
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_a_bank_mx_never_stops_reading_is_pulled_deep_for_a_day(self):
        self.members[0]["is_being_aggregated"] = True
        self._sync()
        self.conn.execute(
            "UPDATE items SET raw = replace(raw::text, %s, %s)::jsonb",
            (str(dt.date.today()),
             str(dt.date.today() - dt.timedelta(days=2))))
        self.assertEqual(self._sync(), [self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_a_shallow_pull_does_not_count_as_the_first_one(self):
        self._sync(since=self.routine)
        self.assertEqual(self._sync(), [self.deep])

    def test_a_bank_stored_before_the_marks_is_not_pulled_whole_again(self):
        self._account("ACT-9")
        self._sync()
        self.conn.execute("UPDATE items SET raw='{}'")
        self.assertEqual(self._sync(), [self.routine])
        # its account without a row still waits for the first one
        self._row("TRN-9", "ACT-9")
        self.assertEqual(self._sync(), [self.routine, self.deep])
        self.assertEqual(self._sync(), [self.routine])

    def test_rows_of_an_account_mx_did_not_list_wait_for_it(self):
        self._sync()
        self.txns.insert(0, {
            "guid": "TRN-9", "account_guid": "ACT-9", "amount": 7.0,
            "type": "DEBIT", "transacted_at": "2026-07-10T12:00:00Z",
            "description": "TEA", "status": "POSTED"})
        self._row("TRN-10", "ACT-1")
        self._sync()
        self.assertTrue(self._stored("TRN-10"))
        self.assertFalse(self._stored("TRN-9"))
        self._account("ACT-9")
        self.assertEqual(self._sync(), [self.deep])
        self.assertTrue(self._stored("TRN-9"))


class MxStoredFieldsTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        _save_creds(self.conn)
        self.pl = copy.deepcopy(PAYLOAD)

    def _sync(self):
        def handler(req):
            body = self.pl.get(f"{req.method} {req.url.path}")
            return httpx.Response(200 if body else 404, json=body or {})
        mx.sync(self.conn, transport=_routed(handler))

    def test_only_known_fields_of_an_mx_record_are_stored(self):
        self.pl["GET /users/USR-1/accounts"]["accounts"][0].update(
            insured_name="Robin Example", routing_number="000000000",
            property_address="1 Example Road", some_new_field="x",
            credit_limit=900.0)
        self.pl["GET /users/USR-1/transactions"]["transactions"][0].update(
            payee_address="1 Example Road", some_new_field="x",
            original_description="COFFEE 1")
        self._sync()
        acct = self.conn.execute(
            "SELECT raw, mask FROM accounts WHERE id='mx-ACT-1'").fetchone()
        self.assertEqual(set(acct["raw"]), {
            "guid", "member_guid", "name", "type", "balance",
            "currency_code", "credit_limit"})
        self.assertEqual(acct["mask"], "1234")
        txn = self.conn.execute(
            "SELECT raw FROM transactions WHERE id='mx:TRN-1'").fetchone()
        self.assertEqual(set(txn["raw"]), {
            "guid", "account_guid", "amount", "type", "transacted_at",
            "description", "original_description", "status",
            "top_level_category"})

    def test_a_closed_card_or_loan_still_owes_its_balance(self):
        accounts = self.pl["GET /users/USR-1/accounts"]["accounts"]
        accounts[1]["is_closed"] = True
        accounts.append(
            {"guid": "ACT-3", "member_guid": "MBR-1", "name": "Car loan",
             "type": "LOAN", "balance": 3000.0, "is_closed": True})
        # a card MX files as something else, corrected by the household
        accounts.append(
            {"guid": "ACT-4", "member_guid": "MBR-1", "name": "Store card",
             "type": "SAVINGS", "balance": 70.0, "is_closed": True})
        self._sync()
        self.conn.execute("UPDATE accounts SET type='credit', "
                          "type_user_set=TRUE WHERE id='mx-ACT-4'")
        self._sync()
        self.assertEqual(
            {r["id"]: r["balance_current"] for r in self.conn.execute(
                "SELECT id, balance_current FROM accounts "
                "WHERE id LIKE 'mx-%' AND id <> 'mx-ACT-1'").fetchall()},
            {"mx-ACT-2": 250.0, "mx-ACT-3": 3000.0, "mx-ACT-4": 70.0})

    def test_a_closed_account_keeps_its_history_and_no_balance(self):
        self._sync()
        acct = self.pl["GET /users/USR-1/accounts"]["accounts"][0]
        acct.update(is_closed=True, available_balance=1000.0)
        self._sync()
        row = self.conn.execute(
            "SELECT balance_current, balance_available, "
            "(SELECT count(*) FROM transactions t "
            " WHERE t.account_id = a.id AND t.removed = 0) AS n "
            "FROM accounts a WHERE id='mx-ACT-1'").fetchone()
        self.assertIsNone(row["balance_current"])
        self.assertIsNone(row["balance_available"])
        self.assertEqual(row["n"], 2)
        acct["is_closed"] = False
        self._sync()
        self.assertEqual(self.conn.execute(
            "SELECT balance_current FROM accounts WHERE id='mx-ACT-1'"
            ).fetchone()["balance_current"], 1000.0)


if __name__ == "__main__":
    unittest.main()
