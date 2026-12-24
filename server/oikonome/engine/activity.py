"""The household's activity log: who changed what, and when.

Two adults keep one set of books. The ledger records the CHANGE — a
category override, a bill's new amount, a note — and, until this table,
nothing about the person: a member's edit and the owner's read the same.
Every door that takes a hand-authored change calls `record` after the
write and the row reads back as one sentence on the Users page (web) and
the Activity screen (mobile): "sam@… changed the category of Harbor Coffee
$12.34 on 01/15/25 from Shopping to Groceries".

What is logged, and what is not: the acts a PERSON takes — categories,
splits, notes, bills and the offers about them, rules, receipts,
reimbursements, business flags, merchant names, the budget settings.
Machine writes (the sync, the bill pass stamping its rows, the nightly
categorizer, the store matchers) are absent on purpose: the log answers
"who did this", and for a machine write the answer is always the app.

The sentence is composed HERE, at write time, so every client renders the
same words and a row keeps saying what it said even if a later version
would phrase it differently. The structured facts (kind, action, target,
before/after in `detail`) sit beside it for filters and tests.

Values a sentence names are the household's own labels — a merchant, a
category, an amount, a payee — never a secret: the settings entry names
the KEYS that changed and no value at all.
"""
from __future__ import annotations

import copy
import datetime as dt
import logging
import re

from ..sync import card_number
from .compat import jsonb

log = logging.getLogger("oikonome.activity")

# what the clients may filter by; the order is the order of a picker
KINDS = ("category", "split", "note", "bill", "rule", "receipt",
         "reimbursement", "business", "merchant", "account", "settings")

# a summary sentence is bounded so a pathological note or payee cannot
# make the log unreadable
SUMMARY_MAX = 300
LABEL_MAX = 120
QUOTE_MAX = 80

# rows older than this are pruned by the nightly job: "who changed this"
# is a question about the recent past, and a two-year window is the
# longest a household's memory of an edit plausibly runs
RETENTION_DAYS = 730

# what a page reads at a time
PAGE = 50
PAGE_MAX = 200


def actor_of(user) -> tuple[str | None, str]:
    """(user id, actor text) from a request's user dict, or from a bare
    address (the email-link door acts for an address, not a session)."""
    if isinstance(user, str):
        return None, user.strip().lower()[:LABEL_MAX]
    email = str(user.get("email") or "").strip()
    if user.get("script_token"):
        # current_user spells a collector as "script:<name>"; keep that
        # spelling so the row says a script did it and which one
        return None, email[:LABEL_MAX] or "script"
    uid = user.get("user_id")
    return (str(uid) if uid else None), email.lower()[:LABEL_MAX]


def _clip(s, n: int = QUOTE_MAX) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _cat(stored) -> str:
    # the category as every page names it (the clients' catLabel):
    # "TRANSPORTATION" reads "Transportation", a typed name is kept
    from .categories import display_label
    return display_label(str(stored or ""))


def _old_cat(stored) -> str:
    """How a category read in a sentence written before `_cat` named it as
    the pages do: the stored key with its underscores opened up."""
    return (str(stored or "")).replace("_", " ") or "uncategorized"


# A row with no person behind it and no script token: an operator's
# maintenance pass. It reads as a script, never as a name that belongs to
# nobody in the household, and the "Who" filter offers it as one.
MAINTENANCE = "script:maintenance"


def _shown_actor(actor: str | None, user_id) -> str:
    a = str(actor or "")
    if (user_id is None and a and "@" not in a and not a.startswith("script")
            and a != "someone"):
        return MAINTENANCE
    return a


# where a sentence names a category: after one of these, before the end of
# a clause — so a merchant label that happens to hold the same word is not
# touched
_CAT_AT = r"(→ |from | to |under |\(was |: |, )"


def money(v) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "$0.00"
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v):,.2f}"


