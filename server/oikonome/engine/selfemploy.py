"""Self-employed tax hygiene.

Mileage (standard rate), home-office (simplified method), quarterly estimated
taxes (SE + income), a simple balance sheet, and 1099-NEC vendor tracking. All
feed / lean on the P&L. Everything here is an ESTIMATE, clearly labeled as
one: Oikonome categorizes and estimates; the CPA files. Not tax advice.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from decimal import Decimal

# IRS standard mileage rate (business), by the date it takes effect. The
# rate is usually set each December for the coming year, but the IRS can
# revise it mid-year (2026: 72.5¢ from Jan 1, 76¢ from Jul 1), so the table is
# keyed by effective date, not tax year, and every trip is priced at the rate
# in force on its own date. A date past the last entry takes the latest known
# rate — the user can confirm.
_MILEAGE_RATE = (
    (dt.date(2023, 1, 1), 0.655),
    (dt.date(2024, 1, 1), 0.67),
    (dt.date(2025, 1, 1), 0.70),
    (dt.date(2026, 1, 1), 0.725),
    (dt.date(2026, 7, 1), 0.76),
)
SE_TAX_RATE = 0.153          # 12.4% Social Security + 2.9% Medicare (combined)
SS_RATE = 0.124             # Social Security portion — capped at the wage base
MEDICARE_RATE = 0.029       # Medicare portion — no cap
# Social Security wage base by year (published annually); a year not listed
# falls back to the latest known. Above the base only Medicare applies.
_SS_WAGE_BASE = {2023: 160200, 2024: 168600, 2025: 176100, 2026: 184500}
SE_BASE_FACTOR = 0.9235      # net SE earnings are 92.35% of net profit
HOME_OFFICE_RATE = 5.0       # simplified method: $5 / sq ft …
HOME_OFFICE_MAX_SQFT = 300   # … up to 300 sq ft ($1,500 cap)
# 1099-NEC reporting threshold by the calendar year the payments were made
# in. It sat at $600 for decades; payments made from 2026 on are reportable
# at $2,000, indexed for inflation from 2027. A year before the table takes
# $600, a year past it the latest known figure — the user can confirm.
_1099_THRESHOLD = {2025: 600.0, 2026: 2000.0}


def mileage_rate(on: dt.date | int | None = None) -> float:
    """The business rate in force on a date (default today). An int is a tax
    year and yields the rate in force at that year's end — the single figure
    to quote when a year needs one, e.g. a year with no trips yet."""
    if on is None:
        on = dt.date.today()
    elif isinstance(on, int):
        on = dt.date(on, 12, 31)
    rate = _MILEAGE_RATE[0][1]
    for start, r in _MILEAGE_RATE:
        if on >= start:
            rate = r
    return rate


def ss_wage_base(year: int) -> int:
    return _SS_WAGE_BASE.get(year, _SS_WAGE_BASE[max(_SS_WAGE_BASE)])


def reportable_1099_threshold(year: int) -> float:
    """What a contractor must be paid in `year` before a 1099-NEC is due."""
    if year < min(_1099_THRESHOLD):
        return _1099_THRESHOLD[min(_1099_THRESHOLD)]
    return _1099_THRESHOLD.get(year, _1099_THRESHOLD[max(_1099_THRESHOLD)])


# ---- mileage ---------------------------------------------------------------

def check_trip(miles) -> float:
    """A trip's miles as the table takes them, or ValueError: the one
    judgement both doors that write a trip apply, the Business page's and
    a restore's archived row."""
    try:
        m = round(float(miles), 1)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("miles must be a number")
    # NaN passes both range checks (its comparisons are all False)
    if not math.isfinite(m):
        raise ValueError("miles must be a number")
    if m <= 0:
        raise ValueError("miles must be positive")
    # NUMERIC(10,1) tops out just under a billion — past that psycopg raises
    # NumericValueOutOfRange, a 500 where the caller deserves the same 400
    # the "must be positive" check gives.
    if m > 999_999_999.9:
        raise ValueError("miles is too large")
    return m


def add_trip(conn, entity_id: str, *, date, miles, purpose=None,
             note=None) -> dict:
    from .compat import req_date
    date = req_date(date)
    m = check_trip(miles)
    r = conn.execute(
        """INSERT INTO mileage_log (entity_id, date, miles, purpose, note)
           VALUES (%s,%s,%s,%s,%s) RETURNING id""",
        (entity_id, date, m, purpose, note)).fetchone()
    return {"id": str(r["id"])}


def list_trips(conn, entity_id: str, year: int | None = None) -> list[dict]:
    q = "SELECT id, date, miles, purpose, note FROM mileage_log WHERE entity_id = %s"
    params: list = [entity_id]
    if year:
        q += " AND EXTRACT(YEAR FROM date) = %s"
        params.append(year)
    q += " ORDER BY date DESC"
    return [{"id": str(r["id"]),
             "date": r["date"].isoformat() if r["date"] else None,
             "miles": float(r["miles"]), "purpose": r["purpose"],
             "note": r["note"]} for r in conn.execute(q, params).fetchall()]


def delete_trip(conn, trip_id: str, entity_id: str) -> bool:
    return conn.execute(
        "DELETE FROM mileage_log WHERE id = %s AND entity_id = %s",
        (trip_id, entity_id)).rowcount > 0


def mileage_deduction(conn, entity_id: str, year: int | None = None) -> dict:
    """One tax year's miles priced trip by trip at the rate in force on each
    trip's date — a year can carry two rates (2026 did), so a single year
    rate over the year's total is wrong for every trip on the other side of
    the change. `rate` is the effective (deduction ÷ miles) rate so that
    "miles × rate = deduction" still reads true; `rates` lists each rate that
    applied and the miles under it, in date order."""
    year = year or dt.date.today().year
    rows = conn.execute(
        "SELECT date, miles FROM mileage_log "
        "WHERE entity_id = %s AND EXTRACT(YEAR FROM date) = %s ORDER BY date",
        (entity_id, year)).fetchall()
    miles = deduction = 0.0
    by_rate: dict[float, float] = {}
    for r in rows:
        m = float(r["miles"])
        rate = mileage_rate(r["date"])
        miles += m
        deduction += m * rate
        by_rate[rate] = by_rate.get(rate, 0.0) + m
    rates = [{"rate": k, "miles": round(v, 1)} for k, v in by_rate.items()]
    effective = round(deduction / miles, 4) if miles else mileage_rate(year)
    return {"year": year, "miles": round(miles, 1), "rate": effective,
            "rates": rates, "deduction": round(deduction, 2)}


# ---- home office (simplified method) ---------------------------------------

def home_office_deduction(sqft) -> float:
    if not sqft or sqft <= 0:
        return 0.0
    return round(HOME_OFFICE_RATE * min(int(sqft), HOME_OFFICE_MAX_SQFT), 2)


# ---- balance sheet (not double-entry — a snapshot) -------------------------

def balance_sheet(conn, entity_id: str) -> dict:
    """Business account balances as assets/liabilities + the capital account.
    Not a double-entry balance sheet; assets − liabilities need not equal the
    capital account (there's no journal here) — shown side by side honestly."""
    from . import equity, reporting
    # Shadow exclusion, same rule as every other balance sum. A business
    # account linked through two aggregators leaves two rows sharing one
    # group, and both can carry entity_id — without it one real balance
    # counts twice in total_assets and net.
    rows = conn.execute(
        f"""SELECT COALESCE(a.display_name, a.name) AS name, a.type,
                   a.balance_current AS bal
            FROM accounts a WHERE a.entity_id = %s
              AND a.balance_current IS NOT NULL
              {reporting._NOT_SHADOW.format(col="a.id")}""",
        (entity_id,)).fetchall()
    assets, liabilities = [], []
    ta = tl = 0.0
    for r in rows:
        bal = float(r["bal"])
        if r["type"] in ("credit", "loan"):
            liabilities.append({"name": r["name"], "amount": round(bal, 2)})
            tl += bal
        else:
            assets.append({"name": r["name"], "amount": round(bal, 2)})
            ta += bal
    from . import books
    lifetime = books.entity_transactions(conn, entity_id, None)
    cap = equity.capital_summary(conn, entity_id, lifetime=lifetime)
    net = round(ta - tl, 2)
    gap = round(net - cap["capital_balance"], 2)
    return {"assets": assets, "liabilities": liabilities,
            "total_assets": round(ta, 2), "total_liabilities": round(tl, 2),
            "net": net,
            "capital_account": cap["capital_balance"],
            "capital_gap": gap,
            "reconcile": reconcile_lines(
                gap, cap.get("paid_personally") or 0.0,
                books.unrecorded_owner_money(lifetime),
                has_accounts=bool(rows),
                # a loan listed above already shows its debt paid down
                principal=(0.0 if any(r["type"] == "loan" for r in rows)
                           else books.known_principal(lifetime)))
            + pairing_lines(cap.get("questions") or 0)
            # records waiting on a transfer the bank withdrew, which no
            # question asks about
            + ([cap["withdrawn_note"]] if cap.get("withdrawn_note")
               else []),
            "questions": cap.get("questions") or 0,
            # the household member's share of it, when one is marked and
            # carries an ownership percentage
            "household_share_pct": cap.get("household_share_pct"),
            "household_capital": cap.get("household_capital"),
            "principal_note": cap.get("principal_note")}


def _cents(v: float) -> str:
    return ("-$" if v < 0 else "$") + f"{abs(v):,.2f}"


def reconcile_lines(gap: float, paid_personally: float, unrecorded: float,
                    *, has_accounts: bool = True,
                    principal: float = 0.0) -> list[str]:
    """Why the capital account and the business's net assets differ, in
    the sentences the page, the phone and balance-sheet.csv print
    (specs/business-books.md → Why capital and cash differ). `gap` is net
    less capital, `unrecorded` the owner transfers with no contribution or
    draw recorded (money in less money out), `principal` the loan
    principal paid that no loan account on the sheet shows."""
    out = []
    if paid_personally >= 0.005:
        out.append(f"Capital includes {_cents(paid_personally)} of business "
                   "costs paid personally, counted as money you put in.")
    if not has_accounts or abs(gap) < 0.005:
        return out
    out.append(f"Net assets and capital differ by {_cents(abs(gap))}.")
    rest = gap
    if abs(unrecorded) >= 0.005:
        rest = round(gap - unrecorded, 2)
        out.append(
            f"{_cents(abs(unrecorded))} is owner money moved "
            + ("in, not yet recorded as a contribution"
               if unrecorded > 0 else "out, not yet recorded as a draw")
            + " — record it under Owner equity.")
    if principal >= 0.005:
        rest = round(rest + principal, 2)
        out.append(f"{_cents(principal)} is loan principal paid: it is not a "
                   "cost, and no loan account is linked to this business to "
                   "show the debt going down.")
    if abs(rest) >= 0.005:
        out.append(f"{_cents(abs(rest))} the books cannot see: balances from "
                   "before the ledger begins, or money moved outside the "
                   "linked accounts.")
    return out


def pairing_lines(questions: int) -> list[str]:
    """The balance sheet's line while owner transfers wait for the person
    to say whether a movement recorded by hand is the same money
    (books.cover_owner_transfers): the figures already count each such
    pair once, and the answer is under Owner equity."""
    if questions <= 0:
        return []
    return [f"{questions} owner transfer"
            + (" is" if questions == 1 else "s are")
            + " taken to be money recorded by hand for a nearby day — "
            "answer under Owner equity."]


# ---- quarterly estimated taxes ---------------------------------------------

def quarterly_deadlines(tax_year: int) -> list[dt.date]:
    """Federal 1040-ES due dates for a tax year (Q4 falls in January next
    year), each moved past a weekend or a federal holiday the way the
    compliance calendar moves it (compliance.business_day), so the estimate
    and the calendar name the same day."""
    from .compliance import business_day
    return [business_day(d) for d in (
        dt.date(tax_year, 4, 15), dt.date(tax_year, 6, 15),
        dt.date(tax_year, 9, 15), dt.date(tax_year + 1, 1, 15))]


def _se_tax(se_base: float, year: int, w2_ss_wages: float = 0.0, *,
            room: float | None = None,
            combined: float | None = None) -> float:
    """One person's self-employment tax on their net SE earnings.
    Social Security (12.4%) applies only to what the person's own W-2
    Social Security wages left open of the year's wage base (Schedule SE;
    `owner_w2_wages`), and Medicare (2.9%) has no cap, so a flat 15.3%
    overstates it for higher earners. `room`, when given, is this
    business's share of that open base (`person_se_room`), and `combined`
    the person's earnings across the businesses sharing it. IRC
    §1402(b)(2): none at all when the person's earnings are under $400, or
    a first-year or hobby-scale entity is told to send quarterly payments
    it does not owe."""
    if (se_base if combined is None else max(se_base, combined)) < 400:
        return 0.0
    if room is None:
        room = max(0.0, ss_wage_base(year) - max(0.0, w2_ss_wages or 0.0))
    ss = min(se_base, max(0.0, room)) * SS_RATE
    return round(ss + se_base * MEDICARE_RATE, 2)


# the structures with one owner, whose W-2 wages close their wage base
_ONE_OWNER = ("sole_prop", "single_member_llc")
# who each owner setting is, in the note's words
_PERSON = {"primary": "the primary earner", "spouse": "the spouse"}


def _amount(v) -> float | None:
    """A box as read: a finite number at or above 0 (0 is a real 0), else
    None (not read)."""
    if isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    from .taxdocs import _money
    # beyond what the tax-document doors accept (a restored 9e14, say) is
    # no box that was read
    return v if math.isfinite(v) and v >= 0 and _money(v) else None


def _letters(text) -> str:
    return "".join(c for c in str(text or "").lower() if c.isalnum())


