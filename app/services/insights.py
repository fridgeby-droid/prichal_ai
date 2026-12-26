"""Read-only analytical slices. Each request uses one repeatable snapshot."""
from collections import Counter, defaultdict
from dataclasses import dataclass,field
from datetime import date,timedelta
from decimal import Decimal as D
from statistics import mean,pstdev,median
from calendar import monthrange
from app.services import control_insights as ci,desk,campaign,period_reports as periods,personal_followups as clock
from app.services.analysis_calendar import baseline,bridge,DAY
from app.services.purchase_loyalty import classify
from app.services.bonus_identity import BONUS_CURRENT
from app.services.control import ratio
from app.db.database import pool

SALES=f"""SELECT s.point_id,s.sale_id,s.customer_id,s.business_date,s.seller_id,s.seller_name,
 s.business_shift_type,s.total_price,s.customer_name,s.sale_number,s.total_discount,s.sale_datetime,
 b.status,b.response,{BONUS_CURRENT} AS fresh,t.name store
 FROM retail_sales s JOIN retail_stores t USING(point_id)
 LEFT JOIN bonus_observations b USING(point_id,sale_id)
 WHERE NOT s.deleted AND NOT s.is_return AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3)"""
ITEMS=ci.ITEMS.replace('i.total_price,t.name','i.total_price,i.quantity,i.unit_name,t.name')

@dataclass(slots=True)
class Sale:
    point:int
    id:int
    day:date
    customer:int|None
    amount:D
    seller:int|None=None
    name:str=''
    shift:str=''
    card:str='unknown'
    inc:D|None=None
    spent:D|None=None
    items:list=field(default_factory=list)
    buyer:str=""
    when:object=None

    def basket(self):
        draft=addon=False
        liters=value=D(0)
        for key,name,cat,unit,q,v in self.items:
            if 'розлив' in cat.casefold():
                draft=True
                if (unit or '').lower().strip('. ') in ('л','литр','лтр','литра','литров','l'):liters+=q
            elif ci.matches('снеки|рыба',name,cat):
                addon=True
                value+=v
        return draft,draft and addon,liters,value if draft else D(0)


def group(rows,key):
    groups=defaultdict(list)
    for x in rows:groups[key(x)].append(x)
    return groups


def summary(rows,customers=None):
    ids={x.customer for x in rows if x.customer is not None}
    n=len(ids) if customers is None else customers
    days=len({(x.customer,x.day) for x in rows if x.customer is not None})
    amount=sum(x.amount for x in rows)
    mix=Counter()
    for x in rows:
        draft,hit,l,v=x.basket()
        mix.update(eligible=int(draft),hits=int(hit),liters=l,addon=v,lines=len(x.items))
    return dict(customers=n,active=len(ids),purchases=len(rows),amount=amount,average=ratio(amount,len(rows)),
                days_per_customer=ratio(days,n),amount_per_customer=ratio(amount,n),
                lines=ratio(mix['lines'],len(rows)),liters=mix['liters'],draft=mix['eligible'],
                with_snack=mix['hits'],snack_pct=ratio(mix['hits'],mix['eligible'],100),
                average_snack=ratio(mix['addon'],mix['hits']),
                with_card=sum(x.card=='with_card' for x in rows),unknown=sum(x.card=='unknown' for x in rows),
                bonus_inc=sum(x.inc for x in rows if x.inc is not None) if any(x.inc is not None for x in rows) else None,
                spent=sum(x.spent for x in rows if x.spent is not None) if any(x.spent is not None for x in rows) else None)


def cohorts(rows,a,b,end,first):
    customers=group((x for x in rows if x.customer in first and a<=first[x.customer]<=b),lambda x:x.customer)
    ret=[]
    for n in (7,14,30,60,90):
        valid=[k for k in customers if first[k]+DAY*n<=end]
        count=sum(any(first[k]<x.day<=first[k]+DAY*n for x in customers[k]) for k in valid)
        ret.append(dict(days=n,eligible=len(valid),returned=count,pct=ratio(count,len(valid),100)))
    return dict(new=len(customers),retention=ret,through=end,
        no_repeat=sum(len(v)==1 for v in customers.values()),
        single_visit_day=sum(len({x.day for x in v})==1 for v in customers.values()),
        purchases=summary([x for v in customers.values() for x in v]),
        basis='Первая наблюдаемая покупка в выбранной области. Повтор с другого бизнес-дня. Все суммы по дату наблюдения.')


