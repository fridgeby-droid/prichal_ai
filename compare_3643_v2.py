"""Read-only TEST-3643 verification."""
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

from decimal import Decimal
from datetime import datetime
from zoneinfo import ZoneInfo
PAIR=[("812","151493","MILLER 4.7% 0.44л",6),("1031","1516400","SPATEN MUNCHEN ж/б 0.5л",20)]
ROUTE={"478":"3я водопроводная 5с1","460":"Парковый 8"}

def money(x):
    if not x:return "empty"
    if not re.fullmatch(r"-?\d+(?:[.,]\d+)?",x):return "unknown"
    return "nonzero" if Decimal(x.replace(",",".")) else "zero"

def inspect_xml(body,number,day):
    root=ET.fromstring(body,parser=ET.XMLParser(target=BoundedXML()))
    for el in root.iter(): el.tag=el.tag.split('}')[-1]
    d=root.find('Документ')
    out=dict(format_ok=root.get('Формат')=='ВнутрПер',version_ok=root.get('ВерсияФормата')=='3.01',document=d is not None)
    if d is None:return out
    a=d.find('Отправитель/Склад')
    b=d.find('Получатель/Склад')
    rows=d.findall('ТаблДок/СтрТабл')
    out.update(number_ok=d.get('Номер')==number,date_ok=d.get('Дата')==day,
        sender_present=a is not None,receiver_present=b is not None,
        sender_ok=a is not None and norm(a.get('Название'))==norm(ROUTE['478']) and a.get('Идентификатор') in (None,'','478'),
        receiver_ok=b is not None and b.get('Идентификатор')=='460' and norm(b.get('Название'))==norm(ROUTE['460']),
        table=d.find('ТаблДок') is not None,lines=len(rows),info_fields=len(d.findall('ИнфПол/ТекстИнф')),
        prices=dict(Counter(money(r.get('Цена')) for r in rows)))
    if number=='TEST-3643':
        try:
            out['items_ok']=sorted((r.get('Идентификатор',''),r.get('ЕдИзм',''),Decimal(r.get('Кол_во','').replace(',','.'))) for r in rows)==sorted((code,'шт',q) for _,code,_,q in PAIR)
        except ArithmeticError:out['items_ok']=False
    return out

FIELDS=('Тип','Подтип','Версия','ПодВерсия','Название')
def metadata(x):
    result={}
    for key in FIELDS:
        value=x.get(key)
        if key not in x:result[key]='ABSENT'
        elif value is None or value=='':result[key]='EMPTY'
        elif key=='Название':result[key]='PRESENT'
        elif re.fullmatch(r'[а-яА-ЯёЁa-zA-Z0-9._-]{1,32}',str(value)):result[key]=str(value)
        else:result[key]='OTHER'
    return result

async def read(number,day,out,cache):
    out['stage']='search'
    found=[]
    for page in range(10):
        f={'Тип':TRANSFER,'ДатаС':day,'ДатаПо':day,'Маска':number.split('-')[-1],'Навигация':{'Страница':str(page),'РазмерСтраницы':'50'}}
        rows,more=src.document_page(await src.request(None,{'Фильтр':f},'СБИС.СписокДокументов'))
        found.extend(x.get('Идентификатор') for x in rows if x.get('Номер')==number and x.get('Удален')!='Да')
        if not more:break
        await asyncio.sleep(3)
    else:raise Invalid('PAGE_LIMIT')
    require(len(found)==1 and found[0],'NO_UNIQUE_DOCUMENT')
    out['stage']='read'
    await asyncio.sleep(3)
    data=await src.request(None,{'Документ':{'Идентификатор':found[0]}},'СБИС.ПрочитатьДокумент')
    d=data.get('Документ',data)
    require(d.get('Идентификатор')==found[0] and d.get('Тип')==TRANSFER and d.get('Дата')==day and d.get('Номер')==number and d.get('ЧастичныеДанные')!='Да' and d.get('Удален')!='Да','WRONG_DOCUMENT')
    flag=(d.get('Расширение') or {}).get('Проведен')
    files=[x for x in d.get('Вложение') or [] if x.get('Удален')!='Да']
    out.update(posted=flag if flag in ('Да','Нет') else None,archive=bool(d.get('СсылкаНаАрхив')),active=len(files),
        errors_present=any(bool(x.get(k)) for x in [d,*files] for k in ('Ошибка','Ошибки','ОшибкаОбработки')),
        attachments=[],xml=[])
    out['metadata']=[metadata(x) for x in files]
    cache[number]=(files,(d.get('Регламент') or {}).get('Идентификатор'))
    named={}
    for x in files:
        fn=(x.get('Файл') or {}).get('Имя') or ''
        kind=x.get('Тип') or ''
        out['attachments'].append(dict(type=kind if re.fullmatch('[А-Яа-яЁёA-Za-z0-9_]{1,32}',kind) else 'other',
            xml=fn.lower().endswith('.xml'),original_name=norm(fn)=='test_core_3643.xml'))
        if fn:named[fn]=kind
    out['stage']='archive'
    require(out['archive'],'NO_ARCHIVE')
    blob,_=await download_xml(d['СсылкаНаАрхив'],'archive')
    out['stage']='zip'
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        entries=z.infolist()
        require(len(entries)<=500,'ZIP_LIMIT')
        names=[e.filename.replace(chr(92),'/').split('/')[-1] for e in entries if e.filename.lower().endswith('.xml')]
    out['xml_count']=len(names)
    out['stage']='xml'
    for name in names[:12]:
        item=dict(listed=name in named,transfer_type=named.get(name)==TRANSFER,original_name=norm(name)=='test_core_3643.xml')
        out['xml'].append(item)
        try:item.update(inspect_xml(extract(blob,name),number,day))
        except Exception as e:item['error']=str(e) if isinstance(e,(Invalid,ProbeError)) else type(e).__name__
    out['stage']='done' if len(names)<=12 else 'limited'

async def main():
    cache={}
    report={'remote_write':False}
    for number,day in [('TEST-3643','18.12.2026'),('503','30.11.2026')]:
        if number=='503':await asyncio.sleep(3)
        out=report[number]={}
        try:await read(number,day,out,cache)
        except Exception as e:out['error']=str(e) if isinstance(e,(Invalid,ProbeError)) else type(e).__name__
    if len(cache)==2:
        (a,reg_a),(b,reg_b)=cache['TEST-3643'],cache['503']
        report['regulation_match']=bool(reg_a and reg_a==reg_b)
        if len(a)==len(b)==1:
            report['different_fields']=[k for k in FIELDS if a[0].get(k)!=b[0].get(k)]
    print(json.dumps(report,ensure_ascii=False,indent=2))

if __name__=='__main__':
    from app.services import inventory_sources as src
    asyncio.run(main())
