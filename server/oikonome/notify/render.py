"""Short-form summary renders — SMS-sized (and push-sized) phrasings of
the same payloads the cadence emails render. Never a second computation:
each function takes the dict its email counterpart already built
(report.gather for daily, lenses.month_summary /
year_summary for the rest), so the numbers cannot disagree with the
email or the app.

Target shape: verdict line + remaining/over + one top
driver, 2-3 lines, ~160-300 chars. Push uses the same text with the
first line as the notification title.
"""

from __future__ import annotations



# The display names of the two fixed buckets, as the Today tiles
# (todayview.allowances) write them; month_status keys its reasons by the
# internal names.
_BUCKET_LABELS = {"food": "Food", "other": "Everything else"}


def _m(v: float | None) -> str:
    """Whole-dollar money — SMS has no room for cents."""
    v = v or 0
    return f"-${abs(v):,.0f}" if v < 0 else f"${v:,.0f}"


def _sign(v: float) -> str:
    return f"+{_m(v)}" if v >= 0 else f"−{_m(abs(v))}"


def verdict_phrase(verdict: str) -> str:
    """'OVER BUDGET' -> 'OVER budget'. The engine's verdict already ends in
    the word, so every subject, push title and text that wants "budget"
    after the verdict goes through here rather than appending it again."""
    return f"{(verdict or '').upper().replace(' BUDGET', '')} budget"


def _by(amount: float) -> str:
    """" by $45" — or nothing when the amount rounds to no whole dollar:
    "Over budget by $0" says less than "Over budget"."""
    from ..engine.reporting import whole_dollars
    return f" by {_m(amount)}" if whole_dollars(amount) else ""


def short_daily(d: dict, bucket_names: bool = True) -> str:
    """From report.gather()'s dict (the daily email's source).

    `bucket_names=False` keeps the household's own custom-bucket names out
    of the text: each carve-out's allowance is folded back into the Food or
    Everything-else figure it was carved from, so only the two fixed labels
    appear. The daily push takes this form, because its text leaves the
    instance for the publisher's relay and the phone platforms, and a
    bucket name is often a merchant or a person.

    The folded figure is the sum of the Today tiles it stands for, each
    floored at zero as the tile is: an overspent carve-out adds $0, never a
    negative. That is the Today page's own rule for every total it draws
    across tiles (todayview.simple_day_meter, and the web and app headline
    that mirror it): one bucket's overspend is not taken out of another's
    room. Netting the pieces here instead would make the push quote a
    smaller allowance than the tiles the household opens it to."""
    verdict = d.get("verdict", "")
    variance = d.get("variance", 0) or 0
    lines = []
    one = d.get("one_number")
    if one is not None:
        # one number: the hero's own sentence and its per-day line; no
        # bucket is named, so there is nothing to fold for the push
        lines.append(f"Oikonome: {one['headline'].rstrip('.')}.")
        if one.get("day_line"):
            lines.append(f"{one['day_line']}.")
        elif one.get("note"):
            lines.append(f"{one['note']}.")
        return "\n".join(lines)
    # the verdict's own short words lead (todayview.verdict_words), so a
    # cut at the relay's cap never loses them
    from ..web.todayview import verdict_words
    words = verdict_words(d)
    label = words["label"] if words else "On plan"
    rem = d.get("month_remaining_paced")
    if words and words["tone"] == "neutral":
        # a starting budget is named, not judged
        lines.append(f"Oikonome: {label}.")
    elif words and words["tone"] == "over" and verdict != "OVER BUDGET":
        # the month's money is gone inside the verdict's tolerance
        lines.append(f"Oikonome: {label}{_by(-(rem or 0))}.")
    elif verdict == "OVER BUDGET":
        over_month = rem is not None and rem < 0
        lines.append(f"Oikonome: {label}"
                     f"{_by(-rem if over_month else variance)}.")
    elif verdict == "UNDER BUDGET":
        lines.append(f"Oikonome: {label} by {_m(abs(variance))}.")
    else:
        lines.append(f"Oikonome: {label}.")
    # the one top driver — the budget furthest past its plan, same source
    # as the email's "Why" section
    reasons = d.get("reasons") or []
    if reasons:
        r = max(reasons, key=lambda x: x.get("variance", 0))
        if (r.get("variance") or 0) > 0:
            label_ = _BUCKET_LABELS.get(r["bucket"], r["bucket"])
            lines.append(f"{label_}: {_m(r['variance'])} over plan so far.")
    # the number to hit: per-day allowance for the rest of the month, one
    # entry per Today tile. The tiles come from todayview.allowances — the
    # function the Today page, the email HTML and the plain text all render
    # — so a carve-out gets its own entry and the parent's number is the
    # carved one, exactly as the page shows it. Deriving it here from the
    # raw parent buckets would count a carve-out's spending twice and name
    # a bucket by its internal key.
    today = d.get("today")
    dim = d.get("days_in_month")
    buckets = d.get("buckets") or {}
    if (today is not None and dim
            and all("month_budget" in (buckets.get(k) or {})
                    for k in ("food", "other"))):
        from ..web.todayview import allowances
        allow, kids, tiles = allowances(d)
        # a parent whose whole budget went to named categories has no tile
        # on the page, so it has no rate to name here either
        tiles = [(label, a) for label, a in tiles if not a.get("empty")]
        # the days the rates cover: once today has spend a tile's rate
        # spreads over the days after today, so the count is the tiles'
        # own rate_days, not the calendar's days left. Tiles can differ
        # (one has spend today, another not); the smaller count never
        # promises a day's room the rate was not spread over.
        days_left = min((a["rate_days"] for _l, a in tiles),
                        default=max(1, dim - today.day + 1))
        # the whole dollars the tiles and the recovery sentence print
        # (budget.shown_daily), never a second rounding
        from ..engine.budget import shown_daily
        if bucket_names:
            rates = [f"${a['rate_dollars']:,}/day {label}"
                     for label, a in tiles]
        else:
            # allowances lists Food's carve-outs before Everything else's;
            # each rate is already floored at zero, as its tile shows it
            n_food = len(buckets["food"].get("children") or [])
            folded = (("Food", allow["food"]["rate"]
                       + sum(k["rate"] for k in kids[:n_food])),
                      ("Everything else", allow["other"]["rate"]
                       + sum(k["rate"] for k in kids[n_food:])))
            rates = [f"${shown_daily(r):,}/day {label}"
                     for label, r in folded]
        if rates:
            lines.append("Spend at most " + ", ".join(rates)
                         + f" — {days_left} day{'' if days_left == 1 else 's'} left.")
    return "\n".join(lines)


