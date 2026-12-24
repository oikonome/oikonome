"""What a restore does to an archive written before a migration.

An export carries rows in the shape the database had when it was written.
A migration that changes stored DATA changes the rows already here, and
nothing else: an archive written before it brings the old shape straight
back, unless the restore applies the same change on the way in. A
migration that ships without saying what a restore does about it lets an
older archive undo it.

So every migration file is accounted for here, by name, in exactly one of
two places, and `tests/test_every_migration_says_what_a_restore_does.py`
fails for a file in neither:

* `UPGRADES`: a migration that changes data in a table the restore
  loads, and how a restore of an older archive gets the same change:

    after       a function the restore calls over the landed rows does it,
                on every archive (the household's own key, for one, is
                never in an archive, so its keying always runs).
    inline      the pass applies the same rule to every archived row, on
                every archive whatever it says about itself: the rule
                binds every door that writes such a row.
    structural  it removed rows or shapes the restore can never plant
                (a parent check, a coercion), or it concerns data an
                archive does not carry.
    gap         nothing in the restore applies it: an older archive's rows
                land in the shape they had. The reason says what that
                costs; a gap is a known debt, written down so it is never
                mistaken for coverage. There are none, and
                `ACCEPTED_GAPS` (empty) is the only way the test lets one
                in.

  There is no "run the migration's file over the household": a restore
  never runs a migration file. That would run PostgreSQL's regular
  expressions over archived text no door has clamped (a back-reference
  can make a few kilobytes take minutes), create temporary functions on
  the household's pooled connection, and be skipped by any archive whose
  manifest claims to be newer than the migration. The passes cut in
  Python instead, as they write.

* `SCHEMA_ONLY`: a migration that changes no stored row a restore loads:
  tables, columns, indexes, functions, policies, grants, or rows of
  control-plane tables no archive restores. The test checks that each
  one writes no restored table.

The archive says how old it is in `manifest.json` (export.build_zip): the
name of the last migration its database had applied. A name this install
does not ship is from a newer one (or an add-on's) and is placed by its
number. An archive without a readable manifest, which is every archive
exported before the manifest existed, says it with its rows instead: a
column a migration added (`FLOOR_COLUMNS`) in a file's header means it was
written at least that late, and an archive showing none is read as the
oldest. What it says is the archive's own claim, and a rule that binds every row
(a card number cut, an amount, a consent) cannot be waived by a line
anyone can edit, so those steps never read it. A step reads it only when
waiving it costs the household nothing but the shape of its own data, and
applying it to a newer archive would undo a choice the person made: 035
and 044 rebuild the household's own category rules, and on a current
archive the derivation could bring back a rule its person deleted.
"""

from __future__ import annotations

import csv
import io
import json
import pathlib
import re
import zipfile
from dataclasses import dataclass

MIGRATIONS = pathlib.Path(__file__).resolve().parent.parent / "db" / "migrations"

# The archive member naming the schema the archive was written under.
MANIFEST = "manifest.json"
# The manifest's own format number; any other is read as no manifest.
MANIFEST_FORMAT = 1
# a manifest is a few hundred bytes; anything larger is not one
_MANIFEST_MAX = 64 * 1024

HOWS = ("after", "inline", "structural", "gap")

# The `gap` entries the test accepts, each with why no restore can apply
# it. Empty: every migration that changes restored data is applied.
ACCEPTED_GAPS: dict[str, str] = {}


@dataclass(frozen=True)
class Upgrade:
    migration: str
    how: str
    why: str


def migration_names() -> list[str]:
    """Every migration file, in the order `db.migrate` applies them."""
    return sorted(p.name for p in MIGRATIONS.glob("*.sql"))


def manifest(schema: str | None, version: str, tables: list[str]) -> str:
    """The manifest an export writes: the schema its rows are in."""
    return json.dumps({"format": MANIFEST_FORMAT, "schema": schema,
                       "app_version": version, "tables": list(tables)},
                      indent=2) + "\n"


# Columns a migration added to a table an archive carries, as
# (migration, archive member, column): an archive whose member's header
# shows the column was written by an install that had run at least that
# migration. What an archive without a manifest is read as (archive_floor).
# Only a column the export writes whenever the table has a row counts, and
# only one no earlier migration or schema had on that table.
FLOOR_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("064_category_plaid_confidence.sql", "transactions.csv",
     "category_plaid"),
    ("077_income_document_ein_last4.sql", "income_documents.csv",
     "ein_last4"),
    ("089_entity_archive_timestamp.sql", "business_entity.csv",
     "archived_at"),
    ("092_merchant_outlet.sql", "transactions.csv", "merchant_outlet"),
    ("097_merchants.sql", "transactions.csv", "merchant_id"),
    ("098_txn_enrichment.sql", "transactions.csv", "payment_processor"),
    ("221_a_w2_says_whose_it_is.sql", "income_annual.csv",
     "primary_wages_from_w2"),
    ("226_a_w2_figure_remembers_what_it_wrote.sql", "income_annual.csv",
     "primary_wages_w2"),
)

