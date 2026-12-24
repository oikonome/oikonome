"""One builder for every mail a person receives.

A sender describes its message — a heading, sentences, at most one thing
to press, a line for the person who did not ask — and this module writes
both bodies from that one description, so the text part and the designed
part cannot drift apart:

    plain, html = render(Message(...), face)

`face` comes from `mailstyle`. `html` is None exactly when the face is
"plain"; such a message is sent as text alone (`report.send`).

The designed body, the same for every transactional mail: the brand
header, the heading, the sentences, the button ALONE on a line of its own,
any sentences after it, the "not you" box, one footer line. The button's
address is not written out beneath it and no sentence apologises for the
button: the address travels in the text part of the same message, which is
what a reader whose client shows no button is looking at.

Callers pass TEXT. Everything is escaped here, and the only emphasis is
the closed markup below (`bold`, `link`, `Bullets`), never a tag. Styles
are inline only — no <style> block and no document head — because mail
clients drop both.

Rules about links, enforced by the callers that mint them and stated once
here:

* a link carrying a one-time token is mailed only under a pinned
  OIKONOME_BASE_URL, never an origin read from a request;
* a link to a page (no token) in recurring or notice mail uses
  `report.mailable_base()`;
* with no usable base the mail still goes, with the instruction in words.

This module also owns the mail's wrapper. A footer or a per-recipient
section is placed inside it through `place_inside`/`add_footer`, so no
other module needs to know what the wrapper's markup looks like.
"""

from __future__ import annotations

import html as _html
import re
import os
import pathlib
from dataclasses import dataclass, field, replace
from typing import Sequence

from .mailstyle import DARK, LIGHT, PLAIN


# ---- palettes ---------------------------------------------------------------

@dataclass(frozen=True)
class Palette:
    """Every colour a mail may wear, by role. One object per designed
    face drives the transactional mail built here, the scheduled reports
    (their stylesheet, their templates' variables, the closing sections)
    and the chart images, so a face is changed in one place."""
    bg: str
    ink: str
    mut: str
    line: str
    card: str
    blue: str
    # the fill under a white button label
    btn: str = "#1f66a8"
    btn_ink: str = "#ffffff"
    # ---- the reports' roles (no default: each face states its own) ----
    # a bar's empty track, a chip's fill
    hover: str = field(kw_only=True)
    green: str = field(kw_only=True)
    amber: str = field(kw_only=True)
    red: str = field(kw_only=True)
    # the amber notice's text
    note_ink: str = field(kw_only=True)
    # the budget bars' quiet segments, as solid colours: what is left of
    # a budget (green at .22 over the card) and a row with no budget
    # (amber at .45 over the card). Mail clients cannot do opacity on a
    # table cell, so the blend is written out.
    map_left: str = field(kw_only=True)
    map_unbudgeted: str = field(kw_only=True)
    # spending past a budget: the darker stripe of the web's overflow
    # segment, which the web draws the same in both themes
    map_over: str = "#8f382f"


# Dark is the colours the scheduled reports have always worn; light is the
# web app's light theme (webapp/src/index.css, `data-theme=light`), role
# for role. The two blended segments have no variable on the web (it sets
# an opacity); light's are the same blends over the light card.
PALETTES = {
    DARK: Palette(bg="#0f141a", ink="#dbe3ea", mut="#8b98a3",
                  line="#2a323d", card="#1a212b", blue="#4f9bd6",
                  hover="#232c38", green="#5cb56b", amber="#f0b429",
                  red="#e0695d", note_ink="#e6c874",
                  map_left="#294239", map_unbudgeted="#77632a"),
    LIGHT: Palette(bg="#f2f5f7", ink="#1f2933", mut="#5b6875",
                   line="#d8dfe6", card="#ffffff", blue="#246eb1",
                   hover="#e7edf2", green="#287a3c", amber="#89640b",
                   red="#b64438", note_ink="#89640b",
                   map_left="#d0e2d4", map_unbudgeted="#cab991"),
}


def palette(face: str) -> Palette:
    """The palette of a designed face; anything else reads as dark."""
    return PALETTES.get(face, PALETTES[DARK])


# ---- the closed markup ------------------------------------------------------

@dataclass(frozen=True)
class Bold:
    text: str


@dataclass(frozen=True)
class Link:
    label: str
    url: str


@dataclass(frozen=True)
class Bullets:
    """A bullet list; each item is text or a run of inline parts."""
    items: Sequence


def bold(text) -> Bold:
    return Bold(str(text))


def link(label, url) -> Link:
    """A link inside a sentence. The text part renders `label: url`."""
    return Link(str(label), str(url))


@dataclass(frozen=True)
class Message:
    """What one mail says. A paragraph is text, or a list/tuple of inline
    parts (text, `bold(...)`, `link(...)`), or a `Bullets`."""
    heading: str
    paragraphs: Sequence = ()
    # (label, url): the one thing to press
    action: tuple[str, str] | None = None
    after: Sequence = ()
    not_you: str = ""
    # Household mail (the alert mails on the recipient list) is closed by
    # the per-address unsubscribe footer, which is then its only footer.
    household: bool = False


