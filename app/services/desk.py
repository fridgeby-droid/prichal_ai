"""Private operational reports from the local retail ledger."""
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal as D
from calendar import monthrange

from app.db.database import pool
from app.services import period_reports as periods, detail_reports as detail, catalog_categories as catalog
from app.services import personal_followups as follow, campaign
from app.services.bonus_identity import BONUS_CURRENT
from app.services.morning import base, rub, change, number
from app.services.purchase_loyalty import classify
from app.services.store_calendar import opening_quality

DAY=timedelta(days=1)
VIEWS={'home':'Главная','stores':'Магазины','sellers':'Продавцы','clients':'Клиенты',
       'campaign':'Акция ПРИЧАЛ','drivers':'Изменения выручки','quality':'Состояние данных'}
SALES=f"""SELECT s.point_id,s.sale_id,s.business_date,s.seller_id,s.customer_id,s.total_price,
 b.status,b.response,{BONUS_CURRENT} fresh,s.sale_datetime
 FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
 WHERE NOT s.deleted AND NOT s.is_return AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3) ORDER BY s.sale_datetime,s.point_id,s.sale_id"""
PLAN="""SELECT point_id,shift_type,weekday,plan_amount,valid_from,valid_to FROM retail_shift_plans
 WHERE active AND valid_from<=$2 AND (valid_to IS NULL OR valid_to>=$1)
 AND ($3::bigint IS NULL OR point_id=$3) ORDER BY weekday NULLS LAST,valid_from DESC,id DESC"""
ITEMS=periods.PRODUCTS_SQL.replace('NOT i.refused','NOT i.refused AND NOT s.is_return')


def lines(title, values):
    return title+'\n'+('\n'.join(values) or 'Нет данных')


def stats(rows):
    v=base(rows)
    if not v:return 'Нет записей'
    return f"{rub(v['revenue'])} · {number(v['checks'])} чек. · средний чек {rub(v['average'])} · возвраты {rub(v['returns'])}"


def delta(rows, old, key='revenue'):
    a,b=base(rows),base(old)
    return change(a[key],b[key]) if a and b else '—'


def plan_total(rows, plans):
    if not rows:return None
    amounts=[]
    for r in rows:
        day=r['business_date']
        value=next((x['plan_amount'] for x in plans if x['point_id']==r['point_id']
                    and x['shift_type']==r['shift_type'] and x['weekday'] in (None,day.weekday())
                    and x['valid_from']<=day and (not x['valid_to'] or x['valid_to']>=day)),None)
        if value is None:return None
        amounts.append(value)
    return sum(amounts) or None


def factors(q0,q1,v0,v1):
    if not q0 or not q1:return None
    effect=(q1-q0)*(D(v0)/q0+D(v1)/q1)/2
    return effect,v1-v0-effect


def item_report(old, new, mapping):
    groups=[catalog.aggregate(rows,mapping,'top') for rows in (old,new)]
    before,after=({(r['product_key'],r['unit']):r for r in rows} for rows in (old,new))
    matched=[]
    for k in before.keys() & after.keys():
        a,b=before[k],after[k]
        f=factors(a['quantity'],b['quantity'],a['revenue'],b['revenue'])
        if f:matched.append((b['revenue']-a['revenue'],b['name'],*f))
    cats,items=[],[]
    for pair,target in [(groups,cats),((before,after),items)]:
        a,b=pair
        for k in a.keys()|b.keys():
            d=b.get(k,{}).get('revenue',0)-a.get(k,{}).get('revenue',0)
            target.append((d,(b.get(k) or a[k])['name'],'' if k in a and k in b else ' · один период'))
    def ranks(vals,sign):
        return [f"{n} · {rub(d)}{note}" for d,n,note in sorted(vals,key=lambda x:sign*x[0],reverse=True) if d*sign>0][:4]
    out=[lines('Топ категорий по сумме', [f"{r['name']} · {rub(r['revenue'])}" for r in
            sorted(groups[1].values(),key=lambda x:x['revenue'],reverse=True)[:4]])]
    if old and new:
        for title,values in [('Категории',cats),('Товары',items)]:
            out.extend([lines(title+' · рост',ranks(values,1)),lines(title+' · снижение',ranks(values,-1))])
        if matched:
            out.append(lines('Сопоставимые товары · изменение суммы строк',[
                'Количество · '+rub(sum(m[2] for m in matched)),
                'Средняя цена · '+rub(sum(m[3] for m in matched))]+[
                f'{name} · количество {rub(q)} / цена {rub(price)}'
                for _,name,q,price in sorted(matched,key=lambda m:abs(m[0]),reverse=True)[:5]]))
    return out


