"""A bill's recurrence rule costs the same however long its stored lists are.

The occurrence expansion runs over every bill for every month a page, an
email or the nightly pass looks at. A rule restored with thousands of byDay
codes and bySetPos positions made each month's expansion quadratic in their
lengths — a second and a few hundred MB for one bill, and a rule a few
hundred KB long exhausts the container on the first Today load. A rule is
held to what the engine can mean (engine/recurrence.py) wherever it is
written, and the expansion reads its lists through that same rule, so a row
stored before the rule existed is bounded too. Every rule the save door
writes expands to exactly the dates it always did.
"""

import calendar
import datetime as dt
import json
import random
import time
import unittest

from oikonome.engine import bills, budget, forecast, forecast_score
from oikonome.engine import recurrence
from oikonome.sync import restore

from .test_a_bill_cadence_is_bounded_by_its_length import _make_client
from .test_restore_bill_raw_shapes import _zip
from .util import make_db, seed_accounts, write_config

TODAY = dt.date(2026, 7, 15)

# a generous wall bound: the bounded expansion is microseconds, the
# unbounded one seconds at these sizes
ONE_MONTH_S = 0.25


def _hostile(n: int) -> dict:
    return {"frequency": "MONTHLY", "interval": 1,
            "byDay": ["MO"] * n, "bySetPos": [1] * n}


