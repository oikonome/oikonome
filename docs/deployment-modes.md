# Deployment modes: self-hosted vs hosted

Oikonome runs in two modes:

- **Self-hosted** (the default): one household runs its own instance.
  `OIKONOME_HOSTED` is unset.
- **Hosted**: an operator runs the instance for other people. The operator
  sets `OIKONOME_HOSTED=1` (passed through to both the server and worker
  containers by `docker/compose.yaml`).

The server reads the flag from the environment
(`envnum.env_flag("OIKONOME_HOSTED")`, so `0`, `false`, `off`, `no` and
empty all mean self-host — only an affirmative value turns hosted mode on),
the login/setup templates through the `hosted()` Jinja global
(`server/oikonome/web/todayview.py`), and the SPA through the `hosted` field
of `/api/me`.

In one sentence: hosted mode assumes **accounts belong to people the
operator does not live with**. Households arrive by invite rather than
through the first-boot setup wizard, mailbox control is proved before mail
or access is granted, a second factor is mandatory, the operator console is
passkey-only, outbound requests to tenant-supplied URLs may not reach
private addresses, and the shared infrastructure the instance runs on is
not described to tenants.

An **installed add-on** (`server/oikonome/ext.py`) may add gating, intake
and console panes of its own on top of either mode; with nothing installed
the product gates nothing and caps nothing. A **hosted** instance with no
add-on must say so — `OIKONOME_HOSTED_BILLING=none` — or it refuses to
start: a hosted image built without the add-on would otherwise be
indistinguishable from that mode and bill nobody. See `DEVELOPMENT.md` →
*Extension points*.

**Rule: every new mode-dependent behavior adds its row to the table below
in the same commit that introduces it.** This table is the contract for
what diverges between the two modes — if it isn't listed here, the two
modes must behave identically.

