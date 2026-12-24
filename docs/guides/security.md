# Account security

The Security section of Settings answers one question: **who can get
into this account, and how do you prove it's you when it matters?**

## Change password

Enter the current password and a new one (**at least 10 characters**).
When two-factor is on you'll also confirm a 6-digit code; a passkey-only
account confirms with the passkey or a recovery code instead.

Changing the password is treated as a full credential rotation:

- **Every other session is signed out** — the one you're using stays.
- **All passkeys are removed** (re-add them after) — with one exception:
  if you confirmed the change *with a passkey* and that passkey is your
  account's only second factor, that one key is kept so the change can't
  leave you with nothing to sign in with. Every other key still goes, and
  the response says how many were kept.
- **Every other signed-in phone or tablet is signed out** (sign in
  again) — the device you made the change from is spared, like the
  browser session you're using.
- **All script tokens you minted are revoked** (re-mint after).
- **Your recovery codes are replaced** when the app shows the new sheet
  (an older app keeps the codes you have), and voided when the change
  leaves the account with no second factor.
- **Unspent reset links and pending invitations are cancelled**, and
  (owners only) **members your invitations brought in during the last 7
  days are removed** — see *Household members* below.
- **Webhooks you created are paused** — Settings shows why; switch
  yours back on once you have checked each address is one you set up.
- **The household's own outbound settings are paused** (owners only):
  the mail relay saved in Settings, any extra email recipients, and the
  AI endpoint. Until you press **These are mine — resume** on the banner
  at the top of Settings, mail goes through the instance's own relay,
  the paused recipients are left off every send, and the AI runs on the
  instance's own backend. Nothing is deleted. The banner names each one,
  so a relay or an address you don't recognise is caught there — change
  it first, then resume. Resuming asks for your password or second
  factor, like setting a new relay would; members and viewers see the
  banner without the button. An emailed reset or a cleared set of
  factors does the same. Reset and unlock emails themselves always go
  through the instance's own relay when it has one, so a relay saved in
  Settings never carries them.
- **New bank links are held on your own Plaid or MX keys** (self-hosted
  instances where the household saved its own aggregator keys; owners
  only). Those keys decide who receives the bank login you type when you
  link a bank, so until you confirm them, linking a new bank, signing in
  to a bank again (re-auth) and opening the MX widget are refused with a
  message saying why. The banks already linked keep syncing with those
  keys — nothing about your bank feeds stops. The banner names the held
  client (its id, environment and when it was saved). If it is yours,
  press **These are mine — resume**. If not, disconnect the banks linked
  through it (this releases them at that client) and remove the keys on
  the Connections card; the hold lifts as soon as the keys are gone. Keys
  you save after the change are yours and are not held. An emailed reset
  or a cleared set of factors holds them the same way.
- **Browser notifications stop in every other browser** — the browser
  you made the change from can keep its own; turn them back on elsewhere.
- **The household's text-message number is paused** (owners only — a
  member's change leaves it alone). Texts stop until the number is
  confirmed again with a fresh code; Settings → Notifications → Text
  messages shows it as paused, where you can confirm it again or
  remove it. A number someone else verified with a stolen session stops
  receiving the household's summaries the moment you change the password.

That's deliberate: if you're changing the password because something was
stolen, nothing enrolled by the thief survives the change. The response
(and the Settings card) tells you how many passkeys, devices and tokens
the change removed, so a passkey that stops working is never a mystery.

Changing the account **email** is the same rotation: the email is your
login identifier, so every other session, passkey, signed-in device,
script token, unspent reset link, other browser's notifications and
pending family invite goes with it, and an owner's change removes the
members its recent invitations brought in, pauses the text-message
number and the household's own outbound settings (the Settings mail
relay, extra email recipients, the AI endpoint) and holds new bank links
on the household's own Plaid or MX keys the same way. Plan to re-add passkeys
and sign phones back in right after.

## Security notices

Whenever a sign-in credential changes, the account is told by email at
its own address, so a change made from a stolen session is never silent:

