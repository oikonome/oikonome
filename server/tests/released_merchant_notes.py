"""How a rename was recorded on bills and 1099 marks before each payee's
strings had a note of their own, and how a mark's was undone.

The functions below are the ones released then, taken over as they were: only
the names they reach in other modules are spelled out. Households still hold what they wrote, so the
tests of undoing it build it with them, never by hand."""
from oikonome.engine import (attribution, bills, budget, merchant_dedup, merchant_identity,
                             merchant_sql, people)
from oikonome.engine.compat import as_dict, jsonb


def _write_identity(conn, bill_id: str, refs: list, notes: list) -> None:
    ident = bills._identity(conn, refs)
    conn.execute(
        "UPDATE bills SET raw = (COALESCE(raw, '{}'::jsonb) - 'merchant_merges') "
        "|| %s::jsonb, synced_at = now() WHERE id = %s",
        (jsonb({**ident, **({"merchant_merges": notes[-bills._MERGE_NOTES:]}
                            if notes else {})}), bill_id))


def follow_merchant_rename(conn, display: str, old_ids, raws: list[str]) -> int:
    """Re-point every bill that pays `display` at the merchant its rows were
    just filed under. Called by merchant_dedup.rename after the rows moved,
    inside its transaction. `old_ids` are the merchants that displayed the
    name before the move. Returns how many bills changed.

    A ref is the old merchant's when it carries one of those ids, or when
    it carries only the old name (no id, or an id nothing here answers
    to). The survivor joins the list once, never as a second chip beside
    one the bill already had."""
    survivor = bills._merchant_of_raw(conn, raws[0]) if raws else None
    if survivor is None:
        return 0
    old_ids = {str(i) for i in old_ids if i}
    low = display.lower()
    changed = 0
    offers, locked = bills._rename_locks(conn, display, old_ids)
    for b in locked:
        raw = as_dict(b["raw"])
        refs, hit = bills._rename_hits(conn, raw, old_ids, low)
        if not hit:
            continue
        rest = [r for r in refs if r not in hit]
        had_into = any(r["id"] == survivor[0] for r in budget.resolve_refs(conn, rest))
        notes = [n for n in (raw.get("merchant_merges") or []) if isinstance(n, dict)]
        notes.append({"from": display, "into": survivor[1],
                      "had_into": had_into, "raws": sorted(raws)})
        _write_identity(conn, b["id"],
                        rest + [{"id": survivor[0], "name": survivor[1]}], notes)
        changed += 1
    # a pending offer to add the old name to a bill now offers the survivor,
    # or is moot when the bill already pays it
    for p in offers:
        ev = as_dict(p["evidence"])
        bill = conn.execute("SELECT raw FROM bills WHERE payee=%s",
                            (ev.get("bill_payee") or "",)).fetchone()
        have = budget.resolve_refs(conn, budget.bill_refs(bill["raw"])) if bill else []
        if any(r["id"] == survivor[0] for r in have):
            conn.execute("UPDATE bill_proposals SET status='superseded', "
                         "decided_at=now() WHERE id=%s", (p["id"],))
        else:
            conn.execute(
                "UPDATE bill_proposals SET payee=%s, "
                "evidence = evidence || %s::jsonb WHERE id=%s",
                (survivor[1], jsonb({"merchant_name": survivor[1]}), p["id"]))
    return changed