def _web_url(url) -> str:
    """The address when it is one a mail may link, else "". Only http(s):
    nothing a caller passes can become a script or data link."""
    u = str(url or "").strip()
    return u if u.lower().startswith(("https://", "http://")) else ""


def _inline_parts(block) -> list:
    if isinstance(block, (list, tuple)):
        return list(block)
    return [block]


# A run of blanks holding a line break. It is read only from the run's
# first blank and only up to its first break: tried from every blank, a
# long run with no break takes quadratic time, and the worker writing the
# mail is every household's.
_BREAK = r"\r\n\u2028\u2029\x0b\x0c\x1c-\x1e\x85"
_LINE_BREAKS = re.compile(rf"(?<!\s)[^\S{_BREAK}]*[{_BREAK}]\s*")
# far past any line a mail writes; a restored name or note can be megabytes
LINE_MAX = 10_000


def one_line(text) -> str:
    """A caller's value on one line. In the text body a line of its own
    reads as structure — "Open Accounts:" then an address — so a name
    carrying line breaks could dress itself as the mail's link. Every
    text body goes through here, and so does the subject, since a header
    refuses a line break outright (it breaks where str.splitlines does).
    A text past LINE_MAX is cut there."""
    text = str(text)
    if len(text) > LINE_MAX:
        text = text[:LINE_MAX - 1] + "…"
    return _LINE_BREAKS.sub(" ", text)


def text_lines(lines) -> str:
    """A text body written line by line: each stays the one line its
    writer made it, whatever names it quotes."""
    return "\n".join(one_line(ln) for ln in lines)


def _inline_plain(block) -> str:
    out = []
    for part in _inline_parts(block):
        if isinstance(part, Bold):
            out.append(one_line(part.text))
        elif isinstance(part, Link):
            u = _web_url(part.url)
            label = one_line(part.label)
            out.append(f"{label}: {u}" if u else label)
        else:
            out.append(one_line(part))
    return "".join(out)


def _inline_html(block, pal: Palette) -> str:
    e = _html.escape
    out = []
    for part in _inline_parts(block):
        if isinstance(part, Bold):
            out.append(f"<b>{e(part.text)}</b>")
        elif isinstance(part, Link):
            u = _web_url(part.url)
            out.append(
                f'<a href="{e(u, quote=True)}" style="color:{pal.blue};'
                f'text-decoration:underline;">{e(part.label)}</a>'
                if u else e(part.label))
        else:
            out.append(e(str(part)))
    return "".join(out)


def _blocks_plain(blocks) -> list[str]:
    out = []
    for b in blocks or ():
        if isinstance(b, Bullets):
            out.append("\n".join(f"  • {_inline_plain(i)}" for i in b.items))
        else:
            out.append(_inline_plain(b))
    return [x for x in out if x]


def _blocks_html(blocks, pal: Palette) -> str:
    out = []
    for b in blocks or ():
        if isinstance(b, Bullets):
            items = "".join(
                f'<li style="margin:0 0 4px;">{_inline_html(i, pal)}</li>'
                for i in b.items)
            out.append('<ul style="margin:0 0 14px;padding-left:20px;">'
                       f'{items}</ul>')
        else:
            inner = _inline_html(b, pal)
            if inner:
                out.append(f'<p style="margin:0 0 14px;">{inner}</p>')
    return "".join(out)


# ---- the wrapper ------------------------------------------------------------

# Where the wrapper's content ends. Written by `shell`, read back by
# `place_inside` and `face_of`: the one fact about the wrapper's markup
# anything needs, kept in this module.
_END = "<!--mail-end:{face}-->"
_CLOSE = "</div></div>"

_MARK: bytes | None = None


def _mark_png() -> bytes:
    global _MARK
    if _MARK is None:
        _MARK = (pathlib.Path(__file__).parent.parent / "web" / "static"
                 / "logo-mark3.png").read_bytes()
    return _MARK


def _data_uri(png: bytes) -> str:
    import base64
    return "data:image/png;base64," + base64.b64encode(png).decode()


def brand_header(face: str = DARK) -> str:
    """The clickable brand header: the mark and the wordmark, linking to
    this instance's app.

    The mark is static/logo-mark3.png — a straight 2x render of the
    canonical webapp/public/icon.svg (re-render only from it, never by
    hand) — carried INSIDE the message as an inline image part (a data:
    URI here, turned into a cid: part by report.send). Some clients also
    list such a part among the attachments; that is accepted, because a
    remote image is never the alternative: a fetch on open is an
    open-tracking pixel, and it breaks for a self-host behind the
    recipient's image proxy.

    The link follows the rule for recurring mail: `report.mailable_base()`
    only, never a request-derived origin. Without one the header is simply
    not a link."""
    from ..web.report import mailable_base
    pal = palette(face)
    base = mailable_base()
    word = (f'<span style="color:{pal.blue};font-size:17px;font-weight:700;'
            'letter-spacing:.3px;vertical-align:middle;">Oikonome</span>')
    # alt="" — the wordmark beside it already says the name
    mark = (f'<img src="{_data_uri(_mark_png())}" alt="" width="28" '
            'height="28" '
            'style="vertical-align:middle;margin-right:9px;border:0;">')
    if not base:
        return f'<div style="margin:0 0 14px;">{mark}{word}</div>'
    return (f'<a href="{base}/app/" '
            'style="text-decoration:none;display:inline-block;margin:0 0 14px;">'
            f'{mark}{word}</a>')


