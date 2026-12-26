"""Excel ledger of serialized letter sales by customer and local time."""
import asyncio
import os
from collections import Counter
from datetime import date, datetime
from io import BytesIO
from zoneinfo import ZoneInfo

from app.config import get_settings
from app.db.database import pool
from app.services.period_reports import point_filter
from app.services.serial_sales import movements
from scripts.diagnose_serials import PRODUCTS


SQL = """SELECT s.point_id,s.sale_id,s.sale_number,s.business_date,s.sale_datetime,
 s.raw_json,s.seller_id,s.seller_name,s.customer_id,s.customer_name,s.is_return,t.name store
 FROM retail_sales s LEFT JOIN retail_stores t USING(point_id)
 WHERE NOT s.deleted AND s.point_id<>23109 AND s.business_date BETWEEN $1 AND $2
 AND ($3::bigint IS NULL OR s.point_id=$3)
 AND s.raw_json::text ~ '[Бб][Уу][Кк][Вв][Аа]'
 ORDER BY s.sale_datetime NULLS LAST,s.business_date,s.point_id,s.sale_id"""


def dates(start,end):
    first,last=date.fromisoformat(start),date.fromisoformat(end)
    if last<first:raise ValueError('Дата окончания раньше начала. Уточните год окончания.')
    if last>datetime.now(ZoneInfo(get_settings().business_tz)).date():
        raise ValueError('Период ещё не завершён. Укажите дату не позднее сегодняшней.')
    return first,last


def identity(line):
    return ('id',line['customer_id']) if line['customer_id'] else ('sale',line['point_id'],line['sale_id'])


def analyze(lines):
    groups={};sold=Counter();returned=set();exceptions=0
    for line in lines:
        letter=line['product']
        key=identity(line)
        g=groups.setdefault(key,dict(name=None,cid=line['customer_id'],sales=0,returns=0,
            numbers={p:[] for p in PRODUCTS},issues=0,unknown=False,remaining=0,types=set(),counts=Counter()))
        if line['customer']:g['name']=line['customer']
        qty=line['quantity']
        if qty is None or qty<0 or qty!=int(qty):g['unknown']=True
        else:g['returns' if line['is_return'] else 'sales']+=int(qty)
        for sn in line['returned_serials_observed'] or []:returned.add((letter,sn))
        for sn in line['serials'] or []:
            if line['is_return']:returned.add((letter,sn))
            else:
                sold[letter,sn]+=1
                g['numbers'][letter].append(sn)
    for line in lines:
        g=groups[identity(line)]
        notes=[]
        if line['status']!='OK':
            notes.append({'CONFLICT':'Поля номера расходятся','DUPLICATE':'Повтор в строке',
                'COUNT_MISMATCH':'Количество расходится','MISSING':'Нет номера',
                'UNVERIFIED':'Поле не настроено'}.get(line['status'],'Проверить'))
        if not line['customer_id']:notes.append('Без ID покупателя')
        line['active']=[]
        for sn in set(line['serials'] or []):
            k=(line['product'],sn)
            if not str(sn).isascii() or not str(sn).isdigit():
                notes.append('Проверьте формат номера')
                continue
            if sold[k]>1:notes.append('Повтор продажи')
            if line['is_return']:continue
            if k in returned:notes.append('Есть отметка возврата')
            elif sold[k]==1 and line['status']=='OK':
                line['active'].append(sn)
                g['remaining']+=1
                g['types'].add(line['product'])
                g['counts'][line['product']]+=1
        line['notes']=', '.join(dict.fromkeys(notes))
        if notes:
            g['issues']+=1
            exceptions+=1
    return groups,exceptions


def collections(groups):
    rows=[]
    for g in groups.values():
        if not g['cid']:
            continue
        counts={p[-1]:g['counts'][p] for p in PRODUCTS}
        sets=min(counts.values())
        missing=[letter for letter,n in counts.items() if n==sets]
        rows.append(dict(customer_id=g['cid'],name=g['name'],counts=counts,
                         complete_sets=sets,missing_for_next=missing,
                         letters=g['remaining'],marked_lines=g['issues']))
    return sorted(rows,key=lambda r:(-r['complete_sets'],len(r['missing_for_next']),
                                     r['name'] or '',r['customer_id']))


def totals(rows):
    return dict(complete_sets=sum(r['complete_sets'] for r in rows),
                collectors=sum(r['complete_sets']>0 for r in rows),
                one_short_first=sum(not r['complete_sets'] and len(r['missing_for_next'])==1 for r in rows))


