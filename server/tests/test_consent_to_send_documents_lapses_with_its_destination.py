"""The yes to sending tax documents and checks off the box is a yes to the
endpoint in use when it was given.

A W-2 carries a full Social Security number and a check its account and
routing numbers, so they go to a remote model only on a separate consent.
A restore or a connections file that points the reading at another endpoint
brings no consent of its own; the one stored here was given for the old
endpoint, so it lapses with it, the reply says so, and the owner is asked
again. A file that leaves the endpoint where it was leaves the consent. The
settings save follows the same rule, and while a credential rotation has
the household's endpoint paused nothing it covers is read at all: the
operator's endpoint, which answers meanwhile, was never said yes to."""

import csv
import io
import json
import os
import unittest
import zipfile
from unittest import mock

import httpx

from oikonome.engine import budget, receipts, taxdocs
from oikonome.jobs import worker
from oikonome.sync import connections_bundle as cb
from oikonome.sync import restore

from .test_outbound_destinations_need_elevation import _Base
from .util import TODAY, add_txn, make_db, write_config

KEY = "taxdocs_allow_remote_llm"
# public addresses, so both are remote without a name being looked up
OLD, NEW = "https://1.1.1.1/v1", "https://8.8.8.8/v1"


def _zip(config: dict) -> bytes:
    s = io.StringIO()
    w = csv.DictWriter(s, fieldnames=["config"])
    w.writeheader()
    w.writerow({"config": json.dumps(config)})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("tenant_settings.csv", s.getvalue())
    return buf.getvalue()


def _backend(url: str) -> dict:
    return {"id": "b1", "name": "Box", "url": url, "model": "m"}


class ConsentLapses(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, **{KEY: "1", "llm_url": OLD,
                                   "llm_model": "m"})

    def _restore(self, **archive):
        return restore.restore_zip(self.conn, _zip(archive))

    def _bundle(self, config=None, backends=(), roles=None):
        return cb.apply_payload(self.conn, {
            "oikonome_config": cb.FORMAT, "config": config or {},
            "secrets": {}, "items": [], "llm_backends": list(backends),
            "llm_roles": roles or {}})

    def stored(self) -> dict:
        return budget.load_config(self.conn)

    def assertAskedAgain(self, dropped):
        self.assertNotIn(KEY, self.stored())
        self.assertIn("document_consent", dropped)
        with self.assertRaises(ValueError):
            taxdocs._require_offbox_consent(self.conn, "W-2")

    def assertKept(self, dropped):
        self.assertEqual(self.stored().get(KEY), "1")
        self.assertNotIn("document_consent", dropped)

    def test_a_restore_that_moves_the_endpoint(self):
        got = self._restore(llm_url=NEW, llm_model="m")
        self.assertAskedAgain(got.credentials_dropped)
        self.assertIn("tax documents and checks", " ".join(got["_notes"]))

    def test_a_restore_that_routes_the_reading_to_another_backend(self):
        got = self._restore(llm_backends=[_backend(NEW)],
                            llm_roles={"vision": "b1"})
        self.assertAskedAgain(got.credentials_dropped)

    def test_a_restore_that_leaves_the_endpoint(self):
        self.assertKept(self._restore(
            llm_url=OLD + "/", llm_model="another",
            food_monthly=900).credentials_dropped)

    def test_a_restore_that_moves_only_another_task(self):
        self.assertKept(self._restore(
            llm_backends=[_backend(NEW)],
            llm_roles={"assistant": "b1"}).credentials_dropped)

    def test_a_bundle_that_moves_the_endpoint(self):
        got = self._bundle({"llm_url": NEW})
        self.assertAskedAgain(got["credentials_dropped"])

    def test_a_bundle_that_routes_the_reading_to_another_backend(self):
        got = self._bundle(backends=[_backend(NEW)],
                           roles={"vision": "b1"})
        self.assertAskedAgain(got["credentials_dropped"])

    def test_a_bundle_that_leaves_the_endpoint(self):
        self.assertKept(self._bundle({"llm_url": OLD})["credentials_dropped"])

    def test_an_endpoint_moved_while_sending_is_paused(self):
        """A pause makes every task read the operator's endpoint, so the
        move is judged as if it were lifted."""
        cfg = {"llm_url": OLD, KEY: "1", "outbound_paused": {
            "at": "2026-03-04T00:00:00+00:00", "reason": "rotation",
            "smtp": False, "recipients": [], "llm": True}}
        after = {**cfg, "llm_url": NEW}
        self.assertTrue(restore.drop_moved_consent(cfg, after))
        self.assertNotIn(KEY, after)