def cards(rows):
    if not rows:return 'нет покупок'
    n=sum(r['group']=='with_card' for r in rows)
    u=sum(r['group']=='unknown' for r in rows)
    return f'{n}/{len(rows)} · {100*n/len(rows):.1f}%'+(f' · неизвестно {u}' if u else '')


def customers(rows, first, names, point, first_seen, offset=0):
    groups=defaultdict(list)
    for r in rows:
        if r['customer_id'] is not None:groups[r['customer_id']].append(r)
    def main(rs):
        freq=Counter(r['point_id'] for r in rs).most_common(2)
        return freq[0][0] if freq and (len(freq)==1 or freq[0][1]>freq[1][1]) else None
    active=[];slow=[];lost=[];moved=[];regular=[0,0];repeats=[0,0];cohort=[0,0]
    observed=[0,0]
    for cid,history in groups.items():
        prior=[r for r in history if r['business_date']<first]
        current=[r for r in history if r['business_date']>=first]
        x,y=main(prior),main(current)
        if x and y and x!=y and point in (None,x,y):
            moved.append(f"ID {cid} · {names.get(x,x)} → {names.get(y,y)}")
        a,b=([r for r in rs if point is None or r['point_id']==point] for rs in (prior,current))
        days,visits=(len({r['business_date'] for r in rs}) for rs in (a,b))
        v,w=(sum(r['total_price'] for r in rs) for rs in (a,b))
        if b:active.append((w,visits,cid))
        if days>=3:
            regular[0]+=v;regular[1]+=w
            if visits<days:
                (slow if b else lost).append((v,f'ID {cid} · {days} → {visits} дн. · {rub(v)} → '+(rub(w) if b else 'нет покупок')))
        if a and all(r['group']=='with_card' and (r['inc'] is not None or (r['spent'] or 0)>0) for r in a):
            i=int(any((r['inc'] or 0)>0 for r in a))
            cohort[i]+=1;repeats[i]+=int(bool(b))
            observed[i]+=w
    current=[r for r in rows if r['business_date']>=first and (not point or r['point_id']==point)]
    def total(k):
        vals=[r[k] for r in current if r[k] is not None]
        return number(sum(vals)) if vals else '—'
    new=Counter(r['seller_id'] for r in current if first_seen.get(r['customer_id'])==(r['point_id'],r['sale_id']))
    def ranking(key):
        return [f'ID {c} · {rub(w)} · {v} дн.' for w,v,c in sorted(active,key=key,reverse=True)[offset:offset+10]]
    out=[f'Клиентов с ID · {len(active)}\nВпервые в сети · {sum(new.values())}\nПокупки с картой · {cards(current)}',
         f"Баллы · к начислению {total('inc')} / списано {total('spent')}",
         lines('Средний чек покупки', [title+' · '+rub(sum(v)/len(v) if v else None)
              for key,title in [('with_card','С картой'),('without_card','Без карты')]
              for v in [[r['total_price'] for r in current if r['group']==key]]]),
         lines('Повторная покупка после базового периода',[
             f"{label} · {repeats[i]} из {cohort[i]} ({100*repeats[i]/cohort[i]:.1f}%) · {rub(observed[i])}"
             for i,label in [(1,'К начислению'),(0,'Только списания или нулевые начисления')] if cohort[i]]),
         lines('По сумме покупок',ranking(lambda t:t)),lines('По дням посещений',ranking(lambda t:t[1]))]
    if regular[0]:out.append(f'Постоянные · от 3 дней в базе\n{rub(regular[0])} → {rub(regular[1])} · Δ {rub(regular[1]-regular[0])}')
    for label,seq in [('Стали ходить реже',slow),('Нет новых визитов',lost)]:
        out.append(lines(f'{label} · {len(seq)}',[r[1] for r in sorted(seq,reverse=True)[offset:offset+10]]))
    out.append(lines('Смена основной точки · по числу покупок',moved[offset:offset+10]))
    return out,new,max(map(len,(active,slow,lost,moved)))


