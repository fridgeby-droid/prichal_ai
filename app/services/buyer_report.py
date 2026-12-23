"""Customer-scoped purchases. Sale totals, line totals and bonus observations stay separate."""
from app.services.bonus_identity import BONUS_CURRENT
import os
import re
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.db.database import pool
from app.services.detail_reports import number
from app.services.period_reports import point_filter
from app.services.purchase_loyalty import classify
from app.services.serial_sales import movements


def words(text):
    return re.findall(r'[а-яa-z0-9]+',text.casefold().replace('ё','е'))


def variants(word):
    # Generate inflections from stored nominative names, never merge IDs.
    forms={word}
    for suffix,endings in [('ова',['овой','ову']),('ина',['иной','ину']),('ева',['евой','еву']),
                           ('а',['ы','и','е','у','ой']),('я',['и','е','ю','ей']),
                           ('ь',['я','ю','ем','е','и']),('й',['я','ю','ем','е'])]:
        if word.endswith(suffix):
            forms.update(word[:-len(suffix)]+e for e in endings)
    if word.endswith(('ов','ев','ин')):forms.update(word+e for e in ('а','у','ым','е'))
    return forms


def resolve(rows,query):
    tokens=words(query)
    if not tokens or len(tokens)>5 or any(len(t)<2 or not t.isalpha() for t in tokens):
        raise ValueError('Укажите фамилию и имя покупателя.')
    found={}
    for row in rows:
        name=row['customer_name']
        parts=words(name)
        if any(not w.isalpha() for w in parts):continue
        remaining=[variants(w) for w in parts]
        for token in tokens:
            match=next((f for f in remaining if token in f),None)
            if match is None:break
            remaining.remove(match)
        else:
            cid=str(row['customer_id'])
            found[cid]=dict(customer_id=cid,name=' '.join(re.findall(r'[а-яА-ЯёЁA-Za-z-]+',name))[:120])
    return list(found.values())


def matches(name,query):
    if not query:return True
    tokens=set(words(name))
    for token in words(query):
        if token in tokens:continue
        if token.endswith('ого') and any(token[:-3]+end in tokens for end in ('ый','ий','ой')):continue
        if token.endswith('я') and token[:-1]+'ь' in tokens:continue
        return False
    return True


def bucket():
    return dict(purchases=0,amount=Decimal(0),returns=Decimal(0),visit_dates=set())


def visit(b,s):
    if s['is_return']:
        b['returns']+=abs(s['total_price'])
    else:
        b['purchases']+=1
        b['amount']+=s['total_price']
        b['visit_dates'].add(s['business_date'])


def metrics(b):
    dates=sorted(b.pop('visit_dates'))
    return dict(**b,visit_days=len(dates),first=dates[0] if dates else None,last=dates[-1] if dates else None,
                average=b['amount']/b['purchases'] if b['purchases'] else None,
                mean_interval_days=Decimal((dates[-1]-dates[0]).days)/(len(dates)-1) if len(dates)>1 else None)


def accumulate(groups,i,key,returned):
    identity=i['product_uuid'] or str(i['product_id'] or '') or 'name:'+i['name']
    g=groups.setdefault((identity,i['unit_name']),dict(name=i['name'],unit=i['unit_name'],identity=identity,
        quantity=Decimal(0),amount=Decimal(0),returned_quantity=Decimal(0),returned_amount=Decimal(0),checks=set()))
    if returned:
        g['returned_quantity']+=abs(i['quantity'])
        g['returned_amount']+=abs(i['total_price'])
    else:
        g['quantity']+=i['quantity']
        g['amount']+=i['total_price']
        g['checks'].add(key)


def ranked(groups,sort):
    for g in groups.values():g['purchases']=len(g.pop('checks'))
    return sorted(groups.values(),key=lambda x:((x['unit'] or '') if sort=='quantity' else '',-x[sort],x['identity'],x['unit'] or ''))


