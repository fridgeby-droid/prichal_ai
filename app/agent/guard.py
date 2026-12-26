"""Request-local filters. No prompts or raw financial results in diagnostic logs."""
import re
import os
import json
import logging
from uuid import uuid4
from datetime import datetime,timezone
from decimal import Decimal
from app.db.database import pool


def intent(text):
    t=text.lower().replace('ё','е')
    if re.search(r'\b(?:не|нельзя|без|отмени)\b.{0,50}(?:задач|поруч|став|созда|провер|напом)',t):return False
    return bool(re.search(r'\b(?:поставь|создай|добавь|запланируй|сохрани|продли|повтори)\b.{0,45}(?:задач|поручен|провер|наблюден)|\bнапомни\b|(?:через .{1,20}|завтра).{0,16}проверь|проверь.{0,60}через (?:недел|месяц|\d+)',t))


def begin(state,text):
    t=text.lower().strip()
    follow=bool(re.match(r'^(а |теперь|только|сравни с|то же|так же|аналогично|разбей|покажи их|и |сравни эти|сравни их|по ним|продолж|выгрузи|сделай то же)',t))
    if not follow:
        state.pop('filters',None)
        state.pop('points',None)
    f=state.setdefault('filters',{})
    if re.search(r'\bночн',t) and not re.search(r'\bдневн',t):f['shift']='NIGHT'
    elif re.search(r'\bдневн',t) and 'ночн' not in t and 'смен' in t:f['shift']='DAY'
    elif 'обе смен' in t or 'все смен' in t or 'ночн' in t and 'дневн' in t or 'за сутки' in t:f.pop('shift',None)
    state.update(allow_task=intent(text),calls=[],allow_network=bool(re.search('сет[ьи]|всем магазин|всех магазин|все магазин',t)),continuation=follow)


def bind(state,bound,name):
    f=state.setdefault('filters',{})
    args=bound.arguments
    params=bound.signature.parameters
    if state.get('continuation'):
        for k in ('date_from','date_to','start','end','seller_id'):
            if k in params and not args.get(k) and f.get(k):args[k]=f[k]
    if state.get('resolved_here') and state.get('ambiguous') and args.get('point_id')=='network' and not state.get('allow_network'):
        raise ValueError('Уточните точку вместо запроса сети')
    if 'point_id' in params and args.get('point_id')=='network' and (state.get('continuation') or state.get('resolved_here')) and not state.get('allow_network') and state.get('point_id') not in ('network',None,''):
        raise ValueError('Для выбранной точки укажите её ID. Сеть не запрошена.')
    fixed=f.get('shift')
    if fixed and name in ('get_period_summary','compare_sales_periods','get_day_night_breakdown','director_report'):
        raise ValueError('Сохранён фильтр '+fixed+'. Используй business_analysis factors с shift или get_sales_breakdown.')
    if fixed and 'shift' in params and name not in ('create_followup_task',):
        args['shift']=fixed


def record(state,bound,name,output):
    data=json.loads(output) if isinstance(output,str) else output
    if not isinstance(data,dict) or data.get('error'):return
    if data.get('view')=='factors':
        state['bridge']=(data.get('data') or {}).get('calendar_bridge')
    f=state.setdefault('filters',{})
    for k in ('date_from','date_to','start','end','previous_from','previous_to','point_id','seller_id','shift','product','query','category','group_by'):
        v=bound.arguments.get(k)
        if v:f[k]=str(v)[:128]
    if f.get('point_id') and f['point_id']!='network':
        state['points']=list(dict.fromkeys(state.get('points',[])+[f['point_id']]))[-5:]
    for k in ('date_from','date_to','start','end'):
        if bound.arguments.get(k):f[dict(date_from='start',date_to='end',start='date_from',end='date_to')[k]]=bound.arguments[k]
    f['last_tool']=name


