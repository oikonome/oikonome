"""A link the server emits into Settings must open a section that exists.

Alerts, emails and pushes deep-link to `/settings/<id>`. The web page
renders an empty pane for an id it does not know, and the Today strip
dismisses the alert on the click, so a dead id strands the owner with no
pointer to the fix. The mobile app opens the screen that holds the section
(and the card, when the link names one). These read the clients as text:
no build needed.

A direction typed out for a person ("Settings → Advanced → Script
tokens", in a guide, the operator script's output or a community script's
help) is the same promise with nothing to translate it: an old section id
in a URL still opens the screen that took its cards, but nobody can tap a
sentence. So every such direction in the docs, the operator scripts, the
community scripts and the integration samples must name a screen that
exists and, when it goes one step further, a card on that screen."""

import re
import unittest
from pathlib import Path

from oikonome import settings_sections

APP = Path(__file__).resolve().parents[2]
SERVER = APP / "server" / "oikonome"


def _web_sections() -> set[str]:
    # the table both clients draw their sections from; the page takes
    # its sections and its older ids from it
    page = (APP / "webapp/src/pages/Settings.tsx").read_text()
    assert "const SECS = SCREENS.map(" in page
    assert "Object.hasOwn(OLD_SECTIONS, id) ? OLD_SECTIONS[id] : null" in page
    src = (APP / "webapp/src/settingsIndex.ts").read_text()
    secs = src[src.index("export const SCREENS"):]
    secs = secs[:secs.index("\n];")]
    ids = set(re.findall(r'\bid:\s*"([a-z0-9_-]+)"', secs))
    old = src[src.index("export const OLD_SECTIONS"):]
    old = old[:old.index("};")]
    ids |= set(re.findall(r'\n  ([a-z0-9_]+): \{', old))
    return ids


def _cards(section: str) -> set[str]:
    src = (APP / "webapp/src/settingsIndex.ts").read_text()
    return set(re.findall(
        r'screen: "%s", card: "([a-z]+)"' % section, src))


def _emitted_literals() -> set[str]:
    """Section ids hard-coded into links in server source: the `link`
    field of an alert, or a URL built into a message."""
    found = set()
    pat = re.compile(r'''(?:["']link["']\s*:\s*|link\s*=\s*)f?["']'''
                     r'''/settings/([a-z0-9_-]+)''')
    for py in SERVER.rglob("*.py"):
        found |= set(pat.findall(py.read_text()))
    return found


def _index_block(name: str) -> str:
    src = (APP / "webapp/src/settingsIndex.ts").read_text()
    block = src[src.index(f"export const {name}"):]
    return block[:block.index("\n];")]


def _screen_labels() -> dict[str, str]:
    """Screen name as Settings lists it -> its id."""
    return {label: sid for sid, label in re.findall(
        r'id: "(\w+)", label: "([^"]+)"', _index_block("SCREENS"))}


def _card_names() -> dict[str, set[str]]:
    """Screen id -> the names its cards go by: each card's label, and the
    label without a trailing parenthesis ("AI (optional)" is also "AI")."""
    out: dict[str, set[str]] = {}
    for screen, _card, label in re.findall(
            r'screen: "(\w+)", card: "(\w+)",\s*label:\s*"([^"]+)"',
            _index_block("ENTRIES")):
        out.setdefault(screen, set()).update(
            {label, re.sub(r"\s*\(.*\)$", "", label)})
    return out


# Things a direction may name after a screen that are a part of a card
# rather than a card: each is drawn under that screen on both clients, and
# has no row of its own in the table.
PARTS_OF_A_CARD = {
    "security": {"Block screenshots and screen recording"},
    "household": {"Store and category rules", "Amazon accounts"},
}

# "Settings → …" about some other product's settings page, not ours.
ANOTHER_PRODUCTS_SETTINGS = ("API → Create key",)

_ARROW = r"(?:→|->)"


def _typed_direction_files() -> list[Path]:
    kinds = {".md", ".py", ".sh", ".yml", ".yaml", ".json", ".txt"}
    files = sorted((APP / "docs").rglob("*.md"))
    files += [APP / "README.md", APP / "oikonome.sh", APP / "install.sh",
              APP / "uninstall.sh"]
    for folder in ("community-scripts", "integrations"):
        files += sorted(f for f in (APP / folder).rglob("*")
                        if f.is_file() and f.suffix in kinds)
    return [f for f in files if f.exists()]


def _prose(path: Path) -> str:
    """The file as one line of plain words: emphasis marks and quoting
    dropped and wrapped lines joined, so a direction broken across two
    lines (or printed as two) is read whole. A shell script's own
    comments are not directions to anyone running it, so they are left
    out; what it prints is kept."""
    text = path.read_text(errors="replace")
    if path.suffix == ".sh":
        text = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
    text = re.sub(r"[*`_]", "", text)
    text = re.sub(r"\n\s*(?:>|#|//)?\s*", " ", text)
    text = re.sub(r"\s+", " ", text)
    if path.suffix in (".sh", ".py"):
        # one sentence printed as two lines, or written as two string
        # pieces side by side, is still one sentence to its reader
        text = re.sub(r"""["'] (?:echo )?f?["']""", "", text)
    return text


