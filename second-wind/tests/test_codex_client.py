"""No client, subscription or credentials are needed to run this suite."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import codex_client as cc
import models
import second_wind as sw
import swlib

spec = importlib.util.spec_from_file_location("codex_status_under_test", SCRIPTS / "codex-status.py")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)

FAKE = r'''
import os, sys, json, time
from pathlib import Path
if sys.argv[1:] == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
    sys.exit(0)
if sys.argv[1:] != ["app-server", "--listen", "stdio://"]:
    Path(os.environ["SW_HOME"], "unexpected").write_text(str(sys.argv))
    sys.exit(1)
assert not any(key in os.environ for key in ("TEST_BOT_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"))
for line in sys.stdin:
    query = json.loads(line)
    method = query["method"]
    with open(Path(os.environ["SW_HOME"], "requests"), "a") as f:
        print(method, file=f)
    if method == "initialized":
        continue
    if os.environ.get("FAKE") == "slow":
        time.sleep(9)
    if method == "initialize":
        reply = {"userAgent": "codex/0.177.4 demo"}
    elif method == "account/read":
        assert query["params"] == {"refreshToken": False}
        mode = os.environ.get("FAKE")
        account = {"type": "chatgpt", "email": "demo@example.com", "planType": "plus", "other": "PRIVATE"}
        if mode == "signed-out":
            account = None
        if mode == "api":
            account["type"] = "apiKey"
        if mode == "no-email":
            account.pop("email")
        reply = {"account": account}
    elif method == "account/rateLimits/read":
        mode = os.environ.get("FAKE")
        reply = {"rateLimits": {"primary": {"usedPercent": 100 if mode == "spent" else 22,
                                            "windowDurationMins": 300,
                                            "resetsAt": int(time.time()) + 1800 if mode == "spent" else 1893499200}},
                 "accountId": "PRIVATE"}
        if mode == "no-limits":
            reply = {}
    elif method == "model/list":
        assert query["params"]["includeHidden"] is False
        new = query["params"]["cursor"] == "page-two"
        reply = {"data": [{"id": "new" if new else "other", "isDefault": new,
                           "supportedReasoningEfforts": [{"reasoningEffort": "persistent"}]}],
                 "nextCursor": None if new else "page-two"}
    else:
        sys.exit(17)
    print("client banner")
    print(json.dumps({"method": "event", "params": {"secret": "PRIVATE"}}))
    print(json.dumps({"id": 50, "result": {"wrong": True}}))
    print(json.dumps({"id": query["id"], "result": reply}), flush=True)
'''


class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.binary = self.folder / "codex"
        self.binary.write_text("#!" + sys.executable + "\n" + FAKE)
        self.binary.chmod(0o700)
        self.profile = {"label": "Demo", "kind": "codex", "config_dir": str(self.folder),
                        "expected_email": "demo@example.com"}
        self.config = {"version": 4, "codex": dict(self.profile, enabled=True),
                       "accounts": {"bots": {"kind": "grokbot", "api_key_env": "TEST_BOT_KEY"}}}
        (self.folder / "config.json").write_text(json.dumps(self.config))
        env = mock.patch.dict(os.environ, {"SW_HOME": str(self.folder), "TEST_BOT_KEY": "secret",
                              "PATH": str(self.folder) + os.pathsep + os.environ.get("PATH", ""),
                              "OPENAI_API_KEY": "secret", "CODEX_API_KEY": "secret", "SW_NO_REFRESH": "1"})
        env.start()
        self.addCleanup(env.stop)

    def cli(self, *argv):
        return subprocess.run([sys.executable, str(SCRIPTS / "second_wind.py"), *argv],
                              capture_output=True, text=True, timeout=12)

    def test_model_list_honours_client_default_and_separate_efforts(self):
        result = self.cli("models", "codex", "--refresh", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)["accounts"][0]
        self.assertEqual(row["model"], "new")
        self.assertEqual(row["source"], "app-server")
        self.assertEqual(row["levels"], ["persistent"])
        self.assertEqual([m["id"] for m in row["models"]], ["new", "other"])
        self.assertNotIn("PRIVATE", result.stdout)
        requests = (self.folder / "requests").read_text()
        result = self.cli("run", "codex", "--review", "--dry-run", "--effort", "persistent")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("effort persistent", result.stdout)
        result = self.cli("run", "codex", "--review", "--effort", "max", "--prompt-file", "-")
        self.assertEqual(result.returncode, 2)
        self.assertIn("does not take", result.stderr)
        self.assertEqual((self.folder / "requests").read_text(), requests)
        self.assertFalse((self.folder / "unexpected").exists())
        self.assertFalse((self.folder / "log").exists())

    def test_model_pin_never_reaches_the_wrong_account(self):
        self.config["codex"]["account"] = "someone@example.com"
        self.config["codex"]["expected_email"] = "someone@example.com"
        (self.folder / "config.json").write_text(json.dumps(self.config))
        result = self.cli("models", "codex", "--refresh", "--set", "new")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("model/list", (self.folder / "requests").read_text())
        self.assertNotIn("model", json.loads((self.folder / "config.json").read_text())["codex"])

    def test_only_queries_and_an_initialisation_notification(self):
        with cc.connect(self.binary, sw.clean_env(self.profile), self.folder) as session:
            self.assertEqual(session.account(), {"email": "demo@example.com", "planType": "plus"})
            self.assertEqual(len(session.models()), 2)
        self.assertEqual((self.folder / "requests").read_text().splitlines(),
                         ["initialize", "initialized", "account/read", "model/list", "model/list"])

    def test_silent_client_cannot_hold_the_refresh(self):
        start = time.monotonic()
        with self.assertRaises(cc.Unavailable):
            with cc.connect(self.binary, dict(swlib.client_env(), FAKE="slow"), self.folder, 0.2):
                self.fail("unexpected reply")
        self.assertLess(time.monotonic() - start, 4)

    def test_status_proves_identity_and_excludes_raw_metadata(self):
        child = subprocess.run([sys.executable, str(SCRIPTS / "second_wind.py"), "status", "codex", "--json"],
                               capture_output=True, text=True, timeout=15)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertNotIn("PRIVATE", child.stdout)
        self.assertEqual(json.loads(child.stdout)["accounts"][0]["state"], "READY")

    def test_live_limit_uses_the_same_client_and_stops_before_a_worker(self):
        prompt = self.folder / "prompt"
        prompt.write_text("not shared")
        with mock.patch.dict(os.environ, FAKE="spent"):
            result = self.cli("status", "codex", "--json")
            self.assertEqual(result.returncode, 3, result.stderr)
            row = json.loads(result.stdout)["accounts"][0]
            self.assertEqual(row["state"], "LIMIT")
            self.assertTrue(row["identity_verified"])
            self.assertIn("resets", row["error"])
            result = self.cli("run", "codex", "--work", "--prompt-file", str(prompt))
            self.assertEqual(result.returncode, 75, result.stderr)
            self.assertIn("Nothing sent", result.stderr)
        self.assertEqual((self.folder / "requests").read_text().splitlines(),
                         ["initialize", "initialized", "account/read", "account/rateLimits/read"] * 2)
        self.assertFalse((self.folder / "unexpected").exists())
        self.assertFalse((self.folder / "log").exists())

    def test_no_limits_does_not_lose_the_verified_identity(self):
        with mock.patch.dict(os.environ, FAKE="no-limits"):
            result = self.cli("status", "codex", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["accounts"][0]["state"], "READY")
        self.assertEqual((self.folder / "requests").read_text().splitlines(),
                         ["initialize", "initialized", "account/read", "account/rateLimits/read"])

    def test_modern_check_starts_one_client_and_never_repeats_login_status(self):
        with mock.patch.object(sw.subprocess, "run", side_effect=AssertionError("second client")):
            result = sw.auth_status(self.profile, inspect=False)
        self.assertTrue(result["identity_verified"])
        self.assertEqual((self.folder / "requests").read_text().splitlines(),
                         ["initialize", "initialized", "account/read"])

    def test_mismatch_and_unreported_email_fail_the_pin(self):
        with self.assertRaisesRegex(sw.WindError, "identity mismatch"):
            sw.auth_status(dict(self.profile, expected_email="different@example.com"))
        with mock.patch.dict(os.environ, FAKE="no-email"), self.assertRaisesRegex(sw.WindError, "mismatch"):
            sw.auth_status(self.profile)

    def test_workspace_switch_under_the_same_email_blocks_status_run_and_models(self):
        self.config["codex"]["plan"] = "Business Premium"
        (self.folder / "config.json").write_text(json.dumps(self.config))
        prompt = self.folder / "prompt"
        prompt.write_text("not shared")
        result = self.cli("status", "codex")
        self.assertEqual(result.returncode, 3)
        self.assertIn("expected Business Premium, observed Plus", result.stdout)
        result = self.cli("run", "codex", "--work", "--prompt-file", str(prompt))
        self.assertEqual(result.returncode, 2)
        self.assertIn("workspace identity mismatch", result.stderr)
        result = self.cli("models", "codex", "--refresh")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("model/list", (self.folder / "requests").read_text())
        self.assertFalse((self.folder / "unexpected").exists())
        self.assertFalse((self.folder / "log").exists())

    def test_explicit_plan_needs_evidence_and_legacy_labels_are_tolerant(self):
        self.assertIsNone(cc.plan_conflict({"plan": "unknown"}, "Free"))
        self.assertIsNone(cc.plan_conflict({"plan": "Plus"}, None))
        self.assertIsNone(cc.plan_conflict({"expected_plan": "pLus"}, "Plus"))
        self.assertIn("verify", cc.plan_conflict({"expected_plan": "Plus"}, "future"))
        with mock.patch.object(cc, "connect", side_effect=cc.Unavailable):
            with self.assertRaisesRegex(sw.WindError, "pinned plan"):
                sw.auth_status(dict(self.profile, expected_plan="Plus"))

    def test_unsigned_modern_run_never_opens_a_worker_or_uses_a_second_sign_in(self):
        prompt = self.folder / "prompt"
        prompt.write_text("private")
        for mode in ("signed-out", "api", "no-email"):
            with mock.patch.dict(os.environ, FAKE=mode):
                result = self.cli("run", "codex", "--work", "--prompt-file", str(prompt))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("private", result.stderr)
            self.assertFalse((self.folder / "unexpected").exists())
            self.assertFalse(list((self.folder / "log").glob("*.md")))
        self.assertEqual((self.folder / "requests").read_text().splitlines(),
                         ["initialize", "initialized", "account/read"] * 3)

    def test_legacy_login_is_marked_unverified(self):
        with mock.patch.object(cc, "connect", side_effect=cc.Unavailable):
            self.assertFalse(sw.auth_status(self.profile)["identity_verified"])
            with self.assertRaisesRegex(sw.WindError, "did not report"):
                sw.auth_status(dict(self.profile, require_identity=True))

    def test_signed_out_and_api_key_never_fall_back_to_a_panel(self):
        for mode in ("signed-out", "api"):
            with mock.patch.dict(os.environ, FAKE=mode), mock.patch.object(reader, "read_screen") as panel:
                with mock.patch.object(sys, "argv", ["reader", "--cwd", str(self.folder)]):
                    self.assertEqual(reader.main(), 2)
                panel.assert_not_called()
                with self.assertRaises(sw.WindError):
                    sw.auth_status(self.profile)

    def test_reader_writes_compatible_private_cache_without_prompt(self):
        with mock.patch.object(sys, "argv", ["reader", "--cwd", str(self.folder)]):
            self.assertEqual(reader.main(), 0)
        path = Path(swlib.usage_path("codex"))
        data = json.loads(path.read_text())
        self.assertEqual(data["plan"], "Plus")
        self.assertEqual(data["client_version"], "0.177.4")
        self.assertEqual(data["five_hour_pct"], 22)
        self.assertEqual(data["five_hour_resets_at"], 1893499200)
        self.assertNotIn("PRIVATE", path.read_text())
        self.assertFalse((self.folder / "unexpected").exists())

    def test_panel_is_available_for_old_clients(self):
        panel = "Account: demo@example.com (Plus)\n5h limit: 60% left"
        with mock.patch.object(sys, "argv", ["reader", "--cwd", str(self.folder)]), \
                mock.patch.object(cc, "connect", side_effect=cc.Unavailable), \
                mock.patch.object(reader, "read_screen", return_value=("panel", panel)):
            self.assertEqual(reader.main(), 0)
        self.assertEqual(swlib.load_usage("codex")["five_hour_pct"], 40)

    def test_custom_credentials_excluded_for_each_client(self):
        for env in (sw.clean_env(self.profile), reader.role_env(None)[0],
                    models.clean_env("codex", self.profile), swlib.client_env()):
            self.assertNotIn("TEST_BOT_KEY", env)
            self.assertNotIn("OPENAI_API_KEY", env)


class LimitsTests(unittest.TestCase):
    def test_pool_order_and_model_windows(self):
        result = cc.usage({"planType": "self_serve_business_prolite"}, {"rateLimitsByLimitId": {
            "codex": {"primary": {"windowDurationMins": 10080, "usedPercent": 18},
                      "individualLimit": {"remainingPercent": 60}},
            "special": {"primary": {"windowDurationMins": 10080, "usedPercent": 77}}}})
        self.assertEqual(result["plan"], "Business Premium")
        self.assertIsNone(result["five_hour_pct"])
        self.assertEqual(result["seven_day_pct"], 18)
        self.assertEqual(result["extra"]["model_weeks"]["special"]["pct"], 77)
        self.assertEqual(result["extra"]["individual_pct"], 40)

    def test_monthly_is_not_a_five_hour_limit(self):
        result = cc.usage({"planType": "free"}, {"rateLimits": {
            "primary": {"windowDurationMins": 43200, "usedPercent": 0}}})
        self.assertIsNone(result["five_hour_pct"])
        self.assertEqual(result["extra"]["monthly_pct"], 0)
        self.assertIsNone(cc.plan("unannounced"))

    def test_invalid_or_model_only_data_does_not_look_like_headroom(self):
        for row in ({"windowDurationMins": 4, "usedPercent": 0},
                    {"windowDurationMins": 300, "usedPercent": True},
                    {"windowDurationMins": 300, "usedPercent": 142}):
            with self.assertRaises(cc.Unavailable):
                cc.usage({}, {"rateLimits": {"primary": row}})
        with self.assertRaises(cc.Unavailable):
            cc.usage({}, {"rateLimits": {"limitId": "model-only",
                                         "primary": {"windowDurationMins": 300, "usedPercent": 10}}})


if __name__ == "__main__":
    unittest.main()
