from datetime import date
from decimal import Decimal as D
from io import BytesIO
from unittest.mock import AsyncMock,MagicMock
from openpyxl import load_workbook
import pytest
from app.services import briefs as b,board,insights as i
from app.agent import brief_route as r

a=date(2026,11,1)
t=date(2026,11,30)
closed=date(2026,12,25)
DAY=i.DAY

@pytest.mark.parametrize('text,view',[
 ('Составь рейтинг продавцов сети по количеству проданных букв с 1 по 24 декабря 2026','letters_rank'),
 ('Сравни участников акции сети до первой буквы за 1–24 декабря 2026','action'),
 ('Сколько покупателей собрали слово ПРИЧАЛ с 1 по 24 декабря 2026','sets'),
 ('Сеть ноябрь 2026 списывали бонусы и только накапливали до 7 декабря','bonus'),
 ('Когортный анализ сети за сентябрь 2026','cohort'),
 ('Потерянные VIP-клиенты сети с 01.09.26 по 31.10.26, нет визитов 01.11.26–24.12.26','vip'),
 ('Миграция покупателей Батумской 5 за ноябрь относительно октября 2026','migration'),
 ('Какие сорта перешли между октябрем и ноябрем 2026'.replace('октябрем и ноябрем','октябрь и ноябрь'),'switches'),
 ('ABC XYZ по Батумской с сентября по ноябрь 2026','abc'),
 ('Сравни товары постоянных и новых покупателей сети за ноябрь 2026','habits'),
 ('Что чаще покупают вместе со сливочным элем на Батумской 5 за ноябрь 2026 без тары','pairs'),
 ('Рейтинг продавцов по допродажам от 100 чеков и 5 смен за ноябрь 2026','team'),
 ('Пятницы ноября 2026 по часам','hours'),
 ('Способы оплаты за сентябрь–ноябрь 2026','finance'),
 ('Сделай прогноз декабря 2026 по сентябрю–ноябрю и сравни с фактом за 1–24 декабря'.replace('сентябрю–ноябрю','сентябрь–ноябрь'),'forecast'),
 ('Ты коммерческий директор сети, найди проблемы ноября относительно октября 2026','review')])
def test_control_queries(text,view):
    text=text.lower()
    assert r.kind(text)==view
    p=r.intervals(text,view,closed)
    assert p and p['start']<=p['end']
    if view=='forecast':assert p['observe_to']=='2026-12-24'
    if view=='pairs':assert r.options(text,view)['source']=='сливочный эль'
    if view=='vip':assert p['end']=='2026-12-24' and p['previous_from']=='2026-09-01'

def sale(day,cid=1,point=1,name='Эль',cost=100):
    x=i.Sale(point,day,a+day*DAY,cid,D(cost),1,'Иван','NIGHT','with_card',D(5),None)
    x.items=[(name,name,'РОЗЛИВ','л',D(1),D(cost))]
    return x

def test_cohort_followup_excludes_late_customers_but_counts_repeat_across_stores():
    rows=[sale(29),sale(30,1,2),sale(30,2,2)]
    summary,windows=b.cohort(rows,{1:t},a,t,t+7*DAY,{1:'А',2:'Б'})
    assert [row[:4] for row in summary['rows']]==[['Все',1,0,0],['А',1,0,0]]
    assert windows['rows'][0][:5]==['Все',7,1,1,100]

@pytest.mark.asyncio
async def test_diagnosis_continues_after_failed_report(monkeypatch,capsys):
    from argparse import Namespace
    from scripts import diagnose_070 as diag
    monkeypatch.setattr(diag,'init_db',AsyncMock())
    monkeypatch.setattr(diag,'close_db',AsyncMock())
    check=AsyncMock(side_effect=[KeyError('private'),None,None])
    monkeypatch.setattr(diag,'check_view',check)
    args=Namespace(views=['cohort','habits','rfm'])
    assert await diag.run(args)==1
    assert [call.args[1] for call in check.await_args_list]==args.views
    log=capsys.readouterr().out
    assert 'KeyError' in log and 'private' not in log

