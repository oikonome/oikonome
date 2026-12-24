# Troubleshooting

**Start at /doctor** (System health). Every check below matches a row on
that page. The household's setup on it — the mail relay's and AI
endpoint's addresses, model names, a last run's error words, who the
daily email reaches — is shown to the owner only; a member or viewer
reads that the relay and endpoint are configured and whether they
answer.

### database
Container can't reach Postgres: check that the `postgres` service is
healthy (`docker compose ps`). `OIKONOME_DSN` is **not** yours to set in
`.env` — `compose.yaml` passes a connection URL with no password in it,
and `OIKONOME_APP_PASSWORD` beside it; the app adds the password itself,
so `OIKONOME_APP_PASSWORD` is the variable to check. A password typed by
hand may hold any character (wrap one holding a `$` in single quotes); it
is never pasted into the connection URL. Redis works the same way:
`REDIS_URL` carries no password and `REDIS_PASSWORD` sits beside it.

**Postgres major upgrade.** When a release moves the bundled Postgres to a
new major version (16 → 18, say), `./oikonome.sh upgrade` migrates
your data folder in place: it first builds the new major's database image
(while the old server still runs — a failed build changes nothing), dumps
everything with the old server from a copy of the folder
(`data/postgres.pg<old>-reading`, deleted after the dump), initialises the
new major in a folder of its own (`data/postgres.pg<new>-loading`), checks
the server that came up really is the new major, serves that folder and has
nothing in it, reloads, and compares the two databases: row counts, tables,
indexes, constraints, row-level security and policies, grants, functions,
triggers and sequence values. It needs free disk space of about one and a
half times the database, and stops before the app does when there is less.
Only then does it swap the folders: the old one becomes `data/postgres.pg<old>-<stamp>`
and the new one `data/postgres`. Nothing is deleted — remove the old folder
once you are happy. An upgrade that fails or is interrupted before the swap
leaves `data/postgres` as it was, with the app stopped: fix what it named (a
full disk, usually) and run `./oikonome.sh upgrade` again. Until then the
app can be started as it was with `docker compose up -d` in `docker/`: the
old database image is the one in use until the folders are swapped. When the new
server refused the data, the dump it was loading is kept beside the data
folder (`data/postgres.pg<old>-to-<new>-<stamp>.sql`, with a `.log`) so the
cause can be looked up. It holds your whole database in plain text, readable
only by you; the next upgrade that succeeds deletes it. To go back to the
previous release after a finished upgrade, check it out, stop the stack, put
the old folder back as `data/postgres`, and rebuild the database image
(`docker compose build postgres` in `docker/`) before starting it, since the
image then in use is the new major.
**The data folder can't be a mount point itself**, because a mounted folder
can't be renamed: the upgrade says so before it stops anything. Stop the
app, move the database into a folder on that disk, point `OIKONOME_DATA_DIR`
in `docker/.env` at that folder, and start the app again. **If the upgrade
says the database server uses another folder,** an old database lies in the
default place while `docker/compose.override.yaml` mounts the one you use:
rename the leftover folder and run the upgrade again.
**If the app opens empty after an interrupted upgrade** (it asks you to
create an account, as on a new install), do not set it up again: your data
is safe in a folder beside `data/postgres`. Run `./oikonome.sh upgrade`
again. It recognises your database by its identifier, puts it in place, and
keeps the empty one as `data/postgres.set-aside-<stamp>`.
If the container logs show *"database files are incompatible
with server"*, the migration did not run (e.g. `docker compose up` was run
by hand instead of `./oikonome.sh upgrade`); run `./oikonome.sh upgrade` and
it will. External/managed databases are untouched — upgrade those with your
provider's tools.

**The bundled database image.** The `postgres` service is built
locally, from the official `postgres:<major>-alpine` image pinned by
digest in `docker/postgres/Dockerfile`, with Alpine's `su-exec` in place
of the `gosu` binary upstream ships (same entrypoint, same server, same
data format — a data folder moves between this image and the official
one either way). It is tagged `oikonome-postgres:<project>`, so a
pull never updates it; `./oikonome.sh install` (or `docker compose build
postgres` in `docker/`) rebuilds it. The build fails, naming the line
to change, if the pinned digest is another major than `base_image` in
`compose.yaml` or upstream's runtime settings moved.

