#!/usr/bin/env python3
"""Delegate through official clients, with a separate Second Wind configuration."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import datetime as dt
import json
import math
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any


sys.path.insert(0, str(Path(__file__).resolve().parent))
import swlib  # noqa: E402

VENDOR_KEYS = swlib.VENDOR_KEYS


ROLE_NAMES = ("primary", "secondary", "codex", "codex2", "codex3", "grok", "cursor")
# What exchange_path and the migration write, and so what pruning may remove.
EXCHANGE_NAME = re.compile(r"^(?:legacy-codex-wind-\d{8}-\d{6}-.+|"
                           r"\d{8}-\d{6}-(?:\d{6}-)?\d+-[A-Za-z0-9_-]+-.*)\.md$")
# A worker that has run out of allowance, in the vendors' own words. Matched
# only on a failed run, so a reply that discusses limits is never mistaken.
OUT_OF_ALLOWANCE = re.compile(
    r"hit your (?:usage |spend |weekly |session )?(?:limit|cap)|usage limit reached|"
    r"quota (?:exceeded|exhausted)|out of (?:credits|quota)", re.I)
EXIT_OUT_OF_ALLOWANCE = 75


class GrokBotRefused(RuntimeError):
    pass


class WindError(RuntimeError):
    pass


class DeliveryBlocked(WindError):
    """A verified destination can still be unsafe or unavailable to send to."""

    def __init__(self, reason, identity, delivery_status):
        super().__init__(reason)
        self.identity = identity
        self.delivery_status = delivery_status


@contextlib.contextmanager
def conversation_lock(key: str, label: str):
    """Serialise a desktop window or a bot cursor, including the pre-send check.

    Atomic JSON replaces alone cannot keep two callers from both observing an
    idle destination. Keep the inode in place. The OS drops the lock on exit.
    """
    try:
        import fcntl
    except ImportError:
        raise WindError(f"{label} requires a system with file locking (macOS or Linux)") from None
    folder = home_dir() / "locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / (hashlib.sha256(key.encode()).hexdigest() + ".lock")
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600), "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise WindError(f"{label} is already in use by Second Wind. Let it finish, then check for replies.") from None
        yield


def home_dir() -> Path:
    return Path(os.environ.get("SW_HOME") or "~/.second-wind").expanduser()


def config_path() -> Path:
    return home_dir() / "config.json"


def load_config() -> dict[str, Any]:
    path = config_path()
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise WindError(f"not configured: {path} does not exist. Run second-wind start for setup.") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise WindError(f"cannot read valid configuration from {path}: {exc}") from exc
    return normalise_config(data)


def normalise_config(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict) or type(data.get("version")) is not int or data.get("version") not in (1, 4):
        raise WindError("unsupported configuration; expected Second Wind version 4")
    for key in ("log", "defaults", "refresh", "picker", "thresholds", "accounts", "aliases", "models"):
        if key in data and not isinstance(data[key], dict):
            raise WindError(f"{key} must be an object")
    if "timeout_seconds" in data and (type(data["timeout_seconds"]) is not int or data["timeout_seconds"] <= 0):
        raise WindError("timeout_seconds must be a positive number of seconds")
    config = dict(data)
    accounts = {}
    if data["version"] == 4:
        for role in ROLE_NAMES:
            if role in data and not isinstance(data[role], dict):
                raise WindError(f"{role} must be an object")
            entry = data.get(role) or {}
            if not entry or (role != "primary" and entry.get("enabled") is not True):
                continue
            profile = dict(entry)
            profile.setdefault("label", role)
            profile["kind"] = "claude" if role in ("primary", "secondary") else "codex" if role.startswith("codex") else role
            if profile["kind"] in ("claude", "codex"):
                profile.setdefault("config_dir", "~/.claude" if profile["kind"] == "claude" else "~/.codex")
            if isinstance(entry.get("account"), str) and "@" in entry["account"]:
                profile["expected_email"] = entry["account"]
            accounts[role] = profile
    extra = data.get("accounts", {})
    for name, profile in extra.items():
        if not isinstance(profile, dict):
            raise WindError(f"account {name!r} must be an object")
        validate_name(name)
        if name in accounts:
            raise WindError(f"account {name} duplicates a configured role")
        accounts[name] = profile
    log = data.get("log") or {}
    for key, default, minimum in (("max_exchange_kb", 200, 1), ("prune_days", 30, 0)):
        value = log.get(key, default)
        if type(value) is not int or value < minimum:
            raise WindError(f"log.{key} must be an integer of at least {minimum}")
    config["accounts"] = accounts
    config["aliases"] = data.get("aliases", {})
    for alias, target in config["aliases"].items():
        validate_name(alias)
        validate_name(target)
        if alias in accounts and alias != target:
            raise WindError(f"alias {alias!r} hides a configured account")
    config["log_dir"] = (data.get("log") or {}).get("dir") or data.get("log_dir") or str(home_dir() / "log")
    if not isinstance(config["log_dir"], str):
        raise WindError("log.dir must be a path")
    return config


def validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise WindError("account names must be 1-64 letters, numbers, hyphens or underscores")


def account(config: dict[str, Any], name: str) -> dict[str, Any]:
    validate_name(name)
    name = config.get("aliases", {}).get(name, name)
    value = config["accounts"].get(name)
    if not isinstance(value, dict):
        choices = ", ".join(sorted(config["accounts"]))
        raise WindError(f"unknown account {name!r}; choose one of: {choices}")
    kind = value.get("kind", "claude")
    if kind not in ("claude", "codex", "grok", "cursor", "grokbot", "antigravity", "muse"):
        raise WindError(f"unsupported client kind: {kind}")
    required = ("label", "config_dir", "expected_email") if kind == "claude" else ("label",)
    for key in required:
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise WindError(f"account {name!r} is missing {key}")
    if kind == "codex" and (not isinstance(value.get("config_dir"), str) or not value["config_dir"].strip()):
        raise WindError(f"account {name!r} needs its own config_dir")
    if "expected_email" in value and not isinstance(value["expected_email"], str):
        raise WindError(f"account {name!r} expected_email must be a string")
    if "expected_plan" in value:
        import codex_client
        if kind != "codex" or not codex_client.plan_label(value["expected_plan"]):
            raise WindError(f"account {name!r} needs a recognised Codex plan for expected_plan")
    if "model" in value and (not isinstance(value["model"], str) or not value["model"].strip()):
        raise WindError(f"account {name!r} model must be a non-empty string")
    if "effort" in value and (not isinstance(value["effort"], str) or not value["effort"].strip()):
        raise WindError(f"account {name!r} effort must be a non-empty string")
    if kind == "antigravity":
        for key in ("home", "binary"):
            if key in value and (not isinstance(value[key], str) or not value[key].strip()):
                raise WindError(f"Antigravity {key} must be a non-empty path")
    if kind == "muse" and "assistant" in value and (
            not isinstance(value["assistant"], str) or not value["assistant"].strip()):
        raise WindError("Muse assistant must be the assistant's name as the app shows it")
    if kind == "muse" and value.get("default_chat", "side") not in ("side", "main"):
        raise WindError("Muse default_chat must be side or main")
    if kind == "muse" and value.get("default_chat") == "main" and not value.get("assistant"):
        raise WindError("pin the Muse assistant name before selecting main chat as the default")
    if kind == "grokbot":
        sources = [key for key in ("api_key_env", "api_key_file") if value.get(key)]
        if len(sources) != 1 or not isinstance(value[sources[0]], str):
            raise WindError("Grok Bot needs exactly one api_key_env or api_key_file")
        if value.get("expected_email") is not None and not isinstance(value["expected_email"], str):
            raise WindError("Grok Bot expected_email must be a string")
        if value.get("api_key_env") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value["api_key_env"]):
            raise WindError("Grok Bot api_key_env must name an environment variable")
        bots = value.get("bots")
        if (not isinstance(bots, list) or not bots or
                any(not isinstance(bot, str) or not bot.strip() or bot != bot.strip() for bot in bots) or
                len({bot.casefold() for bot in bots}) != len(bots)):
            raise WindError("Grok Bot bots must be distinct non-empty names with no surrounding spaces")
        default = value.get("default_bot")
        if not isinstance(default, str) or default != default.strip():
            raise WindError("Grok Bot default_bot must have no surrounding spaces")
        grokbot_name(value)
    return dict(value, _role=name)


def clean_env(profile: dict[str, Any]) -> dict[str, str]:
    env = swlib.client_env()
    if profile.get("kind") == "cursor" and profile.get("auth") == "api_key" and os.environ.get("CURSOR_API_KEY"):
        env["CURSOR_API_KEY"] = os.environ["CURSOR_API_KEY"]
    kind = profile.get("kind", "claude")
    if kind == "antigravity" and profile.get("home"):
        # agy keeps one sign-in per HOME, so a second account needs its own.
        home = Path(profile["home"]).expanduser().resolve()
        if not home.is_dir():
            raise WindError(f"Antigravity home does not exist: {home}. Create it and sign in with HOME={home} agy")
        swlib.antigravity_home_env(env, dict(profile, home=str(home)))
    if kind in ("claude", "codex"):
        configured = Path(profile["config_dir"]).expanduser().resolve()
        if not configured.is_dir():
            raise WindError(f"{kind} profile directory does not exist: {configured}. Create it and run {kind} login")
        default = Path("~/.claude" if kind == "claude" else "~/.codex").expanduser().resolve()
        if configured != default:
            env["CLAUDE_CONFIG_DIR" if kind == "claude" else "CODEX_HOME"] = str(configured)
    return env


def claude_binary() -> str:
    value = shutil.which("claude")
    if not value:
        raise WindError("claude is not on PATH")
    return value


def auth_status(profile: dict[str, Any], *, inspect=True, check_limits=False) -> dict[str, Any]:
    kind = profile.get("kind", "claude")
    if kind == "grokbot":
        return grokbot_readiness(profile, grokbot_name(profile))
    if kind == "muse":
        return _sibling("muse").identity(profile)
    if kind != "claude":
        return other_auth_status(profile, kind, inspect=inspect, check_limits=check_limits)
    result = claude_sign_in(profile)
    expected = profile["expected_email"].casefold()
    actual = str(result.get("email") or "").casefold()
    if actual != expected:
        raise WindError(
            f"Claude profile identity mismatch: expected {profile['expected_email']}, got {result.get('email') or 'unknown'}"
        )
    return result


def claude_sign_in(profile):
    import shlex
    env = clean_env(profile)
    proc = subprocess.run(
        [claude_binary(), "auth", "status", "--json"],
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )
    try:
        result = json.loads(proc.stdout[proc.stdout.index("{"):])
    except ValueError:
        raise WindError("Claude authentication check failed. Run claude auth status for this profile.") from None
    if not isinstance(result, dict):
        raise WindError("Claude authentication check did not return an object")
    if result.get("loggedIn") is not True:
        prefix = ("CLAUDE_CONFIG_DIR=" + shlex.quote(env["CLAUDE_CONFIG_DIR"]) + " "
                  if env.get("CLAUDE_CONFIG_DIR") else "env -u CLAUDE_CONFIG_DIR ")
        raise WindError(f"Claude profile is not signed in. Run {prefix}claude auth login")
    if proc.returncode:
        raise WindError(f"Claude authentication check failed (exit {proc.returncode}).")
    if result.get("authMethod") != "claude.ai":
        raise WindError(
            f"Claude profile uses {result.get('authMethod') or 'unknown auth'}, not claude.ai subscription authentication"
        )
    return result


def binary(kind: str) -> str:
    command = {"claude": "claude", "codex": "codex", "grok": "grok", "cursor": "cursor-agent"}[kind]
    found = shutil.which(command)
    if not found:
        raise WindError(f"{command} is not on PATH")
    return found


def agy_binary(profile: dict[str, Any]) -> str:
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import swlib
    found = swlib.agy_path(profile)
    if found:
        return found
    if profile.get("binary"):
        raise WindError(f"Antigravity binary is not executable: {Path(profile['binary']).expanduser()}")
    raise WindError("agy is not on PATH and the Gemini app is not installed; set binary for this account")


def client_binary(profile: dict[str, Any]) -> str:
    kind = profile.get("kind", "claude")
    return agy_binary(profile) if kind == "antigravity" else binary(kind)


def codex_identity(profile, check_limits=False):
    import codex_client
    env = clean_env(profile)
    try:
        with codex_client.connect(binary("codex"), env, str(Path.home())) as session:
            info = session.account()
            actual = info.get("email")
            expected = profile.get("expected_email")
            if not isinstance(actual, str) or not actual.strip():
                actual = ""
            if expected and actual.casefold() != expected.casefold():
                raise WindError(f"codex identity mismatch: expected {expected}, got {actual or 'unknown'}")
            observed = codex_client.plan(info.get("planType"))
            conflict = codex_client.plan_conflict(profile, observed)
            if conflict:
                raise WindError(conflict)
            result = {"email": actual or "not reported by client", "authMethod": "codex",
                      "subscriptionType": observed or "ChatGPT",
                      "identity_verified": bool(actual and expected), "source": "app-server"}
            if check_limits:
                # Reuse the authenticated connection. A missing counter is
                # not evidence against the identity or a reason to log in again.
                with contextlib.suppress(codex_client.Unavailable, OSError):
                    usage = codex_client.usage(info, session.limits(), session.user_agent)
                    usage["worker"] = "codex"
                    result["spent"] = bool(swlib.spent_windows("codex", usage))
                    if result["spent"]:
                        result["reset"] = swlib.spent_reset_note("codex", usage)
            return result
    except codex_client.SignedOut as exc:
        raise WindError(str(exc)) from None
    except codex_client.Unavailable:
        # Older CLIs offer only login status. It cannot prove a pinned email.
        return None


def other_auth_status(profile: dict[str, Any], kind: str, *, inspect=True, check_limits=False) -> dict[str, Any]:
    # account/read confirms the sign-in method and the pin in one process.
    # Only use the old CLI query if structured status is unavailable.
    if kind == "codex" and (inspect or profile.get("expected_email") or profile.get("expected_plan")
                            or profile.get("plan")):
        result = codex_identity(profile, check_limits=check_limits)
        if result is not None:
            return result
        if profile.get("expected_plan"):
            raise WindError("Codex could not verify the pinned plan. Check the profile in Codex.")
    command = {"codex": ["login", "status"], "grok": ["models"], "cursor": ["status"],
               "antigravity": ["models"]}[kind]
    client, env = client_binary(profile), clean_env(profile)
    features = set()
    if kind == "antigravity":
        features = swlib.agy_features(client, env, check_login=True)
        if "login-status" in features:
            command = ["login", "--status"]
    proc = subprocess.run([client, *command], env=env,
                          text=True, input="", capture_output=True, start_new_session=True,
                          timeout=60 if kind == "antigravity" else 30, check=False)
    output = proc.stdout + proc.stderr
    signed_out = re.search(r"not (?:logged|signed) in|unauthenticated|login required|"
                           r"please sign in|authentication required", output, re.I)
    if proc.returncode or signed_out:
        reason = "Not logged in" if signed_out else f"exit {proc.returncode}"
        raise WindError(f"{kind} authentication check failed: {reason}. Check this profile's sign-in.")
    if "login-status" in features and not re.search(r"\b(?:signed|logged) in\b", output, re.I):
        raise WindError("Antigravity did not confirm its sign-in. Check agy login --status.")
    if kind == "cursor" and profile.get("auth") == "api_key":
        if not os.environ.get("CURSOR_API_KEY"):
            raise WindError("Cursor is configured for API-key authentication but CURSOR_API_KEY is absent")
    if kind == "codex" and not re.search(r"logged in.*ChatGPT", output, re.I):
        raise WindError("Codex must report a ChatGPT sign-in, not API-key authentication")
    if kind == "grok" and re.search(r"(?im)^\s*(?:you are )?(?:logged in|authenticated|signed in)"
                                    r"\s+(?:using|with|via)\s+(?:an? )?API[ -]key\b", output):
        raise WindError("Grok reported an API key. Check the subscription sign-in with grok login.")
    emails = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", output)
    actual = emails[0] if emails else ""
    expected = profile.get("expected_email", "")
    if actual and expected and actual.casefold() != expected.casefold():
        raise WindError(f"{kind} identity mismatch: expected {expected}, got {actual}")
    if expected and not actual and profile.get("require_identity"):
        raise WindError(f"{kind} did not report an identity. Update the client and check status again.")
    if kind == "grok" and re.search(r"(?im)^\s*You are logged in with grok\.com\.?\s*$", output):
        # v1.0.116 explicitly confirms the provider but often omits the
        # email. This is stronger evidence than a successful model list,
        # and still cannot satisfy an account pin on its own.
        return {"email": actual or "email not reported by client", "authMethod": "grok.com",
                "subscriptionType": "subscription sign-in confirmed", "signed_in": True,
                "identity_verified": bool(actual and expected), "features": features}
    # These clients do not always disclose their account. Do not invent proof.
    return {"email": actual or "not reported by client", "authMethod": kind,
            "subscriptionType": "authenticated", "identity_verified": bool(actual and expected),
            "features": features}


def codex_review_overrides(profile: dict[str, Any], workspace: Path) -> list[str]:
    """Disable every MCP server the client resolves for this workspace.

    A shell sandbox does not constrain a separately started MCP server. Query
    the official configuration surface; never parse a credential store.
    """
    proc = subprocess.run([binary("codex"), "mcp", "list", "--json"],
                          env=clean_env(profile), cwd=workspace, text=True,
                          capture_output=True, timeout=30, check=False)
    try:
        servers = json.loads(proc.stdout)
        if proc.returncode or not isinstance(servers, list):
            raise ValueError
        flags = ["-c", "apps._default.enabled=false", "-c", "features.apps=false",
                 "-c", "features.plugins=false", "-c", "features.hooks=false"]
        for server in servers:
            name = server["name"]
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                raise ValueError
            flags += ["-c", f"mcp_servers.{name}.enabled=false"]
        return flags
    except (ValueError, KeyError, TypeError) as exc:
        raise WindError("cannot list Codex MCP servers; refusing an unverified review boundary") from exc


def run_process(command: list[str], *, env: dict[str, str], cwd: Path, prompt: str, timeout: int) -> tuple[int, str, bool, str]:
    process = subprocess.Popen(
        command,
        env=env,
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    def stop(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS can report EPERM for a group whose only member is
            # already a zombie. Reap that child without masking real errors.
            if process.poll() is None:
                process.send_signal(sig)
    try:
        output, diagnostics = process.communicate(prompt, timeout=timeout)
        return process.returncode, output, False, diagnostics
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        stop(signal.SIGTERM)
        try:
            output, diagnostics = process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            stop(signal.SIGKILL)
            # An updater or daemon may have started its own session and kept
            # the pipes. Never let that turn a timeout into an infinite wait.
            try:
                output, diagnostics = process.communicate(timeout=1)
            except subprocess.TimeoutExpired as remaining:
                def partial(data):
                    return data.decode("utf-8", "replace") if isinstance(data, bytes) else (data or "")
                output, diagnostics = partial(remaining.output), partial(remaining.stderr)
                for stream in (process.stdin, process.stdout, process.stderr):
                    with contextlib.suppress(OSError):
                        stream.close()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=1)
        if isinstance(exc, KeyboardInterrupt):
            return 130, output, False, diagnostics
        return 124, output, True, diagnostics
    finally:
        signal.signal(signal.SIGTERM, previous_term)


def exchange_path(config: dict[str, Any], name: str, workspace: Path) -> Path:
    raw = config.get("log_dir", str(home_dir() / "exchanges"))
    directory = Path(raw).expanduser()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o777 != 0o700:
        raise WindError(f"exchange directory must be private (mode 700): {directory}")
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    slug = "".join(c if c.isalnum() or c in "-_" else "_" for c in workspace.name)[:40]
    return directory / f"{stamp}-{os.getpid()}-{name}-{slug}.md"


def record_exchange(
    path: Path,
    *,
    name: str,
    profile: dict[str, Any],
    status: dict[str, Any],
    workspace: Path,
    mode: str,
    command: list[str],
    prompt: str,
    output: str,
    returncode: int,
    elapsed: float,
    diagnostics: str = "",
    config: dict[str, Any] | None = None,
    model: str = "default",
    effort: str = "default",
    delivery: str = "",
) -> None:
    config = config or load_config()
    rendered_command = " ".join(command)
    text = (
        f"# Delegated to {name}\n\n"
        f"- Worker: {name} ({profile['label']})\n"
        f"- Account: {status['email']}\n"
        f"- Subscription: {status.get('subscriptionType') or 'unknown'}\n"
        f"- Working directory: {workspace}\n"
        f"- Workspace: {workspace}\n"
        f"- Mode: {mode}\n"
        f"- Exit code: {returncode}\n"
        f"- Exit: {returncode}\n"
        f"- Duration seconds: {elapsed:.1f}\n"
        f"- Command: `{rendered_command}`\n\n"
        "## Prompt sent\n\n"
        f"{prompt.rstrip()}\n\n"
        "## Reply\n\n"
        f"{output.rstrip()}\n"
    )
    if diagnostics:
        text += "\n## Client diagnostics (stderr)\n\n" + diagnostics[:200_000].rstrip() + "\n"
        if len(diagnostics) > 200_000:
            text += f"\nDiagnostics truncated; original length {len(diagnostics)} characters.\n"
    kind = profile.get("kind", "claude")
    sandbox = ("read-only tools, no MCP servers" if kind == "claude" and mode == "review" else
               "none, bypassPermissions" if kind == "claude" else
               "read-only" if kind == "codex" and mode == "review" else
               "none, full access" if kind == "codex" and profile.get("full_access") is True else
               "workspace-write" if kind == "codex" else
               "not enforced, remote bot instruction only" if kind in ("grokbot", "muse") and mode == "review" else
               "none, remote assistant" if kind == "muse" else
               "plan mode, terminal sandbox, not an OS sandbox" if kind == "antigravity" and mode == "review" else
               "none, dangerously-skip-permissions" if kind == "antigravity" else mode)
    guard = kind == "codex" and (mode == "review" or profile.get("full_access") is not True)
    kept = "CURSOR_API_KEY" if kind == "cursor" and profile.get("auth") == "api_key" else ""
    cleared = [key for key in (*VENDOR_KEYS, "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY") if key != kept]
    kept_note = f"{kept}, this worker's own sign-in" if kept else "none"
    text = text.replace("## Prompt sent", f"- Sandbox: {sandbox}\n- Browser guard applied: {'yes' if guard else 'no'}\n"
                        f"- Credentials cleared: {' '.join(cleared)}\n"
                        f"- Credentials kept: {kept_note}\n\n## Prompt sent", 1)
    if kind == "grokbot":
        source = profile.get("api_key_env") or profile.get("api_key_file")
        text = re.sub(r"- Credentials cleared:.*\n- Credentials kept:.*\n",
                      lambda match: "- No subprocess is started.\n- Credentials kept: " + source +
                      ", used to authenticate to api.cursor.com\n", text, count=1)
    if kind == "muse":
        text = re.sub(r"- Credentials cleared:.*\n- Credentials kept:.*\n",
                      "- No assistant CLI is started and no credential is read.\n"
                      "- Credentials kept: none; the Muse app's own sign-in, through its window\n", text, count=1)
    if delivery:
        title = {"unsent": "Unsent prompt", "uncertain": "Attempted prompt"}.get(delivery, "Prompt sent")
        text = text.replace("## Prompt sent", f"- Delivery: {delivery}\n\n## {title}", 1)
    cap = int((config.get("log") or {}).get("max_exchange_kb", 200)) * 1024
    encoded = text.encode()
    truncated = len(encoded) > cap
    if truncated:
        notice = "\n[Exchange capped on disk; stdout was complete.]\n"
        text = encoded[:cap - len(notice.encode())].decode("utf-8", errors="ignore") + notice
    path.write_text(text)
    path.chmod(0o600)
    row = {"ts": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "worker": profile.get("_role", name), "account": status["email"], "mode": mode,
           "cwd": str(workspace), "model": model, "effort": effort, "exit": returncode,
           "duration_s": elapsed, "prompt_bytes": len(prompt.encode()), "reply_bytes": len(output.encode()),
           "exchange": str(path), "sandbox": sandbox, "browser_guard": guard,
           "truncated": truncated}
    if delivery:
        row["delivery"] = delivery
    ledger = path.parent / (dt.datetime.now().strftime("%Y-%m") + ".jsonl")
    fd = os.open(ledger, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(row) + "\n").encode())
    finally:
        os.close(fd)
    days = int((config.get("log") or {}).get("prune_days", 30))
    if days > 0:
        try:
            prune_exchanges(path.parent, days)
        except OSError as exc:
            # The exchange is already committed. A housekeeping failure
            # must never tell the caller that nothing was sent.
            print(f"second-wind: could not prune old exchanges: {exc}", file=sys.stderr)


def prune_exchanges(folder: Path, days: int):
    """Avoid scanning a large history on every call. A changed retention
    period takes effect on the next run, even within the same hour."""
    now = time.time()
    marker = folder / ".second-wind-retention"
    try:
        if 0 <= now - marker.stat().st_mtime < 3600 and marker.read_text() == str(days):
            return
    except (FileNotFoundError, UnicodeError):
        pass
    cutoff = now - days * 86400
    with os.scandir(folder) as entries:
        for old in entries:
            if not EXCHANGE_NAME.match(old.name) or not old.is_file(follow_symlinks=False):
                continue
            try:
                if old.stat(follow_symlinks=False).st_mtime < cutoff:
                    os.unlink(old.path)
            except FileNotFoundError:
                pass  # another worker pruned it
    fd, temporary = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(str(days))
        os.replace(temporary, marker)
    finally:
        Path(temporary).unlink(missing_ok=True)


def account_status(config, name):
    """A bounded, public subset of the auth result. Never print raw JSON."""
    try:
        profile = account(config, name)
        if profile.get("kind") == "muse":
            muse = _sibling("muse")
            path = muse.state_path(profile)
            saved = muse.read_state(path) if path.exists() else {}
            if saved.get("open") or saved.get("unread"):
                action = remote_action(config, profile, "check")
                delivery = "pending" if saved.get("confirmed") else "uncertain"
                return {"name": name, "state": "BLOCKED", "delivery_ready": False,
                        "delivery_status": "retry_notice" if saved.get("retry_notice") else delivery,
                        "error": muse.pending_hint(saved, action)}
        result = auth_status(profile, check_limits=True)
        verified = profile.get("kind", "claude") == "claude" or bool(result.get("identity_verified"))
        row = {"name": name, "state": "READY" if verified else "AUTH",
               "email": result["email"], "subscription": result.get("subscriptionType") or "unknown",
               "client": result["authMethod"], "identity_verified": verified}
        if result.get("signed_in") is True:
            row["signed_in"] = True
        if result.get("delivery_status"):
            row["delivery_status"] = result["delivery_status"]
            if result["delivery_status"] == "pending":
                action = remote_action(config, profile, "check")
                row.update(state="BLOCKED", delivery_ready=False,
                           error=f"Grok Bot reply pending. Run {action}. Never resend.")
        if result.get("spent"):
            reset = result.get("reset")
            row.update(state="LIMIT", error="No remaining Codex allowance" + (f" ({reset})" if reset else ""))
        return row
    except DeliveryBlocked as exc:
        return {"name": name, "state": "BLOCKED", "client": exc.identity["authMethod"],
                "identity_verified": bool(exc.identity.get("identity_verified")),
                "delivery_ready": False, "delivery_status": exc.delivery_status, "error": str(exc)}
    except (WindError, OSError, subprocess.SubprocessError, ValueError) as exc:
        canonical = config.get("aliases", {}).get(name, name)
        kind = config["accounts"].get(canonical, {}).get("kind")
        missing = kind == "grokbot" and ("key is missing" in str(exc) or "401" in str(exc))
        return {"name": name, "state": "NOT READY" if missing else "BLOCKED", "error": str(exc)}


def command_status(args: argparse.Namespace) -> int:
    from concurrent.futures import ThreadPoolExecutor
    config = load_config()
    names = [args.account] if args.account else sorted(config["accounts"])
    # AppKit and macOS Accessibility calls stay on the main thread.
    later = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for name in names:
            canonical = config["aliases"].get(name, name)
            if config["accounts"].get(canonical, {}).get("kind") != "muse":
                later[name] = pool.submit(account_status, config, name)
        local = {name: account_status(config, name) for name in names if name not in later}
        results = [later[name].result() if name in later else local[name] for name in names]
    ok = bool(results) and all("error" not in row for row in results)
    if args.json:
        print(json.dumps({"ok": ok, "accounts": results}, indent=2))
    elif not results:
        print("No enabled accounts. Run second-wind start for setup.")
    else:
        for row in results:
            detail = row.get("error") or f"{row['email']}  {row['subscription']}  {row['client']}"
            print(f"{row['state']:<6} {row['name']:<19} {detail}")
    return 0 if ok else 3


def write_config(data: dict[str, Any]) -> None:
    root = home_dir()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if config_path().exists():
        backup = root / f"config.backup-{time.time_ns()}.json"
        with config_path().open("rb") as inp, os.fdopen(os.open(
                backup, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as out:
            shutil.copyfileobj(inp, out)
    swlib.write_json_atomic(str(config_path()), data)
    ours = sorted(path for path in root.glob("config.backup-*.json")
                  if re.fullmatch(r"config\.backup-\d{15,}\.json", path.name))
    for old in ours[:-5]:
        old.unlink(missing_ok=True)


def save_setup(data, previous):
    """A slow identity check must never overwrite an overlapping config edit."""
    with swlib.config_lock():
        actual = config_path().read_bytes() if config_path().exists() else None
        if actual != previous:
            raise WindError("Configuration changed during setup. No changes saved. Try again.")
        write_config(data)


def command_migrate(args: argparse.Namespace) -> int:
    """Merge legacy account metadata; preserve sign-ins, hooks and source logs."""
    source = Path(args.config).expanduser()
    old = json.loads(source.read_text())
    if not isinstance(old, dict) or old.get("version") != 1 or not isinstance(old.get("accounts"), dict):
        raise WindError("migration expects a Codex Wind version 1 config")
    previous = config_path().read_bytes() if config_path().exists() else None
    raw = json.loads(previous) if previous is not None else {
        "version": 4, "level": "reviewer", "defaults": {"mode": "review"},
        "accounts": {}, "log": {"dir": str(home_dir() / "log"), "max_exchange_kb": 200, "prune_days": 30}}
    if raw.get("version") != 4:
        raise WindError("migration destination must be Second Wind version 4")
    data = json.loads(json.dumps(raw))
    data.setdefault("accounts", {})
    data.setdefault("aliases", {})
    current = normalise_config(data)
    for name, profile in old["accounts"].items():
        account(old, name)
        kind = profile.get("kind", "claude")
        matches = []
        for target, existing in current["accounts"].items():
            if existing.get("kind", "claude") != kind:
                continue
            if kind in ("claude", "codex") and Path(existing.get("config_dir", "")).expanduser().resolve() != Path(profile["config_dir"]).expanduser().resolve():
                continue
            before, incoming = existing.get("expected_email"), profile.get("expected_email")
            if before and incoming and before.casefold() != incoming.casefold():
                raise WindError(f"migration identity conflict for {name}; saved emails differ")
            matches.append(target)
        target = matches[0] if matches else name
        reserved = name in ROLE_NAMES and name in data
        if (name in current["accounts"] or reserved) and (not matches or target != name):
            raise WindError(f"migration account-name conflict: {name}")
        if target == name and not matches:
            if name in data["aliases"]:
                raise WindError(f"migration alias conflict: {name}")
            data["accounts"][name] = profile
        elif name != target:
            if name in data["aliases"] and data["aliases"][name] != target:
                raise WindError(f"migration alias conflict: {name}")
            data["aliases"][name] = target
        if matches and profile.get("expected_email") and not current["accounts"][target].get("expected_email"):
            if target in data["accounts"]:
                data["accounts"][target]["expected_email"] = profile["expected_email"]
            else:
                data[target]["expected_email"] = profile["expected_email"]
                data[target]["account"] = profile["expected_email"]
        current = normalise_config(data)
    # Validate before writing. Migration never changes the original files.
    for name in current["accounts"]:
        account(current, name)
    destination = Path(current["log_dir"]).expanduser()
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    if destination.stat().st_mode & 0o777 != 0o700:
        raise WindError("shared log directory must be private (mode 700)")
    previous_logs = Path(old.get("log_dir") or source.parent / "exchanges").expanduser()
    originals = [] if previous_logs.resolve() == destination.resolve() else sorted(previous_logs.glob("*.md"))
    for original in originals:
        target = destination / ("legacy-codex-wind-" + original.name)
        if target.exists() and target.read_bytes() != original.read_bytes():
            raise WindError(f"legacy exchange conflict: {target.name}")
    save_setup(data, previous)
    copied = 0
    known = set()
    for ledger in destination.glob("*.jsonl"):
        for line in ledger.read_text().splitlines():
            try:
                known.add(json.loads(line).get("migration_id"))
            except ValueError:
                continue
    for original in originals:
        target = destination / ("legacy-codex-wind-" + original.name)
        if target.exists() and target.read_bytes() != original.read_bytes():
            raise WindError(f"legacy exchange conflict: {target.name}")
        # The source has already been authorised for this migration. Copy only
        # exchange documents, never credentials or settings in that directory.
        if not target.exists():
            fd, temporary = tempfile.mkstemp(prefix=".migration-", dir=destination)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(original.read_bytes())
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)
            copied += 1
        identity = hashlib.sha256((str(original.resolve()) + "\n").encode() + original.read_bytes()).hexdigest()
        if identity not in known:
            text = original.read_text()
            header = re.split(r"^## ", text, maxsplit=1, flags=re.M)[0]
            fields = dict(re.findall(r"^- ([^:\n]+): (.*)$", header, re.M))
            try:
                when = dt.datetime.strptime(original.name[:15], "%Y%m%d-%H%M%S").astimezone(dt.timezone.utc)
                exit_code = int(fields.get("Exit", "0"))
                duration = float(fields.get("Duration seconds", "0"))
            except ValueError:
                when = dt.datetime.fromtimestamp(original.stat().st_mtime, dt.timezone.utc)
                exit_code, duration = 2, 0
            alias = fields.get("Worker", "legacy").split(" ", 1)[0]
            row = {"ts": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "worker": data.get("aliases", {}).get(alias, alias),
                   "account": fields.get("Account", "unknown"), "mode": fields.get("Mode", "review"),
                   "cwd": fields.get("Workspace", "unknown"), "exit": exit_code, "duration_s": duration,
                   "exchange": str(target), "migration_id": identity, "prompt_bytes": 0,
                   "reply_bytes": 0, "truncated": False, "legacy": True}
            ledger = destination / (when.strftime("%Y-%m") + ".jsonl")
            fd = os.open(ledger, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (json.dumps(row) + "\n").encode())
            finally:
                os.close(fd)
            known.add(identity)
    print(f"Second Wind configured at {config_path()}; copied {copied} legacy exchanges. Original files kept.")
    return 0


def read_prompt(path):
    if not path:
        raise WindError("Supply --prompt-file PATH or use --prompt-file - for standard input.")
    if path == "-":
        text = sys.stdin.read()
    else:
        source = Path(path).expanduser()
        if not source.is_file():
            raise WindError(f"prompt file does not exist: {source}")
        text = source.read_text()
    if not text.strip():
        raise WindError("prompt file is empty")
    return text


def model_choice(profile, args):
    """Validate against this profile's recent catalogue. No network or login."""
    import models
    kind = profile.get("kind", "claude")
    name = profile["_role"]
    model = args.model or profile.get("model")
    effort = args.effort or profile.get("effort")
    if model and (model.startswith("-") or any(ch.isspace() for ch in model)):
        raise WindError("Invalid model id")
    if kind in ("muse", "grokbot"):
        if model or effort:
            raise WindError(("Muse" if kind == "muse" else "Grok Bot") + " does not support --model or --effort")
        return None, None, None, None
    data = models.load(name)
    cfg = swlib.load_config()
    age = time.time() - (swlib.number(data.get("fetched_at")) or 0)
    if kind == "codex" and (not data.get("models") or age > models.LIST_TTL):
        try:
            local = models.read_codex(name, profile, cfg, None)
            if local["fetched_at"] > (swlib.number(data.get("fetched_at")) or 0):
                data, age = local, time.time() - local["fetched_at"]
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            pass
    if not swlib.current_catalogue(data):
        data = {}
    current, level, _ = models.effective(name, kind, profile, cfg, data)
    actual = model or current
    recent = data if -60 <= age <= models.LIST_TTL and not data.get("error") else {}
    authoritative = ((kind == "codex" and recent.get("source") == "app-server")
                     or kind in ("antigravity", "cursor", "grok"))
    if authoritative and model and recent.get("models") and not models.model_entry(recent, model):
        raise WindError(f"{model} is absent from {name}'s recent list. Run second-wind models {name} --refresh.")
    models.validate_effort(kind, actual, effort or level, recent)
    default_effort = (models.model_entry(data, actual) or {}).get("default_effort")
    return model, effort, actual, effort or level or default_effort


