"""Single sample only. Default read-only. --create-b invokes one write, no workflow actions."""
import argparse
import asyncio
from datetime import date
import json
import re
from xml.etree import ElementTree as ET
import io
import hashlib
import logging
import zipfile
from pathlib import Path
from urllib.parse import urlsplit,urljoin
TRANSFER="ВнутрПрм"
trace=[]
class Invalid(ValueError): pass
def require(condition, code):
    if not condition: raise Invalid(code)

MAX_XML_BYTES=8*1024*1024


class ProbeError(ValueError):
    pass


def checked_attachment_url(value):
    if not isinstance(value,str) or len(value)>12000 or any(ord(c)<33 for c in value) or '\\' in value:
        raise ProbeError('ATTACHMENT_URL_INVALID')
    try:
        url=urlsplit(value);host=(url.hostname or '').lower();port=url.port
    except ValueError:
        raise ProbeError('ATTACHMENT_URL_INVALID') from None
    if (url.scheme!='https' or url.username or url.password or url.fragment or port not in (None,443)
        or not any(host==domain or host.endswith('.'+domain) for domain in ('sbis.ru','saby.ru'))):
        raise ProbeError('ATTACHMENT_HOST_NOT_ALLOWED')
    return value


async def download_xml(reference,kind):
    """Bounded read of a fresh Saby attachment link; never forward auth on redirects."""
    import httpx
    url=checked_attachment_url(reference)
    auth_hosts={'online.sbis.ru','online.saby.ru','api.sbis.ru','api.saby.ru'}
    origin=urlsplit(url).hostname
    token=await src.saby_client._authenticate() if origin in auth_hosts else None
    seen=set()
    # Signed URLs and tokens must not reach httpx/httpcore logs.
    loggers=[logging.getLogger(n) for n in ('httpx','httpcore')]
    states=[log.disabled for log in loggers]
    for log in loggers:log.disabled=True
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60,connect=20),follow_redirects=False) as client:
            for attempt in range(8):
                host=urlsplit(url).hostname
                require(url not in seen,"REDIRECT_LOOP")
                seen.add(url)
                headers={"X-SBISAccessToken":token} if token and host==origin else {}
                client.cookies.clear()
                async with client.stream('GET',url,headers=headers) as response:
                    media=response.headers.get('content-type','').split(';')[0].lower()
                    trace.append(dict(source=kind,host=host if re.fullmatch(r"[a-z0-9.-]{1,100}",host) else "other",
                                      auth=bool(headers),http=response.status_code,
                                      media=media if media in ("application/json","text/html","text/plain","application/xml","text/xml","application/zip","application/octet-stream") else "other"))
                    if response.status_code in (301,302,303,307,308):
                        require(response.headers.get('location'),'NO_LOCATION')
                        url=checked_attachment_url(urljoin(url,response.headers['location']))
                        continue
                    if response.status_code!=200:raise ProbeError(kind.upper()+'_HTTP_'+str(response.status_code))
                    if media=="text/html":raise ProbeError(kind.upper()+"_HTML")
                    length=response.headers.get('content-length','')
                    if length.isdigit() and int(length)>MAX_XML_BYTES:raise ProbeError('ATTACHMENT_TOO_LARGE')
                    body=bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body)>MAX_XML_BYTES:raise ProbeError('ATTACHMENT_TOO_LARGE')
                    return bytes(body),{'bytes':len(body),'sha256':hashlib.sha256(body).hexdigest(),
                        'authenticated_download':bool(headers)}
            raise ProbeError('ATTACHMENT_REDIRECT_LIMIT')
    finally:
        for log,state in zip(loggers,states):log.disabled=state


class BoundedXML(ET.TreeBuilder):
    def __init__(self):super().__init__();self.depth=0;self.count=0
    def start(self,tag,attrs):
        self.depth+=1;self.count+=1
        if self.depth>50 or self.count>100000:raise ProbeError('XML_STRUCTURE_LIMIT')
        return super().start(tag,attrs)
    def end(self,tag):
        result=super().end(tag);self.depth-=1;return result
    def doctype(self,*args):raise ProbeError('XML_DTD_FORBIDDEN')



