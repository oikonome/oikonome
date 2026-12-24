# Plain words (spec)

Every face of the product — Today on the web and the phone, the Month and
Year pages, the daily, monthly and yearly emails in HTML and plain text,
the push and the text message, the home-screen widget, the integrations
summary — says the same thing in the same words. A word a person reads is
composed in one place on the server and sent as a display field; a client
prints it and never composes or switches on a display word.

This is a display spec. No figure is decided here, and no stored value,
enum, setting key or API value changes meaning: the `verdict` enum keeps
its three values, row `label`s keep theirs, and every new field is
additive and optional.

## The verdict's words

"Over budget" is said only when the month's money is gone. Spending that
is ahead of the plan while the month still has money left is "over plan
so far".

`todayview.verdict_words(view) -> {label, tone} | None` is the one
function. `view` is a month status, a Month reply or a Year cell; the
function reads the scope from the view itself (`verdict_scope`), in a
fixed order, so a generic caller — the daily email, the push, the widget,
the integrations summary — cannot pick the wrong one:

| scope | when | words |
|---|---|---|
| `one_number` | the month runs on one number (the view carries the block, or `budget_mode == "one_number"`) | Within budget / Over budget; no words with no income to judge against |
| `finished` | a month whose `status` is `final` | On budget / Over budget / Under budget |
| `projected` | the Year page's current-month cell (`status == "projected"`), by category | On course / Heading over budget / Heading under budget |
| `live` | everything else: Today, a past day, the daily email and its subject, push and text, the widget, integrations, the Month page while the month is under way | On plan / Over plan so far / Under plan so far |

Two rules sit above the table:

