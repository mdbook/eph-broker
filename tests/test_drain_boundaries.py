"""Inert regressions at durable intake and worker retirement boundaries."""
import contextlib
import json
import logging
import sqlite3
import time
import unittest
from unittest.mock import patch

from test_drain import C, DrainTests, StateError, app, event, needs_mail_and_chat_rows, os, raises, ticket


class Interrupted(BaseException):
    """A process stops without returning an external-effect outcome."""


class BoundaryTests(DrainTests):
    def test_immediate_tfa_http_retry_after_launch_write_failure_is_held(self):
        b = self.broker()
        b.adapter._ticket_fetcher = lambda tid: ticket('fleet')
        launches = []

        def launch(*args, **kwargs):
            launches.append('launch')
            with sqlite3.connect(self.path) as db:
                assert db.execute("SELECT phase FROM intake").fetchall() == [('dispatching',)]
            b.state.db.execute('PRAGMA query_only=ON')
            return object()

        with patch.object(app, 'check_hmac', return_value=(True, 'synthetic')), \
                patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app.subprocess, 'Popen', side_effect=launch):
            assert self.handler(b, '/event', event(9201, assignees=['fleet'])).do_POST()[0] == 503
            b = self.restart(b)
            assert b.drain_status()['dispatching'] == 1
            assert self.handler(b, '/health').do_GET()[0] == 503
            self.handler(b, '/event', event(9201, assignees=['fleet'])).do_POST()
            self.pump(b)
        assert launches == ['launch']

    def test_immediate_tfa_crash_before_receipt_persistence_is_held(self):
        b = self.broker()
        b.adapter._ticket_fetcher = lambda tid: ticket('fleet')
        launches = []

        def launch(*args, **kwargs):
            launches.append('launch')
            raise Interrupted()

        with patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app.subprocess, 'Popen', side_effect=launch):
            with raises(Interrupted):
                b.ingest(event(9202, assignees=['fleet']))
        b = self.restart(b)
        assert b.drain_status()['dispatching'] == 1
        assert launches == ['launch']

    def test_fresh_tfa_waits_for_pending_fifo_head(self):
        b = self.broker()
        b.adapter._ticket_fetcher = lambda tid: ticket('fleet')
        b.set_drain(True)
        b.ingest(event(9203))
        b.set_drain(False)
        b.tick()
        assert 'vikunja:task:9203' in b.coalescer.pending
        launched = []
        with patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app, '_tfa_self_assign', return_value=None), \
                patch.object(b.adapter.tracker('vikunja:task:9204'), 'comment', return_value=True), \
                patch.object(app.subprocess, 'Popen', side_effect=lambda *a, **k: launched.append(len(self.calls)) or object()):
            b.ingest(event(9204, assignees=['fleet']))
            assert launched == []
            assert b.drain_status()['queued'] == 1
            b.tick()
        assert launched == [1]

    def test_same_subject_pending_burst_still_collects(self):
        b = self.broker()
        key = b.ingest(event(9205))
        b.ingest(event(9205, detail='second'))
        assert len(b.coalescer.pending[key]['events']) == 2
        assert b.drain_status()['queued'] == 0

    def _buffered_retirement(self, source, method):
        if source in ('gmail', 'zulip'):
            needs_mail_and_chat_rows()
        b = self.broker()
        if source == 'gmail':
            first = {'source': 'gmail', 'account': 'primary', 'event_name': 'gmail.new', 'doer': 'owner'}
        elif source == 'zulip':
            first = {'source': 'zulip', 'bot': 'test-chat', 'sender_id': '9', 'msg_id': '201',
                     'event_name': 'zulip.dm', 'doer': 'zulip:9', 'content': 'first private body'}
        else:
            first = event(9210)
        key = b.ingest(dict(first), internal=source == 'zulip')
        b.tick()
        followup = {**first, 'msg_id': '202', 'content': 'retained private followup', 'detail': 'followup'}
        b.ingest(followup, internal=source == 'zulip')
        assert len(b.coalescer.live[key]['fwd_buffer']) == 1
        b.set_drain(True)
        if method == 'finish_close':
            b.coalescer.begin_close(key)
        # The callback runs after the removal commit, before any caller can rearm.
        def checkpoint(_key):
            code, body = self.handler(b, '/health').do_GET()
            assert code == 200 and body['live_workers'] == 0
            assert body['drain']['pending'] == 1
            with sqlite3.connect(self.path) as db:
                import json
                saved = json.loads(db.execute("SELECT value FROM state WHERE name='scheduler'").fetchone()[0])
            assert key in dict(saved['pending'])
            assert key not in dict(saved['active'])
            raise Interrupted()

        with patch.object(b.coalescer, '_notify_close', side_effect=checkpoint):
            with raises(Interrupted):
                getattr(b.coalescer, method)(key)
        b = self.restart(b)
        pending = b.coalescer.pending[key]
        assert pending['events'] == [followup]
        assert b.route_stamps[key] == pending['row']
        assert not b.coalescer.recovery
        self.pump(b)
        assert len(self.calls) == 1
        b.set_drain(False)
        self.pump(b)
        assert len(self.calls) == 2

    def test_force_pop_commits_buffer_before_alert_or_rearm(self):
        self._buffered_retirement('vikunja', 'force_pop')

    def test_self_settle_gmail_commits_buffer_before_rearm(self):
        self._buffered_retirement('gmail', 'settle_self')

    def test_self_settle_zulip_commits_buffer_before_rearm(self):
        self._buffered_retirement('zulip', 'settle_self')

    def test_clean_close_gmail_commits_buffer_before_rearm(self):
        self._buffered_retirement('gmail', 'finish_close')

    def test_clean_close_zulip_commits_buffer_before_rearm(self):
        self._buffered_retirement('zulip', 'finish_close')

    def test_terminal_ticket_settle_keeps_terminal_drop_policy(self):
        b = self.broker()
        key = b.ingest(event(9211))
        b.tick()
        b.ingest(event(9211, detail='terminal noise'))
        b.coalescer.settle_self(key)
        b = self.restart(b)
        assert key in b.coalescer.completed
        assert key not in b.coalescer.pending

    def test_force_close_caller_does_not_duplicate_atomic_rearm(self):
        b = self.broker()
        key = b.ingest(event(9212))
        b.tick()
        b.ingest(event(9212, detail='one followup'))
        b.set_drain(True)
        with patch.object(b.adapter, 'teardown'), patch.object(b.liveness, 'alert_ops'):
            b.liveness._force_close(key, 0, 'synthetic force close')
            for t in list(b.liveness._dispatch):
                t.join(timeout=5)
        assert len(b.coalescer.pending[key]['events']) == 1
        b = self.restart(b)
        assert len(b.coalescer.pending[key]['events']) == 1

    def test_retirement_interrupted_checkpoint_rolls_back_to_held_active(self):
        b = self.broker()
        key = b.ingest(event(9213))
        b.tick()
        b.ingest(event(9213, detail='must survive transfer rollback'))
        checkpoint = b.coalescer._checkpoint
        def interrupt():
            checkpoint()
            raise Interrupted()
        with patch.object(b.coalescer, '_checkpoint', side_effect=interrupt):
            with raises(Interrupted):
                b.coalescer.force_pop(key)
        b = self.restart(b)
        assert key not in b.coalescer.pending
        assert len(b.coalescer.recovery[key]['events']) == 2
        assert self.handler(b, '/health').do_GET()[0] == 503

    def _mention(self, assign):
        b = self.broker()
        mh = app.mention_handoff
        class InlineThread:
            def __init__(self, target, args=(), **kwargs):
                self.target, self.args = target, args
            def start(self):
                self.target(*self.args)
            def join(self, timeout=None):
                pass
            def is_alive(self):
                return False
        self.mention_patchers = [
            patch.dict(os.environ, {'MENTION_HANDOFF_ENABLED': '1', 'COMMENT_RESPAWN_ENABLED': '0'}),
            patch.object(mh, 'MENTION_USER', 'dev'), patch.object(mh, 'MENTION_UID', 913),
            patch.object(mh, 'MENTION_HANDOFF_PROJECTS', frozenset({9999})),
            patch.object(mh.threading, 'Thread', InlineThread),
            patch.object(b.mention_handoff, '_assign', side_effect=assign)]
        for p in self.mention_patchers:
            p.start()
        b.set_drain(True)
        b.ingest(event(9220, event_name='task.comment.created', assignees=[], project_id=9999,
                       comment='<mention-user data-id="dev">take this</mention-user>'))
        b.set_drain(False)
        return b

    def tearDown(self):
        for p in reversed(getattr(self, 'mention_patchers', [])):
            p.stop()
        super().tearDown()

    def test_mention_interruption_before_assignment_retains_intent(self):
        def assign(*args):
            raise Interrupted()
        b = self._mention(assign)
        class DeferredThread:
            def __init__(self, **kwargs):
                pass
            def start(self):
                pass
        with patch.object(app.mention_handoff.threading, 'Thread', DeferredThread):
            with raises(Interrupted):
                b.tick()
        b = self.restart(b)
        assert b.drain_status()['dispatching'] == 1
        assert self.handler(b, '/health').do_GET()[0] == 503

    def _notices(self, b):
        """Collect what a known failure tells the ticket and ops, instead of sending it."""
        comments, alerts = [], []
        b.adapter._comment_poster = lambda tid, body, rid: comments.append((tid, body)) or True
        b.adapter._alert_ops = lambda msg, subject=None: alerts.append(msg) or True
        return comments, alerts

    def test_failed_assignment_is_reported_and_other_tickets_run(self):
        def refuse(*args):
            raise OSError('made-up tracker failure')
        for assign in (lambda *args: False, refuse):
            b = self._mention(assign)
            comments, alerts = self._notices(b)
            b.ingest(event(9221))
            self.pump(b)
            b.notice_thread.join(5)
            assert [key for key, _ in self.calls] == ['vikunja:task:9221']
            status = b.drain_status()
            assert status['error'] is None and status['dispatching'] == status['queued'] == 0
            assert [tid for tid, _ in comments] == [9220] and 'assign' in comments[0][1]
            assert len(alerts) == 1 and 'vikunja:task:9220' in alerts[0]
            self.tearDown()
            self.mention_patchers = []
            self.setUp()

    def test_failed_launcher_is_reported_and_other_tickets_run(self):
        b = self.broker()
        b.adapter._ticket_fetcher = lambda tid: ticket('fleet')
        comments, alerts = self._notices(b)
        with patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app.subprocess, 'Popen', side_effect=FileNotFoundError('made-up <launcher>')) as launch:
            b.ingest(event(9240, assignees=['fleet']))
            b.ingest(event(9241))
            self.pump(b)
            b.notice_thread.join(5)
            assert launch.call_count == 1 and 'vikunja:task:9240' not in b._tfa_launched
        assert [key for key, _ in self.calls] == ['vikunja:task:9241']
        assert b.drain_status()['error'] is None and b.drain_status()['dispatching'] == 0
        assert [tid for tid, _ in comments] == [9240] and 'made-up &lt;launcher&gt;' in comments[0][1]
        assert len(alerts) == 1 and 'vikunja:task:9240' in alerts[0]

    def test_wrong_typed_event_fields_are_refused_before_queueing(self):
        b = self.broker()
        bad = [{'run_id': ['made-up']}, {'run_id': {'a': 1}}, {'run_id': 7}, {'source': ['vikunja']},
               {'event_name': ['task.updated']}, {'doer': {'username': 'owner'}}, {'task_id': 9260.5},
               {'task_id': True}, {'task_id': [9260]}, {'comment': 5}, {'comment_id': {}}, {'assignees': 5},
               {'labels': {'title': 'x'}}, {'labels': [['x']]}, {'label_ids': 3}, {'done': 'yes'},
               {'account': ['primary']}, {'extra': {'deep': [float('nan')]}}, {'extra': float('inf')}]
        with patch.object(app, 'check_hmac', return_value=(True, 'synthetic')):
            def post(evt):
                replies = []
                handler = self.handler(b, '/event', evt)
                handler._reply = lambda code, body: replies.append((code, body))
                handler.do_POST()
                return replies[0]
            for fields in bad:
                code, body = post({**event(9260), **fields})
                assert code == 400 and body['ok'] is False, (fields, code, body)
                assert next(iter(fields)) in body['error'] or 'finite' in body['error'], body
                assert b.state.head() is None and b.state.error is None, fields
            # What taps really send still passes: nulls, ids as text, label objects.
            assert post(event(9261, task_id='9261', run_id=None, labels=[{'title': 'x', 'id': 3}, None],
                              label_ids=[3], done=False, comment_id=None))[0] == 200
        self.pump(b)
        assert [key for key, _ in self.calls] == ['vikunja:task:9261']

    def _lock_is_free(self, b):
        """Can another thread take the scheduler lock right now?"""
        got = []

        def probe():
            got.append(b.coalescer.lock.acquire(timeout=1))
            if got[0]:
                b.coalescer.lock.release()
        t = app.threading.Thread(target=probe)
        t.start()
        t.join(5)
        return got == [True]

    def test_tickets_are_fetched_outside_the_scheduler_lock(self):
        def comment(tid):
            return event(tid, event_name='task.comment.created', assignees=[], comment='<p>again</p>', comment_id=tid)
        kinds = {'comment': lambda b: b.ingest(comment(9610)), 'rerun': lambda b: b.ops_rerun(9610),
                 'fleet': lambda b: b.ingest(event(9610, assignees=['fleet']))}
        for policy in ('fifo', 'reviews-first'):
            for queued in (False, True):
                for name, send in kinds.items():
                    b, free = self.broker(), []
                    b.adapter.dispatch_context = lambda key, brief: (None, False)
                    b.adapter._ticket_fetcher = lambda tid: free.append(self._lock_is_free(b)) or ticket(
                        'fleet' if name == 'fleet' else 'dev')
                    with patch.dict(os.environ, {'DISPATCH_PRIORITY': policy}), \
                            patch.object(app, '_live_tfa_session', return_value=False), \
                            patch.object(app, '_tfa_self_assign', return_value=None), \
                            patch.object(b.adapter.tracker('vikunja:task:9610'), 'comment', return_value=True), \
                            patch.object(app.subprocess, 'Popen', return_value=object()) as launch:
                        b.set_drain(queued)
                        send(b)
                        assert not (queued and free), 'a queued event reads its ticket when it is handled'
                        b.set_drain(False)
                        b.tick()
                        assert free == [True], (policy, queued, name, free)
                        assert b.state.status()['queued'] == 0
                        started = launch.called if name == 'fleet' else (
                            'vikunja:task:9610' in {*b.coalescer.pending, *b.coalescer.live})
                        assert started, (policy, queued, name)
                    self.tearDown()
                    self.setUp()

    def test_cd_retry_escalation_waits_longer_each_time_and_sends_outside_the_lock(self):
        b = self.broker()
        key, now, up, sent = 'mr:made-up/app!9270', [1000.0], [False], []

        def sink(name):
            sent.append((name, self._lock_is_free(b)))
            return up[0]

        def tick():
            b.tick()
            if b._cd_retry_thread:
                b._cd_retry_thread.join(10)
        b._cd_retry_pending[key] = {'evt': {'source': 'mr', 'event_name': 'mr.opened', 'project': 'made-up/app',
                                            'mr_iid': 9270, 'task_id': 9270}, 'queued_at': 1000.0}
        with patch.object(app.time, 'time', side_effect=lambda: now[0]), \
                patch.object(b, '_cd_retry_deliver', return_value=False) as deliver, \
                patch.object(app.notify, 'wake_ops', side_effect=lambda text, subject=None: sink('dm')), \
                patch.object(app.poster, 'post_comment', side_effect=lambda *a: sink('comment')):
            tick()
            tick()
            assert sent == [('dm', True), ('comment', True)], sent
            for delay in app.CD_RETRY_DELAYS_S:
                sent.clear()
                now[0] += delay - 1
                tick()
                assert sent == [], delay
                now[0] += 1
                tick()
                assert sent == [('dm', True), ('comment', True)], (delay, sent)
            up[0] = True
            now[0] += app.CD_RETRY_DELAYS_S[-1]
            tick()
            assert key not in b._cd_retry_pending and b.state.get('cd_retry_pending') == {}
            assert deliver.call_count == 1

    def test_state_is_checked_again_after_the_ticket_fetch(self):
        """A drain, or a run that started while the ticket was being read, still counts."""
        b = self.broker()
        b.adapter._ticket_fetcher = lambda tid: b.set_drain(True) and ticket()
        assert b.ops_rerun(9610)[0] == 202
        assert b.drain_status()['queued'] == 1 and not b.coalescer.pending
        b = self.restart(b)
        b.adapter._ticket_fetcher = lambda tid: b.coalescer.on_event(event(9610)) and ticket()
        b.set_drain(False)
        b.tick()
        assert b.state.get('last_rerun_result')['status'] == 409
        self.pump(b)
        assert [key for key, _ in self.calls] == ['vikunja:task:9610']

    def _stuck(self, b, tid=9250):
        """One event whose handling raises, after it already changed the scheduler's memory."""
        real = b._ingest

        def fail(evt, internal=False):
            real(evt, internal=internal)
            raise TypeError('made-up handling failure')
        with patch.object(b, '_ingest', side_effect=fail):
            with raises(TypeError):
                b.ingest(event(tid))
        return b.state.status()['dispatching_ids'][0]

    def test_reconcile_settles_a_stuck_intake_row_without_a_restart(self):
        for decision, restart in (('retry', False), ('abandon', False), ('retry', True), ('abandon', True)):
            self.calls.clear()
            b = self.broker()
            row = self._stuck(b)
            if restart:
                b = self.restart(b)
            else:
                with raises(StateError):
                    b.tick()
            for bad in ((row, 'maybe', '', 400), (str(row), 'retry', '', 400), (True, 'retry', '', 400),
                        (row, 'retry', 3, 400), (row + 1, 'retry', '', 409)):
                assert b.reconcile_intake(*bad[:3])[0] == bad[3], bad
            assert b.state.status()['dispatching_ids'] == [row]
            logged = []
            with patch.object(app.log, 'info', side_effect=lambda fmt, *a: logged.append(fmt % a)):
                code, out = b.reconcile_intake(row, decision, 'made-up\nreason')
            assert code == 200 and out['subject_key'] == 'vikunja:task:9250', out
            assert out['error'] is None and out['dispatching'] == 0
            audit = [line for line in logged if 'RECONCILE-REQ' in line]
            assert len(audit) == 1 and f'intake={row}' in audit[0] and 'result=settled' in audit[0]
            assert 'made-up reason' in audit[0]
            assert b.reconcile_intake(row, decision)[0] == 409
            b.ingest(event(9251))
            self.pump(b)
            expected = ['vikunja:task:9250'] * (decision == 'retry') + ['vikunja:task:9251']
            assert [key for key, _ in self.calls] == expected, (decision, restart)
            self.tearDown()
            self.setUp()

    def test_reconcile_never_lifts_a_journal_error(self):
        b = self.broker()
        row = self._stuck(b)
        b.state.error = 'journal I/O failed'
        with raises(StateError):
            b.reconcile_intake(row, 'retry')
        assert b.state.status()['dispatching_ids'] == [row]

    def test_reconcile_intake_over_http(self):
        b = self.broker()
        row = self._stuck(b)
        with patch.dict(os.environ, {app.RERUN_TOKEN_ENV: 'made-up-admin'}):
            headers = {'X-Broker-Rerun-Token': 'made-up-admin'}
            body = {'intake_id': row, 'decision': 'abandon'}
            assert self.handler(b, '/reconcile', body).do_POST()[0] == 401
            assert self.handler(b, '/reconcile', {**body, 'subject_key': 'x'}, headers).do_POST()[0] == 400
            assert self.handler(b, '/reconcile', {**body, 'note': None}, headers).do_POST()[0] == 400
            assert self.handler(b, '/reconcile', body, headers).do_POST()[0] == 200
        assert self.handler(b, '/health').do_GET()[0] == 200

    def test_stuck_intake_alerts_ops_once_with_a_growing_delay(self):
        b = self.broker()
        row = self._stuck(b)
        for restarted in (False, True):
            if restarted:
                b = self.restart(b)
            alerts, up, now = [], [False], [1000.0]
            b.adapter._alert_ops = lambda msg, subject=None: alerts.append(msg) or up[0]

            def tick():
                try:
                    b.tick()
                except StateError:
                    assert not restarted
                b._stuck_alert_thread.join(5)
            with patch.object(app.time, 'time', side_effect=lambda: now[0]):
                tick()
                tick()
                assert len(alerts) == 1 and f'"intake_id": {row}' in alerts[0]
                now[0] += C.TRY_NOTICE_BACKOFF[0]
                tick()
                now[0] += C.TRY_NOTICE_BACKOFF[0]
                tick()
                assert len(alerts) == 2, 'the second delay is longer'
                up[0] = True
                now[0] += C.TRY_NOTICE_BACKOFF[1]
                tick()
                now[0] += 100000
                tick()
                assert len(alerts) == 3, 'delivered once, then quiet'

    def test_mention_receipt_failure_after_assignment_remains_held(self):
        calls = []
        def assign(*args):
            calls.append(args)
            b.state.db.execute('PRAGMA query_only=ON')
            return True
        b = self._mention(assign)
        with raises(StateError):
            b.tick()
        b = self.restart(b)
        assert calls == [(9220, 913)]
        assert b.drain_status()['dispatching'] == 1

    def test_mention_known_success_finishes_only_after_assignment(self):
        calls = []
        def assign(*args):
            with sqlite3.connect(self.path) as db:
                assert db.execute("SELECT phase FROM intake").fetchall() == [('dispatching',)]
            calls.append(args)
            return True
        b = self._mention(assign)
        b.tick()
        assert calls == [(9220, 913)]
        b = self.restart(b)
        assert b.drain_status()['dispatching'] == 0
        # HTTP retries with the old assignee snapshot must honor the committed TTL receipt.
        with patch.object(b.mention_handoff, '_assign', side_effect=AssertionError('duplicate assignment')):
            b.ingest(event(9220, event_name='task.comment.created', assignees=[], project_id=9999,
                           comment='<mention-user data-id="dev">take this</mention-user>'))
        assert b.drain_status()['dispatching'] == 0

    def test_duplicate_queued_rerun_refusal_does_not_hold_unrelated_follower(self):
        b = self.broker()
        b.set_drain(True)
        with patch.dict(os.environ, {app.RERUN_TOKEN_ENV: 'synthetic-admin'}):
            headers = {'X-Broker-Rerun-Token': 'synthetic-admin'}
            replies = []
            for _ in range(2):
                handler = self.handler(b, '/rerun', {'task_id': 9610, 'note': 'retry'}, headers)
                handler._reply = lambda code, body: replies.append((code, body))
                handler.do_POST()
            assert [code for code, _ in replies] == [202, 202]
        b.ingest(event(9230))
        b.set_drain(False)
        self.pump(b)
        assert [key for key, _ in self.calls] == ['vikunja:task:9610', 'vikunja:task:9230']
        status = b.drain_status()
        assert status['error'] is None and status['dispatching'] == status['queued'] == 0
        outcome = b.state.get('last_rerun_result')
        assert outcome['status'] == 409 and outcome['result']['ok'] is False

    def test_queued_rerun_becoming_ineligible_has_durable_terminal_result(self):
        b = self.broker()
        b.set_drain(True)
        assert b.ops_rerun(9610)[0] == 202
        b.ingest(event(9231))
        b.adapter._ticket_fetcher = lambda tid: ticket().replace('**done:** false', '**done:** true')
        b.set_drain(False)
        self.pump(b)
        assert [key for key, _ in self.calls] == ['vikunja:task:9231']
        b = self.restart(b)
        assert b.state.get('last_rerun_result')['status'] == 409
        assert b.drain_status()['error'] is None and b.drain_status()['dispatching'] == 0

    def test_unexpected_queued_rerun_failure_still_holds_for_reconciliation(self):
        b = self.broker()
        b.set_drain(True)
        b.ops_rerun(9610)
        b.set_drain(False)
        with patch.object(b, '_ops_rerun', return_value=(500, {'ok': False, 'error': 'unknown'})):
            with raises(StateError):
                b.tick()
        b = self.restart(b)
        assert b.drain_status()['dispatching'] == 1
        assert self.handler(b, '/health').do_GET()[0] == 503

    # ---- the ticket as it is when queued work starts decides, on the fleet route and on the code route ----
    @contextlib.contextmanager
    def _route(self, assignee, policy):
        """A broker whose starts on this route are counted: launcher calls for fleet, worktree cuts of the real
        worker setup for dev and eph. state['rows'] lists the row of each start. Yields (broker, ticket state,
        starts, run), where run() ticks at a moved clock."""
        starts, now = [], [time.time()]
        state = {'assignees': [assignee], 'labels': [], 'done': False, 'readable': True, 'rows': []}

        def fetch(tid):
            if not state['readable']:
                return None
            names = json.dumps([{'id': 1, 'username': a} for a in state['assignees']], indent=2)
            labels = json.dumps([{'id': 1, 'title': name} for name in state['labels']], indent=2)
            return (f'**id:** {tid}\n**title:** fix\n**description:** <p>repo: /srv/git/sample-app</p>\n'
                    f"**done:** {str(state['done']).lower()}\n**assignees:** {names}\n"
                    + (f'**labels:** {labels}\n' if state['labels'] else '') +
                    '**hex_color:** \n**created_by:** {\n  "id": 6,\n  "username": "owner"\n}\n')

        def cut(key, *args, **kwargs):
            starts.append(key)
            state['rows'].append(b.route_stamps.get(key))
            raise RuntimeError('made-up stop at the worktree cut')

        def launch(argv, **kwargs):
            if argv[0] != app.SPAWN_SH:
                raise FileNotFoundError(argv[0])          # worker setup also asks git; nothing real runs here
            starts.append('vikunja:task:' + argv[-2].rsplit('-', 1)[1])
            state['rows'].append('tfa')
            return object()

        b = self.broker()
        del b.adapter.spawn                      # the real one: setup runs in its own thread
        b.adapter.dispatch_context = lambda key, brief: (None, False)
        b.adapter._ticket_fetcher, b.adapter._ticket_fetch_sleep = fetch, lambda s: None

        def run(seconds=0, n=4):
            now[0] += seconds
            for _ in range(n):
                b.tick()
                deadline = time.monotonic() + 5
                while b.coalescer._dispatch_resolving and time.monotonic() < deadline:
                    time.sleep(0.001)                     # reviews-first holds new work during this lookup
                for t in list(b.adapter._threads.values()):
                    t.join(10)
                    assert not t.is_alive()
        with patch.dict(os.environ, {'DISPATCH_PRIORITY': policy, 'REPO_INFER_ENABLED': '0'}), \
                patch.object(app.time, 'time', side_effect=lambda: now[0]), \
                patch.object(app.routing, 'code_repo_allowed', return_value=True), \
                patch.object(app.routing, 'general_repo_allowed', return_value=True), \
                patch.object(app.routing, 'resolve_model', return_value='claude-sonnet-5'), \
                patch.object(b.adapter.worktree_mgr, 'make', side_effect=cut), \
                patch.object(b.adapter.worktree_mgr, 'remove'), \
                patch.object(b.adapter, '_flush_ops'), \
                patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app, '_tfa_self_assign', return_value=None), \
                patch.object(b.adapter.tracker('vikunja:task:9300'), 'comment', return_value=True), \
                patch.object(app.subprocess, 'Popen', side_effect=launch):
            yield b, state, starts, run

    def _each_route(self, check):
        for assignee in ('fleet', 'dev'):
            for policy in ('fifo', 'reviews-first'):
                with self._route(assignee, policy) as env:
                    try:
                        check(assignee, *env)
                    except AssertionError as e:
                        raise AssertionError(f'{assignee} route, {policy}: {e}') from e
                self.tearDown()
                self.setUp()

    def _dropped_in_drain(self, change, reason):
        def check(assignee, b, state, starts, run):
            b.set_drain(True)
            b.ingest(event(9300, assignees=[assignee]))
            state.update(change)
            with self._logged() as lines:
                b.set_drain(False)
                run()
                run(600)
            assert starts == [], starts
            assert not b.coalescer.pending and not b.coalescer.live and b.state.status()['queued'] == 0
            drops = [line for line in lines if 'DROP' in line]
            assert len(drops) == 1 and reason in drops[0] and 'vikunja:task:9300' in drops[0], drops
            # Assigned and open again: a new event starts it, so the drop did not poison the ticket.
            state.update(assignees=[assignee], labels=[], done=False)
            b.ingest(event(9300, assignees=[assignee]))
            run()
            assert starts == ['vikunja:task:9300'], starts
        self._each_route(check)

    @contextlib.contextmanager
    def _logged(self):
        lines = []
        handler = logging.Handler()
        handler.emit = lambda record: lines.append(record.getMessage())
        root = logging.getLogger('eph-broker')
        level = root.level
        root.setLevel(logging.INFO)
        root.addHandler(handler)
        try:
            yield lines
        finally:
            root.removeHandler(handler)
            root.setLevel(level)

    def test_ticket_closed_in_a_drain_starts_nothing(self):
        self._dropped_in_drain({'done': True}, 'done')

    def test_ticket_unassigned_in_a_drain_starts_nothing(self):
        self._dropped_in_drain({'assignees': []}, 'no longer assigned')

    def test_ticket_handed_to_someone_else_in_a_drain_starts_nothing(self):
        self._dropped_in_drain({'assignees': ['owner']}, 'no longer assigned')

    def test_ticket_still_open_after_a_drain_starts_once(self):
        def check(assignee, b, state, starts, run):
            b.set_drain(True)
            for _ in range(3):
                b.ingest(event(9300, assignees=[assignee]))
            b.set_drain(False)
            run()
            run(60)
            assert starts == ['vikunja:task:9300'], starts
            assert b.state.status()['queued'] == 0
        self._each_route(check)

    def test_unreadable_ticket_is_kept_and_starts_once_when_readable(self):
        def check(assignee, b, state, starts, run):
            alerts = []
            b.adapter._alert_ops = lambda msg, subject=None: alerts.append(msg) or True
            readable, reads = b.adapter._ticket_fetcher, []
            b.adapter._ticket_fetcher = lambda tid: reads.append(tid) or (None if tid == 9300 and not state['readable']
                                                                          else readable(9300))
            state['readable'] = False
            b.set_drain(True)
            b.ingest(event(9300, assignees=[assignee]))
            b.set_drain(False)
            run()
            first = reads.count(9300)
            run()
            assert first and reads.count(9300) == first, 'no new read before the delay is over'
            for seconds in (5, 30, 60, 300, 300):
                run(seconds)
            assert starts == [], starts
            assert b.state.status()['queued'] + len(b.coalescer.pending) == 1, 'the event is kept'
            assert b.state.error is None and not b.coalescer.recovery
            for t in app.threading.enumerate():
                if t.name == 'unread-ticket-alert':
                    t.join(5)
            assert len(alerts) == 1 and '9300' in alerts[0], alerts
            state['readable'] = True
            run(300)
            run(300)
            assert starts == ['vikunja:task:9300'], starts
            assert b.state.status()['queued'] == 0 and not b.coalescer.pending
        self._each_route(check)

    def test_unreadable_ticket_does_not_hold_up_others_and_survives_a_restart(self):
        def check(assignee, b, state, starts, run):
            fetch = b.adapter._ticket_fetcher
            b.adapter._ticket_fetcher = lambda tid: None if tid == 9300 else fetch(tid)
            b.set_drain(True)
            b.ingest(event(9300, assignees=[assignee]))
            b.ingest(event(9301, assignees=[assignee]))
            b.set_drain(False)
            run()
            assert starts == ['vikunja:task:9301'], starts
            b = self.restart(b)
            assert b.state.status()['queued'] + len(b.coalescer.pending) == 1
            assert not b.coalescer.recovery
        self._each_route(check)

    def test_event_that_finds_its_ticket_unreadable_outside_a_drain_is_kept(self):
        def check(assignee, b, state, starts, run):
            state['readable'] = False
            b.ingest(event(9300, assignees=[assignee]))
            run()
            assert starts == [], starts
            state['readable'] = True
            run(5)
            assert starts == ['vikunja:task:9300'], starts
        self._each_route(check)

    def test_queued_comment_and_rerun_wait_for_a_readable_ticket(self):
        comment = event(9300, event_name='task.comment.created', assignees=[], comment='<p>again</p>', comment_id=9300)
        for policy in ('fifo', 'reviews-first'):
            for send in (lambda b: b.ingest(dict(comment)), lambda b: b.ops_rerun(9300)):
                with self._route('dev', policy) as (b, state, starts, run):
                    state['readable'] = False
                    b.set_drain(True)
                    send(b)
                    b.set_drain(False)
                    run()
                    assert starts == [] and b.state.status()['queued'] == 1, (policy, starts)
                    state['readable'] = True
                    run(5)
                    assert starts == ['vikunja:task:9300'], (policy, starts)
                self.tearDown()
                self.setUp()

    def test_ticket_blocked_in_a_drain_starts_nothing(self):
        self._dropped_in_drain({'labels': ['Blocked']}, 'hold label')

    def _all_dropped(self, b):
        return not b.coalescer.pending and not b.coalescer.live and b.state.status()['queued'] == 0

    def test_ticket_blocked_while_unreadable_starts_nothing_and_stays_held(self):
        def check(assignee, b, state, starts, run):
            state['readable'] = False
            b.ingest(event(9300, assignees=[assignee]))
            run()
            b.ingest(event(9300, assignees=[assignee], labels=['blocked']))
            state['labels'] = ['blocked']
            run()
            assert self._all_dropped(b), 'the hold drops what was kept'
            state['readable'] = True
            run(300)
            run(300)
            assert starts == [], starts
            assert b._held_tickets == {'vikunja:task:9300'} == set(b.state.get('held_tickets'))
            sparse = event(9300)
            del sparse['assignees'], sparse['labels']
            b.ingest(sparse)
            run()
            assert starts == [] and b._held_tickets, 'an update without labels does not release it'
            state['labels'] = []
            b.ingest(event(9300, assignees=[assignee]))
            run()
            assert starts == ['vikunja:task:9300'] and not b._held_tickets, starts
        self._each_route(check)

    def test_hold_that_arrives_during_the_failing_read_is_not_armed_again(self):
        for policy in ('fifo', 'reviews-first'):
            with self._route('dev', policy) as (b, state, starts, run):
                def fetch(tid):
                    b._hold_ticket('vikunja:task:9300', event(9300, labels=['blocked']))

                b.adapter._ticket_fetcher = fetch
                b.ingest(event(9300, assignees=['dev']))
                run()
                assert self._all_dropped(b) and b._held_tickets, (policy, b.coalescer.pending)
            self.tearDown()
            self.setUp()

    def test_rerun_of_a_held_ticket_is_refused(self):
        with self._route('dev', 'reviews-first') as (b, state, starts, run):
            state['labels'] = ['blocked']
            code, body = b.ops_rerun(9300)
            assert code == 409 and 'hold label' in body['error'], (code, body)
            run()
            assert starts == [] and self._all_dropped(b)

    def test_ticket_moved_to_another_row_in_a_drain_starts_there_once(self):
        ui = app.routing.CODE_UI_ROW_LABEL
        moves = (  # assignees and labels before, the same after, the row that starts
            (['dev'], [], ['eph'], [], 'general'),
            (['dev'], [], ['fleet'], [], 'tfa'),
            ([], [ui], ['dev'], [], 'code'),
            (['fleet'], [], ['dev'], [], 'code'),
            (['fleet'], [], ['eph'], [], 'general'))
        for before, old_labels, after, new_labels, row in moves:
            for policy in ('fifo', 'reviews-first'):
                for told in (False, True):       # does the event of the move itself wait in the queue too?
                    with self._route(None, policy) as (b, state, starts, run):
                        b.set_drain(True)
                        b.ingest(event(9300, assignees=before, labels=old_labels))
                        if told:
                            b.ingest(event(9300, assignees=after, labels=new_labels))
                        state.update(assignees=after, labels=new_labels)
                        b.set_drain(False)
                        run()
                        run(60)
                        case = (before, old_labels, after, policy, told, state['rows'])
                        assert state['rows'] == [row], case
                        assert self._all_dropped(b) and not b.route_stamps and not b.coalescer.recovery, case
                    self.tearDown()
                    self.setUp()

    def test_moved_ticket_never_keeps_the_trust_of_the_old_event(self):
        """An infra row grants live writes by the doer who assigned it: here nobody knows who that was."""
        for told in (False, True):
            with self._route('dev', 'reviews-first') as (b, state, starts, run):
                briefs, real = [], b.adapter.spawn
                b.adapter.spawn = lambda key, brief: briefs.append(brief) or real(key, brief)
                b.set_drain(True)
                b.ingest(event(9300, assignees=['dev']))
                if told:
                    b.ingest(event(9300, assignees=['eph'], doer='mover'))
                state['assignees'] = ['eph']
                b.set_drain(False)
                run()
                assert [x['last_doer'] for x in briefs][-1] == ('mover' if told else app.MOVED_DOER), briefs
            self.tearDown()
            self.setUp()

    def _each_journal(self, check):
        """check(b, state, starts, run, briefs) on a fleet ticket that cannot be read: with a journal under both
        policies, and without one. `briefs` collects what each worker start was given."""
        path = self.path
        for policy, journal in (('fifo', True), ('reviews-first', True), ('fifo', False)):
            self.path = path if journal else ''
            with self._route('fleet', policy) as (b, state, starts, run):
                briefs, real = [], b.adapter.spawn
                b.adapter.spawn = lambda key, brief: briefs.append(brief) or real(key, brief)
                assert (b.state is not None) == journal
                if not journal:
                    self.brokers = []            # tearDown closes journals; this broker has none
                state['readable'] = False
                try:
                    check(b, state, starts, run, briefs)
                    assert not b._kept_events and not b.coalescer.pending and not b._unread_since
                    assert not journal or b.state.status()['queued'] == 0
                except AssertionError as e:
                    raise AssertionError(f'{policy}, journal={journal}: {e}') from e
            self.tearDown()
            self.setUp()
            path = self.path

    def test_older_kept_event_never_follows_a_newer_one(self):
        """The doer of the last event gets the write grant of an infra row: it must be who moved the ticket there."""
        if 'INFRA_ASSIGNEE' not in vars(app.routing):
            raise unittest.SkipTest('no built-in infra row in this tree')
        infra = app.routing.INFRA_ASSIGNEE

        def check(times, window, b, state, starts, run, briefs):
            C.INITIAL_DEFAULT = window       # replayed, the older event joins the burst (10) or starts again (0)
            for _ in range(times):
                b.ingest(event(9300, assignees=['fleet'], doer='owner'))
            run()
            assert starts == [], starts
            state['assignees'] = [infra]
            b.ingest(event(9300, assignees=[infra], doer='mover'))
            state['readable'] = True
            run()                            # the older event still waits for its next read
            run(5)
            run(300)
            assert state['rows'] == ['infra'], state['rows']
            assert [x['last_doer'] for x in briefs] == ['mover'], briefs
        failed = []
        for times in (1, 2):
            for window in (0, 10):
                try:
                    self._each_journal(lambda *env: check(times, window, *env))
                except AssertionError as e:
                    failed.append(f'{times} kept, window {window}: {e}')
                    self.tearDown()
                    self.setUp()
        assert not failed, '\n'.join(failed)

    def test_kept_events_of_a_moved_ticket_lend_it_no_trust(self):
        """The event of the move itself never arrives, or waits behind the kept ones."""
        if 'INFRA_ASSIGNEE' not in vars(app.routing):
            raise unittest.SkipTest('no built-in infra row in this tree')
        infra = app.routing.INFRA_ASSIGNEE

        def check(told, b, state, starts, run, briefs):
            for _ in range(2):
                b.ingest(event(9300, assignees=['fleet'], doer='owner'))
            if told:
                b.state.enqueue('event', {'event': event(9300, assignees=[infra], doer='mover'), 'internal': False})
            state.update(assignees=[infra], readable=True)
            run(5)
            run(300)
            assert state['rows'] == ['infra'], state['rows']
            assert [x['last_doer'] for x in briefs] == ['mover' if told else app.MOVED_DOER], briefs
        self._each_journal(lambda *env: check(False, *env))
        self._each_journal(lambda b, *env: check(b.state is not None, b, *env))

    def test_rerun_drops_the_older_kept_event(self):
        def check(b, state, starts, run, briefs):
            b.ingest(event(9300, assignees=['fleet'], doer='mover'))
            run()
            state.update(assignees=['dev'], readable=True)
            b.ops_rerun(9300)
            run(5)
            run(300)
            assert state['rows'] == ['code'], state['rows']
            assert all(x['last_doer'] != 'mover' for x in briefs), briefs
        self._each_journal(check)

    def test_older_event_alone_still_starts_once(self):
        def check(b, state, starts, run, briefs):
            b.ingest(event(9300, assignees=['fleet'], doer='owner'))
            run()
            b.ingest(event(9300, assignees=[], doer='mover'))    # starts no route, so it replaces nothing
            run()
            assert starts == [], starts
            state['readable'] = True
            run(300)
            run(300)
            assert state['rows'] == ['tfa'], state['rows']
        self._each_journal(check)

    def test_newer_event_during_the_read_of_a_kept_one_replaces_it(self):
        """Without a journal the kept event is out for a read, lock released, when the newer one is dispatched."""
        self.path = ''
        with self._route('fleet', 'fifo') as (b, state, starts, run):
            self.brokers = []
            state['readable'] = False
            b.ingest(event(9300, assignees=['fleet']))
            fetch, briefs = b.adapter._ticket_fetcher, []

            def racing(tid):
                b.adapter._ticket_fetcher = fetch
                state.update(assignees=['dev'], readable=True)
                b.ingest(event(9300, assignees=['dev'], doer='mover'))
                return fetch(tid)

            b.adapter._ticket_fetcher = racing
            with patch.object(b.adapter, 'spawn', side_effect=lambda key, brief: briefs.append(brief)):
                run(5)
            assert [(x['last_doer'], x['n_events']) for x in briefs] == [('mover', 1)], briefs
            assert starts == [] and not b._kept_events

    def test_moved_ticket_without_a_journal_starts_there_once(self):
        with self._route('dev', 'reviews-first') as (b, state, starts, run):
            pass
        self.path = ''
        for after, row in (('eph', 'general'), ('fleet', 'tfa')):
            self.brokers = []
            with self._route('dev', 'reviews-first') as (b, state, starts, run):
                self.brokers = []                # tearDown closes journals; this broker has none
                assert b.state is None
                state['assignees'] = [after]
                b.ingest(event(9300, assignees=['dev']))
                run()
                run(60)
                assert state['rows'] == [row], (after, state['rows'])
                assert not b.coalescer.pending and not b._kept_events

    def test_ticket_unreadable_for_a_day_is_dropped_with_one_warning(self):
        def check(assignee, b, state, starts, run):
            state['readable'] = False
            b.set_drain(True)
            b.ingest(event(9300, assignees=[assignee]))
            b.ingest(event(9300, assignees=[assignee]))
            b.set_drain(False)
            with self._logged() as lines:
                run()
                run(23 * 3600)
                assert not self._all_dropped(b), 'kept for a day'
                run(3600)
                run(600)
            assert self._all_dropped(b), (b.coalescer.pending, b.state.status())
            drops = [line for line in lines if 'DROP' in line]
            assert len(drops) == 1 and '24 hours' in drops[0] and 'vikunja:task:9300' in drops[0], drops
            assert not b._unread_since and not b._unread_tickets
            # The day starts anew for a later event.
            b.ingest(event(9300, assignees=[assignee]))
            run()
            assert not self._all_dropped(b)
            state['readable'] = True
            run(5)
            assert starts == ['vikunja:task:9300'], starts
        self._each_route(check)

    def test_unreadable_day_is_counted_across_a_restart(self):
        for assignee in ('fleet', 'dev'):
            with self._route(assignee, 'reviews-first') as (b, state, starts, run):
                state['readable'] = False
                b.ingest(event(9300, assignees=[assignee]))
                run()
                first = dict(b._unread_since) or b.coalescer.pending['vikunja:task:9300']['unread_since']
                b = self.restart(b)
                again = dict(b._unread_since) or b.coalescer.pending['vikunja:task:9300']['unread_since']
                assert first and first == again, (assignee, first, again)
            self.tearDown()
            self.setUp()

    def test_live_comment_on_an_unreadable_ticket_is_still_rejected(self):
        with self._route('dev', 'reviews-first') as (b, state, starts, run):
            state['readable'] = False
            b.ingest(event(9300, event_name='task.comment.created', assignees=[], comment='<p>hi</p>', comment_id=1))
            assert b.state.status()['queued'] == 0 and b.rejected == 1

    def test_unreadable_ticket_without_a_journal_waits_in_memory(self):
        launched, now, readable = [], [time.time()], [False]
        b = app.Broker(state_path='')
        assert b.state is None
        b.adapter._ticket_fetcher = lambda tid: ticket('fleet') if readable[0] else None
        b.adapter._alert_ops = lambda msg, subject=None: True
        with patch.object(app.time, 'time', side_effect=lambda: now[0]), \
                patch.object(app, '_live_tfa_session', return_value=False), \
                patch.object(app, '_tfa_self_assign', return_value=None), \
                patch.object(b.adapter.tracker('vikunja:task:9610'), 'comment', return_value=True), \
                patch.object(app.subprocess, 'Popen', side_effect=lambda *a, **k: launched.append(a) or object()):
            b.ingest(event(9610, assignees=['fleet']))
            self.pump(b)
            now[0] += 5
            self.pump(b)
            assert launched == [] and len(b._kept_events) == 1
            readable[0] = True
            now[0] += 30
            self.pump(b)
        assert len(launched) == 1 and b._kept_events == []

    def test_durable_force_close_keeps_forward_only_comment_drop_policy(self):
        b = self.broker()
        key = b.ingest(event(9232))
        b.tick()
        b.ingest(event(9232, event_name='task.comment.created', comment_id=12, comment='ticket comment'))
        popped = b.coalescer.force_pop(key)
        assert popped['rearmed'] == 0
        b = self.restart(b)
        assert key not in b.coalescer.pending and key not in b.coalescer.recovery


if __name__ == '__main__':
    import sys
    import traceback
    import unittest
    failures, skipped = [], 0
    tests = sorted(n for n in BoundaryTests.__dict__ if n.startswith('test_'))
    for name in tests:
        fixture = BoundaryTests()
        fixture.setUp()
        try:
            getattr(fixture, name)()
            print('PASS ' + name)
        except unittest.SkipTest as exc:
            skipped += 1
            print(f'SKIP {name}: {exc}')
        except BaseException:
            failures.append(name)
            traceback.print_exc()
            print('FAIL ' + name)
        finally:
            fixture.tearDown()
    print(f'{len(tests) - len(failures) - skipped} passed, {len(failures)} failed, {skipped} skipped')
    sys.exit(bool(failures))