def loyalty(rows,a,b,end):
    by=group((x for x in rows if x.customer is not None),lambda x:x.customer)
    buckets=defaultdict(list)
    eligible=returning=0
    for v in by.values():
        period=[x for x in v if a<=x.day<=b]
        if not period:continue
        debit=[x.day for x in period if (x.spent or 0)>0]
        if debit:
            key='spent'
            start=min(debit)
            if start+7*DAY<=end:
                eligible+=1
                returning+=any(start<x.day<=start+7*DAY for x in v)
        elif any(x.card=='unknown' for x in period):key='unknown'
        elif any((x.inc or 0)>0 for x in period):key='accrual_only'
        else:key='inactive'
        buckets[key]+=period
    return dict(groups={k:summary(v) for k,v in buckets.items()},eligible=eligible,returned=returning,
                pct_7=ratio(returning,eligible,100),through=end,
                basis='Все покупки клиента за период. Повтор через 1–7 дней после первого известного списания периода.')


def promotion(rows,first,a,b,end):
    selected=[x for x in rows if a<=x.day<=b and x.customer is not None]
    split={k:summary([x for x in selected if (x.customer in first)==flag])
           for k,flag in [('participants',True),('others',False)]}
    windows=[]
    available={x.day for x in rows}
    for n in (7,14,28):
        ids={k:d for k,d in first.items() if a<=d<=b and d+n*DAY<=end
             and all(d+i*DAY in available for i in range(-n,n+1))}
        diff=[((x.day-ids[x.customer]).days,x) for x in rows if x.customer in ids]
        windows.append(dict(days=n,eligible=len(ids),before=summary([x for i,x in diff if -n<=i<0],len(ids)),
                            after=summary([x for i,x in diff if 0<i<=n],len(ids))))
    return dict(groups=split,windows=windows,basis='Клиенты с ID. День первой буквы исключён из окон. Участник покупал буквы по конец периода.')


def product_stats(rows):
    result=defaultdict(Counter)
    for x in rows:
        seen=set()
        for key,name,cat,u,q,v in x.items:
            if not key:continue
            k=key,u
            g=result[k]
            g.update(q=q,value=v,n=int(k not in seen))
            g['name']=name
            g['cat']=cat
            g.setdefault('days',set()).add(x.day)
            g.setdefault('months',Counter())[x.day.strftime('%Y-%m')]+=q
            if x.customer is not None:g.setdefault('buyers',set()).add(x.customer)
            seen.add(k)
    return result


def abc(rows,a,b):
    series=product_stats(rows)
    months=sorted({(a+DAY*i).strftime('%Y-%m') for i in range((b-a).days+1)})
    total=sum(x['value'] for x in series.values())
    observed={x.day for x in rows}
    complete=(a.day==1 and (b+DAY).day==1 and len(months)>=3 and len(observed)==(b-a).days+1)
    acc=0
    out=[]
    for (sku,u),g in sorted(series.items(),key=lambda kv:-kv[1]['value']):
        part=acc/total if total>0 else None
        label=None if part is None else 'A' if part<D('.80') else 'B' if part<D('.95') else 'C'
        acc+=g['value']
        values=[float(g['months'][m]) for m in months]
        cv=pstdev(values)/mean(values) if complete and mean(values)>0 else None
        xyz=None if cv is None else 'X' if cv<=.10 else 'Y' if cv<=.25 else 'Z'
        out.append(dict(id=sku,name=g['name'],unit=u,category=g['cat'],amount=g['value'],share=ratio(g['value'],total,100),
                        abc=label,xyz=xyz,cv_percent=round(cv*100,2) if cv is not None else None,monthly=values))
    return dict(rows=out,months=months,amount=total,classes=Counter((r['abc'] or '?')+(r['xyz'] or '?') for r in out),
                basis='ABC по сумме до позиции 80/95%. XYZ по количеству, границы 10/25%. От трёх полных месяцев с записями каждый день. Без строки SKU учтено 0 наблюдаемых единиц.')


