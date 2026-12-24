# Today's layout (spec)

Today answers one question — what can still be spent today — so that
number is the first thing on the page, on the phone and on the web
alike. One sentence says how the month is going, one row says what to do
next, and everything else is a tap away. This spec covers the order of
the page, the one server function that writes the sentence, the one
client function per decision, and how older servers and older clients
behave.

No figure is decided here. Every number on Today is one the server
already sends (`specs/today-figures.md`, `specs/counted-figures.md`);
this layout moves, merges and links them.

## The order of the page

`todayBlocks(view, role)` returns the page's blocks top to bottom. The
phone's copy is in `mobile/src/lib/pure.ts`, the web's in
`webapp/src/todaylayout.ts`; both pages render by walking its result, and
the pure-logic suite runs every case against both copies.

1. **Above the number: only what says whether it can be trusted.** The
   stale/failed line, a pending two-factor recovery, and the "Viewing a
   past day" banner. (The app shell's own banners — verify your email, a
   bounced address, demo — sit above every page and are not Today's.)
2. **The hero.** The label (`left_label`, verbatim), the big number
   (`simple.left_today`, on both faces), the one sentence (`headline`).
   On the phone the label row carries the ‹ › day arrows; on the web the
   lens head already has the stepper, and there is one stepper per
   client.
3. **The next-thing row** — one row, or none.
4. **The day.** Summary: the day meter and a chip per budget. Detail: a
   row per budget, under the total.
5. **The View switch** (Summary | Detail). A preference, not
   information, so it sits below the first screenful. Hidden from a
   viewer; kept per device on a demo.
6. **The lines behind the number.** What the number covers, pinned
   bills, the auto-scale note, the cash sentence when it is a statement,
   "Driving it".
7. **Detail only: up to three rows**, each opening a card on its own
   screen and each drawn only when it has something behind it.
8. The help link.

Special cases, also decided by `todayBlocks`:

- **One-number households.** The big figure is the block's `day_line`
  and the label is empty; there is no meter and no per-budget rows.
- **No budget saved** (`budgets_set` false, answered — an unread setup
  state keeps the page as it is). There is no hero. Whoever can run
  setup sees one line, "Set your budget to see today's number", opening
  the planner (`PLANNER_SCREEN`); anyone else sees why the page has no number (`PLAN_NOT_SET_UP`,
  the same card on both clients). The Monthly budget row is absent.

## The one sentence

`todayview.headline(st, *, is_today) -> {"text", "tone"} | None` is the
only place the sentence is written. `GET /api/today/full` sends it as
`headline`; the HTML daily mail prints `day.headline` from the same
function. `tone` is `over`, `under` or `on` and is the sentence's
colour; `text` leads with the verdict word, so the separate verdict line
is gone from the hero.

It is built only from fields already in the reply — `verdict`, the pace
line's dollars (`variance`, whole dollars), `month_remaining_paced`,
`variable_budget_paced`, the days left — and **every one of those fields
is still sent**, with `pace_line`, `month_words` and `left_label`
unchanged. The home-screen widget, the plain-text mail, text messages
and integrations read those and are not changed. The plain-text mail in particular keeps the old
lines and does not take the sentence.

Rules, first match:

- `None` when the verdict is blank, when a one-number household has no
  income to plan on (`state == "no_income"`: its own ask stays), or when
  a category household has no budget figures (month budget ≤ 0).
- One-number household otherwise: `text` is the block's own `headline`
  (on a past day too), `tone` from the verdict — except that a block
  whose `state` is `over` or `no_room` is always `over`, so "Over by
  $75" is never printed in the calm colour.
- Otherwise, with `rem` the month's remainder, `Y` the month's budget,
  `P` the pace line's dollars and `N` the days left counting the viewed
  day:
  - `rem < 0`: "Over budget — this month's $Y is spent and $|rem| more
    {tail}." Tone `over`, whatever the day's verdict.
  - verdict over: "Over budget — $P more than planned by today; $rem of
    this month's $Y left{tail}."
  - verdict under: "Under budget — $P less than planned by today; $rem of
    this month's $Y left{tail}."
  - verdict on: "On budget — within plan so far; $rem of this month's $Y
    left{tail}." Never "right on plan": on budget is a band.
- `tail` is ", N days to go" for N ≥ 2 and ", last day of the month" for
  N = 1.
- The branch is taken on the **raw** sign of the remainder (as
  `month_words` and `left_label` take it), and the figure is rounded for
  print afterwards. A remainder a few cents under zero is a spent month,
  and prints "this month's $Y is spent" with no "$0 more".