- **Password changed**, **authenticator app set up, replaced or turned
  off**, **passkey added or removed**, **recovery codes regenerated** — a
  short notice saying what changed, including when a removal also
  replaced your recovery codes. It carries no link. If it was you,
  there is nothing to do; if it was not, reset your password from the
  sign-in page straight away and write to the instance's support address
  (the mail names it when one is set; otherwise tell whoever runs the
  instance). The same short notice can also arrive as a push notification
  on your signed-in phone — tapping it opens Security — and as a text to
  the household's confirmed number when your account is the household's
  only owner.
- **AI service changed** — when someone changes where the household's
  transactions, receipts and questions are sent (the AI endpoint, its
  model, its key, or which backend a task uses), the person who made the
  change gets the same kind of notice. A restore that changes any of
  those tells the owner the same way. Saving the settings unchanged
  sends nothing.
- **Changing your sign-in email** (hosted) — the new address is only
  *asked for* at first: the account keeps signing in with the old one,
  Settings shows the new one as pending, and a link goes to the new
  address. Open it and press **Confirm the new email** on the page it
  opens; only then does the account move. The link works for **24
  hours** and **once**, and stops working if you ask for a different
  address, withdraw the change, sign out the browser or phone you asked
  from (or everywhere else), change or reset your password, turn a second
  factor on or off, or regenerate your recovery codes. If the app asks you
  to set up a second factor before you have opened the link, that ends the
  change too: the page says so, and you ask for the address again. If someone else signs up with that
  address first, it is theirs and the link says so. The sign-outs, token
  revocations and passkey removals that come with an email change (see
  Gotchas) happen when you ask, not when you confirm, so the address you
  still sign in with gets the short security notice when you ask.
  If the mail does not arrive, check that inbox's spam folder, then ask
  for the **same** address again (or call `POST /api/email/change/resend`
  from the browser or app that asked): a fresh link goes out, the earlier
  one stops working, and nothing is signed out a second time. Confirmation
  mail is limited — five a day per account, and an address that several
  other accounts have just had mailed waits up to an hour (five in a day).
  When a limit holds a mail back you are told so and how long to wait,
  and the refusal says none was sent. Nothing is kept as a pending change
  — Settings shows none — and nothing is signed out; once the wait is
  over, ask for the address again (which asks you to confirm it is you).
- **Sign-in email changed** — the mail goes to the address the account
  just *left*, because that inbox is the one place someone who moved your
  account cannot silence. It shows the new address only partly (for
  example `j***@example.com`), enough to recognise the change. If the old
  address was confirmed, the mail also carries a link to **put the
  account back on this address**. It works for **72 hours** and **once**.
  The link needs the instance's public address to be configured; without
  it the mail still arrives, and asks you to get the link from whoever
  runs the instance.
  Opening it shows a confirmation page; pressing the button there moves
  the sign-in email back to the old address, **signs out every browser,
  phone and tablet**, revokes your script tokens and browser
  notifications, pauses webhooks, and **mails a password reset** to the
  old address. Finish that reset to take the account back: it is the
  reset, not the link, that removes anything a stranger enrolled, so an
  account with a second factor still asks for a recovery code there. The
  address the account was moved to is told it was moved back.
  For **seven days** after the account is put back, a reset that removes
  the second factor (the 7-day recovery below) cannot be requested —
  whoever moved the account may still read that inbox. Sign in with your
  authenticator, a passkey or a recovery code meanwhile; the reset page
  says when the hold ends, and the operator can still clear the factor.

An old address that was never confirmed is still told about the change,
but gets no link — an address typed wrong at sign-up must not be able to
take the account. The link also stops working if the account has since
moved to another household, if a newer change from the same address
replaced it, or if another account now uses that address (then the page
says so; ask whoever runs the instance). If you changed the email
yourself, ignore the mail — the link simply expires.

## The step-up rule

Every security-posture change — changing the password or email, turning
2FA on or off, adding or removing a passkey, regenerating recovery
codes, minting or revoking a script token, creating a family invite,
removing a member or changing what a member can do, signing out other
sessions (all of them or a single browser or phone), granting support
access to the operator, downloading the full export, database dump or
connections bundle, restoring a connections bundle or a data archive,
pointing the mail relay, the AI endpoint or its key somewhere new,
letting tax documents go to a remote AI, adding a daily-email recipient,
setting the household's text-message number, turning on notifications
in a browser the account has not used before, changing a webhook's URL
or switching a webhook back on, deleting the account — demands proof beyond a signed-in browser. Someone who steals a signed-in tab holds the
cookie, not your credentials.

