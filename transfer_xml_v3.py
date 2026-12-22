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

def structure(body):
    require(0<len(body)<=MAX_XML_BYTES,"XML_SIZE_INVALID")
    require(not body.startswith(b"PK"),"PACKED_ATTACHMENT")
    require(not body.startswith(b"%PDF"),"PDF_ATTACHMENT")
    root=ET.fromstring(body,parser=ET.XMLParser(target=BoundedXML()))
    rows={}
    def name(field):
        key=field.rsplit("}",1)[-1]
        return key if re.fullmatch(r"[A-Za-zА-Яа-яёЁ_][A-Za-zА-Яа-яёЁ0-9_.-]{0,71}",key) else "?"
    def walk(node,path):
        path=path+"/"+name(node.tag)
        require(len(path)<=420 and (path in rows or len(rows)<100),"XML_PATH_LIMIT")
        row=rows.setdefault(path,[0,set()])
        row[0]+=1
        row[1].update(map(name,node.attrib))
        require(len(row[1])<=100,"XML_ATTRIBUTE_LIMIT")
        for child in node:
            walk(child,path)
    walk(root,"")
    return {"status":"TRANSFER_XML_READ_OK","paths":[f"{path} [{n}] "+", ".join(sorted(attrs))
            for path,(n,attrs) in rows.items()]}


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
    try:
        body,_=await download_xml(obj["Ссылка"],"attachment")
    except ProbeError as exc:
        if not str(exc).startswith(("ATTACHMENT_HTTP_","ATTACHMENT_HTML","REDIRECT_LOOP")):raise
        require(doc.get("СсылкаНаАрхив"),"NO_ARCHIVE_LINK")
        archive,_=await download_xml(doc["СсылкаНаАрхив"],"archive")
        body=extract(archive,obj.get("Имя"))
    if body.startswith(b"PK"):body=extract(body,obj.get("Имя"))
    return structure(body)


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
    return await read_doc(found[0],(TRANSFER,stamp,number))



if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--date",default="2026-11-30")
    parser.add_argument("--number",default="503")
    parser.add_argument("--xml",type=Path)
    args=parser.parse_args()
    try:
        if args.xml:
            with args.xml.open("rb") as f:
                result=structure(f.read(MAX_XML_BYTES+1))
        else:
            from app.services import inventory_sources as src
            result=asyncio.run(transfer(args.date,args.number))
    except (Invalid,ProbeError) as e:
        result={"error":str(e)}
    except (ET.ParseError, LookupError):
        result={"error":"UNRECOGNIZED_XML"}
    except Exception as e:
        result={"error":type(e).__name__}
    print(json.dumps(dict(result,requests=trace,remote_write=False),ensure_ascii=False,indent=2))
    raise SystemExit(int("error" in result))
