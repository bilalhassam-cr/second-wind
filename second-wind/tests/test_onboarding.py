"""End-to-end first run, returning user and no-send boundaries."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).parent))
from test_codex_client import FAKE

CLAUDE = """
import sys,json,os
assert sys.argv[1:] == ["auth", "status", "--json"]
assert "GROK_BOT_API_KEY" not in os.environ
assert "CLAUDE_CONFIG_DIR" not in os.environ
print(json.dumps(dict(loggedIn=True,authMethod="claude.ai",email="work@example.com")))
"""


class Start(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.state = self.home / ".second-wind"
        self.config = self.state / "config.json"
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), SW_HOME=str(self.state),
                        SW_NO_REFRESH="1", PATH=str(self.bin) + os.pathsep + "/usr/bin:/bin",
                        CLAUDE_CONFIG_DIR="/inherited", GROK_BOT_API_KEY="dummy-bot-key")
        self.env.pop("CODEX_HOME", None)
        self.cli = [sys.executable, str(ROOT / "second-wind/scripts/second_wind.py")]
        for name, source in (("codex", FAKE.replace('os.environ["SW_HOME"]', 'os.environ["HOME"]')), ("claude", CLAUDE)):
            (self.home / ("." + name)).mkdir()
            path = self.bin / name
            path.write_text("#!" + sys.executable + "\n" + source)
            path.chmod(0o700)

    def run_cli(self, *args, code=0):
        done = subprocess.run(self.cli + list(args), text=True, capture_output=True, env=self.env,
                              cwd=self.home, timeout=12)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done.stdout

    def save(self, data):
        self.state.mkdir(exist_ok=True)
        self.config.write_text(json.dumps(data))

    def test_new_account_starts_offline_in_review(self):
        self.assertIn("init codex", self.run_cli())
        self.assertEqual(json.loads(self.run_cli("start", "--json"))["state"], "new")
        self.run_cli("init", "codex", "--dry-run")
        self.assertFalse(self.state.exists())
        self.run_cli("init", "codex")
        cfg = json.loads(self.config.read_text())
        self.assertEqual(cfg["defaults"]["mode"], "review")
        self.assertEqual(cfg["accounts"]["codex"]["expected_email"], "demo@example.com")
        self.assertFalse(cfg["accounts"]["codex"]["full_access"])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.assertFalse((self.home / "Library/LaunchAgents").exists())
        marker = self.home / "requests"
        calls = marker.read_text()
        self.assertIn("already configured", self.run_cli("init", "codex"))
        self.assertIn("review", self.run_cli("run", "codex", "--dry-run"))
        self.assertEqual(calls, marker.read_text())
        self.assertFalse((self.state / "log").exists())
        self.assertFalse(list(self.state.glob("config.backup-*")))

    def test_optional_codex_plan_pin_requires_live_evidence_and_does_not_change_other_preferences(self):
        self.run_cli("init", "codex", "--plan", "Free", code=2)
        self.assertFalse(self.config.exists())
        self.run_cli("init", "codex", "--plan", "plus")
        before = self.config.read_bytes()
        self.assertEqual(json.loads(before)["accounts"]["codex"]["expected_plan"], "Plus")
        self.run_cli("init", "codex", "--plan", "Free", code=2)
        self.assertEqual(self.config.read_bytes(), before)
        self.run_cli("init", "claude", "--plan", "Plus", code=2)
        self.assertEqual(self.config.read_bytes(), before)
        data = json.loads(before)
        data["accounts"]["codex"].update(expected_plan="Free", model="demo")
        self.save(data)
        self.assertIn("mismatch", self.run_cli("status", "codex", code=3))
        self.assertIn("mismatch", self.run_cli("usage", "codex", "--refresh", code=1))
        self.run_cli("init", "codex", "--plan", "Plus")
        after = json.loads(self.config.read_text())["accounts"]["codex"]
        self.assertEqual((after["expected_plan"], after["model"]), ("Plus", "demo"))
        self.assertIn("READY", self.run_cli("status", "codex"))

    def test_installed_launcher_works_away_from_the_checkout(self):
        result = subprocess.run([sys.executable, str(ROOT / "install.py"), "--codex"],
                                env=self.env, text=True, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.cli = [str(self.state / "bin/second-wind")]
        self.assertIn("init codex", self.run_cli("start"))
        self.run_cli("init", "codex")
        self.assertIn("READY", self.run_cli("status", "codex"))
        self.assertIn("codex", self.run_cli("usage", "--refresh"))
        self.assertIn("persistent", self.run_cli("models", "codex", "--refresh"))
        self.assertIn("DRY RUN", self.run_cli("run", "codex", "--dry-run", "--effort", "persistent"))
        self.assertFalse((self.home / "unexpected").exists())
        self.assertFalse((self.state / "log").exists())

    def test_existing_profiles_can_add_a_verified_pin_without_changing_permission_or_model(self):
        self.save({"version": 4, "codex": {"enabled": True, "config_dir": "~/.codex",
                   "full_access": False, "account": "unknown", "model": "demo"},
                   "accounts": {"alt": {"kind": "codex", "label": "Personal", "config_dir": "~/.codex"}}})
        before = self.config.read_bytes()
        self.run_cli("init", "codex", "--email", "wrong@example.com", code=2)
        self.run_cli("init", "codex", "--email", "demo@example.com", "--dry-run")
        self.assertEqual(before, self.config.read_bytes())
        for name in ("codex", "alt"):
            self.run_cli("init", "codex", "--name", name, "--email", "demo@example.com")
            self.assertIn("READY", self.run_cli("status", name))
        data = json.loads(self.config.read_bytes())
        self.assertEqual(data["codex"]["account"], "demo@example.com")
        self.assertEqual(data["accounts"]["alt"]["expected_email"], "demo@example.com")
        self.assertEqual(data["codex"]["model"], "demo")
        self.assertFalse(data["codex"]["full_access"])
        self.assertNotIn("_role", data["accounts"]["alt"])

    def test_legacy_role_upgrade_has_no_side_effects_until_asked_and_is_repeatable(self):
        self.save({"version": 2, "primary": {"config_dir": "~/.claude", "account": "work@example.com"},
                   "refresh": {"working_dir": "~/readers"}, "aliases": {"main": "primary"},
                   "defaults": {"mode": "review"}, "failover": {"enabled": False}})
        before = self.config.read_bytes()
        self.assertIn("upgrade-config --dry-run", self.run_cli("start"))
        self.run_cli("upgrade-config", "--dry-run")
        self.assertEqual(list(self.state.iterdir()), [self.config])
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(list(self.state.glob("config.backup-*")))
        self.run_cli("upgrade-config")
        after = json.loads(self.config.read_bytes())
        self.assertEqual(after["version"], 4)
        self.assertEqual(after["refresh"]["workdir"], "~/readers")
        self.assertFalse(after["failover"]["enabled"])
        self.assertEqual(next(self.state.glob("config.backup-*")).read_bytes(), before)
        self.assertIn("Already", self.run_cli("upgrade-config"))
        self.assertEqual(len(list(self.state.glob("config.backup-*"))), 1)
        self.assertFalse((self.home / ".claude/settings.json").exists())
        self.assertIn("DRY RUN", self.run_cli("run", "main", "--dry-run"))

    def test_newer_or_invalid_config_is_left_intact_with_structured_errors(self):
        self.save({"version": 99})
        before = self.config.read_bytes()
        self.run_cli("upgrade-config", code=2)
        for cmd in ("models", "status", "usage"):
            issue = json.loads(self.run_cli(cmd, "--json", code=2))
            self.assertFalse(issue["ok"])
            self.assertIn("error", issue)
        self.assertEqual(self.config.read_bytes(), before)

    def test_wrong_sign_in_does_not_create_or_replace_config(self):
        self.run_cli("init", "claude", "--email", "other@example.com", code=2)
        self.assertFalse(self.config.exists())
        self.run_cli("init", "claude", "--email", "work@example.com")
        before = self.config.read_bytes()
        self.run_cli("add", "codex", "--name", "claude", code=2)
        self.run_cli("add", "claude", "--email", "other@example.com", code=2)
        self.assertEqual(self.config.read_bytes(), before)
        self.run_cli("add", "codex", "--name", "team")
        self.assertEqual(next(self.state.glob("config.backup-*")).read_bytes(), before)
        self.assertEqual(set(json.loads(self.config.read_text())["accounts"]), {"team", "claude"})

    def test_a_linked_config_stays_linked_and_backups_are_private(self):
        self.state.mkdir()
        target = self.home / "profile.json"
        target.write_text('{"version":4}')
        self.config.symlink_to(target)
        self.run_cli("init", "codex")
        self.assertTrue(self.config.is_symlink())
        self.assertIn("codex", json.loads(target.read_text())["accounts"])
        self.assertEqual(next(self.state.glob("config.backup-*")).stat().st_mode & 0o777, 0o600)
        done = subprocess.run([sys.executable, str(ROOT / "second-wind/scripts/setup.py"),
                               "--usage-panel", "on"], env=self.env, text=True, capture_output=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn("primary Claude Code", done.stdout)
        self.assertNotIn("Traceback", done.stderr)

    def test_usage_throttle_does_not_invalidate_a_signed_in_account(self):
        self.run_cli("init", "claude", "--name", "editor")
        then = int(time.time()) - 700
        retry = time.strftime("%I:%M%p", time.localtime(then + 3600))
        report = self.state / "refresh-status-named-editor.txt"
        report.write_text("FAILED: Claude could not get fresh figures for this "
                          "account (rate limited until %s)." % retry)
        os.utime(report, (then, then))
        row = json.loads(self.run_cli("usage", "editor", "--json"))["accounts"][0]
        self.assertEqual(row["last_check"], "rate-limited")
        self.assertGreater(row["usage_retry_at"], time.time())
        self.assertIn("limited usage checks until", self.run_cli("usage", "editor"))
        self.assertIn("READY", self.run_cli("status", "editor"))
        health = json.loads(self.run_cli("health", "--quick", "--json"))
        problem = next(f for f in health["findings"] if f["code"] == "rate-limited")
        self.assertNotIn("buttons", problem)
        self.assertIn("rate limited", report.read_text())

    def test_named_login_verifies_the_right_profile_and_does_not_repin(self):
        folder = self.home / "separate profile"
        folder.mkdir()
        self.run_cli("init", "codex", "--name", "editor", "--profile-dir", str(folder))
        before = self.config.read_bytes()
        marker = self.home / "requests"
        calls = marker.read_text()
        self.assertIn("demo@example.com", self.run_cli("login", "editor", "--print"))
        self.assertEqual(marker.read_text(), calls)
        self.env["FAKE"] = "signed-out"
        self.run_cli("usage", "editor", "--refresh", code=1)
        report = json.loads(self.run_cli("health", "--quick", "--json", code=1))
        fix = next(row for row in report["findings"] if row["code"] == "login")
        self.assertIn("login editor", fix["buttons"][0]["command"])
        client = self.bin / "codex"
        source = client.read_text().replace('if sys.argv[1:] == ["login", "status"]:', """
