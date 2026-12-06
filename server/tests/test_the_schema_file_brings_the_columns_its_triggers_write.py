"""The schema file runs on every start, ahead of the numbered migrations,
and its CREATE TABLE IF NOT EXISTS does nothing to a table an older
install already has. A trigger it puts on such a table fires from that
moment, while the migrations that add the table's newer columns are still
to run. So every column a schema-file trigger reads or writes on its row
must be on the table once the schema file has run, whether or not the
migration that first added it has: otherwise every write that fires the
trigger is refused until the migrations finish.

One replay per column: the column is taken off as an older install would
lack it, the schema file is run, and the column must be back.
"""
import re
import unittest
from pathlib import Path

import psycopg

from oikonome.db import migrate, tenancy

from .util import _admin_dsn, _ensure_db, TEST_DB

_DB = Path(migrate.__file__).parent
_FUNCTION = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(\w+)\s*\(\s*\)\s*"
    r"RETURNS\s+trigger\b.*?\$\$(.*?)\$\$", re.I | re.S)
_TRIGGER = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\s+\w+\s+[^;]*?\bON\s+(\w+)\b"
    r"[^;]*?EXECUTE\s+FUNCTION\s+(\w+)\s*\(", re.I | re.S)
_ROW_COLUMN = re.compile(r"\b(?:NEW|OLD)\.(\w+)", re.I)


def _strip_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def trigger_columns(schema: str) -> set[tuple[str, str]]:
    """(table, column) for every NEW./OLD. column a row trigger's function
    names, on each table the schema file puts that function on."""
    sql = _strip_comments(schema)
    bodies = {name.lower(): body for name, body in _FUNCTION.findall(sql)}
    out = set()
    for table, fn in _TRIGGER.findall(sql):
        for col in _ROW_COLUMN.findall(bodies.get(fn.lower(), "")):
            out.add((table.lower(), col.lower()))
    return out


def added_after_its_table(table: str, column: str, schema: str) -> bool:
    """Whether some install can hold the table without the column: a
    migration, or the schema file itself, adds it with ADD COLUMN."""
    pat = re.compile(
        r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?" + re.escape(table)
        + r"\b[^;]*?ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        + re.escape(column) + r"\b", re.I | re.S)
    texts = [schema] + [p.read_text()
                        for p in sorted((_DB / "migrations").glob("*.sql"))]
    return any(pat.search(_strip_comments(t)) for t in texts)


class TheSchemaFileBringsTheColumnsItsTriggersWrite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_db()

    def setUp(self):
        self.admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        self.schema = (_DB / "schema.sql").read_text()

    def tearDown(self):
        self.admin.close()

    def test_the_scan_sees_the_triggers_it_is_meant_to(self):
        """A guard that finds nothing guards nothing: the scan reads the
        row triggers this file is known to hold."""
        cols = trigger_columns(self.schema)
        self.assertIn(("alerts_log", "mute_changed_at"), cols)
        self.assertIn(("equity_movement", "stands_alone"), cols)
        self.assertIn(("transactions", "removed_at"), cols)

    def test_a_table_from_before_a_trigger_column_has_it_once_the_schema_file_ran(  # noqa: E501
            self):
        checked = 0
        for table, column in sorted(trigger_columns(self.schema)):
            if not added_after_its_table(table, column, self.schema):
                continue  # as old as the table: no install lacks it
            checked += 1
            with self.subTest(table=table, column=column):
                try:
                    with self.admin.transaction():
                        self.admin.execute(
                            f'ALTER TABLE "{table}" DROP COLUMN "{column}"'
                            " CASCADE")
                        self.admin.execute(self.schema)
                        back = self.admin.execute(
                            "SELECT 1 FROM information_schema.columns"
                            " WHERE table_schema = 'public'"
                            " AND table_name = %s AND column_name = %s",
                            (table, column)).fetchone()
                        raise psycopg.Rollback()
                except psycopg.Error as e:
                    self.fail(f"the schema file did not run over a "
                              f"{table} without {column}: {e}")
                self.assertIsNotNone(
                    back, f"the schema file puts a trigger on {table} that "
                          f"names {column} and leaves the column to a "
                          f"migration")
        self.assertGreaterEqual(checked, 3)


if __name__ == "__main__":
    unittest.main()
