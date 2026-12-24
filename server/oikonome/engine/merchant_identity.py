"""The ONE owner of merchant identity: which merchant a transaction belongs to.

A merchant is a row in `merchants` (migration 097) — Plaid's stable entity
id, a display name, a logo, a website, a kind — and every transaction
carries `merchant_id`. Identity is RESOLVED ONCE, here, and READ by joining
the id; no consumer keys on a raw string. Re-deriving the display name from
the descriptor at read time — in a dozen places, each with its own idea of
the key — is what makes one row show different names on different
screens.

Precedence, highest first:

  1. a person's rename/merge — merchant_canonical rows with method='manual'
     (their canonical is the name they chose; it outranks everything and
     survives every sync);
  2. Plaid's own resolution — the identity counterparty (highest-confidence
     counterparty that HAS an entity id and is a merchant / marketplace /
     delivery service / income source), else `merchant_entity_id`. A
     payment app or terminal in front of the merchant is context ("via
     PayPal"), not identity; a lone financial institution IS the identity
     (transfers);
  3. an LLM merge (method='llm') — a reviewed raw → name map;
  4. the layer-1 string clean (merchant_dedup.canonical_merchant) — the
     fallback for history that no aggregator resolved.

A non-Plaid row whose layer-1 name equals an existing merchant's name
(case-insensitively, exactly — never fuzzy) attaches to that merchant, so
years of imported "Northwind Club" rows inherit the aggregator's logo for
it. Fuzzy matching stays with the LLM layer and with people.

`merchant_canonical` is the alias table under all this: (raw key → merchant
id), with `canonical` kept as a mirror of merchants.name so readers that
read the string keep working. The raw key is spelled once, in
merchant_sql.raw_key, and read the same way by every module: the outlet,
else the aggregator's merchant name, else the bank's descriptor.

Raw key → merchant is a FUNCTION, and everything downstream relies on it:
a rename collects a merchant's raw keys and maps them, reconcile_raws
moves rows by key, the split repair reasons about keys. A row filed
against a key it does not carry would be dragged about by renames of a
payee it has nothing to do with — which is why a bank line outranking an
aggregator's name (see `_descriptor_overrules_enrichment`) MOVES that name
to transactions.merchant_name_set_aside rather than leaving a special case
behind. The row then simply has no aggregator name, which every reader
already understands. See specs/merchant-identity.md.

Shadow accounts (the non-primary side of a multi-source link, and hidden
accounts — see engine/links.py) are deliberately NOT excluded anywhere in
this module, which is the opposite of the rule every money aggregate
follows. Nothing here sums or displays a count: identity is a property of
a ROW, and a shadow row is a real row that must carry a correct
merchant_id — its source becomes the primary the moment the current
primary's aggregator fails, and the ledger renders it with no further
resolve pass. Excluding shadows would leave those rows unresolved (blank
merchant, no logo) exactly when they start being shown, and would make the
liveness tests below delete a merchant that shadow rows still point at.
The per-site reasoning is repeated at each query.
"""
from __future__ import annotations

import logging
from typing import NamedTuple

from psycopg.pq import TransactionStatus

from . import merchant_dedup, merchant_sql

log = logging.getLogger(__name__)

# Advisory-lock namespace for merchant identity (arbitrary constant; it is
# the first half of a (space, household) pair, and the two-argument form is
# a lock space of its own, so it can collide with nothing in the
# one-argument space, nor with the other two-argument spaces this codebase
# uses).
_IDENTITY_LOCK_SPACE = 74210094


def _lock_identity(conn) -> None:
    """Serialize merchant-identity writes for one household.

    Two passes over one ledger — the ingest hook for a freshly synced row
    beside the nightly sweep, or two connections syncing one institution —
    run in their own transactions, and under READ COMMITTED neither can see
    a merchant_id the other has written and not yet committed. Every "has
    anything already decided this?" question below then answers "no" in
    both passes, and both mint: two merchants for one payee, permanently,
    because a resolved row is never revisited.

    A lock per decision cannot close that. The question one pass asks is
    about rows the OTHER pass keyed differently — a tidy enrichment string
    against a raw bank descriptor — so there is no single key both would
    take; and a backfill over a whole ledger has tens of thousands of
    distinct keys, which as transaction-scoped locks would exhaust the
    shared lock table. One lock for the household is bounded and covers
    every pair of passes. It is taken before the rows are read, so the
    loser also re-reads, and finds the winner's rows already resolved
    rather than writing over them.

    It is the only advisory lock this module takes — _create's
    serialisation of a name-only mint included — so the number of locks a
    pass holds does not grow with the names it mints, and there is no
    second kind of lock to take in the wrong order.
    """
    conn.execute(
        "SELECT pg_advisory_xact_lock(%s, hashtext("
        "    coalesce(current_setting('app.tenant_id', true), '')))",
        (_IDENTITY_LOCK_SPACE,))


# The same lock in SHARED mode, as an expression for the statement that
# writes a feed's row: syncs write beside each other, and none while a
# rename, a merge or an undo (which hold it exclusively) reads the rows and
# moves them. Held for that one statement by a sync that commits row by row.
# A transaction that will resolve what it writes takes the exclusive lock
# before its first row instead (before_feed): two that held this one and
# then asked for that would wait on each other.
SHARED_IDENTITY_LOCK = (
    f"pg_advisory_xact_lock_shared({_IDENTITY_LOCK_SPACE}, hashtext("
    "coalesce(current_setting('app.tenant_id', true), '')))")


def lock_identity_for_request(conn) -> None:
    """`_lock_identity` for a person's request (the merchant rename, merge
    and undo doors): the same lock, waited on at most the request bound,
    then LockNotAvailable — answered 503 "busy" — so a door behind a
    restore, which holds this lock for minutes, never pins a pooled
    connection. Workers, syncs and the restore keep the unbounded wait."""
    from ..sync.reanchor import bounded_lock_wait
    with bounded_lock_wait(conn):
        _lock_identity(conn)


# counterparty types that ARE the merchant vs. those that only sit in front
IDENTITY_KINDS = ("merchant", "marketplace", "delivery_service", "income_source")
CONTEXT_KINDS = ("payment_app", "payment_terminal")
_CONF_RANK = {"VERY_HIGH": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "UNKNOWN": 0}


# an entity id is an opaque token of a few dozen characters
_ENTITY_ID_MAX = 128


def _str_field(d: dict, key: str, max_len: int = 2048) -> str | None:
    """A text field of a raw record, or None when it is missing or is not
    text. The record may come from a restored archive rather than the
    aggregator, and a number or a list where a string belongs would
    otherwise crash every reader of it — the nightly pass included, on
    the same row every night."""
    v = d.get(key)
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v[:max_len] if v else None


def _entity_id(d: dict, key: str = "entity_id") -> str | None:
    v = _str_field(d, key, max_len=_ENTITY_ID_MAX + 1)
    return v if v and len(v) <= _ENTITY_ID_MAX else None


# The part of a row's raw that plaid_identity reads, for a pass over many
# rows: a file's rows keep every column of the file, and a ledger's worth of
# those does not fit in the memory the app has.
IDENTITY_KEYS = ("counterparties", "merchant_entity_id", "merchant_name",
                 "name", "logo_url", "website")
IDENTITY_RAW = ("CASE WHEN jsonb_typeof(t.raw) = 'object' THEN "
                "jsonb_build_object(" + ", ".join(
                    f"'{k}', t.raw -> '{k}'" for k in IDENTITY_KEYS)
                + ") END")


def plaid_identity(raw: dict | None) -> dict | None:
    """Pick the identity out of a Plaid transaction's raw record.

    Returns {entity_id, name, kind, logo_url, website, processor} or None
    when Plaid resolved nothing (no entity id anywhere). Every value is a
    string or None whatever the record holds: a field of the wrong type is
    read as absent."""
    if not isinstance(raw, dict):
        return None
    cps = raw.get("counterparties")
    cps = cps if isinstance(cps, list) else []
    best = None
    processor = None
    fin = None
    for c in cps:
        if not isinstance(c, dict):
            continue
        kind = _str_field(c, "type") or "other"
        if kind in CONTEXT_KINDS:
            processor = processor or _str_field(c, "name")
            continue
        if kind == "financial_institution":
            fin = fin or c
            continue
        if not _entity_id(c):
            continue
        if kind not in IDENTITY_KINDS:
            continue
        rank = _CONF_RANK.get(_str_field(c, "confidence_level") or "UNKNOWN",
                              0)
        if best is None or rank > best[0]:
            best = (rank, c)
    if best is not None:
        c = best[1]
        return {"entity_id": _entity_id(c), "name": _str_field(c, "name"),
                "kind": _str_field(c, "type") or "merchant",
                "logo_url": (_str_field(c, "logo_url")
                             or _str_field(raw, "logo_url")),
                "website": (_str_field(c, "website")
                            or _str_field(raw, "website")),
                "processor": processor}
    if _entity_id(raw, "merchant_entity_id"):
        return {"entity_id": _entity_id(raw, "merchant_entity_id"),
                "name": (_str_field(raw, "merchant_name")
                         or _str_field(raw, "name")),
                "kind": "merchant", "logo_url": _str_field(raw, "logo_url"),
                "website": _str_field(raw, "website"), "processor": processor}
    # a lone financial institution is the identity only when Plaid gave no
    # merchant name at all (a card payment, a bank transfer) — a P2P row
    # ("Zelle — Casey Example") names its counterparty and must keep it
    if fin is not None and _entity_id(fin) \
            and not _str_field(raw, "merchant_name"):
        return {"entity_id": _entity_id(fin), "name": _str_field(fin, "name"),
                "kind": "financial_institution",
                "logo_url": _str_field(fin, "logo_url"),
                "website": _str_field(fin, "website"),
                "processor": processor}
    return None


def _find_by_name(conn, name: str):
    row = conn.execute(
        "SELECT id FROM merchants WHERE lower(name) = lower(%s) "
        "AND merged_into IS NULL ORDER BY (plaid_entity_id IS NULL), created_at "
        "LIMIT 1", (name,)).fetchone()
    return row["id"] if row else None


# A merged-away merchant points at its survivor, and a survivor can itself
# be merged later — so `merged_into` is a chain, not a single hop. Follow it
# to the end, bounded, and stop on a repeat: a restored archive can carry a
# cycle (A→B→A), and an unbounded walk would hang the nightly pass.
_MERGE_HOPS = 16


def _survivor(conn, mid):
    """The live merchant at the end of a merged-into chain.

    Returns None when the id names no merchant at all — an alias restored
    from an archive that did not carry its merchant, say. Callers treat
    that as "no id" and resolve by name instead; reading the name off a
    row that isn't there would crash the whole pass."""
    seen: set = set()
    cur = mid
    while cur is not None and cur not in seen:
        seen.add(cur)
        row = conn.execute(
            "SELECT merged_into FROM merchants WHERE id=%s", (cur,)).fetchone()
        if row is None:
            return None
        nxt = row["merged_into"]
        if nxt is None or nxt in seen or len(seen) >= _MERGE_HOPS:
            return cur
        cur = nxt
    return cur


def _survivors(conn, mids) -> dict:
    """{id: _survivor(conn, id)} for every id at once.

    Every chain advances one hop per read, so the reads follow the longest
    chain, not the number of ids. Each id keeps its own `seen` set: where a
    walk stops inside a cycle depends on where it started, and the answer
    must be the single walk's."""
    out: dict = {}
    walks: dict = {}
    for m in set(mids):
        if m is None:
            out[None] = None
        else:
            walks[m] = (m, {m})
    while walks:
        rows = conn.execute(
            "SELECT id, merged_into FROM merchants WHERE id = ANY(%s)",
            (list({cur for cur, _seen in walks.values()}),)).fetchall()
        nxt_of = {r["id"]: r["merged_into"] for r in rows}
        going: dict = {}
        for start, (cur, seen) in walks.items():
            if cur not in nxt_of:
                out[start] = None
                continue
            nxt = nxt_of[cur]
            if nxt is None or nxt in seen or len(seen) >= _MERGE_HOPS:
                out[start] = cur
                continue
            seen.add(nxt)
            going[start] = (nxt, seen)
        walks = going
    return out


def _create(conn, name: str, source: str, *, entity=None, kind="merchant",
            logo=None, website=None):
    # the one door a merchant is minted through: only a person's own name
    # may hold a card number
    if source != "manual":
        name = merchant_dedup.cut_card_numbers(name)
    if entity is None:
        # No unique index guards a name-only merchant, and two importers
        # (a statement upload beside the hourly sync, a restore beside a
        # webhook) can both find nothing and both insert — two rows for one
        # name, the very thing the resolver exists to prevent. Serialise
        # on the household's identity lock and look again under it; the
        # connection is autocommit, so the lock needs its own transaction.
        # It is the household's one lock, not one per name: a create runs
        # inside a resolve pass that commits once at the end, so a lock per
        # name would pile up one lock-table entry per new payee of a large
        # import until that commit, and a big enough import exhausts the
        # server's shared lock table for every household. The callers
        # already hold this lock, so taking it here costs nothing; it
        # covers a caller that does not. Keyed on the household, it never
        # holds up another household minting the same common name.
        with conn.transaction():
            _lock_identity(conn)
            again = _find_by_name(conn, name)
            if again is not None:
                return again
            row = conn.execute(
                """INSERT INTO merchants (name, name_source, kind, logo_url,
                                          website)
                   VALUES (%s,%s,%s,%s,%s) RETURNING id""",
                (name, source, kind, logo, website)).fetchone()
            return row["id"]
    # Two syncs resolving the same new Plaid entity at once both find no
    # merchant and both insert; the unique index on (tenant_id,
    # plaid_entity_id) makes one of them the loser. The loser adopts the
    # winner's row rather than raising and aborting the whole pass.
    row = conn.execute(
        """INSERT INTO merchants (plaid_entity_id, name, name_source, kind,
                                  logo_url, website)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (tenant_id, plaid_entity_id)
               WHERE plaid_entity_id IS NOT NULL DO NOTHING
           RETURNING id""",
        (entity, name, source, kind, logo, website)).fetchone()
    if row is not None:
        return row["id"]
    won = conn.execute("SELECT id FROM merchants WHERE plaid_entity_id=%s",
                       (entity,)).fetchone()
    return _survivor(conn, won["id"])


def _upsert_plaid_merchant(conn, ident: dict, cache: dict):
    """The merchant for a Plaid entity id — created on first sight with
    Plaid's name/logo/website/kind. The NAME is set only on create: a person's
    rename (name_source manual) must survive every later sync; logo/website
    are refreshed when Plaid has them and we don't."""
    eid = ident["entity_id"]
    if eid in cache:
        return cache[eid]
    row = conn.execute(
        "SELECT id, merged_into FROM merchants WHERE plaid_entity_id=%s",
        (eid,)).fetchone()
    if row:
        # to the END of the merge chain: B merged into C after A merged
        # into B leaves A pointing two hops from the live merchant
        mid = _survivor(conn, row["id"]) or row["id"]
        conn.execute(
            """UPDATE merchants SET logo_url = COALESCE(logo_url, %s),
                                    website = COALESCE(website, %s),
                                    updated_at = now()
                WHERE id=%s AND (logo_url IS NULL OR website IS NULL)""",
            (ident.get("logo_url"), ident.get("website"), mid))
    else:
        name = merchant_dedup.cut_card_numbers(
            (ident.get("name") or "").strip() or "?")
        # a merchant of the same name that has no entity yet becomes THIS
        # merchant: adopt it rather than create a twin, so the history
        # unifies under Plaid's identity and gets the logo. A layer-1 row
        # (older imported rows) is taken over outright; a MANUAL row — the
        # person already named a merchant exactly what Plaid now calls this
        # entity — keeps its name and its manual standing (a rename must
        # survive every sync), and only gains the entity, logo and site.
        # Without the manual case the aggregator resolving a payee AFTER a
        # person merged its spellings would mint a second merchant with the
        # same name, and every surface that groups by name would hide the
        # split while everything keyed on the row saw two merchants.
        existing = conn.execute(
            "SELECT id, name_source FROM merchants WHERE lower(name)=lower(%s) "
            "AND plaid_entity_id IS NULL AND merged_into IS NULL "
            "ORDER BY (name_source = 'manual') DESC, created_at LIMIT 1",
            (name,)).fetchone()
        if existing:
            mid = existing["id"]
            conn.execute(
                """UPDATE merchants SET plaid_entity_id=%s,
                          name_source=CASE WHEN name_source='manual'
                                           THEN 'manual' ELSE 'plaid' END,
                          kind=%s, logo_url=COALESCE(logo_url,%s),
                          website=COALESCE(website,%s), updated_at=now()
                    WHERE id=%s""",
                (eid, ident.get("kind") or "merchant", ident.get("logo_url"),
                 ident.get("website"), mid))
        else:
            mid = _create(conn, name, "plaid", entity=eid,
                          kind=ident.get("kind") or "merchant",
                          logo=ident.get("logo_url"), website=ident.get("website"))
    cache[eid] = mid
    return mid


