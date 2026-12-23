"""Read a native model picker without making a selection or sending a message."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("claude_usage_for_models", SCRIPTS / "claude-usage.py")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)

FAKE = r'''
import json, os, sys, tty
from pathlib import Path
home = Path(os.environ["TEST_MENU_ROOT"])
assert os.environ["CLAUDE_CONFIG_DIR"] == str(home / "profile")
assert "ANTHROPIC_API_KEY" not in os.environ
if sys.argv[1:] == ["auth", "status", "--json"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                      "email": os.environ.get("FAKE_EMAIL", "user@example.com")}))
    sys.exit(0)
if "-p" in sys.argv:
    (home / "prompt").touch()
    sys.exit(1)
assert Path(os.environ["SW_HOME"]) != home
(home / "started").touch()
assert "--safe-mode" in sys.argv and "--strict-mcp-config" in sys.argv
override = json.loads(sys.argv[sys.argv.index("--settings")+1])
assert override["disableAllHooks"] and not override["modelPicker"]["replaceBuiltInOptions"]
tty.setraw(0)
print("\x1b[?1049hAsk Claude", flush=True)
def read():
    keys = os.read(0, 128)
    with (home / "keys").open("ab") as f:
        f.write(keys)
    return keys
assert read() == b"/model\r"
panel = "\x1b[2J\x1b[HSelect model\r\n"
if os.environ.get("FAKE_TRUST"):
    panel += "Quick safety check\r\n"
if os.environ.get("FAKE_FOLD"):
    items = ("1. Default (recommended) ✔  Opus 5.5\r\n"
             "  2. Opus 5.6   PRIVATE\r\n"
             "  3. Sonnet 5.6\r\n")
    print(panel + "❯ " + items + "    ▸ More models\r\n"
          "↑/↓ to navigate · enter to save · esc to cancel", flush=True)
    assert read() == b"\x1b[A"
    print(panel + items + "❯   ▸ More models\r\n"
          "↑/↓ to navigate · enter to expand · esc to cancel", flush=True)
    assert read() == b"\r"
    print(panel + items + "❯   ▾ More models\r\n"
          "  4. Haiku 4.5\r\n"
          "  5. Opus 5    Update required\r\n"
          "↑/↓ to navigate · enter to collapse · esc to cancel", flush=True)
    read()
    sys.exit(0)
print(panel + "❯ 1. Default (recommended) ✔  Opus 5.5 · Example\r\n"
              "  2. Opus 5.5        Available\r\n"
              "  3. Route: Personal   PRIVATE\r\n… +2 models\r\n"
              "Enter to set as default · Esc to cancel", flush=True)
assert read() == b"\x1b[A"
print(panel + "  4. Haiku 4.5       Available\r\n"
              "❯ 5. Sonnet 5.6      Update Claude Code to use this model\r\n"
              "Esc to cancel", flush=True)
read()
'''


class Menu(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        profile = self.home / "profile"
        profile.mkdir()
        self.config = self.home / "config.json"
        self.config.write_text(json.dumps({
            "version": 4, "models": {"probe_claude": True},
            "primary": {"account": "user@example.com", "config_dir": str(profile)}}))
        exe = self.home / "claude"
        exe.write_text("#!/usr/bin/env python3\n" + FAKE)
        exe.chmod(0o700)

    def run_menu(self, *args, **flags):
        env = dict(os.environ, SW_HOME=str(self.home), TEST_MENU_ROOT=str(self.home),
                   PATH=str(self.home) + ":" + os.environ["PATH"],
                   ANTHROPIC_API_KEY="do-not-use", **flags)
        config = self.config.read_bytes()
        cp = subprocess.run([sys.executable, str(SCRIPTS / "second_wind.py"),
                             "models", "primary", "--refresh", "--json", *args],
                            env=env, capture_output=True, text=True, timeout=20)
        self.assertFalse((self.home / "prompt").exists())
        self.assertEqual(self.config.read_bytes(), config)
        self.assertNotIn("PRIVATE", cp.stdout + cp.stderr)
        return cp

    def test_live_labels_keep_update_notices_out_of_exact_ids(self):
        cache = self.home / "models-primary.json"
        previous = json.dumps({"models": [{"id": "claude-opus-5-5"}], "fetched_at": 100})
        cache.write_text(previous)
        cp = self.run_menu()
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        self.assertEqual((self.home / "keys").read_bytes(), b"/model\r\x1b[A")
        row = json.loads(cp.stdout)["accounts"][0]
        self.assertEqual(row["menu"]["default"], "Opus 5.5")
        self.assertEqual(row["menu"]["listed"], ["Opus 5.5", "Haiku 4.5"])
        self.assertEqual(row["menu"]["requires_update"], ["Sonnet 5.6"])
        self.assertFalse(row["menu"]["partial"])
        self.assertFalse(row["refreshed"])
        self.assertEqual(row["models"], [{"id": "claude-opus-5-5"}])
        self.assertEqual(cache.read_text(), previous)

    def test_a_trust_dialog_never_receives_a_response(self):
        cp = self.run_menu(FAKE_TRUST="1")
        self.assertEqual(cp.returncode, 1, cp.stderr + cp.stdout)
        self.assertIn("trust", json.loads(cp.stdout)["errors"]["primary"])
        self.assertEqual((self.home / "keys").read_bytes(), b"/model\r")

    def test_folding_picker_only_opens_the_more_models_row(self):
        cp = self.run_menu(FAKE_FOLD="1")
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        self.assertEqual((self.home / "keys").read_bytes(), b"/model\r\x1b[A\r")
        row = json.loads(cp.stdout)["accounts"][0]
        self.assertEqual(row["menu"]["listed"], ["Opus 5.6", "Sonnet 5.6", "Haiku 4.5"])
        self.assertEqual(row["menu"]["default"], "Opus 5.5")
        self.assertEqual(row["menu"]["requires_update"], ["Opus 5"])
        self.assertFalse(row["menu"]["partial"])
        self.assertFalse((self.home / "models-primary.json").exists())

    def test_mismatch_stops_before_opening_the_picker(self):
        cp = self.run_menu(FAKE_EMAIL="other@example.com")
        self.assertEqual(cp.returncode, 1, cp.stderr + cp.stdout)
        self.assertIn("pinned", json.loads(cp.stdout)["errors"]["primary"])
        self.assertFalse((self.home / "started").exists())

    def test_label_is_not_a_reason_to_change_a_preference(self):
        cp = self.run_menu("--set", "claude-sonnet-5-6")
        self.assertNotEqual(cp.returncode, 0)
        self.assertFalse((self.home / "started").exists())

    def test_unseen_pages_are_not_assumed_to_be_complete(self):
        panel = ("Select model\n  7. Opus 5.5   PRIVATE\n  8. Sonnet 5.6   Update required\n"
                 "  9.  Other Model 2.1 private\nEsc to cancel")
        result = reader.parse_menu([panel])
        self.assertTrue(result["partial"])
        self.assertEqual(result["listed"], ["Opus 5.5"])
        self.assertEqual(result["requires_update"], ["Sonnet 5.6"])
        self.assertEqual(reader.parse_menu(["2. Opus 5.5"])["listed"], [])


class Disclosure(unittest.TestCase):
    first = ("Select model\n❯ 1. Default (recommended) ✔  Opus 5.6\n"
             "  2. Opus 5.6\n  ▸ More models\n"
             "↑/↓ to navigate · s to use this session only · enter to save · esc to cancel")
    focus = ("Select model\n  1. Default (recommended) ✔  Opus 5.6\n"
             "  2. Opus 5.6\n❯   ▸ More models\n"
             "↑/↓ to navigate · enter to expand · esc to cancel")

    def read(self, *pages):
        class Screen:
            closed = False

            def __init__(self):
                self.chunks = []
                self.updates = iter(pages)

            def pump(self, seconds):
                page = next(self.updates, "closed")
                if page == "closed":
                    self.closed = True
                elif page is not None:
                    self.chunks.append(page)
                    self.display = (page, True)

        self.keys = []
        return reader.menu_frames(Screen(), lambda seconds: seconds, self.keys.append)

    def test_focused_model_is_never_chosen(self):
        picked = self.first.replace("❯ 1.", "  1.").replace("  2.", "❯ 2.")
        status, menu = self.read(picked)
        self.assertEqual(status, "menu")
        self.assertTrue(menu["partial"])
        self.assertEqual(self.keys, [])

    def test_ambiguous_actions_are_never_confirmed(self):
        for page in (self.focus.replace("expand", "save"),
                     self.focus.replace("expand", "confirm"),
                     self.focus.replace("  2.", "❯ 2."),
                     self.focus.replace("2.", "3."),
                     self.focus.replace("  2.", "Allow this action?\n  2."),
                     self.focus + "\nConfirm account change",
                     self.focus.replace("  2.", "  2. PRIVATE Enter to continue ")):
            with self.subTest(page=page):
                status, menu = self.read(self.first, page, None)
                self.assertEqual(status, "menu")
                self.assertTrue(menu["partial"])
                self.assertEqual(self.keys, [b"\x1b[A"])

    def test_identical_repaint_needs_a_full_quiet_period_before_expansion(self):
        expanded = self.focus.replace("▸", "▾").replace("expand", "collapse")
        expanded = expanded.replace("↑/↓", "  3. Haiku 4.5\n↑/↓")
        status, menu = self.read(self.first, self.focus, self.focus, None, expanded)
        self.assertEqual(status, "menu")
        self.assertFalse(menu["partial"])
        self.assertEqual(menu["listed"], ["Opus 5.6", "Haiku 4.5"])
        self.assertEqual(self.keys, [b"\x1b[A", b"\r"])

    def test_repaints_never_override_a_changed_row_or_dialog(self):
        for changed in (self.first, self.focus.replace("expand", "save"),
                        self.focus.replace("Opus", "Sonnet")):
            _, menu = self.read(self.first, self.focus, self.focus, changed, self.focus, None)
            self.assertTrue(menu["partial"])
            self.assertEqual(self.keys, [b"\x1b[A"])
        self.assertEqual(self.read(self.first, self.focus, self.focus, "Please sign in"),
                         ("login", {}))
        self.assertEqual(self.keys, [b"\x1b[A"])

    def test_continuous_repaints_stop_without_pressing_enter(self):
        _, menu = self.read(self.first, self.focus, self.focus, self.focus, self.focus, None)
        self.assertTrue(menu["partial"])
        self.assertEqual(self.keys, [b"\x1b[A"])

    def test_changed_page_or_closure_during_quiet_period_stops_input(self):
        for next_page in (self.first, self.focus, "closed"):
            with self.subTest(next_page=next_page):
                _, menu = self.read(self.first, self.focus, next_page)
                self.assertTrue(menu["partial"])
                self.assertEqual(self.keys, [b"\x1b[A"])

    def test_expansion_needs_new_rows_and_never_repeats_the_key(self):
        fake = self.focus.replace("▸", "▾").replace("expand", "collapse")
        for page in (fake, self.focus, "Select model\n  3. Haiku 4.5\nEsc to cancel"):
            _, menu = self.read(self.first, self.focus, None, page)
            self.assertTrue(menu["partial"])
            self.assertEqual(menu["listed"], ["Opus 5.6"])
            self.assertEqual(self.keys, [b"\x1b[A", b"\r"])

    def test_sign_in_and_trust_prompts_stop_navigation(self):
        for message, outcome in (("Quick safety check", "trust"), ("Please sign in", "login")):
            self.assertEqual(self.read(self.first, self.focus + "\n" + message), (outcome, {}))
            self.assertEqual(self.keys, [b"\x1b[A"])
            self.assertEqual(self.read(self.first, self.focus, message), (outcome, {}))
            self.assertEqual(self.keys, [b"\x1b[A"])

    def test_command_search_and_quoted_headings_are_not_pickers(self):
        for text in ("Select model to change", "Help: Select model", "Select model\nSelect model"):
            page = self.focus.replace("Select model", text)
            self.assertEqual(reader.parse_menu([page])["listed"], [])
            self.assertFalse(reader.disclosure_selected(page))


if __name__ == "__main__":
    unittest.main()
