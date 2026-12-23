from datetime import date,timedelta,datetime,timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import pytest
from app.services import morning as m, telegram_access as acl, personal_followups as p
from app import miniapp as api
from fastapi import HTTPException


def row(day,amt=100):
    return dict(business_date=day,point_id=1,revenue=amt,returns=0,checks=2,shift_type='DAY')


def test_morning_week_month_and_forecast():
    day=date(2026,1,7)
    rows=[row(day-timedelta(days=i)) for i in range(38)]
    rows[0]['revenue']=200
    rows[7]['revenue']=50
    rows[31]['revenue']=80
    text=m.render(day,rows,{'1':'А'},dict(has_local_sales=True),dict(m.DEFAULTS,four=True))
    assert '31.12 · +300,0%' in text and '07.12 · +150,0%' in text
    assert 'С начала месяца · 800 ₽' in text and '3 543 ₽' in text
    assert 'Чеков 2 ·' in text and '4 недели' in text
    assert 'Средний чек' in text and 'СЧ' not in text
    assert 'Вывод' not in text
    rows.pop(1)
    assert 'прогноз недоступен' in m.render(day,rows,{'1':'А'},dict(has_local_sales=True),m.DEFAULTS)


def test_short_month_and_permissions():
    assert m.previous(date(2024,3,29))==date(2024,2,29)
    assert m.previous(date(2026,3,31)) is None
    opts=m.options({'digest':{'blocks':['month','alerts']}},['month'])
    assert opts['blocks']==['month']
    d=date(2026,3,31)
    assert 'нет такого числа' in m.render(d,[row(d)],{'1':'А'},dict(has_local_sales=True),opts)


def test_digest_display():
    assert m.number('46.500000')=='46,5'
    assert m.number('358.0')=='358'
    assert m.number(1030)=='1 030'
    d=date(2026,12,22)
    text=m.render(d,[row(d),dict(row(d),shift_type='NIGHT')],{'1':'А'},dict(has_local_sales=True),dict(m.DEFAULTS,detail=True))
    assert '\n\n☀️ Дневная смена · 100 ₽\nЧеков 2' in text
    assert '\n\n🌙 Ночная смена · 100 ₽\nЧеков 2' in text


def test_digest_partial_cards():
    data=dict(with_card=dict(purchases=21,share_pct=2.05,average=705),
              without_card=dict(purchases=700,average=383),unknown=dict(purchases=302),
              inc=729,spent=None,spent_pct_revenue=None)
    counts=dict(new_count=22,returned=31)
    text=m.loyalty_text(data,counts)
    assert 'Средний чек с картой' in text and 'Средний чек без карты' in text
    assert 'Статус карты неизвестен · 302' in text and 'Списано · —' in text
    assert 'н/д%' not in text and '2,05%' in text
    assert 'Списано · 0 бал. (0,00% выручки)' in m.loyalty_text(dict(data,spent=0,spent_pct_revenue=0),counts)


def test_bonus_day_reasons():
    from scripts.diagnose_bonus_day import summarize
    r=dict(point_id=1,customer_id=2,status='OK',fresh=True,response={'cardId':'3','bonusInc':9})
    result=summarize([r,dict(r,customer_id=None),dict(r,status=None),dict(r,status='UNSUPPORTED'),
                      dict(r,fresh=False),dict(r,status='ERROR'),dict(r,response={})])
    assert result['purchases']==7 and result['with_card']==1 and result['without_card']==1
    assert result['unknown']==5 and set(result['unknown_reasons'].values())=={1}
    assert result['known_points']=={'to_accrue':'9','spent':None}
    assert sum(result['by_point']['1'].values())==7


def test_owner_only(monkeypatch):
    cfg=acl.get_settings()
    monkeypatch.setattr(cfg,'telegram_owner_id',4)
    assert acl.resolve(4,{'role':'revoked'})['role']=='owner'
    assert acl.resolve(1,None)['role']=='full'
    assert acl.resolve(1,{'role':'revoked'})['role']=='revoked'
    assert acl.resolve(10,None)['role']=='revoked'
    with pytest.raises(PermissionError):asyncio.run(acl.grant(1,10,'full',[]))
    with pytest.raises(PermissionError):asyncio.run(acl.grant(4,4,'revoked',[]))
    with acl.member(10):assert 10 in cfg.allowed_user_ids
    assert 10 not in cfg.allowed_user_ids