@pytest.mark.parametrize('new_category',[False,True])
def test_review_changed_sellers_and_categories(new_category):
    old,new=sale(-1,cost=310),sale(0,cost=600)
    new.seller='Пётр'
    if new_category:
        new.items=[('C','Сыр','Снеки','шт',D(1),D(600))]
    pay=[dict(point_id=1,shift_type='NIGHT',business_date=x.day,revenue=x.amount,
              checks=1,returns=D(0)) for x in (old,new)]
    tabs=b.investigations(pay,[old,new],a,t,date(2026,10,1),a-DAY,{1:'А'})
    assert not any(tab['title']=='Сценарии без сложения' for tab in tabs)
    assert [r[-1] for r in tabs[-1]['rows']]==[D(-10),D(20)]
    assert [r[-1] for r in tabs[-2]['rows']]==([D(-10),D(20)] if new_category else [D(10)])
    wb=load_workbook(BytesIO(board.workbook(dict(title='Обзор',tables=tabs))),read_only=True)
    assert wb['Продавцы'].max_row==4
    wb.close()

def test_real_windows():
    v=[sale(j) for j in range(20)]
    v[8]=sale(8,name='Буква А')
    v[9].items.append(('L','Буква П','Акция','шт',1,D(9)))
    v.append(sale(0,2))
    clean=b.promo(v,{1:a+7*DAY},a,t,t)
    assert clean[0]['rows'][5][3:5]==[6,100]
    assert clean[1]['rows'][0][:2]==[2,1]
    v[0].spent=D(12)
    tabs=b.bonus(v,a,t,t)
    assert tabs[1]['rows'][2][1:4]==[1,1,100]
    assert tabs[1]['rows'][-1][1]==0
    v=[sale(0),sale(0),sale(1,2),sale(2,2,2)]
    z=b.cohort(v,{1:a,2:a+DAY},a,t,t,{1:'А',2:'Б'})
    assert z[0]['rows'][0][1:4]==[2,0,1]
    assert z[1]['rows'][0][3]==1

def test_groups():
    old=[sale(j) for j in range(5)]+[sale(2,2),sale(2,3)]
    new=[sale(9,2,2),sale(9,3)]
    z=b.movement(old,new,1,{1:'А',2:'Б'},0,t,2,False)
    assert [row[1] for row in z[0]['rows']]==[1,1,1,3]
    assert len(b.movement(old,new,None,{1:'А',2:'Б'},5,t,2,True)[1]['rows'])==1
    assert b.segments(old,a,t,{1:a-DAY,2:a,3:a},4)[0]['rows'][0][1]==1
    z=b.switches(old,[sale(9,1,1,'Новое'),sale(9,2,1,'Эль')])
    assert z[0]['rows'][0][2:]==[1,5,1,-4]
    old[0].items.extend([('x','Чипсы','Снеки','шт',1,D(10)),('y','пакет Майка','','шт',1,D(7))])
    assert len(b.paired(old,'эль',True)[1]['rows'])==1

@pytest.mark.asyncio
async def test_route(monkeypatch):
    monkeypatch.setattr(r.period_reports,'stores',AsyncMock(return_value={'stores':[dict(point_id=5635,name='Батумская 5')]}))
    monkeypatch.setattr(r.clock,'closed',lambda x:closed)
    monkeypatch.setattr(r.clock,'now',lambda:None)
    fake=AsyncMock(return_value={'title':'Файл','tables':[b.table('Группы','А|Б',[[1,2]])]})
    monkeypatch.setattr(b,'build',fake)
    state=dict(calls=[])
    await r.route('Миграция покупателей Батумской 5 за ноябрь относительно октября 2026 по сети',state)
    assert fake.await_args.kwargs['point']=='5635'
    await r.route('А теперь в Excel',state)
    assert len(state['attachments'])==1 and 'migration-5635' in state['attachments'][0]['filename']