def remote_action(config, profile, action):
    kind = profile["kind"]
    count = sum(p.get("kind") == kind for p in config["accounts"].values())
    return f"{kind} {profile['_role']} {action}" if count > 1 else f"{kind} {action}"


def assistant_account(args):
    """An explicit account on a read, check or drop must never fall back to the default."""
    names = ([args.account] if args.account is not None else []) + (args.account_options or [])
    for name in names:
        validate_name(name)
    if len(set(names)) > 1:
        raise WindError("specify only one assistant account")
    return names[0] if names else None


def preview_run(args, profile, config, workspace, mode, timeout, selected, level):
    kind = profile.get("kind", "claude")
    name = profile["_role"]
    print(f"DRY RUN  {args.account} -> {name} ({kind}) · {mode} · {timeout}s")
    if kind == "grokbot":
        print(f"Bot  {grokbot_name(profile, args.bot)} · prompt only, no local files")
    elif kind == "muse":
        chat = "main chat" if args.main_chat else "new side chat"
        if args.detach:
            chat += " · return when visible, collect with muse check"
        print(f"Muse  {profile.get('assistant') or 'assistant unpinned'} · {chat}")
    else:
        print(f"Workspace  {workspace}")
        print(f"Model  {selected or 'client default'} · effort {level or 'client default'}")
    if kind in ("muse", "grokbot"):
        print("The remote assistant follows instructions. Review has no local sandbox.")
    elif mode == "work":
        print("Work can modify files. " + ("Codex uses workspace-write." if kind == "codex" and
              profile.get("full_access") is not True else "This account runs with elevated permissions."))
    if swlib.spent(swlib.reading_key(name, config), cfg=config):
        print("The last reading shows this account is out of allowance.")
    print("Offline preview only. No sign-in checked, no prompt sent and no exchange written.")
    return 0


