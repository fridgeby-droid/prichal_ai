"""Run the letter export stages in memory without sending files or printing buyer data."""
import argparse
import asyncio
import json
import os
import time
from io import BytesIO
from zoneinfo import ZoneInfo

from app.db import database as db
from app.version import APP_VERSION


async def check(start,end):
    result=dict(version=APP_VERSION,status='FAILED',stage='imports',matching_sales=0,lines=0)
    started=time.monotonic()
    try:
        from app.services import letter_ledger as ledger
        result['stage']='excel_import'
        import openpyxl
        result['openpyxl']=openpyxl.__version__
        result['stage']='period'
        first,last=ledger.dates(start,end)
        zone=ZoneInfo(ledger.get_settings().business_tz)
        path=os.getenv('SERIAL_ITEM_PATH','SerialNumbers').strip()
        result['serial_field_configured']=bool(path)
        result['stage']='connection'
        await db.init_db(prepare_schema=False)
        lines=[]
        async with db.pool().acquire() as conn:
            async with conn.transaction(readonly=True):
                await conn.execute("SET LOCAL lock_timeout='5s'")
                result['stage']='sales_read'
                async for row in conn.cursor(ledger.SQL,first,last,None,prefetch=50):
                    result['matching_sales']+=1
                    result['stage']='sale_tree'
                    result['point_id']=str(row['point_id'])
                    result['sale_id']=str(row['sale_id'])
                    for line in ledger.movements(row,path):
                        line['time']=row['sale_datetime'].astimezone(zone).replace(tzinfo=None) if row['sale_datetime'] else None
                        lines.append(line)
                    result['lines']=len(lines)
                    result.pop('point_id')
                    result.pop('sale_id')
                    result['stage']='sales_read'
        result['read_seconds']=round(time.monotonic()-started,2)
        if not lines:
            result.update(status='NO_LOCAL_RECORDS',stage='done')
            return result
        result['stage']='workbook'
        data,_=await asyncio.to_thread(ledger.workbook,lines,first,last,'Сеть без РЦ')
        result['bytes']=len(data)
        if len(data)>45*1024*1024:
            result['status']='FILE_TOO_LARGE'
            return result
        result['stage']='validate_xlsx'
        book=openpyxl.load_workbook(BytesIO(data),read_only=True)
        try:
            for sheet in ('Покупатели','Движение','Комплекты'):
                for _ in book[sheet].values:
                    pass
        finally:
            book.close()
        result.update(status='XLSX_OK',stage='done')
    except Exception as exc:
        result['error_type']=type(exc).__name__
        result['sqlstate']=getattr(exc,'sqlstate',None)
        for code in ('SALE_TREE_CONFLICT','SALE_TREE_INVALID','Слишком много номеров'):
            if str(exc).startswith(code):
                result['reason']=code
        if isinstance(exc,ModuleNotFoundError):
            result['missing_module']=exc.name
        import traceback
        frame=traceback.extract_tb(exc.__traceback__)[-1]
        result['location']=f'{os.path.basename(frame.filename)}:{frame.lineno}'
    finally:
        await db.close_db()
        result['seconds']=round(time.monotonic()-started,2)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('start',nargs='?',default='2026-12-01')
    parser.add_argument('end',nargs='?',default='2026-12-22')
    args=parser.parse_args()
    report=asyncio.run(check(args.start,args.end))
    print(json.dumps(report,indent=2,ensure_ascii=False))
    raise SystemExit(int(report['status']!='XLSX_OK'))
