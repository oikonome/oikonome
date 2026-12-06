"""The people of a household, whom its money is for (web/api_people.py,
specs/person-attribution.md)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from . import Shape


class Person(Shape):
    """One person of the household. Shared is never a person."""
    id: str
    name: str
    colour: str
    """#rrggbb"""
    sort: int
    archived: bool
    """archived people keep their figures and are offered for nothing new"""


class PeopleRoles(Shape):
    """Which person holds each tax role on the household's today, archived
    included: a person's id, or null for no one."""
    primary: str | None = None
    spouse: str | None = None


class RolePeriod(Shape):
    """One period of a role: from `from` (the start of history, or an ISO
    date) until the next period starts, the holder is `member` (null: no
    one). A role first held from a date opens with its never-set part as
    a period of its own."""
    from_: str = Field(alias="from")
    """"start" or an ISO date"""
    member: str | None
    archived: bool


class RoleTimelines(Shape):
    primary: list[RolePeriod]
    spouse: list[RolePeriod]


class RoleVersions(Shape):
    """Each role's version as shown: sent back as `seen` on a change, so a
    change made on a stale page is refused. An empty role's is "none"."""
    primary: str
    spouse: str


class PeopleBounds(Shape):
    name_max: int
    live_max: int


class PeopleOpen(Shape):
    """What is still to be answered while by person is shown: accounts
    with no person yet (never answered — Shared on purpose is an answer),
    and card users not named yet."""
    accounts: int
    card_users: int = 0


class People(Shape):
    """GET /api/people: the people (live first, in their order; archived
    after), the two tax roles, the colours new people are given in turn,
    and the bounds the doors hold to. `shown` is whether anything by
    person is shown: the household lists two or more active people. A
    reply without it (an older server) reads as false. `open`, sent only
    while shown, counts what the short setup would still ask."""
    people: list[Person]
    roles: PeopleRoles
    role_timeline: RoleTimelines | None = None
    """each role's periods in date order; an empty role lists none"""
    role_version: RoleVersions | None = None
    roles_set: list[Literal["primary", "spouse"]] | None = None
    """the roles some period names someone in"""
    shown: bool = False
    open: PeopleOpen | None = None
    palette: list[str]
    bounds: PeopleBounds


class PersonAdd(Shape):
    """POST /api/people. Without a colour the next palette colour no live
    person uses is given."""
    name: str
    colour: str | None = None


class PersonEdit(Shape):
    """POST /api/people/{id}; a field left out is left as it was."""
    name: str | None = None
    colour: str | None = None


class PeopleOrder(Shape):
    """POST /api/people/order: every live person's id once, in the new
    order."""
    ids: list[str]


class PersonSaved(Shape):
    ok: Literal[True]
    person: Person
    setup: bool = False
    """true only on the add that made the second active person: the
    client opens the short setup. A reply without it reads as false."""


class PeopleSaved(People):
    """The whole list again, after a change that moves several people."""
    ok: Literal[True]


class PeopleRoleSet(Shape):
    """POST /api/people/roles, one of three bodies, each one request:

    - a step on one role: `role`, `seen`, and either `member` (from
      `from` until the role's next period start, the holder is `member`;
      `from` left out is the period holding today, "start" the opening
      one) or `to` (the move dated `from` starts on `to` instead);
    - a swap: `swap_from` ("start" or a date), `seen_primary` and
      `seen_spouse` — both holders exchanged from that day on;
    - the older form, `primary` and/or `spouse` and no `role`: each role
      whose value differs from today's holder is given to it from the
      period holding today.

    `dry_run` checks the change and saves nothing."""
    role: Literal["primary", "spouse"] | None = None
    member: str | None = None
    """a person's id, or null / "none" for no one"""
    from_: str | None = Field(None, alias="from")
    """"start" or an ISO date"""
    to: str | None = None
    seen: str | None = None
    swap_from: str | None = None
    seen_primary: str | None = None
    seen_spouse: str | None = None
    primary: str | None = None
    spouse: str | None = None
    dry_run: bool | None = None


class PeopleRolesSaved(PeopleSaved):
    """The whole list after a role change. A dry run also says how many
    pay deposits the change moves to another person."""
    saved: bool = True
    would_move: int | None = None
    would_move_text: str | None = None
    """a dry run's count in words, printed as sent"""


