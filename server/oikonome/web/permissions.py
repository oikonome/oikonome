"""Who in a household may change what.

Three roles, and the difference between them is the size of the blast
radius, not the amount of the data anyone can see. Everybody in a
household sees everything: a partner who can read the balances but not the
plan is a worse product, not a safer one.

  * **owner** — the account. Can do everything, including the things that
    end it or hand it to somebody else.
  * **member** — can edit the household's money: transactions, bills,
    budgets, rules, categories, receipts, imports, syncs. Cannot do the
    handful of things that are the ACCOUNT rather than the money (below).
  * **viewer** — reads everything, writes nothing but their own account
    (password, factors, sessions, their own delivery preference).

The member line is drawn at irreversibility and reach, not at
importance. Recategorising a year of transactions is a bigger edit than
disconnecting a bank, and a member may do it: it is inside the household,
it is visible, and it can be undone. What a member may NOT do is the set
where a mistake — or a person who should not have been added — leaves the
household's control:

  * **ending the account** — delete it, or change the billing behind it.
  * **taking the data out** — the export ZIP, the database dump, the
    connections bundle, and every download that writes the ledger to a
    file (the transactions CSV / XLSX, the business CSVs and year-end
    package). A copy that has left the instance cannot be
    recalled, and "can't export" is most of what people mean when they say
    someone should not be able to walk off with the finances.
  * **deciding who else is in the household** — invites, removals, roles,
    delegated script tokens, support access. Otherwise the restriction is
    self-lifting: a member who can add a member can add an owner.
  * **the bank connections** — linking, re-keying, disconnecting, removing
    an account. These hold credentials, and disconnecting is felt by
    everyone in the house.
  * **the mail plumbing and where data is sent** — SMTP, the daily-email
    recipient list, AI backend URLs. Redirecting the household's mail to
    an outside mailbox is an export with extra steps, so it sits with the
    exports rather than with the settings a member may edit.

The policy is in ONE module because it is enforced in two places that
must not drift: the `current_user` choke point (every mutating request)
and the settings save (which is a single door carrying fifty fields, so
its owner-only fields are filtered rather than refused). A route added
tomorrow gets classified by `test_inventory_role_permissions.py`, which
fails when a new mutating route belongs to neither list — the same
technique the step-up inventory uses, for the same reason: reading the
route table by eye is how a gap gets in.
"""

from __future__ import annotations

import re

ROLES = ("owner", "member", "viewer")

# What an owner may hand out. 'owner' is deliberately absent: there is
# exactly one owner, and promoting somebody is a transfer of the account,
# not a role change — a different act with different consequences (billing,
# deletion rights, the ability to remove the previous owner) that should be
# designed on its own rather than fall out of a dropdown.
ASSIGNABLE_ROLES = ("member", "viewer")

DEFAULT_ROLE = "viewer"

# Doors that are the CALLER'S OWN ACCOUNT rather than the household's
# data. Every role holds these, viewers included — a view-only member
# still has a password to change, factors to enrol, sessions to revoke and
# their own delivery preference to set.
SELF_WRITE_OK = ("/api/logout", "/api/password/change", "/api/totp",
                 "/api/sessions/revoke", "/api/testing", "/api/passkeys",
                 "/api/devices",
                 "/api/me/email", "/api/me/push", "/api/account/leave",
                 # the caller's OWN login address: changing it (re-authed)
                 # and asking for a fresh verification link. A viewer whose
                 # verify link lapsed needs a route to a new one, and the
                 # owner cannot request it on their behalf.
                 "/api/email/change", "/api/verify-email/resend",
                 # this browser's/device's OWN push subscription — a
                 # view-only member still gets their own notifications
                 "/api/notify/push/subscribe", "/api/notify/push/unsubscribe",
                 # inline WebAuthn step-up: verifies an assertion against
                 # the caller's OWN passkey and mints a single-use
                 # self-scoped ticket — no privilege beyond the door it
                 # unlocks, and a passkey-only viewer needs it to pass
                 # step-up on the account doors above without burning a
                 # finite recovery code
                 "/api/stepup",
                 # the "sudo" window: proves the caller's OWN password /
                 # passkey and stamps the caller's OWN session — a viewer
                 # has to pass it to reach any of the doors above
                 "/api/auth/elevate",
                 # stopping a factor-clearing recovery on the caller's OWN
                 # account — every member has factors of their own to keep
                 "/api/recovery/cancel-pending")