# a header line is a few hundred bytes; the read stops well past that
_HEADER_MAX = 64 * 1024
# a migration file's name: its number, an optional letter, then the rest
_NAME_RE = re.compile(r"^([0-9]{1,9})([a-z]?)_[A-Za-z0-9_.-]+$")


def _header(z: zipfile.ZipFile, member: str) -> set[str]:
    """The column names of a CSV member's first line, or none."""
    try:
        with z.open(member) as fh:
            head = fh.read(_HEADER_MAX)
    except (KeyError, zipfile.BadZipFile, OSError, RuntimeError):
        return set()
    # read as the restore's own row reader reads the file (newline="", so
    # csv ends the line at CR, LF or CRLF alike): a file it would restore
    # must not fail here first
    try:
        first = next(csv.reader(io.TextIOWrapper(
            io.BytesIO(head), encoding="utf-8-sig", newline="")), [])
    except (csv.Error, UnicodeDecodeError):
        return set()
    return {c.strip() for c in first}


def archive_floor(z: zipfile.ZipFile) -> str | None:
    """The newest migration a column in the archive's headers shows it
    had (FLOOR_COLUMNS), or None when it shows none."""
    floor = None
    headers: dict[str, set[str]] = {}
    for migration, member, column in FLOOR_COLUMNS:
        if member not in headers:
            headers[member] = _header(z, member)
        if column in headers[member] and (
                floor is None or _order(floor) < _order(migration)):
            floor = migration
    return floor


def _manifest_schema(z: zipfile.ZipFile) -> str | None:
    """What a readable manifest names, if it names a migration file."""
    try:
        info = z.getinfo(MANIFEST)
    except KeyError:
        return None
    if info.file_size > _MANIFEST_MAX:
        return None
    try:
        doc = json.loads(z.read(MANIFEST).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, zipfile.BadZipFile):
        return None
    if not isinstance(doc, dict) or doc.get("format") != MANIFEST_FORMAT:
        return None
    schema = doc.get("schema")
    if not isinstance(schema, str) or not _NAME_RE.match(schema):
        return None
    return schema


def archive_schema(z: zipfile.ZipFile) -> str | None:
    """How new the archive is: the last migration its database had applied,
    as its manifest names it (a name this install does not ship included:
    one from a newer install, or an add-on's, placed by its number), or,
    where its rows show a later one or it has no manifest it can read, the
    newest migration its headers show (archive_floor). None when neither
    says anything: read as the oldest, so every step runs."""
    named = _manifest_schema(z)
    floor = archive_floor(z)
    if named is None or (floor is not None and _order(named) < _order(floor)):
        return floor
    return named


def _order(name: str) -> tuple:
    """A migration name's place in the order `db.migrate` applies the files
    (by name; the numbers are zero-padded), read by its number so a name
    this install does not ship still sorts where it belongs."""
    m = _NAME_RE.match(name)
    return (int(m.group(1)), m.group(2), name) if m else (-1, "", name)


def older_than(schema: str | None, migration: str) -> bool:
    """Was an archive at `schema` written before `migration` ran?"""
    return schema is None or _order(schema) < _order(migration)