def _abbreviates_plaid_merchant(conn, name: str):
    """The Plaid-named merchant a bank descriptor abbreviates, or None.

    Two feeds can carry the same payee in two shapes: Plaid resolves
    "NORTHWIND *INSURANCE" to its entity "Northwind Insurance"; a
    statement import carries "NORTHWIND INS SPRINGFIELD USA", which the
    layer-1 clean leaves as "Northwind Ins Springfield Usa" (the city is
    not in the harvested list). Exact-name matching alone would mint a
    second merchant, and the household would see two names, one with a
    logo, for one insurer. The rule: the descriptor's first token equals
    the Plaid name's first token, and every further Plaid-name token is
    begun by the
    descriptor's next token ("Ins" → "Insurance", "Am" → "America"), the
    descriptor may run on past the name (a location tail), and at least
    two tokens must match. Only against Plaid-named merchants — they carry
    the authority (entity id, logo) that makes adopting them safe.

    Two letters are enough for that first token: a name can BEGIN with an
    initialism ('QX Bank Springfield' beside Plaid's 'QX Bank'), and the
    string clean keeps those, so a three-letter floor here would leave exactly
    those descriptors minting a second merchant next to the Plaid one. A
    lone letter is still too little to match on."""
    toks = [t for t in name.lower().replace("*", " ").split() if t.isalnum()]
    if len(toks) < 2 or not toks[0].isalpha() or len(toks[0]) < 2:
        return None
    cands = conn.execute(
        """SELECT id, name FROM merchants
            WHERE name_source = 'plaid' AND merged_into IS NULL
              AND lower(split_part(name, ' ', 1)) = %s""",
        (toks[0],)).fetchall()
    best, best_n = None, 1
    for c in cands:
        ptoks = c["name"].lower().split()
        if len(ptoks) < 2 or len(toks) < len(ptoks):
            continue
        if all(toks[i] == ptoks[i] or
               (len(toks[i]) >= 2 and ptoks[i].startswith(toks[i]))
               for i in range(len(ptoks))) and len(ptoks) > best_n:
            best, best_n = c["id"], len(ptoks)
    return best


# Where a label ends, for every word comparison below — the same cut the
# string clean makes, because the two read the same labels and a name they
# disagreed about the length of would clean to one thing and match as
# another. A bank descriptor is a few dozen characters; the strings here can
# also come from a file import mapping two arbitrary text columns onto
# `name` and `merchant_name`, or from a restored archive, and every question
# below compares each word of one string against every word of the other —
# quadratic, inside the household's identity lock, so an uncut pair of long
# labels would hold that lock for as long as it liked. Nothing a real payee
# name or bank line carries lives past the cut.
_MAX_LABEL = merchant_dedup._MAX_LABEL


def _words(s: str) -> list[str]:
    """The alphanumeric words of a string, lowercased: "SQ *EXAMPLE CO #12"
    becomes ["sq", "example", "co", "12"]. An apostrophe breaks a word, so
    this is the SPLIT reading of a possessive — "Contoso's" becomes
    ["contoso", "s"]. `_joined_words` is the other reading. Accents are
    folded first, as canonical_merchant folds them, so "Café Contoso" and a
    line printing "CAFE CONTOSO" share their words."""
    s = merchant_dedup.ascii_fold((s or "")[:_MAX_LABEL])
    return "".join(c if c.isalnum() else " " for c in s.lower()).split()


# the three characters a feed may write an apostrophe with: ASCII, the
# typographic right single quote, and the modifier letter a few sources use
_APOSTROPHES = "'’ʼ"


def _joined_words(s: str) -> list[str]:
    """The words of a string with apostrophes DELETED rather than broken on:
    "Contoso's" becomes ["contosos"], "O'Fabrikam Parts" becomes ["ofabrikam", "parts"]."""
    s = (s or "")[:_MAX_LABEL]
    return _words("".join(c for c in s if c not in _APOSTROPHES))


def _descriptor_words(descriptor: str) -> set[str]:
    """Every word a bank line offers, under BOTH readings of an apostrophe.

    A line is printed either way and we cannot tell which: one bank writes
    "CONTOSOS", the next "CONTOSO S", a third "O FABRIKAM PARTS"
    for a name the aggregator spells "O'Fabrikam". Taking the union means a
    name matches whichever way its line happened to be printed."""
    return set(_words(descriptor)) | set(_joined_words(descriptor))


def _name_readings(merchant: str) -> list[list[str]]:
    """The payee name as words, joined reading first, then split.

    Both are needed, and neither alone will do. Deleting the apostrophe
    reads "Contoso's" as one word, which is what a line printing "CONTOSOS" says;
    breaking on it reads "O'Fabrikam" as ["o", "fabrikam"], which is what a line
    printing "O FABRIKAM" — or one that elides the prefix altogether — says.
    A name matches when EITHER reading of it does."""
    joined, split = _joined_words(merchant), _words(merchant)
    return [joined] if joined == split else [joined, split]


def _descriptor_names(descriptor: str, merchant: str) -> bool:
    """Does this bank descriptor actually NAME this payee?

    A descriptor that is not payee-distinctive must never be allowed to
    name a payee. Refusing one that has been seen pointing at two merchants
    only fires after the harm is done: the FIRST unenriched row to arrive
    under a bank's constant — a terminal id, a processor prefix with
    nothing after it, "purchase authorized on" — would adopt whichever
    payee happened to be there already, and adoption writes an alias, which
    every later pass consults before anything else. A wrong answer of that
    shape makes itself authoritative and there is nothing left in the data
    to unwind it by.

    A list of known-meaningless strings would rot: every bank writes its
    own, and the one that matters is always the one nobody listed. The
    evidence is in the two strings themselves instead. A descriptor names
    the payee only when the payee's name is IN it: every word of the
    merchant name is a word of the descriptor, either side allowed to be
    the other's abbreviation ("ins" for "insurance", "amer" for
    "america"), and at least one real word — three letters, not a store
    number — carrying the match. The descriptor may run on past the name;
    that tail is the city, the terminal, the country.

    A possessive is read both ways on both sides (_name_readings,
    _descriptor_words). Read only as a break, "Contoso's" wants an "s" from a
    line reading "CONTOSOS" and nothing in a bank descriptor can ever supply
    it; read only as a deletion, "O'Fabrikam" becomes "ofabrikam" and no longer
    matches the line that prints the prefix as a word of its own, nor the
    name a household wrote without it. Either reading matching is enough:
    the two describe one payee, and which one a feed used is not evidence
    about anything.
    """
    dwords = _descriptor_words(descriptor)
    for mwords in _name_readings(merchant):
        if not mwords:
            continue
        strong = 0
        for m in mwords:
            if not any(d == m or (len(d) >= 3 and m.startswith(d))
                       or (len(m) >= 3 and d.startswith(m)) for d in dwords):
                break
            if len(m) >= 3 and m.isalpha():
                strong += 1
        else:
            if strong >= 1:
                return True
    return False


# A row that is live, or a pending hold whose posted charge is live.
_LIVE_OR_SETTLED = """(t.removed = 0 OR (t.pending = 1 AND EXISTS (
                          SELECT 1 FROM transactions s
                           WHERE s.pending_transaction_id = t.id
                             AND s.removed = 0)))"""


def _descriptor_evidence(conn, asks) -> dict:
    """What the ledger already says about each of these bank descriptors,
    read for all of them at once.

    `asks` is (descriptor, ids of the group asking) pairs. For each
    descriptor: `named`, the distinct aggregator names carried by OTHER
    rows under it, and `mids`, the merchants those other rows were given —
    the two questions `_merchant_by_bank_descriptor` asks. A row is left
    out only of the answer for the group it belongs to.

    Two grouped reads however many descriptors there are. Asked one
    descriptor at a time, each question was a read of the whole ledger
    (nothing indexes the bank line), and a file import of mostly unique
    lines asked it once per line, inside the transaction holding the
    household's identity lock.

    A row a person pinned to another payee (merchant_sql.PINNED) is never
    evidence, here or in any reader below: it is one charge's exception,
    and says nothing about its line or its key."""
    banks, own_bank, own_id = [], [], []
    for bank, ids in asks:
        if not (bank or "").strip():
            continue
        banks.append(bank)
        for i in ids:
            own_bank.append(bank)
            own_id.append(i)
    out = {b: {"named": set(), "mids": set()} for b in banks}
    if not banks:
        return out
    banks = list(dict.fromkeys(banks))
    # A pending hold that has SETTLED counts as a witness too. Its row is
    # retired the moment the posted charge replaces it, but what it said —
    # this line, this payee, this merchant — was true and still is. Card
    # networks print a longer line on the hold than on the posted charge
    # (the purchase's city and country appended), so the hold is often the
    # ONLY row that ever carried the line the next month's hold arrives
    # under; ignoring it makes every new hold look like a payee the ledger
    # has never seen. A hold retired with no successor is left out: the
    # feed withdrew it, and nothing confirms it was ever a real charge.
    others = f"""FROM transactions t
                LEFT JOIN unnest(%s::text[], %s::text[]) AS a(bank, id)
                       ON a.id = t.id AND a.bank = t.name
               WHERE t.name = ANY(%s) AND {_LIVE_OR_SETTLED} AND a.id IS NULL
                 AND {merchant_sql.NOT_PINNED}"""
    for r in conn.execute(
            f"""SELECT t.name AS bank, lower(t.merchant_name) AS n {others}
                  AND t.merchant_name IS NOT NULL GROUP BY 1, 2""",
            (own_bank, own_id, banks)).fetchall():
        out[r["bank"]]["named"].add(r["n"])
    for r in conn.execute(
            f"""SELECT t.name AS bank, t.merchant_id AS mid {others}
                  AND t.merchant_id IS NOT NULL GROUP BY 1, 2""",
            (own_bank, own_id, banks)).fetchall():
        out[r["bank"]]["mids"].add(r["mid"])
    return out


def _merchant_by_bank_descriptor(conn, bank_name: str, asking=(),
                                 evidence: dict | None = None):
    """The merchant other rows carrying this exact bank descriptor already got.

    `asking` is the group being decided, and it is excluded from every
    question below — OTHER rows are the evidence, and a group asked about
    twice must not be able to cite its own last answer. It can: a re-resolve
    revisits rows that already carry a merchant, and counting them makes
    the descriptor confirm whatever was decided before, for good. That is
    how a row would sit under a name from an older, worse string clean
    forever, when moving it to the name the clean now makes is the whole
    point of the nightly recompute.

    The decision key is the row's identity key (merchant_sql.raw_key), so the
    same purchase keys differently depending on whether the aggregator
    enriched that particular row: an enriched charge keys on the tidy
    merchant string, while its unenriched twin keys on the raw descriptor,
    location tail and all. Two keys mean two independent decisions and two
    merchants for one payee, and the alias memory cannot bridge them because
    it is stored under the key that differs. Refunds and late-arriving rows
    are where enrichment is missing most often, which is where a household
    sees the split.

    The bank's own descriptor is the one string both rows do share, and two
    payees never share a full descriptor, so it is a safe second key. It is
    consulted only when nothing stronger has spoken — no Plaid entity, no
    manual answer, no reviewed alias — so it can never overrule authority it
    should be taking from."""
    if not (bank_name or "").strip():
        return None
    # The aggregator's own opinion first, where it gave one: two DIFFERENT
    # enrichment strings under one descriptor is the feed saying, in its
    # own words, that the descriptor does not identify a payee. This sees
    # evidence the merchant test below cannot — an enriched sibling still
    # unresolved in this very pass — so it can refuse before a first wrong
    # pairing rather than only after a second one.
    #
    # A row whose name was SET ASIDE is not such a second opinion: the
    # ledger has already judged that name a misreading of this very line.
    # Counting it would let one stray guess switch the descriptor off for
    # every later row that carries no name at all — and it cannot be
    # counted, because the name is no longer in merchant_name; the row is
    # excluded by the same test that excludes a row nobody named.
    #
    # `evidence` is `_descriptor_evidence` read for a whole pass at once;
    # without it this descriptor is read on its own.
    if evidence is None:
        evidence = _descriptor_evidence(conn, [(bank_name, list(asking))])
    seen = evidence.get(bank_name) or {"named": set(), "mids": set()}
    if len(seen["named"]) > 1:
        return None
    # Only when the descriptor has resolved to ONE payee so far. Some banks
    # write a constant into this field — "POS DEBIT PURCHASE", "Withdrawal" —
    # and carry the real payee only in the enrichment; adopting the majority
    # answer there would fold every unenriched row of the account into
    # whichever merchant happened to be ahead. A descriptor already pointing
    # at two merchants is evidence it does not name a payee, so it is not
    # allowed to name one now. Two rows whose merchants have since been
    # merged still count as one, which is why the survivors are compared
    # rather than the stored ids.
    if not seen["mids"]:
        return None
    survivors = {_survivor(conn, mid) for mid in seen["mids"]}
    survivors.discard(None)
    if len(survivors) != 1:
        return None
    mid = next(iter(survivors))
    # and only when the descriptor names that payee — see _descriptor_names.
    # The merchant's display name may have come from elsewhere (a reviewed
    # merge, a longer spelling under another line) and outrun a line the
    # bank cuts short; the one name the aggregator gave the line's own rows
    # is the same evidence in the words the line was read against.
    got = conn.execute("SELECT name FROM merchants WHERE id=%s",
                       (mid,)).fetchone()
    if got is None:
        return None
    if not (_descriptor_names(bank_name, got["name"])
            or (len(seen["named"]) == 1
                and _descriptor_names(bank_name, next(iter(seen["named"]))))):
        return None
    return mid


def _line_word(cleaned: str) -> str | None:
    """The word a cleaned line is looked up by: its longest word that could
    tell a payee apart (four letters or more, not a word for a kind of
    business or a bank mechanic). None when it has none — a line made of
    generic words names nobody, and is never matched by its clean."""
    words = [w for w in _words(cleaned)
             if len(w) >= 4 and w.isalpha()
             and w not in merchant_dedup._GENERIC_ALONE
             and w not in merchant_dedup._STOP]
    return max(words, key=len) if words else None


def _cleaned_line_evidence(conn, asks, cities, deciding=()) -> dict:
    """`_descriptor_evidence` for lines that are one line once CLEANED.

    `asks` is (bank line, ids of the group asking) pairs, each an unnamed
    group no exact line answered for. A statement export and a live feed
    write one payment as two strings — a lead-in on one, the amount inside
    the other — that `merchant_dedup.canonical_merchant` cleans to one. For
    each asked line: `named`, the aggregator names of the live rows whose
    own line cleans to the same string, and `mids`, the merchants those
    rows were given. Only rows the aggregator NAMED are evidence, never
    another unnamed row, and never a row this pass is itself deciding by
    its line (`deciding`, every adopter's ids): an adopter must not see an
    adopter, or the answer depends on which was settled first — and a
    re-resolve revisits rows that still carry the merchant they are being
    moved off, which would otherwise vouch for staying put.

    One grouped read however many lines ask: the ledger's named lines that
    contain one of the asked lines' distinctive words, cleaned here and
    compared whole. Returned keyed by the asked line, in the shape
    `_merchant_by_bank_descriptor` takes, so the same tests decide — one
    aggregator name, one surviving merchant, and a line that names it."""
    out: dict = {}
    want: dict[str, list[str]] = {}          # cleaned -> asked lines
    words: set[str] = set()
    for bank, _ids in asks:
        if not (bank or "").strip():
            continue
        cleaned = merchant_dedup.canonical_merchant(bank, cities) or ""
        word = _line_word(cleaned)
        if word is None:
            continue
        out[bank] = {"named": set(), "mids": set()}
        want.setdefault(cleaned.lower(), []).append(bank)
        words.add(word)
    if not words:
        return out
    seen: dict[str, str] = {}
    for r in conn.execute(
            f"""SELECT t.name AS bank, lower(t.merchant_name) AS n,
                       t.merchant_id AS mid
                  FROM transactions t
                 WHERE {_LIVE_OR_SETTLED}
                   AND t.merchant_name IS NOT NULL
                   AND t.merchant_id IS NOT NULL
                   AND {merchant_sql.NOT_PINNED}
                   AND lower(t.name) LIKE ANY(%s)
                   AND NOT (t.id = ANY(%s))
                 GROUP BY 1, 2, 3""",
            ([f"%{w}%" for w in sorted(words)], list(deciding))).fetchall():
        line = r["bank"]
        if line not in seen:
            seen[line] = (merchant_dedup.canonical_merchant(line, cities)
                          or "").lower()
        for bank in want.get(seen[line], ()):
            out[bank]["named"].add(r["n"])
            out[bank]["mids"].add(r["mid"])
    return out


# The country codes a card network ends a hold's location tail with.
_COUNTRY_TAIL = {"usa", "us"}
# How many words a location tail may run to, country included: a city of up
# to three words and the country. Longer than that is not a place.
_MAX_TAIL = 4


