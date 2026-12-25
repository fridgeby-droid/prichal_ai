"""Observed behaviour over the retail scope. No contact data or card numbers returned."""
from collections import Counter,defaultdict
from datetime import timedelta
from statistics import median
from decimal import Decimal as D
from app.services import control as c,control_insights as ci,desk,loyalty_insights,sale_tree
from app.services.bonus_identity import BONUS_CURRENT
from app.services.purchase_loyalty import classify
from app.db.database import pool
from app.config import get_settings

DAY=timedelta(days=1)


def retention(rows,a,b):
    customers=defaultdict(Counter)
    for r in rows:customers[r['customer_id']][r['business_date']]+=r['amount']
    eligible=Counter();repeat=Counter();risk=[];cohort=0;total=D(0)
    for cid,history in customers.items():
        days=sorted(history);first=days[0]
        if first>=a:
            cohort+=1;total+=sum(history.values())
            for n in (7,14,30,60,90):
                if (b-first).days<n:continue
                eligible[n]+=1
                if len(days)>1 and (days[1]-first).days<=n:repeat[n]+=1
        if len(days)<4:continue
        interval=median([(y-x).days for x,y in zip(days,days[1:])])
        gap=(b-days[-1]).days
        if gap>=2*interval:
            risk.append(dict(id=str(cid),last=days[-1],visit_days=len(days),median_days=interval,
                             silent_days=gap,one_visit=round(sum(history.values())/len(days),2)))
    risk.sort(key=lambda r:-r['one_visit'])
    return dict(first_observed=cohort,average_accumulated=c.ratio(total,cohort),
        retention=[dict(days=n,eligible=eligible[n],returned=repeat[n],pct=c.ratio(repeat[n],eligible[n],100)) for n in (7,14,30,60,90)],
        risk_count=len(risk),risk=risk,one_return_scenario=sum(x['one_visit'] for x in risk),
        note='Первый визит в выбранной области за период. Повтор в другой бизнес-день в пределах N дней к концу периода. '
             'Риск по всей локальной истории до даты: от 4 дней визитов и пропуск двух медианных интервалов.')


HOURS="""SELECT s.point_id,t.name store,s.business_date,s.sale_id,s.total_price,
 EXTRACT(hour FROM s.sale_datetime AT TIME ZONE $4::text)::int AS "hour",
 s.seller_id, i.name,i.product_id,i.product_uuid
 FROM retail_sales s JOIN retail_stores t USING(point_id) LEFT JOIN retail_sale_items i
 ON i.point_id=s.point_id AND i.sale_id=s.sale_id AND NOT i.refused AND NOT i.is_return
 WHERE s.business_date BETWEEN $1 AND $2 AND NOT s.deleted AND NOT s.is_return
 AND ($3::bigint IS NULL OR s.point_id=$3) ORDER BY s.point_id,s.sale_id"""


