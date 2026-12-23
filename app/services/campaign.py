"""Показатели акции по локальным продажам. Публичный вход только через разрешённый личный чат."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from app.db.database import pool
from app.services import letter_ledger as ledger, personal_followups as personal
from scripts.diagnose_serials import PRODUCTS

LABELS = {'stores':'🏪 Рейтинг магазинов','sellers':'👥 Рейтинг продавцов',
          'daily':'📅 Динамика по дням','impact':'📊 Чек и посещения','issues':'🔎 Проверка операций'}


def timeline(lines):
    """Пересчёт по подтверждённым экземплярам, оставшимся после возвратов."""
    first, events = {}, []
    counts = defaultdict(Counter)
    for x in sorted(lines,key=lambda x:(x['business_date'], x['time'] is None, x['time'], x['point_id'], x['sale_id'])):
        cid=x['customer_id']
        if not cid or x['is_return']:
            continue
        if x['quantity'] and x['quantity']>0:
            first.setdefault(cid,date.fromisoformat(x['business_date']))
        if not x['active']:
            continue
        bucket=counts[cid]
        before=min(bucket[p] for p in PRODUCTS)
        bucket[x['product']]+=len(x['active'])
        after=min(bucket[p] for p in PRODUCTS)
        if after>before:
            events.append(dict(cid=cid,name=x['customer'],day=date.fromisoformat(x['business_date']),
                               time=x['time'],store=x['store'],number=after,added=after-before))
    return first,events


def daily(lines,start,end):
    first,events=timeline(lines)
    joined=Counter(first.values())
    sets=Counter()
    for e in events:
        sets[e['day']]+=e['added']
    if not first:
        return []
    day=max(start,min(first)) if start==date.min else start
    rows=[]
    while day<=end:
        rows.append(dict(day=str(day),new=joined[day],sets=sets[day]))
        day+=timedelta(days=1)
    return rows[::-1]


def ranking(lines,view):
    groups={}
    for x in lines:
        key=x['point_id'] if view=='stores' else x['seller_id']
        name=x['store'] if view=='stores' else x['seller']
        row=groups.setdefault(key,dict(id=key,name=name if key else 'Без ID',sold=0,returns=0,
                                       verified=0,unknown_rows=0))
        q=x['quantity']
        if q is None or q<0 or int(q)!=q:
            row['unknown_rows']+=1
        else:
            row['returns' if x['is_return'] else 'sold']+=int(q)
        row['verified']+=len(x['active'])
    return sorted(groups.values(),key=lambda r:(-r['sold'],str(r['id'])))


def anomalies(lines):
    sales={(x['product'],sn) for x in lines if not x['is_return'] for sn in x['serials'] or []}
    rows=[]
    for x in lines:
        flags=[v for v in x['notes'].split(', ') if v and v!='Есть отметка возврата']
        if x['is_return'] and any((x['product'],sn) not in sales for sn in x['serials'] or []):
            flags.append('Возврат без найденной продажи')
        if not x['seller_id']:
            flags.append('Без ID продавца')
        if flags:
            rows.append(dict(day=x['business_date'],store=x['store'],point_id=x['point_id'],
                             sale_id=x['sale_id'],receipt=x['sale_number'],product=x['product'],
                             serials=x['serials'],flags=flags))
    return rows[::-1]


# Пары одинаковой длины для одной и той же группы, без дня первой покупки буквы.
PAIRS="""
WITH cohort AS (SELECT * FROM unnest($1::bigint[], $2::date[]) AS c(cid,joined)),
days AS (
 SELECT cid,joined,s.business_date AS d,sum(s.total_price) AS amount,count(*) AS n
 FROM cohort JOIN retail_sales s ON s.customer_id=cid
 WHERE NOT s.deleted AND NOT s.is_return AND s.point_id<>23109
 AND ($3::bigint IS NULL OR s.point_id=$3)
 AND s.business_date BETWEEN joined-28 AND joined+28 AND s.business_date<>joined
 GROUP BY cid,joined,s.business_date
)
SELECT d>joined AS after_join,sum(amount) AS amount,sum(n) AS purchases,count(*) AS visits
FROM days GROUP BY 1
"""


async def impact(lines,start,end,point):
    first,_=timeline(lines)
    cohort={int(k):v for k,v in first.items() if start<=v<=end}
    async with pool().acquire() as conn:
        low,high=await conn.fetchrow("""SELECT min(business_date),max(business_date) FROM retail_sales
            WHERE NOT deleted AND point_id<>23109 AND ($1::bigint IS NULL OR point_id=$1)""",point)
        high=min(high,personal.closed(personal.now()),end) if high else None
        eligible={k:v for k,v in cohort.items() if low and high and low<=v-timedelta(days=28)
                  and v+timedelta(days=28)<=high}
        result=dict(participants=len(cohort),eligible=len(eligible),window_days=28)
        if not eligible:
            return result
        data={r['after_join']:r for r in await conn.fetch(PAIRS,list(eligible),list(eligible.values()),point)}
    for side,key in ((False,'before'),(True,'after')):
        r=data.get(side)
        result[key]=dict(average=round(r['amount']/r['purchases'],2) if r else None,
                         purchases=int(r['purchases']) if r else 0,
                         visit_days_per_customer=round(Decimal(r['visits'] if r else 0)/len(eligible),2))
    for metric in ('average','visit_days_per_customer'):
        a,b=(result[k][metric] for k in ('before','after'))
        result[metric+'_change_pct']=round((b/a-1)*100,2) if a and b is not None else None
    return result


async def report(actor,view,start='',end='',point_id='',offset=0):
    personal.require_actor(actor)
    if view not in LABELS or offset<0:
        raise ValueError('Проверьте раздел и страницу.')
    today=personal.local(personal.now()).date()
    a,b=ledger.dates(start or date.min.isoformat(),end or today.isoformat())
    point=await ledger.point_filter(point_id)
    lines=await ledger.read_lines(date.min,b,point)
    ledger.analyze(lines)
    base=dict(view=view,date_from=start or None,date_to=str(b),point_id=str(point) if point else None)
    if not lines:
        return dict(**base,status='NO_LOCAL_RECORDS')
    period=[x for x in lines if x['business_date']>=str(a)]
    if view=='impact':
        return dict(**base,status='OK',**await impact(lines,a,b,point))
    if view=='daily':
        rows=daily(lines,a,b)
        base.update(new=sum(r['new'] for r in rows),sets=sum(r['sets'] for r in rows))
    elif view=='issues':
        rows=[r for r in anomalies(lines) if r['day']>=str(a)]
    else:
        rows=ranking(period,view)
    size=10
    return dict(**base,status='OK' if period else 'NO_LOCAL_RECORDS',total=len(rows),
                rows=rows[offset:offset+size],next_offset=offset+size if len(rows)>offset+size else None)


def render(result,offset=0):
    view=result['view']
    text=[LABELS[view],(result['date_from'] or 'Начало истории')+' — '+result['date_to']]
    if result['status']!='OK':
        return '\n'.join(text+['Нет записей за период.'])
    if view=='impact':
        text.append(f"Полные окна по границам истории у {result['eligible']} из {result['participants']} участников.")
        if result['eligible']:
            text.append('28 дней до и после первой покупки буквы, без дня покупки')
            for k,title in [('average','Средняя покупка, ₽'),('visit_days_per_customer','Дней посещения на человека')]:
                a,b=(result[t][k] for t in ('before','after'))
                delta=result[k+'_change_pct']
                text.append(f"{title} · {a if a is not None else '—'} → {b if b is not None else '—'}"+
                            (f' ({delta:+}%)' if delta is not None else ''))
            text.append('Сравнение по локальным продажам. Причина изменения не установлена.')
    elif view=='daily':
        text.extend([f"Новых участников {result['new']} · комплектов без возврата {result['sets']}",
                     'Дата · новые · комплекты'])
        text.extend(f"{r['day']} · {r['new']} · {r['sets']}" for r in result['rows'])
    elif view=='issues':
        text.append(f"Строк для проверки · {result['total']}")
        for r in result['rows']:
            serials=', '.join(r['serials'] or [])
            text.append(f"{r['day']} · {str(r['store'])[:40]} · №{str(r['receipt'] or r['sale_id'])[:24]}\n"+
                        f"{r['product']} {serials[:60]} · {', '.join(r['flags'])}")
    else:
        text.append('Продано · возвраты · подтверждено без возврата')
        for i,r in enumerate(result['rows'],offset+1):
            text.append(f"{i}. {str(r['name'] or r['id'])[:52]} · {r['sold']} / {r['returns']} / {r['verified']}"+
                        (f" · без количества {r['unknown_rows']}" if r['unknown_rows'] else ''))
    return '\n'.join(text)

def reserve(state,run,events):
    """Атомарная отметка перед отправкой. Повторный запуск не дублирует уведомление."""
    if not state.get('enabled') or not state.get('letters_enabled') or not state.get('letters_since'):
        return []
    if state.get('letters_run')==run:
        return []
    since=personal.local(datetime.fromisoformat(state['letters_since'])).replace(tzinfo=None)
    seen=state.setdefault('letter_records',{})
    alerts=[]
    for event in events:
        cid=event['cid']
        if event['number']<=seen.get(cid,0):
            continue
        seen[cid]=event['number']
        if event['time'] and event['time']>=since:
            alerts.append(event)
    state['letters_run']=run
    return alerts


async def notify(bot,users):
    if not users:
        return
    async with pool().acquire() as conn:
        run=await conn.fetchval("""SELECT CASE WHEN status='OK' AND finished_at IS NOT NULL THEN id END
            FROM sync_runs ORDER BY id DESC LIMIT 1""")
    if not run or all(previous==run for previous in users.values()):
        return
    today=personal.local(personal.now()).date()
    lines=await ledger.read_lines(date.min,today,None)
    ledger.analyze(lines)
    _,events=timeline(lines)
    for uid,previous in users.items():
        if previous==run:
            continue
        from app.services.telegram_access import access,member
        if (await access(uid))['role'] not in ('full','owner'):continue
        with member(uid):
            alerts=await personal.edit(uid,lambda s:reserve(s,run,events))
            for i in range(0,len(alerts),10):
                prefs=await personal.edit(uid,lambda s:s.get('enabled') and s.get('letters_enabled'))
                if not prefs:
                    break
                text=['🎁 Собрано слово ПРИЧАЛ']
                for event in alerts[i:i+10]:
                    text.append(f"{str(event['name'] or 'Покупатель')[:70]} · ID {event['cid']}\n"+
                                f"Комплектов {event['number']} · {str(event['store'])[:60]} · {event['time']:%d.%m %H:%M}")
                try:
                    await bot.send_message(uid,'\n\n'.join(text),parse_mode=None)
                except Exception:
                    personal.logger.warning('Letter notification delivery unconfirmed')
