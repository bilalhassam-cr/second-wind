#!/usr/bin/env python3
"""Shared library for every second-wind script and hook.

One module owns the config, the usage cache, the freshness rule, the headroom
sums and the brief wording. Before this existed, four scripts each had their own
copy of "is this reading too old", they disagreed, and the guard fired off a
figure the brief had already called dead.

Import it from a sibling script:

    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import swlib

or from ``scripts/hooks/``:

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import swlib
"""
import calendar
import contextlib
import glob
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HOME = os.path.expanduser("~")
ROLES = ("primary", "secondary", "codex", "codex2", "codex3", "grok", "cursor")
CLAUDE_ROLES = ("primary", "secondary")
# Up to three Codex roles, each its own CODEX_HOME and so its own ChatGPT sign-in. The
# desktop app rewrites ~/.codex/auth.json whenever its user switches workspace,
# so a role that shares that directory changes identity without anyone telling
# second-wind; a role with its own directory does not.
CODEX_ROLES = ("codex", "codex2", "codex3")
# Every role that can take delegated work, in the order the picker lists them.
WORKER_ROLES = ("secondary", "codex", "codex2", "codex3", "grok", "cursor")
# A reading older than this is not shown as a figure at all. The guard ignores
# it and the brief says so, because a wrong percentage is worse than no figure.
DEAD_SECONDS = 3600
# Antigravity is read hourly, not every tick, because each read starts agy's
# server and updater. Its reading is therefore routinely up to 75 minutes old,
# and is dropped at two hours rather than one.
ANTIGRAVITY_DEAD_SECONDS = 7200
DEFAULT_INTERVAL_MINUTES = 15
CONFIG_VERSION = 4
STATUS_KINDS = ("ok", "login", "nologin", "trust", "parser", "rate-limited", "failed", "none")


# ---------------------------------------------------------------- paths


def sw_home():
    """Where the runtime state lives. SW_HOME is read every call so a test can
    point the whole library at a temporary directory."""
    return os.path.expanduser(os.environ.get("SW_HOME") or os.path.join(HOME, ".second-wind"))


# Convenience for scripts that want the constant. Functions above are the
# authority; this is resolved once at import.
SW_HOME = sw_home()


def config_path():
    return os.path.join(sw_home(), "config.json")


def usage_path(role):
    return os.path.join(sw_home(), "usage-%s.json" % role)


def reading_key(name, cfg=None):
    """Keep named account readings separate from legacy roles with the same name."""
    return name if name in enabled_roles(cfg) else "named-" + name


def status_path(role):
    return os.path.join(sw_home(), "refresh-status-%s.txt" % role)


def expand(path):
    """Turn ~/x into an absolute path. Empty input stays empty."""
    if not path:
        return ""
    return os.path.expanduser(path)


def tilde(path):
    """Shorten an absolute path under the home directory back to ~/x, so nothing
    we print or store carries a real user name."""
    if not path:
        return ""
    if path == HOME:
        return "~"
    if path.startswith(HOME + os.sep):
        return "~" + path[len(HOME):]
    return path


# ---------------------------------------------------------------- config


@contextlib.contextmanager
def config_lock():
    """Serialise configuration edits shared by setup, models and the readers."""
    import fcntl
    folder = os.path.join(sw_home(), "locks")
    os.makedirs(folder, exist_ok=True, mode=0o700)
    path = os.path.join(folder, "configuration.lock")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600), "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise OSError("Another Second Wind configuration change is in progress. Try again.") from None
        yield


def load_config():
    """The config, or an empty dict when second-wind is not set up. Never
    raises: a hook that cannot read the config must stay silent, not crash the
    session."""
    try:
        with open(config_path()) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def is_configured():
    return os.path.exists(config_path())


# All readers, checks and workers start from the same subscription-only
# environment. Restore the selected profile *after* removing inherited values.
VENDOR_KEYS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN",
               "OPENAI_API_KEY", "CODEX_API_KEY", "XAI_API_KEY", "CURSOR_API_KEY",
               "GEMINI_API_KEY", "GOOGLE_API_KEY")
CLIENT_OVERRIDES = (
    "CLAUDE_CONFIG_DIR", "CODEX_HOME", "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL",
    "XAI_BASE_URL", "CURSOR_API_ENDPOINT", "CLAUDECODE", "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_HOST_SESSION_ID", "GOOGLE_APPLICATION_CREDENTIALS",
    "AGY_ADC_AUTH", "SW_BRIDGE_KEY_FILE", "GROK_BOT_API_KEY", "GROKBOT_API_KEY",
)


def client_env():
    """Drop even custom bot credential variables before starting other clients."""
    env = os.environ.copy()
    # Cursor can load Claude hooks. Readers and delegated workers must not
    # re-enter our own briefing, routing or handover hooks.
    env["SECOND_WIND_CHILD"] = "1"
    for key in VENDOR_KEYS + CLIENT_OVERRIDES:
        env.pop(key, None)
    profiles = load_config().get("accounts")
    if isinstance(profiles, dict):
        for profile in profiles.values():
            if isinstance(profile, dict) and isinstance(profile.get("api_key_env"), str):
                env.pop(profile["api_key_env"], None)
    return env


