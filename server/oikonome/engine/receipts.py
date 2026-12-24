"""Receipts on transactions. Attach an image (or PDF) to a
transaction; when the tenant has a vision-capable LLM configured (the
same Settings backend llm_categorize uses), it extracts merchant, date,
total, tax, tip, and LINE ITEMS. Without an LLM the receipt simply
stores — attachment-only mode — and parses whenever one appears.

Line items are taggable (business/personal/anything) and drive the
expense report (tag + month → rows + linked images). Budget math never
reads these tables: the transaction's own amount stays the only truth
the verdict sees."""

from __future__ import annotations

import base64
import collections
import datetime as dt
import itertools
import logging
import math
import re
import time

from ..envnum import env_float, env_int
import threading

from ..engine.compat import as_date, jsonb
from ..engine.merchant_dedup import DISPLAY_MERCHANT, MC_JOIN

log = logging.getLogger("oikonome.receipts")

MAX_IMAGE = 5 * 1024 * 1024
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif")
ALLOWED_MIMES = IMAGE_MIMES + ("application/pdf",)

# the longest description a stored receipt line has: a parsed line is cut
# to it, and so is a restored one, so no line reaches a reader longer
ITEM_DESC_MAX = 200
# a line item's tag, as the tag editor stores it
ITEM_TAG_MAX = 40

# hardening: a 5 MB *byte* cap does not bound decoded PIXELS — a tiny
# uniform PNG can expand to hundreds of millions of pixels (a decompression
# bomb). Cap the decode area process-wide (backstop) AND refuse oversized
# images before decode in the image paths, so a crafted upload can't OOM or
# stall a shared server process. ~50 MP is well above any real phone photo.
MAX_DECODE_PX = 40_000_000
try:
    from PIL import Image as _PILImage
    _PILImage.MAX_IMAGE_PIXELS = 50_000_000
except Exception:                                 # noqa: BLE001
    pass

# The byte cap + MAX_DECODE_PX alone would leave
# the OPTIMIZE path able to OOM a shared container. A ~40 MP PNG of
# a uniform fill is a few KB (passes the 5 MB byte cap, passes the 40 MP
# decode ceiling) yet decodes to ~120 MB and its full-res cv2.warpPerspective
# buffer pushes ~240-360 MB per call; a handful of concurrent uploads can
# exhaust a memory-limited container. Two bounds:
#   * MAX_OPTIMIZE_PX — a realistic receipt-photo ceiling (~12 MP); above it we
#     skip optimization and keep the untouched original (never fail the upload);
#   * _OPTIMIZE_GATE — a small concurrency gate so a burst can't stack full-res
#     decodes. A blocked upload does NOT wait or fail; it just skips optimize.
# The heavy deskew/warp additionally runs at a bounded working resolution
# (_OPTIMIZE_WORK_PX) — the stored copy is thumbnailed to OPTIMIZED_MAX_PX
# anyway, so nothing is lost.
MAX_OPTIMIZE_PX = env_int("OIKONOME_RECEIPT_MAX_OPTIMIZE_PX", 12000000, lo=1)
_OPTIMIZE_WORK_PX = env_int("OIKONOME_RECEIPT_OPTIMIZE_WORK_PX", 2400, lo=1)
# how long an upload waits for a decoding child before keeping only the original
_OPTIMIZE_WAIT_S = 5.0
_OPTIMIZE_GATE = threading.BoundedSemaphore(
    env_int("OIKONOME_RECEIPT_OPTIMIZE_CONCURRENCY", 3, lo=1))

# The PARSE path decodes too — _shrink_image opens the stored image and a
# PDF is rasterized — and every upload/parse-now spawns its own thread, so a
# burst of parse requests across stored receipts stacks full-res Pillow
# buffers exactly the way an ungated optimize would. Unlike optimize, a parse can't
# be skipped (the user asked for it), so the gate QUEUES: a thread waits its
# turn, and only gives up (status 'failed', retryable) after
# _DECODE_WAIT_S so a stuck decoder can't pin the queue forever. The gate
# covers the decode only, not the (long) vision call, so it turns over fast.
# The decode itself runs in a child process, one of pdf_sandbox.CHILD_SLOTS,
# which is never fewer than this gate or the one above lets through.
_DECODE_GATE = threading.BoundedSemaphore(
    env_int("OIKONOME_RECEIPT_PARSE_CONCURRENCY", 2, lo=1))
_DECODE_WAIT_S = env_float("OIKONOME_RECEIPT_PARSE_WAIT_S", 120.0, lo=0.0)
BUSY_ERROR = "server is busy reading receipts — try again in a minute"
# Each background read holds a pooled tenant connection for the whole vision
# call, up to the LLM client's ten-minute timeout, and that pool serves every
# request on the instance. So reads take a turn BEFORE they take a connection:
# a backlog waits holding nothing. A read that gets no turn fails as busy (the
# sweep retries it), and the wait stays well inside STALE_PARSE so a queued
# read is never still around when its claim becomes reclaimable.
# Operators size both: more reads at once costs that many pooled
# connections, and the wait is held under the ten-minute stale window
# whatever is set.
def _knob(name: str, default: float) -> float:
    # a typo in the env file falls back to the default, never a 500 on
    # every receipt request
    return env_float(name, default)


class _FairTurns:
    """Read turns shared fairly between households. A plain semaphore hands
    turns out in arrival order, so one household's batch of uploads takes
    every turn and another household's single read waits behind all of it.
    Here a freed turn goes to the waiting household holding the fewest turns
    at that moment, ties to whoever arrived first; a household with nobody
    else waiting still gets every turn, so none is ever left idle. A read
    already running is never interrupted: a newcomer waits for the next turn
    that comes free. Fair within this process only — the web process runs
    every person-initiated read."""

    def __init__(self, slots: int):
        self.slots = slots
        self._cond = threading.Condition()
        self._held: collections.Counter = collections.Counter()
        self._free = slots
        self._waiting: list[tuple[int, object]] = []
        self._seq = itertools.count()

    def _rank(self, waiter: tuple[int, object]) -> tuple[int, int]:
        return (self._held[waiter[1]], waiter[0])

    def acquire(self, tenant, timeout: float | None = None) -> bool:
        with self._cond:
            me = (next(self._seq), tenant)
            self._waiting.append(me)
            end = None if timeout is None else time.monotonic() + timeout
            try:
                while True:
                    if (self._free > 0
                            and min(self._waiting, key=self._rank) == me):
                        self._free -= 1
                        self._held[tenant] += 1
                        return True
                    left = None if end is None else end - time.monotonic()
                    if left is not None and left <= 0:
                        return False
                    self._cond.wait(left)
            finally:
                # leaving the queue, granted or not, can make someone else
                # the one to serve: a waiter that gives up never strands the
                # one behind it
                self._waiting.remove(me)
                self._cond.notify_all()

    def release(self, tenant) -> None:
        with self._cond:
            if self._held[tenant] <= 0:
                # the over-release guard a BoundedSemaphore gives: a turn
                # handed back twice would let one more read run than allowed
                raise ValueError("this household holds no read turn")
            self._held[tenant] -= 1
            if not self._held[tenant]:
                del self._held[tenant]
            self._free += 1
            self._cond.notify_all()

    def snapshot(self) -> dict:
        with self._cond:
            return {"free": self._free, "held": dict(self._held),
                    "waiting": [t for _, t in self._waiting]}


PARSE_SLOTS = max(1, int(min(_knob("OIKONOME_RECEIPT_READ_SLOTS", 3), 64)))
_PARSE_TURNS = _FairTurns(PARSE_SLOTS)
_PARSE_SLOT_WAIT_S = min(480.0, max(1.0, _knob("OIKONOME_RECEIPT_READ_WAIT_S", 300)))
# A receipt that failed only because the gate was busy is taken up again by
# the nightly sweep while it is younger than this. The bound is what stops
# one that can never get a turn from queueing for ever: a handful of nights,
# then it waits for a person's retry like any other failure.
BUSY_RETRY_DAYS = 7


class ProseAnswer(ValueError):
    """The model answered, but not with the fields it was asked for."""


PROSE_ERROR = ("the model answered in prose, not the expected fields — try "
               "a different vision model in Settings → Advanced → AI")

# what marks the object in a reply as the receipt (or check) rather than
# an example, a restated question or JSON-looking text printed on the
# paper: every field the prompt asks for, so the object answering the
# whole schema outranks a fragment that happens to name one of them
_RECEIPT_KEYS = ("merchant", "date", "total", "tax", "tip", "items")
_CHECK_KEYS = ("check_number", "payee", "amount", "date", "memo", "bank")


class ReceiptRefusal(ValueError):
    """A refusal this module WROTE — no backend supplied a word of it.

    `_friendly_error` shows these verbatim and classifies everything else,
    because everything else is an AI backend's own text and that is not
    ours to put on a household's screen. A ValueError subclass so every
    door that already catches ValueError here (the upload routes, the
    tax-document gate) keeps behaving exactly as it did.
    """


# The vision model EXTRACTS only — small vision models OCR well but
# mis-categorize while reading (one store's receipt can come back
# as two unrelated categories). Line items are searchable and groupable instead; the
# tag column stays in the data model so existing expense-report tags
# keep working, but nothing auto-fills it.
_PROMPT = (
    "You are reading a purchase receipt. Return STRICT JSON only:\n"
    '{"merchant": str|null, "date": "YYYY-MM-DD"|null, "total": number|null,'
    ' "tax": number|null, "tip": number|null,'
    ' "items": [{"description": str, "qty": number|null, "amount": number}]}'
    "\nAmounts are positive numbers; a line's amount is what the line "
    "cost in all (quantity times unit price). items = individual purchased "
    "lines (omit subtotals, tax, change and payment/card lines). If "
    "unreadable, return "
    '{"items": []}.')

# Check images: the ledger row for a written check is bank mechanics
# ("CHECK #1234") with no merchant behind it — the payee on the check's
# face is the real merchant. A check-kind attachment parses with this
# prompt instead of the receipt one; no line items, and the payee feeds
# the ordinary categorization flow afterwards.
_CHECK_PROMPT = (
    "You are reading a photo or scan of the FRONT of a bank check. "
    "Return STRICT JSON only:\n"
    '{"check_number": str|null, "payee": str|null, "amount": number|null,'
    ' "date": "YYYY-MM-DD"|null, "memo": str|null, "bank": str|null}'
    "\npayee is the pay-to-the-order-of line. amount is the courtesy-box "
    "number (positive). memo is the memo line. bank is the bank name "
    "printed on the check, if legible. Use null for anything unreadable.")

