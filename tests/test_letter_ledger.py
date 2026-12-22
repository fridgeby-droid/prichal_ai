from datetime import date,datetime,timezone
from io import BytesIO
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
import asyncio
import pytest
from openpyxl import load_workbook
from app.services import letter_ledger as m


def line(n,sn,letter='П',cid='1',ret=False,marks=None):
    return dict(customer_id=cid,customer='=Иванов',point_id='5590',sale_id=str(n),sale_number='023500',
                business_date='2026-12-18',time=datetime(2026,12,18,10,n),store='Маршала',
                seller='Кассир',product='Буква '+letter,quantity=1,serials=[sn],is_return=ret,
                returned_serials_observed=marks,status='OK')


def test_book():
    rows=[line(1,'001',marks=['001']),line(2,'002'),line(3,'003','А'),line(4,'001',ret=True),
          line(5,'004',cid='2'),line(6,'005',cid=None),line(7,'006',cid=None)]
    data,stats=m.workbook(rows,date(2026,12,1),date(2027,1,16),'Сеть')
    assert stats['customers']==2 and stats['unidentified_sales']==2 and stats['sold']==6
    book=load_workbook(BytesIO(data))
    a,b,c=book.worksheets
    assert c.title=="Комплекты" and c.max_row==5
    assert a.max_row==7 and b.max_row==10
    assert a['A4'].data_type=='s' and a['G4'].value=='001, 002' and a['K4'].value=='003'
    assert [a.cell(4,i).value for i in range(3,7)]==[3,1,2,2]
    assert b['J4'].value=='001' and b['L4'].value is None and b['L5'].value=='002'
    assert b['C4'].value==datetime(2026,12,18,10,1)
    assert b['F4'].value=='023500' and b['G7'].value=='Возврат'
    assert b.auto_filter.ref=='A3:P10' and a.freeze_panes=='C4'


def test_conflicts():
    rows=[line(1,'01'),line(2,'01',cid='2'),line(3,'03'),line(4,'04','А')]
    rows[2]['status']='CONFLICT'
    groups,issues=m.analyze(rows)
    assert issues==3 and sum(g['remaining'] for g in groups.values())==1


def test_invalid_dates_and_access():
    with pytest.raises(ValueError,match='год'):m.dates('2026-12-01','2026-01-16')
    for actor in ({'user_id':1,'private':False},{'user_id':2,'private':True}):
        with pytest.raises(ValueError,match='личном'):
            asyncio.run(m.create('2026-10-01','2026-10-31','',dict(actor=actor)))


def test_attachment(monkeypatch):
    async def cursor(*args,**kwargs):
        yield dict(customer_id=1,customer_name='Клиент',point_id=5590,sale_id=2,sale_number='23500',
                   business_date=date(2026,10,1),sale_datetime=datetime(2026,10,1,8,tzinfo=timezone.utc),
                   store='Маршала',seller_id=5,seller_name='Кассир',is_return=False,
                   raw_json={'SaleNomenclatures':[dict(Name='Буква А',Quantity=1,SerialNumbers=['0007'])]})
    @asynccontextmanager
    async def transaction(**kwargs):yield
    @asynccontextmanager
    async def acquire():yield NS(cursor=cursor,transaction=transaction)
    monkeypatch.setattr(m,'pool',lambda:NS(acquire=acquire))
    state=dict(actor=dict(private=True,user_id=1))
    for _ in range(2):
        result=asyncio.run(m.create('2026-10-01','2026-10-31','',state))
        assert result['status']=='FILE_READY'
    assert len(state['attachments'])==1
    b=load_workbook(BytesIO(state['attachments'][0]['content']))['Движение']
    assert b['C4'].value.hour==13 and b['J4'].value=='0007'


def test_sets():
    rows=[line(i,str(i),letter) for i,letter in enumerate('ПРИЧАЛПРИЧАЛП')]
    rows.extend(line(i,str(i),letter,cid='2') for i,letter in enumerate('ПРИЧАЛ',20))
    rows.append(line(26,'25','Л',cid=None,ret=True))
    rows.extend(line(i,str(i),letter,cid=None) for i,letter in enumerate('ПРИЧАЛ',30))
    data,stats=m.workbook(rows,date(2026,12,1),date(2026,12,31),'Сеть')
    assert (stats['complete_sets'],stats['collectors'],stats['one_short_first'])==(2,1,1)
    sheet=load_workbook(BytesIO(data))['Комплекты']
    assert sheet.max_row==5 and sheet['A4'].data_type=='s'
    assert [c.value for c in sheet[4][1:8]]==['1',2,'Р, И, Ч, А, Л',5,13,3,2]
    assert sheet['D5'].value=='Л' and sheet['C5'].value==0


def test_set_filters(monkeypatch):
    rows=[line(i,str(i),letter) for i,letter in enumerate('ПРИЧАЛ')]
    rows+=[line(10,'5','Л',cid='2')]
    rows.extend(line(i,str(i),cid=str(i)) for i in range(11,40))
    async def read(*args):return rows
    async def point(*args):return None
    monkeypatch.setattr(m,'point_filter',point)
    monkeypatch.setattr(m,'read_lines',read)
    state=dict(actor=dict(private=True,user_id=1))
    def run(selection,offset=0):
        return asyncio.run(m.collection_report('','','','',selection,offset,state))
    assert run('complete')['matched']==0
    assert run('one_short')['rows'][0]['missing_for_next']==['Л']
    assert run('all')['next_offset']==25 and len(run('all',25)['rows'])==6
    state['actor']['private']=False
    with pytest.raises(ValueError):run('all')