async def seller_card(conn, first,last,point,sid, payments, sales):
    args=(first,last,point,sid,None)
    a=[r for r in payments if r['seller_id']==sid and r['business_date']>=first]
    b=[r for r in payments if r['seller_id']==sid and r['business_date']<first]
    if not a:return ['Нет записей по учётке']
    def slot(r):return r['point_id'],r['shift_type'],r['business_date'].weekday()
    slots={slot(r) for r in a}
    peers=[r for r in payments if r['business_date']>=first and r['seller_id'] not in (sid,None) and slot(r) in slots]
    out=[f"{a[0]['seller_name']} · ID {sid}\n"+stats(a),
         f"Выручка {delta(a,b)} · Чеки {delta(a,b,'checks')} · Средний чек {delta(a,b,'average')}",
         "Коллеги · тот же магазин, смена и день недели\nСредний чек · "+rub(base(peers)['average'] if peers else None)]
    basket=await conn.fetchval('SELECT avg(lines) FROM ('+detail.BASKETS+') b',*args)
    own=[r for r in sales if r['seller_id']==sid]
    out.append('Наполняемость чека · '+follow.fmt(basket)+'\nС картой · '+cards(own))
    counts=Counter()
    for r in await conn.fetch(detail.ITEMS,*args,'пакет'):
        counts[r['name'],r['unit']]+=r['quantity']
    async for r in conn.cursor(detail.MODIFIER_SALES,*args,prefetch=50):
        for mod in detail.modifiers([r],'тара'):
            counts[mod['name'],mod['unit']]+=mod['quantity']
    out.append(lines('Дополнительные продажи',[f'{k} · {number(v)} {unit or ""}' for (k,unit),v in counts.most_common(10) if v]))
    return out


async def read_sales(conn,start,last,point):
    rows=[]
    async for row in conn.cursor(SALES,start,last,point,prefetch=500):
        group,inc,spent=classify(row)
        rows.append(dict(point_id=row['point_id'],sale_id=row['sale_id'],customer_id=row['customer_id'],
            seller_id=row['seller_id'],business_date=row['business_date'],total_price=row['total_price'],
            group=group,inc=inc,spent=spent))
    return rows


async def info_status(conn,first,last,point):
    q=await conn.fetchrow("""SELECT status,started_at,finished_at FROM sync_runs ORDER BY id DESC LIMIT 1""")
    b=await conn.fetchrow(f"""SELECT count(*) eligible,
        count(*) FILTER(WHERE b.status='OK' AND {BONUS_CURRENT}) confirmed,
        count(*) FILTER(WHERE b.status='OK' AND NOT {BONUS_CURRENT}) changed,
        count(*) FILTER(WHERE b.status='ERROR') errors,
        count(*) FILTER(WHERE b.status='UNSUPPORTED') unsupported,
        count(*) FILTER(WHERE b.status IS NULL) missing
        FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
        WHERE s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)
        AND s.customer_id IS NOT NULL AND NOT s.deleted AND NOT s.is_return""",first,last,point)
    return [('Синхронизация сети · '+q['status']+' · '+str(q['finished_at'] or q['started_at'])[:16]+' UTC') if q else 'Нет запусков',
            f"Бонусы · актуально {b['confirmed']} из {b['eligible']}\nИзменились чеки · {b['changed']}\nОшибки · {b['errors']}\nНе поддерживаются · {b['unsupported']}\nОжидают загрузки · {b['missing']}"]