You prove it **once**, not per change: the first protected action opens
a single confirmation, and for the next ten minutes on that device every
other protected action just works. (A restore is judged by when its
upload started arriving, up to thirty minutes earlier, so a large
archive that takes minutes to send does not use up the window on the
way.) What the confirmation asks for is the
strongest factor you have enrolled:

- **Password only** — your password.
- **TOTP enrolled** — your password plus a current 6-digit code. If the
  authenticator is lost, the same sheet takes your password plus a
  **recovery code** instead — the link is under the code field, on the web
  and in the app.
- **Passkey** — the passkey itself: the browser (or Face ID / fingerprint
  in the app) prompts for an assertion. If the passkey isn't at hand,
  your password **plus** a recovery code works instead — the code stands
  in for the passkey, never for the whole proof, so a printed sheet of
  codes is no use without the password. The password alone does not: a
  passkey-only account is refused password proof here exactly as it is at
  sign-in. (An account with a passkey *and* TOTP proves itself with
  password plus code, as above. On a self-hosted instance, where a
  passkey account can still sign in with its password, the password
  alone confirms.)

A few doors ask every time, even inside those ten minutes, because
what passes through them is too large to ride a minutes-old proof:
deleting the account; downloading the full export or database dump (the
download itself then runs from a one-minute, single-use link); and
downloading or restoring the connections bundle — the file that carries
every bank credential the household holds. Older versions of the app that still send a password
with each change keep working.

## Two-factor (TOTP)

**Enable 2FA** shows a QR code to scan into an authenticator app (with the
secret spelled out for manual entry); enter the code it produces to confirm. Your existing sign-in keeps working
until you confirm — enrollment can't half-enable and lock you out.
Confirming signs out every other session.

**Replace authenticator** (under the 2FA card — for a new phone or a
lost one) goes through the confirm-it's-you sheet first: your password
and a code from the old authenticator, or — if it's gone — **Lost your
authenticator?** there, which takes the password plus a recovery code.
Then scan the new QR code and confirm with a code from the new app. From
that moment the old authenticator's codes stop working, and the same
clean-up as turning 2FA on runs: every other session is signed out and
the rest of the credential rotation below applies.

**Turning 2FA off requires both** your password and a live code — it's a
downgrade, so it's held to the strictest proof — and also signs out
every other session.

Turning 2FA on or off, replacing the authenticator (and adding your
first passkey) is a credential rotation too: other signed-in phones are signed out, script tokens are
revoked, unspent reset links and pending invitations are cancelled,
webhooks are paused, browser notifications stop, and an owner's change
removes the members its invitations brought in during the last 7 days,
pauses the household's text-message number until it is confirmed again,
and pauses its outbound settings and holds new bank links on its own
Plaid or MX keys until **These are mine — resume** is pressed.

## Recovery codes

A batch of **8 one-time recovery codes** is shown **once** — save them;
only hashes are stored. Each code works once:

- at sign-in, typed into the code field, when the authenticator is lost
  or the passkey is unavailable;
- as the step-up proof for destructive changes: the whole proof on a
  passkey-only account, and — alongside your password — the stand-in for a
  lost authenticator on a password + TOTP account, so a missing
  authenticator never blocks an export or a deletion.

The Security card shows how many remain unused, warns when you're
running low, and offers **regenerate**, which mints a fresh batch and
voids the old set. That line is there whichever strong factor you hold
— a passkey-only account sees the same count and the same control, since
the codes are its escape hatch when the key is lost; either way the
regenerate confirms through the step-up sheet.

A new batch is issued, and every code from the old one stops working,
exactly when:

- you enrol your **first** strong factor (confirming TOTP, or adding your
  first passkey);
- you **replace the authenticator**;
- you **turn 2FA off while a passkey stays** on the account;
- you **remove a passkey while another factor stays** (the authenticator,
  or another passkey);
- you **change the password or the sign-in email** while a second factor
  stays (the new codes appear on the card you changed it from);
- you press **regenerate**.

