"""Monthly gross sales and automatic shift aggregates for Core, no receipts."""
from datetime import datetime
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Response
from app.config import get_settings
from app.db.database import pool
from app.metrics_api import authorize
from app.performance_api import calendar

router=APIRouter(prefix="/api/v1/core")

SALES="""
SELECT date_trunc('month',p.business_date::timestamp)::date AS month,
       p.point_id::text AS point,p.seller_id::text AS seller,
       SUM(ABS(p.amount))::text AS revenue, COUNT(*) AS checks
FROM retail_sale_payments p JOIN retail_sales s USING(point_id,sale_id)
WHERE NOT s.deleted AND NOT p.is_return AND p.business_date <= $1
GROUP BY 1,2,3 ORDER BY 1,2,3
"""
WORK="""
WITH shifts AS (
 SELECT seller_id, business_date, net_revenue,
        MAX(net_revenue) OVER (PARTITION BY seller_id ORDER BY started_at,id
          ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prior
 FROM retail_employee_work_shifts
 WHERE status='AUTO' AND seller_id IS NOT NULL
   AND (business_date<$1 OR (business_date=$1 AND shift_type='DAY' AND $2::text='NIGHT'))
)
SELECT seller_id::text AS seller, COUNT(*) AS shifts,
       GREATEST(0,MAX(net_revenue))::text AS best, COUNT(*) FILTER (WHERE net_revenue>prior) AS records
FROM shifts GROUP BY seller_id
"""


@router.get("/achievements",dependencies=[Depends(authorize)])
async def history(response:Response):
    response.headers["Cache-Control"]="no-store"
    cfg=get_settings()
    now=datetime.now(ZoneInfo(cfg.business_tz))
    _,today,shift=calendar(cfg,now)
    async with pool().acquire() as conn:
        async with conn.transaction(isolation="repeatable_read",readonly=True):
            sales=await conn.fetch(SALES,today)
            shifts=await conn.fetch(WORK,today,shift)
    return dict(version=1,today=today,generated=now,sales=[dict(x) for x in sales],work=[dict(x) for x in shifts])