def build(sales,items,view,query,sort,offset,export_all=False):
    total=bucket();days={};stores={};goods={};local={};lines=[];letters=[]
    weeks=[bucket() for _ in range(7)]
    bonus=dict(current=0,unconfirmed=0,bonus_to_accrue=None,spent=None,accrual_purchases=0,debit_purchases=0)
    lookup={};with_lines=set()
    for s in sales:
        day=s['business_date'];pid=s['point_id'];key=(pid,s['sale_id'])
        lookup[key]=s
        for b in (total,days.setdefault(day,bucket()),weeks[day.weekday()],
                  stores.setdefault(pid,dict(**bucket(),store=s['store'],point_id=str(pid)))):
            visit(b,s)
        if not s['is_return']:
            _,inc,dec=classify(s)
            bonus['current' if s['fresh'] and s['status']=='OK' and s['response'] is not None else 'unconfirmed']+=1
            for amount,k,n in ((inc,'bonus_to_accrue','accrual_purchases'),(dec,'spent','debit_purchases')):
                if amount is not None:
                    bonus[k]=(bonus[k] or Decimal(0))+amount
                    bonus[n]+=int(amount>0)
        if view=='letters':
            letters.extend(movements(s,os.getenv('SERIAL_ITEM_PATH','SerialNumbers').strip()))
    for i in items:
        key=(i['point_id'],i['sale_id']);s=lookup[key]
        with_lines.add(key)
        if not matches(i['name'],query):continue
        returned=s['is_return'] or i['is_return']
        accumulate(goods,i,key,returned)
        accumulate(local.setdefault(key[0],{}),i,key,returned)
        if view=='history':
            lines.append(dict(day=s['business_date'],store=s['store'],point_id=str(key[0]),sale_id=str(key[1]),
                number=s['sale_number'],name=i['name'],quantity=i['quantity'],unit=i['unit_name'],
                item_amount=i['total_price'],is_return=returned))
    if view=='history' and not query:
        for key,s in lookup.items():
            if key not in with_lines:
                lines.append(dict(day=s['business_date'],store=s['store'],point_id=str(key[0]),sale_id=str(key[1]),
                    number=s['sale_number'],name=None,quantity=None,unit=None,item_amount=None,is_return=s['is_return']))
        lines.sort(key=lambda r:r['day'])
    products=ranked(goods,sort)
    locations=[]
    for pid,b in stores.items():
        top=ranked(local.get(pid,{}),sort)
        if sort=='quantity':
            units=sorted({g['unit'] or '' for g in top})
            leaders=[g for unit in units for g in [x for x in top if (x['unit'] or '')==unit][:5]]
        else:leaders=top[:5]
        locations.append(dict(**metrics(b),top_products=leaders,product_groups=len(top)))
    locations.sort(key=lambda x:(-x['visit_days'],x['point_id']))
    day_rows=[dict(day=d,**metrics(b)) for d,b in sorted(days.items())]
    checks=[dict(day=s['business_date'],store=s['store'],point_id=str(s['point_id']),sale_id=str(s['sale_id']),
                 number=s['sale_number'],amount=s['total_price'],is_return=s['is_return']) for s in sales]
    biggest=sorted((c for c in checks if not c['is_return']),key=lambda c:-c['amount'])
    rows={'overview':products,'products':products,'stores':locations,'days':day_rows,'history':lines,
          'letters':letters,'checks':checks,'largest':biggest,'bonuses':[]}[view]
    result=dict(summary=metrics(total),bonuses=bonus,view=view,product_filter=query,sort=sort,
        rows=rows if export_all else rows[offset:offset+25],total_rows=len(rows),
        missing_item_sales=len(lookup)-len(with_lines) if view in ('products','history','overview','stores') else None,
        next_offset=offset+25 if not export_all and len(rows)>offset+25 else None,
        status='OK' if sales else 'NO_LOCAL_RECORDS',source_complete=False,
        note='Дни посещений — разные бизнес-даты покупок. Суммы чеков TotalPrice отдельно от товарных строк. '
        'Фильтр товара применяется только к товарным строкам и топам. Общие итоги и бонусы по всем покупкам выборки. '
        'Баллы к начислению и списания только по актуальным ответам. Нет значения — неизвестно. '
        'Возвраты отдельно. Отсутствие покупок в базе не подтверждает отсутствие продаж.')
    if view in ('overview','days'):
        result['weekdays']=[dict(weekday=w,**metrics(b)) for w,b in zip('Пн Вт Ср Чт Пт Сб Вс'.split(),weeks)]
    if view=='overview':
        result.update(stores=locations[:15],store_count=len(locations),largest=biggest[:5])
    if view=='history':
        result['day_totals']=[d for d in day_rows if d['day'] in {r['day'] for r in result['rows']}]
    if view=='letters':
        result['serial_summary']=serial_summary(letters)
    return result