def command_run(args: argparse.Namespace) -> int:
    try:
        config = load_config()
        profile = account(config, args.account)
    except (WindError, OSError, ValueError) as exc:
        raise WindError(str(exc) + "; nothing sent") from None
    native = bool(getattr(args, "session_result", None) or getattr(args, "resume", None))
    if native and profile.get("kind", "claude") not in ("claude", "codex"):
        raise WindError("native sessions require Claude or Codex")
    if getattr(args, "resume", None):
        import uuid
        try:
            uuid.UUID(args.resume)
        except ValueError:
            raise WindError("resume requires a native session UUID") from None
    if getattr(args, "main_chat", False) and profile.get("kind") != "muse":
        raise WindError("--main-chat is only available for Muse")
    if getattr(args, "side_chat", False) and profile.get("kind") != "muse":
        raise WindError("--side-chat is only available for Muse")
    if profile.get("kind") == "muse" and not getattr(args, "side_chat", False):
        args.main_chat = bool(args.main_chat or profile.get("default_chat") == "main")
    if getattr(args, "detach", False) and profile.get("kind") != "muse":
        raise WindError("--detach is only available for Muse")
    kind = profile.get("kind", "claude")
    if args.bot and kind != "grokbot":
        raise WindError("--bot is only available for Grok Bot")
    if not (args.review or args.work):
        fallback = "review" if getattr(args, "legacy_default", False) else None
        chosen = "review" if kind in ("muse", "grokbot") else (config.get("defaults") or {}).get("mode", fallback)
        if chosen is not None and chosen not in ("review", "work"):
            raise WindError("invalid defaults.mode")
        if chosen not in ("review", "work"):
            if args.dry_run:
                chosen = "review"
            else:
                raise WindError("run requires --review or --work")
        setattr(args, chosen, True)
    mode = "work" if args.work else "review"
    workspace = Path(args.workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise WindError(f"workspace is not a directory: {workspace}")
    timeout = args.timeout if args.timeout is not None else config.get("timeout_seconds", 7200)
    if timeout <= 0:
        raise WindError("timeout must be a positive number of seconds")
    model, effort, selected, level = model_choice(profile, args)
    if args.dry_run:
        return preview_run(args, profile, config, workspace, mode, timeout, selected, level)
    if not args.prompt_file:
        raise WindError("run requires --prompt-file PATH or --prompt-file -")
    if profile.get("kind") == "grokbot":
        bot = grokbot_name(profile, args.bot)
        with conversation_lock(grokbot_state(profile, bot).name, "Grok Bot"):
            return run_grokbot(args, config, profile)
    if profile.get("kind") == "muse":
        with conversation_lock("muse-window", "Muse"):
            return _sibling("muse").run(args, config, profile)
    prompt = read_prompt(args.prompt_file)
    metadata = Path(args.session_result).expanduser() if args.session_result else None
    if metadata and (os.path.lexists(metadata) or not metadata.parent.is_dir()):
        raise WindError("--session-result needs a new file in an existing directory. Nothing sent.")
    # A cached, explicitly observed identity/plan change blocks delegation.
    role = profile.get("_role", args.account)
    if config.get("version") == 4 and role in swlib.enabled_roles(config):
        # A plan that changed under the same sign-in is accepted, and said.
        for change in swlib.settle_plans(config):
            print(f"second-wind: {change['label']} {swlib.plan_change_words(change)}; "
                  "now expected.", file=sys.stderr)
        # A supported plan change for a separate home may just have been
        # settled and announced. Use the same current pin for the live check.
        if kind == "codex":
            profile["plan"] = (config.get(role) or {}).get("plan")
        drift = swlib.identity_drift(role, config)
        if drift:
            raise WindError(f"{role} sign-in changed: {drift}; restore it or explicitly repin it")
    cache = swlib.reading_key(role, config)
    if not args.ignore_usage and swlib.spent(cache, cfg=config):
        usage = swlib.load_usage(cache)
        pin = profile.get("expected_email")
        observed = usage.get("account")
        if not pin or not observed or pin.casefold() == str(observed).casefold():
            note = swlib.spent_reset_note("codex" if kind == "codex" else role, usage)
            if cache == role:
                refresh_usage(profile, [role])
            print(f"second-wind: {profile['label']} has no allowance left on its last reading"
                  f"{' (' + note + ')' if note else ''}; nothing sent. "
                  "Choose another account, or pass --ignore-usage if the reading is wrong.",
                  file=sys.stderr)
            return EXIT_OUT_OF_ALLOWANCE
    # Ask the already-open Codex connection about limits when the last
    # local observation is missing or over five minutes old.
    age = swlib.cache_age(cache) if kind == "codex" else None
    check_limits = kind == "codex" and not args.ignore_usage and (age is None or age < -60 or age >= 300)
    status = auth_status(profile, inspect=False, check_limits=check_limits)
    if status.get("spent"):
        reset = status.get("reset")
        print(f"second-wind: {profile['label']} has no remaining Codex allowance"
              f"{' (' + reset + ')' if reset else ''}. Nothing sent.", file=sys.stderr)
        return EXIT_OUT_OF_ALLOWANCE
    command = [client_binary(profile)]
    if kind == "claude":
        command += ["-p", "--add-dir", str(workspace)]
        if mode == "work":
            command += ["--permission-mode", "bypassPermissions"]
        else:
            command += ["--tools", "Read,Glob,Grep", "--settings", '{"disableAllHooks":true}',
                        "--disable-slash-commands", "--disallowed-tools",
                        "Edit,Write,NotebookEdit,Bash,BashOutput,KillShell",
                        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
            if not native:
                command += ["--no-session-persistence"]
    elif kind == "codex":
        command += ["exec", "--skip-git-repo-check", "-C", str(workspace)]
        if mode == "review":
            command += ["-s", "read-only", *codex_review_overrides(profile, workspace)]
            if not native:
                command += ["--ephemeral"]
        elif profile.get("full_access") is True:
            command += ["--dangerously-bypass-approvals-and-sandbox"]
        else:
            command += ["--approve-for-me"]
        if mode == "review" or profile.get("full_access") is not True:
            prompt = "You are sandboxed. Do not launch browsers; return browser verification to the caller.\n\n" + prompt
    elif kind == "grok":
        command += ["--output-format", "json"]
        command += (["--tools", "Read,Glob,Grep", "--disallowed-tools", "Write,Edit,Bash",
                     "--no-subagents", "--disable-web-search"] if mode == "review" else
                    ["--permission-mode", "bypassPermissions"])
    elif kind == "cursor":
        if args.effort:
            raise WindError("Cursor does not support --effort; use a parameterised --model")
        command += ["-p", "--trust"]
        command += ["--mode", "plan"] if mode == "review" else ["--force"]
    elif kind == "antigravity":
        # No -p: it takes the prompt as its value. With stdin not a terminal
        # agy reads the prompt from stdin, which keeps it out of ps.
        command += ["--output-format", "json", "--add-dir", str(workspace), "--print-timeout", f"{timeout}s"]
        command += ["--mode", "plan", "--sandbox"] if mode == "review" else ["--dangerously-skip-permissions"]
        if mode == "review":
            # Headless review denies shell commands and a denial ends the turn
            # with no answer; Gemini Flash reaches for cat unless told not to.
            if "disable-slash-commands" in status.get("features", ()):
                command += ["--disable-slash-commands"]
            prompt = ("Terminal commands are blocked in this session and end it. "
                      "Read files only with your file-viewing tools.\n\n" + prompt)
    if mode == "review":
        prompt = (
            "You are in review mode. Do not edit files or run shell commands that change anything. "
            "Do not claim to have changed anything.\n\n" + prompt
        )
    if native:
        command += ["--output-format", "json"] if kind == "claude" else ["--json"]
        if getattr(args, "resume", None) and kind == "claude":
            command += ["--resume", args.resume]
    if model:
        command += ["--model", model]
    if effort:
        if kind == "codex":
            command += ["-c", f'model_reasoning_effort="{effort}"']
        else:
            command += ["--reasoning-effort" if kind == "grok" else "--effort", effort]

    # Reserve a private record before spending allowance. A failed worker or
    # empty final message must be recorded with the same exit code we return.
    path = exchange_path(config, args.account, workspace)
    with path.open("x"):
        pass
    path.chmod(0o600)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="second-wind-") as temporary:
        final = Path(temporary) / "final.txt"
        if kind == "codex":
            command += ["-o", str(final)]
        if kind == "grok":
            # Supported by the official client; avoids exposing the prompt in ps.
            prompt_file = Path(temporary) / "prompt.txt"
            prompt_file.write_text(prompt)
            prompt_file.chmod(0o600)
            command += ["--prompt-file", str(prompt_file)]
        if native and kind == "codex" and getattr(args, "resume", None):
            command += ["resume", args.resume, "-"]
        session_id = None
        try:
            returncode, output, timed_out, diagnostics = run_process(
                command, env=clean_env(profile), cwd=workspace,
                prompt=prompt, timeout=timeout,
            )
            if native:
                raw_output = output
                if kind == "codex":
                    for line in raw_output.splitlines():
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(event, dict) and event.get("type") == "thread.started":
                            session_id = event.get("thread_id")
                else:
                    try:
                        event = json.loads(raw_output)
                        session_id = event.get("session_id")
                        output = event.get("result", "")
                        if not isinstance(output, str):
                            output = ""
                        if event.get("is_error"):
                            returncode = returncode or 4
                    except (ValueError, AttributeError):
                        output = ""
                        returncode = returncode or 4
                        diagnostics += "\nInvalid Claude session response\n"
                if session_id:
                    import uuid
                    try:
                        session_id = str(uuid.UUID(session_id))
                    except (ValueError, TypeError, AttributeError):
                        session_id = None
                if returncode == 0 and not session_id:
                    returncode = 4
                    diagnostics += "\nClient returned no valid native session id\n"
            if kind == "codex":
                # Event streams and startup banners can include tool output.
                # The final-message file is the only source of the reply.
                if returncode and output and OUT_OF_ALLOWANCE.search(output[-4000:]):
                    diagnostics += "\nUsage limit reached.\n"
                output = final.read_text(errors="replace") if final.is_file() else ""
            if kind == "grok" and returncode == 0:
                try:
                    result = json.loads(output)
                    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
                        raise ValueError("missing final text")
                    output = result["text"]
                    if result.get("stopReason") not in ("end_turn", "stop_sequence"):
                        returncode = 4
                        diagnostics += f"\nGrok did not finish its turn: {result.get('stopReason')}\n"
                except ValueError as exc:
                    returncode, output = 4, ""
                    diagnostics += f"\nInvalid Grok final response: {exc}\n"
            if kind == "antigravity" and not timed_out:
                try:
                    result = json.loads(output[output.index("{"):])
                    if not isinstance(result, dict) or not isinstance(result.get("response"), str):
                        raise ValueError("missing response")
                    output = result["response"]
                    if result.get("status") != "SUCCESS":
                        returncode = returncode or 4
                        diagnostics += f"\nAntigravity status {result.get('status')}: {result.get('error') or ''}\n"
                except ValueError as exc:
                    returncode, output = returncode or 4, ""
                    diagnostics += f"\nInvalid Antigravity response: {exc}\n"
        except (OSError, subprocess.SubprocessError) as exc:
            returncode, output, timed_out, diagnostics = 2, "", False, str(exc)
    if returncode == 0 and not output.strip():
        returncode = 4
        print("second-wind: worker returned an empty response", file=sys.stderr)
    out_of_allowance = (returncode not in (0, 124, 130) and
                        bool(OUT_OF_ALLOWANCE.search(diagnostics[-4000:] + output[-2000:])))
    if out_of_allowance:
        returncode = EXIT_OUT_OF_ALLOWANCE
    elapsed = time.monotonic() - started
    if metadata:
        try:
            with metadata.open("x") as handle:
                metadata.chmod(0o600)
                json.dump({"session_id": session_id, "account": args.account,
                           "workspace": str(workspace), "exit_code": returncode}, handle)
        except OSError as exc:
            returncode = returncode or 4
            diagnostics += f"\nClient ran. Session metadata could not be saved ({exc}). Do not retry automatically.\n"
    record_exchange(
        path,
        name=args.account,
        profile=profile,
        status=status,
        workspace=workspace,
        mode=mode,
        command=command,
        prompt=prompt,
        output=output,
        returncode=returncode,
        elapsed=elapsed,
        diagnostics=diagnostics, config=config, model=model or "default", effort=effort or "default",
    )
    if output:
        print(output, end="" if output.endswith("\n") else "\n")
    if diagnostics and returncode:
        print(diagnostics[-4000:], file=sys.stderr)
    elif diagnostics:
        print(f"second-wind: client diagnostics retained in exchange ({len(diagnostics)} characters)", file=sys.stderr)
    if timed_out:
        print(f"second-wind: worker timed out after {timeout}s", file=sys.stderr)
    if out_of_allowance:
        print(f"second-wind: {profile['label']} is out of allowance (exit {EXIT_OUT_OF_ALLOWANCE}); "
              "choose another account", file=sys.stderr)
    print(f"second-wind: exchange {path}", file=sys.stderr)
    if config.get("version") == 4 and role in swlib.enabled_roles(config):
        # A run that found the account empty is news whatever the last reading said.
        roles = [role] + (["primary"] if "primary" in swlib.enabled_roles(config) else [])
        refresh_usage(profile, roles, always=[role] if out_of_allowance else [])
    elif (config.get("version") == 4 and role in swlib.named_readers(config)
          and os.environ.get("SW_NO_REFRESH") != "1"
          and not swlib.recently_read(cache, seconds=0 if out_of_allowance else 300)):
        with open(os.devnull, "w") as sink:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "usage", role, "--refresh"],
                             env=swlib.client_env(), stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
                             start_new_session=True)
    if kind == "antigravity" and os.environ.get("SW_NO_REFRESH") != "1":
        reader = Path(__file__).resolve().with_name("antigravity-usage.py")
        with open(os.devnull, "w") as sink:
            subprocess.Popen([sys.executable, str(reader), "--account", role, "--if-older",
                              "0" if out_of_allowance else "5"],
                             env=swlib.client_env(), stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
                             start_new_session=True)
    return returncode


