"""Which payers are paycheck payers — the one decision every reader of the
income kinds (paychecks / interest & dividends / other) asks.

A payer is the display merchant of its deposits folded by letters and
digits (`payer_key`). It is a paycheck payer when the household said so,
when the aggregator tagged any of its deposits as wages, when it matches
an active income bill, or when its deposits read as payroll: described as
pay, on a regular cadence, at a check's size (`classify_payer`). The
household's word beats every rule. specs/paychecks.md has the reasoning.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import statistics
import unicodedata

# The settings key holding the household's word per payer: {key: bool}.
CONFIG_KEY = "paycheck_payers"

WAGES_TAG = "INCOME_WAGES"
INTEREST_TAGS = frozenset({"INCOME_INTEREST_EARNED", "INCOME_DIVIDENDS"})
_INTEREST_WORDS = frozenset({"interest", "dividend", "dividends"})

# The settings key holding the household's answer per paycheck SERIES
# (specs/paychecks.md, "Job pay with Social Security withheld"):
# {series key: "primary" | "spouse" (that person's job pay, Social
# Security withheld) | "no" (not wages with Social Security withheld)};
# a series not in it has not been asked.
SS_KEY = "paycheck_ss_withheld"
# "joint": two people's pay in one deposit — nobody's wage figure, and
# Shared when income is read by person (specs/person-attribution.md,
# "Whose pay a deposit is").
SS_ANSWERS = ("primary", "spouse", "no", "joint")
# the aggregator's own tags for income that is not wages
NOT_WAGES_TAGS = frozenset({"INCOME_RETIREMENT_PENSION",
                            "INCOME_UNEMPLOYMENT", "INCOME_TAX_REFUND"}
                           ) | INTEREST_TAGS
# how far back a series' cadence and check size are read
SERIES_HISTORY_DAYS = 365
# a gap within this share of the series' usual gap keeps its cadence
GAP_TOLERANCE = 0.15
# two check sizes this far apart are two clusters
CLUSTER_RATIO = 1.15
# a series paid more often than this many days is asked whether ALL of
# it is one person's: two people paid every two weeks a week apart read
# as one weekly payroll
WEEKLY_BELOW_DAYS = 12
# alternate checks within this share of their own median are a tight
# size each: two tight sizes alternating are two people
TIGHT_SHARE = 0.02
# more single-deposit series than this for one payer and account are one
# series whose description changes every time
SINGLES_FOLD = 3
ANSWER_WORDS = {
    False: ("Is Social Security withheld from this pay? Pensions, benefits "
            "and some public-sector pay are not.",
            {"primary": "Yes — the primary earner's job pay",
             "spouse": "Yes — the spouse's job pay",
             "no": "No — not wages with Social Security withheld"}),
    True: ("This pay arrives every week. Is all of it one person's job pay "
           "with Social Security withheld?",
           {"primary": "Yes — all of it is the primary earner's",
            "spouse": "Yes — all of it is the spouse's",
            "no": "No — it is two people's pay, or not wages with Social "
                  "Security withheld"}),
}

# The same two questions for a household read by person (two or more
# people): each gains "two people's pay" as an answer of its own, listed
# last, and the weekly "No" no longer stands for it. A household of one
# is asked ANSWER_WORDS exactly as before.
JOINT_WORDS = {False: "Yes — but it is two people's pay in one deposit",
               True: "No — it is two people's pay"}
ANSWER_WORDS_PEOPLE = {
    weekly: (question, {**{v: t for v, t in labels.items() if v != "no"},
                        "no": ANSWER_WORDS[False][1]["no"],
                        "joint": JOINT_WORDS[weekly]})
    for weekly, (question, labels) in ANSWER_WORDS.items()}

# A description that names pay. Payroll processors name the employer's run
# rather than the employer, so their names count as payroll words too.
PAYROLL_RE = re.compile(
    r"\b(payroll|payrl|pyrl|salary|salaries|wages?|paychecks?|pay ?check"
    r"|direct ?dep(osit)?|dir ?dep|paychex|gusto|adp)\b", re.IGNORECASE)

# A payer key: letters and digits only, the fold the income-by-source list
# groups display names by. Bounded so a stored word stays small.
KEY_MAX = 120
_KEY_RE = re.compile(r"^[a-z0-9]{1,%d}$" % KEY_MAX)

# cadence bands, in days between deposits: weekly, twice a month or
# biweekly, monthly
_BANDS = ((5, 9), (12, 19), (26, 35))
RUN_GAP_DAYS = 62            # a longer gap ends a run of deposits
MIN_RUN = 4                  # deposits in a run before it is a cadence
REGULAR_SHARE = 0.7          # gaps in one band / deposits at a check's size
SIZE_BAND = (0.6, 1.6)       # a check's size against the run's median


def payer_key(name: str | None) -> str:
    """The payer a display name stands for: its ASCII letters and digits,
    lowercased (the income-by-source fold). A name with none of those, or
    one whose fold runs past KEY_MAX, is keyed by a digest of its
    Unicode-folded name instead, so every named payer has a key the door
    and a restore accept (valid_key). '' for no name."""
    fold = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    if fold and len(fold) <= KEY_MAX:
        return fold
    whole = "".join(c for c in unicodedata.normalize("NFKC", name or "")
                    .casefold() if c.isalnum()) or (name or "").strip()
    if not whole:
        return ""
    return "u" + hashlib.sha256(whole.encode()).hexdigest()[:40]


def valid_key(key: str) -> bool:
    return bool(_KEY_RE.match(key or ""))


def overrides(cfg: dict) -> dict[str, bool]:
    """The household's word per payer key, as stored; anything not shaped
    {key: bool} is ignored."""
    raw = cfg.get(CONFIG_KEY)
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, bool)}


# the most member keys one fold answer of the first keying records
COVERS_MAX = 100
# the most answers one current key holds: one per stream the household
# answered under it (a feed name and words can reach several accounts)
ANSWERS_PER_KEY = 20
_WHO_RE = re.compile(r"^[fd]:[a-z0-9]{0,%d}$" % (KEY_MAX + 1))
ACCOUNT_ID_MAX = 200
# the most answers the setting holds: it lives in the settings document
# every request reads, and a grouped row's answer is one per line it
# listed (up to a hundred)
ANSWERS_MAX = 2000


def _ss_value(v):
    """One stored first-keying answer in any of its shapes
    (specs/w2-wages.md, "Before the W-2"): a plain answer, a fold's
    {"answer", "covers": [member keys]}, or the {"answer", "steady":
    [...]} the build before wrote, read as covering exactly those keys.
    Returns (answer, covered keys or None), or None when it is not in
    shape."""
    if v in SS_ANSWERS:
        return v, None
    if not (isinstance(v, dict) and len(v) == 2 and "answer" in v
            and v["answer"] in SS_ANSWERS):
        return None
    (field,) = set(v) - {"answer"}
    keys = v[field]
    if (field in ("covers", "steady") and isinstance(keys, list)
            and len(keys) <= COVERS_MAX
            and all(isinstance(m, str) and valid_key(m) for m in keys)):
        return v["answer"], frozenset(keys)
    return None


def _record(r) -> dict | None:
    """One current answer as stored: {answer, acct, who} (specs/w2-wages.md,
    "Before the W-2: an answer records what it was given for"), or None
    when it is not in shape."""
    if not (isinstance(r, dict) and set(r) == {"answer", "acct", "who"}
            and r["answer"] in SS_ANSWERS
            and isinstance(r["acct"], str)
            and 0 < len(r["acct"]) <= ACCOUNT_ID_MAX
            and isinstance(r["who"], str) and _WHO_RE.match(r["who"])):
        return None
    return {"answer": r["answer"], "acct": r["acct"], "who": r["who"]}


def _records(v) -> list[dict] | None:
    if not (isinstance(v, list) and 0 < len(v) <= ANSWERS_PER_KEY):
        return None
    got = [_record(r) for r in v]
    return None if any(r is None for r in got) else got


def ss_stored(cfg: dict) -> dict:
    """The household's answers as stored, anything out of shape left out:
    current keys with their list of answers, first-keying keys in their
    own shapes. What the paycheck-series door rewrites."""
    raw = cfg.get(SS_KEY)
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        if not (isinstance(k, str) and key_shaped(k)):
            continue
        if k.startswith(CURRENT):
            got = _records(v)
            if got is not None:
                out[k] = got
        elif _ss_value(v) is not None:
            out[k] = v
    return out


def stored_count(stored: dict) -> int:
    """How many answers the setting holds: what SERIES_ANSWERS_MAX
    bounds."""
    return sum(len(v) if k.startswith(CURRENT) else 1
               for k, v in stored.items())


def ss_answers(cfg: dict) -> dict[str, str]:
    """The first-keying answer per key: {series key: "primary" | "spouse"
    | "no"}; anything out of shape is unasked."""
    return {k: _ss_value(v)[0] for k, v in ss_stored(cfg).items()
            if k.startswith(LEGACY)}


def ss_covers(cfg: dict) -> dict[str, frozenset]:
    """The member keys each first-keying fold answer covers, where
    stored."""
    return {k: got[1] for k, got in ((k, _ss_value(v))
                                     for k, v in ss_stored(cfg).items()
                                     if k.startswith(LEGACY))
            if got[1] is not None}


# The word lists a series key reads a description with. They are this
# module's own copies, frozen with the keying that uses them: the bills
# matcher tunes its lists for its own reasons, and a key that read those
# would re-key every stored answer whenever a bill word changed. A
# deliberate change to how series read descriptions is a NEW keying (a new
# function and key prefix) beside this one, never an edit to it
# (specs/w2-wages.md, "Before the W-2: what a series key is made of").
_V1_MONTHS = re.compile(
    r"\b(?:january|february|march|april|may|june|july|august|september"
    r"|october|november|december)\b", re.I)
_V1_STOP = frozenset({
    "the", "and", "for", "inc", "llc", "corp", "com", "www", "payment",
    "pmt", "pmts", "online", "web", "bill", "billpay", "ach", "achdw",
    "auto", "pay", "des", "tran", "future", "amount"})
_V1_SHORT_FILLER = frozenset({
    "of", "at", "on", "in", "to", "by", "or", "as", "is", "it", "an", "my",
    "no", "so", "up", "we", "he", "me", "be", "do", "go", "if", "st", "us"})
_V1_APOSTROPHE = re.compile(r"(?<=[a-z0-9])['’ʼ]")


def _words_v1(text: str) -> list[str]:
    """Four letters and up, stop words dropped; failing that the short
    words, filler dropped; failing that the letters alone when three or
    more (an initials name punctuation shredded). An apostrophe after a
    letter or digit joins the letters around it."""
    low = _V1_APOSTROPHE.sub("", (text or "").lower())
    long_ = [t for t in re.findall(r"[a-z]{4,}", low) if t not in _V1_STOP]
    if long_:
        return long_
    short = [t for t in re.findall(r"[a-z]{2,}", low)
             if t not in _V1_STOP and t not in _V1_SHORT_FILLER]
    if short:
        return short
    letters = re.sub(r"[^a-z]", "", low)
    return [letters] if len(letters) >= 3 else []


def series_words(name: str | None) -> str:
    """A bank description as one series reads it: month names left out and
    only its distinctive words kept (`_words_v1`), so a trace number, a
    date or a month in it does not split the series."""
    return " ".join(_words_v1(_V1_MONTHS.sub(" ", name or "")))


def series_key(payee: str | None, account_id: str | None,
               words: str | None) -> str:
    """One paycheck series: a payer's deposits into one account under one
    normalised bank description (`series_words`; "*" for a payer and
    account whose descriptions never repeat, `received`). Two employers
    paid through one payroll processor differ in description; two people
    at one employer into one account do not, and `_one_series` refuses
    that series where it can tell."""
    raw = f"{payer_key(payee)}|{account_id or ''}|{words or ''}"
    return LEGACY + hashlib.sha256(raw.encode()).hexdigest()[:40]


# A key's first letter names the keying that built it: LEGACY is
# `series_key`, CURRENT is `deposit_key` (specs/w2-wages.md, "Before the
# W-2: an answer records what it was given for"). Only current answers are
# written; a first-keying answer is read through `resolve_ss`, and a
# letter this build does not know is ignored, never an error.
LEGACY = "s"
CURRENT = "t"
_KEY_SHAPE_RE = re.compile(r"^[st][0-9a-f]{40}$")


def key_shaped(key: str) -> bool:
    """A series key as a build writes it: a keying letter and forty hex
    digits."""
    return bool(_KEY_SHAPE_RE.match(key or ""))


def stale_key(key: str) -> bool:
    """A key of the first keying, which a door no longer writes: what a
    tab loaded before the current keying posts back."""
    return key.startswith(LEGACY)


def deposit_key(feed_payer: str | None, words: str | None) -> str:
    """Where a deposit's answers are stored under the current keying: the
    aggregator's own merchant name for it ('' when the feed names none)
    and the description's words (`series_words`). It holds no account and
    no display name: it only finds the answers that might apply, and each
    answer's facts decide whether it does (`resolve_ss`)."""
    raw = f"v2|{payer_key(feed_payer)}|{words or ''}"
    return CURRENT + hashlib.sha256(raw.encode()).hexdigest()[:40]


