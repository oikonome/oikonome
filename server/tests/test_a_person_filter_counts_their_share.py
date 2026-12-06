"""A month's Transactions list filtered to one person counts that person's
part of each charge, not the whole charge.

The filter lists every charge any part of which is theirs; the "spent"
line and the day subtotals beside it must then say what is theirs, the
same figure Spending by person prints for the month, to the cent. Two
people's filters must never add up to more than the household spent.
"""

import datetime as dt
import unittest

from oikonome.engine import attribution
from oikonome.engine.compat import jsonb

from .test_whose_each_charge_is import (_client, _part, _person, _pin_today,
                                        _rule, _spending)
from .util import TODAY, add_txn, make_db, write_config


class APersonFilterCountsTheirShare(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.avery = _person(c, "Avery")
        self.blake = _person(c, "Blake")
        # last month: the Spending tab's 1m window
        self.day = TODAY.replace(day=1) - dt.timedelta(days=10)
        self.c = _client(c)
        _pin_today(self)

    def _month(self, **q):
        r = self.c.get("/api/transactions", params={
            "y": self.day.year, "m": self.day.month, **q})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_a_half_shared_charge_counts_half_for_each_person(self):
        c = self.conn
        add_txn(c, self.day, 86.0, "INVENTED GROCER",
                primary="FOOD_AND_DRINK")
        _rule(c, "category", "FOOD AND DRINK",
              ((self.avery, 50), (self.blake, 50)))
        a = self._month(person=str(self.avery))
        b = self._month(person=str(self.blake))
        self.assertEqual(a["listed_spend"], 43.0)
        self.assertEqual(b["listed_spend"], 43.0)
        self.assertEqual(a["day_spend"], {self.day.isoformat(): 43.0})
        # unfiltered the month still counts the whole charge
        self.assertEqual(self._month()["listed_spend"], 86.0)

    def test_the_spent_line_matches_spending_by_person_to_the_cent(self):
        c = self.conn
        t = add_txn(c, self.day, 10.01, "INVENTED DELI",
                    primary="FOOD_AND_DRINK")
        c.execute("UPDATE transactions SET people_override = %s "
                  "WHERE id = %s",
                  (jsonb([{"member": str(self.avery), "pct": 33.33},
                          {"member": str(self.blake), "pct": 33.33},
                          {"member": None, "pct": 33.34}]), t))
        add_txn(c, self.day + dt.timedelta(days=1), 47.0, "INVENTED BOOKS",
                primary="GENERAL_MERCHANDISE")
        _rule(c, "category", "GENERAL MERCHANDISE", ((self.blake, 10),
                                                    (None, 90)))
        add_txn(c, self.day, 19.99, "INVENTED CINEMA",
                primary="ENTERTAINMENT")
        _rule(c, "category", "ENTERTAINMENT", ((self.avery, 100),))
        w = _spending(self.c)
        for who, name in ((str(self.avery), "Avery"),
                          (str(self.blake), "Blake"),
                          (attribution.SHARED, "Shared")):
            got = self._month(person=who)
            self.assertEqual(round(got["listed_spend"] * 100),
                             round(_part(w, name)["total"] * 100), name)
            self.assertEqual(
                round(sum(got["day_spend"].values()) * 100),
                round(got["listed_spend"] * 100), name)


if __name__ == "__main__":
    unittest.main()
