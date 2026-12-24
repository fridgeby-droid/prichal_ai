import asyncio
from collections import Counter
from datetime import date,datetime,timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
import pytest
from app import miniapp
from app.services import control as c, control_insights as ci, routines as r, personal_followups as p


@pytest.mark.parametrize('time,expected',[('07:59','2026-12-21'),('08:00','2026-12-22')])
def test_joint_current_month(time,expected):
    stamp=datetime.fromisoformat('2026-12-23T'+time+'+05:00')
    assert ci.joint_month_end('2026-12-01','2026-12-31',stamp)==expected
    assert ci.joint_month_end('2026-11-01','2026-11-30',stamp)=='2026-11-30'
    assert ci.joint_month_end('2026-12-01','2026-12-25',stamp)=='2026-12-25'


def test_joint_no_finished_days():
    with pytest.raises(ValueError,match='бизнес-дней'):
        ci.joint_month_end('2026-12-01','2026-12-31',datetime.fromisoformat('2026-12-02T07:59+05:00'))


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


def test_joint_ale_without_rule_file(tmp_path,monkeypatch):
    from app.services import business_insights as bi
    from unittest.mock import MagicMock
    monkeypatch.setattr(bi,'RULE_PATH',tmp_path/'missing.json')
    assert bi.rules()=={'crosssell':[],'substitution':[]}
    monkeypatch.setattr(bi,'rules',MagicMock(side_effect=AssertionError('unexpected rules lookup')))
    monkeypatch.setattr(ci.desk.periods,'period',lambda a,b:(date.fromisoformat(a),date.fromisoformat(b)))
    point=AsyncMock(return_value=5635)
    monkeypatch.setattr(ci.desk.periods,'point_filter',point)
    monkeypatch.setattr(ci.c.p,'coverage',AsyncMock(return_value={'closed_through':'2026-12-22'}))
    conn=MagicMock()
    conn.transaction.return_value=MagicMock()
    conn.fetchval=AsyncMock(return_value=None)
    async def cursor(sql,a,b,pid,**kwargs):
        assert (a,b,pid)==(date(2026,12,1),date(2026,12,22),5635)
        for sale,items in enumerate([[1,2,2,3],[1,2],[2,3],[1]]):
            for item in items:
                yield dict(point_id=pid,sale_id=sale,product_uuid=None,product_id=item,
                           name=['','СЛИВОЧНЫЙ ЭЛЬ','Сыр','Рыба'][item],total_price=Decimal('10'),
                           seller_id=1,seller_name='Test')
    conn.cursor=cursor
    db=MagicMock()
    db.acquire.return_value.__aenter__.return_value=conn
    monkeypatch.setattr(ci,'pool',lambda:db)
    result=asyncio.run(ci.analyze('joint','2026-12-01','2026-12-22','5635',source='сливочный эль'))
    point.assert_awaited_once_with('5635')
    assert result['joint']['eligible']==3
    assert result['joint']['often_with_base']==[('Сыр',2),('Рыба',1)]


def test_seller_ranking_and_branch_scenarios():
    beer=('b','Эль','РОЗЛИВ',400)
    fish=('f','Лещ','Рыба',80)
    rows=[]
    for pid,sid,n,hits,shift in [(5635,1,49,49,'DAY'),(5635,2,50,30,'DAY'),
                                 (5635,3,100,20,'NIGHT'),(398,2,55,33,'NIGHT')]:
        for i in range(n):
            rows.append((pid,sid,str(sid),[beer,beer]+([fish,fish] if i<hits else []),shift,str(pid)))
    result=ci.baskets(rows,'розлив','снеки|рыба',10,50)
    assert [r['eligible'] for r in result['sellers']]==[55,50,100]
    assert result['sellers'][1]['rate']==60
    assert result['eligible']==254 and result['with_addon']==132
    assert result['recommendations'][0]['purchases']==132
    assert result['stores'][0]['best_seller_scenario']['scenario_rub']==6400
    assert result['stores'][1]['best_seller_scenario'] is None
    assert result['stores'][0]['scenario_rub']==1600
    assert sum(r['eligible'] for r in result['shifts'] if r['point_id'] is None)==254
    assert result['shifts'][0]['eligible']==99
    assert ci.baskets(rows,'розлив','сыр',10)['scenario_rub'] is None


def test_goal_attachment(monkeypatch):
    data=dict(kind='goal',metrics=['attachment'],name='Закуски',source='розлив',extra='рыба|снеки',
              target=40,point='5635',seller='2')
    with pytest.raises(ValueError):c.Entry(**dict(data,target=101))
    with pytest.raises(ValueError):c.Entry(**dict(data,extra=''))
    record=c.update({},'save',c.Entry(**data))[0]
    monkeypatch.setattr(c.periods,'stores',AsyncMock(return_value={'stores':[]}))
    monkeypatch.setattr(c.periods,'point_filter',AsyncMock(return_value=5635))
    day=date(2026,12,22)
    for n,h,status in [(50,20,'достигнута'),(50,19,'Ниже цели'),(0,0,'Нет покупок')]:
        joint=AsyncMock(return_value=dict(eligible=n,both=h,rate=c.ratio(h,n,100)))
        monkeypatch.setattr(ci,'joint',joint)
        assert status in asyncio.run(c.custom(record,day,day))
        joint.assert_awaited_once_with(day,day,5635,'розлив','рыба|снеки',10,seller_id=2)


def test_batumskaya_route_and_month(monkeypatch):
    import json
    from agents.tool_context import ToolContext
    from app.agent import executive,tools
    agent=executive.agent_for_request('Сравни продавцов Батумской 5 по допродажам снеков и рыбы к розливу')
    names={t.name for t in agent.tools}
    assert 'opportunity_rules' not in names and 'growth_analysis' in names
    assert executive.agent_for_request('Покажи правила допродаж') is executive.executive_agent
    monkeypatch.setattr(p,'now',lambda:datetime.fromisoformat('2026-12-23T09:00+05:00'))
    monkeypatch.setattr(tools,'_control_uid',AsyncMock(return_value=1))
    analyze=AsyncMock(return_value={'ok':True})
    monkeypatch.setattr(ci,'analyze',analyze)
    def invoke(t,**args):
        body=json.dumps(args)
        context=ToolContext(context=None,tool_name=t.name,tool_call_id='test',tool_arguments=body)
        return asyncio.run(t.on_invoke_tool(context,body))
    invoke(tools.growth_analysis,view='joint',date_from='2026-12-01',date_to='2026-12-31',
           point_id='5635',source='розлив',extra='снеки|рыба',min_purchases=50)
    analyze.assert_awaited_once_with('joint','2026-12-01','2026-12-22','5635','','розлив','снеки|рыба',10,50,0)
    report=AsyncMock(return_value={})
    monkeypatch.setattr(c.desk,'report',report)
    from app.services import telegram_access
    monkeypatch.setattr(telegram_access,'access',AsyncMock(return_value={'role':'owner'}))
    token=tools.request_scope.set({'actor':{'private':True,'user_id':1}})
    try:
        invoke(tools.director_report,view='stores',date_from='2026-12-01',date_to='2026-12-31')
    finally:
        tools.request_scope.reset(token)
    assert report.await_args.args[2]=='2026-12-22'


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

