"""Does the mail we send actually arrive?

Without this module the answer is "nobody knows". A typo'd domain hard-
bounces, the provider suppresses the address, and every later send is
refused before it leaves — with the only trace a log line in a worker
nobody reads. The person whose money the email is about sees nothing at
all.

What this does, in one sentence: **remember which addresses are failing, so
the app can stop mailing a wall and say so where the owner will see it.**

Three ways a failure gets in here, because no single one sees everything:

  * **The provider webhook** (`web/postmark_webhook.py`) — the authoritative
    signal, and the only one that knows a bounce happened *after* the relay
    accepted the message. Carries the provider's bounce id, which is what
    reactivation needs later.
  * **The send path** (`report.send_each`) — catches what the webhook cannot:
    a send REFUSED at submission time. Once an address is on the provider's
    suppression list this is the only signal left, which is the shape a
    typo'd address takes from its second day onward.
  * **Nothing else.** In particular an open/read is NOT evidence either way —
    a mailbox provider's image proxy prefetches pixels seconds after
    delivery, so an "open" says nothing about a human.

State lives while something is wrong and is DELETED when it is fixed, so
"is this address broken" is one indexed lookup and there is no half-cleared
state. WRITES run on the admin connection and reads on the pooled app one
(migration 073 grants exactly that): a row here pauses an address's mail, so
forging one must stay out of reach of injected app-role SQL, while reading
one exposes nothing that `users` does not already.

Never raises into a caller. A delivery-state failure must not be able to stop
an email from being attempted, or break a webhook, or fail a signup — being
unsure whether mail arrives is strictly better than not sending it.
"""

from __future__ import annotations

import logging
import os
import re
import smtplib
import threading

from ..db import tenancy

log = logging.getLogger("oikonome.delivery")

# Provider verdicts that mean THIS ADDRESS IS NOT REACHABLE and re-sending
# will not help. Deliberately narrow: a transient failure (mailbox full,
# greylisting, a relay hiccup) must never pause someone's mail, because the
# cost of a wrong pause is silence — exactly the failure being fixed.
HARD_TYPES = frozenset({
    "HardBounce",           # unknown user / domain — the typo case
    "BadEmailAddress",      # provider rejected the address as malformed
    "SpamNotification",     # recipient hit "this is spam"
    "SpamComplaint",
    "ManuallyDeactivated",  # an operator killed it at the provider
    "Blocked",
})
# Of those, the verdicts that are a decision rather than an observation: an
# operator deactivated the address at the provider, or the provider blocked
# it. The app recorded the bounce but did not make the call, so nothing a
# household can press may lift it upstream; only the operator can, at the
# provider.
PROVIDER_DECISIONS = frozenset({"ManuallyDeactivated", "Blocked"})
# Deliberately NOT here: Unsubscribe / SubscriptionChange. Oikonome sends no
# broadcast or marketing mail, so those cannot arrive on this stream — and if
# that ever changes they need a state of their own, because telling someone
# who chose to unsubscribe that "your email isn't arriving" is both wrong and
# a nudge to undo a decision they made on purpose.

# Postmark's "you tried to send to an inactive recipient" — API error 406 on
# the SMTP submission. This is what a suppressed address looks like from the
# send side, and matching it is how the send path learns anything at all. The
# word "inactive" alone is not it: a relay says that of our own account too.
_INACTIVE_RE = re.compile(
    r"^406 |marked as inactive|inactive (address|recipient)"
    r"|error\s*code:?\W*406", re.I)
_LISTED_RE = re.compile(r"^406 |error\s*code:?\W*406", re.I)
# A PERMANENT refusal of THIS ADDRESS at submission.
#
# Tight on purpose. A false positive here pauses someone's mail, which is the
# exact silence this whole feature exists to end — so the cost of matching too
# eagerly is worse than the cost of missing one bounce and catching it on the
# next send. And a refusal that is about the relay (a rejected login, a From
# the relay will not send for, a policy, a quota) comes back for every
# address at once: read as a dead mailbox it would silence every household on
# the instance, and stay after the relay is repaired, because the hold itself
# stops the send that would clear it.
#
# So two things must both hold. The refusal came at a stage where the relay
# was judging the recipient (_recipient_refusal), and its words name the
# recipient: an enhanced status about the address or its mailbox, or, from a
# relay that sends none, one of the unambiguous phrases. A relay also gives
# its own troubles at the recipient stage ("5.7.1 Relay access denied",
# "5.7.1 Sender address rejected"), which is why the stage is not enough.
#
# The status counts only where a reply puts it, at the start of a line: a
# client address quoted further on ("[5.1.80.12] blocked") is no status.
_ENHANCED_RE = re.compile(
    r"^\s*(?:[245]\d\d[ -])?([245]\.\d{1,3}\.\d{1,3})(?![\d.])", re.M)