KINDS = ("receipt", "check")


def add(conn, txn_id: str | None, image: bytes, mime: str,
        kind: str = "receipt") -> str:
    """Store a receipt. With txn_id None the receipt WAITS for its charge:
    engine/receipt_match pairs it once the charge reaches the ledger. Only
    a purchase receipt can wait — a check image is read against the
    transaction it is attached to (its payee categorizes that row)."""
    return _store(conn, txn_id, image, mime, kind, reuse=False)[0]


def add_once(conn, txn_id: str | None, image: bytes, mime: str,
             kind: str = "receipt",
             send_id: str | None = None) -> tuple[str, bool]:
    """`add` for an upload that may be a second try: a client whose answer
    was lost sends the same file again, and gets the receipt the first try
    stored. Returns its id and whether this call stored it. Call it outside
    a transaction: the first look below takes the pairing lock and must let
    go of it before the store asks for the storage lock.

    A phone may delete the only copy of a photo when the answer is an error,
    so every lock here is waited for with no limit, and a store Postgres
    rolled back to end a deadlock is made again, a few times."""
    from psycopg.errors import DeadlockDetected
    for left in (2, 1, 0):
        try:
            return _add_once(conn, txn_id, image, mime, kind, send_id)
        except DeadlockDetected:
            if not left:
                raise
            log.warning("deadlock: a receipt's store is made again")
    raise AssertionError("unreachable")


def _add_once(conn, txn_id: str | None, image: bytes, mime: str,
              kind: str, send_id: str | None) -> tuple[str, bool]:
    # a file already stored needs no decoding and no room, so it is looked
    # for first; _store looks again, under its locks, for one that is being
    # stored right now
    from .entities import live_txn_id
    with conn.transaction():
        on = live_txn_id(conn, txn_id) if txn_id is not None else None
        there = _sent_before(conn, send_id)
        if there is None and (txn_id is None or on is not None):
            there = _already_there(conn, on, image, kind, send_id)
    if there:
        return there, False
    return _store(conn, txn_id, image, mime, kind, reuse=True,
                  send_id=send_id)


# how long after a snap was stored the same file is still a second try of it
SAME_SEND = "1 hour"


class NoSuchTransaction(ValueError):
    """The charge a file was sent to is not on the ledger any more."""


def _sent_before(conn, send_id: str | None) -> str | None:
    """The receipt an earlier try of this very photo stored, wherever it has
    gone since and however long ago: the phone's id for the photo says so
    exactly. None when the phone sent no id, or that receipt was deleted."""
    if send_id is None:
        return None
    row = conn.execute(
        "SELECT id FROM receipts WHERE send_id = %s::uuid"
        " ORDER BY created_at, id LIMIT 1", (send_id,)).fetchone()
    return str(row["id"]) if row else None


def _already_there(conn, txn_id: str | None, image: bytes,
                   kind: str, send_id: str | None) -> str | None:
    """The receipt this file already is in the place it is sent to: on that
    charge, or, sent with no charge, still waiting or since paired off the
    waiting list with a live one. A snap names no place, so only a receipt
    stored within SAME_SEND of it is taken for the same send: an older one
    may be another purchase's, and this one must be stored to be offered.
    One attached straight to a charge never waited, so a snap of the same
    file is a new receipt."""
    if txn_id is None and send_id is not None:
        # the id has already said this photo was never stored: equal bytes
        # are the same picture picked twice on purpose
        return None
    if txn_id is not None:
        where, args = "r.txn_id = %s", [txn_id]
    else:
        where, args = f"""r.created_at > now() - interval '{SAME_SEND}'
            AND (r.txn_id IS NULL OR (r.match_method IS NOT NULL
            AND EXISTS (SELECT 1 FROM transactions t
                         WHERE t.id = r.txn_id AND t.removed = 0)))""", []
    row = conn.execute(
        f"""SELECT r.id FROM receipts r
             WHERE r.image_sha256 = sha256(%s::bytea) AND r.kind = %s
               AND {where}
             ORDER BY r.txn_id IS NOT NULL, r.created_at, r.id LIMIT 1""",
        [image, kind, *args]).fetchone()
    return str(row["id"]) if row else None


def _store(conn, txn_id: str | None, image: bytes, mime: str, kind: str,
           *, reuse: bool, send_id: str | None = None) -> tuple[str, bool]:
    if not image:
        raise ValueError("empty file")
    if len(image) > MAX_IMAGE:
        raise ValueError("receipt too large (5 MB max)")
    if mime not in ALLOWED_MIMES:
        raise ValueError("images or PDF only")
    if kind not in KINDS:
        raise ValueError("kind must be 'receipt' or 'check'")
    if txn_id is None and kind != "receipt":
        raise ValueError("a check image is attached to its transaction")
    from . import storage_quota
    # a cleaned-up optimized copy is stored next to the original
    # (best-effort — None never blocks the upload). Made before the insert
    # so both copies are counted against the household's storage quota
    # together, and no lock is held while the image is decoded.
    opt = _optimize(image, mime)
    # The check and the insert are one step under the pairing lock the
    # pending-to-posted settlement holds from its carry to its retire, and a
    # hold that has already posted hands the receipt to its posted charge
    # (entities.live_txn_id). Checked and inserted separately, a receipt
    # snapped while its charge settled could land on the retired hold after
    # the carry had run — shown as attached, then on no screen at all.
    with conn.transaction():
        # the storage lock first, then the pairing lock: the order a
        # restore takes them in (it reserves its receipts before it re-keys
        # an account under the pairing lock), so the two never deadlock
        storage_quota.reserve(conn, len(image) + (len(opt[0]) if opt else 0))
        if txn_id is not None:
            from .entities import live_txn_id
            txn_id = live_txn_id(conn, txn_id)
            if txn_id is None:
                raise NoSuchTransaction("no such transaction")
        if reuse:
            from ..sync.reanchor import hold_pairing_lock
            hold_pairing_lock(conn)
            there = (_sent_before(conn, send_id)
                     or _already_there(conn, txn_id, image, kind, send_id))
            if there:
                return there, False
        row = conn.execute(
            """INSERT INTO receipts (txn_id, image, mime, kind,
                                     image_optimized, optimized_mime, send_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s::uuid) RETURNING id""",
            (txn_id, image, mime, kind, opt[0] if opt else None,
             opt[1] if opt else None, send_id)).fetchone()
        # the same file stored before is the same slip: decided under the
        # pairing lock the insert holds, so two copies uploaded at once
        # still see each other (receipt_identity, specs/receipts.md); the
        # storage lock above comes first, the order a restore takes them in
        from . import receipt_identity
        receipt_identity.decide_quietly(conn, row["id"])
    return str(row["id"]), True


def to_read(conn, receipt_id: str) -> bool:
    """Does this receipt still need a read: none begun, or the last failed?"""
    return conn.execute(
        "SELECT 1 FROM receipts WHERE id = %s::uuid AND status IN ('uploaded', 'failed')",
        (receipt_id,)).fetchone() is not None


def for_txn(conn, txn_id: str) -> list[dict]:
    from . import receipt_identity
    receipts = conn.execute(
        f"""SELECT id, mime, kind, status, parsed, error, created_at,
                  matched_at, match_method, {PARSE_STATE_SQL},
                  (image_optimized IS NOT NULL) AS has_optimized
           FROM receipts WHERE txn_id = %s ORDER BY created_at""",
        (txn_id,)).fetchall()
    txn = conn.execute("SELECT amount FROM transactions WHERE id = %s",
                       (txn_id,)).fetchone()
    slip = receipt_identity.twins(conn, [str(r["id"]) for r in receipts])
    out = []
    for r in receipts:
        items = conn.execute(
            """SELECT line, description, qty, amount, tag
               FROM receipt_items WHERE receipt_id = %s ORDER BY line""",
            (r["id"],)).fetchall()
        rid = str(r["id"])
        s = slip.get(rid) or {}
        row = {**r, "id": rid, "items": items, "listed_items": [],
               "counts": s.get("counts", True),
               "duplicate_of": None, "lines_gap": None,
               "slip_twins": s.get("slip_twins", []),
               "suspected": s.get("suspected", [])}
        if r["kind"] == "receipt" and items:
            # what the lines count as, as the Receipts page counts them
            # (reconcile); a copy of a slip counted on another receipt
            # lists its lines apart, as counted there
            t_amt = _finite(txn["amount"]) if txn else None
            got = reconcile([dict(i) for i in items], r["parsed"], t_amt)
            lines = [{k: v for k, v in ln.items() if k != "counted"}
                     for ln in got["lines"] if ln["counted"]]
            if s.get("why") == "same_slip":
                row["duplicate_of"] = s["counted"]
                row["items"] = []
                row["listed_items"] = lines
            else:
                row["items"] = lines
                row["lines_gap"] = got["gap"]
        # a parsed check whose amount disagrees with the transaction gets a
        # quiet mismatch flag — display only, the transaction never changes.
        # Compare against abs(): positive = money out, and a check's
        # courtesy-box amount is always positive.
        if (r["kind"] == "check" and r["status"] == "parsed" and txn
                and isinstance((r["parsed"] or {}).get("amount"),
                               (int, float))):
            row["amount_mismatch"] = (
                abs(abs(txn["amount"] or 0.0) - float(r["parsed"]["amount"]))
                > 0.005)
        out.append(row)
    return out


def image(conn, receipt_id: str, variant: str = "original") -> dict | None:
    """The receipt image bytes + mime. variant='optimized' returns the
    cleaned-up copy when present, else falls back to the original."""
    r = conn.execute(
        "SELECT image, mime, image_optimized, optimized_mime "
        "FROM receipts WHERE id = %s::uuid", (receipt_id,)).fetchone()
    if r is None:
        return None
    if variant == "optimized" and r["image_optimized"] is not None:
        return {"image": r["image_optimized"], "mime": r["optimized_mime"]}
    return {"image": r["image"], "mime": r["mime"]}


