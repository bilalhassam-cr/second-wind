"""Offline start page, additive account setup and usage for both harnesses."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

import second_wind as sw
import swlib

CLIENTS = {"codex": "Codex", "claude": "Claude", "antigravity": "Antigravity",
           "grok": "Grok", "cursor": "Cursor"}
BINARY = {"cursor": "cursor-agent", "antigravity": "agy"}
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")


def command():
    path = sw.home_dir() / "bin" / "second-wind"
    if path.is_file() and path.resolve() == Path(sw.__file__).resolve():
        if path == Path.home() / ".second-wind/bin/second-wind":
            return "~/.second-wind/bin/second-wind"
        return shlex.quote(str(path))
    if (Path.cwd() / "wind").is_file() and Path.cwd().resolve() == Path(__file__).resolve().parents[2]:
        return "./wind"
    return "python3 " + shlex.quote(str(Path(sw.__file__).resolve()))


def installed(kind, profile):
    if kind == "antigravity":
        return bool(swlib.agy_path(profile))
    if kind in CLIENTS:
        return bool(shutil.which(BINARY.get(kind, kind)))
    return None


def init(args):
    """Connect an already signed-in profile. No hooks, trust settings or services."""
    kind = args.client
    name = args.name or kind
    sw.validate_name(name)
    client = CLIENTS[kind]
    if args.profile_dir and kind not in ("codex", "claude"):
        raise sw.WindError("--profile-dir applies to Codex or Claude")
    if (args.home or args.binary) and kind != "antigravity":
        raise sw.WindError("--home and --binary apply to Antigravity")
    if args.email and not EMAIL.fullmatch(args.email):
        raise sw.WindError("Supply the sign-in email for this account.")
    profile = {"kind": kind, "label": args.label or (client if name == kind else name)}
    if kind in ("codex", "claude"):
        profile["config_dir"] = (str(Path(args.profile_dir).expanduser().resolve()) if args.profile_dir
                                 else "~/.%s" % kind)
    if kind == "codex":
        profile["full_access"] = False
    if kind == "cursor":
        profile["auth"] = "interactive"
    if args.email:
        profile["expected_email"] = args.email
    for key in ("home", "binary"):
        value = getattr(args, key)
        if value:
            profile[key] = str(Path(value).expanduser().resolve())

    path = sw.config_path()
    previous = path.read_bytes() if path.exists() else None
    raw = json.loads(previous) if previous is not None else {
        "version": 4, "defaults": {"mode": "review"}, "accounts": {}, "aliases": {}}
    cfg = sw.normalise_config(raw)
    if name in cfg["aliases"]:
        raise sw.WindError(f"{name} is an alias. Choose a different --name.")
    if name in cfg["accounts"]:
        existing = sw.account(cfg, name)
        different = (existing.get("kind", "claude") != kind or
                     (args.email and args.email.casefold() != existing.get("expected_email", "").casefold()))
        for key, supplied in (("config_dir", args.profile_dir), ("home", args.home), ("binary", args.binary)):
            if supplied and Path(existing.get(key) or ".").expanduser().resolve() != Path(profile[key]).resolve():
                different = True
        if different:
            raise sw.WindError(f"{name} already identifies another profile. Choose a different --name.")
        print(f"{name} is already configured. Nothing changed.")
        print(f"  {command()} status {name}")
        return 0
    if name in raw or name in ("primary", "secondary", "codex2", "codex3"):
        raise sw.WindError(f"{name} is reserved in this configuration. Choose a different --name.")
    if args.dry_run:
        print(f"Would add {name} ({client}) after checking its sign-in. No client started or files written.")
        return 0
    # A live observation is the only source for a pin. Never read auth files.
    status = sw.claude_sign_in(profile) if kind == "claude" else sw.auth_status(profile)
    email = status.get("email") or ""
    reported = isinstance(email, str) and EMAIL.fullmatch(email)
    if args.email and (not reported or args.email.casefold() != email.casefold()):
        raise sw.WindError(f"{client} did not confirm the requested identity. Nothing saved.")
    if reported:
        profile["expected_email"] = email
        profile["require_identity"] = True
    elif kind in ("claude", "codex"):
        raise sw.WindError(f"{client} did not disclose its email. Update the client and check the sign-in.")
    raw.setdefault("accounts", {})[name] = profile
    sw.account(sw.normalise_config(raw), name)
    with sw.conversation_lock("configuration", "Account setup"):
        if (path.read_bytes() if path.exists() else None) != previous:
            raise sw.WindError("Configuration changed during sign-in. No changes saved. Run init again.")
        sw.write_config(raw)
    print(f"Connected {name} ({client}). " +
          ("Identity verified and pinned." if reported else "Signed in. The client did not report an email."))
    print("Preview a review in this folder without sending a prompt.")
    print(f"  {command()} run {name} --review --dry-run")
    return 0


def add_commands(commands, release):
    page = commands.add_parser("start", help="see local accounts, cached limits and next steps offline")
    page.add_argument("--json", action="store_true")
    page.set_defaults(handler=start, release=release)
    create = commands.add_parser("init", aliases=["add"], help="connect one existing sign-in without installing hooks")
    create.add_argument("client", choices=tuple(CLIENTS))
    create.add_argument("--name", help="short account name, defaults to the client")
    create.add_argument("--label", help="display name")
    create.add_argument("--email", help="confirm this exact email before saving")
    create.add_argument("--profile-dir", help="existing Codex or Claude profile directory")
    create.add_argument("--home", help="existing separate Antigravity home")
    create.add_argument("--binary", help="path to the Antigravity CLI")
    create.add_argument("--dry-run", action="store_true")
    create.set_defaults(handler=init)
    limits = commands.add_parser("usage", help="show available limits and refresh a selected account")
    limits.add_argument("account", nargs="?")
    limits.add_argument("--named", action="store_true",
                        help="only additional Claude, Codex, Grok and Cursor profiles")
    limits.add_argument("--refresh", action="store_true", help="read the selected accounts through their clients")
    limits.add_argument("--json", action="store_true")
    limits.set_defaults(handler=usage)


def usage_row(name, profile, cfg, now):
    """Only return current figures and known fields. Never include chat data."""
    import card_json
    kind = profile.get("kind", "claude")
    row = {"name": name, "kind": kind, "windows": [], "state": "unknown", "age_seconds": None}
    if kind in ("muse", "grokbot") or (kind == "cursor" and profile.get("auth") == "api_key"):
        row["state"] = "unavailable"
        return row
    if kind == "antigravity":
        data = swlib.load_antigravity_usage(name)
        stamp = swlib.number(data.get("read_at"))
        if data.get("error"):
            row["state"] = "failed"
            return row
        if not stamp or stamp > now + 60:
            return row
        age = max(0, int(now - stamp))
        row.update(age_seconds=age, state="expired" if age >= swlib.ANTIGRAVITY_DEAD_SECONDS else "current")
        if row["state"] == "current":
            for group in data.get("groups") or []:
                if not isinstance(group, dict):
                    continue
                for bucket in group.get("buckets") or []:
                    if not isinstance(bucket, dict) or bucket.get("window") not in ("5h", "weekly"):
                        continue
                    pct = swlib.number(bucket.get("used_pct"))
                    if pct is not None and 0 <= pct <= 100:
                        row["windows"].append({"name": "%s %s" % (group.get("name"), bucket["window"]),
                                               "pct": pct, "reset": swlib.antigravity_reset(bucket.get("reset_time"))})
        return row
    key = swlib.reading_key(name, cfg)
    data = swlib.load_usage(key)
    state = swlib.freshness(key, now=now, cfg=cfg)
    status = swlib.status_kind(key)
    if status not in ("ok", "none"):
        row["last_check"] = status
    if state not in ("fresh", "stale"):
        row["state"] = "expired" if state == "dead" else "unknown"
        return row
    pin, email = profile.get("expected_email"), data.get("account")
    if pin and email and str(email).casefold() != pin.casefold():
        row["state"] = "identity mismatch"
        return row
    role = "primary" if kind == "claude" else kind
    shape = "monthly" if swlib._is_monthly_only(role, data) else "normal"
    windows = card_json.windows(role, shape, data)
    for window in windows:
        if window.get("resets_at") and window["resets_at"] <= now:
            continue
        if 0 <= window["pct"] <= 100:
            row["windows"].append(window)
    if kind == "cursor":
        for pool in ("auto", "api"):
            pct = swlib.pool(data, pool + "_pct")
            if pct is not None and 0 <= pct <= 100:
                row["windows"].append({"name": pool, "pct": pct})
    row.update(age_seconds=max(0, int(swlib.cache_age(key, now=now) or 0)),
               state=state if row["windows"] else "unknown")
    return row


def usage_line(row, short=False):
    if not row["windows"]:
        return row["state"] if row["state"] != "unknown" else "no reading"
    parts = []
    for item in row["windows"][:2 if short else None]:
        when = item.get("reset") or ""
        if item.get("resets_at"):
            when = time.strftime("%d %b %H:%M", time.localtime(item["resets_at"]))
        parts.append("%s %g%%" % (item["name"], item["pct"]) +
                     (" (resets %s)" % when if when and not short else ""))
    return ", ".join(parts) + " used · " + swlib.short_age(row["age_seconds"]) + " ago"


def refresh_counters(name, profile, raw):
    import codex_client
    key = swlib.reading_key(name, raw)
    kind = profile.get("kind", "claude")
    here = Path(__file__).resolve().parent
    if kind in ("muse", "grokbot") or (kind == "cursor" and profile.get("auth") == "api_key"):
        return None
    if kind == "codex" and key != name:
        # No panel or second profile fallback for an arbitrary named account.
        try:
            with codex_client.connect(sw.binary("codex"), sw.clean_env(profile), str(Path.home())) as client:
                info = client.account()
                expected = profile.get("expected_email")
                if expected and expected.casefold() != (info.get("email") or "").casefold():
                    raise sw.WindError("Codex identity mismatch")
                data = codex_client.usage(info, client.limits(), client.user_agent)
            swlib.write_json_atomic(swlib.usage_path(key), dict(data, role=name, worker=kind, cached_at=int(time.time())))
            swlib.write_text_atomic(swlib.status_path(key), "OK\n")
        except (codex_client.Unavailable, codex_client.SignedOut, sw.WindError) as exc:
            swlib.write_text_atomic(swlib.status_path(key), "FAILED: %s\n" % exc)
            return str(exc)
        return None

    cwd = swlib.expand((raw.get("refresh") or {}).get("workdir") or str(sw.home_dir()))
    if kind == "antigravity":
        args = ["antigravity-usage.py", "--account", name]
    else:
        args = ["codex-status.py" if kind == "codex" else kind + "-usage.py",
                "--out", swlib.usage_path(key), "--status", swlib.status_path(key)]
        if kind == "claude":
            args += ["--role", name] if key == name else ["--config-dir", profile["config_dir"]]
        if kind == "codex":
            args += ["--role", name]
    result = subprocess.run([sys.executable, str(here / args[0]), *args[1:], "--cwd", cwd],
                            input="", env=swlib.client_env(), capture_output=True, text=True, timeout=135)
    if result.returncode:
        return "Reader failed. Check status for this account."
    if result.stdout.startswith("SKIPPED"):
        return "Offline. Kept the last reading."
    return None


def usage(args):
    from concurrent.futures import ThreadPoolExecutor
    raw = swlib.load_config()
    cfg = sw.load_config()
    if args.named and args.account:
        raise sw.WindError("Choose an account or --named.")
    names = (swlib.named_readers(raw) if args.named else [sw.account(cfg, args.account)["_role"]]
             if args.account else sorted(cfg["accounts"]))
    rows, errors = [], {}
    if args.refresh:
        def read(name):
            try:
                profile = sw.account(cfg, name)
                with sw.conversation_lock("counter-" + name, "Usage refresh"):
                    return refresh_counters(name, profile, raw)
            except (OSError, subprocess.SubprocessError, sw.WindError, ValueError) as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=4) as pool:
            errors = {n: err for n, err in zip(names, pool.map(read, names)) if err}
    now = time.time()
    for name in names:
        row = usage_row(name, sw.account(cfg, name), raw, now)
        rows.append(row)
        if not args.json:
            print(f"{name:<18}  {usage_line(row)}")
            if name in errors:
                print(f"  {errors[name]}")
            elif row.get("last_check"):
                print(f"  Last check failed ({row['last_check']}).")
    if args.json:
        print(json.dumps({"accounts": rows, "errors": errors}, indent=2))
    return 1 if errors else 0


def pending(profile, cfg):
    """Look at local state flags only. Never include a message in the dashboard."""
    kind = profile.get("kind")
    if kind == "muse":
        import muse
        states = [(muse.state_path(profile), sw.remote_action(cfg, profile, "check"))]
    elif kind == "grokbot":
        states = [(sw.grokbot_state(profile, bot), sw.remote_action(cfg, profile, "check") + " --bot " + shlex.quote(bot))
                  for bot in profile["bots"]]
    else:
        return []
    checks = []
    for path, action in states:
        if not path.exists():
            continue
        try:
            state = json.loads(path.read_text())
            if state.get("open") or state.get("unread"):
                checks.append(action)
        except (OSError, ValueError, AttributeError):
            checks.append(action)
    return checks


def overview(release):
    """A local inventory. No client processes, network calls or config changes."""
    import health
    import models
    page = {"version": release, "state": "new", "accounts": [], "issues": [],
            "available": [kind for kind in CLIENTS if installed(kind, {})],
            "legacy": (Path.home() / ".codex-wind/config.json").is_file(),
            "commands": []}
    now = time.time()
    if sw.config_path().exists():
        cfg = sw.load_config()
        raw = swlib.load_config()
        page["state"] = "configured" if cfg["accounts"] else "empty"
        page["default_mode"] = cfg.get("defaults", {}).get("mode") or "choose per run"
        model_rows = {row["name"]: row for row in models.summary_rows(raw)}
        for name in sorted(cfg["accounts"]):
            try:
                profile = sw.account(cfg, name)
            except sw.WindError as exc:
                page["issues"].append(f"{name} · {exc}")
                continue
            kind = profile.get("kind", "claude")
            entry = model_rows.get(name, {})
            row = {"name": name, "client": kind, "label": profile["label"],
                   "model": entry.get("model"), "effort": entry.get("effort"),
                   "aliases": sorted(a for a, target in cfg["aliases"].items() if target == name),
                   "usage": usage_row(name, profile, raw, now), "pending": pending(profile, cfg),
                   "installed": installed(kind, profile)}
            if row["installed"] is False:
                page["issues"].append(f"{name} · {BINARY.get(kind, kind)} not found")
            for check in row["pending"]:
                page["issues"].append(f"{name} · Check the previous delivery before sending again.")
                page["commands"].append(check)
            page["accounts"].append(row)
        for item in health.findings(raw, now, deep=False):
            if item["level"] == health.FIX:
                page["issues"].append(f"{item['who']} · {item['what']}")
                if item["code"] == "bridge-route" and not any(
                        row["client"] == "grokbot" for row in page["accounts"]):
                    page["commands"].append("bridge status")
        if page["issues"]:
            page["commands"].append("health --quick")
    if not page["accounts"] and page["state"] in ("new", "empty"):
        if page["legacy"]:
            page["commands"].append("migrate-codex-wind")
        if page["available"]:
            page["commands"].append("init " + page["available"][0])
        if sys.platform == "darwin":
            page["commands"].append("muse doctor")
    elif page["accounts"]:
        choices = [row for row in page["accounts"] if row["installed"] and not row["pending"]]
        choices.sort(key=lambda r: (r["usage"]["state"] == "identity mismatch" or
                                    any(w["pct"] >= 100 for w in r["usage"]["windows"]),
                                    list(CLIENTS).index(r["client"])))
        if choices:
            name = choices[0]["name"]
            page["commands"] += [f"status {name}", f"run {name} --review --dry-run"]
        for row in page["accounts"]:
            if row["client"] in ("muse", "grokbot") and not row["pending"]:
                page["commands"].append(sw.remote_action(cfg, sw.account(cfg, row["name"]), "doctor"))
    page["commands"] = list(dict.fromkeys(page["commands"]))
    return swlib.scrub(page)


def start(args):
    try:
        page = overview(args.release)
    except (ValueError, sw.WindError, OSError, AttributeError, TypeError) as exc:
        error = swlib.scrub(str(exc)) if isinstance(exc, sw.WindError) else "Check configuration and cached readings."
        if args.json:
            print(json.dumps({"version": args.release, "state": "invalid", "issues": [error]}))
        else:
            print(f"Second Wind {args.release} · cannot load setup\n  {error}\n  No files changed.")
        return 2
    if args.json:
        print(json.dumps(page, indent=2))
        return 0
    print(f"Second Wind {args.release} · local overview")
    if page["state"] in ("new", "empty"):
        print("\nConnect one existing sign-in. Review is the default for a new setup.")
        if page["available"]:
            print("Found " + ", ".join(CLIENTS[k] for k in page["available"]) + ".")
        else:
            print("Install and sign in to a supported CLI first, or check Muse on macOS.")
        if page["legacy"]:
            print("Found Codex Wind. Import its accounts and history once, or start with a new account.")
        print("No sign-ins, hooks or background jobs are installed by init.")
    else:
        count = len(page["accounts"])
        print(f"\n{count} account{'s' if count != 1 else ''} · default mode {page['default_mode']} · cached readings")
        if page["default_mode"] == "work":
            print("  Work can change files. Use --review explicitly for a second opinion.")
        for row in page["accounts"]:
            name, kind = row["name"], row["client"]
            detail = [kind] if kind != name else []
            if row["model"]:
                detail.append(row["model"] + (" / " + row["effort"] if row["effort"] else ""))
            if row["usage"]["state"] != "unavailable":
                detail.append(usage_line(row["usage"], short=True))
            if row["pending"]:
                detail.append("pending")
            if row["aliases"]:
                detail.append("aliases " + ", ".join(row["aliases"]))
            print(f"  {name:<18} " + " · ".join(detail or [row["label"]]))
        if page["issues"]:
            print("\nNeeds attention")
            for issue in page["issues"]:
                print("  " + issue)
    if page["commands"]:
        print("\nNext steps")
        for action in page["commands"]:
            print(f"  {command()} {action}")
    print("\nNo live sign-ins checked. Nothing sent.")
    return 0
