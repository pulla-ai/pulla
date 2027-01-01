"""Content idempotency and factual ledger presentation, without content policing."""
from receipt_support import adopt
import pytest
from starlette.testclient import TestClient

from pulla.harness.prompts import PULLA_MISSION, work_context_block
from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.secrets import SecretBox
from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work import Conflict, Registry, WorkService
from pulla.work.hashing import fingerprint
from pulla.work.sealed_runner import SealedHandler


def ready_work(tmp_path):
    backend = MemoryTicket()
    backend.ensure('INC-1')
    registry = Registry([issue_triage_pack(backend)])
    work = WorkService(tmp_path, registry)
    order = work.open('alice', 'issue_triage', '排查接口', {'goal': 'verified', 'ticket_id': 'INC-1'}, approved_goal='verified')
    oid = order['order_id']
    adopt(work, 'alice', work.capture('alice', 'issue_triage', oid, 'snapshot'))
    work.skip('alice', 'issue_triage', oid, 'evidence', '没有补充原件')
    work.put('alice', 'issue_triage', oid, 'report', data={'summary': '口述整理，日志待补'}, uploads={'report.md': b'oral report'})
    return work, backend, registry, oid


@pytest.mark.parametrize('resolution', ['immediate', 'reconcile', 'manual', 'closed_reconcile', 'closed_manual'])
def test_success_cannot_be_written_again_after_restart_and_redo(tmp_path, resolution):
    work, backend, registry, oid = ready_work(tmp_path)
    preview = work.prepare_action('alice', 'issue_triage', oid, 'writeback', {
        'comment': '口述整理，日志待补', 'simulate_pending': resolution != 'immediate',
    })
    sent = work.submit_action('alice', 'issue_triage', oid, 'writeback', token=preview['token'], user_confirmed=True)
    assert len(backend.snapshot('INC-1')['comments']) == 1
    work = WorkService(tmp_path, registry)  # Recover metadata from disk, not the previous instance.
    if resolution.startswith('closed'):
        work.close_step('alice', 'issue_triage', oid, 'writeback', '暂不等待')
    if 'reconcile' in resolution:
        sent = work.reconcile('alice', 'issue_triage', oid, 'writeback')
    elif 'manual' in resolution:
        work.resolve_pending('alice', 'issue_triage', oid, 'writeback', outcome='confirmed_done', note='已查看外部评论')
    if resolution.startswith('closed'):
        work.restore_step('alice', 'issue_triage', oid, 'writeback')
    else:
        if resolution in ('immediate', 'reconcile'):
            adopt(work, 'alice', sent)
        with pytest.raises(Conflict, match='新建后续工单'):
            work.redo('alice', 'issue_triage', oid, 'report', '补充背景')
        with pytest.raises(Conflict, match='新建后续工单'):
            work.put('alice', 'issue_triage', oid, 'report', data={'summary': '新报告版本'}, uploads={'report.md': b'new report'})
    work.redo('alice', 'issue_triage', oid, 'writeback', '显式重做当前动作')
    with pytest.raises(Conflict, match='完全相同'):
        work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '口述整理，日志待补'})

    # Even an old prepared payload reintroduced as the current review is stopped at submit.
    store = work.store('issue_triage')
    with store.tx() as db:
        doc = store.load(db, 'alice', oid)
        store.remember_review(db, doc, 'writeback', preview['prepared'])
        token = fingerprint([oid, 'writeback', preview['prepared'], doc['revision']])
    with pytest.raises(Conflict, match='完全相同'):
        work.submit_action('alice', 'issue_triage', oid, 'writeback', token=token, user_confirmed=True)
    assert len(backend.snapshot('INC-1')['comments']) == 1

    changed = work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '补充：已收到日志'})
    assert changed['prior_executions']['count'] == 1
    assert changed['prior_executions']['summary'] == '口述整理，日志待补'
    assert changed['prior_executions']['at']
    assert work.read('alice', 'issue_triage', oid)['preview']['prior_executions'] == changed['prior_executions']
    work.submit_action('alice', 'issue_triage', oid, 'writeback', token=changed['token'], user_confirmed=True)
    assert len(backend.snapshot('INC-1')['comments']) == 2


def test_title_edit_keeps_current_preview_and_step_state(tmp_path):
    work, backend, _, oid = ready_work(tmp_path)
    work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '首次写回'})
    before = work.read('alice', 'issue_triage', oid)
    after = work.rename('alice', 'issue_triage', oid, '接口排查结论（日志待补）')
    assert before['steps'] == after['steps']
    assert before['intent'] == after['intent']
    assert before['preview']['prepared'] == after['preview']['prepared']
    work.submit_action('alice', 'issue_triage', oid, 'writeback', token=after['preview']['token'], user_confirmed=True)
    assert len(backend.snapshot('INC-1')['comments']) == 1