def delete(conn, receipt_id: str) -> int:
    """Remove a receipt; what a check image said of its charge goes with it
    (llm_categorize.refile_without_image). The pairing lock comes before
    the receipt's row, as in every writer of a charge and what hangs on it:
    a settlement locks the charge first and its receipts after."""
    from ..sync.reanchor import hold_pairing_lock_for_request
    with conn.transaction():
        hold_pairing_lock_for_request(conn)
        conn.execute("DELETE FROM receipt_items WHERE receipt_id = %s::uuid",
                     (receipt_id,))
        gone = conn.execute(
            "DELETE FROM receipts WHERE id = %s::uuid RETURNING txn_id,"
            " kind = 'check' AND parsed->>'payee' <> '' AS said_payee",
            (receipt_id,)).fetchone()
        if gone is None:
            return 0
        if gone["said_payee"] and gone["txn_id"]:
            from . import llm_categorize
            llm_categorize.refile_without_image(conn, gone["txn_id"])
    return 1


def set_tag(conn, receipt_id: str, line: int, tag: str) -> int:
    return conn.execute(
        "UPDATE receipt_items SET tag = %s "
        "WHERE receipt_id = %s::uuid AND line = %s",
        (tag.strip()[:ITEM_TAG_MAX], receipt_id, line)).rowcount


# ---- parsing ----------------------------------------------------------------

# A 'parsing' claim older than this is a died worker/thread — reclaimable.
# Shared by claim() and the nightly sweep's reclaim scan.
STALE_PARSE = "10 minutes"


# A receipt's parse state for the clients, as SELECT columns: when the
# attempt in progress began (null unless the receipt is being read), and
# whether that attempt is past the reclaim window — by the server's clock and
# claim()'s own rule, so the retry it offers is one claim() will accept.
PARSE_STATE_SQL = (
    "CASE WHEN status = 'parsing' THEN parsed_at END AS parse_started_at, "
    "COALESCE(status = 'parsing' AND parsed_at < now() - interval "
    f"'{STALE_PARSE}', false) AS parse_stale")


# A receipt whose total and date a person typed in. The AI never writes
# over it: claim() refuses it, and every write a parse makes carries this
# guard, so a parse already in flight when the person saved finds the row
# taken and leaves it (the items it read are dropped with it).
MANUAL = "manual"
_NOT_MANUAL = "COALESCE(parsed->>'source', '') <> 'manual'"


class _TakenByHand(Exception):
    """Raised inside the parse's write transaction to roll it back when
    a person entered the details while the model was reading."""


class _AlreadyRead(Exception):
    """Raised inside the parse's write transaction to roll it back when
    another attempt on the same receipt has already landed its result."""


# One live parse can outlast STALE_PARSE (a wait at the decode gate, then a
# slow model), so the sweep or the retry door can reclaim a row whose first
# attempt is still running, and two attempts then race to write. A success
# lands while the row is still 'parsing', or 'failed' by the other attempt (a
# good reading beats a failed one); once one reading is in, a second has
# nothing to add. A FAILURE lands only for the attempt that
# holds the current claim — the row still 'parsing' under the parsed_at its
# claim stamped — so an attempt that failed after being superseded, or after
# the other attempt already succeeded, never buries a good reading under
# 'failed' (a waiting receipt marked failed is never offered a charge).
_ATTEMPT = "status = 'parsing' AND parsed_at = %s"


def is_manual(conn, receipt_id: str) -> bool:
    r = conn.execute(
        "SELECT parsed->>'source' AS source FROM receipts"
        " WHERE id = %s::uuid", (receipt_id,)).fetchone()
    return bool(r) and r["source"] == MANUAL


def wait_for_parse_turn(tenant_id: str | None = None) -> bool:
    """Queue for a background read's turn on behalf of a household; False
    when none came in time. Called holding no connection. The caller gives a
    True back through end_parse_turn with the same household, after closing
    the connection the read used. Callers that name no household queue
    together as one."""
    return _PARSE_TURNS.acquire(tenant_id, _PARSE_SLOT_WAIT_S)


def end_parse_turn(tenant_id: str | None = None) -> None:
    _PARSE_TURNS.release(tenant_id)


def fail_busy(conn, receipt_id: str) -> int:
    """Settle a claimed receipt whose read never got a turn: retryable, and
    the nightly sweep takes it up again. Only a claim still open is touched;
    details typed in meanwhile stay as they are."""
    return conn.execute(
        "UPDATE receipts SET status='failed', error=%s WHERE id=%s::uuid"
        f" AND status='parsing' AND {_NOT_MANUAL}",
        (BUSY_ERROR, receipt_id)).rowcount


def claim(conn, receipt_id: str) -> bool:
    """Single-flight claim: atomically flip to 'parsing' unless a
    live parse already holds the receipt. Upload + parse-now each spawn a
    thread into parse_one, and two concurrent runs DELETE line items out
    from under each other, then INSERT twice — flaky results and doubled
    items on a double-click or upload+retry. Whoever loses this UPDATE
    simply doesn't parse. parsed_at doubles as attempt-started-at while
    status='parsing', so a stale claim (died thread) is reclaimable."""
    return _claim(conn, receipt_id) is not None


def _claim(conn, receipt_id: str):
    """claim(), returning the attempt's token (the parsed_at it stamped)
    or None when the claim was lost."""
    row = conn.execute(
        f"""UPDATE receipts SET status='parsing', error=NULL,
                parsed_at=clock_timestamp()
            WHERE id = %s::uuid
              AND {_NOT_MANUAL}
              AND (status <> 'parsing'
                   OR parsed_at < now() - interval '{STALE_PARSE}')
            RETURNING parsed_at""", (receipt_id,)).fetchone()
    return row["parsed_at"] if row else None

# Longest side sent to the vision model. A 3072×4080 phone photo costs
# ~4,000 image tokens — alone it blows ollama's default 4,096 context and
# the upload fails. ~1,500px keeps a receipt's text comfortably legible
# at a fraction of the tokens, and is faster on CPU.
MAX_VISION_PX = 1568


def _shrink_image(img: bytes, mime: str) -> tuple[bytes, str]:
    """Downscale anything larger than MAX_VISION_PX on its longest side
    and re-encode as JPEG, decoded in a child process with its own memory
    limit. One too large to decode there is refused in words: sent on at
    full size it would overflow the model's context, or cost many times a
    receipt's tokens. Anything unreadable passes through untouched — the
    model call will surface its own error."""
    from ..sync import pdf_sandbox
    try:
        out = pdf_sandbox.scaled_image(img, max_px=MAX_VISION_PX,
                                       max_pixels=MAX_DECODE_PX,
                                       wait=_DECODE_WAIT_S)
    except pdf_sandbox.PdfBusy:
        raise ReceiptRefusal(BUSY_ERROR)
    except pdf_sandbox.ImageTooLarge:
        raise ReceiptRefusal("this photo is too large to read — "
                             + pdf_sandbox.IMAGE_TOO_LARGE_ADVICE)
    except pdf_sandbox.ImageUnreadable:
        return img, mime
    return (img, mime) if out is None else (out, "image/jpeg")


# Longest side of the stored optimized copy. Matches MAX_VISION_PX so the
# vision path (which prefers the optimized copy) never re-thumbnails it.
OPTIMIZED_MAX_PX = MAX_VISION_PX

# Document-detect bounds: the largest quad must fill a sane fraction of the
# frame (a receipt photographed on a table, not a speck or the whole frame),
# and the warped output must keep a plausible receipt aspect.
_QUAD_MIN_FRAC = 0.18
_QUAD_MAX_FRAC = 0.985
_DETECT_MAX_PX = 1000                 # detection runs on a downscaled copy


