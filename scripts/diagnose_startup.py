"""Read-only startup check. No table changes, SQL text, credentials or session termination."""
import asyncio
import json
from pathlib import Path
from app.db import database as db
from app.db.startup import ready
from app.version import APP_VERSION


async def run():
    result=dict(version=APP_VERSION,stage='connect')
    try:
        await db.init_db(prepare_schema=False)
        async with db.pool().acquire() as conn:
            async with conn.transaction(readonly=True):
                result['stage']='sessions'
                result['waiting']=[dict(r) for r in await conn.fetch("""
                    SELECT pid,wait_event_type,wait_event,pg_blocking_pids(pid) AS blockers
                    FROM pg_stat_activity WHERE datname=current_database() AND application_name='prichal-ai'
                    AND pid<>pg_backend_pid() AND wait_event_type='Lock' LIMIT 20""",timeout=10)]
                result['stage']='schema'
                await conn.execute("SET LOCAL lock_timeout='3s'")
                sql=Path(db.__file__).with_name('schema.sql').read_text(encoding='utf8')
                result['schema_ready']=await ready(conn,db._safe_schema(db.settings.db_schema),sql)
                result['stage']='done'
    except Exception as exc:
        result['error']=type(exc).__name__
    finally:
        await db.close_db()
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(not result.get('schema_ready'))


if __name__=='__main__':
    raise SystemExit(asyncio.run(run()))
