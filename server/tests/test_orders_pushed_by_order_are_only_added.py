"""A push that says `by_order` only ever adds rows. Each order is decided by
itself: rows are added to one side of it (purchases, refunds) only when
every row already stored there is accounted for by the rows sent and the
result stays within the total the order states. What cannot be decided
safely is refused and listed, and no stored row is ever changed or removed
(specs/store-orders-by-order.md, "The add rule").

All orders, products, labels and amounts here are invented.
"""
import datetime as dt
import itertools
import os
import pathlib
import random
import re
import threading
import time
import unittest
import uuid
from unittest import mock

from fastapi.testclient import TestClient

from oikonome.db import tenancy
from oikonome.engine.compat import as_date, jsonb
from oikonome.sync import amazon_orders, heartbeat
from oikonome.web.schemas.imports import AmazonPush, AmazonPushed

from .util import _ensure_db, make_db, write_config

ORDER = "900-0000001-0000001"
OTHER = "900-0000002-0000002"
THIRD = "900-0000003-0000003"
SEEDED = "900-0000050-0000001"
D = dt.date(2026, 3, 4)
CARD = "Visa - 1234"
ITEMS = [{"title": "Fabrikam desk lamp", "price": 32.0, "quantity": 1},
         {"title": "Contoso notebook", "price": 10.0, "quantity": 2}]
_ABSENT = object()


def day(n=0):
    return D + dt.timedelta(days=n)


def key(order, on, amount, *, account="main", refund=0):
    return amazon_orders.order_key(account, order, on, refund,
                                   round(amount * 100))


def row(order, on, amount, total, *, account="main", reading="list",
        refund=0, method=CARD, items=None, **over):
    """One pushed row, its key built from its own fields."""
    r = {"dedup_key": key(order, on, amount,
                          account="main" if account is _ABSENT else account,
                          refund=refund),
         "account": account, "date": on.isoformat(), "amount": amount,
         "payee": "Amazon", "seller": "", "memo": "Fabrikam desk lamp",
         "category": "Refunds" if refund else "Shopping",
         "order_number": order, "is_refund": refund,
         "payment_method": method,
         "items": [] if refund else (ITEMS if items is None else items),
         "order_total": total, "reading": reading}
    r.update(over)
    return {k: v for k, v in r.items() if v is not _ABSENT}


def stored(conn, order, on, amount, *, account="main", refund=0, method="",
           dedup_key=None, items=None):
    """A row an earlier import left behind."""
    k = dedup_key or key(order, on, amount, account=account, refund=refund)
    conn.execute(
        """INSERT INTO amazon_orders (dedup_key, account, date, amount, payee,
               memo, category, order_number, is_refund, payment_method,
               items_json, inserted_at)
           VALUES (%s, %s, %s, %s, 'Amazon', 'earlier memo', 'Earlier', %s,
                   %s, %s, %s, now() - interval '30 days')""",
        (k, account, as_date(on), amount, order, refund, method,
         jsonb(items or [])))
    return k


def rows_of(conn, order=None):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM amazon_orders ORDER BY dedup_key")
        if order is None or r["order_number"] == order]


def keys_of(conn, order=None):
    return [r["dedup_key"] for r in rows_of(conn, order)]


class Recording:
    """A connection that remembers every statement run through it."""

    def __init__(self, conn):
        self._conn = conn
        self.statements = []

    def execute(self, query, *a, **kw):
        self.statements.append(str(query))
        return self._conn.execute(query, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._conn, name)


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        # the label "main" is one this household already uses
        stored(self.conn, SEEDED, day(-90), -4.0)

    def push(self, rows, **kw):
        return amazon_orders.import_by_order(self.conn, rows, **kw)

    def assertNothingAdded(self, out):
        self.assertEqual(out["added"], [])
        self.assertEqual((out["new"], out["grew"]), (0, 0))


