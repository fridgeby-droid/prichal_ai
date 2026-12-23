'use strict';
const el=id=>document.getElementById(id);
const tg=window.Telegram?.WebApp;
const names={owner:'Владелец',full:'Полный доступ',reader:'Наблюдатель',manager:'Управляющий',director:'Директор',revoked:'Доступ закрыт'};
let state,busy=false;
async function api(action,payload={}){
  if(!tg?.initData)throw Error('Откройте настройки кнопкой в личном чате с ботом.');
  const res=await fetch('/miniapp/api/'+action,{method:'POST',headers:{Authorization:'tma '+tg.initData,'Content-Type':'application/json'},body:JSON.stringify(payload)});
  const data=await res.json();
  if(!res.ok)throw Error(typeof data.detail==='string'?data.detail:'Не удалось выполнить запрос.');
  return data;
}
async function run(fn){
  if(busy)return;
  busy=true;
  el('status').textContent='Подождите…';
  try{el('status').textContent=await fn()||'';}
  catch(e){el('status').textContent=e.message;}
  finally{busy=false;}
}
function checks(id,labels,values,locked=false){
  el(id).replaceChildren();
  for(const [key,name] of Object.entries(labels)){
    const row=document.createElement('label'),box=document.createElement('input');
    row.className='row';box.type='checkbox';box.value=key;box.checked=values.includes(key);box.disabled=locked;
    row.append(name,box);el(id).append(row);
  }
}
function selected(id){return Array.from(el(id).querySelectorAll('input:checked'),x=>x.value);}
function rights(role,values=state.roles[role]){
  el('hint').textContent=role==='full'?'Все команды, AI, персональные данные, расчёт зарплат и изменение данных. Управление доступом остаётся у владельца.':'Доступ к утреннему отчёту по всей сети и отдельным магазинам. Выберите дополнительные блоки. Остальные команды закрыты.';
  checks('rights',state.blocks,values,role==='full');
}
function edit(m){
  el('uid').value=m?.id||'';el('uid').readOnly=!!m;
  const role=m && m.role!=='revoked'?m.role:'reader';
  el('roles').value=role;rights(role,m?.role===role?m.rights:state.roles[role]);
  el('revoke').hidden=!m||m.role==='revoked';
}
function render(s){
  state=s;const p=s.prefs,active=Object.keys(p).filter(k=>p[k]===true);
  el('role').textContent=names[s.policy.role];
  el('tabs').hidden=!s.views;
  el('people').hidden=s.policy.role!=='owner';
  if(s.views)setupDesk(s);
  if(!s.views || !currentTab)show('daily');
  checks('toggles',{enabled:'Все уведомления',morning:'Утренний отчёт',detail:'Подробный формат'},active);
  checks('comparisons',{week:'Неделю назад',month_day:'То же число прошлого месяца',four:'Среднее за 4 таких дня недели'},active);
  el('point').replaceChildren(new Option('Сеть без РЦ',''),...s.stores.map(r=>new Option(r.name,r.id)));
  el('point').value=p.point;
  el('time').value=p.time;el('threshold').value=p.threshold;
  el('limit').hidden=!s.policy.rights.includes('alerts');
  checks('blocks',Object.fromEntries(s.policy.rights.map(k=>[k,s.blocks[k]])),p.blocks);
  if(s.policy.role!=='owner')return;
  el('roles').replaceChildren(...Object.keys(s.roles).filter(k=>k!=='revoked').map(k=>new Option(names[k],k)));
  el('list').replaceChildren();
  for(const m of s.members){
    const b=document.createElement('button');b.textContent=m.id+' · '+names[m.role];
    b.onclick=()=>{edit(m);el('editor').scrollIntoView();};el('list').append(b);
  }
  edit();
}
let currentTab,offset=0;
const pages={daily:'settings',people:'admin',jobs:'tasks',overview:'dashboard',routine:'schedule'};
function show(key){
  currentTab=key;
  for(const [button,panel] of Object.entries(pages)){
    el(panel).hidden=button!==key;el(button).classList.toggle('active',button===key);
  }
  el('heading').textContent=el(key).textContent;
}
for(const key of Object.keys(pages))el(key).onclick=()=>{
  if(busy)return;
  show(key);
  if(key==='jobs')tasks();
  if(key==='overview'&&!el('sections').childElementCount)query(0);
};
el('new').onclick=()=>{edit();el('uid').focus();};
el('roles').onchange=e=>rights(e.target.value);
el('settings').onsubmit=e=>{
  e.preventDefault();const p={...state.prefs,time:el('time').value,point:el('point').value,threshold:Number(el('threshold').value),blocks:selected('blocks')};
  for(const id of ['toggles','comparisons'])for(const box of el(id).querySelectorAll('input'))p[box.value]=box.checked;
  run(async()=>{render(await api('save',p));el('sample').hidden=true;return 'Настройки сохранены';});
};
el('preview').onclick=()=>run(async()=>{el('report').textContent=(await api('preview')).text;el('sample').hidden=false;el('sample').scrollIntoView();});
function grant(role){
  const uid=el('uid').value;
  if(!window.confirm(names[role]+' · Telegram ID '+uid+'?'))return;
  run(async()=>{render(await api('access',{uid,role,rights:selected('rights')}));return 'Доступ обновлён';});
}
el('grant').onsubmit=e=>{e.preventDefault();grant(el('roles').value);};
el('revoke').onclick=()=>grant('revoked');
tg?.ready();tg?.expand();
run(async()=>render(await api('state')));