class PersonRemoved(Shape):
    ok: Literal[True]


# ---- whose each charge is ------------------------------------------------

class SharePart(Shape):
    """One part of a split: a person's id, or null for Shared, and its
    percent. The parts add to exactly 100."""
    member: str | None = None
    pct: float


class TxnPeopleInput(Shape):
    """POST /api/transactions/{id}/people: `people` (a % split) or one
    `member` (an id, or null / "shared"); `line` names a split line, 0 or
    left out the whole charge."""
    people: list[SharePart] | None = None
    member: str | None = None
    line: int | None = None


class PeoplePart(Shape):
    member: str | None = None
    """null: Shared"""
    name: str
    colour: str | None = None
    pct: float


class PeopleAnswer(Shape):
    """Whose a charge (or a line) is, as the server decided it: the parts,
    the source, and the words to print as they are."""
    parts: list[PeoplePart]
    source: str
    """user | user_split | card_user | merchant | category | account |
    shared, or lines when a split charge's lines differ"""
    words: str


class PeopleLine(PeopleAnswer):
    line: int


class RowPeople(PeopleAnswer):
    """A ledger row's `people`: the whole charge's answer, and each split
    line's own (null for an unsplit charge)."""
    lines: list[PeopleLine] | None = None


class TxnPeopleSet(Shape):
    ok: Literal[True]
    id: str
    """the live row the edit landed on"""
    people: RowPeople | None = None


class PeopleRule(Shape):
    id: str
    kind: Literal["merchant", "category"]
    key: str
    """a merchant's id, or a stored category"""
    label: str
    people: list[SharePart]
    enabled: bool
    words: str
    matches_nothing: bool = False
    """no live charge carries the rule's merchant or category"""
    disabled_reason: str | None = None
    """why the app turned the rule off (a merchant folded into one with a
    rule of its own); null when a person did, or it is on"""
    reason_seen: bool = False
    """the person has marked that reason seen (the Doctor no longer names
    the rule)"""
    version: str = ""
    """what the rule decides as one string; a change sends it back, and
    one sent from a version the rule no longer has is refused 409"""


class PeopleRules(Shape):
    rules: list[PeopleRule]


class PeopleRuleInput(Shape):
    """POST /api/people/rules: one rule per kind and key; dry_run answers
    would_move and saves nothing."""
    kind: Literal["merchant", "category"]
    key: str
    people: list[SharePart] | None = None
    member: str | None = None
    enabled: bool | None = None
    dry_run: bool | None = None
    version: str | None = None
    """an edit: the rule's version as listed — a rule changed or deleted
    since is refused 409 and never recreated"""
    new: bool | None = None
    """an add: refused 409 when the store or category already has a rule"""


class PeopleRuleEnabled(Shape):
    enabled: bool
    version: str | None = None
    """the rule's version as listed; a changed one is refused 409"""


class PeopleRuleSaved(Shape):
    ok: Literal[True]
    saved: bool
    would_move: int
    """charges whose people the change moves (counted before it is saved)"""
    rule: PeopleRule | None = None


class AccountPersonInput(Shape):
    """POST /api/accounts/{id}/person: a person's id, or null / "shared"
    for Shared on purpose. Any member of a linked group may be named: the
    answer is the whole group's. `count` false (the setup) saves at once
    without counting the charges it moves; `dry_run` is a count, so it
    cannot be sent with `count` false."""
    member: str | None = None
    dry_run: bool | None = None
    count: bool | None = None


class AccountPersonSet(Shape):
    ok: Literal[True]
    saved: bool
    would_move: int | None = None
    """charges whose people the change moves; null when not counted"""
    member: str | None = None


class PeopleAccount(Shape):
    """One account the household counts, as its person state: a person
    (`member`, who may be archived), Shared on purpose, or never
    answered. A linked group is one row: its person is decided from every
    member's answer."""
    id: str
    name: str
    mask: str | None = None
    state: Literal["person", "shared", "unanswered"]
    member: str | None = None


class PeopleAccounts(Shape):
    """GET /api/people/accounts: every account that can have a person,
    never answered first, then by name. Below two active people it is
    `{shown: false}` alone."""
    shown: bool
    accounts: list[PeopleAccount] | None = None


