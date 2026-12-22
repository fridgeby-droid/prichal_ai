"""Read-only cross-tabulation by business date, retail point and shift."""
from app.db.database import pool
from app.services import detail_reports as detail, purchase_loyalty as bonus
from app.services.period_reports import period, point_filter
from app.services.check_amounts import parameters

DIMENSIONS = {'total','day','store','shift','day_store','day_shift','store_shift','day_store_shift'}
PRODUCTS = ('quantities','modifiers')
KINDS = ('payments','purchases','loyalty','customers',*PRODUCTS)
ALIASES = {'sales':'payments','returns':'payments','check_amounts':'purchases','purchase_loyalty':'loyalty','summary':'payments',
           'averages':'payments','trend':'payments','daynight':'payments','products':'quantities'}


def previous(state):
    saved=(state or {}).get('last_report') or {}
    args=saved.get('arguments',{})
    kind=ALIASES.get(args.get('kind'),args.get('kind'))
    if kind not in KINDS or not args.get('start') or not args.get('end'):
        raise ValueError('Уточните показатель и даты для новой разбивки.')
    return dict({k:args[k] for k in ('start','end','point_id','seller_id','shift','query','match',
                                     'amount','comparison','loyalty','operation') if k in args},kind=kind)


def add(bucket,kind,row,loyalty,operation):
    if kind=='payments':
        for k in ('checks','return_checks','revenue','returns','fallback'):
            bucket[k]=bucket.get(k,0)+row[k]
        return
    if kind in PRODUCTS:
        bucket.update(name=row['name'],product_key=row['product_key'],unit=row['unit'])
        for k in ('quantity','return_quantity','revenue','return_revenue','purchases'):
            old=bucket.get(k,0)
            bucket[k]=None if old is None or row[k] is None else old+row[k]
        return
    card,inc,dec=row['classification']
    bucket['in_scope']=bucket.get('in_scope',0)+1
    selected=bucket.setdefault('selected',bonus.empty())
    if loyalty!='all' and card!=loyalty:
        return
    if operation=='accrual' and (inc is None or inc<=0):
        return
    if operation=='debit' and (dec is None or dec<=0):
        return
    bonus.add(selected,row,inc,dec)
    if row['customer_id'] is not None:
        bucket.setdefault('customers',set()).add(row['customer_id'])
        bucket.setdefault('visits',set()).add((row['customer_id'],row['business_date']))
    if kind=='loyalty':
        if row['customer_id'] is not None and not (row['status']=='OK' and row['fresh']):
            bucket['unconfirmed']=bucket.get('unconfirmed',0)+1
        bucket[card]=bucket.get(card,0)+1
        if inc and inc>0: bucket['accruals']=bucket.get('accruals',0)+1
        if dec and dec>0: bucket['debits']=bucket.get('debits',0)+1


def finish(bucket,kind):
    if kind=='payments':
        bucket['average']=bucket['revenue']/bucket['checks'] if bucket['checks'] else None
    elif kind not in PRODUCTS:
        for k in ('customers','visits'):
            bucket[k]=len(bucket.get(k,()))
        g=bucket.pop('selected')
        bucket.update(purchases=g['purchases'],amount=g['amount'],
                      average=g['amount']/g['known_amount_count'] if g['known_amount_count'] else None)
        if kind=='loyalty':
            for k in ('with_card','without_card','unknown','accruals','debits','unconfirmed'):
                bucket.setdefault(k,0)
            bucket.update(bonus_to_accrue=g['bonus_to_accrue'] if g['known_inc'] else None,
                          bonus_spent=g['bonus_spent'] if g['known_dec'] else None)
    return bucket


def accumulate(groups,totals,kind,axes,row,names,loyalty,operation):
    point=str(row['point_id'])
    fields={}
    if 'day' in axes: fields['day']=str(row['business_date'])
    if 'store' in axes: fields.update(point_id=point,store=names.get(point,point))
    if 'shift' in axes: fields['shift']=row.get('business_shift_type') or row.get('shift_type') or 'UNKNOWN'
    product=(row['product_key'],row['unit']) if kind in PRODUCTS else ()
    key=(*fields.values(),*product)
    add(groups.setdefault(key,fields),kind,row,loyalty,operation)
    add(totals.setdefault(product,{}),kind,row,loyalty,operation)


async def report(kind,start,end,point_id='',group_by='day_store',shift='',seller_id='',query='',
                 match='contains',amount='',comparison='gt',loyalty='all',operation='all',offset=0,export_all=False):
    first,last=period(start,end)
    if kind not in KINDS or group_by not in DIMENSIONS or offset<0:
        raise ValueError('Проверьте показатель, группировку и страницу.')
    if shift not in ('','DAY','NIGHT') or match not in ('contains','exact','id'):
        raise ValueError('Проверьте смену и поиск товара.')
    if query and kind not in PRODUCTS:
        raise ValueError('Фильтр товара доступен для товаров и модификаторов.')
    if amount and (kind in PRODUCTS or kind=='payments'):
        raise ValueError('Порог суммы применяется к покупкам.')
    if loyalty not in ('all','with_card','without_card','unknown') or operation not in ('all','accrual','debit'):
        raise ValueError('Неизвестный фильтр бонусов.')
    if kind!='loyalty' and (loyalty!='all' or operation!='all'):
        raise ValueError('Выберите бонусный отчёт для фильтра по карте или операции.')
    point=await point_filter(point_id)
    seller=detail.number(seller_id)
    args=(first,last,point,seller,shift or None)
    if kind=='payments':
        sql=detail.PAYMENTS
    elif kind=='quantities':
        sql=detail.item_query(match,split=True)
        args+= (query or None,)
    elif kind=='modifiers':
        sql=detail.MODIFIER_SALES
    else:
        value,op=parameters(amount or '0',comparison)
        args=(first,last,point,not bool(amount),value,seller,shift)
        sql=bonus.purchase_sql(op,with_bonuses=kind=='loyalty',ordered=False)
    groups,totals={},{}
    axes=group_by.split('_')
    async with pool().acquire() as conn:
        async with conn.transaction(isolation='repeatable_read',readonly=True):
            names={str(r['point_id']):r['name'] for r in await conn.fetch('SELECT point_id,name FROM retail_stores')}
            async for record in conn.cursor(sql,*args,prefetch=100):
                row=dict(record)
                if kind=='modifiers':
                    for r in detail.modifiers([row],query,match):
                        r.update(business_date=row['business_date'],business_shift_type=row['business_shift_type'])
                        accumulate(groups,totals,kind,axes,r,names,loyalty,operation)
                else:
                    if kind not in PRODUCTS and kind!='payments':
                        row['classification']=bonus.classify(row) if kind=='loyalty' else (None,None,None)
                    accumulate(groups,totals,kind,axes,row,names,loyalty,operation)
    ordered=sorted(groups,key=lambda key:tuple(str(x) for x in key))
    page=ordered if export_all else ordered[offset:offset+40]
    rows=[finish(groups[key],kind) for key in page]
    keys=list(totals) if export_all else list(dict.fromkeys((r['product_key'],r['unit']) for r in rows)) if kind in PRODUCTS else list(totals)
    return dict(kind=kind,group_by=group_by,date_from=start,date_to=end,point_id=point_id or None,
                shift=shift or 'ALL',seller_id=seller_id or None,rows=rows,
                totals=[finish(totals[k],kind) for k in keys],total_rows=len(groups),
                next_offset=offset+40 if not export_all and offset+40<len(groups) else None,
                status='OK' if groups else 'NO_LOCAL_RECORDS',complete_source=False)