Each of those shows the new codes in the same box, once, so you are never
left with codes you have not seen. The point of every one between the
first and the last: whoever
you are shutting out may be holding the old sheet — one they generated
while signed in as you, or a photo of yours — and it would otherwise sign
in past the factor you kept. If removing a passkey signs you out (it was
the one you signed in with), the new codes are shown first and sign-in
follows once you dismiss them.

Every one of them signs out every other browser and device, stops
browser notifications everywhere but the browser you made the change from,
and cancels unspent reset links and any recovery still waiting to land — everything
a code from the old sheet could have opened on its own. Whoever held it
cannot stay signed in and take the new batch. A sign-in that spent an old
code moments before the reissue is refused as well. The account's notice
says the old codes no longer work.

All but **regenerate** also run the rest of the credential rotation
above, because they are what you reach for when you think someone else
is in the account: script tokens are revoked, pending invitations are
cancelled and members who joined through your recent invites are
removed, support access ends, webhooks and the household's outbound
settings are paused, and the text-message number waits to be confirmed
again. **Regenerate** is the routine top-up for a sheet running low, so
it stops at sign-in: your script tokens, webhooks, invitations, members
and text number stay as they were, and anything pushing with a token
keeps working. If you are regenerating because you think the old sheet
was taken, also sign out other sessions and review your script tokens
and webhooks — or replace your authenticator, which takes the whole
set.

An older copy of the phone app (or a browser tab opened before an update)
cannot show a new batch, so on those turning 2FA off, removing a passkey,
and changing the password or sign-in email leave your codes as they were;
update the app, or regenerate afterwards, to replace them.

Nothing else issues codes. Adding TOTP beside a passkey, or a second
passkey, keeps the batch you have — regenerate if you've lost it. Removing
your **last** factor (only possible where two-factor is not required)
issues none: there is no factor left for them to stand in for.

**Which change takes what away.** Every security change falls into one of
a few steps, and each step always takes the same things. A routine
**regenerate** signs out your other browsers and devices, stops browser
notifications everywhere but this browser, and cancels unspent reset
links, emailed sign-in links, pending recoveries and a sign-in email
change still waiting to be confirmed — nothing else. **Turning the authenticator on or off,
a first passkey, or removing a passkey with a new sheet** add the rest of
the hijack clean-up: script tokens, webhooks, the household's outbound
settings and text number, invitations and recently invited members, and
support access. **A password or sign-in email change** does all of that and
also removes your passkeys (except the one you confirmed with when it is
your only second factor); the recovery codes are replaced when the app
shows you a new sheet, kept when it can't, and voided outright when the
change leaves no second factor for them to stand in for. **An emailed reset
or the operator clearing your factors** takes everything, including this
browser, the authenticator and every code. **Undoing an email change** from
the link signs everything out, ends script tokens and support access,
pauses webhooks, cancels your pending invitations and removes members who
joined through your invitations since that change was asked for, but leaves
your second factor and codes alone — the reset it mails still asks for one. Removing a passkey **without** a new sheet ends only
what that key signed in.

## Lost the password, the authenticator AND the recovery codes

The password reset — the mailed link, and the identical one
`./oikonome.sh reset-password` prints on a self-hosted instance — removes
every second factor, so on an account with one enrolled it also asks for
a recovery code — always, because otherwise anyone who could read your
email could take the account. With
all three gone there are two ways back in, and neither is instant:

- **A 7-day recovery you start yourself.** Request a reset link as usual
  — the sign-in screen's code step points at it ("Lost your recovery
  codes too?"), on the phone as well as the web. When the reset page asks
  for a recovery code you do not have, choose **Start the 7-day
  recovery**. Nothing changes yet: the account is told
  by email (and by push notification and text message where those are set
  up) that a reset which removes the second factor becomes possible on a
  named date, with a one-click **cancel** in the message — and **any
  sign-in cancels it too**, as does **Cancel it** under Two-factor
  authentication in Settings (web or phone) if you are already signed
  in. After the date, request a fresh reset link
  and it works without a code, removing the authenticator, passkeys and
  recovery codes exactly as a coded reset would; enrol a new
  authenticator once you are in. You have **30 days** from that date to
  use it — after that the recovery goes stale and a code is asked for
  again, so that a request started and forgotten cannot sit open on the
  account forever. Asking again restarts the wait, it never shortens
  it.
