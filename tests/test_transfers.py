import asyncio,base64,io,zipfile
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET
import pytest
from app import transfers as tr

def test_formal_xml_and_reconciliation(monkeypatch):
    p=tr.Batch(number='CORE-0001',day='18.12.2026',store=11,receiver=460,
        items=[dict(code='01A',name='Сыр & хлеб',unit='кг',qty='0.3')])
    ref=ET.fromstring('<Файл Формат="ВнутрПер" ВерсияФормата="3.01"><Документ><Отправитель><СвФЛ ИНН="000000000000"/></Отправитель></Документ></Файл>')
    a=ET.Element('Склад',Название=tr.SENDER)
    b=ET.Element('Склад',Идентификатор='460')
    data=(ref,[],a,b,dict(Регламент=dict(Идентификатор='reg'),Вложение=[dict(Тип=tr.TRANSFER,Подтип=tr.TRANSFER,ВерсияФормата='3.01')]))
    wh=[dict(id=478,name=tr.SENDER),dict(id=460,name='Парковый 8')]
    with pytest.raises(ValueError):tr.build(p,data,wh[:1])
    doc=tr.build(p,data,wh)
    f=doc['Вложение'][0]
    assert f['Подтип']==tr.TRANSFER and f['ВерсияФормата']=='3.01'
    xml=base64.b64decode(f['Файл']['ДвоичныеДанные'])
    assert not any({'Цена','Сумма'} & set(x.attrib) for x in ET.fromstring(xml).iter())
    z=io.BytesIO()
    with zipfile.ZipFile(z,'w') as archive:archive.writestr(f['Файл']['Имя'],xml)
    doc.update(Идентификатор='uid',Расширение=dict(Проведен='Нет'),СсылкаНаАрхив='fake')
    f.update(Номер=p.number,Дата=p.day)
    monkeypatch.setattr(tr.src,'request',AsyncMock(return_value=doc))
    monkeypatch.setattr(tr,'download_xml',AsyncMock(return_value=(z.getvalue(),{})))
    assert asyncio.run(tr.verify(p,'uid'))=='draft'
    f['Подтип']=''
    assert asyncio.run(tr.verify(p,'uid'))=='review'
    doc['Расширение']['Проведен']='Да'
    assert asyncio.run(tr.verify(p,'uid'))=='posted'

def test_no_repeat(monkeypatch):
    p=tr.Batch(number='CORE-0001',day='18.12.2026',store=11,receiver=460,
        items=[dict(code='01A',name='Сыр',unit='кг',qty='0.3')])
    db=AsyncMock()
    db.fetchrow.return_value=dict(digest=tr.hashlib.sha256(p.model_dump_json().encode()).hexdigest(),remote_id=None)
    monkeypatch.setattr(tr,'pool',lambda:db)
    monkeypatch.setattr(tr,'lookup',AsyncMock(return_value=None))
    monkeypatch.setattr(tr,'write_once',AsyncMock())
    assert asyncio.run(tr.submit('create',p))['state']=='unknown'
    p.receiver=464
    assert asyncio.run(tr.submit('create',p))['state']=='collision'
    tr.write_once.assert_not_called()
