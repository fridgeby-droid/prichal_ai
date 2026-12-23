import asyncio
from datetime import datetime, date, timezone
from decimal import Decimal
from unittest.mock import AsyncMock
from contextlib import asynccontextmanager
from types import SimpleNamespace
import pytest
from app.services import campaign as m
from test_letter_ledger import line
from test_button_menu import setup, ui


def rows():
    data=[dict(line(i,str(i),letter),seller_id='4') for i,letter in enumerate('ПРИЧАЛПРИЧАЛ')]
    for x in data[5:]:
        x['business_date']='2026-12-19'
        x['time']=x['time'].replace(day=19)
    m.ledger.analyze(data)
    return data


def test_history():
    data=rows()
    assert m.daily(data,date(2026,12,19),date(2026,12,19))==[dict(day='2026-12-19',new=0,sets=2)]
    assert m.ranking(data,'stores')[0]['verified']==12
    data.append(dict(line(15,'0','П',ret=True),seller_id='4'))
    m.ledger.analyze(data)
    assert m.timeline(data)[1][-1]['number']==1
    r=m.ranking(data,'sellers')[0]
    assert (r['sold'],r['returns'],r['verified'])==(12,1,11)
    assert not m.anomalies(data)
    data.append(dict(line(16,'1','Р',cid='2'),seller_id='5'))
    m.ledger.analyze(data)
    assert len(m.anomalies(data))==2
    assert m.ranking(data,'sellers')[1]['id']=='5'


def test_notify(monkeypatch):
    stamp=datetime(2026,12,19,5,4,tzinfo=timezone.utc)
    monkeypatch.setattr(m.personal,'now',lambda:stamp)
    s=m.personal.defaults()
    events=m.timeline(rows())[1]
    m.personal.preferences(s,'letters_enabled','on')
    assert not m.reserve(s,1,events)
    m.personal.preferences(s,'enabled','on')
    assert len(m.reserve(s,1,events))==2
    assert not m.reserve(s,1,events) and not m.reserve(s,2,events)
    m.personal.preferences(s,'enabled','off')
    assert not m.reserve(s,3,[dict(events[-1],number=3)])
    monkeypatch.setattr(m.personal,'now',lambda:stamp.replace(day=20))
    m.personal.preferences(s,'enabled','on')
    assert not m.reserve(s,4,[dict(events[-1],number=3)])


def test_impact(monkeypatch):
    data=rows()
    data.append(dict(data[0],customer_id='2',business_date='2027-01-30'))
    conn=SimpleNamespace(fetchrow=AsyncMock(return_value=(date(2026,10,1),date(2027,2,1))),
        fetch=AsyncMock(return_value=[dict(after_join=False,amount=Decimal(600),purchases=2,visits=1),
                                     dict(after_join=True,amount=Decimal(1200),purchases=3,visits=2)]))
    @asynccontextmanager
    async def acquire():yield conn
    monkeypatch.setattr(m,'pool',lambda:SimpleNamespace(acquire=acquire))
    monkeypatch.setattr(m.personal,'closed',lambda _:date(2027,2,1))
    r=asyncio.run(m.impact(data,date.min,date(2027,2,1),None))
    assert r['eligible']==1 and r['participants']==2
    assert r['average_change_pct']==Decimal('33.33') and r['visit_days_per_customer_change_pct']==100
    assert conn.fetch.await_args.args[1]==[1]


def test_buttons(monkeypatch):
    msg,user=setup(monkeypatch)
    monkeypatch.setattr(ui.followups,'configure',AsyncMock(return_value={'enabled':True}))
    monkeypatch.setattr(m.ledger,'read_lines',AsyncMock(return_value=rows()))
    monkeypatch.setattr(m.personal,'now',lambda:datetime(2026,12,20,tzinfo=timezone.utc))
    s={}
    for op,val in [('section','campaign'),('promo','daily'),('pdays','7')]:
        asyncio.run(ui.action(msg,'key',s,user,op,val))
    assert '2026-12-19 · 0 · 2' in msg.answer.await_args.args[0]
    with pytest.raises(ValueError):
        asyncio.run(m.report(dict(private=False,user_id=1),'daily'))


def test_scheduler_delivery(monkeypatch):
    from app.services import telegram_access
    monkeypatch.setattr(telegram_access,'access',AsyncMock(return_value={'role':'full'}))
    s=dict(enabled=True,letters_enabled=True,letters_since='2026-12-19T05:06:00+00:00')
    async def edit(uid,fn):
        assert uid==1
        return fn(s)
    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(fetchval=AsyncMock(return_value=7))
    monkeypatch.setattr(m,'pool',lambda:SimpleNamespace(acquire=acquire))
    monkeypatch.setattr(m.personal,'edit',edit)
    monkeypatch.setattr(m.ledger,'read_lines',AsyncMock(return_value=rows()))
    bot=SimpleNamespace(send_message=AsyncMock())
    for _ in range(2):
        asyncio.run(m.notify(bot,{1:None}))
    bot.send_message.assert_awaited_once()
    uid,text=bot.send_message.await_args.args
    assert uid==1 and 'Комплектов 2' in text and 'Комплектов 1' not in text


def test_winners(monkeypatch):
    msg,user=setup(monkeypatch)
    monkeypatch.setattr(m.ledger,'read_lines',AsyncMock(return_value=rows()))
    asyncio.run(ui.action(msg,'key',{},user,'winners','complete,0'))
    assert 'комплектов 2' in msg.answer.await_args.args[0]
