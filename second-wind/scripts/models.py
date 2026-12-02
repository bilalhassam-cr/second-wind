#!/usr/bin/env python3
"""Check each account's model: still offered, the newest it has, and a
thinking level the model takes.

  models.py --refresh [--force] [--only NAME ...] [--cwd DIR]
  models.py --print
  models.py --set NAME MODEL [--effort LEVEL]

Every list comes from the vendor's own client, one account at a time, and is
kept in SW_HOME/models-<name>.json:

  Codex        the models_cache.json the client keeps in its own home (no run)
  Antigravity  `agy models`
  Grok         `grok models`
  Cursor       `cursor-agent models`
  Claude       no list command, so one tiny `claude -p` per alias (fable,
               opus, sonnet, haiku) and per exact model something here pins,
               at most once a day. The reply names the model that answered.

Lists are read hourly, Claude daily. `--set` changes a model only in
Second Wind's own config, after a backup; a client's own settings file is
named in the advice and never edited.

Google retired the two models both Antigravity accounts were set to on 30
November 2026, and every job to them failed for two days while the health
check said both were fine. This is the check that was missing.
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import swlib  # noqa: E402

LIST_TTL = 3600
CLAUDE_TTL = 86400
CLAUDE_ALIASES = ("fable", "opus", "sonnet", "haiku")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT_SUFFIX = re.compile(r"^(?P<base>.+?)-(?P<effort>low|medium|high|xhigh|max)$")
# A failed read is only news once the last good list is this old.
QUIET_FAILURE = {"claude": 3 * 86400}
QUIET_FAILURE_DEFAULT = 86400
# Everything the runner clears, so a probe can only reach the subscription
# the account signs in with: no API key, token, endpoint or cloud provider.
CLEARED = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN",
           "OPENAI_API_KEY", "CODEX_API_KEY", "XAI_API_KEY", "CURSOR_API_KEY",
           "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "AGY_ADC_AUTH",
           "ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "CURSOR_API_ENDPOINT",
           "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
           "CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_HOST_SESSION_ID",
           "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
STALE_CODEX_LIST = 7 * 86400
# How a client says a model does not exist, as opposed to being busy.
RETIRED = re.compile(r"not.?found|invalid model|not available|does not exist|unknown model|"
                     r"unrecognized.?model|not supported|retired", re.I)


# ---------------------------------------------------------------- accounts


def accounts(cfg):
    """Every account that can run a job: ``[(name, kind, profile)]``."""
    out = []
    for role in swlib.enabled_roles(cfg):
        if role == "primary" and not isinstance(cfg.get("primary"), dict):
            # A Codex-only setup has no Claude account to spend.
            continue
        profile = cfg.get(role) or {}
        kind = profile.get("kind") or ("claude" if role in swlib.CLAUDE_ROLES else
                                       "codex" if role in swlib.CODEX_ROLES else role)
        out.append((role, kind, profile))
    named = cfg.get("accounts") or {}
    for name in sorted(named):
        profile = named[name]
        if isinstance(profile, dict) and profile.get("kind") in READER_KINDS:
            out.append((name, profile["kind"], profile))
    return out


READER_KINDS = ("claude", "codex", "grok", "cursor", "antigravity")


def codex_dir(name, profile, cfg):
    """A Codex account's own home: a role's through swlib, a named account's
    from its config_dir, else the default the client uses unaided."""
    home = swlib.codex_home(name, cfg) if name in swlib.CODEX_ROLES else None
    if not home and profile.get("config_dir"):
        home = swlib.expand(profile["config_dir"])
    return home or swlib.expand("~/.codex")


def label(name, profile):
    text = profile.get("label")
    return text if isinstance(text, str) and text.strip() else name


def find(cfg, name):
    for entry in accounts(cfg):
        if entry[0] == name:
            return entry
    return None


# ---------------------------------------------------------------- parsing


def split_effort(model_id):
    match = EFFORT_SUFFIX.match(model_id or "")
    return (match.group("base"), match.group("effort")) if match else (model_id, None)


def parse_codex_cache(data):
    """The models a Codex home offers, best first, from its models_cache.json."""
    rows = [m for m in (data.get("models") or []) if isinstance(m, dict)
            and m.get("slug") and m.get("visibility", "list") == "list"]
    rows.sort(key=lambda m: m.get("priority") if isinstance(m.get("priority"), int) else 999)
    models = [{"id": m["slug"], "label": m.get("display_name") or m["slug"],
               "efforts": [level.get("effort") for level in m.get("supported_reasoning_levels") or []
                           if isinstance(level, dict) and level.get("effort")] or None,
               "default_effort": m.get("default_reasoning_level")} for m in rows]
    top = models[0]["id"] if models else None
    return {"models": models, "top": top, "default": top}


def parse_suffixed(pairs):
    """``[(id, label)]`` where a thinking level may end the id, as agy and
    Cursor list them. Every id is kept as given; ``families`` groups them."""
    models, families = [], []
    for model_id, text in pairs:
        base, effort = split_effort(model_id)
        models.append({"id": model_id, "label": text, "efforts": None, "default_effort": None,
                       "family": base, "effort": effort})
        if base not in families:
            families.append(base)
    for model in models:
        model["family_efforts"] = [m["effort"] for m in models
                                   if m["family"] == model["family"] and m["effort"]]
    return models, families


def parse_agy(text):
    pairs = [(m.group(1), m.group(2).strip()) for m in
             re.finditer(r"^([A-Za-z0-9][\w.\-]*)\t(.+)$", text or "", re.M)]
    if not pairs:
        raise ValueError("agy models printed no models")
    models, families = parse_suffixed(pairs)
    top = next((m["id"] for m in models if m["family"] == families[0]
                and m["effort"] == "high"), models[0]["id"])
    return {"models": models, "top": top, "top_family": families[0], "default": None}


def parse_grok(text):
    models, default = [], None
    for match in re.finditer(r"^\s*[*\-]\s+(\S+)(\s+\(default\))?\s*$", text or "", re.M):
        models.append({"id": match.group(1), "label": match.group(1), "efforts": None,
                       "default_effort": None})
        if match.group(2):
            default = match.group(1)
    found = re.search(r"Default model:\s*(\S+)", text or "")
    default = default or (found.group(1) if found else None)
    if not models:
        raise ValueError("grok models printed no models")
    return {"models": models, "top": default or models[0]["id"], "default": default}


def parse_cursor(text):
    pairs, default = [], None
    for match in re.finditer(r"^([A-Za-z0-9][\w.\-]*) - (.+?)\s*$", text or "", re.M):
        name = match.group(2)
        flags = re.search(r"\(([^)]*)\)\s*$", name)
        if flags and "default" in flags.group(1):
            default = match.group(1)
        pairs.append((match.group(1), name))
    if not pairs:
        raise ValueError("cursor-agent models printed no models")
    models, _ = parse_suffixed(pairs)
    return {"models": models, "top": default, "default": default}


def claude_family(model_id):
    for alias in CLAUDE_ALIASES:
        if alias in (model_id or ""):
            return alias
    return None


def parse_claude_reply(text, asked):
    """The model that answered a `claude -p --output-format json` call."""
    start = (text or "").find("{")
    data = json.loads(text[start:]) if start >= 0 else {}
    if data.get("is_error"):
        raise ValueError(str(data.get("result") or "the request failed")[:200])
    used = list((data.get("modelUsage") or {}).keys())
    if not used:
        raise ValueError("the reply named no model")
    family = claude_family(asked) or asked
    for model_id in used:
        if family in model_id:
            return model_id.split("[")[0]
    return used[0].split("[")[0]


# ---------------------------------------------------------------- reading


def cache_path(name):
    return swlib.models_path(name)


def load(name):
    return swlib.load_models(name)


def online(host=("oauth2.googleapis.com", 443), timeout=4.0):
    try:
        socket.create_connection(host, timeout=timeout).close()
        return True
    except OSError:
        return False


def clean_env(kind, profile):
    env = os.environ.copy()
    for key in CLEARED:
        env.pop(key, None)
    if kind == "antigravity":
        if profile.get("home") and not os.path.isdir(swlib.expand(profile["home"])):
            raise ValueError("home does not exist: %s" % swlib.tilde(swlib.expand(profile["home"])))
        swlib.antigravity_home_env(env, profile)
    if kind == "claude":
        configured = os.path.realpath(swlib.expand(profile.get("config_dir") or "~/.claude"))
        # Never for the default: CLAUDE_CONFIG_DIR=~/.claude breaks its sign-in.
        if configured != os.path.realpath(swlib.expand("~/.claude")):
            env["CLAUDE_CONFIG_DIR"] = configured
    return env


def run(argv, env, cwd, timeout=90):
    done = subprocess.run(argv, env=env, cwd=cwd, text=True, input="", capture_output=True,
                          timeout=timeout, check=False, start_new_session=True)
    if done.returncode != 0:
        lines = [line for line in (done.stderr or done.stdout or "").splitlines() if line.strip()]
        raise ValueError(lines[-1][:200] if lines else "exit %d" % done.returncode)
    return done.stdout


def read_codex(name, profile, cfg, cwd):
    home = codex_dir(name, profile, cfg)
    with open(os.path.join(home, "models_cache.json")) as handle:
        data = json.load(handle)
    result = parse_codex_cache(data)
    if not result["models"]:
        raise ValueError("the Codex model list is empty")
    # The client writes this file when it fetches; it is as old as that.
    fetched = iso_epoch(data.get("fetched_at"))
    if fetched:
        result["fetched_at"] = fetched
    return result


def iso_epoch(text):
    try:
        import calendar
        return calendar.timegm(time.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def read_agy(name, profile, cfg, cwd):
    binary = swlib.agy_path(profile)
    if not binary:
        raise ValueError("agy is not installed")
    if not online():
        # Offline, agy opens a browser sign-in. Skip rather than cause that.
        raise ValueError("offline: Google's sign-in server is unreachable")
    log = os.path.join(swlib.sw_home(), "log", "agy-models-%s.log" % re.sub(r"[^\w-]", "-", name))
    os.makedirs(os.path.dirname(log), exist_ok=True)
    # --log-file is a global flag: after the subcommand agy refuses it.
    return parse_agy(run([binary, "--log-file", log, "models"],
                         clean_env("antigravity", profile), cwd))


def read_grok(name, profile, cfg, cwd):
    binary = shutil.which("grok")
    if not binary:
        raise ValueError("grok is not on PATH")
    return parse_grok(run([binary, "models"], clean_env("grok", profile), cwd))


def read_cursor(name, profile, cfg, cwd):
    binary = shutil.which("cursor-agent")
    if not binary:
        raise ValueError("cursor-agent is not on PATH")
    return parse_cursor(run([binary, "models"], clean_env("cursor", profile), cwd))


def claude_probe(binary, env, cwd, model):
    """The model that answers when ``model`` is asked for; None asks for none,
    which is the client's own default."""
    argv = [binary, "-p"] + (["--model", model] if model else []) + [
        "--output-format", "json", "--tools", "",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--settings", '{"disableAllHooks":true}', "--no-session-persistence",
        "Reply with the single word OK."]
    return parse_claude_reply(run(argv, env, cwd, timeout=90), model or "")


