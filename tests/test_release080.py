import asyncio
from datetime import timedelta
from decimal import Decimal as D
from unittest.mock import AsyncMock

import pytest
from app.services import (growth as g,briefs,source_health as health,auto_sources,report_check,
                          report_snapshots as cache,board,saby_maintenance as maint)
from app.agent import brief_route as route
from scripts import diagnose_080 as diag
from test_auto_sources import AT, future, harness, settings
from test_briefs070 import sale,a,t,closed
from test_saby_maintenance import setup


@pytest.mark.parametrize('text,view',[
    ('Найди клиентов с риском ухода по сети за ноябрь 2026','cadence'),
    ('Повторный спрос на сорта на Батумской 5 за ноябрь 2026','varieties'),
    ('Пробелы ассортимента на Батумской 5 за ноябрь 2026','reach'),
    ('Цель допродаж 38% на Батумской 5 за ноябрь 2026','upsell'),
    ('Похожие магазины на Батумскую 5 за ноябрь 2026','peers'),
    ('Разброс цен по сети за ноябрь 2026','pricing'),
    ('Динамика продавцов по неделям на Батумской 5 за ноябрь 2026','coaching'),
    ('Операции для проверки по сети за ноябрь 2026','signals'),
])
def test_direct(text,view):
    q=text.casefold()
    assert route.kind(q)==view
    opts=route.intervals(q,view,closed)
    assert opts['start']==str(a) and opts['end']==str(t)
    assert route.method(opts)


def test_defaults():
    assert route.options('до 38,5%', 'upsell')['goal']==38.5
    assert route.options('разброс цен «сливочный эль»','pricing')['source']=='сливочный эль'
    assert route.intervals('за последние 7 дней','coaching',closed)['start']=='2026-12-19'


def test_upsell_real_shop_arithmetic():
    rows=[sale(k%30) for k in range(3038)]
    for x in rows[:1011]:x.items.append(('id:22','Сыр','Снеки','шт',D(1),D(100)))
    tab=g.upsell(rows,{1:'Точка'},38)[0]
    assert tab['rows'][0][5:]==[144,2027,4.8,100,D(14400)]
    doc=dict(view='upsell',tables=[tab])
    report_check.verify(doc)
    tab['rows'][0][5]=145
    with pytest.raises(ArithmeticError):report_check.verify(doc)
    r=g.upsell(rows,{1:'Точка'},10)[0]['rows'][0]
    assert r[5]==0 and r[-1]==0
    assert g.upsell([sale(0)],{1:'Точка'},38)[0]['rows'][0][-1] is None


def test_variety_units_multiple_lines_dates():
    rows=[sale(j) for j in range(8)]
    for x in rows:
        x.items.append(('pack','Фасовка','Напитки','шт',D(2),D(99)))
    rows[2].items+=rows[2].items[:1]
    out=g.varieties(rows,a,a+7*g.DAY)
    assert out[0]['rows'][0][:2]==[9,8]
    assert out[1]['rows'][0][5]==8
    assert out[3]['rows'][0][1:7]==[1,1,100,0,0,None]
    gap=g.varieties(rows[:2]+rows[3:],a,a+7*g.DAY)
    assert gap[1]['rows'][0][3] is None
    assert gap[3]['rows'][0][1:4]==[0,0,None]


def test_cadence_one_day_one_visit():
    out=g.cadence([sale(k) for k in (0,0,2,4,6)]+[sale(0,3)],t,{1:'Точка'},4)
    assert out[0]['rows'][0][:5]==[4,2,1,1,1]
    assert out[1]['rows'][0][3:9]==[4,2,'2026-11-07','2026-11-09',21,5]


def test_comparable_is_not_own_store():
    out=g.peers([sale(j,point=p) for p in range(1,6) for j in range(2)],{p:str(p) for p in range(1,6)},1)
    assert len(out[0]['rows'])==3
    assert all(r[0]=='1' and r[1]!='1' and r[2]==100 for r in out[0]['rows'])


def test_item_stability():
    rows=[sale(0,point=k) for k in (1,2) for _ in range(5)]+[sale(0,point=3,name='Иное')]
    names={1:'А',2:'Б',3:'В'}
    out=g.reach(rows,names,3)
    assert out[1]['rows'][0][2:6]==[2,10,D(1000),'В']
    assert g.reach(rows,names,1)[1]['rows']==[]
    prices=g.pricing(rows,names,'Эль')
    assert prices[0]['rows'][0][5:8]==[30,50,100]
    assert len(prices[1]['rows'])==2