def refresh_usage(profile: dict[str, Any], roles: list[str], always: list[str] | None = None) -> list[str]:
    """Start a background reading for the roles nobody has read in the last
    five minutes. Returns the roles asked for. Every job used to force one, and
    fifty jobs a day got an account's usage endpoint rate limited."""
    if os.environ.get("SW_NO_REFRESH") == "1":
        return []
    import swlib
    due = [role for role in dict.fromkeys(roles)
           if not swlib.recently_read(role, seconds=0 if role in (always or []) else 300)]
    if not due:
        return []
    refresh = Path(__file__).resolve().with_name("usage-refresh.sh")
    with open(os.devnull, "w") as sink:
        subprocess.Popen(["/bin/sh", str(refresh), "--force", "--only", *due],
                         env=clean_env(profile), stdin=subprocess.DEVNULL, stdout=sink, stderr=sink,
                         start_new_session=True)
    return due


class GrokBotNotIssued(WindError):
    """The deadline passed before the request was issued."""


class GrokBotTransient(WindError):
    """The server may have accepted a request whose response was lost."""


class GrokBotRouteMissing(WindError):
    """A saved conversation cannot be read through the legacy API."""


class GrokBot:
    """The withdrawn client's conversation routes, one configured bot per call."""

    def __init__(self, profile):
        self.profile = profile
        variable = profile.get("api_key_env")
        if variable:
            self.key = os.environ.get(variable, "").strip()
        else:
            path = Path(profile["api_key_file"]).expanduser()
            if not path.exists():
                raise WindError("Grok Bot key is missing; check the configured key file")
            if path.stat().st_mode & 0o777 != 0o600 or not path.is_file():
                raise WindError("Grok Bot key file must be a regular chmod 600 file")
            self.key = path.read_text().strip()
        if not self.key:
            raise WindError("Grok Bot key is missing; set the configured environment variable or key file")
        self.base = os.environ.get("SW_GROKBOT_BASE_URL", "https://api.cursor.com").rstrip("/")
        self._opener = None
        # Test overrides must never send a real key to an arbitrary host.
        if self.base != "https://api.cursor.com" and not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", self.base):
            raise WindError("Grok Bot base URL override must be a loopback test server")

    def scrub(self, value):
        return str(value).replace(self.key, "[redacted]")

    def request(self, route, body=None, deadline=None):
        import http.client
        import urllib.request
        import urllib.error
        import uuid
        headers = {"authorization": "Bearer " + self.key,
                   "x-cursor-client-type": "agent-serve", "x-request-id": str(uuid.uuid4())}
        data = None
        if body is not None:
            headers["content-type"] = "application/json"
            data = json.dumps(body).encode()
        if deadline is not None and time.monotonic() >= deadline:
            raise GrokBotNotIssued("Grok Bot deadline reached before request")
        timeout = 60 if deadline is None else min(60, max(0.001, deadline - time.monotonic()))
        request = urllib.request.Request(self.base + route, data=data, headers=headers)
        try:
            # Never forward the bearer key to a redirected host.
            if self._opener is None:
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, request, fp, code, message, headers, url):
                        return None
                self._opener = urllib.request.build_opener(NoRedirect)
            with self._opener.open(request, timeout=timeout) as response:
                result = json.load(response)
            if not isinstance(result, dict):
                raise ValueError("expected an object")
            return result
        except urllib.error.HTTPError as exc:
            if route.endswith("/messages") and 400 <= exc.code < 500:
                raise GrokBotRefused(str(exc.code)) from None
            if exc.code == 404 and route.startswith("/v0/grokbot/sessions"):
                raise GrokBotRouteMissing("Grok Bot route returned 404. The legacy conversation route is unavailable. "
                                          "Use grokbot draft for a manual handoff in the app.") from None
            if exc.code == 401:
                raise WindError("Grok Bot key rejected (401 Invalid User API Key)") from None
            try:
                error = json.loads(exc.read())
                detail = error.get("error") or error.get("message") or "request failed"
            except (ValueError, AttributeError):
                detail = "request failed"
            error_type = GrokBotTransient if exc.code >= 500 else WindError
            raise error_type(self.scrub(f"Grok Bot HTTP {exc.code}: {detail}")) from None
        except ValueError as exc:
            raise WindError(self.scrub(f"Grok Bot malformed response: {exc}")) from None
        except (OSError, http.client.HTTPException) as exc:
            raise GrokBotTransient(self.scrub(f"Grok Bot request failed: {exc}")) from None

    def identity(self, deadline=None):
        result = self.request("/v0/me", deadline=deadline)
        email = str(result.get("userEmail") or "")
        if not email:
            raise WindError("Grok Bot identity response has no email")
        expected = self.profile.get("expected_email")
        if expected and expected.casefold() != email.casefold():
            raise WindError(self.scrub(f"Grok Bot identity mismatch: expected {expected}, got {email}"))
        return {"email": self.scrub(email), "authMethod": "grokbot", "subscriptionType": "Grok Bot",
                "identity_verified": bool(expected)}

    def session(self, bot, deadline=None):
        result = self.request("/v0/grokbot/sessions", {"name": bot}, deadline)
        if (not isinstance(result.get("id"), str) or not result["id"].strip() or
                not re.fullmatch(r"-1|[0-9]{1,30}", str(result.get("latestUpdatedSeq")))):
            raise WindError("Grok Bot malformed session response")
        created = result.get("createdAtMs")
        if str(result["latestUpdatedSeq"]) == "-1" and (created is None or
                not isinstance(created, (int, float, str)) or not math.isfinite(float(created)) or
                abs(time.time() * 1000 - float(created)) < 120000):
            raise WindError("Cursor created an empty bot under that name; the configured name probably "
                            "does not match the app. You may want to delete the empty bot in the app.")
        return result, ""

    def route(self, session, suffix):
        from urllib.parse import quote
        return "/v0/grokbot/sessions/" + quote(str(session["id"]), safe="") + "/" + suffix

    def page(self, session, cursor, deadline=None):
        from urllib.parse import urlencode
        route = self.route(session, "entries?") + urlencode({"afterUpdatedSeq": cursor})
        try:
            return self.request(route, deadline=deadline)
        except GrokBotTransient:
            return self.request(route, deadline=deadline)

    def collect(self, session, cursor, deadline, confirm=True, checkpoint=None):
        texts, idle_count, saw_busy = [], 0, False
        self.saw_busy = False
        interval = max(0.001, float(os.environ.get("SW_GROKBOT_POLL_SECONDS", "2")))
        while time.monotonic() < deadline:
            try:
                page = self.page(session, cursor, deadline)
            except WindError:
                if time.monotonic() >= deadline:
                    return "\n\n".join(texts), cursor, False
                raise
            if page.get("latestUpdatedSeq") is None or not isinstance(page.get("entries"), list):
                raise WindError("Grok Bot malformed reply page")
            if (any(not isinstance(entry, dict) for entry in page["entries"]) or
                    not isinstance(page.get("turn") or {}, dict)):
                raise WindError("Grok Bot malformed reply page")
            seq = str(page["latestUpdatedSeq"])
            if not re.fullmatch(r"-1|[0-9]{1,30}", seq):
                raise WindError("Grok Bot malformed reply sequence") from None
            if int(seq) < int(cursor):
                raise WindError("Grok Bot reply sequence moved backwards. Kept the previous cursor.")
            entries = page.get("entries", [])
            turn = page.get("turn") or {}
            queued = turn.get("queued")
            if queued is not None and (type(queued) is not int or queued < 0):
                raise WindError("Grok Bot malformed queued count")
            busy = bool(turn.get("inFlight") or queued)
            saw_busy = saw_busy or busy
            self.saw_busy = saw_busy
            if int(seq) > int(cursor):
                texts.extend(entry["text"] for entry in entries
                             if entry.get("kind") == "send-message" and isinstance(entry.get("text"), str))
                cursor = seq
                if checkpoint:
                    checkpoint(cursor, texts)
            elif entries:
                # A stale repeated page is not evidence that a turn finished.
                raise WindError("Grok Bot returned entries without advancing the cursor")
            if not confirm and busy:
                raise WindError("Grok Bot is busy with an earlier turn. Use read for turns started in the app, or interrupt when asked.")
            idle = not entries and not busy and turn.get("idle") is True
            idle_count = idle_count + 1 if idle else 0
            if idle_count >= (1 if not confirm or saw_busy else 2 if texts else 4):
                return "\n\n".join(texts), cursor, True
            time.sleep(min(interval, max(0, deadline - time.monotonic())))
        return "\n\n".join(texts), cursor, False


