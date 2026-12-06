"""Whose each charge and deposit is (specs/person-attribution.md).

`shares_for` is the ONE function that decides: for every row, and every
split line of a split row, the people it belongs to as fractions of one,
and the source that decided it. Its steps run in a fixed order and the
first that answers wins; answers are never blended. Nothing is stored:
every reader asks it, so an answer is never stale and a rule's change
reaches all history the moment it is saved.

Money by person is a line's amount times each part's fraction, cut into
cents by largest remainder (`allocate`), so the parts of every line add to
the line to the cent. Every by-person figure reads the same counted rows
as the household figure it divides (`spending_by_person` reads the
Spending tab's own scope), so the people and Shared add up to it.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import re
import uuid
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from . import people as _people
from .compat import jsonb

PARTS_MAX = 10
RULE_KINDS = ("merchant", "category")
# an Amazon account named to a person: a rule keyed by the account's label
# (amazon_orders.account), written by its own door and list, never the
# rules door
AMAZON = "amazon_account"
# what a door may say Shared with, besides null
SHARED = "shared"
# A part of a kept hand edit meaning "this share follows the rules": the
# lower steps decide it when the row is answered. Only the server writes
# it (a machine keeping a person's word, specs/person-attribution.md);
# the doors refuse it as input and the editors never offer it.
RULES = "rules"
BATCH = 500

# the words a source is given on a row ("Sam — account default")
SOURCE_WORDS = {
    "user": "your choice",
    "user_split": "your split",
    "user_lines": "your split by line, kept when its lines were removed",
    "user_partial": "your choice; the rest follows the rules",
    "amazon_account": "Amazon account",
    "card_user": "card user",
    "pay_primary": "the primary earner's pay",
    "pay_spouse": "the spouse's pay",
    "pay_joint": "two people's pay",
    "pay_no": "not one person's job pay, and no rule for its payer",
    "pay_unset_primary": "the primary earner's pay — nobody is set as the "
                         "primary earner",
    "pay_unset_spouse": "the spouse's pay — nobody is set as the spouse",
    "refund": "follows its purchase",
    "refund_link": "follows the charge it pays back",
    "merchant": "merchant rule",
    "category": "category rule",
    "account": "account default",
    "shared": "no rule matched",
}

# beside a charge whose card user nobody has named yet, decided below it
CARD_USER_UNNAMED = "card user not named yet"
# beside a charge on a copy of a linked card whose feed names no cardholder
# (a file, another aggregator) while another copy's does
CARD_USER_UNKNOWN = "card user not known on this copy"
# beside a credit linked to only part of a charge: what it counts as income
# is not the refund, so the rules decide it, not its link
PARTLY_LINKED = "partly linked — the rest follows the rules"
# beside pay answered a person's whose role holds no one on its date
PAY_NO_ONE = {"primary": "the primary earner is no one on this date — "
                         "follows the rules",
              "spouse": "the spouse is no one on this date — follows the "
                        "rules"}
# how far back a refund looks for the purchase it gives back
REFUND_DAYS = 90

_HUNDRED = Decimal(100)
_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Answer:
    """One line's people: parts of (member uuid or None for Shared,
    fraction), the source that decided it and the rule it came from."""
    parts: tuple[tuple[uuid.UUID | None, Decimal], ...]
    source: str
    rule_id: uuid.UUID | None = None
    # for a hand edit that leaves a share to the rules: the edit as the
    # person's word stands (its RULES part included) and its own source,
    # for the words; not part of the answer itself
    own: tuple | None = field(default=None, compare=False)
    own_source: str | None = field(default=None, compare=False)
    # words said beside the answer, never part of it: the charge's card
    # user is not named yet, so a step below decided it
    note: str | None = field(default=None, compare=False)


SHARED_ANSWER = Answer(((None, Decimal(1)),), "shared")


# ---- shares as people write them ----------------------------------------

def parse_shares(conn, raw, *, live: bool = True
                 ) -> tuple[tuple[uuid.UUID | None, Decimal], ...]:
    """A list of {member, pct} as a door or a rule sends it, as parts of
    (member, pct). The pcts are positive, have at most two decimals and
    add to exactly 100 — refused otherwise, never normalised. A member is
    a person's id, or null / "shared" for Shared; each at most once. With
    `live`, an archived person is refused (a stale tab)."""
    if not isinstance(raw, list) or not raw:
        raise _people.PeopleError("people is a list of {member, pct}")
    if len(raw) > PARTS_MAX:
        raise _people.PeopleError(f"a charge is split between at most "
                                  f"{PARTS_MAX} people")
    out: list[tuple[uuid.UUID | None, Decimal]] = []
    seen: set = set()
    for part in raw:
        if not isinstance(part, dict):
            raise _people.PeopleError("people is a list of {member, pct}")
        m = part.get("member")
        if m == RULES:
            raise _people.PeopleError("a share that follows the rules is "
                                      "the app's own; name a person or "
                                      "Shared")
        if m in (None, SHARED):
            member = None
        elif live:
            member = _people.live_person(conn, m)
        else:
            member = _people.parse_id(m)
        pct = part.get("pct")
        if isinstance(pct, bool) or not isinstance(pct, (int, float, str)):
            raise _people.PeopleError("each part has a pct")
        try:
            p = Decimal(str(pct))
        except ArithmeticError:
            raise _people.PeopleError("each part has a pct") from None
        if not p.is_finite() or p <= 0 or p > _HUNDRED or p != p.quantize(_CENT):
            raise _people.PeopleError("each pct is above 0, at most 100, "
                                      "with at most two decimals")
        if member in seen:
            raise _people.PeopleError("each person appears once")
        seen.add(member)
        out.append((member, p.quantize(_CENT)))
    if sum(p for _m, p in out) != _HUNDRED:
        raise _people.PeopleError("the parts must add up to exactly 100 %")
    return tuple(out)


def one_person(conn, raw) -> tuple[tuple[uuid.UUID | None, Decimal], ...]:
    """A single member (an id, or null / "shared") as a whole share."""
    return parse_shares(conn, [{"member": raw, "pct": 100}])


def stored_shares(parts) -> list[dict]:
    """Parts as they are kept in a rule or a hand edit."""
    return [{"member": str(m) if m else None, "pct": float(p)}
            for m, p in parts]


def _as_parts(stored) -> tuple[tuple[uuid.UUID | None, Decimal], ...] | None:
    """A kept list back as parts, or None when it does not read as one (a
    row an older or foreign build wrote): such an edit is passed over."""
    if not isinstance(stored, list) or not stored:
        return None
    out = []
    for part in stored:
        if not isinstance(part, dict):
            return None
        m = part.get("member")
        try:
            member = (RULES if m == RULES else
                      None if m in (None, SHARED) else uuid.UUID(str(m)))
            pct = Decimal(str(part.get("pct")))
        except (ValueError, ArithmeticError, TypeError):
            return None
        if not pct.is_finite() or pct <= 0:
            return None
        out.append((member, pct))
    if sum(p for _m, p in out) != _HUNDRED:
        return None
    return tuple(out)


def _fractions(parts) -> tuple[tuple[uuid.UUID | None, Decimal], ...]:
    return tuple((m, (p / _HUNDRED).quantize(Decimal("0.000001")))
                 for m, p in parts)


def category_key(cat: str | None) -> str:
    """A stored category as a category rule keys it: the reports fold the
    underscore form of a standard key into its spaced form, so a rule for
    one is a rule for both."""
    return " ".join((cat or "").replace("_", " ").split())


# ---- the one decision ----------------------------------------------------

@dataclass
class Ctx:
    """What a request decides rows from, read once per request: the rules
    in force and each account's person — its linked group's, decided once
    from every member's answer (people.group_person). Built by `context`;
    a dry run hands its own rules or account people instead."""
    # (kind, key) -> (rule id, parts); an Amazon account's adds its first
    # day (None: every order)
    rules: dict
    account_person: dict   # account id -> member uuid, None for Shared
    # (account id, card-user token) -> its verdict (people.AccountPerson),
    # across the card's linked group (people.card_user_people)
    card_person: dict = field(default_factory=dict)
    # accounts whose feed cannot say who used the card while another copy
    # of the same card does (people.card_unknown_accounts)
    card_unknown: set = field(default_factory=set)
    # the request's memo of each credit's refund answer (credit id -> the
    # purchase's answer, or None: no one purchase it gives back), filled
    # for the credits a step above the refund step left undecided
    refunds: dict = field(default_factory=dict)
    # credits linked to only part of a charge (the words say so)
    partly_linked: set = field(default_factory=set)
    # whose pay each paycheck deposit was said to be (deposit id ->
    # "primary" | "spouse" | "joint" | "no"; paychecks.deposit_people),
    # read for the years in `pay_years` as rows of them are asked
    pay: dict = field(default_factory=dict)
    pay_years: set = field(default_factory=set)
    # each tax role's dated periods (people.timelines); a dry run of a
    # role change hands the timelines it would leave
    roles: dict | None = None
    # the household's bank accounts (where income lands), read once
    banks: set | None = None
    memo: dict = field(default_factory=dict)


def _rules(conn) -> dict:
    """The rules in force: (kind, key) -> (rule id, parts), and for an
    Amazon account (rule id, parts, first day or None)."""
    out = {}
    for r in conn.execute(
            "SELECT id, kind, key, shares, starts_on FROM person_rules "
            "WHERE enabled AND kind = ANY(%s)",
            (list(RULE_KINDS + (AMAZON,)),)):
        parts = _as_parts(r["shares"])
        if parts:
            out[(r["kind"], r["key"])] = (
                (r["id"], parts, r["starts_on"]) if r["kind"] == AMAZON
                else (r["id"], parts))
    return out


def context(conn, *, rules: dict | None = None,
            defaults: dict | None = None, roles: dict | None = None,
            memo: dict | None = None) -> Ctx:
    """The request's Ctx. `rules`, `defaults` (account id -> its group's
    person) and `roles` (each tax role's periods) stand in for the stored
    ones: a dry run of a change, or the answer as it was before one."""
    if defaults is None:
        defaults = {a: v.member
                    for a, v in _people.group_person(conn).items()}
    return Ctx(rules=_rules(conn) if rules is None else rules,
               account_person=defaults,
               card_person=_people.card_user_people(conn),
               card_unknown=_people.card_unknown_accounts(conn),
               roles=roles, memo={} if memo is None else memo)


# Each step: (ctx, row, line) -> Answer or None. The order IS the
# precedence, most specific first (the spec's list); a later source is
# added by giving its step a body, never by moving another.

def _step_hand_edit(ctx, row, line):
    own = _as_parts(line.get("people")) if line else None
    parts = own or _as_parts(row["people_override"])
    if not parts:
        return None
    kept = (not own and isinstance(row["people_override"], list)
            and any(isinstance(p, dict) and p.get("kept_from_lines")
                    for p in row["people_override"]))
    return Answer(_fractions(parts),
                  "user_lines" if kept else
                  "user_split" if len(parts) > 1 else "user")


def _load_pay(conn, ctx, rows) -> None:
    """Read whose pay the deposits among `rows` are, for the years not
    read yet: only a credit into a bank account can be a paycheck, so a
    page of charges and card refunds reads nothing."""
    credits = [r for r in rows if (r["amount"] or 0) < 0 and r["date"]]
    if not credits:
        return
    if ctx.banks is None:
        from . import reporting
        ctx.banks = set(reporting._bank_account_ids(conn))
    years = {r["date"].year for r in credits
             if r["account_id"] in ctx.banks} - ctx.pay_years
    if not years:
        return
    from . import paychecks
    ctx.pay.update(paychecks.deposit_people(
        conn, years, _people._today(conn), memo=ctx.memo))
    ctx.pay_years |= years
    if ctx.roles is None:
        ctx.roles = _people.timelines(conn)


def _step_pay_answer(ctx, row, line):
    # a paycheck the household answered: the person holding that role on
    # the deposit's date; two people's pay is Shared; pay that is not one
    # person's job pay follows its payer's rule alone, else Shared
    said = ctx.pay.get(row["id"])
    if said is None:
        return None
    if said == "joint":
        return Answer(SHARED_ANSWER.parts, "pay_joint")
    if said == "no":
        return (_step_merchant_rule(ctx, row, line)
                or Answer(SHARED_ANSWER.parts, "pay_no"))
    held, member = _people.period_on((ctx.roles or {}).get(said, ()),
                                     row["date"])
    if member is not None:
        return Answer(((uuid.UUID(member), Decimal(1)),), f"pay_{said}")
    if held:
        return None      # a stored "no one" period: the rules below decide
    return Answer(SHARED_ANSWER.parts, f"pay_unset_{said}")


def _step_bill_tag(ctx, row, line):
    return None          # the tag of the bill the charge matched: not read


def _step_amazon_account(ctx, row, line):
    # the Amazon account the matched order came from, once a person has
    # named it (a person, or Shared on purpose): the whole charge, every
    # line of a store receipt's split included. An answer named from a
    # day holds for the orders dated on or after it; an earlier order (or
    # one with no date) is decided as if the account were not named
    acct = row.get("amazon_account")
    hit = ctx.rules.get((AMAZON, acct)) if acct else None
    if not hit:
        return None
    starts = hit[2] if len(hit) > 2 else None
    if starts is not None:
        day = row.get("amazon_date")
        if day is None or day < starts:
            return None
    return Answer(_fractions(hit[1]), AMAZON, hit[0])


def _card_verdict(ctx, row):
    # a token with no card_users row (one a restore left out) is no card
    # user the list shows, so nothing asks for it
    token = row.get("card_user")
    if not token:
        return None
    return ctx.card_person.get((row["account_id"], token))


def _step_card_user(ctx, row, line):
    # the cardholder the bank says made the charge, once a person has
    # named them for this card (a person, or Shared on purpose)
    v = _card_verdict(ctx, row)
    if v is None or v.state == "unanswered":
        return None
    return Answer(((v.member, Decimal(1)),), "card_user")


def _step_refund(ctx, row, line):
    # a credit: the charge it is linked to, else the one purchase it gives
    # back (`_find_refunds`, read before the rows are decided)
    if (row["amount"] or 0) >= 0:
        return None
    return ctx.refunds.get(row["id"])


def _step_envelope_tag(ctx, row, line):
    return None          # the tag of the envelope the charge drew on: not read


def _step_merchant_rule(ctx, row, line):
    if not row["merchant_id"]:
        return None
    hit = ctx.rules.get(("merchant", str(row["merchant_id"])))
    return Answer(_fractions(hit[1]), "merchant", hit[0]) if hit else None


def _step_category_rule(ctx, row, line):
    cat = category_key((line or {}).get("category") or row["category"])
    hit = ctx.rules.get(("category", cat)) if cat else None
    return Answer(_fractions(hit[1]), "category", hit[0]) if hit else None


def _step_account_default(ctx, row, line):
    m = ctx.account_person.get(row["account_id"])
    return Answer(((m, Decimal(1)),), "account") if m else None


STEPS = (_step_hand_edit, _step_pay_answer, _step_bill_tag,
         _step_amazon_account,
         _step_card_user, _step_refund, _step_envelope_tag,
         _step_merchant_rule, _step_category_rule, _step_account_default)
_PAY_STEP = STEPS.index(_step_pay_answer)
_CARD_STEP = STEPS.index(_step_card_user)
_REFUND_STEP = STEPS.index(_step_refund)


def _decide(ctx, row, line) -> Answer:
    got, by = _decide_steps(ctx, row, line)
    # only where the card user would have decided — a step below it did —
    # is it said that the card user is unknown: not named yet, or not
    # known on this copy of a linked card
    if by > _CARD_STEP:
        v = _card_verdict(ctx, row)
        note = (CARD_USER_UNNAMED if v is not None and v.state == "unanswered"
                else CARD_USER_UNKNOWN if not row.get("card_user")
                and row.get("account_id") in ctx.card_unknown else None)
        if note:
            got = dataclasses.replace(got, note=note)
    # a credit linked to part of a charge: its purchase or the rules
    # decided it, never the link
    if by >= _REFUND_STEP and row["id"] in ctx.partly_linked:
        got = dataclasses.replace(got, note="; ".join(
            n for n in (got.note, PARTLY_LINKED) if n))
    # pay answered a person's whose role someone set to no one from a
    # date: a step below the pay answer decided it, and the words say why
    if by > _PAY_STEP and ctx.pay.get(row["id"]) in PAY_NO_ONE:
        got = dataclasses.replace(got, note="; ".join(
            n for n in (got.note, PAY_NO_ONE[ctx.pay[row["id"]]]) if n))
    return got


def _decide_steps(ctx, row, line) -> tuple[Answer, int]:
    """The answer and the index of the step that decided it (past the last
    step for Shared by default; for a hand edit leaving a share to the
    rules, the step that decided that share)."""
    for i, step in enumerate(STEPS):
        got = step(ctx, row, line)
        if got is None:
            continue
        if any(m == RULES for m, _f in got.parts):
            # the edit leaves a share to the rules: the steps below it
            # decide that share, as they would the whole row
            for j in range(i + 1, len(STEPS)):
                rest = STEPS[j](ctx, row, line)
                if rest is not None:
                    return _combine(got, rest), j
            return _combine(got, SHARED_ANSWER), len(STEPS)
        return got, i
    return SHARED_ANSWER, len(STEPS)


_UNIT = Decimal("0.000001")


def _combine(edit: Answer, rest: Answer) -> Answer:
    """A hand edit's fixed parts with its rules share given to `rest`'s
    people, as one answer whose fractions add to exactly one."""
    share = sum(f for m, f in edit.parts if m == RULES)
    total: dict = {}
    for m, f in edit.parts:
        if m != RULES:
            total[m] = total.get(m, Decimal(0)) + f
    for m, f in rest.parts:
        total[m] = total.get(m, Decimal(0)) + share * f
    parts = [(m, f.quantize(_UNIT)) for m, f in total.items()
             if f.quantize(_UNIT) > 0]
    gap = Decimal(1) - sum(f for _m, f in parts)
    if gap and parts:
        big = max(range(len(parts)), key=lambda k: parts[k][1])
        parts[big] = (parts[big][0], parts[big][1] + gap)
    return Answer(tuple(parts), "user_partial", rest.rule_id,
                  own=edit.parts, own_source=edit.source)


# the order matched to a charge names its Amazon account (one order per
# charge, amazon_matches' key); aliases prefixed pa_ so a page's t-only
# WHERE cannot clash
_ROW_SQL = ("SELECT t.id, t.account_id, t.merchant_id, t.amount, t.date, "
            "t.people_override, t.card_user, "
            "COALESCE(t.category_override, t.category_primary) AS category, "
            "pa_o.account AS amazon_account, pa_o.date AS amazon_date "
            "FROM transactions t "
            "LEFT JOIN amazon_matches pa_m ON pa_m.transaction_id = t.id "
            "LEFT JOIN amazon_orders pa_o ON pa_o.dedup_key = pa_m.dedup_key "
            "WHERE ")


def _blend(weighted, source: str) -> Answer | None:
    """[(weight, Answer)] as one answer whose fractions add to exactly
    one: each answer's parts weighted by its weight (equal weights when
    none weighs). The one place answers are combined by amount: a refund
    of several charges, or of a charge split into lines."""
    weighted = [(abs(Decimal(str(w or 0))), a) for w, a in weighted]
    if not weighted:
        return None
    whole = sum(w for w, _a in weighted)
    if not whole:
        weighted = [(Decimal(1), a) for _w, a in weighted]
        whole = Decimal(len(weighted))
    total: dict = {}
    for w, a in weighted:
        for m, f in a.parts:
            total[m] = total.get(m, Decimal(0)) + w * f / whole
    parts = [(m, f.quantize(_UNIT)) for m, f in total.items()
             if f.quantize(_UNIT) > 0]
    gap = Decimal(1) - sum(f for _m, f in parts)
    if gap and parts:
        big = max(range(len(parts)), key=lambda k: parts[k][1])
        parts[big] = (parts[big][0], parts[big][1] + gap)
    return Answer(tuple(parts), source) if parts else None


def _reaches_refund(ctx, row, lines) -> bool:
    """Whether the refund step would be asked for this credit: a line (or
    the whole row) that no step above it decides, or a hand edit leaving
    a share to the rules."""
    for line in lines or [None]:
        for step in STEPS[:_REFUND_STEP]:
            got = step(ctx, row, line)
            if got is not None:
                if any(m == RULES for m, _f in got.parts):
                    return True
                break
        else:
            return True
    return False


# A credit's links to the charges it pays back, and the purchases it may
# give back: one read each, for the credits still undecided at the refund
# step. The purchase lookup reads index transactions_merchant_account_amount
# (tenant, merchant, account, amount, date), and LIMIT 2 is enough to say
# "exactly one". The credit's negated amount and its window's first day are
# worked out first (a MATERIALIZED step): under row-level security a
# condition holding an operator Postgres does not mark leakproof (the
# unary minus, date arithmetic) cannot be an index condition, and the
# planner then reads every row of a busy store through the merchant-only
# index instead.
_LINKS_SQL = (
    "SELECT r.reimburse_id AS credit, r.expense_id, r.partial, r.amount, "
    "e.amount AS expense_amount FROM reimbursements r "
    "JOIN transactions e ON e.id = r.expense_id AND e.removed = 0 "
    "WHERE r.reimburse_id = ANY(%s)")
_PURCHASE_SQL = (
    "WITH c AS MATERIALIZED (SELECT t.id, t.tenant_id, t.merchant_id, "
    "t.account_id, -t.amount AS back, t.date - %s AS since, t.date "
    "FROM transactions t WHERE t.id = ANY(%s) AND t.merchant_id IS NOT NULL "
    "AND t.amount < 0) "
    "SELECT c.id AS credit, array_agg(p.id) AS hits FROM c "
    "CROSS JOIN LATERAL (SELECT p.id FROM transactions p "
    "WHERE p.tenant_id = c.tenant_id AND p.merchant_id = c.merchant_id "
    "AND p.account_id = c.account_id AND p.amount = c.back "
    "AND p.date >= c.since AND p.date <= c.date AND p.removed = 0 "
    "AND p.id <> c.id LIMIT 2) p GROUP BY c.id")
# A linked card is one card (people.group_person): a credit whose own copy
# holds no such purchase looks on the group's other copies. Only then — a
# purchase mirrored on both copies is found once, on the credit's own.
_GROUP_PURCHASE_SQL = (
    "WITH c AS MATERIALIZED (SELECT t.id, t.tenant_id, t.merchant_id, "
    "-t.amount AS back, t.date - %s AS since, t.date, "
    "ARRAY(SELECT m.account_id FROM account_links l JOIN account_links m "
    "ON m.group_id = l.group_id WHERE l.account_id = t.account_id "
    "AND m.account_id <> t.account_id) AS others "
    "FROM transactions t WHERE t.id = ANY(%s) AND t.merchant_id IS NOT NULL "
    "AND t.amount < 0) "
    "SELECT c.id AS credit, array_agg(p.id) AS hits FROM c "
    "CROSS JOIN LATERAL (SELECT p.id FROM transactions p "
    "WHERE p.tenant_id = c.tenant_id AND p.merchant_id = c.merchant_id "
    "AND p.account_id = ANY(c.others) AND p.amount = c.back "
    "AND p.date >= c.since AND p.date <= c.date AND p.removed = 0 "
    "LIMIT 2) p WHERE cardinality(c.others) > 0 GROUP BY c.id")
# The credits that may follow one of `ids` (a charge whose person a change
# moves): those linked to it as a reimbursement, and those at its merchant
# for its amount up to REFUND_DAYS after it, on any account (a superset;
# `moved` keeps only the ones that change).
_FOLLOWERS_SQL = (
    "WITH p AS MATERIALIZED (SELECT t.id, t.tenant_id, t.merchant_id, "
    "-t.amount AS back, t.date, t.date + %s AS until FROM transactions t "
    "WHERE t.id = ANY(%s) AND t.amount > 0 AND t.merchant_id IS NOT NULL) "
    "SELECT c.id FROM p JOIN transactions c ON c.tenant_id = p.tenant_id "
    "AND c.merchant_id = p.merchant_id AND c.amount = p.back "
    "AND c.date >= p.date AND c.date <= p.until AND c.removed = 0 "
    "UNION SELECT r.reimburse_id FROM reimbursements r "
    "JOIN transactions c ON c.id = r.reimburse_id AND c.removed = 0 "
    "WHERE r.expense_id = ANY(%s)")


def with_followers(conn, ids) -> list[str]:
    """`ids` and every credit that may take its person from one of them
    (a refund of it): what a dry run counts, so a refund that follows a
    moved purchase is counted as moved too."""
    ids = list(dict.fromkeys(str(i) for i in ids))
    if not ids:
        return ids
    more = [r["id"] for r in conn.execute(_FOLLOWERS_SQL,
                                          (REFUND_DAYS, ids, ids))]
    return list(dict.fromkeys(ids + more))


def _find_refunds(conn, ctx, credit_ids) -> None:
    """Fill the request's memo (`ctx.refunds`) for credits not in it yet:
    the charges a credit is linked to — only when none of its links is
    partial — weighted by link amount; else the ONE purchase on the same
    account, at the same merchant, for the same amount, dated up to
    REFUND_DAYS before it; else None, and the steps below decide. A
    purchase's (or a linked charge's) answer is decided with no refund
    step (depth one), its split lines weighted by amount."""
    todo = [c for c in dict.fromkeys(credit_ids) if c not in ctx.refunds]
    if not todo:
        return
    for c in todo:
        ctx.refunds[c] = None
    links: dict[str, list] = {}
    for r in conn.execute(_LINKS_SQL, (todo,)):
        links.setdefault(r["credit"], []).append(r)
    wanted: dict[str, tuple] = {}     # credit -> (source, [(weight, id)])
    look = []
    for c in todo:
        ls = links.get(c)
        if ls and not any(r["partial"] for r in ls):
            wanted[c] = ("refund_link", [
                (r["amount"] if r["amount"] is not None
                 else r["expense_amount"], r["expense_id"]) for r in ls])
            continue
        if ls:
            ctx.partly_linked.add(c)
        look.append(c)
    if look:
        seen = set()
        for r in conn.execute(_PURCHASE_SQL, (REFUND_DAYS, look)):
            seen.add(r["credit"])
            if len(r["hits"]) == 1:
                wanted[r["credit"]] = ("refund", [(1, r["hits"][0])])
        # none on its own copy: the linked card's other copies
        rest = [c for c in look if c not in seen]
        if rest:
            for r in conn.execute(_GROUP_PURCHASE_SQL, (REFUND_DAYS, rest)):
                if len(r["hits"]) == 1:
                    wanted[r["credit"]] = ("refund", [(1, r["hits"][0])])
    ids = sorted({t for _s, ws in wanted.values() for _w, t in ws})
    if not ids:
        return
    inner = dataclasses.replace(ctx, refunds={}, partly_linked=set())
    got = _shares(conn, conn.execute(_ROW_SQL + "t.id = ANY(%s)",
                                     (ids,)).fetchall(), inner, refunds=False)
    per_charge: dict[str, list] = {}
    for (t, _line), (a, amt) in got.items():
        per_charge.setdefault(t, []).append((amt, a))
    whole = {t: (_blend(ws, "refund") if len(ws) > 1 else ws[0][1])
             for t, ws in per_charge.items()}
    for c, (source, ws) in wanted.items():
        hit = [(w, whole[t]) for w, t in ws if whole.get(t) is not None]
        a = _blend(hit, source) if hit else None
        ctx.refunds[c] = a


def _shares(conn, rows, ctx, *, refunds: bool = True,
            scope: tuple[str, tuple] | None = None) -> dict:
    """{(txn id, line): (Answer, line amount or None)} for `rows`. With
    `refunds`, the credits still undecided at the refund step are looked
    up first (one read of links, one of purchases), never the others.
    `scope`, the (WHERE, params) `rows` were read by, reads their split
    lines by that same scope instead of by an array of every id."""
    lines: dict[str, list] = {}
    if scope is not None:
        split_rows = conn.execute(
            "SELECT s.txn_id, s.line, s.category, s.people, s.source, "
            "s.amount FROM transaction_splits s JOIN transactions t "
            "ON t.tenant_id = s.tenant_id AND t.id = s.txn_id "
            f"WHERE {scope[0]} ORDER BY s.txn_id, s.line", tuple(scope[1]))
    else:
        split_rows = conn.execute(
            "SELECT txn_id, line, category, people, source, amount "
            "FROM transaction_splits WHERE txn_id = ANY(%s) "
            "ORDER BY txn_id, line", ([r["id"] for r in rows],))
    for sp in split_rows:
        lines.setdefault(sp["txn_id"], []).append(sp)
    _load_pay(conn, ctx, rows)
    if refunds:
        _find_refunds(conn, ctx, [
            r["id"] for r in rows
            if (r["amount"] or 0) < 0 and r["id"] not in ctx.refunds
            and _reaches_refund(ctx, r, lines.get(r["id"]))])
    out: dict = {}
    for row in rows:
        split = lines.get(row["id"])
        if split:
            for sp in split:
                out[(row["id"], sp["line"])] = (_decide(ctx, row, sp),
                                                sp["amount"])
        else:
            out[(row["id"], 0)] = (_decide(ctx, row, None), None)
    return out


def shares_for(conn, ids=None, *, where: str | None = None,
               params: tuple = (), ctx: Ctx | None = None,
               rules: dict | None = None, defaults: dict | None = None,
               roles: dict | None = None
               ) -> dict[tuple[str, int], Answer]:
    """For each row, its Answer per line: line 0 for an unsplit row, else
    each split line's own. The rows are `ids`, or the page's own `where`
    (a fragment over `transactions t` alone, positional `%s` with
    `params`). Decided from stored inputs only, by one read of the rows
    and one of their split lines; `ctx` is the request's (`context`),
    else one is read here — `rules` and `defaults` then stand in for the
    stored ones (a dry run)."""
    if where is None:
        id_list = list(dict.fromkeys(str(i) for i in ids or ()))
        if not id_list:
            return {}
        rows = conn.execute(_ROW_SQL + "t.id = ANY(%s)",
                            (id_list,)).fetchall()
    else:
        rows = conn.execute(_ROW_SQL + where, tuple(params)).fetchall()
        id_list = [r["id"] for r in rows]
        if not id_list:
            return {}
    if ctx is None:
        ctx = context(conn, rules=rules, defaults=defaults, roles=roles)
    scope = None if where is None else (where, tuple(params))
    return {k: a for k, (a, _amt) in _shares(conn, rows, ctx,
                                             scope=scope).items()}


# ---- what counts as a move ----------------------------------------------

def _by_txn(answers) -> dict[str, tuple]:
    """Each charge's people as a comparable value: its lines' parts, in
    line order. The source and the rule are left out on purpose."""
    out: dict[str, list] = {}
    for (tid, line), a in sorted(answers.items()):
        out.setdefault(tid, []).append((line, a.parts))
    return {t: tuple(v) for t, v in out.items()}


def moved(before, after) -> set[str]:
    """The charges whose people or shares differ between two sets of
    answers ({(txn id, line): Answer}). A change of source alone (a rule
    now gives what the default gave) is not a move. The ONE definition
    every "N moved" count uses (a door's dry run, a merge's note)."""
    b, a = _by_txn(before), _by_txn(after)
    return {t for t in a if b.get(t) != a[t]}


def count_moved(conn, ids, *, before: dict, after: dict) -> int:
    """How many of `ids` change person between two readings, each given
    as `context`'s keywords (the rules, account people or role periods
    that stand in for the stored ones). The rows are decided BATCH at a
    time, and both readings are built once for all of them over one
    memo: whose pay a deposit is comes from the whole paycheck history,
    which is read once per count, never once per chunk."""
    ids = list(ids)
    if not ids:
        return 0
    memo: dict = {}
    was = context(conn, memo=memo, **before)
    now = context(conn, memo=memo, **after)
    n = 0
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        n += len(moved(shares_for(conn, chunk, ctx=was),
                       shares_for(conn, chunk, ctx=now)))
    return n


# ---- money by person -----------------------------------------------------

def allocate(cents: int, fractions) -> list[int]:
    """`cents` cut into one whole number of cents per fraction, adding to
    `cents` exactly: each part's floor, then the cents left over one each
    to the largest remainders (the earlier part on a tie)."""
    sign = -1 if cents < 0 else 1
    total = abs(cents)
    exact = [Decimal(total) * Decimal(f) for f in fractions]
    base = [int(e.to_integral_value(rounding=ROUND_FLOOR)) for e in exact]
    left = total - sum(base)
    order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - base[i]), i))
    for i in order[:max(left, 0)]:
        base[i] += 1
    return [sign * b for b in base]


def answers_for_lines(conn, keys, *, ctx: Ctx | None = None
                      ) -> dict[tuple[str, int], Answer]:
    """The answer of each (txn id, line), decided now. Never writes."""
    ids = list(dict.fromkeys(k[0] for k in keys))
    out: dict[tuple[str, int], Answer] = {}
    if not ids:
        return out
    ctx = ctx or context(conn)
    for i in range(0, len(ids), 5000):
        out.update(shares_for(conn, ids[i:i + 5000], ctx=ctx))
    return out


# the words beside a figure no counted charge carries (`Cut.unplaced`)
UNPLACED_WORDS = "not placed — no counted charge carries it"


@dataclass
class Cut:
    """Printed figures cut between the people: {figure: {member uuid or
    None for Shared: cents}}, and the figures that went wholly to Shared
    because no counted row carries them (`unplaced`)."""
    per_group: dict
    unplaced: set = field(default_factory=set)

    def totals(self) -> dict:
        """Each person's cents over every figure: the sum of their cuts,
        so a person's total is the sum of their printed parts."""
        out: dict = {}
        for per in self.per_group.values():
            for m, c in per.items():
                out[m] = out.get(m, 0) + c
        return out


