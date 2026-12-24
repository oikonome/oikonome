"""Which payee a charge belongs to, when the bank's own name is doubted.

A settled charge can arrive filed under a payee it was not paid to: the
bank's line already says the wrong name and the feed resolves an entity
for it, which outranks every reading of a bank line. Nothing the ledger
holds can prove which side is right, so a person is asked, and their
answer is one row in `payee_answers`, keyed by the charge.

The answer "it is the other payee" changes the charge's IDENTITY KEY: the
chosen payee's key goes into `merchant_name` and the feed's name moves to
`merchant_name_set_aside` (merchant_sql.PINNED). That is the mechanism an
overruled name already uses, so rename, merge, undo, display, search and
category rules treat the charge as an ordinary charge of that payee
without learning anything. The rule, the stored form and what ends an
answer: specs/payee-answers.md.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging

from . import categories, merchant_identity, merchant_sql
from .compat import as_date, as_dict

log = logging.getLogger(__name__)

# An answer HOLDS while the row still carries the two strings it was
# answered under. `a` is payee_answers, `t` the charge.
_HOLDS = (f"(a.bank_line IS NOT DISTINCT FROM t.name"
          f" AND a.feed_name IS NOT DISTINCT FROM {merchant_sql.FEED_NAME})")


# What `category_source` says on a row whose category a merchant's rule
# wrote (llm_categorize.apply).
_RULE_SOURCES = ("rule_user", "rule_llm", "rule_model", "rule_seed", "rule")


def _mx_categories(conn, ids) -> dict:
    """{id: (primary, detailed)} MX's own category for the charges of `ids`
    a merchant's rule filed. MX has no column of its own for it: the names
    it sent stay in raw, and the sync's own reading of them is what the row
    was first stored with. A charge MX named nothing for is absent."""
    from ..sync import mx
    out = {}
    for r in conn.execute(
            """SELECT id, amount, name, raw ->> 'category' AS cat,
                      raw ->> 'top_level_category' AS top
                 FROM transactions
                WHERE id = ANY(%s) AND starts_with(id, 'mx:')
                  AND category_source = ANY(%s)""",
            (ids, list(_RULE_SOURCES))).fetchall():
        own = mx._category(r["cat"], r["top"], r["amount"], r["name"])
        if own[0]:
            out[r["id"]] = own
    return out


def _key_merchants(conn, keys) -> dict:
    """{key: the live merchant its alias names}, for the keys that have
    one. A key with no alias, or whose alias names no merchant any more, is
    absent: nothing here ever mints a merchant for a key."""
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        return {}
    alias = {r["raw_merchant"]: r["merchant_id"] for r in conn.execute(
        "SELECT raw_merchant, merchant_id FROM merchant_canonical"
        " WHERE raw_merchant = ANY(%s) AND merchant_id IS NOT NULL",
        (keys,)).fetchall()}
    live = merchant_identity._survivors(conn, alias.values())
    return {k: live[m] for k, m in alias.items() if live.get(m) is not None}


def apply(conn, txn_ids=None) -> dict:
    """Make rows agree with `payee_answers`, both ways.

    A holding `other` answer whose row is not pinned: the row is pinned
    and filed under the merchant the key's alias names. Where the key has
    no alias with a live merchant the row is left alone and counted
    (`unfiled`): the next run tries again, and no merchant is minted. A
    pinned row with no holding `other` answer for its key: the feed's name
    goes back and the row is resolved afresh.

    `txn_ids` limits the pass to those rows (a sync, the answer door);
    None is the household's whole ledger. Idempotent. Under the
    household's identity lock, and no other: the store matcher's tables
    are never written here, only the store's stamp on the row itself."""
    stats = {"pinned": 0, "unpinned": 0, "unfiled": 0}
    if txn_ids is not None:
        txn_ids = list(dict.fromkeys(txn_ids))
        if not txn_ids:
            return stats
    scope = "" if txn_ids is None else " AND t.id = ANY(%s)"
    args = [] if txn_ids is None else [txn_ids]
    with conn.transaction():
        merchant_identity._lock_identity(conn)
        # A pinned row whose key no holding `other` answer vouches for:
        # the answer was changed, replaced or deleted, or the shape is a
        # stray. The feed's name goes back first, so a
        # row whose answer now offers another key is pinned again below.
        back = [r["id"] for r in conn.execute(
            f"""SELECT t.id FROM transactions t
                 WHERE {merchant_sql.PINNED}{scope}
                   AND NOT EXISTS (
                       SELECT 1 FROM payee_answers a
                        WHERE a.txn_id = t.id AND a.verdict = 'other'
                          AND a.payee_key = t.merchant_name
                          AND {_HOLDS})
                 ORDER BY t.id FOR UPDATE OF t""", args).fetchall()]
        if back:
            mx_own = _mx_categories(conn, back)
            # A category the chosen payee's rule wrote leaves with the
            # payee: the feed's own category goes back, and the rules of
            # the payee the row returns to decide from there (the door and
            # the pass after a sync apply them). A category a person set on
            # the charge is another column and is not touched, nor is one
            # no merchant rule wrote. A row the feed gave no category has
            # nothing to go back to: it keeps the rule's category and its
            # source, so it never reads as the feed's own.
            conn.execute(
                """UPDATE transactions
                      SET merchant_name = merchant_name_set_aside,
                          merchant_name_set_aside = NULL,
                          merchant_id = NULL,
                          category_primary = CASE
                              WHEN category_source = ANY(%s) THEN COALESCE(
                                  category_plaid,
                                  raw #>> '{personal_finance_category,primary}',
                                  category_primary)
                              ELSE category_primary END,
                          category_source = CASE
                              WHEN category_source = ANY(%s)
                               AND COALESCE(
                                  category_plaid,
                                  raw #>> '{personal_finance_category,primary}'
                               ) IS NOT NULL THEN NULL
                              ELSE category_source END
                    WHERE id = ANY(%s)""",
                (list(_RULE_SOURCES), list(_RULE_SOURCES), back))
            for tid, (primary, detailed) in mx_own.items():
                conn.execute(
                    "UPDATE transactions SET category_primary = %s,"
                    " category_detailed = %s, category_source = 'import'"
                    " WHERE id = %s", (primary, detailed, tid))
        want = conn.execute(
            f"""SELECT t.id, a.payee_key
                  FROM payee_answers a
                  JOIN transactions t ON t.id = a.txn_id
                 WHERE a.verdict = 'other' AND {_HOLDS}
                   AND {merchant_sql.NOT_PINNED}
                   AND {merchant_sql.FEED_NAME} IS NOT NULL
                   AND t.merchant_outlet IS NULL
                   AND t.removed = 0{scope}
                 ORDER BY t.id FOR UPDATE OF t""", args).fetchall()
        homes = _key_merchants(conn, [r["payee_key"] for r in want])
        pinned = set()
        for r in want:
            mid = homes.get(r["payee_key"])
            if mid is None:
                stats["unfiled"] += 1
                continue
            conn.execute(
                """UPDATE transactions
                      SET merchant_name_set_aside = COALESCE(
                              merchant_name_set_aside, merchant_name),
                          merchant_name = %s,
                          merchant_id = %s,
                          category_override = CASE
                              WHEN override_source = ANY(%s) THEN NULL
                              ELSE category_override END,
                          override_source = CASE
                              WHEN override_source = ANY(%s) THEN NULL
                              ELSE override_source END
                    WHERE id = %s""",
                (r["payee_key"], mid, list(categories.STORE_SOURCES),
                 list(categories.STORE_SOURCES), r["id"]))
            pinned.add(r["id"])
        stats["pinned"] = len(pinned)
        loose = [i for i in back if i not in pinned]
        stats["unpinned"] = len(loose)
        if loose:
            merchant_identity.resolve(conn, txn_ids=loose,
                                      only_unresolved=False)
    if stats["unfiled"]:
        log.info("payee answers: %d charge(s) wait for their payee's "
                 "merchant", stats["unfiled"])
    return stats


