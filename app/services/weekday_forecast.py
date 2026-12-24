"""Weekday projections over historical observations, with an out-of-sample check."""
from calendar import monthrange
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal as D
from app.services import desk,period_reports as p
from app.db.database import pool

DAY=timedelta(days=1)


def project(series,cutoff,end):
    samples=defaultdict(list)
    for d,value in series.items():
        if cutoff-55*DAY<=d<=cutoff:samples[d.weekday()].append(value)
    required=[(cutoff+i*DAY).weekday() for i in range(1,(end-cutoff).days+1)]
    if any(len(samples[k])<2 for k in required):return None
    return sum((sum(samples[k])/D(len(samples[k])) for k in required),D(0))


def month(series,day,target=None):
    first=day.replace(day=1)
    end=day.replace(day=monthrange(day.year,day.month)[1])
    left=(end-day).days
    values=[v for d,v in series.items() if first<=d<=day]
    actual=sum(values,D(0))
    remaining=project(series,day,end)
    complete=len(values)==day.day
    estimate=actual+remaining if complete and remaining is not None else None
    test=project(series,day-7*DAY,day)
    observed=[v for d,v in series.items() if day-7*DAY<d<=day]
    check=None
    if len(observed)==7 and test is not None:
        fact=sum(observed)
        check=dict(as_of=day-7*DAY,forecast=round(test,2),actual=fact,error=round(test-fact,2),
                   error_pct=round(100*(test-fact)/fact,2) if fact else None)
    return dict(observed_days=len(values),actual=actual if values else None,remaining_days=left,
                forecast=round(estimate,2) if estimate is not None else None,
                plan=target,forecast_pct=round(100*estimate/target,2) if target and estimate is not None else None,
                required_daily=round(max(0,target-actual)/left,2) if complete and target and left else None,
                backtest_last_week=check)


QTY="""SELECT s.business_date, i.product_uuid,i.product_id,i.name,i.unit_name,sum(i.quantity) q
 FROM retail_sale_items i JOIN retail_sales s USING(point_id,sale_id)
 WHERE NOT s.deleted AND NOT s.is_return AND NOT i.refused AND NOT i.is_return
 AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)
 AND lower(replace(i.name,'ё','е'))=lower($4)
 GROUP BY 1,2,3,4,5"""


async def report(day,pid,product='',target=0):
    first=day.replace(day=1)
    end=day.replace(day=monthrange(day.year,day.month)[1])
    if product and target:raise ValueError('Для товара прогнозируется количество. Денежная цель задаётся отдельно.')
    history=defaultdict(lambda:defaultdict(D))
    stores={int(r['point_id']):r['name'] for r in (await p.stores())['stores']
            if not pid or int(r['point_id'])==pid}
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        for r in await conn.fetch(p.PAYMENTS_SQL,day-62*DAY,day,pid):
            history[r['point_id']][r['business_date']]+=r['revenue']
        if product:
            groups=defaultdict(lambda:defaultdict(D))
            for r in await conn.fetch(QTY,day-62*DAY,day,pid,product.casefold().replace('ё','е').strip()):
                key=r['product_uuid'] or r['product_id']
                if key is not None:groups[str(key),r['unit_name']][r['business_date']]+=r['q']
            observed=set.intersection(*(set(history[k]) for k in stores)) if stores else set()
            return dict(product=product,items=[dict(id=k,unit=u,**month({d:series[d] for d in observed},day))
                       for (k,u),series in groups.items()],
                       assumption='Ноль только в дни с платежами всех выбранных точек без строк товара. Проверьте полноту загрузки.')
        plans=await conn.fetch(desk.PLAN,first,end,pid)
    def planned(k):
        return desk.plan_total([dict(point_id=k,business_date=first+i*DAY,shift_type=shift)
             for i in range(end.day) for shift in ('DAY','NIGHT')],plans)
    goals={k:planned(k) for k in stores}
    goal=D(str(target)) if target else sum(goals.values()) if goals and all(goals.values()) else None
    common=set.intersection(*(set(history[k]) for k in stores)) if stores else set()
    total=month({d:sum(history[k][d] for k in stores) for d in common},day,goal)
    if total['observed_days']!=day.day:
        total['partial_observed_sales']=sum(v for series in history.values() for d,v in series.items() if first<=d<=day)
        total['actual']=None
    branches=[]
    for k,name in stores.items():
        row=month(history[k],day,goals[k])
        if target and total['required_daily'] is not None and total['actual']:
            row['required_daily_for_user_target']=round(total['required_daily']*row['actual']/total['actual'],2)
        branches.append(dict(point_id=str(k),name=name,**row))
    return dict(total=total,stores=branches,method='Среднее каждого дня недели за 8 недель, минимум два наблюдения. '
        'Итог по общим дням сети. Цель пользователя распределяется по долям выручки с начала месяца. '
        'Проверка за 7 дней пересчитана по истории до начала недели, без фактов проверяемой недели.')

async def archive(day,pid,total):
    """Keep the first actual estimate per cutoff, never backdate reconstructed estimates."""
    import json
    from app.services import personal_followups as clock
    prefix=f"assistant:weekday:v1:{pid or 'network'}:{day:%Y-%m}-"
    last=clock.closed(clock.now())
    async with pool().acquire() as conn:
        if day==last and total['remaining_days'] and total['forecast'] is not None:
            await conn.execute("""INSERT INTO app_meta(key,value) VALUES($1,$2::jsonb)
                ON CONFLICT(key) DO NOTHING""",prefix+f'{day.day:02d}',
                json.dumps(dict(as_of=str(day),estimate=str(total['forecast']))))
        rows=await conn.fetch('SELECT value FROM app_meta WHERE key LIKE $1 ORDER BY key',prefix+'%')
    records=[]
    for row in rows:
        item=clock.decode(row['value'])
        if item['as_of']>str(day):continue
        if day<=last and not total['remaining_days'] and total['actual'] is not None:
            item['actual']=str(total['actual'])
            item['error']=str(D(item['estimate'])-total['actual'])
        records.append(item)
    return records
