"""Additional management analytics on local data, no Saby calls."""
from collections import Counter,defaultdict
from decimal import Decimal as D
from itertools import combinations
from app.services import control as c,control_insights as ci,desk,tenders,weekday_forecast
from app.db.database import pool

DAY=c.DAY
LINES=ci.ITEMS.replace('i.total_price,t.name store_name',
    'i.total_price,i.quantity,i.unit_name,s.total_price sale_amount,s.customer_id,t.name store_name')
VISITS="""WITH first_seen AS (
 SELECT customer_id,min(business_date) AS first_day FROM retail_sales WHERE NOT deleted AND NOT is_return
 AND customer_id IS NOT NULL AND business_date<=$2 GROUP BY customer_id)
 SELECT s.customer_id,s.point_id,s.business_date,s.total_price,f.first_day AS "first"
 FROM retail_sales s LEFT JOIN first_seen f USING(customer_id) WHERE NOT s.deleted AND NOT s.is_return
 AND s.business_date BETWEEN $1 AND $2 AND ($3::bigint IS NULL OR s.point_id=$3)"""


def profile():
    return dict(n=0,value=D(0),single=0,lines=0)


class Review:
    def __init__(self,a,b,product,threshold,detail):
        self.a,self.b,self.product,self.threshold,self.detail=a,b,product,threshold,detail
        self.labels={};self.pairs=Counter();self.triples=Counter();self.skipped=0
        self.segments=defaultdict(profile);self.presence=defaultdict(Counter)
        self.items=[defaultdict(Counter),defaultdict(Counter)]
        self.days=[set(),set()];self.visits=[defaultdict(set),defaultdict(set)]
        self.customers=[defaultdict(Counter),defaultdict(Counter)]
        self.first={};self.last={};self.categories=defaultdict(Counter)
        self.seller=defaultdict(Counter);self.seller_names={}
        self.bought=[set(),set()];self.favorite=defaultdict(Counter);self.stores={}
        self.product_totals=[Counter(),Counter()]

    def visit(self,r):
        i=int(r['business_date']>=self.a)
        cid=r['customer_id']
        self.days[i].add(r['business_date'])
        self.customers[i][cid][r['point_id']]+=r['total_price']
        if cid is None:return
        self.visits[i][cid].add(r['business_date'])
        self.first[cid]=r['first']
        self.last[cid]=max(self.last.get(cid,r['business_date']),r['business_date'])

    def sale(self,rows,mapping):
        r=rows[0];day=r['business_date'];i=int(day>=self.a)
        sid=(r['point_id'],r['seller_id']);cid=r['customer_id']
        self.stores[sid[0]]=r['store_name'];self.seller_names[sid]=r['seller_name']
        sale=r['sale_amount'];keys=set();cats=set()
        main=addon=False
        for line in rows:
            key,name,cat=ci.product(line,mapping)
            if ci.matches('розлив',name,cat):main=True
            elif ci.matches('снеки|рыба',name,cat):addon=True
            if not key:
                self.product_totals[i]['unidentified']+=line['total_price']
                continue
            k=key,line['unit_name'] or ''
            self.labels[k]=name
            stats=self.items[i][k]
            stats.update(qty=line['quantity'],amount=line['total_price'],n=int(k not in keys))
            keys.add(k)
            if cat:cats.add(cat.split(' / ')[0])
            if cid is not None:
                if i and self.detail=='customers':self.favorite[cid][k]+=line['total_price']
                if self.product and ci.matches(self.product,name,cat):self.bought[i].add(cid)
        if not i:return
        for cat in cats:self.categories[sid][cat]+=1
        self.seller[sid].update(n=1,lines=len(rows),eligible=int(main),both=int(main and addon))
        if self.detail not in ('baskets','audit'):return
        segments=['all','above' if sale>self.threshold else 'at_or_below']
        if cid is not None and cid in self.first:
            segments.append('new' if self.first[cid]>=self.a else 'existing')
        if self.detail=='baskets':segments.append('point:'+str(r['point_id']))
        for segment in segments:
            g=self.segments[segment]
            g['n']+=1;g['value']+=sale;g['lines']+=len(rows)
            g['single']+=int(len(keys)==1 and all(x['product_uuid'] or x['product_id'] for x in rows))
        for key in keys:self.presence[key].update(n=1,amount=sale)
        if len(keys)>20:self.skipped+=1;return
        ordered=sorted(keys)
        self.pairs.update(combinations(ordered,2))
        if self.detail=='baskets':self.triples.update(combinations(ordered,3))

    def basket_report(self):
        def top(counter):
            return [dict(products=[self.labels[k] for k in keys],purchases=n) for keys,n in counter.most_common(10)]
        groups={k:dict(**g,average=c.ratio(g['value'],g['n']),fill=c.ratio(g['lines'],g['n']),
                        single_pct=c.ratio(g['single'],g['n'],100)) for k,g in self.segments.items()}
        overall=self.segments['all']
        effects=[]
        for k,r in self.presence.items():
            n=r['n'];rest=overall['n']-n
            if min(n,rest)<10:continue
            yes=c.ratio(r['amount'],n);no=c.ratio(overall['value']-r['amount'],rest)
            effects.append(dict(name=self.labels[k],n=n,with_item=yes,without_item=no,difference=round(yes-no,2)))
        return dict(groups=groups,threshold=self.threshold,pairs=top(self.pairs),triples=top(self.triples),
                    higher_baskets=sorted([r for r in effects if r['difference']>0],key=lambda r:-r['difference'])[:10],
                    excluded_from_combinations=self.skipped,stores=self.stores,
                    basis='Сумма продажи, только покупки с товарными строками. Комбинации до 20 разных позиций. '
                          'Новые — впервые замеченные в сети в периоде. Связь со средним чеком не доказывает эффект.')

    def products(self):
        old,new=self.items
        volume=price=added=removed=unmatched=D(0)
        declines=[];gone=[]
        for k in old.keys()|new.keys():
            x,y=old.get(k,Counter()),new.get(k,Counter())
            if not x:added+=y['amount']
            elif not y:removed-=x['amount']
            else:
                effects=desk.factors(x['qty'],y['qty'],x['amount'],y['amount'])
                if effects:volume+=effects[0];price+=effects[1]
                else:unmatched+=y['amount']-x['amount']
            if x['n']>=5 and y['qty']<=x['qty']/2 and x['qty']>0:
                (declines if y else gone).append(dict(name=self.labels[k],unit=k[1],before=x['qty'],
                     after=y['qty'] if y else None,before_sales=x['amount'],after_sales=y['amount'] if y else None,
                     before_purchases=x['n'],delta_observed=y['amount']-x['amount']))
        unmatched+=self.product_totals[1]['unidentified']-self.product_totals[0]['unidentified']
        return dict(quantity_effect=round(volume,2),unit_price_effect=round(price,2),appeared=added,
                    disappeared=removed,unallocated=unmatched,
                    declines=sorted(declines,key=lambda x:x['delta_observed'])[:12],
                    no_records=sorted(gone,key=lambda x:x['delta_observed'])[:12],
                    warning='Минимум 5 покупок в базе, спад количества от 50%. Отсутствие строк не подтверждает отсутствие остатков.')

    def people(self):
        old,cur=self.customers
        missed=[];spending=[];switch=[];frequency=[];effects=Counter()
        for cid in old.keys()|cur.keys():
            before=sum(old.get(cid,{}).values());after=sum(cur.get(cid,{}).values())
            if cid is None:effects['unidentified']+=after-before;continue
            tag='new' if self.first[cid]>=self.a else 'absent' if cid not in cur else 'retained' if cid in old else 'returning'
            effects[tag]+=after-before
            n=len(self.visits[0].get(cid,()));m=len(self.visits[1].get(cid,()))
            row=dict(id=str(cid),before=before,after=after if m else None,visit_days_before=n,visit_days_after=m,
                     last=self.last[cid],gap_days=(self.b-self.last[cid]).days)
            if n>=3 and row['gap_days']>=30 and not m:
                missed.append(dict(**row,one_return=round(before/n,2)))
            if m and before>after:spending.append(row)
            if m<n:frequency.append(row)
            if n and m:
                x,y=[max(g[cid],key=g[cid].get) for g in (old,cur)]
                if x!=y:switch.append(dict(id=str(cid),previous_store=x,current_store=y))
        missed.sort(key=lambda r:-r['before'])
        fav=[dict(id=str(cid),items=[self.labels[k] for k,_ in self.favorite[cid].most_common(3)])
             for cid in sorted((k for k in cur if k is not None),key=lambda k:-sum(cur[k].values()))[:10]]
        return dict(sales_effects=effects,less_frequent=sorted(frequency,key=lambda r:r['visit_days_after']-r['visit_days_before'])[:20],
                    spend_down=sorted(spending,key=lambda r:r['after']-r['before'])[:20],
                    missing_regular=missed[:20],one_return_top20=sum(r['one_return'] for r in missed[:20]),
                    changed_favorite_store=switch[:20],switch_count=len(switch),favorites_by_spend=fav,stores=self.stores,
                    stopped_buying_product=sorted(self.bought[0]-self.bought[1])[:20] if self.product else None,
                    note='Основная точка по сумме. Регулярные — от 3 дней визитов в базе. Сценарий одного возврата по средним тратам за день визита. Давность по двум периодам.')

    def team(self,rows,cards,selected):
        totals=defaultdict(Counter);slots=defaultdict(Counter);personal=defaultdict(Counter)
        for r in rows:
            sid=(r['point_id'],r['seller_id'])
            self.seller_names[sid]=r['seller_name']
            current=r['business_date']>=self.a
            totals[sid,current].update(n=r['checks'],value=r['revenue'])
            if current and sid[1]:
                slot=(sid[0],r['shift_type'],r['business_date'].weekday())
                for g in (slots[slot],personal[sid,slot]):g.update(n=r['checks'],value=r['revenue'])
        comparison=defaultdict(Counter)
        for (sid,slot),v in personal.items():
            peers=slots[slot];other=peers['n']-v['n']
            if other and v['n']:
                comparison[sid].update(amount=(peers['value']-v['value'])*v['n']/other,n=v['n'],own=v['value'])
        for r in cards:self.seller[r['point_id'],r['seller_id']][r['group']]+=1
        branches=defaultdict(Counter);counts=Counter()
        for sid,stat in self.seller.items():
            branches[sid[0]].update(self.categories[sid]);counts[sid[0]]+=stat['n']
        out=[]
        for sid,stat in self.seller.items():
            if not sid[1] or selected and sid[1]!=selected:continue
            v=totals[sid,True];old=totals[sid,False];match=comparison[sid]
            gaps=[]
            if min(stat['n'],counts[sid[0]]-stat['n'])>=10:
                for category,n in branches[sid[0]].items():
                    own=self.categories[sid][category]
                    gap=own/stat['n']-(n-own)/(counts[sid[0]]-stat['n'])
                    gaps.append((category,round(gap*100,2)))
            gaps.sort(key=lambda t:t[1])
            weak=[x for x in gaps if x[1]<0][:3]
            out.append(dict(point_id=str(sid[0]),id=str(sid[1]),name=self.seller_names[sid],
                checks=v['n'],average=c.ratio(v['value'],v['n']),prior_average=c.ratio(old['value'],old['n']),
                matched_average=c.ratio(match['own'],match['n']),peer_average=c.ratio(match['amount'],match['n']),
                matched_checks=match['n'],fill=c.ratio(stat['lines'],stat['n']),
                snack_pct=c.ratio(stat['both'],stat['eligible'],100),snack_base=stat['eligible'],
                card_pct=c.ratio(stat['with_card'],stat['with_card']+stat['without_card'],100) if not stat['unknown'] else None,
                unknown_cards=stat['unknown'],strong_pp=[x for x in reversed(gaps) if x[1]>0][:3],weak_pp=weak,
                suggestion='Проверить предложение категории '+weak[0][0] if weak else None))
        return sorted(out,key=lambda r:-r['checks'])


