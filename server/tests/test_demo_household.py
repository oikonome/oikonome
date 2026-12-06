"""A demonstration household is a real account on a live instance: the demo
household's synthetic data, but demo_mode OFF (the native app must be able to
mint its device token), with whatever standing the installed gate gives it,
and with a view-only second login.
Unlike the demo seed it must work on an instance that already has
households."""

import unittest
import uuid

from oikonome import demo
from oikonome.db import tenancy
from oikonome.engine import budget

from .util import _ensure_db


def demo_people_answers(conn) -> dict:
    """What the demonstration household says about its people: who is
    listed, who earns, whose each account and the pet insurer are, and the
    Spending tab's last three months by person with the tab's total."""
    import datetime as dt

    from oikonome.engine import attribution, people
    from oikonome.engine import reporting as R
    live = people.list_people(conn, include_archived=False)
    names = {p["id"]: p["name"] for p in live}
    names[None] = "Shared"
    accounts = {a["id"]: names[a["member"]] if a["state"] == "person"
                else a["state"]
                for a in people.account_states(conn)}
    rules = {}
    for r in conn.execute(
            "SELECT m.name, r.shares FROM person_rules r JOIN merchants m "
            "ON m.id::text = r.key WHERE r.kind = 'merchant' AND r.enabled"):
        # the store as the resolver names it (it tidies the case)
        rules[r["name"].lower()] = [names.get(s["member"])
                                    for s in r["shares"]]
    from oikonome.web.api_people import bill_stores
    bill = conn.execute(
        "SELECT payee, amount, raw, merchant FROM bills "
        "WHERE payee = 'PetShield Pet Insurance'").fetchone()
    said = bill_stores(conn, [bill]).get(bill["payee"]) or {}
    merchants = [r["name"] for r in conn.execute(
        "SELECT DISTINCT m.name FROM transactions t JOIN merchants m "
        "ON m.id = t.merchant_id WHERE t.merchant_name = %s",
        (bill["payee"],))]
    today = dt.date.today()
    _s, _e, where, params, _live = R._spending_window_scope(conn, today,
                                                            "3m")
    total = sum(attribution._cents(v)
                for v in R._spend_cats(conn, where, params).values())
    split = attribution.spending_by_person(conn, today, "3m")
    by_name = {names[str(m) if m else None]: c for m, c in split.items()}
    return {"people": sorted(p["name"] for p in live),
            "shown": people.shown(conn),
            "primary": names.get(people.roles(conn)["primary"]),
            "accounts": accounts, "rules": rules,
            "open": people.open_accounts(conn),
            "bill": (said.get("person_state"),
                     names.get(said.get("person"))),
            "store_names": merchants,
            "spending": by_name, "total": total}


def assert_demo_people(case, answers: dict) -> None:
    """The demonstration household shows spending by person: two people,
    each card one person's, the household accounts Shared on purpose, the
    business account nobody's, and parts that add up to the total."""
    case.assertEqual(answers["people"], ["Alex", "Sam"])
    case.assertTrue(answers["shown"])
    case.assertEqual(answers["primary"], "Alex")
    acc = answers["accounts"]
    case.assertEqual(acc.get("demo-visa"), "Alex")
    case.assertEqual(acc.get("demo-amex"), "Sam")
    for aid in ("demo-chk", "demo-sav", "demo-mort", "demo-auto",
                "demo-401k", "demo-roth", "demo-brok", "demo-cry"):
        case.assertEqual(acc.get(aid), "shared", aid)
    # nothing is left for the setup to ask, which the demo would refuse
    case.assertEqual(answers["open"], 0)
    # the store reads as its bill's payee spells it, and the bill reads
    # the person its store's rule names
    case.assertEqual(answers["store_names"], ["PetShield Pet Insurance"])
    case.assertEqual(answers["bill"], ("person", "Sam"))
    case.assertNotIn("demo-biz", acc)
    case.assertEqual(answers["rules"],
                     {"petshield pet insurance": ["Sam"]})
    spend = answers["spending"]
    for who in ("Alex", "Sam", "Shared"):
        case.assertGreater(spend.get(who, 0), 0, who)
    case.assertEqual(sum(spend.values()), answers["total"])


class DemoHouseholdSeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def test_seeds_beside_existing_tenants_without_demo_mode(self):
        owner = f"demo-owner-{uuid.uuid4().hex[:6]}@example.dev"
        viewer = f"demo-viewer-{uuid.uuid4().hex[:6]}@example.dev"
        out = demo.seed(seed=7, years=2, email=owner, viewer=viewer)
        self.assertTrue(out["ok"])
        self.assertEqual(out["viewer_email"], viewer)
        self.assertGreaterEqual(len(out["viewer_password"]), 12)
        admin = tenancy.admin_connect()
        try:
            users = admin.execute(
                "SELECT email, role FROM users WHERE tenant_id=%s ORDER BY role",
                (out["tenant_id"],)).fetchall()
            self.assertEqual({(u["email"], u["role"]) for u in users},
                             {(owner, "owner"), (viewer, "viewer")})
        finally:
            admin.close()
        conn = tenancy.tenant_connect(out["tenant_id"])
        try:
            cfg = budget.load_config(conn)
            self.assertFalse(cfg.get("demo_mode"))
            self.assertNotIn("demo_login", cfg)
            n = conn.execute("SELECT count(*) AS n FROM transactions").fetchone()["n"]
            self.assertGreater(n, 500)
        finally:
            conn.close()
        # the same emails cannot be seeded twice
        with self.assertRaises(SystemExit):
            demo.seed(seed=7, years=2, email=owner, viewer=viewer)

    def test_seeded_household_shows_spending_by_person(self):
        owner = f"demo-owner-{uuid.uuid4().hex[:6]}@example.dev"
        viewer = f"demo-viewer-{uuid.uuid4().hex[:6]}@example.dev"
        out = demo.seed(seed=11, years=2, email=owner, viewer=viewer)
        conn = tenancy.tenant_connect(out["tenant_id"])
        try:
            assert_demo_people(self, demo_people_answers(conn))
        finally:
            conn.close()

    def test_plain_demo_seed_still_refuses_a_populated_instance(self):
        with self.assertRaises(SystemExit):
            demo.seed(seed=1, years=1, email=f"d-{uuid.uuid4().hex[:6]}@example.dev")


if __name__ == "__main__":
    unittest.main()