- **Ask the operator.** The instance operator can clear the second factor
  after checking who you are by other means (for example, a message from
  the account's own address). The clear removes
  the authenticator, every passkey and every recovery code, signs out
  every session and device, and emails the account that it happened; you
  then set a new password through the ordinary reset. Self-hosted:
  `./oikonome.sh clear-2fa <email>`.

If you receive a recovery notice you did not ask for, cancel it from the
message, from Settings if you are already signed in, or simply sign in —
any of them stops it — then change your password.

## Passkeys

Passkeys are WebAuthn credentials, so they need a **secure origin**: a
real domain served over https (`./oikonome.sh https <domain>`, or your own
reverse proxy), or `localhost` — a browser refuses them over plain
`http://`. The passkey routes come with **hosted mode**
(`OIKONOME_HOSTED`, an operator running the instance for other people),
which is the deployment that has that domain and certificate; a
single-household install reached over the LAN stays on password + optional
TOTP and the section is absent there. In the phone apps, a passkey
additionally needs the app build to list the server's domain.
**Add a passkey** confirms your password, prompts your device, and lets
you name the key; each entry shows when it was created and last used.
Removing one is a step-up action like any other, and it ends whatever
that key signed in — the browser sessions and the phones whose sign-in
came from it. If it is the passkey you are signed in with, you are
signed out and told why; sign in again with what you have left.

An account whose only strong factor is a passkey **cannot sign in with
the password alone** — sign in with the passkey, or a recovery code.
Where the instance requires a second factor, you **can't remove your last
strong factor** — add another passkey or TOTP first.

The **Android app** signs in with passkeys too: against any https
server that offers them, the login screen shows **Sign in with a
passkey** and raises the phone's own credential sheet (keys synced by
Google Password Manager just work). Plain-http servers can't do
WebAuthn, so the button doesn't appear there.

## Sessions

**Where you're signed in** (Settings → Your account) lists every
browser and phone signed in as you, each with when it was last used
(dates as MM/DD/YY), and the one in your hand marked. A browser's row
also shows the address it connects from and the day it expires: two
sign-ins from the same kind of browser look alike by name, and the
address is what tells one you don't recognise from your own. A session
dies after **30 days idle** (activity
slides the deadline) and never outlives **90 days** from sign-in.
**Sign out everywhere else** is a step-up action: unless you confirmed
in the last ten minutes, the confirm-it's-you sheet opens first. To drop
a single browser or phone instead, press **sign out** on its row (phones
are listed under *Mobile devices* on the same card) — the same
confirmation applies.

## Mobile devices

Signing in on a phone mints a device credential that stays in the
device's secure store — that is what keeps you signed in without a
browser session. It expires after **90 days without use** (opening the
app slides the deadline), and an account holds at most **10 signed-in
devices** at once.

Reaching that limit is not a dead end. Sign in as usual and the app
lists your signed-in devices with the last time each was used; pick one
to sign out and your sign-in continues, normally without typing your password
or code again. Nothing is deleted — that device
simply signs in again next time it is opened. You can also manage the
list any time from **Settings** on a device that is already signed in.

## Script tokens

Owner-only bearer credentials (prefix `oik_`) for programs, not people.
Minted once and **shown once**, and each one has exactly one of two
scopes:

- **push** (Settings → Advanced → Script tokens): a host-side collector
  script — see the import history guide. It can push data through the
  import doors, never read or manage the account.
- **read** (Settings → Advanced → Integration tokens): a Prometheus
  scrape, a Home Assistant sensor, the local MCP server. It can read the
  integrations endpoints — a bounded picture of the books — and nothing
  else: no import, no settings, no credentials. See the integrations
  guide.

Mint and revoke are step-up actions (above), and a password or email
change revokes every token you minted. Creating a webhook — a URL the
instance posts your ledger's events to — steps up the same way.

## When sign-in asks for a security check

On hosted instances, repeated failed sign-ins arm a browser security
check (Cloudflare Turnstile). A normal sign-in never sees it — it is
armed by failures from your address, against your account, or by a burst
across the whole instance.

The check itself is JavaScript, so it cannot be completed at all with
JavaScript disabled, or when an ad blocker, privacy browser, company
network or DNS filter blocks the Cloudflare script. In that case the
sign-in page offers **"Email me a sign-in link"**:

