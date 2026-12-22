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
    root=ET.Element("Файл",{"Имя":"TEST_CORE_3643"})
    for attr in ('Формат','ВерсияФормата'):
        require(bool(source.get(attr)),'FORMAT_MISSING')
        root.set(attr,source.get(attr))
    d=ET.SubElement(root,"Документ",{"Номер":"TEST-3643","Дата":now.strftime("%d.%m.%Y"),"Время":now.strftime("%H.%M.%S").replace(".",":")})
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

async def main():
    ref=await transfer('2026-11-30','503')
    await asyncio.sleep(3)
    wh=await src.request('/retail/company/warehouses',{'companyId':259})
    await asyncio.sleep(3)
    return prepare(ref,wh,await prices.get_price('23109','81'))

if __name__=='__main__':
    from app.services import inventory_sources as src,price_lists as prices
    try:out=asyncio.run(main())
    except (Invalid,ProbeError) as e:out={'error':str(e)}
    except Exception as e:out={'error':type(e).__name__}
    xml=out.pop('xml',None)
    print(json.dumps(dict(out,remote_write=False),ensure_ascii=False,indent=2))
    if xml:print(xml)
