"""Coinbase connector: CDP ES256 JWT auth (path-only uri claim), pagination,
holdings partial-total guard, id/sign semantics, bank-flows-anchored P/L
consumption by reporting. Mocked HTTP — no live API."""

import base64
import datetime as dt
import json
import unittest
from unittest import mock

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from oikonome.engine import reporting
from oikonome.sync import base as sync_base
from oikonome.sync import coinbase

from .util import make_db

_KEY = ec.generate_private_key(ec.SECP256R1())
_PEM = _KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption()).decode()
KEY_NAME = "organizations/test-org/apiKeys/test-key"

W_BTC = {"id": "w-btc", "balance": {"amount": "0.5", "currency": "BTC"},
         "currency": {"type": "crypto", "code": "BTC"}}
W_USD = {"id": "w-usd", "balance": {"amount": "100.00", "currency": "USD"},
         "currency": {"type": "fiat", "code": "USD"}}
W_EMPTY = {"id": "w-eth", "balance": {"amount": "0", "currency": "ETH"},
           "currency": {"type": "crypto", "code": "ETH"}}

TXNS_BTC = [
    # buy: fiat in — counts toward cost basis
    {"id": "tx-buy", "type": "buy", "status": "completed",
     "created_at": "2024-01-05T12:00:00Z",
     "amount": {"amount": "0.5", "currency": "BTC"},
     "native_amount": {"amount": "500.00", "currency": "USD"}},
    # pro transfer: user's own money between venues — NEVER cost basis
    {"id": "tx-pro", "type": "pro_deposit", "status": "completed",
     "created_at": "2024-02-01T12:00:00Z",
     "amount": {"amount": "0.1", "currency": "BTC"},
     "native_amount": {"amount": "200.00", "currency": "USD"}},
    # sell: fiat out
    {"id": "tx-sell", "type": "sell", "status": "completed",
     "created_at": "2024-03-01T12:00:00Z",
     "amount": {"amount": "-0.1", "currency": "BTC"},
     "native_amount": {"amount": "-150.00", "currency": "USD"}},
]
TXNS_ETH = [
    {"id": "tx-pending", "type": "send", "status": "pending",
     "created_at": "2024-04-01T12:00:00Z",
     "amount": {"amount": "1.0", "currency": "ETH"},
     "native_amount": {"amount": "50.00", "currency": "USD"}},
]


def _transport(spot_status=200, seen=None, fail_accounts=False):
    """Fixture API: /v2/accounts paginates (page 1 → next_uri → page 2)."""
    def handler(request):
        if seen is not None:
            seen.append(request)
        p = request.url.path
        if fail_accounts and p == "/v2/accounts":
            return httpx.Response(401, text="Unauthorized")
        if p == "/v2/accounts":
            if "starting_after" in str(request.url.query):
                return httpx.Response(200, json={
                    "data": [W_USD, W_EMPTY], "pagination": {}})
            return httpx.Response(200, json={
                "data": [W_BTC],
                "pagination": {"next_uri": "/v2/accounts?limit=100&starting_after=w-btc"}})
        if p == "/v2/prices/BTC-USD/spot":
            if spot_status != 200:
                return httpx.Response(spot_status, text="no price")
            return httpx.Response(200, json={"data": {"amount": "40000.00"}})
        if p == "/v2/accounts/w-btc/transactions":
            return httpx.Response(200, json={"data": TXNS_BTC, "pagination": {}})
        if p == "/v2/accounts/w-usd/transactions":
            return httpx.Response(200, json={"data": [], "pagination": {}})
        if p == "/v2/accounts/w-eth/transactions":
            return httpx.Response(200, json={"data": TXNS_ETH, "pagination": {}})
        return httpx.Response(404, text=f"unmocked {p}")
    return httpx.MockTransport(handler)


