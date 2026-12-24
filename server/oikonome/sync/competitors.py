"""Importers for other personal-finance apps' exports: Monarch Money,
Copilot, Simplifi. Each is a known CSV schema with its own sign
convention, auto-detected by header shape in the /import dispatcher.
If a vendor changes their export, the generic CSV column-mapper is the
fallback — these detectors only claim files they're sure about.

Sign conventions (normalized to the engine's positive = money out):
  * Monarch: signed amounts, bank-style (negative = expense) → flip.
  * Copilot: positive = expense already (plaid-like)… BUT income rows are
    negative; kept as-is.
  * Simplifi: signed amounts, bank-style (negative = out) → flip.

Category strings are vendor/user-defined and mostly ride along in raw —
EXCEPT flow strings (card payments / transfers), which map through the
shared sync.flowmap table to spend-excluded categories; letting them
through as vendor strings makes card-payment months double-count as spend.
Copilot additionally carries a `type` column ("internal transfer") and an
`excluded` flag — both honored as TRANSFER_* so they stay spend-excluded.
"""

from __future__ import annotations

import datetime as dt
from typing import Callable

from ..engine.compat import as_date
from . import flowmap
from .base import (FileRowCount, FileImportIds, Transaction, check_split_accounts,
                   drop_before_history, ensure_split_account, split_former,
                   tally_split, upsert_transactions)
from .csvimport import (bounded_dict_reader, check_width, date_order,
                        left_out_warnings, lowered, parse_money_text,
                        scrub_identifiers)
from .rowcap import capped
from .dedup import Deduper

MONARCH_COLUMNS = {"date", "merchant", "category", "account",
                   "original statement", "amount"}
COPILOT_COLUMNS = {"date", "name", "amount", "status", "category",
                   "account"}
SIMPLIFI_COLUMNS = {"date", "payee", "amount", "account", "category"}
# the widest header any of these exports is accepted with (see _generic)
REGISTER_MAX_COLUMNS = 40


def _low(header: list[str]) -> set[str]:
    return {h.strip().lower().lstrip('"') for h in header}


def looks_like_monarch(header: list[str]) -> bool:
    return MONARCH_COLUMNS <= _low(header)


def looks_like_copilot(header: list[str]) -> bool:
    h = _low(header)
    return COPILOT_COLUMNS <= h and "original statement" not in h


def looks_like_simplifi(header: list[str]) -> bool:
    h = _low(header)
    # Simplifi has Payee (Monarch has Merchant; Copilot has Name)
    return SIMPLIFI_COLUMNS <= h and "merchant" not in h and "name" not in h


def _date(s: str, order: str = "mdy") -> dt.date:
    fmts = (("%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%d/%m/%y") if order == "mdy"
            else ("%d/%m/%Y", "%d/%m/%y", "%m/%d/%Y", "%m/%d/%y"))
    for fmt in ("%Y-%m-%d", *fmts):
        try:
            d = dt.datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
        # strptime accepts years 1-9999; a year the rest of the app cannot
        # read must refuse the file here, not break every later reader
        return as_date(d)
    raise ValueError(f"unrecognized date: {s!r}")


def _money(s: str) -> float:
    """An amount cell by the CSV rule (sign, accounting parentheses, either
    separator convention): dropping every comma read "12,50" as 1250."""
    s = (s or "").strip()
    return parse_money_text(s) if s else 0.0


def _vendor_category(low: dict, amount: float) -> tuple[str | None, str | None]:
    """Monarch/Simplifi: only the flow strings map; the rest ride in raw."""
    return flowmap.flow_category(low.get("category"), amount)


def _copilot_category(low: dict, amount: float) -> tuple[str | None, str | None]:
    """Copilot: `type` = "internal transfer" and the `excluded` flag both
    mean "not spend" → TRANSFER_* (spend-excluded); then the shared map."""
    if (low.get("type") or "").strip().lower() == "internal transfer":
        return flowmap.transfer_category(amount), None
    excluded = (low.get("excluded") or "").strip().lower()
    if excluded not in ("", "false", "0", "no"):
        return flowmap.transfer_category(amount), None
    return flowmap.flow_category(low.get("category"), amount)