def owner_w2_wages(conn, entity_id: str, year: int, *,
                   today: dt.date | None = None) -> dict:
    """THE rule for the W-2 wages a business owner's self-employment
    Social Security starts after (specs/business-books.md, "Social
    Security after the owner's W-2 wages"). The business says whose it is
    (`business_entity.owner`; 'unknown' nets nothing). Its person's W-2s
    count, box 3 only: a box 3 of 0 is a real 0, a W-2 whose box 3 was not
    read counts as none (`unread`), box 1 never stands in, and neither
    does a return's wage figure. Only tax year `year`'s own W-2s count: a
    year with none of that person's yet (a year's W-2 arrives the next
    January, so the year in progress never has one) nets NOTHING — an
    earlier year's wages are a guess that reads the estimate low when the
    job ended or the wage base moved.

    Only a W-2 a PERSON said is theirs counts, for either person: one
    marked `income_documents.owner_chosen` (the upload's whose-is-it
    answer, the stored list's owner change or "Confirm whose", an archive
    of either; specs/w2-wages.md, "Confirmed whose"). An app older than
    the question, and a restore of an older archive, file a W-2 under the
    primary earner when the year has none yet (`taxdocs.unsaid_owner`), a
    spouse's included, and leave it unmarked: netting it could read the
    estimate low. `unproven` counts the owner's unmarked W-2s of the year,
    `unconfirmed` every person's.

    One W-2 stored twice counts once (`folded`), by the tax documents' own
    "looks like the same W-2" (`taxdocs.w2_matches`: the same read box 1,
    no EIN last four telling them apart); a group counts its smallest box
    3, since counting a form twice would read the estimate low. A W-2 not
    yet marked whose counts for nobody.

    For the year in progress (`today`'s), while the owner has no
    confirmed W-2 of it, the regular checks already received this year
    from paycheck series the household said are the owner's job pay with
    Social Security withheld stand in (`paychecks.received`; source
    "paychecks"); pay still to come is not counted. Once the year's W-2
    is stored and confirmed it replaces that figure (source "w2").

    Returns {owner, ss_wages, source ("w2", "paychecks" or None),
    from_year (`year` when its W-2s were netted, else None), unproven,
    unconfirmed, unread, folded, unassigned (the year's W-2s marked for
    nobody), same_employer (confirmed W-2s taken as one job's original
    and correction, [{employer, n}]), paycheck_series (this year's
    paycheck series with the household's answer on each, while paychecks
    are what would count), series_problems (the owner's answered series
    that cannot count), uncovered (checks of the owner's answered series
    that no answer covers, `paychecks.deposit_answers`),
    on_file (the household holds W-2 wages of any year), others (the
    owner's other active businesses that owe SE tax)}."""
    row = conn.execute("SELECT owner FROM business_entity WHERE id = %s",
                       (entity_id,)).fetchone()
    owner = (row["owner"] if row and row.get("owner") in _PERSON
             else "unknown")
    counts = conn.execute(
        "SELECT COUNT(*) FILTER (WHERE owner = 'unassigned') AS unassigned, "
        "COUNT(*) FILTER (WHERE owner IN ('primary', 'spouse') "
        "AND NOT owner_chosen) AS unconfirmed "
        "FROM income_documents WHERE year = %s AND form = 'W-2'",
        (year,)).fetchone()
    on_file = bool(conn.execute(
        "SELECT 1 FROM income_documents WHERE form = 'W-2' LIMIT 1"
    ).fetchone() or conn.execute(
        "SELECT 1 FROM income_annual WHERE COALESCE(primary_wages, 0) > 0 "
        "OR COALESCE(spouse_wages, 0) > 0 LIMIT 1").fetchone())
    out = {"owner": owner, "entity_id": str(entity_id), "ss_wages": 0.0,
           "source": None, "from_year": None, "paycheck_series": [],
           "series_problems": [], "same_employer": [],
           "unproven": 0, "unconfirmed": int(counts["unconfirmed"]),
           "unread": 0, "folded": 0,
           "unassigned": int(counts["unassigned"]), "on_file": on_file,
           "others": 0}
    if owner == "unknown":
        return out
    out["others"] = int(conn.execute(
        "SELECT COUNT(*) AS n FROM business_entity WHERE owner = %s "
        "AND id <> %s AND status = 'active' AND structure <> 's_corp'",
        (owner, entity_id)).fetchone()["n"])
    docs = conn.execute(
        "SELECT id, payer, ein_last4, primary_amount, amounts, owner_chosen "
        "FROM income_documents WHERE form = 'W-2' AND owner = %s "
        "AND year = %s ORDER BY id", (owner, year)).fetchall()
    out["unproven"] = sum(1 for d in docs if not d["owner_chosen"])
    docs = [d for d in docs if d["owner_chosen"]]
    if not docs:
        today = today or dt.date.today()
        if int(year) == today.year:
            from . import people
            from .paychecks import received
            # a household read by person is also offered "two people's pay"
            pay = received(conn, owner, int(year), today,
                           people_words=people.shown(conn))
            out["paycheck_series"] = pay["listed"]
            out["series_problems"] = pay["problems"]
            out["weekly"] = pay["weekly"]
            out["uncovered"] = pay["uncovered"]
            if pay["series"]:
                out["ss_wages"], out["source"] = pay["total"], "paychecks"
        return out
    from .taxdocs import w2_matches
    ids = {d["id"] for d in docs}
    group: dict = {}                     # id -> its group's first id
    for d in docs:
        if d["id"] in group:
            continue
        group[d["id"]] = d["id"]
        for m in w2_matches(conn, year, None, d["ein_last4"],
                            d["primary_amount"]):
            if m["id"] in ids and m["id"] not in group:
                group[m["id"]] = d["id"]
    box3: dict = {}
    for d in docs:
        amounts = d["amounts"]
        if isinstance(amounts, str):
            try:
                amounts = json.loads(amounts)
            except ValueError:
                amounts = None
        box3[d["id"]] = (_amount(amounts.get("3"))
                         if isinstance(amounts, dict) else None)
    value: dict = {}
    for first in sorted(set(group.values())):
        members = [i for i, g in group.items() if g == first]
        out["folded"] += len(members) - 1
        read = [box3[i] for i in members if box3[i] is not None]
        if len(read) < len(members):
            out["unread"] += 1
        # unread counts as none, so the group's smallest is what counts
        value[first] = 0.0 if len(read) < len(members) else min(read)
    # Two forms of one year from one employer (the same EIN last four, or
    # the same name) are taken as an original and its correction: only
    # the smaller counts, since summing them would count one job twice.
    by_id = {d["id"]: d for d in docs}
    employer: dict = {}                  # group -> its employer's group
    firsts = sorted(value)
    for i, a in enumerate(firsts):
        employer.setdefault(a, a)
        for b in firsts[i + 1:]:
            if b in employer:
                continue
            da, db = by_id[a], by_id[b]
            same = ((da["ein_last4"] and da["ein_last4"] == db["ein_last4"])
                    or (_letters(da["payer"])
                        and _letters(da["payer"]) == _letters(db["payer"])))
            if same:
                employer[b] = employer[a]
    ss = 0.0
    out["same_employer"] = []
    for head in sorted(set(employer.values())):
        groups = [g for g, e in employer.items() if e == head]
        ss += min(value[g] for g in groups)
        if len(groups) > 1:
            out["same_employer"].append(
                {"employer": by_id[head]["payer"] or "one employer",
                 "n": len(groups)})
    out["ss_wages"] = round(ss, 2)
    out["source"], out["from_year"] = "w2", int(year)
    return out


def _ss_wages_note(wages: dict, year: int, structure: str | None,
                   nets: bool, unavailable: str | None,
                   shared: dict | None = None) -> str | None:
    """The sentence the clients print under the SE tax line, exactly as
    sent (`owner_w2_wages`; specs/business-books.md): whose W-2 wages were
    counted, named from the business's own setting, and how much of the
    tax year's wage base they left; or why no W-2 wages are
    counted, and that the estimate may be high; this business's share of
    the wage base it shares with the person's other businesses (`shared`,
    from `person_se_room`). None when the business is not set and the
    household has no W-2 wages on file."""
    parts = []
    owner, base = wages["owner"], ss_wage_base(year)
    person = _PERSON.get(owner)

    def unconfirmed() -> None:
        if wages["unconfirmed"]:
            n = wages["unconfirmed"]
            many = n > 1
            parts.append(
                f"{n} W-2{'s' if many else ''} for {year} "
                f"{'are' if many else 'is'} not confirmed whose, so "
                f"{'they are' if many else 'it is'} not counted and the "
                "estimate may be high. Confirm whose "
                f"{'each is' if many else 'it is'} under Stored tax & "
                "income documents on the Import page.")
    if owner == "unknown":
        if wages["on_file"]:
            parts.append(
                "W-2 wages are not counted: this business does not say "
                "whose it is, so the estimate may be high. Set whose "
                "business it is in the business's details.")
        # the W-2's own reason too, as the Import page says both — unless
        # a partnership's missing household mark means confirming would
        # not count it either
        if unavailable is None:
            unconfirmed()
        return " ".join(parts) or None
    src = wages["from_year"]
    if not nets:
        cap = person[:1].upper() + person[1:]
        if unavailable == "shares_incomplete":
            parts.append(
                f"{cap}'s {year} W-2 wages are not counted until every "
                "member has an ownership share and together they make "
                "100%. The estimate may be high.")
        else:
            parts.append(
                f"{cap}'s {year} W-2 wages are not counted: no member of "
                "this business is marked as this household. The estimate "
                "may be high.")
    elif wages.get("source") == "paychecks":
        who = (f"This business is set as {person}'s"
               if structure in _ONE_OWNER else
               "The member marked as this household is set as "
               f"{person}")
        ss = wages["ss_wages"]
        weekly = (" — including weekly pay you said is all theirs —"
                  if wages.get("weekly") else ",")
        got = (f"{who}: the estimate counts ${ss:,.0f} of {year} pay you "
               f"said is their job pay with Social Security withheld{weekly}"
               " received so far, as their W-2 Social Security wages")
        room = max(0.0, base - ss)
        if room > 0:
            parts.append(
                f"{got}, leaving ${room:,.0f} of the ${base:,.0f} Social "
                "Security wage base. Pay still to come is not counted, so "
                "the estimate may be high.")
        else:
            parts.append(
                f"{got}, which already reaches the ${base:,.0f} Social "
                "Security wage base, so the profit is charged Medicare "
                "only.")
    elif src is None and wages["unproven"]:
        set_as = (f"This business is set as {person}'s"
                  if structure in _ONE_OWNER else
                  f"The member marked as this household is set as {person}")
        parts.append(
            f"{set_as}, but their {year} W-2 wages are not counted until a "
            "W-2 is confirmed as theirs.")
    elif src is None:
        set_as = (f"This business is set as {person}'s"
                  if structure in _ONE_OWNER else
                  f"The member marked as this household is set as {person}")
        parts.append(
            f"{set_as}, but no {year} W-2 of theirs is on file yet, so no "
            "W-2 wages are counted and the estimate may be high. Wages "
            "count once the year's W-2 is added.")
    else:
        who = (f"This business is set as {person}'s"
               if structure in _ONE_OWNER else
               "The member marked as this household is set as "
               f"{person}")
        ss = wages["ss_wages"]
        whose = f"their {year} W-2 Social Security wages of ${ss:,.0f}"
        room = max(0.0, base - ss)
        if room > 0:
            parts.append(
                f"{who}: {whose} leave ${room:,.0f} of the ${base:,.0f} "
                "Social Security wage base, and only that much of the "
                "profit is charged Social Security.")
        else:
            parts.append(
                f"{who}: {whose} already reach the ${base:,.0f} Social "
                "Security wage base, so the profit is charged Medicare "
                "only.")
    if src is not None and nets and wages["folded"]:
        n = wages["folded"] + 1
        parts.append(f"{n} W-2s with the same box 1 and no EIN telling "
                     "them apart are counted once: the same form stored "
                     "twice must not count twice.")
    if src is not None and nets and wages["unread"]:
        n = wages["unread"]
        many = n > 1
        parts.append(
            f"{n} of {person}'s {src} W-2s {'have' if many else 'has'} no "
            "Social Security wages (box 3) read, so "
            f"{'they count' if many else 'it counts'} as none. The estimate "
            "may be high.")
    unconfirmed()
    if wages["unassigned"]:
        n = wages["unassigned"]
        many = n > 1
        parts.append(
            f"{n} W-2{'s' if many else ''} for {year} {'are' if many else 'is'}"
            f" not marked whose, so {'they are' if many else 'it is'} not "
            "counted. The estimate may be high.")
    for e in wages.get("same_employer") or []:
        parts.append(
            f"{e['n']} W-2s from {e['employer']} are stored for {year}; the "
            f"{'smaller' if e['n'] == 2 else 'smallest'} is counted — remove "
            "the one that was replaced.")
    if nets:
        for pr in wages.get("series_problems") or []:
            why = ("it arrives as two sets of checks in the same pay "
                   "periods, and the app cannot tell two people's pay apart "
                   "from one payer" if pr["problem"] == "two_people" else
                   "it does not yet arrive as one regular paycheck")
            parts.append(f"The pay from {pr['name'] or 'one payer'} is not "
                         f"counted: {why}. The estimate may be high.")
        # a series the bank tags as a pension, benefits or a refund is
        # offered as "no" and not asked about here
        n = sum(1 for x in wages.get("paycheck_series") or []
                if x["answer"] is None and x["suggested"] is None)
        # and the checks of a row answered as theirs that no answer covers
        # (one that joined a folded series since it was answered)
        n += wages.get("uncovered") or 0
        if n:
            many = n > 1
            parts.append(
                f"{n} paycheck{'s' if many else ''} this year "
                f"{'have' if many else 'has'} not been said to be job pay "
                "with Social Security withheld, so "
                f"{'they are' if many else 'it is'} not counted and the "
                "estimate may be high. Answer beside this estimate.")
    mine = (shared or {}).get("businesses", {}).get(wages.get("entity_id"))
    inside = len(shared["businesses"]) - 1 if mine else 0
    if inside > 0:
        many = inside > 1
        left = ("left after W-2 wages"
                if nets and wages["ss_wages"] > 0 else "wage base")
        parts.append(
            f"{inside} other business{'es' if many else ''} "
            f"{'are' if many else 'is'} set as {person}'s, and together "
            "they share one wage base: this business's share of the "
            f"${shared['room']:,.0f} {left} is ${mine['room']:,.0f}, in "
            "proportion to each one's profit.")
    if wages["others"] > inside:
        n = wages["others"] - inside
        many = n > 1
        parts.append(
            f"{n} other business{'es' if many else ''} set as {person}'s "
            f"{'are' if many else 'is'} figured separately, so together "
            "they may be charged Social Security past the wage base: the "
            "estimate may be high.")
    return " ".join(parts) or None


def _nets_owner_wages(structure: str | None, members: list[dict]) -> bool:
    """Whether a business's estimate nets its owner's W-2 Social Security
    wages (`_tax_on`): the sole owner's, or the member marked as the
    household when the shares are complete (`members`, `_member_shares`
    of a multi-member LLC, else empty). An S corporation and a partnership
    with nobody marked net nobody's."""
    return (structure in _ONE_OWNER
            or (structure == "multi_member_llc"
                and any(m.get("is_household") for m in members)))


def owner_wages_netted(conn, owner) -> bool:
    """Whether a confirmed W-2 under `owner` would be netted in some
    business's estimate: an active business set as that person's whose
    estimate nets its owner's wages (`_nets_owner_wages`, the predicate
    `estimated_tax` applies; `owner_w2_wages` nets nothing for a business
    whose owner is unknown). What a W-2's note may promise
    (`taxdocs.owner_note`)."""
    if owner not in _PERSON:
        return False
    for r in conn.execute(
            "SELECT id, structure FROM business_entity WHERE owner = %s "
            "AND status = 'active' ORDER BY id", (owner,)).fetchall():
        members = (_member_shares(conn, str(r["id"]))
                   if r["structure"] == "multi_member_llc" else [])
        if _nets_owner_wages(r["structure"], members):
            return True
    return False


def _member_shares(conn, entity_id: str) -> list[dict]:
    """The partners' ownership shares, when they are complete: every member
    carries a percentage and together they make 100. Anything less cannot
    say whose share the rest is, so the caller treats the profit as one."""
    rows = conn.execute(
        "SELECT member_name, ownership_pct, is_household FROM entity_membership "
        "WHERE entity_id = %s ORDER BY created_at, id",
        (entity_id,)).fetchall()
    if not rows or any(r["ownership_pct"] is None for r in rows):
        return []
    # summed exactly: three two-decimal thirds (33.33 each) add up in
    # binary floating point to a hair over a cent short of 100, which the
    # cent of rounding slack exists to accept
    total = sum(Decimal(str(r["ownership_pct"])) for r in rows)
    if abs(total - Decimal(100)) > Decimal("0.01"):
        return []
    return [{"member_name": r["member_name"],
             "ownership_pct": float(r["ownership_pct"]),
             "is_household": bool(r["is_household"])} for r in rows]