def push_daily(d: dict) -> str:
    """The daily push's one visible line, from the same source as the
    SMS: the verdict first, then the top driver and the daily allowance,
    joined on one line without the "Oikonome:" prefix (the notification's
    title already says who it is from). The relay shows at most 160
    characters; the verdict leads so a cut never loses it. No custom-bucket
    name rides along: the relay and the phone platforms see only the
    verdict, the driver and the two fixed allowance labels."""
    lines = [ln.strip().rstrip(".") for ln in short_daily(
        d, bucket_names=False).split("\n")
             if ln.strip()]
    if lines and lines[0].startswith("Oikonome: "):
        lines[0] = lines[0][len("Oikonome: "):]
    return " · ".join(lines)


def short_monthly(d: dict, label: str) -> str:
    """From lenses.month_summary() — the monthly email's source. A month
    no saved budget stands behind has no verdict and no spendable to
    measure against, so the text says so and gives the spend alone."""
    if d.get("budget_set") is False or not d.get("verdict"):
        return (f"Oikonome, {label}: no budget set · variable "
                f"{_m(d.get('variable_actual'))} · out "
                f"{_m(d.get('spend_total'))}.")
    verdict = d.get("verdict", "")
    variance = d.get("variance", 0) or 0
    if d.get("budget_mode") == "one_number":
        over = variance >= 1
        return (f"Oikonome, {label}: "
                + (f"over by {_m(variance)}" if over else
                   f"spent {_m(d.get('variable_actual'))} of "
                   f"{_m(d.get('variable_budget'))}")
                + f".\nTotal out {_m(d.get('spend_total'))}.")
    from ..web.todayview import verdict_words
    words = verdict_words(d)
    return (f"Oikonome, {label}: "
            f"{words['label'] if words else verdict_phrase(verdict)} "
            f"({_sign(variance)}).\n"
            f"Variable {_m(d.get('variable_actual'))} of "
            f"{_m(d.get('variable_budget'))}; total out "
            f"{_m(d.get('spend_total'))}.")


def short_yearly(d: dict, year: int) -> str:
    """From lenses.year_summary() — the annual email's source."""
    # the months counted are the cells as they are worded: one that
    # ended past its budget counts as over (todayview.keeps_budget)
    from ..web.todayview import keeps_budget
    cells = [c for c in d.get("cells", []) if c.get("verdict")]
    on = sum(1 for c in cells if keeps_budget(c))
    t = d.get("totals") or {}
    lines = [f"Oikonome {year}: on budget {on} of {len(cells)} months."]
    if t.get("spend") is not None:
        line = f"Spent {_m(t['spend'])}"
        if t.get("income") is not None:
            line += f" on {_m(t['income'])} income"
            if t.get("saved") is not None:
                line += f" — {_m(t['saved'])} left over"
                if t.get("rate") is not None:
                    line += f" ({t['rate']:.0f}%)"
        lines.append(line + ".")
    return "\n".join(lines)
