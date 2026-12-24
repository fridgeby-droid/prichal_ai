"""Management scenarios. All amounts are observed or explicitly labelled comparisons."""
from calendar import monthrange
from decimal import Decimal, ROUND_HALF_UP
from collections import Counter,defaultdict
from itertools import combinations
from statistics import median
from app.services import control as c, desk, buyer_report, bonus_history
from app.version import APP_VERSION
from app.db.database import pool

ITEMS="""SELECT s.point_id,s.sale_id,s.seller_id,s.seller_name,s.business_date,s.business_shift_type,
 i.product_uuid,i.product_id,i.name,i.total_price,t.name store_name
 FROM retail_sales s JOIN retail_sale_items i USING(point_id,sale_id)
 JOIN retail_stores t ON t.point_id=s.point_id
 WHERE NOT s.deleted AND NOT s.is_return AND NOT i.is_return AND NOT i.refused
 AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)
 ORDER BY s.point_id,s.sale_id"""


def product(r,mapping):
    key='uuid:'+r['product_uuid'].lower() if r['product_uuid'] else 'id:'+str(r['product_id']) if r['product_id'] else None
    path=(mapping.get(key) or mapping.get('id:'+str(r['product_id'])) or {}).get('path',[])
    return key,r['name'] or 'Без названия',' / '.join(x['name'] for x in path)


def matches(term,name,cat):
    text=(name+' '+cat).casefold().replace('ё','е')
    return any(k.strip() in text for k in term.casefold().replace('ё','е').split('|') if k.strip())


def summary(counts,conversion):
    n,hits=counts['n'],counts['both']
    avg=counts['amount']/Decimal(hits) if hits and not counts['unknown'] else None
    expected=Decimal(n-hits)*Decimal(str(conversion))/100
    return dict(eligible=n,both=hits,without_addon=n-hits,rate=c.ratio(hits,n,100),
                observed_addon_average=c.ratio(avg,1) if avg is not None else None,
                expected_addons=float(expected),scenario_rub=money(expected,avg))


def money(count,avg):
    if avg is None:return None
    return float((count*avg).quantize(Decimal('.01'),rounding=ROUND_HALF_UP))


