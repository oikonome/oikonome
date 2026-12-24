"""Transitional Jinja pages: account classification + file import (the
wizard's follow-on steps). The SPA replaces these; the routes stay thin
over web/data + sync importers.
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading as _threading
import os
import time

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Request, \
    UploadFile
from urllib.parse import quote

from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..db import tenancy
from ..envnum import env_flag
from . import demoguard, mailguard, permissions
from .security import limit
from .schemas import documented
from .schemas import exports as shapes
import datetime as _dt


from ..engine import bills, budget
from ..engine.compat import as_date, as_dict, jsonb
from ..sync import base as sync_base
from ..sync import batches, competitors, csvimport, mintimport, \
    ofximport, pdfimport, plaid, qifimport, simplefin, ynabimport

router = APIRouter()

KINDS = [("depository/checking", "checking"),
         ("depository/savings", "savings"),
         ("credit/credit card", "credit card"),
         ("investment/brokerage", "investment"),
         ("loan/", "loan")]

# CSV header auto-detection (lowercased): first match wins per field
CSV_HEADERS = {
    "date": ("date", "transaction date", "posted date", "post date"),
    "amount": ("amount", "transaction amount", "amount (usd)"),
    "name": ("description", "name", "payee", "memo", "details"),
    "merchant": ("merchant", "payee"),
    "category": ("category",),
    # some exports carry two one-sided columns instead of a signed
    # Amount — used only when no amount column matched (see _auto_map)
    "debit": ("debit", "debit amount", "withdrawal", "withdrawals",
              "money out"),
    "credit": ("credit", "credit amount", "deposit", "deposits",
               "money in"),
}


def _user():
    from .app import current_user
    return current_user


def _tpl(name: str, **ctx) -> HTMLResponse:
    from . import todayview
    return HTMLResponse(todayview._env.get_template(name).render(**ctx))


def _accounts(conn):
    return conn.execute(
        """SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask,
                  a.type || '/' || COALESCE(a.subtype,'') AS kind,
                  a.balance_current, i.institution_name
           FROM accounts a JOIN items i ON i.id = a.item_id
           ORDER BY i.institution_name, name""").fetchall()


def _connections(conn):
    """Aggregator items with health for the Accounts page (status dot,
    last successful pull, per-item sync/fix affordances)."""
    # effective status folds in webhook_status: an out-of-band ITEM webhook
    # (PENDING_EXPIRATION, revoked, error) must surface the fix/re-auth
    # door even while polling still succeeds
    # auto-removed (reaped / gone-at-Plaid) items stay
    # visible with status 'reaped' — the persistent "connection removed —
    # reconnect" state on the Accounts page. User-initiated disconnects
    # (archived, no reason) stay hidden.
    rows = conn.execute(
        """SELECT i.id, i.aggregator, i.institution_name, i.archived_reason,
                  i.institution_id, i.archived_at, i.linked_at,
                  CASE WHEN COALESCE(i.status,'') = 'archived' THEN 'reaped'
                       ELSE COALESCE(NULLIF(i.status, 'ok'),
                                     i.webhook_status, 'ok') END AS status,
                  COALESCE(i.access_token, '') = '' AS no_token,
                  -- newest successful pull, one descent of the per-item
                  -- index (the log keeps years of rows, so a join over it
                  -- grew with every sync this household ever ran)
                  (SELECT s.ran_at FROM sync_log s
                    WHERE s.item_id = i.id AND s.error IS NULL
                    ORDER BY s.ran_at DESC LIMIT 1) AS last_ok,
                  -- two different clocks, and only one of them was ever
                  -- shown: last_ok is when WE last read Plaid's copy,
                  -- bank_updated_at is when the BANK last refreshed that
                  -- copy. A quiet sync is explained by the second one.
                  i.bank_updated_at, i.bank_failed_at,
                  -- why a billed product returns nothing here (consent
                  -- never granted vs the bank cannot provide it), stamped
                  -- by the sync — the card explains a forecast with no
                  -- autopay line instead of leaving it silently absent
                  i.raw->'product_issues' AS product_issues,
                  -- the history window the Item was created with: fixed
                  -- at Plaid from then on, so a wider choice made later
                  -- only reaches it through a relink
                  i.raw->'days_requested' AS history_days,
                  -- Plaid's fleet-wide login health for the bank, cached
                  -- by the hourly sync; only a fresh reading counts — a
                  -- stale DEGRADED from a stopped sync would outlive the
                  -- outage it described
                  CASE WHEN (i.raw->'institution_health'->>'as_of')
                                ::timestamptz > now() - interval '24 hours'
                       THEN i.raw->'institution_health'->>'logins'
                  END AS institution_health,
                  (SELECT COUNT(*) FROM accounts a
                   WHERE a.item_id = i.id
                     AND a.user_removed_at IS NULL) AS accounts
           FROM items i
           -- simplefin-org = the per-institution child items that actually
           -- OWN the accounts (the 'simplefin' bridge holds only the token,
           -- no accounts). Without these the SPA couldn't match an account
           -- to its connection and mislabeled SimpleFIN accounts "Import".
           -- Coinbase only where a key is stored and pulled with: a
           -- script feeds the others, and says its own health
           WHERE (i.aggregator IN ('plaid','simplefin','simplefin-org','mx')
                  OR (i.aggregator = 'coinbase'
                      AND COALESCE(i.access_token, '') != ''))
             AND (COALESCE(i.status,'') != 'archived'
                  OR i.archived_reason IN ('auto-reap','plaid-gone','sub-ended'))
           ORDER BY i.institution_name, i.id""").fetchall()
    # What the status MEANS, decided once here rather than by each client
    # re-deriving it from a raw Plaid code. Treating every non-'ok' status
    # identically — red, "sync failing", and a re-auth button — is wrong
    # for an institution outage: update mode cannot fix a bank that is
    # down, so the button looks like it works and teaches people the
    # warning is noise.
    # A product this instance or plan does not ask for is not missing: its
    # grant session would not ask for it either, so the button beside the
    # note could never clear it. The stored reason waits on the item for
    # the day the product is asked for again.
    asked = set(plaid.extra_products(conn)) if any(
        r["product_issues"] for r in rows) else set()
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d["product_issues"], dict):
            d["product_issues"] = {k: v for k, v in d["product_issues"].items()
                                   if k in asked} or None
        d["status_kind"] = _feed_status_kind(d)
        # A bank an export brought back has no credential here: no poll
        # clears that and update mode has nothing to sign in with, so it is
        # answered like a removed one, by a fresh link, which takes its
        # accounts over. Only for Plaid: that link is a Plaid one.
        if d.pop("no_token") and d["status"] == "restored" \
                and d["aggregator"] == "plaid":
            d["status_kind"] = "gone"
        # the window as the choice it came from (1/3/6/12 months, None for
        # everything); only a Plaid Item carries one
        days = d.pop("history_days", None)
        d["history_months"] = (plaid.history_months_from_days(days)
                               if d.get("aggregator") == "plaid" else None)
        out.append(d)
    _mark_attention(out)
    from ..sync import adopt
    lost = adopt.lost_changes(conn)
    for d in out:
        d["repair_text"] = _repair_text(d) or (
            _lost_text(lost[d["id"]]) if d["id"] in lost
            and d["status_kind"] != "gone" else None)
        d.pop("linked_at", None)
    return out


# How long a feed other than Plaid may go unanswered and still be called a
# passing outage.
FEED_OUTAGE_DAYS = 3


def _feed_status_kind(d: dict) -> str:
    """plaid.status_kind, for every feed. SimpleFIN, MX and Coinbase store
    only the class of the error, which cannot tell a bridge that is down
    from one that has stopped serving this household for good (a lapsed
    SimpleFIN subscription answers with an error too). So an outage with no
    good pull for FEED_OUTAGE_DAYS stops being called one."""
    status = d.get("status") or ""
    kind = plaid.status_kind(status)
    if d["aggregator"] == "plaid" or not status.startswith("error:"):
        return kind
    if d["aggregator"] == "coinbase" and status == "error:RuntimeError":
        # its retries ran out, or a price was missing
        kind = "retrying"
    if kind == "retrying":
        since = d.get("last_ok") or d["linked_at"]
        if _dt.datetime.now(_dt.timezone.utc) - since \
                > _dt.timedelta(days=FEED_OUTAGE_DAYS):
            return "attention"
    return kind


def _repair_text(d: dict) -> str | None:
    """What the owner does about a connection whose row has no button for
    it. A Plaid bank has one; the others are repaired where their keys are,
    in the words the alert mail uses (link_alert.way_back)."""
    agg = d["aggregator"]
    if agg == "plaid":
        return None
    from ..jobs import link_alert
    if d["status"] == "restored":
        if env_flag("OIKONOME_HOSTED"):
            return ("Its history came with the export; its connection did "
                    "not. Link the bank again from Connect a bank, and its "
                    "accounts carry over.")
        if agg == "mx":
            return ("Its history came with the export; its sign-in did not. "
                    "Save your MX client_id and API key under "
                    f"{link_alert.SOURCES} → MX if they are not there, then "
                    "link the bank again.")
        return ("Its history came with the export; its access token did "
                "not. " + link_alert.way_back("restored", agg))
    return (link_alert.way_back(d["status"], agg)
            if d["needs_attention"] else None)


def _lost_text(n: int) -> str:
    """What the owner of a bank connected again is told when the bank
    changed charges that nothing here could be matched to."""
    changes, they = (("1 change", "it was") if n == 1
                     else (f"{n} changes", "they were"))
    return (f"This bank made {changes} to older charges that match nothing "
            f"in your restored history, so {they} not applied. Compare the "
            "older months with your bank's statements.")


def _same_bank(a: dict, b: dict) -> bool:
    """Two connections to one institution: the aggregator's institution id
    when both carry one, the name otherwise (case and spacing aside)."""
    if a.get("institution_id") and b.get("institution_id"):
        return a["institution_id"] == b["institution_id"]
    na = " ".join(str(a.get("institution_name") or "").lower().split())
    nb = " ".join(str(b.get("institution_name") or "").lower().split())
    return bool(na) and na == nb


_FEED_NAMES = {"plaid": "Plaid", "simplefin-org": "SimpleFIN", "mx": "MX"}


def _kept_out_banks(conn) -> list[dict]:
    """simplefin.kept_out_banks, each with the sentence that has to be
    answered first when the same bank is connected another way: added back
    beside it, every account of the bank would be held twice."""
    banks = simplefin.kept_out_banks(conn)
    if not banks:
        return []
    live = conn.execute(
        "SELECT aggregator, institution_name FROM items "
        "WHERE aggregator = ANY(%s) "
        "AND COALESCE(status,'') NOT IN ('archived', 'restored') "
        "ORDER BY id", (list(_FEED_NAMES),)).fetchall()
    for b in banks:
        twin = next((r for r in live if _same_bank(b, r)), None)
        b["already_connected"] = twin and (
            f"{b['institution_name']} is also connected through "
            f"{_FEED_NAMES[twin['aggregator']]}. Added back, its accounts "
            "would be here twice and their balances counted twice.")
        if twin:
            continue
        # SimpleFIN sends no institution id and names a bank its own way
        # ("Acme" for "Acme Bank, N.A."), so no match proves nothing: with
        # any bank connected another way, the owner is asked to look
        others = list(dict.fromkeys(
            r["institution_name"] for r in live
            if r["aggregator"] != "simplefin-org" and r["institution_name"]))
        if others:
            more = len(others) - 3
            names = ", ".join(others[:3]) + (
                f" and {more} more" if more > 0 else "")
            b["already_connected"] = (
                f"Check that {b['institution_name']} is not already "
                f"connected under another name ({names}). If it is, its "
                "accounts would be here twice and their balances counted "
                "twice.")
    return banks


def _mark_attention(rows: list[dict]) -> None:
    """Which connections need a person's hand — decided here, once, for
    the header chip, the Settings row and the phone alike
    (specs/settings-status-lines.md).

    A connection the bank feed removed is work only until the household
    links that bank again: once a live link to the same institution
    exists, the old one is history. It stops counting and says what
    happened to it, once, beside a forget button. One restored from an
    export is not history while accounts are still under it: another login
    at that bank being linked again did not take those over (the link that
    does moves them, sync/adopt)."""
    live = [r for r in rows if r["status_kind"] != "gone"]
    for r in rows:
        gone = r["status_kind"] == "gone"
        restored = r["status"] == "restored"
        r["replaced"] = (gone and not (restored and r["accounts"])
                         and any(_same_bank(r, o) for o in live))
        r["needs_attention"] = (r["status_kind"] in ("reauth", "gone",
                                                     "attention")
                                and not r["replaced"])
        r["removed_text"] = None
        if r["replaced"]:
            when = r.get("archived_at") or r.get("last_ok")
            day = (f" on {when.strftime('%m/%d/%y')}"
                   if isinstance(when, _dt.datetime) else "")
            r["removed_text"] = ("restored from an export — replaced"
                                 if restored else
                                 f"removed by the bank feed{day} — replaced")
        r.pop("institution_id", None)
        r.pop("archived_at", None)


@router.get("/accounts")
def accounts_page(user: dict = Depends(_user()), msg: str = ""):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/accounts" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


def _account_type_or_400(typ: str) -> None:
    """The JSON doors' vocabulary: the type drives the spend universe and
    the net-worth grouping, so any other string drops the account out of
    every aggregate, pinned there by type_user_set."""
    if typ not in ("depository", "credit", "investment", "loan", "other"):
        raise HTTPException(400, "unknown account type")


@router.post("/accounts/classify")
def classify(user: dict = Depends(_user()), account_id: str = Form(...),
             kind: str = Form(...), primary_checking: str = Form("")):
    typ, _, sub = kind.partition("/")
    _account_type_or_400(typ)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        # the legacy form door, same rules as /api/accounts/classify: one
        # transaction, the account row locked, and forecast.pin_refusal
        # read on the type this save writes
        with budget.account_config_txn(conn) as cfg:
            row = conn.execute(
                "SELECT entity_id FROM accounts WHERE id=%s FOR UPDATE",
                (account_id,)).fetchone()
            if row is None:
                return RedirectResponse("/accounts?msg=account+not+found",
                                        status_code=303)
            # the one rule every pin door answers with
            if primary_checking:
                from ..engine import forecast as _forecast
                why = _forecast.pin_refusal_as(conn, cfg, account_id, typ)
                if why:
                    return RedirectResponse("/accounts?msg=" + quote(why),
                                            status_code=303)
            # the same door the API's classify uses: pins the type AND
            # re-signs a SimpleFIN balance when the kind crosses into or out
            # of debt — a bare UPDATE would leave the bank's sign until the next pull
            sync_base.mark_type_user_set(conn, account_id, typ, sub or None)
            if primary_checking:
                cfg["checking_account_id"] = account_id
            elif cfg.get("checking_account_id") == account_id:
                cfg.pop("checking_account_id")
    finally:
        conn.close()
    return RedirectResponse("/accounts", status_code=303)


@router.post("/accounts/simplefin")
def connect_simplefin(user: dict = Depends(_user()),
                      simplefin_token: str = Form(...)):
    """Connect (or retry) a SimpleFIN bank feed after setup — the wizard is
    one-shot, so this is the only post-setup path."""
    demoguard.deny(user)
    from .api import _no_byo_on_hosted
    _no_byo_on_hosted()
    import urllib.parse as _u

    from ..sync.base import tenant_sync_lock
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
      with tenant_sync_lock(conn, user["tenant_id"]) as held:
        if not held:
            return RedirectResponse(
                "/accounts?msg=" + _u.quote("A sync is already running — "
                                            "give it a moment."),
                status_code=303)
        from . import setup as _setup
        try:
            r = _setup.connect_simplefin(conn, simplefin_token)
            msg = (f"Bank connected — {r.get('accounts', 0)} accounts, "
                   f"{r.get('transactions', 0)} transactions pulled.")
        except _setup.SimplefinFirstPullFailed:
            import logging
            logging.getLogger("oikonome.simplefin").exception(
                "simplefin first pull failed")
            msg = _setup.SIMPLEFIN_PULL_RETRYING
        except Exception:  # noqa: BLE001 — show, don't 500
            import logging
            logging.getLogger("oikonome.simplefin").exception(
                "simplefin connect failed")
            msg = ("Connection failed — check the token (one-time use, "
                   "unexpired) and try again.")
    finally:
        conn.close()
    return RedirectResponse("/accounts?msg=" + _u.quote(msg),
                            status_code=303)


@router.post("/accounts/add")
def add_account(user: dict = Depends(_user()), name: str = Form(...),
                kind: str = Form("depository/checking"),
                balance: str = Form("")):
    """Manual account for CSV/OFX-only setups (no aggregator item exists).
    Starting balance defaults to 0 — a NULL balance would file the brand-
    new account under 'archived/closed' and make the cash runway scream
    'out of money' on day one."""
    from .api import _merchant_name_or_400
    from .bulk_import import create_manual_account
    # the JSON door's rule: a bounded name, its full card number cut to the
    # last four in the stored name; the id is opaque, never the name
    name = name.strip()
    _merchant_name_or_400("name", name)
    typ, _, sub = kind.partition("/")
    _account_type_or_400(typ)
    import math
    from .api import _MONEY_MAX, _typed_money
    try:
        bal = _typed_money(balance)
        # past _MONEY_MAX a balance is finite alone but overflows totals
        if not math.isfinite(bal) or abs(bal) > _MONEY_MAX:
            bal = 0.0
    except ValueError:
        bal = 0.0
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        # a second account of the same name is a second account, as the
        # JSON door makes it: the id is minted under the account lock
        create_manual_account(conn, name, typ, sub or None, bal)
    finally:
        conn.close()
    return RedirectResponse("/accounts", status_code=303)


@router.get("/alerts")
def alerts_page(user: dict = Depends(_user())):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/alerts", status_code=303)


def _csv_cell(v):
    """CSV-safe cell. JSONB columns come back as dict/list; DictWriter's
    str() would write the Python repr (single quotes) which json.loads on
    the restore side rejects. Serialize real JSON so it round-trips."""
    if isinstance(v, (dict, list)):
        import json as _j
        from .api import _csv_piece_safe
        # a JSON cell is text a spreadsheet splits like any other; a list
        # of ids (a uuid[] column: receipts.not_same_slip) as strings
        return _csv_piece_safe(_j.dumps(v, default=str))
    # Spreadsheet formula injection: a cell beginning = + - @ — with or
    # without an invisible character in front of it (tab, CR, LF, BOM,
    # space) — is prefixed with a quote so Excel/Calc treat it as text.
    # payee / merchant_name / Amazon order titles are counterparty-
    # controlled and ride this full-data export. Delegated to api._csv_safe:
    # one rule.
    # …and a piece after a ';', a tab or a line break is guarded the same
    # way (api._csv_piece_safe), as every other CSV writer here does: a
    # ';'-locale spreadsheet reads that piece as a cell of its own.
    if isinstance(v, str):
        from .api import _csv_piece_safe, _csv_safe
        return _csv_piece_safe(_csv_safe(v))
    # Receipt images are BYTEA — base64 in the CSV (restore
    # decodes); str() on bytes would write the Python repr and destroy them
    if isinstance(v, (bytes, memoryview)):
        import base64 as _b64
        return _b64.b64encode(bytes(v)).decode()
    return v


def _tenant_count() -> int:
    """Tenants on this instance (control plane, no RLS — needs the admin
    connection, same DSN pg_dump itself uses below). Module-level so tests
    can model a true single-tenant box against the shared multi-tenant
    test database."""
    from ..db import tenancy as _tenancy
    conn = _tenancy.admin_connect()
    try:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM tenants").fetchone()["n"]
    finally:
        conn.close()


# ---- one-shot export tickets -------------------------------------------
# The two data doors below must not be plain GETs on the session cookie.
# That cookie is SameSite=Lax, and Lax cookies DO ride a top-level
# cross-site GET — so `<a href="https://<instance>/export">` on any page
# the signed-in owner visits would drop the household ZIP (receipt images
# included) into their Downloads, and on a single-tenant self-host the
# whole pg_dump. The origin-check middleware only wraps write methods, so
# nothing there stands in the way. The credential bundle next door demands
# password + live TOTP; the data door needs no less.
#
# Downloads still want a GET (browsers save a navigation, and the mobile
# app fetches a URL), so the shape is: POST /api/export/token steps up exactly
# like the connections bundle and mints a one-shot ticket; the GET redeems
# it within a minute. The ticket is a bearer credential like the passkey
# step-up ticket, so it lives the same way: sha256 at rest, bound to the
# user, deleted on read.
EXPORT_TICKET_TTL = _dt.timedelta(seconds=60)
_EXPORT_KINDS = ("zip", "dump", "continuity")


def _mint_export_ticket(user_id, kind: str) -> str:
    import hashlib
    import secrets

    from .app import _control_conn
    ticket = "oikx-" + secrets.token_urlsafe(24)
    with _control_conn() as conn:
        conn.execute(
            """INSERT INTO webauthn_challenges (purpose, user_id, challenge,
                                                expires_at)
               VALUES (%s, %s, %s, %s)""",
            (f"export-ticket:{kind}", user_id,
             hashlib.sha256(ticket.encode()).hexdigest(),
             _dt.datetime.now(_dt.timezone.utc) + EXPORT_TICKET_TTL))
        conn.execute("DELETE FROM webauthn_challenges WHERE expires_at < now()")
    return ticket


def _redeem_export_ticket(user_id, kind: str, ticket: str) -> None:
    """Burn the ticket or refuse the download. Deleting on read is what
    makes it single-use — a leaked URL replays to nothing."""
    import hashlib

    from .app import _control_conn
    # 403, not 401: a page-route 401 bounces to /login, which would tell a
    # signed-in owner nothing about what actually happened
    if not ticket or not ticket.startswith("oikx-"):
        raise HTTPException(403, "export_ticket_required: POST "
                                 "/api/export/token with your password first")
    with _control_conn() as conn:
        row = conn.execute(
            """DELETE FROM webauthn_challenges
               WHERE purpose = %s AND user_id = %s AND challenge = %s
                 AND expires_at > now()
               RETURNING id""",
            (f"export-ticket:{kind}", user_id,
             hashlib.sha256(ticket.encode()).hexdigest())).fetchone()
    if row is None:
        raise HTTPException(403, "export ticket expired or already used — "
                                 "request the download again")


def _export_ticket_live(user_id, kind: str, ticket: str) -> None:
    """The same refusal _redeem_export_ticket gives, without burning the
    ticket: the precheck door asks it, so a refusal is shown in the app
    before the browser navigates to the download."""
    import hashlib

    from .app import _control_conn
    if not ticket or not ticket.startswith("oikx-"):
        raise HTTPException(403, "export_ticket_required: POST "
                                 "/api/export/token with your password first")
    with _control_conn() as conn:
        row = conn.execute(
            """SELECT 1 FROM webauthn_challenges
               WHERE purpose = %s AND user_id = %s AND challenge = %s
                 AND expires_at > now()""",
            (f"export-ticket:{kind}", user_id,
             hashlib.sha256(ticket.encode()).hexdigest())).fetchone()
    if row is None:
        raise HTTPException(403, "export ticket expired or already used — "
                                 "request the download again")


SHARED_EXPORT_DENIED = ("This is a shared demonstration login — the "
                        "full export carries every member's address, so "
                        "it is not available to it")


@router.post("/api/export/token")
@documented(response=shapes.ExportTicket, body=shapes.ExportTicketAsk)
def export_token(user: dict = Depends(_user()), body: dict = Body(...)):
    """Re-prove identity and mint the one-shot ticket that GET /export or
    /export/dump will redeem. Same proof the connections bundle demands —
    a FRESH elevation (seconds old), or the legacy in-body password (+ a
    live code on a TOTP account): a stolen cookie alone must not walk off
    with the household's data either, and everything leaves through this
    door, so a proof given minutes ago for something else is too stale."""
    from .app import _require_elevation
    kind = str(body.get("kind") or "zip")
    if kind not in _EXPORT_KINDS:
        raise HTTPException(400, "kind must be zip or dump")
    if kind in ("dump", "continuity") and user["role"] != "owner":
        raise HTTPException(403, "owner only")
    if kind in ("zip", "dump") and demoguard.people_hidden(user):
        # the archive carries every member's address — in the settings, the
        # activity log, the invites — which the shared demonstration login
        # is shown nowhere else. Refused before the ticket.
        raise HTTPException(403, SHARED_EXPORT_DENIED)
    if kind == "dump":
        # the dump is the whole database, not the household's view of it —
        # on a demo instance its printed login would hand every visitor the
        # instance's password hashes and sessions. Refused before the ticket.
        demoguard.deny(user)
    _require_elevation(user, fresh_seconds=60,
                       password=str(body.get("password") or ""),
                       totp_code=str(body.get("totp_code") or ""),
                       recovery_code=str(body.get("recovery_code") or ""))
    ticket = _mint_export_ticket(user["user_id"], kind)
    path = {"dump": "/export/dump",
            "continuity": "/export/continuity"}.get(kind, "/export")
    return {"ok": True, "token": ticket,
            "url": f"{path}?t={quote(ticket)}",
            "expires_in": int(EXPORT_TICKET_TTL.total_seconds())}


def _dsn_without_password(dsn: str) -> tuple[str, dict]:
    """`dsn` with its password taken out, and the environment to run a
    libpq client with so it still signs in. A process's command line is
    readable by every account on the host (ps, /proc/<pid>/cmdline), so a
    password must never be on one; libpq reads PGPASSWORD from the
    environment instead, which only the process's own user can see."""
    import os
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    params = conninfo_to_dict(dsn)
    password = params.pop("password", None)
    env = dict(os.environ)
    if password is not None:
        env["PGPASSWORD"] = str(password)
    return make_conninfo(**params), env