class AddRuleTests(Base):

    def test_a_new_order_within_its_total_is_stored(self):
        """An order the instance does not hold is stored row by row, with
        every column an ordinary push writes. Dropped, the push would be
        useless; stored partly, the order would be wrong for good."""
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(2), -18.0, 50.0)])
        self.assertEqual((out["new"], out["grew"], out["same"]), (1, 0, 0))
        self.assertEqual(out["added"], sorted([key(ORDER, day(), -32.0),
                                               key(ORDER, day(2), -18.0)]))
        self.assertEqual(out["refused"], [])
        got = rows_of(self.conn, ORDER)
        self.assertEqual(len(got), 2)
        for r in got:
            self.assertEqual((r["account"], r["payee"], r["category"],
                              r["category_source"], r["payment_method"],
                              r["is_refund"], r["memo"]),
                             ("main", "Amazon", "Shopping", "rules", CARD, 0,
                              "Fabrikam desk lamp"))
            self.assertEqual(r["items_json"], ITEMS)
            self.assertIsNotNone(r["inserted_at"])
        self.assertEqual(sorted(r["amount"] for r in got), [-32.0, -18.0])

    def test_a_new_order_above_its_total_is_refused_whole(self):
        """Rows that add up to more than the order says it cost hold a row
        read twice or a row that is not this order's. None is stored."""
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(2), -28.0, 50.0)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "sum"}])
        self.assertNothingAdded(out)
        self.assertEqual(keys_of(self.conn, ORDER), [])

    def test_the_same_order_pushed_twice_adds_nothing(self):
        """A re-run is harmless: every row pairs with itself."""
        rows = [row(ORDER, day(), -32.0, 50.0), row(ORDER, day(2), -18.0, 50.0)]
        self.push(rows)
        before = rows_of(self.conn)
        out = self.push(rows)
        self.assertEqual((out["new"], out["grew"], out["same"]), (0, 0, 1))
        self.assertNothingAdded(out)
        self.assertEqual(out["already_stored"], [])
        self.assertEqual(rows_of(self.conn), before)

    def test_an_order_stored_in_another_shape_is_frozen(self):
        """Stored as one row at its total, read now as two charges: the
        stored row is the same money in a shape this reading cannot map
        onto, so adding the charges would count the order twice."""
        stored(self.conn, ORDER, day(), -50.0, method="Visa")
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(1), -32.0, 50.0),
                         row(ORDER, day(3), -18.0, 50.0)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        self.assertEqual(out["same"], 0)
        self.assertEqual(rows_of(self.conn), before)

    def test_the_same_charge_a_day_apart_writes_nothing(self):
        """The same charge dated a day later by another reading is the
        stored charge: nothing is added and the stored date stays."""
        k = stored(self.conn, ORDER, day(), -50.0, method="Visa")
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(1), -50.0, 50.0)])
        self.assertEqual(out["same"], 1)
        self.assertNothingAdded(out)
        self.assertEqual(rows_of(self.conn), before)
        self.assertEqual(keys_of(self.conn, ORDER), [k])

    def test_a_later_charge_is_added_when_every_stored_charge_was_read(self):
        """An order still shipping grows: the stored charge is among the
        rows read, so the further charge is new money within the total."""
        stored(self.conn, ORDER, day(), -32.0, method=CARD)
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(5), -18.0, 50.0)])
        self.assertEqual((out["new"], out["grew"], out["same"]), (0, 1, 0))
        self.assertEqual(out["added"], [key(ORDER, day(5), -18.0)])
        self.assertEqual(len(keys_of(self.conn, ORDER)), 2)
        # and a further charge past the total is refused, not added
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(5), -18.0, 50.0),
                         row(ORDER, day(7), -1.0, 50.0)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "sum"}])
        self.assertNothingAdded(out)
        self.assertEqual(len(keys_of(self.conn, ORDER)), 2)

    def test_shipment_rows_after_charge_rows_add_nothing(self):
        """An export's per-shipment rows arriving after the card's charge
        rows are the same order in another shape (frozen) or the same rows
        (same); either way nothing is added."""
        self.push([row(ORDER, day(), -32.0, 50.0),
                   row(ORDER, day(2), -18.0, 50.0)])
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(1), -50.0, 50.0, reading="shipments",
                             method="Visa")])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        out = self.push([row(ORDER, day(1), -32.0, 50.0, reading="shipments",
                             method="Visa"),
                         row(ORDER, day(3), -18.0, 50.0, reading="shipments",
                             method="Visa")])
        self.assertEqual(out["same"], 1)
        self.assertNothingAdded(out)
        self.assertEqual(rows_of(self.conn), before)

    def test_a_refund_is_added_beside_untouched_purchases(self):
        """Purchases and refunds are decided apart. A refund for an order
        whose purchases are stored is added; the purchases stay as stored
        whether they pair (the order grew) or not (it is also listed)."""
        stored(self.conn, ORDER, day(), -50.0, method="Visa")
        before = rows_of(self.conn, ORDER)
        out = self.push([row(ORDER, day(), -50.0, 50.0),
                         row(ORDER, day(9), 18.0, 50.0, refund=1)])
        self.assertEqual((out["new"], out["grew"], out["same"]), (0, 1, 0))
        self.assertEqual(out["added"], [key(ORDER, day(9), 18.0, refund=1)])
        self.assertEqual(out["already_stored"], [])
        after = rows_of(self.conn, ORDER)
        self.assertEqual([r for r in after if not r["is_refund"]], before)
        self.assertEqual([(r["amount"], r["items_json"]) for r in after
                          if r["is_refund"]], [(18.0, [])])

        # purchases in a shape that cannot be mapped: frozen and listed,
        # and the refund is still added
        stored(self.conn, OTHER, day(), -50.0, method="Visa")
        out = self.push([row(OTHER, day(1), -32.0, 50.0),
                         row(OTHER, day(2), -18.0, 50.0),
                         row(OTHER, day(9), 18.0, 50.0, refund=1)])
        self.assertEqual(out["already_stored"], [OTHER])
        self.assertEqual(out["added"], [key(OTHER, day(9), 18.0, refund=1)])
        self.assertEqual((out["new"], out["grew"], out["same"]), (0, 1, 0))
        self.assertEqual(len(keys_of(self.conn, OTHER)), 2)

    def test_a_mid_order_shipment_freezes_in_both_orders_of_arrival(self):
        """One shipment of a larger order stored at its full price, the
        card's two smaller charges for it read later (or the reverse): the
        total alone would let both in and then block the order's real
        remaining charge. An unpaired stored row freezes the side."""
        stored(self.conn, ORDER, day(), -32.0, method="Visa")
        out = self.push([row(ORDER, day(1), -28.0, 120.0),
                         row(ORDER, day(1), -4.0, 120.0)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        self.assertEqual(len(keys_of(self.conn, ORDER)), 1)

        stored(self.conn, OTHER, day(1), -28.0, method=CARD)
        stored(self.conn, OTHER, day(1), -4.0, method=CARD)
        out = self.push([row(OTHER, day(), -32.0, 120.0, reading="shipments",
                             method="Visa")])
        self.assertEqual(out["already_stored"], [OTHER])
        self.assertNothingAdded(out)
        self.assertEqual(len(keys_of(self.conn, OTHER)), 2)


class RowAndGroupRefusalTests(Base):

    def test_two_rows_with_one_key_refuse_the_order(self):
        """The key cannot hold two charges of one order on one day for the
        same cents; keeping one would lose a real charge, so the order is
        refused, whatever methods the two rows name."""
        for methods in ((CARD, CARD), (CARD, "Visa - 9876"),
                        (CARD, "Gift card")):
            out = self.push([row(ORDER, day(), -18.0, 50.0, method=m)
                             for m in methods])
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "identical_charges"}])
            self.assertNothingAdded(out)
        self.assertEqual(keys_of(self.conn, ORDER), [])

    def test_a_bad_row_refuses_its_whole_order_and_no_other(self):
        """One unreadable row means the order was not read whole, so none
        of it is stored; the other orders of the push are not its fault."""
        bad = {
            "a bad date": {"date": "the fourth of March"},
            "no date": {"date": None},
            "a bad amount": {"amount": "lots"},
            "a boolean amount": {"amount": True},
            "an amount past any charge": {"amount": -1e15},
            "a zero amount": {"amount": 0,
                              "dedup_key": key(ORDER, day(1), 0)},
            "a fraction of a cent": {"amount": -20.005},
            "a purchase with a positive amount": {
                "amount": 18.0, "dedup_key": key(ORDER, day(1), 18.0)},
            "a text field that is a list": {"memo": ["x"]},
            "an odd refund flag": {"is_refund": "no"},
            "no key": {"dedup_key": None},
        }
        for what, over in bad.items():
            out = self.push([row(ORDER, day(), -32.0, 50.0),
                             dict(row(ORDER, day(1), -18.0, 50.0), **over),
                             row(OTHER, day(), -12.0, 12.0)])
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "bad_row"}], what)
            self.assertEqual(keys_of(self.conn, ORDER), [], what)
        self.assertEqual(keys_of(self.conn, OTHER), [key(OTHER, day(), -12.0)])
        # a row that is not an object at all belongs to no order
        out = self.push(["junk", row(THIRD, day(), -7.0, 7.0)])
        self.assertEqual(out["refused"], [{"order": "", "why": "bad_row"}])
        self.assertEqual(out["new"], 1)
        # a refund must be money back
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(4), -18.0, 50.0, refund=1)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "bad_row"}])

    def test_a_row_without_an_order_number_is_refused(self):
        """Without an order number a row cannot be decided with its
        order, and stored alone it could double any order it belongs to."""
        for missing in ("", None, _ABSENT, 0):
            r = row(ORDER, day(), -32.0, 50.0, order_number=missing)
            out = self.push([r, row(OTHER, day(), -12.0, 12.0)])
            self.assertEqual(out["refused"],
                             [{"order": "", "why": "no_order_number"}])
            self.assertEqual(out["groups"], 2)
        self.assertEqual(keys_of(self.conn, ORDER), [])
        self.assertEqual(keys_of(self.conn, ""), [])

    def test_a_key_that_disagrees_with_its_fields_is_refused(self):
        """The server builds the key from the row's own fields. A key
        that names another account, day, side or amount would be stored
        beside the row it really is, so its order is refused."""
        good = row(ORDER, day(), -32.0, 50.0)
        wrong = {
            "account": key(ORDER, day(), -32.0, account="partner"),
            "date": key(ORDER, day(1), -32.0),
            "side": key(ORDER, day(), -32.0, refund=1),
            "cents": key(ORDER, day(), -30.01),
            "order": key(OTHER, day(), -32.0),
            "spelling": key(ORDER, day(), -32.0).replace("-32.00", "-32.0"),
        }
        for what, k in wrong.items():
            out = self.push([dict(good, dedup_key=k),
                             row(ORDER, day(2), -18.0, 50.0)])
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "key_mismatch"}], what)
        self.assertEqual(keys_of(self.conn, ORDER), [])
        # the account in the key is the label as stored: absent means the
        # default label, and an odd spelling of the day is the day
        r = row(ORDER, day(), -32.0, 32.0, account=_ABSENT,
                date=day().isoformat() + "T09:30:00Z")
        out = self.push([r])
        self.assertEqual(out["added"], [key(ORDER, day(), -32.0)])
        self.assertEqual([(x["date"], x["account"])
                          for x in rows_of(self.conn, ORDER)],
                         [(day(), "main")])

    def test_rows_disagreeing_on_account_total_or_reading_refuse_the_order(self):
        """An order's rows come from one reading of one order under one
        account. Rows that disagree were not read together."""
        stored(self.conn, "900-0000050-0000009", day(-80), -4.0,
               account="partner")
        cases = {
            "mixed_account": [row(ORDER, day(), -32.0, 50.0),
                              row(ORDER, day(1), -18.0, 50.0,
                                  account="partner")],
            "mixed_total": [row(ORDER, day(), -32.0, 50.0),
                            row(ORDER, day(1), -18.0, 50.01)],
            "mixed_reading": [row(ORDER, day(), -32.0, 50.0),
                              row(ORDER, day(1), -18.0, 50.0,
                                  reading="order_view")],
        }
        for why, rows in cases.items():
            out = self.push(rows)
            self.assertEqual(out["refused"], [{"order": ORDER, "why": why}])
            self.assertNothingAdded(out)
        self.assertEqual(keys_of(self.conn, ORDER), [])

    def test_an_order_without_a_total_or_with_an_unknown_reading_is_refused(self):
        """The total is the bound and the reading says how far to trust
        the rows. Without either the order cannot be judged."""
        for total in (_ABSENT, None, "abc", -50.0, True, [50], 1e15, 50.005):
            out = self.push([row(ORDER, day(), -32.0, total)])
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "no_total"}], total)
        for reading in (_ABSENT, None, "", "partial", "LIST", 3, ["list"]):
            out = self.push([row(ORDER, day(), -32.0, 50.0, reading=reading)])
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "unknown_reading"}],
                             reading)
        self.assertEqual(keys_of(self.conn, ORDER), [])
        # every known reading is taken
        for n, reading in enumerate(amazon_orders.READINGS):
            order = f"900-0000010-000000{n}"
            out = self.push([row(order, day(), -32.0, 50.0, reading=reading)])
            self.assertEqual(out["new"], 1, reading)


