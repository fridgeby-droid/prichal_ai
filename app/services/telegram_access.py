"""Private Telegram identities. Only the environment owner can edit the access list."""
import json
from contextlib import contextmanager

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from app.config import get_settings,active_member
from app.db.database import pool

PREFIX='assistant:access:v1:'
BLOCKS={'shifts':'Смены','stores':'Магазины','month':'С начала месяца и прогноз',
        'sellers':'Продавцы','products':'Товары','loyalty':'Бонусы и клиенты',
        'letters':'Акция ПРИЧАЛ','alerts':'Отклонения и проверки','tenders':'Наличные и безналичные'}
ROLES={'reader':['month','shifts'],'manager':['month','shifts','stores','products','sellers'],
       'director':list(BLOCKS),'full':list(BLOCKS),'revoked':[]}


def decode(v):
    return json.loads(v) if isinstance(v,str) else v


def resolve(uid,stored):
    cfg=get_settings()
    if uid==cfg.telegram_owner_id:
        return {'role':'owner','rights':list(BLOCKS)}
    if stored:
        data=decode(stored)
        return dict(data,rights=list(BLOCKS)) if data['role']=='full' else data
    role='full' if uid in cfg.configured_ids else 'revoked'
    return dict(role=role,rights=ROLES[role])


async def access(uid):
    if uid==get_settings().telegram_owner_id:
        return resolve(uid,None)
    async with pool().acquire() as conn:
        raw=await conn.fetchval('SELECT value FROM app_meta WHERE key=$1',PREFIX+str(uid))
    return resolve(uid,raw)


async def members(uid):
    if uid!=get_settings().telegram_owner_id or not uid:
        raise PermissionError
    async with pool().acquire() as conn:
        rows=await conn.fetch('SELECT key,value FROM app_meta WHERE key LIKE $1',PREFIX+'%')
    raw={int(r['key'][len(PREFIX):]):r['value'] for r in rows}
    return [dict(id=str(k),**resolve(k,raw.get(k))) for k in sorted(set(raw)|get_settings().configured_ids) if k!=uid]


async def grant(owner,uid,role,rights):
    if not owner or owner!=get_settings().telegram_owner_id or uid==owner:
        raise PermissionError
    if not 0<uid<2**52 or role not in ROLES or not set(rights)<=set(BLOCKS):
        raise ValueError('Проверьте ID и права.')
    data=dict(role=role,rights=ROLES[role] if role in ('revoked','full') else sorted(set(rights)))
    async with pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("""INSERT INTO app_meta(key,value) VALUES($1,$2::jsonb)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()""",
                PREFIX+str(uid),json.dumps(data))
            if role=='revoked':
                await conn.execute("""UPDATE app_meta SET value=value || '{"enabled":false}'::jsonb,
                    updated_at=now() WHERE key=$1""",'assistant:personal:v1:'+str(uid))


@contextmanager
def member(uid):
    token=active_member.set(uid)
    try:
        yield
    finally:
        active_member.reset(token)


def button():
    return InlineKeyboardButton(text='⚙️ Настройки и доступ',web_app=WebAppInfo(url=get_settings().telegram_mini_app_url))


async def gate(handler,event,data):
    msg=event.message
    cb=event.callback_query
    user=cb.from_user if cb else msg.from_user if msg else None
    if not user:
        return await handler(event,data)
    uid=user.id
    private=bool(msg and msg.chat.type=='private')
    cmd=(msg.text or '').split()[0].split('@')[0].lower() if msg and (msg.text or '').strip() else ''
    if private and cmd=='/whoami':
        return await msg.answer(f'Ваш Telegram ID · {uid}')
    policy=await access(uid)
    role=policy['role']
    if role=='revoked':
        if cb:return await cb.answer('Доступ закрыт.',show_alert=True)
        if private:return await msg.answer(f'Доступ закрыт. Передайте владельцу свой Telegram ID · {uid}')
        return
    with member(uid):
        if private and cmd in ('/settings','/admin'):
            return await msg.answer('Настройки Причал AI',reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button()]]))
        if role in ('owner','full'):
            if uid not in get_settings().configured_ids and not (private or (cb and cb.message and cb.message.chat.type=='private')):
                return
            return await handler(event,data)
        if cb:return await cb.answer('Откройте настройки через /menu.',show_alert=True)
        if not private:return
        if cmd=='/morning':
            from app.services.morning import preview
            return await msg.answer(await preview(uid),parse_mode=None)
        return await msg.answer('Вам доступны утренний отчёт /morning и личные настройки.',
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[button()]]))
