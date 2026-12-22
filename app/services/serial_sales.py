import os
from collections import Counter
from app.db.database import pool
from app.services.period_reports import period, point_filter
from app.services.sale_tree import nodes, numeric
from scripts.diagnose_serials import product


def extract(item,path):
    if not path:return None
    values=[item]
    for key in path.split('.'):
        following=[]
        for obj in values:
            if not isinstance(obj,dict) or key not in obj:return None
            value=obj[key]
            following.extend(value if isinstance(value,list) else [value])
        values=following
    if any(type(v) not in (str,int) or not str(v).strip() or len(str(v))>256 for v in values):
        return None
    return [str(v).strip() for v in values]


def movements(row,path='SerialNumbers'):
    for node in nodes(row['raw_json']):
        item=node['item']
        name=product(item.get('Name'))
        if not name or node['refused']:continue
        qty=numeric(item.get('Quantity'))
        returned=bool(row['is_return'] or node['is_return'])
        if returned and qty is not None:qty=abs(qty)
        serials=extract(item,path)
        conflict=False
        if path=='SerialNumbers':
            single=extract(item,'SerialNumber')
            if not serials and item.get(path) in (None,[]) and single and len(single)==1 and qty==1:
                serials=single
            elif serials and single and qty==1 and serials!=single:
                conflict=True
        returned_numbers=extract(item,'ReturnedSerialNumbers')
        status='UNVERIFIED' if not path else 'MISSING' if not serials else (
            'CONFLICT' if conflict else 'DUPLICATE' if len(set(serials))!=len(serials) else
            'COUNT_MISMATCH' if qty!=len(serials) else 'OK')
        yield dict(product=name,quantity=qty,unit=item.get('UnitName'),serials=serials,
            returned_serials_observed=returned_numbers,product_id=str(item.get('Nomenclature') or '') or None,
            product_uuid=item.get('NomenclatureUUID'),
            status=status,is_return=returned,store=row['store'],point_id=str(row['point_id']),
            sale_id=str(row['sale_id']),sale_number=row['sale_number'],business_date=str(row['business_date']),
            seller=row['seller_name'] or None,customer=row['customer_name'] or None,
            seller_id=str(row['seller_id']) if row['seller_id'] is not None else None,
            customer_id=str(row['customer_id']) if row['customer_id'] is not None else None)


async def report(start,end,point_id='',name='',serial='',offset=0,sale_number=''):
    first,last=period(start,end)
    point=await point_filter(point_id)
    selected=product(name) if name else None
    if name and not selected:raise ValueError('Допустимы только Буква П, Р, И, Ч, А, Л.')
    if offset<0:raise ValueError('Некорректная страница.')
    path=os.getenv('SERIAL_ITEM_PATH','SerialNumbers').strip()
    if serial and not path:raise ValueError('Поле серийного номера ещё не подтверждено.')
    sql="""SELECT s.point_id,s.sale_id,s.sale_number,s.business_date,s.raw_json,
        s.seller_id,s.seller_name,s.customer_id,s.customer_name,s.is_return,t.name store
        FROM retail_sales s LEFT JOIN retail_stores t USING(point_id)
        WHERE NOT s.deleted AND s.point_id<>23109 AND s.business_date BETWEEN $1 AND $2
        AND ($3::bigint IS NULL OR s.point_id=$3)
        AND ($4::text='' OR s.sale_number=$4 OR s.raw_json->>'Number'=$4)
        AND (s.raw_json::text LIKE '%Буква%' OR lower(s.raw_json::text) LIKE '%буква%')
        ORDER BY s.business_date,s.point_id,s.sale_id"""
    groups={};page=[];count=0;issues=Counter();seen=Counter()
    async with pool().acquire() as conn:
        async with conn.transaction(readonly=True):
            async for row in conn.cursor(sql,first,last,point,sale_number,prefetch=50):
                for line in movements(row,path):
                    if selected and line['product']!=selected:continue
                    if serial and serial not in (line['serials'] or []) and serial not in (line['returned_serials_observed'] or []):continue
                    if offset<=count<offset+25:page.append(line)
                    count+=1
                    issues[line['status']]+=1
                    if not line['is_return']:
                        seen.update((line['product'],s) for s in set(line['serials'] or []))
                    key=(line['product'],line['unit'])
                    group=groups.setdefault(key,dict(product=key[0],unit=key[1],sold=0,returned=0,unknown_quantity_lines=0))
                    if serial:continue
                    if line['quantity'] is None or line['quantity']<0:group['unknown_quantity_lines']+=1
                    else:group['returned' if line['is_return'] else 'sold']+=line['quantity']
    return dict(point_id=point_id or None,date_from=start,date_to=end,sale_number=sale_number,rows=page,matching_lines=count,
        totals=[] if serial else list(groups.values()),line_statuses=dict(issues),
        repeated_sale_serials=sum(v>1 for v in seen.values()) if path else None,
        next_offset=offset+25 if count>offset+25 else None,serial_field_configured=bool(path),
        source_complete=False,note='Продажи и возвраты отдельно. Повтор номера у одного товара требует проверки возвратов. '
        'При поиске номера показаны целые строки. Продавец — учётка Saby, покупатель — указанный клиент. '
        'CONFLICT — поля номера расходятся, требуется проверка. returned_serials_observed — отметки из исходной строки, '
        'не дополнительные возвратные продажи. UNVERIFIED — поле не настроено, MISSING — нет читаемого номера. '
        'Отсутствие строк не доказывает отсутствие продаж.')
