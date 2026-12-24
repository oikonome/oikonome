"""Inventory: every mutating route has decided what a MEMBER may do with it.

A household has three roles. Owner and viewer were easy to keep straight
because the gate was one line — anybody who was not the owner could not
write at all. The member role removes that simplicity: a member passes the
write gate, so from now on every mutating route is either something a
member may do or something only the owner may do, and NOT deciding is
itself a decision — the permissive one.

This file is the triage. It is deliberately shaped like
`test_inventory_stepup.py`, which exists for the same reason: reading the
route table by eye is how the gaps get in.

Three ways a route can be classified, checked in this order:

* **owner by policy** — `permissions.owner_only(path)` says so. This is
   the list a reader should look at first, because it is the product
   promise: connections, exports, the household roster, billing.
* **owner in the handler** — the route calls `_owner_only(...)` or reads
   the role itself. Doors whose path carries an id cannot be named by a
   prefix, and a few (the ZIP restore) depend on the request body rather
   than the path.
* **MEMBER_OK** — written down here, on purpose, one line each.

A new mutating route that is none of the three fails this test, and the
person who added it decides which it is while they still remember why.
"""

import re
import unittest

from oikonome import ext
from oikonome.web import permissions
from oikonome.web.app import app

from .util import all_routes, handler_source, mutating_routes, route_key

# Reads its own authorization instead of leaning on the path policy.
INLINE_OWNER = re.compile(
    r"_owner_only\(|may_restore\(|"
    r'role"\]\s*!=\s*"owner"|role"\)\s*!=\s*"owner"')

# Doors that answer before any session exists (login, signup, invite
# claim, the pre-auth mail links) and the operator console, which has its
# own credential and is not a household role at all. Detected structurally
# — no `Depends(current_user)` / `Depends(_user())` — rather than listed,
# so the set cannot go stale.
SESSION_DEPS = ("Depends(current_user)", "Depends(_user())")

