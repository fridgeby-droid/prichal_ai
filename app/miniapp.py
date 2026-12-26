"""Telegram Mini App. Identity always comes from verified initData."""
from pathlib import Path
import time

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import APIRouter,Header,HTTPException
from fastapi.responses import HTMLResponse,JSONResponse
from pydantic import BaseModel,ConfigDict,Field

from app.config import get_settings
from app.services import telegram_access as acl, personal_followups as p, morning
from app.services.period_reports import stores,point_filter
from app.services import desk,routines

router=APIRouter(prefix='/miniapp',include_in_schema=False)


def identity(raw):
    try:
        if not raw or len(raw)>12000:raise ValueError
        data=safe_parse_webapp_init_data(get_settings().telegram_bot_token,raw)
        if not -30<=time.time()-data.auth_date.timestamp()<=900 or not data.user or data.user.is_bot:
            raise ValueError
        return data.user.id
    except Exception:
        raise HTTPException(401,'Откройте настройки заново из Telegram.') from None


class Form(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    enabled:bool
    morning:bool
    time:str=Field(pattern='^([01][0-9]|2[0-3]):[0-5][0-9]$')
    point:str=Field(pattern='^[0-9]{0,16}$')
    blocks:list[str]=Field(max_length=9)
    threshold:int=Field(ge=1,le=100)
    week:bool
    month_day:bool
    four:bool
    detail:bool


class Schedule(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    times:dict[str,str|None]
    limits:dict[str,int|None]
    sections:list[str]|None=None

    def checked(self):
        import re
        from app.services.board import SECTIONS
        self.times.setdefault('ceo',None)
        if self.sections is not None and (set(self.sections)-SECTIONS.keys() or (self.times['ceo'] and not self.sections)):
            raise ValueError
        for name in ('bonus_spike','snacks','seller_drop'):self.limits.setdefault(name,None)
        if self.times.keys()!=routines.REPORTS.keys() or self.limits.keys()!=routines.RULES.keys():
            raise ValueError
        for key,t in self.times.items():
            if t is not None and (not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',t)
                                  or (key=='evening' and t<'12:00')):raise ValueError
        for k,v in self.limits.items():
            if v is not None and not 1<=v<={'empty':30,'returns':1000,'bonus_spike':1000000}.get(k,100):raise ValueError
        if self.times['watch'] and not any(self.limits.values()):raise ValueError
        return self.model_dump(exclude_none=True)


class Grant(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    uid:str=Field(pattern='^[1-9][0-9]{0,15}$')
    role:str
    rights:list[str]=Field(max_length=9)


@router.get('')
async def page():
    return HTMLResponse(Path(__file__).with_name('miniapp.html').read_text(encoding='utf-8-sig'),
        headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
                 'Content-Security-Policy':"default-src 'none'; script-src 'self' https://telegram.org; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"})


@router.get('/ui.js')
async def javascript():
    from fastapi.responses import Response
    return Response(Path(__file__).with_name('miniapp.js').read_text(encoding='utf-8-sig'),
                    media_type='application/javascript',headers={'Cache-Control':'no-store'})


def save(state,form,policy):
    if not set(form.blocks)<=set(policy['rights']):raise PermissionError
    for key in ('enabled','morning'):
        p.preferences(state,key,'on' if getattr(form,key) else 'off')
    p.preferences(state,'time',form.time)
    state['digest']=form.model_dump(exclude={'enabled','morning','time'})


@router.post('/api/{action}')
async def api(action:str,payload:dict,authorization:str=Header(default='')):
    uid=identity(authorization.removeprefix('tma '))
    policy=await acl.access(uid)
    if policy['role']=='revoked':raise HTTPException(403,'Доступ закрыт.')
    try:
        with acl.member(uid):
            full=policy['role'] in ('owner','full')
            if action=='auto_tasks':
                if not full:raise PermissionError
                if type(payload.get('enabled')) is not bool:raise ValueError
                await p.edit(uid,lambda s:s.update(auto_tasks=payload['enabled']))
                return JSONResponse({'enabled':payload['enabled']},headers={'Cache-Control':'no-store'})
            if action=='diagnostics':
                if policy['role']!='owner':raise PermissionError
                from app.agent.guard import diagnostics
                from fastapi.encoders import jsonable_encoder
                return JSONResponse(jsonable_encoder(await diagnostics()),headers={'Cache-Control':'no-store'})
            if action=='templates':
                if not full:raise PermissionError
                from app.services.report_snapshots import template
                saved=await p.edit(uid,lambda state:template(state,uid,payload))
                return JSONResponse({'templates':saved},headers={'Cache-Control':'no-store'})
            if action in ('board','xlsx'):
                if not full:raise PermissionError
                from app.services import board
                from app.services import report_snapshots
                handle=payload.pop('snapshot',None)
                import asyncio
                from fastapi.encoders import jsonable_encoder
                target=float(str(payload.get('target',0)))
                if not 0<=target<=1e12:raise ValueError
                if action=='xlsx' and handle is not None:
                    if not isinstance(handle,str):raise HTTPException(422,'Проверьте параметры.')
                    try:
                        doc=report_snapshots.get(uid,'mini',payload,handle)
                    except ValueError as exc:
                        raise HTTPException(409,str(exc)) from None
                elif str(payload.get('view','')).startswith('report_'):
                    from app.services import briefs
                    opts={k:str(payload[k]) for k in ('previous_from','previous_to','observe_to','weights') if k in payload}
                    opts.update({k:int(payload[k]) for k in ('checks','shifts','minimum') if k in payload})
                    if 'rate' in payload:opts['rate']=float(payload['rate'])
                    if 'goal' in payload:opts['goal']=float(payload['goal'])
                    if 'weekday' in payload:opts['weekday']=int(payload['weekday'])
                    doc=await briefs.build(payload['view'][7:],str(payload['start']),str(payload['end']),str(payload.get('point','')),source=str(payload.get('product','')),**opts)
                else:doc=await board.tables(uid,*(str(payload.get(k,'')) for k in ('view','start','end','point','product')),
                                       payload.get('selected',[]),target)
                if action=='xlsx':
                    from fastapi.responses import Response
                    content=await asyncio.to_thread(board.workbook,doc)
                    return Response(content,media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                    headers={'Cache-Control':'no-store','Content-Disposition':'attachment; filename=prichal.xlsx'})
                handle=report_snapshots.remember(uid,'mini',payload,doc)
                preview=dict(doc,snapshot=handle,tables=[
                    dict(t,count=len(t['rows']),rows=t['rows'][:100]) for t in doc['tables']])
                return JSONResponse(jsonable_encoder(preview),headers={'Cache-Control':'no-store'})
            if action in ('control','charts','sample'):
                if not full:raise PermissionError
                from app.services import control
                if action=='charts':
                    result=await control.charts(*(str(payload.get(k,'')) for k in ('start','end','point','other')))
                elif action=='sample':
                    entry=control.Entry.model_validate(payload)
                    if entry.kind=='memory':raise ValueError
                    end=p.closed(p.now())
                    begin=end
                    if entry.cadence=='week':begin=end-control.DAY*6
                    if entry.cadence=='month':begin=end.replace(day=1)
                    result={'text':await control.custom(entry.model_dump(),begin,end)}
                else:
                    result=dict(metrics=control.METRICS,items=await control.manage(uid,str(payload.get('op','list')),payload.get('data'),str(payload.get('id',''))))
                return JSONResponse(result,headers={'Cache-Control':'no-store'})
            if action=='bonus_history':
                if not full:raise PermissionError
                from app.services import bonus_history as history
                if 'paused' in payload:
                    if policy['role']!='owner':raise PermissionError
                    if type(payload['paused']) is not bool:raise ValueError
                    await history.maintenance.save(history.PAUSE,payload['paused'])
                return JSONResponse(await history.dashboard(),headers={'Cache-Control':'no-store'})
            if action in ('desk','task','schedule') and not full:raise PermissionError
            if action=='desk':
                report=await desk.report(**{k:str(payload.get(k,'')) for k in ('view','start','end','point_id','seller_id')},
                                         offset=int(str(payload.get('offset',0))))
                return JSONResponse(report,headers={'Cache-Control':'no-store'})
            if action=='task':
                op=payload.get('op','list')
                if op not in ('list','cancel','pause','resume'):raise ValueError
                def tasks(s):
                    if op!='list':p.task_action(s,op,str(payload.get('id','')))
                    return [dict(id=t['id'],store=t['store'],metric=p.METRICS.get(t['metric'],t['metric']),
                                 end=t['date_to'],status=t['status'],note=t.get('action_note',''),
                                 result=(t.get('result') or {}).get('conclusion','')) for t in p.task_action(s,'list')]
                return JSONResponse({'tasks':await p.edit(uid,tasks)},headers={'Cache-Control':'no-store'})
            if action=='schedule':
                cfg=Schedule.model_validate(payload).checked()
                await p.edit(uid,lambda s:s.update(routines=cfg))
            elif action=='access':
                if policy['role']!='owner':raise PermissionError
                form=Grant.model_validate(payload)
                await acl.grant(uid,int(form.uid),form.role,form.rights)
            elif action=='save':
                form=Form.model_validate(payload)
                await point_filter(form.point)
                await p.edit(uid,lambda s:save(s,form,policy))
            elif action=='preview':
                return JSONResponse({'text':await morning.preview(uid)},headers={'Cache-Control':'no-store'})
            elif action!='state':raise HTTPException(404)
            prefs=await p.edit(uid,lambda s:dict(enabled=s['enabled'],morning=s['morning'],time=s['time'],
                                                **morning.options(s,policy['rights'])))
            locations=[dict(id=r['point_id'],name=r['name']) for r in (await stores())['stores']]
            owner=policy['role']=='owner'
            extras={}
            if full:
                from app.services.board import SECTIONS
                extras=dict(auto_tasks=await p.edit(uid,lambda s:bool(s.get('auto_tasks'))),views=desk.VIEWS,day=str(p.closed(p.now())),today=str(p.local(p.now()).date()),
                            templates=await p.edit(uid,lambda s:s.get('report_templates',[])),
                            weekly_sections=SECTIONS,
                            reports=routines.REPORTS,rules=routines.RULES,
                            routines=await p.edit(uid,lambda s:s.get('routines') or routines.defaults()))
            return JSONResponse(dict(policy=policy,prefs=prefs,stores=locations,blocks=acl.BLOCKS,
                **extras,
                roles=acl.ROLES if owner else {},members=await acl.members(uid) if owner else []),
                headers={'Cache-Control':'no-store'})
    except PermissionError:
        raise HTTPException(403,'Недостаточно прав.') from None
    except ArithmeticError:
        raise HTTPException(422,'Не сошлись контрольные итоги. Отчёт не отправлен.') from None
    except (ValueError,KeyError,TypeError):
        raise HTTPException(422,'Проверьте даты, параметры и выбранную точку.') from None
