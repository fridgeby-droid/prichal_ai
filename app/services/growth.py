"""Local, read-only analytics. All amounts are denominated in rubles."""
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_CEILING
from statistics import median
from datetime import timedelta
from app.services import insights as i
from app.services.control import ratio
from app.services.report_math import table, clients, choices, amount, pct

from app.services.report_catalog import GROWTH as TITLES

NETWORK={'reach','peers'}
CATALOG={'varieties','upsell','peers','coaching'}
LITRES={'л','литр','литра','литров','лтр','l'}
DAY=timedelta(days=1)


def cadence(rows,b,names,minimum):
    threshold=max(3,minimum or 4)
    details=[]
    returning=[]
    for cid,visits in clients(rows).items():
        dates=sorted({v.day for v in visits})
        gaps=[(d-e).days for e,d in zip(dates,dates[1:])]
        latest=max(visits,key=lambda x:(x.day,x.id,x.point))
        for prev,day,gap in zip(dates,dates[1:],gaps):
            if gap>=30:
                purchases=[x for x in visits if x.day>=day]
                returning.append([str(cid),latest.buyer,str(prev),str(day),gap,len(purchases),
                                  len({v.day for v in purchases}),amount(purchases)])
        if len(dates)<threshold:continue
        typical=median(gaps)
        elapsed=(b-dates[-1]).days
        due=dates[-1]+timedelta(days=int(D(str(typical)).to_integral_value(rounding=ROUND_CEILING)))
        delay=(b-due).days
        level='Два интервала и более' if elapsed>=2*typical else 'Задержка' if delay>0 else 'В пределах ритма'
        stores=Counter(v.point for v in visits)
        main=min(stores,key=lambda p:(-stores[p],p))
        goods=Counter()
        for x in visits:
            goods.update({item[1] for item in x.items})
        details.append([str(cid),latest.buyer,level,len(dates),typical,str(dates[-1]),str(due),max(0,delay),
                        len(visits),amount(visits),ratio(amount(visits),len(visits)),names[main],choices(goods)])
    details.sort(key=lambda r:(-r[9],-r[7],r[0]))
    late=[r for r in details if r[7]>0]
    return [table('Ритм клиентов','Дней визитов от|С ID|Прошли порог|Задержка|Из них от двух интервалов|Сумма покупок опоздавших, ₽',
                  [[threshold,len(clients(rows)),len(details),len(late),sum(r[2].startswith('Два') for r in late),sum(r[9] for r in late)]]),
            table('Задержка','ID|Имя|Ритм|Дней визитов|Медиана, дн.|Последний день|Ожидали|Дней сверх срока|Покупок|За период, ₽|Средняя покупка, ₽|Частая точка|Частые товары',late),
            table('Все с историей','ID|Имя|Ритм|Дней визитов|Медиана, дн.|Последний день|Ожидали|Дней сверх срока|Покупок|За период, ₽|Средняя покупка, ₽|Частая точка|Частые товары',details),
            table('Вернулись после 30 дней','ID|Имя|Предыдущий день|Вернулись|Перерыв|Покупок с возврата|Дней с покупками|Сумма с возврата, ₽',sorted(returning,key=lambda r:r[3],reverse=True))]


