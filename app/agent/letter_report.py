"""Deterministic reports for explicit letter requests and format-only follow-ups."""
import asyncio
import re
from datetime import datetime
from app.services import board,letter_shifts as letters,period_reports,store_search

def request(text,previous=None):
    t=' '.join(text.lower().replace('ё','е').split()).strip(' .!?')
    excel=bool(re.search(r'excel|xlsx|эксел|ексел|иксел',t))
    plain=bool(re.search(r'текст|сообщени|в чат',t))
    mode='both' if excel and plain else 'xlsx' if excel else 'text'
    if previous and previous.get('kind')=='letter_shifts' and re.fullmatch(
            r'(?:(?:а |и |теперь |то же |добавь |покажи |сделай |для |по |с |на )+)(?:всем точкам|всех точек|всей сети|продавцов|продавцами|продавцам)(?: и (?:добавь |с )?продавц(?:ов|ами|ам))?(?: в (?:excel|эксель))?',t):
        args=dict(previous['arguments'],mode=mode)
        if 'продавц' in t:args['by_seller']=True
        if 'все' in t:args['point']=''
        return args
    if previous and previous.get('kind')=='letter_shifts' and re.fullmatch(
            r'(?:(?:а |и |теперь |то же |покажи |выгрузи |сделай |пришли |в |мне )*)(?:excel|xlsx|[эеи]ксел[ьяе]*|текстом|в чат|сообщением)',t):
        return dict(previous['arguments'],mode=mode)
    if 'букв' not in t or re.search(r'покупател|клиент|серийн|комплект|набор|участник|поручен|сравни|задач|без букв|кроме|почему|динамик|по час|номер чека|csv',t):
        return None
    if not re.search('смен|продав|по дням|по дат|дневн|ночн',t):return None
    if re.search(r'без продав|по продавцу [а-я]|по продавцам [а-я]+ов[уа]?\b|(?:только|для) продавца|рейтинг|топ[- ]|прогноз|поставь|через неделю',t):return None
    dates=re.findall(r'(?<!\d)(?:\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})|\d{4}-\d{2}-\d{2})(?!\d)',t)
    if not dates:
        months='января февраля марта апреля мая июня июля августа сентября октября ноября декабря'.split()
        match=re.search(r'\b(\d{1,2})\s*(?:по|[-–—])\s*(\d{1,2})\s+([а-я]+)\s+(20\d\d)\b',t)
        if match and match[3] in months:
            dates=[f'{match[n]}.{months.index(match[3])+1}.{match[4]}' for n in (1,2)]
    if len(dates)!=2:return None
    def iso(value):
        fmt='%Y-%m-%d' if '-' in value else '%d.%m.%Y' if len(value.split('.')[-1])==4 else '%d.%m.%y'
        return datetime.strptime(value,fmt).date().isoformat()
    day,night='дневн' in t,'ночн' in t
    if re.search(r'\bпродав(?:ца|цу|ец)\s+[а-я]+ов[уа]?\b|буква\s+[причал]\b',t):return None
    seller=re.search(r'(?:seller_id|id продавца)\s*[=:]?\s*(\d+)',t)
    return dict(start=iso(dates[0]),end=iso(dates[1]),mode=mode,by_seller='продав' in t or 'учетк' in t,
                shift='DAY' if day and not night else 'NIGHT' if night and not day else '',
                seller_id=seller[1] if seller else '',point=None)


async def resolve(text):
    t=text.lower().replace('ё','е')
    if re.search(r'\b(?:вс\w* (?:точк|магазин)|сет[ьи])',t):return ''
    pid=re.search(r'(?:point_id|id точки)\s*[=:]?\s*(\d+)',t)
    if pid:return pid[1]
    words=store_search.tokens(t,True)
    hits=[]
    for store in (await period_reports.stores())['stores']:
        address=store_search.tokens(store['name'],True)
        street={w for w in address if w.isalpha() and len(w)>=3}
        if street and street<=words:hits.append(store['point_id'])
    return hits[0] if len(hits)==1 else None


async def deliver(state,start,end,point,mode='text',by_seller=True,shift='',seller_id=''):
    if mode not in ('text','xlsx','both') or point is None:raise ValueError('Уточните формат и магазин.')
    doc=await letters.report(start,end,point,shift,seller_id)
    params=dict(start=start,end=end,point=point,by_seller=by_seller,shift=shift,seller_id=seller_id)
    files=[]
    stem=f'prichal-letters-{point or "network"}-{start}-{end}'
    full=letters.render(doc,by_seller)
    large=len(full)>9500
    answer=letters.render(doc,summary=True) if large or mode=='xlsx' else full
    if large and mode!='xlsx':
        files.append(dict(filename=stem+'.txt',content=full.encode('utf-8-sig')))
        answer+='\nПолная разбивка в текстовом файле.'
    if mode!='text' or large:
        content=await asyncio.to_thread(board.workbook,letters.tables(doc))
        files.append(dict(filename=stem+'.xlsx',content=content))
        answer+='\nExcel · по дням, сменам, продавцам, магазинам и буквам.'
    if any(len(x['content'])>45*1024*1024 for x in files):raise ValueError('Выберите более короткий период.')
    state.update(point_id=point or 'network',ambiguous=False,letter_answer=answer,
                 last_report=dict(kind='letter_shifts',arguments=params))
    if len(files)+len(state['attachments'])>3:raise ValueError('Не более трёх файлов за ответ.')
    state['attachments'].extend(files)
    state.setdefault('calls',[]).append('letter_shifts')
    return answer

