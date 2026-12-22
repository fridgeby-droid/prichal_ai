import asyncio
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from app.services import buyer_report as m


def sale(n,day=1,store=1,**kwargs):
    return dict(dict(point_id=store,sale_id=n,sale_number=str(n),business_date=date(2026,10,day),
        store=str(store),customer_id=7,customer_name='Бакланов Игорь',seller_name='Кассир',seller_id=5,
        total_price=D('250'),is_return=False,fresh=True,status='OK',response={'bonusInc':10}),**kwargs)


def item(n,store=1,name='СЛИВОЧНЫЙ ЭЛЬ',qty='1.5',pid=1):
    return dict(sale_id=n,point_id=store,product_uuid='',product_id=pid,name=name,
                unit_name='л',total_price=D('100'),quantity=D(qty),is_return=False)


def test_identity():
    names=[sale(1),sale(2),sale(3,customer_id=8,customer_name='Игорь Бакланов Иванович')]
    assert len(m.resolve(names,'Бакланова Игоря'))==2
    assert len(m.resolve(names,'Игорь Бакланов'))==2
    assert not m.resolve(names,'Игорь Баклановский')
    assert len(m.resolve([sale(1,customer_name='Надежда Рогожина')],'Рогожиной Надежды'))==1


def test_visits_separate_bonuses_and_product_totals():
    sales=[sale(1),sale(2,response={'bonusDec':36,'availableBonusInc':89}),
           sale(1,8,2,fresh=False),sale(3,9,is_return=True)]
    items=[item(1),item(1),item(2,name='СВЕТЛОЕ',pid=2),item(1,2),item(3)]
    r=m.build(sales,items,'overview','','amount',0)
    assert r['summary']['visit_days']==2 and r['summary']['purchases']==3
    assert r['summary']['mean_interval_days']==7 and r['summary']['amount']==750
    assert r['summary']['returns']==250 and r['weekdays'][3]['visit_days']==2
    assert r['bonuses']['spent']==36 and r['bonuses']['bonus_to_accrue']==10
    assert r['bonuses']['unconfirmed']==1
    assert r['rows'][0]['purchases']==2 and r['rows'][0]['quantity']==D('4.5')
    assert r['rows'][0]['returned_quantity']==D('1.5')
    assert len(r['stores'])==2 and r['stores'][0]['top_products'][0]['quantity']==3
    q=m.build(sales,items,'products','сливочного эля','quantity',0)
    assert q['total_rows']==1 and q['rows'][0]['quantity']==D('4.5')


def test_history_and_no_data():
    r=m.build([sale(i) for i in range(28)],[item(i) for i in range(28)],'history','','amount',25)
    assert len(r['rows'])==3 and r['day_totals'][0]['amount']==7000
    assert r['next_offset'] is None
    empty=m.build([],[],'overview','','amount',0)
    assert empty['status']=='NO_LOCAL_RECORDS' and empty['bonuses']['spent'] is None


def test_letters_returns_and_duplicates(monkeypatch):
    monkeypatch.delenv('SERIAL_ITEM_PATH',raising=False)
    def letter(n,sn,returned=False,marks=None):
        return sale(n,is_return=returned,raw_json={'SaleNomenclatures':[dict(Name='Буква П',Quantity=1,
            SerialNumbers=[sn],ReturnedSerialNumbers=marks or [])]})
    r=m.build([letter(1,'001'),letter(2,'002'),letter(3,'002',True),letter(4,'003',marks=['003']),
        letter(5,'004'),letter(6,'004')],[],'letters','','amount',0)
    assert [sn for x in r['rows'] for sn in x['without_observed_return']]==['001']
    assert r['serial_summary']['repeated_numbers']==1


def test_ambiguous_stops_before_history(monkeypatch):
    fetch=AsyncMock(return_value=[sale(1),sale(2,customer_id=9)])
    @asynccontextmanager
    async def transaction(**kwargs):yield
    @asynccontextmanager
    async def acquire():yield NS(fetch=fetch,transaction=transaction)
    monkeypatch.setattr(m,'pool',lambda:NS(acquire=acquire))
    result=asyncio.run(m.report('Бакланов Игорь'))
    assert result['status']=='CLARIFY' and fetch.await_count==1


def test_csv_full_history_and_blank_lines(monkeypatch):
    from app.agent import exports
    data=m.build([sale(i) for i in range(28)],[item(i) for i in range(27)],'history','','amount',0,True)
    assert data['missing_item_sales']==1 and data['rows'][-1]['name'] is None
    fake=AsyncMock(return_value=data)
    monkeypatch.setattr(m,'report',fake)
    state={'actor':{'private':False,'user_id':1},'attachments':[],
           'last_report':{'kind':'buyer','arguments':dict(kind='buyer-history',view='history',buyer='id:7')}}
    token=exports.request_scope.set(state)
    try:
        with pytest.raises(ValueError):asyncio.run(exports.create())
        fake.assert_not_awaited()
        state['actor']['private']=True
        assert asyncio.run(exports.create())['rows']==28
        assert fake.call_args.kwargs['export_all']
        assert len(state['attachments'][0]['content'].splitlines())==29
    finally:exports.request_scope.reset(token)