CLAUDE_ID = re.compile(r"^claude-(?P<family>[a-z]+)-(?P<major>\d+)(?:-(?P<minor>\d{1,2}))?"
                       r"(?:-\d{8})?$")


def claude_version(model_id):
    match = CLAUDE_ID.match(model_id or "")
    if not match:
        return None
    return match.group("family"), (int(match.group("major")), int(match.group("minor") or 0))


def next_versions(model_id):
    """The ids a release after this one would have. An alias resolves inside
    the client, and a client released before a model keeps pointing at the
    one before it, so the newest model is found by asking for it."""
    parsed = claude_version(model_id)
    if not parsed:
        return []
    family, (major, minor) = parsed
    return ["claude-%s-%d-%d" % (family, major, minor + 1)]


def known_claude_ids(cfg):
    ids = set(entry.split("/")[0] for entry in swlib.PICKER_MODELS.get("secondary", ()))
    for name, kind, profile in accounts(cfg):
        if kind != "claude":
            continue
        for use in in_use(name, kind, profile, cfg, {}):
            if use.get("model") and use["model"] not in CLAUDE_ALIASES:
                ids.add(use["model"])
    return sorted(i for i in ids if claude_version(i))


def _probe_all(binary, env, cwd, asks):
    answers, errors = {}, {}
    if not asks:
        return answers, errors
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(asks))) as pool:
        futures = {pool.submit(claude_probe, binary, env, cwd, ask or None): ask for ask in asks}
        for future in concurrent.futures.as_completed(futures):
            ask = futures[future]
            try:
                answers[ask] = future.result()
            except Exception as exc:
                errors[ask] = swlib.scrub(str(exc))[:200]
    return answers, errors


