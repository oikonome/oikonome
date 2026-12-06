"""Who used a card (specs/person-attribution.md, "Card users").

A bank can say which cardholder made each charge on a shared card. The
sync keeps a token for that name under the household's own secret, never
the name; a person names each token once per card, and from then on that
cardholder's charges are theirs, above every store, category and account
rule and below a hand edit. A card user nobody has named yet leaves the
charge to the other rules, and the charge says so. A linked card is one
card: naming a cardholder on either copy names them on both. A relink, a
merge of two copies, a twin and a posted copy of a pending charge keep the
card user; an export carries the tokens and never the secret; a restore
keeps an answer the household already gave.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import unittest
import zipfile

from oikonome.engine import attribution, links, people
from oikonome.sync import base, plaid
from oikonome.sync.account_sources import key_mark

from .test_whose_each_charge_is import (_assert_adds_up, _budget, _client,
                                        _merchant, _part, _pin_today, _rule,
                                        _spending, _who)
from .util import TODAY, make_db, write_config

# invented cardholder names, as a bank would send them
ROBIN = "ROBIN EXAMPLE"
AVERY = "Avery  Example"


def _key(conn):
    secret = base.txn_id_secret(conn, create=True)
    return secret, key_mark(secret)


def _feed(conn, rows, account="card"):
    """Rows as Plaid's sync delivers them: (id, day, amount, name, owner),
    through the sync's own normaliser and upsert."""
    key = _key(conn)
    txns = [plaid._norm_txn({
        "transaction_id": tid, "account_id": account,
        "date": day.isoformat(), "amount": amount, "name": name,
        "merchant_name": name, "pending": False,
        "personal_finance_category": {"primary": "FOOD_AND_DRINK"},
        "account_owner": owner}, key)
        for tid, day, amount, name, owner in rows]
    base.upsert_transactions(conn, txns)
    return [t.id for t in txns]


def _token(conn, owner):
    return plaid.card_user_token(_key(conn), owner)


def _list(c):
    r = c.get("/api/people/card-users")
    assert r.status_code == 200, r.text
    return r.json()


def _name(c, account_id, token, member):
    return c.post("/api/people/card-users", json={
        "account_id": account_id, "token": token, "member": member})


class _Household(unittest.TestCase):
    def setUp(self):
        self.conn = c = make_db()
        self.addCleanup(c.close)
        write_config(c)
        self.alex = people.add(c, "Alex")["id"]
        self.sam = people.add(c, "Sam")["id"]
        self.last = TODAY.replace(day=1) - dt.timedelta(days=10)
        self.c = _client(c)
        _pin_today(self)


