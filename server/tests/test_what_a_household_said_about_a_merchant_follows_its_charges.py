"""What a household said about a merchant follows its charges when a feed
only puts a new name to it, and never lands on anybody else.

Four things hang on a merchant: whose its charges are, the bill it is paid
under, its 1099 mark with a tax number, and a category the household taught
it. The bank feed can move every charge of a merchant to another one
without anybody merging anything: Plaid Enrich names an imported line for
the first time, or a sync sends the charges again with an identity they
never had. Where that is the same payee renamed, what was said goes
along. Where it is not, or not clearly, it stays on the merchant it was said
about, which is kept with no charge left: a tax number on the wrong payee is
worse than one that waits. Only the bill's link may name both.

Names and figures are invented.
"""
import datetime as dt
import json
import random
import unittest
from unittest import mock

import httpx

from oikonome.engine import (activity, bills, budget, entities,
                             merchant_dedup, merchant_identity, people,
                             selfemploy)
from oikonome.engine.compat import jsonb
from oikonome.sync import plaid
from oikonome.sync.base import Transaction, upsert_transactions

from . import released_merchant_notes as released
from .util import add_txn, make_db, write_config

TODAY = dt.date.today()
LINE = "NORTHWIND JOINERY SPRINGFIELD USA"
WAS = "Northwind Joinery Springfield Usa"
NOW = "Hollis Woodworks"


def _identity(name, entity):
    return {"merchant_name": name, "entity_id": entity,
            "counterparties": [{"name": name, "type": "merchant",
                                "entity_id": entity,
                                "confidence_level": "VERY_HIGH"}]}


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        write_config(self.conn, plaid_client_id="cid", plaid_secret="sec",
                     plaid_env="sandbox")
        self.conn.execute(
            "INSERT INTO accounts (id,item_id,name,type,subtype,"
            "balance_current) VALUES ('biz','it1','Biz Checking',"
            "'depository','checking',4000)")
        self.eid = entities.create_entity(
            self.conn, name="Fabrikam Renovations", structure="sole_prop",
            business_start_date="2025-01-01")["id"]
        entities.assign_account(self.conn, "biz", self.eid)
        self.member = str(self.conn.execute(
            "INSERT INTO household_members (name) VALUES ('Robin') "
            "RETURNING id").fetchone()["id"])

    def tearDown(self):
        self.conn.close()

    def _pay(self, n, line=LINE, name=None, **kw):
        ids = [add_txn(self.conn, TODAY - dt.timedelta(days=30 * i + 2), 800.0,
                       line, account="biz", merchant=name,
                       txn_id=f"{line}-{i}", **kw) for i in range(n)]
        merchant_identity.resolve(self.conn)
        return ids

    def _mid(self, name):
        r = self.conn.execute(
            "SELECT id::text AS id FROM merchants WHERE name = %s "
            "AND merged_into IS NULL", (name,)).fetchone()
        return r and r["id"]

    def _say(self, name):
        """Everything a household can say about one merchant."""
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('merchant', %s, %s)",
            (self._mid(name), jsonb([{"m": self.member, "pct": 100}])))
        selfemploy.mark_vendor(self.conn, self.eid, name, tin_last4="4321")
        bills.save_bill(self.conn, payee="Workshop", amount=800,
                        frequency="monthly", merchants=[name])
        self.conn.execute(
            "INSERT INTO merchant_categories (merchant, category_primary, "
            "source) VALUES (%s,'HOME_IMPROVEMENT','user')", (name,))

    def _said(self, name):
        """The same four, as the merchant called `name` has them now."""
        mid = self._mid(name)
        row = self.conn.execute(
            "SELECT payee, raw FROM bills WHERE payee = 'Workshop'").fetchone()
        mark = self.conn.execute(
            "SELECT tin_last4 FROM vendor_1099 WHERE merchant_id::text = %s "
            "AND reportable", (mid,)).fetchone()
        rule = self.conn.execute(
            "SELECT category_primary FROM merchant_categories "
            "WHERE merchant = %s", (name,)).fetchone()
        return {
            "person": self.conn.execute(
                "SELECT 1 FROM person_rules WHERE kind = 'merchant' "
                "AND key = %s AND enabled", (mid,)).fetchone() is not None,
            "bill": mid in budget.bill_merchant_ids(
                self.conn, [row])["Workshop"],
            "tin": mark and mark["tin_last4"],
            "category": rule and rule["category_primary"]}

    ALL = {"person": True, "bill": True, "tin": "4321",
           "category": "HOME_IMPROVEMENT"}
    BILL = {"person": False, "bill": True, "tin": None, "category": None}
    NOTHING = {**BILL, "bill": False}

    def _nightly(self):
        """The bill pass, then the merchant pass, for two nights."""
        for _ in range(2):
            bills.reconcile_bill_merchants(self.conn)
            merchant_dedup.apply(self.conn)

    def _names(self):
        return {r["name"] for r in self.conn.execute(
            "SELECT DISTINCT m.name FROM transactions t JOIN merchants m "
            "ON m.id = t.merchant_id WHERE t.removed = 0").fetchall()}


