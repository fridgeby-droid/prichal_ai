"""Deterministic analytical tables. Text, Excel and Mini App share the same rows."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal as D
from dataclasses import replace
from statistics import mean
from itertools import product as pairs_of
from app.services import insights as i, letter_shifts as ls, letter_ledger as ledger, tenders, market
from app.services.control import ratio
from app.services import growth
from app.services.report_math import table, clients, choices, amount, pct, days, gap
from app.services.analysis_calendar import DAY, baseline
from app.db.database import pool
from scripts.diagnose_serials import product as letter

from app.services.report_catalog import TITLES

def segments(rows,a,b,first,minimum):
    buckets=defaultdict(list)
    for k,v in clients(rows).items():
        if first[k]>=a:buckets['Новые']+=v
        elif days(v)>=minimum:buckets['Постоянные']+=v
    reg,new=buckets['Постоянные'],buckets['Новые']
    if not reg or not new:raise ValueError('Для сравнения нужны обе группы.')
    out=[table('Группы','Группа|Клиенты|Покупки|Средняя покупка, ₽',
               [(k,len(clients(v)),len(v),ratio(amount(v),len(v))) for k,v in buckets.items()])]
    for category in (False,True):
        def collect(v):
            counts=Counter();buyers=defaultdict(set)
            for x in v:
                keys={(cat or 'Без категории') if category else (name,key,u) for key,name,cat,u,q,z in x.items}
                counts.update(keys)
                for k in keys:buyers[k].add(x.customer)
            return counts,buyers,len(clients(v))
        left,lids,n=collect(reg);right,rids,m=collect(new)
        data=[]
        for k in left.keys()|right.keys():
            l,r=len(lids[k]),len(rids[k])
            data.append([k if category else k[0],l,r,pct(l,n),pct(r,m),round(100*(l/n-r/m),2),
                left[k],right[k],pct(left[k],len(reg)),pct(right[k],len(new)),
                round(100*(left[k]/len(reg)-right[k]/len(new)),2),'' if category else k[1]])
        out.append(table('Категории' if category else 'Товары',
            'Название|Пост. клиентов|Новых клиентов|Пост. %|Новые %|Разница, п.п.|Покупок пост.|Покупок новых|Покупки пост. %|Покупки новых %|Разница покупок, п.п.|Код',
            sorted(data,key=lambda x:(-x[5],x[0],str(x[-1])))))
    return out

def bonus(rows,a,b,end):
    stats=i.loyalty(rows,a,b,end)
    result=[]
    for key,z in stats['groups'].items():
        result.append([dict(spent='Списывали',accrual_only='Только накапливали',inactive='Без операций',unknown='Нет подтверждения')[key],
            z['customers'],z['purchases'],z['average'],z['days_per_customer'],z['amount_per_customer'],z['amount'],z['bonus_inc'],z['spent'],z['unknown']])
    if sum(x[1] for x in result)!=len(clients([x for x in rows if a<=x.day<=b])):raise ArithmeticError('Группы')
    windows=[]
    for v in clients(rows).values():
        d=min((x.day for x in v if a<=x.day<=b and (x.spent or 0)>0),default=None)
        if d:windows.append((d,min(((x.day-d).days for x in v if d<x.day<=end),default=999)))
    ret=[]
    for n in (1,3,7,14,30):
        ids=[diff for d,diff in windows if d+n*DAY<=end]
        count=sum(k<=n for k in ids)
        ret.append([n,len(ids),count,pct(count,len(ids)),str(end)])
    return [table('Группы','Группа|Клиенты|Покупки|Средняя покупка, ₽|Дней на клиента|На клиента, ₽|Сумма покупок, ₽|К начислению|Списано|Не подтверждено',result),
            table('Визит после списания','Дней|Полное окно по дате|Вернулись|Доля, %|Наблюдение до',ret)]

def cohort(rows,first,a,b,end,names,pid=None):
    by=defaultdict(list)
    for k,v in clients(rows).items():
        # Follow-up sales can include customers first seen after the cohort cutoff.
        if k not in first or not a<=first[k]<=b:continue
        v.sort(key=lambda x:(x.day,x.when is None,x.when,x.id,x.point))
        if pid and v[0].point!=pid:continue
        by['Все'].append(v)
        by[names[v[0].point]].append(v)
    result=[];windows=[]
    for store,people in by.items():
        following=[x for v in people for x in v[1:]]
        initial=[v[0] for v in people]
        result.append([store,len(people),sum(len(v)==1 for v in people),sum(days(v)==1 for v in people),
            ratio(amount(initial),len(initial)),ratio(amount(following),len(following)),
            ratio(amount(initial)+amount(following),len(initial)),str(end)])
        for n in (7,14,30,60,90):
            valid=[v for v in people if v[0].day+n*DAY<=end]
            hit=sum(any(v[0].day<x.day<=v[0].day+n*DAY for x in v) for v in valid)
            windows.append([store,n,len(valid),hit,pct(hit,len(valid))])
    return [table('Первая покупка','Магазин|Новые|Одна покупка|Один день|Первая, ₽|Повторная, ₽|На клиента, ₽|По дату',result),
            table('Повторные визиты','Первая точка|Дни|Доступно по дате|Вернулись|Доля, %',windows)]

def movement(old,new,pid,names,minimum,b,months,vip):
    base=clients([x for x in old if not pid or x.point==pid])
    now=clients(new);groups=defaultdict(list);dest=defaultdict(list);details=[]
    for k,v in base.items():
        if days(v)<minimum:continue
        after=now.get(k,[])
        label='Остались' if any(not pid or x.point==pid for x in after) else 'Другие точки' if after else 'Без покупок'
        groups[label].append((v,after))
        if label=='Другие точки':
            for x in after:dest[x.point].append(x)
        if vip and after:continue
        last=max(x.day for x in v)
        spend=Counter()
        for x in v:spend[names[x.point]]+=x.amount
        stats=i.summary(v)
        details.append([str(k),max(v,key=lambda x:x.day).buyer or '—',label,amount(v),ratio(amount(v),months),str(last),(b-last).days,
            choices(spend,1),choices(Counter(item[1] for x in v for item in x.items)),stats['average'],len(v),days(v),gap(v),
            stats['bonus_inc'],stats['spent'],stats['unknown'],amount(after)])
    details.sort(key=lambda r:(-r[3],r[0]))
    listing=table('Клиенты','ID|Покупатель|Статус|Сумма базы, ₽|На месяц базы, ₽|Последняя в базе|Дней от неё|Основная точка|Частые товары|Средняя покупка|Покупок|Дней визитов|Интервал|К начислению|Списано|Неизвестно|После по сети, ₽',details)
    if vip:return [table('Без покупок','Минимум дней в базе|Всего|Топ-20, ₽ за месяц|На дату',
        [[minimum,len(details),ratio(sum(r[3] for r in details[:20]),months),str(b)]]),listing]
    summary=[[key,len(groups[key]),sum(amount(v) for v,t in groups[key]),sum(amount(t) for v,t in groups[key])]
             for key in ['Остались','Другие точки','Без покупок']]
    if sum(r[1] for r in summary)!=len(details):raise ArithmeticError('Баланс клиентов')
    summary.append(['Всего']+[sum(r[j] for r in summary) for j in range(1,4)])
    return [table('Миграция','Группа|Клиентов|В базе, ₽|После по сети, ₽',summary),
        table('Направления','Магазин|Клиенты могут повторяться|Сумма, ₽',sorted([[names[k],len(clients(v)),amount(v)] for k,v in dest.items()],key=lambda r:-r[1])),listing]

def classify(rows,a,b):
    doc=i.abc(rows,a,b)
    weekly=defaultdict(Counter)
    for x in rows:
        for key,name,cat,unit,q,value in x.items:
            weekly[key,unit][(x.day-a).days//7]+=q
    full=((b-a).days+1)//7
    weekly_complete=len({x.day for x in rows if (x.day-a).days<7*full})==7*full
    summary=Counter()
    detail=[]
    for r in doc['rows']:
        label=(r['abc'] or '?')+(r['xyz'] or '?')
        summary[label]+=r['amount']
        by_week=weekly[r['id'],r['unit']]
        series=[float(by_week[j]) for j in range(full)]
        cv=i.pstdev(series)/mean(series) if weekly_complete and full>=4 and mean(series)>0 else None
        detail.append([r['name'],label,r['amount'],r['share'],r['cv_percent'],*r['monthly'],sum(q>0 for q in r['monthly']),round(cv*100,2) if cv is not None else None,
            None if cv is None else 'X' if cv<=.1 else 'Y' if cv<=.25 else 'Z',r['unit'],r['category'],r['id']])
    if sum(summary.values())!=doc['amount']:raise ArithmeticError('Сумма ABC')
    groups=sorted(set(summary)|{a+b for a in 'ABC' for b in 'XYZ'})
    return [table('Матрица','Класс|Позиций|Сумма, ₽|Доля, %',[[k,doc['classes'][k],summary[k],pct(summary[k],doc['amount'])] for k in groups]),
        table('ABC XYZ',['Товар','Класс','Сумма, ₽','Доля, %','Вариация, %',*doc['months'],'Месяцев с объёмом','Вариация 7 дн., %','XYZ по 7 дням','Ед.','Категория','Код'],detail),
        *[table('Топ '+k,['Товар','Класс','Сумма, ₽','Доля, %','Вариация, %'],[r[:5] for r in detail if r[1]==k][:20]) for k in ('AX','AZ','CZ')]]

def switches(old,new):
    def extract(rows):
        totals=defaultdict(Counter);buyers=defaultdict(Counter)
        for x in rows:
            for key,name,cat,u,q,v in x.items:
                if 'розлив' not in cat.casefold() or (u or '').lower().strip('. ') not in ('л','литр','литра','литров','лтр','l'):continue
                k=key or name
                totals[k].update(q=q,value=v)
                totals[k]['name']=name
                if x.customer:buyers[x.customer][k]+=q
        return totals,buyers
    l,x=extract(old);r,y=extract(new)
    data=[];counts=defaultdict(Counter)
    for k in l.keys()|r.keys():
        a=l.get(k,{});b=r.get(k,{})
        data.append([(b or a)['name'],'Нет в базе' if not a else 'Нет в периоде' if not b else 'Оба периода',
            *[val for g in (a,b) for val in (g.get('q'),g.get('value'),ratio(g.get('value'),g.get('q')))],k])
    for cid in x.keys()&y.keys():
        for prev,cur in pairs_of(x[cid].keys()-y[cid].keys(),y[cid].keys()-x[cid].keys()):
            counts[prev,cur].update(n=1,old=x[cid][prev],new=y[cid][cur])
    trans=[[l[p]['name'],r[q]['name'],c['n'],c['old'],c['new'],c['new']-c['old']] for (p,q),c in counts.items()]
    return [table('Пары могут пересекаться','Был|Появился|Клиенты|У них до, л|У них после, л|Разница, л',sorted(trans,key=lambda z:(-z[2],z[0],z[1]))),
       table('Сорта','Сорт|Записи|До, л|До, ₽|До, ₽ за л|После, л|После, ₽|После, ₽ за л|Код',sorted(data,key=lambda z:z[0]))]

def paired(rows,source,exclude):
    def norm(t):return ' '.join(t.casefold().replace('ё','е').split())
    main=norm(source)
    if not main:raise ValueError('Укажите точное название товара.')
    freq=Counter();joined=Counter();money=Counter();sales=Counter()
    n=0;total=0
    for x in rows:
        bag=Counter();hit=False
        for k,name,cat,u,q,v in x.items:
            if norm(name)==main:hit=True;continue
            if exclude and (norm(name).startswith(('тара ','пакет ')) or 'расходник' in norm(cat)):continue
            bag[name]+=v
        freq.update(bag.keys())
        if hit:
            n+=1;total+=x.amount
            for name,value in bag.items():
                joined[name]+=1;money[name]+=value;sales[name]+=x.amount
    if not n:raise ValueError('Нет точных совпадений товара в выбранном периоде.')
    data=[[k,h,pct(h,n),ratio(money[k],h),money[k],ratio(sales[k],h),ratio(total-sales[k],n-h),ratio(h*len(rows),n*freq[k])] for k,h in joined.most_common()]
    return [table('Основа','Товар|Покупок|Исключение упаковки',[[source,n,'Да' if exclude else 'Нет']]),
            table('Вместе','Товар|Покупок|Доля, %|Добавка, ₽|Всего, ₽|Покупка с, ₽|Без, ₽|Lift',data)]

def promo(rows,first,a,b,end):
    # Membership is fixed before filtering items. Retain zero-visit customers in paired windows.
    clean=[];removed=0;dropped=0
    for x in rows:
        if not x.customer:continue
        kept=[item for item in x.items if not letter(item[1])]
        if a<=x.day<=b:
            removed+=len(x.items)-len(kept)
            dropped+=int(bool(x.items) and not kept)
        if kept:clean.append(replace(x,amount=sum(t[5] for t in kept),items=kept))
    result=[]
    def append(label,v,n):
        z=i.summary(v,n)
        result.append([label,n,z['active'],len(v),z['average'],z['days_per_customer'],z['lines'],z['amount_per_customer'],z['amount']])
    for data,label in [(rows,'Все'),(clean,'Без букв')]:
        for group,flag in [('Участники',True),('Остальные',False)]:
            ids={x.customer for x in rows if x.customer and a<=x.day<=b and (x.customer in first)==flag}
            append(label+' · '+group,[x for x in data if x.customer in ids and a<=x.day<=b],len(ids))
    observed={x.day for x in rows}
    for n in (7,14,28):
        ids={k:d for k,d in first.items() if a<=d<=b and d+n*DAY<=end and all(d+j*DAY in observed for j in range(-n,n+1))}
        for label,sign in [('До',-1),('После',1)]:
            append(f'{label} · {n} дн. без букв',[x for x in clean if x.customer in ids and 0<(x.day-ids[x.customer]).days*sign<=n],len(ids))
    return [table('Сравнение','Группа|В группе|Активны|Покупок|Средняя сумма, ₽|Дней на клиента|Строк|На клиента, ₽|Сумма, ₽',result),
        table('Очистка','Строк букв с ID|Только буквы с ID|Наблюдение до|Основа',[[removed,dropped,str(end),'Без букв — сумма оставшихся строк. День первой буквы исключён из окон.']])]

def sets(lines):
    groups,errors=ledger.analyze(lines)
    rows=ledger.collections(groups)
    dist=Counter(r['complete_sets'] for r in rows)
    missing=Counter(r['missing_for_next'][0] for r in rows if not r['complete_sets'] and len(r['missing_for_next'])==1)
    numbers=defaultdict(list)
    for x in lines:
        for sn in set(x['serials'] or []):numbers[x['product'],sn].append(x)
    signals=[]
    for (name,sn),v in numbers.items():
        sales=[x for x in v if not x['is_return']]
        valid=str(sn).isascii() and str(sn).isdigit()
        if len(sales)<2 and valid:continue
        signals.append([name,str(sn) if valid else 'Некорректный формат',len(sales),len({x['customer_id'] for x in sales if x['customer_id']}),
            len(v)-len(sales),', '.join(str(x['sale_id']) for x in v)[:500]])
    stats=ledger.totals(rows)
    if sum(k*n for k,n in dist.items())!=stats['complete_sets']:raise ArithmeticError('Комплекты')
    return [table('Итоги','Собрали|Комплектов|Не хватает одной|Строк с пометками|Возвратных строк|Строк продаж без ID',
          [[stats['collectors'],stats['complete_sets'],sum(missing.values()),errors,sum(bool(x['is_return']) for x in lines),sum(not x['customer_id'] and not x['is_return'] for x in lines)]]),
        table('Распределение','Комплектов|Покупателей',sorted(dist.items())),
        table('Не хватает одной','Буква|Клиентов',missing.most_common()),
        table('Покупатели','Имя|ID|Комплектов|До следующего',[[r['name'],str(r['customer_id']),r['complete_sets'],', '.join(r['missing_for_next'])] for r in rows]),
        table('Проверка номеров','Буква|Номер|Продаж|Разных ID|Возвратов|Продажи и возвраты',signals)]

def ranking(records,names,staff,pay,minimum,shifts,weights):
    result=[]
    hours=Counter()
    for r in staff:
        for shift in (r['shift_type'],'ALL'):
            hours[r['point_id'],str(r['seller_id']),shift]+=r.get('hours') or 0
    for merged in (True,False):
        if merged:
            agg=defaultdict(Counter)
            for r in staff:
                k=r['point_id'],r['seller_id']
                agg[k].update(amount=r['amount'],n=r['n'])
                agg[k]['seller']=r['seller']
            data=i.rank([replace(x,shift='ALL') for x in records],[dict(x,shift_type='ALL') for x in pay],
                [dict(point_id=p,seller_id=k,shift_type='ALL',**v) for (p,k),v in agg.items()],names,minimum,shifts,weights)
        else:data=i.rank(records,pay,staff,names,minimum,shifts,weights)
        for row in data['rows']:
            row['hours']=hours[row['point_id'],row['id'],row['shift']]
        labels=dict(average='средний чек',snack_pct='допродажи',per_shift='за смену',lines='наполняемость',card_pct='карты')
        result.append(table('Обе смены' if merged else 'По сменам','Точка|Смена|Продавец|Баллы|Чеки|Смены|Средний чек|За смену, ₽|Допродажи, %|Строк|Карты, %|Ниже медианы|ID|Часов|Чеков в час|Выручка в час',
            [[r['store'],ls.SHIFTS.get(r['shift'],'Обе'),r['seller'],r.get('score'),r['checks'],r['shifts'],r['average'],r['per_shift'],r['snack_pct'],r['lines'],r['card_pct'],
             ', '.join(labels[x] for x in r.get('below_team',[])) if r['eligible'] else 'Вне рейтинга',r['id'],r['hours'] or None,ratio(r['checks'],r['hours']),ratio(r['work_amount'],r['hours'])] for r in data['rows']]))
    result.append(table('Сверка смен','Смена|Платежи, ₽|Рабочие смены, ₽|Разница, ₽',[[ls.SHIFTS[k],a,b,b-a] for k in ('DAY','NIGHT')
        for a,b in [(sum(r['revenue'] for r in pay if r['shift_type']==k),sum(r['amount'] for r in staff if r['shift_type']==k))]]))
    result.append(table('Условия','Чеки от|Смены от|Веса в порядке показателей|Показатели',[[minimum,shifts,weights,', '.join(labels.values())]]))
    return result

def money_tables(mix,rate):
    report=mix.report(0)
    if not report['total']:raise ValueError('Нет платежей.')
    result=[]
    for key,label in [('sales','Продажи'),('returns','Возвраты')]:
        data=[]
        for name,g in [('Итого',report['total'])]+[(x['store'],x) for j in range(0,len(mix.data),25) for x in mix.report(j)['groups']]:
            r=g[key]
            amounts=[r[t] for t in (*tenders.METHODS,'unknown')]
            if sum(amounts)!=r['total']:raise ArithmeticError('Способы оплаты')
            data.append([name,r['total'],*amounts,r['mixed'],r['cash_only_average'],r['bank_only_average'],r['mixed_average'],rate,round(D(r['bank'])*D(str(rate))/100,2) if rate is not None else None])
        result.append(table(label,'Точка|Всего, ₽|Наличные|Банк|Сертификаты|Зарплата|Не распределено|Смешанных|Средняя наличные|Средняя банк|Средняя смешанные|Ставка, %|Комиссия, ₽',data))
    return result

def forecast(pay,a,b,end,names):
    rows=i.forecast(pay,a,b,end,names)['rows']
    detail=[]
    for r in rows:
        l=r.get('expected');v=r.get('actual')
        diff=v-l if l is not None and v is not None else None
        detail.append([r['store'],r.get('prediction'),l,v,diff,pct(diff,l) if l else None,r.get('mape'),r.get('observed_days'),r.get('missing_days'),r.get('training_days'),r.get('status')])
    detail.sort(key=lambda r:(r[4] is None,r[4] or 0))
    if not detail:raise ValueError('Нет данных для прогноза.')
    base=[r for r in detail if r[4] is not None]
    result=[]
    if base:
        expected=sum(r[2] for r in base);actual=sum(r[3] for r in base)
        result.append(table('Сопоставимые точки','Точек|Прогноз месяца|Прогноз по датам|Факт|Разница, ₽|Разница, %|Факт по|Факт плюс оставшиеся даты',
          [[len(base),sum(r[1] for r in base),expected,actual,actual-expected,pct(actual-expected,expected),str(end),
           sum(r[1]+r[4] for r in base) if all(not r[8] for r in base) else None]]))
    return result+[table('Модель по дням недели','Магазин|Месяц|Ожидалось|Факт|Разница, ₽|Разница, %|MAPE, %|Дней|Пропуски|Дней обучения|Статус',detail)]

async def hours(conn,a,b,pid,weekday):
    raw=await market.hourly(conn,a,b,pid,-1,'weekday')
    matrix={(int(r['group']),r['hour']):r for r in raw['rows']}
    data=[]
    for h in range(24):
        selected=[r for (w,t),r in matrix.items() if h==t and weekday in (-1,w)]
        n=sum(r['checks'] or 0 for r in selected)
        value=sum(r['payment_revenue'] or 0 for r in selected)
        count=sum(weekday in (-1,(a+j*DAY).weekday()) for j in range((b-a).days+1))
        data.append([h,ratio(value,count) if n else None,ratio(n,count) if n else None,ratio(value,n),n or None,count])
    out=[table('Часы платежей','Час|Выручка за день|Чеков в день|Средний чек|Чеков всего|Дней календаря',data)]
    for label,key in [('Нагрузка','purchases_per_day'),('Чеки в день','checks'),('Выручка за день','payment_revenue_day'),('Средний чек','payment_average')]:
        def cell(r):
            if key=='checks':return ratio(r[key],r['calendar_days']) if r.get(key) else None
            return r.get(key)
        out.append(table(label,'Час|Пн|Вт|Ср|Чт|Пт|Сб|Вс',[[f'{h:02d}:00']+[cell(matrix.get((w,h),{})) for w in range(7)] for h in range(24)]))
    return out

async def letter_rank(conn,a,b,pid,names,staff,pay):
    result=ls.aggregate(await conn.fetch(ls.SQL,a,b,pid,'',None),a,b,names)
    if not result['detail']:raise ValueError('Нет строк по буквам за выбранные даты.')
    sales=defaultdict(Counter);people={};stores=defaultdict(set)
    for (d,p,t,sid,name),v in result['detail'].items():
        k=sid or f'без ID · {p} · {name}'
        sales[k].update(v);people[k]=name;stores[k].add(names[p])
    for records,key in ((staff,'n'),(pay,'checks')):
        for r in records:
            if not r['seller_id']:continue
            k=str(r['seller_id'])
            sales[k][key]+=r[key]
            stores[k].add(names[r['point_id']])
            people.setdefault(k,r.get('seller_name') or r.get('seller') or '—')
    data=[[people[k],k,c['sold'],c['returned'],c['net'],c['n'] or None,ratio(c['sold'],c['n']),pct(c['sold'],c['checks']),', '.join(sorted(stores[k]))] for k,c in sales.items()]
    if sum(r[2] for r in data)!=result['totals']['sold']:raise ArithmeticError('Итог продавцов')
    return [table('Рейтинг сети','Имя|ID|Продано|Возвращено|Итог|Рабочие смены|За смену|На 100 чеков|Точки',sorted(data,key=lambda x:-x[2]))]+ls.tables(result)['tables']

def review(pay,a,b,prior,last,names):
    left=(last-prior).days+1;right=(b-a).days+1
    out=[]
    features=[]
    def add(label,v,detail=False):
        x=i.payment([r for r in v if prior<=r['business_date']<=last]);y=i.payment([r for r in v if a<=r['business_date']<=b])
        if not x['checks'] or not y['checks']:return
        l=x['revenue']/left;r=y['revenue']/right
        diff=y['revenue']-x['revenue']
        z=i.bridge(x['revenue'],y['revenue'],x['checks'],y['checks'],left,right)
        if z['delta']!=round(diff,2):raise ArithmeticError('Ошибка проверки факторов')
        target=features if detail else out
        target.append([label,x['revenue'],y['revenue'],diff,round(l,2),round(r,2),pct(r-l,l),z['days'],z['checks_per_day'],z['average_check']])
    add('Все',pay)
    for k,v in i.group(pay,lambda x:x['shift_type']).items():add(ls.SHIFTS.get(k,'Без смены'),v)
    for k,v in i.group(pay,lambda x:x['point_id']).items():add(names[k],v)
    for (p,shift),v in i.group(pay,lambda x:(x['point_id'],x['shift_type'])).items():
        add(names[p]+' · '+ls.SHIFTS.get(shift,'Без смены'),v,True)
    if not out:raise ValueError('Нет сопоставимых продаж.')
    header='Разрез|База|Период|Разница|В день до|В день после|В день, %|Вклад дней|Вклад чеков в день|Вклад среднего чека'
    return [table('Сравнение',header,out),table('Магазины и смены',header,sorted(features,key=lambda r:r[5]-r[4]))]

async def build(view,start,end,point='',previous_from='',previous_to='',observe_to='',minimum=0,checks=100,shifts=5,
                source='',weekday=-1,rate=None,weights='25,25,20,15,15',exclude=True,goal=38):
    if not 0<=goal<=100:raise ValueError('Целевая доля должна быть от 0 до 100%.')
    if bool(previous_from)!=bool(previous_to):raise ValueError('Укажите обе даты базы.')
    if view not in TITLES or weekday not in range(-1,7) or min(minimum,checks,shifts)<0 or rate is not None and not 0<=rate<=100:raise ValueError('Проверьте параметры отчёта.')
    if view=='abc':
        a,b=date.fromisoformat(start),date.fromisoformat(end)
        if not 0<=(b-a).days<366:raise ValueError('Укажите период ABC до 366 дней.')
    else:a,b=i.periods.period(start,end)
    pid=await i.periods.point_filter(point)
    closed=i.clock.closed(i.clock.now())
    prior,last=i.periods.period(previous_from,previous_to) if previous_from or previous_to else baseline(a,b,closed)
    limit={'cohort':90,'bonus':30,'action':28,'forecast':31}.get(view,0)
    stop=date.fromisoformat(observe_to) if observe_to else min(closed,b+limit*DAY)
    if last>=a or b>closed or not b<=stop<=min(closed,b+93*DAY):raise ValueError('Проверьте даты. Укажите два последовательных закрытых периода.')
    if view=='forecast':
        if (b+DAY).day!=1:raise ValueError('Нужен конец месяца обучения.')
        stop=min(stop,(b+DAY).replace(day=1)+DAY*(i.monthrange((b+DAY).year,(b+DAY).month)[1]-1))
    if observe_to and not limit:raise ValueError('Дата наблюдения не применяется в этом отчёте.')
    if view=='migration' and not pid:raise ValueError('Укажите магазин отправления.')
    if view=='vip' and pid:raise ValueError('VIP проверяются по всей сети. Выберите сеть.')
    if view=='sets':
        movements=await ledger.read_lines(a,b,pid)
        if not movements:raise ValueError('Нет записей по буквам за указанный период.')
        tabs=sets(movements)
    if view=='action':
        lines=await ledger.read_lines(date.min,b,pid)
        ledger.analyze(lines)
        first={int(k):v for k,v in i.campaign.timeline(lines)[0].items()}
    dual=view in ('migration','vip','switches','review')
    begin=prior if dual else a-28*DAY if view=='action' else a
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        names={r['point_id']:r['name'] for r in await conn.fetch('SELECT point_id,name FROM retail_stores WHERE point_id<>23109')}
        if pid and pid not in names:raise ValueError('Магазин не входит в розничную сеть.')
        scope=names[pid] if pid else 'Сеть без РЦ'
        if view in ('team','letters_rank','forecast','review'):
            pay=await conn.fetch(i.desk.detail.PAYMENTS,begin,stop,pid,None,None)
            if view in ('team','letters_rank'):
                staff=await conn.fetch("""SELECT point_id,seller_id,max(seller_name) seller,shift_type,count(*) n,sum(net_revenue) amount,sum(duration_hours) hours
                 FROM retail_employee_work_shifts WHERE business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR point_id=$3)
                 GROUP BY point_id,seller_id,shift_type""",a,b,pid)
        if view=='letters_rank':tabs=await letter_rank(conn,a,b,pid,{k:v for k,v in names.items() if not pid or k==pid},staff,pay)
        elif view=='forecast':
            tabs=forecast(pay,a,b,stop,names)+backtest(pay,a,b,stop,names)+[growth.model_choice(pay,a,b,names)]
        elif view=='signals':
            tabs=await growth.signals(conn,a,b,pid,names)
        elif view in growth.TITLES:
            records,catalog=await i.read(conn,a,b,None if view in growth.NETWORK else pid,True)
            if not records:raise ValueError('Нет покупок за выбранные даты.')
            if view in growth.CATALOG and not catalog:raise ValueError('Требуется каталог для определения розлива.')
            tabs=growth.calculate(view,records,a,b,names,pid,minimum,goal,source)
        elif view=='review':
            records,_=await i.read(conn,prior,b,pid,True)
            tabs=investigations(pay,records,a,b,prior,last,names)
        elif view=='hours':tabs=await hours(conn,a,b,pid,weekday)
        elif view=='finance':
            mix=tenders.Breakdown('store')
            async for r in conn.cursor(tenders.SQL,a,b,pid,None,'',prefetch=800):mix.feed(r)
            tabs=money_tables(mix,rate)
            payments=i.payment(await conn.fetch(i.desk.detail.PAYMENTS,a,b,pid,None,None))
            totals=tabs[0]['rows'][0]
            tabs.insert(0,table('Сверка','Платежи, ₽|Наличные и банк|Остальные способы|Разница с платежами|Возвраты|Разница возвратов',
                 [[payments['revenue'],sum(totals[2:4]),sum(totals[4:7]),payments['revenue']-totals[1],payments['returns'],payments['returns']-tabs[1]['rows'][0][1]]]))
        elif view=='abc' and (b-a).days>=92:
            # Collapse receipts by business day in SQL before computing monthly/weekly quantities.
            mapping=(await i.desk.catalog.read_catalog(conn) or {}).get('mapping',{})
            daily={}
            sql='''SELECT s.business_date,i.product_uuid,i.product_id,i.unit_name,max(i.name) name,
                 sum(i.quantity) quantity,sum(i.total_price) total_price
                 FROM retail_sales s JOIN retail_sale_items i USING(point_id,sale_id)
                 WHERE NOT s.deleted AND NOT s.is_return AND NOT i.is_return AND NOT i.refused
                 AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)
                 GROUP BY 1,2,3,4 ORDER BY 1,2,3,4'''
            async for x in conn.cursor(sql,a,b,pid,prefetch=1000):
                d=x['business_date']
                if d not in daily:daily[d]=i.Sale(pid,0,d,None,D(0))
                daily[d].items.append((*i.ci.product(x,mapping),x['unit_name'],x['quantity'],x['total_price']))
            if not daily:raise ValueError('Нет товарных строк за период.')
            tabs=classify(list(daily.values()),a,b)
        elif view!='sets':
            rows,catalog=await i.read(conn,begin,stop,None if view in ('migration','cohort') else pid,view not in ('bonus','cohort'))
            if not any(a<=x.day<=b for x in rows):raise ValueError('Нет покупок за выбранные даты.')
            if view in ('switches','team') and not catalog:raise ValueError('Требуется каталог.')
            if view in ('vip','migration','switches'):
                old=[x for x in rows if x.day<=last];new=[x for x in rows if a<=x.day<=b]
                if not old or not new:raise ValueError('В одном из периодов нет записей.')
                if view=='switches':tabs=switches(old,new)
                else:tabs=movement(old,new,pid,names,minimum,b,(last.year-prior.year)*12+last.month-prior.month+1,view=='vip')
            if view in ('cohort','habits'):
                first={r['customer_id']:r['d'] for r in await conn.fetch("""SELECT customer_id,min(business_date) d FROM retail_sales
                 WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL AND business_date<=$1 GROUP BY customer_id""",b)}
                if view=='habits':tabs=segments(rows,a,b,first,minimum or 4)
                else:tabs=cohort(rows,first,a,b,min(stop,max(x.day for x in rows)),names,pid)
            if view=='rfm':tabs=rfm(rows,b,names)
            if view=='abc':tabs=classify(rows,a,b)
            if view=='pairs':tabs=paired(rows,source,exclude)
            if view=='team':tabs=ranking(rows,names,staff,pay,checks,shifts,weights)
            if view=='bonus':tabs=bonus(rows,a,b,min(stop,max(x.day for x in rows)))
            if view=='action':tabs=promo(rows,first,a,b,stop)
    title=f'{TITLES[view]} · {scope} · {a:%d.%m.%Y}–{b:%d.%m.%Y}'
    if dual:title+=f' · база {prior:%d.%m.%Y}–{last:%d.%m.%Y}'
    if view=='hours' and weekday>=0:title+=' · '+'Пн Вт Ср Чт Пт Сб Вс'.split()[weekday]
    if view=='hours':title+=' · час по местному времени, день недели по бизнес-дате'
    if view=='forecast':title+=f' · прогноз на {b+DAY:%m.%Y} · модель по истории'
    if view=='pricing' and source:title+=' · '+source.strip()[:140]
    if view=='upsell':title+=f' · цель {goal:g}%'
    from app.services.report_check import verify
    doc=dict(title=title,tables=tabs,view=view)
    verify(doc)
    if doc.get('warning'):doc['title']+=' · Проверить расхождения'
    return doc

def backtest(pay,a,b,end,names):
    from statistics import median
    models=[];daily=[]
    for p,v in i.group(pay,lambda r:r['point_id']).items():
        byday=defaultdict(Counter)
        for r in v:
            byday[r['business_date']].update(amount=r['revenue'],checks=r['checks'])
        history=i.group(sorted(d for d in byday if a<=d<=b),lambda d:d.weekday())
        if len(history)<7:continue
        first=b+DAY
        counters=defaultdict(list)
        for j in range(i.monthrange(first.year,first.month)[1]):
            day=first+j*DAY
            past=history[day.weekday()]
            amounts=[D(byday[d]['amount']) for d in past]
            checks=mean([D(byday[d]['checks']) for d in past])
            actual=byday[day]['amount'] if day<=end and day in byday else None
            values=(mean(amounts),mean(amounts[-4:]),median(amounts))
            for label,x in zip(('Среднее','Последние 4','Медиана'),values):
                counters[label].append((x,actual))
            daily.append([names[p],str(day),round(values[0],2),round(checks,2),ratio(values[0],checks),
                round(min(values),2),round(max(values),2),actual,round(actual-values[0],2) if actual is not None else None])
        for label,data in counters.items():
            e=[abs(D(y)-x)/D(y) for x,y in data if y and y>0]
            models.append([names[p],label,round(sum(x for x,y in data),2),len(e),round(100*mean(e),2) if e else None])
    return [table('Сравнение моделей','Точка|Метод по дню недели|Месяц, ₽|Дней для MAPE|MAPE, %',models),
        table('Дневной прогноз','Магазин|Дата|Среднее, ₽|Чеки|Средний чек|Мин. моделей|Макс. моделей|Факт|Разница, ₽',daily)]

def rfm(rows,b,names):
    results=[]
    for k,v in clients(rows).items():
        v.sort(key=lambda x:x.day)
        age=(b-v[-1].day).days
        avg=gap(v)
        status='Разовый' if len(v)==1 else 'Перерыв' if age>=30 else 'Реже обычного' if avg and age>2*avg else 'Активен'
        results.append([str(k),v[-1].buyer,age,days(v),len(v),amount(v),ratio(amount(v),len(v)),avg,status,
            choices(Counter(names[x.point] for x in v),1),choices(Counter(it[1] for x in v for it in x.items))])
    dist=Counter(r[8] for r in results)
    return [table('Сегменты за период','Группа|Клиенты',dist.most_common()),
        table('Клиенты','ID|Имя|Дней без визита|Дней визитов|Покупок|Сумма за период|Средняя покупка|Интервал|Сегмент|Частая точка|Частые товары',sorted(results,key=lambda r:-r[5]))]

def investigations(pay,rows,a,b,prior,last,names):
    tables=review(pay,a,b,prior,last,names)
    old=[x for x in rows if x.day<=last]
    now=[x for x in rows if x.day>=a]
    if not old or not now:raise ValueError('Для сравнения нужны продажи обоих периодов.')
    # Missing groups contribute integer zero. Keep both daily averages in Decimal.
    base_days=D((last-prior).days+1)
    current_days=D((b-a).days+1)
    def comparison(k,l,r):
        return [k,l,r,r-l,round(r/current_days-l/base_days,2)]
    def delta(key):
        base=i.group(old,key);after=i.group(now,key)
        data=[]
        for k in base.keys()|after.keys():
            l=amount(base[k]);r=amount(after[k])
            data.append(comparison(k,l,r))
        return sorted(data,key=lambda x:x[4])
    def category(items):
        totals=Counter()
        for x in items:
            for key,name,cat,u,q,v in x.items:totals[cat or 'Без группы']+=v
        return totals
    l=category(old);r=category(now)
    customers=clients(old);after=clients(now)
    lost=customers.keys()-after.keys()
    # A single filtered shop is not its own network benchmark.
    paid=[x for x in pay if a<=x['business_date']<=b]
    comparable={x.point for x in now} & {r['point_id'] for r in paid if r['checks']}
    opportunities=i.potential(now,paid,names)['rows'] if len(comparable)>1 else []
    staff={(x.point,x.seller):x.name for x in rows if x.name}
    tables.extend([table('Клиенты','В базе|Вернулись|Без покупок|Расходы отсутствующих в базе|Только в периоде',
        [[len(customers),len(customers.keys()&after.keys()),len(lost),sum(amount(customers[k]) for k in lost),len(after.keys()-customers.keys())]]),
        table('Сценарии без сложения','Точка|Средний чек|Допродажи, %|До чека сети|До доли сети|Максимум, ₽',
            [[x['store'],x['average'],x['snack_pct'],x['check_gap'],x['snack'],x['additional']] for x in opportunities]),
        table('Категории','Категория|В базе|Сейчас|Разница, ₽|Разница в день',sorted(
            [comparison(k,l[k],r[k]) for k in l.keys()|r.keys()],key=lambda z:z[4])),
        table('Продавцы','Точка и учётка|В базе|Сейчас|Разница, ₽|Разница в календарный день',
              delta(lambda x:names[x.point]+' · '+staff.get((x.point,x.seller),'Без имени')+' · '+str(x.seller or '—')))])
    return [tab for tab in tables if tab['title']!='Сценарии без сложения' or opportunities]
