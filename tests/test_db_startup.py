import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock,Mock

import asyncpg
import pytest
from app.db import startup as m

SQL=Path(m.__file__).with_name('schema.sql').read_text(encoding='utf8')
REQUIRED=m.requirements(SQL)
ROWS=[dict(name=k,kind=v[0],cols=list(v[1])) for k,v in REQUIRED.items()]


@asynccontextmanager
async def transaction():
    yield


def connection():
    return Mock(transaction=transaction,execute=AsyncMock(),fetch=AsyncMock(return_value=ROWS),
                fetchval=AsyncMock(return_value=True),is_closed=Mock(return_value=False))


def test_existing_schema_skips_ddl():
    assert len(REQUIRED)==47
    assert {'business_date','order_datetime','business_shift_type','check_time_source'}<=REQUIRED['sales'][1]
    assert REQUIRED['core_transfers'][1]=={'number','digest','state','remote_id','created_at'}
    c=connection()
    asyncio.run(m.prepare(c,'prichal_ai',SQL))
    assert all(call.args[0].startswith('SET LOCAL') for call in c.execute.await_args_list)
    assert c.fetch.await_args.args[1]=='prichal_ai'


def test_new_schema():
    c=connection()
    c.fetch.side_effect=[[],ROWS]
    asyncio.run(m.prepare(c,'prichal_ai',SQL))
    c.execute.assert_any_await(SQL,timeout=180)


def test_changed_sql_not_skipped():
    c=connection()
    sql=SQL+'\n-- new revision'
    asyncio.run(m.prepare(c,'prichal_ai',sql))
    c.execute.assert_any_await(sql,timeout=180)


def test_lock_then_ready(monkeypatch):
    c=connection()
    c.fetch.side_effect=[asyncpg.LockNotAvailableError(),ROWS]
    monkeypatch.setattr(m.asyncio,'sleep',AsyncMock())
    asyncio.run(m.prepare(c,'prichal_ai',SQL))
    assert c.fetch.await_count==2


def test_incomplete_schema_fails_closed():
    c=connection()
    c.fetch.return_value=[r for r in ROWS if r['name']!='sales']
    with pytest.raises(RuntimeError,match='verification'):
        asyncio.run(m.prepare(c,'prichal_ai',SQL))


def test_missing_seed_or_column_fails_probe():
    c=connection()
    c.fetchval.return_value=False
    assert not asyncio.run(m.ready(c,'prichal_ai',SQL))
    c=connection()
    c.fetch.return_value=[dict(r,cols=[]) if r['name']=='retail_sales' else r for r in ROWS]
    assert not asyncio.run(m.ready(c,'prichal_ai',SQL))
