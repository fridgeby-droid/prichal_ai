"""Read-only coverage for the morning digest. No Saby calls or personal data output."""
try:
    from app.services.bonus_identity import BONUS_CURRENT
except ModuleNotFoundError as exc:
    if exc.name != 'app.services.bonus_identity':
        raise
    BONUS_CURRENT = '(b.fingerprint=md5(s.raw_json::text))'  # standalone on 0.3.70
import argparse
import asyncio
import json
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from app.db.database import init_db, close_db, pool
from app.services.purchase_loyalty import classify


SQL = f"""
SELECT s.point_id, s.customer_id, b.status, b.response,
       {BONUS_CURRENT} AS fresh
FROM retail_sales s LEFT JOIN bonus_observations b USING(point_id,sale_id)
WHERE s.business_date=$1 AND NOT s.deleted AND NOT s.is_return
  AND s.point_id<>23109 AND ($2::bigint IS NULL OR s.point_id=$2)
"""


def reason(row, group):
    if group != 'unknown':
        return group
    status = row['status']
    if status is None:
        return 'not_loaded'
    if status != 'OK':
        return 'unsupported' if status == 'UNSUPPORTED' else 'error'
    if not row['fresh']:
        return 'changed_sale'
    return 'no_valid_card_id'


def summarize(rows):
    counts = Counter()
    stores = defaultdict(Counter)
    amounts = defaultdict(Decimal)
    known = Counter()
    for row in rows:
        group, inc, spent = classify(row)
        key = reason(row, group)
        stores[str(row['point_id'])][key] += 1
        counts[group] += 1
        if group == 'unknown':
            counts[key] += 1
        for field, value in [('to_accrue', inc), ('spent', spent)]:
            if value is not None:
                amounts[field] += value
                known[field] += 1
    total = sum(counts[g] for g in ('with_card','without_card','unknown'))
    return dict(purchases=total, with_customer=total-counts['without_card'],
                with_card=counts['with_card'], without_card=counts['without_card'],
                unknown=counts['unknown'],
                unknown_reasons={k:counts[k] for k in (
                    'not_loaded','error','unsupported','changed_sale','no_valid_card_id')},
                known_points={k:str(amounts[k]) if known[k] else None for k in ('to_accrue','spent')},
                by_point=dict(stores))


async def run(day, point):
    try:
        await init_db(prepare_schema=False)
        async with pool().acquire() as conn:
            async with conn.transaction(readonly=True):
                rows = await conn.fetch(SQL, day, point)
        return dict(business_date=str(day), **summarize(rows))
    finally:
        await close_db()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('day', type=date.fromisoformat)
    parser.add_argument('--point-id', type=int)
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.day, args.point_id)), indent=2))
    except Exception as exc:
        print(json.dumps(dict(status='FAILED', error_type=type(exc).__name__)))
        raise SystemExit(1)
