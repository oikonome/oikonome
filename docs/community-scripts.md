# Community scripts — bring your own data source

Some data has no aggregator: a 401(k) portal, a bank Plaid dropped, a
retailer's order history. Oikonome's answer is deliberately NOT built-in
scraping — it's a **contract**: run your own script, on your own machine,
on your own credentials, and hand the results to the app through the same
doors everything else uses. Your script's brittleness stays yours; your
credentials never touch Oikonome.

These are **community scripts**. They live outside the app's support
boundary but inside its ecosystem: a documented plug-in shape, example
implementations in [`community-scripts/`](../community-scripts/), and
stable doors to push through.

## The contract (three doors, pick per source)

1. **The import hub** — POST a file to `/api/import` (multipart:
   `file`, `account_id`, `amount_sign`, and `new_account_name` to create
   the account the file lands in instead). CSV/OFX/QFX/QIF/PDF and several
   app exports are auto-detected; unknown CSVs get a column-mapping
   response. Idempotent: re-imports dedup against everything already
   known, and every batch is undoable.
2. **Purpose-built endpoints** — e.g. `POST /api/import/plan-activity`
   (`{plan, csv, balance?, mask?, provider?, institution?}`) for a
   workplace plan's activity CSV,
   `POST /api/import/costco` (`{receipts: […]}`) for Costco receipts with
   their line items (an item's `category` and `amount` are what splits a
   mixed receipt's charge across categories once matched; Amazon items
   get their `category` from the categorization LLM backend), `POST /api/import/coinbase`
   (`{items: […], accounts: […], transactions: […]}`) for a normalized
   Coinbase snapshot — rows the source stopped reporting are retired
   inside the pushed prefix — and `POST /api/import/amazon`
   (`{orders: […]}`) for Amazon order history, which the app then matches
   to card charges itself. All of them take a script token. More arrive
   as they earn their keep.
3. **Container exec (self-host power move)** — for full-fidelity upserts
   (balances, restatements, removed rows), pipe JSON into the app
   container and use the sync layer directly:
   `podman exec -i <app-container> python -c '<bridge>'` with
   `oikonome.sync.base` upserts. This is how host-side collectors feed an
   instance; the [coinbase example](../community-scripts/coinbase/) shows
   the full bridge pattern.

## Pushing store orders by order

`POST /api/import/amazon` has two modes. The ordinary push
(`{orders: […]}`) stores each row under the key you send and, when the
same order arrives re-dated within ten days, moves the stored row. That
suits one script that always reads the store the same way.

When more than one sender feeds an instance, or the same orders can be
read in more than one shape, push **by order** instead:
`{"by_order": true, "orders": […]}`. In this mode the app only adds rows.
It never changes or removes a stored row, and what it cannot decide
safely it refuses and lists. The full rule is in
[`specs/store-orders-by-order.md`](../specs/store-orders-by-order.md).

> **Do not mix the two modes on one instance.** An ordinary push beside
> rows that were pushed by order can re-date them or store an order a
> second time. If anything pushes by order, everything should.

### The body

```json
{"kind": "scrape", "source": "export", "by_order": true, "dry_run": false,
 "orders": [{
   "dedup_key": "<the row's key, see below>",
   "account": "main", "date": "2026-03-04", "amount": -18.75,
   "payee": "Amazon", "seller": "", "memo": "Fabrikam desk lamp",
   "category": "Shopping", "order_number": "900-0000001-0000001",
   "is_refund": 0, "payment_method": "Visa - 1234",
   "items": [{"title": "Fabrikam desk lamp", "price": 18.75, "quantity": 1}],
   "order_total": 18.75, "reading": "list"}]}
```

- One row per charge or refund. Purchases are negative; refunds are
  positive with `is_refund: 1`.
- `order_total` is what the order says it cost in all, the same on every
  row of the order. Rows that add up to more are refused.
- `reading` says how the rows were read, the same on every row of the
  order: `list`, `order_view` or `shipments` for the order's real rows
  (the three are treated alike), or `total_only` for a single row at the
  order's total when nothing finer could be read. A `total_only` row is
  stored only for an order the instance holds nothing of.
- `payment_method` is the method's name and, for a card, its last four
  digits at the end (`Visa - 1234`). A row paid from a store gift-card
  balance carries exactly `Gift card`. Such a row is stored but never
  matched to a bank charge, since no bank feed carries it.
- `source` is `plugin` or `export` (the default). It only decides which
  heartbeat the push stamps.
- `dry_run: true` decides everything and writes nothing; the answer is the
  same. A dry run with no orders is a connection check. It needs
  `"by_order": true` beside it: `dry_run: true` on an ordinary push is
  refused with a 400 and nothing is written. Both flags must be the JSON
  values true or false; the text "true" or a number is a 400.
- `new_account` names one account label that is new to the instance. A
  label the instance has never seen is refused without it, so a slip of
  spelling cannot start a second account.

### The key