def deposit_who(outlet: str | None, feed: str | None,
                display: str | None) -> str:
    """The payer an answer records for a deposit: the feed's own identity
    (the identified outlet, else the aggregator's merchant name) when the
    feed names one, which no rename touches; else the display payer."""
    ident = outlet or feed
    return f"f:{payer_key(ident)}" if ident else f"d:{payer_key(display)}"


def _handle(key: str, acct: str, who: str, display: str | None) -> str:
    """A row's or member's key: one stream at one moment (the storage key,
    the account, the payer and the display payer together). It is a
    handle the door turns back into the stream's facts, never stored."""
    raw = f"v2stream|{key}|{acct}|{who}|{payer_key(display)}"
    return CURRENT + hashlib.sha256(raw.encode()).hexdigest()[:40]


def _fold_key(payee: str | None, account_id: str | None) -> str:
    """A fold's row key: the display payer and the account."""
    raw = f"v2fold|{payer_key(payee)}|{account_id or ''}"
    return CURRENT + hashlib.sha256(raw.encode()).hexdigest()[:40]


def payroll_worded(name: str | None) -> bool:
    return bool(PAYROLL_RE.search(name or ""))


def _regular_run(run: list[tuple[dt.date, float]]) -> bool:
    if len(run) < MIN_RUN:
        return False
    gaps = [(b[0] - a[0]).days for a, b in zip(run, run[1:])]
    in_band = max(sum(1 for g in gaps if lo <= g <= hi) for lo, hi in _BANDS)
    if in_band < REGULAR_SHARE * len(gaps):
        return False
    mid = statistics.median(a for _d, a in run)
    if mid <= 0:
        return False
    sized = sum(1 for _d, a in run
                if SIZE_BAND[0] * mid <= a <= SIZE_BAND[1] * mid)
    return sized >= REGULAR_SHARE * len(run)


