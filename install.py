#!/usr/bin/env python3
"""Install, update or remove the Second Wind skill for Claude Code, Codex or both.

    ./install.sh                 look at this machine, then ask where to install
    ./install.sh --both          no questions: --claude, --codex or --both
    ./install.sh --dry-run       say what would happen and change nothing
    ./install.sh --uninstall     remove the skill, its hooks and its background jobs

Running it again over an existing install updates that install. The copy it
replaces is kept once, under ~/.second-wind/backups, until the next install.
Installing never signs in to anything and never changes an account.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

CLIENTS = (("claude", "Claude Code"), ("codex", "Codex"), ("grok", "Grok Build"),
           ("cursor-agent", "Cursor Agent"), ("agy", "Antigravity (Gemini)"))
GEMINI_APP_AGY = "/Applications/Gemini.app/Contents/Helpers/agy"


def state_dir():
    return Path(os.environ.get("SW_HOME") or str(Path.home() / ".second-wind")).expanduser().absolute()


def record_path():
    return state_dir() / "install.json"


def read_record():
    try:
        data = json.loads(record_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def recorded(harness):
    installs = read_record().get("installs")
    entry = installs.get(harness) if isinstance(installs, dict) else None
    path = entry.get("path") if isinstance(entry, dict) else None
    if isinstance(path, str) and Path(path).is_absolute() and Path(path).name == "second-wind":
        return Path(path)
    return None


def codex_directory():
    """Prefer the user's explicit profile, then keep existing installs in place."""
    if os.environ.get("CODEX_HOME"):
        return Path(os.environ["CODEX_HOME"]).expanduser() / "skills"
    existing = recorded("codex")
    if existing and (existing.exists() or existing.is_symlink()):
        return existing.parent
    current = Path.home() / ".agents" / "skills"
    legacy = Path.home() / ".codex" / "skills"
    for folder in (current, legacy):
        path = folder / "second-wind"
        if path.exists() or path.is_symlink():
            return folder
    return legacy if (legacy / "codex-wind").exists() else current


def named_skill(path, name="second-wind"):
    try:
        text = (path / "SKILL.md").read_text()[:500]
    except (OSError, UnicodeError):
        return False
    return bool(re.search(r"^name:\s*['\"]?%s['\"]?\s*$" % re.escape(name), text, re.M))