- A past day (`is_today` false) is told in the past tense, names its
  date once — with its year, as every date is written, since the day on
  view may be in another year — has no tail, and says "the month's",
  never "this month's", since the day on view may be in another month:
  - `rem < 0`: "Over budget — by MM/DD/YY the month's $Y was spent, and
    $|rem| more." (or "…was spent." when that prints $0)
  - verdict over: "Over budget — $P more than planned by MM/DD/YY; $rem
    of the month's $Y was left."
  - verdict under: "Under budget — $P less than planned by MM/DD/YY;
    $rem of the month's $Y was left."
  - verdict on: "On budget — within plan by MM/DD/YY; $rem of the
    month's $Y was left."

The sentence opens the Monthly budget screen for the day on view
(`todayScreenHref("budget", date)`), so a past day's sentence leads to
that day's plan and money map, not to the live Budget page.

## The next-thing row

`todayNextThing({isToday, alerts, cashAsk, setup})` returns the row or
null. First that applies:

1. **An alert that is a warning or worse** — "N things need you" and
   the most serious alert's message; opens Alerts.
2. **A cash ask whose notice is critical** (`cash_notice.state`) — cash
   about to run out is not queued behind news.
3. **Any other alert** (severity info or good).
4. **Any other cash ask** — a balance to set or a checking account to
   link (opens Accounts), or the server's own `cash_notice.ask` (opens
   Bills & Income). A cash *statement* is not an ask and stays with the
   lines behind the number.
5. **Setup open**, on the live day only — "Resume setup" while the
   guided setup is unfinished (opens it), else "N setup steps left"
   (opens What needs you). The row ends in one arrow; no lead brings a
   second.

The row's left edge takes the colour of what it says: the alert's
severity, or for a cash ask the notice's state (critical red, tight
amber, otherwise the plain ask colour). What needs you colours its rows
the same way on both clients.

With more than one kind waiting, the row is the first one's message, a
single trailing count of everything else ("· 3 more"), and one tap
target: **What needs you**. That screen is built from the same three
inputs Today already reads and stores nothing: an "Alerts (N)" row, the
cash ask, and the whole setup checklist (the primary-checking picker
included). So nothing is reachable only from a row that may be hidden
behind another.

Who sees setup is each client's existing rule: the owner on the phone,
anyone who may edit on the web.

## Detail's three rows and their screens

`todayDetailRows(o, money, mmdd)` returns the rows; the clients print
them.

| Row | Figure | Opens |
|---|---|---|
| Savings goals | "N of M on pace", counting only goals with a target date (a funded one is on pace); nothing when none is dated; "none yet, add one" with no goals | the goals card; Budget when there are no goals |
| Monthly budget | the month's remainder and `month_words`, composed as the hero's month line was; a one-number month's own `headline` | the money map with its footnotes, the plan line at its top |
| Cash timeline | "low point $X on MM/DD" for the usual card payments; "waiting on your balance"; "link checking to see it"; on a past day "activity MM/DD–MM/DD" | the cash card, with its scenario picker and "all events" |

The Savings goals row stands for the goals card, so it is drawn exactly
when the card was (`goalsCardShown`: some goal has a destination to
measure or is asking for an account), and the screen applies the same
test. A household with no goals at all gets the invitation row only if
the reader may edit; a viewer gets no row. The Monthly budget row is
absent with no budget saved, and its screen says "Nothing to show for
this day yet." when the day's reply has no budget rows. The Cash
timeline row is drawn whenever the card has something to show
(`cashCardShown`), on a past day too: there it names the card's own
recent window for that day, since a past day has activity but no cash
ahead, and without the row that activity could not be reached.

| Screen | Phone | Web |
|---|---|---|
| What needs you | `/needs-you` | `/needs-you` |
| Savings goals | `/today-goals` | `/goals-progress` |
| Monthly budget | `/today-budget` | `/month-budget` |
| Cash timeline | `/today-cash` | `/cash-timeline` |

The titles are the same on both clients (`TODAY_SCREEN_TITLES`). Each of
the three card screens takes the viewed day as `date` and reads the same
Today query as the page (same cache key), so a past day opens that day's
card and nothing depends on another page's notion of "today". No state
is stored for any of this: a stale tab, a restore or a second writer
sees whatever the Today read returns.

The daily mail has no screens: its Detail face keeps the three cards
under the hero and takes only the sentence.

## Older servers and older clients

- **New client, server without `headline`** (or a reply where it is
  null): the client draws the three lines the sentence replaced — the
  verdict word, `pace_line`, and the month's remainder with
  `month_words` — in the sentence's place, under the number. This is the
  only fallback, keyed on the field's absence, and it stays for as long
  as self-hosted servers from before the sentence are supported.
- **Old client, new server**: ignores `headline`; every field it reads
  is still sent with the same meaning.
- The Today reply carries no other new field. `today_view` keeps its
  meaning; `oikonome://today` and notification taps still land on Today,
  whose next-thing row leads on to setup or alerts.
