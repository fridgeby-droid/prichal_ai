"""Arithmetic checks for local reports and verification of generated workbooks."""
from decimal import Decimal as D
from io import BytesIO
from app.services.control import ratio


def verify(doc):
    tabs={t['title']:t['rows'] for t in doc['tables']}
    view=doc['view']
    def check(ok):
        if not ok:raise ArithmeticError('Сверка отчёта · '+view)
    def same(x,y):
        if x is None or y is None:return x is y
        return abs(D(str(x))-D(str(y)))<D('0.0051')
    check(len(tabs)==len(doc['tables']) and bool(tabs))
    for t in doc['tables']:
        check(all(len(row)==len(t['headers']) for row in t['rows']))
    if view=='review':
        for r in tabs['Сравнение']+tabs['Магазины и смены']:
            check(same(r[2]-r[1],r[3]) and same(sum(r[7:10]),r[3]))
    elif view=='forecast':
        base=[r for r in tabs['Модель по дням недели'] if r[4] is not None]
        for r in base:
            check(same(r[3]-r[2],r[4]) and same(r[5],ratio(r[4],r[2],100)))
        if base:
            total=tabs['Сопоставимые точки'][0]
            check(total[0]==len(base) and all(same(sum(r[j] for r in base),total[j]) for j in range(1,5)))
            check(same(total[5],ratio(total[4],total[2],100)))
    elif view=='sets':
        stats=tabs['Итоги'][0]
        dist=tabs['Распределение']
        check(sum(r[1] for r in dist)==len(tabs['Покупатели']))
        check(sum(n for k,n in dist if k>0)==stats[0] and sum(k*n for k,n in dist)==stats[1])
        check(sum(r[1] for r in tabs['Не хватает одной'])==stats[2])
    elif view=='letters_rank':
        total=tabs['Итоги'][-1]
        for j in (1,2,3):
            check(sum(r[j] for r in tabs['Итоги'][:-1])==total[j]==sum(r[j+1] for r in tabs['Рейтинг сети']))
            check(sum(r[j-4] for r in tabs['Магазины'])==total[j])
    elif view=='finance':
        for title in ['Продажи','Возвраты']:
            rows=tabs[title]
            check(all(same(sum(r[2:7]),r[1]) for r in rows))
            check(same(sum(r[1] for r in rows[1:]),rows[0][1]))
        if any(not same(d,0) for d in tabs['Сверка'][0][3::2]):
            doc['warning']='Расхождение платежей или возвратов. См. лист «Сверка».'
    elif view=='migration':
        rows=tabs['Миграция']
        check(len(tabs['Клиенты'])==rows[-1][1] and all(sum(r[j] for r in rows[:-1])==rows[-1][j] for j in (1,2,3)))
    elif view=='vip':
        check(tabs['Без покупок'][0][1]==len(tabs['Клиенты']) and all(r[16]==0 for r in tabs['Клиенты']))
    elif view=='abc':
        check(sum(r[1] for r in tabs['Матрица'])==len(tabs['ABC XYZ']))
        check(same(sum(r[2] for r in tabs['Матрица']),sum(r[2] for r in tabs['ABC XYZ'])))
    elif view in ('bonus','cohort'):
        windows=tabs['Визит после списания' if view=='bonus' else 'Повторные визиты']
        for r in windows:
            n,returned,share=r[1:4] if view=='bonus' else r[2:5]
            check(0<=returned<=n and same(share,ratio(returned,n,100)))
        if view=='cohort' and tabs['Первая покупка']:
            people=tabs['Первая покупка']
            check(people[0][1]==sum(r[1] for r in people[1:]))
    elif view=='rfm':
        check(sum(r[1] for r in tabs['Сегменты за период'])==len(tabs['Клиенты']))
    elif view=='pairs':
        n=tabs['Основа'][0][1]
        check(all(0<=r[1]<=n and same(r[2],ratio(r[1],n,100)) for r in tabs['Вместе']))
    elif view=='action':
        for r in tabs['Сравнение']:
            check(r[2]<=r[1] and same(r[4],ratio(r[8],r[3])) and same(r[7],ratio(r[8],r[1])))
    elif view=='hours':
        check(all(len(rows)==24 for rows in tabs.values()))
    elif view=='varieties':
        volume,n=tabs['Итого розлив'][0][:2]
        check(sum(r[1] for r in tabs['Объём покупки'])==n and same(sum(r[1] for r in tabs['Скорость продаж']),volume))
    elif view=='upsell':
        for r in tabs['Сценарий по магазинам']:
            check(0<=r[5]<=r[6] and same(r[3],ratio(r[2],r[1],100)))
            target=D(str(r[4]))*r[1]
            check((r[2]+r[5])*100>=target and (not r[5] or (r[2]+r[5]-1)*100<target))
    elif view=='signals':
        check(sum(r[1] for r in tabs['Причины проверки'])==len(tabs['Проверить операции']))
    elif view=='cadence':
        check(tabs['Ритм клиентов'][0][3]==len(tabs['Задержка']))
    elif view=='switches':
        check(all(same(r[4]-r[3],r[5]) for r in tabs['Пары могут пересекаться']))
    elif view=='team':
        check(all(same(r[2]-r[1],r[3]) for r in tabs['Сверка смен']))
    elif view=='habits':
        by={r[0]:r[1:3] for r in tabs['Группы']}
        for row in tabs['Товары']+tabs['Категории']:
            for j,label in enumerate(('Постоянные','Новые')):
                n,m=by[label]
                check(same(row[3+j],ratio(row[1+j],n,100)) and same(row[8+j],ratio(row[6+j],m,100)))
    elif view=='reach':
        check(tabs['Охват'][0][1]==len(tabs['Проверить ассортимент']))
    elif view=='coaching':
        check(sum(r[3] for r in tabs['Учётки и коллеги'])==sum(r[4] for r in tabs['Динамика по неделям']))
    elif view=='peers':
        check(all(0<=r[2]<=100 for r in tabs['Близкие по показателям']))
    elif view=='pricing':
        check(all(same(r[6],r[5]/r[4]) for r in tabs['Фактическая цена']))


def verify_export(binary,doc):
    from openpyxl import load_workbook
    wb=load_workbook(BytesIO(binary),read_only=True)
    try:
        if wb.sheetnames!=[t['title'][:31] for t in doc['tables']]:
            raise ArithmeticError('Неверные вкладки Excel')
        for sheet,t in zip(wb.worksheets,doc['tables']):
            title,header=sheet.iter_rows(max_row=2,values_only=True)
            if (title[0]!=doc['title'] or list(header)!=list(t['headers'])
                    or sheet.max_row!=len(t['rows'])+2):
                raise ArithmeticError('Ошибка проверки содержимого Excel')
    finally:
        wb.close()
