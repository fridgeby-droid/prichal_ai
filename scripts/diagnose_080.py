"""Health + all local reports. No external API or database writes."""
import argparse
import asyncio
import gc
import json
from datetime import date
from pathlib import Path
from time import monotonic
from traceback import extract_tb

from app.services.report_catalog import TITLES
from app.version import APP_VERSION

# Known historical windows. This is a reproducible test, not a live forecast.
NETWORK={'sets','letters_rank','action','bonus','cohort','rfm','habits','vip','forecast','review','cadence','signals','upsell'}


def options(view,args):
    opts=dict(view=view,start='2026-11-01',end='2026-11-30',point='' if view in NETWORK else '5635')
    if view in ('abc','finance','forecast'):opts['start']='2026-09-01'
    if view in ('sets','letters_rank','action'):opts.update(start='2026-12-01',end='2026-12-24')
    if view=='cohort':opts.update(start='2026-09-01',end='2026-09-30')
    if view=='vip':opts.update(previous_from='2026-09-01',previous_to='2026-10-31',end='2026-12-24',minimum=5)
    if view=='forecast':opts['observe_to']='2026-12-24'
    if view=='pairs':opts['source']=args.product
    if args.start:
        opts.update(start=args.start,end=args.end)
        for key in ('previous_from','previous_to','observe_to'):opts.pop(key,None)
    if args.point is not None:opts['point']='' if args.point=='network' else args.point
    if args.previous_from and view in ('vip','migration','switches','review'):
        opts.update(previous_from=args.previous_from,previous_to=args.previous_to)
    if args.observe_to and view in ('forecast','action','bonus','cohort'):opts['observe_to']=args.observe_to
    return opts


def emit(**values):
    print(json.dumps(dict(version=APP_VERSION,**values),default=str,ensure_ascii=False),flush=True)


def failure(exc):
    f=extract_tb(exc.__traceback__)[-1]
    return dict(status='ERROR',error=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None),
                location=f'{Path(f.filename).name}:{f.lineno}')


async def report(opts):
    from app.services import briefs, board
    doc=await briefs.build(**opts)
    if doc.get('view')!=opts['view']:raise ArithmeticError('Report mismatch')
    blob=await asyncio.to_thread(board.workbook,doc)
    return dict(status='REVIEW' if doc.get('warning') else 'OK',
                rows={t['title']:len(t['rows']) for t in doc['tables']},xlsx_bytes=len(blob),
                warning=doc.get('warning'))


async def health(args):
    from app.services import daily_reconcile, source_health
    a=date.fromisoformat(args.start or '2026-11-01')
    b=date.fromisoformat(args.end or '2026-11-30')
    data=await source_health.audit(a,b)
    info=await daily_reconcile.inspect()
    status=await source_health.snapshot()
    review=bool(status['warnings'] or info['review'] or info['missing_load'] or info.get('pending_reconcile') or data['store_dates_without_records']
                or data['records_before_opening'] or any(data['potential_duplicates'].values())
                or not data['payment_balanced'] or not data['payment_totals']['network']['checks'])
    return dict(status='REVIEW' if review else 'OK',local=data,automatic=status,
                quality={k:info.get(k) for k in ('closed_through','missing_load','pending_reconcile','review')})


async def run(args):
    started=monotonic()
    errors=[]
    passed=[]
    review=[]
    stages=['health'] if not args.views else []
    if not args.health_only:stages+=args.views or list(TITLES)
    # CLI help is available on an unpacked build with no production credentials.
    # Never print settings validation errors verbatim, as they may contain inputs.
    try:
        from app.db.database import init_db,close_db
        from app.services import source_health
    except Exception as exc:
        emit(stage='configuration',**failure(exc))
        return 1
    try:
        try:await init_db(False)
        except Exception as exc:
            emit(stage='db',**failure(exc))
            return 1
        for stage in dict.fromkeys(stages):
            before=monotonic()
            opts={}
            try:
                if stage=='health':
                    result=await health(args)
                else:
                    opts=options(stage,args)
                    result=await report(opts)
                (passed if result['status']=='OK' else review).append(stage)
            except Exception as exc:
                errors.append(stage)
                result=failure(exc)
            emit(stage=stage,parameters={k:v for k,v in opts.items() if k not in ('view','source')},
                 seconds=round(monotonic()-before,2),memory_mib=source_health.memory(),**result)
            gc.collect()
    finally:await close_db()
    emit(stage='summary',status='ERROR' if errors else 'REVIEW' if review else 'OK',
         reports_ok=sum(x!='health' for x in passed),reports_checked=len(set(stages)-{'health'}),
         review=review,errors=errors,seconds=round(monotonic()-started,2),saby_requests_made=0)
    return int(bool(errors))


def parse(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument('--all',action='store_true',help='Все отчёты и состояние источников (по умолчанию)')
    mode.add_argument('--views',nargs='+',choices=list(TITLES))
    mode.add_argument('--health-only',action='store_true')
    p.add_argument('--point',help='ID магазина или network для конкретных отчётов')
    p.add_argument('--product',default='Сливочный эль')
    for key in ['start','end','previous-from','previous-to','observe-to']:p.add_argument('--'+key)
    args=p.parse_args(argv)
    if bool(args.start)!=bool(args.end) or bool(args.previous_from)!=bool(args.previous_to):
        p.error('Нужны обе границы периода.')
    if not args.views and (args.point is not None or args.previous_from or args.observe_to or args.start and not args.health_only):
        p.error('Для изменения параметров отчётов укажите --views.')
    return args


if __name__=='__main__':
    raise SystemExit(asyncio.run(run(parse())))
