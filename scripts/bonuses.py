import argparse
import asyncio
import json
import logging
from datetime import date
from app.db.database import init_db,close_db
from app.services.bonus_load import load,report,plan
from app.services.safe_errors import error_details


async def run(args):
    stage='database_prepare' if args.action=='load' else 'database_connect'
    try:
        await init_db(prepare_schema=args.action=='load')
        stage='bonus_'+args.action
        if args.action in ('history','progress'):
            from app.services import bonus_history
            if args.action=='history':return await bonus_history.history(args.start,args.end,args.point_id)
            return await bonus_history.dashboard()
        if args.action=='plan': return await plan(args.start,args.end,args.point_id)
        if args.action=='report': return await report(args.start,args.end,args.point_id)
        if getattr(args,'changed_only',False):
            return await load(args.start,args.end,args.point_id,0 if args.all else args.limit,queue_mode='changed')
        return await load(args.start,args.end,args.point_id,0 if args.all else args.limit,args.refresh)
    except TimeoutError:
        return {'status':'FAILED','error_type':'TimeoutError','stage':stage}
    finally: await close_db()


def main():
    parser=argparse.ArgumentParser(description='Бонусы сохранённых продаж, без изменения Saby')
    parser.add_argument('action',choices=('load','report','plan','history','progress'))
    parser.add_argument('--start',type=date.fromisoformat)
    parser.add_argument('--end',type=date.fromisoformat)
    parser.add_argument('--point-id',type=int)
    parser.add_argument('--all',action='store_true',help='Вся локальная история без лимита пакета')
    parser.add_argument('--limit',type=int,default=100)
    parser.add_argument('--refresh',action='store_true',help='Повторно прочитать уже сохранённые наблюдения')
    parser.add_argument('--changed-only',action='store_true',help='Перепроверить только устаревшие успешные ответы за один день')
    args=parser.parse_args()
    if args.action=='progress' and any((args.start,args.end,args.point_id)):
        parser.error('progress показывает всю очередь. Для отдельных дат используйте history.')
    if args.changed_only and (args.action!='load' or args.refresh or not args.start or args.start!=args.end):
        parser.error('--changed-only требует load с одинаковыми --start и --end без --refresh')
    if args.limit<1: parser.error('limit должен быть положительным')
    if args.start and args.end and args.start>args.end: parser.error('Неверный период')
    if args.action=='report' and not (args.start and args.end): parser.error('Для отчёта нужны start и end')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    logging.getLogger('httpcore').setLevel(logging.WARNING)
    try: result=asyncio.run(run(args))
    except Exception as exc:
        print(json.dumps({'status':'FAILED',**error_details(exc)},ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
    if result.get('status') in ('STOPPED','PARTIAL_ERRORS','FAILED'): raise SystemExit(1)


if __name__=='__main__': main()
