"""Proactive email when a linked institution's connection breaks — or
recovers. Called from the worker's sync sweep with the item-status
transitions that run observed.

Dedup: only healthy<->link-issue TRANSITIONS alert, so a steady-state
outage (old == new == error:...) fires exactly once — not every hour — and
a later recovery, or a fresh break after a recovery, re-triggers. The
"old" side of the edge is what was last ANNOUNCED for the item (a job_runs
row per item, `announced_edges` / `stamp_announced`), not the status the
sweep read when its pass began: every door that pulls a bank writes that
status itself — a bank-webhook pull, a one-bank refresh — so whichever of
them meets a break first would otherwise leave the sweep reading the
error as the old status, finding no edge, and never telling anyone.

Recipients are per-tenant (the same resolution as the daily email),
delivery goes through web/report.send_each, and the re-link button points
at the Accounts page under a base URL that is safe in recurring mail (no
button, and the instruction in words, when there is none). Only a Plaid row
there can be fixed in place; an MX, SimpleFIN or Coinbase connection is
told, in words, the way back it does have (way_back).
"""

from __future__ import annotations


def _accounts_url() -> str:
    """Empty when the base URL is not safe to hyperlink in recurring mail —
    a LAN/IP base as an email's only link gets the message silently spam-
    filtered by the big providers, and this alert rides the same relay to
    the same inboxes. The callers drop the CTA and say where to click
    instead."""
    from ..web.report import mailable_base
    base = mailable_base()
    return f"{base}/app/accounts" if base else ""


# A sign-in or key the provider refused: MX's whole-key refusal, Plaid's
# code, and the LoginRequired the SimpleFIN and Coinbase pulls raise.
_LOGIN_REFUSED = ("login_required", "error:ITEM_LOGIN_REQUIRED",
                  "error:LoginRequired")
# An MX bank MX no longer gets data from (sync/mx.py CONNECTION_LOST).
_LOST = "error:ConnectionLost"


def _is_link_issue(status: str | None) -> bool:
    """True for statuses that need the user to re-authenticate / re-link, as
    opposed to transient blips that self-heal on the next sync (network
    errors, RATE_LIMIT_EXCEEDED, API_ERROR, INSTITUTION_NOT_RESPONDING /
    INSTITUTION_DOWN — alerting on those would send a break+recover email
    pair per blip)."""
    if not status or status == "ok":
        return False
    return (status in _LOGIN_REFUSED
            or status == _LOST
            or status.startswith("error:ITEM")
            or status.startswith("error:PENDING"))


def _describe(status: str, aggregator: str | None = None) -> str:
    if status == _LOST:
        return "MX no longer gets data from this bank"
    if status in _LOGIN_REFUSED:
        if aggregator == "mx" and status == "login_required":
            return "MX refused the saved API key"
        if aggregator == "simplefin":
            return "SimpleFIN refused the saved access token"
        if aggregator == "coinbase":
            return "Coinbase refused the saved API key"
        return "login expired — needs re-authentication"
    if status == "error:ITEM_NOT_SUPPORTED":
        return ("account not currently supported (often an institution "
                "migration or outage) — may need re-linking via the new provider")
    if status.startswith("error:PENDING"):
        return "consent expiring soon — re-authenticate to keep it live"
    if status.startswith("error:INSTITUTION"):
        return "institution-side connection issue (usually clears on its own)"
    if status.startswith("error:"):
        return "connection error (" + status.split("error:", 1)[1] + ")"
    return status


# where the MX and SimpleFIN doors are, on the web and on the phone alike
SOURCES = "Settings → Advanced → Data sources & keys"


def way_back(status: str, aggregator: str | None) -> str:
    """What the owner can really do about a broken connection. Only a Plaid
    connection has a fix button on its row; the Accounts pages show these
    words on every other one (web/pages._repair_text)."""
    if aggregator == "mx":
        if status == "login_required":
            return ("Save a working MX client_id and API key under "
                    f"{SOURCES} → MX.")
        again = (f"Open MX Connect under {SOURCES} → MX, choose the bank "
                 "and sign in again, then press Sync now.")
        if status == _LOST:
            again += (" If MX no longer offers the bank, bring its new "
                      "activity in from files; the history you have stays.")
        return again
    if aggregator in ("simplefin", "simplefin-org"):
        return ("Create a new setup token at bridge.simplefin.org and paste "
                f"it under {SOURCES} → SimpleFIN.")
    if aggregator == "coinbase":
        return ("Create a new API key at Coinbase and link it again under "
                "the same label through the API "
                "(POST /api/accounts/coinbase/link); no screen does this.")
    return "Re-link it on the Accounts page (Bank connections → fix)."