def _location_bases(descriptor: str) -> list[str]:
    """The shorter lines a pending hold's line may be the posted form of,
    longest first: "NORTHWIND HARDWARE SU RIVERTON USA" offers
    "NORTHWIND HARDWARE SU RIVERTON" and "NORTHWIND HARDWARE SU" (and stops
    at two words).

    Only a line ending in a country code has a location tail to cut, and
    only a short one is cut. Trailing words are never stripped on suspicion
    of being a place anywhere else (merchant_dedup refuses to, for good
    reason); here the cut is safe because it decides nothing by itself —
    it only asks whether a line the ledger ALREADY knows is the start of
    this one, and that line still has to pass every test a line is put to."""
    words = (descriptor or "")[:_MAX_LABEL].split()
    if len(words) < 3 or words[-1].lower().strip(",.") not in _COUNTRY_TAIL:
        return []
    return [" ".join(words[:k])
            for k in range(len(words) - 1, max(1, len(words) - _MAX_TAIL - 1), -1)]


def _base_evidence(conn, bases) -> dict:
    """`_descriptor_evidence` for location-cut lines, read in one query and
    keyed by the lowercased line: a hold prints its payee in the case the
    network chose, the posted charge in the bank's, so the two are compared
    without case. Posted, live rows only — the question is what the
    settled charges of this payee were filed under."""
    keys = list(dict.fromkeys(b.lower() for b in bases if (b or "").strip()))
    out = {k: {"named": set(), "mids": set()} for k in keys}
    if not keys:
        return out
    for r in conn.execute(
            f"""SELECT lower(t.name) AS bank, lower(t.merchant_name) AS n,
                      t.merchant_id AS mid
                 FROM transactions t
                WHERE lower(t.name) = ANY(%s) AND t.removed = 0
                  AND t.pending = 0
                  AND {merchant_sql.NOT_PINNED}
                GROUP BY 1, 2, 3""", (keys,)).fetchall():
        if r["n"] is not None:
            out[r["bank"]]["named"].add(r["n"])
        if r["mid"] is not None:
            out[r["bank"]]["mids"].add(r["mid"])
    return out


def _truncates(descriptor: str, name: str) -> bool:
    """Does this line spell this name from its start, word for word?

    Word by word, IN ORDER, each pair equal or one the start of the other
    ("SU" for "Supply", "BAKEH" for "Bakehouse"), until either runs out:
    the line may stop short (a bank cuts a long name at its field width)
    or run on (the location tail). At least two words must pair, one of
    them spelled out in full. Position is what makes a two-letter stub
    safe to accept here when `_descriptor_names` will not: a stub that
    must sit exactly where the word it shortens sits is not a coincidence.

    A line that stops short must stop MID-WORD — its last word a proper
    start of the name's word ("BAKEH" of "Bakehouse"). That is what a
    field-width cut looks like. A line that ends on a whole word and a name
    that carries on past it ("REMOTE DEPOSIT", "Remote Deposit from Marlow
    Supply") is a bank's constant with a payee added after it: a different
    thing, and not a respelling."""
    for dwords in (_words(descriptor), _joined_words(descriptor)):
        for nwords in _name_readings(name):
            k = min(len(dwords), len(nwords))
            if k < 2:
                continue
            pairs = list(zip(dwords[:k], nwords[:k]))
            if not all(d == n or (len(d) >= 2 and n.startswith(d))
                       or (len(n) >= 2 and d.startswith(n)) for d, n in pairs):
                continue
            if not any(d == n and len(n) >= 3 and n.isalpha() for d, n in pairs):
                continue
            if len(nwords) > len(dwords) and pairs[-1][0] == pairs[-1][1]:
                continue
            return True
    return False


def _reads_as(descriptor: str, name: str) -> bool:
    """Is this name a reading of this bank line — every word of the name
    in it (`_descriptor_names`), or the two spelling one payee from the
    start (`_truncates`)?"""
    return _descriptor_names(descriptor, name) or _truncates(descriptor, name)


def _respells(old: str, new: str) -> bool:
    """Is `new` the feed respelling a name it used before, rather than a
    second payee's name? The new name drops words of the old one or
    expands its abbreviations ("Northwind Hardware Su" → "Northwind Hardware
    Supply", "… Bike Cyc" → "… Cycles"), or completes a name the old one had
    cut short ("Bramble Oak Bakeh" → "Bramble Oak Bakehouse Cafe").
    A name that only SHARES a word with the old one ("Payloop Toyworks"
    beside "Toyworks Mkt") is not a respelling, however well the line reads
    as either."""
    return _descriptor_names(old, new) or _truncates(old, new)


def _related(a: str, b: str) -> bool:
    """Two names for one payee, either one inside the other, or one
    spelling the other from the start."""
    return (_descriptor_names(a, b) or _descriptor_names(b, a)
            or _truncates(a, b) or _truncates(b, a))


def _repeats_hold_guess(name: str | None, set_aside: str | None) -> bool:
    """Is a posted charge's aggregator name exactly the stray name its own
    hold had set aside? Compared raw (case aside), never through the string
    clean: the hold's line answered for that guess, not for every name that
    tidies to the same word."""
    return bool(name and set_aside and name.lower() == set_aside.lower())


def _hold_followers(conn, ids) -> dict:
    """The rows among `ids` that follow their hold: each a posted charge
    whose OWN linked hold set aside the very name the charge carries, filed
    under an ordinary merchant. Maps row id -> that merchant (survivor).

    Decided per row. A sync can deliver the posted charge beside an
    unrelated charge the feed gave the same stray name under another line;
    the two share a key, but the hold vouches for only one of them. A row
    with no bank line of its own is left out — its moved alias would have
    nowhere to go."""
    out: dict = {}
    if not ids:
        return out
    for r in conn.execute(
            """SELECT t.id, t.name AS line, t.merchant_name AS n,
                      p.merchant_id AS mid, p.merchant_name_set_aside AS s
                 FROM transactions t
                 JOIN transactions p ON p.id = t.pending_transaction_id
                WHERE t.id = ANY(%s) AND p.id <> t.id
                  AND p.merchant_id IS NOT NULL
                  AND p.merchant_name_set_aside IS NOT NULL""",
            (list(ids),)).fetchall():
        if not (r["line"] or "").strip() or not _repeats_hold_guess(r["n"], r["s"]):
            continue
        mid = _survivor(conn, r["mid"])
        got = conn.execute("SELECT kind FROM merchants WHERE id=%s",
                           (mid,)).fetchone() if mid is not None else None
        # a payment app or an institution fronts many payees
        if got is None or (got["kind"] or "merchant") != "merchant":
            continue
        out[r["id"]] = mid
    return out


def identity_answers(conn, asks: list[dict], evidence: dict | None = None) -> list:
    """The merchant each of these questions' rows already belongs to, by
    the ledger's own evidence, or None. One answer per ask, in order; every
    ledger read is grouped across all of them.

    `evidence` is `_descriptor_evidence` already read for these asks' lines
    and asking rows, when the caller has it; it is read here otherwise.

    Each ask is a dict:
      bank     the rows' one bank line (None when they have none or many)
      ids      the asking rows, left out of every piece of evidence
      pending  whether they are all pending holds
      name     the aggregator's name for them, or None when it gave none
      clean    that name as the string clean reads it, when the caller has
               it: "10 Harbor" is "Harbor" wearing a number, and a line
               that names the clean form names the payee
      ignore   merchant ids that are not evidence (the merchant a repair is
               asking about must not vote for itself)
      skip     read with the rest but not answered (None): a caller asking
               a varying subset keeps the reads the same shape every pass

    An ask answered by its hold's SET-ASIDE name — the feed guessed the
    same stray name for the posted charge it had guessed for the hold, and
    the hold's line already overruled it — comes back with `set_aside` on
    the ask dict listing the asking rows whose OWN hold set aside that
    exact name (`_repeats_hold_guess`). Only those rows are vouched for:
    another row under the same name is a different purchase, and the hold
    says nothing about it. `resolve` files such rows before it asks
    (`_hold_followers`), one row at a time, so it never reads this.

    The evidence, strongest first:

      1. The line. Other rows (and settled holds) under this exact line
         were filed under one merchant, which the line names
         (`_merchant_by_bank_descriptor`). A hold whose exact line has no
         history at all may use the posted line it extends by a location
         tail (`_location_bases`).
      2. The hold a posted row settled. The feed links a posted charge to
         the hold it replaces; they are one purchase, so one payee — even
         when the feed resolved the hold to an entity and then named the
         posted charge differently, without one. Only when the two names
         are recognisably one payee (`_related`): links joining two
         unrelated purchases exist, and the link alone is not trusted. A
         hold whose own name was set aside by its line vouches for a
         posted charge carrying that very name: the feed repeated its
         guess for the same purchase, and the line's answer is the
         charge's too.

    When the aggregator DID name the rows, a line answer counts only when
    that name is also a reading of the line (`_reads_as`) AND a respelling
    of the name the line's payee already had (`_respells`). The feed renaming
    a payee it already knew ("…Hardware Su" becoming "…Hardware Supply",
    "…Bakeh" becoming "…Bakehouse Cafe") is the case this exists for;
    a name the line does not spell is a different payee, and it keeps its
    own merchant. A merchant that fronts many payees (a payment app, an
    institution) is never an answer for a named row."""
    out: list = [None] * len(asks)
    if not asks:
        return out
    if evidence is None:
        lined = [(a["bank"], list(a["ids"])) for a in asks if a.get("bank")]
        evidence = _descriptor_evidence(conn, lined)
    bases = _base_evidence(conn, [b for a in asks if a.get("bank") and a.get("pending")
                                  for b in _location_bases(a["bank"])])
    linked: dict = {}
    want = [i for a in asks for i in a["ids"]]
    if want:
        for r in conn.execute(
                """SELECT t.id, p.merchant_id, p.merchant_name,
                          p.merchant_name_set_aside AS set_aside
                     FROM transactions t
                     JOIN transactions p ON p.id = t.pending_transaction_id
                    WHERE t.id = ANY(%s) AND p.id <> t.id
                      AND p.merchant_id IS NOT NULL""", (want,)).fetchall():
            linked[r["id"]] = (r["merchant_id"], r["merchant_name"],
                               r["set_aside"])

    def _readings(ask):
        """The names the ask may be read under: the aggregator's, and the
        string clean's form of it when the caller supplied one."""
        return [n for n in dict.fromkeys((ask.get("name"), ask.get("clean")))
                if n]

    def _ok(mid, ask, line, before=()):
        """`before`: the names the aggregator gave the line's other rows."""
        if mid is None or mid in (ask.get("ignore") or ()):
            return None
        if ask.get("name") is None:
            return mid
        got = conn.execute("SELECT kind, name FROM merchants WHERE id=%s",
                           (mid,)).fetchone()
        if got is None or (got["kind"] or "merchant") != "merchant":
            return None
        if line is not None:
            news = _readings(ask)
            if not any(_reads_as(line, new) for new in news):
                return None
            if not any(_respells(old, new)
                       for old in [got["name"], *before] for new in news):
                return None
        return mid

    for n, ask in enumerate(asks):
        if ask.get("skip"):
            continue
        bank, ids = ask.get("bank"), list(ask["ids"])
        ignore = set(ask.get("ignore") or ())
        mid = None
        if bank:
            seen = evidence.get(bank) or {"named": set(), "mids": set()}
            seen = {"named": seen["named"], "mids": seen["mids"] - ignore}
            line, ev = bank, {bank: seen}
            if not seen["mids"] and ask.get("pending"):
                for b in _location_bases(bank):
                    got = bases.get(b.lower())
                    if got and got["mids"] - ignore:
                        line = b
                        ev = {b: {"named": got["named"],
                                  "mids": got["mids"] - ignore}}
                        break
            mid = _ok(_merchant_by_bank_descriptor(conn, line, ids, evidence=ev),
                      ask, line, sorted(ev[line]["named"]))
        if mid is None:
            prior = {_survivor(conn, linked[i][0]) for i in ids if i in linked}
            prior.discard(None)
            if len(prior) == 1:
                mid = _ok(next(iter(prior)), ask, None)
                # The link is the feed's word, and a link has been seen
                # joining two unrelated purchases; so the posted row must
                # also be recognisably the same payee as its hold — its name
                # (or, unnamed, its line) and the hold's merchant or the
                # hold's own name, one inside the other. A name the hold
                # carried and had SET ASIDE is the strongest of these: the
                # feed guessed it twice for one purchase, and the hold's
                # line has already answered for it. That is a fact about
                # each row and ITS hold, and about the exact name the feed
                # repeated — never the clean form, which would let a
                # different guess that merely tidies to the same word ride
                # the hold's answer.
                probes = _readings(ask) or ([bank] if bank else [])
                if mid is not None:
                    following = [i for i in ids if i in linked
                                 and _repeats_hold_guess(ask.get("name"),
                                                         linked[i][2])]
                    if following:
                        ask["set_aside"] = following
                    else:
                        got = conn.execute(
                            "SELECT name FROM merchants WHERE id=%s",
                            (mid,)).fetchone()
                        held = [got["name"] if got else None,
                                *(linked[i][1] for i in ids if i in linked)]
                        if not probes or not any(
                                h and _related(p, h)
                                for h in held for p in probes):
                            mid = None
        out[n] = mid
    return out



def _agreement_evidence(conn, asks) -> dict:
    """The rows `_descriptor_overrules_enrichment` weighs, for every one of
    these (descriptor, aggregator name) questions in one grouped read:
    `rows` maps descriptor -> [(merchant id, lower(aggregator name), rows)],
    and `lower` each asked name as the database lowers it, so the
    newcomer's own spelling is left out exactly as the SQL comparison
    did."""
    asks = [(b, e) for b, e in asks if (b or "").strip()]
    banks = list(dict.fromkeys(b for b, _e in asks))
    out: dict = {"rows": {b: [] for b in banks}, "lower": {}}
    if not banks:
        return out
    names = list(dict.fromkeys(e or "" for _b, e in asks))
    out["lower"] = {r["e"]: r["l"] for r in conn.execute(
        "SELECT e, lower(e) AS l FROM unnest(%s::text[]) AS e",
        (names,)).fetchall()}
    # A settled hold is a witness here for the reason it is one in
    # `_descriptor_evidence`: what it said about its line was true and
    # still is, and the posted charge that retired it often carries a
    # different spelling of the line (a wallet prefix, a dropped location
    # tail), so the hold is the only row that ever agreed under THIS line.
    #
    # A row whose aggregator name is the PROCESSOR — the feed listing that
    # very name as a payment-app or terminal counterparty — is not agreement
    # about a payee either. A processor's line ("PAYLOOP INST XFER") reads
    # as the processor's name, and taking that as the line's habit would
    # fold every payee the processor ever carries into it. The feed's own
    # word for what the name is decides, not a list of processors.
    for r in conn.execute(
            f"""SELECT t.name AS bank, t.merchant_id AS mid,
                      lower(t.merchant_name) AS n, count(*) AS c
                 FROM transactions t
                WHERE t.name = ANY(%s) AND t.merchant_id IS NOT NULL
                  AND {_LIVE_OR_SETTLED}
                  AND t.merchant_outlet IS NULL
                  AND t.merchant_name IS NOT NULL
                  AND {merchant_sql.NOT_PINNED}
                  AND NOT EXISTS (
                      SELECT 1 FROM jsonb_array_elements(
                          CASE WHEN jsonb_typeof(t.raw -> 'counterparties')
                                    = 'array'
                               THEN t.raw -> 'counterparties'
                               ELSE '[]'::jsonb END) AS c
                       WHERE c ->> 'type' = ANY(%s)
                         AND lower(c ->> 'name') = lower(t.merchant_name))
                GROUP BY 1, 2, 3""",
            (banks, list(CONTEXT_KINDS))).fetchall():
        out["rows"][r["bank"]].append((r["mid"], r["n"], r["c"]))
    return out


