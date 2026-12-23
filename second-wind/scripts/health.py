#!/usr/bin/env python3
"""Is Second Wind itself healthy, and what should be done about it if not.

    health.py            what needs the user, what is only worth knowing, what is fine
    health.py --json     the same as data
    health.py --tidy     also remove our own surplus backups and stray temp files

Every reader fails quietly by design, so a fault could sit for weeks behind
"the last refresh failed". This reads what the readers and the timer left
behind and turns it into one line per fault with the thing to do about it:
which account to sign in to again and the command for it, which client to
update, when the tool itself is at fault.

Nothing here asks a vendor anything or reads a credential. It reads Second
Wind's own state files, and with the full report the timer's state. Exit 0 when
nothing needs the user, 1 when something does.
"""
import argparse
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib  # noqa: E402

FIX, NOTE = "fix", "note"
# A plain failure is only worth the user's time once it has lasted this long.
PERSISTENT_SECONDS = 2 * 3600


SCRIPTS = os.path.dirname(os.path.abspath(__file__))
# What a crashed Python reader leaves as the last line of its error.
CRASH = re.compile(r"(?i:traceback|no module named)|\b[A-Z][A-Za-z]*(?:Error|Exception)\b\s*:")


def script(name, runner="python3"):
    """A command the user can paste: the real path of one of our scripts, not
    a variable only the skill's own instructions define."""
    path = os.path.join(SCRIPTS, name)
    if path.startswith(swlib.HOME + os.sep):
        path = "$HOME" + path[len(swlib.HOME):]
    return '%s "%s"' % (runner, path)


def update_check_path():
    return os.path.join(swlib.sw_home(), "update-check.json")


def failure_streak(role, since):
    """(count, first epoch) of this role's logged failures after ``since``,
    which is when it last had a good reading. The log holds failures only, so
    everything after the last good reading is one unbroken run."""
    count, first = 0, None
    for stamp, _ in swlib.logged_failures(role):
        if stamp > since:
            count += 1
            first = stamp if first is None else min(first, stamp)
    return count, first


def day(epoch):
    return time.strftime("%-d %b", time.localtime(epoch)) if epoch else "an unknown date"


LOGIN_ARGV = {"claude": ["claude", "auth", "login"], "codex": ["codex", "login"],
              "grok": ["grok", "login"], "cursor": ["cursor-agent", "login"]}
LOGOUT_ARGV = {"claude": ["claude", "auth", "logout"], "codex": ["codex", "logout"],
               "grok": ["grok", "logout"], "cursor": ["cursor-agent", "logout"]}


def login_command(role, cfg):
    """How this role is signed in again: the client's own command, the
    variable that points it at this role's folder, and who it should be."""
    profile = cfg.get(role) or {}
    account = swlib._known(profile.get("account"))
    env = {}
    if role in swlib.CLAUDE_ROLES:
        client = "claude"
        # The primary is read through the reader profile when there is one,
        # so that is the profile whose sign-in the reader found gone.
        reader = cfg.get("reader") or {}
        through = reader.get("config_dir") if role == "primary" and reader.get("enabled") else None
        folder = swlib.expand(through or profile.get("config_dir") or "~/.claude")
        if os.path.realpath(folder) != os.path.realpath(os.path.join(swlib.HOME, ".claude")):
            env["CLAUDE_CONFIG_DIR"] = folder
    elif role in swlib.CODEX_ROLES:
        client = "codex"
        home = swlib.codex_home(role, cfg)
        if home:
            env["CODEX_HOME"] = swlib.expand(home)
    elif role in ("grok", "cursor"):
        client = role
    else:
        return None

    def shown(argv):
        return " ".join(["%s=%s" % (key, swlib.tilde(value)) for key, value in env.items()] + argv)

    return {"client": client, "argv": list(LOGIN_ARGV[client]), "env": env,
            "account": account if account and "@" in account else None,
            "by_hand": shown(LOGIN_ARGV[client]), "undo": shown(LOGOUT_ARGV[client])}


def login_fix(role, cfg):
    """What the person reads about a signed-out role. No command: the
    sign-in is a button, and whoever shows it runs the command."""
    step = login_command(role, cfg)
    if not step:
        return "Sign in to this account again."
    who = " as %s" % step["account"] if step["account"] else ""
    return ("Choose Sign in. It opens the sign-in page and checks the result; you approve it "
            "in the browser%s. The page signs in whichever account the browser already holds, "
            "so check the browser first." % who)