def _cents(amount) -> int:
    return int((Decimal(str(amount or 0)) * 100).to_integral_value())


def cut_figures(printed: dict, exact: dict) -> Cut:
    """Each printed figure ({figure: amount}) cut between the people by
    largest remainder of their exact shares (`exact`, {figure: {member:
    Decimal}}), so the people and Shared add up to it to the cent. A zero
    figure is $0 for each person present; a non-zero figure whose rows
    weigh nothing goes wholly to Shared, marked unplaced — never an even
    split."""
    cut = Cut({})
    for g in list(printed) + [g for g in exact if g not in printed]:
        target = _cents(printed.get(g, 0))
        per = exact.get(g) or {}
        whole = sum(per.values(), Decimal(0))
        if target == 0:
            cut.per_group[g] = {m: 0 for m in per}
        elif not per or whole == 0:
            cut.per_group[g] = {None: target}
            cut.unplaced.add(g)
        else:
            members = list(per)
            cut.per_group[g] = dict(zip(members, allocate(
                target, [per[m] / whole for m in members])))
    return cut


def by_person_cut(conn, where: str, params: tuple, *,
                  amount_sql: str | None = None,
                  printed: dict | None = None, group: str | None = None,
                  joins: str = "", ctx: Ctx | None = None) -> Cut:
    """A page's printed figures over a scope (a WHERE fragment over
    `transactions t`, the page's own) cut by person. Each line's exact
    amount (`amount_sql`, the Spending tab's reimbursement-netted part by
    default) is shared by its answer's fractions; then each figure the
    page PRINTS — `printed`, {group value: amount}, with `group` the SQL
    that puts a line in one of them (a category on the Spending tab, a
    year or a month on the yearly and monthly tables) — is cut by
    `cut_figures`. The default is the Spending tab's: its categories, read
    by its own query. `joins` adds the joins `group` reads (the display
    name of a store reads the merchant tables). With `printed` left as
    an empty dict, each group's printed figure is its rows' sum to the
    cent, as a page summing the same rows prints it."""
    from . import reporting as R
    if printed is None:
        printed = R._spend_cats(conn, where, params)
        group = R.PART_CAT
    amount_sql = amount_sql or R.PART_NET_JOINED
    rows = conn.execute(
        f"SELECT t.id, COALESCE(sp.line, 0) AS line, {group} AS g, "
        f"({amount_sql})::numeric AS amt "
        f"FROM transactions t {R.REIMB_PARTIAL_JOIN} {R.SPLIT_JOIN} {joins} "
        f"WHERE {where}", params).fetchall()
    if not printed:
        sums: dict = {}
        for r in rows:
            sums[r["g"]] = sums.get(r["g"], Decimal(0)) + Decimal(
                r["amt"] or 0)
        printed = {g: v.quantize(_CENT) for g, v in sums.items()}
    # decided over the same scope in one read of its rows, never by an
    # array of every id the scope holds
    answers = (shares_for(conn, where=where, params=params, ctx=ctx)
               if rows else {})
    exact: dict = {}
    for r in rows:
        a = answers.get((r["id"], r["line"])) or answers.get(
            (r["id"], 0)) or SHARED_ANSWER
        per = exact.setdefault(r["g"], {})
        for m, f in a.parts:
            per[m] = per.get(m, Decimal(0)) + Decimal(r["amt"] or 0) * f
    return cut_figures(printed, exact)


