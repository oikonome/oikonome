# Spending by person

A household is often more than one person. Spending by person answers
**whose was this charge?** — yours, someone else's, or **Shared** — and
shows each person's part of what the household spent, without ever
changing the household's own figures. Budgets, plans, caps and the
verdict stay the whole household's; by person only divides what was
spent.

## Turning it on: add a second person

Nothing by person appears until the household lists **two or more
people**. People are names, not logins: someone keeping the books alone
turns it on by adding a second person — say, "Sam" — under
**Settings → Household → Whose money**. Sam needs no account and never has to
sign in. A child is a person money is spent on, with no login at all.

- Each person has a name and a colour; the colour marks their part on
  every page.
- **Shared** is not a person. It is what a charge is when it is nobody's
  in particular — groceries, the mortgage — and what every charge is
  until something says otherwise.
- A person with history (a hand edit, an account or a rule naming them)
  is **archived**, never deleted: their past figures stay theirs, and they
  are offered for nothing new. Archive down to one person and every
  by-person view hides again; nothing you set is lost, and it all comes
  back the moment a second person is active.
- Every login of the household sees every person's figures.

Who can sign in (owner, member, view-only) is a separate list, also under
Settings → Household. It decides who may change things, not whose a
charge is.

## The short setup

Adding the second person opens a short setup in place, two quick steps
you can skip and come back to:

1. **Whose is each account?** Each account you count gets a person, or
   **Shared** on purpose. A charge on that account is that person's unless
   something more specific says otherwise.
2. **Who uses each card?** For a shared card whose bank reports which
   cardholder made each charge (below, "Card users"), name each card user.

Skipped answers stay listed: the Household card says, for example, "2
accounts and 1 card user have no person yet — answer them". Every answer
can be changed later from the same lists. A charge on an account nobody
answered yet is Shared.

## Whose each charge is

Every charge is decided when a page reads it, from what you have set —
nothing is copied onto the charge, so a change you make is seen
everywhere at once, past months included. The **first** of these that
answers decides; answers are never mixed:

1. **Your own choice on the charge.** Open a charge on Transactions and
   set its people: one person, Shared, or a split by percent ("60 % Alex,
   40 % Sam"). A charge split across categories can have each line's own.
   **Use the rules** drops your choice again.
2. **The Amazon account** of the order the charge paid, once you have
   named that Amazon account (below).
3. **The card user** the bank reports, once named.
4. **A refund follows what it gives back** (below).
5. **A store rule** — every charge at one store is one person's (or
   Shared, or a split by percent).
6. **A category rule** — every charge in one category (say, groceries
   → Shared). Both are set below, "Store and category rules".
7. **The account's person.**
8. Otherwise **Shared**.

Each charge says how it was decided, in words beside it: "Sam — account
default", "60 % Alex, 40 % Sam — your split", "Shared — no rule matched".

A pay-back between two people (Sam sends Alex half of a dinner) moves
nothing: a transfer between accounts is not spending.

## Store and category rules

A rule says whose every charge at one store, or in one category, is: one
person, Shared, or a split by percent ("50 % Alex, 50 % Sam" for a phone
plan). The parts of a split must add to exactly 100; the form shows what
they add to and will not ask until they do.

- **From a charge.** Open a charge on Transactions (on the phone, tap it)
  and pick its people as usual. Under the picker, **Always Sam for
  Maple Fitness** and **Always Sam for Groceries** set a rule for the
  charge's store or its category, for whoever is picked.
  On a charge split across categories, the category is the picked line's.
  When the store or category already has a rule, the form says whose it
  is first, and **Replace** swaps it.
- **From Settings.** **Settings → Household → Store and category rules**
  lists every rule: the store or category, whose it is, and whether it
  is paused. **Edit**, **Pause** / **Resume** and **Delete** each one,
  or add a rule for a category. A store's rule is added from one of its
  charges, as above.

Every change is counted before it is saved: **Check** says what it would
do ("This moves 7 past charges to Sam"), and nothing changes until you
press **Save** (or **Pause**, **Resume**, **Delete**). A rule reaches every
past charge it matches at once, except the charges you set by hand, which
keep your choice. A paused rule decides nothing until it is resumed, and
deleting a rule hands its charges back to whatever decides them without
it — another rule, the account's person, or Shared.
A change made from a page opened before someone else changed the same
rule is refused ("This rule changed in another tab — reload"), so one
person's change is never saved over another's unseen.

When two stores or two categories are merged and each had its own rule,
the one merged into keeps its rule and the other is turned off, with a
note under it saying where its store or category went and whose its
charges read now. **Mark seen** stops the Doctor naming it. A rule
whose store or category was merged away cannot be switched back on —
change the rule of the store or category it went into instead. A rule
no charge carries any more says "matches no charge".