def _fold_marks(conn, keep_id, extra_ids: list) -> None:
    """Fold extra marks into the one kept for their merchant, the way
    follow_merchant_rename folds a merge: each folded mark is journalled
    in the kept mark's `merged_from`, with its flags and the raw strings
    that carried its merchant here, so undoing that merge brings it back;
    its own journal comes along, so undos it was holding still work; and
    the kept mark takes the first TIN and note on file. Then the extras
    go."""
    keep = conn.execute(
        "SELECT id, reportable, tin_last4, note, merged_from FROM vendor_1099 "
        "WHERE id = %s FOR UPDATE", (keep_id,)).fetchone()
    notes = list(keep["merged_from"] or [])
    tin, note = keep["tin_last4"], keep["note"]
    prior = {"reportable": keep["reportable"], "tin_last4": keep["tin_last4"]}
    for m in conn.execute(
            "SELECT id, merchant, merchant_id::text AS mid, reportable, "
            "tin_last4, note, merged_from FROM vendor_1099 "
            "WHERE id = ANY(%s) ORDER BY created_at, id FOR UPDATE",
            (list(extra_ids),)).fetchall():
        # the strings whose rows were this mark's merchant before the merge
        # that brought it here: still filed under that merchant's id, or
        # journalled as renamed away from its name
        raws = sorted({r["raw"] for r in conn.execute(
            "SELECT raw_merchant AS raw FROM merchant_canonical "
            "WHERE merchant_id::text = %s "
            "UNION SELECT raw_merchant FROM merchant_renames "
            "WHERE lower(from_canonical) = lower(%s)",
            (m["mid"] or "", m["merchant"])).fetchall()})
        notes.extend(m["merged_from"] or [])
        notes.append({"from": m["merchant"], "id": m["mid"], "raws": raws,
                      "had_into": True,
                      "mark": {"reportable": m["reportable"],
                               "tin_last4": m["tin_last4"]},
                      "into_prior": prior})
        tin = tin or m["tin_last4"]
        note = note or m["note"]
    conn.execute("DELETE FROM vendor_1099 WHERE id = ANY(%s)",
                 (list(extra_ids),))
    conn.execute(
        "UPDATE vendor_1099 SET tin_last4 = %s, note = %s, merged_from = %s "
        "WHERE id = %s", (tin, note, jsonb(notes), keep_id))


def follow_marks(conn, display: str, old_ids, raws: list[str]) -> int:
    """Re-key every vendor mark made for the payee `display` to the merchant
    its rows were just filed under. A plain rename keeps the merchant and
    only the name changes. A merge onto a merchant that has no mark of its
    own moves the mark; onto one that has, folds into it (reportable when
    either was, the TIN on file kept), and the folded mark is journalled in
    `merged_from` so undo can put it back. Returns how many marks changed."""
    survivor = bills._merchant_of_raw(conn, raws[0]) if raws else None
    if survivor is None:
        return 0
    return _follow_marks_to(conn, display, old_ids, survivor, raws)


