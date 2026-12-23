"""Owner-bound Telegram button navigation with durable short-lived form state."""
import json
import logging
from datetime import datetime,timedelta,timezone,date
from uuid import uuid4
from aiogram import Router,F
from aiogram.filters import Command,BaseFilter
from aiogram.types import InlineKeyboardMarkup,InlineKeyboardButton,ReplyKeyboardMarkup,KeyboardButton,BufferedInputFile
from app.config import get_settings
from app.db.database import pool
from app.agent.conversations import key as conversation_key,serial
from app.services import period_reports,personal_followups as followups
from app.bot import menu_reports as reports

router=Router(name='button_menu')
logger=logging.getLogger(__name__)
SECTIONS={'campaign':'🎁 Акция ПРИЧАЛ','network':'📊 Обзор сети','stores':'🏪 Магазины','sellers':'👥 Продавцы','products':'📦 Товары',
          'basket':'🛒 Покупки','clients':'💳 Клиенты и бонусы','tasks':'📋 Задачи','notifications':'🔔 Уведомления','data':'⚙️ Данные'}
ITEMS={'network':['sales','comparison','drivers','morning'],'stores':['card','sales','daynight'],
       'sellers':['averages','sellers','quantities'],'products':['products','categories','quantities','modifiers'],
       'basket':['averages','basket','returns'],'clients':['clients','loyalty','customers'],
       'data':['status','quality']}
ITEMS['network']+=['attention']
ITEMS['products']+=['crosssell','assortment_gaps','substitution','rules']
ITEMS['products']+=['product_costs','stock','stockouts']
ITEMS['basket']+=['basket_diagnosis','basket_change']
ITEMS['clients']+=['customer_risk','customer_comebacks','customer_value']
ITEMS['data']+=['data_sources']
SHIFTS={'':'Все смены','DAY':'Дневная смена','NIGHT':'Ночная смена'}
TASK_STATES={'PENDING':'Запланировано','PROCESSING':'Проверяется','WAITING':'Ожидание данных',
             'PAUSED':'Пауза','CANCELLED':'Отменено','DONE':'Завершено','SENDING':'Отправляется','DELIVERY_UNKNOWN':'Доставка не подтверждена'}


def allowed(user): return bool(user and user.id in get_settings().allowed_user_ids)
def actor(user,message):
    return {'user_id':user.id,'private':message.chat.type=='private','message_id':message.message_id}
def session(user,message): return 'assistant:menu:v1:'+conversation_key(message.chat.id,user.id,getattr(message,'message_thread_id',None)).split(':')[-1]


async def load(key):
    async with pool().acquire() as conn: value=await conn.fetchval('SELECT value FROM app_meta WHERE key=$1',key)
    if not value: return {}
    value=json.loads(value) if isinstance(value,str) else value
    if datetime.now(timezone.utc)-datetime.fromisoformat(value['updated_at'])>timedelta(days=1): return {}
    return value


async def save(key,state):
    state['updated_at']=datetime.now(timezone.utc).isoformat()
    async with pool().acquire() as conn:
        await conn.execute('''INSERT INTO app_meta(key,value,updated_at) VALUES($1,$2::jsonb,now())
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()''',key,json.dumps(state,ensure_ascii=False))


def keyboard(state,buttons,nav=True):
    buttons=list(buttons)
    if nav: buttons += [('⬅️ Назад','back',''),('🏠 Главное меню','home','')]
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=label,callback_data=f"ui:{state['nonce']}:{action}:{value}")] for label,action,value in buttons])


async def show(message,key,state,text,buttons,nav=True):
    state['nonce']=uuid4().hex[:10]
    state['actions']=[[a,v] for _,a,v in buttons]+([['back',''],['home','']] if nav else [])
    await save(key,state)
    markup=keyboard(state,buttons,nav)
    if state.get('page') in ('home','settings') and message.chat.type=='private':
        from app.services.telegram_access import button
        markup.inline_keyboard.insert(0,[button()])
    await message.answer(text,reply_markup=markup)


async def home(message,key,state):
    state.clear();state['page']='home'
    await show(message,key,state,'Причал AI · выберите раздел. Можно также написать вопрос своими словами.',
               [(label,'section',name) for name,label in SECTIONS.items()],False)


