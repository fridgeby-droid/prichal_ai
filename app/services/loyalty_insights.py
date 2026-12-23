"""Local loyalty analysis. Customer IDs and personal cards are separate dimensions."""
from app.services.bonus_identity import BONUS_CURRENT
from collections import Counter, defaultdict, deque
from datetime import timedelta
from decimal import Decimal as D
from statistics import median
from zoneinfo import ZoneInfo
import json

SEGMENTS=('VIP','Постоянные','Новые','Засыпающие','Потерянные','Высокий потенциал','Остальные')
VIEWS=('efficiency','rfm','churn','comebacks','signals')


def ratio(n,d,scale=1):
    return round(D(n)*scale/D(d),2) if n is not None and d else None


def profile(sales,end,tz):
    hours=Counter()
    months=defaultdict(list)
    days=set()
    for s in sales:
        if s['is_return']:
            continue
        day=s['business_date']
        days.add(day)
        months[day.strftime('%Y-%m')].append(s['total_price'])
        if s.get('sale_datetime'):
            hours[s['sale_datetime'].astimezone(ZoneInfo(tz)).hour]+=1
    ordered=sorted(days)
    gaps=[(b-a).days for a,b in zip(ordered,ordered[1:])]
    interval=median(gaps) if len(gaps)>=3 else None
    elapsed=(end-ordered[-1]).days if days else None
    expected=ordered[-1]+timedelta(days=int(interval+0.5)) if interval else None
    return dict(months=[dict(month=k,amount=sum(v),purchases=len(v),average=ratio(sum(v),len(v)),
                             visits=sum(d.strftime('%Y-%m')==k for d in days)) for k,v in sorted(months.items())],
                popular_hours=[dict(hour=h,purchases=n) for h,n in hours.most_common(3)],
                median_interval_days=interval,days_since_visit=elapsed,
                expected_visit=expected,overdue_days=max(0,(end-expected).days) if expected else None)


def efficiency(rows,revenue):
    result={}
    for label in ('all','with_card','without_card','unknown'):
        subset=rows if label=='all' else [r for r in rows if r['card_group']==label]
        amount=sum((r['total_price'] for r in subset),D(0))
        result[label]=dict(purchases=len(subset),amount=amount,average=ratio(amount,len(subset)),
                           share_pct=ratio(len(subset),len(rows),100))
    for field in ('inc','spent'):
        values=[r[field] for r in rows if r[field] is not None]
        result[field]=sum(values) if values else None
        result[field+'_purchases']=sum(v>0 for v in values)
    result.update(payment_revenue=revenue,rubles_per_point=1,spent_rub=result['spent'],
                  spent_pct_revenue=ratio(result['spent'],revenue,100),
                  spent_pct_to_accrue=ratio(result['spent'],result['inc'],100),
                  unconfirmed=sum(r['customer_id'] is not None and not r['confirmed'] for r in rows))
    return result


def histories(rows):
    grouped=defaultdict(list)
    for r in rows:
        if r['customer_id'] is not None:
            grouped[r['customer_id']].append(r)
    return grouped


def rfm(rows,end):
    output=[]
    for cid,ss in histories(rows).items():
        recent=[s for s in ss if (end-s['business_date']).days<90]
        freq=len({s['business_date'] for s in recent})
        money=sum((s['total_price'] for s in recent),D(0))
        last=ss[-1]['business_date']
        age=(end-last).days
        if age>=60: segment='Потерянные'
        elif age>=30: segment='Засыпающие'
        elif (end-ss[0]['business_date']).days<14: segment='Новые'
        elif freq>=8 and money>=10000: segment='VIP'
        elif freq>=4: segment='Постоянные'
        elif freq>=2 and money>=3000: segment='Высокий потенциал'
        else: segment='Остальные'
        output.append(dict(customer_id=str(cid),segment=segment,recency_days=age,
                           visit_days_90=freq,amount_90=money,last_visit=last))
    return sorted(output,key=lambda r:(-r['amount_90'],r['customer_id']))


