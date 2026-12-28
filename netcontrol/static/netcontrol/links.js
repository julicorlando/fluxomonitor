(()=>{'use strict';
const form=document.getElementById('link-form');
if(form){
  // Only the ports of the chosen device; the server validates the same rule.
  const ports=JSON.parse(document.getElementById('port-options').textContent);
  for(const side of ['source','target']){
    const device=document.getElementById('id_'+side),port=document.getElementById(`id_${side}_interface`),hint=port.parentElement.querySelector('[data-hint]');
    const sync=()=>{const chosen=port.value,list=ports[device.value]||[],empty=port.options[0];port.replaceChildren(empty);
      for(const p of list){const o=new Option(p.text,p.id,false,String(p.id)===chosen);o.disabled=p.used&&String(p.id)!==chosen;port.add(o);}
      port.disabled=!device.value;hint.textContent=!device.value?'Escolha primeiro o equipamento.':list.length?'':'As portas aparecem depois da primeira leitura por SNMP ou RouterOS API.';};
    device.addEventListener('change',()=>{port.value='';sync();});sync();}
  // A disabled select is not submitted; an empty port is the same as none.
  return;}
const svg=document.getElementById('network-map'),live=document.getElementById('links-live');
const draw=()=>svg&&NetMap.load(svg,live.dataset.company);
draw();
// The shared script only sees the forms present when the page loaded.
const confirmForms=()=>live.querySelectorAll('form[data-confirm]').forEach(f=>f.addEventListener('submit',e=>{if(!confirm(f.dataset.confirm))e.preventDefault();}));
setInterval(async()=>{
  if(document.hidden||live.contains(document.activeElement))return;
  try{const r=await fetch(location.href,{cache:'no-store'});if(!r.ok||r.redirected)return;
    const next=new DOMParser().parseFromString(await r.text(),'text/html').getElementById('links-live');
    if(next&&!live.contains(document.activeElement)){live.replaceChildren(...next.childNodes);confirmForms();draw();}}catch{/* keeps the last values */}
},30000);
})();