class AccountTests(Base):

    def test_an_order_stored_under_another_account_is_refused(self):
        """The label is part of the key, so the same order pushed under a
        second label would be stored a second time."""
        stored(self.conn, ORDER, day(), -50.0, account="partner")
        out = self.push([row(ORDER, day(), -50.0, 50.0)])
        self.assertEqual(out["other_account"], [ORDER])
        self.assertNothingAdded(out)
        self.assertEqual(out["refused"], [])
        self.assertEqual(len(keys_of(self.conn, ORDER)), 1)

    def test_an_unknown_account_is_refused_until_confirmed_as_new(self):
        """A label the household has never used is more likely a typing
        slip than a new account; stored, it would start a second account
        holding copies of the first. It is taken only when the push says,
        with the same spelling, that the label is new."""
        rows = [row(ORDER, day(), -50.0, 50.0, account="Main")]
        for confirm in (None, "main", "Main ", "MAIN"):
            out = self.push(rows, new_account=confirm)
            self.assertEqual(out["unknown_account"], [ORDER], confirm)
            self.assertFalse(out["account_known"])
            self.assertNothingAdded(out)
        self.assertEqual(keys_of(self.conn, ORDER), [])
        out = self.push(rows, new_account="Main")
        self.assertEqual(out["new"], 1)
        self.assertFalse(out["account_known"])
        # from then on the label is one the household uses
        out = self.push([row(OTHER, day(), -8.0, 8.0, account="Main")])
        self.assertEqual(out["new"], 1)
        self.assertTrue(out["account_known"])
        # a label a person rule names is known without any stored order
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('amazon_account', 'partner', '[]'::jsonb)")
        out = self.push([row(THIRD, day(), -8.0, 8.0, account="partner")])
        self.assertEqual(out["new"], 1)
        self.assertTrue(out["account_known"])