def retention(rows,start,end,view):
    by_store=defaultdict(list)
    for cid,ss in histories(rows).items():
        if view=='comebacks':
            for a,b in zip(ss,ss[1:]):
                gap=(b['business_date']-a['business_date']).days
                if gap>=30 and b['business_date']>=start:
                    by_store[b['point_id']].append(dict(customer_id=str(cid),gap_days=gap,
                        returned=b['business_date'],amount=b['total_price']))
                    break
        else:
            # Fixed 90-day baseline immediately before the last 30 days.
            if (end-ss[-1]['business_date']).days<30:
                continue
            old=[r for r in ss if 30<=(end-r['business_date']).days<120]
            visits=len({r['business_date'] for r in old})
            if visits<3:
                continue
            main=Counter(r['point_id'] for r in old).most_common(1)[0][0]
            by_store[main].append(dict(customer_id=str(cid),last_visit=old[-1]['business_date'],
                                        visits=visits,amount=sum(r['total_price'] for r in old)))
    names={r['point_id']:r['store'] for r in rows}
    stores=[]
    details=[]
    for pid,group in by_store.items():
        fields=dict(point_id=str(pid),store=names[pid])
        stores.append(dict(**fields,customers=len(group),amount=sum(r['amount'] for r in group)))
        details.extend(dict(**fields,**r) for r in group)
    return (sorted(stores,key=lambda x:-x['customers']),sorted(details,key=lambda x:-x['amount']))


def signals(rows):
    cards=defaultdict(list)
    last_by_store={}
    findings=[]
    def flag(reason,sample,**extra):
        def ref(r):
            return dict(point_id=str(r['point_id']),store=r['store'],sale_id=str(r['sale_id']),
                        number=r['sale_number'],time=r['sale_datetime'],seller=r['seller_name'],
                        seller_id=str(r['seller_id']) if r['seller_id'] else None)
        findings.append(dict(reason=reason,first=ref(sample[0]),last=ref(sample[-1]),
                             purchases=len(sample),**extra))
    for r in rows:
        pid=r['point_id']
        key=r['personal']
        old=last_by_store.get(pid,[])
        if not key or not r['sale_datetime']:
            last_by_store[pid]=[]
            continue
        cards[key].append(r)
        if old and old[-1]['personal']==key:
            run=old[-2:]+[r]
        else:
            run=[r]
        last_by_store[pid]=run
        if len(run)==3 and run[-1]['sale_datetime']-run[0]['sale_datetime']<=timedelta(minutes=15):
            flag('Три покупки подряд за 15 минут',run)
    for ss in cards.values():
        debits=deque()
        last=None
        for r in ss:
            t=r['sale_datetime']
            if last and last['point_id']!=r['point_id'] and t-last['sale_datetime']<=timedelta(minutes=30):
                flag('Разные точки за 30 минут',[last,r])
            last=r
            if r['spent'] and r['spent']>0:
                while debits and t-debits[0]['sale_datetime']>timedelta(hours=1):
                    debits.popleft()
                debits.append(r)
                if len(debits)==3:
                    flag('Три списания за час',debits,points=sum(x['spent'] for x in debits))
        sellers=Counter(r['seller_id'] for r in ss if r['seller_id'])
        if sellers and len(ss)>=10:
            seller,n=sellers.most_common(1)[0]
            subset=[r for r in ss if r['seller_id']==seller]
            if n*10>=9*len(ss) and len({r['business_date'] for r in subset})>=3:
                flag('Концентрация у одной учётки',subset,share_pct=ratio(n,len(ss),100),card_purchases=len(ss))
    return sorted(findings,key=lambda r:r['last']['time'],reverse=True)