def _descriptor_overrules_enrichment(conn, bank_name: str, enriched: str,
                                     evidence: dict | None = None):
    """The merchant a bank descriptor and the aggregator have agreed on,
    when the aggregator has just called that same line something else.

    An aggregator's name with no entity id behind it is a guess, and it can
    guess differently for the same terminal on different days, so one charge
    in a hundred under an unchanged line can come back under an unrelated
    name. Taken at its word, that row mints a second merchant and
    the household is asked to merge it — for a line it has seen a hundred
    times. The descriptor is the better witness there, but only on strict
    terms, each one a reason to refuse:

      - the descriptor must NOT contain the new name. When it does, the
        aggregator read the line and its answer stands;
      - nor may the new name contain the descriptor. A deposit line with a
        payer's name appended to it is the aggregator ADDING detail to a
        bank's constant, not misreading a payee;
      - and the line must already have AGREED with the aggregator: a row
        under this exact descriptor (a settled hold counts) where the
        aggregator named the payee and the line NAMES that name — the two
        sources saying the same thing about who this is — resolved to one
        ordinary merchant (survivors compared, so a merge does not read as
        disagreement). ONE such row is enough. The bank's line is its own
        word for the terminal, and a name it contains outranks a name it
        does not, however confident the aggregator sounds about the
        latter. A count is not used: a rule that waits for N agreeing rows
        leaves the household with twin merchants until it acts, and a
        threshold can stay unmet for good — when every posted charge on a
        line carries a wallet prefix, or when the feed withdraws and
        re-posts a line's rows.

    Agreement, rather than the mere presence of rows, is what makes the
    answer both trustworthy and stable. A bank's constant ("POS DEBIT
    PURCHASE") mints a merchant named after itself out of its own unnamed
    rows, and a rule asking only "does the line name the merchant it has
    carried so far" is satisfied by that trivially — every payee under the
    constant could then be folded into the first one. And rows the
    aggregator never named settle LATER in a pass than this question is
    asked, so a rule that counted them would answer differently for a whole
    ledger than for one row at a time. Agreeing rows are never doubted
    themselves — their own line names their own name — so they are settled
    before any verdict is reached, and both passes see the same evidence.

    The caller writes no alias for what this answers: the alias key would
    be the aggregator's name, which says nothing about the descriptor, and
    a real business of that name arriving later under its own descriptor
    must not inherit the answer. It takes the name off the moved rows
    instead, which is what ends their claim on it for good, and aliases the
    DESCRIPTOR — the key they carry from then on."""
    bank, enriched = (bank_name or "").strip(), (enriched or "").strip()
    if not bank or not enriched or bank == enriched:
        return None
    if _descriptor_names(bank, enriched) or _descriptor_names(enriched, bank):
        return None
    # The newcomer's own spelling is left out: it is the question, not the
    # evidence. So is an outlet (a fuel arm is its own merchant by design),
    # and so is a row whose name was already set aside — a decision is not
    # evidence for itself, and counting one would let a single stray name
    # recruit the next. That last one needs no test of its own: such a row
    # has no merchant_name left to agree with anything.
    #
    # `evidence` is `_agreement_evidence` read for a whole pass at once;
    # without it this descriptor is read on its own.
    if evidence is None:
        evidence = _agreement_evidence(conn, [(bank_name, enriched)])
    mine = evidence["lower"].get(enriched)
    if mine is None:
        mine = conn.execute("SELECT lower(%s) AS l",
                            (enriched,)).fetchone()["l"]
    agreed = [(mid, n, c) for mid, n, c in evidence["rows"].get(bank_name) or ()
              if n != mine and _descriptor_names(bank, n)]
    if not agreed:
        return None
    survivors = {_survivor(conn, mid) for mid, _n, _c in agreed}
    survivors.discard(None)
    if len(survivors) != 1:
        return None
    mid = next(iter(survivors))
    got = conn.execute("SELECT kind FROM merchants WHERE id=%s",
                       (mid,)).fetchone()
    # a payment app or an institution fronts many payees under one line
    if got is None or (got["kind"] or "merchant") != "merchant":
        return None
    return mid


def _line_holder(conn, bank_name: str, name: str, asking=(), *,
                 ignore=(), evidence: dict | None = None,
                 agreement: dict | None = None):
    """The merchant a bank line already belongs to, for rows the feed has
    just attached a first-seen entity to. None is every doubt.

    The line must spell the entity's name, must already have agreed with
    the feed about a payee (a row under exactly this line whose feed name
    the line names: the test `_descriptor_overrules_enrichment` rests on,
    so a bank's constant never qualifies), and every OTHER row under it
    must resolve to one surviving merchant: an ordinary one with no entity
    of its own. `asking` are the rows being decided and `ignore` merchants
    that may not vote (the twin a repair is judging); neither is evidence
    for itself. specs/merchant-identity.md, "A line that has its merchant
    keeps it".

    `evidence` and `agreement` are `_descriptor_evidence` and
    `_agreement_evidence` read for a whole pass; without them this line is
    read on its own."""
    bank, name = (bank_name or "").strip(), (name or "").strip()
    if not bank or not name or bank == name:
        return None
    if not _descriptor_names(bank, name):
        return None
    if evidence is None:
        evidence = _descriptor_evidence(conn, [(bank_name, list(asking))])
    if agreement is None:
        agreement = _agreement_evidence(conn, [(bank_name, name)])
    ignore = set(ignore)
    mine = agreement["lower"].get(name)
    if mine is None:
        mine = conn.execute("SELECT lower(%s) AS l", (name,)).fetchone()["l"]
    voters = [mid for mid, n, _c in agreement["rows"].get(bank_name) or ()
              if n != mine and _descriptor_names(bank, n)]
    seen = evidence.get(bank_name) or {"mids": set()}
    survivor = _survivors(conn, [*voters, *seen["mids"]])
    agreed = {survivor[mid] for mid in voters}
    agreed -= ignore | {None}
    holders = {survivor[mid] for mid in seen["mids"]}
    holders -= ignore | {None}
    if len(holders) != 1 or not agreed or not agreed <= holders:
        return None
    mid = next(iter(holders))
    got = conn.execute(
        "SELECT kind, plaid_entity_id FROM merchants WHERE id=%s",
        (mid,)).fetchone()
    if (got is None or (got["kind"] or "merchant") != "merchant"
            or got["plaid_entity_id"] is not None):
        return None
    return mid


def _first_entity_answers(conn, groups) -> dict:
    """{entity id: (merchant, feed identity)} for the groups of a pass
    whose entity no merchant carries yet and whose one bank line already
    has its merchant (`_line_holder`).

    Read for every such group before the pass writes anything, so the
    evidence is the ledger as the pass found it: a row the same pass has
    yet to resolve carries no merchant and vouches for nothing. An entity
    two groups disagree about — or one of whose groups the line does not
    answer for — is left to mint as before: one id cannot be two
    merchants."""
    asks = []
    for g in groups:
        ident, alias = g["ident"], g["alias"]
        if (not ident or g["outlet"] or (alias and alias[1] == "manual")
                or (ident.get("kind") or "merchant") != "merchant"):
            continue
        asks.append((g, ident))
    if not asks:
        return {}
    known = {r["plaid_entity_id"] for r in conn.execute(
        "SELECT plaid_entity_id FROM merchants"
        " WHERE plaid_entity_id = ANY(%s)",
        ([i["entity_id"] for _g, i in asks],)).fetchall()}
    asks = [(g, i) for g, i in asks if i["entity_id"] not in known]
    if not asks:
        return {}
    one_line = [(g, i) for g, i in asks
                if g["lines"] == 1 and (g["bank"] or "").strip()
                and g["bank"] != g["raw_key"]]
    evidence = _descriptor_evidence(
        conn, [(g["bank"], [r["id"] for r in g["group"]])
               for g, _i in one_line])
    agreement = _agreement_evidence(
        conn, [(g["bank"], i.get("name") or g["raw_key"])
               for g, i in one_line])
    answered = {id(g): _line_holder(
                    conn, g["bank"], i.get("name") or g["raw_key"],
                    [r["id"] for r in g["group"]],
                    evidence=evidence, agreement=agreement)
                for g, i in one_line}
    votes: dict = {}
    for g, i in asks:
        votes.setdefault(i["entity_id"], []).append((answered.get(id(g)), i))
    out = {}
    for eid, got in votes.items():
        mids = {m for m, _i in got}
        if len(mids) == 1 and None not in mids:
            out[eid] = (next(iter(mids)), got[0][1])
    return out


def _adopt_entity(conn, mid, ident: dict) -> bool:
    """Give an existing merchant the feed's entity: the id, and the logo
    and site where it has none. Its name and who named it stay."""
    return conn.execute(
        """UPDATE merchants SET plaid_entity_id = %s,
                  logo_url = COALESCE(logo_url, %s),
                  website = COALESCE(website, %s), updated_at = now()
            WHERE id = %s AND plaid_entity_id IS NULL
              AND merged_into IS NULL
              AND NOT EXISTS (SELECT 1 FROM merchants x
                               WHERE x.plaid_entity_id = %s)""",
        (ident["entity_id"], ident.get("logo_url"), ident.get("website"),
         mid, ident["entity_id"])).rowcount == 1


def _line_merchant(conn, bank_name: str):
    """The merchant the bank line's own key already answers to, or None.

    A row the line outranks keys on the line from then on, so the line's
    mapping is the answer for that row too. A person who renamed the line —
    or split it off a merchant from the Merchants page — has said where its
    charges go, and filing the moved rows under the habit's merchant
    instead would leave one key pointing at two merchants, which is the
    exact failure the move exists to prevent (reconcile_raws would move
    them by key at the next rename anyway, so the disagreement would not
    even last).

    The chain is followed for the same reason every other reader follows
    it: the id on an alias may name a merchant merged away since, or (from
    a restored archive) one that never arrived."""
    row = conn.execute(
        "SELECT merchant_id FROM merchant_canonical WHERE raw_merchant = %s",
        (bank_name,)).fetchone()
    if row is None or row["merchant_id"] is None:
        return None
    return _survivor(conn, row["merchant_id"])


def _merchant_for_name(conn, name: str, source: str, cache: dict):
    if source != "manual":
        # looked up as _create would mint it, or each pass mints a twin
        name = merchant_dedup.cut_card_numbers(name)
    key = name.lower()
    if key in cache:
        return cache[key]
    mid = _find_by_name(conn, name)
    if mid is None and source == "layer1":
        mid = _abbreviates_plaid_merchant(conn, name)
    if mid is None:
        mid = _create(conn, name, source)
    cache[key] = mid
    return mid


