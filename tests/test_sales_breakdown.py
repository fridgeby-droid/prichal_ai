import asyncio
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services import sales_breakdown as m
from app.agent import exports
from app.agent.report_scope import request_scope


def install(monkeypatch,rows):
    requests=[]
    async def cursor(sql,*args,**kwargs):
        requests.append((sql,args))
        for row in rows:
            yield row
    @asynccontextmanager
    async def transaction(**kwargs):yield
    @asynccontextmanager
    async def acquire():
        yield SimpleNamespace(transaction=transaction,cursor=cursor,fetch=AsyncMock(return_value=[
            dict(point_id=1,name='А'),dict(point_id=2,name='Б')]))
    monkeypatch.setattr(m,'pool',lambda:SimpleNamespace(acquire=acquire))
    return requests


def run(kind,**kwargs):
    return asyncio.run(m.report(kind,'2026-01-01','2026-01-31',**kwargs))


def payment(pid,day,shift,n,amount):
    return dict(point_id=pid,business_date=date(2026,1,day),shift_type=shift,checks=n,
                revenue=D(amount),returns=D(0),return_checks=0,fallback=0)


def test_breakdown(monkeypatch):
    install(monkeypatch,[payment(1,1,'DAY',1,100),payment(1,1,'NIGHT',3,900),payment(2,1,'NIGHT',1,500),
                         payment(1,2,'DAY',0,0)])
    r=run('payments')
    assert len(r['rows'])==3 and r['rows'][0]['average']==250
    assert r['totals'][0]['average']==300 and r['rows'][-1]['average'] is None
    for dims,size in [('day_store_shift',4),('day',2),('store',2),('shift',2),('total',1),('day_shift',3),('store_shift',3)]:
        r=run('payments',group_by=dims)
        assert len(r['rows'])==size and r['totals'][0]['checks']==5


def test_loyalty(monkeypatch):
    base=dict(point_id=1,customer_id=9,business_date=date(2026,1,1),total_price=D(700),
              fresh=True,status='OK',response={'cardId':3,'bonusDec':'36'},business_shift_type='NIGHT')
    requests=install(monkeypatch,[base,dict(base,point_id=2,fresh=False),dict(base,customer_id=None)])
    r=run('loyalty',shift='NIGHT',amount='500')
    g=r['totals'][0]
    assert g['customers']==1 and g['visits']==1 and g['bonus_spent']==36 and g['bonus_to_accrue'] is None
    assert g['unconfirmed']==1 and g['without_card']==1 and g['with_card']==1
    assert r['rows'][1]['bonus_spent'] is None
    assert 's.total_price > $5' in requests[0][0] and requests[0][1][-1]=='NIGHT'
    assert run('loyalty',operation='debit')['totals'][0]['purchases']==1
    assert run('customers')['totals'][0]['customers']==1
    assert 'bonus_observations' not in requests[-1][0]


def test_modifiers(monkeypatch):
    item=dict(Name='тара 1',IsModifier=True,Nomenclature=1,Quantity=2,UnitName='шт')
    base=dict(point_id=1,sale_id=10,seller_id=1,seller_name='А',business_shift_type='NIGHT',
              business_date=date(2026,1,1),raw_json={'SaleNomenclatures':[item,dict(item,Name='тара 1,5')]})
    install(monkeypatch,[base,dict(base,sale_id=11,is_return=True)])
    g=run('modifiers',query='тара 1',match='exact')['totals'][0]
    assert (g['quantity'],g['return_quantity'],g['purchases'],g['revenue'])==(2,2,1,None)


def test_product_query(monkeypatch):
    base=dict(point_id=1,product_key='id:3',name='А',unit='шт',business_date=date(2026,1,1),
              business_shift_type='DAY',quantity=3,return_quantity=0,revenue=D(50),return_revenue=0,purchases=2)
    requests=install(monkeypatch,[base,dict(base,unit='л')])
    assert len(run('quantities',match='exact',query='А')['totals'])==2
    sql=requests[0][0]
    assert 'LOWER(i.name)=LOWER($6)' in sql and 's.business_date,s.business_shift_type' in sql.split('GROUP BY')[1]
    assert '{dimensions}' not in m.detail.item_query('id')


def test_pages_and_export(monkeypatch):
    install(monkeypatch,[payment(p,d,'DAY',1,100) for p in (1,2) for d in range(1,26)])
    assert run('payments')['next_offset']==40 and len(run('payments',offset=40)['rows'])==10
    args=dict(kind='payments',start='2026-01-01',end='2026-01-31',group_by='day_store')
    state=dict(last_report=dict(kind='breakdown',arguments=args))
    token=request_scope.set(state)
    try:
        assert asyncio.run(exports.create())['rows']==51
        assert b'totals' in state['attachments'][0]['content']
    finally:request_scope.reset(token)


def test_previous():
    args=dict(kind='modifiers',query='тара 1',match='exact',shift='NIGHT',point_id='398',
              start='2026-01-01',end='2026-01-01')
    assert m.previous(dict(last_report=dict(kind='detail',arguments=args)))==args
    with pytest.raises(ValueError):m.previous({})
    with pytest.raises(ValueError):run('payments',group_by='bad')
    from app.agent.executive import executive_agent
    assert 'get_sales_breakdown' in {t.name for t in executive_agent.tools}


def test_followup_tool(monkeypatch):
    import json
    from agents.tool_context import ToolContext
    from app.agent.tools import get_purchase_loyalty,get_sales_breakdown
    rows=[dict(point_id=1,sale_id=1,sale_number='123',customer_id=9,business_date=date(2026,1,1),
               total_price=D(700),fresh=True,status='OK',seller_id=None,seller_name='',
               response={'cardId':3,'bonusDec':'36'},business_shift_type='NIGHT')]
    requests=install(monkeypatch,rows)
    monkeypatch.setattr(m.bonus,'pool',m.pool)
    async def invoke(t,**kwargs):
        return json.loads(await t.on_invoke_tool(ToolContext(context=None,tool_name=t.name,tool_call_id="test",tool_arguments=json.dumps(kwargs)),json.dumps(kwargs)))
    token=request_scope.set({})
    try:
        asyncio.run(invoke(get_purchase_loyalty,date_from='2026-01-01',date_to='2026-01-01',
                           point_id='network',loyalty='with_card',amount='500'))
        result=asyncio.run(invoke(get_sales_breakdown,group_by='day_store'))
        assert result['filters']['loyalty']=='with_card'
        assert result['rows'][0]['store']=='А' and result['rows'][0]['day']=='2026-01-01'
        assert requests[-1][1][4]==500 and 's.total_price > $5' in requests[-1][0]
        again=asyncio.run(invoke(get_sales_breakdown,group_by='total',shift='NIGHT'))
        assert again['totals'][0]['purchases']==1 and requests[-1][1][-1]=='NIGHT'
    finally:request_scope.reset(token)