def apply_answered(conn) -> dict | None:
    """`apply` over every charge that carries an answer: the catch-up the
    pass after each sync opens with, before any store is matched.

    An answer can reach a row with no pin written beside it: a charge the
    feed re-issued under a new id takes the answer inside a transaction
    that holds the people lock, where the identity lock may not be asked
    for. This is where that row is filed under its payee, within the same
    sync, and where an answer whose payee had no merchant yet is tried
    again. Only when no transaction is open, for the same lock order;
    None when one is, or when the household has no answers."""
    from psycopg.pq import TransactionStatus
    if conn.info.transaction_status != TransactionStatus.IDLE:
        return None
    ids = [r["txn_id"] for r in conn.execute(
        "SELECT txn_id FROM payee_answers").fetchall()]
    return apply(conn, txn_ids=ids) if ids else None


# ---- the rule ---------------------------------------------------------------

# How far back a charge is asked about. A lapsed answer of the charge's
# own is asked again whatever its age (see `asks`).
WINDOW_DAYS = 180
# How many payee alerts a household is shown at once, newest first. The
# cap is on alerts only: `asks`, `state` and the answer door judge the
# rule uncapped.
ALERT_CAP = 3
# How many "the bank is right" answers silence a pair, per rule.
_SILENCE_AFTER = 2
# The categories the store matcher leaves alone, for its reason: a
# transfer or a loan payment has no payee to doubt.
_NOT_A_PURCHASE = ("TRANSFER_IN", "TRANSFER_OUT", "LOAN_PAYMENTS")
# What the feed may call a payee whose charges are asked about.
_BANK_PAYEE_KINDS = ("merchant", "marketplace")