@pytest.mark.asyncio
@pytest.mark.parametrize('view',list(b.TITLES))
async def test_tabs(view,monkeypatch):
    pool=MagicMock()
    db=pool.acquire.return_value.__aenter__.return_value=MagicMock()
    monkeypatch.setattr(b,'pool',lambda:pool)
    monkeypatch.setattr(i.periods,'point_filter',AsyncMock(return_value=1 if view=='migration' else None))
    monkeypatch.setattr(i.periods,'period',lambda a,b:(date.fromisoformat(a),date.fromisoformat(b)))
    monkeypatch.setattr(i.clock,'closed',lambda x:closed)
    monkeypatch.setattr(i.clock,'now',lambda:None)
    def pay(j):
        return dict(point_id=1,business_date=a+j*DAY,seller_id=1,shift_type='NIGHT',revenue=D(100),checks=3,returns=D(1))
    async def fetch(sql,*args):
        if 'AS card_ref' in sql:
            return [dict(point_id=1,sale_id=5,is_return=True,total_price=D(2000),business_date=a,seller_name='Иван')]
        if 'FROM retail_stores' in sql and view in ('reach','peers'):
            return [dict(point_id=1,name='А'),dict(point_id=2,name='Б')]
        if 'FROM retail_stores' in sql:return [dict(point_id=1,name='А')]
        if 'min(business_date)' in sql:return [dict(customer_id=1,d=a-DAY),dict(customer_id=2,d=a)]
        if 'employee_work_shifts' in sql:return [dict(point_id=1,seller_id=1,seller='Иван',n=9,amount=D(500),shift_type='NIGHT')]
        if 'AS shift,' in sql:return [dict(day=a,point_id=1,seller_id=1,seller='Иван',shift='NIGHT',invalid=False,sold=1,returned=0,unit_name='шт',name='Буква П')]
        return [pay(j) for j in range(-30,36) if args[0]<=a+j*DAY<=args[1]]
    db.fetch=fetch
    async def cursor(*args,**kwargs):
        yield dict(point_id=1,store='А',sale_id=1,cash_sum=10,bank_sum=20,salary_sum=1,certificate_sum=0,amount=31,source='saby_payment',is_return=False)
    db.cursor=cursor
    monkeypatch.setattr(b.market,'hourly',AsyncMock(return_value={'rows':[dict(hour=1,group='4',payment_revenue=10,checks=2,calendar_days=4,purchases_per_day=.25,payment_average=5,payment_revenue_day=2.5)]}))
    async def read(db,start,end,*args):
        if view in ('reach','peers'):return [sale(0),sale(2,2,2)],True
        return [sale(j) for j in range(-31,40) if start<=a+j*DAY<=end]+[sale(0,2)],True
    monkeypatch.setattr(i,'read',read)
    monkeypatch.setattr(b.ledger,'read_lines',AsyncMock(return_value=[dict(customer_id='1',customer='Тест',product='Буква П',quantity=1,returned_serials_observed=[],serials=['1234'],is_return=False,status='OK',point_id=1,sale_id=1,business_date=str(a),time=None)]))
    doc=await b.build(view,str(a),str(t),source='Эль',checks=1)
    assert r.render(doc,view)
    wb=load_workbook(BytesIO(board.workbook(doc)))
    assert len(wb.sheetnames)==len(doc['tables'])

def test_hour_vs_sale_and_max_shortfall():
    doc=dict(title='Точка',tables=[b.table('Часы платежей','Час|Рубли|Чеки|Средний|Всего|Дней',[[6,4131.38,7.25,569.85,29,4],[23,15158.12,26.5,572,106,4]])])
    assert '26,50' in r.render(doc,'hours')
    tab=b.table('Модель по дням недели','А|Б|В|Г|Д',[['Шоссе',0,0,0,-253449],['Вольская',0,0,0,-265980]])
    assert 'отставание · Вольская' in r.render(dict(title='Точки',tables=[tab]),'forecast')

def test_wrong_serial():
    lines=[dict(customer_id='1',customer='Тест',product='Буква '+x,quantity=1,returned_serials_observed=[],serials=[sn],is_return=False,status='OK',point_id=1,sale_id=j) for j,(x,sn) in enumerate(zip('ПРИЧАЛ',['11','12','13','ссылка','15','16']))]
    result=b.sets(lines)
    assert result[0]['rows'][0][:3]==[0,0,1]
    assert result[2]['rows']==[['Ч',1]]

def test_bonus_cutoff():
    x=sale(29);x.spent=1
    result=b.bonus([x,sale(36)],a,t,a+35*DAY)
    assert result[1]['rows'][2][1]==0
    result=b.bonus([x,sale(36)],a,t,a+36*DAY)
    assert result[1]['rows'][2][1:3]==[1,1]

def test_first_day_vs_single_purchase():
    report=i.cohorts([sale(0),sale(0)],a,t,t,{1:a})
    assert report['no_repeat']==0 and report['single_visit_day']==1
