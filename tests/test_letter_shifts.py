from datetime import date
from io import BytesIO
from unittest.mock import AsyncMock
from openpyxl import load_workbook
import pytest
from app.services import letter_shifts as ls, board
from app.agent import letter_report as lr

a=date(2026,12,1)
b=date(2026,12,24)

def row(**kw):
    return dict(dict(day=a,point_id=5635,shift='DAY',seller_id=42,seller='=name',name='Буква П',
                     unit_name='шт',sold=2,returned=0,invalid=False),**kw)

def sample():
    return ls.aggregate([row() for _ in range(244)]+[
        row(shift='NIGHT',day=b,seller_id=21,seller='Б',name=' БУКВА  А ',sold=0,returned=3),
        row(name='Буква Плюс'),row(point_id=1,shift='UNKNOWN',seller_id=None)],
        a,b,{5635:'Батумская 5',1:'Вольская 62'})

def test_all_pages_and_totals():
    doc=sample()
    assert doc['totals']['sold']==490 and doc['totals']['net']==487
    assert doc['stores'][5635]['returned']==3
    assert len(doc['sellers'])==3
    parts,rows=ls.calendar(doc)
    assert rows[0][2:5]==[488,None,None]
    assert rows[23][-3:]==[0,3,-3]
    assert len(rows)==48 and parts[-1]=='UNKNOWN'
    assert '24.12 · — · 0 · — · 0 · 3 · -3' in ls.render(doc,False)

def test_scope_and_quantity():
    for bad in (row(point_id=23109),row(unit_name='л'),row(invalid=True)):
        with pytest.raises(ValueError):ls.aggregate([bad],a,b,{5635:'Батумская'})

def test_followup():
    args=lr.request('Батумская по буквам с 1.12.26 по 24.12.26 по дням и сменам')
    assert args['start']==str(a) and not args['by_seller']
    prev={'kind':'letter_shifts','arguments':dict(args,point='5635')}
    assert lr.request('А теперь в Excel',prev)['point']=='5635'
    assert lr.request('Добавь продавцов',prev)['by_seller']
    assert lr.request('Для всех точек и добавь продавцов',prev)['point']==''
    assert lr.request('Буквы по дням 1–24 декабря 2026 текстом и в Excel')['mode']=='both'
    assert lr.request('Буквы по покупателям за 1–24 декабря 2026 по дням') is None

@pytest.mark.asyncio
async def test_resolution(monkeypatch):
    monkeypatch.setattr(lr.period_reports,'stores',AsyncMock(return_value={'stores':[dict(point_id='5635',name='Батумская 5')]}))
    assert await lr.resolve('По Батумской с 01.12.26')=='5635'
    assert await lr.resolve('По всем точкам')==''
    assert await lr.resolve('По неизвестной') is None

@pytest.mark.asyncio
async def test_delivery(monkeypatch):
    doc=sample()
    monkeypatch.setattr(ls,'report',AsyncMock(return_value=doc))
    state={'attachments':[]}
    result=await lr.deliver(state,str(a),str(b),'','both')
    assert '490' in result and 'ID 42' in result
    book=load_workbook(BytesIO(state['attachments'][0]['content']))
    assert len(book.sheetnames)==5
    assert book['Итоги']['D9'].value==487
    assert book['По сменам']['E3'].data_type=='s'
    assert book['По дням']['C4'].value is None
    assert book['По дням']['D26'].value==0

@pytest.mark.asyncio
async def test_telegram_direct(monkeypatch):
    from app.agent import executive,guard
    from app.services import telegram_access
    monkeypatch.setattr(telegram_access,'access',AsyncMock(return_value={'role':'full'}))
    monkeypatch.setattr(guard,'log_request',AsyncMock())
    monkeypatch.setattr(ls,'report',AsyncMock(return_value=sample()))
    runner=AsyncMock()
    monkeypatch.setattr(executive.Runner,'run',runner)
    r=await executive.ask_with_files('По всем точкам буквы по сменам и продавцам с 1.12.26 по 24.12.26 текстом и в Excel',
        actor={'private':True,'user_id':1})
    runner.assert_not_awaited()
    assert r['attachments'][0]['filename'].endswith('.xlsx')
    assert 'Батумская 5' in r['text'] and 'Вольская 62' in r['text']


@pytest.mark.asyncio
async def test_network_large_text(monkeypatch):
    names={k:f'Точка {k}' for k in range(1,13)}
    records=[row(point_id=k,day=date(2026,12,d),seller_id=k*100+d,seller=f'Учётка {k}-{d}',sold=1)
             for k in names for d in range(1,25)]
    doc=ls.aggregate(records,a,b,names)
    monkeypatch.setattr(ls,'report',AsyncMock(return_value=doc))
    state={'attachments':[]}
    msg=await lr.deliver(state,str(a),str(b),'','both')
    txt,xlsx=state['attachments']
    assert '288' in msg and 'Учётка 12-24' in txt['content'].decode('utf-8-sig')
    wb=load_workbook(BytesIO(xlsx['content']))
    assert wb['По сменам'].max_row==290
    assert wb['Итоги']['B9'].value==288
    assert wb['Магазины'].max_row==14