# The statuses that say the address or its mailbox is not there, from RFC 3463
# and the providers' own lists. Not 5.1.0 (Microsoft: "Sender denied"), 5.1.7,
# 5.1.8, 5.1.20 and 5.1.90 (the sender's), 5.2.0 (Microsoft's submission
# errors: a From it will not send as, a quota, outbound spam), 5.2.2 (full,
# or again a quota), 5.2.3 (this message is too large), nor anything of 5.3
# (the system), 5.6 (the content) or 5.7 (policy).
_DEAD_STATUSES = frozenset({"5.1.1", "5.1.2", "5.1.3", "5.1.6", "5.1.10",
                            "5.1.241", "5.2.1", "5.4.1", "5.4.4"})
# Statuses too general to say either way, so the words decide, as they do
# for a relay that sends no status. Outlook.com answers an unknown mailbox
# with 5.5.0.
_WORDS_DECIDE = frozenset({None, "5.0.0", "5.5.0"})
_NO_SUCH_RE = re.compile(
    r"unknown user|user unknown|no such (user|recipient|mailbox|address)"
    r"|no mailbox (here )?by that name|invalid recipient"
    r"|does not exist|recipient (address )?rejected"
    r"|mailbox (unavailable|not found)",
    re.I)
# The relay is complaining of who the mail is FROM, whatever else it quotes.
_SENDER_RE = re.compile(
    r"\bsender\b|mail from\b|from address|from domain|send ?as\b", re.I)
# Or of this server, its login, its standing or its pace. ("relay recipient
# table" is Postfix's name for a list of the recipients it knows.)
_US_RE = re.compile(
    r"\b(?:helo|ehlo|authenticat\w*|client|quota|limit|rate|suspended|spam"
    r"|blocked|policy|relay(?:ing)?(?! recipient))\b", re.I)
_ADDRESS_RE = re.compile(r"<[^<>\s]*>|[^\s<>:;,]+@[^\s<>:;,]+")
# Positive evidence the reply was TRANSIENT (4xx). Postfix's
# standard greylist/deferral text — "450 4.7.1 <addr>: Recipient address
# rejected: ..." — carries a phrase from the permanent set, so one greylist
# event would write a HardBounce row the hold then makes permanent by
# construction (clear() only runs on a successful send, which the hold
# itself prevents).
_TRANSIENT_RE = re.compile(r"\b4\.\d\.\d\b|\(\s*4\d\d\s*,", re.I)


def _recipient_refusal(error) -> tuple[int, str] | None:
    """(reply code, reply text) when the relay refused the message at a
    stage where it was judging who it is for, else None. That is the RCPT
    reply, or the reply to the message itself: a provider checks its
    suppression list there. A failed login, a refused sender, a TLS or
    connection fault never gets as far as an address."""
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        replies = list(error.recipients.values())
        if len(replies) != 1:
            return None          # one copy goes to one person; which was it
        code, text = replies[0]
    elif isinstance(error, smtplib.SMTPDataError):
        code, text = error.smtp_code, error.smtp_error
    else:
        return None
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return code, str(text)


def _names_a_dead_address(code: int, text: str) -> bool:
    # without the addresses: one may spell any of the words looked for
    text = _ADDRESS_RE.sub(" ", text)
    if (not 500 <= code <= 599 or _TRANSIENT_RE.search(text)
            or _SENDER_RE.search(text) or _US_RE.search(text)):
        return False
    found = _ENHANCED_RE.search(text)
    status = found.group(1) if found else None
    if status in _WORDS_DECIDE:
        return bool(_NO_SUCH_RE.search(text))
    return status in _DEAD_STATUSES


# The safety net under the reading above. Mailboxes die one at a time; a
# refusal that comes back word for word for one mailbox after another, with
# no accepted message between them, is about this server, whatever it says.
# At this many the marks it made are taken back and none are added until
# something is accepted or refused differently. Kept per process: a sweep
# sends from one, and losing it costs a repeat of the count.
SAME_REFUSAL_LIMIT = 3
_run_lock = threading.Lock()
_run_text: str | None = None
_run_seen: set[str] = set()
_run_marked: set[str] = set()


