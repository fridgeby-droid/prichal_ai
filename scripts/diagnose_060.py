"""Read-only deployment smoke test. No external requests or customer details."""
import argparse
import asyncio
import json
from time import monotonic
from app.db.database import init_db,close_db
from app.services import insights,market,period_reports,board
from app.version import APP_VERSION

async def check(args):
    stage='database'
    started=monotonic()
    try:
        await init_db(False)
        a,b=period_reports.period(args.start,args.end)
        pid=await period_reports.point_filter(args.point)
        for stage in ('factors','hours','draft','team','book'):
            if stage=='hours':
                doc=await market.run(stage,a,b,pid,weekday=4)
                data=dict(hours=len(doc['rows']))
            elif stage=='draft':
                doc=await market.run(stage,a,b,pid)
                data=dict(liters=doc['liters'],skus=len(doc['rows']),status=doc['status'])
            else:
                doc=await insights.report(stage,args.start,args.end,args.point)
                if stage=='book':
                    if not doc.get('tables'):raise ValueError('Empty export')
                    data=dict(sheets=len(doc['tables']),bytes=len(board.workbook(doc)))
                elif stage=='factors':data=doc['data']
                else:data=dict(groups=doc['data'].get('total'),status=doc['data'].get('status'))
            print(json.dumps(dict(version=APP_VERSION,stage=stage,result=data,seconds=round(monotonic()-started,1)),
                             ensure_ascii=False,default=str),flush=True)
            if stage=='factors' and not data.get('calendar_bridge'):return 1
    except Exception as e:
        print(json.dumps(dict(stage=stage,error=type(e).__name__,sqlstate=getattr(e,'sqlstate',None))))
        return 1
    finally:
        await close_db()
    return 0

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--point',default='5635')
    parser.add_argument('--start',default='2026-11-01')
    parser.add_argument('--end',default='2026-11-30')
    raise SystemExit(asyncio.run(check(parser.parse_args())))