def _dump_gates(user: dict) -> None:
    """Every refusal the database dump gives before its ticket is
    redeemed, shared with the precheck door."""
    import shutil
    if user["role"] != "owner":
        raise HTTPException(403, "owner only")
    # a ticket minted before the instance became a demo must not open it
    demoguard.deny(user)
    if demoguard.people_hidden(user):
        raise HTTPException(403, SHARED_EXPORT_DENIED)
    # HOSTED gate: pg_dump bypasses RLS and dumps EVERY
    # tenant's rows (incl. password hashes + encrypted secrets). Safe on a
    # single-tenant self-hosted box; on the shared hosted DB an owner would
    # download every household's data. Blocked there — hosted export is the
    # per-tenant CSV/restore ZIP only.
    if env_flag("OIKONOME_HOSTED"):
        raise HTTPException(
            403, "the full database dump is a self-hosted feature; use the "
                 "CSV export for a per-account copy of your data")
    # The HOSTED flag is an operator PROMISE, not a fact
    # about the data — a multi-tenant instance without the flag would still
    # hand any single owner every household's rows. Gate on the actual
    # tenant count too; single-tenant self-host (the supported dump case)
    # is unchanged.
    if _tenant_count() > 1:
        raise HTTPException(
            403, "this instance has more than one tenant — the full "
                 "database dump would include every household's data; use "
                 "the CSV export for a copy of your own")
    if shutil.which("pg_dump") is None:
        raise HTTPException(500, "pg_dump not available in this image — "
                                 "upgrade the instance (git pull + install)")


@router.get("/export/dump")
def export_dump(user: dict = Depends(_user()), t: str = ""):
    """Exact-fidelity database dump (pg_dump, plain SQL, gzipped) — the
    SAME format the manager's backups produce, so `./oikonome.sh restore
    <file>` consumes it directly. Owner-only: the dump is the whole
    instance, not one user's view. Restore stays in the manager on purpose
    (confirm-gated, stops the app first)."""
    import datetime as _dt2
    import subprocess
    import zlib

    from fastapi.responses import StreamingResponse


    from ..db import tenancy as _tenancy
    _dump_gates(user)
    # last, so a refused gate above does not burn the ticket
    _redeem_export_ticket(user["user_id"], "dump", t)
    stamp = f"{_dt2.datetime.now():%Y%m%d-%H%M%S}"

    def stream():
        import threading
        dsn, env = _dsn_without_password(_tenancy.ADMIN_DSN)
        proc = subprocess.Popen(
            ["pg_dump", "--dbname", dsn, "--no-owner"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        # drain stderr in a thread — pg_dump warnings past the ~64KB pipe
        # buffer would otherwise block its stdout and hang the stream
        errbuf: list[bytes] = []
        errt = threading.Thread(
            target=lambda: errbuf.append(proc.stderr.read() if proc.stderr
                                         else b""), daemon=True)
        errt.start()
        gz = zlib.compressobj(wbits=31)          # gzip container
        try:
            # not `assert` — python -O strips asserts, turning a narrowing
            # aid into an AttributeError inside a streaming response
            if proc.stdout is None:
                raise RuntimeError("pg_dump produced no stdout pipe")
            while chunk := proc.stdout.read(64 * 1024):
                if out := gz.compress(chunk):
                    yield out
            # verify success BEFORE flushing the gzip trailer, so a failed
            # dump never looks like a complete file
            rc = proc.wait(timeout=60)
            errt.join(timeout=5)
            if rc != 0:
                raise RuntimeError(
                    "pg_dump failed: "
                    + (b"".join(errbuf)[:400]).decode(errors="replace"))
            yield gz.flush()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)             # reap — no zombie

    return StreamingResponse(
        stream(), media_type="application/gzip",
        # the whole instance in one file: no HTTP cache may keep a copy
        headers={"Content-Disposition":
                 f'attachment; filename="oikonome-{stamp}.sql.gz"',
                 "Cache-Control": "no-store"})


# /export table membership is SCHEMA-DRIVEN: every RLS-enabled tenant_id
# table travels unless it is on EXPORT_SKIP — the same discovery the
# portable archive uses (tenant_export.rls_tenant_tables). A hand-
# maintained include-list fails silently: a table promised elsewhere in
# the codebase can be missing here for as long as nobody exports it and
# looks. A new domain table exports by default; forgetting is not
# possible, only deliberately skipping is — each skip states its reason,
# mirroring test_tenant_table_coverage's doctrine.
EXPORT_SKIP = {
    "tenant_keys",       # envelope key material — secret, never travels
    "txn_id_keys",       # the secret file-row ids are keyed under — never travels
    "import_staging",    # import scratch
    # which transactions last wrote the dated ledger: cache bookkeeping,
    # meaningless on another instance
    "ledger_writes",
    # a folder import's frozen plan and the files it has not reached yet:
    # import scratch and job bookkeeping, never the household's data
    "bulk_import_jobs",
    "bulk_import_files",
    "job_progress",      # job bookkeeping
    "job_runs",          # job bookkeeping / heartbeats
    "feedback_reports",  # operational ring buffer (may embed log lines)
    "sync_log",          # sync history (may embed provider error text)
    "script_heartbeats",  # collector liveness, meaningless off-instance
    # the assistant's question-and-answer log: a conversation held on this
    # instance, not the books — the figures in it are the ledger's own
    "assistant_turns",
    # a merchant-wide category write's held undo: a week of scratch that
    # only means anything to the instance that issued its reference
    "category_undo",
    # what the cash forecast learned from history, per day: derived from
    # the ledger the export carries, recomputed by the first build after
    # a restore
    "forecast_learned",
    # learned categorizer overlay — a binary model artifact, not user-
    # legible data; derived from merchant_categories (which exports fully)
    # and retrained nightly, so the export carries the source, not the cache
    "categorizer_model",
    # account_adoptions is NOT skipped: a file row keeps the id its account
    # had when it was imported, and the old->new pairs are how a later
    # re-import finds it. A restore loads only that lineage, reconciled, so
    # the destination is never told to drop a backfill it has not held.
    # Outbound webhooks and their outbox. A receiver URL is a credential in
    # its own right — a Home Assistant webhook id or a chat incoming-webhook
    # URL lets whoever holds it trigger the automation or post to the
    # channel — and a delivery's payload is a copy of the ledger. Neither
    # travels (and restore would not load them: a destination must not
    # start posting a household's books to a URL its operator never saw).
    # tenant_export.ARCHIVE_TABLE_SKIP names the same two.
    "webhooks",
    "webhook_deliveries",
    # the household's Plaid user: an id at Plaid tied to THIS instance's
    # client keys, meaningless (and never valid) under another's; a
    # restored household gets a new one the first time it links a bank
    "plaid_users",
}

# PRESENTATION only — a human-friendly file order for the ZIP and its
# README. Membership never depends on this list; discovered tables it
# doesn't name simply follow it alphabetically.
_EXPORT_ORDER = ["items", "accounts", "transactions", "bills",
                 "bill_proposals", "reimbursements", "reimburse_flags",
                 "business_flags",
                 "manual_categories", "alerts_log", "import_batches",
                 "liabilities", "holdings", "crypto_holdings",
                 "networth_recorded", "networth_snapshot",
                 "income_annual", "income_documents",
                 "merchant_canonical", "merchant_renames",
                 "merchant_categories", "merchant_merge_proposals",
                 "amazon_orders", "amazon_matches", "amazon_summaries",
                 "business_entity", "entity_membership", "equity_movement",
                 "business_txn_class", "compliance_obligation", "mileage_log",
                 "vendor_1099", "transaction_notes", "payee_answers",
                 "transaction_splits",
                 "activity_log",
                 "account_links",
                 "receipts", "receipt_items",
                 "budget_snapshots",
                 "tenant_settings"]


@router.get("/export")
def export_data(user: dict = Depends(_user()), t: str = ""):
    """Full-data export: one ZIP of CSVs — data portability (self↔hosted
    migration, CCPA). Streams the tenant's own rows only (RLS). Redeems
    the one-shot ticket POST /api/export/token minted (see the note above
    _mint_export_ticket for why a bare cookie is not enough).

    Owner-only, stated here as well as on the ticket door. A member cannot
    mint a ticket, so this is belt to that brace — but a GET never passes
    the write gate that carries the rest of the role policy, and a download
    door that reads its own authorization is one that stays right when the
    ticket flow is next rearranged."""
    if user["role"] != "owner":
        raise HTTPException(403, "owner only")
    if demoguard.people_hidden(user):
        raise HTTPException(403, SHARED_EXPORT_DENIED)
    _redeem_export_ticket(user["user_id"], "zip", t)

    import os as _os
    import tempfile as _tf

    from fastapi.responses import StreamingResponse

    from ..sync import export as _export
    # Built on disk and streamed back — the archive carries receipt
    # images, so holding it as a bytes object would be the process's
    # biggest allocation. The file is UNLINKED as soon as it is reopened
    # for streaming: the inode lives until the handle closes, so an
    # interrupted download (a phone backgrounding mid-transfer) can never
    # leave a household's full ledger behind on disk — a background-task
    # cleanup would only run after a COMPLETE send.
    tmp = _tf.NamedTemporaryFile(prefix="oik-export-", suffix=".zip",
                                 delete=False)
    conn = tenancy.tenant_connect(user["tenant_id"])
    warnings: list[str] = []
    try:
        _export.build_zip(conn, out=tmp, warnings=warnings)
        tmp.close()
        fh = open(tmp.name, "rb")
    except BaseException:
        tmp.close()
        _os.unlink(tmp.name)
        raise
    else:
        # what this export found, for a client that downloaded by
        # navigation (or through a file API) and so never sees a header:
        # GET /api/export/last answers it after the download
        try:
            import json as _json

            from ..engine import alerts as _alerts
            _alerts.heartbeat(conn, EXPORT_LAST_JOB, _json.dumps(warnings))
        except Exception:                                 # noqa: BLE001
            logging.getLogger(__name__).warning(
                "export: could not record its warnings",
                        exc_info=True)
    finally:
        conn.close()
    _os.unlink(tmp.name)

    def _stream():
        try:
            while True:
                chunk = fh.read(1 << 16)
                if not chunk:
                    break
                yield chunk
        finally:
            fh.close()
    # the household's whole ledger: no HTTP cache may keep a copy (the
    # middleware says the same; stated here so the download is right on
    # its own, as the continuity packet is)
    headers = {"Content-Disposition":
               'attachment; filename="oikonome-export.zip"',
               "Cache-Control": "no-store"}
    if warnings:
        # An archive a restore would refuse is still the household's copy,
        # so it downloads; the reasons ride a header (the body is the ZIP
        # itself, and the same text is in its RESTORE-NOTE.txt). JSON with
        # every non-ASCII character escaped, since a header is Latin-1.
        import json as _json
        headers[EXPORT_WARNINGS_HEADER] = _json.dumps(warnings)
    return StreamingResponse(
        _stream(), media_type="application/zip", headers=headers)


# the header the full-data export names what a restore would refuse in
EXPORT_WARNINGS_HEADER = "X-Oikonome-Export-Warnings"
# the job_runs row the last full-data export's warnings are kept under
EXPORT_LAST_JOB = "export-zip"


@router.get("/api/export/last")
@documented(response=shapes.ExportLast)
def export_last(user: dict = Depends(_user())):
    """What the household's most recent full-data export found: when it
    was built and what a restore would refuse in it. A browser download is
    a navigation and the phone saves through a file API, so neither can
    read the download's own header; the client asks here once the
    download is done. `at` is null when no export has been built.

    {"at": ISO-8601 | null, "warnings": [str, ...]}"""
    if user["role"] != "owner":
        raise HTTPException(403, "owner only")
    import json as _json
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        row = conn.execute("SELECT ran_at, note FROM job_runs WHERE job=%s",
                           (EXPORT_LAST_JOB,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"at": None, "warnings": []}
    try:
        got = _json.loads(row["note"] or "[]")
    except ValueError:
        got = []
    return {"at": row["ran_at"].isoformat(),
            "warnings": [str(w) for w in got] if isinstance(got, list)
            else []}


@router.get("/api/export/precheck")
def export_precheck(user: dict = Depends(_user()), kind: str = "zip",
                    t: str = ""):
    """Would the download this ticket opens be refused? The browser saves
    an export by navigating to it, so a refusal there replaces the app
    with a bare error page; the client asks here first and shows the
    refusal where the person clicked. Runs every check the download runs
    before it builds anything — the role, the shared-login rules, the
    dump's instance gates, the ticket itself — and never spends the
    ticket. 204 when the download would start; the download's own error
    otherwise."""
    if kind not in _EXPORT_KINDS:
        raise HTTPException(400, "kind must be zip or dump")
    if kind == "dump":
        _dump_gates(user)
    else:
        if user["role"] != "owner":
            raise HTTPException(403, "owner only")
        if kind == "zip" and demoguard.people_hidden(user):
            raise HTTPException(403, SHARED_EXPORT_DENIED)
    _export_ticket_live(user["user_id"], kind, t)
    return Response(status_code=204)


@router.get("/export/continuity")
def export_continuity(user: dict = Depends(_user()), t: str = ""):
    """The continuity packet: the household's accounts, bills, income and
    businesses as one PDF a survivor can read cold (engine/continuity).
    It carries no credential, but it is the whole shape of the money, so
    it leaves through the same door as the ZIP — owner only, a one-shot
    ticket minted after a FRESH elevation."""
    if user["role"] != "owner":
        raise HTTPException(403, "owner only")
    _redeem_export_ticket(user["user_id"], "continuity", t)
    from fastapi.responses import Response

    from ..engine import activity as _activity
    pdf, name = _continuity_pdf(user)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        _activity.record(conn, user, "settings", "continuity_downloaded")
    finally:
        conn.close()
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{name}"',
                             "Cache-Control": "no-store"})