def grokbot_name(profile, requested=None):
    requested = requested or profile.get("default_bot")
    for name in profile["bots"]:
        if requested and name.casefold() == requested.casefold():
            return name
    raise WindError("unknown bot; choose one of: " + ", ".join(profile["bots"]))


def grokbot_state(profile, bot):
    identity = profile["_role"] + "\n" + bot
    return home_dir() / ("grokbot-" + hashlib.sha256(identity.encode()).hexdigest() + ".json")


def load_grokbot_state(path):
    """Fail closed on a damaged delivery marker, including valid JSON of the wrong type."""
    try:
        state = json.loads(path.read_text())
        session, cursor = state["session"], state["cursor"]
        if (isinstance(session, dict) and isinstance(session.get("id"), str) and session["id"].strip()
                and re.fullmatch(r"-1|[0-9]{1,30}", str(cursor))
                and isinstance(state.get("workspace"), str) and type(state.get("open")) is bool
                and isinstance(state.get("unread"), list) and all(isinstance(x, str) for x in state["unread"])):
            return state
    except (KeyError, TypeError, ValueError):
        pass
    raise WindError("saved bot cursor is unreadable. Inspect its local state before sending.")


def grokbot_readiness(profile, bot):
    """A valid API key is insufficient evidence of a working chat route.

    Check an existing cursor with GET only. Looking up a bot by name can
    create one, so a fresh setup stops at the identity check.
    """
    client = GrokBot(profile)
    deadline = time.monotonic() + 20
    status = client.identity(deadline)
    path = grokbot_state(profile, bot)
    if not path.exists():
        status["subscriptionType"] = "Grok Bot (identity only, chat untested)"
        status["delivery_status"] = "untested"
        return status
    state = load_grokbot_state(path)
    try:
        page = client.page(state["session"], state["cursor"], deadline)
    except WindError as exc:
        if not status["identity_verified"]:
            raise
        reason = "route_missing" if isinstance(exc, GrokBotRouteMissing) else "unavailable"
        raise DeliveryBlocked("Grok Bot identity matched. " + str(exc), status, reason) from None
    seq = str(page.get("latestUpdatedSeq"))
    if (not isinstance(page.get("entries"), list) or not re.fullmatch(r"-1|[0-9]{1,30}", seq) or
            int(seq) < int(state["cursor"])):
        raise WindError("Grok Bot returned no readable conversation page")
    status["subscriptionType"] = "Grok Bot (chat readable)"
    status["delivery_status"] = "readable"
    if state.get("open") or state.get("unread"):
        status["subscriptionType"] += " · pending, use grokbot check"
        status["delivery_status"] = "pending"
    return status


