"""Business books: flags, entities and their members, equity, the books
and the P&L, compliance, the self-employment figures (estimated tax,
balance sheet, mileage, 1099 vendors), and assigning accounts and rows to
an entity (web/api_business.py)."""

from __future__ import annotations

from typing import Literal

from . import Shape
from .people import WagesByPerson


class BizRow(Shape):
    id: str
    date: str
    amount: float
    pending: int
    payee: str
    category: str
    note: str | None
    flagged_at: str
    account: str | None


class BizData(Shape):
    """GET /api/business: rows flagged as business expenses."""
    rows: list[BizRow]
    total: float
    count: int
    years: list[int]


class EntityMember(Shape):
    id: str
    member_name: str
    ownership_pct: float | None
    is_manager: bool
    is_household: bool
    """the member this household is: at most one per business"""


class Capital(Shape):
    contributions: float
    paid_personally: float = 0.0
    """the part of `contributions` that is business costs paid on a
    personal card or account, counted as money the owner put in"""
    draws: float
    distributions: float
    reimbursements: float
    net_income: float
    movements_balance: float
    capital_balance: float
    household_share_pct: float | None
    household_capital: float | None
    questions: int = 0
    """owner transfers waiting for the person to say whether a movement
    recorded by hand is the same money; the figures already count each
    such pair once"""
    withdrawn: int = 0
    """records of owner money left out of capital because the bank
    withdrew their transfer; no question asks about them"""
    withdrawn_note: str | None = None
    """the sentence the page and the phone print beside the questions
    while `withdrawn` is not zero: what settles them; null when none"""
    principal_note: str | None = None
    """the sentence printed beside the balance while its net income counts
    loan payments whole, principal included; null when it does not"""


class OwnerOption(Shape):
    value: Literal["primary", "spouse", "unknown"]
    label: str


class Entity(Shape):
    """A business entity; the detail read adds its members and capital."""
    id: str
    name: str
    structure: str
    state: str | None
    formation_date: str | None
    business_start_date: str | None
    ein_last4: str | None
    registered_agent: str | None
    fiscal_year_end: str | None
    status: str
    home_office_sqft: float | None
    income_tax_rate: float | None
    tax_reserve_account_id: str | None
    """the account it keeps its tax money in; null = not nominated"""
    archived_at: str | None
    owner: Literal["primary", "spouse", "unknown"] = "unknown"
    """whose business it is: whose W-2 Social Security wages close its
    self-employment wage base ("unknown" nets none, so the estimate may
    read high)"""
    owner_options: list[OwnerOption] = []
    """the choices for `owner` with the labels the pickers print, in
    order"""
    created_at: str
    updated_at: str
    members: list[EntityMember] = []
    capital: Capital | None = None


class Entities(Shape):
    entities: list[Entity]


class EntityInput(Shape):
    """POST (create) and PATCH (update) /api/business/entities; a key left
    out of an update keeps its value. The EIN is stored encrypted and read
    back only as its last four."""
    name: str | None = None
    structure: str | None = None
    state: str | None = None
    formation_date: str | None = None
    business_start_date: str | None = None
    ein: str | None = None
    registered_agent: str | None = None
    fiscal_year_end: str | None = None
    home_office_sqft: float | str | None = None
    income_tax_rate: float | str | None = None
    tax_reserve_account_id: str | None = None
    owner: Literal["primary", "spouse", "unknown"] | None = None
    """whose business it is; left out of an update, it keeps its value"""


class EntityCreate(Shape):
    name: str
    structure: str
    state: str | None = None
    formation_date: str | None = None
    business_start_date: str | None = None
    ein: str | None = None
    registered_agent: str | None = None
    fiscal_year_end: str | None = None
    owner: Literal["primary", "spouse", "unknown"] | None = None


class EntityStatus(Shape):
    status: str


class Counts(Shape):
    members: int
    equity_movements: int
    compliance_obligations: int
    mileage_trips: int
    vendors_1099: int


