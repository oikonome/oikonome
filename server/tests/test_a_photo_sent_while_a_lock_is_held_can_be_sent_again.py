"""A photo being sent never meets a lock as an error.

A photo of a receipt may exist nowhere but in the app that is sending it,
and phones in use delete their copy on any error answer, a 503 included.
So the only safe answer to a photo is the wait: nothing a request does
before the photo is stored may give up on a lock. The "last used" stamp of
the credential is bookkeeping and is skipped when its row is busy; the
locks the store itself needs are waited for, however long they are held."""
import datetime as dt
import threading
import unittest
from unittest import mock

from fastapi.testclient import TestClient
from psycopg.errors import DeadlockDetected

from oikonome.auth import (api_tokens, device_tokens, sessions,
                           widget_tokens)
from oikonome.db import tenancy
from oikonome.engine import receipts, storage_quota
from oikonome.sync import reanchor

from .test_an_edit_behind_a_restore_answers_busy import _Household
from .test_slow_work_stays_outside_the_factor_lock import (
    _short_lock_timeout_pool)

PNG = ("r.png", b"\x89PNG-an-invented-slip", "image/png")


class PhotoBehindALockTests(_Household):
    def _doors(self):
        return (("a charge's receipt",
                 f"/api/transactions/{self.row}/receipt"),
                ("a snapped receipt", "/api/receipts"))

    def _stored(self):
        conn = tenancy.tenant_connect(self.tid)
        try:
            return conn.execute(
                "SELECT COUNT(*) AS n FROM receipts").fetchone()["n"]
        finally:
            conn.close()

    def _phone(self):
        r = self.c.post("/api/devices", json={"device_name": "test phone",
                                              "platform": "android"})
        self.assertEqual(r.status_code, 200, r.text)
        token = r.json()["token"]
        return token, TestClient(self.app, headers={
            "Authorization": "Bearer " + token})

    def _phone_calls(self, phone):
        return [(label, lambda d=door: phone.post(d, files={"file": PNG}))
                for label, door in self._doors()] + [
            ("the bank link poll", lambda: phone.get(
                "/accounts/plaid/link/link-invented/status?v=2")),
            ("the phone's time zone", lambda: phone.post(
                "/api/settings", json={"timezone": "America/Denver",
                                       "timezone_adopted": True}))]

    def test_a_phone_whose_token_row_is_busy_is_served_at_once(self):
        """Every request a phone makes stamps its own device token first.
        While another change holds that row the stamp is skipped, and the
        request goes on: it neither waits nor fails."""
        token, phone = self._phone()
        holder = tenancy.admin_connect()
        try:
            with holder.transaction():
                n = holder.execute(
                    "UPDATE device_tokens SET last_seen = NULL "
                    "WHERE token_hash = %s",
                    (device_tokens._h(token),)).rowcount
                self.assertEqual(n, 1)
                with _short_lock_timeout_pool():
                    for label, call in self._phone_calls(phone):
                        r = call()
                        self.assertLess(r.status_code, 500, (label, r.text))
                        self.assertNotIn(r.status_code, (401, 409), label)
        finally:
            holder.close()
        # one photo sent to two places: two receipts, each stored
        self.assertEqual(self._stored(), 2)

    def test_the_stamp_is_still_written_when_the_row_is_free(self):
        token, phone = self._phone()
        self.assertEqual(phone.get("/api/me").status_code, 200)
        conn = tenancy.admin_connect()
        try:
            row = conn.execute(
                "SELECT last_seen, expires_at FROM device_tokens"
                " WHERE token_hash = %s",
                (device_tokens._h(token),)).fetchone()
        finally:
            conn.close()
        now = dt.datetime.now(dt.timezone.utc)
        self.assertIsNotNone(row["last_seen"])
        self.assertLess(abs((now - row["last_seen"]).total_seconds()), 60)
        self.assertGreater(row["expires_at"],
                           now + device_tokens.IDLE_TTL
                           - dt.timedelta(minutes=5))

    def test_a_revoked_or_expired_phone_is_refused_while_its_row_is_busy(self):
        """Skipping the stamp skips no check: the token's standing is read
        before it, and a refused token stores nothing."""
        for spoil in ("revoked_at = now()",
                      "expires_at = now() - interval '1 second'"):
            token, phone = self._phone()
            holder = tenancy.admin_connect()
            try:
                holder.execute(f"UPDATE device_tokens SET {spoil}"
                               " WHERE token_hash = %s",
                               (device_tokens._h(token),))
                with holder.transaction():
                    holder.execute(
                        "SELECT 1 FROM device_tokens WHERE token_hash = %s"
                        " FOR UPDATE", (device_tokens._h(token),))
                    for label, door in self._doors():
                        r = phone.post(door, files={"file": PNG})
                        self.assertEqual(r.status_code, 401, (spoil, label))
            finally:
                holder.close()
        self.assertEqual(self._stored(), 0)

    def test_every_credential_stamp_steps_around_a_busy_row(self):
        """The same stamp sits behind the browser session, the script token
        and the home-screen widget: each is looked up with its row held and
        answers at once."""
        token, _p = self._phone()
        cookie = self.c.cookies.get(sessions.COOKIE_NAME)
        conn = tenancy.admin_connect()
        try:
            d = conn.execute(
                "SELECT id, user_id FROM device_tokens WHERE token_hash = %s",
                (device_tokens._h(token),)).fetchone()
            widget = widget_tokens.mint(conn, d["user_id"], self.tid, d["id"])
            script, _row = api_tokens.mint(conn, self.tid, d["user_id"],
                                           "nightly")
        finally:
            conn.close()
        cases = (
            ("device_tokens", device_tokens, device_tokens.lookup, token),
            ("widget_tokens", widget_tokens, widget_tokens.lookup,
             widget),
            ("api_tokens", api_tokens, api_tokens.lookup, script),
            ("sessions", sessions, sessions.lookup_session, cookie))
        holder = tenancy.admin_connect()
        try:
            for table, mod, look, raw in cases:
                col = "last_used_at" if table == "api_tokens" else "last_seen"
                with holder.transaction():
                    n = holder.execute(
                        f"UPDATE {table} SET {col} = NULL"
                        " WHERE token_hash = %s", (mod._h(raw),)).rowcount
                    self.assertEqual(n, 1, table)
                    with _short_lock_timeout_pool():
                        c = tenancy.control_connect()
                        try:
                            self.assertIsNotNone(look(c, raw), table)
                        finally:
                            c.close()
        finally:
            holder.close()

    def test_a_photo_waits_for_every_lock_its_store_needs(self):
        """The household's storage and pairing locks and the charge's row:
        a photo sent while another change holds one is not answered until
        it is let go, and is then stored."""
        def storage(conn):
            storage_quota.hold_lock(conn)

        def pairing(conn):
            reanchor.hold_pairing_lock(conn)

        def charge(conn):
            conn.execute("SELECT 1 FROM transactions WHERE id = %s"
                         " FOR UPDATE", (self.row,))

        attach, snap = self._doors()
        cases = (("storage", storage, attach), ("storage", storage, snap),
                 ("pairing", pairing, attach), ("pairing", pairing, snap),
                 ("the charge", charge, attach))
        for i, (what, take, (label, door)) in enumerate(cases):
            _token, phone = self._phone()
            got = {}
            png = ("r.png", b"\x89PNG-slip-%d" % i, "image/png")
            t = threading.Thread(target=lambda: got.update(
                r=phone.post(door, files={"file": png})))
            holder = tenancy.tenant_connect(self.tid)
            try:
                with _short_lock_timeout_pool(), mock.patch.object(
                        storage_quota, "quota_bytes", lambda: 10 ** 9):
                    with holder.transaction():
                        take(holder)
                        t.start()
                        t.join(1.5)
                        self.assertTrue(t.is_alive(), (what, label, got))
                    t.join(20)
            finally:
                holder.close()
            self.assertEqual(got["r"].status_code, 200,
                             (what, label, got["r"].text))
            self.assertEqual(self._stored(), i + 1, (what, label))

    def test_a_photo_that_lost_a_deadlock_is_stored_by_a_second_try(self):
        """Postgres rolls one side of a deadlock back whole, so the store
        is simply made again rather than handed to the phone to repeat."""
        real, fell = receipts._store, []

        def store(*a, **k):
            if not fell:
                fell.append(1)
                raise DeadlockDetected("deadlock detected")
            return real(*a, **k)

        _token, phone = self._phone()
        for label, door in self._doors():
            fell.clear()
            with mock.patch.object(receipts, "_store", store):
                r = phone.post(door, files={"file": PNG})
            self.assertEqual(r.status_code, 200, (label, r.text))
        self.assertEqual(self._stored(), 2)

    def test_full_storage_is_told_apart_from_a_photo_too_large(self):
        """Both are a 413. Room can be made and the same photo sent again;
        a photo over the size limit never goes through."""
        for label, door in self._doors():
            with mock.patch.object(storage_quota, "quota_bytes",
                                   lambda: 1):
                r = self.c.post(door, files={"file": PNG})
            self.assertEqual(r.status_code, 413, (label, r.text))
            self.assertEqual(r.json()["error"], "storage_full", label)
            self.assertIn("storage is full", r.json()["detail"], label)
            big = ("r.png", b"\x89PNG" + b"0" * (6 * 1024 * 1024),
                   "image/png")
            r = self.c.post(door, files={"file": big})
            self.assertEqual(r.status_code, 413, (label, r.text))
            self.assertNotIn("error", r.json(), label)


if __name__ == "__main__":
    unittest.main()