UPGRADES: tuple[Upgrade, ...] = (
    Upgrade("022_honest_push_aggregators.sql", "inline",
            "_push_fed_items: a 'csv' connection named coinbase-<label>, or "
            "whose every account is <connection>-<plan>, lands as its push "
            "door's and archived"),
    Upgrade("035_canonical_category_backfill.sql", "after",
            "derive_user_rules_from_overrides over the merchants of the "
            "corrected rows landed, for an archive older than it "
            "(archive_schema)"),
    Upgrade("040_bills_rename.sql", "inline",
            "the bills pass reads recurring.csv when there is no bills.csv, "
            "and the offers lander recurring_proposals.csv"),
    Upgrade("044_llm_rule_canonical_rekey.sql", "after",
            "rekey_model_rules_on_the_merchant, for an archive older than it "
            "(archive_schema)"),
    Upgrade("054_business_entity.sql", "structural",
            "a pointer to a business the restore does not hold is dropped "
            "(_entity)"),
    Upgrade("064_category_plaid_confidence.sql", "inline",
            "upgrade_archived_txn: Plaid's category from "
            "raw.personal_finance_category where the row has none"),
    Upgrade("067_txn_child_fks.sql", "structural",
            "a child whose transaction is not here is refused as orphaned "
            "(_txn_exists)"),
    Upgrade("071_receipt_txn_fk.sql", "structural",
            "a receipt naming a transaction that is not here is refused as "
            "orphaned"),
    Upgrade("074_recipient_invites.sql", "after",
            "_restore_recipient_invites: an archive with no answers member, "
            "older than 074 (archive_schema), records its configured "
            "recipients who hold an account here as agreed, with no link; anyone else must be invited (a file "
            "never enrols an outside mailbox)"),
    Upgrade("075_card_payment_normalize.sql", "inline",
            "upgrade_archived_txn, with the ingest's own card-payment test"),
    Upgrade("076_receipt_items_fk.sql", "structural",
            "a line whose receipt is not here is refused as orphaned"),
    Upgrade("077_income_document_ein_last4.sql", "inline",
            "_ein_last4_for_restore keeps the last four, never the number"),
    Upgrade("081_venmo_counterparty_merchant.sql", "inline",
            "upgrade_archived_txn (base.venmo_counterparty) on a row the "
            "archive names no merchant row for"),
    Upgrade("082_zelle_counterparty_merchant.sql", "inline",
            "upgrade_archived_txn (base.zelle_counterparty)"),
    Upgrade("083_venmo_merchant_keeps_rail.sql", "inline",
            "upgrade_archived_txn: a bare parse takes the rail"),
    Upgrade("087_budget_snapshot_source.sql", "inline",
            "a snapshot without a source restores as 'close'"),
    Upgrade("089_entity_archive_timestamp.sql", "inline",
            "an archived business without a date restores dated by its "
            "updated_at"),
    Upgrade("091_fuel_arm_merchant.sql", "inline",
            "upgrade_archived_txn: 092 takes back off what 091 wrote, and "
            "the pump goes in merchant_outlet (093)"),
    Upgrade("092_merchant_outlet.sql", "inline",
            "upgrade_archived_txn: the fuel suffix comes off merchant_name, "
            "and the outlet is derived by base.fuel_arm"),
    Upgrade("093_fuel_arm_any_brand.sql", "inline",
            "upgrade_archived_txn (base.fuel_arm is 093's rule)"),
    Upgrade("094_fuel_arm_recategorize.sql", "inline",
            "upgrade_archived_txn: a row with an outlet is filed as fuel, "
            "unless a person or a rule decided its category"),
    Upgrade("098_txn_enrichment.sql", "inline",
            "upgrade_archived_txn: base.enrichment_from_raw fills the empty "
            "columns, and, for an archive older than it (archive_schema), "
            "category_source is derived as 098 derived it"),
    Upgrade("100_account_links_account_fk.sql", "structural",
            "a link naming an account that is not here is refused as "
            "orphaned"),
    Upgrade("125_item_lists_stay_arrays.sql", "structural",
            "store item lists are read through _json_list"),
    Upgrade("127_override_source.sql", "after",
            "categories.backfill_override_source over the landed rows"),
    Upgrade("128_raw_is_an_object.sql", "structural",
            "every raw cell is read through _raw_dict / clean_bill_raw"),
    Upgrade("132_transactions_raw_is_an_object.sql", "structural",
            "every raw cell is read through _raw_dict"),
    Upgrade("137_merchant_name_set_aside.sql", "inline",
            "_merchant_name_cells moves an overruled name aside"),
    Upgrade("146_raw_identifier_scrub.sql", "inline",
            "scrub_account_raw / scrub_liability_raw / "
            "scrub_transaction_raw, a file row carrying the app's stand-in "
            "note included; an aggregator's raw keeps its own fields"),
    Upgrade("147_account_ids_hold_no_comma.sql", "structural",
            "every account id is read through _account_id"),
    Upgrade("148_raw_statement_line_scrub.sql", "inline",
            "scrub_transaction_raw cuts the statement line"),
    Upgrade("149_account_ids_lose_their_comma.sql", "inline",
            "_account_id on every account id, _rename_account_keys on "
            "settings and snapshots"),
    Upgrade("150_link_made_category_marker.sql", "after",
            "classify_link_made_pins, for an archive without the mark"),
    Upgrade("151_account_ids_lose_their_comma_when_taken.sql", "inline",
            "_plan_comma_renames"),
    Upgrade("153_file_import_name_number_scrub.sql", "inline",
            "_txn_params cuts a file row's names"),
    Upgrade("154_file_import_alias_scrub.sql", "inline",
            "_alias_where / _renamed_key key aliases and the journal on the "
            "cut spelling"),
    Upgrade("155_receipts_wait_for_their_transaction.sql", "structural",
            "the receipts pass screens match_method; only a receipt waits"),
    Upgrade("157_withdrawn_charges_before_the_stamp.sql", "after",
            "base.stamp_unstamped_feed_withdrawals over the landed rows"),
    Upgrade("158_disconnected_items_forget_credentials.sql", "structural",
            "a restored connection carries no credential"),
    Upgrade("159_one_fronted_movement_per_transaction.sql", "structural",
            "the equity pass refuses a second fronted movement as present"),
    Upgrade("159a_fronted_movement_follows_the_booked_entity.sql", "inline",
            "the equity pass keeps the movement for the booked business"),
    Upgrade("160_one_fronted_movement_everywhere.sql", "inline", "as 159a"),
    Upgrade("161_imported_rows_note_what_the_feed_relies_on.sql", "inline",
            "scrub_transaction_raw (stood_in_from_legacy_copies)"),
    Upgrade("163_adoptions_remember_where_history_starts.sql", "structural",
            "restored lineage lands reconciled, with no cutoff"),
    Upgrade("164_vendor_marks_follow_their_merchant.sql", "inline",
            "_mark_merchant: a mark naming no merchant takes the one live "
            "merchant of its name that no other mark of the business holds"),
    Upgrade("167_adoption_floor_is_where_the_feed_begins.sql", "structural",
            "as 163"),
    Upgrade("168_vendor_merge_notes_stay_arrays.sql", "structural",
            "merged_from is read as a list of objects"),
    Upgrade("169_imported_rows_the_overlap_log_names_are_kept.sql",
            "structural", "reads the sync log, which no archive restores"),
    Upgrade("170_adoption_floor_ignores_what_the_new_link_sent.sql",
            "structural", "as 163"),
    Upgrade("171_a_partial_overlap_line_keeps_every_earlier_import.sql",
            "structural", "as 169"),
    Upgrade("172_stand_in_notes_name_the_adopted_account.sql", "inline",
            "base.stood_in_for_restore keeps only accounts held here"),
    Upgrade("173_a_vendor_mark_names_a_merchant_that_exists.sql",
            "structural", "_known_merchant drops a dangling merchant id"),
    Upgrade("177_one_household_member_per_business.sql", "inline",
            "the membership pass marks one household member per business"),
    Upgrade("178_file_import_raw_number_scrub.sql", "inline",
            "base.mask_file_raw"),
    Upgrade("181_file_import_raw_overflow_and_free_text_scrub.sql", "inline",
            "base.mask_file_raw"),
    Upgrade("183_bill_monthly_amount_mean_year.sql", "inline",
            "bills.restated_monthly in the bills pass"),
    Upgrade("184_split_source.sql", "inline",
            "a part without a source restores as the person's"),
    Upgrade("188_import_batch_filename_number_scrub.sql", "inline",
            "card_number.cut on the file name"),
    Upgrade("189_manual_account_name_number_scrub.sql", "inline",
            "card_number.cut on a hand-made account's names"),
    Upgrade("193_adoption_guard_remembers_what_each_page_matched.sql",
            "structural", "as 163"),
    Upgrade("199_split_account_ids_and_source_cells_lose_full_numbers.sql",
            "after", "base.rekey_numbered_accounts, and mask_file_raw's "
            "split-source cells inline"),
    Upgrade("202_file_row_ids_on_numbered_accounts_are_keyed.sql", "after",
            "base.key_file_import_ids"),
    Upgrade("203_grouped_card_numbers_stored_on_file_rows_are_cut.sql",
            "inline", "card_number.cut in the passes: a file row's names, "
            "outlet and raw cells (_txn_params, mask_file_raw), the import "
            "file name, and the alias, journal and rule keys that follow "
            "them (_alias_where)"),
    Upgrade("204_card_numbers_in_merchant_names_are_cut.sql", "inline",
            "card_number.cut in the passes: a machine's merchant names "
            "and aliases, the journal, the rules and 1099 marks that "
            "follow a merchant's name; a person's names stay"),
    Upgrade("205_a_transaction_always_has_an_amount.sql", "inline",
            "_txn_params lands a blank amount at 0 and marks the row"),
    Upgrade("206_card_numbers_in_bills_offers_and_the_activity_log_are_cut"
            ".sql", "inline",
            "card_number.cut in the passes: a detected bill lands under "
            "its cut name's id (onto the bill the household already held "
            "there; beside it, under its own id, when that is a bill a "
            "person made or one this restore landed), and "
            "its pins, offers and settings follow (_offer_cut, "
            "_follow_moved_bills); offers' labels and the activity log"),
    Upgrade("207_account_sources_say_which_account_a_source_fills.sql",
            "after", "account_sources.backfill: 207's digest, over the "
            "restored hand-made accounts, after pruning every c-row not "
            "true of its account's cut stored name, and never over a name "
            "that still spells a number"),
    Upgrade("208_card_numbers_in_bill_keys_and_log_names_are_cut.sql",
            "after", "bills.cut_detected_keys and activity.cut_stored_names "
            "over the restored household, after its bills, merchants and "
            "log have landed: a detected bill's match key and identity "
            "names, the log's name targets and the names its details quote "
            "(the migration's own cut is a Python step too, never SQL)"),
    Upgrade("209_card_numbers_in_import_file_names_are_cut.sql", "inline",
            "card_number.cut_as_slug_reads on the import file name"),
    Upgrade("210_payee_keyed_settings_follow_a_cut_bill_name.sql", "after",
            "bills.follow_cut_payees, which bills.cut_detected_keys runs "
            "over the restored household after its bills and settings "
            "landed: a setting naming a detected bill by the number its "
            "payee was cut from moves onto the cut payee (an older "
            "archive's moved bills are followed by _follow_moved_bills)"),
    Upgrade("214_plaid_raw_keeps_no_account_or_person_identifiers.sql",
            "inline", "scrub_account_raw / scrub_liability_raw / "
            "scrub_transaction_raw and the holdings pass drop "
            "plaid.PLAID_RAW_IDENTIFIERS from every archived raw"),
    Upgrade("215_card_numbers_joined_by_any_whitespace_are_cut.sql",
            "inline", "card_number.cut in the passes reads any whitespace "
            "(a tab, a no-break space) between a number's groups as a "
            "space: the same passes that apply 203, 204 and 206 (file "
            "rows, merchant names, bills and what names them, offers, the "
            "log), and 208's step after"),
    Upgrade("216_bill_dates_that_do_not_read_as_dates_are_dropped.sql",
            "inline", "clean_bill_raw drops a raw dueOn, lastDueOn, "
            "recurrence endOn or dueOn that does not read as a date, and "
            "the bills pass refills raw dueOn from due_on"),
    Upgrade("220_ofx_rows_dated_by_the_printed_day_say_so.sql", "after",
            "ofximport.mark_printed_day_rows over the rows this restore "
            "landed, after its import batches and transactions landed, for "
            "an archive at or after 210 (the first build that dated OFX "
            "lines by their printed day) and older than this one, from the "
            "earliest moment any build could have dated them so (a fixed "
            "instant, never the destination's own migration time); an older "
            "archive's rows are noted as dated by the UTC day; an archive's "
            "own note is kept by scrub_transaction_raw"),
    Upgrade("221_a_w2_says_whose_it_is.sql", "inline",
            "the income pass, for an archive older than this (its documents "
            "carry no person): a W-2 lands as the primary earner's when its "
            "year holds no primary W-2 yet and 'unassigned' otherwise "
            "(taxdocs.unsaid_owner); on every archive a person outside the "
            "three known words lands 'unassigned'. The two wage flags are "
            "not read"),
    Upgrade("223_flow_labels_differing_only_in_case_are_one.sql", "inline",
            "the transactions pass, on every archive: a row of money in "
            "(amount < 0) whose category_primary is an ASCII-letters "
            "spelling of INCOME in another case lands as INCOME, before "
            "its category_source is derived; an outflow and "
            "category_override land as written"),
    Upgrade("224_the_mail_relay_user_is_encrypted.sql", "inline",
            "the budget_snapshots pass lands every archived month's config "
            "through scrub_config, which drops smtp_user as a credential "
            "(restore._secret_key), on every archive; a snapshot read back "
            "is cleaned of it again by budget._clean_snapshot_config"),
    Upgrade("226_a_w2_figure_remembers_what_it_wrote.sql", "inline",
            "the income pass lands each wage figure's *_w2 value as "
            "archived; for an archive older than this (archive_schema) a "
            "primary figure on a row whose source is exactly 'w2' is seeded "
            "as the W-2s', as the migration seeds it. After the documents "
            "land, each year a W-2 landed in is summed once (taxdocs.resum) "
            "under the W-2 year locks, which the pass takes before its "
            "first write"),
    Upgrade("227_w2s_an_older_build_filed_under_the_primary_earner.sql",
            "inline",
            "the income pass, for an archive older than 226: in a year whose "
            "row the restore landed, its W-2s land as archived and the year "
            "is reconciled with its figure (taxdocs.reconcile_unmarked, the "
            "migration's rule); in a year the household already had, they "
            "land by taxdocs.unsaid_owner"),
    Upgrade("228_a_hand_entered_asset_remembers_when_it_was_acquired.sql",
            "inline", "clean_manual_assets, on every archive's settings: a "
            "hand-entered asset without a readable acquired_on lands with "
            "its as_of as one, the migration's rule"),
    Upgrade("229_a_coinbase_row_carries_the_ledgers_sign.sql", "inline",
            "the transactions pass, on every archive (upgrade_archived_txn): "
            "a coinbase: row whose record carries a plain-decimal "
            "native_amount lands with that amount negated, and a "
            "TRANSFER_IN/TRANSFER_OUT label follows the sign; "
            "category_override lands as written"),
    Upgrade("230_a_retired_row_remembers_when_it_left_the_ledger.sql",
            "inline",
            "the transactions pass, on every archive (landers._txn_values): "
            "a retired row lands with its archived removed_at when that "
            "reads as a time, else the migration's rule (the feed's own "
            "withdrawal stamp, else retired_at, else the restore's own "
            "time); a live row lands with none"),
    Upgrade("231_a_stored_tax_document_remembers_what_it_wrote.sql",
            "after",
            "landers._resolve_income: an archive that carries no "
            "income_uploads member gets the migration's backfill over what "
            "it landed (taxdocs.backfill_household — the yearly figures "
            "when the household holds no upload yet, and an upload of its "
            "own for every form without one); an archive that carries them "
            "lands them and works out each year they wrote again"),
    Upgrade("234_a_bill_keeps_one_identity_through_a_rename.sql", "inline",
            "the bills pass, on every archive (landers._bill): a bill lands "
            "with its archived uid when that reads as one and no other bill "
            "of the household holds it, else with one the column's default "
            "draws, as the migration draws one for every stored bill"),
    Upgrade("235_a_pool_set_up_mid_year_counts_from_its_month.sql", "inline",
            "the bills pass, on every archive (landers._bill): a bill lands "
            "with its archived created_on when that reads as a day, else "
            "with none — not known, as the migration leaves every stored "
            "bill — never with the day of the restore"),
    Upgrade("240_a_w2_remembers_that_a_person_said_whose_it_is.sql",
            "inline",
            "the income pass, on every archive (landers._document): a "
            "document lands with its archived owner_chosen only when it "
            "lands under the person the archive named; an archive older "
            "than this carries none, and a W-2 landing under the spouse is "
            "marked, as the migration marks it. A removed upload's held "
            "forms are read the same way when put back (taxdocs._held_form)"),
    Upgrade("241_a_household_names_the_people_its_money_is_for.sql",
            "after",
            "landers._people_from_labels: an archive that carries no "
            "household_members member gets the migration's conversion over "
            "what it landed (people.from_owner_labels — each folded owner "
            "label a person, each account's label its default person); "
            "member_roles, the table it adds, lands each role's timeline "
            "whole or not at all (landers._start_member_roles)"),
    Upgrade("242_each_charge_says_whose_it_is.sql", "after",
            "landers._people_from_labels: an archive whose transactions "
            "carry no people_override column gets the migration's "
            "conversion over what it landed (people.overrides_as_edits — "
            "each per-charge owner label a hand edit)"),
    Upgrade("246_old_labels_are_read_by_linked_group.sql", "after",
            "landers._people_from_labels: the restore's conversion already "
            "reads the old labels by linked group, as this migration "
            "re-reads 241's and 242's (people.labels_as_answers, "
            "people.overrides_as_edits). Known limit: an archive written "
            "between those migrations and this one already holds answers "
            "per account, and a restore lands them as written, not re-read "
            "by linked group — it cannot tell them from answers a person "
            "gave"),
    Upgrade("248_a_stopped_record_is_kept_stopped.sql", "inline",
            "the movements pass, on every archive (landers._movement): a "
            "record lands stopped as archived only when it was unlinked "
            "there, never with a link that lands, and stopped from now "
            "when its link is lost in the restore to a row the archive "
            "itself held as removed; an archive older than this carries no "
            "column and its records land not stopped, as they read there. "
            "The migration also writes, stopped, the owner records the "
            "install's own activity log holds as released with a deleted "
            "row; a restore writes none from an archived log: an archive "
            "lands the records it holds, and a stopped record counts in "
            "no figure"),
    Upgrade("249_a_withdrawn_transfers_record_comes_back.sql", "structural",
            "it writes back, from the install's own activity log, the "
            "record of an owner transfer that was deleted when the "
            "bank withdrew the transfer. An older archive does not carry "
            "that record and a restore writes none from an archived log: "
            "it lands the records the archive holds, and the record this "
            "writes counts in no figure (linked to a row off the ledger, "
            "or stopped)"),
    Upgrade("254_a_stored_w2_keeps_no_ssn_or_ein_box.sql", "inline",
            "the income pass, on every archive: a W-2's boxes land without "
            "the SSN and the EIN (taxdocs.w2_without_ids, in "
            "landers._documents before the document is told apart from one "
            "held), and a removed upload's held forms the same way "
            "(taxdocs._held_form)"),
)