def factors(rows,a):
    before,after=[desk.base([r for r in rows if (r['business_date']>=a)==flag]) for flag in (False,True)]
    result=dict(before=before,after=after)
    if before and after:
        effects=desk.factors(before['checks'],after['checks'],before['revenue'],after['revenue'])
        if effects:result.update(checks_effect=round(effects[0],2),average_effect=round(effects[1],2))
    return result


async def gaps(conn,a,b,pid):
    if not pid:return []
    sql="""WITH products AS (
    SELECT i.product_uuid,i.unit_name,max(i.name) name,count(distinct i.point_id) stores,
    count(distinct (s.point_id,s.sale_id)) purchases,sum(i.total_price) amount
    FROM retail_sale_items i JOIN retail_sales s USING(point_id,sale_id)
    WHERE NOT s.deleted AND NOT s.is_return AND NOT i.refused AND NOT i.is_return
    AND nullif(i.product_uuid,'') IS NOT NULL AND i.quantity>0 AND s.business_date BETWEEN $1 AND $2
    GROUP BY i.product_uuid,i.unit_name HAVING NOT bool_or(i.point_id=$3) AND count(distinct i.point_id)>=2)
    SELECT name,unit_name,stores,purchases,amount FROM products ORDER BY purchases DESC LIMIT 12"""
    return [dict(r) for r in await conn.fetch(sql,a,b,pid)]