async def hourly(conn,a,b,pid,weekday,by):
    by={'hours':'hour','hourly':'hour','day_of_week':'weekday','hour_weekday':'weekday','weekday_hour':'weekday','store_hour':'store'}.get(by,by)
    if weekday not in range(-1,7) or by not in ('hour','store','weekpart','weekday'):raise ValueError('Уточните разрез времени')
    groups=defaultdict(Counter);dates=defaultdict(set);staff=defaultdict(set);items=defaultdict(Counter)
    mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
    previous=None;missing=0
    flags=defaultdict(set)
    payments=defaultdict(Counter)
    if a<=b:
        pay=await conn.fetch("""SELECT p.point_id,t.name store,p.business_date,
          extract(hour FROM coalesce(p.carried_at,p.closed_at,s.sale_datetime) AT TIME ZONE $4::text)::int AS local_hour,
          count(*) checks,sum(abs(p.amount)) revenue
          FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
          JOIN retail_stores t ON t.point_id=p.point_id
          WHERE NOT p.is_return AND NOT s.deleted AND p.business_date BETWEEN $1 AND $2
          AND ($3::bigint IS NULL OR p.point_id=$3) GROUP BY 1,2,3,4""",a,b,pid,get_settings().business_tz)
        for t in pay:
            wd=t['business_date'].weekday()
            if weekday not in (-1,wd) or t['local_hour'] is None:continue
            label={'store':t['store'],'weekpart':'будни' if wd<5 else 'выходные','weekday':str(wd),'hour':'все'}[by]
            payments[label,t['local_hour']].update(revenue=t['revenue'],checks=t['checks'])
    calendar=Counter()
    for i in range((b-a).days+1):
        day=a+i*DAY
        wd=day.weekday()
        if weekday in (-1,wd):calendar[{'weekday':str(wd),'weekpart':'будни' if wd<5 else 'выходные'}.get(by,'все')]+=1
    async for r in conn.cursor(HOURS,a,b,pid,get_settings().business_tz,prefetch=1500):
        wd=r['business_date'].weekday()
        if weekday!=-1 and weekday!=wd:continue
        key=(r['point_id'],r['sale_id'])
        if r['hour'] is None:
            missing+=int(previous!=key);previous=key;continue
        label={'store':r['store'],'weekpart':'будни' if wd<5 else 'выходные','weekday':str(wd),'hour':'все'}[by]
        k=(label,r['hour'])
        if previous!=key:
            groups[k].update(n=1,sales=r['total_price'])
            dates[k].add(r['business_date'])
            if r['seller_id']:staff[k].add((r['business_date'],r['point_id'],r['seller_id']))
            previous=key;seen=set()
        product=r['product_uuid'] or r['product_id']
        if product:
            _,name,cat=ci.product(r,mapping)
            if 'розлив' in cat.casefold():flags[k,'draft'].add(key)
            elif ci.matches('снеки|рыба',name,cat):flags[k,'snack'].add(key)
        if product and product not in seen:
            items[k][r['name']]+=1;seen.add(product)
    for k in payments:groups[k]
    rows=[dict(group=k[0],hour=k[1],payment_revenue=payments[k].get('revenue'),checks=payments[k].get('checks'),
               payment_average=c.ratio(payments[k]['revenue'],payments[k]['checks']),
               payment_revenue_day=c.ratio(payments[k]['revenue'],calendar[k[0] if by!='store' else 'все']) if payments[k] else None,sales=v['sales'],purchases=v['n'],days=len(dates[k]),
               per_active_day=c.ratio(v['n'],len(dates[k])),per_active_account_hour=c.ratio(v['n'],len(staff[k])),
               calendar_days=calendar[k[0] if by!='store' else 'все'],
               purchases_per_day=c.ratio(v['n'],calendar[k[0] if by!='store' else 'все']),
               sales_per_day=c.ratio(v['sales'],calendar[k[0] if by!='store' else 'все']),
               average=c.ratio(v['sales'],v['n']),
               snack_pct=c.ratio(len(flags[k,'draft'] & flags[k,'snack']),len(flags[k,'draft']),100),
               popular=items[k].most_common(3)) for k,v in groups.items()]
    return dict(rows=sorted(rows,key=lambda x:-x['purchases_per_day']),without_time=missing,
        note='Местный час платежа или продажи, день недели бизнес-дня. Среднее за все выбранные дни. Без наблюдений час пропущен. '
             'Оценка нагрузки по активным учёткам, фактическое присутствие и очереди неизвестны.')


PRICE="""SELECT i.point_id,t.name store,s.business_date,i.product_id,i.product_uuid,i.name,i.unit_name,
 s.sale_id,s.sale_number,i.quantity,i.total_price,i.total_discount
 FROM retail_sale_items i JOIN retail_sales s USING(point_id,sale_id) JOIN retail_stores t ON t.point_id=i.point_id
 WHERE NOT s.deleted AND NOT s.is_return AND NOT i.refused AND NOT i.is_return AND i.quantity>0
 AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR i.point_id=$3)
 AND (lower(replace(i.name,'ё','е'))=$4 OR 'uuid:'||lower(i.product_uuid)=$4 OR 'id:'||i.product_id::text=$4)"""


