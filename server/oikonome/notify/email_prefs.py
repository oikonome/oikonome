"""Who in the household receives which kind of email.

The recipient list says who is on the household's mail and the mute list
says who asked for none of it. This is the finer switch between the two:
per address, per kind — the daily verdict, each report cadence, and the
alert mail (bank connections, savings goals, collector alerts).

Stored in tenant config under `email_prefs` as the addresses that turned
a kind OFF, by kind: `{"monthly": ["partner@example.com"]}`. Stored that
way round so that absence means what it always meant — everyone on the
list receives everything — and a missing or unreadable value can only
ever fall back to that, never to silence. The keys are fixed kind names,
so nothing that walks config by key name (the export scrub) can mistake
an address for something else and drop it.

A mute still wins: a muted address receives nothing, whatever this says.
The settings door and the worker both read the kinds from here.

One more choice is kept beside the kinds, and it is not one of them: an
address may ask for its mail as plain text. That is a FORMAT, so it is
stored the other way round (the addresses that turned it ON, under
`plain`), it is never consulted by `allows` or `keep`, and no reading of
it can stop a message — an unreadable value means the designed mail.
"""

from __future__ import annotations

KEY = "email_prefs"
# the four scheduled cadences, then everything sent when something happens
# (a stored "weekly" list from an older version is simply never read)
KINDS = ("daily", "monthly", "yearly", "alerts")

# The note a scheduled cadence's heartbeat carries when every address that
# would have been mailed turned that kind off: the day's decision was made
# (nobody wants it), not work still pending, and Doctor says so instead of
# blaming the mail relay.
NOBODY_OPTED_IN = "nobody opted in"

# The format switch: addresses that asked for text-only mail. Deliberately
# not in KINDS, which are the things `keep` may leave an address out of.
PLAIN = "plain"
# every switch the settings doors accept for one address
SWITCHES = KINDS + (PLAIN,)


def _low(address) -> str:
    return str(address or "").strip().lower()


def off_sets(cfg: dict) -> dict[str, set[str]]:
    """Each kind's opted-out addresses, lowercased. Any stored shape is
    tolerated (a restored or hand-edited config): what cannot be read is
    read as nobody opted out."""
    raw = cfg.get(KEY)
    out: dict[str, set[str]] = {k: set() for k in KINDS}
    if not isinstance(raw, dict):
        return out
    for kind in KINDS:
        v = raw.get(kind)
        if isinstance(v, list):
            out[kind] = {_low(a) for a in v if isinstance(a, str) and a.strip()}
    return out


def plain_set(cfg: dict) -> set[str]:
    """The addresses that chose plain-text mail, lowercased. Never raises:
    any shape that cannot be read is nobody."""
    try:
        raw = cfg.get(KEY)
        v = raw.get(PLAIN) if isinstance(raw, dict) else None
        if not isinstance(v, list):
            return set()
        return {_low(a) for a in v if isinstance(a, str) and a.strip()}
    except Exception:                                    # noqa: BLE001
        return set()


def wants_plain(cfg: dict, address) -> bool:
    a = _low(address)
    return bool(a) and a in plain_set(cfg)


def allows(cfg: dict, address, kind: str) -> bool:
    return _low(address) not in off_sets(cfg).get(kind, set())


def keep(cfg: dict, addresses: list[str], kind: str | None) -> list[str]:
    """`addresses` minus those that turned `kind` off. No kind = no
    filter, for the sends that are not one of these kinds."""
    if kind is None:
        return list(addresses)
    off = off_sets(cfg).get(kind, set())
    return [a for a in addresses if _low(a) not in off]


def row(cfg: dict, address) -> dict[str, bool]:
    sets = off_sets(cfg)
    a = _low(address)
    return {k: a not in sets[k] for k in KINDS}


def view(cfg: dict, address) -> dict[str, bool]:
    """What the settings doors answer for one address: each kind (on
    unless turned off) and the plain-text choice (off unless turned on)."""
    return {**row(cfg, address), PLAIN: wants_plain(cfg, address)}


def _store(cfg: dict, sets: dict[str, set[str]],
           plain: set[str] | None = None) -> None:
    """Write the kinds back. `plain` None keeps the stored plain-text
    list as it is, so a change to a kind can never lose it."""
    if plain is None:
        plain = plain_set(cfg)
    clean = {k: sorted(v) for k, v in sets.items() if v}
    if plain:
        clean[PLAIN] = sorted(plain)
    if clean:
        cfg[KEY] = clean
    else:
        cfg.pop(KEY, None)


def set_pref(cfg: dict, address, kind: str, on: bool, cap: int) -> None:
    """Turn one kind on or off for one address, on the stored document
    (the caller holds the config lock). `cap` bounds each kind's list the
    way the mute list is bounded."""
    a = _low(address)
    if kind == PLAIN:
        chosen = plain_set(cfg)
        if on:
            chosen.add(a)
            if len(chosen) > cap:
                raise OverflowError(f"the limit is {cap} addresses")
        else:
            chosen.discard(a)
        _store(cfg, off_sets(cfg), chosen)
        return
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(SWITCHES)}")
    sets = off_sets(cfg)
    if on:
        sets[kind].discard(a)
    else:
        sets[kind].add(a)
        if len(sets[kind]) > cap:
            raise OverflowError(f"the limit is {cap} addresses")
    _store(cfg, sets)


def without(cfg: dict, address) -> None:
    """Forget an address everywhere — the person left the household."""
    a = _low(address)
    sets = off_sets(cfg)
    plain = plain_set(cfg)
    if a in plain or any(a in v for v in sets.values()):
        for v in sets.values():
            v.discard(a)
        plain.discard(a)
        _store(cfg, sets, plain)


def keep_only(cfg: dict, addresses) -> None:
    """Forget every address not in `addresses` — the household's current
    mail list and the people who sign in. Choices left behind by an
    address that is no longer either would never be read, yet would go on
    counting toward the limit."""
    current = {_low(a) for a in addresses if _low(a)}
    sets = off_sets(cfg)
    plain = plain_set(cfg)
    stale = (plain | set().union(*sets.values())) - current
    if not stale:
        return
    for v in sets.values():
        v -= stale
    _store(cfg, sets, plain - stale)


def move(cfg: dict, old, new) -> None:
    """A person's address changed: their choices are theirs and follow
    them, like their mute does. They REPLACE whatever the new address
    held: those were made for a mailbox this person now owns, and a merge
    would leave a kind off that they themselves left on."""
    o, n = _low(old), _low(new)
    if not o or o == n:
        return
    sets = off_sets(cfg)
    plain = plain_set(cfg)
    if (o not in plain and not any(o in v for v in sets.values())
            and n not in plain and not any(n in v for v in sets.values())):
        return
    for v in list(sets.values()) + [plain]:
        had = o in v
        v.discard(o)
        v.discard(n)
        if had:
            v.add(n)
    _store(cfg, sets, plain)