async def review(view,a,b,pid,product,threshold,seller,offset,prior=None,until=None):
    from app.services.analysis_calendar import baseline,bridge
    start,last=(prior,until or a-DAY) if prior else baseline(a,b,c.p.closed(c.p.now()))
    if view=='baskets':start=a
    doc=Review(a,b,product,threshold,view)
    result=dict(previous_from=start,previous_to=last) if start<a else {}
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        mapping=(await desk.catalog.read_catalog(conn) or {}).get('mapping',{})
        async for r in conn.cursor(VISITS,start,b,pid,prefetch=800):
            if last<r['business_date']<a:continue
            doc.visit(r)
        batch=[];key=None
        async for r in conn.cursor(LINES,start,b,pid,prefetch=1000):
            if last<r['business_date']<a:continue
            newkey=r['point_id'],r['sale_id']
            if batch and newkey!=key:
                doc.sale(batch,mapping);batch=[]
            key=newkey;batch.append(r)
        if batch:doc.sale(batch,mapping)
        result['observed_days']=[len(d) for d in doc.days]
        result['coverage_warning']=len(doc.days[1])!=(b-a).days+1 or (start<a and len(doc.days[0])!=(last-start).days+1)
        if not doc.days[1]:return dict(result,status='NO_CURRENT_SALES')
        if view in ('audit','baskets'):result['baskets']=doc.basket_report()
        if view in ('audit','customers','drivers') and doc.days[0]:
            people=doc.people()
            if view=='customers':result['customers']=people
            elif view=='audit':result['customers']={k:people[k] for k in ('sales_effects','one_return_top20','switch_count')}
            else:result['customer_sale_effects']=people['sales_effects']
        if view in ('audit','products','drivers'):
            if doc.days[0]:result['item_effects']=doc.products()
            result['network_products_absent_here']=await gaps(conn,a,b,pid)
        if view in ('audit','team','drivers'):
            rows=[r for r in await conn.fetch(desk.detail.PAYMENTS,start,b,pid,None,None)
                  if not last<r['business_date']<a]
            result['payments']=factors([r for r in rows if seller is None or r['seller_id']==seller],a)
            x,y=result['payments']['before'],result['payments']['after']
            if x and y:
                result['payments']['calendar_bridge']=bridge(x['revenue'],y['revenue'],x['checks'],y['checks'],(last-start).days+1,(b-a).days+1)
            if view!='drivers':
                staff=doc.team(rows,await desk.read_sales(conn,a,b,pid),seller)
                size=6 if view=='audit' else max(1,len(staff)) if offset is None else 20
                offset=offset or 0
                result['team']=staff[offset:offset+size]
                result['next_offset']=offset+size if len(staff)>offset+size else None
                result['team_basis']='Учётки. Средний чек коллег взвешен по чекам сотрудника в той же точке, смене и дне недели. Категории в п.п. к остальным по точке.'
    if view=='audit':
        joint=await ci.joint(a,b,pid,'розлив','снеки|рыба',10,seller_id=seller)
        result['snack_scenario']={k:joint[k] for k in ('eligible','with_addon','rate','scenario_rub')}
        result['tenders']=(await tenders.read(a,b,pid))['total']
        result['actions']=['Проверить наличие товаров без продаж'] if result.get('item_effects',{}).get('no_records') else []
        if joint['scenario_rub']:result['actions'].append('Проверить предложение закуски к розливу через 7 дней')
    return result


