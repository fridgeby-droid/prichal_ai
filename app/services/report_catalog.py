"""Report identifiers and labels, shared with the offline diagnostic CLI."""

GROWTH={
    'cadence':'Ритм визитов',
    'varieties':'Розлив и повторный спрос',
    'reach':'Ассортимент по точкам',
    'upsell':'Цель по допродажам',
    'peers':'Сопоставимые магазины',
    'pricing':'Фактические цены',
    'coaching':'Динамика продавцов',
    'signals':'Проверка операций',
}

TITLES=dict(rfm='Давность, частота и расходы',abc='ABC/XYZ',bonus='Бонусная программа',vip='Потерянные клиенты',migration='Миграция',
    cohort='Удержание',habits='Предпочтения',switches='Смена сортов',team='Рейтинг продавцов',
    forecast='Прогноз',action='Участие в акции',sets='Комплекты ПРИЧАЛ',letters_rank='Продажа букв',
    pairs='Совместные покупки',hours='По часам',finance='Оплаты',review='Управленческий обзор')
TITLES.update(GROWTH)