def varieties(rows,a,b):
    liters=defaultdict(Counter)
    titles={}
    revenue=Counter()
    buyers=defaultdict(lambda:defaultdict(set))
    sizes=Counter()
    purchases=Counter()
    snack=Counter()
    unknown_units=0
    for x in rows:
        basket=Counter()
        for key,name,cat,u,q,v in x.items:
            if 'розлив' not in cat.casefold():continue
            if (u or '').casefold().strip('. ') not in LITRES or q is None or q<=0:
                unknown_units+=1
                continue
            code=key or 'название:'+name
            titles[code]=name
            basket[code]+=q
            revenue[code]+=v
            liters[code][x.day]+=q
            if x.customer is not None:buyers[code][x.customer].add(x.day)
        if not basket:continue
        sizes[sum(basket.values())]+=1
        purchases.update(basket.keys())
        if x.basket()[1]:snack.update(basket.keys())
    if not sizes:raise ValueError('За выбранные даты нет розлива с количеством в литрах.')
    horizon=(b-a).days+1
    recorded={x.day for x in rows}
    full=len(recorded)==horizon
    hits=[]
    weeks=[]
    repeats=[]
    for code,dates in liters.items():
        q=sum(dates.values())
        hits.append([titles[code],q,len(dates),ratio(q,horizon) if full else None,ratio(q,len(dates)),
                     purchases[code],ratio(q,purchases[code]),revenue[code],ratio(revenue[code],q),
                     pct(snack[code],purchases[code]),len(buyers[code]),code])
        groups=i.group(recorded,lambda d:d.weekday())
        weeks.append([titles[code],*[ratio(sum(dates[d] for d in groups[j]),len(groups[j])) for j in range(7)],code])
        cohorts=[]
        for days in (7,14,30):
            eligible=again=0
            for visits in buyers[code].values():
                start=min(visits)
                if start+days*DAY>b:continue
                if not full and any(start+j*DAY not in recorded for j in range(1,days+1)):continue
                eligible+=1
                again+=any(start<d<=start+days*DAY for d in visits)
            cohorts.extend([eligible,again,pct(again,eligible)])
        repeats.append([titles[code],*cohorts,code])
    total=sum(sizes.values())
    volume=sum(k*v for k,v in sizes.items())
    return [table('Итого розлив','Литров|Покупок|Л на покупку|Сортов|Дней с покупками|Дней периода|Строк вне расчёта',
              [[volume,total,ratio(volume,total),len(hits),len(recorded),horizon,unknown_units]]),
            table('Скорость продаж','Сорт|Литров|Активных дней|Л за календ. день|Л за активный день|Покупок|Л на покупку|Сумма строк, ₽|Цена за л|С закуской, %|Клиентов с ID|Код',
                  sorted(hits,key=lambda r:(-r[1],r[0]))),
            table('Объём покупки','Л на покупку|Покупок|Доля, %',[[q,n,pct(n,total)] for q,n in sizes.most_common()]),
            table('Повтор того же сорта',['Сорт']+[f'{n} дн. · {label}' for n in (7,14,30) for label in ('Доступно','Повтор','Доля, %')]+['Код'],
                  sorted(repeats,key=lambda r:(-r[1],r[0]))),
            table('Л на день с данными','Сорт|Пн|Вт|Ср|Чт|Пт|Сб|Вс|Код',sorted(weeks))]


def upsell(rows,names,goal):
    data=[]
    for point,visits in i.group(rows,lambda x:x.point).items():
        s=i.summary(visits)
        n,h=s['draft'],s['with_snack']
        if not n:continue
        needed=max(0,int((D(str(goal))*n/100).to_integral_value(rounding=ROUND_CEILING))-h)
        avg=s['average_snack']
        estimate=round(D(str(avg))*needed,2) if avg is not None else None if needed else 0
        data.append([names[point],n,h,pct(h,n),goal,needed,n-h,ratio(needed,len({x.day for x in visits})),avg,estimate])
    if not data:raise ValueError('Нет покупок розлива для расчёта цели.')
    return [table('Сценарий по магазинам','Магазин|Розлив|С закуской|Доля, %|Цель, %|Добавить покупок|Без закуски|Добавить в день с данными|Закуска, ₽|Сценарий, ₽',
                  sorted(data,key=lambda r:(-r[5],r[0])))]


