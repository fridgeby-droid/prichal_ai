from types import SimpleNamespace
from unittest.mock import MagicMock,AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from app import achievements_api as t, metrics_api


def test_monthly(monkeypatch):
    cfg=SimpleNamespace(core_metrics_api_key=SecretStr('x'*40),business_tz='Asia/Yekaterinburg',
                        business_day_start_hour=8,shift_day_start_hour=8,shift_night_start_hour=20)
    for mod in (metrics_api,t):
        monkeypatch.setattr(mod,'get_settings',lambda:cfg)
    pool=MagicMock()
    conn=MagicMock()
    pool.acquire.return_value.__aenter__.return_value=conn
    conn.fetch=AsyncMock(side_effect=[[dict(point='1',revenue='12.50',seller='2',checks=1,month='2026-01-01')],[]])
    conn.fetchval=AsyncMock(return_value=None)
    monkeypatch.setattr(t,'pool',lambda:pool)
    app=FastAPI()
    app.include_router(t.router)
    with TestClient(app) as c:
        url='/api/v1/core/achievements'
        assert c.get(url).status_code==401
        c.headers['Authorization']='Bearer '+'x'*40
        r=c.get(url)
        assert r.headers['cache-control']=='no-store'
        assert r.json()['sales'][0]['checks']==1 and r.json()['work']==[]
        conn.transaction.assert_called_once_with(isolation='repeatable_read',readonly=True)