def read_claude(name, profile, cfg, cwd):
    binary = shutil.which("claude")
    if not binary:
        raise ValueError("claude is not on PATH")
    env = clean_env("claude", profile)
    answers, errors = _probe_all(binary, env, cwd, list(CLAUDE_ALIASES) + [""])
    proven = set(answers.values())
    exact = [i for i in known_claude_ids(cfg) if i not in proven]
    more, more_errors = _probe_all(binary, env, cwd, exact)
    answers.update(more)
    errors.update(more_errors)
    for model_id in proven:
        answers.setdefault(model_id, model_id)
    if not answers:
        raise ValueError("no Claude model answered: %s" % "; ".join(
            "%s: %s" % (ask or "default", err) for ask, err in sorted(errors.items())))
    asked = set(answers) | set(errors)
    ahead = sorted({nxt for model_id in answers.values() for nxt in next_versions(model_id)
                    if nxt not in asked})
    more, more_errors = _probe_all(binary, env, cwd, ahead)
    answers.update(more)
    errors.update(more_errors)
    aliases = {alias: answers[alias] for alias in CLAUDE_ALIASES if alias in answers}
    # An exact id is offered when the model that answered is that id.
    pins = {ask: {"ok": answers.get(ask) == ask, "answered": answers.get(ask),
                  "error": errors.get(ask)}
            for ask in sorted(set(exact) | set(ahead) | proven)}
    offered_ids = set(aliases.values()) | {ask for ask, pin in pins.items() if pin["ok"]}
    if answers.get(""):
        offered_ids.add(answers[""])
    newest = {}
    for model_id in offered_ids:
        parsed = claude_version(model_id)
        if parsed and (parsed[0] not in newest
                       or parsed[1] > claude_version(newest[parsed[0]])[1]):
            newest[parsed[0]] = model_id
    order = {alias: index for index, alias in enumerate(CLAUDE_ALIASES)}
    ids = sorted(offered_ids, key=lambda i: (order.get((claude_version(i) or ("~",))[0], 9),
                                             tuple(-n for n in (claude_version(i) or ("", (0, 0)))[1])))
    models = [{"id": model_id, "label": model_id, "efforts": list(CLAUDE_EFFORTS),
               "default_effort": None} for model_id in ids]
    top = newest.get("fable") or newest.get("opus") or (ids[0] if ids else None)
    return {"models": models, "top": top, "default": answers.get(""), "aliases": aliases,
            "newest": newest, "pins": pins,
            "alias_errors": {a: errors[a] for a in CLAUDE_ALIASES if a in errors}}