async def report(view,start,end,point_id='',segment='',offset=0,export_all=False):
    from app.services.period_reports import period,point_filter
    from app.services.purchase_loyalty import classify
    from app.db.database import pool
    from app.config import get_settings
    if view not in VIEWS or offset<0 or (segment and (view!='rfm' or segment not in SEGMENTS)):
        raise ValueError('Уточните раздел или сегмент.')
    first,last=period(end if view in ('churn','rfm') else start or end,end)
    point=await point_filter(point_id)
    if view in ('rfm','churn','comebacks'):
        if view=='churn':
            first=last-timedelta(days=119)
        where='s.customer_id IS NOT NULL AND s.business_date<=$2 AND ($1::date IS NULL OR s.business_date>=$1)'
        args=(first if view=='churn' else None,last,point)
        fields='';join=''
    else:
        where='s.business_date BETWEEN $1 AND $2'
        args=(first,last,point)
        fields=f',b.status,b.response,({BONUS_CURRENT}) fresh'
        join='LEFT JOIN bonus_observations b USING(point_id,sale_id)'
    if fields:
        fields=',s.sale_datetime,s.sale_number,s.sale_id,s.seller_name,s.seller_id'+fields
    sql=f"""SELECT s.customer_id,s.point_id,s.business_date,s.total_price,t.name store {fields}
        FROM retail_sales s LEFT JOIN retail_stores t USING(point_id) {join}
        WHERE NOT s.deleted AND NOT s.is_return AND s.point_id<>23109 AND {where}
        AND ($3::bigint IS NULL OR s.point_id=$3)
        ORDER BY s.business_date,s.sale_datetime,s.point_id,s.sale_id"""
    rows=[]
    zone=ZoneInfo(get_settings().business_tz)
    async with pool().acquire() as conn:
        async with conn.transaction(readonly=True,isolation='repeatable_read'):
            async for record in conn.cursor(sql,*args,prefetch=400):
                r=dict(record)
                if fields:
                    group,inc,dec=classify(r)
                    body=r.pop('response')
                    confirmed=r['fresh'] and r['status']=='OK' and body is not None
                    if isinstance(body,str) and confirmed:
                        body=json.loads(body)
                    card=body.get('personalCardId') if confirmed and isinstance(body,dict) else None
                    r.update(card_group=group,inc=inc,spent=dec,confirmed=confirmed,
                             personal=str(card) if str(card).isdecimal() and int(card)>0 else None)
                    if r['sale_datetime']:
                        r['sale_datetime']=r['sale_datetime'].astimezone(zone)
                rows.append(r)
            if view=='efficiency':
                revenue=await conn.fetchval("""SELECT sum(abs(p.amount)) FROM retail_sale_payments p
                    JOIN retail_sales s USING(point_id,sale_id)
                    WHERE NOT s.deleted AND NOT p.is_return AND p.point_id<>23109
                    AND p.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR p.point_id=$3)""",*args)
    result=dict(view=view,point_id=point_id or None,date_to=end,source_complete=False,
                date_from=None if view=='rfm' else str(first),status='OK' if rows else 'NO_LOCAL_RECORDS')
    if view=='efficiency':
        return dict(**result,summary=efficiency(rows,revenue))
    if view=='rfm':
        details=rfm(rows,last)
        result.update(segments=dict(Counter(x['segment'] for x in details)),segment=segment)
        if segment:details=[x for x in details if x['segment']==segment]
    elif view=='signals':
        details=signals(rows)
        result.update(checked=sum(bool(r['personal'] and r['sale_datetime']) for r in rows),
                      purchases=len(rows),reasons=dict(Counter(r['reason'] for r in details)))
    else:
        stores,details=retention(rows,first,last,view)
        result.update(stores=stores,amount=sum(r['amount'] for r in details))
    result.update(total=len(details),rows=details if export_all else details[offset:offset+15],
                  next_offset=offset+15 if not export_all and offset+15<len(details) else None)
    return result
