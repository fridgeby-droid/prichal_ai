"""Local diagnostics. Do not start an import or disclose receipts or customer data."""
import json
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from app.config import get_settings
from app.db.database import pool
from app.services import auto_sources, bonus_history, saby_maintenance as maintenance

NOTICE_KEY = 'maintenance:health:notice:v1'
LABELS = {'sales':'Продажи', 'catalog':'Каталог', 'stores':'Магазины', 'prices':'Прайсы',
          'reconcile':'Сверка', 'bonuses_new':'Новые бонусы', 'bonus_history':'История бонусов',
          'bonuses_errors':'Повтор ошибок бонусов'}


def memory():
    data={}
    for field,filename in [('used','memory.current'),('limit','memory.max')]:
        try:
            data[field]=round(int((Path('/sys/fs/cgroup')/filename).read_text())/1048576,1)
        except (OSError,ValueError):
            pass
    try:
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith(('VmRSS:', 'VmHWM:')):
                data['rss' if line.startswith('VmRSS') else 'peak']=round(int(line.split()[1])/1024,1)
    except (OSError,ValueError,IndexError):
        pass
    return data


def describe(jobs,history,settings,now):
    sources=[]
    warnings=[]
    for name,label in LABELS.items():
        job=jobs.get(name,{})
        status=job.get('status','UNKNOWN')
        last=auto_sources.timestamp(job.get('last_success_at'))
        start=auto_sources.timestamp(job.get('started_at'))
        limit=job.get('timeout_seconds') or (7200 if name=='sales' else 1200 if name=='catalog' else 900 if name=='prices' else 300)
        running=round((now-start).total_seconds()) if status=='RUNNING' and start else None
        stale=running is not None and running>limit+120
        enabled=settings.auto_sync_enabled and (name=='sales' or settings.auto_sources_enabled)
        if name=='prices':enabled=enabled and bool(settings.saby_price_list_point_ids.strip())
        if name=='bonus_history':enabled=enabled and settings.auto_bonus_repair_enabled
        if enabled:
            if stale:warnings.append(label+' · превышено время выполнения')
            elif status in ('ERROR','INTERRUPTED','REVIEW'):warnings.append(label+' · нужна проверка')
            elif name in ('sales','prices','stores','catalog') and last and (now-last).total_seconds()>2*auto_sources.interval(name,settings)+limit:
                warnings.append(label+' · давно не было успешного обновления')
        sources.append(dict(name=label,status=status,enabled=bool(enabled),last_ok=job.get('last_success_at'),
                            seconds=running if running is not None else job.get('elapsed_seconds'),
                            code=job.get('error_code'),stage=job.get('price_stage') or (job.get('result') or {}).get('current_stage')))
    counts=history['total']
    if (settings.auto_sync_enabled and settings.auto_sources_enabled and settings.auto_bonus_repair_enabled
            and history['status']=='COMPLETE' and not history.get('pending_days')
            and counts['coverage_pct'] is not None and counts['coverage_pct']<settings.bonus_min_coverage_pct):
        warnings.append('Покрытие покупок бонусными ответами ниже порога')
    return dict(sources=sources,warnings=warnings,bonus=counts,bonus_at=history.get('updated'),
                coverage_limit=settings.bonus_min_coverage_pct,memory_mib=memory(),alerts=settings.ai_health_alerts)


async def snapshot():
    jobs=await auto_sources.read_state(auto_sources.KEY) or {}
    history=bonus_history.summary(await bonus_history.load_state(bonus_history.KEY) or {})
    return describe(jobs,history,get_settings(),datetime.now(timezone.utc))


_next=0
async def alert(bot,settings):
    global _next
    if not settings.ai_health_alerts or not settings.telegram_owner_id or monotonic()<_next:return
    _next=monotonic()+900
    report=await snapshot()
    if not report['warnings']:return
    # At most one owner notification per day, including across restarts.
    stamp=datetime.now(timezone.utc).date().isoformat()
    async with pool().acquire() as conn:
        sent=await conn.fetchval("""INSERT INTO app_meta(key,value,updated_at) VALUES($1,$2::jsonb,now())
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()
            WHERE app_meta.value IS DISTINCT FROM excluded.value RETURNING true""",NOTICE_KEY,json.dumps(stamp))
    if sent:
        await bot.send_message(settings.telegram_owner_id,'⚠️ Причал AI · источники\n'+'\n'.join(report['warnings'])+
                               '\nПодробности в настройках → Состояние AI.',parse_mode=None)


async def audit(a,b):
    if not 0<=(b-a).days<366:raise ValueError('Период от 1 до 366 дней.')
    async with pool().acquire() as conn,conn.transaction(isolation='repeatable_read',readonly=True):
        dates=await conn.fetch("""SELECT point_id,business_date FROM retail_sales WHERE NOT deleted
            AND NOT is_return AND business_date BETWEEN $1 AND $2 GROUP BY 1,2""",a,b)
        shops=await conn.fetch('SELECT point_id FROM retail_stores')
        duplicates=await conn.fetchrow("""WITH active AS (
            SELECT point_id,sale_id,sale_key FROM retail_sales
            WHERE NOT deleted AND business_date BETWEEN $1 AND $2)
            SELECT (SELECT count(*) FROM (SELECT 1 FROM active WHERE nullif(sale_key,'') IS NOT NULL
              GROUP BY point_id, lower(sale_key) HAVING count(*)>1) d) AS sale_key_groups,
              (SELECT count(*) FROM (SELECT 1 FROM retail_sale_payments p JOIN active USING(point_id,sale_id)
              WHERE p.payment_id>0 GROUP BY point_id,sale_id,p.payment_id HAVING count(*)>1) d) AS payment_id_groups""",a,b)
        bonus=await conn.fetch("""SELECT s.point_id,s.is_return,coalesce(b.status,'MISSING') AS status,
           CASE WHEN b.status='ERROR' AND b.error_code ~ '^[A-Z0-9_]{1,60}$' THEN b.error_code END AS reason,
           count(*) AS n FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
           WHERE NOT s.deleted AND s.customer_id IS NOT NULL AND s.business_date BETWEEN $1 AND $2
           GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""",a,b)
        splits=await conn.fetch("""SELECT grouping(p.point_id,p.business_date,p.business_shift_type) AS mask,
            coalesce(sum(abs(p.amount)) FILTER (WHERE NOT p.is_return),0) AS revenue,
            coalesce(sum(abs(p.amount)) FILTER (WHERE p.is_return),0) AS refunds,
            count(*) FILTER(WHERE NOT p.is_return) AS checks
            FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
            WHERE NOT s.deleted AND p.business_date BETWEEN $1 AND $2
            GROUP BY GROUPING SETS ((),(p.point_id),(p.business_date),(p.business_shift_type))""",a,b)
    from app.services.store_calendar import opening_quality
    totals={label:{key:sum(row[key] for row in splits if row['mask']==mask)
                   for key in ('revenue','refunds','checks')}
            for label,mask in [('network',7),('points',3),('days',5),('shifts',6)]}
    balanced=all(metrics==totals['network'] for metrics in totals.values())
    return dict(start=str(a),end=str(b),shops=len(shops),**opening_quality(dates,shops,a,b),
                payment_totals=totals,payment_balanced=balanced,
                potential_duplicates=dict(duplicates),bonus_status=[dict(r) for r in bonus],
                note='Дни без продаж и повторные ключи требуют проверки с учётом открытия магазинов и возвратов.',
                source_complete=False,saby_requests_made=0)
