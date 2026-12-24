"""Personal reports and threshold checks. Called under the scheduler advisory lock."""
from datetime import timedelta
import asyncio
from collections import defaultdict
from app.services import desk, personal_followups as p, telegram_access as acl
from app.services.morning import base
from app.db.database import pool

REPORTS={'evening':'Вечерняя сводка','week':'Неделя','month':'Месяц','ceo':'Директорский отчёт по понедельникам',
         'team':'Продавцы за неделю','buyers':'Клиенты за неделю','watch':'Отклонения за день'}
RULES={'revenue':('Падение выручки, %',15),'average':('Падение среднего чека, %',10),
       'checks':('Падение числа чеков, %',15),'returns':('Рост возвратов, %',30),
       'cards':('Снижение доли карт, п.п.',10),'empty':('Нет продаж популярного товара, дней',3),
       'plan':('Отставание от плана, %',10),
       'bonus_spike':('Разовое списание от, баллов',1000),
       'snacks':('Падение доли закусок к розливу, п.п.',10),
       'seller_drop':('Падение среднего чека продавца, % (от 10 чеков)',20)}


def defaults():
    return dict(times={k:None for k in REPORTS},limits={k:None for k in RULES})


def period(kind,local):
    today=local.date()
    if kind=='evening':return today,today
    if kind=='watch':return today-desk.DAY,today-desk.DAY
    if kind=='month':
        last=today.replace(day=1)-desk.DAY
        return last.replace(day=1),last
    last=today-timedelta(days=today.weekday()+1)
    return last-6*desk.DAY,last


def due(state,local):
    if not state['enabled']:return None
    cfg=state.get('routines') or defaults()
    times=dict(cfg['times'])
    for key,item in state.get('control',{}).items():
        if item['kind']!='memory' and item['enabled']:times['custom:'+key]=item['time']
    for kind,time in times.items():
        if not time or local.strftime('%H:%M')<time:continue
        custom=state.get('control',{}).get(kind.removeprefix('custom:')) if kind.startswith('custom:') else None
        if custom:
            mode=custom['cadence']
            if mode=='month':a,b=period('month',local)
            else:
                b=local.date()-desk.DAY
                if mode=='week':b-=timedelta(days=(local.weekday()-custom['weekday'])%7)
                a=b-timedelta(days=6 if mode=='week' else 0)
        else:a,b=period(kind,local)
        item=state.get('deliveries',{}).get(kind,{})
        if item.get('day')==str(b):
            if item.get('status')!='retry' or item['at']>local.isoformat():continue
        elif custom:
            if mode=='month' and local.day!=1:continue
            if mode=='week' and local.weekday()!=custom['weekday']:continue
        elif kind=='month' and local.day!=1:continue
        elif kind in ('week','team','buyers','ceo') and local.weekday()!=0:continue
        if kind=='ceo':
            return kind,a,b,state.get('digest',{}).get('point',''),dict(sections=cfg.get('sections'),
                tasks=[dict(id=x['id'],status=x['status'],store=x.get('store'),point_id=x.get('point_id'),
                    date_to=x.get('date_to'),result=x.get('result')) for x in state['tasks'].values() if x['status']=='DONE'])
        if kind=='watch' and not any(cfg['limits'].values()):continue
        if custom:return kind,a,b,custom['point'],custom
        return kind,a,b,state.get('digest',{}).get('point',''),cfg


def thresholds(a,b,limits,plan=None,shares=None):
    flags=[]
    for k in ('revenue','average','checks','returns'):
        if not limits.get(k) or not a or not b or a[k] is None or not b[k]:continue
        diff=(a[k]-b[k])*100/b[k]
        if (diff if k=='returns' else -diff)>=limits[k]:
            flags.append(f"{RULES[k][0].split(',')[0]} {diff:+.1f}%")
    if limits.get('plan') and a and plan and (plan-a['revenue'])*100>=limits['plan']*plan:
        flags.append(f"План выполнен на {100*a['revenue']/plan:.1f}%")
    if limits.get('cards') and shares and shares[1]-shares[0]>=limits['cards']:
        flags.append(f"Доля карт {shares[0]-shares[1]:+.1f} п.п.")
    return flags


