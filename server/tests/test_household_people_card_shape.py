"""The Household card's people list, on the web and the phone alike.

A household with one person sees nothing by person and nothing says why:
both cards say, right after the list, what turns it on — in the same words,
and only while the server says by person is not shown. And the phone's way
to recolour a person must be findable: the person's own colour is the
control, named as the web's colour input is named, and the palette it opens
is read out as colour names, never as hex values.
"""

import pathlib
import re
import unittest

import oikonome

_ROOT = pathlib.Path(oikonome.__file__).parent.parent.parent
HINT = "Add a second person to see spending, budgets and bills by person."


def _card(rel: str, test: unittest.TestCase) -> str:
    try:
        src = (_ROOT / rel).read_text()
    except FileNotFoundError:
        test.skipTest(f"{rel} not present")
    start = src.index("function PeopleCard(")
    return src[start:src.index("\nfunction ", start + 1)]


WEB = "webapp/src/pages/Settings.tsx"
PHONE = "mobile/src/app/settings.tsx"


class HouseholdPeopleCardShape(unittest.TestCase):
    def test_both_cards_say_what_a_second_person_turns_on(self):
        for rel, shown in ((WEB, "q.data.shown"), (PHONE, "d.shown")):
            card = _card(rel, self)
            self.assertIn(HINT, card, rel)
            guard = card[:card.index(HINT)][-160:]
            # shown only for one live person while by person is off
            self.assertRegex(
                guard, r"\{live\.length === 1 && !" + re.escape(shown),
                rel)

    def test_the_hint_follows_the_list_and_comes_before_the_add(self):
        for rel, add in ((WEB, 'aria-label="Add a person"'),
                         (PHONE, 'fieldA11y("Add a person")')):
            card = _card(rel, self)
            self.assertLess(card.index("live.map("), card.index(HINT), rel)
            self.assertLess(card.index(HINT), card.index(add), rel)

    def test_a_persons_colour_is_named_alike_on_both(self):
        self.assertIn("aria-label={`Colour for ${p.name}`}",
                      _card(WEB, self))
        phone = _card(PHONE, self)
        self.assertIn("accessibilityLabel={`Colour for ${p.name}`}", phone)
        # the phone's control is the leading swatch, and it opens the
        # palette rather than recolouring outright
        swatch = phone[phone.index("accessibilityLabel={`Colour for"):]
        swatch = swatch[:swatch.index("/>")]
        self.assertIn("setPalette(", swatch)

    def test_the_palette_opens_from_the_swatch_only(self):
        phone = _card(PHONE, self)
        self.assertIn("palette === p.id &&", phone)
        self.assertEqual(phone.count("d.palette.map("), 1)

    def test_no_colour_dot_is_read_out_as_a_hex_value(self):
        phone = _card(PHONE, self)
        for label in re.findall(r"accessibilityLabel=\{`([^`]*)`\}", phone):
            self.assertNotIn("${c}", label)
            self.assertNotRegex(label, r"#[0-9a-fA-F]{3,6}")


def _read(rel: str, test: unittest.TestCase) -> str:
    try:
        return (_ROOT / rel).read_text()
    except FileNotFoundError:
        test.skipTest(f"{rel} not present")


class DemoHidesRefusedPeopleControls(unittest.TestCase):
    """The demo refuses the store rules, so neither client offers the
    controls that save them: the bill's "Whose bill is this?" and a
    charge's "Always … for" shortcut."""

    def test_whose_bill_is_hidden_on_the_demo(self):
        for rel in ("webapp/src/components/BillPerson.tsx",
                    "mobile/src/components/person-rules.tsx"):
            src = _read(rel, self)
            hook = src[src.index("export function useBillPerson("):]
            hook = hook[:hook.index("const initial")]
            self.assertRegex(hook, r"const shown = [^;]*&& !demo;", rel)

    def test_the_always_shortcut_is_hidden_on_the_demo(self):
        for rel in ("webapp/src/components/PeoplePanel.tsx",
                    "mobile/src/components/people-editor.tsx"):
            src = _read(rel, self)
            block = src[:src.index("alwaysWords(whoWords")]
            self.assertIn("{!viewer && !demo && live.length > 0 && (() =>",
                          block, rel)


if __name__ == "__main__":
    unittest.main()
