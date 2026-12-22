#!/usr/bin/env python3
"""Sign an account in again, doing every part of it a program can.

  login.py                 every account the readers found signed out
  login.py cursor codex2   these roles
  login.py cursor --switch sign the role out first: the wrong account was in
  login.py cursor --keep   accept the account that is signed in now
  login.py --print         the steps only; nothing is started

For each account it runs the client's own sign-in command against that
account's own folder, which opens the vendor's page in the browser. One step
is a person's and is said so in capitals: approving the sign-in on that page,
as the right account. Then it reads the account's usage again, which is the
only proof that the sign-in works and whose it is, and reports either the
account now signed in or what went wrong.

Nothing it prints for the person holds a command. When there is a choice to
make, at a terminal it asks and acts on the answer; run by an assistant, it
ends with a BUTTONS block the assistant offers as buttons and runs itself.

It runs official clients only and never reads, moves or stores a credential.

Exit: 0 every account asked for is signed in, 1 one or more are not,
2 the command line was wrong.
"""
import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import swlib  # noqa: E402
import health  # noqa: E402

DEFAULT_WAIT = 300


def signed_out(cfg, now=None):
    """Roles the readers found signed out, in the config's own order."""
    labels = {swlib.role_label(role, cfg): role for role in swlib.enabled_roles(cfg)}
    found = []
    for item in health.findings(cfg, now, deep=False):
        role = labels.get(item.get("who"))
        if item.get("code") == "login" and "account" not in item and role and role not in found:
            found.append(role)
    return found


def steps(role, cfg):
    """What will happen, numbered, with the person's own step marked."""
    step = health.login_command(role, cfg)
    label = swlib.role_label(role, cfg)
    who = step["account"] or "the account this role is for"
    return [
        "%s: signing in again." % label,
        "  1. Done for you: the sign-in page opens in your browser.",
        "  2. YOU: on that page, approve the sign-in as %s." % who,
        "     The page signs in whichever account the browser already holds, so if it",
        "     shows another account, switch the browser to %s first." % who,
        "     If no page opens, a link is printed here: open it in that browser.",
        "  3. Done for you: the usage is read again to prove the sign-in and whose it is.",
    ]


def run_client(step, wait, argv=None):
    """The client's own sign-in, on this terminal. Returns 'done', 'timeout',
    'missing' or 'failed N'."""
    binary = shutil.which(step["argv"][0])
    if not binary:
        return "missing"
    env = swlib.client_env()
    env.update(step["env"])
    try:
        child = subprocess.Popen([binary] + (argv or step["argv"])[1:], env=env)
    except OSError:
        return "missing"
    try:
        code = child.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        return "timeout"
    except KeyboardInterrupt:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        return "failed 130"
    return "done" if code == 0 else "failed %d" % code


def read_again(role):
    """One forced reading of this role, by the same reader the timer uses."""
    try:
        subprocess.run(["sh", os.path.join(HERE, "usage-refresh.sh"), "--force", "--only", role],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240)
    except (OSError, subprocess.TimeoutExpired):
        pass


AGAIN = ("Try again", [])


def reading_version(role):
    try:
        info = os.stat(swlib.usage_path(role))
        return info.st_ino, info.st_mtime_ns, info.st_size
    except OSError:
        return None


def verdict(role, cfg, step):
    """(signed in, lines, choices) from the reading taken after the sign-in.
    A choice is a button's label and the arguments that carry it out."""
    label = swlib.role_label(role, cfg)
    swlib.settle_plans(cfg)
    usage = swlib.load_usage(role)
    seen, wanted = swlib._known(usage.get("account")), step["account"]
    kind = swlib.status_kind(role)
    state = swlib.freshness(role, cfg=cfg)
    if kind == "login":
        return False, ["%s is still signed out: the sign-in was not completed." % label], [AGAIN]
    if kind not in ("ok", "none") or state not in ("fresh", "stale") or (wanted and not seen):
        message = health.said(swlib.status(role)) if kind not in ("ok", "none") else ""
        return False, ["%s could not verify the sign-in. %s" % (label, message or "No current identity reading.")], []
    keep = ("Keep %s" % (seen or "it"), ["--keep"])
    if seen and wanted and seen.lower() != wanted.lower():
        return False, [
            "%s is signed in as %s, not %s: the browser was on the other account." % (label, seen, wanted),
            "  To change it, switch the browser to %s, then choose Switch account." % wanted,
            "  If %s is right, choose to keep it." % seen], [("Switch account", ["--switch"]), keep]
    drift = swlib.identity_drift(role, cfg)
    if drift:
        return False, ["%s: %s." % (label, drift),
                       "  If that is right, choose to keep it."], [keep]
    who = " as %s" % seen if seen else ""
    plan = swlib._known(usage.get("plan"))
    return True, ["%s is signed in%s%s. Its usage reads again."
                  % (label, who, ", plan %s" % plan if plan else "")], []


