"""Monthly retail revenue. Same payment ledger as the Core metrics report."""
from collections import OrderedDict
from datetime import datetime, date
from calendar import monthrange
from time import monotonic
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Response
from app.config import get_settings
from app.db.database import pool
from app.metrics_api import authorize
from app.performance_api import calendar

router = APIRouter(prefix="/api/v1/core")
_cache = OrderedDict()

SALES = """
SELECT p.point_id::text AS point,
       SUM(CASE WHEN p.is_return THEN 0 ELSE ABS(p.amount) END)::text AS revenue,
       COUNT(*) FILTER(WHERE p.source='sale_total_fallback') AS fallback
FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
WHERE NOT s.deleted AND p.business_date BETWEEN $1 AND $2
GROUP BY p.point_id
"""


@router.get("/targets",dependencies=[Depends(authorize)])
async def targets(response:Response, month:date|None=None, refresh:bool=False):
    response.headers["Cache-Control"]="no-store"
    cfg=get_settings()
    now=datetime.now(ZoneInfo(cfg.business_tz))
    _,today,_=calendar(cfg,now)
    month=month or today.replace(day=1)
    if month.day!=1 or not 2020<=month.year<=2100:
        raise HTTPException(422,"Expected first day of month")
    key=month,today
    cached=_cache.get(key)
    if cached and not refresh and monotonic()-cached[0]<60:
        return cached[1]
    end=min(today,month.replace(day=monthrange(month.year,month.month)[1]))
    rows=[]
    sync=None
    if end>=month:
        async with pool().acquire() as conn:
            async with conn.transaction(isolation="repeatable_read",readonly=True):
                rows=await conn.fetch(SALES,month,end)
                sync=await conn.fetchval("SELECT MAX(finished_at) FROM sync_runs WHERE status='OK' AND date_from<=$2 AND date_to>=$1",month,end)
    data=dict(version=1,month=month,today=today,generated=now,last_sync=sync,sales=[dict(r) for r in rows])
    if key not in _cache or _cache[key][1]["generated"]<=now:
        _cache[key]=monotonic(),data
        if len(_cache)>24:
            _cache.popitem(last=False)
    return data
