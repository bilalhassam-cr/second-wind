"""Signing an account in again, and a plan that changed under a sign-in."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "second-wind" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import swlib  # noqa: E402
import health  # noqa: E402
import login  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.previous = os.environ.get("SW_HOME")
        os.environ["SW_HOME"] = str(self.home)
        self.cfg = {"version": 4,
                    "primary": {"label": "Work Claude", "config_dir": "~/.claude",
                                "account": "work@example.com"},
                    "secondary": {"enabled": True, "label": "Other Claude",
                                  "config_dir": "~/.claude-two", "account": "user@example.com"},
                    "codex": {"enabled": True, "label": "Codex", "account": "user@example.com",
                              "plan": "Business", "config_dir": "~/.codex-one"},
                    "codex2": {"enabled": True, "label": "Codex Two", "account": "user@example.com",
                               "plan": "Pro Lite", "config_dir": "~/.codex-two"},
                    "cursor": {"enabled": True, "label": "Cursor", "account": "user@example.com",
                               "plan": "Cursor Pro"}}
        self.save()
        self.now = time.time()

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("SW_HOME", None)
        else:
            os.environ["SW_HOME"] = self.previous
        self.temp.cleanup()

    def save(self):
        (self.home / "config.json").write_text(json.dumps(self.cfg))

    def on_disk(self):
        return json.loads((self.home / "config.json").read_text())

    def reading(self, role, age=10, **fields):
        data = {"cached_at": int(self.now) - age, "account": self.cfg[role]["account"]}
        data.update(fields)
        Path(swlib.usage_path(role)).write_text(json.dumps(data))
        Path(swlib.status_path(role)).write_text("OK\n")


class PlanChangeTests(Base):
    def settle(self):
        return swlib.settle_plans(now=self.now, announce=False)

    def test_a_downgrade_under_the_same_sign_in_is_accepted_and_recorded(self):
        self.reading("codex2", plan="Free")
        self.assertIsNotNone(swlib.identity_drift("codex2", self.cfg, now=self.now))
        changes = self.settle()
        self.assertEqual([(c["role"], c["was"], c["now"], c["direction"]) for c in changes],
                         [("codex2", "Pro Lite", "Free", "downgrade")])
        self.assertEqual(self.on_disk()["codex2"]["plan"], "Free")
        self.assertIsNone(swlib.identity_drift("codex2", now=self.now))
        # Settled once: the next refresh has nothing left to say.
        self.assertEqual(self.settle(), [])

    def test_an_upgrade_is_named_as_one(self):
        self.reading("codex2", plan="Pro")
        self.assertEqual(self.settle()[0]["direction"], "upgrade")

    def test_a_plan_another_role_of_this_account_holds_is_the_wrong_workspace(self):
        self.reading("codex2", plan="Business")
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.on_disk()["codex2"]["plan"], "Pro Lite")
        self.assertIsNotNone(swlib.identity_drift("codex2", now=self.now))

    def test_the_folder_the_desktop_app_shares_still_asks(self):
        # The app switches workspace inside one login there: same address,
        # another plan, and nobody signed in to anything.
        self.cfg["codex2"]["config_dir"] = "~/.codex"
        self.save()
        self.reading("codex2", plan="Free")
        self.assertEqual(self.settle(), [])
        self.assertIsNotNone(swlib.identity_drift("codex2", now=self.now))

    def test_another_account_is_never_a_plan_change(self):
        self.reading("codex2", plan="Free", account="someone-else@example.com")
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.on_disk()["codex2"]["plan"], "Pro Lite")

    def test_a_dead_or_failed_reading_settles_nothing(self):
        self.reading("codex2", plan="Free", age=3 * 86400)
        self.assertEqual(self.settle(), [])
        self.reading("codex2", plan="Free")
        Path(swlib.status_path("codex2")).write_text("LOGIN EXPIRED: sign in again.\n")
        self.assertEqual(self.settle(), [])

    def test_same_plan_change_requires_a_known_matching_sign_in(self):
        self.reading("codex2", account=None, plan="Free")
        self.assertEqual(self.settle(), [])
        self.assertEqual(self.on_disk()["codex2"]["plan"], "Pro Lite")

    def test_a_late_plan_read_cannot_overwrite_a_changed_profile(self):
        snapshot = self.on_disk()
        self.reading("codex2", plan="Free")
        self.cfg["codex2"]["account"] = "other@example.com"
        self.save()
        self.assertEqual(swlib.settle_plans(snapshot, self.now, announce=False), [])
        self.assertEqual(self.on_disk(), self.cfg)

    def test_other_clients_compare_what_was_seen_before_not_setups_words(self):
        self.reading("cursor", plan="Pro")
        self.assertEqual(self.settle(), [])          # first sight: nothing to compare
        self.reading("cursor", plan="Ultra")
        changes = self.settle()
        self.assertEqual([(c["role"], c["was"], c["now"], c["direction"]) for c in changes],
                         [("cursor", "Pro", "Ultra", "upgrade")])
        self.assertEqual(self.on_disk()["cursor"]["plan"], "Cursor Pro")
        # A reader with no plan on its panel repeats setup's word: no news.
        self.reading("cursor", plan="Cursor Pro")
        self.assertEqual(self.settle(), [])

    def test_health_and_the_card_say_what_changed_for_a_week(self):
        self.reading("codex2", plan="Free", seven_day_pct=1)
        self.settle()
        cfg = swlib.load_config()
        notes = [item for item in health.findings(cfg, self.now, deep=False)
                 if item["code"] == "plan-changed"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["level"], "note")
        self.assertIn("Pro Lite to Free", notes[0]["what"])
        self.assertIn("plan changed Pro Lite to Free", "\n".join(swlib.brief_card(cfg, now=self.now)))
        later = self.now + 8 * 86400
        self.reading("codex2", plan="Free", seven_day_pct=1, age=-8 * 86400)
        self.assertEqual([item for item in health.findings(cfg, later, deep=False)
                          if item["code"] == "plan-changed"], [])

    def test_settling_never_raises_on_a_broken_state_file(self):
        (self.home / "plans.json").write_text("{not json")
        self.reading("codex2", plan="Free")
        self.assertEqual(len(self.settle()), 1)


class LoginTests(Base):
    def test_each_client_is_signed_in_with_its_own_command_and_folder(self):
        cases = {"secondary": (["claude", "auth", "login"], {"CLAUDE_CONFIG_DIR": "~/.claude-two"}),
                 "primary": (["claude", "auth", "login"], {}),
                 "codex2": (["codex", "login"], {"CODEX_HOME": "~/.codex-two"}),
                 "cursor": (["cursor-agent", "login"], {})}
        for role, (argv, env) in cases.items():
            step = health.login_command(role, self.cfg)
            self.assertEqual(step["argv"], argv, role)
            self.assertEqual({k: swlib.tilde(v) for k, v in step["env"].items()}, env, role)

    def test_the_fix_is_a_button_and_the_words_carry_no_command(self):
        Path(swlib.status_path("codex2")).write_text("LOGIN EXPIRED: sign in again.\n")
        item = [item for item in health.findings(self.cfg, self.now, deep=False)
                if item["who"] == "Codex Two"][0]
        for word in ("`", "login.py", "Run ", "codex login", "python3"):
            self.assertNotIn(word, item["fix"])
        self.assertIn("Sign in", item["fix"])
        self.assertIn("user@example.com", item["fix"])
        button = item["buttons"][0]
        self.assertEqual(button["label"], "Sign in")
        self.assertIn("login.py", button["command"])
        self.assertTrue(button["command"].endswith(" codex2"))

    def test_a_changed_sign_in_offers_to_go_back_or_to_keep_it(self):
        self.reading("cursor", account="someone-else@example.com")
        item = [item for item in health.findings(self.cfg, self.now, deep=False)
                if item["code"] == "sign-in-changed"][0]
        self.assertNotIn("`", item["fix"])
        labels = [button["label"] for button in item["buttons"]]
        self.assertEqual(labels, ["Sign in again", "Keep the new one"])
        self.assertTrue(item["buttons"][1]["command"].endswith(" cursor --keep"))

    def test_the_brief_never_holds_a_command(self):
        for role in ("cursor", "codex", "codex2"):
            Path(swlib.status_path(role)).write_text("LOGIN EXPIRED: sign in again.\n")
        lines = health.brief(self.cfg, self.now)
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertNotIn("`", line)
            self.assertNotIn(".py", line)
        asked = health.buttons(self.cfg, self.now)
        self.assertEqual([entry["who"] for entry in asked], ["Codex", "Codex Two", "Cursor"])
        self.assertIn("Cursor", asked[2]["question"])

    def test_the_session_brief_asks_with_a_button_and_keeps_the_command_back(self):
        # Every role has a fresh reading, so the hook starts no refresh.
        for role in ("primary", "secondary", "codex", "codex2", "cursor"):
            self.reading(role)
        Path(swlib.status_path("cursor")).write_text("LOGIN EXPIRED: sign in again.\n")
        env = dict(os.environ, SW_HOME=str(self.home))
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        done = subprocess.run([sys.executable, str(SCRIPTS / "hooks" / "session-start.py")],
                              input=json.dumps({"source": "startup", "session_id": "t"}),
                              capture_output=True, text=True, env=env, timeout=60)
        context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
        panel, _, told = context.partition("The block above is the usage panel")
        self.assertIn("Needs you: Cursor", panel)
        self.assertNotIn("refreshing", panel)
        self.assertNotIn("login.py", panel)
        self.assertNotIn("`", panel)
        self.assertIn("button", told)
        self.assertIn("'Sign in'", told)
        self.assertIn("login.py", told)
        self.assertIn("Never show", told)

    def test_signed_out_roles_are_found_without_being_named(self):
        Path(swlib.status_path("cursor")).write_text("LOGIN EXPIRED: sign in again.\n")
        self.assertEqual(login.signed_out(self.cfg, self.now), ["cursor"])

    def test_the_steps_say_what_is_done_and_what_the_person_does(self):
        text = "\n".join(login.steps("cursor", self.cfg))
        self.assertIn("Cursor", text)
        self.assertIn("YOU", text)
        self.assertIn("user@example.com", text)
        self.assertNotIn("cursor-agent", text)
        self.assertNotIn("`", text)

    def fake_client(self, name, body):
        bin_dir = self.home / "bin"
        bin_dir.mkdir(exist_ok=True)
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return str(bin_dir)

    def run_login(self, *args, extra_env=None):
        import shlex
        env = dict(os.environ, SW_HOME=str(self.home))
        env.update(extra_env or {})
        hook = env.pop("SW_LOGIN_TEST_REFRESH", "")
        reader = ("exec %s -c %s" % (shlex.quote(sys.executable), shlex.quote(hook))) if hook else "exit 0"
        env["PATH"] = self.fake_client("sh", reader) + os.pathsep + env["PATH"]
        return subprocess.run([sys.executable, str(SCRIPTS / "login.py"), *args],
                              capture_output=True, text=True, env=env, timeout=60)

    def test_a_sign_in_that_works_is_confirmed_from_the_reading(self):
        Path(swlib.status_path("cursor")).write_text("LOGIN EXPIRED: sign in again.\n")
        marker = self.home / "ran"
        bin_dir = self.fake_client("cursor-agent", 'echo "$@" > "%s"' % marker)
        # The reader's part, stood in for: a good reading follows the sign-in.
        hook = ("import json,os,time;h=os.environ['SW_HOME'];"
                "open(h+'/usage-cursor.json','w').write(json.dumps({'cached_at':time.time(),"
                "'account':'user@example.com'}));open(h+'/refresh-status-cursor.txt','w').write('OK\\n')")
        done = self.run_login("cursor", extra_env={
            "PATH": bin_dir + os.pathsep + os.environ["PATH"], "SW_LOGIN_TEST_REFRESH": hook})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(marker.read_text().strip(), "login")
        self.assertIn("Cursor is signed in", done.stdout)

    WRONG = ("import json,os,time;h=os.environ['SW_HOME'];"
             "open(h+'/usage-cursor.json','w').write(json.dumps({'cached_at':time.time(),"
             "'account':'someone-else@example.com'}));"
             "open(h+'/refresh-status-cursor.txt','w').write('OK\\n')")

    def told(self, output):
        """(what the person reads, the buttons handed to the assistant)."""
        words, _, buttons = output.partition("BUTTONS")
        return words, buttons

    def test_the_wrong_account_is_caught_and_offered_as_two_buttons(self):
        Path(swlib.status_path("cursor")).write_text("LOGIN EXPIRED: sign in again.\n")
        bin_dir = self.fake_client("cursor-agent", "exit 0")
        done = self.run_login("cursor", extra_env={
            "PATH": bin_dir + os.pathsep + os.environ["PATH"], "SW_LOGIN_TEST_REFRESH": self.WRONG})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        words, buttons = self.told(done.stdout)
        self.assertIn("someone-else@example.com", words)
        for word in ("`", "cursor-agent", "login.py", "Run ", " run "):
            self.assertNotIn(word, words)
        self.assertIn("[Switch account]", buttons)
        self.assertIn("cursor --switch", buttons)
        self.assertIn("[Keep someone-else@example.com]", buttons)
        self.assertIn("cursor --keep", buttons)

    def test_switch_signs_the_client_out_and_then_in(self):
        calls = self.home / "calls"
        bin_dir = self.fake_client("cursor-agent", 'echo "$@" >> "%s"' % calls)
        self.run_login("cursor", "--switch", extra_env={
            "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        self.assertEqual(calls.read_text().split(), ["logout", "login"])

    def test_keep_accepts_the_account_that_is_signed_in(self):
        self.reading("cursor", account="someone-else@example.com")
        done = self.run_login("cursor", "--keep")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.on_disk()["cursor"]["account"], "someone-else@example.com")
        self.assertIn("someone-else@example.com", done.stdout)
        self.assertNotIn("setup.py", done.stdout)

    def test_an_old_good_reading_cannot_prove_a_new_sign_in(self):
        self.reading("cursor", account="user@example.com")
        self.fake_client("cursor-agent", "exit 0")
        done = self.run_login("cursor")
        self.assertEqual(done.returncode, 1)
        self.assertIn("No new usage reading", done.stdout)

    def test_cannot_accept_a_previous_identity_after_a_reader_failure(self):
        self.reading("cursor", account="other@example.com")
        Path(swlib.status_path("cursor")).write_text("LOGIN EXPIRED\n")
        done = self.run_login("cursor", "--keep")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.on_disk()["cursor"]["account"], "user@example.com")

    def test_a_sign_in_nobody_finished_offers_to_try_again(self):
        bin_dir = self.fake_client("cursor-agent", "exec sleep 30")
        done = self.run_login("cursor", "--wait", "1", extra_env={
            "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        self.assertEqual(done.returncode, 1)
        words, buttons = self.told(done.stdout)
        self.assertIn("not finished", words)
        self.assertNotIn("Run ", words)
        self.assertIn("[Try again]", buttons)

    def test_a_missing_client_and_an_unknown_role_are_said_plainly(self):
        done = self.run_login("cursor", extra_env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(done.returncode, 1)
        self.assertIn("not installed", done.stdout)
        self.assertNotIn("BUTTONS", done.stdout)
        self.assertEqual(self.run_login("nonsense").returncode, 2)

    def test_print_only_shows_the_steps_and_starts_nothing(self):
        marker = self.home / "ran"
        bin_dir = self.fake_client("cursor-agent", 'echo x > "%s"' % marker)
        done = self.run_login("cursor", "--print", extra_env={
            "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        self.assertEqual(done.returncode, 0)
        self.assertIn("YOU", done.stdout)
        self.assertFalse(marker.exists())

    def test_nothing_signed_out_is_good_news(self):
        done = self.run_login()
        self.assertEqual(done.returncode, 0)
        self.assertIn("Nothing is signed out", done.stdout)


if __name__ == "__main__":
    unittest.main()
