import asyncio
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal as D
from io import BytesIO
from unittest.mock import AsyncMock,MagicMock
import pytest
from openpyxl import load_workbook
from app.services import market,strategy,board,routines,personal_followups as p
from app import miniapp

day=date(2026,12,22)
td=timedelta(days=1)


def test_targets_exact_and_missing():
    rows=[dict(point_id=k,business_date=day-i*td,shift_type=s,revenue=D(k*100+i),checks=4)
          for k in (1,2) for i in range(56) for s in ('DAY','NIGHT')]
    doc=strategy.targets(rows,{1:'А',2:'Б'},day,25000000,500)
    assert sum(x['month_target'] for x in doc['stores'])==25000000
    assert sum(x['remaining_target'] for x in doc['stores'])==doc['remaining']
    assert sum(x['DAY']+x['NIGHT'] for x in doc['days'])==25000000
    assert doc['stores'][0]['required_checks']>0
    assert strategy.targets(rows[2:],{1:'A',2:'B'},day,200)['status']=='INSUFFICIENT_HISTORY'


def test_campaign_did():
    def row(cid,i,price,hit=False):
        return dict(customer_id=cid,business_date=day+td*i,first_day=day if cid==3 else day-td,
                    total_price=D(price),hit=hit,extra=2)
    result=strategy.impact([row(1,-1,100),row(2,-1,110),row(1,0,180,True),row(2,0,130),
                            row(3,0,250,True),row(1,1,100)],day,day,day+td)
    assert result['incremental_scenario']==60 and result['new_network_customers']==1
    assert result['returned_after_first_promo_visit']==1
    assert result['periods']['participants']['during']['complementary']==4


def test_private_prefs(monkeypatch):
    s={}
    async def write(uid,fn):return fn(s)
    monkeypatch.setattr(p,'edit',write)
    monkeypatch.setattr(strategy.periods,'point_filter',AsyncMock())
    def save(point,value):
        return asyncio.run(strategy.configure(1,'save','fee','ставка','2026-01-01','',point,'',value,''))
    first=save('',1.7)
    assert first==save('',1.7)
    with pytest.raises(ValueError):save('',2)
    save('5635',1.2)
    assert strategy.setting(s['strategy'].values(),'fee',5635,day)==1.2
    assert strategy.setting(s['strategy'].values(),'fee',1,day)==1.7
    assert strategy.setting(s['strategy'].values(),'fee',1,date(2025,12,31)) is None


def test_mature_only():
    rows=[dict(customer_id=cid,business_date=day-i*td,amount=D(30))
          for cid,visits in ((1,[90,83,70,65]),(2,[1,0]),(3,[20])) for i in visits]
    data=market.retention(rows,day-90*td,day)
    assert data['retention'][0]==dict(days=7,eligible=2,returned=1,pct=50)
    assert data['retention'][-1]['eligible']==1
    assert data['risk'][0]['id']=='1'


def test_prices():
    conn=MagicMock()
    conn.fetch=AsyncMock(return_value=[dict(point_id=1,product_uuid='a',product_id=None,unit_name='л',
        store='М',name='Эль',business_date=day-td*i,quantity=D(2 if i>=3 else 1),total_price=D(200 if i>=3 else 150),
        sale_id=i,sale_number=str(i)) for i in range(6)])
    row=asyncio.run(market.prices(conn,day-5*td,day,1,'Эль',day-2*td))['rows'][0]
    assert row['observed_sensitivity']==-1 and row['after']['average_price']==150


def test_weekly_preferences():
    cfg=routines.defaults();cfg['times']['ceo']='10:00'
    cfg['sections']=['finance','people']
    assert miniapp.Schedule.model_validate(cfg).checked()['sections']==cfg['sections']
    state=dict(enabled=True,routines=cfg,tasks={})
    job=routines.due(state,datetime(2026,12,21,10))
    assert job[:3]==('ceo',date(2026,12,14),date(2026,12,20))
    assert routines.due(state,datetime(2026,12,22,10)) is None