def share(rows):
    if not rows or any(r['group']=='unknown' for r in rows):return None
    return desk.D(100)*sum(r['group']=='with_card' for r in rows)/len(rows)


async def watch(day,point_id,limits,info):
    point=await desk.periods.point_filter(point_id)
    prev=day-7*desk.DAY
    n=limits.get('empty')
    start=day-(n-1)*desk.DAY if n else day
    if not p.ready(info,prev,prev) or (n and not p.ready(info,start-14*desk.DAY,day)):return None
    names={int(r['point_id']):r['name'] for r in (await desk.periods.stores())['stores']}
    async with pool().acquire() as conn, conn.transaction(isolation='repeatable_read',readonly=True):
        rows=await conn.fetch(desk.periods.PAYMENTS_SQL,min(prev,start-14*desk.DAY if n else day),day,point)
        plans=await conn.fetch(desk.PLAN,day,day,point) if limits.get('plan') else []
        cards=defaultdict(list)
        if limits.get('cards'):
            for d in (prev,day):
                for r in await desk.read_sales(conn,d,d,point):cards[d,r['point_id']].append(r)
        absent=defaultdict(list)
        if n:
            for r in await conn.fetch("""WITH products AS (
                SELECT i.point_id,i.product_uuid,max(i.name) product,
                count(distinct i.sale_id) FILTER(WHERE s.business_date<$2) freq,
                count(*) FILTER(WHERE s.business_date>=$2) recent
                FROM retail_sale_items i JOIN retail_sales s USING(point_id,sale_id)
                WHERE NOT s.deleted AND NOT s.is_return AND NOT i.is_return AND NOT i.refused
                AND nullif(i.product_uuid,'') IS NOT NULL AND i.quantity>0
                AND s.business_date BETWEEN $1 AND $3 AND ($4::bigint IS NULL OR i.point_id=$4)
                GROUP BY i.point_id,i.product_uuid)
                SELECT * FROM (SELECT *,row_number() OVER(PARTITION BY point_id ORDER BY freq DESC,product_uuid) pos
                FROM products WHERE freq>=10) t WHERE pos<=10 AND recent=0""",start-14*desk.DAY,start,day,point):
                absent[r['point_id']].append(r['product'])
    parts=[]
    extra=await extra_signals(day,prev,point,limits)
    for pid,name in names.items():
        if point and point!=pid:continue
        store=[r for r in rows if r['point_id']==pid]
        a,b=([r for r in store if r['business_date']==d] for d in (day,prev))
        ratios=[share(cards[d,pid]) for d in (day,prev)]
        plan=desk.plan_total(a,plans) if {r['shift_type'] for r in a}=={'DAY','NIGHT'} else None
        flags=thresholds(base(a),base(b),limits,plan,ratios if None not in ratios else None)
        flags.extend(extra[pid])
        if absent[pid] and len({r['business_date'] for r in store if r['business_date']>=start-14*desk.DAY})==n+14:
            flags.append(f"Без продаж {n} дн. · "+', '.join(absent[pid]))
        if flags:parts.append(desk.lines(name,flags))
    return f"🔔 {day:%d.%m} к {prev:%d.%m}\n\n"+'\n\n'.join(parts) if parts else ''