PAUSE = {"at": "2026-03-04T00:00:00+00:00", "reason": "rotation",
         "smtp": False, "recipients": [], "llm": True}


class APauseSuspendsTheConsent(unittest.TestCase):
    """The household said yes to its own endpoint, a rotation pauses that
    endpoint, and every task reads through the operator's meanwhile."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn, **{KEY: "1", "llm_url": OLD,
                                   "llm_model": "m",
                                   "outbound_paused": PAUSE})

    def operator_at(self, url):
        env = mock.patch.dict(os.environ, {"OIKONOME_LLM_URL": url,
                                           "OIKONOME_LLM_MODEL": "env"})
        env.start()
        self.addCleanup(env.stop)

    def resume(self):
        cfg = budget.load_config(self.conn)
        cfg.pop("outbound_paused")
        budget.save_config(self.conn, cfg)

    def test_a_tax_document_is_not_sent_to_the_operators_model(self):
        self.operator_at(NEW)
        for kind in ("W-2", "tax return"):
            with self.subTest(kind=kind), \
                    self.assertRaisesRegex(ValueError, "paused.*banner"):
                taxdocs._require_offbox_consent(self.conn, kind)
        self.resume()
        taxdocs._require_offbox_consent(self.conn, "W-2")      # no raise

    def test_a_check_is_not_sent_to_the_operators_model(self):
        self.operator_at(NEW)
        with self.assertRaisesRegex(ValueError, "paused.*banner"):
            receipts._require_check_offbox_consent(self.conn)
        self.resume()
        receipts._require_check_offbox_consent(self.conn)      # no raise

    def test_an_operators_model_on_this_network_still_reads_them(self):
        self.operator_at("http://127.0.0.1:11434")
        taxdocs._require_offbox_consent(self.conn, "W-2")
        receipts._require_check_offbox_consent(self.conn)

    def test_a_pause_during_the_read_keeps_the_payee_from_the_operator(self):
        """The image is with the household's model when the pause lands:
        the payee and memo it answers with are not then sent on."""
        self.operator_at(NEW)
        self.resume()
        txn = add_txn(self.conn, TODAY, 80.00, "CHECK #7", primary="OTHER")
        rid = receipts.add(self.conn, txn, b"\x89PNG...", "image/png",
                           kind="check")
        hosts = []

        def handler(request):
            hosts.append(request.url.host)
            write_config(self.conn, outbound_paused=PAUSE)
            return httpx.Response(200, json={"choices": [{"message": {
                "content": json.dumps({"payee": "Made Up Tutoring",
                                       "memo": "acct 000111",
                                       "amount": 80.0})}}]})
        with mock.patch.object(receipts, "_shrink_image",
                               lambda img, mime: (img, mime)):
            out = receipts.parse_one(self.conn, rid,
                                     transport=httpx.MockTransport(handler))
        self.assertEqual(out["status"], "parsed")
        self.assertEqual(hosts, ["1.1.1.1"])


def _operator(case, url):
    env = mock.patch.dict(os.environ, {"OIKONOME_LLM_URL": url,
                                       "OIKONOME_LLM_MODEL": "env"})
    env.start()
    case.addCleanup(env.stop)


class TheOperatorMovesTheInstancesModel(unittest.TestCase):
    """A household reading through the instance's own model said yes to the
    address that had then. Nothing is saved when the operator changes it."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)

    def refused(self):
        for ask in (lambda: taxdocs._require_offbox_consent(self.conn, "W-2"),
                    lambda: receipts._require_check_offbox_consent(
                        self.conn)):
            with self.assertRaisesRegex(ValueError, "turn on"):
                ask()

    def allowed(self):
        taxdocs._require_offbox_consent(self.conn, "W-2")
        receipts._require_check_offbox_consent(self.conn)

    def test_a_consent_from_before_is_kept_until_the_address_changes(self):
        """The yes stored before its address was: the first start takes it
        as given for the address in use, and nobody is asked again."""
        write_config(self.conn, **{KEY: "1"})
        tid = self.conn.execute("SELECT current_setting('app.tenant_id')"
                                " AS t").fetchone()["t"]
        _operator(self, OLD)
        self.allowed()
        with mock.patch.object(worker, "_tenant_ids", lambda: [tid]):
            self.assertEqual(worker.stamp_document_consents(), 1)
            self.allowed()
            _operator(self, OLD + "/")            # the same address
            self.allowed()
            _operator(self, NEW)
            self.assertEqual(worker.stamp_document_consents(), 0)
        self.refused()
        _operator(self, "http://127.0.0.1:11434")   # stays on this machine
        self.allowed()

    def test_a_household_on_its_own_endpoint_is_not_asked(self):
        _operator(self, OLD)
        write_config(self.conn, **{
            KEY: "1", taxdocs.CONSENT_ENV_KEY: taxdocs.operator_endpoint(),
            "llm_url": OLD, "llm_model": "m"})
        _operator(self, NEW)
        self.allowed()