def by_person(conn, where: str, params: tuple, *,
              printed: dict | None = None, group: str | None = None,
              per_group: bool = False) -> dict:
    """`by_person_cut` as {member: cents} over every figure, or with
    `per_group` {group value: {member: cents}}."""
    cut = by_person_cut(conn, where, params, printed=printed, group=group)
    return cut.per_group if per_group else cut.totals()


def by_person_rows(conn, figures: dict, *, ctx: Ctx | None = None) -> Cut:
    """Figures a page computed from rows of its own (`figures`: {figure:
    (printed amount, rows)}), cut by person over exactly those rows. A
    row is a dict with `txn_id` (or `overflow_of`, the purchase a slice
    was carved from), `split_line` and `amount`; its weight is its amount.
    A row standing for a whole split charge (no `split_line`) takes its
    lines' answers weighted by their amounts. Decided in one call for
    every figure of the page."""
    keyed = []
    for g, (_amt, rows) in figures.items():
        for r in rows:
            tid = r.get("txn_id") or r.get("overflow_of")
            if tid:
                keyed.append((g, str(tid), r.get("split_line"),
                              Decimal(str(r.get("amount") or 0))))
    answers = answers_for_lines(conn, [(t, ln or 0) for _g, t, ln, _a
                                       in keyed], ctx=ctx)
    whole_split = sorted({t for _g, t, ln, _a in keyed
                          if ln is None and (t, 0) not in answers})
    line_amounts: dict[str, list] = {}
    if whole_split:
        for sp in conn.execute(
                "SELECT txn_id, line, amount FROM transaction_splits "
                "WHERE txn_id = ANY(%s) ORDER BY txn_id, line",
                (whole_split,)):
            line_amounts.setdefault(sp["txn_id"], []).append(
                (sp["line"], Decimal(str(sp["amount"] or 0))))
    exact: dict = {}
    for g, tid, ln, amt in keyed:
        per = exact.setdefault(g, {})
        a = answers.get((tid, ln or 0))
        if a is not None:
            parts = [(m, amt * f) for m, f in a.parts]
        else:
            lines = line_amounts.get(tid) or []
            whole = sum((x for _l, x in lines), Decimal(0))
            parts = []
            for line, x in lines:
                la = answers.get((tid, line)) or SHARED_ANSWER
                w = x / whole if whole else Decimal(1) / len(lines)
                parts += [(m, amt * w * f) for m, f in la.parts]
            if not lines:
                parts = [(None, amt)]
        for m, v in parts:
            per[m] = per.get(m, Decimal(0)) + v
    return cut_figures({g: amt for g, (amt, _rows) in figures.items()},
                       exact)


