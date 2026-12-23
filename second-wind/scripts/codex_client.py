"""Read-only queries to the official Codex CLI over private stdio.

No thread, prompt, socket, token refresh request, approval or tool execution.
Only accept a reply to the request we sent. Never log raw server events.
"""
from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import subprocess
import time


class Unavailable(RuntimeError):
    """The client did not provide a usable response within the budget."""


class SignedOut(RuntimeError):
    """The client positively reported no ChatGPT sign-in."""


class _Connection:
    def __init__(self, process, deadline):
        self.process = process
        self.deadline = deadline
        self.buffer = b""
        self.serial = 0

    def _send(self, message):
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def _receive(self):
        while time.monotonic() < self.deadline:
            if b"\n" not in self.buffer:
                left = max(0, self.deadline - time.monotonic())
                if not select.select([self.process.stdout], [], [], left)[0]:
                    break
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise Unavailable("Codex closed its status stream")
                self.buffer += chunk
                if len(self.buffer) > 4194304:
                    raise Unavailable("Codex status response too large")
                continue
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                item = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(item, dict) and "method" not in item and item.get("id") == self.serial:
                if "error" in item or not isinstance(item.get("result"), dict):
                    raise Unavailable("Codex could not answer this status query")
                return item["result"]
        raise Unavailable("Codex status query timed out")

    def _request(self, method, params):
        self.serial += 1
        self._send({"method": method, "id": self.serial, "params": params})
        return self._receive()

    def initialise(self):
        result = self._request("initialize", {"clientInfo": {"name": "second_wind", "title": "Second Wind",
                                                             "version": "2.0.1"}, "capabilities": {}})
        self._send({"method": "initialized", "params": {}})
        self.user_agent = str(result.get("userAgent") or "")

    def account(self):
        data = self._request("account/read", {"refreshToken": False})
        if "account" not in data:
            raise Unavailable("Codex returned no account information")
        account = data["account"]
        if account is None:
            raise SignedOut("Codex is not signed in")
        if not isinstance(account, dict) or not account.get("type"):
            raise Unavailable("Codex returned an unknown account format")
        if account["type"] != "chatgpt":
            raise SignedOut("Codex must report a ChatGPT sign-in, not API-key or cloud authentication")
        return {key: account.get(key) for key in ("email", "planType")}

    def limits(self):
        return self._request("account/rateLimits/read", {})

    def models(self):
        rows, cursor = [], None
        for _ in range(10):
            page = self._request("model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
            if not isinstance(page.get("data"), list):
                raise Unavailable("Codex returned an unknown model list format")
            rows.extend(page["data"])
            cursor = page.get("nextCursor")
            if not cursor:
                return rows
        raise Unavailable("Codex model list did not finish")


@contextlib.contextmanager
def connect(binary, env, cwd, timeout=12):
    deadline = time.monotonic() + timeout
    command = [binary, "app-server", "--listen", "stdio://"]
    try:
        process = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise Unavailable("Codex app server could not start") from exc
    try:
        session = _Connection(process, deadline)
        session.initialise()
        yield session
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unavailable("Codex status connection failed") from exc
    finally:
        with contextlib.suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, sig)
                try:
                    process.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    continue
        process.stdout.close()


# Keep stable labels for existing plan pins when switching readers.
_PLANS = {
    "free": "Free", "go": "Go", "plus": "Plus", "pro": "Pro",
    "prolite": "Pro Lite", "pro_lite": "Pro Lite", "pro_max": "Pro (Max)",
    "promax": "Pro (Max)", "team": "Team", "business": "Business",
    "self_serve_business": "Business", "self_serve_business_prolite": "Business Premium",
    "enterprise": "Enterprise", "edu": "Edu",
}


def plan(value):
    # An unknown enum is not evidence of a plan change.
    return _PLANS.get(str(value or "").lower())


def plan_label(value):
    """Normalise known panel labels without guessing a future plan."""
    wanted = " ".join(str(value or "").split()).casefold()
    return next((label for label in _PLANS.values() if label.casefold() == wanted), None)


def plan_conflict(profile, observed):
    """The CLI can change workspace without changing the signed-in email.
    An explicit named pin requires proof. Older role labels are compared
    when both the saved and live label are known."""
    required = profile.get("expected_plan")
    expected = plan_label(required or profile.get("plan"))
    actual = plan_label(observed)
    if required and (not actual or not expected):
        return "Codex could not verify the pinned plan. Check the profile in Codex."
    if expected and actual and expected != actual:
        return ("Codex workspace identity mismatch: expected %s, observed %s. "
                "Check the selected workspace and refresh usage before sending." % (expected, actual))
    return None


def _percent(value):
    return value if type(value) in (float, int) and 0 <= value <= 100 else None


def _reset(value):
    if type(value) is int and value > 0:
        try:
            return time.strftime("%H:%M on %d %b", time.localtime(value)), value
        except (OverflowError, ValueError, OSError):
            pass
    return None, None


def _windows(pool):
    # Free accounts can have only a month. Some teams get only a week.
    # The primary/secondary slot alone cannot identify a window.
    for key in ("primary", "secondary"):
        row = pool.get(key)
        if not isinstance(row, dict):
            continue
        duration = row.get("windowDurationMins")
        if type(duration) is not int:
            continue
        window = {300: "five_hour", 10080: "seven_day", 43200: "monthly"}.get(duration)
        pct = _percent(row.get("usedPercent"))
        if window and pct is not None:
            yield window, pct, *_reset(row.get("resetsAt"))


def usage(account, response, user_agent=""):
    import re
    pools = response.get("rateLimitsByLimitId")
    pools = pools if isinstance(pools, dict) else {}
    own = pools.get("codex") or response.get("rateLimits")
    if not isinstance(own, dict) or own.get("limitId") not in (None, "codex"):
        raise Unavailable("Codex returned no plan-level usage")
    version = re.search(r"\d+\.\d+\.\d+", user_agent)
    extra = {"source": "app-server"}
    result = {"account": account.get("email"), "plan": plan(account.get("planType") or own.get("planType")),
              "client_version": version.group() if version else "", "extra": extra,
              "five_hour_pct": None, "seven_day_pct": None,
              "five_hour_resets": None, "seven_day_resets": None}
    for window, pct, reset, epoch in _windows(own):
        target = extra if window == "monthly" else result
        target[window + "_pct"] = pct
        target[window + "_resets"] = reset
        target[window + "_resets_at"] = epoch
    if all(result[key] is None for key in ("five_hour_pct", "seven_day_pct")) and "monthly_pct" not in extra:
        raise Unavailable("Codex returned no recognised plan windows")
    for key, pool in pools.items():
        if key == "codex" or not isinstance(pool, dict):
            continue
        label = pool.get("limitName") or key
        if not isinstance(label, str):
            continue
        for window, pct, reset, _ in _windows(pool):
            field = {"five_hour": "model_five_hours", "seven_day": "model_weeks"}.get(window)
            if field:
                extra.setdefault(field, {})[label] = {"pct": pct, "resets": reset}
    individual = own.get("individualLimit")
    if isinstance(individual, dict):
        left = _percent(individual.get("remainingPercent"))
        if left is not None:
            extra["individual_pct"] = 100 - left
            extra["individual_resets"], extra["individual_resets_at"] = _reset(individual.get("resetsAt"))
    if type(response.get("ordinaryUsageAllowed")) is bool:
        extra["ordinary_usage_allowed"] = response["ordinaryUsageAllowed"]
    if type(own.get("spendControlReached")) is bool:
        extra["spend_control_reached"] = own["spendControlReached"]
    return result