def _continuity_pdf(user: dict) -> tuple[bytes, str]:
    """Build the packet for this household: (pdf bytes, filename). Shared
    by the download and the emailed copy so both print the same page."""
    import os as _os

    from .app import _control_conn
    from ..engine import continuity
    with _control_conn() as cc:
        members = [dict(r) for r in cc.execute(
            "SELECT email, role FROM users WHERE tenant_id = %s "
            "ORDER BY created_at", (user["tenant_id"],)).fetchall()]
    # the packet prints every member's address and the owner's note; the
    # shared demonstration login is shown neither, as on /api/continuity
    mine = set(demoguard.own_addresses_only(
        user, [m["email"] for m in members]))
    members = [m for m in members if m["email"] in mine]
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        packet = continuity.gather(
            conn, members=members,
            base_url=_os.environ.get("OIKONOME_BASE_URL", ""))
    finally:
        conn.close()
    if demoguard.people_hidden(user):
        packet["note"], packet["prepared_for"] = "", ""
    return (continuity.render_pdf(packet),
            continuity.filename(packet["generated_date"]))


@router.get("/settings")
def settings_page(user: dict = Depends(_user()), msg: str = ""):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/settings" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


@router.post("/settings")
def settings_save(user: dict = Depends(_user()),
                  food_monthly: float = Form(0.0),
                  other_monthly: float = Form(0.0),
                  budgeted_income_monthly: float = Form(0.0),
                  dynamic_variable_budget: str = Form("")):
    # Demo must not reconfigure shared budgets via the legacy
    # form path (SPA /api/settings already demoguards).
    demoguard.deny(user)
    # Pydantic parses 'inf'/'Infinity' as a valid float, and
    # json.dumps then emits a literal Postgres rejects — a 500 out of the
    # jsonb write. api.py's _num guards its door; this sibling form door
    # (and set_balance two functions down) must match.
    import math as _math
    for _v, _n in ((food_monthly, "food_monthly"),
                   (other_monthly, "other_monthly"),
                   (budgeted_income_monthly, "budgeted_income_monthly")):
        if not _math.isfinite(_v):
            raise HTTPException(400, f"{_n} must be a finite number")
        from .api import _MONEY_MAX
        if abs(_v) > _MONEY_MAX:
            raise HTTPException(400, f"{_n} is too large")
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        with budget.config_txn(conn) as cfg:
            cfg["food_monthly"] = max(0.0, food_monthly)
            cfg["other_monthly"] = max(0.0, other_monthly)
            if budgeted_income_monthly > 0:
                cfg["budgeted_income_monthly"] = budgeted_income_monthly
            else:
                cfg.pop("budgeted_income_monthly", None)
            cfg["dynamic_variable_budget"] = bool(dynamic_variable_budget)
            budget.mark_saved_by_user(cfg)
    finally:
        conn.close()
    return RedirectResponse("/settings?msg=Saved.", status_code=303)


@router.post("/settings/email")
def settings_email(user: dict = Depends(_user()),
                   email_recipients: str = Form(""),
                   email_send_hour_utc: int = Form(14)):
    # recipient config is an egress door — demo instances never
    # send mail (Doctor already says "email disabled — demo instance"),
    # exactly like the /api/settings door's refused-keys list
    demoguard.deny(user)
    # this form replaces the whole list, and the shared demonstration login
    # is never shown the other members on it — its save would drop them
    demoguard.deny_shared_grant(user)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        recips = mailguard.parse_recipients(email_recipients)
        # this form writes the same config key as POST /api/settings, so
        # it owes the same hosted member-only policy — the shared check
        # keeps both doors identical
        mailguard.check_recipients(conn, recips)
        with budget.config_txn(conn) as cfg:
            prev = cfg.get("email_recipients")
            # compared as mailboxes, like the /api/settings door: the form
            # re-posts the stored `Name <a>` / `a;b` entries split, and
            # a raw-string compare would read each one as new
            prev_boxes, prev_asked = mailguard.stored_mailboxes(prev)
            # a form left open since before a member was removed must not
            # save that member back (same rule as the /api/settings door)
            from .api import _drop_stale_readds
            recips = _drop_stale_readds(conn, cfg, prev_boxes, recips, None)
            # a new recipient is a new destination for the household's
            # daily mail — the same step-up the /api/settings door asks
            # for; inside the lock so the refusal saves nothing
            if (mailguard.stored_mailboxes(recips)[0] - prev_boxes):
                from .app import _require_elevation
                _require_elevation(user)
            if recips:
                cfg["email_recipients"] = recips
            else:
                cfg.pop("email_recipients", None)
            from ..notify.schedule import legacy_hour_counts
            if legacy_hour_counts(cfg):
                cfg["email_send_hour_utc"] = max(0, min(23, email_send_hour_utc))
        # and the same for the invite half: a policy that lives in one
        # door drifts out of the other one. Added addresses are invited,
        # never enrolled.
        # Computed AFTER the lock commits, like the /api/settings door: the
        # invite describes a save that must already be durable.
        if prev:
            from ..notify import recipient_invites
            recipient_invites.carry_acceptance(user["tenant_id"], prev)
        added = mailguard.added_recipients(prev_asked,
                                           cfg.get("email_recipients"))
    finally:
        conn.close()
    if added:
        mailguard.invite_added(user, added)
    return RedirectResponse("/settings?msg=Saved.", status_code=303)


@router.post("/accounts/balance")
def set_balance(user: dict = Depends(_user()), account_id: str = Form(...),
                balance: str = Form("")):
    """Manual balance for import-only accounts (aggregator accounts get
    balances from sync — this only touches manual items)."""
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        owned = conn.execute(
            "SELECT 1 FROM accounts WHERE id=%s AND item_id='manual'",
            (account_id,)).fetchone()
        if owned:
            val = None
            s = balance.strip()
            if s:
                import math
                from .api import _MONEY_MAX, _typed_money
                try:
                    v = _typed_money(s)
                    # reject NaN/Infinity: they store fine in a DOUBLE column
                    # but then permanently 500 every JSON response containing
                    # the row (allow_nan=False) — same class as _money_float,
                    # which also refuses sizes that overflow the totals.
                    val = (v if math.isfinite(v) and abs(v) <= _MONEY_MAX
                           else None)
                except ValueError:
                    val = None
            # the JSON door's reading: a card's or a loan's is the
            # amount owed whatever sign was typed
            from .bulk_import import set_manual_balance
            with conn.transaction():
                set_manual_balance(conn, account_id, val)
    finally:
        conn.close()
    return RedirectResponse("/accounts", status_code=303)


# ---- Plaid: hosted-link add / re-auth + per-item manual sync ---------------
#
# The link flow: create a Hosted
# Link session (no client-side Plaid SDK needed), send the user to Plaid's
# hosted page in a new tab, poll /link/token/get server-side, exchange the
# public token (add) or verify + clear the error status (update/re-auth).
# Session state is in-memory keyed by link_token — fine for the 30-minute
# link lifetime (an app restart mid-link just means retrying); each session
# is pinned to the tenant that created it.

# In-process because a Hosted Link session lives for one browser visit and
# the container runs a SINGLE uvicorn worker (cli.serve passes no --workers).
# If that ever changes this has to move to Redis or the staging table, or a
# link page served by the other process will bounce straight back to
# /accounts with the session apparently lost.
_PLAID_LINK: dict[str, dict] = {}
# PER TENANT, not global. One shared 20-entry cap would let a busy tenant's
# link flows evict a different household's in-flight session — that person
# just sees their link page redirect away with nothing said. 20 concurrent
# link sessions for ONE tenant is already far past plausible.
_PLAID_LINK_MAX = 20
# Plaid's own hosted-link tokens expire in hours; anything older than this is
# an abandoned tab, and evicting by age beats evicting the oldest survivor.
_PLAID_LINK_TTL = 6 * 3600
# How long an unfinished ADD session keeps holding a place under the
# institution cap. The hosted URL can be opened for 30 minutes (the
# url_lifetime_seconds create_hosted_link asks for), and a user inside
# Link can take a while longer to finish; past this the session is taken
# as abandoned, so a closed tab never locks the household out for the
# whole session TTL. The exchange re-checks the cap either way — this is
# the door that stops parallel sessions from getting that far.
_PLAID_ADD_HOLD = 3600
# ...and only while its client is still waiting on it. Both clients poll
# status every few seconds (backing off to 30 s on errors) and stop when
# the person closes or cancels the bank window, so an add session nobody
# has polled for this long belongs to a window that is gone. Without this,
# a closed tab would hold the last slot for the whole hour above, and no
# client could give it back.
_PLAID_ADD_LIVE = 90
# The count of open add sessions and the insert of a new one happen under
# this lock: sync routes run on a thread pool, and two starts reading the
# count together would both pass.
_PLAID_LINK_GUARD = _threading.Lock()


def _add_session_live(v: dict, now: float) -> bool:
    """An unfinished add session whose client is still waiting on it —
    not one the person said they closed (set aside)."""
    return (not v["item_id"] and not v.get("done")
            and not v.get("cancelled")
            and now - v.get("at", now) <= _PLAID_ADD_HOLD
            and now - v.get("polled_at", v.get("at", now))
            <= _PLAID_ADD_LIVE)


def _open_add_sessions(tid: str, now: float,
                       recorded: frozenset | set = frozenset()) -> int:
    """This tenant's add-mode link sessions still able to complete.
    `recorded` is the tenant's live sessions on record
    (plaid_links.recent_open): one not in this process's memory — it
    opened before a restart and its client has not polled since — still
    counts."""
    return sum(1 for v in _PLAID_LINK.values()
               if v["tenant_id"] == tid and _add_session_live(v, now)) \
        + sum(1 for k in recorded if k not in _PLAID_LINK)


def _drop_abandoned_adds(tid: str, now: float, cap, held: int,
                         recorded: frozenset | set = frozenset()) -> list:
    """Forget just enough of this tenant's unfinished add sessions whose
    client stopped waiting to leave room for the one being started.

    Not counting them is not enough: a session left in the table could
    still be polled later and exchange a token next to the session that
    took its slot. Dropped, its poll gets the unknown-session answer and
    can never create an Item. But a client that stopped polling is not
    always gone — a phone backgrounded through a long bank sign-in comes
    back and exchanges — and a dropped session leaves the Item it created
    at Plaid with nothing here to record it. So nothing is dropped while
    every session can still finish under the cap, and when one must go it
    is the oldest; a session whose client is still polling is never one.
    Returns the link tokens dropped: the caller takes them off the record
    too, or the webhook or the sweep would finish them all the same."""
    dropped: list = []
    if cap is None:
        return dropped
    stale = sorted((k for k, v in _PLAID_LINK.items()
                    if v["tenant_id"] == tid and not v["item_id"]
                    and not v.get("done") and not _add_session_live(v, now)),
                   key=lambda k: _PLAID_LINK[k].get("at", now))
    # the new session plus every open one, live or not, must fit
    while stale and held + _open_add_sessions(tid, now, recorded) \
            + len(stale) + 1 > cap:
        k = stale.pop(0)
        _PLAID_LINK.pop(k, None)
        dropped.append(k)
    return dropped


def _refuse_add_over_cap(cap, held: int, pending: int) -> None:
    """Raise the cap refusal when the institutions held plus the add
    sessions already open leave no slot for one more. Each open session
    can still finish and create a billed Item, so a household at one
    below the cap could otherwise open several and complete them all."""
    if cap is None or held + pending < cap:
        return
    if held >= cap:
        from .. import ext
        raise ValueError(ext.gate.institution_cap_message(cap, held))
    raise ValueError(
        "Another bank link is still in progress and would use this "
        "instance's last connection slot — finish it first, or close that "
        "window and try again in a couple of minutes.")


def plaid_completion_redirect() -> str | None:
    """Where Plaid sends the bank tab once Hosted Link finishes, or None
    (Plaid's own "you can close this window" page). Opt-in by env:
    OIKONOME_PLAID_COMPLETION_REDIRECT = an https URL, or on for this
    install's /app/plaid/done under OIKONOME_BASE_URL. Off by default because
    Plaid may require the URL on the dashboard's allowed list, and a
    link token refused for an unlisted URL would close every link door;
    the page the SPA serves there only wakes the tab that started the
    link, which also wakes by itself when it regains focus."""
    name = "OIKONOME_PLAID_COMPLETION_REDIRECT"
    url = (os.environ.get(name) or "").strip()
    if env_flag(name):
        base = (os.environ.get("OIKONOME_BASE_URL") or "").strip().rstrip("/")
        url = f"{base}/app/plaid/done"
    if url.lower().startswith("https://"):
        return url
    if url and url.lower() not in ("0", "false", "no", "off"):
        logging.getLogger("oikonome.plaid").warning(
            "%s is set but gives no https address (it takes on, with an "
            "https OIKONOME_BASE_URL, or a full https URL) — ignored", name)
    return None


def link_offer(user: dict, conn, *, relink: bool = False) -> dict:
    """What the next new bank link would do, decided in ONE place so the
    line under the buttons can never promise what the start will not do:
    {"multi": several banks per sign-in, "refuse": the sentence a start
    would be refused with, or None, "line": what the buttons say}.

    Refused outright: read-only billing, the bank-link hold, the day's
    handed-back ceiling, no room under the cap (counting add sessions
    still open). Several banks: the switch on, not a relink, room for two
    more, keys present, and not paused for this household and keys
    (plaid_user.paused)."""
    from ..sync import plaid_user
    tid = str(user["tenant_id"])
    out: dict = {"multi": False, "refuse": None, "line": None}
    try:
        client_id, _secret, base_url = plaid.credentials(conn)
    except plaid.PlaidError:
        return out
    from .app import _billing_write_blocked
    from ..notify import outbound_pause
    cfg = budget.load_config(conn)
    cap = sync_base.institution_cap(conn)
    held = pending = 0
    if cap is not None:
        from ..jobs import plaid_links
        held = max(0, sync_base.institutions_held(conn)
                   - (1 if relink else 0))
        # read through a short per-household cache: this runs on every
        # account answer, and the record is on an unpooled owner
        # connection (the start door reads it fresh before binding)
        pending = _open_add_sessions(
            tid, time.time(),
            plaid_links.recent_open_cached(tid, _PLAID_ADD_LIVE))
    left = None if cap is None else cap - held - pending
    if _billing_write_blocked({"tenant_id": tid}):
        out["refuse"] = "this account is read-only right now"
    elif outbound_pause.links_held(cfg, "plaid"):
        out["refuse"] = outbound_pause.hold_message(cfg, "plaid")
    elif plaid.handed_back_today(conn, tid) >= plaid.HANDED_BACK_PER_DAY:
        out["refuse"] = plaid.TOO_MANY_HANDED_BACK
    elif left is not None and left <= 0:
        try:
            _refuse_add_over_cap(cap, held, pending)
        except ValueError as e:
            out["refuse"] = str(e)
    if out["refuse"]:
        out["line"] = out["refuse"]
        return out
    out["multi"] = (plaid_user.enabled() and not relink
                    and (left is None or left >= 2)
                    and not plaid_user.paused(
                        conn, plaid_user.key(client_id, base_url)))
    tail = ("several in one go: after the first, choose to add another "
            "before you finish.")
    if left is None:
        out["line"] = ("You can connect several banks in one go: after the "
                       "first, choose to add another before you finish."
                       if out["multi"] else None)
    else:
        more = f"You can connect {left} more bank{'s' if left != 1 else ''}"
        out["line"] = f"{more} — {tail}" if out["multi"] else f"{more}."
    return out


