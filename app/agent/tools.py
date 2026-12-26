import json
from app.agent.report_scope import resolve_point,remember_store,validate_scope,request_scope
from app.agent.exports import remember as remember_report

from agents.decorators import tool as register_tool
from functools import wraps
from inspect import signature


def tool(fn):
    """Apply the business calendar before analytics, scope storage and exports."""
    spec=signature(fn)
    pairs=[(a,b) for a,b in (('date_from','date_to'),('start','end'),
           ('previous_start','previous_end'),('previous_from','previous_to'))
           if a in spec.parameters and b in spec.parameters]


    @wraps(fn)
    async def dated(*args,**kwargs):
        from app.services import personal_followups as p
        from app.services.control_insights import joint_month_end
        bound=spec.bind(*args,**kwargs)
        from app.agent import guard
        state=request_scope.get()
        if state is not None:
            if fn.__name__=='create_followup_task' and (not state.get('allow_task') or state.get('automatic') and state.get('created_task')):
                return _dump(dict(status='NOT_CREATED',reason='Нужна явная просьба поставить задачу в текущем сообщении'))
            if pairs:guard.bind(state,bound,fn.__name__)
        stamp=p.now() if pairs else None
        for a,b in pairs:
            if bound.arguments.get(a) and bound.arguments.get(b):
                bound.arguments[b]=joint_month_end(bound.arguments[a],bound.arguments[b],stamp)
        try:
            output=await fn(*bound.args,**bound.kwargs)
            if state is not None:
                state.setdefault('calls',[]).append(fn.__name__)
                if fn.__name__ in ('create_followup_task','manage_followup_tasks') and isinstance(output,str):
                    task=json.loads(output)
                    if isinstance(task,dict) and task.get('id') and (fn.__name__=='create_followup_task' or bound.arguments.get('action')=='repeat'):
                        state['created_task']=task['id']
                if pairs:guard.record(state,bound,fn.__name__,output)
                if pairs and isinstance(output,str):
                    state['tool_text_bytes']=state.get('tool_text_bytes',0)+len(output.encode('utf-8'))
                    if state['tool_text_bytes']>110000 and len(output)>1500:
                        return json.dumps(dict(status='CONTEXT_BUDGET',action='Заверши расчёт по уже полученным итогам. Не запрашивай ещё страницы. Не считай неполную выборку полной.'),ensure_ascii=False)
            return output
        except Exception as exc:
            if state is not None:state.setdefault('calls',[]).append(fn.__name__+':'+type(exc).__name__)
            raise
    return register_tool(dated)

from app.db.database import health as db_health
from app.services.analytics import analytics_service
from app.services.core import core_client
from app.services.payroll import payroll_service
from app.services.saby import saby_client
from app.services import period_reports
from app.services import catalog_categories
from app.services import management_reports


def _dump(data: dict | list) -> str:
    if isinstance(data,dict) and data.get('kind') in {
        'summary','comparison','daynight','products','categories','drivers','comparable',
        'investigation','store_card','morning','attention','basket_diagnosis'}:
        remember_report('unsupported',{'kind':data['kind'],'point_id':data.get('point_id') or '',
            'start':str(data.get('date_from') or ''),'end':str(data.get('date_to') or '')})
    encoded=json.dumps(data, ensure_ascii=False, default=str)
    if len(encoded)>32000 and isinstance(data,list):
        return json.dumps(dict(error='REPORT_TOO_LARGE',count=len(data),action='Уточните фильтр'),ensure_ascii=False)
    if len(encoded)>32000 and isinstance(data,dict):
        def reduce_rows(v):
            if isinstance(v,list):return [reduce_rows(x) for x in v[:12]]
            if isinstance(v,dict):return {k:reduce_rows(x) for k,x in v.items()}
            return v
        compact=reduce_rows(data)
        compact['preview_only']='Неполная выборка. Не суммируй строки, не делай выводов по отсутствующим записям. Уточни период.'
        encoded=json.dumps(compact,ensure_ascii=False,default=str)
        if len(encoded)>32000:return json.dumps(dict(error='REPORT_TOO_LARGE',action='Сузьте выборку'),ensure_ascii=False)
    return encoded


@tool
async def director_report(view:str,date_from:str,date_to:str,point_id:str='network',
                          seller_id:str='',offset:int=0)->str:
    """Личный чат. stores — паспорт, план и прогноз, sellers — рейтинг или карточка по ID,
    clients — рейтинг, ушедшие, миграция, частота и бонусы, drivers — вклад цены и объёма.
    home — сводка, quality — статус данных, campaign — акция. База той же длины перед периодом.
    offset для следующих клиентов +10 или продавцов +20. Даты YYYY-MM-DD."""
    from app.services.personal_followups import require_actor
    from app.services.desk import report
    from app.services.telegram_access import access
    uid=require_actor((request_scope.get() or {}).get('actor'))
    if (await access(uid))['role'] not in ('owner','full'):raise PermissionError
    point=resolve_point(point_id)
    return _dump(validate_scope(await report(view,date_from,date_to,point,seller_id,offset),point))


@tool
async def loyalty_insights(view: str,date_to: str,date_from: str='',point_id: str='network',
                           segment: str='',offset: int=0) -> str:
    """Личный чат. efficiency — эффективность карт, средний чек, баллы и доля списаний в выручке.
    signals — необычные операции по персональным картам. comebacks — возврат после перерыва от 30 дней.
    Для этих разделов даты YYYY-MM-DD включительно до 92 дней. churn — отток регулярных,
    rfm — сегменты на date_to. segment только для rfm: VIP, Постоянные, Новые, Засыпающие,
    Потерянные, Высокий потенциал, Остальные. point_id network или ID. Страница 15 строк.
    """
    from app.services.personal_followups import require_actor
    from app.services.loyalty_insights import report
    require_actor((request_scope.get() or {}).get('actor'))
    point=resolve_point(point_id)
    args=dict(view=view,start=date_from,end=date_to,point_id=point,segment=segment)
    result=await report(**args,offset=offset)
    remember_report('loyalty_insights',dict(kind='loyalty-'+view,**args))
    return _dump(validate_scope(result,point))