async def section(message,key,s,user):
    s.pop('input',None);s['page']='section'
    name=s.get('section','network')
    if name=='campaign':
        from app.services.campaign import LABELS
        prefs=await followups.configure(actor(user,message))
        buttons=[(label,'promo',view) for view,label in LABELS.items()]
        buttons.extend([('🏆 Собрали слово','winners','complete,0'),('🧩 Осталась одна буква','winners','one_short,0')])
        enabled=prefs.get('letters_enabled')
        buttons.append(('🔕 Отключить уведомления о комплектах' if enabled else '🔔 Включить уведомления о комплектах','watch','off' if enabled else 'on'))
        if not prefs['enabled']:
            buttons.append(('⚙️ Все уведомления выключены','section','notifications'))
        return await show(message,key,s,SECTIONS[name]+' · сеть без РЦ',buttons)
    if name=='notifications': return await settings(message,key,s,user)
    if name=='tasks': return await task_list(message,key,s,user)
    buttons=[(reports.TITLES.get(r,{'morning':'🌅 Утренний обзор','status':'Статус загрузки'}.get(r,r)),'report',r) for r in ITEMS[name]]
    if name=='clients' and message.chat.type=='private':
        from app.bot.loyalty_menu import LABELS
        buttons=[(label,'insight',view) for view,label in LABELS.items()]+buttons
    await show(message,key,s,SECTIONS[name],buttons)


async def settings(message,key,s,user):
    s.pop('input',None)
    prefs=await followups.configure(actor(user,message))
    s['page']='settings'
    label=lambda enabled:'✅ Включено' if enabled else '⏸ Выключено'
    buttons=[(f"Все уведомления: {label(prefs['enabled'])}",'pref','enabled,'+('off' if prefs['enabled'] else 'on')),
             (f"Утренний обзор: {label(prefs['morning'])}",'pref','morning,'+('off' if prefs['morning'] else 'on')),
             (f"Результаты задач: {label(prefs['tasks_enabled'])}",'pref','tasks_enabled,'+('off' if prefs['tasks_enabled'] else 'on')),
             (f"🎁 Комплекты: {label(prefs.get('letters_enabled'))}",'pref','letters_enabled,'+('off' if prefs.get('letters_enabled') else 'on')),
             (f"🕙 Время обзора: {prefs['time']}",'time','')]
    await show(message,key,s,'Личные уведомления · Екатеринбург\nОбщий выключатель сохраняет настройки и задачи.',buttons)


async def task_list(message,key,s,user):
    s.pop('input',None)
    rows=await followups.tasks(actor(user,message))
    s['page']='tasks';s['task_ids']=[r['id'] for r in rows]
    await show(message,key,s,'Мои задачи · активные и последние завершённые',
               [('➕ Новая задача','newtask','')]+[(f"{r['store']} · {TASK_STATES.get(r['status'],r['status'])}",'task',r['id']) for r in rows])


async def task_card(message,key,s,user,task_id):
    rows=await followups.tasks(actor(user,message));t=next((r for r in rows if r['id']==task_id),None)
    if not t: raise ValueError('Задача не найдена в вашем списке.')
    s['page']='task';s['task_id']=t['id']
    text=f"{t['store']} · {SHIFTS[t['shift']]}\n{followups.METRICS[t['metric']]}\n{TASK_STATES[t['status']]}\nСрок: {followups.local(datetime.fromisoformat(t['due_at'])):%d.%m.%Y %H:%M}\nБаза: {t['baseline_from']} → {t['baseline_to']}\nПроверка: {t['date_from']} → {t['date_to']}"
    if not t.get('baseline'): text+='\nБаза ожидает загрузки и сверки.'
    result=t.get('result') or {}
    if result.get('conclusion'): text+=f"\n{result['conclusion']} · {followups.fmt(result['baseline'])} → {followups.fmt(result['current'])}"
    elif result.get('status')=='INSUFFICIENT_DATA': text+='\nИтог не рассчитан: недостаточно данных.'
    if t.get('action_note'): text+='\nДействие: '+t['action_note']
    buttons=[]
    if t['status'] in ('PENDING','WAITING','PROCESSING'): buttons.append(('⏸ Пауза','taskact','pause'))
    if t['status']=='PAUSED': buttons.append(('▶️ Возобновить','taskact','resume'))
    if t['status'] in ('PENDING','WAITING','PROCESSING','PAUSED'): buttons.append(('❌ Отменить','cancelask',''))
    await show(message,key,s,text,buttons)


