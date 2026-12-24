"""Who used a card, for charges stored before the app kept that
(specs/person-attribution.md, "Card users" → "History read again").

The bank is asked again for a card's history and ONE column is written,
the card user, on rows the household already holds under the feed's own
id. Nothing else of any row moves and no row is added or removed; a row
that has a card user keeps it; a charge a person gave people to by hand
is left alone; a card whose feed names no one is skipped; a second run
tags nothing; a dry run writes nothing. The read moves no sync cursor and
never asks the bank for a live pull. A tagged row reads exactly as one
the sync tagged. The sync does the read once per card on its own.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

import httpx

from oikonome import cli
from oikonome.engine import people
from oikonome.jobs import worker
from oikonome.sync import base, card_user_history, plaid

from .test_card_users import _key, _name, _token
from .test_whose_each_charge_is import _client, _pin_today, _who
from .util import TODAY, make_db, write_config

# invented cardholder names, as a bank would send them
ROBIN = "ROBIN EXAMPLE"
AVERY = "Avery  Example"
CARD = "p-card"

# every table the read could reach, whole; the one column it may write
# is taken out of the ledger's rows and compared on its own
_WHOLE = ("transaction_splits", "accounts", "items", "merchants",
          "household_members", "person_rules", "transaction_notes")


def _ledger(conn):
    return [json.dumps(r["j"], sort_keys=True) for r in conn.execute(
        "SELECT to_jsonb(t) - 'card_user' AS j FROM transactions t "
        "ORDER BY t.id").fetchall()]


def _everything(conn):
    out = {"transactions": _ledger(conn)}
    for table in _WHOLE:
        out[table] = sorted(json.dumps(r["j"], sort_keys=True)
                            for r in conn.execute(
            f"SELECT to_jsonb(x) AS j FROM {table} x").fetchall())
    return out


def _card_users_of(conn):
    return {r["id"]: r["card_user"] for r in conn.execute(
        "SELECT id, card_user FROM transactions").fetchall()}


def _feed_row(tid, day, amount, name, owner, account=CARD, pending=False):
    return {"transaction_id": tid, "account_id": account,
            "date": day.isoformat(), "amount": amount, "name": name,
            "merchant_name": name, "pending": pending,
            "personal_finance_category": {"primary": "FOOD_AND_DRINK"},
            "account_owner": owner}


class _Bank:
    """Plaid's history door, faked: /transactions/get by date range,
    account, count and offset. Every path asked for is kept."""

    def __init__(self, rows, fail: str | None = None, fail_cards=None,
                 grow_after: int | None = None,
                 fail_type: str = "ITEM_ERROR"):
        self.fail_type = fail_type
        self.rows = rows
        self.fail = fail
        # {account id: error code}: only these cards' reads fail
        self.fail_cards = fail_cards or {}
        # after this many answers, one more row appears at the front
        self.grow_after = grow_after
        self.calls: list[tuple[str, dict]] = []
        self.transport = httpx.MockTransport(self._handle)

    def _handle(self, request):
        body = json.loads(request.content)
        self.calls.append((request.url.path, body))
        if request.url.path != "/transactions/get":
            return httpx.Response(404, text="{}")
        opt = body["options"]
        fail = self.fail or self.fail_cards.get(opt["account_ids"][0])
        if fail:
            return httpx.Response(400, text=json.dumps(
                {"error_code": fail, "error_type": self.fail_type,
                 "error_message": "invented"}))
        if self.grow_after is not None and len(self.calls) == \
                self.grow_after + 1:
            first = self.rows[0]
            self.rows = [dict(first, transaction_id="late-1",
                              account_owner=None)] + self.rows
        hit = [r for r in self.rows
               if r["account_id"] in opt["account_ids"]
               and body["start_date"] <= r["date"] <= body["end_date"]]
        page = hit[opt["offset"]:opt["offset"] + opt["count"]]
        return httpx.Response(200, text=json.dumps(
            {"transactions": page, "total_transactions": len(hit)}))

    @property
    def paths(self):
        return [p for p, _b in self.calls]


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        self.alex = people.add(c, "Alex")["id"]
        self.sam = people.add(c, "Sam")["id"]
        self.day = TODAY.replace(day=1) - dt.timedelta(days=40)
        base.upsert_item(c, "it-p", "plaid", "Invented Bank",
                         "access-invented")
        c.execute("UPDATE items SET tx_cursor = 'c7' WHERE id = 'it-p'")
        c.execute("INSERT INTO accounts (id, item_id, name, type, subtype, "
                  "balance_current) VALUES (%s, 'it-p', 'Blue Card', "
                  "'credit', 'credit card', 120)", (CARD,))
        _pin_today(self)

    def store(self, rows, key=None):
        """Rows as a sync stored them: with no `key`, as before the sync
        kept the card user."""
        base.upsert_transactions(
            self.conn, [plaid._norm_txn(r, key) for r in rows])

    def history(self):
        d = self.day
        return [
            _feed_row("h-1", d, 42.0, "INVENTED BISTRO", ROBIN),
            _feed_row("h-2", d + dt.timedelta(days=1), 31.5,
                      "INVENTED NOODLE BAR", AVERY),
            _feed_row("h-3", d + dt.timedelta(days=2), 12.25,
                      "INVENTED KIOSK", None),
            _feed_row("h-4", d + dt.timedelta(days=3), 8.0,
                      "INVENTED BAKERY", ROBIN)]

    def run_it(self, bank, **kw):
        return card_user_history.run(self.conn, transport=bank.transport,
                                     today=TODAY, **kw)


class OldChargesLearnWhoUsedTheCard(_Household):
    def test_only_the_card_user_is_written_on_rows_already_stored(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        self.assertEqual(set(_card_users_of(c).values()), {None})
        before = _everything(c)
        got = self.run_it(_Bank(feed))
        self.assertEqual(
            {k: got[k] for k in ("accounts", "rows_read", "rows_tagged",
                                 "rows_unmatched", "errors")},
            {"accounts": 1, "rows_read": 4, "rows_tagged": 3,
             "rows_unmatched": 0, "errors": 0})
        # every other column of every row, and the row count, as it was
        self.assertEqual(_everything(c), before)
        who = _card_users_of(c)
        self.assertEqual(who["h-1"], _token(c, ROBIN))
        self.assertEqual(who["h-4"], _token(c, ROBIN))
        self.assertEqual(who["h-2"], _token(c, AVERY))
        self.assertIsNone(who["h-3"])
        # the card shows its two users, to be named
        self.assertEqual(
            {r["token"] for r in c.execute(
                "SELECT token FROM card_users WHERE account_id = %s",
                (CARD,)).fetchall()},
            {_token(c, ROBIN), _token(c, AVERY)})

    def test_a_tagged_row_reads_as_one_the_sync_tagged(self):
        c = self.conn
        feed = self.history()
        self.store(feed[:2])                       # stored before
        self.store([_feed_row("n-1", self.day + dt.timedelta(days=5), 19.0,
                              "INVENTED CAFE", ROBIN)], _key(c))  # synced
        self.run_it(_Bank(feed))
        web = _client(c)
        r = _name(web, CARD, _token(c, ROBIN), self.alex)
        self.assertEqual(r.status_code, 200, r.text)
        alex = people.parse_id(self.alex)
        self.assertEqual(_who(c, "n-1"), ("card_user", [(alex, 1.0)]))
        self.assertEqual(_who(c, "h-1"), _who(c, "n-1"))
        # the other cardholder is not named yet: the rules decide
        self.assertNotEqual(_who(c, "h-2")[0], "card_user")

    def test_a_second_run_tags_nothing(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        self.run_it(_Bank(feed))
        after = (_everything(c), _card_users_of(c))
        again = self.run_it(_Bank(feed))
        self.assertEqual((again["rows_tagged"], again["rows_already"]),
                         (0, 3))
        self.assertEqual((_everything(c), _card_users_of(c)), after)

    def test_a_dry_run_counts_and_writes_nothing(self):
        c = self.conn
        feed = self.history()
        self.store(feed)

        def state():
            return (_everything(c), _card_users_of(c),
                    {t: c.execute(f"SELECT count(*) AS n FROM {t}"
                                  ).fetchone()["n"]
                     for t in ("card_users", "job_runs", "txn_id_keys")})
        before = state()
        got = self.run_it(_Bank(feed), dry_run=True)
        self.assertEqual((got["dry_run"], got["rows_tagged"]), (True, 3))
        self.assertEqual(state(), before)

    def test_a_charge_a_person_answered_by_hand_is_left_alone(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        web = _client(c)
        r = web.post("/api/transactions/h-1/people",
                     json={"member": self.sam})
        self.assertEqual(r.status_code, 200, r.text)
        edit = c.execute("SELECT people_override FROM transactions "
                         "WHERE id = 'h-1'").fetchone()["people_override"]
        self.assertIsNotNone(edit)
        before = _everything(c)
        got = self.run_it(_Bank(feed))
        self.assertEqual((got["rows_tagged"], got["rows_edited"]), (2, 1))
        self.assertEqual(_everything(c), before)
        self.assertIsNone(_card_users_of(c)["h-1"])
        self.assertEqual(_who(c, "h-1")[0], "user")

    def test_a_row_that_has_a_card_user_keeps_it(self):
        c = self.conn
        feed = self.history()
        self.store(feed[:1], _key(c))              # the sync said Robin
        self.store(feed[1:2])
        said_now = [dict(feed[0], account_owner=AVERY), feed[1]]
        got = self.run_it(_Bank(said_now))
        self.assertEqual((got["rows_tagged"], got["rows_already"]), (1, 1))
        self.assertEqual(_card_users_of(c)["h-1"], _token(c, ROBIN))

    def test_a_card_whose_feed_names_no_one_is_skipped(self):
        c = self.conn
        feed = [dict(r, account_owner=None) for r in self.history()]
        self.store(feed)
        before = (_everything(c), _card_users_of(c))
        got = self.run_it(_Bank(feed))
        self.assertEqual(
            (got["accounts"], got["accounts_skipped"], got["rows_tagged"]),
            (0, 1, 0))
        self.assertEqual((_everything(c), _card_users_of(c)), before)
        self.assertEqual(c.execute(
            "SELECT count(*) AS n FROM card_users").fetchone()["n"], 0)

    def test_a_feed_row_the_household_does_not_hold_adds_nothing(self):
        c = self.conn
        feed = self.history()
        self.store(feed[:2])
        # the same id held on another card is not this card's row
        c.execute("INSERT INTO accounts (id, item_id, name, type, subtype) "
                  "VALUES ('p-other', 'it-p', 'Green Card', 'credit', "
                  "'credit card')")
        self.store([_feed_row("h-4", self.day, 8.0, "INVENTED BAKERY",
                              None, account="p-other")])
        before = _everything(c)
        got = self.run_it(_Bank(feed))
        self.assertEqual((got["rows_tagged"], got["rows_unmatched"]), (2, 1))
        self.assertEqual(_everything(c), before)
        self.assertIsNone(_card_users_of(c)["h-4"])

    def test_a_removed_row_is_not_tagged(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        # only Avery's charge is gone: tagging it would list a card user
        # with no charge to recognise them by
        c.execute("UPDATE transactions SET removed = 1 WHERE id = 'h-2'")
        before = _everything(c)
        got = self.run_it(_Bank(feed))
        self.assertEqual((got["rows_tagged"], got["rows_removed"]), (2, 1))
        self.assertEqual(_everything(c), before)
        self.assertIsNone(_card_users_of(c)["h-2"])
        self.assertEqual(
            {r["token"] for r in c.execute(
                "SELECT token FROM card_users").fetchall()},
            {_token(c, ROBIN)})

    def test_a_short_page_ends_the_read_whatever_the_total_says(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        handle = bank._handle

        def no_total(request):
            r = handle(request)
            body = json.loads(r.content)
            body.pop("total_transactions")
            return httpx.Response(200, text=json.dumps(body))
        bank.transport = httpx.MockTransport(no_total)
        with mock.patch.object(card_user_history, "PAGE", 3):
            got = self.run_it(bank)
        self.assertEqual((got["rows_read"], got["rows_tagged"]), (4, 3))
        self.assertEqual(len(bank.calls), 2)

    def test_a_history_that_moved_during_the_read_is_read_once_more(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        # a row arrives at the front between the two pages: every later
        # row shifts one place and the row at the seam is stepped over
        bank = _Bank(feed, grow_after=1)
        with mock.patch.object(card_user_history, "PAGE", 2):
            got = self.run_it(bank)
        self.assertEqual(got["rows_tagged"], 3)
        self.assertEqual(
            [k for k, v in _card_users_of(c).items() if v is None], ["h-3"])
        self.assertGreater(len(bank.calls), 3)

    def test_a_long_history_is_read_to_its_end(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        with mock.patch.object(card_user_history, "PAGE", 3):
            got = self.run_it(bank)
        self.assertEqual((got["rows_read"], got["rows_tagged"]), (4, 3))
        self.assertEqual([b["options"]["offset"] for _p, b in bank.calls],
                         [0, 3])


class TheReadIsOnlyARead(_Household):
    def test_it_reads_by_date_range_and_never_asks_for_a_live_pull(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        self.run_it(bank)
        self.assertEqual(set(bank.paths), {"/transactions/get"})
        for _path, body in bank.calls:
            self.assertNotIn("cursor", body)
            self.assertEqual(body["options"]["account_ids"], [CARD])
            self.assertLessEqual(body["start_date"], self.day.isoformat())
        it = c.execute("SELECT tx_cursor, status FROM items "
                       "WHERE id = 'it-p'").fetchone()
        self.assertEqual((it["tx_cursor"], it["status"]), ("c7", "ok"))
        self.assertEqual(c.execute(
            "SELECT count(*) AS n FROM sync_log").fetchone()["n"], 0)

    def test_the_cardholders_name_is_kept_nowhere(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        with self.assertLogs("oikonome", level="DEBUG") as logs:
            self.run_it(_Bank(feed))
            card_user_history.log.debug("end")
        dump = json.dumps([_everything(c), _card_users_of(c)]) + json.dumps(
            [r["j"] for r in c.execute(
                "SELECT to_jsonb(x) AS j FROM job_runs x").fetchall()],
            default=str) + "\n".join(logs.output)
        for name in ("ROBIN", "Avery", "robin", "avery"):
            self.assertNotIn(name, dump)

    def test_only_cards_on_a_live_plaid_connection_are_read(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        # a file-fed card and a bank account are never asked about
        self.assertEqual([r["id"] for r in card_user_history.cards(c)],
                         [CARD])
        c.execute("UPDATE items SET status = 'archived' WHERE id = 'it-p'")
        bank = _Bank(feed)
        got = self.run_it(bank)
        self.assertEqual((got["accounts"], bank.calls), (0, []))

    def test_a_card_with_nothing_left_to_tag_asks_the_bank_nothing(self):
        feed = self.history()
        self.store([r for r in feed if r["account_owner"]], _key(self.conn))
        bank = _Bank(feed)
        got = self.run_it(bank)
        self.assertEqual((got["accounts_skipped"], bank.calls), (1, []))

    def test_a_feed_that_cannot_be_read_changes_nothing(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        before = (_everything(c), _card_users_of(c))
        got = self.run_it(_Bank(feed, fail="INVALID_FIELD"))
        self.assertEqual((got["errors"], got["rows_tagged"]), (1, 0))
        self.assertEqual((_everything(c), _card_users_of(c)), before)
        # the try is written down, with the bank's code and nothing else
        note = json.loads(c.execute(
            "SELECT note FROM job_runs WHERE job = %s",
            (card_user_history.MARK + CARD,)).fetchone()["note"])
        self.assertEqual(note, {"state": "failed", "tries": 1,
                                "error": "INVALID_FIELD"})
        # a dry run that fails writes nothing at all
        c.execute("DELETE FROM job_runs")
        self.run_it(_Bank(feed, fail="ITEM_LOGIN_REQUIRED"), dry_run=True)
        self.assertEqual(c.execute(
            "SELECT count(*) AS n FROM job_runs").fetchone()["n"], 0)


class TheSyncReadsEachCardOnce(_Household):
    def setUp(self):
        super().setUp()
        self.tid = str(self.conn.execute(
            "SELECT current_setting('app.tenant_id') AS t").fetchone()["t"])
        # a connection linked long ago: an ordinary sync, not its first
        self.conn.execute("UPDATE items SET linked_at = now() - "
                          "interval '30 days' WHERE id = 'it-p'")

    def _sync(self, bank, ok=True):
        real = plaid.Client.for_tenant.__func__

        def for_tenant(cls, conn, transport=None):
            return real(cls, conn, transport=bank.transport)

        def synced(conn, item_id):
            if not ok:
                raise RuntimeError("invented outage")
            return {"added": 0}
        with mock.patch.object(worker.plaid, "sync", side_effect=synced), \
             mock.patch.object(worker.plaid, "sync_products",
                               return_value={"liabilities": 0,
                                             "holdings": 0}), \
             mock.patch.object(plaid.Client, "for_tenant",
                               classmethod(for_tenant)):
            worker.sync_tenant(self.tid)

    def test_a_sync_reads_a_cards_history_once(self):
        c = self.conn
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        self._sync(bank)
        self.assertEqual(_card_users_of(c)["h-1"], _token(c, ROBIN))
        asked = len(bank.calls)
        self.assertEqual(asked, 1)
        # a charge that arrives later without a card user is the sync's
        # to tag: the history is not read a second time
        self.store([_feed_row("h-9", self.day, 5.0, "INVENTED STAND",
                              None)])
        self._sync(bank)
        self.assertEqual(len(bank.calls), asked)

    def test_a_connection_whose_sync_failed_is_not_read(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        self._sync(bank, ok=False)
        self.assertEqual(bank.calls, [])
        self.assertIsNone(_card_users_of(self.conn)["h-1"])

    def test_a_card_that_could_not_be_read_is_tried_again(self):
        feed = self.history()
        self.store(feed)
        self._sync(_Bank(feed, fail="INSTITUTION_DOWN"))
        self.assertIsNone(_card_users_of(self.conn)["h-1"])
        bank = _Bank(feed)
        self._sync(bank)
        self.assertEqual(len(bank.calls), 1)
        self.assertIsNotNone(_card_users_of(self.conn)["h-1"])

    def _more_cards(self, feed, n):
        for k in range(n):
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, subtype) "
                "VALUES (%s, 'it-p', 'Card', 'credit', 'credit card')",
                (f"p-more-{k}",))
            feed.append(_feed_row(f"m-{k}", self.day, 9.0 + k,
                                  "INVENTED DINER", ROBIN,
                                  account=f"p-more-{k}"))
        self.store(feed)

    def _note(self, account):
        row = self.conn.execute(
            "SELECT note FROM job_runs WHERE job = %s",
            (card_user_history.MARK + account,)).fetchone()
        return json.loads(row["note"]) if row else None

    def test_a_write_the_database_turned_away_is_tried_again(self):
        # a deadlock, a lock that could not be had in time, a statement
        # cancelled: the write lost a race with another writer, and the
        # next pass reads the card again
        import psycopg
        feed = self.history()
        self.store(feed)
        for busy in (psycopg.errors.DeadlockDetected,
                     psycopg.errors.LockNotAvailable,
                     psycopg.errors.QueryCanceled,
                     psycopg.errors.SerializationFailure):
            self.conn.execute("DELETE FROM job_runs WHERE job = %s",
                              (card_user_history.MARK + CARD,))
            with mock.patch.object(card_user_history, "_tag",
                                   side_effect=busy("invented")):
                self._sync(_Bank(feed))
            self.assertIsNone(_card_users_of(self.conn)["h-1"])
            self.assertEqual(self._note(CARD)["state"], "retry",
                             busy.__name__)
        bank = _Bank(feed)
        self._sync(bank)
        self.assertEqual(len(bank.calls), 1)
        self.assertIsNotNone(_card_users_of(self.conn)["h-1"])
        self.assertEqual(self._note(CARD)["state"], "done")

    def test_a_write_that_is_wrong_is_not_tried_again(self):
        # a failure that would fail the same way every pass finishes the
        # card at once
        import psycopg
        feed = self.history()
        self.store(feed)
        with mock.patch.object(
                card_user_history, "_tag",
                side_effect=psycopg.errors.UndefinedColumn("invented")):
            self._sync(_Bank(feed))
        self.assertEqual(self._note(CARD)["state"], "failed")

    def test_a_card_that_can_never_be_read_does_not_hold_the_others_up(self):
        # two cards the bank no longer shares sort first; behind them,
        # cards that read fine
        c = self.conn
        feed = []
        for k in range(2):
            c.execute("INSERT INTO accounts (id, item_id, name, type, "
                      "subtype) VALUES (%s, 'it-p', 'Closed', 'credit', "
                      "'credit card')", (f"a-closed-{k}",))
            feed.append(_feed_row(f"c-{k}", self.day, 3.0, "INVENTED STALL",
                                  ROBIN, account=f"a-closed-{k}"))
        feed += self.history()
        self._more_cards(feed, 1)
        bank = _Bank(feed, fail_cards={"a-closed-0": "INVALID_FIELD",
                                       "a-closed-1": "INVALID_FIELD"})
        for _ in range(3):
            self._sync(bank)
        who = _card_users_of(c)
        self.assertEqual(who["h-1"], _token(c, ROBIN))
        self.assertEqual(who["m-0"], _token(c, ROBIN))
        # each was asked once, finished with its reason, never again
        self.assertEqual(self._note("a-closed-0"),
                         {"state": "failed", "tries": 1,
                          "error": "INVALID_FIELD"})
        self.assertEqual(
            sum(1 for _p, b in bank.calls
                if b["options"]["account_ids"][0].startswith("a-closed")), 2)

    def test_a_read_the_database_cancelled_is_marked_and_the_rest_read(self):
        # the database itself turns one card's read away, for real: a
        # statement cancelled on the sync's own connection, once outside
        # any transaction and once inside the write's. The card is marked
        # to try again on that same connection and the next card is read
        c = self.conn
        feed = self.history()
        self._more_cards(feed, 1)
        real_first, real_tag = (card_user_history._earliest_untagged,
                                card_user_history._tag)

        def cancelled(conn):
            conn.execute("SET statement_timeout = 30")
            try:
                conn.execute("SELECT pg_sleep(2)")
            finally:
                conn.execute("SET statement_timeout = 0")

        def first(conn, account_id):
            if account_id == CARD:
                cancelled(conn)
            return real_first(conn, account_id)

        def tag(conn, account_id, named, dry_run):
            if account_id == CARD:
                with conn.transaction():
                    conn.execute("SET LOCAL statement_timeout = 30")
                    conn.execute("SELECT pg_sleep(2)")
            return real_tag(conn, account_id, named, dry_run)

        for name, double in (("_earliest_untagged", first), ("_tag", tag)):
            c.execute("DELETE FROM job_runs")
            c.execute("UPDATE transactions SET card_user = NULL")
            with mock.patch.object(card_user_history, name, double):
                self._sync(_Bank(feed))
            self.assertEqual(self._note(CARD),
                             {"state": "retry", "tries": 1,
                              "error": card_user_history.DATABASE_BUSY},
                             name)
            self.assertIsNone(_card_users_of(c)["h-1"], name)
            self.assertEqual(_card_users_of(c)["m-0"], _token(c, ROBIN),
                             name)

    def test_a_passing_failure_is_tried_three_times_least_recent_first(self):
        feed = []
        for k in range(2):
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, subtype) "
                "VALUES (%s, 'it-p', 'Slow', 'credit', 'credit card')",
                (f"a-slow-{k}",))
            feed.append(_feed_row(f"s-{k}", self.day, 3.0, "INVENTED STALL",
                                  ROBIN, account=f"a-slow-{k}"))
        feed += self.history()
        self.store(feed)
        bank = _Bank(feed, fail_cards={"a-slow-0": "INSTITUTION_DOWN",
                                       "a-slow-1": "INSTITUTION_DOWN"})
        with mock.patch.object(plaid.Client, "RETRY_SLEEPS", ()):
            self._sync(bank)
            self.assertEqual(self._note("a-slow-0"),
                             {"state": "retry", "tries": 1,
                              "error": "INSTITUTION_DOWN"})
            # the card never tried goes before the two that failed
            self._sync(bank)
            self.assertEqual(_card_users_of(self.conn)["h-1"],
                             _token(self.conn, ROBIN))
            asked = [b["options"]["account_ids"][0] for _p, b in bank.calls]
            self.assertEqual(asked[2:], [CARD, "a-slow-0"])
            for _ in range(4):
                self._sync(bank)
        for k in range(2):
            self.assertEqual(self._note(f"a-slow-{k}"),
                             {"state": "failed", "tries": 3,
                              "error": "INSTITUTION_DOWN"})
        asked = [b["options"]["account_ids"][0] for _p, b in bank.calls]
        self.assertEqual(asked.count("a-slow-0"), 3)
        self.assertEqual(asked.count("a-slow-1"), 3)

    def test_a_rate_limit_is_a_passing_failure_under_any_code(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed, fail="TRANSACTIONS_LIMIT",
                     fail_type="RATE_LIMIT_EXCEEDED")
        with mock.patch.object(plaid.Client, "RETRY_SLEEPS", ()):
            self._sync(bank)
        self.assertEqual(self._note(CARD),
                         {"state": "retry", "tries": 1,
                          "error": "TRANSACTIONS_LIMIT"})
        self._sync(_Bank(feed))
        self.assertEqual(self._note(CARD)["state"], "done")

    def test_a_card_waiting_for_a_sign_in_uses_up_no_try(self):
        feed = self.history()
        self.store(feed)
        for code in sorted(plaid.REAUTH_CODES)[:2] + ["ITEM_LOGIN_REQUIRED"]:
            bank = _Bank(feed, fail=code)
            for _ in range(card_user_history.MAX_TRIES + 1):
                self._sync(bank)
            self.assertEqual(self._note(CARD),
                             {"state": "retry", "tries": 0, "error": code})
        # signed in again: the read is made
        self._sync(_Bank(feed))
        self.assertEqual(self._note(CARD),
                         {"state": "done", "read": 4, "tagged": 3})

    def test_the_operators_switch_holds_the_automatic_read_off(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        for word in ("off", " OFF ", "0", "false"):
            with mock.patch.dict(os.environ,
                                 {card_user_history.SWITCH: word}):
                self._sync(bank)
        self.assertEqual(bank.calls, [])
        # the command is not the automatic read: it still runs
        with mock.patch.dict(os.environ, {card_user_history.SWITCH: "off"}):
            got = self.run_it(bank)
        self.assertEqual(got["rows_tagged"], 3)

    def test_unset_or_empty_the_switch_is_on(self):
        for env in ({}, {card_user_history.SWITCH: ""},
                    {card_user_history.SWITCH: "on"}):
            with mock.patch.dict(os.environ, env):
                if not env:
                    os.environ.pop(card_user_history.SWITCH, None)
                self.assertTrue(card_user_history.automatic(), env)

    def test_the_demo_household_is_never_read(self):
        feed = self.history()
        self.store(feed)
        bank = _Bank(feed)
        with mock.patch("oikonome.web.demoguard.is_demo",
                        return_value=True):
            self._sync(bank)
        self.assertEqual(bank.calls, [])

    def test_the_command_reads_a_card_the_sync_gave_up_on(self):
        feed = self.history()
        self.store(feed)
        self._sync(_Bank(feed, fail="INVALID_FIELD"))
        self.assertEqual(self._note(CARD)["state"], "failed")
        got = self.run_it(_Bank(feed))
        self.assertEqual(got["rows_tagged"], 3)
        self.assertEqual(self._note(CARD),
                         {"state": "done", "read": 4, "tagged": 3})

    def test_a_pass_reads_a_few_cards_and_leaves_the_rest_for_the_next(self):
        c = self.conn
        feed = self.history()
        self._more_cards(feed, 3)
        bank = _Bank(feed)
        self._sync(bank)
        self.assertEqual(len(bank.calls),
                         card_user_history.AUTO_CARDS_PER_PASS)
        self._sync(bank)
        self._sync(bank)
        self.assertEqual(len(bank.calls), 4)
        self.assertEqual(
            [k for k, v in _card_users_of(c).items() if v is None], ["h-3"])


# an invented household id, and another spelling of the same one
TENANT = "6f1c2d3e-0a4b-4c5d-8e9f-0123456789ab"
TENANT_AS_TYPED = "{6F1C2D3E-0A4B-4C5D-8E9F-0123456789AB}"


class TheOperatorsDoor(unittest.TestCase):
    def test_an_id_that_is_no_household_id_does_nothing(self):
        argv = ["oikonome", "card-user-history", "--tenant", "t-1"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch("oikonome.db.tenancy.tenant_connect") as connect:
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit) as e:
                cli.main()
        self.assertEqual(e.exception.code, 2)
        self.assertIn("error", json.loads(out.getvalue()))
        connect.assert_not_called()

    def _run(self, argv, counts, *, lock=True):
        conn = mock.Mock()
        conn.execute.return_value.fetchone.return_value = {"ok": lock}
        with mock.patch.object(sys, "argv", ["oikonome", *argv]), \
                mock.patch("oikonome.db.tenancy.tenant_connect",
                           return_value=conn) as connect, \
                mock.patch.object(card_user_history, "run",
                                  return_value=counts) as run, \
                mock.patch("oikonome.jobs.worker.answer_sync_nudge"):
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit) as e:
                cli.main()
        connect.assert_called_once_with(TENANT)
        sql = [str(c.args[0]) for c in conn.execute.call_args_list]
        return e.exception.code, json.loads(out.getvalue()), run, conn, sql

    def test_the_command_prints_its_counts(self):
        counts = {"accounts": 1, "rows_tagged": 3, "errors": 0,
                  "dry_run": True}
        code, said, run, conn, sql = self._run(
            ["card-user-history", "--tenant", TENANT_AS_TYPED, "--dry-run"], counts)
        self.assertEqual((code, said), (0, counts))
        run.assert_called_once_with(conn, dry_run=True)
        conn.close.assert_called_once()
        # a dry run writes nothing, so it waits for nobody
        self.assertEqual(sql, [])

    def test_a_run_that_writes_holds_the_sync_lock(self):
        counts = {"rows_tagged": 3, "errors": 0, "dry_run": False}
        code, said, run, conn, sql = self._run(
            ["card-user-history", "--tenant", TENANT_AS_TYPED], counts)
        self.assertEqual((code, said), (0, counts))
        self.assertEqual(len(sql), 2)
        self.assertIn("pg_try_advisory_lock", sql[0])
        self.assertIn("pg_advisory_unlock", sql[1])
        self.assertEqual(conn.execute.call_args_list[0].args[1],
                         (f"oikonome:sync:{TENANT}",))
        conn.close.assert_called_once()

    def test_while_a_sync_runs_the_command_does_nothing(self):
        code, said, run, conn, sql = self._run(
            ["card-user-history", "--tenant", TENANT_AS_TYPED], {}, lock=False)
        self.assertEqual(code, 2)
        self.assertIn("error", said)
        run.assert_not_called()
        self.assertEqual(len(sql), 1)
        conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
