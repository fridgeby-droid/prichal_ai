import asyncio
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import miniapp
from app.services import auto_sources as scheduler, bonus_history as h
from test_auto_sources import future, settings, AT

DAY=date(2026,12,22)
STAMP=datetime(2026,12,23,5,tzinfo=timezone.utc)


def entry(n=1,day=DAY):
    return dict(day=day,eligible=3,saved=3,current_count=3-n,missing=0,errors=0,unsupported=0,
                point_id=398,sale_write=STAMP,bonus_write=STAMP)


class DB:
    def __init__(self):
        self.row=entry()
        self.claimed=None
    def acquire(self):return self
    async def __aenter__(self):return self
    async def __aexit__(self,*args):pass
    async def fetch(self,sql,*args):
        assert sql in (h.INDEX,h.AUDIT)
        return [self.row]
    async def fetchval(self,sql,key,value):
        assert key==h.NOTICE
        if self.claimed==value:return None
        self.claimed=value
        return True


@pytest.fixture
def env(monkeypatch):
    memory={}
    db=DB()
    async def save(key,value):memory[key]=deepcopy(value)
    async def read(key):return deepcopy(memory.get(key))
    monkeypatch.setattr(h,'pool',lambda:db)
    monkeypatch.setattr(h,'load_state',read)
    monkeypatch.setattr(h.maintenance,'save',save)
    monkeypatch.setattr(h,'get_settings',lambda:settings(telegram_owner_id=77,auto_bonus_repair_enabled=True))
    monkeypatch.setattr(h,'now',lambda:STAMP)
    monkeypatch.setattr(h.bonus_load,'load',AsyncMock())
    return db,memory


def test_history_local_and_grouping(env):
    result=asyncio.run(h.history())
    assert result['months']['2026-12']['points']['398']['changed']==1
    assert result['total']['coverage_pct']==66.67
    assert result['saby_requests_made']==0
    h.bonus_load.load.assert_not_called()
    counts=h.aggregate({'2026-12-01':{'points':{'1':[10,9,1,0,0,0]}},
                        '2026-12-02':{'points':{'1':[2,0,0,1,1,0]}},
                        '2026-11-01':{'points':{'2':[3,2,0,0,0,1]}}})
    assert counts['months']['2026-12']['coverage_pct']==75
    assert counts['total']['eligible']==15 and counts['total']['unsupported']==1


def test_checkpoints_and_dirty_days():
    state={'days':{str(DAY):{'mark':h.signature([entry()])}}}
    assert not h.refresh_index(state,[entry()])
    assert h.refresh_index(state,[dict(entry(),sale_write=STAMP+timedelta(hours=1))])==[str(DAY)]
    assert not state['days']


def test_priority_and_pause(env):
    db,memory=env
    db.row.update(missing=1,eligible=4)
    assert asyncio.run(h.cycle(settings()))['phase']=='WAITING_NEW'
    memory[h.PAUSE]=True
    assert asyncio.run(h.cycle(settings()))['phase']=='PAUSED'
    h.bonus_load.load.assert_not_called()
    cfg=settings(auto_bonus_repair_enabled=True)
    state=future()
    state['bonus_history']['next_run_at']=(AT-timedelta(hours=1)).isoformat()
    assert scheduler.select_job(state,cfg,AT)=='bonus_history'
    state['bonuses_new']['next_run_at']=AT.isoformat()
    assert scheduler.select_job(state,cfg,AT)=='bonuses_new'
    assert scheduler.select_job(future(),cfg,AT) is None


def test_repair_restart_and_single_notification(env):
    db,memory=env
    async def load(a,b,**kw):
        assert a==b==DAY and kw['queue_mode']=='changed' and kw['coordinated']
        db.row=entry(0)
        return dict(saved=1,errors=0)
    h.bonus_load.load.side_effect=load
    assert asyncio.run(h.cycle(settings()))['phase']=='REPAIRING'
    assert memory[h.KEY]['saved']==1
    assert asyncio.run(h.cycle(settings()))['phase']=='COMPLETE'
    assert asyncio.run(h.dashboard())['total']['changed']==0
    bot=SimpleNamespace(send_message=AsyncMock())
    asyncio.run(h.notify(bot))
    asyncio.run(h.notify(bot))
    assert bot.send_message.await_count==1
    assert bot.send_message.await_args.args[0]==77
    assert h.bonus_load.load.await_count==1


def test_preserve_retry_and_no_false_completion(env):
    db,memory=env
    h.bonus_load.load.return_value=dict(status='STOPPED',saved=0,errors=1,error='HTTP_429')
    for _ in range(2):assert asyncio.run(h.cycle(settings()))['phase']=='DEFERRED'
    assert h.bonus_load.load.await_count==1
    assert memory[h.KEY]['active'] and 'completed' not in memory[h.KEY]
    assert asyncio.run(h.dashboard())['total']['changed']==1


def test_estimate_uses_wall_time():
    s=dict(status='REPAIRING',days={'2026-12-22':dict(points={'1':[20,10,10,0,0,0]})},rates=[[10,360]])
    assert h.summary(s)['rate']==100
    assert h.summary(s)['eta_hours']==0.1
    assert h.summary(dict(s,pending_days=1))['eta_hours'] is None


def test_rotate_failed_batch(monkeypatch):
    cursor=[398,100]
    class LoaderDB(DB):
        async def fetchval(self,*args):return 1
        async def fetch(self,sql,*args):
            assert '($7::bigint,$8::bigint)' in sql and args[-2:]==(398,100)
            return [dict(point_id=398,sale_id=101,raw_json={'Key':'11111111-1111-4111-8111-111111111111'})]
        async def execute(self,sql,*args):assert 'INSERT' not in sql
    monkeypatch.setattr(h.bonus_load,'pool',LoaderDB)
    monkeypatch.setattr(h.bonus_load,'read_bonus',AsyncMock(side_effect=ValueError('HTTP_500')))
    result=asyncio.run(h.bonus_load.load(DAY,DAY,limit=1,coordinated=True,queue_mode='changed',rotation=cursor))
    assert result['errors']==1 and cursor==[398,101]


@pytest.mark.parametrize('role,payload',[('reader',{}),('full',{'paused':True}),('director',{})])
def test_panel_rights(role,payload,monkeypatch):
    monkeypatch.setattr(miniapp,'identity',lambda raw:77)
    monkeypatch.setattr(miniapp.acl,'access',AsyncMock(return_value={'role':role}))
    with pytest.raises(miniapp.HTTPException) as err:
        asyncio.run(miniapp.api('bonus_history',payload,'test'))
    assert err.value.status_code==403

