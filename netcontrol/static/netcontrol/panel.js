(()=>{'use strict';
const $=s=>document.querySelector(s),{fmt,node}=Gesti;
const params=new URLSearchParams(location.search),company=$('#net-company'),filter=$('#net-filter');
company.value=params.get('company')||'';filter.value=params.get('show')||'';
if(company.selectedIndex<0)company.value='';if(filter.selectedIndex<0)filter.value='';
let paused=false,controller=null,serial=0,last=null;
const TONE={online:'good',degraded:'warn',offline:'bad',error:'warn',stale:'warn',unknown:'',disabled:''};
const decimal=(n,d=1)=>Number(n).toLocaleString('pt-BR',{maximumFractionDigits:d});
const time=s=>new Date(s).toLocaleString('pt-BR',{timeZone:'America/Sao_Paulo',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
function rate(v){if(v===null||v===undefined)return '—';for(const [size,unit] of [[1e9,'Gbps'],[1e6,'Mbps'],[1e3,'kbps']])if(v>=size)return decimal(v/size)+' '+unit;return v+' bps';}
function uptime(s){const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return d?`${d} d ${h} h`:h?`${h} h ${m} min`:`${m} min`;}
function metric(host,label,value){const box=node('div');box.append(node('span',label),node('strong',value));host.append(box);}
function portClass(p){if(p.critical&&p.status==='offline')return 'down';if(p.errors)return 'warn';return p.status==='online'?'up':'';}
function card(d){
  const box=node('article','','net-card '+d.status);box.dataset.device=d.id;
  const head=node('div','','device-head'),title=node('div');
  title.append(node('h3',d.name),node('small',[d.kind_label,d.company,d.location,d.ip].filter(Boolean).join(' · ')));
  head.append(title,node('span',d.status_label,'pill '+(TONE[d.status]||'')));box.append(head);
  const metrics=node('div','','device-metrics'),s=d.system||{};
  metric(metrics,'Latência',d.latency_ms===null||d.latency_ms===undefined?'—':decimal(d.latency_ms)+' ms');
  metric(metrics,'Perda',d.packet_loss===null||d.packet_loss===undefined?'—':decimal(d.packet_loss,0)+'%');
  metric(metrics,'Disponível 24 h',d.availability_24h===null?'—':decimal(d.availability_24h,2)+'%');
  if(s.cpu_percent!=null||s.memory_percent!=null){
    metric(metrics,'CPU',s.cpu_percent==null?'—':decimal(s.cpu_percent,0)+'%');metric(metrics,'Memória',s.memory_percent==null?'—':decimal(s.memory_percent,0)+'%');
    metric(metrics,'Temperatura',s.temperature_c==null?'—':decimal(s.temperature_c)+' °C');}
  box.append(metrics);
  if(d.ports.length){
    const up=d.ports.filter(p=>p.status==='online').length,list=node('ul','','net-ports');
    list.setAttribute('aria-label',`${up} de ${d.ports.length} portas com link`);
    for(const p of d.ports){const item=node('li','','net-port '+portClass(p)+(p.critical?' critical':''));
      const text=[p.name+(p.critical?' (crítica)':''),{online:'com link'+(p.speed_bps?' a '+rate(p.speed_bps):''),offline:'sem link',unknown:'estado desconhecido'}[p.status],p.errors?fmt(p.errors)+' erros hoje':'',p.drops?fmt(p.drops)+' quedas hoje':'',p.status==='online'&&p.rx_bps!==null?`RX ${rate(p.rx_bps)}, TX ${rate(p.tx_bps)}`:''].filter(Boolean).join(' · ');
      item.title=text;item.setAttribute('aria-label',text);list.append(item);}
    box.append(node('p',`${up} de ${d.ports.length} portas com link · RX ${rate(d.rx_bps)} · TX ${rate(d.tx_bps)}`,'net-line'),list);}
  const extra=[s.uptime_seconds==null?'':'Ligado há '+uptime(s.uptime_seconds),s.voltage_v==null?'':decimal(s.voltage_v)+' V',d.dhcp?`DHCP: ${d.dhcp.bound??'—'} de ${d.dhcp.total??'—'} ativos`:'',d.web===null||d.web===undefined?'':d.web?'Página de gerência responde':'Página de gerência não responde'].filter(Boolean);
  if(extra.length)box.append(node('p',extra.join(' · '),'net-line'));
  const missing=(d.dhcp?.critical||[]).filter(l=>l.status!=='bound');
  if(missing.length)box.append(node('p','Lease crítico inativo: '+missing.map(l=>l.comment||l.host||l.address).join(', '),'net-line alert'));
  if(d.error)box.append(node('p',d.error,'net-line alert'));
  const foot=node('div','','device-meta'),link=node('a','Ver detalhes ↗');link.href=`/netcontrol/devices/${d.id}/`;
  foot.append(link,node('span','Última coleta: '+(d.last_checked?time(d.last_checked):'nenhuma')));box.append(foot);return box;}
function render(data){
  const s=data.summary;$('#net-online').textContent=`${s.online} / ${s.monitored}`;$('#net-online-foot').textContent='Responderam na última coleta';
  $('#net-offline').textContent=fmt(s.offline);$('#net-offline-card').classList.toggle('alarm',s.offline>0);
  $('#net-attention').textContent=s.attention?`${s.attention} sem dados ou com falha na consulta`:'Nenhuma pendência de coleta';
  $('#net-latency').textContent=s.latency_ms===null?'—':decimal(s.latency_ms)+' ms';$('#net-ports').textContent=`${s.ports_up} / ${s.ports_total}`;
  $('#net-port-errors').textContent=s.ports_with_errors?`${s.ports_with_errors} com erros hoje`:'Sem erros hoje';
  const list=$('#net-incidents');list.replaceChildren();$('#net-incidents-box').hidden=!data.incidents.length;
  for(const i of data.incidents){const row=node('div','','timeline-row'),text=node('div');text.append(node('strong',`${i.label} · ${i.device}${i.port?' · '+i.port:''}`),node('p',i.detail,'net-line'));row.append(text,node('span','Desde '+time(i.opened_at),'pill '+(i.kind==='offline'?'bad':'warn')));list.append(row);}
  const host=$('#net-devices'),focused=document.activeElement?.closest('[data-device]')?.dataset.device,problem=new Set(data.incidents.map(i=>i.device_id));
  const rows=data.devices.filter(d=>!filter.value||(filter.value==='problems'?!['online','disabled'].includes(d.status)||problem.has(d.id):d.kind===filter.value));
  const order={offline:0,error:1,stale:2,degraded:3,online:4,unknown:5,disabled:6};rows.sort((a,b)=>order[a.status]-order[b.status]||a.name.localeCompare(b.name,'pt-BR',{numeric:true}));
  host.replaceChildren(...rows.map(card));if(!rows.length)host.append(node('div',filter.value==='problems'?'Nenhum equipamento com problema.':'Nenhum equipamento para este filtro.','empty-state panel'));
  if(focused)host.querySelector(`[data-device="${focused}"] a`)?.focus();
  $('#net-updated').textContent='Última consulta: '+new Date(data.updated_at).toLocaleTimeString('pt-BR',{timeZone:'America/Sao_Paulo'});}
async function refresh(force=false){
  if(paused&&!force)return;const id=++serial;controller?.abort();controller=new AbortController();const signal=controller.signal,timer=setTimeout(()=>controller?.abort(),20000);
  try{const r=await fetch('/api/v1/netcontrol/status/?'+new URLSearchParams({company:company.value}),{signal,cache:'no-store'});
    if(r.status===401||r.redirected)throw Error('Sua sessão expirou. Entre novamente.');if(!r.ok)throw Error('Não foi possível consultar a rede. Os últimos valores foram mantidos.');
    const data=await r.json();if(id!==serial)return;last=data;render(data);$('#net-notice').hidden=true;$('#net-state').textContent=paused?'Painel pausado':'● Painel atualizado';$('#net-state').className='pill '+(paused?'':'good');
  }catch(e){if(id!==serial)return;$('#net-state').textContent='Consulta interrompida';$('#net-state').className='pill warn';$('#net-notice').hidden=false;$('#net-notice').textContent=e.name==='AbortError'?'A consulta demorou mais que o esperado. Os últimos valores foram mantidos.':e.name==='TypeError'?'Sem conexão com o GesTi. Os últimos valores foram mantidos.':e.message;
  }finally{clearTimeout(timer);if(id===serial)controller=null;}}
function remember(){const url=new URL(location.href);for(const [k,v] of [['company',company.value],['show',filter.value]])v?url.searchParams.set(k,v):url.searchParams.delete(k);history.replaceState(null,'',url);}
company.addEventListener('change',()=>{remember();mapLoaded=false;if($('#net-map-box').open)drawMap();refresh(true);});filter.addEventListener('change',()=>{remember();if(last)render(last);});
$('#net-pause').addEventListener('click',()=>{paused=!paused;$('#net-pause').textContent=paused?'Retomar painel':'Pausar painel';$('#net-state').textContent=paused?'Painel pausado':'Atualizando…';$('#net-state').className='pill';if(!paused)refresh(true);});
function exitTV(){document.body.classList.remove('tv-mode');if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});}
$('#net-tv').addEventListener('click',()=>{document.body.classList.add('tv-mode');document.documentElement.requestFullscreen?.().catch(()=>{});});
$('#net-tv-exit').addEventListener('click',exitTV);document.addEventListener('keydown',e=>{if(e.key==='Escape')exitTV();});
document.addEventListener('fullscreenchange',()=>{if(!document.fullscreenElement)document.body.classList.remove('tv-mode');});
let mapLoaded=false;$('#net-map-box').addEventListener('toggle',e=>{if(e.target.open&&!mapLoaded)drawMap();});
async function drawMap(){
  const svg=$('#network-map'),ns='http://www.w3.org/2000/svg',r=await fetch('/netcontrol/topology.json?'+new URLSearchParams({company:company.value})).catch(()=>null);
  if(!r||!r.ok)return;mapLoaded=true;const {nodes,links}=await r.json(),at=new Map();svg.replaceChildren();
  nodes.forEach((n,i)=>{const a=2*Math.PI*i/nodes.length;at.set(n.id,{x:490+Math.cos(a)*Math.min(390,130+nodes.length*15),y:200+Math.sin(a)*160});});
  const add=(tag,attrs,text)=>{const e=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));if(text!==undefined)e.textContent=text;svg.append(e);return e;};
  for(const l of links){const a=at.get(l.source_id),b=at.get(l.target_id),line=add('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,stroke:l.evidence==='manual'?'var(--muted)':'var(--accent)','stroke-width':2,'stroke-dasharray':l.evidence==='inferred'?'6 4':'none'});const t=document.createElementNS(ns,'title');t.textContent=l.source_interface__name||'Conexão';line.append(t);}
  for(const n of nodes){const p=at.get(n.id);add('rect',{x:p.x-65,y:p.y-18,width:130,height:36,rx:8,fill:['online','degraded'].includes(n.last_status)?'#007879':n.last_status==='offline'?'#ae0f0a':'#003f5d'});add('text',{x:p.x,y:p.y+4,'font-size':11,'text-anchor':'middle',fill:'#fff'},n.name.length>21?n.name.slice(0,20)+'…':n.name);}}
refresh(true);setInterval(()=>{if(!document.hidden&&!controller)refresh();},5000);document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
})();
