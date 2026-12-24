"""Unified alerts: one structured list for the strip + a persistent log.

The strip, the log and the dismiss machinery are shared by every source.
The SOURCES folded by build() are deliberately provider-neutral: anomalies,
recurring proposals, merchant merge offers, the drift digest, awaiting
reimbursements, stale pulls,
and the budget.cash_events trio — investment funding, large transfer, bonus.
An alert that could only make sense for one institution does not belong
here; sources get added as the features behind them land.

Severities: good (green — actionable good news), info (neutral),
warn (amber), bad (red).

Dismissal semantics: dismiss hides an alert
while its condition PERSISTS; when the condition clears, dismissal resets
so a later recurrence shows again — recurrence is news.
"""

import datetime as dt
import re
from urllib.parse import quote

from . import links
from ..envnum import env_flag
from ..settings_sections import settings_link


def _mmdd(s) -> str:
    """MM/DD/YY from an ISO-ish string or date (module-wide — one copy)."""
    s = str(s)
    return f"{s[5:7]}/{s[8:10]}/{s[2:4]}" if len(s) >= 10 else (s or "never")


# ---- data-pull freshness watchdog ------------------------------------------
# Every pull job writes a heartbeat on SUCCESSFUL completion; a heartbeat
# older than its threshold raises an alert. Data-side evidence catches every
# failure mode: a dead scheduler, a crash, and a job that "succeeds" while
# doing nothing.

SYNC_MAX_HOURS = 6       # aggregator sync cadence tolerance (the floor)
# How many poll intervals may pass without a clean sync before it is stale.
SYNC_MISSED_POLLS = 3


def sync_max_hours() -> float:
    """How old the last clean sync may be before it reads as stale.

    The poll interval is the operator's: OIKONOME_SYNC_BUCKETS × five
    minutes (jobs/worker.py), and raising it is the documented way to cut
    aggregator traffic on a large instance. A fixed threshold shorter than
    that interval would call every healthy tenant stale for part of each
    cycle, and the alert would come back after every dismissal. So it is a
    few missed polls, never less than SYNC_MAX_HOURS. Read from the
    environment here, as the worker reads it, rather than imported from
    the worker (which the web process does not load)."""
    # the same reader, bounds and default the worker sizes its polls with,
    # so both processes read one value the same way ("48.0" included)
    from ..envnum import env_int
    buckets = env_int("OIKONOME_SYNC_BUCKETS", 12, lo=1)
    poll_hours = buckets * 5 / 60
    return max(float(SYNC_MAX_HOURS), SYNC_MISSED_POLLS * poll_hours)


def heartbeat(conn, job: str, note: str = "", zone: str | None = None):
    """`zone` is the IANA name the run's local day was reckoned in — the
    scheduled cadences pass it so a later zone change cannot make the same
    local day look new (see worker.emails_due)."""
    conn.execute(
        """INSERT INTO job_runs (job, ran_at, note, zone)
           VALUES (%s, now(), %s, %s)
           ON CONFLICT (tenant_id, job)
           DO UPDATE SET ran_at=now(), note=EXCLUDED.note,
                         zone=EXCLUDED.zone""", (job, note, zone))