def extract(data,filename):
    require(data.startswith(b'PK'),'NOT_ZIP')
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries=z.infolist()
        require(len(entries)<=500,'ARCHIVE_TOO_MANY_FILES')
        require(isinstance(filename,str) and filename.strip(),'NO_ATTACHMENT_NAME')
        matches=[e for e in entries if not e.is_dir() and e.filename.replace(chr(92),'/').split('/')[-1]==filename]
        require(len(matches)==1,'NO_UNIQUE_ARCHIVE_MATCH')
        entry=matches[0]
        require(not entry.flag_bits & 1 and entry.compress_type in (0,8),'UNSUPPORTED_ARCHIVE')
        require(0<entry.file_size<=MAX_XML_BYTES,'XML_SIZE_INVALID')
        with z.open(entry) as stream:
            return stream.read(MAX_XML_BYTES+1)


from collections import Counter

def norm(x):
    return " ".join(str(x or "").casefold().split())

def shape(x):
    if not x:return "empty"
    if re.fullmatch("[0-9]+",x):return "numeric"
    if re.fullmatch("[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}",x):return "uuid"
    return "other"

def parse(body,day,number):
    require(0<len(body)<=MAX_XML_BYTES,"XML_SIZE_INVALID")
    root=ET.fromstring(body,parser=ET.XMLParser(target=BoundedXML()))
    for n in root.iter():n.tag=n.tag.split("}")[-1]
    docs=root.findall("Документ")
    require(root.tag=="Файл" and len(docs)==1,"INVALID_XML")
    d=docs[0]
    require(d.get("Номер")==number and d.get("Дата") in (day,date.fromisoformat(day).strftime("%d.%m.%Y")),"XML_DATE_OR_NUMBER_MISMATCH")
    lines=d.findall("ТаблДок/СтрТабл")
    wh=[d.findall(k+"/Склад") for k in ("Отправитель","Получатель")]
    require(lines and all(len(w)==1 for w in wh),"UNEXPECTED_FORMAT")
    return root,lines,wh[0][0],wh[1][0]

async def read_doc(uid, expected=None):
    doc = await src.request(None,{"Документ":{"Идентификатор":uid}},"СБИС.ПрочитатьДокумент")
    doc = doc.get("Документ",doc)
    require(isinstance(doc,dict) and doc.get("Идентификатор")==uid
            and doc.get("ЧастичныеДанные","Нет")=="Нет" and doc.get("Удален","Нет")=="Нет","INVALID_DOCUMENT")
    if expected:
        require((doc.get("Тип"),doc.get("Дата"),doc.get("Номер"))==expected,"DOCUMENT_MISMATCH")
    files = doc.get("Вложение") or []
    require(isinstance(files,list) and all(isinstance(f,dict) for f in files),"ATTACHMENT_FORMAT")
    matches=[f for f in files if f.get("Тип")==TRANSFER and f.get("Удален","Нет")=="Нет"]
    require(len(matches)==1,"TRANSFER_ATTACHMENT_NOT_UNIQUE")
    item=matches[0]
    require(item.get("Зашифрован","Нет")=="Нет","ENCRYPTED_OR_UNKNOWN")
    require(item.get("Упакован") in (None,"","Нет"),"PACKED_ATTACHMENT")
    obj=item.get("Файл")
    require(isinstance(obj,dict) and obj.get("Ссылка"),"NO_DOWNLOAD_REFERENCE")
    require(doc.get("СсылкаНаАрхив"),"NO_ARCHIVE_LINK")
    archive,_=await download_xml(doc["СсылкаНаАрхив"],"archive")
    return extract(archive,obj.get("Имя")),doc


async def transfer(day, number):
    stamp=date.fromisoformat(day).strftime("%d.%m.%Y")
    require(0<len(number)<=100 and re.search("[0-9]",number),"NUMBER_NEEDS_DIGIT")
    seen=set()
    found=[]
    for page in range(10):
        flt={"Тип":TRANSFER,"ДатаС":stamp,"ДатаПо":stamp,"Маска":number.split("-")[-1],
             "Навигация":{"Страница":str(page),"РазмерСтраницы":"50"}}
        result=await src.request(None,{"Фильтр":flt},"СБИС.СписокДокументов")
        rows, more=src.document_page(result)
        for row in rows:
            uid=row.get("Идентификатор")
            require(isinstance(uid,str) and uid and uid not in seen,"INVALID_PAGE")
            seen.add(uid)
            if (row.get("Тип"),row.get("Дата"),row.get("Номер"))==(TRANSFER,stamp,number) and row.get("Удален","Нет")=="Нет":
                found.append(uid)
        if not more:
            break
        await asyncio.sleep(3)
    else:
        raise Invalid("PAGE_LIMIT")
    require(len(found)==1,"AMBIGUOUS" if found else "NO_EXACT_MATCH")
    await asyncio.sleep(3)
    body,doc=await read_doc(found[0],(TRANSFER,stamp,number))
    return (*parse(body,day,number),doc)



