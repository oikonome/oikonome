"""A failing connection is not one kind of thing.

Read as one thing, every non-'ok' status reaches the clients the same way
— red, "sync failing", and a Link update-mode button. Plaid documents an
institution outage as transient and self-clearing; only a second group
of states needs the person to sign in again. Offering re-auth for a bank
that is merely down produces a button that appears to work, which is how
a warning stops meaning anything.
"""

import datetime as dt
import json
import unittest
import unittest.mock

import httpx

from oikonome.sync import base as sync_base
from oikonome.sync import plaid, simplefin
from oikonome.web.pages import _connections

from .util import make_db, write_config

ACCOUNTS = {"accounts": [], "item": {"item_id": "it-p"}}
EMPTY_SYNC = {"added": [], "modified": [], "removed": [],
              "next_cursor": "c1", "has_more": False}


class StatusMeaningTests(unittest.TestCase):
    def test_an_institution_outage_is_retrying_not_broken(self):
        for code in ("INSTITUTION_DOWN", "INSTITUTION_NOT_RESPONDING",
                     "INSTITUTION_NOT_AVAILABLE", "PLANNED_MAINTENANCE"):
            self.assertEqual(plaid.status_kind(f"error:{code}"), "retrying",
                             code)

    def test_only_a_person_can_fix_these(self):
        for code in ("ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION",
                     "PENDING_DISCONNECT", "USER_PERMISSION_REVOKED"):
            self.assertEqual(plaid.status_kind(f"error:{code}"), "reauth",
                             code)

    def test_a_refusal_by_another_feed_is_an_expired_sign_in_too(self):
        # what an MX bank, a SimpleFIN token and a Coinbase key store
        self.assertEqual(plaid.status_kind("error:LoginRequired"), "reauth")
        # MX has lost the bank: a sign-in is not what expired
        self.assertEqual(plaid.status_kind("error:ConnectionLost"),
                         "attention")

    def test_another_feeds_short_outage_is_retrying_too(self):
        # SimpleFIN and MX store the class of the error
        for name in ("ConnectTimeout", "ReadTimeout", "ConnectError",
                     "RemoteProtocolError", "HTTPStatusError"):
            self.assertEqual(plaid.status_kind(f"error:{name}"), "retrying",
                             name)
        # the whole MX key refused
        self.assertEqual(plaid.status_kind("login_required"), "reauth")

    def test_the_webhook_receivers_own_words_classify_too(self):
        """The receiver stores 'pending_expiration'/'revoked'/
        'new_accounts', not error codes — one function must read both
        vocabularies or the clients end up re-deriving it."""
        self.assertEqual(plaid.status_kind("pending_expiration"), "reauth")
        self.assertEqual(plaid.status_kind("pending_disconnect"), "reauth")
        self.assertEqual(plaid.status_kind("revoked"), "reauth")
        self.assertEqual(plaid.status_kind("new_accounts"), "reauth")

    def test_a_released_item_is_gone_not_fixable(self):
        self.assertEqual(plaid.status_kind("reaped"), "gone")
        self.assertEqual(plaid.status_kind("error:ITEM_NOT_FOUND"), "gone")

    def test_healthy_is_healthy_and_an_unknown_code_still_surfaces(self):
        self.assertEqual(plaid.status_kind(None), "ok")
        self.assertEqual(plaid.status_kind("ok"), "ok")
        # deliberately NOT 'ok': a code Plaid adds later must show up as
        # something rather than silently read as working
        self.assertEqual(plaid.status_kind("error:SOME_NEW_CODE"),
                         "attention")


class ConnectionsPayloadTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        sync_base.upsert_item(self.conn, "it-p", "plaid", "Demo",
                              "access-prod-abc")

    def tearDown(self):
        self.conn.close()

    def _kind(self):
        return [r for r in _connections(self.conn)
                if r["id"] == "it-p"][0]["status_kind"]

    def test_the_payload_carries_the_meaning_not_just_the_code(self):
        self.conn.execute("UPDATE items SET status='error:INSTITUTION_DOWN' "
                          "WHERE id='it-p'")
        self.assertEqual(self._kind(), "retrying")
        self.conn.execute("UPDATE items SET status='error:ITEM_LOGIN_REQUIRED' "
                          "WHERE id='it-p'")
        self.assertEqual(self._kind(), "reauth")

    def _row(self, item="it-p"):
        return [r for r in _connections(self.conn) if r["id"] == item][0]

    def _shell(self, item, accounts=1):
        """A bank as a restored export leaves it: no credential, its
        accounts still under it."""
        sync_base.upsert_item(self.conn, item, "plaid", "Demo", None)
        self.conn.execute("UPDATE items SET status='restored' WHERE id=%s",
                          (item,))
        for i in range(accounts):
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type) "
                "VALUES (%s, %s, 'Checking', 'depository')",
                (f"{item}-a{i}", item))

    def test_a_restored_bank_asks_to_be_linked_again(self):
        # nothing will ever sync it: no poll clears the state, only a
        # fresh link does
        self.conn.execute("DELETE FROM items WHERE id='it-p'")
        self._shell("it-r")
        row = self._row("it-r")
        self.assertEqual(row["status"], "restored")
        self.assertEqual(row["status_kind"], "gone")
        self.assertTrue(row["needs_attention"])
        self.assertNotIn("no_token", row)

    def test_a_restored_bank_still_holding_accounts_is_not_history(self):
        # two logins at one bank come back from an export and one is linked
        # again: the other's accounts are still waiting for theirs
        self._shell("it-r")
        row = self._row("it-r")
        self.assertFalse(row["replaced"])
        self.assertTrue(row["needs_attention"])
        # one whose accounts all moved to the new link has nothing to ask
        self._shell("it-e", accounts=0)
        row = self._row("it-e")
        self.assertTrue(row["replaced"])
        self.assertFalse(row["needs_attention"])
        self.assertNotIn("bank feed", row["removed_text"])

    def test_another_feeds_restored_row_is_not_sent_to_a_bank_sign_in(self):
        # "gone" is answered with a new Plaid link, which cannot bring back
        # a bank that came through another feed
        self._shell("it-r")
        self.conn.execute("UPDATE items SET aggregator='mx' WHERE id='it-r'")
        row = self._row("it-r")
        self.assertEqual(row["status_kind"], "retrying")
        # and says what does bring it back
        self.assertIn("MX client_id and API key", row["repair_text"])
        self.conn.execute("UPDATE items SET aggregator='simplefin-org' "
                          "WHERE id='it-r'")
        self.assertIn("new setup token", self._row("it-r")["repair_text"])
        # an instance that takes no keys of a household's own
        with unittest.mock.patch.dict("os.environ",
                                      {"OIKONOME_HOSTED": "1"}):
            said = self._row("it-r")["repair_text"]
        self.assertIn("Connect a bank", said)
        self.assertNotIn("setup token", said)

    def _feed(self, agg, status, good_days_ago=None):
        """A connection of another feed, linked long ago."""
        self.conn.execute("DELETE FROM items WHERE id='it-f'")
        sync_base.upsert_item(self.conn, "it-f", agg, "Harbor Bank", "tok")
        self.conn.execute(
            "UPDATE items SET status=%s, linked_at=now() - interval "
            "'90 days' WHERE id='it-f'", (status,))
        self.conn.execute("DELETE FROM sync_log WHERE item_id='it-f'")
        if good_days_ago is not None:
            self.conn.execute(
                "INSERT INTO sync_log (item_id, ran_at, added) VALUES "
                "('it-f', now() - make_interval(days => %s), 0)",
                (good_days_ago,))
        return self._row("it-f")

    def test_an_outage_that_goes_on_for_days_stops_being_called_one(self):
        """A feed's error names no code, so a bridge that is down and one
        that refuses this household for good look the same for an hour. Only
        the first may ask for nothing."""
        for agg, status in (("simplefin", "error:HTTPStatusError"),
                            ("mx", "error:ReadTimeout"),
                            ("coinbase", "error:RuntimeError")):
            with self.subTest(agg):
                row = self._feed(agg, status, good_days_ago=0)
                self.assertEqual(row["status_kind"], "retrying")
                self.assertFalse(row["needs_attention"])
                self.assertIsNone(row["repair_text"])
                row = self._feed(agg, status, good_days_ago=10)
                self.assertEqual(row["status_kind"], "attention")
                self.assertTrue(row["needs_attention"])
                self.assertTrue(row["repair_text"])
        # one that never had a good pull is judged from when it was linked
        self.assertEqual(self._feed("mx", "error:ReadTimeout")["status_kind"],
                         "attention")

    def test_a_bridge_down_for_maintenance_is_not_a_broken_token(self):
        """A maintenance page (answered 200) and a reply too slow to finish
        are the bridge's trouble. Neither may ask at once for a new setup
        token, which would repair nothing."""
        page = httpx.MockTransport(lambda req: httpx.Response(
            200, text="<html>Down for maintenance</html>"))
        slow = httpx.MockTransport(lambda req: httpx.Response(
            200, json={"accounts": []}))
        for name, transport, deadline in (
                ("page", page, simplefin.FETCH_DEADLINE), ("slow", slow, -1.0)):
            with self.subTest(name):
                self._feed("simplefin", "ok", good_days_ago=0)
                with unittest.mock.patch.object(
                        simplefin, "FETCH_DEADLINE", deadline), \
                        self.assertRaises(httpx.TransportError):
                    simplefin.sync(self.conn, "it-f",
                                   "https://u:p@bridge.example.dev/simplefin",
                                   transport=transport)
                row = self._row("it-f")
                self.assertTrue(row["status"].startswith("error:"), row)
                self.assertEqual(row["status_kind"], "retrying")
                self.assertFalse(row["needs_attention"])
                self.assertIsNone(row["repair_text"])

    def test_a_broken_connection_with_no_button_says_its_repair(self):
        self.assertIn("setup token", self._feed(
            "simplefin", "error:LoginRequired", 0)["repair_text"])
        self.assertIn("API key", self._feed(
            "mx", "login_required", 0)["repair_text"])
        self.assertIsNone(self._feed("mx", "ok", 0)["repair_text"])
        # a Plaid bank has its button
        self.conn.execute("UPDATE items SET status='error:ITEM_LOGIN_REQUIRED'"
                          " WHERE id='it-p'")
        self.assertIsNone(self._row()["repair_text"])

    def test_a_coinbase_key_is_a_connection_and_a_script_is_not(self):
        row = self._feed("coinbase", "error:LoginRequired", 0)
        self.assertTrue(row["needs_attention"])
        self.assertIn("new API key", row["repair_text"])
        self.conn.execute("UPDATE items SET access_token=NULL, "
                          "status='archived' WHERE id='it-f'")
        self.assertNotIn("it-f", [r["id"] for r in _connections(self.conn)])