def _household_unavailable(conn, entity_id: str, structure: str | None,
                           is_household: bool) -> str | None:
    """Why an estimate that covers every member is not the household's
    share, or None when it is (or when there is only one owner):

      * "s_corp" — shareholders' tax is not split here at all, so no mark
        changes the figure;
      * "shares_incomplete" — a member is marked, but the shares are not
        all given or do not total 100%, so the marked member's share of
        the profit cannot be told from the others';
      * "none_marked" — the shares are complete and nobody is marked.
    The rule is _member_shares', stated so a screen never asks for a mark
    that would change nothing."""
    if is_household:
        return None
    if structure == "s_corp":
        return "s_corp"
    if structure != "multi_member_llc":
        return None
    marked = conn.execute(
        "SELECT 1 FROM entity_membership WHERE entity_id = %s "
        "AND is_household LIMIT 1", (entity_id,)).fetchone()
    return "shares_incomplete" if marked else "none_marked"


def _tax_on(taxable: float, year: int, rate: float | None,
            structure: str | None, members: list[dict],
            w2_ss_wages: float = 0.0, shared: dict | None = None) -> dict:
    """SE + income tax on one year's taxable business profit.

    What is modelled, by structure:
      * sole_prop / single_member_llc — the owner's SE tax on the whole
        profit.
      * multi_member_llc — each member's SE tax on their share, each with
        their own wage base; the total covers EVERY member. Without a
        complete set of shares the profit is taxed as one person's.
      * s_corp — no SE tax: a shareholder's Social Security and Medicare go
        through payroll on wages, which the books already carry as an
        expense. Payroll tax itself and reasonable-compensation rules are
        not modelled.
    Income tax is the entity's assumed effective rate on the profit less
    the deductible half of the SE tax. `w2_ss_wages` are the owner's W-2
    Social Security wages (`owner_w2_wages`): they close the wage base of
    the sole owner, or of the member marked as the household, and of no
    other member. `shared` ({room, combined}) is that person's share of
    the base they share with their other businesses (`person_se_room`).

    When one member is marked as the HOUSEHOLD (is_household), the
    headline figures — se_tax, income_tax, total — are that member's
    share: their SE tax on their share of the profit, and the rate on
    that share less half of it; the whole business's figures ride along
    as `business`. Nothing is modelled for the other members' own
    returns beyond their SE tax, which the business total still carries."""
    se_applies = structure != "s_corp"
    shares = []
    if not se_applies:
        se_tax = 0.0
    elif structure == "multi_member_llc" and members:
        se_tax = 0.0
        for m in members:
            share = round(taxable * m["ownership_pct"] / 100.0, 2)
            ours = bool(m.get("is_household"))
            t = _se_tax(round(share * SE_BASE_FACTOR, 2), year,
                        w2_ss_wages if ours else 0.0,
                        **(shared if ours and shared else {}))
            shares.append({**m, "share_of_profit": share, "se_tax": t})
            se_tax += t
        se_tax = round(se_tax, 2)
    else:
        one = structure in _ONE_OWNER
        se_tax = _se_tax(round(taxable * SE_BASE_FACTOR, 2), year,
                         w2_ss_wages if one else 0.0,
                         **(shared if one and shared else {}))
    income_tax = None
    if rate is not None:
        income_base = max(0.0, taxable - se_tax / 2)
        income_tax = round(income_base * rate / 100.0, 2)
    business = {"se_tax": se_tax, "se_tax_applies": se_applies,
                "income_tax": income_tax, "members": shares,
                "total": round(se_tax + (income_tax or 0.0), 2)}
    ours = next((m for m in shares if m.get("is_household")), None)
    if ours is None:
        return business
    h_income = None
    if rate is not None:
        h_base = max(0.0, ours["share_of_profit"] - ours["se_tax"] / 2)
        h_income = round(h_base * rate / 100.0, 2)
    return {"se_tax": ours["se_tax"], "se_tax_applies": se_applies,
            "income_tax": h_income, "members": shares,
            "total": round(ours["se_tax"] + (h_income or 0.0), 2),
            "household": {**ours, "income_tax": h_income,
                          "total": round(ours["se_tax"] + (h_income or 0.0), 2)},
            "business": business}


# The shortest stretch of a year a projection is made from: the IRS's own
# annualized-installment method (Form 2210, Schedule AI) never projects
# from less than the first three months. Projected from a handful of days,
# one early invoice reads as a six-figure year and a quarterly payment
# many times the real one.
MIN_PROJECTION_DAYS = 90


def _profit(conn, entity_id: str, year: int, today: dt.date,
            lifetime=None) -> dict:
    """The taxable profit a business's estimate taxes, before any tax: the
    P&L's net profit less the vehicle (one method, the larger), home-office
    and start-up/organizational deductions, floored at 0
    (`taxable`); and, for the year in progress, that profit projected over
    the whole year by the share of it elapsed (`projected_taxable`, never
    from fewer than MIN_PROJECTION_DAYS). `estimated_tax` reads it for the
    business it estimates and `person_se_room` for the person's other
    businesses, so both see one figure."""
    from . import books
    ent = conn.execute(
        "SELECT income_tax_rate, home_office_sqft, structure "
        "FROM business_entity WHERE id = %s", (entity_id,)).fetchone()
    structure = ent["structure"] if ent else None
    # the P&L without its capital block: the estimate reads net profit and
    # the §195/§248 share only, and the capital account costs one more
    # scan of the entity's whole history
    # The entity's whole history is read once and shared with the prior
    # year's estimate this one may need: each figure is that history
    # filtered by year, the same rows entity_transactions(year) returns.
    lifetime = (lifetime if lifetime is not None
                else books.entity_transactions(conn, entity_id, None))
    ytxns = [t for t in lifetime
             if t["date"] and int(t["date"][:4]) == year]
    p = books._pnl_core(conn, entity_id, year, ytxns, lifetime=lifetime)
    mileage = mileage_deduction(conn, entity_id, year)["deduction"]
    home = home_office_deduction(ent["home_office_sqft"] if ent else None)
    # §195/§248: the year's share of the start-up and organizational
    # allowance (the immediate part in the year the business began, plus
    # that year's amortization). _pnl_core keeps those costs out of
    # net_operating, so without this the estimate taxes profit the same
    # page calls deductible.
    startup = round(
        p["organizational_deduction"].get("deductible_this_year", 0.0)
        + p["startup_deduction"].get("deductible_this_year", 0.0), 2)
    # The standard mileage rate REPLACES actual vehicle operating costs
    # (parking, tolls and fares for vehicles the owner does not drive are
    # allowed on top — books._is_vehicle_cost), and net_operating has
    # already deducted the actual ones. So the estimate takes one method:
    # the larger, as a filer free to choose would. Standard: the actual car
    # costs are added back and the mileage taken. Actual: the logged miles
    # are not deducted at all.
    logged = mileage
    car = float(p.get("vehicle_expenses") or 0.0)
    if logged > 0 and logged > car:
        method, added_back = "standard_mileage", car
    else:
        method, added_back, mileage = ("actual" if car > 0 else None), 0.0, 0.0
    vehicle_adj = round(mileage - added_back, 2)
    # the loan payments this profit counts whole: the year's operating
    # ones, and the capitalized ones of any year while a deduction for
    # their bucket is being taken. Keyed, so an estimate made of several
    # profits (last year's, another business's) counts each one once.
    deducting = tuple(k for k, d in (
        ("organizational", p["organizational_deduction"]),
        ("startup_195", p["startup_deduction"]))
        if d.get("deductible_this_year", 0.0) > 0)
    principal = {k: v for k, v in (
        ((entity_id, year), books.principal_unknown(ytxns, ("operating",))),
        ((entity_id, None), books.principal_unknown(lifetime, deducting)))
        if v}
    taxable = max(0.0, round(p["net_operating"] - vehicle_adj - home
                             - startup, 2))
    projected = taxable
    if year == today.year:
        start = dt.date(year, 1, 1)
        days = (dt.date(year + 1, 1, 1) - start).days
        elapsed = (today - start).days + 1
        factor = days / max(elapsed, MIN_PROJECTION_DAYS)
        # profit that accrues through the year (net of the vehicle
        # deduction) scales with the year's elapsed share
        projected = max(0.0, round(
            (p["net_operating"] - vehicle_adj) * factor - home - startup, 2))
    rate = float(ent["income_tax_rate"]) if ent and ent["income_tax_rate"] \
        is not None else None
    return {"ent": ent, "structure": structure, "lifetime": lifetime,
            "p": p, "mileage": mileage, "logged": logged, "method": method,
            "added_back": added_back, "home": home, "startup": startup,
            "taxable": taxable, "projected_taxable": projected,
            "rate": rate, "principal": principal}


def _household_se_earnings(conn, entity_id: str, structure: str | None,
                           taxable: float) -> float | None:
    """This household's net SE earnings from a business's taxable profit,
    figured as `_tax_on` figures them: the whole profit's 92.35% for one
    owner, the marked member's share of it for a partnership with complete
    shares. None when it cannot be told (a partnership with nothing marked
    or shares incomplete, an S corporation)."""
    if structure in _ONE_OWNER:
        return round(taxable * SE_BASE_FACTOR, 2)
    if structure != "multi_member_llc":
        return None
    ours = next((m for m in _member_shares(conn, entity_id)
                 if m["is_household"]), None)
    if ours is None:
        return None
    share = round(taxable * ours["ownership_pct"] / 100.0, 2)
    return round(share * SE_BASE_FACTOR, 2)


