from datetime import timedelta
from calendar import monthrange
from decimal import Decimal as D

DAY=timedelta(days=1)

def baseline(a,b,closed=None):
    if a.day==1 and b.month==a.month and b.year==a.year and ((b+DAY).day==1 or b==closed):
        last=a-DAY
        if (b+DAY).day!=1:
            last=last.replace(day=min(last.day,b.day))
        return last.replace(day=1),last
    return a-(b-a+DAY),a-DAY


def bridge(old,new,n0,n1,d0,d1):
    if min(n0,n1,d0,d1)<=0:return None
    old,new=D(old),D(new)
    normalized=old*d1/d0
    repriced=old*n1/n0
    delta=round(new-old,2)
    days=round(normalized-old,2)
    traffic=round(repriced-normalized,2)
    average=delta-days-traffic
    if abs(average-(new-repriced))>D('.015'):raise ArithmeticError('Ошибка проверки факторов')
    return dict(days=days,checks_per_day=traffic,average_check=average,delta=delta,
                before_days=d0,after_days=d1,verified=days+traffic+average==delta,
                method='Дни → чеки в день → средний чек. Округление до копеек отнесено к последнему фактору.')

