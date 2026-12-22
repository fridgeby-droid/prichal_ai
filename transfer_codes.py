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


from collections import defaultdict
FIELDS=("id","nomNumber","externalId","article","code","vendorCode","sku","hierarchicalId")

def scalar(x):
    return str(x) if type(x) in (str,int) and str(x).strip() else ""

async def collect(point,price):
    original=prices.price_get
    rows=[]
    async def observe(path,params):
        data=await original(path,params)
        if path=="/retail/v2/nomenclature/list":
            require(str(params["priceListId"])==price and str(params["pointId"])==point,"WRONG_LIST")
            batch,_=prices.page_data(data,"nomenclatures")
            rows.extend(r for r in batch if r.get("isParent") is not True)
        return data
    prices.price_get=observe
    try:
        snap=await prices.get_price(point,price)
    finally:
        prices.price_get=original
    h=snap.get("price_list") or {}
    require(snap.get("complete_snapshot") is True and h.get("id")==price and h.get("point_id")==point,"PARTIAL")
    ids={prices.identifier(r["id"]) for r in rows}
    require(ids=={p["id"] for p in snap["products"]} and len(ids)==snap["product_count"],"INCOMPLETE_CAPTURE")
    return rows

def report(lines,rows):
    names=defaultdict(set)
    fields={f:defaultdict(set) for f in FIELDS}
    for r in rows:
        key=(str(r["id"]),norm(r["name"]),norm(r["unit"]))
        if key[1]:names[key[1]].add(key)
        for f in FIELDS:
            val=scalar(r.get(f))
            if val:fields[f][val].add(key)
    out={"distinct_products":len({str(r["id"]) for r in rows}),
         "lines_with_name_in_catalog":sum(norm(x.get("Название")) in names for x in lines),
         "fields":{}}
    for f,index in fields.items():
        if not index:
            if f=="nomNumber":out["fields"][f]={"codes":0}
            continue
        c=Counter(exact=0,unique_id_name_unit=0,ambiguous=0)
        for row in lines:
            value=row.get("Идентификатор","")
            hits=index.get(value,set())
            if not hits:continue
            c["exact"]+=1
            if len({k[0] for k in hits})!=1:
                c["ambiguous"]+=1
                continue
            name=norm(row.get("Название"))
            unit=norm(row.get("ЕдИзм"))
            if not name or not all(k[1]==name for k in hits):c["name_difference"]+=1
            elif not unit or not all(k[2]==unit for k in hits):c["unit_difference"]+=1
            else:c["unique_id_name_unit"]+=1
        out["fields"][f]=dict(c,codes=len(index))
    return out

async def check(args):
    lines,_,_=await transfer(args.date,args.number)
    rows=[]
    out={"document_lines":len(lines),"prices":{},"all_prices_read":True}
    for price in dict.fromkeys(args.price or ["66","81","82","87"]):
        await asyncio.sleep(3)
        try:
            batch=await collect(args.point,price)
            summary=report(lines,batch)
            out["prices"][price]={"products":summary["distinct_products"],"names":summary["lines_with_name_in_catalog"],
                "nomNumber":summary["fields"]["nomNumber"]}
            rows.extend(batch)
        except Exception as e:
            out["prices"][price]={"error":type(e).__name__}
            out["all_prices_read"]=False
    if rows:out["combined_successful_prices"]=report(lines,rows)
    return out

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



if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--date",default="2026-11-30")
    parser.add_argument("--number",default="503")
    parser.add_argument("--point",default="23109")
    parser.add_argument("--price",action="append")
    args=parser.parse_args()
    try:
        from app.services import inventory_sources as src, price_lists as prices
        result=asyncio.run(check(args))
    except (Invalid,ProbeError) as e:
        result={"error":str(e)}
    except (ET.ParseError, LookupError):
        result={"error":"UNRECOGNIZED_XML"}
    except Exception as e:
        result={"error":type(e).__name__}
    print(json.dumps(dict(result,requests=trace,remote_write=False),ensure_ascii=False,indent=2))
    raise SystemExit(int("error" in result))
