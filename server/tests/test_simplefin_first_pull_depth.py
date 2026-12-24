"""A NEW institution under an already-connected SimpleFIN bridge gets one
deep first pull.

One bridge token returns every institution the user added at
bridge.simplefin.org — a bank added there later simply appears in the next
routine payload, with no claim/reconnect on our side. If that first
appearance were fetched with the routine 30-day window, everything older
would never be fetched by anything, ever (net worth history and spend
totals silently truncated). So sync() re-fetches ONCE with the first-pull
window when the payload carries an org it has never seen; routine syncs of
known orgs keep the shallow window and make a single request.
"""

import datetime as dt
import json
import unittest
from unittest import mock

import httpx

from oikonome.sync import simplefin

from .util import make_db, write_config

ORG_A = {"name": "Demo Bank"}
ORG_B = {"name": "Late Added Bank"}


def _acct(acct_id: str, org: dict, txn_id: str, posted: int) -> dict:
    return {"id": acct_id, "name": f"{org['name']} Checking ({acct_id[-4:]})",
            "currency": "USD", "balance": "100.00", "org": org,
            "transactions": [
                {"id": txn_id, "posted": posted, "amount": "-5.00",
                 "description": "COFFEE", "payee": "Coffee"}]}


def _ts(day: dt.date) -> int:
    return int(dt.datetime.combine(day, dt.time.min,
                                   dt.timezone.utc).timestamp())


class _Bridge:
    """Mock bridge that records every requested start-date and can grow a
    second institution between calls."""

    def __init__(self):
        self.orgs = [ORG_A]
        self.empty: set[str] = set()     # banks whose rows are not ready
        self.extra: list[dict] = []      # more accounts, as sent
        self.requests: list[dt.date | None] = []

    def transport(self):
        def handler(request):
            raw = request.url.params.get("start-date")
            self.requests.append(
                dt.datetime.fromtimestamp(int(raw), dt.timezone.utc).date()
                if raw else None)
            accounts = []
            for i, org in enumerate(self.orgs):
                posted = _ts(dt.date.today() - dt.timedelta(days=60))
                accounts.append(_acct(f"acct-{i}00{i}", org,
                                      f"t{i}-{len(self.requests)}", posted))
                if org["name"] in self.empty:
                    accounts[-1]["transactions"] = []
            accounts += self.extra
            return httpx.Response(200, text=json.dumps(
                {"errors": [], "accounts": accounts}))
        return httpx.MockTransport(handler)


class FirstPullDepthTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)
        self.bridge = _Bridge()

    def tearDown(self):
        self.conn.close()

    def _sync(self, days: int, scheduled: bool = True):
        return simplefin.sync(
            self.conn, "sfin-demo", "https://u:p@bridge.test/simplefin",
            since=dt.date.today() - dt.timedelta(days=days),
            transport=self.bridge.transport(), scheduled=scheduled)

    def test_claim_depth_pull_makes_a_single_request(self):
        # the claim-time call sites already ask for the first-pull window —
        # no re-fetch even though every org is brand new
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.assertEqual(self.bridge.requests, [
            dt.date.today() - dt.timedelta(days=simplefin.FIRST_PULL_DAYS)])

    def test_routine_sync_of_known_orgs_stays_shallow(self):
        self._sync(simplefin.FIRST_PULL_DAYS)      # initial claim-depth pull
        self.bridge.requests.clear()
        self._sync(30)                             # routine hourly window
        self.assertEqual(self.bridge.requests,
                         [dt.date.today() - dt.timedelta(days=30)])

    def test_new_org_in_a_routine_sync_triggers_one_deep_refetch(self):
        self._sync(simplefin.FIRST_PULL_DAYS)      # bridge starts with org A
        self.bridge.orgs.append(ORG_B)             # user adds a bank later
        self.bridge.requests.clear()
        self._sync(30)
        # shallow probe first, then exactly one deep re-fetch
        self.assertEqual(self.bridge.requests, [
            dt.date.today() - dt.timedelta(days=30),
            dt.date.today() - dt.timedelta(days=simplefin.FIRST_PULL_DAYS)])
        # the new org's child item and its transactions actually landed
        self.assertIsNotNone(self.conn.execute(
            "SELECT 1 FROM items WHERE aggregator='simplefin-org' "
            "AND institution_name=%s", (ORG_B["name"],)).fetchone())
        n = self.conn.execute(
            "SELECT COUNT(*) AS n FROM transactions "
            "WHERE account_id LIKE 'acct-1%'").fetchone()["n"]
        self.assertGreater(n, 0)
        # and the pull after THAT is shallow again — the depth is one-time
        self.bridge.requests.clear()
        self._sync(30)
        self.assertEqual(self.bridge.requests,
                         [dt.date.today() - dt.timedelta(days=30)])

    def test_archived_org_does_not_retrigger_the_deep_pull(self):
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.bridge.orgs.append(ORG_B)
        self._sync(30)                             # org B claimed deep once
        # user disconnects org B; its data keeps arriving in the payload
        self.conn.execute(
            "UPDATE items SET status='archived' WHERE "
            "aggregator='simplefin-org' AND institution_name=%s",
            (ORG_B["name"],))
        self.bridge.requests.clear()
        self._sync(30)
        self.assertEqual(self.bridge.requests,
                         [dt.date.today() - dt.timedelta(days=30)])

    SHALLOW = property(lambda self: dt.date.today() - dt.timedelta(days=30))
    DEEP = property(lambda self: dt.date.today() - dt.timedelta(
        days=simplefin.FIRST_PULL_DAYS))

    def _again(self) -> list:
        """What the next routine sync asks the bridge for."""
        self.bridge.requests.clear()
        self._sync(30)
        return list(self.bridge.requests)

    def test_a_first_pull_that_failed_to_store_is_made_again_in_full(self):
        with mock.patch.object(simplefin, "upsert_transactions",
                               side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                self._sync(simplefin.FIRST_PULL_DAYS)
        self.assertEqual(self._again(), [self.SHALLOW, self.DEEP])
        self.assertEqual(self._again(), [self.SHALLOW])

    def test_a_bank_whose_rows_come_late_still_gets_its_history(self):
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.bridge.orgs.append(ORG_B)
        self.bridge.empty.add(ORG_B["name"])
        self.assertEqual(self._again(), [self.SHALLOW, self.DEEP])
        # nothing to fetch yet: a bank with no rows must not double every
        # hourly pull for as long as it stays empty
        self.assertEqual(self._again(), [self.SHALLOW])
        self.assertEqual(self._again(), [self.SHALLOW])
        self.bridge.empty.clear()
        self.assertEqual(self._again(), [self.SHALLOW, self.DEEP])
        self.assertEqual(self._again(), [self.SHALLOW])

    def test_a_new_account_at_a_known_bank_gets_its_history(self):
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.bridge.extra.append(_acct(
            "acct-2002", ORG_A, "late",
            _ts(dt.date.today() - dt.timedelta(days=60))))
        self.assertEqual(self._again(), [self.SHALLOW, self.DEEP])
        self.assertEqual(self._again(), [self.SHALLOW])

    def test_a_new_account_at_a_disconnected_bank_asks_for_nothing(self):
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.conn.execute("UPDATE items SET status='archived' "
                          "WHERE aggregator='simplefin-org'")
        self.bridge.extra.append(_acct(
            "acct-2002", ORG_A, "late",
            _ts(dt.date.today() - dt.timedelta(days=60))))
        self.assertEqual(self._again(), [self.SHALLOW])
        self.assertEqual(self._again(), [self.SHALLOW])

    def _quiet_bank(self):
        """A bank whose account was empty at its first pull and has since
        been sent one row, older than the routine window; the bridge sends
        only rows from the day asked for on."""
        self._sync(simplefin.FIRST_PULL_DAYS)
        self.bridge.orgs.append(ORG_B)
        self.bridge.empty.add(ORG_B["name"])
        self._sync(30)
        self.failing = lambda start: None
        real = self.bridge.transport

        def transport():
            def handler(request):
                body = json.loads(real().handler(request).content)
                refused = self.failing(self.bridge.requests[-1])
                if refused:
                    return httpx.Response(refused, text="no")
                start = int(request.url.params.get("start-date") or 0)
                for a in body["accounts"]:
                    a["transactions"] = [t for t in a["transactions"]
                                         if t["posted"] >= start]
                return httpx.Response(200, text=json.dumps(body))
            return httpx.MockTransport(handler)
        self.bridge.transport = transport
        self.bridge.empty.clear()

    def _days_pass(self, days):
        """The last look, and any turn noted, were `days` ago."""
        self.conn.execute(
            "UPDATE items SET raw = jsonb_set(raw, '{first_pull_looked}', "
            "to_jsonb(((raw->>'first_pull_looked')::date - %s)::text)) "
            "WHERE raw ? 'first_pull_looked'", (days,))
        self.conn.execute("UPDATE items SET raw = raw - 'turn_taken_at'")

    def _late_row(self):
        return self.conn.execute(
            "SELECT 1 FROM transactions WHERE account_id='acct-1001'"
        ).fetchone()

    def test_an_empty_account_is_looked_at_in_full_once_a_week(self):
        # its rows can all be older than the routine window when they come
        self._quiet_bank()
        self.assertEqual(self._again(), [self.SHALLOW],
                         "looked at in full a moment ago")
        self._days_pass(7)
        self.assertEqual(self._again(), [self.DEEP],
                         "the look is that hour's one request")
        self.assertIsNotNone(self._late_row())
        self.assertEqual(self._again(), [self.SHALLOW])

    def test_a_failed_look_costs_no_pull_and_no_extra_request(self):
        self._quiet_bank()
        self._days_pass(7)
        self.failing = lambda start: 500 if start == self.DEEP else None
        self.assertEqual(self._again(), [self.DEEP, self.SHALLOW])
        self.assertEqual({r["status"] for r in self.conn.execute(
            "SELECT status FROM items WHERE starts_with(id, 'sfin-demo')")},
            {"ok"})
        day = [r for _ in range(23) for r in self._again()]
        self.assertEqual(day, [self.SHALLOW] * 22,
                         "24 requests in 24 hours, one of them the look")
        self._days_pass(1)
        self.failing = lambda start: None
        self.assertEqual(self._again(), [self.DEEP], "asked again next day")
        self.assertIsNotNone(self._late_row())

    def test_a_persons_own_sync_is_made_in_the_hour_given_up(self):
        self._quiet_bank()
        self._days_pass(7)
        self.failing = lambda start: 500 if start == self.DEEP else None
        self._sync(30)
        self.bridge.requests.clear()
        self._sync(30, scheduled=False)
        self.assertEqual(self.bridge.requests, [self.SHALLOW])
        self.assertEqual(self._again(), [],
                         "the scheduled pull still gives its turn up")

    def test_only_the_hourly_sweep_says_nobody_asked(self):
        import asyncio

        from oikonome.jobs import worker
        tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        self._quiet_bank()
        asked = []

        def pull(*a, scheduled=False, **kw):
            asked.append(scheduled)
            if len(asked) == 1:
                worker._nudge_sync(self.conn)
            return {"transactions": 0}
        with mock.patch.object(worker.simplefin, "sync", pull), \
                mock.patch.object(worker, "_tenant_ids", return_value=[tid]), \
                mock.patch.object(worker, "SYNC_BUCKETS", 1):
            asyncio.run(worker.sync_all({}))
            self.assertEqual(asked, [True, False],
                             "a press during the sweep is answered by a "
                             "pull that is made")
            worker.sync_tenant(tid)
            asyncio.run(worker.sync_all_now({}))
        self.assertEqual(asked[2:], [False, False])

    def test_a_refused_look_makes_no_second_request(self):
        self._quiet_bank()
        for code in (403, 429):
            with self.subTest(code=code):
                self._days_pass(7)
                self.failing = lambda start: code
                self.bridge.requests.clear()
                with self.assertRaises(httpx.HTTPStatusError):
                    self._sync(30)
                self.assertEqual(self.bridge.requests, [self.DEEP])

    def test_a_bank_gone_from_the_bridge_is_not_looked_for_every_hour(self):
        self._quiet_bank()
        self._days_pass(7)
        self.bridge.orgs.pop()
        self.assertEqual(self._again(), [self.DEEP])
        self.assertEqual(self._again(), [self.SHALLOW])


if __name__ == "__main__":
    unittest.main()
