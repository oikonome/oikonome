"""Coinbase connector — full wallet + transaction history for a linked
Coinbase account, via the Coinbase App API (/v2) using CDP ES256 API keys.

Read-only. Every Coinbase account is stored budget-excluded like any other
brokerage: type='investment', subtype='crypto', and every transaction is
mapped to TRANSFER_IN/OUT so it never touches spend math. Net worth comes
from the crypto_holdings table (positions × spot price), NOT from summing
transaction amounts. A row's amount is its native_amount in the LEDGER's
sign (positive = money out of the account — Coinbase's own sign is the
wallet's, + for value arriving, so it is negated: coinbase_push.
ledger_amount); the rows are spend-excluded by category, and
reporting._coinbase_pl reads `raw`, not the amount column. P/L stays anchored to FIAT flows in raw (buy/sell/
fiat_deposit/fiat_withdrawal) — pro_/exchange_ transfers are the user's own
money moving between venues, never new cost basis; counting them as basis
understates the return by an order of magnitude (see
reporting._coinbase_pl).

Ids are stable across re-syncs (and across a restore), so a re-sync
UPSERTS instead of duplicating:
  item/account  coinbase-<label>
  transactions  coinbase:<coinbase txn uuid>

Credentials: the raw CDP key file Coinbase hands out —
{"name": "organizations/.../apiKeys/...", "privateKey": PEM} — stored as
the item's access_token, encrypted at rest via db/crypto exactly like
Plaid tokens (see `link`).

Gotchas baked in:
  * The JWT `uri` claim must be METHOD + HOST + PATH only, NO query string,
    even though the request itself carries ?limit=/?starting_after=.
    Signing the query string yields 401.
  * Signature algorithm must be ES256 (ECDSA); Ed25519 keys are rejected
    by /v2.
  * /v2/accounts does not return native_balance, so holdings are valued
    via /v2/prices/<code>-USD/spot.
  * A spot-price lookup that FAILED (an outage, a rate limit) never values
    a coin at $0: that partial total would land straight in net worth. The
    coins not priced keep their last price, on what is held now: the new
    transactions are stored by the same pull, and profit is the value
    against them, so an old value beside a new deposit would read as a loss
    of the whole deposit. The pull is still an error. A coin with no price
    to fall back on stops the WHOLE holdings write.
  * A coin Coinbase answers it has no USD price for (a delisted token) will
    have none on the next pull either. It keeps its last price, or is held
    with no value when it never had one, and stops nothing.

Testable: pass `transport=` (httpx.MockTransport) — no live HTTP in tests.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import math
import secrets
import time
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from ..engine.compat import as_date, jsonb
from .coinbase_push import is_void, ledger_amount, transfer_label
from .base import (MAX_DESCRIPTOR, MERCHANT_NAME_ASSIGNMENTS,
                   get_access_token, log_sync, set_when_changed, upsert_item)

log = logging.getLogger(__name__)

HOST = "api.coinbase.com"
INSTITUTION = "Coinbase"
AGGREGATOR = "coinbase"

# How long one pull may spend waiting between retries, over all its requests.
# The household's sync lock is held meanwhile, and an outage answers every
# request of the pull the same way.
RETRY_WAIT_SECONDS = 90
# A price is asked for again fewer times than a page is: without it the
# holdings keep their last value and the next pull asks again.
SPOT_TRIES = 3


def item_id(label: str) -> str:
    return f"coinbase-{label}"


def account_id(label: str) -> str:
    return f"coinbase-{label}"


# -- auth / client --------------------------------------------------------


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _jwt_es256(key, key_name: str, path_only: str) -> str:
    """CDP App API JWT, signed ES256 (raw r||s signature per RFC 7518).
    Hand-rolled on `cryptography` (already a dependency) rather than adding
    a JWT library for one signature shape."""
    now = int(time.time())
    header = {"typ": "JWT", "alg": "ES256", "kid": key_name,
              "nonce": secrets.token_hex(16)}
    payload = {"sub": key_name, "iss": "cdp", "nbf": now, "exp": now + 120,
               "uri": f"GET {HOST}{path_only}"}
    signing_input = (
        _b64u(json.dumps(header, separators=(",", ":")).encode()) + "." +
        _b64u(json.dumps(payload, separators=(",", ":")).encode()))
    der = key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    size = (key.curve.key_size + 7) // 8
    return signing_input + "." + _b64u(r.to_bytes(size, "big") +
                                       s.to_bytes(size, "big"))


class NotFound(RuntimeError):
    """Coinbase answered that there is no such thing (400 or 404), which
    asking again will not change."""


class LoginRequired(RuntimeError):
    """Coinbase refused the key (deleted, or its access taken away). The
    class name is the status the item is stored under, one
    jobs/link_alert tells the owner about."""


class CoinbaseClient:
    """Signs a fresh short-lived ES256 JWT per request (CDP App API auth)."""

    def __init__(self, key_name: str, priv_pem: str, transport=None):
        self.key_name = key_name
        self._key = serialization.load_pem_private_key(
            priv_pem.encode(), password=None)
        self._http = httpx.Client(transport=transport, timeout=30)
        self.no_price: set[str] = set()     # coins with no USD price at all
        self._waited = 0

    def get(self, full_path: str, tries: int = 6) -> dict:
        path_only = urlparse(full_path).path  # uri claim: path only, never query
        last = ""
        for i in range(tries):
            tok = _jwt_es256(self._key, self.key_name, path_only)
            r = self._http.get(
                f"https://{HOST}{full_path}",
                headers={"Authorization": f"Bearer {tok}",
                         "Accept": "application/json"})
            if r.status_code == 200:
                return r.json()
            last = f"{r.status_code} {r.text[:200]}"
            wait = min(2 ** i, 20)
            if r.status_code in (429, 500, 502, 503, 504) \
                    and i < tries - 1 \
                    and self._waited + wait <= RETRY_WAIT_SECONDS:
                self._waited += wait
                time.sleep(wait)
                continue
            if r.status_code in (401, 403):
                raise LoginRequired(f"Coinbase {full_path}: {last}")
            if r.status_code in (400, 404):
                raise NotFound(f"Coinbase {full_path}: {last}")
            raise RuntimeError(f"Coinbase {full_path}: {last}")
        raise RuntimeError(f"Coinbase retries exhausted {full_path}: {last}")

    def paginate(self, path: str):
        """Yield every item across next_uri pages. An answer with no list
        in it raises: read as an empty one, it would say the account holds
        nothing."""
        while path:
            body = self.get(path)
            if not isinstance(body, dict) \
                    or not isinstance(body.get("data"), list):
                raise RuntimeError(f"Coinbase {path}: an answer with no data")
            yield from body["data"]
            nxt = (body.get("pagination") or {}).get("next_uri")
            path = nxt or None

    def spot(self, code: str, cache: dict) -> float | None:
        if code in cache:
            return cache[code]
        try:
            v = float(self.get(f"/v2/prices/{code}-USD/spot",
                               SPOT_TRIES)["data"]["amount"])
            # "NaN"/"Infinity" parse as floats and would poison every sum
            # they touch; a negative price is no price either. A literal
            # 0 is a real answer (a delisted asset) and stays one — turning
            # it into "missing" would stall the whole account's sync.
            if not math.isfinite(v) or v < 0:
                v = None
        except NotFound:
            self.no_price.add(code)
            v = None
        except Exception:                        # noqa: BLE001 — None = unpriced
            v = None
        cache[code] = v
        return v


# -- linking ---------------------------------------------------------------


def key_problem(private_key_pem: str) -> str | None:
    """Why a pasted private key could never sign a request, or None. Read
    here, with no request made: the wrong kind of key, or part of one."""
    try:
        key = serialization.load_pem_private_key(
            private_key_pem.encode(), password=None)
    except Exception:                            # noqa: BLE001 — unreadable
        return ("private_key could not be read; paste the whole privateKey "
                "value from the key file Coinbase gives you")
    if not isinstance(key, ec.EllipticCurvePrivateKey) \
            or not isinstance(key.curve, ec.SECP256R1):
        return ("private_key is not an ECDSA (ES256) key; create the "
                "Coinbase API key with that signature algorithm")
    return None


def link(conn, label: str, key_name: str, private_key_pem: str) -> str:
    """Store the CDP key encrypted (items.access_token via db/crypto, the
    same envelope as Plaid tokens) on item coinbase-<label>. Returns the
    item id. Re-linking the same label rotates the stored key in place.

    A label with a comma is refused (ValueError): it becomes the account id,
    which the accounts table refuses, so the link would succeed and every
    sync after it fail."""
    if "," in label:
        raise ValueError("label may not contain a comma")
    iid = item_id(label)
    upsert_item(conn, iid, AGGREGATOR, INSTITUTION,
                json.dumps({"name": key_name, "privateKey": private_key_pem}),
                raw={"label": label})
    return iid


def _stored_account_id(conn, label: str) -> str:
    """The id this label's account is stored under. A label linked before
    commas were refused still names its item with the comma (items.id
    carries no such rule), but the account was renamed by the database
    migration, and inserting the comma form would be refused by the
    accounts table on every pull."""
    from .adopt import stored_account_id
    return stored_account_id(conn, account_id(label))


def _ensure_account(conn, label: str) -> str:
    """ON CONFLICT DO NOTHING so a re-link keeps the existing account row
    (display_name, user classification) exactly as it is."""
    aid = _stored_account_id(conn, label)
    conn.execute(
        """INSERT INTO accounts (id, item_id, name, type, subtype, currency)
           VALUES (%s,%s,%s,'investment','crypto','USD')
           ON CONFLICT (tenant_id, id) DO NOTHING""",
        (aid, item_id(label), f"Coinbase ({label})"))
    return aid


# -- sync -------------------------------------------------------------------


def sync(conn, item_id_: str, *, transport=None, tries: int = 6) -> dict:
    """Full pull for one linked Coinbase account: wallets → crypto_holdings
    (all-or-nothing, see docstring) + balance, transactions across ALL
    wallets (zero-balance wallets still hold history) → idempotent upserts.
    A price that did not arrive raises, after everything is stored."""
    label = item_id_.removeprefix("coinbase-")
    stored = get_access_token(conn, item_id_)
    if not stored:
        raise RuntimeError(f"no Coinbase credentials stored for {item_id_}")
    creds = json.loads(stored)
    client = CoinbaseClient(creds["name"], creds["privateKey"],
                            transport=transport)
    aid = _ensure_account(conn, label)
    spot_cache: dict[str, float | None] = {}

    def _failed(e: Exception, added: int = 0) -> None:
        log_sync(conn, item_id_, added, error=f"{type(e).__name__}: {e}")
        # never over a disconnect that landed mid-pull, nor a restored
        # shell (see the worker's error write)
        conn.execute("UPDATE items SET status=%s WHERE id=%s "
                     "AND COALESCE(status,'') NOT IN ('archived', 'restored')",
                     (f"error:{type(e).__name__}", item_id_))

    try:
        wallets = list(client.paginate("/v2/accounts?limit=100"))
        if not wallets and _holds_anything(conn, aid):
            # taken at its word this would zero the balance and retire the
            # whole ledger; an emptied account still lists its wallets
            raise RuntimeError("Coinbase listed no wallets; keeping what "
                               "is stored")

        # holdings (refresh from scratch each run) + total USD. Compute
        # FIRST, write only if complete (the partial-total guard).
        total_usd = 0.0
        priced_rows: list[tuple] = []
        missing_price: list[str] = []        # no price of any kind
        failed: str | None = None            # the coin whose lookup failed
        late: list[tuple[str, float, bool]] = []
        for w in wallets:
            code = w["balance"]["currency"]
            qty = float(w["balance"]["amount"])
            if qty == 0:
                continue
            is_crypto = (w.get("currency") or {}).get("type") == "crypto"
            # only a dollar is worth a dollar: other cash has a price too
            # once one lookup failed the rest are not asked: each would wait
            # out the same outage
            px = (1.0 if code == "USD" else spot_cache.get(code) if failed
                  else client.spot(code, spot_cache))
            if px is None and code in client.no_price:
                # cash was once stored at one dollar a unit, whatever its
                # currency, so its last price is no price
                px = _last_price(conn, aid, code) if is_crypto else None
                if px is None:
                    priced_rows.append((aid, code, qty, None))
                    continue
            if px is None:
                failed = failed or code
                late.append((code, qty, is_crypto))
                continue
            usd = qty * px
            total_usd += usd
            priced_rows.append((aid, code, qty, round(usd, 2)))
        # a record Coinbase failed or canceled moved no money: it is not
        # stored, and one stored while it was pending is retired below, as
        # a row the pull no longer carries
        txns = [t for w in wallets for t in client.paginate(
            f"/v2/accounts/{w['id']}/transactions?limit=100")
            if not is_void(t)]
        for code, qty, is_crypto in late:
            px = (_last_price(conn, aid, code, least=ROUNDED_USD)
                  if is_crypto else None)
            if px is None:
                px = _recorded_price(txns, code)
            if px is None and is_crypto:
                px = _last_price(conn, aid, code)
            if px is None:
                missing_price.append(code)
                continue
            total_usd += qty * px
            priced_rows.append((aid, code, qty, round(qty * px, 2)))
        # attach raw wallet objects for the holdings rows (kept out of the
        # priced tuple above so the guard math stays readable). Every
        # non-empty wallet of a currency is kept, not the last one seen.
        raw_by_code: dict[str, list] = {}
        for w in wallets:
            if float(w["balance"]["amount"]) != 0:
                raw_by_code.setdefault(w["balance"]["currency"], []).append(w)
        # Holdings are one row per (account, currency), but one currency can
        # sit in several wallets (a wallet and a vault). Written one by one,
        # the second would overwrite the first under that key, leaving the
        # holdings short of the balance just summed from both, and P/L and
        # the net-worth history short with them. So a currency's wallets
        # are added together first.
        by_code: dict[str, list] = {}
        for haid, code, qty, usd in priced_rows:
            agg = by_code.setdefault(code, [haid, code, 0.0, None])
            agg[2] += qty
            if usd is not None:
                agg[3] = (agg[3] or 0.0) + usd
        priced_rows = [(haid, code, qty,
                        None if usd is None else round(usd, 2))
                       for haid, code, qty, usd in by_code.values()]
    except Exception as e:                       # noqa: BLE001
        _failed(e)
        raise

    now = dt.datetime.now(dt.timezone.utc)
    with conn.transaction():
        # the stale sweep below retires rows: the pairing lock first, before
        # any row is written (see reanchor.hold_pairing_lock)
        from .reanchor import hold_pairing_lock
        hold_pairing_lock(conn)
        if not missing_price:
            conn.execute("DELETE FROM crypto_holdings WHERE account_id=%s", (aid,))
            for haid, code, qty, usd in priced_rows:
                conn.execute(
                    """INSERT INTO crypto_holdings
                           (account_id, currency, quantity, native_usd, as_of, raw)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (tenant_id, account_id, currency) DO UPDATE SET
                           quantity=EXCLUDED.quantity,
                           native_usd=EXCLUDED.native_usd,
                           as_of=EXCLUDED.as_of, raw=EXCLUDED.raw""",
                    (haid, code, qty, usd, now, jsonb(_holding_raw(
                        raw_by_code.get(code) or []))))
            conn.execute(
                "UPDATE accounts SET balance_current=%s, updated_at=%s WHERE id=%s",
                (round(total_usd, 2), now, aid))
        n_txn = 0
        for t in txns:
            _upsert_txn(conn, aid, t)
            n_txn += 1
        # this pull is COMPLETE by construction — every wallet,
        # every page, or the except above re-raised before any write. So a
        # coinbase: row this account still shows live that the pull no
        # longer carries was restated away at the source: soft-retire it,
        # mirroring the push door's full_replace semantics. removed=1 is
        # reversible — a returning id hits _upsert_txn's ON CONFLICT,
        # which sets removed=0. A partial/failed pull never reaches here,
        # so it can never retire anything.
        pulled = {f"coinbase:{t['id']}" for t in txns}
        stale = [r["id"] for r in conn.execute(
            "SELECT id FROM transactions WHERE account_id=%s"
            " AND id LIKE 'coinbase:%%' AND removed=0", (aid,)).fetchall()
            if r["id"] not in pulled]
        if stale:
            conn.execute(
                "UPDATE transactions SET removed=1 WHERE id = ANY(%s)",
                (stale,))

    if failed:
        e = RuntimeError(
            f"coinbase {label}: no spot price for {failed} — " + (
                f"keeping previous holdings/balance: {missing_price} has no "
                f"earlier price either" if missing_price else
                "valued at the last price known"))
        _failed(e, n_txn)
        raise e
    unpriced = sorted(client.no_price)
    if unpriced:
        log.warning("coinbase %s: no USD price at Coinbase for %s", label,
                    unpriced)
    log_sync(conn, item_id_, n_txn)
    # the owner may have disconnected this key while the pull ran; 'ok'
    # here would put it back into every hourly sweep
    conn.execute("UPDATE items SET status='ok' WHERE id=%s "
                 "AND COALESCE(status,'') != 'archived'", (item_id_,))
    return {"label": label, "wallets": len(wallets),
            "holdings_usd": round(total_usd, 2), "transactions": n_txn,
            "stale_removed": len(stale), "unpriced": unpriced}


def _holds_anything(conn, aid: str) -> bool:
    """Whether earlier pulls stored a holding or a live row here."""
    return bool(conn.execute(
        "SELECT EXISTS (SELECT 1 FROM crypto_holdings WHERE account_id=%s)"
        " OR EXISTS (SELECT 1 FROM transactions WHERE account_id=%s"
        " AND id LIKE 'coinbase:%%' AND removed=0) AS y",
        (aid, aid)).fetchone()["y"])


# A stored value is rounded to the cent. Under a dollar that rounding is the
# price: a few coins' dust left by a sale, worth $0.00 as stored, would value
# the next buy at nothing.
ROUNDED_USD = 1.0


def _last_price(conn, aid: str, code: str, least: float = 0.0
                ) -> float | None:
    """The USD price per coin the last holdings write stored, or None, as
    for a holding then worth less than `least` dollars."""
    r = conn.execute(
        "SELECT native_usd / NULLIF(quantity, 0) AS px FROM crypto_holdings "
        "WHERE account_id=%s AND currency=%s AND native_usd >= %s",
        (aid, code, least)).fetchone()
    return r["px"] if r else None


def _recorded_price(txns: list, code: str) -> float | None:
    """The dollars per coin of the newest transaction in `code`, by the
    record's own two amounts, or None. One too small to say
    (ROUNDED_USD) only where no other does."""
    for t in sorted(txns, key=lambda t: (
            abs(ledger_amount(t) or 0) >= ROUNDED_USD,
            str(t.get("created_at") or "")), reverse=True):
        coin, usd = t.get("amount") or {}, ledger_amount(t)
        if coin.get("currency") != code or not usd:
            continue
        try:
            px = abs(usd / float(coin.get("amount")))
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if math.isfinite(px):
            return px
    return None


def _holding_raw(wallets: list) -> dict:
    """The source record of one currency's holding: the wallet itself, or
    every wallet when the currency sits in more than one."""
    if len(wallets) == 1:
        return wallets[0]
    return {"wallets": wallets} if wallets else {}


# Every pull carries the whole history, so a row that would come out as it is
# stays as it is (base.set_when_changed). category_override is not here: it
# is never synced.
_TXN_SET = set_when_changed("transactions", (
    *((c, f"EXCLUDED.{c}") for c in (
        "date", "amount", "name", "category_primary", "category_source",
        "category_detailed", "pending", "raw")),
    *MERCHANT_NAME_ASSIGNMENTS,
    # a re-pulled row comes back unless it was retired by a decision (see
    # upsert_transactions in sync/base.py)
    ("removed", "CASE WHEN transactions.retired_at IS NOT NULL"
     " THEN 1 ELSE 0 END"),
))


def _upsert_txn(conn, aid: str, t: dict) -> None:
    # the ledger's sign, not the wallet's (coinbase_push.ledger_amount):
    # value arriving in the account is money in, a negative amount
    amount = ledger_amount(t) or 0.0
    code = (t.get("amount") or {}).get("currency")
    ttype = (t.get("type") or "unknown")
    # Both TRANSFER_IN/OUT are spend-excluded; sign only drives which label.
    cat = transfer_label(amount)
    date = as_date((t.get("created_at") or "")[:10] or None)
    pending = 0 if t.get("status") == "completed" else 1
    # cut as the shared upsert cuts every other door's name: this door
    # writes its rows itself, from fields the exchange sent
    name = (f"Coinbase {ttype}" + (f" {code}" if code else ""))[
        :MAX_DESCRIPTOR]
    conn.execute(
        """INSERT INTO transactions
               (id, account_id, date, amount, name, merchant_name,
                category_primary, category_detailed, pending, removed, raw,
                category_source)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,'flow')
           ON CONFLICT (tenant_id, id) DO UPDATE """ + _TXN_SET,
        (f"coinbase:{t['id']}", aid, date, amount, name, "Coinbase",
         cat, f"COINBASE_{ttype.upper()}"[:MAX_DESCRIPTOR], pending,
         jsonb(t)))


def rollback(conn, label: str) -> int:
    """Remove all data for one linked Coinbase account (unlink)."""
    aid = _stored_account_id(conn, label)
    with conn.transaction():
        # a pair on a row about to go is unlinked first, so its
        # counterpart lets go of the transfer category the link gave it
        from ..web.data import detach_pairs
        from .base import (release_fronted_movements,
                           release_matched_receipts)
        from .reanchor import hold_pairing_lock
        hold_pairing_lock(conn)
        # the rows first, then any business (see lock_account_rows)
        from .base import lock_account_rows
        doomed = lock_account_rows(conn, aid)
        # an archived business's rows are retention records only its
        # delete-forever may remove (batches._archived_business_rows)
        from .batches import _archived_business_rows
        archived = _archived_business_rows(conn, doomed)
        doomed = [d for d in doomed if d not in archived]
        detach_pairs(conn, doomed)
        # a receipt paired with one of these rows goes back to waiting
        # rather than down with it
        release_matched_receipts(conn, doomed)
        release_fronted_movements(conn, doomed, "an unlinked wallet")
        n = conn.execute(
            "DELETE FROM transactions WHERE account_id=%s"
            " AND NOT id = ANY(%s)", (aid, list(archived))).rowcount
        conn.execute("DELETE FROM crypto_holdings WHERE account_id=%s", (aid,))
        if archived:
            # the account (and its connection) stays to hold the kept rows;
            # its balance does not — nothing will refresh it, so it is
            # filed as closed and leaves net worth (as base's purge does)
            conn.execute("UPDATE accounts SET balance_current = NULL,"
                         " balance_available = NULL WHERE id = %s", (aid,))
            from .base import _purge_kept_note
            log_sync(conn, "coinbase-unlink", 0, error=f"account {aid}: "
                     + _purge_kept_note(0, len(archived)))
        else:
            conn.execute("DELETE FROM accounts WHERE id=%s", (aid,))
            conn.execute("DELETE FROM items WHERE id=%s", (item_id(label),))
        # the connection's entity scope was stamped at checkout
        from ..db import tenancy
        tenancy.set_entity_scope(conn)
    return n
