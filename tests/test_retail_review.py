import asyncio
from datetime import date,datetime,timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock,MagicMock
import pytest
from app.services import tenders as t,weekday_forecast as f,retail_review as rr
from app.services import personal_followups as p,management_opportunities as mo,routines
from app.agent.executive import executive_agent

DAY=timedelta(days=1)
d=date(2026,12,22)


def pay(sale,amount,cash=0,bank=0,cert=0,salary=0,refund=False,pid=1,source='saby_payment'):
    return dict(point_id=pid,store=str(pid),sale_id=sale,is_return=refund,amount=D(amount),
                cash_sum=D(cash),bank_sum=D(bank),certificate_sum=D(cert),salary_sum=D(salary),source=source)


def test_tenders():
    result=t.Breakdown('store')
    for row in [pay(1,100,60,40),pay(2,110,110),pay(2,10,bank=10),
                pay(3,10,cert=5,salary=5),pay(4,-70,bank=-70,refund=True),
                pay(5,100,100,100),pay(6,17,source='sale_total_fallback'),pay(1,50,bank=50,pid=2)]:
        result.feed(row)
    data=result.report()
    a=data['total']['sales']
    assert a['total']==397 and a['cash']==170 and a['bank']==100
    assert a['unknown']==117 and a['unresolved_rows']==2 and a['mixed']==3
    assert a['purchases']==6 and a['rows']==7
    assert data['total']['net']['bank']==30 and data['total']['net']['total']==327
    assert sum(a[k] for k in (*t.METHODS,'unknown'))==a['total']
    assert len(data['groups'])==2 and data['groups'][1]['sales']['bank_only']==1
    assert t.Breakdown('shift').report()['total'] is None


def test_forecast_missing_and_no_lookahead():
    values={d-i*DAY:D(100+(d-i*DAY).weekday()) for i in range(63)}
    x=f.month(values,d,D(4000))
    assert x['backtest_last_week']['error']==0 and x['observed_days']==22
    assert x['forecast']==sum(100+date(2026,12,i).weekday() for i in range(1,32))
    values[d]+=500
    assert f.month(values,d)['backtest_last_week']['error']==-500
    del values[d-DAY]
    assert f.month(values,d,D(4000))['required_daily'] is None
    assert f.month(values,d)['forecast'] is None
    assert f.project({d:D(10)},d,d+DAY) is None


def test_saved_forecast(monkeypatch):
    db=MagicMock()
    conn=db.acquire.return_value.__aenter__.return_value
    conn.execute=AsyncMock()
    conn.fetch=AsyncMock(return_value=[dict(value='{"as_of":"2026-12-22","estimate":"1300"}')])
    monkeypatch.setattr(f,'pool',lambda:db)
    monkeypatch.setattr(p,'closed',lambda _:d)
    asyncio.run(f.archive(d,None,dict(remaining_days=9,forecast=D(1300))))
    conn.execute.assert_awaited_once()
    monkeypatch.setattr(p,'closed',lambda _:d+10*DAY)
    r=asyncio.run(f.archive(d+9*DAY,None,dict(remaining_days=0,actual=D(1400))))
    assert r[0]['error']=='-100'
    conn.execute.assert_awaited_once()


def seed(review,day,ids,cid=1,pid=1,value=100,seller=1):
    r=dict(customer_id=cid,first=d-40*DAY,business_date=day,point_id=pid,total_price=D(value))
    review.visit(r)
    rows=[dict(product_id=k,product_uuid='',unit_name='шт',name='Товар '+str(k),
               quantity=D(1),total_price=D(10),sale_amount=D(value),seller_id=seller,seller_name='А',
               customer_id=cid,point_id=pid,business_date=day,store_name='А') for k in ids]
    review.sale(rows,{'id:1':{'path':[dict(name='РОЗЛИВ')]},'id:2':{'path':[dict(name='РЫБА')]}})


def test_basket_unique_and_unknown_customer():
    doc=rr.Review(d,d,'',500,'baskets')
    seed(doc,d,[1,1,2,3],value=600)
    seed(doc,d,[1],cid=None)
    out=doc.basket_report()
    assert len(out['pairs'])==3 and len(out['triples'])==1
    assert out['groups']['above']['n']==1 and out['groups']['all']['single']==1
    assert out['groups']['existing']['n']==1


def test_clients_products():
    doc=rr.Review(d-29*DAY,d,'Товар 3',1000,'customers')
    for i in range(5):seed(doc,d-(30+i)*DAY,[1,3])
    seed(doc,d,[1,2],cid=2)
    result=doc.people()
    assert result['one_return_top20']==100 and result['stopped_buying_product']==[1]
    assert result['missing_regular'][0]['gap_days']==30
    effects=doc.products()
    assert effects['quantity_effect']==-40 and effects['unit_price_effect']==0
    assert effects['appeared']==10 and effects['disappeared']==-50
    assert len(effects['no_records'])==1 and len(effects['declines'])==1