def _follow_marks_to(conn, display: str, old_ids, survivor: tuple,
                    raws: list[str]) -> int:
    """follow_merchant_rename for a caller that already knows the merchant
    the marks go to, as (id, name). `raws` journals which strings moved
    (empty when the move is not one a person can undo)."""
    sid, sname = str(survivor[0]), survivor[1]
    # the household's person rules are held by merchant id too and follow
    # in the same step
    attribution.follow_merchant(conn, old_ids, sid, sname, raws)
    old = {str(i) for i in old_ids if i}
    rows = conn.execute(
        "SELECT id, entity_id, merchant, merchant_id::text AS mid, "
        "reportable, tin_last4, merged_from FROM vendor_1099 "
        "WHERE merchant_id::text = ANY(%s) OR merchant_id::text = %s "
        "OR (merchant_id IS NULL AND lower(merchant) IN (lower(%s), lower(%s))) "
        "ORDER BY created_at, id FOR UPDATE",
        (sorted(old), sid, display, sname)).fetchall()
    by_ent: dict = {}
    for r in rows:
        by_ent.setdefault(str(r["entity_id"]), []).append(dict(r))
    changed = 0
    for ms in by_ent.values():
        moving = [m for m in ms if m["mid"] in old or (
            m["mid"] is None and m["merchant"].lower() == display.lower())]
        into = [m for m in ms if m not in moving]
        if not moving:
            continue
        if not into:
            into = [moving.pop(0)]
            tgt = into[0]
            notes = list(tgt["merged_from"] or [])
            if tgt["mid"] != sid:
                notes.append({"from": tgt["merchant"], "id": tgt["mid"],
                              "raws": sorted(raws), "had_into": False})
            tgt.update(mid=sid, merged_from=notes)
        else:
            # only one mark per merchant may stand: the one already holding
            # the survivor is kept, and any other mark of the business on
            # its name (a name-only one an earlier merge left beside it)
            # folds into it first, as mark_vendor folds them
            tgt = next((m for m in into if m["mid"] == sid), into[0])
            extra = [m["id"] for m in into if m is not tgt]
            if extra:
                _fold_marks(conn, tgt["id"], extra)
                tgt = dict(conn.execute(
                    "SELECT id, entity_id, merchant, "
                    "merchant_id::text AS mid, reportable, tin_last4, "
                    "merged_from FROM vendor_1099 WHERE id = %s",
                    (tgt["id"],)).fetchone())
        for m in moving:
            tgt["merged_from"] = list(tgt["merged_from"] or []) + [{
                "from": m["merchant"], "id": m["mid"], "raws": sorted(raws),
                "had_into": True,
                "mark": {"reportable": m["reportable"],
                         "tin_last4": m["tin_last4"]},
                "into_prior": {"reportable": tgt["reportable"],
                               "tin_last4": tgt["tin_last4"]}}]
            tgt["reportable"] = tgt["reportable"] or m["reportable"]
            tgt["tin_last4"] = tgt["tin_last4"] or m["tin_last4"]
            conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
            changed += 1
        # another merchant's mark that happens to share the name keeps it;
        # this one is found by its merchant either way
        clash = conn.execute(
            "SELECT 1 FROM vendor_1099 WHERE entity_id = %s AND merchant = %s "
            "AND id <> %s", (tgt["entity_id"], sname, tgt["id"])).fetchone()
        conn.execute(
            "UPDATE vendor_1099 SET merchant = %s, merchant_id = %s, "
            "reportable = %s, tin_last4 = %s, merged_from = %s WHERE id = %s",
            (tgt["merchant"] if clash else sname, sid, tgt["reportable"],
             tgt["tin_last4"], jsonb(tgt["merged_from"] or []), tgt["id"]))
        changed += 1
    return changed