def baskets(bags,source,extra,conversion,min_purchases=1,offset=0):
    if min_purchases<1 or offset<0:raise ValueError('Проверьте минимум покупок и смещение')
    freq=Counter();pairs=Counter();attach=Counter();alone=Counter();labels={}
    groups=defaultdict(Counter);names={}
    stores=defaultdict(Counter);shifts=defaultdict(Counter);store_names={}
    suggestions=Counter();total=Counter();skipped=0
    for store,seller,name,rows,*meta in bags:
        shift=meta[0] if meta and meta[0] in ('DAY','NIGHT') else 'UNKNOWN'
        store_names[store]=meta[1] if len(meta)>1 else str(store)
        store_counts=stores[store]
        keys={key for key,_,_,_ in rows if key}
        for key,n,_,_ in rows:
            if key:labels[key]=n
        freq.update(keys)
        if len(keys)==1 and all(r[0] for r in rows):alone.update(keys)
        if len(keys)<=80:pairs.update(combinations(sorted(keys),2))
        else:skipped+=1
        main=[r for r in rows if matches(source,r[1],r[2])]
        if not main:continue
        main_ids={r[0] for r in main}
        others=[r for r in rows if r[0] not in main_ids and r not in main]
        attach.update({r[0] for r in others if r[0]})
        more=[r for r in others if matches(extra,r[1],r[2])]
        suggestions.update({r[0] for r in more if r[0]})
        k=(store,seller);names[k]=name
        amount=sum(Decimal(str(r[3])) for r in more if r[3] is not None)
        unknown=any(r[3] is None for r in more)
        for counts in (total,store_counts,groups[k],shifts[None,shift],shifts[store,shift]):
            counts.update(n=1,both=int(bool(more)),amount=amount,unknown=int(unknown))
    sellers=[];teams=defaultdict(list)
    for (store,sid),stats in groups.items():
        if not sid or stats['n']<min_purchases:continue
        teams[store].append((sid,stats))
        sellers.append(dict(point_id=str(store),store=store_names[store],seller_id=str(sid),
                            name=names[store,sid],**summary(stats,conversion)))
    sellers.sort(key=lambda r:(-r['both']/r['eligible'],-r['eligible'],r['point_id'],r['seller_id']))
    branches=[]
    for store,stats in stores.items():
        row=dict(point_id=str(store),name=store_names[store],**summary(stats,conversion))
        row['best_seller_scenario']=None
        team=teams[store]
        if len(team)>=2:
            sid,best=max(team,key=lambda x:(x[1]['both']/x[1]['n'],x[1]['n']))
            n=sum(s['n'] for _,s in team)
            delta=Decimal(n*best['both'])/best['n']-sum(s['both'] for _,s in team)
            avg=stats['amount']/Decimal(stats['both']) if stats['both'] and not stats['unknown'] else None
            row['best_seller_scenario']=dict(seller_id=str(sid),name=names[store,sid],
                rate=c.ratio(best['both'],best['n'],100),eligible=n,sellers=len(team),
                extra_purchases=round(float(delta),2),scenario_rub=money(delta,avg))
        branches.append(row)
    branches.sort(key=lambda r:(r['scenario_rub'] is None,-(r['scenario_rub'] or 0)))
    overall=summary(total,conversion)
    return dict(base=source,addon=extra,**overall,with_addon=total['both'],
        scenario_conversion_pct=conversion,stores=branches,
        shifts=[dict(point_id=str(pid) if pid is not None else None,shift=shift,**summary(stats,conversion))
                for (pid,shift),stats in shifts.items()],
        recommendations=[dict(product=labels[key],purchases=n,rate=c.ratio(n,total['n'],100))
                         for key,n in suggestions.most_common(10)],
        top_pairs=[(labels[a],labels[b],n) for (a,b),n in pairs.most_common(12)],
        excluded_large_baskets=skipped,
        often_with_base=[(labels[k],v) for k,v in attach.most_common(12)],
        rarely_alone=sorted([(labels[k],alone[k],v,round(100*alone[k]/v,2)) for k,v in freq.items() if v>=10],key=lambda row:row[-1])[:10],
        min_purchases=min_purchases,sellers=sellers[offset:offset+30],seller_count=len(sellers),
        next_offset=offset+30 if offset+30<len(sellers) else None)


async def joint(a,b,pid,source,extra,conversion,min_purchases=1,offset=0,seller_id=None,shift=''):
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
        rows=[];last=None;items=[]
        async for r in conn.cursor(ITEMS,a,b,pid,prefetch=1000):
            if seller_id is not None and r['seller_id']!=seller_id:continue
            if shift and r['business_shift_type']!=shift:continue
            key=r['point_id'],r['sale_id']
            if key!=last:
                items=[]
                rows.append((key[0],r['seller_id'],r['seller_name'],items,r.get('business_shift_type'),r.get('store_name')))
                last=key
            items.append((*product(r,mapping),r['total_price']))
    return baskets(rows,source,extra,conversion,min_purchases,offset)


