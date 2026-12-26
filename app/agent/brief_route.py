"""Route explicit retail questions before invoking the language model."""
import asyncio,re,calendar
from datetime import date,datetime,timedelta
from decimal import Decimal
from app.services import briefs,board,personal_followups as clock,period_reports,store_search
from app.agent import guard

MONTHS='январ феврал март апрел ма июн июл август сентябр октябр ноябр декабр'.split()
MONTH=r'\b(?:январ[ьяе]|феврал[ьяе]|март[ае]?|апрел[ьяе]|ма[йяе]|июн[ьяе]|июл[ьяе]|август[ае]?|сентябр[ьяе]|октябр[ьяе]|ноябр[ьяе]|декабр[ьяе])\b'
DATE=r'(?<!\d)(?:\d{4}-\d\d-\d\d|\d{1,2}\.\d{1,2}\.(?:20\d\d|\d\d))(?!\d)'
def parse_date(x):
    return datetime.strptime(x,'%Y-%m-%d' if '-' in x else '%d.%m.%Y' if len(x.split('.')[-1])==4 else '%d.%m.%y').date()

def kind(t):
    if guard.intent(t) or re.search('поставь|поручени|напомни|повтори задач|через неделю',t):return
    if 'business_analysis' in t and 'book' in t:return
    if 'коммерческий директор' in t and 'проблем' in t:return 'review'
    if 'business_analysis' in t:
        for key in briefs.TITLES:
            if re.search(r'\b'+key+r'\b',t):return key
        return
    if 'rfm' in t or 'рфм' in t:return 'rfm'
    if 'миграци' in t or 'перестал' in t and 'друг' in t and 'магазин' in t:return 'migration'
    if re.search('потерянн.*(vip|вип)|vip.*клиент|не совершили ни одной|не покупали во всей сети',t):return 'vip'
    if 'букв' in t and 'продав' in t and re.search('рейтинг|за смену|отработан',t):return 'letters_rank'
    if re.search('собрал.*(причал|слово)|комплект.*букв|букв.*комплект',t):return 'sets'
    if 'участник' in t and re.search('первой букв|остальн|без букв|исключи.*букв',t):return 'action'
    if re.search('abc|авс|xyz',t):return 'abc'
    if 'бонус' in t and re.search('накаплив|копил|только начисл|групп.*спис',t):return 'bonus'
    if re.search('когорт|удержани.*нов|нов.*вернули|впервые.*вернули',t):return 'cohort'
    if 'постоянн' in t and 'нов' in t and re.search('товар|предпочт|покупа',t):return 'habits'
    if 'сорт' in t and re.search('переход|замещ|перешл|перестал',t):return 'switches'
    if 'продав' in t and 'рейтинг' in t and re.search('наполняем|допродаж|от 100',t):return 'team'
    if 'по часам' in t or 'теплов' in t and 'карт' in t:return 'hours'
    if re.search('способ.*оплат|наличн.*безнал|безнал.*наличн',t):return 'finance'
    if 'прогноз' in t and re.search('mape|факт|точност',t):return 'forecast'
    if re.search('вместе с|совместн.*покуп|режим joint',t):return 'pairs'

