"""Deterministic overview for closed retail business days."""
from calendar import monthrange
from datetime import date,timedelta
from decimal import Decimal as D
import logging

from app.db.database import pool
from app.services import period_reports as periods
from app.services import personal_followups as p
from app.services.telegram_access import BLOCKS,access
from app.services.store_calendar import opening_quality

DEFAULTS=dict(blocks=['month','shifts','stores'],point='',detail=False,threshold=15,week=True,month_day=True,four=False)
logger=logging.getLogger(__name__)


def options(state,rights):
    opts={**DEFAULTS,**state.get('digest',{})}
    opts['blocks']=[b for b in opts['blocks'] if b in rights and b in BLOCKS]
    return opts


def previous(day):
    last=day.replace(day=1)-timedelta(days=1)
    return last.replace(day=day.day) if day.day<=last.day else None


def change(x,y):
    if x is None or not y:return '—'
    return f'{(D(x)/D(y)-1)*100:+.1f}%'.replace('.',',')


def rub(n):
    return f'{n:,.0f}'.replace(',',' ')+' ₽' if n is not None else '—'


def base(rows):
    if not rows:return None
    revenue=sum((D(r['revenue']) for r in rows),D(0))
    checks=sum(r['checks'] for r in rows)
    return dict(revenue=revenue,checks=checks,average=revenue/checks if checks else None,
                returns=sum(r['returns'] for r in rows))


def render(day,rows,names,info,opts):
    start=day.replace(day=1)
    pm=previous(day)
    back=start-timedelta(days=1)
    week=day-timedelta(days=7)
    selected=opts['blocks']
    today=[r for r in rows if r['business_date']==day]
    now=base(today)
    if not now:return None
    def valid(a,b):
        if not p.ready(info,a,b):return False
        period=[r for r in rows if a<=r['business_date']<=b]
        return len({r['business_date'] for r in period})==(b-a).days+1 and not opening_quality(
            period,[{'point_id':k} for k in names],a,b)['store_dates_without_records']
    def sample(d):
        return [r for r in rows if r['business_date']==d] if d and valid(d,d) else []
    scope=names.get(opts['point'],'Сеть без РЦ') if opts['point'] else 'Сеть без РЦ'
    lines=[f"🌅 {day:%d.%m.%Y} · {scope}",f"Выручка {rub(now['revenue'])}",
           f"Чеков {now['checks']} · СЧ {p.fmt(now['average'])} ₽ · Возвраты {rub(now['returns'])}"]
    complete=valid(day,day)
    if not complete:lines.append('Есть пропуски по точкам. Сравнения и прогноз пропущены.')
    refs=[]
    if opts['week']:refs.append((week.strftime('%d.%m'),sample(week)))
    if opts['month_day']:refs.append((pm.strftime('%d.%m') if pm else 'В прошлом месяце нет такого числа',sample(pm)))
    if opts['four']:
        history=[sample(day-timedelta(days=7*i)) for i in range(1,5)]
        refs.append(('4 недели',sum(history,[]) if all(history) else []))
    if refs and complete:
        lines.append('Сравнение · выручка / чеки / СЧ')
        for name,old in refs:
            ref=base(old)
            if ref:
                n=4 if name=='4 недели' else 1
                lines.append(name+' · '+' / '.join(change(now[k],D(ref[k])/n if k!='average' else ref[k]) if ref[k] is not None else '—'
                                                for k in ('revenue','checks','average')))
            else:lines.append(name+' · нет базы')
    if 'month' in selected:
        total=base([r for r in rows if start<=r['business_date']<=day])['revenue']
        lines.append('\n📆 С начала месяца · '+rub(total))
        if valid(start,day):
            if pm and valid(back.replace(day=1),pm):
                prior=base([r for r in rows if back.replace(day=1)<=r['business_date']<=pm])
                lines.append(f"К 01–{pm:%d.%m} · "+change(total,prior['revenue']))
            forecast=total*monthrange(day.year,day.month)[1]/day.day
            lines.append('Прогноз по среднему за день · '+rub(forecast))
        else:lines.append('Неполный период · прогноз недоступен')
    if 'shifts' in selected:
        for shift,label in [('DAY','☀️ Дневная смена'),('NIGHT','🌙 Ночная смена')]:
            v=base([r for r in today if r['shift_type']==shift])
            line=label+' · '+(rub(v['revenue']) if v else 'нет записей')
            if v and opts['detail']:
                line+=f" · {v['checks']} чек. · СЧ {rub(v['average'])}"
                for key,old in refs[:2] if complete else []:
                    prior=base([r for r in old if r['shift_type']==shift])
                    if prior and key!='4 недели':line+=f" · {key} "+change(v['revenue'],prior['revenue'])
            lines.append(line)
    if 'stores' in selected or 'alerts' in selected:
        refday=week if opts['week'] else pm if opts['month_day'] else None
        old=sample(refday)
        growth=[]
        for pid,name in names.items():
            a,b=(base([r for r in part if str(r['point_id'])==pid]) for part in (today,old))
            if a and b and b['revenue']:
                growth.append((a['revenue']-b['revenue'],name,a['revenue'],b['revenue']))
        growth.sort(reverse=True)
        if 'stores' in selected and not opts['point']:
            if growth:
                lines.append(f'\n🏪 Изменения к {refday:%d.%m}')
                n=3 if opts['detail'] else 1
                for diff,name,amount,old_amount in ([r for r in growth if r[0]>0][:n]+[r for r in reversed(growth) if r[0]<0][:n]):
                    lines.append(f"{'🟢' if diff>0 else '🔴'} {name[:40]} · {rub(amount)} · {change(amount,old_amount)}")
            else:
                lines.append('\n🏪 По выручке')
                amounts=[(sum(r['revenue'] for r in today if str(r['point_id'])==k),v) for k,v in names.items() if any(str(r['point_id'])==k for r in today)]
                lines.extend(f'{name[:40]} · {rub(v)}' for v,name in sorted(amounts,reverse=True)[:3])
        if 'alerts' in selected and growth:
            count=sum(-d*100>=opts['threshold']*b for d,_,_,b in growth)
            lines.append(f"⚠️ Падение от {opts['threshold']}% к {refday:%d.%m} · точек {count}")
    return '\n'.join(lines)