# The writes a household under a READ-ONLY standing (a lapsed or cancelled
# subscription) still makes: read-only stops writes to the household's
# money, and must never trap the people in it. Two kinds of door:
#
#   - the caller's OWN account (the SELF_WRITE_OK doors, spelled out): a
#     lapsed subscription is no reason to keep a stolen session or device
#     token live, refuse a password change, or keep mailing someone who
#     switched notices off — the worker goes on sending through the
#     wind-down. Elevating (/api/auth/elevate, /api/stepup/*) rides here
#     too: the export and the erasure demand a fresh proof, and proving is
#     a POST.
#   - the ways OUT of the household, every one of which only takes
#     something away: taking the archive, deleting the account, leaving,
#     removing a member or making them view-only (the role door refuses a
#     promotion itself while read-only — a path cannot see the body),
#     revoking a script token, an invite or support access, unlinking a
#     bank, deleting a webhook, muting an alert, and the owner's switches
#     for one member's notices.
#
# Exact (METHOD, route path) pairs, never path families: a family admits
# every door anyone later mounts under it, and the gate is not consulted.
# "{name}" is one path segment, "{name:path}" an id that may hold a "/",
# as the route itself spells it. The inventory test
# (test_read_only_household_keeps_its_exits) fails on a new door under the
# old families that nobody has placed. An add-on's own billing namespace is
# the add-on's to keep open (web.app.BILLING_WRITE_OK).
READ_ONLY_EXITS: frozenset[tuple[str, str]] = frozenset({
    # the caller's own account
    ("POST", "/api/logout"),
    ("POST", "/api/password/change"),
    ("POST", "/api/totp/enroll"), ("POST", "/api/totp/confirm"),
    ("POST", "/api/totp/recovery-regenerate"), ("POST", "/api/totp/disable"),
    ("POST", "/api/passkeys/options"), ("POST", "/api/passkeys"),
    ("DELETE", "/api/passkeys/{pk_id}"),
    ("POST", "/api/sessions/revoke"),
    ("POST", "/api/devices"), ("POST", "/api/devices/abandon"),
    ("POST", "/api/devices/push"), ("POST", "/api/devices/revoke"),
    ("POST", "/api/devices/widget"),
    ("POST", "/api/me/email"), ("POST", "/api/me/push"),
    ("POST", "/api/email/change"), ("POST", "/api/email/change/cancel"),
    ("POST", "/api/email/change/resend"),
    ("POST", "/api/verify-email/resend"),
    ("POST", "/api/notify/push/subscribe"),
    ("POST", "/api/notify/push/unsubscribe"),
    ("POST", "/api/recovery/cancel-pending"),
    # feedback is how a person reaches whoever runs the instance — the one
    # conversation a lapsed household most needs to have
    ("POST", "/api/testing/feedback"),
    # proving it is you
    ("POST", "/api/auth/elevate"),
    ("POST", "/api/stepup/passkey/options"), ("POST", "/api/stepup/passkey"),
    # ways out of the household
    ("POST", "/api/export/token"),
    ("POST", "/api/account/delete"),
    ("POST", "/api/account/leave"),
    ("DELETE", "/api/users/{user_id}"),
    ("POST", "/api/users/{user_id}/role"),
    ("POST", "/api/users/{user_id}/notify"),
    ("DELETE", "/api/invites/{token_hash}"),
    ("POST", "/api/tokens/revoke"),
    ("POST", "/api/support-access/revoke"),
    ("POST", "/api/connections/{item_id:path}/disconnect"),
    # the same unlinking from one account's panel; the door refuses its
    # other modes itself while read-only
    ("POST", "/api/accounts/{account_id:path}/remove"),
    ("POST", "/api/webhooks/{hook_id}/delete"),
    ("POST", "/api/alerts/dismiss"), ("POST", "/alerts/dismiss"),
})

# The exits that need no read of the household — what a standing that
# freezes reads as well (a lapsed free trial) must still leave open beside
# its own resolution doors, so the person can still leave or erase.
LOCKOUT_EXITS = ("/api/account/delete", "/api/account/leave")

# What passes EVERY lockout, whatever froze the household: seeing the
# support access it granted and ending it. The grant stays usable for
# whoever runs the instance until it expires, lockout or not. Exact
# requests, not paths: a grant is made at the path that reads it. Kept out
# of the lockout table, whose open doors say a state can be escaped from
# inside the app; these two escape nothing.
SUPPORT_ACCESS_EXITS = (("GET", "/api/support-access"),
                        ("POST", "/api/support-access/revoke"))


def _door_pattern(template: str) -> "re.Pattern":
    import re
    return re.compile("^" + "/".join(
        "(?s:.+)" if seg.startswith("{") and seg.endswith(":path}")
        else "[^/]+" if seg.startswith("{") and seg.endswith("}")
        else re.escape(seg) for seg in template.split("/")) + "$")