class PairingTests(Base):

    def test_a_card_row_and_a_gift_card_row_of_equal_cents_do_not_pair(self):
        """A card charge and a balance payment of the same cents a few
        days apart are two payments. Taken for one, the second would never
        be stored; so the stored one stays unpaired and the side freezes."""
        stored(self.conn, ORDER, day(), -18.0, method="Gift card")
        out = self.push([row(ORDER, day(5), -18.0, 40.0, method=CARD)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        self.assertEqual(out["same"], 0)

        stored(self.conn, OTHER, day(), -18.0, method=CARD)
        out = self.push([row(OTHER, day(5), -18.0, 40.0, method="Gift card")])
        self.assertEqual(out["already_stored"], [OTHER])
        self.assertNothingAdded(out)
        # a balance row re-read a day later is the same payment
        stored(self.conn, THIRD, day(), -18.0, method="Gift card")
        out = self.push([row(THIRD, day(1), -18.0, 40.0, method="Gift card")])
        self.assertEqual(out["same"], 1)

    def test_different_last_fours_do_not_pair_and_a_digitless_method_pairs(self):
        """Two different cards are two charges; a stored row that names
        only the card type may be either card's charge."""
        stored(self.conn, ORDER, day(), -18.0, method=CARD)
        out = self.push([row(ORDER, day(2), -18.0, 40.0,
                             method="Visa - 9876")])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        for n, method in enumerate(("Visa", "", "unknown",
                                    "Not on a card charge", "Visa ****9876")):
            order = f"900-0000020-000000{n}"
            stored(self.conn, order, day(), -18.0, method=method)
            out = self.push([row(order, day(2), -18.0, 40.0,
                                 method="Visa - 9876")])
            self.assertEqual(out["same"], 1, method)
            self.assertNothingAdded(out)
        # the near-date pairing reaches ten days and no further
        stored(self.conn, OTHER, day(), -18.0, method="Visa")
        out = self.push([row(OTHER, day(10), -18.0, 40.0)])
        self.assertEqual(out["same"], 1)
        stored(self.conn, THIRD, day(), -18.0, method="Visa")
        out = self.push([row(THIRD, day(11), -18.0, 40.0)])
        self.assertEqual(out["already_stored"], [THIRD])

    def test_pairing_does_not_depend_on_the_order_of_the_rows(self):
        """Pairing works in a fixed order, so the same push in any row
        order gets the same answer; an answer that moved with the order of
        the rows could add a row on one run and refuse it on the next."""
        stored(self.conn, ORDER, day(), -18.0, method="Visa")
        stored(self.conn, ORDER, day(5), -18.0, method=CARD)
        stored(self.conn, ORDER, day(6), -18.0, method="Visa")
        rows = [row(ORDER, day(1), -18.0, 120.0, method="Visa - 9876"),
                row(ORDER, day(4), -18.0, 120.0, method=CARD),
                row(ORDER, day(6), -18.0, 120.0, method=CARD),
                row(ORDER, day(8), -15.0, 120.0, method=CARD),
                row(OTHER, day(), -9.0, 9.0),
                row(ORDER, day(9), 12.0, 120.0, refund=1)]
        answers = [self.push(list(p), dry_run=True)
                   for p in itertools.permutations(rows)]
        for a in answers[1:]:
            self.assertEqual(a, answers[0])
        # the same key pairs first, then the nearest that does not
        # contradict: every stored row is accounted for, one charge is new
        self.assertEqual(answers[0]["added"],
                         sorted([key(ORDER, day(8), -15.0),
                                 key(ORDER, day(9), 12.0, refund=1),
                                 key(OTHER, day(), -9.0)]))
        self.assertEqual(answers[0]["already_stored"], [])

    def test_a_tie_goes_to_the_earlier_stored_row(self):
        """Two stored rows equally near: the earlier is taken, so the
        later one stays unpaired and the side freezes, in every run."""
        stored(self.conn, ORDER, day(), -18.0, method="Visa")
        stored(self.conn, ORDER, day(4), -18.0, method="Visa")
        out = self.push([row(ORDER, day(2), -18.0, 120.0)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)


class PlainPairing:
    """The pairing rule as the spec words it, one comparison at a time."""

    @staticmethod
    def pair(stored_rows, pushed, windowed):
        free = {amazon_orders._plain_zero(s["dedup_key"]): s
                for s in stored_rows}
        left = [p for p in pushed
                if free.pop(amazon_orders._plain_zero(p["key"]), None) is None]
        unpaired = []
        for p in sorted(left, key=lambda p: (p["date"], p["cents"],
                                             p["method"], p["key"])):
            near = [(abs((s["date"] - p["date"]).days), s["date"], k)
                    for k, s in free.items()
                    if amazon_orders._stored_cents(s["amount"]) == p["cents"]
                    and not amazon_orders.methods_contradict(
                        p["method"], s["payment_method"])]
            if windowed:
                near = [n for n in near
                        if n[0] <= amazon_orders.PAIR_WINDOW_DAYS]
            if near:
                del free[min(near)[2]]
            else:
                unpaired.append(p)
        return unpaired, bool(free)


class LargePushTests(Base):

    METHODS = (CARD, "Visa - 5678", "Mastercard - 1234", "Visa", "",
               "Gift card", "Amazon Visa points", "Not on a card charge")

    def test_pairing_answers_as_the_rule_compared_row_by_row(self):
        rng = random.Random(20260304)
        for _ in range(1500):
            span = rng.choice((3, 15, 60))
            first = rng.choice((D, dt.date.min))

            def some():
                return (first + dt.timedelta(days=rng.randrange(span)),
                        rng.choice((-1100, -1100, -2300)),
                        rng.choice(self.METHODS))
            held = []
            for n in range(rng.randrange(12)):
                on, cents, method = some()
                held.append({"dedup_key": rng.choice((
                    f"older-{rng.randrange(99)}-{n}",
                    amazon_orders.order_key("main", ORDER, on, 0, cents))),
                    "date": on, "amount": cents / 100,
                    "payment_method": method})
            pushed = []
            for _ in range(rng.randrange(12)):
                on, cents, method = some()
                pushed.append({"key": amazon_orders.order_key(
                    "main", ORDER, on, 0, cents),
                    "date": on, "cents": cents, "method": method})
            for windowed in (True, False):
                self.assertEqual(
                    amazon_orders._pair(held, pushed, windowed),
                    PlainPairing.pair(held, pushed, windowed))

    def _reads_while(self, rows):
        """The push's answer, and how often a stored amount was read."""
        real, reads = amazon_orders._stored_cents, []

        def counted(amount):
            reads.append(amount)
            return real(amount)

        with mock.patch.object(amazon_orders, "_stored_cents", counted):
            return self.push(rows, dry_run=True), len(reads)

    def test_a_push_reads_each_stored_row_without_an_order_number_once(self):
        for n in range(30):
            stored(self.conn, "", day(n), -(100 + n), dedup_key=f"older-{n}")
        out, reads = self._reads_while(
            [row(f"900-0000009-{n:07d}", day(), -(500 + n), 500 + n)
             for n in range(30)])
        self.assertEqual(out["new"], 30)
        self.assertLessEqual(reads, 30)

    def test_a_push_reads_each_stored_row_of_its_order_a_fixed_number_of_times(
            self):
        for n in range(30):
            stored(self.conn, ORDER, day(n), -(100 + n))
        out, reads = self._reads_while(
            [row(ORDER, day(n), -(500 + n), 99999) for n in range(30)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertLessEqual(reads, 2 * 30)


    def _cpu_seconds(self, call):
        """This thread's own processor time: what the web process loses to
        the push, whatever else the machine is doing."""
        began = time.thread_time()
        out = call()
        return out, time.thread_time() - began

    def _store_many(self, order, n):
        self.conn.execute(
            """INSERT INTO amazon_orders (dedup_key, account, date, amount,
                   payee, order_number, is_refund, payment_method)
               SELECT 'older-' || i, 'main', date '1990-01-01' + 2 * i, -11,
                      'Amazon', %s, 0, 'Visa - 5678'
                 FROM generate_series(0, %s) i""", (order, n - 1))

    def test_ten_thousand_rows_against_ten_thousand_stored_stay_cheap(self):
        n = amazon_orders.MAX_ORDERS
        first = dt.date(1990, 1, 2)
        self._store_many(ORDER, n)
        rows = [row(ORDER, first + dt.timedelta(days=2 * i), -11, 10 ** 6,
                    items=[]) for i in range(n)]
        out, spent = self._cpu_seconds(lambda: self.push(rows, dry_run=True))
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertLess(spent, 15)
        self.conn.execute("UPDATE amazon_orders SET order_number = '',"
                          " date = date + 40000")
        out, spent = self._cpu_seconds(lambda: self.push(rows, dry_run=True))
        self.assertEqual(len(out["added"]), n)
        self.assertLess(spent, 15)

    def test_an_ordinary_push_of_ten_thousand_new_orders_stays_cheap(self):
        n = amazon_orders.MAX_ORDERS
        self._store_many(ORDER, n)
        first = dt.date(1990, 1, 2)
        rows = [{"dedup_key": f"k{i}", "amount": -11, "order_number": ORDER,
                 "date": (first + dt.timedelta(days=2 * i)).isoformat()}
                for i in range(n)]
        out, spent = self._cpu_seconds(
            lambda: amazon_orders.import_orders(self.conn, rows))
        self.assertEqual(out["new"] + out["date_drift_refreshed"], n)
        self.assertLess(spent, 30)

    def test_the_row_an_ordinary_push_re_dates_is_the_one_the_rule_names(self):
        rng = random.Random(20260305)
        amounts = (-11, -11.004, -11.005, -11.01, -23)
        found = 0
        for _ in range(60):
            self.conn.execute("DELETE FROM amazon_orders")
            for n in range(rng.randrange(1, 9)):
                stored(self.conn, rng.choice((ORDER, ORDER, OTHER, "")),
                       day(rng.randrange(30)), rng.choice(amounts),
                       account=rng.choice(("main", "main", "two")),
                       refund=int(rng.random() < .2), dedup_key=f"older-{n}")
            sent = ["older-0", "k"]
            for _ in range(6):
                on, amount = day(rng.randrange(30)), rng.choice(amounts)
                rule = self.conn.execute(
                    """SELECT dedup_key FROM amazon_orders
                       WHERE account = 'main' AND order_number = %s
                         AND is_refund = 0 AND ABS(amount - %s) < 0.005
                         AND date != %s AND ABS(date - %s) <= 10
                         AND NOT (dedup_key = ANY(%s))""",
                    (ORDER, float(amount), on, on, sent)).fetchall()
                want = rule[0]["dedup_key"] if len(rule) == 1 else None
                got = amazon_orders._Redates(self.conn, [
                    {"dedup_key": k, "order_number": ORDER} for k in sent
                ]).take("main", ORDER, 0, on, float(amount))
                self.assertEqual(got, want)
                found += want is not None
        self.assertGreater(found, 30)


class TotalOnlyTests(Base):

    def test_a_total_only_row_is_stored_only_into_an_empty_order(self):
        """One row at the order's total is the weakest reading; it is
        stored only where nothing is, and within its own total."""
        out = self.push([row(ORDER, day(), -50.0, 50.0, reading="total_only",
                             method="unknown")])
        self.assertEqual(out["new"], 1)
        self.assertEqual(keys_of(self.conn, ORDER),
                         [key(ORDER, day(), -50.0)])
        out = self.push([row(OTHER, day(), -50.01, 50.0,
                             reading="total_only")])
        self.assertEqual(out["refused"], [{"order": OTHER, "why": "sum"}])
        # a stored refund alone leaves the purchases empty
        stored(self.conn, THIRD, day(3), 10.0, refund=1)
        out = self.push([row(THIRD, day(), -50.0, 50.0,
                             reading="total_only")])
        self.assertEqual(out["grew"], 1)

    def test_a_total_only_row_against_stored_charges_adds_nothing(self):
        """Against anything stored a total-only row never adds: it is the
        stored charge (however far apart in date: the total is dated the
        order's day, the charge when it shipped) or the order is listed."""
        stored(self.conn, ORDER, day(40), -50.0, method=CARD)
        stored(self.conn, OTHER, day(1), -32.0, method=CARD)
        stored(self.conn, OTHER, day(3), -18.0, method=CARD)
        # a stored balance payment is not a card total's row
        stored(self.conn, THIRD, day(1), -50.0, method="Gift card")
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(), -50.0, 50.0, reading="total_only",
                             method="unknown")])
        self.assertEqual(out["same"], 1)
        self.assertNothingAdded(out)
        self.assertEqual(out["already_stored"], [])
        out = self.push([row(OTHER, day(), -50.0, 50.0, reading="total_only",
                             method="unknown")])
        self.assertEqual(out["already_stored"], [OTHER])
        self.assertNothingAdded(out)
        out = self.push([row(THIRD, day(), -50.0, 50.0, reading="total_only",
                             method=CARD)])
        self.assertEqual(out["already_stored"], [THIRD])
        self.assertNothingAdded(out)
        self.assertEqual(rows_of(self.conn), before)

    def test_charge_rows_for_an_order_stored_at_its_total_are_same_or_frozen(self):
        """An order stored as one row at its total is never replaced by
        charge rows that arrive later: one charge of the same cents is
        that row, anything else is another shape."""
        self.push([row(ORDER, day(), -50.0, 50.0, reading="total_only",
                       method="unknown")])
        self.push([row(OTHER, day(), -50.0, 50.0, reading="total_only",
                       method="unknown")])
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(3), -50.0, 50.0)])
        self.assertEqual(out["same"], 1)
        self.assertNothingAdded(out)
        out = self.push([row(OTHER, day(3), -32.0, 50.0),
                         row(OTHER, day(5), -18.0, 50.0)])
        self.assertEqual(out["already_stored"], [OTHER])
        self.assertNothingAdded(out)
        self.assertEqual(rows_of(self.conn), before)

    def test_a_total_only_group_with_two_rows_or_a_refund_is_refused(self):
        """A total-only reading is one purchase row by definition; more
        rows, or a refund, is a reading that contradicts itself."""
        cases = [
            [row(ORDER, day(), -32.0, 50.0, reading="total_only"),
             row(ORDER, day(1), -18.0, 50.0, reading="total_only")],
            [row(ORDER, day(), -50.0, 50.0, reading="total_only"),
             row(ORDER, day(4), 10.0, 50.0, reading="total_only", refund=1)],
            [row(ORDER, day(4), 10.0, 50.0, reading="total_only", refund=1)],
        ]
        for rows in cases:
            out = self.push(rows)
            self.assertEqual(out["refused"],
                             [{"order": ORDER, "why": "total_only_shape"}])
            self.assertNothingAdded(out)
        self.assertEqual(keys_of(self.conn, ORDER), [])