class EnrichTests(_Household):
    def _enrich(self, answer, limit=100):
        def handler(request):
            out = [{"id": t["id"], "enrichments": answer(t)}
                   for t in json.loads(request.content)["transactions"]]
            return httpx.Response(200, text=json.dumps(
                {"enriched_transactions": out}))
        st = plaid.enrich_rows(self.conn, limit=limit,
                               transport=httpx.MockTransport(handler))
        self.assertIsNone(st["error"])

    def test_enrich_naming_an_imported_line_keeps_all_of_it(self):
        self._pay(3)
        self._say(WAS)
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"))
        self.assertEqual(self._names(), {NOW})
        self.assertEqual(self._said(NOW), self.ALL)
        self._nightly()
        self.assertEqual(self._said(NOW), self.ALL)
        self.assertIsNone(self._mid(WAS))

    def test_a_waiting_offer_to_add_it_to_a_bill_names_where_it_went(self):
        self._pay(2)
        bills.save_bill(self.conn, payee="Workshop", amount=800,
                        frequency="monthly")
        bills._insert_proposal(
            self.conn, pid="offer", kind="merchant", payee=WAS, amount=800,
            evidence={"bill_payee": "Workshop", "merchant_name": WAS})
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"))
        self.assertEqual([r["n"] for r in self.conn.execute(
            "SELECT evidence->>'merchant_name' AS n FROM bill_proposals "
            "WHERE status = 'pending'").fetchall()], [NOW])

    def test_a_history_enriched_in_batches_is_carried_by_the_last(self):
        self._pay(3)
        self._say(WAS)
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"), limit=2)
        self.assertEqual(self._names(), {WAS, NOW})
        self.assertEqual(self._said(WAS), self.ALL)
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"))
        self.assertEqual(self._names(), {NOW})
        self.assertEqual(self._said(NOW), self.ALL)

    def test_a_merchant_with_nothing_said_about_it_just_goes(self):
        self._pay(2)
        bills.save_bill(self.conn, payee="Workshop", amount=800,
                        frequency="monthly")
        old = self._mid(WAS)
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"))
        merchant_dedup.apply(self.conn)
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM merchants WHERE id::text = %s", (old,)).fetchone())

    def test_a_bill_paid_in_the_enriched_batch_stays_paid(self):
        """The cap takes the newest charges first: this month's payment has
        the new name while the older ones wait for the next click."""
        for i in range(4):
            add_txn(self.conn, TODAY - dt.timedelta(days=30 * i + 3), 800.0,
                    LINE, account="chk", txn_id=f"x{i}")
        merchant_identity.resolve(self.conn)
        bills.save_bill(self.conn, payee="Workshop", amount=800,
                        frequency="monthly", merchants=[WAS],
                        next_due=TODAY - dt.timedelta(days=1))

        def paid_by():
            return budget.month_status(self.conn, TODAY)["bill_payments"]
        before = paid_by()
        self.assertEqual(before.get("x0"), "Workshop")
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS"), limit=2)
        self.assertEqual(self._names(), {WAS, NOW})
        self.assertEqual(paid_by(), before)
        self._nightly()
        self.assertEqual(paid_by(), before)

    def test_two_businesses_behind_one_merchant_take_no_tax_number(self):
        """Two bank lines under one merchant that the feed tells apart."""
        self._pay(1)
        self._pay(1, "NORTHWIND JOINERY RIVERTON USA")
        self.conn.execute(
            "UPDATE transactions SET merchant_id = %s", (self._mid(WAS),))
        self.conn.execute(
            "UPDATE merchant_canonical SET merchant_id = %s, canonical = %s",
            (self._mid(WAS), WAS))
        self._say(WAS)
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS")
                     if "RIVERTON" in t["description"]
                     else _identity("Juniper Cabinets", "ENT-JUNIPER"))
        for _ in range(2):
            self.assertEqual(self._said(WAS), self.ALL)
            for name in (NOW, "Juniper Cabinets"):
                self.assertEqual(self._said(name), self.BILL, name)
            self._nightly()

    def test_one_line_two_businesses_in_two_clicks_has_no_heir(self):
        """The click that takes the last charge does not decide whose the
        others were."""
        self._pay(4)
        self._say(WAS)

        def answer(t):
            return (_identity("Juniper Cabinets", "ENT-JUNIPER")
                    if t["id"].endswith("-3") else _identity(NOW, "ENT-HOLLIS"))
        self._enrich(answer, limit=3)
        self._enrich(answer)
        self.assertEqual(self._names(), {NOW, "Juniper Cabinets"})
        self._nightly()
        self.assertEqual(self._said(WAS), self.ALL)
        for name in (NOW, "Juniper Cabinets"):
            self.assertEqual(self._said(name), self.BILL, name)

    def test_a_charge_a_person_filed_elsewhere_leaves_no_clear_heir(self):
        ids = self._pay(2)
        self._say(WAS)
        add_txn(self.conn, TODAY, 20.0, "BIGBARN 221", account="biz",
                txn_id="store")
        merchant_identity.resolve(self.conn)
        self.conn.execute(
            "UPDATE transactions t SET merchant_id = o.merchant_id, "
            "merchant_name_set_aside = t.merchant_name, "
            "merchant_name = o.merchant_name FROM transactions o "
            "WHERE o.id = 'store' AND t.id = %s", (ids[0],))
        self._enrich(lambda t: _identity(NOW, "ENT-HOLLIS")
                     if t["id"] == ids[1] else {})
        self.assertEqual(self._said(WAS), self.ALL)
        self.assertEqual(self._said(NOW), self.BILL)


class SyncTests(_Household):
    def _resend(self, ids, name, entity):
        """The feed sends the same charges again, now with an identity."""
        rows = self.conn.execute(
            "SELECT id, date, amount, name FROM transactions "
            "WHERE id = ANY(%s) ORDER BY id", (ids,)).fetchall()
        upsert_transactions(self.conn, [Transaction(
            id=r["id"], account_id="biz", date=str(r["date"]),
            amount=float(r["amount"]), name=r["name"], merchant_name=name,
            raw=_identity(name, entity)) for r in rows])

    def test_a_first_seen_identity_under_another_name_keeps_all_of_it(self):
        ids = self._pay(2)
        self._say(WAS)
        self._resend(ids, NOW, "ENT-HOLLIS")
        self.assertEqual(self._names(), {NOW})
        self.assertEqual(self._said(NOW), self.ALL)
        self._nightly()
        self.assertEqual(self._said(NOW), self.ALL)

    def test_a_business_the_feed_knows_is_never_folded_into_another(self):
        """Both merchants have an identity of their own, so both are real."""
        ids = self._pay(1)
        self._resend(ids, WAS, "ENT-NORTHWIND")
        self._say(WAS)
        old = self._mid(WAS)
        self._resend(ids, NOW, "ENT-HOLLIS")
        for _ in range(2):
            self.assertEqual(self._said(WAS), self.ALL)
            self.assertEqual(self._said(NOW), self.BILL)
            self._nightly()
        add_txn(self.conn, TODAY, 60.0, LINE, account="biz",
                merchant=WAS, txn_id="later")
        self._resend(["later"], WAS, "ENT-NORTHWIND")
        self.assertEqual(self._mid(WAS), old)
        self.assertEqual(self._names(), {WAS, NOW})
        self.assertEqual(self._said(WAS), self.ALL)

    def test_one_charge_leaving_takes_only_the_bill_along(self):
        ids = self._pay(3)
        self._say(WAS)
        self._resend(ids[:1], NOW, "ENT-HOLLIS")
        self.assertEqual(self._said(WAS), self.ALL)
        self.assertEqual(self._said(NOW), self.BILL)


