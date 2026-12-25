"""Sold and returned campaign items, aggregated before Telegram presentation."""
from collections import Counter, defaultdict
from datetime import timedelta
from app.db.database import pool
from app.services import period_reports
from scripts.diagnose_serials import PRODUCTS, product

LETTERS=[name[-1] for name in PRODUCTS]
SHIFTS={'DAY':'Дневная смена','NIGHT':'Ночная смена','UNKNOWN':'Смена не указана'}
SQL=r"""
SELECT s.business_date AS day,s.point_id,t.name AS store,
       coalesce(s.business_shift_type,'UNKNOWN') AS shift,s.seller_id,
       coalesce(nullif(btrim(s.seller_name),''),'Без имени') AS seller,
       i.name,i.unit_name,
       sum(CASE WHEN s.is_return OR i.is_return THEN 0 ELSE i.quantity END) AS sold,
       sum(CASE WHEN s.is_return OR i.is_return THEN abs(i.quantity) ELSE 0 END) AS returned,
       bool_or(i.quantity<>trunc(i.quantity) OR (i.quantity<0 AND NOT s.is_return AND NOT i.is_return)) AS invalid
FROM retail_sales s JOIN retail_sale_items i USING(point_id,sale_id)
JOIN retail_stores t ON t.point_id=s.point_id
WHERE s.business_date BETWEEN $1 AND $2 AND NOT s.deleted AND NOT i.refused
  AND s.point_id<>23109 AND ($3::bigint IS NULL OR s.point_id=$3)
  AND ($4::text='' OR s.business_shift_type=$4)
  AND ($5::bigint IS NULL OR s.seller_id=$5)
  AND i.name ~ '[Бб][Уу][Кк][Вв][Аа]'
GROUP BY 1,2,3,4,5,6,7,8 ORDER BY 1,2,3,4,5,6,7,8
"""


def aggregate(records,first,last,names,shift='',seller_id=''):
    detail=defaultdict(Counter)
    totals=Counter()
    for r in records:
        letter=product(r['name'])
        if not letter:continue
        if r['invalid'] or (r['unit_name'] or '').strip('. ').casefold() not in ('шт','штука','штук','штуки','pcs'):
            raise ValueError('Проверьте единицы и количество букв в товарных строках.')
        k=r['day'],r['point_id'],r['shift'],str(r['seller_id'] or ''),r['seller']
        if not first<=k[0]<=last or k[1] not in names or k[2] not in SHIFTS or shift and shift!=k[2] or seller_id and k[3]!=seller_id:
            raise ValueError('Область отчёта по буквам не совпала с запросом.')
        sold,ret=int(r['sold']),int(r['returned'])
        delta=Counter({letter[-1]:sold,'возврат '+letter[-1]:ret,'sold':sold,'returned':ret,'net':sold-ret})
        detail[k].update(delta)
        totals.update(delta)
    days=defaultdict(Counter)
    stores=defaultdict(Counter)
    sellers=defaultdict(Counter)
    for (day,pid,part,sid,name),v in detail.items():
        days[day,pid,part].update(v)
        stores[pid].update(v)
        sellers[pid,sid,name if not sid else ''].update(v)
    for groups in (days,stores,sellers):
        control=Counter()
        for v in groups.values():control.update(v)
        if control!=totals:raise ArithmeticError('Расхождение итогов по буквам')
    if totals['sold']!=sum(totals[l] for l in LETTERS) or totals['net']!=totals['sold']-totals['returned']:
        raise ArithmeticError('Расхождение итогов продаж и возвратов')
    return dict(first=first,last=last,names=names,shift=shift,seller_id=seller_id,detail=detail,
                totals=totals,days=days,stores=stores,sellers=sellers)


async def report(start,end,point='',shift='',seller_id=''):
    a,b=period_reports.period(start,end)
    pid=await period_reports.point_filter(point)
    if shift not in ('','DAY','NIGHT') or seller_id and (not seller_id.isdecimal() or not 0<int(seller_id)<2**63):
        raise ValueError('Уточните смену или ID продавца.')
    async with pool().acquire() as db,db.transaction(readonly=True,isolation='repeatable_read'):
        names={r['point_id']:r['name'] for r in await db.fetch(
            'SELECT point_id,name FROM retail_stores WHERE ($1::bigint IS NULL OR point_id=$1) AND point_id<>23109 ORDER BY name,point_id',pid)}
        records=await db.fetch(SQL,a,b,pid,shift,int(seller_id) if seller_id else None)
    if not records:raise ValueError('За выбранный период нет записей по буквам.')
    result=aggregate(records,a,b,names,shift,seller_id)
    if not result['detail']:raise ValueError('Нет строк по шести буквам акции.')
    return result


