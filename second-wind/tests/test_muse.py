"""The Muse window bridge, against a stand-in for the app. No Muse, no Mac."""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import muse
import muse_window as mw
import second_wind as sw

FIXTURE = Path(__file__).parent / 'fixtures' / 'muse' / 'muse-17.1-side-chat.txt'


def node(role, desc='', title='', value='', sub='', ref=None, children=()):
    made = mw.Node(role, sub, desc, title, value, '', '', ref)
    made.children = list(children)
    return made


class FakeApp:
    """Keeps chats the way the app does and draws the tree the app draws."""

    def __init__(self):
        self.chats = [{'name': '', 'messages': [('assistant', 'Earlier talk.')]},
                      {'name': 'Boat repair', 'messages': [('user', 'old'), ('assistant', 'older')]}]
        self.current, self.draft, self.busy = 0, '', False
        self.plan = ['busy', ('say', 'PONG'), 'idle']
        self.pending, self.actions = [], []
        self.used = self.approval = False
        self.accept_text = self.focus_works = True
        self.dialog, self.focused, self.assistant = None, None, 'Juniper'
        self.unread_note = self.closed = False
        self.allow_word = 'Allow for this task'

    # what the bridge may call
    def prepare(self, launch=True):
        return False

    def in_use(self):
        return self.used

    def reopen(self):
        self.actions.append(('reopen', ''))
        self.closed = False

    def press(self, pressed):
        self.actions.append(('press', pressed.label))
        if pressed.label == 'New side chat':
            self.chats.append({'name': '', 'messages': []})
            self.current, self.draft = len(self.chats) - 1, ''
        elif pressed.label.startswith('Main chat'):
            self.current = 0
        elif pressed.label == 'Send' and self.draft:
            chat = self.chats[self.current]
            chat['messages'].append(('user', self.draft))
            if self.current and not chat['name']:
                chat['name'] = 'Job %d' % self.current
            self.draft, self.pending = '', list(self.plan)

    def set_value(self, target, text):
        self.actions.append(('type', text))
        if self.accept_text:
            self.draft = text

    def focus(self, row):
        self.actions.append(('focus', row.title))
        if self.focus_works:
            self.focused = row.ref

    def has_focus(self, row):
        return row.ref == self.focused

    def press_return(self):
        self.actions.append(('return', self.focused))
        if self.focused is not None:
            self.current = self.focused

    # the screen
    def tree(self, *, retry_interrupted=False):
        if self.closed:
            return node('AXApplication', title='Muse', children=[node('AXMenuBar')])
        if self.pending:
            step = self.pending.pop(0)
            if step == 'busy':
                self.busy = True
            elif step == 'idle':
                self.busy = False
            elif step == 'approval':
                self.approval = True
            elif step == 'retry':
                self.busy = False
                self.chats[self.current]['retry'] = True
            elif step == 'panel':
                # The newer form: a panel beside the chat, which also takes
                # the window back to the main chat and hides the name.
                self.approval, self.allow_word, self.current, self.panel = True, 'Allow', 0, True
            elif step == 'leave':
                self.current = 0
            else:
                self.sender['messages'].append(('assistant', step[1]))
        chat = self.chats[self.current]
        rows = [node('AXButton', title='Main chat' + (' Unread updates' if self.unread_note else '')),
                node('AXHeading', title='Side chats', children=[node('AXButton', title='Side chats')]),
                node('AXButton', desc='New side chat', title='New side chat')]
        for index, other in enumerate(self.chats[1:], 1):
            if other['name']:
                rows.append(node('AXButton', title=other['name'] + (' Unread updates 1m' if self.unread_note else ''),
                                 ref=index))
        if getattr(self, 'loading', False):
            rows = [node('AXPopUpButton', title='Side chat options'),
                    node('AXGroup', sub='AXEmptyGroup', desc='Loading side chats')]
        drawn = []
        for who, text in chat['messages']:
            if who == 'user':
                drawn.append(node('AXGroup', children=[node('AXStaticText', value='You:'),
                                                       node('AXGroup', children=[node('AXStaticText', value=text)])]))
            else:
                drawn.append(node('AXGroup', children=[node('AXGroup', children=[node('AXGroup', children=[
                    node('AXStaticText', value=text)])])]))
        if chat.get('retry'):
            drawn.append(node('AXGroup', children=[node('AXGroup', children=[
                node('AXStaticText', value='Private app notice'), node('AXButton', title='Try again')])]))
        if self.approval:
            drawn.append(node('AXGroup', children=[node('AXGroup', children=[
                node('AXStaticText', value='May I write the file?'),
                node('AXButton', title=self.allow_word), node('AXButton', title='Always allow'),
                node('AXButton', title='Deny')])]))
        label = 'Message in ' + chat['name'] if self.current and chat['name'] else 'Message'
        foot = [node('AXTextArea', desc=label, title=label, value=self.draft)]
        if not getattr(self, 'panel', False):
            foot.append(node('AXButton', desc=self.assistant, title=self.assistant))
        if self.draft:
            foot.append(node('AXButton', desc='Send', title='Send'))
        if self.busy:
            foot.append(node('AXButton', desc='Stop', title='Stop'))
        page = [node('AXGroup', desc='Side chats', children=rows),
                node('AXGroup', desc='Chat thread', children=[node('AXGroup', desc='Chat messages', children=drawn)]),
                node('AXGroup', children=foot)]
        if self.dialog:
            page.append(node('AXGroup', desc=self.dialog, sub='AXApplicationDialog'))
        return node('AXApplication', title='Muse', children=[node('AXWindow', children=[
            node('AXWebArea', desc='Page', children=page)])])

    @property
    def sender(self):
        return next(chat for chat in reversed(self.chats) if any(who == 'user' for who, _ in chat['messages'][-9:])
                    and chat is not self.chats[1])


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 0.25
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def window(app, assistant='Juniper'):
    clock = Clock()
    return mw.Window(assistant, backend=app, sleep=clock.sleep, clock=clock)


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.root = mw.tree_from_text(FIXTURE.read_text())
        self.screen = mw.read_screen(self.root)

    def test_messages_are_read_in_order_with_who_said_them(self):
        self.assertEqual([who for who, _ in self.screen.messages],
                         ['user', 'assistant', 'user', 'assistant', 'assistant'])
        self.assertEqual(self.screen.messages[0][1], 'What should go in the north bed?')
        self.assertEqual(self.screen.messages[1][1], 'Start with **broad beans**.\n\nThey cope with shade.')
        self.assertEqual(self.screen.messages[2][1], '[second-wind 0a1b2c3d]\nList two jobs for March, '
                         'then show the command at https://example.com/sow.')

    def test_muse_18_assistant_image_is_recognised_outside_the_conversation(self):
        portrait = next(n for n in self.root.walk() if n.label == 'Juniper')
        portrait.role = 'AXImage'
        messages = next(n for n in self.root.walk() if n.desc == 'Chat messages')
        messages.children.append(node('AXImage', desc='Another assistant'))
        screen = mw.read_screen(self.root)
        self.assertIn('Juniper', screen.names)
        self.assertNotIn('Another assistant', screen.names)

    def test_only_the_name_beside_the_composer_counts_in_muse_20(self):
        page = next(n for n in self.root.walk() if n.role == 'AXWebArea')
        footer = next(n for n in page.walk() if self.screen.composer in n.children)
        page.children.append(node('AXButton', title='Different'))
        footer.children.extend([node('AXButton', title='Juniper'), node('AXButton', title='Send')])
        self.assertEqual(mw.read_screen(self.root).names, {'Juniper'})
        footer.children.append(node('AXImage', title='Another name'))
        self.assertFalse(mw.read_screen(self.root).names)

    def test_a_navigation_control_cannot_impersonate_the_pinned_assistant(self):
        portrait = next(n for n in self.root.walk() if n.label == 'Juniper')
        portrait.title, portrait.desc = 'Someone else', 'Someone else'
        page = next(n for n in self.root.walk() if n.role == 'AXWebArea')
        page.children.insert(0, node('AXButton', title='Juniper'))
        self.assertEqual(mw.read_screen(self.root).names, {'Someone else'})

    def new_header(self):
        page = next(n for n in self.root.walk() if n.role == 'AXWebArea')
        log = next(n for n in page.walk() if n.desc == 'Chat messages')
        nav = next(n for n in page.walk() if n.desc == 'Side chats')
        parent = node('AXGroup', children=[nav, log, self.screen.composer])
        page.children = [parent]
        header = node('AXGroup', children=[
            node('AXStaticText', value='Juniper'), node('AXStaticText', value='Online')])
        portrait = node('AXImage', desc='Muse avatar')
        pos = next(i for i, n in enumerate(parent.children) if n.desc == 'Chat messages')
        parent.children[pos:pos] = [portrait, node('AXGroup', children=[node('AXPopUpButton')]),
                                    node('AXGroup', sub='AXEmptyGroup'), header]
        return parent, portrait, header

    def test_muse_18_generic_portrait_uses_its_own_header(self):
        self.new_header()
        self.assertEqual(mw.read_screen(self.root).names, {'Juniper'})

    def test_a_name_in_a_message_or_button_is_not_a_generic_portrait_identity(self):
        parent, _, header = self.new_header()
        header.children[0].value = 'Different'
        parent.children.append(node('AXButton', desc='Juniper'))
        log = next(n for n in parent.children if n.desc == 'Chat messages')
        log.children.append(node('AXStaticText', value='Juniper'))
        self.assertEqual(mw.read_screen(self.root).names, {'Different'})

    def test_a_duplicate_portrait_or_incomplete_header_does_not_establish_identity(self):
        parent, _, header = self.new_header()
        header.children.pop()
        self.assertEqual(mw.read_screen(self.root).names, set())
        header.children.append(node('AXStaticText', value='Online'))
        parent.children.append(node('AXImage', desc='Muse avatar'))
        self.assertEqual(mw.read_screen(self.root).names, set())

    def test_a_generic_portrait_cannot_borrow_a_header_across_a_message_list(self):
        parent, _, header = self.new_header()
        parent.children.remove(header)
        parent.children.insert(parent.children.index(self.screen.composer), header)
        self.assertEqual(mw.read_screen(self.root).names, set())

    def test_a_drawn_reply_keeps_its_list_code_link_and_offered_options(self):
        self.assertEqual(self.screen.messages[3][1], '\n\n'.join([
            'Two jobs, both quick, and a [sowing guide](https://example.com/guide).',
            '1. Dig the north bed\n2. Sow broad beans\n   - two rows',
            '```\nsow --bed north\n```',
            'FIRST\nSECOND',
            'Options offered: Plan April as well | Leave it there']))
        self.assertEqual(self.screen.messages[4][1], '[sowing guide example.com](https://example.com/guide)')

    def test_times_the_audio_player_and_message_controls_are_not_messages(self):
        said = ' '.join(text for _, text in self.screen.messages)
        for absent in ('3 Mar', '9:34', '0:00', 'Copy response', 'React', 'Copy code'):
            self.assertNotIn(absent, said)

    def test_the_chat_name_rows_and_controls_are_found(self):
        self.assertTrue(self.screen.ok)
        self.assertEqual(self.screen.chat, 'Garden plan for spring')
        self.assertEqual(self.screen.main_chat.title, 'Main chat Unread updates')
        self.assertIn('Juniper', self.screen.names)
        self.assertFalse(self.screen.busy or self.screen.approval or self.screen.draft)
        self.assertIsNone(self.screen.send)
        # A name that begins another name is still told apart.
        self.assertEqual(self.screen.row('Garden plan').title, 'Garden plan')
        self.assertTrue(self.screen.row('Garden plan for spring').title.startswith('Garden plan for spring Unread'))
        self.assertIsNone(self.screen.row('Garden'))
        self.assertIsNone(self.screen.row('Main chat'))

    def test_replies_are_those_after_the_tagged_message(self):
        self.assertEqual(len(mw.replies_after(self.screen.messages, 'second-wind 0a1b2c3d')), 2)
        self.assertIsNone(mw.replies_after(self.screen.messages, 'second-wind ffffffff'))

    def test_a_dialog_a_missing_page_and_another_page_are_not_the_chat(self):
        dialog = mw.tree_from_text(FIXTURE.read_text())
        dialog.children[0].children.append(node('AXGroup', desc='clip.mp4', sub='AXApplicationDialog'))
        self.assertIn('a dialog is open in Muse', mw.read_screen(dialog).reason)
        self.assertNotIn('clip.mp4', mw.read_screen(dialog).reason)
        sheet = mw.tree_from_text(FIXTURE.read_text())
        sheet.children[0].children.append(node('AXSheet'))
        self.assertFalse(mw.read_screen(sheet).ok)
        self.assertIn('no page', mw.read_screen(node('AXApplication', children=[node('AXWindow')])).reason)
        signin = node('AXApplication', children=[node('AXWebArea', children=[
            node('AXHeading', title='Welcome back'), node('AXButton', title='Continue')])])
        reason = mw.read_screen(signin).reason
        self.assertIn('not showing the chat', reason)
        self.assertNotIn('Welcome back', reason)

    def test_the_tree_survives_being_written_and_read(self):
        again = mw.tree_from_text(mw.tree_to_text(self.root))
        self.assertEqual(mw.read_screen(again).messages, self.screen.messages)
        odd = node('AXStaticText', value='a|b\\c\nd')
        self.assertEqual(mw.tree_from_text(mw.tree_to_text(odd)).value, 'a|b\\c\nd')

    def test_the_report_form_holds_nothing_that_was_said_or_named(self):
        report = mw.tree_to_text(self.root, redact=True)
        for private in ('north bed', 'broad beans', 'Garden plan', 'Boat repair', 'example.com', 'sow --bed',
                        'Juniper', 'Plan April', 'Phone channel'):
            self.assertNotIn(private, report)
        for kept in ('New side chat', 'Chat messages', 'AXTextArea', 'Copy code'):
            self.assertIn(kept, report)


