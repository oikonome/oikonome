"""An invented household for the payee-answer tests.

"Shop checking" pays two payees. The bank prints one of them,
"Northwind Mailer", under the other's name: the settled line reads
FABRIKAM MARKETPLACE and the feed resolves the entity "Fabrikam" for it,
while the hold for the same purchase said NORTHWIND MAILER. Every payee,
amount and day here is made up.
"""
import datetime as dt

from oikonome.engine import merchant_identity, payee_check
from oikonome.engine.compat import as_date, jsonb

ACCOUNT = "shop"
BANK_LINE = "FABRIKAM MARKETPLACE"
BANK_NAME = "Fabrikam"
BANK_ENTITY = "ent-fabrikam"
HOLD_LINE = "CARD HOLD 7Q2 NORTHWIND MAILER"
MAILER = "Northwind Mailer"
MAILER_LINE = "NORTHWIND MAILER ONLINE"
TODAY = dt.date(2026, 11, 20)


def entity(name=BANK_NAME, entity_id=BANK_ENTITY, kind="marketplace"):
    """A raw record in which the feed resolved an entity."""
    return {"merchant_entity_id": entity_id, "merchant_name": name,
            "counterparties": [{"name": name, "type": kind,
                                "entity_id": entity_id,
                                "confidence_level": "VERY_HIGH"}]}