def workbook(lines,first,last,scope):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill,Alignment
    from openpyxl.utils import get_column_letter
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    groups,exceptions=analyze(lines)
    book=Workbook()
    summary=book.active
    summary.title='Покупатели'
    detail=book.create_sheet('Движение')
    sets=book.create_sheet('Комплекты')
    rows=collections(groups)
    stats=totals(rows)
    indexes={summary:3,detail:3,sets:3}
    def add(sheet,values):
        indexes[sheet]+=1
        for col,value in enumerate(values,1):
            cell=sheet.cell(indexes[sheet],col,value)
            if isinstance(cell.value,str):
                cell.data_type='s'
                cell.number_format='@'
            cell.alignment=Alignment(vertical='top',wrap_text=True)
            if cell.row%2==0:cell.fill=PatternFill('solid',fgColor='EDF5F7')
    def clean(value):
        if not isinstance(value,str):return value
        text=ILLEGAL_CHARACTERS_RE.sub('',value)
        if len(text)>32000:raise ValueError('Слишком много номеров в ячейке. Разделите период.')
        return text
    def start(sheet,title,labels,widths):
        sheet.sheet_view.showGridLines=False
        for i,width in enumerate(widths,1):sheet.column_dimensions[get_column_letter(i)].width=width
        for n,caption in enumerate([f'{title} · {first:%d.%m.%Y} — {last:%d.%m.%Y} · {scope}', 
            'Бизнес-даты · Екатеринбург. Без возврата — уникальные номера продаж без найденного возврата в выборке. Повторы и спорные строки исключены из этого показателя.'],1):
            sheet.merge_cells(start_row=n,start_column=1,end_row=n,end_column=len(labels))
            cell=sheet.cell(n,1,caption)
            cell.font=Font(bold=n==1,size=15 if n==1 else 11,color='16445C')
            cell.alignment=Alignment(wrap_text=True,vertical='center')
            sheet.row_dimensions[n].height=30
        sheet.append(labels)
        for cell in sheet[3]:
            cell.fill=PatternFill('solid',fgColor='15546A')
            cell.font=Font(bold=True,color='FFFFFF')
            cell.alignment=Alignment(wrap_text=True,vertical='center')
        sheet.row_dimensions[3].height=36
        sheet.freeze_panes='C4'
    start(sets,f"ПРИЧАЛ · собрали {stats['collectors']} чел. · комплектов {stats['complete_sets']}",
        ['Покупатель','ID клиента','Полных комплектов','Не хватает до следующего','Осталось собрать, шт.',
         'Всего букв',*[p[-1] for p in PRODUCTS],'Строк с пометками'],
        [32,17,16,26,16,13]+[8]*6+[15])
    sets['A2']='Один комплект — по одной П, Р, И, Ч, А, Л. Учтены уникальные номера за период без найденного возврата. Без ID покупателя и спорные номера исключены.'
    for row in rows:
        add(sets,[clean(row['name'] or 'Не указан'),row['customer_id'],row['complete_sets'],
                  ', '.join(row['missing_for_next']),len(row['missing_for_next']),row['letters'],
                  *row['counts'].values(),row['marked_lines']])
        sets.row_dimensions[indexes[sets]].height=32
        sets.cell(indexes[sets],3).font=Font(bold=True,color='137550' if row['complete_sets'] else '526474')
    start(summary,'Проданные буквы по покупателям',
        ['Покупатель','ID клиента','Продано, шт.','Возвратные строки, шт.','Без возврата, шт.','Разных букв без возврата']+
        [p+' · проданные номера' for p in PRODUCTS]+['Строк с пометками'],[32,17,14,18,17,18]+[24]*6+[16])
    start(detail,'Движение букв',
        ['Покупатель','ID клиента','Дата и время','Бизнес-дата','Магазин','№ продажи','Операция','Буква','Шт.',
         'Серийные номера','Отметки возврата','Без возврата','Продавец Saby','Пометки','ID точки','ID продажи'],
        [32,16,22,16,27,15,14,13,9,26,24,24,25,32,14,16])
    for key,g in sorted(groups.items(),key=lambda pair:(-pair[1]['sales'],pair[1]['name'] or '',pair[0])):
        name=g['name'] or 'Не указан'
        if not g['cid']:name+=f' · точка {key[1]}, продажа {key[2]}'
        add(summary,[clean(name),g['cid'],'н/д' if g['unknown'] else g['sales'],'н/д' if g['unknown'] else g['returns'],
            g['remaining'],len(g['types']),*[clean(', '.join(g['numbers'][p])) for p in PRODUCTS],g['issues']])
        summary.row_dimensions[indexes[summary]].height=min(400,30+15*max(len(v) for v in g['numbers'].values()))
    for x in lines:
        add(detail,[clean(v) for v in [x['customer'] or 'Не указан',x['customer_id'],x['time'],x['business_date'],
            x['store'],x['sale_number'],'Возврат' if x['is_return'] else 'Продажа',x['product'],x['quantity'],
            ', '.join(x['serials'] or []),', '.join(x['returned_serials_observed'] or []),', '.join(sorted(x['active'])),
            x['seller'],x['notes'],x['point_id'],x['sale_id']]])
        detail.row_dimensions[indexes[detail]].height=42
        detail.cell(indexes[detail],3).number_format='dd.mm.yyyy hh:mm:ss'
    for sheet in book:
        sheet.auto_filter.ref=f'A3:{get_column_letter(sheet.max_column)}{sheet.max_row}'
    out=BytesIO()
    book.save(out)
    return out.getvalue(),dict(**stats,customers=sum(bool(g['cid']) for g in groups.values()),
        unidentified_sales=sum(not g['cid'] for g in groups.values()),lines=len(lines),marked_lines=exceptions,
        sold=sum(g['sales'] for g in groups.values()) if not any(g['unknown'] for g in groups.values()) else None,
        without_observed_return=sum(g['remaining'] for g in groups.values()))


