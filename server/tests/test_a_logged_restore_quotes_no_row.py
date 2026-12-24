"""A restore that fails says why without putting anyone's data in a log."""

import unittest

from .test_restore_and_reset_drop_only_the_named_database import _restore


class RestoreErrorTextTests(unittest.TestCase):
    """The admin console keeps a restore's output in a file any local
    account can read; Postgres quotes the row it stopped at."""

    ERR = ("psql:<stdin>:9: ERROR:  invalid input syntax for type uuid: "
           "\\\"Corner Bakery\\\"\\nCONTEXT:  COPY transactions, line 3, "
           "column id: \\\"Corner Bakery\\\"\\nDETAIL:  Key (email)="
           "(pat@example.test) already exists.")

    def test_a_logged_restore_says_what_failed_but_quotes_no_row(self):
        r, _log = _restore(self, healthy=True, STUB_LOAD_ERR=self.ERR)
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("invalid input syntax for type uuid", out)
        self.assertNotIn("Corner Bakery", out)
        self.assertNotIn("pat@example.test", out)


if __name__ == "__main__":
    unittest.main()
