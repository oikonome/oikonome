# Email design: one builder, three faces

Every mail a person receives is described once and built by one module,
`server/oikonome/notify/mailkit.py`. A sender says what the mail is — a
heading, sentences, at most one thing to press, a line for the person who
did not ask — and the kit writes the text part and the designed part from
that one description, so the two cannot drift apart.

## The faces

A copy of a mail wears one of three faces: **dark**, **light** or
**plain**. `server/oikonome/notify/mailstyle.py` decides, and nothing else
does — neither client, and no sender.

- `theme_face(cfg)`: `light` only when the household's stored theme is
  exactly `light`; `dark` for Dark, Auto and a household that never chose.
  A mail client cannot be asked what the device prefers, so Auto has no
  face of its own, and nobody's mail changes unless they picked Light.
- `face_for(cfg, address)`: `plain` when that address asked for plain-text
  mail, otherwise the household's `theme_face`.

Both are total. They are called on the way to mail that must go out
whatever else is wrong, so anything missing or unreadable answers `dark`
and nothing raises.

Mail sent with no household in hand:

| mail | face |
|---|---|
| finishing a signup for an address that exists unconfirmed | always dark; nothing of the existing household is read |
| the signup invitation | dark |
| confirming an address on a hosted instance | dark; no database connection is opened for it |
| an invitation to an address with no account | the inviting household's theme, never plain |
| the receipt after an account is deleted | resolved before the erasure and passed in |
| the notice to the address a sign-in email change (or its undoing) leaves | resolved before that address's choices move with the person, and carried to the sender |

## The designed body

Identical for every transactional mail, top to bottom:

1. the brand header;
2. the heading;
3. the sentences;
4. **the button, alone on a line of its own**;
5. any sentences that follow it (how long a link lives);
6. the "not you" box;
7. one footer line: "Sent by Oikonome.", plus "Questions: …" when a
   support address is configured.

Rules:

- **At most one button.** A second destination is an ordinary link in a
  sentence. (The scheduled reports and their yes/no rows are exempt.)
- **The button stands alone.** No sentence about the button not working
  and no address written out beneath it. The address travels in the text
  part of the same message, which is what a reader whose client shows no
  button is looking at.
- **A mail whose purpose is a link never hides it in a sentence.** A
  one-line body with the link inside it is easy to take for a heading, and
  a mail client's own header panel can cover it.
- **A mail that tells the person to do something carries the link to where
  it is done**, when a link may be mailed at all (below).
- **Inline styles only.** No `<style>` block and no document head: mail
  clients drop both.
- **Callers pass text.** The kit escapes everything. The only emphasis is
  its closed markup: `bold(text)`, `link(label, url)` and `Bullets([...])`.
  Only an `http(s)` address becomes a link.
- **Household mail carries one footer**: the per-address unsubscribe line.
  The kit's own footer line appears only on transactional mail.

The dark palette is the one the scheduled reports have always worn. The
light palette is the web app's light theme (`webapp/src/index.css`,
`data-theme=light`); a test holds the two equal.

## The text body

Heading, blank line, the sentences, then the button's label and its
address on lines of their own:

```
Reset your password:

https://…
```

then the sentences that follow, the "not you" line and the footer. It is
the whole message for a plain-text address and the text part of every
designed one.

## Plain text is each address's own choice

Stored with that address's other mail choices (`notify/email_prefs.py`),
under `plain`, as the addresses that turned it on. It is a **format, not a
kind of mail**: nothing that decides whether a message is sent ever reads
it, and an unreadable stored value means the designed mail.

- A person sets it for their own address through `POST /api/me/email`
  (`{kind: "plain", on}`), a door every role holds.
- The owner sets it for any address on the household's mail through the
  settings save (`email_prefs_set`) or the roster — which is how a
  recipient with no account gets it.
- It follows a person whose address changes (replacing, never merging
  with, whatever the new address held), is forgotten when they leave or
  when an address with no account is taken off the list, and travels in
  an export and a restore with the other choices. An address that is
  neither on the list nor signs in holds no switch: the save refuses one
  (a switch put back to how it starts stores nothing and is allowed).