_EXIT_PATTERNS = tuple((m, _door_pattern(t)) for m, t in READ_ONLY_EXITS)


def read_only_exit(method: str, path: str) -> bool:
    """Is this exact request one of READ_ONLY_EXITS?"""
    method = method.upper()
    return any(m == method and p.match(path) for m, p in _EXIT_PATTERNS)


# Doors that carry a BODY but change nothing: a read that has to be a POST
# because the question is too large or too structured for a query string.
# The gates that consult this module are method-based — anything that is
# not GET/HEAD/OPTIONS is a write — which is cheap and right for almost
# every route, and wrong for these. Left unnamed, a body-carrying read is
# refused as a write: a viewer is told to "ask the instance owner to make
# changes" for asking a question, which contradicts the policy at the top
# of this file (everybody in a household reads everything).
#
# The bar for this tuple is that the handler cannot write, not that it
# usually does not: a preview or an analyse step that stages rows for a
# later commit belongs on the write side, because it is half of an edit
# and the person who cannot finish it should not start it.
#
# Naming a route here waives the ROLE gate and NOTHING else — see
# `read_only_route`. A read-only standing and a hosted account with no
# enrolled factor still do not reach a route listed here.
READ_POST_OK = (
    # the conversational assistant over the household's own ledger: it
    # routes tool calls that only SELECT and returns prose (and, under
    # /report, the same answer as an HTML page). Nothing it can reach
    # changes the household's data; the one row an ask writes is the
    # caller's own entry in the question log, and the trim that bounds the
    # log deletes only the caller's own older entries, so a viewer asking
    # touches no one else's rows. Exact paths, not a
    # family: the question log under /assistant/history is deleted
    # through the same prefix, and that is a write.
    "/api/assistant",
    "/api/assistant/report",
)

# Owner-only path families. Prefix match at a segment boundary, so
# "/api/invites" covers "/api/invites/{hash}" and nothing that merely
# shares the spelling.
OWNER_ONLY = (
    # ending the account
    "/api/account/delete",
    "/api/billing",
    # who else is in the household, and what else holds its credentials
    "/api/invites", "/api/users", "/api/tokens", "/api/support-access",
    # where the ledger gets posted to
    "/api/webhooks",
    # data leaving the instance
    "/api/export", "/export", "/api/connections",
    # bank connections: linking, re-keying, disconnecting
    "/api/accounts/plaid", "/api/accounts/mx", "/api/accounts/simplefin",
    "/api/accounts/coinbase",
    # the collector script doors mint and rotate push credentials
    "/api/doctor/scripts",
    # the transitional Jinja twins of the same doors
    "/accounts/plaid", "/accounts/simplefin", "/settings/email",
    # the household's mail: re-inviting a recipient, testing the relay,
    # and sending the daily verdict to everyone on the list. The list
    # itself is filtered out of a member's settings save
    # (OWNER_ONLY_SETTINGS); these are the doors that ACT on it.
    "/api/settings/recipients", "/api/settings/smtp-test", "/api/jobs/email",
)

# Doors that put a live credential into the household: linking a bank or
# an exchange, and saving or clearing an aggregator's keys. The shared
# demonstration login is an owner, so the role gate above lets it through
# every one; the request gate refuses it here for the whole family
# (demoguard.deny_shared_credentials says why), so a door added under one
# of these prefixes later is refused to it without anyone remembering to.
SHARED_LOGIN_CREDENTIAL_DOORS = (
    "/api/accounts/plaid", "/api/accounts/mx", "/api/accounts/simplefin",
    "/api/accounts/coinbase",
    "/accounts/plaid", "/accounts/simplefin",
    # Plaid Enrich is billed per row to whoever holds the Plaid keys, so a
    # run started with the handed-out password spends someone else's money
    "/api/import/enrich",
)

# The same family where the path carries a connection id. Reconnecting an
# MX member restarts its syncing and its billing; disconnecting a Plaid
# bank releases the Item at Plaid, which cannot be undone — neither is the
# shared login's to decide for the household. (The account-removal door's
# disconnect modes are told apart by the body, so that door refuses them
# itself.)
SHARED_LOGIN_CREDENTIAL_PATTERNS = (
    re.compile(r"^/api/connections/(?s:.+)/(?:disconnect|reconnect|add-back)$"),
)