def peers(rows,names,pid):
    stats={}
    for p,v in i.group(rows,lambda x:x.point).items():
        s=i.summary(v)
        n=len(v)
        days=len({x.day for x in v})
        stats[p]=(days,n,ratio(n,days),s['average'],pct(s['draft'],n),
                  pct(sum(x.shift=='NIGHT' for x in v),n),s['snack_pct'])
    out=[]
    for p,left in stats.items():
        if pid and p!=pid:continue
        matches=[]
        for q,right in stats.items():
            if p==q:continue
            def dist(x,y):return abs(x-y)/max(abs(x),abs(y),1)
            gap=sum(dist(x,y) for x,y in zip(left[2:4],right[2:4]))+sum(abs(x-y)/100 for x,y in zip(left[4:6],right[4:6]))
            matches.append([names[p],names[q],round(100-gap*25,2),*left,*right])
        out.extend(sorted(matches,key=lambda r:(-r[2],r[1]))[:3])
    if not out:raise ValueError('Нужны хотя бы две точки с покупками.')
    labels=['Дней','Покупок','Покупок в день','Средняя покупка, ₽','Розлив, %','Ночь, %','Допродажи, %']
    return [table('Близкие по показателям',['Магазин','Сравнить с','Сходство из 100',*labels,*['Вторая · '+x for x in labels]],sorted(out,key=lambda r:(r[0],-r[2])))]


def items(rows):
    result={}
    for x in rows:
        counted=set()
        for key,name,cat,u,q,v in x.items:
            if not key or not u or q is None or q<=0:continue
            k=key,u.strip().casefold()
            rec=result.setdefault(k,{'name':name,'cat':cat,'stores':defaultdict(Counter)})
            rec['stores'][x.point].update(q=q,value=v,n=int(k not in counted))
            counted.add(k)
    return result


def reach(rows,names,pid):
    out=[]
    shops={x.point for x in rows}
    if len(shops)<2:raise ValueError('Для сравнения ассортимента нужны продажи минимум двух магазинов.')
    for (code,unit),row in items(rows).items():
        places=row['stores']
        if len(places)<2:continue
        n=sum(x['n'] for x in places.values())
        if n<10:continue
        absent=sorted(names[p] for p in shops-places.keys() if not pid or p==pid)
        if absent:
            out.append([row['name'],unit,len(places),n,sum(x['value'] for x in places.values()),
                        ', '.join(absent),row['cat'],code])
    return [table('Охват','Магазинов с продажами|Кандидатов|Мин. магазинов|Мин. покупок',[[len(shops),len(out),2,10]]),
            table('Проверить ассортимент','Товар|Ед.|Точек с товаром|Покупок в сети|Сумма строк, ₽|Нет записей|Категория|Код',
                  sorted(out,key=lambda r:(-r[3],-r[2],r[0])))]


def pricing(rows,names,source):
    out=[]
    models=[]
    for (code,unit),row in items(rows).items():
        if source and row['name'].casefold().replace('ё','е')!=source.strip().casefold().replace('ё','е'):continue
        locations=row['stores']
        quantity=sum(v['q'] for v in locations.values())
        total=sum(v['value'] for v in locations.values())
        avg=total/quantity
        for point,v in locations.items():
            price=v['value']/v['q']
            deviation=pct(price-avg,avg) if len(locations)>1 else None
            out.append([row['name'],unit,names[point],v['n'],v['q'],v['value'],round(price,2),round(avg,2),deviation,code])
        if avg>0:
            models.append([row['name'],unit,quantity,total,round(avg,2),
                           *[round(total*j/100,2) for j in (3,5,10)],code])
    if not out:raise ValueError('Товар с единицей измерения и кодом не найден. Проверьте точное название.')
    return [table('Цена при прежнем объёме','Товар|Ед.|Объём|Сумма строк, ₽|Средняя цена|При +3%, прирост ₽|При +5%, прирост ₽|При +10%, прирост ₽|Код',
                  sorted(models,key=lambda r:-r[3])),
            table('Фактическая цена','Товар|Ед.|Магазин|Покупок|Объём|Сумма строк, ₽|Цена|Средняя по выборке|Разница, %|Код',
                  sorted(out,key=lambda r:(-abs(r[8] or 0),-r[3],r[0])))]


