"""Private events, campaigns and monthly plans. One namespace per Telegram user."""
from collections import Counter,defaultdict
from datetime import date,timedelta
from decimal import Decimal as D,ROUND_CEILING
from calendar import monthrange
from statistics import median
from uuid import uuid4
from app.db.database import pool
from app.services import personal_followups as p,period_reports as periods,control as c,tenders,weekday_forecast as wf

DAY=timedelta(days=1)


async def records(uid):
    async with pool().acquire() as conn:
        raw=await conn.fetchval('SELECT value FROM app_meta WHERE key=$1',p.PREFIX+str(uid))
    return list((p.decode(raw) or {}).get('strategy',{}).values()) if raw else []


async def configure(uid,op,kind,name,start,end,point,products,value,key):
    if op=='list':return await records(uid)
    if op=='save':
        if kind not in ('event','campaign','target','fee') or not name.strip() or len(name)>220:
            raise ValueError('Проверьте тип и название')
        await periods.point_filter(point)
        a=date.fromisoformat(start)
        b=date.fromisoformat(end) if end else None
        if b and b<a:raise ValueError('Проверьте даты')
        if kind=='campaign' and (not b or (b-a).days>=92 or not products or len(products)>1000
                                or not all(s.strip() for s in products.split('|'))):
            raise ValueError('Нужны даты до 92 дней и точные названия или ключи товаров через |')
        if kind=='target':
            if not 0<value<=1e12:raise ValueError('Проверьте сумму цели')
            a=a.replace(day=1);b=a.replace(day=monthrange(a.year,a.month)[1])
        if kind=='fee' and not 0<=value<=100:raise ValueError('Ставка от 0 до 100%')
        row=dict(kind=kind,name=name.strip(),start=str(a),end=str(b) if b else '',point=point,
                 products=products if kind=='campaign' else '',value=value if kind in ('target','fee') else 0)
    def apply(state):
        items=state.setdefault('strategy',{})
        if op=='delete':
            if key not in items:raise ValueError('Проверьте ID')
            return dict(deleted=items.pop(key)['id'])
        if op!='save':raise ValueError('Неизвестное действие')
        if key and items.get(key,{}).get('kind')!=kind:raise ValueError('Проверьте ID записи')
        for old in items.values():
            if old['id']==key:continue
            if dict(row,id=old['id'])==old:return old
            if (old['point']==point and old['kind']==kind and kind in ('fee','target')
                and (not old['end'] or str(a)<=old['end']) and (not b or old['start']<=str(b))):
                raise ValueError('Пересечение периодов. Измените запись по ID.')
        if not key and len(items)>=100:raise ValueError('Максимум 100 записей')
        ident=key or uuid4().hex[:12]
        items[ident]=dict(row,id=ident)
        return items[ident]
    return await p.edit(uid,apply)


def setting(items,kind,point,day):
    valid=[v for v in items if v['kind']==kind and v['point'] in ('',str(point)) and
           v['start']<=str(day) and (not v['end'] or v['end']>=str(day))]
    return max(valid,key=lambda v:bool(v['point']))['value'] if valid else None


def allocate(amount,weights):
    """Largest remainders, total preserved to a kopeck."""
    total=sum(weights.values())
    if not total:return {}
    exact={k:D(str(amount))*100*D(v)/total for k,v in weights.items()}
    result={k:int(v) for k,v in exact.items()}
    for k in sorted(weights,key=lambda k:exact[k]-result[k],reverse=True)[:int(round(D(str(amount))*100))-sum(result.values())]:
        result[k]+=1
    return {k:D(v)/100 for k,v in result.items()}