# Everything a member may do. Grouped the way the product talks about it;
# each line is somebody's decision, not a leftover.
MEMBER_OK = {
    # --- the household's money: the whole point of the role -------------
    "POST /api/transactions/{txn_id:path}/category",
    # a hand split of one charge is bookkeeping like a category pick
    "PUT /api/transactions/{txn_id:path}/split",
    "DELETE /api/transactions/{txn_id:path}/split",
    "POST /api/transactions/{txn_id:path}/note",
    # whom a check paid: written as its note, the same bookkeeping
    "POST /api/transactions/{txn_id:path}/check-payee",
    # which payee a charge was paid to, of the two the server offers: the
    # same bookkeeping, behind the same edit check
    "POST /api/transactions/{txn_id:path}/payee-answer",
    "POST /api/transactions/{txn_id:path}/owner",
    "POST /api/transactions/{txn_id:path}/entity",
    "POST /api/transactions/{txn_id:path}/receipt",
    "POST /api/transactions/bulk",
    # retiring a pending hold the bank abandoned: inside the household,
    # visible, and reversible (removed=1 keeps the row and its id)
    "POST /api/transactions/retire-pending",
    "POST /transactions/recategorize",
    "POST /api/categories/rename",
    "POST /api/merchants/merge",
    "POST /api/merchants/rename",
    "POST /api/merchants/undo",
    "POST /api/rules/set",
    "POST /api/rules/delete",
    "POST /api/rules/disable",
    "POST /api/bills/save",
    "POST /api/bills/delete",
    "POST /api/bills/restore",
    "POST /api/bills/toggle",
    "POST /api/income/payer",
    "POST /api/business/paycheck-series",
    "POST /api/bills/detect",
    "POST /api/bills/hint",
    "POST /api/bills/proposal",
    "POST /api/bills/proposals/approve-all",
    "POST /api/bills/merchant-category",
    "POST /api/bills/merchant-category/preview",
    "POST /api/bills/merchant-category/undo",
    "POST /bills/detect",
    "POST /bills/proposal",
    "POST /api/reimburse/link",
    # the matcher's line: the link tried and rolled back, nothing kept
    "POST /api/reimburse/selection",
    "POST /api/reimburse/unlink",
    "POST /api/reimburse/{txn_id:path}/flag",
    "POST /api/reimburse/{txn_id:path}/unflag",
    "POST /api/receipts/{rid}/parse",
    "POST /api/receipts/{rid}/items/{line}/tag",
    "DELETE /api/receipts/{rid}",
    # a receipt snapped before its charge, and pairing it by hand: the same
    # bookkeeping as attaching one to the transaction
    "POST /api/receipts",
    "POST /api/receipts/{rid}/match",
    "POST /api/receipts/{rid}/unmatch",
    "POST /api/receipts/{rid}/details",
    # saying two receipts are one slip or two purchases: bookkeeping on
    # the household's own receipts, like pairing one by hand
    "POST /api/receipts/{rid}/same-slip",
    "POST /api/receipts/{rid}/two-purchases",
    "POST /api/budget/snapshots/backfill",
    # keeping the starting budget as the household's own: the same act
    # as saving the plan, which a member may
    "POST /api/budget/starting/accept",
    # the debt payoff plan (method, extra payment, rate overrides) is a
    # budget the household keeps, not the account
    "POST /api/debt-plan", "POST /api/debt-plan/same-payment",
    "POST /api/settings",
    "POST /settings",
    "POST /api/assistant",
    # a POST only in shape: the answer's blocks go up, an HTML page of
    # them comes back, nothing is written
    "POST /api/assistant/report",
    # the household's own question log: a member may tidy it
    "DELETE /api/assistant/history/{turn_id}",
    "DELETE /api/assistant/threads/{thread_id}",
    "DELETE /api/assistant/history",

    # --- the business books, for a household that runs one --------------
    "POST /api/business/entities",
    "PATCH /api/business/entities/{entity_id}",
    "DELETE /api/business/entities/{entity_id}",
    "POST /api/business/entities/{entity_id}/archive",
    "POST /api/business/entities/{entity_id}/restore",
    "POST /api/business/entities/{entity_id}/status",
    "POST /api/business/entities/{entity_id}/vendors",
    "POST /api/business/entities/{entity_id}/equity",
    "POST /api/business/entities/{entity_id}/owner-transfer",
    "POST /api/business/entities/{entity_id}/equity/{movement_id}/pairing",
    "DELETE /api/business/entities/{entity_id}/equity/{movement_id}",
    "POST /api/business/entities/{entity_id}/mileage",
    "DELETE /api/business/entities/{entity_id}/mileage/{trip_id}",
    "POST /api/business/entities/{entity_id}/compliance",
    "DELETE /api/business/entities/{entity_id}/compliance/{obligation_id}",
    "POST /api/business/entities/{entity_id}/reimburse",
    "POST /api/business/entities/{entity_id}/import-flags",
    "POST /api/business/entities/{entity_id}/transactions/{txn_id:path}/class",
    "POST /api/business/combine",
    "POST /api/business/{txn_id:path}/flag",
    "POST /api/business/{txn_id:path}/unflag",
    "POST /api/accounts/{account_id:path}/entity",
    "POST /api/accounts/{account_id:path}/owner",
    # the people money is for, and which person each tax role is: the
    # household's bookkeeping, like an account's owner label
    "DELETE /api/people/{person_id}",
    "POST /api/people",
    "POST /api/people/order",
    "POST /api/people/roles",
    "POST /api/people/{person_id}",
    "POST /api/people/{person_id}/archive",
    "POST /api/people/{person_id}/unarchive",
    # whose each charge is: a hand edit, a rule, an account's default
    "DELETE /api/people/rules/{rule_id}",
    "DELETE /api/transactions/{txn_id:path}/people",
    "POST /api/accounts/{account_id:path}/person",
    "POST /api/people/amazon-accounts",
    "POST /api/people/card-users",
    "POST /api/people/rules",
    "POST /api/people/rules/{rule_id}/enabled",
    "POST /api/people/rules/{rule_id}/seen",
    "POST /api/transactions/{txn_id:path}/people",

    # --- accounts as DATA (naming, tidying, manual balances). Linking,
    # re-keying and disconnecting are the owner's and live in the policy
    # list; nothing here touches a credential or an aggregator item.
    "POST /api/accounts/add",
    "POST /api/accounts/rename",
    "POST /api/accounts/classify",
    "POST /api/accounts/exclude",
    "POST /api/accounts/balance",
    "POST /api/accounts/links",
    "POST /api/accounts/links/dismiss",
    "POST /api/accounts/links/{group_id}/order",
    "DELETE /api/accounts/links/{group_id}",
    "POST /accounts/add",
    "POST /accounts/balance",
    "POST /accounts/classify",

    # --- importing transactions. A ZIP through these doors is a RESTORE
    # and is refused for members inside the handler (permissions.
    # may_restore), which is why /api/import — and since the no-JS door
    # gained the same zip-to-background-restore branch, POST /import —
    # read as owner-guarded above while members still import files.
    "POST /api/import/mapped",
    "POST /api/import/ynab-accounts",
    "POST /api/import/rollback",
    "POST /api/import/bulk/analyze",
    "POST /api/import/bulk/run",
    # stopping a folder import the household started only removes work
    "POST /api/import/bulk/jobs/{job_id}/cancel",
    "POST /api/import/taxdoc/analyze",
    "POST /api/import/taxdoc/commit",
    "DELETE /api/import/taxdoc/w2s/{doc_id}",
    "POST /api/import/taxdoc/w2s/{doc_id}/owner",
    # anyone who may import may take a stored document back out (put back
    # for 30 days; an earnings record or a multi-year one steps up)
    "DELETE /api/import/taxdoc/stored/{upload_id}",
    "POST /api/import/taxdoc/stored/{upload_id}/restore",
    "POST /api/import/taxdoc/stored/{upload_id}/payer",
    "POST /api/import/plan-activity",
    "POST /api/import/coinbase",
    "POST /api/import/amazon",
    "POST /api/import/costco",
    "POST /import/mapped",
    "POST /import/rollback",

    # --- running the household's jobs. Refreshing data is not changing
    # the connection that carries it.
    "POST /api/jobs/sync",
    "POST /api/jobs/sync/start",
    "POST /accounts/sync",
    "POST /api/accounts/sync",
    "POST /api/alerts/dismiss",
    "POST /api/alerts/restore",
    "POST /alerts/dismiss",
    "POST /alerts/restore",

    # --- their OWN account: password, factors, sessions, devices, the
    # address the mail goes to, and leaving the household. Viewers hold
    # these too (permissions.SELF_WRITE_OK).
    "POST /api/password/change",
    "POST /api/email/change",
    "POST /api/email/change/cancel",
    "POST /api/email/change/resend",
    "POST /api/me/email",
    "POST /api/me/push",
    "POST /api/account/leave",
    "POST /api/sessions/revoke",
    "POST /api/totp/enroll",
    "POST /api/totp/confirm",
    "POST /api/totp/disable",
    "POST /api/totp/recovery-regenerate",
    "POST /api/passkeys",
    "POST /api/passkeys/options",
    "DELETE /api/passkeys/{pk_id}",
    "POST /api/stepup/passkey",
    "POST /api/stepup/passkey/options",
    "POST /api/auth/elevate",
    # stopping a factor-clearing recovery on their own account
    "POST /api/recovery/cancel-pending",
    "POST /api/devices/push",
    "POST /api/devices/widget",
    "POST /api/devices/revoke",
    "POST /api/notify/push/subscribe",
    "POST /api/notify/push/unsubscribe",
    "POST /api/verify-email/resend",
    "POST /api/testing/feedback",
} | set(ext.gate.inventory().get('member_routes', ()))