class CardUserLatest(Shape):
    date: str
    amount: float
    """positive: money out"""
    what: str
    """the merchant, else the bank's words"""


class PeopleCardUser(Shape):
    """One cardholder a bank named on a card's charges, by its letter on
    the card (never by name). A linked card is one card: its card users
    are listed once, under the account to name them by."""
    account_id: str
    token: str
    """what names the card user to the naming door; not a name"""
    letter: str
    card: str
    mask: str | None = None
    label: str
    """"Card user A on Blue card", to print as it is"""
    charges: int
    latest: CardUserLatest | None = None
    state: Literal["person", "shared", "unnamed"]
    member: str | None = None


class PeopleCardUsers(Shape):
    """GET /api/people/card-users: every card user found on a card the
    household counts, by card then letter. Below two active people it is
    `{shown: false}` alone. `known_from` is the first charge any card says
    the card user of (charges stored before carry none), null when none."""
    shown: bool
    card_users: list[PeopleCardUser] | None = None
    known_from: str | None = None


class CardUserInput(Shape):
    """POST /api/people/card-users: a person's id, or null / "shared" for
    Shared on purpose, for the card user `token` on the card `account_id`
    (any copy of a linked card)."""
    account_id: str
    token: str
    member: str | None = None


class CardUserSet(Shape):
    ok: Literal[True]
    saved: bool
    member: str | None = None


class PeopleAmazonAccount(Shape):
    """One Amazon account the household's orders came from, by the label
    the order import gives it."""
    account: str
    """the account's label: what names it to the naming door"""
    orders: int
    charges: int
    """charges matched to its orders"""
    latest: str | None = None
    """its latest order's date"""
    state: Literal["person", "shared", "unnamed"]
    member: str | None = None
    """the person, when one person has it"""
    starts: str | None = None
    """the first day the answer holds (YYYY-MM-DD); earlier orders are
    decided as if the account were not named. Null: every order"""
    version: str
    """the answer as listed; a save sending it back is refused 409 when
    the answer changed since"""


class PeopleAmazonAccounts(Shape):
    """GET /api/people/amazon-accounts: every Amazon account, those not
    named yet first. Below two active people it is `{shown: false}`
    alone."""
    shown: bool
    amazon_accounts: list[PeopleAmazonAccount] | None = None


class AmazonAccountInput(Shape):
    """POST /api/people/amazon-accounts: a person's id, or null / "shared"
    for Shared on purpose, for the Amazon account `account`; with
    `dry_run`, nothing is saved and `would_move` says how many charges
    would change person."""
    account: str
    member: str | None = None
    starts: str | None = None
    """the first day the answer holds (YYYY-MM-DD); null or absent: every
    order, and an earlier start day is cleared"""
    dry_run: bool | None = None
    version: str | None = None
    """the account's version as listed: an answer changed since (in
    another tab, or on another device) is refused 409, nothing saved"""


class AmazonAccountSet(Shape):
    ok: Literal[True]
    saved: bool
    would_move: int
    member: str | None = None
    starts: str | None = None
    version: str | None = None
    """the saved answer's version, what the next save sends (a dry run:
    none)"""


class WagesPart(Shape):
    member: str | None
    """a person's id, or null for Shared"""
    name: str
    colour: str | None
    amount: float


class WagesByPerson(Shape):
    """A tax year's household wages cut between the people (each role's
    W-2 wages to whoever held the role; a year in which a role changed
    hands is split at the change). The parts add up to `total`."""
    total: float
    parts: list[WagesPart]
    text: str
    """the line as the clients print it after "Wages by person: " — each
    part that is not zero, then the note: "Sam $61,200.00 · Alex
    $48,300.00 (split at the role move (07/01))" """
    note: str | None
    """said beside the line: "split at the role move (07/01)", "W-2 wages
    differ from the return's", or null"""


class ByPersonPart(Shape):
    """One person's part of a page's printed figures, or Shared's (member
    null). Each figure's parts add up to it to the cent."""
    member: str | None
    name: str
    colour: str | None
    total: float
    """this part of the page's total: on Spending the sum of its parts of
    each category, on Budget its part of the variable spending"""
    unplaced: bool
    """Shared only: a figure went wholly to Shared because no counted
    charge carries it"""
    note: str | None
    """the words to print beside an unplaced part, else null"""