def test_auth(monkeypatch):
    with pytest.raises(HTTPException):api.identity('bad')
    user=SimpleNamespace(id=1,is_bot=False)
    monkeypatch.setattr(api,'safe_parse_webapp_init_data',lambda *a:SimpleNamespace(user=user,auth_date=datetime.now(timezone.utc)-timedelta(hours=1)))
    with pytest.raises(HTTPException):api.identity('old')
    monkeypatch.setattr(api,'safe_parse_webapp_init_data',lambda *a:SimpleNamespace(user=user,auth_date=datetime.now(timezone.utc)))
    assert api.identity('fresh')==1


def test_save():
    s=p.defaults()
    f=api.Form(**m.DEFAULTS,enabled=True,morning=True,time='10:15')
    with pytest.raises(PermissionError):api.save(s,f,{'rights':[]})
    api.save(s,f,{'rights':list(acl.BLOCKS)})
    assert s['time']=='10:15' and s['enabled']
    assert p.claim(s,datetime(2026,12,22,6,tzinfo=timezone.utc),False)['day']=='2026-12-21'


def test_restricted(monkeypatch):
    msg=SimpleNamespace(chat=SimpleNamespace(type='private'),from_user=SimpleNamespace(id=7),
        text='/resetdata',answer=AsyncMock())
    handler=AsyncMock()
    monkeypatch.setattr(acl,'access',AsyncMock(return_value=dict(role='reader',rights=[])))
    asyncio.run(acl.gate(handler,SimpleNamespace(message=msg,callback_query=None),{}))
    handler.assert_not_awaited()
    msg.answer.assert_awaited_once()
    assert 7 not in acl.get_settings().allowed_user_ids


def test_api_restrict(monkeypatch):
    monkeypatch.setattr(api,'identity',lambda _:7)
    monkeypatch.setattr(acl,'access',AsyncMock(return_value=dict(role='reader',rights=[])))
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.api('access',{},'tma valid'))
    assert e.value.status_code==403


def test_ui_served():
    assert b'/miniapp/ui.js' in asyncio.run(api.page()).body
    assert b'tg.initData' in asyncio.run(api.javascript()).body

def test_signed_launch_and_api_state(monkeypatch):
    import json,time,hmac
    from urllib.parse import urlencode
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    fields={'auth_date':str(int(time.time())),'user':json.dumps({'id':7,'first_name':'Test','is_bot':False})}
    secret=hmac.digest(b'WebAppData',acl.get_settings().telegram_bot_token.encode(),'sha256')
    fields['hash']=hmac.digest(secret,'\n'.join(k+'='+v for k,v in sorted(fields.items())).encode(),'sha256').hex()
    headers={'Authorization':'tma '+urlencode(fields)}
    app=FastAPI()
    app.include_router(api.router)
    monkeypatch.setattr(acl,'access',AsyncMock(return_value={'role':'reader','rights':['month']}))
    monkeypatch.setattr(api,'stores',AsyncMock(return_value={'stores':[]}))
    state=p.defaults()
    async def edit(uid,fn):
        assert uid==7
        return fn(state)
    monkeypatch.setattr(p,'edit',edit)
    client=TestClient(app)
    res=client.post('/miniapp/api/state',headers=headers,json={})
    assert res.status_code==200 and res.json()['prefs']['blocks']==['month']
    prefs=res.json()['prefs']
    prefs['time']='09:35'
    assert client.post('/miniapp/api/save',headers=headers,json=prefs).status_code==200
    assert state['time']=='09:35'
    prefs['blocks']=['sellers']
    assert client.post('/miniapp/api/save',headers=headers,json=prefs).status_code==403
    assert client.post('/miniapp/api/state',headers={'Authorization':headers['Authorization']+'a'},json={}).status_code==401


def test_revoked_blocks_messages(monkeypatch):
    msg=SimpleNamespace(chat=SimpleNamespace(type='private'),from_user=SimpleNamespace(id=1),
                        text='/sales',answer=AsyncMock())
    handler=AsyncMock()
    monkeypatch.setattr(acl,'access',AsyncMock(return_value={'role':'revoked','rights':[]}))
    asyncio.run(acl.gate(handler,SimpleNamespace(message=msg,callback_query=None),{}))
    handler.assert_not_awaited()
    msg.answer.assert_awaited_once()


def test_job_rechecks_access_before_send(monkeypatch):
    state=p.defaults()
    state['enabled']=True
    job=p.claim(state,datetime(2026,12,22,6,tzinfo=timezone.utc))
    job['_policy']={'role':'full'}
    async def edit(uid,fn):return fn(state)
    monkeypatch.setattr(p,'edit',edit)
    monkeypatch.setattr(p,'evaluate',AsyncMock(return_value=('overview',{})))
    monkeypatch.setattr(acl,'access',AsyncMock(return_value={'role':'revoked'}))
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(p.process(bot,1,job))
    bot.send_message.assert_not_awaited()