def _split_room(room: float, earnings: dict[str, float]) -> dict[str, float]:
    """`room` shared out in proportion to each key's earnings (each at or
    above 0), in whole cents: every key gets the floor of its exact share
    and the leftover cents go to the largest remainders, ties by key, so
    the shares add up to `room` exactly and no order of the keys changes
    them. With earnings beyond the room, no share exceeds its earnings;
    with none at all, every key may use the whole room (nothing is
    charged)."""
    cents = max(0, int(round(room * 100)))
    earn = {k: max(0, int(round(v * 100))) for k, v in earnings.items()}
    total = sum(earn.values())
    if total == 0:
        return {k: cents / 100 for k in earn}
    share = {k: cents * e // total for k, e in earn.items()}
    left = cents - sum(share.values())
    for k in sorted(earn, key=lambda k: (-(cents * earn[k] % total), k)):
        if left <= 0:
            break
        share[k] += 1
        left -= 1
    return {k: v / 100 for k, v in share.items()}


def person_se_room(conn, person: str, year: int, w2_ss_wages: float, *,
                   today: dt.date | None = None,
                   known: dict | None = None) -> dict:
    """THE one place the Social Security wage base is split between one
    person's businesses (specs/business-books.md, "One wage base per
    person"): Schedule SE adds a person's net SE earnings across all their
    businesses before the base applies once. The room is the year's base
    less `w2_ss_wages` (`owner_w2_wages`), shared by every active business
    set as `person` whose household earnings can be told
    (`_household_se_earnings`; S corporations aside), each in proportion
    to its earnings (`_split_room`), a loss counted as 0 so it never
    lowers another business's estimate. A business not set, or whose
    household share cannot be told, is not in it and is charged as if
    alone. Profit so far is split by profit so far, the year-in-progress
    projection by each business's projection. `known` maps an entity id
    to its `_profit` already read.

    Returns {room, combined, combined_projected (the shared earnings so
    far and projected), businesses: {entity_id: {earnings, room,
    projected_room}}, principal: the loan payments those profits count
    whole (`_profit`)}; `estimated_tax` is the only caller."""
    today = today or dt.date.today()
    known = known or {}
    room = max(0.0, ss_wage_base(year) - max(0.0, w2_ss_wages or 0.0))
    so_far: dict[str, float] = {}
    ahead: dict[str, float] = {}
    principal: dict = {}
    for r in conn.execute(
            "SELECT id, structure FROM business_entity WHERE owner = %s "
            "AND status = 'active' AND structure <> 's_corp' ORDER BY id",
            (person,)).fetchall():
        eid = str(r["id"])
        if _household_se_earnings(conn, eid, r["structure"], 0.0) is None:
            continue
        f = known.get(eid) or _profit(conn, eid, year, today)
        principal.update(f["principal"])
        so_far[eid] = _household_se_earnings(conn, eid, r["structure"],
                                             f["taxable"])
        ahead[eid] = _household_se_earnings(conn, eid, r["structure"],
                                            f["projected_taxable"])
    rooms, rooms_ahead = _split_room(room, so_far), _split_room(room, ahead)
    return {"room": round(room, 2),
            "combined": round(sum(so_far.values()), 2),
            "combined_projected": round(sum(ahead.values()), 2),
            "businesses": {k: {"earnings": so_far[k], "room": rooms[k],
                               "projected_room": rooms_ahead[k]}
                           for k in so_far},
            "principal": principal}


def estimated_tax(conn, entity_id: str, year: int | None = None, *,
                  today: dt.date | None = None, _lifetime=None) -> dict:
    """Estimate self-employment + income tax on the business's net profit, net
    of the mileage, home-office and start-up/organizational deductions. Income tax uses the entity's
    assumed effective rate (income_tax_rate); without it only SE tax is shown.
    Estimate only — not tax advice.

    `se_tax`, `income_tax` and `total_estimated` are owed on the profit
    earned so far in `year`. For the year in progress that is not the
    year's profit, so `quarterly` is a quarter of `annualized_total`: the
    same tax on the year-to-date profit projected over the whole year by
    the share of the year elapsed. A finished year is not projected.
    Until MIN_PROJECTION_DAYS have passed the projection stands on last
    year's tax when the business had one (`basis` "prior_year": paying a
    quarter of last year's tax is also the IRS's safe harbour), else on
    the year so far spread over at least that many days ("projected").
    `next_deadline` is the next 1040-ES due date and `next_payment` the
    installment it is for: from January 1 to 15 that is LAST year's fourth
    installment — a quarter of last year's tax, never more than is still
    unpaid — not a quarter of the new year's projection.
    `covers` says whose tax the figure is: `owner`, or `all_members` for a
    structure that can have several owners.
    `principal_unknown` and `principal_note` say how much of the loan
    payments behind the figure is counted whole, principal included
    (books.principal_unknown): this year's, last year's when the estimate
    stands on it, and those of the person's other businesses that share
    its wage base."""
    from . import books
    est = _estimated_tax(conn, entity_id, year, today=today,
                         _lifetime=_lifetime)
    principal = est.pop("_principal")
    unknown = books.merge_principal(principal.values())
    est["principal_unknown"] = unknown
    est["principal_note"] = books.principal_note(
        unknown, where=_principal_elsewhere(principal, entity_id,
                                            est["year"]))
    return est


def _principal_elsewhere(principal: dict, entity_id: str, year: int) -> str:
    """Which of an estimate's undivided loan payments are not in this
    business's own year, so the person knows where to enter them; empty
    when all of them are."""
    from . import books

    def total(keys) -> float:
        got = books.merge_principal(principal[k] for k in keys)
        return got["amount"] + got["capitalized_amount"] if got else 0.0

    parts = [f"{_cents(total([k]))} was paid in {k[1]}"
             for k in sorted((k for k in principal
                              if k[0] == entity_id and k[1] is not None
                              and k[1] != year), key=lambda k: k[1])
             if total([k]) > 0]
    others = total([k for k in principal if k[0] != entity_id])
    if others > 0:
        parts.append(f"{_cents(others)} was paid by your other businesses")
    return f"Of that, {' and '.join(parts)}." if parts else ""


def _estimated_tax(conn, entity_id: str, year: int | None = None, *,
                   today: dt.date | None = None, _lifetime=None) -> dict:
    """estimated_tax's figures, with `_principal`: the loan payments each
    profit behind them counts whole, by (business, year), a None year for
    the capitalized ones (`_profit`)."""
    today = today or dt.date.today()
    year = year or today.year
    f = _profit(conn, entity_id, year, today, _lifetime)
    structure, lifetime, p = f["structure"], f["lifetime"], f["p"]
    mileage, logged, method = f["mileage"], f["logged"], f["method"]
    added_back, home, startup = f["added_back"], f["home"], f["startup"]
    taxable, rate = f["taxable"], f["rate"]
    members = (_member_shares(conn, entity_id)
               if structure == "multi_member_llc" else [])
    wages = owner_w2_wages(conn, entity_id, year, today=today)
    w2 = wages["ss_wages"]
    # the person's one wage base, shared with their other businesses
    shared = (person_se_room(conn, wages["owner"], year, w2, today=today,
                             known={entity_id: f})
              if wages["owner"] in _PERSON else None)
    mine = shared["businesses"].get(entity_id) if shared else None
    # another business's payments matter only while the two share a base
    principal = {**(shared["principal"] if mine else {}), **f["principal"]}
    so_far = _tax_on(taxable, year, rate, structure, members, w2,
                     {"room": mine["room"], "combined": shared["combined"]}
                     if mine else None)
    nets = _nets_owner_wages(structure, members)

    # Projection for the year in progress (`_profit`'s projected_taxable).
    # The home office and start-up allowances are annual amounts and do
    # not scale with the share of the year elapsed.
    annualized = year == today.year
    basis = "projected" if annualized else "year"
    prior = None
    if annualized:
        elapsed = (today - dt.date(year, 1, 1)).days + 1
        if elapsed < MIN_PROJECTION_DAYS or today <= dt.date(year, 1, 15):
            prior = _estimated_tax(conn, entity_id, year - 1, today=today,
                                   _lifetime=lifetime)
        if elapsed < MIN_PROJECTION_DAYS and prior["total_estimated"] > 0:
            basis = "prior_year"
            principal.update(prior["_principal"])
            a_taxable = prior["taxable_profit"]
            projected = {"total": prior["total_estimated"]}
        else:
            a_taxable = f["projected_taxable"]
            projected = _tax_on(
                a_taxable, year, rate, structure, members, w2,
                {"room": mine["projected_room"],
                 "combined": shared["combined_projected"]}
                if mine else None)
    else:
        a_taxable, projected = taxable, so_far
    quarterly = round(projected["total"] / 4, 2)
    # W-2 wages only move the Social Security part of a profit: with no
    # profit to tax so far or in the projection, nothing they say could
    # make the estimate high
    taxed = taxable > 0 or (annualized and a_taxable > 0)
    # Last year's fourth installment is this year's next payment only while
    # it is still ahead in the year it falls in. For a future year every
    # deadline of the year before is "ahead" too, and reaching back from
    # each such year to the one before it walked down one level per year
    # to the present, re-reading the ledger at every step.
    years = (year - 1, year) if year <= today.year else (year,)
    upcoming = [(d, yr) for yr in years
                for d in quarterly_deadlines(yr) if d >= today]
    next_deadline, next_payment = None, None
    if upcoming:
        nd, nyr = min(upcoming)
        next_deadline = nd.isoformat()
        if nyr == year:
            next_payment = quarterly
        else:
            prior = prior or _estimated_tax(conn, entity_id, nyr, today=today,
                                            _lifetime=lifetime)
            principal.update(prior["_principal"])
            # set against the payments on the same footing as the estimate:
            # the household's share of them when the estimate is the
            # household's share
            left = max(0.0, prior["total_estimated"]
                       - prior.get("covered_tax_paid",
                                   prior.get("estimated_tax_paid", 0.0)))
            next_payment = round(min(prior["quarterly"], left), 2)
    # The figures total_estimated is measured against. When it is the
    # household member's share, the profit it is a rate of and the
    # estimates already paid toward it are that member's share too: the
    # business's own profit would show half the real rate, and payments the
    # business made for every partner would come off one partner's bill.
    # Payments out of the business account are taken as split by ownership
    # — a guess that can only make the amount still to pay larger, never
    # smaller, when the business paid one partner's estimates alone.
    paid = p.get("estimated_tax_paid", 0.0)
    unavailable = _household_unavailable(conn, entity_id, structure,
                                          bool(so_far.get("household")))
    share = (so_far["household"]["ownership_pct"]
             if so_far.get("household") else None)
    covered_profit = (round(p["net_operating"] * share / 100.0, 2)
                      if share is not None else p["net_operating"])
    covered_paid = (round(paid * share / 100.0, 2)
                    if share is not None else paid)
    before_floor = round(p["net_operating"] - startup - mileage - home
                         + added_back, 2)
    return {"year": year, "net_profit": p["net_operating"],
            "_principal": principal,
            "covered_profit": covered_profit,
            "covered_tax_paid": covered_paid,
            # what is deducted for the vehicle: `mileage_deduction` is the
            # standard-rate figure actually taken (0 when the actual costs
            # are larger), `vehicle_expenses_added_back` the actual costs it
            # replaced, `mileage_logged` the log's own figure
            "mileage_deduction": mileage, "mileage_logged": logged,
            "vehicle_method": method,
            "vehicle_expenses_added_back": added_back,
            "home_office_deduction": home,
            "startup_deduction": startup,
            # what `startup_deduction` is made of, in the words the Tax
            # line prints: the §248 organizational costs and/or the §195
            # start-up costs
            "startup_label": _startup_label(p),
            # a loss is not "$0 taxable" with nothing said: whose return
            # it lands on
            "loss_note": _loss_note(structure, before_floor),
            # the line's sum before it is floored at 0, so a loss reads as
            # one instead of "= $0"
            "profit_before_floor": before_floor,
            "taxable_profit": taxable, "se_tax": so_far["se_tax"],
            "se_tax_applies": so_far["se_tax_applies"],
            # which W-2 wages the Social Security part starts after, in
            # the server's words (owner_w2_wages)
            "ss_wages_note": (_ss_wages_note(wages, year, structure, nets,
                                             unavailable, shared)
                              if so_far["se_tax_applies"] and taxed
                              else None),
            # where the Social Security wages came from, and the paycheck
            # payers of the year nobody has said whose they are
            "ss_wages_source": (wages["source"] if nets else None),
            "paycheck_series": (wages["paycheck_series"]
                                if nets and so_far["se_tax_applies"]
                                else []),
            "structure": structure,
            # whose tax the figure is: the owner's; the household member's
            # share, when one member is marked as the household; or every
            # member's, when nothing says which member this household is
            "covers": ("household" if so_far.get("household")
                       else "all_members"
                       if structure in ("multi_member_llc", "s_corp")
                       else "owner"),
            "household": so_far.get("household"),
            # why the figure is not the household's share, when it covers
            # every member: so a screen can say what would change it
            "household_unavailable": unavailable,
            "business_total": (so_far["business"]["total"]
                               if so_far.get("business") else None),
            "members": so_far["members"],
            "income_tax_rate": rate, "income_tax": so_far["income_tax"],
            "total_estimated": so_far["total"],
            "annualized": annualized,
            "annualized_taxable_profit": a_taxable,
            "annualized_total": projected["total"],
            "quarterly": quarterly,
            "basis": basis,
            "estimated_tax_paid": paid,
            "next_deadline": next_deadline,
            "next_payment": next_payment,
            "deadlines": [d.isoformat() for d in quarterly_deadlines(year)]}


def _startup_label(p: dict) -> str:
    org = p["organizational_deduction"].get("deductible_this_year", 0.0)
    su = p["startup_deduction"].get("deductible_this_year", 0.0)
    if org > 0 and su > 0:
        return "organizational and start-up costs"
    return "organizational costs" if org > 0 else "start-up costs"


def _loss_note(structure: str | None, profit: float) -> str | None:
    """The sentence under a year that ends in a loss: a pass-through's loss
    is the owners', on their own returns."""
    if profit >= -0.005:
        return None
    if structure in ("sole_prop", "single_member_llc"):
        return ("A loss owes no tax here: it goes on Schedule C of your own "
                "return, where it can lower the tax on your other income.")
    return ("A loss owes no tax here: each owner's share goes on their own "
            "return through their Schedule K-1.")


def nothing_owed_words(est: dict) -> str | None:
    """The set-aside card's claim that nothing is owed, for the estimate
    `est` (estimated_tax), or None when it cannot be made: only when the
    estimate is $0, no payment is due (last year's basis can ask for one
    while this year's tax so far is $0), and this page estimates every tax
    the profit could owe — an S corp with no income-tax rate estimates
    nothing, so its $0 says nothing about what is owed."""
    rate = est.get("income_tax_rate")
    profit = float(est.get("covered_profit") or 0)
    if (float(est.get("total_estimated") or 0) > 0
            or any(float(est.get(k) or 0) > 0
                   for k in ("quarterly", "next_payment", "annualized_total"))
            or not (est.get("se_tax_applies") or rate is not None)
            or (profit > 0 and rate is None)):
        return None
    return ("nothing is owed on a loss"
            if float(est.get("net_profit") or 0) < 0 else "nothing is owed")


def tax_set_aside(conn, entity_id: str, est: dict) -> dict:
    """The "Set aside for tax" card's figures for the estimate `est`
    (estimated_tax), on the estimate's own footing: when it is the
    household member's share, so are the profit it is a rate of, the
    payments already made toward it and the cash held for it.

    - `still_due`: the estimate less what was paid toward it, never below
      zero — a reserve that paid this year's earlier estimates is not
      short by them.
    - `rate_of_profit`: the estimate as a whole percent of that profit
      (null without a profit).
    - `held`: the nominated tax-reserve account's balance when it is still
      one of the business's counted bank accounts, else all business cash
      (books.entity_cash), times the household's share when the estimate
      is the household's; `account` names the reserve, `stale` says a
      nomination no longer points at one.
    - `covered`: the printed held less the printed still to pay, in whole
      dollars, so the card adds up as shown; negative is a shortfall.
    - `nothing_owed`: nothing_owed_words, or null when no such claim holds."""
    from . import books, links
    from .reporting import whole_dollars
    share = (est["household"]["ownership_pct"]
             if est.get("covers") == "household" and est.get("household")
             else None)
    owed = float(est["total_estimated"] or 0)
    paid = float(est.get("covered_tax_paid") or 0)
    profit = float(est.get("covered_profit") or 0)
    still_due = round(max(0.0, owed - paid), 2)
    # whole percent, halves up, as the card has always printed it
    rate = (int(math.floor(owed / profit * 100 + 0.5)) if profit > 0
            else None)
    ent = conn.execute(
        "SELECT tax_reserve_account_id FROM business_entity WHERE id = %s",
        (entity_id,)).fetchone()
    nominated = ent["tax_reserve_account_id"] if ent else None
    reserve = None
    if nominated:
        reserve = conn.execute(
            """SELECT a.id, COALESCE(a.display_name, a.name) AS name, a.mask,
                      a.balance_current AS bal
                 FROM accounts a
                WHERE a.id = %s AND a.entity_id = %s
                  AND a.type = 'depository' AND NOT (a.id = ANY(%s))""",
            (nominated, entity_id, links.shadow_ids(conn))).fetchone()
    held = (float(reserve["bal"] or 0) if reserve
            else books.entity_cash(conn, entity_id)["total"])
    if share is not None:
        held = held * share / 100
    held = round(held, 2)
    return {"still_due": still_due, "paid": paid, "rate_of_profit": rate,
            "held": held,
            "account": ({"id": reserve["id"], "name": reserve["name"],
                         "mask": reserve["mask"]} if reserve else None),
            "stale": bool(nominated) and reserve is None,
            "covered": whole_dollars(held) - whole_dollars(still_due),
            "nothing_owed": nothing_owed_words(est)}


# ---- 1099-NEC vendor tracking ----------------------------------------------

def vendor_totals(conn, entity_id: str, year: int | None = None) -> list[dict]:
    """Every payee the business paid (expenses), with the 1099-NEC amount
    (`paid`: everything not paid by card), what was paid by card, credit or
    debit (`paid_by_card`: the card processor reports it on a 1099-K; a
    checking-account row counts as a card payment only when the aggregator
    says it was paid in store), and
    whether it's marked 1099-reportable + `paid` is at or over that year's
    reporting threshold (reportable_1099_threshold). The whole amount paid
    is `paid + paid_by_card`. Scoped to one tax year — the test is per
    calendar year — defaulting to the current year."""
    year = year or dt.date.today().year
    params: dict = {"eid": entity_id, "yr": year}
    # group by the CANONICAL merchant (like every other reporting surface) so
    # split descriptors for one vendor can't each stay under the threshold
    from .merchant_dedup import DISPLAY_MERCHANT, MC_JOIN
    # Same ownership rule as the P&L (books._BIZ_TXN): a row explicitly
    # assigned to ANOTHER entity stays off this one's 1099 list even when it
    # sits in this entity's account, and non-primary linked (shadow) rows are
    # dropped so a dual-sourced account cannot double a vendor past the threshold.
    from .books import _BIZ_TXN
    from .merchant_sql import raw_key
    # Net of the part the VENDOR paid back, and only that. The form reports
    # what the business paid the payee: a partial refund from the vendor
    # shrinks that, but a client or anyone else repaying the business
    # (a billed-back expense) does not — the contractor was still paid in
    # full, and netting it would drop a contractor under the line who is
    # owed a form. The P&L nets both, because it counts the business's
    # cost, not its payments to one payee. A deposit is the vendor's when
    # it resolves to the same merchant the charge does. That holds for a
    # full pair too: it repays the charge with the whole deposit, so only
    # a full pair with the vendor itself takes the deposit off. And only a
    # deposit of the payment's own year: the form counts each calendar
    # year's payments, so a January refund of a December payment leaves
    # December's year as it was paid (as in _vendor_refunds).
    paid_to_vendor = f"""GREATEST(t.amount - COALESCE((
        SELECT SUM(CASE WHEN pr.partial = 1 THEN pr.amount
                        ELSE ABS(d.amount) END)
          FROM reimbursements pr
          JOIN transactions d ON d.id = pr.reimburse_id
          LEFT JOIN merchant_canonical dmc
                 ON dmc.raw_merchant = {raw_key("d")}
          LEFT JOIN merchants dm ON dm.id = d.merchant_id
         WHERE pr.expense_id = t.id AND d.removed = 0
           AND EXTRACT(YEAR FROM d.date) = EXTRACT(YEAR FROM t.date)
           AND lower(COALESCE(dm.name, dmc.canonical, {raw_key("d")}))
               = lower({DISPLAY_MERCHANT})), 0), 0)"""
    # A full reimbursement link stamps the charge TRANSFER_OUT so spend
    # math skips it, but the payee was still paid: the transfer test reads
    # the category the charge had before the link (the person's own pin
    # the link set aside, else the aggregator's). A transfer the person or
    # the aggregator set stays off the list.
    pre_link_cat = """COALESCE((
        SELECT COALESCE(NULLIF(lk.link_prior, ''), t.category_primary, '')
          FROM manual_categories lk
         WHERE lk.transaction_id = t.id AND lk.link_made),
        t.category_override, t.category_primary, '')"""
    # A payment made by card is not reportable on a 1099-NEC: the card
    # processor reports it on a 1099-K. Every row on a credit account is a
    # card payment. On a checking account only a positive card signal
    # counts, and the only one the ledger carries is the aggregator's
    # 'in store' channel. Its 'online' channel covers ACH debits and bill
    # pay as well as web card purchases, and an ACH payment to a contractor
    # is exactly what the 1099-NEC reports, so an 'online' checking row
    # stays in the form amount. Wrongly leaving in a card payment overstates
    # the amount the business then checks; wrongly leaving out an ACH
    # payment hides a form it owes.
    by_card = ("(t.account_id IN "
               "(SELECT id FROM accounts WHERE type = 'credit') "
               "OR (t.account_id IN "
               "(SELECT id FROM accounts WHERE type = 'depository') "
               "AND lower(COALESCE(t.payment_channel, '')) = 'in store'))")
    # a payment to a payee, any year: what the form counts in its own year
    # and what a refund is paired with (_vendor_refunds)
    is_payment = f"""{_BIZ_TXN}
              AND t.removed = 0 AND t.amount > 0
              AND {pre_link_cat} NOT IN ('TRANSFER_OUT','TRANSFER_IN')
              AND COALESCE(t.category_detailed,'')
                  NOT IN ('LOAN_PAYMENTS_CREDIT_CARD_PAYMENT',
                          -- a tax payment is the owner's, not a payee's
                          -- fee: the books keep it off the P&L the same way
                          'GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT')"""
    rows = conn.execute(
        f"""SELECT {DISPLAY_MERCHANT} AS payee,
                   COALESCE(SUM({paid_to_vendor})
                            FILTER (WHERE NOT {by_card}), 0) AS paid,
                   COALESCE(SUM({paid_to_vendor})
                            FILTER (WHERE {by_card}), 0) AS paid_by_card,
                   array_agg(DISTINCT t.merchant_id::text)
                       FILTER (WHERE t.merchant_id IS NOT NULL) AS mids
            FROM transactions t {MC_JOIN}
            WHERE {is_payment}
              AND EXTRACT(YEAR FROM t.date) = %(yr)s
            GROUP BY {DISPLAY_MERCHANT} HAVING SUM({paid_to_vendor}) > 0
            ORDER BY paid DESC""", params).fetchall()
    back = _vendor_refunds(conn, entity_id, year, by_card, is_payment)
    marks = _marks(conn, entity_id)
    threshold = reportable_1099_threshold(year)
    out = []
    for r in rows:
        m = _mark_for(marks, r["payee"], r["mids"] or [])
        refund, refund_card = back.get(r["payee"], (0.0, 0.0))
        paid = round(max(0.0, float(r["paid"]) - refund), 2)
        by_card_paid = round(max(0.0, float(r["paid_by_card"]) - refund_card),
                             2)
        if paid <= 0 and by_card_paid <= 0:
            continue                    # the vendor gave it all back
        out.append({"merchant": r["payee"], "paid": paid,
                    "paid_by_card": by_card_paid,
                    "reportable": bool(m and m["reportable"]),
                    "tin_last4": m["tin_last4"] if m else None,
                    "needs_1099": bool(m and m["reportable"]
                                       and paid >= threshold)})
    out.sort(key=lambda v: -v["paid"])
    return out


def _vendor_refunds(conn, entity_id: str, year: int, by_card: str,
                    is_payment: str) -> dict:
    """payee -> (refunded off the form amount, refunded by card): the
    year's deposits from a vendor that the P&L nets off that vendor's
    cost as a refund (books._inflow_role), and that no reimbursement link
    already ties to a charge (those are netted charge by charge in
    vendor_totals). The 1099 amount is what the business paid the payee,
    so a vendor's own refund comes off it the way it comes off the books;
    a refund to a card comes off the card part.

    Only a refund of a payment made in the same year comes off. The form
    counts each calendar year's payments gross, so a January refund of a
    December payment would otherwise erase part of a different year's
    payments — and can drop a contractor under the threshold for the year
    they were paid in full. The payment a refund reverses is found the way
    the P&L finds the cost it reverses (books._reversed_cost: the payee's
    payment on or before the refund within a year, the exact amount if
    one matches, else the most recent); a refund with no such payment is
    not netted, since the form then has nothing it could reverse."""
    from . import books, reporting
    from .merchant_dedup import DISPLAY_MERCHANT, MC_JOIN
    from .books import _BIZ_TXN
    rows = conn.execute(
        f"""SELECT {DISPLAY_MERCHANT} AS payee, t.amount, t.date,
                   COALESCE(t.category_override, t.category_primary) AS category,
                   t.category_detailed AS cat_detailed,
                   {reporting.ORIGINAL_CAT} AS cat_original,
                   {reporting.PARTLY_CLAIMED_DEPOSIT} AS partly_claimed,
                   c.sched_c_line, ({by_card}) AS card
              FROM transactions t {MC_JOIN}
              LEFT JOIN business_txn_class c ON c.txn_id = t.id
             WHERE {_BIZ_TXN} AND t.removed = 0 AND t.amount < 0
               AND EXTRACT(YEAR FROM t.date) = %(yr)s
               AND NOT EXISTS (SELECT 1 FROM reimbursements pr
                                WHERE pr.reimburse_id = t.id)""",
        {"eid": entity_id, "yr": year}).fetchall()
    # every payment a refund in this year could reverse
    payments: dict = {}
    for p in conn.execute(
            f"""SELECT {DISPLAY_MERCHANT} AS payee, t.date, t.amount
                  FROM transactions t {MC_JOIN}
                 WHERE {is_payment}
                   AND t.date >= %(lo)s AND t.date <= %(hi)s
                 ORDER BY t.date""",
            {"eid": entity_id, "lo": dt.date(year, 1, 1)
             - books._REFUND_LOOKBACK,
             "hi": dt.date(year, 12, 31)}).fetchall():
        books._list_cost(payments, p["payee"],
                         (p["date"], round(float(p["amount"]), 2)))
    out: dict = {}
    for r in rows:
        t = dict(r)
        t["partly_claimed"] = bool(t["partly_claimed"])
        if books._inflow_role(t) != "refund" or not t["payee"]:
            continue
        paid = books._reversed_cost(t, payments)
        if paid is None or paid[0].year != year:
            continue
        plain, card = out.get(t["payee"], (0.0, 0.0))
        amt = -float(t["amount"])
        out[t["payee"]] = ((plain, card + amt) if t["card"]
                           else (plain + amt, card))
    return out


def _marks(conn, entity_id: str) -> list[dict]:
    """The entity's vendor marks, each with the live merchant it now
    follows: a mark made for a merchant that has since been merged away
    belongs to the merchant its rows went to."""
    from . import merchant_identity
    out = []
    for r in conn.execute(
            "SELECT id, merchant, merchant_id, reportable, tin_last4, "
            "merged_from FROM vendor_1099 WHERE entity_id = %s "
            "ORDER BY created_at, id", (entity_id,)).fetchall():
        m = dict(r)
        sid = (merchant_identity._survivor(conn, r["merchant_id"])
               if r["merchant_id"] else None)
        m["follows"] = str(sid) if sid else None
        out.append(m)
    return out


def _mark_for(marks: list[dict], payee: str, mids) -> dict | None:
    """The mark for one payee: by the merchant its rows belong to first,
    else by the name for a mark no merchant stands behind. Two marks that
    reach one merchant (made before a merge) read as one: reportable when
    either was, and the first TIN on file."""
    mids = {str(i) for i in mids}
    hit = [m for m in marks if m["follows"] and m["follows"] in mids]
    if not hit:
        hit = [m for m in marks if m["merchant"] == payee
               and (m["follows"] is None or not mids)]
    if not hit:
        return None
    return {"reportable": any(m["reportable"] for m in hit),
            "tin_last4": next((m["tin_last4"] for m in hit
                               if m["tin_last4"]), None)}


def _merchant_named(conn, name: str) -> str | None:
    """The one merchant the payee shown as `name` is, when exactly one
    stands behind it: the merchant its rows are filed under, else the one
    live merchant of that name."""
    from .merchant_dedup import DISPLAY_MERCHANT, MC_JOIN
    ids = [r["id"] for r in conn.execute(
        f"SELECT DISTINCT t.merchant_id::text AS id FROM transactions t "
        f"{MC_JOIN} WHERE t.removed = 0 AND t.merchant_id IS NOT NULL "
        f"AND {DISPLAY_MERCHANT} = %s LIMIT 2", (name,)).fetchall()]
    if not ids:
        ids = [r["id"] for r in conn.execute(
            "SELECT id::text AS id FROM merchants WHERE name = %s "
            "AND merged_into IS NULL LIMIT 2", (name,)).fetchall()]
    return ids[0] if len(ids) == 1 else None


def hold_vendor_marks(conn) -> None:
    """One person's save of a 1099 mark at a time, to the end of the
    transaction. A save that keeps what it does not name reads the row
    first, so nothing may write the row in between.

    The lock is the one a merge or rename holds while it moves the marks of
    the payees it folds together: a save that read its row before the merge
    wrote it would put the old, empty number over the one just moved in.
    Taken before the business row, the order those writers have: a save
    waiting here with the business row in hand would stop the merge's own
    write to that business."""
    from . import merchant_identity
    merchant_identity.lock_identity_for_request(conn)


def vendor_tin(conn, entity_id: str, merchant: str) -> str | None:
    """The TIN last four on file for the payee shown as `merchant`, or
    None."""
    row = vendor_on_file(conn, entity_id, merchant)
    return row["tin_last4"] if row else None


def vendor_on_file(conn, entity_id: str, merchant: str) -> dict | None:
    """The mark on file (`reportable`, `tin_last4`) for the payee shown as
    `merchant`, found the way mark_vendor finds it (by the merchant behind
    the name, else the name), or None."""
    mid = _merchant_named(conn, merchant)
    row = conn.execute(
        "SELECT reportable, tin_last4 FROM vendor_1099 WHERE entity_id = %s"
        " AND (merchant = %s OR (%s::text IS NOT NULL"
        "      AND merchant_id::text = %s::text))"
        " ORDER BY (merchant_id::text = %s::text) DESC NULLS LAST LIMIT 1",
        (entity_id, merchant, mid, mid, mid)).fetchone()
    return dict(row) if row else None


def mark_vendor(conn, entity_id: str, merchant: str, *, reportable: bool = True,
                tin_last4=None) -> None:
    """Mark the payee shown as `merchant` 1099-reportable (or not). The
    mark is kept for the merchant behind that name when there is one, so a
    rename, merge or string clean carries it along (follow_merchant_rename);
    the name is what the screens show."""
    # store ONLY the last 4 — never a full TIN/SSN in this column. Accept a
    # full number but keep only its last 4 digits; reject junk.
    if tin_last4 not in (None, ""):
        tin_last4 = tin_ending(tin_last4)
        if not tin_last4:
            raise ValueError("TIN must contain digits")
    else:
        tin_last4 = None
    mid = _merchant_named(conn, merchant)
    with conn.transaction():
        if tin_last4:
            _number_given(conn, tin_last4)
        same = None
        if mid is not None:
            # a mark already made for this merchant under an older name.
            # Two can follow it when a merge left one behind for each side
            # (a restored archive carries whatever it was given); only one
            # mark per merchant may stand, so the one already holding the
            # merchant's id is kept and the rest fold into it
            following = [m for m in _marks(conn, entity_id)
                         if m["follows"] == mid]
            if following:
                same = next((m for m in following
                             if str(m["merchant_id"]) == mid), following[0])
                extra = [m["id"] for m in following if m is not same]
                if extra:
                    _fold_marks(conn, same["id"], extra)
        if same is not None:
            # the payee's current name replaces the old one; a name-only
            # mark already standing under the current name is this one
            conn.execute(
                "DELETE FROM vendor_1099 WHERE entity_id = %s AND merchant = %s "
                "AND id <> %s AND merchant_id IS NULL",
                (entity_id, merchant, same["id"]))
            clash = conn.execute(
                "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                "AND merchant = %s AND id <> %s",
                (entity_id, merchant, same["id"])).fetchone()
            conn.execute(
                "UPDATE vendor_1099 SET merchant = %s, merchant_id = %s, "
                "reportable = %s, tin_last4 = %s WHERE id = %s",
                (same["merchant"] if clash else merchant, mid, reportable,
                 tin_last4, same["id"]))
            row = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                               "WHERE id = %s", (same["id"],)).fetchone()
            own, parts = _parts(row)
            if _has_own(row):
                # said about the merged payee: it stands for all of it until
                # a merge is undone, and stays this payee's afterwards
                _store_mark(conn, same["id"], {
                    "reportable": bool(reportable), "tin_last4": tin_last4,
                    "note": (own or {}).get("note"), "spoken": True}, parts)
            return
        conn.execute(
            """INSERT INTO vendor_1099 (entity_id, merchant, merchant_id,
                                        reportable, tin_last4)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (tenant_id, entity_id, merchant) DO UPDATE SET
                 reportable = EXCLUDED.reportable,
                 tin_last4 = EXCLUDED.tin_last4,
                 merchant_id = COALESCE(vendor_1099.merchant_id,
                                        EXCLUDED.merchant_id)""",
            (entity_id, merchant, mid, reportable, tin_last4))


