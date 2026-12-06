"""Whatever moves under the ledger, and however long ago an answer was
given, a person's counted pay is only pay of a stream that was on screen
when that person's answer was posted for it (specs/w2-wages.md, "Before
the W-2: an answer records what it was given for").

Randomised households (fixed seed), read on three days a season apart:
one or two accounts at one bank that may print the same last four, one to
three payroll streams through a small pool of processors that start and
stop (so a stream ages out of the window while another goes on), some
folding into one row with one-off descriptions. On each day the household
answers some rows from what each row lists. Between the days the ledger
moves: a payer is renamed, the feed's name is set aside on some deposits,
an account moves to a new id with or without a record of the move, an
account is removed, a second account with the same last four appears and
takes someone else's pay under the same line, someone else's pay arrives
under the same feed name and words through an identified outlet, another
employer's pay starts through the same processor and account.

On every day, what counts for a person never exceeds the year's deposits
so far whose own last answer was that person's: a deposit takes the answer
of each post made while a row listed it, and one no post has listed yet
continues its line (one description into one account from one payer as
the feed tells it: an outlet, else with or without the feed's name).
Being asked again is the allowed loss.

A household nothing moved under reads the same figures whether its
answers are stored under the first keying or the current one.
"""
import datetime as dt
import json
import random
import unittest

from oikonome.engine import budget, paychecks

from .test_this_years_paychecks_close_the_wage_base import TODAY, _Household
from .util import add_txn

DAYS = (dt.date(2025, 9, 30), dt.date(2026, 2, 27), TODAY)
PROCESSORS = ("Gusto", "Invented Payroll", "Northwind Staffing")
EMPLOYERS = ("BRIGHT MILLS", "CEDAR ROW", "MAPLE WORKS", "HARBOR CLINIC")
OUTLETS = ("Lakeside Clinic", "Ridge Bakery")
LETTERS = "BCDFGHJKLMNPQRSTVWXZ"
KEYISH = {"key", "members", "members_all", "uncovered_members"}
TRIALS = 150