def assortment(old,new,minimum,days):
    before,after=map(product_stats,(old,new))
    def records(src,dst,limit):
        return sorted([dict(id=k[0],unit=k[1],name=g['name'],quantity=g['q'],amount=g['value'],
                    days=len(g['days']),last=max(g['days']),purchases=g['n'])
                    for k,g in src.items() if k not in dst and len(g['days'])>=limit],key=lambda r:-r['amount'])
    missing=records(before,after,minimum)
    added=records(after,before,1)
    return dict(rows=missing,appeared=added[:20],appeared_count=len(added),
                scenario=round(sum(x['amount'] for x in missing)*days/max(1,len({x.day for x in old})),2) if old and new else None,
                basis='Нет записей по SKU и единице. Сценарий сохранения средней суммы за наблюдаемый день базы, наличие не проверялось.')


def switches(old,new):
    def draft(v):
        return {k:g for k,g in product_stats(v).items() if 'розлив' in g['cat'].casefold() and k[1].lower().strip('. ') in ('л','литр','литра','литров','лтр','l')}
    x,y=draft(old),draft(new)
    out=[]
    for k,g in x.items():
        if g['q']<=y.get(k,{}).get('q',0):continue
        lost=g.get('buyers',set())-y.get(k,{}).get('buyers',set())
        for j,h in y.items():
            if h['q']<=x.get(j,{}).get('q',0):continue
            count=len(lost & (h.get('buyers',set())-x.get(j,{}).get('buyers',set())))
            if count:out.append(dict(previous=g['name'],current=h['name'],customers=count,
                old_l=[g['q'],y.get(k,{}).get('q')],new_l=[x.get(j,{}).get('q'),h['q']],appeared=j not in x))
    return dict(rows=sorted(out,key=lambda r:-r['customers']),appeared=[g['name'] for k,g in y.items() if k not in x],
                basis='Клиенты прекратили покупать один сорт и впервые за два периода купили другой. Литры по всей области. Пары могут пересекаться.')


def clients(old,new,pid,names,minimum,month_count):
    base=group((x for x in old if x.customer is not None and (not pid or x.point==pid)),lambda x:x.customer)
    current=group((x for x in new if x.customer in base),lambda x:x.customer)
    destinations=defaultdict(list)
    lost=[];regular=set()
    counts=Counter()
    for k,v in base.items():
        local=[x for x in current[k] if not pid or x.point==pid]
        days=len({x.day for x in v})
        if days>=minimum:
            regular.add(k)
            if len({x.day for x in local})<days:counts['regular_less_frequent']+=1
        if local:
            counts['retained']+=1
            continue
        counts['missing_at_origin']+=1
        if current[k]:
            counts['other_only']+=1
            for x in current[k]:destinations[x.point].append(x)
        else:counts['missing_network']+=1
        stats=summary(v)
        lost.append(dict(customer=str(k),last=max(x.day for x in v),days=days,
            average=stats['average'],amount=stats['amount'],monthly=ratio(stats['amount'],month_count),
            stores=Counter(names[x.point] for x in v).most_common(4),
            favorites=Counter(name for x in v for _,name,*_ in x.items).most_common(5),
            destinations=sorted({names[x.point] for x in current[k]}),elsewhere=sum(x.amount for x in current[k])))
    report=[dict(store=names[k],**summary(v)) for k,v in destinations.items()]
    earlier=[x for k in regular for x in base[k]]
    later=[x for k in regular for x in current[k] if not pid or x.point==pid]
    def categories(v):
        c=Counter()
        for x in v:
            for _,_,cat,_,_,value in x.items:c[cat or 'Без категории']+=value
        return c
    left,right=categories(earlier),categories(later)
    change=sorted([(k,left[k],right[k],right[k]-left[k]) for k in left.keys()|right.keys()],key=lambda r:-abs(r[3]))
    away=[x for k in base if current[k] and not any(x.point==pid for x in current[k]) and pid for x in current[k]]
    return dict(rows=sorted(lost,key=lambda r:-r['amount']),base_customers=len(base),counts=counts,destinations=report,
                before_missing=sum(x['amount'] for x in lost),after_elsewhere=sum(x.amount for x in away),
                favorites_elsewhere=Counter(name for x in away for _,name,*_ in x.items).most_common(10),
                regular_before=summary(earlier,len(regular)),regular_after=summary(later,len(regular)),regular_days=minimum,
                category_changes=change[:15],basis='Без покупок в выбранной точке за текущий период. Переходы по всей сети, один клиент может посещать несколько точек. Постоянные определены по дням в базе.')