async def scopes(message,key,s,page=0):
    s.pop('input',None)
    stores=(await period_reports.stores())['stores'];page=max(0,page)
    s['page']='scope';s['store_names']={r['point_id']:r['name'] for r in stores}
    buttons=[]
    if not s.get('task_draft') and s.get('report')!='card': buttons.append(('Вся сеть без РЦ','point','network'))
    buttons += [(r['name'],'point',r['point_id']) for r in stores[page*8:page*8+8]]
    if page: buttons.append(('◀️ Предыдущие магазины','storespage',str(page-1)))
    if (page+1)*8<len(stores): buttons.append(('▶️ Следующие магазины','storespage',str(page+1)))
    await show(message,key,s,'Выберите магазин',buttons)


async def after_scope(message,key,s):
    s['shift']='';s['query']='';s['offset']=0;s['compare']=False
    if s.get('task_draft') or s['report'] in ('averages','quantities','modifiers','basket'):
        s['page']='shift'
        return await show(message,key,s,'Выберите смену',[(label,'shift',v or 'ALL') for v,label in SHIFTS.items()])
    if s['report']=='clients':
        s['page']='segment'
        return await show(message,key,s,'Клиенты по давности последней покупки',[(v+' дней','segment',v) for v in ('0-29','30-59','60-89','90+')]+[('Все клиенты','segment','all')])
    return await periods(message,key,s)


async def after_shift(message,key,s):
    if s.get('task_draft'):
        s['page']='metric'
        return await show(message,key,s,'Что проверить?',[(label,'metric',v) for v,label in followups.METRICS.items()])
    if s['report'] in ('quantities','modifiers'):
        s['input']='query';s['page']='query'
        return await show(message,key,s,'Напишите название товара или модификатора для поиска.',[('Все товары / модификаторы','queryall','')])
    return await periods(message,key,s)


async def periods(message,key,s):
    s.pop('input',None);s['page']='period'
    buttons=[('Последний закрытый день','period','day'),('7 закрытых дней','period','week')]
    if s['report']!='quality': buttons += [('Последний полный месяц','period','month'),('С начала месяца','period','mtd')]
    buttons.append(('📅 Свой период','custom','dates'))
    await show(message,key,s,'Выберите период · бизнес-день 08:00 → 08:00',buttons)


async def result(message,key,s,full=False):
    data=await reports.calculate(s)
    title=f"{reports.TITLES[s['report']]} · {s.get('store_name','Сеть без РЦ')}\n{s['start']} → {s['end']}"
    if s.get('shift'): title+=' · '+SHIFTS[s['shift']]
    if s.get('query'): title+='\nПоиск: '+s['query']
    if s['report']=='clients': title+=f"\nДавность: {s.get('min_days',0)}–{s.get('max_days') if s.get('max_days') is not None else '∞'} дней"
    text=reports.compact(data,title)
    if full:
        if 'metadata' in data: text=title+'\n'+reports.a.render(data)
        else: text=title+'\n'+data.get('report_text',text)
    s['page']='result';s.pop('input',None)
    buttons=[('📅 Другой период','again',''),('🔎 Подробнее','full','')]
    if s['report'] in reports.COMPARE_KINDS and not s.get('compare'): buttons.append(('↔️ Сравнить с предыдущим периодом','compare',''))
    if s['report'] in reports.CSV_KINDS: buttons.append(('📥 Скачать CSV','csv',''))
    if data.get('next_offset') is not None: buttons.append(('▶️ Следующая страница','next',str(data['next_offset'])))
    if s.get('offset',0): buttons.append(('⏮ Первая страница','next','0'))
    # Full text for 50-row services is available via Подробнее; compact is a preview.
    if len(data.get('rows',[]))>10 and not full: text+='\nПоказаны первые 10 строк страницы. Полная страница — «Подробнее».'
    from app.agent import conversations
    conversation=key.replace('assistant:menu:v1:','assistant:conversation:v1:')
    async with conversations.serial(conversation):
        memory=await conversations.load(conversation)
        scope={'point_id':s.get('point') or 'network','ambiguous':False,'last_report':reports.memory_report(s)}
        await conversations.save(conversation,memory['messages']+[
            {'role':'user','content':'Выбран отчёт кнопками: '+title},
            {'role':'assistant','content':text}],scope)
    await show(message,key,s,text,buttons)