def _start_plaid_session(user: dict, item_id: str = "",
                         manage_accounts: bool = False,
                         relink_of: dict | None = None,
                         web_client: bool = True) -> dict:
    """Create a Hosted Link session and pin it in `_PLAID_LINK`.

    Returns ``{link_token, hosted_link_url, kind, institution}``. Raises
    HTTPException (404) or ValueError (institution cap) or plaid.PlaidError.

    manage_accounts (update mode only) opens Link's shared-accounts
    checklist so the user can DESELECT an account — the only lever that
    stops Plaid billing it. A deselected account simply stops being
    returned; the status route auto-hides its local row on completion.
    """
    # every Plaid link starts here, web and mobile alike, so the shared
    # demonstration login is refused at the helper as well as at the
    # request gate: a bank linked with a handed-out password outlives it
    demoguard.deny_shared_credentials(user)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        access_token, inst, kind = None, None, "add"
        cap, held = None, 0
        recorded: set = set()
        # several banks in one session: a plain add only (never a re-auth,
        # never a relink, which is ONE bank by design), and only with room
        # under the institution cap for at least two more — the exchange
        # checks the cap for each bank all the same, and a bank it refuses
        # is handed back, so offering the button at the last slot would
        # only invite a bank the household cannot keep
        multi = False
        if item_id:
            row = conn.execute(
                "SELECT id, institution_name, status, webhook_status "
                "FROM items WHERE id=%s AND aggregator='plaid'",
                (item_id,)).fetchone()
            if not row:
                raise HTTPException(404, "unknown item")
            # An archived item is not re-authenticated, it is re-LINKED: a
            # disconnect whose Plaid release failed keeps its token for the
            # reaper's retry, and an update session on it would hand that
            # token a new lease. The clients already send no item_id for
            # these; the server refuses the door as well.
            # (ValueError: the form route turns it into the same redirect-
            # with-message the institution cap uses; JSON callers get a 400)
            if (row["status"] or "") == "archived":
                raise ValueError(
                    "That connection was removed — link the bank again.")
            access_token = sync_base.get_access_token(conn, item_id)
            if not access_token:
                raise ValueError(
                    "That connection has no credentials to refresh — link "
                    "the bank again.")
            inst, kind = row["institution_name"], "update"
            # Plaid only offers newly opened accounts through the
            # shared-accounts checklist, so an item flagged with new
            # accounts gets it whatever the client asked for: the door
            # that prompt opens must be able to share them, from every
            # client including builds already installed.
            if (row["webhook_status"] or "") == "new_accounts":
                manage_accounts = True
        else:
            # hosted soft-cap on connected institutions — only the
            # ADD door; update/re-auth of an existing item is always
            # allowed. A relink keeps the Item it replaces live until the
            # new one is in, so that one place counts as free here (and
            # again at the exchange, for the same bank only)
            spare = (plaid.place_freed(conn, relink_of["item_id"])
                     if relink_of else 0)
            sync_base.check_institution_cap(conn, spare=spare)
            cap = sync_base.institution_cap(conn)
            held = (max(0, sync_base.institutions_held(conn) - spare)
                    if cap is not None else 0)
            if cap is not None:
                from ..jobs import plaid_links
                recorded = plaid_links.recent_open(user["tenant_id"],
                                                   _PLAID_ADD_LIVE)
            # an early look, so a refused start never mints a link token;
            # the binding check is the one under the guard below
            _refuse_add_over_cap(cap, held, _open_add_sessions(
                str(user["tenant_id"]), time.time(), recorded))
            # the day's ceiling on banks handed back, and several banks or
            # one: decided where the line under the buttons is worded
            offer = link_offer(user, conn, relink=bool(relink_of))
            if offer["refuse"] == plaid.TOO_MANY_HANDED_BACK:
                raise ValueError(plaid.TOO_MANY_HANDED_BACK)
            multi = offer["multi"]
        # While a credential rotation's bank-link hold stands, the
        # household's own Plaid client may be one a hijacker saved: a new
        # link AND a re-auth would both hand it the bank login typed into
        # Link, so both modes are refused (ValueError: a 400 for JSON
        # callers, the redirect message for form callers)
        from ..notify import outbound_pause
        outbound_pause.refuse_if_held(budget.load_config(conn), "plaid")
        client = plaid.Client.for_tenant(conn)
        client_id = (getattr(client, "_auth", None) or {}).get("client_id")
        client_id = client_id if isinstance(client_id, str) else None
        created = client.create_hosted_link(
            str(user["tenant_id"]), client_name="Oikonome",
            access_token=access_token,
            account_selection=bool(item_id and manage_accounts),
            # the completion page is the web app's: a phone's in-app
            # browser would land on the web login there and never close
            completion_redirect=(plaid_completion_redirect()
                                 if web_client else None), conn=conn,
            multi_item=multi)
        if relink_of and "have_months" in relink_of:
            # the window the token itself asked for is the one the new Item
            # is recorded with; a choice narrowed since the binding's check
            # would make a relink no wider than the bank it frees
            got = plaid.history_months_from_days(
                created.get("days_requested"))
            if got is not None and got <= relink_of["have_months"]:
                raise ValueError("this bank already has the history window "
                                 "you chose — widen the window first to "
                                 "pull more")
    finally:
        conn.close()
    tid = str(user["tenant_id"])
    lt = created["link_token"]
    url = created["hosted_link_url"]
    dropped: list = []
    from ..jobs import plaid_links
    with _PLAID_LINK_GUARD:
        now = time.time()
        if relink_of and "have_months" in relink_of and any(
                v["tenant_id"] == tid and _add_session_live(v, now)
                and v.get("relink_of") == relink_of["item_id"]
                for v in _PLAID_LINK.values()):
            # two starts racing past the row's binding check: the second
            # would overwrite the first's binding and the first's finisher
            # would run it as a plain add and refuse it as a repeat
            raise HTTPException(409, "a relink of this bank is already in "
                                     "progress — finish it, or close that "
                                     "bank window first")
        if not item_id:
            # an unused link token costs nothing, so refusing after
            # creating it is safe; refusing before, unlocked, is not enough
            _refuse_add_over_cap(cap, held,
                                 _open_add_sessions(tid, now, recorded))
            # only then does an abandoned session give up its place, and
            # only when the new one would not fit beside it
            dropped = _drop_abandoned_adds(tid, now, cap, held, recorded)
        # drop anything expired, whoever owns it
        for k in [k for k, v in _PLAID_LINK.items()
                  if now - v.get("at", now) > _PLAID_LINK_TTL]:
            _PLAID_LINK.pop(k, None)
        # then trim THIS tenant's own oldest, never anyone else's
        mine = [k for k, v in _PLAID_LINK.items() if v["tenant_id"] == tid]
        while len(mine) >= _PLAID_LINK_MAX:
            _PLAID_LINK.pop(mine.pop(0), None)
        _PLAID_LINK[lt] = {"tenant_id": tid,
                           "item_id": item_id or None, "kind": kind,
                           "manage_accounts": bool(item_id
                                                   and manage_accounts),
                           "institution": inst, "at": now,
                           "url": url, "done": False,
                           "relink_of": (relink_of or {}).get("item_id"),
                           "multi_item": bool(created.get("multi_item")),
                           "client_id": client_id,
                           # until when Plaid can still report a bank for
                           # it (plaid_links.accepts_results)
                           "results_until": (
                               now + plaid_links._window_s(
                                   created.get("expiration"))
                               if created.get("multi_item") else None)}
    if relink_of:
        # the binding on the old row itself, so a finisher that never saw
        # this process's memory (the webhook, the sweep after a restart)
        # settles the relink the same way; a newer relink of the same Item
        # replaces an older binding
        conn2 = tenancy.tenant_connect(user["tenant_id"])
        try:
            conn2.execute(
                "UPDATE items SET raw = COALESCE(raw,'{}'::jsonb) || %s "
                "WHERE id=%s", (jsonb({"relink_session": lt}),
                                relink_of["item_id"]))
        except Exception:
            # the client never gets this URL, so nothing can finish the
            # session; the entry must not sit refusing a retry for 90 s
            with _PLAID_LINK_GUARD:
                _PLAID_LINK.pop(lt, None)
            raise
        finally:
            conn2.close()
    # on record too, so a session nobody is polling when it finishes — a
    # closed tab, a restarted web process — is still finished by the LINK
    # webhook or the worker's sweep (jobs/plaid_links.py)
    from ..jobs import plaid_links
    for k in dropped:
        plaid_links.forget(k, tid)
    plaid_links.record(tid, lt, kind, item_id or None,
                       bool(item_id and manage_accounts), inst,
                       days_requested=created.get("days_requested"),
                       multi_item=bool(created.get("multi_item")),
                       expiration=created.get("expiration"),
                       client_id=client_id)
    return {"link_token": lt, "hosted_link_url": url,
            "kind": kind, "institution": inst}


@router.post("/accounts/plaid/link")
def plaid_link_start(request: Request, user: dict = Depends(_user()),
                     item_id: str = Form(""),
                     manage_accounts: str = Form(""),
                     relink_item_id: str = Form(""),
                     replace_item_id: str = Form("")):
    """Start a Hosted Link session: add mode (no item_id) or update/re-auth.

    ``relink_item_id`` (add mode): the Item of a bank already linked, to be
    replaced by a fresh link of the same bank with a wider history window
    — the window is fixed when an Item is created. The old Item stays
    live until the new one is saved (sync.plaid._settle_relink), then is
    released under RELINK_LEDGER_REASON, which holds no place under the
    institution cap; a sign-in at another bank from this door is an
    ordinary, counted add.

    ``replace_item_id`` (add mode): the removed connection a reconnect
    button stands on. One Plaid no longer knows, but this household still
    lists as live, holds a place under the cap that its own replacement
    needs, so the fresh link takes that place over the way a relink does,
    as often as the cap allows free replacements (sync.plaid.place_freed).
    Any other id is an ordinary add.

    SPA (Accept: application/json): returns the hosted URL so the client can
    open **only** Plaid and poll /status while staying on Welcome/Accounts —
    no intermediate oikonome waiting tab.

    Form / no Accept: keeps the legacy 303 → waiting-page flow for tests and
    non-SPA callers.
    """
    want_json = "application/json" in (request.headers.get("accept") or "")
    try:
        relink = (_relink_binding(user, relink_item_id)
                  if relink_item_id and not item_id else
                  _gone_binding(user, replace_item_id)
                  if replace_item_id and not item_id else None)
        created = _start_plaid_session(
            user, item_id, manage_accounts=manage_accounts == "1",
            relink_of=relink,
            # a bearer-token caller is the phone app (its browser is the
            # in-app one, dismissed by the app itself)
            web_client=not (request.headers.get("authorization") or ""))
    except ValueError as e:
        if want_json:
            raise HTTPException(400, str(e))
        return RedirectResponse("/accounts?msg=" + quote(str(e)),
                                status_code=303)
    except plaid.PlaidError as e:
        msg = f"Plaid link failed — {e.code}: {e.message}"
        if want_json:
            raise HTTPException(400, msg)
        return RedirectResponse("/accounts?msg=" + quote(msg), status_code=303)
    if want_json:
        return created
    return RedirectResponse(
        f"/accounts/plaid/link/{created['link_token']}", status_code=303)


def _relink_binding(user: dict, item_id: str) -> dict:
    """What a relink for more history replaces: a live Plaid Item of this
    household whose window is narrower than the household's choice. Owner
    only. Nothing is released here — the old Item stays live and syncing
    until the new link of the same bank is saved (sync.plaid.link_item,
    _settle_relink); a start that is refused, a Plaid outage, or a bank
    tab the person closes leaves it exactly as it was."""
    demoguard.deny_shared_credentials(user)
    if user.get("role") != "owner":
        raise HTTPException(403, "owner only")
    from ..sync import base as sync_base
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        it = conn.execute(
            "SELECT aggregator, status, institution_id, "
            "raw->>'days_requested' AS days, "
            "raw->>'relink_session' AS pending FROM items WHERE id=%s",
            (item_id,)).fetchone()
        if it is None:
            raise HTTPException(404, "no such connection")
        # ValueError for the refusals: the door maps it to a 400 for JSON
        # callers and to the redirect-with-message for form callers
        if it["aggregator"] != "plaid" or (it["status"] or "") == "archived" \
                or not sync_base.get_access_token(conn, item_id):
            raise ValueError("only a linked Plaid bank is relinked for "
                             "more history")
        have = plaid.history_months_from_days(it["days"])
        want = sync_base.history_months_of(budget.load_config(conn))
        # None = everything: the widest there is, never wider than
        if have is None or (want is not None and want <= have):
            raise ValueError("this bank already has the history window you "
                             "chose — widen the window first to pull more")
        # one relink at a time: a second session bound to the same Item
        # would overwrite the first's binding, and the first's finisher
        # would then run it as a plain add and refuse it as a repeat
        if it["pending"]:
            from ..jobs import plaid_links
            open_sess = plaid_links.load(it["pending"], user["tenant_id"])
            if open_sess and not open_sess.get("done") \
                    and not open_sess.get("cancelled"):
                raise HTTPException(409, "a relink of this bank is already "
                                         "in progress — finish it, or "
                                         "close that bank window first")
        return {"item_id": item_id, "institution_id": it["institution_id"],
                "have_months": have}
    finally:
        conn.close()


def _gone_binding(user: dict, item_id: str) -> dict | None:
    """The connection a reconnect replaces, when it still holds a place
    under the institution cap: gone at Plaid, not yet archived here. None
    for any other id, and the link is then an ordinary add. It carries no
    window, so none of the checks of a relink for more history apply, and
    a second start takes the binding over from an abandoned first."""
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        it = conn.execute(
            "SELECT institution_id, COALESCE(NULLIF(status, 'ok'), "
            "webhook_status) AS status FROM items WHERE id=%s "
            "AND aggregator='plaid' "
            "AND COALESCE(status,'') NOT IN ('archived', 'restored')",
            (item_id,)).fetchone()
    finally:
        conn.close()
    if it is None or plaid.status_kind(it["status"]) != "gone":
        return None
    return {"item_id": item_id, "institution_id": it["institution_id"]}


def _plaid_session(link_token: str, user: dict) -> dict | None:
    # The POST that starts a session is owner-only via the global write
    # gate (bank connections are the owner's, members included); these
    # completion routes are GETs, which that gate waves through — yet the
    # status poll is where the token exchange, the item row and item-status
    # writes actually happen. Same role rule, enforced here where the gate
    # can't see it.
    if user.get("role") != "owner":
        raise HTTPException(
            403, "connecting a bank is owner-only — ask the account owner")
    sess = _PLAID_LINK.get(link_token)
    if sess is None or sess["tenant_id"] != str(user["tenant_id"]):
        return None                              # cross-tenant guard
    return sess


@router.get("/accounts/plaid/link/{link_token}")
def plaid_link_page(link_token: str, user: dict = Depends(_user())):
    sess = _plaid_session(link_token, user)
    if not sess or not sess.get("url"):
        return RedirectResponse("/accounts", status_code=303)
    return _tpl("link.html", title="Link account", link_token=link_token, centered=False,
                url=sess["url"], kind=sess["kind"],
                institution=sess["institution"])


@router.get("/accounts/plaid/links/open")
def plaid_links_open(user: dict = Depends(_user())):
    """This household's bank links still able to finish, so a client that
    was closed, reloaded or killed while the person was in the bank's
    window picks them up again and polls each to its answer. The server
    finishes them without a client too (the LINK webhook and the worker's
    sweep); this is what lets the person SEE the outcome. Owner-only, like
    the doors that start and finish a link."""
    if user.get("role") != "owner":
        raise HTTPException(
            403, "connecting a bank is owner-only — ask the account owner")
    from ..jobs import plaid_links
    return {"sessions": plaid_links.open_sessions(user["tenant_id"])}


@router.delete("/accounts/plaid/link/{link_token}")
def plaid_link_set_aside(link_token: str, user: dict = Depends(_user())):
    """The person closed the bank window: stop holding a place under the
    institution cap for this add session, and stop offering it to a
    returning client. A closed tab tells Plaid nothing, so without this a
    session the person abandoned would keep the household's last slot and
    the next Connect would be refused. The session stays on record and is still
    finished server-side if Plaid reports a bank after all.

    Refused to the demonstration like the door that starts a session: the
    demo never holds one, and the link family answers it in one voice."""
    demoguard.deny_shared_credentials(user)
    from ..jobs import plaid_links
    with _PLAID_LINK_GUARD:
        sess = _plaid_session(link_token, user)
        if sess is not None and not sess.get("item_id") \
                and not sess.get("done"):
            sess["cancelled"] = True
    if sess is None and plaid_links.load(link_token,
                                         user["tenant_id"]) is None:
        raise HTTPException(404, "unknown link session")
    plaid_links.set_aside(link_token, user["tenant_id"])
    return {"ok": True}


# The flags Plaid's webhooks leave on a bank that still works
# (plaid_webhook._ITEM_STATUS): only a finished sign-in answers them.
_STANDING_FLAGS = ("pending_expiration", "pending_disconnect",
                   "new_accounts")