def _refusal_key(code: int, text: str) -> str:
    """The refusal without what differs from one message to the next: the
    addresses, and every word with a digit in it (queue ids, host names,
    times)."""
    words = _ADDRESS_RE.sub(" ", text).lower().split()
    status = _ENHANCED_RE.search(text)
    return " ".join([str(code), status.group(1) if status else "-",
                     *(w for w in words if not re.search(r"\d", w))])


def _about_us(email: str, key: str) -> tuple[bool, set[str]]:
    """Note one more refusal; (is this text about us, marks to take back)."""
    global _run_text
    with _run_lock:
        if key != _run_text:
            _run_text = key
            _run_seen.clear()
            _run_marked.clear()
        if len(_run_seen) < 1_000:
            _run_seen.add(email)
        if len(_run_seen) < SAME_REFUSAL_LIMIT:
            return False, set()
        undo = set(_run_marked)
        _run_marked.clear()
        return True, undo


def note_accepted() -> None:
    """The relay took a message: whatever it refused before was not us."""
    global _run_text
    with _run_lock:
        _run_text = None
        _run_seen.clear()
        _run_marked.clear()


def _take_back(emails: set[str]) -> None:
    """Remove the marks this process made for a refusal that turned out to
    be about us, unless the provider's webhook has confirmed one since."""
    if not emails:
        return
    try:
        conn = _write_conn()
        try:
            conn.execute("DELETE FROM email_delivery_state "
                         "WHERE email = ANY(%s) AND state = 'bouncing' "
                         "AND provider_id IS NULL", (sorted(emails),))
        finally:
            conn.close()
    except Exception:                              # noqa: BLE001
        log.exception("delivery: could not take back %d marks", len(emails))


def _norm(email: str) -> str:
    return (email or "").strip().lower()


def _write_conn():
    """Writes are admin-only: a row here PAUSES an address's mail, so an
    injected app-role INSERT would be a way to silence someone."""
    return tenancy.admin_connect()


def _read_conn():
    """Reads come off the POOLED app-role connection. `state_for` is on
    /api/me, which runs on every page load, and `admin_connect` opens a
    fresh unpooled connection per call — putting that on the hot path would
    trade a visibility fix for a connection-budget problem."""
    return tenancy.control_connect()


# ---- writes ---------------------------------------------------------------


def record_failure(email: str, *, state: str = "bouncing",
                   bounce_type: str | None = None, reason: str | None = None,
                   provider_id: str | None = None,
                   suppressed: bool = False) -> bool:
    """Remember that mail to this address failed; True when nothing was
    known against it before. Idempotent per address:
    a repeat bumps the count and the timestamp rather than piling up rows,
    and a later report that carries a provider_id or a suppression flag
    fills those in without losing the first sighting. A complaint stands
    whatever is reported after it: only the recipient can take it back."""
    e = _norm(email)
    if not e:
        return False
    fresh = False
    try:
        conn = _write_conn()
        try:
            row = conn.execute(
                """INSERT INTO email_delivery_state
                       (email, state, bounce_type, reason, provider_id,
                        suppressed)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (email) DO UPDATE SET
                       state       = CASE
                           WHEN email_delivery_state.state = 'complained'
                           THEN 'complained' ELSE EXCLUDED.state END,
                       bounce_type = COALESCE(EXCLUDED.bounce_type,
                                              email_delivery_state.bounce_type),
                       reason      = COALESCE(EXCLUDED.reason,
                                              email_delivery_state.reason),
                       provider_id = COALESCE(EXCLUDED.provider_id,
                                              email_delivery_state.provider_id),
                       suppressed  = email_delivery_state.suppressed
                                     OR EXCLUDED.suppressed,
                       fail_count  = email_delivery_state.fail_count + 1,
                       last_seen   = now()
                   RETURNING xmax = 0 AS fresh""",
                (e, state, bounce_type, (reason or "")[:500] or None,
                 provider_id, suppressed)).fetchone()
            fresh = bool(row and row["fresh"])
        finally:
            conn.close()
        log.warning("delivery: %s is %s (%s)", e, state,
                    bounce_type or reason or "no detail")
    except Exception:                              # noqa: BLE001
        log.exception("delivery: could not record failure for %s", e)
    return fresh