def grokbot_draft(args):
    """Official deep link. No key, no API, no automatic Send or polling."""
    from urllib.parse import quote, urlencode
    if args.account or args.bot:
        raise WindError("a draft needs --primary or --bot-id from the app, not a legacy account or bot name")
    if not args.prompt_file or bool(args.bot_id) == bool(args.primary):
        raise WindError("draft needs --prompt-file and either --primary or --bot-id ID")
    if args.bot_id and not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", args.bot_id):
        raise WindError("use only the bot ID from the end of its Share link")
    text = " ".join(read_prompt(args.prompt_file).splitlines()).strip()
    text = "Report only. Do not send, post, buy, delete, contact anyone or change anything. " + text
    if len(text.encode("utf-16-le")) // 2 > 1000:
        raise WindError("the Grok Bot draft, including its review instruction, exceeds 1,000 characters. Shorten it.")
    fields = {"id": args.bot_id} if args.bot_id else {}
    fields["text"] = text
    link = "grokbot://app/v1/prompt?" + urlencode(fields, quote_via=quote)
    if args.open:
        if sys.platform != "darwin":
            raise WindError("automatic draft opening requires macOS. Omit --open to get the app link.")
        # Keep the draft out of process arguments and shell history.
        script = """
ObjC.import("AppKit")
const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
const url = $.NSURL.URLWithString($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding))
const workspace = $.NSWorkspace.sharedWorkspace
const app = workspace.URLForApplicationToOpenURL(url)
if (ObjC.unwrap($.NSBundle.bundleWithURL(app).bundleIdentifier) !== "com.anysphere.sand")
    throw Error("unexpected handler")
if (!workspace.openURL(url)) throw Error("could not open")
"""
        proc = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
                              input=link, text=True, capture_output=True, timeout=15)
        if proc.returncode:
            raise WindError("could not open the draft. Check that Grok Bot is installed and signed in.")
    else:
        print(link)
    print("Draft only. The link contains the prompt. Check the bot and the text, then send in the app yourself. "
          "Replies stay in the app.", file=sys.stderr)
    return 0


def save_grokbot_state(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle)
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        Path(temporary).unlink(missing_ok=True)


def grokbot_outcome(phase, interrupted=False, rejected=None, settled=False, text=False, busy=False):
    if phase == "before":
        return (130 if interrupted else 2), "Nothing sent.\n"
    if phase == "sending":
        if rejected is not None:
            return 2, f"Nothing sent: Cursor rejected the message ({rejected}).\n"
        return (130 if interrupted else 124), "The message may have been delivered. Collect with check; never resend.\n"
    if interrupted:
        return 130, "Delivered. Collect with check; never resend.\n"
    if settled and text:
        return 0, ""
    if settled and busy:
        return 4, "Delivered; the bot finished without replying. Never resend.\n"
    return 124, "Delivered. Collect with check; never resend.\n"