def targets(rows,names,asof,target,check_target=0):
    first=asof.replace(day=1);end=first.replace(day=monthrange(first.year,first.month)[1])
    stats=defaultdict(Counter);observed=defaultdict(set);actual=Counter();checks=Counter()
    for r in rows:
        k=r['point_id'];day=r['business_date'];s=r['shift_type']
        if k not in names or day>asof:continue
        if day>=first:actual[k]+=r['revenue'];checks[k]+=r['checks']
        if s in ('DAY','NIGHT') and day>asof-56*DAY:
            stats[k,day.weekday(),s].update(n=1,amount=r['revenue'],checks=r['checks'])
        if day>=first:observed[k].add(day)
    weights={};predicted={}
    for k in names:
        for i in range(end.day):
            day=first+i*DAY
            for s in ('DAY','NIGHT'):
                r=stats[k,day.weekday(),s]
                if r['n']>=2:
                    weights[k,day,s]=r['amount']/r['n']
                    predicted[k,day,s]=D(r['checks'])/r['n']
    incomplete=[names[k] for k in names if len(observed[k])!=asof.day or
                any((k,i,s) not in stats or stats[k,i,s]['n']<2 for i in range(7) for s in ('DAY','NIGHT'))]
    if incomplete or not sum(weights.values()):return dict(status='INSUFFICIENT_HISTORY',stores=incomplete)
    plan=allocate(target,weights)
    remaining=max(0,D(str(target))-sum(actual.values()))
    revised=allocate(remaining,{k:v for k,v in weights.items() if k[1]>asof})
    if asof<end and not revised:return dict(status='INSUFFICIENT_HISTORY',stores=list(names.values()))
    stores=[];calendar=defaultdict(Counter)
    for (k,day,s),v in plan.items():
        calendar[day][s]+=v
        if day>asof:calendar[day]['required_'+s]+=revised.get((k,day,s),0)
    for k in names:
        planned=sum(v for (pid,day,s),v in plan.items() if pid==k and day<=asof)
        due=sum(v for (pid,day,s),v in revised.items() if pid==k)
        n=sum(v for (pid,day,s),v in predicted.items() if pid==k and day>asof)
        avg=D(str(check_target)) if check_target else actual[k]/checks[k] if checks[k] else None
        stores.append(dict(point_id=str(k),store=names[k],actual=actual[k],planned_to_date=planned,
            gap=actual[k]-planned,month_target=sum(v for (pid,day,s),v in plan.items() if pid==k),
            remaining_target=due if revised else None,required_average=round(due/n,2) if n else None,
            required_checks=int((due/avg).to_integral_value(rounding=ROUND_CEILING)) if avg and revised else None,
            daily_required=round(due/(end-asof).days,2) if revised else None,
            **{s:sum(v for (pid,day,sh),v in revised.items() if pid==k and s==sh) for s in ('DAY','NIGHT')}))
    return dict(target=target,actual=sum(actual.values()),remaining=remaining,stores=stores,
                gap=sum(s['gap'] for s in stores),days=[dict(day=k,**v) for k,v in sorted(calendar.items())],
                basis='Веса по магазину, дню недели и смене за 8 недель. Необходимый чек при ожидаемом числе платежей. '
                      'Необходимые платежи при заданном или текущем среднем чеке. Альтернативные сценарии.')


async def plan(uid,b,pid,target,average):
    if b>p.closed(p.now()):raise ValueError('Выберите закрытый день')
    if not target:
        target=setting([x for x in await records(uid) if x['point']==str(pid or '')],'target',pid,b)
    if not target:raise ValueError('Укажите цель на месяц или сохраните её')
    names={int(r['point_id']):r['name'] for r in (await periods.stores())['stores'] if not pid or int(r['point_id'])==pid}
    async with pool().acquire() as conn:
        rows=await conn.fetch(periods.PAYMENTS_SQL,b-55*DAY,b,pid)
    return targets(rows,names,b,target,average)


async def finance(uid,a,b,pid,rate):
    settings=await records(uid)
    days=defaultdict(Counter);stores=defaultdict(Counter);clients=defaultdict(Counter)
    charges=D(0);unpriced=D(0);bad=0;mix=tenders.Breakdown('store')
    async with pool().acquire() as conn,conn.transaction(readonly=True):
        async for r in conn.cursor(tenders.SQL,a-55*DAY,b,pid,None,'',prefetch=1000):
            day=r['business_date'];parts=tenders.parts(r)
            if not r['is_return']:
                days[day].update(parts)
                if day<a:continue
                stores[r['store']].update(parts)
                if r['customer_id']:
                    user=clients[r['customer_id']]
                    user.update(parts);user.setdefault('dates',set()).add(day)
                fee=rate if rate>=0 else setting(settings,'fee',r['point_id'],day)
                if fee is None:unpriced+=parts['bank']
                else:charges+=parts['bank']*D(str(fee))/100
                bad+=parts['unresolved_rows']
            if day>=a:mix.feed(r)
    def row(k,r):
        return dict(label=k,cash=r['cash'],bank=r['bank'],cash_pct=c.ratio(r['cash'],r['total'],100),
                    bank_pct=c.ratio(r['bank'],r['total'],100),unknown=r['unknown'])
    trends=[];months=defaultdict(Counter)
    for day in sorted(days):
        if day<a:continue
        x=row(day,days[day]);months[day.strftime('%Y-%m')].update(days[day])
        refs=[c.ratio(v['cash'],v['total'],100) for d,v in days.items()
              if d<day and d>=day-56*DAY and d.weekday()==day.weekday() and v['total'] and not v['unknown']]
        if len(refs)>=3 and x['cash_pct'] is not None and not x['unknown']:
            x['change_pp']=round(x['cash_pct']-median(refs),2)
        trends.append(x)
    prefs=Counter('неизвестно' if v['unknown'] or not v['bank']+v['cash'] else
                  'наличные' if v['cash']>v['bank'] else 'банк' if v['bank']>v['cash'] else 'поровну'
                  for v in clients.values() if len(v['dates'])>=3)
    estimate=wf.project({d:r['cash'] for d,r in days.items() if not r['unknown']},b,b+7*DAY)
    return dict(payment_details=mix.report()['groups'],payments=mix.report()['total'],days=trends,months=[row(k,v) for k,v in months.items()],
                stores=[row(k,v) for k,v in stores.items()],regular_preferences=prefs,
                fee_estimate=round(charges,2) if not unpriced and not bad and trends else None,
                bank_without_rate=unpriced,known_fee_part=round(charges,2),next_7_days_cash=round(estimate,2) if estimate is not None and trends else None,
                spikes=[x for x in trends if abs(x.get('change_pp',0))>=15],
                note='Ставка на валовую банковскую сумму без возмещения комиссий. Постоянные от 3 дней покупок. '
                     'Сигнал от 15 п.п. к медиане того же дня недели. Прогноз валовых наличных по 8 неделям.')