@tool
async def get_sales_breakdown(group_by: str, kind: str='previous', date_from: str='', date_to: str='',
                              point_id: str='', shift: str='', seller_id: str='', query: str='', match: str='',
                              amount: str='', comparison: str='', loyalty: str='', operation: str='', offset: int=0) -> str:
    """Разбить показатели, в том числе предыдущий отчёт, одновременно по датам, точкам и сменам.
    group_by: total, day, store, shift, day_store, day_shift, store_shift, day_store_shift.
    kind: previous наследует параметры, payments выручка/чеки/возвраты, purchases покупки по сумме,
    quantities товары, modifiers модификаторы, loyalty карты/баллы, customers уникальные клиенты и дни визитов.
    Даты YYYY-MM-DD от 1 до 92 бизнес-дней. Для суток обе даты одинаковые. point_id network или ID.
    shift DAY/NIGHT/ALL. seller_id ID учётки. query товар, match exact/contains/id.
    amount порог, comparison gt/gte/lt/lte/eq. loyalty all/with_card/without_card/unknown,
    operation all/accrual/debit. Пустые фильтры при previous сохраняются. offset шаг 40.
    """
    from app.services import sales_breakdown as service
    state=request_scope.get()
    args=service.previous(state) if kind=='previous' else {'kind':kind}
    if not point_id and kind=='previous':
        if state.get('ambiguous'):
            raise ValueError('Уточните магазин.')
        point_id=str(args.get('point_id') or 'network')
    point=resolve_point(point_id)
    args.update(point_id=point,group_by=group_by)
    for k,v in dict(start=date_from,end=date_to,shift=shift,seller_id=seller_id,query=query,match=match,
                    amount=amount,comparison=comparison,loyalty=loyalty,operation=operation).items():
        if v: args[k]=v
    if args.get('shift')=='ALL': args['shift']=''
    if not args.get('start') or not args.get('end'):
        raise ValueError('Уточните даты отчёта.')
    result=await service.report(**args,offset=offset)
    remember_report('breakdown',args)
    result['filters']=args
    return _dump(validate_scope(result,point))


@tool
async def campaign_report(view: str,date_from: str='',date_to: str='',point_id: str='network',offset: int=0) -> str:
    """Акция ПРИЧАЛ. stores, sellers — рейтинг по проданным буквам с возвратами отдельно,
    daily — новые участники и комплекты без возвратов по дням, issues — строки для проверки,
    impact — средняя сумма продажи и дни визитов за 28 дней до и после первой покупки буквы.
    Даты YYYY-MM-DD включительно, пустые — вся история. point_id network или ID. Страница 10.
    """
    from app.services.campaign import report
    point=resolve_point(point_id)
    result=await report((request_scope.get() or {}).get('actor'),view,date_from,date_to,point,offset)
    remember_report('unsupported',{'kind':'campaign','point_id':point})
    return _dump(validate_scope(result,point))


@tool
async def get_letter_sets(date_from: str='',date_to: str='',point_id: str='network',
                          buyer: str='',selection: str='all',offset: int=0) -> str:
    """Кто собрал слово ПРИЧАЛ, число полных комплектов и каких букв не хватает до следующего.
    selection all все, complete собрали хотя бы один, incomplete нет полного, one_short одна до первого.
    buyer пусто для всех или ФИО либо id:123. Даты YYYY-MM-DD включительно, пустые — вся история.
    point_id network или ID магазина. offset для продолжения по 25 покупателей. Только личный чат.
    """
    from app.services.letter_ledger import collection_report
    point=resolve_point(point_id)
    result=await collection_report(date_from,date_to,point,buyer,selection,offset,request_scope.get() or {})
    remember_report('unsupported',{'kind':'letter_sets','point_id':point})
    return _dump(validate_scope(result,point))


@tool
async def export_letter_ledger(date_from: str,date_to: str,point_id: str='network') -> str:
    """Создать таблицу Excel по всем покупателям и буквам П Р И Ч А Л за период.
    Комплекты ПРИЧАЛ, недостающие буквы, итоги по клиентам и хронология движения с серийными номерами, магазинами и продавцами.
    Обе даты YYYY-MM-DD включительно. point_id network или точный ID. Только личный чат.
    Файл уже прикрепляется этим инструментом, второй экспорт не требуется.
    """
    from app.services.letter_ledger import create
    point=resolve_point(point_id)
    state=request_scope.get()
    if state is None:raise ValueError('Откройте личный чат.')
    result=await create(date_from,date_to,point,state)
    remember_report('unsupported',{'kind':'letter_ledger','point_id':point})
    return _dump(result)


@tool
async def get_buyer_report(buyer: str, date_from: str='', date_to: str='', point_id: str='',
                           view: str='overview', product: str='', sort: str='amount', offset: int=0) -> str:
    """Личный отчёт по покупателю. buyer — ФИО клиента или id:123 по подтверждённому Customer ID.
    point_id точный ID магазина либо network. Даты YYYY-MM-DD включительно, пустые — вся история,
    только date_from — с даты до сегодня. overview сводка, days дни и дни недели, checks чеки,
    largest крупнейшие чеки, history товары по дням, products итоги товаров, stores точки и топ-5 каждой,
    letters купленные буквы с серийными номерами, bonuses бонусы. product — название товара в именительном
    падеже для products/history/stores. sort amount/quantity/purchases. Страница 25, offset для продолжения.
    """
    from app.config import get_settings
    from app.services.buyer_report import report
    actor=(request_scope.get() or {}).get('actor') or {}
    if not actor.get('private') or actor.get('user_id') not in get_settings().allowed_user_ids:
        raise ValueError('Откройте личный чат с помощником.')
    point=resolve_point(point_id)
    result=await report(buyer,date_from,date_to,point,view,product,sort,offset)
    if result.get('customer_id'):
        remember_report('buyer',dict(kind='buyer-'+view,buyer='id:'+result['customer_id'],
            start=date_from,end=result['date_to'],point_id=point,view=view,query=product,sort=sort))
    else:
        remember_report('unsupported',{'kind':'buyer','point_id':point})
    return _dump(validate_scope(result,point))


@tool
async def get_serial_sales(date_from: str,date_to: str,point_id: str='',name: str='',serial: str='',offset: int=0,sale_number: str='') -> str:
    """Проданные буквы П Р И Ч А Л, количества, серийные номера, где, кто продал и купил, возвраты.
    Даты YYYY-MM-DD до 92 дней. point_id ID магазина или network. name точное название Буква П и т.п. или пусто для всех шести.
    serial точный серийный номер строкой, sale_number номер продажи Saby, offset продолжение по 25 строк. Только личный чат.
    """
    from app.config import get_settings
    from app.services.serial_sales import report
    actor=(request_scope.get() or {}).get('actor') or {}
    if not actor.get('private') or actor.get('user_id') not in get_settings().allowed_user_ids:
        raise ValueError('Откройте личный чат с помощником.')
    point=resolve_point(point_id)
    result=await report(date_from,date_to,point,name,serial,offset,sale_number)
    remember_report('unsupported',{'kind':'serial_sales','point_id':point})
    return _dump(validate_scope(result,point))


