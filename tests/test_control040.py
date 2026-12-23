import asyncio
from collections import Counter
from datetime import date,datetime,timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
import pytest
from app import miniapp
from app.services import control as c, control_insights as ci, routines as r, personal_followups as p


def test_registration():
    from app.agent.executive import executive_agent
    assert {'growth_analysis','management_workspace'}<={t.name for t in executive_agent.tools}


def test_memory_crud():
    s={}
    e=c.Entry(kind='memory',name='Средний чек 500')
    item=c.update(s,'save',e)[0]
    assert c.update(s,'save',e)==[item]
    e=c.Entry(**dict(item,name='Средний чек 600'))
    assert c.update(s,'save',e)[0]['name']==e.name
    assert c.update(s,'delete',key=item['id'])==[]
    with pytest.raises(ValueError):c.update(s,'save',e)


@pytest.mark.parametrize('bad',[dict(metrics=['foo']),dict(metrics=['plan'],seller='1'),
    dict(cadence='hour'),dict(time='26:00'),dict(weekday=7),dict(metrics=['cards'],kind='goal',target=101)])
def test_bad_entry(bad):
    with pytest.raises(ValueError):c.Entry(**dict({'kind':'report','name':'Test','metrics':['checks']},**bad))


def test_custom_week():
    s=p.defaults()
    e=c.Entry(kind='report',name='Точки',metrics=['revenue','new'],weekday=2)
    item=c.update(s,'save',e)[0]
    stamp=datetime(2026,12,23,11)
    assert r.due(s,stamp) is None
    s['enabled']=True
    assert not r.due(s,stamp-timedelta(minutes=1))
    job=r.due(s,stamp)
    assert job[1:3]==(date(2026,12,16),date(2026,12,22))
    assert 'Батумская' in c.render(item,{'3':dict(revenue=20,new=2)},{'3':'Батумская'})
    s['deliveries']={job[0]:dict(day='2026-12-22',status='sent')}
    assert not r.due(s,stamp)


def test_goals():
    e=c.Entry(kind='goal',name='Возвраты',metrics=['returns'],target=0.5).model_dump()
    assert e['cadence']=='day'
    assert 'достигнута' in c.render(e,{'all':{'returns':0.5}},{})
    assert 'Отклонение' in c.render(e,{'all':{'returns':0.51}},{})
    assert 'Недостаточно' in c.render(e,{},{})


def test_measures():
    row=dict(revenue=Decimal(300),returns=Decimal(3),checks=2,shift_type='DAY',point_id=4,business_date=date.today())
    totals=c.measures([row],Counter(lines=6,n=3,bags=1,cards=2),[])
    assert totals['basket']==2 and totals['cards']==66.67 and totals['bags']==33.33
    assert totals['night'] is None and totals['average']==150 and totals['returns']==1
    assert c.measures([row],Counter(n=1,unknown=1),[])['cards'] is None


def test_basket_pairs_once():
    beer=('b','Эль','РОЗЛИВ',400)
    fish=('f','Лещ','Рыба',80)
    batches=[(1,2,'X',[beer,beer,fish]),(2,2,'X',[beer])]
    x=ci.baskets(batches,'розлив','рыба|снеки',10)
    assert x['with_addon']==1 and x['without_addon']==1 and x['scenario_rub']==8
    assert x['top_pairs']==[('Эль','Лещ',1)]
    assert len(x['sellers'])==2
    assert ci.baskets(batches,'эль','сыр',10)['scenario_rub'] is None


def test_visits():
    a=date(2026,12,1)
    rows=[dict(customer_id=cid,business_date=a-timedelta(days=i),amount=30) for cid,i in [(1,0),(1,32),(2,1),(2,2),(2,3)]]
    x=ci.activity_changes(rows,a,a+timedelta(days=6))
    assert x['lost_regular']==1 and x['returned']==1 and x['returned_pct']==100


@pytest.mark.parametrize('action',['charts','sample','control'])
def test_private(monkeypatch,action):
    monkeypatch.setattr(miniapp,'identity',lambda _:2)
    monkeypatch.setattr(miniapp.acl,'access',AsyncMock(return_value={'role':'director'}))
    with pytest.raises(miniapp.HTTPException) as exc:asyncio.run(miniapp.api(action,{},'test'))
    assert exc.value.status_code==403