# ---- what a mark is made of --------------------------------------------------
# A mark on a payee other payees were merged into stands for several marks a
# person made. `merged_from` keeps every one of them whole:
#
#   {"own": {reportable, tin_last4, note}}   what was said about this payee
#                                            itself; null when nothing was
#   {"from", "id", "raws", "mark": {...}}    what was said about a payee merged
#                                            in, and the bank strings that were
#                                            that payee's (`copied`: a copy a
#                                            string clean's split made).
#                                            `mark` is null when nothing was
#                                            said: its strings are then known
#                                            not to be the marked payee's
#
# and the mark's own columns are what they come to together. A string belongs
# to one of them only, so an undo, which moves one string at a time, takes
# along exactly the marks whose strings all left, and in whichever order the
# undos are made each mark ends on the payee it was made for. A mark nothing
# was merged into has no such entry: its columns are its own, and {"known":
# true} says a rename since was noted this way too. Beside them
# {"moved_to": [merchant ids]} says where a feed took its payments
# (note_payments_moved), and {"numbers": [...]} whose each tax number is on a
# mark an older release moved (number_holders).

_MARK_COLS = ("id, entity_id, merchant, merchant_id::text AS mid, "
              "reportable, tin_last4, note, merged_from")


def tin_ending(v) -> str | None:
    """The last four digits of a tax number, all this app keeps of one, or
    None for what holds none."""
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        return None
    return "".join(c for c in str(v) if c in "0123456789")[-4:] or None


