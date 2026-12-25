from datetime import date
from decimal import Decimal as D
from io import BytesIO
from inspect import signature
import pytest
from app.services import insights as i,board,market
from app.services.analysis_calendar import baseline,bridge,DAY
from app.agent import guard
from openpyxl import load_workbook

a=date(2026,11,1)
b=date(2026,11,30)

def sale(n=0,customer=1,point=1,name='Эль',**kwargs):
    x=i.Sale(point,n,a+n*DAY,customer,D(100),1,'Иван','NIGHT',**kwargs)
    x.items=[(name,name,'РОЗЛИВ','л',D(1),D(100))]
    return x

def pay(n=0,amount=100,k=1):
    return dict(point_id=k,business_date=a+n*DAY,checks=1,revenue=D(amount),returns=D(0),seller_name='Иван',seller_id=1,shift_type='NIGHT')

def test_calendar():
    assert baseline(a,b)==(date(2026,10,1),date(2026,10,31))
    assert baseline(a,a+2*DAY,a+2*DAY)[1]==date(2026,10,3)
    assert baseline(b,b)==(b-DAY,b-DAY)

def test_batumskaya():
    r=bridge(2559831,2634629,5107,4978,31,30)
    assert r['verified'] and sum(r[k] for k in ('days','checks_per_day','average_check'))==74798
    assert 17800<r['checks_per_day']<18000
    assert bridge(0,100,0,1,1,1) is None

def test_promotion():
    r=i.promotion([sale(d) for d in range(-28,29)]+[sale(2,2)],{1:a},a,b,b)
    assert r['groups']['others']['customers']==1
    assert r['windows'][0]['after']['purchases']==7
    assert r['windows'][-1]['before']['purchases']==28

def test_cohort():
    r=i.cohorts([sale(),sale(31),sale(35,2)],a,b,b+60*DAY,{1:a,2:a+35*DAY})
    assert r['new']==1 and [x['returned'] for x in r['retention']][:4]==[0,0,0,1]

def test_bonus():
    r=i.loyalty([sale(29,spent=10,card='with_card'),sale(30),sale(1,2,inc=2,card='with_card'),sale(2,2)],a,b,b+7*DAY)
    assert r['returned']==1 and r['groups']['unknown']['customers']==1
    assert 'accrual_only' not in r['groups']

def test_abc():
    v=[sale(k) for k in range(92)]
    data=i.abc(v,a,v[-1].day)
    assert data['rows'][0]['xyz']=='X' and data['rows'][0]['abc']=='A'
    assert i.abc(v[1:],a,v[-1].day)['rows'][0]['xyz'] is None

def test_assortment():
    v=[sale(k) for k in range(10)]
    assert len(i.assortment(v,v[:0],10,30)['rows'])==1
    assert not i.assortment(v+v,[],11,30)['rows']

def test_switches():
    v=i.switches([sale()],[sale(1,name='Новый')])
    assert v['rows'][0]['customers']==1 and v['rows'][0]['appeared']

def test_migration():
    r=i.clients([sale(),sale(1,2)],[sale(30,point=2),sale(31,point=3)],1,{1:'А',2:'Б',3:'В'},1,1)
    assert r['counts']['other_only']==1 and r['after_elsewhere']==200 and len(r['destinations'])==2
    assert r['counts']['missing_network']==1

def test_habits():
    r=i.habits([sale(),sale(1),sale(1,2,name='Новинка')],{1:a-DAY,2:a},a,2)
    assert r['rows'][0]['gap_pp']==100

def test_potential():
    v=sale(point=2)
    v.items.append(('b','Рыба','РЫБА','шт',1,D(40)))
    r=i.potential([v,sale()],[pay(),pay(amount=160,k=2)],{1:'А',2:'Б'})
    top=r['rows'][0]
    assert top['additional']==30 and top['snack']==20