class CorrectedTests(_Household):
    """The bank corrects the line of a contractor's only charge."""

    MAN, STORE = "Hollis Carpentry", "Bigbarn"

    def _send(self, line, name, entity=None, n=1, prefix="c"):
        upsert_transactions(self.conn, [Transaction(
            id=f"{prefix}{i}", account_id="biz",
            date=str(TODAY - dt.timedelta(days=3 + i)), amount=800.0,
            name=line, merchant_name=name,
            raw=_identity(name, entity) if entity else {})
            for i in range(n)])

    def _there_and_back(self, entity):
        self._send("HOLLIS CARPENTRY", self.MAN)
        self._say(self.MAN)
        store = self._mid(self.STORE) and self._said(self.STORE)
        self._send("BIGBARN 221", self.STORE, entity)
        for _ in range(2):
            self.assertEqual(self._names(), {self.STORE})
            self.assertEqual(self._said(self.MAN), self.ALL)
            self.assertEqual(self._said(self.STORE), store or self.NOTHING)
            self._nightly()
        self._send("HOLLIS CARPENTRY", self.MAN)
        self.assertEqual(self._said(self.MAN), self.ALL)
        self.assertEqual(self._said(self.STORE), store or self.NOTHING)

    def test_to_a_store_with_charges_of_its_own(self):
        for entity in (None, "ENT-BIG"):
            with self.subTest(entity=entity):
                self._send("BIGBARN 221", self.STORE, entity, 5, "big")
                self._there_and_back(entity)
                self.tearDown()
                self.setUp()

    def test_to_a_store_never_seen_before(self):
        self._there_and_back("ENT-BIG")

    def test_to_a_store_with_a_person_of_its_own(self):
        self._send("BIGBARN 221", self.STORE, None, 5, "big")
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('merchant', %s, %s)",
            (self._mid(self.STORE),
             jsonb([{"m": self.member, "pct": 100}])))
        self._there_and_back(None)


    def test_no_run_of_corrections_moves_a_tax_number(self):
        """Any charges, corrected to any payee's line in any order, with
        nightlies between: each number stays on the payee it was typed for,
        and so does whose its charges are."""
        import random
        names = ("Aspen Tiling", "Birch Roofing", "Cedar Masonry")
        for seed in range(12):
            r = random.Random(seed)
            for i, n in enumerate(names):
                self._send(n.upper(), n, None, r.randint(1, 3), f"{n[0]}")
                selfemploy.mark_vendor(self.conn, self.eid, n,
                                       tin_last4=str(i) * 4)
                self.conn.execute(
                    "INSERT INTO person_rules (kind, key, shares) "
                    "VALUES ('merchant', %s, %s)",
                    (self._mid(n), jsonb([{"m": self.member, "pct": 100}])))
            for step in range(8):
                to = r.choice((*names, "Bigbarn", "Juniper Cabinets"))
                self._send(to.upper(), to,
                           r.choice((None, "E-" + to)), r.randint(1, 3),
                           r.choice(names)[0])
                if r.random() < .4:
                    self._nightly()
                self.assertEqual(sorted((x["name"], x["tin_last4"]) for x in
                                 self.conn.execute(
                    "SELECT m.name, v.tin_last4 FROM vendor_1099 v "
                    "JOIN merchants m ON m.id = v.merchant_id").fetchall()),
                    [(n, str(i) * 4) for i, n in enumerate(names)],
                    (seed, step))
                self.assertEqual({x["name"] for x in self.conn.execute(
                    "SELECT m.name FROM person_rules p JOIN merchants m "
                    "ON m.id::text = p.key WHERE p.enabled").fetchall()},
                    set(names), (seed, step))
            self.tearDown()
            self.setUp()


class ApprovalTests(_Household):
    """Approving a bill offer holds the offer and the bill while it stamps
    the charges. A feed writing those charges inside one transaction (a
    pushed account, a locked import) has to ask for them in that order."""

    def test_a_feed_waits_for_the_bill_before_it_holds_a_charge(self):
        import threading
        import time

        from oikonome.db import tenancy
        from oikonome.web.bulk_import import hold_ledger_write_locks
        ids = self._pay(2)
        self._say(WAS)
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        other = tenancy.tenant_connect(tid, tenancy.APP_DSN)
        failed = []

        def feed():
            try:
                with other.transaction():
                    hold_ledger_write_locks(other)
                    upsert_transactions(other, [Transaction(
                        id=i, account_id="biz", date=str(TODAY), amount=800.0,
                        name=LINE, merchant_name=NOW,
                        raw=_identity(NOW, "ENT-HOLLIS")) for i in ids])
            except Exception as e:                       # noqa: BLE001
                failed.append(e)
        t = threading.Thread(target=feed)
        try:
            with self.conn.transaction():
                self.conn.execute("SELECT 1 FROM bills FOR UPDATE")
                t.start()
                pid = other.info.backend_pid
                for _ in range(200):
                    if self.conn.execute(
                            "SELECT cardinality(pg_blocking_pids(%s)) > 0 "
                            "AS w", (pid,)).fetchone()["w"]:
                        break
                    time.sleep(.05)
                else:
                    self.fail("the feed never reached the bill")
                # the charges are free: an approval can stamp them
                self.conn.execute("SELECT 1 FROM transactions "
                                  "WHERE id = ANY(%s) FOR UPDATE NOWAIT",
                                  (ids,))
            t.join(30)
        finally:
            other.close()
        self.assertEqual(failed, [])
        self.assertEqual(self._said(NOW), self.ALL)