def _old_rule_dates_in_month(bill: dict, year: int, month: int):
    """The expansion as it was before the rule was bounded, verbatim, so the
    dates a valid rule expands to can be compared with it."""
    def _ints(seq, default):
        if not isinstance(seq, (list, tuple)):
            return default
        out = []
        for v in seq:
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                continue
        return out or default

    def _codes(seq):
        if not isinstance(seq, (list, tuple)):
            return []
        return [str(c) for c in seq if isinstance(c, str)]

    rec, anchor = bill["recurrence"], bill["anchor"]
    if not anchor:
        return []
    last_day = calendar.monthrange(year, month)[1]
    first, last = dt.date(year, month, 1), dt.date(year, month, last_day)
    if not rec.get("frequency"):
        return [anchor] if first <= anchor <= last else []
    freq = rec["frequency"].upper()
    try:
        interval = int(rec.get("interval") or 1)
    except (TypeError, ValueError):
        interval = 1
    if interval < 1:
        interval = 1
    end_on = rec.get("endOn")
    if end_on:
        try:
            if dt.date.fromisoformat(str(end_on)[:10]) < first:
                return []
        except (TypeError, ValueError):
            pass
    if freq in ("DAILY", "WEEKLY"):
        step = interval * (7 if freq == "WEEKLY" else 1)
        anchor = anchor - dt.timedelta(days=((anchor - first).days // step) * step)
        d, out = anchor, []
        while d <= last:
            if d >= first:
                out.append(d)
            d += dt.timedelta(days=step)
        return out
    if freq == "MONTHLY":
        months_diff = (year - anchor.year) * 12 + (month - anchor.month)
        if months_diff % interval:
            return []
        if rec.get("byDay"):
            wd = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
            out = []
            for code in _codes(rec.get("byDay")):
                target = wd.get(code)
                if target is None:
                    continue
                first_occ = 1 + (target - dt.date(year, month, 1).weekday()) % 7
                last_occ = last_day - (dt.date(year, month, last_day).weekday() - target) % 7
                for n in _ints(rec.get("bySetPos"), [1, 2, 3, 4, 5]):
                    day = (first_occ + 7 * (n - 1)) if n > 0 else (last_occ + 7 * (n + 1))
                    if 1 <= day <= last_day and (day - first_occ) % 7 == 0:
                        out.append(dt.date(year, month, day))
            return sorted(set(out))
        days = _ints(rec.get("byMonthDay"), [anchor.day])
        out = []
        for d in days:
            if d < 0:
                d = last_day + 1 + d
            out.append(dt.date(year, month, min(max(d, 1), last_day)))
        return sorted(set(out))
    if freq == "YEARLY":
        months = _ints(rec.get("byMonth"), [anchor.month])
        if month not in months or (year - anchor.year) % interval:
            return []
        return [dt.date(year, month, min(anchor.day, last_day))]
    return []


def _valid_rules(rng: random.Random, n: int):
    """Rules as the writers store them: the save door's cadences (any
    interval its cycle bound accepts), its one or two monthly days, a
    yearly rule's month, an end date — and the nth-weekday form older
    rules carry."""
    for _ in range(n):
        freq = rng.choice(recurrence.FREQUENCIES + ("",))
        rec: dict = {}
        if freq:
            iv = rng.choice([1, 1, 1, 2, 3, 6,
                             rng.randint(1, recurrence.max_interval(freq))])
            rec = {"frequency": rng.choice([freq, freq.lower()]),
                   "interval": iv}
            if freq == "MONTHLY":
                if rng.random() < 0.3:
                    rec["byDay"] = rng.sample(list(recurrence.WEEKDAYS),
                                              rng.randint(1, 3))
                    if rng.random() < 0.8:
                        rec["bySetPos"] = rng.sample(
                            [1, 2, 3, 4, 5, -1, -2], rng.randint(1, 3))
                else:
                    days = [-1] + list(range(1, 32))
                    rec["byMonthDay"] = rng.sample(days, rng.randint(1, 2))
            elif freq == "YEARLY" and rng.random() < 0.8:
                rec["byMonth"] = [rng.randint(1, 12)]
            if rng.random() < 0.2:
                rec["endOn"] = (TODAY + dt.timedelta(
                    days=rng.randint(-400, 400))).isoformat()
        anchor = TODAY + dt.timedelta(days=rng.randint(-1500, 1500))
        yield rec, anchor


class TheRuleIsOneDefinition(unittest.TestCase):
    def test_a_huge_restored_rule_is_cleaned_to_what_the_engine_means(self):
        raw = restore.clean_bill_raw({"dueOn": "2026-11-02",
                                      "recurrence": _hostile(20000)})
        rec = raw["recurrence"]
        self.assertLessEqual(len(rec["byDay"]), 7)
        self.assertLessEqual(len(rec["bySetPos"]), 10)
        self.assertLess(len(json.dumps(raw)), 4096)
        bill = {"recurrence": rec, "anchor": dt.date(2026, 11, 2)}
        t0 = time.perf_counter()
        out = budget._occurrences_in_month(bill, 2026, 12)
        self.assertLess(time.perf_counter() - t0, ONE_MONTH_S)
        self.assertEqual(out, [dt.date(2026, 12, 7)])

    def test_every_field_is_held_to_its_range(self):
        got = recurrence.clean({
            "frequency": "hourly", "interval": float("inf"),
            "byDay": ["MO", "MO", "xx", 3, {"a": 1}, "FR"],
            "bySetPos": [0, 6, -6, 2, 2, True, "-1", float("nan")],
            "byMonthDay": [0, 32, -32, 15, 15, -1, 10 ** 400, "9" * 5000],
            "byMonth": [0, 13, 7, 7], "endOn": 20261231, "note": "kept"})
        self.assertEqual(got, {"byDay": ["MO", "FR"], "bySetPos": [2, -1],
                               "byMonthDay": [15, -1], "byMonth": [7],
                               "note": "kept"})
        self.assertEqual(recurrence.clean({"frequency": 3}), {})
        self.assertEqual(recurrence.clean("monthly"), {})
        self.assertEqual(
            recurrence.clean({"frequency": "yearly", "interval": 10 ** 30}),
            {"frequency": "YEARLY", "interval": 20})
        self.assertEqual(recurrence.clean({"frequency": "DAILY",
                                           "interval": "7"}),
                         {"frequency": "DAILY", "interval": 7})

    def test_a_valid_rule_is_unchanged_and_expands_to_the_same_dates(self):
        rng = random.Random(1126)
        checked = 0
        for rec, anchor in _valid_rules(rng, 3000):
            cleaned = recurrence.clean(rec)
            want_rec = dict(rec)
            if "frequency" in want_rec:
                want_rec["frequency"] = want_rec["frequency"].upper()
            if not want_rec.get("frequency"):
                want_rec.pop("frequency", None)
            self.assertEqual(cleaned, want_rec, rec)
            for k in range(-14, 26, 3):
                y, m = divmod(TODAY.month - 1 + k, 12)
                y, m = TODAY.year + y, m + 1
                old = _old_rule_dates_in_month(
                    {"recurrence": rec, "anchor": anchor}, y, m)
                for r in (rec, cleaned):
                    self.assertEqual(
                        budget._rule_dates_in_month(
                            {"recurrence": r, "anchor": anchor}, y, m),
                        old, (r, anchor, y, m))
                checked += 1
        self.assertGreater(checked, 30000)

    def test_the_save_door_writes_a_clean_rule(self):
        conn = make_db()
        try:
            write_config(conn)
            for freq, iv in (("MONTHLY", 1), ("WEEKLY", 2), ("YEARLY", 1),
                             ("DAILY", 14), ("MONTHLY", 243)):
                bills.save_bill(conn, payee=f"Door {freq} {iv}", amount=40.0,
                                frequency=freq, interval=iv,
                                next_due=TODAY.isoformat(), source="manual")
            for r in conn.execute("SELECT raw FROM bills").fetchall():
                rec = r["raw"]["recurrence"]
                self.assertEqual(recurrence.clean(rec), rec)
        finally:
            conn.close()


class AHostileRowStoredRawIsBoundedOnEveryReader(unittest.TestCase):
    """The same rule written straight into the bills table, past every
    cleaner, as a row stored before the rule existed would be."""

    N = 3000

    @classmethod
    def setUpClass(cls):
        cls.conn = make_db()
        write_config(cls.conn)
        bills.save_bill(cls.conn, payee="Lantern Rent", amount=40.0,
                        frequency="MONTHLY", interval=1,
                        next_due="2026-07-06", source="manual")
        raw = cls.conn.execute(
            "SELECT raw FROM bills WHERE payee='Lantern Rent'"
        ).fetchone()["raw"]
        raw["recurrence"] = _hostile(cls.N)
        cls.conn.execute("UPDATE bills SET raw=%s::jsonb WHERE payee=%s",
                         (json.dumps(raw), "Lantern Rent"))
        cls.raw = raw

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def _quick(self, fn, bound):
        t0 = time.perf_counter()
        out = fn()
        self.assertLess(time.perf_counter() - t0, bound)
        return out

    def test_one_month_expansion_of_the_raw_rule(self):
        bill = {"recurrence": self.raw["recurrence"],
                "anchor": dt.date(2026, 7, 6)}
        out = self._quick(
            lambda: budget._occurrences_in_month(bill, 2026, 8), ONE_MONTH_S)
        self.assertEqual(out, [dt.date(2026, 8, 3)])

    def test_the_engines_bill_list_carries_the_clean_rule(self):
        bl = self._quick(lambda: budget._recurring_bills(self.conn), 2.0)
        (b,) = [b for b in bl if b["payee"] == "Lantern Rent"]
        self.assertEqual(b["recurrence"], recurrence.clean(_hostile(self.N)))
        occ = self._quick(
            lambda: budget.month_occurrences(bl, 2026, 8), ONE_MONTH_S)
        self.assertEqual([o["due"] for o in occ if
                          o["bill"]["payee"] == "Lantern Rent"],
                         [dt.date(2026, 8, 3)])

    def test_the_month_plan_and_load(self):
        self._quick(lambda: budget.recurring_load(self.conn, TODAY), 5.0)

    def test_the_nightly_due_date_roll(self):
        self._quick(lambda: bills._next_occurrence(
            self.raw["recurrence"], dt.date(2026, 7, 6), TODAY), ONE_MONTH_S)

    def test_the_forecast(self):
        self._quick(lambda: forecast.build(self.conn, TODAY), 15.0)

    def test_the_forecast_grading(self):
        self._quick(lambda: forecast_score.matched_owners(
            self.conn, TODAY - dt.timedelta(days=90), TODAY, TODAY), 5.0)


class TheRuleThroughTheRealDoors(unittest.TestCase):
    """The rule as the production paths write it: the bill save route and
    a restore of an archive's bills.csv."""

    def test_the_save_route_stores_a_clean_rule_with_the_same_dates(self):
        import uuid
        from oikonome.db import tenancy
        client = _make_client()
        client.post("/api/signup", data={
            "email": f"rule-{uuid.uuid4().hex[:8]}@example.dev",
            "password": "correct-horse-battery"})
        tid = client.get("/api/me").json()["tenant_id"]
        conn = tenancy.tenant_connect(tid)
        try:
            seed_accounts(conn)
            write_config(conn)
        finally:
            conn.close()
        saves = [("MONTHLY:1", [15, -1]), ("MONTHLY:1", [31]),
                 ("WEEKLY:2", None), ("YEARLY:1", None), ("DAILY:7305", None),
                 ("MONTHLY:243", None), ("YEARLY:20", None)]
        for i, (cadence, days) in enumerate(saves):
            body = {"payee": f"Route Rule {i}", "amount": "40",
                    "cadence": cadence, "next_due": TODAY.isoformat()}
            if days:
                body["by_month_day"] = days
            r = client.post("/api/bills/save", json=body)
            self.assertLess(r.status_code, 300, (cadence, r.text))
        conn = tenancy.tenant_connect(tid)
        try:
            rows = conn.execute(
                "SELECT raw FROM bills WHERE payee LIKE 'Route Rule %'"
            ).fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), len(saves))
        for r in rows:
            raw = r["raw"] if isinstance(r["raw"], dict) else json.loads(r["raw"])
            rec, anchor = raw["recurrence"], dt.date.fromisoformat(raw["dueOn"])
            self.assertEqual(recurrence.clean(rec), rec)
            for k in range(0, 24):
                y, m = divmod(TODAY.month - 1 + k, 12)
                bill = {"recurrence": rec, "anchor": anchor}
                self.assertEqual(
                    budget._rule_dates_in_month(bill, TODAY.year + y, m + 1),
                    _old_rule_dates_in_month(bill, TODAY.year + y, m + 1))

    def test_a_restored_archive_lands_the_rule_cleaned(self):
        conn = make_db()
        try:
            write_config(conn)
            restore.restore_zip(conn, _zip([
                {"id": "b-huge", "type": "bill", "payee": "Huge Rule Co",
                 "amount": "-40", "frequency": "MONTHLY", "active": "1",
                 "due_on": "2026-07-06",
                 "raw": json.dumps({"dueOn": "2026-07-06",
                                    "recurrence": _hostile(20000)})}]))
            raw = conn.execute("SELECT raw FROM bills WHERE id='b-huge'"
                               ).fetchone()["raw"]
            raw = raw if isinstance(raw, dict) else json.loads(raw)
            self.assertEqual(raw["recurrence"],
                             recurrence.clean(_hostile(20000)))
            t0 = time.perf_counter()
            bl = budget._recurring_bills(conn)
            budget.month_occurrences(bl, 2026, 8)
            self.assertLess(time.perf_counter() - t0, 2.0)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