from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo
PAIR=[("812","151493","MILLER 4.7% 0.44л",6),("1031","1516400","SPATEN MUNCHEN ж/б 0.5л",20)]
ROUTE={"478":"3я водопроводная 5с1","460":"Парковый 8"}

def money(x):
    if not x:return "empty"
    if not re.fullmatch(r"-?\d+(?:[.,]\d+)?",x):return "unknown"
    return "nonzero" if Decimal(x.replace(",",".")) else "zero"

def prepare(ref,warehouses,snap):
    source,lines,a,b,doc=ref
    require(norm(a.get('Название'))==norm(ROUTE['478']) and a.get('Идентификатор') in (None,'','478')
        and b.get('Идентификатор')=='460' and norm(b.get('Название'))==norm(ROUTE['460']),'REFERENCE_ROUTE_CHANGED')
    if isinstance(warehouses,dict):
        require((warehouses.get('outcome') or {}).get('hasMore') is False,'WAREHOUSES_PARTIAL')
        warehouses=warehouses.get('warehouses')
    require(isinstance(warehouses,list),'WAREHOUSES_FORMAT')
    for wid,title in ROUTE.items():
        matches=[w for w in warehouses if str(w.get('id'))==wid or norm(w.get('name'))==norm(title)]
        require(len(matches)==1 and str(matches[0].get('id'))==wid and norm(matches[0].get('name'))==norm(title),'WAREHOUSE_MISMATCH')
    h=snap['price_list']
    require(snap.get('complete_snapshot') is True and h['point_id']=='23109' and h['id']=='81'
            and len(snap['products'])==snap['product_count'],'INVALID_PRICE')
    now=datetime.now(ZoneInfo('Asia/Yekaterinburg'))
    root=ET.Element("Файл",{"Имя":"TEST_CORE_3643B"})
    for attr in ('Формат','ВерсияФормата'):
        require(bool(source.get(attr)),'FORMAT_MISSING')
        root.set(attr,source.get(attr))
    d=ET.SubElement(root,"Документ",{"Номер":"TEST-3643B","Дата":now.strftime("%d.%m.%Y"),"Время":now.strftime("%H.%M.%S").replace(".",":")})
    table=ET.SubElement(d,"ТаблДок")
    ET.SubElement(table,"ИтогТабл",{"Кол_во":str(sum(t[-1] for t in PAIR))})
    for n,(pid,code,title,qty) in enumerate(PAIR,1):
        hits=[p for p in snap['products'] if p.get('id')==pid or p.get('nom_number')==code]
        require(len(hits)==1,'MISSING_OR_AMBIGUOUS_'+pid)
        p=hits[0]
        require(p['id']==pid and p.get('nom_number')==code and norm(p['name'])==norm(title) and p['unit']=='шт','PRODUCT_CHANGED_'+pid)
        ET.SubElement(table,"СтрТабл",{"ПорНомер":str(n),"Название":p['name'],"Идентификатор":code,"ЕдИзм":"шт","Кол_во":str(qty)})
    for role,wh in (('Отправитель',a),('Получатель',b)):
        node=ET.SubElement(d,role)
        ET.SubElement(node,'Склад',{k:v for k,v in wh.attrib.items() if k in ('Название','Идентификатор')})
    ET.indent(root)
    return dict(status='LOCAL_XML_PREVIEW_ONLY',order_id=3643,sender=478,receiver=460,
        reference_line_count=len(lines),reference_amounts={k:dict(Counter(money(x.get(k)) for x in lines)) for k in ('Цена','Сумма')},
        regulation_id_present=bool((doc.get('Регламент') or {}).get('Идентификатор')),
        reference_info_fields=len(source.findall('Документ/ИнфПол/ТекстИнф')),
        omitted=['organization','amounts','info_fields'],xml=ET.tostring(root,encoding='unicode'))

import base64
import os
NUMBER="TEST-3643B"
LOCK=Path(__file__).resolve().with_name(".test-3643.create-b.attempt")
REPORT=dict(number=NUMBER,write_attempted=False,posting_requested=False,prices_sent=False)

