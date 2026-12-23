"""Real CLI/HTTP boundary with synthetic clients; no external subscriptions."""
import contextlib
import json
import os
import signal
from pathlib import Path
import sqlite3
import subprocess
import time
import sys
import unittest
from unittest import mock
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))  # so the file also runs by itself
import test_grokbot

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import bot_bridge as bridge
import second_wind as sw


class BridgeTests(unittest.TestCase):
    setUpBase = test_grokbot.GrokBotTests.setUp
    stop_server = test_grokbot.GrokBotTests.stop_server
    write_config = test_grokbot.GrokBotTests.write_config
    reply = test_grokbot.GrokBotTests.reply
    cli = test_grokbot.GrokBotTests.cli

    def setUp(self):
        self.setUpBase()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.profile = self.root / 'profile'
        self.profile.mkdir()
        self.env['PATH'] = str(self.bin) + os.pathsep + self.env['PATH']
        self.native_id = '11111111-1111-4111-8111-111111111111'
        self.config['accounts']['worker'] = {'kind': 'claude', 'label': 'Worker',
            'config_dir': str(self.profile), 'expected_email': 'user@example.com'}
        self.config['accounts']['code'] = {'kind': 'codex', 'label': 'Code', 'config_dir': str(self.profile)}
        self.write_config()
        script = '''#!/usr/bin/env python3
import json,sys,os
from pathlib import Path
a=sys.argv[1:]
if a[:2]==['auth','status']:
 print(json.dumps(dict(loggedIn=True,authMethod='claude.ai',email='user@example.com')));sys.exit()
if a[:2]==['login','status']:
 print('Logged in using ChatGPT', file=sys.stderr);sys.exit()
if a[:2]==['mcp','list']:
 print('[]');sys.exit()
prompt=sys.stdin.read()
root=Path(os.environ['SW_HOME'])
with (root/'invocations').open('a') as f:f.write(json.dumps(a)+'\\n')
while (root/'hold').exists():
 import time; time.sleep(0.05)
if (root/'fail').exists():print('failed',file=sys.stderr);sys.exit(7)
id='11111111-1111-4111-8111-111111111111'
if 'exec' in a:
 Path(a[a.index('-o')+1]).write_text('native reply')
 print(json.dumps({'type':'thread.started','thread_id':id}))
else:
 print(json.dumps({'result':'native reply','session_id':id,'is_error':False}))
'''
        for name in ('claude', 'codex'):
            (self.bin / name).write_text(script)
            (self.bin / name).chmod(0o755)
        result = self.cli('bridge', 'setup', '--source', 'team', '--bot', 'Assistant',
                          '--allow-account', 'worker', '--allow-account', 'code', '--root', str(self.root), '--allow-work')
        self.assertEqual(result.returncode, 0, result.stderr)

    def request(self, **overrides):
        req = dict(id='first', action='start', session='discussion', account='worker',
                   workspace=str(self.root), mode='review', prompt='A bounded task')
        req.update(overrides)
        self.reply(bridge.MARKER + json.dumps(req))
        return req

    def poll(self):
        proc = self.cli('bridge', 'poll')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def rows(self, table):
        with contextlib.closing(sqlite3.connect(self.home / 'bridge/state.sqlite3')) as db, db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute('SELECT * FROM ' + table)]

    def invocations(self):
        p = self.home / 'invocations'
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def direct(self, req, *args, expected=0):
        text = req if isinstance(req, str) else bridge.MARKER + json.dumps(req)
        proc = subprocess.run([sys.executable, str(test_grokbot.RUNNER), 'bridge', 'local', *args],
                              env=self.env, input=text, capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        self.assertNotIn(self.native_id, proc.stdout)
        self.assertNotIn(str(self.root), proc.stdout)
        self.assertNotIn('synthetic-secret-marker', proc.stdout + proc.stderr)
        if expected == 2:
            self.assertNotIn('Traceback', proc.stderr)
            return proc.stderr
        self.assertTrue(proc.stdout.startswith(bridge.RESULT))
        return json.loads(proc.stdout[len(bridge.RESULT):])

    def local_start(self, **changes):
        return dict(dict(id='local1', action='start', session='meeting', account='worker',
                         mode='review', workspace=str(self.root), prompt='Test only'), **changes)

    def clean_desktop(self):
        (self.home / 'bridge').rename(self.home / 'old-bridge')
        self.config['accounts'].pop('team')
        self.write_config()
        self.env.pop('TEST_BOT_KEY')
        self.calls.clear()
        return ['bridge', 'setup', '--local-only', '--bot', 'Assistant',
                '--allow-account', 'worker', '--root', str(self.root)]

    def test_desktop_first_setup_needs_no_bot_account_key_or_network(self):
        done = self.cli(*self.clean_desktop())
        self.assertEqual(done.returncode, 0, done.stderr)
        path = self.home / 'bridge'
        self.assertTrue(json.loads(done.stdout)['local_only'])
        self.assertEqual((path / 'config.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.cli('bridge', 'status').stdout)['jobs'], [])
        self.assertEqual(self.cli('bridge', 'local', '--check').returncode, 0)
        self.assertIn('standard input', self.cli('bridge', 'instructions').stdout)
        self.assertFalse((path / 'local.sqlite3').exists())
        self.assertEqual(self.direct(self.local_start())['status'], 'completed')
        self.assertTrue(self.direct(self.local_start())['cached'])
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.calls, [])
        for name in ('service-key', 'state.sqlite3', 'heartbeat.json'):
            self.assertFalse((path / name).exists())
        for action in ('poll', 'watch'):
            refused = self.cli('bridge', action)
            self.assertEqual(refused.returncode, 2)
            self.assertIn('local only', refused.stderr)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, 'platform', 'darwin'), \
                mock.patch.object(subprocess, 'run') as run:
            with self.assertRaisesRegex(sw.WindError, 'local only'):
                bridge.service(SimpleNamespace(action='start'))
            run.assert_not_called()
        self.assertFalse((path / 'state.sqlite3').exists())

    def test_desktop_policy_is_explicit_and_only_for_reviews(self):
        flags = self.clean_desktop()
        for extra in (['--allow-work'], ['--source', 'team'], ['--bot', '  '],
                      ['--bot', 'A\nB'], ['--root', ''], ['--root', str(self.root / 'missing')]):
            self.assertEqual(self.cli(*flags, *extra).returncode, 2)
            self.assertFalse((self.home / 'bridge/config.json').exists())
        self.assertEqual(self.cli(*flags, '--bot', 'Other').returncode, 0)
        self.assertEqual(self.cli('bridge', 'local', '--check').returncode, 2)
        self.assertEqual(self.cli('bridge', 'local', '--check', '--bot', 'Other').returncode, 0)
        self.direct(self.local_start(mode='work'), '--bot', 'Assistant', expected=2)
        self.assertEqual(self.invocations(), [])
        self.assertEqual(self.calls, [])

    def test_disallow_changing_transport_over_existing_policy_or_history(self):
        flags = ['bridge', 'setup', '--replace', '--local-only', '--bot', 'Assistant',
                 '--allow-account', 'worker', '--root', str(self.root)]
        path = self.home / 'bridge/config.json'
        before = path.read_bytes()
        self.assertIn('cannot switch', self.cli(*flags).stderr)
        self.assertEqual(path.read_bytes(), before)
        path.rename(self.home / 'saved-config')
        self.assertIn('legacy history', self.cli(*flags).stderr)
        self.assertFalse(path.exists())

    def test_policy_check_rejects_missing_moved_or_switched_destinations(self):
        flags = self.clean_desktop()
        folder = self.root / 'project'
        folder.mkdir()
        self.assertEqual(self.cli(*flags[:-1], str(folder)).returncode, 0)
        folder.rmdir()
        self.assertIn('folder', self.cli('bridge', 'local', '--check').stderr)
        folder.symlink_to(self.root, target_is_directory=True)
        self.assertIn('folder', self.cli('bridge', 'local', '--check').stderr)
        self.direct(self.local_start(), expected=2)
        folder.unlink()
        folder.mkdir()
        del self.config['accounts']['worker']
        self.write_config()
        self.assertEqual(self.cli('bridge', 'local', '--check').returncode, 2)
        self.assertEqual(self.invocations(), [])

    def test_local_status_is_read_only_and_omits_session_details(self):
        self.calls.clear()
        self.assertEqual(json.loads(self.cli('bridge', 'status', '--local').stdout)['jobs'], [])
        self.assertFalse((self.home / 'bridge/local.sqlite3').exists())
        self.direct(self.local_start(prompt='Private words for the model'))
        status = self.cli('bridge', 'status', '--local')
        self.assertEqual(status.returncode, 0, status.stderr)
        for secret in ('Private words', self.native_id, 'native reply', str(self.root), 'synthetic-secret-marker'):
            self.assertNotIn(secret, status.stdout)
        view = json.loads(status.stdout)
        self.assertEqual(view['jobs'], [{'bot': 'Assistant', 'id': 'local1', 'status': 'completed'}])
        self.assertEqual(view['sessions'][0]['status'], 'ready')
        self.assertEqual(self.calls, [])

    def test_legacy_route_cannot_replay_a_local_call_or_read_its_reply(self):
        req = self.local_start()
        self.direct(req)
        self.reply(bridge.MARKER + json.dumps(req))
        self.reply(bridge.MARKER + json.dumps(dict(req, prompt='Changed prompt')))
        self.poll()
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.rows('jobs'), [])
        self.assertEqual(self.rows('outbox'), [])
        self.assertEqual(self.messages, [])
        self.assertEqual(int(self.rows('cursors')[0]['cursor']), 1)
        self.assertTrue(self.direct(req)['cached'])

    def test_unreadable_history_blocks_both_transports_without_replay(self):
        self.request()
        path = self.home / 'bridge/local.sqlite3'
        path.write_bytes(b'broken file')
        before = self.rows('cursors')
        check = self.cli('bridge', 'poll')
        self.assertNotEqual(check.returncode, 0)
        self.assertIn('previous request IDs', check.stderr)
        self.assertEqual(self.rows('cursors'), before)
        self.assertEqual(self.rows('jobs'), [])
        self.assertEqual(self.cli('bridge', 'status', '--local').returncode, 2)
        path.unlink()
        (self.home / 'bridge/state.sqlite3').write_bytes(b'broken file')
        self.assertIn('previous request IDs', self.direct(self.local_start(), expected=2))
        self.assertEqual(self.invocations(), [])

    def test_local_check_without_key_or_network(self):
        self.env.pop('TEST_BOT_KEY')
        self.calls.clear()
        proc = self.cli('bridge', 'local', '--check')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data, dict(ok=True, transport='local', mode='review', profiles=2, roots=1))
        guide = self.cli('bridge', 'local', '--instructions')
        self.assertEqual(guide.returncode, 0, guide.stderr)
        self.assertIn('standard input', guide.stdout)
        self.assertIn(bridge.MARKER, guide.stdout)
        self.assertNotIn(str(self.root), guide.stdout)
        self.assertNotIn('synthetic-secret-marker', guide.stdout)
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / 'bridge/local.sqlite3').exists())
        self.assertEqual(self.invocations(), [])

    def test_local_native_session_resume_repeat_status_and_close(self):
        self.calls.clear()
        self.env.pop('TEST_BOT_KEY')
        before = [self.rows(t) for t in ('jobs', 'conversations', 'outbox', 'cursors')]
        heartbeat = self.home / 'bridge/heartbeat.json'
        heartbeat.write_text('unchanged')
        req = self.local_start()
        first = self.direct(req)
        self.assertEqual((first['status'], first['reply'].strip(), first['cached']), ('completed', 'native reply', False))
        self.assertEqual(self.direct(req), dict(first, cached=True))
        self.assertIn('different', self.direct(dict(req, prompt='changed'), expected=2))
        self.direct(dict(id='local2', action='send', session='meeting', prompt='Follow up'))
        status = self.direct(dict(id='local3', action='status', session='meeting'))
        self.assertEqual(status['session_status'], 'ready')
        self.assertTrue(self.direct(dict(id='local4', action='close', session='meeting'))['closed'])
        self.assertEqual(self.direct(dict(id='local5', action='status', session='meeting'))['session_status'], 'closed')
        self.assertEqual(len(self.invocations()), 2)
        self.assertIn('--resume', self.invocations()[1])
        self.assertIn(self.native_id, self.invocations()[1])
        self.assertEqual(self.calls, [])
        self.assertEqual(before, [self.rows(t) for t in ('jobs', 'conversations', 'outbox', 'cursors')])
        self.assertEqual(heartbeat.read_text(), 'unchanged')
        with contextlib.closing(sqlite3.connect(self.home / 'bridge/local.sqlite3')) as db:
            self.assertFalse(db.execute('SELECT 1 FROM outbox').fetchone())
        self.assertEqual((self.home / 'bridge/local.sqlite3').stat().st_mode & 0o777, 0o600)

    def test_local_codex_is_review_only_even_when_legacy_work_is_enabled(self):
        self.direct(self.local_start(account='code'))
        self.direct(dict(id='local2', action='send', session='meeting', prompt='Continue'))
        calls = self.invocations()
        self.assertEqual(len(calls), 2)
        self.assertIn('read-only', calls[-1])
        self.assertEqual(calls[-1][-3:], ['resume', self.native_id, '-'])
        self.direct(self.local_start(account='code', id='work', session='other', mode='work'), expected=2)
        self.assertEqual(len(self.invocations()), 2)

    def test_local_refuses_out_of_scope_or_unframed_input(self):
        self.calls.clear()
        for invalid in (self.local_start(workspace='/'), self.local_start(mode='work'),
                        self.local_start(account='outside'), self.local_start(unknown=True),
                        dict(id='id', action='status'), dict(id='id', action='cancel', request_id='aa'),
                        self.local_start(prompt='A' * 65536), self.local_start(session='../../other'),
                        'hi', bridge.MARKER + '{'):
            self.direct(invalid, expected=2)
        self.direct(self.local_start(), '--bot', 'Different', expected=2)
        self.assertEqual(self.invocations(), [])
        self.assertEqual(self.calls, [])

    def test_local_never_replays_failed_or_interrupted_job(self):
        (self.home / 'fail').touch()
        req = self.local_start()
        self.assertEqual(self.direct(req, expected=4)['status'], 'failed')
        (self.home / 'fail').unlink()
        self.assertTrue(self.direct(req, expected=4)['cached'])
        with contextlib.closing(sqlite3.connect(self.home / 'bridge/local.sqlite3')) as db, db:
            db.execute("UPDATE jobs SET status='running', result=NULL")
            db.execute("UPDATE conversations SET status='running'")
        self.assertEqual(self.direct(req, expected=4)['status'], 'interrupted')
        self.assertEqual(len(self.invocations()), 1)

    def test_local_does_not_steal_network_jobs_or_resume_their_sessions(self):
        old = self.request()
        self.poll()
        self.calls.clear()
        self.assertIn('network job', self.direct(old, expected=2))
        self.direct(dict(id='another', action='send', session='discussion', prompt='No'), expected=2)
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.calls, [])

    def test_local_rechecks_reduced_policy_before_followup_or_cached_reply(self):
        first = self.local_start()
        self.direct(first)
        path = self.home / 'bridge/config.json'
        cfg = json.loads(path.read_text())
        cfg['accounts'] = ['code']
        path.write_text(json.dumps(cfg))
        self.direct(first, expected=2)
        self.direct(dict(id='new', action='send', session='meeting', prompt='No'), expected=2)
        self.assertEqual(len(self.invocations()), 1)

    def test_native_start_followup_and_idempotency(self):
        req = self.request()
        self.poll()
        self.assertEqual(self.rows('jobs')[0]['status'], 'completed')
        self.assertEqual(self.rows('conversations')[0]['native_id'], self.native_id)
        self.reply(bridge.MARKER + json.dumps(req))
        self.reply(bridge.MARKER + json.dumps(dict(id='second', action='send', session='discussion', prompt='Follow up')))
        self.poll()
        calls = self.invocations()
        self.assertEqual(len(calls), 2)
        self.assertIn('--resume', calls[1])
        self.assertIn(self.native_id, calls[1])
        self.assertEqual(len(self.messages), 2)
        self.assertTrue(all(m['text'].startswith(bridge.RESULT) for m in self.messages))

    def test_codex_start_and_resume(self):
        self.request(account='code')
        self.poll()
        self.reply(bridge.MARKER + json.dumps(dict(id='second', action='send', session='discussion', prompt='Continue')))
        self.poll()
        calls = self.invocations()
        self.assertIn('--json', calls[0])
        self.assertIn('read-only', calls[1])
        self.assertEqual(calls[1][-3:], ['resume', self.native_id, '-'])

    def test_work_uses_existing_worker_permissions(self):
        self.request(mode='work')
        self.poll()
        self.assertIn('bypassPermissions', self.invocations()[0])

    def test_unknown_account_root_and_fields_rejected(self):
        self.request(account='not-enabled')
        self.request(id='outside', workspace='/')
        self.request(id='extra', shell='touch forbidden')
        self.request(id='malformed-action', action=['start'])
        self.poll()
        self.assertEqual([r['status'] for r in self.rows('jobs')], ['rejected'] * 4)
        self.assertEqual(self.invocations(), [])

    def test_embedded_requests_and_user_messages_ignored(self):
        self.reply('Example: ' + bridge.MARKER + '{}')
        self.entries.append({'seq': str(len(self.entries)), 'kind': 'message', 'text': bridge.MARKER + '{}'})
        self.poll()
        self.assertEqual(self.rows('jobs'), [])

    def test_results_do_not_trigger_loops(self):
        self.request()
        self.poll()
        self.reply(bridge.RESULT + json.dumps({'reply': bridge.MARKER + '{}'}))
        self.poll()
        self.assertEqual(len(self.invocations()), 1)

    def test_reply_retry_does_not_repeat_worker(self):
        self.request()
        self.send_failure = 503
        self.poll()
        self.assertEqual(self.rows('outbox')[0]['status'], 'pending')
        self.send_failure = 0
        self.poll()
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.rows('outbox')[0]['status'], 'sent')

    def test_outage_has_bounded_backoff_and_reports_the_route(self):
        self.assertEqual([bridge.backoff(10, n) for n in (0, 1, 2, 100)], [10, 20, 40, 900])
        self.route_failure = 404
        result = self.cli('bridge', 'poll')
        self.assertNotEqual(result.returncode, 0)
        beat = json.loads((self.home / 'bridge/heartbeat.json').read_text())
        self.assertEqual(beat['state'], 'error')
        self.assertEqual(beat['retry_seconds'], 20)
        health = json.loads(self.cli('health', '--quick', '--json').stdout)
        self.assertFalse(health['healthy'])
        self.assertIn('bridge-route', [item['code'] for item in health['findings']])
        self.assertEqual(self.invocations(), [])
        self.assertEqual(self.messages, [])

    @unittest.skipUnless(hasattr(signal, 'pause'), 'requires POSIX signals')
    def test_missing_route_parks_existing_watcher_but_keeps_local_reviews_independent(self):
        self.calls.clear()
        self.route_failure = 404
        before = self.rows('cursors')
        watch = subprocess.Popen([sys.executable, str(SCRIPTS / 'second_wind.py'), 'bridge', 'watch'],
                                 env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            path = self.home / 'bridge/heartbeat.json'
            until = time.monotonic() + 6
            while not path.exists() and time.monotonic() < until and watch.poll() is None:
                time.sleep(0.05)
            beat = json.loads(path.read_text())
            self.assertEqual(beat['state'], 'route-paused')
            self.assertIsNone(beat['retry_seconds'])
            self.assertIn('404', beat['error'])
            self.assertIsNone(watch.poll())
            self.assertEqual(len(self.calls), 2)
            self.assertTrue(all(m == 'GET' for m, *_ in self.calls))
            self.assertEqual(self.invocations(), [])
            self.assertEqual(self.direct(self.local_start())['status'], 'completed')
            self.assertEqual(self.rows('cursors'), before)
            self.assertEqual(len(self.calls), 2)
            self.assertEqual(self.messages, [])
            self.assertEqual(json.loads(path.read_text()), beat)
            health = json.loads(self.cli('health', '--quick', '--json').stdout)
            self.assertTrue(any(f['code'] == 'bridge-route' and 'local --check' in f['fix']
                                for f in health['findings']))
        finally:
            if watch.poll() is None:
                watch.terminate()
            watch.communicate(timeout=6)
        self.assertEqual(watch.returncode, 0)
        self.assertEqual(json.loads(path.read_text())['state'], 'stopped')

    def test_policy_replacement_does_not_authorise_earlier_messages(self):
        self.request()
        changed = self.cli('bridge', 'setup', '--replace', '--source', 'team', '--bot', 'Assistant',
                           '--allow-account', 'worker', '--root', str(self.root))
        self.assertEqual(changed.returncode, 0, changed.stderr)
        self.poll()
        self.assertEqual(self.invocations(), [])
        self.assertEqual(self.rows('jobs'), [])

    def test_policy_change_never_discards_queued_jobs_or_undelivered_replies(self):
        args = ['bridge', 'setup', '--replace', '--source', 'team', '--bot', 'Assistant',
                '--allow-account', 'worker', '--root', str(self.root)]
        before = (self.home / 'bridge/config.json').read_bytes()
        self.request()
        self.request(id='second', session='second')
        self.send_failure = 503
        self.poll()
        self.assertIn('queued', [row['status'] for row in self.rows('jobs')])
        self.assertIn('unfinished', self.cli(*args).stderr)
        self.poll()
        self.assertEqual(len(self.invocations()), 2)
        self.assertIn('unfinished', self.cli(*args).stderr)
        self.assertEqual((self.home / 'bridge/config.json').read_bytes(), before)
        self.send_failure = 0
        self.poll()
        self.assertEqual(len(self.messages), 2)
        self.assertEqual(self.cli(*args).returncode, 0)

    def test_uncertain_send_reuses_message_id(self):
        self.request()
        self.drop_send = True
        self.poll()
        self.drop_send = False
        self.poll()
        self.assertEqual(self.messages[0]['messageId'], self.messages[1]['messageId'])
        self.assertEqual(len(self.invocations()), 1)

    def test_crashed_job_not_replayed(self):
        self.request()
        self.poll()
        with contextlib.closing(sqlite3.connect(self.home / 'bridge/state.sqlite3')) as db, db:
            db.execute("UPDATE jobs SET status='running'")
            db.execute("UPDATE conversations SET status='running'")
        self.poll()
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.rows('jobs')[0]['status'], 'interrupted')
        self.assertEqual(self.rows('conversations')[0]['status'], 'interrupted')

    def test_worker_failure_blocks_followup(self):
        (self.home / 'fail').touch()
        self.request()
        self.poll()
        self.reply(bridge.MARKER + json.dumps(dict(id='second', action='send', session='discussion', prompt='Continue')))
        self.poll()
        self.assertEqual([r['status'] for r in self.rows('jobs')], ['failed', 'failed'])
        self.assertEqual(len(self.invocations()), 1)

    def test_close_prevents_followup(self):
        self.request()
        self.poll()
        self.reply(bridge.MARKER + json.dumps(dict(id='close', action='close', session='discussion')))
        self.poll()
        self.reply(bridge.MARKER + json.dumps(dict(id='second', action='send', session='discussion', prompt='Continue')))
        self.poll()
        self.assertEqual(self.rows('conversations')[0]['status'], 'closed')
        self.assertEqual(len(self.invocations()), 1)

    def test_cancel_preempts_queued_work(self):
        self.request()
        self.reply(bridge.MARKER + json.dumps(dict(id='cancel', action='cancel', request_id='first')))
        self.poll()
        self.assertEqual(self.rows('jobs')[0]['status'], 'cancelled')
        self.assertEqual(self.invocations(), [])

    def test_historical_requests_not_replayed(self):
        self.request()
        with contextlib.closing(sqlite3.connect(self.home / 'bridge/state.sqlite3')) as db, db:
            db.execute('DELETE FROM cursors')
        self.poll()
        self.assertEqual(self.rows('jobs'), [])

    def test_identity_mismatch_never_executes(self):
        self.request()
        self.email = 'other@example.com'
        proc = self.cli('bridge', 'poll')
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.invocations(), [])
        self.assertNotIn('Traceback', proc.stderr)
        beat = json.loads((self.home / 'bridge/heartbeat.json').read_text())
        self.assertEqual(beat['state'], 'error')
        self.assertGreater(beat['retry_seconds'], 10)

    def test_native_metadata_private_and_plain_reply(self):
        prompt = self.root / 'direct.txt'
        prompt.write_text('hello')
        metadata = self.root / 'native.json'
        proc = self.cli('run', 'worker', '--prompt-file', str(prompt), '--workspace', str(self.root),
                        '--review', '--session-result', str(metadata))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), 'native reply')
        self.assertEqual(json.loads(metadata.read_text())['session_id'], self.native_id)
        self.assertEqual(metadata.stat().st_mode & 0o777, 0o600)

    def test_key_not_in_bridge_files(self):
        self.request()
        self.poll()
        for path in (self.home / 'bridge').rglob('*'):
            if path.is_file():
                self.assertNotIn(self.env['TEST_BOT_KEY'].encode(), path.read_bytes(), str(path))

    def test_symlink_escape_refused(self):
        link = self.root / 'escape'
        link.symlink_to('/')
        self.request(workspace=str(link))
        self.poll()
        self.assertEqual(self.invocations(), [])

    def test_followup_rechecks_policy(self):
        self.request()
        self.poll()
        p = self.home / 'bridge/config.json'
        cfg = json.loads(p.read_text()); cfg['accounts'] = ['code']; p.write_text(json.dumps(cfg))
        self.reply(bridge.MARKER + json.dumps(dict(id='second', action='send', session='discussion', prompt='Continue')))
        self.poll()
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.rows('jobs')[-1]['status'], 'failed')

    def test_crashed_parent_keeps_worker_lock_until_child_exits(self):
        self.request()
        hold = self.home / 'hold'
        hold.touch()
        self.addCleanup(lambda: hold.unlink(missing_ok=True))
        proc = subprocess.Popen([sys.executable, str(SCRIPTS / 'second_wind.py'), 'bridge', 'poll'],
                                env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 8
            while not self.invocations() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(len(self.invocations()), 1)
            proc.kill()
            proc.wait(timeout=2)
            attempt = self.cli('bridge', 'poll')
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn('already running', attempt.stderr)
        finally:
            hold.unlink(missing_ok=True)
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.cli('bridge', 'poll')
            if result.returncode == 0:
                break
            time.sleep(0.05)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.invocations()), 1)
        self.assertEqual(self.rows('jobs')[0]['status'], 'interrupted')

    def test_changed_request_with_same_id_not_executed(self):
        self.request()
        self.poll()
        self.request(prompt='Different task with reused id')
        self.poll()
        self.assertEqual(len(self.invocations()), 1)

    def test_work_disabled_policy(self):
        p = self.home / 'bridge/config.json'
        cfg = json.loads(p.read_text()); cfg['modes'] = ['review']; p.write_text(json.dumps(cfg))
        self.request(mode='work')
        self.poll()
        self.assertEqual(self.rows('jobs')[0]['status'], 'rejected')
        self.assertEqual(self.invocations(), [])

    def test_status_includes_native_session_metadata(self):
        self.request()
        self.poll()
        self.reply(bridge.MARKER + json.dumps(dict(id='status', action='status')))
        self.poll()
        payload = json.loads(self.rows('jobs')[-1]['result'])
        self.assertEqual(payload['sessions'][0]['native_id'], self.native_id)

    def test_removed_bot_does_not_execute_or_receive(self):
        self.request()
        self.send_failure = 503
        self.poll()
        p = self.home / 'bridge/config.json'
        cfg = json.loads(p.read_text()); cfg['bots'] = []; p.write_text(json.dumps(cfg))
        self.send_failure = 0
        self.poll()
        self.assertEqual(self.rows('outbox')[0]['status'], 'pending')
        self.assertEqual(self.messages, [])

    def test_service_restart_waits_and_keeps_key_out_of_plist(self):
        calls, prints = [], []
        def launch(command, **kwargs):
            calls.append(command)
            if command[1] == 'print':
                prints.append(True)
                return subprocess.CompletedProcess(command, 0 if len(prints) == 1 else 113, '', '')
            return subprocess.CompletedProcess(command, 0, '', '')
        with mock.patch.dict(os.environ, self.env, clear=True), \
             mock.patch.object(bridge.sys, 'platform', 'darwin'), \
             mock.patch.object(bridge.sw.GrokBot, 'identity', return_value={'email': 'user@example.com'}), \
             mock.patch.object(Path, 'home', return_value=self.root), \
             mock.patch.object(bridge.subprocess, 'run', side_effect=launch), \
             mock.patch.object(bridge.time, 'sleep'):
            bridge.service(SimpleNamespace(action='start'))
        self.assertEqual([c[1] for c in calls], ['bootout', 'print', 'print', 'bootstrap'])
        plist = self.root / 'Library/LaunchAgents' / (bridge.LABEL + '.plist')
        self.assertNotIn(self.env['TEST_BOT_KEY'], plist.read_text())
        key_file = self.home / 'bridge/service-key'
        self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(key_file.read_text(), self.env['TEST_BOT_KEY'])