# Doors that act on the household's OTHER PEOPLE or reach them: who is in
# the household and what they may do (invites, roles, removal, what each
# member is sent), the principals and channels that outlive a login
# (script tokens, support access, webhooks, a phone or browser for the
# household's alerts, an imported connection bundle), and the sends that
# land in every member's inbox or on every member's phone. The shared
# demonstration login is an owner, so the role gate lets it through all of
# these; the request gate refuses it the whole family
# (demoguard.deny_shared_grant says why), so a door added under one of
# these prefixes later is refused to it without anyone remembering to.
# Its own switches stay open: /api/me/email and /api/me/push are not here.
SHARED_LOGIN_PEOPLE_DOORS = (
    "/api/invites", "/api/users", "/api/tokens", "/api/support-access",
    "/api/webhooks", "/api/connections/import",
    "/api/notify/phone", "/api/notify/push/subscribe",
    "/api/settings/outbound/resume", "/settings/email",
    # mail and notices sent to members, not to the caller
    "/api/jobs/email", "/api/notify/test", "/api/continuity/email",
)

# Owner-only doors whose path carries an id, so a prefix cannot name them.
OWNER_ONLY_PATTERNS = (
    # removing an account: 'hide' keeps history, but the same door
    # disconnects the institution and can purge its transactions
    re.compile(r"^/api/accounts/(?s:.+)/remove$"),
)

# Settings fields a member's save may not change. The settings door is one
# endpoint carrying the whole document, and the SPA posts every field on
# every save — so refusing the request would mean a member could never
# save anything. These keys are dropped from a non-owner's body instead,
# leaving whatever is stored untouched.
OWNER_ONLY_SETTINGS = frozenset({
    # mail plumbing: whoever sets the relay reads everything sent through it
    "smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from",
    "smtp_starttls", "smtp_no_verify",
    # who receives the household's daily mail (an outside mailbox here is
    # an export that arrives every morning), and the household-wide mute
    # list — otherwise a member could silence every recipient, the owner
    # included, or un-mute someone who opted out; a member's own mute goes
    # through /api/me/email. The one-address delta keys count the same.
    "email_recipients", "email_recipients_added", "email_recipients_removed",
    "email_muted_add", "email_muted_remove",
    # where transaction text is sent to be read — including which backend
    # serves each role, the vision model, and the consent that lets a
    # W-2's SSN or a check's account number leave the box for a remote
    # endpoint: both clients render all of these owner-only, and a member
    # must not be able to flip them with a raw settings POST
    "llm_url", "llm_api_key", "llm_backends", "llm_roles",
    "llm_vision_model", "llm_model", "llm_extra_body",
    "taxdocs_allow_remote_llm",
    # the household's clock and the hours its mail goes out — both clients
    # show these to the owner only, and the server has to agree
    "timezone", "email_schedule", "email_send_hour_utc",
    # the household-wide mute list (a member's OWN mute goes through
    # /api/me/email, not here) — otherwise a member could silence every
    # recipient, the owner included
    "email_muted",
    # bank-connection knobs that cost money or change what is billed /
    # detected — both clients render these owner-only, same class as the
    # AI endpoint. plaid_enrich_cap is a per-row Plaid spend ceiling and
    # plaid_recurring toggles a billed cross-check; the BYO aggregator
    # credentials point the whole household at an account's own Plaid/MX.
    "plaid_recurring", "plaid_enrich_cap",
    "plaid_client_id", "plaid_env", "mx_client_id", "mx_env",
    # the household's theme: every device follows it and the emails are
    # drawn in it, and both clients store a pick only when the owner makes
    # it (a member's is kept on their own device). An app from before that
    # rule still posts a member's pick, so it is dropped here rather than
    # refused: the rest of that save is theirs to make.
    "theme",
})
# NOTE: merchant_logos and feedback_enabled are NOT here on purpose — both
# clients expose them to members (a logo / feedback preference), so gating
# them server-side would make a member's
# toggle a silent 200 no-op that springs back with no error. Owner-only
# means the CLIENT renders it owner-only; keep this set and the clients'
# `owner &&` gating in lockstep, which the member-role test pins.


# Owner-only settings a member's save is REFUSED for changing instead of
# having them dropped. Each one decides what the household's data becomes
# — how far back the next bank link backfills (which cannot be widened once
# the link is made), and whether the nightly finder and the bank's own
# stream offer new bills and income at all — and a member's Import or
# Bills page shows the choice, so dropped it would read as saved and spring
# back. The stored value echoed back by a whole-document save is not a
# change and passes, so a member's budget edit in that same save still
# lands. Values are the 403 text; the clients gate these on the owner role.
OWNER_REFUSED_SETTINGS = {
    "history_months": "only the household's owner can change how far back "
                      "its history reaches",
    "setup_mode": "only the household's owner can change how the "
                  "household's bills are set up",
    "bill_detection_auto": "only the household's owner can change whether "
                           "new bills and income are found automatically",
}


