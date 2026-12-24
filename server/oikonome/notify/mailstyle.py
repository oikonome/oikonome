"""Which face a message wears: dark, light, or plain text.

One place decides it, so no sender carries its own rule and the two
clients decide nothing:

* the household's theme picks between the two designed faces, and only an
  explicit Light gives light mail. Dark, Auto and no stored theme all give
  dark: a mail client cannot be asked what the device prefers, and nobody's
  mail changes unless they chose Light;
* plain text is each address's own choice (`email_prefs`), and it outranks
  the theme for that address only.

Both functions are total. Every sender calls them on its way to a mail
that must go out whatever else is wrong, so a missing or unreadable
config, or anything unexpected inside it, answers "dark" and never raises.
"""

from __future__ import annotations

DARK, LIGHT, PLAIN = "dark", "light", "plain"
FACES = (DARK, LIGHT, PLAIN)


def theme_face(cfg) -> str:
    """The designed face for a household: "light" only when its stored
    theme is exactly that, otherwise "dark"."""
    try:
        return LIGHT if cfg.get("theme") == LIGHT else DARK
    except Exception:                                    # noqa: BLE001
        return DARK


def face_for(cfg, address) -> str:
    """The face of one copy: "plain" when this address asked for text-only
    mail, otherwise the household's designed face."""
    try:
        from . import email_prefs
        if email_prefs.wants_plain(cfg, address):
            return PLAIN
    except Exception:                                    # noqa: BLE001
        pass
    return theme_face(cfg)


def stored_cfg(conn) -> dict:
    """The household's settings exactly as stored, read on a tenant
    connection the caller already holds, or {} when they cannot be read.

    Never raises and never leaves the caller's transaction broken: the
    read runs in its own savepoint, because the caller is on its way to a
    mail that must go out in the default face whatever happens here. Not
    the budget loader: that seeds a first-run budget from a scan of the
    ledger and may write it, which a mail on its way out must not do."""
    try:
        with conn.transaction():
            row = conn.execute(
                "SELECT config FROM tenant_settings").fetchone()
        cfg = row["config"] if row else None
        return cfg if isinstance(cfg, dict) else {}
    except Exception:                                # noqa: BLE001
        return {}
