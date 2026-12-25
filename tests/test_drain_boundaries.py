"""Inert regressions at durable intake and worker retirement boundaries."""
import sqlite3
from unittest.mock import patch

from test_drain import C, DrainTests, StateError, app, event, needs_mail_and_chat_rows, os, raises, ticket


class Interrupted(BaseException):
    """A process stops without returning an external-effect outcome."""


class BoundaryTests(DrainTests):
    def test_immediate_tfa_http_retry_after_launch_write_failure_is_held(self):
        b = self.broker()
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
                    b.adapter._ticket_fetcher = lambda tid: free.append(self._lock_is_free(b)) or ticket()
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
    failures = []
    tests = sorted(n for n in BoundaryTests.__dict__ if n.startswith('test_'))
    for name in tests:
        fixture = BoundaryTests()
        fixture.setUp()
        try:
            getattr(fixture, name)()
            print('PASS ' + name)
        except BaseException:
            failures.append(name)
            traceback.print_exc()
            print('FAIL ' + name)
        finally:
            fixture.tearDown()
    print(f'{len(tests) - len(failures)} passed, {len(failures)} failed')
    sys.exit(bool(failures))