async def draft_confirmation(message,key,s):
    s.pop('input',None);s['page']='taskconfirm'
    await show(message,key,s,f"Создать поручение?\n{s['store_name']} · {SHIFTS[s['shift']]}\n{followups.METRICS[s['metric']]}\nЧерез {s['days']} дней · критерий: положительный рост.\nБаза — предыдущие {s['days']} закрытых дней, проверка — следующие {s['days']} дней."+('\nПравило: '+s['rule_id'] if s['metric']=='attachment_rate' else '')+('\nДействие: '+s['action_note'] if s.get('action_note') else ''),
               [('📝 Добавить описание действия','actionnote',''),('✅ Создать задачу','createtask','')])


async def action(message,key,s,user,op,value):
    if op=='home': return await home(message,key,s)
    if op=='back':
        if s.get('page') in ('task','cancelconfirm'): return await task_list(message,key,s,user)
        if s.get('page') in ('section','settings','tasks'): return await home(message,key,s)
        if s.get('task_draft'): s.pop('task_draft',None);return await task_list(message,key,s,user)
        return await section(message,key,s,user)
    if op=='section':
        s.clear();s['section']=value
        return await section(message,key,s,user)
    if op in ('insight','insightdays','insightmore'):
        from app.bot.loyalty_menu import LABELS,render
        from app.services.loyalty_insights import report as insights
        followups.require_actor(actor(user,message))
        if op=='insight':
            s.update(page='insight',insight=value,asof=str(followups.closed(followups.now())))
            if value=='profile':
                s['input']='buyer_profile'
                return await show(message,key,s,'Напишите фамилию и имя или id:123.',[])
            if value not in ('rfm','churn'):
                return await show(message,key,s,LABELS[value]+' · по последний завершённый бизнес-день',
                                  [('Вчера','insightdays','1'),('7 дней','insightdays','7'),('30 дней','insightdays','30'),('90 дней','insightdays','90')])
            s['insight_start']=''
        if op=='insightdays':
            s['insight_start']=str(date.fromisoformat(s['asof'])-timedelta(days=int(value)-1))
        offset=int(value) if op=='insightmore' else 0
        data=await insights(s['insight'],s['insight_start'],s['asof'],offset=offset)
        buttons=[]
        if data['view']=='signals' and data.get('next_offset'):
            buttons.append(('Ещё','insightmore',str(data['next_offset'])))
        return await show(message,key,s,render(data),buttons)
    if op=='winners':
        from app.services.letter_ledger import collection_report
        selection,page=value.split(',')
        offset=int(page)
        data=await collection_report('','','','',selection,offset,{'actor':actor(user,message)})
        s['page']='winners'
        title='Собрали ПРИЧАЛ' if selection=='complete' else 'Одна буква до первого комплекта'
        text=[f"{title} · {data['matched']} чел.",'Вся история · сеть без РЦ']
        if data['status']!='OK': text.append('Нет записей по покупателям.')
        for r in data['rows']:
            suffix=f"комплектов {r['complete_sets']}" if selection=='complete' else 'нужна '+r['missing_for_next'][0]
            text.append(f"{str(r['name'] or 'Покупатель')[:38]} · ID {r['customer_id']} · {suffix}")
        buttons=[]
        if offset: buttons.append(('Предыдущие','winners',f'{selection},{offset-25}'))
        if data['next_offset']: buttons.append(('Ещё','winners',f"{selection},{data['next_offset']}"))
        return await show(message,key,s,'\n'.join(text),buttons)
    if op=='watch':
        await followups.configure(actor(user,message),'letters_enabled',value)
        return await section(message,key,s,user)
    if op=='promo':
        followups.require_actor(actor(user,message))
        s.update(page='promo',promo=value)
        if value=='impact':
            return await show(message,key,s,'Когда покупатель впервые купил букву? Для сравнения нужны 28 дней после покупки.',
                              [('За 90 дней','pdays','90'),('За всю историю','pdays','0')])
        return await show(message,key,s,'Период акции · по сегодня',
                          [('7 дней','pdays','7'),('30 дней','pdays','30'),('90 дней','pdays','90'),('Вся история','pdays','0')])
    if op in ('pdays','pnext'):
        from app.services import campaign
        if op=='pdays':
            end=followups.local(followups.now()).date()
            s.update(pstart=str(end-timedelta(days=int(value)-1)) if int(value) else '',pend=str(end))
        offset=int(value) if op=='pnext' else 0
        data=await campaign.report(actor(user,message),s['promo'],s['pstart'],s['pend'],'',offset)
        buttons=[]
        if offset: buttons.append(('Предыдущие','pnext',str(offset-10)))
        if data.get('next_offset'): buttons.append(('Ещё','pnext',str(data['next_offset'])))
        buttons.append(('Другой период','promo',s['promo']))
        return await show(message,key,s,campaign.render(data,offset),buttons)
    if op=='pref':
        setting,val=value.split(',');await followups.configure(actor(user,message),setting,val)
        return await settings(message,key,s,user)
    if op=='time':
        s['input']='time';s['page']='time'
        return await show(message,key,s,'Напишите время обзора: ЧЧ:ММ, например 10:00. Часовой пояс — Екатеринбург.',[])
    if op=='task': return await task_card(message,key,s,user,value)
    if op=='taskact':
        await followups.tasks(actor(user,message),value,s['task_id'])
        return await task_card(message,key,s,user,s['task_id'])
    if op=='cancelask':
        s['page']='cancelconfirm'
        return await show(message,key,s,'Отменить выбранное поручение?', [('Да, отменить','taskact','cancel')])
    if op=='newtask':
        s.pop('action_note',None);s.pop('rule_id',None)
        followups.require_actor(actor(user,message));s['task_draft']=True;s['section']='tasks'
        return await scopes(message,key,s)
    if op=='report':
        s.pop('task_draft',None);s.pop('input',None)
        s['min_days']=0;s['max_days']=None
        if value=='rules':
            followups.require_actor(actor(user,message))
            return await rule_menu(message,key,s)
        if value=='data_sources':
            from app.services.management_opportunities import report
            data=await report('data_sources','','')
            return await show(message,key,s,'Источники\n\n'+'\n\n'.join(r['source']+': '+r['required'] for r in data['rows']),[])
        if value=='status':
            from app.services.load_status import status,render
            return await show(message,key,s,render(await status()),[('🔄 Обновить','report','status')])
        if value=='morning':
            from app.services.morning import preview
            s['page']='result'
            return await show(message,key,s,await preview(followups.require_actor(actor(user,message))),[('🔄 Обновить','report','morning')])
        s['report']=value
        if s['section']=='network':
            s['point']='';s['store_name']='Сеть без РЦ'
            return await after_scope(message,key,s)
        return await scopes(message,key,s)
    if op=='storespage': return await scopes(message,key,s,int(value))
    if op=='point':
        if value!='network': await period_reports.point_filter(value)
        s['point']='' if value=='network' else value
        s['store_name']='Сеть без РЦ' if value=='network' else s['store_names'][value]
        return await after_scope(message,key,s)
    if op=='shift':
        s['shift']='' if value=='ALL' else value
        return await after_shift(message,key,s)
    if op=='segment':
        s['min_days']=0 if value=='all' else int(value.split('-')[0].rstrip('+'))
        s['max_days']=None if value in ('all','90+') else int(value.split('-')[1])
        return await periods(message,key,s)
    if op=='queryall': s['query']='';return await periods(message,key,s)
    if op=='metric':
        s['metric']=value;s['page']='days'
        if value=='attachment_rate':
            from app.services.opportunity_rules import load
            s['task_rules']=(await load()).get('crosssell',[])
            return await show(message,key,s,'Выберите правило допродаж. Если список пуст — сначала настройте его в «Товары → Правила».',[(r['id'],'taskrule',str(i)) for i,r in enumerate(s['task_rules'])])
        return await show(message,key,s,'Через сколько дней проверить?',[(f'Через {n} дней','days',str(n)) for n in (7,14,30)]+[('Другой срок','custom','days')])
    if op=='taskrule':
        s['rule_id']=s['task_rules'][int(value)]['id']
        return await show(message,key,s,'Через сколько дней проверить?',[(f'Через {n} дней','days',str(n)) for n in (7,14,30)]+[('Другой срок','custom','days')])
    if op=='actionnote':
        s['input']='action_note'
        return await show(message,key,s,'Напишите, что изменили в работе магазина (до 500 символов). Запишем действие с текущей датой.',[])
    if op=='days': s['days']=int(value);return await draft_confirmation(message,key,s)
    if op=='createtask':
        extra={}
        if s['metric']=='attachment_rate': extra['rule_id']=s['rule_id']
        if s.get('action_note'): extra['action_note']=s['action_note']
        task=await followups.create_task(actor(user,message),s['point'],s['shift'],s['metric'],s['days'],**extra)
        s.pop('task_draft',None)
        if not task['delivery_enabled']: await message.answer('Задача сохранена, но отправка выключена. Включите личные уведомления и результаты задач в разделе «Уведомления».')
        return await task_card(message,key,s,user,task['id'])
    if op=='custom':
        s['input']=value;s['page']='input'
        return await show(message,key,s,'Напишите две даты: 2026-10-01 2026-10-31' if value=='dates' else 'Напишите срок: целое число от 1 до 90 дней.',[])
    if op=='period':
        s['start'],s['end']=reports.period(value);s['offset']=0
        return await result(message,key,s)
    if op=='again': s['offset']=0;s['compare']=False;return await periods(message,key,s)
    if op=='compare': s['compare']=True;s['offset']=0;return await result(message,key,s)
    if op=='next': s['offset']=int(value);return await result(message,key,s,full=True)
    if op=='full': return await result(message,key,s,full=True)
    if op=='csv':
        content,name,count=await reports.export(s)
        await message.answer_document(BufferedInputFile(content,filename=name),caption=f'Полная выборка: {count} строк.')
        # Renew buttons without recomputing the report.
        return await show(message,key,s,'CSV отправлен с выбранными фильтрами.',[('Вернуться к отчёту','full','')])
    if op=='rulekind':
        s['rule_kind']=value;s['rule_base']=[];s['rule_target']=[];s['input']='rule_name'
        return await show(message,key,s,'Название общего правила сети (до 60 символов). Совпадающее имя будет заменено только после подтверждения.',[])
    if op=='rulepick':
        row=s['rule_candidates'][int(value)];s['rule_'+s['rule_side']]=[row['product_key']]
        if s['rule_side']=='base':
            s['rule_side']='target';s['input']='rule_search'
            return await show(message,key,s,'Теперь напишите название дополнительного товара / товара-замены.',[])
        s.pop('input',None)
        return await show(message,key,s,f"Сохранить правило «{s['rule_name']}»?\nОсновная группа: {', '.join(s['rule_base'])}\nЦелевая группа: {', '.join(s['rule_target'])}\nЭто общее правило сети. Совпадающее имя заменится.",[('✅ Сохранить правило','rulesave','')])
    if op=='rulesave':
        from app.services.opportunity_rules import save as save_rule
        await save_rule(actor(user,message),s['rule_kind'],s['rule_name'],s['rule_base'],s['rule_target'])
        return await rule_menu(message,key,s)
    raise ValueError('Неизвестная кнопка. Откройте главное меню.')