class CountedPayIsPayThatWasShownTests(_Household):
    def setUp(self):
        super().setUp()
        self.conn.execute("UPDATE items SET aggregator = 'plaid',"
                          " institution_id = 'ins_9' WHERE id = 'it1'")

    def _reset(self):
        self.conn.execute("DELETE FROM transactions WHERE id LIKE 'p-%%'")
        self.conn.execute("DELETE FROM accounts WHERE id LIKE 'x-%%'")
        self.conn.execute("DELETE FROM merchant_canonical")
        self.conn.execute("DELETE FROM merchant_renames")
        self.conn.execute("DELETE FROM account_adoptions")
        with budget.config_txn(self.conn) as cfg:
            cfg.pop(paychecks.SS_KEY, None)
        self.of = {}             # (day, amount) -> description
        self.ids = {}            # (day, amount) -> ledger id
        self.first = {}          # account id -> the id it began under
        self.carried = {}        # what pay not yet shown continues

    def _account(self, aid, mask):
        self.conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype, mask,"
            " balance_current) VALUES (%s, 'it1', 'Checking', 'depository',"
            " 'checking', %s, 0)", (aid, mask))

    def _stream(self, rnd, merchant, employer, account, first, last,
                outlet=None):
        """A biweekly stream into one account, a few of its checks under
        one-off references; every amount unique to the cent, so a deposit
        is known by its day and amount."""
        base = rnd.choice((1_800, 2_400, 3_100, 4_200))
        line = f"{merchant.upper()} PAYROLL {employer}"
        odd = rnd.random() < 0.3
        d = first
        while d <= last:
            self._n += 1
            amount = round(base + self._n / 100, 2)
            name = line
            if odd and rnd.random() < 0.45:
                name = f"{line} {''.join(rnd.sample(LETTERS, 6))}"
            add_txn(self.conn, d, -amount, name, account=account,
                    primary="INCOME", detailed="INCOME_WAGES",
                    merchant=merchant, txn_id=f"p-{self._n}")
            if outlet:
                self.conn.execute("UPDATE transactions SET merchant_outlet"
                                  " = %s WHERE id = %s",
                                  (outlet, f"p-{self._n}"))
            # what a later deposit continues: the same description, which
            # a row lists as one line (`_line`)
            self.of[(d, amount)] = paychecks.series_words(name)
            self.ids[(d, amount)] = f"p-{self._n}"
            d += dt.timedelta(days=14)

    def _line(self):
        """Each deposit's line now, as the ledger tells one stream from
        another: its description, the account it is paid into (under the
        id that account began with) and who the feed says paid it — the
        outlet it came through, else whether the feed's name still stands
        on it. A deposit no posted row has held yet continues the line
        it is on."""
        at = {r["id"]: (self.first.get(r["account_id"], r["account_id"]),
                        r["merchant_outlet"] or r["merchant_name"] is None)
              for r in self.conn.execute(
                  "SELECT id, account_id, merchant_outlet, merchant_name"
                  " FROM transactions WHERE id LIKE 'p-%%'").fetchall()}
        return {dep: (self.of[dep],) + at[i] for dep, i in self.ids.items()}

    def _answer(self, rnd, day, last):
        """The household answers some rows from what each one lists; the
        deposits each post covered on screen take its answer, each
        deposit keeping its own."""
        line = self._line()
        series = paychecks._year_series(self.conn, day.year, day)
        if series is None:
            return
        series = series[0]
        rows = paychecks.received(self.conn, "primary", day.year,
                                  day)["listed"]
        # in a fixed order, so a seed draws the same household every run
        for row in sorted(rows, key=lambda r: r["key"]):
            if rnd.random() < 0.4:
                continue
            who = rnd.choice(("primary", "spouse", "spouse", "no", None))
            view = row["members_all"] if rnd.random() < 0.5 else row[
                "members"]
            sr = series[row["key"]]
            if who is not None and row["answer"] not in (None, who):
                before = row["answer"]
            else:
                before = None
            with budget.config_txn(self.conn) as cfg:
                got = paychecks.ss_stored(cfg)
                try:
                    paychecks.place_answer(
                        got, paychecks.series_members(self.conn, day.year,
                                                      day),
                        row["key"], who,
                        shown=frozenset(view) if view else None)
                except paychecks.SeriesChanged:
                    continue
                cfg[paychecks.SS_KEY] = got
            members = (view or list(sr["members"])) if who else list(
                sr["members"])
            for m in members:
                for d, a in sr["members"].get(m, ()):
                    dep = (d, round(a, 2))
                    last[dep] = self.carried[line[dep]] = who
            if before is not None:
                # a different answer forgets what carried the old one in
                # this row and was not shown: that pay carries no answer
                for m in set(sr["members"]) - set(members):
                    for d, a in sr["members"][m]:
                        dep = (d, round(a, 2))
                        if last.get(dep) == before:
                            last[dep] = None
                        if self.carried.get(line[dep]) == before:
                            self.carried[line[dep]] = None

    def _move(self, rnd, accounts, day):
        """One thing that changes what a key's inputs read."""
        what = rnd.choice(("rename", "aside", "move", "move_unrecorded",
                           "remove", "twin_paid", "outlet", "newcomer"))
        later = day + dt.timedelta(days=rnd.randint(3, 20))
        if what == "rename":
            self.conn.execute(
                "INSERT INTO merchant_canonical (raw_merchant, canonical,"
                " method, as_of) VALUES (%s, %s, 'manual', now())"
                " ON CONFLICT (tenant_id, raw_merchant) DO UPDATE SET"
                " canonical = EXCLUDED.canonical",
                (rnd.choice(PROCESSORS), f"Renamed {rnd.randint(1, 9)}"))
        elif what == "aside":
            ids = [r["id"] for r in self.conn.execute(
                "SELECT id FROM transactions WHERE id LIKE 'p-%%' AND"
                " merchant_name IS NOT NULL ORDER BY id").fetchall()]
            self.conn.execute(
                "UPDATE transactions SET merchant_name_set_aside ="
                " merchant_name, merchant_name = NULL WHERE id = ANY(%s)",
                ([i for i in ids if rnd.random() < 0.5],))
        elif what in ("move", "move_unrecorded"):
            old = rnd.choice(accounts)
            new = f"{old}-m{rnd.randint(1, 99)}"
            self.conn.execute(
                "INSERT INTO accounts (id, item_id, name, type, subtype,"
                " mask, balance_current) SELECT %s, item_id, name, type,"
                " subtype, mask, 0 FROM accounts WHERE id = %s", (new, old))
            self.conn.execute("UPDATE transactions SET account_id = %s"
                              " WHERE account_id = %s", (new, old))
            self.conn.execute("DELETE FROM accounts WHERE id = %s", (old,))
            if what == "move":
                self.conn.execute(
                    "INSERT INTO account_adoptions (account_id,"
                    " old_account_id, item_id, reconciled_at) VALUES"
                    " (%s, %s, 'it1', now())", (new, old))
            self.first[new] = self.first.get(old, old)
            accounts[accounts.index(old)] = new
        elif what == "remove":
            self.conn.execute("UPDATE accounts SET user_removed_at = now()"
                              " WHERE id = %s", (rnd.choice(accounts),))
        elif what in ("twin_paid", "outlet", "newcomer"):
            got = self.conn.execute(
                "SELECT t.merchant_name, t.name, t.account_id, a.mask"
                " FROM transactions t JOIN accounts a ON a.id = t.account_id"
                " WHERE t.id LIKE 'p-%%' AND t.merchant_name IS NOT NULL"
                " AND t.merchant_outlet IS NULL ORDER BY t.id").fetchall()
            if not got:
                return what
            pick = rnd.choice(got)
            employer = next(e for e in EMPLOYERS if e in pick["name"])
            end = TODAY if rnd.random() < 0.7 else later + dt.timedelta(
                days=rnd.randint(60, 200))
            if what == "twin_paid":
                # a second account at the bank with the same last four,
                # and someone else's pay into it under the same line
                twin = f"x-twin{rnd.randint(100, 999)}"
                self._account(twin, pick["mask"])
                accounts.append(twin)
                self._stream(rnd, pick["merchant_name"], employer, twin,
                             later, end)
            elif what == "outlet":
                # someone else's pay under the same feed name and words,
                # through an identified outlet
                self._stream(rnd, pick["merchant_name"], employer,
                             pick["account_id"], later, end,
                             outlet=rnd.choice(OUTLETS))
            else:
                used = {e for r in got for e in EMPLOYERS
                        if r["account_id"] == pick["account_id"]
                        and e in (r["name"] or "")}
                free = [e for e in EMPLOYERS if e not in used]
                if free:
                    self._stream(rnd, pick["merchant_name"],
                                 rnd.choice(free), pick["account_id"],
                                 later, end)
        return what

    def _figures(self, day):
        out = {}
        for who in ("primary", "spouse"):
            got = paychecks.received(self.conn, who, day.year, day)
            got["listed"] = [{k: v for k, v in r.items() if k not in KEYISH}
                             for r in got["listed"]]
            got["problems"] = [{k: v for k, v in p.items() if k != "key"}
                               for p in got["problems"]]
            out[who] = got
        return json.dumps(out, sort_keys=True, default=str)

    def _as_first_keying(self, day):
        """The household's current answers written as the first keying
        would have held them: each deposit's own first-keying key with
        the answer that covers its stream now."""
        series = paychecks.series_members(self.conn, day.year, day)
        stored = paychecks.ss_stored(budget.load_config(self.conn))
        answers = paychecks.resolved(stored, series)
        old = {}
        for h, st in paychecks._streams(series).items():
            if h in answers:
                for _raw, own, _fold in st["deposits"]:
                    old[own] = answers[h]
        return old

    def _bound(self, who, day, last):
        start = dt.date(day.year, 1, 1)
        line = self._line()
        return sum(a for (d, a) in self.of
                   if start <= d <= day and who == (
                       last[(d, a)] if (d, a) in last
                       else self.carried.get(line[(d, a)])))

    def test_counted_pay_never_exceeds_the_pay_of_streams_that_were_shown(
            self):
        rnd = random.Random(7)
        moved_any = still = 0
        for trial in range(TRIALS):
            self._reset()
            accounts = [f"x-a{trial}"]
            if rnd.random() < 0.5:
                accounts.append(f"x-b{trial}")
            for a in accounts:
                self._account(a, rnd.choice(("1111", "1111", "2222", None)))
            taken = set()
            for _ in range(rnd.randint(1, 3)):
                pick = (rnd.choice(PROCESSORS), rnd.choice(EMPLOYERS),
                        rnd.choice(accounts))
                if pick in taken:
                    continue
                taken.add(pick)
                first = dt.date(2025, 1, 2) + dt.timedelta(
                    days=rnd.randint(0, 120))
                last_day = TODAY if rnd.random() < 0.6 else (
                    first + dt.timedelta(days=rnd.randint(120, 400)))
                self._stream(rnd, *pick, first, last_day)
            last: dict[tuple, str | None] = {}
            moves = []
            for i, day in enumerate(DAYS):
                self._answer(rnd, day, last)
                for who in ("primary", "spouse"):
                    got = paychecks.received(self.conn, who, day.year,
                                             day)["total"]
                    bound = self._bound(who, day, last)
                    self.assertLessEqual(
                        got, round(bound, 2) + 0.005,
                        (trial, day, who, moves, got, bound))
                if i < len(DAYS) - 1:
                    moves += [self._move(rnd, accounts, day)
                              for _ in range(rnd.choice((0, 0, 1, 2)))]
            if moves:
                moved_any += 1
                continue
            still += 1
            now = self._figures(TODAY)
            old = self._as_first_keying(TODAY)
            with budget.config_txn(self.conn) as cfg:
                cfg[paychecks.SS_KEY] = old
            self.assertEqual(self._figures(TODAY), now, trial)
        # both kinds of household were drawn
        self.assertGreater(moved_any, TRIALS // 4)
        self.assertGreater(still, TRIALS // 8)


if __name__ == "__main__":
    unittest.main()