def git(root, *args):
    """One git answer about the checkout, or an empty string. Never raises:
    a download with no git folder installs just as well."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                              text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def version(root):
    try:
        return (root / "second-wind" / "VERSION").read_text().strip()
    except OSError:
        return "unknown"


def write_record(root, harness, target, link):
    """Remember where each install came from, so `update` can find it again."""
    data = read_record()
    data["source"] = str(root)
    url = git(root, "remote", "get-url", "origin") or data.get("url") or ""
    # A checkout URL can contain HTTP credentials. Keep only its public address.
    data["url"] = re.sub(r"^(https?://)[^/]+@", r"\1", url).split("?", 1)[0]
    data["commit"] = git(root, "rev-parse", "HEAD")
    data["version"] = version(root)
    data["installed_at"] = int(time.time())
    if not isinstance(data.get("installs"), dict):
        data["installs"] = {}
    data["installs"][harness] = {"path": str(target.absolute()), "link": bool(link)}
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".install-")
    with os.fdopen(handle, "w") as out:
        json.dump(data, out, indent=2)
        out.write("\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, record_path())


def validate_destination(source, parent, harness):
    if not (source / "SKILL.md").is_file():
        raise ValueError(f"{source} has no SKILL.md")
    target = parent / source.name
    resolved = target.resolve()
    if resolved == source.resolve() and not target.is_symlink():
        raise ValueError(f'{target} is the source checkout; choose a skills directory outside it')
    if resolved == source.parent.resolve():
        raise ValueError(f'{target} contains the source checkout')
    # Refuse a skills directory inside the skill itself, including via symlinks.
    if source.resolve() in parent.resolve().parents or parent.resolve() == source.resolve():
        raise ValueError('destination is inside the source skill')
    if target.is_symlink():
        if not named_skill(target) and not (not target.exists() and recorded(harness) == target.absolute()):
            raise ValueError(f"Unrecognised link at {target}. Choose another skills directory.")
    elif target.exists() and (not named_skill(target) or (target / ".git").exists()
                              or not (target / "scripts").is_dir()):
        raise ValueError(f"Refusing to replace an unrelated folder or checkout at {target}")
    return target


def install(source, parent, link, harness=None, keep_previous=True):
    target = validate_destination(source, parent, harness)
    parent.mkdir(parents=True, exist_ok=True)
    updated = target.exists() or target.is_symlink()
    with tempfile.TemporaryDirectory(prefix='.wind-install-', dir=parent) as temporary:
        stage = Path(temporary) / source.name
        if link:
            stage.symlink_to(source, target_is_directory=True)
        else:
            shutil.copytree(source, stage, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store',
                                                                         'node_modules', '.env', '.git'))
            for item in (stage / 'scripts').rglob('*'):
                if item.is_file() and (item.suffix == '.sh' or item.name in ('setup.py', 'second_wind.py')
                                      or item.parent.name == 'hooks'):
                    item.chmod(item.stat().st_mode | 0o111)
        backup = Path(temporary) / 'previous'
        if updated:
            target.rename(backup)
        try:
            stage.rename(target)
        except OSError:
            if updated:
                backup.rename(target)
            raise
        # A copy that was replaced is kept once, so a hand edit or a bad update
        # can be got back. A link has nothing in it to keep.
        if updated and keep_previous and backup.is_dir() and not backup.is_symlink():
            kept = state_dir() / 'backups' / f'previous-install-{harness or "skill"}'
            try:
                kept.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if kept.exists() or kept.is_symlink():
                    if kept.is_symlink() or not named_skill(kept) or (kept / ".git").exists():
                        kept = kept.with_name(kept.name + "-" + str(time.time_ns()))
                    else:
                        shutil.rmtree(kept)
                shutil.move(str(backup), str(kept))
            except OSError:
                # A full disk or inaccessible backup directory must not lose
                # the previous install when TemporaryDirectory is cleaned up.
                target.rename(stage)
                backup.rename(target)
                raise
    word = 'Linked' if link else 'Updated' if updated else 'Installed'
    print(f'{word} {target}')
    return target


def look(args):
    """What is on this machine, as lines to print and the harnesses found."""
    lines, found = [], []
    for command, name in CLIENTS:
        path = shutil.which(command)
        if not path and command == "agy" and os.access(GEMINI_APP_AGY, os.X_OK):
            path = GEMINI_APP_AGY
        lines.append(f"  {'found  ' if path else 'missing'}  {name}")
    if shutil.which('claude') or args.claude_dir.parent.exists():
        found.append('claude')
    if shutil.which('codex') or (Path.home() / ".codex").exists() or (args.codex_dir / "second-wind").exists():
        found.append('codex')
    if not shutil.which('jq'):
        lines.append("  missing  jq (only the Claude Code usage panel needs it)")
    return lines, found


def launcher(skills, remove=False):
    """A stable, private CLI path. Leave the user's shell and PATH alone."""
    path = state_dir() / "bin" / "second-wind"
    if path.is_symlink():
        own = {str(skill.absolute() / "scripts" / "second_wind.py") for skill in skills}
        if os.readlink(path) not in own:
            return None
        if remove:
            path.unlink()
            return None
    elif path.exists() or remove:
        return None
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = skills[0].absolute() / "scripts" / "second_wind.py"
    with tempfile.TemporaryDirectory(prefix=".launcher-", dir=path.parent) as tmp:
        stage = Path(tmp) / path.name
        stage.symlink_to(target)
        stage.replace(path)
    return path


