"""A PDF library decides which gaps between two pieces of text are spaces,
and a new version decides some of them differently. The name is part of a
file row's id, so a statement imported under one version and again under
the next would store the same charge twice.

A stored row whose name differs from the line's only in whitespace, on the
same day at the same signed amount, is that line: it keeps its id, its name
and everything a person did to it, and nothing is added beside it.

A space can also decide the sign, where only the wording gives one. Then the
stored row is corrected, still under its own name, when its whole printed
line agrees, and never at the cost of a real charge the other way."""

import datetime as dt
import unittest
from unittest import mock

from oikonome.engine import merchant_dedup, splits
from oikonome.sync import base, batches, pdfimport

from .util import add_txn, make_db, write_config

PERIOD = "Statement Period: 06/01/2026 through 06/30/2026"
# (as an earlier version spaced it, as this one does), the shapes half-width
# gaps between words were seen to give, both ways round
RESPACED = [
    ("ATM WITHDRAWAL MAINST", "ATM WITHDRAWAL MAIN ST"),
    ("CHECK #1024", "CHECK # 1024"),
    ("DIRECT DEPOSITEMPLOYER PAYROLL", "DIRECT DEPOSIT EMPLOYER PAYROLL"),
    ("DIRECT DEPOSITEMPLOYERPAYROLL", "DIRECT DEPOSIT EMPLOYER PAYROLL"),
    ("POS PURCHASE TALLOWOOD #12", "POS PUR CHASE TALLOWOOD #12"),
    ("POS PURCHASE TALLOWOOD#12", "POS PURCHASE TALLOWOOD #12"),
]


def statement(*rows) -> str:
    """rows: (name, amount) or (name, amount, balance) on 06/08."""
    return "\n".join([PERIOD] + [
        " ".join(("06/08", r[0], *r[1:])) for r in rows])