def intervals(t,view,closed):
    dates=[parse_date(x) for x in re.findall(DATE,t)]
    if len(dates)>5:return
    opts={}
    if len(dates)==1:return
    if len(dates)>=2:
        a,b=dates[:2]
        if view in ('vip','switches','migration','review') and len(dates)==4:
            (p,q),(a,b)=sorted([tuple(dates[:2]),tuple(dates[2:])])
            opts.update(previous_from=str(p),previous_to=str(q))
        elif len(dates)==3:opts['observe_to']=str(dates[2])
        elif len(dates)>2:return
    else:
        matches=list(re.finditer(MONTH,t))
        years=set(re.findall(r'\b20\d\d\b',t))
        if not matches or len(years)>1:return
        year=int(next(iter(years))) if years else closed.year
        months=[next(j for j,k in enumerate(MONTHS,1) if m[0].startswith(k)) for m in matches]
        def period(n):
            return date(year,n,1),date(year,n,calendar.monthrange(year,n)[1])
        def span(m):
            return re.search(r'(?<![\d.,])(\d{1,2})\s*(?:по|[-–—])\s*(\d{1,2})\s*$',t[:m.start()])
        if view=='forecast':
            if len(months)<3:return
            a,b=period(min(months))[0],period(max(months)-1)[1]
            for j,m in enumerate(matches):
                if months[j]==max(months) and span(m):opts['observe_to']=str(date(year,months[j],int(span(m)[2])))
        elif view=='vip' and len(months)==4 and months==sorted(months):
            p=period(months[0])[0];q=period(months[1])[1]
            a,b=period(months[2])[0],period(months[3])[1]
            for j,idx in enumerate((2,3)):
                day=re.search(r'\b(\d{1,2})\s*$',t[:matches[idx].start()])
                if day:
                    if j:b=b.replace(day=int(day[1]))
                    else:a=a.replace(day=int(day[1]))
            opts.update(previous_from=str(p),previous_to=str(q))
        elif len(months)==2 and view in ('migration','switches','review'):
            p,q=period(min(months));a,b=period(max(months))
            opts.update(previous_from=str(p),previous_to=str(q))
        elif view in ('bonus','cohort') and len(months)==2:
            a,b=period(months[0])
            limit=re.search(r'(?:до|по)\s+(\d{1,2})\s*$',t[:matches[1].start()])
            if not limit:return
            opts['observe_to']=str(date(year,months[1],int(limit[1])))
        elif len(months)==1:
            a,b=period(months[0]);m=span(matches[0])
            if m:a=a.replace(day=int(m[1]));b=b.replace(day=int(m[2]))
            elif re.search(r'\b\d{1,2}\s*$',t[:matches[0].start()]):return
        elif len(months)<=3 and view in ('abc','finance') and months==sorted(months):
            a,b=period(months[0])[0],period(months[-1])[1]
        else:return
        if b>closed and a<=closed and not span(matches[-1]):b=closed
    return dict(view=view,start=str(a),end=str(b),**opts)

def options(t,view):
    def number(pattern,default):
        m=re.search(pattern,t)
        return int(m[1]) if m else default
    opts={}
    if view=='pairs':
        m=re.search(r'(?:вместе со? |source\s*[=:]?\s*)[«"]?([^»,?"\n]+)',t)
        if not m:return
        name=re.split(r'\s+(?:на|во?|за|с|по|без|топ|вместе)\s+',m[1])[0].strip(' .')
        opts.update(source=re.sub(r'сливочным элем','сливочный эль',name),exclude=bool(re.search('без тар|без пакет|исключ|расходник',t)))
    if view=='hours':
        found=[j for j,k in enumerate(['понедель','вторник','среду|средам|среды','четверг','пятниц','суббот','воскресен']) if re.search(k,t)]
        if len(found)>1:return
        opts['weekday']=found[0] if found else -1
    if view in ('vip','migration','habits'):
        opts['minimum']=number(r'(?:minimum\s*=?|минимум(?: в)?|не менее|от)\s*(\d+)(?=\s*(?:(?:разн\w* )?(?:дн|ден|бизнес)|[.,]|$))',4 if view=='habits' else 0)
    if view=='team':
        opts.update(checks=number(r'(?:min_checks\s*=\s*|)(\d+)\s*(?:чек|(?=,?\s*min_shifts))',100),shifts=number(r'(\d+)\s*смен|min_shifts=(\d+)',5) if 'min_shifts' not in t else number('min_shifts *= *([0-9]+)',5))
    if view=='finance':
        m=re.search(r'(\d+(?:[.,]\d+)?)\s*%',t)
        if m:opts['rate']=float(m[1].replace(',','.'))
    return opts

def fmt(x):
    if x is None:return '—'
    if isinstance(x,(Decimal,float)):return f'{x:,.2f}'.replace(',',' ').replace('.',',')
    return str(x).replace('\n',' ')[:180]