@unittest.skipUnless(sys.platform == 'darwin', 'uses CoreFoundation, no live app')
class BatchReaderTests(unittest.TestCase):
    def test_one_batch_per_node_and_releases_previous_result(self):
        mac = mw.Mac()
        mac._load()
        self.addCleanup(mac._release)
        mac.app = 1
        self.assertEqual(mac.cf.CFArrayGetCount(mac.attributes), len(mac.ATTRIBUTES))
        # Real CF arrays and strings, with a synthetic AX provider and no
        # Accessibility grant. Simulate unavailable fields using CFNull.
        null = ctypes.c_void_p.in_dll(mac.cf, 'kCFNull').value
        def array(items):
            values = (ctypes.c_void_p * len(items))(*items)
            ref = mac.cf.CFArrayCreate(None, values, len(items), None)
            self.addCleanup(mac.cf.CFRelease, ref)
            return ref
        child = mac._name('child')
        children = array([child])
        def multiple(element, names, options, result):
            fields = [null] * len(mac.ATTRIBUTES)
            fields[0] = mac._name('AXApplication' if element == 1 else 'AXStaticText')
            if element == 1:
                fields[-1] = children
            else:
                fields[4] = mac._name('sample')
            values = (ctypes.c_void_p * len(fields))(*fields)
            result._obj.value = mac.cf.CFArrayCreate(None, values, len(fields), None)
            return 0
        with mock.patch.object(mac.ax, 'AXUIElementCopyMultipleAttributeValues', side_effect=multiple) as batch, \
                mock.patch.object(mac.ax, 'AXUIElementSetMessagingTimeout', return_value=0) as budget:
            for _ in range(3):
                self.assertEqual(mac.tree().children[0].value, 'sample')
                self.assertEqual(len(mac.owned), 2)
            self.assertEqual(batch.call_count, 6)
            self.assertEqual(budget.call_count, 6)
            self.assertTrue(all(0 < call.args[1] <= mw.AX_MESSAGE_SECONDS for call in budget.call_args_list))
        with mock.patch.object(mac.ax, 'AXUIElementCopyMultipleAttributeValues', return_value=1), \
                mock.patch.object(mac, '_copy', return_value=None) as single:
            self.assertFalse(any(mac._values(1)))
            self.assertEqual(single.call_count, len(mac.ATTRIBUTES))


