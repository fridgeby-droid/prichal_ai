"""Private management workspace. KPI formulas shared by charts, targets and deliveries."""
from collections import defaultdict, Counter
from datetime import timedelta,date
from uuid import uuid4
from decimal import Decimal as D
from pydantic import BaseModel, Field, ConfigDict, model_validator
from app.db.database import pool
from app.services import desk, personal_followups as p, period_reports as periods
from app.services.bonus_identity import BONUS_CURRENT
from app.services.purchase_loyalty import classify
from app.services.morning import number

METRICS={'revenue':'Выручка, ₽','checks':'Чеки','average':'Средний чек, ₽','basket':'Наполняемость чека',
         'cards':'Доля карт, %','bags':'Пакеты, % покупок','returns':'Возвраты, %','new':'Новые клиенты',
         'day':'Дневная смена, ₽','night':'Ночная смена, ₽','plan':'Выполнение плана, %'}
DAY=timedelta(days=1)


class Entry(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True,allow_inf_nan=False)
    id:str=Field(default='',pattern='^([a-f0-9]{12})?$')
    kind:str
    name:str=Field(min_length=1,max_length=350)
    point:str=Field(default='',pattern='^[0-9]{0,16}$')
    seller:str=Field(default='',pattern='^[0-9]{0,18}$')
    metrics:list[str]=Field(default_factory=list,max_length=11)
    target:float=Field(default=0,ge=0,le=1e10)
    cadence:str='week'
    weekday:int=Field(default=0,ge=0,le=6)
    time:str=Field(default='11:00',pattern='^([01][0-9]|2[0-3]):[0-5][0-9]$')
    enabled:bool=True
    source:str=Field(default='',max_length=120)
    extra:str=Field(default='',max_length=120)

    @model_validator(mode='after')
    def check(self):
        if self.kind not in ('memory','goal','report') or not self.name.strip():raise ValueError('Укажите название')
        if self.kind=='memory':return self
        if len(self.name)>70 or self.cadence not in ('day','week','month'):raise ValueError('Проверьте период и название')
        if self.kind=='goal' and self.metrics==['attachment']:
            if self.seller and not int(self.seller):raise ValueError('Проверьте ID продавца')
            if not 0<self.target<=100:raise ValueError('Цель допродаж от 0 до 100%, больше нуля')
            for value in (self.source,self.extra):
                if not all(part.strip() for part in value.split('|')):raise ValueError('Укажите основу и дополнение')
            if {s.strip().casefold() for s in self.source.split('|')} & {s.strip().casefold() for s in self.extra.split('|')}:
                raise ValueError('Основной товар и дополнение должны различаться')
            self.cadence='day'
            return self
        if not self.metrics or set(self.metrics)-METRICS.keys() or len(set(self.metrics))!=len(self.metrics):raise ValueError('Выберите показатели')
        if self.seller and ('plan' in self.metrics or not int(self.seller)):raise ValueError('План задан по магазину')
        if self.kind=='goal':
            if len(self.metrics)!=1 or (not self.target and self.metrics!=['returns']):raise ValueError('Нужен один показатель и цель')
            if self.metrics[0] in ('cards','bags') and self.target>100:raise ValueError('Проверьте процент')
            self.cadence='day'
        return self


def update(state,action,entry=None,key=''):
    items=state.setdefault('control',{})
    if action=='delete':
        if key not in items:raise ValueError('Запись не найдена')
        items.pop(key)
        state.get('deliveries',{}).pop('custom:'+key,None)
    elif action=='save':
        if entry.id:
            if items.get(entry.id,{}).get('kind')!=entry.kind:raise ValueError('Проверьте ID')
        else:
            for old in items.values():
                if old['kind']==entry.kind and old['name']==entry.name:
                    if Entry.model_validate(old).model_dump()==dict(entry.model_dump(),id=old['id']):return list(items.values())
                    raise ValueError('С таким названием уже есть запись. Укажите её ID.')
            if len(items)>=40:raise ValueError('Не более 40 записей')
        key=entry.id or uuid4().hex[:12]
        items[key]=dict(entry.model_dump(),id=key)
    elif action!='list':raise ValueError('Неизвестное действие')
    return list(items.values())


async def manage(uid,action='list',data=None,key=''):
    entry=Entry.model_validate(data) if action=='save' else None
    if entry and entry.point:await periods.point_filter(entry.point)
    if action=='list':
        async with pool().acquire() as conn:
            raw=await conn.fetchval('SELECT value FROM app_meta WHERE key=$1',p.PREFIX+str(uid))
        return list((p.decode(raw) if raw else {}).get('control',{}).values())
    return await p.edit(uid,lambda s:update(s,action,entry,key))


SQL=f"""WITH lines AS (
 SELECT i.point_id,i.sale_id,count(*) n,bool_or(lower(i.name) LIKE '%пакет%') bags
 FROM retail_sale_items i JOIN retail_sales s USING(point_id,sale_id)
 WHERE NOT i.refused AND NOT i.is_return AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3) AND ($4::bigint IS NULL OR s.seller_id=$4)
 GROUP BY i.point_id,i.sale_id
), firsts AS (
 SELECT DISTINCT ON(customer_id) point_id,sale_id FROM retail_sales WHERE NOT deleted
 AND NOT is_return AND customer_id IS NOT NULL AND business_date<=$2
 ORDER BY customer_id,business_date,sale_datetime,point_id,sale_id
)
SELECT s.point_id,s.business_date,s.customer_id,b.status,b.response,{BONUS_CURRENT} fresh,
 coalesce(i.n,0) n,coalesce(i.bags,false) bags,f.sale_id IS NOT NULL newcomer
 FROM retail_sales s LEFT JOIN lines i USING(point_id,sale_id)
 LEFT JOIN firsts f USING(point_id,sale_id) LEFT JOIN bonus_observations b USING(point_id,sale_id)
 WHERE NOT s.deleted AND NOT s.is_return AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3) AND ($4::bigint IS NULL OR s.seller_id=$4)"""


