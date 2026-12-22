import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from scripts.diagnose_serials import inspect,PRODUCTS
from app.services import serial_sales as m


def receipt(*items):
    return dict(raw_json={'SaleNomenclatures':list(items)},store='Маршала рыбалко 99',
        point_id=1,sale_id=2,sale_number='23500',business_date='2026-12-18',
        seller_id=3,seller_name='Seller',customer_id=4,customer_name='CustomerSecret',
        sale_match=True,payment_match=False,seller_present=True,customer_present=True,is_return=False)


def test_scope_and_redaction():
    row=receipt(*[dict(Name=n,Quantity=1,TestCodes=['Private123']) for n in PRODUCTS+('Буква АА','Буква A')])
    result=inspect(row)
    assert len(result['lines'])==6 and 'Private123' not in str(result) and 'CustomerSecret' not in str(result)
    assert all(r['status']=='UNVERIFIED' for r in m.movements(row,''))


def test_nested_dedup_and_return():
    item=dict(Name='Буква П',Quantity=2,SaleNomenclature=7,Codes=[dict(Value='001'),dict(Value='002')])
    row=receipt(item,item,dict(Name='Буква А',Refused=True),dict(IsReturn=True,Positions=[dict(Name='Буква И',Quantity=-1)]))
    a,b=m.movements(row,'Codes.Value')
    assert a['status']=='OK' and a['serials']==['001','002']
    assert b['is_return'] and b['quantity']==1 and b['status']=='MISSING'


def test_mismatch():
    row=receipt(dict(Name='Буква А',Quantity=2,Codes=['1']),dict(Name='Буква Р',Quantity=2,Codes=['2','2']))
    assert [r['status'] for r in m.movements(row,'Codes')]==['COUNT_MISMATCH','DUPLICATE']


def test_23500_observed_shape_with_synthetic_numbers():
    row=receipt(*[dict(Name='Буква '+letter,Quantity=1.0,Nomenclature=pid,
        SerialNumber=sn,SerialNumbers=[sn],ReturnedSerialNumbers=[])
        for letter,pid,sn in [('П',6801,'001'),('А',6805,'002')]])
    a,b=m.movements(row)
    assert a['serials']==['001'] and b['serials']==['002']
    assert a['status']==b['status']=='OK' and b['product_id']=='6805'


def test_single_fallback_conflict_and_return_marker():
    def line(qty,values):
        return next(m.movements(receipt(dict(Name='Буква П',Quantity=qty,
            SerialNumbers=values,SerialNumber='01',ReturnedSerialNumbers=['02']))))
    assert line(1,[])['serials']==['01']
    assert line(2,[])['status']=='MISSING'
    assert line(1,['02'])['status']=='CONFLICT'
    multi=line(2,['01','02'])
    assert multi['serials']==['01','02'] and multi['returned_serials_observed']==['02']
    assert not multi['is_return']


def test_stream(monkeypatch):
    async def cursor(*args,**kwargs):
        for i in range(27):
            yield receipt(dict(Name='Буква А',Quantity=1,Codes=['001'],IsReturn=i==26))
    @asynccontextmanager
    async def transaction(**kwargs):yield
    @asynccontextmanager
    async def acquire():yield NS(cursor=cursor,transaction=transaction)
    monkeypatch.setattr(m,'pool',lambda:NS(acquire=acquire))
    monkeypatch.setattr(m,'period',lambda a,b:(a,b))
    monkeypatch.setenv('SERIAL_ITEM_PATH','Codes')
    r=asyncio.run(m.report('2026-12-18','2026-12-18'))
    assert r['totals'][0]['sold']==26 and r['totals'][0]['returned']==1
    assert r['next_offset']==25 and r['repeated_sale_serials']==1
    assert r['rows'][0]['customer']=='CustomerSecret'
