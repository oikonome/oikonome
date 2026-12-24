# The one-number budget

A household may judge its month against ONE figure instead of category
budgets: what came in this month, less this month's bills, less what it
means to save. Everything else it buys comes out of that one figure, and
the app says whether the month is over it.

Every figure in this document is invented. The household used
throughout takes home $4,000 a month, pays $1,500 of bills and plans to
save $500, so it has $2,000 for everything else.

## The setting

`tenant_settings.config["budget_mode"]` is `"one_number"`, or absent
(budgets by category, as before). The words on screen are "One number"
and "By category"; the judged row is "Everything else". It is never
called "simple": that word already names a Today layout (`today_view`).

- The settings door (`api_settings`) takes `budget_mode` like any other
  household field: a save that does not name it leaves it alone, so a
  form opened before the switch cannot undo it. Only an owner or editor
  may send it.
- Turning it on is refused (400, with the sentence to show) while the
  household has no income to start from: no typed monthly income, no
  income scenario, no paycheck under Bills & Income.
- Turning it on or off writes that one key. Category budgets, carve-outs
  and the scaling toggle are neither read nor written in this mode, so
  switching back restores the category plan exactly.
- A restored archive without the key reads by category
  (`restore._CONFIG_SHAPES`; the restore removes a key the archive does
  not carry).

## The one function

`budget.one_number_month` decides the figure and every sentence about
it. `budget.month_status` calls it and returns the result as
`one_number`; nothing else computes a one-number figure, and no client
does arithmetic on it.

```
allowed = income − bills − saved          (never below 0)
left    = allowed − spent                 (never below 0)
over_by = spent − allowed                 (when positive)
```

**Income** is, in order:

1. the typed monthly income or the active income scenario, when the
   household uses one (`income_source` `typed`);
2. this month's income as the month reads it: what landed plus the
   paychecks still due before month end (`paychecks`). A one-off deposit
   that counts as income raises this month's figure; with a typed income
   it does not;
3. the ordinary month's income (`budget.standing_income`), when the
   month has nothing of its own to read (`standing`).

A paycheck that is late stays expected for three business days
(`LATE_PAYCHECK_GRACE_DAYS`), so the figure does not drop by a whole
check, and the month does not turn over, on the morning a deposit is a
day slow. The grace applies to this figure only; the month's own income
fields are unchanged.