async def create(start,end,point_id,state):
    actor=state.get('actor') or {}
    if not actor.get('private') or actor.get('user_id') not in get_settings().allowed_user_ids:
        raise ValueError('Отчёт доступен в личном чате.')
    first,last=dates(start,end)
    point=await point_filter(point_id)
    filename=f'letters-{point or "network"}-{first}-{last}.xlsx'
    files=state.setdefault('attachments',[])
    if any(f['filename']==filename for f in files):return dict(status='FILE_READY',filename=filename)
    if len(files)>=3:raise ValueError('Не более трёх файлов за ответ.')
    lines=await read_lines(first,last,point)
    if not lines:return dict(status='NO_LOCAL_RECORDS',point_id=point_id or None)
    content,stats=await asyncio.to_thread(workbook,lines,first,last,'Точка '+str(point) if point else 'Сеть без РЦ')
    if len(content)>45*1024*1024:raise ValueError('Разделите период для отправки файла.')
    files.append(dict(filename=filename,content=content))
    return dict(status='FILE_READY',filename=filename,point_id=point_id or None,**stats)



async def read_lines(first,last,point):
    tz=ZoneInfo(get_settings().business_tz)
    path=os.getenv('SERIAL_ITEM_PATH','SerialNumbers').strip()
    lines=[]
    async with pool().acquire() as conn:
        async with conn.transaction(readonly=True):
            async for row in conn.cursor(SQL,first,last,point,prefetch=50):
                for line in movements(row,path):
                    line['time']=row['sale_datetime'].astimezone(tz).replace(tzinfo=None) if row['sale_datetime'] else None
                    lines.append(line)
    return lines


async def collection_report(start,end,point_id,buyer,selection,offset,state):
    from app.services.buyer_report import identify
    actor=state.get('actor') or {}
    if not actor.get('private') or actor.get('user_id') not in get_settings().allowed_user_ids:
        raise ValueError('Отчёт доступен в личном чате.')
    filters={'all':lambda r:True,'complete':lambda r:r['complete_sets']>0,
             'incomplete':lambda r:r['complete_sets']==0,
             'one_short':lambda r:r['complete_sets']==0 and len(r['missing_for_next'])==1}
    if selection not in filters or offset<0:
        raise ValueError('Проверьте фильтр и страницу.')
    today=datetime.now(ZoneInfo(get_settings().business_tz)).date()
    first,last=dates(start or date.min.isoformat(),end or today.isoformat())
    point=await point_filter(point_id)
    scope=dict(point_id=str(point) if point else None,date_from=start or None,date_to=str(last))
    if buyer:
        async with pool().acquire() as conn:
            cid=await identify(conn,buyer)
        if isinstance(cid,dict):
            return dict(**scope,**cid)
    # Resolve returns and duplicate sales across customers before filtering by ID.
    lines=await read_lines(first,last,point)
    groups,_=analyze(lines)
    rows=collections(groups)
    if buyer:
        rows=[r for r in rows if r['customer_id']==str(cid)]
    selected=[r for r in rows if filters[selection](r)]
    return dict(**scope,**totals(rows),status='OK' if rows else 'NO_LOCAL_RECORDS',
                customers=len(rows),selection=selection,matched=len(selected),
                rows=selected[offset:offset+25],next_offset=offset+25 if offset+25<len(selected) else None)