class TheCardAfterTheOperatorMovedTheModel(_Base):
    def test_the_box_is_unticked_and_a_new_yes_takes_the_step_up(self):
        _operator(self, OLD)
        self._elevate()
        self.assertEqual(self._save({KEY: "1"}).json()[KEY], "1")
        # a setting nobody asked about is not named, nor sent
        view = self.c.get("/api/settings").json()
        self.assertEqual(view[KEY], "1")
        self.assertNotIn(taxdocs.CONSENT_ENV_KEY, view)
        _operator(self, NEW)
        self.assertIsNone(self.c.get("/api/settings").json()[KEY])
        self._unelevate()
        self.assertRefused(self._save({KEY: "1"}))
        self._elevate()
        self.assertEqual(self._save({KEY: "1"}).json()[KEY], "1")
        self.assertEqual(self.c.get("/api/settings").json()[KEY], "1")

    def test_another_save_does_not_renew_it(self):
        _operator(self, OLD)
        self._elevate()
        self._save({KEY: "1"})
        _operator(self, NEW)
        self.assertIsNone(self._save({"food_monthly": 700}).json()[KEY])
        self.assertNotIn(KEY, self._stored())
        self.assertNotIn(taxdocs.CONSENT_ENV_KEY, self._stored())


class ASettingsSaveMovesTheEndpoint(_Base):
    A = {"id": "a", "name": "A", "url": OLD, "model": "m"}
    B = {"id": "b", "name": "B", "url": NEW, "model": "m"}

    def setUp(self):
        super().setUp()
        self._elevate()
        r = self._save({"llm_backends": [self.A, self.B],
                        "llm_roles": {"vision": "a", "categorize": "a"},
                        KEY: "1"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._stored().get(KEY), "1")

    def after(self, **body):
        r = self._save(body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(bool(r.json().get(KEY)), KEY in self._stored())
        return self._stored().get(KEY)

    def test_an_edited_url_takes_the_consent_with_it(self):
        self.assertIsNone(self.after(
            llm_backends=[{**self.A, "url": NEW}, self.B]))

    def test_a_reroute_takes_the_consent_with_it(self):
        self.assertIsNone(self.after(
            llm_roles={"vision": "b", "categorize": "a"}))

    def test_a_removed_backend_takes_the_consent_with_it(self):
        self.assertIsNone(self.after(llm_backends=[self.B]))

    def test_a_save_that_leaves_the_reading_where_it_was_keeps_it(self):
        self.assertEqual(self.after(
            llm_backends=[{**self.A, "model": "other"}, self.B],
            llm_roles={"vision": "a", "categorize": "a", "assistant": "b"}),
            "1")
        self.assertEqual(self.after(food_monthly=700), "1")

    def test_a_yes_sent_with_the_move_is_a_yes_to_the_new_endpoint(self):
        """Given again for another endpoint it widens what that one is
        sent, so it takes the step-up a first yes takes."""
        body = {"llm_roles": {"vision": "b", "categorize": "b"}, KEY: "1"}
        self._unelevate()
        self.assertRefused(self._save(body))
        self.assertEqual(self._stored()["llm_roles"]["vision"], "a")
        self._elevate()
        self.assertEqual(self.after(**body), "1")


if __name__ == "__main__":
    unittest.main()