def test_coaching_excludes_own_account_and_other_shifts():
    team=[sale(j) for j in range(20)]
    others=[sale(j) for j in range(21)]
    for x in others:
        x.seller=2
        x.items.append(('snack','Рыба','Рыба','шт',1,10))
    others[-1].shift='DAY'
    out=g.coaching(team+others,{1:'Точка'})
    assert out[0]['rows'][0][9:12]==[20,100,-100]
    assert out[0]['rows'][-1][11] is None


def test_anomaly_groups_hide_card_ids():
    records=[dict(point_id=1,business_date=a,card_ref='not-for-export',sale_id=j,seller_id=1 if j<3 else 2,
                  sale_datetime=AT+timedelta(minutes=j),is_return=False,total_price=100,
                  total_discount=0,seller_name='Оператор') for j in range(4)]
    tabs=g.find_signals(records,{1:'А'})
    assert tabs[0]['rows']==[[4,2,4]]
    assert 'not-for-export' not in str(tabs)


def test_model_no_future_leak():
    start=a-62*g.DAY
    rows=[dict(point_id=1,business_date=start+j*g.DAY,revenue=D(100)) for j in range(92)]
    before=g.model_choice(rows,start,t,{1:'А'})
    rows+=[dict(point_id=1,business_date=t+g.DAY,revenue=D(100000))]
    assert before==g.model_choice(rows,start,t,{1:'А'})
    assert before['rows'][0][1:]==[28,0,0,0,'Среднее',3100]


@pytest.mark.asyncio
async def test_snapshots_are_scoped_and_filters_only(monkeypatch):
    monkeypatch.setattr(cache,'_cache',cache.OrderedDict())
    doc={'title':'Магазин','tables':[briefs.table('Лист','Название',[['Личные данные']])]}
    params={'view':'report_bonus','point':'1','start':str(a),'end':str(t),'unexpected':'private'}
    token=cache.remember(1,'mini',params,doc)
    assert cache.get(1,'mini',params,token) is doc
    for user,channel,query in [(2,'mini',params),(1,'chat',params),(1,'mini',dict(params,point='2'))]:
        with pytest.raises(ValueError):cache.get(user,channel,query,token)
    data={}
    cache.template(data,1,dict(op='save',snapshot=token))
    assert 'private' not in str(data) and 'Личные данные' not in str(data) and token not in str(data)
    with pytest.raises(ValueError):cache.template({},2,dict(op='save',snapshot=token))
    monkeypatch.setattr(cache,'monotonic',lambda:float('inf'))
    with pytest.raises(ValueError):cache.get(1,'mini',params,token)


@pytest.mark.asyncio
async def test_reuse_excel_and_change_shop(monkeypatch):
    monkeypatch.setattr(route.period_reports,'stores',AsyncMock(return_value={'stores':[dict(point_id=5635,name='Батумская 5'),dict(point_id=2,name='Вольская 62')]}))
    monkeypatch.setattr(route.clock,'closed',lambda stamp:closed)
    fake=AsyncMock(return_value={'title':'Магазин','tables':[briefs.table('Итог','Номер',[[10]])]})
    monkeypatch.setattr(briefs,'build',fake)
    state=dict(actor={'user_id':702},calls=[])
    await route.route('Цель допродаж 38% на Батумской 5 за ноябрь 2026',state)
    assert fake.await_args.kwargs['point']=='5635'
    await route.route('А теперь в Excel',state)
    assert fake.await_count==1
    await route.route('А теперь по Вольской',state)
    assert fake.await_args.kwargs['point']=='2' and fake.await_args.kwargs['goal']==38


def test_excel_validation_rejects_wrong_title():
    doc={'title':'Батумская 5','tables':[briefs.table('Итог','Номер',[[10]])]}
    blob=board.workbook(doc)
    with pytest.raises(ArithmeticError):report_check.verify_export(blob,dict(doc,title='Вольская 62'))


def test_price_timeout_and_old_detail(monkeypatch):
    state=future()
    state['prices'].update(next_run_at=AT.isoformat(),error_type='RuntimeError',result={'stale':True})
    memory,execute=harness(monkeypatch,state)
    memory[maint.state_key('prices',True)]={'current_stage':'price:23109:89'}
    execute.side_effect=TimeoutError()
    asyncio.run(auto_sources.tick())
    result=memory[auto_sources.KEY]['prices']
    assert result['timeout_seconds']==900 and result['price_stage']=='price:23109:89'
    assert result['error_code']=='PRICE_UPDATE_TIMEOUT' and 'result' not in result
    execute.side_effect=None
    result['next_run_at']=AT.isoformat()
    asyncio.run(auto_sources.tick())
    result=memory[auto_sources.KEY]['prices']
    assert 'error_type' not in result and result['status']=='OK'