READERS = {"codex": read_codex, "antigravity": read_agy, "grok": read_grok,
           "cursor": read_cursor, "claude": read_claude}


def due(name, kind, now, force):
    if force:
        return True
    data = load(name)
    last = swlib.number(data.get("checked_at")) or 0
    return now - last >= (CLAUDE_TTL if kind == "claude" else LIST_TTL)


def refresh_one(name, kind, profile, cfg, cwd, now=None):
    now = time.time() if now is None else now
    previous = load(name)
    record = {"name": name, "kind": kind, "checked_at": int(now)}
    try:
        result = READERS[kind](name, profile, cfg, cwd)
        record.update(result)
        record["fetched_at"] = int(result.get("fetched_at") or now)
        record["error"] = None
    except Exception as exc:
        # Keep the last good list: a failed read says nothing about the models.
        for key in ("models", "top", "top_family", "default", "aliases", "newest", "pins",
                    "alias_errors", "fetched_at"):
            if key in previous:
                record[key] = previous[key]
        record["error"] = swlib.scrub(str(exc))[:300] or exc.__class__.__name__
    swlib.write_json_atomic(cache_path(name), record)
    return record


class Lock(object):
    """One refresh or --set at a time across processes, so two refreshes do
    not both probe and two Switches do not each write an old snapshot."""

    def __init__(self, wait=True):
        self.wait = wait
        self.handle = None

    def __enter__(self):
        import fcntl
        os.makedirs(swlib.sw_home(), exist_ok=True)
        self.handle = open(os.path.join(swlib.sw_home(), ".models.lock"), "w")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | (0 if self.wait else fcntl.LOCK_NB))
        except OSError:
            self.handle.close()
            self.handle = None
        return self.handle is not None

    def __exit__(self, *exc):
        if self.handle:
            self.handle.close()