- **A spent month is "Over budget", tone `over`, in every scope**,
  whatever the stored verdict reads. The stored verdict has a tolerance
  (the larger of $50 and 5%), so it can call a month on budget that has
  spent a little past it; the words must agree with the money printed
  beside them. Under way, "spent" is a remainder below zero (the sign
  Today's sentence already branches on). A finished or projected month
  must be a whole dollar past its budget.
- **A starting budget is named, not judged.** In `live` scope, when
  `budget.budget_origin` is `starting`, the label is "Starting budget"
  and the tone is `neutral`. A finished month is judged on its own
  figures. A spent month comes first: a starting budget whose money is
  gone says "Over budget", tone `over`, and the line under the sentence
  still names the guess.

"So far" is part of the live words so that "Over plan so far" cannot be
read as a statement about the Plan line. A past day's sentence is told in
the past tense and drops it, and so does the `verdict_label` sent for
that day (`verdict_words(..., past_day=True)`).

### Tones

`tone` is one of `over | under | on | neutral`. It travels in the new
`verdict_tone` field only. Fields that existed before — the Today
sentence's `headline.tone`, the why entries' `tone` — keep their three
values `over | under | on`: older clients colour anything that is not
`over` green, so a starting budget sends `on` there, and a client that
knows `verdict_tone` colours it neutral.

### What is sent

- Today (`/api/today/full`), the widget reply (`/api/today/glance`) and
  the Month reply carry `verdict_label` and `verdict_tone` beside
  `verdict`. Both are null where there is no verdict to word.
- Every judged Year cell carries `verdict_label`, `verdict_tone` and
  `budget_mode` (so a one-number current month is never read as a
  projection).
- The integrations summary and the `report.daily` webhook carry
  `verdict_label` beside the unchanged `verdict`. Their `pace` value is
  the server's sentence and reads in the new words.
- `todayview.headline` leads with the label; the daily subject leads
  with a mark in the tone (green, red, or a plain mark for a starting
  budget) and the label; the plain text prints the same sentence as the
  HTML; push and text lead with the label and keep the 160-character
  cap; the monthly mail's headline and subject use the finished words,
  green for on or under budget.

### The Year count

"On or under budget N of M months" counts the cells as they are worded
(`todayview.keeps_budget`): a month that ended a few dollars over its
budget counts as over, in the Year mails and the text message alike. This
is the one place a displayed count differs from a count of the stored
verdicts.

### Clients

`verdictShown(d, old)` — `webapp/src/todaylayout.ts` and
`mobile/src/lib/pure.ts`, word for word the same, run against the same
cases — returns the server's label and tone. When `verdict_label` is
absent (a server from before the field) it returns `old`, the words that
screen printed before, with the stored verdict's own tone. That fallback
is keyed on the field's absence and is the only one. `neutral` only ever
comes from the server.

An installed client from before these fields keeps working: Today prints
the server's sentence (it has no pill of its own); the Month and Year
pills print the words baked into that build, which for a finished month
are the same words; the Year page's current-month pill and the widgets
keep their old words until the app updates.

## Spending is never "pace"

Spending is "$40 over plan so far", "$40 under plan so far" or "on plan ·
day 11 of 30"; a budget in a push is "Food: $40 over plan so far"; the
Month hero's tick is "planned by today"; the forecast spends "as you
usually do". A goal is "on track" or "behind schedule". The one use of
the word left is income that arrives "at its slow pace", which is not
spending.

These sentences are prose: nothing switches on them. Alert messages are
not prose in that sense — an alert is identified by its message — and
are not reworded.

## Rows keep their labels

A plan row's `label` ("Bills", "Envelopes", "Excess cash", "Everything
else", a budget's own name) is what installed clients and the
integrations summary switch on. Its values do not change. Beside it the
server sends two fields, on every plan row (`plan_rows` of Today, the
Month and the Year), every Today tile and every why entry:

- `title` — what a person reads. It differs from the label in two
  places: the plan's unassigned money is **Spare**, and the one number's
  row is **Everyday spending**. (By category, "Everything else" is the
  name of the budget beside Food and stays.)
- `key` — what a reader switches on: `bucket:food`, `bucket:other`,
  `bucket:variable`, `bucket:fixed`, `bucket:custom:<lower-cased name>`
  for a budget of the household's own, and for rows with no bucket
  `row:bills`, `row:envelopes`, `row:savings`, `row:spare`. A household
  may name a budget "food": its key is `bucket:custom:food`, never the
  built-in one. `budget.bucket_key` writes the bucket keys;
  `todayview.row_key` and `todayview.row_title` decide a row's.

A client prints `title`, falling back to `label`, and finds the Spare
row by `key`, falling back to the old label — `planRowTitle` and
`isSpareRow`, the same text in `webapp/src/moneymath.ts` and
`mobile/src/lib/pure.ts`. Both fields are optional in the reply: a
server from before them sends neither.

## Spare

What the plan leaves after bills, budgets and savings is spare money.

- The plan line closes "→ $900 spare". A plan that assigns more than
  comes in closes "→ $200 short" — never a negative amount of spare.
  `todayview.plan_excess_words` sends `figure`, the amount as printed
  without a sign, `word` ("spare", "spare · used up this month",
  "short") and the tone. Its `text` is for a client from before `word`,
  which prints the line's own SIGNED figure in front of it (`planSpare`):
  for a plan past its income `text` stays "planned excess", the words
  such a client always printed, so no phone reads "-$200 short".
- The Spare row says where the money goes
  (`todayview.excess_words`): "$900 a month your plan doesn't assign —
  it stays in checking", or, when a goal takes what is spare at month
  end, "… — it goes to <goal> at month end"; when the sweep plan
  (`sweep_target`'s `cap`, the most the goals take a month) is under the
  figure, "… — up to $300 goes to <goal> at month end, the rest stays in
  checking"; several sweep goals are named together ("your sweep
  goals"), so no one goal is credited with the whole. Once the month's overrun
  has used all of it: "$900 spare · used up this month by overspending".

## A tight month

When a month's income, after the bills scheduled in it, cannot cover
the budgets, they are shrunk for that month. One sentence says so,
`todayview.tight_month_text`, sent as `variable_scale.text`: "Tight
month: after bills, income covers $1,520 of your $1,800 budgets." The
page, the phone and both mails print it; a client on a server from
before it prints the words it had (`tightMonthLine`). The setting reads
"Shrink budgets when a month's income can't cover them."

The plan line's bills are a monthly average and say so: "bills (monthly
average; this month lighter: $940)" (`todayview.bills_weight`).

## Words the clients hold

Section and option names are each client's own, and the same on both:
"Biggest spends", "Pinned bills", "Monthly envelope" / "Yearly
envelope" with the line "A cap for costs that vary. Spending inside it
counts with bills; past it counts as everyday spending.", "From what's
spare at month end", "monthly average", "everyday spending". The
cadence words the server sends for a bill are data and unchanged. What
"Left to spend today" covers is one sentence on the page, the phone and
the mail (`LEFT_TODAY_COVERS`).

## What a client may not do

- compose a verdict word, or map the `verdict` enum to words, except
  through `verdictShown`'s fallback;
- colour a verdict from the enum when `verdict_tone` is present;
- print a `tone` it does not know as anything but the stored verdict's.
- switch on a row's `label` where a `key` was sent, or rebuild a row's
  title, the Spare words or the tight-month sentence from figures.
