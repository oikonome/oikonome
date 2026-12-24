"""The ONE spelling of "the merchant of this transaction" in SQL.

Every surface that names a merchant joins through these fragments —
ledger, email, bills history, spending, books, merchants catalog. Callers
alias transactions as `t`, add MC_JOIN, and label by DISPLAY_MERCHANT.
Import-free on purpose so budget.py (which merchant_dedup imports) can use
it too; test_merchant_dedup's drift test forbids any other module from
spelling the key or the join itself.

The merchant is a ROW (`merchants`, joined as `mm` on
transactions.merchant_id — engine/merchant_identity.py resolves it once
per row). mm.name is the display name; merchant_canonical.canonical is the
alias mirror kept for rows not yet resolved.

`raw_key` is the IDENTITY KEY: the string a row is grouped, aliased and
re-resolved by. The outlet comes first when a chain's fuel arm was
identified, then the aggregator's merchant name, then the bank's own
descriptor. The alias join keys on the OUTLET, not on merchant_name: a
merge row that maps a brand to itself would otherwise outrank the fuel-arm
outlet and collapse the pump back into the brand.

Raw key → merchant must stay a FUNCTION — rename, reconcile, merge, split
repair and a whole-ledger re-resolve all read it that way, so a row the
resolver moves off its aggregator name must stop answering to it. It does,
without anything here knowing: the name is MOVED to
transactions.merchant_name_set_aside and merchant_name left NULL, so the
row reads as one the aggregator never named. The reasoning is in
specs/merchant-identity.md.

One shape carries a name beside a set-aside one: a row a person pinned to
another payee (PINNED). It answers to the chosen payee's key like any row
of that payee; the few writers and evidence readers that must tell it
apart use PINNED / NOT_PINNED, spelled here and nowhere else.
"""


def raw_key(alias: str = "t") -> str:
    """The identity key of a transaction row, for one table alias.

    `alias` is how the query names the transactions table ("t",
    "transactions"), or "" where its columns stand unqualified."""
    p = f"{alias}." if alias else ""
    return f"COALESCE({p}merchant_outlet, {p}merchant_name, {p}name)"


RAW_KEY = raw_key()
RAW_KEY_UNALIASED = raw_key("")


def pinned(alias: str = "t") -> str:
    """A row a person pinned to another payee than the feed names
    (specs/payee-answers.md): the feed's name moved to the set-aside
    column AND the chosen payee's key standing in merchant_name. The
    resolver's own set-aside leaves merchant_name NULL, so no other writer
    produces this shape."""
    p = f"{alias}." if alias else ""
    return (f"({p}merchant_name_set_aside IS NOT NULL"
            f" AND {p}merchant_name IS NOT NULL)")


def not_pinned(alias: str = "t") -> str:
    """`pinned` negated, for every reader that must not take one charge's
    exception as evidence about its bank line or its key."""
    p = f"{alias}." if alias else ""
    return (f"({p}merchant_name_set_aside IS NULL"
            f" OR {p}merchant_name IS NULL)")


def feed_name(alias: str = "t") -> str:
    """The name the feed gave a row, wherever it now stands: set aside (by
    the resolver, or by a person's pin) or still in merchant_name."""
    p = f"{alias}." if alias else ""
    return f"COALESCE({p}merchant_name_set_aside, {p}merchant_name)"


PINNED = pinned()
NOT_PINNED = not_pinned()
FEED_NAME = feed_name()

MC_JOIN = (f"LEFT JOIN merchant_canonical mc ON mc.raw_merchant = {RAW_KEY} "
           "LEFT JOIN merchants mm ON mm.id = t.merchant_id")
DISPLAY_MERCHANT = f"COALESCE(mm.name, mc.canonical, {RAW_KEY})"


def key_is_its_own(key: str, name: str) -> str:
    """The key is not another merchant's. A feed writes a corrected charge
    before it is resolved, and in between (longer, when the resolver failed)
    the row stands under its old merchant with a key that is mapped to
    another one. Whoever reads a merchant's strings, or a string's merchant,
    off the rows needs this beside MC_JOIN, or takes one payee for the other.

    `key` and `name` (the merchant the row stands under) are the columns of a
    DISTINCT list the caller drew from the rows first, never the rows
    themselves: the database looks the key up once per line it is asked
    about, and a merchant has a handful of keys but a ledger of charges."""
    return f"""NOT EXISTS (
    SELECT 1 FROM merchant_canonical ka JOIN merchants km
           ON km.id = ka.merchant_id AND km.merged_into IS NULL
     WHERE ka.raw_merchant = {key} AND km.name <> {name})"""


MERCHANT_LOGO = "mm.logo_url"
MERCHANT_ID = "mm.id"


def shown_payee(row) -> str:
    """The name a charge PRINTS under on every list, tile, alert line and
    email: DISPLAY_MERCHANT's answer as a spend row carries it — the
    merchant row's name or the alias (`display_payee`), else the identity
    key (`payee`), which is also what the ledger falls back to. The one
    Python reader of those two columns, so no surface spells its own
    fallback; the bank's raw descriptor (`name`) is never a fallback here
    — it is printed only inside an opened transaction."""
    return ((row.get("display_payee") or "").strip()
            or (row.get("payee") or "").strip())