def _generic(conn, account_id: str, text: str, *, prefix: str,
             name_col: str, merchant_col: str | None, flip: bool,
             batch_id: str | None,
             categorize: Callable = _vendor_category) -> dict:
    reader = bounded_dict_reader(text)
    # each row is a dict over the whole header, twice (the lower-cased
    # copy), so the width is bounded before a row is read — these exports
    # carry about a dozen columns, the same register shape as Mint/YNAB
    check_width(reader.fieldnames, REGISTER_MAX_COLUMNS)
    parsed: list[tuple] = []
    # day-first or month-first is decided per FILE (csvimport.date_order)
    # overflow cells past the header arrive under the key None (a trailing
    # comma, an unquoted comma in a memo) — dropped, not fatal to the file
    rows = [{k: v for k, v in row.items() if k is not None}
            for row in capped(reader, what="transactions")]
    lows = lowered(rows)
    order = date_order(low.get("date", "") for low in lows)
    left_out = 0
    for row, low in zip(rows, lows):
        if not low.get("date", "").strip() or not low.get(
                "amount", "").strip():
            left_out += any(v.strip() for v in low.values())
            continue
        date = _date(low["date"], order)
        amount = _money(low["amount"])
        if flip:
            amount = -amount
        merchant = (low.get(merchant_col) or "").strip() if merchant_col else ""
        name = (low.get(name_col) or "").strip() or merchant or "?"
        parsed.append((date, amount, name, merchant, low, dict(row)))

    # these exports are whole-household files with an `account` column,
    # and merging every vendor account into the one hub-selected account —
    # checking + credit card + savings as a single ledger — corrupts
    # transfers, balances and spend. One vendor account →
    # the user's pick (unchanged). Several → split: each vendor account
    # gets its own (stable, re-import-safe) manual account, and the result
    # says exactly where the rows went.
    vendor_accounts = {(p[4].get("account") or "").strip() for p in parsed}
    vendor_accounts.discard("")
    if len(vendor_accounts) <= 1:
        return {**_import_into(conn, account_id, parsed, prefix=prefix,
                               batch_id=batch_id, categorize=categorize),
                "warnings": left_out_warnings(left_out)}
    by_vendor: dict[str, list[tuple]] = {}
    for p in parsed:
        by_vendor.setdefault((p[4].get("account") or "?").strip(), []).append(p)
    total = {"imported": 0, "matched": 0, "rows": 0, "skipped_duplicates": 0,
             "split_accounts": {}, "warnings": left_out_warnings(left_out)}
    check_split_accounts(by_vendor)
    run_ids: dict = {}          # one FileImportIds per target across the run
    for vendor_name in sorted(by_vendor):
        # ensure_split_account (sync.base, shared with Mint/OFX): the same
        # account on every re-import (account_sources), never clobbers
        # existing rows, shared type inference
        target = ensure_split_account(
            conn, prefix, vendor_name,
            lines=[(p[0], p[1], p[2]) for p in by_vendor[vendor_name]])
        out = _import_into(conn, target, by_vendor[vendor_name],
                           prefix=prefix, batch_id=batch_id,
                           categorize=categorize,
                           former=split_former(prefix, vendor_name, target),
                           ids=run_ids.setdefault(
                               target, FileImportIds(prefix, target)))
        for k in ("imported", "matched", "rows", "skipped_duplicates"):
            total[k] += out[k]
        tally_split(total["split_accounts"], vendor_name,
               out["imported"])
    total["note"] = (f"file contains {len(by_vendor)} accounts — split "
                     f"into one account per vendor account (the selected "
                     f"account was not used)")
    return total


def _import_into(conn, account_id: str, parsed: list[tuple], *, prefix: str,
                 batch_id: str | None, categorize: Callable,
                 former: tuple[str, ...] = (),
                 ids: "FileImportIds | None" = None) -> dict:
    deduper = Deduper(conn, account_id, prefix, [p[0] for p in parsed])
    txns: list[Transaction] = []
    if ids is None:
        ids = FileImportIds(prefix, account_id, former=former)
    else:
        ids.also_former(former)
    skipped_dupes = 0
    covered = deduper.covered([p[:4] for p in parsed])
    for (date, amount, name, merchant, low, raw), held in zip(parsed, covered):
        if held:
            skipped_dupes += 1
            continue
        tid = ids.id_for(date, amount, name)
        primary, detailed = categorize(low, amount)
        txns.append(Transaction(
            id=tid, account_id=account_id, date=date, amount=amount,
            name=name, merchant_name=merchant or None,
            category_primary=primary, category_detailed=detailed,
            # same account/routing-column scrub as mint/ynab/qif — a
            # vendor export that grows such a column must not land it
            # verbatim in raw, which rides /export unredacted
            raw=scrub_identifiers(raw)))
    txns = ids.resolve(conn, txns)
    # the household's history window (Settings → how far back): rows
    # dated before it are left out and counted, never written
    txns, skipped_older = drop_before_history(conn, txns)
    if batch_id:
        from . import batches
        batches.tag(conn, txns, batch_id)
    count = FileRowCount(conn, txns)
    upsert_transactions(conn, txns)
    added, matched = count.after()
    return {"imported": added, "matched": matched, "rows": len(txns),
            "skipped_duplicates": skipped_dupes,
            "skipped_older": skipped_older}


def import_monarch(conn, account_id: str, text: str,
                   batch_id: str | None = None) -> dict:
    return _generic(conn, account_id, text, prefix="monarch",
                    name_col="original statement", merchant_col="merchant",
                    flip=True, batch_id=batch_id)


def import_copilot(conn, account_id: str, text: str,
                   batch_id: str | None = None) -> dict:
    return _generic(conn, account_id, text, prefix="copilot",
                    name_col="name", merchant_col="name",
                    flip=False, batch_id=batch_id,
                    categorize=_copilot_category)


def import_simplifi(conn, account_id: str, text: str,
                    batch_id: str | None = None) -> dict:
    return _generic(conn, account_id, text, prefix="simplifi",
                    name_col="payee", merchant_col="payee",
                    flip=True, batch_id=batch_id)