def interval_minutes(cfg=None):
    cfg = load_config() if cfg is None else cfg
    raw = (cfg.get("refresh") or {}).get("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL_MINUTES
    return value if value >= 1 else DEFAULT_INTERVAL_MINUTES


def thresholds(cfg=None):
    cfg = load_config() if cfg is None else cfg
    block = cfg.get("thresholds") or {}
    def pick(key, default):
        try:
            value = int(block.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if 1 <= value <= 100 else default
    return pick("five_hour_pct", 90), pick("seven_day_pct", 80)


def enabled_roles(cfg=None):
    """Count the primary Claude profile only when one is actually configured."""
    cfg = load_config() if cfg is None else cfg
    if not cfg:
        return []
    workers = [role for role in WORKER_ROLES
               if isinstance(cfg.get(role), dict) and cfg[role].get("enabled") is True]
    return (["primary"] if isinstance(cfg.get("primary"), dict) else []) + workers


def named_readers(cfg):
    """Named profiles that use the same limit formats as the original roles."""
    accounts = cfg.get("accounts")
    if not isinstance(accounts, dict):
        return []
    roles = enabled_roles(cfg)
    return [name for name, profile in sorted(accounts.items())
            if name not in roles and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name)
            and isinstance(profile, dict) and profile.get("kind", "claude") in ("claude", "codex", "grok", "cursor")]


def panel_profile(name, cfg):
    """Cache key, client format, label and read access for either account layout."""
    key = reading_key(name, cfg)
    if key == name:
        return key, name, role_label(name, cfg), reading_enabled(name, cfg)
    profile = cfg["accounts"][name]
    kind = profile.get("kind", "claude")
    label = str(profile.get("label") or name)
    return key, kind, label, not (kind == "cursor" and profile.get("auth") == "api_key")


def named_mismatch(name, cfg, usage):
    profile = (cfg.get("accounts") or {}).get(name) or {}
    expected, reported = profile.get("expected_email"), usage.get("account")
    if profile.get("kind") == "codex" and profile.get("expected_plan"):
        import codex_client
        if codex_client.plan_conflict(profile, usage.get("plan")):
            return True
    return bool(expected and reported and str(expected).casefold() != str(reported).casefold())


def reading_enabled(role, cfg=None):
    """Whether a usage reading is expected for this role. A worker can be
    enabled for delegation and still have no readable usage panel: Cursor
    signed in with an API key is the case that matters."""
    cfg = load_config() if cfg is None else cfg
    if role not in enabled_roles(cfg):
        return False
    return (cfg.get("refresh") or {}).get(role, True) is not False


def role_label(role, cfg=None):
    cfg = load_config() if cfg is None else cfg
    label = (cfg.get(role) or {}).get("label")
    return label if isinstance(label, str) and label.strip() else role


def codex_home(role, cfg=None):
    """The CODEX_HOME a Codex role runs under, or None for the default.

    None means ~/.codex, and the caller leaves the variable alone. Only a
    directory of its own is ever exported, the same rule the Claude side keeps
    for CLAUDE_CONFIG_DIR: the default is what the client finds unaided.
    """
    cfg = load_config() if cfg is None else cfg
    configured = (cfg.get(role) or {}).get("config_dir")
    if not isinstance(configured, str) or not configured.strip():
        return None
    path = expand(configured.strip())
    if os.path.realpath(path) == os.path.realpath(os.path.join(HOME, ".codex")):
        return None
    return path


def full_access(role, cfg=None):
    """Whether this worker may run unsandboxed in work mode. Off unless the
    config says so in as many words: the skill ships to strangers."""
    cfg = load_config() if cfg is None else cfg
    return (cfg.get(role) or {}).get("full_access") is True


def _known(value):
    text = str(value or "").strip()
    return text if text and text.lower() != "unknown" else ""


def identity_drift(role, cfg=None, now=None):
    """A sentence when the sign-in a reader saw is not the one the config
    expects, or None.

    Only a reading the brief would show is compared. A dead one, hours old and
    possibly written before a re-login, would report a drift on a healthy
    sign-in, and the panel and --check would then disagree with each other.

    The account is compared for every role. The plan is compared for the Codex
    roles as well, because the case that bit was a workspace switch inside one
    login: same email, Business seat one minute and Free the next, and a check
    on the email alone waved it through. The other clients' plan labels come
    from setup's own vocabulary rather than from a panel, so comparing them
    would report a drift on every machine. Only fields both sides know are
    compared, so an unknown is never a drift.
    """
    cfg = load_config() if cfg is None else cfg
    if freshness(role, now=now, cfg=cfg) not in ("fresh", "stale"):
        return None
    wanted = cfg.get(role) or {}
    seen = load_usage(role)
    changes = []
    fields = ("account", "plan") if role in CODEX_ROLES else ("account",)
    for field in fields:
        expected, observed = _known(wanted.get(field)), _known(seen.get(field))
        if expected and observed and expected.lower() != observed.lower():
            changes.append((field, observed, expected))
    if not changes:
        return None
    return "signed in as %s, not the configured %s" % (
        ", ".join(observed for _, observed, _ in changes),
        ", ".join(expected for _, _, expected in changes))


# ---------------------------------------------------------------- plan changes

# Low to high, per vendor's own names. A plan not listed is neither above nor
# below another, and the change is then only called a change.
PLAN_LADDER = ("free", "hobby", "go", "plus", "pro lite", "pro", "pro+",
               "max", "max 5x", "max 20x", "ultra")
PLAN_NEWS_SECONDS = 7 * 86400
PLAN_CHANGES_KEPT = 20


def plans_path():
    return os.path.join(sw_home(), "plans.json")


def load_plans():
    """What each reader last said the plan was, and the changes seen."""
    try:
        with open(plans_path()) as handle:
            data = json.load(handle)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    seen = data.get("seen") if isinstance(data.get("seen"), dict) else {}
    changes = data.get("changes") if isinstance(data.get("changes"), list) else []
    return {"seen": seen, "changes": [c for c in changes if isinstance(c, dict)]}


def plan_direction(was, now):
    try:
        before, after = PLAN_LADDER.index(was.lower()), PLAN_LADDER.index(now.lower())
    except ValueError:
        return "change"
    return "upgrade" if after > before else "downgrade" if after < before else "change"


def _shared_codex_home(role, cfg):
    """Whether this role signs in through the folder the desktop app owns."""
    home = codex_home(role, cfg) or os.path.join(HOME, ".codex")
    return os.path.realpath(expand(home)) == os.path.realpath(os.path.join(HOME, ".codex"))


def settle_plans(cfg=None, now=None, announce=True):
    """Accept a plan that changed under the same sign-in, and return what
    changed: a list of {role, label, was, now, direction, at}.

    A subscription that is upgraded, downgraded or lapses changes what the
    client reports and nothing else. Treated as a changed sign-in, it refused
    every job to that account until somebody ran --repin, for a change they
    had made themselves. So the pin follows the plan, and says so.

    Three cases are still left to identity_drift, because each is a different
    sign-in and not a different plan: another address; the Codex folder the
    desktop app shares, where a workspace switch inside one login changes the
    plan with nobody signing in; and a plan that another Codex role of the
    same address is pinned to, which is that role's workspace signed in twice.

    Codex pins its plan, so the config is the earlier value. The other
    clients' config holds setup's own word for the plan, so their earlier
    value is the last one a reader saw, and the config is left alone. A
    reader with no plan on its panel repeats the config's word, which is
    therefore never news. Never raises: it runs inside the refresh and a hook.
    """
    try:
        return _settle_plans(cfg, now, announce)
    except Exception:
        return []


def _settle_plans(cfg, now, announce):
    cfg = load_config() if cfg is None else cfg
    now = time.time() if now is None else now
    state = load_plans()
    seen, found, repin = dict(state["seen"]), [], {}
    for role in enabled_roles(cfg):
        if freshness(role, now=now, cfg=cfg) not in ("fresh", "stale"):
            continue
        if status_kind(role) not in ("ok", "none"):
            continue
        profile, usage = cfg.get(role) or {}, load_usage(role)
        observed, pinned = _known(usage.get("plan")), _known(profile.get("plan"))
        if not observed:
            continue
        account, expected = _known(usage.get("account")), _known(profile.get("account"))
        if expected and (not account or account.lower() != expected.lower()):
            continue
        if role in CODEX_ROLES:
            seen[role] = observed
            if not pinned or pinned.lower() == observed.lower():
                continue
            if _shared_codex_home(role, cfg):
                continue
            twin = any(other != role and other in CODEX_ROLES
                       and (_known((cfg.get(other) or {}).get("account")) or "").lower()
                       == (expected or "").lower()
                       and (_known((cfg.get(other) or {}).get("plan")) or "").lower()
                       == observed.lower()
                       for other in enabled_roles(cfg))
            if twin:
                continue
            was = pinned
            repin[role] = observed
        else:
            was = _known(seen.get(role))
            if pinned and pinned.lower() == observed.lower() and was:
                continue
            seen[role] = observed
            if not was or was.lower() == observed.lower():
                continue
        found.append({"role": role, "label": role_label(role, cfg), "was": was,
                      "now": observed, "direction": plan_direction(was, observed),
                      "at": int(now)})
    if repin:
        # The file as it is now, not as it was when this run began: setup or
        # another refresh may have written it since.
        with config_lock():
            current = load_config()
            if not current or any(current.get(role) != cfg.get(role) for role in repin):
                # An overlapping edit can point the role at a different sign-in.
                return []
            for role, plan in repin.items():
                current[role]["plan"] = plan
            backup_once(config_path())
            write_json_atomic(config_path(), current)
            for role, plan in repin.items():
                cfg[role] = dict(cfg[role], plan=plan)
    if found or seen != state["seen"]:
        write_json_atomic(plans_path(), {
            "seen": seen, "changes": (state["changes"] + found)[-PLAN_CHANGES_KEPT:]})
    if announce:
        for change in found:
            notify("Second Wind", "%s: %s." % (change["label"], plan_change_words(change)),
                   "plan-%s" % change["role"])
    return found


def plan_change_words(change):
    kind = "" if change.get("direction") == "change" else ", %s %s" % (
        "an" if change["direction"] == "upgrade" else "a", change["direction"])
    return "plan changed %s to %s%s" % (change["was"], change["now"], kind)


def recent_plan_change(role, now=None):
    """The latest change for a role while it is still news, or None."""
    now = time.time() if now is None else now
    for change in reversed(load_plans()["changes"]):
        if change.get("role") == role and change.get("was") and change.get("now"):
            try:
                age = now - float(change.get("at") or 0)
            except (TypeError, ValueError):
                return None
            return change if 0 <= age < PLAN_NEWS_SECONDS else None
    return None


def plan_change_note(role, now=None):
    change = recent_plan_change(role, now=now)
    if not change:
        return None
    when = time.strftime("%-d %b", time.localtime(change["at"]))
    return "plan changed %s to %s, %s" % (change["was"], change["now"], when)


# ---------------------------------------------------------------- routing

# The model picker is the only list of destinations Claude Code puts in front of
# somebody mid-session, so second-wind borrows it. These ids are not models: a
# PreModelSwitch hook refuses the switch and writes the routing mode file
# instead. One parser for all of it, shared by that hook, the prompt guard and
# the picker, because three copies of "is this one of ours" would disagree.
ROUTE_PREFIX = "second-wind/"
# Every spelling of a worker inside a pseudo-model id. `personal` and
# `secondary` both mean the second Claude account: the config calls it the
# secondary, a person calls it their personal one.
ROUTE_WORKERS = {
    "personal": "secondary",
    "secondary": "secondary",
    "codex": "codex",
    "codex2": "codex2",
    "codex-personal": "codex2",
    "codex3": "codex3",
    "grok": "grok",
    "cursor": "cursor",
}
# Bare ids accepted as well, because the desktop app's picker does not show our
# rows and it takes a typed model id without the CLI's lookup. Somebody there
# types what they would say.
ROUTE_ALIASES = {
    "claude-personal": "secondary",
    "personal": "secondary",
    "second-wind-personal": "secondary",
    "codex": "codex",
    "codex2": "codex2",
    "codex-personal": "codex2",
    "codex3": "codex3",
    "grok": "grok",
    "cursor": "cursor",
}
ROUTE_LABELS = {
    "secondary": "the second Claude account",
    "codex": "Codex",
    "codex2": "the second Codex account",
    "codex3": "the third Codex account",
    "grok": "Grok Build",
    "cursor": "Cursor Agent",
}
# A model or effort segment. Loose on purpose: the runner passes both straight
# through to a vendor client, and this is not the place to hold a list of every
# model name four vendors will ship next month.
_ROUTE_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
# How long a route armed from a picker or a chat command stays in force. A
# route is a decision about the next few tasks, not a setting, and a stale one
# found the next morning would send work somewhere nobody remembers choosing.
ROUTE_MAX_AGE = 12 * 3600
# The model and effort presets the /second-wind picker offers per worker, before
# config overrides them. `default` means send no model, so the client uses the
# account's own. Kept here rather than in the skill text so the picker, the
# config and setup cannot disagree about what a worker can be asked for.
# Cursor takes no effort flag; Grok's is --reasoning-effort; Codex takes the
# efforts each model lists in its home's models_cache.json.
# Until a profile has proved a model, inherit the client's selection.
# Giving an unverified alias a version label can silently run an older model.
PICKER_MODELS = {
    "secondary": ("default",),
    "codex": ("default",),
    "codex2": ("default",),
    "codex3": ("default",),
    "grok": ("default/high", "default/medium"),
    "cursor": ("default",),
}
# One line per preset, so a picker row says what it costs rather than making
# somebody guess from a model name. A preset nobody wrote a line for gets a
# plain description built from its own words.
MODEL_NOTES = {
    "default/high": "The account's own model, high reasoning effort",
    "default/medium": "The account's own model, medium reasoning effort",
    "default": "The account's own model and effort; neither is passed",
}


def route_id(worker):
    """The canonical pseudo-model id for a worker."""
    return ROUTE_PREFIX + ("personal" if worker == "secondary" else worker)


def route_label(worker, cfg=None):
    """What a picker row and a block message call this worker. A label the user
    set wins; setup writes the role name itself, which reads as nothing in a
    sentence, so that falls through to our own wording."""
    label = role_label(worker, cfg)
    return ROUTE_LABELS.get(worker, worker) if label == worker else label


def parse_route(target, cfg=None):
    """A second-wind pseudo-model id as a dict, or None for anything else.

    Accepts ``second-wind/<worker>[/<model>[/<effort>]]`` and the bare aliases
    above. Returns ``{worker, model, effort, label}`` with model and effort None
    when the id does not name them. Anything unrecognised is somebody's real
    model and is not ours to touch, so it returns None rather than guessing.
    """
    if not isinstance(target, str):
        return None
    text = target.strip().strip("/")
    if not text:
        return None
    lowered = text.lower()
    if lowered in ROUTE_ALIASES:
        worker, parts = ROUTE_ALIASES[lowered], []
    elif lowered.startswith(ROUTE_PREFIX):
        parts = text[len(ROUTE_PREFIX):].split("/")
        if parts[0].lower() not in ROUTE_WORKERS:
            return None
        worker, parts = ROUTE_WORKERS[parts[0].lower()], parts[1:]
    else:
        return None
    if len(parts) > 2 or any(not _ROUTE_TOKEN.match(part) for part in parts):
        return None
    return {"worker": worker,
            "model": parts[0] if parts else None,
            "effort": parts[1] if len(parts) == 2 else None,
            "label": route_label(worker, cfg)}


def model_menu(worker, cfg=None):
    """The model and effort rows to offer for this worker, newest choice first.

    Each row is ``{model, effort, text}``, with model and effort None on the
    ``default`` row. ``picker.models`` in the config replaces the defaults for a
    worker it names; a row it cannot parse is dropped rather than shown, because
    a picker row that fails at the runner is worse than a shorter menu.
    """
    cfg = load_config() if cfg is None else cfg
    configured = ((cfg.get("picker") or {}).get("models") or {}).get(worker)
    if not (isinstance(configured, list) and configured):
        live = live_model_menu(worker)
        if live:
            return live
    entries = configured if isinstance(configured, list) and configured \
        else PICKER_MODELS.get(worker, ("default",))
    rows = []
    for entry in entries:
        row = parse_model_entry(entry)
        if row and row not in rows:
            rows.append(row)
    return rows


def models_path(name):
    """Where models.py keeps one account's model list."""
    return os.path.join(sw_home(), "models-%s.json" % re.sub(r"[^A-Za-z0-9_-]", "-", name))


def current_catalogue(data, now=None):
    """Keep old lists for inspection, without using them as current defaults."""
    stamp = number(data.get("fetched_at"))
    if data.get("error") or not stamp:
        return False
    age = (time.time() if now is None else now) - stamp
    return -60 <= age < 7 * 86400


def model_error(value):
    """An old client failure can contain a whole JSON reply or a session ID."""
    message = scrub(str(value)).strip()
    if message.lower().startswith("no claude model answered"):
        return "No Claude model answered. Check the profile sign-in and model access."
    if re.search(r'[\x00-\x1f{}]|session[_ -]?id|bearer\s+|api[_ -]?key|access[_ -]?token', message, re.I):
        return "The client could not list models. Check the sign-in and refresh."
    return message[:300]


def load_models(name):
    try:
        with open(models_path(name)) as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError
        rows = data.get("models", [])
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip():
                raise ValueError
            for key in ("label", "default_effort", "effort", "family"):
                if row.get(key) is not None and not isinstance(row[key], str):
                    raise ValueError
            for key in ("efforts", "family_efforts"):
                levels = row.get(key)
                if levels is not None and (not isinstance(levels, list)
                                           or any(not isinstance(level, str) for level in levels)):
                    raise ValueError
        for key in ("aliases", "newest", "alias_errors", "pins"):
            if key in data and data[key] is not None and not isinstance(data[key], dict):
                raise ValueError
        for key in ("aliases", "newest", "alias_errors"):
            if any(not isinstance(v, str) for v in (data.get(key) or {}).values()):
                raise ValueError
        for pin in (data.get("pins") or {}).values():
            if (not isinstance(pin, dict) or not isinstance(pin.get("ok"), bool)
                    or any(pin.get(k) is not None and not isinstance(pin[k], str)
                           for k in ("error", "answered"))):
                raise ValueError
        for key in ("checked_at", "fetched_at"):
            if data.get(key) is not None:
                value = number(data[key])
                if value is None or not 0 <= value < 253402300800:
                    raise ValueError
                data[key] = int(value)
        for key in ("error", "top", "default", "top_family", "source"):
            if data.get(key) is not None and not isinstance(data[key], str):
                raise ValueError
        if data.get("error"):
            data["error"] = model_error(data["error"])
        return data
    except OSError:
        return {}
    except (TypeError, ValueError, OverflowError):
        return {"error": "Unreadable model cache. Refresh the model list."}


# What each Claude alias is for, in a picker row. The model behind the alias
# comes from the account's own answer, so the row names what will run.
CLAUDE_PICKER = (("fable", "high", "long deliverables"),
                 ("opus", "high", "complex work"),
                 ("sonnet", "medium", "everyday tasks"),
                 ("haiku", "low", "quick checks"))


def live_model_menu(worker):
    """Picker rows built from the account's own model list, or [] when there
    is none yet. Fixed presets went stale twice: a Free Codex account was
    offered two models it does not have, and a newer pair went unoffered."""
    data = load_models(worker)
    if not current_catalogue(data):
        return []
    models = [m for m in (data.get("models") or []) if isinstance(m, dict) and m.get("id")]
    rows = []
    if worker in CODEX_ROLES and models:
        top = next((m for m in models if m["id"] == data.get("default")), models[0])
        levels = top.get("efforts") or []
        wanted = [e for e in ("high", "medium") if not levels or e in levels] or \
            [top.get("default_effort") if top.get("default_effort") in levels else levels[-1]]
        if "persistent" in levels:
            wanted.append("persistent")
        for effort in wanted:
            if effort:
                rows.append({"model": top["id"], "effort": effort,
                             "text": "%s %s" % (top["id"], effort),
                             "note": "%s, %s effort: %s" % (
                                 top.get("label") or top["id"], effort,
                                 "complex work" if effort == "high" else
                                 "extended tasks, higher usage" if effort == "persistent" else "everyday tasks")})
        if len(models) > 1:
            second = next(m for m in models if m is not top)
            effort = "high" if not second.get("efforts") or "high" in second["efforts"] \
                else second.get("default_effort")
            rows.append({"model": second["id"], "effort": effort,
                         "text": " ".join(part for part in (second["id"], effort) if part),
                         "note": "%s%s: the next model it offers" % (
                             second.get("label") or second["id"],
                             ", %s effort" % effort if effort else "")})
    elif worker in CLAUDE_ROLES and (data.get("newest") or data.get("aliases")):
        # The newest that answered, not the alias: a client older than a
        # model keeps its alias on the one before (fable meant 5.1 after
        # 5.2 was out).
        chosen = dict(data.get("aliases") or {}, **(data.get("newest") or {}))
        for alias, effort, why in CLAUDE_PICKER:
            model = chosen.get(alias)
            if (model and model.startswith("claude-" + alias + "-")
                    and _ROUTE_TOKEN.fullmatch(model)
                    and (not models or any(m["id"] == model for m in models))):
                rows.append({"model": model, "effort": effort, "text": "%s %s" % (model, effort),
                             "note": "%s, %s effort: %s" % (model, effort, why)})
    return rows[:4]


def parse_model_entry(entry):
    """``model/effort``, ``model``, ``default`` or ``default/effort`` as a
    preset row, or None. ``default`` in the model position means pass no model.
    """
    if not isinstance(entry, str):
        return None
    text = entry.strip().strip("/")
    if not text:
        return None
    parts = text.split("/")
    if len(parts) > 2 or any(not _ROUTE_TOKEN.match(part) for part in parts):
        return None
    model = None if parts[0].lower() == "default" else parts[0]
    effort = parts[1] if len(parts) == 2 else None
    if model:
        shown = " ".join(part for part in (model, effort) if part)
    else:
        shown = "%s effort" % effort if effort else "default"
    key = "%s/%s" % (model or "default", effort) if effort else (model or "default")
    note = MODEL_NOTES.get(key)
    if not note:
        note = ("%s, %s effort" % (model, effort) if model and effort
                else model or ("%s reasoning effort" % effort if effort
                               else "the account's own model and effort"))
    return {"model": model, "effort": effort, "text": shown, "note": note}


def destinations(cfg=None, now=None):
    """Every worker this machine can send the next tasks to, for the picker.

    One row per enabled worker: its label, the same usage wording the brief
    uses, its headroom for sorting and a model menu. The primary is not in the
    list, because keeping the work here is not a destination.
    """
    cfg = load_config() if cfg is None else cfg
    rows = []
    for worker in WORKER_ROLES:
        if worker not in enabled_roles(cfg):
            continue
        usage = load_usage(worker)
        live = (freshness(worker, now=now, cfg=cfg) in ("fresh", "stale")
                and status_kind(worker) not in ("login", "nologin", "trust",
                                                "parser"))
        rows.append({"worker": worker,
                     "label": route_label(worker, cfg),
                     "usage": usage_summary(worker, cfg=cfg, now=now),
                     "headroom": headroom(worker, usage) if live else None,
                     "models": model_menu(worker, cfg)})
    rows.sort(key=lambda row: (row["headroom"] is None, -(row["headroom"] or 0)))
    return rows


# ---------------------------------------------------------------- writing


def write_json_atomic(path, data, mode=0o600):
    """Temp file in the same directory then rename, so a crash or a concurrent
    reader never sees half a settings file. A symlink is written through, to
    the file it points at: replacing the link itself would cut a settings file
    kept in a dotfiles folder loose from it."""
    path = os.path.realpath(path) if os.path.islink(path) else path
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=folder, prefix=".second-wind-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as out:
            json.dump(data, out, indent=2)
            out.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def write_text_atomic(path, text, mode=0o600):
    path = os.path.realpath(path) if os.path.islink(path) else path
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=folder, prefix=".second-wind-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as out:
            out.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def backup_once(path, stamped=True):
    """Back up a file we are about to edit. Two copies on purpose: one
    ``.second-wind-original`` taken the first time we ever touch this file and
    never overwritten, plus a timestamped copy per write. The original is what
    somebody wants a year later; the timestamped ones are for today.

    ``stamped=False`` takes the original only. That is for the model picker,
    which rewrites one key of its own on every refresh: a copy per refresh is
    a copy of the same file a hundred times a day.

    Returns (original_path_or_None, timestamped_path_or_None).
    """
    if not os.path.exists(path):
        return None, None
    original = path + ".second-wind-original"
    made_original = None
    if not os.path.exists(original):
        shutil.copy2(path, original)
        made_original = original
    if not stamped:
        return made_original, None
    stamped = "%s.second-wind-backup-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    shutil.copy2(path, stamped)
    prune_backups(path)
    return made_original, stamped


# How many timestamped copies of one file are kept. The original is never
# counted and never removed. Without a limit a machine that rewrote its
# settings on every refresh held three thousand copies of them.
BACKUPS_KEPT = 5


def prune_backups(path, keep=BACKUPS_KEPT):
    """Remove all but the newest timestamped backups of this file. Only names
    this module writes are matched, and a failure is never worth a word."""
    stamp = re.compile(r"^\d{8}-\d{6}$")
    prefix = path + ".second-wind-backup-"
    copies = sorted(name for name in glob.glob(glob.escape(prefix) + "*")
                    if stamp.match(name[len(prefix):]))
    removed = []
    for old in copies[:-keep] if keep > 0 else copies:
        try:
            os.unlink(old)
            removed.append(old)
        except OSError:
            pass
    return removed


# ---------------------------------------------------------------- route store

# One file per session, plus one file for the routes that are meant to apply
# everywhere. Before this, every route landed in ~/.second-wind/mode, so a route
# armed in one chat overwrote the route another chat had already set: a desktop
# arming replaced a picker route somebody was in the middle of using. The global
# file is still written for an explicit "every session" route, and still read,
# because a bare word echoed into it is the oldest way to use this tool.
EVERY_SESSION = "*"


def mode_path():
    """The global route file: a bare word, or JSON scoped to every session."""
    return os.path.join(sw_home(), "mode")


def routes_dir():
    return os.path.join(sw_home(), "routes")


def specific_session(session_id):
    """An actual chat ID. Never turn a missing or malformed scope into a global route."""
    if not isinstance(session_id, str):
        return None
    value = session_id.strip()
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", value) else None


def route_slug(session_id):
    """A session id as one filename, or None when no single session is named.

    Ids are uuids in practice. Anything else is folded to the same small set of
    characters, so an id carrying a slash or a dotted pair cannot write outside
    the routes directory.
    """
    text = str(session_id or "").strip()
    if not text or text == EVERY_SESSION:
        return None
    slug = re.sub(r"[^A-Za-z0-9._-]", "-", text)[:120]
    if not slug.strip("._-"):
        slug = "session-%s" % hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    return slug


def route_path(session_id):
    """Where this session's route lives, or None when the route is global."""
    slug = route_slug(session_id)
    return os.path.join(routes_dir(), slug + ".json") if slug else None


def route_paths():
    """Every per-session route file, by name."""
    return sorted(glob.glob(os.path.join(routes_dir(), "*.json")))


def write_mode(route, source=None, session_id=None):
    """The routing override, in the one shape every reader expects.

    Two hooks and the chat command write it now, so the keys live here rather
    than in each of them. ``source`` records which path armed the route, because
    the desktop one cannot be turned off by picking a model in a menu that runs
    no hook. ``session_id`` decides the file: a named session gets its own file
    in ``routes/``, and ``"*"`` or no session at all goes to the global file.
    """
    data = {"worker": route["worker"],
            "model": route["model"],
            "effort": route["effort"],
            "set_at": int(time.time()),
            "label": route["label"]}
    if route.get("mode"):
        data["mode"] = route["mode"]
    if source:
        data["source"] = source
    if session_id:
        data["session_id"] = str(session_id).strip()
    return write_json_atomic(route_path(session_id) or mode_path(), data)


def route_text(path):
    """A route file as written, stripped, or an empty string."""
    try:
        with open(path) as handle:
            return handle.read().strip()
    except Exception:
        return ""


def mode_text():
    """The global route file as written, stripped, or an empty string."""
    return route_text(mode_path())


def drop_mode():
    """Remove the global route. Absent is the same as removed."""
    try:
        os.unlink(mode_path())
    except OSError:
        pass


def drop_route(session_id=None):
    """Remove this session's route file. Returns the path when there was one."""
    path = route_path(session_id)
    if not path or not os.path.exists(path):
        return None
    try:
        os.unlink(path)
    except OSError:
        return None
    return path


def global_route_applies(session_id=None):
    """Whether the global file is what routes this session.

    Unreadable contents count as ours: rubbish in a file only this tool writes
    is not somebody else's decision, and clearing is the gesture that gets rid
    of it.
    """
    text = mode_text()
    if not text:
        return False
    if not text.startswith("{"):
        return True
    try:
        data = json.loads(text)
    except Exception:
        return True
    if not isinstance(data, dict):
        return True
    scope = data.get("session_id")
    scope = scope.strip() if isinstance(scope, str) and scope.strip() else None
    return (not scope or scope == EVERY_SESSION
            or scope == str(session_id or "").strip())


def clear_route(session_id=None):
    """Stop routing this session: its own file, and the global file when that is
    what was routing here. Returns the paths removed."""
    removed = []
    path = drop_route(session_id)
    if path:
        removed.append(path)
    if os.path.exists(mode_path()) and global_route_applies(session_id):
        drop_mode()
        removed.append(mode_path())
    return removed


def route_age(data, now=None, path=None):
    """Seconds since this route was armed, or None when nothing says. The
    file's own mtime stands in for a hand-written route with no timestamp."""
    now = int(time.time()) if now is None else int(now)
    try:
        stamped = int(data.get("set_at"))
    except (TypeError, ValueError, AttributeError):
        stamped = 0
    if stamped <= 0:
        try:
            stamped = int(os.path.getmtime(path or mode_path()))
        except OSError:
            return None
    return now - stamped


def route_in_file(path, session_id=None, cfg=None, now=None):
    """The route this file holds for this session, or None.

    Three shapes reach this. A bare word is global, which is the old behaviour
    and what somebody echoing into the file expects. A JSON route carries the
    session that armed it and applies only there, unless it says ``"*"`` or is
    an older file that names no session. A JSON route past ROUTE_MAX_AGE is
    deleted where it was found, because it is nobody's current decision.

    Returns ``{word, worker, model, effort, mode, label, session_id, source,
    path}``. ``word`` is what the file named, for a message that quotes it back.
    """
    text = route_text(path)
    if not text:
        return None
    if not text.startswith("{"):
        word = "".join(text.split())
        route = parse_route(word, cfg) or role_route(word, cfg)
        if not route:
            return None
        route.update({"word": route["worker"], "mode": None,
                      "session_id": None, "source": None, "path": path})
        return route
    try:
        data = json.loads(text)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    route = role_route(data.get("worker"), cfg)
    if not route:
        return None
    age = route_age(data, now=now, path=path)
    if age is not None and age > ROUTE_MAX_AGE:
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    scope = data.get("session_id")
    scope = scope.strip() if isinstance(scope, str) and scope.strip() else None
    if scope and scope != EVERY_SESSION \
            and scope != str(session_id or "").strip():
        # Somebody else's route. Left where it is: it is still their decision,
        # and this session simply is not the one it was armed for.
        return None
    label = data.get("label")
    for key in ("model", "effort", "mode"):
        value = data.get(key)
        route[key] = value.strip() if isinstance(value, str) and value.strip() \
            else None
    route.update({"word": route["worker"],
                  "label": label.strip() if isinstance(label, str)
                  and label.strip() else route["label"],
                  "session_id": scope,
                  "source": data.get("source"),
                  "path": path})
    return route


def active_route(session_id=None, cfg=None, now=None):
    """The route in force for this session, or None.

    This session's own file is read first, then the global one, so a route armed
    here beats one somebody left applying everywhere. An expired file met on the
    way is deleted.
    """
    cfg = load_config() if cfg is None else cfg
    mine = route_path(session_id)
    if mine:
        route = route_in_file(mine, session_id, cfg, now)
        if route:
            return route
    return route_in_file(mode_path(), session_id, cfg, now)


def armed_routes(cfg=None, now=None):
    """Every route armed on this machine, newest first, for ``--show``.

    A listing, not a reader: it names expired and unreadable files rather than
    deleting or hiding them, because "why is my work going there" is answered by
    seeing all of them at once.

    Rows are ``{path, scope, worker, label, model, effort, mode, source, age,
    expired, readable}``.
    """
    cfg = load_config() if cfg is None else cfg
    rows = []
    for path in [mode_path()] + route_paths():
        text = route_text(path)
        if not text:
            continue
        named = EVERY_SESSION if path == mode_path() \
            else os.path.basename(path)[:-len(".json")]
        row = {"path": path, "scope": named, "worker": None, "label": None,
               "model": None, "effort": None, "mode": None, "source": None,
               "age": None, "expired": False, "readable": True}
        if not text.startswith("{"):
            word = "".join(text.split())
            route = parse_route(word, cfg) or role_route(word, cfg) or {}
            row.update({"scope": EVERY_SESSION,
                        "worker": route.get("worker") or word,
                        "label": route.get("label"),
                        "model": route.get("model"),
                        "effort": route.get("effort"),
                        "source": "a bare word",
                        "readable": bool(route),
                        "age": route_age({}, now=now, path=path)})
            rows.append(row)
            continue
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if not isinstance(data, dict):
            row["readable"] = False
            rows.append(row)
            continue
        route = role_route(data.get("worker"), cfg) or {}
        scope = data.get("session_id")
        scope = scope.strip() if isinstance(scope, str) and scope.strip() \
            else named
        age = route_age(data, now=now, path=path)
        row.update({"scope": scope,
                    "worker": route.get("worker") or data.get("worker"),
                    "label": data.get("label") or route.get("label"),
                    "model": data.get("model"), "effort": data.get("effort"),
                    "mode": data.get("mode"), "source": data.get("source"),
                    "age": age, "readable": bool(route),
                    "expired": age is not None and age > ROUTE_MAX_AGE})
        rows.append(row)
    rows.sort(key=lambda row: (row["age"] is None, row["age"] or 0))
    return rows


def role_route(word, cfg=None):
    """A worker named the way the config and the mode file name it, in the shape
    parse_route returns. parse_route takes the picker ids and the aliases
    somebody types; this is the other spelling, the plain role name."""
    worker = ROUTE_WORKERS.get(str(word or "").strip().lower())
    if not worker:
        return None
    return {"worker": worker, "model": None, "effort": None, "mode": None,
            "label": route_label(worker, cfg)}


# ---------------------------------------------------------------- desktop store

# The desktop app keeps one JSON file per session in here, and the `cliSessionId`
# in it is the session id a hook is handed. It is the only place a name typed
# into the app's model menu shows up: that route fires no PreModelSwitch hook, so
# the prompt guard reads this instead of being told. Read only, always. Nothing
# in second-wind writes into the app's own store.
DESKTOP_STORE = os.path.join(HOME, "Library", "Application Support", "Claude",
                             "claude-code-sessions")
# How many sessions the path cache keeps. A machine that is never restarted
# would otherwise grow the file for ever, and only the current session matters.
DESKTOP_MAP_MAX = 40
# How many store files a scan reads, newest first. The store grows for ever and
# this runs at a prompt, so the work has to be bounded by something. A live
# session is among the newest by definition: the app rewrites its file as the
# session goes, and it had just written the typed model when this hook ran.
DESKTOP_SCAN_MAX = 200


def desktop_store():
    """SW_DESKTOP_STORE is read every call, so a test points the scanner at a
    fixture store and never at the real one."""
    return os.environ.get("SW_DESKTOP_STORE") or DESKTOP_STORE


def session_map_path():
    """Where the session id to store file match is remembered."""
    return os.path.join(sw_home(), "session-map.json")


def _desktop_files(store):
    """Store files, most recently written first. The session asking is the one
    that just did something, so the match is usually among the first read."""
    def when(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0
    paths = glob.glob(os.path.join(store, "*", "*", "local_*.json"))
    return sorted(paths, key=when, reverse=True)[:DESKTOP_SCAN_MAX]


def _desktop_entry(path, session_id):
    """(True, model) when this file is that session's, else (False, None).

    The raw substring test comes first on purpose. The store holds hundreds of
    files and tens of megabytes; reading the bytes costs a fraction of a second
    and parsing all of them costs several times that, at the one moment a person
    is watching the cursor. An unreadable or half-written file is skipped.
    """
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return False, None
    if ('"%s"' % session_id).encode("utf-8", "replace") not in raw:
        return False, None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return False, None
    if not isinstance(data, dict) or data.get("cliSessionId") != session_id:
        return False, None
    model = data.get("model")
    if isinstance(model, str) and model.strip():
        return True, model.strip()
    return True, None


def _remember_session(session_id, path):
    """Cache the match so the next prompt reads one file instead of the store.
    A failure here is not worth a word: the scan simply happens again."""
    known = {}
    try:
        with open(session_map_path()) as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            known = {key: value for key, value in loaded.items()
                     if isinstance(value, str)}
    except Exception:
        known = {}
    known.pop(session_id, None)
    entries = list(known.items())[-(DESKTOP_MAP_MAX - 1):] + [(session_id, path)]
    try:
        write_json_atomic(session_map_path(), dict(entries))
    except Exception:
        pass


def desktop_session_model(session_id):
    """The model the desktop app has on this session, or None.

    Typing a name into the app's model menu sets it as the session model without
    firing PreModelSwitch, so this file is the only sign that a routing name is
    sitting where a real model should be. None means no answer, whatever the
    reason: another platform, no store, no entry for this session.
    """
    session_id = str(session_id or "").strip()
    if not session_id:
        return None
    if not os.environ.get("SW_DESKTOP_STORE") and sys.platform != "darwin":
        return None
    store = desktop_store()
    if not os.path.isdir(store):
        return None
    cached = None
    try:
        with open(session_map_path()) as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            cached = loaded.get(session_id)
    except Exception:
        cached = None
    if isinstance(cached, str) and cached:
        mine, model = _desktop_entry(cached, session_id)
        if mine:
            return model
        # The cached file is gone, or the app has reused it for another session.
        # Either way it is no longer evidence, so fall through to a rescan.
    for path in _desktop_files(store):
        mine, model = _desktop_entry(path, session_id)
        if mine:
            _remember_session(session_id, path)
            return model
    return None


def _desktop_record(path):
    """One store file parsed, or None. No substring shortcut here: the caller is
    looking for a record it cannot name in advance."""
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8", "replace"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _activity(record, path):
    """When this session was last active, as a sortable number. The store's own
    field decides; a record without one falls back to the file's mtime."""
    stamp = record.get("lastActivityAt")
    if isinstance(stamp, (int, float)):
        return float(stamp)
    if isinstance(stamp, str):
        try:
            return float(stamp.strip())
        except ValueError:
            pass
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def desktop_session_here(cwd=None, now=None, *, unique=False):
    """The desktop app's record for the session running in this directory.

    A chat command has no way to ask Claude Code for its own session id, and a
    route has to be scoped to a session or it applies to all of them. The store
    is the only place the id is written down, so the record whose ``cwd`` is
    this directory and whose activity is the most recent is taken as this
    session. For changes to routing, unique=True refuses ambiguity. The most
    recently active session is not necessarily the one making this request.
    """
    if not os.environ.get("SW_DESKTOP_STORE") and sys.platform != "darwin":
        return None
    store = desktop_store()
    if not os.path.isdir(store):
        return None
    try:
        here = os.path.realpath(cwd or os.getcwd())
    except OSError:
        return None
    best, latest = None, None
    for path in _desktop_files(store):
        record = _desktop_record(path)
        if not record:
            continue
        session = record.get("cliSessionId")
        folder = record.get("cwd")
        if not isinstance(session, str) or not session.strip():
            continue
        if not isinstance(folder, str) or not folder.strip():
            continue
        try:
            if os.path.realpath(expand(folder)) != here:
                continue
        except OSError:
            continue
        if unique and best and session.strip() != best["cliSessionId"].strip():
            return None
        when = _activity(record, path)
        if latest is None or when > latest:
            best, latest = record, when
    return best


# ---------------------------------------------------------------- runtime mirror

# A LaunchAgent has no permission for ~/Documents, ~/Desktop or ~/Downloads, so
# it cannot read a skill installed in one of them and every scheduled refresh
# dies with "Operation not permitted" before its first line. Hooks are fine:
# they run inside Claude Code, which does have that permission. So the scheduled
# refresh runs from a mirror inside SW_HOME, and these are the files it needs.
# scripts/hooks/ is deliberately not mirrored.
RUNTIME_FILES = (
    "usage-refresh.sh",
    "swlib.py",
    "ptyreader.py",
    "claude-usage.py",
    "codex-status.py",
    "codex_client.py",
    "grok-usage.py",
    "cursor-usage.py",
    "antigravity-usage.py",
    "model-picker.py",
    # claude-usage.py imports it. Left out, every scheduled Claude reading
    # died on the import for nineteen days; a test now reads the imports.
    "card_json.py",
    # Reads model lists. Prompts to Claude require explicit opt-in.
    "models.py",
)


def runtime_dir():
    return os.path.join(sw_home(), "runtime")


def install_gaps():
    """Detect a linked checkout upgraded by a pre-launcher installer.
    Ignore unrecorded installs and leave unrelated launchers alone."""
    try:
        with open(os.path.join(sw_home(), "install.json")) as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return []
    installs = record.get("installs") if isinstance(record, dict) else None
    if not isinstance(installs, dict):
        return []
    for host in ("codex", "claude"):
        entry = installs.get(host)
        path = entry.get("path") if isinstance(entry, dict) else None
        if (isinstance(path, str) and os.path.isabs(path) and os.path.basename(path) == "second-wind"
                and os.path.isfile(os.path.join(path, "scripts", "second_wind.py"))):
            break
    else:
        return []
    gaps = []
    if not os.path.lexists(os.path.join(sw_home(), "bin", "second-wind")):
        gaps.append("command launcher")
    folder = runtime_dir()
    if (os.path.isfile(config_path()) and os.path.isdir(folder) and not os.path.islink(folder)
            and any(not os.path.isfile(os.path.join(folder, name)) for name in RUNTIME_FILES)):
        gaps.append("scheduled reader files")
    return gaps


def _runtime_source(skill_dir):
    """The folder to mirror from. Accepts the skill root or the scripts folder
    itself, because setup passes one and usage-refresh.sh passes the other."""
    folder = expand(skill_dir or "")
    if not folder:
        return ""
    inner = os.path.join(folder, "scripts")
    return inner if os.path.isdir(inner) else folder


def sync_runtime(skill_dir):
    """Mirror the scheduled-refresh files into ~/.second-wind/runtime.

    A file is copied only when missing, different, or missing its mode. A release
    can carry an older timestamp than an installed copy. Nothing in the mirror
    that this list does not name is ever deleted, and the source is only ever
    read. Returns ``{dir, copied, skipped, missing}``.
    """
    source = _runtime_source(skill_dir)
    target = runtime_dir()
    if os.path.islink(target):
        raise OSError("The private reader directory is a link. Check its location before refreshing.")
    os.makedirs(target, mode=0o700, exist_ok=True)
    os.chmod(target, 0o700)
    result = {"dir": target, "copied": [], "skipped": [], "missing": []}
    if not source or not os.path.isdir(source):
        result["missing"] = list(RUNTIME_FILES)
        return result
    for name in RUNTIME_FILES:
        src = os.path.join(source, name)
        dst = os.path.join(target, name)
        try:
            src_stat = os.stat(src)
        except OSError:
            result["missing"].append(name)
            continue
        try:
            dst_stat = os.stat(dst)
        except OSError:
            dst_stat = None
        if (dst_stat is not None and not os.path.islink(dst)
                and dst_stat.st_size == src_stat.st_size and dst_stat.st_mode == src_stat.st_mode):
            with open(src, "rb") as a, open(dst, "rb") as b:
                if a.read() == b.read():
                    result["skipped"].append(name)
                    continue
        handle, tmp = tempfile.mkstemp(dir=target, prefix=".second-wind-",
                                       suffix=".tmp")
        os.close(handle)
        try:
            shutil.copyfile(src, tmp)
            # Keep mode and times together, including the executable bit.
            shutil.copystat(src, tmp)
            os.replace(tmp, dst)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        result["copied"].append(name)
    return result


# ---------------------------------------------------------------- usage cache


def load_usage(role):
    """The last reading for a role, or an empty dict."""
    try:
        with open(usage_path(role)) as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return {}
        if "extra" in data and not isinstance(data["extra"], dict):
            data.pop("extra")
        return data
    except Exception:
        return {}


def logged_failures(role, *, recent=False):
    """Read this role's failures newest first. Older log lines can end
    partway through a UTF-8 character. One such line must not hide every
    profile's health findings.
    """
    try:
        with open(os.path.join(sw_home(), "log", "refresh-failures.log"), "rb") as handle:
            if recent:
                # A hook looking for a retry time needs only the tail.
                size = handle.seek(0, os.SEEK_END)
                handle.seek(max(0, size - 32768))
                if size > 32768:
                    handle.readline()
            lines = handle.readlines()[-4000:]
    except OSError:
        return
    for line in reversed(lines):
        parts = line.rstrip().split(b" ", 2)
        if len(parts) != 3 or parts[1] != role.encode():
            continue
        try:
            stamp = calendar.timegm(time.strptime(parts[0].decode("ascii"), "%Y-%m-%dT%H:%M:%SZ"))
        except (ValueError, OverflowError):
            continue
        yield stamp, parts[2].decode("utf-8", errors="replace")


def status(role):
    """The first line of the role's status file, when it is at least as new as
    the reading. An older status file describes a refresh the cache has already
    superseded, so it is dropped."""
    path = status_path(role)
    try:
        with open(path) as handle:
            message = handle.readline().strip()
        status_time = os.path.getmtime(path)
    except Exception:
        return ""
    cache = usage_path(role)
    cache_time = 0.0
    if os.path.exists(cache):
        # a corrupt cached_at must not take the caller down: the brief runs
        # inside a hook, and a hook that raises is a broken session
        try:
            stamped = float(load_usage(role).get("cached_at") or 0)
        except (TypeError, ValueError):
            stamped = 0.0
        cache_time = max(os.path.getmtime(cache), stamped)
    if status_time < cache_time:
        return ""
    # A later partial redraw can omit the retry time. Retain a still-active
    # clock only across these exact, otherwise uninformative failures.
    generic = "FAILED: Claude could not get fresh figures for this account."
    if role in CLAUDE_ROLES and message.startswith(generic):
        for stamp, previous in logged_failures(role, recent=True):
            if stamp <= cache_time or stamp < status_time - 12 * 3600:
                break
            if previous.startswith(generic):
                continue
            retry = _claude_retry_clock(previous, stamp, status_time)
            if retry:
                clock = time.strftime("%I:%M%p", time.localtime(retry)).lstrip("0").lower()
                message += " Previous check rate limited until %s." % clock
            break
    return message


def status_kind(role=None, message=None):
    """Reduce a status line to one of the vocabulary kinds."""
    if message is None:
        message = status(role) if role else ""
    upper = (message or "").strip().upper()
    if not upper:
        return "none"
    if upper.startswith("OK"):
        return "ok"
    # Ordered before the expiry test: a profile that never had a sign-in is a
    # different fault from one whose token ran out, and only the first is
    # explained by the credential living in the desktop app.
    if "NO CLI SIGN-IN" in upper:
        return "nologin"
    if "LOGIN EXPIRED" in upper:
        return "login"
    if "TRUST PROMPT" in upper:
        return "trust"
    if "PARSER MISMATCH" in upper:
        return "parser"
    if (upper.startswith(("FAILED: CLAUDE COULD NOT GET FRESH FIGURES FOR THIS ACCOUNT",
                          "FAILED: CLAUDE COULD NOT LOAD THIS ACCOUNT'S USAGE FROM ITS SERVER"))
            and "RATE LIMITED" in upper):
        return "rate-limited"
    return "failed"


def status_words(kind):
    """At most three words, for a table cell."""
    return {
        "ok": "ready",
        "login": "login expired",
        "nologin": "no CLI sign-in",
        "trust": "trust prompt blocked",
        "parser": "parser mismatch",
        "rate-limited": "usage throttled",
        "failed": "refresh failed",
        "none": "no reading yet",
    }.get(kind, "unknown")


def status_phrase(kind):
    """A sentence fragment for the session brief."""
    return {
        "login": "login expired, sign in again",
        "nologin": "no Claude Code sign-in for its reader profile",
        "trust": "a trust prompt blocked the reader",
        "parser": "the usage panel labels moved, the parser needs an update",
        "rate-limited": "Claude temporarily limited usage checks",
        "failed": "the last refresh failed",
    }.get(kind, "")


def cache_age(role, now=None):
    """Seconds since this role's reading was written, or None."""
    usage = load_usage(role)
    try:
        cached = int(usage.get("cached_at") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if cached <= 0:
        return None
    now = int(time.time()) if now is None else int(now)
    return now - cached


def freshness(role, now=None, cfg=None):
    """The one staleness rule in the codebase.

    fresh   younger than refresh.interval_minutes
    stale   older than that, still worth showing with its age
    dead    older than an hour: no figure is shown and the guard ignores it
    none    no reading at all, or a timestamp so far in the future it is junk
    """
    age = cache_age(role, now=now)
    if age is None:
        return "none"
    if age < 0:
        # small clock skew between the writer and us is not a problem
        return "fresh" if age >= -60 else "none"
    if age >= DEAD_SECONDS:
        return "dead"
    return "fresh" if age < interval_minutes(cfg) * 60 else "stale"


def _claude_retry_clock(message, written, now):
    """Read the local retry clock in Claude's own usage error.

    Anchor the clock to the original report, even after midnight. Never
    convert malformed or old messages into another day of waiting.
    """
    from datetime import datetime, timedelta

    try:
        # The client supplies only a clock. Beyond half a day the date is
        # ambiguous, so retain the ordinary refresh interval.
        if not 0 <= now - written < 12 * 3600:
            return None
        if status_kind(message=message) != "rate-limited":
            return None
        match = re.search(r"\brate limited until (1[0-2]|0?[1-9]):([0-5][0-9])\s*([ap]m)\b",
                          message, re.I)
        if not match:
            return None
        hour = int(match[1]) % 12 + (12 if match[3].lower() == "pm" else 0)
        start = datetime.fromtimestamp(written)
        clock = start.replace(hour=hour, minute=int(match[2]), second=0, microsecond=0)
        if clock < start:
            clock += timedelta(days=1)
        retry = int(clock.timestamp())
        if now < retry <= written + 12 * 3600:
            return retry
    except (OSError, ValueError, OverflowError):
        pass
    return None


def claude_usage_retry_at(role, now=None):
    """Return an active retry time, scoped to one account and reading."""
    if role not in CLAUDE_ROLES and not role.startswith("named-"):
        return None
    try:
        written = os.path.getmtime(status_path(role))
    except OSError:
        return None
    return _claude_retry_clock(status(role), written, time.time() if now is None else now)


def recently_read(role, seconds=300, now=None):
    """Whether a reader has tried this role in the last few minutes, whether
    it got a figure or a failure. The runner asks before forcing another read:
    fifty jobs a day each forcing one got an account's usage endpoint rate
    limited, and a failure retried at once only fails again. A zero interval
    skips normal spacing but still respects Claude's explicit retry time."""
    now = time.time() if now is None else now
    latest = 0.0
    for path in (usage_path(role), status_path(role)):
        try:
            latest = max(latest, os.path.getmtime(path))
        except OSError:
            pass
    return now - latest < seconds or claude_usage_retry_at(role, now=now) is not None


def _window_reset(usage, key, read_at):
    """When this window resets, as an epoch, or None when nothing says."""
    try:
        from card_json import reset_epoch
        return reset_epoch(usage.get(key + "_resets_at"), usage.get(key + "_resets"), read_at)
    except Exception:
        return None


def spent_windows(role, usage, now=None):
    """The windows of this reading that are used up and have not reset since
    it was taken, as a list of 'five_hour' and 'seven_day'.

    Exactly used up: 99.6% is not, whatever it rounds to for display. And a
    window whose reset time has passed is not either, because the allowance
    came back at that moment even though nobody has read it yet. A Codex
    month counts only when it is the sole window and has a known reset.
    """
    now = time.time() if now is None else now
    read_at = number(usage.get("cached_at")) or now
    full = []
    for key in ("five_hour", "seven_day"):
        pct = number(usage.get(key + "_pct"))
        if pct is None or pct < 100:
            continue
        resets = _window_reset(usage, key, read_at)
        if resets is not None and now >= resets:
            continue
        full.append(key)
    extra = usage.get("extra")
    if (isinstance(extra, dict) and usage.get("worker") == "codex"
            and usage.get("five_hour_pct") is None and usage.get("seven_day_pct") is None
            and number(extra.get("monthly_pct")) == 100):
        resets = _window_reset(extra, "monthly", read_at)
        if resets and resets > now:
            full.append("monthly")
    return full


def spent(role, usage=None, now=None, cfg=None):
    """True when a reading still worth showing says this account has nothing
    left. An unknown, dead or missing reading is never 'spent'."""
    if freshness(role, now=now, cfg=cfg) not in ("fresh", "stale"):
        return False
    usage = load_usage(role) if usage is None else usage
    return bool(spent_windows(role, usage, now))


def short_age(seconds):
    if seconds is None:
        return "unknown"
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "%ds" % seconds
    minutes = seconds // 60
    if minutes < 90:
        return "%dm" % minutes
    hours = minutes // 60
    if hours < 48:
        return "%dh" % hours
    return "%dd" % (hours // 24)


def number(value):
    try:
        if value is None or value == "" or isinstance(value, bool):
            return None
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def pool(usage, key):
    """Read a pool percentage from ``extra`` first, then the top level, so a
    reading written before the extra block existed still parses."""
    extra = usage.get("extra")
    found = number(extra.get(key)) if isinstance(extra, dict) else None
    return found if found is not None else number(usage.get(key))


def headroom(role, usage):
    """Percentage of the strictest reported pool still unspent, or None.

    Claude and Codex are judged on the windows the client actually printed. A
    missing window is skipped rather than fatal: the Codex status panel on some
    plans prints the weekly limit and no 5-hour line, and requiring both made
    Codex unroutable forever. Grok reports a weekly window only. Cursor reports
    monthly pools.
    """
    if not usage:
        return None
    if role in CLAUDE_ROLES or role in CODEX_ROLES:
        windows = [w for w in (number(usage.get("five_hour_pct")),
                               number(usage.get("seven_day_pct"))) if w is not None]
        # A Free Codex workspace has one monthly window and no other. It counts,
        # because a role that has dropped to Free still has to sort somewhere.
        if not windows and role in CODEX_ROLES:
            monthly = pool(usage, "monthly_pct")
            windows = [monthly] if monthly is not None else []
        if not windows:
            return None
        spent = max(windows)
    elif role == "grok":
        week = number(usage.get("seven_day_pct"))
        if week is None:
            return None
        spent = week
    elif role == "cursor":
        pools = [p for p in (pool(usage, "included_pct"), pool(usage, "auto_pct"),
                             pool(usage, "api_pct")) if p is not None]
        if not pools:
            return None
        spent = max(pools)
    else:
        return None
    return int(min(100, max(0, round(100 - spent))))


# ---------------------------------------------------------------- brief


def _windows_text(role, usage):
    if role == "cursor":
        parts = []
        for label, key in (("included", "included_pct"), ("auto", "auto_pct"),
                           ("api", "api_pct")):
            value = pool(usage, key)
            if value is not None:
                parts.append("%s %d%%" % (label, round(value)))
        return ", ".join(parts)
    parts = []
    five = number(usage.get("five_hour_pct"))
    week = number(usage.get("seven_day_pct"))
    if five is not None:
        parts.append("5h %d%%" % round(five))
    if week is not None:
        parts.append("7d %d%%" % round(week))
    if not parts and role in CODEX_ROLES and pool(usage, "monthly_pct") is not None:
        parts.append("monthly %d%%" % round(pool(usage, "monthly_pct")))
    return ", ".join(parts)


def usage_summary(role, cfg=None, now=None):
    """What the brief says about one account, after its name.

    Fresh or stale readings show the figures and their age. A dead or missing
    reading says so and says a refresh is coming, because a stale percentage
    read as current is the failure this whole tool exists to avoid. The picker's
    destination rows use the same wording, so a person reads one phrasing.
    """
    cfg = load_config() if cfg is None else cfg
    if not reading_enabled(role, cfg):
        return "no usage reading available for this sign-in"
    usage = load_usage(role)
    state = freshness(role, now=now, cfg=cfg)
    phrase = status_phrase(status_kind(role))
    figures = _windows_text(role, usage) if state in ("fresh", "stale") else ""
    if not figures:
        return phrase or "no current reading, refreshing"
    line = "%s (%s ago)" % (figures, short_age(cache_age(role, now=now)))
    if phrase:
        line += ", " + phrase
    return line


def brief_lines(cfg=None, now=None):
    """One honest line per enabled account, for the session brief."""
    cfg = load_config() if cfg is None else cfg
    return ["%s: %s" % (role_label(role, cfg), usage_summary(role, cfg=cfg, now=now))
            for role in enabled_roles(cfg)]


# ------------------------------------------------------------------ the card

# The card is drawn here, in Python, and not described to a model in prose. The
# reason is uniformity: prose asking for "small bars" produced a different
# picture every session, with the columns wandering and 98% drawn as full. A
# reading is a number, so its picture should be a function of that number and
# nothing else.
BAR_CELLS = 12
BAR_FULL = "█"                 # a filled cell
BAR_EMPTY = "░"                # spent nothing here yet
BAR_ABSENT = "·"               # this client reports no such window
BAR_EIGHTHS = "▏▎▍▌▋▊▉"  # 1/8 .. 7/8
BAR_CHARS = BAR_FULL + BAR_EMPTY + BAR_ABSENT + BAR_EIGHTHS


def usage_bar(pct, cells=BAR_CELLS):
    """A fixed-width bar for one percentage. Same number, same picture, always.

    Three guarantees, each of them an honesty rule rather than a style choice:
    0 draws empty, 100 draws full, and anything in between draws neither. That
    last one is why the eighth-block characters are here at all: 98% rounded to
    whole cells is indistinguishable from 100%, and the whole point of the panel
    is to tell those two apart. None means the client reported no such window,
    which is not the same as zero and must not look like it.
    """
    if pct is None:
        return BAR_ABSENT * cells
    pct = min(100.0, max(0.0, float(pct)))
    eighths = int(round(pct / 100.0 * cells * 8))
    if pct > 0:
        eighths = max(1, eighths)
    if pct < 100:
        eighths = min(cells * 8 - 1, eighths)
    full, remainder = divmod(eighths, 8)
    bar = BAR_FULL * full
    if remainder:
        bar += BAR_EIGHTHS[remainder - 1]
    return bar + BAR_EMPTY * (cells - len(bar))


def _pct_cell(pct):
    return "n/a".rjust(4) if pct is None else ("%d%%" % round(pct)).rjust(4)


def model_week_note(usage):
    """A weekly window named after one model, for the end of that role's row.

    Some plans carry a per-model week alongside the all-models one, and it can
    be much the fuller of the two. It is not shown as a bar because it is not
    one of the two columns, and putting it in a column would invite reading it
    as the weekly figure. Shown highest first, because that is the one that
    decides whether to change model.

    Untouched (0%) is left off. A model week nobody has spent anything from
    carries no signal about where to route the next task, which is the only
    reason this note exists, so it is noise on every row that has one until
    the day it is not. `--verify` still shows a 0% window: that command is
    checking the parser against the panel, not deciding where work should go.
    """
    weeks = (usage.get("extra") or {}).get("model_weeks") or {}
    if not isinstance(weeks, dict):
        return ""
    rows = []
    for name, window in weeks.items():
        pct = number(window.get("pct")) if isinstance(window, dict) else None
        if pct:
            rows.append((pct, "%s week %d%%" % (name, round(pct))))
    return ", ".join(text for _, text in sorted(rows, reverse=True))


def _is_monthly_only(role, usage):
    """True for a Codex Free workspace: no 5-hour or weekly window, one
    monthly one instead. Shared between brief_card's row choice and
    reset_note, so the two never pick different windows to talk about."""
    return (role in CODEX_ROLES and number(usage.get("five_hour_pct")) is None
            and number(usage.get("seven_day_pct")) is None
            and pool(usage, "monthly_pct") is not None)


# Full and short month names, so a reset string is recognised whichever way
# the client spelled it (Grok writes "September", everyone else "Sep").
# Longest first: alternation tries left to right, and "sep" would otherwise
# swallow the first three letters of "september" and leave the parse to fail
# on the "tember" that follows rather than backtrack into the longer name.
_MONTH_NAMES = {
    "january": "Jan", "february": "Feb", "march": "Mar", "april": "Apr",
    "may": "May", "june": "Jun", "july": "Jul", "august": "Aug",
    "september": "Sep", "october": "Oct", "november": "Nov",
    "december": "Dec", "jan": "Jan", "feb": "Feb", "mar": "Mar",
    "apr": "Apr", "jun": "Jun", "jul": "Jul", "aug": "Aug", "sep": "Sep",
    "sept": "Sep", "oct": "Oct", "nov": "Nov", "dec": "Dec",
}
_MONTHS_PATTERN = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))
_RESET_MONTH_DAY = re.compile(r"\b(%s)\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b"
                              % _MONTHS_PATTERN, re.I)
_RESET_DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(%s)\b"
                              % _MONTHS_PATTERN, re.I)
_RESET_TIME_12H = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b", re.I)
_RESET_TIME_24H = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")


def _normalize_reset(text):
    """A reset string reworded into one shape whichever client wrote it:
    ``HH:MM Mon D``, 24-hour, or a bare ``Mon D`` when the source gave no
    time at all (Cursor's pools reset on a date with no time of day).

    Every client phrases this differently: Claude writes "Sep 21 at 3am",
    Codex "16:17 on 19 Sep", Grok "September 18, 13:11". Read as prose those
    are three orderings and two clock conventions for the same fact, which is
    the inconsistency this exists to remove. Parsed once here rather than
    guessed at per client: a month name and a day number are found in
    whichever order they came in, a time is read as 12-hour with am/pm or
    24-hour, whichever is present, and the two are put back together in one
    order. A string this does not recognise is returned exactly as given
    rather than mangled, since a wrong reformat is worse than an unfamiliar
    one.
    """
    match = _RESET_MONTH_DAY.search(text)
    if match:
        month, day = match.group(1), match.group(2)
    else:
        match = _RESET_DAY_MONTH.search(text)
        if not match:
            return text
        day, month = match.group(1), match.group(2)
    month = _MONTH_NAMES.get(month.lower())
    if not month:
        return text
    date_part = "%s %d" % (month, int(day))

    hour = minute = None
    twelve = _RESET_TIME_12H.search(text)
    if twelve:
        hour = int(twelve.group(1)) % 12
        minute = int(twelve.group(2) or 0)
        if twelve.group(3).lower() == "pm":
            hour += 12
    else:
        full = _RESET_TIME_24H.search(text)
        if full:
            hour, minute = int(full.group(1)), int(full.group(2))
    if hour is None:
        return date_part
    return "%02d:%02d %s" % (hour, minute, date_part)


def reset_note(role, usage):
    """When the window this row's figure came from resets, for the end of
    that role's row.

    Always the weekly window, except Cursor, which has no weekly window and
    reports its pools' shared reset instead, and a Codex Free workspace, whose
    only window is the monthly one. Reworded to one shape by
    `_normalize_reset` so every row reads the same way regardless of which
    client wrote it, after a trim of the trailing timezone parenthetical
    Claude appends, which the panel does not need repeated on every row.
    """
    extra = usage.get("extra") or {}
    if role == "cursor":
        resets = extra.get("resets")
    elif _is_monthly_only(role, usage):
        resets = extra.get("monthly_resets")
    else:
        resets = usage.get("seven_day_resets")
    resets = _known(resets)
    if not resets:
        return ""
    resets = re.sub(r"\s*\([^()]*\)\s*$", "", resets).strip()
    resets = _normalize_reset(resets)
    return "resets %s" % resets if resets else ""


def spent_reset_note(role, usage):
    """When a spent account has allowance again: the 5-hour window's reset
    when that is the one that ran out, since it comes back first, and the
    row's own reset otherwise."""
    five, week = number(usage.get("five_hour_pct")), number(usage.get("seven_day_pct"))
    soon = _known(usage.get("five_hour_resets"))
    # Only when the week still has room: with both used up, the 5-hour reset
    # brings nothing back.
    if five is not None and five >= 100 and soon and (week is None or week < 100):
        soon = re.sub(r"\s*\([^()]*\)\s*$", "", soon).strip()
        return "resets %s" % _normalize_reset(soon)
    return reset_note(role, usage)


# ------------------------------------------------------------ field notes

# A test round's diary: what setup did, what the readers reported over time,
# what routed where, and what the tester had to do to get past something. It
# carries process, never content: no prompt, no reply, no directory name, no
# address. Off unless the config says so, and the report is the only reader.
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def field_notes_enabled(cfg=None):
    cfg = load_config() if cfg is None else cfg
    return (cfg.get("field_notes") or {}).get("enabled") is True


def field_notes_path():
    return os.path.join(sw_home(), "field-notes.jsonl")


def scrub(value):
    """Addresses become <account> and the home directory becomes ~, in every
    string of a nested value. Run at write time, so the file on disk is already
    safe to send rather than safe only after a report has been over it."""
    if isinstance(value, str):
        if HOME and HOME != "/":
            value = value.replace(HOME, "~")
        return EMAIL_RE.sub("<account>", value)
    if isinstance(value, dict):
        return {str(k): scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value


# What a diary row may carry, by event, and how each value is coerced. Anything
# not listed here is dropped before it reaches the file, whatever a caller passed.
# The promise to testers ("no prompt, reply, path, project name or address") is
# kept by this table, not by the care of each call site.
_WORD = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_HOME_DOTDIR = re.compile(r"^~/\.[A-Za-z0-9_.-]{1,60}$")
_KEPT_VALUES = {"on", "off", "auto", "review", "work", "relief", "worker", "reviewer"}
# The settings carry() can report as changed. Names, never values.
FIELD_SETTINGS = {
    "primary label", "secondary label", "five-hour threshold", "seven-day threshold",
    "refresh interval", "timeout", "model picker", "picker routes", "picker models",
    "codex directory", "codex2 directory", "codex3 directory",
    "codex label", "codex2 label", "codex3 label", "codex full access", "field notes",
}
FIELD_EVENTS = {
    "setup": {"command": "word", "args": "args", "result": "int"},
    "write": {"level": "word", "workers": "roles", "changed": "settings", "forced": "bool"},
    "check": {"faults": "codes", "warnings": "codes"},
    "refresh": {"outcomes": "outcomes"},
    "route": {"source": "word", "worker": "role", "model": "token", "effort": "token",
              "mode": "word"},
    "handover": {"reason": "word", "windows": "words", "workers": "roles"},
    "note": {"text": "text"},
}
# A --check line reduced to what kind of thing it reports. The line itself can
# name a directory, an account or a version, so only the kind is kept.
FAULT_CODES = (
    ("signed in as", "sign-in-changed"),
    ("not trusted", "workdir-not-trusted"), ("does not trust", "workdir-not-trusted"),
    ("does not exist", "directory-missing"),
    ("not on path", "command-missing"),
    ("not signed in", "not-signed-in"), ("login", "not-signed-in"),
    ("no cli sign-in", "not-signed-in"),
    ("status line", "statusline"),
    ("hook", "hooks"),
    ("launchd", "launchd"), ("scheduled", "launchd"),
    ("reading is", "reading-stale"), ("over an hour old", "reading-stale"),
    ("now,", "client-version-moved"),
    ("jq", "jq-missing"),
    ("no-failover", "failover-off"),
)


def fault_code(text):
    lowered = str(text or "").lower()
    for needle, code in FAULT_CODES:
        if needle in lowered:
            return code
    return "other"


def safe_args(argv):
    """A setup command line as the diary keeps it. Flags stay. A value stays
    only when it is one of the fixed words setup takes, a number, or a dotfile
    directory directly under the home folder written as ~/.name. Everything
    else, a label, a path anywhere else, a picker string, becomes <value> or
    <path>. `--flag=value` is split so the value gets the same treatment."""
    out = []
    for arg in [str(a) for a in (argv or [])]:
        if arg.startswith("--"):
            flag, sep, value = arg.partition("=")
            out.append(flag if re.match(r"^--[a-z0-9-]{1,40}$", flag) else "<flag>")
            if sep:
                out.append(_safe_value(value))
            continue
        out.append(_safe_value(arg))
    return out


def _safe_value(value):
    text = str(value)
    if text in _KEPT_VALUES or re.match(r"^[0-9]{1,6}$", text):
        return text
    if text.startswith(("/", "~")):
        short = tilde(text)
        return short if _HOME_DOTDIR.match(short) else "<path>"
    return "<value>"


def _coerce(kind, value):
    if value is None:
        return None
    if kind == "word":
        return value if isinstance(value, str) and _WORD.match(value) else "<value>"
    if kind == "words":
        return [v for v in (_coerce("word", x) for x in value) if v] \
            if isinstance(value, (list, tuple)) else []
    if kind == "int":
        return int(value) if isinstance(value, (int, bool)) else None
    if kind == "bool":
        return bool(value)
    if kind == "role":
        return value if value in ROLES else "<role>"
    if kind == "roles":
        return [v for v in value if v in ROLES] if isinstance(value, (list, tuple)) else []
    if kind == "token":
        return value if isinstance(value, str) and _ROUTE_TOKEN.match(value) else "<value>"
    if kind == "settings":
        return [v for v in value if isinstance(v, str) and v in FIELD_SETTINGS] \
            if isinstance(value, (list, tuple)) else []
    if kind == "codes":
        return [fault_code(v) for v in value] if isinstance(value, (list, tuple)) else []
    if kind == "outcomes":
        return {role: (kind_ if kind_ in STATUS_KINDS else "other")
                for role, kind_ in value.items() if role in ROLES} \
            if isinstance(value, dict) else {}
    if kind == "args":
        return safe_args(value)
    if kind == "text":
        return scrub(str(value))
    return None


def field_note(event, cfg=None, **data):
    """Append one event when field notes are on. Never raises: this runs inside
    hooks and readers, and a diary must not take a session down. An event or a
    key not in FIELD_EVENTS is dropped, not written."""
    try:
        cfg = load_config() if cfg is None else cfg
        if not field_notes_enabled(cfg):
            return False
        allowed = FIELD_EVENTS.get(str(event))
        if allowed is None:
            return False
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "event": str(event)}
        for key, kind in allowed.items():
            if key in data:
                row[key] = _coerce(kind, data[key])
        os.makedirs(sw_home(), exist_ok=True)
        # Created with the mode it will keep, rather than chmod'd after a write
        # under whatever umask the calling hook happened to have.
        fd = os.open(field_notes_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as handle:
            handle.write(json.dumps(row) + "\n")
        _trim_field_notes()
        return True
    except Exception:
        return False


# The diary is for a test round, not for ever. Past this size the older half
# goes; a refresh event every quarter of an hour otherwise grows it without end.
FIELD_NOTES_MAX_BYTES = 1000000


def _trim_field_notes():
    path = field_notes_path()
    if os.path.getsize(path) <= FIELD_NOTES_MAX_BYTES:
        return
    with open(path) as handle:
        lines = handle.readlines()
    write_text_atomic(path, "".join(lines[len(lines) // 2:]))


def load_field_notes():
    rows = []
    try:
        with open(field_notes_path()) as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return rows


def field_note_refresh(cfg=None):
    """One event per refresh run: the status kind each reader reported. The
    status files are overwritten every run, so without this the diary would
    only ever hold the latest reading."""
    cfg = load_config() if cfg is None else cfg
    outcomes = {}
    for role in enabled_roles(cfg):
        if reading_enabled(role, cfg):
            outcomes[role] = status_kind(role)
    return field_note("refresh", cfg=cfg, outcomes=outcomes)


# ------------------------------------------------------------ antigravity

# The Gemini desktop app bundles the Antigravity CLI without putting it on PATH.
GEMINI_APP_AGY = "/Applications/Gemini.app/Contents/Helpers/agy"


def agy_path(profile):
    """The agy to run for an account: its own binary, then PATH, then the
    Gemini app's copy. None when there is none."""
    configured = profile.get("binary")
    if configured:
        path = expand(configured)
        return path if os.path.isfile(path) and os.access(path, os.X_OK) else None
    found = shutil.which("agy")
    if found:
        return found
    return GEMINI_APP_AGY if os.access(GEMINI_APP_AGY, os.X_OK) else None


def agy_features(binary, env, *, check_login=False):
    """Query help first. An old client can treat an unknown command as a prompt."""
    def help_text(*args):
        try:
            done = subprocess.run([binary, *args], env=env, text=True, input="", capture_output=True,
                                  timeout=6, check=False, start_new_session=True)
            return done.stdout + done.stderr if done.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    help_page = help_text("--help")
    features = set()
    if re.search(r"^\s*usage\s+.*\bquota\b", help_page, re.M | re.I):
        features.add("usage")
    if re.search(r"^\s*--disable-slash-commands\b", help_page, re.M):
        features.add("disable-slash-commands")
    if (check_login and re.search(r"^\s*login\s+", help_page, re.M)
            and re.search(r"^\s*help\s+", help_page, re.M)
            and re.search(r"^\s*--status\b", help_text("help", "login"), re.M)):
        features.add("login-status")
    return features


def antigravity_home_env(env, profile):
    """Point agy at an account's own HOME, where its sign-in lives.

    macOS finds no keychain under a substitute HOME, so agy's hourly token
    save made the system ask, every hour, where to store "antigravity". The
    real keychain is no answer: agy names its item the same for every
    account, so a second account there would overwrite the first. agy's own
    file storage is, and agy chooses it by itself in an SSH session, which
    is the one switch it offers. Accounts without a home keep the keychain.
    """
    if profile.get("home"):
        env["HOME"] = expand(profile["home"])
        env["SSH_CONNECTION"] = "127.0.0.1 0 127.0.0.1 0"
    return env


def antigravity_accounts(cfg=None):
    cfg = load_config() if cfg is None else cfg
    accounts = cfg.get("accounts") or {}
    return [name for name in sorted(accounts)
            if isinstance(accounts[name], dict) and accounts[name].get("kind") == "antigravity"]


def antigravity_usage_path(name):
    return os.path.join(sw_home(), "usage-antigravity-%s.json" % re.sub(r"[^A-Za-z0-9_-]", "-", name))


def load_antigravity_usage(name):
    try:
        with open(antigravity_usage_path(name)) as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return {}
        groups = data.get("groups")
        if not isinstance(groups, list):
            groups = []
        data["groups"] = [g for g in groups if isinstance(g, dict)]
        for group in data["groups"]:
            if not isinstance(group.get("buckets"), list):
                group["buckets"] = []
            group["buckets"] = [b for b in group["buckets"] if isinstance(b, dict)]
        return data
    except Exception:
        return {}


def antigravity_reset(value):
    """An agy reset time, '2026-11-03T15:44:39Z', in the panel's own shape."""
    try:
        stamp = time.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
        local = time.localtime(calendar.timegm(stamp))
    except (TypeError, ValueError, OverflowError):
        return ""
    return "%s %d" % (time.strftime("%H:%M %b", local), local.tm_mday)


def _antigravity_windows(group):
    windows = {}
    for bucket in group.get("buckets") or []:
        if bucket.get("window") in ("5h", "weekly"):
            windows[bucket["window"]] = bucket
    return windows


def antigravity_main_group(usage):
    """Gemini's own pool drives the row, because it is the one with both
    windows on every plan seen; the others go in the note."""
    groups = usage.get("groups") or []
    for group in groups:
        if str(group.get("name", "")).startswith("Gemini Models"):
            return group
    return groups[0] if groups else None


def antigravity_group_note(group):
    """'Gemini 4 Argon week 1%', or nothing when the pool is untouched, the
    same rule model_week_note follows."""
    parts = []
    for window, word in (("5h", "5h"), ("weekly", "week")):
        bucket = _antigravity_windows(group).get(window)
        if bucket is not None and number(bucket.get("used_pct")):
            parts.append("%s %d%%" % (word, round(number(bucket["used_pct"]))))
    return "%s %s" % (group.get("name"), " ".join(parts)) if parts else ""


def antigravity_summary(usage):
    """One line per reading, for the reader's own output."""
    if usage.get("error"):
        return "FAILED: %s" % usage["error"]
    parts = []
    for group in usage.get("groups") or []:
        cells = []
        for window, word in (("5h", "5h"), ("weekly", "week")):
            bucket = _antigravity_windows(group).get(window)
            if bucket is not None:
                cells.append("%s %d%% used" % (word, round(number(bucket.get("used_pct")) or 0)))
        parts.append("%s: %s" % (group.get("name"), ", ".join(cells) or "no windows"))
    return "; ".join(parts) or "no pools reported"


def brief_card(cfg=None, now=None):
    """The usage panel, as lines to be reproduced verbatim.

    One row per enabled account, a fixed label column, and the same two windows
    in the same two columns on every row, so the rows can be compared by eye.
    Cursor spans, because monthly pools are not the 5-hour and weekly windows
    and pretending otherwise would file a number under the wrong heading. Rows
    with no usable reading carry the reason instead of a bar, never a stale
    figure redrawn as if it were current.

    An account with a reading takes two lines. The first holds only what is
    compared across accounts, the label and the figures, so the eye can run
    down the columns without a note of one account pushing into the next. The
    second, indented to the label's width and printed only when there is
    something to say, holds what is read per account: the reset for the window
    driving the row (weekly, or monthly for Cursor and a Codex Free workspace),
    a reader fault, a changed sign-in, a per-model week. None of those is a
    column, because each varies too much in length between clients to sit in a
    fixed-width cell, and on the first line they made it long enough to wrap.
    """
    cfg = load_config() if cfg is None else cfg
    roles = enabled_roles(cfg) + named_readers(cfg)
    agy = antigravity_accounts(cfg)
    if not roles and not agy:
        return []
    labels = {name: panel_profile(name, cfg)[2] for name in roles}
    agy_labels = {name: str((cfg["accounts"][name]).get("label") or name) for name in agy}
    width = max(len(label) for label in [*labels.values(), *agy_labels.values()])

    def note_line(notes):
        notes = [note for note in notes if note]
        return ["%s  %s" % (" " * width, " · ".join(notes))] if notes else []

    rows, ages = [], []
    for name in roles:
        key, role, _, readable = panel_profile(name, cfg)
        label = labels[name].ljust(width)
        if not readable:
            rows.append("%s  no usage reading available for this sign-in" % label)
            continue
        usage = load_usage(key)
        state = freshness(key, now=now, cfg=cfg)
        if key != name and named_mismatch(name, cfg, usage):
            rows.append("%s  identity mismatch, check the sign-in" % label)
            continue
        if state not in ("fresh", "stale"):
            reason = status_phrase(status_kind(key)) or ("no current reading, refreshing" if key == name
                                                       else "refresh with usage %s --refresh" % name)
            rows.append("%s  %s" % (label, reason))
            continue
        age = cache_age(key, now=now)
        if age is not None:
            ages.append(age)
        if role == "cursor":
            pools = ", ".join(
                "%s %d%%" % (name, round(value))
                for name, key in (("included", "included_pct"), ("auto", "auto_pct"),
                                  ("api", "api_pct"))
                for value in [pool(usage, key)] if value is not None)
            row = "%s  monthly pools: %s" % (label, pools or "none reported")
            rows.append(row)
            rows.extend(note_line([reset_note(role, usage)]))
            continue
        five, week = number(usage.get("five_hour_pct")), number(usage.get("seven_day_pct"))
        notes = [reset_note(role, usage), status_phrase(status_kind(key)),
                 identity_drift(role, cfg, now=now) if key == name else None,
                 plan_change_note(role, now=now) if key == name else None,
                 model_week_note(usage)]
        if _is_monthly_only(role, usage):
            # A Free workspace: one monthly window, which is not the 5-hour or
            # the weekly column, so it spans like the Cursor pools do.
            row = "%s  monthly limit %d%% used" % (label, round(pool(usage, "monthly_pct")))
            rows.append(row)
            rows.extend(note_line(notes))
            continue
        cells = [usage_bar(five), usage_bar(week)]
        pcts = [_pct_cell(five), _pct_cell(week)]
        row = "%s  %s %s  %s %s" % (label, cells[0], pcts[0], cells[1], pcts[1])
        # A reader fault or a changed sign-in goes on the row it belongs to. The
        # figures are still shown, because they are real; what the note says is
        # whose figures they are.
        rows.append(row)
        rows.extend(note_line(notes))

    # Antigravity accounts are named accounts, not roles, and have one reader.
    current = time.time() if now is None else now
    for name in agy:
        label = agy_labels[name].ljust(width)
        usage = load_antigravity_usage(name)
        if not usage:
            rows.append("%s  no current reading, refreshing" % label)
            continue
        read_at = number(usage.get("read_at"))
        if read_at is None or read_at > current + 60 or current - read_at >= ANTIGRAVITY_DEAD_SECONDS:
            # Kept through an offline spell, or written by nobody knows what:
            # either way not a figure to draw as if it were current.
            rows.append("%s  no current reading, refreshing" % label)
            continue
        ages.append(max(0, current - read_at))
        if usage.get("error"):
            rows.append("%s  usage reading failed: %s" % (label, str(usage["error"])[:80]))
            continue
        main = antigravity_main_group(usage)
        windows = _antigravity_windows(main or {})
        five = number((windows.get("5h") or {}).get("used_pct"))
        week = number((windows.get("weekly") or {}).get("used_pct"))
        reset = antigravity_reset((windows.get("weekly") or {}).get("reset_time"))
        notes = [antigravity_group_note(group) for group in usage.get("groups") or []
                 if group is not main]
        notes.append("resets %s" % reset if reset else "")
        rows.append("%s  %s %s  %s %s" % (label, usage_bar(five), _pct_cell(five),
                                          usage_bar(week), _pct_cell(week)))
        rows.extend(note_line(notes))

    header = "%s  %s  %s" % (" " * width,
                             "5-hour used".ljust(BAR_CELLS + 5),
                             "weekly used".ljust(BAR_CELLS + 5))
    lines = [header.rstrip()] + rows
    if ages:
        oldest, newest = short_age(max(ages)), short_age(min(ages))
        lines.append("Readings %s old." % oldest if oldest == newest
                     else "Readings %s to %s old." % (newest, oldest))
    return lines


# ---------------------------------------------------------------- session


def is_primary_session():
    """True when this process belongs to the primary profile.

    Compares resolved paths. A symlinked profile directory is the same profile,
    and the guard installed in the secondary uses this to exit immediately.
    """
    cfg = load_config()
    configured = (cfg.get("primary") or {}).get("config_dir")
    if not configured:
        return False
    here = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    try:
        return os.path.realpath(expand(here)) == os.path.realpath(expand(configured))
    except OSError:
        return False


def notify(title, body, key, window_seconds=3600, detached=True):
    """Send one macOS notification per key per window. Returns True when it was
    started. No-op off macOS, and never raises: a failed notification must not
    take a hook down with it.

    Detached is the default because every caller is a hook, and a hook is in the
    way of somebody's prompt. So the dedupe stamp is written first and osascript
    is started with no wait at all: a slow notification centre then costs the
    session nothing. Pass detached=False only where the caller genuinely needs
    to know osascript finished.
    """
    stamp = os.path.join(sw_home(), "notify-%s.stamp" % re.sub(r"[^A-Za-z0-9_.-]", "-", key))
    try:
        if os.path.exists(stamp):
            with open(stamp) as handle:
                seen = handle.read()
            age = time.time() - os.path.getmtime(stamp)
            if seen == body and age < window_seconds:
                return False
    except Exception:
        pass
    if detached:
        # Stamp before starting, so the dedupe holds even though nothing is
        # waiting to see whether osascript worked.
        try:
            os.makedirs(sw_home(), exist_ok=True)
            write_text_atomic(stamp, body)
        except Exception:
            pass
    if sys.platform != "darwin":
        return False

    def quote(text):
        return str(text).replace("\\", "\\\\").replace('"', '\\"')

    script = 'display notification "%s" with title "%s"' % (quote(body), quote(title))
    try:
        if detached:
            subprocess.Popen(["osascript", "-e", script],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True,
                             cwd="/")
            return True
        subprocess.run(["osascript", "-e", script], timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        return False
    try:
        os.makedirs(sw_home(), exist_ok=True)
        write_text_atomic(stamp, body)
    except Exception:
        pass
    return True


# ---------------------------------------------------------------- clients


CLIENT_COMMANDS = (
    ("claude", "claude"),
    ("codex", "codex"),
    ("grok", "grok"),
    ("cursor", "cursor-agent"),
)


def _version_of(command):
    binary = shutil.which(command)
    if not binary:
        return ""
    try:
        done = subprocess.run([binary, "--version"], capture_output=True, text=True, env=client_env(),
                              timeout=10)
    except Exception:
        return ""
    text = (done.stdout or done.stderr or "").strip()
    match = re.search(r"\d+\.\d+(?:[.\-][0-9A-Za-z]+)*", text)
    return match.group(0) if match else text.splitlines()[0].strip() if text else ""


def client_versions():
    """Installed version of each supported client, empty string when absent."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip((name for name, _ in CLIENT_COMMANDS),
                        pool.map(_version_of, (command for _, command in CLIENT_COMMANDS))))


# The ChatGPT desktop app carries a Codex CLI of its own and updates it with the
# app, so it is often the newest Codex client on the machine.
CHATGPT_APP_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
_VERSION = re.compile(r"(\d+(?:\.\d+)+)(?:-([0-9A-Za-z.-]+))?")


def version_text(text):
    """The version in a client's version string without the words round it, so
    "codex-cli 0.160.0" is 0.160.0, or "" when there is none."""
    match = _VERSION.search(text or "")
    return match.group(0) if match else ""


def version_key(text):
    """A client version as something that sorts, or None when there is none.

    Numeric, so 0.159.10 comes after 0.159.9, and a pre-release before its
    release, as semver has it: 0.160.0-alpha.1 is older than 0.160.0.
    """
    match = _VERSION.search(text or "")
    if not match:
        return None
    numbers = [int(part) for part in match.group(1).split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    tag = match.group(2)
    parts = tuple((0, int(part)) if part.isdigit() else (1, part)
                  for part in tag.split(".")) if tag else ()
    return tuple(numbers), 0 if tag else 1, parts


def codex_cache_version(home):
    """The client_version that last fetched this Codex home's model list, or ""
    when there is no list to read."""
    try:
        with open(os.path.join(home, "models_cache.json")) as handle:
            data = json.load(handle)
    except Exception:
        return ""
    version = data.get("client_version") if isinstance(data, dict) else ""
    return version if isinstance(version, str) else ""


def newer_codex_clients(installed, cfg=None):
    """Where this machine shows a newer Codex client than ``installed``, as
    ``(version, where)`` pairs, newest first.

    OpenAI offers a new model only to a client new enough to ask for it, and
    refuses an older one as "not supported when using Codex with a ChatGPT
    account", which reads as the plan when it is the client. Each Codex home's
    models_cache.json records the client that last fetched it, and the ChatGPT
    app carries its own CLI, so either can show that the codex on PATH is
    behind. Empty when ``installed`` is unknown: there is nothing to compare.
    """
    mine = version_key(installed)
    if mine is None:
        return []
    cfg = load_config() if cfg is None else cfg
    homes = [os.path.join(HOME, ".codex")]
    for role in CODEX_ROLES:
        home = codex_home(role, cfg)
        if home and home not in homes:
            homes.append(home)
    # Bare versions only: the update line is built from whichever comes first.
    seen = [(version_text(codex_cache_version(home)),
             tilde(os.path.join(home, "models_cache.json"))) for home in homes]
    seen.append((version_text(_version_of(CHATGPT_APP_CODEX)), "the ChatGPT app"))
    newer = [(version, where) for version, where in seen
             if version and version_key(version) > mine]
    return sorted(newer, key=lambda pair: version_key(pair[0]), reverse=True)


def _npm_update_line(binary, name, version):
    """``npm install -g name@version`` through the npm beside ``binary``, or
    None unless npm installed it there.

    An npm in the same folder proves nothing on its own: Homebrew keeps its
    links and its own npm side by side. So the link also has to lead into npm's
    node_modules/<name>. npm -g installs into the prefix of whichever npm runs
    it, and the npm beside the client PATH finds is the one that installed it;
    any other would put the update in another prefix, and PATH would go on
    finding the old client.
    """
    folder = os.path.dirname(binary or "")
    package = os.path.join("node_modules", *name.split("/")) + os.sep
    if (not folder or not os.path.exists(os.path.join(folder, "npm"))
            or package not in os.path.realpath(binary)):
        return None
    # Inside double quotes sh still expands $, ` and \, and a " ends the string,
    # so each is escaped and the folder reaches PATH as it is.
    under_home = folder.startswith(HOME + os.sep)
    literal = re.sub(r'([\\"$`])', r"\\\1",
                     folder[len(HOME):] if under_home else folder)
    return 'PATH="%s%s:$PATH" npm install -g %s@%s' % (
        "$HOME" if under_home else "", literal, name, version)


def _from_homebrew(binary):
    """Whether Homebrew installed the client PATH finds, from where its link
    leads: Homebrew keeps formulae in a Cellar and casks in a Caskroom."""
    if not binary:
        return False  # realpath("") is the working directory, not an answer
    target = os.path.realpath(binary)
    return any(os.sep + folder + os.sep in target
               for folder in ("Cellar", "Caskroom"))


def codex_update_command(version, binary=None):
    """The line that brings the codex on PATH up to ``version``. Homebrew goes
    to its own newest build rather than a named one, as near as it can get."""
    binary = binary or shutil.which("codex") or ""
    if _from_homebrew(binary):
        return "brew upgrade codex"
    return (_npm_update_line(binary, "@openai/codex", version)
            or "npm install -g @openai/codex@%s" % version)


# The Claude desktop app downloads its own builds of Claude Code into this
# folder under the home directory, one folder per version, and marks each one
# it has finished checking with a .verified file.
CLAUDE_DESKTOP_BUILDS = os.path.join("Library", "Application Support", "Claude",
                                     "claude-code")


def newer_claude_clients(installed):
    """Where this machine shows a newer Claude Code than ``installed``, as
    ``(version, where)`` pairs, newest first.

    Anthropic refuses a model newer than the client with the version it needs,
    and an older client's aliases keep their old targets. The desktop app keeps
    its builds current, so one newer than the claude on PATH is the sign. Only a
    build the app has finished checking counts, so a half-done download cannot
    raise the alarm. Empty when ``installed`` is unknown.
    """
    mine = version_key(installed)
    if mine is None:
        return []
    folder = os.path.join(HOME, CLAUDE_DESKTOP_BUILDS)
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    # A set, because two folders can hold one version, and the app is one place.
    seen = {version_text(name) for name in names
            if os.path.exists(os.path.join(folder, name, ".verified"))}
    newer = [(version, "the Claude desktop app") for version in seen
             if version and version_key(version) > mine]
    return sorted(newer, key=lambda pair: version_key(pair[0]), reverse=True)


def claude_update_command(version, binary=None):
    """The line that brings the claude on PATH up to ``version``: the npm beside
    it when npm installed it, Homebrew when Homebrew did, and otherwise Claude
    Code's own installer asked for that version, because `claude update` only
    moves to the newest build on its channel."""
    binary = binary or shutil.which("claude") or ""
    if _from_homebrew(binary):
        return "brew upgrade claude-code"
    return (_npm_update_line(binary, "@anthropic-ai/claude-code", version)
            or "claude install %s" % version)


def has_jq():
    return shutil.which("jq") is not None


# ---------------------------------------------------------------- command line


def _main(argv):
    """Three jobs, all for usage-refresh.sh: keep the runtime mirror current
    when it is running from the skill folder, record one field-notes event per
    refresh run, and settle a plan that changed under the same sign-in."""
    if len(argv) == 2 and argv[1] == "--settle-plans":
        settle_plans()
        return 0
    if len(argv) == 2 and argv[1] == "--field-note-refresh":
        return 0 if field_note_refresh() or not field_notes_enabled() else 1
    if len(argv) == 3 and argv[1] == "--sync-runtime":
        try:
            result = sync_runtime(argv[2])
            if result["missing"]:
                raise ValueError("Missing " + ", ".join(result["missing"]))
        except Exception as problem:
            sys.stderr.write("swlib: could not mirror the runtime files: %s\n"
                             % problem)
            return 1
        return 0
    sys.stderr.write("usage: swlib.py --sync-runtime <skill directory> | "
                     "--field-note-refresh | --settle-plans\n")
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
