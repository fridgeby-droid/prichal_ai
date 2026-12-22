"""Read-only PostgreSQL lock chain for Prichal AI. No SQL text or credentials."""
import asyncio
import json

from app.db import database as db


SQL = """
WITH RECURSIVE chain(pid) AS (
    SELECT pid FROM pg_catalog.pg_stat_activity
    WHERE datname=current_database() AND application_name='prichal-ai'
      AND wait_event_type='Lock' AND pid<>pg_backend_pid()
    UNION
    SELECT unnest(pg_catalog.pg_blocking_pids(c.pid)) FROM chain c WHERE c.pid>0
)
SELECT c.pid, a.application_name, a.state, a.wait_event_type, a.wait_event,
       a.backend_start, a.xact_start,
       extract(epoch FROM now()-a.xact_start)::bigint AS transaction_seconds,
       extract(epoch FROM now()-a.state_change)::bigint AS state_seconds,
       pg_catalog.pg_blocking_pids(c.pid) AS blockers,
       ARRAY(SELECT DISTINCT concat(n.nspname,'.',r.relname,' ',l.mode)
             FROM pg_catalog.pg_locks l
             JOIN pg_catalog.pg_class r ON r.oid=l.relation
             JOIN pg_catalog.pg_namespace n ON n.oid=r.relnamespace
             WHERE l.pid=c.pid AND NOT l.granted AND l.database=(
               SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
             LIMIT 10) AS waiting_for
FROM chain c LEFT JOIN pg_catalog.pg_stat_activity a ON a.pid=c.pid
ORDER BY c.pid
"""


async def main():
    try:
        await db.init_db(prepare_schema=False)
        async with db.pool().acquire() as conn:
            async with conn.transaction(readonly=True):
                rows=await conn.fetch(SQL,timeout=12)
        print(json.dumps(dict(status='WAITING' if rows else 'NO_VISIBLE_WAITS',
                              sessions=[dict(r) for r in rows]),
                         ensure_ascii=False,indent=2,default=str))
        return 0
    except Exception as exc:
        print(json.dumps(dict(status='FAILED',error_type=type(exc).__name__)))
        return 1
    finally:
        await db.close_db()


if __name__=='__main__':
    raise SystemExit(asyncio.run(main()))