def habits(rows,first,a,minimum):
    segments=defaultdict(list)
    for k,v in group((x for x in rows if x.customer is not None),lambda x:x.customer).items():
        if first[k]>=a:segments['new']+=v
        elif len({x.day for x in v})>=minimum:segments['regular']+=v
    l,r=segments['regular'],segments['new']
    x,y=map(product_stats,(l,r))
    out=[]
    for k,g in x.items():
        left=ratio(g['n'],len(l),100)
        right=ratio(y.get(k,{}).get('n',0),len(r),100)
        if right is not None and left>right:
            out.append(dict(id=k[0],name=g['name'],unit=k[1],category=g['cat'],regular_pct=left,new_pct=right,
                            gap_pp=round(left-right,2),purchases=g['n']))
    def cats(v):
        acc=Counter()
        for t in v:acc.update({i[2] for i in t.items if i[2]})
        return [(k,ratio(n,len(v),100)) for k,n in acc.most_common(15)]
    return dict(rows=sorted(out,key=lambda r:-r['gap_pp']),regular=summary(l),new=summary(r),
                regular_categories=cats(l),new_categories=cats(r),regular_min_days=minimum,
                basis='Доля покупок с товаром внутри группы. Новые по первой наблюдаемой дате исключены из постоянных.')


def payment(rows):
    n=sum(x['checks'] for x in rows)
    amount=sum(x['revenue'] for x in rows)
    return dict(revenue=amount,checks=n,average=ratio(amount,n),returns=sum(x['returns'] for x in rows))


def potential(rows,pay,names):
    groups=group(rows,lambda x:x.point)
    amounts=group(pay,lambda x:x['point_id'])
    base=payment(pay)
    stats=summary(rows)
    out=[]
    for k,v in groups.items():
        s=summary(v)
        p=payment(amounts[k])
        if not p['checks'] or not s['draft']:continue
        check=max(0,base['revenue']*p['checks']/base['checks']-p['revenue'])
        hits=max(0,D(stats['with_snack'])*s['draft']/stats['draft']-s['with_snack'])
        avg=s['average_snack'] or stats['average_snack']
        if avg is None and hits:continue
        snack=hits*D(str(avg or 0))
        out.append(dict(store=names[k],average=p['average'],snack_pct=s['snack_pct'],extra_hits=round(hits,2),
            snack=round(snack,2),check_gap=round(check,2),additional=round(max(snack,check),2)))
    return dict(rows=sorted(out,key=lambda r:-r['additional']),network_average=base['average'],network_pct=stats['snack_pct'],
                basis='Сначала допродажи до доли сети, затем только остаток разрыва среднего чека. Итог — максимум двух сценариев при неизменном числе платежей.')


def rank(rows,pay,shifts,names,min_checks,min_shifts,weights):
    keys=['average','snack_pct','per_shift','lines','card_pct']
    w=[D(x.strip()) for x in weights.split(',')]
    if len(w)!=5 or any(not x.is_finite() or not 0<=x<=100 for x in w) or sum(w)!=100:raise ValueError('Нужно пять весов в сумме 100')
    sales=group(rows,lambda x:(x.point,x.seller,x.shift))
    payments=group(pay,lambda x:(x['point_id'],x['seller_id'],x['shift_type']))
    teams=defaultdict(list)
    for r in shifts:
        k,s,t=r['point_id'],r['seller_id'],r['shift_type']
        if not s:continue
        v=sales[k,s,t]
        b=summary(v)
        p=payment(payments[k,s,t])
        metrics=dict(average=p['average'],snack_pct=b['snack_pct'],per_shift=ratio(r['amount'],r['n']),
                     lines=b['lines'],card_pct=ratio(b['with_card'],len(v),100) if not b['unknown'] else None)
        ok=p['checks']>=min_checks and r['n']>=min_shifts and all(metrics[key] is not None or not weight for key,weight in zip(keys,w))
        teams[k,t].append(dict(store=names[k],point_id=k,work_amount=r["amount"],shift=t,id=str(s),seller=r['seller'],checks=p['checks'],
                         shifts=r['n'],eligible=ok,**metrics))
    out=[]
    for team in teams.values():
        peers=[r for r in team if r['eligible']]
        for r in peers:
            score=D(0)
            for key,weight in zip(keys,w):
                if not weight:continue
                best=max(x[key] for x in peers)
                score+=weight*D(str(r[key]/best if best else 1))
            r['score']=round(score,2)
            r['below_team']=[k for k in keys if r[k] is not None and r[k]<median(x[k] for x in peers if x[k] is not None)]
        out+=sorted(team,key=lambda x:-x.get('score',-1))
    return dict(rows=out,weights=dict(zip(keys,w)),min_checks=min_checks,min_shifts=min_shifts,
                basis='Учётки Saby. Отдельно по точке и смене, доля от лучшего значения по каждому показателю. Без оценки при малой выборке или неизвестных метриках.')