def attachment(d):
    files=[a for a in d['Вложение'] if a.get('Удален','Нет')=='Нет']
    require(len(files)==1 and files[0].get('Тип')==TRANSFER,'CHECK_ATTACHMENTS')
    return files[0]

def meta(d):
    a=attachment(d)
    out={k:(a[k] if isinstance(a[k],str) and re.fullmatch(r'[а-яА-ЯёЁa-zA-Z0-9._-]{0,32}',a[k]) else 'OTHER')
         for k in ('Подтип','ВерсияФормата','ПодверсияФормата','ПодВерсияФормата','Служебный') if k in a}
    out.update(number_matches=bool(a.get('Номер') and a['Номер']==d.get('Номер')),
               date_matches=bool(a.get('Дата') and a['Дата']==d.get('Дата')))
    return out

def formal(ref,doc):
    a=attachment(ref)
    require(a.get('Подтип')==TRANSFER and a.get('Служебный','Нет')=='Нет','REFERENCE_CHANGED')
    target=attachment(doc)
    target.update(Подтип=TRANSFER,Название='Внутреннее перемещение № '+NUMBER+' от '+doc['Дата'])
    for k in ('ВерсияФормата','ПодверсияФормата','ПодВерсияФормата'):
        if a.get(k):
            require(isinstance(a[k],str) and re.fullmatch(r'[0-9.]{1,16}',a[k]),'UNKNOWN_VERSION')
            target[k]=a[k]
    REPORT.update(reference=meta(ref),planned=meta(doc))

def build(ref,wh,snap):
    sample=prepare(ref,wh,snap)
    source,_,_,_,doc=ref
    require(source.get('Формат')=='ВнутрПер' and source.get('ВерсияФормата')=='3.01','FORMAT_CHANGED')
    reg=(doc.get('Регламент') or {}).get('Идентификатор')
    require(isinstance(reg,str) and reg.strip(),'NO_REGULATION')
    company=source.find('Документ/Отправитель/СвФЛ')
    require(company is not None and re.fullmatch(r'\d{12}',company.get('ИНН','')),'NO_ORGANIZATION')
    inn=company.get('ИНН')
    own=((doc.get('НашаОрганизация') or {}).get('СвФЛ') or {}).get('ИНН')
    require(not own or own==inn,'ORGANIZATION_MISMATCH')
    root=ET.fromstring(sample["xml"])
    d=root.find('Документ')
    sender=d.find('Отправитель')
    label=source.find('Документ/Отправитель').get('Название')
    if label:sender.set('Название',label)
    sender.insert(0,ET.Element('СвФЛ',{k:v for k,v in company.attrib.items()
        if k in ('ИНН','Имя','Фамилия','Отчество','Название','ОКПО')}))
    require(not any({'Цена','Сумма'} & set(x.attrib) for x in root.iter()),'AMOUNTS_FORBIDDEN')
    raw=ET.tostring(root,encoding='utf-8',xml_declaration=True)
    return {"Тип":TRANSFER,"Регламент":{"Идентификатор":reg},"Номер":NUMBER,"Дата":d.get('Дата'),
        "НашаОрганизация":{"СвФЛ":{"ИНН":inn}},
        "Примечание":"ТЕСТ Причал Core 3643B. Только две позиции. НЕ ПРОВОДИТЬ.",
        "Вложение":[{"Тип":TRANSFER,"Файл":{"Имя":"TEST_CORE_3643B.xml",
        "ДвоичныеДанные":base64.b64encode(raw).decode('ascii')}}]}

async def lookup():
    today=datetime.now(ZoneInfo('Asia/Yekaterinburg')).date()
    require(today>=date(2026,12,18),'CHECK_CLOCK')
    matches=[]
    for page in range(10):
        flt={"Тип":TRANSFER,"ДатаС":"18.12.2026","ДатаПо":today.strftime('%d.%m.%Y'),
             "Навигация":{"Страница":str(page),"РазмерСтраницы":"50"}}
        rows,more=src.document_page(await src.request(None,{"Фильтр":flt},"СБИС.СписокДокументов"))
        for row in rows:
            require(isinstance(row.get('Номер'),str),'INCOMPLETE_SEARCH')
            if row['Номер'].strip().upper()=='TEST-3643':continue
            if row['Номер'].strip().upper()!=NUMBER:
                require('3643' not in row['Номер'] and 'причал core 3643' not in norm(row.get('Примечание'))
                        and 'test_core_3643' not in norm(row.get('Вложение')), 'POSSIBLE_DUPLICATE')
            else:
                require(row.get('Идентификатор') and row.get('Удален','Нет')=='Нет','NUMBER_ALREADY_USED')
                matches.append(row['Идентификатор'])
        if not more:break
        await asyncio.sleep(3)
    else:raise Invalid('SEARCH_LIMIT')
    require(len(matches)<=1,'MULTIPLE_DOCUMENTS')
    return matches[0] if matches else None