class RenameTests(_Household):
    def test_an_offer_approved_during_a_rename_waits_its_turn(self):
        """The rename has taken its offers and bills when an offer of the
        same merchant comes up and is approved: the approval holds that
        offer while it asks for the bill the rename holds."""
        import threading
        import time

        from oikonome.db import tenancy
        self._pay(2)
        self._say(WAS)
        self.conn.execute("DELETE FROM person_rules")
        bills.save_bill(self.conn, payee="Annex", amount=800,
                        frequency="monthly", merchants=[WAS])
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        other = tenancy.tenant_connect(tid, tenancy.APP_DSN)
        got = []

        def approve():
            try:
                got.append(bills.apply_proposal(other, "late", "approve"))
            except Exception as e:                       # noqa: BLE001
                got.append(e)
        t = threading.Thread(target=approve)
        try:
            with self.conn.transaction():
                merchant_identity._lock_identity(self.conn)
                people._lock(self.conn)
                bills.lock_merchant_rename(self.conn, WAS, [self._mid(WAS)])
                bills._insert_proposal(
                    other, pid="late", kind="merchant", payee=WAS, amount=800,
                    evidence={"bill_payee": "Annex", "merchant_name": WAS})
                t.start()
                for _ in range(100):
                    if self.conn.execute(
                            "SELECT cardinality(pg_blocking_pids(%s)) > 0 "
                            "AS w", (other.info.backend_pid,)).fetchone()["w"]:
                        break
                    time.sleep(.05)
                merchant_dedup.rename(self.conn, WAS, "Zeta Works")
            t.join(30)
        finally:
            other.close()
        self.assertEqual(len(got), 1)
        self.assertIsInstance(got[0], dict, got)
        for payee in ("Annex", "Workshop"):
            row = self.conn.execute("SELECT payee, raw FROM bills "
                                    "WHERE payee = %s", (payee,)).fetchone()
            self.assertEqual(budget.bill_merchant_ids(self.conn, [row])[payee],
                             {self._mid("Zeta Works")})