def forecast(pay,a,b,end,names):
    first=b+DAY
    last=first.replace(day=monthrange(first.year,first.month)[1])
    cutoff=min(last,end)
    out=[]
    for k,v in group(pay,lambda x:x['point_id']).items():
        days=Counter()
        for x in v:days[x['business_date']]+=x['revenue']
        history=group((d for d in days if a<=d<=b),lambda d:d.weekday())
        if len(history)<7:
            out.append(dict(store=names[k],status='Недостаточно истории'))
            continue
        avg={wd:mean([days[d] for d in dates]) for wd,dates in history.items()}
        target={first+i*DAY:avg[(first+i*DAY).weekday()] for i in range((last-first).days+1)}
        valid=[d for d in target if d<=cutoff and d in days]
        errors=[abs(target[d]-days[d])/days[d] for d in valid if days[d]>0]
        out.append(dict(store=names[k],prediction=round(sum(target.values()),2),training_days=sum(map(len,history.values())),
                        observed_days=len(valid),missing_days=max(0,(cutoff-first).days+1-len(valid)),
                        expected=round(sum(target[d] for d in valid),2) if valid else None,
                        actual=sum(days[d] for d in valid) if valid else None,
                        mape=round(mean(errors)*100,2) if errors else None))
    return dict(rows=out,target_from=first,target_to=last,actual_through=cutoff,
                basis='Среднее по дням недели только по наблюдаемым датам обучения. Факт и прогноз сверяются по одинаковым датам, MAPE без нулей.')