class Detached(Shape):
    accounts: int
    transactions: int


class EntityDeleteImpact(Shape):
    """What deleting forever would destroy, and what would go back to
    personal."""
    id: str
    name: str
    destroyed: Counts
    detached: Detached


class EntityDeleteForever(Shape):
    name: str
    """typed back as the confirmation"""


class EntityDeleted(EntityDeleteImpact):
    ok: Literal[True]


class MemberInput(Shape):
    member_name: str | None = None
    ownership_pct: float | str | None = None
    is_manager: bool | None = None
    is_household: bool | None = None


class OwnerPairing(Shape):
    """A movement recorded by hand, with no transaction linked, and an
    owner transfer of the same direction and amount dated within a few
    days: taken to be the same money until the person answers."""
    state: Literal["covers", "repeats"]
    """covers: the transfer has no movement recorded, and this one is
    taken to be its record; repeats: the transfer is already recorded by
    another movement (`recorded_kind`), which is left out of the figures
    while this one is counted"""
    txn_id: str
    """the transfer"""
    date: str | None
    """the transfer's date"""
    amount: float
    """the transfer's amount, positive"""
    recorded_kind: str | None = None
    """repeats: the kind of the movement already recorded for the
    transfer"""
    recorded_id: str | None = None
    """repeats: that movement's id; the answer sends it back, so a page
    that saw another record is refused"""
    recorded_confirmed: bool = False
    """repeats: that record is the person's own earlier answer. It is
    kept and counted; "same" removes THIS movement, which is the one left
    out until answered"""
    movement_id: str
    """the movement recorded by hand"""


class EquityMovement(Shape):
    id: str
    entity_id: str
    kind: str
    amount: float
    date: str | None
    member_id: str | None
    txn_id: str | None
    form: str | None
    note: str | None
    stands_alone: bool = False
    """the person answered about this movement recorded by hand: with no
    transaction linked, it is other money than any owner transfer; linked,
    it is that transfer's record. Either way it is never asked about
    again"""
    pairing: OwnerPairing | None = None
    """the owner transfer this movement is taken to be, as a question for
    the person, or null"""
    not_counted: str | None = None
    """why the capital figures leave this movement out, as a sentence to
    show under it, or null when they count it: its transfer was withdrawn
    by the bank, or was withdrawn and has since left the ledger — then
    it counts only once the person answers that a matching transfer is
    the same money, and says so. A movement that counts while a pairing
    question waits carries none"""


class PairingAnswer(Shape):
    """POST …/equity/{movement id}/pairing: whether the movement recorded
    by hand is the same money as the transfer."""
    txn_id: str
    expect: Literal["covers", "repeats"]
    """the state the person was shown; anything else now answers 409"""
    answer: Literal["same", "separate"]
    recorded_id: str | None = None
    """repeats: the `recorded_id` of the question the person was shown;
    another record on the transfer now answers 409. A client that sends
    none is answered against the record there now"""


class PairingAnswered(Shape):
    movement: EquityMovement
    """the movement recorded by hand, as it now stands"""
    removed: str | None = None
    """same, on a repeats pair: the movement now deleted — the one
    recorded from the transfer, or this one when the transfer's record
    is an earlier answer (then `movement` is that record)"""
    recorded: EquityMovement | None = None
    """separate, on a covers pair: the transfer's own record, written now,
    or null when another movement recorded by hand is now taken to be it"""
    pairing: OwnerPairing | None = None
    """separate, on a covers pair: that other movement's question"""


class OwnerCover(Shape):
    kind: Literal["contribution", "draw", "distribution"]
    date: str
    """the movement's date"""
    amount: float | None = None
    """the movement's amount"""
    movement_id: str | None = None
    """the movement recorded by hand: the transfer's row asks whether it
    is the same money"""


class OwnerRepeat(Shape):
    movement_id: str
    """the movement recorded by hand that repeats the transfer"""
    recorded_id: str
    """the movement recorded for the transfer"""
    confirmed: bool = False
    """the record is the person's own earlier answer: it is kept, and
    the repeating movement is the one left out until answered"""