def test_rank():
    v=sale(card='without_card')
    staff=[dict(point_id=1,seller_id=1,shift_type='NIGHT',amount=100,n=1,seller='Иван')]
    assert not i.rank([v],[pay()],staff,{1:'А'},100,5,'25,25,20,15,15')['rows'][0]['eligible']
    assert i.rank([v],[pay()],staff,{1:'А'},1,1,'25,25,20,15,15')['rows'][0]['score']==100

def test_forecast():
    r=i.forecast([pay(k) for k in range(30)]+[pay(30,200)],a,b,b+DAY,{1:'А'})['rows'][0]
    assert r['prediction']==3100 and r['mape']==50

def test_book():
    v=i.monthly([sale()],[pay()],{1:'А',2:'Б'},a,b,True)
    wb=load_workbook(BytesIO(board.workbook(v)))
    assert wb['Точки по месяцам']['C3'].value==100
    assert wb['Точки по месяцам']['C4'].value is None
    with pytest.raises(ValueError):i.monthly([],[],{1:'А'},a,b,True)
    with pytest.raises(ValueError):board.workbook({'tables':[]})

@pytest.mark.parametrize('text,ok',[('Поставь задачу проверить магазин',True),('Через неделю проверь выручку',True),
('Не создавай задачу',False),('Проведи расследование и проверь выводы',False),('Покажи мои задачи',False)])
def test_consent(text,ok):
    assert guard.intent(text)==ok

def test_context():
    s={'point_id':'5635'}
    guard.begin(s,'А теперь только ночную смену')
    guard.begin(s,'Сравни с октябрем')
    guard.begin(s,'Теперь то же по Вольской')
    def fn(shift='',point_id=''):pass
    args=signature(fn).bind()
    guard.bind(s,args,'business_analysis')
    assert args.arguments['shift']=='NIGHT'
    with pytest.raises(ValueError):guard.bind(s,signature(fn).bind(point_id='network'),'business_analysis')

@pytest.mark.asyncio
async def test_hours(monkeypatch):
    class DB:
        async def fetch(self,*args):return [dict(store='А',business_date=a+5*DAY,local_hour=10,checks=2,revenue=400)]
        async def cursor(self,*args,**kw):
            yield dict(store='А',point_id=1,business_date=a+5*DAY,hour=10,sale_id=3,seller_id=1,total_price=400,product_uuid='',product_id=1,name='Эль')
    async def mapping(db):return {}
    monkeypatch.setattr(market.desk.catalog,'read_catalog',mapping)
    r=(await market.hourly(DB(),a,b,1,4,'hours'))['rows'][0]
    assert r['payment_revenue_day']==100 and r['calendar_days']==4 and r['purchases_per_day']==.25


def test_equations():
    assert guard.compute('(100-20)×1,5')==120
    assert 'не пройдена' in guard.verify('Проверка: −82,6 − 64,6 + 139,4 = +12,2 тыс. ₽',{})
    with pytest.raises(ValueError):guard.compute('10**200')

def test_task_confirmation():
    assert 'не подтверждено' in guard.verify('Задача поставлена',{})
    assert guard.verify('Задача поставлена',{'created_task':'123'})=='Задача поставлена'

@pytest.mark.asyncio
async def test_real_request_path(monkeypatch):
    from app.agent import tools,report_scope
    from app.services import insights
    from unittest.mock import AsyncMock
    import json
    state={'actor':{'private':True,'user_id':1},'attachments':[]}
    token=report_scope.request_scope.set(state)
    try:
        guard.begin(state,'Только ночная смена')
        monkeypatch.setattr(tools,'_control_uid',AsyncMock(return_value=1))
        monkeypatch.setattr(insights,'report',AsyncMock(return_value={'point_id':'5635','data':{}}))
        from agents.tool_context import ToolContext
        ctx=ToolContext(context=None,tool_name='business_analysis',tool_call_id='test',tool_arguments='{}')
        x=await tools.business_analysis.on_invoke_tool(ctx,json.dumps(dict(view='factors',date_from='2026-11-01',date_to='2026-11-30',point_id='5635')))
        assert json.loads(x)['point_id']=='5635'
        assert insights.report.await_args.args[-2]=='NIGHT'
        task=await tools.create_followup_task.on_invoke_tool(ctx,json.dumps(dict(point_id='5635')))
        assert json.loads(task)['status']=='NOT_CREATED'
    finally:report_scope.request_scope.reset(token)