def refused_setting_change(role: str, key: str, requested,
                           stored) -> str | None:
    """The 403 text when this role may not move `key` from `stored` to
    `requested` (both already read the way the settings GET publishes
    them), else None."""
    if role == "owner" or key not in OWNER_REFUSED_SETTINGS \
            or requested == stored:
        return None
    return OWNER_REFUSED_SETTINGS[key]


def path_within(path: str, prefixes) -> bool:
    """Whether a request path is one of these endpoints or nested under one.

    The gate allowlists name path FAMILIES ("/api/totp" admits
    "/api/totp/enroll"). A bare str.startswith would also admit any future
    sibling that merely shares the spelling — "/api/totp-foo" would sail
    through the viewer and 2FA-enrollment gates without anyone deciding it
    should — so matching is anchored at a segment boundary: the exact path,
    or the prefix followed by "/".
    """
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def lockout_open(method: str, path: str, still_open) -> bool:
    """Does a lockout that leaves the path families `still_open` let this
    request through?"""
    return (path_within(path, still_open)
            or (method.upper(), path) in SUPPORT_ACCESS_EXITS)


def owner_only(path: str) -> bool:
    """Is this door the account rather than the money?"""
    return (path_within(path, OWNER_ONLY)
            or any(p.match(path) for p in OWNER_ONLY_PATTERNS))


def credential_door(path: str) -> bool:
    """Does a write here put a live credential into the household, or end
    or restart one (a connection's disconnect or reconnect)?"""
    return (path_within(path, SHARED_LOGIN_CREDENTIAL_DOORS)
            or any(p.match(path) for p in SHARED_LOGIN_CREDENTIAL_PATTERNS))


def people_door(path: str) -> bool:
    """Does a write here act on, or send to, the household's other people,
    or mint a principal or channel that outlives the login?"""
    return path_within(path, SHARED_LOGIN_PEOPLE_DOORS)


def read_only_route(path: str) -> bool:
    """Is this door a read that merely arrives as a POST?

    Asked by the ROLE gate only, and that scope is the point. This
    tuple exists because "everybody in a household reads everything" is a
    statement about ROLES, so a body-carrying read must not be refused to
    a viewer. It says nothing about whether the ACCOUNT is entitled to the
    call. The billing read-only state and the hosted forced-2FA gate ask
    the second question and go on method alone; wiring this predicate into
    them would quietly exempt a route listed here from both — including a
    billed or step-up door. Adding a route here must never buy anything
    but the role gate.
    """
    return path in READ_POST_OK


def can_write(role: str, path: str) -> bool:
    """May a caller holding `role` make this mutating request?

    Unknown roles are treated as viewers. A typo in a role column, or a
    value from a future version restored onto an older one, must fail to
    the least privilege rather than the most.
    """
    if role == "owner":
        return True
    if path_within(path, SELF_WRITE_OK) or read_only_route(path):
        return True
    if role == "member":
        return not owner_only(path)
    return False


def denial(role: str, path: str) -> str:
    """What to tell someone the gate just refused.

    A member and a viewer are refused for different reasons and can do
    different things about it, so they are not told the same sentence.
    """
    if role == "member":
        return ("this is an owner-only change — ask the account owner "
                "(connections, exports, members and billing stay with them)")
    return "view-only access — ask the instance owner to make changes"


# Restoring an export is not an import: it merges a whole other ledger —
# accounts, connections, settings — into this household, and the archive
# comes from outside the instance. It is the mirror of the export door, so
# it answers to the same role.
RESTORE_DENIED = ("restoring an export is owner-only — a member can import "
                  "transactions, but replacing the household's data is the "
                  "account owner's call")


def may_restore(role: str) -> bool:
    return role == "owner"


def settings_for(role: str, body: dict) -> dict:
    """A settings body with the fields this role may not set removed.

    Owners get their body back untouched. Everyone else gets a copy
    missing the owner-only keys, which the save then leaves at whatever is
    already stored — the alternative, refusing the whole save, would stop a
    member editing budgets because the form also carries an SMTP host they
    never typed.
    """
    if role == "owner" or not isinstance(body, dict):
        return body
    # a delta spelled <owner-only key>_<verb> edits the same stored value,
    # so it is dropped with its key rather than slipping past by name
    return {k: v for k, v in body.items()
            if k not in OWNER_ONLY_SETTINGS
            and not any(k.startswith(o + "_") for o in OWNER_ONLY_SETTINGS)}