def run_grokbot(args, config, profile):
    phase, rejected, was_interrupted = "before", None, False
    client, state, path = None, None, None
    output, diagnostics, settled = "", "", False
    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        try:
            import uuid
            bot = grokbot_name(profile, args.bot)
            if args.model or args.effort:
                raise WindError("Grok Bot does not support --model or --effort")
            workspace = Path(args.workspace).expanduser().resolve()
            if not workspace.is_dir():
                raise WindError("workspace is not a directory")
            prompt = read_prompt(args.prompt_file)
            timeout = args.timeout if args.timeout is not None else int(config.get("timeout_seconds", 7200))
            if timeout <= 0:
                raise WindError("timeout must be a positive number of seconds")
            client = GrokBot(profile)
            status = {"email": "unknown", "authMethod": "grokbot"}
            mode = "work" if args.work else "review"
            prompt = "Everything you need is in this message; you cannot see the caller's files.\n\n" + prompt
            diagnostics = ""
            if mode == "review":
                prompt = ("Report only. Do not send, post, buy, delete, contact anyone or change anything.\n\n" + prompt)
                diagnostics = "Review restriction is an instruction only, not enforced on the remote bot.\n"
            path = exchange_path(config, args.account, workspace)
            path.touch(mode=0o600, exist_ok=False)
            started = time.monotonic()
            deadline = started + timeout
            output, settled = "", False
            state_path = grokbot_state(profile, bot)
            previous = None
            if state_path.exists():
                previous = load_grokbot_state(state_path)
                if previous.get("unread"):
                    raise WindError("unread replies from the last run; run check first")
                if previous.get("open"):
                    raise WindError("an earlier message has not been collected; run check first")
            status = client.identity(deadline)
            session, _ = client.session(bot, deadline)
            if previous and (session["id"] != previous["session"]["id"] or
                             int(session["latestUpdatedSeq"]) < int(previous["cursor"])):
                raise WindError("Grok Bot session changed or moved backwards. Inspect the bot before sending.")
            _, cursor, settled = client.collect(session, str(session["latestUpdatedSeq"]), deadline, confirm=False)
            if not settled:
                raise WindError("Grok Bot did not become idle")
            state = {"cursor": cursor, "session": {"id": client.scrub(session["id"])},
                     "workspace": str(workspace), "mode": mode, "unread": [], "confirmed": False}
            settled = False
            if time.monotonic() >= deadline:
                raise GrokBotNotIssued("Grok Bot deadline reached before request")
            # Record the marker before entering the sending phase: a failed save
            # must still read as nothing sent.
            state["open"] = True
            save_grokbot_state(state_path, state)
            phase = "sending"
            result = client.request(client.route(session, "messages"), {"text": prompt, "messageId": str(uuid.uuid4())}, deadline)
            if result.get("delivery") not in ("accepted_temporal", "duplicate"):
                raise WindError("Grok Bot message was not accepted: " + str(result.get("delivery")))
            phase = "after"
            state["confirmed"] = True
            def checkpoint(cursor, texts):
                state.update(cursor=cursor, unread=[client.scrub(text) for text in texts],
                             started=bool(client.saw_busy or texts))
                save_grokbot_state(state_path, state)
            output, cursor, settled = client.collect(session, cursor, deadline, checkpoint=checkpoint)
        except GrokBotNotIssued as exc:
            phase = "before"
            diagnostics += str(exc) + "\n"
        except GrokBotRefused as exc:
            rejected = str(exc)
        except KeyboardInterrupt:
            was_interrupted = True
            diagnostics += "Interrupted.\n"
        except Exception as exc:
            settled = False
            diagnostics += (client.scrub(exc) if client else str(exc)) + "\n"
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if state:
            output = "\n\n".join(state.get("unread", []))
        code, delivery = grokbot_outcome(phase, was_interrupted, rejected, settled, bool(output.strip()),
                                        getattr(client, "saw_busy", False))
        try:
            if client and path:
                result = ("unsent" if phase == "before" or rejected is not None else
                          "uncertain" if phase == "sending" else
                          "complete" if code in (0, 4) else "pending")
                finish_grokbot(client, config, profile, status, path, workspace, mode, prompt,
                               output, code, started, diagnostics, bot, delivery=delivery, result=result)
                if state:
                    state["started"] = bool(state.get("started") or getattr(client, "saw_busy", False))
                    if not was_interrupted:
                        state["unread"] = []
                    # In a run, exit 2 and an interrupt before sending both mean
                    # nothing went out, so no message is left to collect.
                    if code in (0, 2, 4) or phase == "before":
                        state["open"] = False
                    save_grokbot_state(state_path, state)
            elif diagnostics:
                print(diagnostics.rstrip(), file=sys.stderr)
        except (Exception, KeyboardInterrupt) as exc:
            was_interrupted = was_interrupted or isinstance(exc, KeyboardInterrupt)
            code, delivery = grokbot_outcome(phase, was_interrupted, rejected)
            print(client.scrub(exc) if client else str(exc), file=sys.stderr)
        print(delivery, file=sys.stderr, end="")
        return code
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


def finish_grokbot(client, config, profile, status, path, workspace, mode, prompt,
                   output, code, started, diagnostics, bot, printed="", delivery="", result=""):
    if code == 4:
        diagnostics += "Grok Bot returned an empty reply.\n"
    output, prompt, diagnostics = map(client.scrub, (output, prompt, diagnostics))
    record_exchange(path, name=profile["_role"], profile=profile, status=status,
                    workspace=workspace, mode=mode, command=["grokbot", bot], prompt=prompt,
                    output=output, returncode=code, elapsed=time.monotonic() - started,
                    diagnostics=diagnostics + delivery, config=config, delivery=result)
    if output:
        remaining = output[len(client.scrub(printed)):].lstrip("\n") if printed else output
        if remaining:
            print(remaining)
    if diagnostics:
        print(diagnostics.rstrip(), file=sys.stderr)
    print(f"second-wind: exchange {path}", file=sys.stderr)
    return code


def check_grokbot(args):
    started = time.monotonic()
    client, state = None, None
    diagnostics, status = "", {"email": "unknown", "authMethod": "grokbot"}
    phase = "waiting"
    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    locks = contextlib.ExitStack()
    try:
        try:
            config = load_config()
            name = args.account
            if not name:
                names = [name for name, value in config["accounts"].items() if value.get("kind") == "grokbot"]
                if len(names) != 1:
                    raise WindError("specify a Grok Bot account; choose one of: " + ", ".join(names))
                name = names[0]
            profile = account(config, name)
            if profile.get("kind") != "grokbot":
                raise WindError("account is not a Grok Bot destination")
            bot = grokbot_name(profile, args.bot)
            state_path = grokbot_state(profile, bot)
            if not math.isfinite(args.wait) or args.wait <= 0:
                raise WindError("wait must be a positive number of seconds")
            locks.enter_context(conversation_lock(state_path.name, "Grok Bot"))
            if not state_path.exists():
                raise WindError("no saved cursor for this bot; use read for recent conversation")
            state = load_grokbot_state(state_path)
            client = GrokBot(profile)
            status = client.identity(started + args.wait)
            unread = list(state.get("unread", []))
            def checkpoint(cursor, texts):
                state.update(cursor=cursor, unread=unread + [client.scrub(text) for text in texts],
                             started=bool(state.get("started") or client.saw_busy or texts))
                save_grokbot_state(state_path, state)
            _, _, settled = client.collect(state["session"], state["cursor"], started + args.wait, checkpoint=checkpoint)
            state["started"] = bool(state.get("started") or client.saw_busy or state.get("unread"))
            # An idle snapshot can arrive before a newly sent turn starts.
            # Never clear an uncertain send just because the bot still says idle.
            if settled and state.get("open") and not state["started"]:
                phase = "unconfirmed"
            else:
                phase = "settled" if settled else "waiting"
        except KeyboardInterrupt:
            phase, diagnostics = ("interrupted" if state is not None else "interrupted-usage"), "Interrupted.\n"
        except Exception as exc:
            phase, diagnostics = ("error" if state is not None else "usage"), (client.scrub(exc) if client else str(exc)) + "\n"
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        # A failed identity check must neither reveal nor consume a reply
        # checkpointed by the previously verified account.
        texts = "\n\n".join(state["unread"]) if state and phase not in ("error", "interrupted") else ""
        previous = ("the earlier message was delivered" if state and state.get("confirmed")
                    else "delivery still unconfirmed")
        outcomes = {
            "usage": (2, ""),
            "unconfirmed": (124, "no reply or active turn observed yet. Check again later. Never resend.\n"),
            "settled": (0, "" if texts else "no new replies; the bot is idle\n"),
            "waiting": (124, "more may follow; check again; never resend\n" if texts else
                        "still working, nothing new yet; check again later; never resend\n"),
            "error": (124, previous + "; check again; never resend\n"),
            "interrupted": (130, previous + "; check again; never resend\n"),
            "interrupted-usage": (130, ""),
        }
        code, delivery = outcomes[phase]
        try:
            if texts or phase == "error":
                if client is None:
                    class KeyFreeScrub:
                        def scrub(self, value):
                            return str(value)
                    client = KeyFreeScrub()
                workspace = Path(state["workspace"]) if state else Path.cwd()
                path = exchange_path(config, profile["_role"], workspace)
                finish_grokbot(client, config, profile, status, path, workspace,
                               state.get("mode", "review") if state else "review",
                               "Collect replies after the saved cursor; no message sent.",
                               texts, code, started, diagnostics, bot, delivery=delivery,
                               result="complete" if phase == "settled" else
                               "pending" if state and state.get("confirmed") else "uncertain")
            elif diagnostics:
                print(diagnostics.rstrip(), file=sys.stderr)
            if client and state and phase not in ("error", "interrupted"):
                state["unread"] = []
                if phase == "settled":
                    state["open"] = False
                save_grokbot_state(state_path, state)
        except (Exception, KeyboardInterrupt) as exc:
            phase = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
            code, delivery = outcomes[phase]
            print(client.scrub(exc), file=sys.stderr)
        print(delivery, end="", file=sys.stderr if code else sys.stdout)
        return code
    finally:
        locks.close()
        signal.signal(signal.SIGTERM, previous_term)
        signal.signal(signal.SIGINT, previous_int)


def command_grokbot(args):
    args.account = assistant_account(args)
    if args.desktop:
        if args.action != "doctor":
            raise WindError("--desktop is only for grokbot doctor")
        if not args.account and args.bot:
            # A visible chat name is enough for a local check. No API key
            # or legacy account is needed to inspect a manual handoff.
            return _sibling("grokbot_window").doctor(args.bot)
    if args.action == "draft":
        return grokbot_draft(args)
    if args.action == "setup":
        if not (args.key_env or args.key_file) or not args.bots:
            raise WindError("setup requires --key-env or --key-file, and --bots")
        name = args.account or "grokbot"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            raise WindError("invalid account name")
        bots = [bot.strip() for bot in args.bots.split(",") if bot.strip()]
        profile = {"kind": "grokbot", "label": args.label or "Grok Bot", "bots": bots,
                   "default_bot": args.default or (bots[0] if bots else "")}
        profile["api_key_env" if args.key_env else "api_key_file"] = args.key_env or args.key_file
        previous = config_path().read_bytes() if config_path().exists() else None
        data = json.loads(previous) if previous is not None else {"version": 4, "accounts": {}}
        normalise_config(data)
        if name in data.get("aliases", {}) or (name in data and name != "accounts"):
            raise WindError("account name conflicts with an existing role or alias")
        existing = data.setdefault("accounts", {}).get(name)
        if existing and existing.get("kind") != "grokbot":
            raise WindError("account name belongs to another client kind")
        if existing:
            # Keep a prior verification pin even when changing the key source.
            if existing.get("expected_email"):
                profile["expected_email"] = existing["expected_email"]
            if not args.label:
                profile["label"] = existing.get("label") or profile["label"]
            for old_bot in existing.get("bots", []):
                path = grokbot_state({"_role": name}, old_bot)
                if old_bot not in bots and path.exists():
                    state = load_grokbot_state(path)
                    if state["open"] or state["unread"]:
                        raise WindError("collect pending replies before removing or renaming a bot")
        data["accounts"][name] = profile
        checked = account(normalise_config(data), name)
        profile["default_bot"] = grokbot_name(checked, profile["default_bot"])
        profile["expected_email"] = GrokBot(checked).identity()["email"]
        save_setup(data, previous)
        print(f"Grok Bot account configured: {name}. Identity verified. Chat access untested.")
        return 0
    if args.action == "check":
        return check_grokbot(args)
    config = load_config()
    name = args.account
    if not name:
        names = [name for name, value in config["accounts"].items() if value.get("kind") == "grokbot"]
        if len(names) != 1:
            raise WindError("specify a Grok Bot account; choose one of: " + ", ".join(names))
        name = names[0]
    profile = account(config, name)
    if profile.get("kind") != "grokbot":
        raise WindError("account is not a Grok Bot destination")
    if args.action == "bots":
        print("\n".join(profile["bots"]))
        return 0
    bot = grokbot_name(profile, args.bot)
    if args.action == "doctor":
        if args.desktop:
            return _sibling("grokbot_window").doctor(bot)
        status = grokbot_readiness(profile, bot)
        print(status["subscriptionType"] + ". No message sent.")
        return 0
    if args.action == "drop":
        path = grokbot_state(profile, bot)
        with conversation_lock(path.name, "Grok Bot"):
            if path.exists():
                data = load_grokbot_state(path)
                if data.get("unread"):
                    raise WindError("collect unread replies with check before closing the local job")
                data["open"] = False
                save_grokbot_state(path, data)
        print("Closed the local job only. No message or interrupt was sent. Check the app before a new task.")
        return 0
    client = GrokBot(profile)
    status = client.identity()
    session, warning = client.session(bot)
    if warning:
        print(warning, file=sys.stderr)
    if args.action == "interrupt":
        client.request(client.route(session, "interrupt"), {"reason": "User requested interrupt through Second Wind"})
        print("Grok Bot interrupt requested")
        return 0
    if args.last <= 0:
        raise WindError("last must be positive")
    cursor = str(max(-1, int(session["latestUpdatedSeq"]) - args.last * 4))
    page = client.page(session, cursor)
    messages = [entry for entry in page.get("entries", []) if entry.get("kind") in ("message", "send-message")]
    for entry in messages[-args.last:]:
        role = "bot" if entry["kind"] == "send-message" else "user"
        print(client.scrub(f"{role}: {entry.get('text', '')}"))
    return 0