def test_rename_http_search_summary_progress_and_permissions(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({'admin'})), environ={})
    alice, bob = [TestClient(app, headers={'X-Pulla-Actor': x}) for x in ('alice', 'bob')]
    def ok(r):
        assert r.is_success, r.text
        return r.json()
    sid = ok(alice.post('/api/sessions', json={}))['id']
    card = ok(alice.post('/api/work/open/preview', json={'session_id': sid, 'kind': 'issue_triage', 'intent': '暂无样本，整理口述', 'scope': {'goal': 'report'}}))
    opened = ok(alice.post('/api/work/open', json={'session_id': sid, 'card_id': card['id']}))
    root = '/api/work/issue_triage/' + opened['order_id']
    ok(alice.post(root + '/steps/evidence/skip', json={'reason': '没有原件'}))
    sha = ok(alice.post(root + '/artifacts', content=b'oral only, unverified'))['sha256']
    report = ok(alice.post(root + '/steps/report/deliver', json={'data': {'summary': '口述结果\n日志待补'}, 'files': [{'filename': 'report.md', 'sha256': sha}]}))
    before = ok(alice.post(root + '/confirm', json={'step': 'report', 'revision': report['revision']}))
    assert before['goal_met']  # The engine does not grade report truthfulness.
    after = ok(alice.patch(root, json={'subject': '夜间接口排查成果'}))
    assert after['goal_met'] and after['steps'] == before['steps']
    assert after['intent'] == '暂无样本，整理口述'
    assert bob.patch(root, json={'subject': '不允许'}).status_code == 404
    assert alice.patch(root, json={'subject': ' '}).status_code == 400
    mine = ok(alice.get('/api/ledger', params={'scope': 'mine', 'q': '夜间接口'}))['items'][0]
    shared = ok(bob.get('/api/ledger', params={'q': '夜间接口'}))['items'][0]
    for row in (mine, shared):
        assert row['subject'] == '夜间接口排查成果'
        assert row['result_summary'] == '口述结果 日志待补'
        assert (row['done_count'], row['skipped_count'], row['lit_count'], row['total_count']) == (1, 1, 1, 2)
        assert row['confirmed_by'] == 'alice'
    assert bob.get(root + '/export').text.startswith('# 夜间接口排查成果')
    historical = ok(alice.get(root, params={'revision': before['revision']}))
    assert historical['subject'] == before['intent']
    assert any(e['action'] == 'renamed' for e in ok(alice.get(root + '/history'))['events'])
    bob_sid = ok(bob.post('/api/sessions', json={}))['id']
    continuation = ok(bob.post('/api/work/open/preview', json={
        'session_id': bob_sid, 'kind': 'issue_triage', 'intent': '继续补日志',
        'scope': {'goal': 'report'}, 'continues': opened['order_id'], 'continues_kind': 'issue_triage',
    }))
    child = ok(bob.post('/api/work/open', json={'session_id': bob_sid, 'card_id': continuation['id']}))
    child_row = next(r for r in ok(bob.get('/api/ledger?scope=mine'))['items'] if r['order_id'] == child['order_id'])
    assert child_row['continues_summary'] == '夜间接口排查成果'
    assert child_row['confirmed_by'] is None
    alice_parent = ok(alice.get('/api/ledger', params={'scope': 'mine', 'q': '夜间接口'}))['items'][0]
    bob_parent = ok(bob.get('/api/ledger', params={'q': '夜间接口'}))['items'][0]
    assert alice_parent['continued_count'] == 0  # Colleague's unfinished private work stays private.
    assert bob_parent['continued_count'] == 1
    assert '当前办理路线：' in work_context_block(after)
    catalogue = ok(alice.get('/api/work/templates'))['templates']
    tpl = next(t for t in catalogue if t['kind'] == 'issue_triage')
    assert tpl['route_labels'] and any(l['expected_files'] for l in tpl['lamps'])
    assert '口述' in PULLA_MISSION and '扫描端口' not in PULLA_MISSION


def test_sealed_action_uses_actual_payload_and_unknown_receipt_stays_pending(tmp_path):
    handler = SealedHandler({
        'kind': 'action', 'driver': 'http_declarative', 'parameters': ['comment'],
        'allowed_hosts': ['example.com'], 'sync_receipt': True,
        'test': {'execute': 'https://example.com/write'},
    }, environment='test', secrets=SecretBox(tmp_path / 'secrets'), mcp=None)
    doc = {'scope': {}, 'slots': {}}
    first = handler.prepare(doc, {'comment': 'hello'})
    changed_preview = {**first, 'summary': 'different preview', 'before': {'unrelated': 123}}
    assert handler.action_identity(doc, first) == handler.action_identity(doc, changed_preview)
    changed_payload = {**first, 'after': {'comment': 'new'}}
    assert handler.action_identity(doc, first) != handler.action_identity(doc, changed_payload)
    assert handler.reconcile(doc, 'unknown-request').status == 'pending'


def test_unknown_closed_receipt_cannot_reopen_step(tmp_path):
    from pulla.work.pack import ActionResult
    work, backend, _, oid = ready_work(tmp_path)
    preview = work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': 'written', 'simulate_pending': True})
    work.submit_action('alice', 'issue_triage', oid, 'writeback', token=preview['token'], user_confirmed=True)
    work.close_step('alice', 'issue_triage', oid, 'writeback')
    handler = work.pack('issue_triage').actions['writeback']
    handler.reconcile = lambda doc, req: ActionResult('pending', req)
    work.reconcile('alice', 'issue_triage', oid, 'writeback')
    with pytest.raises(Conflict, match='未决外部请求'):
        work.restore_step('alice', 'issue_triage', oid, 'writeback')


def test_returned_failure_keeps_dispatch_fingerprint(tmp_path):
    work, backend, _, oid = ready_work(tmp_path)
    backend.mode = 'failed'
    preview = work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '一次写成'})
    work.submit_action('alice', 'issue_triage', oid, 'writeback', token=preview['token'], user_confirmed=True)
    backend.mode = 'success'
    with pytest.raises(Conflict, match="重复"):
        work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '一次写成'})
    retry = work.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '修正内容'})
    work.submit_action('alice', 'issue_triage', oid, 'writeback', token=retry['token'], user_confirmed=True)
    assert len(backend.snapshot('INC-1')['comments']) == 1