class RenameDuringASyncTests(_Household):
    """A sync writes a corrected charge first and resolves it after. A
    person renaming a merchant in between must not take the payee the charge
    was corrected to along with it."""

    TILES, ROOF, TO = "Aspen Tiling", "Birch Roofing", "Aspen Tile Co"

    def _send(self, *rows):
        upsert_transactions(self.conn, [Transaction(
            id=i, account_id="biz", date=str(TODAY - dt.timedelta(days=3)),
            amount=800.0, name=n.upper(), merchant_name=n, raw={})
            for i, n in rows])

    def _rename_in_between(self, door, *rows):
        """`door` is the resolver's entry the rename lands before."""
        from unittest import mock

        from oikonome.db import tenancy
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        real = getattr(merchant_identity, door)

        def late(conn, *a, **kw):
            other = tenancy.tenant_connect(tid, tenancy.APP_DSN)
            try:
                with other.transaction():
                    merchant_dedup.rename(other, self.TILES, self.TO)
            finally:
                other.close()
            return real(conn, *a, **kw)
        with mock.patch.object(merchant_identity, door, late):
            self._send(*rows)

    def _named(self):
        return {r["id"]: r["name"] for r in self.conn.execute(
            "SELECT t.id, m.name FROM transactions t JOIN merchants m "
            "ON m.id = t.merchant_id").fetchall()}

    def test_the_other_payee_keeps_its_name_and_all_that_was_said(self):
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF), ("b1", self.ROOF))
        self._say(self.ROOF)
        self._rename_in_between("resolve_again", ("a0", self.ROOF))
        self.assertEqual(self._named(), {
            "a0": self.ROOF, "a1": "Aspen Tile Co",
            "b0": self.ROOF, "b1": self.ROOF})
        self.assertEqual(self._said(self.ROOF), self.ALL)
        self.assertEqual(self._said("Aspen Tile Co"), self.NOTHING)

    def test_the_other_payee_renamed_in_between_takes_only_its_own(self):
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF), ("b1", self.ROOF))
        self._say(self.TILES)
        was, self.TILES = self.TILES, self.ROOF
        self._rename_in_between("resolve_again", ("a0", self.ROOF))
        self.assertEqual(self._named(), {
            "a0": "Aspen Tile Co", "a1": was,
            "b0": "Aspen Tile Co", "b1": "Aspen Tile Co"})
        self.assertEqual(self._said(was), self.ALL)
        self.assertEqual(self._said("Aspen Tile Co"), self.NOTHING)

    def _all_corrected(self, to, between):
        """Every charge of the contractor corrected to `to`, renamed before
        the resolver (or after it failed), and then the next charges."""
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF))
        self._say(self.TILES)
        rows = [("a0", to), ("a1", to)]
        if between:
            self._rename_in_between("resolve_again", *rows)
        else:
            with self._dying():
                self._send(*rows)
            with self.conn.transaction():
                got = merchant_dedup.rename(self.conn, self.TILES, self.TO)
            self.assertEqual(got["raws"], 1)
        self._send(*rows, ("n0", to), ("n1", self.TILES))
        self._nightly()
        self.assertEqual(self._named(), {
            "a0": to, "a1": to, "n0": to, "b0": self.ROOF, "n1": self.TO})
        # (the category stays with the bank string it was taught under)
        self.assertEqual(self._said(self.TO), {**self.ALL, "category": None})
        self.assertEqual(self._said(to), self.NOTHING)

    def test_a_new_payee_is_not_taken_when_every_charge_became_its(self):
        self._all_corrected("Zinnia Glass", True)

    def test_a_new_payee_is_not_taken_after_a_dead_resolver(self):
        self._all_corrected("Zinnia Glass", False)

    def test_a_known_payee_is_not_taken_when_every_charge_became_its(self):
        self._all_corrected(self.ROOF, True)

    def test_a_known_payee_is_not_taken_after_a_dead_resolver(self):
        self._all_corrected(self.ROOF, False)

    def test_a_merchant_the_bank_already_renamed_is_not_renamed(self):
        self._send(("a0", self.TILES), ("b0", self.ROOF))
        self._say(self.TILES)
        self._send(("a0", self.ROOF))
        self.assertEqual(
            merchant_dedup.rename(self.conn, self.TILES, self.TO),
            {"raws": 0, "rows": 0})
        self.assertEqual(self._said(self.TILES), self.ALL)

    def test_a_charge_is_not_written_while_a_rename_runs(self):
        import threading

        from oikonome.db import tenancy
        self._send(("a0", self.TILES))
        tid = self.conn.execute("SELECT current_setting('app.tenant_id') "
                                "AS t").fetchone()["t"]
        done = threading.Event()

        def sync():
            c = tenancy.tenant_connect(tid, tenancy.APP_DSN)
            try:
                upsert_transactions(c, [Transaction(
                    id="a0", account_id="biz", date=str(TODAY), amount=800.0,
                    name=self.ROOF.upper(), merchant_name=self.ROOF, raw={})])
            finally:
                c.close()
                done.set()
        t = threading.Thread(target=sync)
        with self.conn.transaction():
            merchant_identity._lock_identity(self.conn)
            t.start()
            self.assertFalse(done.wait(1.0))
            self.assertEqual(self.conn.execute(
                "SELECT merchant_name AS n FROM transactions WHERE id='a0'"
                ).fetchone()["n"], self.TILES)
        t.join(20)
        self.assertEqual(self._named(), {"a0": self.ROOF})

    def test_a_merge_in_between_takes_only_its_own(self):
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF), ("b1", self.ROOF),
                   ("c0", "Cedar Masonry"))
        self._say(self.ROOF)
        self.TO = "Cedar Masonry"
        self._rename_in_between("resolve_again", ("a0", self.ROOF))
        self.assertEqual(self._named(), {
            "a0": self.ROOF, "a1": self.TO, "c0": self.TO,
            "b0": self.ROOF, "b1": self.ROOF})
        self.assertEqual(self._said(self.ROOF), self.ALL)

    def test_a_merge_into_the_payee_it_was_corrected_to_takes_all(self):
        """The string is the target's own, so nothing is taken from it. (A
        category is not carried onto a merchant that already stood.)"""
        self._send(("a0", self.TILES), ("b0", self.ROOF))
        self._say(self.TILES)
        self.TO = self.ROOF
        self._rename_in_between("resolve_again", ("a0", self.ROOF))
        self.assertEqual(self._named(), {"a0": self.ROOF, "b0": self.ROOF})
        self.assertEqual(self._said(self.ROOF),
                         {**self.ALL, "category": None})

    def test_a_payee_seen_for_the_first_time_is_not_taken_along(self):
        self._send(("a0", self.TILES), ("a1", self.TILES))
        self._rename_in_between("resolve_again", ("a0", "Cedar Masonry"))
        self.assertEqual(self._named(), {"a0": "Cedar Masonry",
                                         "a1": "Aspen Tile Co"})

    def test_a_category_taught_in_between_is_not_the_other_payees(self):
        from oikonome.web import data
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF))
        with self._dying():
            self._send(("a0", self.ROOF))
        self.assertEqual(data._token_family(self.conn, self.TILES),
                         [self.TILES])

    def _dying(self):
        from unittest import mock
        return mock.patch.object(merchant_identity, "resolve_again",
                                 side_effect=RuntimeError("killed"))

    def _named_by_feed(self, ids, name, entity="ENT-HOLLIS", line=LINE):
        upsert_transactions(self.conn, [Transaction(
            id=i, account_id="biz", date=str(TODAY), amount=800.0, name=line,
            merchant_name=name, raw=_identity(name, entity)) for i in ids])

    def test_a_resolver_that_died_is_made_up_for_when_the_feed_resends(self):
        ids = self._pay(2)
        self._say(WAS)
        with self._dying():
            self._named_by_feed(ids, NOW)
        self.assertEqual(self._said(WAS), self.ALL)
        self._named_by_feed(ids, NOW)
        self.assertEqual(self._said(NOW), self.ALL)

    def test_after_a_dead_resolver_a_named_contractor_is_asked_about(self):
        """What the charge read before is lost, so nothing says he is the
        same payee."""
        self._named_by_feed(["c0", "c1"], "Hollis Carpentry", None)
        self._say("Hollis Carpentry")
        with self._dying():
            self._named_by_feed(["c0", "c1"], NOW)
        self._named_by_feed(["c0", "c1"], NOW)
        self.assertEqual(self._said("Hollis Carpentry")["tin"], "4321")
        self.assertIsNone(self._said(NOW)["tin"])
        self.assertEqual(selfemploy.marks_to_place(self.conn),
                         [{"payee": "Hollis Carpentry", "now": [NOW]}])

    def test_after_a_dead_resolver_a_store_never_gets_the_tax_number(self):
        self._send(("a0", self.TILES), ("b0", self.ROOF))
        self._say(self.TILES)
        with self._dying():
            self._send(("a0", self.ROOF))
        self._send(("a0", self.ROOF))
        self.assertEqual(self._named(), {"a0": self.ROOF, "b0": self.ROOF})
        self.assertEqual(self._said(self.TILES), self.ALL)
        self.assertEqual(self._said(self.ROOF), self.NOTHING)

    def test_a_charge_only_renamed_by_the_feed_still_carries_it(self):
        """The merchant the charge had is known from before the write."""
        ids = self._pay(2)
        self._say(WAS)
        rows = [Transaction(
            id=i, account_id="biz", date=str(TODAY), amount=800.0, name=LINE,
            merchant_name=NOW, raw=_identity(NOW, "ENT-HOLLIS")) for i in ids]
        upsert_transactions(self.conn, rows)
        self.assertEqual(self._said(NOW), self.ALL)

    def test_a_rename_reads_its_strings_when_its_turn_comes(self):
        """The rename waited for a sync that filed one of its strings with
        another payee."""
        from unittest import mock
        self._send(("a0", self.TILES), ("a1", self.TILES),
                   ("b0", self.ROOF))
        real = merchant_identity._lock_identity
        done = []

        def lock(conn):
            if not done:
                done.append(1)
                self._send(("a0", self.ROOF), ("a1", self.ROOF))
            return real(conn)
        with mock.patch.object(merchant_identity, "_lock_identity", lock):
            got = merchant_dedup.rename(self.conn, self.TILES, "Zeta Works")
        self.assertEqual(got, {"raws": 0, "rows": 0})
        self.assertEqual(set(self._named().values()), {self.ROOF})