class ACardUsersCharges(_Household):
    def test_shared_card_charges_go_to_the_card_user(self):
        # Alex and Sam both use the Blue card; the bank names who made
        # each charge. Named once, each charge is under its cardholder,
        # over the card's own person, and the totals still add up.
        c = self.conn
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'card'",
                  (self.alex,))
        a, b, n = _feed(c, [
            ("e1-a", self.last, 42.0, "INVENTED BISTRO", ROBIN),
            ("e1-b", self.last + dt.timedelta(days=1), 31.5,
             "INVENTED NOODLE BAR", AVERY),
            ("e1-n", self.last + dt.timedelta(days=2), 12.25,
             "INVENTED KIOSK", None)])
        listed = _list(self.c)["card_users"]
        self.assertEqual([(r["letter"], r["state"], r["charges"])
                          for r in listed],
                         [("A", "unnamed", 1), ("B", "unnamed", 1)])
        by_tok = {r["token"]: r for r in listed}
        for owner, who in ((ROBIN, self.alex), (AVERY, self.sam)):
            r = _name(self.c, "card", _token(c, owner), who)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn(_token(c, owner), by_tok)
        self.assertEqual(_who(c, a), ("card_user",
                                      [(people.parse_id(self.alex), 1.0)]))
        self.assertEqual(_who(c, b), ("card_user",
                                      [(people.parse_id(self.sam), 1.0)]))
        # the bank named no one on the third: the card's person
        self.assertEqual(_who(c, n), ("account",
                                      [(people.parse_id(self.alex), 1.0)]))
        w = _spending(self.c)
        self.assertEqual(_part(w, "Alex")["total"], 54.25)
        self.assertEqual(_part(w, "Sam")["total"], 31.5)
        self.assertEqual(_part(w, "Shared")["total"], 0.0)
        _assert_adds_up(self, w)
        # Shared on purpose is an answer too: Sam's charges become Shared
        r = _name(self.c, "card", _token(c, AVERY), "shared")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_who(c, b), ("card_user", [(None, 1.0)]))
        w = _spending(self.c)
        self.assertEqual(_part(w, "Shared")["total"], 31.5)
        _assert_adds_up(self, w)

    def test_a_card_user_ranks_below_a_hand_edit_and_above_a_store_rule(self):
        c = self.conn
        (t,) = _feed(c, [("rk-1", self.last, 20.0, "CORNER GYM", ROBIN)])
        gym = _merchant(c, "Corner Gym")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (gym, t))
        _rule(c, "merchant", str(gym), ((people.parse_id(self.sam), 100),))
        _name(self.c, "card", _token(c, ROBIN), self.alex)
        self.assertEqual(_who(c, t)[0], "card_user")
        r = self.c.post(f"/api/transactions/{t}/people",
                        json={"member": self.sam})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(_who(c, t)[0], "user")

    def test_an_unnamed_card_user_falls_to_the_rules_and_says_so(self):
        c = self.conn
        (t,) = _feed(c, [("un-1", self.last, 18.0, "CORNER GYM", ROBIN)])
        gym = _merchant(c, "Corner Gym")
        c.execute("UPDATE transactions SET merchant_id = %s WHERE id = %s",
                  (gym, t))
        _rule(c, "merchant", str(gym), ((people.parse_id(self.sam), 100),))
        self.assertEqual(_who(c, t), ("merchant",
                                      [(people.parse_id(self.sam), 1.0)]))
        words = attribution.row_people(c, [t])[t]["words"]
        self.assertEqual(words,
                         "Sam — merchant rule; card user not named yet")
        # named, the words go
        _name(self.c, "card", _token(c, ROBIN), self.alex)
        self.assertEqual(attribution.row_people(c, [t])[t]["words"],
                         "Alex — card user")
        # a charge the bank named no one on says nothing of card users
        (u,) = _feed(c, [("un-2", self.last, 9.0, "CORNER GYM", None)])
        self.assertNotIn("card user",
                         attribution.row_people(c, [u])[u]["words"])

    def test_the_note_is_said_only_where_the_card_user_would_decide(self):
        c = self.conn
        (t,) = _feed(c, [("nt-1", self.last, 18.0, "CORNER GYM", ROBIN)])
        # a hand edit decided it: nothing is said of the card user
        c.execute("UPDATE transactions SET people_override = %s WHERE "
                  "id = %s", (attribution.jsonb([{"member": self.sam,
                                                  "pct": 100}]), t))
        self.assertEqual(attribution.row_people(c, [t])[t]["words"],
                         "Sam — your choice")
        # a token no card_users row lists (a restore left it out) is no
        # card user anything asks about
        (u,) = _feed(c, [("nt-2", self.last, 9.0, "CORNER GYM", AVERY)])
        c.execute("DELETE FROM card_users WHERE token = %s",
                  (_token(c, AVERY),))
        self.assertEqual(attribution.row_people(c, [u])[u]["words"],
                         "Shared — no rule matched")

    def test_a_charge_on_a_copy_that_cannot_say_who_used_the_card_says_so(self):
        c = self.conn
        c.execute("INSERT INTO accounts (id, item_id, name, type, mask) "
                  "VALUES ('card-file', NULL, 'Blue card (file)', 'credit', "
                  "'4242'), ('other-file', NULL, 'Green card (file)', "
                  "'credit', '1111')")
        c.execute("UPDATE items SET aggregator = 'plaid' WHERE id = 'it1'")
        _feed(c, [("fo-1", self.last, 8.0, "INVENTED CAFE", ROBIN)])
        from .util import add_txn
        f = add_txn(c, self.last, 7.0, "INVENTED CAFE", account="card-file")
        o = add_txn(c, self.last, 6.0, "INVENTED CAFE", account="other-file")
        self.assertNotIn("card user",
                         attribution.row_people(c, [f])[f]["words"])
        links.create(c, ["card", "card-file"])
        self.assertEqual(attribution.row_people(c, [f])[f]["words"],
                         "Shared — no rule matched; card user not known on "
                         "this copy")
        self.assertNotIn("card user",
                         attribution.row_people(c, [o])[o]["words"])

    def test_the_open_count_reads_no_charge(self):
        c = self.conn
        _feed(c, [("oc-1", self.last, 3.0, "INVENTED CAFE", ROBIN)])
        seen = []
        real = c.execute

        def execute(q, *a, **kw):
            seen.append(str(q))
            return real(q, *a, **kw)
        c.execute = execute
        try:
            self.assertEqual(people.open_card_users(c), 1)
        finally:
            c.execute = real
        self.assertFalse([q for q in seen if "FROM transactions" in q], seen)

    def test_a_card_user_is_named_once_per_card(self):
        # the same cardholder on two cards that are not one card is
        # named on each; on its own card every charge follows one answer
        c = self.conn
        c.execute("INSERT INTO accounts (id, item_id, name, type) VALUES "
                  "('green', 'it1', 'Green card', 'credit')")
        t1, t2 = _feed(c, [
            ("np-1", self.last, 5.0, "INVENTED CAFE", ROBIN),
            ("np-2", self.last + dt.timedelta(days=3), 6.0,
             "INVENTED CAFE", "robin   example")])
        (g,) = _feed(c, [("np-3", self.last, 7.0, "INVENTED CAFE", ROBIN)],
                     account="green")
        self.assertEqual(len(_list(self.c)["card_users"]), 2)
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        self.assertEqual(_who(c, t1)[0], "card_user")
        self.assertEqual(_who(c, t2)[0], "card_user")
        self.assertEqual(_who(c, g)[0], "shared")
        states = {r["card"]: r["state"] for r in _list(self.c)["card_users"]}
        self.assertEqual(states, {"Test Card": "person",
                                  "Green card": "unnamed"})
        self.assertEqual(self.c.get("/api/people").json()["open"],
                         {"accounts": 3, "card_users": 1})