@router.message(Command('start','menu'))
@router.message(F.text=='☰ Меню')
async def open_menu(message):
    if not allowed(message.from_user): return await message.answer('Доступ не разрешён.')
    key=session(message.from_user,message)
    async with serial(key):
        await message.answer('Меню доступно кнопкой внизу. Свободные вопросы тоже работают.',
            reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text='☰ Меню')]],resize_keyboard=True))
        await home(message,key,{})


def valid_callback(state,data):
    parts=data.split(':',3)
    return len(parts)==4 and parts[0]=='ui' and parts[1]==state.get('nonce') and parts[2:] in state.get('actions',[])


@router.callback_query(F.data.startswith('ui:'))
async def click(callback):
    if not allowed(callback.from_user) or not callback.message or not hasattr(callback.message,'answer'):
        return await callback.answer('Доступ не разрешён.',show_alert=True)
    key=session(callback.from_user,callback.message)
    async with serial(key):
        s=await load(key)
        if not valid_callback(s,callback.data): return await callback.answer('Это меню устарело или открыто другим пользователем. Нажмите «☰ Меню».',show_alert=True)
        await callback.answer()
        _,_,op,value=callback.data.split(':',3)
        # Consume the old keyboard before executing a potentially slow operation.
        s['nonce']=uuid4().hex[:10];await save(key,s)
        try: await action(callback.message,key,s,callback.from_user,op,value)
        except ValueError as exc:
            await show(callback.message,key,s,str(exc),[])
        except Exception:
            logger.exception('Button operation failed')
            await show(callback.message,key,s,'Не удалось выполнить действие. Проверьте состояние через «Данные» или повторите позже.',[])


