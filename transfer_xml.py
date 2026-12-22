"""Read-only transfer XML field inventory for Prichal AI 0.3.58."""
import argparse
import asyncio
from datetime import date
import json
import re
from xml.etree import ElementTree as ET
from scripts.warehouse_probe import Invalid, TRANSFER, require, src
from scripts.diagnose_inventory_receipt import BoundedXML, download_xml, ProbeError, MAX_XML_BYTES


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
    body,_=await download_xml(obj["Ссылка"])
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
    args=parser.parse_args()
    try:
        result=asyncio.run(transfer(args.date,args.number))
    except (Invalid,ProbeError) as e:
        result={"error":str(e)}
    except (ET.ParseError, LookupError):
        result={"error":"UNRECOGNIZED_XML"}
    except Exception as e:
        result={"error":type(e).__name__}
    print(json.dumps(dict(result,remote_write=False),ensure_ascii=False,indent=2))
    raise SystemExit(int("error" in result))