def test_interrupted_prices_record_time(monkeypatch):
    memory,_=setup(monkeypatch)
    monkeypatch.setattr(maint,'get_settings',settings)
    monkeypatch.setattr(maint,'allowed_point',lambda p:p)
    monkeypatch.setattr(maint,'list_prices',AsyncMock(side_effect=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):asyncio.run(maint.update(component='prices',automatic=True,max_stages=1))
    stage=memory[maint.state_key('prices',True)]
    assert stage['status']=='INTERRUPTED' and stage['done']==[]
    assert stage['stage_seconds']['price_list:23109']>=0


def test_owner_alert_health():
    cfg=settings(auto_bonus_repair_enabled=True,bonus_min_coverage_pct=99,ai_health_alerts=False)
    jobs=future()
    jobs['prices']=dict(status='RUNNING',started_at=(AT-timedelta(hours=1)).isoformat())
    info={'status':'COMPLETE','total':{'coverage_pct':98.94}}
    data=health.describe(jobs,info,cfg,AT)
    assert len(data['warnings'])==2 and not data['alerts']


def test_diagnosis_windows():
    args=diag.parse(['--all'])
    assert len(briefs.TITLES)==25
    assert diag.options('vip',args)['minimum']==5
    assert diag.options('vip',args)['previous_from']=='2026-09-01'
    assert diag.options('forecast',args)['observe_to']=='2026-12-24'
    assert diag.options('migration',args)['point']=='5635'


@pytest.mark.asyncio
async def test_suite_isolated_failures(monkeypatch,capsys):
    from app.db import database
    monkeypatch.setattr(database,'init_db',AsyncMock())
    monkeypatch.setattr(database,'close_db',AsyncMock())
    check=AsyncMock(side_effect=[TypeError('sensitive'),{'status':'OK'}])
    monkeypatch.setattr(diag,'report',check)
    assert await diag.run(diag.parse(['--views','review','bonus']))==1
    assert check.await_count==2 and 'sensitive' not in capsys.readouterr().out


def test_every_report_selectable_in_miniapp():
    import re
    from pathlib import Path
    root=Path(briefs.__file__).parents[1]
    html=(root/'miniapp.html').read_text(encoding='utf-8-sig')
    js=(root/'miniapp.js').read_text(encoding='utf-8-sig')
    reports=re.findall(r'value="report_([^"]+)"',html)
    assert len(reports)==len(set(reports)) and set(reports)==set(briefs.TITLES)
    assert set(re.findall(r"el\('([^']+)'\)",js))<=set(re.findall(r'id="([^"]+)"',html))


@pytest.mark.asyncio
async def test_preview_and_private_export_are_the_same_report(monkeypatch):
    import json
    from io import BytesIO
    from openpyxl import load_workbook
    from fastapi import HTTPException
    from app import miniapp
    monkeypatch.setattr(cache,'_cache',cache.OrderedDict())
    monkeypatch.setattr(miniapp,'identity',int)
    access=AsyncMock(return_value={'role':'full'})
    monkeypatch.setattr(miniapp.acl,'access',access)
    doc=dict(title='Батумская 5',view='pricing',tables=[
        briefs.table('Тест','Номер|Имя',[[x,'=товар'] for x in range(101)])])
    build=AsyncMock(return_value=doc)
    monkeypatch.setattr(briefs,'build',build)
    query=dict(view='report_pricing',start=str(a),end=str(t),point='5635')
    resp=await miniapp.api('board',dict(query),'tma 21')
    data=json.loads(resp.body)
    assert len(data['tables'][0]['rows'])==100 and data['tables'][0]['count']==101
    query.update(snapshot=data['snapshot'])
    resp=await miniapp.api('xlsx',dict(query),'tma 21')
    wb=load_workbook(BytesIO(resp.body),read_only=True)
    try:
        assert wb.active.max_row==103 and wb.active['A103'].value==100
        assert wb.active['B103'].data_type=='s'
    finally:wb.close()
    for uid,point in [('22','5635'),('21','')]:
        with pytest.raises(HTTPException) as e:
            await miniapp.api('xlsx',dict(query,point=point),'tma '+uid)
        assert e.value.status_code==409
    access.return_value={'role':'reader'}
    with pytest.raises(HTTPException) as e:
        await miniapp.api('xlsx',dict(query),'tma 21')
    assert e.value.status_code==403
    assert build.await_count==1


def test_cli_help_needs_no_deployment_environment():
    from pathlib import Path
    from subprocess import run
    import sys
    root=Path(diag.__file__).resolve().parents[1]
    result=run([sys.executable,'-S','-m','scripts.diagnose_080','--help'],cwd=root,capture_output=True,timeout=15)
    assert result.returncode==0
    assert b'--health-only' in result.stdout and all(k.encode() in result.stdout for k in briefs.TITLES)
