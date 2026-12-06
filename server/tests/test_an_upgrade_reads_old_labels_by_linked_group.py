"""An upgrade and a restore read a household's old owner labels alike
(specs/person-attribution.md, "Whose a row is").

Migrations 241 and 242 turned the labels into people account by account;
a restore of an archive written before people turns them into people by
linked group (people.from_owner_labels, people.overrides_as_edits). Two
copies of one card are one group: labels that disagree leave it to be
asked, and a charge's label is read against the group's person, not its
own copy's. Migration 246 re-reads what 241 and 242 decided for the
accounts of a linked group the way the restore does, so the same old
household reads the same after either; and it never changes what a person
answered or edited after 242.
"""

import unittest
import uuid

from oikonome.db import migrate, tenancy
from oikonome.engine import people

from .util import TODAY, _ensure_db, add_txn, make_db

M241 = "241_a_household_names_the_people_its_money_is_for.sql"
M242 = "242_each_charge_says_whose_it_is.sql"
M246 = "246_old_labels_are_read_by_linked_group.sql"


def _apply(admin, name):
    """One migration as migrate applies it: the file and its ledger row in
    one transaction, so the row's time is the file's now()."""
    with admin.transaction():
        admin.execute((migrate.HERE / "migrations" / name).read_text())
        step = migrate.PYTHON_STEPS.get(name)
        if step is not None:
            step(admin)
        admin.execute(
            "INSERT INTO schema_migrations (name) VALUES (%s) ON CONFLICT "
            "(name) DO UPDATE SET applied_at = now()", (name,))


def _keep_ledger(case, admin):
    """Put the ledger rows back as they were when the test ends."""
    was = {r["name"]: r["applied_at"] for r in admin.execute(
        "SELECT name, applied_at FROM schema_migrations WHERE name = "
        "ANY(%s)", ([M241, M242, M246],))}

    def put_back():
        for name, at in was.items():
            admin.execute("UPDATE schema_migrations SET applied_at = %s "
                          "WHERE name = %s", (at, name))
    case.addCleanup(put_back)


def _link(conn, *ids):
    g = str(uuid.uuid4())
    for rank, a in enumerate(ids):
        conn.execute("INSERT INTO account_links (group_id, account_id, "
                     "home_rank) VALUES (%s, %s, %s)", (g, a, rank))


def _household(conn) -> dict:
    """A household from before people. Two linked groups of card copies:
    one whose copies' labels disagree, one whose second copy has no label
    of its own; and a checking account on its own. Returns each charge's
    id by a name of its own."""
    for aid, owner in (("dis_a", "Avery"), ("dis_b", "Blake"),
                       ("one_a", "Avery"), ("one_b", None)):
        conn.execute("INSERT INTO accounts (id, item_id, name, type, owner) "
                     "VALUES (%s, 'it1', %s, 'credit', %s)",
                     (aid, f"Card {aid}", owner))
    conn.execute("UPDATE accounts SET owner = 'Blake' WHERE id = 'chk'")
    _link(conn, "dis_a", "dis_b")
    _link(conn, "one_a", "one_b")
    t = {}
    for key, account, label in (
            ("dis_a_avery", "dis_a", "Avery"),
            ("dis_a_joint", "dis_a", "Joint"),
            ("dis_b_avery", "dis_b", "avery"),
            ("one_a_avery", "one_a", "Avery"),
            ("one_b_joint", "one_b", "Joint"),
            ("one_b_avery", "one_b", " AVERY "),
            ("one_b_blake", "one_b", "Blake"),
            ("chk_avery", "chk", "Avery"),
            ("chk_blake", "chk", "Blake")):
        t[key] = add_txn(conn, TODAY, 12.0, key, account=account)
        conn.execute("UPDATE transactions SET owner_override = %s "
                     "WHERE id = %s", (label, t[key]))
    return t


def _read(conn, t: dict) -> tuple[dict, dict]:
    """Each account's answer (its person's name, and whether answered) and
    each charge's hand edit, people by name."""
    names = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM household_members")}
    accounts = {r["id"]: (names.get(r["m"]), r["s"] is not None)
                for r in conn.execute(
                    "SELECT id, default_member_id AS m, "
                    "default_member_set_at AS s FROM accounts")}
    by_id = {r["id"]: r["p"] for r in conn.execute(
        "SELECT id, people_override AS p FROM transactions")}
    edits = {}
    for key, tid in t.items():
        p = by_id[tid]
        edits[key] = None if p is None else [
            (names.get(uuid.UUID(e["member"])) if e["member"] else None,
             e["pct"]) for e in p]
    return accounts, edits


def _stamps(conn) -> dict:
    return {r["id"]: r["s"] for r in conn.execute(
        "SELECT id, default_member_set_at AS s FROM accounts")}