def test_xlsx_safe():
    doc=dict(title='Магазины',tables=[dict(title='Данные',headers=['Имя','Продажи'],
              rows=[['=1+1',D('37.90')]])])
    book=load_workbook(BytesIO(board.workbook(doc)))
    assert book.active['A3'].data_type=='s' and book.active['B3'].value==37.9


def test_draft(monkeypatch):
    monkeypatch.setattr(market.desk.catalog,'read_catalog',AsyncMock(return_value={'mapping':{
        'id:1':{'path':[dict(name='РОЗЛИВ')]},'id:2':{'path':[dict(name='РЫБА')]}}}))
    async def cursor(sql,*args,**kwargs):
        if 'ANY(' in sql:
            yield dict(point_id=1,sale_id=12,seller_id=4,seller_name='А',raw_json={'SaleNomenclatures':[
                dict(IsModifier=True,Name='тара 1,5',Quantity=2,Key='test')]})
        else:
            for k in [1,2]:
                yield dict(sale_id=12,point_id=1,seller_id=4,seller_name='A',business_date=day,
                   store_name='М',customer_id=5,quantity=D(3),product_uuid='',product_id=k,name=str(k),
                   unit_name='л' if k==1 else 'шт',total_price=300)
    conn=MagicMock();conn.cursor=cursor
    out=asyncio.run(market.draft(conn,day,day,None,''))
    assert out['liters']==3 and out['observed_capacity']==3 and out['snack_pct']==100


def test_finance(monkeypatch):
    db=MagicMock();conn=MagicMock()
    db.acquire.return_value.__aenter__.return_value=conn
    async def cursor(*args,**kwargs):
        for i in range(3):
            yield dict(point_id=1,sale_id=i,customer_id=5,store='A',business_date=day-i*td,
                is_return=False,bank_sum=D(100),cash_sum=D(0),certificate_sum=0,salary_sum=0,source='saby_payment',amount=D(100))
    conn.cursor=cursor
    monkeypatch.setattr(strategy,'pool',lambda:db)
    monkeypatch.setattr(strategy,'records',AsyncMock(return_value=[]))
    out=asyncio.run(strategy.finance(1,day-td*2,day,None,1.7))
    assert out['fee_estimate']==D('5.1') and out['regular_preferences']['банк']==1
    assert out['payments']['sales']['bank_only_average']==100


def test_suspicious_short_interval():
    async def cursor(*args,**kwargs):
        for i in range(2):
            yield dict(point_id=1,sale_id=i,sale_number=str(i),sale_datetime=datetime(2026,12,22,10,i,tzinfo=timezone.utc),
                is_return=False,customer_id=2,seller_name='А',store='М',seller_id=3,total_price=60,total_discount=40,status='ERROR')
    conn=MagicMock();conn.cursor=cursor
    out=asyncio.run(market.risks(conn,day,day,None))
    assert len(out['rows'])==3 and out['unknown_bonus']==2


def test_hours(monkeypatch):
    async def cursor(*args,**kwargs):
        for k in (1,1,2):
            yield dict(business_date=day,point_id=1,sale_id=1,hour=11,store='A',total_price=200,seller_id=1,
                       product_uuid='',product_id=k,name=str(k))
    conn=MagicMock();conn.cursor=cursor
    conn.fetchval=AsyncMock(return_value=None)
    conn.fetch=AsyncMock(return_value=[])
    result=asyncio.run(market.hourly(conn,day,day,None,day.weekday(),'store'))
    assert result['rows'][0]['purchases']==1
    assert result['rows'][0]['popular']==[('1',1),('2',1)]


def test_tools():
    from app.agent.executive import executive_agent
    assert {'director_analysis','strategy_record','retail_analysis'}<={x.name for x in executive_agent.tools}