class BoundAndInsertOnlyTests(Base):

    def test_refunds_above_the_order_total_are_refused(self):
        """An order cannot refund more than it cost; refunds past the
        total hold a refund read twice or one of another order."""
        stored(self.conn, ORDER, day(), -50.0, method=CARD)
        out = self.push([row(ORDER, day(), -50.0, 50.0),
                         row(ORDER, day(5), 60.0, 50.0, refund=1)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "sum"}])
        self.assertNothingAdded(out)
        out = self.push([row(ORDER, day(5), 32.0, 50.0, refund=1)])
        self.assertEqual(out["added"], [key(ORDER, day(5), 32.0, refund=1)])
        out = self.push([row(ORDER, day(5), 32.0, 50.0, refund=1),
                         row(ORDER, day(8), 32.0, 50.0, refund=1)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "sum"}])
        self.assertEqual(len(keys_of(self.conn, ORDER)), 2)
        # one side above its total refuses the order whole: the purchases
        # of the same push are not stored either
        out = self.push([row(OTHER, day(), -50.0, 50.0),
                         row(OTHER, day(5), 60.0, 50.0, refund=1)])
        self.assertEqual(out["refused"], [{"order": OTHER, "why": "sum"}])
        self.assertEqual(keys_of(self.conn, OTHER), [])

    def _every_outcome(self):
        """Stored rows and one push that together reach every outcome."""
        c = self.conn
        o = [f"900-0000030-00000{n:02d}" for n in range(12)]
        stored(c, o[0], day(), -50.0, method="Visa")              # same
        stored(c, o[1], day(), -32.0, method=CARD)                # grew
        stored(c, o[2], day(), -50.0, method="Visa")              # frozen
        stored(c, o[3], day(), -50.0, account="partner")          # other
        stored(c, o[4], day(), -50.0, method="Visa")              # sum
        stored(c, o[5], day(), -50.0, method="Visa")              # itemless
        stored(c, o[6], day(20), -50.0, method="Visa")            # total-only
        stored(c, o[7], day(), -50.0, method="Visa",
               dedup_key="legacy-key-7")                          # old key
        rows = [
            row(o[0], day(1), -50.0, 50.0),
            row(o[1], day(), -32.0, 50.0), row(o[1], day(4), -18.0, 50.0),
            row(o[2], day(1), -32.0, 50.0), row(o[2], day(2), -18.0, 50.0),
            row(o[3], day(), -50.0, 50.0),
            row(o[4], day(), -50.0, 50.0), row(o[4], day(3), -9.0, 50.0),
            row(o[5], day(), -50.0, 50.0),
            row(o[6], day(), -50.0, 50.0, reading="total_only"),
            row(o[7], day(), -50.0, 50.0),
            row(o[8], day(), -12.0, 12.0),                        # new
            row(o[9], day(), -12.0, 12.0, account="elsewhere"),   # unknown
            row(o[10], day(), -12.0, 12.0, date="never"),         # bad row
            row(o[11], day(), -12.0, 12.0), row(o[11], day(), -12.0, 12.0),
            row(o[0], day(9), 4.0, 50.0, refund=1),               # refund
        ]
        return o, rows

    def test_the_path_never_deletes_or_updates_an_order_row(self):
        """Nothing stored is changed in any column or removed, whatever
        the push holds: no re-dating, no filling of an empty item list.
        And the path issues no DELETE and no UPDATE on the orders table."""
        o, rows = self._every_outcome()
        before = rows_of(self.conn)
        rec = Recording(self.conn)
        out = amazon_orders.import_by_order(rec, rows)
        after = {r["dedup_key"]: r for r in rows_of(self.conn)}
        for r in before:
            self.assertEqual(after[r["dedup_key"]], r)
        self.assertEqual(len(after), len(before) + len(out["added"]))
        self.assertEqual(len(out["added"]), 3)
        self.assertEqual((out["new"], out["grew"], out["same"]), (1, 2, 3))
        self.assertEqual(out["already_stored"], [o[2]])
        self.assertEqual(out["other_account"], [o[3]])
        self.assertEqual(out["unknown_account"], [o[9]])
        self.assertEqual(out["refused"],
                         [{"order": o[4], "why": "sum"},
                          {"order": o[10], "why": "bad_row"},
                          {"order": o[11], "why": "identical_charges"}])
        touching = [s for s in rec.statements if re.search(
            r"\b(DELETE\s+FROM|UPDATE|TRUNCATE|MERGE\s+INTO)\s+(ONLY\s+)?"
            r"amazon_orders\b", s, re.IGNORECASE)]
        self.assertEqual(touching, [])
        self.assertTrue(any("INSERT INTO amazon_orders" in s
                            for s in rec.statements))
        self.assertFalse(any("DO UPDATE" in s and "amazon_orders" in s
                             for s in rec.statements))

    def test_a_dry_run_writes_nothing_stamps_nothing_and_answers_the_same(self):
        """A dry run is the real decision without the writing: the same
        answer, no row, no heartbeat, no matcher run."""
        o, rows = self._every_outcome()
        before = rows_of(self.conn)
        rec = Recording(self.conn)
        dry = amazon_orders.import_by_order(rec, rows, dry_run=True,
                                            source="plugin")
        self.assertEqual(rows_of(self.conn), before)
        self.assertEqual(self.conn.execute(
            "SELECT count(*) AS n FROM script_heartbeats").fetchone()["n"], 0)
        self.assertFalse(any(re.search(r"\b(INSERT|UPDATE|DELETE)\b", s)
                             for s in rec.statements), rec.statements)
        self.assertIsNone(dry["amazon_match"])
        self.assertIs(dry["dry_run"], True)
        real = self.push(rows, source="plugin")
        self.assertIs(real["dry_run"], False)
        self.assertIsNotNone(real["amazon_match"])
        for a in (dry, real):
            del a["dry_run"], a["amazon_match"]
        self.assertEqual(dry, real)
        self.assertEqual(len(rows_of(self.conn)), len(before) + 3)
        # the connection check: no order at all, and no lock is waited on
        rec = Recording(self.conn)
        out = amazon_orders.import_by_order(rec, [], dry_run=True)
        self.assertEqual((out["pushed"], out["groups"], out["added"]),
                         (0, 0, []))
        self.assertIn("main", out["known_accounts"])
        self.assertFalse(any("pg_advisory" in s for s in rec.statements))
        with self.assertRaises(ValueError):
            self.push([])

    def test_the_answer_lists_known_accounts_and_counts_per_order(self):
        """The counts are of orders, each counted as it is decided, and
        the labels are the ones the household's orders and person rules
        name, so a client offers only real ones."""
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares, enabled) VALUES "
            "('amazon_account', 'partner', '[]'::jsonb, true), "
            "('amazon_account', 'old label', '[]'::jsonb, false), "
            "('merchant', 'not a label', '[]'::jsonb, true)")
        stored(self.conn, "900-0000050-0000008", day(-70), -4.0,
               account="Zed")
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(1), -18.0, 50.0),
                         row(OTHER, day(), -8.0, 8.0),
                         row(THIRD, day(), -8.0, 8.0, account="nobody")])
        self.assertEqual(out["known_accounts"],
                         ["Zed", "main", "old label", "partner"])
        self.assertIs(out["account_known"], False)
        self.assertEqual((out["ok"], out["by_order"], out["pushed"],
                          out["groups"], out["new"], out["grew"], out["same"]),
                         (True, True, 4, 3, 2, 0, 0))
        self.assertEqual(len(out["added"]), 3)
        self.assertEqual(set(out), {
            "ok", "by_order", "dry_run", "pushed", "groups", "account_known",
            "known_accounts", "new", "grew", "same", "added",
            "already_stored", "other_account", "unknown_account", "refused",
            "amazon_match"})
        # a second push: one order the same, one grown by a refund
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(1), -18.0, 50.0),
                         row(ORDER, day(6), 18.0, 50.0, refund=1),
                         row(OTHER, day(), -8.0, 8.0)])
        self.assertEqual((out["groups"], out["new"], out["grew"], out["same"]),
                         (2, 0, 1, 1))
        self.assertIs(out["account_known"], True)

    def test_a_key_held_by_a_row_of_another_order_freezes_the_order(self):
        """A stored row may hold the pushed key under other fields (a row
        written before keys were checked). The key is taken, so the order
        cannot be stored as read; it is listed and nothing is written."""
        k = key(ORDER, day(), -32.0)
        stored(self.conn, OTHER, day(), -32.0, dedup_key=k)
        before = rows_of(self.conn)
        out = self.push([row(ORDER, day(), -32.0, 50.0),
                         row(ORDER, day(1), -18.0, 50.0)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        self.assertEqual(rows_of(self.conn), before)

    def test_a_stored_charge_without_an_order_number_freezes_the_order(self):
        """A row stored without an order number cannot be found by the
        order it belongs to. One on the same account, for the same cents,
        within the pairing window may be this order's charge, so the order
        is listed and nothing is written; added, it would be stored twice."""
        stored(self.conn, "", day(), -50.0, method=CARD,
               dedup_key="legacy-key-1")
        before = rows_of(self.conn)
        stored(self.conn, "  ", day(), -77.0, method=CARD,
               dedup_key="legacy-key-2")
        out = self.push([row(THIRD, day(3), -77.0, 77.0)])
        self.assertEqual(out["already_stored"], [THIRD])
        self.assertNothingAdded(out)
        for on in (day(), day(10), day(-10)):
            out = self.push([row(ORDER, on, -50.0, 50.0),
                             row(OTHER, day(), -9.0, 9.0)])
            self.assertEqual(out["already_stored"], [ORDER])
            self.assertEqual(keys_of(self.conn, ORDER), [])
        self.assertEqual([r for r in rows_of(self.conn)
                          if r["order_number"] != OTHER
                          and r["dedup_key"] != "legacy-key-2"], before)
        # only one of the order's rows resembles it: the order still waits
        out = self.push([row(ORDER, day(1), -50.0, 70.0),
                         row(ORDER, day(2), -18.0, 70.0)])
        self.assertEqual(out["already_stored"], [ORDER])
        self.assertNothingAdded(out)
        # other cents, another account, the other side, or further away
        # in date is not that charge
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('amazon_account', 'partner', '[]'::jsonb)")
        for n, r in enumerate((
                row("900-0000060-0000001", day(), -50.01, 50.01),
                row("900-0000060-0000002", day(), -50.0, 50.0,
                    account="partner"),
                row("900-0000060-0000003", day(11), -50.0, 50.0))):
            out = self.push([r])
            self.assertEqual((out["new"], out["already_stored"]), (1, []), n)

    def test_an_oversize_order_number_account_or_key_is_a_bad_row(self):
        """A text the key is built from that is longer than any real one
        cannot be indexed; stored, it fails the write and takes the whole
        push with it. It is one bad row, and the other orders are stored."""
        long = "x" * 4000 + uuid.uuid4().hex * 125
        cases = [
            (row(long, day(), -9.0, 9.0), ""),
            (row(ORDER, day(), -9.0, 9.0, account=long), ORDER),
            (dict(row(ORDER, day(), -9.0, 9.0), dedup_key=long), ORDER),
            (row("9" * 201, day(), -9.0, 9.0), ""),
        ]
        for n, (bad, order) in enumerate(cases):
            other = f"900-0000070-000000{n}"
            out = self.push([bad, row(other, day(), -8.0, 8.0)])
            self.assertEqual(out["refused"],
                             [{"order": order, "why": "bad_row"}], n)
            self.assertEqual(out["new"], 1)
        self.assertEqual(keys_of(self.conn, ORDER), [])
        out = self.push([row("9" * 200, day(), -9.0, 9.0)])
        self.assertEqual(out["new"], 1)
        # the ordinary push skips such a row as it skips its other junk
        # rows, and answers in its usual shape
        out = amazon_orders.import_orders(self.conn, [
            {"dedup_key": long, "date": day().isoformat(), "amount": -3.0},
            {"dedup_key": "plain-ok", "date": day().isoformat(),
             "amount": -3.0}])
        self.assertEqual((out["ok"], out["pushed"], out["new"]), (True, 2, 1))
        self.assertEqual(set(out), {"ok", "pushed", "new",
                                    "date_drift_refreshed", "items_patched",
                                    "orders", "amazon_match"})

    def test_the_stored_amount_is_the_cents_of_the_key(self):
        """The row is stored at the cents its key states, whatever float
        or text spelled them; a stray fraction would make the stored
        amount and the key name two different sums."""
        out = self.push([dict(row(ORDER, day(), -10.0, 10.0),
                              amount="-10.000001"),
                         dict(row(OTHER, day(), -1.15, 1.15),
                              amount=-1.1500000001)])
        self.assertEqual(out["new"], 2)
        self.assertEqual([r["amount"] for r in rows_of(self.conn, ORDER)
                          + rows_of(self.conn, OTHER)], [-10.0, -1.15])

    def test_a_nul_in_a_nested_key_is_one_bad_row(self):
        """A row holding a key no store can take is that row's fault
        alone: its order is refused and the rest of the push is stored."""
        bad = row(ORDER, day(), -9.0, 9.0, items=[{"\x00k": 1}])
        out = self.push([bad, row(OTHER, day(), -8.0, 8.0)])
        self.assertEqual(out["refused"], [{"order": ORDER, "why": "bad_row"}])
        self.assertEqual(out["new"], 1)
        # a NUL in a value is dropped, as on the ordinary push
        out = self.push([row(THIRD, day(), -9.0, 9.0, memo="la\x00mp")])
        self.assertEqual(out["new"], 1)
        self.assertEqual(rows_of(self.conn, THIRD)[0]["memo"], "lamp")

    def test_plugin_and_export_stamp_different_heartbeats_without_auto_watch(self):
        """The heartbeat names who pushed, and neither sender is put on
        watch by this path: pushes on following days are sittings, not a
        nightly schedule whose silence should raise an alarm."""
        def beats():
            return {r["source"]: r for r in self.conn.execute(
                "SELECT source, label, expected_hours, last_rows "
                "FROM script_heartbeats")}

        def yesterday():
            self.conn.execute("UPDATE script_heartbeats SET last_push = "
                              "now() - interval '1 day'")

        plugin = heartbeat.STORE_ORDERS_PLUGIN[0]
        self.assertNotEqual(plugin, "amazon-orders")
        self.push([row(ORDER, day(), -32.0, 32.0)], source="plugin")
        self.assertEqual(set(beats()), {plugin})
        self.push([row(OTHER, day(), -32.0, 32.0)], source="export")
        self.assertEqual(set(beats()), {plugin, "amazon-orders"})
        yesterday()
        self.push([row(ORDER, day(), -32.0, 32.0)], source="plugin")
        self.push([row(OTHER, day(), -32.0, 32.0)])
        for source, b in beats().items():
            self.assertIsNone(b["expected_hours"], source)
            self.assertEqual(b["last_rows"], 1)
        # a push whose every order was unreadable does not read as fresh
        self.conn.execute("DELETE FROM script_heartbeats")
        self.push([row(THIRD, day(), -32.0, 32.0, date="never")],
                  source="plugin")
        self.assertEqual(beats(), {})
        # the ordinary push still goes on watch as it always has
        for n in (1, 2):
            amazon_orders.import_orders(self.conn, [
                {"dedup_key": f"plain-{n}", "date": day().isoformat(),
                 "amount": -3.0 - n}])
            if n == 1:
                yesterday()
        self.assertEqual(beats()["amazon-orders"]["expected_hours"], 24)


PW = "correct-horse-battery"
DOOR = "/api/import/amazon"


class DoorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["OIKONOME_DEV"] = "1"
        _ensure_db()
        import oikonome.web.app as appmod
        appmod.DEV_MODE = True
        cls.app = appmod.app

    def setUp(self):
        from oikonome.web import security
        security._limiter._hits.clear()
        self.owner = TestClient(self.app)
        self.owner.post("/api/signup", data={
            "email": f"byo-{uuid.uuid4().hex[:8]}@example.dev",
            "password": PW})
        self.tid = self.owner.get("/api/me").json()["tenant_id"]
        conn = self._conn()
        try:
            write_config(conn)
        finally:
            conn.close()
        token = self.owner.post("/api/tokens", json={
            "name": "orders", "password": PW}).json()["token"]
        self.hdr = {"Authorization": f"Bearer {token}"}

    def _conn(self):
        return tenancy.tenant_connect(self.tid)

    def _push(self, body, client=None):
        return (client or TestClient(self.app)).post(DOOR, json=body,
                                                     headers=self.hdr)

    def _rows(self):
        conn = self._conn()
        try:
            return rows_of(conn)
        finally:
            conn.close()

    def test_a_push_without_the_flag_answers_exactly_as_before(self):
        """A push that does not say `by_order` is the push it always was:
        the same answer, the re-dating of a moved order and the filling of
        an empty item list included, whatever new fields its rows carry."""
        k1 = key(ORDER, day(), -42.5)
        first = {"dedup_key": k1, "account": "main",
                 "date": day().isoformat(), "amount": -42.5,
                 "order_number": ORDER, "order_total": 1.0,
                 "reading": "nonsense"}
        skipped = {"skipped": "no order changes in this push"}

        def answer(body):
            r = self._push(body)
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()

        out = answer({"kind": "scrape", "orders": [first]})
        self.assertEqual(out, {
            "ok": True, "pushed": 1, "new": 1, "date_drift_refreshed": 0,
            "items_patched": 0, "orders": {"before": 0, "after": 1},
            "amazon_match": {"amazon_plaid_txns": 0, "matched": 0,
                             "unmatched": 0, "split": 0}})
        # a re-push changes nothing; `by_order` false or null is no flag,
        # and the fields of the other mode mean nothing without it
        for extra in ({}, {"by_order": False}, {"by_order": None},
                      {"dry_run": False}, {"dry_run": None},
                      {"by_order": False, "dry_run": False},
                      {"source": "robot", "new_account": ["x"]}):
            self.assertEqual(
                answer({"orders": [first], **extra}),
                {"ok": True, "pushed": 1, "new": 0, "date_drift_refreshed": 0,
                 "items_patched": 0, "orders": {"before": 1, "after": 1},
                 "amazon_match": skipped})
        # the same order re-dated three days later moves the stored row
        k2 = key(ORDER, day(3), -42.5)
        moved = dict(first, dedup_key=k2, date=day(3).isoformat())
        out = answer({"orders": [moved]})
        self.assertEqual({k: v for k, v in out.items() if k != "amazon_match"},
                         {"ok": True, "pushed": 1, "new": 0,
                          "date_drift_refreshed": 1, "items_patched": 0,
                          "orders": {"before": 1, "after": 1}})
        self.assertEqual([(r["dedup_key"], r["date"]) for r in self._rows()],
                         [(k2, day(3))])
        # and its items, learned later, fill the empty list
        out = answer({"orders": [dict(moved, items=ITEMS, memo="lamp",
                                      category="Home")]})
        self.assertEqual((out["new"], out["items_patched"]), (0, 1))
        got = self._rows()[0]
        self.assertEqual((got["items_json"], got["memo"], got["category"]),
                         (ITEMS, "lamp", "Home"))
        # bodies the door has always refused are refused the same
        for body in ({"orders": []}, {"orders": "x"}, {}):
            r = self._push(body)
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json(), {
                "detail": "bad payload: payload needs a non-empty orders "
                          "list"})

    def test_the_flag_and_its_fields_are_read_strictly(self):
        """A flag that is not true or false, a dry run without the mode
        that has one, or an unknown sender is a malformed body. A dry run
        must never be able to write: guessing would run the path that
        writes when the sender asked for the one that does not."""
        good = [row(ORDER, day(), -32.0, 32.0)]
        for extra in ({"by_order": 1, "dry_run": True}, {"dry_run": True},
                      {"by_order": "true"}, {"by_order": "false"},
                      {"by_order": 1}, {"by_order": 0},
                      {"dry_run": 0}, {"dry_run": "yes"},
                      {"dry_run": True, "by_order": False},
                      {"dry_run": True, "by_order": None},
                      {"by_order": True, "dry_run": "yes"},
                      {"by_order": True, "dry_run": 0},
                      {"by_order": True, "source": "robot"},
                      {"by_order": True, "source": 3},
                      {"by_order": True, "new_account": ["main"]},
                      {"by_order": True, "orders": "x"}):
            r = self._push({"orders": good, **extra})
            self.assertEqual(r.status_code, 400, extra)
        self.assertEqual(self._rows(), [])
        r = self._push({"by_order": True, "orders": []})
        self.assertEqual(r.status_code, 400)
        # a refused order is an answer, never an error
        r = self._push({"by_order": True, "new_account": "main",
                        "orders": [dict(good[0], date="never")]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["refused"],
                         [{"order": ORDER, "why": "bad_row"}])

    def test_two_by_order_pushes_at_once_add_each_row_once(self):
        """Two pushes of the same orders at the same moment: one adds
        them, the other finds them stored. Deciding side by side, both
        would add, and each order would be stored twice or fail."""
        orders = [row(f"900-0000040-00000{n:02d}", day(), -10.0 - n,
                      10.0 + n) for n in range(25)]
        body = {"by_order": True, "new_account": "main", "orders": orders}
        gate = threading.Barrier(2)
        out = []

        def go():
            client = TestClient(self.app)
            gate.wait(timeout=30)
            out.append(self._push(body, client))

        threads = [threading.Thread(target=go) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        self.assertEqual([r.status_code for r in out], [200, 200],
                         [r.text for r in out])
        got = sorted((r.json()["new"], r.json()["same"]) for r in out)
        self.assertEqual(got, [(0, 25), (25, 0)])
        self.assertEqual(len(self._rows()), 25)

    def test_the_documented_push_and_answer_shapes_match_the_door(self):
        """The documented shapes are what clients are generated from; the
        door's body and both of its answers must fit them exactly."""
        body = {"kind": "scrape", "source": "plugin", "by_order": True,
                "dry_run": True, "new_account": "main",
                "orders": [row(ORDER, day(), -32.0, 50.0),
                           row(ORDER, day(1), -28.0, 50.0),
                           row(OTHER, day(), -8.0, 8.0)]}
        AmazonPush.model_validate(body)
        r = self._push(body)
        self.assertEqual(r.status_code, 200, r.text)
        dry = r.json()
        AmazonPushed.model_validate(dry, strict=True)
        self.assertEqual(dry, {
            "ok": True, "by_order": True, "dry_run": True, "pushed": 3,
            "groups": 2, "account_known": False, "known_accounts": [],
            "new": 1, "grew": 0, "same": 0,
            "added": [key(OTHER, day(), -8.0)], "already_stored": [],
            "other_account": [], "unknown_account": [],
            "refused": [{"order": ORDER, "why": "sum"}],
            "amazon_match": None})
        self.assertEqual(self._rows(), [])
        real = self._push(dict(body, dry_run=False)).json()
        AmazonPushed.model_validate(real, strict=True)
        self.assertEqual(real["amazon_match"],
                         {"amazon_plaid_txns": 0, "matched": 0,
                          "unmatched": 0, "split": 0})
        again = self._push(dict(body, dry_run=False)).json()
        self.assertEqual(again["amazon_match"],
                         {"skipped": "no order changes in this push"})
        self.assertEqual((again["same"], again["known_accounts"],
                          again["account_known"]), (1, ["main"], True))
        plain = self._push({"orders": [body["orders"][2]]}).json()
        AmazonPushed.model_validate(plain, strict=True)
        # every reason the door can give is a documented one, and the
        # public contract names each
        refused = AmazonPushed.model_fields["refused"].annotation.__args__[0]
        reasons = set(refused.model_fields["why"].annotation.__args__)
        self.assertEqual(reasons, set(amazon_orders.REFUSALS))
        docs = (pathlib.Path(__file__).parents[2] / "docs"
                / "community-scripts.md").read_text()
        for word in sorted(reasons | set(dry) | set(amazon_orders.READINGS)
                           | {"order_total", "reading", "new_account",
                              "source", "Gift card"}):
            self.assertTrue(re.search(rf"[`\"]{re.escape(word)}[`\"]", docs),
                            f"the public contract does not name {word}")

    def test_a_signed_in_session_pushes_by_order_too(self):
        r = self.owner.post(DOOR, json={
            "by_order": True, "new_account": "main",
            "orders": [row(ORDER, day(), -32.0, 32.0)]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["new"], 1)


if __name__ == "__main__":
    unittest.main()
