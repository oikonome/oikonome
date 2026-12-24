"""Undoing a login-email change from the address it moved away from —
the token half. The door that spends it lives in ``web.app``; migrations
191 and 192 record the why. Everything here runs on the ADMIN connection: the
email change already does (the app role cannot write users.email), and
the restore it pays for is the same write.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets

# Long enough for someone who reads that inbox every few days, short
# enough that a mailbox the owner left on purpose stops speaking for the
# account soon after.
REVERT_TTL = dt.timedelta(hours=72)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(admin_conn, user_id, old_email: str, new_email: str) -> str:
    """Mint the link for one change; returns the RAW token.

    Only an earlier unspent link to the SAME old address is burnt (the
    newest link is the one that works). Links to other addresses stand: a
    hijacker who changes the address twice must not be able to spend the
    owner's link by making a second change. The household is read from
    the account as it stands, so the link dies if the row ever moves.

    The new link takes the place of the earliest LIVE one it replaces: its
    created_at is that link's, not now. Earliest-wins (``burn_later``)
    orders by created_at, so a fresh stamp would let a hijacker push the
    owner's link behind their own simply by changing the address back
    again — A to B, B to A (their link, to B), A to B (the owner's link
    re-minted after theirs).

    An expired link passes its place on only within one run of changes:
    when another address's link, still live now, already stood in line
    before the expired one ran out. Without that, waiting out the owner's
    link would put the hijacker's own first. With no such link the account
    had settled, and an address the owner gave up long ago must not come
    back ahead of the owner's live link when a hijacker moves the account
    through it.

    So created_at is a place in line, not the time of this change; that is
    `expires_at` less REVERT_TTL, on the database's clock like the members'
    own dates (`lookup`'s changed_at)."""
    token = secrets.token_urlsafe(32)
    admin_conn.execute(
        """WITH burnt AS (
               UPDATE email_change_reverts SET used_at=now()
                WHERE user_id=%s AND lower(old_email)=lower(%s)
                  AND used_at IS NULL
            RETURNING created_at, expires_at)
           INSERT INTO email_change_reverts
               (user_id, tenant_id, old_email, new_email, token_hash,
                created_at, expires_at)
           SELECT id, tenant_id, %s, %s, %s,
                  COALESCE((SELECT min(created_at) FROM burnt
                             WHERE burnt.expires_at > now()
                                OR EXISTS (
                                   SELECT 1 FROM email_change_reverts o
                                    WHERE o.user_id=%s AND o.used_at IS NULL
                                      AND lower(o.old_email)<>lower(%s)
                                      AND o.expires_at > now()
                                      AND o.created_at <= burnt.expires_at)),
                           now()),
                  now() + make_interval(secs => %s)
             FROM users WHERE id=%s""",
        (user_id, old_email, old_email, new_email, _h(token),
         user_id, old_email,
         REVERT_TTL.total_seconds(), user_id))
    return token


def lookup(admin_conn, token: str, *, for_update: bool = False) -> dict | None:
    """The revert IF the token is real, unexpired and unused, and the
    account is not already back on the address it names (then there is
    nothing to undo). Joined to the account's current address and tenant
    so the caller can say what will change.

    `changed_at` is when the change this link undoes was ASKED for. The
    link was minted when the address moved, read from its own expiry, since
    `created_at` may be an older link's (`create`); never before
    created_at, which is the floor should REVERT_TTL be lengthened while a
    link is out. On a hosted instance the move waits for the new mailbox,
    up to a day and longer with resends, and whoever asked keeps their
    session meanwhile: a member they invite in that gap must count as
    joined since the change (`_asked_at`)."""
    if not token or len(token) > 200:
        return None
    row = admin_conn.execute(
        """SELECT r.id, r.user_id, r.old_email, r.new_email,
                  GREATEST(r.created_at,
                           r.expires_at - make_interval(secs => %s))
                      AS changed_at,
                  u.email AS current_email, u.tenant_id
             FROM email_change_reverts r JOIN users u ON u.id = r.user_id
            WHERE r.token_hash = %s AND r.used_at IS NULL
              AND r.expires_at > now()
              AND u.tenant_id = r.tenant_id
              AND lower(u.email) <> lower(r.old_email)"""
        + (" FOR UPDATE OF r" if for_update else ""),
        (REVERT_TTL.total_seconds(), _h(token))).fetchone()
    if row is not None:
        row["changed_at"] = _asked_at(admin_conn, row)
    return row


def _asked_at(admin_conn, row: dict):
    """When the change behind this link was first asked for; the mint
    itself where nothing was asked (a self-hosted change moves at once).

    The confirmation spends its request in the transaction that mints the
    link, so the two carry one timestamp. A resend, or a second request
    made over the first, ends the earlier row in the transaction that
    writes the later one (`email_change.request`), so those carry one too,
    and following them back finds the first request of an unbroken run. One
    withdrawn or expired earlier is not part of it."""
    asked = admin_conn.execute(
        """WITH RECURSIVE run AS (
               SELECT created_at FROM email_change_requests
                WHERE user_id = %(uid)s AND used_at = %(minted)s
                  AND lower(old_email) = lower(%(old)s)
               UNION
               SELECT p.created_at
                 FROM email_change_requests p JOIN run ON
                      p.used_at = run.created_at
                WHERE p.user_id = %(uid)s
                  AND lower(p.old_email) = lower(%(old)s)
                  AND p.expires_at > p.used_at)
           SELECT min(created_at) AS at FROM run""",
        {"uid": row["user_id"], "minted": row["changed_at"],
         "old": row["old_email"]}).fetchone()["at"]
    return min(asked, row["changed_at"]) if asked else row["changed_at"]


def spend(admin_conn, revert_id) -> bool:
    """Burn the token; False when a twin request already did."""
    return admin_conn.execute(
        "UPDATE email_change_reverts SET used_at=now() "
        "WHERE id=%s AND used_at IS NULL", (revert_id,)).rowcount == 1


def burn_later(admin_conn, revert_id) -> None:
    """After `revert_id` is spent: burn every unspent link for the same
    account minted at or after it. The earliest link wins — a later one
    went to an address the account only held after the change the owner
    is undoing, which is where a hijacker's second change sends it.
    Earlier links stand, so a hijacker spending their own later link
    first does not disarm the owner's."""
    admin_conn.execute(
        """UPDATE email_change_reverts l SET used_at=now()
             FROM email_change_reverts s
            WHERE s.id = %s AND l.user_id = s.user_id
              AND l.created_at >= s.created_at AND l.used_at IS NULL""",
        (revert_id,))


def burn_all(admin_conn, user_id) -> None:
    """Every unspent link for the account, for a road that hands the row
    to someone else (a reclaim that moves it into a fresh household)."""
    admin_conn.execute(
        "UPDATE email_change_reverts SET used_at=now() "
        "WHERE user_id=%s AND used_at IS NULL", (user_id,))


def mask(email: str) -> str:
    """An address as a notice may show it to whoever reads the OLD inbox:
    enough to recognise ("was that me?"), not enough to hand a stranger
    the new login name. The domain stays whole — it is usually what tells
    the owner the change was not theirs."""
    local, _, domain = (email or "").partition("@")
    if not domain:
        return "***"
    return f"{local[:1]}***@{domain}"