def _cv_document_warp(im):
    """OpenCV document detect → largest 4-point contour → perspective warp.
    Takes and returns a PIL Image (RGB). Returns None when cv2 is missing,
    no confident quad is found, or the result looks insane — the caller
    falls back to the Pillow-only crop. Never raises."""
    try:
        import cv2
        import numpy as np
    except Exception:                             # noqa: BLE001
        return None
    try:
        from PIL import Image
        rgb = np.asarray(im.convert("RGB"))
        h, w = rgb.shape[:2]
        scale = min(1.0, _DETECT_MAX_PX / float(max(h, w)))
        small = (cv2.resize(rgb, (int(w * scale), int(h * scale)))
                 if scale < 1.0 else rgb)
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        blur = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blur, 60, 180)
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL,
                                       cv2.CHAIN_APPROX_SIMPLE)
        frame = float(small.shape[0] * small.shape[1])
        quad = None
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            peri = cv2.arcLength(c, True)
            approx = cv2.approxPolyDP(c, 0.02 * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                frac = cv2.contourArea(approx) / frame
                if _QUAD_MIN_FRAC < frac < _QUAD_MAX_FRAC:
                    quad = approx.reshape(4, 2).astype(np.float32)
                    break
        if quad is None:
            return None
        quad /= scale                             # back to full resolution
        # order corners: top-left, top-right, bottom-right, bottom-left
        s = quad.sum(axis=1)
        d = np.diff(quad, axis=1).ravel()
        tl, br = quad[np.argmin(s)], quad[np.argmax(s)]
        tr, bl = quad[np.argmin(d)], quad[np.argmax(d)]
        src = np.array([tl, tr, br, bl], dtype=np.float32)
        ww = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
        hh = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
        if ww < 40 or hh < 40:
            return None
        aspect = ww / float(hh)
        if not (0.1 < aspect < 10):
            return None
        dst = np.array([[0, 0], [ww - 1, 0], [ww - 1, hh - 1], [0, hh - 1]],
                       dtype=np.float32)
        m = cv2.getPerspectiveTransform(src, dst)
        out = cv2.warpPerspective(rgb, m, (ww, hh),
                                  flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
        return Image.fromarray(out)
    except Exception as e:                        # noqa: BLE001
        log.info("receipt cv warp skipped: %s", type(e).__name__)
        return None


def _pillow_crop(gray):
    """Fallback crop when no document quad was found: the receipt's bright
    region, but only when the detected box is a sane fraction of the frame —
    never crop aggressively or to nothing."""
    lo, hi = gray.getextrema()
    if hi > lo:
        t = lo + (hi - lo) * 0.4
        bbox = gray.point(lambda p, t=t: 255 if p >= t else 0).getbbox()
        if bbox:
            w, h = gray.size
            x0, y0, x1, y1 = bbox
            frac = ((x1 - x0) * (y1 - y0)) / float(w * h)
            if 0.15 < frac < 0.985:
                pad = int(min(w, h) * 0.02)
                return gray.crop((max(0, x0 - pad), max(0, y0 - pad),
                                  min(w, x1 + pad), min(h, y1 + pad)))
    return gray


def _optimize(img: bytes, mime: str) -> tuple[bytes, str] | None:
    """Turn a receipt PHOTO into a clean, legible render — orient,
    document-detect + perspective-deskew (OpenCV largest-quad warp), then
    grayscale + autocontrast + sharpen — stored ALONGSIDE the untouched
    original. Best-effort: returns None on skip/failure so the UI falls back
    to the original; a missing/failed cv2 falls back to a Pillow-only
    bright-region crop. Never blocks or fails the upload."""
    if mime not in IMAGE_MIMES:          # PDFs keep only the original for now
        return None
    import io

    from PIL import Image, ImageFilter, ImageOps

    from ..sync import pdf_sandbox
    # Cap concurrent full-res decodes. A burst can't stack enough
    # heavy buffers to OOM the shared container — the overflow upload simply
    # keeps its untouched original (the gate never blocks or fails it).
    if not _OPTIMIZE_GATE.acquire(blocking=False):
        log.info("receipt optimize skipped: concurrency gate full")
        return None
    try:
        # The upload is decoded in a child process with its own memory limit
        # and comes back as plain pixels at the working resolution: the
        # stored copy thumbnails to OPTIMIZED_MAX_PX anyway, so deskewing at
        # a few thousand px on the long side is lossless for the
        # enhanced-render purpose. Above the realistic receipt ceiling (or
        # the hard decode backstop), or with no child free soon → skip
        # optimization; the original is kept.
        w, h, rows = pdf_sandbox.scaled_image(
            img, max_px=_OPTIMIZE_WORK_PX, bitmap=True,
            max_pixels=min(MAX_OPTIMIZE_PX, MAX_DECODE_PX),
            wait=_OPTIMIZE_WAIT_S)
        im = Image.frombytes("RGB", (w, h), rows)
        warped = _cv_document_warp(im)
        gray = ImageOps.grayscale(warped if warped is not None else im)
        if warped is None:
            gray = _pillow_crop(gray)
        out = ImageOps.autocontrast(gray, cutoff=1)
        out = out.filter(ImageFilter.UnsharpMask(radius=1.5, percent=120,
                                                 threshold=3))
        out.thumbnail((OPTIMIZED_MAX_PX, OPTIMIZED_MAX_PX))
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue(), "image/jpeg"
    except Exception as e:                        # noqa: BLE001
        log.info("receipt optimize skipped: %s", type(e).__name__)
        return None
    finally:
        _OPTIMIZE_GATE.release()


def _pdf_first_page_png(pdf_bytes: bytes) -> bytes:
    """Rasterize page 1 to PNG for the vision model (receipts are one page;
    page 1 carries the items), capped at MAX_VISION_PX on the longest
    side. pypdfium2 is self-contained — no poppler.

    Raises ValueError for a file the rasterizer cannot handle — a truncated
    upload, an encrypted document, a page whose geometry pdfium refuses.
    Callers turn that into "we could not read this file"; the library's own
    exception would make a bad scan a 500 on the tax-document upload door,
    which catches ValueError and nothing else."""
    from ..sync import pdf_sandbox
    # Measured and drawn in a child process with its own memory and CPU
    # limits: whatever the file makes the PDF libraries do is spent there.
    try:
        return pdf_sandbox.first_page_png(pdf_bytes, MAX_VISION_PX,
                                          wait=_DECODE_WAIT_S)
    except pdf_sandbox.PdfBusy:
        # nothing is wrong with the file: the sweep takes it up again
        raise ReceiptRefusal(BUSY_ERROR)
    except ValueError as e:
        raise ReceiptRefusal(f"{e} — try re-exporting it, or upload an image")


def _is_busy(e: Exception) -> bool:
    """A read that got no model slot in time is the same case as a full
    read gate: nothing is wrong with the receipt, so it is recorded as busy
    and the sweep tries it again rather than leaving it failed."""
    from . import llm_categorize as llm
    return isinstance(e, llm.LLMBusy)


def _friendly_error(e: Exception, vision_set: bool) -> str:
    """Say what to DO about a failed parse, in words we wrote.

    `receipts.error` is rendered in the receipt panel, so it is the one
    string from this path a person reads. The exception's own text and the
    backend's HTTP body are not ours to show: that body is written by whatever endpoint
    the household pointed the vision role at, and it can echo back the
    prompt (which carries the receipt's own contents — a check's payee, a
    pharmacy's line items), the endpoint URL with its credentials in the
    userinfo, or an API key quoted in an auth complaint. A gateway's HTML
    error page arriving in the panel is the same leak, less obviously.

    So the body is read to CLASSIFY and never quoted. Every branch returns
    a fixed sentence naming a cause and the setting that fixes it; the raw
    text is logged server-side, where the operator — who already has the
    endpoint and its key — can read it.
    """
    if isinstance(e, ReceiptRefusal):
        return str(e)[:400]          # our own words — nothing to classify
    if _is_busy(e):
        return BUSY_ERROR            # no model slot came free: the sweep retries it
    if isinstance(e, ProseAnswer):
        log.warning("receipt parse failed: the reply held no JSON object")
        return PROSE_ERROR
    body = ""
    resp = getattr(e, "response", None)
    status = getattr(resp, "status_code", None)
    if resp is not None:
        try:
            body = resp.text[:500]
        except Exception:                         # noqa: BLE001
            body = ""
    # The warning names the class of failure only. The body (and the
    # exception text, which can carry the request URL) is the same text
    # withheld from the panel — it can echo the receipt's contents or a
    # credential — so it goes to DEBUG and is marked no_capture, which
    # keeps it out of the feedback bundle's log ring.
    log.warning("receipt parse failed: %s | status=%s",
                type(e).__name__, status)
    log.debug("receipt parse failure detail: %s | body=%s", e, body[:500],
              extra={"no_capture": True})
    lower = (type(e).__name__ + " " + str(e) + " " + body).lower()
    if any(s in lower for s in ("does not support images", "image input",
                                "vision", "multimodal", "invalid content")):
        return ("this model can't read images — set a vision-capable model "
                "(e.g. qwen2.5vl) under Settings → Advanced → AI → "
                "Vision model")
    if "context" in lower and ("exceed" in lower or "size" in lower):
        return ("the receipt didn't fit the model's context window — raise "
                "it (bundled Ollama: OLLAMA_CONTEXT_LENGTH in docker/.env, "
                "then restart) and retry")
    hint = ("" if vision_set else
            " — if your chat model is text-only, set a vision model in "
            "Settings → Advanced → AI")
    if "timeout" in lower or "timed out" in lower:
        return ("the AI backend didn't answer in time — a large model can "
                "take a while to load; retry, or check the endpoint under "
                "Settings → Advanced → AI" + hint)
    if status in (401, 403) or any(s in lower for s in (
            "unauthorized", "forbidden", "invalid api key",
            "incorrect api key", "authentication")):
        return ("the AI backend refused our credentials — check the API key "
                "under Settings → Advanced → AI")
    if (status in (404, 502, 503, 504) or isinstance(e, OSError)
            or any(s in lower for s in ("connect", "unreachable", "refused",
                                        "unavailable", "name or service",
                                        "temporary failure"))):
        return ("the AI backend is unreachable — check that it is running "
                "and that the endpoint under Settings → Advanced → AI is right" + hint)
    return ("the AI backend's answer couldn't be read — the server log has "
            "the detail" + hint)


def _require_check_offbox_consent(conn) -> None:
    """A check image shows the account's full routing and account number.

    Same doctrine as taxdocs._require_offbox_consent, same opt-in switch:
    local endpoints (bundled Ollama, LAN, loopback) pass untouched; a
    remote endpoint needs the sensitive-documents consent. Checks look at
    BOTH backends — the vision model reads the image, and the chat model
    later receives the payee and the memo line (where people write account
    numbers) for categorization."""
    from . import budget
    from . import llm_categorize as llm
    from .taxdocs import (PAUSED_REFUSAL, _endpoint_is_local, ai_paused,
                          offbox_consent)
    urls = [(llm._backend(conn, role="vision") or {}).get("url") or "",
            (llm._backend(conn) or {}).get("url") or ""]
    if all(_endpoint_is_local(u) for u in urls if u):
        return
    cfg = budget.load_config(conn)
    if offbox_consent(cfg):
        return
    if ai_paused(cfg):
        raise ValueError(PAUSED_REFUSAL.format(
            what="a check",
            sent="its image, including the full bank routing and account "
                 "number printed on its face,",
            figures="details"))
    raise ValueError(
        "reading a check would send its image — including the full bank "
        "routing and account number printed on its face — to the LLM "
        "endpoint you configured, which is not on this machine or network. "
        "Enter the details by hand, point Settings → Advanced → AI at a "
        "local model, or turn on 'allow sensitive documents to be sent to "
        "my remote model' in Settings → Advanced → AI if you intend to "
        "send it.")


def parse_one(conn, receipt_id: str, transport=None,
              claimed: bool = False) -> dict:
    """Run the vision LLM over one stored receipt (PDFs are rasterized
    first). Stamps status 'parsing' while it runs so the UI can show live
    progress. Raises ValueError for user-facing problems; records failed
    status on LLM/parse errors.

    claimed=True means the caller already holds the claim() — the API
    routes claim before spawning their thread so the first status poll
    sees 'parsing'. Everyone else (the sweep) claims here; losing the
    claim returns {'status': 'parsing'} and touches nothing."""
    from . import llm_categorize as llm
    r = conn.execute(
        "SELECT r.id, r.txn_id, r.image, r.mime, r.kind, r.status, "
        "       r.image_optimized, r.optimized_mime, "
        "       t.date AS txn_day, r.created_at "
        "FROM receipts r LEFT JOIN transactions t ON t.id = r.txn_id "
        "WHERE r.id = %s::uuid",
        (receipt_id,)).fetchone()
    if r is None:
        raise ValueError("no such receipt")
    backend = llm._backend(conn, role="vision")
    if not backend.get("url"):
        raise ValueError("no LLM configured — Settings → Advanced → AI")
    # receipts read with a dedicated vision model when configured —
    # the chat model that categorizes merchants is often text-only
    vision = str(backend.get("vision_model") or "").strip()
    if vision:
        backend = {**backend, "model": vision}
    is_check = r["kind"] == "check"
    if is_check:
        # a check is not a coffee receipt: its face carries the full
        # routing and account number (the MICR line), and people write
        # account numbers on memo lines — the same class of document the
        # tax-doc gate exists for. Both hops are gated: the image to the
        # vision model here, and the payee+memo to the chat model after
        # the parse. On an unclaimed call the refusal leaves the row
        # untouched, like "no LLM configured"; the API routes claim
        # BEFORE calling (claimed=True), and a raise there would strand
        # the row at 'parsing' — endless spinner, retry button hidden —
        # so the refusal is recorded as a failed parse with its reason.
        try:
            _require_check_offbox_consent(conn)
        except ValueError as e:
            # Recorded as a FAILED parse with its reason on both paths:
            # the clients show `error` (and the retry) for 'failed' only,
            # so a refusal left at 'uploaded' would be invisible, and one
            # left at a stale 'parsing' (the sweep reclaiming a died
            # thread's row) an endless spinner. Guarded on the state read, so a
            # parse that finished concurrently is never marked failed.
            conn.execute(
                "UPDATE receipts SET status='failed', error=%s "
                "WHERE id=%s AND status IN ('uploaded', 'parsing')",
                (str(e)[:400], r["id"]))
            raise
    if claimed:
        # the caller's claim() was the last write to the row, so the
        # parsed_at it stamped is this attempt's token
        cur = conn.execute(
            "SELECT parsed_at FROM receipts WHERE id=%s"
            " AND status='parsing'", (r["id"],)).fetchone()
        attempt = cur["parsed_at"] if cur else None
    else:
        attempt = _claim(conn, receipt_id)
        if attempt is None:
            return {"status": "parsing"}  # someone else is mid-parse
    try:
        # the vision model reads the ENHANCED copy when one exists —
        # cropped/deskewed/contrast-boosted text OCRs better than the raw
        # photo. The untouched original stays the fallback (and the PDF path).
        if r["image_optimized"] is not None:
            img, mime = bytes(r["image_optimized"]), r["optimized_mime"]
        else:
            img, mime = bytes(r["image"]), r["mime"]
        if not _DECODE_GATE.acquire(timeout=_DECODE_WAIT_S):
            raise ReceiptRefusal(BUSY_ERROR)
        try:
            if mime == "application/pdf":
                img, mime = _pdf_first_page_png(img), "image/png"
            else:
                img, mime = _shrink_image(img, mime)
        finally:
            _DECODE_GATE.release()
        b64 = base64.b64encode(img).decode()
        messages = [{"role": "user", "content": [
            {"type": "text", "text": _CHECK_PROMPT if is_check else _PROMPT},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]}]
        raw = llm._chat(messages, max_tokens=1500, transport=transport,
                        backend=backend)
        parsed = llm.json_answer(
            raw, _CHECK_KEYS if is_check else _RECEIPT_KEYS)
        if parsed is None:
            # the reply can carry the receipt's own contents: DEBUG only,
            # and kept out of the feedback bundle's log ring
            log.debug("receipt parse: reply was not JSON: %r",
                      (raw or "")[:200], extra={"no_capture": True})
            raise ProseAnswer("no JSON object in the reply")
        items = [] if is_check else (parsed.get("items") or [])
        if not isinstance(items, list):
            raise ValueError("items not a list")
    except Exception as e:                        # noqa: BLE001
        conn.execute(
            "UPDATE receipts SET status='failed', error=%s WHERE id=%s"
            f" AND {_NOT_MANUAL} AND {_ATTEMPT}",
            (_friendly_error(e, bool(vision)), r["id"], attempt))
        return {"status": "failed",
                "error": BUSY_ERROR if _is_busy(e) else str(e)}
    # bound everything the model returned BEFORE any write: a line whose
    # amount is not a finite number is dropped, a qty that is not becomes
    # unknown, strings are capped — and the writes below then run as one
    # transaction under the same failure handler as the call itself, so a
    # refused value can never strand the row at 'parsing' with half its
    # items written
    clean_items, clean_rows = [], []
    for i, it in enumerate(items[:200]):
        if not isinstance(it, dict):
            continue
        amount = _finite(it.get("amount"))
        if amount is None:
            continue
        qty = it.get("qty")
        qty = _finite(qty) if qty is not None else None
        desc = str(it.get("description") or "")[:ITEM_DESC_MAX]
        clean_rows.append((r["id"], i, desc, qty, amount))
        clean_items.append({"line": i, "description": desc, "amount": amount})
    # an ambiguous printed date (03/04) is read against the charge the
    # paper is attached to, or else the day it was photographed — that day
    # on the household's own calendar, the one the matcher's "today" is
    # kept in: a receipt snapped at 7pm Pacific is not tomorrow's in UTC
    near = _as_day(r["txn_day"]) or _snap_day(conn, r["created_at"])
    meta = (_clean_check_meta(parsed, near) if is_check
            else _clean_receipt_meta(parsed, near))
    try:
        with conn.transaction():
            # the row first, under a lock: a person who typed the details
            # in while the model was reading keeps them (and the line
            # items stay as they were)
            if conn.execute(
                    "SELECT 1 FROM receipts WHERE id=%s"
                    f" AND {_NOT_MANUAL} FOR UPDATE",
                    (r["id"],)).fetchone() is None:
                raise _TakenByHand
            if conn.execute(
                    "SELECT 1 FROM receipts WHERE id=%s"
                    " AND status IN ('parsing', 'failed')",
                    (r["id"],)).fetchone() is None:
                raise _AlreadyRead
            conn.execute("DELETE FROM receipt_items WHERE receipt_id = %s",
                         (r["id"],))
            for row in clean_rows:
                conn.execute(
                    """INSERT INTO receipt_items (receipt_id, line,
                                                  description, qty, amount)
                       VALUES (%s,%s,%s,%s,%s)""", row)
            conn.execute(
                "UPDATE receipts SET status='parsed', parsed=%s, error=NULL, "
                "parsed_at=now() WHERE id=%s", (jsonb(meta), r["id"]))
    except _TakenByHand:
        return {"status": "parsed", "kept": MANUAL}
    except _AlreadyRead:
        return {"status": "parsed", "kept": "earlier-attempt"}
    except Exception as e:                        # noqa: BLE001
        conn.execute(
            "UPDATE receipts SET status='failed', error=%s WHERE id=%s"
            f" AND {_NOT_MANUAL} AND {_ATTEMPT}",
            (_friendly_error(e, bool(vision)), r["id"], attempt))
        return {"status": "failed",
                "error": BUSY_ERROR if _is_busy(e) else str(e)}
    if r["txn_id"] is None and not is_check:
        # a receipt snapped before its charge: now that its total, date and
        # store are known, look for the charge. Best-effort like the check
        # categorize below — a matcher failure never un-parses the receipt,
        # and the next sync tries again.
        try:
            from . import receipt_match
            receipt_match.match_receipt(conn, str(r["id"]))
        except Exception as e:                    # noqa: BLE001
            log.warning("receipt match after parse failed: %s",
                        type(e).__name__)
    if is_check and meta.get("payee"):
        # the check's payee is the transaction's real merchant — feed it
        # through the ordinary categorization flow (rule cache + LLM).
        # Best-effort like the parse itself: a categorize failure never
        # un-parses the check.
        try:
            # asked again: the image took the model a while to read, and a
            # pause or a moved endpoint in that time changes who would be
            # sent the payee and the memo. Refused, the stored rules still
            # file the check.
            try:
                _require_check_offbox_consent(conn)
                may_ask = True
            except ValueError:
                may_ask = False
            llm.categorize_check_payee(conn, r["txn_id"], meta["payee"],
                                       memo=meta.get("memo") or "",
                                       transport=transport,
                                       classify=may_ask)
            # the person may have said whom the check paid while the model
            # was reading: their answer decides, as it does on every pass
            # (from the rule cache, which their own save filled)
            note = conn.execute(
                "SELECT note FROM transaction_notes WHERE txn_id=%s",
                (r["txn_id"],)).fetchone()
            answer = llm.answered_payee(note["note"] if note else None)
            if answer and answer != meta["payee"]:
                llm.categorize_check_payee(conn, r["txn_id"], answer,
                                           classify=False)
            # the image removed while its payee was being classified says
            # nothing any more
            if image(conn, str(r["id"])) is None:
                llm.refile_without_image(conn, r["txn_id"])
        except Exception as e:                    # noqa: BLE001
            log.warning("check payee categorize failed: %s", e)
    return {"status": "parsed", "items": len(clean_items), **meta}


def _snap_day(conn, created_at) -> dt.date | None:
    """The household's calendar day a receipt was photographed on."""
    if not isinstance(created_at, dt.datetime):
        return _as_day(created_at)
    if created_at.tzinfo is None:
        return created_at.date()
    from .. import localtime
    from . import budget
    return created_at.astimezone(
        localtime.tenant_tz(budget.load_config(conn))).date()


def _as_day(v) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return as_date(str(v)[:10]) if v else None
    except ValueError:
        return None


def _like_literal(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _finite(v) -> float | None:
    """A model-returned number, or None. `json.loads` accepts NaN and
    Infinity; DOUBLE PRECISION stores them, JSONB refuses them, and the
    JSON the API serves cannot carry them — so none of them may land."""
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        # OverflowError: an int too wide for a double — a barcode read as
        # a price is exactly that shape
        return None
    return f if math.isfinite(f) else None


# How close to the snap date a reading of an ambiguous printed date must
# be to win over the other reading.
_NEAR_SNAP_DAYS = 7


def iso_date(v, near: dt.date | None = None) -> str | None:
    """A date the model read, as ISO YYYY-MM-DD, or None.

    Asked for ISO, a vision model still copies the date as printed —
    09/26/2026, 9/26/26, 26.09.2026 — and the matcher, the list and the
    edit form all read ISO. A two-number date is read the way the CSV
    import reads one: day-first when the first number cannot be a month,
    month-first when the second cannot. When both can (03/04), `near` —
    the day the paper was photographed, or the charge it is attached to —
    decides: a receipt is printed on or before that day and usually within
    the week, so a reading after it, or a reading far from it while the
    other is close, is the wrong one. Only when the day cannot tell does
    month-first stand (the US receipt). That guess is left in rather than
    dropped: with no printed date the matcher centres its window on the
    snap date and could pair a same-amount charge there, while a wrong
    printed date only makes the automatic match miss, and the receipt
    waits for a person. Anything that is not a date comes back None, and
    the matcher falls back to the snap date."""
    from ..sync.csvimport import _SLASH_DATE, _parse_date, date_order
    if v is None or isinstance(v, (bool, float)):
        return None
    if isinstance(v, int):
        # a model that drops the separators returns 20240105 as a number
        v = str(v)
    if isinstance(v, dt.datetime):
        v = v.date()
    if isinstance(v, dt.date):
        return v.isoformat()
    s = str(v).strip()[:40]
    if not s:
        return None
    try:
        return as_date(s[:10]).isoformat()
    except ValueError:
        pass
    if len(s) == 8 and s.isdigit():
        try:
            return dt.date(int(s[:4]), int(s[4:6]), int(s[6:])).isoformat()
        except ValueError:
            return None
    two = date_order([s])
    s2 = s.replace(".", "/").replace("-", "/") if s[:1].isdigit() else s
    m = _SLASH_DATE.match(s2)
    if near is not None and m and m.group(1) != m.group(2) \
            and int(m.group(1)) <= 12 and int(m.group(2)) <= 12:
        picked = _nearer_reading(s2, near, _parse_date)
        if picked is not None:
            return picked.isoformat()
    try:
        return _parse_date(s2, two).isoformat()
    except (ValueError, TypeError):
        return None


def _nearer_reading(s: str, near: dt.date, parse) -> dt.date | None:
    """Of the month-first and day-first readings of an ambiguous date, the
    one the photograph's day vouches for — or None when it vouches for
    neither (both fit, or neither does)."""
    try:
        readings = {parse(s, "mdy"), parse(s, "dmy")}
    except (ValueError, TypeError):
        return None
    fits = [d for d in readings
            if near - dt.timedelta(days=366) <= d <= near + dt.timedelta(days=1)]
    if len(fits) == 1:
        return fits[0]
    close = [d for d in fits
             if abs((near - d).days) <= _NEAR_SNAP_DAYS]
    return close[0] if len(close) == 1 else None


def _clean_check_meta(parsed: dict, near: dt.date | None = None) -> dict:
    """Bound what the model returned before it hits JSONB — strings capped,
    amount coerced to a positive float or dropped."""
    def s(key: str, n: int):
        v = parsed.get(key)
        return None if v is None else str(v).strip()[:n] or None
    amount = _finite(parsed.get("amount"))
    return {"check_number": s("check_number", 20), "payee": s("payee", 120),
            "amount": abs(amount) if amount is not None else None,
            "date": iso_date(parsed.get("date"), near), "memo": s("memo", 160),
            "bank": s("bank", 80)}


# The most of a receipt's store name kept: what a parse reads, what the
# details door takes and set_details stores. Both clients' details forms
# check the same bound (receiptDetailsDraft).
STORE_MAX = 80


def _clean_receipt_meta(parsed: dict, near: dt.date | None = None) -> dict:
    """The plain-receipt sibling of _clean_check_meta — the vision model's
    reply is not the prompted schema by contract, only by habit: a
    merchant that comes back as an object would crash the SPA's render, and
    a non-finite total would strand the row."""
    def s(key: str, n: int):
        v = parsed.get(key)
        if v is None:
            return None
        if isinstance(v, dict):
            v = v.get("name") or v.get("value") or ""
        return str(v).strip()[:n] or None
    return {"merchant": s("merchant", STORE_MAX),
            "date": iso_date(parsed.get("date"), near),
            "total": _finite(parsed.get("total")),
            "tax": _finite(parsed.get("tax")),
            "tip": _finite(parsed.get("tip"))}


def set_details(conn, receipt_id: str, *, total: float, date: dt.date,
                merchant: str | None = None,
                keep_merchant: bool = True) -> dict | None:
    """A person types in what the AI could not read — or read wrong: the
    total (negative on a return slip), the date and, optionally, the
    store. Stored as the receipt's parsed fields under the same keys a parse
    writes (so the matcher reads them like any other), marked `source:
    manual`, status 'parsed'. With `keep_merchant` a store the AI already
    read survives a save that names none; tax and tip it read survive too.
    From here on no parse writes over the row (see MANUAL). Returns the
    row's txn_id and parsed fields, or None when there is no such purchase
    receipt."""
    with conn.transaction():
        row = conn.execute(
            "SELECT txn_id, kind, parsed FROM receipts"
            " WHERE id = %s::uuid FOR UPDATE", (receipt_id,)).fetchone()
        if row is None or row["kind"] != "receipt":
            return None
        was = row["parsed"] if isinstance(row["parsed"], dict) else {}
        store = (merchant or "").strip()[:STORE_MAX] or None
        if store is None and keep_merchant:
            store = was.get("merchant")
        meta = {"merchant": store, "date": date.isoformat(),
                "total": round(float(total), 2),
                "tax": _finite(was.get("tax")),
                "tip": _finite(was.get("tip")),
                "source": MANUAL}
        conn.execute(
            "UPDATE receipts SET status='parsed', parsed=%s, error=NULL,"
            " parsed_at=now() WHERE id=%s::uuid",
            (jsonb(meta), receipt_id))
    return {"txn_id": row["txn_id"], "parsed": meta}


# The nightly pass reads households one after another, so one household's
# slow reads delay every household behind it in the same step. Each
# household's pass stops claiming new receipts once this much time has gone;
# the first read always runs, and whatever is left stays queued, oldest
# first, for the next night. Worst case per household is this plus one
# read's request timeout.
NIGHTLY_READ_S = 300.0
_clock = time.monotonic


def parse_pending(conn, limit: int = 10, transport=None) -> dict:
    """Nightly sweep: parse stored-but-unparsed receipts (PDFs included —
    they rasterize) when an LLM is configured. Silent no-op otherwise
    (attachment-only mode). Also reclaims receipts stuck 'parsing' for
    over 10 minutes (a died worker/thread mid-parse), and receipts that
    failed only because the decode gate was busy (see BUSY_RETRY_DAYS).
    Stops claiming after NIGHTLY_READ_S, leaving the rest for the next
    night."""
    from . import llm_categorize as llm
    if not llm.configured(conn, role="vision"):
        return {"parsed": 0, "failed": 0, "skipped": "no-llm"}
    # a check the sweep refused (off-box consent missing) is marked
    # failed with its reason, so it leaves this queue instead of filling
    # every night's batch and starving every newer receipt; anything
    # with a recorded error still queues last
    rows = conn.execute(
        f"""SELECT id FROM receipts WHERE status = 'uploaded'
           OR (status = 'parsing'
               AND parsed_at < now() - interval '{STALE_PARSE}')
           OR (status = 'failed' AND error = %s
               AND created_at > now() - make_interval(days => %s))
           ORDER BY (error IS NOT NULL), created_at LIMIT %s""",
        (BUSY_ERROR, BUSY_RETRY_DAYS, limit)).fetchall()
    parsed = failed = 0
    started = _clock()
    for i, r in enumerate(rows):
        if i and _clock() - started >= NIGHTLY_READ_S:
            return {"parsed": parsed, "failed": failed, "stopped": "time"}
        try:
            out = parse_one(conn, str(r["id"]), transport=transport)
            if out["status"] == "parsed":
                parsed += 1
            else:
                failed += 1
                if out.get("error") == BUSY_ERROR:
                    # the gate is still full: every later row would wait
                    # out the same timeout and fail the same way, so the
                    # rest wait for the next sweep
                    break
        except ValueError:
            failed += 1
    return {"parsed": parsed, "failed": failed}


# ---- expense report ---------------------------------------------------------

# ---- what a receipt's lines count as (specs/receipts.md) ---------------

# a line that is how the receipt was PAID, not something bought: the
# tender ("VISA 1234", "card payment"), change, a subtotal or
# total the model listed as an item
_TENDER_HEAD_RE = re.compile(
    r"^\W*(total|sub\W?total|balance( due)?|amount (due|paid|tendered)|"
    r"change( due)?|tender(ed)?|cash( tendered)?|(sales )?tax)\b"
    r"|^\W*(visa|master\W?card|amex|american express|discover|debit|"
    r"credit)( card)?\b",
    re.I)
# Things sold whose name opens like a payment line: "Credit card reader",
# "Cash box", "Balance bike". Only a word that names a thing and that no
# till prints beside a payment belongs here; whatever is not listed stays a
# payment, because a payment counted as a purchase doubles the receipt.
_GOODS = frozenset("""
    ball beam bike bikes board boards book books box boxes case cases course
    envelope envelopes holder holders hosting magazine magazines mat mats
    organizer pad pads paper photo photos pouch purse purses reader readers
    roll rolls sleeve sleeves tin tray trays wallet wallets wrap wrapping
    """.split())
# After a tax or a total the next word is usually what was taxed or added
# up ("TAX PAPER BAG", "TOTAL BOOKS"), so these have their own short lists
_GOODS_AFTER = {
    "tax": frozenset("preparation preparer return returns software".split()),
    "total": frozenset("cereal yogurt yoghurt".split()),
}
# what only a card terminal or a cash drawer prints: with one of these the
# line is a payment whatever else it says
_PAID_SIGNS = frozenset("""
    acct aid amount approval approved auth authorization change copy
    declined due entry ending paid ref signature tend tender tendered
    """.split())
_CARD_NUMBER_RE = re.compile(
    r"[*\u2022#]{2}|\bx{2,}(?![a-z])"
    r"|\b(visa|master\W?card|amex|discover|debit|credit|card)\W{0,3}\d{4}\b",
    re.I)


def _names_goods(text: str, words: list[str]) -> bool:
    if len(words) < 2 or _CARD_NUMBER_RE.search(text):
        return False
    rest = words[1:]
    head = "tax" if words[:2] == ["sales", "tax"] else words[0]
    if head not in _GOODS_AFTER and not _PAID_SIGNS.isdisjoint(rest):
        return False
    return not _GOODS_AFTER.get(head, _GOODS).isdisjoint(rest)


# "payment" beside a tender word: a word AFTER it from the first set, or
# one BEFORE it from the second. Tested on the line's words rather than
# with `payment.*card` alternations, which backtrack in time quadratic in
# the line's length when no closing word follows
_WORD_RE = re.compile(r"\w+")
_TENDER_AFTER_PAYMENT = frozenset((
    "card", "credit", "debit", "visa", "mastercard", "amex", "web", "online",
    "cash", "check", "cheque"))
_TENDER_BEFORE_PAYMENT = frozenset((
    "card", "credit", "debit", "visa", "mastercard", "amex", "web",
    "online"))


def _is_tender_unclipped(text: str) -> bool:
    words = [w.casefold() for w in _WORD_RE.findall(text)]
    if _names_goods(text, words):
        return False
    if _TENDER_HEAD_RE.search(text):
        return True
    seen_before = False
    paid = False
    for w in words:
        if w == "payment":
            if seen_before:
                return True
            paid = True
        elif paid and w in _TENDER_AFTER_PAYMENT:
            return True
        elif w in _TENDER_BEFORE_PAYMENT:
            seen_before = True
    return False


def is_tender_line(description: str | None) -> bool:
    # clipped to the length a stored line can have, so the cost of the
    # test never depends on what a caller hands it
    return _is_tender_unclipped((description or "")[:ITEM_DESC_MAX])


# a line that speaks of paying, for `_uncount_the_payment`; not the words
# of ordinary goods ("oil change", "first aid", a shoe named Balance)
_PAYING = _TENDER_AFTER_PAYMENT | {
    "payment", "paid", "discover", "tax", "approved", "tend", "tender",
    "tendered"}


def _uncount_the_payment(lines: list[dict], paid: list[float]) -> None:
    """A line that speaks of paying and is for exactly what the slip came
    to is how it was paid, whatever thing it also names, once other lines
    are there to be what was bought. Alone on its slip ("Tax return
    preparation", and nothing else) it is the purchase."""
    kept = [ln for ln in lines if ln["counted"]]
    whole = sum(float(ln.get("amount") or 0.0) for ln in kept)
    for ln in kept:
        amount = float(ln.get("amount") or 0.0)
        words = _WORD_RE.findall(
            (ln.get("description") or "")[:ITEM_DESC_MAX].casefold())
        if (abs(whole - amount) > 0.05 and not _PAYING.isdisjoint(words)
                and any(p > 0 and abs(abs(amount) - p) < 0.005
                        for p in paid)):
            ln["counted"] = False
            whole -= amount


def _tolerance(ref: float) -> float:
    return max(0.05, 0.005 * abs(ref))


def reconcile(items: list[dict], parsed: dict | None,
              charge: float | None) -> dict:
    """What each of a receipt's lines counts as, and whether they add up —
    the ONE place the Receipts page, the receipt panel and the itemized
    report learn it (specs/receipts.md).

    `items` are the stored lines ({line, description, qty, amount, ...}),
    `parsed` the receipt's printed total/tax/tip, `charge` the ledger
    amount as signed (positive = money out, negative = a refund) or None
    while it waits; waiting, a slip whose printed total is negative is a
    return and counts as one. Returns {"lines": [{**item, "amount": the line's
    total, "counted": bool}], "gap": the size of the charge less the size
    of lines + tax + tip when that is more than a few cents, else None —
    positive means the lines come to less, on a refund as on a charge}.

    - A payment/tender line is not counted, nor is one that speaks of
      paying and equals the total or the amount paid beside other lines.
    - The counted lines are read so they net positive (a slip netting
      negative is the model's sign and is flipped whole; a coupon beside
      its item stays negative). On a refund they are then negated: the
      slip counts as money back.
    - A quantity is read as the model meant it: where lines × quantity
      (+ tax + tip) reconcile with the printed total (or the charge) and
      the lines as read do not, each amount was a unit price."""
    parsed = parsed if isinstance(parsed, dict) else {}
    lines = [{**it, "counted": not is_tender_line(it.get("description"))}
             for it in items]
    total = _finite(parsed.get("total"))
    _uncount_the_payment(
        lines, [abs(v) for v in (total, charge) if v is not None])
    kept = [ln for ln in lines if ln["counted"]]
    amounts = [float(ln.get("amount") or 0.0) for ln in kept]
    refund = (charge < 0 if charge is not None
              else total is not None and total < 0)
    # the rest is worked in the size of the money: the slip's NET sign
    # decides (a coupon beside its item is not a return), and a refund's
    # lines are put back to negative at the end
    if amounts and sum(amounts) < 0:
        for ln in kept:
            ln["amount"] = -float(ln.get("amount") or 0.0)
    if charge is not None:
        charge = abs(charge)
    extras = sum(abs(v) if refund else v
                 for v in (_finite(parsed.get("tax")),
                           _finite(parsed.get("tip")))
                 if v is not None and (v != 0 if refund else v > 0))
    if refund and total is not None:
        total = abs(total)
    ref = total if total is not None and total > 0 else charge
    plain = sum(float(ln.get("amount") or 0.0) for ln in kept)

    def times(ln):
        q = _finite(ln.get("qty"))
        a = float(ln.get("amount") or 0.0)
        return a * q if q is not None and q > 1 else a
    multiplied = sum(times(ln) for ln in kept)
    if (ref is not None and abs(multiplied - plain) > 0.005
            and abs(multiplied + extras - ref) <= _tolerance(ref)
            and abs(plain + extras - ref) > _tolerance(ref)):
        for ln in kept:
            ln["amount"] = round(times(ln), 2)
    counted = sum(float(ln.get("amount") or 0.0) for ln in kept)
    against = charge if charge is not None else ref
    gap = None
    if against is not None and kept:
        diff = round(against - (counted + extras), 2)
        if abs(diff) > _tolerance(against):
            gap = diff
    if refund:
        for ln in kept:
            ln["amount"] = -float(ln.get("amount") or 0.0)
    return {"lines": lines, "gap": gap}


def _counted_lines_query(conn, where: str, params: list
                         ) -> tuple[str, list, list[str]]:
    """The SQL _counted_lines runs, its parameters, and the receipts the
    search hit (found first, so only their slips are read)."""
    hit = [r["receipt_id"] for r in conn.execute(
        f"""SELECT DISTINCT ri.receipt_id::text AS receipt_id
              FROM receipt_items ri
              JOIN receipts r ON r.id = ri.receipt_id
              LEFT JOIN transactions t ON t.id = r.txn_id
             WHERE {where}""", params).fetchall()]
    names = [_waiting_store_names(conn), _household_zone(conn)]
    return (f"""WITH hit AS (
                SELECT unnest(%s::uuid[]) AS receipt_id)
            SELECT ri.receipt_id::text AS receipt_id, ri.line,
                   ri.description, ri.qty, ri.amount, ri.tag,
                   r.txn_id, r.parsed AS r_parsed, t.amount AS t_amount,
                   {_ITEM_DATE} AS date, {_ITEM_PAYEE} AS payee
              FROM receipt_items ri
              JOIN hit ON hit.receipt_id = ri.receipt_id
              JOIN receipts r ON r.id = ri.receipt_id
              LEFT JOIN transactions t ON t.id = r.txn_id
              {MC_JOIN}
              {_WM_JOIN}
             ORDER BY ri.receipt_id, ri.line""",
        [hit] + names, hit)


def _counted_lines(conn, where: str, params: list, *,
                   tag: str | None = None) -> list[dict]:
    """Every counted line of the receipts having a line that matches
    `where` (over ri / r / t), with its line total, its receipt's date and
    store, and the receipt's `gap` — the receipt's other lines are read too,
    because whether an amount is a unit price is a question about the
    whole receipt. Each line says whether it `counts`: only the lines of
    the receipt counted for its slip do, and never one off the ledger
    (`why`: 'same_slip' | 'off_ledger'; receipt_identity.slips, ranked
    for `tag` on a tag report). A counted line of a receipt another
    counted receipt reads exactly like is `suspected` (the total may hold
    the purchase twice until the person answers), and `note` is the words
    printed beside a line, decided here."""
    from . import receipt_identity
    sql, args, hit = _counted_lines_query(conn, where, params)
    if not hit:
        return []
    slip = receipt_identity.slips(conn, hit, tag=tag)
    twice = receipt_identity.doubled(conn, slip, tag=tag)
    rows = conn.execute(sql, args).fetchall()
    out: list[dict] = []
    for _, grp in itertools.groupby(rows, key=lambda r: r["receipt_id"]):
        grp = [dict(r) for r in grp]
        head = grp[0]
        t_amt = _finite(head["t_amount"])
        got = reconcile(grp, head["r_parsed"], t_amt)
        for ln in got["lines"]:
            if not ln["counted"]:
                continue
            ln.pop("r_parsed", None)
            ln.pop("t_amount", None)
            ln.pop("counted", None)
            ln["gap"] = got["gap"]
            one = slip.get(head["receipt_id"])
            ln["counts"] = one["counts"] if one else True
            ln["why"] = one["why"] if one else None
            ln["suspected"] = ln["counts"] and head["receipt_id"] in twice
            ln["note"] = receipt_identity.line_note(one, ln["suspected"])
            out.append(ln)
    return out


def report(conn, tag: str, year: int, month: int) -> dict:
    """Tag + month → the Schedule-C rows: every tagged line item with its
    transaction context and receipt link."""
    start = dt.date(year, month, 1)
    end = (start.replace(year=year + 1, month=1) if month == 12
           else start.replace(month=month + 1))
    # the same lines the item search lists, counted the same way: a receipt
    # still waiting for its charge is a real purchase a person can tag, and
    # belongs on the report under the date and store it printed (the snap
    # day when it printed none); one whose charge left the ledger does not
    lines = _counted_lines(
        conn, "ri.tag = %s AND (r.txn_id IS NULL OR t.removed = 0)",
        [tag.strip()], tag=tag.strip())
    rows = sorted(
        (ln for ln in lines if ln["tag"] == tag.strip() and ln["counts"]
         and ln["date"] is not None and start <= _as_day(ln["date"]) < end),
        key=lambda r: (_as_day(r["date"]), r["receipt_id"], r["line"]))
    for r in rows:
        r.pop("gap", None)
        r.pop("why", None)
    total = round(sum(r["amount"] or 0 for r in rows), 2)
    from . import receipt_identity
    return {"tag": tag, "year": year, "month": month,
            "total": total, "count": len(rows), "rows": rows,
            # the total may hold a purchase twice: said where it is read
            "note": receipt_identity.group_note(
                len({r["receipt_id"] for r in rows if r["suspected"]}))}


# ---- item search & grouping ----------------------------------------

# "How much do I spend at X" is a question about what the user calls the
# merchant, so the merchant grouping uses the same display key the ledger
# and the Merchants catalog render — otherwise one business splits into a
# row per raw spelling on a screen that exists to total it.
#
# A receipt snapped before its charge reached the ledger is already read:
# its lines are real purchases, and a person can tag them while the
# receipt waits. So the items join the ledger LEFT, and a waiting
# receipt's lines carry the store and date the receipt itself printed
# (the snap day when it printed none) until the charge arrives.
# what the Receipts page calls a store nobody knows (the clients' own
# UNKNOWN_STORE)
UNKNOWN_STORE = "Unknown store"
#
# The store a waiting receipt printed is the model's raw spelling ("CORNER
# MARKET #0123"), and the ledger shows that business under its display name
# ("Corner Market"). The printed name is put through the canonicaliser the
# ledger uses (the matcher reads store names the same way) and filed under
# the ledger's display name for that business when the ledger has one, so
# a store's waiting and attached receipts total on ONE row. The mapping is
# computed per request (`_waiting_store_names`) and joined in as `wm`.
_ITEM_PAYEE = (f"COALESCE({DISPLAY_MERCHANT}, wm.store, "
               "NULLIF(r.parsed->>'merchant', ''))")
_WM_JOIN = ("LEFT JOIN jsonb_each_text(%s::jsonb) AS wm(printed, store)"
            " ON r.txn_id IS NULL AND wm.printed = r.parsed->>'merchant'"
            # the household's zone rides along with the store map (one
            # more parameter, straight after it): the snap DAY below is a
            # calendar day where the household lives, and the session's
            # own zone is UTC
            " CROSS JOIN (SELECT %s::text AS tz) hz")
# the printed date is cast only when it is one: a stored string that is
# not a date must hide one row's date, never fail the whole page. And it
# is believed only inside the window the matcher believes (a year before
# the snap to a day after, receipt_match.facts): a misread year would file
# the purchase under a month it never happened in, so the snap day stands
# in, as it does for the matcher. The window check sits in its own CASE so
# the cast only ever runs on a string already proven to be a date. The snap
# day is the household's (hz.tz, from _WM_JOIN), the same day _snap_day and
# the matcher read: a receipt snapped at 7pm Pacific is not tomorrow's.
_SNAP_DATE = "(r.created_at AT TIME ZONE hz.tz)::date"
_ITEM_DATE = ("COALESCE(t.date, CASE WHEN r.parsed->>'date' ~ "
              "'^[0-9]{4}-[0-9]{2}-[0-9]{2}$' AND "
              "pg_input_is_valid(r.parsed->>'date', 'date') "
              "THEN CASE WHEN (r.parsed->>'date')::date BETWEEN "
              f"{_SNAP_DATE} - 366 AND {_SNAP_DATE} + 1 "
              f"THEN (r.parsed->>'date')::date END END, {_SNAP_DATE})")


def _household_zone(conn) -> str:
    from .. import localtime
    from . import budget
    return localtime.tenant_tz_name(budget.load_config(conn))

def _store_key(name) -> str:
    from .merchant_dedup import canonical_merchant
    name = str(name or "").strip()
    return (canonical_merchant(name) or name).casefold() if name else ""


def _waiting_store_names(conn) -> str:
    """JSON {printed store name: name to file it under} for the stores
    printed on waiting receipts that have line items. The ledger's display
    name for the same business wins (the one on the most rows when a few
    spellings canonicalise alike); a store the ledger has never seen files
    under its canonical form, so two spellings of it still share a row."""
    import json
    from .merchant_sql import RAW_KEY
    printed = [r["m"] for r in conn.execute(
        """SELECT DISTINCT r.parsed->>'merchant' AS m
             FROM receipts r
            WHERE r.txn_id IS NULL
              AND NULLIF(r.parsed->>'merchant', '') IS NOT NULL
              AND EXISTS (SELECT 1 FROM receipt_items ri
                           WHERE ri.receipt_id = r.id)
            LIMIT 500""").fetchall()]
    keys = {m: _store_key(m) for m in printed}
    keys = {m: k for m, k in keys.items() if k}
    if not keys:
        return "{}"
    # read only ledger names sharing a word with a printed store, so the
    # canonicaliser runs over a handful of rows, not the whole ledger
    words = sorted({w for k in keys.values() for w in k.split()
                    if len(w) >= 3})
    ledger: dict[str, tuple[int, str]] = {}
    if words:
        pats = [f"%{_like_literal(w)}%" for w in words[:200]]
        for r in conn.execute(
                f"""SELECT {DISPLAY_MERCHANT} AS d, {RAW_KEY} AS raw,
                           count(*) AS n
                      FROM transactions t {MC_JOIN}
                     WHERE t.removed = 0
                       AND ({DISPLAY_MERCHANT} ILIKE ANY(%s)
                            OR {RAW_KEY} ILIKE ANY(%s))
                     GROUP BY 1, 2""", (pats, pats)).fetchall():
            if not r["d"]:
                continue
            for k in {_store_key(r["d"]), _store_key(r["raw"])}:
                n, d = ledger.get(k, (0, ""))
                # the ledger name on the most rows; ties by name, stable
                if (r["n"], r["d"]) > (n, d):
                    ledger[k] = (r["n"], r["d"])
    from .merchant_dedup import canonical_merchant
    return json.dumps({
        m: ledger[k][1] if k in ledger
        else (canonical_merchant(m.strip()) or m.strip())
        for m, k in keys.items()})


_GROUP_KEYS = {
    "item": "LOWER(TRIM(ri.description))",
    # a waiting receipt that printed no store has no payee at all; its
    # group wears the name the clients show for one, so every such receipt
    # totals under one visible row instead of a blank key
    "merchant": f"COALESCE({_ITEM_PAYEE}, '{UNKNOWN_STORE}')",
    "month": f"to_char({_ITEM_DATE}, 'YYYY-MM')",
}


def search_items(conn, q: str = "", group: str = "item",
                 limit: int = 300) -> dict:
    """Line items across every parsed receipt — searchable like
    transactions and groupable ('how much do I spend on shampoo'). Returns
    the newest matching rows (capped) plus aggregates by `group`. Items of
    a receipt still waiting for its charge are included (txn_id null), and
    so are those of a receipt whose charge has left the ledger: the slip is
    still the person's record of what they bought, and the pass that moves
    it to the posted charge or back to waiting (`receipt_match
    .release_stranded`) may not have run yet."""
    where, params = "TRUE", []
    needle = (q or "").strip()[:100]
    if needle:
        # a typed search is a literal, not a pattern: % and _ in it must
        # not widen the match, and it is bounded like any search box
        where += " AND ri.description ILIKE %s ESCAPE '\\'"
        params.append(f"%{_like_literal(needle)}%")
    lines = _counted_lines(conn, where, params)
    # a slip whose counted lines net negative sits on a refund (reconcile
    # nets every other slip positive): its negative lines were brought
    # back, and take their items off what was bought
    net: dict = {}
    for ln in lines:
        net[ln["receipt_id"]] = (net.get(ln["receipt_id"], 0.0)
                                 + float(ln["amount"] or 0.0))
    if needle:
        low = needle.casefold()
        lines = [ln for ln in lines
                 if low in (ln["description"] or "").casefold()]
    lines.sort(key=lambda r: (r["receipt_id"], r["line"]))
    lines.sort(key=lambda r: _as_day(r["date"]) or dt.date.min, reverse=True)
    truncated = len(lines) > limit

    def key_of(ln):
        if group == "merchant":
            return ln["payee"] or UNKNOWN_STORE
        if group == "month":
            day = _as_day(ln["date"])
            return f"{day.year:04d}-{day.month:02d}" if day else None
        return (ln["description"] or "").strip().lower()
    acc: dict = {}
    for ln in lines:
        # a copy of a slip counted elsewhere, and a line whose charge has
        # left the ledger, are listed, never added up
        if not ln["counts"]:
            continue
        k = key_of(ln)
        g = acc.setdefault(k, {"key": k, "n": 0, "bought": 0,
                               "receipts": set(), "total": 0.0,
                               "last_date": None, "twice": set()})
        if ln["suspected"]:
            g["twice"].add(ln["receipt_id"])
        g["n"] += 1
        # how many were bought: a whole quantity counts as itself, a line
        # with none (or a weighed one) as one item (specs/receipts.md)
        qty = ln.get("qty")
        n = (int(qty) if qty is not None and qty >= 1
             and float(qty).is_integer() else 1)
        returned = (net[ln["receipt_id"]] < 0
                    and float(ln["amount"] or 0.0) < 0)
        g["bought"] += -n if returned else n
        g["receipts"].add(ln["receipt_id"])
        g["total"] += float(ln["amount"] or 0.0)
        day = _as_day(ln["date"])
        if day and (g["last_date"] is None or day > g["last_date"]):
            g["last_date"] = day
    groups = sorted(acc.values(), key=lambda g: (-round(g["total"], 2),
                                                 str(g["key"])))[:150]
    from . import receipt_identity
    for g in groups:
        g["total"] = round(g["total"], 2)
        g["receipts"] = len(g["receipts"])
        # a total holding a receipt another counted one reads like says so
        g["note"] = receipt_identity.group_note(len(g.pop("twice")))
    rows = lines[:limit]
    for r in rows:
        r.pop("gap", None)
    return {"rows": rows, "groups": groups, "truncated": truncated}