def classify_payer(deposits: list[tuple[dt.date, float, str]]) -> bool:
    """Whether one payer's deposits ([(date, amount, description)], any
    order) read as payroll: a description that names pay, and a run of at
    least MIN_RUN deposits (same-day deposits merged) whose gaps keep to one
    cadence band and whose amounts keep to a check's size."""
    if not any(payroll_worded(n) for _d, _a, n in deposits):
        return False
    by_day: dict[dt.date, float] = {}
    for d, a, _n in deposits:
        by_day[d] = by_day.get(d, 0.0) + float(a or 0)
    days = sorted(by_day.items())
    run: list[tuple[dt.date, float]] = []
    for d, a in days:
        if run and (d - run[-1][0]).days > RUN_GAP_DAYS:
            if _regular_run(run):
                return True
            run = []
        run.append((d, a))
    return _regular_run(run)


class PayerVerdicts:
    """Every payer's verdict, and the kind of any income row under it."""

    def __init__(self, paycheck: dict[str, bool], words: dict[str, bool],
                 bill_tokens: set[str], tokens_fn):
        self._paycheck = paycheck
        self.words = words
        self._bill_tokens = bill_tokens
        self._tokens = tokens_fn
        effective = {**paycheck, **words}
        self.fingerprint = hashlib.md5(
            "|".join(f"{k}:{int(v)}" for k, v in sorted(effective.items()))
            .encode(), usedforsecurity=False).hexdigest()

    def is_paycheck(self, payee: str | None, name: str | None = None,
                    detailed: str | None = None) -> bool:
        """Whether a deposit from `payee` (its display merchant) is pay.
        A payer outside the scan (a row the verdicts did not read) falls to
        the row's own tag and the income bills, the rules before the
        cadence."""
        key = payer_key(payee)
        if key in self.words:
            return self.words[key]
        if key in self._paycheck:
            return self._paycheck[key]
        return (detailed == WAGES_TAG
                or bool(self._bill_tokens & self._tokens(name or "")))

    def kind(self, payee: str | None, name: str | None,
             detailed: str | None) -> str:
        """paychecks / interest / other for one income row."""
        if self.is_paycheck(payee, name, detailed):
            return "paychecks"
        if detailed in INTEREST_TAGS:
            return "interest"
        if self._tokens(name or "") & _INTEREST_WORDS:
            return "interest"
        return "other"

    def source(self, payee: str | None) -> dict:
        """What a client prints beside an income-by-source row."""
        key = payer_key(payee)
        word = self.words.get(key)
        return {"key": key,
                "paycheck": (word if word is not None
                             else self._paycheck.get(key, False)),
                "override": (None if word is None
                             else "paycheck" if word else "never")}


def payer_verdicts(conn, *, memo: dict | None = None) -> PayerVerdicts:
    """THE answer to "is this payer a paycheck payer", for every payer that
    ever paid into a bank account (the ledger's income rows, the household's
    excluded accounts left out, the whole history). Read once per request
    when `memo` is passed."""
    if memo is not None and "paycheck_verdicts" in memo:
        return memo["paycheck_verdicts"]
    from . import budget, reporting
    cfg = budget.load_config(conn, memo=memo)
    words = overrides(cfg)
    bill_tokens = {k for k in (budget._key_token(r["payee"] or "")
                               for r in conn.execute(
        "SELECT payee FROM bills WHERE amount > 0 AND active = 1")) if k}
    by_payer: dict[str, list[tuple[dt.date, float, str]]] = {}
    tagged: set[str] = set()
    billed: set[str] = set()
    for r in reporting.income_payer_rows(conn):
        key = payer_key(r["payee"])
        by_payer.setdefault(key, []).append(
            (r["date"], float(r["amt"] or 0), r["name"] or ""))
        if r["d"] == WAGES_TAG:
            tagged.add(key)
        if bill_tokens and bill_tokens & budget._tokens(r["name"] or ""):
            billed.add(key)
    paycheck = {k: (k in tagged or k in billed or classify_payer(rows))
                for k, rows in by_payer.items()}
    out = PayerVerdicts(paycheck, words, bill_tokens, budget._tokens)
    if memo is not None:
        memo["paycheck_verdicts"] = out
    return out


def _cadence_words(gap: float) -> str:
    if gap <= 9:
        return "every week"
    if gap <= 14.5:
        return "every two weeks"
    if gap <= 19:
        return "twice a month"
    return "every month" if gap <= 35 else "now and then"