class AnUpgradeReadsOldLabelsAsARestoreDoes(unittest.TestCase):
    def setUp(self):
        _ensure_db()
        self.admin = tenancy.admin_connect()
        self.addCleanup(self.admin.close)
        _keep_ledger(self, self.admin)

    def _upgraded(self):
        conn = make_db()
        self.addCleanup(conn.close)
        t = _household(conn)
        _apply(self.admin, M241)
        _apply(self.admin, M242)
        return conn, t

    def test_an_upgraded_household_reads_as_its_restore_does(self):
        conn, t = self._upgraded()
        _apply(self.admin, M246)
        restored = make_db()
        self.addCleanup(restored.close)
        rt = _household(restored)
        people.from_owner_labels(restored)
        people.overrides_as_edits(restored)
        self.assertEqual(_read(conn, t), _read(restored, rt))
        accounts, edits = _read(conn, t)
        # labels that disagree leave the group to be asked
        self.assertEqual(accounts["dis_a"], (None, False))
        self.assertEqual(accounts["dis_b"], (None, False))
        # a copy without a label reads its group's person
        self.assertEqual(accounts["one_a"], ("Avery", True))
        # "Joint" on that copy is Shared, not the group person's charge
        self.assertEqual(edits["one_b_joint"], [(None, 100)])
        # the group person's own name on that copy follows the rules
        self.assertIsNone(edits["one_b_avery"])
        # a group's label answers are older than any answer a person gives
        stamps = _stamps(conn)
        self.assertEqual(stamps["one_a"], people.LABEL_STAMP)
        self.assertIsNone(stamps["one_b"])

    def test_it_is_re_runnable_and_leaves_a_household_without_labels(self):
        conn, t = self._upgraded()
        bare = make_db()
        self.addCleanup(bare.close)
        before = (_read(bare, {}), _stamps(bare))
        _apply(self.admin, M246)
        once = (_read(conn, t), _stamps(conn))
        _apply(self.admin, M246)
        self.assertEqual((_read(conn, t), _stamps(conn)), once)
        self.assertEqual((_read(bare, {}), _stamps(bare)), before)

    def test_what_a_person_answered_or_edited_after_242_stands(self):
        conn, t = self._upgraded()
        # a person answers the group whose second copy had no label
        people.set_account_person(conn, "one_b", people.member_for_label(
            conn, "Blake"))
        # and, in the group whose labels disagree, edits one charge and
        # sends another back to the rules
        blake = str(people.member_for_label(conn, "Blake"))
        conn.execute("UPDATE transactions SET people_override = %s::jsonb "
                     "WHERE id = %s",
                     (f'[{{"member": "{blake}", "pct": 100}}]',
                      t["dis_a_joint"]))
        conn.execute("UPDATE transactions SET people_override = NULL "
                     "WHERE id = %s", (t["dis_b_avery"],))
        before = _read(conn, t)
        stamps = _stamps(conn)
        _apply(self.admin, M246)
        accounts, edits = _read(conn, t)
        for a in ("one_a", "one_b"):
            self.assertEqual(accounts[a], ("Blake", True))
            self.assertEqual(_stamps(conn)[a], stamps[a])
        for key in ("one_b_joint", "one_b_avery", "one_b_blake",
                    "dis_a_joint", "dis_b_avery"):
            self.assertEqual(edits[key], before[1][key], key)
        self.assertEqual(edits["dis_a_joint"], [("Blake", 100)])
        self.assertIsNone(edits["dis_b_avery"])
        # the rest of the group whose labels disagree is still re-read
        self.assertEqual(accounts["dis_a"], (None, False))
        self.assertEqual(edits["dis_a_avery"], [("Avery", 100)])

    def _keeps_what_241_gave(self, change, groups=("dis", "one")):
        conn, t = self._upgraded()
        avery = people.member_for_label(conn, "Avery")
        stamps = _stamps(conn)

        def held():
            return ({r["id"]: (r["m"], r["s"]) for r in conn.execute(
                        "SELECT id, default_member_id AS m, "
                        "default_member_set_at AS s FROM accounts")},
                    {k: conn.execute("SELECT people_override AS p FROM "
                                     "transactions WHERE id = %s",
                                     (tid,)).fetchone()["p"]
                     for k, tid in t.items()})
        change(conn, avery)
        before = held()
        _apply(self.admin, M246)
        after = held()
        # every copy whose label named Avery still holds what 241 gave it,
        # and every charge on those groups what 242 gave it
        for a in (f"{g}_{c}" for g in groups for c in "ab"):
            self.assertEqual(after[0][a], before[0][a], a)
        self.assertEqual(after[0]["one_a"], (avery, stamps["one_a"]))
        for k in after[1]:
            if k.split("_")[0] in groups:
                self.assertEqual(after[1][k], before[1][k], k)

    def test_a_person_renamed_after_241_keeps_their_accounts(self):
        self._keeps_what_241_gave(
            lambda conn, avery: people.update(conn, str(avery),
                                              name="Avery Stone"))

    def test_a_person_archived_after_241_keeps_their_accounts(self):
        self._keeps_what_241_gave(
            lambda conn, avery: people.archive(conn, str(avery)))

    def test_a_label_changed_without_an_answer_keeps_the_group(self):
        # an older client's owner door writes the label alone below two
        # people, leaving 241's answer and stamp in place
        def relabel(conn, avery):
            conn.execute("UPDATE accounts SET owner = 'Joint' "
                         "WHERE id = 'one_a'")
        self._keeps_what_241_gave(relabel, groups=("one",))

    def test_a_label_cleared_without_an_answer_keeps_the_group(self):
        def clear(conn, avery):
            conn.execute("UPDATE accounts SET owner = NULL "
                         "WHERE id = 'one_a'")
        self._keeps_what_241_gave(clear, groups=("one",))


if __name__ == "__main__":
    unittest.main()
