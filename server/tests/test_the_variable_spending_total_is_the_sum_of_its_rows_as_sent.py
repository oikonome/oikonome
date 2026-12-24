"""The "Variable spending" row over a money map is the sum of the rows
printed under it, to the cent.

A reply sends every row figure rounded to the cent. The total must be
added up from those sent figures: rounding the sum of the unrounded rows
prints a total one cent away from its rows whenever the rows' fractions
of a cent add up past a half — which they do on any month whose budget
is paced from a day inside it, and on a year's paced months. Its words
are still judged on the unrounded sums, so the whole dollars beside it
stay the verdict's.
"""
import random
import unittest

from oikonome.web import todayview

FIGURES = ("actual", "expected", "budget")


def _rows(rng: random.Random) -> list[dict]:
    """A map's rows with figures that carry fractions of a cent, as a
    day's share of a month's budget does: some judged, and the planned
    rows a total never counts."""
    def figure():
        return rng.choice((0.0, rng.uniform(0, 30), rng.uniform(0, 4000)))
    rows = [{"label": f"Category {i}", "judged": True,
             "actual": round(figure(), 2) if rng.random() < 0.5 else figure(),
             "expected": figure(), "budget": figure()}
            for i in range(rng.randint(1, 9))]
    rows.append({"label": "Bills", "judged": False, "actual": figure(),
                 "expected": figure(), "budget": figure(), "pending": 0})
    rows.append({"label": "Excess cash", "judged": False, "actual": 0,
                 "actual_label": "—", "expected": 12.345, "budget": 12.345})
    return rows


def _sum_as_sent(rows: list[dict], key: str) -> float:
    return round(sum(r[key] for r in todayview.sent_plan_rows(rows)
                     if r["judged"]), 2)


class TotalIsTheSumOfItsRowsAsSent(unittest.TestCase):

    def test_three_thirds_of_a_cent_do_not_reach_the_total(self):
        rows = [{"label": n, "judged": True, "actual": 10.004,
                 "expected": 10.004, "budget": 10.004}
                for n in ("Food", "Fuel", "Everything else")]
        for basis in ("budget", "pace"):
            total = todayview.plan_total(rows, basis)
            for key in FIGURES:
                self.assertEqual(total[key], 30.00, (basis, key))

    def test_every_figure_adds_up_for_generated_rows(self):
        rng = random.Random(20240229)
        for case in range(3000):
            rows = _rows(rng)
            for basis in ("budget", "pace"):
                total = todayview.plan_total(rows, basis)
                for key in FIGURES:
                    self.assertEqual(
                        total[key], _sum_as_sent(rows, key),
                        f"case {case}, {basis}, {key}: {rows}")

    def test_no_rows_total_nothing(self):
        total = todayview.plan_total([])
        self.assertEqual([total[k] for k in FIGURES], [0, 0, 0])

    def test_the_words_are_judged_on_the_unrounded_sums(self):
        """Six rows each 0.004 short of a half dollar over pace: the
        variance is $2.98 and prints as $3, though the rows as sent add
        up to $3.00 exactly. The cents beside the total stay the
        verdict's, not a sum of rounded parts."""
        rows = [{"label": f"Category {i}", "judged": True,
                 "actual": 100.496, "expected": 100.0, "budget": 400.0}
                for i in range(6)]
        total = todayview.plan_total(rows, "pace")
        self.assertEqual(total["actual"], 603.00)
        self.assertEqual(total["status"]["vs_pace"], 2.98)


if __name__ == "__main__":
    unittest.main()
