"""Mint export importer — tier 1 of the import hub.

Mint's transactions.csv is a FIXED schema: Date, Description,
Original Description, Amount, Transaction Type, Category, Account Name,
Labels, Notes. Amount is always positive; "Transaction Type"
(debit/credit) carries the direction → debit = money out = engine
positive. Categories map to the engine's primaries through the table
below; "Transfer" resolves direction by sign; unknown categories pass
through as None (the display falls back gracefully).

ids: mint:<sha1(account|date|cents|desc|occurrence)> — idempotent, and
identical same-day rows survive via the occurrence counter. Cross-source
dedup reuses csvimport's ±3-day window.

Multi-account files: "Account Name" carries the
Mint-side account; >1 distinct name splits per account exactly like the
other-app importers (one account per source, re-import-safe, shared type
inference), with per-account counts in the result.
"""

from __future__ import annotations

import datetime as dt

from ..engine.compat import as_date
from . import flowmap
from .base import (FileRowCount, FileImportIds, Transaction, check_split_accounts,
                   drop_before_history, ensure_split_account, split_former,
                   tally_split, upsert_transactions)
from .csvimport import (bounded_dict_reader, date_order, left_out_warnings,
                        lowered, parse_money_text, scrub_identifiers)
from .rowcap import capped
from .dedup import Deduper

MINT_COLUMNS = {"date", "description", "amount", "transaction type",
                "category", "account name"}


# The register's own columns number about a dozen. Every row becomes a
# dict over the header (twice, with the lower-cased copy) and its raw
# copy, so the row cap alone does not bound the memory: a header of a
# thousand empty columns over the capped row count is a few MB of file
# and gigabytes of dicts, in the process every household shares. A
# header past this is refused before a row is read.
MAX_COLUMNS = 40


def _check_width(fieldnames) -> None:
    if fieldnames is not None and len(fieldnames) > MAX_COLUMNS:
        raise ValueError(
            f"this file has {len(fieldnames):,} columns (max "
            f"{MAX_COLUMNS}) — export the register as it comes, without "
            f"added columns")

