"""Where a file import and a bank feed meet, no charge is left out.

The same fare is paid most days. A file holds some of those days and the
feed others, in either order of arrival. A row is a copy of the other
side's only on its own day, or a few days away inside the days the other
side covers: past the edge a repeated one is a new charge. One lost there would never
be noticed, because the feed does not send it again and the import counts
it as a duplicate. A charge that merely posted a day or two late is still
met once.
"""
import datetime as dt
import random
import unittest
from collections import Counter, defaultdict

from oikonome.sync import base, competitors, csvimport, mintimport, qifimport
from oikonome.sync.dedup import Cover, Deduper, _tokens

from .util import add_txn, make_db, write_config

MAPPING = {"date": "Date", "amount": "Amount", "name": "Description"}
FARE = "HARBOR FERRY"


def _day(d):
    return dt.date(2026, 6, 1) + dt.timedelta(days=d - 1)


def _csv(rows):
    return "Date,Description,Amount\n" + "".join(
        f"{_day(d).isoformat()},{name},-{amount}\n"
        for d, name, amount in rows)


class SeamTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)
        self.conn.execute("DELETE FROM transactions")

    def _feed(self, days, name=FARE, amount=3.10, tag="f"):
        return [base.Transaction(id=f"{tag}{d}", account_id="card",
                                 date=_day(d), amount=amount, name=name)
                for d in days]

    def _stored_feed(self, days, name=FARE, amount=3.10, tag="f"):
        for d in days:
            add_txn(self.conn, _day(d), amount, name, account="chk",
                    txn_id=f"{tag}{d}")

    def _import(self, rows):
        return csvimport.import_csv(self.conn, "chk", _csv(rows), MAPPING)

    def _days(self, amount=3.10):
        return [r["date"].day for r in self.conn.execute(
            "SELECT date FROM transactions WHERE removed = 0 AND amount = %s"
            " ORDER BY date", (amount,)).fetchall()]

    def test_a_feed_that_starts_where_the_file_ends_keeps_every_fare(self):
        self._import([(d, FARE, "3.10") for d in range(22, 28)])
        kept, skipped = base.filter_import_duplicates(
            self.conn, self._feed((28, 29, 30)))
        self.assertEqual(([t.id for t in kept], skipped),
                         (["f28", "f29", "f30"], 0))

    def test_a_file_that_ends_where_the_feed_starts_keeps_every_fare(self):
        self._stored_feed((28, 29, 30))
        r = self._import([(d, FARE, "3.10") for d in range(22, 28)])
        self.assertEqual((r["imported"], r["skipped_duplicates"]), (6, 0))
        self.assertEqual(self._days(), list(range(22, 31)))

    def test_an_overlap_drops_each_shared_day_once(self):
        self._stored_feed((28, 29, 30))
        r = self._import([(d, FARE, "3.10") for d in range(24, 31)])
        self.assertEqual((r["imported"], r["skipped_duplicates"]), (4, 3))
        self.assertEqual(self._days(), list(range(24, 31)))

    def test_a_feed_page_that_overlaps_drops_each_shared_day_once(self):
        self._import([(d, FARE, "3.10") for d in range(22, 28)])
        kept, _ = base.filter_import_duplicates(
            self.conn, self._feed(range(30, 24, -1)))
        self.assertEqual(sorted(t.id for t in kept), ["f28", "f29", "f30"])

    def test_every_file_format_keeps_the_fares_before_the_feed(self):
        days = range(22, 28)
        monarch = ("Date,Merchant,Category,Account,Original Statement,Amount\n"
                   + "".join(f"{_day(d)},{FARE},Travel,A,{FARE},-3.10\n"
                             for d in days))
        mint = ("Date,Description,Original Description,Amount,"
                "Transaction Type,Category,Account Name\n" + "".join(
                    f"{_day(d):%m/%d/%Y},{FARE},{FARE},3.10,debit,Travel,A\n"
                    for d in days))
        qif = "!Type:Bank\n" + "".join(
            f"D{_day(d):%m/%d/%Y}\nT-3.10\nP{FARE}\n^\n" for d in days)
        for door, text in ((competitors.import_monarch, monarch),
                           (mintimport.import_mint, mint),
                           (qifimport.import_qif, qif)):
            with self.subTest(door=door.__name__):
                self.conn.execute("DELETE FROM transactions")
                self._stored_feed((28, 29, 30))
                self.assertEqual(
                    door(self.conn, "chk", text)["skipped_duplicates"], 0)
                self.assertEqual(self._days(), list(range(22, 31)))

    def test_the_months_between_two_files_are_not_covered(self):
        for n, days in enumerate((range(1, 6), range(20, 26))):
            text = _csv([(d, FARE, "3.10") for d in days])
            csvimport.import_csv(self.conn, "chk", text, MAPPING,
                                 batch_id=f"b{n}")
        kept, _ = base.filter_import_duplicates(
            self.conn, self._feed((6, 7, 18, 19)))
        self.assertEqual(len(kept), 4)

    # a charge that posts late is still one charge

    BACKGROUND = [(d, f"SHOP{chr(97 + d)}", f"{d}.40") for d in range(1, 29, 3)]

    def test_a_charge_posted_two_days_later_is_met_by_the_feed(self):
        self._import(self.BACKGROUND + [(14, "CEDAR BOOKS", "18.25")])
        kept, skipped = base.filter_import_duplicates(
            self.conn, self._feed((1,), "SHOPb", 1.40, "x")
            + self._feed((16,), "CEDAR BOOKS 0031", 18.25)
            + self._feed((28,), "SHOPc", 28.40, "x"))
        self.assertNotIn("f16", [t.id for t in kept])

    def test_a_charge_posted_two_days_later_is_met_by_the_file(self):
        for d, name, amount in self.BACKGROUND:
            self._stored_feed((d,), name, float(amount), "x")
        self._stored_feed((16,), "CEDAR BOOKS 0031", 18.25)
        r = self._import(self.BACKGROUND + [(14, "CEDAR BOOKS", "18.25")])
        self.assertEqual(r["imported"], 0)

    def test_a_late_charge_near_the_edge_is_met_when_it_is_alone(self):
        self._import(self.BACKGROUND + [(26, "CEDAR BOOKS", "18.25")])
        kept, _ = base.filter_import_duplicates(
            self.conn, self._feed((27,), "CEDAR BOOKS", 18.25))
        self.assertEqual(kept, [])

    def test_a_charge_dated_past_the_edge_is_met_when_it_is_alone(self):
        self._import(self.BACKGROUND + [(28, "CEDAR BOOKS", "18.25")])
        kept, _ = base.filter_import_duplicates(
            self.conn, self._feed((30,), "CEDAR BOOKS", 18.25))
        self.assertEqual(kept, [])

    def test_a_file_meets_a_lone_charge_the_feed_dates_after_its_start(self):
        self._stored_feed((20,), "CEDAR BOOKS", 18.25)
        self._stored_feed((25,), "LIBRARY", 4.40, "x")
        r = self._import(self.BACKGROUND[:7] + [(18, "CEDAR BOOKS", "18.25")])
        self.assertEqual(r["skipped_duplicates"], 1)

    def test_two_late_charges_at_the_edge_are_both_kept(self):
        self._import(self.BACKGROUND + [(28, "CEDAR BOOKS", "18.25")])
        kept, _ = base.filter_import_duplicates(
            self.conn, self._feed((30, 31), "CEDAR BOOKS", 18.25))
        self.assertEqual(len(kept), 2)

    def test_a_pending_charge_and_its_posted_row_are_one(self):
        self._import(self.BACKGROUND + [(14, "CEDAR BOOKS", "18.25")])
        for tid, d in (("hold", 14), ("posted", 15)):
            row = base.Transaction(id=tid, account_id="card", date=_day(d),
                                   amount=18.25, name="CEDAR BOOKS",
                                   pending=tid == "hold")
            kept, _ = base.filter_import_duplicates(self.conn, [row])
            self.assertEqual(kept, [], tid)

    def test_a_run_of_fares_posted_a_day_late_is_met_whole(self):
        # each of the feed's rows is the day before's in the file; taking
        # the same day first leaves the ends, which make room for each other
        self._import(self.BACKGROUND
                     + [(d, FARE, "3.10") for d in range(10, 16)])
        kept, skipped = base.filter_import_duplicates(
            self.conn, self._feed(range(11, 17)))
        self.assertEqual((kept, skipped), ([], 6))