def archived_notes(notes: list, said: dict, merchant_here, known) -> list:
    """`merged_from` as a restore may write it: every reader indexes these
    notes by key, so one that is not in its shape is left out, and a tax
    number in them keeps its last four. `said` is what the mark's own columns
    say, `merchant_here(id)` the id an archived merchant has here, `known` the
    ids of the merchants there are."""
    def strings(v) -> bool:
        return isinstance(v, list) and all(isinstance(r, str) for r in v)

    def word(v) -> dict:
        """What was said about a payee; only the keys it came with."""
        out = dict(v)
        if "tin_last4" in out:
            out["tin_last4"] = tin_ending(out["tin_last4"])
        if "reportable" in out:
            out["reportable"] = out["reportable"] is True
        if not isinstance(out.get("note"), (str, type(None))):
            out["note"] = None
        return out

    newer = any(isinstance(n, dict) and "own" in n for n in notes)
    out: list = []
    for n in notes:
        if not isinstance(n, dict):
            continue
        n = dict(n)
        if "own" in n:
            own = n["own"]
            n["own"] = ({**_said_of(said), **word(own)}
                        if isinstance(own, dict) else None)
        elif "from" in n:
            n["raws"] = n.get("raws") or []
            if (not isinstance(n["from"], str) or not strings(n["raws"])
                    or not isinstance(n.get("id"), (str, type(None)))
                    or (newer and "mark" not in n)
                    or not all(isinstance(n.get(k), (dict, type(None)))
                               for k in ("mark", "into_prior"))):
                continue
            n["id"] = merchant_here(n["id"]) if n.get("id") else None
            for k in ("mark", "into_prior"):
                if n.get(k) is not None:
                    n[k] = word(n[k])
        elif "numbers" in n:
            n["numbers"] = [
                {**h, "tin": tin_ending(h["tin"]),
                 "sure": h.get("sure") is True,
                 **({"or": [o for o in h["or"] if isinstance(o, list)
                            and len(o) == 2 and isinstance(o[0], str)
                            and strings(o[1])]
                     if isinstance(h["or"], list) else []}
                    if "or" in h else {})}
                for h in (n["numbers"] if isinstance(n["numbers"], list)
                          else [])
                if isinstance(h, dict) and tin_ending(h.get("tin"))
                and isinstance(h.get("payee"), str)
                and strings(h.get("raws"))]
        elif "moved_to" in n:
            n = {"moved_to": [i for i in map(merchant_here, moved_to(n))
                              if i in known]}
        out.append(n)
    if newer and not any(n.get("own") or ("from" in n and n["mark"])
                         for n in out):
        # none of what the mark was made of could be read: its columns are
        # what is left of it, and stand as the payee's own
        out = [{"own": _said_of(said)} if "own" in n else n for n in out]
    return out


def _said_of(m) -> dict:
    return {"reportable": bool(m["reportable"]), "tin_last4": m["tin_last4"],
            "note": m["note"]}


def _part(name: str, mid, raws, mark: dict, parts=(), **more) -> dict:
    """What was said about one payee, as part of the mark it is merged into.
    A string already another part's stays that one's."""
    mine = set(raws) - {r for p in parts for r in p["raws"]}
    return {"from": name, "id": mid and str(mid),
            "raws": sorted(mine or raws), "had_into": True, "mark": mark,
            **more}


def _is_older(m) -> bool:
    """Was what this mark was merged from noted by an older release? It wrote
    no `own`, and which strings were whose cannot be told from it, so such a
    mark is followed and undone as that release did (`_follow_older`,
    `_undo_older`) until its last note is gone."""
    notes = [n for n in m["merged_from"] or [] if isinstance(n, dict)]
    return any("from" in n for n in notes) \
        and not any("own" in n for n in notes)


def _knows(m) -> bool:
    """Was this mark there for a rename made since each payee's own strings
    are noted? One that was not says nothing of them; its undos only relabel
    it, as they did when those renames were made."""
    return not _is_older(m) and any(
        isinstance(n, dict) and ("own" in n or "known" in n)
        for n in m["merged_from"] or [])


def _has_own(m) -> bool:
    return any(isinstance(n, dict) and "own" in n
               for n in m["merged_from"] or [])


def _parts(m) -> tuple[dict | None, list]:
    """(what was said about the payee itself, the parts merged in)."""
    notes = [n for n in m["merged_from"] or [] if isinstance(n, dict)]
    own = next((n["own"] for n in notes if "own" in n), _said_of(m))
    parts = [dict(n) for n in notes if "own" not in n and "from" in n]
    if any("own" in n for n in notes) or not parts:
        return own, parts
    return _older_parts(m, parts)


def _older_parts(m, notes: list) -> tuple[dict | None, list]:
    """_parts for a journal an older release wrote: one entry per merge in
    the order they were made, each with every string that moved and what the
    survivor said before (`into_prior`); `had_into` false is a mark that
    moved onto a payee without one. An entry whose strings a later one moved
    again was merged into that later one's payee, not into this mark's."""
    blank = {"reportable": True, "tin_last4": None, "note": None}

    def before(entries):
        """What the payee `entries` were merged into said about itself."""
        if entries and entries[0].get("had_into"):
            return {**blank, **(entries[0].get("into_prior") or {})}
        return None

    # a mark that moved whole left no `mark` in its note: it is what the mark
    # said until another was merged into it, or says now
    base = next((n.get("into_prior") for n in notes
                 if n.get("had_into") and n.get("into_prior")), _said_of(m))
    out: list = []
    onto: dict = {}
    for i, n in enumerate(notes):
        raws = set(n.get("raws") or [])
        onto.setdefault(next(
            (j for j in range(i + 1, len(notes))
             if raws and raws <= set(notes[j].get("raws") or [])), None),
            []).append(n)
    for i, n in enumerate(notes):
        said = {**blank, **(n.get("mark") or base)}
        if i in onto:
            said = before(onto[i])
        if said is not None:
            out.append(_part(n["from"], n.get("id"), n.get("raws") or [],
                             said, out,
                             **({"copied": True} if n.get("copied") else {})))
    own = before(onto.get(None, []))
    # what was said on the merged payee after the merge is its own
    now, was = _said_of(m), _together(own, out)
    later = {k: now[k] for k in ("tin_last4", "note")
             if now[k] not in {None, *(p["mark"].get(k) for p in out)}}
    if later.keys() - {k for k in later if later[k] == was[k]} \
            or now["reportable"] != was["reportable"]:
        own = {**blank, **(own or {}), **later,
               "reportable": now["reportable"], "spoken": True}
    return own, out


def _together(own: dict | None, parts: list) -> dict:
    """What a mark's columns say: 1099-reportable when any of it is, the
    payee's own TIN and note, else the first on file."""
    parts = [p for p in parts if p["mark"] is not None]
    said = ([own] if own is not None else []) + [p["mark"] for p in parts]
    notes = ([own.get("note")] if own is not None else []) + [
        f"carried from {p['from']} on split"
        + (f": {p['mark']['note']}" if p["mark"].get("note") else "")
        if p.get("copied") else p["mark"].get("note") for p in parts]
    note = next((n for n in notes if n), None)
    if own is not None and own.get("spoken"):
        # the person marked the merged payee itself: their word is the flags
        return {**_said_of(own), "note": note}
    return {"reportable": any(s.get("reportable") for s in said),
            "tin_last4": next((s["tin_last4"] for s in said
                               if s.get("tin_last4")), None),
            "note": note}


def _store_mark(conn, mark_id, own: dict | None, parts: list) -> None:
    """Write a mark back from what it is made of; with nothing left of it,
    the row goes."""
    from .compat import jsonb
    if own is None and all(p["mark"] is None for p in parts):
        conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (mark_id,))
        return
    s = _together(own, parts)
    conn.execute(
        "UPDATE vendor_1099 SET reportable = %s, tin_last4 = %s, note = %s, "
        # beside what the mark is made of: where a feed took its payments, and
        # whose the numbers are that an older release moved
        "merged_from = %s || jsonb_path_query_array(merged_from, "
        "'$[*] ? (exists(@.moved_to) || exists(@.numbers))') WHERE id = %s",
        (s["reportable"], s["tin_last4"], s["note"],
         jsonb([{"own": own}, *parts] if parts else [{"known": True}]),
         mark_id))


def _is_home(p: dict, mid: str, name: str) -> bool:
    return p["id"] == mid or p["from"].lower() == name.lower()


def _name_taken_again(conn, p: dict) -> bool:
    """Can a string of this part still be undone to a time before it lost
    the payee's name and got it back? Then the part is not the payee's own
    again yet: the merchant of that name is another one until it is."""
    return conn.execute(
        "SELECT 1 FROM merchant_renames lost JOIN merchant_renames got "
        "    ON got.raw_merchant = lost.raw_merchant AND got.id > lost.id "
        " WHERE lost.raw_merchant = ANY(%s) "
        "   AND lower(got.to_canonical) = lower(%s) "
        "   AND (lost.from_canonical IS NULL "
        "        OR lower(lost.from_canonical) = lower(%s)) LIMIT 1",
        (p["raws"], p["from"], p["from"])).fetchone() is not None


def _add_parts(own: dict | None, parts: list, new: list, home, *,
               apart: bool = False) -> tuple:
    """(own, parts) with `new` added; `home(p)` says a part is the payee's
    own mark come back (or another spelling of the payee itself). `apart`
    (an undo): a payee with a word of its own by now is another one that
    took the name, and what comes back stays beside its word."""
    if new and own is not None:
        own = {k: v for k, v in own.items() if k != "spoken"}
    parts = list(parts)
    for p in new:
        same = next((q for q in parts if (q["id"], q["from"]) ==
                     (p["id"], p["from"]) and q.get("copied")
                     and p.get("copied")), None)
        if home(p) and not (apart and own is not None
                            and not p.get("copied")):
            if p["mark"] is None or own is None:
                own = own or p["mark"]
            elif not p.get("copied"):      # else it kept its own all along
                own = {"reportable": bool(own.get("reportable")
                                          or p["mark"].get("reportable")),
                       **{k: own.get(k) or p["mark"].get(k)
                          for k in ("tin_last4", "note")}}
        elif same is not None:
            same["raws"] = sorted({*same["raws"], *p["raws"]})
        else:
            parts.append(p)
    return own, parts


def _give_mark(conn, entity_id, payee: tuple, new: list, home, *,
               apart: bool = False) -> None:
    """Add parts to the mark of `payee`, (id, name), making it one when it
    has none. A mark made for that name alone is this payee's too."""
    mid, name = str(payee[0]), payee[1]
    m = conn.execute(
        f"SELECT {_MARK_COLS} FROM vendor_1099 WHERE entity_id = %s "
        "AND (merchant_id::text = %s "
        "     OR (merchant_id IS NULL AND lower(merchant) = lower(%s))) "
        "ORDER BY (merchant_id IS NULL), created_at, id LIMIT 1 FOR UPDATE",
        (entity_id, mid, name)).fetchone()
    if m is None:
        if all(p["mark"] is None for p in new):
            return
        m = conn.execute(
            f"INSERT INTO vendor_1099 (entity_id, merchant, merchant_id) "
            f"VALUES (%s, %s, %s) RETURNING {_MARK_COLS}",
            (entity_id, _free_label(conn, entity_id, name), mid)).fetchone()
        own, parts = None, []
    else:
        own, parts = _parts(m)
        if m["mid"] is None:
            conn.execute("UPDATE vendor_1099 SET merchant_id = %s "
                         "WHERE id = %s", (mid, m["id"]))
    _store_mark(conn, m["id"], *_add_parts(own, parts, new, home, apart=apart))


def _free_label(conn, entity_id, name: str, besides=None) -> str:
    """`name`, or with a number when another payee's mark has that label. A
    mark is found by its merchant either way."""
    label, n = name, 1
    while conn.execute(
            "SELECT 1 FROM vendor_1099 WHERE entity_id = %s AND merchant = %s "
            "AND id IS DISTINCT FROM %s", (entity_id, label, besides)
            ).fetchone():
        n += 1
        label = f"{name} ({n})"
    return label


def _label_mark(conn, m, name: str) -> None:
    if m["merchant"] != name:
        conn.execute("UPDATE vendor_1099 SET merchant = %s WHERE id = %s",
                     (_free_label(conn, m["entity_id"], name, m["id"]),
                      m["id"]))


def _all_of(m, raws) -> list:
    """Everything a mark is made of, as parts of the one it folds into:
    `raws` are the strings that move with it."""
    own, parts = _parts(m)
    if own is not None:
        said = {k: v for k, v in own.items() if k != "spoken"}
        parts.append(_part(m["merchant"], m["mid"], raws, said, parts))
    elif set(raws) - {r for p in parts for r in p["raws"]}:
        # nobody spoke of the payee the marks were merged into: where they go
        # now, his strings are known to be none of the marked payee's
        parts.append(_part(m["merchant"], m["mid"], raws, None, parts))
    return parts


def _fold_marks(conn, keep_id, extra_ids: list) -> None:
    """Fold extra marks into the one kept for their merchant (a merge that
    never reached follow_merchant left them side by side), so undoing that
    merge brings each back as it was."""
    keep = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 WHERE id = %s "
                        "FOR UPDATE", (keep_id,)).fetchone()
    new: list = []
    for m in conn.execute(
            f"SELECT {_MARK_COLS} FROM vendor_1099 "
            "WHERE id = ANY(%s) ORDER BY created_at, id FOR UPDATE",
            (list(extra_ids),)).fetchall():
        # the strings whose rows were this mark's merchant before the merge
        # that brought it here: still filed under that merchant's id, or
        # journalled as renamed away from its name
        raws = sorted({r["raw"] for r in conn.execute(
            "SELECT raw_merchant AS raw FROM merchant_canonical "
            "WHERE merchant_id::text = %s "
            "UNION SELECT raw_merchant FROM merchant_renames "
            "WHERE lower(from_canonical) = lower(%s)",
            (m["mid"] or "", m["merchant"])).fetchall()})
        new += _all_of(m, raws)
    conn.execute("DELETE FROM vendor_1099 WHERE id = ANY(%s)",
                 (list(extra_ids),))
    _store_mark(conn, keep_id, *_add_parts(*_parts(keep), new,
                                           lambda p: False))


# ---- marks follow the merchant ---------------------------------------------
# merchant_dedup.rename calls follow_merchant_rename after it moves rows
# (inside its transaction), and merchant_dedup.undo calls
# unfollow_merchant_rename after it puts one raw string back — the same
# pair bills keeps for bill chips.

def follow_merchant_rename(conn, display: str, old_ids, raws: list[str],
                           survivor: tuple) -> int:
    """Re-key every vendor mark made for the payee `display` to the merchant
    its rows were just filed under. A plain rename keeps the merchant and
    only the name changes. A merge folds the mark into the survivor's
    (reportable when either was, a TIN on file kept), which keeps what each
    was made of in `merged_from` so undo can put them back. `raws` are the
    strings that were its own and moved to `survivor`. Returns how many
    marks changed."""
    return follow_merchant(conn, display, old_ids, survivor, raws)