async def prices(conn,a,b,pid,product,change):
    if not product.strip():raise ValueError('Уточните товар')
    data=defaultdict(lambda:defaultdict(Counter));sample=defaultdict(list);names={}
    for r in await conn.fetch(PRICE,a,b,pid,product.strip().casefold().replace('ё','е')):
        key=r['product_uuid'] or r['product_id']
        if not key:continue
        k=(r['point_id'],str(key),r['unit_name'])
        names[k]=(r['store'],r['name'])
        data[k][r['business_date']].update(q=r['quantity'],v=r['total_price'])
        sample[k].append((r['total_price']/r['quantity'],str(r['sale_id']),r['sale_number']))
        data[k][r['business_date']]['discount']+=r.get('total_discount') or 0
    out=[]
    for k,days in data.items():
        ordered=sorted(days)
        def price(d):return days[d]['v']/days[d]['q']
        shifts=[d for prev,d in zip(ordered,ordered[1:]) if price(prev) and abs(price(d)/price(prev)-1)>=D('.05')]
        cut=change or (max(shifts,key=lambda d:abs(price(d)-price(ordered[ordered.index(d)-1]))) if shifts else None)
        def window(ds):
            q=sum(days[d]['q'] for d in ds);v=sum(days[d]['v'] for d in ds)
            return dict(observed_days=len(ds),before_line_discount=c.ratio(v+sum(days[d]['discount'] for d in ds),q),
                        from_day=min(ds,default=None),to_day=max(ds,default=None),quantity=q,amount=v,average_price=c.ratio(v,q),qty_per_active_day=c.ratio(q,len(ds)))
        before=after=elasticity=None
        if cut and a<cut<=b:
            n=min((cut-a).days,(b-cut).days+1)
            before=window([d for d in ordered if cut-n*DAY<=d<cut])
            after=window([d for d in ordered if cut<=d<cut+n*DAY])
            if min(before['observed_days'],after['observed_days'])==n and n>=3 and before['average_price'] and after['average_price']:
                dp=after['average_price']/before['average_price']-1
                if abs(dp)>.001:elasticity=round(float(after['quantity']/before['quantity']-1)/dp,2)
        med=median(x[0] for x in sample[k])
        paired=[]
        if before and after:
            for d in ordered:
                if cut<=d<cut+n*DAY:
                    candidates=[p for p in ordered if cut-n*DAY<=p<cut and p.weekday()==d.weekday()
                                and all(p!=v[0] for v in paired)]
                    if candidates:paired.append((candidates[0],d))
        out.append(dict(point_id=str(k[0]),id=k[1],unit=k[2],store=names[k][0],name=names[k][1],
            **window(ordered),cutoff=cut,before=before,after=after,observed_sensitivity=elasticity,
            comparable_weekdays=[window([x[i] for x in paired]) for i in range(2)] if paired else None,
            high_prices=[dict(price=round(v,2),sale_id=i,number=no) for v,i,no in sample[k] if med and v>med*D('1.5')][:10],
            low_prices=[dict(price=round(v,2),sale_id=i,number=no) for v,i,no in sample[k] if med and v<med*D('.7')][:10],
            history=[dict(day=d,price=round(price(d),2),quantity=days[d]['q']) for d in ordered]))
    return dict(rows=out,note='Фактические цены с учётом скидок. Автограница — наибольшая разница среди сдвигов от 5%. '
                'Низкие цены ниже 70% медианы строк. Чувствительность — отношение относительных изменений объёма и цены. Причинность не установлена.')

