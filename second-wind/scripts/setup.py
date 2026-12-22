#!/usr/bin/env python3
"""Write the second-wind config and wire it into the Claude profiles.

Two steps on purpose. `--detect` reports what is on the machine; a human then
chooses which account is primary. A script cannot infer that choice: primary is
wherever the person actually works and keeps their history, and getting it
backwards silently sends their main work to the wrong subscription.

  setup.py --detect
  setup.py --write --primary ~/.claude --secondary ~/.claude-secondary
      --level reviewer|worker|relief [--reader ~/.claude-usage]
      [--primary-label TEXT] [--secondary-label TEXT]
      [--codex on|off] [--codex-dir DIR] [--codex2 on|off] [--codex2-dir DIR]
      [--codex3 on|off] [--codex3-dir DIR] [--codex-label L] [--codex2-label L] [--codex3-label L]
      [--codex-full-access on|off] [--grok on|off] [--cursor on|off]
      [--five-hour N] [--seven-day N] [--refresh-minutes N]
      [--model-picker on|off] [--usage-panel on|off] [--picker-routes id,id]
      [--picker-models worker=model/effort,...] [--no-launchd]
      [--timeout N] [--force]
  setup.py --accounts [--live]
  setup.py --card
  setup.py --check
  setup.py --repin [ROLE ...]
  setup.py --show
  setup.py --uninstall
  setup.py --usage-panel on|off      (on its own: switch the pop-up alone)
"""
import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import shlex
import glob
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib
import discover as sw_discover
from swlib import expand, tilde

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK_DIR = os.path.join(HERE, "hooks")
HOME = swlib.HOME

LAUNCHD_LABEL = "com.second-wind.refresh"
LAUNCHD_PLIST = os.path.join(HOME, "Library", "LaunchAgents", LAUNCHD_LABEL + ".plist")

# event -> (hook file, timeout seconds, status message, matcher)
# The matcher is what stops a hook firing on every unrelated event. StopFailure
# fires on any stop reason, and Notification on every notification Claude Code
# raises, so both are narrowed to the ones that mean the allowance ran out.
HOOK_FILES = {
    "SessionStart": ("session-start.py", 10, "Reading the usage cache", ""),
    "UserPromptSubmit": ("prompt-guard.py", 10, "Checking usage headroom", ""),
    "StopFailure": ("stop-failure.py", 10, "Checking for a rate limit",
                    "rate_limit"),
    "Notification": ("notification.py", 10, "Checking a usage notification",
                     "quota_auto_resume_fired|quota_auto_resume_stale|"
                     "quota_auto_resume_disabled"),
    "PostModelSwitch": ("model-switch.py", 10, "Refreshing the usage reading", ""),
    # No matcher: our routing ids have no canonical model name, and Claude Code
    # runs every PreModelSwitch hook when it cannot canonicalise a target
    # anyway. The hook checks to_model itself.
    "PreModelSwitch": ("model-route.py", 10, "Checking the routing target", ""),
}

# PreModelSwitch is at every level, including reviewer: routing a task to
# another account is the one thing every level can do, so the picker rows that
# start it belong everywhere.
LEVELS = {
    "reviewer": {"mode": "review", "failover": False,
                 "events": ("SessionStart", "PreModelSwitch")},
    "worker": {"mode": "work", "failover": False,
               "events": ("SessionStart", "StopFailure", "Notification",
                          "PostModelSwitch", "PreModelSwitch")},
    "relief": {"mode": "work", "failover": True,
               "events": ("SessionStart", "StopFailure", "Notification",
                          "PostModelSwitch", "PreModelSwitch",
                          "UserPromptSubmit")},
}

# Names that have ever belonged to second-wind. Any settings entry pointing at
# one of these is ours to remove, wherever an older version installed it.
LEGACY_BASENAMES = {"usage-guard.sh", "statusline.sh", "session-brief.sh",
                    "usage-refresh-hook.sh"}
HOOK_BASENAMES = {entry[0] for entry in HOOK_FILES.values()}


def sw_home():
    return swlib.sw_home()


def config_file():
    return swlib.config_path()


def workdir_path():
    return os.path.join(sw_home(), "workdir")


def in_temp_home():
    """A test run points SW_HOME at a temporary directory. Do not touch the
    real launchd domain in that case."""
    real = os.path.realpath(sw_home())
    roots = ["/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/",
             os.path.realpath(tempfile.gettempdir()).rstrip("/") + "/"]
    return any(real.startswith(root) for root in roots)


def settings_path(config_dir):
    return os.path.join(expand(config_dir), "settings.json")


def claude_metadata_path(config_dir):
    """The default profile keeps its project list in ~/.claude.json; any other
    profile keeps its own copy inside the config directory."""
    d = expand(config_dir)
    if os.path.realpath(d) == os.path.realpath(os.path.join(HOME, ".claude")):
        return os.path.join(HOME, ".claude.json")
    return os.path.join(d, ".claude.json")


def discover():
    out = subprocess.run([sys.executable, os.path.join(HERE, "discover.py")],
                         capture_output=True, text=True).stdout
    try:
        return json.loads(out or "{}")
    except ValueError:
        return {}


# ---------------------------------------------------------------- settings


def hook_path(event):
    return os.path.join(HOOK_DIR, HOOK_FILES[event][0])


def statusline_path():
    return os.path.join(HERE, "statusline.sh")


def hook_command(event):
    """The path as Claude Code's shell will read it. Quoted only when it has
    to be, so an ordinary install writes exactly what it always wrote; a
    skills folder with a space in its name used to break every hook."""
    return shlex.quote(hook_path(event))


def statusline_command():
    return shlex.quote(statusline_path())


def _tokens(command):
    """A settings command as its words, quotes removed."""
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def same_command(actual, expected):
    """The installer may be reached through a symlink to the checkout."""
    if not isinstance(actual, str) or not actual.strip():
        return False
    mine, theirs = _tokens(actual), _tokens(expected)
    return bool(mine and theirs and
                os.path.realpath(mine[0]) == os.path.realpath(theirs[0]))


def statusline_is_ours(entry):
    """Whether a statusLine entry is second-wind's, at this install's path or
    an earlier one. An earlier one matters twice: saved as "the status line we
    replaced" it would be restored on uninstall as a dead path, and compared
    by spelling it would never be removed at all."""
    command = entry.get("command") if isinstance(entry, dict) else None
    if not isinstance(command, str) or not command.strip():
        return False
    if same_command(command, statusline_command()):
        return True
    return any(os.path.basename(token) == "statusline.sh" and _file_is_ours(token)
               for token in _tokens(command))


def _file_is_ours(path):
    """Whether the script at this path is second-wind's own, by what it says.
    A missing file counts: nothing is lost by removing an entry that cannot
    run."""
    path = expand(path)
    # A bare name is found through PATH, not here: it is somebody's working
    # script, and "no such file in this folder" says nothing about it.
    if not os.path.isabs(path):
        return False
    if not os.path.isfile(path):
        return True
    try:
        with open(path, "rb") as handle:
            head = handle.read(65536)
    except OSError:
        return False
    return any(mark in head for mark in (b"second-wind", b"swlib", b"SW_HOME"))


def is_ours(command):
    """True for a command second-wind installed, in this version or an older
    one. Matched on the exact paths this install writes, and on our own hook
    basenames and the basenames older versions used when the file itself is
    ours or is gone. Never on a substring: a rule that removed any .py or .sh
    living under a path containing "second-wind" also removed somebody's own
    second-wind-notes.sh, and uninstall is not the place to guess."""
    if not isinstance(command, str) or not command.strip():
        return False
    ours = {statusline_path()}
    ours.update(hook_path(event) for event in HOOK_FILES)
    # scan every token, because an entry may name an interpreter first
    for token in _tokens(command):
        if token in ours:
            return True
        base = os.path.basename(token)
        parent = os.path.basename(os.path.dirname(token))
        # One of our names, in this version or an older one. The name alone
        # is not enough: notification.py and statusline.sh are what most
        # people call their own. So the file has to be ours by content, or be
        # gone, in which case the entry is broken whoever wrote it.
        if (base in LEGACY_BASENAMES or
                (parent == "hooks" and base in HOOK_BASENAMES)) and _file_is_ours(token):
            return True
    return False


def strip_ours(hooks):
    """Remove our entries from a settings hooks block, in place."""
    for event in list(hooks.keys()):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            if not isinstance(group, dict):
                kept.append(group)
                continue
            inner = [h for h in (group.get("hooks") or [])
                     if not (isinstance(h, dict) and is_ours(h.get("command", "")))]
            if inner:
                copy = dict(group)
                copy["hooks"] = inner
                kept.append(copy)
            elif not group.get("hooks"):
                kept.append(group)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event)


def read_settings(config_dir):
    path = settings_path(config_dir)
    if not os.path.exists(path):
        return {}, path
    try:
        with open(path) as handle:
            data = json.load(handle)
        return (data if isinstance(data, dict) else {}), path
    except Exception as exc:
        print("  ! %s is not valid JSON (%s). Leaving it alone."
              % (tilde(path), exc), file=sys.stderr)
        return None, path


def replaced_store():
    return os.path.join(sw_home(), "replaced-statusline.json")


PLUGIN_DIRS = "CLAUDE_CODE_PLUGIN_DIRS"


def usage_panel_dir():
    """The usage pop-up, a Claude Code mod that ships inside the skill folder."""
    return os.path.join(os.path.dirname(HERE), "usage-panel")


def _is_usage_panel(entry):
    """True for our own entry in the plugin folder list, including one left
    behind by a skill folder that has since moved."""
    path = expand(entry)
    if os.path.realpath(path) == os.path.realpath(usage_panel_dir()):
        return True
    return path.rstrip("/").endswith(os.sep + os.path.join("second-wind", "usage-panel"))


def set_usage_panel(data, on):
    """Add or remove our folder in the settings `env` plugin folder list.

    The list is shared: other mods may be named in it, so only our own entry is
    ever added or taken out, and the key goes only when nothing else is left.
    """
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    current = env.get(PLUGIN_DIRS)
    parts = [part for part in (current if isinstance(current, str) else "").split(os.pathsep)
             if part.strip() and not _is_usage_panel(part)]
    if on:
        parts.append(tilde(usage_panel_dir()))
    if parts:
        env[PLUGIN_DIRS] = os.pathsep.join(parts)
    else:
        env.pop(PLUGIN_DIRS, None)
    if env:
        data["env"] = env
    else:
        data.pop("env", None)


def usage_panel_installed(data):
    env = data.get("env") if isinstance(data.get("env"), dict) else {}
    current = env.get(PLUGIN_DIRS)
    return isinstance(current, str) and any(
        _is_usage_panel(part) for part in current.split(os.pathsep) if part.strip())