def coaching(rows,names):
    sellers=defaultdict(Counter)
    weeks=defaultdict(Counter)
    teams=defaultdict(Counter)
    account={}
    for x in rows:
        if not x.seller:continue
        group=x.point,x.shift
        k=(*group,x.seller)
        account[k]=x.name or str(x.seller)
        draft,attached,_,_=x.basket()
        monday=x.day-x.day.weekday()*DAY
        for counts in (sellers[k],teams[group],weeks[monday,k]):
            counts.update(n=1,total=x.amount,draft=int(draft),hits=int(attached),lines=len(x.items))
    detail=[]
    weekly=[]
    for k,s in sellers.items():
        p,shift,sid=k
        team=teams[p,shift]
        other=team['draft']-s['draft']
        baseline=pct(team['hits']-s['hits'],other) if other>=20 else None
        rate=pct(s['hits'],s['draft'])
        gap=round(rate-baseline,2) if baseline is not None and s['draft']>=20 else None
        name={'NIGHT':'Ночная','DAY':'Дневная'}.get(shift,'Без смены')
        detail.append([names[p],name,account[k],s['n'],ratio(s['total'],s['n']),ratio(s['lines'],s['n']),
                       s['draft'],s['hits'],rate,other,baseline,gap,str(sid)])
    for (week,k),s in sorted(weeks.items(),key=lambda z:(z[0][0],str(z[0][1]))):
        p,shift,sid=k
        weekly.append([str(week),names[p],{'NIGHT':'Ночная','DAY':'Дневная'}.get(shift,'Без смены'),
                       account[k],s['n'],ratio(s['total'],s['n']),s['draft'],s['hits'],pct(s['hits'],s['draft']),str(sid)])
    if not detail:raise ValueError('Нет покупок с учёткой продавца.')
    return [table('Учётки и коллеги','Магазин|Смена|Учётка|Покупок|Средняя покупка, ₽|Наполняемость|Розлив|С закуской|Доля, %|Розлив коллег|Коллеги, %|Разница, п.п.|ID',
                  sorted(detail,key=lambda r:(r[11] is None,r[11] or 0,r[0],r[2]))),
            table('Динамика по неделям','Начало недели|Магазин|Смена|Учётка|Покупок|Средняя покупка, ₽|Розлив|С закуской|Доля, %|ID',weekly)]


async def signals(conn,a,b,pid,names):
    from app.services.bonus_identity import BONUS_CURRENT
    records=await conn.fetch(f"""SELECT s.point_id,s.sale_id,s.business_date,s.sale_datetime,s.is_return,
          s.seller_id,s.seller_name,s.total_price,s.total_discount,
          CASE WHEN s.customer_id IS NOT NULL AND b.status='OK' AND {BONUS_CURRENT}
            THEN CASE WHEN b.response->>'cardId' ~ '^[1-9][0-9]*$' THEN 'c'||(b.response->>'cardId')
                      WHEN b.response->>'personalCardId' ~ '^[1-9][0-9]*$' THEN 'p'||(b.response->>'personalCardId') END
          END AS card_ref
          FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
          WHERE NOT s.deleted AND s.business_date BETWEEN $1 AND $2
            AND ($3::bigint IS NULL OR s.point_id=$3) ORDER BY s.business_date,s.sale_datetime,s.point_id,s.sale_id""",a,b,pid)
    return find_signals(records,names)


