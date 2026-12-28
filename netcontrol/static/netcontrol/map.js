/* Mapa em níveis: roteadores no topo e cada equipamento abaixo de onde está ligado. */
window.NetMap=(()=>{'use strict';
const NS='http://www.w3.org/2000/svg',W=980,BOX={w:170,h:46},GAP=120;
const short=(s,n)=>s.length>n?s.slice(0,n-1)+'…':s;
function levels(nodes,links){
  const near=new Map(nodes.map(n=>[n.id,new Set()]));
  for(const l of links){near.get(l.source_id)?.add(l.target_id);near.get(l.target_id)?.add(l.source_id);}
  const seen=new Set(),rows=[],byId=new Map(nodes.map(n=>[n.id,n]));
  const roots=nodes.filter(n=>near.get(n.id).size).sort((a,b)=>(b.kind==='router')-(a.kind==='router')||near.get(b.id).size-near.get(a.id).size);
  const start=roots.filter(n=>n.kind==='router');
  const walk=first=>{let row=first;for(let depth=0;row.length;depth++){row.forEach(n=>seen.add(n.id));(rows[depth]??=[]).push(...row);
    const next=[];for(const n of row)for(const id of near.get(n.id))if(!seen.has(id)){seen.add(id);next.push(byId.get(id));}row=next;}};
  if(start.length)walk(start);
  for(const n of roots)if(!seen.has(n.id))walk([n]);
  const loose=nodes.filter(n=>!seen.has(n.id));if(loose.length)rows.push(loose);
  // Long levels wrap so that boxes never overlap.
  return rows.flatMap(r=>{const out=[];for(let i=0;i<r.length;i+=5)out.push(r.slice(i,i+5));return out;});}
function render(svg,{nodes,links}){
  const add=(tag,attrs,text,host=svg)=>{const e=document.createElementNS(NS,tag);for(const [k,v] of Object.entries(attrs))e.setAttribute(k,String(v));if(text!==undefined)e.textContent=text;host.append(e);return e;};
  const rows=levels(nodes,links),at=new Map();svg.replaceChildren();
  rows.forEach((row,y)=>row.forEach((n,x)=>at.set(n.id,{x:W*(x+.5)/row.length,y:40+y*GAP,row:y})));
  svg.setAttribute('viewBox',`0 0 ${W} ${Math.max(1,rows.length)*GAP-GAP+80}`);
  const pairs=new Map(),labels=[];
  for(const l of links){const a=at.get(l.source_id),b=at.get(l.target_id);if(!a||!b)continue;
    const key=[l.source_id,l.target_id].sort((x,y)=>x-y).join('-'),n=pairs.get(key)||0;pairs.set(key,n+1);
    const shift=n*14,g=add('g',{class:'topo-link '+({up:'up',down:'down',offline:'down'}[l.state]||'')+(l.evidence==='inferred'?' inferred':'')});
    add('title',{},[nodes.find(x=>x.id===l.source_id).name+(l.source_interface__name?' ('+l.source_interface__name+')':''),nodes.find(x=>x.id===l.target_id).name+(l.target_interface__name?' ('+l.target_interface__name+')':''),l.state_label].join(' → ').replace(/ → ([^→]*)$/,' · $1'),g);
    const bend=a.row===b.row?a.y+BOX.h+18+shift:null;
    add('path',{d:bend?`M${a.x} ${a.y}Q${(a.x+b.x)/2} ${bend+20} ${b.x} ${b.y}`:`M${a.x+shift} ${a.y}L${b.x+shift} ${b.y}`},undefined,g);
    if(bend||n)continue;
    for(const [p,q,name] of [[a,b,l.source_interface__name],[b,a,l.target_interface__name]])if(name){const d=Math.abs(q.y-p.y),t=(BOX.h/2+13)/d;
      labels.push({x:p.x+(q.x-p.x)*t,y:p.y+(q.y-p.y)*t+4,text:short(name.split(':')[0],14)});}}
  for(const n of nodes){const p=at.get(n.id),a=add('a',{href:`/netcontrol/devices/${n.id}/`,class:'topo-node '+(['online','degraded'].includes(n.last_status)?'up':n.last_status==='offline'?'down':'')});
    add('title',{},n.name,a);add('rect',{x:p.x-BOX.w/2,y:p.y-BOX.h/2,width:BOX.w,height:BOX.h,rx:8},undefined,a);
    add('text',{x:p.x,y:p.y-(n.ip?3:-4),class:'name'},short(n.name,24),a);if(n.ip)add('text',{x:p.x,y:p.y+13},n.ip,a);}
  for(const l of labels)add('text',{x:l.x,y:l.y,class:'port'},l.text);}
async function load(svg,company){
  const r=await fetch('/netcontrol/topology.json?'+new URLSearchParams({company:company||''}),{cache:'no-store'}).catch(()=>null);
  if(!r||!r.ok||r.redirected)return false;render(svg,await r.json());return true;}
return {load};})();
