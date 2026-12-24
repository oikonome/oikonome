<p align="center">
  <img src="webapp/public/icon.svg" width="120" alt="Oikonome logo" />
</p>

<h1 align="center">Oikonome</h1>

<p align="center">
  <b>Self-hosted personal &amp; family finance that emails you one honest answer every morning: are you on budget today?</b>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/license-AGPL--3.0-blue" alt="License: AGPL-3.0" />
  <img src="https://img.shields.io/badge/self--hosted-%E2%9C%94-2ea44f" alt="Self-hosted" />
  <img src="https://img.shields.io/badge/status-live-2ea44f" alt="Status: live" />
  <img src="https://img.shields.io/badge/stack-FastAPI%20%C2%B7%20Postgres%20RLS%20%C2%B7%20React-informational" alt="Stack" />
  <a href="https://oikonome.com/donate"><img src="https://img.shields.io/badge/donate-%E2%99%A5-e05d7c" alt="Donate" /></a>
</p>

<p align="center">
  <a href="docs/quickstart.md">Quick start</a> ·
  <a href="docs/">Documentation</a> ·
  <a href="https://demo.oikonome.com">Live demo</a> ·
  <a href="#features">Features</a> ·
  <a href="#security--privacy">Security</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="https://oikonome.com">oikonome.com</a>
</p>

<p align="center">
  <a href="https://demo.oikonome.com"><img src="docs/screenshots/1-today.png" width="880" alt="The Today page: the verdict, the number left to spend today, and the biggest spends behind it" /></a>
</p>

<p align="center">
  <b><a href="https://demo.oikonome.com">Try the live demo</a></b> — synthetic data, resets every hour, nothing to install ·
  <a href="https://oikonome.com/#tour">Watch the 60-second tour</a>
</p>

---

> [!WARNING]
> **Oikonome is young and under active development.** Expect bugs and
> breaking changes between releases. It is a budgeting tool, **not a
> system of record** — keep your own financial records, and never treat it as
> the only copy of your data. Provided without warranty (see [LICENSE](LICENSE.md)).

