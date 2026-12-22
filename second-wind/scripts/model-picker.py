#!/usr/bin/env python3
"""Put the account readings into the primary profile's model picker.

An opted-in refresh adds a row for each route alongside Claude Code's
built-in options. Each route carries the destination's usage. The client
keeps its current model names, defaults and update notices.

Turning the setting off only stops the refresh rewriting the rows. Removing a key
that is already there is a separate act: `--off` here, or `setup.py --write
--model-picker off`, or `--uninstall`. Each of them removes only a key
second-wind marked as its own.

Nothing else in settings.json is touched: the file is read, one key is changed,
and it is written back through a temp file in the same directory. The first
edit takes a backup.

  model-picker.py [--off] [--print]
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib  # noqa: E402

LIMIT = 90
ROUTE_SUFFIX = " · picking this routes the next tasks there"
# The brief's own wording, cut to something that fits a picker row.
PHRASES = (("login expired", "login expired"),
           ("trust prompt", "trust prompt"),
           ("labels moved", "parser mismatch"),
           ("no usage reading", "no reading"),
           ("no current reading", "no reading"))


def short_phrase(rest):
    """A picker row has no space for a sentence."""
    head = rest.split(",")[0].strip()
    for needle, word in PHRASES:
        if needle in rest:
            return word
    return head[:20]


def figures(rest):
    """The percentages out of one brief line, or a short reason there are
    none."""
    windows = re.findall(r"\b(5h|7d|included|auto|api)\s+(\d+)%", rest)
    return " · ".join("%s %s%%" % pair for pair in windows) if windows \
        else short_phrase(rest)


def compact(lines):
    """Squeeze the session brief into one line, at most LIMIT characters.

    A brief line reads `Work Claude: 5h 2%, 7d 16% (3m ago)`. The picker
    has room for the account and its figures, nothing else, so this keeps the
    first word of the label and the percentages.
    """
    parts = []
    for line in lines:
        label, _, rest = line.partition(": ")
        words = label.split()
        name = words[0] if words else label
        name = name[:1].upper() + name[1:]
        parts.append(("%s %s" % (name, figures(rest))).strip())
    text = " | ".join(parts)
    if len(text) <= LIMIT:
        return text
    kept = []
    for part in parts:
        if len(" | ".join(kept + [part])) > LIMIT:
            break
        kept.append(part)
    return " | ".join(kept) if kept else text[:LIMIT - 1] + "…"


def describe(cfg=None):
    return compact(swlib.brief_lines(cfg))


def route_rows(cfg):
    """One row per enabled worker, then any extra ids from `picker.routes`.

    The extra ids are how a model and an effort get into the picker:
    `second-wind/codex/gpt-6.1-sol/high` is a row that routes and parameterises in
    one pick. A route naming a worker that is not connected is dropped rather
    than shown, since picking it could only ever be refused.
    """
    enabled = [role for role in swlib.enabled_roles(cfg) if role != "primary"]
    # Key by role, because two profiles may share the same label. Each
    # reading is needed once even with several routes per profile.
    readings = {role: figures(swlib.usage_summary(role, cfg=cfg))
                for role in enabled}
    ids = [swlib.route_id(role) for role in enabled]
    extra = (cfg.get("picker") or {}).get("routes")
    for entry in extra if isinstance(extra, list) else []:
        if isinstance(entry, str) and entry.strip() and entry.strip() not in ids:
            ids.append(entry.strip())
    rows = []
    for ident in ids:
        route = swlib.parse_route(ident, cfg)
        if not route or route["worker"] not in enabled:
            continue
        label = ", ".join([route["label"]] +
                          [part for part in (route["model"], route["effort"])
                           if part])
        # The figures are what gets cut when a row is too long, never the
        # sentence saying what picking it does.
        room = LIMIT - len(ROUTE_SUFFIX)
        rows.append({"model": ident, "label": "Route: " + label,
                     "description": readings[route["worker"]][:room]
                     + ROUTE_SUFFIX})
    return rows


def picker_block(cfg):
    return {
        "_second_wind": True,
        "replaceBuiltInOptions": False,
        "options": route_rows(cfg),
    }


def read_settings(path):
    """The settings file as a dict, or None when it is there but not JSON. A
    file we cannot parse is never overwritten."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path) as handle:
            data = json.load(handle)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def apply(cfg=None, on=None):
    """Write or remove our picker key. Returns a line saying what happened."""
    cfg = swlib.load_config() if cfg is None else cfg
    if not cfg:
        return "second-wind is not set up, so nothing was written."
    config_dir = (cfg.get("primary") or {}).get("config_dir")
    if not config_dir:
        return "no primary profile is configured, so nothing was written."
    path = os.path.join(swlib.expand(config_dir), "settings.json")
    if os.path.islink(path):
        return "%s is a symlink, so it was left alone." % swlib.tilde(path)
    data = read_settings(path)
    if data is None:
        return "%s is not valid JSON, so it was left alone." % swlib.tilde(path)
    if on is None:
        on = (cfg.get("refresh") or {}).get("model_picker") is True

    current = data.get("modelPicker")
    ours = isinstance(current, dict) and current.get("_second_wind") is True
    if "modelPicker" in data and not ours:
        return "the existing model picker belongs to someone else and was left alone."
    block = picker_block(cfg) if on else None
    remove = not block or not block["options"]
    if remove and not ours:
        return ("no connected routes, so the native model picker was left alone." if on
                else "the model picker is off and nothing of ours was there.")
    if not remove and current == block:
        return "the model picker already says this."
    # Claude Code and the user can also write this file between refreshes.
    if os.path.islink(path) or read_settings(path) != data:
        return "%s changed while it was being read, so it was left alone." % swlib.tilde(path)
    swlib.backup_once(path, stamped=remove)
    if remove:
        data.pop("modelPicker")
    else:
        data["modelPicker"] = block
    swlib.write_json_atomic(path, data, mode=0o600)
    if remove:
        return "removed the model picker from %s." % swlib.tilde(path)
    return "model picker: %d routing rows alongside built-in options." % len(block["options"])


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--off", action="store_true",
                    help="remove our key whatever the config says")
    ap.add_argument("--print", dest="show", action="store_true",
                    help="print the description and write nothing")
    a = ap.parse_args()
    if a.show:
        print(describe())
        return 0
    print(apply(on=False if a.off else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