class RespacedNamesTests(unittest.TestCase):

    def setUp(self):
        self.conn = make_db()
        write_config(self.conn)

    def tearDown(self):
        self.conn.close()

    def _import(self, text, **kw):
        with mock.patch.object(pdfimport, "extract_statement",
                               return_value=(text, None)):
            return pdfimport.import_pdf(self.conn, "chk", b"", **kw)

    def _rows(self, cols="id, name, amount, removed"):
        return [tuple(r.values()) for r in self.conn.execute(
            f"SELECT {cols} FROM transactions WHERE account_id = 'chk'"
            " ORDER BY id").fetchall()]

    def test_every_respaced_name_lands_on_its_stored_row(self):
        for old, new in RESPACED:
            # a sign the statement prints, so the wording does not decide it
            money = "42.50 CR" if "PAYROLL" in old else "42.50"
            for first, second in ((old, new), (new, old)):
                with self.subTest(first=first, second=second):
                    self.conn.execute(
                        "DELETE FROM transactions WHERE account_id = 'chk'")
                    self._import(statement((first, money, "957.50")))
                    before = self._rows()
                    self.assertEqual(len(before), 1)
                    for _ in range(2):
                        res = self._import(
                            statement((second, money, "957.50")))
                        self.assertEqual(self._rows(), before)
                        self.assertEqual(
                            (res["imported"], res["matched"],
                             res["corrected"]), (0, 1, 0))

    def test_two_identical_charges_stay_two_and_a_third_is_added(self):
        old, new = RESPACED[0]
        self._import(statement((old, "20.00", "980.00"),
                               (old, "20.00", "960.00")))
        before = self._rows()
        self.assertEqual(len(before), 2)
        self._import(statement((new, "20.00", "980.00"),
                               (new, "20.00", "960.00")))
        self.assertEqual(self._rows(), before)
        third = statement((new, "20.00", "980.00"), (new, "20.00", "960.00"),
                          (new, "20.00", "940.00"))
        self.assertEqual(self._import(third)["imported"], 1)
        after = self._rows()
        self.assertEqual(len(after), 3)
        self.assertLessEqual(set(before), set(after))
        self._import(third)
        self.assertEqual(self._rows(), after)

    def test_two_in_the_file_against_one_stored_adds_exactly_one(self):
        old, new = RESPACED[0]
        self._import(statement((old, "20.00", "960.00")))
        [kept] = self._rows()
        two = statement((new, "20.00", "980.00"), (new, "20.00", "960.00"))
        self.assertEqual(self._import(two)["imported"], 1)
        after = self._rows()
        self.assertEqual(len(after), 2)
        self.assertIn(kept, after)
        # the stored row answered for the line with its own balance
        [line] = [r[0] for r in self._rows("raw->>'line', id")
                  if r[1] == kept[0]]
        self.assertIn("960.00", line)
        self._import(two)
        self.assertEqual(self._rows(), after)

    def test_an_exact_match_is_never_given_to_a_respaced_line(self):
        """Both spellings in the file, one stored: the stored row is the
        line it matches exactly, whichever comes first in the file."""
        old, new = RESPACED[0]
        for order in ((old, new), (new, old)):
            with self.subTest(order=order):
                self.conn.execute(
                    "DELETE FROM transactions WHERE account_id = 'chk'")
                self._import(statement((old, "20.00")))
                [kept] = self._rows()
                res = self._import(statement(*((n, "20.00") for n in order)))
                self.assertEqual(res["imported"], 1)
                after = self._rows()
                self.assertIn(kept, after)
                self.assertEqual({r[1] for r in after}, {old, new})

    def test_more_than_whitespace_is_another_charge(self):
        for first, second in (
                (("CHECK #1024", "20.00"), ("CHECK # 1025", "20.00")),
                (("CORNER SHOPA", "20.00"), ("CORNER SHOP B", "20.00")),
                (("CHECK 12 34", "20.00"), ("CHECK 1 234", "20.00")),
                (("CHECK 12 34", "20.00"), ("CHECK 1234", "20.00")),
                (("CORNER-SHOP", "20.00"), ("CORNER SHOP", "20.00")),
                (("CORNERSHOP", "20.00"), ("CORNER SHOP", "20.01")),
                (("CORNERSHOP", "20.00"), ("CORNER SHOP", "20.00 CR"))):
            with self.subTest(first=first, second=second):
                self.conn.execute(
                    "DELETE FROM transactions WHERE account_id = 'chk'")
                self._import(statement(first))
                self._import(statement(second))
                self.assertEqual(len(self._rows()), 2)
        # nor is the same name on another day, or on another account
        self.conn.execute("DELETE FROM transactions WHERE account_id='chk'")
        self._import(statement(("CORNERSHOP", "20.00")))
        self._import(statement(("CORNER SHOP", "20.00"))
                     .replace("06/08", "06/09"))
        self.assertEqual(len(self._rows()), 2)

    def test_what_a_person_did_to_the_row_survives(self):
        old, new = RESPACED[5]
        self._import(statement((old, "42.50", "957.50")))
        [(tid, *_)] = self._rows()
        c = self.conn
        self.assertGreater(
            merchant_dedup.rename(c, self._shown(tid), "Tallowood")["rows"], 0)
        c.execute("UPDATE transactions SET category_override = 'GIFTS'"
                  " WHERE id = %s", (tid,))
        c.execute("INSERT INTO transaction_notes (txn_id, note)"
                  " VALUES (%s, 'for the shed')", (tid,))
        c.execute("INSERT INTO transaction_splits (txn_id, line, category,"
                  " amount) VALUES (%s,1,'GIFTS',40),(%s,2,'FEES',2.5)",
                  (tid, tid))
        c.execute("INSERT INTO receipts (txn_id, image, mime)"
                  " VALUES (%s, 'x', 'image/png')", (tid,))

        def everything():
            row = dict(c.execute("SELECT * FROM transactions WHERE id = %s",
                                 (tid,)).fetchone())
            row.pop("raw")                 # the line as this file spells it
            return row, [
                [tuple(r.values()) for r in c.execute(
                    f"SELECT * FROM {t} WHERE txn_id = %s", (tid,))]
                for t in ("transaction_notes", "transaction_splits",
                          "receipts")], self._shown(tid)
        # a first repeat settles what any re-import stamps on the row
        self._import(statement((old, "42.50", "957.50")))
        before = everything()
        self.assertEqual(before[2], "Tallowood")
        for _ in range(2):
            self._import(statement((new, "42.50", "957.50")))
            self.assertEqual(everything(), before)
            self.assertEqual(len(self._rows()), 1)

    def _shown(self, tid):
        return self.conn.execute(
            "SELECT m.name FROM transactions t JOIN merchants m"
            " ON m.id = t.merchant_id WHERE t.id = %s", (tid,)
        ).fetchone()["name"]

    def test_a_row_retired_by_a_decision_is_not_brought_back(self):
        old, new = RESPACED[0]
        self._import(statement((old, "20.00")))
        self.conn.execute("UPDATE transactions SET removed = 1,"
                          " retired_at = now() WHERE account_id = 'chk'")
        before = self._rows()
        self._import(statement((new, "20.00")))
        self.assertEqual(self._rows(), before)

    def test_a_live_row_answers_before_a_retired_one(self):
        old, new = RESPACED[0]
        self._import(statement((old, "20.00"), (old, "20.00")))
        for gone in [r[0] for r in self._rows()]:
            with self.subTest(gone=gone):
                self.conn.execute(
                    "UPDATE transactions SET removed = (id = %s)::int,"
                    " retired_at = CASE WHEN id = %s THEN now() END"
                    " WHERE account_id = 'chk'", (gone, gone))
                before = self._rows()
                self._import(statement((new, "20.00")))
                self.assertEqual(self._rows(), before)
                [live] = [r[0] for r in before if r[0] != gone]
                [spelled] = [r[0] for r in self._rows("raw->>'line', id")
                             if r[1] == live]
                self.assertIn(new, spelled)
                self._import(statement((old, "20.00"), (old, "20.00")))

    def test_a_line_the_feed_now_holds_stays_with_the_feed(self):
        old, new = RESPACED[5]
        self._import(statement((old, "42.50")))
        self.conn.execute("UPDATE transactions SET removed = 1,"
                          " retired_at = now() WHERE account_id = 'chk'")
        add_txn(self.conn, dt.date(2026, 6, 8), 42.5, "Tallowood",
                account="chk", txn_id="feed-1")
        before = self._rows()
        res = self._import(statement((new, "42.50")))
        self.assertEqual(res["skipped_duplicates"], 1)
        self.assertEqual(self._rows(), before)

    def test_undoing_the_second_import_leaves_the_first_ones_row(self):
        old, new = RESPACED[0]
        b1 = batches.create(self.conn, "pdf", "chk", "a.pdf")
        self._import(statement((old, "20.00")), batch_id=b1)
        before = self._rows()
        b2 = batches.create(self.conn, "pdf", "chk", "a.pdf")
        self._import(statement((new, "20.00")), batch_id=b2)
        [(owners,)] = self._rows("raw->'_batches'")
        self.assertEqual(owners, [b1, b2])
        batches.rollback(self.conn, b2)
        self.assertEqual(self._rows(), before)

    def test_only_what_the_earlier_version_missed_is_added(self):
        first = statement(*((o, f"{20 + i}.00 CR") for i, (o, _) in
                            enumerate(RESPACED)))
        self._import(first)
        before = self._rows()
        second = statement(*((n, f"{20 + i}.00 CR") for i, (_, n) in
                             enumerate(RESPACED)), ("LATE FEE", "9.00"))
        self.assertEqual(self._import(second)["imported"], 1)
        after = self._rows()
        self.assertEqual([r[1] for r in after if r not in before],
                         ["LATE FEE"])
        self._import(second)
        self.assertEqual(self._rows(), after)