- An older client never sends it and shows no switch; mail still follows
  the stored value.

A text-only message is one `text/plain` body: no `multipart/alternative`,
no inline images. A real attachment still attaches, around the text body.
Household mail is one message per recipient, so the face is chosen per
copy: on one send the address that chose plain text gets text and the
address beside it gets the designed mail. A plain-text recipient of a
scheduled report gets the report's text mirror alone.

## Links

- A link carrying a one-time token is mailed only under a pinned
  `OIKONOME_BASE_URL`, never an origin read from a request. Without one
  the link goes to the server log, which is the delivery on an install
  with no public address.
- The password-reset request page (`/forgot`) follows the same rule.
- A link to a page (no token) in recurring or notice mail uses
  `report.mailable_base()`: https and a public hostname.
- Without a usable base the mail still goes, with the instruction in
  words.
- The security-change notice carries **no link**, by rule: its remedy is a
  reset the person starts from the sign-in page they already know, and a
  link is exactly what a forged copy of that notice would carry.
- A link to a page behind the sign-in goes only on copies for people who
  hold an account in the household.

## The wrapper belongs to the kit

`mailkit.shell(heading, inner_html, face)` is the wrapper every mail
wears, the scheduled reports included. A per-recipient section or a footer
is placed inside it by `mailkit.place_inside` / `mailkit.add_footer`; no
other module matches on the wrapper's markup. A body with no designed part
(`None`) stays that way through both.

## One palette per face

`mailkit.PALETTES` holds one `Palette` per designed face, and every colour
in mail is one of its roles. Nothing else names a colour:

| Where | How it reads the palette |
|---|---|
| transactional mail, the wrapper, the footers | `mailkit.palette(face)` |
| the reports' stylesheet (`todayview._CLASS_STYLES`, `_ELEMENT_STYLES`) | written with the web stylesheet's variables (`var(--mut)`); the inliner resolves them for the mail's face (`todayview._vars`) |
| the report templates, the "Needs you" section, colours a builder puts in its context (a bar, a strip cell) | the same variables, resolved the same way |
| the chart images (`web/emailchart.py`) | `emailchart.inks(face)`: the card, the series, the text and the rules as RGB |

Roles beyond the transactional six (`bg`, `ink`, `mut`, `line`, `card`,
`blue`): `hover` (a bar's empty track), `green`, `amber`, `red`,
`note_ink`, and the budget bars' three solid segments `map_left`,
`map_unbudgeted`, `map_over`.

Where the light values come from:

- Every role the web names is the web's light value, copied.
- `note_ink` is the light theme's amber, as the web defines it.
- `map_left` and `map_unbudgeted` have no variable on the web, which sets
  an opacity on the segment (green at .22, amber at .45). Mail clients
  cannot do opacity on a table cell, so each face holds the blend over its
  own card as a solid colour.
- `map_over` is the darker stripe of the web's past-the-budget segment,
  which the web draws the same in both themes; so does mail.
- The pills', the notice's and the buttons' washes (`rgba(…, .16)` and
  the like) are the same in both faces, under that face's ink — the web
  does the same.
- The ring's slices keep the app's categorical palette, which is not
  themed; the card under them, the text and the rules follow the face.

A test renders each report in each face, closing section and footer
included, and fails on any colour of the other face, on any colour in a
style that is not a palette role, and on a chart whose background is not
the face's card.

## The scheduled reports

The daily, monthly and yearly reports are built in one face per send:

- `worker._report_face(cfg, recipients)` picks it from the config in
  hand: the household's designed face, or `plain` when every address
  about to be mailed asked for text. No extra connection is opened.
- The builders take it: `report.build(d, summary=…, face=…)`,
  `lens_email.build_monthly(conn, today, face)`, `build_yearly(…)`. The
  subject and the text mirror are the same whichever face is asked for;
  `plain` returns no HTML and draws no chart.
- The "Needs you" section cut for each account holder is rendered in the
  same face (`mailact.render(…, face)`), and the unsubscribe footer takes
  the face of the body it closes.