# Migrations that change no stored row a restore loads. The test checks
# each: no INSERT, UPDATE or DELETE on a restored table.
SCHEMA_ONLY: dict[str, str] = {
    **{name: "tables, columns, indexes, functions, policies or grants only"
       for name in (
           "001_tenant_keys.sql",
           "002_import_batches.sql",
           "003_nullif_tenant_guc.sql",
           "004_testing_feedback.sql",
           "005_account_type_user_set.sql",
           "006_password_resets_session_ids.sql",
           "007_business_flags.sql",
           "008_history_tables.sql",
           "009_script_heartbeats.sql",
           "010_feedback_reports.sql",
           "011_session_ip.sql",
           "012_family_roles.sql",
           "013_passkeys.sql",
           "014_account_links.sql",
           "015_receipts.sql",
           "016_job_progress.sql",
           "017_api_tokens.sql",
           "018_partial_reimbursement.sql",
           "019_import_staging.sql",
           "020_heartbeat_via.sql",
           "021_heartbeat_kind.sql",
           "023_signup_gate.sql",
           "026_admin_console.sql",
           "027_recovery_codes.sql",
           "029_deployments.sql",
           "030_broadcast.sql",
           "031_broadcast_deadline.sql",
           "032_totp_replay.sql",
           "034_deployment_summary.sql",
           "036_rule_disabled.sql",
           "037_owner_attribution.sql",
           "038_receipt_optimized.sql",
           "039_receipt_kind.sql",
           "041_plaid_webhook_status.sql",
           "042_plaid_item_ledger.sql",
           "043_plaid_identifiers.sql",
           "045_infra_metrics.sql",
           "046_item_reaper.sql",
           "048_drop_testing_checklist.sql",
           "050_notify_channels.sql",
           "051_tenant_ga_residuals.sql",
           "052_delete_prev_status.sql",
           "055_equity_movement.sql",
           "056_business_txn_class.sql",
           "057_compliance_obligation.sql",
           "058_selfemploy.sql",
           "059_transaction_notes.sql",
           "061_ops_state.sql",
           "066_account_remove.sql",
           "068_login_unlocks.sql",
           "072_admin_passkeys.sql",
           "073_email_delivery_state.sql",
           "078_entity_tax_reserve.sql",
           "079_item_tx_update_status.sql",
           "084_device_tokens.sql",
           "085_device_push_tokens.sql",
           "086_budget_snapshots.sql",
           "088_login_unlock_refund_once.sql",
           "090_tenant_categorizer_model.sql",
           "095_merchant_renames.sql",
           "096_bill_txn_category.sql",
           "097_merchants.sql",
           "099_logo_cache.sql",
           "102_second_factor_waived.sql",
           "103_admin_audit_index.sql",
           "105_account_adoptions.sql",
           "107_item_bank_update.sql",
           "109_household_member_role.sql",
           "110_rls_initplan.sql",
           "111_transaction_search.sql",
           "114_job_runs_zone.sql",
           "115_budget_snapshot_bills.sql",
           "116_session_elevation.sql",
           "117_signup_reclaims.sql",
           "118_reclaim_password_is_the_clickers.sql",
           "120_elevation_remembers_its_passkey.sql",
           "121_feedback_reports_carry_a_kind.sql",
           "122_factor_resets_cooling_off.sql",
           "123_costco_receipts.sql",
           "124_infra_metrics_pg_max_conns.sql",
           "130_retired_at.sql",
           "131_signup_invite_options.sql",
           "136_merchant_name_overruled.sql",
           "138_transaction_splits.sql",
           "139_activity_log.sql",
           "140_outbound_integrations.sql",
           "141_widget_tokens.sql",
           "142_alert_mute_changed_at.sql",
           "144_mint_ticket_closes_its_session.sql",
           "145_alert_snapshot_seen_at.sql",
           "152_sync_log_last_ok_by_item.sql",
           "156_item_resync_from.sql",
           "162_rename_ids_sequence_is_not_the_apps_to_move.sql",
           "165_rename_journal_keeps_the_rules_it_moved.sql",
           "166_web_push_belongs_to_its_session.sql",
           "174_console_token_sessions_are_bound_on_the_server.sql",
           "175_a_grace_purge_claim_is_its_own_marker.sql",
           "176_a_member_is_the_household.sql",
           "179_bulk_import_runs_in_the_background.sql",
           "182_bulk_import_notes_is_a_list.sql",
           "185_assistant_turns.sql",
           "187_sessions_remember_their_passkey.sql",
           "190_merged_adoptions_remember_where_the_link_began.sql",
           "191_email_change_revert_links.sql",
           "194_plaid_link_sessions_and_release_queue.sql",
           "196_login_email_change_waits_for_the_new_mailbox.sql",
           "197_email_change_requests_record_the_mail_sent.sql",
           "198_a_person_can_turn_household_push_off.sql",
           "200_category_undo_is_held_by_the_server.sql",
           "201_sync_log_newest_success.sql",
           "211_a_folder_import_job_names_the_worker_that_holds_it.sql",
           "212_sync_log_reads_one_connection_from_an_index.sql",
           "213_a_link_session_remembers_the_window_it_asked_for.sql",
           "217_an_undone_email_change_is_remembered.sql",
           "218_a_ledger_write_moves_the_households_ledger_version.sql",
           "219_the_audit_trim_reads_an_index.sql",
           "225_one_w2_row_is_not_enforced.sql",
           # receipts' slip columns; a receipt from an older archive
           # lands undecided and the restore decides it once committed
           # (restore.after_commit, receipt_identity.decide_backlog)
           "232_a_receipt_remembers_which_slip_it_is.sql",
           # a column whose default is every older archive's truth: no
           # name an older build stored was typed through the rename
           "233_a_payer_named_by_a_person_is_kept_as_typed.sql",
           # a table no archive carries (plaid_users is never exported)
           # and a link-session column on an admin-only table
           "236_a_household_links_several_banks_in_one_go.sql",
           # derived, not in archives: the forecast's learned facts
           "237_the_forecast_keeps_what_it_learned_per_day.sql",
           # a new table; an older archive has no nights to land
           "238_the_forecast_keeps_what_it_said_each_night.sql",
           # a column whose default is every older archive's truth: no
           # business an older build stored said whose it was, and the
           # lander lands an archive without the column as 'unknown'
           "239_a_business_says_whose_it_is.sql",
           # an index only
           "243_a_refund_finds_its_purchase_by_one_index.sql",
           # a new table and a column NULL on every older row: an older
           # archive has no card users, as an older ledger had none
           "244_a_card_says_who_used_it.sql",
           # a column NULL on every older row: an older archive's Amazon
           # answers hold for every order, as they did here
           "245_an_amazon_answer_can_start_on_a_day.sql",
           # a column whose default is every older archive's truth: no
           # older row was marked as standing alone
           "247_a_hand_record_can_stand_alone.sql",
           # an index only
           "250_the_bills_list_reads_categories_by_index.sql",
           # a column NULL on every older row: no older record was told
           # its transfer was deleted, and it pairs as it did there
           "251_a_record_whose_transfer_was_deleted_waits_for_it.sql",
           # a new table; an older archive has no payee answers to land,
           # and its charges are filed as the feed named them
           "252_a_person_says_which_payee_a_charge_is.sql",
           # a column NULL on every older row: no older build was told a
           # loan payment's interest, and it counts whole as it did there
           "253_a_loan_payment_says_how_much_was_interest.sql",
           # a column on users, which no archive restores
           "256_an_address_confirmed_without_the_add_on_is_judged_later.sql",
           # indexes only, on sign-in tables no archive carries
           "257_a_households_sign_ins_are_found_by_index.sql",
           # a retry's id on the receipts, left out of an archive
           "259_a_receipt_remembers_the_send_that_stored_it.sql",
       )},
    "060_spam_defense.sql":
        "writes only blocklist_meta (the instance's spam blocklist), which no archive restores",
    "126_one_cooling_off_clock_per_account.sql":
        "writes only factor_resets (sign-in factor resets), which no archive restores",
    "133_first_verified_at.sql":
        "writes only users (the household roster), which no archive restores",
    "143_webhooks_created_by_user.sql":
        "writes only webhooks (webhook registrations), which no archive restores",
    "186_assistant_threads.sql":
        "writes only assistant_turns (assistant threads), which no archive restores",
    "192_email_change_revert_links_name_their_household.sql":
        "writes only email_change_reverts (email-change revert links), which no archive restores",
    "195_verification_links_name_their_mailbox.sql":
        "writes only email_verifications (email verification links), which no archive restores",
}
