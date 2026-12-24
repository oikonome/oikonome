"""The one mail that outlives an account: the receipt that its erasure
happened, sent to the address that asked for it. Plain, best-effort, and
never raised — the erasure has already committed.

Also the sentence every mail about deletion carries (the person can take
everything with them, any time), and the sender the other notice mails
share.
"""
from __future__ import annotations

import logging

from ..settings_sections import settings_link

log = logging.getLogger("oikonome.notify")


def export_line(url: str) -> tuple[str, str]:
    """Points at Settings → Banks & data, where the export lives."""
    ex = (url.replace(settings_link("billing"), settings_link("banks", "export"))
          if url else "")
    plain = ("Everything you have in Oikonome — accounts, transactions, "
             "bills, budgets, notes — can be downloaded any time as a "
             "standard-format archive from Settings → Banks & data → Download all my data"
             + (f" ({ex})" if ex else "") + ", before or after this date.")
    html = ("Everything you have in Oikonome — accounts, transactions, "
            "bills, budgets, notes — can be downloaded any time as a "
            "standard-format archive from "
            + (f'<a href="{ex}">Settings → Banks & data → Download all my data</a>' if ex else
               "Settings → Banks & data → Download all my data") + ", before or after this date.")
    return plain, html


def export_parts(url: str) -> list:
    """The same sentence as `export_line`, as the mail kit's inline
    markup (the kit escapes it and writes both bodies)."""
    from . import mailkit
    ex = (url.replace(settings_link("billing"), settings_link("banks", "export"))
          if url else "")
    where = (mailkit.link("Settings → Banks & data → Download all my data", ex) if ex else
             "Settings → Banks & data → Download all my data")
    return ["Everything you have in Oikonome — accounts, transactions, "
            "bills, budgets, notes — can be downloaded any time as a "
            "standard-format archive from ", where,
            ", before or after this date."]


def send(email: str, subject: str, plain: str, html: str | None,
         *, kind: str = "notice") -> bool:
    """Best-effort send over the instance's mail; True when it went out.
    `html` None sends the text alone."""
    from ..web import report as _report
    if not email:
        return False
    smtp = _report._env_smtp()
    if not smtp["configured"]:
        log.info("%s mail to %s not sent: mail is not configured", kind, email)
        return False
    try:
        _report.send(subject, plain, html, [email], smtp=smtp, bcc=False)
        return True
    except Exception:                    # noqa: BLE001 — never raise here
        log.exception("%s mail to %s failed", kind, email)
        return False


def account_deleted(email: str, *, extra_plain: str = "",
                    extra_html: str = "", face: str = "dark") -> bool:
    """The erasure receipt. `extra_plain` is anything the erasure could
    not undo on the person's behalf, supplied by whoever knows, as text:
    each blank-line-separated block becomes a paragraph of the mail in
    both bodies. `extra_html` is accepted for callers that still build
    one and is not used — the mail kit writes the HTML from the text.

    `face` is decided by the caller BEFORE the erasure, while the
    household's settings still exist; nothing can be read afterwards.
    Never raises."""
    try:
        from . import mailkit
        extra = [b.strip() for b in str(extra_plain or "").split("\n\n")
                 if b.strip()]
        plain, html = mailkit.render(mailkit.Message(
            heading="Your account has been deleted",
            paragraphs=["Your Oikonome account and everything in it have "
                        "been deleted."] + extra), face)
    except Exception:                    # noqa: BLE001 — never raise here
        log.exception("account-deleted mail to %s could not be built", email)
        return False
    return send(email, "Your Oikonome account has been deleted",
                plain, html, kind="account-deleted")