def monthly(rows,pay,names,a,b,catalog):
    def table(title,headers,data):
        return dict(title=title,headers=headers,rows=data)
    months=sorted({(a+DAY*i).strftime('%Y-%m') for i in range((b-a).days+1)})
    purchases=group(rows,lambda x:(x.point,x.day.strftime('%Y-%m')))
    payments=group(pay,lambda x:(x['point_id'],x['business_date'].strftime('%Y-%m')))
    body=[]
    for k,name in names.items():
        for m in months:
            v=purchases[k,m]
            payments_here=payments[k,m]
            if not v and not payments_here:
                body.append([name,m]+[None]*12+['Нет записей'])
                continue
            s=summary(v)
            p=payment(payments_here)
            body.append([name,m,*([p['revenue'],p['checks'],p['average'],p['returns']] if payments_here else [None]*4),
                         s['customers'] if v else None,s['bonus_inc'],s['spent'],s['unknown'] if v else None,
                         *([s['liters'],s['draft'],s['with_snack'],s['snack_pct']] if catalog and v else [None]*4),
                         len({x.day for x in v})])
    if not rows or not pay:raise ValueError('Нет данных для книги')
    if len(body)!=len(names)*len(months) or any(sum(x[i] or 0 for x in body)!=payment(pay)[key]
        for i,key in [(2,'revenue'),(3,'checks'),(5,'returns')]):raise ValueError('Не сошлась сверка по месяцам')
    base=payment(pay)
    tables=[table('Итоги',['Выручка','Чеки','Средний чек','Возвраты','Покупатели','Проверка итогов'],
                  [[*base.values(),len({x.customer for x in rows if x.customer is not None}),'Сходятся']]),
            table('Точки по месяцам',['Магазин','Месяц','Выручка','Чеки','Средний чек','Возвраты','Покупатели',
                  'К начислению','Списано','Карта неизвестна','Литры','Розлив, покупок','С закуской','Допродажи, %','Дней с покупками'],body)]
    for title,key in [('Смены','shift_type'),('Продавцы','seller_id')]:
        groups=group(pay,lambda x:(x['point_id'],x['business_date'].strftime('%Y-%m'),x[key]))
        tables.append(table(title,['Точка','Месяц','Группа','Выручка','Чеки','Средний чек','Возвраты'],
             [[names[k],m,(str(v[0]['seller_name'])+' #'+str(t)) if key=='seller_id' else {'DAY':'Дневная','NIGHT':'Ночная'}.get(t,t),
                *payment(v).values()] for (k,m,t),v in groups.items()]))
    products=product_stats(rows)
    tables.append(table('Товары',['Код','Товар','Группа','Ед.','Количество','Сумма'],
                  [[k,g['name'],g['cat'],u,g['q'],g['value']] for (k,u),g in products.items()]))
    cats=Counter()
    for x in rows:
        for _,_,cat,_,_,value in x.items:cats[cat or 'Без категории']+=value
    tables.append(table('Категории',['Категория','Сумма'],[list(x) for x in cats.most_common()]))
    classes=abc(rows,a,b)
    tables.append(table('ABC XYZ',['Товар','Код','Ед.','ABC','XYZ','Вариация, %',*months,'Категория','Сумма, ₽','Доля, %'],
                  [[r['name'],r['id'],r['unit'],r['abc'],r['xyz'],r['cv_percent'],*r['monthly'],r['category'],r['amount'],r['share']] for r in classes['rows']]))
    tables.append(table('Клиенты',['ID','Покупок','Дней','Сумма','Средняя покупка','К начислению','Списано','Неизвестно'],
        [[str(k),len(v),len({x.day for x in v}),s['amount'],s['average'],s['bonus_inc'],s['spent'],s['unknown']]
         for k,v in group((x for x in rows if x.customer is not None),lambda x:x.customer).items() for s in [summary(v)]]))
    tables.append(table('Бонусы', ['Магазин','Месяц','К начислению','Списано','Неизвестно'],
                        [[r[j] for j in (0,1,7,8,9)] for r in body]))
    tables.append(table('Допродажи', ['Магазин','Месяц','Литры','Покупки розлива','С закуской','Доля, %'],
                        [[r[j] for j in (0,1,10,11,12,13)] for r in body]))
    tables.append(table('Методика',['Показатель','Основание'],[
        ['Сеть','Без РЦ. Локальные записи. Пусто — нет значения.'],
        ['Карта','Только известные суммы. Балл = 1 ₽. Начисления ожидаемые.'],
        ['Допродажи','Покупки розлива со снеками или рыбой / покупки розлива.'],
        ['ABC XYZ',classes['basis']],['Категории','Текущий снимок каталога.']]))
    return dict(title=f'{a:%d.%m.%Y} — {b:%d.%m.%Y} · '+(next(iter(names.values())) if len(names)==1 else 'Сеть без РЦ'),
                tables=[t for t in tables if t['rows']])


async def read(conn,a,b,pid,need_items):
    sales={}
    async for r in conn.cursor(SALES,a,b,pid,prefetch=700):
        card,inc,spent=classify(r)
        x=Sale(r['point_id'],r['sale_id'],r['business_date'],r['customer_id'],r['total_price'],
               r['seller_id'],r['seller_name'],r['business_shift_type'],card,
               inc if card=='with_card' else None,spent if card=='with_card' else None)
        x.buyer=r.get("customer_name") or ""
        x.when=r.get("sale_datetime")
        sales[x.point,x.id]=x
    mapping={}
    if need_items:
        mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
        async for r in conn.cursor(ITEMS,a,b,pid,prefetch=1500):
            sales[r['point_id'],r['sale_id']].items.append((*ci.product(r,mapping),r['unit_name'] or '',r['quantity'],r['total_price']))
    return list(sales.values()),bool(mapping)