def shell(heading: str, inner_html: str, face: str = DARK) -> str:
    """The one mail wrapper: the brand header, the heading, then
    `inner_html` as given (already-built markup — the reports hand in
    their rendered body). `heading` is text and is escaped."""
    face = face if face in PALETTES else DARK
    pal = palette(face)
    return (
        f'<div style="background:{pal.bg};padding:8px;">'
        '<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        f'max-width:680px;margin:0 auto;padding:16px;color:{pal.ink};'
        f'background:{pal.bg};'
        'border-radius:12px;font-size:15px;line-height:1.5;">'
        f'{brand_header(face)}'
        f'<h2 style="font-size:18px;margin:0 0 12px;">{_html.escape(heading)}</h2>'
        f'{inner_html}{_END.format(face=face)}{_CLOSE}')


def face_of(html: str | None) -> str:
    """The designed face a wrapped body was built in; "dark" for anything
    this module did not wrap."""
    if html:
        for face in PALETTES:
            if _END.format(face=face) in html:
                return face
    return DARK


def place_inside(html: str | None, fragment: str) -> str | None:
    """`html` with `fragment` (markup) as the last thing inside the
    wrapper, where it inherits the mail's background. A body this module
    did not wrap gets it appended. No HTML part (a text-only copy) stays
    none."""
    if html is None:
        return None
    if not fragment:
        return html
    face = face_of(html)
    end = _END.format(face=face)
    at = html.rfind(end)
    if at < 0:
        return html + fragment
    return html[:at] + fragment + html[at:]


def footnote(parts, face: str) -> str:
    """A footer line's markup in the face's quiet colour. `parts` is
    inline markup (text, `bold`, `link`); a link wears the same colour as
    the sentence around it."""
    pal = palette(face)
    quiet = replace(pal, blue=pal.mut)
    return ('<p style="margin:18px 0 0;font-size:12px;line-height:1.5;'
            f'color:{pal.mut}">{_inline_html(parts, quiet)}</p>')


def add_footer(html: str | None, parts) -> str | None:
    """Close a wrapped body with a footer line, in that body's own face.
    None stays None."""
    if html is None:
        return None
    return place_inside(html, footnote(parts, face_of(html)))


def support_address() -> str:
    return (os.environ.get("OIKONOME_SUPPORT_EMAIL") or "").strip()


def _own_footer() -> list[str]:
    """Transactional mail's footer, as lines of text."""
    lines = ["Sent by Oikonome."]
    s = support_address()
    if s:
        lines.append(f"Questions: {s}")
    return lines


# ---- render -----------------------------------------------------------------

def render_plain(m: Message) -> str:
    """The text body: the whole message for a plain-text address, and the
    text part of every designed one."""
    parts = [str(m.heading).strip()]
    parts += _blocks_plain(m.paragraphs)
    if m.action:
        label, url = m.action
        # the address on a line of its own, where a mail client makes it
        # pressable and nothing around it can be mistaken for part of it
        parts.append(f"{str(label).rstrip(':')}:\n\n{url}")
    parts += _blocks_plain(m.after)
    if m.not_you:
        parts.append(str(m.not_you))
    out = "\n\n".join(p for p in parts if p)
    if not m.household:
        out += "\n\n--\n" + "\n".join(_own_footer())
    return out + "\n"


def render_html(m: Message, face: str) -> str:
    e = _html.escape
    pal = palette(face)
    body = [_blocks_html(m.paragraphs, pal)]
    if m.action:
        label, url = m.action
        u = _web_url(url)
        if u:
            body.append(
                f'<p style="margin:22px 0;"><a href="{e(u, quote=True)}" '
                'style="display:inline-block;padding:12px 22px;'
                f'border-radius:8px;background:{pal.btn};color:{pal.btn_ink};'
                'font-weight:700;text-decoration:none;">'
                f'{e(str(label))}</a></p>')
    body.append(_blocks_html(m.after, pal))
    if m.not_you:
        body.append(
            f'<div style="margin:18px 0 0;padding:12px 14px;'
            f'border:1px solid {pal.line};border-radius:8px;'
            f'background:{pal.card};color:{pal.mut};font-size:13px;">'
            f'{e(str(m.not_you))}</div>')
    if not m.household:
        body.append(footnote(" ".join(_own_footer()), face))
    return shell(str(m.heading), "".join(body), face)


def render(m: Message, face: str) -> tuple[str, str | None]:
    """`(plain, html)`; `html` is None exactly when `face` is "plain"."""
    plain = render_plain(m)
    if face == PLAIN:
        return plain, None
    return plain, render_html(m, face if face in PALETTES else DARK)