def serial_summary(lines):
    sold={};returned=set();issues=0
    for line in lines:
        name=line['product']
        returned.update((name,s) for s in line['returned_serials_observed'] or [])
        if line['status']!='OK':
            issues+=1
            continue
        for sn in line['serials']:
            key=(name,sn)
            if line['is_return']:returned.add(key)
            else:sold[key]=sold.get(key,0)+1
    for line in lines:
        line['without_observed_return']=[sn for sn in line['serials'] or []
            if not line['is_return'] and line['status']=='OK' and (line['product'],sn) not in returned
            and sold.get((line['product'],sn))==1]
    return dict(unverified_lines=issues,repeated_numbers=sum(n>1 for n in sold.values()),
                note='Только события выборки. Повторы и возвраты требуют проверки. Владение не подтверждено.')


async def identify(conn,buyer):
    if buyer.startswith('id:'):
        cid=number(buyer[3:])
        if not cid:raise ValueError('Укажите ID клиента.')
    else:
        names=await conn.fetch("""SELECT DISTINCT customer_id,customer_name FROM retail_sales
            WHERE NOT deleted AND customer_id IS NOT NULL AND customer_name<>'' AND point_id<>23109
            ORDER BY customer_id,customer_name""")
        candidates=resolve(names,buyer)
        if len(candidates)!=1 or len(words(buyer))<2:
            return dict(status='CLARIFY' if candidates else 'NOT_FOUND',
                        candidates=candidates[:20],total_candidates=len(candidates))
        cid=int(candidates[0]['customer_id'])
    return cid


async def report(buyer,start='',end='',point_id='',view='overview',query='',sort='amount',offset=0,export_all=False):
    if view not in ('overview','products','stores','days','history','letters','checks','largest','bonuses'):
        raise ValueError('Неизвестный раздел отчёта.')
    if sort not in ('amount','quantity','purchases') or offset<0:raise ValueError('Проверьте сортировку и страницу.')
    if query and (not words(query) or view not in ('products','history','stores')):
        raise ValueError('Фильтр товара доступен в products, history, stores.')
    today=datetime.now(ZoneInfo(get_settings().business_tz)).date()
    first=date.fromisoformat(start) if start else date.min
    last=date.fromisoformat(end) if end else today
    if first>last or last>today:raise ValueError('Проверьте даты периода.')
    point=await point_filter(point_id)
    scope=dict(point_id=str(point) if point else None,date_from=start or None,date_to=str(last))
    where=""" WHERE NOT s.deleted AND s.point_id<>23109 AND s.customer_id=$1
        AND s.business_date BETWEEN $2 AND $3 AND ($4::bigint IS NULL OR s.point_id=$4)"""
    async with pool().acquire() as conn:
        async with conn.transaction(isolation='repeatable_read',readonly=True):
            cid=await identify(conn,buyer)
            if isinstance(cid,dict):
                return dict(**scope,**cid)
            args=(cid,first,last,point)
            raw=',s.raw_json' if view=='letters' else ''
            sales=await conn.fetch(f"""SELECT s.point_id,s.sale_id,s.sale_number,s.business_date,s.sale_datetime,s.total_price,
               s.is_return,s.seller_name,s.seller_id,s.customer_id,s.customer_name,t.name store,
               b.status,b.response,({BONUS_CURRENT}) fresh"""+raw+"""
               FROM retail_sales s LEFT JOIN retail_stores t USING(point_id)
               LEFT JOIN bonus_observations b USING(point_id,sale_id)"""+where+
               ' ORDER BY s.business_date,s.sale_datetime,s.point_id,s.sale_id',*args)
            items=[]
            if view in ('overview','history','stores','products'):
                items=await conn.fetch("""SELECT i.point_id,i.sale_id,i.product_uuid,i.product_id,i.name,
                    i.quantity,i.unit_name,i.total_price,i.is_return FROM retail_sales s
                    JOIN retail_sale_items i USING(point_id,sale_id)"""+where+
                    ' AND NOT i.refused ORDER BY s.business_date,s.sale_datetime,s.point_id,s.sale_id,i.item_key',*args)
    data=build(sales,items,view,query,sort,offset,export_all)
    if view=='overview':
        from app.services.loyalty_insights import profile
        data['activity']=profile(sales,last,get_settings().business_tz)
    return dict(**scope,customer_id=str(cid),**data)