def _mmddyy(d) -> str:
    if isinstance(d, str):
        d = d[:10]
        try:
            d = dt.date.fromisoformat(d)
        except ValueError:
            return d
    if isinstance(d, dt.datetime):
        d = d.date()
    if not isinstance(d, dt.date):
        return ""
    return d.strftime("%m/%d/%y")


def txn_label(conn, txn_id: str) -> str:
    """The transaction as a person reads it: merchant, amount, date."""
    from . import merchant_sql
    r = conn.execute(
        f"""SELECT {merchant_sql.DISPLAY_MERCHANT} AS merchant, t.name,
                   t.amount, t.date
              FROM transactions t
              {merchant_sql.MC_JOIN}
             WHERE t.id = %s""", (txn_id,)).fetchone()
    if not r:
        return "a transaction"
    who = _clip(r["merchant"] or r["name"] or "a charge", 48)
    return f"{who} {money(r['amount'])} on {_mmddyy(r['date'])}"


# ---- sentences ------------------------------------------------------------

def sentence(kind: str, action: str, label: str, detail: dict | None) -> str:
    """The words for one act. Third person, no subject — the client puts
    the actor in front. Every branch reads as "<actor> <sentence>"."""
    d = detail if isinstance(detail, dict) else {}
    before, after = d.get("before"), d.get("after")
    if kind == "category":
        if action == "cleared":
            return (f"cleared the category of {label}"
                    + (f" (was {_cat(before)})" if before else ""))
        if action == "renamed":
            return f"renamed the category {_cat(before)} to {_cat(after)}"
        if action == "bulk":
            n = d.get("count") or 0
            return (f"filed {n} transaction{'s' if n != 1 else ''} under "
                    f"{_cat(after)}")
        tail = ""
        if d.get("scope") == "all" and d.get("merchant"):
            tail = f" and taught the merchant {_clip(d['merchant'], 48)}"
        if before and before != after:
            return (f"changed the category of {label} from {_cat(before)} "
                    f"to {_cat(after)}{tail}")
        return f"filed {label} under {_cat(after)}{tail}"
    if kind == "split":
        if action == "cleared":
            return f"removed the split on {label}"
        parts = d.get("parts") or []
        words = ", ".join(f"{_cat(p.get('category'))} {money(p.get('amount'))}"
                          for p in parts[:6])
        more = f" and {len(parts) - 6} more" if len(parts) > 6 else ""
        return f"split {label} {len(parts)} ways: {words}{more}"
    if kind == "note":
        if action == "cleared":
            return f"removed the note on {label}"
        if action == "edited":
            return f"changed the note on {label} to “{_clip(after)}”"
        return f"added a note on {label}: “{_clip(after)}”"
    if kind == "bill":
        if action == "added":
            return f"added the bill {label}{_bill_facts(d)}"
        if action == "edited":
            return f"edited the bill {label}{_bill_changes(d)}"
        if action == "archived":
            return f"archived the bill {label}"
        if action == "deleted":
            return f"deleted the bill {label}"
        if action == "restored":
            return f"restored the bill {label}"
        if action == "paused":
            return f"paused the bill {label} (left out of the budget)"
        if action == "resumed":
            return f"resumed the bill {label}"
        if action == "confirmed":
            what = "paycheck" if d.get("income") else "bill"
            return f"confirmed {label} as a {what}"
        if action == "dismissed":
            return f"dismissed the offer to track {label}"
        if action == "applied":
            return f"applied the offered change to {label}"
        if action == "kept":
            return f"kept {label} as it is"
    if kind == "rule":
        if action == "set":
            n = d.get("count")
            rows = (f" ({n} row{'s' if n != 1 else ''})"
                    if isinstance(n, int) else "")
            return f"set the rule {label} → {_cat(after)}{rows}"
        if action == "undone":
            return f"undid the rule {label}"
        if action == "disabled":
            return f"turned off the rule {label}"
        if action == "enabled":
            return f"turned on the rule {label}"
        if action == "deleted":
            return f"deleted the rule {label}"
    if kind == "receipt":
        what = "check image" if d.get("receipt_kind") == "check" else "receipt"
        if action == "removed":
            return f"removed a {what} from {label}"
        # a receipt snapped before its charge, and what a person did about
        # the pairing (the matcher's own pairings are machine writes and
        # are not logged)
        if action == "snapped":
            return "snapped a receipt to match when its transaction arrives"
        if action == "matched":
            return f"matched a receipt to {label}"
        if action == "details":
            tot = d.get("total")
            amt = f" ({money(tot)})" if tot else ""
            if label and label != "a waiting receipt":
                return (f"entered the total{amt} and date of the receipt"
                        f" on {label} by hand")
            return f"entered a waiting receipt's total{amt} and date by hand"
        if action == "unmatched":
            return f"took a receipt off {label} and put it back to waiting"
        # a person's answer about two receipts read alike
        if action == "same_slip":
            return "said two receipts are the same receipt, counted once"
        if action == "two_purchases":
            return "said two receipts are two purchases, each counted"
        return f"attached a {what} to {label}"
    if kind == "reimbursement":
        if action == "flagged":
            exp = d.get("expected")
            return (f"flagged {label} as awaiting reimbursement"
                    + (f" ({money(exp)} expected)" if exp else ""))
        if action == "unflagged":
            return f"cleared the reimbursement flag on {label}"
        if action == "linked":
            n = d.get("count") or 1
            return (f"matched {label} with {n} "
                    f"repayment{'s' if n != 1 else ''}")
        if action == "unlinked":
            return f"unmatched a repayment from {label}"
    if kind == "business":
        if action == "flagged":
            return f"flagged {label} as a business expense"
        if action == "unflagged":
            return f"unflagged {label} as a business expense"
        # the answers to "is this movement recorded by hand the same money
        # as this owner transfer?" (equity.answer_owner_pairing)
        if action == "matched_transfer":
            return f"matched {label}"
        if action == "kept_apart":
            return f"kept {label} apart from bank transfers"
        if action == "removed_repeat":
            return (f"removed {label}, the same money as the transfer's "
                    "record")
        if action == "kept_as_record":
            return (f"kept {label} as the record of its transfer, removing "
                    "the one recorded from it")
        # a record kept out of capital as its row was deleted for good
        # (base.release_fronted_movements)
        if action == "kept_stopped":
            return (f"kept the {label}, not counted: its transfer is no "
                    "longer on the ledger")
    if kind == "merchant":
        if action == "renamed":
            return f"renamed the merchant {label} to {_clip(after, 48)}"
        if action == "merged":
            return f"merged the merchant {label} into {_clip(after, 48)}"
        if action == "kept_apart":
            return f"kept the merchants {label} apart"
        if action == "payee_other":
            return (f"said {label} is {_clip(after, 48)}, "
                    f"not {_clip(before, 48)}")
        if action == "payee_bank":
            return (f"said the bank is right that {label} is "
                    f"{_clip(before, 48)}")
        if action == "undone":
            return f"undid a merchant name change ({label})"
        if action == "paycheck":
            return f"counted {label} as paychecks"
        if action == "not_paycheck":
            return f"stopped counting {label} as paychecks"
        if action == "paycheck_auto":
            return f"let the rules decide whether {label} is paychecks"
    if kind == "account":
        if action == "renamed":
            return f"renamed the account {label} to {_clip(after, 48)}"
        if action == "excluded":
            return f"left the account {label} out of the budget"
        if action == "included":
            return f"put the account {label} back in the budget"
        # a bank a several-bank Plaid sign-in brought after it had answered
        # (jobs/plaid_links._note_late), and a pause of such sign-ins
        if action == "late_connected":
            return (f"connected {label}, a bank added after the sign-in "
                    "had answered")
        if action == "late_refused":
            return f"did not connect {label}: {_clip(d.get('reason'), 160)}"
        if action == "several_banks_paused":
            return ("paused linking several banks in one sign-in for a "
                    f"day: {_clip(d.get('reason'), 160)}")
    if kind == "settings":
        keys = d.get("keys") or []
        if action == "debt_plan":
            return "saved the debt payoff plan"
        if action == "starting_budget_accepted":
            return "kept the starting budget as the household's own"
        if action == "continuity_downloaded":
            return "downloaded the continuity packet"
        if action == "continuity_emailed":
            return f"emailed the continuity packet to {label}"
        if action == "tax_document_removed":
            return f"removed the stored {label}"
        if action == "tax_document_restored":
            return f"put back the stored {label}"
        if action == "tax_document_payer_renamed":
            return f"renamed the payer on the stored {label}"
        shown = ", ".join(_setting_name(k) for k in keys[:6])
        more = f" and {len(keys) - 6} more" if len(keys) > 6 else ""
        return f"changed settings: {shown}{more}"
    # a kind/action this version does not know how to phrase still logs —
    # the facts are in the row, the sentence is the plainest possible
    return f"{action} {kind} {label}".strip()


