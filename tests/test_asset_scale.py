"""Regression limits are on work performed, not machine-dependent wall times."""
from dataclasses import replace
from threading import Event

from pulla import blobs, persist
from pulla.execution import CURRENT, ExecutionScope
from pulla.mcp.client import StaticConnection, StaticConnector
from pulla.server.app import create_app
from pulla.work import Registry, WorkService
from pulla.work.ledger import Ledger
from test_mcp_server import Site, bearer
from test_order_trust_and_performance import delivery_pack


def test_directory_paging_token_scope_and_receipts(tmp_path, backend, monkeypatch):
    site = Site(tmp_path)
    s = site.app.state.harness
    work = site.app.state.work
    token = site.create('staff')['token']
    for i in range(31):
        work.registry.register(replace(delivery_pack(10), kind=f'month_{i}', title=f'结算 {i}'))
    site.accounts.save_policy('month_0', {'access_mode': 'scoped', 'allowed_actors': ['peer']})
    for i in range(25):
        name = f'guide-{i}'
        s.skills.publish('editor', name=name, body=f'每月复核 {i}', files={'references/units.txt': b'cents'})
        s.skills.install('staff', name)
    sid = s.sessions.create('staff')['id']
    w = work.open('staff', 'month_1', '门店 321', {'goal': 'full'}, approved_goal='full')
    s.sessions.store.set_work('staff', sid, w['order_id'], w['kind'])
    work.read('staff', w['kind'], w['order_id'])
    calls = []
    real = persist.connect
    def connect(*args, **kw):
        calls.append(args[0])
        return real(*args, **kw)
    monkeypatch.setattr(persist, 'connect', connect)
    count = site.tool(token, 'whoami')['visible_templates']
    assert count == 31 and len(calls) < 12
    calls.clear()
    page = site.tool(token, 'list_templates', {'query': '结算', 'limit': 7})
    assert page['total'] == 30 and page['more'] and page['next_offset'] == 7
    assert len(page['templates']) == 7 and all('steps' not in t and t['kind'] != 'month_0' for t in page['templates'])
    assert len(calls) < 12
    full = site.tool(token, 'list_templates', {'kind': 'month_1'})['templates'][0]
    assert len(full['steps']) == 10
    assert site.tool(token, 'list_templates', {'kind': 'month_0'})['templates'] == []
    calls.clear()
    skills = site.tool(token, 'list_skills', {'limit': 3})
    assert skills['total'] == 25 and skills['items'][0]['file_count'] == 1 and len(calls) < 10
    calls.clear()
    assert s.sessions.get('staff', sid)['work']['order_id'] == w['order_id']
    assert len(calls) < 40
    calls.clear()
    active = site.tool(token, 'search_orders', {'q': '321'})
    assert active['total'] == 1 and active['items'][0]['order_id'] == w['order_id']
    assert 'files' not in active['items'][0] and 'messages' not in active['items'][0]
    assert len(calls) < 22
    assert not site.tool(site.create('peer')['token'], 'search_orders', {'q': '321'})['items']
    ref = {'order_id': w['order_id'], 'kind': w['kind']}
    receipt = site.tool(token, 'submit_step', {**ref, 'revision': w['revision'], 'step': 'delivery_00',
        'files': [{'filename': 'delivery_00.md', 'content_text': 'QA'}]})
    assert receipt['compact'] and len(receipt['steps']) == 2 and receipt['progress']['total'] == 10
    assert receipt['submitted_receipt']['files'][0]['size'] == 2
    assert len(site.tool(token, 'get_order', ref)['steps']) == 10
    site.accounts.save_policy('month_1', {'access_mode': 'scoped', 'allowed_actors': ['peer']})
    assert not site.tool(token, 'search_orders')['items']
    assert not work.read('staff', w['kind'], w['order_id'])['can_write']


def test_global_latest_links_restart_and_searchable_originals(tmp_path, backend, monkeypatch):
    ps = [replace(delivery_pack(1), kind=name) for name in ('early', 'late')]
    work = WorkService(tmp_path, Registry(ps))
    def opened(kind, text, **kwargs):
        return work.open('alice', kind, text, {'goal':'full'}, approved_goal='full', **kwargs)['order_id']
    assert not work.list_for('alice')
    head = opened('early', '第一单')
    work.put('alice', 'early', head, 'delivery_00', uploads={'delivery_00.md': b'original'})
    later = opened('late', '最后一单', origin={'continues': head, 'continues_kind': 'early'})
    assert work.list_for('alice', limit=1)[0]['id'] == later
    for _ in range(2):
        assert work.read('alice','early',head)['continued_by'][0]['order_id'] == later
        page = Ledger(work, work.access).search('alice', scope='mine', kind='early')
        assert page['items'][0]['continued_count'] == 1
        work = WorkService(tmp_path, Registry(ps))
    work.delete('alice','late',later)
    assert not work.read('alice','early',head)['continued_by']
    assert work.list_for('alice', limit=1)[0]['id'] == head

    calls = []
    prefix = blobs.artifact_prefix
    def measured(db, oid, sha, n):
        calls.append(sha)
        return prefix(db, oid, sha, n)
    monkeypatch.setattr(blobs, 'artifact_prefix', measured)
    work.registry.register(delivery_pack(12))
    oid = opened('deliveries','月结')
    for i in range(12):
        step = f'delivery_{i:02}'
        work.put('alice','deliveries',oid,step, uploads={step+'.md': f'复核 marker-{i:02}'.encode()})
    assert len(calls) == 12
    ledger = Ledger(work, work.access)
    assert ledger.search('alice', q='复核')['total'] == 1
    assert ledger.search('alice', q='marker-11')['total'] == 1
    assert ledger.search('alice', q=oid.upper())['total'] == 1
    assert len(calls) == 12  # matching snippets reuse the indexed excerpts too
    work.put('alice','deliveries',oid,'delivery_10', uploads={'delivery_10.md': b'new-source'})
    assert ledger.search('alice', scope='mine', q='marker-11')['total'] == 0
    assert ledger.search('alice', scope='mine', q='new-source')['total'] == 1
    work.delete('alice', 'deliveries', oid)
    with work.store('deliveries').tx(False) as db:
        assert not db.execute('SELECT 1 FROM work_file_excerpt WHERE work_id=?', (oid,)).fetchone()