def _one_series(rows: list[tuple[dt.date, float]]) -> dict:
    """What one series' deposits ([(day, amount)], posted, the history
    window) vouch for: {problem, regular (the days and amounts of its
    regular checks), gap, typical}. `problem` is "two_people" when two
    deposits land on one day or the checks fall into two sizes that
    alternate (two people's pay through one payer and account cannot be
    split), "irregular" when fewer than MIN_RUN checks or no single
    cadence holds, else None. A regular check is one within SIZE_BAND of
    the usual size and at least the usual gap less GAP_TOLERANCE after
    the regular check before it: an off-cycle or outsized deposit (a
    reimbursement or a bonus run through payroll) is left out."""
    rows = sorted(rows)
    out = {"problem": None, "regular": [], "gap": None, "typical": None}
    days = [d for d, _a in rows]
    if len(set(days)) < len(days):
        out["problem"] = "two_people"
        return out
    amounts = sorted(a for _d, a in rows)
    if len(amounts) >= 4:
        cut = max(range(1, len(amounts)),
                  key=lambda i: amounts[i] / max(amounts[i - 1], 0.01))
        lo, hi = amounts[:cut], amounts[cut:]
        if (amounts[cut] / max(amounts[cut - 1], 0.01) >= CLUSTER_RATIO
                and len(lo) >= 2 and len(hi) >= 2):
            line = amounts[cut]
            marks = [a >= line for _d, a in rows]
            flips = sum(1 for x, y in zip(marks, marks[1:]) if x != y)
            if flips * 2 >= len(marks) - 1:
                out["problem"] = "two_people"
                return out
    mid = statistics.median(a for _d, a in rows) if rows else 0
    sized = [(d, a) for d, a in rows
             if mid > 0 and SIZE_BAND[0] * mid <= a <= SIZE_BAND[1] * mid]
    if len(sized) < MIN_RUN:
        out["problem"] = "irregular"
        return out
    gaps = [(b[0] - a[0]).days for a, b in zip(sized, sized[1:])]
    usual = statistics.median(gaps)
    held = sum(1 for g in gaps if abs(g - usual) <= GAP_TOLERANCE * usual)
    if usual < 5 or held < REGULAR_SHARE * len(gaps):
        out["problem"] = "irregular"
        return out
    kept = [sized[0]]
    for d, a in sized[1:]:
        if (d - kept[-1][0]).days >= (1 - GAP_TOLERANCE) * usual:
            kept.append((d, a))
    if usual < WEEKLY_BELOW_DAYS and _two_alternating(kept):
        out["problem"] = "two_people"
        return out
    out.update(regular=kept, gap=usual,
               typical=round(statistics.median(a for _d, a in kept), 2))
    return out


def _two_alternating(checks: list[tuple[dt.date, float]]) -> bool:
    """Checks that alternate between two tight sizes (A, B, A, B over at
    least six, each size within TIGHT_SHARE of its own median, the two
    different): two people paid a week apart, however small the gap
    between their checks."""
    if len(checks) < 6:
        return False
    one = [a for _d, a in checks[0::2]]
    two = [a for _d, a in checks[1::2]]
    m1, m2 = statistics.median(one), statistics.median(two)
    tight = all(abs(a - m) <= TIGHT_SHARE * m
                for xs, m in ((one, m1), (two, m2)) for a in xs)
    return tight and round(m1, 2) != round(m2, 2) and all(
        (a > b) == (m1 > m2) for a, b in zip(one, two))


def deposit_answers(answers: dict[str, str], covers: dict[str, frozenset],
                    key: str, members) -> dict[str, str]:
    """THE rule for which answer covers which deposits (specs/w2-wages.md,
    "Before the W-2: an answer covers the deposits it was given for"):
    each member key of series `key` (the deposits' own keys, unfolded;
    itself alone for a series that did not fold) with the answer that
    covers it. A key's own answer covers its deposits; a fold's answer
    covers the member keys it was given for (`covers`), over their own.
    A member nobody answered is absent: a fold never lends an answer to
    a deposit, since the fold also takes in other people's pay through
    the same payer and account."""
    out = {m: answers[m] for m in members if m in answers}
    if key not in members and key in answers:
        for m in covers.get(key, ()):
            if m in members:
                out[m] = answers[key]
    return out


class Lineage:
    """What the household's own records prove about where a stream went
    (specs/w2-wages.md, "A deposit is covered … only when both hold"):
    account moves from `account_adoptions`, display renames of a bank
    line from `merchant_renames`. Only links that are one-to-one are
    followed; anything else proves nothing. `Lineage()` proves only
    equality."""

    HOPS = 16

    def __init__(self, moves=(), live=(), renames=()):
        # old account id -> every account a move recorded it onto
        self._to: dict[str, set] = {}
        for old, new in moves:
            if old and new and old != new:
                self._to.setdefault(old, set()).add(new)
        self._live = set(live)
        # bank line -> its journalled (from, to) display payers, in order;
        # and every name a journalled name was ever sent to
        self._renames: dict[str, list] = {}
        self._sent: dict[str, set] = {}
        for raw, was, to in renames:
            # no earlier name journalled: the bank line showed as itself
            was = was or raw
            if not raw or not to:
                continue
            a, b = payer_key(was), payer_key(to)
            if a and b and a != b:
                self._renames.setdefault(raw, []).append((a, b))
                self._sent.setdefault(a, set()).add(b)

    @classmethod
    def read(cls, conn) -> "Lineage":
        moves = [(r["old_account_id"], r["account_id"]) for r in
                 conn.execute("SELECT old_account_id, account_id FROM"
                              " account_adoptions ORDER BY adopted_at")]
        live = [r["id"] for r in conn.execute("SELECT id FROM accounts")]
        renames = [(r["raw_merchant"], r["from_canonical"],
                    r["to_canonical"]) for r in conn.execute(
            "SELECT raw_merchant, from_canonical, to_canonical"
            " FROM merchant_renames ORDER BY at, id")]
        return cls(moves, live, renames)

    def _step(self, acct: str) -> str | None:
        if acct in self._live:
            return None             # still an account of its own
        got = self._to.get(acct)
        if got is None:
            from ..sync import base
            if base.NUMBERED_MANUAL_ID_RE.search(acct):
                got = set().union(*(self._to.get(k, set())
                                    for k in base.lineage_keys(acct)))
        return next(iter(got)) if got and len(got) == 1 else None

    def account(self, was: str, now: str) -> bool:
        """Whether the account an answer was given in is `now`: the same
        id, or moved there one recorded move after another, none of them
        forked."""
        cur = was
        for _ in range(self.HOPS):
            if cur == now:
                return True
            cur = self._step(cur)
            if cur is None:
                return False
        return False

    def payer(self, was: str, now: str, raw: str | None) -> bool:
        """Whether the payer an answer recorded is the deposit's payer now
        (`deposit_who`): the same, or a display payer this row's bank line
        was renamed from, through renames none of which sent that name to
        two names. A feed payer is proven only by itself: a row whose feed
        name the resolver set aside may never have been on screen under
        it, and nothing stored says it was."""
        if was == now:
            return True
        if not (was.startswith("d:") and now.startswith("d:")):
            return False
        cur, goal = was[2:], now[2:]
        for a, b in self._renames.get(raw or "", ()):
            if a == cur:
                if len(self._sent.get(a, ())) != 1:
                    return False
                cur = b
        return cur == goal


