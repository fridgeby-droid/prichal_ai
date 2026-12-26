"""Short lived, user-scoped results. Only the opaque handle enters chat history."""
import asyncio
import secrets
from collections import OrderedDict
from time import monotonic

TTL=900
MAX_CELLS=800_000
MAX_DOCS=24
_cache=OrderedDict()


def _forget(token):
    _cache.pop(token,None)


def remember(user,channel,params,doc):
    if not user:return None
    size=sum((len(t['rows'])+2)*len(t['headers']) for t in doc['tables'])
    if size>MAX_CELLS:return None
    now=monotonic()
    for token,(expiry,owner,kind,*_) in list(_cache.items()):
        if expiry<=now or (owner,kind)==(user,channel):_forget(token)
    while len(_cache)>=MAX_DOCS or sum(v[-1] for v in _cache.values())+size>MAX_CELLS:
        _cache.popitem(last=False)
    token=secrets.token_urlsafe(24)
    _cache[token]=(now+TTL,user,channel,dict(params),doc,size)
    asyncio.get_running_loop().call_later(TTL,_forget,token)
    return token


def get(user,channel,params,token):
    entry=_cache.get(token)
    if entry and entry[0]>monotonic() and entry[1:4]==(user,channel,params):
        return entry[4]
    raise ValueError('Срок хранения отчёта истёк или изменились параметры. Постройте отчёт заново.')


def chat_result(user,token):
    entry=_cache.get(token)
    if not entry or entry[1:3]!=(user,'chat'):
        raise ValueError('Этот отчёт недоступен. Повторите запрос.')
    return entry[3],get(user,'chat',entry[3],token)


def template(state,user,payload):
    """Keep filters only, never raw report rows, auth headers or snapshot tokens."""
    items=state.setdefault('report_templates',[])
    op=payload.get('op')
    if op=='save':
        token=payload.get('snapshot')
        entry=_cache.get(token) if isinstance(token,str) else None
        if not entry or entry[1:3]!=(user,'mini'):raise ValueError
        options=entry[3]
        doc=get(user,'mini',options,token)
        if not options['view'].startswith('report_'):raise ValueError
        keep=('view','start','end','point','previous_from','previous_to','observe_to','checks','minimum',
              'shifts','weights','product','weekday','goal','rate')
        params={k:options[k] for k in keep if k in options}
        if any(not isinstance(v,(str,float,int)) or len(str(v))>150 for v in params.values()):raise ValueError
        items[:]=[x for x in items if x['params']!=params]
        if len(items)>=15:raise ValueError
        label=str(payload.get('label') or '').strip()[:70] or doc['title'][:140]
        items.insert(0,dict(id=secrets.token_hex(8),label=label,params=params))
    elif op=='remove':
        items[:]=[x for x in items if x['id']!=payload.get('id')]
    elif op!='list':raise ValueError
    return items
