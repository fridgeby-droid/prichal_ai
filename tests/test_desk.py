import asyncio
from datetime import datetime,date,timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from app.services import desk as d, routines as r, personal_followups as p
from app import miniapp as api

day=date(2026,12,22)


def test_factors_do_not_double_count():
    assert d.factors(0,5,0,8) is None
    qty,price=d.factors(10,8,100,96)
    assert (qty,price)==(-22,18)
    assert sum(d.factors(1030,1000,495142,492342))==-2800


def test_items_never_merge_units():
    a=dict(product_key='id:4',name='Пакет',unit='шт',quantity=3,revenue=15,returns=0)
    assert 'Сопоставимые' not in str(d.item_report([a],[dict(a,unit='кг')],None))
    result=d.item_report([a],[dict(a,quantity=4,revenue=20)],None)
    assert 'Количество · 5 ₽' in str(result)


def test_clients_and_transfers():
    def row(point,days,cid=8):
        return dict(point_id=point,customer_id=cid,business_date=day-timedelta(days=days),
                    total_price=D(5),group='with_card',spent=None,inc=1,sale_id=days,seller_id=9)
    rows=[row(1,3),row(1,2),row(1,1),row(2,0),row(2,0,9),row(4,0,10)]
    text,new,_=d.customers(rows,day,{1:'А',2:'Б'},1,{9:(2,0)},0)
    assert 'А → Б' in str(text) and 'Нет новых визитов · 1' in str(text)
    assert not new and 'ID 10' not in str(text)
    text,new,_=d.customers(rows,day,{1:'А',2:'Б'},None,{9:(2,0)},0)
    assert 'Стали ходить реже · 1' in str(text) and new[9]==1
    assert '1 из 1' in str(text)
    assert r.share([dict(group='unknown')]) is None


def test_alarms():
    limits={k:v[1] for k,v in r.RULES.items()}
    a=dict(revenue=85,checks=85,average=90,returns=130)
    b=dict.fromkeys(a,100)
    assert len(r.thresholds(a,b,limits,100,(40,50)))==6
    assert not r.thresholds(a,b,{},100,(40,50))
    assert not r.thresholds(a,None,limits)
    assert not r.thresholds(a,dict.fromkeys(a,0),limits)


def test_periods_and_retry():
    stamp=datetime(2027,1,1,10)
    assert r.period('month',stamp)==(date(2026,12,1),date(2026,12,31))
    state=p.defaults()
    cfg=state['routines']=r.defaults()
    cfg['times']['month']='10:00'
    assert not r.due(state,stamp)
    state['enabled']=True
    assert r.due(state,stamp)[0]=='month'
    state['deliveries']={'month':{'day':'2026-12-31','status':'sending'}}
    assert not r.due(state,stamp)
    state['deliveries']['month'].update(status='retry',at='2027-01-01T10:30:00')
    assert not r.due(state,stamp)
    assert r.due(state,stamp+timedelta(days=1))
    assert r.period('week',datetime(2027,1,4,10))==(date(2026,12,28),date(2027,1,3))


def test_config_validation():
    cfg=r.defaults()
    assert api.Schedule(**cfg).checked()==cfg
    cfg['times']['watch']='11:00'
    with pytest.raises(ValueError):api.Schedule(**cfg).checked()
    cfg['limits']['empty']=3
    assert api.Schedule(**cfg).checked()==cfg
    cfg['times']['evening']='09:30'
    with pytest.raises(ValueError):api.Schedule(**cfg).checked()


@pytest.mark.parametrize('action',['desk','schedule','task'])
def test_private_access(monkeypatch,action):
    monkeypatch.setattr(api,'identity',lambda _:1)
    monkeypatch.setattr(api.acl,'access',AsyncMock(return_value={'role':'reader','rights':[]}))
    with pytest.raises(api.HTTPException) as exc:asyncio.run(api.api(action,{},'test'))
    assert exc.value.status_code==403


def test_delivery_idempotent(monkeypatch):
    stamp=datetime(2027,1,1,10)
    state=p.defaults()
    state['enabled']=True
    state['routines']=r.defaults()
    state['routines']['times']['month']='10:00'
    job=r.due(state,stamp)
    async def edit(uid,fn):return fn(state)
    monkeypatch.setattr(p,'edit',edit)
    monkeypatch.setattr(p,'local',lambda _:stamp)
    monkeypatch.setattr(r,'compose',AsyncMock(return_value='text'))
    bot=SimpleNamespace(send_message=AsyncMock())
    monkeypatch.setattr(api.acl,'access',AsyncMock(return_value={'role':'revoked'}))
    asyncio.run(r.deliver(bot,1,job))
    bot.send_message.assert_not_called()
    monkeypatch.setattr(api.acl,'access',AsyncMock(return_value={'role':'owner'}))
    for _ in range(2):asyncio.run(r.deliver(bot,1,job))
    bot.send_message.assert_awaited_once()


class Database:
    def acquire(self):return self
    def transaction(self,**kwargs):return self
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    async def fetch(self,sql,*args):
        if sql in (d.detail.PAYMENTS,d.periods.PAYMENTS_SQL):
            return [dict(point_id=1,seller_id=9,seller_name='Tester',checks=4,revenue=D(100),
                         business_date=day-timedelta(days=n),returns=0,shift_type='DAY') for n in (0,1)]
        return []
    async def fetchrow(self,sql,*args):
        if 'sync_runs' in sql:return None
        return dict.fromkeys(('eligible','confirmed','changed','errors','unsupported','missing'),0)
    async def fetchval(self,*args):return None
    async def cursor(self,sql,*args,**kwargs):
        if sql==d.SALES:
            yield dict(sale_id=4,customer_id=3,seller_id=9,total_price=100,point_id=1,
                       status='OK',response={'cardId':'4','bonusInc':9},fresh=True,business_date=day)


@pytest.mark.parametrize('view',list(d.VIEWS)+['seller'])
def test_sections(monkeypatch,view):
    monkeypatch.setattr(d,'pool',Database)
    monkeypatch.setattr(p,'coverage',AsyncMock(return_value=dict(has_local_sales=True,
        closed_through=str(day),missing_load=[],pending_reconcile=[],review=[])))
    monkeypatch.setattr(d.campaign.ledger,'read_lines',AsyncMock(return_value=[]))
    monkeypatch.setattr(d.periods,'stores',AsyncMock(return_value={'stores':[dict(point_id='1',name='A')]}))
    sid='9' if view=='seller' else ''
    result=asyncio.run(d.report('sellers' if sid else view,str(day),str(day),seller_id=sid))
    assert result['sections']
    if sid:assert 'Tester' in str(result)