def refresh(cfg, only=None, force=False, cwd=None, now=None):
    with Lock(wait=False) as held:
        if not held:
            return {}
        return _refresh(cfg, only, force, cwd, now)


def _refresh(cfg, only=None, force=False, cwd=None, now=None):
    now = time.time() if now is None else now
    cwd = cwd or swlib.expand((cfg.get("refresh") or {}).get("workdir") or "") or swlib.sw_home()
    jobs = [(name, kind, profile) for name, kind, profile in accounts(cfg)
            if (not only or name in only) and kind in READERS and due(name, kind, now, force)]
    results = {}
    if not jobs:
        return results
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {pool.submit(refresh_one, name, kind, profile, cfg, cwd, now): name
                   for name, kind, profile in jobs}
        for future in concurrent.futures.as_completed(futures):
            try:
                results[futures[future]] = future.result()
            except Exception as exc:
                results[futures[future]] = {"error": str(exc)}
    return results


# ---------------------------------------------------------------- in use


def _toml_value(text, key):
    """A top-level string key. Everything after the first [table] header
    belongs to a table: an MCP server's env can have a key called model."""
    top = re.split(r"^\s*\[", text or "", maxsplit=1, flags=re.M)[0]
    match = re.search(r'^\s*%s\s*=\s*"([^"]+)"' % re.escape(key), top, re.M)
    return match.group(1) if match else None


def in_use(name, kind, profile, cfg, data):
    """What a job to this account runs on, and where that choice is made.

    Each entry is ``{model, effort, source, where, ours}``. ``ours`` is true
    when the choice is in Second Wind's own config, so `--set` may change it.
    """
    uses = []
    if profile.get("model") or profile.get("effort"):
        uses.append({"model": profile.get("model"), "effort": profile.get("effort"),
                     "source": "config", "where": "Second Wind's config", "ours": True})
    if kind == "codex":
        home = codex_dir(name, profile, cfg)
        try:
            with open(os.path.join(home, "config.toml")) as handle:
                text = handle.read()
        except OSError:
            text = ""
        model, effort = _toml_value(text, "model"), _toml_value(text, "model_reasoning_effort")
        if model or effort:
            uses.append({"model": model, "effort": effort, "source": "client",
                         "where": swlib.tilde(os.path.join(home, "config.toml")), "ours": False})
    if kind == "claude":
        folder = swlib.expand(profile.get("config_dir") or "~/.claude")
        try:
            with open(os.path.join(folder, "settings.json")) as handle:
                settings = json.load(handle)
        except Exception:
            settings = {}
        model, effort = settings.get("model"), settings.get("effortLevel")
        if isinstance(model, str) and model or isinstance(effort, str) and effort:
            uses.append({"model": model or None, "effort": effort or None, "source": "client",
                         "where": swlib.tilde(os.path.join(folder, "settings.json")),
                         "ours": False})
    if name in swlib.WORKER_ROLES:
        configured = ((cfg.get("picker") or {}).get("models") or {}).get(name)
        own = isinstance(configured, list) and bool(configured)
        for row in swlib.model_menu(name, cfg):
            if row.get("model") or row.get("effort"):
                uses.append({"model": row.get("model"), "effort": row.get("effort"),
                             "source": "picker", "ours": False,
                             "where": "picker.models in Second Wind's config" if own
                                      else "the /second-wind picker's built-in choices"})
    return uses


