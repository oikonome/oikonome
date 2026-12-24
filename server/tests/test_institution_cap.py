"""Counting connected institutions, and who may be capped on them.

Count = live Plaid/MX Items + SimpleFIN per-bank children (the bridge row
and collector/manual items never count; archiving frees the slot). An
instance a household runs for itself is never capped, so the cap is None
there and the ADD door never blocks; an update/re-auth is exempt in any
case."""

import os
import unittest
from unittest import mock
import uuid

from oikonome.db import tenancy
from oikonome.sync import base as sync_base

from .util import _admin_dsn, _ensure_db, make_db, TEST_DB


def _item(conn, item_id, aggregator, status="ok"):
    conn.execute(
        """INSERT INTO items (id, aggregator, institution_name, status,
                              linked_at)
           VALUES (%s, %s, %s, %s, now() - interval '30 days')""",
        (item_id, aggregator, item_id, status))


class CountTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_counts_plaid_mx_and_simplefin_children_only(self):
        _item(self.conn, "p1", "plaid")
        _item(self.conn, "p2", "plaid")
        _item(self.conn, "m1", "mx")
        _item(self.conn, "sfin-main", "simplefin")          # bridge: no
        _item(self.conn, "sfin-main:chase", "simplefin-org")  # bank: yes
        _item(self.conn, "sfin-main:acme", "simplefin-org")
        _item(self.conn, "coinbase", "coinbase")            # collector: no
        _item(self.conn, "manual", "csv")                   # manual: no
        self.assertEqual(sync_base.institution_count(self.conn), 5)

    def test_archived_frees_the_slot(self):
        _item(self.conn, "p1", "plaid")
        _item(self.conn, "p2", "plaid", status="archived")
        self.assertEqual(sync_base.institution_count(self.conn), 1)

    def test_restored_shell_holds_no_slot(self):
        # a restore brings items back as credential-less shells awaiting
        # reconnect; until one is linked again it is history, not a bank
        _item(self.conn, "p1", "plaid")
        _item(self.conn, "p-old", "plaid", status="restored")
        _item(self.conn, "m-old", "mx", status="restored")
        _item(self.conn, "sfin-main:acme", "simplefin-org", status="restored")
        self.assertEqual(sync_base.institution_count(self.conn), 1)


class RestoredShellThroughTheHourlySyncTests(unittest.TestCase):
    """The hourly sync tries every non-archived item, and a restored shell
    has no credentials, so the attempt fails by design until the bank is
    linked again. The failure must not overwrite 'restored' with an error
    status, or the shell is back in the institution count within the hour."""

    def setUp(self):
        self.conn = make_db()

    def tearDown(self):
        self.conn.close()

    def test_a_failed_pull_leaves_the_shell_restored_and_uncounted(self):
        from oikonome.jobs import worker
        _item(self.conn, "p-old", "plaid", status="restored")
        tid = self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"]
        results: dict[str, str] = {}
        worker._sync_pass(self.conn, tid, 30, None, results)
        self.assertTrue(results["p-old"].startswith("error"), results)
        status = self.conn.execute(
            "SELECT status FROM items WHERE id='p-old'").fetchone()["status"]
        self.assertEqual(status, "restored")
        self.assertEqual(sync_base.institution_count(self.conn), 0)


class CapEnvTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in
                       ("OIKONOME_HOSTED", "OIKONOME_HOSTED_MAX_INSTITUTIONS")}

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_selfhost_uncapped(self):
        os.environ.pop("OIKONOME_HOSTED", None)
        self.assertIsNone(sync_base.institution_cap())




class CapCheckTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        os.environ["OIKONOME_HOSTED"] = "1"
        os.environ["OIKONOME_HOSTED_MAX_INSTITUTIONS"] = "2"

    def tearDown(self):
        os.environ.pop("OIKONOME_HOSTED", None)
        os.environ.pop("OIKONOME_HOSTED_MAX_INSTITUTIONS", None)
        self.conn.close()

    def test_under_cap_passes(self):
        _item(self.conn, "p1", "plaid")
        sync_base.check_institution_cap(self.conn)   # no raise

    def test_restored_household_can_reconnect_its_banks(self):
        # a household that restored an export with more banks than the cap
        # and has relinked none of them must still be able to link the first
        for i in range(5):
            _item(self.conn, f"p-old{i}", "plaid", status="restored")
        sync_base.check_institution_cap(self.conn)   # no raise

    def test_selfhost_never_blocks(self):
        os.environ.pop("OIKONOME_HOSTED", None)
        for i in range(20):
            _item(self.conn, f"p{i}", "plaid")
        sync_base.check_institution_cap(self.conn)   # no raise

    def _id(self, name):
        # the ledger is instance-wide (it outlives tenants), so its item ids
        # are unique across every test run, not just this tenant
        if not hasattr(self, "_sfx"):
            self._sfx = uuid.uuid4().hex[:8]
        return f"{name}-{self._sfx}"

    def _ledger(self, item_id, *, removed_days_ago=None, created_days_ago=0,
                source="platform", reason=None):
        self.conn.execute(
            """INSERT INTO plaid_item_ledger
                   (item_id, credential_source, tenant, removed_reason,
                    created_at, removed_at)
               VALUES (%s, %s, current_setting('app.tenant_id'), %s,
                       now() - make_interval(days => %s),
                       CASE WHEN %s::int IS NULL THEN NULL
                            ELSE now() - make_interval(days => %s::int)
                       END)""",
            (item_id, source, reason, created_days_ago, removed_days_ago,
             removed_days_ago))

    def test_link_disconnect_relink_churn_reaches_the_cap(self):
        # one live bank, plus a bank linked and released twice this month:
        # each release was a billed Item, so the third link is refused
        _item(self.conn, self._id("p-live"), "plaid")
        self._ledger(self._id("p-live"))
        _item(self.conn, self._id("p-gone1"), "plaid", status="archived")
        self._ledger(self._id("p-gone1"), removed_days_ago=3, created_days_ago=4)
        self._ledger(self._id("p-gone2"), removed_days_ago=1, created_days_ago=2)
        self.assertEqual(sync_base.institutions_held(self.conn), 3)
        # the cap is the installed gate's answer; pin it at the seam the
        # product owns, so the test holds whatever gate the venv carries
        with mock.patch.object(sync_base, "institution_cap", return_value=3), \
                self.assertRaises(ValueError):
            sync_base.check_institution_cap(self.conn)

    def test_a_release_frees_its_place_after_the_hold_window(self):
        _item(self.conn, self._id("p-live"), "plaid")
        self._ledger(self._id("p-live"), created_days_ago=90)
        self._ledger(self._id("p-old"), removed_days_ago=sync_base.RELEASED_HOLD_DAYS + 1,
                     created_days_ago=60)
        self.assertEqual(sync_base.released_count(self.conn), 0)
        sync_base.check_institution_cap(self.conn)   # no raise

    def test_items_on_the_households_own_keys_are_not_held(self):
        _item(self.conn, self._id("p-live"), "plaid")
        self._ledger(self._id("p-byo"), removed_days_ago=1, source="byo")
        sync_base.check_institution_cap(self.conn)   # no raise

    def test_a_release_whose_stamp_never_landed_counts_from_creation(self):
        _item(self.conn, self._id("p-live"), "plaid")
        _item(self.conn, self._id("p-gone"), "plaid", status="archived")
        self._ledger(self._id("p-gone"), created_days_ago=5)          # no removed_at
        self.assertEqual(sync_base.released_count(self.conn), 1)

    def _released_by_the_instance(self, name, reason, *, stamped=True):
        iid = self._id(name)
        _item(self.conn, iid, "plaid", status="archived")
        self.conn.execute("UPDATE items SET archived_reason=%s WHERE id=%s",
                          (reason, iid))
        self._ledger(iid, removed_days_ago=1, created_days_ago=10,
                     reason=reason if stamped else None)

    def test_every_bank_released_at_a_lapse_can_be_linked_again(self):
        # the trial ended with the plan's banks all connected, the instance
        # released them, and the household then paid: each one comes back,
        # and the plan's own number is still the most it can hold
        for i in range(6):
            self._released_by_the_instance(f"p-lapsed{i}", "sub-ended")
        with mock.patch.object(sync_base, "institution_cap", return_value=6):
            for i in range(6):
                self.assertEqual(sync_base.institutions_held(self.conn), i)
                sync_base.check_institution_cap(self.conn)   # no raise
                _item(self.conn, self._id(f"p-back{i}"), "plaid")
                self._ledger(self._id(f"p-back{i}"))
            with self.assertRaises(ValueError):
                sync_base.check_institution_cap(self.conn)

    def test_a_bank_the_reaper_removed_can_be_linked_again_at_the_cap(self):
        _item(self.conn, self._id("p-live"), "plaid")
        self._released_by_the_instance("p-reaped", "auto-reap")
        self._released_by_the_instance("p-vanished", "plaid-gone")
        with mock.patch.object(sync_base, "institution_cap", return_value=3):
            for i in range(2):
                sync_base.check_institution_cap(self.conn)   # no raise
                _item(self.conn, self._id(f"p-back{i}"), "plaid")
            with self.assertRaises(ValueError):
                sync_base.check_institution_cap(self.conn)

    def test_a_release_the_household_must_undo_frees_its_place_unstamped(self):
        # the ledger never learned why; the connection's own row says it
        self._released_by_the_instance("p-gone", "plaid-gone", stamped=False)
        with mock.patch.object(sync_base, "institution_cap", return_value=1):
            sync_base.check_institution_cap(self.conn)   # no raise

    def test_lapsing_again_and_again_still_reaches_the_cap(self):
        # one full set of replacements in the hold window, not one per lapse
        for i in range(4):
            self._released_by_the_instance(f"p-lapsed{i}", "sub-ended")
        with mock.patch.object(sync_base, "institution_cap", return_value=2):
            self.assertEqual(sync_base.institutions_held(self.conn), 2)
            with self.assertRaises(ValueError):
                sync_base.check_institution_cap(self.conn)

    def test_a_lapse_does_not_excuse_the_households_own_churn(self):
        self._released_by_the_instance("p-lapsed", "sub-ended")
        self._ledger(self._id("p-cut1"), removed_days_ago=1,
                     reason="disconnect")
        self._ledger(self._id("p-cut2"), removed_days_ago=1,
                     reason="disconnect")
        with mock.patch.object(sync_base, "institution_cap", return_value=2), \
                self.assertRaises(ValueError):
            sync_base.check_institution_cap(self.conn)


