"""One manual write per Core number. All subsequent requests are read-only."""
import asyncio, base64, hashlib, json, os, re, secrets
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
from xml.etree import ElementTree as ET
import httpx
from fastapi import APIRouter,Depends,HTTPException,Header
from pydantic import BaseModel,Field
from app.db.database import pool
from app.transfer_routes import MAP,key
from app.services import inventory_sources as src
from app.services.transfer_reference import TRANSFER,transfer,require,norm,download_xml,extract,parse

def authorize(authorization:str=Header(default='')):
    secret=os.getenv('CORE_TRANSFERS_API_KEY','').strip()
    if len(secret)<32 or secret in [os.getenv(k,'') for k in ('CORE_DIRECTORY_API_KEY','CORE_PRICE_LISTS_API_KEY')]:
        raise HTTPException(503,'Transfers disabled')
    if not secrets.compare_digest(authorization.encode(),('Bearer '+secret).encode()):
        raise HTTPException(401,'Unauthorized')

router=APIRouter(prefix='/api/v1/core/transfers',dependencies=[Depends(authorize)])
TZ=ZoneInfo('Asia/Yekaterinburg')
SENDER='3я водопроводная 5с1'

class Line(BaseModel):
    code:str=Field(min_length=1,max_length=255)
    name:str=Field(min_length=1,max_length=255)
    unit:str=Field(min_length=1,max_length=64)
    qty:Decimal=Field(gt=0,max_digits=24,decimal_places=6)

class Batch(BaseModel):
    number:str=Field(pattern=r'^CORE-[0-9]{4,12}$')
    day:str=Field(pattern=r'^\d{2}\.\d{2}\.\d{4}$')
    store:int
    receiver:int
    items:list[Line]=Field(min_length=1,max_length=2000)

def amount(x):
    return format(x.normalize(),'f')

def build(p,ref,warehouses):
    xml,_,a,b,d=ref
    require(xml.get('Формат')=='ВнутрПер' and xml.get('ВерсияФормата')=='3.01'
            and norm(a.get('Название'))==norm(SENDER) and b.get('Идентификатор')=='460','REFERENCE')
    own=xml.find('Документ/Отправитель/СвФЛ')
    inn=own.get('ИНН','')
    require(re.fullmatch(r'\d{12}',inn) and ((d.get('НашаОрганизация') or {}).get('СвФЛ') or {}).get('ИНН') in (inn,None,''),'ORG')
    reg=d['Регламент']['Идентификатор']
    require(reg and any(x.get('Тип')==x.get('Подтип')==TRANSFER and x.get('ВерсияФормата')=='3.01'
                        and x.get('Удален')!='Да' for x in d['Вложение']),'FORMAT')
    if isinstance(warehouses,dict):
        require(warehouses['outcome']['hasMore'] is False,'PARTIAL')
        warehouses=warehouses['warehouses']
    name,wid=MAP[p.store]
    require(wid==p.receiver and wid!=478,'ROUTE')
    def warehouse(i,label):
        hits=[w for w in warehouses if str(w['id'])==str(i) or key(w['name'])==key(label)]
        require(len(hits)==1 and str(hits[0]['id'])==str(i) and key(hits[0]['name'])==key(label),'WAREHOUSE')
        return hits[0]['name']
    root=ET.Element('Файл',Имя=p.number,Формат='ВнутрПер',ВерсияФормата='3.01')
    doc=ET.SubElement(root,'Документ',Номер=p.number,Дата=p.day,Время=datetime.now(TZ).strftime('%H:%M:%S'))
    table=ET.SubElement(doc,'ТаблДок')
    ET.SubElement(table,'ИтогТабл',Кол_во=amount(sum(x.qty for x in p.items)))
    require(len({x.code for x in p.items})==len(p.items),'DUPLICATE')
    for n,x in enumerate(p.items,1):
        require(all(v.strip()==v and not re.search(r'[\x00-\x1f]',v) for v in (x.code,x.name,x.unit)),'INVALID_LINE')
        ET.SubElement(table,'СтрТабл',ПорНомер=str(n),Название=x.name,Идентификатор=x.code,ЕдИзм=x.unit,Кол_во=amount(x.qty))
    sender=ET.SubElement(doc,'Отправитель')
    label=xml.find('Документ/Отправитель').get('Название')
    if label:sender.set('Название',label)
    ET.SubElement(sender,'СвФЛ',{k:v for k,v in own.attrib.items() if k in ('ИНН','Имя','Фамилия','Отчество','Название','ОКПО')})
    ET.SubElement(sender,'Склад',Название=warehouse(478,SENDER))
    ET.SubElement(ET.SubElement(doc,'Получатель'),'Склад',Идентификатор=str(wid),Название=warehouse(wid,name))
    raw=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    file={'Имя':p.number+'.xml','ДвоичныеДанные':base64.b64encode(raw).decode()}
    return dict(Тип=TRANSFER,Регламент={'Идентификатор':reg},Номер=p.number,Дата=p.day,
                НашаОрганизация={'СвФЛ':{'ИНН':inn}},Примечание='Причал Core '+p.number,
                Вложение=[dict(Тип=TRANSFER,Подтип=TRANSFER,ВерсияФормата='3.01',
                Название='Внутреннее перемещение № '+p.number+' от '+p.day,Файл=file)])