`dedup_key` must be exactly:

```
account|order_number|YYYY-MM-DD|C or R|amount
```

- `account`: the label as sent; `main` when the row sends none.
- `C` for a purchase, `R` for a refund.
- `amount`: built from whole cents, never from float formatting: an
  optional minus, the dollars, a point and two digits. `-18.75`,
  `1000.00`, `-0.01`, `-19.90`.

For example, the row in the body above has the key
`main|900-0000001-0000001|2026-03-04|C|-18.75` (an example order, like
every value on this page).

The app builds the key from the row's own fields and refuses a row whose
`dedup_key` differs. Worked examples, including which payment methods
count as carrying a card's last four, are in
[`server/tests/fixtures/store_order_keys.json`](../server/tests/fixtures/store_order_keys.json);
test your script against that table.

### The answer

```json
{"ok": true, "by_order": true, "dry_run": false, "pushed": 3, "groups": 2,
 "account_known": true, "known_accounts": ["main"],
 "new": 1, "grew": 0, "same": 0,
 "added": ["<the key of each row added>"],
 "already_stored": [], "other_account": [], "unknown_account": [],
 "refused": [{"order": "900-0000002-0000002", "why": "sum"}],
 "amazon_match": {"matched": 1}}
```

- `pushed` is rows received, `groups` orders received.
- `new`, `grew` and `same` count orders: stored for the first time, already
  stored and gained rows, and already stored in full.
- `added` lists the keys of the rows added (on a dry run: that would be).
- `already_stored` lists orders the instance holds in a shape your rows
  could not be mapped onto; nothing was added to that side of them.
- `other_account` lists orders stored under another account label;
  `unknown_account` lists orders under a label the instance has never
  seen. `known_accounts` is the labels it has, and `account_known` says
  whether every label in your push is one of them.
- `refused` lists orders that were not stored, each with a `why`:

  | `why` | The order was refused because |
  |---|---|
  | `bad_row` | a row could not be read (date, amount, a text field), or its amount is zero, a fraction of a cent, or has the wrong sign |
  | `no_order_number` | a row names no order |
  | `key_mismatch` | a row's `dedup_key` is not the key its fields give |
  | `mixed_account` | its rows name different accounts |
  | `mixed_total` | its rows state different totals |
  | `mixed_reading` | its rows state different readings |
  | `no_total` | `order_total` is missing, negative or not an amount |
  | `unknown_reading` | `reading` is missing or not a known one |
  | `identical_charges` | two rows have the same key |
  | `total_only_shape` | a `total_only` order has more than one row, or a refund |
  | `sum` | its rows add up to more than `order_total` |

- `amazon_match` is the matcher's answer, or why it did not run; `null` on
  a dry run.

A refused order is never an error status: read the lists. The ordinary
push's answer is unchanged.

## The script convention (what a community script looks like)

A community script is one folder — in this repo under
[`community-scripts/<name>/`](../community-scripts/), or anywhere in your
own repo with the same shape:

```
community-scripts/<name>/
├── script.toml          # manifest: what it is, which door it uses
├── README.md            # setup, credentials handling, how to run
├── <name>_sync.py       # the script itself (self-contained)
└── systemd/             # sample unit pair: timer + service with
    ├── oikonome-<name>.service   #   ExecStartPost push
    └── oikonome-<name>.timer
```

**The manifest (`script.toml`)** is a few lines of metadata so humans and
tooling can tell scripts apart:

```toml
name = "coinbase"
description = "One line: what it collects and where it pushes."
source-kind = "api"            # api | scrape | file-export
doors = ["container-exec"]     # import-hub | endpoint | container-exec
schedule-suggestion = "daily"  # how often it makes sense to run
```

**The README** must cover setup end-to-end, and in particular how
credentials are handled. The rule: **credentials never live in the shared
folder** — never a literal in the source, never a file committed next to
the script. The *shared* copy must be safe to publish as-is. In your
*installed* copy, the convention is a `credentials.json` beside the script
(that's what `script add` writes) or an env-var-named config file (e.g.
`~/.config/oikonome-scripts/<name>/`), your choice via the env override.

**The script** should be self-contained (stdlib plus at most a couple of
ubiquitous deps like `httpx`/`cryptography`), take everything
machine-specific from environment variables, derive **stable original
IDs** from source data so re-runs upsert instead of duplicating, and
support `--dry-run` so a user can see what would be pushed before
anything is written.

**The systemd pair** shows the intended split: `ExecStart=` collects,
`ExecStartPost=` pushes — so a failed collection never publishes
half-scraped data, and a failed push never marks the collection bad.

## Authenticating pushes: script tokens

HTTP-door scripts (import hub, endpoints) authenticate with a **script
token** — mint one in the web UI under **Settings → Advanced → Script tokens** and put it in your credentials file:

```json
{ "url": "http://localhost:8042", "api_token": "oik_…" }
```