async def clients(a,b,pid,buyer):
    prior=a-(b-a+c.DAY)
    async with pool().acquire() as conn:
        if buyer:
            cid=await buyer_report.identify(conn,buyer)
            if isinstance(cid,dict):return cid
            life=await conn.fetchrow("""SELECT min(business_date) started,sum(CASE WHEN is_return THEN -abs(total_price)
                ELSE total_price END) net,array_agg(DISTINCT business_date ORDER BY business_date)
                FILTER(WHERE NOT is_return) visit_days FROM retail_sales WHERE NOT deleted AND customer_id=$1
                AND business_date<=$2 AND ($3::bigint IS NULL OR point_id=$3)""",cid,b,pid)
            mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
            cats=Counter();goods=Counter()
            for row in await conn.fetch(ITEMS.replace('ORDER BY s.point_id,s.sale_id','AND s.customer_id=$4'),a,b,pid,cid):
                key,name,cat=product(row,mapping)
                cats[cat or 'Без категории']+=row['total_price']
                goods[name]+=row['total_price']
        else:
            rows=await conn.fetch("""SELECT customer_id,business_date,sum(total_price) amount FROM retail_sales
                WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL AND business_date<=$2
                AND ($3::bigint IS NULL OR point_id=$3) AND business_date>=$1
                GROUP BY customer_id,business_date""",prior-c.DAY*90,b,pid)
    if buyer:
        report=await buyer_report.report('id:'+str(cid),str(a),str(b),str(pid or ''))
        life=dict(life)
        visits=life.pop('visit_days') or []
        gaps=[(y-x).days for x,y in zip(visits,visits[1:])]
        interval=median(gaps) if len(gaps)>=3 else None
        expected=visits[-1]+c.DAY*int(interval+0.5) if interval else None
        life.update(visit_days=len(visits),median_gap=interval,expected_visit=expected,
                    days_overdue=max(0,(b-expected).days) if expected else None)
        return dict(profile=report,observed_net_sales=life,favorite_categories=cats.most_common(8),
                    favorite_items=goods.most_common(10),overdue_risk=None if expected is None else b>expected)
    return activity_changes(rows,a,b)


def activity_changes(rows,a,b):
    prior=a-(b-a+c.DAY)
    groups=defaultdict(list)
    for r in rows:groups[r['customer_id']].append(r)
    up=[];down=[];lost=returned=missed=returned_sum=eligible=0
    for cid,rs in groups.items():
        past=[r for r in rs if r['business_date']<a]
        prev=[r for r in past if r['business_date']>=prior]
        curr=[r for r in rs if r['business_date']>=a]
        v=sum(r['amount'] for r in prev);w=sum(r['amount'] for r in curr)
        if past and (a-max(r['business_date'] for r in past)).days>=30:
            eligible+=1
            if curr:returned+=1;returned_sum+=w
        if len(prev)>=3 and not curr:lost+=1;missed+=v
        if prev and len(curr)!=len(prev):
            (up if len(curr)>len(prev) else down).append((str(cid),len(prev),len(curr),v,w))
    return dict(growing=sorted(up,key=lambda x:x[1]-x[2])[:15],declining=sorted(down,key=lambda x:x[2]-x[1])[:15],
                lost_regular=lost,prior_sales_of_absent_regular=missed,dormant_at_start=eligible,returned=returned,
                returned_pct=c.ratio(returned,eligible,100),returned_sales=returned_sum,lookback_days=(b-a).days+91)