function node(tag,text){
  const n=document.createElement(tag);n.textContent=text;return n;
}
function setupDesk(s){
  const view=el('view').value,point=el('location').value;
  el('view').replaceChildren(...Object.entries(s.views).map(([k,v])=>new Option(v,k)));
  el('view').value=view||'home';
  el('location').replaceChildren(new Option('Сеть без РЦ',''),...s.stores.map(r=>new Option(r.name,r.id)));
  el('location').value=el('from').value?point:s.prefs.point;
  el('from').max=el('until').max=s.today;
  if(!el('from').value)el('from').value=el('until').value=s.day;
  el('scope').textContent=(s.prefs.enabled?'Уведомления включены':'Уведомления выключены в утреннем отчёте')+' · '+(s.stores.find(x=>x.id===s.prefs.point)?.name||'Сеть без РЦ');
  for(const [id,labels] of [['times',s.reports],['limits',s.rules]]){
    const target=el(id);target.replaceChildren();
    for(const [key,name] of Object.entries(labels)){
      const time=id==='times',row=node('div',''),label=node('label',''),box=node('input',''),value=node('input','');
      row.className='setting';box.type='checkbox';box.checked=!!s.routines[id][key];
      label.append(box,time?name:name[0]);value.type=time?'time':'number';
      if(!time){value.min=1;value.max=key==='empty'?30:key==='returns'?1000:100;}
      else if(key==='evening')value.min='12:00';
      value.value=s.routines[id][key]??(time?(key==='evening'?'21:00':'10:00'):name[1]);
      value.required=true;value.disabled=!box.checked;box.onchange=()=>value.disabled=!box.checked;
      value.name=key;value.setAttribute('aria-label',time?name:name[0]);
      row.append(label,value);target.append(row);
    }
  }
}
el('schedule').onsubmit=e=>{
  e.preventDefault();const cfg={times:{},limits:{}};
  for(const id of Object.keys(cfg))for(const n of el(id).querySelectorAll('[name]'))
    cfg[id][n.name]=n.disabled?null:id==='times'?n.value:Number(n.value);
  if(cfg.times.watch&&!Object.values(cfg.limits).some(Boolean)){
    el('status').textContent='Выберите хотя бы один порог.';return;
  }
  run(async()=>{render(await api('schedule',cfg));return state.prefs.enabled?'Расписание сохранено':'Сохранено. Включите все уведомления в утреннем отчёте.';});
};
function query(next){
  run(async()=>{
    const view=el('view').value,seller=view==='sellers'?el('seller').value:'';
    const target=el('sections');target.replaceChildren();el('more').hidden=true;
    const d=await api('desk',{view,point_id:el('location').value,start:el('from').value,
      end:el('until').value,seller_id:seller,offset:next});
    offset=next;
    for(const part of [d.title,...d.sections]){
      const article=node('article','');
      part.split('\n').forEach((v,i)=>article.append(node(i?'div':'strong',v)));
      target.append(article);
    }
    el('more').hidden=!d.has_more;
    target.scrollIntoView();
  });
}
el('filters').oninput=()=>{
  el('sellerRow').hidden=el('view').value!=='sellers';
  el('sections').replaceChildren();el('more').hidden=true;
};
el('filters').onsubmit=e=>{e.preventDefault();query(0);};
el('more').onclick=()=>query(offset+(el('view').value==='sellers'?20:10));
function tasks(op='list',id=''){
  run(async()=>{
    const result=await api('task',{op,id}),target=el('tasks');
    target.replaceChildren();
    const status={PENDING:'Запланировано',WAITING:'Ожидание данных',PROCESSING:'Проверяем',PAUSED:'На паузе',DONE:'Готово',CANCELLED:'Отменено',SENDING:'Отправляем',DELIVERY_UNKNOWN:'Доставка не подтверждена'};
    if(!result.tasks.length)target.append(node('section','Поручений нет. Попросите бота проверить показатель через неделю.'));
    for(const t of result.tasks){
      const section=node('section','');
      section.append(node('h2',t.store+' · '+t.metric),node('p',t.end+' · '+status[t.status]));
      if(t.note)section.append(node('p',t.note));
      if(t.result)section.append(node('div',t.result));
      if(['PENDING','WAITING','PAUSED'].includes(t.status)){
        const paused=t.status==='PAUSED',toggle=node('button',paused?'Продолжить':'Пауза'),cancel=node('button','Отменить');
        toggle.onclick=()=>tasks(paused?'resume':'pause',t.id);cancel.className='danger';
        cancel.onclick=()=>{if(confirm('Отменить поручение?'))tasks('cancel',t.id);};
        section.append(toggle,cancel);
      }
      target.append(section);
    }
  });
}