class InstitutionHealthTests(unittest.TestCase):
    """The dot is honest about the ITEM, but a bank whose own OAuth is
    degraded fleet-wide leaves a reconnect dying on the bank's error page
    with a green dot and no context. The hourly sync caches Plaid's
    institution login health on the item; the connections payload carries
    it only while fresh — a stale DEGRADED from a stopped sync would
    outlive the outage it described."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        sync_base.upsert_item(self.conn, "it-h", "plaid", "Demo", "tok-h")
        self.conn.execute(
            "UPDATE items SET institution_id='ins_1' WHERE id='it-h'")

    def tearDown(self):
        self.conn.close()

    def _record(self, status="DEGRADED"):
        def handler(request):
            if request.url.path == "/institutions/get_by_id":
                return httpx.Response(200, text=json.dumps(
                    {"institution": {"status": {
                        "item_logins": {"status": status}}}}))
            return httpx.Response(404, text="{}")
        client = plaid.Client("cid", "sec", plaid.ENV_URLS["sandbox"],
                              transport=httpx.MockTransport(handler))
        plaid.record_institution_health(self.conn, client, "it-h")

    def _payload(self):
        return [r for r in _connections(self.conn)
                if r["id"] == "it-h"][0]

    def test_degraded_health_reaches_the_payload(self):
        self._record("DEGRADED")
        self.assertEqual(self._payload()["institution_health"], "DEGRADED")
        # and the item's own meaning is untouched — the bank being
        # degraded for the fleet does not make THIS item broken
        self.assertEqual(self._payload()["status_kind"], "ok")

    def test_a_stale_reading_is_dropped(self):
        self._record("DEGRADED")
        self.conn.execute(
            """UPDATE items SET raw = raw || jsonb_build_object(
                   'institution_health', jsonb_build_object(
                       'logins', 'DEGRADED',
                       'as_of', (now() - interval '25 hours')::text))
               WHERE id='it-h'""")
        self.assertIsNone(self._payload()["institution_health"])

    def test_a_failed_read_never_fails_the_caller(self):
        def handler(request):
            return httpx.Response(500, text="{}")
        client = plaid.Client("cid", "sec", plaid.ENV_URLS["sandbox"],
                              transport=httpx.MockTransport(handler))
        plaid.record_institution_health(self.conn, client, "it-h")
        self.assertIsNone(self._payload()["institution_health"])

    def _counting_client(self, calls, status="HEALTHY"):
        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200, text=json.dumps(
                {"institution": {"status": {
                    "item_logins": {"status": status}}}}))
        return plaid.Client("cid", "sec", plaid.ENV_URLS["sandbox"],
                            transport=httpx.MockTransport(handler))

    def _age_the_reading(self, hours):
        stamp = (dt.datetime.now(dt.timezone.utc)
                 - dt.timedelta(hours=hours)).isoformat()
        self.conn.execute(
            """UPDATE items SET raw = raw || jsonb_build_object(
                   'institution_health',
                   (raw->'institution_health') || jsonb_build_object(
                       'as_of', %s::text))
               WHERE id='it-h'""", (stamp,))

    def test_a_fresh_reading_is_not_refetched_on_the_next_sync(self):
        """This hangs off the HOURLY sync but is only trusted for a day, so
        re-reading it every run buys nothing and spends one
        /institutions/get_by_id per item per hour against the same
        client_id rate limit the sweep's bucketing exists to protect. One
        local read of what is already stored decides."""
        calls = []
        client = self._counting_client(calls)
        for _ in range(4):
            plaid.record_institution_health(self.conn, client, "it-h")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self._payload()["institution_health"], "HEALTHY")

    def test_an_ageing_reading_is_refreshed_before_it_goes_stale(self):
        """The throttle must expire well inside the 24 h the display side
        stops trusting the value at, or the dot would go dark on the
        throttle rather than on the bank."""
        calls = []
        plaid.record_institution_health(
            self.conn, self._counting_client(calls), "it-h")
        self._age_the_reading(plaid.HEALTH_MAX_AGE_H + 1)
        plaid.record_institution_health(
            self.conn, self._counting_client(calls, "DEGRADED"), "it-h")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self._payload()["institution_health"], "DEGRADED")
        self.assertLess(plaid.HEALTH_MAX_AGE_H, 24)

    def test_an_unreadable_stamp_refreshes_rather_than_sticking(self):
        """A bad stamp must fall to the API call, never wedge the throttle
        shut and freeze the reading for good."""
        calls = []
        plaid.record_institution_health(
            self.conn, self._counting_client(calls), "it-h")
        self.conn.execute(
            """UPDATE items SET raw = raw || jsonb_build_object(
                   'institution_health', jsonb_build_object(
                       'logins', 'HEALTHY', 'as_of', 'not a date'))
               WHERE id='it-h'""")
        plaid.record_institution_health(
            self.conn, self._counting_client(calls), "it-h")
        self.assertEqual(len(calls), 2)


def _transport(webhook=None, seen=None):
    def handler(request):
        path = request.url.path
        if path == "/accounts/get":
            return httpx.Response(200, text=json.dumps(ACCOUNTS))
        if path == "/transactions/sync":
            return httpx.Response(200, text=json.dumps(EMPTY_SYNC))
        if path == "/item/get":
            return httpx.Response(200, text=json.dumps(
                {"item": {"item_id": "it-p", "webhook": webhook},
                 "status": {"transactions": {}}}))
        if path == "/item/webhook/update":
            if seen is not None:
                seen.append(json.loads(request.content.decode())["webhook"])
            return httpx.Response(200, text=json.dumps({"item": {}}))
        return httpx.Response(404, text="{}")
    return httpx.MockTransport(handler)


class WebhookRegistrationTests(unittest.TestCase):
    """An Item's webhook is registered on the LINK TOKEN, so one linked
    before the deployment had a webhook URL never receives
    SYNC_UPDATES_AVAILABLE and silently falls back to the hourly poll
    forever. Nothing else in the system would ever notice."""

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        sync_base.upsert_item(self.conn, "it-p", "plaid", "Demo",
                              "access-prod-abc")

    def tearDown(self):
        self.conn.close()

    # the receiver verifies with the instance's own Plaid keys, so the
    # Items that get the webhook are the ones made under those keys
    PLATFORM = {"OIKONOME_PLAID_CLIENT_ID": "cid",
                "OIKONOME_PLAID_SECRET": "sec"}

    def test_an_item_with_no_webhook_gets_one_on_the_next_sync(self):
        seen = []
        with unittest.mock.patch.dict(
                "os.environ",
                {"OIKONOME_PLAID_WEBHOOK_URL": "https://x.test/api/plaid/webhook",
                 **self.PLATFORM}):
            plaid.sync(self.conn, "it-p",
                       transport=_transport(webhook=None, seen=seen))
        self.assertEqual(seen, ["https://x.test/api/plaid/webhook"])

    def test_an_item_on_the_households_own_keys_is_not_re_registered(self):
        """Its deliveries could never be verified by the receiver, which
        only holds the instance's keys — registering it would turn every
        Plaid delivery into a refused request."""
        seen = []
        import os
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("OIKONOME_PLAID_")}
        env["OIKONOME_PLAID_WEBHOOK_URL"] = "https://x.test/api/plaid/webhook"
        with unittest.mock.patch.dict("os.environ", env, clear=True):
            plaid.sync(self.conn, "it-p",
                       transport=_transport(webhook=None, seen=seen))
        self.assertEqual(seen, [])

    def test_an_item_already_pointed_at_us_is_left_alone(self):
        seen = []
        url = "https://x.test/api/plaid/webhook"
        with unittest.mock.patch.dict(
                "os.environ", {"OIKONOME_PLAID_WEBHOOK_URL": url,
                               **self.PLATFORM}):
            plaid.sync(self.conn, "it-p",
                       transport=_transport(webhook=url, seen=seen))
        self.assertEqual(seen, [])

    def test_a_deployment_with_no_webhook_url_never_calls_the_endpoint(self):
        """Self-hosted instances have no public URL; they must not try to
        clear a registration they never made."""
        seen = []
        with unittest.mock.patch.dict("os.environ",
                                      {"OIKONOME_PLAID_WEBHOOK_URL": ""}):
            plaid.sync(self.conn, "it-p",
                       transport=_transport(webhook="https://old.test/hook",
                                            seen=seen))
        self.assertEqual(seen, [])


if __name__ == "__main__":
    unittest.main()