@tool
async def get_short_load_status() -> str:
    """Краткий статус загрузки, очереди бонусов и следующего запуска. Только локальная БД."""
    from app.services.load_status import status
    return _dump(await status())


@tool
async def get_management_brief(kind: str, start: str = '', end: str = '', point_id: str = '',
                               previous_start: str = '', previous_end: str = '') -> str:
    """Составные обзоры: investigation (разбор изменений), store_card (карточка магазина),
    morning (последний закрытый бизнес-день против того же дня неделю назад),
    sellers (учётки внутри магазина/дня недели/смены). Для morning даты задаёт код.
    Остальные даты YYYY-MM-DD. Если база не указана, предыдущий равный период.
    point_id из справочника либо network. Ошибки разделов явные, причины не доказаны.
    """
    from app.services.assistant_briefs import build
    point=resolve_point(point_id)
    if kind=='morning':
        from app.services.morning import preview
        from app.services.personal_followups import require_actor
        uid=require_actor((request_scope.get() or {}).get('actor'))
        return _dump(dict(kind='morning',point_id=point or None,report_text=await preview(uid,point)))
    result=await build(kind,start,end,point,previous_start,previous_end)
    if kind=='sellers' and not result['errors']:
        remember_report('advanced',dict(kind='seller_comparison',start=start,end=end,point_id=point))
    return _dump(validate_scope(result,point))


@tool
async def export_last_report() -> str:
    """Создать и прикрепить CSV последнего детального/расширенного отчёта с теми же фильтрами.
    Вызывать только по просьбе пользователя выдать файл. Для другого отчёта сначала
    вызвать get_detail_report/get_advanced_report с нужными фильтрами. Все строки, не страница.
    """
    from app.agent.exports import create
    return _dump(await create())


@tool
async def personal_notifications(setting: str = 'status', value: str = '') -> str:
    """Личные уведомления: status; enabled/morning/tasks_enabled/letters_enabled со значением on/off;
    time со значением HH:MM. Изменять только по просьбе. Получатель задан Telegram.
    """
    from app.services.personal_followups import configure
    return _dump(await configure((request_scope.get() or {}).get('actor'),setting,value))


@tool
async def create_followup_task(point_id: str, shift: str = '', metric: str = 'revenue_per_day',
                               after_days: int = 7, threshold_percent: int = 0, rule_id: str = '', action_note: str = '',
                               source:str='',extra:str='',start_tomorrow:bool=False) -> str:
    """Сохранить поручение проверить изменение через N дней. Только по явному поручению.
    point_id — найденный магазин, shift DAY/NIGHT/пусто. metric revenue_per_day,
    checks_per_day, average_check или attachment_rate (доля покупок с допродажей, %).
    Для attachment_rate задай source и extra через | либо готовый rule_id. При «с завтрашнего дня»
    start_tomorrow=true. action_note — фактически заявленное
    пользователем действие, до 500 символов; сохраняется с текущим временем, не выдумывать.
    threshold_percent — минимальный относительный рост процентов, не процентные пункты.
    База — предыдущие N закрытых бизнес-дней, проверка — следующие N дней. Возвращает
    точные периоды, due_at, ID и delivery_enabled. Не поддерживает произвольные условия.
    """
    from app.services.personal_followups import create_task
    return _dump(await create_task((request_scope.get() or {}).get('actor'),resolve_point(point_id),
                                   shift,metric,after_days,threshold_percent,rule_id,action_note,source,extra,start_tomorrow))


@tool
async def opportunity_rules(action: str = 'list', query: str = '', kind: str = 'crosssell',
                            name: str = '', base_ids: str = '', target_ids: str = '') -> str:
    """Только фиксированные правила. Для «что покупают вместе» сразу growth_analysis joint.
    Правила стабильных ID: list, search (поиск названия), save (только по явному
    подтверждению пользователя и в личном чате). kind crosssell/substitution.
    base_ids/target_ids — разделённые запятыми id:/uuid: из поиска, не угадывать.
    Повторное имя обновляет правило; без подтверждения не заменять. Это общие правила сети.
    """
    from app.services import opportunity_rules as rules
    if action=='list': return _dump(await rules.load())
    if action=='search': return _dump(await rules.search(query))
    if action=='save':
        return _dump(await rules.save((request_scope.get() or {}).get('actor'),kind,name,
            [x.strip() for x in base_ids.split(',') if x.strip()],[x.strip() for x in target_ids.split(',') if x.strip()]))
    raise ValueError('Действие: list/search/save')


@tool
async def get_opportunity_report(kind: str, start: str = '', end: str = '', point_id: str = '',
                                  previous_start: str = '', previous_end: str = '') -> str:
    """Сценарии attention (3 магазина для внимания), basket_diagnosis (средняя покупка,
    состав корзины и цена/количество строк), data_sources (каких источников не хватает).
    Для attention/basket_diagnosis нужны текущий и предыдущий периоды YYYY-MM-DD.
    Другие сценарии get_advanced_report: crosssell/substitution, assortment_gaps,
    customer_risk, customer_comebacks, basket_change. Выводы не доказывают причины.
    """
    from app.services.management_opportunities import report
    point=resolve_point(point_id)
    return _dump(await report(kind,start,end,point,previous_start,previous_end))


@tool
async def get_inventory_report(kind: str, start: str, end: str, point_id: str = '', offset: int = 0) -> str:
    """Локальная себестоимость/маржа product_costs, наблюдения остатков stock,
    нулевые остатки stockouts. Период YYYY-MM-DD до 93 дней. point_id либо network.
    TotalCost фактическая, PlannedCost не используется. Маржа только при согласованной
    налоговой базе и на покрытых строках; это не чистая прибыль. Остатки относятся
    к конкретным моментам и складам; непрерывный перебой или поступление не выводятся
    из разницы снимков. Отсутствие наблюдения не равно нулю. Без запросов Saby.
    """
    from app.services.inventory_reports import report
    point=resolve_point(point_id)
    result=await report(kind,start,end,point,offset)
    remember_report('inventory',dict(kind=kind,start=start,end=end,point_id=point))
    return _dump(validate_scope(result,point))