# ---------------------------------------------------------------- judging


def model_entry(data, model_id):
    for model in data.get("models") or []:
        if model.get("id") == model_id:
            return model
    return None


def efforts_for(kind, data, model_id):
    """The thinking levels this model takes, or None when the client does not
    list them (Grok), so nothing can be said about one."""
    entry = model_entry(data, model_id)
    if kind == "claude":
        return list(CLAUDE_EFFORTS)
    if entry is None:
        return None
    if entry.get("efforts"):
        return entry["efforts"]
    if kind == "antigravity" and entry.get("family_efforts"):
        # agy takes the level in the name; --effort is accepted on top of it.
        return entry["family_efforts"]
    return None


def offered(kind, data, model_id):
    """True, False, or None when this list cannot say."""
    if not model_id:
        return True
    if kind == "claude":
        if model_entry(data, model_id):
            return True
        if model_id in CLAUDE_ALIASES:
            if model_id in (data.get("aliases") or {}):
                return True
            failed = (data.get("alias_errors") or {}).get(model_id) or ""
            return False if RETIRED.search(failed) else None
        pin = (data.get("pins") or {}).get(model_id)
        if pin is None:
            return None
        if pin.get("ok"):
            return True
        return False if RETIRED.search(pin.get("error") or "") else None
    return model_entry(data, model_id) is not None


def newer(kind, data, model_id):
    """The newer model to suggest instead of ``model_id``, or None."""
    if not model_id:
        return None
    if kind == "claude":
        parsed = claude_version(model_id)
        current = (data.get("newest") or {}).get(parsed[0]) if parsed else None
        return current if current and claude_version(current)[1] > parsed[1] else None
    if kind == "antigravity":
        family, effort = split_effort(model_id)
        top = data.get("top_family")
        if not top or family == top:
            return None
        candidate = "%s-%s" % (top, effort) if effort else top
        return candidate if model_entry(data, candidate) else data.get("top")
    if kind == "cursor":
        return None
    top = data.get("top")
    return top if top and top != model_id else None


def replacement(kind, data, model_id, effort):
    """What a retired model should become: the top model, at the same
    thinking level when it takes it."""
    top = data.get("top")
    if kind == "antigravity" and data.get("top_family"):
        _, level = split_effort(model_id or "")
        candidate = "%s-%s" % (data["top_family"], level) if level else None
        if candidate and model_entry(data, candidate):
            return candidate
    return top