def listing(conn, cut: Cut, order: list) -> list[dict]:
    """The people a by-person reply lists, each with its cents for every
    figure in `order`: every active person in the household's order, an
    archived person only where a figure names them, and Shared last.
    `unplaced` is set on Shared when a figure went to it unplaced, and
    `note` then says so."""
    present = {m for per in cut.per_group.values() for m, c in per.items()
               if c}
    out = []
    for r in conn.execute(
            "SELECT id, name, colour, archived_at FROM household_members "
            "ORDER BY sort, lower(name), id"):
        if r["archived_at"] is not None and r["id"] not in present:
            continue
        out.append({"member": r["id"], "name": r["name"],
                    "colour": r["colour"]})
    out.append({"member": None, "name": "Shared", "colour": None})
    for p in out:
        p["cents"] = [cut.per_group.get(g, {}).get(p["member"], 0)
                      for g in order]
        hit = p["member"] is None and any(g in cut.unplaced for g in order)
        p["unplaced"] = hit
        p["note"] = UNPLACED_WORDS if hit else None
        p["member"] = str(p["member"]) if p["member"] else None
    return out


def spending_by_person(conn, today: dt.date, range_key: str) -> dict:
    """The Spending tab's window (reporting.spending_window) by person, in
    cents: read over the tab's own scope, so the parts add up to the tab's
    total."""
    from . import reporting as R
    _s, _e, where, params, _live = R._spending_window_scope(conn, today,
                                                            range_key)
    return by_person(conn, where, params)