class CoinbaseSyncTests(unittest.TestCase):
    def setUp(self):
        self.conn = make_db()
        self.iid = coinbase.link(self.conn, "main", KEY_NAME, _PEM)

    def tearDown(self):
        self.conn.close()

    def _sync(self, **kw):
        return coinbase.sync(self.conn, self.iid, transport=_transport(**kw))

    def test_link_stores_credentials_round_trip(self):
        self.assertEqual(self.iid, "coinbase-main")
        stored = sync_base.get_access_token(self.conn, self.iid)
        creds = json.loads(stored)
        self.assertEqual(creds["name"], KEY_NAME)
        self.assertIn("PRIVATE KEY", creds["privateKey"])
        row = self.conn.execute(
            "SELECT aggregator, institution_name FROM items WHERE id=%s",
            (self.iid,)).fetchone()
        self.assertEqual(row["aggregator"], "coinbase")
        self.assertEqual(row["institution_name"], "Coinbase")

    def test_jwt_es256_path_only_uri_claim(self):
        seen = []
        self._sync(seen=seen)
        # first request: GET /v2/accounts?limit=100 — the uri claim must be
        # method + host + PATH only, no query string (401 otherwise), and
        # the signature must verify against the key
        first = seen[0]
        self.assertIn("limit=100", str(first.url.query))
        tok = first.headers["Authorization"].split()[1]
        h, p, s = tok.split(".")
        pad = lambda x: x + "=" * (-len(x) % 4)      # noqa: E731
        payload = json.loads(base64.urlsafe_b64decode(pad(p)))
        self.assertEqual(payload["uri"], "GET api.coinbase.com/v2/accounts")
        self.assertEqual(payload["sub"], KEY_NAME)
        self.assertEqual(payload["iss"], "cdp")
        header = json.loads(base64.urlsafe_b64decode(pad(h)))
        self.assertEqual(header["alg"], "ES256")
        self.assertEqual(header["kid"], KEY_NAME)
        self.assertTrue(header["nonce"])
        sig = base64.urlsafe_b64decode(pad(s))
        self.assertEqual(len(sig), 64)               # raw r||s, not DER
        _KEY.public_key().verify(
            encode_dss_signature(int.from_bytes(sig[:32], "big"),
                                 int.from_bytes(sig[32:], "big")),
            f"{h}.{p}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_holdings_and_balance(self):
        res = self._sync()
        self.assertEqual(res["wallets"], 3)          # pagination followed
        # 0.5 BTC × 40000 + fiat wallet at its own USD; zero-qty ETH skipped
        self.assertEqual(res["holdings_usd"], 20100.0)
        rows = {r["currency"]: r for r in self.conn.execute(
            "SELECT currency, quantity, native_usd FROM crypto_holdings "
            "WHERE account_id='coinbase-main'").fetchall()}
        self.assertEqual(set(rows), {"BTC", "USD"})
        self.assertEqual(rows["BTC"]["native_usd"], 20000.0)
        self.assertEqual(rows["USD"]["native_usd"], 100.0)
        acct = self.conn.execute(
            "SELECT type, subtype, balance_current FROM accounts "
            "WHERE id='coinbase-main'").fetchone()
        self.assertEqual(acct["type"], "investment")
        self.assertEqual(acct["subtype"], "crypto")   # _coinbase_pl keys on this
        self.assertEqual(acct["balance_current"], 20100.0)

    def test_transaction_id_and_sign_semantics(self):
        res = self._sync()
        self.assertEqual(res["transactions"], 4)
        rows = {r["id"]: r for r in self.conn.execute(
            "SELECT id, date, amount, name, merchant_name, category_primary, "
            "category_detailed, pending FROM transactions "
            "WHERE id LIKE 'coinbase:%'").fetchall()}
        # stable id scheme: coinbase:<native transaction id>
        self.assertIn("coinbase:tx-buy", rows)
        buy = rows["coinbase:tx-buy"]
        # native_amount in the LEDGER's sign: value arriving in the wallet
        # is money in (spend-excluded by its TRANSFER_* category)
        self.assertEqual(buy["amount"], -500.0)
        self.assertEqual(buy["category_primary"], "TRANSFER_IN")
        self.assertEqual(buy["category_detailed"], "COINBASE_BUY")
        self.assertEqual(buy["name"], "Coinbase buy BTC")
        self.assertEqual(buy["merchant_name"], "Coinbase")
        self.assertEqual(buy["date"], dt.date(2024, 1, 5))
        self.assertEqual(rows["coinbase:tx-sell"]["amount"], 150.0)
        self.assertEqual(rows["coinbase:tx-sell"]["category_primary"], "TRANSFER_OUT")
        # zero-balance wallets still contribute history; pending flagged
        self.assertEqual(rows["coinbase:tx-pending"]["pending"], 1)

    def test_pl_is_bank_flows_anchored(self):
        """Buy/sell are fiat flows; a pro_deposit venue transfer is the
        holder's own money moving and is NOT cost basis — counted as one,
        it understates the return badly. reporting._coinbase_pl consumes
        the rows unchanged."""
        self._sync()
        pl = reporting._coinbase_pl(self.conn)
        self.assertEqual(len(pl), 1)
        row = pl[0]
        self.assertEqual(row["cash_in"], 500.0)      # buy only, NOT +200 pro
        self.assertEqual(row["cash_out"], 150.0)     # sell
        self.assertEqual(row["value"], 20100.0)
        self.assertEqual(row["pl"], 20100.0 + 150.0 - 500.0)

    def test_idempotent_resync(self):
        self._sync()
        self._sync()
        n = self.conn.execute(
            "SELECT COUNT(*) n FROM transactions WHERE id LIKE 'coinbase:%'"
        ).fetchone()["n"]
        self.assertEqual(n, 4)
        h = self.conn.execute(
            "SELECT COUNT(*) n FROM crypto_holdings "
            "WHERE account_id='coinbase-main'").fetchone()["n"]
        self.assertEqual(h, 2)
        self.assertEqual(self.conn.execute(
            "SELECT status FROM items WHERE id=%s",
            (self.iid,)).fetchone()["status"], "ok")

    def _balance(self):
        return self.conn.execute(
            "SELECT balance_current FROM accounts WHERE id='coinbase-main'"
        ).fetchone()["balance_current"]

    def _btc(self):
        return self.conn.execute(
            "SELECT quantity, native_usd FROM crypto_holdings WHERE "
            "account_id='coinbase-main' AND currency='BTC'").fetchone()

    def _rows(self):
        return self.conn.execute(
            "SELECT COUNT(*) n FROM transactions WHERE removed=0 "
            "AND id LIKE 'coinbase:%'").fetchone()["n"]

    def test_a_price_that_did_not_arrive_keeps_the_previous_holdings(self):
        """Partial-total guard: a price lookup that failed must not
        overwrite the balance with a partial sum — a whole holding would
        vanish from net worth. The transactions need no price and land."""
        self._sync()                                 # good pass first
        self.conn.execute("DELETE FROM transactions")
        with mock.patch.object(coinbase.time, "sleep"), \
                self.assertRaises(RuntimeError) as cm:
            self._sync(spot_status=503)
        self.assertIn("no spot price", str(cm.exception))
        # previous holdings + balance intact
        self.assertEqual(self._btc()["native_usd"], 20000.0)
        self.assertEqual(self._balance(), 20100.0)
        self.assertEqual(self._rows(), 4)
        # and the connection still says its last pull was not whole
        self.assertTrue(self.conn.execute(
            "SELECT status FROM items WHERE id=%s",
            (self.iid,)).fetchone()["status"].startswith("error:"))
        self.assertIn("BTC", self.conn.execute(
            "SELECT error FROM sync_log ORDER BY id DESC LIMIT 1"
        ).fetchone()["error"])

    def test_a_coin_coinbase_does_not_price_does_not_stop_the_sync(self):
        """A delisted token has no USD price today or tomorrow. It is kept
        without a value; everything else is counted."""
        for status in (400, 404):
            with self.subTest(status=status):
                res = self._sync(spot_status=status)
                self.assertEqual(res["unpriced"], ["BTC"])
                self.assertEqual(self._balance(), 100.0)   # the USD wallet
                self.assertEqual(dict(self._btc()),
                                 {"quantity": 0.5, "native_usd": None})
                self.assertEqual(self._rows(), 4)
                self.assertEqual(self.conn.execute(
                    "SELECT status FROM items WHERE id=%s",
                    (self.iid,)).fetchone()["status"], "ok")

    def test_a_coin_no_longer_priced_keeps_its_last_price(self):
        self._sync()
        for _ in range(2):
            res = self._sync(spot_status=404)
            self.assertEqual(res["unpriced"], ["BTC"])
            self.assertEqual(self._balance(), 20100.0)
            self.assertEqual(self._btc()["native_usd"], 20000.0)

    def test_api_error_marks_item_and_logs(self):
        with self.assertRaises(RuntimeError):
            self._sync(fail_accounts=True)
        self.assertTrue(self.conn.execute(
            "SELECT status FROM items WHERE id=%s",
            (self.iid,)).fetchone()["status"].startswith("error:"))
        err = self.conn.execute(
            "SELECT error FROM sync_log ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIn("401", err["error"])

    def test_rollback_removes_everything(self):
        self._sync()
        n = coinbase.rollback(self.conn, "main")
        self.assertEqual(n, 4)
        for table, col, val in (("transactions", "account_id", "coinbase-main"),
                                ("crypto_holdings", "account_id", "coinbase-main"),
                                ("accounts", "id", "coinbase-main"),
                                ("items", "id", "coinbase-main")):
            self.assertEqual(self.conn.execute(
                f"SELECT COUNT(*) n FROM {table} WHERE {col}=%s",
                (val,)).fetchone()["n"], 0, table)

    def test_migrated_account_row_preserved(self):
        """An existing account row keeps its display_name/classification:
        _ensure_account is ON CONFLICT DO NOTHING."""
        self.conn.execute(
            """INSERT INTO accounts (id, item_id, name, display_name, type, subtype)
               VALUES ('coinbase-main', 'coinbase-main',
                       'Coinbase (main)', 'My Coinbase', 'investment', 'crypto')""")
        self._sync()
        row = self.conn.execute(
            "SELECT display_name, balance_current FROM accounts "
            "WHERE id='coinbase-main'").fetchone()
        self.assertEqual(row["display_name"], "My Coinbase")
        self.assertEqual(row["balance_current"], 20100.0)  # balance still updates



def _wallet(wid, code, amount, kind="crypto"):
    return {"id": wid, "balance": {"amount": amount, "currency": code},
            "currency": {"type": kind, "code": code}}


def _record(rid, status="completed"):
    return {"id": rid, "type": "fiat_deposit", "status": status,
            "created_at": "2024-01-05T12:00:00Z",
            "amount": {"amount": "20.00", "currency": "USD"},
            "native_amount": {"amount": "20.00", "currency": "USD"}}


class CoinbaseAnswersTests(unittest.TestCase):
    """What a pull does with each kind of answer the exchange can give."""

    def setUp(self):
        self.conn = make_db()
        self.addCleanup(self.conn.close)
        self.iid = coinbase.link(self.conn, "main", KEY_NAME, _PEM)
        self.accounts = {"data": [_wallet("w1", "USD", "100.00", "fiat")]}
        self.txns = {"data": [_record("t1"), _record("t2")]}
        self.prices = {}
        self.asked = []

    def _handler(self, request):
        p = request.url.path
        self.asked.append(p)
        if p == "/v2/accounts":
            return httpx.Response(200, json=self.accounts)
        if p.endswith("/transactions"):
            return httpx.Response(200, json=self.txns)
        price = self.prices.get(p.split("/")[3])
        if isinstance(price, int):
            return httpx.Response(price, text="no price")
        return httpx.Response(200, json={"data": {"amount": price}})

    def _sync(self):
        return coinbase.sync(self.conn, self.iid,
                             transport=httpx.MockTransport(self._handler))

    def _stored(self):
        return (self.conn.execute(
                    "SELECT balance_current b FROM accounts WHERE id=%s",
                    (self.iid,)).fetchone()["b"],
                {r["currency"]: r["native_usd"] for r in self.conn.execute(
                    "SELECT currency, native_usd FROM crypto_holdings"
                    ).fetchall()},
                {r["id"]: r["pending"] for r in self.conn.execute(
                    "SELECT id, pending FROM transactions WHERE removed=0"
                    " AND id LIKE 'coinbase:%'").fetchall()})

    def test_cash_in_another_currency_is_converted(self):
        self.accounts["data"].append(_wallet("w2", "EUR", "200.00", "fiat"))
        self.prices["EUR-USD"] = "1.25"
        self._sync()
        self.assertEqual(self._stored()[:2],
                         (350.0, {"USD": 100.0, "EUR": 250.0}))

    def test_cash_with_no_rate_has_no_value_rather_than_a_dollar_each(self):
        # as an earlier pull stored it: one dollar a unit
        self._sync()
        self.conn.execute(
            "INSERT INTO crypto_holdings (account_id, currency, quantity,"
            " native_usd, as_of) VALUES (%s,'JPY',9000,9000,now())",
            (self.iid,))
        self.accounts["data"].append(_wallet("w2", "JPY", "9000", "fiat"))
        self.prices["JPY-USD"] = 404
        self._sync()
        self.assertEqual(self._stored()[:2],
                         (100.0, {"USD": 100.0, "JPY": None}))

    def test_an_identical_pull_rewrites_no_row(self):
        def versions():
            return {r["id"]: r["v"] for r in self.conn.execute(
                "SELECT id, xmin::text AS v FROM transactions"
                " WHERE id LIKE 'coinbase:%'").fetchall()}
        self._sync()
        first = versions()
        self.assertEqual(len(first), 2)
        self._sync()
        self.assertEqual(versions(), first)
        self.txns["data"][0]["amount"]["amount"] = "21.00"
        self._sync()
        now = versions()
        self.assertNotEqual(now["coinbase:t1"], first["coinbase:t1"])
        self.assertEqual(now["coinbase:t2"], first["coinbase:t2"])

    def test_a_price_outage_is_waited_out_once_not_once_per_coin(self):
        self.accounts["data"] += [
            _wallet(f"c{i}", f"C{i}", "1") for i in range(30)]
        self.prices.update({f"C{i}-USD": 503 for i in range(30)})
        with mock.patch.object(coinbase.time, "sleep") as sleep, \
                self.assertRaises(RuntimeError):
            self._sync()
        self.assertLessEqual(
            sum(c.args[0] for c in sleep.call_args_list), 10)
        self.assertEqual(
            len({p for p in self.asked if "/prices/" in p}), 1)
        self.assertEqual(len(self._stored()[2]), 2)  # the ledger landed

    def test_profit_holds_through_a_price_outage(self):
        """New money and the value it bought are stored together: a buy, or
        a coin bought for the first time, is no loss while no price comes."""
        def buy(rid, code, coins, usd, day):
            return dict(_record(rid), type="buy",
                        created_at=f"2024-02-{day}T12:00:00Z",
                        amount={"amount": coins, "currency": code},
                        native_amount={"amount": usd, "currency": "USD"})
        self.txns = {"data": []}
        self.accounts = {"data": [_wallet("w1", "BTC", "0.5")]}
        self.prices["BTC-USD"] = "3000.00"
        self.txns["data"] = [buy("b1", "BTC", "0.5", "1000.00", "01")]
        self._sync()
        self.assertEqual(reporting._coinbase_pl(self.conn)[0]["pl"], 500.0)
        for prices in ({"BTC-USD": 503, "NEW-USD": "10.00"},
                       {"BTC-USD": "3000.00", "NEW-USD": 503}):
            with self.subTest(prices=prices):
                self.prices = prices
                self.accounts = {"data": [_wallet("w1", "BTC", "0.7"),
                                          _wallet("w2", "NEW", "20")]}
                self.txns["data"] = [
                    buy("b1", "BTC", "0.5", "1000.00", "01"),
                    buy("b2", "BTC", "0.2", "600.00", "02"),
                    buy("b3", "NEW", "20", "200.00", "03")]
                with mock.patch.object(coinbase.time, "sleep"), \
                        self.assertRaisesRegex(RuntimeError, "no spot price"):
                    self._sync()
                pl = reporting._coinbase_pl(self.conn)[0]
                self.assertEqual(pl["cash_in"], 1800.0)
                self.assertAlmostEqual(pl["pl"], 500.0, places=2)

    def test_dust_left_by_a_sale_prices_no_later_buy(self):
        """What is left is worth less than a cent as stored, which says
        nothing about the coin's price; the buy's own record does."""
        def trade(rid, coins, usd, day):
            return dict(_record(rid), type="trade",
                        created_at=f"2024-02-{day}T12:00:00Z",
                        amount={"amount": coins, "currency": "BTC"},
                        native_amount={"amount": usd, "currency": "USD"})
        for dust in ("0.00000004", "0.00000070"):
            with self.subTest(dust=dust):
                self.prices = {"BTC-USD": "50000.00"}
                self.accounts = {"data": [_wallet("w1", "BTC", dust)]}
                self.txns = {"data": [trade("b1", "0.02", "1000.00", "01"),
                                      trade("s1", "-0.02", "-1000.00", "02")]}
                self._sync()
                self.prices = {"BTC-USD": 503}
                self.accounts = {"data": [_wallet("w1", "BTC", "0.04")]}
                self.txns["data"] += [
                    trade("b2", "0.04", "2000.00", "05"),
                    # a newer one too small to say
                    trade("r1", "0.00000010", "0.01", "06")]
                with mock.patch.object(coinbase.time, "sleep"), \
                        self.assertRaisesRegex(RuntimeError, "no spot price"):
                    self._sync()
                self.assertEqual(self.conn.execute(
                    "SELECT native_usd FROM crypto_holdings"
                    " WHERE currency = 'BTC'").fetchone()["native_usd"], 2000.0)

    def test_a_coin_with_no_price_anywhere_keeps_the_previous_holdings(self):
        self._sync()
        before = self._stored()
        self.accounts["data"].append(_wallet("w2", "NEW", "20"))
        self.prices["NEW-USD"] = 503
        with mock.patch.object(coinbase.time, "sleep"), \
                self.assertRaises(RuntimeError):
            self._sync()
        self.assertEqual(self._stored(), before)

    def test_the_waits_of_one_pull_are_bounded(self):
        client = coinbase.CoinbaseClient(KEY_NAME, _PEM, httpx.MockTransport(
            lambda request: httpx.Response(429, text="slow down")))
        with mock.patch.object(coinbase.time, "sleep") as sleep:
            for _ in range(30):
                with self.assertRaises(RuntimeError):
                    client.get("/v2/accounts")
        self.assertLessEqual(sum(c.args[0] for c in sleep.call_args_list),
                             coinbase.RETRY_WAIT_SECONDS)

    def test_an_answer_that_lists_no_wallets_takes_nothing_away(self):
        self._sync()
        before = self._stored()
        self.assertEqual(len(before[2]), 2)
        for answer in ({"data": []}, {}, {"data": None}):
            with self.subTest(answer=answer):
                self.accounts = answer
                with self.assertRaises(RuntimeError):
                    self._sync()
                self.assertEqual(self._stored(), before)
                self.assertTrue(self.conn.execute(
                    "SELECT status FROM items WHERE id=%s", (self.iid,)
                    ).fetchone()["status"].startswith("error:"))

    def test_a_ledger_answer_with_no_list_retires_nothing(self):
        self._sync()
        before = self._stored()
        self.txns = {}
        with self.assertRaises(RuntimeError):
            self._sync()
        self.assertEqual(self._stored(), before)

    def test_a_new_link_with_no_wallets_yet_is_no_error(self):
        self.accounts = {"data": []}
        self.assertEqual(self._sync()["wallets"], 0)

    def test_a_record_that_turns_void_stops_being_pending(self):
        self.txns = {"data": [_record("t1"), _record("t2", "pending")]}
        self._sync()
        self.assertEqual(self._stored()[2],
                         {"coinbase:t1": 0, "coinbase:t2": 1})
        for status in ("failed", "canceled", "expired"):
            with self.subTest(status=status):
                self.txns = {"data": [_record("t1"), _record("t2", status),
                                      _record("t3", status)]}
                self._sync()
                self.assertEqual(self._stored()[2], {"coinbase:t1": 0})
        # and one that went through after all is back
        self.txns = {"data": [_record("t1"), _record("t2")]}
        self._sync()
        self.assertEqual(self._stored()[2],
                         {"coinbase:t1": 0, "coinbase:t2": 0})


if __name__ == "__main__":
    unittest.main()