async def run(view,a,b,pid,prior,last,end,minimum,checks,shifts,weights,shift=''):
    choose=pid if view!='migration' else None
    start=prior if view in ('migration','vip','switches','assortment','factors') else a-28*DAY if view=='action' else a
    stop=end if view in ('action','cohort','bonus','forecast') else b
    if view=='action':
        lines=await campaign.ledger.read_lines(date.min,b,pid)
        campaign.ledger.analyze(lines)
        first={int(k):v for k,v in campaign.timeline(lines)[0].items()}
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        names={r['point_id']:r['name'] for r in await conn.fetch('SELECT point_id,name FROM retail_stores')}
        if view=='value':
            result=await conn.fetch("""SELECT customer_id, min(business_date) first_day,max(business_date) last_day,
              count(distinct business_date) visit_days,count(*) purchases,sum(total_price) observed_ltv,
              sum(total_price) FILTER (WHERE business_date>=$1) period_amount
              FROM retail_sales WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL
              AND business_date<=$2 AND ($3::bigint IS NULL OR point_id=$3)
              GROUP BY customer_id HAVING count(*) FILTER(WHERE business_date>=$1)>0
              ORDER BY period_amount DESC,customer_id""",a,b,pid)
            total=sum(x['period_amount'] for x in result)
            acc=0
            values=[]
            for x in result:
                share=acc/total if total else None
                label=None if share is None else 'A' if share<D('.8') else 'B' if share<D('.95') else 'C'
                values.append(dict(x,customer_id=str(x['customer_id']),abc=label,recency=(b-x['last_day']).days))
                acc+=x['period_amount']
            return dict(rows=values,classes=Counter(x['abc'] or '?' for x in values),amount=total,
                        basis='ABC по суммам покупок периода. LTV по известным покупкам до конца периода, возвраты отдельно.')
        if view=='risks':
            from app.services.market import risks
            data=await risks(conn,a,b,pid)
            signals=await conn.fetch(SALES,a,b,pid)
            import json
            samples=[]
            from app.services import loyalty_insights
            for r in signals:
                key=None
                if classify(r)[0]=='with_card':
                    body=json.loads(r['response']) if isinstance(r['response'],str) else r['response']
                    key=body.get('personalCardId')
                samples.append(dict(r,personal=str(key) if str(key).isdecimal() and int(key)>0 else None,spent=classify(r)[2]))
            samples.sort(key=lambda x:(x['sale_datetime'] is None,x['sale_datetime']))
            data['rows']+=loyalty_insights.signals(samples)
            data['reasons']=Counter(x['reason'] for x in data['rows'])
            return data
        if view in ('forecast','team','factors','potential','book'):
            pay=await conn.fetch(desk.detail.PAYMENTS,start,stop,pid,None,shift or None)
            if view=='forecast':
                if (b+DAY).day!=1:raise ValueError('Укажите последний день месяца обучения')
                return forecast(pay,a,b,end,names)
            if view=='factors':
                x,y=payment([r for r in pay if r['business_date']<=last]),payment([r for r in pay if r['business_date']>=a])
                return dict(previous=x,current=y,calendar_bridge=bridge(x['revenue'],y['revenue'],x['checks'],y['checks'],(last-prior).days+1,(b-a).days+1),
                            previous_days_observed=len({r['business_date'] for r in pay if r['business_date']<=last}),
                            current_days_observed=len({r['business_date'] for r in pay if r['business_date']>=a}))
        rows,catalog=await read(conn,start,stop,choose,True)
        if not rows:return dict(status='NO_LOCAL_RECORDS')
        if shift:rows=[x for x in rows if x.shift==shift]
        old=[x for x in rows if prior<=x.day<=last]
        now=[x for x in rows if a<=x.day<=b]
        if not now:return dict(status='NO_CURRENT_RECORDS')
        if view in ('potential','switches','team') and not catalog:raise ValueError('Нужны категории каталога')
        if view in ('assortment','switches','vip','migration') and not old:return dict(status='NO_BASE_RECORDS')
        if view=='book':
            from app.services import tenders
            doc=monthly(now,pay,{k:v for k,v in names.items() if not pid or k==pid},a,b,catalog)
            mix=tenders.Breakdown('store')
            async for r in conn.cursor(tenders.SQL,a,b,pid,None,'',prefetch=800):mix.feed(r)
            doc['tables'].append(dict(title='Финансы',headers=['Магазин','Наличные','Банк','Смешанных покупок','Не распределено','Сертификаты','Зарплата','Всего'],
                rows=[[r['store'],s['cash'],s['bank'],s['mixed'],s['unknown'],s['certificate'],s['salary'],s['total']] for i in range(0,len(names),25)
                      for r in mix.report(i)['groups'] for s in [r['sales']]]))
            return doc
        if view=='team':
            staff=await conn.fetch("""SELECT point_id,seller_id,max(seller_name) seller,shift_type,count(*) n,sum(net_revenue) amount
              FROM retail_employee_work_shifts WHERE business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR point_id=$3)
              AND ($4::text='' OR shift_type=$4) GROUP BY point_id,seller_id,shift_type""",a,b,pid,shift)
            return rank(now,pay,staff,names,checks,shifts,weights)
        if view=='potential':return potential(now,pay,names)
        if view=='abc':return abc(now,a,b)
        if view=='action':return promotion(rows,first,a,b,end)
        if view=='bonus':
            observed=max(x.day for x in rows)
            return loyalty(rows,a,b,min(end,observed))
        if view=='switches':return switches(old,now)
        if view=='assortment':return assortment(old,now,minimum or 10,(b-a).days+1)
        if view in ('vip','migration'):
            if view=='migration' and not pid:raise ValueError('Выберите исходный магазин')
            return clients(old,now,pid,names,minimum or 4,(last.year-prior.year)*12+last.month-prior.month+1)
        if view in ('cohort','habits'):
            first={r['customer_id']:r['first_day'] for r in await conn.fetch("""SELECT customer_id,min(business_date) first_day
              FROM retail_sales WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL
              AND business_date<=$1 AND ($2::bigint IS NULL OR point_id=$2) GROUP BY customer_id""",b,pid)}
            return habits(now,first,a,minimum or 4) if view=='habits' else cohorts(rows,a,b,min(end,max(x.day for x in rows)),first)
        raise ValueError('Уточните отчёт')