def freshness(conn, jobs: list[tuple[str, str, int]] | None = None,
              now_utc: dt.datetime | None = None) -> list[dict]:
    """Stale-pull alerts. `jobs` = [(job key, label, max age hours)] for
    heartbeat-tracked jobs; aggregator sync is judged from sync_log."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    out: list[dict] = []
    last_ok = conn.execute(
        """SELECT MAX(ran_at) AS t FROM sync_log WHERE error IS NULL""").fetchone()
    # file-only instances (manual/csv items) have no sync to be stale
    has_items = conn.execute(
        "SELECT 1 FROM items WHERE COALESCE(status,'') != 'archived' "
        "AND aggregator IN ('simplefin','simplefin-org','plaid','mx',"
        "'coinbase') LIMIT 1").fetchone()
    if has_items:
        if last_ok["t"] is None:
            out.append({"kind": "stale-pull", "severity": "warn",
                        "link": "/accounts",
                        "message": "Bank sync has never completed — check the "
                                   "connection on the Accounts page."})
        elif (now - last_ok["t"]).total_seconds() > sync_max_hours() * 3600:
            out.append({"kind": "stale-pull", "severity": "warn",
                        "link": "/accounts",
                        "message": f"Bank sync last succeeded "
                                   f"{_mmdd(last_ok['t'].date().isoformat())} — "
                                   f"data may be stale."})
    # a collector whose script token was revoked after its last push (a
    # password change or reset does that to every token) is not "stale",
    # it is dead until a new token is minted — say which, on the strip
    # and in the email, not only on the Accounts page
    try:
        from ..sync import heartbeat as _hb
        for source, when in _hb.revoked_tokens(conn).items():
            out.append({"kind": "collector-token-revoked", "severity": "warn",
                        "link": settings_link("advanced", "tokens"),
                        # the source is a slug ("mybank"): said as a name
                        "message": f"The {source[:1].upper()}{source[1:]} "
                                   f"collector's script token "
                                   f"was revoked {_mmdd(when.date().isoformat())}"
                                   f" — make a new one under Settings → "
                                   f"Advanced → Script tokens and update "
                                   f"the host."})
    except Exception:                                    # noqa: BLE001
        pass
    hb = {r["job"]: r["ran_at"] for r in conn.execute(
        "SELECT job, ran_at FROM job_runs").fetchall()}
    for job, label, max_h in (jobs or []):
        t = hb.get(job)
        if t is None or (now - t).total_seconds() > max_h * 3600:
            when = _mmdd(t.date().isoformat()) if t else "never"
            out.append({"kind": "stale-pull", "severity": "warn",
                        "link": "/accounts",
                        "message": f"{label} hasn't succeeded since {when}."})
    return out


# ---- the model backend --------------------------------------------------


def _llm_link() -> str:
    """Where a failing model backend is acted on. System health names the
    failure on a server its household runs; a hosted household has no
    health checks, so its alert opens the card the endpoint is set on."""
    return (settings_link("advanced", "ai") if env_flag("OIKONOME_HOSTED")
            else KIND_LINK["llm-backend"])


def llm_failing(conn) -> dict | None:
    """One alert while the last nightly LLM run failed outright — the
    model backend answering 404 (model gone), unreachable, or timing out
    with nothing produced. Store-order summaries and merchant categories stop
    the same night and nothing else says so; this is the Today strip and
    daily-email line that does. Clears on the next run that produces."""
    from . import llm_categorize as llm
    last = llm.last_run(conn)
    if not last or last.get("state") != "error":
        return None
    when = last.get("at")
    when_s = _mmdd(when.date().isoformat()) if when else "recently"
    pending = last.get("pending") or 0
    waiting = (f" — {pending} merchants and Amazon orders are waiting"
               if pending else "")
    return {"kind": "llm-backend", "severity": "warn", "link": _llm_link(),
            "message": f"Smart categorization failed on its last run "
                       f"({when_s}): {last.get('error')}{waiting}. "
                       + ("Check the AI settings."
                          if env_flag("OIKONOME_HOSTED")
                          else "Check the Doctor page.")}


# ---- awaiting reimbursements -------------------------------------------


def reimb_pending(conn) -> dict | None:
    """Rollup for the awaiting-reimbursement alert: {count, total, oldest}
    or None when nothing is outstanding.

    `total` is what is STILL owed, not the charges' face value — the
    expectation (never more than the charge: no link can bring back more)
    minus what has come back (budget.REIMB_RECEIVED, the same figure the
    link path clears the flag by), floored at 0. The link path deletes a flag once enough came back, but a charge
    mid-way through partial receipts stays flagged with money already
    received — summing the charges would keep alerting on the full amount.

    A charge in a hidden account or on the duplicate copy of a linked
    account is left out, as on the awaiting list: nothing can be linked to
    it, so it would alert with no way to answer it."""
    from .budget import REIMB_RECEIVED
    rows = conn.execute(
        f"""SELECT t.date,
                  GREATEST(LEAST(COALESCE(f.expected, t.amount), t.amount)
                           - {REIMB_RECEIVED}, 0) AS outstanding
           FROM reimburse_flags f
           JOIN transactions t ON t.id = f.txn_id AND t.removed = 0
           LEFT JOIN accounts a ON a.id = t.account_id
          WHERE a.user_removed_at IS NULL
            AND NOT COALESCE(t.account_id = ANY(%s), false)""",
        (links.shadow_ids(conn),)).fetchall()
    open_ = [r for r in rows if (r["outstanding"] or 0) > 0.005]
    if not open_:
        return None
    return {"count": len(open_),
            "total": round(sum(r["outstanding"] for r in open_), 2),
            "oldest": min(r["date"] for r in open_)}


def reimb_owed(conn) -> float:
    """What is still owed back across every flagged charge — reimb_pending's
    `total`, $0 when nothing is outstanding: the Reimbursements page's
    headline, the Today strip and the email state one figure."""
    rp = reimb_pending(conn)
    return rp["total"] if rp else 0.0


def reimb_received_pct(amount: float, expected: float | None,
                       received: float | None) -> int:
    """How much of a flagged charge has come back, as the row's "got $A of
    $B (P%)" prints it: what was received over what is expected back (the
    charge itself when nothing narrower was given), in whole percent
    rounded DOWN and worked in cents, so it reads 100 only once what came
    back reaches what is expected (as savings._funded_pct): a charge still
    awaiting $3 of $700 is 99%, never "100%" on a row still owed."""
    expect = expected if expected is not None else abs(amount)
    expect_c, got_c = round(expect * 100), round((received or 0) * 100)
    if expect_c <= 0:
        return 0
    return min(100, got_c * 100 // expect_c)


# ---- the strip ---------------------------------------------------------


def reaped_connections(conn) -> list[dict]:
    """Auto-removed bank connections pending a reconnect.
    The reaper (jobs/reaper.py) archives Plaid Items dead 30+ days with
    archived_reason 'auto-reap' (we released it) or 'plaid-gone' (it was
    already gone at Plaid). Alert until a live plaid item for the same
    institution exists again (= the user reconnected) — dismissal hides
    it meanwhile like any other alert. This is the daily-email one-liner:
    the strip renders in the email and the Today page alike."""
    try:
        rows = conn.execute(
            """SELECT i.institution_name, i.archived_reason
               FROM items i
               WHERE i.status = 'archived'
                 AND i.archived_reason IN ('auto-reap','plaid-gone','sub-ended')
                 AND NOT EXISTS (
                     SELECT 1 FROM items i2
                     WHERE i2.aggregator = 'plaid'
                       AND COALESCE(i2.status,'') != 'archived'
                       AND ((i2.institution_id IS NOT NULL
                             AND i2.institution_id = i.institution_id)
                            OR i2.institution_name = i.institution_name))
               ORDER BY i.institution_name""").fetchall()
    except Exception:                                     # noqa: BLE001
        return []
    from ..jobs.reaper import reap_days
    days = reap_days() or 30
    out = []
    for r in rows:
        name = r["institution_name"] or "A bank connection"
        if r["archived_reason"] == "plaid-gone":
            msg = (f"{name}: bank connection no longer exists at Plaid — "
                   f"reconnect it on the Accounts page to resume syncing.")
        else:
            msg = (f"{name}: bank connection removed after {days} days of "
                   f"failure — reconnect it on the Accounts page to resume "
                   f"syncing.")
        out.append({"kind": "connection-removed", "severity": "warn",
                    "message": msg})
    return out


def payee_line(q: dict) -> str:
    """The alert for one open "which payee is this?" (an item of
    payee_check.asks): the charge, where the bank filed it, and what says
    otherwise."""
    day = q["date"]
    said = (f"While pending it said {q['offered_payee']}."
            if q["rule"] == "hold"
            else f"An earlier charge like it was {q['offered_payee']}.")
    return (f"A ${q['amount']:,.2f} charge on {day:%m/%d} is filed under "
            f"{q['bank_payee']}. {said} Which is it?")


def payee_link(q: dict) -> str:
    """Transactions searched for the charge, on its own day."""
    day = q["date"].isoformat()
    return (f"/transactions?q={quote(q['bank_payee'])}"
            f"&date_from={day}&date_to={day}")


def vendor_mark_line(v: dict) -> str:
    """The alert for one contractor whose payments were told apart."""
    names, more = v["now"][:3], len(v["now"]) - 3
    now = (" and ".join([", ".join(names[:-1]), names[-1]])
           if len(names) > 1 and more <= 0 else ", ".join(names))
    if more > 0:
        now += f" and {more} more"
    return (f"Payments once listed under {v['payee']} are now under {now}. "
            f"Your 1099 mark for {v['payee']} was not moved — mark the right "
            f"payee on the Business page.")


# a payee line, as a logged row holds it: the day and the payee the bank
# filed the charge under are enough to open it again
_PAYEE_LINE = re.compile(
    r"^A \$[\d,.]+ charge on (?P<day>\d\d/\d\d) is filed under "
    r"(?P<q>.+?)\. (?:While pending it said|An earlier charge like it was) ")


def build(status: dict) -> list[dict]:
    """Fold the gathered status fields into one ordered alert list
    (worst first). Messages are plain text — they live in the log too."""
    out: list[dict] = []

    def add(kind, severity, message, link=None):
        # `link` is an optional in-app path the message points at, so an
        # alert that names a thing you'd want to change can be clicked
        # through to the page that changes it. Deliberately NOT part of the
        # (kind, message) identity used for logging and dismissal — retargeting
        # a link must not resurrect a dismissed alert.
        a = {"kind": kind, "severity": severity, "message": message}
        link = link or KIND_LINK.get(kind)
        if link:
            a["link"] = link
        out.append(a)

    # investment-funding / large-transfer / bonus sources, fed by
    # budget.cash_events via status['events']. The wording names no
    # institution — any brokerage produces these rows.
    ev = status.get("events") or {}
    if ev.get("funding_mtd"):
        n = len(ev["funding_mtd"])
        add("funding", "bad",
            f"${ev['funding_mtd_total']:,.0f} pulled from investments this "
            f"month ({n} transfer{'s' if n > 1 else ''}) to cover spending — "
            f"${ev['funding_ytd_total']:,.0f} year to date (excl. major "
            f"purchases).",
            link="/networth")
    from . import anomalies
    for a in status.get("anomalies") or []:
        # opens Transactions on the charge the line names
        add("anomaly", "warn", a,
            link=anomalies.link_for(a, on=status.get("today")))
    # a charge the bank files under one payee while something says another
    # (engine.payee_check.asks, newest first): one line per open question,
    # the newest few, each opening Transactions on its charge
    from . import payee_check
    for q in (status.get("payee_asks") or [])[:payee_check.ALERT_CAP]:
        add("payee", "info", payee_line(q), link=payee_link(q))
    rp = status.get("reimb_pending")
    if rp:
        oldest = rp.get("oldest") or ""
        try:
            age = (dt.date.today() - dt.date.fromisoformat(str(oldest)[:10])).days
        except ValueError:
            age = 0
        add("reimb", "warn" if age >= 45 else "info",
            f"{rp['count']} charge{'s' if rp['count'] > 1 else ''} awaiting "
            f"reimbursement (${rp['total']:,.0f}, oldest {_mmdd(oldest)}) — "
            f"match on the Reimburse page when the check arrives.",
            link="/reimburse")
    if status.get("needs_recurring_setup"):
        add("setup", "info",
            "Your transactions are in, but no recurring bills are tracked "
            "yet — run the finder on the Bills page so the budget can "
            "tell fixed bills from day-to-day spending.",
            link="/bills")
    if status.get("recurring_pending"):
        n = status["recurring_pending"]
        add("proposals", "info",
            f"{n} proposed recurring change{'s' if n > 1 else ''} awaiting "
            f"review on the Bills page.",
            link="/bills")
    # a contractor's mark a cleaner bank string left without its payments
    # (selfemploy.marks_to_place); no tax number in the words
    for v in status.get("vendor_marks") or []:
        add("vendor-mark", "warn", vendor_mark_line(v))
    mo = status.get("merge_offers")
    if mo:
        # worded from the batch, not the live queue, so working through the
        # offers does not resurrect a dismissed line (merchant_merge.notice)
        # "new", because the Merchants page counts every offer still
        # waiting and the two figures must not read as one count
        n = mo["batch"]
        add("merges", "info",
            f"{n} new merchant pair{'s' if n > 1 else ''} "
            f"look{'' if n > 1 else 's'} like one merchant "
            f"(found {_mmdd(mo['found'])}) — review on the Merchants page.",
            link="/merchants")
    for dr in status.get("recurring_drifts") or []:
        # amount drift is applied automatically, so this alert is the ONLY
        # notice the plan moved — link it to that bill's history, where the
        # amount can be set by hand if the new figure is wrong — which is
        # why it links there instead of only stating the change.
        add("drift", "info",
            f"{dr['payee']} plan updated ${dr.get('old', 0):,.2f} → "
            f"${dr.get('new', 0):,.2f} (tracks recent amounts).",
            link="/bills/history?payee=" + quote(str(dr["payee"])))
    if ev.get("large_mtd"):
        items = ", ".join(f"${a:,.0f} on {_mmdd(d)}" for d, a in ev["large_mtd"])
        add("transfer", "info",
            f"Major investment transfer this month: {items} — treated as a "
            f"one-time asset purchase, not counted in the shortfall metric.")
    if ev.get("bonus"):
        total = sum(a for _, a in ev["bonus"])
        # its days, with their year: a yearly bonus of the same amount
        # would otherwise be worded the same next year, and the log keys
        # a line on its words
        days = " + ".join(_mmdd(d) for d, _ in ev["bonus"])
        add("bonus", "info",
            f"Bonus received: ${total:,.0f} on {days} — excluded from all "
            f"budget math by design (savings, not monthly income).")
    out.extend(status.get("stale_pulls") or [])
    # auto-removed connections pending reconnect (reaped_connections)
    out.extend(status.get("reaped_items") or [])
    if status.get("llm_failing"):
        out.append(status["llm_failing"])
    rank = {"bad": 0, "warn": 1, "good": 2, "info": 3}
    out.sort(key=lambda a: rank.get(a["severity"], 9))   # stable: worst first
    return out


# ---- lines logged in an older build's words --------------------------
# A charge line's days and a bonus line's days carry their year since the
# log keys a line on its words (the same fee a year later was otherwise
# the same row). A row logged before that says "on 03/14" or names no day
# at all; for the SAME event it is the same alert, so it is reworded in
# place — its dismissal, its mute and its raise kept — never raised anew.
_DAY_YY = re.compile(r"\b(\d{2})/(\d{2})/(\d{2})\b")
_CHARGE_LINES = ("Possible double charge: ", "Fee charged: ",
                 "Interest charged: ")
_BONUS_DAYS = re.compile(r"^(Bonus received: \$[\d,]+) on [\d/ +]+ — ")


def legacy_words(kind: str, message: str) -> str | None:
    """The words an older build logged this line in (its days without
    their year; a bonus without its days), or None where the line's words
    did not change."""
    message = message or ""
    if kind == "anomaly" and message.startswith(_CHARGE_LINES):
        old = _DAY_YY.sub(r"\1/\2", message)
    elif kind == "bonus":
        old = _BONUS_DAYS.sub(r"\1 — ", message, count=1)
    else:
        return None
    return old if old != message else None


def _same_event(kind: str, message: str, legacy: str,
                first_seen: dt.date) -> bool:
    """Whether a row logged as `legacy` on `first_seen` is about the event
    `message` names: a charge line's days, given the year of the day the
    row was written (anomalies' own rule), are the same days; a bonus was
    first raised in the month its days fall in."""
    days = []
    for mm, dd, yy in _DAY_YY.findall(message):
        try:
            days.append(dt.date(2000 + int(yy), int(mm), int(dd)))
        except ValueError:
            return False
    if not days:
        return False
    if kind == "bonus":
        return (first_seen.year, first_seen.month) == (days[0].year,
                                                       days[0].month)
    from . import anomalies
    old = [anomalies._day_before(f"{d:%m/%d}", first_seen) for d in days]
    return old == days and not _DAY_YY.search(legacy)


def _adopt_legacy_row(conn, kind: str, message: str,
                      was_active: set) -> None:
    """Reword in place a row logged in an older build's words for the same
    event (lock held), so the upsert that follows finds it as itself."""
    legacy = legacy_words(kind, message)
    if legacy is None:
        return
    row = conn.execute(
        "SELECT id, first_seen, active FROM alerts_log "
        "WHERE kind=%s AND message=%s", (kind, legacy)).fetchone()
    if row is None or not _same_event(kind, message, legacy,
                                      row["first_seen"]):
        return
    twin = conn.execute(
        "SELECT id FROM alerts_log WHERE kind=%s AND message=%s",
        (kind, message)).fetchone()
    if twin is None:
        conn.execute("UPDATE alerts_log SET message=%s WHERE id=%s",
                     (message, row["id"]))
    else:
        _merge_into(conn, twin["id"], row["id"])
    if (kind, legacy) in was_active:
        was_active.discard((kind, legacy))
        was_active.add((kind, message))


def _merge_into(conn, keep: int, gone: int) -> None:
    """Fold row `gone` (an alert's older words) into `keep` (the same
    alert in today's words, e.g. both landed from an older archive): one
    row, live if either was, spanning both. Its dismissal is the person's
    LATEST choice: the row whose mute last flipped (`mute_changed_at`,
    stamped by the trigger on every dismiss and restore) decides; with
    neither ever flipped, dismissed if either was. Lock held."""
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, dismissed, mute_changed_at FROM alerts_log "
        "WHERE id IN (%s,%s)", (keep, gone))}
    stamped = [r for r in rows.values() if r["mute_changed_at"] is not None]
    if stamped:
        last = max(stamped, key=lambda r: r["mute_changed_at"])
        dismissed, stamp = last["dismissed"], last["mute_changed_at"]
    else:
        dismissed = max(r["dismissed"] for r in rows.values())
        stamp = None
    conn.execute(
        """UPDATE alerts_log k SET
               dismissed  = %s,
               active     = GREATEST(k.active, g.active),
               first_seen = LEAST(k.first_seen, g.first_seen),
               last_seen  = GREATEST(k.last_seen, g.last_seen),
               seen_at    = GREATEST(k.seen_at, g.seen_at)
             FROM alerts_log g WHERE k.id=%s AND g.id=%s""",
        (dismissed, keep, gone))
    # set apart: the trigger stamps now() on a dismissal flip above, and
    # the merge is not the person changing the mute
    conn.execute("UPDATE alerts_log SET mute_changed_at=%s WHERE id=%s",
                 (stamp, keep))
    conn.execute("DELETE FROM alerts_log WHERE id=%s", (gone,))


def log(conn, alerts: list[dict], today: dt.date, *, partial: bool = False,
        as_of: dt.datetime | None = None):
    """Upsert the current alerts (first_seen kept, last_seen advanced) and
    mark everything else inactive. Idempotent per day.

    partial=True: upsert-only — the caller is contributing
    SOME alerts, not asserting the whole active set. The default mode is a
    full-snapshot write: a caller passing only its own rows there would
    deactivate every other active alert, and the next Today load would
    re-activate them with the user's dismissals reset.

    Two things keep concurrent writers from undoing each other, because a
    snapshot is a READ of the world followed by a WRITE of the whole active
    set, and the two can be minutes apart when the build behind it is slow:

    * a per-tenant lock for the duration, so snapshots apply whole — one
      cannot deactivate rows in the middle of another's upserts, and the
      "is this alert still current?" answer a writer acts on cannot be
      overtaken while it acts.
    * `last_seen` as a monotonic stamp. The lock orders the writes, but a
      SLOW writer can still take the lock LAST while carrying the OLDEST
      view of the world — it built its list before the alert cleared. Such
      a writer may not advance `last_seen`, reactivate, or reset a
      dismissal over a newer one's work, and may not deactivate a row a
      newer writer has since stamped. The user-visible failure is an alert
      they cleared coming back by itself.

    `last_seen` is a DAY, and concurrent writers nearly always carry the
    same one, so it only orders writers a day apart. `as_of` — the instant
    the caller began reading the world, defaulting to now — is the stamp
    that orders two writers on the same day: each row keeps the newest
    `seen_at` any writer has applied (raising OR clearing it), and a writer
    whose view is older than that asserts nothing about the row.
    """
    as_of = as_of or dt.datetime.now(dt.timezone.utc)
    current = {(a["kind"], a["message"]) for a in alerts}
    raised: list[dict] = []
    with conn.transaction():
        _lock(conn)
        # what was active before this snapshot, so the rows the upsert
        # turns on can be told apart from the ones it merely re-stamps —
        # the webhook event fires on the edge, once per raise, and a
        # recurrence after a clearance is a new raise. The edge is the
        # pre-image (read under the lock) AND the upsert's own result: a
        # stale writer's upsert leaves a cleared row cleared, and an event
        # for it would tell a receiver about an alert the database, Today
        # and the email all show as gone.
        was_active = {(r["kind"], r["message"]) for r in conn.execute(
            "SELECT kind, message FROM alerts_log WHERE active=1").fetchall()}
        for a in alerts:
            _adopt_legacy_row(conn, a["kind"], a["message"], was_active)
        for a in alerts:
            now_active = conn.execute(
                """INSERT INTO alerts_log (kind, severity, message, first_seen,
                                           last_seen, active, seen_at)
                   VALUES (%s,%s,%s,%s,%s,1,%s)
                   ON CONFLICT (tenant_id, kind, message) DO UPDATE SET
                       -- never walk the stamp backwards: a writer holding
                       -- an older view of the world is not news
                       last_seen=GREATEST(alerts_log.last_seen,
                                          EXCLUDED.last_seen),
                       -- a writer a DAY behind asserts nothing, its
                       -- instant included: raising seen_at would make a
                       -- newer-day clear that read the clock a hair
                       -- earlier look stale and leave the alert standing
                       seen_at=CASE
                           WHEN EXCLUDED.last_seen < alerts_log.last_seen
                               THEN alerts_log.seen_at
                           ELSE GREATEST(alerts_log.seen_at,
                                         EXCLUDED.seen_at) END,
                       -- a recurrence AFTER a clearance is news (dismissal
                       -- resets); an upsert of a still-active row keeps the
                       -- user's dismissal. Deciding this inside the upsert
                       -- makes the reset atomic with the reactivation, so
                       -- two concurrent full-snapshot writers cannot
                       -- resurrect a dismissed alert between two steps.
                       -- A STALE writer (an older day, or an older view
                       -- on the same day, than the row already carries)
                       -- asserts nothing at all: it cannot reactivate what
                       -- a newer snapshot cleared, and it cannot undo a
                       -- dismissal.
                       active=CASE
                           WHEN EXCLUDED.last_seen < alerts_log.last_seen
                             OR EXCLUDED.seen_at < alerts_log.seen_at
                               THEN alerts_log.active ELSE 1 END,
                       dismissed=CASE
                           WHEN EXCLUDED.last_seen < alerts_log.last_seen
                             OR EXCLUDED.seen_at < alerts_log.seen_at
                               THEN alerts_log.dismissed
                           WHEN alerts_log.active=0 THEN 0
                           ELSE alerts_log.dismissed END
                   RETURNING active""",
                (a["kind"], a["severity"], a["message"], today, today,
                 as_of)).fetchone()["active"]
            if now_active == 1 and (a["kind"], a["message"]) not in was_active:
                raised.append(a)
                was_active.add((a["kind"], a["message"]))
        if not partial:
            for row in conn.execute(
                    "SELECT id, kind, message FROM alerts_log WHERE active=1"
                    ).fetchall():
                if (row["kind"], row["message"]) not in current:
                    # clearing keeps the dismissal bit — the "recurrence is
                    # news" reset happens on reactivation, inside the
                    # upsert, where it is atomic. The last_seen guard is the
                    # mirror of the one above: a stale snapshot does not know
                    # about an alert raised after it built its list, so it must
                    # not clear a row a newer writer has stamped.
                    # Clearing stamps the row too, so a writer whose view
                    # predates this one cannot raise it back afterwards.
                    conn.execute("UPDATE alerts_log SET active=0, "
                                 "seen_at=GREATEST(seen_at, %s) "
                                 "WHERE id=%s AND last_seen<=%s "
                                 "AND (seen_at IS NULL OR seen_at<=%s)",
                                 (as_of, row["id"], today, as_of))
    # after the commit, so a receiver that reads back sees the row
    if raised:
        from ..notify import webhooks
        for a in raised:
            webhooks.emit(conn, "alert.raised", {
                "kind": a["kind"], "severity": a["severity"],
                "message": a["message"], "link": a.get("link"),
                "date": today})


# ---- the history, one line per subject --------------------------------
# Where each kind is fixed, what the history calls it, and which of the
# page's chips lists it. Read-time maps, never stored: the log keeps kind +
# message only, so retargeting a link cannot resurrect a dismissed alert and
# rows already logged follow the map as it is today.
KIND_LINK = {
    "stale-pull": "/accounts", "connection-removed": "/accounts",
    "source-failover": "/accounts",
    "collector-token-revoked": settings_link("advanced", "tokens"),
    "setup": "/bills", "proposals": "/bills", "drift": "/bills",
    "merges": "/merchants", "reimb": "/reimburse", "funding": "/networth",
    "transfer": "/transactions", "anomaly": "/transactions",
    "bonus": "/transactions", "llm-backend": "/doctor",
    "payee": "/transactions", "vendor-mark": "/business",
}
KIND_LABEL = {
    "stale-pull": "sync", "connection-removed": "connection",
    "source-failover": "account source",
    "collector-token-revoked": "script token", "setup": "bills setup",
    "proposals": "bill proposals", "drift": "bill amount",
    "merges": "merchant pairs", "reimb": "reimbursement",
    "funding": "investment funding", "transfer": "large transfer",
    "anomaly": "charge", "bonus": "bonus", "llm-backend": "AI model",
    "payee": "payee", "vendor-mark": "1099 mark",
}
KIND_GROUP = {
    "stale-pull": "connection", "connection-removed": "connection",
    "source-failover": "connection", "collector-token-revoked": "connection",
    "llm-backend": "connection", "setup": "bills", "proposals": "bills",
    "drift": "bills", "merges": "merchants", "funding": "cash",
    "transfer": "cash", "bonus": "cash", "anomaly": "cash", "reimb": "cash",
    "payee": "merchants", "vendor-mark": "merchants",
}
# Kinds the household has at most one of at a time — a count or a total
# that is re-worded as it moves ("19 proposed changes", "18 …"). Every
# wording of one of these is the same subject.
_ONE_AT_A_TIME = frozenset({"proposals", "merges", "reimb", "funding",
                            "setup", "transfer", "bonus", "llm-backend"})
# One-at-a-time kinds that are events OF A MONTH (budget.cash_events reads
# the month in progress): inside the month the total is re-worded as it
# grows, but March's bonus and December's are two events, each a fact with
# its own amount. The month is the one the line was first raised in —
# `first_seen`, the household day the snapshot wrote it.
_PER_MONTH = frozenset({"bonus", "transfer", "funding"})
# What moves in a line while its subject stays the same: its days ("01/04",
# "01/04/26", a double charge's "01/20 + 01/21"), a count ("×3") and an amount. Nothing else — a number inside
# a name (an account's last four, a street number) is part of the name.
_DAY = r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
_DATES = re.compile(rf"{_DAY}(?: \+ {_DAY})*")       # "01/20 + 01/21" is one
_COUNT = re.compile(r"×\d+")
_MONEY = re.compile(r"\$[\d,]+(?:\.\d+)?")
# kinds whose amount IS what the line is about: a double charge of $30.00
# and one of $45.00 at the same merchant are two charges, however alike
# their words; only their days and their count move as one grows
# and a question about one charge's payee is about that charge: two charges
# of different amounts under the same two payees are two questions
_AMOUNT_IS_SUBJECT = frozenset({"anomaly", "payee"})


def subject(kind: str, message: str) -> str:
    """What an alert is ABOUT, so the history can say each thing once. A
    one-at-a-time kind is its own subject; any other line is its words with
    its days and counts taken out, and its amounts too unless the amount is
    the subject — "City Power plan updated $440 → $370" and "… $370 →
    $380" are one bill's subject; two charges at two merchants, or two
    double charges of different amounts at one, are two."""
    if kind in _ONE_AT_A_TIME:
        return kind
    words = _COUNT.sub("#", _DATES.sub("#", message or ""))
    if kind not in _AMOUNT_IS_SUBJECT:
        words = _MONEY.sub("#", words)
    return kind + "|" + words


def link_for(kind: str, message: str,
             on: dt.date | None = None) -> str | None:
    """Where the line is acted on: a charge opens on that charge (`on`,
    the day the line was logged, gives its days their year), a bill's
    drift on its history, everything else on its kind's page."""
    if kind == "anomaly":
        from . import anomalies
        return anomalies.link_for(message, on=on)
    if kind == "payee":
        m = _PAYEE_LINE.match(message or "")
        if m:
            from . import anomalies
            link = "/transactions?q=" + quote(m.group("q"))
            day = (anomalies._day_before(m.group("day"), on)
                   if isinstance(on, dt.date) else None)
            if day:
                link += (f"&date_from={day.isoformat()}"
                         f"&date_to={day.isoformat()}")
            return link
    if kind == "drift":
        payee = (message or "").split(" plan updated ", 1)[0]
        if payee and payee != message:
            return "/bills/history?payee=" + quote(payee)
    if kind == "llm-backend":
        return _llm_link()
    return KIND_LINK.get(kind)


# An older build's wording of the merchant-pair notice: "N merchant
# pair(s) look like one business (found …) — …". Logged rows keep the
# words they were raised in; the history prints today's.
_OLD_MERGES = re.compile(
    r"^(\d+) merchant pairs? look like one business (\(found [^)]*\))")


def current_words(kind: str, message: str) -> str:
    """A logged line in the words the current build writes for its kind,
    where an older build worded the same subject another way (only the
    merchant-pair notice so far); any other line as logged."""
    m = _OLD_MERGES.match(message or "") if kind == "merges" else None
    if m is None:
        return message
    n = int(m.group(1))
    return (f"{n} merchant pair{'s' if n > 1 else ''} "
            f"look{'' if n > 1 else 's'} like one merchant {m.group(2)}"
            + message[m.end():])


def history_lines(conn, limit: int = 200) -> list[dict]:
    """The Alerts page's history: ONE line per subject, carrying the
    latest wording, the first day the subject was ever seen and the last,
    where it is acted on, its name and its chip. Active lines first, then
    newest. An active row is never folded into another active row (the bell
    and the dismiss button count and act on each live alert), and a
    subject's line is its live row when it has one, so a dismissal acts on
    what the strip shows."""
    rows = conn.execute(
        """SELECT kind, severity, message, first_seen, last_seen, active,
                  dismissed
             FROM alerts_log ORDER BY active DESC, last_seen DESC, id DESC
            LIMIT 5000""").fetchall()
    lines: list[dict] = []
    by_subject: dict[str, dict] = {}
    for r in rows:
        key = subject(r["kind"], r["message"])
        if r["kind"] in _PER_MONTH:
            key += "|" + r["first_seen"].strftime("%Y-%m")
        elif r["kind"] in _AMOUNT_IS_SUBJECT:
            # the same charge alert in another month is another charge:
            # keyed by its first day (with the year the row was raised in)
            from . import anomalies
            key += "|" + (anomalies.occurrence(r["message"], r["first_seen"])
                          or "")
        line = by_subject.get(key)
        if line is not None and not (r["active"] and line["active"]):
            line["first_seen"] = min(line["first_seen"], r["first_seen"])
            line["last_seen"] = max(line["last_seen"], r["last_seen"])
            continue
        line = dict(r)
        # `message` stays the words as logged — the key dismiss and
        # restore match on; `text` is what the history prints, in the
        # words the current build writes for the subject
        line["text"] = current_words(r["kind"], r["message"])
        line["link"] = link_for(r["kind"], r["message"], on=r["last_seen"])
        line["kind_label"] = KIND_LABEL.get(
            r["kind"], (r["kind"] or "").replace("-", " "))
        line["group"] = KIND_GROUP.get(r["kind"])
        by_subject.setdefault(key, line)
        lines.append(line)
    return lines[:limit]


def history(conn, limit: int = 200) -> list:
    return conn.execute(
        """SELECT kind, severity, message, first_seen, last_seen, active, dismissed
           FROM alerts_log ORDER BY active DESC, last_seen DESC, id DESC
           LIMIT %s""", (limit,)).fetchall()


def visible(conn, alerts: list[dict]) -> list[dict]:
    """The strip's view: currently-built alerts minus dismissed ones."""
    hidden = {(r["kind"], r["message"]) for r in conn.execute(
        "SELECT kind, message FROM alerts_log WHERE dismissed=1").fetchall()}
    return [a for a in alerts if (a["kind"], a["message"]) not in hidden]


def _lock(conn) -> None:
    """The per-tenant alerts-log lock every writer of the active set takes.
    Keyed on the tenant, because advisory locks ignore RLS; xact-scoped, so
    the caller's commit releases it whatever happens in between."""
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext(COALESCE("
        "current_setting('app.tenant_id', true), '')), "
        "hashtext('alerts-log'))")


def retire(conn, kind: str) -> int:
    """Mark every active alert of one kind resolved, now, because the thing
    it pointed at is done — the queue it named is empty. The log is
    otherwise a snapshot the Today build writes, so an alert whose cause
    the person just cleared on another page would stay lit until the next
    Today load or the nightly. The dismissal bit is kept: clearing is not
    dismissing, and a recurrence resets it inside the upsert.

    A retire is a clearance like a snapshot's, so it is ordered like one:
    it takes the same lock (it never lands inside a snapshot's upserts)
    and stamps `seen_at` with the moment it cleared, so a build that
    began reading before then — and still carries the alert — lands as
    the older view it is and cannot light the alert back up. The stamp is
    the statement's clock, not the transaction's start: the queue was
    found empty during this transaction, not before it began."""
    with conn.transaction():
        _lock(conn)
        return conn.execute(
            "UPDATE alerts_log SET active=0, "
            "seen_at=GREATEST(COALESCE(seen_at, clock_timestamp()), "
            "clock_timestamp()) WHERE kind=%s AND active=1",
            (kind,)).rowcount


def retire_line(conn, kind: str, message: str) -> int:
    """Mark the ONE active alert these words name resolved, now, because
    the thing it pointed at was just done on another page: the row
    `find_row` gives, by its id, and no other line of its kind. Ordered
    exactly as `retire` is: the same lock, and `seen_at` stamped with the
    moment it cleared, so a build that began reading before then and still
    carries the line cannot light it back up, while a build that reads
    afterwards and carries it again raises it as a recurrence. The
    dismissal bit is kept. 0 when no active row carries the words (the
    line was never logged, or a snapshot already cleared it)."""
    with conn.transaction():
        _lock(conn)
        row = find_row(conn, kind, message)
        if row is None:
            return 0
        return conn.execute(
            "UPDATE alerts_log SET active=0, "
            "seen_at=GREATEST(COALESCE(seen_at, clock_timestamp()), "
            "clock_timestamp()) WHERE id=%s AND active=1",
            (row["id"],)).rowcount


# what a moving line's words share before their first day or dash: the
# prefix the old-words lookup narrows by (find_row)
_FIRST_MOVING = re.compile(r"\d{2}/\d{2}| — ")


def find_row(conn, kind: str, message: str, cols: str = "id"):
    """The alerts_log row `message` names: the row in those words, else
    the row still in their older words (legacy_words), else a row
    reworded FROM them — a tab, a phone or a mailed button holding a line
    from before the reword. Newest live row first when several were
    reworded from the same older words. None when no row matches. The
    last search reads the household's rows of the kind whose words start
    as the given line's do (up to its first day), all of them: no window
    a household's history could outgrow."""
    sql = f"SELECT {cols} FROM alerts_log WHERE kind=%s AND message=%s"
    row = conn.execute(sql, (kind, message)).fetchone()
    if row is not None:
        return row
    legacy = legacy_words(kind, message)
    if legacy is not None:
        row = conn.execute(
            f"SELECT {cols}, first_seen AS _first FROM alerts_log "
            "WHERE kind=%s AND message=%s", (kind, legacy)).fetchone()
        # the same event only: another year's line in the old words is
        # another alert
        if row is not None and _same_event(kind, message, legacy,
                                           row["_first"]):
            return row
    if kind not in ("anomaly", "bonus"):
        return None
    m = _FIRST_MOVING.search(message or "")
    prefix = (message or "")[:m.start()] if m else (message or "")
    like = (prefix.replace("\\", "\\\\").replace("%", "\\%")
            .replace("_", "\\_") + "%")
    for r in conn.execute(
            f"SELECT {cols}, message AS _words FROM alerts_log "
            "WHERE kind=%s AND message LIKE %s ESCAPE '\\' "
            "ORDER BY active DESC, last_seen DESC, id DESC",
            (kind, like)).fetchall():
        if legacy_words(kind, r["_words"]) == message:
            return r
    return None


def _set_dismissed(conn, kind: str, message: str, value: int) -> int:
    """One decision under the alerts lock: the row the words name
    (find_row), updated by its id, so a reword running beside it cannot
    leave the request matching nothing."""
    with conn.transaction():
        _lock(conn)
        row = find_row(conn, kind, message)
        if row is None:
            return 0
        return conn.execute(
            "UPDATE alerts_log SET dismissed=%s WHERE id=%s",
            (value, row["id"])).rowcount


def dismiss(conn, kind: str, message: str) -> int:
    return _set_dismissed(conn, kind, message, 1)


def restore(conn, kind: str, message: str) -> int:
    return _set_dismissed(conn, kind, message, 0)
