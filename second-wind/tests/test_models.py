"""The model check: each account's model is still offered, the newest is
named, and the thinking level is one the model takes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "second-wind" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import swlib  # noqa: E402
import models  # noqa: E402
import health  # noqa: E402

AGY_LIST = (
    "Fetching available models...\n"
    "gemini-4-neon-high\tGemini 4 Neon (High)\n"
    "gemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
    "gemini-4-neon-medium\tGemini 4 Neon (Medium)\n"
    "gemini-4-neon-low\tGemini 4 Neon (Low)\n"
    "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
    "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n"
    "gemini-pro-orchestrator\tOrchestrator (Carbon)\n")
GROK_LIST = ("You are logged in with grok.com.\n\nDefault model: grok-9\n\nAvailable models:\n"
             "  * grok-9 (default)\n  - grok-9-fast\n  - grok-8\n")
CURSOR_LIST = ("Available models\n\nauto - Auto (current, default)\n"
               "model-a-high - Model A High\nmodel-a-low - Model A Low\ncomposer - Composer\n")


def codex_cache(*rows):
    # Fetched now: a fixed date goes stale under STALE_CODEX_LIST as the
    # calendar moves, and the tests that are not about age start failing.
    fetched = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {"fetched_at": fetched, "client_version": "1.0.0",
            "models": [{"slug": slug, "display_name": slug.upper(), "visibility": vis,
                        "priority": index + 1, "default_reasoning_level": "medium",
                        "supported_reasoning_levels": [{"effort": e} for e in levels]}
                       for index, (slug, vis, levels) in enumerate(rows)]}


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.previous = os.environ.get("SW_HOME")
        os.environ["SW_HOME"] = str(self.home)
        self.codex_home = self.home / "codex-home"
        self.codex_home.mkdir()
        self.claude_home = self.home / "claude-home"
        self.claude_home.mkdir()
        self.cfg = {"version": 4,
                    "primary": {"label": "Work Claude", "config_dir": str(self.claude_home),
                                "account": "user@example.com"},
                    "codex": {"enabled": True, "label": "Codex", "config_dir": str(self.codex_home),
                              "account": "user@example.com"},
                    "grok": {"enabled": True, "label": "Grok"},
                    "accounts": {"agy": {"kind": "antigravity", "label": "Antigravity",
                                         "model": "gemini-4-argon-high"}}}
        self.write_cfg()
        self.now = time.time()

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("SW_HOME", None)
        else:
            os.environ["SW_HOME"] = self.previous
        self.temp.cleanup()

    def write_cfg(self):
        (self.home / "config.json").write_text(json.dumps(self.cfg))

    def save(self, name, **data):
        data.setdefault("checked_at", int(self.now))
        data.setdefault("fetched_at", int(self.now))
        Path(swlib.models_path(name)).write_text(json.dumps(data))

    def save_codex(self, *rows):
        (self.codex_home / "models_cache.json").write_text(json.dumps(codex_cache(*rows)))
        self.save("codex", **models.parse_codex_cache(codex_cache(*rows)))

    def found(self, who=None):
        out = models.findings(self.cfg, self.now)
        return [f for f in out if who is None or f["who"] == who]


class ParserTests(Base):
    def test_interleaved_variants_preserve_order_and_report_distinct_levels(self):
        rows, order = models.parse_suffixed([("z-high", "Z"), ("alpha-none", "A"),
                                              ("z-low", "Low"), ("z-high", "Alt"), ("other", "O")])
        self.assertEqual(order, ["z", "alpha", "other"])
        self.assertEqual([row["family_efforts"] for row in rows],
                         [["high", "low"], ["none"], ["high", "low"], ["high", "low"], []])
        self.assertIsNot(rows[0]["family_efforts"], rows[2]["family_efforts"])

    def test_agy_list_groups_levels_and_names_the_top_family(self):
        data = models.parse_agy(AGY_LIST)
        self.assertEqual(data["top_family"], "gemini-4-neon")
        self.assertEqual(data["top"], "gemini-4-neon-high")
        neon = models.model_entry(data, "gemini-4-neon-low")
        self.assertEqual(sorted(neon["family_efforts"]), ["high", "low", "medium", "xhigh"])
        self.assertIsNotNone(models.model_entry(data, "gemini-pro-orchestrator"))

    def test_agy_with_no_models_is_an_error_not_an_empty_list(self):
        with self.assertRaises(ValueError):
            models.parse_agy("Fetching available models...\n")

    def test_grok_default_is_its_top(self):
        data = models.parse_grok(GROK_LIST)
        self.assertEqual(data["default"], "grok-9")
        self.assertEqual([m["id"] for m in data["models"]], ["grok-9", "grok-9-fast", "grok-8"])

    def test_cursor_default_is_auto(self):
        data = models.parse_cursor(CURSOR_LIST)
        self.assertEqual(data["default"], "auto")
        self.assertEqual(len(data["models"]), 4)

    def test_codex_list_is_in_priority_order_without_hidden_models(self):
        data = models.parse_codex_cache(codex_cache(("b", "list", ["low"]), ("hidden", "hide", []),
                                                    ("c", "list", ["low", "high"])))
        self.assertEqual([m["id"] for m in data["models"]], ["b", "c"])
        self.assertEqual(data["top"], "b")
        self.assertEqual(data["models"][1]["efforts"], ["low", "high"])

    def test_claude_reply_names_the_model_of_the_family_asked_for(self):
        reply = json.dumps({"result": "OK", "modelUsage": {"claude-haiku-9": {}, "claude-opus-9-1[1m]": {}}})
        self.assertEqual(models.parse_claude_reply(reply, "opus"), "claude-opus-9-1")

    def test_claude_error_reply_raises(self):
        with self.assertRaises(ValueError):
            models.parse_claude_reply(json.dumps({"is_error": True, "result": "bad model"}), "opus")

    def test_scheduled_reads_and_forced_refresh_do_not_prompt_claude(self):
        with mock.patch.dict(models.READERS, {"claude": mock.Mock()}) as readers:
            for force in (False, True):
                self.assertEqual(models.refresh(self.cfg, only=["primary"], force=force), {})
            readers["claude"].assert_not_called()

    def test_explicit_claude_probe_does_not_guess_future_versions(self):
        response = mock.Mock(returncode=0, stdout=json.dumps(dict(loggedIn=True, authMethod="claude.ai",
                                                                 email="user@example.com")))
        with mock.patch.object(models.shutil, "which", return_value="claude"), \
                mock.patch.object(models.subprocess, "run", return_value=response), \
                mock.patch.object(models, "claude_probe", return_value="claude-fable-5-1") as probe:
            result = models.refresh(self.cfg, only=["primary"], probe_claude=True)
        self.assertEqual(result["primary"]["default"], "claude-fable-5-1")
        self.assertEqual(probe.call_count, len(models.CLAUDE_ALIASES) + 1)
        self.assertNotIn("claude-fable-5-2", [c.args[-1] for c in probe.call_args_list])

    def test_even_explicit_probes_require_a_matching_subscription(self):
        response = mock.Mock(returncode=0, stdout=json.dumps(dict(loggedIn=True, authMethod="claude.ai",
                                                                 email="different@example.com")))
        with mock.patch.object(models.shutil, "which", return_value="claude"), \
                mock.patch.object(models.subprocess, "run", return_value=response), \
                mock.patch.object(models, "claude_probe") as probe:
            result = models.refresh(self.cfg, only=["primary"], probe_claude=True)
        self.assertIn("No test prompt sent", result["primary"]["error"])
        probe.assert_not_called()


class FindingTests(Base):
    def test_a_retired_antigravity_model_needs_fixing_with_a_same_level_switch(self):
        self.save("agy", **models.parse_agy(AGY_LIST))
        item = self.found("Antigravity")[0]
        self.assertEqual((item["level"], item["code"]), ("fix", "model-gone"))
        self.assertIn("gemini-4-argon-high", item["what"])
        self.assertIn("gemini-4-neon-high", item["buttons"][0]["command"])
        self.assertIn("--set agy gemini-4-neon-high", item["buttons"][0]["command"])

    def test_a_retired_model_is_a_fix_in_the_health_report(self):
        self.save("agy", **models.parse_agy(AGY_LIST))
        found = [f for f in health.findings(self.cfg, self.now, deep=False) if f["who"] == "Antigravity"]
        self.assertEqual(found[0]["level"], health.FIX)
        self.assertNotIn("Antigravity", health.healthy_labels(self.cfg, found))

    def test_list_order_does_not_imply_another_family_is_newer(self):
        self.cfg["accounts"]["agy"]["model"] = "gemini-4-hydrogen-high"
        self.save("agy", **models.parse_agy(AGY_LIST))
        self.assertEqual(self.found("Antigravity"), [])

    def test_never_advise_a_missing_or_unrelated_claude_upgrade(self):
        for latest in ("invalid", "claude-opus-20", "claude-sonnet-9"):
            data = {"newest": {"opus": latest}, "models": [{"id": "claude-sonnet-9"}]}
            self.assertIsNone(models.newer("claude", data, "claude-opus-4"))

    def test_recent_lists_stop_invalid_runs_but_an_old_list_is_not_a_veto(self):
        import argparse
        import second_wind as sw
        for role, kind in (("agy", "antigravity"), ("grok", "grok"), ("cursor", "cursor")):
            args = argparse.Namespace(model="not-listed", effort=None)
            profile = {"_role": role, "kind": kind}
            self.save(role, models=[{"id": "live"}])
            with self.assertRaisesRegex(sw.WindError, "recent list"):
                sw.model_choice(profile, args)
            self.save(role, models=[{"id": "live"}], fetched_at=10)
            self.assertEqual(sw.model_choice(profile, args)[0], "not-listed")

    def test_the_top_model_is_fine(self):
        self.cfg["accounts"]["agy"]["model"] = "gemini-4-neon-high"
        self.save("agy", **models.parse_agy(AGY_LIST))
        self.assertEqual(self.found("Antigravity"), [])

    def test_codex_on_its_own_default_is_fine(self):
        self.save_codex(("gpt-b", "list", ["low", "high"]), ("gpt-a", "list", ["low"]))
        self.assertEqual(self.found("Codex"), [])

    def test_a_codex_model_pinned_in_the_clients_own_file_says_where_and_has_no_button(self):
        self.save_codex(("gpt-b", "list", ["low", "high"]))
        (self.codex_home / "config.toml").write_text('model = "gpt-gone"\n')
        item = self.found("Codex")[0]
        self.assertEqual(item["code"], "model-gone")
        self.assertIn("config.toml", item["what"])
        self.assertNotIn("buttons", item)

    def test_a_thinking_level_the_model_does_not_take_needs_fixing(self):
        self.save_codex(("gpt-b", "list", ["low", "high"]))
        (self.codex_home / "config.toml").write_text('model = "gpt-b"\nmodel_reasoning_effort = "ultra"\n')
        item = self.found("Codex")[0]
        self.assertEqual((item["level"], item["code"]), ("fix", "effort-unsupported"))
        self.assertIn("low, high", item["what"])

    def test_a_thinking_level_in_our_config_has_a_switch_button(self):
        self.cfg["accounts"]["agy"].update(model="gemini-4-neon-high", effort="max")
        self.save("agy", **models.parse_agy(AGY_LIST))
        item = self.found("Antigravity")[0]
        self.assertEqual(item["code"], "effort-unsupported")
        self.assertIn("--set agy gemini-4-neon-high --effort high", item["buttons"][0]["command"])

    def test_claude_default_behind_the_newest_of_its_family_is_a_note_with_a_switch(self):
        self.save("primary", models=[{"id": "claude-fable-5-1"}, {"id": "claude-fable-5-2"}],
                  top="claude-fable-5-2", default="claude-fable-5-1",
                  aliases={"fable": "claude-fable-5-1"}, newest={"fable": "claude-fable-5-2"}, pins={})
        item = self.found("Work Claude")[0]
        self.assertEqual((item["level"], item["code"]), ("note", "model-newer"))
        self.assertIn("--set primary claude-fable-5-2", item["buttons"][0]["command"])

    def test_a_claude_model_the_client_does_not_recognise_needs_fixing(self):
        (self.claude_home / "settings.json").write_text(json.dumps({"model": "claude-opus-1"}))
        self.save("primary", models=[{"id": "claude-opus-9"}], top="claude-opus-9",
                  aliases={"opus": "claude-opus-9"}, newest={"opus": "claude-opus-9"},
                  pins={"claude-opus-1": {"ok": False, "answered": None,
                                          "error": "[claude-code:unrecognized_model] x"}})
        item = self.found("Work Claude")[0]
        self.assertEqual(item["code"], "model-gone")
        self.assertIn("settings.json", item["what"])

    def test_a_recent_failed_read_is_quiet_and_an_old_one_is_a_note(self):
        self.save("grok", models=[{"id": "grok-9"}], top="grok-9", default="grok-9",
                  error="offline", fetched_at=int(self.now) - 600)
        self.assertEqual(self.found("Grok"), [])
        self.save("grok", models=[{"id": "grok-9"}], top="grok-9", default="grok-9",
                  error="offline", fetched_at=int(self.now) - 2 * 86400)
        self.assertEqual(self.found("Grok")[0]["code"], "model-list")

    def test_no_list_yet_says_nothing(self):
        self.assertEqual(self.found(), [])


class ReviewFixTests(Base):
    def test_old_client_errors_do_not_reprint_sessions_or_recommend_switches(self):
        payload = 'no Claude model answered: default: {"session_id":"PRIVATE","usage":{}}'
        self.save("primary", models=[{"id": "claude-opus-5-5"}, {"id": "claude-opus-5-6"}],
                  error=payload, default="claude-opus-5-5", newest={"opus": "claude-opus-5-6"},
                  fetched_at=int(self.now - 4 * 86400))
        findings = self.found("Work Claude")
        self.assertEqual([item["code"] for item in findings], ["model-list"])
        row = next(r for r in models.summary_rows(self.cfg) if r["name"] == "primary")
        self.assertTrue(row["historical"])
        self.assertEqual(row["model"], "client default")
        self.assertNotIn("PRIVATE", json.dumps([findings, row]))
        self.assertIn("sign-in", findings[0]["what"])
        self.assertEqual(swlib.live_model_menu("primary"), [])

    def test_probe_only_reports_the_model_refusal_and_drops_client_payload(self):
        def probe(*args):
            text = '[claude-code:unrecognized_model] ' if args[-1] == "opus" else ""
            raise ValueError(text + '{"session_id":"PRIVATE"}')
        with mock.patch.object(models, "claude_probe", side_effect=probe):
            answers, errors = models._probe_all("claude", {}, str(self.home), ["opus", "haiku"])
        self.assertEqual(answers, {})
        self.assertNotIn("PRIVATE", json.dumps(errors))
        self.assertFalse(models.offered("claude", {"alias_errors": errors}, "opus"))
        self.assertIsNone(models.offered("claude", {"alias_errors": errors}, "haiku"))

    def test_no_raw_client_json_in_the_model_cache_after_a_failure(self):
        with mock.patch.dict(models.READERS, {"grok": mock.Mock(
                side_effect=ValueError('{"session_id":"PRIVATE", "usage":4}'))}):
            record = models.refresh_one("grok", "grok", {}, self.cfg, str(self.home))
        self.assertNotIn("PRIVATE", Path(swlib.models_path("grok")).read_text())
        self.assertIn("sign-in", record["error"])

    def test_a_cli_probe_is_not_a_native_picker_promise(self):
        for age in (300, 86401):
            self.save("primary", models=[{"id": "claude-opus-5-5"}, {"id": "claude-opus-5-6"}],
                      default="claude-opus-5-5", newest={"opus": "claude-opus-5-6"},
                      fetched_at=int(self.now - age))
            findings = self.found("Work Claude")
            if age == 300:
                self.assertIn("CLI probe", findings[0]["what"])
                self.assertIn("picker", findings[0]["what"])
                self.assertIn("models primary --refresh", findings[0]["fix"])
            else:
                self.assertFalse(findings)

    def test_old_lists_remain_readable_without_overriding_a_current_selection(self):
        self.save("codex", models=[{"id": "gpt-old"}], default="gpt-old", fetched_at=123456)
        self.assertEqual(swlib.live_model_menu("codex"), [])
        self.assertEqual(models.load("codex")["default"], "gpt-old")
        models.set_model(str(self.home / "config.json"), "codex", "gpt-new")
        row = next(r for r in models.summary_rows(swlib.load_config()) if r["name"] == "codex")
        self.assertTrue(row["historical"])
        self.assertEqual(row["model"], "gpt-new")
        self.assertIsNone(row["default"])

    def test_reset_removes_only_our_overrides_and_leaves_client_settings_alone(self):
        self.cfg["codex"].update(model="gpt-a", effort="medium")
        self.write_cfg()
        settings = self.codex_home / "config.toml"
        settings.write_text('model = "gpt-b"\nmodel_reasoning_effort = "high"\n')
        before = settings.read_bytes()
        models.set_model(swlib.config_path(), "codex", None)
        after = swlib.load_config()
        self.assertNotIn("model", after["codex"])
        self.assertNotIn("effort", after["codex"])
        self.assertEqual(settings.read_bytes(), before)
        by_name = {row["name"]: row for row in models.summary_rows(after)}
        self.assertEqual((by_name["codex"]["model"], by_name["codex"]["effort"]), ("gpt-b", "high"))
        self.assertFalse(by_name["codex"]["pinned"])

    def test_malformed_model_cache_never_drives_recommendations_or_crashes(self):
        for bad in (dict(models=[{}]), dict(models=17), dict(models=[dict(id="bad", efforts=[3])]),
                    dict(fetched_at="bad"), dict(fetched_at="nan"), dict(fetched_at=1e90),
                    dict(pins={"opus": 2}), dict(pins={"opus": {"ok": True, "error": []}}),
                    dict(models=[dict(id="one", default_effort={})]), dict(newest={"opus": []}),
                    dict(alias_errors={"haiku": 1})):
            self.save("codex", **bad)
            row = next(row for row in models.summary_rows(self.cfg) if row["name"] == "codex")
            self.assertEqual(row["count"], 0)
            self.assertIn("Unreadable model cache", row["error"])

    def test_explicit_refresh_reports_lock_and_older_fallback(self):
        with models.Lock() as held:
            self.assertTrue(held)
            with self.assertRaisesRegex(ValueError, "Another model refresh"):
                models.refresh(self.cfg, require_lock=True)
        self.save("codex", source="app-server", models=[dict(id="verified")], default="verified")
        fallback = dict(models=[dict(id="older")], source="local cache", fetched_at=int(self.now) - 600)
        with mock.patch.object(models, "query_codex", return_value=fallback):
            row = models.refresh_one("codex", "codex", {}, self.cfg, str(self.home), live_codex=True)
        self.assertIn("No fresh Codex list", row["error"])
        self.assertEqual(row["default"], "verified")
        self.assertEqual(row["fetched_at"], int(self.now))

    def test_effective_model_can_come_from_single_quoted_toml(self):
        self.save_codex(("gpt-a", "list", ["high"]), ("gpt-b", "list", ["low"]))
        self.cfg["codex"]["effort"] = "low"
        (self.codex_home / "config.toml").write_text("model = 'gpt-b'\nmodel_reasoning_effort = 'high'\n")
        self.assertEqual(self.found("Codex"), [])
        row = next(r for r in models.summary_rows(self.cfg) if r["name"] == "codex")
        self.assertEqual((row["model"], row["effort"]), ("gpt-b", "low"))

    def test_set_checks_the_inherited_level_before_writing(self):
        self.save_codex(("gpt-a", "list", ["high"]), ("gpt-b", "list", ["low"]))
        self.cfg["codex"].update(model="gpt-a", effort="high")
        self.write_cfg()
        with self.assertRaisesRegex(SystemExit, "does not take"):
            models.set_model(swlib.config_path(), "codex", "gpt-b")
        self.assertEqual(swlib.load_config()["codex"]["model"], "gpt-a")
        models.set_model(swlib.config_path(), "codex", "gpt-b", "low")
        self.assertEqual(swlib.load_config()["codex"]["effort"], "low")

    def test_a_model_key_inside_a_toml_table_is_not_the_clients_model(self):
        self.save_codex(("gpt-b", "list", ["low"]))
        (self.codex_home / "config.toml").write_text('[mcp_servers.docs.env]\nmodel = "gpt-gone"\n')
        self.assertEqual(self.found("Codex"), [])

    def test_effort_is_checked_against_the_model_that_runs(self):
        self.save_codex(("gpt-a", "list", ["high"]), ("gpt-b", "list", ["medium"]))
        (self.codex_home / "config.toml").write_text('model = "gpt-b"\nmodel_reasoning_effort = "high"\n')
        self.assertEqual(self.found("Codex")[0]["code"], "effort-unsupported")

    def test_a_codex_only_setup_never_probes_claude(self):
        del self.cfg["primary"]
        self.assertNotIn("primary", [name for name, _, _ in models.accounts(self.cfg)])

    def test_a_named_codex_account_is_checked(self):
        other = self.home / "other-codex"
        other.mkdir()
        (other / "models_cache.json").write_text(json.dumps(codex_cache(("gpt-b", "list", ["low"]))))
        self.cfg["accounts"]["team"] = {"kind": "codex", "label": "Team", "config_dir": str(other),
                                        "model": "gpt-gone"}
        models.refresh_one("team", "codex", self.cfg["accounts"]["team"], self.cfg, str(self.home))
        self.assertEqual(self.found("Team")[0]["code"], "model-gone")

    def test_an_old_codex_list_is_reported_with_its_own_date(self):
        old = codex_cache(("gpt-b", "list", ["low"]))
        old["fetched_at"] = "2025-01-01T00:00:00Z"
        (self.codex_home / "models_cache.json").write_text(json.dumps(old))
        record = models.refresh_one("codex", "codex", self.cfg["codex"], self.cfg, str(self.home))
        self.assertLess(record["fetched_at"], self.now - 300 * 86400)
        self.assertIn("model-list-old", [f["code"] for f in self.found("Codex")])

    def test_a_pinned_alias_the_client_does_not_know_needs_fixing(self):
        (self.claude_home / "settings.json").write_text(json.dumps({"model": "fable"}))
        self.save("primary", models=[{"id": "claude-sonnet-9"}], top="claude-sonnet-9",
                  aliases={"sonnet": "claude-sonnet-9"}, newest={}, pins={},
                  alias_errors={"fable": "[claude-code:unrecognized_model] fable"})
        self.assertEqual(self.found("Work Claude")[0]["code"], "model-gone")

    def test_a_dated_claude_id_is_a_version(self):
        self.assertEqual(models.claude_version("claude-haiku-4-5-20251001"), ("haiku", (4, 5)))

    def test_probes_clear_every_key_that_could_bill_another_account(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_USE_BEDROCK": "1",
                                          "ANTHROPIC_AUTH_TOKEN": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x"}):
            env = models.clean_env("claude", self.cfg["primary"])
        for key in ("CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"):
            self.assertNotIn(key, env)

    def test_a_second_refresh_while_one_runs_does_nothing(self):
        with models.Lock() as held:
            self.assertTrue(held)
            self.assertEqual(models.refresh(self.cfg, force=True, cwd=str(self.home)), {})

    def test_set_refuses_a_thinking_level_the_model_does_not_take(self):
        self.save("agy", **models.parse_agy(AGY_LIST))
        with self.assertRaises(SystemExit):
            models.set_model(swlib.config_path(), "agy", "gemini-4-hydrogen-high", "xhigh")

    def test_a_codex_top_without_high_or_medium_still_gets_a_row(self):
        self.save_codex(("gpt-only", "list", ["low"]))
        self.assertEqual([r["text"] for r in swlib.model_menu("codex", self.cfg)], ["gpt-only low"])


class PickerTests(Base):
    def test_codex_picker_comes_from_the_accounts_own_list(self):
        self.save_codex(("gpt-new", "list", ["low", "medium", "high"]), ("gpt-next", "list", ["high"]))
        self.assertEqual([r["text"] for r in swlib.model_menu("codex", self.cfg)],
                         ["gpt-new high", "gpt-new medium", "gpt-next high"])

    def test_a_free_account_is_only_offered_what_it_has(self):
        self.save_codex(("gpt-luna", "list", ["low", "medium"]))
        self.assertEqual([r["text"] for r in swlib.model_menu("codex", self.cfg)],
                         ["gpt-luna medium"])

    def test_claude_picker_uses_the_newest_that_answered_not_the_alias(self):
        self.save("secondary", aliases={"fable": "claude-fable-5-1", "opus": "claude-opus-5-5"},
                  newest={"fable": "claude-fable-5-2", "opus": "claude-opus-5-5"})
        rows = swlib.model_menu("secondary", self.cfg)
        self.assertEqual(rows[0]["model"], "claude-fable-5-2")

    def test_picker_models_in_the_config_still_win(self):
        self.save_codex(("gpt-new", "list", ["high"]))
        self.cfg["picker"] = {"models": {"codex": ["gpt-mine/low"]}}
        self.assertEqual([r["text"] for r in swlib.model_menu("codex", self.cfg)], ["gpt-mine low"])

    def test_without_a_list_the_built_in_presets_remain(self):
        self.assertEqual(swlib.model_menu("codex", self.cfg),
                         [swlib.parse_model_entry(e) for e in swlib.PICKER_MODELS["codex"]])


class RefreshAndSetTests(Base):
    def test_a_failed_read_keeps_the_last_good_list(self):
        self.save("grok", models=[{"id": "grok-9"}], top="grok-9", default="grok-9")
        with mock.patch.dict(models.READERS, {"grok": mock.Mock(side_effect=ValueError("offline"))}):
            record = models.refresh_one("grok", "grok", {}, self.cfg, str(self.home), self.now + 10)
        self.assertEqual(record["error"], "offline")
        self.assertEqual(record["top"], "grok-9")
        self.assertEqual(record["fetched_at"], int(self.now))

    def test_a_list_read_within_the_hour_is_not_read_again(self):
        self.save("grok", models=[{"id": "grok-9"}])
        self.assertFalse(models.due("grok", "grok", self.now + 60, False))
        self.assertTrue(models.due("grok", "grok", self.now + 3700, False))
        self.assertTrue(models.due("grok", "grok", self.now + 60, True))

    def test_set_changes_our_config_after_a_backup(self):
        self.save("agy", **models.parse_agy(AGY_LIST))
        message = models.set_model(swlib.config_path(), "agy", "gemini-4-neon-high")
        self.assertIn("gemini-4-neon-high", message)
        saved = json.loads((self.home / "config.json").read_text())
        self.assertEqual(saved["accounts"]["agy"]["model"], "gemini-4-neon-high")
        self.assertTrue(list(self.home.glob("config.json.second-wind-*")))

    def test_set_refuses_a_model_not_on_the_list(self):
        self.save("agy", **models.parse_agy(AGY_LIST))
        with self.assertRaises(SystemExit):
            models.set_model(swlib.config_path(), "agy", "gemini-4-argon-high")

    def test_the_scheduled_refresh_has_the_model_reader(self):
        self.assertIn("models.py", swlib.RUNTIME_FILES)
        self.assertIn('models.py" --refresh', (SCRIPTS / "usage-refresh.sh").read_text())


if __name__ == "__main__":
    unittest.main()