async def draft(conn,a,b,pid,product):
    from app.services.analysis_calendar import baseline
    from app.services.personal_followups import closed,now
    prior,until=baseline(a,b,closed(now()))
    if product.strip().casefold() in ('розлив','разлив','розливное пиво','разливное пиво','пиво на розлив','весь розлив'):product=''
    ignored=Counter()
    mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
    if not mapping:raise ValueError('Нужен снимок категорий')
    from app.services.retail_review import LINES
    brands=defaultdict(Counter);sellers=defaultdict(Counter);names={};labels={}
    buyers=[defaultdict(Counter),defaultdict(Counter)];receipts=defaultdict(list)
    volumes=Counter();snacks=set();seller_customers=defaultdict(set)
    key=None;batch=[]
    def add(rows):
        r=rows[0];cid=r['customer_id'];i=int(r['business_date']>=a)
        if until<r['business_date']<a:return
        sale=(r['point_id'],r['sale_id']);sid=(r['point_id'],r['seller_id'])
        snack=False;lines=defaultdict(Counter)
        for row in rows:
            sku,name,cat=ci.product(row,mapping)
            if ci.matches('снеки|рыба',name,cat):snack=True
            if i and 'розлив' in cat.casefold():ignored[row['unit_name'] or 'не задана']+=1
            if not sku or 'розлив' not in cat.casefold() or (row['unit_name'] or '').lower().strip('. ') not in ('л','лтр','литра','литр','литров','l'):continue
            labels[sku]=name
            lines[sku].update(l=row['quantity'],amount=row['total_price'])
        selected=False
        for sku,g in lines.items():
            if cid is not None:buyers[i][cid][sku]+=g['l']
            if product and product.casefold().replace('ё','е') not in (labels[sku].casefold().replace('ё','е'),sku.casefold()):continue
            if not i:continue
            selected=True
            brands[sku].update(g);brands[sku].update(n=1,snacks=int(snack))
            sellers[sid].update(g);names[sid]=(r['store_name'],r['seller_name'])
            volumes[sale]+=g['l']
            if cid is not None:
                seller_customers[sid].add(cid);sellers[sid]['identified_l']+=g['l']
        if selected:
            receipts[sale[0]].append(sale[1]);sellers[sid]['n']+=1
            if snack:snacks.add(sale)
    async for r in conn.cursor(LINES,prior,b,pid,prefetch=1200):
        marker=r['point_id'],r['sale_id']
        if batch and marker!=key:add(batch);batch=[]
        batch.append(r);key=marker
    if batch:add(batch)
    packages=Counter();bad=0
    import re
    for store,ids in receipts.items():
        sql="""SELECT point_id,sale_id,seller_id,seller_name,raw_json FROM retail_sales
               WHERE point_id=$1 AND sale_id=ANY($2::bigint[])"""
        async for sale in conn.cursor(sql,store,ids,prefetch=50):
            try:mods=sale_tree.modifiers([sale],'тара')
            except ValueError:bad+=1;continue
            for mod in mods:
                match=re.fullmatch(r'тара\s*(\d+(?:[.,]\d+)?)\s*л?\.?',mod['name'].casefold().strip())
                if match:packages[D(match[1].replace(',','.'))]+=mod['quantity']
    switches=Counter()
    for cid in buyers[0].keys() & buyers[1].keys():
        x,y=[v[cid].most_common(1)[0][0] for v in buyers]
        if x!=y and (not product or product.casefold().replace('ё','е') in (labels[x].casefold().replace('ё','е'),x.casefold())):
            switches[labels[x],labels[y]]+=1
    liters=sum(volumes.values())
    ranking=[dict(store=names[k][0],seller=names[k][1],seller_id=str(k[1]),liters=g['l'],purchases=g['n'],
                  liters_per_purchase=c.ratio(g['l'],g['n']),liters_per_identified_buyer=c.ratio(g['identified_l'],len(seller_customers[k])))
             for k,g in sellers.items() if k[1]]
    amount=sum(x['amount'] for x in brands.values())
    return dict(amount=amount if volumes else None,price_l=c.ratio(amount,liters),category_units=ignored,
        previous_from=prior,previous_to=until,product_filter=product,status='OK' if volumes else 'NO_MATCH',
        liters=liters,purchases=len(volumes),liters_per_purchase=c.ratio(liters,len(volumes)),
        snack_pct=c.ratio(len(snacks),len(volumes),100),packages=[dict(liters=k,count=v) for k,v in packages.most_common()],
        observed_capacity=sum(k*v for k,v in packages.items()) if packages else None,unparsed=bad,
        switches=[dict(previous=x,current=y,customers=n) for (x,y),n in switches.most_common(20)],
        sellers=sorted(ranking,key=lambda r:-(r['liters_per_identified_buyer'] or 0))[:30],
        rows=[dict(id=k,name=labels[k],liters=v['l'],amount=v['amount'],price_l=c.ratio(v['amount'],v['l']),
                   liters_purchase=c.ratio(v['l'],v['n']),snack_pct=c.ratio(v['snacks'],v['n'],100))
              for k,v in sorted(brands.items(),key=lambda pair:-pair[1]['l'])],
        note='Розлив в литрах по текущему каталогу. Тара по модификаторам всей покупки. Смена лидирующего сорта '
             'по литрам относительно указанной базы, не доказательство замещения.')


