#!/usr/bin/env python3
"""Read one Claude profile's limits from its own /usage panel.

The reader opens the terminal UI in the configured working directory, waits for
the prompt box, runs /usage, parses the panel and exits. It never sends a model
prompt and it never answers a dialog: a trust prompt is reported, not accepted.

  claude-usage.py [--role primary|secondary] [--config-dir ~/.claude-usage]
                  [--cwd DIR] [--out PATH] [--status PATH] [--budget 60]
                  [--dump PATH]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ptyreader  # noqa: E402
import swlib  # noqa: E402
from card_json import reset_epoch  # noqa: E402

CLIENT = "claude"
# These clients paint a dialog a word at a time, and the cleaned text keeps a
# line break wherever the cursor moved, so every marker allows any whitespace
# between its words. \s+ matches a newline; a literal space does not.
PROMPT = r"for\s+shortcuts|Try\s+\"|Ask\s+Claude"
# Claude 2.1 asks the safety question; the older wording is kept for older
# clients. A trust dialog is reported, never answered.
TRUST = (r"Yes,\s+I\s+trust\s+this\s+folder|Quick\s+safety\s+check|"
         r"Do\s+you\s+trust\s+the\s+files\s+in\s+this\s+folder")
LOGIN = (r"Login:\s*Expired|/login\s+to|please\s+(?:sign|log)\s+in|"
         r"OAuth\s+token\s+(?:has\s+)?expired|credentials\s+(?:have\s+)?expired")
USED = r"\d+%\s*used"
RIGHT = b"\x1b[C"
SETTINGS_TABS = r"\bStatus[ \t]+Config[ \t]+Usage\b"
# The Usage tab's other states. It says it is loading, and when it cannot get
# figures it says why on an "Error:" line, "Failed to load usage data" or
# "Usage endpoint is rate limited. Please try again in a moment.", above an
# "r to retry" footer. From 2.1.285 it paints the last figures it fetched at
# once, of any age, says "Refreshing" while it asks again, and either repaints
# them or says "Showing last-known usage as of 44m ago (rate limited ...)"
# above the same footer.
LOADING = r"Loading\s+usage\s+data"
UNREACHABLE = r"r\s+to\s+retry"
REFRESHING = r"Refreshing"
STALE = r"last-known\s+usage"
# A nested session inherits markers that change how the client behaves, and a
# key in the environment would bill the API instead of the plan being measured.
# The preflight and the panel drop the same list, or the two would be answering
# about different sign-ins.
ENV_DROP = ("CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_HOST_SESSION_ID", "CLAUDECODE", "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN")
# Claude's own names for the two windows second-wind reports.
FIVE_HOUR = r"Current\s+session"
SEVEN_DAY = r"Current\s+week\s+\(all\s+models\)"
# Any weekly window named after a model rather than after all of them.
MODEL_WEEK = r"Current\s+week\s+\(([^)]+)\)"
# Where one window's text stops: at the next window's heading.
NEXT_WINDOW = r"Current\s+(?:session|week)"
# The same figure as USED above, with the number captured.
USED_PCT = r"(\d+)%\s*used"
RESETS = r"Resets\s+([^\n]{1,60})"


def window(text, start):
    """One window's own text, from its label to the next window's label.

    A fixed-width slice was used here, and it reached past the window's reset
    line into the next window's. The five-hour figure then carried the week's
    reset date, cut off wherever the slice happened to end. A reset line
    belongs to exactly one window, so the boundary is the next heading.
    """
    following = re.search(NEXT_WINDOW, text[start:])
    return text[start:start + following.start()] if following else text[start:]


def read_window(text, label):
    """(percentage used, reset string) for one window, or None.

    The panel repaints while it scans local sessions, so the buffer holds
    several renders and the later ones can be half drawn. Every render is read
    and the last one carrying a figure wins.
    """
    found = None
    for hit in re.finditer(label, text):
        block = window(text, hit.end())
        used = re.search(USED_PCT, block)
        if not used:
            continue
        resets = re.search(RESETS, block)
        found = (int(used.group(1)),
                 resets.group(1).strip() if resets else None)
    return found


def parse_panel(text):
    """Pull the windows out of the panel text, by label."""
    data = {"five_hour_pct": None, "five_hour_resets": None,
            "seven_day_pct": None, "seven_day_resets": None,
            "model_weeks": {}, "plan": None, "client_version": ""}
    for key, label in (("five_hour", FIVE_HOUR), ("seven_day", SEVEN_DAY)):
        got = read_window(text, label)
        if got:
            data[key + "_pct"], data[key + "_resets"] = got
    # A weekly window named after one model, which some plans carry alongside
    # the all-models week. It is not the weekly figure and must never stand in
    # for it, so it is filed under the model's own name. It is still worth
    # having: a model week at 81% while the all-models week sits at 48% is the
    # number that decides whether to change model, and the panel dropped it.
    for hit in re.finditer(MODEL_WEEK, text):
        name = " ".join(hit.group(1).split())
        if name.lower() == "all models":
            continue
        block = window(text, hit.end())
        used = re.search(USED_PCT, block)
        if not used:
            continue
        resets = re.search(RESETS, block)
        data["model_weeks"][name] = {
            "pct": int(used.group(1)),
            "resets": resets.group(1).strip() if resets else None}
    plan = re.search(r"·\s*(Claude\s+[A-Za-z]+)", text)
    if plan:
        data["plan"] = " ".join(plan.group(1).split())
    version = re.search(r"Claude\s+Code\s+v?(\d[\w.\-]*)", text)
    if version:
        data["client_version"] = version.group(1)
    return data


def profile_candidates(role, cfg):
    """Which profiles this role's usage can be read through, best first.

    A configured reader profile exists so a background reader never shares the
    desktop app's credential, and when it is on the primary is read through it.
    The role's own directory stays on the list behind it, because a reader
    profile whose sign-in has gone must not hide a profile whose sign-in is
    fine. One hard-coded choice did exactly that, and the panel reported the
    account unreadable while a working sign-in sat one directory away.
    """
    own = (cfg.get(role) or {}).get("config_dir") or "~/.claude"
    reader = cfg.get("reader") or {}
    if role == "primary" and reader.get("enabled") and reader.get("config_dir"):
        return [reader["config_dir"], own]
    return [own]


def profile_env(config_dir):
    """The environment one profile is read under, for a subprocess.

    Setting CLAUDE_CONFIG_DIR for the default profile breaks its keychain
    lookup, so the default profile is read with the variable removed rather
    than set to its own path.
    """
    resolved = swlib.expand(config_dir)
    env = swlib.client_env()
    for name in ENV_DROP:
        env.pop(name, None)
    if resolved == os.path.join(swlib.HOME, ".claude"):
        env.pop("CLAUDE_CONFIG_DIR", None)
    else:
        env["CLAUDE_CONFIG_DIR"] = resolved
    return env


def auth_state(config_dir):
    """(signed in, address) for one profile, from the client's own answer.

    `claude auth status` prints JSON and costs about a second. Driving the
    terminal UI to learn the same thing costs a minute and then reads it off a
    dialog, which is how a signed-out profile used to spend the whole refresh
    budget before saying so. None means the client would not answer, and the
    caller then tries the panel rather than declaring a fault it cannot prove.
    """
    try:
        done = subprocess.run(["claude", "auth", "status"], capture_output=True,
                              text=True, timeout=20, env=profile_env(config_dir))
    except Exception:
        return None, None
    try:
        data = json.loads(done.stdout or "")
    except ValueError:
        return None, None
    if not isinstance(data, dict) or "loggedIn" not in data:
        return None, None
    return bool(data.get("loggedIn")), data.get("email") or None


# The desktop app keeps its sign-in to itself, so a terminal reader cannot open
# /usage for an account the app alone is signed in to. The app session can: the
# usage pop-up hands its own figures to statusline.sh every minute. Without a
# terminal sign-in that reading is the account's reading, and its age says how
# current it is. Replacing it with "run claude auth login" asked for a sign-in
# nobody needed, every time the app had been closed for a quarter of an hour.
SESSION_READS = ("OK: read inside a Claude session, which writes this account's "
                 "figures while one is open. No terminal sign-in exists for it.")


def session_reading(path):
    """Whether the reading at this path was written by a Claude session's own
    status line, the one source that needs no terminal sign-in."""
    try:
        with open(path) as handle:
            return json.load(handle).get("source") == "status line"
    except (OSError, ValueError, AttributeError):
        return False


def session_reading_is_ahead(current, record, started):
    """Whether the reading on file should stand instead of this panel's.

    Only a status-line reading written since this reader started, and only
    when its figures are at least the panel's. Written recently is not read
    recently: an idle session rewrites the figures from its own last response,
    and within one window usage only rises, so a lower figure is an older one
    however new its timestamp.
    """
    if current.get("source") != "status line":
        return False
    if (swlib.number(current.get("cached_at")) or 0) <= started:
        return False
    compared = False
    for key in ("five_hour_pct", "seven_day_pct"):
        mine, theirs = swlib.number(record.get(key)), swlib.number(current.get(key))
        if mine is None or theirs is None:
            continue
        if theirs < mine:
            return False
        compared = True
    return compared


def no_sign_in_message(dirs):
    """What to say when no profile for this role has a Claude Code sign-in.

    This is not an expired token, and the old wording called it one: it asked
    for a fresh sign-in on an account already signed in, which reads as the
    tool being broken. The Claude desktop app keeps its own credential and
    hands it to the session it starts, over a socket rather than through the
    keychain, so an account can be signed in in the app while every profile on
    disk is signed out and no separate reader can borrow it. The one thing that
    fixes it is a sign-in in the profile the reader uses, so the message is
    that command.
    """
    first = swlib.expand(dirs[0])
    shown = swlib.tilde(first)
    command = ("claude auth login" if first == os.path.join(swlib.HOME, ".claude")
               else "CLAUDE_CONFIG_DIR=%s claude auth login" % shown)
    return ("NO CLI SIGN-IN: %s has no Claude Code sign-in of its own. Being "
            "signed in to the desktop app is not enough, because the app keeps "
            "that credential to itself. Run: %s" % (shown, command))


# The picker gives human labels, not executable IDs. Accept only those
# labels. Descriptions and custom rows may contain private account details.
MODEL_LABEL = r"(?:Opus|Sonnet|Haiku|Fable) \d{1,3}(?:\.\d{1,3})?"
MODEL_ROW = re.compile(r"^\s*(?P<cursor>[❯>]?)\s*(?P<index>\d{1,3})\.\s+(?P<row>.+)$")
MODEL_HEADING = re.compile(r"(?m)^[ \t]*Select model[ \t]*$")
CANCEL_HINT = re.compile(r"\besc to cancel\b", re.I)
MORE_MODELS = re.compile(r"(?m)^[ \t]*(?:[❯>][ \t]*)?▸[ \t]+More models[ \t]*$")


def model_panel(frame):
    """Keep only the numbered picker, excluding search suggestions and notices."""
    parts = MODEL_HEADING.split(frame)
    if len(parts) != 2:
        return ""
    panel = parts[1]
    cancel = CANCEL_HINT.search(panel)
    return panel[:cancel.start()] if cancel else ""


def option_count(panel):
    return sum(1 for line in panel.splitlines() if MODEL_ROW.match(line))


def dialog(text):
    for name, pattern in (("trust", TRUST), ("login", LOGIN)):
        if re.search(pattern, text, re.I):
            return name
    return None


def disclosure_selected(frame, expanded=False):
    """Enter normally saves a preference. Recognise just the disclosure row."""
    parts = MODEL_HEADING.split(frame)
    if len(parts) != 2:
        return False
    rows = [" ".join(line.split()) for line in parts[1].splitlines() if line.strip()]
    arrow, action = ("▾", "collapse") if expanded else ("▸", "expand")
    selected = [line for line in rows if line.startswith(("❯", ">"))]
    if not rows or selected != ["❯ " + arrow + " More models"]:
        return False
    if rows[-1] != "↑/↓ to navigate · enter to " + action + " · esc to cancel":
        return False
    # Refuse a second prompt, an overlay or a truncated list. Only the
    # native heading, numbered options and help lines belong on this page.
    options = []
    for line in rows[:-1]:
        if line in selected or line.startswith(("Your pick is the default ", "Use /fast to ")):
            continue
        match = MODEL_ROW.fullmatch(line)
        if not match or "enter to" in line.lower():
            return False
        options.append(match)
    return bool(len(options) >= 2 and options[0].group("row").startswith("Default (recommended)")
                and all(int(m.group("index")) == i for i, m in enumerate(options, 1)))


def parse_menu(frames):
    """Extract only native labels from rendered /model pages."""
    rows, updates, indices = {}, set(), set()
    default = None
    more = folded = False
    for frame in frames:
        panel = model_panel(frame)
        if not panel:
            continue
        folded = bool(MORE_MODELS.search(panel))
        more = more or bool(re.search(r"\+\d+\s+models?", panel))
        for line in panel.splitlines():
            entry = MODEL_ROW.match(line)
            if not entry:
                continue
            indices.add(int(entry.group("index")))
            row = entry.group("row")
            if row.startswith("Default (recommended)"):
                found = re.search(MODEL_LABEL + r"\b", row)
                if found:
                    default = found.group()
                continue
            found = re.match(MODEL_LABEL + r"(?=\s|$)", row)
            if not found:
                continue
            label = found.group()
            if re.search(r"\bupdate\b", row, re.I):
                updates.add(label)
            rows[int(entry.group("index"))] = label
    labels = list(dict.fromkeys(v for _, v in sorted(rows.items())))
    return {"listed": [v for v in labels if v not in updates],
            "requires_update": [v for v in labels if v in updates],
            "default": default if default not in updates else None,
            "partial": folded or (bool(indices) and len(indices) < max(indices))
                       or (more and len(frames) < 2)}


def quiet_disclosure(screen, shown, left):
    """Wait for a full quiet interval on the selected More models row.
    Identical repaints can restart the wait twice. Never follow a change
    of selection or spend more than the original reader budget."""
    for _ in range(3):
        quiet = left(0.25)
        if not quiet or quiet < 0.25:
            break
        count = len(screen.chunks)
        screen.pump(quiet)
        current = screen.display[0]
        blocked = dialog(current)
        if blocked:
            return False, blocked
        if screen.closed or current != shown:
            break
        if len(screen.chunks) == count:
            return True, None
    return False, None


def menu_frames(screen, left, type_when_clear):
    """Read /model, including older pages and the 2.1.357 disclosure row.
    An unrecognised layout yields a partial list. Never select a model."""
    frames = []
    folded = requested = False
    while not screen.closed:
        chance = left(0.15)
        if chance is None:
            break
        screen.pump(chance)
        shown = screen.display[0]
        blocked = dialog(shown)
        if blocked:
            return blocked, {}
        panel = model_panel(shown)
        if not panel:
            continue
        if not frames:
            frames.append(shown)
            folded = bool(MORE_MODELS.search(panel))
            if not (re.search(r"(?m)^\s*[❯>]\s*1\.", panel)
                    and (folded or re.search(r"\+\d+\s+models?", panel))):
                break
            stop = type_when_clear(b"\x1b[A")
            if stop:
                return stop, {}
        elif folded:
            if shown == frames[0]:
                continue
            if requested:
                if disclosure_selected(shown, expanded=True):
                    if option_count(panel) > option_count(model_panel(frames[0])):
                        frames.append(shown)
                    break
                continue
            if not disclosure_selected(shown):
                break
            # This is the only row where Enter can be used. Require a quiet,
            # unchanged screen, then check for a new dialog before the key.
            ready, blocked = quiet_disclosure(screen, shown, left)
            if blocked:
                return blocked, {}
            if not ready:
                break
            stop = type_when_clear(b"\r")
            if stop:
                return stop, {}
            requested = True
        elif shown != frames[0] and re.search(r"(?m)^\s*[❯>]\s*(?!1\.)\d+\.", panel):
            frames.append(shown)
            break
    result = parse_menu(frames)
    if not (result["listed"] or result["requires_update"]):
        return "no panel", {}
    return "menu", result


def read_screen(config_dir, cwd, budget, menu=False):
    """Read usage, or return sanitised display labels for one manual /model request."""
    resolved = swlib.expand(config_dir)
    default_dir = resolved == os.path.join(swlib.HOME, ".claude")
    # Setting CLAUDE_CONFIG_DIR for the default profile breaks its Keychain
    # lookup, so the default profile is read with the variable unset.
    settings = {"disableAllHooks": True}
    # Read the native list even before the first 2.0 picker refresh. A
    # temporary overlay does not rewrite the profile's settings or its model.
    if menu:
        settings["modelPicker"] = {"replaceBuiltInOptions": False, "options": []}
    start = ["--safe-mode"] if menu else ["--model", "haiku"]
    screen = ptyreader.Screen(
        ["claude"] + start + ["--settings", json.dumps(settings, separators=(",", ":")),
                               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}'], cwd=cwd,
        env_set={} if default_dir else {"CLAUDE_CONFIG_DIR": resolved},
        env_drop=ENV_DROP + (("CLAUDE_CONFIG_DIR",) if default_dir else ()))
    ends = time.time() + budget

    def left(cap):
        """Seconds still allowed for one wait, or None once the budget has
        gone: a reader that keeps waiting past its budget overruns it a second
        at a time, so the caller stops and says which state it stopped in."""
        return ptyreader.budget_left(ends, cap) or None

    def type_when_clear(keys):
        """Send keys only when no dialog is on screen, and name the dialog
        when it refuses. A client can paint its composer before it paints a
        trust modal, so being ready once is not enough: the screen is checked
        again before every keystroke."""
        blocked = dialog(screen.text) or dialog(screen.display[0])
        if blocked:
            return blocked
        screen.send(keys)
        return None

    try:
        screen.start()
        # Order matters: the trust dialog also shows a prompt-like line, so it
        # is tested first and wins.
        chance = left(30)
        if chance is None:
            return "budget: the prompt box", screen.text
        seen = screen.first_of({"trust": TRUST, "login": LOGIN, "ready": PROMPT},
                               timeout=chance)
        if seen in ("trust", "login"):
            return seen, screen.text
        if seen is None:
            return "no panel", screen.text
        # A first paint can precede a trust question or sign-in screen.
        # Check the rendered prompt again before either command sends Enter.
        chance = left(2.5)
        settled = chance and screen.wait_for(present=[PROMPT], quiet=0.2, timeout=chance)
        frame = screen.display[0]
        blocked = dialog(frame) or dialog(screen.text)
        if blocked:
            return blocked, {} if menu else screen.text
        if not settled or screen.closed or not re.search(PROMPT, frame, re.I):
            return "no panel", {} if menu else screen.text
        stop = type_when_clear(b"/model\r" if menu else b"/usage\r")
        if stop:
            return stop, screen.text
        if menu:
            return menu_frames(screen, left, type_when_clear)
        # Only ever Right, only while nothing of the Usage tab is on screen,
        # five at most. Right moves along the tabs, and pressed while the
        # Usage tab was still loading it left for Config and Status, where the
        # figures never came.
        answers = {"trust": TRUST, "login": LOGIN, "figures": USED, "unreachable": UNREACHABLE}
        for _ in range(5):
            chance = left(6)
            if chance is None:
                return "budget: the usage figures", screen.text
            seen = screen.first_of(dict(answers, loading=LOADING), timeout=chance)
            if seen == "loading":
                chance = left(30)
                if chance is None:
                    return "budget: the usage figures", screen.text
                seen = screen.first_of(answers, timeout=chance)
                if seen is None:
                    return "budget: the usage figures", screen.text
            if seen in ("trust", "login", "unreachable"):
                return seen, screen.text
            if seen == "figures":
                break
            # A slow start may leave us in the composer. Right there could
            # accept a suggestion. Only navigate a visible settings tab bar.
            frame = screen.display[0]
            blocked = dialog(frame)
            if blocked:
                return blocked, screen.text
            if screen.closed or not re.search(SETTINGS_TABS, frame):
                return "no panel", screen.text
            if not left(1):
                return "budget: the usage figures", screen.text
            stop = type_when_clear(RIGHT)
            if stop:
                return stop, screen.text
        if not re.search(USED, screen.text):
            return "no panel", screen.text
        # The figures move while the panel scans local sessions, and the first
        # ones painted can be old while it refreshes them, so the panel is read
        # once nothing has been painted for a second and it has stopped
        # refreshing. A panel already on screen is not thrown away for want of
        # a settle, but figures still being refreshed are not a reading.
        settle = min(ends, time.time() + 20)
        while True:
            chance = ptyreader.budget_left(settle, 20) or None
            if chance is None:
                break
            screen.wait_for(present=[USED], quiet=1.0, timeout=chance)
            if screen.closed or not re.search(REFRESHING, screen.display[0]):
                break
        blocked = dialog(screen.display[0]) or dialog(screen.text)
        if blocked:
            return blocked, screen.text
        if re.search(STALE, screen.text, re.I) or \
                re.search(UNREACHABLE, screen.text, re.I):
            return "stale", screen.text
        if re.search(REFRESHING, screen.display[0]):
            return "budget: the refreshed figures", screen.text
        return "panel", screen.text
    finally:
        screen.close()


def tail(text):
    """The last of the screen on one line, for a status that has to explain
    itself in a sentence."""
    return " ".join(text.strip()[-300:].split())


def error_line(text):
    """What the Usage tab said on its "Error:" line, the last one painted after
    the tabs appeared, so an earlier error elsewhere on screen is not taken."""
    tabs = list(re.finditer(r"Status\s+Config\s+Usage", text))
    start = tabs[-1].end() if tabs else 0
    said = re.findall(r"Error:\s*([^\n]+)", text[start:])
    return " ".join(said[-1].split()).rstrip(".") if said else ""


def last_known(text):
    """Why Claude showed old figures and how old, in its own words: " (rate
    limited - try again in a moment), so it showed the ones from 44m ago".
    Empty when the line cannot be read."""
    found = re.search(STALE + r"\s+as\s+of[ \t]+([^()\n]+?)[ \t]*\(([^)\n]*)\)",
                      text, re.I)
    if not found:
        # A narrow or partially redrawn terminal can split the message.
        # Recover only the clock, never arbitrary text on later lines.
        clock = re.search(STALE + r"\s+as\s+of\s+[^()]{1,60}\(\s*rate\s+limited\s+until\s+"
                          r"(1[0-2]|0?[1-9]):([0-5]\d)\s*([ap]m)\b", text, re.I)
        if clock:
            return " (rate limited until %s:%s%s)" % clock.groups()
        return ""
    why = " ".join(found.group(2).replace("\u2014", "-").split())
    age = " ".join(found.group(1).split())
    return " (%s), so it showed the ones from %s" % (why, age)


def note(path, message):
    swlib.write_text_atomic(path, message.rstrip() + "\n")
    print(message)


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--role", default="primary", choices=list(swlib.CLAUDE_ROLES))
    ap.add_argument("--config-dir", default="")
    ap.add_argument("--cwd", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--budget", type=float, default=60)
    ap.add_argument("--dump", default="", help="write the cleaned panel text here")
    a = ap.parse_args()
    started = time.time()

    cfg = swlib.load_config()
    refresh = cfg.get("refresh") or {}
    cwd = swlib.expand(a.cwd or refresh.get("workdir")
                       or refresh.get("working_dir") or "~")
    out = a.out or swlib.usage_path(a.role)
    status = a.status or swlib.status_path(a.role)
    wanted = [a.config_dir] if a.config_dir else profile_candidates(a.role, cfg)
    present = [d for d in wanted if os.path.isdir(swlib.expand(d))]
    if not present:
        note(status, "FAILED: no profile directory for %s exists: %s."
             % (a.role, ", ".join(swlib.tilde(swlib.expand(d)) for d in wanted)))
        return 1
    # Ask each profile whether it is signed in before spending the budget on
    # one. A profile the client will not answer about is still tried, because a
    # silent client is not evidence of a signed-out profile.
    config_dir, silent, authenticated_email = None, [], None
    for candidate in present:
        signed_in, actual_email = auth_state(candidate)
        if signed_in:
            config_dir = candidate
            authenticated_email = actual_email
            break
        if signed_in is None:
            silent.append(candidate)
    if config_dir is None:
        if not silent:
            if session_reading(out):
                note(status, SESSION_READS)
                return 0
            note(status, no_sign_in_message(present))
            return 2
        config_dir = silent[0]
    if not os.path.isdir(cwd):
        note(status, "FAILED: the readers' working directory %s does not exist. "
                     "Rerun setup.py --write." % swlib.tilde(cwd))
        return 1

    try:
        outcome, text = read_screen(config_dir, cwd, a.budget)
    except Exception as exc:
        # A PTY that cannot be allocated, or a client that cannot be executed,
        # must still leave a status behind. A traceback tells the refresh
        # nothing and leaves the account with no reading and no reason for it.
        note(status, "FAILED: %s: %s"
             % (type(exc).__name__, (str(exc).splitlines() or [""])[0]))
        return 1
    if a.dump:
        swlib.write_text_atomic(a.dump, text)
    data = parse_panel(text)
    version = data["client_version"] or ""
    if outcome.startswith("budget:"):
        note(status, "FAILED: budget exhausted before %s. Last of the screen: %s"
             % (outcome.split(": ", 1)[1], tail(text)))
        return 1
    if outcome == "trust":
        note(status, "TRUST PROMPT: open claude once in %s and accept, or rerun "
                     "setup --write to pre-trust it" % swlib.tilde(cwd))
        return 3
    if outcome == "login":
        note(status, "LOGIN EXPIRED: run claude in a terminal for %s and sign in "
                     "again." % swlib.tilde(swlib.expand(config_dir)))
        return 2
    if outcome == "unreachable":
        note(status, "FAILED: Claude could not load this account's usage from "
                     "its server (%s). Nothing was saved, so the last reading "
                     "stands." % (error_line(text) or "no reason given"))
        return 1
    if outcome == "stale":
        note(status, "FAILED: Claude could not get fresh figures for this "
                     "account%s. They were not saved as current, so the last "
                     "reading stands." % last_known(text))
        return 1
    if outcome == "no panel":
        note(status, "FAILED: usage panel did not appear. Check /usage in this "
                     "Claude profile once startup finishes. Last of the screen: %s"
             % tail(text))
        return 1
    if data["five_hour_pct"] is None or data["seven_day_pct"] is None:
        note(status, "PARSER MISMATCH: client %s, expected labels not found"
             % (version or "unknown"))
        return 1

    profile = cfg.get(a.role) or {}
    record = {
        "role": a.role, "worker": CLIENT,
        "account": authenticated_email or None,
        "plan": data["plan"] or profile.get("plan") or None,
        "five_hour_pct": data["five_hour_pct"],
        "seven_day_pct": data["seven_day_pct"],
        "five_hour_resets": data["five_hour_resets"],
        "seven_day_resets": data["seven_day_resets"],
        "five_hour_resets_at": reset_epoch(None, data["five_hour_resets"]),
        "seven_day_resets_at": reset_epoch(None, data["seven_day_resets"]),
        "extra": {"config_dir": swlib.tilde(swlib.expand(config_dir)),
                  "model_weeks": data["model_weeks"]},
        "client_version": version,
        "cached_at": int(time.time()),
    }
    # A Claude session's status line may have written while this reader was
    # at the panel, and its figures are the newer ones. Atomic replacement
    # stops a torn file, not an older reading landing on a newer one.
    current = swlib.load_usage(a.role)
    if session_reading_is_ahead(current, record, started):
        note(status, "OK: a Claude session wrote a newer reading while the panel was read.")
        return 0
    swlib.write_json_atomic(out, record)
    note(status, "OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