A paycheck still due, or late inside the grace, is counted at the size
of the series' regular check (`budget.regular_check_amount`): its latest
deposit less any bonus that deposit carried (`forecast.next_check_overages`:
the cash forecast's rule for telling a bonus from a check, without its
steadiness test — a strong month in a varying series is still not the
size of the next check, even where the forecast will not project it as a
bonus). A household paid $2,000
every other week whose first check of the month came with a $900 bonus
has $2,900 in and one $2,000 check still due: $4,900, not $5,800. Two
checks in a row at a new pay are a raise, and the next one is expected
at it. This sizing is not the one number's own: it is decided once, in
`budget._month_income_parts`, for every reader of the month's still-due
income (specs/honest-figures.md, "The paychecks still due are sized
once"), so the month's own income fields and every figure by category
count the same $2,000.

**Bills** are this month's (`budget.one_number_bills`): a bill paid this
month counts what it cost, an unpaid bill due this month counts its
planned amount, a monthly envelope counts its whole share, and an
envelope that spans several months counts only what was used from it
this month. A bill paid early for next month belongs to next month. A
fee dated this month that rode with a bill homed in another month is in
this month's bills: it is no row of everyday spending.

A month is never read in this mode without its bills, so it never
prints "$0 bills" or counts the rent as spending. Which bills and which
settings a past day reads is decided in "A past day" below.

**Saved** is the savings plan, as the category plan reads it. A transfer
to savings is not spending.

**Spent** is the month's variable spending: the same rows the Food and
Everything else buckets held, in one total. A purchase covered by an
envelope is not counted twice; only the part past the envelope is
spending. A refund paired to its purchase gives the money back once; an
unpaired refund does not lower spending, as by category.

### States

| `state` | when | headline |
|---|---|---|
| `ok` | spending is within the figure | "$1,870 of $2,000 left this month" |
| `over` | spending is $1 or more past it | "Over by $130 this month" |
| `no_room` | bills and savings take all the income | "Nothing left this month", or "Over by $75 this month" once anything is spent; `note` says by how much bills and savings exceed income |
| `no_income` | no income source | "Add your paycheck under Bills & Income to see what's left to spend."; `note` carries the month's spending |

No sentence prints a negative amount. `day_line` ("$133 a day for the
14 days left", today included) is sent while something is left. "A day"
is one figure everywhere: today's allowance as `budget.daily_rate` fixes
it at midnight (what was left then, over the days left), which is the
allowance the widget and an older client's tile count "left today" down
from;
`line` is the sum as words ("$4,000 in − $1,500 bills − $500 savings =
$2,000 for everything else").

### The verdict

The verdict is absolute, not paced: `OVER BUDGET` when over, otherwise
`ON BUDGET`. It is never `UNDER BUDGET` and never missing, and the
tolerance is zero. Being under early in the month is not news, and being
over is said the day it happens.

### The row is judged whole too

The map's one row is judged as the verdict is: its words are "$500 left"
or "over by $130", never "under pace" or "over pace", and it carries no
pace tick. `todayview.map_rows` marks the row `absolute` and sends its
`expected` equal to its budget, so every reader of the rows (Today, the
Budget bars, both mails, the lenses, an older client) prints the same
words. On the Month lens `pace_label` is null and `pace_expected` is the
number itself, so the hero bar is drawn with no pace mark inside it.

### A ledger that began mid-month

A month the ledger only partly covers may spend the figure's share of
the covered days (see `short-ledger-pacing.md`). The figure is then
taken from the ordinary month's income, not from the part-month's
deposits, so it is scaled once. `paced_from` names the first covered
day and the line says "from 03/16 on".

## What `month_status` sends in this mode

The category figures are computed first, then every public plan figure
is rewritten from the block, so a reader that knows nothing of the mode
prints the one number:

- `budget_mode`, `one_number` (the block; `None` by category);
- `buckets.variable`: the one judged pool (`actual`, `month_budget`,
  `expected`, `variance`, `rows`); `buckets.food` and `buckets.other`
  keep their spending and lose their budgets, carve-outs and judgement;
- `verdict`, `variance`, `tolerance` (0), `variable_expected`,
  `variable_budget_paced`, `month_remaining_paced`, `plan_variable`,
  `plan_legs`; `plan_line`, `plan_surplus` and `variable_scale` are
  `None`;
- `reasons` and `why` name the one pool, never a category budget.

`variable {actual, expected}` is sent in both modes: a month's variable
spending and what it was allowed, whichever way the month was judged.

### The forecast reads its own figures

`forecast_plan {variable_month, surplus, pace_variance, surplus_fixed}`
is the only part of the month the cash forecast and the sweep read
(`forecast.plan_figures`). By category it holds the figures the forecast
always used, so no walk changed. In this mode `variable_month` is the
figure for the month, so the forecast walks a one-number household as it
walks a category plan of the same size, and being over mid-month moves
the verdict without moving the forecast.

## One predicate for "has a budget"

`budget.plan_in_use(cfg, conn)` answers whether the household has a plan
to be judged against: by category, a budget figure or carve-out is set;
in this mode, an income source exists. `budgets_set`, the month-close
snapshot and the snapshot backfill all ask it, so a one-number household
with no category budget is still frozen at month end, and a household
with no income source is asked for its paycheck instead of being judged.

The daily email asks `budget.plan_chosen` instead: a household that
chose one number and later lost its income source (the paycheck removed,
the typed income cleared) keeps getting its mail, which carries the ask,
rather than going silent.

## Closed months

A month is judged in the mode it closed under: the snapshot holds the
setting with the rest of the plan.

A year that changed mode part-way draws both, whichever way it switched:
the Food, carve-out and Everything else rows sum the months budgeted by
category, and the months budgeted by one number are one more judged row
under them, "Everything else (one number)". The rows therefore add up
to the month cells, and each row's listing opens only the months it
sums. A year on one number throughout has the single "Everything else"
row. `buckets_annual.variable` is the one-number months' pool, sent only
in a year that had such a month; the yearly email draws the same bars.
### A past day

`budget.closed_month_status` is the one reading of a month that is
over: as of its last day, under the settings and the bill rows frozen
at its close. The Month lens always reads a past month through it. The
Today page reads a past day through it too whenever the month has a
snapshot and one number is in play on either side — the mode the month
closed under or the mode the household uses now. That day then shows
the month as it closed: the frozen mode, the frozen budget, the income
that landed (no paycheck "still due", no late-paycheck grace), the
whole month's spending and no per-day line, with the day's own
purchases in the recent list. Past-day Today and the Month lens
therefore give one verdict and one set of figures, whichever way the
household switched.

Three cases stay outside it:

- An earlier day of the **current** month is not frozen and is read
  live, as of that day, under today's settings and today's schedule: it
  counts the paychecks still due after that day, and a household that
  switched mode mid-month sees the whole month in the new mode.
- A past month with **no snapshot** read by a one-number household uses
  today's settings and the live schedule (whose floors keep a bill out
  of months before it began), as of that day.
- A household with category budgets on both sides keeps its past day's
  own reading, unchanged by this mode.

A closed month from before the household budgeted shows its spending
and no number. A backfilled snapshot records the mode in force
when it is made.

## What each surface reads

| Surface | Reads |
|---|---|
| Today (web, phone) | `one_number.headline`, `day_line`, `note`, `line`; one map row "Everything else" |
| Budget page (web, phone) | the style switch, `one_number.legs` and `line`, the one row, the savings plan |
| Month and Year | `buckets.variable`, `budget_mode`; one judged row; the running month shows the verdict, with no projection |
| Email, text, push, widget | the same `headline` and `day_line`; the plan row is `line` |
| Transactions | `?bucket=variable` lists the rows behind the one total |

Spending still carries its categories everywhere it is listed; only the
budgets are gone.

## Older clients

A client that predates the setting still reads `/api/today`:

- `allow.other` carries the one pool (what is left today of it);
- `allow.food` is a zero row marked `empty`, which such clients already
  skip;
- `allow_kids` and the hero chips are empty;
- `pace_line` is the headline, and `month_words` the month's words, so
  the hero reads correctly with no change;
- no reason, why-line or map row names Food or a carve-out.

## Tests

`server/tests/test_one_number_budget.py` (the figure, its states, the
forecast, closed months, every surface) and
`server/tests/test_one_number_budget_doors.py` (the setting through the
API: the switch, a stale form, a viewer, a restore, an older client).
