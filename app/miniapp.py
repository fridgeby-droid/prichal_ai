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
    blocks:list[str]=Field(max_length=8)
    threshold:int=Field(ge=1,le=100)
    week:bool
    month_day:bool
    four:bool
    detail:bool


class Grant(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
    uid:str=Field(pattern='^[1-9][0-9]{0,15}$')
    role:str
    rights:list[str]=Field(max_length=8)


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
            if action=='access':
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
            return JSONResponse(dict(policy=policy,prefs=prefs,stores=locations,blocks=acl.BLOCKS,
                roles=acl.ROLES if owner else {},members=await acl.members(uid) if owner else []),
                headers={'Cache-Control':'no-store'})
    except PermissionError:
        raise HTTPException(403,'Недостаточно прав.') from None
    except ValueError:
        raise HTTPException(422,'Проверьте ID, настройки и выбранную точку.') from None