def clear(email: str, *, reactivate: bool = True,
          keep_complaint: bool = False) -> dict | None:
    """This address works again — forget the failure. Returns the row that
    was removed (None when there was none), so a caller that cleared on
    speculation can put it back with `restore`.

    Called on a successful send and on a fresh verification. `reactivate`
    also asks the provider to lift its own suppression: without that a
    corrected address stays dead upstream however clean our table is.
    `keep_complaint` leaves a spam complaint in place; deciding that in the
    DELETE itself means one landing a moment earlier is not lost.
    """
    e = _norm(email)
    if not e:
        return None
    row = None
    try:
        conn = _write_conn()
        try:
            row = conn.execute(
                "DELETE FROM email_delivery_state WHERE email=%s"
                + (" AND state <> 'complained'" if keep_complaint else "")
                + " RETURNING *", (e,)).fetchone()
        finally:
            conn.close()
    except Exception:                              # noqa: BLE001
        log.exception("delivery: could not clear state for %s", e)
        return None
    if row:
        log.info("delivery: %s cleared", e)
    if reactivate and row and row["suppressed"] and row["provider_id"]:
        _reactivate(e, row["provider_id"])
    return dict(row) if row else None


def mark_reactivated(email: str) -> None:
    """The provider lifted its suppression of this address at our request;
    the hold itself stays until a send proves the mailbox works."""
    e = _norm(email)
    if not e:
        return
    try:
        conn = _write_conn()
        try:
            conn.execute("UPDATE email_delivery_state SET suppressed = FALSE "
                         "WHERE email=%s", (e,))
        finally:
            conn.close()
    except Exception:                              # noqa: BLE001
        log.exception("delivery: could not note the reactivation of %s", e)


def restore(row: dict) -> None:
    """Put back a row `clear` returned. A row written since (a fresh
    refusal, a complaint) is newer evidence and wins."""
    try:
        conn = _write_conn()
        try:
            conn.execute(
                """INSERT INTO email_delivery_state
                       (email, state, bounce_type, reason, provider_id,
                        suppressed, fail_count, first_seen, last_seen)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (email) DO NOTHING""",
                (row["email"], row["state"], row["bounce_type"],
                 row["reason"], row["provider_id"], row["suppressed"],
                 row["fail_count"], row["first_seen"], row["last_seen"]))
        finally:
            conn.close()
    except Exception:                              # noqa: BLE001
        log.exception("delivery: could not restore state for %s",
                      row.get("email"))


def record_send_failure(email: str, error: BaseException) -> None:
    """Classify an exception raised by the send path. Only a PERMANENT
    refusal of this address is recorded — a timeout, a connection reset or
    a relay that will not take our login says nothing about the address,
    and pausing someone's mail over one is worse than the problem."""
    refusal = _recipient_refusal(error)
    if refusal is None:
        return
    code, text = refusal
    if _INACTIVE_RE.search(f"{code} {text}") and not _SENDER_RE.search(text):
        kind, suppressed = "Suppressed", True
    elif _names_a_dead_address(code, text):
        kind, suppressed = "HardBounce", False
    else:
        return   # the relay's trouble, or transient until the provider
        #          says otherwise
    e = _norm(email)
    # the provider's own code for an address on its suppression list is about
    # that address however many get it, so it never counts toward the rule
    ours, undo = ((False, set()) if _LISTED_RE.search(f"{code} {text}")
                  else _about_us(e, _refusal_key(code, text)))
    if ours:
        log.warning("delivery: the relay refuses one mailbox after another "
                    "in the same words, so none is marked — check its login, "
                    "sender address and quota: %s", _ADDRESS_RE.sub(
                        "<address>", text)[:200])
        _take_back(undo)
        return
    if record_failure(e, bounce_type=kind, suppressed=suppressed,
                      reason=f"{type(error).__name__}: {error}"):
        with _run_lock:
            _run_marked.add(e)


# ---- reads ----------------------------------------------------------------


def state_for(email: str) -> dict | None:
    """The failure row for one address, or None when there is no reason to
    think it is broken."""
    e = _norm(email)
    if not e:
        return None
    try:
        conn = _read_conn()
        try:
            return conn.execute(
                """SELECT email, state, bounce_type, reason, suppressed,
                          provider_id, fail_count, first_seen, last_seen
                   FROM email_delivery_state WHERE email=%s""",
                (e,)).fetchone()
        finally:
            conn.close()
    except Exception:                              # noqa: BLE001
        log.exception("delivery: lookup failed for %s", e)
        return None