# job_runs key prefix of the per-item announced state: note = "issue" when
# a break was last announced, "ok" when a healthy state (or a recovery) was
_ANNOUNCED = "link-alert:"
# the same per-item state for the connection.changed webhook, kept apart
# from the mail's: the webhook does not go through the mail relay, so an
# edge held back for a mail retry must not be posted to the receiver again
# on every retry pass, and the receiver must still hear the edge the moment
# it is seen rather than when the relay comes back
HOOK_ANNOUNCED = "link-hook:"


def _health(status: str | None) -> str | None:
    """"issue" / "ok" for the two states an announcement is about; None for
    a transient blip, which announces nothing and changes nothing."""
    if _is_link_issue(status):
        return "issue"
    return "ok" if status == "ok" else None


def announced_edges(conn, transitions: list[dict],
                    prefix: str = _ANNOUNCED) -> list[dict]:
    """`transitions` with each item's `old` replaced by what was last
    announced for it, where that is known. An item never announced (a
    fresh link, or the first sweep after this memory existed) keeps the
    status the pass read, which is the best evidence there is. `prefix`
    picks whose announcements: the mail's, or the webhook's."""
    ids = [t["id"] for t in transitions if t.get("id")]
    if not ids:
        return transitions
    state = {r["job"][len(prefix):]: r["note"] for r in conn.execute(
        "SELECT job, note FROM job_runs WHERE job = ANY(%s)",
        ([prefix + i for i in ids],)).fetchall()}
    out = []
    for t in transitions:
        s = state.get(t.get("id"))
        if s == "issue":
            t = dict(t, old=t["old"] if _is_link_issue(t["old"])
                     else "login_required")
        elif s == "ok":
            t = dict(t, old="ok")
        out.append(t)
    return out


def stamp_announced(conn, transitions: list[dict],
                    prefix: str = _ANNOUNCED) -> None:
    """Record, per item, the state this sweep has now announced (or found
    nothing to announce about). Written only when it changes."""
    for t in transitions:
        h = _health(t.get("new"))
        if not t.get("id") or h is None:
            continue
        conn.execute(
            """INSERT INTO job_runs (job, ran_at, note)
               VALUES (%s, now(), %s)
               ON CONFLICT (tenant_id, job) DO UPDATE
               SET ran_at = now(), note = EXCLUDED.note
               WHERE job_runs.note IS DISTINCT FROM EXCLUDED.note""",
            (prefix + t["id"], h))


# job_runs row that bounds the retry of a link alert whose mail every
# recipient refused: ran_at = the first refusal, note = how many sweeps
# have failed it. A relay that stays broken (a wrong password on a
# self-host) must not hold the edge, and the push waiting on it, forever.
_MAIL_RETRY = "link-alert-mail-retry"
MAIL_RETRY_SWEEPS = 6
MAIL_RETRY_HOURS = 24


def mail_retry_exhausted(conn) -> bool:
    """Record one more refused send of the pending link alert and say
    whether to stop retrying: True once the mail has failed on
    MAIL_RETRY_SWEEPS sweeps or for MAIL_RETRY_HOURS since the first
    refusal. The caller then announces the edge without the mail."""
    row = conn.execute(
        """INSERT INTO job_runs (job, ran_at, note) VALUES (%s, now(), '1')
           ON CONFLICT (tenant_id, job) DO UPDATE
           SET note = ((COALESCE(NULLIF(job_runs.note, ''), '0'))::int + 1)::text
           RETURNING note, ran_at <= now() - make_interval(hours => %s) AS old""",
        (_MAIL_RETRY, MAIL_RETRY_HOURS)).fetchone()
    try:
        n = int(row["note"])
    except (TypeError, ValueError):
        n = MAIL_RETRY_SWEEPS
    if n >= MAIL_RETRY_SWEEPS or row["old"]:
        clear_mail_retry(conn)
        return True
    return False


