"""Shared executive reports for the agent, Mini App and weekly delivery."""
from collections import Counter,defaultdict
from decimal import Decimal as D
from datetime import timedelta
from io import BytesIO
from app.services import market,strategy,period_reports as periods,desk,control as c,personal_followups as p
from app.services.morning import base,rub,number
from app.db.database import pool

SECTIONS={'finance':'Финансы','shops':'Магазины','people':'Продавцы','clients':'Покупатели',
          'risk':'Сигналы','actions':'Действия и задачи'}
DAY=timedelta(days=1)


async def weekly(a,b,point,sections,tasks):
    from app.services import control_insights as ci
    pid=await periods.point_filter(point)
    names={int(x['point_id']):x['name'] for x in (await periods.stores())['stores']}
    prev=a-7*DAY
    async with pool().acquire() as conn,conn.transaction(readonly=True):
        rows=await conn.fetch(desk.detail.PAYMENTS,prev,b,pid,None,None)
        current=[r for r in rows if r['business_date']>=a]
        past=[r for r in rows if r['business_date']<a]
        clients=await conn.fetch("""SELECT business_date>=$2 recent,count(distinct customer_id) customers,
          count(distinct (customer_id,business_date)) visits FROM retail_sales WHERE NOT deleted AND NOT is_return
          AND customer_id IS NOT NULL AND business_date BETWEEN $1 AND $3 AND ($4::bigint IS NULL OR point_id=$4)
          GROUP BY 1""",prev,a,b,pid)
    text=[f"Итоги недели · {a:%d.%m} — {b:%d.%m.%Y}",names.get(pid,'Сеть без РЦ')]
    if not current:return '\n'.join(text+['Нет записей'])
    if 'finance' in sections:
        text.extend([desk.stats(current),'К прошлой неделе · выручка '+desk.delta(current,past)+' · средний чек '+desk.delta(current,past,'average')])
    if 'shops' in sections:
        rank=[]
        for k in {r['point_id'] for r in current}:
            left,right=([r for r in group if r['point_id']==k] for group in (past,current))
            if all(len({r['business_date'] for r in rows})==7 for rows in (left,right)):
                rank.append((base(right)['revenue']-base(left)['revenue'],names.get(k,str(k))))
        rank.sort(reverse=True)
        text.append(desk.lines('Изменение выручки по точкам',[f"{s} · {rub(v)}" for v,s in (rank if len(rank)<=6 else rank[:3]+rank[-3:])]))
    if 'people' in sections:
        staff=defaultdict(list)
        for r in current:
            if r['seller_id']:staff[r['seller_id']].append(r)
        top=sorted([(base(rs)['average'],rs[0]['seller_name']) for rs in staff.values() if base(rs)['checks']>=10],reverse=True)
        text.append(desk.lines('Средний чек · от 10 платежей',[f"{name} · {rub(v)}" for v,name in top[:4]]))
    if 'clients' in sections:
        text.append(desk.lines('Клиенты и дни визитов',[
            ('Сейчас' if r['recent'] else 'Ранее')+f" · {r['customers']} / {r['visits']}" for r in clients]))
    if 'risk' in sections:
        text.append(f"Возвраты · {rub(base(current)['returns'])} · {desk.delta(current,past,'returns')}")
        signals=await market.loyalty_insights.report('signals',str(b),str(a),point)
        text.append('Сигналы по картам · '+(str(signals['total']) if signals['checked'] else 'нет данных'))
    if 'actions' in sections:
        joint=await ci.joint(a,b,pid,'розлив','снеки|рыба',10)
        if joint['scenario_rub'] is not None:
            text.append('Потенциал закусок к розливу при конверсии 10% · '+rub(joint['scenario_rub']))
        text.append(desk.lines('Завершённые проверки',[
            str(t.get('store',''))+' · '+str((t.get('result') or {}).get('conclusion','нет данных'))
            for t in tasks if (not point or str(t.get('point_id'))==point) and t.get('status')=='DONE'
            and str(a)<=str(t.get('date_to',''))<=str(b)][:4]))
        focus=next((x for x in joint['stores'] if x['scenario_rub']),None)
        if focus:text.append('На неделю · '+focus['name']+' — проверить предложение закуски к розливу')
        elif past and base(current)['revenue']<base(past)['revenue']:text.append('На неделю · проверить снижение по сменам и товарам')
    return '\n\n'.join(text)