class WindowReadBounds(unittest.TestCase):
    def setUp(self):
        self.driver = mw.Mac()
        self.driver.app = 1
        self.driver.ax = mock.Mock()
        self.driver.ax.AXUIElementSetMessagingTimeout.return_value = 0
        self.driver.attributes = 1
        self.driver._name = lambda key: key

    def test_invalid_or_suspended_elements_do_not_trigger_eight_more_reads(self):
        for error in (-25202, -25204, -25211):
            batch = self.driver.ax.AXUIElementCopyMultipleAttributeValues
            batch.reset_mock()
            batch.return_value = error
            with mock.patch.object(mw.time, "sleep"), self.assertRaises(mw.Unrecognised):
                self.driver.tree()
            self.assertEqual(batch.call_count, 3 if error == -25202 else 1)
            self.driver.ax.AXUIElementCopyAttributeValue.assert_not_called()
            self.assertIsNone(self.driver.scan_end)

    def test_redraw_discards_partial_snapshot_and_rereads_only_the_window(self):
        def attributes(element):
            if not seen:
                seen.append(self.driver.scan_end)
                self.driver.owned.append(31)
                mw._check_read(-25202)
            self.assertEqual(self.driver.owned, [])
            self.assertEqual(self.driver.scan_end, seen[0])
            return ["AXApplication"] + [None] * 7

        seen = []
        self.driver.cf = mock.Mock()
        self.driver._text = lambda s: s or ""
        self.driver._values = attributes
        with mock.patch.object(mw.time, "sleep") as pause:
            self.assertEqual(self.driver.tree().role, "AXApplication")
        self.driver.cf.CFRelease.assert_called_once_with(31)
        self.driver.ax.AXUIElementPerformAction.assert_not_called()
        self.driver.ax.AXUIElementSetAttributeValue.assert_not_called()
        pause.assert_called_once_with(0.10)
        self.assertIsNone(self.driver.scan_end)

    def test_read_only_inspection_can_recover_one_interrupted_accessibility_read(self):
        ends = []

        def attributes(element):
            ends.append(self.driver.scan_end)
            if len(ends) == 1:
                self.driver.owned.append(23)
                mw._check_read(-25204)
            self.assertEqual(self.driver.owned, [])
            return ["AXApplication"] + [None] * 7

        self.driver.cf = mock.Mock()
        self.driver._text = lambda s: s or ""
        self.driver._values = attributes
        with mock.patch.object(mw.time, "sleep") as pause:
            self.assertEqual(self.driver.tree(retry_interrupted=True).role, "AXApplication")
        self.assertEqual(len(ends), 2)
        self.assertEqual(ends[0], ends[1])
        self.driver.cf.CFRelease.assert_called_once_with(23)
        self.driver.ax.AXUIElementPerformAction.assert_not_called()
        self.driver.ax.AXUIElementSetAttributeValue.assert_not_called()
        pause.assert_called_once_with(0.10)
        self.assertIsNone(self.driver.scan_end)

    def test_inspection_stops_on_a_second_timeout_or_lost_permission(self):
        batch = self.driver.ax.AXUIElementCopyMultipleAttributeValues
        for error, expected in ((-25204, 2), (-25211, 1)):
            with self.subTest(error=error):
                batch.reset_mock()
                batch.return_value = error
                with mock.patch.object(mw.time, "sleep"), self.assertRaises(mw.Unrecognised):
                    self.driver.tree(retry_interrupted=True)
                self.assertEqual(batch.call_count, expected)
                self.driver.ax.AXUIElementCopyAttributeValue.assert_not_called()

    def test_interruption_near_deadline_does_not_restart_the_clock(self):
        batch = self.driver.ax.AXUIElementCopyMultipleAttributeValues
        batch.return_value = -25204
        with mock.patch.object(mw.time, "monotonic", side_effect=[0, 1, mw.AX_SNAPSHOT_SECONDS - 0.01]), \
                mock.patch.object(mw.time, "sleep") as pause, self.assertRaises(mw.InterruptedRead):
            self.driver.tree(retry_interrupted=True)
        pause.assert_not_called()
        batch.assert_called_once()

    def test_redraw_near_deadline_does_not_extend_the_read_budget(self):
        batch = self.driver.ax.AXUIElementCopyMultipleAttributeValues
        batch.return_value = -25202
        with mock.patch.object(mw.time, "monotonic", side_effect=[0, 1, mw.AX_SNAPSHOT_SECONDS - 0.01]), \
                mock.patch.object(mw.time, "sleep") as pause, self.assertRaises(mw.Redraw):
            self.driver.tree()
        pause.assert_not_called()
        batch.assert_called_once()

    def test_snapshot_budget_also_applies_to_the_single_attribute_fallback(self):
        self.driver.ax.AXUIElementCopyMultipleAttributeValues.return_value = -25208
        self.driver.ax.AXUIElementCopyAttributeValue.return_value = -25205
        with mock.patch.object(mw.time, "monotonic", side_effect=[0, 1, 2, 3, 4, 9]):
            with self.assertRaisesRegex(mw.Unrecognised, "too long"):
                self.driver.tree()
        self.assertEqual(self.driver.ax.AXUIElementCopyAttributeValue.call_count, 3)
        self.assertIsNone(self.driver.scan_end)

    def test_missing_role_and_failed_timeout_setup_stop_incomplete_snapshots(self):
        with mock.patch.object(self.driver, "_values", return_value=[None] * 8):
            with self.assertRaisesRegex(mw.Unrecognised, "incomplete"):
                self.driver.tree()
        self.driver.ax.AXUIElementSetMessagingTimeout.return_value = -25202
        with self.assertRaisesRegex(mw.Unrecognised, "verify"):
            self.driver.tree()


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.app = FakeApp()
        self.window = window(self.app)

    def test_macos_window_sharing_indicator_is_not_a_chat_dialog(self):
        app = mw.tree_from_text(FIXTURE.read_text())
        indicator = node("AXWindow", sub="AXDialog", title="Window",
                         children=[node("AXButton", title="WindowSharingSessionButton")])
        app.children.insert(0, indicator)
        self.assertTrue(mw.read_screen(app).ok)
        indicator.children[0].title = "Allow"
        self.assertFalse(mw.read_screen(app).ok)
        indicator.children[0].title = "WindowSharingSessionButton"
        indicator.children.append(node("AXButton", title="Cancel"))
        self.assertFalse(mw.read_screen(app).ok)
        indicator.children.pop()
        app.children.remove(indicator)
        app.children[0].children.append(indicator)
        self.assertFalse(mw.read_screen(app).ok)

    def test_late_draft_restore_is_preserved_before_typing(self):
        tree = self.app.tree
        snapshots = []
        def loading():
            if self.app.current == 2:
                snapshots.append(True)
                if len(snapshots) == 2:
                    self.app.draft = 'An earlier task'
            return tree()
        self.app.tree = loading
        with self.assertRaisesRegex(mw.NotSent, 'restored an unsent draft'):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions, [('press', 'New side chat')])
        self.assertEqual(self.app.draft, 'An earlier task')

    def test_main_chat_must_not_be_an_untitled_side_chat_after_navigation(self):
        tree = self.app.tree
        def still_side():
            root = tree()
            page = next(n for n in root.walk() if n.role == 'AXWebArea')
            page.children.append(node('AXButton', title='Back to main chat'))
            return root
        self.app.tree = still_side
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] x', 'second-wind aa', main=True)
        self.assertEqual(self.app.actions, [('press', 'Main chat')])

    def with_route(self, get_url):
        draw = self.app.tree

        def tree():
            root = draw()
            page = next(n for n in root.walk() if n.role == 'AXWebArea')
            page.url = get_url()
            return root

        self.app.tree = tree

    def test_muse_20_empty_main_or_existing_thread_cannot_receive_a_new_side_task(self):
        for suffix in ('/', '/thread/example'):
            app = FakeApp()
            self.app = app
            self.with_route(lambda: 'https://muse.ai' + suffix)
            with self.assertRaises(mw.NotSent):
                window(app).send('[second-wind aa] x', 'second-wind aa')
            self.assertEqual(app.actions, [('press', 'New side chat')])

    def test_muse_20_new_side_route_is_checked_up_to_the_send_button(self):
        path = ['/thread/new?view=test']
        self.with_route(lambda: 'https://muse.ai' + (path[0] if self.app.current else '/'))
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] x', 'second-wind aa',
                             sending=lambda: path.__setitem__(0, '/thread/another'))
        self.assertNotIn(('press', 'Send'), self.app.actions)
        self.assertEqual(self.app.draft, '[second-wind aa] x')

    def test_muse_20_route_cannot_disappear_on_navigation(self):
        self.with_route(lambda: '' if self.app.current else 'https://muse.ai/')
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions, [('press', 'New side chat')])

    def test_muse_20_unexpected_web_page_never_receives_the_prompt(self):
        self.with_route(lambda: 'https://example.com/thread/new?private')
        with self.assertRaisesRegex(mw.NotSent, 'recognised chat page') as caught:
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertNotIn('private', str(caught.exception))
        self.assertEqual(self.app.actions, [])

    def test_an_untitled_side_chat_is_not_restored_as_main(self):
        self.app.chats.append(dict(name='', messages=[]))
        self.app.current = 2
        self.with_route(lambda: 'https://muse.ai/thread/new')
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.window.restore()
        self.assertNotIn(('press', 'Main chat'), self.app.actions)

    def test_muse_20_new_chat_can_become_a_named_thread_after_send(self):
        def current():
            if not self.app.current:
                return 'https://muse.ai/'
            sent = self.app.chats[self.app.current]['messages']
            return 'https://muse.ai/thread/' + ('example' if sent else 'new')
        self.with_route(current)
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)
        self.assertEqual(self.window.screen().route, 'thread')
        self.assertNotIn('example', mw.tree_to_text(self.app.tree(), redact=True))

    def test_send_opens_a_side_chat_and_presses_send_only_once_the_text_is_in_the_box(self):
        marks = []
        self.window.send('[second-wind aa]\nhello', 'second-wind aa', sending=lambda: marks.append(list(self.app.actions)))
        self.assertEqual(self.app.actions, [('press', 'New side chat'), ('type', '[second-wind aa]\nhello'),
                                            ('press', 'Send')])
        self.assertEqual(marks, [self.app.actions[:2]])
        self.assertEqual(self.app.chats[0]['messages'], [('assistant', 'Earlier talk.')])
        texts, state = self.window.collect('second-wind aa', 0, self.window.clock() + 600)
        self.assertEqual((texts, state), (['PONG'], 'settled'))
        self.assertEqual(self.window.title, 'Job 2')
        self.window.restore()
        self.assertEqual(self.app.current, 0)

    def test_a_closed_window_is_asked_for_again_before_anything_else(self):
        self.app.closed = True
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions[:2], [('reopen', ''), ('press', 'New side chat')])

    def warming(self, until, after=lambda: None):
        draw = self.app.tree

        def tree():
            self.app.loading = self.window.clock.now < until
            if self.app.loading:
                self.assertEqual(self.app.actions, [])
            else:
                after()
            return draw()

        self.app.tree = tree

    def test_cold_start_waits_for_the_real_sidebar_and_sends_once(self):
        self.warming(110)
        self.app.prepare = mock.Mock(side_effect=lambda launch=True: launch)
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertGreaterEqual(self.window.clock.now, 110)
        self.assertIn(mock.call(launch=False), self.app.prepare.call_args_list)
        self.assertEqual(self.app.actions, [('press', 'New side chat'), ('type', '[second-wind aa] x'),
                                            ('press', 'Send')])

    def test_sidebar_wait_rechecks_the_mac_lock_before_using_any_control(self):
        self.warming(15)
        self.app.prepare = mock.Mock(side_effect=[False, mw.NotSent('Mac locked')])
        with self.assertRaisesRegex(mw.NotSent, 'locked'):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions, [])

    def test_loading_is_bounded_and_does_not_poll_the_full_chat_each_second(self):
        self.app.loading = True
        self.app.tree = mock.Mock(wraps=self.app.tree)
        with self.assertRaisesRegex(mw.Unrecognised, 'loading side chats'):
            self.window.ready()
        self.assertGreaterEqual(self.window.clock.now, 150)
        self.assertLess(self.window.clock.now, 153)
        self.assertLess(self.app.tree.call_count, 70)
        self.assertEqual(self.app.actions, [])

    def test_sidebar_wait_cannot_extend_an_explicit_send_deadline(self):
        self.warming(110)
        self.window.deadline = 9
        with self.assertRaises(mw.MuseError):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertLess(self.window.clock.now, 11)
        self.assertEqual(self.app.actions, [])

    def test_sidebar_wait_stops_on_a_draft_approval_or_other_assistant(self):
        for attribute, value, reason in (('draft', 'Keep this', 'draft'), ('approval', True, 'approval'),
                                         ('assistant', 'Other', 'assistant')):
            with self.subTest(attribute=attribute):
                app = FakeApp()
                app.loading = True
                setattr(app, attribute, value)
                win = window(app)
                with self.assertRaisesRegex(mw.MuseError, reason):
                    win.send('[second-wind aa] x', 'second-wind aa')
                self.assertEqual(app.actions, [])
                self.assertLess(win.clock.now, 4)

    def test_sidebar_cannot_hide_a_dialog_or_a_late_change_of_assistant(self):
        for attribute, value, reason in (('dialog', 'Sign in', 'dialog'), ('assistant', 'Other', 'assistant'),
                                         ('draft', 'Saved earlier', 'draft')):
            with self.subTest(attribute=attribute):
                self.app = FakeApp()
                self.window = window(self.app)
                self.warming(20, lambda: setattr(self.app, attribute, value))
                with self.assertRaisesRegex(mw.MuseError, reason):
                    self.window.send('[second-wind aa] x', 'second-wind aa')
                self.assertEqual(self.app.actions, [])
                self.assertLess(self.window.clock.now, 26)

    def test_even_a_brief_draft_during_startup_stops_the_send(self):
        drafts = iter(['Keep me', ''])
        self.warming(10, lambda: setattr(self.app, 'draft', next(drafts, '')))
        with self.assertRaisesRegex(mw.NotSent, 'draft'):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.app.actions, [])
        self.assertEqual(self.app.draft, 'Keep me')

    def test_agent_avatar_while_loading_is_not_an_assistant_name(self):
        self.app.loading = True
        root = self.app.tree()
        avatar = next(n for n in root.walk() if n.role == 'AXButton' and n.label == 'Juniper')
        avatar.role, avatar.title, avatar.desc = 'AXImage', '', 'Agent avatar'
        screen = mw.read_screen(root)
        self.assertTrue(screen.loading_chats)
        self.assertFalse(screen.names)

    def test_loading_marker_with_cached_controls_still_blocks_the_sidebar(self):
        root = self.app.tree()
        nav = next(n for n in root.walk() if n.desc == 'Side chats')
        nav.children.append(node('AXGroup', sub='AXEmptyGroup', desc='Loading side chats'))
        self.assertTrue(mw.read_screen(root).loading_chats)
        self.assertFalse(mw.read_screen(root).ok)
        nav.children.pop()
        self.app.chats[0]['messages'].append(('assistant', 'Loading side chats'))
        self.assertTrue(mw.read_screen(self.app.tree()).ok)

    def test_progress_is_printed_only_once_while_the_sidebar_is_loading(self):
        self.warming(60)
        terminal = io.StringIO()
        with mock.patch.object(terminal, 'isatty', return_value=True), contextlib.redirect_stderr(terminal):
            self.window.ready()
        self.assertEqual(terminal.getvalue().count('loading side chats'), 1)
        self.assertNotIn('Juniper', terminal.getvalue())

    def test_main_chat_mode_sends_in_the_main_chat(self):
        self.app.current = 1
        self.window.send('[second-wind aa] hi', 'second-wind aa', main=True)
        self.assertEqual(self.app.chats[0]['messages'][-1], ('user', '[second-wind aa] hi'))
        self.window.collect('second-wind aa', 0, self.window.clock() + 600)
        self.window.restore()
        self.assertEqual(self.app.current, 1)
        self.assertIn(('return', 1), self.app.actions)

    def test_explicit_main_selects_main_even_when_the_visible_side_chat_has_no_title(self):
        self.app.chats.append({"name": "", "messages": []})
        self.app.current = 2
        self.window.send("[second-wind aa] hi", "second-wind aa", main=True)
        self.assertEqual(self.app.actions[0], ("press", "Main chat"))
        self.assertEqual(self.app.chats[0]["messages"][-1], ("user", "[second-wind aa] hi"))
        self.assertEqual(self.app.chats[2]["messages"], [])

    def test_ambiguous_main_controls_are_never_pressed(self):
        tree = self.app.tree()
        nav = next(n for n in tree.walk() if n.desc == "Side chats")
        nav.children.insert(0, node("AXButton", title="Main chat"))
        self.assertFalse(mw.read_screen(tree).ok)
        with mock.patch.object(self.app, "tree", return_value=tree), self.assertRaises(mw.Unrecognised):
            self.window.ready()
        self.assertEqual(self.app.actions, [])

    def test_nothing_is_touched_while_a_draft_sits_in_the_box(self):
        self.app.draft = 'half a thought'
        with self.assertRaises(mw.NotSent) as caught:
            self.window.send('x', 'second-wind aa')
        self.assertIn('unsent draft', str(caught.exception))
        self.assertEqual(self.app.actions, [])
        self.assertEqual(self.app.draft, 'half a thought')

    def test_nothing_is_touched_while_the_person_is_using_muse(self):
        self.app.used = True
        with self.assertRaises(mw.NotSent) as caught:
            self.window.send('x', 'second-wind aa')
        self.assertIn('in use', str(caught.exception))
        self.assertEqual(self.app.actions, [])

    def test_another_assistant_on_screen_is_refused(self):
        self.app.assistant = 'Someone else'
        with self.assertRaises(mw.NotSent):
            self.window.send('x', 'second-wind aa')
        self.assertEqual(self.app.actions, [])

    def test_a_dialog_stops_it_before_anything_is_pressed(self):
        self.app.dialog = 'Update available'
        with self.assertRaises(mw.NotSent) as caught:
            self.window.send('x', 'second-wind aa')
        self.assertIn('UNRECOGNISED SCREEN: a dialog is open in Muse', str(caught.exception))
        self.assertEqual(self.app.actions, [])

    def test_send_is_never_pressed_when_the_box_does_not_hold_the_text(self):
        self.app.accept_text = False
        with self.assertRaises(mw.NotSent):
            self.window.send('x', 'second-wind aa')
        self.assertNotIn(('press', 'Send'), self.app.actions)
        self.assertNotIn(('type', ''), self.app.actions)

    def test_draft_changed_by_person_is_never_sent_or_cleared(self):
        def type_then_edit(target, text):
            self.app.draft = text.replace("a b", "a  b")
        self.app.set_value = type_then_edit
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] a b', 'second-wind aa')
        self.assertEqual(self.app.draft, '[second-wind aa] a  b')
        self.assertNotIn(('press', 'Send'), self.app.actions)

    def test_recheck_assistant_and_person_before_press(self):
        for attr, value in [('assistant', 'Other'), ('approval', True), ('used', True), ('busy', True)]:
            app = FakeApp()
            def change(target, text):
                app.draft = text
                setattr(app, attr, value)
            app.set_value = change
            with self.subTest(attr=attr), self.assertRaises(mw.NotSent):
                window(app).send('[second-wind aa] x', 'second-wind aa')
            self.assertEqual(app.actions, [('press', 'New side chat')])

    def test_do_not_collect_replies_to_later_user_turns_or_quoted_tags(self):
        messages = [('user', '[second-wind aa] hi'), ('assistant', 'first'),
                    ('user', 'follow-up quoting [second-wind aa]'), ('assistant', 'private')]
        self.assertEqual(mw.replies_after(messages, 'second-wind aa'), ['first'])
        self.assertIsNone(mw.replies_after(messages[2:], 'second-wind aa'))

    def test_duplicate_titles_and_untitled_recovery_do_not_navigate(self):
        self.app.chats.append(dict(name='Boat repair', messages=[]))
        with self.assertRaises(mw.MuseError):
            self.window.open_job('Boat repair', 'second-wind aa')
        with self.assertRaises(mw.MuseError):
            self.window.open_job('', 'second-wind aa', main=False)
        self.assertEqual(self.app.actions, [])

    def test_search_result_labels_are_never_printed_on_a_failed_press(self):
        mac = mw.Mac()
        mac.ax = mock.Mock()
        mac.ax.AXUIElementPerformAction.return_value = -25202
        mac._name = lambda value: value
        with self.assertRaises(mw.MuseError) as raised:
            mac.press(node('AXButton', title='Private search snippet'))
        self.assertNotIn('Private search snippet', str(raised.exception))

    def test_muse_must_focus_the_empty_composer_before_filling_it(self):
        self.app.focused = 'another field'
        self.app.focus_works = False
        with self.assertRaisesRegex(mw.NotSent, 'focus'):
            self.window.send('[second-wind aa] hi', 'second-wind aa')
        self.assertEqual(self.app.actions, [('press', 'New side chat'), ('focus', 'Message')])
        self.assertEqual(self.app.draft, '')

    def test_session_field_must_still_be_empty_and_focused_at_the_native_write(self):
        mac = mw.Mac()
        mac.cf, mac.ax = mock.Mock(), mock.Mock()
        mac.cf.CFGetTypeID.return_value = mac.cf.CFStringGetTypeID.return_value = 11
        field = node('AXTextField', sub='AXSearchField', desc='Search')
        for raw, length, focused in [(None, 0, True), (1, 4, True), (1, 0, False)]:
            mac._copy = mock.Mock(return_value=raw)
            mac.cf.CFStringGetLength.return_value = length
            mac.has_focus = mock.Mock(return_value=focused)
            with self.assertRaises(mw.MuseError):
                mac.search_id(field, '1234abcd')
            mac.ax.AXUIElementSetAttributeValue.assert_not_called()

    def test_same_title_with_unread_badge_is_ambiguous_even_with_an_exact_row(self):
        for badge in (' Unread updates 1m', ' Unread updates just now More thread actions'):
            with self.subTest(badge=badge):
                self.app.chats[2:] = [dict(name='Boat repair' + badge, messages=[])]
                with self.assertRaises(mw.MuseError):
                    self.window.show('Boat repair')
                self.assertEqual(self.app.actions, [])

    def test_muse_20_just_now_badge_can_appear_on_focus(self):
        self.app.chats[1]['messages'] = [('user', '[second-wind aa] check'), ('assistant', 'reply')]
        original = self.app.focus

        def decorate(row):
            original(row)
            self.app.chats[1]['name'] += ' Unread updates just now More thread actions'

        self.app.focus = decorate
        self.window.open_job('Boat repair', 'second-wind aa', main=False)
        self.assertEqual(self.app.actions, [('focus', 'Boat repair'), ('return', 1)])
        self.assertEqual(self.app.current, 1)

    def test_just_now_requires_the_complete_muse_badge_not_a_title_prefix(self):
        for suffix in (' just now', ' Unread updates just now', ' Unread updates just now More thread actions'):
            self.assertTrue(mw._named('Boat repair' + suffix, 'Boat repair'))
        for suffix in (' just nowhere', ' Unread updates just now extra', ' still going', ' just now\n'):
            self.assertFalse(mw._named('Boat repair' + suffix, 'Boat repair'))

    def test_do_not_restore_over_someone_elses_chat(self):
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.app.current = 1
        self.window.restore()
        self.assertEqual(self.app.current, 1)

    def test_an_approval_card_is_reported_and_never_pressed(self):
        self.app.plan = ['busy', ('say', 'I need to write a file.'), 'approval']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        texts, state = self.window.collect('second-wind aa', 0, self.window.clock() + 600)
        self.assertEqual(state, 'approval')
        self.assertIn('I need to write a file.', texts[0])
        self.assertFalse([action for action in self.app.actions if 'llow' in str(action[1]) or action[1] == 'Deny'])

    def test_the_approval_panel_is_seen_though_it_moves_the_window_and_blocks_a_new_send(self):
        self.app.plan = ['busy', ('say', 'Writing it now.'), 'idle', 'panel']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        texts, state = self.window.collect('second-wind aa', 0, self.window.clock() + 600)
        self.assertEqual((texts, state), (['Writing it now.'], 'approval'))
        sent = len(self.app.actions)
        with self.assertRaises(mw.NotSent) as caught:
            window(self.app).send('y', 'second-wind bb')
        self.assertIn('waiting for your approval', str(caught.exception))
        self.assertEqual(len(self.app.actions), sent)

    def test_an_interim_line_is_not_taken_for_the_whole_reply(self):
        self.app.plan = ['busy', ('say', 'On it.'), 'idle', 'idle', 'idle', 'busy', ('say', 'Done.'), 'idle']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.window.collect('second-wind aa', 0, self.window.clock() + 600),
                         (['On it.', 'Done.'], 'settled'))

    def test_a_chat_moved_away_from_is_reported_not_misread(self):
        self.app.plan = ['busy', 'leave']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.window.collect('second-wind aa', 0, self.window.clock() + 600), ([], 'moved'))

    def test_reply_redraw_neither_discards_observed_text_nor_proves_completion(self):
        tag = 'second-wind aa'
        self.app.plan = ['busy', ('say', 'First'), ('say', 'Second'), 'idle']
        self.window.send('[' + tag + '] x', tag)
        checkpoints = []
        def partial(texts):
            checkpoints.append(list(texts))
            if len(texts) == 2:
                self.app.sender['messages'].pop()
        answer = self.window.collect(tag, 0, self.window.clock() + 20, partial)
        self.assertEqual(answer, (['First', 'Second'], 'waiting'))
        self.assertEqual(checkpoints, [['First'], ['First', 'Second']])
        self.assertEqual(self.window.collect(tag, 0, self.window.clock() + 14, minimum=2), ([], 'waiting'))
        self.app.sender['messages'].append(('assistant', 'Second'))
        self.assertEqual(self.window.collect(tag, 0, self.window.clock() + 20, minimum=2),
                         (['First', 'Second'], 'settled'))

    def test_a_reply_that_never_comes_ends_as_waiting_at_the_deadline(self):
        self.app.plan = ['busy']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.window.collect('second-wind aa', 0, self.window.clock() + 30), ([], 'waiting'))

    def test_an_assistant_that_works_and_says_nothing_is_settled_with_no_text(self):
        self.app.plan = ['busy', 'busy', 'idle']
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.window.collect('second-wind aa', 0, self.window.clock() + 600), ([], 'settled'))

    def test_no_busy_indicator_and_a_reply_arriving_after_a_minute(self):
        self.app.plan = ['idle'] * 32 + [('say', 'Delayed answer')]
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertEqual(self.window.collect('second-wind aa', 0, self.window.clock() + 120),
                         (['Delayed answer'], 'settled'))

    def test_unknown_front_app_locked_screen_and_bad_idle_clock_all_block_actions(self):
        driver = mw.Mac()
        for values, busy in (([''], True), (['ASN', ''], True),
                             (['ASN', '"CFBundleIdentifier"="com.apple.loginwindow"'], True),
                             (['ASN', '"CFBundleIdentifier"="com.meta.endo"', '"HIDIdleTime" = ?'], True),
                             (['ASN', '"CFBundleIdentifier"="com.meta.endo"', '"HIDIdleTime" = 120000000000'], False),
                             (['ASN', '"CFBundleIdentifier"="org.example.app"'], False)):
            calls = [subprocess.CompletedProcess([], 0, v) for v in values]
            with self.subTest(values=values), mock.patch.object(mw.subprocess, 'run', side_effect=calls):
                self.assertEqual(driver.in_use(), busy)

    def test_short_timeout_never_sends_at_the_end_of_a_long_wait(self):
        self.app.used = True
        self.window.deadline = self.window.clock() + 1
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] x', 'second-wind aa')
        self.assertLess(self.window.clock(), 4)
        self.assertEqual(self.app.actions, [])

    def test_a_send_that_reaches_its_deadline_while_saving_is_aborted(self):
        self.window.deadline = self.window.clock() + 20
        with self.assertRaises(mw.NotSent):
            self.window.send('[second-wind aa] x', 'second-wind aa', sending=lambda: self.window.sleep(30))
        self.assertNotIn(('press', 'Send'), self.app.actions)

    def test_a_side_chat_opens_on_return_only_while_its_row_has_the_focus(self):
        self.window.show('Boat repair')
        self.assertEqual(self.app.actions, [('focus', 'Boat repair'), ('return', 1)])
        self.assertEqual(self.app.current, 1)
        self.app.current, self.app.focused, self.app.focus_works = 0, None, False
        del self.app.actions[:]
        with self.assertRaises(mw.MuseError):
            self.window.show('Boat repair')
        self.assertEqual(self.app.actions, [('focus', 'Boat repair')])
        with self.assertRaises(mw.MuseError):
            self.window.show('No such chat')

    def test_the_job_chat_is_found_again_by_its_name_and_checked_by_its_tag(self):
        self.window.send('[second-wind aa] x', 'second-wind aa')
        self.window.collect('second-wind aa', 0, self.window.clock() + 600)
        self.window.restore()
        later = window(self.app)
        self.app.unread_note = True
        later.open_job('Job 2', 'second-wind aa')
        self.assertEqual(self.app.current, 2)
        self.assertEqual(later.collect('second-wind aa', 1, later.clock() + 30, patience=0), ([], 'settled'))
        later.restore()
        self.assertEqual(self.app.current, 0)
        with self.assertRaises(mw.MuseError):
            window(self.app).open_job('Gone', 'second-wind zz')