async def compose(job):
    kind,a,b,point,cfg=job
    if kind!='evening':
        info=await p.coverage()
        if str(b)>info['closed_through'] or not p.ready(info,a,b):return None
        if kind=='watch':return await watch(b,point,cfg['limits'],info)
        if kind=='ceo':
            from app.services.board import weekly,SECTIONS
            return await weekly(a,b,point,cfg.get('sections') or SECTIONS,cfg['tasks'])
        if kind.startswith('custom:'):
            from app.services.control import custom
            return await custom(cfg,a,b)
    view={'team':'sellers','buyers':'clients','evening':'home'}.get(kind,'stores')
    data=await desk.report(view,str(a),str(b),point)
    parts=data['sections']
    if kind in ('week','month'):
        parts=[s for s in parts if not s.startswith(('Стали ходить','Нет новых визитов','Ниже по среднему','Товары ·'))]
    if kind in ('team','buyers'):
        parts=['\n'.join(s.splitlines()[:6]) for s in parts]
    return REPORTS[kind]+' · '+data['title']+'\n\n'+'\n\n'.join(parts)


async def deliver(bot,uid,job):
    kind,a,b,point,cfg=job
    def record(state,status):
        local=p.local(p.now())
        if due(state,local)!=job:return False
        state.setdefault('deliveries',{})[kind]=dict(day=str(b),status=status,at=(local+timedelta(minutes=30)).isoformat())
        return True
    try:
        text=await asyncio.wait_for(compose(job),180)
    except Exception:
        p.logger.exception('Routine calculation failed')
        text=None
    if (await acl.access(uid))['role'] not in ('owner','full'):return
    status='retry' if text is None else 'sending' if text else 'quiet'
    if not await p.edit(uid,lambda s:record(s,status)) or not text:return
    def finish(state):
        row=state.get('deliveries',{}).get(kind)
        if row and row['day']==str(b):row['status']='sent'
    try:
        if kind.startswith('custom:') and len(text.encode('utf-16-le'))>8000:
            from aiogram.types import BufferedInputFile
            await bot.send_document(uid,BufferedInputFile(text.encode('utf-8-sig'),filename=f'report-{b}.txt'))
            await p.edit(uid,finish)
            return
        if len(text.encode('utf-16-le'))>8000:
            text=text[:1900].rsplit('\n',1)[0]+'\n… Полный отчёт в Mini App'
        await bot.send_message(uid,text,parse_mode=None)
        await p.edit(uid,finish)
    except Exception:
        p.logger.exception('Uncertain routine delivery, skipped retry')


async def extra_signals(day,prev,point,limits):
    from app.services import control_insights as ci
    flags=defaultdict(list)
    if limits.get('snacks'):
        observed=[]
        for d in (prev,day):
            data=await ci.joint(d,d,point,'розлив','снеки|рыба',10)
            observed.append({int(x['point_id']):x['rate'] for x in data['stores'] if x['rate'] is not None})
        old,new=observed
        for pid in old.keys() & new.keys():
            if round(old[pid]-new[pid],2)>=limits['snacks']:
                flags[pid].append(f"Закуски к розливу · {old[pid]}% → {new[pid]}%")
    if limits.get('bonus_spike') or limits.get('seller_drop'):
        async with pool().acquire() as conn,conn.transaction(readonly=True):
            if limits.get('bonus_spike'):
                counts=defaultdict(int)
                for r in await desk.read_sales(conn,day,day,point):
                    if r['group']=='with_card' and r['spent'] is not None and r['spent']>=limits['bonus_spike']:
                        counts[r['point_id']]+=1
                for pid,n in counts.items():flags[pid].append(f"Списания от {limits['bonus_spike']} баллов · {n}")
            if limits.get('seller_drop'):
                observed=[]
                for d in (prev,day):
                    rows=await conn.fetch(desk.detail.PAYMENTS,d,d,point,None,None)
                    observed.append({(r['point_id'],r['seller_id'],r['shift_type']):r for r in rows
                                     if r['seller_id'] and r['checks']>=10})
                old,new=observed
                for key in old.keys() & new.keys():
                    a,b=(r['revenue']/r['checks'] for r in (old[key],new[key]))
                    if a and 100*(a-b)>=limits['seller_drop']*a:
                        flags[key[0]].append(f"{new[key]['seller_name']} · средний чек {(b-a)*100/a:+.1f}%")
    return flags
