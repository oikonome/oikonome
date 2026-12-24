"""A household's answers about which payee a charge is travel with its
archive: the answer lands on the restored charge, the charge is filed
under the chosen payee, and nothing is asked again. An archive written
before answers existed has no such file and restores as it always did
(specs/payee-answers.md, "What an answer survives").
"""
import io
import unittest
import zipfile

from oikonome.engine import payee_check
from oikonome.sync import export, restore

from .payee_fixtures import BANK_NAME, MAILER, TODAY, Shop
from .util import make_db

MEMBER = "payee_answers.csv"


def _without(data: bytes, member: str) -> bytes:
    buf = io.BytesIO()
    src = zipfile.ZipFile(io.BytesIO(data))
    with zipfile.ZipFile(buf, "w") as z:
        for name in src.namelist():
            if name.rsplit("/", 1)[-1] != member:
                z.writestr(name, src.read(name))
    return buf.getvalue()


class ExportAndRestoreTests(unittest.TestCase):
    def setUp(self):
        self.src = make_db()
        self.addCleanup(self.src.close)
        self.s = Shop(self.src)
        self.other = self.s.misfiled(1, day="2026-10-16", amount=21.40)
        self.s.pin(self.other)
        self.bank = self.s.misfiled(2, day="2026-11-16", amount=19.90)
        self.s.answer(self.bank, "bank")
        self.archive = export.build_zip(self.src)

    def _dest(self):
        dest = make_db()
        self.addCleanup(dest.close)
        return dest, Shop(dest)

    def _answers(self, conn):
        return {r["txn_id"]: (r["verdict"], r["payee_key"], r["rule"],
                              r["bank_line"], r["feed_name"])
                for r in conn.execute(
                    "SELECT * FROM payee_answers").fetchall()}

    def test_the_archive_carries_the_answers_and_says_what_they_are(self):
        z = zipfile.ZipFile(io.BytesIO(self.archive))
        member = next(n for n in z.namelist() if n.endswith(MEMBER))
        text = z.read(member).decode()
        self.assertEqual(len(text.strip().splitlines()), 3)
        self.assertIn(MAILER, text)
        self.assertIn(f"{MEMBER} — your answers about which payee a charge "
                      "belongs to",
                      " ".join(z.read(next(
                          n for n in z.namelist()
                          if n.upper().endswith("README.TXT"))).decode().split()))

    def test_the_answers_land_and_the_charge_is_the_chosen_payees(self):
        dest, shop = self._dest()
        restore.restore_zip(dest, self.archive)
        self.assertEqual(self._answers(dest), self._answers(self.src))
        self.assertTrue(shop.pinned(self.other))
        self.assertEqual(shop.merchant(self.other), MAILER)
        self.assertEqual(shop.merchant(self.bank), BANK_NAME)
        st = payee_check.state(dest, [self.other, self.bank], today=TODAY)
        self.assertEqual((st[self.other]["state"], st[self.bank]["state"]),
                         ("other", "bank"))
        self.assertEqual(payee_check.asks(dest, TODAY), [])

    def test_restoring_the_same_archive_again_adds_nothing(self):
        dest, _shop = self._dest()
        restore.restore_zip(dest, self.archive)
        first = self._answers(dest)
        restore.restore_zip(dest, self.archive)
        self.assertEqual(self._answers(dest), first)

    def test_an_answer_with_a_verdict_no_door_writes_costs_only_its_row(self):
        z = zipfile.ZipFile(io.BytesIO(self.archive))
        member = next(n for n in z.namelist() if n.endswith(MEMBER))
        text = z.read(member).decode().replace(",bank,", ",someone,")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as out:
            for name in z.namelist():
                out.writestr(name, text if name == member else z.read(name))
        dest, shop = self._dest()
        restore.restore_zip(dest, buf.getvalue())
        self.assertEqual(set(self._answers(dest)), {self.other})
        self.assertEqual(shop.merchant(self.other), MAILER)

    def test_an_archive_from_before_answers_restores_as_before(self):
        dest, shop = self._dest()
        restore.restore_zip(dest, _without(self.archive, MEMBER))
        self.assertEqual(self._answers(dest), {})
        # the charge is on the ledger, with nothing a person said about it
        self.assertEqual(dest.execute(
            "SELECT count(*) AS n FROM transactions WHERE id = %s",
            (self.other,)).fetchone()["n"], 1)
        self.assertFalse(shop.pinned(self.other))
        self.assertEqual(shop.merchant(self.other), BANK_NAME)


if __name__ == "__main__":
    unittest.main()