def resolve(conn, *, txn_ids: list[str] | None = None,
            only_unresolved: bool = True) -> dict:
    """Give transactions their merchant_id.

    `txn_ids` limits the pass to those rows (the ingest hook); None means
    the tenant's whole ledger (nightly / backfill). `only_unresolved` skips
    rows that already have a merchant_id (the normal case); the backfill and
    a re-resolve after a rename pass False for the affected rows.

    Rows are grouped by their identity key (merchant_sql.raw_key), so a row
    whose aggregator name was overruled groups under its bank descriptor
    with that line's other unnamed rows — in this pass and in every later
    one. Design rationale: specs/merchant-identity.md.

    Returns counters. Idempotent."""
    stats = {"rows": 0, "plaid": 0, "named": 0, "created": 0}
    before = conn.execute("SELECT count(*) AS n FROM merchants").fetchone()["n"]
    # A row a person pinned to another payee is never resolved from its
    # own record: its raw carries the entity the person overruled, and
    # read once it would lend that entity to every row of the key. It is
    # filed by its key at the end of the pass (`_pins_follow`).
    where = ["t.removed = 0", merchant_sql.NOT_PINNED]
    args: list = []
    if txn_ids is not None:
        if not txn_ids:
            return stats
        where.append("t.id = ANY(%s)"); args.append(list(txn_ids))
    if only_unresolved:
        where.append("t.merchant_id IS NULL")
    where_sql = " AND ".join(where)
    cities = merchant_dedup.cities_for(conn)
    plaid_cache: dict = {}
    name_cache: dict = {}
    with conn.transaction():
        # Before the rows are read, so a pass that loses the race re-reads
        # under the lock and finds the winner's rows already resolved
        _lock_identity(conn)
        # No shadow filter on purpose: this assigns identity to rows, it
        # does not count or sum them. A linked non-primary's rows must be
        # resolved too — its source serves the ledger the moment the
        # primary's aggregator fails, and nothing re-resolves on failover.
        row_sql = (
            f"""SELECT t.id, {merchant_sql.RAW_KEY} AS raw_key,
                       {IDENTITY_RAW} AS raw,
                       t.name AS bank_name,
                       (t.merchant_outlet IS NOT NULL) AS is_outlet,
                       t.merchant_name_set_aside AS set_aside,
                       (t.pending = 1) AS is_pending
                  FROM transactions t WHERE """)
        rows = conn.execute(row_sql + where_sql, args).fetchall()
        # A row whose name was set aside, for which the aggregator has SINCE
        # supplied an entity id, is not a guess any more — the feed has
        # resolved it, and Plaid's answer outranks any reading of a bank
        # line. Give the name back before anything is grouped, so the row
        # keys on it again. Left set aside it would sit in the descriptor's
        # group and lend that entity — and its logo and its identity — to
        # every unnamed row under the line.
        regained = [r["id"] for r in rows
                    if r["set_aside"] is not None and plaid_identity(r["raw"])]
        if regained:
            conn.execute(
                """UPDATE transactions
                      SET merchant_name = COALESCE(merchant_name,
                                                   merchant_name_set_aside),
                          merchant_name_set_aside = NULL
                    WHERE id = ANY(%s)""", (regained,))
            fresh = {r["id"]: r for r in conn.execute(
                row_sql + "t.id = ANY(%s)", (regained,)).fetchall()}
            rows = [fresh.get(r["id"], r) for r in rows]
        # group by raw key so a large ledger costs one decision per string
        by_key: dict[str, list] = {}
        for r in rows:
            by_key.setdefault(r["raw_key"] or "?", []).append(r)
        # How many bank lines carry a key, WHICH line, and whether the key
        # is an outlet are facts about the LEDGER, not about this batch.
        # Read off the batch they made an incremental pass disagree with a
        # whole-ledger one over the same data — an outlet seen in one sync
        # and not the next, a minter asking about one line or about none.
        # The overrule itself reads none of them: it is judged per (name,
        # line) pair on that line's own history (see `doubt` in _prepare),
        # since a count of lines changes with which of a stray name's rows
        # are still keyed on it — and that depends on how the syncs bundled
        # them, not on the ledger. One grouped query
        # over the live rows carrying these keys answers both passes the
        # same way.
        #
        # A row whose name was already set aside is absent from its old
        # key by construction — it carries its bank line now — so a later
        # row arriving under another line with the same name does not
        # re-open that judgement: it is judged on its own evidence, and a
        # whole-ledger re-resolve, reading the same two keys, reaches the
        # same two answers rather than flipping either.
        def _ledger_facts(keys, exclude=()):
            """Per key: how many bank lines carry it, WHICH line, and
            whether it is an outlet — over the live ledger, less the rows
            in `exclude` (see the hold followers below)."""
            return {r["raw_key"]: r for r in conn.execute(
                f"""SELECT {merchant_sql.RAW_KEY} AS raw_key,
                           count(DISTINCT t.name) FILTER (
                               WHERE btrim(coalesce(t.name, '')) <> '') AS lines,
                           min(t.name) FILTER (
                               WHERE btrim(coalesce(t.name, '')) <> '') AS line,
                           bool_or(t.merchant_outlet IS NOT NULL) AS outlet
                      FROM transactions t
                     WHERE t.removed = 0
                       AND {merchant_sql.NOT_PINNED}
                       AND {merchant_sql.RAW_KEY} = ANY(%s::text[])
                       AND NOT (t.id = ANY(%s))
                     GROUP BY 1""",
                ([k for k in keys if k != "?"], list(exclude))).fetchall()}

        facts = _ledger_facts(by_key)
        # manual + llm aliases first: a person's answer, then a reviewed one.
        # Scoped to the keys in hand when the caller named transactions —
        # an incremental sync of a dozen rows has no business reading a
        # household's whole alias table.
        alias_sql = ("SELECT a.raw_merchant, a.canonical, a.method, m.id AS merchant_id, "
                     "       m.merged_into "
                     "  FROM merchant_canonical a "
                     # LEFT, not INNER: an alias whose merchant_id names no
                     # merchant (an archive restored without its merchants)
                     # must still supply its canonical string. Reading the
                     # name off the missing row would abort the nightly pass
                     # for that household, every night.
                     "  LEFT JOIN merchants m ON m.id = a.merchant_id")
        alias_args: list = []
        if txn_ids is not None:
            alias_sql += " WHERE a.raw_merchant = ANY(%s)"
            alias_args.append(list(by_key))
        aliases = {}
        for r in conn.execute(alias_sql, alias_args).fetchall():
            amid = r["merchant_id"]
            if amid is not None and r["merged_into"] is not None:
                amid = _survivor(conn, amid)
            aliases[r["raw_merchant"]] = (r["canonical"], r["method"], amid)
        # A person's rename binds the strings that existed when they made
        # it. A payee whose descriptor embeds the amount ("… Memo:
        # 1234.56 ~ Ref: ABCD") arrives as a NEW string every payday, so
        # the next one would mint a fresh merchant beside the one the person
        # named. Their answer is read here by the string's CLEANED form:
        # a new string that cleans to the same name as strings they mapped
        # follows their merchant — unless they mapped that family to more
        # than one name, which is a split to respect, not a family to join.
        manual_family: dict[str, set] = {}
        for r in conn.execute(
                "SELECT a.raw_merchant, a.canonical, m.id AS merchant_id, m.merged_into "
                "  FROM merchant_canonical a LEFT JOIN merchants m ON m.id = a.merchant_id "
                " WHERE a.method = 'manual'").fetchall():
            clean = merchant_dedup.canonical_merchant(r["raw_merchant"], cities)
            if clean:
                fmid = r["merchant_id"]
                if fmid is not None and r["merged_into"] is not None:
                    fmid = _survivor(conn, fmid)
                manual_family.setdefault(clean, set()).add((r["canonical"], fmid))
        # One group's decision can depend on ANOTHER group's: an unenriched
        # group, keyed on the bank's own descriptor, adopts the merchant
        # the enriched rows of that same descriptor were given. The scan
        # above has no ORDER BY, so leaving that to iteration order makes
        # the outcome depend on which row Postgres happened to hand back
        # first — and the unenriched row coming first is the ordinary case
        # (a refund, a late row), not the exotic one. It is also
        # unrecoverable: only_unresolved skips a resolved row forever.
        #
        # So decide in phases, and the answer becomes a function of
        # the ledger rather than of the scan (a group whose aggregator name
        # its descriptor may overrule is settled between 1 and 2 — see
        # `overrulable` below):
        #   1. every group that decides on its own evidence, walked in a
        #      stable key order;
        #   2. every descriptor lookup, run together against the state
        #      phase 1 left — so no adopter can see another adopter, and
        #      the answers cannot depend on the adopters' order either;
        #   3. the adopters' writes.
        def _prepare(raw_key, group, f):
            """One group's own evidence, judged against `f`, the ledger
            facts for its key."""
            alias = aliases.get(raw_key)
            # Plaid identity from the FIRST row of the group that has one.
            # NOT for a fuel-arm outlet ("Northwind Club Gas") — its rows carry the
            # BRAND's Plaid identity, and the outlet is a merchant of its own
            # (the brand becomes its parent); nor for an app-made counterparty
            # name ("Zelle — Casey Example"), which IS the identity already.
            ident = None
            # the ledger's answer where it has one; a key of its own
            # (a row with no bank line at all) falls back to the batch
            outlet = (bool(f["outlet"]) if f
                      else any(r["is_outlet"] for r in group))
            if not outlet and " — " not in raw_key:
                for r in group:
                    ident = plaid_identity(r["raw"])
                    if ident:
                        break
            # A group adopts by descriptor only when nothing authoritative
            # has spoken for its string AND the aggregator left it
            # unenriched — which is exactly the case where raw_key fell
            # through to the bank's own descriptor. A group that HAS an
            # enrichment string was keyed on that string, and its payee is
            # the one the aggregator named; consulting the descriptor there
            # would let two different payees that share a meaningless
            # descriptor collapse into one.
            #
            # "Nothing authoritative" is a person's rename (manual) or a
            # reviewed merge (llm) — NOT the string clean's own layer-1
            # row. That row is a machine mirror: the nightly pass mints one
            # for every key it sees and rewrites it from the raw string
            # whenever the cleaning changes, so treating it as an answer
            # switched the descriptor off for every line the household has
            # had for more than a night. The rows then fall back on the
            # cleaned line as a NAME — which mints a merchant named after
            # the bank's own descriptor, beside the payee it belongs to,
            # and re-points the line's alias at it.
            machine = alias is None or alias[1] == "layer1"
            bank = (f["line"] if f
                    else next((r["bank_name"] for r in group
                               if (r["bank_name"] or "").strip()), None))
            adopts = (machine and ident is None and not outlet
                      and " — " not in raw_key
                      and bank is not None and bank == raw_key)
            # The mirror case: the aggregator DID name the group, with no
            # entity behind the name. Whether a row's descriptor overrules
            # the name is asked in phase 2 with the adopters, for the same
            # reason — the rows it would follow may be settled in this very
            # pass. Only a person's rename or a reviewed merge has answered
            # for the name. A layer-1 alias is the nightly string clean
            # having seen the key, or this pass filing an EARLIER row of the
            # name under another line — and letting that filing shield this
            # row would make its answer depend on which line's charge the
            # feed delivered first.
            unspoken = machine
            lines = (f["lines"] if f
                     else len({(r["bank_name"] or "").strip() for r in group
                               if (r["bank_name"] or "").strip()}))
            # Judged per (name, line) pair, never per name: whether a line
            # outranks the aggregator's name for ITS rows is a question about
            # that line's own history, so it cannot depend on which other
            # lines' rows the feed happened to deliver in the same sync:
            # delivering [u] then [v] must land the same as [u, v], and a
            # verdict over the whole name would not. A name the aggregator
            # also uses under another line is still a payee it knows there:
            # every line that cannot overrule it keeps the name's own path,
            # so a name under two lines neither of which has agreed with the
            # aggregator stays one merchant.
            doubt: dict = {}
            if (unspoken and ident is None and not outlet
                    and " — " not in raw_key and not adopts):
                clean = merchant_dedup.canonical_merchant(raw_key, cities) or ""
                for r in group:
                    line = r["bank_name"]
                    if not (line or "").strip() or line == raw_key:
                        continue
                    if line not in doubt:
                        # the pure half of the test, asked here so a name
                        # the descriptor does contain settles in phase 1,
                        # where the adopters of that descriptor can see it.
                        # The CLEANED name counts as contained too: "The
                        # Juniper Market", "Juniper Market #12" and
                        # "Juniper Market Inc" are all the line's own payee
                        # wearing the noise the string clean exists to
                        # remove, not a stray guess about it.
                        doubt[line] = (None if (_descriptor_names(line, raw_key)
                                                or _descriptor_names(line, clean))
                                       else [])
                    if doubt[line] is not None:
                        doubt[line].append(r)
                doubt = {k: v for k, v in doubt.items() if v}
            overrulable = bool(doubt)
            # About to MINT: nothing authoritative has spoken for the key,
            # and no merchant answers to the name it cleans to — the shape
            # a feed renaming a payee it already knew arrives in. Before a
            # twin is minted, the ledger is asked whether these rows'
            # line, or the hold they settled, already belongs to someone
            # (identity_answers). Asked only here, so a name that already
            # has its merchant is decided exactly as before.
            canon = None
            if (machine and ident is None and not outlet
                    and " — " not in raw_key and not adopts):
                canon = (alias[0] if alias else None) or \
                    merchant_dedup.canonical_merchant(raw_key, cities) or raw_key
                fam = manual_family.get(canon)
                if fam and len({c for c, _ in fam}) == 1:
                    canon = None          # the person already named it
            return {"raw_key": raw_key, "group": group, "alias": alias,
                             "ident": ident, "outlet": outlet, "bank": bank,
                             "adopts": adopts, "overrulable": overrulable,
                             "lines": lines, "canon": canon, "minter": False,
                             "doubt": doubt}

        prepared = [_prepare(k, by_key[k], facts.get(k)) for k in sorted(by_key)]
        def _mark_minters(groups):
            named = {r["l"] for r in conn.execute(
                "SELECT DISTINCT lower(name) AS l FROM merchants "
                " WHERE merged_into IS NULL AND lower(name) = ANY(%s)",
                ([g["canon"].lower() for g in groups if g["canon"]],)).fetchall()}
            for g in groups:
                g["minter"] = bool(g["canon"]) and g["canon"].lower() not in named \
                    and _abbreviates_plaid_merchant(conn, g["canon"]) is None

        _mark_minters(prepared)

        # An entity the household has never seen would mint a merchant.
        # Where its rows' one bank line already has its merchant, that
        # merchant takes the entity instead, before any group is settled:
        # every group carrying the id then finds it by id, whatever order
        # the keys are walked in.
        for mid, ident in _first_entity_answers(conn, prepared).values():
            if _adopt_entity(conn, mid, ident):
                stats["line_kept"] = stats.get("line_kept", 0) + 1

        def _ask(g):
            named = g["bank"] != g["raw_key"]
            return {"bank": g["bank"] if g["lines"] == 1 else None,
                    "ids": [r["id"] for r in g["group"]],
                    "pending": all(r["is_pending"] for r in g["group"]),
                    "name": g["raw_key"] if named else None,
                    "clean": g["canon"] if named else None}

        def _settle(g, adopted, overruled=False):
            """Give one group its merchant, and record the decision.

            `adopted` is what the bank-descriptor lookup answered for this
            group, or None when it did not run or refused. `overruled`: the
            answer came from the descriptor AGAINST the group's own key, so
            the rows move, their own key is left unmapped, and the
            aggregator's name comes off them."""
            raw_key, group = g["raw_key"], g["group"]
            alias, ident, outlet = g["alias"], g["ident"], g["outlet"]
            mid = None
            if alias and alias[1] == "manual":
                # a person's answer outranks everything, Plaid included
                canon = alias[0]
                mid = alias[2] or _merchant_for_name(conn, canon, "manual", name_cache)
                conn.execute(
                    "UPDATE merchants SET name=%s, name_source='manual', "
                    "updated_at=now() WHERE id=%s AND name<>%s",
                    (canon, mid, canon))
            elif ident:
                mid = _upsert_plaid_merchant(conn, ident, plaid_cache)
                stats["plaid"] += len(group)
            elif alias and alias[1] == "llm" and not outlet:
                # a reviewed merge, for rows Plaid did not resolve. Never for
                # an outlet: a merge that folded "Northwind Club Gas" into the brand
                # can predate the outlet split and would undo it
                mid = alias[2] or _merchant_for_name(conn, alias[0], "llm", name_cache)
            else:
                # an app-made counterparty name ("Venmo — Casey Example",
                # "Zelle — …") is already the display form; the string
                # clean would strip the dash it was built with
                # the layer1 alias (merchant_dedup.apply owns it — it knows
                # the harvested per-merchant cities; this pass never writes
                # a canonical, so reading it back cannot poison a later pass)
                canon = (alias[0] if alias and alias[1] == "layer1" else None) or (
                    raw_key if (" — " in raw_key or outlet)
                    else merchant_dedup.canonical_merchant(raw_key, cities)) \
                    or raw_key
                # nothing authoritative has spoken for this string; if other
                # rows carry the same bank descriptor, take the merchant they
                # were already given rather than minting its twin
                mid = adopted
                fam = manual_family.get(canon) if mid is None else None
                if fam and len({c for c, _ in fam}) == 1:
                    # the person already named this spelling family
                    fcanon, fmid = next(iter(fam))
                    mid = fmid or _merchant_for_name(conn, fcanon, "manual", name_cache)
                    stats["manual_family"] = stats.get("manual_family", 0) + len(group)
                if mid is None:
                    mid = _merchant_for_name(conn, canon, "layer1", name_cache)
                stats["named"] += len(group)
                if outlet:
                    # the outlet's brand, when Plaid resolved it on the row
                    for r in group:
                        bi = plaid_identity(r["raw"])
                        if bi:
                            pid = _upsert_plaid_merchant(conn, bi, plaid_cache)
                            if pid != mid:
                                conn.execute(
                                    "UPDATE merchants SET parent_id=%s "
                                    "WHERE id=%s AND parent_id IS NULL",
                                    (pid, mid))
                            break
            # the alias row: raw key → merchant. This pass writes ONLY the
            # merchant_id — the canonical string belongs to whoever wrote it
            # (apply's layer1, a reviewer's llm, a person's manual) and a new
            # row for a string nobody mapped yet gets the merchant's name.
            mrow = conn.execute("SELECT name FROM merchants WHERE id=%s",
                                (mid,)).fetchone() if mid is not None else None
            if mrow is None:
                # belt to the alias LEFT JOIN above: whatever branch we took
                # handed back an id nothing answers to, so mint a merchant
                # from the string rather than write the dangling id onto
                # every row in the group
                mid = _merchant_for_name(conn, raw_key, "layer1", name_cache)
                mrow = conn.execute("SELECT name FROM merchants WHERE id=%s",
                                    (mid,)).fetchone()
            mname = mrow["name"]
            moved = overruled and adopted is not None and mid == adopted
            if not moved:
                conn.execute(
                    """INSERT INTO merchant_canonical (raw_merchant, canonical, method,
                                                       as_of, merchant_id)
                       VALUES (%s,%s,'layer1',now(),%s)
                       ON CONFLICT (tenant_id, raw_merchant) DO UPDATE SET
                           merchant_id = EXCLUDED.merchant_id
                        WHERE merchant_canonical.merchant_id
                              IS DISTINCT FROM EXCLUDED.merchant_id""",
                    (raw_key, mname, mid))
            else:
                stats["overruled"] = stats.get("overruled", 0) + len(group)
                # The key the rows DO carry from here on is the bank line,
                # so that is where the alias belongs — the same row an
                # unnamed charge on this line writes for itself.
                #
                # An existing row is re-pointed only when the string clean
                # wrote it: a machine mirror can carry no merchant at all
                # (the nightly pass mints one for a key before anything has
                # resolved it) or one that has since been pruned or
                # restored without its merchants, and leaving the key
                # mapping to nothing while rows carry it is the very gap
                # this write exists to close. Where it already names a live
                # merchant, every caller that overrules (the hold followers
                # and the doubted groups alike) filed the rows under THAT
                # one (see `_line_merchant`), so the update is a no-op; a
                # person's rename and a reviewed merge are never touched,
                # here as everywhere else in this module.
                conn.execute(
                    """INSERT INTO merchant_canonical (raw_merchant, canonical,
                                                       method, as_of, merchant_id)
                       VALUES (%s,%s,'layer1',now(),%s)
                       ON CONFLICT (tenant_id, raw_merchant) DO UPDATE SET
                           merchant_id = EXCLUDED.merchant_id
                        WHERE merchant_canonical.method = 'layer1'
                          AND merchant_canonical.merchant_id
                              IS DISTINCT FROM EXCLUDED.merchant_id""",
                    (g["bank"], mname, mid))
            ids = [r["id"] for r in group]
            if moved:
                # The aggregator's name comes OFF the rows. Writing the
                # merchant alone would file a row under one key while it
                # still ANSWERED to another: a rename of this merchant
                # would map the stray name to it, a real business of that
                # name would be dragged in, and renaming that business
                # would pull these rows back out. Moving the name aside
                # makes the row key on its bank line instead — here, and in
                # every reader, since a row with no aggregator name is a
                # shape they all already handle — so key → merchant stays
                # one answer. COALESCE so a second pass over an already
                # moved row cannot overwrite the name with nothing.
                conn.execute(
                    """UPDATE transactions
                          SET merchant_id = %s,
                              merchant_name_set_aside = COALESCE(
                                  merchant_name, merchant_name_set_aside),
                              merchant_name = NULL
                        WHERE id = ANY(%s)
                          AND (merchant_id IS DISTINCT FROM %s
                               OR merchant_name IS NOT NULL)""",
                    (mid, ids, mid))
            else:
                # a row already filed here is left as it is: the hourly
                # feed re-resolves its whole window, and a rewrite of an
                # unchanged row moves every stamp keyed on the ledger
                conn.execute(
                    "UPDATE transactions SET merchant_id=%s WHERE id = ANY(%s)"
                    " AND merchant_id IS DISTINCT FROM %s",
                    (mid, ids, mid))
            stats["rows"] += len(ids)

        # A posted charge repeating the stray name its own hold set aside is
        # the same purchase as the hold, and the hold's line has answered
        # for that name: the charge is filed as the hold was, name set
        # aside, its OWN line aliased. Decided row by row and before
        # anything else, because a key is not a purchase — a sync can carry
        # an unrelated charge the feed gave the same stray name under a line
        # of its own, and moving the group would file that one under the
        # hold's merchant too and alias its line there for good. Asked of
        # every group that is not already spoken for, minter or not, so the
        # answer is the same whichever of the two charges arrives first.
        followers = _hold_followers(
            conn, [r["id"] for g in prepared
                   if g["canon"] and g["bank"] != g["raw_key"]
                   for r in g["group"]])
        for g in prepared:
            follow: dict = {}
            for r in g["group"]:
                if r["id"] in followers:
                    follow.setdefault((r["bank_name"], followers[r["id"]]),
                                      []).append(r)
            if not follow:
                continue
            g["group"] = [r for r in g["group"] if r["id"] not in followers]
            for (line, mid), part in sorted(follow.items(),
                                            key=lambda kv: (kv[0][0], str(kv[0][1]))):
                # The hold decides THAT the charge's name comes off; where
                # it lands is a question about the key it carries from
                # then on, its own line. A line already filed under another
                # merchant keeps that answer, exactly as an overruled group
                # below does: filing the charge under the hold's merchant
                # would re-point the line's alias while the line's earlier
                # rows stayed behind.
                mid = _line_merchant(conn, line) or mid
                _settle({**g, "group": part, "bank": line}, mid, overruled=True)
        prepared = [g for g in prepared if g["group"]]
        # The followers have left their groups, so their lines must leave
        # the groups' evidence too. Still counted, a follower's line made
        # the stray name look like one the feed uses under two lines — a
        # payee it knows — so an unrelated charge sharing the sync was
        # minted under the stray name, where arriving in a sync of its own
        # (either side of the follower) it yields to its line. The
        # follower has by now moved to its own line's key, which is where
        # a separate sync would have found it; re-judging on the ledger
        # without it makes the answer the same whichever way the sync
        # bundled them.
        touched = {g["raw_key"] for g in prepared
                   if any(r["id"] in followers for r in by_key[g["raw_key"]])}
        if touched:
            refacts = _ledger_facts(touched, exclude=followers)
            prepared = [_prepare(g["raw_key"], g["group"], refacts.get(g["raw_key"]))
                        if g["raw_key"] in touched else g for g in prepared]
            _mark_minters([g for g in prepared if g["raw_key"] in touched])

        def _rest(g):
            """The group less the rows a line of their own may claim: they
            settle where the group would have had no line doubted it."""
            ids = {r["id"] for part in g["doubt"].values() for r in part}
            return {**g, "group": [r for r in g["group"] if r["id"] not in ids]}

        for g in prepared:
            if not (g["adopts"] or g["minter"]):
                rest = _rest(g)
                if rest["group"]:
                    _settle(rest, None)
        # The would-be minters next, their questions asked together against
        # what phase 1 left, before anything that reads their rows.
        minters = [g for g in prepared if g["minter"]]
        asked = [_ask(g) for g in minters]
        known = dict(zip((id(g) for g in minters),
                         identity_answers(conn, asked)))
        # An answer that came from a hold's set-aside name is a row's, not
        # the group's: the rows it vouches for were filed above, and any
        # left here (refused there) must not carry the whole group — and
        # the stray name's alias — into the hold's merchant.
        for g, a in zip(minters, asked):
            if a.get("set_aside"):
                known[id(g)] = None
        for g in minters:
            rest = _rest(g)
            if rest["group"]:
                _settle(rest, known[id(g)])
        # The overrulable groups next, and before the adopters: one that is
        # refused mints a merchant under its descriptor, which an adopter of
        # that descriptor has to see. Lookups together, then writes, as below.
        # One question per (name, line): each line answers for its own rows
        # (see `doubt` in _prepare), and a line that refuses leaves its rows
        # on the name's own path — the minter's answer, as the rest had.
        doubted = [({**g, "group": part, "bank": line}, id(g))
                   for g in prepared if g["overrulable"]
                   for line, part in sorted(g["doubt"].items())]
        agreement = _agreement_evidence(
            conn, [(d["bank"], d["raw_key"]) for d, _ in doubted])
        verdicts = [_descriptor_overrules_enrichment(conn, d["bank"], d["raw_key"],
                                                     evidence=agreement)
                    for d, _ in doubted]
        for (d, gid), verdict in zip(doubted, verdicts):
            if verdict is not None:
                # The verdict decides THAT the rows move; where they land
                # is then a question about the key they will carry. Read
                # here rather than with the verdicts above because two
                # doubted groups on one line can only read the same answer
                # — the first writes the line's alias with the merchant the
                # second would have found anyway.
                verdict = _line_merchant(conn, d["bank"]) or verdict
                _settle(d, verdict, overruled=True)
            else:
                _settle(d, known.get(gid))
        adopters = [g for g in prepared if g["adopts"]]
        # every lookup before every adopter write, so the answers describe
        # the same state and none of them is an artefact of going second
        evidence = _descriptor_evidence(
            conn, [(g["bank"], [r["id"] for r in g["group"]])
                   for g in adopters])
        answers = [_merchant_by_bank_descriptor(
                       conn, g["bank"], [r["id"] for r in g["group"]],
                       evidence=evidence)
                   for g in adopters]
        # a line the ledger has no history for may still be a hold's longer
        # form of a posted line, or a posted charge whose hold was filed
        # already — the same questions a named group is asked. Read for
        # every adopter at once, reusing the line evidence read above, and
        # answered for the unsure ones only: reading just the unsure would
        # make the pass's reads depend on which lines happen to be new, so
        # a sync would cost more on the day a payee first appears.
        unsure = {n for n, (g, a) in enumerate(zip(adopters, answers))
                  if a is None and not (evidence.get(g["bank"]) or {}).get("mids")}
        for n, a in enumerate(identity_answers(
                conn, [{**_ask(g), "skip": n not in unsure,
                        **({} if all(r["is_pending"] for r in g["group"])
                           else {"bank": None})}
                       for n, g in enumerate(adopters)],
                evidence=evidence)):
            if n in unsure:
                answers[n] = a
        # Still unanswered: no row shares the exact line and no hold
        # vouches for it. The line may yet be one the ledger knows under
        # another spelling — a statement export's row of a payment the feed
        # also carries, the lead-in on one and the amount inside the other —
        # and then the rows the aggregator named under that CLEANED line
        # say whose it is (`_cleaned_line_evidence`; the same tests as the
        # exact line). Asked last, so an exact line always answers first,
        # and never for a spelling family a person has named: their name
        # for it is the answer `_settle` gives.
        def _person_named(g):
            fam = manual_family.get(
                merchant_dedup.canonical_merchant(g["raw_key"], cities) or "")
            return bool(fam) and len({c for c, _ in fam}) == 1

        open_ = [n for n, (g, a) in enumerate(zip(adopters, answers))
                 if a is None and not _person_named(g)]
        if open_:
            by_clean = _cleaned_line_evidence(
                conn, [(adopters[n]["bank"],
                        [r["id"] for r in adopters[n]["group"]])
                       for n in open_], cities,
                deciding=[r["id"] for g in adopters for r in g["group"]])
            for n in open_:
                g = adopters[n]
                if g["bank"] in by_clean:
                    answers[n] = _merchant_by_bank_descriptor(
                        conn, g["bank"], [r["id"] for r in g["group"]],
                        evidence=by_clean)
                    if answers[n] is not None:
                        stats["cleaned_line"] = (stats.get("cleaned_line", 0)
                                                 + len(g["group"]))
        for g, answer in zip(adopters, answers):
            _settle(g, answer)
        waiting = _pins_follow(conn, txn_ids, list(by_key))
        if waiting:
            stats["pins_unfiled"] = waiting
    if txn_ids is None:
        stats["pruned"] = prune_empty(conn)
    after = conn.execute("SELECT count(*) AS n FROM merchants").fetchone()["n"]
    stats["created"] = after - before + stats.get("pruned", 0)
    return stats