async def report(uid,view,start,end,point='',product='',change='',weekday=-1,by='hour',
                 rate=-1,target=0,average=0,key='',offset=0,full=False):
    if offset<0 or (rate!=-1 and not 0<=rate<=100) or not 0<=target<=1e12 or not 0<=average<=1e9:raise ValueError('Проверьте параметры')
    if view=='promotion':return await strategy.promotion(uid,key)
    a,b=periods.period(start,end)
    pid=await periods.point_filter(point)
    if view=='finance':data=await strategy.finance(uid,a,b,pid,rate)
    elif view=='targets':
        a=b.replace(day=1)
        data=await strategy.plan(uid,b,pid,target,average)
    elif view=='weekly':
        if (b-a).days!=6:raise ValueError('Для недельного отчёта нужны 7 дней')
        tasks=await p.edit(uid,lambda s:list(s['tasks'].values()))
        data=dict(text=await weekly(a,b,point,SECTIONS,tasks))
    else:data=await market.run(view,a,b,pid,product,change,weekday,by)
    if not full:
        for field in ('rows','risk'):
            if field not in data:continue
            entries=data[field]
            size=3 if view=='prices' else 24
            data.update(total_rows=len(entries),next_offset=offset+size if len(entries)>offset+size else None)
            data[field]=entries[offset:offset+size]
    events=[e for e in await strategy.records(uid) if e['kind']=='event' and
            (not point or not e['point'] or e['point']==point) and e['start']<=end and (not e['end'] or e['end']>=str(a))]
    return dict(view=view,point_id=point or None,date_from=str(a),date_to=str(b),data=data,
                events=events[-12:],source_complete=False)


async def tables(uid,view,start,end,point='',product='',selected=None,target=0):
    if view.startswith('report_') or view=='hours':
        from app.services import briefs
        return await briefs.build(view.removeprefix('report_'),start,end,point,source=product)
    if view=='letters':
        from app.services import letter_shifts
        return letter_shifts.tables(await letter_shifts.report(start,end,point))
    if view=='book':
        from app.services import insights
        doc=await insights.report(view,start,end,point)
        if not doc.get('tables'):raise ValueError('Нет данных для книги')
        return doc
    a,b=periods.period(start,end)
    pid=await periods.point_filter(point)
    names={r['point_id']:r['name'] for r in (await periods.stores())['stores']}
    result=[]
    def table(title,heads,rows):
        result.append(dict(title=title,headers=heads,rows=list(rows)))
    if view=='network':
        if not isinstance(selected,list) or set(selected)-names.keys():raise ValueError
        data=await c.series(a,b,by='store')
        table('Магазины',['Точка','Выручка, ₽','Чеки','Средний чек, ₽','Наполняемость','Карта, %','План, %'],
              ([name]+[data.get(k,{}).get(m) for m in ('revenue','checks','average','basket','cards','plan')]
               for k,name in names.items() if not selected or k in selected))
        if not selected:
            totals=(await c.series(a,b,by='all')).get('all',{})
            table('Сеть без РЦ',['Показатель','Значение'],([name,totals.get(k)] for k,name in c.METRICS.items()))
    elif view=='team':
        from app.services.retail_review import review
        doc=await review('team',a,b,pid,'',1000,None,None)
        table('Продавцы',['Учётка','Магазин','Чеки','Средний чек, ₽','Коллеги, ₽','Наполняемость','Карта, %','Закуски, %'],
              ([x['name'],names.get(x['point_id']),x['checks'],x['average'],x['peer_average'],x['fill'],x['card_pct'],x['snack_pct']]
               for x in doc.get('team',[])))
    elif view=='targets':
        doc=await strategy.plan(uid,b,pid,target,0)
        if 'status' in doc:raise ValueError('Недостаточно истории')
        table('План месяца',['Магазин','Цель, ₽','Факт, ₽','Отклонение, ₽','Нужно в день, ₽','Чеков до конца','Средний чек, ₽'],
              ([x[k] for k in ('store','month_target','actual','gap','daily_required','required_checks','required_average')] for x in doc['stores']))
        table('Календарь',['День','Дневная, ₽','Ночная, ₽','Теперь днём, ₽','Теперь ночью, ₽'],
              ([x.get(k) for k in ('day','DAY','NIGHT','required_DAY','required_NIGHT')] for x in doc['days']))
    elif view=='finance':
        doc=await strategy.finance(uid,a,b,pid,-1)
        for label,key in [('По точкам','stores'),('По дням','days')]:
            table(label,['Период или точка','Наличные, ₽','Банк, ₽','Наличные, %','Банк, %','Не распределено, ₽'],
                  ([x.get(k) for k in ('label','cash','bank','cash_pct','bank_pct','unknown')] for x in doc[key]))
        if doc['payments']:
            table('Структура оплат',['Способ','До возвратов, ₽','Возвраты, ₽','Итого, ₽'],
                  ([label]+[doc['payments'][v][k] for v in ('sales','returns','net')] for k,label in
                   zip(('cash','bank','certificate','salary','unknown','total'),('Наличные','Банк','Сертификаты','Зарплата','Не распределено','Итого'))))
    elif view=='retention':
        doc=await market.run(view,a,b,pid)
        table('Удержание',['За дней','Доступно','Вернулись','Доля, %'],
              ([x['days'],x['eligible'],x['returned'],x['pct']] for x in doc['retention']))
        table('Риск ухода',['ID','Последний визит','Обычный интервал','Дней без покупок','За визит, ₽'],
              ([x['id'],x['last'],x['median_days'],x['silent_days'],x['one_visit']] for x in doc['risk']))
    elif view=='risks':
        doc=await market.run(view,a,b,pid)
        def refs(x):
            samples=x.get('examples') or ([x['first'],x['last']] if 'first' in x else [x['previous'],x] if 'previous' in x else [x])
            for s in samples:
                yield [x['reason'],s['store'],s.get('number'),s.get('sale_id'),s.get('seller'),s.get('time'),s.get('amount')]
        table('Сигналы для проверки',['Сигнал','Точка','Чек','ID продажи','Учётка','Время','Сумма, ₽'],
              (r for x in doc['rows'] for r in refs(x)))
    elif view=='hours':
        doc=await market.run(view,a,b,pid,by='weekday')
        weekdays=['Пн','Вт','Ср','Чт','Пт','Сб','Вс']
        grid={(int(x['group']),x['hour']):x['purchases_per_day'] for x in doc['rows']}
        table('Нагрузка',['Час',*weekdays],[[f'{h:02d}:00',*[grid.get((d,h)) for d in range(7)]] for h in range(24)])
        doc=await market.run(view,a,b,pid)
        table('По часам',['Час','Покупки','Сумма, ₽','На активный день','На учётку в час'],
              ([x[k] for k in ('hour','purchases','sales','per_active_day','per_active_account_hour')] for x in doc['rows']))
    elif view=='draft':
        doc=await market.run(view,a,b,pid,product)
        table('Розлив',['Сорт','Литры','Сумма, ₽','Цена за л, ₽','Литры за покупку','С закуской, %'],
              ([x[k] for k in ('name','liters','amount','price_l','liters_purchase','snack_pct')] for x in doc['rows']))
        table('Тара',['Объём, л','Количество'],([x['liters'],x['count']] for x in doc['packages']))
    else:raise ValueError('Проверьте раздел')
    scope=', '.join(names[k] for k in selected) if view=='network' and selected else names.get(point,'Сеть без РЦ')
    return dict(title=f'{scope} · {a:%d.%m.%Y} — {b:%d.%m.%Y}',tables=result)