async def report(view,start,end,point='',group_by='total',seller_id='',shift='',product='',target=0,
                 threshold=1000,offset=0,previous_from='',previous_to=''):
    a,b=c.periods.period(start,end)
    pid=await c.periods.point_filter(point)
    seller=int(seller_id) if seller_id else None
    if seller is not None and (not 0<seller<2**63 or view not in ('payments','team')):raise ValueError('Проверьте продавца')
    if shift not in ('','DAY','NIGHT') or shift and view!='payments':raise ValueError('Проверьте смену')
    if offset<0 or not 0<=target<=1e12 or not 0<=threshold<=1e10:raise ValueError('Проверьте значения')
    if product and view not in ('forecast','customers'):raise ValueError('Уточните вид аналитики товара')
    if (previous_from or previous_to) and view not in ('drivers','customers','products','team','audit'):
        raise ValueError('Сравните периоды отдельными запросами')
    prior=last=None
    if previous_from or previous_to:
        prior,last=c.periods.period(previous_from,previous_to)
        if last>=a or (a-last).days>93:raise ValueError('Нужна предшествующая база не далее 92 дней')
    if view=='payments':
        data=await tenders.read(a,b,pid,group_by,seller,shift,offset)
        data.update(group_by=group_by,seller_id=seller_id,shift=shift)
    elif view=='forecast':
        if b>c.p.closed(c.p.now()):raise ValueError('Нужен завершённый бизнес-день')
        a=b.replace(day=1)
        data=await weekday_forecast.report(b,pid,product,target)
        if not product:data['saved_forecasts']=await weekday_forecast.archive(b,pid,data['total'])
    elif view in ('audit','team','drivers','customers','products','baskets'):
        data=await review(view,a,b,pid,product,threshold,seller,offset,prior,last)
    else:raise ValueError('Неизвестный отчёт')
    return dict(view=view,date_from=a,date_to=b,point_id=point or None,source_complete=False,data=data)