async def verify(uid):
    await asyncio.sleep(3)
    data=await src.request(None,{"Документ":{"Идентификатор":uid}},"СБИС.ПрочитатьДокумент")
    d=data.get('Документ',data)
    require(d.get("Идентификатор")==uid and d.get('Тип')==TRANSFER and d.get('Номер')==NUMBER
            and d.get('Удален','Нет')=='Нет' and d.get('ЧастичныеДанные','Нет')=='Нет','READBACK_MISMATCH')
    flag=(d.get('Расширение') or {}).get('Проведен')
    REPORT.update(document_found=True,posted=flag if flag in ('Да','Нет') else None,
                  status={'Да':'STOP_POSTED','Нет':'NOT_POSTED_FLAG'}.get(flag,'CHECK_POSTING_MANUALLY'))
    REPORT['warehouse_ui_verified']=False
    if flag=='Да':return
    REPORT['saved_attachment']=meta(d)
    try:
        files=[i for i in d['Вложение'] if i.get('Тип')==TRANSFER and i.get('Удален','Нет')=='Нет']
        require(len(files)==1,'MISSING_ATTACHMENT')
        archive,_=await download_xml(d['СсылкаНаАрхив'],'archive')
        raw=extract(archive,files[0]['Файл']['Имя'])
        day=datetime.strptime(d['Дата'],'%d.%m.%Y').date().isoformat()
        _,lines,a,b=parse(raw,day,NUMBER)
        REPORT['xml_route_ok']=norm(a.get('Название'))==norm(ROUTE['478']) and a.get('Идентификатор') in (None,'','478') and b.get('Идентификатор')=='460' and norm(b.get('Название'))==norm(ROUTE['460'])
        REPORT['xml_items_ok']=sorted((r.get('Идентификатор'),r.get('ЕдИзм'),Decimal(r.get('Кол_во').replace(',','.'))) for r in lines)==sorted((code,'шт',q) for _,code,_,q in PAIR)
        REPORT['xml_nonzero_prices']=sum(money(r.get('Цена'))=='nonzero' for r in lines)
    except Exception as e:REPORT['xml_check']=str(e) if isinstance(e,(Invalid,ProbeError)) else type(e).__name__

def diagnostic(err,token,document):
    xml=ET.fromstring(base64.b64decode(document['Вложение'][0]['Файл']['ДвоичныеДанные']))
    private={token}
    for node in xml.findall('Документ/Отправитель/СвФЛ')+xml.findall('Документ/Отправитель'):
        private.update(node.attrib.values())
    def clean(s):
        for value in sorted(private,key=len,reverse=True):
            if value:s=re.sub(re.escape(value),'…',s,flags=re.I)
        s=re.sub(r'(?is)<[^>]*(?:>|$)|https?://\S+|\S+@\S+','…',s)
        s=re.sub(r'(?i)(?:bearer|token|password|секрет|пароль|authorization|cookie|ключ доступа|session)\b.*','…',s)
        s=re.sub(r'[a-zA-Z0-9_+/=.-]{20,}|\d{6,}','…',s)
        return ' '.join(s.split())[:450]
    out={}
    def walk(v,path='',depth=0):
        if depth>4 or len(out)>=10:return
        if isinstance(v,list):
            for i,x in enumerate(v[:3]):walk(x,path+str(i)+'.',depth+1)
        if not isinstance(v,dict):return
        for key,x in v.items():
            k=key.lower()
            if k not in ('message','details','description','type','code','error_code','errorcode','classid','class','data','errors','error','text','сообщение','описание','код'):continue
            if isinstance(x,(dict,list)):walk(x,path+k+'.',depth+1)
            elif isinstance(x,(str,int)):
                if k in ('error_code','errorcode','classid','код','code') and re.fullmatch(r'[0-9A-Fa-f]{8,9}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}',str(x)):
                    out[path+k]=x
                elif k!='data':out[path+k]=clean(str(x))
    walk(err if isinstance(err,dict) else {'message':err})
    return out or {'message':'NO_DETAILS'}