class RenamedContractorTests(_Household):
    """The feed gives an already named contractor another name for the same
    bank line. It may be him, or the feed may have found it was somebody
    else, so the tax number does not move, and the household is asked."""

    HIM = "Hollis Carpentry"

    def _send(self, n, name, entity=None, line=LINE):
        upsert_transactions(self.conn, [Transaction(
            id=f"c{i}", account_id="biz",
            date=str(TODAY - dt.timedelta(days=30 * i + 2)), amount=800.0,
            name=line, merchant_name=name,
            raw=_identity(name, entity) if entity else {}) for i in range(n)])

    def _asked(self):
        return selfemploy.marks_to_place(self.conn)

    def test_his_mark_stays_and_the_household_is_asked(self):
        self._send(3, self.HIM)
        self._say(self.HIM)
        self.assertEqual(self._asked(), [])
        self._send(3, NOW, "ENT-HOLLIS")
        for _ in range(2):
            self.assertEqual(self._said(self.HIM)["tin"], "4321")
            self.assertEqual(self._said(NOW), self.BILL)
            self.assertEqual(self._asked(), [{"payee": self.HIM,
                                              "now": [NOW]}])
            self._nightly()
        selfemploy.mark_vendor(self.conn, self.eid, NOW, tin_last4="4321")
        self.assertEqual(self._asked(), [])

    def test_the_question_goes_when_the_feed_takes_it_back(self):
        self._send(2, self.HIM)
        self._say(self.HIM)
        self._send(2, NOW)
        self.assertEqual(len(self._asked()), 1)
        self._send(2, self.HIM)
        self.assertEqual(self._asked(), [])
        self.assertEqual(self._said(self.HIM), self.ALL)

    def test_the_question_names_where_a_later_merge_put_the_charges(self):
        self._send(2, self.HIM)
        self._say(self.HIM)
        self._send(2, NOW, "ENT-HOLLIS")
        merchant_dedup.rename(self.conn, NOW, "Hollis And Sons")
        self.assertEqual(self._asked(), [{"payee": self.HIM,
                                          "now": ["Hollis And Sons"]}])

    def test_a_malformed_note_of_where_he_went_is_ignored(self):
        self._send(2, self.HIM)
        self._say(self.HIM)
        for bad in ('[{"moved_to": 5}]', '[{"moved_to": "abc"}]',
                    '[{"moved_to": [{"a": 1}, null, "abc"]}]'):
            self.conn.execute("UPDATE vendor_1099 SET merged_from = %s::jsonb",
                              (bad,))
            self.assertEqual(self._asked(), [])
            self._send(2, NOW)
            self.assertEqual(self._asked(), [{"payee": self.HIM,
                                              "now": [NOW]}])
            self._send(2, self.HIM)

    def test_the_question_survives_a_restore_onto_known_merchants(self):
        from oikonome.sync import export, restore

        from .util import make_db
        self._send(2, self.HIM)
        self._say(self.HIM)
        self._send(2, NOW, "ENT-HOLLIS")
        data = export.build_zip(self.conn)
        dest = make_db()
        try:
            upsert_transactions(dest, [])
            dest.execute(
                "INSERT INTO merchants (name, name_source, plaid_entity_id) "
                "VALUES (%s, 'plaid', 'ENT-HOLLIS')", (NOW,))
            restore.restore_zip(dest, data)
            self.assertEqual(selfemploy.marks_to_place(dest),
                             [{"payee": self.HIM, "now": [NOW]}])
        finally:
            dest.close()

    def test_a_corrected_line_asks_nothing(self):
        self._send(1, self.HIM)
        self._say(self.HIM)
        self._send(1, "Bigbarn", None, "BIGBARN 221")
        self.assertEqual(self._asked(), [])

    def test_one_line_of_two_businesses_asks_which(self):
        self._pay(2)
        self._say(WAS)
        for i, (name, ent) in enumerate((
                (NOW, "ENT-HOLLIS"), ("Juniper Cabinets", "ENT-JUNIPER"))):
            upsert_transactions(self.conn, [Transaction(
                id=f"{LINE}-{i}", account_id="biz", date=str(TODAY),
                amount=800.0, name=LINE, merchant_name=name,
                raw=_identity(name, ent))])
        self.assertEqual(self._asked(), [
            {"payee": WAS, "now": [NOW, "Juniper Cabinets"]}])