def login_buttons(role, cfg):
    """The button that goes with login_fix, and the command behind it."""
    if not login_command(role, cfg):
        return []
    return [{"label": "Sign in", "command": "%s %s" % (script("login.py"), role)}]


def said(message):
    """A status line without its leading kind, cut to a sentence or two."""
    text = re.sub(r"^(?:FAILED|LOGIN EXPIRED|NO CLI SIGN-IN|TRUST PROMPT|PARSER MISMATCH):\s*",
                  "", (message or "").strip())
    return swlib.scrub(text)[:220]


def classify_failure(message):
    """(level, code, what to do) for a reader that said FAILED, by its reason."""
    low = (message or "").lower()
    if "press any key to log in" in low or "sign in" in low or "log in" in low:
        return FIX, "login", None
    if "rate limit" in low:
        return NOTE, "rate-limited", ("The vendor is limiting how often usage can be read. "
                                      "It clears by itself; nothing to do.")
    if CRASH.search(message or ""):
        return FIX, "reader-crashed", ("This is a fault in Second Wind, not in your account. "
                                       "Update it with `" + script("update.py") + "`, and "
                                       "report it if it is still there afterwards.")
    if "not on path" in low:
        return FIX, "client-missing", "Install that client, or put it on PATH, then run setup again."
    if "working directory" in low:
        return FIX, "workdir-missing", "Rerun your setup command; `setup.py --show` prints it."
    if "could not load" in low or "could not get fresh" in low or "unreachable" in low \
            or "enotfound" in low or "offline" in low or "timed out" in low:
        return NOTE, "unreachable", "The vendor's server did not answer. It is retried every refresh."
    return NOTE, "failed", None


def role_findings(role, cfg, now):
    label = swlib.role_label(role, cfg)
    out = []
    drift = swlib.identity_drift(role, cfg, now=now)
    if drift:
        out.append({"level": FIX, "code": "sign-in-changed", "who": label,
                    "what": "%s." % (drift[0].upper() + drift[1:]),
                    "fix": "Choose Sign in again to go back to the configured account, or "
                           "Keep the new one to accept it. Until then jobs to it are refused.",
                    "buttons": [{"label": "Sign in again",
                                 "command": "%s %s --switch" % (script("login.py"), role)},
                                {"label": "Keep the new one",
                                 "command": "%s %s --keep" % (script("login.py"), role)}]})
    change = swlib.recent_plan_change(role, now=now)
    if change and not drift:
        out.append({"level": NOTE, "code": "plan-changed", "who": label,
                    "what": "%s on %s. Second Wind now expects %s." % (
                        (lambda words: words[0].upper() + words[1:])(swlib.plan_change_words(change)),
                        day(change["at"]), change["now"]),
                    "fix": "Nothing to do if you changed the plan. If you did not, the wrong "
                           "account is signed in: ask for %s to be signed in again." % label})
    if not swlib.reading_enabled(role, cfg):
        return out
    message = swlib.status(role)
    kind = swlib.status_kind(message=message)
    state = swlib.freshness(role, now=now, cfg=cfg)
    usage = swlib.load_usage(role)
    if kind in ("ok", "none") and state in ("fresh", "stale"):
        if swlib.spent(role, usage, now=now, cfg=cfg):
            note = swlib.spent_reset_note(role, usage)
            out.append({"level": NOTE, "code": "spent", "who": label,
                        "what": "Out of allowance%s." % (", %s" % note if note else ""),
                        "fix": "Jobs sent to it are refused until it resets. Choose another account."})
        return out
    last_good = swlib.number(usage.get("cached_at")) or 0
    count, first = failure_streak(role, last_good)
    lasting = " (%d failed readings since %s)" % (count, day(first)) if count > 1 else ""
    if kind == "login":
        out.append({"level": FIX, "code": "login", "who": label,
                    "what": "Signed out%s." % lasting, "fix": login_fix(role, cfg),
                    "buttons": login_buttons(role, cfg)})
    elif kind == "nologin":
        out.append({"level": FIX, "code": "login", "who": label,
                    "what": "No terminal sign-in for the profile its usage is read through.",
                    "fix": login_fix(role, cfg), "buttons": login_buttons(role, cfg)})
    elif kind == "trust":
        out.append({"level": FIX, "code": "trust", "who": label,
                    "what": "The client asked whether to trust the readers' folder, and a reader "
                            "never answers that%s." % lasting,
                    "fix": "Rerun your setup command, which trusts that folder in the client's "
                           "own settings; `setup.py --show` prints it."})
    elif kind == "parser":
        out.append({"level": FIX, "code": "parser", "who": label,
                    "what": "The client's usage panel changed and this version cannot read it%s." % lasting,
                    "fix": "Update Second Wind with `" + script("update.py") + "`."})
    elif kind == "rate-limited":
        out.append({"level": NOTE, "code": kind, "who": label,
                    "what": said(message),
                    "fix": "Wait for the next usage check. No sign-in is needed for this notice."})
    elif kind == "failed":
        level, code, fix = classify_failure(message)
        if code == "login":
            out.append({"level": FIX, "code": "login", "who": label,
                        "what": "Signed out%s." % lasting, "fix": login_fix(role, cfg),
                        "buttons": login_buttons(role, cfg)})
        else:
            # A passing fault becomes the user's business once it has lasted.
            if level == NOTE and first and now - first >= PERSISTENT_SECONDS and code == "failed":
                level = FIX
            out.append({"level": level, "code": code, "who": label,
                        "what": "Usage could not be read%s: %s" % (lasting, said(message) or "no reason given"),
                        "fix": fix or "If it continues, run `" + script("setup.py") + " --check` "
                                      "for the full picture."})
    elif state in ("dead", "none"):
        if role == "primary":
            out.append({"level": NOTE, "code": "no-reading", "who": label,
                        "what": "No current reading.",
                        "fix": "It is written while a Claude Code session is open on this account."})
        else:
            out.append({"level": NOTE, "code": "no-reading", "who": label,
                        "what": "No current reading, and no reader has reported why.",
                        "fix": "Run `" + script("usage-refresh.sh", "sh") + " --force`, then look again."})
    return out