async def extra(key,day,point):
    from app.services import detail_reports,loyalty_insights,campaign
    args=(day,day,int(point) if point else None,None,None)
    if key in ('sellers','products'):
        async with pool().acquire() as conn:
            if key=='sellers':
                sql="""SELECT seller_id,max(seller_name) AS name,sum(revenue)/sum(checks) AS avg
                    FROM ("""+detail_reports.PAYMENTS+""") x WHERE seller_id IS NOT NULL
                    GROUP BY seller_id HAVING sum(checks)>=10 ORDER BY avg DESC LIMIT 3"""
                rows=await conn.fetch(sql,*args)
                return '👥 СЧ по учёткам · от 10 чеков\n'+('\n'.join(f"{r['name'][:35]} · {rub(r['avg'])}" for r in rows) or 'Нет записей')
            sql="""SELECT product_key,max(name) AS name,unit,sum(quantity) AS qty FROM ("""+detail_reports.ITEMS+""") x
              GROUP BY product_key,unit HAVING sum(quantity)>0 ORDER BY sum(revenue) DESC LIMIT 3"""
            rows=await conn.fetch(sql,*args,None)
            basket=await conn.fetchval('SELECT avg(lines) FROM ('+detail_reports.BASKETS+') b',*args)
            return '📦 Топ по сумме · строк на покупку '+p.fmt(basket)+'\n'+'\n'.join(
                f"{r['name'][:35]} · {r['qty']:g} {str(r['unit'] or '')[:8]}" for r in rows)
    if key=='letters':
        lines=await campaign.ledger.read_lines(date.min,day,int(point) if point else None)
        campaign.ledger.analyze(lines)
        joined,events=campaign.timeline(lines)
        sold=sum(r['quantity'] or 0 for r in lines if r['business_date']==str(day) and not r['is_return'])
        return f"🎁 Букв {sold:g} · новых участников {sum(d==day for d in joined.values())} · комплектов {sum(e['added'] for e in events if e['day']==day)}"
    data=await loyalty_insights.report('efficiency' if key=='loyalty' else 'signals',str(day),str(day),point)
    if key=='alerts':
        async with pool().acquire() as conn:
            large=await conn.fetchval("""SELECT count(*) FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
                WHERE NOT s.deleted AND p.is_return AND abs(p.amount)>1000 AND p.business_date=$1
                AND ($2::bigint IS NULL OR p.point_id=$2)""",day,args[2])
        return f"🔎 Сигналов по картам {data['total'] if data['checked'] else '—'} · возвратов свыше 1 000 ₽ {large}"
    async with pool().acquire() as conn:
        counts=await conn.fetchrow("""WITH visits AS (
            SELECT customer_id,max(business_date) FILTER(WHERE business_date<$1) AS previous_visit
            FROM retail_sales WHERE NOT deleted AND NOT is_return AND customer_id IS NOT NULL
            AND business_date<=$1 AND point_id<>23109 AND ($2::bigint IS NULL OR point_id=$2)
            GROUP BY customer_id HAVING bool_or(business_date=$1))
            SELECT count(*) FILTER(WHERE previous_visit IS NULL) AS new_count,
                   count(*) FILTER(WHERE $1::date-previous_visit>=30) AS returned FROM visits""",day,args[2])
    r=data['summary']
    return (f"💳 С картой {r['with_card']['purchases']} · {p.fmt(r['with_card']['share_pct'])}%\n"
            f"СЧ с картой {rub(r['with_card']['average'])} · без {rub(r['without_card']['average'])}\n"
            f"К начислению {p.fmt(r['inc'])} · списано {p.fmt(r['spent'])} · {p.fmt(r['spent_pct_revenue'])}% выручки\n"
            f"Новых клиентов {counts['new_count']} · вернулись через 30+ дней {counts['returned']}")


async def build(day,opts,info):
    if not p.ready(info,day,day):return None
    point=await periods.point_filter(opts['point'])
    first=min((day.replace(day=1)-timedelta(days=1)).replace(day=1),day-timedelta(days=28))
    async with pool().acquire() as conn:
        names={str(r['point_id']):r['name'] for r in await conn.fetch('SELECT point_id,name FROM retail_stores')
               if point is None or point==r['point_id']}
        rows=await conn.fetch(periods.PAYMENTS_SQL,first,day,point)
    text=render(day,rows,names,info,opts)
    if not text:return None
    for key in ('sellers','products','loyalty','letters','alerts'):
        if key in opts['blocks']:
            try:text+='\n\n'+await extra(key,day,opts['point'])
            except Exception:
                logger.exception('Digest block failed: %s',key)
                text+='\n'+BLOCKS[key]+' · недоступно'
    return text


async def preview(uid,point_override=None):
    policy=await access(uid)
    if policy['role']=='revoked':raise PermissionError
    opts=await p.edit(uid,lambda s:options(s,policy['rights']))
    if point_override is not None:opts['point']=point_override
    day=p.closed(p.now())
    return await build(day,opts,await p.coverage()) or f'За {day:%d.%m} ожидаем загрузку и сверку.'