@tool
async def manage_followup_tasks(action: str = 'list', task_id: str = '') -> str:
    """Свои поручения и результаты. action list/pause/resume/cancel/repeat (новое наблюдение на такой же срок); для изменений task_id.
    Изменять только по просьбе пользователя. Никогда не менять задачу другого пользователя.
    """
    from app.services.personal_followups import tasks
    state=request_scope.get() or {}
    if action=='repeat':
        if not state.get('allow_task'):raise ValueError('Нужна просьба о повторной проверке')
        from app.services.personal_followups import create_task
        old=next((x for x in await tasks(state['actor']) if x['id']==task_id),None)
        if not old:raise ValueError('Поручение не найдено')
        from datetime import date
        days=(date.fromisoformat(old['date_to'])-date.fromisoformat(old['date_from'])).days+1
        rule=old.get('rule_snapshot') or {}
        return _dump(await create_task(state['actor'],old['point_id'],old['shift'],old['metric'],days,
            old['threshold_percent'],rule_id=rule.get('id',''),source='' if rule.get('id') else rule.get('source',''),
            extra='' if rule.get('id') else rule.get('extra','')))
    return _dump(await tasks(state.get('actor'),action,task_id))


@tool
async def count_checks_by_amount(date_from: str, date_to: str, amount: str = '500',
                                 comparison: str = 'gt', point_id: str = '') -> str:
    """Количество покупок по сумме, например чеки больше 500 рублей по всем магазинам.
    date_from/date_to: YYYY-MM-DD включительно, до 92 дней.
    amount: порог в рублях строкой. comparison: gt строго больше, gte не меньше,
    lt строго меньше, lte не больше, eq ровно. Больше 500 исключает ровно 500.
    point_id: точный ID магазина или network для сети. РЦ исключён.
    Считает уникальные продажи по TotalPrice, не товарные строки и не платёжные записи.
    Возвращает общий итог и разбивку по магазинам. Нет записей не означает ноль продаж.
    """
    from app.services.check_amounts import report
    point_id = resolve_point(point_id)
    result = await report(date_from, date_to, amount, comparison, point_id)
    remember_report('breakdown',dict(kind='purchases',point_id=point_id,start=date_from,end=date_to,
        amount=amount,comparison=comparison,group_by='store'))
    return _dump(validate_scope(result, point_id))


@tool
async def get_purchase_loyalty(date_from: str, date_to: str, point_id: str = '',
                                amount: str = '', comparison: str = 'gt', loyalty: str = 'all',
                                operation: str = 'all', seller_id: str = '', shift: str = '', offset: int = 0) -> str:
    """Покупки с бонусной картой/без карты, суммы, средние, доли, начисления и списания.
    Даты YYYY-MM-DD включительно, до 92 дней; point_id точный ID или network.
    amount порог рублей, пусто без порога; comparison gt/gte/lt/lte/eq.
    loyalty all/with_card/without_card/unknown. operation all/accrual/debit:
    accrual — известные положительные бонусы К начислению, debit — списания.
    seller_id учётка Saby; shift DAY/NIGHT или пусто. offset страница по 20 покупок.
    Отдельно возвращает группы карт, выбранную группу и список покупок для карточки.
    Сколько чеков больше 500 с картой: amount=500, comparison=gt, loyalty=with_card.
    Не исключай unknown из знаменателя долей. Ошибка бонусов не означает отсутствие карты.
    """
    from app.services.purchase_loyalty import report
    point_id=resolve_point(point_id)
    result=await report(date_from,date_to,point_id,amount,comparison,loyalty,operation,seller_id,shift,offset)
    remember_report('breakdown',dict(kind='loyalty',point_id=point_id,start=date_from,end=date_to,
        amount=amount,comparison=comparison,loyalty=loyalty,operation=operation,seller_id=seller_id,shift=shift,group_by='total'))
    return _dump(validate_scope(result,point_id))


@tool
async def search_purchases(date_from: str, date_to: str, point_id: str = '',
                           minimum: str = '', maximum: str = '', seller_id: str = '',
                           shift: str = '', product: str = '', sale_number: str = '',
                           date_basis: str = 'business', returns: bool = False,
                           order: str = 'amount_desc', offset: int = 0, limit: int = 20) -> str:
    """Поиск отдельных покупок/чеков, диапазоны сумм, топ крупных покупок, покупки с товаром.
    Даты YYYY-MM-DD до 92 дней. minimum/maximum в рублях ВКЛЮЧИТЕЛЬНО, пусто без границы.
    point_id точный ID или network. seller_id — учётка Saby. shift DAY/NIGHT или пусто.
    product — подстрока товара (обычные товарные строки, не поиск модификаторов).
    sale_number — номер продажи, НЕ внутренний sale_id. Для номера используйте calendar
    и дату пользователя; business — бизнес-день 08:00–08:00 для аналитики.
    returns=true только возвраты, false только покупки. order amount_desc/amount_asc/recent.
    limit 1–50, offset следующая страница. total_matches — все совпадения, rows — страница.
    При совпадении номера нескольких продаж покажи кандидатов, не выбирай сам.
    """
    from app.services.check_details import search
    point_id=resolve_point(point_id)
    result=await search(date_from,date_to,point_id,minimum,maximum,seller_id,shift,
                        product,sale_number,date_basis,returns,order,offset,limit)
    remember_report('unsupported',{'kind':'purchases','point_id':point_id})
    return _dump(validate_scope(result,point_id))


@tool
async def get_purchase_card(point_id: str, sale_id: str, offset: int = 0) -> str:
    """Карточка точной покупки: магазин, время, сумма, учётка, товары, оплаты, возвраты.
    point_id и внутренний sale_id бери из search_purchases, не подставляй номер чека как ID.
    По 50 товарных/платёжных строк; next_offset для продолжения. Не складывай их суммы.
    """
    from app.services.check_details import card
    point_id=resolve_point(point_id)
    result=await card(point_id,sale_id,offset)
    remember_report('unsupported',{'kind':'purchase_card','point_id':point_id})
    return _dump(validate_scope(result,point_id))