def clear_mail_retry(conn) -> None:
    """The pending alert went out (or there is none): start counting
    afresh at the next refusal."""
    conn.execute("DELETE FROM job_runs WHERE job=%s", (_MAIL_RETRY,))


def _transitions_split(transitions: list[dict]):
    broke = [t for t in transitions
             if _is_link_issue(t.get("new")) and not _is_link_issue(t.get("old"))]
    fixed = [t for t in transitions
             if t.get("new") == "ok" and _is_link_issue(t.get("old"))]
    return broke, fixed


def build_alert(transitions: list[dict], face: str = "dark"
                ) -> tuple[str, str, str | None] | None:
    """(subject, plain, html) for the newly-broken / newly-recovered
    connections in `transitions`, or None when nothing is worth an email.
    Each transition is {name, old, new, aggregator?}; one that names no
    aggregator is a Plaid bank. `face` is the sending household's designed
    face."""
    from ..notify import mailkit
    broke, fixed = _transitions_split(transitions)
    if not broke and not fixed:
        return None
    accounts_url = _accounts_url()

    if broke:
        names = ", ".join(t["name"] for t in broke)
        subject = (f"⚠️ Oikonome: {names} "
                   + ("connections need attention" if len(broke) > 1
                      else "connection needs attention"))
        heading = ("Bank connections need attention" if len(broke) > 1
                   else "A bank connection needs attention")
    else:
        names = ", ".join(t["name"] for t in fixed)
        subject = f"✅ Oikonome: {names} reconnected"
        heading = "Bank connection reconnected"

    body: list = []
    if broke:
        body.append("A linked account's connection needs attention:")
        body.append(mailkit.Bullets(
            [[mailkit.bold(t["name"]), " — ", _describe(
                t["new"], t.get("aggregator"))]
             for t in broke]))
        ways: dict[str, list[str]] = {}
        for t in broke:
            ways.setdefault(way_back(t["new"], t.get("aggregator")),
                            []).append(t["name"])
        # one way back for all of them needs no names
        body += (list(ways) if len(ways) == 1 else
                 [f"{', '.join(names)}: {way}"
                  for way, names in ways.items()])
    if fixed:
        body.append("Back online:")
        body.append(mailkit.Bullets([t["name"] for t in fixed]))
    plain, html_body = mailkit.render(mailkit.Message(
        heading=heading, paragraphs=body,
        # the one thing to do is re-link, so that is the one button; a
        # mail that only reports a recovery asks for nothing, and one about
        # connections the Accounts page cannot fix does not send anyone there
        action=(("Open Accounts", accounts_url)
                if accounts_url and any(
                    t.get("aggregator") in (None, "plaid") for t in broke)
                else None),
        household=True), face)
    return subject, plain, html_body


def notify(transitions: list[dict], recipients: list[str],
           smtp: dict | None = None,
           unsubscribe: str | None = None,
           cfg: dict | None = None) -> dict | None:
    """Build and send the alert. Returns a small summary (or None if nothing
    was sent). Callers wrap in try/except — a mail failure must never break
    the sync sweep. `cfg` is the household's settings, already loaded by
    the caller: its theme picks the face, and an address that asked for
    plain-text mail gets the text alone."""
    from ..notify import mailstyle
    built = build_alert(transitions, mailstyle.theme_face(cfg or {}))
    if not built or not recipients:
        return None
    subject, plain, html_body = built
    from ..web import report
    results = report.send_each(subject, plain, html_body, recipients,
                               smtp=smtp, unsubscribe=unsubscribe, cfg=cfg)
    broke, fixed = _transitions_split(transitions)
    # `delivered` False = every recipient's send failed on a relay that is
    # configured: the caller must not record these edges as announced, or
    # the outage that refused the mail loses the alert for good. No relay
    # at all is a setting, not a failure — retrying it would never end.
    no_relay = isinstance(smtp, dict) and smtp.get("configured") is False
    return {"broke": [t["name"] for t in broke],
            "fixed": [t["name"] for t in fixed],
            "delivered": no_relay or any(r.get("ok") for r in results or [])}