class OwnerTransfer(Shape):
    txn_id: str
    date: str | None
    amount: float
    """the ledger's sign: negative is money into the business"""
    payee: str
    role: Literal["owner_in", "owner_out"]
    owner_recorded: str | None
    """the movement already recorded for it, or null"""
    owner_covered: OwnerCover | None = None
    """the movement recorded by hand, with no transaction linked, that is
    taken to be this transfer's record (same amount, within a few days):
    the clients ask whether it is the same money and offer nothing to
    record; null when none is"""
    owner_repeated: OwnerRepeat | None = None
    """a recorded transfer that a movement recorded by hand repeats, or
    null"""
    offer: Literal["contribution", "draw"]
    """what recording it writes"""


class EquityPage(Shape):
    movements: list[EquityMovement]
    capital: Capital
    owner_transfers: list[OwnerTransfer] = []
    """owner money moved in or out on the business's accounts, newest
    first, each offered as a contribution or a draw"""


class EquityInput(Shape):
    kind: str
    amount: float | str
    date: str
    member_id: str | None = None
    form: str | None = None
    note: str | None = None


class OwnerTransferInput(Shape):
    txn_id: str
    """an owner transfer on a business account (role owner_in / owner_out)"""


class EquityReimburse(Shape):
    txn_id: str
    mode: Literal["contribute", "reimburse"]
    member_id: str | None = None


class UnlinkedMovement(EquityMovement):
    entity_name: str


class UnlinkedMovements(Shape):
    """GET /api/doctor/unlinked-movements: equity movements whose
    transaction is gone."""
    movements: list[UnlinkedMovement]


class FlagsImported(Shape):
    ok: Literal[True]
    moved: int


class LineSuggestion(Shape):
    txn_id: str
    date: str | None
    amount: float
    payee: str
    category: str | None
    suggested_line: str | None
    source: Literal["merchant", "kind", "category"] | None
    """merchant: the owner's own earlier line for this merchant; kind: the
    built-in list of business kinds; category is no longer sent"""
    suggested_bucket: str
    kind_label: str | None = None
    """the business kind that matched when `source` is kind ("software
    and hosting")"""


class LineSuggestions(Shape):
    """GET …/suggestions: proposed Schedule C lines for a person to
    confirm; `unclassified` is the true total (the list is capped)."""
    lines: list[str]
    suggestions: list[LineSuggestion]
    unclassified: int


class ReturnedPayment(Shape):
    """One loan payment (or part of it) a refund gives back."""
    txn_id: str
    amount: float
    """how much of the payment came back"""
    cost_amount: float
    """how much of its cost that reverses (zero or negative)"""