def test_team_and_payment_effects():
    doc=rr.Review(d,d,'',1000,'team')
    seed(doc,d,[1,2])
    def row(day,sid,n,value):
        return dict(point_id=1,seller_id=sid,seller_name='A',business_date=day,shift_type='DAY',
                    checks=n,revenue=D(value),returns=0)
    rows=[row(d-DAY,1,3,200),row(d,1,1,100),row(d,2,3,600)]
    staff=doc.team(rows,[dict(point_id=1,seller_id=1,group='unknown')],1)[0]
    assert staff['peer_average']==200 and staff['matched_average']==100
    assert staff['snack_pct']==100 and staff['card_pct'] is None
    x=rr.factors(rows,d)
    assert x['checks_effect']+x['average_effect']==500


def test_task_with_tomorrow(monkeypatch):
    state=p.defaults()
    async def edit(uid,fn):return fn(state)
    monkeypatch.setattr(p,'edit',edit)
    monkeypatch.setattr(p,'now',lambda:datetime.fromisoformat('2026-12-23T12:00+05:00'))
    monkeypatch.setattr(p.periods,'point_filter',AsyncMock(return_value=5635))
    monkeypatch.setattr(p.periods,'stores',AsyncMock(return_value={'stores':[dict(point_id='5635',name='Батумская')]}))
    monkeypatch.setattr(p,'baseline_when_ready',AsyncMock(return_value=None))
    task=asyncio.run(p.create_task(dict(user_id=1,private=True,message_id=1),'5635',metric='attachment_rate',
                    after_days=14,source='розлив',extra='рыба',action_note='Предложение рыбы',start_tomorrow=True))
    assert task['date_from']=='2026-12-24' and task['date_to']=='2027-01-06'
    assert task['baseline_to']=='2026-12-22' and task['rule_snapshot']['extra']=='рыба'
    monkeypatch.setattr(p,'metrics',AsyncMock(return_value={'all_days_observed':True}))
    monkeypatch.setattr(rr.ci,'joint',AsyncMock(return_value=dict(eligible=50,both=10,rate=20)))
    result=asyncio.run(mo.attachment_metrics(d,d,'5635','DAY',task['rule_snapshot']))
    assert result['attachment_rate']=='20'


def test_new_alerts(monkeypatch):
    db=MagicMock()
    conn=db.acquire.return_value.__aenter__.return_value
    conn.transaction=MagicMock(return_value=MagicMock())
    def row(amount):return [dict(point_id=1,seller_id=1,shift_type='DAY',checks=10,revenue=D(amount),seller_name='А')]
    conn.fetch=AsyncMock(side_effect=[row(100),row(70)])
    monkeypatch.setattr(routines,'pool',lambda:db)
    monkeypatch.setattr(rr.desk,'read_sales',AsyncMock(return_value=[dict(point_id=1,group='with_card',spent=1500)]))
    monkeypatch.setattr(rr.ci,'joint',AsyncMock(side_effect=[dict(stores=[dict(point_id='1',rate=x)]) for x in (40,20)]))
    alerts=asyncio.run(routines.extra_signals(d,d-DAY*7,None,dict(snacks=10,bonus_spike=1000,seller_drop=20)))
    assert len(alerts[1])==3
    assert 'retail_analysis' in {x.name for x in executive_agent.tools}

def test_payments_agent(monkeypatch):
    import json
    from app.agent import tools
    from agents.tool_context import ToolContext
    monkeypatch.setattr(tools,'_control_uid',AsyncMock(return_value=1))
    monkeypatch.setattr(rr.c.periods,'period',lambda a,b:(d,d))
    monkeypatch.setattr(rr.c.periods,'point_filter',AsyncMock(return_value=5635))
    conn=MagicMock()
    db=MagicMock()
    db.acquire.return_value.__aenter__.return_value=conn
    async def cursor(sql,*args,**kwargs):
        assert args==(d,d,5635,None,'DAY') and 'retail_sale_payments' in sql
        yield pay(1,270,100,170,pid=5635)
    conn.cursor=cursor
    monkeypatch.setattr(t,'pool',lambda:db)
    body=json.dumps(dict(view='payments',date_from=str(d),date_to=str(d),shift='DAY',point_id='5635'))
    tool=tools.retail_analysis
    ctx=ToolContext(context=None,tool_name=tool.name,tool_call_id='test',tool_arguments=body)
    out=json.loads(asyncio.run(tool.on_invoke_tool(ctx,body)))
    assert out['data']['total']['sales']['mixed']==1
    assert D(out['data']['total']['net']['bank'])==170


def test_comparison_group(monkeypatch):
    from app.db import database
    db=MagicMock()
    conn=db.acquire.return_value.__aenter__.return_value
    def row(pid,day,val):
        return dict(point_id=pid,business_date=day,revenue=D(val),checks=1,shift_type='DAY')
    conn.fetch=AsyncMock(side_effect=[[row(1,d,100),row(2,d,200),row(3,d,50)],
                                     [row(1,d+DAY,200),row(2,d+DAY,240)]])
    monkeypatch.setattr(database,'pool',lambda:db)
    job=dict(point_id='1',metric='average_check',shift='DAY',baseline_from=str(d),baseline_to=str(d),
             date_from=str(d+DAY),date_to=str(d+DAY))
    result=asyncio.run(mo.comparison_group(job))
    assert result==dict(stores=1,before='200',after='240')