### bank sync (worker) / nightly detection (worker) / daily email
"never ran" or stale: the worker container isn't running or can't reach
Redis. `docker compose logs worker`. All three heartbeats are written
only on SUCCESS — a "running" worker that errors still shows stale here,
by design. Bank sync counts as a success when at least one connection
synced; its row then names how many failed ("3 ok, 1 failed"), and each
failing connection has its own row below. The daily email row stays green
on a day the worker deliberately sent nothing, and says why: no budget is
set yet, or there is no confirmed, unmuted address to mail.

To tell a live worker from a hung one without waiting for a heartbeat:
the worker rewrites the Redis key `arq:queue:health-check` every minute
and the key expires a second after the next write is due, so
this, run in `docker/`, prints a number up to 61 while the worker is
polling and `-2` (no such key) once it has stopped for more than a minute:

```
docker compose exec worker python -c "import redis; from oikonome.envurls import redis_url; print(redis.from_url(redis_url()).ttl('arq:queue:health-check'))"
```

### <bank name> (<aggregator>)
`error:*` status: the aggregator connection needs re-auth. SimpleFIN:
check your bridge subscription. Plaid: re-link.
A bank you **disconnected** yourself stays that way until you bring it
back — MX and SimpleFIN from the account's ✎ row (**reconnect**), a whole
SimpleFIN bridge by connecting a new setup token; see the Accounts guide.

### token encryption
`OIKONOME_MASTER_KEY` unset — tokens and TOTP seeds stored plaintext.
Generate one (`python -m oikonome.db.crypto`), add it to `docker/.env` and
apply it: `cd docker && docker compose up -d` (a plain `restart` keeps the
old values).
Existing plaintext bank tokens and stored secrets are swept to
ciphertext when the worker next starts, which applying the key does —
nothing waits for a connection to be re-saved; TOTP seeds are swept the
same way.

### SMTP
`OIKONOME_SMTP_HOST` unset or wrong: the daily email can't send. Test
your SMTP credentials with any mail client first.

**Mail worked, then silently stopped.** Many cloud hosts block outbound
25/465/587. Switch `OIKONOME_SMTP_PORT=2525` — most relays accept it — and
recreate app + worker. The worker probes the
relay every half hour; when the path is dead the admin console shows a red
"Outbound mail is failing" banner, Doctor gets an **outbound mail** row, and
on a self-hosted instance every invite / reset link the app could not
email is written to the container log (`docker compose logs app | grep
"link"`); a hosted instance redacts the link instead — resend from the
admin console once mail works.

### no daily email at all, and SMTP is fine
Check whether a budget is set (**Budget** → Food and Everything-else). The
scheduled daily verdict is skipped while there is no plan to judge, since
the only thing it could report is "on budget, $0 of $0". Suggested
first-month figures do not count until you save them. **Send today's
email now** (its own card under Settings → Notifications, for the owner) still sends
on demand if you want to see the message. Doctor's daily email row says
*not sent: no budget is set yet* when this is the cause.

