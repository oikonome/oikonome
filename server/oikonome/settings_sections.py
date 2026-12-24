"""Every Settings section the server links into, in one place.

Alerts, emails and pushes deep-link into the web app's Settings page by
section id (`/settings/<id>`). A link to an id the page does not know
renders an empty pane: the owner lands nowhere with the alert already
dismissed. Build those links with `settings_link`, which accepts only the
ids listed here; tests/test_settings_deep_links_resolve.py checks this
table against the sections webapp/src/pages/Settings.tsx accepts and the
mobile link mapping, so a renamed section fails a test instead of a
household."""

# id -> what lives there (for the reader; the id is the contract)
SECTIONS = {
    "security": "the person's own sign-in: email, password, two-step",
    "email": "notifications: the schedule and who receives what",
    "household": "who signs in, whose money, the household's time zone",
    "banks": "bank connections, sync, the export",
    "display": "theme, the page each app opens on, wizards",
    "advanced": "AI, script tokens, webhooks, a self-hosted server's keys",
    # only present when the installed add-on has an account section
    "billing": "the add-on's account section",
}


# section -> the cards a link may open that section at (`?card=<id>`): the
# web scrolls to the card and the phone opens the screen that holds it
CARDS = {
    "banks": ("conn", "export"),
    "advanced": ("tokens", "ai"),
}


def settings_link(section: str, card: str | None = None) -> str:
    """The web path of one Settings section, at one of its cards."""
    if section not in SECTIONS:
        raise KeyError(f"unknown Settings section: {section}")
    if card is None:
        return f"/settings/{section}"
    if card not in CARDS.get(section, ()):
        raise KeyError(f"unknown Settings card: {section}/{card}")
    return f"/settings/{section}?card={card}"