def store_window(today: dt.date) -> tuple[dt.date, dt.date]:
    """The Merchants page's by-person window: the 1st of the month twelve
    months before this one through today — thirteen calendar months, this
    one so far — as [start, end)."""
    y, m = today.year - 1, today.month
    return dt.date(y, m, 1), today + dt.timedelta(days=1)


def store_spend_by_person(conn, today: dt.date) -> dict[str, dict]:
    """Each store's Spending-tab money over `store_window`, cut by person:
    {display name: {member uuid or None for Shared: cents}}. The rows are
    the Spending tab's own (one sign: spending, reimbursements netted, no
    deposits or transfers), grouped by the name the Merchants list shows,
    so each store's people and Shared add up to its 13-month figure to
    the cent. Decided now, from stored inputs only; never writes."""
    from . import merchant_sql
    from . import reporting as R
    a, b = store_window(today)
    where, params = R._spend_scope(conn, a, b)
    cut = by_person_cut(conn, where, params, printed={},
                        group=merchant_sql.DISPLAY_MERCHANT,
                        joins=merchant_sql.MC_JOIN)
    return cut.per_group


# ---- the words a row carries ---------------------------------------------

def _names(conn) -> dict:
    return {r["id"]: (r["name"], r["colour"]) for r in conn.execute(
        "SELECT id, name, colour FROM household_members")}


