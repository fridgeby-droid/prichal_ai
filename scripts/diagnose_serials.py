"""Read-only inspection of a local receipt. No serials or customer values in output."""
import argparse
import asyncio
import json
import re
from datetime import date
from app.config import get_settings
from app.db.database import init_db, close_db, pool
from app.services.sale_tree import nodes, numeric

PRODUCTS = tuple('Буква '+letter for letter in 'ПРИЧАЛ')


def product(value):
    name=' '.join(str(value or '').split()).casefold()
    return next((p for p in PRODUCTS if p.casefold()==name),None)


def shape(value, depth=0):
    if depth>7: return 'depth_limit'
    if isinstance(value,dict):
        return {k:shape(v,depth+1) for k,v in list(value.items())[:100]
                if re.fullmatch(r'[A-Za-zА-Яа-яЁё_][A-Za-zА-Яа-яЁё_0-9]{0,63}',k)}
    if isinstance(value,list):
        return dict(count=len(value),sample=[shape(v,depth+1) for v in value[:2]])
    if isinstance(value,str): return 'string' if value.strip() else 'empty'
    return type(value).__name__


def inspect(row):
    raw=row['raw_json']
    if isinstance(raw,str):raw=json.loads(raw)
    lines=[]
    for node in nodes(raw):
        item=node['item']
        name=product(item.get('Name'))
        if not name:continue
        lines.append(dict(product=name,path=node['path'],quantity=numeric(item.get('Quantity')),
            product_id=item.get('Nomenclature') if type(item.get('Nomenclature')) is int else None,
            product_uuid=str(item.get('NomenclatureUUID') or '') if re.fullmatch(
                r'[0-9a-fA-F-]{36}',str(item.get('NomenclatureUUID'))) else None,
            refused=node['refused'],is_return=node['is_return'] or row['is_return'],
            fields=shape({k:v for k,v in item.items() if k!='Positions'})))
    return dict(point_id=str(row['point_id']),store=row['store'],sale_id=str(row['sale_id']),
        business_date=str(row['business_date']),matched_sale_number=row['sale_match'],
        matched_payment_number=row['payment_match'],seller_present=row['seller_present'],
        customer_present=row['customer_present'],lines=lines,
        other_fields=shape({k:v for k,v in raw.items() if re.search('serial|series|серий|серия|marking',k,re.I)}))


async def run(day,store,number):
    await init_db(prepare_schema=False)
    try:
        async with pool().acquire() as conn:
            async with conn.transaction(readonly=True):
                rows=await conn.fetch('''WITH candidates AS (
                    SELECT s.point_id,s.sale_id,s.business_date,s.is_return,s.raw_json,t.name store,
                    s.seller_id IS NOT NULL seller_present,s.customer_id IS NOT NULL customer_present,
                    (s.sale_number=$1 OR COALESCE(s.raw_json->>'Number','')=$1) sale_match,
                    EXISTS(SELECT 1 FROM retail_sale_payments p WHERE p.point_id=s.point_id
                      AND p.sale_id=s.sale_id AND p.check_number=$1) payment_match
                    FROM retail_sales s JOIN retail_stores t USING(point_id)
                    WHERE NOT s.deleted AND s.point_id<>23109 AND
                    (lower(trim(t.name))=lower(trim($2::text)) OR s.point_id::text=$2)
                    AND (s.business_date=$3::date OR (s.sale_datetime AT TIME ZONE $4)::date=$3
                      OR (s.opened_at AT TIME ZONE $4)::date=$3 OR EXISTS (
                        SELECT 1 FROM retail_sale_payments p WHERE p.point_id=s.point_id
                        AND p.sale_id=s.sale_id AND p.check_number=$1 AND (p.carried_at AT TIME ZONE $4)::date=$3)))
                    SELECT * FROM candidates WHERE sale_match OR payment_match ORDER BY point_id,sale_id LIMIT 6''',
                    number,store,day,get_settings().business_tz)
                return dict(status='NOT_FOUND' if not rows else 'FOUND' if len(rows)==1 else 'AMBIGUOUS',
                    candidates=[inspect(r) for r in rows[:5]],truncated=len(rows)>5,
                    writes_performed=False,saby_requests=0)
    finally:await close_db()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--date',type=date.fromisoformat,default=date(2026,12,18))
    parser.add_argument('--store',default='Маршала рыбалко 99')
    parser.add_argument('--number',default='23500')
    args=parser.parse_args()
    try:print(json.dumps(asyncio.run(run(args.date,args.store,args.number)),ensure_ascii=False,indent=2,default=str))
    except Exception as exc:
        print(json.dumps(dict(status='FAILED',error_type=type(exc).__name__)))
        raise SystemExit(1)