# Member routes with ONE owner-only option: a member may use the route,
# and the handler refuses the named option to anyone but the owner. The
# inline owner check those handlers carry is that option's gate, not the
# route's, so they are not "both" — and each is held to actually naming
# the option next to its owner check below.
OWNER_ONLY_OPTIONS = {
    # undoing an import is a member's; deleting the rows an older feed may
    # rely on (force_kept) is the owner's, as on the account-remove door
    "POST /api/import/rollback": "force_kept",
    "POST /import/rollback": "force_kept",
    # members save their own budget and notice settings; the three
    # investment keys (fees, fee-free masks, money-in overrides) are the
    # owner's, like the rest of the Connections section
    "POST /api/settings": "advisory_fees",
}


# A GET that hands the household's data over as a FILE. The write gate in
# `current_user` goes on method, so a download never meets the role policy
# there: each one has to read the role itself, and this is the list of the
# ones that may answer a member and a view-only login anyway.
DOWNLOAD_MARK = re.compile(r"_same_site_download\(|attachment;")
# a download door is owner-gated when it checks the role itself, or when it
# redeems a one-shot ticket only the owner's door can mint
OWNER_DOWNLOAD = re.compile(INLINE_OWNER.pattern + r"|_redeem_export_ticket\(")
MEMBER_DOWNLOAD_OK = {
    # one receipt's own image: the same picture the receipt page shows,
    # not a copy of the ledger
    "GET /api/receipts/{rid}/image",
    # the receipts page's per-tag month report, as CSV or JSON: line items
    # off receipts the household photographed, not the transaction ledger
    "GET /api/receipts/report",
    # an entity's filing deadlines as a calendar file — dates, no money
    "GET /api/business/entities/{entity_id}/compliance.ics",
}


def download_routes() -> dict:
    """`GET path` -> handler source for every GET that serves a file."""
    out = {}
    for r in all_routes(app):
        if "GET" not in r.methods:
            continue
        src = handler_source(r)
        if not any(d in src for d in SESSION_DEPS):
            continue
        if DOWNLOAD_MARK.search(src):
            out[f"GET {r.path}"] = src
    return out