def follow_merchant(conn, display: str, old_ids, survivor: tuple,
                    raws: list[str]) -> int:
    """follow_merchant_rename for a caller that already knows the merchant
    the marks go to, as (id, name). `raws` journals which strings moved
    (empty when the move is not one a person can undo)."""
    sid, sname = str(survivor[0]), survivor[1]
    # the household's person rules are held by merchant id too and follow
    # in the same step
    from . import attribution
    attribution.follow_merchant(conn, old_ids, sid, sname, raws)
    old = {str(i) for i in old_ids if i}
    def marks():
        return conn.execute(
            f"SELECT {_MARK_COLS} FROM vendor_1099 "
            "WHERE merchant_id::text = ANY(%s) OR merchant_id::text = %s "
            "OR (merchant_id IS NULL "
            "    AND lower(merchant) IN (lower(%s), lower(%s))) "
            "ORDER BY created_at, id FOR UPDATE",
            (sorted(old), sid, display, sname)).fetchall()

    rows = marks()
    # the journal id of the rename being followed
    made = conn.execute(
        "SELECT min(id) AS id FROM merchant_renames WHERE raw_merchant = "
        "ANY(%s) AND to_canonical = %s GROUP BY at ORDER BY at DESC LIMIT 1",
        (list(raws), sname)).fetchone()
    made = made and made["id"]
    older = {r["entity_id"] for r in rows if _is_older(r)}
    # whose the numbers are is written down while the journal and the notes
    # still tell: the marks are about to become one
    _note_numbers(conn, number_holders(
        conn, [r for r in rows if r["entity_id"] in older],
        {r["id"]: (raws, made) for r in rows if r["mid"] != sid
         or r["merchant"].lower() == display.lower() != sname.lower()}))
    both = older & {r["entity_id"] for r in rows if _has_own(r)}
    if both:
        # one noted each way: they become one of the newer kind
        older -= both
    first = [r for r in rows if raws and r["entity_id"] not in older
             and not _knows(r)]
    for m in first:
        # the first rename noted on it: strings that renames before it can
        # still be undone to take away were never this payee's
        moves = m["mid"] in old or (
            m["mid"] is None and m["merchant"].lower() == display.lower())
        held = set(raws) if moves else {r["raw"] for r in conn.execute(
            "SELECT raw_merchant AS raw FROM merchant_canonical "
            "WHERE merchant_id::text = %s", (sid,)).fetchall()} - set(raws)
        came = held - set(_first_strings(
            conn, *((display, held, made) if moves else (sname, held)))[1])
        _store_mark(conn, m["id"], _said_of(m), [
            _part(r, None, [r], None) for r in sorted(came)])
    if first or older or both:
        rows = marks()

    def home(p):
        # the payee itself: its own id, or its name with nothing (a mark made
        # by name) or nothing a person can undo (two rows of one name) apart
        return p["id"] == sid or (p["from"].lower() == sname.lower()
                                  and (p["id"] is None or not raws))

    changed = 0
    for eid in older:
        changed += _follow_older(conn, [
            r for r in rows if r["entity_id"] == eid], old - {sid}, sid,
            sname, display, raws)
    for m in rows:
        if m["entity_id"] in older:
            continue
        if m["mid"] == sid:                # it stays; a rename re-labels it
            _label_mark(conn, m, sname)
            changed += m["merchant"] != sname
            if raws and old - {sid} and not any(
                    r["entity_id"] == m["entity_id"] and r is not m
                    for r in rows):
                # nobody said anything about the payee merged in
                own, parts = _parts(m)
                _store_mark(conn, m["id"], own, [*parts, _part(
                    display, min(old - {sid}), raws, None, parts)])
            continue
        if m["mid"] is None and m["merchant"].lower() == sname.lower() \
                and not any(r["mid"] == sid and r["entity_id"] ==
                            m["entity_id"] for r in rows):
            _give_mark(conn, m["entity_id"], (sid, sname), [], home)
            continue
        new = _all_of(m, raws)
        conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
        _give_mark(conn, m["entity_id"], (sid, sname), new, home)
        changed += 1
    return changed


def _older_notes(m) -> list:
    return [n for n in m["merged_from"] or [] if "known" not in n]


def _follow_older(conn, marks: list, old: set, sid: str, sname: str,
                  display: str, raws: list) -> int:
    """follow_merchant for the marks of one business when an older release
    noted what one of them was merged from: the note this move adds is one of
    the same kind, so that `_undo_older` reads them all alike."""
    from .compat import jsonb
    moving = [m for m in marks if m["mid"] in old or (
        m["mid"] is None and m["merchant"].lower() == display.lower())]
    into = [m for m in marks if m not in moving]
    if not moving:
        for m in into:
            _label_mark(conn, m, sname)
        return 0
    if into:
        tgt = dict(next((m for m in into if m["mid"] == sid), into[0]))
        notes = _older_notes(tgt)
    else:
        tgt = dict(moving.pop(0))
        notes = [*_older_notes(tgt),
                 {"from": tgt["merchant"], "id": tgt["mid"],
                  "raws": sorted(raws), "had_into": False}]
    for m in moving:
        notes.append({"from": m["merchant"], "id": m["mid"],
                      "raws": sorted(raws), "had_into": True,
                      "mark": {k: m[k] for k in ("reportable", "tin_last4")},
                      "into_prior": {k: tgt[k] for k in
                                     ("reportable", "tin_last4")}})
        for n in notes:
            if "numbers" in n:
                n["numbers"] = [*n["numbers"], *_numbers_of(m)]
        tgt["reportable"] = tgt["reportable"] or m["reportable"]
        tgt["tin_last4"] = tgt["tin_last4"] or m["tin_last4"]
        conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
    conn.execute(
        "UPDATE vendor_1099 SET merchant = %s, merchant_id = %s, "
        "reportable = %s, tin_last4 = %s, merged_from = %s WHERE id = %s",
        (_free_label(conn, tgt["entity_id"], sname, tgt["id"]), sid,
         tgt["reportable"], tgt["tin_last4"], jsonb(notes), tgt["id"]))
    return 1 + len(moving)


def follow_merchant_split(conn, old_id, old_name: str, parts: list,
                          keep_old: bool) -> int:
    """A string clean split one merchant into several (or moved part of it
    away). `parts` is [(survivor id, survivor name, raw strings it took)].

    A mark carries one payee's tax number, so it is never copied: what was
    said about a payee goes along only with the one part that took every
    charge of that payee. Otherwise nothing says which part he is, and it
    stays on the old merchant, held there even with no charge left, while
    an alert asks (marks_to_place). Returns how many marks changed."""
    # the household's person rules are held by merchant id too and are
    # copied in the same step
    from . import attribution, merchant_sql
    attribution.follow_merchant_split(conn, old_id, [p[0] for p in parts],
                                      keep_old)
    old_id = str(old_id)
    olds = conn.execute(
        f"SELECT {_MARK_COLS} FROM vendor_1099 "
        " WHERE merchant_id::text = %s "
        "    OR (merchant_id IS NULL AND lower(merchant) = lower(%s)) "
        " ORDER BY created_at, id FOR UPDATE", (old_id, old_name)).fetchall()
    if not olds:
        return 0
    left = {r["raw"] for r in conn.execute(
        f"SELECT DISTINCT {merchant_sql.RAW_KEY} AS raw FROM transactions t "
        " WHERE t.merchant_id::text = %s AND t.removed = 0",
        (old_id,)).fetchall()}
    took = {str(sid): (sname, set(raws)) for sid, sname, raws in parts}

    def heir(raws):
        """The one part all of these strings went to, or None."""
        to = [sid for sid, (_n, mine) in took.items() if mine & raws]
        return to[0] if len(to) == 1 and not raws & left else None

    changed = 0
    for o in olds:
        own, inner = _parts(o)
        stay: list = []
        go: dict = {}
        for p in inner:
            to = heir(set(p["raws"]))
            if to is None:
                stay.append(p)
            else:
                go.setdefault(to, []).append(p)
        # a string no part answers for was the payee's own
        rest = (left | {r for _n, mine in took.values() for r in mine}) - {
            r for p in inner for r in p["raws"]}
        to = heir(rest) if own is not None else None
        if to is not None:
            go.setdefault(to, []).append(_part(
                old_name, old_id, rest,
                {k: v for k, v in own.items() if k != "spoken"}))
            own = None
        if o["mid"] is None:           # held by id, as every mark that stays
            conn.execute("UPDATE vendor_1099 SET merchant_id = %s "
                         "WHERE id = %s", (old_id, o["id"]))
        if not go:
            continue
        _store_mark(conn, o["id"], own, stay)
        for sid, new in go.items():
            _give_mark(conn, o["entity_id"], (sid, took[sid][0]), new,
                       lambda p, to=sid: p["id"] == to)
        changed += 1
    return changed


def moved_to(note) -> list[str]:
    """The merchants a mark's note says a feed took its payments to; of a
    note that is not in that shape (a hand-edited archive), nothing."""
    to = note.get("moved_to") if isinstance(note, dict) else None
    return [i for i in to if isinstance(i, str)] if isinstance(to, list) else []


def note_payments_moved(conn, old_id, old_name: str, to: list[str]) -> None:
    """A feed filed charges of the merchant `old_id`, under their own bank
    line, with the new merchants `to`, and it is not clear they are the same
    payee: its marks stay, and remember where to for `marks_to_place`."""
    from .compat import jsonb
    for m in conn.execute(
            "SELECT id, merged_from FROM vendor_1099 "
            "WHERE merchant_id::text = %s "
            "   OR (merchant_id IS NULL AND lower(merchant) = lower(%s)) "
            "ORDER BY created_at, id FOR UPDATE",
            (str(old_id), old_name)).fetchall():
        notes = [n for n in m["merged_from"] or [] if isinstance(n, dict)]
        been = {i for n in notes for i in moved_to(n)}
        conn.execute(
            "UPDATE vendor_1099 SET merchant_id = %s, merged_from = %s "
            "WHERE id = %s",
            (old_id, jsonb([*(n for n in notes if "moved_to" not in n),
                            {"moved_to": sorted(been | {str(i) for i in to})}
                            ]), m["id"]))


def marks_to_place(conn) -> list[dict]:
    """The 1099 marks whose payments a string clean's split or a feed's new
    name took elsewhere, one question each: {"payee", "now": [the payees its
    charges are filed under]}. It is answered once any of those payees is
    marked, reportable or not, and gone when the charges are back."""
    from . import books, merchant_identity, merchant_sql
    out = []
    for m in conn.execute(
            """SELECT v.entity_id, m.name, v.merchant_id, v.merged_from
                 FROM vendor_1099 v
                 JOIN merchants m ON m.id = v.merchant_id
                 JOIN business_entity e ON e.id = v.entity_id
                WHERE (v.reportable OR v.tin_last4 IS NOT NULL)
                  AND e.status = 'active'
                  AND (EXISTS (SELECT 1 FROM merchant_renames r
                               WHERE lower(r.from_canonical) = lower(m.name))
                       OR jsonb_path_exists(v.merged_from,
                                            '$[*].moved_to[*]'))
                ORDER BY m.name, v.entity_id""").fetchall():
        moved = [str(i) for i in merchant_identity._survivors(
            conn, [r["id"] for r in conn.execute(
                "SELECT id FROM merchants WHERE id::text = ANY(%s)",
                ([i for n in m["merged_from"] or [] for i in moved_to(n)],)
                ).fetchall()]).values()
            if i is not None and str(i) != str(m["merchant_id"])]
        now = conn.execute(
            f"""SELECT DISTINCT n.name, EXISTS (
                         SELECT 1 FROM vendor_1099 v
                          WHERE v.entity_id = %(eid)s
                            AND v.merchant_id = n.id) AS marked
                  FROM transactions t
                  JOIN merchants n ON n.id = t.merchant_id
                 WHERE (n.id::text = ANY(%(moved)s)
                        OR {merchant_sql.RAW_KEY} IN (
                               SELECT r.raw_merchant FROM merchant_renames r
                                WHERE lower(r.from_canonical)
                                      = lower(%(name)s)))
                   AND n.name <> %(name)s AND t.removed = 0 AND t.amount > 0
                   AND {books._BIZ_TXN}
                 ORDER BY n.name""",
            {"eid": m["entity_id"], "name": m["name"], "moved": moved}
            ).fetchall()
        if now and not any(r["marked"] for r in now):
            out.append({"payee": m["name"], "now": [r["name"] for r in now]})
    return out


def _first_strings(conn, name: str, raws, before=None) -> tuple:
    """(the name, the strings) of the payee a merchant shown as `name` began
    as, of the strings `raws` it holds: those a later merge brought in left
    out, and its own renames followed back; and [[name, strings], ...] of
    those merges. `before` is the journal id of the
    rename that is asked about, when it is not today that is."""
    raws, merged = sorted(raws), []
    for _ in range(50):
        # a rename takes every string of a name, so one away from it is where
        # another merchant of that name ended
        steps = conn.execute(
            "SELECT min(id) AS id, from_canonical AS was, "
            "       array_agg(DISTINCT raw_merchant) AS raws "
            "  FROM merchant_renames "
            " WHERE raw_merchant = ANY(%(raws)s) AND to_canonical = %(name)s "
            "   AND from_canonical IS DISTINCT FROM to_canonical "
            "   AND (%(before)s::bigint IS NULL OR id < %(before)s) "
            "   AND id > coalesce((SELECT max(id) FROM merchant_renames "
            "        WHERE from_canonical = %(name)s "
            "          AND to_canonical <> %(name)s "
            "          AND (%(before)s::bigint IS NULL OR id < %(before)s)), 0)"
            " GROUP BY at, from_canonical ORDER BY 1",
            {"raws": raws, "name": name, "before": before}).fetchall()
        here = [r for r in raws if not any(r in s["raws"] for s in steps)]
        merged += [[s["was"] or s["raws"][0], s["raws"]]
                   for s in (steps if here else steps[1:])]
        if here or not steps:
            return name, here, merged
        raws, before = steps[0]["raws"], steps[0]["id"]
        if not steps[0]["was"]:
            break
        name = steps[0]["was"]
    return name, raws, merged


def number_holders(conn, marks=None, moved=None) -> dict:
    """Called by an undo before its rename leaves the journal: whose each tax
    number is on the marks an older release's renames moved, {mark id:
    [{"tin", "payee", "raws", "sure"}]}. It moves nothing; `_check_numbers`
    reads it when the undo is done. It is worked out once, at the first undo,
    and kept in `merged_from` as {"numbers": [...]}: the journal says less
    with every undo, and is `sure` only while nothing has left it. A payee
    whose mark was itself made of several when it was merged left no note of
    them: `or` are the payees merged into him before, [[name, strings], ...],
    one of whom the number can be. `marks` limits it to some; `moved` says of
    those a rename has just taken the strings of, {id: (strings, journal
    id)}."""
    from .bills import _journal_whole
    out: dict = {}
    if marks is None:
        marks = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099").fetchall()
    for m in marks:
        notes = [n for n in m["merged_from"] or [] if isinstance(n, dict)]
        if _knows(m) or any("numbers" in n for n in notes):
            continue
        notes = [n for n in notes if "from" in n]
        filed = [r["raw"] for r in conn.execute(
            "SELECT raw_merchant AS raw FROM merchant_canonical "
            "WHERE merchant_id::text = %s", (m["mid"],)).fetchall()]
        filed, before_it = (moved or {}).get(m["id"]) or (filed, None)
        since = conn.execute(
            "SELECT min(at) AS at FROM merchant_renames "
            "WHERE raw_merchant = ANY(%s)",
            ([*filed, *(r for n in notes for r in n.get("raws") or [])],)
            ).fetchone()["at"]
        if since and not notes:
            # what was undone before the mark was made did not touch it
            since = max(since, conn.execute(
                "SELECT created_at AS at FROM vendor_1099 WHERE id = %s",
                (m["id"],)).fetchone()["at"])
        sure = _journal_whole(conn, since) if since else True
        # the rename each note is of: the notes are in the order they were
        # made, and each names every string that moved
        at: dict = {}
        last = 0
        for n in notes:
            raws = sorted(set(n.get("raws") or []))
            step = conn.execute(
                "SELECT min(id) AS id FROM merchant_renames "
                "WHERE raw_merchant = ANY(%s) AND id > %s "
                "  AND (from_canonical IS NULL OR from_canonical = %s) "
                "GROUP BY at, to_canonical "
                "HAVING count(DISTINCT raw_merchant) = %s ORDER BY 1 LIMIT 1",
                (raws, last, n["from"], len(raws))).fetchone()
            at[id(n)] = step and step["id"]
            last = step["id"] if step else last
            sure = sure and step is not None
        found = []

        def add(tin, name, raws, note=None):
            before = at[id(note)] if note else before_it
            who, own, others = _first_strings(conn, name, raws, before)
            others = others if note and note.get("had_into") else []
            if tin and own:
                found.append({"tin": tin, "payee": who, "raws": own,
                              "sure": sure and not others,
                              **({"or": others} if others else {})})

        # merged into a payee who was then merged into this one: it says
        # nothing of this one's
        inner = {id(n) for i, n in enumerate(notes) for o in notes[i + 1:]
                 if o.get("had_into")
                 and set(n.get("raws") or []) <= set(o.get("raws") or [])}
        base = next((n["into_prior"].get("tin_last4") for n in notes
                     if n.get("had_into") and n.get("into_prior")
                     and id(n) not in inner),
                    m["tin_last4"])
        # the payee the mark was made for is the one it first moved from
        moved = next((n for n in notes if not n.get("had_into")
                      and not n.get("copied") and id(n) not in inner), None)
        if moved:
            add(base, moved["from"], moved.get("raws") or [], moved)
        else:
            add(base, m["merchant"], filed)
        for n in notes:
            if n.get("had_into"):
                add((n.get("mark") or {}).get("tin_last4"), n["from"],
                    n.get("raws") or [], n)
        out[m["id"]] = found
    return out