_ref=None
_lock=asyncio.Lock()
async def reference():
    global _ref
    async with _lock:
        if _ref is None:
            _ref=await transfer('2026-11-30','503')
        return _ref

async def lookup(p):
    matches=[]
    for page in range(10):
        f={'Тип':TRANSFER,'Маска':p.number.split('-')[1],'ДатаС':p.day,'ДатаПо':p.day,
           'Навигация':{'Страница':str(page),'РазмерСтраницы':'50'}}
        rows,more=src.document_page(await src.request(None,{'Фильтр':f},'СБИС.СписокДокументов'))
        for r in rows:
            if norm(r.get('Номер'))==norm(p.number):
                require(r.get('Идентификатор') and r.get('Удален')!='Да','COLLISION')
                matches.append(r['Идентификатор'])
        if not more:break
        await asyncio.sleep(3)
    else:raise ValueError()
    require(len(matches)<=1,'COLLISION')
    return matches[0] if matches else None

async def verify(p,uid):
    data=await src.request(None,{'Документ':{'Идентификатор':uid}},'СБИС.ПрочитатьДокумент')
    d=data.get('Документ',data)
    require(d.get('Идентификатор')==uid and d.get('Тип')==TRANSFER and d.get('Номер')==p.number
            and d.get('Дата')==p.day and d.get('Удален')!='Да' and d.get('ЧастичныеДанные')!='Да','IDENTITY')
    flag=(d.get('Расширение') or {}).get('Проведен')
    if flag=='Да':return 'posted'
    if flag!='Нет':return 'review'
    files=[f for f in d.get('Вложение',[]) if f.get('Удален')!='Да']
    if len(files)!=1:return 'review'
    f=files[0]
    if not (f.get('Тип')==f.get('Подтип')==TRANSFER and f.get('ВерсияФормата')=='3.01'
            and f.get('Номер')==p.number and f.get('Дата')==p.day):return 'review'
    try:
        archive,_=await download_xml(d['СсылкаНаАрхив'],'archive')
    except Exception:
        # Archive generation can lag. Retry only the download, never the write.
        await asyncio.sleep(5)
        archive,_=await download_xml(d['СсылкаНаАрхив'],'archive')
    raw=extract(archive,f['Файл']['Имя'])
    _,rows,a,b=parse(raw,datetime.strptime(p.day,'%d.%m.%Y').date().isoformat(),p.number)
    if not (key(a.get('Название',''))==key(SENDER) and a.get('Идентификатор') in ('478','',None)
            and b.get('Идентификатор')==str(p.receiver) and key(b.get('Название',''))==key(MAP[p.store][0])):return 'review'
    lines=sorted((r.get('Идентификатор'),r.get('ЕдИзм'),Decimal(r.get('Кол_во').replace(',','.'))) for r in rows)
    return 'draft' if lines==sorted((x.code,x.unit,x.qty) for x in p.items) else 'review'

async def write_once(doc,token):
    payload={'jsonrpc':'2.0','id':1,'method':'СБИС.ЗаписатьДокумент','params':{'Документ':doc}}
    async with httpx.AsyncClient(timeout=45,follow_redirects=False,trust_env=False) as client:
        response=await client.post(src.DOC_URL,content=json.dumps(payload,ensure_ascii=False).encode(),
            headers={'X-SBISAccessToken':token,'Content-Type':'application/json-rpc;charset=utf-8'})
    response.raise_for_status()
    body=response.json()
    require(not body.get('error'),'RPC')
    result=body['result']
    return result.get('Документ',result)['Идентификатор']

@router.post('/{action}')
async def submit(action:str,p:Batch):
    if action not in ('create','check'):raise HTTPException(404)
    digest=hashlib.sha256(p.model_dump_json().encode()).hexdigest()
    def result(state,uid=None):
        return dict(number=p.number,state=state,remote_id=uid)
    db=pool()
    old=await db.fetchrow('SELECT * FROM core_transfers WHERE number=$1',p.number)
    if old and old['digest']!=digest:return result('collision')
    uid=old['remote_id'] if old else None
    if not old and action=='create':
        try:
            if await lookup(p):return result('collision')
            ref=await reference()
            wh=await src.request('/retail/company/warehouses',{'companyId':259})
            doc=build(p,ref,wh)
            token=await src.saby_client._authenticate()
            require(p.day==datetime.now(TZ).strftime('%d.%m.%Y'),'DAY')
        except Exception:return result('preflight_failed')
        inserted=await db.fetchval("""INSERT INTO core_transfers(number,digest,state)
            VALUES($1,$2,'sending') ON CONFLICT DO NOTHING RETURNING number""",p.number,digest)
        if not inserted:return result('unknown')
        try:
            uid=await write_once(doc,token)
            require(isinstance(uid,str) and 0<len(uid)<=128,'NO_ID')
            await db.execute('UPDATE core_transfers SET remote_id=$2 WHERE number=$1',p.number,uid)
            await asyncio.sleep(3)
        except Exception:return result('unknown')
    if not old and action=='check':return result('unknown')
    try:
        uid=uid or await lookup(p)
        if not uid:return result('unknown')
        state=await verify(p,uid)
    except Exception:return result('review' if uid else 'unknown',uid)
    await db.execute('UPDATE core_transfers SET state=$2,remote_id=$3 WHERE number=$1',p.number,state,uid)
    return result(state,uid)