class BizTxn(Shape):
    id: str
    date: str | None
    amount: float
    net_amount: float | None
    """net of partial reimbursement links: what the P&L counts"""
    payee: str
    merchant_logo: str | None
    category: str | None
    cat_detailed: str | None
    cat_original: str | None
    note: str | None
    partly_claimed: bool | None
    bucket: str | None
    sched_c_line: str | None
    effective_bucket: str | None
    role: Literal["cost", "revenue", "refund", "owner_in", "owner_out",
                  "owner_side", "internal", "card_payment",
                  "owner_tax", "loan_in"] | None = None
    """what the row is on the books (books.row_roles): the Books list shows
    `cost` rows; owner_in / owner_out are offered as a contribution / draw"""
    paid_personally: bool = False
    """the row sits on an account that is not the business's"""
    owner_recorded: str | None = None
    """the equity movement recorded for this row, if any (contribution,
    draw, distribution, reimbursement)"""
    owner_recorded_id: str | None = None
    """the id of the movement in `owner_recorded`"""
    owner_covered: OwnerCover | None = None
    """on an owner transfer: the movement recorded by hand taken to be
    its record (books.cover_owner_transfers), or null"""
    owner_repeated: OwnerRepeat | None = None
    """on a recorded owner transfer: the movement recorded by hand that
    repeats it, or null"""
    counted_line: str | None = None
    """the Schedule C line an operating cost or refund counts on in
    `operating_by_line`, or that total's key for a row with no line; null
    on every other row"""
    ledger_line: str | None = None
    """what the downloads print in their Schedule C line column"""
    account_id: str | None = None
    undecided: bool = False
    """a cost that still needs its Schedule C decision — no class, or
    operating with no line — exactly the rows the Overview counts as
    unclassified; a row with no class still counts in `effective_bucket`,
    and the clients say that bucket was not chosen"""
    cost_amount: float | None = None
    """how much of a cost the P&L counts (negative: how much a refund
    reverses); null on a row that is neither"""
    loan_payment: bool = False
    """a cost that is a payment on a loan: the row takes an interest
    amount (TxnClass.interest_amount)"""
    interest_amount: float | None = None
    """the interest the person entered for this payment; null: not said"""
    principal_amount: float | None = None
    """the rest of a payment whose interest was entered, which is no cost;
    null when it was not"""
    includes_principal: bool = False
    """a loan payment counted whole because its interest was not entered"""
    returned_payments: list[ReturnedPayment] | None = None
    """on a refund that is loan payments coming back: which, latest first"""
    unmatched_return: float | None = None
    """the part of a returned loan payment that no payment in the books has
    room for, taken off in full (in `cost_amount`)"""
    unfiled_return: bool = False
    """a refund that equals a loan payment and may be it coming back, but
    is not filed as one: taken off in full, and `principal_note` asks"""


class BizTxns(Shape):
    transactions: list[BizTxn]
    total: int = 0
    limit: int = 0
    offset: int = 0


class TxnClass(Shape):
    bucket: str | None = None
    sched_c_line: str | None = None
    note: str | None = None
    interest_amount: float | str | None = None
    """the interest part of a loan payment, 0 to its amount; null or ""
    forgets it, absent keeps it. The stored bucket then stays, and a row
    with no line lands on Interest"""


class PrincipalUnknown(Shape):
    """books.principal_unknown: the loan payments a figure counts whole,
    principal included, because nobody has entered their interest; net of
    the ones that came back."""
    amount: float
    """in operating expenses"""
    count: int
    capitalized_amount: float
    """in organizational and start-up costs"""
    unmatched_returns: float
    """returned loan payments with no payment in the books to match, taken
    off in full"""
    unfiled_returns: float = 0.0
    """refunds that equal a loan payment but are not filed as one, taken
    off in full"""


class Deduction(Shape):
    total: float
    immediate: float
    amortizable: float
    monthly_amortization: float
    amortization_this_year: float = 0.0
    deductible_this_year: float = 0.0
    begins: str | None = None


class PeriodProfit(Shape):
    """books.period_profit: a period's operating profit by the P&L's
    rules."""
    period: str
    net_operating: float
    principal_unknown: PrincipalUnknown | None = None
    """the loan payments this figure counts whole; null when none"""
    principal_note: str | None = None
    """the sentence that says so, which the clients print beside the figure
    exactly as sent; null when none"""


class EntityCash(Shape):
    """books.entity_cash: the business's bank balances, a linked backup
    and a hidden account out."""
    total: float
    accounts: int
    """How many of the business's accounts count (every kind)."""


class Pnl(Shape):
    year: int | None
    revenue: float
    operating_expenses: float
    operating_by_line: dict[str, float]
    net_operating: float
    vehicle_expenses: float
    estimated_tax_paid: float
    organizational: float
    startup_195: float
    organizational_deduction: Deduction
    startup_deduction: Deduction
    principal_unknown: PrincipalUnknown | None = None
    """the loan payments this figure counts whole; null when none"""
    principal_note: str | None = None
    """the sentence that says so, which the clients print beside the figure
    exactly as sent; null when none"""
    capital: Capital
    this_month: PeriodProfit
    """The household's current month, by the same rules."""
    cash: EntityCash
    """The cash in the business."""