def _old_answer(old: dict, old_covers: dict, own: str, fold: str):
    """The first keying's answer for one deposit (`deposit_answers`'s rule
    on first-keying keys): its fold's answer when that covers it, else
    its own key's."""
    if fold != own and fold in old and own in old_covers.get(fold, ()):
        return old[fold]
    return old.get(own)


def _covers(r: dict, st: dict, d: tuple, lineage: "Lineage") -> bool:
    return (lineage.account(r["acct"], st["acct"])
            and lineage.payer(r["who"], st["who"], d[0]))


def resolve_ss(stored: dict, streams: dict[str, dict],
               lineage: "Lineage | None" = None) -> dict[str, str]:
    """THE reading of the stored answers: each stream (row or member
    handle, `_year_series`) with the answer that covers it, for
    `deposit_answers` and `series_answer`. `streams` holds each stream's
    {key, acct, who, deposits: [(bank line, first-keying key,
    first-keying series)]} over the window.

    A current answer under the stream's key covers a deposit only when
    its account and payer are proven the deposit's (`Lineage`). Every
    deposit covered with one and the same answer: the stream has it; any
    deposit covered by two different answers, or only some covered: the
    stream is unanswered and asked again. A stream no current answer
    covers at all reads the first keying's answers: it takes one only
    when every one of its deposits had that same old answer. Pure:
    nothing stored is rewritten by a read."""
    lineage = lineage or Lineage()
    old = {k: _ss_value(v)[0] for k, v in stored.items()
           if k.startswith(LEGACY)}
    old_covers = {k: _ss_value(v)[1] for k, v in stored.items()
                  if k.startswith(LEGACY) and _ss_value(v)[1] is not None}
    out: dict[str, str] = {}
    for h, st in streams.items():
        recs = stored.get(st["key"]) or []
        said = [{r["answer"] for r in recs if _covers(r, st, d, lineage)}
                for d in st["deposits"]]
        if any(said):
            got = set().union(*said)
            if all(len(x) == 1 for x in said) and len(got) == 1:
                out[h] = got.pop()
            continue
        xs = {_old_answer(old, old_covers, d[1], d[2])
              for d in st["deposits"]}
        if len(xs) == 1 and None not in xs:
            out[h] = xs.pop()
    return out


def _streams(series: dict[str, dict]) -> dict[str, dict]:
    return {h: st for sr in series.values()
            for h, st in sr.get("streams", {}).items()}


def resolved(stored: dict, series: dict[str, dict]) -> dict[str, str]:
    """`resolve_ss` over every stream of this year's series."""
    return resolve_ss(stored, _streams(series),
                      getattr(series, "lineage", None))


class TooManyAnswers(Exception):
    """A key already holds ANSWERS_PER_KEY answers for other streams."""


def _set_answer(stored: dict, st: dict, answer: str,
                lineage: "Lineage") -> None:
    """Store `answer` for one shown stream with its facts, in place of the
    answers that covered any of its deposits. An answer is never dropped
    to make room: one left behind could then cover pay alone that two
    answers left uncovered, so a full key refuses the new one
    (TooManyAnswers) and nothing changes."""
    keep = [r for r in stored.get(st["key"]) or []
            if not any(_covers(r, st, d, lineage) for d in st["deposits"])]
    if len(keep) >= ANSWERS_PER_KEY:
        raise TooManyAnswers(st["key"])
    stored[st["key"]] = keep + [{"answer": answer, "acct": st["acct"],
                                 "who": st["who"]}]


def _forget(stored: dict, st: dict, lineage: "Lineage") -> None:
    """Forget what answers one stream: the current answers covering its
    deposits, and the first-keying entries they answered to, so an old
    answer does not come back under it."""
    keep = [r for r in stored.get(st["key"]) or []
            if not any(_covers(r, st, d, lineage) for d in st["deposits"])]
    if keep:
        stored[st["key"]] = keep
    else:
        stored.pop(st["key"], None)
    for _raw, own, fold in st["deposits"]:
        stored.pop(own, None)
        if fold != own:
            got = _ss_value(stored.get(fold))
            if got and got[1] and own in got[1]:
                rest = sorted(got[1] - {own})
                if rest:
                    stored[fold] = {"answer": got[0], "covers": rest}
                else:
                    stored.pop(fold, None)


def series_answer(answers: dict[str, str], covers: dict[str, frozenset],
                  key: str, members) -> str | None:
    """A series row's answer: the one answer every covered member carries
    (`deposit_answers`); members carrying different answers make the row
    unanswered, and then nothing in it counts."""
    said = set(deposit_answers(answers, covers, key, members).values())
    return said.pop() if len(said) == 1 else None