1. Give your email address; a one-time link is sent, valid 30 minutes.
2. Open it and press **Continue to sign in**. This does **not** sign you
   in — it grants your account one exemption from the security check, good
   for ten minutes and spent by your next sign-in attempt (one try, not ten
   minutes of guessing).
3. Sign in normally with your password and your second factor, in the
   browser where you opened the link. Signing in on the mobile app
   instead? The page shows a **sign-in code**; enter it in the app's
   sign-in screen — the field appears once the app asks for the security
   check, or tap **Have a sign-in code from an emailed link?**.

The exemption is tied to the browser that opened the link and to that
code, so someone who only knows your address — even one who asked for the
link themselves — cannot spend it before you do. Nothing else spends it,
not even a sign-in from the same internet connection. A version of the
mobile app with no code field cannot use the link: update the app, or sign
in on the web in the browser that opened it. Changing your sign-in email
ends every unlock link not yet used.

Because it is not a sign-in, someone reading your mail still cannot get
into your account without your password. The link works once, and you can
request at most three per hour. Self-hosted instances without email
configured print the link to the server log instead.

## Household members

**Invite** (Settings → Household, on the web and the phone) gives someone their own login on this household — their own
password, their own second factor, the same accounts and history.
Invitations are one-time and expire in 7 days. You pick what the new login
can do when you create one, and can change it afterwards from the same
list.

How the invitation reaches them differs by where you're running:

- **An instance an operator runs for other people** — you enter the
  person's **email address** and the instance mails the link there. The
  link is not shown back to you, and **only that address can use it**:
  someone typing a different address on the claim page is told so, and the
  invitation stays unspent for the right person.
- **Self-hosted** — the invitation is a one-time link shown once, to copy
  and pass along however you like (the instance also emails it when SMTP
  is configured). One household, one address book, so a shareable link is
  the right shape there.

A member's login is theirs, not a shared one:

- **They enrol their own second factor.** On an instance that requires
  one, a member is prompted to set up an authenticator app or a passkey
  on first sign-in exactly as the owner is; membership is not a way
  around the requirement. That set-up screen is not a toll, though: it
  also offers **Leave household** (which removes only that person's
  login) to a member or viewer, and **Delete account** to the owner, with
  the same typed confirmation as in Settings.
- **They control their own copy of the email.** A member's Email card
  turns *their* address on or off in the household's scheduled summaries,
  and picks which kinds they get (Daily, Monthly, Yearly, Alerts), and
  whether their address gets **Plain-text email** (text only, no
  formatting or images) instead of the designed one.
  The schedule itself — the hour, the shape, who else is on it — stays
  the owner's. A member's recipient list shows only their own address
  (the owner sees everyone), and their **My email and push** card says whether
  the daily email reaches them and, when it does not, why: muted or
  turned off by them, not on the owner's list, held until the owner
  confirms the list, an invitation not yet accepted or declined, or an
  address not yet confirmed.
- **They can leave.** **Leave household** removes that person's sign-in
  and nothing else: the household's accounts, transactions and settings
  are untouched, and it re-authenticates like any other destructive door.
  The owner can remove a member from the same page (a step-up action).
  Either way the person comes off the household's email lists, invites
  they sent that nobody has claimed are cancelled, their script tokens
  end and the webhooks they created are paused.
- **An owner's recovery or credential change removes members the
  owner's recent invites created.** An emailed reset, a cleared set of
  factors, or the owner changing the password or login email, turning an
  authenticator on or off, or adding a first passkey, removes every
  member or viewer who joined in the last 7 days through an invite the
  owner sent, the same way the owner's removal does. Someone holding the
  owner's stolen session could otherwise invite an address of their own
  and keep a login of their own after the owner shuts them out; nothing
  tells a routine change from one made to close a hijack, so every one
  of these does it. The banner at the top of Settings (web and phone) names each one to the owner, with their
  role and the day they joined — other members see only how many were
  removed — the household list refreshes, and their addresses come off
  the household's email lists, so resuming the paused settings never
  mails them. If one of them is a person you invited, invite them again.
  A self-hosted instance sets the window in days with
  `OIKONOME_RECOVERY_MEMBER_WINDOW_DAYS`. `0` turns it off, for the undo
  of an email change too, whose page then does not promise it. After a
  recovery that had to wait out its cooling-off, the days are counted
  back from when you first asked for it, not from when it landed. A member's
  own reset or credential change removes nobody.