async def report(view,start,end,point_id='',seller_id='',offset=0):
    if view not in VIEWS or offset<0:raise ValueError('Неизвестный отчёт или страница')
    first,last=periods.period(start,end)
    point=await periods.point_filter(point_id)
    sid=int(seller_id) if seller_id else None
    if seller_id and (view!='sellers' or not 0<sid<2**63):raise ValueError('Проверьте ID учётки')
    from app.services.analysis_calendar import baseline
    prior,prior_end=baseline(first,last,follow.closed(follow.now()))
    names={int(r['point_id']):r['name'] for r in (await periods.stores())['stores']}
    title=f"{VIEWS[view]} · {names.get(point,'Сеть без РЦ')}\n{first:%d.%m.%Y} — {last:%d.%m.%Y}"
    more=False
    def result(parts):
        return dict(view=view,point_id=point_id or None,date_from=start,date_to=end,
                    base_from=str(prior),base_to=str(prior_end),source_complete=False,has_more=more,
                    title=title,sections=parts)
    if view=='campaign':
        from datetime import date
        entries=await campaign.ledger.read_lines(date.min,last,point)
        campaign.ledger.analyze(entries)
        dates=campaign.daily(entries,first,last)
        subset=[r for r in entries if r['business_date']>=start]
        return result([f"Новых участников · {sum(r['new'] for r in dates)}\nКомплектов · {sum(r['sets'] for r in dates)}",
            lines('Магазины · продано букв',[f"{r['name']} · {r['sold']} шт." for r in campaign.ranking(subset,'stores')]),
            lines('По дням · новые / комплекты',[f"{r['day']} · {r['new']} / {r['sets']}" for r in dates])])
    info=await follow.coverage()
    out=[]
    if not follow.ready(info,first,last) or str(last)>info.get('closed_through',''):
        out.append('Предварительные данные')
    if view=='quality':
        out.append('Сверка сети по '+str(info.get('closed_through','—')))
        for k,label in [('missing_load','Загрузка'),('pending_reconcile','Ожидают сверки'),('review','Требуют проверки')]:
            out.append(label+' · '+(', '.join(f"{max(start,x['start'])} — {min(end,x['end'])}" for x in info[k] if x['start']<=end and x['end']>=start) or 'нет пропусков'))
        async with pool().acquire() as conn:return result(out+await info_status(conn,first,last,point))
    out.append(f'База · {prior:%d.%m.%Y} — {prior_end:%d.%m.%Y}'+
               ('' if follow.ready(info,prior,prior_end) else ' · нет полной сверки'))
    async with pool().acquire() as conn, conn.transaction(readonly=True,isolation='repeatable_read'):
        if view=='home':
            history=await conn.fetch(periods.PAYMENTS_SQL,prior,last,point)
        else:
            history=await conn.fetch(detail.PAYMENTS,prior,last,point,None,None)
        current=[r for r in history if r['business_date']>=first]
        old=[r for r in history if r['business_date']<=prior_end]
        if not current and view!='clients':return result(out+['Нет платёжных записей'])
        if view!='sellers' or not sid:
            out.extend([stats(current),f"Выручка {delta(current,old)} · Чеки {delta(current,old,'checks')} · Средний чек {delta(current,old,'average')}"])
        if view=='home':return result(out)
        all_sales=await read_sales(conn,prior if view in ('clients','drivers','stores') else first,last,
                                   None if view=='clients' else point)
        all_sales=[r for r in all_sales if not prior_end<r['business_date']<first]
        sales=[r for r in all_sales if r['business_date']>=first and (not point or r['point_id']==point)]
        first_seen={}
        if view in ('clients','sellers'):
            arrivals=await conn.fetch("""SELECT * FROM (SELECT DISTINCT ON(customer_id) customer_id,point_id,sale_id,business_date
                FROM retail_sales WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL AND business_date<=$2
                ORDER BY customer_id,business_date,sale_datetime,point_id,sale_id) f WHERE business_date>=$1""",first,last)
            first_seen={r['customer_id']:(r['point_id'],r['sale_id']) for r in arrivals}
        if view=='clients':
            parts,new,page_count=customers(all_sales,first,names,point,first_seen,offset)
            more=offset+10<page_count
            out+=parts
        else:new=Counter(r['seller_id'] for r in sales if first_seen.get(r['customer_id'])==(r['point_id'],r['sale_id']))
        if view in ('clients','stores','sellers'):
            staff={r['seller_id']:r['seller_name'] or str(r['seller_id']) for r in current if r['seller_id']}
            groups=defaultdict(list);transactions=defaultdict(list);store_sales=defaultdict(list)
            for r in current:groups[r['seller_id']].append(r)
            for r in sales:
                transactions[r['seller_id']].append(r)
                store_sales[r['point_id']].append(r)
            ranking=sorted(staff,key=lambda s:base(groups[s])['average'] or 0,reverse=True)
            if view=='clients':
                out.append(lines('Доля карт по магазинам',[f"{names.get(k,k)} · {cards(rs)}" for k,rs in store_sales.items()]))
            if view in ('sellers','clients') and not sid:
                size=20 if view=='sellers' else 10
                more=more or offset+size<max(len(ranking),len(new))
                out.append(lines('Первая покупка в сети · по учёткам',[f"{staff.get(k,k)} · {v}" for k,v in new.most_common() if k][offset:offset+size]))
                out.append(lines('Доля карт по учёткам',[f"{staff[k]} · {cards(transactions[k])}" for k in ranking[offset:offset+size]]))
            if view=='sellers' and sid:
                out+=await seller_card(conn,first,last,point,sid,history,sales)
            elif view in ('stores','sellers'):
                out.insert(4,lines('Учётки по среднему чеку',[f"{staff[k]} · ID {k} · {rub(base(groups[k])['average'])} · {base(groups[k])['checks']} чек." for k in ranking[offset:offset+(20 if view=='sellers' else 5)]]))
                if view=='stores' and len(ranking)>5:
                    out.append(lines('Ниже по среднему чеку',[f"{staff[k]} · {rub(base(groups[k])['average'])}" for k in ranking[-3:]]))
        if view in ('stores','drivers'):
            for key,label in [('DAY','Дневная смена'),('NIGHT','Ночная смена')]:
                a,b=([r for r in rows if r['shift_type']==key] for rows in (current,old))
                out.append(f'{label} · {delta(a,b)}\n'+stats(a))
            u,v=base(old),base(current)
            effects=factors(u['checks'],v['checks'],u['revenue'],v['revenue']) if u else None
            if effects:out.append(f"Вклад в выручку · {rub(v['revenue']-u['revenue'])}\nЧисло чеков · {rub(effects[0])}\nСредний чек · {rub(effects[1])}")
            if view=='stores':
                plans=await conn.fetch(PLAN,first,last,point)
                for k,name in names.items():
                    if point and point!=k:continue
                    a,b=([r for r in rs if r['point_id']==k] for rs in (current,old))
                    if not a:out.append(name+' · нет записей');continue
                    plan=plan_total(a,plans)
                    total=base(a)['revenue']
                    ratio=f'{100*total/plan:.1f}%' if plan else '—'
                    out.append(f"{name} · {rub(total)} · {delta(a,b)}\nПлан наблюдаемых смен · {ratio}\nС картой · {cards(store_sales[k])}")
                begin=last.replace(day=1)
                mtd=await conn.fetch(periods.PAYMENTS_SQL,begin,last,point)
                expected=[{'point_id':k} for k in names if point is None or k==point]
                if mtd and follow.ready(info,begin,last) and str(last)<=info['closed_through'] and not opening_quality(mtd,expected,begin,last)['store_dates_without_records']:
                    out.append('Прогноз месяца по среднему за день · '+rub(base(mtd)['revenue']*monthrange(last.year,last.month)[1]/last.day))
                else:out.append('Прогноз месяца · недостаточно сверенных данных')
            parts,_,_=customers(all_sales,first,names,point,{},0)
            out.append(f"Клиентов · {len({r['customer_id'] for r in sales if r['customer_id'] is not None})}")
            out.extend(t for t in parts if t.startswith(('Постоянные','Стали ходить','Нет новых')))
            items0=await conn.fetch(ITEMS,prior,prior_end,point)
            items1=await conn.fetch(ITEMS,first,last,point)
            out+=item_report(items0,items1,await catalog.read_catalog(conn))
    if view=='sellers' and sid:
        entries=await campaign.ledger.read_lines(first,last,point)
        out.append('Продано букв · '+number(sum(r['quantity'] or 0 for r in entries if r['seller_id']==str(sid) and not r['is_return'])))
    return result(out)