Tokens are deliberately narrow: they can push through the import
endpoints and update a manual account balance — nothing else. They can't
read your ledger, can't change settings, and are revocable one-by-one
(the panel shows each token's last use). They do **not** survive a
credential change: changing your password or login email, turning
two-factor on or off, or adding your first passkey revokes every token
you minted, so mint new ones for your scripts afterwards (see
[Account security](guides/security.md)). Prefer
one token per script, named after it. The older email+password login
fallback still works but puts your real login password on disk — migrate
when convenient. Container-exec scripts don't need either (they already
have host access).

Push-only means push-only, all the way down to the content:

- **No restore.** A token can push rows through `/api/import`, but a
  `.zip` there is a full-ledger *restore* — refused for tokens (403).
  Restore an export from a signed-in session instead.
- **Namespaced doors.** The endpoint doors only touch their own rows —
  the Coinbase door writes `coinbase-*` accounts and `coinbase:*`
  transactions and can't re-home or delete another source's data, no
  matter what ids or prefix the payload carries. The plan door refuses a
  `provider` that names another source's connection, or one the app keeps
  for itself (`manual`, `sfin-main`, `coinbase` and `coinbase-*`).
- **No cross-source pollution.** A token can push files through the
  import hub, but only into manual or import-fed accounts — never into
  an account a live aggregator (Plaid/SimpleFIN/MX) syncs, and never
  into an account another push script owns (Coinbase, a plan CSV).
- **No accidental wipes.** Absence from a push is only treated as a
  source restatement where the push actually restated: a payload that
  declares `full_replace: true` (the Coinbase example does — it always
  collects complete history) reconciles the whole account; anything else
  only prunes rows on the exact dates the push carries, so a partial,
  sparse, or empty collection never deletes existing history around it.
- **Rate-limited.** The doors accept a generous per-IP budget (well above
  any hourly collector); a runaway or leaked token can't hammer them.

### Behind a proxy, and pushing to more than one instance

Two things worth knowing before your first push to anything but localhost:

- **Send a User-Agent.** A hosted instance behind Cloudflare (or a similar
  edge) refuses the default `Python-urllib/3.x` signature outright — the
  request never reaches the app, and what you see is a `403` that reads
  exactly like a bad token. The examples set
  `User-Agent: oikonome-collector/1`; keep one in your own scripts.
- **`targets` sends the same payload to a second instance.** The examples
  accept an optional list beside the primary credentials:

  ```json
  {
    "url": "http://localhost:8042",
    "api_token": "oik_…",
    "targets": [
      {"name": "staging", "url": "https://staging.example.com",
       "api_token": "oik_…"}
    ]
  }
  ```

  Each target is pushed independently, one failure does not stop the next,
  and only the **primary** decides the exit code — a target that is down
  must not fail the run. Mint a separate token per instance: they are scoped
  per tenant, and one revocation should not silence every door.

## One-command install

The examples in this repo install with the manager:

```bash
./oikonome.sh script                 # list scripts + installed state
./oikonome.sh script add coinbase     # copy, credentials skeleton, timer
./oikonome.sh script remove coinbase  # disable timer (folder + creds kept)
```

`script add` copies the folder to `~/.local/share/oikonome/scripts/<name>`,
writes a `credentials.json` skeleton pointed at this instance (you paste a
token into it), and installs the systemd user units with paths rewritten —
then prints exactly what's left to do (mint the token, wire your collect
half, enable the timer). Nothing is scheduled until you enable it.

## Rules of the pattern

- **Schedule it yourself** (cron/systemd timer). Put the push in
  `ExecStartPost=` so a collection only publishes when it succeeded.
- **Original, stable IDs.** Derive each transaction id from source data
  (the source's own txn id, or a hash of date+amount+description at
  minimum) so re-runs upsert instead of duplicating.
- **Signs**: positive = money out. Match it at your boundary.
- **Never store credentials in anything shared.** Your collector's
  secrets are your own ops problem — the installed copy's
  `credentials.json` (or your env-pointed file) stays on your machine,
  never in a checkout you publish.
- **Expect breakage.** Sites change. A script failing must never take
  anything else down (the `-` prefix on ExecStartPost, isolated timers).

## Support boundary (please read)

Community scripts are **unsupported by design**. Oikonome supports the
doors — the import APIs, their dedup and idempotency guarantees — not
what you send through them or how you obtained it. Scraping may violate
your institution's terms of service; that trade-off is yours. If your
bank is supported by SimpleFIN or Plaid, use those instead — that's what
they're for. And if the app has a **native connector** for your source
(Coinbase does: link an API key with `POST /api/accounts/coinbase/link`;
no screen does this), prefer it over a script — the
examples exist to show the plug-in shape, not to replace connectors.

## Contributing a script

PRs adding a folder under `community-scripts/` are welcome if they follow
the convention above and contain **zero personal data** — no account ids,
usernames, masks, labels, or keys; parameterize everything. Scripts are
accepted as examples, not as supported product surface.
