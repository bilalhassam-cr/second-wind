#!/usr/bin/env python3
"""Check for a newer Second Wind and install it.

    update.py            show what is new, ask, then update every install
    update.py --check    only say whether an update exists
    update.py --yes      update without asking

It updates from the checkout the skill was installed from, with git and
nothing else: a fetch, then a fast-forward only. A checkout with local changes
or on a branch with no upstream is left alone and the reason is given. A copied
install is then reinstalled from the checkout, and the copy it replaces is kept
once under ~/.second-wind/backups. Sign-ins, config and history are not touched.
"""
import argparse
import hashlib
import json
import os
import tempfile
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib  # noqa: E402

# Where a copied install with no checkout left gets its source from.
REPOSITORY = "https://github.com/bilalhassam-cr/second-wind"
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Stop(Exception):
    """A reason the update cannot go ahead, worded for the user."""


def record_path():
    return os.path.join(swlib.sw_home(), "install.json")


def check_path():
    return os.path.join(swlib.sw_home(), "update-check.json")


def read_record():
    try:
        with open(record_path()) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def git(root, *args, timeout=60):
    """(exit code, stdout, stderr) for one git command in the checkout."""
    try:
        done = subprocess.run(["git", "-C", root, *args], capture_output=True, text=True,
                              timeout=timeout, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except FileNotFoundError:
        raise Stop("git is not installed, and updating needs it.")
    except subprocess.SubprocessError:
        return 124, "", "git timed out"
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def toplevel(folder):
    if not folder or not os.path.isdir(folder):
        return ""
    code, out, _ = git(folder, "rev-parse", "--show-toplevel")
    return out if code == 0 and all(os.path.isfile(os.path.join(out, name)) for name in (
        "install.py", "second-wind/SKILL.md", "second-wind/scripts/second_wind.py")) else ""


def find_source(record=None, clone=False):
    """The checkout to update from: the one this skill is linked to, the one
    the installer recorded, or a clone kept in the state folder for a copied
    install whose checkout has gone."""
    record = read_record() if record is None else record
    for folder in (os.path.realpath(SKILL_DIR), record.get("source") or "",
                   os.path.join(swlib.sw_home(), "source")):
        top = toplevel(folder)
        if top:
            return top
    if not clone:
        raise Stop("the checkout this was installed from is gone. Run update.py without "
                   "--check to fetch a fresh one into ~/.second-wind/source.")
    target = os.path.join(swlib.sw_home(), "source")
    url = record.get("url") or REPOSITORY
    if not isinstance(url, str) or url.startswith("-"):
        raise Stop("The recorded repository address is invalid.")
    if os.path.islink(target) or os.path.lexists(os.path.join(target, ".git")):
        raise Stop("The source location is a link or a different checkout. It was left alone.")
    os.makedirs(swlib.sw_home(), mode=0o700, exist_ok=True)
    # Validate a new clone before touching an existing directory. A directory
    # with that name may hold unsaved files from an earlier recovery.
    with tempfile.TemporaryDirectory(prefix=".fetch-", dir=swlib.sw_home()) as stage:
        try:
            done = subprocess.run(["git", "clone", "--quiet", "--", url, stage], capture_output=True,
                                  text=True, timeout=300, env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        except FileNotFoundError:
            raise Stop("git is not installed, and updating needs it.")
        except subprocess.SubprocessError:
            raise Stop("Fetching the checkout timed out. The previous source was left alone.")
        if done.returncode or not toplevel(stage):
            raise Stop("Could not fetch a valid Second Wind checkout. The previous source was left alone.")
        backup = None
        if os.path.lexists(target):
            folder = os.path.join(swlib.sw_home(), "backups")
            os.makedirs(folder, mode=0o700, exist_ok=True)
            backup = os.path.join(folder, "source-before-update-%d" % time.time_ns())
            os.rename(target, backup)
        try:
            os.rename(stage, target)
        except OSError:
            if backup:
                os.rename(backup, target)
            raise
    if backup:
        print("Kept the previous source at %s." % swlib.tilde(backup))
    return target


def state(source, fetch=True):
    """What the checkout is behind by: ``{behind, subjects, upstream, version}``."""
    code, upstream, _ = git(source, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if code:
        code, branch, _ = git(source, "rev-parse", "--abbrev-ref", "HEAD")
        raise Stop("%s is on %s, which follows no remote branch, so there is nothing to "
                   "update from. Switch to main to update." % (swlib.tilde(source), branch or "a detached commit"))
    if fetch:
        code, _, err = git(source, "fetch", "--quiet", upstream.split("/", 1)[0], timeout=120)
        if code:
            raise Stop("could not reach the repository: %s" % (err[-200:] or "no reason given"))
    code, count, _ = git(source, "rev-list", "--count", "HEAD..@{u}")
    if code or not count.isdigit():
        raise Stop("Cannot compare this checkout with its upstream. No changes made.")
    _, subjects, _ = git(source, "log", "--format=%s", "--max-count=12", "HEAD..@{u}")
    return {"behind": int(count or 0), "subjects": subjects.splitlines(), "upstream": upstream}


def save_check(behind, error=""):
    """Record the answer for the health report. A check that could not reach
    the repository says nothing about it, so it keeps the last known count:
    an update found yesterday is still there when today starts offline."""
    try:
        if behind is None:
            try:
                with open(check_path()) as handle:
                    behind = int(json.load(handle).get("behind") or 0)
            except Exception:
                behind = 0
        swlib.write_json_atomic(check_path(), {"checked_at": int(time.time()),
                                               "behind": behind, "error": error})
    except Exception:
        pass


def digest(skill):
    """Include instructions, plugin assets and agent metadata, as well as code."""
    found = hashlib.sha256()
    names = []
    for folder, directories, files in os.walk(skill):
        directories[:] = [name for name in directories
                          if name not in ("__pycache__", ".git", "node_modules")]
        names.extend(os.path.join(folder, name) for name in files
                     if not name.endswith(".pyc") and name not in (".DS_Store", ".env"))
    for path in sorted(names):
        try:
            found.update(os.path.relpath(path, skill).encode() + b"\0")
            if os.path.islink(path):
                found.update(os.readlink(path).encode())
            elif os.path.isfile(path):
                with open(path, "rb") as handle:
                    for block in iter(lambda: handle.read(65536), b""):
                        found.update(block)
        except OSError:
            continue
    return found.hexdigest()


def known_installs(source, record):
    """Every install on this machine as ``{harness: {path, link}}``: what the
    installer recorded, and for an install older than the record, the default
    skill folders and this one."""
    entries = record.get("installs")
    installs = {name: row for name, row in (entries.items() if isinstance(entries, dict) else ())
                if name in ("codex", "claude") and isinstance(row, dict)
                and isinstance(row.get("path"), str) and os.path.isabs(row["path"])
                and os.path.basename(row["path"]) == "second-wind"}
    codex_home = os.environ.get("CODEX_HOME") or os.path.join(swlib.HOME, ".codex")
    paths = [os.path.join(home, "skills", "second-wind") for home in (
        os.path.join(swlib.HOME, ".agents"), codex_home, os.path.join(swlib.HOME, ".codex"))]
    if os.environ.get("CODEX_HOME"):
        paths.insert(0, paths[1])
    defaults = {"claude": os.path.join(swlib.HOME, ".claude", "skills", "second-wind"),
                "codex": next((path for path in paths if os.path.isfile(os.path.join(path, "SKILL.md"))),
                              paths[0])}
    recorded = {os.path.realpath(entry.get("path") or "") for entry in installs.values()}
    if os.path.realpath(SKILL_DIR) not in recorded | {os.path.realpath(path) for path in defaults.values()}:
        if SKILL_DIR in paths:
            defaults["codex"] = SKILL_DIR
        elif os.path.realpath(SKILL_DIR) != os.path.realpath(os.path.join(source, "second-wind")):
            defaults["custom"] = SKILL_DIR  # a skills folder given to the installer by hand
    inside = os.path.realpath(os.path.join(source, "second-wind"))
    for harness, path in defaults.items():
        if harness in installs or not os.path.isfile(os.path.join(path, "scripts", "second_wind.py")):
            continue
        installs[harness] = {"path": path,
                             "link": os.path.islink(path) or os.path.realpath(path) == inside}
    return installs


def stale_copies(source, record):
    """The copied installs whose contents differ from the checkout's. A copy
    falls behind when a reinstall was cut short, when the checkout was pulled
    by hand, or when the checkout is a fresh clone: none of which shows as
    the checkout being behind its remote."""
    current = digest(os.path.join(source, "second-wind"))
    return sorted(harness for harness, entry in known_installs(source, record).items()
                  if not entry.get("link") and not os.path.islink(entry.get("path") or "")
                  and os.path.isdir(entry.get("path") or "")
                  and digest(entry["path"]) != current)


def installed_version():
    try:
        with open(os.path.join(SKILL_DIR, "VERSION")) as handle:
            return handle.read().strip()
    except OSError:
        return "unknown"


def reinstall(source, record):
    """Let the incoming installer handle links, copies, launcher and readers.

    The running module belongs to the previous version. Its list of reader
    files can already be obsolete by the time the checkout fast-forwards.
    """
    targets, lines = {}, []
    skill = os.path.realpath(os.path.join(source, "second-wind"))
    for harness, entry in sorted(known_installs(source, record).items()):
        path = entry["path"]
        if os.path.islink(path):
            if os.path.realpath(path) != skill:
                raise Stop("%s points to another checkout. Check the install paths before updating."
                           % swlib.tilde(path))
            lines.append("%s is linked to the checkout." % swlib.tilde(path))
        elif entry.get("link"):
            if os.path.realpath(path) == skill:
                continue  # Never copy the source directory into itself.
            raise Stop("%s is no longer the recorded link. Check the install paths." % swlib.tilde(path))
        key = "codex" if harness == "codex" else "claude"
        if key in targets:
            raise Stop("Several installs use the same host. Update each explicitly with install.sh.")
        targets[key] = os.path.dirname(path)
    if not targets:
        return lines
    flag = "--both" if len(targets) == 2 else "--" + next(iter(targets))
    command = [sys.executable, os.path.join(source, "install.py"), flag, "--quiet"]
    for key, parent in sorted(targets.items()):
        command.extend(["--" + key + "-dir", parent])
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise Stop("the new version was fetched but the installer could not finish: %s"
                   % done.stderr.strip()[-300:])
    lines.extend(done.stdout.strip().splitlines())
    if done.stderr.strip():
        lines.append(done.stderr.strip())
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="only say whether an update exists")
    ap.add_argument("--yes", action="store_true", help="update without asking")
    ap.add_argument("--quiet", action="store_true",
                    help="with --check: print nothing, only record the answer for the health report")
    a = ap.parse_args(argv)
    record = read_record()
    if a.quiet:
        a.check = True
    try:
        source = find_source(record, clone=not a.check)
        found = state(source)
    except (Stop, OSError) as stop:
        save_check(None, str(stop))
        if not a.quiet:
            print("second-wind: %s" % stop, file=sys.stderr)
        return 0 if a.quiet else 2
    stale = stale_copies(source, record)
    gaps = swlib.install_gaps()
    save_check(found["behind"] or len(stale) or int(bool(gaps)))
    if a.quiet:
        return 0
    if not found["behind"] and not stale and not gaps:
        print("Second Wind %s is up to date." % installed_version())
        return 0
    if found["behind"]:
        print("Second Wind %s: %d update%s available from %s." % (
            installed_version(), found["behind"], "" if found["behind"] == 1 else "s", found["upstream"]))
        for subject in found["subjects"]:
            print("  - %s" % subject)
        if found["behind"] > len(found["subjects"]):
            print("  and %d more" % (found["behind"] - len(found["subjects"])))
    if stale:
        print("The installed copy for %s is older than its checkout at %s and will be reinstalled."
              % (" and ".join(stale), swlib.tilde(source)))
    if gaps:
        print("The install is missing %s. Reinstall to complete the upgrade." % " and ".join(gaps))
    if a.check:
        print('Install with: python3 "%s"' % os.path.abspath(__file__))
        return 0
    try:
        code, dirty, _ = git(source, "status", "--porcelain", "--untracked-files=normal")
        if code:
            raise Stop("Cannot verify the checkout. It was left alone.")
        if dirty:
            raise Stop("%s has changes that are not committed, so it was left alone. Commit or "
                       "discard them, then update again." % swlib.tilde(source))
        if not a.yes:
            if not sys.stdin.isatty():
                raise Stop("pass --yes to update without a terminal.")
            if input("Update now? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing was changed.")
                return 0
        if found["behind"]:
            code, _, err = git(source, "merge", "--ff-only", "@{u}")
            if code:
                raise Stop("the checkout has commits of its own, so it cannot simply move forward: %s"
                           % (err[-200:] or "git refused"))
        for line in reinstall(source, record):
            print(line)
    except (Stop, OSError) as stop:
        print("second-wind: %s" % stop, file=sys.stderr)
        return 2
    remaining = stale_copies(source, record)
    gaps = swlib.install_gaps()
    save_check(len(remaining) or int(bool(gaps)))
    if gaps:
        print("The install is still missing %s." % " and ".join(gaps), file=sys.stderr)
        return 2
    if remaining:
        print("Some installed files still differ. Check %s." % ", ".join(remaining), file=sys.stderr)
        return 2
    print("Updated. Restart Claude Code or Codex to load it.")
    if os.path.exists(os.path.join(swlib.sw_home(), "bridge", "heartbeat.json")) and \
            os.path.exists(os.path.join(swlib.HOME, "Library", "LaunchAgents", "com.second-wind.bot-bridge.plist")):
        print('The Grok Bot worker runs its own copy. Check bridge status and grokbot doctor before restarting.')
    print('Then check it: python3 "%s"' % os.path.join(SKILL_DIR, "scripts", "health.py"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
