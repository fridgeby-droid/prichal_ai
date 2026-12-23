"""Local daily bonus coverage and bounded repair of stale successful observations."""
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from time import monotonic

from app.config import get_settings
from app.db.database import pool
from app.services import bonus_load, saby_maintenance as maintenance
from app.services.bonus_identity import BONUS_CURRENT

KEY='maintenance:bonus-history:v1'
PAUSE=KEY+':paused'
NOTICE=KEY+':sent'
FIELDS=('eligible','current','changed','missing','errors','unsupported')
# No raw JSON in this discovery query. Recheck a day when either side is updated.
INDEX="""SELECT s.business_date AS day, count(*) AS eligible,
    max(s.synced_at) AS sale_write,max(b.attempted_at) AS bonus_write,
    count(*) FILTER(WHERE b.point_id IS NULL) AS missing
    FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
    WHERE NOT s.deleted AND NOT s.is_return AND s.customer_id IS NOT NULL
      AND s.business_date IS NOT NULL AND ($1::date IS NULL OR s.business_date >= $1)
      AND ($2::date IS NULL OR s.business_date <= $2)
      AND ($3::bigint IS NULL OR s.point_id=$3) GROUP BY s.business_date"""
AUDIT=f"""SELECT s.point_id, count(*) AS eligible,
    count(*) FILTER(WHERE b.status='OK' AND {BONUS_CURRENT}) AS current_count,
    count(*) FILTER(WHERE b.status='OK') AS saved,
    count(*) FILTER(WHERE b.point_id IS NULL) AS missing,
    count(*) FILTER(WHERE b.status='ERROR') AS errors,
    count(*) FILTER(WHERE b.status='UNSUPPORTED') AS unsupported,
    max(s.synced_at) AS sale_write,max(b.attempted_at) AS bonus_write
    FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
    WHERE NOT s.deleted AND NOT s.is_return AND s.customer_id IS NOT NULL
      AND s.business_date=$1 AND ($2::bigint IS NULL OR s.point_id=$2)
    GROUP BY s.point_id"""


def now():
    return datetime.now(timezone.utc)


def signature(rows):
    return [sum(r['eligible'] for r in rows),sum(r['missing'] for r in rows),
            *[str(max((r[k] for r in rows if r[k]),default=None)) for k in ('sale_write','bonus_write')]]


async def audit(conn,day,point=None):
    rows=await conn.fetch(AUDIT,date.fromisoformat(day),point)
    return dict(mark=signature(rows),points={str(r['point_id']):[
        r['eligible'],r['current_count'],r['saved']-r['current_count'],r['missing'],
        r['errors'],r['unsupported']] for r in rows})


def totals(counter):
    data={k:counter[k] for k in FIELDS}
    data['coverage_pct']=round(100*counter['current']/counter['eligible'],2) if counter['eligible'] else None
    return data


def aggregate(days):
    months=defaultdict(Counter)
    stores=defaultdict(lambda:defaultdict(Counter))
    counts=Counter()
    for day,entry in sorted(days.items()):
        for pid,row in entry['points'].items():
            values=dict(zip(FIELDS,row))
            counts.update(values)
            months[day[:7]].update(values)
            stores[day[:7]][pid].update(values)
    return dict(total=totals(counts),months={m:dict(**totals(c),points={
        pid:totals(val) for pid,val in stores[m].items()}) for m,c in months.items()})


async def history(start=None,end=None,point=None):
    # Explicit CLI audit never changes checkpoints or contacts Saby.
    async with pool().acquire() as conn:
        index=await conn.fetch(INDEX,start,end,point)
        days={}
        for row in sorted(index,key=lambda r:r['day']):
            day=str(row['day'])
            days[day]=await audit(conn,day,point)
    return dict(mode='LOCAL_AUDIT',saby_requests_made=0,days=len(days),
                **aggregate(days),source_complete=False)


def summary(state):
    result=aggregate(state.get('days',{}))
    remaining=result['total']['changed']
    samples=state.get('rates',[])
    seconds=sum(r[1] for r in samples)
    saved=sum(r[0] for r in samples)
    rate=round(3600*saved/seconds,1) if seconds>0 and saved else None
    pending=state.get('pending_days',0)
    return dict(**result,status=state.get('status','NOT_STARTED'),updated=state.get('updated'),
        checked_days=len(state.get('days',{})),pending_days=pending,
        saved=state.get('saved',0),current_day=state.get('current_day'),rate=rate,
        eta_hours=round(remaining/rate,2) if remaining and rate and not pending and state.get('status')=='REPAIRING' else None,
        last_error=state.get('last_error'),source_complete=False)


async def load_state(key):
    async with pool().acquire() as conn:
        return maintenance.decode(await conn.fetchval('SELECT value FROM app_meta WHERE key=$1',key))