def _year_series(conn, year: int, today: dt.date, *,
                 memo: dict | None = None):
    """This year's paycheck series, read over the history window: {key:
    {payee, description, account_id, rows, this_year, tags, members
    (each member key with its deposits), common (the description words
    every deposit carries), printed (each printed description with its
    deposit count), forms (each member key with the printed
    descriptions its deposits carry and how many carry each), folded,
    deposits (each deposit as `resolve_ss` reads it)}}, and the window's
    payments out, the year's first and last day — or None
    when the year has not begun. One series per payer, account and
    normalised description, except that a payer and account whose
    description keeps changing fold into one (`members` then holds the
    keys its deposits would carry unfolded)."""
    from . import reporting
    verdicts = payer_verdicts(conn, memo=memo)
    start, end = dt.date(year, 1, 1), min(today, dt.date(year, 12, 31))
    if end < start:
        return None
    since = min(start, end - dt.timedelta(days=SERIES_HISTORY_DAYS))
    income, paid = reporting.payer_flows_between(conn, since, end)
    series: dict[str, dict] = {}
    from .merchant_dedup import cut_card_numbers
    rows = [r for r in income if not r["pending"]
            and verdicts.is_paycheck(r["payee"], r["name"], r["d"])]
    words = {id(r): series_words(r["name"]) for r in rows}
    # a payer and account whose description keeps changing (a reference
    # the normalising cannot see) is one series: all its deposits fold
    # together, so its checks count together and it is asked about once
    seen: dict[tuple, dict[str, int]] = {}
    for r in rows:
        pa = (payer_key(r["payee"]), r["account_id"])
        seen.setdefault(pa, {}).setdefault(words[id(r)], 0)
        seen[pa][words[id(r)]] += 1
    folds = {pa for pa, ws in seen.items()
             if sum(1 for n in ws.values() if n == 1) > SINGLES_FOLD}
    for r in rows:
        pa = (payer_key(r["payee"]), r["account_id"])
        w = words[id(r)]
        # the deposit's stream: where its answers are stored, and the
        # facts an answer for it records (specs/w2-wages.md, "Before the
        # W-2: an answer records what it was given for")
        key = deposit_key(r["feed_name"] or r["feed_set_aside"], w)
        who = deposit_who(r["feed_outlet"], r["feed_name"], r["payee"])
        m = _handle(key, r["account_id"] or "", who, r["payee"])
        k = _fold_key(r["payee"], r["account_id"]) if pa in folds else m
        # the same deposit under the first keying, for answers stored
        # under it (`resolve_ss`)
        old_own = series_key(r["payee"], r["account_id"], w)
        old_series = (series_key(r["payee"], r["account_id"], "*")
                      if pa in folds else old_own)
        # the bank's own words, as a machine may print them: a card
        # number cut to its last four, the length bounded
        printed = (cut_card_numbers(r["name"]) or "")[:80] or None
        got = series.setdefault(k, {
            "payee": r["payee"], "description": printed,
            "account_id": r["account_id"], "rows": [], "this_year": 0.0,
            "tags": set(), "members": {}, "ids": {},
            "common": set(w.split()), "printed": {}, "forms": {},
            "folded": pa in folds, "streams": {}})
        if printed:
            got["printed"][printed] = got["printed"].get(printed, 0) + 1
        forms = got["forms"].setdefault(m, {})
        forms[printed or ""] = forms.get(printed or "", 0) + 1
        got["common"] &= set(w.split())
        got["rows"].append((r["date"], float(r["amt"] or 0)))
        got["tags"].add(r["d"])
        got["members"].setdefault(m, []).append(
            (r["date"], float(r["amt"] or 0)))
        # the same deposits by ledger id, for whose pay each one is
        got["ids"].setdefault(m, []).append((r["id"], r["date"]))
        got["streams"].setdefault(m, {
            "key": key, "acct": r["account_id"] or "", "who": who,
            "deposits": []})["deposits"].append(
            (r["raw_key"], old_own, old_series))
        if r["date"] >= start:
            got["this_year"] += float(r["amt"] or 0)
    return series, paid, start, end


def _steady(sr: dict) -> frozenset:
    """A series' members with two or more deposits in its window."""
    return frozenset(m for m, rows in sr["members"].items() if len(rows) >= 2)


class SeriesRows(dict):
    """This year's series as the door places a post by, with the
    household's `Lineage` the answers are read through."""
    lineage: "Lineage | None" = None


def series_members(conn, year: int, today: dt.date) -> SeriesRows:
    """This year's series keys, each with {members, steady, streams}: what
    the paycheck-series door places a key and reads answers by."""
    got = _year_series(conn, year, today)
    out = SeriesRows({k: {"members": frozenset(sr["members"]),
                          "steady": _steady(sr), "streams": sr["streams"]}
                      for k, sr in got[0].items()} if got else {})
    out.lineage = Lineage.read(conn)
    return out


class SeriesMoved(Exception):
    """A key that is now part of a fold holding other steady pay: an
    answer given for it is not an answer for the fold."""


class SeriesChanged(Exception):
    """A fold's answer whose shown members are none of the fold's members
    now: it answers for pay the row no longer holds."""


class SeriesGone(Exception):
    """A key no current row or member holds: there are no deposits to take
    an answer's facts from."""


def answer_target(series: dict[str, dict], key: str) -> str:
    """The series a post under `key` is for: the key itself when it is a
    current series or in none; the fold, when the key is that fold's one
    steady member (a tab opened before its one-offs folded it). Any
    other member of a fold raises SeriesMoved."""
    if key in series:
        return key
    for k in sorted(series):
        if key in series[k]["members"]:
            if series[k]["steady"] == {key}:
                return k
            raise SeriesMoved(key)
    return key


def place_answer(stored: dict, series: dict[str, dict], key: str,
                 answer: str | None, *, shown: frozenset | None = None
                 ) -> str:
    """Write one post into `stored` (the setting as `ss_stored` reads it)
    and return the series it is for (`answer_target`). Each stream the
    post answers is stored with the facts of the deposits it holds now
    (`_set_answer`): a fold's row answers the members it covers — those
    the tab showed (`shown`, the row's `members` as loaded) that are
    members now, or every member it has now when the post named none (an
    older client). The same answer again adds to what the row already
    covers; a different answer also forgets the members that carried the
    row's previous answer and that this view did not show. A stale key of
    a fold's one stream answers that stream alone. A forget (None)
    forgets the posted stream; on a fold's row, every member's. Raises
    SeriesChanged when none of the shown members is a member now, and
    SeriesGone for a key no row or member holds. A forget of a member
    that is now one of several steady streams of a fold forgets that
    stream alone."""
    try:
        target = answer_target(series, key)
    except SeriesMoved:
        if answer is not None:
            raise
        target = key
    lineage = getattr(series, "lineage", None) or Lineage()
    streams = _streams(series)
    info = series.get(key)
    if info is None:
        if key not in streams:
            raise SeriesGone(key)
        if answer is None:
            _forget(stored, streams[key], lineage)
        else:
            _set_answer(stored, streams[key], answer, lineage)
        return target
    now = set(info["members"])
    if answer is None:
        for m in now:
            _forget(stored, streams[m], lineage)
        return target
    if now == {key}:
        _set_answer(stored, streams[key], answer, lineage)
        return target
    # a member that joined after the tab loaded was not shown: the answer
    # is not for it, and it waits like any uncovered member
    covers = now if shown is None else now & set(shown)
    if not covers:
        raise SeriesChanged(key)
    answers = resolve_ss(stored, streams, lineage)
    before = series_answer(answers, {}, key, now)
    if before is not None and before != answer:
        # a different answer is a new answer, for what its view showed:
        # the old one's members the view left out are asked again rather
        # than left disagreeing with it
        for m, x in deposit_answers(answers, {}, key, now).items():
            if m not in covers and x == before:
                _forget(stored, streams[m], lineage)
    for m in covers:
        _set_answer(stored, streams[m], answer, lineage)
    return target


# the longest employer text a series row carries
EMPLOYER_MAX = 60
# the most descriptions a grouped row lists at first; "show all" lists
# up to DESCRIPTIONS_ALL, and anything past that is only counted
DESCRIPTIONS_SHOWN = 12
DESCRIPTIONS_ALL = 100


def _waiting_words(uncovered: int) -> tuple[str | None, str | None]:
    """What an answered row says of its checks no answer covers, and the
    button that answers for them too: the covered checks still count, so
    the row keeps their answer and says what waits beside it."""
    if uncovered <= 0:
        return None, None
    one = uncovered == 1
    return (f"{uncovered} more check{'' if one else 's'} under this pay "
            f"{'is' if one else 'are'} not counted yet",
            "Count it too" if one else "Count them too")