def named_login(name, label):
    return {"level": FIX, "code": "login", "who": label, "account": name,
            "what": "Signed out.",
            "fix": "Choose Sign in and approve the account in your browser.",
            "buttons": [{"label": "Sign in",
                         "command": "%s login %s" % (script("second_wind.py"), name)}]}


def named_findings(cfg, now):
    """Named readers have separate caches. A missing manual read is normal."""
    out = []
    for name in swlib.named_readers(cfg):
        key, kind, label, readable = swlib.panel_profile(name, cfg)
        if not readable:
            continue
        message = swlib.status(key)
        state = swlib.status_kind(message=message)
        usage = swlib.load_usage(key)
        recent = swlib.freshness(key, now=now, cfg=cfg) in ("fresh", "stale")
        if state in ("login", "nologin") or (state == "failed" and classify_failure(message)[1] == "login"):
            out.append(named_login(name, label))
        elif ((recent and swlib.named_mismatch(name, cfg, usage)) or
              "identity mismatch" in message.lower()):
            out.append({"level": FIX, "code": "sign-in-changed", "who": label, "account": name,
                        "what": "The signed-in account differs from the saved identity.",
                        "fix": "Check this profile before sending work. Restore its original sign-in.",
                        "buttons": [{"label": "Sign in again",
                                     "command": "%s login %s" % (script("second_wind.py"), name)}]})
        elif state == "rate-limited":
            out.append({"level": NOTE, "code": state, "who": label, "account": name,
                        "what": "Claude temporarily limited usage checks.",
                        "fix": "Wait for the next usage check. No sign-in is needed for this notice."})
        elif state not in ("none", "ok"):
            level, code, _ = classify_failure(message)
            out.append({"level": FIX if state in ("trust", "parser") else level, "who": label,
                        "code": state if state != "failed" else code, "account": name,
                        "what": "The last usage check failed (%s)." % (state if state != "failed" else code),
                        "fix": "Verify the sign-in with status %s, then use usage %s --refresh." % (name, name)})
        elif recent and swlib.spent(key, usage, now=now, cfg=cfg):
            note = swlib.spent_reset_note(kind, usage)
            out.append({"level": NOTE, "code": "spent", "who": label, "account": name,
                        "what": "Out of allowance%s." % (", %s" % note if note else ""),
                        "fix": "Choose another account or wait for the allowance to reset."})
    return out