def _pins_follow(conn, txn_ids, keys) -> int:
    """File every pinned row the pass could have left behind under the
    merchant its key's alias now names; the count that could not be.

    A pinned row (merchant_sql.PINNED) is skipped by `resolve`, so it is
    filed here, by its key, after the pass has written its aliases: key ->
    merchant stays a function for pinned rows too, whatever the pass
    moved. The rows are the pass's own (`txn_ids`; None is the whole
    ledger) and every pinned row carrying a key the pass decided (`keys`).
    Where the key's alias names no live merchant the row keeps the
    merchant it has and is counted; nothing is minted for it.

    Called inside resolve's locked transaction. A household that never
    answered a payee question has no such row and pays one indexed read."""
    if not conn.execute("SELECT 1 FROM payee_answers LIMIT 1").fetchone():
        return 0
    scope, args = "", []
    if txn_ids is not None:
        scope = f" AND (t.id = ANY(%s) OR {merchant_sql.RAW_KEY} = ANY(%s))"
        args = [list(txn_ids), [k for k in keys if k != "?"]]
    rows = conn.execute(
        f"""SELECT t.id, {merchant_sql.RAW_KEY} AS raw_key, t.merchant_id
              FROM transactions t
             WHERE t.removed = 0 AND {merchant_sql.PINNED}{scope}""",
        args).fetchall()
    if not rows:
        return 0
    alias = {r["raw_merchant"]: r["merchant_id"] for r in conn.execute(
        "SELECT raw_merchant, merchant_id FROM merchant_canonical"
        " WHERE raw_merchant = ANY(%s) AND merchant_id IS NOT NULL",
        (list({r["raw_key"] for r in rows}),)).fetchall()}
    live = _survivors(conn, alias.values())
    waiting = 0
    for r in rows:
        home = live.get(alias.get(r["raw_key"]))
        if home is None:
            waiting += 1
        elif home != r["merchant_id"]:
            conn.execute("UPDATE transactions SET merchant_id = %s"
                         " WHERE id = %s", (home, r["id"]))
    return waiting


def fold_twins(conn, limit: int = 50) -> dict:
    """Fold live merchants that share one name into one row.

    Two live rows with the same name are one merchant the ledger shows
    twice under one label: every surface that groups by name already
    treats them as one, and every surface keyed on the row (a bill's
    identity, a rule) sees two. A restore can leave such a pair behind.
    Nightly,
    bounded, idempotent.

    The survivor is the Plaid-backed row, else the manually named one,
    else the oldest. The loser keeps its row and points at the survivor
    (`merged_into`), so everything holding its id — a bill's identity, a
    merge chain — follows it; its rows, aliases and children move; the
    survivor gains a logo or site it lacked. Two rows that BOTH carry a
    Plaid entity are two businesses that happen to share a name and are
    left alone; so is any group with an outlet (a fuel arm is its own
    merchant by design, and its name already differs from the brand's)."""
    stats = {"groups": 0, "folded": 0, "skipped_entities": 0, "skipped_moved": 0}
    groups = conn.execute(
        """SELECT lower(name) AS lname, array_agg(id ORDER BY
                      (plaid_entity_id IS NULL), (name_source <> 'manual'),
                      created_at) AS ids,
                  count(*) FILTER (WHERE plaid_entity_id IS NOT NULL) AS entities
             FROM merchants
            WHERE merged_into IS NULL AND parent_id IS NULL
            GROUP BY lower(name) HAVING count(*) > 1
            ORDER BY lower(name) LIMIT %s""", (limit,)).fetchall()
    for g in groups:
        stats["groups"] += 1
        if g["entities"] > 1:
            stats["skipped_entities"] += 1
            continue
        survivor, losers = g["ids"][0], list(g["ids"][1:])
        with conn.transaction():
            _lock_identity(conn)
            # a fold may carry person rules: the people lock next, before
            # anything is read (unbounded: the nightly pass waits)
            from . import people as _people
            _people._lock(conn)
            # The groups above were read with no lock held. A merge or a
            # rename from the Merchants page (POST /merchants/merge,
            # /merchants/rename) can land in the gap, and it moves rows and
            # writes merged_into itself — folding on the stale reading
            # would overwrite that pointer and drag the rows back. So ask
            # again, now that the lock says nobody else is writing, and
            # keep only members that are still live and still share the
            # survivor's name. The group re-forms on the next run.
            live = {r["id"]: r for r in conn.execute(
                "SELECT id, lower(name) AS lname, plaid_entity_id FROM merchants "
                "WHERE id = ANY(%s) AND merged_into IS NULL AND parent_id IS NULL",
                ([survivor] + losers,)).fetchall()}
            if survivor not in live:
                stats["skipped_moved"] += 1
                continue
            lname = live[survivor]["lname"]
            losers = [x for x in losers
                      if x in live and live[x]["lname"] == lname]
            # and a loser that has since gained a Plaid entity makes this
            # the two-businesses-one-name group the pass leaves alone
            if not losers or sum(1 for x in [survivor] + losers
                                 if live[x]["plaid_entity_id"]) > 1:
                stats["skipped_moved"] += 1
                continue
            # person rules follow first, while the charges still carry the
            # losers' ids and the ones that change person can be counted
            from . import attribution
            attribution.follow_merchant(conn, losers, survivor, conn.execute(
                "SELECT name FROM merchants WHERE id = %s",
                (survivor,)).fetchone()["name"])
            conn.execute("UPDATE transactions SET merchant_id=%s "
                         "WHERE merchant_id = ANY(%s)", (survivor, losers))
            conn.execute("UPDATE merchant_canonical SET merchant_id=%s "
                         "WHERE merchant_id = ANY(%s)", (survivor, losers))
            conn.execute("UPDATE merchants SET parent_id=%s "
                         "WHERE parent_id = ANY(%s)", (survivor, losers))
            conn.execute(
                """UPDATE merchants s
                      SET logo_url = COALESCE(s.logo_url, l.logo_url),
                          website = COALESCE(s.website, l.website),
                          phone = COALESCE(s.phone, l.phone),
                          updated_at = now()
                     FROM merchants l
                    WHERE s.id = %s AND l.id = ANY(%s)
                      AND (s.logo_url IS NULL OR s.website IS NULL
                           OR s.phone IS NULL)""", (survivor, losers))
            # a loser's entity would violate the one-entity-per-row index
            # on the survivor; it can only be a loser when the survivor has
            # none (else the group was skipped), so it moves across
            conn.execute(
                """UPDATE merchants s SET plaid_entity_id = l.plaid_entity_id,
                          updated_at = now()
                     FROM merchants l
                    WHERE s.id = %s AND l.id = ANY(%s)
                      AND s.plaid_entity_id IS NULL
                      AND l.plaid_entity_id IS NOT NULL""", (survivor, losers))
            # merged_into IS NULL: belt to the re-read above, so a pointer
            # somebody else wrote is never overwritten by this one
            conn.execute("UPDATE merchants SET plaid_entity_id = NULL, "
                         "merged_into=%s, updated_at=now() "
                         "WHERE id = ANY(%s) AND merged_into IS NULL",
                         (survivor, losers))
            # a merge offer the household answered follows the merchant
            from . import merchant_merge
            merchant_merge.follow_merged(conn, losers, survivor)
            # A 1099 vendor mark is held by merchant id. The loser keeps
            # only a pointer and is pruned once nothing else holds it, so
            # its marks move to the survivor now, folding where the
            # survivor already has one — only one mark per merchant stands.
            from . import selfemploy
            sname = conn.execute("SELECT name FROM merchants WHERE id = %s",
                                 (survivor,)).fetchone()["name"]
            selfemploy.follow_merchant(conn, sname, losers,
                                       (survivor, sname), [])
        stats["folded"] += len(losers)
    return stats


def prune_empty(conn) -> int:
    """Delete merchants nothing points at — no row, no alias, no child, no
    merged-away merchant naming them as survivor. A full pass can leave
    such rows behind when identity moved (a rename that merged, a re-resolve
    with better rules); they would otherwise clutter name matching.

    REMOVED transactions are cleared first. They do not hold a merchant
    alive — nothing displays them — but they do carry its id, and deleting
    the merchant out from under them would leave the only pointers in the
    schema that name nothing at all.

    Rows on shadow (linked non-primary / hidden) accounts DO hold a
    merchant alive. They are excluded from money aggregates, not from the
    schema: they keep a merchant_id, and pruning past them would delete a
    merchant the surviving pointers still name.

    A merged-away merchant that a BILL still names is held too. A bill's
    identity is a merchant id kept in its own JSON, with no foreign key, and
    it follows `merged_into` to the survivor — but only once the nightly
    bill pass has rewritten it, and that pass runs before this one. Pruned
    in between, the pointer is gone before anything read it: the bill is
    left holding an id nothing answers to and a fallback name no live
    merchant carries. The hold lasts one night; the row goes on the pass
    after the bill let go of it. A merchant a 1099 vendor mark or a person
    rule names is held for as long as it is named (_HELD_BY_A_MARK,
    _HELD_BY_A_RULE).

    Under the household's identity lock, and in one transaction, because
    "nothing points here" is only true for as long as nobody else is
    resolving. A sync's resolve runs in its own single-flight domain from
    the nightly sweep, so the two really do overlap; under READ COMMITTED
    the other pass can have chosen a merchant this one is about to delete
    and not yet written the row or the alias that would have held it alive,
    and then writes a merchant_id naming nothing. The lock is the same one
    resolve() takes, and this takes no other, so there is no pair of locks
    to deadlock on."""
    with conn.transaction():
        _lock_identity(conn)
        return _prune_empty_locked(conn)


# A merged-away merchant whose id an identity outside the merchant tables
# still carries — a bill's `merchant_refs`. `{m}` is the merchant's id.
_HELD_BY_A_BILL = """(SELECT 1 FROM merchants h
                       WHERE h.id = {m} AND h.merged_into IS NOT NULL
                         AND EXISTS (SELECT 1 FROM bills b
                                      WHERE b.raw -> 'merchant_refs' @> jsonb_build_array(
                                                jsonb_build_object('id', h.id::text))))"""

# A merchant a 1099 vendor mark names. The mark follows its merchant
# through merged_into, and a rename later finds it by that id; pruned, the
# merchant would take the mark's link with it and the contractor would
# drop off the year-end list. Moves re-key marks as they go, so this holds
# only a merchant a mark still names.
_HELD_BY_A_MARK = """(SELECT 1 FROM vendor_1099 v WHERE v.merchant_id = {m})"""

# A merchant a person rule names ("this store is Robin's"). The rule is keyed
# by the merchant's id and nothing else, so with the merchant gone it could
# never apply again, even when the same payee's next charge arrives. A rule a
# merge set aside is a record, not an answer, and holds nothing.
_HELD_BY_A_RULE = """(SELECT 1 FROM person_rules pr
                       WHERE pr.kind = 'merchant' AND pr.key = {m}::text
                         AND (pr.disabled_reason IS NULL OR NOT starts_with(
                                  pr.disabled_reason, 'merged into ')))"""


