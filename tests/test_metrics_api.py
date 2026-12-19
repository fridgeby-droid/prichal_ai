from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from app import metrics_api as m


def test_periods():
    assert m.bounds('previous_month',date(2026,1,1))==(date(2025,12,1),date(2025,12,31))
    assert m.bounds('week',date(2026,1,1))[0]==date(2025,12,26)


def test_protection_cache_and_refresh(monkeypatch):
    cfg=SimpleNamespace(core_metrics_api_key=SecretStr('x'*40),business_tz='Asia/Yekaterinburg',business_day_start_hour=8)
    monkeypatch.setattr(m,'get_settings',lambda:cfg)
    monkeypatch.setattr(m,'_cache',{})
    load=AsyncMock(return_value=dict(stores=[],rows=[],last_sync=None))
    monkeypatch.setattr(m,'read_metrics',load)
    app=FastAPI()
    app.include_router(m.router)
    with TestClient(app) as c:
        url='/api/v1/core/metrics'
        assert c.get(url).status_code==401
        assert c.get(url,headers={'Authorization':'Bearer wrong'}).status_code==401
        load.assert_not_called()
        c.headers['Authorization']='Bearer '+'x'*40
        assert c.get(url).json()['period']=='today'
        assert c.get(url).headers['cache-control']=='no-store'
        assert load.await_count==1
        assert c.get(url+'?refresh=true').status_code==200
        assert load.await_count==2
        assert c.get(url+'?period=all').status_code==422

def test_operations(monkeypatch):
    from unittest.mock import MagicMock
    cfg=SimpleNamespace(core_metrics_api_key=SecretStr('x'*40),business_tz='Asia/Yekaterinburg',business_day_start_hour=8)
    monkeypatch.setattr(m,'get_settings',lambda:cfg)
    pool=MagicMock()
    db=MagicMock()
    pool.acquire.return_value.__aenter__.return_value=db
    db.fetch=AsyncMock(return_value=[dict(point='1',day='2026-01-01',revenue='50',checks=2)])
    db.fetchval=AsyncMock(return_value=None)
    monkeypatch.setattr(m,'pool',lambda:pool)
    app=FastAPI()
    app.include_router(m.router)
    with TestClient(app) as c:
        path='/api/v1/core/operations'
        assert c.get(path).status_code==401
        res=c.get(path,headers={'Authorization':'Bearer '+'x'*40})
        assert res.json()['complete'] and res.json()['rows'][0]['checks']==2
        assert (db.fetch.await_args.args[2]-db.fetch.await_args.args[1]).days==43
