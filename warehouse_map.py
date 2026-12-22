"""Read-only transfer XML field inventory for Prichal AI 0.3.58."""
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
    return lines,wh[0][0],wh[1][0]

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
    return extract(archive,obj.get("Имя"))


async def transfer(day, number):
    stamp=date.fromisoformat(day).strftime("%d.%m.%Y")
    require(0<len(number)<=100 and re.search("[0-9]",number),"NUMBER_NEEDS_DIGIT")
    seen=set()
    found=[]
    for page in range(10):
        flt={"Тип":TRANSFER,"ДатаС":stamp,"ДатаПо":stamp,"Маска":number,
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
    return parse(await read_doc(found[0],(TRANSFER,stamp,number)),day,number)



STORES=dict(enumerate(["РЦ","10 Пятилетки, 4","Батумская, 5","Белинского, 6б","Вольская, 62",
    "Воронежская,13","Макаренко, 48","Маршала Рыбалко, 99","Шоссе космонавтов, 115а",
    "Серебристая, 7","Камская, 2/1","Парковый, 8","Яблокова, 14"]))
def key(v):
    return re.sub(r"[,\s]+","",norm(v))
def target(v):
    return next((i for i,n in STORES.items() if key(n)==key(v)),None)
def number(v):
    if type(v) in (int,str) and re.fullmatch('[1-9][0-9]{0,17}',str(v)):
        return str(v)
def ids(r,kind):
    names=("companyid","id") if kind=="companies" else ("warehouseid","id")
    for name in names:
        choices={number(v) for k,v in r.items() if k.lower().replace('_','')==name and number(v)}
        if choices:return next(iter(choices)) if len(choices)==1 else None
def rows(data,kind):
    if isinstance(data,dict):
        o=data.get('outcome')
        require(o is None or (isinstance(o,dict) and o.get('hasMore') is False),'PARTIAL_'+kind)
        data=data.get(kind)
    require(isinstance(data,list) and all(isinstance(r,dict) for r in data),'INVALID_'+kind)
    return data
def fields(records):
    return sorted({k for r in records for k in r if re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]{0,50}',k)})
def safe_name(x):
    if not isinstance(x,str) or not x.strip():return None
    if re.search(r'\d{9}|@|https?://|\bИП\b',x,re.I):return '[скрыто]'
    return ' '.join(x.split())[:100]
def failure(e):
    return str(e) if isinstance(e,(Invalid,ProbeError)) else type(e).__name__
async def run():
    data=rows(await src.request('/retail/company/list',{}),'companies')
    out=dict(company_fields=fields(data),companies=len(data),missing_company_id=0,
             company_candidates=[],warehouses=[],errors=[],mapping_confirmed=False)
    orgs=set()
    for r in data:
        cid=ids(r,'companies')
        idx=target(r.get('name'))
        if idx is not None:
            out['company_candidates'].append([idx or 'РЦ',cid])
        if not cid:out['missing_company_id']+=1
        else:orgs.add(cid)
    require(len(orgs)<=30,'TOO_MANY_COMPANIES')
    whfields=set()
    for cid in sorted(orgs,key=int):
        await asyncio.sleep(3)
        try:
            batch=rows(await src.request('/retail/company/warehouses',{'companyId':int(cid)}),'warehouses')
            whfields.update(fields(batch))
            for r in batch:
                title=safe_name(r.get('name') or r.get('warehouseName'))
                wid=ids(r,'warehouses')
                out['warehouses'].append(dict(company_id=cid,warehouse_id=wid,name=title))
        except Exception as e:
            out['errors'].append([cid,failure(e)])
            if getattr(getattr(e,'response',None),'status_code',None) in (401,403,429):break
    out['warehouse_fields']=sorted(whfields)
    out['address_candidates']={}
    for i,n in STORES.items():
        out['address_candidates'][str(i or 'РЦ')]=sorted({r['warehouse_id'] for r in out['warehouses']
            if r['warehouse_id'] and key(r['name'])==key(n)})
    await asyncio.sleep(3)
    try:
        _,a,b=await transfer('2026-11-30','503')
        ref={}
        for role,x in [('sender',a),('receiver',b)]:
            title=safe_name(x.get('Название'))
            wid=number(x.get('Идентификатор'))
            ref[role]=dict(name=title,xml_id=wid,
                by_name=sorted({r['warehouse_id'] for r in out['warehouses'] if title and title!='[скрыто]' and
                    key(r['name'])==key(title) and r['warehouse_id']}),
                id_and_name_match=any(wid and title and title!='[скрыто]' and r['warehouse_id']==wid and
                    key(r['name'])==key(title) for r in out['warehouses']))
        out['transfer_503']=ref
    except Exception as e:out['transfer_error']=failure(e)
    return out
if __name__=="__main__":
    from app.services import inventory_sources as src
    try:result=asyncio.run(run())
    except Exception as e:result={'error':failure(e)}
    print(json.dumps(dict(result,remote_write=False),ensure_ascii=False,indent=2))