def questions_on(conn) -> bool:
    """Whether this household is asked payee questions at all. The setting
    `payee_questions` has no control in Settings; absent means on, and an
    operator can turn it off (`"off"`)."""
    row = conn.execute(
        "SELECT config ->> 'payee_questions' AS v FROM tenant_settings"
    ).fetchone()
    return not (row and row["v"] == "off")


def fingerprint(txn_id, bank_line, feed_name, key, verdict) -> str:
    """Sixteen hex characters over what an answer would be about: the
    charge, the two strings it carries, the key on offer and the verdict
    already stored (or none). A tab that read anything else is stale."""
    h = hashlib.sha256()
    for part in (txn_id, bank_line, feed_name, key, verdict):
        h.update(b"\x00" if part is None else str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def _share_a_word(a: str, b: str) -> bool:
    """Do two bank lines share an alphabetic word of three letters or
    more, under either reading of an apostrophe?"""
    def words(s):
        return {w for w in merchant_identity._descriptor_words(s)
                if len(w) >= 3 and w.isalpha()}
    return bool(words(a) & words(b))


# The base conditions on the charge itself, shared by both rules. `t` is
# the charge, `acc` its account; one placeholder, the shadow accounts.
_BASE = f"""t.pending = 0 AND t.removed = 0 AND t.amount > 0
       AND NOT (t.account_id = ANY(%s))
       AND COALESCE(acc.type, '') <> 'investment'
       AND COALESCE(acc.subtype, '') <> 'crypto'
       AND COALESCE(t.category_primary, '') NOT IN
           ({", ".join(f"'{c}'" for c in _NOT_A_PURCHASE)})
       AND t.merchant_outlet IS NULL
       AND {merchant_sql.FEED_NAME} IS NOT NULL"""
_ROW = f"""t.id, t.account_id, t.date, t.amount, t.name AS bank_line,
           {merchant_sql.FEED_NAME} AS feed_name, t.merchant_id,
           a.verdict, a.payee_key, a.rule AS answer_rule,
           (a.txn_id IS NOT NULL AND {_HOLDS}) AS holds"""
_FROM = """FROM transactions t
           LEFT JOIN accounts acc ON acc.id = t.account_id
           LEFT JOIN payee_answers a ON a.txn_id = t.id"""
# The charge's linked hold, as both rules read it: on the same account,
# of the same amount, with no outlet. Its own merchant_id is never read
# (a hold is a removed row and may have lost it); its payee is the
# merchant its key's alias names.
_HOLD = f"""JOIN transactions p ON p.id = t.pending_transaction_id
                AND p.id <> t.id AND p.account_id = t.account_id
                AND p.pending = 1 AND p.merchant_outlet IS NULL
                AND abs(p.amount - t.amount) < 0.005
           LEFT JOIN merchant_canonical hc
                  ON hc.raw_merchant = {merchant_sql.raw_key("p")}"""
_HOLD_COLS = """p.name AS hold_line, p.merchant_name AS hold_feed,
                hc.merchant_id AS hold_mid"""


class _Merchants:
    """The merchants a pass names, read once: survivor, name, kind and
    entity per id, and the live merchant each identity key answers to."""

    def __init__(self, conn):
        self.conn = conn
        self._live: dict = {}
        self._facts: dict = {}
        self._keys: dict = {}

    def load(self, mids=(), keys=()):
        mids = [m for m in set(mids) if m is not None and m not in self._live]
        keys = [k for k in set(keys) if k and k not in self._keys]
        if keys:
            got = {r["raw_merchant"]: r["merchant_id"]
                   for r in self.conn.execute(
                       "SELECT raw_merchant, merchant_id"
                       "  FROM merchant_canonical"
                       " WHERE raw_merchant = ANY(%s)"
                       "   AND merchant_id IS NOT NULL", (keys,)).fetchall()}
            for k in keys:
                self._keys[k] = got.get(k)
            mids += [m for m in got.values() if m not in self._live]
        if mids:
            self._live.update(merchant_identity._survivors(self.conn, mids))
            want = [m for m in set(self._live.values())
                    if m is not None and m not in self._facts]
            if want:
                for r in self.conn.execute(
                        "SELECT id, name, kind, plaid_entity_id"
                        "  FROM merchants WHERE id = ANY(%s)",
                        (want,)).fetchall():
                    self._facts[r["id"]] = r

    def live(self, mid):
        """The surviving merchant's row for an id, or None."""
        return self._facts.get(self._live.get(mid)) if mid is not None else None

    def of_key(self, key):
        """The live merchant an identity key's alias names, or None."""
        return self.live(self._keys.get(key))


def _kind(m) -> str:
    return (m["kind"] or "merchant") if m is not None else ""


def _hold_payee(names: _Merchants, r):
    """The payee a charge's hold names: the live merchant the hold's key
    answers to, when the hold's own line names it. None is every doubt."""
    h = names.live(r["hold_mid"])
    if h is None or not merchant_identity._descriptor_names(
            r["hold_line"] or "", h["name"]):
        return None
    return h


def _stable_keys(conn, mids) -> dict:
    """{merchant id: the key most of its own live, feed-named, unpinned
    rows carry} (most rows, then the lowest string). A hold line carries a
    per-authorization code; this is the string the payee's charges are
    keyed on month after month.

    Only a key whose alias names that merchant: an answer is filed by the
    alias, and a name the feed gave a second entity since answers to that
    one while the first one's charges stay where they are."""
    out: dict = {}
    mids = list({m for m in mids if m is not None})
    if not mids:
        return out
    rows = conn.execute(
            f"""SELECT t.merchant_id AS mid, t.merchant_name AS key,
                       count(*) AS n
                  FROM transactions t
                 WHERE t.merchant_id = ANY(%s) AND t.removed = 0
                   AND t.merchant_name IS NOT NULL
                   AND t.merchant_outlet IS NULL
                   AND {merchant_sql.NOT_PINNED}
                 GROUP BY 1, 2
                 ORDER BY 1, 3 DESC, t.merchant_name COLLATE "C"
             """, (mids,)).fetchall()
    homes = _key_merchants(conn, [r["key"] for r in rows])
    for r in rows:
        if homes.get(r["key"]) == r["mid"]:
            out.setdefault(r["mid"], r["key"])
    return out


def _silenced(conn, names: _Merchants) -> set:
    """The (rule, account, bank line, payee) pairs the household has twice
    called right. Counted over the stored answers as they stand, one per
    charge still on the ledger, holding or not; the payee is the surviving merchant the
    answer's key names, so two keys of one payee are one pair."""
    rows = conn.execute(
        """SELECT a.rule, o.account_id, a.bank_line, a.payee_key
             FROM payee_answers a
             JOIN transactions o ON o.id = a.txn_id
            WHERE a.verdict = 'bank' AND o.removed = 0""").fetchall()
    if len(rows) < _SILENCE_AFTER:
        return set()
    names.load(keys=[r["payee_key"] for r in rows])
    counts: dict = {}
    for r in rows:
        pair = (r["rule"], r["account_id"], r["bank_line"],
                _payee_id(names, r["payee_key"]))
        counts[pair] = counts.get(pair, 0) + 1
    return {p for p, n in counts.items() if n >= _SILENCE_AFTER}


def _payee_id(names: _Merchants, key):
    """What a pair is counted under: the merchant a key answers to, or the
    key itself where no merchant answers to it yet."""
    m = names.of_key(key)
    return ("merchant", m["id"]) if m is not None else ("key", key)


def asks(conn, today, *, txn_ids=None) -> list[dict]:
    """The settled charges a person is asked "which payee is this?" about.

    Read time; nothing is stored. Each item is {txn_id, rule, bank_payee,
    offered_payee, offered_key, bank_line, feed_name, date, amount,
    account_id, fp}, newest first. `txn_ids` limits the answer to those
    charges; the rule is judged the same either way, and never capped.
    The rule in full: specs/payee-answers.md."""
    if txn_ids is not None:
        txn_ids = list(dict.fromkeys(txn_ids))
        if not txn_ids:
            return []
    if not questions_on(conn):
        return []
    from . import links
    shadows = links.shadow_ids(conn)
    since = as_date(today) - dt.timedelta(days=WINDOW_DAYS)
    scope = "" if txn_ids is None else " AND t.id = ANY(%s)"
    scope_args = [] if txn_ids is None else [txn_ids]
    names = _Merchants(conn)
    out: dict = {}

    def offer(r, rule, key, bank, payee):
        out[r["id"]] = {
            "txn_id": r["id"], "rule": rule, "bank_payee": bank,
            "offered_payee": payee, "offered_key": key,
            "bank_line": r["bank_line"], "feed_name": r["feed_name"],
            "date": as_date(r["date"]), "amount": float(r["amount"]),
            "account_id": r["account_id"],
            "fp": fingerprint(r["id"], r["bank_line"], r["feed_name"], key,
                              r["verdict"])}

    def bank_payee(r):
        """The merchant a charge is filed under, when the feed's entity
        stands behind it and it is a kind of payee that is asked about."""
        t = names.live(r["merchant_id"])
        if (t is None or t["plaid_entity_id"] is None
                or _kind(t) not in _BANK_PAYEE_KINDS):
            return None
        return t

    # ---- the hold disagrees ---------------------------------------------
    held = conn.execute(
        f"""SELECT {_ROW}, {_HOLD_COLS}
              {_FROM} {_HOLD}
             WHERE {_BASE} AND t.date >= %s
               AND t.merchant_id IS NOT NULL AND hc.merchant_id IS NOT NULL
               AND hc.merchant_id <> t.merchant_id{scope}""",
        [shadows, since, *scope_args]).fetchall()
    held = [r for r in held if not r["holds"]]
    names.load(mids=[m for r in held
                     for m in (r["merchant_id"], r["hold_mid"])])
    first = []
    for r in held:
        t, h = bank_payee(r), _hold_payee(names, r)
        if t is None or h is None or h["id"] == t["id"] \
                or _kind(h) != "merchant":
            continue
        if (merchant_identity._related(t["name"], h["name"])
                or merchant_identity._reads_as(r["bank_line"] or "", h["name"])
                or merchant_identity._reads_as(r["hold_line"] or "", t["name"])
                or _share_a_word(r["bank_line"] or "", r["hold_line"] or "")):
            continue
        first.append((r, t, h))
    stable = _stable_keys(conn, [h["id"] for _r, _t, h in first])
    silenced = None
    for r, t, h in first:
        key = (stable.get(h["id"]) or r["hold_feed"] or r["hold_line"])
        if silenced is None:
            silenced = _silenced(conn, names)
        if ("hold", r["account_id"], r["bank_line"],
                ("merchant", h["id"])) in silenced:
            continue
        offer(r, "hold", key, t["name"], h["name"])

    # ---- the household already corrected this line on this account ------
    said = conn.execute(
        """SELECT a.txn_id, a.payee_key, a.bank_line, a.feed_name,
                  a.answered_at, o.account_id
             FROM payee_answers a
             JOIN transactions o ON o.id = a.txn_id
            WHERE a.verdict = 'other' AND o.removed = 0
            ORDER BY a.answered_at DESC, a.txn_id""").fetchall()
    if not said:
        return _newest_first(out)
    # the latest answer per (account, line, feed name)
    corrected: dict = {}
    for a in said:
        corrected.setdefault((a["account_id"], a["bank_line"],
                              a["feed_name"]), a)
    lines = list({k[1] for k in corrected if k[1] is not None})
    again = conn.execute(
        f"""SELECT {_ROW}, {_HOLD_COLS}
              {_FROM}
              LEFT {_HOLD}
             WHERE {_BASE}
               AND ((t.date >= %s AND t.name = ANY(%s))
                    OR (a.txn_id IS NOT NULL AND a.verdict = 'other')){scope}""",
        [shadows, since, lines, *scope_args]).fetchall()
    again = [r for r in again if not r["holds"] and r["id"] not in out]
    names.load(mids=[m for r in again
                     for m in (r["merchant_id"], r["hold_mid"])],
               keys=[a["payee_key"] for a in said])
    if silenced is None:
        silenced = _silenced(conn, names)
    for r in again:
        t = names.live(r["merchant_id"])
        if r["verdict"] == "other":
            # its own answer lapsed: asked again with the same payee,
            # whatever its age and whether or not an entity stands behind
            # the merchant it is filed under now
            key = r["payee_key"]
            home = names.of_key(key)
            if home is not None and t is not None and home["id"] == t["id"]:
                continue
            bank = t["name"] if t is not None else r["feed_name"]
        else:
            if as_date(r["date"]) < since:
                continue
            a = corrected.get((r["account_id"], r["bank_line"],
                               r["feed_name"]))
            if a is None or a["txn_id"] == r["id"]:
                continue
            t = bank_payee(r)
            if t is None:
                continue
            # a hold of its own that agrees with the bank is evidence for
            # the bank
            h = _hold_payee(names, r) if r["hold_line"] is not None else None
            if h is not None and h["id"] == t["id"]:
                continue
            key, bank = a["payee_key"], t["name"]
            home = names.of_key(key)
            if home is not None and home["id"] == t["id"]:
                continue
        if ("repeat", r["account_id"], r["bank_line"],
                _payee_id(names, key)) in silenced:
            continue
        offer(r, "repeat", key, bank, home["name"] if home is not None else key)
    return _newest_first(out)


def _newest_first(found: dict) -> list[dict]:
    return sorted(found.values(),
                  key=lambda q: (q["date"], q["txn_id"]), reverse=True)


def state(conn, txn_ids, *, today=None) -> dict:
    """{txn_id: payee_check} for these charges: what a client prints.

    None for a charge with neither a question nor a holding answer, else
    {state, rule, bank_payee, offered_payee, fp} with `state` one of
    "ask", "other", "bank". `fp` is what the answer door takes back; it is
    None on an answered charge of a household whose questions are off,
    where the answer shows and cannot be changed."""
    txn_ids = list(dict.fromkeys(txn_ids))
    out: dict = dict.fromkeys(txn_ids)
    if not txn_ids:
        return out
    if today is None:
        today = _household_today(conn)
    for q in asks(conn, today, txn_ids=txn_ids):
        out[q["txn_id"]] = {
            "state": "ask", "rule": q["rule"], "bank_payee": q["bank_payee"],
            "offered_payee": q["offered_payee"], "fp": q["fp"]}
    answered = conn.execute(
        f"""SELECT t.id, t.name AS bank_line,
                   {merchant_sql.FEED_NAME} AS feed_name, t.merchant_id,
                   a.verdict, a.payee_key, a.rule
              FROM payee_answers a
              JOIN transactions t ON t.id = a.txn_id
             WHERE a.txn_id = ANY(%s) AND {_HOLDS}
               AND t.pending = 0 AND t.removed = 0""", (txn_ids,)).fetchall()
    if not answered:
        return out
    on = questions_on(conn)
    names = _Merchants(conn)
    names.load(mids=[r["merchant_id"] for r in answered],
               keys=[k for r in answered
                     for k in (r["payee_key"], r["feed_name"])])
    for r in answered:
        offered = names.of_key(r["payee_key"])
        if r["verdict"] == "other":
            # the charge is filed under the chosen payee now; the bank's
            # payee is whoever the feed's own name answers to
            bank = names.of_key(r["feed_name"])
        else:
            bank = names.live(r["merchant_id"])
        out[r["id"]] = {
            "state": r["verdict"], "rule": r["rule"],
            "bank_payee": bank["name"] if bank is not None else r["feed_name"],
            "offered_payee": (offered["name"] if offered is not None
                              else r["payee_key"]),
            "fp": (fingerprint(r["id"], r["bank_line"], r["feed_name"],
                               r["payee_key"], r["verdict"]) if on else None)}
    return out


def _household_today(conn):
    """Today as the household reads it (its own time zone)."""
    from .. import localtime
    row = conn.execute("SELECT config FROM tenant_settings").fetchone()
    return localtime.now_local(as_dict(row["config"]) if row else {}).date()


# ---- answering -------------------------------------------------------------

class Changed(Exception):
    """The charge is not as the client read it. `state` is what it is now
    (None when there is nothing to answer any more)."""

    def __init__(self, state):
        super().__init__("this charge changed since it was opened")
        self.state = state


class QuestionsOff(Exception):
    """The household's questions are off: no new answer is taken here."""


def answer(conn, txn_id, verdict, fp, *, today=None) -> dict:
    """Record a person's answer for one charge and make the row agree.

    The only writer of `payee_answers` besides a restore. The caller holds
    a transaction and the household's identity lock (the door takes the
    bounded one); the row is locked here, the charge is judged again, and
    `fp` (what the client read) is compared with what is true now.

    Returns {changed, verdict, payee, bank_payee, offered_payee,
    payee_check, asked}. `changed` is False when the stored answer already
    is this verdict: nothing is written, whatever `fp` says. `asked` is
    the open question this answer closed (the item of `asks` as it stood
    before the write), None when it closed none: a repeated answer, or a
    holding answer changed to the other verdict. Raises
    LookupError for a charge that is not on the ledger, ValueError for a
    pending one, `Changed` when `fp` is not the current one or the charge
    is neither asked about nor answered (any more), `QuestionsOff` when
    the household's questions are off. The client never names a
    payee: the key stored is the one the server offered."""
    if verdict not in ("other", "bank"):
        raise ValueError("verdict must be other or bank")
    if today is None:
        today = _household_today(conn)
    row = conn.execute(
        f"""SELECT t.id, t.pending, t.removed, t.name AS bank_line,
                   {merchant_sql.FEED_NAME} AS feed_name
              FROM transactions t WHERE t.id = %s FOR UPDATE OF t""",
        (txn_id,)).fetchone()
    if row is None or row["removed"]:
        raise LookupError("transaction not found")
    if row["pending"]:
        raise ValueError("a pending charge cannot be answered")
    stored = conn.execute(
        f"""SELECT a.verdict, a.payee_key, a.rule, {_HOLDS} AS holds
              FROM payee_answers a
              JOIN transactions t ON t.id = a.txn_id
             WHERE a.txn_id = %s""", (txn_id,)).fetchone()
    holding = stored if stored is not None and stored["holds"] else None
    cur = state(conn, [txn_id], today=today)[txn_id]

    def result(changed: bool, now, asked=None) -> dict:
        r = conn.execute(
            """SELECT m.name FROM transactions t
                 LEFT JOIN merchants m ON m.id = t.merchant_id
                WHERE t.id = %s""", (txn_id,)).fetchone()
        return {"changed": changed, "verdict": verdict,
                "payee": r["name"] if r else None,
                "bank_payee": (now or {}).get("bank_payee"),
                "offered_payee": (now or {}).get("offered_payee"),
                "payee_check": now, "asked": asked}

    if holding is not None and holding["verdict"] == verdict:
        # nothing to write; the row is still made to agree, so an answer
        # that arrived on it without its pin (a re-issued charge) is not
        # left waiting for the next pass
        apply(conn, txn_ids=[txn_id])
        return result(False, cur)
    if not questions_on(conn):
        raise QuestionsOff("answer this where the household's questions are on")
    if cur is None:
        # asked when the client read it, and not any more: the pair was
        # silenced or its payees merged by another answer. Told as a change,
        # so the client takes the question off the row.
        raise Changed(None)
    if not fp or cur["fp"] != fp:
        raise Changed(cur)
    asked = None
    if holding is not None:
        key, rule = holding["payee_key"], holding["rule"]
    else:
        q = asks(conn, today, txn_ids=[txn_id])
        if not q:
            raise Changed(cur)
        asked = q[0]
        key, rule = asked["offered_key"], asked["rule"]
    conn.execute(
        """INSERT INTO payee_answers
               (txn_id, verdict, payee_key, bank_line, feed_name, rule)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (tenant_id, txn_id) DO UPDATE SET
               verdict = EXCLUDED.verdict, payee_key = EXCLUDED.payee_key,
               bank_line = EXCLUDED.bank_line, feed_name = EXCLUDED.feed_name,
               rule = EXCLUDED.rule, answered_at = now()""",
        (txn_id, verdict, key, row["bank_line"], row["feed_name"], rule))
    apply(conn, txn_ids=[txn_id])
    out = result(True, state(conn, [txn_id], today=today)[txn_id], asked)
    if out["payee"]:
        # the payee's category rule decides now, by the guard every rule
        # passes; a category the person set on the charge is not touched
        from . import llm_categorize
        llm_categorize.apply(conn, canons=[out["payee"]])
    return out


def settle_alert(conn, asked: dict | None) -> bool:
    """Clear the alert of the one question an answer just closed (`asked`,
    from `answer`), so the alert list is right on its next read and not
    only after the next Today build. Only that charge's line: the words
    the alert was logged in are `alerts.payee_line` of the question as it
    stood, and no other payee alert is touched.

    Called once the answer's transaction has committed, never inside it,
    and holding no other lock. That is what makes the stamp sound: a
    Today build that read the ledger before the commit began reading
    before this clearance, so it lands as the older view and cannot raise
    the line back; one that begins after it reads the answer. The alerts
    lock is therefore taken alone, after the identity lock and the row
    are released, and cannot be part of a cycle with the Today writer,
    which takes it while touching the alert log only.

    Best effort: the answer is already stored and must not be reported
    as failed over its alert; a line left lit is cleared by the next
    Today build, as before."""
    if not asked:
        return False
    from . import alerts
    try:
        return alerts.retire_line(conn, "payee", alerts.payee_line(asked)) > 0
    except Exception as e:                                 # noqa: BLE001
        log.warning("payee: could not clear the answered question's "
                    "alert: %s", e)
        return False
