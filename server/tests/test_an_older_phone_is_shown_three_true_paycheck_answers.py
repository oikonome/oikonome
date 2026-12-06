"""An older phone's three paycheck answers stay true ones.

A household read by person is offered a fourth paycheck answer, "two
people's pay". A phone that shows a question as a system dialog shows
only its first three answers, so the first three must be the three every
client has always known, each meaning what its own words say, with the
new one last. The answer such a phone cannot give changes no wage
figure: two people's pay counts for nobody's Social Security wages,
exactly as "No" does.

Every name and figure here is invented.
"""
import datetime as dt

from oikonome.engine import paychecks

from . import test_income_by_person as household

D = dt.date
YEAR = household.YEAR


class TheFirstThreeAnswers(household._Household):
    def test_are_the_ones_every_client_knows_and_the_new_one_is_last(self):
        for weekly in (False, True):
            old = paychecks.ANSWER_WORDS[weekly][1]
            new = paychecks.ANSWER_WORDS_PEOPLE[weekly][1]
            self.assertEqual(list(new)[:3], ["primary", "spouse", "no"])
            self.assertEqual(list(new)[3:], ["joint"])
            # a person's own pay is asked in the same words as before
            for who in ("primary", "spouse"):
                self.assertEqual(new[who], old[who])
            # "No" says only what it stores now that two people's pay
            # has an answer of its own
            self.assertNotIn("two people", new["no"])

    def test_two_peoples_pay_counts_for_no_ones_wages_as_no_does(self):
        self.biweekly(D(YEAR, 1, 9), D(YEAR, 6, 30), 1500.0)
        today = D(YEAR, 7, 1)
        totals = {}
        for said in ("no", "joint"):
            self.answer(said)
            totals[said] = [
                paychecks.received(self.conn, who, YEAR, today,
                                   people_words=True)["total"]
                for who in ("primary", "spouse")]
        self.assertEqual(totals["joint"], totals["no"])
        self.assertEqual(totals["no"], [0, 0])
