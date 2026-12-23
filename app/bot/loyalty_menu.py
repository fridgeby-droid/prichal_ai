"""Private Telegram summaries. Detailed filters and CSV are also available through the agent."""
from app.services import loyalty_insights as li

LABELS={'efficiency':'💳 Эффективность карт','rfm':'👥 Сегменты RFM','profile':'👤 Карточка покупателя',
        'churn':'📉 Отток регулярных','comebacks':'↩️ Вернувшиеся','signals':'🔎 Проверить операции'}


def fmt(x,suffix=''):
    return '—' if x is None else f'{x:,.2f}'.replace(',',' ').replace('.',',')+suffix


def render(data):
    view=data['view']
    lines=[LABELS[view]+' · сеть без РЦ']
    if view in ('churn','rfm'):
        lines.append('На '+data['date_to'])
    else:
        lines.append(data['date_from']+' — '+data['date_to'])
    if data['status']!='OK':
        return '\n'.join(lines+['Нет записей для расчёта.'])
    if view=='efficiency':
        r=data['summary']
        for label,k in [('С картой','with_card'),('Без карты','without_card'),('Не определено','unknown')]:
            g=r[k]
            lines.append(f"{label} · {g['purchases']} покупок · {fmt(g['share_pct'],'%')} · СЧ {fmt(g['average'],' ₽')}")
        lines.extend([f"К начислению · {fmt(r['inc'])} балл.",
                      f"Списано · {fmt(r['spent'])} балл.",
                      f"Доля списаний в выручке · {fmt(r['spent_pct_revenue'],'%')}",
                      f"Списано к начислениям · {fmt(r['spent_pct_to_accrue'],'%')}"])
        if r['unconfirmed']:lines.append(f"Без подтверждённого ответа · {r['unconfirmed']}")
    elif view=='rfm':
        lines.extend(f"{k} · {data['segments'].get(k,0)}" for k in li.SEGMENTS)
        lines.append('Частота и сумма за 90 дней')
    elif view=='signals':
        lines.append(f"Проверено покупок по персональным картам · {data['checked']} из {data['purchases']}")
        lines.append(f"Сигналов для проверки · {data['total']}")
        for r in data['rows']:
            a,b=r['first'],r['last']
            def ref(x):
                return f"{str(x['store'])[:24]} №{str(x['number'] or x['sale_id'])[:16]} {x['time']:%d.%m %H:%M}"
            lines.append(f"{r['reason']} · {ref(a)} → {ref(b)}")
    else:
        label='Покупки за предыдущие 90 дней' if view=='churn' else 'Первые покупки после перерыва'
        lines.extend([f"Клиентов · {data['total']}",label+' · '+fmt(data['amount'],' ₽')])
        lines.extend(f"{r['store']} · {r['customers']} чел. · {fmt(r['amount'],' ₽')}" for r in data['stores'])
    return '\n'.join(lines)


def buyer_text(data):
    if data['status']=='CLARIFY':
        return 'Уточните покупателя, например id:123\n'+'\n'.join(f"{r['name']} · id:{r['customer_id']}" for r in data['candidates'])
    if data['status']!='OK':return 'Покупки не найдены. Уточните ФИО или ID.'
    a=data['activity']
    s=data['summary']
    b=data['bonuses']
    lines=[f"Покупатель {data['customer_id']} · вся история",f"Покупок {s['purchases']} · {fmt(s['amount'],' ₽')} · СЧ {fmt(s['average'],' ₽')}",
           f"Дней посещения {s['visit_days']} · последний визит {s['last'] or '—'}",
           f"К начислению {fmt(b['bonus_to_accrue'])} · списано {fmt(b['spent'])}"]
    if a['popular_hours']:lines.append('Частые часы · '+', '.join(f"{x['hour']:02d}:00" for x in a['popular_hours']))
    if a['expected_visit']:
        lines.append(f"Ориентир по визиту · {a['expected_visit']} · задержка {a['overdue_days']} дн.")
    lines.append('Магазины · '+', '.join(str(r['store']) for r in data['stores'][:3] if r['purchases']))
    lines.append('Товары по сумме · '+', '.join(str(r['name'])[:50] for r in data['rows'][:5] if r['purchases']))
    lines.extend(f"{r['month']} · {r['visits']} дн. · {fmt(r['amount'],' ₽')} · СЧ {fmt(r['average'],' ₽')}" for r in a['months'][-6:])
    return '\n'.join(lines)