def render(doc,view,limit=20):
    text=[doc['title']]
    if view=='hours':
        hours=[r for r in doc['tables'][0]['rows'] if r[1] is not None]
        if hours:
            best=max(hours,key=lambda r:r[1])
            peak=max(hours,key=lambda r:r[4])
            text+=[f'Пик платежей · {peak[0]:02}:00 · {fmt(peak[2])} в день',f'Пик выручки · {best[0]:02}:00 · {fmt(best[1])} ₽ в день']
    if view=='forecast':
        stations=next((t['rows'] for t in doc['tables'] if t['title']=='Модель по дням недели'),[])
        deficits=[r for r in stations if r[4] is not None and r[4]<0]
        if deficits:
            low=min(deficits,key=lambda r:r[4])
            text.append(f'Максимальное отставание · {low[0]} · {fmt(low[4])} ₽')
    if view=='team':text.append('Баллы относительно лидеров своей точки и смены. Сравнение по учёткам.')
    if view=='abc':text.append('ABC по доле суммы, XYZ по объёму. ? — недостаточно данных.')
    if view=='sets':text.append('Только уникальные числовые номера без найденного возврата за период.')

    for tab in doc['tables']:
        title=tab['title'];rows=tab['rows']
        if not rows:continue
        if view=='hours' and title!='Часы платежей':continue
        if view=='forecast' and title in ('Дневной прогноз','Сравнение моделей'):continue
        if view=='letters_rank' and title!='Рейтинг сети':continue
        if view=='abc' and title=='ABC XYZ':continue
        if view=='abc' and title.startswith('Топ ') and not rows:continue
        take=24 if view=='hours' else limit
        if title in ('Проверка номеров','Сорта'):take=5
        text+=['',title+(' · первые '+str(take)+' из '+str(len(rows)) if len(rows)>take else ''),' · '.join(tab['headers'])]
        text.extend(' · '.join(map(fmt,r)) for r in rows[:take])
    return '\n'.join(text)

async def deliver(state,opts,excel,plain=True,limit=20):
    doc=await briefs.build(**opts)
    view=opts['view']
    full=render(doc,view,limit)
    large=len(full)>7500
    answer=full if plain and not large else doc['title']+'\n'+'\n'.join(f"{t['title']} · {len(t['rows'])} строк" for t in doc['tables'])
    stem=f"prichal-{view}-{opts['point'] or 'network'}-{opts['start']}-{opts['end']}"
    files=[]
    if plain and large:files.append(dict(filename=stem+'.txt',content=full.encode('utf-8-sig')))
    if excel or large:
        content=await asyncio.to_thread(board.workbook,doc)
        files.append(dict(filename=stem+'.xlsx',content=content))
        answer+='\nExcel · все строки'
    if any(len(x['content'])>45*1024*1024 for x in files):raise ValueError('Уменьшите период.')
    state.update(point_id=opts['point'] or 'network',ambiguous=False,last_report=dict(kind='brief',arguments=opts),attachments=files)
    state['calls'].append('brief_'+view)
    return answer

async def route(text,state):
    t=' '.join(text.casefold().replace('ё','е').split())
    excel=bool(re.search(r'excel|xlsx|[эеи]ксел',t)) and not re.search(r'(?:без|не нужен)\s+(?:excel|[эе]ксел)|excel (?:пока )?не',t)
    prev=state.get('last_report') or {}
    if prev.get('kind')=='brief' and re.fullmatch(r'(?:а |теперь |в |сделай |выгрузи |покажи |пришли )*(?:excel|xlsx|[эе]ксел[ьяе]*|текстом)[.!]?',t):
        return await deliver(state,prev['arguments'],excel,not excel)
    view=kind(t)
    if not view or re.search(r'только (?:ночн|дневн)|за (?:дневн|ночн)|без (?:ночн|дневн)',t):return
    opts=intervals(t,view,clock.closed(clock.now()))
    more=options(t,view)
    if not opts or more is None:return
    if view=='team' and 'веса' in t:return
    if state.get('filters',{}).get('shift') and view not in ('team','letters_rank'):return
    pid=re.search(r'(?:point_id|id точки)\s*[=:]?\s*(\d+)',t)
    network=re.search(r'\b(?:network|вс\w* (?:точк|магазин)|сет[ьи])',t)
    point=pid[1] if pid else None
    if not pid:
        words=store_search.tokens(t,True)
        hits=[]
        for shop in (await period_reports.stores())['stores']:
            street={w for w in store_search.tokens(shop['name'],True) if w.isalpha() and len(w)>=3}
            if street and street<=words:hits.append(str(shop['point_id']))
        if len(hits)>1:return 'Найдено несколько точек. Для этого отчёта укажите один адрес или ID.'
        if hits:point=hits[0]
        elif network or 'нашей сети' in t:point=''
    if point is None:
        if state.get('continuation') and state.get('point_id') and not re.search('магазин|точк|на [а-я]+ой',t):
            point='' if state['point_id']=='network' else str(state['point_id'])
        else:return 'Укажите магазин или добавьте «по сети».'

    opts.update(point=point,**more)
    if view=='review' and 'директор' in t:
        state['review']=opts
        return
    m=re.search(r'топ[ -]?(\d+)',t)
    return await deliver(state,opts,excel,True,min(100,max(1,int(m[1]))) if m else 20)