- An invite link opened in a browser where **another account is already
  signed in** offers **sign out and accept the invite**, rather than
  quietly landing in the session that was open.

### What each role can do

Everyone in a household **sees everything** — balances, transactions,
bills, reports. The roles differ in what they can change.

| | **owner** | **member** | **view-only** |
|---|---|---|---|
| See the household's money | ✓ | ✓ | ✓ |
| Ask the Assistant about it (it only reads) | ✓ | ✓ | ✓ |
| Edit transactions, bills, budgets, rules, categories, receipts | ✓ | ✓ | |
| Import files, run a sync, act on alerts | ✓ | ✓ | |
| Their own password, 2FA, sessions, email and push delivery | ✓ | ✓ | ✓ |
| Bank connections — link, repair, disconnect, remove an account | ✓ | | |
| Export the data (the full export, the ledger CSV / XLSX, the business CSVs, the itemized expense CSV and the year-end package), restore a backup, connections bundle | ✓ | | |
| Invite, remove, or change what another member can do | ✓ | | |
| SMTP, the daily-email recipient list, AI backend | ✓ | | |
| The household's theme, which every device and the emails follow (anyone else's pick stays on their own device; if an older phone app sends a member's pick, the server keeps the owner's and saves the rest of that change) | ✓ | | |
| The account section of Settings, and deleting the account | ✓ | | |

**View-only is the default** — an invite creates a view-only login unless
you choose *member · can edit*.

A member can change anything about the household's money, and none of
the things that would end the account, take its data out, change who is
in it, or touch a bank connection. Those stay with the owner even for
someone you trust completely, because they are the acts that are hard to
undo or that reach outside the instance.

There is no way to make somebody else the owner. A household has exactly
one, and transferring it is not something an invite or a dropdown does.

A view-only login's Settings holds three sections: **Your account** for
their own login, **Notifications** — whether the household's email
reaches their inbox and which kinds, and whether its push notices reach
their phones and browsers — and **App & display** for a theme on the
device in hand. It does not see the **Household** roster. Everyone,
the owner included, has the same **My email and push** card under
Notifications: **Turn off for me** stops the household's push notices
(the daily email's, alerts, reports) reaching that person's devices
without unregistering them, and **This browser: enable** subscribes the
browser in hand. The owner sees and sets every member's email and push
switches — **Plain-text email** among them — under **Settings →
Notifications → Who gets household email and push**, beside how many
browsers and phones each person has registered; a change made on either side
shows on the other, because both write the same setting. Switches belong
to addresses on the household's mail (its list, or someone who signs in):
one is refused for any other address, and an address taken off the list
that signs in nowhere here loses its switches. When a person changes
their sign-in address, their switches move with them and replace any the
new address held. Notices about
a person's own login, a warning that a reset of a household account can
still go through, and their own **Send a test** push always reach them,
switch or no switch.

## Support access

Whoever runs the instance sees none of your ledger in the admin console
unless you let them. Support access lets them download a copy of it there,
to help you with a problem. The owner opens
**Settings → Your account → Support access**, picks 1 hour, 24 hours, 3 days or
7 days, gives a reason if they like, and confirms who they are. The card
then says until when it is on, and every access it allows is logged.

**revoke now** ends it at once and asks for no confirmation. If the account
is locked meanwhile (suspended, or waiting to be deleted), the locked screen
shows the owner the same button, because the access would otherwise run until
its time is up. A password reset or a first passkey ends it too (see
Recovery codes above for the full list), and so does restoring the whole
database from a backup.

## Activity — who changed what

When two people keep one set of books, "who changed this?" needs an
answer. **Settings → Household → Activity** on the web, and **More →
Activity** in the mobile app, list the household's hand-made changes,
newest first, each with the person and the time:

> **you** changed the category of Corner Market $42.50 on 09/12/26 from
> General Merchandise to Food and Drink
>
> **sam@example.com** edited the bill FiberLink Internet: amount $65.00 →
> $70.00
>
> **you** added a note on Hillside Hardware $123.45 on 09/10/26: "warranty in
> the folder"

What lands there: category corrections (including a "teach the merchant"
and a bulk file), splits, notes, bills — added, edited, paused, archived,
restored, and the finder's offers you confirm or dismiss (from the app or
from the buttons in the daily email) — rules, receipts attached or
removed, reimbursement flags and matches, business flags, merchant
renames and merges, account nicknames and budget exclusions, and a
settings save (which names the settings that changed and never their
values).

