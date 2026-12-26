from app.services import insights as i
from app.services.control import ratio

def table(name,heads,rows):
    heads=heads.split('|') if isinstance(heads,str) else heads
    data=[list(r) for r in rows]
    if any(len(r)!=len(heads) for r in data):raise ArithmeticError(name)
    return dict(title=name,headers=heads,rows=data)

def pct(x,n):return ratio(x,n,100)
def amount(v):return sum(x.amount for x in v)
def days(v):return len({x.day for x in v})
def clients(v):return i.group((x for x in v if x.customer is not None),lambda x:x.customer)
def gap(v):
    n=days(v)
    if n>1:return ratio((max(x.day for x in v)-min(x.day for x in v)).days,n-1)
def choices(c,n=3):return ', '.join(str(k) for k in sorted(c,key=lambda k:(-c[k],str(k)))[:n])