class Obligation(Shape):
    """A filing or fee due; the ones the state's rules supply have no
    id (they cannot be deleted)."""
    title: str
    due: str
    fee: float | None
    url: str | None
    note: str | None
    source: str
    recurrence: str
    id: str = ""


class Obligations(Shape):
    obligations: list[Obligation]


class ObligationInput(Shape):
    title: str
    due_date: str
    fee: float | str | None = None
    url: str | None = None
    note: str | None = None
    recurrence: str | None = None


class Created(Shape):
    id: str


class MemberShare(Shape):
    member_name: str
    ownership_pct: float
    is_household: bool
    share_of_profit: float
    se_tax: float


class HouseholdShare(MemberShare):
    income_tax: float | None
    total: float


class ReserveAccount(Shape):
    id: str
    name: str | None
    mask: str | None


class TaxSetAside(Shape):
    """selfemploy.tax_set_aside: the "Set aside for tax" card, on the
    estimate's footing."""
    still_due: float
    paid: float
    rate_of_profit: int | None
    held: float
    account: ReserveAccount | None
    stale: bool
    covered: int
    """Whole dollars: the printed held less the printed still to pay;
    negative is short."""
    nothing_owed: str | None = None
    """The card's words after "$X set aside — " when nothing is owed
    (selfemploy.nothing_owed_words): the estimate is $0, no payment is
    due and this page estimates every tax the profit could owe. Null
    otherwise, when a $0 card says only what is set aside."""


class SeriesAnswerWord(Shape):
    value: Literal["primary", "spouse", "no", "joint"]
    label: str


class SeriesDescription(Shape):
    text: str
    """a bank description as the row prints it: a card number cut to its
    last four, the first 80 characters"""
    count: int
    """how many of the row's deposits carry it"""


class SeriesHolders(Shape):
    primary: str
    spouse: str


class PaycheckSeries(Shape):
    """One paycheck series of the year: a payer's deposits into one
    account under one bank description (paychecks.deposit_key)."""
    key: str
    holders: SeriesHolders | None = None
    """the Income page's by-person list only: who holds each role over
    this series' own deposits, in the server's words ("Sam", "Alex until
    06/30/2026, Sam from 07/01/2026", "not set — Shared")"""
    """what POST /api/business/paycheck-series takes"""
    question: str = ""
    """the question the clients print for this series, as sent: a series
    paid every week is asked whether ALL of it is one person's"""
    answers: list[SeriesAnswerWord] = []
    """the answers the clients offer, in order, with their words"""
    name: str | None
    """the payer as the income list names it"""
    employer: str | None = None
    """when the payer has more than one series of the year (a payroll
    processor paying two employers): the words of the description this
    row prints that the payer's other series do not share, a bank line's
    name and id fields left out, which the clients print after the
    payer; null when the descriptions cannot tell them apart"""
    description: str | None
    """the bank's description of its deposits, a card number cut to its
    last four: printed under the payer, so two employers paid through one
    processor are told apart"""
    account: str | None
    """the account they land in"""
    cadence: str | None
    """"every two weeks", "every month", …; null when no regular cadence"""
    typical: float | None
    """the usual check"""
    answer: Literal["primary", "spouse", "no", "joint"] | None
    """the household's answer: that person's job pay with Social Security
    withheld, or not wages with Social Security withheld; null when not
    asked yet"""
    suggested: Literal["no"] | None = None
    """"no" when the bank tags the deposits as a pension, benefits or a
    refund: the clients preselect it"""
    problem: Literal["two_people", "irregular"] | None = None
    """why a series answered as a person's still counts nothing"""
    uncovered: int = 0
    """this year's checks of an answered series that no answer covers
    (they joined it since it was answered): not counted; said beside
    the answer (`uncovered_note`), or, from a server that sends no
    note, the clients show the picker as not answered"""
    uncovered_note: str | None = None
    """the server's words for `uncovered` beside an answered row ("2 more
    checks under this pay are not counted yet"), printed as sent; null
    when nothing waits. The clients then keep the row's answer showing
    (its covered checks still count)"""
    uncovered_action: str | None = None
    """the button beside `uncovered_note` ("Count them too"): the
    clients first list `uncovered_descriptions` under the note, then it
    posts the row's answer again for the members the row shows and
    `uncovered_members`. The same answer posted again only adds
    members, so a shorter view never takes coverage back"""
    uncovered_descriptions: list[SeriesDescription] = []
    """the lines of a grouped row whose checks of the year wait (as far
    as "show all" lists them), each with how many of the year's checks
    wait under it: what a client shows before "Count them too" covers
    them; empty when nothing waits"""
    uncovered_members: list[str] = []
    """the member keys of `uncovered_descriptions`, which "Count them
    too" posts beside the members the row shows"""
    descriptions: list[SeriesDescription] = []
    """a grouped row's descriptions, one line per description the
    normalising tells apart (a trace number does not), the largest first
    (at most 12), which the clients print in place of `description` so
    a person sees each check they answer for; empty for a row that did
    not group"""
    descriptions_more: str | None = None
    """the words for the descriptions the list left out ("and 3 more
    descriptions, 4 checks"); null when none were"""
    descriptions_rest: list[SeriesDescription] = []
    """the descriptions past the first 12, which a client lists when the
    person asks to see all of them (at most 88 more)"""
    descriptions_hidden: str | None = None
    """the words for any description past `descriptions_rest`; null when
    "show all" lists every one"""
    members: list[str] = []
    """the member keys the first view shows: those of the lines in
    `descriptions`. A client that shows that view sends
    them back with the answer, which then covers only those (a check
    under a description not listed, or that joined after the list
    loaded, waits); empty for a row that did not group"""
    members_all: list[str] = []
    """the same for the view with `descriptions_rest` listed too: what a
    client sends once it shows all of them"""