def workbook(doc):
    from openpyxl import Workbook
    from openpyxl.styles import Font,PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from datetime import datetime
    if not any(t['rows'] for t in doc['tables']):raise ValueError('Нет строк для Excel')
    wb=Workbook();wb.remove(wb.active)
    for table in doc['tables']:
        sheet=wb.create_sheet(table['title'][:31]);sheet.freeze_panes='B3'
        sheet.append([doc['title']]);sheet.append(table['headers'])
        for index,row in enumerate(table['rows'],3):
            values=[p.local(v).strftime('%d.%m.%Y %H:%M') if isinstance(v,datetime) else
                    ILLEGAL_CHARACTERS_RE.sub('',v) if isinstance(v,str) else v for v in row]
            for col,value in enumerate(values,1):
                cell=sheet.cell(index,col,value)
                if isinstance(cell.value,str):cell.data_type='s'
                elif isinstance(cell.value,(float,D)):cell.number_format='#,##0.00'
        sheet['A1'].data_type='s'
        for col,cell in enumerate(sheet[2],1):
            cell.fill=PatternFill('solid',fgColor='12594F');cell.font=Font(color='FFFFFF',bold=True)
            sheet.column_dimensions[get_column_letter(col)].width=38 if col==1 else max(19,len(cell.value)+4)
        if table['title']=='По сменам' and 'ID продавца' in table['headers']:
            sheet.column_dimensions['B'].width=32
            sheet.column_dimensions['D'].width=24
            sheet.column_dimensions['E'].width=30
            sheet.freeze_panes='G3'
        if table['title'] in ('Нагрузка','Чеки в день','Выручка за день','Средний чек'):
            from openpyxl.formatting.rule import ColorScaleRule
            sheet.conditional_formatting.add('B3:H26',ColorScaleRule(start_type='min',start_color='E5F5EF',end_type='max',end_color='F49A51'))
        if table['title'] in ('ABC XYZ','Матрица'):
            column=2 if table['headers'][1]=='Класс' else 1 if table['headers'][0]=='Класс' else 4
            for cell in list(sheet.columns)[column-1][2:]:
                code=str(cell.value)[:1]
                if code in ('A','B','C'):
                    cell.fill=PatternFill('solid',fgColor={'A':'B8EADB','B':'FBE5A8','C':'F9D6C4'}[code])
        if table['title']=='Дневной прогноз' and 3<=sheet.max_row<=33:
            from openpyxl.chart import LineChart, Reference
            chart=LineChart()
            chart.title='Прогноз и факт, ₽'
            for col in (3,8):chart.add_data(Reference(sheet,min_col=col,min_row=2,max_row=sheet.max_row),titles_from_data=True)
            chart.set_categories(Reference(sheet,min_col=2,min_row=3,max_row=sheet.max_row))
            sheet.add_chart(chart,'K3')
        sheet.auto_filter.ref='A2:'+get_column_letter(sheet.max_column)+str(sheet.max_row)
    out=BytesIO();wb.save(out)
    binary=out.getvalue()
    if doc.get('view'):
        from app.services.report_check import verify_export
        verify_export(binary,doc)
    return binary

