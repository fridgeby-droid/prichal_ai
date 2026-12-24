"""Payment composition. A payment contributes its face value once, including splits."""
from collections import Counter, defaultdict
from decimal import Decimal as D
from app.db.database import pool

SQL="""SELECT p.point_id,t.name store,p.sale_id,p.business_date,p.business_shift_type shift,
 p.seller_id,p.seller_name,s.customer_id,p.is_return,p.source,p.amount,p.cash_sum,p.bank_sum,
 p.certificate_sum,p.salary_sum
 FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
 JOIN retail_stores t ON t.point_id=p.point_id
 WHERE NOT s.deleted AND p.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR p.point_id=$3) AND ($4::bigint IS NULL OR p.seller_id=$4)
 AND ($5::text='' OR p.business_shift_type=$5)
 ORDER BY p.point_id,p.sale_id,p.is_return"""
METHODS=('cash','bank','certificate','salary')
DIMENSIONS={'total':(), 'store':('point_id','store'),'shift':('shift',),'day':('business_date',),
 'seller':('point_id','seller_id'),'store_shift':('point_id','store','shift'),
 'day_store':('business_date','point_id','store'),'day_store_shift':('business_date','point_id','store','shift')}


def parts(row):
    amount=abs(row['amount'])
    values={k:abs(row[k+'_sum']) for k in METHODS}
    if row['source']=='sale_total_fallback' or sum(values.values())!=amount:
        return Counter(total=amount,unknown=amount,unresolved_rows=1,rows=1)
    return Counter(values,total=amount,rows=1)


def finish(c):
    result={k:c[k] for k in (*METHODS,'unknown','total','rows','unresolved_rows','mixed','purchases',
                            'cash_only','bank_only','other_only','unresolved_purchases')}
    for k in METHODS+('unknown',):
        result[k+'_pct']=round(100*c[k]/c['total'],2) if c['total'] else None
    for kind in ('cash_only','bank_only','mixed','other_only'):
        result[kind+'_average']=round(c[kind+'_value']/c[kind],2) if c[kind] else None
    return result


class Breakdown:
    def __init__(self,by):
        if by not in DIMENSIONS:raise ValueError('Проверьте группировку оплат')
        self.keys=DIMENSIONS[by]
        self.data=defaultdict(lambda:[Counter(),Counter()])
        self.last=None
        self.pending=defaultdict(Counter)
        self.names={}

    def flush(self):
        for (key,refund),sale in self.pending.items():
            bucket=self.data[key][refund]
            bucket.update(sale)
            bucket['purchases']+=1
            if sale['unresolved_rows']:kind='unresolved_purchases'
            elif sum(sale[m]>0 for m in METHODS)>1:kind='mixed'
            elif sale['cash']:kind='cash_only'
            elif sale['bank']:kind='bank_only'
            else:kind='other_only'
            bucket[kind]+=1
            bucket[kind+'_value']+=sale['total']
        self.pending.clear()

    def feed(self,r):
        marker=(r['point_id'],r['sale_id'])
        if marker!=self.last:self.flush()
        self.last=marker
        key=tuple(r[k] for k in self.keys)
        if 'seller_id' in self.keys:self.names[key]=r['seller_name']
        counts=parts(r)
        for group in ((),key) if key else ((),):
            self.pending[group,int(r['is_return'])].update(counts)

    def report(self,offset=0):
        self.flush()
        def row(key):
            sales,returns=self.data[key]
            item={k:str(v) if v is not None else None for k,v in zip(self.keys,key)}
            if key in self.names:item['seller_name']=self.names[key]
            return dict(**item,sales=finish(sales),returns=finish(returns),
                        net={k:sales[k]-returns[k] for k in (*METHODS,'unknown','total')})
        keys=sorted((k for k in self.data if k),key=str)
        return dict(total=row(()) if self.data else None,groups=[row(k) for k in keys[offset:offset+25]],
                    next_offset=offset+25 if offset+25<len(keys) else None,
                    note='Доли от суммы платежей до возвратов. mixed — покупки с несколькими способами. '
                         'Несовпадение частей с суммой или резервная запись целиком идут в unknown. '
                         'Покупка может присутствовать в разных группах. Нет данных о разделении банка на карту и СБП.')


async def read(a,b,pid,by='total',seller=None,shift='',offset=0):
    result=Breakdown(by)
    async with pool().acquire() as conn, conn.transaction(readonly=True):
        async for row in conn.cursor(SQL,a,b,pid,seller,shift,prefetch=1000):
            result.feed(row)
    return result.report(offset)


async def digest(day,pid):
    from app.services.morning import rub,number
    row=(await read(day,day,pid))['total']
    if not row:return '💳 Оплаты · нет записей'
    a=row['sales']
    lines=['💳 Оплаты до возвратов']
    for k,label in zip((*METHODS,'unknown'),('Наличные','Безналичные','Сертификаты','Зарплата','Не распределено')):
        if a[k] or k in ('cash','bank'):
            lines.append(f"{label} · {rub(a[k])}"+(f" · {number(a[k+'_pct'])}%" if a['total'] else ''))
    lines.append(f"Смешанных покупок · {a['mixed']} · после возвратов {rub(row['net']['total'])}")
    return '\n'.join(lines)