class Shop:
    def __init__(self, conn):
        self.conn = conn
        conn.execute(
            "INSERT INTO accounts (id, item_id, name, type, subtype,"
            " balance_current, balance_available) VALUES"
            " (%s, 'it1', 'Shop checking', 'depository', 'checking',"
            "  2400, 2400) ON CONFLICT (tenant_id, id) DO NOTHING",
            (ACCOUNT,))

    # ---- rows ---------------------------------------------------------
    def row(self, txn_id, day, amount, line, feed_name, *, raw=None,
            pending=0, hold=None, account=ACCOUNT, removed=0,
            primary="GENERAL_MERCHANDISE", outlet=None):
        self.conn.execute(
            """INSERT INTO transactions (id, account_id, date, amount, name,
                   merchant_name, merchant_outlet, category_primary, pending,
                   removed, pending_transaction_id, raw)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (txn_id, account, as_date(day), amount, line, feed_name, outlet,
             primary, pending, removed, hold, jsonb(raw or {})))
        return txn_id

    def mailer(self, txn_id, day, amount=14.25, line=MAILER_LINE,
               account=ACCOUNT):
        """A charge of the payee under its own name."""
        return self.row(txn_id, day, amount, line, MAILER, account=account)

    def fabrikam(self, txn_id, day, amount=31.10, hold=None,
                 account=ACCOUNT, **kw):
        """A settled charge the bank files under Fabrikam."""
        return self.row(txn_id, day, amount, BANK_LINE, BANK_NAME,
                        raw=entity(), hold=hold, account=account, **kw)

    def hold(self, txn_id, day, amount, line=HOLD_LINE, feed_name=MAILER,
             account=ACCOUNT, raw=None):
        """A pending hold, resolved while it is live."""
        self.row(txn_id, day, amount, line, feed_name, pending=1,
                 account=account, raw=raw)
        merchant_identity.resolve(self.conn, txn_ids=[txn_id])
        return txn_id

    def settle(self, hold_id, txn_id, day, amount, **kw):
        """The hold retires and its posted charge arrives under Fabrikam."""
        self.conn.execute(
            "UPDATE transactions SET removed = 1 WHERE id = %s", (hold_id,))
        self.fabrikam(txn_id, day, amount, hold=hold_id, **kw)
        merchant_identity.resolve(self.conn, txn_ids=[txn_id])
        return txn_id

    def misfiled(self, n=1, day="2026-11-16", amount=16.75):
        """A hold that said the mailer, settled under Fabrikam: the charge
        id (`s<n>`). The mailer has a charge of its own already."""
        if not self.conn.execute(
                "SELECT 1 FROM transactions WHERE id = 'own0'").fetchone():
            self.mailer("own0", "2026-08-16")
            self.resolve()
        self.hold(f"p{n}", day, amount)
        return self.settle(f"p{n}", f"s{n}", day, amount)

    def resolve(self, **kw):
        return merchant_identity.resolve(self.conn, **kw)

    # ---- answers ------------------------------------------------------
    def answer(self, txn_id, verdict="other", key=MAILER, rule="hold",
               when=None):
        """A stored answer for the strings the row carries now."""
        self.conn.execute(
            """INSERT INTO payee_answers (txn_id, verdict, payee_key,
                   bank_line, feed_name, rule, answered_at)
               SELECT t.id, %s, %s, t.name,
                      COALESCE(t.merchant_name_set_aside, t.merchant_name),
                      %s, COALESCE(%s, now())
                 FROM transactions t WHERE t.id = %s
               ON CONFLICT (tenant_id, txn_id) DO UPDATE SET
                   verdict = EXCLUDED.verdict,
                   payee_key = EXCLUDED.payee_key,
                   bank_line = EXCLUDED.bank_line,
                   feed_name = EXCLUDED.feed_name, rule = EXCLUDED.rule,
                   answered_at = EXCLUDED.answered_at""",
            (verdict, key, rule, when, txn_id))

    def pin(self, txn_id, key=MAILER):
        """Answer "it is the other payee" and apply it."""
        self.answer(txn_id, "other", key)
        return payee_check.apply(self.conn, txn_ids=[txn_id])

    # ---- readers ------------------------------------------------------
    def cells(self, txn_id):
        """The two name cells and the merchant the row is filed under."""
        r = self.conn.execute(
            """SELECT t.merchant_name AS name,
                      t.merchant_name_set_aside AS aside,
                      m.name AS merchant, t.merchant_id AS mid,
                      t.category_override AS override,
                      t.override_source AS source
                 FROM transactions t
                 LEFT JOIN merchants m ON m.id = t.merchant_id
                WHERE t.id = %s""", (txn_id,)).fetchone()
        return dict(r)

    def merchant(self, txn_id):
        return self.cells(txn_id)["merchant"]

    def mid(self, txn_id):
        return self.cells(txn_id)["mid"]

    def pinned(self, txn_id):
        c = self.cells(txn_id)
        return c["name"] is not None and c["aside"] is not None

    def merchants_named(self, name):
        return self.conn.execute(
            "SELECT count(*) AS n FROM merchants WHERE lower(name) = lower(%s)"
            " AND merged_into IS NULL", (name,)).fetchone()["n"]

    def live_merchants(self):
        return self.conn.execute(
            "SELECT count(*) AS n FROM merchants WHERE merged_into IS NULL"
        ).fetchone()["n"]


def signed_in_shop(test):
    """A household signed in through the API, with the invented ledger on
    its own connection: (client, conn, Shop)."""
    import os
    import uuid

    from fastapi.testclient import TestClient

    from oikonome.db import tenancy

    from .util import _ensure_db, seed_accounts, write_config

    os.environ["OIKONOME_DEV"] = "1"
    _ensure_db()
    import oikonome.web.app as appmod
    appmod.DEV_MODE = True
    client = TestClient(appmod.app)
    client.post("/api/signup", data={
        "email": f"payee-{uuid.uuid4().hex[:8]}@example.dev",
        "password": "correct-horse-battery"})
    tid = client.get("/api/me").json()["tenant_id"]
    conn = tenancy.tenant_connect(tid)
    test.addCleanup(conn.close)
    seed_accounts(conn)
    write_config(conn)
    return client, conn, Shop(conn)


def shown(client, txn_id):
    """The charge's `payee_check` as a client reads it."""
    r = client.get("/api/transactions/one", params={"id": txn_id})
    assert r.status_code == 200, r.text
    return r.json().get("payee_check")


def say(client, txn_id, verdict, fp):
    return client.post(f"/api/transactions/{txn_id}/payee-answer",
                       json={"verdict": verdict, "fp": fp})