def unfollow_marks(conn, raw_key: str, into: str, *_since) -> int:
    """The undo of follow_merchant_rename for one raw string whose rename
    to `into` was just reversed. A mark that only moved goes back to the
    merchant the string is filed under again; a mark that was folded into
    another comes back as it was, and the one it folded into gets its own
    flags back — once no other string of that merge still files there (an
    undo runs one string at a time). Names follow merchants: a plain
    rename's mark simply takes the restored name. Returns marks changed."""
    back = bills._merchant_of_raw(conn, raw_key)
    if back is None:
        return 0
    bid, bname = back
    changed = 0
    for m in conn.execute(
            "SELECT id, entity_id, merchant, merchant_id::text AS mid, "
            "reportable, tin_last4, merged_from FROM vendor_1099 "
            "WHERE merged_from @> %s OR merchant_id::text = %s "
            "ORDER BY created_at, id FOR UPDATE",
            (jsonb([{"raws": [raw_key]}]), bid)).fetchall():
        notes = list(m["merged_from"] or [])
        mine = [n for n in notes if raw_key in (n.get("raws") or [])]
        if not mine:
            # the merchant itself was renamed back: its mark takes the name
            if m["mid"] == bid and m["merchant"] != bname:
                taken = conn.execute(
                    "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                    "AND merchant = %s AND id <> %s",
                    (m["entity_id"], bname, m["id"])).fetchone()
                if not taken:
                    conn.execute("UPDATE vendor_1099 SET merchant = %s "
                                 "WHERE id = %s", (bname, m["id"]))
                    changed += 1
            continue
        keep = [n for n in notes if n not in mine]
        rep, tin = m["reportable"], m["tin_last4"]
        mid, name = m["mid"], m["merchant"]
        drop = False
        for n in mine:
            left = [r for r in n.get("raws") or [] if r != raw_key
                    and (bills._merchant_of_raw(conn, r) or ("",))[0] == m["mid"]]
            if left:
                keep.append({**n, "raws": left})
                continue
            if n.get("had_into"):
                prior = n.get("into_prior") or {}
                rep = bool(prior.get("reportable", rep))
                tin = prior.get("tin_last4", tin)
                was = n.get("mark") or {}
                conn.execute(
                    """INSERT INTO vendor_1099 (entity_id, merchant,
                           merchant_id, reportable, tin_last4)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (m["entity_id"], bname, bid,
                     bool(was.get("reportable", True)), was.get("tin_last4")))
            elif n.get("copied") and conn.execute(
                    "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                    "AND merchant_id::text = %s AND id <> %s",
                    (m["entity_id"], bid, m["id"])).fetchone():
                # a copy a split made, going back to a merchant that holds
                # its own mark again (the old one kept it, or another part
                # went back first): the copy has nothing left to carry
                drop = True
            else:
                mid, name = bid, bname
        if drop and not keep:
            conn.execute("DELETE FROM vendor_1099 WHERE id = %s", (m["id"],))
            changed += 1
            continue
        if name != m["merchant"] and conn.execute(
                "SELECT 1 FROM vendor_1099 WHERE entity_id = %s "
                "AND merchant = %s AND id <> %s",
                (m["entity_id"], name, m["id"])).fetchone():
            name = m["merchant"]
        conn.execute(
            "UPDATE vendor_1099 SET merchant = %s, merchant_id = %s, "
            "reportable = %s, tin_last4 = %s, merged_from = %s WHERE id = %s",
            (name, mid, rep, tin, jsonb(keep), m["id"]))
        changed += 1
    return changed


def rename(conn, display: str, to: str) -> dict:
    """Point every raw string now shown as `display` at the name `to`.

    Returns {"raws": n, "rows": n} — how many distinct source strings moved
    and how many transactions they cover."""
    to = (to or "").strip()
    if not to:
        raise ValueError("the new name cannot be empty")
    raws = merchant_dedup.raw_strings_for(conn, display)
    if not raws:
        return {"raws": 0, "rows": 0}
    # The household identity lock comes BEFORE the row locks below. The
    # nightly split repair holds it while it calls this function, and
    # reconcile_raws takes it after the rows are locked; a rename from the
    # API that locked its rows first and then waited for the household
    # lock would face the repair waiting the other way round — a cycle
    # Postgres resolves by killing one of them, and when that is the
    # request the person sees a 500. Same lock, same order, everywhere.
    merchant_identity._lock_identity(conn)
    # A rename may carry person rules with its merchants: the people lock
    # comes now, after identity and before anything is read or written.
    # Unbounded, as a worker (the split repair) waits; the request door
    # took it bounded before calling, so this costs it nothing.
    people._lock(conn)
    # Rename and merge being one act means the target must be matched the
    # way a person means it: typing "northwind" when "Northwind" exists is a merge
    # into that bucket, not a second bucket differing only in case. Reuse
    # the existing spelling when it is unambiguous — the exact string typed
    # still wins outright, and when several distinct casings already exist
    # we keep what was typed rather than guess between them. The merchant
    # being renamed is excluded from the candidates: re-casing a name
    # ("Northwind" -> "NORTHWIND") must not snap back to the old spelling.
    existing = merchant_dedup._existing_casings(conn, to) - {display}
    if to not in existing and len(existing) == 1:
        to = next(iter(existing))
    # One locked read of every prior mapping. FOR UPDATE matters: two
    # concurrent renames touching the same raws would otherwise each read
    # the same "prior" and journal a fork of history. The lock is effective
    # because the API wraps this call in conn.transaction() — rows that do
    # not exist yet cannot be locked, but the unique index makes the
    # concurrent first-insert conflict instead of silently interleaving.
    #
    # Then LOOK AGAIN, because the member set was read before any lock
    # existed and no lock can cover a row nobody has inserted yet. The
    # nightly layer-1 pass folds newly-synced spellings under this display
    # name; one landing between the two reads would keep the old name and
    # quietly fork the merchant in two — half the rows renamed, half not,
    # and nothing to say so. Re-reading under the lock catches it; a
    # spelling that arrives after THAT belongs to the next pass.
    # Three reads, not two: the loop appends what it found and must lock
    # THAT batch too before it stops, or the last arrivals go in
    # unlocked and unjournalled (undo reads the journal).
    for _ in range(3):
        prior = {r["raw_merchant"]: r["canonical"] for r in conn.execute(
            "SELECT raw_merchant, canonical FROM merchant_canonical "
            "WHERE raw_merchant = ANY(%s) FOR UPDATE", (raws,)).fetchall()}
        joined = [r for r in merchant_dedup.raw_strings_for(conn, display) if r not in raws]
        if not joined:
            break
        raws = raws + joined
    # the journal rows' ids, so the rule note below lands on exactly these
    journal_ids = [r["id"] for r in conn.execute(
        "INSERT INTO merchant_renames (raw_merchant, from_canonical, to_canonical) "
        "SELECT r, p, %s FROM unnest(%s::text[], %s::text[]) AS j(r, p) "
        "RETURNING id", (to, raws, [prior.get(raw) for raw in raws])).fetchall()]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO merchant_canonical (raw_merchant, canonical, method, "
            "                                as_of) VALUES (%s,%s,'manual',now()) "
            "ON CONFLICT (tenant_id, raw_merchant) DO UPDATE "
            "SET canonical=EXCLUDED.canonical, method='manual', as_of=now()",
            [(raw, to) for raw in raws])
    # Counted over every row the rename actually moved — business rows
    # included — because that is what the act did. The catalog's own count is
    # personal-only (it is a personal-ledger view of the money), so the two
    # numbers can legitimately differ; the catalog reports the business
    # rows alongside so the difference is visible rather than mysterious.
    rows = conn.execute(
        "SELECT count(*) AS n FROM transactions t WHERE t.removed=0 AND "
        f"{merchant_sql.RAW_KEY} = ANY(%s)",
        (raws,)).fetchone()["n"]
    # the merchant ROW follows: whole-merchant rename keeps the merchant
    # (and its logo); a rename onto an existing name is a merge
    # the merchants that displayed the name, read before the rows move:
    # what a bill holding them pays
    old_ids = [r["mid"] for r in conn.execute(
        f"SELECT DISTINCT t.merchant_id::text AS mid FROM transactions t "
        f" WHERE t.removed = 0 AND t.merchant_id IS NOT NULL "
        f"   AND {merchant_sql.RAW_KEY} = ANY(%s)", (raws,)).fetchall()]
    # the offers and bills the rename rewrites are locked before any row
    # moves: an approval holds the same pair while it stamps those rows,
    # and reaching for them after the rows would close a cycle with it
    bills.lock_merchant_rename(conn, display, old_ids)
    merchant_identity.reconcile_raws(conn, raws)
    # a bill paying the old name pays the new one from this transaction on,
    # not from whenever the nightly next reads its refs
    follow_merchant_rename(conn, display, old_ids, raws)
    # and a 1099 vendor mark: the year-end list must not drop a contractor
    # because their payee was renamed or merged
    follow_marks(conn, display, old_ids, raws)
    # and so does the category the household taught the old name
    note = merchant_dedup.follow_rules(conn, display, to, raws, old_ids)
    if note is not None:
        merchant_dedup._journal_note(conn, note, journal_ids)
    return {"raws": len(raws), "rows": rows}
