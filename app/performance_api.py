"""Read-only, per-employee performance. Core resolves links and permissions."""
import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta
from time import monotonic
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field

from app.config import get_settings
from app.db.database import pool
from app.metrics_api import authorize

router = APIRouter(prefix="/api/v1/core")
Id = Annotated[int, Field(gt=0, le=9223372036854775807)]
_cache = OrderedDict()


class Selection(BaseModel):
    sellers: list[Id] = Field(min_length=1, max_length=100)
    points: list[Id] | None = Field(default=None, max_length=500)
    refresh: bool = False


def calendar(cfg, now):
    today = (now - timedelta(hours=cfg.business_day_start_hour)).date()
    shift = "DAY" if cfg.shift_day_start_hour <= now.hour < cfg.shift_night_start_hour else "NIGHT"
    start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    return start, today, shift


PAYMENTS = """
SELECT p.point_id::text AS point, p.business_date AS day,
       COALESCE(p.business_shift_type,'UNKNOWN') AS shift,
       COUNT(*) FILTER (WHERE NOT p.is_return) AS checks,
       COUNT(*) FILTER (WHERE p.is_return) AS return_checks,
       SUM(CASE WHEN p.is_return THEN 0 ELSE ABS(p.amount) END)::text AS revenue,
       SUM(CASE WHEN p.is_return THEN ABS(p.amount) ELSE 0 END)::text AS returns,
       COUNT(*) FILTER (WHERE p.source='sale_total_fallback') AS fallback
FROM retail_sale_payments p JOIN retail_sales s USING (point_id,sale_id)
WHERE NOT s.deleted AND p.business_date BETWEEN $1 AND $2
  AND p.seller_id=ANY($3::bigint[]) AND ($4::bigint[] IS NULL OR p.point_id=ANY($4))
GROUP BY p.point_id, p.business_date, p.business_shift_type
ORDER BY p.business_date
"""
SHIFTS = """
SELECT w.point_id::text AS point, st.name AS store, w.business_date AS day,
       w.shift_type AS shift, w.started_at, w.ended_at, w.status,
       w.net_revenue::text AS revenue, w.check_count AS events
FROM retail_employee_work_shifts w JOIN retail_stores st USING (point_id)
WHERE w.business_date BETWEEN $1 AND $2 AND w.seller_id=ANY($3::bigint[])
  AND ($4::bigint[] IS NULL OR w.point_id=ANY($4))
ORDER BY w.started_at DESC, w.id DESC
"""


async def read(start, end, sellers, points):
    async with pool().acquire() as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            rows = await conn.fetch(PAYMENTS, start, end, sellers, points)
            shifts = await conn.fetch(SHIFTS, start, end, sellers, points)
    return dict(rows=[dict(r) for r in rows], shifts=[dict(r) for r in shifts])


@router.post("/performance", dependencies=[Depends(authorize)])
async def performance(selection: Selection, response: Response):
    response.headers["Cache-Control"] = "no-store"
    cfg = get_settings()
    now = datetime.now(ZoneInfo(cfg.business_tz))
    start, end, shift = calendar(cfg, now)
    sellers = tuple(sorted(set(selection.sellers)))
    points = None if selection.points is None else tuple(sorted(set(selection.points)))
    key = end, shift, sellers, points
    cached = _cache.get(key)
    if cached and not selection.refresh and monotonic()-cached[0]<60:
        return cached[1]
    result = await asyncio.wait_for(read(start, end, sellers, points), timeout=10)
    result.update(version=1, today=end, shift=shift, timezone=cfg.business_tz, generated=now,
                  sellers=[str(i) for i in sellers], points=None if points is None else [str(i) for i in points])
    if key not in _cache or _cache[key][1]["generated"] <= now:
        _cache[key] = monotonic(), result
        _cache.move_to_end(key)
        if len(_cache)>256:
            _cache.popitem(last=False)
    return result
