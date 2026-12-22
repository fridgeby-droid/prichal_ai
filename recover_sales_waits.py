"""One-off recovery for the 22 Dec 2026 lock snapshot. Preview by default."""
import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from app.db import database as db

# Never target readers, the original transaction or later sessions reusing these PIDs.
TARGETS = {
    3039301: ("06:39:29.639747", "06:39:29.931577"),
    3036590: ("06:12:16.455394", "06:12:16.730883"),
    3034593: ("05:52:00.437899", "05:52:00.719402"),
}
CHECK = """
SELECT a.pid, a.backend_start=$2::timestamptz AND a.xact_start=$3::timestamptz AS original,
       a.application_name='prichal-ai' AND a.usename=current_user
       AND a.backend_type='client backend' AND a.state='active'
       AND a.wait_event_type='Lock' AND a.wait_event='relation'
       AND a.query_start < clock_timestamp()-interval '5 minutes'
       AND EXISTS (
           SELECT 1 FROM pg_catalog.pg_locks l
           JOIN pg_catalog.pg_class c ON c.oid=l.relation
           JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
           WHERE l.pid=a.pid AND l.database=a.datid AND l.locktype='relation'
             AND n.nspname='prichal_ai' AND c.relname='sales'
             AND l.mode='AccessExclusiveLock' AND NOT l.granted
       ) AS waiting_ddl,
       length(a.query)>=200 AND left($4::text,length(a.query))=a.query AS schema_match
FROM pg_catalog.pg_stat_activity a
WHERE a.datname=current_database() AND a.pid=$1::integer AND a.pid<>pg_backend_pid()
"""
CANCEL = """SELECT pg_catalog.pg_cancel_backend(v.pid) FROM (""" + CHECK + """) v
WHERE v.original AND v.waiting_ddl AND v.schema_match"""


async def inspect(conn, sql, apply):
    results=[]
    for pid,times in TARGETS.items():
        args=(pid,*(datetime.fromisoformat('2026-12-22T'+t+'+00:00') for t in times),sql)
        row=await conn.fetchrow(CHECK,*args,timeout=8)
        entry=dict(row) if row else dict(pid=pid)
        entry['eligible']=all(entry.get(k) is True for k in ('original','waiting_ddl','schema_match'))
        if apply and entry['eligible']:
            # Recheck all predicates in the same statement as the cancellation.
            entry['signal_sent']=await conn.fetchval(CANCEL,*args,timeout=8)
        results.append(entry)
    return results


async def run(apply):
    try:
        if db.settings.db_schema!='prichal_ai':
            raise ValueError('Wrong schema')
        sql=Path(db.__file__).with_name('schema.sql').read_text(encoding='utf8')
        await db.init_db(prepare_schema=False)
        async with db.pool().acquire() as conn:
            rows=await inspect(conn,sql,apply)
            print(json.dumps(dict(mode='apply' if apply else 'preview',sessions=rows),indent=2))
    except Exception as exc:
        print(json.dumps(dict(error=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None))))
        return 1
    finally:
        await db.close_db()
    return 0


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--apply',action='store_true')
    raise SystemExit(asyncio.run(run(parser.parse_args().apply)))