def antigravity_findings(cfg, now):
    out = []
    accounts = cfg.get("accounts") or {}
    for name in swlib.antigravity_accounts(cfg):
        label = str(accounts[name].get("label") or name)
        usage = swlib.load_antigravity_usage(name)
        error = usage.get("error")
        if not error:
            continue
        if "not signed in" in str(error).lower():
            out.append(named_login(name, label))
        else:
            out.append({"level": NOTE, "code": "failed", "who": label, "account": name,
                        "what": "Usage could not be read. " + swlib.scrub(str(error))[:200],
                        "fix": "Try usage %s --refresh after checking the connection." % name})
    return out


def model_findings(cfg, now):
    """A model the account no longer offers, a thinking level it does not
    take, or a newer model than the one in use. From the saved lists only:
    models.py reads them on the refresh, so this never runs a client."""
    import models
    return models.findings(cfg, now, fix=FIX, note=NOTE)


def bridge_findings(cfg, now):
    """Cached heartbeat only. Never echo arbitrary error text from a provider."""
    folder = os.path.join(swlib.sw_home(), "bridge")
    if not os.path.isfile(os.path.join(folder, "config.json")):
        return []
    try:
        with open(os.path.join(folder, "heartbeat.json")) as f:
            beat = json.load(f)
        with open(os.path.join(folder, "config.json")) as f:
            policy = json.load(f)
        state = beat.get("state")
        age = now - float(beat["at"])
        limit = float(policy.get("timeout", 1800) if state == "running" else policy.get("interval", 10))
    except FileNotFoundError:
        return []
    except (ValueError, AttributeError, TypeError, KeyError):
        return [{"level": FIX, "code": "bridge-state", "who": "Grok Bot bridge",
                 "what": "The bridge status is unreadable.", "fix": "Inspect bridge status before starting new work."}]
    if state == "route-paused":
        return [{"level": FIX, "code": "bridge-route", "who": "Grok Bot bridge",
                 "what": "Legacy polling paused after the saved conversation returned HTTP 404.",
                 "fix": "Use bridge local --check on this computer. Verify the saved route before restarting."}]
    if state == "error":
        if "404" in str(beat.get("error", "")):
            return [{"level": FIX, "code": "bridge-route", "who": "Grok Bot bridge",
                     "what": "The conversation route returned HTTP 404 even if sign-in works.",
                     "fix": "Check grokbot doctor. Use grokbot draft for a manual handoff. Do not resend pending jobs."}]
        return [{"level": FIX, "code": "bridge-error", "who": "Grok Bot bridge",
                 "what": "The last poll failed.", "fix": "Check bridge status and its delivery queue before retrying."}]
    if state in ("polling", "running") and age > max(300, limit + 120):
        return [{"level": NOTE, "code": "bridge-stale", "who": "Grok Bot bridge",
                 "what": "No recent heartbeat from the worker.",
                 "fix": "Inspect bridge status and any pending replies before restarting it."}]
    return []


def tool_findings(cfg, now, deep):
    """Faults in Second Wind's own wiring rather than in an account."""
    out = []
    runtime = swlib.runtime_dir()
    if os.path.isdir(runtime):
        missing = [name for name in swlib.RUNTIME_FILES
                   if not os.path.exists(os.path.join(runtime, name))]
        if missing:
            out.append({"level": FIX, "code": "mirror-incomplete", "who": "Second Wind",
                        "what": "The scheduled refresh is missing %s, so it cannot run."
                                % ", ".join(missing),
                        "fix": "Re-run the installer for the existing hosts to restore the reader files."})
    if "command launcher" in swlib.install_gaps():
        out.append({"level": FIX, "code": "launcher-missing", "who": "Second Wind",
                    "what": "The installed command launcher is missing.",
                    "fix": "Re-run the installer for the existing hosts or use `./wind update`."})
    try:
        with open(update_check_path()) as handle:
            check = json.load(handle)
        behind = int(check.get("behind") or 0)
    except Exception:
        behind = 0
    if behind > 0:
        out.append({"level": NOTE, "code": "update-available", "who": "Second Wind",
                    "what": "%d update%s available." % (behind, "" if behind == 1 else "s"),
                    "fix": "Run `" + script("update.py") + "`."})
    surplus = len(surplus_files(cfg))
    if surplus >= 20:
        out.append({"level": NOTE, "code": "tidy", "who": "Second Wind",
                    "what": "%d surplus backup and temporary files of its own are lying about." % surplus,
                    "fix": "Run `" + script("health.py") + " --tidy`."})
    if not deep:
        return out
    try:
        import setup as sw_setup
        if sys.platform == "darwin" and not sw_setup.in_temp_home() \
                and (cfg.get("refresh") or {}).get("launchd") \
                and any(swlib.reading_enabled(role, cfg) for role in swlib.enabled_roles(cfg)) \
                and sw_setup.launchd_loaded() is False:
            out.append({"level": FIX, "code": "timer-off", "who": "Second Wind",
                        "what": "The 15-minute usage refresh is not loaded, so readings only "
                                "update when a job runs.",
                        "fix": "Rerun your setup command; `setup.py --show` prints it."})
        installed = swlib.client_versions().get("codex")
        newer = swlib.newer_codex_clients(installed, cfg) if installed else []
        if newer:
            out.append({"level": NOTE, "code": "client-behind", "who": "Codex client",
                        "what": "%s is installed and %s has been seen on this machine. Newer "
                                "models are refused to an older client." % (installed, newer[0][0]),
                        "fix": "Run `%s`." % swlib.codex_update_command(newer[0][0])})
    except Exception:
        pass
    return out


