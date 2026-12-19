from datetime import datetime, date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from app import performance_api as p

cfg=SimpleNamespace(business_day_start_hour=8,shift_day_start_hour=8,shift_night_start_hour=20,business_tz='Asia/Yekaterinburg')

def test_midnight():
    assert p.calendar(cfg,datetime(2026,1,1,7,59))==(date(2025,11,1),date(2025,12,31),'NIGHT')
    assert p.calendar(cfg,datetime(2026,1,1,8))==(date(2025,12,1),date(2026,1,1),'DAY')


def test_scope_cache(monkeypatch):
    from app import metrics_api
    monkeypatch.setattr(metrics_api,'get_settings',lambda:SimpleNamespace(core_metrics_api_key=SecretStr('x'*40)))
    monkeypatch.setattr(p,'get_settings',lambda:cfg)
    read=AsyncMock(side_effect=lambda *a:dict(rows=[],shifts=[]))
    monkeypatch.setattr(p,'read',read)
    app=FastAPI()
    app.include_router(p.router)
    with TestClient(app) as c:
        url='/api/v1/core/performance'
        body={'sellers':['9007199254740993']}
        assert c.post(url,json=body).status_code==401
        c.headers['Authorization']='Bearer '+'x'*40
        assert c.post(url,json=body).json()['sellers']==body['sellers']
        c.post(url,json=body)
        assert read.await_count==1
        assert c.post(url,json=dict(body,points=['3'])).json()['points']==['3']
        c.post(url,json=dict(body,refresh=True))
        assert read.await_count==3