if sys.argv[1:] == ["login"]:
    assert os.environ["CODEX_HOME"] == str((Path.home() / "separate profile").resolve())
    assert "GROK_BOT_API_KEY" not in os.environ
    (Path.home() / "approved").touch()
    sys.exit(0)
if sys.argv[1:] == ["login", "status"]:""")
        client.write_text(source)
        self.env.pop("FAKE")
        self.assertIn("verified", self.run_cli("login", "editor"))
        self.assertTrue((self.home / "approved").exists())
        self.assertTrue(json.loads(self.run_cli("health", "--quick", "--json"))["healthy"])
        client.write_text(source.replace("demo@example.com", "other@example.com"))
        self.run_cli("login", "editor", code=2)
        self.assertEqual(before, self.config.read_bytes())

    def test_named_cache_warnings_cover_a_different_login_and_exhausted_allowance(self):
        self.run_cli("init", "codex")
        path = self.state / "usage-named-codex.json"
        data = dict(cached_at=time.time(), five_hour_pct=100, account="other@example.com")
        path.write_text(json.dumps(data))
        self.assertIn("sign-in-changed", self.run_cli("health", "--quick", "--json", code=1))
        path.write_text(json.dumps(dict(data, account="demo@example.com")))
        self.assertIn('"spent"', self.run_cli("health", "--quick", "--json"))

    def test_preview_never_exposes_message_content_or_accesses_a_bot(self):
        self.save({"version": 4, "defaults": {"mode": "work"},
                   "accounts": {"bot": {"kind": "grokbot", "label": "Remote",
                                        "api_key_env": "NO_SUCH_KEY", "bots": ["Test"], "default_bot": "Test"},
                                "mac": {"kind": "muse", "label": "Mac"}},
                   "aliases": {"helper": "bot"}})
        for name in ("helper", "mac"):
            result = self.run_cli("run", name, "--dry-run")
            self.assertIn("review", result)
            self.assertNotIn("NO_SUCH_KEY", result)
            self.assertIn("no local sandbox", result)
            old = subprocess.run(["sh", str(ROOT / "second-wind/scripts/run.sh"), name, "-", "--dry-run"],
                                 env=self.env, cwd=self.home, text=True, capture_output=True, timeout=8)
            self.assertEqual(old.returncode, 0, old.stderr)
            self.assertIn("review", old.stdout)
        self.assertEqual(list(self.state.iterdir()), [self.config])

    def test_named_limits_avoid_legacy_files_and_expired_readings(self):
        self.run_cli("init", "codex")
        legacy = self.state / "usage-codex.json"
        legacy.write_text(json.dumps(dict(cached_at=int(time.time()), five_hour_pct=100)))
        self.assertIn("no reading", self.run_cli("usage", "codex"))
        self.assertIn("22%", self.run_cli("usage", "codex", "--refresh"))
        self.assertEqual(json.loads(legacy.read_text())["five_hour_pct"], 100)
        own = self.state / "usage-named-codex.json"
        data = json.loads(own.read_text())
        data["cached_at"] -= 7200
        own.write_text(json.dumps(data))
        self.assertNotIn("22%", self.run_cli("usage"))
        self.assertIn("expired", self.run_cli("start"))
        self.assertNotIn("example.com", self.run_cli("start", "--json"))

    def test_named_card_and_panel_refresh_use_only_the_selected_profile(self):
        self.run_cli("init", "codex")
        scripts = ROOT / "second-wind/scripts"
        def card():
            done = subprocess.run([sys.executable, str(scripts / "card_json.py")], env=self.env, cwd=self.home,
                                  text=True, capture_output=True, timeout=10)
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)["accounts"]
        self.assertEqual(card()[0]["kind"], "reason")
        refresh = subprocess.run(["sh", str(scripts / "usage-refresh.sh"), "--force"], env=self.env,
                                 cwd=self.home, text=True, capture_output=True, timeout=12)
        self.assertEqual(refresh.returncode, 0, refresh.stderr)
        rows = card()
        self.assertEqual([row["role"] for row in rows], ["named-codex"])
        self.assertIn(22, [item["pct"] for item in rows[0]["windows"]])
        self.assertFalse((self.state / "refresh-status-primary.txt").exists())
        path = self.state / "usage-named-codex.json"
        usage = json.loads(path.read_text())
        usage["account"] = "different@example.com"
        path.write_text(json.dumps(usage))
        self.assertIn("identity mismatch", card()[0]["reason"])
        self.assertNotIn("22%", self.run_cli("usage", "--named"))

    def test_a_current_monthly_limit_blocks_before_any_client(self):
        self.run_cli("init", "codex")
        marker = self.home / "requests"
        calls = marker.read_text()
        usage = dict(worker="codex", cached_at=int(time.time()), extra=dict(
            monthly_pct=100, monthly_resets_at=int(time.time()) + 600))
        (self.state / "usage-named-codex.json").write_text(json.dumps(usage))
        prompt = self.home / "prompt"
        prompt.write_text("review")
        self.run_cli("run", "codex", "--prompt-file", str(prompt), code=75)
        self.assertEqual(marker.read_text(), calls)
        self.assertFalse((self.home / "unexpected").exists())

    def test_absent_malformed_and_empty_configs_cannot_be_healthy(self):
        self.assertFalse(json.loads(self.run_cli("health", "--json", "--quick", code=1))["healthy"])
        for data in ([], {"version": 4}, {"version": 4, "codex": True},
                     {"version": 4, "accounts": {"work": None}}, {"version": 4, "aliases": {"go": []}},
                     {"version": 4, "accounts": {"a": {"kind": "claude"}}}, {"version": 4, "log": "text"}):
            self.save(data)
            self.assertFalse(json.loads(self.run_cli("health", "--json", "--quick", code=1))["healthy"])
        self.config.write_text("{")
        self.assertEqual(json.loads(self.run_cli("start", "--json", code=2))["state"], "invalid")
        self.run_cli("init", "codex", code=2)
        self.assertEqual(self.config.read_text(), "{")

    def test_preview_and_health_do_not_repin_a_plan(self):
        cfg = {"version": 4, "codex": {"enabled": True, "account": "work@example.com",
               "plan": "Plus", "config_dir": str(self.home / "alternate")}}
        self.save(cfg)
        (self.state / "usage-codex.json").write_text(json.dumps({
            "account": "work@example.com", "plan": "Pro", "cached_at": time.time(), "five_hour_pct": 1}))
        self.run_cli("start")
        self.run_cli("run", "codex", "--dry-run")
        data = json.loads(self.run_cli("health", "--quick", "--models", "--tidy", "--json", code=1))
        self.assertIn("removed", data)
        self.assertIn("models", data)
        self.assertNotIn("primary", [row["name"] for row in data["models"]])
        self.assertEqual(json.loads(self.config.read_text()), cfg)
        self.assertFalse((self.state / "plans.json").exists())


if __name__ == "__main__":
    unittest.main()