@tool
async def get_detail_report(kind: str, date_from: str = '', date_to: str = '', point_id: str = '',
                            seller_id: str = '', shift: str = '', query: str = '',
                            min_days: int = 0, max_days: int = -1, offset: int = 0,
                            match: str = 'contains', frequency_filter: str = '') -> str:
    """Детальная аналитика локальных продаж без запросов Saby.

    Args:
        kind: averages (СЧ сети/точек/учёток), quantities (товары по продавцам), modifiers (только явный IsModifier=true), basket (наполняемость продажи), trend (дни/недели), clients (давность клиентов по Customer ID, НЕ карты).
        date_from: YYYY-MM-DD; обе даты пустые — вся локальная история. Для clients нижняя граница не ограничивает историю последней покупки.
        date_to: YYYY-MM-DD; для clients дата отсечения.
        point_id: Точный ID магазина или network для сети.
        seller_id: Точный ID учётки Saby или пусто; реальный сотрудник не подтверждён.
        shift: DAY/NIGHT или пусто. Для clients запрещён.
        query: Подстрока названия или ID товара для quantities; совпадения не объединяются.
        min_days: Минимальная давность покупки включительно для clients.
        max_days: Максимальная давность включительно; -1 без верхней границы.
        offset: Смещение страницы клиентов/товаров, по 50 групп.
        match: contains — подстрока; exact — точное название; id — точный числовой ID или UUID товара.
        frequency_filter: clients: one_purchase, multiple_one_day, repeat_visits либо пусто.
    """
    from app.services.detail_reports import report
    point_id=resolve_point(point_id)
    result=await report(kind,date_from,date_to,point_id,seller_id,shift,query,min_days,None if max_days==-1 else max_days,offset,match,frequency_filter)
    if kind in ('averages','trend','clients','quantities','modifiers'):
        remember_report('detail',dict(kind=kind,start=date_from,end=date_to,point_id=point_id,
            seller_id=seller_id,shift=shift,query=query,min_days=min_days,
            max_days=None if max_days==-1 else max_days,match=match,frequency_filter=frequency_filter))
    else:
        remember_report('unsupported',{'kind':kind,'point_id':point_id})
    return _dump(validate_scope(result,point_id))


@tool
async def get_extra_report(kind: str, start: str = '', end: str = '', previous_start: str = '', previous_end: str = '',
                           point_id: str = '', seller_id: str = '', shift: str = '', query: str = '',
                           match: str = 'contains', customer_id: str = '', modifiers: bool = False, offset: int = 0) -> str:
    """Локальные отчёты без запросов Saby.

    Args:
        kind: compare — сравнение товаров; customer — карточка клиента; payments — диагностика оплат.
        start: Начало текущего периода YYYY-MM-DD.
        end: Конец периода или дата отсечения карточки клиента YYYY-MM-DD.
        previous_start: Начало базы сравнения.
        previous_end: Конец базы сравнения.
        point_id: ID точки, network для сети (кроме customer, где всегда сеть).
        seller_id: Учётка продавца для compare.
        shift: DAY/NIGHT для compare или пусто.
        query: Название или ID товара для compare.
        match: contains, exact или id.
        customer_id: Известный ID клиента для customer; не номер карты.
        modifiers: Для compare считать явные модификаторы вместо обычных позиций.
        offset: Смещение страницы, 50 строк.
    """
    from app.services.extra_reports import product_comparison,customer_card,payment_audit
    if kind!='customer': point_id=resolve_point(point_id)
    if kind=='compare': result=await product_comparison(start,end,previous_start,previous_end,point_id,seller_id,shift,query,match,modifiers,offset)
    elif kind=='customer': result=await customer_card(customer_id,end,offset)
    elif kind=='payments': result=await payment_audit(start,end,point_id,offset)
    else: raise ValueError('Неизвестный отчёт')
    # Keep the complete export server-side; model receives only selected page.
    result['rows']=result['rows'][offset:offset+50]
    if 'product_totals' in result: result['product_totals']=result['product_totals'][:50]
    remember_report('unsupported',{'kind':kind,'point_id':point_id if kind!='customer' else ''})
    return _dump(result)


@tool
async def get_database_status() -> str:
    """Проверить PostgreSQL Timeweb и показать покрытие исторических данных."""
    return _dump(
        {
            "database": await db_health(),
            "coverage": await analytics_service.coverage(),
        }
    )


@tool
async def list_stores(query: str = "") -> str:
    """Найти магазин в локальном справочнике: название/адрес/точный ID. РЦ исключён.

    Args:
        query: Поисковая строка; пусто — все магазины. При нескольких совпадениях уточни выбор.
    """
    result=await period_reports.stores(query)
    remember_store(result,query)
    return _dump(result)


@tool
async def get_period_summary(date_from: str, date_to: str, point_id: str = "") -> str:
    """Выручка, платёжные чеки, средний чек и отдельные возвраты за 1–92 бизнес-дня.

    Args:
        date_from: Начало YYYY-MM-DD, включительно.
        date_to: Конец YYYY-MM-DD, включительно.
        point_id: Точный ID из list_stores; network — сеть.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,point_id=point_id,kind='summary')
    return _dump(validate_scope(result,point_id))


@tool
async def compare_sales_periods(date_from: str, date_to: str, previous_from: str,
                                previous_to: str, point_id: str = "") -> str:
    """Сравнить два периода по сети и магазинам: абсолютные и процентные изменения.

    Args:
        date_from: Начало текущего периода YYYY-MM-DD.
        date_to: Конец текущего периода YYYY-MM-DD.
        previous_from: Начало базы сравнения YYYY-MM-DD.
        previous_to: Конец базы сравнения YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,previous_from,previous_to,point_id,kind='comparison')
    return _dump(validate_scope(result,point_id))


@tool
async def get_day_night_breakdown(date_from: str, date_to: str, point_id: str = "") -> str:
    """Разбить продажи периода на DAY/NIGHT по времени платежа; не по графику работников.

    Args:
        date_from: Начало YYYY-MM-DD.
        date_to: Конец YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,point_id=point_id,kind='daynight')
    return _dump(validate_scope(result,point_id))


@tool
async def get_product_sales(date_from: str, date_to: str, point_id: str = "",
                            previous_from: str = "", previous_to: str = "", limit: int = 20) -> str:
    """Продажи товаров или крупнейшие изменения товарных сумм. Для категорий есть get_category_sales.

    Args:
        date_from: Начало YYYY-MM-DD.
        date_to: Конец YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть.
        previous_from: Необязательное начало базы сравнения YYYY-MM-DD.
        previous_to: Необязательный конец базы сравнения YYYY-MM-DD; задаётся вместе с началом.
        limit: Количество строк, от 1 до 50.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,previous_from,previous_to,point_id,kind='products',limit=limit)
    return _dump(validate_scope(result,point_id))


