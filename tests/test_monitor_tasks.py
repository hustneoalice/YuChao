import pytest
from app.auth import store
from app.config import settings


@pytest.fixture
def userdb(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'userdb_path', tmp_path / 'tasks.sqlite3')
    monkeypatch.setattr(store, '_init_for', None)


def account(client, suffix='a'):
    u = client.post('/api/v1/auth/register', json={'email': f'tasks{suffix}@example.com', 'password': 'password8'}).json()
    return u['user']['id'], {'Authorization': 'Bearer ' + u['token']}


def body(**kw):
    return dict(name='重点KD', source='symbols', group='', symbols=[{'symbol': '300274', 'name': '阳光电源'}, {'symbol': '300750', 'name': '宁德时代'}], rule='kd', enabled=True, push=True, **kw)


def test_multi_stock_task_crud_and_user_isolation(userdb, client):
    uid, a = account(client)
    _, b = account(client, 'b')
    response = client.post('/api/v1/me/monitor/tasks', headers=a, json=body())
    assert response.status_code == 200
    task = response.json()
    assert task['member_count'] == 2
    assert task['rule'] == 'kd'
    assert client.get('/api/v1/me/monitor/tasks', headers=b).json()['items'] == []
    assert client.put('/api/v1/me/monitor/tasks/' + task['id'], headers=b, json=body()).status_code == 404
    changed = body(); changed['enabled'] = False
    assert client.put('/api/v1/me/monitor/tasks/' + task['id'], headers=a, json=changed).json()['enabled'] is False
    assert client.delete('/api/v1/me/monitor/tasks/' + task['id'], headers=a).status_code == 200
    assert client.get('/api/v1/me/monitor/tasks', headers=a).json()['items'] == []


def test_group_membership_is_dynamic_and_never_leaks_other_users(userdb, client):
    _, a = account(client)
    _, b = account(client, 'b')
    def watch(headers, codes):
        assert client.put('/api/v1/me/watchlist', headers=headers, json={'items': [dict(symbol=s, name=s, groups=['重点'], group='重点') for s in codes]}).status_code == 200
    watch(a, ['300274', '300750'])
    watch(b, ['600519'])
    data = body(); data.update(source='group', group='重点', symbols=[])
    r = client.post('/api/v1/me/monitor/tasks', headers=a, json=data)
    assert r.status_code == 200
    assert {m['symbol'] for m in r.json()['members']} == {'300274', '300750'}
    watch(a, ['002594'])
    task = client.get('/api/v1/me/monitor/tasks', headers=a).json()['items'][0]
    assert [m['symbol'] for m in task['members']] == ['002594']
    watch(a, [])
    assert client.get('/api/v1/me/monitor/tasks', headers=a).json()['items'][0]['member_count'] == 0


def test_invalid_tasks_rejected_without_changing_legacy(userdb, client):
    uid, h = account(client)
    from app.auth import service
    service.put_prefs(uid, {'monitor': {'items': [{'symbol': '600519', 'dkx': True}], 'push': True}})
    for patch in [{'symbols': []}, {'rule': 'unknown'}, {'source': 'group', 'group': '', 'symbols': []}, {'symbols': [{'symbol': 'invalid'}]}]:
        data = body(); data.update(patch)
        assert client.post('/api/v1/me/monitor/tasks', headers=h, json=data).status_code == 422
    assert service.get_prefs(uid)['monitor']['push'] is True
    assert client.get('/api/v1/me/monitor/tasks').status_code == 401


def test_task_deliveries_batch_multiple_stocks_and_dedup_per_task(userdb, monkeypatch):
    from app.updater.collectors import monitor_push as worker
    hits = [{'symbol': s, 'name': s, 'kind': 'kd', 'kind_text': 'KD 金叉', 'date': '2026-12-12', 'price': 10, 'quote_time': '2026-12-12 10:00:00'} for s in ['300274','300750']]
    sent=[]
    monkeypatch.setattr(worker.integrations, 'feishu_send', lambda url, secret, payload: (sent.append(payload) is None, 'ok'))
    channel={'webhook_url': 'https://example.com/never-send'}
    worker.send_task_hits('a', {'id':'task1','name':'重点KD'}, hits, channel, '2026-12-12')
    assert len(sent) == 1
    assert all(h['symbol'] in str(sent[0]) for h in hits)
    worker.send_task_hits('a', {'id':'task1','name':'重点KD'}, hits, channel, '2026-12-12')
    assert len(sent) == 1
    worker.send_task_hits('a', {'id':'task2','name':'另一任务'}, hits, channel, '2026-12-12')
    assert len(sent) == 2
    conn=store.get_conn()
    try:
        assert conn.execute("SELECT COUNT(*) FROM monitor_task_deliveries WHERE status='sent'").fetchone()[0] == 4
    finally:
        conn.close()


def test_paused_and_empty_group_tasks_are_not_active(userdb):
    from app.auth import monitor_tasks as tasks
    data=tasks.TaskIn.model_validate(body())
    task=tasks.save_task('a',data)
    assert len(tasks.active_tasks('a')) == 1
    data.enabled=False
    tasks.save_task('a',data,task['id'])
    empty=body(); empty.update(source='group',group='空组',symbols=[])
    tasks.save_task('a',tasks.TaskIn.model_validate(empty))
    assert tasks.active_tasks('a') == []