PROMO="""WITH receipts AS (
SELECT s.point_id,s.sale_id,s.business_date,s.customer_id,s.total_price,
 bool_or(lower(replace(i.name,'ё','е'))=ANY($4::text[]) OR 'id:'||i.product_id::text=ANY($4::text[])
 OR 'uuid:'||lower(i.product_uuid)=ANY($4::text[])) hit,
 sum(i.total_price) FILTER(WHERE NOT coalesce((lower(replace(i.name,'ё','е'))=ANY($4::text[])
 OR 'id:'||i.product_id::text=ANY($4::text[]) OR 'uuid:'||lower(i.product_uuid)=ANY($4::text[])),false)) extra
 FROM retail_sales s LEFT JOIN retail_sale_items i ON s.point_id=i.point_id AND s.sale_id=i.sale_id
 AND NOT i.refused AND NOT i.is_return
 WHERE NOT s.deleted AND NOT s.is_return AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3) GROUP BY s.point_id,s.sale_id,s.business_date,s.customer_id,s.total_price)
 SELECT r.*,f.first_day FROM receipts r LEFT JOIN
 (SELECT customer_id,min(business_date) first_day FROM retail_sales WHERE NOT deleted AND NOT is_return
 AND customer_id IS NOT NULL AND business_date<=$2 GROUP BY customer_id) f USING(customer_id)"""


def impact(rows,a,b,cut):
    participants=set();existing=set();new=set();buyers=defaultdict(set)
    dates=[set() for _ in range(3)]
    for r in rows:
        day=r['business_date'];i=0 if day<a else 2 if day>b else 1
        dates[i].add(day)
        cid=r['customer_id']
        if cid is None:continue
        if i==0:existing.add(cid)
        if i==1 and r['hit']:
            participants.add(cid);buyers[cid].add(day)
            if r['first_day']>=a:new.add(cid)
    cohorts={'participants':participants,'prior_participants':participants & existing,'control':existing-participants}
    data={}
    for name,ids in {**cohorts,'all':None}.items():
        totals=[Counter() for _ in range(3)];visits=[set() for _ in range(3)]
        for r in rows:
            cid=r['customer_id']
            if ids is not None and cid not in ids:continue
            day=r['business_date'];i=0 if day<a else 2 if day>b else 1
            if cid is not None:visits[i].add((cid,day))
            totals[i].update(n=1,sales=r['total_price'],hit=int(bool(r['hit'])),
                             complementary=(r['extra'] or 0) if r['hit'] else 0)
        data[name]=dict(customers=len(ids) if ids is not None else None)
        for i,k in enumerate(('before','during','after')):
            r=totals[i]
            data[name][k]=dict(observed_days=len(dates[i]),purchases=r['n'],sales=r['sales'] if dates[i] else None,
                average=c.ratio(r['sales'],r['n']),visits=len(visits[i]),promo_receipts=r['hit'],
                complementary=r['complementary'] if r['hit'] else None)
    estimate=None
    n=len(cohorts['prior_participants']);m=len(cohorts['control'])
    if n and m and len(dates[0])==len(dates[1])==(b-a).days+1:
        delta=lambda name:data[name]['during']['sales']-data[name]['before']['sales']
        estimate=round(delta('prior_participants')-D(n)*delta('control')/m,2)
    last_visits={cid:min(v) for cid,v in buyers.items()}
    repeated={r['customer_id'] for r in rows if r['customer_id'] in participants and r['business_date']>last_visits[r['customer_id']]}
    return dict(periods=data,new_network_customers=len(new),returned_after_first_promo_visit=len(repeated),
        repeat_product_buyers=sum(len(v)>1 for v in buyers.values()),through=cut,incremental_scenario=estimate,
        note='Участие по покупке выбранной позиции. Контроль — покупатели базы без такой покупки в акции. '
             'Разница изменений суммы продаж на клиента для ранее покупавших, умноженная на число таких участников. '
             'Самоотбор, отсутствие записей и неполное наблюдение ограничивают выводы.')


async def promotion(uid,key):
    item=next((x for x in await records(uid) if x['kind']=='campaign' and x['id']==key),None)
    if not item:raise ValueError('Уточните ID акции из списка')
    a,b=date.fromisoformat(item['start']),date.fromisoformat(item['end'])
    pid=await periods.point_filter(item['point'])
    width=b-a+DAY;cut=min(b+width,p.closed(p.now()))
    if cut<a:return dict(status='NOT_STARTED',campaign=item)
    terms=[s.casefold().replace('ё','е').strip() for s in item['products'].split('|')]
    async with pool().acquire() as conn:
        rows=await conn.fetch(PROMO,a-width,cut,pid,terms)
    return dict(campaign=item,baseline_from=a-width,baseline_to=a-DAY,
                **impact(rows,a,b,cut))