def _cadence_words(freq, interval, by_month_day=None) -> str:
    f = (freq or "").upper()
    # the bills table spells a cadence the aggregator's way (EVERY_MONTH);
    # the save door spells it MONTHLY — one word for both
    f = {"EVERY_DAY": "DAILY", "EVERY_WEEK": "WEEKLY",
         "EVERY_MONTH": "MONTHLY", "EVERY_YEAR": "YEARLY",
         "EVERY_X_DAYS": "DAILY", "EVERY_X_WEEKS": "WEEKLY",
         "EVERY_X_MONTHS": "MONTHLY", "EVERY_X_YEARS": "YEARLY"}.get(f, f)
    try:
        n = int(interval or 1)
    except (TypeError, ValueError):
        n = 1
    if f == "ENVELOPE":
        return "annual envelope" if n >= 12 else "envelope"
    if not f or f == "ONE_TIME":
        return "one-time"
    if by_month_day:
        from .budget import month_days_words, monthly_rule_days
        days = monthly_rule_days({"frequency": f, "interval": n,
                                  "byMonthDay": by_month_day})
        if days:
            times = "twice" if len(days) == 2 else f"{len(days)} times"
            return f"{times} a month ({month_days_words(days)})"
    base = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month",
            "YEARLY": "year"}.get(f, f.lower())
    if n == 1:
        return {"day": "daily", "week": "weekly", "month": "monthly",
                "year": "yearly"}.get(base, base)
    return f"every {n} {base}s"


