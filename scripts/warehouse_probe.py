"""Operator-only Saby read probe. No database or Telegram initialization."""
import argparse
import asyncio
import csv
import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
from app.services import inventory_sources as src, price_lists as prices

TRANSFER = "ВнутрПрм"


class Invalid(Exception):
    pass


def require(ok, code):
    if not ok:
        raise Invalid(code)


def ident(x):
    try:
        return prices.identifier(x)
    except prices.ExportError:
        raise Invalid("INVALID_ID") from None


def load_pair(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        reader = csv.DictReader(f, delimiter=";" if ";" in sample.split("\n")[0] else ",")
        require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames), "CSV_HEADER")
        rows = [next(reader, None) for _ in range(3)]
    require(rows[0] and rows[1] and rows[2] is None, "EXACTLY_TWO_ROWS")
    a,b = rows[:2]
    for key in ("order_id","store_id","store_name","source_connection","point_id","price_list_id"):
        require(a.get(key) and a[key].strip() and a[key]==b.get(key), "MIXED_OR_MISSING_"+key.upper())
    items = {}
    for row in (a,b):
        pid = ident(row.get("source_item_id"))
        require(pid not in items, "DUPLICATE_ITEM")
        qty = (row.get("quantity") or "").strip().replace(",",".")
        require(re.fullmatch(r"[0-9]{1,12}(?:[.][0-9]{1,6})?",qty) and Decimal(qty)>0,"INVALID_QUANTITY")
        unit = (row.get("unit") or "").strip()
        require(unit, "MISSING_UNIT")
        items[pid] = {"unit":unit,"quantity":qty}
    return {"order_id":ident(a["order_id"]), "core_store":ident(a["store_id"]),
            "point":ident(a["point_id"]), "price":ident(a["price_list_id"]), "items":items}


async def preview(path, company, sender, receiver):
    pair = load_pair(path)
    company, sender, receiver = map(ident,(company,sender,receiver))
    require(sender!=receiver,"SAME_WAREHOUSE")
    data = await src.request("/retail/company/warehouses",{"companyId":int(company)})
    if isinstance(data,dict):
        require(not data.get("outcome") or (isinstance(data["outcome"],dict)
                and data["outcome"].get("hasMore") is False),"WAREHOUSES_PARTIAL")
        data = data.get("warehouses")
    require(isinstance(data,list) and all(isinstance(w,dict) for w in data),"WAREHOUSE_FORMAT")
    ids = [ident(w.get("id")) for w in data]
    require(ids.count(sender)==ids.count(receiver)==1,"WAREHOUSE_NOT_UNIQUE_OR_MISSING")
    await asyncio.sleep(3)
    snapshot = await prices.get_price(pair["point"],pair["price"])
    header = snapshot.get("price_list") or {}
    require(snapshot.get("complete_snapshot") is True and header.get("id")==pair["price"]
            and header.get("point_id")==pair["point"],"PRICE_MISMATCH")
    products = snapshot.get("products")
    require(isinstance(products,list) and len(products)==snapshot.get("product_count"),"PARTIAL_PRICE")
    for pid,item in pair["items"].items():
        matches = [p for p in products if p.get("id")==pid]
        require(len(matches)==1,"PRODUCT_MISSING_OR_AMBIGUOUS")
        require(matches[0].get("unit")==item["unit"],"UNIT_MISMATCH")
        item["name"] = matches[0]["name"]
    await asyncio.sleep(3)
    result = await src.fetch_balances(company,sender,list(pair["items"]))
    require(result.get("complete_requested_scope") is True and result.get("company_id")==company
            and result.get("warehouse_id")==sender and set(result["balances"])==set(pair["items"]),
            "STOCK_SCOPE_MISMATCH")
    return dict(pair, status="PAIR_READ_OK",company=company, sender=sender, receiver=receiver,
                store_mapping_confirmed=False, stock_units_confirmed=False,
                balance_ids_matched=True, preview_only=True)


async def read_doc(uid, expected=None):
    doc = await src.request(None,{"Документ":{"Идентификатор":uid}},"СБИС.ПрочитатьДокумент")
    doc = doc.get("Документ",doc)
    require(isinstance(doc,dict) and doc.get("Идентификатор")==uid
            and doc.get("ЧастичныеДанные","Нет")=="Нет" and doc.get("Удален","Нет")=="Нет","INVALID_DOCUMENT")
    if expected:
        require((doc.get("Тип"),doc.get("Дата"),doc.get("Номер"))==expected,"DOCUMENT_MISMATCH")
    files = doc.get("Вложение") or []
    require(isinstance(files,list) and all(isinstance(f,dict) for f in files),"ATTACHMENT_FORMAT")
    def code(v):
        return v if isinstance(v,str) and re.fullmatch(r"[а-яА-ЯёЁa-zA-Z0-9_.-]{1,64}",v) else None
    state = doc.get("Состояние")
    ext = doc.get("Расширение")
    posted = ext.get("Проведен") if isinstance(ext,dict) else None
    accounting = doc.get("ВложениеУчета",[])
    require(isinstance(accounting,list) and all(isinstance(f,dict) for f in accounting),"ACCOUNTING_FORMAT")
    def related(key):
        rows = doc.get(key,[])
        if not isinstance(rows,list):
            return None
        return [code(link["Документ"].get("Тип")) for link in rows if isinstance(link,dict)
                and isinstance(link.get("Документ"),dict)]
    return {"status":"DOCUMENT_READ_OK",
            "source_posted_flag":posted if posted in ("Да","Нет") else None,
            "basis_types":related("ДокументОснование"),"child_types":related("ДокументСледствие"),
            "accounting_types":[code(f.get("Тип")) for f in accounting],
            "type":code(doc.get("Тип")),
            "state_code":code(state.get("Код")) if isinstance(state,dict) else None,
            "attachment_types":[code(f.get("Тип")) for f in files],
            "fields_present":[k for k in ("Склад","СкладОтправитель","СкладПолучатель","Номенклатура",
                "Товары","Регламент","ДокументОснование","ДокументСледствие") if doc.get(k)],
            "posting_confirmed":False,"assembly_possible":None}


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


async def run(args):
    if args.mode=="transfer":
        return await transfer(args.date,args.number)
    if args.mode=="document":
        return await read_doc(str(UUID(args.id)))
    return await preview(args.csv,args.company,args.sender,args.receiver)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_subparsers(dest="mode",required=True)
    t=modes.add_parser("transfer")
    t.add_argument("--date",required=True)
    t.add_argument("--number",required=True)
    modes.add_parser("document").add_argument("--id",required=True)
    p=modes.add_parser("pair")
    for k in ("csv","company","sender","receiver"):
        p.add_argument("--"+k,required=True)
    args=parser.parse_args()
    try:
        report=asyncio.run(run(args))
    except Invalid as exc:
        report={"error":str(exc)}
    except prices.ExportError as exc:
        report={"error":exc.code}
    except httpx.HTTPStatusError as exc:
        report={"error":"HTTP_"+str(exc.response.status_code)}
    except httpx.RequestError:
        report={"error":"NETWORK_ERROR"}
    except (ValueError, OSError, csv.Error, KeyError, TypeError) as exc:
        message=str(exc)
        report={"error":message if re.fullmatch("[A-Z_]{3,70}",message) else "INPUT_OR_RESPONSE_INVALID"}
    except Exception:
        report={"error":"PROBE_FAILED"}
    print(json.dumps(dict(report,mode=args.mode,remote_write=False,write_access_tested=False),
                     ensure_ascii=False,indent=2))
    return int("error" in report)


if __name__=="__main__":
    raise SystemExit(main())