def _ledger(r, days, pairs):
    out = []
    for d in range(days):
        if r.random() < .6:
            out.append((d, "ferry"))
        if r.random() < .3:
            out.append((d, "coffee"))
        if r.random() < pairs:           # one shop, twice, and never again
            out += [(d, f"pair{d}"), (d + r.choice((1, 2, 3)), f"pair{d}")]
        out += [(d, f"shop{r.randrange(10 ** 6)}")
                for _ in range(r.randrange(3))]
    return out


def seam_counts(seeds, overlap, *, days=80, late=.25, pairs=.08):
    """(lost, doubled, charges) over random ledgers, both orders of
    arrival, through the two matchers. The feed dates a charge up to three
    days after the file does; `overlap` is the days both hold, None for a
    file wholly inside the feed's days."""
    lost = doubled = total = 0
    for seed in seeds:
        r = random.Random(seed)
        amounts: dict = defaultdict(lambda: len(amounts) + 1)
        charges = [(i, amounts[k], k, d,
                    d + (r.choice((1, 1, 2, 3)) if r.random() < late else 0))
                   for i, (d, k) in enumerate(_ledger(r, days, pairs))]
        end = days // 2 if overlap is not None else days - 15
        start = end + 1 - overlap if overlap is not None else 3
        first = 0 if overlap is not None else 15
        file = [(i, a, k, _day(d)) for i, a, k, d, _ in charges
                if first <= d <= end]
        feed = [(i, a, k, _day(p)) for i, a, k, _, p in charges if p >= start]
        truth = Counter(a for i, a in {c[:2] for c in file}
                        | {c[:2] for c in feed})
        for pool, batch, guard in ((feed, file, False), (file, feed, True)):
            cells = defaultdict(list)
            for i, a, k, d in pool:
                cells[(a * 100, d)].append(
                    {"id": str(i), "account": "f", "group": None,
                     "tokens": _tokens(k), "used": False})
            cover = Cover([(min(c[3] for c in pool),
                            max(c[3] for c in pool))])
            if guard:
                m = base.ImportOverlapGuard(None)
                m._by_cell, m._covers = cells, {"f": cover}
                m._lo, m._hi = dt.date.min, dt.date.max
                held = [x is not None for x in _by_page(m, batch)]
            else:
                m = Deduper(None, "f", "csv", [])
                m._by_cell, m._cover = cells, cover
                held = m.covered([(d, a, k) for _, a, k, d in batch])
            stored = Counter(a for _, a, _, _ in pool) + Counter(
                c[1] for c, h in zip(batch, held) if not h)
            for a in truth | stored:
                diff = stored[a] - truth[a]
                lost += max(0, -diff)
                doubled += max(0, diff)
            total += sum(truth.values())
    return lost, doubled, total