def _bill_facts(d: dict) -> str:
    a = d.get("after") or {}
    if not isinstance(a, dict):
        return ""
    bits = []
    if a.get("amount") is not None:
        bits.append(money(a["amount"]))
    if a.get("frequency") is not None or a.get("interval") is not None:
        bits.append(_cadence_words(a.get("frequency"), a.get("interval"),
                                   a.get("by_month_day")))
    if a.get("due_on"):
        bits.append(f"due {_mmddyy(a['due_on'])}")
    return f" ({', '.join(bits)})" if bits else ""


def _bill_changes(d: dict) -> str:
    b, a = d.get("before") or {}, d.get("after") or {}
    if not isinstance(b, dict) or not isinstance(a, dict):
        return ""
    bits = []
    if b.get("amount") != a.get("amount") and a.get("amount") is not None:
        bits.append(f"amount {money(b.get('amount'))} → {money(a['amount'])}")
    if ((b.get("frequency"), b.get("interval"), b.get("by_month_day"))
            != (a.get("frequency"), a.get("interval"), a.get("by_month_day"))):
        was = _cadence_words(b.get("frequency"), b.get("interval"),
                             b.get("by_month_day"))
        now = _cadence_words(a.get("frequency"), a.get("interval"),
                             a.get("by_month_day"))
        bits.append(f"cadence {was} → {now}")
    if b.get("due_on") != a.get("due_on") and a.get("due_on"):
        bits.append(f"due {_mmddyy(b.get('due_on')) or '—'} → {_mmddyy(a['due_on'])}")
    if b.get("category") != a.get("category"):
        bits.append(f"category {_cat(b.get('category'))} → {_cat(a.get('category'))}")
    if b.get("payee") and a.get("payee") and b["payee"] != a["payee"]:
        bits.append(f"renamed from {_clip(b['payee'], 40)}")
    return f": {', '.join(bits)}" if bits else ""