def states(emails: list[str]) -> dict[str, dict]:
    """{lowercased address: its failure row} for the addresses asked about.

    One query for the whole list, rather than `state_for()` per failing
    address, each opening its own connection — rendering one Settings card
    must not cost a connection per bouncing recipient. An address with no
    failure is simply absent."""
    wanted = [_norm(e) for e in emails if _norm(e)]
    if not wanted:
        return {}
    try:
        conn = _read_conn()
        try:
            rows = conn.execute(
                """SELECT email, state, bounce_type, reason, suppressed,
                          fail_count, first_seen, last_seen
                   FROM email_delivery_state WHERE email = ANY(%s)""",
                (wanted,)).fetchall()
        finally:
            conn.close()
        return {r["email"]: r for r in rows}
    except Exception:                              # noqa: BLE001
        # same posture as `failing`: unreadable means "no reason to think
        # anything is broken", so mail keeps flowing
        log.exception("delivery: bulk state lookup failed")
        return {}


def failing(emails: list[str]) -> set[str]:
    """Which of these addresses are known-broken (lowercased). Used to hold
    the scheduled cadences back; a lookup failure returns the EMPTY set, so
    the mail still goes out when this table is unreadable."""
    wanted = [_norm(e) for e in emails if _norm(e)]
    if not wanted:
        return set()
    try:
        conn = _read_conn()
        try:
            rows = conn.execute(
                "SELECT email FROM email_delivery_state WHERE email = ANY(%s)",
                (wanted,)).fetchall()
        finally:
            conn.close()
        return {r["email"] for r in rows}
    except Exception:                              # noqa: BLE001
        log.exception("delivery: bulk lookup failed")
        return set()


def hold(emails: list[str]) -> tuple[list[str], list[str]]:
    """Split a recipient list into (send, held). The held ones are addresses
    the provider has already told us are unreachable — mailing them again
    produces a rejected send every morning and teaches nobody anything.

    Only the SCHEDULED cadences use this. Transactional mail (verification,
    password reset, sign-in unlock) is always attempted, because those are
    the messages a person needs when they are in the middle of FIXING the
    address, and a locked door is worse than a wasted send."""
    bad = failing(emails)
    send = [e for e in emails if _norm(e) not in bad]
    held = [e for e in emails if _norm(e) in bad]
    return send, held


# ---- provider reactivation ------------------------------------------------


def _postmark_token() -> str | None:
    """The Postmark server token. It is already in the environment as the
    SMTP credential — Postmark uses the server token as both the SMTP
    username and password — so reactivation needs no new secret."""
    tok = (os.environ.get("OIKONOME_POSTMARK_TOKEN") or "").strip()
    if tok:
        return tok
    host = (os.environ.get("OIKONOME_SMTP_HOST") or "").lower()
    if "postmark" in host:
        return (os.environ.get("OIKONOME_SMTP_USER") or "").strip() or None
    return None


def _reactivate(email: str, provider_id: str) -> None:
    """Lift the provider's own suppression. Best-effort and quiet: if this
    fails the local state is still cleared, and the next send failing will
    simply write the row again — which is the correct outcome, because the
    address really is still dead upstream."""
    token = _postmark_token()
    if not token:
        log.info("delivery: no provider token; %s cleared locally only", email)
        return
    # the id lands in the URL path with our server token attached — refuse
    # anything but Postmark's numeric bounce id (a stored row may still
    # carry a malformed one)
    if not provider_id.isdigit():
        log.warning("delivery: non-numeric provider id for %s; "
                    "cleared locally only", email)
        return
    try:
        import httpx
        r = httpx.put(
            f"https://api.postmarkapp.com/bounces/{provider_id}/activate",
            headers={"Accept": "application/json",
                     "X-Postmark-Server-Token": token},
            timeout=10.0)
        if r.status_code == 200:
            log.info("delivery: reactivated %s upstream", email)
        else:
            log.warning("delivery: reactivating %s returned %s: %s",
                        email, r.status_code, r.text[:200])
    except Exception:                              # noqa: BLE001
        log.exception("delivery: reactivation call failed for %s", email)