What does not: anything the app does on its own — a sync, the nightly
bill pass stamping its rows, the categorizer, the store matchers. The log
answers "who did this", and for the app's own work the answer is always
the app.

Filter by person or by kind; **show older** pages back. A change made
through a script token is listed as that script. A change with neither a person
nor a script token behind it — an operator's maintenance pass on the
instance — is listed as the maintenance script, and the person filter
offers it as one. Categories are named as the pages name them
(*Food and Drink*, not a stored key), older entries included. Someone removed from the
household keeps their name on the changes they made — that is the point
of a log. The log travels in your data export and restores with it, and
keeps two years.

## Delete account

Owner-only, and permanent: every account, transaction, budget, and
setting in the household is erased atomically, and everyone is signed
out. Confirm with your password, your 2FA code if enrolled (passkey or
recovery code for passkey-only), and by typing **delete everything**.
Anything the household holds at an external service — bank connections,
and whatever an operator's add-on holds for the account — is released
before the rows go. A bank sign-in that could still bring a bank (one
that lets you add several banks) leaves one record behind for at most
30 hours, holding only the sign-in's token, which Plaid keys made it and
fingerprints of the banks already handled — no bank names: any bank it
brings in that time is handed straight back to Plaid, and the record is
then deleted. Export your data first (Your data section) if you want a
copy; there is no undo.

On a hosted instance whose billing part is down at that moment, the
request is recorded instead: the account is locked at once and the nightly
run erases it when billing is back, with nothing more for you to do. The
page says so, and the receipt is mailed when it is done. Until then the
operator can call it off.

The same card is offered on the screen that asks a new account to set
up a second factor, and on any screen that holds an account out of the
app, so wanting to leave never means enrolling a factor first. From
there the export is not available until a factor is set up.

## Gotchas

- A password change **removes all passkeys, signs out every other device
  and revokes all script tokens** on purpose — plan to re-enroll and re-mint
  right after. An **email change** does exactly the same (passkeys
  included) — the address is the login identifier.
- An owner's password, email or 2FA change also **pauses the household's
  text messages** until the number is confirmed again. Removing a paused
  number needs no code.
- On a self-hosted instance with the household's own Plaid or MX keys,
  the same changes (and an emailed reset or a cleared set of factors)
  **hold new bank links** on those keys until the owner presses **These
  are mine — resume** or removes the keys; existing banks keep syncing.
- The same changes, an emailed reset and a cleared set of factors pause
  the Settings mail relay, extra email recipients and the AI endpoint
  until the owner presses **These are mine — resume** in Settings. Only
  the owner can resume, and it takes a password or second factor; until
  then those emails don't reach the paused recipients.
- Recovery codes appear exactly once. If they're gone and TOTP is on,
  regenerate — the old set is voided the moment a new one is issued.
- A rejected 6-digit code usually means the authenticator app's clock
  is off, not a wrong secret.
- Security doors are rate-limited — repeated wrong passwords lock the
  door for a while rather than allowing unlimited guesses. Wrong codes
  typed while already signed in (confirming a sensitive action) lock only
  that signed-in session's confirmations, never your sign-in. The message
  says how long the lock lasts, which grows if it trips again; resetting
  your password from the sign-in page ends a sign-in lock at once. Either
  lock sends you a security notice the first time it happens in a day: after
  a right password and wrong sign-in codes, that your password is known
  to someone; after repeated failed confirmations in a signed-in browser
  or device, that someone using it tried to confirm a sensitive change.
  If it was not you, reset your password from the sign-in page.
- On a demo instance the password, email, 2FA, passkey, sessions and
  delete-login controls are disabled, and the database dump is refused —
  the credentials are shared, so changing them would only
  lock out the next visitor. Settings are read-only there for the same
  reason; preferences that only change what you see are kept on your own
  device instead.