def _pct_words(f: Decimal) -> str:
    p = (f * _HUNDRED).quantize(_CENT).normalize()
    return f"{p:f}"


def _who(parts, names: dict) -> str:
    """People as words: "Sam", or "60 % Alex, 40 % Sam"."""
    shown = [(names.get(m, ("Shared", None))[0] if m else "Shared", f)
             for m, f in parts]
    if len(shown) == 1:
        return shown[0][0]
    return ", ".join(f"{_pct_words(f)} % {n}" for n, f in shown)


def _answer_json(a: Answer, names: dict) -> dict:
    out = _answer_words(a, names)
    if a.note:
        out["words"] = f"{out['words']}; {a.note}"
    return out


def _answer_words(a: Answer, names: dict) -> dict:
    if a.source == "user_partial" and a.own is not None:
        out = _answer_json(Answer(a.parts, "shared"), names)
        fixed = [(m, f) for m, f in a.own if m != RULES]
        base = {"user_lines": SOURCE_WORDS["user_lines"]}.get(
            a.own_source or "", "your choice" if len(fixed) == 1
            else "your split")
        out["source"] = a.source
        # the fixed parts with their percents: the rest is not theirs
        who = ", ".join(
            f"{_pct_words(f)} % "
            f"{names.get(m, ('Shared', None))[0] if m else 'Shared'}"
            for m, f in fixed)
        out["words"] = f"{who} — {base}; the rest follows the rules"
        return out
    parts = []
    for m, f in a.parts:
        name, colour = names.get(m, ("Shared", None)) if m else ("Shared",
                                                                  None)
        parts.append({"member": str(m) if m else None, "name": name,
                      "colour": colour, "pct": float(f * _HUNDRED)})
    if len(parts) == 1:
        who = parts[0]["name"]
    else:
        who = ", ".join(f"{_pct_words(f)} % {p['name']}"
                        for p, (_m, f) in zip(parts, a.parts))
    return {"parts": parts, "source": a.source,
            "words": f"{who} — {SOURCE_WORDS.get(a.source, a.source)}"}


def row_people(conn, txn_ids, *, ctx: Ctx | None = None
               ) -> dict[str, dict]:
    """The `people` field of each ledger row: the answer of the whole
    charge (parts with names and colours, the source, and the words a
    client prints as they are), and for a split charge each line's own.
    A read made in slices hands every slice the one `ctx` (`context`),
    so what the context reads — the rules, the paycheck history — is
    read once for the whole read."""
    ids = list(dict.fromkeys(str(i) for i in txn_ids))
    if not ids:
        return {}
    keys = []
    split_lines: dict[str, list[int]] = {}
    for r in conn.execute("SELECT txn_id, line FROM transaction_splits "
                          "WHERE txn_id = ANY(%s) ORDER BY txn_id, line",
                          (ids,)):
        split_lines.setdefault(r["txn_id"], []).append(r["line"])
    for t in ids:
        keys += [(t, ln) for ln in split_lines.get(t, [0])]
    answers = answers_for_lines(conn, keys, ctx=ctx)
    names = _names(conn) if any(
        m for a in answers.values() for m, _f in a.parts) else {}
    out = {}
    for t in ids:
        lines = split_lines.get(t)
        if not lines:
            a = answers.get((t, 0))
            if a is not None:
                out[t] = {**_answer_json(a, names), "lines": None}
            continue
        per = [(ln, answers.get((t, ln)) or SHARED_ANSWER) for ln in lines]
        first = per[0][1]
        same = all(a == first for _ln, a in per)
        whole = (_answer_json(first, names) if same else
                 {"parts": [], "source": "lines",
                  "words": "Split lines go to different people"})
        out[t] = {**whole, "lines": [{"line": ln, **_answer_json(a, names)}
                                     for ln, a in per]}
    return out