CATEGORY_MAP = {
    "Groceries": "FOOD_AND_DRINK", "Restaurants": "FOOD_AND_DRINK",
    "Fast Food": "FOOD_AND_DRINK", "Coffee Shops": "FOOD_AND_DRINK",
    "Alcohol & Bars": "FOOD_AND_DRINK", "Food & Dining": "FOOD_AND_DRINK",
    "Gas & Fuel": "TRANSPORTATION", "Parking": "TRANSPORTATION",
    "Rental Car & Taxi": "TRANSPORTATION",
    "Public Transportation": "TRANSPORTATION",
    "Auto & Transport": "TRANSPORTATION", "Auto Insurance": "TRANSPORTATION",
    "Auto Payment": "TRANSPORTATION", "Service & Parts": "TRANSPORTATION",
    "Tolls": "TRANSPORTATION",
    "Hotel": "TRAVEL", "Air Travel": "TRAVEL", "Travel": "TRAVEL",
    "Vacation": "TRAVEL",
    "Entertainment": "ENTERTAINMENT", "Movies & DVDs": "ENTERTAINMENT",
    "Music": "ENTERTAINMENT", "Amusement": "ENTERTAINMENT",
    "Arts": "ENTERTAINMENT", "Newspapers & Magazines": "ENTERTAINMENT",
    "Sports": "ENTERTAINMENT", "Books": "ENTERTAINMENT",
    "Bills & Utilities": "RENT_AND_UTILITIES",
    "Utilities": "RENT_AND_UTILITIES", "Mobile Phone": "RENT_AND_UTILITIES",
    "Internet": "RENT_AND_UTILITIES", "Television": "RENT_AND_UTILITIES",
    "Mortgage & Rent": "RENT_AND_UTILITIES",
    "Home Phone": "RENT_AND_UTILITIES",
    "Home Insurance": "RENT_AND_UTILITIES",
    "Home Improvement": "HOME_IMPROVEMENT",
    "Home Supplies": "HOME_IMPROVEMENT", "Furnishings": "HOME_IMPROVEMENT",
    "Lawn & Garden": "HOME_IMPROVEMENT", "Home Services": "HOME_IMPROVEMENT",
    "Home": "HOME_IMPROVEMENT",
    "Doctor": "MEDICAL", "Dentist": "MEDICAL", "Pharmacy": "MEDICAL",
    "Health & Fitness": "MEDICAL", "Eyecare": "MEDICAL",
    "Health Insurance": "MEDICAL",
    "Gym": "PERSONAL_CARE", "Hair": "PERSONAL_CARE",
    "Personal Care": "PERSONAL_CARE", "Spa & Massage": "PERSONAL_CARE",
    "Laundry": "PERSONAL_CARE",
    "Pets": "GENERAL_MERCHANDISE",
    "Pet Food & Supplies": "GENERAL_MERCHANDISE",
    "Veterinary": "GENERAL_SERVICES",
    "Babies & Kids": "GENERAL_MERCHANDISE",
    "Baby Supplies": "GENERAL_MERCHANDISE", "Kids": "GENERAL_MERCHANDISE",
    "Toys": "GENERAL_MERCHANDISE", "Kids Activities": "ENTERTAINMENT",
    "Child Support": "GENERAL_SERVICES", "Education": "GENERAL_SERVICES",
    "Tuition": "GENERAL_SERVICES",
    "Student Loan": "LOAN_PAYMENTS", "Loans": "LOAN_PAYMENTS",
    "Loan Payment": "LOAN_PAYMENTS",
    "Shopping": "GENERAL_MERCHANDISE", "Clothing": "GENERAL_MERCHANDISE",
    "Electronics & Software": "GENERAL_MERCHANDISE",
    "Sporting Goods": "GENERAL_MERCHANDISE",
    "Hobbies": "GENERAL_MERCHANDISE",
    "Office Supplies": "GENERAL_MERCHANDISE", "Printing": "GENERAL_SERVICES",
    "Shipping": "GENERAL_SERVICES", "Gift": "GENERAL_MERCHANDISE",
    "Gifts & Donations": "GENERAL_MERCHANDISE",
    "Charity": "GOVERNMENT_AND_NON_PROFIT",
    "Subscriptions": "GENERAL_SERVICES",
    "Business Services": "GENERAL_SERVICES", "Legal": "GENERAL_SERVICES",
    "Financial": "GENERAL_SERVICES",
    "Bank Fee": "BANK_FEES", "Finance Charge": "BANK_FEES",
    "Late Fee": "BANK_FEES", "Service Fee": "BANK_FEES",
    "ATM Fee": "BANK_FEES", "Fees & Charges": "BANK_FEES",
    "Taxes": "GOVERNMENT_AND_NON_PROFIT",
    "Federal Tax": "GOVERNMENT_AND_NON_PROFIT",
    "State Tax": "GOVERNMENT_AND_NON_PROFIT",
    "Local Tax": "GOVERNMENT_AND_NON_PROFIT",
    "Cash & ATM": "TRANSFER_OUT", "Withdrawal": "TRANSFER_OUT",
    "Deposit": "TRANSFER_IN", "Investment": "TRANSFER_OUT",
    "Investments": "TRANSFER_OUT", "Buy": "TRANSFER_OUT",
    "Sell": "TRANSFER_IN",
    "Paycheck": "INCOME", "Income": "INCOME", "Interest Income": "INCOME",
    "Bonus": "INCOME", "Reimbursement": "INCOME", "Rental Income": "INCOME",
    "Returned Purchase": "INCOME", "Credit Card Cashback": "INCOME",
}
# The taxes on what a person earns. The business books keep the owner's own
# tax off the P&L, and count it as tax already paid, by this detail alone
# (books._is_owner_tax), as they do for a bank feed's row. Property and sales
# tax are costs and get no such label.
TAX_PAYMENT = "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"
_INCOME_TAX = frozenset({"Taxes", "Federal Tax", "State Tax", "Local Tax"})
# card settlements + transfer-ish strings map through the SHARED flow map
# (sync.flowmap) so every importer excludes them from spend identically


def looks_like_mint(header: list[str]) -> bool:
    return MINT_COLUMNS <= {h.strip().lower() for h in header}