def merge_settings(config_dir, events=(), statusline=False, model_picker=None,
                   usage_panel=None):
    """Install or remove our own keys, leaving every other setting alone.

    We never rewrite a settings file wholesale: it is the user's, and it usually
    holds hooks and plugins we know nothing about. Passing no events and no
    status line is the uninstall path.
    """
    data, path = read_settings(config_dir)
    if data is None:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _, stamped = swlib.backup_once(path)

    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    strip_ours(hooks)
    for event in events:
        _, timeout, message, matcher = HOOK_FILES[event]
        entry = {"hooks": [{"type": "command", "command": hook_command(event),
                            "timeout": timeout, "statusMessage": message}]}
        if matcher:
            entry["matcher"] = matcher
        hooks.setdefault(event, []).append(entry)
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)

    sl = {"type": "command", "command": statusline_command(), "padding": 0}
    if statusline:
        existing = data.get("statusLine")
        if existing and existing != sl and not statusline_is_ours(existing):
            store = {}
            if os.path.exists(replaced_store()):
                try:
                    with open(replaced_store()) as handle:
                        store = json.load(handle)
                except Exception:
                    store = {}
            store[tilde(expand(config_dir))] = existing
            swlib.write_json_atomic(replaced_store(), store)
            print("  note: replaced an existing status line in %s. "
                  "Uninstall restores it." % tilde(path))
        data["statusLine"] = sl
    elif statusline_is_ours(data.get("statusLine")):
        restored = None
        if os.path.exists(replaced_store()):
            try:
                with open(replaced_store()) as handle:
                    store = json.load(handle)
                restored = store.get(tilde(expand(config_dir))) or store.get(config_dir)
            except Exception:
                restored = None
        if restored:
            data["statusLine"] = restored
            print("  restored the previous status line in %s" % tilde(path))
        else:
            data.pop("statusLine", None)

    # We never create the modelPicker key. model-picker.py owns it and writes it
    # with our marker on the first refresh, so setup writing a placeholder would
    # only put an empty object in the user's settings for no gain.
    if model_picker is False:
        picker = data.get("modelPicker")
        if isinstance(picker, dict) and picker.get("_second_wind") is True:
            data.pop("modelPicker", None)

    # None leaves the pop-up as it is; True or False is a decision to apply.
    if usage_panel is not None:
        set_usage_panel(data, usage_panel)

    swlib.write_json_atomic(path, data, mode=0o600)
    return stamped or True


# ---------------------------------------------------------------- trust


def trust_claude(config_dir, folder):
    """Mark our own working directory trusted for a Claude profile.

    This is a setting the user asked for at setup, on a directory second-wind
    creates and owns. No reader ever answers a trust dialog: the dialog is what
    this prevents, and a reader that meets one stops and reports.
    """
    path = claude_metadata_path(config_dir)
    data = {}
    if os.path.exists(path):
        try:
            with open(path) as handle:
                data = json.load(handle)
        except Exception as exc:
            return "could not read %s (%s)" % (tilde(path), exc)
        if not isinstance(data, dict):
            return "%s is not a JSON object" % tilde(path)
    projects = data.get("projects")
    if not isinstance(projects, dict):
        projects = {}
    entry = projects.get(folder)
    if not isinstance(entry, dict):
        entry = {}
    if entry.get("hasTrustDialogAccepted") is True:
        return "already trusted"
    entry["hasTrustDialogAccepted"] = True
    projects[folder] = entry
    data["projects"] = projects
    if os.path.exists(path):
        swlib.backup_once(path)
    swlib.write_json_atomic(path, data, mode=0o600)
    return "trusted"


def codex_config_path(home=None):
    return os.path.join(home or os.path.join(HOME, ".codex"), "config.toml")


def trust_codex(folder, home=None):
    """Append a trust entry to the Codex config, if it is not there already.

    Codex 0.152 shows a trust modal on launch in an unknown directory, which
    stops the reader before it can ask for /status. `home` is the CODEX_HOME of
    a role with its own directory; each home has its own config and so its own
    trust list.
    """
    path = codex_config_path(home)
    text = ""
    if os.path.exists(path):
        try:
            with open(path) as handle:
                text = handle.read()
        except Exception as exc:
            return "could not read %s (%s)" % (tilde(path), exc)
    header = '[projects."%s"]' % folder
    if header in text:
        return "already trusted"
    if os.path.exists(path):
        swlib.backup_once(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    block = "\n%s\ntrust_level = \"trusted\"\n" % header
    new = (text.rstrip("\n") + "\n" + block) if text.strip() else block.lstrip("\n")
    handle, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                                   prefix=".second-wind-", suffix=".tmp")
    with os.fdopen(handle, "w") as out:
        out.write(new)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return "trusted"


def claude_trusted(config_dir, folder):
    """Whether this Claude profile's project list still trusts our workdir.

    Worth checking rather than assuming: a Claude Code session that was already
    running when setup wrote the file keeps its own copy of the project list and
    can write it back on exit, which quietly drops our entry.
    """
    path = claude_metadata_path(config_dir)
    try:
        with open(path) as handle:
            data = json.load(handle)
    except Exception:
        return False
    entry = (data.get("projects") or {}).get(folder)
    return isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True


def codex_trusted(folder, home=None):
    path = codex_config_path(home)
    try:
        with open(path) as handle:
            return ('[projects."%s"]' % folder) in handle.read()
    except Exception:
        return False


# ---------------------------------------------------------------- launchd


def runtime_refresh_script():
    """What the scheduled agent runs. Never the skill folder: a LaunchAgent has
    no permission for ~/Documents, ~/Desktop or ~/Downloads, and a skill
    installed in one of those fails with "Operation not permitted" on every
    scheduled run. swlib.sync_runtime keeps this copy current."""
    return os.path.join(swlib.runtime_dir(), "usage-refresh.sh")


def launchd_plist(interval_seconds):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
           "HOME": HOME}
    if os.environ.get("SW_HOME"):
        env["SW_HOME"] = os.environ["SW_HOME"]
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": ["/bin/sh", runtime_refresh_script(),
                             "--if-claude-running"],
        "StartInterval": int(interval_seconds),
        "RunAtLoad": False,
        "EnvironmentVariables": env,
        "StandardErrorPath": os.path.join(sw_home(), "log", "launchd.err"),
    }