class MenuInput(BaseFilter):
    async def __call__(self,message):
        if not allowed(message.from_user) or not message.text or message.text.startswith('/') or message.text=='☰ Меню': return False
        return bool((await load(session(message.from_user,message))).get('input'))


@router.message(MenuInput())
async def input_text(message):
    key=session(message.from_user,message)
    async with serial(key):
        s=await load(key);field=s.get('input');text=message.text.strip()
        try:
            if field=='buyer_profile':
                from app.bot.loyalty_menu import buyer_text
                from app.services.buyer_report import report as buyer_report
                followups.require_actor(actor(message.from_user,message))
                data=await buyer_report(text)
                if data['status']=='OK':s.pop('input',None)
                return await show(message,key,s,buyer_text(data),[])
            if field=='action_note':
                if not text or len(text)>500: raise ValueError('Описание — от 1 до 500 символов.')
                s['action_note']=text;return await draft_confirmation(message,key,s)
            if field=='rule_name':
                if not text or len(text)>60: raise ValueError('Название — от 1 до 60 символов.')
                s['rule_name']=text;s['rule_side']='base';s['input']='rule_search'
                return await show(message,key,s,'Напишите название основного товара.',[])
            if field=='rule_search':
                from app.services.opportunity_rules import search
                found=await search(text);s['rule_candidates']=found['rows']
                return await show(message,key,s,'Выберите точный товар. Если не найден — уточните название сообщением.\n'+('Показаны первые 30 совпадений.' if found['truncated'] else ''),[(r['name'][:32]+' · '+r['product_key'],'rulepick',str(i)) for i,r in enumerate(found['rows'])])
            if field=='time':
                await followups.configure(actor(message.from_user,message),'time',text);s.pop('input',None)
                return await settings(message,key,s,message.from_user)
            if field=='days':
                if not text.isdecimal() or not 1<=int(text)<=90: raise ValueError('Введите число дней от 1 до 90.')
                s['days']=int(text);return await draft_confirmation(message,key,s)
            if field=='query':
                if not text or len(text)>200: raise ValueError('Название должно содержать от 1 до 200 символов.')
                s['query']=text;return await periods(message,key,s)
            if field=='dates':
                parts=text.split()
                if len(parts)!=2: raise ValueError('Формат: 2026-10-01 2026-10-31')
                period_reports.period(*parts)
                s['start'],s['end']=parts;s['offset']=0;s.pop('input',None)
                return await result(message,key,s)
            await home(message,key,s)
        except ValueError as exc: await show(message,key,s,str(exc),[])
        except Exception:
            logger.exception('Menu input failed');await show(message,key,s,'Не удалось выполнить действие. Вернитесь назад и повторите.',[])


async def rule_menu(message,key,s):
    from app.services.opportunity_rules import load
    data=await load();s.pop('input',None);s['page']='rules'
    text='Правила по стабильным ID товаров\n'+'\n'.join(('Допродажа' if k=='crosssell' else 'Замещение')+': '+r['id'] for k,rows in data.items() for r in rows)
    await show(message,key,s,text,[('➕ Допродажа','rulekind','crosssell'),('➕ Возможное замещение','rulekind','substitution')])