# the longest range a person filter decides row by row: a month's list
FILTER_DAYS = 31


def filter_sql(conn, person: str, start: dt.date, end: dt.date
               ) -> tuple[str, tuple]:
    """The ledger filter for one person (an id) or Shared over the rows
    dated in [start, end): rows any of whose lines are theirs, as a
    fragment over `transactions t`. Decided now, as every reader is.

    Every row of the range is decided in memory, so the range is one
    month's list at most (FILTER_DAYS; a longer one is refused), and
    below two active people nothing is anyone's: no row matches."""
    if (end - start).days > FILTER_DAYS:
        raise ValueError("a person filter covers one month at most")
    if not _people.shown(conn):
        return "FALSE", ()
    member = None if person == SHARED else _people.parse_id(person)
    hits = sorted({t for (t, _ln), a in shares_for(
        conn, where="t.removed = 0 AND t.date >= %s AND t.date < %s",
        params=(start, end)).items()
        if any(m == member for m, _f in a.parts)})
    return "t.id = ANY(%s)", (hits,)


def _hold_people(conn) -> None:
    """The people lock, for a machine that may move a person's id from one
    place to another (a rule following its merchant, a line's people
    kept on its charge): taken FIRST, before it reads what it will act on,
    and held to the end of the caller's transaction, so a person's
    removal never sees the id between its old place and its new one and
    no edit made meanwhile is overwritten with what was read before it.
    Unbounded: a worker waits. A request door takes it bounded before
    calling (people.lock_for_request), right after the locks above it;
    taking it again here then costs nothing."""
    _people._lock(conn)


# ---- rules follow their merchant and their category ----------------------
# Called from the places every merchant-keyed and category-keyed thing
# follows a fold, a split or a rename (selfemploy.follow_merchant and
# follow_merchant_split, data.rename_category), so a person rule is never
# left on a key nothing carries. The rows themselves moved too, and are
# decided under their new keys the next time they are read.

# A rule a merge set aside carries a note starting "merged into "; any other
# note (a paused rule a split noted) leaves it a rule like any paused one.
NOT_SET_ASIDE = ("(disabled_reason IS NULL OR NOT starts_with("
                 "disabled_reason, 'merged into '))")

# How a merge's note names where a rule's merchant or category went: every
# note a merge writes starts "merged into <name>" and then one of these.
MERGE_NOTE = re.compile(r"^merged into (.+?)(?:, which has its own rule|"
                        r", whose rule is paused too|: its paused rule)")


def _who_reads(shares, names) -> str:
    """Whose a rule says its charges are, in the rules list's words; for
    no rule in force, the words for falling to the other rules."""
    if shares is None:
        return "the other rules"
    parts = _as_parts(shares) or ()
    j = _answer_json(Answer(_fractions(parts), "user"), names)
    return j["words"].rsplit(" — ", 1)[0]


def _move_rule(conn, kind: str, old: str, new: str, into: str,
               ids=()) -> None:
    """Move the rule on `old` to `new` (`into` is how the rules list names
    `new`). A paused rule counts as no rule:

    - `new` holds a rule in force: it stands; the rule on `old` is turned
      off (deleted only when it says exactly the same);
    - `new` holds none in force and `old`'s is in force: `old`'s moves
      onto `new`, and a paused rule it replaces is set aside on `old`,
      turned off with a note;
    - neither in force: `new`'s stays paused, `old`'s is turned off.

    Every rule turned off says where its store went and whose its charges
    (`ids`, read under either key) read now, against before; the Doctor
    names it only when a charge changed person."""
    names = _names(conn)
    rules = _rules(conn)
    held = conn.execute(
        "SELECT id, shares, enabled, disabled_reason FROM person_rules "
        "WHERE kind = %s AND key = %s", (kind, new)).fetchone()
    held_on = held is not None and held["enabled"]
    ids = list(ids)

    def count(chunk_ids, before, after) -> int:
        """How many of `chunk_ids` change person going from the rule
        `before` to the rule `after` in force on both keys (None: none in
        force there)."""
        b, a = dict(rules), dict(rules)
        for d, r in ((b, before), (a, after)):
            d.pop((kind, old), None)
            d.pop((kind, new), None)
            if r is not None:
                d[(kind, old)] = d[(kind, new)] = (r["id"],
                                                   _as_parts(r["shares"]))
        return count_moved(conn, chunk_ids, before={"rules": b},
                           after={"rules": a})

    def survivors_own() -> list:
        """The charges the survivor already held, not among `ids`."""
        if kind == "merchant":
            q = ("SELECT t.id FROM transactions t WHERE t.removed = 0 AND "
                 "t.merchant_id::text = %s AND NOT (t.id = ANY(%s))")
        else:
            q = (f"SELECT DISTINCT t.id FROM transactions t LEFT JOIN "
                 f"transaction_splits sp ON sp.txn_id = t.id WHERE "
                 f"t.removed = 0 AND {_CAT_KEY_SQL} = %s AND NOT "
                 f"(t.id = ANY(%s))")
        return [r["id"] for r in conn.execute(q, (new, ids))]

    def changed(mine, survivor_before, after) -> int:
        """Every charge whose person the merge changes, on both stores:
        the merged store's (under its rule `mine` before) and the
        survivor's own (under `survivor_before`)."""
        return (count(ids, mine, after)
                + count(survivors_own(), survivor_before, after))

    def turn_off(rid, note: str, n: int) -> None:
        conn.execute("UPDATE person_rules SET enabled = false, "
                     "disabled_reason = %s, reason_seen = %s, updated_at = "
                     "now() WHERE id = %s", (note[:300], n == 0, rid))

    def moved_words(n, before, after) -> str:
        return (f"{n} charge{'s' if n != 1 else ''} moved from "
                f"{_who_reads(before['shares'] if before else None, names)}"
                f" to {_who_reads(after['shares'] if after else None, names)}")

    # a rule a merge already set aside stays as the merge left it; a
    # paused one (with or without a note of its own) is a rule that moves
    for r in conn.execute("SELECT id, shares, enabled FROM person_rules WHERE "
                          f"kind = %s AND key = %s AND {NOT_SET_ASIDE}",
                          (kind, old)).fetchall():
        mine = r if r["enabled"] else None
        if held is None:
            conn.execute("UPDATE person_rules SET key = %s, updated_at = "
                         "now() WHERE id = %s", (new, r["id"]))
            held, held_on = r, r["enabled"]
        elif held_on:
            if mine is not None and \
                    _as_parts(held["shares"]) == _as_parts(r["shares"]):
                conn.execute("DELETE FROM person_rules WHERE id = %s",
                             (r["id"],))
                continue
            n = changed(mine, held, held)
            turn_off(r["id"], f"merged into {into}, which has its own rule "
                     f"— {moved_words(n, mine, held)}", n)
        elif mine is not None:
            # the survivor's rule is paused (or set aside by an earlier
            # merge): the rule in force moves there, and the paused one is
            # set aside on the merged store's key, saying so
            n = changed(mine, None, mine)
            park = str(uuid.uuid4())
            conn.execute("UPDATE person_rules SET key = %s WHERE id = %s",
                         (park, r["id"]))
            conn.execute(
                "UPDATE person_rules SET key = %s, enabled = false, "
                "disabled_reason = %s, reason_seen = %s, updated_at = now() "
                "WHERE id = %s",
                (old, (f"merged into {into}: its paused rule, set aside when "
                       f"the merge brought {_who_reads(r['shares'], names)}'s "
                       f"rule there — {n} charge{'s' if n != 1 else ''} now "
                       f"read {_who_reads(r['shares'], names)}")[:300],
                 n == 0, held["id"]))
            conn.execute("UPDATE person_rules SET key = %s, updated_at = "
                         "now() WHERE id = %s", (new, r["id"]))
            held, held_on = r, True
        else:
            n = changed(None, None, None)
            turn_off(r["id"], f"merged into {into}, whose rule is paused too "
                     f"— {moved_words(n, None, None)}", n)


