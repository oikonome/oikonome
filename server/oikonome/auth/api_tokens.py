"""Script tokens: long-lived bearer credentials for programs, not
people. A token is 32 random bytes behind an ``oik_`` prefix, stored
sha256-hashed (high-entropy — no KDF needed), revocable, and restricted at
the auth layer to the doors its SCOPE names:

  * ``push`` — a host-side collector script: the import doors only. It
    can put rows in and can neither read the ledger nor change a setting.
  * ``read`` — a metrics scraper, a Home Assistant sensor, a local MCP
    server: the summary, metrics and query doors only. It can read a
    bounded picture of the books and cannot write anything.

The two never overlap, so a leaked token of either kind is worth exactly
its own half. Minted and revoked by the owner in Settings."""

import hashlib
import secrets

PREFIX = "oik_"
SCOPES = ("push", "read")


def carries_script_token(authorization) -> bool:
    """Whether an Authorization header value claims a script token: the
    scheme and the prefix, spelled exactly. The one reading of the header,
    shared by the token check and by the Origin check's exemption for the
    store-orders door, so a request the one lets through is always a
    request the other judges as a token and never by its cookie."""
    return (isinstance(authorization, str)
            and authorization.startswith("Bearer " + PREFIX))


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def mint(conn, tenant_id, user_id, name: str,
         scope: str = "push") -> tuple[str, dict]:
    """Create a token; returns (plaintext, row). The plaintext is shown
    exactly once — only the hash is stored."""
    if scope not in SCOPES:
        raise ValueError("scope must be push or read")
    token = PREFIX + secrets.token_hex(32)
    row = conn.execute(
        """INSERT INTO api_tokens (token_hash, tenant_id, created_by, name,
                                   scope)
           VALUES (%s, %s, %s, %s, %s)
           RETURNING id, name, created_at, scope""",
        (_h(token), tenant_id, user_id, (name or "script").strip()[:80],
         scope),
    ).fetchone()
    return token, row


def lookup(conn, token: str) -> dict | None:
    """token → {id, tenant_id, name, created_by, scope} or None. Stamps
    last_used_at (throttled) so Settings can show liveness."""
    if not token or not token.startswith(PREFIX):
        return None
    row = conn.execute(
        """SELECT id, tenant_id, name, created_by, scope FROM api_tokens
           WHERE token_hash = %s AND revoked_at IS NULL""",
        (_h(token),)).fetchone()
    if row is not None:
        # bookkeeping: a busy row is skipped (device_tokens.lookup)
        conn.execute(
            """UPDATE api_tokens SET last_used_at = now()
               WHERE id = (SELECT id FROM api_tokens
                            WHERE token_hash = %s AND (last_used_at IS NULL
                              OR last_used_at < now() - interval '60 seconds')
                              FOR NO KEY UPDATE SKIP LOCKED)""",
            (_h(token),))
    return row


def list_for_tenant(conn, tenant_id) -> list[dict]:
    return conn.execute(
        """SELECT id, name, created_at, last_used_at, revoked_at, scope
           FROM api_tokens WHERE tenant_id = %s
           ORDER BY created_at DESC""", (tenant_id,)).fetchall()


def revoke(conn, tenant_id, token_id) -> bool:
    row = conn.execute(
        """UPDATE api_tokens SET revoked_at = now()
           WHERE tenant_id = %s AND id = %s AND revoked_at IS NULL
           RETURNING id""", (tenant_id, token_id)).fetchone()
    return row is not None