def _sibling(name: str):
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return __import__(name)


def command_models(args):
    """List, verify or explicitly change one account's model using its own client."""
    import models
    config = load_config()
    raw = swlib.load_config()
    selected = account(config, args.account)["_role"] if args.account else None
    rows = [row for row in models.accounts(raw) if not selected or row[0] == selected]
    names = [row[0] for row in rows]
    if not names:
        raise WindError("No model catalogue for this selection. Muse and Grok Bot manage their own models.")
    if args.probe_claude and not args.refresh:
        raise WindError("--probe-claude requires --refresh and spends Claude allowance")
    if (args.set is not None or args.reset) and not selected:
        raise WindError("Select an account before using --set MODEL or --reset")
    if args.reset and args.refresh:
        raise WindError("--reset is a local change. Run --refresh separately.")
    if args.effort and not args.set:
        raise WindError("Use --effort with --set MODEL")
    updates, menu, menu_error = {}, None, None
    if args.refresh and selected and rows[0][1] == "claude" and not args.probe_claude:
        if args.set is not None:
            raise WindError("Native labels cannot verify an exact model ID. Use --set separately.")
        try:
            menu = models.read_claude_menu(rows[0][2], raw)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            menu_error = swlib.scrub(str(exc))[:300] or "Claude’s model menu was not readable."
    elif args.refresh:
        updates = models.refresh(raw, only=names, force=True, live_codex=True,
                                 probe_claude=args.probe_claude, require_lock=True)
    failures = {name: row["error"] for name, row in updates.items() if row.get("error")}
    if menu_error:
        failures[selected] = menu_error
    if args.set is not None or args.reset:
        if failures:
            raise WindError("Model refresh failed. The account was left unchanged.")
        if args.refresh and selected not in updates:
            raise WindError("Refresh skipped. Use --set alone or explicitly allow a Claude probe.")
        try:
            message = models.set_model(config_path(), selected, args.set, args.effort)
        except SystemExit as exc:
            raise WindError(str(exc)) from None
        if not args.json:
            print(message)
        raw = swlib.load_config()
    result = []
    for row in models.summary_rows(raw):
        name = row["name"]
        if name not in names:
            continue
        data = models.load(name)
        row["models"] = data.get("models") or []
        row["source"] = data.get("source") or row["kind"]
        row["fetched_at"] = data.get("fetched_at")
        row["refreshed"] = name in updates and name not in failures
        if menu:
            row["menu"] = menu
            row["note"] = ("Partial menu. " if menu.get("partial") else "") + (
                "These are display labels. Any cached IDs below come from earlier probes.")
        elif menu_error:
            row["note"] = menu_error
        elif args.refresh and row["kind"] == "claude" and name not in updates:
            row["note"] = (f"Run second-wind models {name} --refresh to read /model. "
                           "Adding --probe-claude sends test prompts and uses allowance.")
        if args.json:
            result.append(row)
            continue
        print(f"{name}  {row['model']}" + (f" · {row['effort']}" if row["effort"] else "") +
              f"  ({row['where']})")
        if menu:
            if menu["default"]:
                print("  Menu default  " + menu["default"])
            if menu["listed"]:
                print("  Listed  " + ", ".join(menu["listed"]))
            if menu["requires_update"]:
                print("  Update Claude Code first  " + ", ".join(menu["requires_update"]))
        if selected:
            if row["historical"]:
                print("  Historical IDs only. Check availability before choosing one.")
            for model in row["models"]:
                mark = "*" if model["id"] == row["model"] else " "
                levels = model.get("efforts") or model.get("family_efforts") or []
                print(f"  {mark} {model['id']}" + ("   " + ", ".join(levels) if levels else ""))
        if row.get("note"):
            print("  " + row["note"])
        if row.get("error"):
            print("  Last refresh failed. " + row["error"])
        elif row["models"]:
            age = swlib.short_age(time.time() - row["fetched_at"]) if row["fetched_at"] else "unknown"
            print(f"  {row['count']} models · age {age}")
        elif not row.get("note"):
            print(f"  No list yet. Run second-wind models {name} --refresh.")
    if args.json:
        print(json.dumps({"accounts": result, "errors": failures}, indent=2))
    return 1 if failures else 0


def command_health(args: argparse.Namespace) -> int:
    flags = [flag for flag, on in (("--json", args.json), ("--tidy", args.tidy), ("--quick", args.quick),
                                   ("--models", args.models)) if on]
    return _sibling("health").main(flags)


def command_update(args: argparse.Namespace) -> int:
    flags = [flag for flag, on in (("--check", args.check), ("--yes", args.yes)) if on]
    return _sibling("update").main(flags)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="second-wind", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Choose an account for a review or a task. With no command, show the offline overview.",
        epilog="""Start with one signed-in client
  second-wind init codex
  second-wind status codex
  second-wind run codex --review --dry-run

Use 'second-wind COMMAND --help' for options. A dry run sends nothing.""")
    try:
        release = (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()
    except OSError:
        release = "unknown"
    root.add_argument("--version", action="version", version="second-wind " + release)
    commands = root.add_subparsers(dest="command", required=True, title="commands", metavar="COMMAND")
    if __name__ == "__main__":
        sys.modules.setdefault("second_wind", sys.modules[__name__])
    from onboarding import add_commands
    add_commands(commands, release)
    status = commands.add_parser("status", help="verify configured subscription identities without a model request")
    status.add_argument("account", nargs="?")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=command_status)

    models = commands.add_parser("models", help="show account models and effort levels, or set an explicit pin")
    models.add_argument("account", nargs="?", help="show every model for this account")
    models.add_argument("--refresh", action="store_true",
                        help="query client lists, or read /model for one selected Claude profile")
    models.add_argument("--probe-claude", action="store_true", help="also send short prompts using Claude allowance")
    selection = models.add_mutually_exclusive_group()
    selection.add_argument("--set", metavar="MODEL", help="save a model in Second Wind for one account")
    selection.add_argument("--reset", action="store_true", help="remove this account's Second Wind model and effort pins")
    models.add_argument("--effort", help="save this thinking level with --set")
    models.add_argument("--json", action="store_true")
    models.set_defaults(handler=command_models)

    migrate = commands.add_parser("migrate-codex-wind", help="merge legacy accounts and copy exchanges into the shared history")
    migrate.add_argument("--config", default="~/.codex-wind/config.json")
    migrate.set_defaults(handler=command_migrate)

    run = commands.add_parser("run", help="delegate one task")
    run.add_argument("account")
    run.add_argument("--legacy-default", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--prompt-file", help="read a file or - for standard input")
    run.add_argument("--workspace", default=".", help="defaults to the current directory")
    run.add_argument("--dry-run", action="store_true", help="preview locally without sending a prompt")
    access = run.add_mutually_exclusive_group()
    access.add_argument("--review", action="store_true")
    access.add_argument("--work", action="store_true")
    run.add_argument("--bot")
    chat = run.add_mutually_exclusive_group()
    chat.add_argument("--main-chat", action="store_true", help="Muse: use the main conversation for this task")
    chat.add_argument("--side-chat", action="store_true", help="Muse: use a new side chat for this task")
    run.add_argument("--detach", action="store_true",
                     help="Muse: return when the prompt appears. Collect the reply with muse check.")
    run.add_argument("--model")
    run.add_argument("--effort", help="a thinking level supported by this account and model")
    run.add_argument("--timeout", type=int)
    run.add_argument("--ignore-usage", action="store_true",
                     help="send even when the last usage reading says this account is spent")
    run.add_argument("--resume", help="continue a native Claude or Codex session UUID")
    run.add_argument("--session-result", help="write native session metadata to a private JSON file")
    run.set_defaults(handler=command_run)
    history = commands.add_parser("history", help="summarise local calls, replies and median duration")
    history.add_argument("days", nargs="?", type=int, default=7, help="look back this many days (default 7)")
    history.add_argument("--account", help="filter by the account name recorded in the ledger")
    history.add_argument("--json", action="store_true")
    history.set_defaults(handler=lambda args: _sibling("report").history(args))
    health = commands.add_parser("health", help="what needs you, and the fix for each")
    health.add_argument("--json", action="store_true")
    health.add_argument("--tidy", action="store_true")
    health.add_argument("--quick", action="store_true")
    health.add_argument("--models", action="store_true", help="include account model details")
    health.set_defaults(handler=command_health)
    update = commands.add_parser("update", help="check for a newer Second Wind and install it")
    update.add_argument("--check", action="store_true", help="only say whether one exists")
    update.add_argument("--yes", action="store_true", help="install without asking")
    update.set_defaults(handler=command_update)
    grokbot = commands.add_parser("grokbot", help="talk to a configured persistent bot")
    grokbot.add_argument("account", nargs="?")
    grokbot.add_argument("action", choices=("doctor", "draft", "bots", "read", "check", "drop", "interrupt", "setup"))
    grokbot.add_argument("--prompt-file", help="draft only, up to 1,000 characters including review instructions")
    grokbot.add_argument("--bot-id", help="draft only, the ID at the end of the app's Share link")
    grokbot.add_argument("--primary", action="store_true", help="draft only, select the app's primary bot")
    grokbot.add_argument("--open", action="store_true", help="open the draft on macOS without sending")
    grokbot.add_argument("--desktop", action="store_true",
                         help="doctor only, check the visible Mac chat without reading messages or using the API")
    grokbot.add_argument("--bot")
    grokbot.add_argument("--last", type=int, default=10)
    grokbot.add_argument("--wait", type=float, default=30)
    grokbot.add_argument("--account", action="append", dest="account_options", metavar="NAME")
    keys = grokbot.add_mutually_exclusive_group()
    keys.add_argument("--key-env")
    keys.add_argument("--key-file")
    grokbot.add_argument("--bots")
    grokbot.add_argument("--default")
    grokbot.add_argument("--label")
    grokbot.set_defaults(handler=command_grokbot)
    from bot_bridge import add_parser
    add_parser(commands)
    from muse import add_parser as add_muse
    add_muse(commands)
    return root


def main() -> int:
    os.umask(0o077)
    args = None
    try:
        args = parser().parse_args(sys.argv[1:] or ["start"])
        return args.handler(args)
    except (WindError, OSError, subprocess.SubprocessError, ValueError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "accounts": [], "error": swlib.scrub(str(exc))}))
            return 2
        print(f"second-wind: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