def _prune_empty_locked(conn) -> int:
    """prune_empty's statements, for a caller already holding the lock."""
    conn.execute(
        f"""UPDATE transactions t SET merchant_id = NULL
            WHERE t.merchant_id IS NOT NULL AND t.removed <> 0
              AND NOT EXISTS (SELECT 1 FROM transactions o
                               WHERE o.merchant_id = t.merchant_id
                                 AND o.removed = 0)
              AND NOT EXISTS (SELECT 1 FROM merchant_canonical a
                               WHERE a.merchant_id = t.merchant_id)
              AND NOT EXISTS (SELECT 1 FROM merchants c
                               WHERE c.parent_id = t.merchant_id
                                  OR c.merged_into = t.merchant_id)
              AND NOT EXISTS {_HELD_BY_A_BILL.format(m="t.merchant_id")}
              AND NOT EXISTS {_HELD_BY_A_MARK.format(m="t.merchant_id")}
              AND NOT EXISTS {_HELD_BY_A_RULE.format(m="t.merchant_id")}""")
    return conn.execute(
        f"""DELETE FROM merchants m
            WHERE NOT EXISTS (SELECT 1 FROM transactions t
                               WHERE t.merchant_id = m.id AND t.removed = 0)
              AND NOT EXISTS (SELECT 1 FROM merchant_canonical a
                               WHERE a.merchant_id = m.id)
              AND NOT EXISTS (SELECT 1 FROM merchants c
                               WHERE c.parent_id = m.id OR c.merged_into = m.id)
              AND NOT EXISTS {_HELD_BY_A_BILL.format(m="m.id")}
              AND NOT EXISTS {_HELD_BY_A_MARK.format(m="m.id")}
              AND NOT EXISTS {_HELD_BY_A_RULE.format(m="m.id")}""").rowcount


class BeforeFeed(NamedTuple):
    """What `before_feed` found."""
    rows: dict      # transaction id -> (bank line, feed's name, merchant)
    stale: set      # those the merchant is not resolved from (see below)
    locked: bool    # were the offers and bills behind them locked


def before_feed(conn, txn_ids: list[str]) -> BeforeFeed:
    """The bank line, the feed's name and the merchant of each of these rows
    that already has one, for `resolve_again`: read before a feed writes the
    rows again, so a charge whose line it corrected is told from one it only
    put a name to.

    A row whose key is not one of its merchant's strings was written by an
    earlier pass whose resolver failed: what it read before is lost, and it
    is `stale`.

    Inside a caller's transaction the identity lock is taken here, before
    its rows: the resolver will want it, and the rows are written under it
    (SHARED_IDENTITY_LOCK). There (a pushed account, a locked import) the
    offers and bills those merchants hang on are locked here as well, before
    any row is written: approving an offer holds them while it stamps the
    charges, so asked for after the rows they would each wait on the
    other."""
    if txn_ids and conn.info.transaction_status != TransactionStatus.IDLE:
        _lock_identity(conn)
    rows = conn.execute(
        f"""SELECT t.id, t.name, t.merchant_name, t.merchant_id,
                   NOT EXISTS (SELECT 1 FROM merchant_canonical a
                                WHERE a.raw_merchant = {merchant_sql.RAW_KEY}
                                  AND a.merchant_id = t.merchant_id)
                   AND EXISTS (SELECT 1 FROM merchant_canonical a
                                WHERE a.merchant_id = t.merchant_id) AS stale
              FROM transactions t WHERE t.id = ANY(%s) AND t.removed = 0
               AND t.merchant_id IS NOT NULL""",
        (list(txn_ids),)).fetchall() if txn_ids else []
    had = {r["id"]: (r["name"], r["merchant_name"], r["merchant_id"])
           for r in rows}
    locked = bool(had) and (conn.info.transaction_status
                            != TransactionStatus.IDLE)
    if locked:
        from . import bills
        from . import people as _people
        _people._lock(conn)
        bills.lock_merchant_split(
            conn, _spoken_for(conn, {h[2] for h in had.values()}))
    return BeforeFeed(had, {r["id"] for r in rows if r["stale"]}, locked)


def resolve_again(conn, txn_ids: list[str], before: BeforeFeed | None = None
                  ) -> dict:
    """`resolve` for rows that may already have a merchant (Plaid Enrich, a
    feed sending charges again). `before` is what `before_feed` read ahead
    of the write; None when only names were added (Enrich).

    A feed that names a payee for the first time gives its charges to that
    name's merchant. Where that is the same payee under a new name, what the
    household said about it goes along (`_renamed_to` says when). In every
    other case it stays on the merchant it was said about, which is kept
    even with no charge left: a tax number, a 1099 mark or a person must
    never land on a payee nobody said it of, and a charge the feed corrects
    back finds everything where it was.

    Only a bill's link is also ADDED to the new merchant while the old one
    keeps it, since a link may name both: the bill goes on covering the
    charges it covered.

    Every door that resolves rows already resolved comes through here or
    through re_resolve_recleaned; `resolve` itself carries nothing."""
    if not txn_ids:
        return resolve(conn, txn_ids=txn_ids, only_unresolved=False)
    with conn.transaction():
        _lock_identity(conn)
        had = {r["id"]: r["merchant_id"] for r in conn.execute(
            "SELECT id, merchant_id FROM transactions "
            " WHERE id = ANY(%s) AND removed = 0 AND merchant_id IS NOT NULL",
            (list(txn_ids),)).fetchall()}
        if before is not None:
            # as a rename or a merge since then left them
            now = _survivors(conn, {h[2] for h in before.rows.values()})
            had |= {t: now[h[2]] for t, h in before.rows.items()
                    if now.get(h[2]) is not None}
        if not had:
            return resolve(conn, txn_ids=txn_ids, only_unresolved=False)
        # The people lock after identity and before anything is read that
        # may be carried; then the offers and bills, before any row moves
        # (re_resolve_recleaned takes the same three in the same order).
        from . import bills
        from . import people as _people
        _people._lock(conn)
        said = _spoken_for(conn, set(had.values()))
        if before is None or not before.locked:
            bills.lock_merchant_split(conn, said)
        stats = resolve(conn, txn_ids=txn_ids, only_unresolved=False)
        ids = [t for t, mid in had.items() if mid in said]
        if not ids:
            return stats
        lines = _BankLines(conn)
        stale = before.stale if before else set()
        went: dict = {}            # old merchant -> the rows it lost
        for r in conn.execute(
                f"SELECT t.id, t.merchant_id, t.name, t.merchant_name, "
                f"       {merchant_sql.RAW_KEY} AS raw "
                f"  FROM transactions t WHERE t.id = ANY(%s) AND t.removed = 0"
                f"   AND t.merchant_id IS NOT NULL ORDER BY t.id",
                (ids,)).fetchall():
            new = _survivor(conn, r["merchant_id"])
            if new is None or new == had[r["id"]]:
                continue
            line, name, _mid = (before.rows if before else {}).get(
                r["id"], (r["name"], None, None))
            if r["id"] in stale:
                line, name = _before_stale(conn, had[r["id"]], new,
                                           r["name"], ids, lines)
            went.setdefault(had[r["id"]], []).append({
                "into": new, "raw": r["raw"], "line": lines.of(r["name"]),
                "same_line": lines.of(line) == lines.of(r["name"]),
                # a name that only repeats the bank line is no name
                "same_name": name is None or name == r["merchant_name"]
                or lines.of(name) == lines.of(line)})
        for old in sorted(went, key=str):
            _follow_feed(conn, old, went[old], lines)
    return stats


def _before_stale(conn, old_mid, new_mid, now: str, ids: list,
                  lines: _BankLines) -> tuple:
    """(bank line, feed's name) a stale row most likely had, as far as the
    strings of its old merchant tell. One known by this bank line alone had
    no name. Of any other it is not known, "" for the name, which moves
    nothing but has the household asked; and a merchant with charges beside
    these is another payee, so the line was corrected."""
    known = {lines.of(a["raw_merchant"]) for a in conn.execute(
        "SELECT raw_merchant FROM merchant_canonical WHERE merchant_id = %s",
        (old_mid,)).fetchall()}
    if known == {lines.of(now)}:
        return now, None
    elsewhere = conn.execute(
        "SELECT 1 FROM transactions WHERE merchant_id = %s AND removed = 0 "
        "   AND NOT id = ANY(%s) LIMIT 1", (new_mid, ids)).fetchone()
    return (None if elsewhere else now), ""


class _BankLines:
    """Which merchants the charges under each bank line are filed with, read
    once, and only when a merchant the household spoke about lost a charge."""

    def __init__(self, conn):
        self.conn = conn
        self.cities = merchant_dedup.cities_for(conn)
        self._clean: dict = {}
        self._at = None

    def of(self, name) -> str:
        """A bank line with its store numbers and references cleaned off."""
        if name not in self._clean:
            self._clean[name] = (merchant_dedup.canonical_merchant(
                name or "", self.cities) or name or "").lower()
        return self._clean[name]

    def _read(self):
        if self._at is None:
            self._at = {}, {}
            for r in self.conn.execute(
                    "SELECT DISTINCT name, merchant_id, removed = 0 AS live "
                    "  FROM transactions WHERE merchant_id IS NOT NULL"
                    ).fetchall():
                line = self.of(r["name"])
                self._at[0].setdefault(r["merchant_id"], set()).add(line)
                if r["live"]:
                    self._at[1].setdefault(line, set()).add(r["merchant_id"])
        return self._at

    def under(self, mid) -> set:
        """Every line a merchant's charges came under, removed ones too."""
        return self._read()[0].get(mid, set())

    def merchants(self, line) -> set:
        """The merchants of the live charges under one line."""
        return self._read()[1].get(line, set())


def _follow_feed(conn, old_mid, rows: list[dict], lines: _BankLines) -> None:
    """What the household said about a merchant that just lost `rows` to a
    feed. Inside resolve_again's locked transaction."""
    from . import bills
    mine = {r["line"] for r in rows if r["same_line"]} | {
        lines.of(a["raw_merchant"]) for a in conn.execute(
            "SELECT raw_merchant FROM merchant_canonical "
            " WHERE merchant_id = %s", (old_mid,)).fetchall()}
    # a merchant whose every charge came under this one's lines is new: a
    # store with charges of its own is never the same payee renamed
    fresh = {m for m in {r["into"] for r in rows if r["same_line"]}
             if lines.under(m) <= mine and not _said_apart(conn, m, old_mid)}
    if not fresh:
        return
    name = {r["id"]: r["name"] for r in conn.execute(
        "SELECT id, name FROM merchants WHERE id = ANY(%s)",
        (sorted({old_mid, *fresh}, key=str),)).fetchall()}
    parts = [(str(m), name[m], sorted({r["raw"] for r in rows
                                       if r["into"] == m}))
             for m in sorted(fresh, key=str)]
    if not _renamed_to(conn, old_mid, rows, fresh, mine, lines):
        bills.follow_merchant_split(conn, old_mid, name[old_mid], parts,
                                    keep_old=True, wait=False)
        # and a 1099 mark that stays behind is asked about
        from . import selfemploy
        selfemploy.note_payments_moved(conn, old_mid, name[old_mid],
                                       [p[0] for p in parts])
        return
    # An offer is kept by name, which no pointer carries. The clean's own
    # aliases left on the old merchant name no live row and go along, or
    # they would keep it standing.
    bills.follow_merchant_split(conn, old_mid, name[old_mid], parts,
                                keep_old=False, wait=False)
    (new_mid, _name, raws), = parts
    conn.execute("UPDATE merchant_canonical SET merchant_id = %s "
                 " WHERE merchant_id = %s", (new_mid, old_mid))
    pair = _retire_into(conn, old_mid, new_mid, raws)
    if pair is not None:
        merchant_dedup._rekey_rules(conn, pair["from"], pair["into"])


def _renamed_to(conn, old_mid, rows: list[dict], fresh: set, mine: set,
                lines: _BankLines) -> bool:
    """Did the feed only put another name to `old_mid`? Yes when its last
    charge left, every one of them without a change to its bank line or to a
    name the feed had already given it, and all the charges under those
    lines, whichever pass moved them, are with one new merchant; and nothing
    says the old one is a payee of its own: an identity the feed gave it, a
    string a person or a reviewer mapped to it, a charge a person filed
    elsewhere. Anything less and the heir is not clear."""
    if len(fresh) != 1 or {r["into"] for r in rows} != fresh \
            or not all(r["same_line"] and r["same_name"] for r in rows):
        return False
    if set().union(*(lines.merchants(n) for n in mine)) != fresh:
        return False
    return not conn.execute(
        "SELECT m.plaid_entity_id IS NOT NULL OR EXISTS ("
        "         SELECT 1 FROM merchant_canonical a "
        "          WHERE a.merchant_id = m.id AND a.method <> 'layer1') "
        "       OR EXISTS (SELECT 1 FROM transactions t "
        "                   WHERE t.merchant_id = m.id AND t.removed = 0) "
        "       AS known FROM merchants m WHERE m.id = %s",
        (old_mid,)).fetchone()["known"]


def _said_apart(conn, mid, old_mid) -> bool:
    """Is anything stored about `mid` itself? A bill it shares with
    `old_mid`, and an offer to add it to one, are what an earlier pass over
    the same charges extended to it."""
    if _spoken_for(conn, {mid}, beside=old_mid):
        return True
    return conn.execute(
        "SELECT EXISTS (SELECT 1 FROM merchant_canonical a "
        "                WHERE a.merchant_id = %(m)s AND a.method <> 'layer1') "
        "    OR EXISTS (SELECT 1 FROM merchants c "
        "                WHERE c.id <> %(o)s "
        "                  AND (c.merged_into = %(m)s OR c.parent_id = %(m)s))"
        "    AS yes", {"m": mid, "o": old_mid}).fetchone()["yes"]


def _spoken_for(conn, mids, beside=None) -> set:
    """Which of these merchants something is stored about: a person rule, a
    1099 mark, a bill that pays them or a pending offer to add them to one,
    a category a person taught their name, an answered merge offer. With
    `beside`, bills that pay that merchant too do not count, nor offers."""
    return {r["id"] for r in conn.execute(
        f"""SELECT m.id FROM merchants m
             WHERE m.id = ANY(%(mids)s) AND m.merged_into IS NULL
               AND (EXISTS {_HELD_BY_A_RULE.format(m="m.id")}
                 OR EXISTS {_HELD_BY_A_MARK.format(m="m.id")}
                 OR EXISTS (SELECT 1 FROM vendor_1099 v
                             WHERE v.merchant_id IS NULL
                               AND lower(v.merchant) = lower(m.name))
                 OR EXISTS (SELECT 1 FROM bills b
                             WHERE b.raw -> 'merchant_refs' @> jsonb_build_array(
                                       jsonb_build_object('id', m.id::text))
                               AND NOT COALESCE(
                                   b.raw -> 'merchant_refs' @> jsonb_build_array(
                                       jsonb_build_object('id', %(beside)s::text)),
                                   false))
                 OR (%(beside)s::text IS NULL AND EXISTS (
                       SELECT 1 FROM bill_proposals o
                        WHERE o.status = 'pending' AND o.kind = 'merchant'
                          AND lower(COALESCE(o.evidence->>'merchant_name',
                                             o.payee)) = lower(m.name)))
                 OR EXISTS (SELECT 1 FROM merchant_categories c
                             WHERE c.source = 'user'
                               AND lower(c.merchant) = lower(m.name))
                 OR EXISTS (SELECT 1 FROM merchant_merge_proposals p
                             WHERE p.status IN ('rejected', 'approved')
                               AND m.id IN (p.from_merchant_id,
                                            p.into_merchant_id)))""",
        {"mids": list(mids), "beside": beside and str(beside)}).fetchall()}