def _date(s: str, order: str = "mdy") -> dt.date:
    fmts = (("%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%d/%m/%y") if order == "mdy"
            else ("%d/%m/%Y", "%d/%m/%y", "%m/%d/%Y", "%m/%d/%y"))
    for fmt in (*fmts, "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            continue
        # a year the rest of the app cannot read is refused, never stored
        return as_date(d)
    raise ValueError(f"unrecognized Mint date: {s!r}")


def import_mint(conn, account_id: str, text: str,
                batch_id: str | None = None) -> dict:
    reader = bounded_dict_reader(text)
    _check_width(reader.fieldnames)
    parsed: list[tuple] = []
    # day-first or month-first is decided per FILE (csvimport.date_order)
    # overflow cells past the header arrive under the key None (a trailing
    # comma, an unquoted comma in a memo) — dropped, not fatal to the file
    rows = [{k: v for k, v in row.items() if k is not None}
            for row in capped(reader, what="transactions")]
    lows = lowered(rows)
    order = date_order(low.get("date", "") for low in lows)
    left_out = undirected = 0
    for row, low in zip(rows, lows):
        if not low.get("date", "").strip() or not low.get(
                "amount", "").strip():
            left_out += any(v.strip() for v in low.values())
            continue
        date = _date(low["date"], order)
        # the CSV rule, so a decimal-comma cell is not read 100x too large
        amt = abs(parse_money_text(low["amount"]))
        # debit = money out = engine positive; credit = in = negative
        way = low.get("transaction type", "").strip().lower()
        if way not in ("debit", "credit"):
            # Mint's amounts carry no sign: only this column says which way
            # the money went, and a guess books a purchase as income
            undirected += 1
            continue
        amount = amt if way == "debit" else -amt
        name = (low.get("original description", "").strip()
                or low.get("description", "").strip() or "?")
        merchant = (low.get("description") or "").strip() or None
        cat_raw = low.get("category", "").strip()
        acct = (low.get("account name") or "").strip()
        # the WHOLE source row rides into transactions.raw, and detection is
        # by column SUBSET (looks_like_mint), so a re-export carrying its
        # bank's "Account Number" column imports as Mint and would store it
        # verbatim in a column that leaves through /export. Mint's own
        # "Account Name" is a nickname, not an identifier — it is kept (the
        # per-account split reads it), with any full number in it cut to
        # the last four on write, as the account's own name is.
        parsed.append((date, amount, name, merchant, cat_raw, acct,
                       scrub_identifiers(row)))

    # A Mint transactions.csv is a whole-household file with an "Account
    # Name" column. Merging every Mint account into the one hub-selected
    # account would put checking + cards + savings in a single ledger, which
    # corrupts transfers, balances, and spend. Same split as the other
    # importers: one Mint account → the user's pick (unchanged); several → each gets its own stable,
    # re-import-safe manual account, with per-account counts reported.
    warnings = left_out_warnings(left_out) + left_out_warnings(
        undirected, "the Transaction Type does not say debit or credit")
    mint_accounts = {p[5] for p in parsed if p[5]}
    if len(mint_accounts) <= 1:
        return {**_import_into(conn, account_id, parsed, batch_id=batch_id),
                "warnings": warnings}
    by_acct: dict[str, list[tuple]] = {}
    for p in parsed:
        by_acct.setdefault(p[5] or "?", []).append(p)
    total = {"imported": 0, "matched": 0, "rows": 0, "skipped_duplicates": 0,
             "split_accounts": {}, "warnings": warnings}
    check_split_accounts(by_acct)
    run_ids: dict = {}          # one FileImportIds per target across the run
    for mint_name in sorted(by_acct):
        target = ensure_split_account(
            conn, "mint", mint_name,
            lines=[(p[0], p[1], p[2]) for p in by_acct[mint_name]])
        out = _import_into(conn, target, by_acct[mint_name],
                           batch_id=batch_id,
                           former=split_former("mint", mint_name, target),
                           ids=run_ids.setdefault(
                               target, FileImportIds("mint", target)))
        for k in ("imported", "matched", "rows", "skipped_duplicates"):
            total[k] += out[k]
        # keyed by the name as the account holds it: the full number of
        # an account named by its number never reaches the response
        tally_split(total["split_accounts"], mint_name,
               out["imported"])
    total["note"] = (f"file contains {len(by_acct)} accounts — split "
                     f"into one account per Mint account (the selected "
                     f"account was not used)")
    return total


def _import_into(conn, account_id: str, parsed: list[tuple], *,
                 batch_id: str | None, former: tuple[str, ...] = (),
                 ids: "FileImportIds | None" = None) -> dict:
    deduper = Deduper(conn, account_id, "mint", [p[0] for p in parsed])
    txns: list[Transaction] = []
    if ids is None:
        ids = FileImportIds("mint", account_id, former=former)
    else:
        ids.also_former(former)
    skipped_dupes = 0
    covered = deduper.covered([p[:4] for p in parsed])
    for (date, amount, name, merchant, cat_raw, _acct, raw), held in zip(
            parsed, covered):
        if held:
            skipped_dupes += 1
            continue
        primary, detailed = flowmap.flow_category(cat_raw, amount)
        if primary is None:
            primary = CATEGORY_MAP.get(cat_raw)
            if cat_raw in _INCOME_TAX and amount > 0:
                detailed = TAX_PAYMENT
        tid = ids.id_for(date, amount, name)
        txns.append(Transaction(
            id=tid, account_id=account_id, date=date, amount=amount,
            name=name, merchant_name=merchant,
            category_primary=primary, category_detailed=detailed,
            raw={**raw, "_mint_category": cat_raw}))
    txns = ids.resolve(conn, txns)
    # a row somebody filed under a category of their own is not relabeled by
    # importing its file again: the label would take it off the business
    # books, whatever they called it
    taxed = [t.id for t in txns if t.category_detailed == TAX_PAYMENT]
    theirs = {r["id"] for r in conn.execute(
        "SELECT id FROM transactions WHERE id = ANY(%s)"
        " AND category_override IS NOT NULL", (taxed,)).fetchall()
        } if taxed else set()
    for t in txns:
        if t.id in theirs:
            t.category_detailed = None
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
