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
  el('autoTasks').checked=!!s.auto_tasks;
  el('diagPanel').hidden=s.policy.role!=='owner';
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
const boardButton=document.createElement('button');
boardButton.id='boardTab';boardButton.textContent='Сводка и Excel';el('tabs').prepend(boardButton);
const pages={daily:'settings',people:'admin',jobs:'tasks',overview:'dashboard',routine:'schedule',bonusTab:'bonusPanel',boardTab:'boardView'};
function show(key){
  el('visual').hidden=el('workspace').hidden=true;
  for(const t of el('tabs').children)t.classList.remove('active');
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
  if(key==='bonusTab')bonusHistory();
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
  showTemplates(s.templates||[]);
  checks('weeklyParts',s.weekly_sections||{},s.routines.sections||Object.keys(s.weekly_sections||{}));
  choices('boardPoint','Сеть без РЦ');
  checks('boardStores',Object.fromEntries(s.stores.map(x=>[x.id,x.name])),[]);
  el('boardStart').value=s.day.slice(0,8)+'01';el('boardEnd').value=s.day;
  el('boardKind').onchange();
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
      if(!time){value.min=1;value.max=key==='empty'?30:key==='returns'?1000:key==='bonus_spike'?1000000:100;}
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
  cfg.sections=selected('weeklyParts');
  if(cfg.times.ceo&&!cfg.sections.length){el('status').textContent='Выберите разделы отчёта.';return;}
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


const bonusLabels={NOT_STARTED:'Ожидает запуска',SCANNING:'Проверка истории',WAITING_NEW:'Сначала новые покупки',
  COMPLETE:'Проверка завершена',REPAIRING:'Перепроверка ответов',DEFERRED:'Повтор отложен'};
function coverageText(c){
  if(!c||!c.eligible)return 'Нет проверенных покупок';
  return ['Актуально · '+c.current+' из '+c.eligible+' ('+c.coverage_pct.toLocaleString('ru-RU')+'%)',
    'Устаревшие ответы · '+c.changed,'Ожидают загрузки · '+c.missing,
    'Ошибки · '+c.errors,'Не поддерживаются · '+c.unsupported].join('\n');
}
function bonusHistory(payload={}){
  run(async()=>{
    const s=await api('bonus_history',payload);
    el('bonusStatus').textContent=!s.enabled?'Автопроверка отключена':s.paused?'На паузе':bonusLabels[s.status]||s.status;
    el('bonusBar').value=s.total.coverage_pct||0;
    el('bonusStats').textContent=[coverageText(s.total),'Проверено дней · '+s.checked_days+' из '+(s.checked_days+s.pending_days),
      'Восстановлено за всё время · '+s.saved,
      s.current_day?'Дата пакета · '+s.current_day:'',
      s.rate?'Скорость · '+s.rate.toLocaleString('ru-RU')+' в час':'',
      s.enabled&&!s.paused&&s.eta_hours!=null?'Осталось примерно '+Math.max(1,Math.round(s.eta_hours*60))+' мин':'',
      s.last_error?'Последняя ошибка · '+s.last_error:''].filter(Boolean).join('\n');
    el('bonusTime').textContent=s.updated?'По состоянию на '+new Date(s.updated).toLocaleString('ru-RU',{timeZone:'Asia/Yekaterinburg'})+' · Екатеринбург':'';
    const pause=el('bonusPause');pause.hidden=!s.enabled||state.policy.role!=='owner';
    pause.textContent=s.paused?'Продолжить восстановление':'Пауза после текущего пакета';
    pause.onclick=()=>{if(confirm(pause.textContent+' для всей сети?'))bonusHistory({paused:!s.paused});};
    const m=el('bonusMonth'),p=el('bonusStore'),old=m.value;
    m.replaceChildren(...Object.keys(s.months).sort().reverse().map(k=>new Option(k,k)));
    if(s.months[old])m.value=old;
    function details(){
      const month=s.months[m.value];
      el('bonusDetails').textContent=coverageText(p.value?month?.points[p.value]:month);
    }
    function shops(){
      const oldStore=p.value,ids=Object.keys(s.months[m.value]?.points||{});
      p.replaceChildren(new Option('Сеть без РЦ',''),...ids.map(id=>new Option(state.stores.find(t=>t.id===id)?.name||id,id)));
      if(ids.includes(oldStore))p.value=oldStore;
      details();
    }
    m.onchange=shops;p.onchange=details;shops();
  });
}
el('bonusRefresh').onclick=()=>bonusHistory();
setInterval(()=>{if(!document.hidden&&currentTab==='bonusTab'&&!busy)bonusHistory();},60000);


let entries,recordId='',chart;
const kinds={memory:'Память',goal:'Цели',report:'Мои отчёты'};
for(const [key,label] of Object.entries({visual:'Графики',...kinds})){
  const b=node('button',label);b.id=key==='visual'?'graphTab':key+'Tab';
  el('tabs').append(b);
  b.onclick=()=>{
    if(busy)return;
    for(const id of Object.values(pages))el(id).hidden=true;
    for(const t of el('tabs').children)t.classList.toggle('active',t===b);
    currentTab=key;el('heading').textContent=label;
    el('visual').hidden=el('workspace').hidden=true;
    run(async()=>{
      entries=await api('control');
      if(key==='visual'){el('visual').hidden=false;setupGraph();}
      else{el('workspace').hidden=false;listRecords();}
    });
  };
}
function choices(id,first){
  el(id).replaceChildren(new Option(first,''),...state.stores.map(s=>new Option(s.name,s.id)));
}
function metrics(id){
  el(id).replaceChildren(...Object.entries(entries.metrics).map(([k,v])=>new Option(v,k)));
}
function listRecords(){
  el('recordTitle').textContent=kinds[currentTab];el('records').replaceChildren();
  for(const entry of entries.items.filter(r=>r.kind===currentTab)){
    const b=node('button',(entry.enabled?'● ':'○ ')+entry.name);
    b.className='alt';b.onclick=()=>fillRecord(entry);el('records').append(b);
  }
  fillRecord({});
}
function fillRecord(r){
  recordId=r.id||'';el('recordText').textContent='';
  const memory=currentTab==='memory',goal=currentTab==='goal';
  el('nameLabel').textContent=memory?'Что запомнить':'Название';el('recordName').maxLength=memory?350:70;
  el('recordName').value=r.name||'';el('params').hidden=el('tryReport').hidden=memory;
  el('goalFields').hidden=!goal;el('customFields').hidden=goal;
  choices('recordPoint','Сеть без РЦ');el('recordPoint').value=r.point||'';
  el('recordSeller').value=r.seller||'';el('recordTime').value=r.time||'11:00';
  el('recordEnabled').checked=r.enabled??true;
  el('goalValue').required=goal;el('goalValue').value=r.target??'';
  metrics('goalMetric');el('goalMetric').add(new Option('Доля допродаж, %','attachment'));
  el('goalMetric').value=r.metrics?.[0]||'average';
  el('addonBase').value=r.source||'розлив';el('addonExtra').value=r.extra||'снеки|рыба';
  el('goalMetric').onchange();
  checks('customMetrics',entries.metrics,r.metrics||['revenue','checks','average']);
  el('frequency').value=r.cadence||'week';
  el('weekDay').replaceChildren(...['Пн','Вт','Ср','Чт','Пт','Сб','Вс'].map((x,i)=>new Option(x,i)));
  el('weekDay').value=r.weekday||0;el('frequency').onchange();
  el('master').textContent=state.prefs.enabled?'Личная доставка включена':'Для доставки включите все уведомления в утреннем отчёте.';
  el('dropRecord').hidden=!recordId;
}
el('goalMetric').onchange=()=>{
  const active=currentTab==='goal'&&el('goalMetric').value==='attachment';
  el('addonFields').hidden=!active;
  el('addonBase').required=el('addonExtra').required=active;
};
el('frequency').onchange=()=>el('weekRow').hidden=el('frequency').value!=='week';
el('createRecord').onclick=()=>{fillRecord({});el('recordName').focus();};
function recordData(){
  const data={id:recordId,kind:currentTab,name:el('recordName').value.trim(),enabled:el('recordEnabled').checked};
  if(currentTab==='memory')return data;
  return {...data,point:el('recordPoint').value,seller:el('recordSeller').value,time:el('recordTime').value,
    ...(!el('addonFields').hidden?{source:el('addonBase').value.trim(),extra:el('addonExtra').value.trim()}:{}),
    weekday:Number(el('weekDay').value),cadence:el('frequency').value,target:Number(el('goalValue').value),
    metrics:currentTab==='goal'?[el('goalMetric').value]:selected('customMetrics')};
}
el('recordForm').onsubmit=e=>{e.preventDefault();run(async()=>{
  entries=await api('control',{op:'save',data:recordData()});listRecords();return 'Сохранено';
});};
el('dropRecord').onclick=()=>{if(confirm('Удалить запись?'))run(async()=>{
  entries=await api('control',{op:'delete',id:recordId});listRecords();return 'Удалено';
});};
el('tryReport').onclick=()=>run(async()=>{
  el('recordText').textContent=(await api('sample',recordData())).text;el('recordText').scrollIntoView();
});
function setupGraph(){
  choices('gPoint','Сеть без РЦ');choices('gOther','Без сравнения');metrics('gMetric');
  el('gStart').max=el('gEnd').max=state.today;el('gEnd').value=state.day;
  el('gStart').value=new Date(Date.parse(state.day)-6*86400000).toISOString().slice(0,10);
  el('chartRank').hidden=el('chartPanel').hidden=true;
}
el('graphForm').oninput=()=>el('chartRank').hidden=el('chartPanel').hidden=true;
el('graphForm').onsubmit=e=>{e.preventDefault();run(async()=>{
  chart=await api('charts',{start:el('gStart').value,end:el('gEnd').value,point:el('gPoint').value,other:el('gOther').value});
  el('chartRank').hidden=el('chartPanel').hidden=false;
  el('cursor').max=el('cursor').value=chart.dates.length-1;drawGraph();el('chartPanel').scrollIntoView();
});};
const fmt=v=>v==null?'—':v.toLocaleString('ru-RU',{maximumFractionDigits:2});
function drawGraph(){
  if(!chart||el('visual').hidden)return;
  const canvas=el('chartCanvas'),w=canvas.clientWidth,h=220,scale=window.devicePixelRatio||1;
  canvas.width=w*scale;canvas.height=h*scale;
  const ctx=canvas.getContext('2d');ctx.scale(scale,scale);
  const k=el('gMetric').value,i=+el('cursor').value,n=chart.dates.length;
  const max=Math.max(1,...chart.curves.flatMap(c=>c.values.map(r=>r[k]??0)));
  const x=j=>n===1?w/2:10+(w-20)*j/(n-1),y=v=>188-158*v/max;
  const label=j=>chart.dates[j].slice(5).split('-').reverse().join('.');
  ctx.font='12px system-ui';ctx.fillStyle='#54736f';ctx.strokeStyle='#e2eeea';
  for(const tick of [0,max/2,max]){
    ctx.beginPath();ctx.moveTo(0,y(tick));ctx.lineTo(w,y(tick));ctx.stroke();ctx.fillText(fmt(tick),1,y(tick)-5);
  }
  ctx.fillText(label(0),0,212);ctx.fillText(label(n-1),w-36,212);
  ctx.strokeStyle='#819994';ctx.beginPath();ctx.moveTo(x(i),20);ctx.lineTo(x(i),188);ctx.stroke();
  el('chartValue').replaceChildren(node('p',label(i)));
  chart.curves.forEach((curve,index)=>{
    const row=node('div',curve.name+' · '+fmt(curve.values[i][k]));
    row.style.color=ctx.strokeStyle=ctx.fillStyle=index?'#bf552c':'#107567';
    el('chartValue').append(row);ctx.lineWidth=2.5;
    curve.values.forEach((r,j)=>{
      if(r[k]==null)return;
      if(j&&curve.values[j-1][k]!=null){
        ctx.beginPath();ctx.moveTo(x(j-1),y(curve.values[j-1][k]));ctx.lineTo(x(j),y(r[k]));ctx.stroke();
      }
      ctx.beginPath();ctx.arc(x(j),y(r[k]),i===j?5:2,0,Math.PI*2);ctx.fill();
    });
  });
  const rank=el('chartRank');rank.replaceChildren(node('h2','Рейтинг сети за период'),node('p',entries.metrics[k]));
  const rows=chart.ranking.filter(r=>r.values[k]!=null).sort((a,b)=>(k==='returns'?1:-1)*(a.values[k]-b.values[k]));
  const top=Math.max(1,...rows.map(r=>r.values[k]));
  for(const r of rows){
    const row=node('div',r.name+' · '+fmt(r.values[k])),bar=node('i','');
    bar.style.width=(100*r.values[k]/top)+'%';row.append(bar);rank.append(row);
  }
  if(!rows.length)rank.append(node('p','Нет данных'));
}
el('cursor').oninput=el('gMetric').onchange=drawGraph;
window.addEventListener('resize',drawGraph);


let boardPayload,boardRevision=0;
function showTemplates(items){
  state.templates=items;
  el('templatePanel').hidden=!items.length;
  el('templateList').replaceChildren(...items.map(x=>new Option(x.label,x.id)));
}
el('templateUse').onclick=()=>run(async()=>{
  const saved=state.templates.find(x=>x.id===el('templateList').value);
  if(!saved)return;
  const p=saved.params;
  if(!Array.from(el('boardPoint').options).some(x=>x.value===p.point))throw Error('Точка недоступна.');
  el('boardKind').value=p.view;
  el('boardKind').onchange();
  for(const [id,key] of Object.entries({boardPoint:'point',boardStart:'start',boardEnd:'end',baseFrom:'previous_from',
    baseTo:'previous_to',obDate:'observe_to',daysVal:'minimum',priceProduct:'product',pairName:'product',weekday:'weekday',
    teamChecks:'checks',teamShifts:'shifts',teamWeights:'weights',upsellGoal:'goal',rateVal:'rate'})){
    const field=el(id);
    field.value=p[key]??(field.tagName==='SELECT'?field.options[0].value:field.defaultValue);
  }
  return 'Параметры загружены. Проверьте даты и нажмите «Показать».';
});
el('templateRemove').onclick=()=>run(async()=>{
  if(!window.confirm('Убрать отчёт из избранного?'))return;
  showTemplates((await api('templates',{op:'remove',id:el('templateList').value})).templates);
});
el('templateAdd').onclick=()=>run(async()=>{
  if(!boardPayload?.snapshot)throw Error('Откройте отчёт заново.');
  if(state.templates.length>=15)throw Error('Уберите один из 15 шаблонов, чтобы сохранить новый.');
  showTemplates((await api('templates',{op:'save',snapshot:boardPayload.snapshot,label:el('templateName').value})).templates);
  el('templateSave').open=false;
  return 'Параметры сохранены в избранном.';
});
function clearBoard(){
  boardRevision++;
  boardPayload=null;el('boardExport').hidden=true;el('boardResults').replaceChildren();
  el('templateName').value='';el('templateSave').hidden=true;
}
el('boardForm').oninput=clearBoard;
el('boardKind').onchange=()=>{
  const kind=el('boardKind').value;
  el('boardFilter').hidden=kind!=='network';el('boardShop').hidden=kind==='network';
  el('basePeriod').hidden=!['report_review','report_vip','report_migration','report_switches'].includes(kind);
  el('obScope').hidden=!['report_bonus','report_forecast','report_action','report_cohort'].includes(kind);
  el('teamScope').hidden=kind!=='report_team';
  el('rateScope').hidden=kind!=='report_finance';
  el('pairScope').hidden=kind!=='report_pairs';
  el('priceProductScope').hidden=kind!=='report_pricing';
  el('upsellScope').hidden=kind!=='report_upsell';
  el('hourDay').hidden=kind!=='report_hours';
  el('daysScope').hidden=!['report_habits','report_vip','report_migration','report_cadence'].includes(kind);
  const hint=el('methodHint');
  hint.textContent={
    report_hours:'Выбранный день недели применяется к итогам по часам. Тепловые карты показывают все дни недели.',
    report_peers:'До трёх похожих точек по покупкам в день, средней покупке и долям розлива и ночных покупок.',
    report_cadence:'Медиана интервалов между днями визитов. По умолчанию от 4 дней, минимум 3.',
    report_reach:'Товары с продажами минимум на двух точках и от 10 покупок по сети. Отсутствие записей требует проверки остатков.',
    report_pricing:'Расчёт по суммам товарных строк. В сценариях объём продаж постоянный.',
    report_signals:'Сигналы требуют проверки. Группы операций могут пересекаться.',
    report_varieties:'Повтор того же сорта в другой день после первой покупки за период. Только завершённые окна с данными.',
    report_upsell:'Сценарий при прежнем числе покупок розлива. Сумма по средней стоимости закуски на каждой точке.',
    report_coaching:'Сравнение с другими учётками своей точки и смены. От 20 покупок розлива с каждой стороны.'
  }[kind]||'';
  hint.hidden=!hint.textContent;
  el('boardAim').hidden=kind!=='targets';el('boardStart').disabled=kind==='targets';
  clearBoard();
};
function boardTable(block){
  const panel=node('section',''),wrap=node('div',''),table=node('table','');
  panel.append(node('h2',block.title));wrap.className='scroll';
  const expand=node('button','Развернуть');expand.className='expand';expand.type='button';
  expand.onclick=()=>{expand.textContent=panel.classList.toggle('wide')?'Свернуть':'Развернуть';};panel.append(expand);
  const heat=block.headers[1]==='Пн'&&block.headers[7]==='Вс';
  const peak=heat?Math.max(0,...block.rows.flatMap(r=>r.slice(1).filter(Number.isFinite))):0;
  if(heat){table.className='heat';panel.append(node('p','Чем темнее цвет, тем выше значение. Прочерк — нет данных.'));}
  const headers=node('tr','');
  for(const h of block.headers)headers.append(node('th',h));
  table.append(headers);
  for(const row of block.rows){
    const tr=node('tr','');
    row.forEach((v,i)=>{
      const td=node('td',v==null?'—':typeof v==='number'?v.toLocaleString('ru-RU',{maximumFractionDigits:2}):v);
      if(heat&&i>0&&Number.isFinite(v)){
        const f=peak?v/peak:0;
        td.style.backgroundColor='hsl(173 54% '+(96-72*f)+'%)';
        td.style.color=f>0.7?'white':'#062f2d';
      }
      if(block.headers[i].endsWith('%')&&v!=null){
        const bar=node('div','');bar.className='meter';bar.style.width=Math.max(0,Math.min(100,Number(v)))+'%';td.append(bar);
      }
      tr.append(td);
    });
    table.append(tr);
  }
  if(block.count>block.rows.length)panel.append(node('p','Первые 100 из '+block.count+' · все строки в Excel'));
  if(block.rows.length){wrap.append(table);panel.append(wrap);}
  else panel.append(node('p','Нет записей'));
  el('boardResults').append(panel);
}
el('boardForm').onsubmit=e=>{
  e.preventDefault();
  run(async()=>{
    clearBoard();
    const view=el('boardKind').value,end=el('boardEnd').value;
    const payload={view,end,start:view==='targets'?end.slice(0,8)+'01':el('boardStart').value,
      selected:view==='network'?selected('boardStores'):[],point:view==='network'?'':el('boardPoint').value,
      target:view==='targets'?Number(el('boardTarget').value):0};
    if(!el('basePeriod').hidden)Object.assign(payload,{previous_from:el('baseFrom').value,previous_to:el('baseTo').value});
    if(!el('obScope').hidden)payload.observe_to=el('obDate').value;
    if(!el('teamScope').hidden)Object.assign(payload,{checks:+el('teamChecks').value,shifts:+el('teamShifts').value,weights:el('teamWeights').value});
    if(!el('pairScope').hidden)payload.product=el('pairName').value;
    if(!el('priceProductScope').hidden)payload.product=el('priceProduct').value.trim();
    if(!el('upsellScope').hidden)payload.goal=Number(el('upsellGoal').value||38);
    if(!el('hourDay').hidden)payload.weekday=Number(el('weekday').value);
    if(!el('daysScope').hidden)payload.minimum=+el('daysVal').value;
    if(!el('rateScope').hidden&&el('rateVal').value)payload.rate=+el('rateVal').value;
    const revision=boardRevision;
    const data=await api('board',payload);
    if(revision!==boardRevision)return 'Параметры изменились. Нажмите «Показать» заново.';
    el('boardResults').append(node('h2',data.title));
    for(const block of data.tables)boardTable(block);
    if(data.warning)el('boardResults').prepend(node('p','⚠ '+data.warning));
    if(data.snapshot)payload.snapshot=data.snapshot;
    else el('boardResults').prepend(node('p','Большой отчёт. При выгрузке данные пересчитаются.'));
    boardPayload=payload;el('boardExport').hidden=false;
    el('templateSave').hidden=!payload.snapshot||!view.startsWith('report_');
  });
};
el('boardExport').onclick=()=>run(async()=>{
  if(!boardPayload||!tg?.initData)throw Error('Сначала откройте отчёт.');
  const payload=boardPayload;
  const res=await fetch('/miniapp/api/xlsx',{method:'POST',headers:{Authorization:'tma '+tg.initData,'Content-Type':'application/json'},body:JSON.stringify(payload)});
  if(res.status===409)throw Error('Снимок устарел. Нажмите «Показать» заново.');
  if(!res.ok)throw Error('Не удалось подготовить Excel.');
  const link=document.createElement('a');
  link.href=URL.createObjectURL(await res.blob());link.download='prichal-'+payload.view+'-'+payload.end+'.xlsx';
  document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(link.href),60000);
});
el('diagOpen').onclick=()=>run(async()=>{
  const data=await api('diagnostics'), panel=el('diagData');
  panel.replaceChildren(node('h2','Причал AI · '+data.version));
  const add=text=>panel.append(node('p',text));
  add('PostgreSQL доступна · продажи по '+(data.last||'—'));
  add('Загрузка · '+(data.sync?.status||'нет данных')+' · '+(data.sync?.date_from||'—')+' — '+(data.sync?.date_to||'—'));
  const q=data.quality;
  add('Закрытые дни по '+(q.closed_through||'—')+' · интервалов без загрузки '+(q.missing_load||[]).length+' · ждут сверки '+(q.pending_reconcile||[]).length+' · на проверке '+(q.review||[]).length);
  const h=data.health;
  if(h){
    panel.append(node('h2','Источники'));
    for(const warning of h.warnings)add('⚠ '+warning);
    const labels={OK:'Готово',ERROR:'Ошибка',RUNNING:'В работе',PENDING:'Продолжится',UNKNOWN:'Нет данных',INTERRUPTED:'Прервано',REVIEW:'Проверить',WAITING:'Ожидание'};
    for(const s of h.sources){
      const date=s.last_ok?new Date(s.last_ok).toLocaleString('ru-RU',{timeZone:'Asia/Yekaterinburg'}):'—';
      add(s.name+' · '+(!s.enabled?'Автозагрузка выключена':labels[s.status]||s.status)+(s.seconds!=null?' · '+s.seconds+' с':'')+
        (s.stage?' · '+s.stage:'')+' · последний успех '+date);
    }
    add('Бонусы · '+(h.bonus.coverage_pct==null?'нет оценки':h.bonus.coverage_pct+'%')+' · ошибок '+h.bonus.errors+' · устарело '+h.bonus.changed);
    if(h.memory_mib.used!=null)add('Память контейнера · '+h.memory_mib.used+' из '+(h.memory_mib.limit??'—')+' МиБ');
    add('Оповещения владельца · '+(h.alerts?'включены':'выключены')+' · порог бонусов '+h.coverage_limit+'%');
  }
  panel.append(node('h2','За 30 дней'));
  if(!data.users.length)add('Запросов пока нет');
  for(const u of data.users){
    add('ID '+u.uid+' · запросов '+u.requests+' · ошибок '+u.errors);
    add('Токены вход / выход · '+(u.tokens_in??'—')+' / '+(u.tokens_out??'—')+' · оценка '+(u.cost==null?'без тарифа':'$'+Number(u.cost).toFixed(4)+' за '+u.priced+' запросов'));
  }
  panel.append(node('h2','Последние запросы'));
  for(const r of data.recent){
    add(new Date(r.at).toLocaleString('ru-RU',{timeZone:'Asia/Yekaterinburg'})+' · ID '+r.uid+' · '+r.seconds+' с · '+(r.error||'ответ')+' · '+(r.estimate_usd==null?'—':'$'+Number(r.estimate_usd).toFixed(5)));
    if(r.tools.length)add(r.tools.join(' → '));
  }
});
el('autoTasks').onchange=()=>{
  const box=el('autoTasks'),enabled=box.checked;
  box.checked=!enabled;
  if(enabled&&!window.confirm('Разрешить помощнику самостоятельно создавать поручения в вашем личном чате?'))return;
  run(async()=>{
    const result=await api('auto_tasks',{enabled});
    box.checked=result.enabled;
    return result.enabled?'Автоматические поручения включены':'Поручения только по вашей просьбе';
  });
};