class TheNameNeverTravels(_Household):
    def test_the_card_user_name_is_never_stored_or_sent(self):
        c = self.conn
        key = _key(c)
        t = plaid._norm_txn({
            "transaction_id": "nm-1", "account_id": "card",
            "date": self.last.isoformat(), "amount": 11.0,
            "name": "INVENTED CAFE", "account_owner": ROBIN}, key)
        self.assertNotIn("ROBIN", repr(t).upper())
        self.assertTrue(t.card_user.startswith(f"u:{key[1]}:"))
        base.upsert_transactions(c, [t])
        for table in ("transactions", "card_users"):
            dump = json.dumps([dict(r) for r in c.execute(
                f"SELECT * FROM {table}")], default=str).upper()
            self.assertNotIn("ROBIN", dump, table)
        replies = [self.c.get(p).text for p in (
            "/api/people/card-users", "/api/people",
            f"/api/transactions?month={self.last:%Y-%m}")]
        _name(self.c, "card", t.card_user, self.sam)
        replies.append(self.c.get("/api/people/card-users").text)
        for text in replies:
            self.assertNotIn("ROBIN", text.upper())
        self.assertEqual(_list(self.c)["card_users"][0]["label"],
                         "Card user A on Test Card")

    def test_the_card_user_secret_never_rides_an_export(self):
        from oikonome.sync import export
        c = self.conn
        _feed(c, [("ex-1", self.last, 11.0, "INVENTED CAFE", ROBIN)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        secret = base.txn_id_secret(c).decode()
        with zipfile.ZipFile(io.BytesIO(export.build_zip(c))) as z:
            names = z.namelist()
            blob = b"".join(z.read(n) for n in names).decode(
                "utf-8", "replace")
        self.assertIn("card_users.csv", names)
        self.assertNotIn(secret, blob)
        self.assertNotIn("txn_id_keys.csv", names)
        self.assertIn(_token(c, ROBIN), blob)
        self.assertNotIn("ROBIN", blob.upper())


class ACardUserIsKept(_Household):
    def test_a_twin_or_posted_copy_keeps_its_card_user(self):
        from oikonome.sync import reanchor
        c = self.conn
        tok = _token(c, ROBIN)
        key = _key(c)
        # a posted copy whose feed row names no one keeps the hold's
        hold = plaid._norm_txn({
            "transaction_id": "pp-hold", "account_id": "card",
            "date": self.last.isoformat(), "amount": 14.0,
            "name": "INVENTED CAFE", "pending": True,
            "account_owner": ROBIN}, key)
        base.upsert_transactions(c, [hold])
        posted = plaid._norm_txn({
            "transaction_id": "pp-post", "account_id": "card",
            "date": self.last.isoformat(), "amount": 14.0,
            "name": "INVENTED CAFE", "pending": False,
            "pending_transaction_id": "pp-hold"}, key)
        base.upsert_transactions(c, [posted])
        self.assertEqual(c.execute("SELECT card_user FROM transactions "
                                   "WHERE id = 'pp-post'").fetchone()
                         ["card_user"], tok)
        # a re-sent row that says nobody keeps the token it had
        base.upsert_transactions(c, [plaid._norm_txn({
            "transaction_id": "pp-post", "account_id": "card",
            "date": self.last.isoformat(), "amount": 14.0,
            "name": "INVENTED CAFE"}, key)])
        self.assertEqual(c.execute("SELECT card_user FROM transactions "
                                   "WHERE id = 'pp-post'").fetchone()
                         ["card_user"], tok)
        # a twin's survivor takes the loser's token when it has none
        (lose,) = _feed(c, [("tw-lose", self.last, 3.0, "INVENTED KIOSK",
                             ROBIN)])
        (keep,) = _feed(c, [("tw-keep", self.last, 3.0, "INVENTED KIOSK",
                             None)])
        c.execute("UPDATE transactions SET removed = 1 WHERE id = %s",
                  (lose,))
        with c.transaction():
            self.assertIsNotNone(reanchor._move(c, lose, keep))
        self.assertEqual(c.execute("SELECT card_user FROM transactions "
                                   "WHERE id = %s", (keep,)).fetchone()
                         ["card_user"], tok)

    def test_a_relinked_card_keeps_its_named_card_users_and_default(self):
        from oikonome.sync import adopt
        c = self.conn
        (t,) = _feed(c, [("rl-1", self.last, 9.0, "INVENTED CAFE", ROBIN)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        c.execute("UPDATE accounts SET default_member_id = %s, "
                  "default_member_set_at = now() WHERE id = 'card'",
                  (self.alex,))
        before = c.execute("SELECT member_id, named_at, first_seen FROM "
                           "card_users").fetchone()
        with c.transaction():
            people._lock(c)
            self.assertTrue(adopt._rewrite_account_id(c, "card", "card-2",
                                                      "it1"))
        after = c.execute("SELECT account_id, member_id, named_at, "
                          "first_seen FROM card_users").fetchall()
        self.assertEqual([(r["account_id"], r["member_id"], r["named_at"],
                           r["first_seen"]) for r in after],
                         [("card-2", before["member_id"], before["named_at"],
                           before["first_seen"])])
        self.assertEqual(_who(c, t), ("card_user",
                                      [(people.parse_id(self.sam), 1.0)]))

    def test_a_merge_of_two_copies_keeps_each_card_users_answer(self):
        # two copies of one card, each knowing the same cardholder: one
        # row stays, with the answer a person gave (the staying row's,
        # else the moving one's) and the earlier first sighting
        from oikonome.sync import adopt
        c = self.conn
        c.execute("INSERT INTO accounts (id, item_id, name, type) VALUES "
                  "('old-card', 'it1', 'Blue card', 'credit')")
        _feed(c, [("mg-1", self.last, 4.0, "INVENTED CAFE", ROBIN),
                  ("mg-2", self.last, 5.0, "INVENTED CAFE", AVERY)],
              account="old-card")
        _feed(c, [("mg-3", TODAY, 6.0, "INVENTED CAFE", ROBIN)])
        tok = _token(c, ROBIN)
        early = dt.datetime(2024, 1, 2, tzinfo=dt.timezone.utc)
        c.execute("UPDATE card_users SET member_id = %s, named_at = now(), "
                  "first_seen = %s WHERE account_id = 'old-card' AND "
                  "token = %s", (self.sam, early, tok))
        with c.transaction():
            people._lock(c)
            adopt._move_account_children(c, "old-card", "card")
        rows = {r["token"]: r for r in c.execute(
            "SELECT * FROM card_users WHERE account_id = 'card'")}
        self.assertEqual(set(rows), {tok, _token(c, AVERY)})
        self.assertEqual(str(rows[tok]["member_id"]), self.sam)
        self.assertEqual(rows[tok]["first_seen"], early)
        self.assertEqual(c.execute("SELECT count(*) AS n FROM card_users "
                                   "WHERE account_id = 'old-card'"
                                   ).fetchone()["n"], 0)

    def test_a_link_failover_keeps_the_cards_people(self):
        # two Plaid copies of one card give a cardholder the same token: a
        # name given on either copy is found on both, the card is listed
        # once, and the copies' charges follow it whichever copy is live
        c = self.conn
        c.execute("INSERT INTO accounts (id, item_id, name, type, mask) "
                  "VALUES ('card-b', 'it1', 'Blue card (second link)', "
                  "'credit', '4242')")
        (a,) = _feed(c, [("lf-1", self.last, 8.0, "INVENTED CAFE", ROBIN)])
        (b,) = _feed(c, [("lf-2", TODAY, 9.0, "INVENTED CAFE", ROBIN)],
                     account="card-b")
        gid = links.create(c, ["card", "card-b"])
        listed = _list(self.c)["card_users"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["charges"], 2)
        r = _name(self.c, "card-b", _token(c, ROBIN), self.alex)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c.execute("SELECT count(*) AS n FROM card_users "
                                   "WHERE named_at IS NOT NULL"
                                   ).fetchone()["n"], 2)
        for t in (a, b):
            self.assertEqual(_who(c, t), ("card_user",
                                          [(people.parse_id(self.alex),
                                            1.0)]))
        # a reorder or an unlink changes no answer: each copy keeps it
        links.unlink(c, gid)
        for t in (a, b):
            self.assertEqual(_who(c, t)[0], "card_user")


class TheDoorAndTheList(_Household):
    def test_prompts_list_only_what_the_app_found(self):
        c = self.conn
        self.assertEqual(_list(self.c), {"shown": True, "card_users": [],
                                         "known_from": None})
        self.assertEqual(self.c.get("/api/people").json()["open"]
                         ["card_users"], 0)
        _feed(c, [("pl-1", self.last, 3.0, "INVENTED CAFE", None)])
        self.assertEqual(_list(self.c)["card_users"], [])
        _feed(c, [("pl-2", self.last, 3.0, "INVENTED CAFE", ROBIN)])
        got = _list(self.c)
        self.assertEqual(len(got["card_users"]), 1)
        self.assertEqual(got["known_from"], self.last.isoformat())
        row = got["card_users"][0]
        self.assertEqual(row["latest"], {"date": self.last.isoformat(),
                                         "amount": 3.0,
                                         "what": "Invented Cafe"})
        # a hidden card asks nothing
        c.execute("UPDATE accounts SET user_removed_at = now() "
                  "WHERE id = 'card'")
        self.assertEqual(_list(self.c)["card_users"], [])
        r = _name(self.c, "card", _token(c, ROBIN), self.sam)
        self.assertEqual(r.status_code, 409, r.text)

    def test_each_setup_step_writes_through_its_own_door(self):
        # step 2 of the setup is the card-user list and its door: a pick
        # saves on its own, and the list then shows it saved
        c = self.conn
        _feed(c, [("ss-1", self.last, 3.0, "INVENTED CAFE", ROBIN)])
        (row,) = _list(self.c)["card_users"]
        r = _name(self.c, row["account_id"], row["token"], self.sam)
        self.assertEqual(r.json(), {"ok": True, "saved": True,
                                    "member": self.sam})
        (row,) = _list(self.c)["card_users"]
        self.assertEqual((row["state"], row["member"]), ("person", self.sam))
        self.assertEqual(self.c.get("/api/people").json()["open"]
                         ["card_users"], 0)

    def test_the_card_user_door_is_not_read_as_a_person_id(self):
        c = self.conn
        _feed(c, [("pd-1", self.last, 3.0, "INVENTED CAFE", ROBIN)])
        r = _name(self.c, "card", _token(c, ROBIN), self.alex)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("person", r.json())
        # an unknown token, an archived person and a stale tab say why
        r = _name(self.c, "card", "u:00000000:" + "0" * 32, self.alex)
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("reload", r.json()["detail"])
        people.archive(c, self.sam)
        r = _name(self.c, "card", _token(c, ROBIN), self.sam)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(_list(self.c), {"shown": False})
        r = _name(self.c, "card", _token(c, ROBIN), self.alex)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("two people", r.json()["detail"])

    def test_budget_and_spending_by_person_follow_the_card_user(self):
        c = self.conn
        _feed(c, [("bg-1", TODAY.replace(day=1), 25.0, "INVENTED CAFE",
                   ROBIN)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        b = _budget(self.c)
        self.assertEqual(_part(b, "Sam")["total"], 25.0)


class ARestoreKeepsCardUsers(_Household):
    def _archive(self):
        from oikonome.sync import export
        c = self.conn
        _feed(c, [("rs-1", self.last, 9.0, "INVENTED CAFE", ROBIN),
                  ("rs-2", self.last, 7.0, "INVENTED CAFE", AVERY)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        _name(self.c, "card", _token(c, AVERY), self.alex)
        return export.build_zip(c)

    def _restore(self, data):
        from oikonome.sync import restore
        return restore.restore_zip(self.conn, data)

    def _states(self):
        return {r["token"]: (str(r["member_id"]) if r["member_id"] else None,
                             r["named_at"] is not None)
                for r in self.conn.execute("SELECT * FROM card_users")}

    def test_a_merged_restore_keeps_card_user_names(self):
        c = self.conn
        data = self._archive()
        rob, avy = _token(c, ROBIN), _token(c, AVERY)
        # since the backup: Robin's answer was cleared, Avery's changed
        c.execute("UPDATE card_users SET member_id = NULL, named_at = NULL "
                  "WHERE token = %s", (rob,))
        c.execute("UPDATE card_users SET member_id = %s, named_at = now() "
                  "WHERE token = %s", (self.sam, avy))
        self._restore(data)
        self.assertEqual(self._states(), {rob: (self.sam, True),
                                          avy: (self.sam, True)})
        # charges and card users travel: a restore into an empty household
        # brings both back, named
        from oikonome.sync import restore
        fresh = make_db()
        self.addCleanup(fresh.close)
        restore.restore_zip(fresh, data)
        self.assertEqual(fresh.execute(
            "SELECT count(*) AS n FROM transactions WHERE card_user IS NOT "
            "NULL").fetchone()["n"], 2)
        self.assertEqual(fresh.execute(
            "SELECT count(*) AS n FROM card_users WHERE named_at IS NOT "
            "NULL").fetchone()["n"], 2)

    def test_a_restored_role_or_card_user_whose_member_or_account_did_not_land_is_left_out_and_counted(self):
        c = self.conn
        data = self._archive()
        # the archive without Sam, and its card users of a card not here
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as src, \
                zipfile.ZipFile(buf, "w") as dst:
            for n in src.namelist():
                body = src.read(n)
                if n == "household_members.csv":
                    body = b"\n".join(
                        ln for ln in body.split(b"\n")
                        if self.sam.encode() not in ln)
                if n == "card_users.csv":
                    lines = body.decode().splitlines()
                    extra = lines[1].replace("card,", "gone-card,", 1)
                    body = ("\n".join(lines + [extra]) + "\n").encode()
                dst.writestr(n, body)
        from oikonome.sync import restore
        fresh = make_db()
        self.addCleanup(fresh.close)
        out = restore.restore_zip(fresh, buf.getvalue())
        rows = {r["token"]: r for r in fresh.execute(
            "SELECT * FROM card_users")}
        rob, avy = _token(c, ROBIN), _token(c, AVERY)
        self.assertEqual(set(rows), {rob, avy})
        self.assertIsNone(rows[rob]["member_id"])
        self.assertIsNone(rows[rob]["named_at"])
        self.assertEqual(str(rows[avy]["member_id"]), self.alex)
        notes = " · ".join(str(n) for n in out.get("_notes", []))
        self.assertIn("1 card user to name again", notes)
        self.assertEqual(fresh.execute(
            "SELECT count(*) AS n FROM card_users WHERE account_id = "
            "'gone-card'").fetchone()["n"], 0)


class ACopyOfAnotherHousehold(_Household):
    def test_card_users_from_another_copy_are_listed_and_said_so(self):
        from oikonome.sync import export, restore
        c = self.conn
        _feed(c, [("ac-1", self.last, 9.0, "INVENTED CAFE", ROBIN)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        data = export.build_zip(c)
        fresh = make_db()
        self.addCleanup(fresh.close)
        base.txn_id_secret(fresh, create=True)
        out = restore.restore_zip(fresh, data)
        notes = " · ".join(str(n) for n in out.get("_notes", []))
        self.assertIn("1 card user came from another copy — name them "
                      "again when they reappear", notes)
        people.add(fresh, "Robin")
        listed = people.card_user_states(fresh)
        self.assertEqual(len(listed), 1)
        self.assertIn("(from another copy", listed[0]["label"])
        # a restore of the household's own backup says nothing of it
        out = restore.restore_zip(c, data)
        self.assertNotIn("another copy", " · ".join(
            str(n) for n in out.get("_notes", [])))

    def test_a_restore_that_brings_an_earlier_card_user_says_the_letters_moved(self):
        from oikonome.sync import export, restore
        c = self.conn
        _feed(c, [("lr-1", self.last, 9.0, "INVENTED CAFE", ROBIN),
                  ("lr-2", self.last, 7.0, "INVENTED CAFE", AVERY)])
        early = dt.datetime(2024, 1, 2, tzinfo=dt.timezone.utc)
        c.execute("UPDATE card_users SET first_seen = %s WHERE token = %s",
                  (early, _token(c, AVERY)))
        data = export.build_zip(c)
        c.execute("DELETE FROM card_users WHERE token = %s",
                  (_token(c, AVERY),))
        self.assertEqual([r["letter"] for r in people.card_user_states(c)],
                         ["A"])
        out = restore.restore_zip(c, data)
        self.assertIn("card user letters on Test Card were renumbered",
                      [str(n) for n in out.get("_notes", [])])
        out = restore.restore_zip(c, data)
        self.assertNotIn("card user letters on Test Card were renumbered",
                         [str(n) for n in out.get("_notes", [])])


class DeletingKeepsNothingBehind(_Household):
    def test_deleting_an_account_or_a_household_with_card_users_and_roles_succeeds(self):
        from oikonome.db import tenancy
        from .util import TEST_DB, _admin_dsn
        c = self.conn
        _feed(c, [("dl-1", self.last, 9.0, "INVENTED CAFE", ROBIN)])
        _name(self.c, "card", _token(c, ROBIN), self.sam)
        people.set_roles(c, self.alex, self.sam)
        base.purge_account_data(c, "card")
        self.assertEqual(c.execute("SELECT count(*) AS n FROM card_users"
                                   ).fetchone()["n"], 0)
        _feed(c, [("dl-2", self.last, 9.0, "INVENTED CAFE", ROBIN)],
              account="chk")
        tid = c.execute("SELECT current_setting('app.tenant_id') AS t"
                        ).fetchone()["t"]
        admin = tenancy.admin_connect(_admin_dsn(TEST_DB))
        try:
            with admin.transaction():
                tenancy.delete_tenant_rows(admin, tid)
            self.assertEqual(admin.execute(
                "SELECT count(*) AS n FROM card_users WHERE tenant_id = %s",
                (tid,)).fetchone()["n"], 0)
        finally:
            admin.close()


if __name__ == "__main__":
    unittest.main()
