"""Skip redundant schema writes on an existing installation of this exact SQL revision."""
import asyncio
import hashlib
import logging
import re

import asyncpg

logger = logging.getLogger(__name__)

# A different SQL file must run normally, even if it only changes a view or seed.
KNOWN_SQL = '53fad15ae37e0f7c69c7f20bb82329aa68bb69c9f36f85b1fcd548ba7d8fe11e'
CATALOG = """
SELECT c.relname::text AS name, c.relkind::text AS kind,
       ARRAY(SELECT a.attname::text FROM pg_catalog.pg_attribute a
             WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped) AS cols
FROM pg_catalog.pg_class c
JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
LEFT JOIN pg_catalog.pg_index i ON i.indexrelid=c.oid
WHERE n.nspname=$1 AND (c.relkind IN ('r','v') OR (c.relkind='i' AND i.indisvalid))
"""


def requirements(sql):
    if hashlib.sha256(sql.encode('utf8')).hexdigest()!=KNOWN_SQL:
        return None
    required={}
    for table,body in re.findall(r'CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);',sql,re.S):
        cols=re.findall(r'(?:^|,)\s*([a-z_0-9]+)\s+(?:BIGINT|BIGSERIAL|INTEGER|SMALLINT|TEXT|JSONB|DATE|TIMESTAMPTZ|NUMERIC|BOOLEAN)\b',
                        re.sub(r'--.*','',body),re.I)
        required[table]=('r',set(cols))
    for index in re.findall(r'CREATE INDEX IF NOT EXISTS (\w+)',sql):
        required[index]=('i',set())
    for view in re.findall(r'CREATE OR REPLACE VIEW (\w+)',sql):
        cols={'point_id'} if view=='excluded_retail_points' else required[view.removeprefix('retail_')][1]
        required[view]=('v',cols)
    return required


async def ready(conn,schema,sql):
    expected=requirements(sql)
    if not expected:
        return False
    found={r['name']:(r['kind'],set(r['cols'])) for r in await conn.fetch(CATALOG,schema)}
    for name,(kind,cols) in expected.items():
        actual,existing=found.get(name,(None,set()))
        if kind!=actual or not cols.issubset(existing):
            logger.info('Schema preparation needed | object=%s',name)
            return False
    return await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM payroll_policies WHERE role='SELLER' AND version=1)
        AND EXISTS(SELECT 1 FROM excluded_retail_points WHERE point_id=23109)""")


async def prepare(conn,schema,sql):
    # schema has already passed _safe_schema. SET LOCAL never leaks to the pool.
    for attempt in range(1,4):
        stage='catalog'
        try:
            async with conn.transaction():
                await conn.execute(f'SET LOCAL search_path TO "{schema}"')
                await conn.execute("SET LOCAL lock_timeout='5s'")
                if await ready(conn,schema,sql):
                    logger.info('PostgreSQL schema verified | schema=%s | DDL skipped',schema)
                    return
                stage='create_schema'
                await conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                stage='schema_sql'
                await conn.execute(sql,timeout=180)
                if requirements(sql) and not await ready(conn,schema,sql):
                    raise RuntimeError('Schema verification failed after preparation')
            return
        except (asyncpg.LockNotAvailableError,asyncpg.DeadlockDetectedError,TimeoutError) as exc:
            logger.warning('DB startup | stage=%s | attempt=%s/3 | error=%s | pid=%s',
                           stage,attempt,type(exc).__name__,conn.get_server_pid())
            if attempt==3 or conn.is_closed():
                raise
            await asyncio.sleep(attempt*2)
