"""Local read-only verification of v0.7 reports. No Telegram, OpenAI or Saby calls."""
import argparse
import asyncio
from io import BytesIO
import json
from openpyxl import load_workbook
from app.db.database import init_db,close_db
from app.services import board,briefs
from app.version import APP_VERSION

async def check_view(args,stage):
    doc=await briefs.build(stage,args.start,args.end,args.point,source=args.product)
    binary=await asyncio.to_thread(board.workbook,doc)
    wb=load_workbook(BytesIO(binary),read_only=True)
    try:
        counts={t['title']:len(t['rows']) for t in doc['tables']}
        if any(wb[k].max_row!=n+2 for k,n in counts.items()):raise ArithmeticError('Excel')
        print(json.dumps(dict(version=APP_VERSION,view=stage,rows=counts,status='OK'),ensure_ascii=False),flush=True)
    finally:wb.close()

async def run(args):
    stage='db'
    try:
        await init_db(False)
        failed=False
        for stage in args.views:
            try:
                await check_view(args,stage)
            except Exception as exc:
                failed=True
                import traceback
                from pathlib import Path
                frame=traceback.extract_tb(exc.__traceback__)[-1]
                print(json.dumps(dict(version=APP_VERSION,stage=stage,status='ERROR',
                    error=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None),
                    location=f'{Path(frame.filename).name}:{frame.lineno}')),flush=True)
        return int(failed)
    except Exception as exc:
        print(json.dumps(dict(version=APP_VERSION,stage=stage,status='ERROR',error=type(exc).__name__,sqlstate=getattr(exc,'sqlstate',None))))
        return 1
    finally:await close_db()

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--start',default='2026-11-01')
    parser.add_argument('--end',default='2026-11-30')
    parser.add_argument('--point',default='5635')
    parser.add_argument('--product',default='Сливочный эль')
    parser.add_argument('--views',nargs='+',choices=list(briefs.TITLES),default=['hours','finance','team','pairs','migration'])
    raise SystemExit(asyncio.run(run(parser.parse_args())))
