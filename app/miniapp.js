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
  el('role').textContent=names[s.policy.role];el('settings').hidden=!el('admin').hidden;
  el('tabs').hidden=s.policy.role!=='owner';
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
function tab(admin){
  el('settings').hidden=admin;el('admin').hidden=!admin;el('daily').classList.toggle('active',!admin);el('people').classList.toggle('active',admin);
}
el('daily').onclick=()=>tab(false);el('people').onclick=()=>tab(true);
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