class SidebarSearch(FakeApp):
    """Muse 20 replaces the side chat list while a query is visible."""

    thread = 'https://muse.ai/thread/12345678-1234-abcd-8100-123456789abc'
    tag = 'second-wind a1b2c3d4'
    name = 'Connection check'

    def __init__(self):
        super().__init__()
        self.chats[1:] = [dict(name=self.name, messages=[('user', 'Different')]),
                          dict(name=self.name, messages=[('user', '[' + self.tag + '] hello'),
                                                         ('assistant', 'Answer')])]
        self.query, self.reads = '', 0
        self.results = ['OK a1b2c3d4\n2m ' + self.name, '[' + self.tag + '] hello…\n2m ' + self.name]
        self.on_query = lambda: None
        self.on_open = lambda: None
        self.on_focus = lambda: None

    def tree(self, **kwargs):
        if self.query:
            self.reads += 1
            self.on_query()
        root = super().tree(**kwargs)
        page = next(n for n in root.walk() if n.role == 'AXWebArea')
        page.url = self.thread if self.current else 'https://muse.ai/'
        nav = next(n for n in page.walk() if n.desc == 'Side chats')
        nav.sub = 'AXLandmarkNavigation'
        field = node('AXTextField', sub='AXSearchField', desc='Search', title='Search', value=self.query, ref='box')
        if self.query:
            nav.children = [node('AXButton', desc='Clear search', title='Clear search')]
            if self.reads == 1:
                nav.children.append(node('AXGroup', desc='Loading'))
            else:
                nav.children.extend(node('AXButton', title=text, ref='hit') for text in self.results)
        nav.children.insert(0, field)
        return root

    def focus(self, item):
        if item.ref != 'box':
            return super().focus(item)
        if self.focus_works:
            self.focused = 'box'
        self.on_focus()

    def search_id(self, field, value):
        if self.focused != 'box':
            raise AssertionError('the app can put text in the focused composer')
        self.actions.append(('search', value))
        self.query = value

    def press(self, item):
        if item.ref == 'hit':
            self.actions.append(('open', item.label))
            self.current = 2
            self.on_open()
        elif item.label == 'Clear search':
            self.actions.append(('clear', self.query))
            self.query = ''
        else:
            super().press(item)