class PlaidDoorTests(unittest.TestCase):
    """The /accounts/plaid/link door consults the cap before adding a
    connection; update mode is exempt from it."""

    @classmethod
    def setUpClass(cls):
        _ensure_db()
        cls._saved = {k: os.environ.get(k) for k in
                      ("OIKONOME_DEV", "OIKONOME_HOSTED",
                       "OIKONOME_HOSTED_MAX_INSTITUTIONS",
                       "OIKONOME_HOSTED_BILLING")}
        # a hosted instance with no billing add-on installed is a documented
        # mode only when it says so; the door under test is the product's
        os.environ.update({"OIKONOME_DEV": "1", "OIKONOME_HOSTED": "1",
                           "OIKONOME_HOSTED_MAX_INSTITUTIONS": "1",
                           "OIKONOME_HOSTED_BILLING": "none"})
        from fastapi.testclient import TestClient

        from oikonome.auth import sessions
        from oikonome.web.app import app
        cls.client = TestClient(app)
        cls.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        cls.tid = str(tenancy.create_tenant(
            cls.admin, f"cap-{uuid.uuid4().hex[:8]}"))
        # totp_secret set: a hosted account needs an enrolled factor before
        # the server allows writes
        u = cls.admin.execute(
            "INSERT INTO users (tenant_id, email, password_hash, totp_secret) "
            "VALUES (%s, %s, 'x', 'enc:cp:test') RETURNING id",
            (cls.tid, f"cap-{uuid.uuid4().hex[:6]}@example.dev")).fetchone()
        cls.client.cookies.set(
            sessions.COOKIE_NAME,
            sessions.create_session(cls.admin, u["id"], cls.tid, "ua"))
        conn = tenancy.tenant_connect(cls.tid)
        try:
            _item(conn, "p-existing", "plaid")
            conn.commit()
        finally:
            conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.admin.close()
        for k, v in cls._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


    def test_update_mode_exempt_from_cap(self):
        # update of the existing item gets PAST the cap gate (it then fails
        # later on missing Plaid credentials — a redirect mentioning Plaid,
        # never the cap copy)
        r = self.client.post("/accounts/plaid/link",
                             data={"item_id": "p-existing"},
                             follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertNotIn("Disconnect%20one", r.headers["location"])


if __name__ == "__main__":
    unittest.main()