async def create(document):
    import httpx
    require(document['Тип']==TRANSFER and document['Номер']==NUMBER and 'Идентификатор' not in document,'WRONG_DOCUMENT')
    token=await src.saby_client._authenticate()
    payload={"jsonrpc":"2.0","id":1,"method":"СБИС.ЗаписатьДокумент","params":{"Документ":document}}
    raw=json.dumps(payload,ensure_ascii=False).encode()
    async with httpx.AsyncClient(timeout=60,follow_redirects=False,trust_env=False) as client:
        with LOCK.open('x') as f:
            f.write(NUMBER)
            f.flush()
            os.fsync(f.fileno())
        REPORT.update(write_attempted=True,status='UNKNOWN_DO_NOT_REPEAT')
        resp=await client.post('https://online.sbis.ru/service/?srv=1',content=raw,
               headers={'X-SBISAccessToken':token,'Content-Type':'application/json-rpc;charset=utf-8'})
        REPORT['http']=resp.status_code
        data=resp.json()
        err=data.get('error') or data.get('errors') or {}
        if err or not resp.is_success:
            if isinstance(err,dict) and type(err.get('code')) is int:REPORT['rpc_code']=err['code']
            REPORT['diagnostic']=diagnostic(err,token,document)
            if 'нет прав на создание' in norm(REPORT['diagnostic']):
                REPORT['status']='ACCESS_DENIED_DO_NOT_REPEAT'
            print(json.dumps({'http':resp.status_code,'diagnostic':REPORT['diagnostic']},ensure_ascii=False),flush=True)
            return None
        result=data.get('result') or {}
        return result.get('Документ',result).get('Идентификатор')

async def run(args):
    await src.saby_client._authenticate(force=True)
    REPORT['fresh_auth']=True
    uid=await lookup()
    if uid:
        REPORT['already_exists']=True
        return await verify(uid)
    if args.check:
        REPORT['status']='NOT_FOUND_CHECK_MANUALLY'
        return
    require(not LOCK.exists(),'PRIOR_ATTEMPT_CHECK_MANUALLY')
    await asyncio.sleep(3)
    ref=await transfer('2026-11-30','503')
    await asyncio.sleep(3)
    original=await transfer('2026-12-18','TEST-3643')
    REPORT['original']=meta(original[-1])
    require((original[-1].get('Расширение') or {}).get('Проведен')=='Нет' and not attachment(original[-1]).get('Подтип'),'ORIGINAL_CHANGED')
    await asyncio.sleep(3)
    wh=await src.request('/retail/company/warehouses',{'companyId':259})
    await asyncio.sleep(3)
    doc=build(ref,wh,await prices.get_price('23109','81'))
    formal(ref[-1],doc)
    REPORT.update(sender=478,receiver=460,items={'151493':6,'1516400':20},date=doc['Дата'],status='PREVIEW_ONLY')
    if not args.create_b:return
    await asyncio.sleep(3)
    require(not await lookup(),'NUMBER_ALREADY_USED')
    require(doc['Дата']=='18.12.2026' and datetime.now(ZoneInfo('Asia/Yekaterinburg')).date()==date(2026,12,18),'TEST_DATE_EXPIRED')
    uid=await create(doc)
    if not uid:
        await asyncio.sleep(4)
        uid=await lookup()
    if uid:
        require(uid not in (ref[-1]['Идентификатор'],original[-1]['Идентификатор']),'UNEXPECTED_REFERENCE_ID')
        await verify(uid)

if __name__=='__main__':
    from app.services import inventory_sources as src,price_lists as prices
    parser=argparse.ArgumentParser(allow_abbrev=False)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--create-b',action='store_true')
    mode.add_argument('--check',action='store_true')
    try:asyncio.run(run(parser.parse_args()))
    except Exception as e:
        REPORT['error']=str(e) if isinstance(e,(Invalid,ProbeError)) else type(e).__name__
        REPORT['status']='CHECK_MANUALLY_DO_NOT_REPEAT' if REPORT['write_attempted'] else 'STOPPED'
    print(json.dumps(REPORT,ensure_ascii=False,indent=2))