async def report(view,start,end,point='',previous_from='',previous_to='',observe_to='',minimum=0,
                 min_checks=100,min_shifts=5,weights='25,25,20,15,15',shift='',offset=0):
    a,b=periods.period(start,end)
    pid=await periods.point_filter(point)
    closed=clock.closed(clock.now())
    prior,last=periods.period(previous_from,previous_to) if previous_from or previous_to else baseline(a,b,closed)
    stop=date.fromisoformat(observe_to) if observe_to else min(closed,b+DAY*(31 if view=='forecast' else 7 if view=='bonus' else 0))
    if b>closed or stop>closed or stop<b or (stop-b).days>93 or last>=a or (a-last).days>93:
        raise ValueError('Проверьте даты закрытых периодов и дату наблюдения')
    if view=='potential' and pid:raise ValueError('Для среднего по сети выполните potential с point_id=network')
    if min(offset,minimum,min_checks,min_shifts)<0 or shift not in ('','DAY','NIGHT') or shift and view not in ('factors','team'):
        raise ValueError('Проверьте параметры разбивки')
    data=await run(view,a,b,pid,prior,last,stop,minimum,min_checks,min_shifts,weights,shift)
    if view=='book':return data
    if view=='forecast':
        import json
        key=f'assistant:projection:v6:{pid or "network"}:{a}:{b}'
        forecasts={x['store']:str(x['prediction']) for x in data['rows'] if 'prediction' in x}
        if b==closed and forecasts:
            await pool().execute("INSERT INTO app_meta(key,value) VALUES($1,$2::jsonb) ON CONFLICT(key) DO NOTHING",key,json.dumps(forecasts))
        saved=await pool().fetchval('SELECT value FROM app_meta WHERE key=$1',key)
        data['saved_at_cutoff']=clock.decode(saved) if saved else None
        data['reconstructed']=not bool(saved)
    if 'rows' in data:
        entries=data['rows']
        data.update(total=len(entries),next_offset=offset+25 if offset+25<len(entries) else None,rows=entries[offset:offset+25])
    return dict(view=view,point_id=point or None,date_from=a,date_to=b,previous_from=prior,previous_to=last,
                shift=shift,source_complete=False,data=data)