def _note_numbers(conn, holders: dict) -> None:
    from .compat import jsonb
    for mark_id, found in holders.items():
        conn.execute(
            "UPDATE vendor_1099 SET merged_from = merged_from || %s "
            "WHERE id = %s", (jsonb([{"numbers": found}]), mark_id))


def _number_given(conn, tin: str) -> None:
    """A number a person gives a payee is that payee's, whoever had it."""
    from .compat import jsonb
    for m in conn.execute(
            f"SELECT {_MARK_COLS} FROM vendor_1099 WHERE merged_from @> %s "
            "ORDER BY id FOR UPDATE",
            (jsonb([{"numbers": [{"tin": tin}]}]),)).fetchall():
        conn.execute(
            "UPDATE vendor_1099 SET merged_from = %s WHERE id = %s",
            (jsonb([{"numbers": [h for h in n["numbers"] if h["tin"] != tin]}
                    if "numbers" in n else n for n in m["merged_from"]]),
             m["id"]))


def _numbers_of(m) -> list:
    return next((n["numbers"] for n in m["merged_from"] or []
                 if isinstance(n, dict) and "numbers" in n), [])


def _strings_at(conn, mid) -> set:
    from . import merchant_identity
    return {r["raw"] for r in conn.execute(
        "SELECT raw_merchant AS raw FROM merchant_canonical "
        "WHERE merchant_id::text = %s",
        (str(merchant_identity._survivor(conn, mid)),)).fetchall()}


def _check_numbers(conn, raw_key: str, had: dict, ask: list) -> None:
    """A tax number never ends on a payee who did not have it. One that none
    of its payee's strings are filed with after an undo comes off and is
    remembered, to be back once a string of his is; `ask` gets the payees
    whose number came off or is on no mark any more. Where the journal had
    already lost something, or he is one of several, nothing is proven, and
    they are only named. `had` is
    {last four: its holders} from before the undo."""
    from .compat import jsonb
    have = set()
    for m in conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                          "ORDER BY id").fetchall():
        numbers = _numbers_of(m)
        # merged into it still: an undo that is to come brings it back
        have |= {(n.get(k) or {}).get("tin_last4")
                 for n in m["merged_from"] or [] for k in ("mark", "own")}
        tin = m["tin_last4"]
        if m["mid"] is None or not (numbers or tin in had):
            have.add(tin)
            continue
        here = _strings_at(conn, m["mid"])
        if tin is None:
            tin = next((h["tin"] for h in numbers if h.get("off")
                        and here & set(h["raws"])), None)
        mine = had.get(tin, [])
        for h in mine:
            who = [[h["payee"], h["raws"]], *h.get("or", [])]
            if h.get("or") and any(raw_key in raws for _n, raws in who) \
                    and not all(here & set(raws) for _n, raws in who):
                ask.extend(n for n, _raws in who)
            elif not h["sure"] and raw_key in {*h["raws"], *here}:
                ask.append(h["payee"])
        if mine and not any(here & set(h["raws"]) for h in mine):
            ask.extend(h["payee"] for h in mine)
            if all(h["sure"] for h in mine):
                tin = None
                numbers = [{**h, "off": True} if h["tin"] == m["tin_last4"]
                           else h for h in numbers]
        if tin != m["tin_last4"]:
            conn.execute(
                "UPDATE vendor_1099 SET tin_last4 = %s, merged_from = %s "
                "WHERE id = %s",
                (tin, jsonb([{"numbers": numbers} if "numbers" in n else n
                             for n in m["merged_from"] or []]), m["id"]))
        have.add(tin)
    for tin, holders in had.items():
        if tin not in have:
            ask.extend(n for h in holders if h["kept"]
                       for n in (h["payee"], *(o[0] for o in h.get("or", []))))


def _undo_older(conn, marks: list, raw_key: str, back: tuple) -> int:
    """unfollow_merchant_rename for the marks of one business when an older
    release noted what one of them was merged from. This is that release's own
    undo, step for step: its notes do not say whose each string was, and a guess
    could put a mark on the wrong payee, so this gives back what those notes
    were written to give back."""
    from .bills import _merchant_of_raw
    from .compat import jsonb
    bid, bname = back
    changed = 0
    for m in marks:
        # read again: one of these may have been folded into another
        m = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                         "WHERE id = %s", (m["id"],)).fetchone()
        if m is None:
            continue
        notes = list(m["merged_from"] or [])
        mine = [n for n in notes if raw_key in (n.get("raws") or [])]
        if not mine:
            # the merchant itself was renamed back: its mark takes the name
            if m["mid"] == bid and m["merchant"] != bname:
                _label_mark(conn, m, bname)
                changed += 1
            continue
        keep = [n for n in notes if n not in mine]
        rep, tin = m["reportable"], m["tin_last4"]
        mid, name = m["mid"], m["merchant"]
        drop = came = False
        for n in mine:
            left = [r for r in n.get("raws") or [] if r != raw_key
                    and (_merchant_of_raw(conn, r) or ("",))[0] == m["mid"]]
            if left:
                keep.append({**n, "raws": left})
                continue
            if n.get("had_into"):
                prior = n.get("into_prior") or {}
                rep = bool(prior.get("reportable", rep))
                tin = prior.get("tin_last4", tin)
                was = n.get("mark") or {}
                came |= bool(conn.execute(
                    """INSERT INTO vendor_1099 (entity_id, merchant,
                           merchant_id, reportable, tin_last4, merged_from)
                       VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (m["entity_id"], bname, bid,
                     bool(was.get("reportable", True)), was.get("tin_last4"),
                     jsonb([n for n in notes if "numbers" in n]))).rowcount)
            elif n.get("copied") and conn.execute(
                    "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                    "AND merchant_id::text = %s AND id <> %s",
                    (m["entity_id"], bid, m["id"])).fetchone():
                # a copy a split made, going back to a merchant that holds
                # its own mark again: it has nothing left to carry
                drop = True
            else:
                mid, name = bid, bname
        if drop and not any("from" in n for n in keep):
            conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
            changed += 1
            continue
        there = conn.execute(
            f"SELECT {_MARK_COLS} FROM vendor_1099 WHERE entity_id = %s "
            "AND merchant_id::text = %s AND id <> %s",
            (m["entity_id"], mid, m["id"])).fetchone()
        if there and _knows(there):
            conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
            _give_mark(conn, m["entity_id"], back, [_part(
                bname, bid, [raw_key], {"reportable": bool(rep),
                                        "tin_last4": tin, "note": m["note"]})],
                lambda p: _is_home(p, bid, bname), apart=True)
            changed += 1
            continue
        if there:
            # this undo or an earlier one left a mark there, for what it brought:
            # that release stopped with an error here. A merchant has one
            # mark, so that one is merged into this, noted as it noted merges
            others = [raw_key] if came else sorted(
                _strings_at(conn, mid) - {raw_key})
            if others:
                keep.append({
                    "from": there["merchant"], "id": there["mid"],
                    "raws": others, "had_into": True,
                    "mark": {k: there[k] for k in ("reportable", "tin_last4")},
                    "into_prior": {"reportable": rep, "tin_last4": tin}})
            rep, tin = rep or there["reportable"], tin or there["tin_last4"]
            keep += [n for n in there["merged_from"] or []
                     if "numbers" not in n and n not in keep]
            conn.execute("DELETE FROM vendor_1099 WHERE id = %s",
                         (there["id"],))
        if name != m["merchant"] and conn.execute(
                "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                "AND merchant = %s AND id <> %s",
                (m["entity_id"], name, m["id"])).fetchone():
            name = m["merchant"]
        conn.execute(
            "UPDATE vendor_1099 SET merchant = %s, merchant_id = %s, "
            "reportable = %s, tin_last4 = %s, merged_from = %s WHERE id = %s",
            (name, mid, rep, tin, jsonb(keep), m["id"]))
        changed += 1
    return changed


def unfollow_merchant_rename(conn, raw_key: str, into: str, left=None,
                             holders=None, ask=None) -> int:
    """`_unfollow`, and then no tax number on a payee who did not have it.
    `holders` is what `number_holders` read before the journal let the rename
    go; `ask` takes the names of the payees a person should look at."""
    _note_numbers(conn, holders or {})
    had: dict = {}
    for m in conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099").fetchall():
        kept = {m["tin_last4"]} | {
            (n.get(k) or {}).get("tin_last4") for n in m["merged_from"] or []
            for k in ("mark", "into_prior", "own")}
        for h in _numbers_of(m):
            had.setdefault(h["tin"], []).append(
                {**h, "kept": h["tin"] in kept})
    changed = _unfollow(conn, raw_key, into, left)
    _check_numbers(conn, raw_key, had, ask if ask is not None else [])
    return changed


def _unfollow(conn, raw_key: str, into: str, left=None) -> int:
    """The undo of follow_merchant_rename for one raw string whose rename
    to `into` was just reversed. What the mark it left holds for that
    string's payee goes with it, once no other string of that payee still
    files there (an undo runs one string at a time): home, as the mark it
    was, or onto the payee the string is back with, when that one is itself
    a merge still standing. What stays is what it was without it. Names
    follow merchants: a plain rename's mark simply takes the restored name.
    `left` is the merchant the string was taken back from: what was said
    about that payee itself goes along when this was his last string there,
    so no mark is left on a merchant nothing is filed under. Returns marks
    changed."""
    from .bills import _merchant_of_raw
    from .compat import jsonb
    back = _merchant_of_raw(conn, raw_key)
    if back is None:
        return 0
    bid, bname = back

    def home(p):
        return (not crowded and _is_home(p, bid, bname)
                and not _name_taken_again(conn, p))

    def own_strings(m, parts):
        """The strings filed with the mark's merchant that no payee merged
        into it brought: what the mark itself was made for."""
        return {r["raw"] for r in conn.execute(
            "SELECT raw_merchant AS raw FROM merchant_canonical "
            "WHERE merchant_id::text = %s", (m["mid"],)).fetchall()
            } - {r for p in parts for r in p["raws"]}

    # On its way further back a string can pass through a name another payee
    # has by now: what it brings then stays beside that payee, not as his.
    crowded = bool(own_strings({"mid": bid}, []) - {raw_key}) and conn.execute(
        "SELECT 1 FROM merchant_renames WHERE raw_merchant = %s LIMIT 1",
        (raw_key,)).fetchone() is not None
    # the marks that were its new payee's own word before it came
    theirs = {m["id"] for m in conn.execute(
        f"SELECT {_MARK_COLS} FROM vendor_1099 "
        "WHERE merchant_id::text = %s", (bid,)).fetchall()
        if _parts(m)[0] is not None}
    changed = 0
    marks = conn.execute(
        f"SELECT {_MARK_COLS} FROM vendor_1099 "
        "WHERE merged_from @> %s OR merchant_id::text = ANY(%s) "
        "ORDER BY created_at, id FOR UPDATE",
        (jsonb([{"raws": [raw_key]}]),
         [bid, *([str(left)] if left else [])])).fetchall()
    older = {m["id"] for m in marks if _is_older(m)}
    changed += _undo_older(conn, [m for m in marks if m["id"] in older],
                           raw_key, back)
    for m in marks:
        # read again: an older mark may have come to it
        m = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                         "WHERE id = %s", (m["id"],)).fetchone()
        if m is None or m["id"] in older:
            continue
        if not _knows(m):
            if m["mid"] == bid:
                changed += m["merchant"] != bname
                _label_mark(conn, m, bname)
            continue
        own, parts = _parts(m)
        if m["mid"] != bid and own is not None \
                and not any(raw_key in p["raws"] for p in parts):
            # one of the payee's own strings: with the last of them gone,
            # so is he, and nothing is filed here that the mark was made for
            if not own_strings(m, parts):
                said = {k: v for k, v in own.items() if k != "spoken"}
                _store_mark(conn, m["id"], None, parts)
                _give_mark(conn, m["entity_id"], back, [
                    _part(m["merchant"], m["mid"], [raw_key], said) if crowded
                    else _part(bname, bid, [raw_key], said)], home,
                    apart=True)
                changed += 2
            continue
        if m["mid"] == bid:
            # read again: a mark this string brought along may be in it
            m = conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                             "WHERE id = %s", (m["id"],)).fetchone()
            own, parts = _parts(m)
            # the merchant itself was renamed back: its mark takes the name,
            # and one made for that name is its own again
            changed += m["merchant"] != bname
            _label_mark(conn, m, bname)
            if any(home(p) for p in parts):
                _store_mark(conn, m["id"], *_add_parts(
                    own, [p for p in parts if not home(p)],
                    [p for p in parts if home(p)], home, apart=True))
            continue
        stay, leave = [], []
        for p in parts:
            if raw_key not in p["raws"]:
                stay.append(p)
                continue
            left = [r for r in p["raws"] if r != raw_key
                    and (_merchant_of_raw(conn, r) or ("",))[0] == m["mid"]]
            if left:
                stay.append({**p, "raws": left})
            else:
                leave.append({**p, "raws": [raw_key]})
        if len(stay) == len(parts) and stay == parts:
            continue
        if leave:
            _store_mark(conn, m["id"], own, stay)
            _give_mark(conn, m["entity_id"], back, leave, home, apart=True)
            changed += 2
        else:
            conn.execute("UPDATE vendor_1099 SET merged_from = %s "
                         "WHERE id = %s",
                         (jsonb([{"own": own}, *stay]), m["id"]))
            changed += 1
    if str(left) == bid:
        return changed
    for m in conn.execute(f"SELECT {_MARK_COLS} FROM vendor_1099 "
                          "WHERE merchant_id::text = %s", (bid,)).fetchall():
        if m["id"] in older or not _knows(m):
            continue
        own, parts = _parts(m)
        others = own_strings(m, parts) - {raw_key}
        if own is None or not others or any(
                raw_key in p["raws"] for p in parts):
            continue
        if m["id"] in theirs:
            # it is back with a payee who took the name meanwhile, and is
            # none of his: his mark is not to wait for it when he leaves
            guests = {raw_key}
        else:
            # the mark came with it, to a name other strings still pass
            # through on their own way back: they are none of its payee's
            guests = {r["raw"] for r in conn.execute(
                "SELECT DISTINCT raw_merchant AS raw FROM merchant_renames "
                "WHERE raw_merchant = ANY(%s)", (sorted(others),)).fetchall()}
        for g in sorted(guests):
            parts.append(_part(g, None, [g], None, parts))
        if guests:
            _store_mark(conn, m["id"], own, parts)
    return changed