### the schedule says "nobody receiving it"
The Settings list and the cadence editor show each email's schedule with
who it actually reaches. **daily 9am · nobody receiving it** means it is
switched on but nothing would arrive anywhere: every address is muted,
unconfirmed or has turned it off, no browser or phone takes its push, and
no verified number takes a text. The line then says why, for the
channels that cadence uses: "daily 9am · nobody receiving it — your
address is muted, an invite is not accepted yet", or "— no browser or
phone takes its push" when only its push is on. **(no mail relay)** means no mail relay
is set up, so no address receives mail at all (Settings → Advanced → Email server (SMTP), or the
instance's `OIKONOME_SMTP_*`); *mail relay held until you confirm it*
means a relay saved in Settings is paused after a credential change until
the owner presses the banner's resume, and *refused by the address
policy* that the instance will not send through it. System health's daily
email row says the same thing in the same words. The setup wizard's last
step promises a first email only when someone would receive it.

### someone you added isn't receiving it
Adding an address invites it; it does not enrol it. The person is emailed
once and starts receiving the daily summary only after they accept — until
then **Settings → Notifications** shows their row as *invite sent*, and nothing
else is ever sent to that address. If the invitation went astray, use
**Resend** on the row (it rotates the link, so the old one stops working).
Someone who signs in to the household has the same **Resend** on their
row under *People who sign in*, and **Take off the list** there takes
their address off the mail list without touching their login (removing
the login is under Settings → Household). The question it asks is read
from a fresh copy of the list: when theirs is the only address left, it
says that with nobody on the list everyone who can sign in gets the
household's email again. If it said others stay on the list but another
device took them off meanwhile, nothing is changed and you are told so —
read the list again before deciding.
Restored backups are the other common case: invitations are control-plane
state and don't travel in an export, so a restored recipient shows *not
invited* and needs one click to be asked again.

### mail that sends but never arrives
A mistyped address is accepted by every check there is — `@gmaill.com`
parses fine and is a real domain — so the only symptom is silence.
**Settings → Notifications** lists every recipient with whether the instance's mail reaches
them. An address the mail server permanently refused is marked *not
arriving*, with the reason it gave, and its scheduled sends are **paused**:
mailing a dead address every morning is how a sender's reputation gets
burned for everyone else on it. Confirming the corrected address restarts
delivery. A fault of the relay itself (a rejected login, a From address it
will not send for, a quota) marks nobody: the mail resumes by itself once the
relay works again.

Relays that suppress bad addresses (Postmark, SES, …) stop bouncing after
the first failure and start refusing the send instead — so the app watches
for both. If your relay can post bounce webhooks, point it at
`/api/email/webhook` and set `OIKONOME_EMAIL_WEBHOOK_TOKEN` (see
`docker/.env.example`); without it the refused sends are still detected,
just one send later. Nothing here is required — leave the token unset and
the endpoint does not exist.

### the email is dark (or plain text) when you expected otherwise
Email follows the household's theme, not the device: only **Light** sends
light email; **Auto** and **Dark** both send dark, because a mail client
cannot be asked what the device prefers. An address whose **Plain-text
email** box is ticked (Settings → Notifications, *Who gets household email and push*,
or your own **My email and push** card) gets text only, with no formatting or
charts — untick it for the designed email. A few messages (confirming an
address, invitations, notices about an unconfirmed account) are always
sent designed. A link in the designed email is one button; the address
itself is in the message's text part, which is what a mail client that
shows no buttons displays.

### ledger
Zero transactions: connect a bank or import a file — see
[importing.md](importing.md).

### unlinked capital
A capital contribution or reimbursement recorded for a charge that was later
deleted, from before a deleted charge took its movement along. It still
counts on the business's capital account. The **Unlinked capital** card lists
each one with its date, business and amount; the household owner removes the
wrong ones with **Remove**. Nothing is removed automatically. The card shows
on hosted instances too, at /doctor. An entry shown greyed as *Not counted*
under Owner equity is a different thing: it is not on this list and is not
counted until you answer that a matching transfer is the same money — see
[the business guide](guides/business.md).

### merchant logos aren't showing
Three ordinary reasons, in the order worth checking. **Show store
logos** may be off (Settings → App & display) — that hides them everywhere.
The merchant may not have been identified by an aggregator that supplies
logos: file imports and SimpleFIN carry no merchant identity of their
own, and rows fall back to a two-letter mark. Or the merchant is simply
one the provider has no logo for. Imported rows *can* pick up a logo —
either by matching a merchant a Plaid connection already identified, or
through **Describe imported history with Plaid** under Settings → Banks & data (see the import-history guide). The logos themselves are
fetched by the instance, not by your browser, so an instance with no
outbound internet access shows monogram marks and nothing else.

### sign-in or signup says the server is briefly busy (503)
Checking a password is deliberately memory-hard: each check holds about
64 MiB while it runs. So only a few run at once
(`OIKONOME_ARGON2_CONCURRENCY`, default 3); the rest wait in line for up
to `OIKONOME_ARGON2_WAIT` seconds (default 5) and are then answered
**503** with a `Retry-After`, rather than the container running out of
memory and restarting for everyone. The same 503 answers any request when
the database has no free connection, or when another change holds the same
account (*"another change to this account is in progress"*). They clear
on their own; submit again after a few seconds. On a machine with more
memory and cores, raise the concurrency in `docker/.env`, keeping
concurrency × 64 MiB well inside the app container's memory limit.

### "the connection was lost while this was being saved" (504)
The database connection broke while the app was saving, for example because
the database restarted. The change may or may not have gone through, so look
at the page again before you repeat it. A 503 is different: there nothing was
saved, and you can simply try again.

### "server is busy" reading a receipt, or the Assistant refuses
Both are deliberate limits, not failures. Reading a receipt photo and
answering an Assistant question each hold a lot of memory and a worker
thread, so only a couple run at once on an instance: an extra receipt
parse waits briefly for a slot and, if none frees in time, is marked
**failed** with a *server is busy* note — the nightly sweep tries that
receipt again on its own for 7 days after it was uploaded, so there is
no need to re-parse it by hand; only one still failed after that week
needs a manual re-parse; an extra
Assistant question is refused outright — waiting in line would hold the
very thread the limit exists to spare. Wait a moment and retry. When several
households are reading receipts at once, a free read slot goes to the
household using the fewest, so one household's big batch cannot hold every
slot while another waits; a household on its own can use them all. On a big machine, raise
`OIKONOME_RECEIPT_PARSE_CONCURRENCY`, `OIKONOME_RECEIPT_PARSE_WAIT_S`,
`OIKONOME_RECEIPT_READ_SLOTS`, `OIKONOME_RECEIPT_READ_WAIT_S`
and `OIKONOME_ASSISTANT_CONCURRENCY` in `docker/.env`; the defaults suit
a small container. Each photo being decoded is a process of its own that
may use up to 384 MB, so raise the app container's memory limit along with
`OIKONOME_RECEIPT_PARSE_CONCURRENCY`.

### a page says "This page did not load"
Something on that page failed while it was drawing; the menu still
works, and moving to another page clears the card. A tab left open
across an upgrade asks for page code the new release no longer has, and
reloads itself once to fetch the current one, landing back on the same
page. If the card stays, press **Reload**; if it comes back after that,
check the browser console and `docker compose logs app`.

### a new bank shows "first sync pending", or syncs lag behind
When a bank link finishes, the connection is saved at once and its first
pull of history runs in the background on the worker — a couple of years
of transactions can take a few minutes, and the accounts fill in when it
lands. If that, or ordinary syncs, lag well behind on a busy instance,
the worker is short of threads: every background job runs in one of
`OIKONOME_WORKER_THREADS` (default: the worker's pool size plus two), and
the worker takes two fewer jobs at once. Each running job holds about one
database connection, so raise `OIKONOME_WORKER_POOL_MAX` in `docker/.env`
(as far as your database's connection limit allows — on a managed
database, less the slots the provider reserves for its own agents, which
its plan states) and apply it with
`docker compose up -d`; the thread count follows it. At most
`OIKONOME_FIRST_SYNC_CONCURRENCY` (default 3) new banks pull their first
history at once, so a burst of new links waits its turn rather than
crowding out ordinary syncs.

### an upload is refused or times out
Uploads are the one request shape that costs an instance real memory
before anything has decided whether to accept it, so they are bounded at
the door. Five refusals you may meet, none of them a fault:

- **"too many uploads — try again later"** (429) — more than 60 uploads
  from your address in a minute. A person importing a folder never
  reaches it; a script in a loop does.
- **"too many uploads in flight — try again in a moment"** (503) — the
  instance is already taking as many bodies at once as it will hold, or
  your address is holding its share of them. Retry; the slot frees as
  soon as one finishes arriving.
- **"upload timed out — the body stopped arriving"** (408) — the
  connection went quiet for 20 seconds mid-upload, as a dropped Wi-Fi
  connection does. Re-send the file.
- **"upload timed out — the file was still arriving when its time ran
  out"** (408) — an upload has five minutes to arrive, and an export ZIP
  you restore on its own has up to thirty, as long as it keeps moving at
  about 1 Mbit/s or better (a full 500 MB needs a little over 2). Send it
  from a faster connection, or from a computer on the server's own
  network.
- **"these files total more than 60 MB — import the folder in smaller
  batches"** (413) — a folder analyze is sent as one request, so the
  whole folder counts against one limit. Select part of the folder,
  analyze and run it, then do the rest.
- **An HTML "413 Request Entity Too Large" or "504 Gateway Timeout"
  page** instead of one of the messages above — that answer came from a
  reverse proxy in front of the app, not the app. Raise the proxy's body
  limit and read timeout as shown in [the reverse-proxy
  guide](reverse-proxy.md#upload-size-and-time-limits).

Beyond the uploads themselves, **analyzing a folder or a tax document is
limited to 20 attempts an hour** and a single-file import to 60. These
are fixed, not `.env` settings.

Everything that is *not* a file upload — signing in, saving settings,
ordinary API calls — is capped at a **1 MB** request body, which is far
more than any of them legitimately send.

### running a folder import says "another folder import is still running"
A household runs one folder import at a time, and the import runs in the
background after you press Import, so this (a 409) means an earlier batch —
started here, in another tab or by another member — has not finished.
Nothing is lost: the refused batch stays analyzed, so wait for the other
import to finish and press Import again. If the batch has expired by then,
the message says to re-analyze the files instead.

### a PDF is refused as too large
Separate from the upload limits above, a PDF is measured by what it
unpacks to before anything reads it: at most about **1.5 MB** of drawing
content per page, **40 megapixels** of embedded images per page, 500
pages, and about 2 MB of extracted text. These are fixed, not `.env`
settings. The messages:

- **"this PDF expands past the size limit for a statement"** (or the
  *text-size* limit) on the Import page — usually a scanned or
  image-heavy statement. Download the same period as **CSV or OFX/QFX**
  instead; if the bank offers only PDFs, a statement re-exported or
  printed to PDF from the bank's site often comes out much smaller.
- **"this PDF's first page expands past the size limit — try
  re-exporting it, or upload an image"** on a receipt — save or
  screenshot the receipt as a JPEG/PNG and attach that.
- **"this file is far larger than any tax document"** on the tax-document
  card — a plain-text upload is capped like a PDF's extracted text;
  upload the transcript, W-2 or return itself rather than a bundle.

Running the server outside the provided container image? These checks
need **pypdf 7.2 or newer, below 8** (`server/pyproject.toml` pins it).
An older pypdf can be made to use far more memory by a crafted PDF —
upgrade it, or reinstall the server package.

### the daily email's "Needs you" section has no buttons
The buttons link back to your instance, and recurring mail only carries
links to `OIKONOME_BASE_URL` when it is `https` on a real domain — a bare
IP or a `.lan`/`.local` name is exactly what mail providers filter. Set it
(`./oikonome.sh https <domain>` does) and the next email has buttons.
Only owners and members get the section at all; a viewer's copy stops at
the timeline. A button that says its work is already done is right —
someone settled it in the app first; a category button names the category
the charge is under now and changes nothing. A button that says email
buttons are off means the household can't be changed right now (read-only
billing, a suspension, or — on a hosted instance — no second factor
enrolled yet); sign in to see what it needs. Muting an alert from its email
still works on a read-only household. Links older than seven days,
or sent before a master-key rotation, are dead; use the next morning's.

### Prometheus marks the target down, or a sensor reads nothing
Try the door by hand:
`curl -H "Authorization: Bearer oik_…" https://<your instance>/metrics`.
A refusal is always a JSON reason, never the sign-in page. `401`: the
token is missing, mistyped or revoked — a password or email change
revokes every script token, so mint a new one. `403 … push-scoped`: the
token is a script token (Settings → Advanced → Script tokens, a
collector's); integrations need an integration token (Settings →
Advanced → Integration tokens). `429`: a read token gets 600 requests
an hour per address; scrape less often. If `curl` works but the scraper
does not, look at the reverse proxy — an auth layer in front of the whole
site swallows the bearer header (see [reverse-proxy.md](reverse-proxy.md)).

### a webhook stopped firing
Settings → Advanced → Webhooks → the webhook's **deliveries** shows the last
twenty and what the receiver said. Failed deliveries retry for about
fifteen hours; thirty failed attempts in a row switch the webhook off,
and Settings says so. Fix the receiver, press **Send a test**, then tick
the webhook back on. A LAN address is fine on a self-hosted instance; the
cloud metadata address never is.

"too many webhook changes — try again later" means the account pointed
webhooks somewhere new (a new webhook, a new URL, or one switched back
on) 20 times within the hour. Only changes that got past the password
confirm count; one refused at the confirm does not.

### the home-screen widget is grey or says "Sign in"
Grey with a time means the phone has not refreshed it for over an hour,
or not since the day turned —
the OS schedules widget refreshes, and opening the app forces one; check
that the phone can reach the instance. **Sign in** means its credential
is gone: it dies with the device's sign-in, so a device revoked in
Settings, a password change or a sign-out all end it. Open the app and
sign in again. **Set a plan** means there is no budget yet.

### locked out (forgot password, no SMTP)
The **Forgot password** link on the sign-in page emails a reset link —
which needs SMTP configured. Without it, reset from the machine that
runs the instance:

```bash
./oikonome.sh reset-password you@example.com
```

This prints a one-time reset link (valid 1 hour, single use). It is the
same reset the emailed link performs, not a lighter one: open it, set a
new password — every existing session, signed-in device and script token
for that account is revoked, and the authenticator, every passkey and
every recovery code are removed with them. Enrol the second factor again
once you are back in.

Because of that, an account with a **second factor** (an authenticator
app or a passkey) is asked for one of the recovery codes you saved when
you set it up — on this link as much as on the emailed one: removing the
factor has to prove something besides access to the host or the inbox.
If you can still sign in, regenerate the codes under Settings → Your account
before you need them; if the codes are gone too, see the next section.

### lost the password, the authenticator AND the recovery codes
Two doors, both deliberately slow, because "I can read the inbox" must
not equal "I own the account". Either works; neither needs the other.

**The person's own 7-day recovery.** They request a reset link as usual;
on the reset page, where it asks for a recovery code, they choose **Start
the 7-day recovery**. Nothing changes yet — the account is notified on
every channel it has (email with a one-click cancel, web and native push,
SMS where a verified number is enrolled), **any sign-in cancels it**, and
after seven days the next reset link works without a code and clears the
authenticator, passkeys and recovery codes just as a coded reset would.
That stays true for **30 days**; a recovery nobody finishes in that time
goes stale and the account is back to asking for a code, so start a fresh
one (it is free) rather than leaving a standing exemption on the account.
Asking again restarts the wait rather than shortening it. The cancel
link in each email stops whichever recovery is running at the time —
including one a later request restarted — for as long as the seven days
it announced. After that, or once it has been used, only the link in the
most recent email will do it (or any sign-in). The sign-in
screen's two-factor step links straight to this. It leans on mail, so it
wants `OIKONOME_SMTP_HOST` and `OIKONOME_BASE_URL` set — without them the
clock still runs, but the cancel link goes to the app log
(`docker compose logs app | grep "link"`) instead of to the person. On an
instance with no mail at all, use the operator door below.

**The operator clears the factor.** Verify who is asking *first*, out of
band — the command only records that you did:

```bash
./oikonome.sh clear-2fa you@example.com
```

(menu item **f**; it asks for the address twice.) It removes the
authenticator, every passkey and every recovery code, signs out every
session and device, and emails the account that it happened. On an
owner's account it also deletes the logins of members who joined through
that owner's invites in the last 7 days (a thief holding the session may
have planted them): the confirmation lists them first, and if the
household changed while you were confirming, nothing is cleared — run it
again. Re-invite any that are genuine. The password
is untouched, so follow it with `./oikonome.sh reset-password` and hand
over the link. The account holder enrols a new authenticator once in.

### locked out of the admin console (lost the operator passkey)
Operators only — the console at `/admin/console` is off unless
`OIKONOME_ADMIN_TOKEN` or `OIKONOME_ADMIN_ENABLED` is set. Which recovery
you want depends on whether the operator token can sign in, and **on a
hosted instance it never can** — hosted is passkey-only by construction.

**Passkey-only console** (any hosted instance, or a self-host running
`OIKONOME_ADMIN_ENABLED=1` with no token — nothing to fall back to). On the
machine that runs the instance:

```bash
docker compose exec -T app oikonome admin-enrol
```

That prints a **single-use link, valid 15 minutes**, which enrols one new
passkey without signing in. Open it, enrol, then sign in with the new key
and drop the lost one (`oikonome admin-keys` lists them, `--remove <id>`
removes one). This is also how you enrol the *first* key on a console that
has never had one.

**Self-hosted console with an operator token** (the token is break-glass,
and `OIKONOME_ADMIN_REQUIRE_PASSKEY` is refusing it):

```bash
docker compose exec -T app oikonome admin-keys --reset
```

It removes every enrolled key. The require-flag is ignored once none are
enrolled, so **the token signs in again immediately — no `.env` edit, no
restart.** Sign in with it and enrol a new key; enrolling the first key
asks for the operator token once more, because a signed-in browser alone
is not enough to add a credential that outlasts the session.

Setting up a passkey for the first time works the same way: sign in with
the token, enrol (re-entering the token when asked), and only then set
`OIKONOME_ADMIN_REQUIRE_PASSKEY=1` in `docker/.env` and apply it
(`docker compose up -d`). From that moment the token no longer
signs in, and a console tab you opened with it is signed out at its next
click — sign in again with the passkey. On a hosted instance the token
never signs in at all; there, `oikonome admin-enrol` (above) is the way to
the first key.

Neither is a way around the console's security: both need a shell inside
the container, which means you already control the host. The console's own
"remove" button still demands a live passkey touch, and it refuses to
remove the last key while the console is passkey-only or
`OIKONOME_ADMIN_REQUIRE_PASSKEY` is set; with an operator token that can
still sign in, the last key may go.

### an upgrade stops with "another backup/restore/reset is still running"

Under Podman, older versions left the maintenance lock with the containers
they started, so their own `./oikonome.sh install` waits ten minutes for a
lock nobody is using and stops before it fetches the new version. Fetch it
yourself; the new version recognises such a lock and takes it back. In the
install folder:

```
git pull
./oikonome.sh install
```

If it still stops, first make sure that no backup, restore, reset or upgrade
is running (`ps aux | grep -E 'oikonome.sh|backup.sh|pg-major-migrate'` shows
none but the `grep`; look for a scheduled one and for one started from the
admin console too). Moving the lock away under a running one can cost you the
database. With nothing running:

```
mv .maintenance.lock .maintenance.lock.old
./oikonome.sh install
```

Backups were being skipped all that time, so take one now and check that it
is listed:

```
./oikonome.sh backup
./oikonome.sh status
```

## Still stuck?
Open a GitHub issue with the **diagnostic bundle** from /doctor attached
(it contains check results and versions — never tokens or transactions,
and no hostnames, bank names or collector labels, so it is safe to attach to
a public issue; the signed-in /doctor page still shows them to the owner,
while a member or viewer reads the mail relay and the AI endpoint only as
configured). It names no
time zone and gives ages in whole days only — a scheduled job reads as on
schedule or overdue — so it does not give away where the instance runs.
Issues without the bundle get auto-asked for it.

## Signing up says "this address already has an account"

Sign in if it's yours. If you never confirmed it — your own earlier
attempt, or someone else registering an address they don't own — check
that mailbox: the signup you just submitted is parked, and the instance emailed a
link that finishes it (valid one hour, one use). Following the link
replaces the unconfirmed account, asks you to choose a password there
(whatever was typed on the form is not kept), and signs you in. Nothing
changes without the link, so ignore the mail if you didn't ask for it.
The reply is the same either way on purpose — it must not tell a stranger
which addresses are sitting unconfirmed.