Rules are shown only while the household has two or more people.

## Card users

Some banks tell the app which cardholder made each charge on a card two
people share. The app never stores, logs or sends that name. It keeps
only a scrambled token per cardholder and shows them as **Card user A**,
**Card user B** … on that card, in the order first seen, with how many
charges each made and the latest one, so you can tell who is who. Name
each card user once per card (a second card asks again). Named, a card
user decides their charges above store, category and account rules.

Until a card user is named, the lower steps decide, and the charge's
words end "card user not named yet".

Charges the app stored before it kept card users are filled in on their
own: once per card, after a sync, the app reads the card's history from
the bank again and records the card user on the charges it already holds.
Nothing else about those charges changes, none is added or removed, and a
charge you gave people to by hand is left as you set it. Older charges
then appear under **Card user A**, **Card user B** … like new ones. A
charge the bank's history no longer covers, or one that came from a file,
carries none.

To see or run the read by hand on a self-hosted install, run the app's
own command inside its container: `docker compose exec -T app oikonome
card-user-history --tenant <id> --dry-run` shows what the read would
record without writing anything; without `--dry-run` it runs the read now
(not while a sync is running — it says so and you try again). `<id>` is
the household's id, which the database lists: `docker compose exec -T
postgres psql -U postgres -d oikonome -c "SELECT id, name FROM tenants"`
(an install on a database of your own asks that database the same
question). Setting `OIKONOME_CARD_USER_HISTORY=off` stops the app doing
the read on its own; the command still works.

## Amazon accounts

When Amazon orders are imported, each order keeps the Amazon account it
was placed from, and the charge that paid it is matched to it. Under
**Settings → Household → Amazon accounts**, name each Amazon account
once — a person, or Shared. Every charge matched to that account's orders
is then theirs, even when two people's Amazon accounts pay with the same
card.

An Amazon account can also be named **from a day**: set the **From** date
beside its person. Orders from that day on are that person's; orders
placed before it are decided as if the account were not named — by the
card user, the store and category rules, then the card's person ("Sam
from 01/15/25 — earlier orders follow the card"). Clear the date to give
the person every order again.

## Refunds

A refund takes the person of what it gives back:

1. the charge it is linked to as a reimbursement, else
2. the **one** purchase on the same account, at the same store, for the
   same amount, in the 90 days before it ("Sam — follows its purchase"),
   else
3. the store and category rules, then the account's person, then Shared.

Refunds are not spending, so they move no by-person spending figure; they
only say whose they are on their row.

## Linked accounts

When two feeds of one real card are linked as one account (a bank
connection and a statement file, say), the group has **one** person,
decided from every member's own answer — never from which copy happens
to be live:

- nobody answered → the group is asked once, as one row;
- every answered copy agrees → that person;
- the copies disagree → the most recent answer counts, and the Doctor
  names the group until you answer it once.

Answering the group writes that answer on every copy, so linking,
unlinking, reordering, hiding a copy or a feed failing over never changes
whose the charges are. Card users on linked copies work the same way.

## Where it shows

- **Transactions** — every row shows its people. In the month view the
  **person** filter (each person, or Shared) lists the charges any line
  of which is theirs, and the list's "spent" line counts only that
  person's part of each, matching Spending by person to the cent when no other filter is on. It works on one month's list; a search across the
  whole ledger does not filter by person.
- **Spending** — a **By person** card: each person's part of the total,
  or one person's part of every category. Ranges up to one year.
- **Budget** — **Spent by person**: each person's part of what the month
  spent, row by row. The plans, caps and pools stay the household's.
- **Bills** — a **By person** card: pick a person to list the month's
  bills with a payment or fee of theirs, each printing that person's
  part ("Sam's part $35.00 of $70.00"). Whose each payment is comes from
  the steps above; a bill itself names no one. A bill's fees count with
  it, including a fee that posted this month for last month's payment.
  A bill's history page shows each payment's people. Beside each bill's
  name the list shows whose its payments are — "Sam", "Shared", or both
  names when they are mixed ("Sam + Shared", the larger share first) —
  read from the month's payments, or from the last payment when the month
  has none yet; a bill never paid shows none. A paycheck row shows whose
  its deposits are, and under a person the list also keeps the income
  rows with a part of theirs ("Sam's part $2,000.00 of $2,000.00
  received"), totalled apart from the bills.

  **Say whose a bill is from the bill**: open a bill's edit form (✎ on
  the web, the bill's screen on the phone) and pick under **Whose bill is
  this?** — a person, Shared, **Split…** or "not set". It saves a store
  rule for the bill's store (each of them, when the bill pays several),
  the same rule "Always Sam for Phone Co" saves from a charge: every
  charge at that store follows — the bill's payments and anything else
  bought there. Pick a person; the count shows under the picker ("Saving
  this moves 3 past charges."); press the form's one **Save**, at the
  bottom right, which saves the bill's own changes and its person
  together. "not set" takes those rules away. While you are changing the
  bill's merchants, save that first, then pick whose it is.

  **A bill two people share**: pick **Split…** and type each person's
  percent — 60 for one, 40 for the other. It is the same split editor a
  store rule has: the parts must add to exactly 100 (the app never evens
  them out for you), and Save waits until they do. A bill whose stores
  already carry one split shows it in the picker ("60 % Alex, 40 % Sam");
  stores that say different things still read "mixed".

  **An envelope with no store**: an envelope that counts every charge of
  its category (cash for lessons, say) pays no store, so its pick saves
  a **category rule** for that category instead. The words under the
  picker say what follows: "Every charge in Lessons follows — the bill's
  payments and anything else in that category. A store with its own rule
  keeps it." So a charge in that category at a store you gave to someone
  else stays theirs, and a charge you set by hand keeps your choice.
  While you are changing that envelope's category or its cadence, save
  that first, then pick whose it is. A
  bill matched only by the words of its name — no store, and not counting
  a whole category — has nothing to name: set it from one of its payments
  instead.
- **Merchants** — a **person** filter: only the stores that person spent
  at over the last 13 months, each with their spending there. The row
  totals stay the household's, all time.

Everywhere, each person's part and Shared add up to the household figure
beside them to the cent. When a figure has nothing that can be divided
(no counted charge carries it), it goes wholly to Shared with the words
"not placed — no counted charge carries it".

## Income by person

Income is divided the same way spending is: every deposit belongs to a
person or to Shared, and each person's part adds up to the household's
income to the cent.

**Paychecks follow who earns them.** Two things decide a paycheck:

1. **Who the earners are** — Settings → Household lists the **Primary
   earner** and the **Spouse** (the two names the tax pages already
   use). Each is a short list of periods: "Sam — from the start". If the
   earner changed on a date, use **Move from a date…**: pay before that
   date stays with the earlier person. Each change first says how many
   pay deposits it moves.
2. **Whose pay each paycheck is** — Income → **Income by person** lists
   the year's paychecks under **Whose pay is each paycheck?** with the
   same question the tax estimate asks: the primary earner's job pay,
   the spouse's, not wages with Social Security withheld, or **two
   people's pay** (one deposit that holds both). The answer is the same
   one the tax estimate uses — answer it in either place.

Then:

- pay answered the primary earner's or the spouse's is that person's
  income, by who held the role on the day it landed;
- **two people's pay** is Shared;
- pay answered "not wages" follows a rule for its payer if you made one
  ("Always Sam for Contoso"), and is otherwise Shared;
- pay marked the spouse's while nobody is set as the spouse is Shared,
  and the page asks you to pick the spouse;
- any other deposit — interest, a refund into checking, money from a
  friend — follows the same steps a charge does: your own choice on the
  deposit, a store or category rule, then the account's person.

Open a deposit on Transactions to set its person by hand; that always
wins.

**Where it shows**

- **Income → Income by person** — one year at a time: each month's
  income and the year's, by person, beside the household's figure.
- **Bills → By person** — each paycheck row with that person's part of
  what was received this month.
- **Transactions** — every deposit shows its people and why ("Sam — the
  spouse's pay").
- **Wages by person** — for a tax year whose W-2 wages are in, one line
  under Reported income on the Income page (or in a business's tax
  estimate): each earner's W-2 wages go to whoever held that role. If the
  role moved during the year, the wages are split by the pay each person
  received either side of the move.

## Not in this version

- **Bill and envelope tags** — a bill or an envelope does not carry a
  person of its own. Naming a bill's person saves its store's rule — or,
  for an envelope with no store, its category's rule (above) — so it
  reaches everything bought at that store or filed in that category, not
  just the bill's payments.
- **Net worth by person**, and by-person figures on Today, in the emails,
  the Month and Year views, the assistant and the exports. These show the
  household's figures only.

## Old owner labels

Before people existed, an account could carry a free-text owner label
(see [owners.md](owners.md)). When people came to the app, each distinct
label saved by then became a person — a label meaning everyone ("joint",
"shared", "ours" …) became Shared — and each account's label became its
person. That happened once: a label typed afterwards stays a label, and
adding people later does not turn it into anyone, so answer each
account's person in the short setup's accounts list (above). With two or more people the
Owner box leaves the account's edit row on the web and the phone, and the
person filter takes the owner filter's place on Transactions.