async def risks(conn,a,b,pid):
    sql=f"""SELECT s.point_id,s.sale_id,s.sale_number,s.seller_id,s.seller_name,s.customer_id,s.total_price,
      s.total_discount,s.sale_datetime,s.business_date,s.is_return,t.name store,b.status,b.response,{BONUS_CURRENT} fresh
      FROM retail_sales s JOIN retail_stores t USING(point_id) LEFT JOIN bonus_observations b USING(point_id,sale_id)
      WHERE NOT s.deleted AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)
      ORDER BY s.point_id,s.sale_datetime,s.sale_id"""
    import json
    cards=[];same=defaultdict(list);seller_discounts=defaultdict(list)
    previous={};stats=defaultdict(Counter);returns=defaultdict(list);flags=[];missing=0
    async for r in conn.cursor(sql,a,b,pid,prefetch=500):
        pid0=r['point_id'];sid=(pid0,r['seller_id'])
        ref=dict(store=r['store'],number=r['sale_number'],point_id=str(pid0),sale_id=str(r['sale_id']),
                 seller=r['seller_name'],time=r['sale_datetime'],amount=r['total_price'])
        if r['is_return']:
            stats[sid]['returns']+=1;returns[sid].append(ref)
            if abs(r['total_price'])>=1000:flags.append(dict(reason='Возврат от 1000 ₽',**ref))
            continue
        stats[sid]['sales']+=1
        group,_,spent=classify(r)
        if group=='unknown':missing+=1
        if r['sale_datetime']:
            if group=='with_card':
                body=json.loads(r['response']) if isinstance(r['response'],str) else r['response']
                key=body.get('personalCardId')
                if str(key).isdecimal() and int(key)>0:cards.append(dict(r,personal=str(key)))
            if r['total_price']>0:
                repeats=same[sid,r['total_price']]
                repeats.append(ref)
                if len(repeats)>3:repeats.pop(0)
                if len(repeats)==3 and ref['time']-repeats[0]['time']<=timedelta(minutes=10):
                    flags.append(dict(reason='Три одинаковые суммы за 10 минут',examples=list(repeats)))
        if r['total_discount']>0:seller_discounts[sid].append(ref)
        if spent is not None and spent>=1000:flags.append(dict(reason='Списание от 1000',spent=spent,**ref))
        if r['total_discount']>0 and r['total_discount']*100>=(r['total_price']+r['total_discount'])*30:
            flags.append(dict(reason='Скидка от 30%',discount=r['total_discount'],**ref))
        if r['customer_id'] and r['sale_datetime']:
            k=(pid0,r['customer_id'])
            if k in previous and r['sale_datetime']-previous[k]['time']<=timedelta(minutes=5):
                flags.append(dict(reason='Один клиент за 5 минут',previous=previous[k],**ref))
            previous[k]=ref
    cards.sort(key=lambda r:r['sale_datetime'])
    by_card=defaultdict(list)
    for r in cards:
        by_card[r['personal'],r['business_date']].append(r)
    for v in by_card.values():
        if len(v)>=5 or len({r['seller_id'] for r in v if r['seller_id']})>=3:
            flags.append(dict(reason='Частое использование карты или три учётки за день',examples=[
                dict(store=r['store'],number=r['sale_number'],sale_id=str(r['sale_id']),time=r['sale_datetime'],
                     seller=r['seller_name'],amount=r['total_price']) for r in v[:10]]))
    for (store,sid),refs in seller_discounts.items():
        n=stats[store,sid]['sales']
        peers=[k for k in stats if k[0]==store and k[1]!=sid and k[1]]
        norm=c.ratio(sum(len(seller_discounts.get(k,[])) for k in peers),sum(stats[k]['sales'] for k in peers),100)
        rate=c.ratio(len(refs),n,100)
        if sid and n>=30 and norm is not None and rate>max(10,2*norm):
            flags.append(dict(reason='Высокая доля покупок со скидкой',rate=rate,peer=norm,examples=refs[:5]))
    for (store,sid),refs in returns.items():
        if not sid or len(refs)<3:continue
        counts=stats[store,sid]
        others=[v for k,v in stats.items() if k[0]==store and k[1]!=sid and k[1]]
        peer_n=sum(sum(v.values()) for v in others)
        rate=c.ratio(len(refs),sum(counts.values()),100)
        peer=c.ratio(sum(v['returns'] for v in others),peer_n,100)
        if peer_n>=20 and rate>2*peer:
            flags.append(dict(reason='Доля возвратов более чем вдвое выше коллег',rate=rate,peer=peer,examples=refs[:5]))
    return dict(rows=flags,reasons=Counter(x['reason'] for x in flags),unknown_bonus=missing,note='Сигналы для ручной проверки. Доля возвратов от числа продаж и возвратов.')