def _more_words(rest: list[tuple[str, int]]) -> str | None:
    if not rest:
        return None
    n, checks = len(rest), sum(c for _t, c in rest)
    return (f"and {n} more description{'s' if n != 1 else ''}, "
            f"{checks} check{'s' if checks != 1 else ''}")


def _lines(sr: dict) -> list[tuple[str, int, str]]:
    """A fold's lines in the order its row lists them: (printed text,
    deposit count, member key), the largest first."""
    lines = []
    for m, forms in sr["forms"].items():
        text = min(forms, key=lambda t: (-forms[t], t))
        lines.append((text, sum(forms.values()), m))
    lines.sort(key=lambda x: (-x[1], x[0], x[2]))
    return lines


def _waiting(sr: dict, said: dict, start: dt.date, end: dt.date) -> dict:
    """The lines of an answered fold whose checks of the year no answer
    covers, as far as "show all" can list them: `uncovered_descriptions`
    (each with its count of the year's checks) for the client to show
    under the note before "Count them too" covers them, and
    `uncovered_members`, the member keys that action posts beside the
    view's own."""
    texts, keys = [], []
    for text, _c, m in _lines(sr)[:DESCRIPTIONS_ALL]:
        if m in said:
            continue
        n = sum(1 for d, _a in sr["members"][m] if start <= d <= end)
        if n:
            texts.append({"text": text, "count": n})
            keys.append(m)
    return {"uncovered_descriptions": texts,
            "uncovered_members": sorted(keys)[:COVERS_MAX]}


def _descriptions(sr: dict) -> dict:
    """What a fold's row lists of the deposits it holds, and which members
    each view shows (specs/w2-wages.md, "A grouped row shows everything
    it holds"): one line per member key — its deposits differ at most in
    the digits, months and short words the normalising leaves out — in
    the printed form most of them carry, with the member's deposit
    count, the largest first. The first DESCRIPTIONS_SHOWN lines are
    `descriptions` (`descriptions_more` the words for the rest), and for
    "show all" the rest up to DESCRIPTIONS_ALL are `descriptions_rest`
    (`descriptions_hidden` for any past that). The answer given from a
    view covers the members it lists (`members` for the first view,
    `members_all` once all are shown), never a check under a line the
    person was not shown. A row that did not fold lists nothing (it
    prints its one description)."""
    out = {"descriptions": [], "descriptions_more": None,
           "descriptions_rest": [], "descriptions_hidden": None,
           "members": [], "members_all": []}
    if not sr["folded"]:
        return out
    lines = _lines(sr)
    first = lines[:DESCRIPTIONS_SHOWN]
    shown = lines[:DESCRIPTIONS_ALL]

    def listed(part):
        return [{"text": t, "count": c} for t, c, _m in part]

    def more(part):
        return _more_words([(t, c) for t, c, _m in part])

    out.update(
        descriptions=listed(first),
        descriptions_more=more(lines[DESCRIPTIONS_SHOWN:]),
        descriptions_rest=listed(lines[DESCRIPTIONS_SHOWN:DESCRIPTIONS_ALL]),
        descriptions_hidden=more(lines[DESCRIPTIONS_ALL:]),
        members=sorted(m for _t, _c, m in first)[:COVERS_MAX],
        members_all=sorted(m for _t, _c, m in shown)[:COVERS_MAX])
    return out


# a bank line's fields for the person paid ("IND NAME", "IND ID",
# "INDN") run to its end; any other "LABEL:" is a field with its value
_PERSON_FIELDS_RE = re.compile(r"\bIND\s*(NAME|ID|N)\b.*", re.I | re.S)
_FIELD_RE = re.compile(r"\b[A-Za-z]+\s*:\s*\S*")


def _bank_form(text: str) -> str:
    """A word as a bank line spells it: accents dropped (NFKD, combining
    marks removed), lowercased."""
    return "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c)).lower()


# an apostrophe or hyphen inside a name, which a bank line drops
_NAME_JOIN_RE = re.compile(r"['\u2019\u02bc\-\u2010\u2011]")


def member_words(conn) -> frozenset[str]:
    """The first and last names of the people the household entered (a
    business's members) in a bank line's form (`_bank_form`): each part,
    and a name joined across an apostrophe or hyphen as one word too
    ("O'Brien" as OBRIEN, "Mary-Kate" as MARYKATE): what a row never
    names as an employer."""
    out: set[str] = set()
    for r in conn.execute("SELECT member_name FROM entity_membership"):
        for token in _bank_form(r["member_name"] or "").split():
            parts = re.findall(r"[^\W\d_]+", token)
            out.update(parts)
            joined = "".join(re.findall(r"[^\W\d_]+",
                                        _NAME_JOIN_RE.sub("", token)))
            if joined:
                out.add(joined)
    return frozenset(out)


def employer_words(shown: str, common: set[str], others: set[str],
                   payee: str | None, deposits: int,
                   names: frozenset[str] = frozenset()) -> str | None:
    """Which employer one of a payer's several series pays for, in the
    bank's own spelling and order (specs/business-books.md, "Rows name the
    employers"): the words of the description the row prints (`shown`,
    the same 80 characters) that all its deposits carry (`common`) and
    none of the payer's other series carries (`others`, every word any
    of them all carry), leaving out the payer's own name, payroll words,
    a household member's names (`names`, `member_words`) and a bank
    line's fields — the person paid and their id, and any "LABEL:"
    field's value. A series of one deposit names nothing: its words may
    be that one check's reference. The function cannot tell a name from
    an employer, so it names only what is stable and distinguishing.
    None when nothing is left."""
    from . import budget
    if deposits < 2:
        return None
    names = {_bank_form(w) for w in names}
    own = {w for w in common - others - set(budget._match_words(payee or ""))
           if _bank_form(w) not in names}
    text = _FIELD_RE.sub(" ", _PERSON_FIELDS_RE.sub("", shown or ""))
    payroll = [m.span() for m in PAYROLL_RE.finditer(text)]
    out: list[str] = []
    for m in re.finditer(r"[A-Za-z]+", text):
        word = m.group()
        if (word.lower() in own and word not in out
                and not any(a <= m.start() < b for a, b in payroll)):
            out.append(word)
    return " ".join(out)[:EMPLOYER_MAX].strip() or None