def test_task_only_user_scans_once_and_combines_hits(userdb, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.auth import monitor_tasks as tasks
    from app.updater.collectors import monitor_push as worker
    from app.foundation import stock_monitor as scan
    now=datetime(2026,12,11,10,0,tzinfo=ZoneInfo('Asia/Shanghai'))
    task=tasks.save_task('a', tasks.TaskIn.model_validate(body()))
    monkeypatch.setattr(worker, 'now_cst', lambda: now)
    monkeypatch.setattr(worker.service, "can_use", lambda uid, feature: True)
    monkeypatch.setattr(worker.service, 'list_users', lambda: [{'id':'a'}])
    monkeypatch.setattr(worker.integrations, 'monitor_config', lambda uid: {'push': False, 'items': []})
    monkeypatch.setattr(worker.integrations, 'get_feishu', lambda uid: {'webhook_url':'https://example.com/never-send'})
    fetched=[]; sent=[]
    monkeypatch.setattr(scan, 'fetch_live_quotes', lambda codes: fetched.append(codes) or {})
    class Conn:
        def close(self): pass
    monkeypatch.setattr(worker, 'open_conn', Conn)
    monkeypatch.setattr(scan, '_load', lambda conn,codes: ({c:[] for c in codes},{}))
    monkeypatch.setattr(scan, 'complete_history', lambda bars,now: bars)
    monkeypatch.setattr(scan, 'scan', lambda conn,codes,*args: {'items':[{'symbol':s,'date':'2026-12-11','kd':{'hit':True,'k':60,'d':50}} for s in codes]})
    monkeypatch.setattr(worker.integrations, 'feishu_send', lambda url,secret,payload: (sent.append(payload) is None,'ok'))
    worker.tick(); worker.tick()
    assert fetched == [['300274','300750'],['300274','300750']]
    assert len(sent) == 1
    paused=tasks.TaskIn.model_validate(body()); paused.enabled=False
    tasks.save_task('a',paused,task['id'])
    worker.tick()
    assert len(fetched) == 2


def test_task_delivery_failure_retries_without_resending_success(userdb, monkeypatch):
    from app.updater.collectors import monitor_push as worker
    now=[1000.]
    monkeypatch.setattr(worker.time,'time',lambda:now[0])
    calls=[]
    monkeypatch.setattr(worker.integrations,'feishu_send',lambda *args:(calls.append(1) is None and len(calls)>1, 'test'))
    hit={'symbol':'300274','kind':'kd','kind_text':'KD金叉','date':'2026-12-11'}
    def send(): worker.send_task_hits('a',{'id':'task','name':'测试'},[hit],{'webhook_url':'https://example.com'},'2026-12-11')
    send(); now[0]=1030; send()
    assert len(calls)==1
    now[0]=1080;send();now[0]=2000;send()
    assert len(calls)==2


def test_one_task_combines_named_groups_and_deduplicates(userdb, client):
    _, headers=account(client)
    items=[{'symbol':'300274','name':'阳光电源','group':'新能源','groups':['新能源','重点']},
           {'symbol':'300750','name':'宁德时代','group':'新能源','groups':['新能源']},
           {'symbol':'002594','name':'比亚迪','group':'重点','groups':['重点']}]
    client.put('/api/v1/me/watchlist',headers=headers,json={'items':items})
    data=body();data.update(source='group',group='',groups=['新能源','重点'],symbols=[])
    r=client.post('/api/v1/me/monitor/tasks',headers=headers,json=data)
    assert r.status_code==200
    assert r.json()['groups']==['新能源','重点']
    assert {s['symbol'] for s in r.json()['members']}=={'300274','300750','002594'}
    assert r.json()['member_count']==3


def test_index_in_watch_group_never_turns_into_different_stock(userdb):
    from app.auth import monitor_tasks as tasks
    task=tasks.TaskIn.model_validate({**body(),'source':'group','group':'混合','symbols':[]}).model_dump()
    result=tasks.resolve(task,[{'symbol':'000001.SH','name':'上证指数','groups':['混合']},
                               {'symbol':'899050.BJ','name':'北证50','groups':['混合']},
                               {'symbol':'510300.SH','name':'沪深300ETF','groups':['混合']},
                               {'symbol':'300274.SZ','name':'阳光电源','groups':['混合']}])
    assert [s['symbol'] for s in result['members']]==['300274']


def test_last_delivery_not_hidden_by_other_large_task(userdb):
    from app.auth import monitor_tasks as tasks
    first=tasks.save_task('a',tasks.TaskIn.model_validate(body()))
    second=tasks.save_task('a',tasks.TaskIn.model_validate(body()))
    conn=store.get_conn()
    try:
        conn.executemany("INSERT INTO monitor_task_deliveries VALUES (?,?,?,?,?,'sent',?,'ok')",
            [('a',first['id'],f'{600000+i}','kd','2026-12-11',2000+i) for i in range(201)] +
            [('a',second['id'],'300274','kd','2026-12-11',1000)])
        conn.commit()
    finally:
        conn.close()
    assert all(t['last_delivery'] for t in tasks.list_tasks('a')['items'])