_SETTING_NAMES = {
    "continuity_note": "continuity packet note",
    "continuity_for": "continuity packet recipient",
    "budget": "budget", "custom_buckets": "budget categories",
    "savings_goals": "savings goals", "excluded_accounts": "budget accounts",
    "disabled_bills": "paused bills", "occurrence_caps": "bill caps",
    "email_recipients": "email recipients", "email_hour": "email time",
    "timezone": "time zone", "llm_url": "AI backend", "smtp_host": "mail relay",
    "retirement": "retirement plan", "income_scenarios": "income scenarios",
    "debt_plan": "debt payoff plan", "home_page": "home page",
    "food_monthly": "food budget", "other_monthly": "everything-else budget",
    "budgeted_income_monthly": "plan income",
    "dynamic_variable_budget": "budget scaling",
    "checking_account_id": "primary checking", "birthdate": "birth date",
    "ss_estimates": "Social Security estimates",
    "retirement_saving": "retirement saving",
    "income_biweekly_saving": "paycheck while saving",
    "income_biweekly_not_saving": "paycheck while not saving",
    "active_scenario": "active income scenario",
    "dismissed_hints": "dismissed suggestions",
    "dismissed_health": "dismissed health checks",
    "manual_assets": "property and vehicles",
    "advisory_fees": "advisory fees",
    "advisory_fee_exempt_masks": "fee-exempt accounts",
    "investment_basis_override": "investment cost basis",
    "email_muted": "muted email recipients",
    "email_schedule": "email schedule",
    "email_send_hour_utc": "email time", "email_prefs": "email preferences",
    "merchant_logos": "merchant logos",
    "plaid_recurring": "bank-detected bills",
    "plaid_enrich_cap": "merchant lookup limit",
    "bill_detection_auto": "automatic bill detection",
    "feedback_enabled": "feedback button",
    "history_months": "history length", "setup_mode": "setup mode",
    "today_view": "Today layout", "home_web": "home page (web)",
    "budget_mode": "budget style",
    "home_mobile": "home page (phone)", "theme": "theme",
    "wizard_done": "setup finished", "wizard_steps": "setup steps",
    "biz_wizard_steps": "business setup steps",
    "ret_wizard_steps": "retirement setup steps",
    "ret_wizard_answers": "retirement setup answers",
    "timezone_adopted": "time zone", "list_versions": "saved lists",
    "llm_backends": "AI backends", "llm_model": "AI model",
    "llm_roles": "AI roles", "llm_vision_model": "AI vision model",
    "llm_extra_body": "AI options", "llm_api_key": "AI key",
    "taxdocs_allow_remote_llm": "tax documents AI",
    "smtp_port": "mail relay port", "smtp_user": "mail relay sign-in",
    "smtp_password": "mail relay password", "smtp_from": "mail sender",
    "smtp_starttls": "mail relay encryption",
}


def _setting_name(key: str) -> str:
    return _SETTING_NAMES.get(key, str(key).replace("_", " "))


# ---- writing ---------------------------------------------------------------