class UndoneMergeTests(_Household):
    """Undoing every merge, latest first, leaves each mark and bill with the
    payee it was made for, and none on a merchant nothing is filed under."""

    NAMES = ("Aspen Tiling", "Birch Roofing", "Cedar Masonry")

    def _start(self, marked):
        upsert_transactions(self.conn, [Transaction(
            id=f"{n[0]}{i}", account_id="biz",
            date=str(TODAY - dt.timedelta(days=30 * i)), amount=800.0,
            name=n.upper(), merchant_name=n, raw={})
            for n in self.NAMES for i in range(2)])
        for i, n in enumerate(marked):
            selfemploy.mark_vendor(self.conn, self.eid, n,
                                   tin_last4=f"{1111 * (i + 1)}")
            bills.save_bill(self.conn, payee=f"Work {i}", amount=100 + i,
                            frequency="monthly", merchants=[n])
        return self._state()

    def _state(self):
        name = {str(r["id"]): r["name"] for r in self.conn.execute(
            "SELECT id, name FROM merchants").fetchall()}
        return (
            sorted((name[str(r["merchant_id"])], r["tin_last4"] or "")
                   for r in self.conn.execute(
                       "SELECT * FROM vendor_1099").fetchall()),
            {b["payee"]: sorted(name[str(i)] for i in
                                budget.bill_merchant_ids(
                                    self.conn, [b])[b["payee"]])
             for b in self.conn.execute(
                 "SELECT payee, raw FROM bills").fetchall()})

    def _undo_all(self):
        for r in self.conn.execute(
                "SELECT id FROM merchant_renames ORDER BY id DESC").fetchall():
            with self.conn.transaction():
                merchant_dedup.undo(self.conn, r["id"])

    def _check(self, marked, *renames):
        was = self._start(marked)
        for a, b in renames:
            with self.conn.transaction():
                self.assertTrue(merchant_dedup.rename(self.conn, a, b)["raws"])
        self._undo_all()
        self.assertEqual(self._state(), was)

    def test_a_merge_into_a_marked_payee_then_a_rename(self):
        a, b, c = self.NAMES
        self._check([b], (a, b), (b, "Quill Works"))

    def test_two_marked_payees_merged_then_renamed(self):
        a, b, c = self.NAMES
        self._check([a, b], (a, b), (b, "Quill Works"))

    def test_a_marked_payee_merged_into_one_nobody_spoke_of(self):
        a, b, c = self.NAMES
        self._check([a], (a, b), (b, "Quill Works"), ("Quill Works", c))

    def test_two_merges_joined_and_renamed(self):
        a, b, c = self.NAMES
        self._check([a, b, c], (c, b), (b, a), (a, "Quill Works"))

    def _again(self):
        """A household nothing was done to yet."""
        self.conn.close()
        self.setUp()

    def _undo_shuffled(self, rng):
        """Undo every change in a random order, coming back to one that is
        refused because a newer change of the same string stands."""
        todo = [r["id"] for r in self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id").fetchall()]
        rng.shuffle(todo)
        while todo:
            for i in todo:
                try:
                    with self.conn.transaction():
                        merchant_dedup.undo(self.conn, i)
                except LookupError:
                    continue
                todo.remove(i)
                yield i
                break
            else:
                self.fail(f"changes nothing can undo: {todo}")

    def test_two_merges_into_one_payee_undone_oldest_first(self):
        a, b, c = self.NAMES
        was = self._start([a, b, c])
        for x in (a, b):
            with self.conn.transaction():
                merchant_dedup.rename(self.conn, x, c)
        for r in self.conn.execute(
                "SELECT id FROM merchant_renames ORDER BY id").fetchall():
            with self.conn.transaction():
                merchant_dedup.undo(self.conn, r["id"])
        self.assertEqual(self._state(), was)

    def test_a_bill_of_two_merged_payees_keeps_the_one_still_merged(self):
        a, b, c = self.NAMES
        self._start([])
        bills.save_bill(self.conn, payee="Both", amount=50,
                        frequency="monthly", merchants=[a, b])
        for x in (a, b):
            with self.conn.transaction():
                merchant_dedup.rename(self.conn, x, c)
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM merchant_renames ORDER BY id").fetchall()]
        with self.conn.transaction():
            merchant_dedup.undo(self.conn, ids[0])
        self.assertEqual(self._state()[1], {"Both": [a, c]})
        with self.conn.transaction():
            merchant_dedup.undo(self.conn, ids[1])
        self.assertEqual(self._state()[1], {"Both": [a, b]})

    def test_a_name_given_up_and_taken_again_is_undone_step_by_step(self):
        a, b, c = self.NAMES
        self._check([a], (a, b), (b, a), (a, c))

    def _wander(self, rng, rename, steps, log):
        for _ in range(steps):
            now = sorted({r["name"] for r in self.conn.execute(
                "SELECT m.name FROM transactions t JOIN merchants m "
                "ON m.id = t.merchant_id").fetchall()})
            x = rng.choice(now)
            y = rng.choice([*now, *self.NAMES, "Quill Works", "Reed Works"])
            if x != y:
                with self.conn.transaction():
                    rename(self.conn, x, y)
                log.append((rename.__module__, x, y))

    def _some_household(self, rng):
        self._again()
        self._second_spelling(rng.sample(self.NAMES, rng.randint(0, 2)))
        self._start([n for n in self.NAMES if rng.random() < .7])
        bills.save_bill(self.conn, payee="Two", amount=70,
                        frequency="monthly",
                        merchants=rng.sample(self.NAMES, 2))
        return self._state()

    def test_renames_and_merges_undone_in_any_order(self):
        for seed in range(25):
            with self.subTest(seed=seed):
                rng, log = random.Random(seed), []
                was = self._some_household(rng)
                self._wander(rng, merchant_dedup.rename, rng.randint(2, 5),
                             log)
                for _ in self._undo_shuffled(rng):
                    # what a bill covers is where its own payees' charges are
                    self.assertEqual(self._state()[1], self._due(was[1]), log)
                self.assertEqual(self._state(), was, log)

    def test_bills_noted_by_an_older_release_undone_in_any_order(self):
        """Some undone latest first, some shuffled; some after more renames
        made since the update."""
        for seed in range(24):
            with self.subTest(seed=seed):
                rng, log = random.Random(seed), []
                was = self._some_household(rng)[1]
                self._wander(rng, released.rename, rng.randint(1, 5), log)
                if seed % 2:
                    self._wander(rng, merchant_dedup.rename,
                                 rng.randint(1, 3), log)
                if seed % 4 < 2:
                    self._undo_all()
                else:
                    for _ in self._undo_shuffled(rng):
                        pass
                self.assertEqual(self._state()[1], was, log)

    def test_a_payee_merged_in_before_an_older_note_stays_off_the_bill(self):
        a, b, c = self.NAMES
        was = self._start([a])
        for x, y in ((c, a), (a, "Quill Works")):
            with self.conn.transaction():
                released.rename(self.conn, x, y)
        self._undo_all()
        self.assertEqual(self._state()[1], was[1])

    def test_a_bill_whose_older_note_lost_its_journal_is_named_not_guessed(
            self):
        a, b, c = self.NAMES
        self._start([a])
        for x, y in ((a, b), (b, c)):
            with self.conn.transaction():
                released.rename(self.conn, x, y)
        self.conn.execute("DELETE FROM merchant_renames "
                          "WHERE to_canonical = %s", (b,))
        before = self._state()[1]
        change = self.conn.execute(
            "SELECT id FROM merchant_renames WHERE raw_merchant = %s",
            (b,)).fetchone()["id"]
        with self.conn.transaction():
            out = merchant_dedup.undo(self.conn, change)
        self.assertIn("Work 0", out["note"])
        self.assertEqual(self._state()[1], before)

    def test_every_bill_of_a_chain_undone_in_part_before_is_named(self):
        """The older release could undo a chain in the wrong order, and what
        that did to a bill shows in nothing it left."""
        a, b, c = self.NAMES
        self._start([a, b, c])
        bills.save_bill(self.conn, payee="Both", amount=9,
                        frequency="monthly", merchants=[a, b])
        for x, y in ((a, b), (b, "Quill Works")):
            with self.conn.transaction():
                released.rename(self.conn, x, y)
            activity.record(self.conn, "a@example.com", "merchant", "renamed",
                            target=y, label=x)
        first = "SELECT id FROM merchant_renames WHERE raw_merchant = %s " \
                "ORDER BY id DESC LIMIT 1"
        # the older release's undo of one string, as the log keeps it
        self.conn.execute(
            "UPDATE merchant_canonical SET canonical = %s "
            "WHERE raw_merchant = %s", (b, a))
        self.conn.execute(
            "DELETE FROM merchant_renames WHERE id = (" + first + ")", (a,))
        activity.record(self.conn, "a@example.com", "merchant", "undone",
                        target=b, label=b)
        with self.conn.transaction():
            out = merchant_dedup.undo(
                self.conn, self.conn.execute(first, (b,)).fetchone()["id"])
        for bill in ("Work 0", "Work 1", "Both"):
            self.assertIn(bill, out["note"])
        self.assertNotIn("Work 2", out["note"])
        self.assertIn(" pay:", out["note"])
        self.assertNotIn("It was not changed", out["note"])

    def test_a_chain_nothing_was_undone_of_names_no_bill(self):
        a, b, c = self.NAMES
        was = self._start([a, b, c])
        for x, y in ((a, b), (b, "Quill Works")):
            with self.conn.transaction():
                released.rename(self.conn, x, y)
            activity.record(self.conn, "a@example.com", "merchant", "renamed",
                            target=y, label=x)
        for r in self.conn.execute("SELECT id FROM merchant_renames "
                                   "ORDER BY id DESC").fetchall():
            with self.conn.transaction():
                self.assertNotIn("Work", merchant_dedup.undo(
                    self.conn, r["id"])["note"] or "")
        self.assertEqual(self._state()[1], was[1])

    def _second_spelling(self, names):
        """The bank writes these payees two ways, filed as one already."""
        for n in names:
            upsert_transactions(self.conn, [Transaction(
                id=f"{x[0]}{x[-1]}9", account_id="biz", date=str(TODAY),
                amount=800.0, name=x.upper(), merchant_name=x, raw={})
                for x in (n, f"{n} South")])
            with self.conn.transaction():
                merchant_dedup.rename(self.conn, f"{n} South", n)
            self.conn.execute("DELETE FROM merchant_renames")

    def _due(self, was):
        """Where the charges of each bill's first payees are filed now."""
        now = {r["raw"]: r["name"] for r in self.conn.execute(
            "SELECT DISTINCT t.merchant_name AS raw, m.name "
            "FROM transactions t JOIN merchants m ON m.id = t.merchant_id"
            ).fetchall()}
        return {p: sorted({now[x] for n in ns for x in (n, f"{n} South")
                           if x in now}) for p, ns in was.items()}

    def test_an_older_change_to_the_same_name_waits_for_the_newer_one(self):
        """Two renames gave the string one name: undoing the first while the
        second stands would leave a change nothing can undo."""
        a, b, c = self.NAMES
        was = self._start([a])
        for x, y in ((a, b), (b, a), (a, b)):
            with self.conn.transaction():
                merchant_dedup.rename(self.conn, x, y)
        first = self.conn.execute(
            "SELECT min(id) AS id FROM merchant_renames "
            "WHERE raw_merchant = %s", (a,)).fetchone()["id"]
        now = self._state()
        with self.assertRaisesRegex(LookupError, f"Undo “{a}” → “{b}” first"):
            with self.conn.transaction():
                merchant_dedup.undo(self.conn, first)
        self.assertEqual(self._state(), now)
        self._undo_all()
        self.assertEqual(self._state(), was)

    def test_a_contractor_merged_into_the_payee_his_charge_was_corrected_to(
            self):
        a, b, c = self.NAMES
        for step in (1, -1):
            with self.subTest(step=step):
                self._again()
                was = self._start([a, b])
                # the bank corrects one charge of his, and nothing files it
                with mock.patch.object(merchant_identity, "resolve_again",
                                       side_effect=RuntimeError("down")):
                    upsert_transactions(self.conn, [Transaction(
                        id="A0", account_id="biz", date=str(TODAY),
                        amount=800.0, name=b.upper(), merchant_name=b,
                        raw={})])
                with self.conn.transaction():
                    self.assertTrue(
                        merchant_dedup.rename(self.conn, a, b)["raws"])
                for r in self.conn.execute(
                        "SELECT id FROM merchant_renames ORDER BY id"
                        ).fetchall()[::step]:
                    with self.conn.transaction():
                        merchant_dedup.undo(self.conn, r["id"])
                self.assertEqual(self._state(), was)


class PruneTests(_Household):
    def test_a_merchant_whose_person_was_said_outlives_its_charges(self):
        ids = self._pay(1)
        mid = self._mid(WAS)
        self.conn.execute(
            "INSERT INTO person_rules (kind, key, shares) "
            "VALUES ('merchant', %s, %s)",
            (mid, jsonb([{"m": self.member, "pct": 100}])))
        self.conn.execute("DELETE FROM transactions WHERE id = ANY(%s)",
                          (ids,))
        self.conn.execute("DELETE FROM merchant_canonical")
        merchant_identity.prune_empty(self.conn)
        self._pay(1)
        self.assertEqual(self._mid(WAS), mid)


if __name__ == "__main__":
    unittest.main()
