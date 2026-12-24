"""Surfaces whose whole behaviour hangs on a single condition.

The 1040-ES note, Settings' unknown-
section branch, the env-number helper, the login mode switch and the
tax-reserve picker are each one branch deep. Invert the condition or typo
the value it reads and the page still renders, so only an explicit test
here fails.
"""

import datetime as dt
import pathlib
import unittest

import oikonome
from oikonome.engine import compliance


def _spa(rel: str) -> str:
    return (pathlib.Path(oikonome.__file__).parent.parent.parent
            / "webapp" / "src" / rel).read_text()


class EstimatedTaxNoteTests(unittest.TestCase):
    """The 1040-ES row names the nominated tax account when there is one —
    knowing where the money IS when the deadline arrives is the point of
    nominating it. A typo or an inverted condition would ship silently."""

    def _entity(self, **over):
        e = {"income_tax_rate": 22.0}
        e.update(over)
        return e

    def test_a_nomination_is_named_on_the_deadline(self):
        rows = compliance._estimated_tax(
            self._entity(tax_reserve_account_id="acct-1"), dt.date(2026, 2, 1))
        self.assertEqual(len(rows), 1)
        self.assertIn("nominated tax account", rows[0]["note"])

    def test_no_nomination_says_nothing_extra(self):
        rows = compliance._estimated_tax(self._entity(), dt.date(2026, 2, 1))
        self.assertEqual(len(rows), 1)
        self.assertNotIn("nominated", rows[0]["note"])

    def test_an_empty_nomination_is_not_a_nomination(self):
        for empty in (None, ""):
            rows = compliance._estimated_tax(
                self._entity(tax_reserve_account_id=empty),
                dt.date(2026, 2, 1))
            self.assertNotIn("nominated", rows[0]["note"], repr(empty))

    def test_the_federal_estimate_is_a_date_whether_or_not_a_rate_is_set(self):
        """The quarterly estimate is a federal date every business sees
        beside the state ones; a nomination only adds where it is paid
        from, it never decides whether the date appears."""
        bare = compliance._estimated_tax({}, dt.date(2026, 2, 1))
        nominated = compliance._estimated_tax(
            {"tax_reserve_account_id": "acct-1"}, dt.date(2026, 2, 1))
        self.assertEqual(len(bare), 1)
        self.assertEqual([r["due"] for r in bare],
                         [r["due"] for r in nominated])


class UnknownSettingsSectionTests(unittest.TestCase):
    """A URL naming a section this instance lacks must not render a
    DIFFERENT section while the address bar goes on claiming the first."""

    def setUp(self):
        try:
            self.src = _spa("pages/Settings.tsx")
        except FileNotFoundError:
            self.skipTest("webapp/ not present")

    def test_the_branch_exists_and_is_rendered(self):
        self.assertIn("const missingSec =", self.src)
        self.assertIn("const missingNote = missingSec && (", self.src)
        self.assertIn("{missingNote}", self.src)

    def test_an_old_deep_link_still_redirects_rather_than_erroring(self):
        """Older section ids are kept so links minted in old emails still
        land somewhere real — those must NOT be reported as missing."""
        i = self.src.index("const missingSec =")
        self.assertIn("!oldSec(secParam)", self.src[i:i + 220])

    def test_it_names_which_setup_the_section_belongs_to(self):
        i = self.src.index("const missingNote = missingSec && (")
        # a section this person lacks is the owner's, or not on this server
        self.assertIn("the owner manages them", self.src[i:i + 500])
        self.assertIn("this server has none", self.src[i:i + 500])


class EnvNumHasOneHomeTests(unittest.TestCase):
    """The empty-is-not-unset rule lives in one helper: every restatement
    of it is a chance for the next caller to get it wrong, and getting it
    wrong crash-loops the container on an empty env value."""

    def test_the_helper_is_defined_once(self):
        import subprocess
        root = pathlib.Path(oikonome.__file__).parent
        out = subprocess.run(["grep", "-rn", "def env_num\\|def _env_num",
                              str(root)], capture_output=True, text=True).stdout
        self.assertEqual(len(out.strip().splitlines()), 1, out)

    def test_both_callers_use_it(self):
        """Both read their knobs through the typed readers, which are the
        empty-is-unset helper with a bound and a fallback on top."""
        import inspect

        from oikonome import envnum
        from oikonome.engine import receipts
        from oikonome.web import plaid_webhook
        for mod in (receipts, plaid_webhook):
            self.assertIs(mod.env_int, envnum.env_int)
            self.assertIs(mod.env_float, envnum.env_float)
        for fn in (envnum.env_int, envnum.env_float):
            self.assertIn("env_num(", inspect.getsource(fn))

    def test_empty_and_whitespace_are_unset(self):
        import os

        from oikonome.envnum import env_flag, env_num
        os.environ["OIKONOME_TMP_PROBE"] = ""
        try:
            self.assertEqual(env_num("OIKONOME_TMP_PROBE", "7"), "7")
            self.assertFalse(env_flag("OIKONOME_TMP_PROBE"))
            os.environ["OIKONOME_TMP_PROBE"] = "  "
            self.assertEqual(env_num("OIKONOME_TMP_PROBE", "7"), "7")
        finally:
            os.environ.pop("OIKONOME_TMP_PROBE", None)

    def test_a_falsey_string_is_not_a_true_flag(self):
        """The other half of the trap: os.environ.get alone reads "0" and
        "false" as ON."""
        import os

        from oikonome.envnum import env_flag
        for v in ("0", "false", "no", "off"):
            os.environ["OIKONOME_TMP_PROBE"] = v
            try:
                self.assertFalse(env_flag("OIKONOME_TMP_PROBE"), v)
            finally:
                os.environ.pop("OIKONOME_TMP_PROBE", None)


class LoginModeSwitchTests(unittest.TestCase):
    """Switching between authenticator and recovery mode left the typed
    digits in the box under a placeholder that now said something else."""

    def test_the_field_clears_with_the_mode(self):
        try:
            s = _spa("pages/Login.tsx")
        except FileNotFoundError:
            self.skipTest("webapp/ not present")
        self.assertIn('setRecovery(true); setTotp("")', s)
        self.assertIn('setRecovery(false); setTotp("")', s)


class TaxReservePickerAgreesWithTheCardTests(unittest.TestCase):
    """The card said "the nominated account is missing"; the picker said
    "none nominated". Two surfaces disagreeing about one fact is worse than
    either message alone."""

    def test_the_picker_admits_a_dangling_nomination(self):
        try:
            s = _spa("pages/Business.tsx")
        except FileNotFoundError:
            self.skipTest("webapp/ not present")
        self.assertIn("const dangling =", s)
        self.assertIn("the nominated account is missing", s)

    def test_the_stored_value_is_kept_not_reset(self):
        """Re-assigning the account should restore the nomination rather
        than having silently cleared it."""
        try:
            s = _spa("pages/Business.tsx")
        except FileNotFoundError:
            self.skipTest("webapp/ not present")
        self.assertIn('value={dangling ? "" : current}', s)
