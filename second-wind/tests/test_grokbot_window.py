"""Desktop Grok Bot diagnostics with synthetic controls, no app or API."""

import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import grokbot_window as desktop
import muse_window
import second_wind as sw


def node(role="AXGroup", label="", *children, sub="", value=""):
    result = muse_window.Node(role, desc=label, sub=sub, value=value)
    result.children = list(children)
    return result


class DesktopDoctor(unittest.TestCase):
    def setUp(self):
        self.name = node("AXStaticText", value="Assistant")
        self.heading = node("AXHeading", "Assistant",
                            node("AXButton", "View conversation details", node("AXGroup", "", self.name)))
        header = node("AXGroup", "", self.heading, sub="AXSectionHeader")
        self.log = node(sub="AXApplicationLog")
        self.box = node("AXTextArea", "Prompt", value="\n")
        self.form = node("AXGroup", "", self.box, node("AXPopUpButton", "Composer actions"),
                         node("AXButton", "Start voice chat"), sub="AXLandmarkForm")
        self.group = node("AXGroup", "", self.form)
        self.main = node("AXGroup", "Assistant", header, self.log, self.group, sub="AXLandmarkMain")
        self.root = node("AXApplication", "", node("AXWebArea", "Grok Bot", self.main))
        self.notice = node("AXGroup", "Weekly usage limit reached",
                           node("AXStaticText", value="Resets Thu, Dec 24 at 11:47 PM. Private details"),
                           sub="AXApplicationStatus")

    def inspect(self, expected="Assistant"):
        return desktop.inspect_chat(self.root, expected)

    def test_app_can_say_visible_but_cannot_verify_identity(self):
        self.assertEqual(self.inspect()[0], "VISIBLE")
        self.assertEqual(self.inspect("Another")[0], "BLOCKED")
        self.name.value = "Different"
        self.assertEqual(self.inspect()[0], "BLOCKED")

    def test_only_the_app_notice_can_report_a_limit(self):
        self.log.children.append(self.notice)
        self.assertEqual(self.inspect()[0], "VISIBLE")
        self.group.children.insert(0, self.notice)
        state, detail = self.inspect()
        self.assertEqual(state, "LIMIT")
        self.assertIn("Thu, Dec 24 at 11:47 PM", detail)
        self.assertNotIn("Private", detail)
        self.notice.children[0].value = "Resets user@example.com."
        self.assertNotIn("example", self.inspect()[1])
        self.assertNotIn("Resets", self.inspect()[1])

    def test_nonempty_whitespace_or_text_is_protected(self):
        for text in (" ", "\n\n", "Private notes", "\u200b"):
            self.box.value = text
            state, detail = self.inspect()
            self.assertEqual(state, "BLOCKED")
            self.assertIn("Draft protected", detail)
            self.assertNotIn("Private", detail)
        self.group.children.append(self.notice)
        self.assertEqual(self.inspect()[0], "LIMIT")
        self.assertIn("Draft protected", self.inspect()[1])

    def nested_composer(self, *notices):
        # After a restart the log and composer can share an extra wrapper.
        composer = node("AXGroup", "", *notices, node("AXGroup", "", self.form))
        self.main.children[1:] = [node("AXGroup", "", node("AXGroup", "", self.log), composer)]
        return composer

    def test_nested_composer_reports_the_limit_and_protects_the_draft(self):
        self.nested_composer(self.notice)
        self.box.value = "My unsent text"
        state, detail = self.inspect()
        self.assertEqual(state, "LIMIT")
        self.assertIn("Thu, Dec 24 at 11:47 PM", detail)
        self.assertIn("Draft protected", detail)
        self.assertNotIn("Private", detail)
        self.assertNotIn(self.box.value, detail)

    def test_nested_notice_does_not_use_the_log_sidebar_or_draft(self):
        composer = self.nested_composer()
        self.log.children.append(self.notice)
        composer.children.append(node("AXGroup", "", self.notice))
        self.form.children.append(self.notice)
        self.assertEqual(self.inspect()[0], "VISIBLE")
        self.box.value = self.notice.label
        self.assertEqual(self.inspect()[0], "BLOCKED")

    def test_an_unknown_notice_beside_the_nested_composer_blocks_the_check(self):
        self.nested_composer(node("AXGroup", "Private action", sub="AXApplicationAlert"))
        state, detail = self.inspect()
        self.assertEqual(state, "BLOCKED")
        self.assertNotIn("Private", detail)

    def test_a_form_inside_an_unrecognised_region_is_never_ready(self):
        composer = self.nested_composer(self.notice)
        composer.sub = "AXLandmarkComplementary"
        self.assertEqual(self.inspect()[0], "BLOCKED")

    def test_only_a_reset_button_inside_the_limit_banner_is_reported(self):
        self.group.children.append(self.notice)
        self.log.children.append(node("AXButton", "Use reset"))
        self.assertNotIn("offers a usage reset", self.inspect()[1])
        self.notice.children.append(node("AXButton", "Use Reset"))
        self.assertIn("offers a usage reset", self.inspect()[1])
        self.assertEqual(self.inspect()[0], "LIMIT")

    def test_unfamiliar_notice_active_task_or_approval_is_never_ready(self):
        for control in (node("AXButton", "Allow"), node("AXButton", "Stop"), node("AXSheet"),
                        node("AXMenuItem"), node(sub="AXApplicationStatus"), node(sub="AXDialog")):
            self.group.children.append(control)
            self.assertEqual(self.inspect()[0], "BLOCKED")
            self.group.children.pop()

    def test_ambiguous_windows_or_missing_controls_are_blocked(self):
        for duplicate in (node("AXWebArea", "Grok Bot"), node(sub="AXApplicationLog"),
                          node("AXTextArea", "Prompt"), node(sub="AXLandmarkForm")):
            self.group.children.append(duplicate)
            self.assertEqual(self.inspect()[0], "BLOCKED")
            self.group.children.pop()
        self.form.children = []
        self.assertEqual(self.inspect()[0], "BLOCKED")

    def test_no_legacy_profile_required_and_no_message_controls_touched(self):
        self.group.children.append(self.notice)
        output = io.StringIO()
        with mock.patch.object(desktop, "Mac") as mac, mock.patch.object(sw, "load_config") as load, \
                mock.patch.object(sw, "GrokBot") as api, contextlib.redirect_stdout(output):
            backend = mac.return_value
            backend.tree.return_value = self.root
            args = sw.parser().parse_args(["grokbot", "doctor", "--desktop", "--bot", "Assistant"])
            self.assertEqual(args.handler(args), 3)
            load.assert_not_called()
            api.assert_not_called()
            mac.assert_called_once_with("com.anysphere.sand")
            self.assertEqual(backend.method_calls, [
                mock.call.prepare(launch=False), mock.call.enable_electron_tree(),
                mock.call.tree(skip_contents=("AXApplicationLog", "AXLandmarkComplementary"))])
        self.assertIn("LIMIT", output.getvalue())
        self.assertNotIn("Private", output.getvalue())

    def test_unavailable_desktop_or_unexpected_option_cannot_send(self):
        output = io.StringIO()
        with mock.patch.object(desktop, "Mac") as mac, contextlib.redirect_stdout(output):
            backend = mac.return_value
            backend.prepare.side_effect = muse_window.NotSent("open Muse")
            self.assertEqual(desktop.doctor("Assistant"), 3)
            backend.tree.assert_not_called()
            self.assertIn("open Grok Bot", output.getvalue())
        for verb in ("draft", "drop", "read", "setup", "interrupt", "check"):
            args = sw.parser().parse_args(["grokbot", verb, "--desktop"])
            with self.assertRaises(sw.WindError):
                args.handler(args)

    def test_late_tree_gets_one_more_read_only(self):
        with mock.patch.object(desktop, "Mac") as mac, mock.patch.object(desktop.time, "sleep"), \
                contextlib.redirect_stdout(io.StringIO()):
            backend = mac.return_value
            backend.tree.side_effect = [node("AXApplication"), self.root]
            self.assertEqual(desktop.doctor("Assistant"), 0)
            self.assertEqual(backend.tree.call_count, 2)
            backend.press.assert_not_called()
            backend.set_value.assert_not_called()


if __name__ == "__main__":
    unittest.main()