def deposit_people(conn, years, today: dt.date, *,
                   memo: dict | None = None) -> dict[str, str]:
    """{deposit id: answer} for the posted paycheck deposits dated in
    `years` that a stored answer covers: whose pay each one was said to
    be ("primary", "spouse", "joint" or "no"). The same series, lineage
    and covering rule `received` counts by (`deposit_answers`), cut to
    one answer per deposit: a deposit is answered by the reading of the
    year of its own date, the year whose wage figure counts it. A
    household with no stored answer reads nothing. Never writes."""
    from . import budget
    memo = {} if memo is None else memo
    out: dict[str, str] = {}
    stored = lineage = None
    for year in sorted(set(years)):
        key = f"people.year.{year}"
        if key not in memo:
            if stored is None:
                stored = ss_stored(budget.load_config(conn))
            got = (_year_series(conn, year, today, memo=memo)
                   if stored else None)
            answered: dict[str, str] = {}
            if got is not None:
                series, _paid, start, end = got
                if lineage is None:
                    lineage = Lineage.read(conn)
                answers = resolve_ss(stored, _streams(series), lineage)
                for k, sr in series.items():
                    said = deposit_answers(answers, {}, k, sr["members"])
                    for m, ans in said.items():
                        for tid, d in sr["ids"].get(m, ()):
                            if start <= d <= end:
                                answered[tid] = ans
            memo[key] = answered
        out.update(memo[key])
    return out


def received(conn, person: str, year: int, today: dt.date, *,
             people_words: bool = False,
             memo: dict | None = None) -> dict:
    """THE figure for a person's job pay with Social Security withheld
    received so far in `year` (specs/business-books.md, "This year's pay
    with Social Security withheld"). Counted only from a paycheck series
    (`deposit_key`) the household answered as `person`'s
    (`series_answer`, over `resolve_ss`), and of it only the deposits an
    answer covers (`deposit_answers`): its regular checks (`_one_series`), posted, dated
    January 1 to `today` — never projected forward — less what was paid
    back to the same payer into the same account in that window (a
    reversed paycheck: a transfer or payment back, never a purchase at
    the employer — `reporting.payer_flows_between`), floored at 0. A series answered "no", not asked,
    or with a problem counts for nobody.

    Returns {total, series (how many counted), problems: [{key, name,
    problem}] of the person's answered series, listed: every paycheck
    series that paid in the year, [{key, name, employer, description, account,
    cadence, typical, answer, suggested, problem, uncovered (the year's
    deposits of an answered row no answer covers)}], largest first,
    uncovered (that count over the person's rows)}. With `people_words`
    (a household read by person) each row's answers include "two
    people's pay"; "joint" counts for nobody, like "no"."""
    from . import budget
    cfg = budget.load_config(conn)
    out = {"total": 0.0, "series": 0, "problems": [], "listed": [],
           "weekly": False, "uncovered": 0}
    got = _year_series(conn, year, today, memo=memo)
    if got is None:
        return out
    series, paid, start, end = got
    answers = resolve_ss(ss_stored(cfg), _streams(series), Lineage.read(conn))
    covers: dict[str, frozenset] = {}
    names = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM accounts").fetchall()}
    back: dict[tuple, float] = {}
    for r in paid:
        if r["date"] >= start and not r["pending"]:
            kk = (payer_key(r["payee"]), r["account_id"])
            back[kk] = back.get(kk, 0.0) + float(r["amt"] or 0)
    total = 0.0
    for k, sr in sorted(series.items(),
                        key=lambda kv: (-kv[1]["this_year"], kv[0])):
        if sr["this_year"] <= 0:
            continue
        look = _one_series(sr["rows"])
        weekly = (look["gap"] is not None
                  and look["gap"] < WEEKLY_BELOW_DAYS)
        said = deposit_answers(answers, covers, k, sr["members"])
        answer = series_answer(answers, covers, k, sr["members"])
        # the year's deposits of an answered row that no answer covers:
        # not counted, and said beside the figure
        uncovered = 0 if answer is None else sum(
            1 for m, rows in sr["members"].items() if m not in said
            for d, _a in rows if start <= d <= end)
        question, labels = (ANSWER_WORDS_PEOPLE if people_words
                            else ANSWER_WORDS)[weekly]
        if answer == "joint" and "joint" not in labels:
            # a stored answer's own word is always listed
            labels = {**labels, "joint": JOINT_WORDS[weekly]}
        views = _descriptions(sr)
        waiting = (_waiting(sr, said, start, end) if uncovered
                   else {"uncovered_descriptions": [],
                         "uncovered_members": []})
        note, action = _waiting_words(uncovered)
        out["listed"].append({
            "question": question,
            "answers": [{"value": v, "label": t} for v, t in labels.items()],
            "key": k, "name": sr["payee"], "employer": None,
            "description": sr["description"],
            "account": names.get(sr["account_id"]),
            "cadence": (_cadence_words(look["gap"])
                        if look["gap"] is not None else None),
            "typical": look["typical"], "answer": answer,
            # the aggregator tagged it as income that is not wages
            "suggested": ("no" if sr["tags"] & NOT_WAGES_TAGS
                          and WAGES_TAG not in sr["tags"] else None),
            "problem": look["problem"], "uncovered": uncovered,
            "uncovered_note": note, "uncovered_action": action,
            **waiting,
            # what each view of the row lists, and the members its answer
            # is for: the post names them back, so a member the person
            # was not shown, or that joined after the tab loaded, is not
            # answered
            **views})
        if answer != person:
            continue
        out["uncovered"] += uncovered
        if look["problem"]:
            out["problems"].append({"key": k, "name": sr["payee"],
                                    "problem": look["problem"]})
            continue
        # a regular check of the folded deposits counts only when an
        # answer covers its own key
        mine = {(d, a) for m, rows in sr["members"].items() if m in said
                for d, a in rows}
        got = sum(a for d, a in look["regular"]
                  if start <= d <= end and (d, a) in mine)
        got -= back.pop((payer_key(sr["payee"]), sr["account_id"]), 0.0)
        total += max(0.0, got)
        out["series"] += 1
        out["weekly"] = out["weekly"] or weekly
    # a payer with several series (a payroll processor paying two
    # employers) names on each row what its descriptions say that the
    # payer's other series do not
    by_payer: dict[str, list[dict]] = {}
    for row in out["listed"]:
        by_payer.setdefault(payer_key(row["name"]), []).append(row)
    names = None
    for rows in by_payer.values():
        if len(rows) < 2:
            continue
        if names is None:
            names = member_words(conn)
        for row in rows:
            sr = series[row["key"]]
            others = set().union(*(series[r["key"]]["common"] for r in rows
                                   if r is not row))
            row["employer"] = employer_words(sr["description"] or "",
                                             sr["common"], others,
                                             sr["payee"], len(sr["rows"]),
                                             names)
    out["listed"] = out["listed"][:20]
    out["total"] = round(total, 2)
    return out