def follow_merchant(conn, old_ids, survivor_id, survivor_name: str,
                    raws=()) -> None:
    """Merchants folded or merged into `survivor_id`: their person rules
    go with them; where the survivor has its own, the survivor's stands
    and the other is turned off saying so. The charges that moved are the
    ones still under an old id (a caller that moves its rules first) or,
    under the survivor, the strings `raws` the move journalled."""
    from .merchant_sql import RAW_KEY
    _hold_people(conn)
    olds = sorted({str(i) for i in old_ids if i} - {str(survivor_id)})
    if not olds or not conn.execute(
            "SELECT 1 FROM person_rules WHERE kind = 'merchant' AND "
            f"key = ANY(%s) AND {NOT_SET_ASIDE} LIMIT 1",
            (olds,)).fetchone():
        return
    ids = [r["id"] for r in conn.execute(
        f"SELECT t.id FROM transactions t WHERE t.removed = 0 AND "
        f"(t.merchant_id::text = ANY(%s) OR (t.merchant_id::text = %s AND "
        f"{RAW_KEY} = ANY(%s)))", (olds, str(survivor_id), list(raws)))]
    for old in olds:
        _move_rule(conn, "merchant", old, str(survivor_id), survivor_name,
                   ids)


def follow_merchant_split(conn, old_id, part_ids, keep_old: bool) -> None:
    """A merchant split into several: its rule is COPIED to each part that
    has none, and goes once the old merchant has nothing left."""
    _hold_people(conn)
    old = str(old_id)
    r = conn.execute("SELECT shares, enabled FROM person_rules WHERE "
                     f"kind = 'merchant' AND key = %s AND {NOT_SET_ASIDE}",
                     (old,)).fetchone()
    if r is None:
        return
    names = _names(conn)
    for pid in sorted({str(p) for p in part_ids} - {old}):
        held = conn.execute(
            "SELECT id, enabled, disabled_reason FROM person_rules WHERE "
            "kind = 'merchant' AND key = %s", (pid,)).fetchone()
        if held is None:
            conn.execute(
                "INSERT INTO person_rules (kind, key, shares, enabled) "
                "VALUES ('merchant', %s, %s, %s)",
                (pid, jsonb(r["shares"]), r["enabled"]))
        elif r["enabled"] and not held["enabled"]:
            # a paused rule is no rule: the part's stays where it is (the
            # old merchant still uses its key), and it says the split
            # brought a rule in force it did not take, for the Doctor
            conn.execute(
                "UPDATE person_rules SET disabled_reason = %s, reason_seen "
                "= false, updated_at = now() WHERE id = %s",
                (("paused, so a split did not bring "
                  f"{_who_reads(r['shares'], names)}'s rule here — switch "
                  "it on or change it")[:300], held["id"]))
    if not keep_old:
        conn.execute("DELETE FROM person_rules WHERE kind = 'merchant' AND "
                     "key = %s", (old,))


# a row's or a line's category as a category rule keys it, in SQL
_CAT_KEY_SQL = ("btrim(regexp_replace(replace(COALESCE(sp.category, "
                "t.category_override, t.category_primary), '_', ' '), "
                "'\\s+', ' ', 'g'))")


def follow_category(conn, old: str, new: str) -> None:
    """A category about to be renamed, or merged into another: its rule
    goes with it (`_move_rule`: a paused rule counts as none). Called
    BEFORE the rename moves the rows, so the charges that carried the old
    category are known."""
    _hold_people(conn)
    o, n = category_key(old), category_key(new)
    if not (o and n and o != n):
        return
    # a rule an earlier merge set aside says where its category went: that
    # category goes on now, so its note names where it lives today
    for r in conn.execute(
            "SELECT id, key, disabled_reason FROM person_rules WHERE kind = "
            "'category' AND starts_with(disabled_reason, %s)",
            ("merged into " + o,)).fetchall():
        hit = MERGE_NOTE.match(r["disabled_reason"])
        if not hit or hit.group(1) != o:
            continue
        if r["key"] == n:
            # its own category is back: no longer set aside, a paused
            # rule the person can switch on
            conn.execute(
                "UPDATE person_rules SET disabled_reason = %s, reason_seen "
                "= false WHERE id = %s",
                (f"paused: {n} came back when {o} was renamed to it — "
                 "switch it on to use it", r["id"]))
        else:
            conn.execute("UPDATE person_rules SET disabled_reason = %s "
                         "WHERE id = %s", ("merged into " + n
                                           + r["disabled_reason"][hit.end(1):],
                                           r["id"]))
    if not conn.execute(
            "SELECT 1 FROM person_rules WHERE kind = 'category' AND key = %s",
            (o,)).fetchone():
        return
    ids = [r["id"] for r in conn.execute(
        f"SELECT DISTINCT t.id FROM transactions t LEFT JOIN "
        f"transaction_splits sp ON sp.txn_id = t.id WHERE t.removed = 0 "
        f"AND {_CAT_KEY_SQL} = %s", (o,))]
    _move_rule(conn, "category", o, n, n, ids)


# ---- a machine never drops a line's people -------------------------------

def _contribution(line_people, charge_people):
    """What a line says on its own: its own edit, else the charge's, else
    a share that follows the rules."""
    return (_as_parts(line_people) or _as_parts(charge_people)
            or ((RULES, _HUNDRED),))


def weighted_people(lines) -> list[tuple] | None:
    """[(weight, parts in pct)] as one set of parts in pct: the common
    parts when they agree, else the weighted mix, percents to two decimals
    adding to exactly 100. None when nothing weighs."""
    if all(p == lines[0][1] for _w, p in lines):
        return list(lines[0][1])
    weight: dict = {}
    for w, parts in lines:
        for m, pct in parts:
            weight[m] = weight.get(m, Decimal(0)) + w * pct
    whole = sum(weight.values())
    members = [m for m in weight if weight[m] > 0]
    if not whole or not members:
        return None
    bp = allocate(10_000, [weight[m] / whole for m in members])
    return [(m, Decimal(b) / 100) for m, b in zip(members, bp) if b > 0]


def keep_lines_as_charge(conn, txn_ids) -> int:
    """Before something other than the person removes a split they made
    (the stale sweep after the bank changed the amount, a category merge
    leaving one line), turn its lines' people into ONE edit of the whole
    charge: each line as it stands on its own — its edit, else the
    charge's, else a share that follows the rules — weighted by amount;
    the common answer when they agree. A share left to the rules stays the
    rules' (RULES), so no machine writes an answer a rule gave as if the
    person had. A split with no line edit is left alone. Marked, so the
    charge's words say where the edit came from. Returns how many charges
    took one."""
    ids = sorted({str(t) for t in txn_ids})
    if not ids:
        return 0
    _hold_people(conn)
    lines: dict[str, list] = {}
    for r in conn.execute(
            "SELECT sp.txn_id, sp.amount, sp.people, t.people_override "
            "FROM transaction_splits sp JOIN transactions t ON t.id = "
            "sp.txn_id WHERE sp.txn_id = ANY(%s) AND sp.source = 'user' "
            "ORDER BY sp.txn_id, sp.line", (ids,)):
        lines.setdefault(r["txn_id"], []).append(r)
    n = 0
    for t, ls in lines.items():
        if not any(x["people"] for x in ls):
            continue
        parts = weighted_people([
            (Decimal(str(abs(x["amount"] or 0))),
             _contribution(x["people"], x["people_override"])) for x in ls])
        if not parts:
            continue
        stored = [{**p, "kept_from_lines": True}
                  for p in stored_shares(parts)]
        conn.execute("UPDATE transactions SET people_override = %s "
                     "WHERE id = %s", (jsonb(stored), t))
        n += 1
    return n