class RepeatedTitleTests(unittest.TestCase):
    def setUp(self):
        self.app = SidebarSearch()
        self.win = window(self.app)

    def link(self):
        return self.win.job_link(self.app.name, self.app.tag)

    def test_only_the_tagged_result_is_opened_and_the_previous_view_is_restored(self):
        self.assertEqual(self.link(), self.app.thread)
        self.win.restore(allow_busy=False)
        self.assertEqual(self.app.actions, [('search', 'a1b2c3d4'), ('open', self.app.results[1]),
                                            ('clear', 'a1b2c3d4'), ('press', 'Main chat')])
        self.assertEqual(self.app.query, '')
        self.assertEqual(self.app.current, 0)

    def test_check_collects_the_original_user_turn_without_sending(self):
        self.win.open_job(self.app.name, self.app.tag, main=False)
        replies, state = self.win.collect(self.app.tag, 0, self.win.clock() + 60, patience=0)
        self.assertEqual((replies, state), (['Answer'], 'settled'))
        self.assertFalse(self.app.query)
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'open', 'clear'])

    def test_check_can_return_to_the_active_tagged_turn(self):
        self.app.on_open = lambda: setattr(self.app, 'busy', True)
        self.win.open_job(self.app.name, self.app.tag, main=False)
        self.assertFalse(self.app.query)
        self.assertTrue(self.app.busy)
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'open', 'clear'])

    def test_result_must_still_be_the_original_after_clearing_the_search(self):
        press = self.app.press

        def lose_pin(item):
            press(item)
            if item.label == 'Clear search':
                self.app.assistant = 'Other'

        self.app.press = lose_pin
        with self.assertRaisesRegex(mw.MuseError, 'assistant'):
            self.win.open_job(self.app.name, self.app.tag, main=False)
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'open', 'clear'])

    def test_mac_search_refuses_anything_except_a_generated_id_and_the_known_search_field(self):
        mac = mw.Mac()
        mac.set_value = mock.Mock()
        search = node('AXTextField', sub='AXSearchField', desc='Search')
        for field, value in [(node('AXTextArea', desc='Message'), '12345678'),
                             (node('AXTextField', desc='Search'), '12345678'),
                             (node('AXTextField', desc='Other', sub='AXSearchField'), '12345678'),
                             (search, '12345678\n'), (search, 'hello'), (search, 'aabbccdde')]:
            with self.assertRaises(mw.MuseError):
                mac.search_id(field, value)
        mac.set_value.assert_not_called()

    def test_existing_search_preview_is_read_only_and_redacted(self):
        self.app.query = 'unrelated user search'
        with self.assertRaisesRegex(mw.MuseError, 'search') as caught, \
                mock.patch.object(muse, 'open_window', return_value=self.win):
            muse.inspect_window({'assistant': 'Juniper'})
        self.assertNotIn(self.app.query, str(caught.exception))
        snapshot = mw.tree_to_text(self.app.tree(), redact=True)
        for sensitive in [self.app.query, self.app.tag, self.app.name, self.app.thread]:
            self.assertNotIn(sensitive, snapshot)
        self.assertEqual(self.app.actions, [])

    def test_existing_search_is_never_replaced_or_cleared(self):
        self.app.query = 'my private search'
        with self.assertRaisesRegex(mw.MuseError, 'search') as caught:
            self.link()
        self.assertNotIn(self.app.query, str(caught.exception))
        self.assertEqual(self.app.actions, [])

    def test_unfocused_search_or_a_new_draft_cannot_receive_the_id(self):
        for attr, value in [('focus_works', False), ('draft', 'keep'), ('query', 'keep'), ('used', True)]:
            with self.subTest(attr=attr):
                app = SidebarSearch()
                if attr == 'focus_works':
                    app.focus_works = False
                else:
                    app.on_focus = lambda: setattr(app, attr, value)
                with self.assertRaises(mw.MuseError):
                    window(app).job_link(app.name, app.tag)
                self.assertEqual(app.actions, [])
                self.assertEqual(getattr(app, attr), value)

    def test_active_user_or_unverified_destination_never_starts_a_search(self):
        for attr, value in [('used', True), ('draft', 'private draft'), ('dialog', 'Private'),
                            ('busy', True), ('approval', True), ('assistant', 'Other')]:
            with self.subTest(attr=attr), mock.patch.object(self.app, attr, value):
                with self.assertRaises(mw.MuseError):
                    self.link()
                self.assertEqual(self.app.actions, [])
        self.win.assistant = None
        with self.assertRaises(mw.MuseError):
            self.link()
        self.assertEqual(self.app.actions, [])

    def test_no_search_for_a_missing_title_main_job_or_arbitrary_text(self):
        for args in [('Missing', self.app.tag, False), (self.app.name, self.app.tag, True),
                     (self.app.name, 'a1b2c3d4', False), (self.app.name, 'second-wind a1b2c3d4\n', False)]:
            with self.subTest(args=args), self.assertRaises(mw.MuseError):
                self.win.open_job(*args)
        self.assertEqual(self.app.actions, [])

    def test_only_one_exact_result_can_be_opened(self):
        hit = self.app.results[1]
        for options in [[], [hit, hit], [hit.replace('a1b2c3d4', 'a1b2c3d40')], ['Quoted ' + hit],
                        [hit + ' again'], [hit.replace('2m ', '2m Other ')], [self.app.results[0]]]:
            with self.subTest(matches=len(options)):
                app = SidebarSearch()
                app.results = options
                win = window(app)
                with self.assertRaises(mw.MuseError):
                    win.job_link(app.name, app.tag)
                self.assertEqual(app.actions, [('search', 'a1b2c3d4'), ('clear', 'a1b2c3d4')])
                self.assertLess(win.clock.now, 18)

    def test_never_open_a_disappearing_match(self):
        def change():
            if self.app.reads == 3:
                self.app.results = []

        self.app.on_query = change
        with self.assertRaises(mw.MuseError):
            self.link()
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'clear'])

    def test_stop_if_the_user_or_app_changes_during_search(self):
        for attr, value in [('used', True), ('draft', 'keep me'), ('query', 'new search'),
                            ('dialog', 'Private'), ('approval', True), ('assistant', 'Other')]:
            with self.subTest(attr=attr):
                app = SidebarSearch()
                app.on_query = lambda: setattr(app, attr, value)
                with self.assertRaises(mw.MuseError):
                    window(app).job_link(app.name, app.tag)
                self.assertEqual(app.actions, [('search', 'a1b2c3d4')])
                self.assertEqual(getattr(app, attr), value)

    def test_a_quoted_tag_cannot_substitute_for_the_user_message(self):
        self.app.chats[2]['messages'] = [('assistant', '[' + self.app.tag + '] hello')]
        with self.assertRaises(mw.MuseError):
            self.link()
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'open'])

    def test_draft_after_the_search_press_remains_untouched(self):
        self.app.on_open = lambda: setattr(self.app, 'draft', 'restored draft')
        with self.assertRaisesRegex(mw.MuseError, 'draft'):
            self.link()
        self.assertEqual([k for k, _ in self.app.actions], ['search', 'open'])
        self.assertEqual(self.app.draft, 'restored draft')