def sign_in(role, cfg, wait):
    """(signed in, choices)."""
    step = health.login_command(role, cfg)
    label = swlib.role_label(role, cfg)
    print("\n".join(steps(role, cfg)))
    sys.stdout.flush()
    outcome = run_client(step, wait)
    if outcome == "missing":
        print("%s: its client is not installed here, so nothing was started. It has to be "
              "installed before this account can be signed in." % label)
        return False, []
    if outcome == "timeout":
        print("%s: not finished. Nobody approved the sign-in within %d seconds, so it was "
              "stopped." % (label, wait))
        return False, [AGAIN]
    if outcome != "done":
        print("%s: the client's own sign-in stopped with an error (exit %s). What it said "
              "is above." % (label, outcome.split()[1]))
        return False, [AGAIN]
    before = reading_version(role)
    read_again(role)
    if reading_version(role) == before and swlib.status_kind(role) in ("ok", "none"):
        print("%s could not verify the new sign-in. No new usage reading arrived." % label)
        return False, []
    ok, lines, choices = verdict(role, cfg, step)
    print("\n".join(lines))
    return ok, choices


def switch(role, cfg, wait):
    """Sign the role out, then in: the browser held the wrong account."""
    step = health.login_command(role, cfg)
    run_client(step, 60, health.LOGOUT_ARGV[step["client"]])
    return sign_in(role, cfg, wait)


def keep(role, cfg):
    """Accept the account, and for Codex the plan, that is signed in now."""
    label = swlib.role_label(role, cfg)
    if (swlib.freshness(role, cfg=cfg) not in ("fresh", "stale") or
            swlib.status_kind(role) not in ("ok", "none") or
            not swlib._known(swlib.load_usage(role).get("account"))):
        print("%s needs a current reading before accepting the signed-in account." % label)
        return False, []
    try:
        subprocess.run([sys.executable, os.path.join(HERE, "setup.py"), "--repin", role],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
    except (OSError, subprocess.SubprocessError):
        print("%s could not save the change. Check the current sign-in again." % label)
        return False, []
    cfg = swlib.load_config()
    if swlib.identity_drift(role, cfg):
        print("%s: could not be accepted, because it has no current reading. It is read "
              "again within a few minutes." % label)
        return False, []
    profile = cfg.get(role) or {}
    seen, plan = swlib._known(profile.get("account")), swlib._known(profile.get("plan"))
    print("%s is accepted%s%s. Jobs can go to it again."
          % (label, " as %s" % seen if seen else "", ", plan %s" % plan if plan else ""))
    return True, []


def offer(role, cfg, choices, wait):
    """Put the choices to whoever is there. Returns True when one was taken
    here and it worked."""
    if not choices:
        return False
    command = "%s %s" % (health.script("login.py"), role)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("BUTTONS for the assistant: offer these to the person as buttons, with a "
              "'Not now', and run the one they choose yourself. Never show them a command.")
        for label, extra in choices:
            print("  [%s] %s" % (label, " ".join([command] + extra)))
        return False
    for number, (label, _) in enumerate(choices, 1):
        print("  %d. %s" % (number, label))
    try:
        answer = input("Type a number, or press Enter to leave it: ").strip()
    except (EOFError, KeyboardInterrupt):
        return False
    if not answer.isdigit() or not 1 <= int(answer) <= len(choices):
        return False
    return act(role, cfg, choices[int(answer) - 1][1], wait)


def act(role, cfg, extra, wait):
    if "--keep" in extra:
        ok, choices = keep(role, cfg)
    elif "--switch" in extra:
        ok, choices = switch(role, cfg, wait)
    else:
        ok, choices = sign_in(role, cfg, wait)
    return ok or offer(role, cfg, choices, wait)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("roles", nargs="*", metavar="ROLE",
                    help="roles to sign in; every signed-out one when none is named")
    ap.add_argument("--print", dest="print_only", action="store_true",
                    help="show the steps and start nothing")
    ap.add_argument("--switch", action="store_true",
                    help="sign each role out first, then in")
    ap.add_argument("--keep", action="store_true",
                    help="accept the account that is signed in now")
    ap.add_argument("--wait", type=int, default=DEFAULT_WAIT, metavar="SECONDS",
                    help="how long to wait for the sign-in to be approved (default %d)" % DEFAULT_WAIT)
    a = ap.parse_args(argv)
    cfg = swlib.load_config()
    if not cfg:
        print("Second Wind is not set up yet. Ask your assistant to set up Second Wind.")
        return 2
    roles = list(dict.fromkeys(a.roles)) or signed_out(cfg)
    unknown = [role for role in roles
               if role not in swlib.enabled_roles(cfg) or not health.login_command(role, cfg)]
    if unknown:
        print("second-wind: no such account here: %s. Accounts are %s."
              % (", ".join(unknown), ", ".join(swlib.enabled_roles(cfg))))
        return 2
    if not roles:
        print("Nothing is signed out.")
        return 0
    if a.print_only:
        for role in roles:
            print("\n".join(steps(role, cfg)))
        return 0
    extra = ["--keep"] if a.keep else ["--switch"] if a.switch else []
    results = [act(role, cfg, extra, max(1, a.wait)) for role in roles]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