def launchd_install(interval_seconds):
    """Write the agent and load it. Returns a line to print."""
    if sys.platform != "darwin":
        minutes = max(1, int(interval_seconds) // 60)
        return ("no launchd on this platform. Add this cron line instead:\n"
                "  */%d * * * * /bin/sh %s --if-claude-running"
                % (minutes, runtime_refresh_script()))
    os.makedirs(os.path.dirname(LAUNCHD_PLIST), exist_ok=True)
    os.makedirs(os.path.join(sw_home(), "log"), exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=os.path.dirname(LAUNCHD_PLIST),
                                   prefix=".second-wind-", suffix=".plist")
    with os.fdopen(handle, "wb") as out:
        plistlib.dump(launchd_plist(interval_seconds), out)
    os.chmod(tmp, 0o644)
    os.replace(tmp, LAUNCHD_PLIST)
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (uid, LAUNCHD_LABEL)],
                   capture_output=True, text=True)
    done = subprocess.run(["launchctl", "bootstrap", "gui/%d" % uid, LAUNCHD_PLIST],
                          capture_output=True, text=True)
    if done.returncode == 0:
        return "installed and loaded (every %d minutes)" % (int(interval_seconds) // 60)
    fallback = subprocess.run(["launchctl", "load", "-w", LAUNCHD_PLIST],
                              capture_output=True, text=True)
    if fallback.returncode == 0:
        return "installed and loaded through launchctl load"
    detail = (done.stderr or done.stdout or "").strip().splitlines()
    return ("written to %s but not loaded: %s. Load it with: launchctl bootstrap "
            "gui/$(id -u) %s" % (tilde(LAUNCHD_PLIST),
                                 detail[0] if detail else "unknown error",
                                 tilde(LAUNCHD_PLIST)))


def launchd_loaded():
    if sys.platform != "darwin":
        return None
    uid = os.getuid()
    done = subprocess.run(["launchctl", "print", "gui/%d/%s" % (uid, LAUNCHD_LABEL)],
                          capture_output=True, text=True)
    if done.returncode == 0:
        return True
    done = subprocess.run(["launchctl", "list", LAUNCHD_LABEL],
                          capture_output=True, text=True)
    return done.returncode == 0


def launchd_print():
    """The loaded job as launchctl describes it, or an empty string. Read only:
    this is the one way to see what the running job actually runs, as opposed to
    what the plist on disk says."""
    if sys.platform != "darwin":
        return ""
    done = subprocess.run(
        ["launchctl", "print", "gui/%d/%s" % (os.getuid(), LAUNCHD_LABEL)],
        capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else ""


def launchd_arguments(text):
    """The loaded job's argument vector, from `launchctl print` output, or None
    when the output does not carry one.

    launchctl prints the vector as `arguments = { ... }`, one argument a line,
    and only a `program = ...` line when there is no vector. None means the
    output could not be read, which is reported as such rather than guessed at:
    a wrong "stale path" would send somebody rerunning setup for no reason.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        head = line.strip()
        if head.startswith("arguments") and head.endswith("{"):
            args = []
            for rest in lines[index + 1:]:
                if rest.strip() == "}":
                    return args or None
                if rest.strip():
                    args.append(rest.strip())
            return None
    for line in lines:
        head = line.strip()
        if head.startswith("program ") and "=" in head:
            value = head.split("=", 1)[1].strip()
            return [value] if value else None
    return None


def launchd_command_state(text, expected):
    """Whether the loaded job runs the mirror copy setup expects.

    The plist can be right while the loaded job is an older one still running a
    path that has since moved, and nothing else in --check can tell those apart.
    """
    args = launchd_arguments(text)
    if not args:
        return "loaded, arguments not readable", None
    if expected and expected in args:
        return "loaded, runs the mirror", True
    return "loaded, runs a stale path: rerun --write", False


def launchd_remove():
    if sys.platform != "darwin":
        return "nothing to remove"
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (uid, LAUNCHD_LABEL)],
                   capture_output=True, text=True)
    subprocess.run(["launchctl", "unload", LAUNCHD_PLIST], capture_output=True, text=True)
    if os.path.exists(LAUNCHD_PLIST):
        os.unlink(LAUNCHD_PLIST)
        return "unloaded and deleted %s" % tilde(LAUNCHD_PLIST)
    return "no launchd agent was installed"


BRIDGE_LABEL = "com.second-wind.bot-bridge"


def bridge_remove():
    """Stop the Grok Bot bridge for good: unload its agent, delete its plist,
    its stored key and its script copies. The job history stays with the
    logs. Uninstall used to leave all of it running."""
    folder = os.path.join(sw_home(), "bridge")
    plist = os.path.join(HOME, "Library", "LaunchAgents", BRIDGE_LABEL + ".plist")
    if not os.path.exists(plist) and not os.path.isdir(folder):
        return "no bot bridge was installed"
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), BRIDGE_LABEL)],
                       capture_output=True, text=True)
    removed = []
    if os.path.exists(plist):
        os.unlink(plist)
        removed.append("its launchd agent")
    key = os.path.join(folder, "service-key")
    if os.path.exists(key):
        os.unlink(key)
        removed.append("its stored key")
    copies = glob.glob(os.path.join(folder, "runtime-*"))
    for copy in copies:
        shutil.rmtree(copy, ignore_errors=True)
    if copies:
        removed.append("%d script copies" % len(copies))
    return "bot bridge stopped; removed %s" % (", ".join(removed) or "nothing else")


# ---------------------------------------------------------------- detect


def detection():
    found = discover()
    if swlib.is_configured():
        found["config"] = swlib.load_config() or {
            "error": "could not read %s" % tilde(config_file())}
    else:
        found["config"] = None
    return found


def cmd_detect():
    print(json.dumps(detection(), indent=2))


def cmd_show():
    if not swlib.is_configured():
        sys.exit("second-wind: not set up yet. Run setup.py --detect first.")
    print(json.dumps(swlib.load_config(), indent=2))


# ---------------------------------------------------------------- write

PICKER_WORKERS = swlib.WORKER_ROLES


def codex_block(previous, role, on, home, default, info, full_access, now=None,
                label=None):
    """A Codex role's config block.

    The label survives a rerun. The account and the plan are pinned from the
    most current source: the live probe, then a reading young enough for the
    brief to show, then whatever the previous config held. Newest first is the
    point. Pinned the other way round, the value already in the config always
    won, and the drift check could never be cleared by the rerun of --write
    that every message told the user to do.
    """
    prev = previous.get(role) if isinstance(previous.get(role), dict) else {}
    last = swlib.load_usage(role) \
        if swlib.freshness(role, now=now) in ("fresh", "stale") else {}

    def pin(field, probed=None):
        for candidate in (probed, last.get(field), prev.get(field)):
            text = str(candidate or "").strip()
            if text and text.lower() != "unknown":
                return text
        return "unknown"

    return {
        "kind": "codex",
        "label": (label or prev.get("label")
                  or {"codex": "Codex", "codex2": "Codex 2"}.get(role, "Codex 3")),
        "enabled": on,
        "config_dir": tilde(home) if home else "",
        "is_default_dir": default,
        "account": pin("account", (info or {}).get("account")) if on else "",
        "plan": pin("plan") if on else "",
        "full_access": full_access is True,
    }


def picker_models_text(models):
    """A `picker.models` block back as the command line spells it, so a rerun
    can compare what was passed with what is already there."""
    if not isinstance(models, dict):
        return None
    parts = []
    for worker in PICKER_WORKERS:
        entries = models.get(worker)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, str) and entry.strip():
                parts.append("%s=%s" % (worker, entry.strip()))
    return ",".join(parts) if parts else None


def picker_models_block(text):
    """`worker=model/effort,...` as the config block, or an error string.

    Repeating a worker adds a row to its menu, in the order given. `default`
    is a row too: it means send no model and no effort and let the client
    choose.
    """
    models = {}
    for entry in [part.strip() for part in (text or "").split(",") if part.strip()]:
        if "=" not in entry:
            return None, ("--picker-models takes worker=model/effort. %s is not "
                          "one." % entry)
        worker, row = [half.strip() for half in entry.split("=", 1)]
        worker = swlib.ROUTE_WORKERS.get(worker.lower())
        if worker not in PICKER_WORKERS:
            return None, ("--picker-models names personal, codex, codex2, grok "
                          "or cursor. %s is not one." % entry)
        if not swlib.parse_model_entry(row):
            return None, ("--picker-models takes model/effort or default. %s is "
                          "not one." % row)
        rows = models.setdefault(worker, [])
        if row not in rows:
            rows.append(row)
    return models, ""


def cmd_write(a):
    if not swlib.has_jq():
        sys.exit("second-wind: jq is not on PATH. The status line and the refresh "
                 "script both need it. Install jq, then run --write again.")
    import second_wind as runner
    snapshot = runner.config_path().read_bytes() if runner.config_path().exists() else None
    previous = swlib.load_config()
    if os.path.exists(config_file()):
        # The silent fallback used inside hooks must never overwrite a
        # damaged file, or a newer schema this wizard cannot understand.
        try:
            check = previous.get("version")
            runner.normalise_config(dict(previous, version=4) if check in (2, 3) else previous)
        except runner.WindError as exc:
            sys.exit("second-wind: cannot update the existing config: %s. File left intact." % exc)
    found = discover()
    by_dir = {p["config_dir"]: p for p in found.get("claude_profiles", [])}

    def look(d):
        if not d:
            return {}
        return by_dir.get(tilde(expand(d))) or by_dir.get(d) or {}

    # A second --write used to reset every tuning value to its argparse default,
    # so re-running the command to change one profile quietly moved the timeout
    # and both thresholds back. Anything not passed on the command line now
    # carries over from the config that is already there.
    settings_changed = []
    changed_names = []   # the same changes, names only, for the field notes

    def carry(attr, previous_value, constant, label):
        chosen = getattr(a, attr)
        if chosen is None:
            chosen = previous_value if previous_value is not None else constant
        setattr(a, attr, chosen)
        if previous_value is not None and chosen != previous_value:
            settings_changed.append("%s %s to %s" % (label, previous_value, chosen))
            changed_names.append(label)

    for attr in ("primary_label", "secondary_label"):
        given = getattr(a, attr)
        if isinstance(given, str):
            setattr(a, attr, given.strip() or None)
    carry("primary_label", (previous.get("primary") or {}).get("label"),
          "primary", "primary label")
    carry("secondary_label", (previous.get("secondary") or {}).get("label"),
          "secondary", "secondary label")
    prev_thresholds = previous.get("thresholds") if isinstance(
        previous.get("thresholds"), dict) else {}
    prev_refresh = previous.get("refresh") if isinstance(
        previous.get("refresh"), dict) else {}
    prev_picker = prev_refresh.get("model_picker")
    carry("five_hour", prev_thresholds.get("five_hour_pct"), 90, "five-hour threshold")
    carry("seven_day", prev_thresholds.get("seven_day_pct"), 80, "seven-day threshold")
    carry("refresh_minutes", prev_refresh.get("interval_minutes"), 15,
          "refresh interval")
    carry("timeout", previous.get("timeout_seconds"), 600, "timeout")
    carry("model_picker",
          ("on" if prev_picker else "off") if isinstance(prev_picker, bool) else None,
          "off", "model picker")
    prev_panel = prev_refresh.get("usage_panel")
    carry("usage_panel",
          ("on" if prev_panel else "off") if isinstance(prev_panel, bool) else None,
          "on", "usage pop-up")
    # Normalised before the comparison, so `a, b` and `a,b` are not reported as
    # a change on every rerun.
    if a.picker_routes is not None:
        a.picker_routes = ",".join(entry.strip()
                                   for entry in a.picker_routes.split(",")
                                   if entry.strip())
    prev_routes = (previous.get("picker") or {}).get("routes")
    carry("picker_routes",
          ",".join(prev_routes) if isinstance(prev_routes, list) else None,
          "", "picker routes")
    if a.picker_models is not None:
        a.picker_models = ",".join(entry.strip()
                                   for entry in a.picker_models.split(",")
                                   if entry.strip())
    carry("picker_models",
          picker_models_text((previous.get("picker") or {}).get("models")),
          "", "picker models")
    # Normalised before the comparison, so ~/.codex-work and its absolute form
    # are not reported as a change on every rerun.
    for attr in ("codex_dir", "codex2_dir", "codex3_dir"):
        given = getattr(a, attr)
        if isinstance(given, str) and given.strip():
            setattr(a, attr, tilde(expand(given.strip())))
    prev_codex = previous.get("codex") if isinstance(previous.get("codex"), dict) else {}
    prev_codex2 = previous.get("codex2") if isinstance(previous.get("codex2"), dict) else {}
    carry("codex_dir", prev_codex.get("config_dir") or None, "~/.codex",
          "codex directory")
    carry("codex2_dir", prev_codex2.get("config_dir") or None, "", "codex2 directory")
    prev_codex3 = previous.get("codex3") if isinstance(previous.get("codex3"), dict) else {}
    carry("codex3_dir", prev_codex3.get("config_dir") or None, "", "codex3 directory")
    for role in swlib.CODEX_ROLES:
        attr = role + "_label"
        given = getattr(a, attr)
        if isinstance(given, str):
            setattr(a, attr, given.strip() or None)
        prev_role = previous.get(role) if isinstance(previous.get(role), dict) else {}
        carry(attr, prev_role.get("label"), None, role + " label")
    prev_notes = (previous.get("field_notes") or {}).get("enabled")
    carry("field_notes",
          ("on" if prev_notes else "off") if isinstance(prev_notes, bool) else None,
          "off", "field notes")
    def full_access(role, home):
        if a.codex_full_access is not None:
            return a.codex_full_access == "on"
        old = previous.get(role) or {}
        root = old.get("config_dir") or ("~/.codex" if role == "codex" else "")
        before, now = old.get("account"), (found.get(role) or {}).get("account")
        if before and "@" in str(before) and str(now).casefold() != str(before).casefold():
            return False
        # Never spread one role's elevated permissions to a second sign-in.
        return bool(home and root and old.get("enabled") is True and old.get("full_access") is True
                    and os.path.realpath(expand(root)) == os.path.realpath(expand(home)))

    for name, value in (("--five-hour", a.five_hour), ("--seven-day", a.seven_day)):
        if not isinstance(value, int) or not 1 <= value <= 100:
            sys.exit("second-wind: %s must be between 1 and 100" % name)
    if not isinstance(a.timeout, int) or a.timeout < 30:
        sys.exit("second-wind: --timeout must be at least 30 seconds")
    if not isinstance(a.refresh_minutes, int) or not 1 <= a.refresh_minutes <= 1440:
        sys.exit("second-wind: --refresh-minutes must be between 1 and 1440")
    if a.model_picker not in ("on", "off"):
        sys.exit("second-wind: --model-picker must be on or off")
    if a.usage_panel not in ("on", "off"):
        sys.exit("second-wind: --usage-panel must be on or off")
    routes = [entry.strip() for entry in (a.picker_routes or "").split(",")
              if entry.strip()]
    for entry in routes:
        if not swlib.parse_route(entry):
            sys.exit("second-wind: --picker-routes takes ids like "
                     "second-wind/codex/gpt-6.1-sol/high. %s is not one." % entry)
    picker_models, problem = picker_models_block(a.picker_models)
    if problem:
        sys.exit("second-wind: " + problem)

    dirs = {"primary": a.primary, "secondary": a.secondary, "reader": a.reader}
    for role, folder in dirs.items():
        if role != "primary" and folder and not os.path.isdir(expand(folder)):
            sys.exit("second-wind: %s does not exist. Create and sign in to the "
                     "profile first: see references/setup.md. Refusing to write "
                     "settings into a directory that is not a Claude profile."
                     % folder)
    if not os.path.isdir(expand(a.primary)):
        sys.exit("second-wind: %s does not exist." % a.primary)
    seen = {}
    for role, folder in dirs.items():
        if not folder:
            continue
        real = os.path.realpath(expand(folder))
        if real in seen:
            sys.exit("second-wind: %s and %s resolve to the same directory."
                     % (seen[real], role))
        seen[real] = role

    prim = look(a.primary)
    sec = look(a.secondary)
    rdr = look(a.reader)
    if not prim.get("logged_in"):
        print("  ! primary %s does not report a terminal login. The desktop app "
              "can be signed in while the CLI check says otherwise, so this is a "
              "warning, not a refusal." % a.primary, file=sys.stderr)
    for role, folder, info in (("secondary", a.secondary, sec),
                               ("reader", a.reader, rdr)):
        if folder and not info.get("logged_in"):
            if not a.force:
                sys.exit("second-wind: %s %s is not signed in, so it would fail "
                         "every time it was used. Sign it in first, or pass "
                         "--force." % (role, folder))
            print("  ! %s %s is not signed in (forced)." % (role, folder),
                  file=sys.stderr)

    def selected(name, state):
        info = found.get(name) or {}
        installed = info.get("installed") is True
        logged = info.get("logged_in") is True
        if state == "on" and not installed:
            sys.exit("second-wind: --%s on was requested, but its command is not "
                     "on PATH." % name)
        if state == "on" and not logged:
            if not a.force:
                sys.exit("second-wind: --%s on was requested, but it is not signed "
                         "in. Sign it in first, or pass --force." % name)
            print("  ! %s is not signed in (forced)." % name, file=sys.stderr)
            return True
        if state == "off":
            return False
        return installed and logged

    # Each Codex role is probed under its own CODEX_HOME. The default home is
    # probed with the variable unset, the way the client itself runs.
    codex_home = expand(a.codex_dir)
    codex_default = (os.path.realpath(codex_home)
                     == os.path.realpath(os.path.join(HOME, ".codex")))
    found["codex"] = sw_discover.codex_info(None if codex_default else codex_home)
    extra_homes = {}
    for role in ("codex2", "codex3"):
        state = getattr(a, role)
        home = getattr(a, role + "_dir")
        home = expand(home) if home else ""
        if state == "on" and not home:
            sys.exit("second-wind: --%s needs --%s-dir, a CODEX_HOME of its own such "
                     "as ~/.codex-personal. Two Codex roles in one directory would "
                     "be one sign-in twice." % (role, role))
        if state == "auto" and not home:
            # auto means "if it is there", and with no directory there is nothing
            # to be there, the same as the other workers when their command is absent.
            setattr(a, role, "off")
            state = "off"
        extra_homes[role] = home
        if state != "off":
            others = [codex_home] + [other for name, other in extra_homes.items()
                                     if name != role and other]
            if any(os.path.realpath(home) == os.path.realpath(other) for other in others):
                sys.exit("second-wind: --%s-dir resolves to the same directory as "
                         "another Codex role." % role)
            found[role] = sw_discover.codex_info(home)
    codex2_home, codex3_home = extra_homes["codex2"], extra_homes["codex3"]
    codex_on = selected("codex", a.codex)
    codex2_on = selected("codex2", a.codex2)
    codex3_on = selected("codex3", a.codex3)
    grok_on = selected("grok", a.grok)
    cursor_on = selected("cursor", a.cursor)
    if not any((a.secondary, codex_on, codex2_on, codex3_on, grok_on, cursor_on)):
        sys.exit("second-wind: nothing to delegate to. Connect at least one "
                 "worker first.")

    cursor_reads = bool(cursor_on and (found.get("cursor") or {}).get("can_read_usage"))

    level = LEVELS[a.level]
    versions = swlib.client_versions()
    launchd_on = (not a.no_launchd and sys.platform == "darwin"
                  and not in_temp_home())
    folder = workdir_path()

    cfg = {
        "version": swlib.CONFIG_VERSION,
        "created": previous.get("created") or time.strftime("%Y-%m-%d"),
        "level": a.level,
        "primary": {
            "kind": "claude", "label": a.primary_label,
            "config_dir": tilde(expand(a.primary)),
            "account": prim.get("account", "unknown"),
            "plan": prim.get("subscription") or "unknown",
            "is_default_dir": prim.get("is_default_dir", False),
        },
        "secondary": {
            "kind": "claude", "label": a.secondary_label,
            "enabled": bool(a.secondary),
            "config_dir": tilde(expand(a.secondary)) if a.secondary else "",
            "account": sec.get("account", "unknown") if a.secondary else "",
            "plan": (sec.get("subscription") or "unknown") if a.secondary else "",
            "is_default_dir": sec.get("is_default_dir", False),
        },
        "reader": {
            "kind": "claude", "label": "reader",
            "enabled": bool(a.reader),
            "config_dir": tilde(expand(a.reader)) if a.reader else "",
            "account": rdr.get("account", "unknown") if a.reader else "",
            "read_for": "primary",
        },
        "codex": codex_block(previous, "codex", codex_on, codex_home, codex_default,
                             found.get("codex"), full_access("codex", codex_home), label=a.codex_label),
        "codex2": codex_block(previous, "codex2", codex2_on, codex2_home, False,
                              found.get("codex2"), full_access("codex2", codex2_home), label=a.codex2_label),
        "codex3": codex_block(previous, "codex3", codex3_on, codex3_home, False,
                              found.get("codex3"), full_access("codex3", codex3_home), label=a.codex3_label),
        "grok": {
            "kind": "grok", "label": "Grok", "enabled": grok_on,
            "account": "unknown", "plan": "SuperGrok or X Premium+",
        },
        "cursor": {
            "kind": "cursor", "label": "Cursor", "enabled": cursor_on,
            "account": (found.get("cursor") or {}).get("account", "unknown"),
            "plan": "Cursor Pro",
            "auth": (found.get("cursor") or {}).get("auth", "none"),
        },
        "thresholds": {"five_hour_pct": a.five_hour, "seven_day_pct": a.seven_day},
        "refresh": {
            "interval_minutes": a.refresh_minutes,
            "workdir": tilde(folder),
            "launchd": launchd_on,
            "model_picker": a.model_picker == "on",
            "usage_panel": a.usage_panel == "on",
            "cursor": cursor_reads,
        },
        "picker": {"routes": routes, "models": picker_models},
        "failover": {"enabled": level["failover"], "announce": True},
        "defaults": {"mode": level["mode"]},
        "log": {
            "dir": tilde(os.path.join(sw_home(), "log")),
            "max_exchange_kb": 200,
            "prune_days": 30,
        },
        "timeout_seconds": a.timeout,
        "field_notes": {"enabled": a.field_notes == "on"},
        "tested_versions": versions,
        # where the skill lives, so SKILL.md can find its own scripts. Relative
        # paths do not work: a Bash tool call runs in the user's project, not here.
        "skill_dir": tilde(os.path.dirname(HERE)),
    }
    # Carry over custom settings that have no wizard switch, including
    # per-account model preferences, aliases and the opt-in probe policy.
    for key, old in previous.items():
        if key not in cfg:
            cfg[key] = old
        elif isinstance(old, dict) and isinstance(cfg[key], dict):
            cfg[key] = {**old, **cfg[key]} if key != "log" else {**cfg[key], **old}
    if previous.get("log_dir") and not (previous.get("log") or {}).get("dir"):
        cfg["log"]["dir"] = previous["log_dir"]
    try:
        runner.normalise_config(cfg)
    except runner.WindError as exc:
        sys.exit("second-wind: %s. Keep the existing named account or choose a different role. "
                 "No config or hooks changed." % exc)

    for directory in (sw_home(), os.path.join(sw_home(), "log"), folder):
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
    mirror = swlib.sync_runtime(os.path.dirname(HERE))
    try:
        runner.save_setup(cfg, snapshot)
    except (OSError, runner.WindError) as exc:
        sys.exit("second-wind: %s" % exc)
    swlib.field_note("write", cfg=cfg, level=a.level,
                     workers=[role for role in swlib.enabled_roles(cfg) if role != "primary"],
                     changed=changed_names, forced=bool(a.force))

    print("\nWrote %s" % tilde(config_file()))
    if settings_changed:
        print("  changed   %s" % "; ".join(settings_changed))
    print("  level     %s (mode %s, automatic handover %s)"
          % (a.level, level["mode"], "on" if level["failover"] else "off"))
    print("  primary   %s   (%s)" % (cfg["primary"]["account"],
                                     cfg["primary"]["config_dir"]))
    if a.secondary:
        print("  secondary %s   (%s)" % (cfg["secondary"]["account"],
                                         cfg["secondary"]["config_dir"]))
    else:
        print("  secondary off")
    labels = ['primary "%s"' % a.primary_label]
    if a.secondary:
        labels.append('secondary "%s"' % a.secondary_label)
    for role in swlib.CODEX_ROLES:
        if cfg[role]["enabled"]:
            labels.append('%s "%s"' % (role, cfg[role]["label"]))
    print("  labels    %s" % ", ".join(labels))
    if a.reader:
        print("  reader    %s   (%s)" % (cfg["reader"]["account"],
                                         cfg["reader"]["config_dir"]))
    for role in swlib.CODEX_ROLES:
        block = cfg[role]
        if block["enabled"]:
            print("  %-9s on, %s   (%s%s)" % (
                role, block["account"], block["config_dir"],
                ", full access in work mode" if block["full_access"] else ""))
        else:
            print("  %-9s off" % role)
    print("  grok      %s" % ("on" if grok_on else "off"))
    if cursor_on:
        print("  cursor    on, %s (%s sign-in, usage reading %s)"
              % (cfg["cursor"]["account"], cfg["cursor"]["auth"],
                 "on" if cursor_reads else "off, an API key cannot read the panel"))
    else:
        print("  cursor    off")

    print("  notes     %s" % ("on, in ~/.second-wind/field-notes.jsonl: setup steps, "
                               "reader outcomes, routes, handovers and your --note lines"
                               if a.field_notes == "on" else "off"))

    print("\nWorking directory for the readers: %s" % tilde(folder))
    print("  claude %s: %s" % (cfg["primary"]["config_dir"],
                               trust_claude(a.primary, folder)))
    if a.secondary:
        print("  claude %s: %s" % (cfg["secondary"]["config_dir"],
                                   trust_claude(a.secondary, folder)))
    if a.reader:
        print("  claude %s: %s" % (cfg["reader"]["config_dir"],
                                   trust_claude(a.reader, folder)))
    if codex_on:
        print("  codex %s: %s" % (cfg["codex"]["config_dir"],
                                 trust_codex(folder, None if codex_default else codex_home)))
    for role, on, home in (("codex2", codex2_on, codex2_home),
                           ("codex3", codex3_on, codex3_home)):
        if not on:
            continue
        # This also creates the directory when it is new, so the one thing left
        # for the person is the sign-in.
        print("  %s %s: %s" % (role, cfg[role]["config_dir"], trust_codex(folder, home)))
        if not (found.get(role) or {}).get("logged_in"):
            print("  ! %s is not signed in yet. Run:  CODEX_HOME=%s codex login"
                  % (role, cfg[role]["config_dir"]))

    print("\nProfile settings:")
    # model_picker is passed on every write, not only when it is on: --model-picker
    # off has to take a marked modelPicker key back out again, and omitting the
    # argument left the row in place for as long as the profile existed.
    result = merge_settings(cfg["primary"]["config_dir"], events=level["events"],
                           statusline=True,
                           model_picker=(a.model_picker == "on"),
                           usage_panel=(a.usage_panel == "on"))
    if result is False:
        sys.exit("second-wind: could not install the primary hooks and status "
                 "line. Fix its settings.json and run --write again.")
    print("  primary   %s hooks and the status line installed"
          % ", ".join(level["events"]))
    print("  primary   usage pop-up %s"
          % ("on, from the next session" if a.usage_panel == "on" else "off"))
    if a.secondary:
        guard = ("UserPromptSubmit",) if "UserPromptSubmit" in level["events"] else ()
        if merge_settings(cfg["secondary"]["config_dir"], events=guard,
                          statusline=True) is False:
            sys.exit("second-wind: could not install the secondary status line. "
                     "Fix its settings.json and run --write again.")
        print("  secondary status line%s installed"
              % (" and the guard" if guard else ""))
    for stale_dir in {(previous.get(role) or {}).get("config_dir")
                      for role in ("primary", "secondary", "reader")} | \
            {cfg["reader"]["config_dir"]}:
        if not stale_dir:
            continue
        current = {cfg["primary"]["config_dir"], cfg["secondary"]["config_dir"]}
        if stale_dir in current or not os.path.isdir(expand(stale_dir)):
            continue
        merge_settings(stale_dir, model_picker=False, usage_panel=False)
        print("  %s cleared of second-wind entries" % stale_dir)

    print("\nBackground refresh:")
    print("  the scheduled agent runs the copy in %s (%d of %d files mirrored)"
          % (tilde(mirror["dir"]),
             len(swlib.RUNTIME_FILES) - len(mirror["missing"]),
             len(swlib.RUNTIME_FILES)))
    if mirror["missing"]:
        print("  ! these files are not in the mirror: %s"
              % ", ".join(mirror["missing"]))
    if a.no_launchd or in_temp_home():
        print("  skipped. Run %s yourself, or rerun --write without --no-launchd."
              % tilde(os.path.join(HERE, "usage-refresh.sh")))
    else:
        print("  %s" % launchd_install(a.refresh_minutes * 60))

    print("\nTested against: %s"
          % ", ".join("%s %s" % (name, version or "not installed")
                      for name, version in versions.items()))
    missing = [event for event in level["events"]
               if not os.path.exists(hook_path(event))]
    if missing:
        print("\n  ! these hook files are not present yet: %s"
              % ", ".join(HOOK_FILES[event][0] for event in missing))
    print("\nRestart Claude Code before relying on the pre-trusted working "
          "directory: a running session holds its own copy of the project list "
          "and can write it back over ours on exit.")
    print("Then run:  setup.py --check  and  setup.py --accounts")


# ---------------------------------------------------------------- accounts


def reset_text(value):
    if value in (None, ""):
        return "unknown"
    try:
        return time.strftime("%d %b %H:%M", time.localtime(int(float(value))))
    except (TypeError, ValueError, OverflowError):
        return str(value).strip()


def window_text(used, reset):
    pct = swlib.number(used)
    return "%.0f%% / %s" % (pct, reset_text(reset)) if pct is not None else "unknown"


def limits_text(role, usage):
    if not usage:
        return "unknown"
    extra = usage.get("extra") or {}
    if role == "cursor":
        parts = []
        for label, key in (("Included", "included_pct"), ("Auto", "auto_pct"),
                           ("API", "api_pct")):
            value = swlib.pool(usage, key)
            parts.append("%s %.0f%%" % (label, value) if value is not None
                         else "%s unknown" % label)
        resets = extra.get("resets") or usage.get("resets")
        if resets:
            parts.append("resets %s" % resets)
        return "; ".join(parts)
    if role == "grok":
        return "week %s" % window_text(usage.get("seven_day_pct"),
                                       usage.get("seven_day_resets_at")
                                       or usage.get("seven_day_resets"))
    return ("5h %s; week %s"
            % (window_text(usage.get("five_hour_pct"),
                           usage.get("five_hour_resets_at")
                           or usage.get("five_hour_resets")),
               window_text(usage.get("seven_day_pct"),
                           usage.get("seven_day_resets_at")
                           or usage.get("seven_day_resets"))))


def account_row(role, cfg):
    profile = cfg.get(role) or {}
    enabled = role in swlib.enabled_roles(cfg)
    usage = swlib.load_usage(role)
    state = swlib.freshness(role, cfg=cfg)
    kind = swlib.status_kind(role)
    # "none" means no status file, which is the ordinary case: statusline.sh
    # writes a reading without writing a status. Only the four real faults
    # override what the reading itself says.
    problem = kind in ("login", "nologin", "trust", "parser", "failed")
    blocking = kind in ("login", "nologin", "trust", "parser")
    live = state in ("fresh", "stale") and not blocking
    head = swlib.headroom(role, usage) if live else None
    if not enabled:
        words, head = "disabled", None
        limits, age, version = "unknown", "unknown", "unknown"
    elif not swlib.reading_enabled(role, cfg):
        words, head = "no usage reading", None
        limits, age, version = "not readable for this sign-in", "unknown", \
            usage.get("client_version") or "unknown"
    else:
        words = swlib.status_words(kind) if problem else (
            "ready" if state == "fresh" else
            ("reading is stale" if state == "stale" else "no current reading"))
        limits = limits_text(role, usage) if live else "unknown"
        age = swlib.short_age(swlib.cache_age(role)) if usage else "unknown"
        version = usage.get("client_version") or "unknown"
    return {
        "role": role,
        "account": usage.get("account") or profile.get("account") or "unknown",
        "plan": usage.get("plan") or profile.get("plan") or "unknown",
        "limits": limits,
        "age": age,
        "version": version,
        "headroom": head,
        "status": words,
        "eligible": enabled,
    }


def cmd_card():
    """The usage panel on its own, for a session that needs to show it again.

    Nothing is spawned. A caller wanting fresh figures asks for the refresh
    first; this only ever prints what has already been read, so that showing
    the panel can never be the thing that holds up a prompt.
    """
    if not swlib.is_configured():
        print("NOT SET UP. Run: setup.py --detect")
        return
    lines = swlib.brief_card()
    if not lines:
        print("No accounts are enabled.")
        return
    for line in lines:
        print(line)


def cmd_accounts(a):
    if not swlib.is_configured():
        print("NOT SET UP. Run: setup.py --detect")
        return
    cfg = swlib.load_config()
    if a.live:
        script = os.path.join(HERE, "usage-refresh.sh")
        try:
            subprocess.run(["/bin/sh", script, "--force"], timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            note = "Readers were run just now."
        except subprocess.TimeoutExpired:
            note = "The refresh did not finish inside 120 seconds. Figures below are cached."
        except OSError as exc:
            note = "The refresh could not start (%s). Figures below are cached." % exc
    else:
        note = ("Cached figures. Nothing was spawned. Add --live to run the readers "
                "first.")

    rows = [account_row(role, cfg) for role in swlib.ROLES]
    order = {role: i for i, role in enumerate(swlib.ROLES)}
    rows.sort(key=lambda row: (row["headroom"] is None,
                               -(row["headroom"] or 0),
                               order[row["role"]]))
    pick = next((row for row in rows
                 if row["eligible"] and row["headroom"] is not None), None)
    if pick:
        print("Work should go to: %s (%s)" % (pick["role"], pick["account"]))
    else:
        print("Work destination: unknown until an eligible account has a readable "
              "limit.")
    print(note)
    print("Headroom uses the strictest window the client reported: 5h and weekly "
          "for Claude and Codex, whichever of them the panel printed, weekly for "
          "Grok, monthly pools for Cursor. Unknown sorts last.")

    headers = ("ROLE", "ACCOUNT", "PLAN", "LIMITS", "AGE", "VERSION", "HEADROOM",
               "STATUS")
    values = [(row["role"], row["account"], row["plan"], row["limits"], row["age"],
               row["version"],
               "%d%%" % row["headroom"] if row["headroom"] is not None else "unknown",
               row["status"]) for row in rows]
    widths = [max(len(headers[i]), *(len(str(row[i])) for row in values))
              for i in range(len(headers) - 1)]

    def line(row):
        left = "  ".join(str(row[i]).ljust(widths[i]) for i in range(len(widths)))
        return "%s  %s" % (left, row[-1])

    print(line(headers))
    print(line(tuple("-" * len(header) for header in headers)))
    for row in values:
        print(line(row))


# ---------------------------------------------------------------- check


# Where a parser fault is reported. A panel this build has never seen is a
# normal event: the clients change their panels without notice.
ISSUES = "https://github.com/bilalhassam-cr/second-wind/issues"


def _bare_bar(line):
    """True when a line carrying a percentage says nothing else: a bar and a
    figure, with the window's name on the line above. Claude and Grok draw
    them that way; a Codex line names its own window and needs no label."""
    words = re.sub(r"\b(?:used|left)\b", " ", line, flags=re.I)
    return not re.search(r"[A-Za-z]", re.sub(r"[^A-Za-z]", " ", words))


def _panel_extract(text, cap=24):
    """The usage part of a panel, whatever client printed it.

    Every client marks a window with a percentage, and some of them put the
    window's name on the line above the bar rather than beside it. So a line
    carrying a percentage is kept, and the line before it is kept as its label
    when that one carries no percentage of its own. That reads the Claude
    screen, where a window is a heading then a bar, and the Codex box, where a
    heading can own the lines beneath it, without a rule per client.
    """
    # Box verticals belong to no value, and a bar drawn the width of a wide
    # terminal would wrap this output into uselessness: a long run of one bar
    # glyph is shown ten wide, which keeps the shape and the tail after it.
    lines = [" ".join(re.sub(r"([\u2580-\u259f])\1{9,}",
                             lambda hit: hit.group(1) * 10,
                             re.sub(r"[\u2502\u2503|]", " ", line)).split())
             for line in text.splitlines()]
    keep, out = set(), []
    for i, line in enumerate(lines):
        if not line:
            continue
        if re.search(r"Account:|Plan:|Credits:", line):
            keep.add(i)
        # A label with no figure of its own, which is how a Codex panel names
        # the windows underneath it. Dropping it leaves two lines that read as
        # the same window, which is the confusion this command exists to end.
        if re.search(r"\blimit:\s*$", line, re.I):
            keep.add(i)
        if re.search(r"\d+\s*%", line):
            keep.add(i)
            if not _bare_bar(line):
                continue
            # A bar with no words of its own is named by a line above it. Grok
            # puts the bar on its own line between the name and the figure, so
            # the search goes up past any line that carries no words at all.
            for back in range(i - 1, max(i - 4, -1), -1):
                if re.search(r"[A-Za-z]", lines[back]) \
                        and not re.search(r"\d+\s*%", lines[back]):
                    keep.add(back)
                    break
    for i in sorted(keep):
        out.append(lines[i])
    return out[:cap], max(0, len(out) - cap)


def _read_line(usage):
    """What the reader stored, in the words the card uses."""
    def window(pct, resets):
        if pct is None:
            return "none"
        return "%d%% used%s" % (round(pct), ", resets %s" % resets if resets else "")
    parts = ["plan %s" % (usage.get("plan") or "unknown"),
             "5-hour %s" % window(swlib.number(usage.get("five_hour_pct")),
                                  usage.get("five_hour_resets")),
             "weekly %s" % window(swlib.number(usage.get("seven_day_pct")),
                                  usage.get("seven_day_resets"))]
    extra = usage.get("extra") or {}
    for key in ("monthly_pct", "monthly_credit_pct", "included_pct", "auto_pct",
                "api_pct"):
        if swlib.number(extra.get(key)) is not None:
            parts.append("%s %d%% used" % (key[:-4].replace("_", " ").strip(),
                                           round(swlib.number(extra[key]))))
    for name, got in (extra.get("model_weeks") or {}).items():
        if swlib.number((got or {}).get("pct")) is not None:
            parts.append("%s week %d%% used" % (name, round(got["pct"])))
    return ". ".join(parts)


def cmd_verify(roles):
    """Print each panel beside the figures read from it, so a wrong reading can
    be seen rather than believed.

    A reading is only as good as the parser, and a panel that changes shape
    does not announce itself: the figures stay plausible and the row goes on
    being wrong. Twice now a fault has been found only by putting a live
    reading next to the panel it came from, so that comparison is a command
    rather than an afternoon. Nothing here writes to the cache: the readings
    printed are made for this run and thrown away.
    """
    if not swlib.is_configured():
        print("NOT SET UP. Run: setup.py --detect")
        return
    cfg = swlib.load_config()
    wanted = [role for role in swlib.ROLES
              if swlib.reading_enabled(role, cfg)
              and (not roles or role in roles)]
    unknown = [role for role in roles if role not in swlib.ROLES]
    if unknown:
        print("No such role: %s. Roles are %s."
              % (", ".join(unknown), ", ".join(swlib.ROLES)))
        return
    if not wanted:
        print("No account has a usage reader to verify.")
        return
    workdir = swlib.expand((cfg.get("refresh") or {}).get("workdir") or "~")
    print("Reading each panel live. This drives the clients, so give it a "
          "minute.")
    print()
    hold = tempfile.mkdtemp(prefix="second-wind-verify-")
    running = []
    try:
        for role in wanted:
            if role in swlib.CLAUDE_ROLES:
                argv = [sys.executable, os.path.join(HERE, "claude-usage.py"),
                        "--role", role]
            elif role in swlib.CODEX_ROLES:
                argv = [sys.executable, os.path.join(HERE, "codex-status.py"),
                        "--role", role]
            elif role == "grok":
                argv = [sys.executable, os.path.join(HERE, "grok-usage.py")]
            else:
                argv = [sys.executable, os.path.join(HERE, "cursor-usage.py")]
            dump = os.path.join(hold, role + "-panel.txt")
            argv += ["--cwd", workdir, "--dump", dump,
                     "--out", os.path.join(hold, role + ".json"),
                     "--status", os.path.join(hold, role + "-status.txt")]
            running.append((role, dump, os.path.join(hold, role + ".json"),
                            subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)))
        for role, dump, out, process in running:
            try:
                process.wait(timeout=300)
            except subprocess.TimeoutExpired:
                process.kill()
            print("%s  %s" % (role, swlib.role_label(role, cfg)))
            status = os.path.join(hold, role + "-status.txt")
            if not os.path.exists(dump):
                word = "the reader wrote no panel"
                if os.path.exists(status):
                    with open(status) as handle:
                        word = handle.read().strip() or word
                print("  reader  %s" % word)
                print()
                continue
            with open(dump) as handle:
                lines, more = _panel_extract(handle.read())
            for line in lines:
                print("  panel   %s" % line)
            if more:
                print("  panel   (%d more line%s in %s)"
                      % (more, "" if more == 1 else "s", dump))
            if os.path.exists(out):
                with open(out) as handle:
                    print("  read    %s" % _read_line(json.load(handle)))
            else:
                print("  read    nothing was stored for this account")
            print()
        print("Every figure under read should follow from the panel above it. "
              "Where one does not, the parser has met a panel it does not know: "
              "keep the panel text and report it at")
        print("  %s" % ISSUES)
        print("Panels are kept in %s until the machine clears it." % hold)
    finally:
        for _, _, _, process in running:
            if process.poll() is None:
                process.kill()


def cmd_check():
    """Answer the one question the tool cannot answer for itself: is this
    actually wired up? Every link in the chain fails silently by design, so
    without this there is no way to tell working from broken."""
    if not swlib.is_configured():
        print("NOT SET UP. Run: setup.py --detect")
        return
    cfg = swlib.load_config()
    level_name = cfg.get("level") or ("relief" if (cfg.get("failover") or {})
                                      .get("enabled") else "worker")
    level = LEVELS.get(level_name, LEVELS["worker"])
    faults, warnings = [], []

    def row(label, value):
        print("%-28s%s" % (label, value))

    row("config", tilde(config_file()))
    row("version", str(cfg.get("version", "unknown")))
    if cfg.get("version") != swlib.CONFIG_VERSION:
        faults.append("config is version %s, this build writes version %d. Rerun "
                      "--write." % (cfg.get("version", "unknown"),
                                    swlib.CONFIG_VERSION))
    row("level", "%s (mode %s, automatic handover %s)"
        % (level_name, (cfg.get("defaults") or {}).get("mode", "unknown"),
           "on" if (cfg.get("failover") or {}).get("enabled") else "off"))
    row("primary", "%s  (%s)" % ((cfg.get("primary") or {}).get("account", "unknown"),
                                 (cfg.get("primary") or {}).get("config_dir", "")))
    for role in ("secondary", "reader"):
        profile = cfg.get(role) or {}
        if profile.get("enabled"):
            row(role, "%s  (%s)" % (profile.get("account", "unknown"),
                                    profile.get("config_dir", "")))
        else:
            row(role, "off")
    for role in swlib.CODEX_ROLES + ("grok", "cursor"):
        profile = cfg.get(role) or {}
        if not profile.get("enabled"):
            row(role, "off")
            continue
        note = profile.get("account", "unknown")
        if role in swlib.CODEX_ROLES:
            note += "  (%s%s)" % (profile.get("config_dir") or "~/.codex",
                                 ", full access" if profile.get("full_access") else "")
        if role == "cursor" and not swlib.reading_enabled(role, cfg):
            note += "  (delegation only: this sign-in cannot read usage)"
        row(role, note)
    # The sign-in a reader last saw against the one the config expects. This is
    # the check that catches a workspace switch in the desktop app: same email,
    # different plan, and a role quietly spending a different allowance.
    for role in swlib.enabled_roles(cfg):
        drift = swlib.identity_drift(role, cfg)
        if drift:
            row(role + " sign-in", "CHANGED: " + drift)
            warnings.append("%s is %s. Sign that client back in, or, if the change "
                            "was meant (an upgrade, a downgrade, a workspace switch), "
                            "refresh the reading and run  setup.py --repin %s  so the "
                            "new sign-in is pinned." % (role, drift, role))

    row("jq", "installed" if swlib.has_jq() else "MISSING")
    if not swlib.has_jq():
        faults.append("jq is not on PATH, so the status line and the refresh "
                      "script are inert.")
    for role, command in (("codex", "codex"), ("codex2", "codex"), ("codex3", "codex"),
                          ("grok", "grok"),
                          ("cursor", "cursor-agent")):
        if (cfg.get(role) or {}).get("enabled"):
            found = shutil.which(command) is not None
            row(role + " command", "installed" if found else "MISSING")
            if not found:
                faults.append("%s is enabled but %s is not on PATH." % (role, command))

    folder = expand((cfg.get("refresh") or {}).get("workdir", ""))
    row("workdir", "%s%s" % (tilde(folder) or "not set",
                             "" if folder and os.path.isdir(folder) else "  MISSING"))
    if not folder or not os.path.isdir(folder):
        faults.append("the readers' working directory does not exist. Rerun --write.")
    elif folder:
        # A pre-trust that did not survive is the difference between a reader
        # that reads and one that sits on a trust modal, so check it, do not
        # assume it.
        for role in ("primary", "secondary", "reader"):
            profile = cfg.get(role) or {}
            if role != "primary" and not profile.get("enabled"):
                continue
            if claude_trusted(profile.get("config_dir", ""), folder):
                row(role + " trust", "trusted")
            else:
                row(role + " trust", "NOT TRUSTED: restart Claude Code then "
                                     "rerun --write, or open Claude Code once "
                                     "in the workdir")
                warnings.append("the %s profile does not trust the workdir, so "
                                "its reader will meet a trust prompt instead of "
                                "a usage panel." % role)
        for role in swlib.CODEX_ROLES:
            if not (cfg.get(role) or {}).get("enabled"):
                continue
            home = swlib.codex_home(role, cfg)
            if home and not os.path.isdir(home):
                row(role + " home", "MISSING: %s" % tilde(home))
                faults.append("%s's directory %s does not exist. Create it and "
                              "sign in with CODEX_HOME=%s codex login."
                              % (role, tilde(home), tilde(home)))
                continue
            if codex_trusted(folder, home):
                row(role + " trust", "trusted")
            else:
                row(role + " trust", "NOT TRUSTED: restart codex then rerun "
                                     "--write, or open codex once in the workdir")
                warnings.append("%s does not trust the workdir, so its reader "
                                "will meet a trust modal instead of the status "
                                "panel." % role)

    print()
    for role in ("primary", "secondary"):
        profile = cfg.get(role) or {}
        if role == "secondary" and not profile.get("enabled"):
            continue
        data, path = read_settings(profile.get("config_dir", ""))
        if data is None:
            row(role + " settings", "UNREADABLE: %s" % tilde(path))
            faults.append("%s settings.json is not valid JSON." % role)
            continue
        installed = same_command(data.get("statusLine", {}).get("command"), statusline_command()) \
            if isinstance(data.get("statusLine"), dict) else False
        row(role + " statusline", "installed" if installed else "MISSING")
        if not installed:
            faults.append("the %s status line is not installed. Rerun --write." % role)
        events = level["events"] if role == "primary" else \
            (("UserPromptSubmit",) if "UserPromptSubmit" in level["events"] else ())
        hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
        for event in events:
            command = hook_command(event)
            wired = any(same_command(inner.get("command"), command)
                        for group in hooks.get(event, []) if isinstance(group, dict)
                        for inner in (group.get("hooks") or [])
                        if isinstance(inner, dict))
            present = os.path.exists(hook_path(event))
            state = "installed" if wired else "MISSING"
            if not present:
                state += ", hook file MISSING"
            row("%s %s" % (role, event), state)
            if not wired:
                faults.append("the %s %s hook is not in settings.json." % (role, event))
            if not present:
                faults.append("the hook file %s does not exist on disk."
                              % HOOK_FILES[event][0])
        if role == "primary":
            picker = data.get("modelPicker")
            ours = isinstance(picker, dict) and picker.get("_second_wind") is True
            want = (cfg.get("refresh") or {}).get("model_picker") is True
            if not want:
                row("model picker", "off")
            elif "modelPicker" in data and not ours:
                row("model picker", "custom picker preserved, routing rows skipped")
            else:
                row("model picker", "on, routes written" if ours else
                    "on, the next refresh adds connected routes")
            panel_on = (cfg.get("refresh") or {}).get("usage_panel") is True
            panel_in = usage_panel_installed(data)
            if not panel_on:
                row("usage pop-up", "off" + (", but still in settings.json"
                                             if panel_in else ""))
            elif not panel_in:
                row("usage pop-up", "MISSING")
                faults.append("the usage pop-up is not in settings.json. Run "
                              "setup.py --usage-panel on.")
            elif not os.path.isfile(os.path.join(usage_panel_dir(), ".claude-plugin",
                                                 "plugin.json")):
                row("usage pop-up", "on, folder MISSING")
                faults.append("the usage pop-up folder %s is missing."
                              % tilde(usage_panel_dir()))
            else:
                row("usage pop-up", "on (shows in sessions started after it was set)")

    print()
    # Resynced first, then reported: it is a few file stats, and a mirror that
    # has fallen behind the skill folder is the failure this row exists to catch.
    # The recorded skill_dir normally, but this file's own folder when that
    # path has moved on, so a stale config does not report a false STALE.
    skill = expand(cfg.get("skill_dir") or "")
    if not os.path.isdir(os.path.join(skill, "scripts")):
        skill = os.path.dirname(HERE)
    try:
        mirror = swlib.sync_runtime(skill)
    except Exception as problem:
        mirror = None
        row("runtime mirror", "STALE: could not be written (%s)" % problem)
        faults.append("the runtime mirror at %s could not be written, so the "
                      "scheduled refresh has nothing to run."
                      % tilde(swlib.runtime_dir()))
    if mirror is not None:
        copied = len(mirror["copied"])
        detail = "present and in sync (%d files)" % len(mirror["skipped"])
        if copied:
            detail = ("STALE: %d newer file%s copied in just now"
                      % (copied, "" if copied == 1 else "s"))
        if mirror["missing"]:
            detail = "STALE: not mirrored: %s" % ", ".join(mirror["missing"])
        row("runtime mirror", detail)
        if not os.path.exists(runtime_refresh_script()):
            message = ("the refresh script is missing from %s, so the launchd "
                       "agent has nothing to run. Rerun --write."
                       % tilde(swlib.runtime_dir()))
            if (cfg.get("refresh") or {}).get("launchd"):
                faults.append(message)
            else:
                warnings.append(message)
        elif mirror["missing"]:
            warnings.append("these files are not in the runtime mirror: %s. The "
                            "scheduled refresh will fail on whichever reader "
                            "needs one." % ", ".join(mirror["missing"]))

    if sys.platform == "darwin":
        loaded = launchd_loaded()
        exists = os.path.exists(LAUNCHD_PLIST)
        row("launchd agent", "loaded" if loaded else
            ("written but NOT LOADED" if exists else "NOT INSTALLED"))
        if loaded:
            detail, fresh = launchd_command_state(launchd_print(),
                                                  runtime_refresh_script())
            row("launchd command", detail)
            if fresh is False:
                message = ("the loaded launchd agent runs a path that is not "
                           "the mirror at %s, so a scheduled refresh runs the "
                           "wrong copy or nothing at all. Rerun --write."
                           % tilde(swlib.runtime_dir()))
                if level["failover"]:
                    faults.append(message)
                else:
                    warnings.append(message)
        if (cfg.get("refresh") or {}).get("launchd") and not loaded:
            message = ("the launchd refresh agent is not loaded, so nothing "
                       "refreshes the readings on a schedule.")
            # Only relief depends on a scheduled reading: it is what the guard
            # reads. Reviewer and worker refresh on demand, so this is a warning.
            if level["failover"]:
                faults.append(message)
            else:
                warnings.append(message)
    else:
        row("scheduled refresh", "no launchd on this platform, use cron")

    tested = cfg.get("tested_versions") or {}
    installed_versions = swlib.client_versions()
    for name, version in installed_versions.items():
        was = tested.get(name, "")
        if not version:
            continue
        if not was:
            detail = "%s installed, no tested version recorded" % version
        elif was == version:
            detail = "%s installed, tested against the same" % version
        else:
            detail = "%s installed, tested against %s" % (version, was)
        row(name + " version", detail)
        if was and was != version:
            warnings.append("%s is %s now, %s when second-wind was set up. If a "
                            "reading stops parsing, that is the first thing to "
                            "check." % (name, version, was))
    # The codex and claude on PATH are the ones the runner starts. A newer
    # client seen elsewhere on this machine means models this one cannot ask
    # for, and Codex's refusal names the account, so nobody looks at the client.
    def version_gate(name, installed, newer, update, why):
        if not newer:
            row(name + " version gate", "%s on PATH, no newer client seen"
                % installed)
            return
        want = newer[0][0]
        where = ", ".join(place for version, place in newer if version == want)
        row(name + " version gate", "BEHIND: %s on PATH, %s in %s"
            % (installed, want, where))
        warnings.append("the %s on PATH is %s, older than the %s in %s. %s "
                        "Update it with  %s"
                        % (name, installed, want, where, why, update(want)))

    codex_now = installed_versions.get("codex", "")
    if codex_now and any((cfg.get(role) or {}).get("enabled")
                         for role in swlib.CODEX_ROLES):
        version_gate("codex", codex_now,
                     swlib.newer_codex_clients(codex_now, cfg),
                     swlib.codex_update_command,
                     "OpenAI offers its newest models only to newer clients and "
                     "refuses them as \"not supported when using Codex with a "
                     "ChatGPT account\", which blames the account when the "
                     "cause is the client.")
    claude_now = installed_versions.get("claude", "")
    if claude_now and (cfg.get("secondary") or {}).get("enabled"):
        version_gate("claude", claude_now, swlib.newer_claude_clients(claude_now),
                     swlib.claude_update_command,
                     "Anthropic refuses a model newer than the client with the "
                     "version it needs, and an older client's aliases keep "
                     "their old targets.")

    print()
    interval = swlib.interval_minutes(cfg)
    row("freshness rule", "fresh under %dm, stale after that, dead after 60m"
        % interval)
    for role in swlib.enabled_roles(cfg):
        if not swlib.reading_enabled(role, cfg):
            row(role + " reading", "not readable for this sign-in")
            continue
        state = swlib.freshness(role, cfg=cfg)
        age = swlib.cache_age(role)
        kind = swlib.status_kind(role)
        detail = "%s (%s old)" % (state, swlib.short_age(age)) if age is not None \
            else "none"
        if kind in ("login", "nologin", "trust", "parser", "failed"):
            detail += ", %s" % swlib.status_phrase(kind)
        row(role + " reading", detail)
        if state in ("dead", "none") or kind in ("login", "nologin", "trust",
                                                 "parser"):
            message = "the %s reading is %s." % (
                role, "missing or over an hour old" if state in ("dead", "none")
                else swlib.status_phrase(kind))
            if level["failover"] and role == "primary":
                faults.append(message + " Automatic handover cannot fire without it.")
            else:
                warnings.append(message)

    print()
    for line in swlib.brief_lines(cfg):
        row("brief", line)

    if level["failover"]:
        flag = os.path.join(sw_home(), "no-failover")
        if os.path.exists(flag):
            faults.append("%s exists, which turns automatic handover off."
                          % tilde(flag))
        if not (cfg.get("failover") or {}).get("enabled"):
            faults.append("failover.enabled is false in the config.")

    print()
    faults = list(dict.fromkeys(faults))
    warnings = [w for w in dict.fromkeys(warnings) if w not in faults]
    for warning in warnings:
        print("warning: %s" % warning)
    swlib.field_note("check", cfg=cfg, faults=list(faults), warnings=list(warnings))
    verdict_ok = "ARMED: handover will fire when a threshold is crossed" \
        if level["failover"] else "READY"
    if faults:
        print(("NOT ARMED: " if level["failover"] else "NOT READY: ")
              + faults[0])
        for fault in faults[1:]:
            print("            " + fault)
    else:
        print(verdict_ok)


# ---------------------------------------------------------------- repin


def cmd_repin(a):
    """Update the pinned account and plan for roles whose current reading no
    longer matches the config, and leave everything else alone.

    This is the fix for the case --check and the panel already name: an
    upgrade, a downgrade, or a workspace switch changes what a client reports
    without saying so, and identity_drift keeps comparing against whatever was
    pinned last. --write can also re-pin, because cmd_write always probes and
    re-pins as part of writing, but every worker it does not see named on the
    command line reverts to off, so reaching for --write just to clear a drift
    risks silently dropping a role. This command touches only the two fields
    identity_drift compares, on the roles asked for (every enabled role, by
    default), and nothing about hooks, launchd, trust or which workers run.
    """
    if not swlib.is_configured():
        sys.exit("second-wind: not set up yet. Run setup.py --detect first.")
    cfg = swlib.load_config()
    enabled = swlib.enabled_roles(cfg)
    roles = list(a.repin) if a.repin else list(enabled)
    unknown = [role for role in roles if role not in swlib.ROLES]
    if unknown:
        sys.exit("second-wind: no such role: %s. Roles are %s."
                 % (", ".join(unknown), ", ".join(swlib.ROLES)))
    not_enabled = [role for role in roles if role not in enabled]
    for role in not_enabled:
        print("  %s is not enabled, skipping" % role)
    changed, skipped_stale = [], []
    for role in roles:
        if role not in enabled:
            continue
        state = swlib.freshness(role, cfg=cfg)
        if state not in ("fresh", "stale") or swlib.status_kind(role) not in ("ok", "none"):
            skipped_stale.append(role)
            continue
        usage = swlib.load_usage(role)
        block = dict(cfg.get(role) or {})
        fields = ("account", "plan") if role in swlib.CODEX_ROLES else ("account",)
        for field in fields:
            observed = str(usage.get(field) or "").strip()
            if not observed or observed.lower() == "unknown":
                continue
            current = str(block.get(field) or "").strip()
            if current.lower() != observed.lower():
                changed.append("%s %s: %s -> %s"
                               % (role, field, current or "unknown", observed))
                block[field] = observed
        cfg[role] = block
    for role in skipped_stale:
        print("  %s has no current reading, skipping. Refresh it first: "
              "usage-refresh.sh --force --only %s" % (role, role))
    if not changed:
        print("Nothing to repin. Every role checked already matches its "
              "current reading.")
        return
    swlib.backup_once(config_file())
    swlib.write_json_atomic(config_file(), cfg)
    swlib.field_note("repin", cfg=cfg, changed=changed)
    print("Repinned %s:" % tilde(config_file()))
    for line in changed:
        print("  %s" % line)
    print("Rerun  setup.py --check  to confirm the drift is gone.")


# ---------------------------------------------------------------- uninstall


def cmd_usage_panel(on):
    """Switch the pop-up alone, without rewriting the rest of the config the
    way --write does."""
    if not swlib.is_configured():
        print("NOT SET UP. Run: setup.py --detect")
        return 1
    cfg = swlib.load_config()
    if not (cfg.get("primary") or {}).get("config_dir"):
        print("The usage pop-up needs a primary Claude Code profile. Run setup.py --detect first.")
        return 1
    data, path = read_settings(cfg["primary"]["config_dir"])
    if data is None:
        print("Could not read %s. Fix it and run this again." % tilde(path))
        return 1
    swlib.backup_once(path)
    set_usage_panel(data, on)
    swlib.write_json_atomic(path, data, mode=0o600)
    cfg.setdefault("refresh", {})["usage_panel"] = on
    swlib.write_json_atomic(swlib.config_path(), cfg)
    print("Usage pop-up %s. It %s in Claude Code sessions started from now on."
          % ("on" if on else "off", "shows" if on else "no longer loads"))
    return 0


def cmd_uninstall():
    if not swlib.is_configured():
        print("Nothing to uninstall.")
        return
    cfg = swlib.load_config()
    for role in ("primary", "secondary", "reader"):
        folder = (cfg.get(role) or {}).get("config_dir")
        if not folder or not os.path.isdir(expand(folder)):
            continue
        if merge_settings(folder, model_picker=False, usage_panel=False) is False:
            print("  ! could not clean %s. Edit it by hand."
                  % tilde(settings_path(folder)))
        else:
            print("  %s cleaned: our hooks and status line removed, and our "
                  "modelPicker key if it was there" % folder)
    mode = swlib.mode_path()
    if os.path.exists(mode):
        try:
            os.unlink(mode)
            print("  routing override %s removed" % tilde(mode))
        except OSError:
            print("  ! could not remove %s. Delete it by hand." % tilde(mode))
    routes = swlib.routes_dir()
    if os.path.isdir(routes):
        try:
            shutil.rmtree(routes)
            print("  per-session routes %s removed" % tilde(routes))
        except OSError:
            print("  ! could not remove %s. Delete it by hand." % tilde(routes))
    mirror = swlib.runtime_dir()
    if os.path.isdir(mirror):
        try:
            shutil.rmtree(mirror)
            print("  runtime mirror %s removed" % tilde(mirror))
        except OSError:
            print("  ! could not remove %s. Delete it by hand." % tilde(mirror))
    if in_temp_home():
        print("  launchd left alone: SW_HOME points at a temporary directory")
    else:
        print("  %s" % launchd_remove())
        print("  %s" % bridge_remove())
    print("Accounts and logins were not touched.")
    folder = expand((cfg.get("refresh") or {}).get("workdir", "")) or workdir_path()
    print("The workdir trust entries are left in place, because removing them "
          "would edit files a running client may be writing:")
    print("  each Claude profile's .claude.json, under \"projects\": delete the "
          "\"%s\" entry" % tilde(folder))
    # Every Codex directory the config ever named, enabled or not: a role turned
    # off later still has the trust block setup wrote for it.
    for path in sorted({codex_config_path(swlib.codex_home(role, cfg))
                        for role in swlib.CODEX_ROLES
                        if (cfg.get(role) or {}).get("config_dir")
                        or (cfg.get(role) or {}).get("enabled")}):
        print("  %s: delete the [projects.\"%s\"] block" % (tilde(path), folder))
    print("Config and logs are still at %s; delete that folder to finish."
          % tilde(sw_home()))


# ---------------------------------------------------------------- main


def build_parser():
    """Separated from main so a test can parse a real command line rather than
    hand-building a namespace and missing the defaults being tested."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--detect", action="store_true",
                    help="print installed workers, Claude profiles, client "
                         "versions and existing config as JSON")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--accounts", action="store_true",
                    help="show every account sorted by current usage headroom")
    ap.add_argument("--card", action="store_true",
                    help="print the usage panel, to be reproduced verbatim")
    ap.add_argument("--live", action="store_true",
                    help="with --accounts, run the readers first")
    ap.add_argument("--verify", nargs="*", metavar="ROLE", default=None,
                    help="read each panel live and print it beside the figures "
                         "taken from it. Name roles to verify only those.")
    ap.add_argument("--check", action="store_true",
                    help="say whether second-wind is actually wired up")
    ap.add_argument("--repin", nargs="*", metavar="ROLE", default=None,
                    help="update the pinned account/plan for roles whose current "
                         "reading no longer matches the config (every enabled role "
                         "if none named), after an upgrade, downgrade or workspace "
                         "switch. Touches only those two fields; unlike --write, it "
                         "never changes which workers are on")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--primary")
    ap.add_argument("--secondary")
    ap.add_argument("--primary-label", default=None,
                    help="what the session brief, the picker rows and the guard "
                         "call the primary account. Free text. Carried over on a "
                         "rerun that does not pass it.")
    ap.add_argument("--secondary-label", default=None,
                    help="the same for the second Claude account.")
    ap.add_argument("--reader",
                    help="a third Claude profile used only to read the primary's "
                         "usage, so a background reader never shares the desktop "
                         "app's credential")
    ap.add_argument("--level", choices=sorted(LEVELS))
    # Each worker is off unless it is asked for by name. The old default was
    # auto, which enabled anything installed and signed in, so a config written
    # for one worker quietly turned on two more and spent subscriptions nobody
    # had mentioned. auto is still accepted, because the wizard offers it and
    # someone may want it, but it has to be typed.
    worker_help = ("on to use it, off to leave it out, auto to use it when it "
                   "is installed and signed in (default off)")
    ap.add_argument("--codex", choices=["auto", "on", "off"], default="off",
                    help=worker_help)
    ap.add_argument("--codex2", choices=["auto", "on", "off"], default="off",
                    help="a second Codex sign-in, in its own CODEX_HOME; " + worker_help)
    # Both default to None so a rerun carries the previous directory forward.
    ap.add_argument("--codex-dir", default=None,
                    help="CODEX_HOME for the first Codex role (default ~/.codex, "
                         "the directory the desktop app also writes)")
    ap.add_argument("--codex2-dir", default=None,
                    help="CODEX_HOME for the second Codex role, required with "
                         "--codex2 on, for example ~/.codex-personal")
    ap.add_argument("--codex3", choices=["auto", "on", "off"], default="off",
                    help="a third Codex sign-in, in its own CODEX_HOME; " + worker_help)
    ap.add_argument("--codex3-dir", default=None,
                    help="CODEX_HOME for the third Codex role, required with --codex3 on")
    for role in swlib.CODEX_ROLES:
        ap.add_argument("--%s-label" % role, default=None,
                        help="what the panel calls this Codex sign-in, for example "
                             "\"Codex work\" (carried forward on a rerun)")
    ap.add_argument("--codex-full-access", choices=["on", "off"], default=None,
                    help="let every Codex role run unsandboxed in work mode "
                         "(default off, retained individually for unchanged profiles)")
    ap.add_argument("--grok", choices=["auto", "on", "off"], default="off",
                    help=worker_help)
    ap.add_argument("--cursor", choices=["auto", "on", "off"], default="off",
                    help=worker_help)
    # These five default to None so --write can tell "not passed" from "passed
    # the same value as last time", and carry the previous config forward.
    ap.add_argument("--five-hour", type=int, default=None)
    ap.add_argument("--seven-day", type=int, default=None)
    ap.add_argument("--refresh-minutes", type=int, default=None)
    ap.add_argument("--model-picker", choices=["on", "off"], default=None)
    ap.add_argument("--usage-panel", choices=["on", "off"], default=None,
                    help="the usage pop-up above the prompt (default on); given "
                         "without --write it switches the pop-up alone")
    ap.add_argument("--picker-routes", default=None,
                    help="comma-separated routing ids to add to the model "
                         "picker, such as second-wind/codex/gpt-6.1-sol/high")
    ap.add_argument("--picker-models", default=None,
                    help="model and effort rows the /second-wind picker offers "
                         "per worker, as worker=model/effort,... for example "
                         "codex=gpt-6.1-sol/high,codex=gpt-6.1-sol/medium")
    ap.add_argument("--field-notes", choices=["on", "off"], default=None,
                    help="keep a diary for a test round: setup steps, reader "
                         "outcomes, routes and handovers, and your own notes. "
                         "Process only, never a prompt, a reply, a path or an "
                         "address (carried forward on a rerun)")
    ap.add_argument("--note", metavar="TEXT", default=None,
                    help="add a line to the field notes: something you had to do, "
                         "change or work around")
    ap.add_argument("--field-report", action="store_true",
                    help="write the redacted test report to send back, same as "
                         "report.py 30 --share")
    ap.add_argument("--no-launchd", action="store_true",
                    help="do not install the scheduled refresh agent")
    ap.add_argument("--timeout", type=int, default=None,
                    help="seconds before a delegated call is killed (default 600)")
    ap.add_argument("--force", action="store_true",
                    help="write the config even if a profile is not signed in")
    return ap