class RunnerTests(unittest.TestCase):
    thread = 'https://muse.ai/thread/12345678-1234-4abc-9ef0-123456789abc'

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / 'state'
        self.home.mkdir()
        self.work = self.root / 'work'
        self.work.mkdir()
        (self.home / 'config.json').write_text(json.dumps({'version': 4, 'accounts': {
            'muse': {'kind': 'muse', 'label': 'Muse', 'assistant': 'Juniper'},
            'other': {'kind': 'grok', 'label': 'Other'}}}))
        self.prompt = self.root / 'prompt.txt'
        self.prompt.write_text('Say PONG.\n')
        self.app = FakeApp()
        # One process runs every command here, so the records need more than
        # the second and the process number to tell them apart.
        real, count = sw.exchange_path, iter(range(1000))
        patches = (mock.patch.object(sw, 'exchange_path', lambda config, name, workspace: (
                       lambda made: made.with_name('%s-%d.md' % (made.stem, next(count))))(real(config, name, workspace))),
                   mock.patch.dict(os.environ, {'SW_HOME': str(self.home)}),
                   mock.patch.object(muse, 'open_window', lambda profile: window(self.app, profile.get('assistant'))))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def cli(self, *arguments):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, 'argv', ['second-wind', *arguments]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sw.main()
        return code, out.getvalue(), err.getvalue()

    def run_job(self, *extra):
        return self.cli('run', 'muse', '--prompt-file', str(self.prompt), '--workspace', str(self.work), *extra)

    def state(self):
        return json.loads(next(self.home.glob('muse-*.json')).read_text())

    def native_address(self, address=None):
        draw = self.app.tree

        def with_url(**opts):
            root = draw(**opts)
            page = next(n for n in root.walk() if n.role == 'AXWebArea')
            chat = self.app.chats[self.app.current]
            page.url = 'https://muse.ai/'
            if self.app.current:
                page.url = 'https://muse.ai/thread/new'
                if chat['messages']:
                    page.url = address() if address else self.thread + '?private=test#part'
            return root

        self.app.tree = with_url

    def test_settled_send_remembers_only_the_verified_thread_id(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        self.app.chats[1]['name'] = 'Job 2'
        self.app.actions.clear()
        saved = self.state()
        self.assertEqual(saved['thread']['id'], self.thread.split('/')[-1])
        self.assertEqual(self.cli('muse', 'link'), (0, self.thread + '\n', ''))
        self.assertEqual(self.state(), saved)
        self.assertEqual(self.app.actions, [])
        spot = next(self.home.glob('muse-*.json'))
        self.assertEqual(spot.stat().st_mode & 0o777, 0o600)
        for path in self.home.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'private=test', path.read_bytes())
                self.assertNotIn(self.thread.encode(), path.read_bytes())
                if path != spot:
                    self.assertNotIn(saved['thread']['id'].encode(), path.read_bytes())
        for action in ('doctor', 'screen', 'test'):
            self.assertNotIn(saved['thread']['id'], str(self.cli('muse', action)))

    def test_stored_link_protects_drafts_and_rechecks_pinned_assistant(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        self.assertIn('thread', self.state())
        self.app.actions.clear()
        for attr, value in (('draft', 'keep'), ('approval', True), ('busy', True),
                            ('used', True), ('assistant', 'Unexpected')):
            previous = getattr(self.app, attr)
            setattr(self.app, attr, value)
            code, out, err = self.cli('muse', 'link')
            self.assertNotEqual(code, 0, attr)
            self.assertEqual(out, '')
            self.assertNotIn(self.thread, err)
            self.assertEqual(getattr(self.app, attr), value)
            setattr(self.app, attr, previous)
        self.assertEqual(self.app.actions, [])

    def test_saved_link_can_be_read_offline_without_opening_the_app(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        before = self.state()
        self.app.actions.clear()
        with mock.patch.object(muse, 'open_window', side_effect=AssertionError('must stay offline')):
            code, out, err = self.cli('muse', 'link', '--account', 'muse', '--saved')
        self.assertEqual((code, out, err), (0, self.thread + '\n', ''))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.app.actions, [])

    def test_saved_link_refuses_unverified_pending_and_other_account_receipts(self):
        self.link_fixture()
        before = self.state()
        with mock.patch.object(muse, 'open_window', side_effect=AssertionError('must stay offline')):
            code, out, err = self.cli('muse', 'link', '--saved')
            self.assertNotEqual(code, 0)
            self.assertEqual(out, '')
            self.assertIn('No saved', err)
        self.assertEqual(self.state(), before)
        self.app = FakeApp()
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        saved = self.state()
        spot = next(self.home.glob('muse-*.json'))
        for fields in ({'open': True}, {'unread': ['private']}, {'main': True}, {'confirmed': False},
                       {'thread': dict(saved['thread'], scope='another')}, {'thread': []}):
            spot.write_text(json.dumps(dict(saved, **fields)))
            code, out, err = self.cli('muse', 'link', '--saved')
            self.assertNotEqual(code, 0)
            self.assertEqual(out, '')
            self.assertNotIn(self.thread, err)

    def test_saved_is_only_accepted_for_link_and_never_sends(self):
        for args in (('check',), ('doctor',), ('test', '--send'), ('link', '--send'),
                     ('drop',), ('setup', '--assistant', 'Juniper')):
            self.assertNotEqual(self.cli('muse', *args, '--saved')[0], 0)
        self.assertEqual(self.app.actions, [])
        self.assertFalse(list(self.home.glob('muse-*.json')))

    def test_link_to_a_settled_receipt_can_retry_a_single_interrupted_read(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        self.app.actions.clear()
        with mock.patch.object(self.app, 'tree', wraps=self.app.tree) as tree:
            self.assertEqual(self.cli('muse', 'link'), (0, self.thread + '\n', ''))
        tree.assert_called_once_with(retry_interrupted=True)
        self.assertEqual(self.app.actions, [])

    def test_untitled_pending_side_chat_shows_how_to_recover_without_resending(self):
        self.app.plan = ['busy']
        press = self.app.press

        def untitled(item):
            press(item)
            if item.label == 'Send':
                self.app.chats[self.app.current]['name'] = ''

        self.app.press = untitled
        code, out, err = self.cli('muse', 'test', '--send')
        self.assertEqual((code, out), (124, ''))
        self.assertEqual(self.state()['title'], '')
        self.assertTrue(self.state()['open'])
        for message in (err, self.cli('muse', 'doctor')[1], self.cli('status', 'muse')[1]):
            self.assertIn('Still sending', message)
            self.assertIn('front', message)
            self.assertIn('check', message)
            self.assertIn('never resend', message.lower())
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_stored_link_rejects_another_tag_or_profile_and_malformed_ids(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        self.app.actions.clear()
        spot = next(self.home.glob('muse-*.json'))
        saved = self.state()
        other = saved['tag'][:-1] + ('1' if saved['tag'][-1] == '0' else '0')
        for change in ({'tag': other}, {'confirmed': False}, {'main': True},
                       {'thread': 'private'}, {'thread': None}, {'thread': {}},
                       {'thread': dict(saved['thread'], id=self.thread + '?private')},
                       {'thread': dict(saved['thread'], id='00000000-0000-0000-0000-000000000000')}):
            spot.write_text(json.dumps(dict(saved, **change)))
            code, out, err = self.cli('muse', 'link')
            self.assertNotEqual(code, 0)
            self.assertEqual(out, '')
            self.assertNotIn(self.thread, err)
        spot.write_text(json.dumps(saved))
        config = self.home / 'config.json'
        cfg = json.loads(config.read_text())
        cfg['accounts']['muse']['assistant'] = self.app.assistant = 'Someone else'
        config.write_text(json.dumps(cfg))
        self.assertNotEqual(self.cli('muse', 'link')[0], 0)
        self.assertEqual(self.app.actions, [])

    def test_a_tag_in_another_thread_cannot_replace_the_link_or_supply_a_reply(self):
        page = [self.thread]
        self.native_address(lambda: page[0])
        self.assertEqual(self.run_job('--review')[0], 0)
        before = self.state()
        self.app.current = 2
        self.app.chats[2]['messages'].append(('assistant', 'Unrelated text'))
        page[0] = self.thread[:-1] + '0'
        self.app.actions.clear()
        for command in ('link', 'check'):
            code, out, err = self.cli('muse', command)
            self.assertNotEqual(code, 0)
            self.assertEqual(out, '')
            self.assertNotIn('Unrelated text', err)
            self.assertNotIn(self.thread, err)
            self.assertEqual(self.state(), before)
        self.assertEqual(self.app.actions, [])

    def test_a_receipt_for_one_profile_cannot_be_reused_under_another_name(self):
        self.native_address()
        self.assertEqual(self.run_job('--review')[0], 0)
        config = self.home / 'config.json'
        cfg = json.loads(config.read_text())
        cfg['accounts']['alternate'] = dict(cfg['accounts']['muse'], label='Alternate')
        config.write_text(json.dumps(cfg))
        copy = muse.state_path({'_role': 'alternate'})
        copy.write_text(json.dumps(self.state()))
        self.app.actions.clear()
        for command in ('link', 'check'):
            code, out, err = self.cli('muse', command, '--account', 'alternate')
            self.assertNotEqual(code, 0)
            self.assertNotIn(self.thread, out + err)
        self.assertEqual(self.app.actions, [])

    def test_a_moving_address_is_not_retained_and_main_chat_has_no_address(self):
        changed = iter([self.thread, self.thread[:-1] + '0'] * 100)
        self.native_address(lambda: next(changed))
        self.assertEqual(self.run_job('--review')[0], 0)
        self.assertNotIn('thread', self.state())
        self.app = FakeApp()
        self.native_address()
        self.assertEqual(self.run_job('--review', '--main-chat')[0], 0)
        self.assertNotIn('thread', self.state())

    def test_only_collecting_a_detached_reply_retains_the_verified_link(self):
        self.native_address()
        self.assertEqual(self.run_job('--review', '--detach')[0], 0)
        self.assertNotIn('thread', self.state())
        self.assertEqual(self.cli('muse', 'check')[0], 0)
        self.assertIn('thread', self.state())
        self.app.chats[2]['name'] = 'Renamed'
        self.app.actions.clear()
        self.assertEqual(self.cli('muse', 'link'), (0, self.thread + '\n', ''))
        self.assertEqual(self.app.actions, [])
        self.assertNotEqual(self.cli('muse', 'check')[0], 0)
        self.assertEqual(self.state()['unread'], [])

    def link_fixture(self):
        self.assertEqual(self.run_job('--review')[0], 0)
        self.app.actions.clear()
        self.page = self.thread + '?from=test#anchor'
        draw = self.app.tree

        def with_url(**read_options):
            root = draw(**read_options)
            page = next(n for n in root.walk() if n.role == 'AXWebArea')
            page.url = self.page if self.app.current else 'https://muse.ai/'
            return root

        self.app.tree = with_url

    def test_link_finds_the_original_turn_without_reading_or_resending_it(self):
        self.link_fixture()
        before = self.state()
        self.assertEqual(self.cli('muse', 'link', '--account', 'muse'), (0, self.thread + '\n', ''))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.app.current, 0)
        self.assertEqual(self.app.actions, [('focus', 'Job 2'), ('return', 2), ('press', 'Main chat')])
        self.app.current = 2
        self.app.actions.clear()
        self.assertEqual(self.cli('muse', 'link'), (0, self.thread + '\n', ''))
        self.assertEqual(self.app.actions, [])
        for action in ('doctor', 'screen', 'test'):
            self.assertNotIn(self.thread, str(self.cli('muse', action)))
        for path in self.home.rglob('*'):
            if path.is_file():
                self.assertNotIn(self.thread.encode(), path.read_bytes())

    def warming_window(self):
        win = window(self.app)
        draw = self.app.tree

        def tree(**opts):
            self.app.loading = win.clock.now < 110
            return draw(**opts)

        self.app.tree = tree
        return win

    def test_link_waits_for_a_slow_sidebar_and_preserves_the_receipt(self):
        self.link_fixture()
        before = self.state()
        win = self.warming_window()
        with mock.patch.object(muse, 'open_window', return_value=win):
            code, out, err = self.cli('muse', 'link')
        self.assertEqual((code, out, err), (0, self.thread + '\n', ''))
        self.assertEqual(self.state(), before)
        self.assertEqual(self.app.actions, [('focus', 'Job 2'), ('return', 2), ('press', 'Main chat')])

    def test_link_refuses_unknown_main_and_unconfirmed_jobs(self):
        self.assertNotEqual(self.cli('muse', 'link')[0], 0)
        self.link_fixture()
        state = self.state()
        for fields in ({'main': True}, {'confirmed': False}, {'main': None}, {'confirmed': 1}):
            next(self.home.glob('muse-*.json')).write_text(json.dumps(dict(state, **fields)))
            code, out, _ = self.cli('muse', 'link')
            self.assertNotEqual(code, 0)
            self.assertEqual(out, '')
        self.assertEqual(self.app.actions, [])

    def test_link_never_uses_untrusted_urls_or_message_text(self):
        self.link_fixture()
        self.app.current = 2
        self.app.chats[2]['messages'].append(('assistant', self.thread))
        for page in ('', 'https://muse.ai/', 'https://muse.ai/thread/new',
                     self.thread.replace('muse.ai', 'muse.ai.invalid'),
                     self.thread.replace('muse.ai', 'guest:@muse.ai'),
                     self.thread + '/more', self.thread[:-1], self.thread.replace('https:', 'http:')):
            self.page = page
            code, out, err = self.cli('muse', 'link')
            self.assertNotEqual(code, 0, page)
            self.assertEqual(out, '')
            self.assertNotIn('https://', err)
        self.assertEqual(self.app.actions, [])

    def test_link_rechecks_the_assistant_and_protects_the_users_window(self):
        self.link_fixture()
        for attr, value in (('assistant', 'Other'), ('draft', 'My unsent text'), ('busy', True),
                            ('used', True), ('approval', True)):
            prior = getattr(self.app, attr)
            setattr(self.app, attr, value)
            code, out, _ = self.cli('muse', 'link')
            self.assertNotEqual(code, 0, attr)
            self.assertEqual(out, '')
            self.assertEqual(getattr(self.app, attr), value)
            setattr(self.app, attr, prior)
        self.app.chats[1]['name'] = 'Job 2'
        self.assertNotEqual(self.cli('muse', 'link')[0], 0)
        self.assertEqual(self.app.actions, [])

    def test_link_rejects_a_title_match_and_a_tag_quoted_by_the_assistant(self):
        self.link_fixture()
        text = self.app.chats[2]['messages'][0][1]
        self.app.chats[2]['messages'] = [('assistant', text)]
        code, out, _ = self.cli('muse', 'link')
        self.assertNotEqual(code, 0)
        self.assertEqual(out, '')
        self.assertNotIn(('press', 'Send'), self.app.actions)

    def test_link_detects_a_route_change_during_the_final_check(self):
        self.link_fixture()
        self.app.current = 2
        draw = self.app.tree
        def change_route():
            root = draw()
            self.page = self.thread if self.page.endswith('0') else self.thread[:-1] + '0'
            return root
        self.app.tree = change_route
        code, out, err = self.cli('muse', 'link')
        self.assertNotEqual(code, 0)
        self.assertEqual(out, '')
        self.assertIn('changed', err)

    def test_a_run_returns_the_reply_and_records_the_exchange(self):
        code, out, err = self.run_job('--review')
        self.assertEqual((code, out), (0, 'PONG\n'))
        sent = self.app.chats[2]['messages'][0][1]
        self.assertRegex(sent, r'^\[second-wind [0-9a-f]{8}\]\nReport only\. Do not send')
        self.assertTrue(sent.endswith('Say PONG.\n'))
        self.assertEqual(self.app.current, 0)
        state = self.state()
        self.assertEqual((state['open'], state['seen'], state['unread'], state['title']), (False, 1, [], 'Job 2'))
        row = json.loads(next((self.home / 'log').glob('*.jsonl')).read_text().splitlines()[-1])
        self.assertEqual((row['worker'], row['exit'], row['mode']), ('muse', 0, 'review'))
        record = Path(row['exchange']).read_text()
        self.assertIn('no credential is read', record)
        self.assertIn('## Reply\n\nPONG', record)

    def test_work_mode_carries_no_report_only_line(self):
        self.assertEqual(self.run_job('--work')[0], 0)
        self.assertNotIn('Report only', self.app.chats[2]['messages'][0][1])

    def test_detached_task_has_a_receipt_and_only_check_collects_the_reply(self):
        code, out, err = self.run_job('--detach')
        self.assertEqual((code, out), (0, ''))
        self.assertIn('Reply pending', err)
        self.assertIn('Message visible', err)
        self.assertNotIn('Delivered', err)
        self.assertTrue(self.state()['open'])
        self.assertIn(self.state()['tag'], self.cli('muse', 'doctor')[1])
        self.assertIn('Run muse check', err)
        with mock.patch.object(muse, "open_window", side_effect=AssertionError("reopened")):
            status, message, _ = self.cli("status", "muse")
            row, = json.loads(self.cli('status', 'muse', '--json')[1])['accounts']
        self.assertEqual(row['delivery_status'], 'pending')
        self.assertFalse(row['delivery_ready'])
        self.assertIn('Message visible', message)
        self.assertEqual(status, 3)
        self.assertIn("muse check", message)
        self.assertNotIn("PONG", message)
        row = json.loads(next((self.home / 'log').glob('*.jsonl')).read_text().splitlines()[-1])
        self.assertEqual(row['delivery'], 'pending')
        self.assertEqual(self.run_job('--detach')[0], 2)
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'PONG\n'))
        self.assertFalse(self.state()['open'])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)
        self.assertEqual(self.cli('run', 'other', '--dry-run', '--detach')[0], 2)

    def test_first_snapshot_reply_is_kept_for_detached_collection_once(self):
        self.app.plan = [('say', 'Immediate')]
        code, out, err = self.run_job('--detach')
        self.assertEqual((code, out), (0, ''))
        self.assertNotIn("Immediate", err)
        self.assertEqual(self.state()['unread'], ['Immediate'])
        self.assertEqual(self.cli('muse', 'drop')[0], 2)
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'Immediate\n'))
        self.assertNotIn("Immediate", self.cli('muse', 'check')[1])
        self.assertEqual(self.state()['unread'], [])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_earliest_reply_survives_a_missing_bubble_at_the_next_read(self):
        self.app.plan = [('say', 'Early')]
        draw = self.app.tree
        def redraw():
            root = draw()
            if self.app.current >= 2 and len(self.app.chats[self.app.current]['messages']) == 2:
                self.app.sender['messages'].pop()
            return root
        self.app.tree = redraw
        code, out, err = self.run_job('--timeout', '20')
        self.assertEqual((code, out), (124, 'Early\n'), err)
        self.assertTrue(self.state()['open'])
        self.assertEqual(self.state()['seen'], 1)

    def test_detached_untitled_side_chat_is_kept_visible(self):
        press = self.app.press
        def untitled(button):
            press(button)
            if button.label == 'Send':
                self.app.chats[self.app.current]['name'] = ''
        self.app.press = untitled
        self.assertEqual(self.run_job('--detach')[0], 0)
        self.assertEqual(self.app.current, 2)
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'PONG\n'))

    def test_after_a_minute_without_any_activity_never_mark_the_job_finished(self):
        self.app.plan = []
        self.assertEqual(self.run_job('--timeout', '65')[:2], (124, ''))
        self.assertEqual(self.cli('muse', 'check', '--wait', '1')[0], 124)
        self.assertTrue(self.state()['open'])
        self.app.pending = [('say', 'Late.')]
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'Late.\n'))
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_a_draft_changed_while_saving_the_send_marker_is_preserved(self):
        write = sw.save_grokbot_state
        def save(path, state):
            write(path, state)
            self.app.draft = 'Other draft'
        with mock.patch.object(sw, 'save_grokbot_state', side_effect=save):
            self.assertEqual(self.run_job()[0], 2)
        self.assertEqual(self.app.draft, 'Other draft')
        self.assertFalse(self.state()['open'])
        self.assertNotIn(('press', 'Send'), self.app.actions)

    def test_interrupt_while_pressing_send_cannot_trigger_a_resend(self):
        press = self.app.press
        def interrupt(button):
            press(button)
            if button.label == 'Send':
                raise KeyboardInterrupt
        self.app.press = interrupt
        self.assertEqual(self.run_job()[0], 130)
        self.assertTrue(self.state()['open'])
        self.assertFalse(self.state()["confirmed"])
        self.app.assistant = "Another assistant"
        self.assertIn("still unconfirmed", self.cli("muse", "check")[2])
        self.app.assistant = "Juniper"
        self.assertEqual(self.run_job()[0], 2)
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'PONG\n'))
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_a_different_assistant_and_drop_cannot_read_or_clear_a_saved_reply(self):
        self.assertEqual(self.run_job("--detach")[0], 0)
        path = next(self.home.glob("muse-*.json"))
        state = dict(self.state(), unread=["private reply"])
        path.write_text(json.dumps(state))
        self.app.assistant = "Another assistant"
        code, out, error = self.cli("muse", "check")
        self.assertEqual(code, 124)
        self.assertNotIn("private reply", out + error)
        self.assertEqual(self.state(), state)
        self.assertEqual(self.cli("muse", "drop")[0], 2)
        self.assertEqual(self.state(), state)
        self.app.assistant = "Juniper"
        self.assertEqual(self.cli("muse", "check")[:2], (0, "PONG\n"))
        self.assertEqual(self.state()["unread"], [])

    def test_manual_draft_requires_neither_muse_nor_configuration(self):
        (self.home / 'config.json').unlink()
        with mock.patch.object(muse, 'open_window', side_effect=AssertionError):
            code, out, err = self.cli('muse', 'draft', '--prompt-file', str(self.prompt))
        self.assertEqual(code, 0)
        self.assertIn('Report only.', out)
        self.assertIn('Say PONG.', out)
        self.assertIn('Nothing sent', err)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_connection_preview_is_offline_and_never_generates_a_receipt(self):
        before = list(self.home.iterdir())
        with mock.patch.object(muse, 'open_window', side_effect=AssertionError):
            code, out, err = self.cli('muse', 'test')
        self.assertEqual((code, err), (0, ''))
        for text in ('Juniper', 'new side chat', 'Do not use tools', 'OK <random ID>',
                     'Nothing sent', 'muse test --send', 'allowance'):
            self.assertIn(text, out)
        self.assertEqual(list(self.home.iterdir()), before)
        self.assertEqual(self.app.actions, [])

    def test_connection_test_must_be_explicit_and_cannot_take_a_user_prompt(self):
        for args in (('doctor', '--send'), ('drop', '--send'), ('test', '--send', '--wait', '0'),
                     ('test', '--send', '--wait', 'nan'), ('test', '--send', '--assistant', 'Someone'),
                     ('test', '--send', '--prompt-file', str(self.prompt)), ('test', '--send', '--account', 'other'),
                     ('test', '--send', '--account', 'missing'), ('muse', 'test', '--send', '--account', 'other'),
                     ('test', '--send', '--account', 'other', '--account', 'muse')):
            with self.subTest(args=args):
                self.assertEqual(self.cli('muse', *args)[0], 2)
        self.assertEqual(self.app.actions, [])

    def test_connection_test_requires_a_pin_and_respects_the_selected_account(self):
        path = self.home / 'config.json'
        cfg = json.loads(path.read_text())
        cfg['accounts']['visitor'] = dict(kind='muse', label='Visitor')
        cfg['accounts']['studio'] = dict(kind='muse', label='Studio', assistant='Different')
        path.write_text(json.dumps(cfg))
        for args in (('test', '--send'), ('visitor', 'test', '--send'), ('test', '--account', 'studio', '--send')):
            self.assertEqual(self.cli('muse', *args)[0], 2)
        self.assertIn('muse muse test --send', self.cli('muse', 'test', '--account', 'muse')[1])
        self.assertEqual(self.app.actions, [])

    def test_live_test_budget_includes_startup_unless_explicitly_shortened(self):
        win = self.warming_window()
        self.app.plan = [('say', 'OK a1b2c3d4')]
        with mock.patch.object(muse, 'open_window', return_value=win), \
                mock.patch.object(muse.secrets, 'token_hex', return_value='a1b2c3d4'):
            self.assertEqual(self.cli('muse', 'test', '--send', '--wait', '5')[0], 2)
            self.assertLess(win.clock.now, 8)
            self.assertEqual(self.app.actions, [])
            code, out, err = self.cli('muse', 'test', '--send')
        self.assertEqual((code, out), (0, 'OK a1b2c3d4\n'), err)
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_extra_startup_time_does_not_extend_the_default_reply_wait(self):
        self.app.plan = ['busy']
        win = window(self.app)
        with mock.patch.object(muse, 'open_window', return_value=win):
            code, out, err = self.cli('muse', 'test', '--send')
        self.assertEqual((code, out), (124, ''), err)
        self.assertLess(win.clock.now, 40)
        self.assertTrue(self.state()['open'])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_inspection_never_waits_for_the_sidebar_or_opens_a_window(self):
        self.app.loading = True
        self.app.prepare = mock.Mock(return_value=False)
        self.app.tree = mock.Mock(wraps=self.app.tree)
        self.assertEqual(self.cli('muse', 'doctor')[0], 3)
        self.assertEqual(self.cli('status', 'muse', '--json')[0], 3)
        self.assertEqual(self.app.prepare.call_args_list, [mock.call(launch=False)] * 2)
        self.assertEqual(self.app.tree.call_count, 2)
        self.assertEqual(self.app.actions, [])

    def test_matching_connection_reply_uses_a_fresh_side_chat_even_for_a_main_default(self):
        self.assertEqual(self.cli('muse', 'setup', '--default-chat', 'main')[0], 0)
        self.app.plan = [('say', 'OK a1b2c3d4')]
        with mock.patch.object(muse.secrets, 'token_hex', return_value='a1b2c3d4'):
            code, out, err = self.cli('muse', 'test', '--send')
        self.assertEqual((code, out), (0, 'OK a1b2c3d4\n'), err)
        self.assertIn('Verified', err)
        self.assertFalse(self.state()['open'])
        self.assertTrue(self.state()['connection_test'])
        self.assertFalse(self.state()['main'])
        sent = self.app.chats[2]['messages'][0][1]
        self.assertIn('[second-wind a1b2c3d4]\nReport only.', sent)
        self.assertIn('Do not use tools or take actions. Reply with exactly OK a1b2c3d4', sent)
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)
        self.assertIn('main chat', self.cli('muse', 'doctor')[1])
        self.assertIn('no new replies', self.cli('muse', 'check')[1])

    def test_mismatched_or_quoted_test_reply_is_never_printed_or_accepted(self):
        for reply in ('private unrelated reply', 'OK bbbbaaaa', 'Private OK a1b2c3d4'):
            self.app.plan = [('say', reply)]
            with mock.patch.object(muse.secrets, 'token_hex', return_value='a1b2c3d4'):
                code, out, err = self.cli('muse', 'test', '--send')
            self.assertEqual((code, out), (4, ''))
            self.assertNotIn(reply, err)
            self.assertIn('exact check ID', err)
            self.assertFalse(self.state()['open'])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 3)

    def test_pending_test_is_collected_after_streaming_without_another_send(self):
        self.app.plan = ['busy', ('say', 'OK part')]
        code, out, err = self.cli('muse', 'test', '--send', '--wait', '5')
        self.assertEqual((code, out), (124, ''), err)
        self.assertNotIn('OK part', err)
        self.assertEqual(self.state()['unread'], ['OK part'])
        self.assertEqual(self.cli('muse', 'test')[0], 3)
        self.assertEqual(self.cli('muse', 'test', '--send')[0], 2)
        reply = 'OK ' + self.state()['tag'].split()[-1]
        self.app.sender['messages'][-1] = ('assistant', reply)
        self.app.busy = False
        code, out, err = self.cli('muse', 'check')
        self.assertEqual((code, out), (0, reply + '\n'), err)
        self.assertIn('Verified', err)
        self.assertFalse(self.state()['open'])
        self.assertIn('no new replies', self.cli('muse', 'check')[1])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_pending_test_gives_no_false_pass_for_an_unrelated_late_answer(self):
        self.app.plan = []
        self.assertEqual(self.cli('muse', 'test', '--send')[0], 124)
        self.app.pending = [('say', 'Other content')]
        code, out, err = self.cli('muse', 'check')
        self.assertEqual((code, out), (4, ''))
        self.assertIn('exact check ID', err)
        self.assertNotIn('Other content', err)
        self.assertFalse(self.state()['open'])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_connection_test_leaves_drafts_and_approvals_intact(self):
        self.app.draft = 'unfinished'
        self.assertEqual(self.cli('muse', 'test', '--send')[0], 2)
        self.assertEqual(self.app.draft, 'unfinished')
        self.app.draft, self.app.approval = '', True
        self.assertEqual(self.cli('muse', 'test', '--send')[0], 2)
        self.assertEqual(self.app.actions, [])

    def test_invalid_state_stays_intact_and_blocks_all_writers(self):
        path = muse.state_path({'_role': 'muse'})
        path.write_text('[]')
        for args in [('muse', 'check'), ('muse', 'doctor'), ('muse', 'drop')]:
            result = self.cli(*args)
            self.assertEqual(result[0], 2)
            self.assertIn('File left intact', result[2])
        self.assertEqual(self.run_job()[0], 2)
        self.assertEqual(self.app.actions, [])
        self.assertEqual(path.read_text(), '[]')

    def test_a_draft_in_the_box_means_nothing_sent(self):
        self.app.draft = 'mine'
        code, out, err = self.run_job('--review')
        self.assertEqual(code, 2)
        self.assertIn('Nothing sent.', err)
        self.assertEqual(self.app.actions, [])
        self.assertEqual(self.run_job('--review')[0], 2)

    def test_a_slow_reply_is_collected_by_check_and_never_resent(self):
        self.app.plan = ['busy']
        code, out, err = self.run_job('--review', '--timeout', '20')
        self.assertEqual((code, out), (124, ''))
        self.assertIn('Collect with check; never resend.', err)
        self.assertTrue(self.state()['open'])
        code, out, err = self.run_job('--review')
        self.assertEqual(code, 2)
        self.assertIn('run check first', err)
        self.assertEqual(sum(1 for action in self.app.actions if action == ('press', 'Send')), 1)
        self.app.pending = [('say', 'Late answer.'), 'idle']
        code, out, err = self.cli('muse', 'check', '--wait', '60')
        self.assertEqual((code, out), (0, 'Late answer.\n'))
        self.assertFalse(self.state()['open'])
        self.assertEqual(self.app.current, 0)
        code, out, err = self.cli('muse', 'check', '--wait', '10')
        self.assertEqual((code, out), (0, 'no new replies; the assistant is idle\n'))

    def test_an_approval_card_ends_the_run_and_says_who_must_act(self):
        self.app.plan = ['busy', ('say', 'I need to write a file.'), 'approval']
        code, out, err = self.run_job('--work')
        self.assertEqual(code, 124)
        self.assertIn('I need to write a file.', out)
        self.assertIn('waiting for your approval', err)
        self.assertFalse([action for action in self.app.actions if action[1] in ('Allow for this task', 'Always allow', 'Deny')])
        self.assertEqual(self.cli('muse', 'check', '--wait', '5')[0], 124)
        self.assertEqual(self.run_job('--work')[0], 2)
        pressed = len(self.app.actions)
        self.assertEqual(self.cli('muse', 'drop')[0], 0)
        self.assertEqual(len(self.app.actions), pressed)
        self.app.approval, self.app.busy = False, False  # user resolved the previous task
        self.app.plan = ['busy', ('say', 'Fresh.'), 'idle']
        self.assertEqual(self.run_job('--work')[:2], (0, 'Fresh.\n'))

    def test_approval_card_disappearing_does_not_swallow_the_reply(self):
        self.app.plan = ['busy', ('say', 'First.'), 'approval']
        self.assertEqual(self.run_job('--work')[:2], (124, 'First.\n'))
        self.assertEqual(self.state()['seen'], 1)
        self.app.approval, self.app.busy = False, False
        self.app.sender['messages'].append(('assistant', 'Done.'))
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'Done.\n'))

    def test_check_collects_a_bubble_completed_in_place_once(self):
        self.app.plan = ['busy', ('say', 'Part')]
        self.assertEqual(self.run_job('--review', '--timeout', '4')[:2], (124, 'Part\n'))
        self.app.sender['messages'][-1] = ('assistant', 'Part one completed.')
        self.app.busy = False
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'Part one completed.\n'))
        self.assertEqual(self.state()['seen'], 1)
        self.assertIn('no new replies', self.cli('muse', 'check')[1])

    def test_doctor_does_not_act_or_print_messages(self):
        code, out, err = self.cli('muse', 'doctor')
        self.assertEqual(code, 0)
        self.assertNotIn('Earlier talk.', out + err)
        self.app.draft = 'private notes'
        code, out, err = self.cli('muse', 'doctor')
        self.assertEqual(code, 3)
        self.assertIn('assistant matched', out)
        self.assertIn('Draft protected', out)
        self.assertNotIn('private notes', out + err)
        self.assertEqual(self.app.actions, [])

    def test_status_and_doctor_can_recheck_the_window_without_starting_or_typing(self):
        with mock.patch.object(self.app, "tree", wraps=self.app.tree) as tree, \
                mock.patch.object(self.app, "prepare", wraps=self.app.prepare) as prepare:
            for args in (("status", "muse"), ("muse", "doctor")):
                self.assertEqual(self.cli(*args)[0], 0)
                tree.assert_called_with(retry_interrupted=True)
                prepare.assert_called_with(launch=False)
            self.assertEqual(tree.call_count, 2)
        self.assertEqual(self.app.actions, [])

    def test_a_handoff_does_not_opt_in_to_an_interrupted_read_retry(self):
        with mock.patch.object(self.app, "tree", wraps=self.app.tree) as tree:
            self.assertEqual(self.run_job("--review")[0], 0)
            self.assertTrue(tree.called)
            self.assertFalse(any(call.kwargs.get("retry_interrupted") for call in tree.call_args_list))

    def test_verified_assistant_with_draft_is_not_ready_for_delivery(self):
        self.app.draft = 'private notes'
        code, out, err = self.cli('status', 'muse', '--json')
        self.assertEqual(code, 3)
        self.assertNotIn('private notes', out + err)
        result = json.loads(out)
        row, = result['accounts']
        self.assertFalse(result['ok'])
        self.assertEqual(row['state'], 'BLOCKED')
        self.assertTrue(row['identity_verified'])
        self.assertEqual(row['delivery_status'], 'draft')
        self.assertFalse(row['delivery_ready'])
        self.app.assistant = 'Other'
        code, out, err = self.cli('status', 'muse', '--json')
        self.assertEqual(code, 3)
        self.assertFalse(json.loads(out)['accounts'][0].get('identity_verified'))
        self.assertNotIn('assistant matched', out)
        self.assertEqual(self.app.actions, [])

    def test_a_cached_chat_with_a_loading_sidebar_is_never_ready(self):
        self.app.loading = True
        self.app.draft = 'Private content'
        row, = json.loads(self.cli('status', 'muse', '--json')[1])['accounts']
        self.assertEqual(row['delivery_status'], 'loading')
        self.assertTrue(row['identity_verified'])
        self.assertFalse(row['delivery_ready'])
        self.assertNotIn('Private content', str(row))
        message = self.cli('muse', 'doctor')[1]
        self.assertIn('loading side chats', message)
        self.assertIn('https://muse.ai/', message)
        self.assertIn('Never resend', message)
        for destination in ('--main-chat', '--side-chat'):
            self.assertEqual(self.run_job('--review', destination)[0], 2)
        self.assertEqual(self.app.actions, [])
        self.app.assistant = 'Other'
        row, = json.loads(self.cli('status', 'muse', '--json')[1])['accounts']
        self.assertFalse(row.get('identity_verified'))
        self.app.loading, self.app.assistant, self.app.draft = False, 'Juniper', ''
        self.assertEqual(self.cli('muse', 'doctor')[0], 0)

    def test_failed_side_chat_does_not_report_the_error_notice_as_the_reply(self):
        self.app.plan = ['busy', 'retry']
        code, out, err = self.run_job('--review')
        self.assertEqual((code, out), (124, ''))
        self.assertIn('Try again', err)
        self.assertNotIn('Private app notice', err)
        self.assertTrue(self.state()['open'])
        self.assertTrue(self.state()['retry_notice'])
        self.assertIn('Try again', self.cli('muse', 'doctor')[1])
        row, = json.loads(self.cli('status', 'muse', '--json')[1])['accounts']
        self.assertEqual(row['delivery_status'], 'retry_notice')
        self.assertEqual(self.cli('muse', 'check')[:2], (124, ''))
        self.assertEqual(self.run_job('--review')[0], 2)
        self.assertNotIn(('press', 'Try again'), self.app.actions)
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)
        self.app.sender.pop('retry')
        self.app.sender['messages'].append(('assistant', 'Reply after recovery'))
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'Reply after recovery\n'))
        self.assertFalse(self.state()['open'])
        self.assertFalse(self.state()['retry_notice'])

    def test_first_snapshot_with_retry_action_cannot_return_a_detached_success(self):
        self.app.plan = ['retry']
        code, out, err = self.run_job('--detach')
        self.assertEqual((code, out), (124, ''))
        self.assertIn('Try again', err)
        self.assertTrue(self.state()['open'])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_retry_action_belongs_to_its_turn_and_quoted_text_is_harmless(self):
        tag = 'second-wind abcdef01'
        previous = node('AXGroup', children=[node('AXStaticText', value='User message: [' + tag + '] Hello')])
        failure = node('AXGroup', children=[node('AXStaticText', value='Failure'), node('AXButton', desc='Try again')])
        new = node('AXGroup', children=[node('AXStaticText', value='User message: [second-wind 12345678] Next')])
        answer = node('AXGroup', children=[node('AXStaticText', value='Assistant message: Try again')])
        tags = set()
        messages = mw.read_messages(node('AXGroup', children=[previous, failure, new, answer]), tags)
        self.assertEqual(tags, {tag})
        self.assertEqual(mw.replies_after(messages, tag), [])
        self.assertEqual(mw.replies_after(messages, 'second-wind 12345678'), ['Try again'])

    def test_desktop_lock_rejects_competing_writers_and_collectors(self):
        with sw.conversation_lock('muse-window', 'Muse'):
            self.assertEqual(self.run_job('--review')[0], 2)
            self.assertIn('already in use', self.cli('muse', 'drop')[2])
        self.assertEqual(self.app.actions, [])
        self.assertEqual(self.run_job('--review')[0], 0)

    def test_a_finished_assistant_that_said_nothing_is_exit_4(self):
        self.app.plan = ['busy', 'idle']
        code, out, err = self.run_job('--review')
        self.assertEqual(code, 4)
        self.assertIn('finished without replying', err)

    def test_status_read_and_the_flags_muse_does_not_take(self):
        code, out, err = self.cli('status', 'muse')
        self.assertEqual(code, 0)
        self.assertIn('READY', out)
        code, out, err = self.cli('muse', 'read', '--last', '1')
        self.assertEqual((code, out), (0, 'assistant: Earlier talk.\n\n'))
        self.assertEqual(self.run_job('--review', '--model', 'x')[0], 2)
        code, out, err = self.cli('run', 'other', '--prompt-file', str(self.prompt), '--workspace', str(self.work),
                                  '--review', '--main-chat')
        self.assertEqual(code, 2)
        self.assertIn('--main-chat is only available for Muse', err)
        self.app.assistant = 'Someone else'
        self.assertEqual(self.cli('status', 'muse')[0], 3)

    def test_setup_writes_the_account_only_when_the_window_agrees(self):
        self.app.assistant = 'Rowan'
        code, out, err = self.cli('muse', 'setup', '--account', 'second', '--assistant', 'Hazel')
        self.assertEqual(code, 2)
        self.assertNotIn('second', json.loads((self.home / 'config.json').read_text())['accounts'])
        code, out, err = self.cli('muse', 'setup', '--account', 'second', '--assistant', 'Rowan')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads((self.home / 'config.json').read_text())['accounts']['second'],
                         {'kind': 'muse', 'label': 'Muse', 'assistant': 'Rowan'})

    def test_explicit_default_chat_is_visible_and_can_be_overridden_per_review(self):
        self.assertIn('new side chat', self.run_job('--dry-run')[1])
        self.assertEqual(self.cli('muse', 'setup', '--default-chat', 'main')[0], 0)
        self.assertIn('main chat', self.run_job('--dry-run')[1])
        self.assertIn('main chat', self.cli('muse', 'doctor')[1])
        self.assertIn('new side chat', self.run_job('--side-chat', '--dry-run')[1])
        self.assertEqual(self.app.actions, [])
        self.assertEqual(self.run_job('--review')[0], 0)
        self.assertTrue(self.state()['main'])
        self.assertEqual(self.run_job('--side-chat', '--review')[0], 0)
        self.assertFalse(self.state()['main'])
        self.assertIn('main chat', self.run_job('--dry-run')[1])
        self.assertEqual(self.cli('muse', 'setup', '--default-chat', 'side')[0], 0)
        self.assertIn('new side chat', self.run_job('--dry-run')[1])
        self.assertEqual(self.app.actions.count(('press', 'Send')), 2)

    def test_default_chat_is_pinned_and_cannot_redirect_a_pending_request(self):
        self.assertEqual(self.cli('muse', 'setup', '--account', 'unverified', '--default-chat', 'main')[0], 2)
        self.assertEqual(self.cli('muse', 'doctor', '--default-chat', 'main')[0], 2)
        self.assertEqual(self.cli('run', 'other', '--side-chat', '--dry-run')[0], 2)
        self.assertEqual(self.run_job('--detach')[0], 0)
        self.assertEqual(self.cli('muse', 'setup', '--default-chat', 'main')[0], 2)
        self.assertFalse(self.state()['main'])
        self.assertEqual(self.cli('muse', 'check')[:2], (0, 'PONG\n'))
        self.assertEqual(self.app.actions.count(('press', 'Send')), 1)

    def test_setup_preserves_preferences_but_resets_chat_when_assistant_changes(self):
        path = self.home / 'config.json'
        cfg = json.loads(path.read_text())
        cfg['accounts']['muse'].update(default_chat='main', label='My Muse', custom='kept')
        path.write_text(json.dumps(cfg))
        self.assertEqual(self.cli('muse', 'setup')[0], 0)
        self.assertEqual(json.loads(path.read_text())['accounts']['muse'], cfg['accounts']['muse'])
        self.app.assistant = 'Rowan'
        self.assertEqual(self.cli('muse', 'setup', '--assistant', 'Rowan')[0], 0)
        profile = json.loads(path.read_text())['accounts']['muse']
        self.assertNotIn('default_chat', profile)
        self.assertEqual(profile['custom'], 'kept')
        self.assertIn('new side chat', self.run_job('--dry-run')[1])

    def test_invalid_chat_preference_never_falls_back_to_a_different_conversation(self):
        path = self.home / 'config.json'
        cfg = json.loads(path.read_text())
        cfg['accounts']['muse'].update(default_chat='mistake')
        path.write_text(json.dumps(cfg))
        self.assertEqual(self.run_job('--review')[0], 2)
        self.assertEqual(self.app.actions, [])

    def test_assistant_check_cannot_undo_a_concurrent_settings_change(self):
        path = self.home / "config.json"
        changed = dict(json.loads(path.read_text()), timeout_seconds=200)
        with mock.patch.object(muse, "identity", side_effect=lambda _: path.write_text(json.dumps(changed))):
            code, _, error = self.cli("muse", "setup", "--account", "new", "--assistant", "Hazel")
        self.assertEqual(code, 2)
        self.assertIn("changed during setup", error)
        self.assertEqual(json.loads(path.read_text()), changed)


if __name__ == '__main__':
    unittest.main()