def findings(cfg=None, now=None, deep=True):
    """Every fault, most pressing first. Never raises: the session brief calls it."""
    cfg = swlib.load_config() if cfg is None else cfg
    now = time.time() if now is None else now
    out = []
    if not cfg:
        return out
    for role in swlib.enabled_roles(cfg):
        try:
            out.extend(role_findings(role, cfg, now))
        except Exception:
            continue
    for part in (named_findings, antigravity_findings, bridge_findings, model_findings):
        try:
            out.extend(part(cfg, now))
        except Exception:
            pass
    try:
        out.extend(tool_findings(cfg, now, deep))
    except Exception:
        pass
    out.sort(key=lambda item: item["level"] != FIX)
    return out


def healthy_labels(cfg, found):
    troubled = {item["who"] for item in found}
    labels = [swlib.role_label(role, cfg) for role in swlib.enabled_roles(cfg)]
    labels += [str((cfg.get("accounts") or {}).get(name, {}).get("label") or name)
               for name in swlib.antigravity_accounts(cfg)]
    return [label for label in labels if label not in troubled]


def report(cfg=None, now=None, deep=True):
    cfg = swlib.load_config() if cfg is None else cfg
    if not cfg:
        return ["Second Wind is not set up yet. Ask your assistant to set up Second Wind."], []
    found = findings(cfg, now, deep)
    fixes = [item for item in found if item["level"] == FIX]
    notes = [item for item in found if item["level"] == NOTE]
    if not found and not swlib.enabled_roles(cfg):
        lines = ["No cached faults found. Use status to verify the configured sign-ins."]
    elif not found:
        lines = ["Cached readings look healthy. Use status to verify live sign-ins."]
    else:
        lines = ["Second Wind health: %s." % ", ".join(part for part in (
            "%d thing%s need%s you" % (len(fixes), "" if len(fixes) == 1 else "s",
                                       "s" if len(fixes) == 1 else "") if fixes else "",
            "%d note%s" % (len(notes), "" if len(notes) == 1 else "s") if notes else "") if part)]
    for title, items in (("NEEDS YOU", fixes), ("WORTH KNOWING", notes)):
        if not items:
            continue
        lines += ["", title]
        for item in items:
            lines.append("  %s: %s" % (item["who"], item["what"]))
            lines.append("    Fix: %s" % item["fix"])
    fine = healthy_labels(cfg, found)
    if fine:
        lines += ["", "FINE: %s" % ", ".join(fine)]
    return lines, found


def brief(cfg=None, now=None):
    """At most two fixes for the session brief: only what needs the user,
    and one short line more when others were left out.

    Shown at every session start until it is fixed, like the row above it
    that says the same thing in three words. A reminder held back for some
    hours was tried first: the next session to start was as likely to be an
    unattended one as the user's own, and it used the reminder up. A third
    fault dropped without a word was never seen: one account stayed signed
    out for seventeen days behind two others."""
    try:
        fixes = [item for item in findings(cfg, now, deep=False) if item["level"] == FIX]
        lines = ["Needs you: %s %s Fix: %s" % (item["who"], item["what"][0].lower() + item["what"][1:],
                                               item["fix"]) for item in fixes[:2]]
        if len(fixes) > 2:
            lines.append("Needs you: %d more. Ask for the Second Wind health check." % (len(fixes) - 2))
        return lines
    except Exception:
        return []