async def dashboard():
    cfg=get_settings()
    state=await load_state(KEY) or {}
    return dict(**summary(state),paused=bool(await load_state(PAUSE)),
                enabled=cfg.auto_sync_enabled and cfg.auto_sources_enabled and cfg.auto_bonus_repair_enabled)


def refresh_index(state,index):
    days=state.setdefault('days',{})
    markers={str(r['day']):signature([r]) for r in index}
    for day in list(days):
        if days[day]['mark']!=markers.get(day):del days[day]
    pending=sorted(markers.keys()-days.keys(),reverse=True)
    state['pending_days']=len(pending)
    return pending


def stale_days(state,stamp):
    days=sorted((day for day,entry in state['days'].items()
                   if any(r[2] for r in entry['points'].values())
                   and state.get('retry',{}).get(day,'')<=stamp.isoformat()),reverse=True)
    return sorted(days,key=lambda day:state.get('retry',{}).get(day,''))


async def checkpoint(state,status):
    state.update(status=status,updated=now().isoformat())
    await maintenance.save(KEY,state)


async def cycle(settings):
    """Called under both scheduler and maintenance locks. One day per repair batch."""
    if await load_state(PAUSE):return {'status':'COMPLETED','phase':'PAUSED'}
    state=await load_state(KEY) or {}
    state['current_day']=None
    started=monotonic()
    async with pool().acquire() as conn:
        index=await conn.fetch(INDEX,None,None,None)
        pending=refresh_index(state,index)
        for day in pending[:14]:
            state['days'][day]=await audit(conn,day)
            state['pending_days']-=1
            if monotonic()-started>25:break
        new=any(r['missing'] for r in index)
    remaining=aggregate(state['days'])['total']['changed']
    if remaining:state['active']=True
    if state['pending_days']:
        phase='SCANNING'
    elif new:
        phase='WAITING_NEW'
    elif not remaining:
        phase='COMPLETE'
        if state.pop('active',False):
            state['completed']=dict(id=now().isoformat(),saved=state.get('saved',0))
        state.update(retry={},rotation={},last_error=None,rates=[],batch_time=None,cooldown='')
    elif state.get('cooldown','')>now().isoformat():
        phase='DEFERRED'
    else:
        ready=stale_days(state,now())
        if not ready:
            phase='DEFERRED'
        else:
            day=ready[0]
            state['current_day']=day
            await checkpoint(state,'REPAIRING')
            start=date.fromisoformat(day)
            cursor=state.setdefault('rotation',{}).setdefault(day,[])
            result=await bonus_load.load(start,start,limit=min(50,max(1,settings.auto_bonus_batch_size)),
                                         max_seconds=90,queue_mode='changed',coordinated=True,rotation=cursor)
            async with pool().acquire() as conn:
                state['days'][day]=await audit(conn,day)
            saved=result.get('saved',0)
            state['saved']=state.get('saved',0)+saved
            stamp=now()
            prior=state.get('batch_time')
            if prior:
                elapsed=(stamp-datetime.fromisoformat(prior)).total_seconds()
                if elapsed>0:state['rates']=(state.get('rates',[])+[[saved,elapsed]])[-12:]
            state['batch_time']=stamp.isoformat()
            if result.get('errors'):
                state.setdefault('retry',{})[day]=(stamp+timedelta(hours=1)).isoformat()
                state['last_error']=result.get('error','RECHECK_FAILED')
                if result.get('status')=='STOPPED':
                    state['cooldown']=(stamp+timedelta(hours=1)).isoformat()
                phase='DEFERRED'
            else:
                state.setdefault('retry',{}).pop(day,None)
                state['rotation'].pop(day,None)
                state['last_error']=None
                phase='REPAIRING'
    await checkpoint(state,phase)
    # A final clean inventory pass is required before notification.
    return dict(status='PENDING' if phase in ('SCANNING','REPAIRING') else 'COMPLETED',phase=phase)


async def notify(bot):
    owner=get_settings().telegram_owner_id
    if not owner:return
    state=await load_state(KEY) or {}
    done=state.get('completed')
    if not done or state.get('status')!='COMPLETE' or await load_state(PAUSE):return
    if await load_state(NOTICE)==done['id']:return
    # Reserve once before sending. A crash during Telegram delivery must not cause duplicates.
    async with pool().acquire() as conn:
        claimed=await conn.fetchval("""INSERT INTO app_meta(key,value,updated_at) VALUES($1,$2::jsonb,now())
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()
            WHERE app_meta.value IS DISTINCT FROM excluded.value RETURNING true""",NOTICE,json.dumps(done['id']))
    if claimed:
        count=aggregate(state['days'])['total']
        await bot.send_message(owner,f"💳 Перепроверка бонусов завершена\nУстаревших ответов · 0\n"
            f"Актуальных ответов · {count['current']} из {count['eligible']}\n"
            f"Ошибки Saby · {count['errors']} · неподдерживаемые · {count['unsupported']}",parse_mode=None)