def find_signals(records,names):
    if not records:raise ValueError('Нет операций за выбранные даты.')
    cards=defaultdict(list)
    amounts=defaultdict(list)
    flags=[]
    def note(reason,group):
        x=group[0]
        flags.append([str(x['business_date']),reason,', '.join(sorted({names[y['point_id']] for y in group})),
                      len(group),sum(abs(y['total_price']) for y in group),
                      ', '.join(sorted({y['seller_name'] or 'Без имени' for y in group})),
                      ', '.join(f"{y['point_id']}/{y['sale_id']}" for y in group[:30])])
    for x in records:
        if x['is_return']:
            if abs(x['total_price'])>=1000:note('Возврат от 1 000 ₽',[x])
            continue
        if x['card_ref']:cards[x['business_date'],x['card_ref']].append(x)
        if x['seller_id'] and x['sale_datetime'] and x['total_price']>0:
            amounts[x['point_id'],x['seller_id'],x['business_date'],x['total_price']].append(x)
        discount=x['total_discount']
        if discount>0 and x['total_price']>=0 and 100*discount>=30*(discount+x['total_price']):
            note('Скидка от 30%',[x])
    for group in cards.values():
        if len(group)>=4 and len({x['seller_id'] for x in group if x['seller_id']})>=2:
            note('Одна карта у разных учёток за день',group)
    for group in amounts.values():
        pos=0
        while pos+2<len(group):
            end=pos+1
            while end<len(group) and group[end]['sale_datetime']-group[pos]['sale_datetime']<=timedelta(minutes=10):
                end+=1
            if end-pos>=3:
                note('Одинаковые суммы за 10 минут',group[pos:end])
                pos=end
            else:pos+=1
    counts=Counter(r[1] for r in flags)
    return [table('Контроль','Проверено продаж и возвратов|Групп сигналов|Операций с картой',
                  [[len(records),len(flags),sum(map(len,cards.values()))]]),
            table('Причины проверки','Признак|Групп',counts.most_common()),
            table('Проверить операции','Дата|Признак|Магазины|Операций|Сумма по модулю, ₽|Учётки|Первые 30 пар точка и продажа',
                  sorted(flags,key=lambda r:(-r[4],r[0])))]


def model_choice(pay,a,b,names):
    """Validate on pre-forecast dates only. Fit again through the end of training."""
    output=[]
    first=b+DAY
    length=i.monthrange(first.year,first.month)[1]
    methods=['Среднее','Последние 4','Медиана']
    def predict(values):
        return [sum(values)/len(values),sum(values[-4:])/len(values[-4:]),median(values)]
    for p,v in i.group(pay,lambda x:x['point_id']).items():
        amounts=Counter()
        for x in v:
            if a<=x['business_date']<=b:
                amounts[x['business_date']]+=D(x['revenue'])
        history=defaultdict(list)
        errors=[D(0)]*3
        used=0
        for day in sorted(amounts):
            sample=history[day.weekday()]
            actual=amounts[day]
            if day>b-28*DAY and len(sample)>=4 and actual>0:
                used+=1
                for j,estimated in enumerate(predict(sample)):
                    errors[j]+=abs(actual-estimated)/actual
            sample.append(actual)
        if used<14 or any(len(history[j])<4 for j in range(7)):
            output.append([names[p],used,None,None,None,'Мало истории',None])
            continue
        winner=min(range(3),key=errors.__getitem__)
        future=sum(predict(history[(first+j*DAY).weekday()])[winner] for j in range(length))
        output.append([names[p],used,*[round(x*100/used,2) for x in errors],methods[winner],round(future,2)])
    return table('Выбор по прошлым датам','Точка|Дней проверки|Среднее MAPE, %|Последние 4 MAPE, %|Медиана MAPE, %|Выбран метод|Прогноз месяца, ₽',sorted(output))


def calculate(view,rows,a,b,names,pid,minimum,goal,source):
    if pid and not any(x.point==pid for x in rows):
        raise ValueError('В выбранном магазине нет покупок для сравнения.')
    if view=='cadence':return cadence(rows,b,names,minimum)
    if view=='varieties':return varieties(rows,a,b)
    if view=='pricing':return pricing(rows,names,source)
    if view=='peers':return peers(rows,names,pid)
    if view=='reach':return reach(rows,names,pid)
    if view=='upsell':return upsell(rows,names,goal)
    if view=='coaching':return coaching(rows,names)
    raise ValueError('Неизвестный отчёт.')