| Behavior | Self-hosted | Hosted | Mechanism |
|---|---|---|---|
| Accounts | The instance is claimed once through `/setup` (gated by `OIKONOME_SETUP_TOKEN`) and stays one household; `/signup` 403s and `/` redirects to `/setup` or `/app/` | `/setup` is gone (redirect + 404); `/signup` creates households, invite-gated unless `OIKONOME_OPEN_SIGNUP=1` — and an invite is still honoured when the gate is open | `OIKONOME_HOSTED` / `OIKONOME_OPEN_SIGNUP` checks in `signup()`, `index()`, `setup_page()`, `setup_submit()`; `auth/signup_invites.py` |
| Email verification | Accounts are created verified; an email change keeps them verified | Accounts start unverified and a single-use link stamps `verified_at` (any unexpired link sent to the account's current address works). An email change waits for the new mailbox: the link goes to the new address and the account moves, verified, only when the button on the page it opens is pressed. An address whose earlier account was never verified can be reclaimed through the mailbox | `hosted` branches in `signup()` / the email-change route; `auth/email_change.py`, `auth/signup_reclaim.py` |
| Household invite delivery | The mint returns a one-time link for the owner to pass along (and mails it when SMTP and `OIKONOME_BASE_URL` are set) | The mint requires an address, mails the link there, withholds the URL, and binds the claim to that address inside the burn | `OIKONOME_HOSTED` check in `invites.create()`; `invites.bound_address()` inside `claim()` |
| Second factor | Optional | Mandatory: a session holding neither TOTP nor a passkey may read but not write until one is enrolled | `OIKONOME_HOSTED` check in `current_user()` |
| Passkeys (WebAuthn) | Absent — every passkey route 404s, and a LAN instance on plain http has no secure origin to enrol one anyway | Available: register / login / list / delete, with step-up re-auth on posture changes | `_require_hosted()` on the passkey routes; the SPA additionally needs a secure context |
| Operator console credential | The operator token; optionally passkeys with the token as break-glass (`OIKONOME_ADMIN_REQUIRE_PASSKEY=1`), or no token at all | Passkey only — the token is refused as a credential whatever `.env` says, and only still acts as the on-switch | `adminconsole._token_login_enabled()`; `auth/admin_passkeys.py`; see `specs/admin-console.md` |
| Public-intake spam defense | Off, and there is no public form to screen. `OIKONOME_SPAM_DEFENSE=1` only withholds outgoing mail (invitations, address confirmations) to domains on the public blocklist | On: a refreshed public blocklist plus a budgeted reputation lookup, with flagged addresses dropped silently | `OIKONOME_SPAM_DEFENSE` (defaults to `OIKONOME_HOSTED`), `web/spamdefense.py` |
| Outbound URLs a tenant supplies (LLM, SimpleFIN claim, SMTP host) | Private and LAN addresses allowed — a local model and a LAN relay are first-class; only the cloud metadata address is blocked | Every resolved address must be public, and the fetch pins DNS so a rebinding resolver cannot swap addresses between check and connect. The operator's own env-configured LLM backend stays exempt | `OIKONOME_HOSTED` checks in `web/netguard.py`; config provenance in `engine/llm_categorize.py` |
| Webhook URLs | Any http(s) URL, LAN and private addresses included — a Home Assistant box on the same network is the common case; only the cloud metadata address is blocked | https only, every resolved address public, DNS pinned at send time — the same policy as the other tenant-supplied URLs | `notify/webhooks.py` `_check_url` + `netguard` |
| Report email recipients | Free-form addresses (the operator owns the SMTP account) | Every recipient must hold an account on the tenant — the settings door refuses outsiders, restore drops them, the worker filters at send time. `OIKONOME_HOSTED_FREEFORM_RECIPIENTS=1` lifts it for a test instance | `web/mailguard.py`, `jobs/worker.py` |
| Signups that never confirm | Nothing to do — accounts are born verified | Day 7: one reminder per unconfirmed person with a fresh link. Day `OIKONOME_UNVERIFIED_REAP_DAYS` (30): the household is frozen (`status='unverified_expired'`, the resend door stays open), the owner is mailed the deletion date and a fresh link, and the nightly purge erases it a week later. A click confirms the address and the page it lands on carries the button that reopens the household (a POST, so a mail scanner's prefetch cannot lift a freeze); a household with money attached or where anyone ever confirmed is never touched. `0` turns it off | `jobs/unverified.py`, run from the worker's nightly sweep before the purge |
| Which owner receives household mail | Always the owner, verified or not | Only a verified owner; an all-unverified tenant receives nothing | `OIKONOME_HOSTED` check in the worker's recipient resolution |
| Mail delivery configuration | Tenant SMTP settings win, `OIKONOME_SMTP_*` is the fallback — except account-recovery mail (reset, unlock, factor-cleared), which always uses `OIKONOME_SMTP_*` when it is set — and the setup wizard offers an SMTP step | Always the operator's `OIKONOME_SMTP_*`: a tenant relay that is stored anyway (a restored household's, say) is ignored, the settings door refuses to save one, and the wizard omits the step | `report.resolve_smtp()`; `_no_smtp_byo_on_hosted()` on the settings door; the SPA's step list keyed on `me.hosted` |
| Bounce webhook | Off unless `OIKONOME_EMAIL_WEBHOOK_TOKEN` is set — a local relay has none to send, and the send path still detects a refused address on its own | Set, so a hard bounce is known when the relay reports it rather than one send later | unset ⇒ the route 404s |
| Unsent one-time links | A link the instance could not email is logged in full, so the operator can hand it over | Only a fingerprint and a "not emailed" note; the link never lands in a log line | `OIKONOME_HOSTED` check in `_log_link()` |
| Bring-your-own aggregator keys | Plaid / MX / SimpleFIN keys are saved per tenant | Refused on every keys door — connections run under the operator's credentials, and a restored connections bundle has its keys and items stripped | `_no_byo_on_hosted()`; `OIKONOME_HOSTED` check in `sync/connections_bundle.py` |
| Aggregator extra products (liabilities, holdings) | Requested at link time and pulled daily — the keys and the bill are the household's own; `OIKONOME_PLAID_PRODUCTS_EXTRA=none` opts out of both halves, and of the per-request billed calls (recurring streams, Enrich) too | Requested only when the installed gate or `OIKONOME_PLAID_PRODUCTS_EXTRA` names them, so a separately-billed product is never attached to an Item silently | `extra_products` and `plaid_product_allowed` in `sync/plaid.py` |
| Connect surface (SPA) | A provider comparison grid with bring-your-own-key setup flows | One "Connect your accounts" door (live when the operator's aggregator credentials are set — `/api/me.bank_link`), plus file imports and API scripts | `me.hosted` + `me.bank_link` in `components/ConnectHub.tsx` |
| Full database dump | Available to the owner of a single-tenant instance (`pg_dump`) | 403 — `pg_dump` bypasses RLS; the per-tenant export ZIP is the way out. A multi-tenant instance is refused even without the flag | `OIKONOME_HOSTED` check plus the real tenant count in `web/pages.py` |
| Settings and Doctor disclosure | SMTP fields, aggregator key fields and the env LLM backend are shown; Doctor reports database size, disk, memory and the SMTP host | Those fields are withheld and the shared-infrastructure rows drop out — Doctor says delivery is managed by the host | `OIKONOME_HOSTED` checks in `_settings_view()` and `web/doctor.py` |
| Feedback package contents | Includes the recent process log ring only while the instance demonstrably holds at most one tenant | Never includes it — the ring is process-wide and would carry other households' lines; the tenant-scoped doctor bundle stays | `feedback._single_tenant_instance()` |
| Operator notice on a new household | None | One email per new household (the address and the household id), sent off the request so a slow relay never fails a signup | `OIKONOME_OPERATOR_EMAIL` + SMTP; `_notify_operator_signup` |
| `/api/me` `hosted` flag | `false` | `true` — the one switch the SPA keys every client-side divergence on | `OIKONOME_HOSTED` read in the `/api/me` handler |
| Billing at startup | Nothing required | The gate add-on must be installed, or `OIKONOME_HOSTED_BILLING=none` set; otherwise the process refuses to start | `ext.require_hosted_billing()` at app import |

Note: **demo mode is not a deployment mode.** A demo instance is a
per-tenant flag (synthetic data, disabled data and security doors) and
behaves the same under either mode; it has no `OIKONOME_HOSTED` dependency.