def title(doc):
    names=doc['names']
    scope=next(iter(names.values())) if len(names)==1 else 'Сеть без РЦ'
    filters=[SHIFTS[doc['shift']]] if doc['shift'] else []
    if doc['seller_id']:filters.append('ID '+doc['seller_id'])
    return ' · '.join(['Буквы ПРИЧАЛ',scope,f"{doc['first']:%d.%m.%Y} — {doc['last']:%d.%m.%Y}",*filters])


def calendar(doc):
    parts=[doc['shift']] if doc['shift'] else ['DAY','NIGHT']
    if any(k[2]=='UNKNOWN' for k in doc['days']):parts.append('UNKNOWN')
    rows=[]
    for pid,name in doc['names'].items():
        for n in range((doc['last']-doc['first']).days+1):
            d=doc['first']+timedelta(days=n)
            cells=[doc['days'].get((d,pid,p)) for p in parts]
            values=[v['sold'] if v is not None else None for v in cells]
            counts=[sum(v[key] for v in cells if v is not None) if any(cells) else None for key in ('sold','returned','net')]
            rows.append([name,d,*values,*counts])
    return parts,rows


def tables(doc):
    sheets=[]
    def add(name,headers,rows):
        sheets.append(dict(title=name,headers=headers,rows=rows))
    parts,rows=calendar(doc)
    names=doc['names']
    totals=['Продано','Возвращено','За вычетом возвратов']
    add('По дням',['Магазин','Дата',*[SHIFTS[p] for p in parts],*totals],rows)
    def values(v):return [*[v[l] for l in LETTERS],v['sold'],v['returned'],v['net']]
    detail=[]
    labels={}
    for (day,pid,part,sid,seller),v in sorted(doc['detail'].items()):
        labels[pid,sid]=seller
        detail.append([day,names[pid],str(pid),SHIFTS[part],seller,sid or '—',*values(v),*[v['возврат '+l] for l in LETTERS]])
    add('По сменам',['Дата','Магазин','ID точки','Смена','Учётка продавца','ID продавца',*LETTERS,*totals,
                     *['Возврат '+l for l in LETTERS]],detail)
    rank=sorted(doc['sellers'].items(),key=lambda x:-x[1]['sold'])
    add('Продавцы',['Магазин','Учётка продавца','ID продавца',*LETTERS,*totals],
        [[names[k],name or labels[k,sid],sid or '—',*values(v)] for (k,sid,name),v in rank])
    add('Магазины',['Магазин','ID точки',*LETTERS,*totals],
        [[names[k],str(k),*values(v)] for k,v in sorted(doc['stores'].items(),key=lambda x:-x[1]['sold'])])
    v=doc['totals']
    add('Итоги',['Буква',*totals],[[l,v[l],v['возврат '+l],v[l]-v['возврат '+l]] for l in LETTERS]+
        [['Всего',v['sold'],v['returned'],v['net']]])
    return dict(title=title(doc),tables=sheets)


def render(doc,by_seller=True,summary=False):
    v=doc['totals']
    lines=[f"🎁 **{title(doc)}**",f"Продано **{v['sold']}** · возвраты {v['returned']} · итог **{v['net']}**",
           ' · '.join(f"{l} {v[l]}" for l in LETTERS)]
    for p,label in SHIFTS.items():
        counts=[x['sold'] for k,x in doc['days'].items() if k[2]==p]
        if counts:lines.append(f"{label} · {sum(counts)}")
    if summary:
        if len(doc['names'])>1:
            lines+=['', 'По магазинам · продано / возвраты / итог']
            for pid,name in doc['names'].items():
                s=doc['stores'].get(pid)
                lines.append(f"{name} · "+(f"{s['sold']} / {s['returned']} / {s['net']}" if s else '—'))
        return '\n'.join(lines)
    if by_seller:
        lines+=['','П · Р · И · Ч · А · Л   /   продано · возвраты · итог']
        previous=None
        for (day,pid,part,sid,name),v in sorted(doc['detail'].items(),key=lambda kv:(kv[0][1],*kv[0])):
            if previous!=(day,pid,part):
                lines.append(f"\n**{doc['names'][pid]} · {day:%d.%m} · {SHIFTS[part]}**")
                previous=day,pid,part
            lines.append(f"{name} (ID {sid or '—'})\n"+' · '.join(str(v[l]) for l in LETTERS)+
                         f" / {v['sold']} · {v['returned']} · {v['net']}")
    else:
        parts,rows=calendar(doc)
        lines+=['','Дата · '+' · '.join(SHIFTS[p] for p in parts)+' · Продано · Возвраты · Итог','— нет строк']
        for name,d,*values in rows:
            if d==doc['first']:lines.append(f"\n**{name}**")
            lines.append(f"{d:%d.%m} · "+' · '.join('—' if v is None else str(v) for v in values))
    return '\n'.join(lines)

