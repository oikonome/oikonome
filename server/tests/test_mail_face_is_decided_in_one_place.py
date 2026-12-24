"""Which face a mail wears is decided in one place, and that place never
fails.

Only an explicit Light theme gives light mail: Dark, Auto and a household
that never chose all get dark, so nobody's mail changes colour unless they
picked Light. Plain text is one address's own choice and outranks the
theme for that address alone.

Every sender asks on its way to a mail that must go out whatever else is
wrong (a reset, a security notice), so anything unreadable answers "dark"
instead of raising: a resolver that raised would turn a damaged setting
into an undelivered password reset.
"""
import unittest

from oikonome.notify import mailstyle


class Boom(dict):
    def get(self, *a, **k):
        raise RuntimeError("unreadable")


class TheThemeChoosesTheDesignedFace(unittest.TestCase):
    def test_a_light_household_gets_light_mail_and_every_other_gets_dark(self):
        self.assertEqual(mailstyle.theme_face({"theme": "light"}), "light")
        for theme in ("dark", "auto", "", None, "LIGHT", "sepia", 3, ["light"]):
            self.assertEqual(mailstyle.theme_face({"theme": theme}), "dark",
                             theme)
        self.assertEqual(mailstyle.theme_face({}), "dark")

    def test_anything_unreadable_is_dark_and_never_raises(self):
        for cfg in (None, "x", 7, [], Boom()):
            self.assertEqual(mailstyle.theme_face(cfg), "dark", cfg)
            self.assertEqual(mailstyle.face_for(cfg, "a@example.test"),
                             "dark", cfg)


class PlainTextIsOneAddresssChoice(unittest.TestCase):
    CFG = {"theme": "light",
           "email_prefs": {"plain": ["pat@example.test"]}}

    def test_plain_outranks_the_theme_for_that_address_only(self):
        self.assertEqual(mailstyle.face_for(self.CFG, "Pat@Example.test "),
                         "plain")
        self.assertEqual(mailstyle.face_for(self.CFG, "sam@example.test"),
                         "light")
        self.assertEqual(
            mailstyle.face_for({"email_prefs": self.CFG["email_prefs"]},
                               "sam@example.test"), "dark")

    def test_no_address_or_a_damaged_choice_falls_back_to_the_theme(self):
        for address in (None, "", 5):
            self.assertEqual(mailstyle.face_for(self.CFG, address), "light")
        for bad in ("x", ["pat@example.test"], {"plain": "pat@example.test"},
                    {"plain": [None, 4]}, {"plain": {"pat@example.test": 1}}):
            self.assertEqual(
                mailstyle.face_for({"theme": "light", "email_prefs": bad},
                                   "pat@example.test"), "light", bad)

    def test_the_faces_are_exactly_these_three(self):
        self.assertEqual(set(mailstyle.FACES), {"dark", "light", "plain"})


if __name__ == "__main__":
    unittest.main()