- One reader who asked for text does not change the build: the report is
  built once in the designed face and that reader's copy is sent without
  the HTML part.
- A chart is one image per face. There is no image that follows the
  device, which is one reason there is no "auto" face.

Known limits:

- The face is decided before the build, which can take a while. An
  address added to the household's list after the build began is not
  mailed this time; it gets the next report. If every reader had asked
  for text and one drops that choice mid-build, that copy still goes out
  as text. The text mirror is the whole report, so nothing is lost.
- The daily mail mirrors the Today page. Its two lines that send the
  reader to the Accounts page link it under `report.mailable_base()`, and
  are words alone without one.
- A release older than the plain-text switch does not know the `plain`
  list. After a rollback to one, the next time anyone in the household
  changes a mail switch that release writes the kinds back without it,
  and every plain-text choice in the household is lost. Nothing is
  mailed wrongly, only in the designed face again; each person turns
  plain text back on once the newer release is running.

## The mails

Operator-only notices (a new signup, feedback, mail health) are not built
with the kit and are not listed.

| mail | heading | button | "not you" line |
|---|---|---|---|
| password reset | Reset your password | Reset your password | ignore it; the password stays |
| sign-in help | Sign-in help | Open the sign-in page | ignore it; nothing changes |
| welcome to an account made for you | Welcome to Oikonome | Choose your password | ignore it; the account stays unused |
| confirm your email | Confirm your email | Confirm your email address | ignore it; never confirmed without the link |
| confirm reminder | Confirm your email to keep your account | Confirm your email address | do nothing; it is removed on its own |
| frozen, will be deleted | Your account is frozen and will be deleted | Confirm your email address | nothing is needed |
| finish creating your account | Finish creating your account | Finish creating your account | ignore it; nothing changes without the link |
| signup invitation | Your Oikonome invite | Create your account | ignore it; no account without the link |
| household invitation (names who is asking) | You're invited to Oikonome | Create your account | ignore it if you don't know them |
| daily-summary invitation (names who is asking) | An invitation to a daily summary | Say yes or no | ignore it; one message is all that arrives |
| delivery check | Checking that mail reaches you | — | how to stop the summary |
| security change | Security change on your account | — (no link, by rule) | choose Forgot password on the sign-in page, then write in |
| sign-in email changed (to the old address) | Your sign-in email was changed | Put the account back on this address | the mail is itself the "not you" path |
| sign-in email changed, no link possible | Your sign-in email was changed | — | write in |
| sign-in email changed back | Your sign-in email was changed back | — | write in |
| confirm a new sign-in email | Confirm your new sign-in email | Confirm the new email | ignore it; nothing changes |
| second factor removed | Your second factor was removed | Reset your password (the request page) | write in straight away |
| account recovery requested | Account recovery requested | Cancel the reset | the mail is itself the "not you" path |
| account deleted | Your account has been deleted | — | — |
| test email | Oikonome test email | — | — |
| continuity packet (attachment) | Continuity packet | — | — |
| bank connection needs attention | A bank connection needs attention | Open Accounts | — |
| bank connection reconnected | Bank connection reconnected | — | — |
| account source failed over | An account source failed over | Open Accounts | — |
| savings goal update | Savings goal update | — | — |
| data collector quiet | A data collector has gone quiet | Open Doctor (account holders only) | — |

The last five are household mail: they go to the household's recipient
list and close with the unsubscribe line instead of the kit's footer.

## Tests

- `tests/test_every_customer_mail_wears_its_face.py` walks every mail in
  the table, per face.
- `tests/test_mail_kit_writes_both_bodies.py`,
  `tests/test_mail_face_is_decided_in_one_place.py`: the kit and the
  resolver.
- `tests/test_a_mailed_link_is_a_button_alone.py`: the button, the reset
  page in the notice that asks for a reset, no written-out address.
- `tests/test_a_plain_text_address_gets_no_html_part.py`,
  `tests/test_plain_text_email_is_each_addresss_own_choice.py`: text-only
  sending and the preference.
- `tests/test_mail_follows_the_theme_and_each_persons_format.py`: a real
  household's theme and choices, end to end.
