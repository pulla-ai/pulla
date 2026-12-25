"""File contracts specify deliverables, never judge their contents or format quality."""
from receipt_support import adopt
from dataclasses import replace

import pytest

from pulla.packs.issue_triage import MemoryTicket, issue_triage_pack
from pulla.templates.schema import draft_issues
from pulla.work import Registry, WorkService, dump_declaration, load_pack
from pulla.work.file_contract import missing_files, output_filename


@pytest.mark.parametrize('kind', ['delivery', 'capture', 'action'])
@pytest.mark.parametrize('files', [None, [], ['*'], ['*.*'], ['.*'], ['.'], ['..'], ['**'], ['?'], [' '], ['a/b.md'], ['a\\b.md'], ['report.md', '*']])
def test_invalid_declarations_block_every_node(kind, files):
    body = dump_declaration(issue_triage_pack())
    slot = next(s for s in body['slots'] if s['kind'] == kind)
    slot['expected_files'] = files
    assert any(i['code'] == f"slot:{slot['id']}:files" for i in draft_issues(body))
    with pytest.raises(ValueError, match='文件名或文件格式后缀'):
        load_pack(body, require_handlers=False)


@pytest.mark.parametrize('pattern,filename,ok', [
    ('report', 'REPORT.PDF', True), ('report', 'report.md', True), ('report', 'report', True),
    ('report', 'other.md', False), ('*.md', '复盘.MD', True), ('.md', '复盘.md', True),
    ('*.md', '复盘.txt', False), ('report.json', 'REPORT.JSON', True), ('report.json', 'other.json', False),
])
def test_name_and_suffix_matching(pattern, filename, ok):
    assert (not missing_files([pattern], [{'filename': filename}])) is ok


def test_real_files_complete_all_six_nodes_and_remain_in_history(tmp_path):
    backend = MemoryTicket()
    backend.ensure('INC-1')
    service = WorkService(tmp_path, Registry([issue_triage_pack(backend)]))
    order = service.open('alice', 'issue_triage', '交付', {'goal': 'verified', 'ticket_id': 'INC-1', 'with_fix': True}, approved_goal='verified')
    oid = order['order_id']
    snapshot = adopt(service, 'alice', service.capture('alice', 'issue_triage', oid, 'snapshot'))
    service.put('alice', 'issue_triage', oid, 'evidence', uploads={'evidence.pdf': b'arbitrary bytes; no format policing'})
    report = service.put('alice', 'issue_triage', oid, 'report', data={'summary': '已核对', 'materials': [{'note': 'do not render this'}]}, uploads={'report.md': b'# Actual report'})
    assert 'materials' not in next(s for s in service.read('alice', 'issue_triage', oid)['steps'] if s['id'] == 'report')['evidence']
    service.put('alice', 'issue_triage', oid, 'fix_log', uploads={'fix_log.txt': b'actual repair notes'})
    preview = service.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': '处理完成'})
    adopt(service, 'alice', service.submit_action('alice', 'issue_triage', oid, 'writeback', token=preview['token'], user_confirmed=True))
    finished = adopt(service, 'alice', service.capture('alice', 'issue_triage', oid, 'verified'))
    assert finished['goal_met']
    assert len(finished['steps']) == 6
    for step in finished['steps']:
        assert step['state'] == 'done'
        assert step['files']
        for file in step['files']:
            assert service.get_artifact('alice', 'issue_triage', oid, file['sha256'])
    historical = service.read('alice', 'issue_triage', oid, revision=snapshot['revision'])
    assert historical['steps'][0]['files'][0]['filename'] == 'snapshot.json'
    assert not next(s for s in historical['steps'] if s['id'] == 'writeback')['files']


def test_sealed_output_names_are_not_restricted_to_json(tmp_path):
    backend = MemoryTicket(); backend.ensure('INC-1')
    pack = issue_triage_pack(backend)
    slots = tuple(replace(s, expected_files=('snapshot.pdf',)) if s.id == 'snapshot' else s for s in pack.slots)
    service = WorkService(tmp_path, Registry([replace(pack, slots=slots)]))
    order = service.open('alice', pack.kind, '读取', {'goal': 'report', 'ticket_id': 'INC-1'}, approved_goal='report')
    received = service.capture('alice', pack.kind, order['order_id'], 'snapshot')
    assert [(f["filename"], f["type"]) for f in received["receipt"]["files"]] == [("snapshot.json", "application/json")]
    with pytest.raises(ValueError, match="snapshot.pdf"):
        adopt(service, 'alice', received)
    result = service.complete_step('alice', pack.kind, order['order_id'], 'snapshot',
                                   receipt_ids=[received["receipt"]["receipt_id"]], uploads={"snapshot.pdf": b"pdf"})
    assert [f["filename"] for f in result["steps"][0]["files"]] == ["snapshot.json", "snapshot.pdf"]
    assert output_filename('snapshot', 'slot') == 'snapshot.json'
    assert output_filename('*.json', 'slot') == 'slot.json'


def test_manual_completion_also_archives_a_receipt(tmp_path):
    backend = MemoryTicket(); backend.ensure('INC-2')
    service = WorkService(tmp_path, Registry([issue_triage_pack(backend)]))
    order = service.open('alice', 'issue_triage', '交付', {'goal': 'verified', 'ticket_id': 'INC-2'}, approved_goal='verified')
    oid = order['order_id']
    adopt(service, 'alice', service.capture('alice', 'issue_triage', oid, 'snapshot'))
    service.put('alice', 'issue_triage', oid, 'evidence', uploads={'evidence.txt': b'logs'})
    service.put('alice', 'issue_triage', oid, 'report', uploads={'report.md': b'report'})
    preview = service.prepare_action('alice', 'issue_triage', oid, 'writeback', {'comment': 'done', 'simulate_pending': True})
    service.submit_action('alice', 'issue_triage', oid, 'writeback', token=preview['token'], user_confirmed=True)
    result = service.resolve_pending('alice', 'issue_triage', oid, 'writeback', outcome='confirmed_done', note='已在外部确认')
    receipt = next(s for s in result['steps'] if s['id'] == 'writeback')['files'][0]
    assert receipt['filename'] == 'writeback_receipt.json'
    assert b'confirmed_done' in service.get_artifact('alice', 'issue_triage', oid, receipt['sha256'])