def test_chat_tail_cursor_and_template_conditional_get(tmp_path, backend, monkeypatch):
    site = Site(tmp_path)
    svc = site.app.state.harness.sessions
    sid = svc.create('staff')['id']
    with svc.store.tx() as db:
        for n in range(109):
            svc.store._append_message(db,'staff',sid,'user',{'text':str(n)},persist.now())
    url = '/api/sessions/' + sid
    def get(path, actor='staff'):
        return site.web.get(path, headers=bearer(site.sessions[actor]))
    assert len(get(url).json()['messages']) == 109
    tail = get(url+'?message_limit=48').json()
    assert tail['has_older_messages'] and len(tail['messages']) == 48
    rows = tail['messages']
    while tail['has_older_messages']:
        tail = get(f"{url}/messages?before={rows[0]['seq']}&limit=48").json()
        rows = tail['messages'] + rows
    assert [row['body']['text'] for row in rows] == list(map(str,range(109)))
    assert get(url+'/messages?limit=10','peer').status_code == 404
    assert len(svc.get('staff',sid)['messages']) == 109

    templates = site.app.state.templates
    tid = templates.create('editor')['id']
    base = '/api/templates/' + tid + '?since='
    token = get(base, 'editor').json()['sync_token']
    with monkeypatch.context() as m:
        m.setattr(templates,'_detail',lambda *a,**kw: (_ for _ in ()).throw(AssertionError('unneeded full audit')))
        assert get(base+token, 'editor').json() == {'sync_token':token,'unchanged':True}
    assert get(base+token,'peer').status_code == 403
    templates.upload_material('editor',tid,'notes.md',b'new', 'text/markdown')
    refreshed = get(base+token,'editor').json()
    assert refreshed['sync_token'] != token and refreshed['materials'][0]['filename'] == 'notes.md'
    saved = templates.save_draft('editor', tid, {'title': '同步到设计台'},
                                 base_revision=refreshed['draft']['draft_no'], editor='assistant')
    synced = get(base + refreshed['sync_token'], 'editor').json()
    assert synced['draft']['draft_no'] == saved['draft']['draft_no']
    assert synced['draft']['body']['title'] == '同步到设计台'
    stale = site.web.put('/api/templates/' + tid + '/draft', headers=bearer(site.sessions['editor']),
                         json={'draft_no': refreshed['draft']['draft_no'], 'draft': {'title': '过期页面'}})
    assert stale.status_code == 409
    assert get(base + synced['sync_token'], 'editor').json()['unchanged']


def test_parallel_mcp_budget_keeps_ready_and_releases_late_connection(tmp_path):
    entered, release, closed = Event(), Event(), Event()
    class Slow(StaticConnection):
        def list_tools(self):
            entered.set()
            release.wait(3)
            return self.tools
        def close(self):
            closed.set()
    class Fast(StaticConnection):
        def list_tools(self):
            assert entered.wait(1)
            return self.tools
    tools = [{'name':'fetch','readonly':True},{'name':'write','readonly':False}]
    app = create_app(tmp_path, connectors={'slow':StaticConnector(Slow(tools)), 'fast':StaticConnector(Fast(tools))},
                     include_issue_triage=False, environ={})
    h = app.state.harness
    h.accounts.setup_first_admin('boss','local-test-password')
    for name in ('slow','fast'):
        h.mcp.register('boss',dict(name=name,transport='http',url='https://example.invalid/mcp',tools=[]))
        h.mcp.subscribe('alice',{'service':name})
    h.mcp.register('boss',dict(name='known',transport='http',url='https://example.invalid/mcp',tools=tools))
    h.mcp.subscribe('alice',{'service':'known'})
    token = CURRENT.set(ExecutionScope(timeout=0.8))
    try:
        frozen = h.mcp.freeze('alice',readonly_only=True)
        assert {t['name'] for t in frozen['tools']} == {'mcp__fast__fetch', 'mcp__known__fetch'}
        assert [d['service'] for d in frozen['degraded']] == ['slow']
        h.mcp.close_freeze(frozen)
    finally:
        CURRENT.reset(token)
        release.set()
    assert closed.wait(2)