This repository is the **self-hostable product** — every feature, on your
own hardware, forever. A hosted service run by the maintainer exists at
[oikonome.com](https://oikonome.com) for people who would rather not run it
themselves. To use the mobile app against your own instance, build it
yourself (see [specs/mobile.md](specs/mobile.md)).

## Documentation

Full setup, importing, reverse-proxy, master-key, and troubleshooting guides
live in **[docs/](docs/)**. New here? Start with the
**[quick start](docs/quickstart.md)** — a self-host instance in about five
minutes.

## Try the live demo

**[demo.oikonome.com](https://demo.oikonome.com)** runs the real app, no
install required. The sign-in screen has **credentials pre-filled** — just
continue. Everything you see is **synthetic sample data**, and the whole
instance **resets to a clean state every hour**, so click around freely.

## Why Oikonome

Most finance apps want you to *open them*. Oikonome is built the opposite way —
around a single daily email, so the tool does the checking, not you.

- **The daily verdict email is the product.** One plain message each morning:
  on budget, over, or under — plus the single number to hit today, a cash-flow
  forecast, and the *why* when you're over. No dashboard habit required.
- **Your data, your hardware.** It runs on a box you own. No ads, no data
  selling, no telemetry, no lock-in — and categorization happens on-box via a
  bundled local LLM, so nothing about your finances leaves your server.
- **Bring your data your way.** Live feeds via Plaid, MX, or SimpleFIN (your
  own keys), community API scripts, or plain-file imports — all de-duplicated,
  idempotent, and one-click reversible.
- **Multi-source and resilient.** Link two sources to one real account: the
  healthiest live source serves the data and the rest stand by as automatic
  backups, so a flaky aggregator never leaves you blind or double-counts.

## Features

| Capability |
|---|
| Daily budget verdict email (on / over / under + today's number), ending in a *Needs you* section whose buttons confirm a bill or file a charge without signing in — and a Today page that leads with the same number, one sentence on how the month is going and the one next thing to do |
| 60-day cash-flow forecast in three card views (your usual, pay all cards today, pay on the due date), with each card's due dates marked and what is still on the cards at each low |
| A forecast that grades itself: every night it keeps what it predicted, checks it against your real balance, and shows its track record ("How has the forecast done?") with why it missed on any day |
| Cash Flow report — flow picture, left over by month with a 60-day forecast tail, spending & income breakdowns with income by source (every Spending figure opens the exact charges it counted), and interest & fees paid by year |
| Debt payoff planner — every card and loan on one schedule (loans you typed in included; cards paid in full each month listed apart), avalanche or snowball, with an extra-payment what-if and the debt-free month |
| Automatic recurring-bill detection with evidence + approve, adjust or reject — or enter bills yourself with new-bill detection off |
| Budget by category or by one number (this month's income less its bills less what you save, judged as left or over) — one switch, the category plan kept as you left it |
| Envelope budgets — monthly **and** lumpy annual pools; a first month paces from the day the ledger begins, with suggestions scaled from the days seen so far |
| Retirement projection led by a replay of every past market since 1928, with your saving read from the ledger |
| Savings goals measured from the ledger, each with a target and date read against its own schedule: on track or behind, however your deposits arrive |
| Lifetime income history from SSA earnings records, IRS transcripts, 1040s and W-2s — every stored document listed with the years it wrote, removable with a 30-day put-back |
| Bank sync — Plaid · MX · SimpleFIN, on your own keys; several banks in one Plaid sign-in |
| File imports — CSV · OFX/QFX · Quicken QIF · Mint · YNAB · PDF, one file or a whole folder at once (run in the background); re-importing a file corrects rows an earlier version read differently; one history window (last month to everything) bounds every import and new bank link |
| Multi-source accounts with automatic failover |
| Receipt & check image parsing (vision line-items, each counted once at what it cost and checked against the charge); one slip counts once (the same file attached twice is one receipt; two that only read alike both count until you answer *Same receipt* or *Two purchases*); a return slip on its refund counts back; a check's payee asked once and kept; snap a receipt before the charge posts and it matches itself when the charge arrives; a mixed Costco or Amazon order splits its charge by the items' categories |
| Local-LLM categorization — data never leaves the box |
| Net worth over time, with an estimate of advisory fees your broker does not itemize and money-in overrides for in-kind transfers, both set in Settings |
| Merchant identity you control — logos, chain outlets under their brand, rename, merge spelling variants, undo |
| Transaction provenance — check number, payment channel, location, line of business, and *why* a row has its category |
| Split one charge across several categories by hand |
| Ledger search with money out / in / net, the average per visit and spending per day for any month, category or date range — and a CSV or .xlsx download of exactly the rows a view shows |
| Ask-your-ledger assistant — a chat of conversations over read-only summaries, answered by the on-box model; draws charts and tables, keeps every conversation for the household, and saves one as a self-contained HTML report |
| Business / self-employed tracking — entities, P&L, Schedule C lines, owner's capital (costs paid personally included), owner transfers, mileage, estimated tax, federal and state deadlines |
| Spending by person — say whose each charge is (by account, card user, Amazon account, store or category rule, or by hand, split by percent if need be) and see each person's part on Spending, Budget, Bills, Merchants and Transactions; income by person too, from whose pay each paycheck is, with W-2 wages by person; the household's own figures never change |
| Household logins — members and view-only readers with their own second factor and email preferences, and an activity log of who changed what |
| Continuity packet — one printable PDF of the accounts, debts, bills, income and businesses, for whoever has to run the household without you |
| Passkeys / TOTP 2FA, per-tenant encryption at rest |
| Email, SMS (your own Twilio credentials) and push delivery of the summaries |
| Webhooks, a Prometheus `/metrics` exporter, Home Assistant sensors, a local MCP server and an MCP endpoint on the instance itself (off by default) — on read-only tokens |
| One-command manager (install / backup / restore / upgrade), with a database snapshot before every upgrade, a documented rollback, a configurable backup folder the admin console also reads, and a self-refreshing "back in a moment" page behind the bundled HTTPS proxy while the app restarts; an announced restart (the admin console's reboot, or the nightly reboot when the host has an update waiting) gives everyone signed in a countdown, then a page that brings them back by itself |
| Accessible on both apps — every chart says its figures in a sentence with a **Show numbers** table, keyboard and screen-reader reachable controls, reduced motion honoured, phone text that grows without cutting money short |
| Native iOS and Android app with a home-screen widget — it offers the store's newer build when one exists; source in `mobile/`, built pinned to your own server |

<sub>Nothing here is gated: a self-hosted instance has every feature, with
no tiers and no license checks.</sub>

## Security & privacy

A finance app earns trust by keeping your data on your own machine and hard to
reach even if that machine is breached.

- **Self-hosted, zero telemetry.** Nothing about your finances leaves your
  server. No analytics beacon, no phone-home.
- **On-box categorization.** Transaction text is classified by a bundled local
  LLM — it is never shipped to an external AI provider.
- **Nothing loads from a third party.** Merchant logos are fetched once by your
  instance, cached there, and served from it, so a page full of logos tells the
  aggregator nothing about when you looked at your ledger — and the daily email
  fetches nothing from the web: its chart and the brand mark travel inside the
  message itself, so opening it cannot be tracked.
- **Yours to wire up.** Webhooks post signed events to whatever you run beside
  it, `/metrics` feeds Prometheus, a read-only summary feeds Home Assistant,
  and a one-file MCP server lets your assistant read the books — every one on
  a token that can read and nothing else, and every webhook is signed
  ([docs/integrations.md](docs/integrations.md)).
- **Envelope-encrypted secrets.** Aggregator tokens and API keys are sealed
  with a **per-tenant envelope** under a master key you control (see
  [docs/master-key.md](docs/master-key.md)); a raw database dump reveals no
  usable credentials.
- **Tenant isolation enforced by Postgres RLS.** Every domain table carries
  row-level security keyed to the tenant, so isolation is enforced at the
  database — not just in application code — and the test suite verifies it on
  every run.
- **Strong auth.** Argon2id password hashing, TOTP 2FA, and passkeys/WebAuthn.
  A password reset alone can never strip a second factor: losing the password,
  the authenticator *and* the recovery codes at once takes either a seven-day
  cooling-off recovery that the account can cancel from any channel, or an
  operator who has checked who is asking.
- **You own the keys and the exits.** Bank connections use *your* Plaid / MX /
  SimpleFIN credentials, and you can export or delete everything at any time.

Found a vulnerability? Please report it privately — see
[SECURITY.md](SECURITY.md) (security@oikonome.com), 48-hour response
commitment.

## Quick start

```bash
git clone https://github.com/oikonome/oikonome.git && cd oikonome
./oikonome.sh install
```

`./oikonome.sh` is the single entry point — `install`, `upgrade`, `status`,
`logs`, `backup`, `restore`, `reset`, `uninstall`. Everything (code, config,
database) lives in one folder; add automatic-certificate TLS with
`./oikonome.sh https <domain>`. The installer runs a guided setup wizard on
first boot — appearance, accounts and how much history to bring in, bills
and budgets (found for you or entered by hand), and daily email and push.

Requires a container runtime (Docker or Podman) with Compose. The local LLM
for categorization is bundled — no external AI account needed. Full walkthrough
in the **[quick start guide](docs/quickstart.md)**.

## Tech stack

- **Server** — Python / FastAPI, PostgreSQL 18 with **row-level-security**
  multi-tenancy, psycopg 3 (plain SQL, no ORM), arq + Redis for background jobs
  (scheduled bank sync, nightly detection, the morning email sweep).
- **Web** — React + Vite + TypeScript SPA, served by FastAPI at `/app`.
- **Categorization** — a bundled local LLM classifies transactions on-box.
  Optionally add your own AI backends (local or cloud, any OpenAI-compatible
  endpoint) under Settings → Advanced → AI and route each task — assistant,
  categorization, receipts — to a different one.
- **Packaging** — Docker / Podman Compose, one folder, one manager script;
  Caddy provides automatic-certificate TLS. The image installs exactly the
  committed, hash-checked resolution of the server's dependencies
  (`server/requirements.txt`), the same one the test suite runs on.

See [DEVELOPMENT.md](DEVELOPMENT.md) for the fuller
architecture and how to run the test suite — a comprehensive `unittest` suite
(no pytest dependency; `make test` runs it) that exercises every feature
against a real Postgres and doubles as a continuous check of tenant
isolation.

## Running it for other people

One instance normally holds one household. `OIKONOME_HOSTED=1` switches it
to the shape an operator running it for others needs — accounts arrive by
invite instead of the setup wizard, a second factor is mandatory, the
operator console is passkey-only, and the operator's own mail account sends
the household mail. See [docs/deployment-modes.md](docs/deployment-modes.md),
and [DEVELOPMENT.md](DEVELOPMENT.md) → *Extension points* for the entry
points an operator's own add-on package registers through.

## Screenshots

All data shown is synthetic. For a hands-on look, the
**[live demo](https://demo.oikonome.com)** is the same build with a
seeded household.

| Today | Bills | Cash flow |
|---|---|---|
| ![The daily verdict: on budget or not, and the number to keep under](docs/screenshots/1-today.png) | ![Recurring bills detected from the ledger](docs/screenshots/2-bills.png) | ![Cash forecast to the end of the month](docs/screenshots/3-cashflow.png) |

| Transactions | Budget |
|---|---|
| ![The ledger with merchant identity and categories](docs/screenshots/4-transactions.png) | ![Budget with envelopes and caps](docs/screenshots/5-budget.png) |

## Contributing

Contributions are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). File bugs
as [Issues](https://github.com/oikonome/oikonome/issues) (attach the
diagnostic bundle from the in-app **/doctor** page). Questions, setup help,
ideas and show-and-tell live in
[Discussions](https://github.com/oikonome/oikonome/discussions); anything
about a hosted account goes privately to
[oikonome.com/support](https://oikonome.com/support). Each release is
announced under [Releases](https://github.com/oikonome/oikonome/releases).
From inside a running instance, the **💬 Feedback & bug reports** tab does the
same job in one step — pick *Report a bug*, say what happened, what you
expected and where, and it packages the health bundle with it.

## Support the project

Self-hosting is free forever and always will be — no feature gates, no
telemetry, nothing held back. If it's useful to you and you'd like to help
keep it that way, **[oikonome.com/donate](https://oikonome.com/donate)** takes
one-time gifts (pick your amount) or a small monthly amount.

Donations are not required for anything and buy no features.

## Contributors

Each commit here is a release, and accepted contributions are credited in
the release commit that ships them — see [CONTRIBUTING.md](CONTRIBUTING.md)
and [HISTORY.md](HISTORY.md).

## License

[GNU AGPL-3.0-or-later](LICENSE.md): free software — use, modify, self-host
and redistribute freely; if you run a modified version as a network service,
you make your modifications available under the same license. Releases
that shipped under FSL-1.1-ALv2 stay available under those
terms.

Third-party data redistributed with the app is credited in
[NOTICE.md](NOTICE.md).
