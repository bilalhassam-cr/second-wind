#!/usr/bin/env python3
"""SessionStart hook: put one honest usage brief in front of the session.

It runs on a new session, a resume and a fork, and stays out of the way on a
clear or a compact, where the session has already had its brief. When a reading
is missing or stale it asks the refresh wrapper for a fresh one in the
background and never waits for it, because a session must not be held up by a
usage panel.

Switch it off:  touch ~/.second-wind/no-brief
"""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import swlib  # noqa: E402

# Verbatim, and deliberately so. The wording is the contract between this hook
# and whatever renders the brief.
#
# It hands over a finished block rather than a description of one. Asking for
# "one compact card with small bars" produced a different picture every session:
# columns wandering, bar lengths drifting, 98% drawn as a full bar. The panel is
# drawn in swlib now, so the only instruction left is to reproduce it and not
# redecorate it.
INSTRUCTION = (
    "The block above is the usage panel. Print it before anything else, "
    "verbatim, every line including the header and the age footnote, as "
    "monospace text so the columns line up. Do not redraw the bars, change "
    "their width, reorder or drop rows, add colour, bold, emoji or a table "
    "around it, and do not restate the figures in prose underneath. An "
    "account can carry a second line of notes indented under its bars: keep "
    "the leading spaces exactly as given, since trimming them makes a note "
    "read as a label of its own. The bars "
    "are drawn to scale and a percentage below 100 is deliberately never a "
    "full bar. Do not offer a model or effort picker unless asked. Do not "
    "volunteer this panel again later in the session, but if usage, limits or "
    "where to route work come up again, render it again the same way, "
    "regenerated with 'python3 \"$SW/scripts/setup.py\" --card' rather than "
    "retyped from memory or redrawn in a new shape. If this message already "
    "contains a task, print the panel and then get on with the task without "
    "further preamble."
)

# A signed-out account is asked about, not only listed: the line was read past
# for seventeen days. It is asked as a button. The person is never shown a
# command or told to run one: the command is here for whoever shows the button.
LOGIN_OFFER = (
    " Some 'Needs you' lines above are fixed by a button. After the panel, ask "
    "each question below once, as a button: use your question tool that shows "
    "buttons where you have one (AskUserQuestion in Claude Code), otherwise "
    "ask it as one short question. Add a 'Not now' choice, which does nothing. "
    "Never show the person a command, a path or a terminal line, and never "
    "tell them to run anything: when they choose, you run the command "
    "yourself. A sign-in opens the vendor's page and then checks the result; "
    "tell them the one step that is theirs is approving it in the browser as "
    "the account named. Never type a password or a code for them. If the "
    "output ends with a BUTTONS block, offer those choices the same way."
)


def login_offer(asked):
    lines = [LOGIN_OFFER]
    for entry in asked:
        lines.append("Question: %s" % entry["question"])
        for button in entry["buttons"]:
            lines.append("  '%s' runs: %s" % (button["label"], button["command"]))
    return "\n".join(lines)


SOURCES = ("", "startup", "resume", "fork")


def refresh_script():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "usage-refresh.sh")


def spawn_refresh(*args):
    """Start the refresh wrapper and forget about it. Detached with its stdio
    closed, so the hook can exit while the readers are still running."""
    script = refresh_script()
    if not os.path.exists(script):
        return
    try:
        subprocess.Popen(["/bin/sh", script] + list(args),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True,
                         cwd="/")
    except Exception:
        pass


def check_for_update(cfg):
    """Once a day, ask the checkout's own remote whether it has moved on, in
    the background. The answer goes in a file the health report reads; nothing
    is installed. `"update": {"check": false}` in the config turns it off."""
    try:
        if (cfg.get("update") or {}).get("check") is False:
            return
        # Its own stamp, never the answer file: writing "no updates" there
        # before the check ran erased an update an earlier check had found.
        stamp = os.path.join(swlib.sw_home(), "update-check.stamp")
        if os.path.exists(stamp) and time.time() - os.path.getmtime(stamp) < 86400:
            return
        script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "update.py")
        if not os.path.exists(script):
            return
        swlib.write_text_atomic(stamp, "%d\n" % time.time())
        subprocess.Popen([sys.executable, script, "--check", "--quiet"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, cwd="/")
    except Exception:
        pass


def main():
    if os.environ.get("SECOND_WIND_CHILD") == "1":
        return 0
    raw = ""
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    source = str(payload.get("source") or "")
    if source not in SOURCES:
        return 0
    if os.path.exists(os.path.join(swlib.sw_home(), "no-brief")):
        return 0
    cfg = swlib.load_config()
    if not cfg:
        return 0

    if any(swlib.freshness(role, cfg=cfg) != "fresh"
           for role in swlib.enabled_roles(cfg)
           if swlib.reading_enabled(role, cfg)):
        spawn_refresh()

    swlib.settle_plans(cfg)
    lines = swlib.brief_card(cfg)
    if not lines:
        return 0
    # Where the next tasks are going, and how to change it. The route is read
    # for this session only, so a route armed in another window is not
    # announced here as though it applied.
    route = None
    try:
        route = swlib.active_route(payload.get("session_id"), cfg)
    except Exception:
        route = None
    if route:
        lines.append("Routing to %s is on for this session; /second-wind off "
                     "stops it." % route["label"])
    else:
        lines.append("Type /second-wind to pick where the next tasks run.")
    # What needs the user, with the fix: a signed-out account, a reader this
    # tool broke. Without it a fault sat behind "the last refresh failed" for
    # weeks. State files only, and never more than two lines.
    offer = ""
    try:
        import health
        needs = health.brief(cfg)
        lines.extend(needs)
        asked = health.buttons(cfg)
        if asked:
            offer = login_offer(asked)
    except Exception:
        pass
    check_for_update(cfg)
    context = "\n".join(lines) + "\n\n" + INSTRUCTION + offer
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": context,
    }}))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        # A hook that raises is a broken session. Silence beats a traceback.
        raise SystemExit(0)