class PaycheckSeriesAnswer(Shape):
    """POST /api/business/paycheck-series: whether one paycheck series is
    a person's job pay with Social Security withheld."""
    key: str
    """the series' key, as `paycheck_series` sends it"""
    answer: Literal["primary", "spouse", "no", "joint", "none"]
    """that person's job pay with Social Security withheld; "no": not
    wages with Social Security withheld; "joint": two people's pay in one
    deposit; "none" forgets the answer"""
    year: int | None = None
    """the year whose list showed the series (the Income page's by-person
    view shows past years); absent, this year"""
    members: list[str] | None = None
    """a grouped row's `members` as the list showed them: the answer
    covers those still in the row; absent, every member it has now"""


class PaycheckSeriesAnswered(Shape):
    ok: Literal[True]
    key: str
    answer: Literal["primary", "spouse", "no", "joint"] | None


class EstimatedTax(Shape):
    year: int
    wages_by_person: WagesByPerson | None = None
    """the year's wages by person, for a household of two or more people:
    its W-2 wages, or in the year in progress the pay each role has
    received so far"""
    startup_label: str = "start-up costs"
    """what `startup_deduction` is made of: "organizational costs",
    "start-up costs" or both"""
    profit_before_floor: float | None = None
    """net profit less the deductions the line prints, before the floor at
    0 that makes `taxable_profit`: negative is a loss, which the clients
    print as one rather than "= $0" """
    loss_note: str | None = None
    """the sentence under a year that ends in a loss: whose return the
    loss lands on"""
    net_profit: float
    covered_profit: float
    covered_tax_paid: float
    mileage_deduction: float
    mileage_logged: float
    vehicle_method: Literal["standard_mileage", "actual"] | None
    vehicle_expenses_added_back: float
    home_office_deduction: float
    startup_deduction: float
    taxable_profit: float
    se_tax: float
    se_tax_applies: bool
    ss_wages_note: str | None = None
    """the sentence printed under the self-employment tax line, exactly as
    sent: whose W-2 wages the Social Security part was figured after (and
    whose business that assumes) and how much of the wage base they left,
    or that W-2 wages the app cannot tell to be the owner's were not
    counted so the estimate may be high; null when no W-2 wages for the
    year are on file"""
    ss_wages_source: Literal["w2", "paychecks"] | None = None
    """where the Social Security wages the estimate starts after came
    from: the year's confirmed W-2s, or (the year in progress, no W-2
    yet) the regular checks received so far from series the household
    said are the owner's job pay with Social Security withheld; null when
    none are counted"""
    paycheck_series: list[PaycheckSeries] = []
    """this year's paycheck series and the household's answer on each,
    while their pay is what the estimate would count (the year in
    progress, no confirmed W-2): the clients ask about each one not yet
    answered, and let an answer be changed"""
    structure: str | None
    covers: Literal["owner", "all_members", "household"]
    household: HouseholdShare | None
    household_unavailable: Literal["s_corp", "shares_incomplete",
                                   "none_marked"] | None
    business_total: float | None
    members: list[MemberShare]
    income_tax_rate: float | None
    income_tax: float | None
    total_estimated: float
    annualized: bool
    annualized_taxable_profit: float
    annualized_total: float
    quarterly: float
    basis: Literal["projected", "prior_year", "year"]
    estimated_tax_paid: float
    next_deadline: str | None
    next_payment: float | None
    deadlines: list[str]
    set_aside: TaxSetAside
    principal_unknown: PrincipalUnknown | None = None
    """the loan payments this figure counts whole; null when none"""
    principal_note: str | None = None
    """the sentence that says so, which the clients print beside the figure
    exactly as sent; null when none"""


