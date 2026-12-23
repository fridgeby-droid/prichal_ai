import asyncio
from contextlib import asynccontextmanager
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.services import loyalty_insights as m
from app.bot.loyalty_menu import render
from app.db import database


END=date(2026,1,1)


def sale(age=0,cid=1,minute=0,point=1,amount=1000,card='777'):
    day=END-timedelta(days=age)
    return dict(customer_id=cid,point_id=point,store=str(point),sale_number='01',sale_id=minute,
        seller_id=5,seller_name='Test',total_price=Decimal(amount),business_date=day,
        sale_datetime=datetime(day.year,day.month,day.day,10,tzinfo=timezone.utc)+timedelta(minutes=minute),
        spent=Decimal(10),inc=None,personal=card,is_return=False)


def test_segments():
    seq=[[60],[30],[0],[16,0,0],[20,10,0],[24,18,14,0],list(range(20,-1,-2))]
    data=m.rfm([sale(age,n,amount=999 if n==3 else 1000) for n,ages in enumerate(seq) for age in ages],END)
    assert len(data)==7 and set(r['segment'] for r in data)==set(m.SEGMENTS)
    low=next(r for r in data if r['customer_id']=='3')
    assert low['visit_days_90']==2 and low['amount_90']==2997 and low['segment']=='Остальные'
    exact=next(r for r in data if r['customer_id']=='4')
    assert exact['amount_90']==3000 and exact['segment']=='Высокий потенциал'


def test_churn_and_comebacks():
    rows=[sale(119),sale(40),sale(30),sale(30,minute=2)]
    stores,details=m.retention(rows,END,END,'churn')
    assert stores[0]['amount']==4000 and details[0]['visits']==3
    rows.append(sale(point=2))
    assert m.retention(rows,END,END,'churn')==([],[])
    stores,details=m.retention(rows,END,END,'comebacks')
    assert stores[0]['point_id']=='2' and details[0]['gap_days']==30


def test_signals():
    rows=[sale(minute=n) for n in range(3)]
    assert len(m.signals(rows))==2
    rows.insert(1,sale(card=None))
    assert len(m.signals(rows))==1
    assert not m.signals([sale(),sale(point=2,minute=31)])
    flags=m.signals([sale(),sale(point=2,minute=30)])
    assert len(flags)==1 and '777' not in str(flags)
    assert m.signals([sale(age=n) for n in reversed(range(10))])[0]['share_pct']==100


def test_forecast():
    assert not m.profile([sale()],END,'UTC')['expected_visit']
    p=m.profile([sale(n) for n in (30,23,16,9,9)],END,'Asia/Yekaterinburg')
    assert p['overdue_days']==2 and p['popular_hours'][0]['hour']==15
    assert p['months'][0]['visits']==4 and p['months'][0]['purchases']==5


def install(monkeypatch,rows):
    async def cursor(*args,**kw):
        for r in rows:yield r
    @asynccontextmanager
    async def transaction(**kwargs):
        assert kwargs['readonly']
        yield
    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction,cursor=cursor,fetchval=AsyncMock(return_value=Decimal(2000)))
    monkeypatch.setattr(database,'pool',lambda:SimpleNamespace(acquire=acquire))


def test_efficiency(monkeypatch):
    known=dict(sale(),status='OK',fresh=True,response=dict(personalCardId=777,bonusDec=20,bonusInc=40))
    install(monkeypatch,[known,dict(known,fresh=False),dict(known,customer_id=None,response=None,fresh=None)])
    data=asyncio.run(m.report('efficiency',str(END),str(END)))
    r=data['summary']
    assert r['spent_pct_revenue']==1 and r['spent_pct_to_accrue']==50 and r['unconfirmed']==1
    assert r['with_card']['average']==1000 and r['unknown']['purchases']==1
    assert '1,00%' in render(data)
    assert m.efficiency([],0)['spent_rub'] is None


def test_signals_ignore_shared_program_id(monkeypatch):
    install(monkeypatch,[dict(sale(minute=n),status='OK',fresh=True,response={'cardId':1234}) for n in range(4)])
    r=asyncio.run(m.report('signals',str(END),str(END)))
    assert not r['checked'] and not r['rows']


def test_private_export():
    from app.agent import exports
    from app.agent.report_scope import request_scope
    from app.agent.executive import executive_agent
    assert 'loyalty_insights' in [t.name for t in executive_agent.tools]
    token=request_scope.set(dict(actor=dict(private=False,user_id=1),last_report=dict(kind='loyalty_insights',arguments={})))
    try:
        with pytest.raises(ValueError):asyncio.run(exports.create())
    finally:request_scope.reset(token)


def test_private_buttons(monkeypatch):
    from test_button_menu import setup,ui
    msg,user=setup(monkeypatch)
    state={}
    asyncio.run(ui.action(msg,'key',state,user,'section','clients'))
    assert {v for op,v in state['actions'] if op=='insight'}==set(m.VIEWS)|{'profile'}
    install(monkeypatch,[sale(60)])
    asyncio.run(ui.action(msg,'key',state,user,'insight','rfm'))
    assert 'Сегменты' in msg.answer.await_args.args[0]
    msg.chat.type='group'
    with pytest.raises(ValueError):
        asyncio.run(ui.action(msg,'key',state,user,'insight','signals'))


def test_no_stale_bonus_leak(monkeypatch):
    install(monkeypatch,[dict(sale(),status='OK',fresh=False,response={'personalCardId':777,'bonusInc':999})])
    data=asyncio.run(m.report('efficiency',str(END),str(END)))
    assert data['summary']['inc'] is None and data['summary']['unknown']['purchases']==1