def set_command(name, model, effort=None):
    """The command a Switch button runs, written the way the health check
    writes its others: through python3, with $HOME rather than a real path."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models.py")
    if path.startswith(swlib.HOME + os.sep):
        path = "$HOME" + path[len(swlib.HOME):]
    parts = ['python3 "%s"' % path, "--set", name, model]
    if effort:
        parts += ["--effort", effort]
    return " ".join(parts)


def findings(cfg, now=None, fix="fix", note="note"):
    """Model faults for the health check, from the saved lists only."""
    now = time.time() if now is None else now
    out = []
    for name, kind, profile in accounts(cfg):
        if kind not in READERS:
            continue
        who = label(name, profile)
        data = load(name)
        if data.get("error"):
            good = swlib.number(data.get("fetched_at")) or 0
            if now - good >= QUIET_FAILURE.get(kind, QUIET_FAILURE_DEFAULT):
                out.append({"level": note, "code": "model-list", "who": who,
                            "what": "Its model list could not be read%s: %s" % (
                                " since %s" % time.strftime("%-d %b", time.localtime(good))
                                if good else "", data["error"]),
                            "fix": "It is retried every %s." % ("day" if kind == "claude" else "hour")})
        if not data.get("models"):
            continue
        seen = set()
        uses = in_use(name, kind, profile, cfg, data)
        if not any(u.get("model") for u in uses if u["source"] != "picker") and data.get("default"):
            # Nothing chooses a model, so the client's default runs. Claude's
            # can trail the newest one; the fix is a choice in our config.
            uses.append({"model": data["default"], "effort": None, "source": "default",
                         "where": "the client's own default", "ours": True})
        running = next((u["model"] for u in uses if u.get("model") and u["source"] != "picker"),
                       None) or data.get("default") or data.get("top")
        if kind == "codex":
            fetched = swlib.number(data.get("fetched_at")) or 0
            if fetched and now - fetched >= STALE_CODEX_LIST:
                out.append({"level": note, "code": "model-list-old", "who": who,
                            "what": "Codex last fetched its model list on %s, so a newer or "
                                    "retired model would not show." % time.strftime(
                                        "%-d %b", time.localtime(fetched)),
                            "fix": "Run any job on it, or open Codex on this account once."})
        for use in uses:
            model, effort = use.get("model"), use.get("effort")
            key = (model, effort, use["source"])
            if key in seen:
                continue
            seen.add(key)
            if use["source"] == "picker" and use["where"].startswith("the /second-wind") \
                    and kind in ("codex", "claude") and data.get("models"):
                # Built from this very list, so it cannot disagree with it.
                continue
            is_offered = offered(kind, data, model)
            if is_offered is False:
                swap = replacement(kind, data, model, effort)
                item = {"level": fix, "code": "model-gone", "who": who,
                        "what": "%s is no longer offered to this account (set in %s)."
                                % (model, use["where"]),
                        "fix": ("Switch to %s, the newest it offers." % swap if use["ours"] and swap
                                else "Change it in %s%s." % (use["where"],
                                                             " to %s" % swap if swap else ""))}
                if use["ours"] and swap:
                    item["buttons"] = [{"label": "Switch to %s" % swap,
                                        "command": set_command(name, swap)}]
                out.append(item)
                continue
            levels = efforts_for(kind, data, model or running)
            if effort and levels and effort not in levels:
                level = "high" if "high" in levels else levels[-1]
                item = {"level": fix, "code": "effort-unsupported", "who": who,
                        "what": "Thinking level %s is not one %s takes (set in %s). It "
                                "takes %s." % (effort, model or "its default model",
                                               use["where"], ", ".join(levels)),
                        "fix": ("Switch to %s." % level if use["ours"] and model
                                else "Change it in %s." % use["where"])}
                if use["ours"] and model:
                    item["buttons"] = [{"label": "Switch to %s" % level,
                                        "command": set_command(name, model, level)}]
                out.append(item)
            better = newer(kind, data, model) if use["source"] != "picker" else None
            if better and is_offered:
                item = {"level": note, "code": "model-newer", "who": who,
                        "what": "Runs %s; the newest it offers is %s (set in %s)."
                                % (model, better, use["where"]),
                        "fix": ("Switch to it, or keep %s." % model if use["ours"]
                                else "Change it in %s, or keep %s." % (use["where"], model))}
                if use["ours"]:
                    item["buttons"] = [{"label": "Switch to %s" % better,
                                        "command": set_command(name, better)}]
                out.append(item)
    return out


# ---------------------------------------------------------------- report


def summary_rows(cfg):
    rows = []
    for name, kind, profile in accounts(cfg):
        if kind not in READERS:
            continue
        data = load(name)
        uses = [u for u in in_use(name, kind, profile, cfg, data) if u["source"] != "picker"]
        if uses:
            model = uses[0].get("model") or data.get("default") or data.get("top") or "default"
            effort = uses[0].get("effort")
            where = uses[0]["where"]
        else:
            model = data.get("default") or data.get("top") or "client default"
            effort = None
            where = "the client's own default"
        entry = model_entry(data, model) or {}
        rows.append({"account": label(name, profile), "name": name, "kind": kind,
                     "model": model,
                     "effort": effort or entry.get("default_effort") or (
                         split_effort(model)[1] if kind in ("antigravity", "cursor") else None),
                     "where": where, "newest": data.get("top"),
                     "levels": efforts_for(kind, data, model),
                     "aliases": data.get("aliases"),
                     "count": len(data.get("models") or []),
                     "checked": data.get("checked_at"), "error": data.get("error")})
    return rows


def print_report(cfg):
    lines = []
    for row in summary_rows(cfg):
        when = time.strftime("%-d %b %H:%M", time.localtime(row["checked"])) if row["checked"] else "never"
        lines.append("%s (%s, %d models, checked %s)" % (row["account"], row["kind"], row["count"], when))
        lines.append("  runs:    %s%s  [%s]" % (row["model"], ", %s" % row["effort"] if row["effort"] else "",
                                                row["where"]))
        lines.append("  newest:  %s" % (row["newest"] or "not listed"))
        lines.append("  levels:  %s" % (", ".join(row["levels"]) if row["levels"] else
                                        "not listed by the client"))
        if row["aliases"]:
            lines.append("  aliases: %s" % ", ".join("%s=%s" % pair for pair in sorted(row["aliases"].items())))
        if row["error"]:
            lines.append("  last read failed: %s" % row["error"])
    return lines


def set_model(cfg_path, name, model, effort=None):
    with Lock():
        return _set_model(cfg_path, name, model, effort)


def _set_model(cfg_path, name, model, effort=None):
    with open(cfg_path) as handle:
        cfg = json.load(handle)
    entry = find(cfg, name)
    if not entry:
        raise SystemExit("models.py: no account called %s" % name)
    _, kind, _ = entry
    data = load(name)
    if data.get("models") and offered(kind, data, model) is False:
        raise SystemExit("models.py: %s is not on %s's list" % (model, name))
    levels = efforts_for(kind, data, model) if data.get("models") else None
    if effort and levels and effort not in levels:
        raise SystemExit("models.py: %s does not take thinking level %s" % (model, effort))
    target = cfg["accounts"][name] if name in (cfg.get("accounts") or {}) else cfg[name]
    swlib.backup_once(cfg_path)
    target["model"] = model
    if effort:
        target["effort"] = effort
    swlib.write_json_atomic(cfg_path, cfg)
    return "%s now runs %s%s." % (label(name, target), model, " at %s" % effort if effort else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--refresh", action="store_true", help="read the lists that are due")
    ap.add_argument("--force", action="store_true", help="read every list now")
    ap.add_argument("--only", nargs="+", help="only these accounts")
    ap.add_argument("--cwd", help="the folder the clients run in")
    ap.add_argument("--print", dest="show", action="store_true", help="print each account's model")
    ap.add_argument("--set", nargs=2, metavar=("NAME", "MODEL"), help="change an account's model")
    ap.add_argument("--effort", help="with --set, its thinking level too")
    a = ap.parse_args(argv)
    cfg = swlib.load_config()
    if not cfg:
        return 0
    if a.set:
        print(set_model(swlib.config_path(), a.set[0], a.set[1], a.effort))
        return 0
    if a.refresh or a.force:
        for name, record in sorted(refresh(cfg, only=a.only, force=a.force, cwd=a.cwd).items()):
            print("%s %s" % (name, "FAILED: %s" % record["error"] if record.get("error")
                             else "OK %d models" % len(record.get("models") or [])))
    if a.show or not (a.refresh or a.force):
        print("\n".join(print_report(cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
