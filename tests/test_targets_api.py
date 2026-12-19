from types import SimpleNamespace
from unittest.mock import MagicMock,AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from app import targets_api as t, metrics_api


def test_monthly(monkeypatch):
    cfg=SimpleNamespace(core_metrics_api_key=SecretStr('x'*40),business_tz='Asia/Yekaterinburg',
                        business_day_start_hour=8,shift_day_start_hour=8,shift_night_start_hour=20)
    for mod in (metrics_api,t):
        monkeypatch.setattr(mod,'get_settings',lambda:cfg)
    pool=MagicMock()
    conn=MagicMock()
    pool.acquire.return_value.__aenter__.return_value=conn
    conn.fetch=AsyncMock(return_value=[dict(point='1',revenue='12.50',fallback=0)])
    conn.fetchval=AsyncMock(return_value=None)
    monkeypatch.setattr(t,'pool',lambda:pool)
    app=FastAPI()
    app.include_router(t.router)
    with TestClient(app) as c:
        url='/api/v1/core/targets'
        assert c.get(url).status_code==401
        c.headers['Authorization']='Bearer '+'x'*40
        assert c.get(url+'?month=2024-02-02').status_code==422
        assert c.get(url+'?month=2024-02-01').json()['sales'][0]['revenue']=='12.50'
        assert str(conn.fetch.await_args.args[-1])=='2024-02-29'
        c.get(url+'?month=2024-02-01')
        assert conn.fetch.await_count==1
        c.get(url+'?month=2024-02-01&refresh=true')
        assert conn.fetch.await_count==2
