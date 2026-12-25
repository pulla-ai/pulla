"""Opening options are read-only; ordinary HTTP writes need no reconciliation API."""
from starlette.testclient import TestClient

from pulla.server.app import create_app
from pulla.templates.access import Access
from pulla.work.sealed_runner import SealedHandler, validate


def test_opening_options_show_files_without_creating_a_confirmation_card(tmp_path):
    app = create_app(tmp_path, access=Access(frozenset({'admin'})), environ={})
    client = TestClient(app, headers={'X-Pulla-Actor': 'alice'})
    sid = client.post('/api/sessions', json={}).json()['id']
    options = client.post('/api/work/open/options', json={'session_id': sid, 'kind': 'issue_triage', 'scope': {}})
    assert options.status_code == 200, options.text
    info = options.json()
    assert info['steps'] and info['expected_files']['snapshot'] == ['snapshot.json']
    assert not client.get(f'/api/sessions/{sid}').json().get('work_card')
    shorter = client.post('/api/work/open/options', json={'session_id': sid, 'kind': 'issue_triage', 'scope': {'goal': 'report'}}).json()
    assert shorter['steps'][-1] == 'report'
    assert 'writeback' not in shorter['steps']
    denied = TestClient(app, headers={'X-Pulla-Actor': 'bob'}).post('/api/work/open/options', json={'session_id': sid, 'kind': 'issue_triage'})
    assert denied.status_code == 404
    card = client.post('/api/work/open/preview', json={'session_id':sid,'kind':'issue_triage','intent':'检查交付','scope':{'ticket_id':'INC-UX','goal':'report'}})
    assert card.status_code == 200, card.text
    result = client.post('/api/work/open', json={'session_id':sid,'card_id':card.json()['id']})
    assert result.status_code == 200, result.text
    assert result.json()['order_id']


def test_http_sync_is_default_but_explicit_async_is_preserved(monkeypatch):
    spec = {'kind':'action','driver':'http_declarative','allowed_hosts':['example.com'],
            'test':{'execute':'https://example.com/write'}, 'prod':{'execute':'https://example.com/write'}}
    assert validate(spec)['sync_receipt'] is True
    assert 'sync_receipt' not in spec
    handler = SealedHandler(spec, environment='test', secrets=None, mcp=None)
    monkeypatch.setattr(handler, 'invoke', lambda *args, **kwargs: {'ok':True})
    assert handler.execute({'scope':{},'slots':{}}, {'after':{}}, 'req-1').status == 'received'
    # No read-back endpoint is not evidence that an external write never happened.
    assert handler.reconcile({}, 'req-1').status == 'pending'
    monkeypatch.setattr(handler, 'invoke', lambda *args, **kwargs: {'status':'pending'})
    assert handler.execute({'scope':{},'slots':{}}, {'after':{}}, 'req-2').status == 'received'
    async_spec = {**spec, 'sync_receipt':False,
                  'test':{**spec['test'],'reconcile':'https://example.com/read'},
                  'prod':{**spec['prod'],'reconcile':'https://example.com/read'}}
    assert validate(async_spec)['sync_receipt'] is False
