"""Aggregate only: no receipts, customers or raw payment data leave AI."""
import asyncio
import secrets
from datetime import datetime, timedelta
from time import monotonic
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPBearer

from app.config import get_settings
from app.db.database import pool

router = APIRouter(prefix="/api/v1/core")
_cache = {}
_lock = asyncio.Lock()


def authorize(credentials=Depends(HTTPBearer(auto_error=False))):
    key = get_settings().core_metrics_api_key.get_secret_value().strip()
    if len(key) < 32:
        raise HTTPException(503, "Metrics API not configured")
    if not credentials or not secrets.compare_digest(credentials.credentials.encode(), key.encode()):
        raise HTTPException(401, "Invalid credentials")


def bounds(period, today):
    if period == "previous_month":
        end = today.replace(day=1) - timedelta(days=1)
        return end.replace(day=1), end
    if period == "month":
        return today.replace(day=1), today
    if period == "week":
        return today - timedelta(days=6), today
    day = today - timedelta(days=int(period == "yesterday"))
    return day, day


# Same payment ledger and gross sales definition as services.period_reports.
SQL = """
SELECT p.point_id::text AS point, p.seller_id::text AS seller,
       MAX(NULLIF(TRIM(p.seller_name),'')) AS label,
       COUNT(*) FILTER (WHERE NOT p.is_return) AS checks,
       COUNT(*) FILTER (WHERE p.is_return) AS return_checks,
       SUM(CASE WHEN p.is_return THEN 0 ELSE ABS(p.amount) END)::text AS revenue,
       SUM(CASE WHEN p.is_return THEN ABS(p.amount) ELSE 0 END)::text AS returns,
       COUNT(*) FILTER (WHERE p.source='sale_total_fallback') AS fallback
FROM retail_sale_payments p
JOIN retail_sales s USING (point_id, sale_id)
WHERE NOT s.deleted AND p.business_date BETWEEN $1 AND $2
GROUP BY p.point_id, p.seller_id
ORDER BY p.point_id, p.seller_id
"""


async def read_metrics(start, end):
    async with pool().acquire() as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            stores = await conn.fetch("SELECT point_id::text AS point, name FROM retail_stores ORDER BY name")
            rows = await conn.fetch(SQL, start, end)
            synced = await conn.fetchval("""
                SELECT MAX(finished_at) FROM sync_runs
                WHERE status='OK' AND date_from <= $2 AND date_to >= $1
            """, start, end)
    return dict(stores=[dict(s) for s in stores], rows=[dict(r) for r in rows], last_sync=synced)


@router.get("/metrics", dependencies=[Depends(authorize)])
async def metrics(response: Response, period: Literal["today","yesterday","week","month","previous_month"]="today",
                  refresh: bool=False):
    response.headers["Cache-Control"] = "no-store"
    cfg = get_settings()
    zone = ZoneInfo(cfg.business_tz)
    hour = cfg.business_day_start_hour
    today = (datetime.now(zone) - timedelta(hours=hour)).date()
    start, end = bounds(period, today)
    async with _lock:
        stamp, result = _cache.get(period, (0, None))
        if refresh or not result or result["end"] != end or monotonic() - stamp >= 60:
            data = await read_metrics(start, end)
            result = dict(version=1, period=period, start=start, end=end, hour=hour,
                          timezone=cfg.business_tz, generated=datetime.now(zone), **data)
            _cache[period] = monotonic(), result
        return result

# One compact ledger for the network dashboard. No customer or cashier details.
DAILY = """
SELECT p.point_id::text AS point, p.business_date AS day,
       SUM(ABS(p.amount))::text AS revenue, COUNT(*) AS checks
FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
WHERE NOT s.deleted AND NOT p.is_return AND p.business_date BETWEEN $1 AND $2
GROUP BY 1,2 ORDER BY 1,2
"""

@router.get('/operations',dependencies=[Depends(authorize)])
async def operations(response: Response):
    response.headers['Cache-Control']='no-store'
    cfg=get_settings()
    now=datetime.now(ZoneInfo(cfg.business_tz))
    day=(now-timedelta(hours=cfg.business_day_start_hour)).date()
    async with pool().acquire() as conn:
        async with conn.transaction(isolation='repeatable_read',readonly=True):
            rows=await conn.fetch(DAILY,day-timedelta(days=43),day)
            sync=await conn.fetchval("""SELECT MAX(finished_at) FROM sync_runs
                WHERE status='OK' AND date_from <= $1 AND date_to >= $1""",day)
    return dict(version=1,day=day,generated=now,last_sync=sync,complete=True,rows=[dict(r) for r in rows])