async def losses(a,b,pid):
    prior=a-(b-a+c.DAY)
    async with pool().acquire() as conn:
        old,cur=[await conn.fetch(desk.ITEMS,x,y,pid) for x,y in [(prior,a-c.DAY),(a,b)]]
        sold={(r['product_key'],r['unit']) for r in cur if r['quantity']>0}
        gone=[(r['name'],r['purchases'],r['revenue']) for r in old if r['purchases']>=10 and (r['product_key'],r['unit']) not in sold] if cur else []
        rows=await conn.fetch(desk.detail.PAYMENTS,a,b,pid,None,None)
        sql="""SELECT count(distinct s.customer_id) customers,count(*) n,avg(lines) basket,sum(s.total_price) amount,
            sum(lines) lines FROM retail_sales s JOIN (
            SELECT s.point_id,s.sale_id,count(i.item_key) FILTER(WHERE NOT i.is_return AND NOT i.refused) lines
            FROM retail_sales s LEFT JOIN retail_sale_items i USING(point_id,sale_id)
            WHERE NOT s.deleted AND NOT s.is_return AND s.business_date BETWEEN $1 AND $2
            AND ($3::bigint IS NULL OR s.point_id=$3) GROUP BY s.point_id,s.sale_id) x USING(point_id,sale_id)"""
        x,y=[await conn.fetchrow(sql,l,h,pid) for l,h in [(prior,a-c.DAY),(a,b)]]
        avg=await conn.fetchval("""SELECT avg(total_price) FROM retail_sales WHERE customer_id IS NOT NULL AND NOT deleted
            AND NOT is_return AND business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR point_id=$3)""",a,b,pid)
    groups=defaultdict(lambda:defaultdict(Counter))
    for r in rows:
        if r['checks'] and r['seller_id']:
            groups[r['point_id'],r['shift_type'],r['business_date'].weekday()][r['seller_id']].update(
                checks=r['checks'],amount=r['revenue'])
    gaps=Counter()
    for (point,shift,_),team in groups.items():
        n=sum(t['checks'] for t in team.values());amount=sum(t['amount'] for t in team.values())
        for sid,v in team.items():
            if n-v['checks']>=10 and v['checks']>=10:
                gaps[str(point),str(sid),shift]+=max(0,(amount-v['amount'])/(n-v['checks'])*v['checks']-v['amount'])
    return dict(missing_popular=sorted(gone,key=lambda x:-x[2])[:12],
        peer_average_scenario=[(*k,v) for k,v in gaps.most_common(12) if v],
        customer_counts=[x['customers'],y['customers']],basket=[x['basket'],y['basket']],
        one_visit_scenario=max(0,x['customers']-y['customers'])*avg if avg and x['n'] else None,
        basket_scenario=max(0,x['basket']-y['basket'])*y['n']*y['amount']/y['lines'] if x['basket'] and y['lines'] else None,
        warning='Сценарии пересекаются. Не складывать. Нет продаж не доказывает отсутствие товара на складе.')


def joint_month_end(start,end,stamp):
    today=c.p.local(stamp).date()
    first=today.replace(day=1)
    final=today.replace(day=monthrange(today.year,today.month)[1])
    if start==str(first) and end==str(final):
        last=c.p.closed(stamp)
        if last<first:
            raise ValueError('В текущем месяце ещё нет завершённых бизнес-дней.')
        return str(last)
    return end


async def analyze(view,start,end,point='',buyer='',source='',extra='',conversion=10,min_purchases=1,offset=0):
    if view=='diagnostics':
        last=c.p.closed(c.p.now())
        data=await desk.report('quality',start or str(last),end or str(last),point)
        history=await bonus_history.dashboard()
        async with pool().acquire() as conn:
            sync=await conn.fetchval("SELECT max(finished_at) FROM sync_runs WHERE status='OK'")
            sources=c.p.decode(await conn.fetchval("SELECT value FROM app_meta WHERE key=$1",'maintenance:saby:scheduler:v1')) or {}
        from app.config import get_settings
        cfg=get_settings()
        return dict(version=APP_VERSION,last_success=sync,auto_sync=cfg.auto_sync_enabled,auto_sources=cfg.auto_sources_enabled,
            sources={k:{f:v.get(f) for f in ('status','last_success_at','error_code','next_run_at')}
                     for k,v in sources.items() if isinstance(v,dict)},
            quality=data,bonus_history={k:v for k,v in history.items() if k!='months'},
            tools=list(desk.VIEWS.values())+['Совместные покупки','Цели','Потери','Графики','Память','Мои отчёты'])
    end=joint_month_end(start,end,c.p.now())
    a,b=desk.periods.period(start,end)
    pid=await desk.periods.point_filter(point)
    if not 0<=conversion<=100:raise ValueError('Проверьте процент сценария')
    if view not in ('joint','losses','customer'):raise ValueError('Проверьте вид отчёта')
    info=await c.p.coverage()
    data=dict(date_from=start,date_to=end,point_id=point or None,source_complete=False,
              reconciled=c.p.ready(info,a,b) and end<=info['closed_through'])
    if view in ('joint','losses'):
        data['joint']=await joint(a,b,pid,source or 'розлив',extra or 'снеки|рыба',conversion,min_purchases,offset)
    if view in ('customer','losses'):data['customers']=await clients(a,b,pid,buyer if view=='customer' else '')
    if view=='losses':data['scenarios']=await losses(a,b,pid)
    return data