def cmd_note(text):
    """A line from the person: what they had to do, change or get around."""
    cfg = swlib.load_config()
    if not swlib.field_notes_enabled(cfg):
        print("Field notes are off. Turn them on with:  setup.py --write ... "
              "--field-notes on")
        return 1
    if not text.strip():
        print("Nothing to note.")
        return 1
    if swlib.field_note("note", cfg=cfg, text=text.strip()):
        print("Noted. It goes into the report as written, so keep it about the "
              "process rather than the work.")
        return 0
    print("Could not write the note.")
    return 1


def cmd_field_report():
    script = os.path.join(HERE, "report.py")
    done = subprocess.run([sys.executable, script, "30", "--share"],
                          capture_output=True, text=True)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    if done.returncode == 0 and done.stdout.strip():
        print("Read it before sending it. It carries no prompts, replies, paths or "
              "addresses, but your own --note lines are in it as you wrote them.")
    return done.returncode


SETUP_COMMANDS = ("detect", "write", "check", "uninstall")


def recorded_args(argv):
    """The setup command line as the diary keeps it; the rule lives in
    swlib.safe_args so the report and the tests read the same one."""
    return swlib.safe_args(argv)


def main():
    ap = build_parser()
    a = ap.parse_args()
    if a.note is not None:
        if any(getattr(a, name) for name in SETUP_COMMANDS + ("accounts", "card", "show")) \
                or a.repin is not None:
            # Otherwise the note is written and the other command silently is not.
            sys.exit("second-wind: --note is a command of its own. Run it on its "
                     "own line.")
        return cmd_note(a.note)
    if a.field_report:
        return cmd_field_report()
    command = next((name for name in SETUP_COMMANDS if getattr(a, name)), None)
    try:
        result = dispatch(a, ap)
    except OSError as exc:
        sys.exit("second-wind: %s" % exc)
    if command:
        # After the command, so a --write that turns the diary on records itself.
        swlib.field_note("setup", command=command, args=recorded_args(sys.argv[1:]),
                         result=0 if result in (None, 0) else result)
    return result


def dispatch(a, ap):
    if a.detect:
        return cmd_detect()
    if a.accounts:
        return cmd_accounts(a)
    if a.card:
        return cmd_card()
    if a.verify is not None:
        return cmd_verify(a.verify)
    if a.check:
        return cmd_check()
    if a.repin is not None:
        with swlib.config_lock():
            return cmd_repin(a)
    if a.show:
        return cmd_show()
    if a.uninstall:
        return cmd_uninstall()
    if a.usage_panel and not a.write:
        with swlib.config_lock():
            return cmd_usage_panel(a.usage_panel == "on")
    if a.write:
        if not a.primary:
            sys.exit("second-wind: --write needs --primary")
        if not a.level:
            sys.exit("second-wind: --write needs --level reviewer, worker or relief")
        return cmd_write(a)
    ap.print_help()


if __name__ == "__main__":
    sys.exit(main())