@router.get("/accounts/plaid/link/{link_token}/status")
def plaid_link_status(link_token: str, user: dict = Depends(_user()),
                      resume: int = 0, v: int = 0):
    """Polled by the link page. Completes the exchange and queues the
    first sync on the worker (add) or verifies the item and clears its error status (update) the moment
    Plaid reports the session finished.

    ``resume=1`` is a client picking up a session it was not watching
    (plaid_links_open). That poll finishes the session the same way but
    does not keep it counted under the institution cap: a page that
    resumes on every visit would otherwise hold an abandoned session's
    place for as long as it stays open, and Connect on the same page
    would be refused.

    ``v=2`` is a client that keeps its bank window open on a quiet answer
    (plaid_links.QUIET_S); a session only older clients look at is
    answered quiet later (OLD_CLIENT_QUIET_S), since they close it.

    This GET writes the exchange and the item, so the request gate's
    write-only credential check never sees it; the shared demonstration
    login cannot start a link, and must not finish one an owner of the
    same household started either."""
    demoguard.deny_shared_credentials(user)
    from ..jobs import plaid_links
    with _PLAID_LINK_GUARD:
        sess = _plaid_session(link_token, user)
    if sess is None:
        # Not in this process's memory: the web process restarted since
        # the session opened (a deploy), so the poll that would have got a
        # 404 — which both clients take as final — picks the recorded
        # session up instead and finishes it as if nothing had happened.
        found = plaid_links.load(link_token, user["tenant_id"])
        if found is not None:
            with _PLAID_LINK_GUARD:
                sess = _PLAID_LINK.setdefault(link_token, found)
    if sess is not None and v >= 2 and (sess.get("client_v") or 0) < 2:
        sess["client_v"] = 2
        plaid_links.note_client(link_token, user["tenant_id"], 2)
    if sess is not None and not resume:
        with _PLAID_LINK_GUARD:
            # the client is still waiting on this window: it keeps its
            # place under the institution cap (_add_session_live)
            sess["polled_at"] = time.time()
    if not sess:
        raise HTTPException(404, "unknown link session")
    # The billing read-only gate is METHOD-based (app.current_user only
    # applies it to non-GET), and this GET is where the token exchange and
    # the item row are actually written (and the first sync queued). A
    # session started while the tenant was in good standing stays pollable for its whole TTL,
    # so a lapse mid-session would otherwise add a billed Plaid item to a
    # read-only account. Same rule as the POST that opened the session.
    if sess["done"] and not plaid_links.accepts_results(sess):
        # nothing left to write — the exchange already happened while
        # the tenant was in good standing, so a lapse since then must not
        # turn a finished link into an error
        return plaid_links.done_reply(sess)
    from .app import _billing_write_blocked
    if _billing_write_blocked({"tenant_id": user["tenant_id"]}):
        if sess["done"]:
            # a finished several-bank session: what it already answered
            # stands; a late bank is the worker's to hand back
            return plaid_links.done_reply(sess)
        raise HTTPException(402, "this account is read-only right now")
    from ..sync.base import tenant_sync_lock
    # Items this poll saved, whose first pull goes to the worker once the
    # lock is let go: run here, a multi-year first pull holds a pooled
    # connection and the household's sync lock for minutes, long after
    # the edge proxy has stopped waiting for the answer, and a handful of
    # households finishing Link together would take every connection
    first_syncs: list[str] = []
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
      # the exchange (and the adopt-onto-restored path inside
      # it) write item/account/transaction state — under the same
      # per-tenant lock every scheduled sync and the background restore
      # take, or a link landing during a restore interleaves with its
      # uncommitted insert-only transaction. Busy = keep polling.
      with tenant_sync_lock(conn, user["tenant_id"]) as held:
        if not held:
            return {"done": False, "kind": "busy"}
        # Looked at again under the lock: the check above ran before it, so
        # a poll that queued behind the one finishing this session would
        # otherwise exchange the same public token a second time — Plaid
        # refuses a used token, and that refusal would overwrite the
        # finished link's answer with a failure. The record is read too:
        # the LINK webhook or the worker's sweep may have finished the
        # session, or exchanged one of its tokens, while nobody polled.
        plaid_links.refresh(sess, link_token)
        if sess["done"] and not plaid_links.accepts_results(sess):
            return plaid_links.done_reply(sess)
        try:
            # the keys the session's link token was made under
            client = plaid_links.session_client(conn, sess, link_token)
            data = client.get_link_session(link_token)
        except plaid.PlaidError as e:
            # Plaid's typed code, message and request id — never the
            # exception's own text
            return {"done": False, **e.public()}
        sessions = data.get("link_sessions") or []
        # ADD mode: exchange each public token Plaid reports and finish
        # the session (jobs/plaid_links.complete_add — the same code the
        # webhook and the sweep run). Never a 500 for a Plaid refusal: a
        # raised error is re-tried by the client every few seconds and
        # hammers Plaid.
        added = plaid_links.complete_add(conn, sess, link_token, sessions,
                                         defer_sync=first_syncs)
        if added is not None:
            return added
        if sess["done"]:
            return plaid_links.done_reply(sess)
        # ADD mode, session finished, nothing added: the user exited
        # Link without connecting a bank (the exit button stamps
        # finished_at too). Without this the poll falls through to
        # {"done": False} forever and the add-account button sits on
        # "Connecting…" until the client's deadline.
        left = plaid_links.exited(sess, link_token, sessions)
        if left is not None:
            return left
        if sess["item_id"] and any(s.get("finished_at") for s in sessions):
            # finished_at alone doesn't mean SUCCESS — Plaid stamps it when
            # the user abandons/errors out of the Link flow too. Verify
            # against the Item's live error state before declaring the
            # connection healthy; a false 'ok' here flips the dot green,
            # then the next hourly sync flips it back and the link alert
            # emails a bogus break notification.
            #
            # The Item alone cannot say it either when it was never broken:
            # a consent about to expire, a disconnect to come and new
            # accounts to share are all flagged on a bank that works. What
            # clears those is the person finishing, which Plaid says apart.
            finished = plaid_links.update_finished(sess, sessions)
            if finished is None:
                return {"done": False}
            was = conn.execute(
                "SELECT status, webhook_status FROM items WHERE id=%s",
                (sess["item_id"],)).fetchone()
            if was is None or was["status"] == "archived":
                # disconnected while the window was open. Asked first: a
                # clean disconnect clears the token, and Plaid would only
                # refuse a question that carries none
                return plaid_links.mark_done(
                    sess, link_token,
                    {"done": True, "kind": "update_failed",
                     "institution": sess.get("institution"),
                     "error": "archived"})
            broken = ((was.get("status") or "ok") != "ok"
                      or (was.get("webhook_status") or "ok")
                      not in ("ok", *_STANDING_FLAGS))
            if not finished and not broken:
                return plaid_links.mark_done(
                    sess, link_token,
                    {"done": True, "kind": "exited",
                     "institution": sess.get("institution")})
            token = sync_base.get_access_token(conn, sess["item_id"])
            try:
                item_err = client.get_item(token)["item"].get("error")
            except Exception as e:               # noqa: BLE001
                # the code goes back to the page, so it is Plaid's own
                # error code or the exception's kind — never its message,
                # which can carry request ids and response text; the
                # message is logged instead
                logging.getLogger("oikonome.plaid").warning(
                    "item check after Link failed: %s", e)
                item_err = {"error_code": getattr(e, "code", None)
                            or type(e).__name__}
            sess["done"] = True
            if item_err is None:
                # A successful update-mode re-auth clears the stale
                # webhook_status too (not just status) — otherwise the reaper,
                # which falls back to webhook_status when status='ok', could
                # reap this just-repaired Item before the next clean sync
                # clears the flag (both run in the nightly).
                # ...but never an item a disconnect archived while this
                # session was open — the same guard every other status
                # writer carries, or a re-auth finishing late silently
                # reverts the user's disconnect
                # The new-accounts prompt is cleared only by a session that
                # could have shared them — one with the checklist. Plaid
                # does not send that webhook again, so clearing it after a
                # plain re-auth would drop the only offer of those accounts.
                # A bank that answers again after the person left the
                # window is repaired, but nothing else was answered.
                keep = (list(_STANDING_FLAGS) if not finished
                        else [] if sess.get("manage_accounts")
                        else ["new_accounts"])
                revived = conn.execute(
                    "UPDATE items SET status='ok', "
                    "webhook_status = CASE WHEN webhook_status = ANY(%s) "
                    "THEN webhook_status END, "
                    "webhook_status_at = CASE WHEN webhook_status = ANY(%s) "
                    "THEN webhook_status_at END "
                    "WHERE id=%s AND COALESCE(status,'') != 'archived'",
                    (keep, keep, sess["item_id"])).rowcount
                if not revived:
                    # disconnected while Plaid was being asked: the sign-in
                    # brought nothing back, and only a new link does
                    return plaid_links.mark_done(
                        sess, link_token,
                        {"done": True, "kind": "update_failed",
                         "institution": sess.get("institution"),
                         "error": "archived"})
                if finished and sess.get("manage_accounts"):
                    plaid_links.apply_account_selection(
                        conn, client,
                        sync_base.get_access_token(conn, sess["item_id"]),
                        sess["item_id"])
                return plaid_links.mark_done(
                    sess, link_token,
                    {"done": True, "kind": "update",
                     "institution": sess.get("institution")})
            return plaid_links.mark_done(
                sess, link_token,
                {"done": True, "kind": "update_failed",
                 "institution": sess.get("institution"),
                 "error": (item_err or {}).get("error_code")})
        return {"done": False}
    finally:
        conn.close()
        if first_syncs:
            from ..jobs import worker
            for iid in first_syncs:
                worker.queue_first_sync(user["tenant_id"], iid)