async def passport(a,b,pid):
    from app.services import retail_review
    if not pid:raise ValueError('Нужен один магазин')
    point=str(pid)
    network=await c.series(a,b,by='store')
    current=network.get(point)
    if not current:return dict(status='NO_SALES')
    position={}
    for metric,value in current.items():
        values=[x[metric] for x in network.values() if x.get(metric) is not None]
        if value is not None and values:
            position[metric]=dict(value=value,mean=round(sum(values)/len(values),2),stores=len(values),
                rank=1+sum(x<value if metric=='returns' else x>value for x in values))
    audit=await retail_review.review('audit',a,b,pid,'',1000,None,0)
    async with pool().acquire() as conn:
        products=await conn.fetch(desk.ITEMS,a,b,pid)
        buyers=await conn.fetchrow("""SELECT count(*) buyers,count(*) FILTER(WHERE n>1) repeated
         FROM (SELECT customer_id,count(distinct business_date) n FROM retail_sales WHERE NOT deleted AND NOT is_return
         AND customer_id IS NOT NULL AND business_date BETWEEN $1 AND $2 AND point_id=$3 GROUP BY customer_id) x""",a,b,pid)
    return dict(ranking=position,buyers=dict(buyers),products=len(products),
        bestsellers=[dict(r) for r in sorted(products,key=lambda x:-x['revenue'])[:10]],audit=audit,
        note='Место и среднее по точкам с данными, для возвратов меньше лучше. Повторные — от двух дней визитов.')


async def run(view,a,b,pid,product='',change='',weekday=-1,by='hour'):
    if view=='passport':return await passport(a,b,pid)
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        if view=='hours':return await hourly(conn,a,b,pid,weekday,by)
        if view=='draft':return await draft(conn,a,b,pid,product)
        if view=='prices':
            from datetime import date
            cut=date.fromisoformat(change) if change else None
            if cut and not a<cut<=b:raise ValueError('Нужны дни до и после изменения')
            return await prices(conn,a,b,pid,product,cut)
        if view=='retention':
            rows=await conn.fetch("""SELECT customer_id,business_date,sum(total_price) amount FROM retail_sales
             WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL AND business_date<=$1
             AND ($2::bigint IS NULL OR point_id=$2) GROUP BY customer_id,business_date""",b,pid)
            return retention(rows,a,b)
        if view!='risks':raise ValueError('Неизвестный отчёт')
        result=await risks(conn,a,b,pid)
    card=await loyalty_insights.report('signals',str(b),str(a),str(pid or ''),export_all=True)
    result['rows'].extend(card['rows'])
    return result