@pytest.mark.asyncio
async def test_finance_scope():
    from app.services import tenders
    obj=tenders.Breakdown('store')
    for k,cash,bank in [(1,10,20),(2,0,100)]:
        obj.feed(dict(point_id=k,store=str(k),sale_id=1,cash_sum=D(cash),bank_sum=D(bank),salary_sum=0,
                      certificate_sum=0,amount=D(cash+bank),source='saby_payment',is_return=False))
    result=obj.report()['groups']
    assert result[0]['sales']['mixed_average']==30 and result[1]['sales']['mixed']==0


@pytest.mark.asyncio
async def test_all_views_on_same_data(monkeypatch):
    from unittest.mock import MagicMock,AsyncMock
    from datetime import datetime,timezone
    db=MagicMock()
    conn=db.acquire.return_value.__aenter__.return_value=MagicMock()
    monkeypatch.setattr(i,'pool',lambda:db)
    history=[dict(point_id=1,sale_id=k,customer_id=1,sale_number=str(k),business_date=a+k*DAY,seller_id=1,
           seller_name='Иван',business_shift_type='NIGHT',total_price=D(100),total_discount=0,is_return=False,
           status='OK',fresh=True,response={'personalCardId':1,'bonusInc':1},sale_datetime=datetime(2026,11,1,tzinfo=timezone.utc)+DAY*k,
           store='А') for k in range(-31,31)]
    async def cursor(sql,start,last,*args,**kwargs):
        for x in history:
            if not start<=x['business_date']<=last:continue
            if 'sale_payments' in sql:
                yield dict(x,source='saby_payment',amount=D(100),cash_sum=D(100),bank_sum=0,certificate_sum=0,salary_sum=0)
            elif 'retail_sale_items' in sql:
                yield dict(x,product_uuid='',product_id=1,name='Эль',quantity=D(1),unit_name='л')
            else:yield x
    async def fetch(sql,*args):
        if 'FROM retail_stores' in sql:return [dict(point_id=1,name='А')]
        if 'employee_work_shifts' in sql:return [dict(point_id=1,seller_id=1,seller='Иван',shift_type='NIGHT',n=5,amount=1000)]
        if sql==i.SALES:return [r async for r in cursor(sql,*args)]
        if 'first_day' in sql:return [dict(customer_id=1,first_day=a-31*DAY,last_day=b,period_amount=D(100))]
        return [pay(x) for x in range(-31,31) if args[0]<=a+x*DAY<=args[1]]
    conn.fetch=fetch
    conn.cursor=cursor
    conn.fetchval=AsyncMock(return_value={'schema_version':1,'complete_snapshot':True,'mapping':{'id:1':{'path':[{'name':'РОЗЛИВ'}]}}})
    monkeypatch.setattr(i.campaign.ledger,'read_lines',AsyncMock(return_value=[]))
    for view in ('value','cohort','bonus','habits','team','action','forecast','potential','assortment','vip','migration','switches','abc','factors','book','risks'):
        doc=await i.run(view,a,b,1,a-31*DAY,a-DAY,b+DAY,0,10,5,'25,25,20,15,15')
        assert doc
        if view=='book':
            wb=load_workbook(BytesIO(board.workbook(doc)))
            assert wb['Финансы']['B3'].value==3000
            assert wb['Точки по месяцам']['K3'].value==30
        if view=='factors':assert doc['calendar_bridge']['verified']