def _when_phrase(ts) -> str:
    """'2 hours ago' / 'at 9:15 AM today' — coarse on purpose, and always
    relative to now, because the point is how STALE the bank's copy is."""
    now = _dt.datetime.now(ts.tzinfo) if ts.tzinfo else _dt.datetime.now()
    mins = max(0, int((now - ts).total_seconds() // 60))
    if mins < 90:
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    if mins < 48 * 60:
        return f"{mins // 60} hours ago"
    return f"{mins // (24 * 60)} days ago"


# Manual sync throttle. Every press is a live aggregator pull — for Plaid
# that is /transactions/sync plus the liabilities and holdings products,
# which are billed per request and meant to run about once a day — and
# on hosted every tenant shares one Plaid client's rate limit. The
# advisory lock stops two presses overlapping, not a loop of them one
# after another. 20 presses per 10 minutes from one address is more than
# a person syncing each of a dozen connections by hand; a script loop
# trips it within seconds (and each trip is an auto-ban strike). The
# household-wide budget of 30 holds even when the loop rotates addresses,
# and is wide enough that two members pressing at once do not starve.
SYNC_PER_IP = (20, 600)
SYNC_PER_TENANT = (30, 600)
_SYNC_LIMITED_MSG = ("Too many syncs in the last few minutes — "
                     "try again shortly.")


def _tenant_sync_allowed(user: dict) -> bool:
    from .security import _account_limit
    return _account_limit(("account-sync", str(user["tenant_id"])),
                          *SYNC_PER_TENANT)


def _simplefin_bridge_id(child_id: str) -> str:
    """The bridge item a per-bank SimpleFIN child hangs off: children are
    minted `<bridge id>:<bank slug>`, and the slug never holds a colon."""
    return child_id.rpartition(":")[0]


def _simplefin_bridge_live(conn, child_id: str) -> bool:
    row = conn.execute(
        "SELECT status FROM items WHERE id=%s AND aggregator='simplefin'",
        (_simplefin_bridge_id(child_id),)).fetchone()
    return bool(row) and row["status"] != "archived"


def _account_sync(user: dict, item_id: str) -> tuple[str, str]:
    """Manual per-item 'sync now' — same pulls the hourly worker does for
    this one item (plaid: transactions + liabilities/holdings products).

    Returns (outcome, message); outcome is one of "ok", "busy", "unknown",
    "disconnected", "failed" or "limited", so each door can say a failure
    is one."""
    demoguard.deny(user)
    if not _tenant_sync_allowed(user):
        return "limited", _SYNC_LIMITED_MSG
    outcome = "ok"
    got = False
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        # This door must take the per-tenant advisory lock every sibling
        # door (hourly sweep, /api/jobs/sync*, webhook scoped sync)
        # takes. Without it, two
        # tabs' "↻ sync" racing the same item both read one tx_cursor and
        # the loser's cursor write silently discards the winner's pull.
        # Same lock, same "already running" answer as the other doors.
        got = tenancy.take_lock(
            conn, "SELECT pg_try_advisory_lock(hashtext(%s)) AS ok",
            (f"oikonome:sync:{user['tenant_id']}",))["ok"]
        if not got:
            # the holder answers this request with one more pass before it
            # lets go, instead of the tenant waiting for the hourly catch-up
            from ..jobs.worker import ask_running_sync
            ask_running_sync(conn, user["tenant_id"])
            return "busy", "A sync is already running — give it a moment."
        row = conn.execute(
            "SELECT id, aggregator, institution_name, status, "
            "COALESCE(access_token, '') != '' AS has_token FROM items "
            "WHERE id=%s", (item_id,)).fetchone()
        if not row:
            outcome, msg = "unknown", "unknown connection"
        elif row["status"] == "archived":
            # Disconnecting is the owner's call. A SimpleFIN bridge keeps
            # its token when archived and its sync re-marks the item live,
            # so pulling it here would quietly undo the disconnect — the
            # same rows the hourly sweep and the webhook already skip.
            outcome = "disconnected"
            msg = (f"{row['institution_name'] or row['id']} is disconnected "
                   "— reconnect it to sync.")
        elif (row["aggregator"] == "simplefin-org"
              and not _simplefin_bridge_live(conn, item_id)):
            # the per-bank child is pulled through its bridge, so a bridge
            # the owner disconnected must not be pulled (and re-marked
            # live) from one of its banks either
            outcome = "disconnected"
            msg = (f"{row['institution_name'] or row['id']} is disconnected "
                   "— reconnect it to sync.")
        else:
            name = row["institution_name"] or row["id"]
            # A pull from this button lands rows exactly as the hourly sweep
            # would, so the household's webhooks hear about them the same
            # way; the next sweep's own before-snapshot already holds these
            # rows and would never name them.
            from ..jobs import worker as _worker
            if row["aggregator"] == "plaid" \
                    and _worker.never_pulled(conn, item_id):
                # A bank no pull has finished yet is owed its first pull,
                # up to two years of history over several minutes. Only the
                # worker's first-sync job runs that, a few at a time, so a
                # burst of new households cannot fill the web pool, and so
                # the backfill is not announced to webhooks as new charges.
                # The button is shown while the first sync is pending, so
                # pressing it queues that job (one id per Item: a repeat
                # press adds nothing) and does not run the pull here.
                # The queue is asked off the request (a Redis that is down
                # must not hold the page), so this answer cannot know the
                # job landed; it says only what holds either way: the
                # hourly sync queues a first sync still owed.
                _worker.queue_first_sync(user["tenant_id"], item_id)
                return "ok", (f"{name}: its history is still arriving. Its "
                              "first sync has been asked for; if it cannot "
                              "start now, the hourly sync starts it.")
            # SimpleFIN accounts hang off per-bank 'simplefin-org' children
            # that carry no token: the pull goes through the bridge item
            # that does. MX accounts hang off 'mx' items, and an MX pull is
            # tenant-wide. Both are live feeds — only an import, script or
            # manual connection has nothing to pull.
            agg = row["aggregator"]
            pull_id = (_simplefin_bridge_id(item_id)
                       if agg == "simplefin-org" else item_id)
            pulls = (agg in ("plaid", "simplefin", "simplefin-org", "mx")
                     or (agg == "coinbase" and row["has_token"]))
            before_ids = _worker._recent_txn_ids(conn) if pulls else None
            try:
                if row["aggregator"] == "plaid":
                    r = plaid.sync(conn, item_id)
                    try:
                        plaid.sync_products(conn, item_id)
                    except Exception:            # noqa: BLE001 — best-effort
                        import logging
                        logging.getLogger("oikonome.plaid").exception(
                            "manual product sync failed item=%s", item_id)
                    _categorize_after_pull_async(user["tenant_id"])
                    n = r["added"]
                    _worker._webhooks_after_sync(
                        conn, {item_id: f"ok:{n}"}, before_ids,
                        user["tenant_id"])
                    if n:
                        msg = (f"{name} synced — {n} new transaction"
                               f"{'s' if n != 1 else ''}.")
                    else:
                        # "0 new transactions" reads as a failure. It
                        # almost never is: a sync reads the aggregator's
                        # copy, and the bank refreshes that copy a few
                        # times a day, so the useful answer is WHEN the
                        # bank last sent anything — the one figure that
                        # distinguishes "nothing happened" from "your
                        # bank has not reported since this morning".
                        when = conn.execute(
                            "SELECT bank_updated_at FROM items WHERE id=%s",
                            (item_id,)).fetchone()["bank_updated_at"]
                        msg = (f"{name}: nothing new. Your bank last sent "
                               f"data {_when_phrase(when)}."
                               if when else
                               f"{name}: nothing new to bring in.")
                elif agg in ("simplefin", "simplefin-org"):
                    token = sync_base.get_access_token(conn, pull_id)
                    if not token:
                        raise ValueError("connection has no token — reconnect")
                    r = simplefin.sync(
                        conn, pull_id, token,
                        since=_dt.date.today() - _dt.timedelta(days=30))
                    _categorize_after_pull_async(user["tenant_id"])
                    _worker._webhooks_after_sync(
                        conn, {pull_id: f"ok:{r['transactions']}"},
                        before_ids, user["tenant_id"])
                    msg = (f"{name} synced — {r['transactions']} "
                           "transactions pulled.")
                elif agg == "mx":
                    from ..sync import mx as _mx
                    # the same pull the hourly sweep and the MX sync door
                    # run, keyed the way the sweep reports it
                    pull_id = "mx"
                    r = _mx.sync(conn)
                    _categorize_after_pull_async(user["tenant_id"])
                    _worker._webhooks_after_sync(
                        conn, {pull_id: f"ok:{r['transactions']}"},
                        before_ids, user["tenant_id"])
                    msg = (f"{name} synced — {r['transactions']} "
                           "transactions pulled.")
                elif pulls:
                    from ..sync import coinbase as _cb
                    r = _cb.sync(conn, item_id)
                    _categorize_after_pull_async(user["tenant_id"])
                    _worker._webhooks_after_sync(
                        conn, {item_id: f"ok:{r['transactions']}"},
                        before_ids, user["tenant_id"])
                    msg = (f"{name} synced — {r['transactions']} "
                           "transactions pulled.")
                else:
                    msg = f"{name} is a manual connection — nothing to sync."
            except Exception as e:               # noqa: BLE001 — show, don't 500
                # redact BEFORE truncating (a chopped credential must not
                # survive) — this msg rides a redirect query string into
                # browser history + access logs. Belt-and-suspenders with the
                # source-side _url_auth redaction in simplefin.
                clean = sync_base.redact_url_credentials(str(e)) or ""
                if pulls:
                    _worker._webhooks_after_sync(
                        conn, {pull_id: f"error:{type(e).__name__}"},
                        before_ids, user["tenant_id"])
                outcome = "failed"
                msg = f"{name} sync failed: {clean[:160]}"
    finally:
        # explicit unlock: the connection is pooled, and a session-level
        # advisory lock survives a return-to-pool; a failed unlock drops
        # the connection instead (tenancy.release_lock)
        if got and not tenancy.release_lock(
                conn, f"oikonome:sync:{user['tenant_id']}"):
            # this pull covered one item; a full sync turned away while it
            # ran asked for every other one
            from ..jobs.worker import answer_sync_nudge
            answer_sync_nudge(conn, user["tenant_id"])
        conn.close()
    return outcome, msg


@router.post("/accounts/sync",
             dependencies=[Depends(limit("account-sync", *SYNC_PER_IP))])
def account_sync(user: dict = Depends(_user()), item_id: str = Form(...)):
    """The form door: the outcome rides the redirect as ?msg=. Kept for
    app builds already installed; current clients use /api/accounts/sync,
    which can say a failure is a failure. Throttled with its JSON twin
    (one shared budget): 20 per 10 minutes per address, 30 per household."""
    _outcome, msg = _account_sync(user, item_id)
    return RedirectResponse("/accounts?msg=" + quote(msg), status_code=303)


# a refused or failed pull is an error status, so a client's error path —
# not its success notice — carries the message. A bank that failed is 424
# (the request depended on it), never 502: an edge proxy in front of the
# app replaces an origin 502 with its own error page, and the person loses
# the reason and the reconnect advice this answer exists to carry.
_SYNC_STATUS = {"ok": 200, "busy": 409, "unknown": 404,
                "disconnected": 409, "failed": 424, "limited": 429}


@router.post("/api/accounts/sync",
             dependencies=[Depends(limit("account-sync", *SYNC_PER_IP))])
@documented(response=shapes.AccountSynced, body=shapes.AccountSyncAsk)
def account_sync_api(user: dict = Depends(_user()), body: dict = Body(...)):
    """Manual per-item sync, JSON: {"item_id"} → {"ok", "message"}.
    Throttled at 20 presses per 10 minutes per address and 30 per
    household (see SYNC_PER_IP) — a person cannot reach that, a loop
    of live aggregator pulls does in seconds."""
    item_id = body.get("item_id") if isinstance(body, dict) else None
    if not isinstance(item_id, str) or not item_id:
        raise HTTPException(400, "item_id is required")
    outcome, msg = _account_sync(user, item_id)
    if outcome != "ok":
        raise HTTPException(_SYNC_STATUS[outcome], msg)
    return {"ok": True, "message": msg}


def _spawn(fn) -> None:
    """Run `fn` off the request thread.

    Module-level and replaceable so a test can run the callable inline
    instead of racing a daemon thread."""
    import threading
    threading.Thread(target=fn, daemon=True).start()


def _categorize_after_pull_async(tenant_id: str) -> None:
    """Hand the sync-time categorize pass to a background thread and return.

    Run inline, the pass can spend one LLM call per merchant batch, each
    with a ten-minute client timeout — far longer than a reverse proxy in
    front of the app will wait. The proxy would time the request out while
    the work (and the per-tenant sync advisory lock it holds) carried on,
    so the person's natural retry would be told "a sync is already running".
    The pull is what the button promised; categorization is follow-up work,
    so it goes where the webhook already puts it — a worker with its OWN
    tenant connection, because the request's is pooled and goes back to the
    pool the moment the route answers.

    The pass is serialized on a dedicated per-tenant advisory lock, taken
    try-style and skipped when held. Two presses a few seconds apart would
    otherwise run two full passes over one ledger: wasted work, and
    apply()'s ledger-wide UPDATE racing itself is a deadlock candidate.
    Skipping is the bargain the merchant and Amazon locks inside
    categorize_new already strike — every step is pending-gated, so the
    holder, or failing that the hourly sweep, picks up whatever this pass
    would have done."""
    def _run() -> None:
        import logging
        _log = logging.getLogger("oikonome.sync")
        conn = None
        try:
            # a WEB pool slot for the length of the pass (LLM batches with
            # ten-minute timeouts): one of OIKONOME_POOL_MAX, released when
            # the pass ends — acceptable for a button, not for a sweep
            conn = tenancy.tenant_connect(tenant_id)
            with sync_base.categorize_lock(conn, tenant_id) as held:
                if not held:
                    _log.info("sync categorize already running — skipped")
                    return
                _categorize_after_pull(conn)
        except Exception as e:                   # noqa: BLE001 — best-effort
            _log.warning("background sync categorize failed: %s", e)
        finally:
            if conn is not None:
                conn.close()

    _spawn(_run)


def _categorize_after_pull(conn) -> None:
    """The same sync-time pass the hourly sweep and the webhook run after a
    pull: classify new merchants, apply the cached map, and stamp bill
    categories on this month's charges. Without it the rows a person just
    pulled with the ↻ button would sit under the aggregator's generic category —
    counted as variable spend and missing their bill match — until the
    next hourly run. Best-effort: categorization must never fail the sync
    that delivered the money."""
    import logging
    _log = logging.getLogger("oikonome.sync")
    try:
        from ..engine import llm_categorize as _llm
        _llm.categorize_new(conn)
    except Exception as e:                       # noqa: BLE001
        _log.warning("manual sync categorize failed: %s", e)
    try:
        from ..engine import bills as _bills
        _bills.apply_txn_categories(conn, days=120)
    except Exception as e:                       # noqa: BLE001
        _log.warning("manual sync bill txn-category apply failed: %s", e)


@router.get("/transactions")
def transactions_page(request: Request, user: dict = Depends(_user()),
                      y: int = 0, m: int = 0, q: str = "", acct: str = "",
                      cat: str = "", page: int = 1):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/transactions" + (f"?{request.url.query}" if request.url.query else ""), status_code=303)


@router.post("/transactions/recategorize")
def transactions_recategorize(user: dict = Depends(_user()),
                              txn_id: str = Form(...),
                              category: str = Form(""),
                              back: str = Form("/transactions")):
    from . import data
    from ..engine import activity as _activity
    from .api import _new_category_or_400
    c = category.strip()
    if c != "__clear__":
        _new_category_or_400(c, user)     # the JSON door's bound
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        was = conn.execute(
            "SELECT COALESCE(category_override, category_primary) AS cat "
            "FROM transactions WHERE id=%s", (txn_id,)).fetchone()
        if c == "__clear__":
            data.clear_category(conn, txn_id)
        elif c:
            data.set_category(conn, txn_id, c)
        if was and c:
            _activity.record(
                conn, user, "category",
                "cleared" if c == "__clear__" else "set", target=txn_id,
                label=_activity.txn_label(conn, txn_id),
                detail={"before": was["cat"],
                        "after": None if c == "__clear__" else c,
                        "scope": "one"})
    finally:
        conn.close()
    dest = (back if back.startswith("/") and not back.startswith("//")
            and "\\" not in back else "/transactions")
    return RedirectResponse(dest, status_code=303)


def _cadence_label(frequency: str | None, interval,
                   by_month_day: list[int] | None = None) -> str:
    """A bill cadence in words ("monthly", "every 14 days", "twice a month
    (15th and last day)"). One phrasing for the bills API, the proposal
    emails, the continuity packet and the activity log, so a bill never
    reads two ways in two places."""
    from ..engine.activity import _cadence_words
    return _cadence_words(frequency, interval, by_month_day)


def _num(v) -> float | None:
    """A finite number stored as one, else None (a bool is not a price)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _proposal_summary(p) -> str:
    ev = as_dict(p["evidence"])
    bits = []
    if ev.get("source") == "plaid_recurring":
        # Plaid's own recurring-stream detection, offered as a cross-check
        n = ev.get("n") or 0
        bits.append(f"Plaid sees this recurring — {n} charge{'' if n == 1 else 's'}"
                    + (" (early)" if ev.get("status") == "EARLY_DETECTION" else ""))
    # stored evidence is read by type: a value of another shape (a restored
    # or hand-edited row) reads as no evidence, never as a Bills screen 500
    old, new = _num(ev.get("old")), _num(ev.get("new"))
    try:
        charged = as_date(ev.get("charged_on")) if ev.get("charged_on") else None
    except (TypeError, ValueError, OverflowError):
        charged = None
    if charged and old is not None and new is not None:
        # a price change: the charge that arrived at the new amount
        bits.append(f"charged ${new:,.2f} on {charged.strftime('%m/%d/%y')}, "
                    f"the bill says ${old:,.2f}")
    hits = ev.get("hits")
    if isinstance(hits, int) and not isinstance(hits, bool) and hits > 0:
        cyc = ev.get("cycle_days")
        # a cycle the detector measured is said; an offer filed without
        # one (a twice-a-month series, a Plaid stream) just counts charges
        bits.append(f"{hits} charge{'' if hits == 1 else 's'}"
                    + (f" about every {cyc} days"
                       if isinstance(cyc, int) and not isinstance(cyc, bool)
                       and cyc > 0 else ""))
    mt = ev.get("monthly_totals")
    vals = [v for v in (map(_num, mt.values()) if isinstance(mt, dict) else ())
            if v is not None]
    if vals:
        bits.append(f"${min(vals):,.0f}–${max(vals):,.0f} a month over "
                    f"{len(vals)} month{'' if len(vals) == 1 else 's'}")
    if ev.get("last_seen"):
        # the app's date order; a value that is not a date is shown as stored
        try:
            seen = as_date(ev["last_seen"]).strftime("%m/%d/%y")
        except Exception:                                # noqa: BLE001
            seen = ev["last_seen"]
        bits.append(f"last seen {seen}")
    if ev.get("income"):
        bits.append("looks like a paycheck")
    return " · ".join(bits) or "detected from your ledger"


@router.get("/bills")
def bills_page(user: dict = Depends(_user()), msg: str = ""):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/bills" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


@router.post("/bills/detect",
             dependencies=[Depends(limit("bills_detect", 6, 600))])
def bills_detect(user: dict = Depends(_user())):
    # the whole-ledger pass: rate-limited and one at a time per household
    # (the demo keeps its "Find bills" button; the limit and the single
    # flight are what keep the pool)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        stats = bills.run_single_flight(conn)
    finally:
        conn.close()
    if stats is None:
        raise HTTPException(409, "bill detection is already running")
    n_inc = stats.get("proposed_income", 0)
    n_add = stats["proposed_add"]
    found = (f"{n_inc} income + {n_add - n_inc} bills"
             if n_inc else f"{n_add} new proposals")
    msg = (f"Scan complete: {found}, "
           f"{stats['drift_applied']} amounts updated.")
    return RedirectResponse(f"/bills?msg={quote(msg)}", status_code=303)


@router.post("/bills/proposal")
def bills_proposal(user: dict = Depends(_user()), pid: str = Form(...),
                       action: str = Form(...)):
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        r = bills.apply_proposal(conn, pid, action)
        if not r.get("error"):
            from .api import _log_proposal
            _log_proposal(conn, user, pid, action, r)
    finally:
        conn.close()
    verb = {"approve": "approved", "reject": "rejected"}.get(action, action)
    msg = r.get("error") or f"{verb}: {r.get('approved') or r.get('rejected')}"
    if not r.get("error") and r.get("note"):
        # an approve can undo something the person set (a pinned amount);
        # the form door says so as the JSON door does, never silently
        msg += f" — {r['note']}"
    return RedirectResponse(f"/bills?msg={quote(msg)}", status_code=303)


@router.get("/import")
def import_page(user: dict = Depends(_user()), msg: str = ""):
    # Jinja page retired: the SPA owns the UI — a second server-rendered
    # menu is only a second thing to keep in step. Body below is dead.
    return RedirectResponse("/app/import" + (f"?msg={quote(msg)}" if msg else ""), status_code=303)


# CSV files awaiting a manual column mapping (auto-detect failed). Staged
# in the tenant-bound import_staging table so any worker can
# finish the mapping a different worker started.
def upload_text(data: bytes) -> str:
    """Decode an uploaded text file (CSV, QIF) for the importers.

    UTF-8 is the norm, but spreadsheet "Unicode text" exports are UTF-16
    with a byte-order mark; read as UTF-8 they turn into text full of NUL
    characters, which PostgreSQL cannot store, so they are decoded by their
    mark instead. A file that still holds a NUL after decoding is not text
    this importer can store: refuse it with a reason (a ValueError, the
    importers' user-facing refusal) rather than failing at the first
    insert."""
    import codecs
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        text = data.decode("utf-32", errors="replace")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    if "\x00" in text:
        raise ValueError("this file contains NUL characters, so it isn't "
                         "plain text — export it again as a UTF-8 CSV")
    return cr_records_as_lf(text)


def cr_records_as_lf(text: str) -> str:
    """A file whose records end in a bare CR (an old Mac export, Excel for
    Mac's "CSV (Macintosh)") with its record ends as LF; any other file as
    it came.

    Only a file with no LF at all is read this way, and only the CRs
    outside a quoted field are turned: the bytes inside a field are what an
    import's row id is computed from, so a CRLF or LF file must reach the
    importers exactly as an earlier build read it, or re-importing it would
    land every multi-line row a second time under a new id."""
    if "\n" in text or "\r" not in text:
        return text
    # split on the quote character, the even pieces are outside quotes (a
    # doubled "" inside a field closes and reopens, landing back inside)
    parts = text.split('"')
    parts[::2] = [p.replace("\r", "\n") for p in parts[::2]]
    return '"'.join(parts)


def _stash_csv(conn, account_id: str, amount_sign: str, filename: str,
               text: str, header: list[str]) -> str:
    from ..db import staging
    return staging.put(conn, "csv",
                       files=[(filename, text.encode("utf-8"))],
                       meta={"account_id": account_id,
                             "amount_sign": amount_sign,
                             "header": header})


def remember_when_landed(conn, need: dict | None, names) -> None:
    """Note on a parked upload the names an account picked for it is to be
    remembered under (the new-account name typed, the file's own), so the
    finish that lands its rows remembers the pick (_remember_landed) as
    the upload door does for a file that lands at once. A file still to
    be mapped or placed settles nothing until it lands."""
    token = (need or {}).get("token")
    names = sorted({str(n or "").strip() for n in names} - {""})
    if not isinstance(token, str) or not token or not names:
        return
    from ..engine.compat import jsonb
    conn.execute("UPDATE import_staging SET meta = COALESCE(meta, "
                 "'{}'::jsonb) || %s WHERE token = %s AND idx = 0",
                 (jsonb({"remember_as": names}), token))


def _remember_landed(conn, meta: dict, account_id: str | None) -> None:
    """Remember the account picked for a parked upload, now its rows have
    landed there, under the names its door noted (remember_when_landed).
    A stage parked before those were noted remembers nothing."""
    names = (meta or {}).get("remember_as")
    if not account_id or not isinstance(names, list):
        return
    from .bulk_import import remember_choice
    for typed in names:
        if isinstance(typed, str) and typed.strip():
            remember_choice(conn, typed, account_id)


def _auto_map(header: list[str]) -> dict | None:
    low = {h.strip().lower(): h for h in header}
    mapping = {}
    for field, names in CSV_HEADERS.items():
        for n in names:
            if n in low:
                mapping[field] = low[n]
                break
    if "amount" in mapping:
        # a single signed Amount column wins; stray Debit/Credit matches
        # (e.g. a card-type column) must not flip the importer into
        # dual-column mode
        mapping.pop("debit", None)
        mapping.pop("credit", None)
    if "date" in mapping and "name" in mapping and (
            "amount" in mapping
            or "debit" in mapping or "credit" in mapping):
        return mapping
    return None


OVERSIZE_MSG = "file is larger than 50 MB — export a smaller range"
MAX_UPLOAD = 50 * 1024 * 1024


async def read_capped(file, cap: int = MAX_UPLOAD) -> bytes | None:
    """Stream the upload; None when it blows the cap (never buffers past
    it). Callers with a smaller product limit (receipts: 5 MB) pass their
    own cap so the server never buffers 50 MB just to say no."""
    chunks: list[bytes] = []
    got = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        got += len(chunk)
        chunks.append(chunk)
        if got > cap:
            return None
    return b"".join(chunks)


# A RESTORE archive is not "a file to import": it is the household's whole
# history — every transaction, every receipt image, every attachment — and
# it is the one upload this product promises will work, because it is how
# somebody moves an instance to a new machine. The 50 MB import ceiling
# would make exactly the big ledgers this is FOR unrestorable, and it cannot
# simply be raised because read_capped holds the WHOLE upload in
# memory (a chunk list, then a joined copy: two times the file at the
# moment of the join) — a 500 MB archive would OOM a shared container
# before the restore began.
#
# So the restore door reads to DISK instead (read_restore_capped below) and
# gets its own, larger ceiling. The cost of the ceiling is temp space,
# not RAM.
#
# NOTE the edge: security.UPLOAD_BODY_LIMIT is the ASGI ceiling on the
# whole multipart body and is the SMALLER of the two — it has to move with
# this number, or the request is refused before the handler sees a byte.
RESTORE_MAX_UPLOAD = 500 * 1024 * 1024
# The in-app restore is the only door an export ZIP restores through (the
# host's restore command takes database dumps, not this archive), so the
# refusal names that door's limit rather than sending anyone elsewhere.
RESTORE_OVERSIZE_MSG = ("archive is larger than the 500 MB the restore takes "
                        "(Import, with the export ZIP on its own) — see "
                        "the import guide's limits for what fills an export")


async def read_restore_capped(file, cap: int = RESTORE_MAX_UPLOAD):
    """Stream a restore archive to a temp file and return a bytes-like view
    of it; None when it blows the cap.

    The handler never holds the archive: chunks go straight to disk, and
    what comes back is a read-only memory MAP of that file. A mapping is
    virtual — the bytes stay on disk and are paged in as the ZIP is walked
    — and it is both bytes-like and file-like, so it satisfies a callee
    that wraps its argument in `io.BytesIO` today and (zero-copy) one that
    hands a seekable object straight to `zipfile` tomorrow.

    The temp file is unlinked as soon as it is mapped: the mapping keeps
    the data alive for as long as the restore holds it, and a crash mid-way
    leaves nothing behind to clean up.
    """
    import mmap
    import os
    import tempfile

    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    got = 0
    try:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            got += len(chunk)
            if got > cap:
                return None
            tmp.write(chunk)
        tmp.flush()
        if not got:
            return b""               # an empty file cannot be mapped
        return mmap.mmap(tmp.fileno(), 0, access=mmap.ACCESS_READ)
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:              # noqa: BLE001 — already gone
            pass
        tmp.close()


def restore_result(counts: dict) -> dict:
    """Shape a restore_zip() tally into the import hub's result dict.

    Two things the naive version gets wrong on a large restore:
    `already_present` summed into `rows`, so re-restoring an archive that
    inserted nothing announces tens of thousands of rows; and the notes the
    config check returns (a dropped AI backend, a rerouted role) having
    nowhere to surface, leaving the person to discover the loss later.

    Only the per-table counts are rows written. Every refusal (a row left
    out, and why) is named beside them, never added in; a repair is part
    of its table's written count and is told by the notes."""
    from ..sync import restore
    notes = counts.get("_notes") or []
    refusals = [restore._RESULT_KEY.get(r, r) for r in restore.REFUSALS]
    outcomes = {"_notes", *refusals,
                *(restore._RESULT_KEY.get(r, r) for r in restore.REPAIRS)}
    inserted = {k: v for k, v in counts.items() if k not in outcomes}
    parts = [f"{v} {k}" for k, v in inserted.items()]
    parts += [f"{counts[k]} {k.replace('_', ' ')}"
              for k in refusals if counts.get(k)]
    return {"imported": counts.get("transactions", 0),
            "rows": sum(inserted.values()),
            "warnings": list(notes) or None,
            # the stored credentials the restore did not carry to an address
            # the archive moved, by kind, so a client can say which to retype
            "credentials_dropped": list(
                getattr(counts, "credentials_dropped", None) or []),
            # the rows no reader could read, per table, which a client
            # shows apart from (and above) the result
            "skipped": list(getattr(counts, "skipped", None) or []),
            "source": "Oikonome export restored: " + ", ".join(parts)}


def _dispatch_import_unlocked(conn, account_id: str, amount_sign: str,
                              filename: str, data: bytes,
                              role: str = "", ynab_choice: bool = False
                              ) -> tuple[dict, dict | None]:
    """One import dispatch for BOTH the Jinja route and /api/import.
    Returns (result, mapping_needed). Errors come back in result["error"]
    — never raises, except the authorization refusals below.

    `ynab_choice` is a client saying it can ask the person where each
    account of a multi-account YNAB register goes: such a register is
    then parked and answered with the accounts to place. Every other
    caller — an older app, the no-JS page, a folder import — gets a
    refusal naming the accounts, and nothing is written.

    `role` is the caller's household role. It decides one thing: a `.zip`
    is a whole-ledger RESTORE, which is owner-only. It defaults to the
    empty string — a caller that does not say who it is does not get to
    restore, because the failure that matters here is a new call site
    silently inheriting the most privileged answer."""
    name = (filename or "").lower()
    if name.endswith(".zip") and not permissions.may_restore(role):
        raise HTTPException(403, permissions.RESTORE_DENIED)
    # A `.zip` here is a full-ledger RESTORE
    # (restore_zip merges an entire export into the tenant). Script tokens
    # push rows through this hub (a collector sends CSVs), but a
    # leaked collector token must never be able to inject an attacker's
    # export ZIP. The API import handler flags script-token pushes via the
    # heartbeat PUSH_VIA contextvar ("token"); refuse restore for those.
    # Raised OUTSIDE the try below so it surfaces as a 403, not a swallowed
    # {"error": ...}. Session owners (via="app"/"exec") still restore.
    from ..sync import heartbeat
    if name.endswith(".zip") and heartbeat.PUSH_VIA.get() == "token":
        raise HTTPException(403, "script tokens cannot restore an export ZIP "
                                 "— use a signed-in session to restore")
    # Without this a script token could file-import into
    # ANY account, including ones a live aggregator (plaid/simplefin/mx)
    # owns — polluting a pull source's ledger. Same shape as the ZIP guard:
    # token principals only, raised outside the try so it surfaces as 403.
    if account_id and heartbeat.PUSH_VIA.get() == "token":
        from ..sync import base as sync_base
        try:
            sync_base.assert_token_importable(conn, account_id)
        except PermissionError as e:
            raise HTTPException(403, str(e))
    if name.endswith(".zip"):
        # An export ZIP is restored by the background job, which every door
        # that takes one starts (the Import page, /api/import, the folder
        # import): a large archive outlives the edge timeout in front of a
        # hosted instance, and the restore commits its own transaction
        # before the steps that must follow the commit. Nothing reaches
        # here with one that the checks above let through.
        return {"error": "an export ZIP is restored from the Import page"}, None
    result: dict = {}
    bid = None
    try:
        # a savepoint (the whole transaction on an autocommit handle):
        # an importer that fails part-way takes back every row it
        # wrote, rather than leave a partial batch counting in every
        # total while the person is told the import failed
        with conn.transaction():
            if not account_id:
                raise ValueError("pick the account these transactions belong to")
            if name.endswith((".ofx", ".qfx")):
                bid = batches.create(conn, "ofx", account_id, filename)
                result = ofximport.import_ofx(conn, account_id, data,
                                              batch_id=bid)
            elif name.endswith(".pdf"):
                bid = batches.create(conn, "pdf", account_id, filename)
                # statement → bank heuristic; investment keeps its own keywords
                pdf_sign = (amount_sign if amount_sign in pdfimport.STATEMENT_KINDS
                            else "bank")
                result = pdfimport.import_pdf(
                    conn, account_id, data, amount_sign=pdf_sign, batch_id=bid)
                conf = result.get("confidence")
                label = {"card": "credit-card statement",
                         "investment": "investment statement",
                         "statement": "bank statement",
                         "bank": "bank statement"}.get(pdf_sign, "PDF statement")
                result["source"] = (f"PDF {label} parsed"
                                    + (f" (confidence {conf:.0%})"
                                       if conf is not None else ""))
            elif name.endswith(".qif"):
                text = upload_text(data)
                bid = batches.create(conn, "qif", account_id, filename)
                result = qifimport.import_qif(conn, account_id, text,
                                              batch_id=bid)
            else:
                if amount_sign in ("card", "statement"):
                    raise ValueError(
                        "PDF statement conventions (card / bank statement) "
                        "apply to PDFs — for a CSV pick bank or positive=out "
                        "CSV, or investment for brokerage activity CSVs")
                text = upload_text(data)
                header = csvimport.read_header(text)
                from ..sync import plan_csv as _plan
                # Never auto-import a workplace-plan CSV here: the generic path
                # cannot know which retirement plan the file belongs to, and
                # guessing one window-deletes and overwrites a different plan's
                # ledger and holdings. Refuse and point at the dedicated endpoint
                # that takes an explicit plan.
                if _plan.looks_like_plan_activity(header):
                    raise ValueError(
                        "This looks like a workplace-plan activity CSV. Import "
                        "it through POST /api/import/plan-activity with the "
                        "explicit plan (e.g. 403B, 401A) — the generic importer "
                        "can't tell which plan it belongs to.")
                detected = [
                    (mintimport.looks_like_mint, "mint",
                     mintimport.import_mint, "Mint export detected"),
                    (ynabimport.looks_like_ynab, "ynab",
                     ynabimport.import_ynab, "YNAB register detected"),
                    (competitors.looks_like_monarch, "monarch",
                     competitors.import_monarch, "Monarch export detected"),
                    (competitors.looks_like_copilot, "copilot",
                     competitors.import_copilot, "Copilot export detected"),
                    (competitors.looks_like_simplifi, "simplifi",
                     competitors.import_simplifi, "Simplifi export detected"),
                ]
                for looks, src, imp, label in detected:
                    if looks(header):
                        if src == "ynab":
                            need = _ynab_accounts_needed(
                                conn, account_id, filename, text, ynab_choice)
                            if need is not None:
                                return {}, need
                        bid = batches.create(conn, src, account_id, filename)
                        result = imp(conn, account_id, text, batch_id=bid)
                        result["source"] = label
                        break
                else:
                    mapping = _auto_map(header)
                    if mapping is None:
                        token = _stash_csv(conn, account_id, amount_sign,
                                           filename or "upload.csv",
                                           text, header)
                        # A mapping card of bare selects asks you to confirm a
                        # column mapping blind — at the one moment the file's own
                        # rows are the answer. Ship a few of them; the text is
                        # already parsed and in hand.
                        sample = csvimport.sample_rows(text, header)
                        return {}, {"token": token, "header": header,
                                    "sample": sample,
                                    "filename": filename}
                    bid = batches.create(conn, "csv", account_id, filename)
                    result = csvimport.import_csv(
                        conn, account_id, text, mapping,
                        amount_sign=amount_sign, batch_id=bid)
            if bid is not None and "imported" in result:
                batches.finish(conn, bid, result["imported"])
    except _TokenRefused as e:
        # an authorization refusal, so a 403 — raised here, past the
        # catch-alls below, which would turn it into an import error
        batches.discard(conn, bid)
        raise HTTPException(403, str(e))
    except ValueError as e:                   # deliberate importer guidance
        # wrong file type, missing account, card-convention hint … — meant for
        # the user, show it verbatim (these are NOT internal errors).
        batches.discard(conn, bid)
        result = {"error": str(e)}
    except Exception as e:                     # noqa: BLE001 — UNEXPECTED
        # log the real cause (matches connect_simplefin/account_sync) —
        # import is the most bug-prone path here, and an unlogged failure in
        # it is invisible; keep the raw exception text OUT of the user
        # response (it can carry psycopg column/table detail).
        import logging
        logging.getLogger("oikonome.import").exception("import failed")
        batches.discard(conn, bid)
        result = {"error": f"import failed ({type(e).__name__})"}
    return result, None


class _TokenRefused(Exception):
    """A script token pushed a file it may not import; the dispatcher
    answers 403."""


def _ynab_accounts_needed(conn, account_id: str, filename: str, text: str,
                          ynab_choice: bool) -> dict | None:
    """None for a YNAB register of one account (it imports into the pick
    as it always has); for a register of several, the accounts the person
    must place, with the file parked under a claim token.

    Nothing about a destination is guessed here — not from a YNAB account
    name, not from an id that happens to exist somewhere — so a door that
    cannot ask gets a refusal: a script token, whose collector could only
    have meant one account (403), and a client that does not say it can
    ask (an older app, the no-JS page, a folder import)."""
    from ..db import staging
    from ..sync import heartbeat
    lines = ynabimport.parse(text)
    names = ynabimport.account_names(lines)
    if len(names) <= 1:
        return None
    if heartbeat.PUSH_VIA.get() == "token":
        raise _TokenRefused(
            "script tokens cannot import a YNAB register of several "
            "accounts — export one account at a time")
    if not ynab_choice:
        raise ValueError(ynabimport.multi_account_refusal(names))
    token = staging.put(conn, "ynab",
                        files=[(filename or "register.csv",
                                text.encode("utf-8"))],
                        meta={"account_id": account_id})
    return {"kind": "ynab_accounts", "token": token,
            "filename": filename, "pick": account_id,
            "accounts": ynabimport.summary(conn, lines, account_id)}


IMPORT_ERASED_MSG = "this household is being deleted; nothing was imported"
IMPORT_SYNC_BUSY_MSG = ("a sync is running for this household — try the "
                        "import again in a moment")


def takes_ledger_locks_first(filename: str) -> bool:
    """Whether an import door takes the ledger locks before its importer
    runs. A PDF or OFX/QFX file takes them inside its importer, after its
    slow sandboxed read: taken first, every edit in the household would
    wait out the parse slot and the parse."""
    return not (filename or "").lower().endswith((".pdf", ".ofx", ".qfx"))


@contextlib.contextmanager
def import_write(conn, tenant_id=None, *, ledger_locks: bool = True):
    """The write frame every file-import door lands its rows in. Yields
    False — nothing opened, nothing written — when another sync or import
    holds the household's sync lock; True inside the import's one
    transaction otherwise.

    The sync lock first, OUTSIDE the transaction: every aggregator pull
    takes it before it writes, so a file racing the hourly sync would land
    a row the sync's dedup had not seen, and it is a session lock, so
    released inside the transaction it would free a nudged sync to filter
    its pull against a ledger without the file's rows. Then one
    transaction, which asks `erasure.push_may_write` before its first
    write: the request authenticated before an erasure may have flipped
    the household's status and wiped its rows, and rows written after that
    land under a tenant id nothing ever sweeps again (the domain tables
    have no foreign key to tenants). Then the ledger locks, in the order
    written beside erasure.WRITER_LOCKS. One transaction is also what
    makes an import that fails part-way take back the rows it wrote.

    A household being deleted answers 409 on both branches: the erasure
    holds the sync lock too, so a door refused it must still say why."""
    from .. import erasure
    from ..sync.base import tenant_sync_lock
    if tenant_id is None:
        tenant_id = conn.execute(
            "SELECT current_setting('app.tenant_id', true) AS t"
        ).fetchone()["t"]
    with tenant_sync_lock(conn, str(tenant_id)) as held:
        if not held:
            if erasure.being_deleted(tenant_id, conn):
                raise HTTPException(409, IMPORT_ERASED_MSG)
            yield False
            return
        with conn.transaction():
            if not erasure.push_may_write(conn, tenant_id):
                raise HTTPException(409, IMPORT_ERASED_MSG)
            if ledger_locks:
                from .bulk_import import hold_ledger_write_locks_for_request
                hold_ledger_write_locks_for_request(conn)
            yield True


def dispatch_import(conn, account_id: str, amount_sign: str,
                    filename: str, data: bytes,
                    role: str = "") -> tuple[dict, dict | None]:
    """`_dispatch_import_unlocked` inside `import_write`: the sync lock
    for the whole parse + upsert, like a sync, and the erasure check and
    the ledger locks in one transaction."""
    with import_write(conn, ledger_locks=takes_ledger_locks_first(
            filename)) as held:
        if not held:
            return {"error": IMPORT_SYNC_BUSY_MSG}, None
        return _dispatch_import_unlocked(conn, account_id, amount_sign,
                                         filename, data, role=role)


def _mapping_retry(conn, stash: dict, message: str,
                   kind: str = "csv") -> dict:
    """A refusal the person can act on WITHOUT re-uploading the file.

    The mapping card exists because a column mapping was guessed wrong, and
    the commonest wrong guess of all — pointing `date` at a column that
    holds no dates — is only discovered once the importer is parsing rows,
    which is after the stash has been consumed. Refusing there without
    re-staging leaves the card on screen holding a token that can never
    work again: the same "upload expired" message on every click, and
    nothing telling the person to go back to the drop zone.

    So park the same bytes again and hand back the NEW claim token — the
    card keeps its state, the person fixes the one select that was wrong,
    and submits against the token in this reply. Callers must only reach
    here for a refusal raised BEFORE anything was written; the CSV importer
    parses every row before it touches the database, so a parse refusal
    qualifies and a half-finished import never does.

    Re-staging can itself fail (the tenant's staging budget is full, the
    connection is gone). Then the upload really is unrecoverable, and the
    honest answer says so and marks the reply `expired` — the clients drop
    the card on that, because a card that cannot submit must not stay up.
    """
    from ..db import staging
    try:
        fresh = staging.put(conn, kind, stash["files"], stash["meta"])
    except Exception:                          # noqa: BLE001 — budget, DB…
        import logging
        logging.getLogger("oikonome.import").exception("re-stash failed")
        return {"error": f"{message} — the file is no longer held here, "
                         f"please upload it again",
                "expired": True}
    meta = stash["meta"] or {}
    # header/filename ride along so the no-JS page can redraw its form from
    # the reply alone; the SPA and the app already hold them.
    return {"error": message, "token": fresh,
            "header": meta.get("header") or [],
            "filename": (stash["files"][0][0] if stash["files"] else "")}


def run_mapped_import(conn, token: str, cols: dict) -> dict:
    """`_run_mapped_import_unlocked` inside `import_write` — the mapped
    path writes rows like any other import (see dispatch_import). A held
    lock is refusal shape 1: nothing consumed, resubmit as-is."""
    with import_write(conn) as held:
        if not held:
            return {"error": IMPORT_SYNC_BUSY_MSG}
        return _run_mapped_import_unlocked(conn, token, cols)


def _run_mapped_import_unlocked(conn, token: str, cols: dict) -> dict:
    """Finish a stashed CSV upload with the user-picked column mapping.

    Three shapes of refusal, because the clients have to tell them apart:
      {"error"}                    — nothing was consumed; resubmit as-is.
      {"error", "token": <new>}    — the upload was consumed and re-staged;
                                     resubmit against the token in the reply.
      {"error", "expired": True}   — the upload is gone; re-upload the file.
    """
    for k in ("date_col", "name_col"):
        if not cols.get(k):          # validate BEFORE consuming the stash —
            return {"error": f"{k} is required"}   # a bad request must not
    # The money can be named three ways and the engine takes all of them: a
    # single signed Amount, or a Debit/Credit pair, or ONE side of that pair
    # alone — a withdrawals-only export is a real bank file, and demanding
    # the deposits column it does not have would make it unimportable.
    # Refuse only when nothing at all says how much moved.
    dual = not cols.get("amount_col")
    if dual and not (cols.get("debit_col") or cols.get("credit_col")):
        return {"error": "map a money column: Amount, or Debit (money out) "
                         "and/or Credit (money in)"}
    from ..db import staging
    stash = staging.peek(conn, "csv", token)       # RLS = tenant-bound
    if stash is None:
        # Nothing left to correct a mapping against — an hour-old stage
        # swept by the TTL, a token already spent, or another tenant's.
        return {"error": "upload expired — please upload the file again",
                "expired": True}
    meta = stash["meta"] or {}
    # belt: the mapped-completion path skips dispatch_import's
    # guard — apply the same token rule to the stashed destination.
    # Checked BEFORE the stash is consumed: a 403 raised after the pop is
    # a fourth refusal shape the contract above never names — the client
    # sees neither a new token nor `expired`, and keeps a card holding a
    # token that can never work again. Refusing first leaves the upload
    # where the token still points, which is shape 1.
    from ..sync import heartbeat
    if meta.get("account_id") and heartbeat.PUSH_VIA.get() == "token":
        from ..sync import base as sync_base
        try:
            sync_base.assert_token_importable(conn, meta["account_id"])
        except PermissionError as e:
            raise HTTPException(403, str(e))
    stash = staging.pop(conn, "csv", token)        # destroy the upload
    if stash is None:                              # spent between the two
        return {"error": "upload expired — please upload the file again",
                "expired": True}
    filename, text = stash["files"][0]
    text = text.decode("utf-8", errors="replace")
    mapping = {"date": cols["date_col"],
               "amount": cols.get("amount_col") or None,
               "name": cols["name_col"],
               "merchant": cols.get("merchant_col") or None,
               "category": cols.get("category_col") or None}
    if dual:   # engine signs come straight from the pair (debit = out);
        # an unmapped side is None, which the engine reads as "this file
        # has no rows in that direction", not as a missing mapping
        mapping["debit"] = cols.get("debit_col") or None
        mapping["credit"] = cols.get("credit_col") or None
    # the CSV conventions only — card/statement are PDF conventions and
    # the drop zone refuses them for a CSV before any stash
    sign = meta.get("amount_sign") \
        if meta.get("amount_sign") in ("bank", "plaid", "investment") \
        else "bank"
    def run(aid):
        bid = batches.create(conn, "csv", aid, filename)
        result = csvimport.import_csv(conn, aid, text, mapping,
                                      amount_sign=sign, batch_id=bid)
        batches.finish(conn, bid, result["imported"])
        return result, None
    try:
        typed = str(meta.get("new_account_name") or "").strip()
        if meta.get("account_id") or not typed:
            # a savepoint, so an importer failing part-way takes back
            # every row it wrote; the ledger locks are import_write's
            with conn.transaction():
                result = run(meta.get("account_id"))[0]
                _remember_landed(conn, meta, meta.get("account_id"))
            return result
        # parked under the new-account name the upload typed: the account
        # is decided now, from the mapped rows (bulk_import.import_named),
        # so a card an earlier account already holds lands there. One
        # transaction, so a refusal below takes the new account back too;
        # the ledger locks first, as the upload door takes them
        from .bulk_import import (AccountChoiceNeeded,
                                  hold_ledger_write_locks_for_request,
                                  import_named)
        try:
            with conn.transaction():
                hold_ledger_write_locks_for_request(conn)
                return import_named(conn, typed, sign, run)[1][0]
        except AccountChoiceNeeded as e:
            # the name now leads to two cards sharing a last four: only
            # the upload can ask which, so the file goes back to it
            return {"error": f"{e} (upload it again to choose)",
                    "expired": True}
    except ValueError as e:                   # deliberate importer guidance
        # A mapping the file does not support: an unrecognized date, an
        # amount column of prose, more rows than the cap. import_csv parses
        # every row before it writes any, so none of these has changed the
        # ledger — the mapping is still correctable, and the stash is put
        # back so it can be corrected. The batch row claimed before the
        # parse went with the savepoint it was written in, so correcting a
        # mapping twice leaves no trail of empty imports in the batch list.
        return _mapping_retry(conn, stash, str(e))
    except Exception as e:                     # noqa: BLE001 — UNEXPECTED
        import logging
        logging.getLogger("oikonome.import").exception("mapped import failed")
        # An unexpected failure: the savepoint took back whatever part of
        # the import it wrote, but the cause is unknown, so this is NOT a
        # correctable mapping. The upload does not come back; the card
        # closes and the person starts over, which is the only safe advice.
        return {"error": f"import failed ({type(e).__name__}) — upload the "
                         f"file again to retry",
                "expired": True}


def run_ynab_import(conn, token: str, accounts, remove_earlier) -> dict:
    """`_run_ynab_import_unlocked` inside `import_write`, like every
    import that writes rows (see dispatch_import). A held lock is refusal
    shape 1: nothing consumed, resubmit as-is."""
    with import_write(conn) as held:
        if not held:
            return {"error": IMPORT_SYNC_BUSY_MSG}
        return _run_ynab_import_unlocked(conn, token, accounts,
                                         remove_earlier)


def _ynab_answers(conn, names: list[str], accounts, remove_earlier
                  ) -> tuple[dict, str | dict | None]:
    """The person's answer for each YNAB account, checked: (answers,
    refusal). An answer is an existing visible account id, "skip",
    {"new": "<name>"}, or {"id": "<account id>", "typed": "<name>"} — an
    account picked from those a typed new-account name could mean, with
    that name, so the pick is remembered under what the person typed.
    Every account must be answered, and something must be imported."""
    if not isinstance(accounts, dict):
        return {}, "accounts must map each YNAB account to a destination"
    if remove_earlier is not None and not isinstance(remove_earlier, dict):
        return {}, "remove_earlier must map YNAB accounts to true or false"
    missing = [n for n in names if n not in accounts]
    if missing:
        return {}, ("choose where these YNAB accounts go: "
                    + ", ".join(ynabimport.label(n) for n in missing))
    answers: dict = {}
    ids: set[str] = set()
    for n in names:
        a = accounts[n]
        if a == "skip":
            answers[n] = ("skip",)
        elif isinstance(a, dict) and isinstance(a.get("new"), str) \
                and a["new"].strip():
            answers[n] = ("new", a["new"].strip()[:120])
        elif isinstance(a, str) and a:
            answers[n] = ("id", a, "")
            ids.add(a)
        elif isinstance(a, dict) and isinstance(a.get("id"), str) \
                and a["id"] and isinstance(a.get("typed", ""), str):
            answers[n] = ("id", a["id"], a.get("typed", "").strip()[:120])
            ids.add(a["id"])
        else:
            return {}, (f"choose where “{ynabimport.label(n)}” goes: an "
                        f"account, a new account, or skip")
    if all(v[0] == "skip" for v in answers.values()):
        return {}, ("every YNAB account is skipped — choose where at least "
                    "one goes")
    # a new-account name two moved cards share is refused here, before the
    # upload is consumed: the card keeps its token and the person picks
    # one of the existing accounts it lists
    from .bulk_import import _choice_message, account_choices, stored_name
    for n, v in answers.items():
        if v[0] == "new" and (choices := account_choices(conn, v[1])):
            # the choices go with it, each described: the two cards can
            # read the same, and the account picked is remembered
            return {}, {"error": _choice_message(stored_name(v[1]),
                                                 len(choices)),
                        "choices": choices, "choice_for": n}
    if ids:
        # a hidden account is not a destination: upsert_transactions
        # refuses its rows, and the import would land nothing
        have = {r["id"] for r in conn.execute(
            "SELECT id FROM accounts WHERE id = ANY(%s)"
            "   AND user_removed_at IS NULL", (sorted(ids),)).fetchall()}
        bad = [n for n, v in answers.items() if v[0] == "id"
               and v[1] not in have]
        if bad:
            return {}, ("not an account you can import into: "
                        + ", ".join(ynabimport.label(n) for n in bad)
                        + " — choose another destination")
    return answers, None


def _run_ynab_import_unlocked(conn, token: str, accounts,
                              remove_earlier) -> dict:
    """Finish a parked multi-account YNAB register with the person's answer
    for each YNAB account. The refusal shapes are the mapped CSV's
    (see _run_mapped_import_unlocked), and every check that can refuse
    without writing runs BEFORE the upload is consumed, so the card keeps
    a token that still works."""
    from ..db import staging
    from ..sync import heartbeat
    if not isinstance(token, str):
        return {"error": "token must be a string"}
    if heartbeat.PUSH_VIA.get() == "token":
        raise HTTPException(403, "script tokens cannot import a YNAB "
                                 "register of several accounts")
    stash = staging.peek(conn, "ynab", token)
    if stash is None:
        return {"error": "upload expired — please upload the file again",
                "expired": True}
    meta = stash["meta"] or {}
    pick = meta.get("account_id") or ""
    filename, raw_text = stash["files"][0]
    text = bytes(raw_text).decode("utf-8", errors="replace")
    try:
        names = ynabimport.account_names(ynabimport.parse(text))
    except ValueError as e:
        return {"error": str(e)}
    answers, refusal = _ynab_answers(conn, names, accounts, remove_earlier)
    if refusal:
        return refusal if isinstance(refusal, dict) else {"error": refusal}
    stash = staging.pop(conn, "ynab", token)       # destroy the upload
    if stash is None:                              # spent between the two
        return {"error": "upload expired — please upload the file again",
                "expired": True}
    from .bulk_import import _ensure_account, remember_choice
    try:
        # a savepoint: an import failing part-way takes back the
        # accounts it opened and every row it wrote
        with conn.transaction():
            dest: dict[str, str | None] = {}
            for n, v in answers.items():
                if v[0] == "new":
                    dest[n] = _ensure_account(conn, v[1], "bank")
                elif v[0] == "id":
                    dest[n] = v[1]
                else:
                    dest[n] = None
            places = {d for d in dest.values() if d}
            bid = batches.create(conn, "ynab",
                                 next(iter(places)) if len(places) == 1
                                 else None, filename)
            result = ynabimport.import_ynab(
                conn, pick, text, batch_id=bid, accounts=dest,
                remove_earlier={n: (remove_earlier or {}).get(n) is True
                                for n in names})
            batches.finish(conn, bid, result["imported"])
            # an account picked for a name two cards share is remembered once
            # the register has landed, so the next file is not asked again:
            # under the name the person typed, and under the YNAB account's
            # own (the new-account name the card offers, which the next
            # register spells). remember_choice records only a name that does
            # lead to the pick, so the second is a no-op when it does not.
            for n, v in answers.items():
                if v[0] == "id":
                    for typed in {v[2], n} - {""}:
                        remember_choice(conn, typed, v[1])
            # and the account picked at the upload, when rows landed on it
            if pick in places:
                _remember_landed(conn, meta, pick)
            result["source"] = "YNAB register detected"
            return result
    except ValueError as e:                   # deliberate importer guidance
        # the importer parses and checks every line before it writes one,
        # and the savepoint took back the accounts and batch opened before
        # it, so a refusal here changed nothing: park the upload again and
        # let the card answer against the new token
        return _mapping_retry(conn, stash, str(e), kind="ynab")
    except Exception as e:                     # noqa: BLE001 — UNEXPECTED
        import logging
        logging.getLogger("oikonome.import").exception(
            "YNAB register import failed")
        return {"error": f"import failed ({type(e).__name__}) — upload the "
                         f"file again to retry",
                "expired": True}


# The no-JS form door is the same 50 MB upload as the API hub next to it,
# and an expensive door without a limiter is a door an attacker walks
# through — same budget, so switching flavors buys them nothing.
@router.post("/import",
             dependencies=[Depends(limit("import_upload", 60, 3600))])
async def import_submit(request: Request,
                        user: dict = Depends(_user()),
                        account_id: str = Form(""),
                        amount_sign: str = Form("bank"),
                        file: UploadFile = File(...),
                        password: str = Form(""),
                        totp_code: str = Form(""),
                        recovery_code: str = Form("")):
    # the demo flag can be a tenant checkout and a config read
    await run_in_threadpool(demoguard.deny, user)
    filename = file.filename or ""
    # cap uploads BEFORE buffering — one tenant must not be able to OOM a
    # shared node with a huge or decompression-bomb file. A ZIP is a
    # whole-ledger RESTORE and reads to disk under its own, larger ceiling
    # (read_restore_capped); everything else is one statement file and
    # stays in memory under the import ceiling.
    is_restore = (filename.lower().endswith(".zip")
                  and not user.get("script_token"))
    if is_restore:
        # role first, then the step-up /api/import asks for: the archive
        # repoints mail and AI endpoints, and the background job cannot
        # refuse once started — both before a byte is spooled
        if not permissions.may_restore(user["role"]):
            raise HTTPException(403, permissions.RESTORE_DENIED)
        # the shared demonstration login's step-up proves nothing (its
        # password is handed out), so the endpoints an archive carries are
        # refused to it here as the Settings save refuses them
        await run_in_threadpool(demoguard.deny_shared_grant, user)
        from .app import _require_elevation
        # off the event loop, as the API door does: the legacy password
        # proof hashes and waits on the hasher gate
        await run_in_threadpool(
            lambda: _require_elevation(user, password=password,
                                       totp_code=totp_code,
                                       recovery_code=recovery_code,
                                       as_of_arrival=request))
        data = await read_restore_capped(file)
        oversize_msg = RESTORE_OVERSIZE_MSG
    else:
        data = await read_capped(file)
        oversize_msg = OVERSIZE_MSG

    # A ZIP is a whole-ledger restore — minutes of work that must not hold
    # this POST open. Same background job as /api/import's zip branch (and
    # the same role gate: a MEMBER may import, only owners restore); the
    # no-JS page can't poll, so the note says where progress shows up.
    if data is not None and is_restore:
        if not permissions.may_restore(user["role"]):
            raise HTTPException(403, permissions.RESTORE_DENIED)

        from ..sync import restore_job
        started = await run_in_threadpool(restore_job.start,
                                          str(user["tenant_id"]), data)
        if started.get("erased"):
            # what every other file import answers a household being
            # deleted (import_write)
            raise HTTPException(409, IMPORT_ERASED_MSG)
        if not started.get("error"):
            started = {"source": "restore started — it keeps running in "
                                 "the background; reload this page to see "
                                 "it land ('restored' shows in the recent "
                                 "imports below when done)"}
        def _page_parts():
            conn = tenancy.tenant_connect(user["tenant_id"])
            try:
                return _accounts(conn), batches.recent(conn)
            finally:
                conn.close()
        accounts, recent = await run_in_threadpool(_page_parts)
        return _tpl("import.html", title="Import", centered=False,
                    accounts=accounts, result=started, recent=recent)

    # parse + upsert are CPU- and DB-bound: off the event loop, exactly
    # like /api/import — the container runs ONE uvicorn worker, so a
    # multi-minute import on it holds the whole instance (every tenant,
    # readyz included) hostage behind this coroutine.
    def _run():
        conn = tenancy.tenant_connect(user["tenant_id"])
        try:
            if data is None:
                return _tpl("import.html", title="Import", centered=False,
                            accounts=_accounts(conn),
                            result={"error": oversize_msg},
                            recent=batches.recent(conn))
            result, mapping_needed = dispatch_import(
                conn, account_id, amount_sign, filename, data,
                role=user["role"])
            if mapping_needed:
                return _tpl("import.html", title="Import", centered=False,
                            accounts=_accounts(conn), result=None,
                            recent=batches.recent(conn),
                            mapping_needed=mapping_needed)
            return _tpl("import.html", title="Import", centered=False,
                        accounts=_accounts(conn), result=result,
                        recent=batches.recent(conn))
        finally:
            conn.close()

    return await run_in_threadpool(_run)


@router.post("/import/mapped")
def import_mapped(user: dict = Depends(_user()), token: str = Form(...),
                  date_col: str = Form(...), amount_col: str = Form(""),
                  name_col: str = Form(...), merchant_col: str = Form(""),
                  category_col: str = Form(""), debit_col: str = Form(""),
                  credit_col: str = Form("")):
    demoguard.deny(user)
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        result = run_mapped_import(conn, token, {
            "date_col": date_col, "amount_col": amount_col,
            "name_col": name_col, "merchant_col": merchant_col,
            "category_col": category_col, "debit_col": debit_col,
            "credit_col": credit_col})
        # A correctable refusal re-stashes the upload under a new token, so
        # draw the form again with it — the no-JS page keeps the same
        # promise the SPA does: fix the column that was wrong and submit
        # again, without hunting for the file a second time.
        again = None
        if result.get("error") and result.get("token"):
            again = {"token": result["token"],
                     "header": result.get("header") or [],
                     "filename": result.get("filename") or ""}
        elif result.get("error") and not result.get("expired"):
            # shape 1 — nothing was consumed and the SAME token still
            # works, so the form must come back with it. Reachable from
            # this page: only date and name are marked required, so a
            # submit with no money column lands here. Without the redraw
            # the refusal drops the form and the still-valid upload is
            # unreachable except by uploading it again.
            from ..db import staging
            held = staging.peek(conn, "csv", token)
            if held is not None:
                meta = held["meta"] or {}
                again = {"token": token,
                         "header": meta.get("header") or [],
                         "filename": (held["files"][0][0]
                                      if held["files"] else "")}
        return _tpl("import.html", title="Import", centered=False,
                    accounts=_accounts(conn), result=result,
                    mapping_needed=again,
                    recent=batches.recent(conn))
    finally:
        conn.close()


@router.post("/import/rollback")
def import_rollback(user: dict = Depends(_user()), batch_id: str = Form(...),
                    force_kept: str = Form("")):
    demoguard.deny(user)
    from ..sync.base import SyncRunning
    # the same contract as /api/import/rollback: rows held only by a note
    # naming no feed account are deleted only on the owner's literal
    # force_kept=true; otherwise the undo changes nothing and says how many
    force = force_kept == "true"
    if force and (user.get("role") != "owner" or user.get("script_token")):
        raise HTTPException(403, "owner only")
    conn = tenancy.tenant_connect(user["tenant_id"])
    try:
        n = batches.rollback(conn, batch_id, force_kept=force,
                             ask_first=not force)
    except batches.KeptRowsUnconfirmed as e:
        from .api import kept_rows_refusal
        return kept_rows_refusal(user, e)
    except (SyncRunning, batches.ArchivedBusinessRows) as e:
        # nothing was deleted: say so on the page, like the other refusals
        return RedirectResponse(f"/import?msg={quote(str(e))}",
                                status_code=303)
    finally:
        conn.close()
    msg = f"{int(n)} rows removed."
    if getattr(n, "warning", None):
        msg += f" {n.warning}"
    return RedirectResponse(f"/import?msg={quote(msg)}", status_code=303)