async def log_request(uid,state,result,error,seconds):
    if not uid:return
    try:
        usage=getattr(getattr(result,'context_wrapper',None),'usage',None)
        n=getattr(usage,'input_tokens',None)
        m=getattr(usage,'output_tokens',None)
        cached=getattr(getattr(usage,'input_tokens_details',None),'cached_tokens',0) or 0
        cost=None
        if n is not None and m is not None and os.getenv('AI_INPUT_USD_M') and os.getenv('AI_OUTPUT_USD_M'):
            price=Decimal(os.environ['AI_INPUT_USD_M'])
            cost=str(((n-cached)*price+cached*Decimal(os.getenv('AI_CACHED_USD_M') or str(price))+m*Decimal(os.environ['AI_OUTPUT_USD_M']))/1000000)
        data=dict(uid=str(uid),input=n,output=m,estimate_usd=cost,seconds=round(seconds,2),error=error,
                  tools=state.get('calls',[])[:60],at=datetime.now(timezone.utc).isoformat())
        await pool().execute("INSERT INTO app_meta(key,value) VALUES($1,$2::jsonb)",'usage:v6:'+uuid4().hex,json.dumps(data))
    except Exception:
        logging.getLogger(__name__).warning('Не удалось записать статистику запроса')


async def diagnostics():
    from app.version import APP_VERSION
    async with pool().acquire() as db:
        sync=await db.fetchrow('SELECT status,started_at,finished_at,date_from,date_to FROM sync_runs ORDER BY id DESC LIMIT 1')
        stats=await db.fetch("""SELECT value->>'uid' uid,count(*) requests,sum((value->>'input')::bigint) tokens_in,
          sum((value->>'output')::bigint) tokens_out,sum((value->>'estimate_usd')::numeric) cost,
          count(value->>'estimate_usd') priced,count(value->>'error') errors
          FROM app_meta WHERE key LIKE 'usage:v6:%' AND updated_at>=now()-interval '30 days' GROUP BY 1""")
        recent=await db.fetch("SELECT value FROM app_meta WHERE key LIKE 'usage:v6:%' ORDER BY updated_at DESC LIMIT 30")
        last=await db.fetchval('SELECT max(business_date) FROM retail_sales WHERE NOT deleted')
    from app.services.daily_reconcile import inspect
    quality=await inspect()
    from app.services.source_health import snapshot
    return dict(version=APP_VERSION,health=await snapshot(),quality={k:quality.get(k) for k in ('closed_through','missing_load','pending_reconcile','review')},sync=dict(sync) if sync else None,last=last,users=list(map(dict,stats)),
                recent=[json.loads(r['value']) if isinstance(r['value'],str) else r['value'] for r in recent])


def compute(expression):
    """Bounded decimal arithmetic. No names, calls or exponentiation."""
    import ast
    import operator
    text=expression.strip().replace('−','-').replace('×','*').replace(',','.')
    if len(text)>200 or not re.fullmatch(r'[0-9.()+*/ \-]+',text):raise ValueError('Нужно арифметическое выражение')
    ops={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv}
    def value(x):
        if isinstance(x,ast.Constant) and type(x.value) in (int,float):
            return Decimal(ast.get_source_segment(text,x))
        if isinstance(x,ast.BinOp) and type(x.op) in ops:
            return ops[type(x.op)](value(x.left),value(x.right))
        if isinstance(x,ast.UnaryOp) and type(x.op) in (ast.USub,ast.UAdd):
            return (-1 if isinstance(x.op,ast.USub) else 1)*value(x.operand)
        raise ValueError('Допустимы только + − × / и скобки')
    return value(ast.parse(text,mode='eval').body)


def verify(answer,state):
    if re.search(r'(задача|поручение)\s+(?:успешно\s+)?(?:поставлен|сохранен|создан)',answer.casefold().replace('ё','е')) and not state.get('created_task'):
        return 'Создание поручения не подтверждено. Проверьте раздел «Задачи».'
    for line in answer.splitlines():
        # Check standalone numeric equations, not currencies with scaling or percentages.
        expr=line.replace('**','').replace('−','-').replace('×','*').strip()
        match=re.fullmatch(r'(?:Проверка:\s*)?([0-9.,()+*/ \-]+)=\s*([+-]?\d+(?:[.,]\d+)?)(?:\s*(?:тыс\. )?₽)?',expr)
        if match:
            try:
                x=compute(match[1])
                y=Decimal(match[2].replace(',','.'))
            except Exception:continue
            if abs(x-y)>Decimal('0.01'):
                return 'Итоги расчёта расходятся. Проверка не пройдена.'
    return answer