def ratio(a,b,scale=1):
    return round(float(a)/float(b)*scale,2) if b else None


def measures(rows,c,plans):
    if not rows:return {}
    x=desk.base(rows)
    rev=x['revenue']
    plan=desk.plan_total(rows,plans)
    values=dict(revenue=round(float(rev),2),checks=x['checks'],average=ratio(rev,x['checks']),
                returns=ratio(x['returns'],rev,100),basket=ratio(c['lines'],c['n']),bags=ratio(c['bags'],c['n'],100),
                cards=ratio(c['cards'],c['n'],100) if not c['unknown'] else None,
                new=c['new'] if c['n'] else None,plan=ratio(rev,plan,100))
    for k in ('day','night'):
        amounts=[r['revenue'] for r in rows if r['shift_type']==k.upper()]
        values[k]=round(float(sum(amounts)),2) if amounts else None
    return values


async def series(a,b,point='',seller='',by='date'):
    pid=await periods.point_filter(point)
    sid=int(seller) if seller else None
    if sid is not None and not 0<sid<2**63:raise ValueError('Проверьте ID')
    def key(row):
        return str(row['business_date']) if by=='date' else str(row['point_id']) if by=='store' else 'all'
    grouped=defaultdict(list);counts=defaultdict(Counter)
    async with pool().acquire() as conn,conn.transaction(readonly=True,isolation='repeatable_read'):
        payments=await conn.fetch(desk.detail.PAYMENTS,a,b,pid,sid,None) if sid else await conn.fetch(periods.PAYMENTS_SQL,a,b,pid)
        plans=[] if sid else await conn.fetch(desk.PLAN,a,b,pid)
        for r in payments:grouped[key(r)].append(r)
        async for r in conn.cursor(SQL,a,b,pid,sid,prefetch=400):
            c=counts[key(r)]
            c['n']+=1;c['lines']+=r['n'];c['bags']+=int(r['bags']);c['new']+=int(r['newcomer'])
            group=classify(r)[0]
            c['unknown']+=int(group=='unknown');c['cards']+=int(group=='with_card')
    return {k:measures(rows,counts[k],plans) for k,rows in grouped.items()}


async def charts(start,end,point='',other=''):
    a,b=periods.period(start,end)
    if other and point==other:raise ValueError('Укажите разные магазины')
    names={r['point_id']:r['name'] for r in (await periods.stores())['stores']}
    dates=[str(a+i*DAY) for i in range((b-a).days+1)]
    curves=[]
    for pid in ([point,other] if other else [point]):
        data=await series(a,b,pid)
        curves.append(dict(name=names.get(pid,'Сеть'),values=[data.get(day,{}) for day in dates]))
    totals=await series(a,b,by='store')
    return dict(dates=dates,curves=curves,ranking=[dict(name=names.get(k,k),values=v) for k,v in totals.items()])


def render(entry,data,names):
    rows=[entry['name']]
    if entry['kind']=='goal':
        metric=entry['metrics'][0]
        v=data.get('all',{}).get(metric)
        target=entry['target']
        ok=None if v is None else v<=target if metric=='returns' else v>=target
        rows.append(METRICS[metric]+' · '+number(v)+' / '+number(target))
        rows.append('Недостаточно данных' if ok is None else '✅ Цель достигнута' if ok else '⚠️ Отклонение от цели')
    else:
        for k,values in sorted(data.items()):
            rows.append(names.get(k,k)+'\n'+' · '.join(METRICS[m]+' '+number(values.get(m)) for m in entry['metrics']))
        if not data:rows.append('Нет записей')
    return '\n\n'.join(rows)


async def custom(entry,a,b):
    names={r['point_id']:r['name'] for r in (await periods.stores())['stores']}
    scope=names.get(entry['point'],'Сеть')+(' · ID '+entry['seller'] if entry['seller'] else '')
    if entry['kind']=='goal' and entry['metrics']==['attachment']:
        from app.services.control_insights import joint
        pid=await periods.point_filter(entry['point'])
        result=await joint(a,b,pid,entry['source'],entry['extra'],10,seller_id=int(entry['seller']) if entry['seller'] else None)
        n,hits=result['eligible'],result['both']
        target=D(str(entry['target']))
        status='Нет покупок основы' if not n else '✅ Цель достигнута' if hits*100>=target*n else '⚠️ Ниже цели'
        return (f"{scope} · {a:%d.%m.%Y} — {b:%d.%m.%Y}\n{entry['name']}\n"
                f"{entry['source']} → {entry['extra']}\n"
                f"С дополнением {hits} из {n} · "+(number(result['rate'])+'%' if n else 'н/д')+
                f" · цель {number(target)}%\n{status}")
    data=await series(a,b,entry['point'],entry['seller'],'all' if entry['kind']=='goal' else 'store')
    return f'{scope} · {a:%d.%m.%Y} — {b:%d.%m.%Y}\n'+render(entry,data,names)