def _by_page(guard, batch, size=50):
    """The newest rows first, a page at a time, as a feed sends them."""
    order = sorted(range(len(batch)), key=lambda i: batch[i][3], reverse=True)
    out = [None] * len(batch)
    slack = dt.timedelta(days=30)
    guard._lo, guard._hi = (min(c[3] for c in batch) - slack,
                            max(c[3] for c in batch) + slack)
    for n in range(0, len(order), size):
        page = order[n:n + size]
        for i, hit in zip(page, guard.match_all([
                base.Transaction(id=str(i), account_id="g", date=batch[i][3],
                                 amount=batch[i][1], name=batch[i][2])
                for i in page])):
            out[i] = hit
    return out


class RandomLedgerTests(unittest.TestCase):
    OVERLAPS = (0, 1, 2, 3, 5, 8, 14, 30, None)

    def test_no_charge_of_a_usual_ledger_is_lost_at_any_overlap(self):
        for overlap in self.OVERLAPS:
            with self.subTest(overlap=overlap):
                lost, doubled, total = seam_counts(range(25), overlap,
                                                   pairs=0)
                self.assertEqual(lost, 0)
                # the price: late repeats by the seam, shown twice
                self.assertLess(doubled / total, .01)

    def test_only_a_twice_only_charge_across_the_edge_can_be_lost(self):
        """Two real charges, the only two of their shop, one on each side
        of the edge and days apart, look just like one charge dated twice.
        That is taken as one; it must stay rare even in ledgers full of
        such pairs."""
        lost = total = 0
        for overlap in self.OVERLAPS:
            got = seam_counts(range(25), overlap)
            lost, total = lost + got[0], total + got[2]
        self.assertLess(lost / total, .001)


if __name__ == "__main__":
    unittest.main()