DAY = dt.date(2026, 6, 8)


def parsed(*rows) -> dict:
    """What the parser returns for `rows`: (name, amount) with the printed
    line following from them, or (name, amount, {fields to replace})."""
    return {"rows": [{
        "date": DAY, "amount": r[1], "name": r[0], "flow": None,
        "line": f"06/08 {r[0]} {abs(r[1]):.2f}", "sign_unknown": False,
        **(r[2] if len(r) > 2 else {})} for r in rows],
        "confidence": "high", "warnings": [], "period": None}


class RowsAsReadTests(unittest.TestCase):
    """Imports of lines given as read, so a sign need not be worded."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        write_config(self.conn)

    def _import(self, *rows, **kw):
        with mock.patch.object(pdfimport, "extract_statement",
                               return_value=("", None)), \
                mock.patch.object(pdfimport, "parse_statement",
                                  return_value=parsed(*rows)):
            return pdfimport.import_pdf(self.conn, "chk", b"", **kw)

    def _rows(self, cols="id, name, amount, removed"):
        return [tuple(r.values()) for r in self.conn.execute(
            f"SELECT {cols} FROM transactions WHERE account_id = 'chk'"
            " ORDER BY id").fetchall()]

    def _clear(self):
        self.conn.execute("DELETE FROM transactions WHERE account_id='chk'")


class RespacedSignTests(RowsAsReadTests):

    def test_a_space_that_decided_the_sign_corrects_the_stored_row(self):
        for kind, old, new in (
                ("bank", "DIRECT DEPOSITEMPLOYER", "DIRECT DEPOSIT EMPLOYER"),
                ("bank", "TRANSFERFROM SAVINGS", "TRANSFER FROM SAVINGS"),
                ("card", "ONLINEPAYMENT", "ONLINE PAYMENT")):
            with self.subTest(old=old):
                self._clear()

                def load(name):
                    with mock.patch.object(
                            pdfimport, "extract_statement",
                            return_value=(statement((name, "50.00")), None)):
                        return pdfimport.import_pdf(
                            self.conn, "chk", b"", amount_sign=kind)
                load(old)
                self.assertEqual(self._rows("name, amount"), [(old, 50.0)])
                res = load(new)
                self.assertEqual(self._rows("name, amount"), [(old, -50.0)])
                self.assertEqual((res["imported"], res["corrected"]), (0, 1))
                settled = self._rows()
                res = load(new)
                self.assertEqual(self._rows(), settled)
                self.assertEqual((res["imported"], res["corrected"]), (0, 0))

    def test_what_a_person_did_survives_the_correction(self):
        c = self.conn
        old, new = "TALLOWOOD#12 CREDIT", "TALLOWOOD #12 CREDIT"
        self._import((old, 42.5))
        [(tid,)] = self._rows("id")

        def shown():
            return [r["name"] for r in c.execute(
                "SELECT m.name FROM transactions t JOIN merchants m"
                " ON m.id = t.merchant_id WHERE t.account_id = 'chk'")]
        merchant_dedup.rename(c, shown()[0], "Tallowood")
        people = '[{"member": "shared", "pct": "100"}]'
        c.execute("UPDATE transactions SET category_override = 'GIFTS',"
                  " override_source = NULL, people_override = %s"
                  " WHERE id = %s", (people, tid))
        for sql in (
                "INSERT INTO manual_categories (transaction_id, category)"
                " VALUES (%s, 'GIFTS')",
                "INSERT INTO transaction_notes (txn_id, note)"
                " VALUES (%s, 'for the shed')",
                "INSERT INTO receipts (txn_id, image, mime)"
                " VALUES (%s, 'x', 'image/png')",
                "INSERT INTO payee_answers (txn_id, verdict, payee_key,"
                " bank_line, rule) SELECT id, 'bank', 'Tallowood', name,"
                " 'hold' FROM transactions WHERE id = %s"):
            c.execute(sql, (tid,))

        def kept():
            [row] = c.execute(
                """SELECT t.name, t.merchant_id, t.category_override,
                          t.override_source, t.people_override, t.removed,
                          mc.category, n.note, r.image, a.verdict,
                          a.payee_key, a.bank_line = t.name AS answer_holds
                     FROM transactions t
                     JOIN manual_categories mc ON mc.transaction_id = t.id
                     JOIN transaction_notes n ON n.txn_id = t.id
                     JOIN receipts r ON r.txn_id = t.id
                     JOIN payee_answers a ON a.txn_id = t.id
                    WHERE t.account_id = 'chk'""").fetchall()
            return dict(row), shown()
        before = kept()
        self.assertEqual(before[1], ["Tallowood"])
        self.assertTrue(before[0]["answer_holds"])
        for _ in range(2):
            self._import((new, -42.5))
            self.assertEqual(self._rows("amount"), [(-42.5,)])
            self.assertEqual(kept(), before)

    def test_a_split_leaves_its_people_on_a_row_that_is_no_spending(self):
        """Money in cannot be split, so the parts go as they do whenever a
        charge stops being spending: with whose they were kept on the row."""
        c = self.conn
        self._import(("TALLOWOOD#12 CREDIT", 42.5))
        [(tid,)] = self._rows("id")
        splits.set_split(c, tid, [{"category": "GIFTS", "amount": 40.0},
                                  {"category": "HOBBIES", "amount": 2.5}])
        c.execute("UPDATE transaction_splits SET people ="
                  """ '[{"member": "shared", "pct": "100"}]'""")
        self._import(("TALLOWOOD #12 CREDIT", -42.5))
        [(new_id, amount)] = self._rows("id, amount")
        self.assertEqual(amount, -42.5)
        self.assertEqual([p["amount"] for p in splits.for_txn(c, new_id)],
                         [40.0, 2.5])
        self.assertEqual(splits.drop_stale(c), 2)
        [(people,)] = self._rows("people_override")
        self.assertTrue(people)

    def test_a_charge_and_its_reversal_both_stay(self):
        out_, in_ = ("CORNER SHOP", 20.0), ("CORNER SHOP", -20.0)
        for order in ((out_, in_), (in_, out_)):
            for held in ((20.0,), (-20.0,), (20.0, -20.0)):
                with self.subTest(order=order, held=held):
                    self._clear()
                    self._import(*(("CORNERSHOP", a) for a in held))
                    before = self._rows()
                    res = self._import(*order)
                    after = self._rows()
                    self.assertEqual(sorted(r[2] for r in after),
                                     [-20.0, 20.0])
                    self.assertLessEqual(set(before), set(after))
                    self.assertEqual((res["imported"], res["corrected"]),
                                     (2 - len(held), 0))
                    self._import(*order)
                    self.assertEqual(self._rows(), after)

    def test_a_corrected_row_never_lands_on_another_rows_id(self):
        self._import(("CORNERSHOP", 20.0), ("CORNERSHOP", -20.0))
        two = (("CORNER SHOP", -20.0), ("CORNER SHOP", -20.0))
        res = self._import(*two)
        self.assertEqual((res["imported"], res["corrected"]), (0, 1))
        after = self._rows()
        self.assertEqual([r[1:3] for r in after], [("CORNERSHOP", -20.0)] * 2)
        self._import(*two)
        self.assertEqual(self._rows(), after)

    def test_a_corrected_row_passes_over_an_id_that_is_in_use(self):
        """The id it would take can stand for a later one of several like
        rows, the first since undone, or for another line of this file."""
        def first_of(name, amount):
            return base.FileImportIds("pdf", "chk").id_for(DAY, amount, name)
        self._import(("CORNERSHOP", 20.0), ("CORNERSHOP", -20.0),
                     ("CORNERSHOP", -20.0))
        self.conn.execute("DELETE FROM transactions WHERE id = %s",
                          (first_of("CORNERSHOP", -20.0),))
        res = self._import(("CORNER SHOP", -20.0), ("CORNER SHOP", -20.0))
        self.assertEqual((res["imported"], res["corrected"]), (0, 1))
        self.assertEqual(self._rows("amount"), [(-20.0,), (-20.0,)])

        self._clear()
        self._import(("CORNERSHOP", 20.0))
        res = self._import(
            ("CORNERSHOP", -20.0, {"line": "06/08 CORNERSHOP 20.00 980.00"}),
            ("CORNER SHOP", -20.0))
        self.assertEqual((res["imported"], res["corrected"]), (1, 1))
        self.assertEqual(self._rows("amount"), [(-20.0,), (-20.0,)])

    def test_each_stored_row_is_corrected_for_one_line(self):
        self._import(("CORNERSHOP", 20.0))
        res = self._import(("CORNER SHOP", -20.0), ("CORNER SHOP", -20.0))
        self.assertEqual((res["imported"], res["corrected"]), (1, 1))
        self.assertEqual(self._rows("amount"), [(-20.0,), (-20.0,)])

    def test_the_sign_turns_only_on_the_same_line_and_a_known_sign(self):
        for why, name, extra in (
                ("another balance", "CORNER SHOP",
                 {"line": "06/08 CORNER SHOP 20.00 980.00"}),
                ("another number", "SHOP 1 234", {}),
                ("sign unknown", "CORNER SHOP", {"sign_unknown": True})):
            with self.subTest(why):
                self._clear()
                self._import(("SHOP 12 34" if "SHOP 1" in name
                              else "CORNERSHOP", 20.0))
                [kept] = self._rows()
                res = self._import((name, -20.0, extra))
                self.assertEqual((res["imported"], res["corrected"]), (1, 0))
                self.assertIn(kept, self._rows())

    def test_a_retired_row_stays_retired_when_its_sign_is_corrected(self):
        self._import(("CORNERSHOP", 20.0))
        self.conn.execute("UPDATE transactions SET removed = 1,"
                          " retired_at = now() WHERE account_id = 'chk'")
        self._import(("CORNER SHOP", -20.0))
        self.assertEqual(self._rows("removed"), [(1,)])


class OneStoredRowAnswersOnceTests(RowsAsReadTests):

    def test_a_row_an_earlier_reading_claimed_is_not_given_again(self):
        """The stored row is the first line's, its sign since corrected;
        the second line, spaced otherwise, is a charge of its own. Held
        under a keyed id, the row is still the one that was claimed."""
        for keyed in (False, True):
            with self.subTest(keyed=keyed):
                self._clear()
                self._import(("CORNER SHOP", 20.0))
                if keyed:
                    secret = base.txn_id_secret(self.conn, create=True)
                    [(tid,)] = self._rows("id")
                    self.conn.execute(
                        "UPDATE transactions SET id = %s WHERE id = %s",
                        (base.keyed_file_id(secret, tid), tid))
                res = self._import(("CORNER SHOP", -20.0),
                                   ("CORNERSHOP", 20.0))
                self.assertEqual(sorted(self._rows("name, amount")),
                                 [("CORNER SHOP", -20.0),
                                  ("CORNERSHOP", 20.0)])
                self.assertEqual(res["corrected"], 1)

    def test_a_line_that_moved_its_row_takes_no_second_one(self):
        # stored: this line at its old sign, and another charge spaced
        # otherwise at the sign the line has now
        self._import(("CORNER SHOP", 20.0))
        self._import(("CORNERSHOP", -20.0, {"line": "06/08 CORNERSHOP 20.00"
                                            " 980.00"}))
        self._import(("CORNER SHOP", -20.0))
        self.assertEqual(sorted(self._rows("name, amount")),
                         [("CORNER SHOP", -20.0), ("CORNERSHOP", -20.0)])

    def test_a_line_stored_under_its_own_id_takes_no_second_row(self):
        self._import(("CORNER SHOP NW", 20.0), ("CORNERSHOP NW", 20.0))
        before = self._rows()
        res = self._import(("CORNER SHOP NW", 20.0), ("CORNER SHOPNW", 20.0))
        self.assertEqual(res["imported"], 0)
        self.assertEqual(self._rows(), before)


class RespacedLineTests(RowsAsReadTests):
    """The gap before an amount is spacing too: the name is unchanged, the
    stored line is not."""

    def _respace(self):
        self.conn.execute(
            "UPDATE transactions SET raw = jsonb_set(raw, '{line}',"
            " to_jsonb(replace(raw->>'line', ' ', '  ')))"
            " WHERE account_id = 'chk' AND id LIKE 'pdf:%%'")

    def test_an_old_twin_is_retired_onto_the_corrected_row(self):
        self._import(("CORNER SHOP", 20.0))
        old = self._rows("id")[0][0]
        self._import(("CORNER SHOP", -20.0, {"line": "another line"}))
        self.assertEqual(len(self._rows()), 2)
        self.conn.execute(
            "UPDATE transactions SET raw = jsonb_set(raw, '{line}',"
            " '\"06/08 CORNER SHOP 20.00\"') WHERE account_id = 'chk'")
        self._respace()
        res = self._import(("CORNER SHOP", -20.0))
        self.assertEqual(res["corrected"], 1)
        self.assertEqual([r[2] for r in self._rows() if not r[3]], [-20.0])
        self.assertEqual([r[0] for r in self._rows() if r[3]], [old])

    def test_a_row_is_retired_onto_the_feeds_row_for_its_line(self):
        self._import(("CORNER SHOP", 20.0))
        self._respace()
        add_txn(self.conn, DAY, -20.0, "CORNER SHOP", account="chk",
                txn_id="feed-1")
        res = self._import(("CORNER SHOP", -20.0))
        self.assertEqual((res["skipped_duplicates"], res["corrected"]),
                         (1, 1))
        self.assertEqual([r[0] for r in self._rows() if not r[3]],
                         ["feed-1"])


class MatchingWorkTests(RowsAsReadTests):

    def test_the_work_grows_with_the_lines_not_their_square(self):
        """Lines of one day, amount and name are told apart by their
        balance; the household's ledger waits while they are matched."""
        def calls(n):
            self._clear()

            def rows(name, first):
                return [(name, 1.0, {"line": f"06/08 {name} 1.00 {first + i}"
                                     ".00"}) for i in range(n)]
            self._import(*rows("CORNERSHOP", 10_000))
            seen = []
            real = {n_: getattr(pdfimport, n_)
                    for n_ in ("_mask_line", "_squished", "line_shape")}

            def counted(name):
                def call(*a):
                    seen.append(name)
                    return real[name](*a)
                return call
            with mock.patch.multiple(pdfimport, **{
                    k: counted(k) for k in real}):
                res = self._import(*rows("CORNER SHOP", 50_000))
            self.assertEqual((res["imported"], res["matched"]), (0, n))
            return len(seen)
        few, many = calls(40), calls(160)
        self.assertLess(many, few * 4 * 1.1)


if __name__ == "__main__":
    unittest.main()