def buttons(cfg=None, now=None):
    """Every fix that is a button: who it is for, the question to ask, and
    each choice with the command it runs. For whoever shows the brief; the
    commands are never the person's to read or type."""
    try:
        return [{"who": item["who"],
                 "question": "%s: %s What would you like to do?" % (item["who"], item["what"]),
                 "buttons": item["buttons"]}
                for item in findings(cfg, now, deep=False)
                if item["level"] == FIX and item.get("buttons")]
    except Exception:
        return []


def surplus_files(cfg=None):
    """Our own leftovers: timestamped backups beyond the newest few, and temp
    files a killed process left in the state folder. Only names this tool
    writes, and never an original."""
    cfg = swlib.load_config() if cfg is None else cfg
    targets = []
    for role in swlib.CLAUDE_ROLES + ("reader",):
        folder = (cfg.get(role) or {}).get("config_dir")
        if not folder:
            continue
        folder = swlib.expand(folder)
        targets.append(os.path.join(folder, "settings.json"))
        default = os.path.realpath(folder) == os.path.realpath(os.path.join(swlib.HOME, ".claude"))
        targets.append(os.path.join(swlib.HOME, ".claude.json") if default
                       else os.path.join(folder, ".claude.json"))
    for role in swlib.CODEX_ROLES:
        if (cfg.get(role) or {}).get("enabled"):
            home = swlib.codex_home(role, cfg) or os.path.join(swlib.HOME, ".codex")
            targets.append(os.path.join(home, "config.toml"))
    stamp = re.compile(r"^\d{8}-\d{6}$")
    surplus = []
    for target in dict.fromkeys(targets):
        prefix = target + ".second-wind-backup-"
        copies = sorted(name for name in glob.glob(glob.escape(prefix) + "*")
                        if stamp.match(name[len(prefix):]))
        surplus += copies[:-swlib.BACKUPS_KEPT]
    cutoff = time.time() - 86400
    for pattern in ("*.tmp.[0-9]*", ".refresh-*.out", ".refresh-*.err", ".status-*.[0-9]*",
                    ".second-wind-*.tmp"):
        for path in glob.glob(os.path.join(swlib.sw_home(), pattern)):
            try:
                if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    surplus.append(path)
            except OSError:
                pass
    return surplus


def tidy(cfg=None):
    removed = 0
    for path in surplus_files(cfg):
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            pass
    return removed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="print the findings as JSON")
    ap.add_argument("--tidy", action="store_true",
                    help="remove surplus backups and stray temp files of our own first")
    ap.add_argument("--quick", action="store_true",
                    help="state files only: skip the timer and client-version checks")
    ap.add_argument("--models", action="store_true",
                    help="include each account's model and supported thinking levels")
    a = ap.parse_args(argv)
    import second_wind as sw
    removed = 0
    details = {}
    try:
        cfg = swlib.load_config()
        checked = sw.load_config()
        if not checked["accounts"]:
            raise sw.WindError("No enabled accounts. Run second-wind start.")
        for name in checked["accounts"]:
            sw.account(checked, name)
        for name in checked["aliases"]:
            sw.account(checked, name)
    except (sw.WindError, ValueError, OSError) as exc:
        found = [{"level": FIX, "code": "configuration", "who": "Second Wind",
                  "what": str(exc), "fix": "Run second-wind start. Check config.json before changing it."}]
        lines = ["Second Wind needs setup or configuration repair.", str(exc)]
    else:
        if a.tidy:
            removed = tidy(cfg)
        lines, found = report(cfg, deep=not a.quick)
        if a.models:
            import models
            details["models"] = models.summary_rows(cfg)
        if a.tidy:
            details["removed"] = removed
            lines.insert(0, "Removed %d surplus files. Originals and the newest %d backups of each "
                         "file were kept." % (removed, swlib.BACKUPS_KEPT))
    if a.json:
        print(json.dumps({"healthy": not any(item["level"] == FIX for item in found),
                          "findings": found, **details}, indent=2))
    else:
        print("\n".join(lines))
        if "models" in details:
            print("\nMODELS")
            print("\n".join("  " + line for line in models.print_report(cfg)))
    return 1 if any(item["level"] == FIX for item in found) else 0


if __name__ == "__main__":
    sys.exit(main())