def _typed_directions() -> list[tuple[str, str]]:
    """(file, the words after "Settings →") for every typed direction."""
    found = []
    for path in _typed_direction_files():
        text = _prose(path)
        for m in re.finditer(rf"Settings ?{_ARROW} ?", text):
            rest = text[m.end():m.end() + 80]
            if rest.startswith(ANOTHER_PRODUCTS_SETTINGS):
                continue
            found.append((str(path.relative_to(APP)), rest))
    return found


def _wrong_directions(found: list[tuple[str, str]]) -> list[str]:
    screens = _screen_labels()
    cards = _card_names()
    wrong = []
    for where, rest in found:
        label = next((name for name in sorted(screens, key=len, reverse=True)
                      if rest.startswith(name)), None)
        if label is None:
            wrong.append(f"{where}: no Settings screen is called "
                         f"“{rest[:30]}…”")
            continue
        step = re.match(rf" ?{_ARROW} ?", rest[len(label):])
        if not step:
            continue
        sid = screens[label]
        after = rest[len(label) + step.end():]
        names = cards.get(sid, set()) | PARTS_OF_A_CARD.get(sid, set())
        if any(after.startswith(n) for n in names):
            continue
        home = sorted(screens_label for screens_label, other in screens.items()
                      if any(after.startswith(n)
                             for n in cards.get(other, ())))
        wrong.append(f"{where}: “{label} → {after[:30]}…” is not a card on "
                     f"{label}" + (f" (it is on {', '.join(home)})"
                                   if home else ""))
    return wrong


class TypedDirectionsNameWhatExists(unittest.TestCase):

    def test_the_reader_sees_the_table_and_the_documents(self):
        screens = _screen_labels()
        self.assertEqual(screens.get("Advanced"), "advanced")
        self.assertEqual(screens.get("Banks & data"), "banks")
        cards = _card_names()
        self.assertIn("Script tokens", cards["advanced"])
        self.assertIn("AI", cards["advanced"])
        self.assertIn("Who gets household email and push", cards["email"])
        found = _typed_directions()
        files = {where for where, _ in found}
        # the kinds of file a person is sent to Settings from
        for needed in ("docs/faq.md", "docs/guides/transactions.md",
                       "oikonome.sh",
                       "community-scripts/coinbase/coinbase_sync.py",
                       "integrations/mcp/README.md"):
            self.assertIn(needed, files)
        self.assertGreater(len(found), 100)

    def test_every_typed_direction_names_a_screen_and_card_that_exist(self):
        wrong = _wrong_directions(_typed_directions())
        self.assertFalse(wrong, "\n" + "\n".join(wrong))

    def test_a_renamed_or_moved_section_is_caught(self):
        """The check itself: a screen that no longer exists, a card named
        under a screen that does not hold it, a direction wrapped over two
        lines, and one that is fine."""
        bad = _wrong_directions([
            ("a.md", "Connections → Script tokens to mint one"),
            ("b.md", "Notifications → Email server (SMTP) and"),
            ("c.md", "Advanced → Script tokens, then"),
            ("d.md", "Advanced (owner only)"),
            ("e.md", "Household → Somewhere new"),
        ])
        self.assertEqual(len(bad), 3, bad)
        self.assertIn("no Settings screen is called", bad[0])
        self.assertIn("it is on Advanced", bad[1])
        self.assertTrue(bad[2].startswith("e.md"))
        # every named part of a card is still said somewhere a client
        # draws it, so the list cannot outlive what it excuses
        clients = "".join(
            f.read_text() for folder in ("webapp/src", "mobile/src")
            for f in (APP / folder).rglob("*.ts*"))
        for parts in PARTS_OF_A_CARD.values():
            for name in parts:
                self.assertIn(name, clients, name)


class SettingsDeepLinksResolve(unittest.TestCase):

    def test_every_listed_section_exists_on_the_web(self):
        web = _web_sections()
        self.assertIn("banks", web, "parser must see the sections")
        self.assertIn("connections", web, "parser must see the older ids")
        missing = set(settings_sections.SECTIONS) - web
        self.assertFalse(missing, f"no Settings section for {missing}")

    def test_no_hard_coded_settings_link_points_nowhere(self):
        web = _web_sections()
        dead = _emitted_literals() - web
        self.assertFalse(dead, f"server links to missing sections: {dead}")

    def test_mobile_opens_settings_for_any_section_link(self):
        src = (APP / "mobile/src/lib/alert-routes.ts").read_text()
        self.assertRegex(
            src, r'path\.startsWith\("/settings/"\)\)\s*'
                 r'return phoneRouteForSettings\(link\)')
        # the phone's table is the web's, byte for byte
        self.assertEqual(
            (APP / "mobile/src/lib/settings-index.ts").read_text(),
            (APP / "webapp/src/settingsIndex.ts").read_text())

    def test_every_card_a_link_may_name_exists(self):
        for section, cards in settings_sections.CARDS.items():
            self.assertFalse(set(cards) - _cards(section), section)
        self.assertEqual(settings_sections.settings_link("advanced", "tokens"),
                         "/settings/advanced?card=tokens")
        with self.assertRaises(KeyError):
            settings_sections.settings_link("advanced", "nonsense")

    def test_unknown_section_is_refused(self):
        with self.assertRaises(KeyError):
            settings_sections.settings_link("scripts")
