#!/usr/bin/env python3
"""The usage panel as data, for the usage pop-up mod to draw.

Same readings and the same rules as `swlib.brief_card`, so the pop-up and the
text panel can never disagree; only the drawing differs. Nothing is spawned.

  card_json.py [--session ID]
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib  # noqa: E402


HOUR = 3600
_CLOCK = re.compile(r"^(\d{2}):(\d{2}) ([A-Z][a-z]{2}) (\d{1,2})$")
_DATE = re.compile(r"^([A-Z][a-z]{2}) (\d{1,2})$")
_TIME_ONLY = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?\b", re.I)


def reset_epoch(at, text, now=None):
    """When a window resets, as an epoch in local time, or None.

    A client that gave an epoch is taken at its word. Otherwise the text is
    reworded by swlib's own reader into one shape and read here: a date with
    no year is the next one on or after yesterday, and a bare time of day
    (a 5-hour window) is its next occurrence.
    """
    now = time.time() if now is None else now
    if isinstance(at, (int, float)) or (isinstance(at, str) and at.isdigit()):
        epoch = swlib.number(at)
        return int(epoch) if epoch is not None and 0 < epoch <= 253402300799 else None
    text = swlib._known(text) if text else None
    if not text:
        return None
    text = re.sub(r"\s*\([^()]*\)\s*$", "", text).strip()
    norm = swlib._normalize_reset(text)
    today = dt.datetime.fromtimestamp(now)
    match = _CLOCK.match(norm) or _DATE.match(norm)
    if match:
        parts = match.groups()
        hour, minute, month, day = (int(parts[0]), int(parts[1]), parts[2], int(parts[3])) \
            if len(parts) == 4 else (0, 0, parts[0], int(parts[1]))
        try:
            number = dt.datetime.strptime(month, "%b").month
        except ValueError:
            return None
        # The year is the one that puts the date nearest to now. A reset is
        # never months away, so "31 Dec" read ten minutes into January is
        # last year's, and "Jan 2" read in late December is next year's.
        best = None
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                when = dt.datetime(year, number, day, hour, minute)
            except ValueError:
                continue
            if best is None or abs(when - today) < abs(best - today):
                best = when
        return int(best.timestamp()) if best else None
    clock = _TIME_ONLY.search(text)
    if not clock:
        return None
    hour, minute = int(clock.group(1)), int(clock.group(2) or 0)
    if hour >= 24 or (clock.group(3) and not 1 <= hour <= 12):
        return None
    if clock.group(3):
        hour = hour % 12 + (12 if clock.group(3).lower() == "pm" else 0)
    when = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if when < today:
        when += dt.timedelta(days=1)
    return int(when.timestamp())


def windows(role, kind, usage):
    """Each limit as a figure, when it resets and how long it runs, so the
    pop-up can draw time left and where the current pace leads."""
    extra = usage.get("extra") if isinstance(usage.get("extra"), dict) else {}
    out = []

    def add(name, pct, at, text, hours):
        pct = swlib.number(pct)
        if pct is None or not 0 <= pct <= 100:
            return
        out.append({"name": name, "pct": pct, "resets_at": reset_epoch(at, text),
                    "hours": hours})

    if role == "cursor":
        add("Month", swlib.pool(usage, "included_pct"), None, extra.get("resets"), 720)
    elif kind == "monthly":
        add("Month", swlib.pool(usage, "monthly_pct"), extra.get("monthly_resets_at"),
            extra.get("monthly_resets"), 720)
    else:
        add("5-hour", usage.get("five_hour_pct"), usage.get("five_hour_resets_at"),
            usage.get("five_hour_resets"), 5)
        add("Week", usage.get("seven_day_pct"), usage.get("seven_day_resets_at"),
            usage.get("seven_day_resets"), 168)
        weeks = extra.get("model_weeks")
        for model, week in sorted(weeks.items()) if isinstance(weeks, dict) else []:
            if isinstance(week, dict):
                add("%s week" % model, week.get("pct"), None, week.get("resets"), 168)
    return out


def account(name, cfg):
    key, role, label, readable = swlib.panel_profile(name, cfg)
    row = {"role": key, "label": label}
    if not readable:
        row.update(kind="reason", reason="no usage reading for this sign-in")
        return row
    usage = swlib.load_usage(key)
    state = swlib.freshness(key, cfg=cfg)
    if name != key and swlib.named_mismatch(name, cfg, usage):
        row.update(kind="reason", reason="identity mismatch, check the sign-in")
        return row
    if state not in ("fresh", "stale"):
        row.update(kind="reason", reason=swlib.status_phrase(swlib.status_kind(key))
                   or ("no current reading, refreshing" if name == key else "press Refresh to read limits"))
        return row
    row["age"] = swlib.cache_age(key)
    row["stale"] = state == "stale"
    row["plan"] = swlib._known(usage.get("plan"))
    if role == "cursor":
        row["kind"] = "pools"
        row["pools"] = [{"name": name, "pct": swlib.pool(usage, key)}
                        for name, key in (("included", "included_pct"),
                                          ("auto", "auto_pct"), ("api", "api_pct"))
                        if swlib.pool(usage, key) is not None]
        row["notes"] = [n for n in [swlib.reset_note(role, usage)] if n]
        row["windows"] = windows(role, "pools", usage)
        return row
    row["notes"] = [n for n in (swlib.reset_note(role, usage),
                                swlib.status_phrase(swlib.status_kind(key)),
                                swlib.identity_drift(role, cfg) if name == key else None,
                                swlib.model_week_note(usage)) if n]
    if swlib._is_monthly_only(role, usage):
        row.update(kind="monthly", monthly=swlib.pool(usage, "monthly_pct"),
                   windows=windows(role, "monthly", usage))
        return row
    row.update(kind="bars", five=swlib.number(usage.get("five_hour_pct")),
               week=swlib.number(usage.get("seven_day_pct")),
               windows=windows(role, "bars", usage))
    return row


def _iso_epoch(value):
    """An agy reset time, '2026-12-21T00:27:22Z', as an epoch, or None."""
    try:
        return int(dt.datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
                   .replace(tzinfo=dt.timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


def antigravity_account(name, cfg, now=None):
    """An Antigravity account, by the same rules as its rows in
    `swlib.brief_card`: a named account, not a role, read by its own reader."""
    now = time.time() if now is None else now
    entry = (cfg.get("accounts") or {}).get(name) or {}
    row = {"role": "antigravity:%s" % name, "label": str(entry.get("label") or name)}
    usage = swlib.load_antigravity_usage(name)
    read_at = swlib.number(usage.get("read_at")) if usage else None
    if read_at is None or read_at > now + 60 or now - read_at >= swlib.ANTIGRAVITY_DEAD_SECONDS:
        row.update(kind="reason", reason="no current reading, refreshing")
        return row
    if usage.get("error"):
        row.update(kind="reason", reason="usage reading failed: %s" % str(usage["error"])[:80])
        return row
    main = swlib.antigravity_main_group(usage)
    found = swlib._antigravity_windows(main or {})
    out = []
    for key, name_, hours in (("5h", "5-hour", 5), ("weekly", "Week", 168)):
        bucket = found.get(key) or {}
        pct = swlib.number(bucket.get("used_pct"))
        if pct is not None and 0 <= pct <= 100:
            out.append({"name": name_, "pct": pct,
                        "resets_at": _iso_epoch(bucket.get("reset_time")), "hours": hours})
    reset = swlib.antigravity_reset((found.get("weekly") or {}).get("reset_time"))
    notes = [swlib.antigravity_group_note(g) for g in usage.get("groups") or [] if g is not main]
    row.update(kind="bars", age=int(max(0, now - read_at)), stale=False,
               plan=swlib._known(entry.get("plan")),
               five=next((w["pct"] for w in out if w["hours"] == 5), None),
               week=next((w["pct"] for w in out if w["hours"] == 168), None),
               windows=out,
               notes=[n for n in notes + (["resets %s" % reset] if reset else []) if n])
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", default=None)
    a = ap.parse_args()
    if not swlib.is_configured():
        print(json.dumps({"configured": False}))
        return 0
    cfg = swlib.load_config()
    five, week = swlib.thresholds(cfg)
    route = swlib.active_route(a.session, cfg)
    out = {
        "configured": True,
        "thresholds": {"five": five, "week": week},
        "now": int(time.time()),
        "accounts": [account(role, cfg) for role in swlib.enabled_roles(cfg) + swlib.named_readers(cfg)]
        + [antigravity_account(name, cfg) for name in swlib.antigravity_accounts(cfg)],
        "destinations": swlib.destinations(cfg),
        "route": {k: route.get(k) for k in ("worker", "label", "model", "effort", "mode")}
        if route else None,
    }
    print(json.dumps(out, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