def bill_snapshot(row) -> dict | None:
    """The facts of a bill row the log compares: what a person would
    notice changing. None for no row."""
    if row is None:
        return None
    from .budget import monthly_rule_days
    from .compat import as_dict
    raw = as_dict(row.get("raw"))
    # the cadence lives in raw.recurrence, as the bills engine writes it;
    # the frequency column is only its alias (EVERY_X_MONTHS says "more
    # than one month" and not how many)
    rec = raw.get("recurrence")
    rec = rec if isinstance(rec, dict) else {}
    freq = rec.get("frequency") or row.get("frequency")
    interval = rec.get("interval") or 1
    if raw.get("bill_type") == "envelope" or (row.get("type") or "") == "ENVELOPE":
        freq = "ENVELOPE"
        interval = raw.get("envelope_months") or 1
    due = row.get("due_on")
    return {"payee": row.get("payee"), "amount": abs(float(row.get("amount") or 0)),
            "frequency": freq, "interval": interval,
            **({"by_month_day": monthly_rule_days(rec)}
               if monthly_rule_days(rec) else {}),
            "due_on": due.isoformat() if isinstance(due, dt.date) else due,
            "category": row.get("category"),
            "income": (row.get("type") or "").upper() == "INCOME"}


def _cut_text(v):
    """`v` with every string in it cut (sync.card_number.cut): what the
    sentence is composed from. The stored detail is cut only where it
    quotes a name (cut_names) — its ids are what the keying pass finds a
    re-id'd row by."""
    if isinstance(v, str):
        return card_number.cut(v)
    if isinstance(v, dict):
        return {k: _cut_text(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_cut_text(x) for x in v]
    return v


# The kinds whose target is a NAME — a bill's payee, a merchant's, the
# merchant a rule is keyed on — and the acts among them that name their
# subject by id instead (a merge offer kept apart, one charge's payee). Every other target is
# an id: a transaction's, an account's, which the keying pass finds a
# re-id'd row by (sync/base._MENTIONS_SQL), so it is never cut.
NAMED_TARGET_KINDS = ("bill", "merchant", "rule")
_ID_TARGET_ACTS = (("merchant", "kept_apart"),
                   # an answer about one charge's payee names the charge
                   ("merchant", "payee_other"), ("merchant", "payee_bank"))

# where a row's detail quotes a name, per kind: the bill snapshot's payee
# before and after (bill_snapshot), a merchant's or an account's name
# before and after, the merchant a category act taught
_DETAIL_NAMES = {
    "bill": (("before", "payee"), ("after", "payee")),
    "merchant": (("before",), ("after",)),
    "account": (("before",), ("after",)),
    "category": (("merchant",),),
}


def cut_names(kind, action, target, detail):
    """(target, detail) of a row with every card or account number in the
    names they hold cut (sync.card_number.cut): the target where it is a
    name (NAMED_TARGET_KINDS), the names its detail quotes (_DETAIL_NAMES).
    Ids are left as they are, the detail's `ids` and every other key
    included. Neither argument is changed; the detail returned is a copy
    when anything in it was cut. What `record` stores, and what migration
    208 made of the rows stored before it."""
    if (isinstance(target, str) and kind in NAMED_TARGET_KINDS
            and (kind, action) not in _ID_TARGET_ACTS):
        target = card_number.cut(target)
    paths = _DETAIL_NAMES.get(kind)
    if not paths or not isinstance(detail, dict):
        return target, detail
    out = None
    for path in paths:
        holder = out if out is not None else detail
        *head, leaf = path
        for k in head:
            holder = holder.get(k) if isinstance(holder, dict) else None
        if not isinstance(holder, dict) or not isinstance(holder.get(leaf), str):
            continue
        done = card_number.cut(holder[leaf])
        if done == holder[leaf]:
            continue
        if out is None:
            out = copy.deepcopy(detail)
            holder = out
            for k in head:
                holder = holder[k]
        holder[leaf] = done
    return target, (out if out is not None else detail)


# the stored rows cut_names may change: four digits in a named target or
# in a name the detail quotes — a probe; the cut decides, in Python
_NAMED_ROWS_SQL = """
    SELECT tenant_id, id, kind, action, target, detail FROM activity_log
     WHERE (kind IN ('bill', 'merchant', 'rule')
            AND NOT (kind = 'merchant' AND action = 'kept_apart')
            AND target ~ '[0-9]{4}')
        OR (jsonb_typeof(detail) = 'object' AND (
               kind = 'bill' AND (detail->'before'->>'payee' ~ '[0-9]{4}'
                                  OR detail->'after'->>'payee' ~ '[0-9]{4}')
            OR kind IN ('merchant', 'account')
               AND (detail->>'before' ~ '[0-9]{4}'
                    OR detail->>'after' ~ '[0-9]{4}')
            OR kind = 'category' AND detail->>'merchant' ~ '[0-9]{4}'))"""


def cut_stored_names(conn) -> int:
    """`cut_names` over every stored row `conn` sees: the names in a
    row's target and detail, as `record` cuts them now. Migration 206 cut
    the label and the sentence and left these. Ids stay. A row is written
    only if it still reads as it was read. Idempotent. Returns the rows
    written."""
    n = 0
    for r in conn.execute(_NAMED_ROWS_SQL).fetchall():
        detail = r["detail"]
        target, new = cut_names(r["kind"], r["action"], r["target"], detail)
        if new is not detail:
            n += conn.execute(
                "UPDATE activity_log SET target = %s, detail = %s"
                " WHERE tenant_id = %s AND id = %s"
                "   AND target IS NOT DISTINCT FROM %s AND detail = %s",
                (target, jsonb(new), r["tenant_id"], r["id"], r["target"],
                 jsonb(detail))).rowcount
        elif target != r["target"]:
            n += conn.execute(
                "UPDATE activity_log SET target = %s"
                " WHERE tenant_id = %s AND id = %s AND target = %s",
                (target, r["tenant_id"], r["id"], r["target"])).rowcount
    return n


def record(conn, user, kind: str, action: str, *, target: str | None = None,
           label: str = "", detail: dict | None = None) -> str | None:
    """Write one row. `user` is the request's user dict or a bare address.

    Never raises into the door that called it: a log that could fail the
    write it describes would make every edit slightly less reliable for
    the sake of a record of it. The failure is logged instead.

    The INSERT runs in its own savepoint. A door that holds a transaction
    and calls this inside it would otherwise be left with an aborted
    transaction after a failed INSERT that was swallowed here, and its
    COMMIT would quietly roll back the very change the log describes.
    """
    uid, actor = actor_of(user)
    if not actor:
        actor = "someone"
    # the label and the sentence are kept for years and ride the export:
    # a card or account number a payee or a file row spelled in full keeps
    # only its last four there, as on the row itself (sync.card_number)
    label = _clip(card_number.cut(label), LABEL_MAX)
    # the facts are cut before the sentence quotes them too: a quote is
    # clipped, and a number clipped mid-group no longer reads as one
    words = card_number.cut(
        sentence(kind, action, label, _cut_text(detail)))[:SUMMARY_MAX]
    # the names the row's target and detail hold are cut too; its ids stay
    target, detail = cut_names(kind, action, target, detail)
    d = copy.deepcopy(detail) if detail else None
    try:
        with conn.transaction():
            r = conn.execute(
                """INSERT INTO activity_log (actor_user_id, actor, kind, action,
                                             target, label, summary, detail)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                   RETURNING id""",
                (uid, actor, kind, action, target, label, words,
                 jsonb(d) if d is not None else None)).fetchone()
    except Exception as e:                                     # noqa: BLE001
        log.warning("activity: could not record %s/%s: %s", kind, action, e)
        return None
    rid = str(r["id"]) if r else None
    # the household's webhooks, if any, hear the same sentence — queued,
    # never sent from inside the door that made the change
    from ..notify import webhooks
    webhooks.emit(conn, "activity.logged", {
        "id": rid, "actor": actor, "kind": kind, "action": action,
        "target": target, "label": label, "summary": words, "detail": d})
    return rid


# ---- reading ---------------------------------------------------------------

def _relabel(summary: str, detail: dict | None) -> str:
    """A sentence written before categories were named as the pages name
    them reads with those names now."""
    if not summary or not isinstance(detail, dict):
        return summary
    vals = [detail.get("before"), detail.get("after")]
    # a restored entry's detail can hold any value under the name
    parts = detail.get("parts")
    vals += [p.get("category") for p in
             (parts if isinstance(parts, list) else ())
             if isinstance(p, dict)]
    for v in {str(v) for v in vals if v}:
        old, new = _old_cat(v), _cat(v)
        if old != new:
            summary = re.sub(_CAT_AT + re.escape(old) + r"(?=$|[ ),.])",
                             lambda m, n=new: m.group(1) + n, summary)
    return summary


def _row(r) -> dict:
    d = dict(r)
    d["id"] = str(d["id"])
    at = d.get("at")
    d["at"] = at.isoformat() if isinstance(at, dt.datetime) else at
    if d.get("actor_user_id") is not None:
        d["actor_user_id"] = str(d["actor_user_id"])
    from .compat import as_dict
    d["detail"] = as_dict(d.get("detail")) if d.get("detail") else None
    if d.get("kind") in ("category", "split", "rule"):
        d["summary"] = _relabel(d.get("summary") or "", d["detail"])
    d["actor"] = _shown_actor(d.get("actor"), d.get("actor_user_id"))
    return d


def list_activity(conn, *, limit: int = PAGE, before: str | None = None,
                  kind: str | None = None, actor: str | None = None,
                  target: str | None = None) -> dict:
    """Newest first. `before` is the `at` of the last row a page showed
    (an ISO timestamp): the next page is everything strictly older. Rows
    sharing a timestamp to the microsecond are ordered by id, so a page
    boundary between two such rows can drop one — a microsecond tie at a
    page edge is an acceptable price for a cursor that is one string."""
    limit = max(1, min(int(limit or PAGE), PAGE_MAX))
    where, args = [], []
    if before:
        try:
            cut = dt.datetime.fromisoformat(str(before))
        except ValueError:
            cut = None
        if cut is not None:
            where.append("at < %s")
            args.append(cut)
    if kind:
        where.append("kind = %s")
        args.append(kind)
    if actor and actor.strip().lower() == MAINTENANCE:
        # the rows _shown_actor names a maintenance script
        where.append("(actor = %s OR (actor_user_id IS NULL"
                     " AND position('@' in actor) = 0"
                     " AND actor NOT LIKE %s AND actor <> 'someone'))")
        args += [MAINTENANCE, "script%"]
    elif actor:
        where.append("actor = %s")
        args.append(actor.strip().lower())
    if target:
        where.append("target = %s")
        args.append(target)
    sql = "SELECT * FROM activity_log"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY at DESC, id DESC LIMIT %s"
    args.append(limit + 1)
    rows = conn.execute(sql, args).fetchall()
    more = len(rows) > limit
    rows = [_row(r) for r in rows[:limit]]
    actors = list(dict.fromkeys(
        _shown_actor(r["actor"], r["uid"]) for r in conn.execute(
            "SELECT actor, (array_agg(actor_user_id))[1] AS uid"
            " FROM activity_log GROUP BY actor ORDER BY max(at) DESC"
        ).fetchall()))
    return {"rows": rows, "more": more,
            "next": rows[-1]["at"] if more and rows else None,
            "actors": actors, "kinds": list(KINDS)}


def for_target(conn, target: str, limit: int = 10) -> list[dict]:
    """The history of one thing — a transaction's rows, newest first."""
    return list_activity(conn, target=target, limit=limit)["rows"]


def prune(conn, days: int = RETENTION_DAYS) -> int:
    """Drop rows older than the retention window. Nightly."""
    return conn.execute(
        "DELETE FROM activity_log WHERE at < now() - make_interval(days => %s)",
        (int(days),)).rowcount
