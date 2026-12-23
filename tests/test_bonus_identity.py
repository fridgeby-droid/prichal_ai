import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest
from app.services import bonus_load as b
from app.services.bonus_identity import BONUS_CURRENT, SALE_SIGNATURE
from app.services.purchase_loyalty import purchase_sql
from test_detail_reports import Conn, Pool


def test_signature_and_legacy():
    assert 'raw_json' not in SALE_SIGNATURE
    for k in ('point_id','sale_id','sale_key','customer_id','total_price','total_discount','is_return'):
        assert 's.'+k in SALE_SIGNATURE
    assert 'md5(s.raw_json::text)' in BONUS_CURRENT
    assert BONUS_CURRENT in purchase_sql('>')


def test_repair_requires_one_day():
    with pytest.raises(ValueError,match='CHANGED_REQUIRES_ONE_DAY'):
        asyncio.run(b._load(queue_mode='changed'))


@pytest.mark.parametrize('failed',[False,True])
def test_repair_queue(monkeypatch,failed):
    class C(Conn):
        def __init__(self): self.calls=[]
        async def fetchval(self,*args): return True
        async def fetch(self,sql,*params):
            assert "AND NOT s.is_return AND b.status='OK' AND NOT "+BONUS_CURRENT in sql
            assert params[3] is True and SALE_SIGNATURE in sql
            return [dict(point_id=1,sale_id=2,fingerprint='v2:test',
                         raw_json={'Key':'11111111-1111-4111-8111-111111111111'})]
        async def execute(self,*args): self.calls.append(args)
    conn=C()
    monkeypatch.setattr(b,'pool',lambda:Pool(conn))
    monkeypatch.setattr(b,'read_bonus',AsyncMock(side_effect=ValueError('HTTP_500') if failed else None,
                                               return_value={'bonusAction':1,'bonusInc':9}))
    d=date(2026,12,22)
    result=asyncio.run(b._load(d,d,limit=1,queue_mode='changed'))
    assert result['errors']==int(failed)
    writes=[c for c in conn.calls if 'INSERT INTO' in c[0]]
    assert len(writes)==int(not failed)
    if writes: assert writes[0][3]=='v2:test'