@tool
async def get_category_sales(date_from: str, date_to: str, point_id: str = "",
                             previous_from: str = "", previous_to: str = "",
                             level: str = "top", limit: int = 30) -> str:
    """Продажи по текущим разделам каталога Saby и их вклад в изменения. Не историческая классификация.

    Args:
        date_from: Начало YYYY-MM-DD.
        date_to: Конец YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть.
        previous_from: Начало базы сравнения; пусто — без сравнения.
        previous_to: Конец базы сравнения; задаётся вместе с предыдущим началом.
        level: top — верхний раздел, leaf — непосредственный раздел товара.
        limit: От 1 до 50 категорий.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,previous_from,previous_to,point_id,kind='categories',level=level,limit=limit)
    return _dump(validate_scope(result,point_id))


@tool
async def get_load_reconcile_status(date_from: str, date_to: str, point_id: str = "") -> str:
    """Проверить свежесть загрузки, отсутствие записей и сверку; блок не более 7 дней.

    Args:
        date_from: Начало YYYY-MM-DD.
        date_to: Конец YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть.
    """
    point_id=resolve_point(point_id)
    return _dump(await management_reports.run_quality(date_from,date_to,point_id))


@tool
async def get_sales_drivers(date_from: str, date_to: str, previous_from: str,
                            previous_to: str, point_id: str = "", limit: int = 10) -> str:
    """Единый отчёт о вкладе магазинов, DAY/NIGHT, категорий и товаров в изменения двух периодов.

    Args:
        date_from: Начало текущего периода YYYY-MM-DD.
        date_to: Конец текущего периода YYYY-MM-DD.
        previous_from: Начало базы сравнения YYYY-MM-DD.
        previous_to: Конец базы сравнения YYYY-MM-DD.
        point_id: Точный ID магазина; network — сеть без РЦ.
        limit: Число крупнейших вкладов в каждом разрезе, от 1 до 50.
    """
    point_id=resolve_point(point_id)
    result=await management_reports.report(date_from,date_to,previous_from,previous_to,point_id,kind='drivers',limit=limit)
    return _dump(validate_scope(result,point_id))


@tool
async def get_network_history_summary(date: str = "вчера") -> str:
    """Получить сводку сети за Причал business day 08:00→08:00 из PostgreSQL.

    Args:
        date: Дата YYYY-MM-DD либо 'сегодня'/'вчера'.
    """
    return _dump(await analytics_service.network_day(date))


@tool
async def get_store_history_summary(store: str, date: str = "вчера") -> str:
    """Получить показатели магазина и employee work shifts за business day 08:00→08:00.

    Args:
        store: Название, часть названия, адрес или pointId.
        date: Дата YYYY-MM-DD либо 'сегодня'/'вчера'.
    """
    return _dump(await analytics_service.store_day(store, date))


@tool
async def get_top_products_history(
    date: str = "вчера",
    limit: int = 10,
    store: str = "",
) -> str:
    """Получить топ товаров из локальной истории PostgreSQL.

    Args:
        date: Дата YYYY-MM-DD либо 'сегодня'/'вчера'.
        limit: От 1 до 30.
        store: Необязательно. Магазин; пусто означает всю сеть.
    """
    return _dump(await analytics_service.top_products(date, limit, store))


@tool
async def get_shift_summary(date: str = "вчера") -> str:
    """Получить employee work shifts DAY/NIGHT за Причал business day.

    Args:
        date: Рабочая дата смены YYYY-MM-DD либо 'сегодня'/'вчера'.
    """
    return _dump(await analytics_service.shift_summary(date))


@tool
async def get_seller_shifts(
    seller: str,
    date_from: str = "",
    date_to: str = "",
) -> str:
    """Получить смены продавца за период.

    Args:
        seller: Фамилия, имя или часть имени продавца.
        date_from: Начало YYYY-MM-DD; пусто = начало текущего месяца.
        date_to: Конец YYYY-MM-DD; по умолчанию последний завершённый бизнес-день.
    """
    if not date_from and not date_to:
        from app.services import personal_followups as p
        from app.agent import guard
        state=request_scope.get()
        if state is not None:
            if fn.__name__=='create_followup_task' and (not state.get('allow_task') or state.get('automatic') and state.get('created_task')):
                return _dump(dict(status='NOT_CREATED',reason='Нужна явная просьба поставить задачу в текущем сообщении'))
            if pairs:guard.bind(state,bound,fn.__name__)
        stamp=p.now() if pairs else None
        date_from=str(p.local(stamp).date().replace(day=1))
        date_to=str(p.closed(stamp))
        if date_to<date_from:raise ValueError('В текущем месяце ещё нет завершённых бизнес-дней.')
    return _dump(await analytics_service.seller_shifts(seller, date_from, date_to))


# Online Saby tools from v0.1 remain as fallback/diagnostics.
@tool
async def get_network_sales_summary_live(date: str = "вчера") -> str:
    """Прямой запрос сводки в Saby без PostgreSQL. Использовать как fallback."""
    return _dump(await saby_client.network_sales_summary(date))


@tool
async def get_store_sales_summary_live(store: str, date: str = "вчера") -> str:
    """Прямой запрос магазина в Saby без PostgreSQL. Использовать как fallback."""
    return _dump(await saby_client.store_sales_summary(store, date))


@tool
async def get_core_status() -> str:
    """Проверить доступность backend Причал Core. Не изменяет данные."""
    return _dump(await core_client.health())


@tool
async def get_shift_plan(
    store: str,
    date: str,
    shift_type: str,
) -> str:
    """Получить действующий план DAY/NIGHT для магазина и business date.

    Args:
        store: Название/часть названия/pointId.
        date: YYYY-MM-DD.
        shift_type: DAY или NIGHT.
    """
    from datetime import date as date_type

    return _dump(
        await payroll_service.resolve_plan_for_store(
            store,
            date_type.fromisoformat(date),
            shift_type,
        )
    )


@tool
async def get_payroll_policy(
    role: str,
    date: str,
) -> str:
    """Получить действующую версию зарплатной политики на дату.

    Args:
        role: SELLER или NIGHT_ASSISTANT.
        date: YYYY-MM-DD.
    """
    from datetime import date as date_type

    return _dump(
        (
            await payroll_service.resolve_policy(
                role,
                date_type.fromisoformat(date),
            )
        )
        or {
            "error": "Политика не найдена.",
            "role": role,
            "date": date,
        }
    )


@tool
async def get_seller_payroll_preview(
    date: str,
) -> str:
    """Детерминированный preview зарплаты продавцов за business date.

    Использует:
    - employee_work_shifts;
    - shift_plans;
    - versioned SELLER payroll policy.

    Exam bonus сюда не входит — он месячный.
    """
    from datetime import date as date_type

    return _dump(
        await payroll_service.seller_daily_preview(
            date_type.fromisoformat(date)
        )
    )


@tool
async def get_seller_month_payroll_preview(
    month: str,
) -> str:
    """Детерминированный месячный preview зарплаты продавцов.

    Args:
        month: YYYY-MM.
    """
    from datetime import date as date_type

    month_date = date_type.fromisoformat(
        month.strip() + "-01"
    )

    return _dump(
        await payroll_service.seller_month_preview(
            month_date
        )
    )
@tool
async def get_advanced_report(kind: str, start: str, end: str, point_id: str = '',
                              previous_start: str = '', previous_end: str = '', offset: int = 0,
                              min_pairs: int = 3) -> str:
    """Локальные продажи: decomposition, hours, copurchases, customers, retention, returns, discounts, anomalies,
    crosssell, substitution, regularity, local_assortment, basket_structure, customer_moves,
    customer_comebacks, customer_value, concentration, seller_comparison, loyalty, traffic,
    customer_risk, assortment_gaps, basket_change. Последние два требуют previous_start/end.

    Даты YYYY-MM-DD. decomposition/substitution требуют previous_start/end, предшествующие текущему периоду.
    Для «что покупают вместе с X» вызывай growth_analysis joint с source=X без правил.
    crosssell/substitution требуют настроенных правил стабильных ID; RULES_REQUIRED — не нулевые продажи.
    traffic NOT_CONNECTED до привязки счётчиков. loyalty только сохранённые бонусные ответы; неизвестное не ноль.
    Суммы уникальных продаж TotalPrice НЕ платёжная выручка. Доли 0..1, возвраты отдельно.
    Новые клиенты — впервые наблюдаемые; неполные месяцы retention неизвестны.
    Аномалии — эвристика, не доказанная причина. Страница 50 строк, offset для продолжения.
    """
    from app.services.advanced_reports import report
    point_id=resolve_point(point_id)
    result=await report(kind,start,end,point_id,previous_start,previous_end,offset,min_pairs)
    remember_report('advanced',dict(kind=kind,start=start,end=end,point_id=point_id,
        previous_start=previous_start,previous_end=previous_end,min_pairs=min_pairs))
    return _dump(result)


async def _control_uid():
    from app.services.personal_followups import require_actor
    from app.services.telegram_access import access
    uid=require_actor((request_scope.get() or {}).get('actor'))
    if (await access(uid))['role'] not in ('owner','full'):raise PermissionError
    return uid


@tool
async def management_workspace(action:str,kind:str='',name:str='',entry_id:str='',point_id:str='network',
                               seller_id:str='',metrics:str='',target:float=0,cadence:str='week',
                               weekday:int=0,time:str='11:00',enabled:bool=True,source:str='',extra:str='')->str:
    """Личные записи. list, save (новая без entry_id, изменение по ID), delete по ID, run по ID.
    kind memory (текст в name), goal (одна метрика и дневная цель), report (название в name).
    metrics через запятую: revenue,checks,average,basket,cards,bags,returns,new,day,night,plan.
    Для ежедневной цели допродаж kind=goal, metrics=attachment, target в процентах,
    source и extra — товары или категории через |, например розлив и снеки|рыба.
    cadence day/week/month, weekday 0 Пн..6 Вс, время Екатеринбурга HH:MM. Для сети network.
    Изменения только по прямому запросу пользователя. Для редактирования сначала list."""
    from app.services import control, personal_followups as p
    uid=await _control_uid()
    data=None
    if action=='save':
        data=dict(kind=kind,name=name,id=entry_id,point=resolve_point(point_id) if kind!='memory' else '',
                  seller=seller_id,metrics=[x.strip() for x in metrics.split(',') if x.strip()],
                  target=target,cadence=cadence,weekday=weekday,time=time,enabled=enabled,
                  source=source,extra=extra)
    if action=='run':
        record=next((x for x in await control.manage(uid) if x['id']==entry_id and x['kind']!='memory'),None)
        if not record:raise ValueError('Уточните ID')
        b=p.closed(p.now())
        a=b-control.DAY*6 if record['cadence']=='week' else b.replace(day=1) if record['cadence']=='month' else b
        return _dump(dict(text=await control.custom(record,a,b)))
    records=await control.manage(uid,action,data,entry_id)
    return _dump(dict(items=records,notifications_enabled=await p.edit(uid,lambda s:s['enabled'])))


@tool
async def director_analysis(view:str,date_from:str='',date_to:str='',point_id:str='network',
                            product:str='',change:str='',weekday:int=-1,by:str='hour',rate:float=-1,
                            target:float=0,average:float=0,key:str='',offset:int=0)->str:
    """Личный чат. Даты YYYY-MM-DD. finance — эквайринг rate в процентах (-1 сохранённая ставка),
    структура, предпочтения, прогноз наличных. passport — паспорт одного магазина. draft — розлив,
    тара, смена сорта, product точное название прежнего сорта. retention — удержание и риск.
    prices — цены товара product, change дата изменения. hours — часы, weekday 0 Пн..6 Вс или -1,
    by hour/store/weekpart/weekday. risks — сигналы по чекам. targets — план месяца по date_to,
    target рубли или 0 сохранённая цель, average — сценарий среднего чека в рублях. weekly — 7 дней.
    promotion — анализ сохранённой акции по key, без дат. offset для следующей страницы."""
    from app.services import board
    uid=await _control_uid()
    return _dump(await board.report(uid,view,date_from,date_to,resolve_point(point_id),product,change,
                                    weekday,by,rate,target,average,key,offset))


@tool
async def strategy_record(op:str='list',kind:str='',name:str='',start:str='',end:str='',
                          point_id:str='network',products:str='',value:float=0,key:str='')->str:
    """Личные записи list/save/delete только по прямой просьбе. key ID для изменения/удаления.
    kind event — событие, campaign — акция с датами и точными названиями или uuid: через |,
    fee — ставка эквайринга в процентах, target — цель месяца в рублях. start обязателен при save,
    end обязателен для акции, даты YYYY-MM-DD. Для ставки и цели передай value."""
    from app.services import strategy
    return _dump(await strategy.configure(await _control_uid(),op,kind,name,start,end,resolve_point(point_id),
                                          products,value,key))


@tool
async def retail_analysis(view:str,date_from:str,date_to:str,point_id:str='network',group_by:str='total',
                          seller_id:str='',shift:str='',product:str='',target:float=0,threshold:float=1000,
                          offset:int=0,previous_from:str='',previous_to:str='')->str:
    """Личная аналитика за бизнес-даты YYYY-MM-DD. payments — наличные и безналичные, смешанные,
    возвраты и доли. Для payments group_by total/store/shift/day/seller/store_shift/day_store/day_store_shift,
    фильтр shift DAY/NIGHT. seller_id для payments и team. offset продолжает страницы.
    audit — комплексный аудит. team — эффективность продавцов. drivers — факторы выручки.
    customers — траты и визиты клиентов, переходы, необязательный product для прекративших покупки.
    products — падения, исчезнувшие товары, пробелы ассортимента точки. Для этих пяти видов
    необязательная база previous_from/previous_to, иначе предыдущий период такой же длины.
    baskets — пары, тройки, структура корзины, threshold порог в рублях.
    forecast — прогноз месяца на закрытую date_to, target цель в рублях или product точное
    название для количества. Данные без РЦ. Явно задавай сеть network или ID из list_stores."""
    from app.services.retail_review import report
    await _control_uid()
    return _dump(await report(view,date_from,date_to,resolve_point(point_id),group_by,seller_id,
                              shift,product,target,threshold,offset,previous_from,previous_to))


@tool
async def growth_analysis(view:str,date_from:str='',date_to:str='',point_id:str='network',
                          buyer:str='',source:str='',extra:str='',conversion:float=10,
                          min_purchases:int=1,offset:int=0)->str:
    """Личный чат. diagnostics — версия, синхронизация, бонусы, список функций, даты необязательны.
    joint — что покупают вместе с товаром, пары и допродажи без правил. source — название
    товара в именительном падеже. often_with_base — рейтинг сопутствующих товаров по числу покупок.
    Для рейтинга продавцов по допродажам, магазинов, смен, лучшего продавца и рекомендаций
    вызывай joint без файла. min_purchases — минимум покупок основы у продавца включительно,
    offset — смещение рейтинга. Для розлива со снеками или рыбой source=розлив, extra=снеки|рыба.
    losses — сценарии потерь; customer — активность или профиль по ФИО/id:число.
    Даты YYYY-MM-DD. source и extra — фрагменты названий или категорий через |, по умолчанию розлив и снеки|рыба.
    conversion — гипотеза процента допродажи. Сценарии не складывать."""
    from app.services.control_insights import analyze
    await _control_uid()
    return _dump(await analyze(view,date_from,date_to,resolve_point(point_id),buyer,source,extra,conversion,
                               min_purchases,offset))


@tool
async def business_analysis(view:str,date_from:str,date_to:str,point_id:str='',previous_from:str='',previous_to:str='',
                            observe_to:str='',minimum:int=0,min_checks:int=100,min_shifts:int=5,
                            weights:str='25,25,20,15,15',shift:str='',offset:int=0)->str:
    """Личный чат. point_id обязателен (ID или network), даты YYYY-MM-DD. Текущий период date_from..date_to,
    база previous_from..previous_to (для полного месяца по умолчанию прошлый месяц).
    factors — разложение выручки на дни, чеки в день, средний чек. team — рейтинг учёток по сменам,
    веса средний чек, закуски, выручка за смену, строки, карты. Только factors/team принимают shift DAY/NIGHT.
    cohort — удержание новых за период, observe_to конец наблюдения. action — буквы против остальных,
    до и после первой буквы, observe_to. bonus — группы списания и накопления, возврат за неделю.
    migration — уход с точки и покупки в сети, постоянные и корзины, minimum дней для постоянных.
    vip — date_from..date_to период отсутствия, previous_from..previous_to период расходов.
    value — ABC клиентов и накопленные расходы LTV. habits — корзина новых и постоянных. abc — ABC XYZ. assortment — исчезнувшие товары minimum дней в базе.
    switches — смены сортов между базой и текущим периодом. potential — совместный потенциал всей сети.
    risks — контроль отдельных чеков, скидок, карт и возвратов. forecast — даты обучения до конца месяца,
    прогноз следующего месяца, observe_to последняя дата факта. book — многолистовой Excel по точкам и месяцам.
    offset следующая страница по next_offset. До 92 дней на период."""
    import asyncio
    from app.services import insights,board
    await _control_uid()
    point=resolve_point(point_id)
    doc=await insights.report(view,date_from,date_to,point,previous_from,previous_to,observe_to,minimum,
                              min_checks,min_shifts,weights,shift,offset)
    if view!='book':return _dump(validate_scope(doc,point))
    if not doc.get('tables'):raise ValueError('Нет данных для книги')
    files=request_scope.get()['attachments']
    if len(files)>=3:raise ValueError('Лимит файлов')
    content=await asyncio.to_thread(board.workbook,doc)
    if len(content)>45*1024*1024:raise ValueError('Сузьте период')
    name=f'prichal-{date_from}-{date_to}.xlsx'
    files.append(dict(filename=name,content=content))
    return _dump(dict(status='FILE_READY',title=doc['title'],sheets={t['title']:len(t['rows']) for t in doc['tables']}))


@tool
async def decimal_calculator(expression:str)->str:
    """Для арифметики перед ответом. Выражение из чисел, скобок, + - * /, например (150-100)/100*100."""
    from app.agent.guard import compute
    return _dump(dict(value=compute(expression)))


@tool
async def letter_shift_report(date_from:str,date_to:str,point_id:str,mode:str='text',by_seller:bool=True,
                              shift:str='',seller_id:str='')->str:
    """Полный отчёт по продажам букв ПРИЧАЛ. Даты YYYY-MM-DD, ID магазина или network.
    mode text, xlsx или both. by_seller=true для ФИО, ID и шести букв по каждой смене.
    false для таблицы дата × день/ночь по каждой точке. shift DAY/NIGHT либо пусто для обеих.
    Все строки сразу. Ответ и файлы подготовлены программно, не вызывай второй экспорт."""
    from app.agent.letter_report import deliver
    await _control_uid()
    if not point_id:raise ValueError('Нужен магазин или network')
    await deliver(request_scope.get(),date_from,date_to,resolve_point(point_id),mode,by_seller,shift,seller_id)
    return _dump(dict(status='READY',delivery='Полный ответ подготовлен. Заверши вызовы.'))