class LedgerDownloadInventoryTests(unittest.TestCase):
    """Every door that writes the household's data to a file is the
    owner's, unless it is named in MEMBER_DOWNLOAD_OK on purpose."""

    def setUp(self):
        self.doors = download_routes()

    def test_every_download_is_owner_gated_or_listed(self):
        open_doors = sorted(k for k, src in self.doors.items()
                            if not OWNER_DOWNLOAD.search(src)
                            and k not in MEMBER_DOWNLOAD_OK)
        self.assertEqual(
            [], open_doors,
            f"download door(s) a member or viewer can use: {open_doors}. "
            "Taking the data out is the owner's — check the role in the "
            "handler (_owner_only), or name the door in MEMBER_DOWNLOAD_OK "
            "with the reason a member may carry it away.")

    def test_member_download_list_has_not_gone_stale(self):
        gone = sorted(k for k in MEMBER_DOWNLOAD_OK if k not in self.doors)
        self.assertEqual([], gone,
                         f"MEMBER_DOWNLOAD_OK names gone door(s): {gone}")

    def test_the_ledger_downloads_are_owner_only(self):
        for key in ("GET /api/transactions/export",
                    "GET /api/business/export.csv",
                    "GET /api/business/entities/{entity_id}/pnl.csv",
                    "GET /api/business/entities/{entity_id}/package.zip",
                    "GET /export", "GET /export/dump",
                    "GET /export/continuity"):
            self.assertIn(key, self.doors, f"{key} vanished")
            self.assertTrue(OWNER_DOWNLOAD.search(self.doors[key]),
                            f"{key} is no longer owner-only")


class RolePermissionInventoryTests(unittest.TestCase):

    def setUp(self):
        self.routes = {}
        for r in mutating_routes(app):
            src = handler_source(r)
            if any(d in src for d in SESSION_DEPS):
                self.routes[route_key(r)] = (r.path, src)

    def _owner_guarded(self, key: str) -> bool:
        path, src = self.routes[key]
        return permissions.owner_only(path) or bool(INLINE_OWNER.search(src))

    def test_every_mutating_route_is_triaged(self):
        untriaged = sorted(k for k in self.routes
                           if not self._owner_guarded(k)
                           and k not in MEMBER_OK)
        self.assertEqual(
            [], untriaged,
            f"new mutating route(s) with no member decision: {untriaged}. "
            "Either make it owner-only (add the path family to "
            "permissions.OWNER_ONLY, or check the role in the handler), or "
            "add it to MEMBER_OK — a route nobody classifies is one a "
            "member gets by default.")

    def test_member_list_has_not_gone_stale(self):
        gone = sorted(k for k in MEMBER_OK if k not in self.routes)
        self.assertEqual(
            [], gone, f"MEMBER_OK names route(s) that no longer exist: {gone}")

    def test_nothing_is_both(self):
        """A route cannot be a member's and the owner's at once. When the
        two disagree the handler wins silently, so the list would be
        documentation of something that is not true."""
        both = sorted(k for k in MEMBER_OK
                      if k in self.routes and self._owner_guarded(k)
                      and k not in OWNER_ONLY_OPTIONS)
        self.assertEqual(
            [], both,
            f"listed as member-allowed but owner-guarded in code: {both}")

    def test_owner_only_options_are_gated_in_their_handlers(self):
        for key, option in OWNER_ONLY_OPTIONS.items():
            self.assertIn(key, MEMBER_OK, key)
            path, src = self.routes[key]
            self.assertFalse(permissions.owner_only(path), key)
            self.assertTrue(INLINE_OWNER.search(src), key)
            self.assertIn(option, src, key)

    def test_a_viewer_can_reach_its_own_account_doors(self):
        """SELF_WRITE_OK is 'every role holds these, viewers included' —
        so a VIEWER (not just a member) may verify and change its own login
        address and manage its own push subscription. Otherwise a viewer
        whose verify link lapses is a permanent dead end: Resend and the
        change form both 403, and the owner has no door to help either."""
        for path in ("/api/email/change", "/api/verify-email/resend",
                     "/api/notify/push/subscribe",
                     "/api/notify/push/unsubscribe",
                     "/api/password/change", "/api/auth/elevate"):
            self.assertTrue(permissions.can_write("viewer", path),
                            f"a viewer is wrongly refused {path}")

    def test_the_promised_owner_only_doors_really_are(self):
        """The four things the product says a member cannot do, pinned by
        the route that does each one."""
        for key in ("POST /api/account/delete",     # end the account
                    "POST /api/export/token",       # take the data out
                    "POST /api/invites",            # add somebody
                    "DELETE /api/users/{user_id}",  # remove somebody
                    "POST /api/users/{user_id}/role",
                    "POST /api/accounts/plaid/keys",       # connections
                    "POST /api/connections/{item_id:path}/disconnect"):
            self.assertIn(key, self.routes, f"{key} vanished")
            self.assertTrue(self._owner_guarded(key),
                            f"{key} is no longer owner-only")


if __name__ == "__main__":
    unittest.main()