class NamedAmount(Shape):
    name: str
    amount: float


class BalanceSheet(Shape):
    assets: list[NamedAmount]
    liabilities: list[NamedAmount]
    total_assets: float
    total_liabilities: float
    net: float
    capital_account: float
    household_share_pct: float | None
    household_capital: float | None
    capital_gap: float = 0.0
    """net less the capital account"""
    reconcile: list[str] = []
    """why capital and net assets differ, in the sentences every surface
    prints"""
    questions: int = 0
    """owner transfers waiting for the person to say whether a movement
    recorded by hand is the same money (Capital.questions)"""
    principal_note: str | None = None
    """Capital.principal_note, printed beside the capital account"""


class MileageTrip(Shape):
    id: str
    date: str | None
    miles: float
    purpose: str | None
    note: str | None


class RateMiles(Shape):
    rate: float
    miles: float


class MileageSummary(Shape):
    year: int
    miles: float
    rate: float
    rates: list[RateMiles]
    deduction: float


class Mileage(Shape):
    trips: list[MileageTrip]
    summary: MileageSummary


class TripInput(Shape):
    date: str
    miles: float | str
    purpose: str | None = None
    note: str | None = None


class Vendor(Shape):
    merchant: str
    paid: float
    paid_by_card: float
    reportable: bool
    tin_last4: str | None
    needs_1099: bool


class Vendors(Shape):
    vendors: list[Vendor]
    threshold: float


class VendorMark(Shape):
    """Left out, `reportable` is true and the TIN on file is kept; a TIN
    sent ("" or null clears it) keeps only its digits, and sent alone it
    leaves the mark on file as it is."""
    merchant: str
    reportable: bool | None = None
    tin_last4: str | int | None = None


class BusinessSummary(Shape):
    entities: list[Entity]
    flagged_unassigned: int
    combined: bool


class Combine(Shape):
    on: bool


class Combined(Shape):
    combined: bool


class EntityAssign(Shape):
    """null takes it back to personal."""
    entity_id: str | None = None


class AccountEntityAssign(EntityAssign):
    """`move` true takes the account out of the business that has it now;
    without it, an account another business has is refused (409)."""
    move: bool = False


class AccountEntitySet(Shape):
    ok: Literal[True]
    account_id: str
    entity_id: str | None


class TxnEntitySet(Shape):
    ok: Literal[True]
    txn_id: str
    entity_id: str | None