def refresh_existing_readers(skill):
    """Update the existing private mirror without starting a reader or timer."""
    folder = state_dir() / "runtime"
    if not (state_dir() / "config.json").is_file():
        return False
    if folder.is_symlink():
        print("Skipped a linked reader directory. Check the runtime location before refreshing.", file=sys.stderr)
        return False
    if not any((folder / name).is_file() for name in ("usage-refresh.sh", "swlib.py", "claude-usage.py")):
        return False
    result = subprocess.run([sys.executable, "-I", str(skill / "scripts/swlib.py"),
                             "--sync-runtime", str(skill)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError("The skill was installed but the private usage readers could not be updated. "
                         "Check the runtime folder and run the installer again.")
    return True


def removable(target, root):
    """Whether a folder is an installed copy of the skill and nothing more.

    Not this checkout or anything holding it, not a git checkout of any kind
    (somebody cloned the repository straight into their skills folder, and
    their work is in it), and not a folder without the skill's own SKILL.md.
    """
    here, checkout = target.resolve(), root.resolve()
    if here == checkout or here in checkout.parents or checkout in here.parents:
        return False
    if (target / '.git').exists():
        return False
    return named_skill(target) and (target / "scripts").is_dir()


def uninstall(args, root):
    """Remove the skill and everything it put on this machine except the
    config, the history and the sign-ins, which are the user's."""
    record = read_record().get("installs") or {}
    targets = {(args.directory or args.claude_dir).expanduser() / 'second-wind',
               args.codex_dir.expanduser() / 'second-wind'}
    if isinstance(record, dict):
        targets.update(path for key in record if (path := recorded(key)))
    targets.update(Path.home() / name / "skills" / "second-wind" for name in (".agents", ".codex"))
    present = sorted(target for target in targets if target.exists() or target.is_symlink())
    print("This removes:")
    for target in present:
        print(f"  {target}")
    print("  Second Wind's hooks and status line from Claude Code's settings")
    print("  its background refresh and, if it was on, the Grok Bot bridge")
    print(f"It keeps {state_dir()} (config and history) and every sign-in.")
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return
    if not args.yes:
        if not sys.stdin.isatty():
            raise ValueError('pass --yes to uninstall without a terminal')
        if input('Remove Second Wind? [y/N] ').strip().lower() not in ('y', 'yes'):
            print('Nothing was changed.')
            return
    # The settings clean-up lives in the skill. The checkout's copy is used, so
    # this works even when the installed folder has already been deleted.
    setup = root / 'second-wind' / 'scripts' / 'setup.py'
    if (state_dir() / 'config.json').exists() and setup.is_file():
        subprocess.run([sys.executable, str(setup), '--uninstall'], check=False)
    launcher(targets, remove=True)
    for target in present:
        if target.is_symlink() and (named_skill(target) or
                                    (not target.exists() and target in [recorded("claude"), recorded("codex")])):
            target.unlink()
        elif target.is_symlink():
            print(f"Left alone, unrecognised link at {target}")
            continue
        elif removable(target, root):
            shutil.rmtree(target)
        else:
            print(f'Left alone, it is not a copy this installer made: {target}')
            continue
        print(f'Removed {target}')
    try:
        record_path().unlink()
    except OSError:
        pass
    print(f"Second Wind is removed. Delete {state_dir()} yourself if you also want the history gone.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument('--claude', action='store_true', help='install Second Wind in Claude Code')
    choice.add_argument('--codex', action='store_true', help='install Second Wind in Codex')
    choice.add_argument('--both', action='store_true', help='both harnesses')
    choice.add_argument('--uninstall', action='store_true',
                        help='remove the skill, its hooks and its background jobs')
    method = parser.add_mutually_exclusive_group()
    method.add_argument('--link', dest="link", action='store_true', help='link this checkout for development')
    method.add_argument('--copy', dest="link", action='store_false', help='install a copy even over a link')
    parser.set_defaults(link=None)
    parser.add_argument('--dry-run', action='store_true', help='say what would happen and change nothing')
    parser.add_argument('--yes', action='store_true', help='answer yes to the uninstall question')
    parser.add_argument('--quiet', action='store_true', help='print only what was installed')
    previous_claude = recorded("claude")
    claude_dir = previous_claude.parent if previous_claude and previous_claude.exists() else Path.home()/'.claude/skills'
    parser.add_argument('--claude-dir', type=Path, default=claude_dir)
    parser.add_argument('--codex-dir', type=Path, default=codex_directory())
    parser.add_argument('directory', nargs='?', type=Path, help='legacy skills directory for the selected harness')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    if sys.version_info < (3, 9):
        parser.exit(2, 'install: Second Wind needs Python 3.9 or newer; this is %d.%d\n' % sys.version_info[:2])
    if args.uninstall:
        try:
            uninstall(args, root)
        except (ValueError, OSError) as exc:
            parser.exit(2, f'install: {exc}\n')
        return
    lines, found = look(args)
    chosen = args.claude or args.codex or args.both
    if not args.quiet:
        print(f'Second Wind {version(root)}')
        print('On this machine:')
        print('\n'.join(lines))
    if not chosen:
        if args.directory:
            args.claude = True
        else:
            print('Detected harnesses: ' + (', '.join(found) if found else 'none'))
            if sys.stdin.isatty():
                print('Install Second Wind in: 1 Claude Code, 2 Codex, 3 both')
                answer = input('Choose 1, 2 or 3: ').strip()
                selected = {'1': 'claude', '2': 'codex', '3': 'both'}.get(answer)
                if not selected: parser.error('choose 1, 2 or 3, or use an explicit flag')
                setattr(args, selected, True)
            elif len(found) == 1:
                setattr(args, found[0], True)
            else:
                parser.error('choose --claude, --codex or --both for a non-interactive install')
    if args.both and args.directory:
        parser.error('use --claude-dir and --codex-dir with --both')
    plan = []
    if not args.codex:
        plan.append(('claude', (args.directory or args.claude_dir).expanduser()))
    if args.codex or args.both:
        plan.append(('codex', (args.directory or args.codex_dir).expanduser()))
    try:
        targets = [validate_destination(root / 'second-wind', parent, harness) for harness, parent in plan]
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, f'install: {exc}\n')
    links = [args.link if args.link is not None else target.is_symlink() for target in targets]
    if args.dry_run:
        for target, link in zip(targets, links):
            print(f"Would {'link' if link else 'update' if target.exists() else 'install'} {target}")
        print('Dry run: nothing was changed.')
        return
    was_set_up = (state_dir() / 'config.json').exists()
    try:
        for (harness, parent), link in zip(plan, links):
            target = install(root/'second-wind', parent, link, harness)
            write_record(root, harness, target, link)
            if harness == 'codex':
                legacy = parent / 'codex-wind'
                if named_skill(legacy, 'codex-wind') and not (legacy / ".git").exists():
                    backup_root = state_dir() / 'backups'
                    backup_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                    backup = backup_root / ('codex-wind-install-' + str(time.time_ns()))
                    shutil.move(str(legacy), str(backup))
                    print(f'Archived former Codex Wind installation to {backup}')
                elif legacy.exists() or legacy.is_symlink():
                    print(f"Unrecognised former install left in place at {legacy}")
                for name in (".agents", ".codex"):
                    other = Path.home() / name / "skills" / "second-wind"
                    if other.exists() and other.resolve() != target.resolve() and named_skill(other):
                        print(f"Another Codex copy exists at {other}. Keep only the copy you intend to use.")
        other_installs = [path for key in ("claude", "codex") if (path := recorded(key))]
        cli = launcher(targets + other_installs)
        readers = refresh_existing_readers(root / "second-wind")
    except (ValueError, OSError) as exc:
        parser.exit(2, f'install: {exc}\n')
    if args.quiet:
        return
    command = shlex.quote(str(cli)) if cli else "python3 " + shlex.quote(str(targets[0] / "scripts/second_wind.py"))
    print()
    print("Restart " + " and ".join("Claude Code" if h == "claude" else "Codex" for h, _ in plan)
          + " to load Second Wind.")
    if args.both or args.codex:
        print("In Codex, select Second Wind or type $second-wind in the CLI.")
    if args.both or args.claude:
        print("In Claude Code, type /second-wind.")
    if was_set_up:
        print("Your configuration and history are in place. Check your accounts without sending a task.")
        if readers:
            print("Updated the existing usage readers. No background job was started.")
    else:
        print("Start here to connect your first account. No sign-ins, hooks or background jobs were changed.")
    print(f"  {command} start")
    if (Path.home() / ".codex-wind/config.json").is_file():
        print(f"To import Codex Wind accounts and history, run {command} migrate-codex-wind")


if __name__ == '__main__':
    main()