def re_resolve_recleaned(conn, was: dict) -> list[dict]:
    """Move the rows of raw keys whose layer-1 canonical just changed to the
    merchant that string now names, and leave a pointer behind.

    `was` maps each such key to the merchant id its alias carried BEFORE
    the change (None when it had none). A plain re-resolve moves the rows
    and lets the next prune delete the merchant they left, which is right
    for the ledger and wrong for everything holding that merchant's id
    where the prune cannot see it: a bill's identity is orphaned, and so is
    anything stored under the old NAME, since no live merchant answers to
    it any more. So an emptied merchant is marked merged into the one its
    rows went to, exactly as a person's merge leaves it, and takes across
    the logo, site and phone the survivor lacks.

    One locked transaction: the emptiness test reads and then writes on
    the answer, like prune_empty, and a full pass pruning in between would
    delete the row before it could be pointed anywhere.

    A clean that SPLITS a merchant — its strings now name several
    merchants, or only some of them moved — has no one survivor to retire
    it into, and choosing one would silently change which charges a bill,
    a category rule or a 1099 mark covers: the other parts would lose
    them. So nothing is retired; every part gets a copy instead
    (`_follow_split`), and each moved string is journalled so the Merchants
    page can undo it.

    Returns [{"from": old name, "into": survivor's name}] per merchant
    retired, for callers with name-keyed state of their own to move."""
    retired: list[dict] = []
    if not was:
        return retired
    raws = list(was)
    with conn.transaction():
        _lock_identity(conn)
        # a person rule on a merchant losing strings follows them: the
        # people lock after identity, before anything is read or moved;
        # unbounded, as the nightly pass that runs this waits
        from . import people as _people
        _people._lock(conn)
        # the offers and bills a split rewrites are locked before any row
        # moves, in id order, as rename() takes them: an approval holds
        # its offer and its bill while it stamps that bill's charges
        from . import bills
        bills.lock_merchant_split(conn, [m for m in was.values() if m])
        ids = [r["id"] for r in conn.execute(
            f"SELECT t.id FROM transactions t "
            f" WHERE {merchant_sql.RAW_KEY} = ANY(%s) "
            f"   AND t.removed = 0", (raws,)).fetchall()]
        if not ids:
            return retired
        resolve(conn, txn_ids=ids, only_unresolved=False)
        now = {r["raw_merchant"]: r["merchant_id"] for r in conn.execute(
            "SELECT raw_merchant, merchant_id FROM merchant_canonical "
            " WHERE raw_merchant = ANY(%s)", (raws,)).fetchall()}
        # where each old merchant's strings went, read in full before
        # anything is retired: old merchant -> {survivor: [raw keys]}
        went: dict = {}
        for raw_key in sorted(raws):
            old_mid, new_mid = was[raw_key], now.get(raw_key)
            if old_mid is None or new_mid is None:
                continue
            new_mid = _survivor(conn, new_mid)
            if new_mid is None or new_mid == old_mid:
                continue
            went.setdefault(old_mid, {}).setdefault(new_mid, []).append(raw_key)
        for old_mid in sorted(went, key=str):
            parts = went[old_mid]
            left = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM transactions "
                "                WHERE merchant_id=%s AND removed=0) "
                "    OR EXISTS (SELECT 1 FROM merchant_canonical "
                "                WHERE merchant_id=%s) AS left",
                (old_mid, old_mid)).fetchone()["left"]
            if len(parts) > 1 or left:
                _follow_split(conn, old_mid, parts, keep_old=bool(left))
                continue
            new_mid = next(iter(parts))
            pair = _retire_into(conn, old_mid, new_mid, sorted(
                r for r in raws if was[r] == old_mid))
            if pair is not None:         # else it still has rows or aliases
                retired.append(pair)
    return retired


def _retire_into(conn, old_mid, new_mid, raws: list[str]) -> dict | None:
    """Retire a merchant whose every string and charge just went to one
    other, `raws` being the strings: the pointer a bill follows, the logo,
    site and phone the survivor lacks, the 1099 marks and the person rules.
    Returns {"from": old name, "into": survivor's name}, for the category
    rules kept under the name, or None when something still points at the
    old merchant. Inside the caller's locked transaction."""
    _retire_if_empty(conn, old_mid, new_mid)
    pair = conn.execute(
        "SELECT o.name AS old, s.name AS new "
        "  FROM merchants o JOIN merchants s ON s.id = o.merged_into "
        " WHERE o.id = %s AND s.id = %s", (old_mid, new_mid)).fetchone()
    if pair is None:
        return None
    conn.execute(
        """UPDATE merchants s
              SET logo_url = COALESCE(s.logo_url, l.logo_url),
                  website = COALESCE(s.website, l.website),
                  phone = COALESCE(s.phone, l.phone),
                  updated_at = now()
             FROM merchants l
            WHERE s.id = %s AND l.id = %s
              AND (s.logo_url IS NULL OR s.website IS NULL
                   OR s.phone IS NULL)""", (new_mid, old_mid))
    # A 1099 vendor mark is held by merchant id, and the pointer
    # left behind already carries a lone mark across. Two marks —
    # one made for each merchant while the list showed them apart —
    # would both follow the survivor, where only one mark per
    # merchant may stand; fold them the way a person's merge does.
    from . import selfemploy
    selfemploy.follow_merchant(conn, pair["old"], [old_mid],
                               (new_mid, pair["new"]), raws)
    return {"from": pair["old"], "into": pair["new"]}


def _follow_split(conn, old_mid, parts: dict, *, keep_old: bool) -> None:
    """Copy what the old merchant held to every merchant its strings went
    to — the bills that paid it, the pending offers to add it to a bill,
    the category rules under its name, its 1099 marks — and journal each moved string as a rename from the old
    name, so undoing it puts the string, and what it carried, back.

    The old merchant is not marked merged into any part. While it keeps
    rows (`keep_old`) it keeps its own refs, rule and mark; once empty it
    loses them here, after every part has its copy, and the next prune
    takes it. Called inside re_resolve_recleaned's locked transaction."""
    from . import bills, merchant_dedup, selfemploy
    old = conn.execute("SELECT name FROM merchants WHERE id = %s",
                       (old_mid,)).fetchone()
    if old is None:
        return
    old_name = old["name"]
    named = []
    for sid in sorted(parts, key=str):
        s = conn.execute("SELECT id::text AS id, name FROM merchants "
                         " WHERE id = %s", (sid,)).fetchone()
        if s is not None:
            named.append((s["id"], s["name"], sorted(parts[sid])))
    if not named:
        return
    bills.follow_merchant_split(conn, old_mid, old_name, named, keep_old)
    notes = merchant_dedup._copy_rules_on_split(
        conn, old_name, old_mid, [n for _, n, _ in named], keep_old)
    selfemploy.follow_merchant_split(conn, old_mid, old_name, named, keep_old)
    for _sid, sname, mine in named:
        canon = {r["raw_merchant"]: r["canonical"] for r in conn.execute(
            "SELECT raw_merchant, canonical FROM merchant_canonical "
            " WHERE raw_merchant = ANY(%s)", (mine,)).fetchall()}
        journal = [r for r in mine if canon.get(r)]
        if not journal:
            continue
        ids = [r["id"] for r in conn.execute(
            "INSERT INTO merchant_renames (raw_merchant, from_canonical, "
            "                              to_canonical) "
            "SELECT r, %s, c FROM unnest(%s::text[], %s::text[]) AS j(r, c) "
            "RETURNING id",
            (old_name, journal, [canon[r] for r in journal])).fetchall()]
        # every row carries a note, even an empty one: a row without one
        # is what the repair of renames made before rules followed walks
        merchant_dedup._journal_note(conn, notes[sname], ids)


def reconcile_raws(conn, raws: list[str]) -> dict:
    """`_reconcile` for a move forward (a rename, a merge, a reviewed name
    map): a person rule the old merchant holds follows its strings."""
    return _reconcile(conn, raws, carry_rules=True)


def reconcile_raws_back(conn, raws: list[str]) -> dict:
    """`_reconcile` for an undo: the strings go back, and no rule is
    carried forward with them — the undo replays the rename's own journal
    of the person rules it moved (merchant_dedup.undo)."""
    return _reconcile(conn, raws, carry_rules=False)


def _reconcile(conn, raws: list[str], *, carry_rules: bool) -> dict:
    """After a rename/merge/undo touched these raw keys, re-point their rows
    at the merchant their (new) canonical names.

    A whole-merchant rename keeps the merchant (and its logo): when every
    alias of the rows' current merchant now carries the same new name and no
    other merchant has that name, the merchant itself is renamed. Otherwise
    the raws move to the merchant with that name (a merge — the source
    merchant is left pointing at the survivor once it has no rows) or to a
    fresh one (a split)."""
    stats = {"raws": 0, "renamed": 0, "moved": 0}
    if not raws:
        return stats
    with conn.transaction():
        # The same household lock resolve() takes, before the rows are
        # read, so a concurrent pass re-reads what this one wrote.
        _lock_identity(conn)
        # Every move of a bank string between merchants comes through
        # here (a rename, a merge, an undo, a reviewed name map), and a
        # person rule held by the merchant follows the string: the people
        # lock next, before anything is read (unbounded; a door took it
        # bounded first, and the re-take is free).
        from . import people as _people
        _people._lock(conn)
        held = _rule_holders(conn, raws) if carry_rules else {}
        # LEFT JOIN and chain-follow for the same reason resolve() does: the
        # id on an alias may name a merchant that was merged away, or (from
        # a restored archive) one that never arrived
        cur = {}
        for r in conn.execute(
                "SELECT a.raw_merchant, a.canonical, m.id AS merchant_id, "
                "       m.merged_into "
                "  FROM merchant_canonical a "
                "  LEFT JOIN merchants m ON m.id = a.merchant_id "
                " WHERE a.raw_merchant = ANY(%s)", (raws,)).fetchall():
            omid = r["merchant_id"]
            if omid is not None and r["merged_into"] is not None:
                omid = _survivor(conn, omid)
            cur[r["raw_merchant"]] = (r["canonical"], omid)
        # rows whose alias row was deleted (undo of a first mapping) fall back
        # to a fresh resolve
        orphan = [r for r in raws if r not in cur]
        moves: dict = {}                  # raw key -> merchant its rows go to
        left: dict = {}                   # merchant a raw left -> where to
        for raw_key, (canon, old_mid) in cur.items():
            target = _find_by_name(conn, canon)
            if target is None and old_mid is not None:
                # does the whole old merchant now go by this name?
                others = conn.execute(
                    "SELECT count(*) AS n FROM merchant_canonical "
                    "WHERE merchant_id=%s AND lower(canonical) <> lower(%s)",
                    (old_mid, canon)).fetchone()["n"]
                if others == 0:
                    conn.execute(
                        "UPDATE merchants SET name=%s, name_source='manual', "
                        "updated_at=now() WHERE id=%s", (canon, old_mid))
                    target = old_mid
                    stats["renamed"] += 1
            if target is None:
                target = _create(conn, canon, "manual")
            if target != old_mid:
                stats["moved"] += 1
            conn.execute("UPDATE merchant_canonical SET merchant_id=%s "
                         "WHERE raw_merchant=%s", (target, raw_key))
            moves[raw_key] = target
            stats["raws"] += 1
            if old_mid is not None and old_mid != target:
                left[old_mid] = target       # the last mover, as before
        if moves:
            # One pass over the ledger for every raw key at once. Nothing
            # indexes the identity-key expression, so a statement per key
            # read the whole ledger once per key — a merchant shown for
            # thousands of distinct bank lines turned one rename into
            # minutes inside this locked transaction.
            keys = list(moves)
            conn.execute(
                f"""UPDATE transactions t SET merchant_id = m.target
                      FROM unnest(%s::text[], %s::uuid[]) AS m(raw, target)
                     WHERE {merchant_sql.RAW_KEY} = m.raw
                       AND t.removed = 0""",
                (keys, [moves[k] for k in keys]))
        # only once every row has moved can "does anything still point
        # here" be asked of the merchants the raws left
        for old_mid, target in left.items():
            _retire_if_empty(conn, old_mid, target)
        if orphan:
            # every row with that raw key, shadow accounts included — a
            # rename must reach both copies of a dual-linked account or the
            # shadow keeps the old name and shows it after a failover
            ids = [r["id"] for r in conn.execute(
                f"SELECT t.id FROM transactions t "
                f"WHERE {merchant_sql.RAW_KEY} = ANY(%s) "
                "AND t.removed = 0", (orphan,)).fetchall()]
            resolve(conn, txn_ids=ids, only_unresolved=False)
            stats["raws"] += len(orphan)
        if held:
            _rules_follow_strings(conn, raws, held)
    return stats


def _rule_holders(conn, raws: list[str]) -> dict:
    """{raw key: merchant id} for each of `raws` whose rows sit under a
    merchant holding a person rule — read before a move, so the move can
    carry the rule. Empty (and no ledger read) when the household has no
    merchant rule."""
    if not conn.execute("SELECT 1 FROM person_rules WHERE kind = 'merchant' "
                        "LIMIT 1").fetchone():
        return {}
    return {r["raw"]: r["mid"] for r in conn.execute(
        f"""WITH held AS MATERIALIZED (
                SELECT DISTINCT {merchant_sql.RAW_KEY} AS raw,
                       t.merchant_id::text AS mid, mm.name AS stands
                  FROM transactions t JOIN merchants mm ON mm.id = t.merchant_id
                 WHERE {merchant_sql.RAW_KEY} = ANY(%s) AND t.removed = 0
                   AND t.merchant_id::text IN (SELECT key FROM person_rules
                                                WHERE kind = 'merchant')),
            judged AS MATERIALIZED (
                SELECT raw, mid,
                       {merchant_sql.key_is_its_own('held.raw', 'held.stands')}
                           AS own
                  FROM held)
            SELECT raw, mid FROM judged
               -- or it stays with the merchant that has it, and this one
               -- is being folded into that
             WHERE own OR EXISTS (
                        SELECT 1 FROM merchant_canonical a
                          JOIN merchants h ON h.id = a.merchant_id
                         WHERE a.raw_merchant = judged.raw
                           AND lower(a.canonical) = lower(h.name))
             ORDER BY own DESC, mid""",    # the one being folded in, last
        (raws,)).fetchall()}


def _rules_follow_strings(conn, raws: list[str], held: dict) -> None:
    """After `raws` moved: a merchant that lost strings hands its person
    rule to where they went — moved to the survivor when it was retired
    into it (the survivor's own rule stands, the other is turned off
    saying so), copied to each new home while it keeps rows of its own."""
    from . import attribution
    now: dict = {}
    for r in conn.execute(
            f"""SELECT DISTINCT {merchant_sql.RAW_KEY} AS raw,
                       t.merchant_id::text AS mid
                  FROM transactions t
                 WHERE {merchant_sql.RAW_KEY} = ANY(%s) AND t.removed = 0
                   AND t.merchant_id IS NOT NULL""",
            (list(held),)).fetchall():
        now.setdefault(r["raw"], set()).add(r["mid"])
    went: dict = {}
    for raw, old in held.items():
        for new in now.get(raw, ()):
            if new != old:
                went.setdefault(old, set()).add(new)
    for old in sorted(went):
        into = _survivor(conn, old)
        if into is not None and str(into) != old \
                and str(into) in went[old] and len(went[old]) == 1:
            name = conn.execute("SELECT name FROM merchants WHERE id = %s",
                                (into,)).fetchone()["name"]
            attribution.follow_merchant(conn, [old], str(into), name,
                                        sorted(r for r in held
                                               if held[r] == old))
        else:
            attribution.follow_merchant_split(
                conn, old, sorted(went[old]), keep_old=True)


def _retire_if_empty(conn, mid, survivor) -> None:
    """A merchant that no row and no alias points at any more is marked
    merged into the survivor (kept for undo/history, hidden from lists).

    The survivor recorded is the END of its own merge chain, so repeated
    merges never build A→B→C: every reader would have to walk it, and a
    restore could reimport it as a cycle.

    Called only from inside a locked transaction (reconcile_raws,
    re_resolve_recleaned, resolve_again), and it must stay that way: like
    prune_empty it reads "does anything still point here" and then writes on
    the answer, which a concurrent resolve can invalidate between the two."""
    survivor = _survivor(conn, survivor) or survivor
    if survivor == mid:
        return                       # a merchant is never merged into itself
    # Counts every row, shadow accounts included — this is a liveness test
    # ("does anything still point here"), not a figure anyone reads. A
    # shadow row is a pointer.
    n = conn.execute(
        "SELECT (SELECT count(*) FROM transactions WHERE merchant_id=%s AND removed=0) "
        "+ (SELECT count(*) FROM merchant_canonical WHERE merchant_id=%s) AS n",
        (mid, mid)).fetchone()["n"]
    if n == 0 and conn.execute(
            "UPDATE merchants SET merged_into=%s, updated_at=now() "
            "WHERE id=%s AND merged_into IS NULL", (survivor, mid)).rowcount:
        # a merge offer the household answered follows the merchant
        from . import merchant_merge
        merchant_merge.follow_merged(conn, [mid], survivor)


def stats(conn) -> dict:
    """How resolved the ledger is — for the doctor page and the rehearsal.

    Deliberately counts the WHOLE ledger, shadow rows included: this
    answers "did the resolver reach every row it has to write", and the
    rows it has to write include the ones on linked non-primaries. It is
    a coverage ratio, never a money figure and never a per-merchant count
    shown beside an amount."""
    r = conn.execute(
        """SELECT count(*) AS rows,
                  count(*) FILTER (WHERE t.merchant_id IS NOT NULL) AS resolved,
                  count(*) FILTER (WHERE m.logo_url IS NOT NULL) AS with_logo,
                  count(DISTINCT t.merchant_id) AS merchants,
                  count(DISTINCT t.merchant_id) FILTER (WHERE m.plaid_entity_id IS NOT NULL) AS plaid_merchants
             FROM transactions t LEFT JOIN merchants m ON m.id = t.merchant_id
            WHERE t.removed = 0""").fetchone()
    return dict(r)
