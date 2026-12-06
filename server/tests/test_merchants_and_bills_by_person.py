"""Merchants and Bills by person (specs/person-attribution.md, "Merchants"
and "Bills").

Bills: each payment's person is the rules' answer (a bill names no one),
and a person filter lists the bills with a payment or fee of theirs, each
printing that person's part of its paid figure. Every bill's people and
Shared add up to that figure to the cent — the fees it sums included, a
fee that rode with last month's payment too — and a figure no counted row
carries goes wholly to Shared, said so, never a silent $0.

Merchants: a person filter lists only the stores that person spent at
over the last 13 months (the Spending tab's rows, one sign), each with
that person's part, on every page of the list; the all-time totals stay
the household's. Below two people neither filter exists. Every name and
amount here is invented.
"""

import datetime as dt
import unittest
from decimal import Decimal

from oikonome.engine import attribution, people, reporting
from oikonome.engine.compat import jsonb
from oikonome.engine.merchant_sql import DISPLAY_MERCHANT, MC_JOIN

from .test_whose_each_charge_is import _client, _person, _pin_today, _rule
from .util import TODAY, add_bill, add_txn, make_db, write_config


def _cents(x):
    return round(x * 100)


class BillsByPerson(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = _person(c, "Alex")
        self.sam = _person(c, "Sam")
        # the card is Sam's, checking is Alex's
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'card'",
                  (self.sam,))
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'chk'",
                  (self.alex,))
        self.c = _client(c)
        _pin_today(self)
        m = TODAY.replace(day=1)
        last = m - dt.timedelta(days=1)            # the last day of June
        # Corner Gym on Sam's card: paid on the last day of last month,
        # its fee posting on the 1st — this month prints the fee alone
        add_bill(c, "Corner Gym", 40.0,
                 next_due=last.isoformat(),
                 companions=[{"tokens": "gym late fee", "amount": 3.75,
                              "window_days": 3}])
        add_txn(c, last, 40.0, "CORNER GYM", primary="PERSONAL_CARE")
        add_txn(c, m, 3.75, "GYM LATE FEE", primary="GENERAL_SERVICES")
        # Invented Power from checking, split by hand 30/70 Sam/Alex, with
        # its fee in the same month
        add_bill(c, "Invented Power", 90.0,
                 next_due=m.replace(day=5).isoformat(),
                 companions=[{"tokens": "power service fee", "amount": 1.25,
                              "window_days": 3}])
        p = add_txn(c, m.replace(day=5), 90.0, "INVENTED POWER",
                    primary="RENT_AND_UTILITIES", account="chk")
        add_txn(c, m.replace(day=6), 1.25, "POWER SERVICE FEE",
                primary="GENERAL_SERVICES", account="chk")
        c.execute("UPDATE transactions SET people_override = %s "
                  "WHERE id = %s", (jsonb([{"member": str(self.sam),
                                            "pct": 30},
                                           {"member": str(self.alex),
                                            "pct": 70}]), p))
        # an envelope: Sam's card fills its pool, then a purchase from
        # Alex's checking lands wholly past it, as an overflow slice
        add_bill(c, "Invented Pet Shop", 30.0, bill_type="envelope",
                 frequency="MONTHLY")
        add_txn(c, m.replace(day=8), 12.0, "INVENTED PET SHOP",
                primary="GENERAL_MERCHANDISE")
        add_txn(c, m.replace(day=9), 18.0, "INVENTED PET SHOP",
                primary="GENERAL_MERCHANDISE")
        add_txn(c, m.replace(day=11), 6.49, "INVENTED PET SHOP",
                primary="GENERAL_MERCHANDISE", account="chk")
        # a bill with nothing paid this month, and a paycheck
        add_bill(c, "Zenith Water", 33.0,
                 next_due=m.replace(day=28).isoformat())
        add_bill(c, "Northwind Payroll", 2000.0, income=True,
                 next_due=m.replace(day=10).isoformat())
        add_txn(c, m.replace(day=10), -2000.0, "NORTHWIND PAYROLL",
                primary="INCOME", account="chk")

    def _bills(self, **params):
        r = self.c.get("/api/bills", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_bills_payments_by_person_add_up_to_each_bills_paid_figure(self):
        plain = self._bills()
        paid = {b["payee"]: b["paid_amount"] for b in plain["bills"]}
        income = {b["payee"] for b in plain["bills"] if b["income"]}
        self.assertEqual(paid["Northwind Payroll"], 2000.0)
        # the fee-only month: the gym's paid figure is the fee alone
        self.assertEqual(paid["Corner Gym"], 3.75)
        self.assertEqual(paid["Invented Power"], 91.25)
        self.assertEqual(paid["Invented Pet Shop"], 36.49)
        self.assertNotIn("person", plain)
        self.assertTrue(all(b.get("person_part") is None
                            for b in plain["bills"]))
        parts: dict = {}
        for who in (str(self.alex), str(self.sam), "shared"):
            got = self._bills(person=who, income=1)
            self.assertEqual(got["proposals"], [])
            self.assertEqual(got["person"]["member"], who)
            # the bills' total and the income's are two sums, never one
            self.assertEqual(_cents(got["person"]["total"]),
                             sum(_cents(b["person_part"])
                                 for b in got["bills"] if not b["income"]))
            self.assertEqual(_cents(got["person"]["income_total"]),
                             sum(_cents(b["person_part"])
                                 for b in got["bills"] if b["income"]))
            for b in got["bills"]:
                self.assertNotEqual(b["person_part"], 0)
                parts.setdefault(b["payee"], {})[who] = b["person_part"]
        # each bill's people and Shared add up to its paid figure
        for payee, amount in paid.items():
            self.assertEqual(sum(_cents(v) for v in
                                 parts.get(payee, {}).values()),
                             _cents(amount), payee)
        # the gym's fee rode on Sam's card; Power's split and its fee from
        # Alex's checking; the pet shop's pool is Sam's
        self.assertEqual(parts["Corner Gym"], {str(self.sam): 3.75})
        self.assertEqual(parts["Invented Power"],
                         {str(self.sam): 27.0, str(self.alex): 64.25})
        # the pool's rows are Sam's, the overflow slice beyond it Alex's
        self.assertEqual(parts["Invented Pet Shop"],
                         {str(self.sam): 30.0, str(self.alex): 6.49})
        self.assertNotIn("Zenith Water", parts)
        # the paycheck landed in Alex's checking: its received figure is
        # cut like a bill's paid one, and said as received
        self.assertEqual(parts["Northwind Payroll"],
                         {str(self.alex): 2000.0})
        alex = self._bills(person=str(self.alex), income=1)
        (pay,) = [b for b in alex["bills"] if b["income"]]
        self.assertEqual(pay["person_text"],
                         "Alex's part $2,000.00 of $2,000.00 received")
        self.assertEqual(alex["person"]["income_text"],
                         "Alex's part of the month's income received: "
                         "$2,000.00")
        self.assertIsNone(self._bills(person=str(self.sam), income=1)[
            "person"]["income_text"])
        # a client that does not ask for income rows gets the list it
        # always got: bills only, and no income figure beside the total
        old = self._bills(person=str(self.alex))
        self.assertEqual([b for b in old["bills"] if b["income"]], [])
        self.assertEqual(set(old["person"]),
                         {"member", "name", "total", "total_text"})
        self.assertEqual(old["person"]["total"], alex["person"]["total"])
        self.assertEqual(income, {"Northwind Payroll"})
        tags = {b["payee"]: (b.get("people_tag") or {}).get("label")
                for b in plain["bills"]}
        self.assertIsNone(tags["Northwind Payroll"])
        sam = self._bills(person=str(self.sam))
        gym = next(b for b in sam["bills"] if b["payee"] == "Corner Gym")
        self.assertEqual(gym["person_text"], "Sam's part $3.75 of $3.75")
        self.assertEqual(sam["person"]["total_text"],
                         "Sam's part of the month's bills: $60.75")
        # the household's own figures do not move under a filter
        for b in sam["bills"]:
            self.assertEqual(b["paid_amount"], paid[b["payee"]])

    def test_a_bills_paid_figure_no_counted_row_carries_goes_wholly_to_shared(self):
        from oikonome.web import api_bills
        rows = [{"payee": "Invented Dues", "income": False,
                 "paid_amount": 12.0}]
        for who in (str(self.sam), "shared"):
            kept, named = api_bills._bills_for_person(self.conn, rows, {},
                                                      who)
            if who == "shared":
                self.assertEqual(len(kept), 1)
                self.assertEqual(kept[0]["person_part"], 12.0)
                self.assertTrue(kept[0]["person_unplaced"])
                self.assertEqual(kept[0]["person_text"],
                                 "Shared $12.00 of $12.00 — "
                                 + attribution.UNPLACED_WORDS)
            else:
                self.assertEqual(kept, [])
                self.assertEqual(named["total"], 0)

    def test_a_bills_payments_on_its_history_carry_their_people(self):
        r = self.c.get("/api/bills/history", params={"payee": "Invented Power"})
        self.assertEqual(r.status_code, 200, r.text)
        power = [t for t in r.json()["txns"] if t["amount"] == 90.0]
        self.assertEqual(power[0]["people"]["words"],
                         "30 % Sam, 70 % Alex — your split")

    def test_the_person_filters_are_absent_below_two_people(self):
        people.archive(self.conn, self.sam)
        for path in ("/api/bills", "/api/merchants/catalog"):
            r = self.c.get(path, params={"person": str(self.alex)})
            self.assertEqual(r.status_code, 409, path)
            self.assertEqual(r.json()["detail"], people.NOT_SHOWN)
        self.assertNotIn("person", self._bills())

    def test_a_person_filter_names_a_person_or_shared(self):
        for path in ("/api/bills", "/api/merchants/catalog"):
            r = self.c.get(path, params={"person": "Sam"})
            self.assertEqual(r.status_code, 400, path)


class MerchantsByPerson(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = _person(c, "Alex")
        self.sam = _person(c, "Sam")
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'card'",
                  (self.sam,))
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'chk'",
                  (self.alex,))
        self.c = _client(c)
        _pin_today(self)
        self.start = dt.date(TODAY.year - 1, TODAY.month, 1)

    def _catalog(self, **params):
        r = self.c.get("/api/merchants/catalog", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_a_person_filter_on_merchants_lists_their_stores_with_their_13_month_spend(self):
        c = self.conn
        # 205 stores on Sam's card inside the window: past one page
        for i in range(205):
            add_txn(c, self.start + dt.timedelta(days=i % 380), 10 + i / 100,
                    f"INVENTED STORE {i:03d}")
        # a store Sam visited only before the window
        add_txn(c, self.start - dt.timedelta(days=3), 77.0,
                "INVENTED OLD HAUNT")
        add_txn(c, self.start - dt.timedelta(days=40), 15.0,
                "INVENTED STORE 007")
        # a store both use: Sam's card, Alex's checking and a Shared rule
        add_txn(c, TODAY, 60.0, "INVENTED MARKET")
        add_txn(c, TODAY - dt.timedelta(days=2), 45.5, "INVENTED MARKET",
                account="chk")
        m = c.execute("INSERT INTO merchants (name, name_source, kind) "
                      "VALUES ('Invented Diner', 'layer1', 'merchant') "
                      "RETURNING id").fetchone()["id"]
        d = add_txn(c, TODAY - dt.timedelta(days=5), 33.33, "INVENTED DINER")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (m, d))
        _rule(c, "merchant", str(m), ((self.sam, 50), (self.alex, 25),
                                      (None, 25)))
        # a refund at Sam's store is not spending: one sign only
        add_txn(c, TODAY, -5.0, "INVENTED STORE 001")
        first = self._catalog(person=str(self.sam), limit=200)
        second = self._catalog(person=str(self.sam), limit=200, offset=200)
        sam = first["merchants"] + second["merchants"]
        self.assertEqual(len(first["merchants"]), 200)
        names = {r["display"] for r in sam}
        self.assertEqual(len(sam), len(names))
        self.assertEqual(names, {f"INVENTED STORE {i:03d}" for i in range(205)}
                         | {"INVENTED MARKET", "Invented Diner"})
        self.assertEqual(first["person"]["label"],
                         "Sam's spending, last 13 months")
        self.assertEqual(first["person"]["since"], self.start.isoformat())
        by = {r["display"]: r for r in sam}
        self.assertEqual(by["INVENTED MARKET"]["person_spend"], 60.0)
        self.assertEqual(by["Invented Diner"]["person_spend"], 16.67)
        # the 13-month figure leaves out the visit before the window; the
        # all-time total stays the household's, refund netted as before
        self.assertEqual(by["INVENTED STORE 007"]["person_spend"], 10.07)
        plain = {r["display"]: r for r in self._catalog(limit=500)[
            "merchants"]}
        self.assertNotIn("person_spend", plain["INVENTED MARKET"])
        for k in ("INVENTED STORE 007", "INVENTED MARKET", "INVENTED STORE 001"):
            self.assertEqual(by[k]["total"], plain[k]["total"], k)
        self.assertEqual(plain["INVENTED MARKET"]["total"], 105.5)
        # every store's people and Shared add up to its 13-month figure
        where, params = reporting._spend_scope(
            c, self.start, TODAY + dt.timedelta(days=1))
        figure = {r["g"]: Decimal(r["amt"]).quantize(Decimal("0.01"))
                  for r in c.execute(
                      f"SELECT {DISPLAY_MERCHANT} AS g, "
                      f"SUM({reporting.PART_NET_JOINED}) AS amt "
                      f"FROM transactions t {reporting.REIMB_PARTIAL_JOIN} "
                      f"{reporting.SPLIT_JOIN} {MC_JOIN} WHERE {where} "
                      f"GROUP BY 1", params)}
        got: dict = {}
        for who in (str(self.sam), str(self.alex), "shared"):
            for r in self._catalog(person=who, limit=500)["merchants"]:
                got[r["display"]] = got.get(r["display"], 0) + _cents(
                    r["person_spend"])
        self.assertEqual(got, {g: int(v * 100) for g, v in figure.items()})
        alex = {r["display"] for r in self._catalog(
            person=str(self.alex))["merchants"]}
        self.assertEqual(alex, {"INVENTED MARKET", "Invented Diner"})
        shared = self._catalog(person="shared")
        self.assertEqual([r["display"] for r in shared["merchants"]],
                         ["Invented Diner"])
        self.assertEqual(shared["person"]["label"],
                         "Shared spending, last 13 months")

    def test_each_stores_people_add_up_over_every_kind_of_row(self):
        # splits with their own people, partial refunds, transfers, card
        # payments, removed rows, a linked copy and a business's rows
        from .test_whose_each_charge_is import _household
        for seed in (11, 12):
            conn = _household(seed)
            self.addCleanup(conn.close)
            a, b = attribution.store_window(TODAY)
            where, params = reporting._spend_scope(conn, a, b)
            figure = {r["g"]: round(float(r["amt"]) * 100) for r in
                      conn.execute(
                          f"SELECT {DISPLAY_MERCHANT} AS g, "
                          f"SUM({reporting.PART_NET_JOINED}) AS amt "
                          f"FROM transactions t "
                          f"{reporting.REIMB_PARTIAL_JOIN} "
                          f"{reporting.SPLIT_JOIN} {MC_JOIN} WHERE {where} "
                          f"GROUP BY 1", params)}
            cut = attribution.store_spend_by_person(conn, TODAY)
            self.assertEqual({g: sum(per.values()) for g, per in cut.items()},
                             figure, seed)
            self.assertGreater(len({m for per in cut.values()
                                    for m, v in per.items() if v}), 2)

    def test_a_search_and_a_person_filter_combine(self):
        add_txn(self.conn, TODAY, 12.0, "INVENTED BAKERY")
        add_txn(self.conn, TODAY, 14.0, "INVENTED BOOKS", account="chk")
        got = self._catalog(person=str(self.sam), q="invented b")
        self.assertEqual([r["display"] for r in got["merchants"]],
                         ["INVENTED BAKERY"])


if __name__ == "__main__":
    unittest.main()
