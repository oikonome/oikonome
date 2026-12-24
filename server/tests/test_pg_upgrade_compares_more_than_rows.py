"""A Postgres major upgrade compares everything a load could lose.

A dump creates the tables, fills them, and only then adds indexes,
constraints, policies and row-level security. A load that is cut in between
has every row and no isolation between households, and psql reports success.
So the list the upgrade compares (scripts/pg-facts.sql) has to change when
any one of those is missing, and has to stay the same when nothing is.
"""

import unittest

import psycopg

from . import util
from .lifecycle_stub import ROOT

FACTS = (ROOT / "scripts" / "pg-facts.sql").read_text()

MADE = """
CREATE SCHEMA pgfacts;
CREATE TABLE pgfacts.parent (id serial PRIMARY KEY, gone int);
CREATE TABLE pgfacts.ledger (
    tenant_id uuid NOT NULL,
    n int DEFAULT 1 CHECK (n > 0),
    parent_id int REFERENCES pgfacts.parent);
ALTER TABLE pgfacts.parent DROP COLUMN gone;
CREATE INDEX ledger_n ON pgfacts.ledger (n);
ALTER TABLE pgfacts.ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE pgfacts.ledger FORCE ROW LEVEL SECURITY;
CREATE POLICY own ON pgfacts.ledger USING (tenant_id IS NOT NULL);
GRANT USAGE ON SCHEMA pgfacts TO oikonome_app;
GRANT SELECT ON pgfacts.ledger TO oikonome_app;
CREATE FUNCTION pgfacts.f() RETURNS trigger LANGUAGE plpgsql
    AS 'begin return new; end';
CREATE TRIGGER t BEFORE INSERT ON pgfacts.ledger
    FOR EACH ROW EXECUTE FUNCTION pgfacts.f();
INSERT INTO pgfacts.parent VALUES (DEFAULT), (DEFAULT);
SELECT lo_from_bytea(987654, 'abc');
"""

# what a load can come out without -> the kind of fact that must tell
LOST = {
    "ALTER TABLE pgfacts.ledger DISABLE ROW LEVEL SECURITY": "row security",
    "ALTER TABLE pgfacts.ledger NO FORCE ROW LEVEL SECURITY": "row security",
    "DROP POLICY own ON pgfacts.ledger": "policy",
    "DROP INDEX pgfacts.ledger_n": "index",
    "ALTER TABLE pgfacts.ledger DROP CONSTRAINT ledger_parent_id_fkey":
        "constraint",
    "ALTER TABLE pgfacts.ledger DROP CONSTRAINT ledger_n_check": "constraint",
    "ALTER TABLE pgfacts.ledger ALTER n DROP DEFAULT": "column",
    "ALTER TABLE pgfacts.ledger DROP COLUMN n": "column",
    "DROP TRIGGER t ON pgfacts.ledger": "trigger",
    "DROP FUNCTION pgfacts.f() CASCADE": "function",
    "SELECT setval('pgfacts.parent_id_seq', 1, false)": "sequence value",
    "DELETE FROM pgfacts.parent WHERE id = 1": "rows",
    "SELECT lo_unlink(987654)": "large object",
    "REVOKE SELECT ON pgfacts.ledger FROM oikonome_app":
        "grant on relation pgfacts.ledger",
    "REVOKE USAGE ON SCHEMA pgfacts FROM oikonome_app":
        "grant on schema pgfacts",
    "ALTER TABLE pgfacts.ledger OWNER TO oikonome_app": "table",
}


class FactsTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        util._ensure_db()

    def _facts(self, c):
        # psql sends it as it is; here a "%" would be a parameter
        return {r[0] for r in c.execute(FACTS.encode()).fetchall()}

    def test_each_thing_a_load_can_lose_is_seen(self):
        with psycopg.connect(util._admin_dsn(util.TEST_DB)) as c:
            c.execute(MADE)
            whole = self._facts(c)
            self.assertEqual(whole, self._facts(c))
            for sql, kind in LOST.items():
                with self.subTest(sql), c.transaction(force_rollback=True):
                    c.execute(sql)
                    kinds = {f.split("\t")[0]
                             for f in whole ^ self._facts(c)}
                    self.assertIn(kind, kinds)
            c.rollback()

    def test_the_app_schema_is_covered(self):
        with psycopg.connect(util._admin_dsn(util.TEST_DB)) as c:
            facts = self._facts(c)
            secured = c.execute(
                "SELECT count(*) FROM pg_class WHERE relrowsecurity"
                " AND relnamespace = 'public'::regnamespace").fetchone()[0]
            policies = c.execute(
                "SELECT count(*) FROM pg_policies"
                " WHERE schemaname = 'public'").fetchone()[0]
            c.rollback()
        self.assertGreater(secured, 20)
        self.assertEqual(secured, sum(
            f.startswith("row security\t") and "\ton=true" in f
            for f in facts))
        self.assertEqual(policies,
                         sum(f.startswith("policy\t") for f in facts))

    def test_the_server_time_zone_is_not_a_difference(self):
        with psycopg.connect(util._admin_dsn("postgres")) as c:
            c.execute("CREATE ROLE pgfacts_dated VALID UNTIL '2030-01-01Z'")
            c.execute("CREATE ROLE pgfacts_ever VALID UNTIL 'infinity'")
            c.execute("SET LOCAL timezone = 'UTC'")
            here = self._facts(c)
            c.execute("SET LOCAL timezone = 'Asia/Tokyo'")
            c.execute("SET LOCAL datestyle = 'German'")
            self.assertEqual(here, self._facts(c))
            self.assertTrue(any("pgfacts_dated" in f and "2030-01-01" in f
                                for f in here))
            c.rollback()

    def test_the_roles_are_listed_once_and_no_password_is(self):
        with psycopg.connect(util._admin_dsn("postgres")) as c:
            facts = self._facts(c)
        self.assertTrue(any(f.startswith("role\tpostgres: oikonome_app\t")
                            for f in facts))
        self.assertFalse(any("SCRAM-SHA-256$" in f for f in facts))
        with psycopg.connect(util._admin_dsn(util.TEST_DB)) as c:
            self.assertFalse(any(f.startswith("role\t")
                                 for f in self._facts(c)))


if __name__ == "__main__":
    unittest.main()
