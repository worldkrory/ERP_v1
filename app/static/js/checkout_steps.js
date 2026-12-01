(() => {
'use strict';
/* Densa Niebla · Checkout por pasos.
   Solo organiza la interfaz (pasos, validación visual, resumen).
   No cotiza, no crea pedidos y no cambia checkout_sedda.js. */
function init(){
 const form=document.getElementById('checkout-form');
 if(!form||form.dataset.stepsInit)return;form.dataset.stepsInit='1';
 const steps=[...form.querySelectorAll('.checkout-step')];
 const pills=[...document.querySelectorAll('#checkout-steps .step-pill')];
 const bar=document.getElementById('checkout-progress-bar');
 const barBox=bar?bar.parentElement:null;
 const city=document.getElementById('ciudad_codigo');
 const cityLabel=document.getElementById('ciudad_q');
 const retry=document.getElementById('shipping-retry');
 const reduce=matchMedia('(prefers-reduced-motion: reduce)');
 const done={1:false,2:false,3:false};
 let active=1;

 const stepEl=n=>steps[n-1];
 const stepOf=el=>{const s=el.closest('.checkout-step');return s?Number(s.dataset.step):0;};
 const required=n=>[...stepEl(n).querySelectorAll('[required]')];
 const isOk=i=>i.value.trim()!==''&&i.checkValidity();
 const unlocked=n=>n===1||(done[n-1]&&unlocked(n-1));
 const firstPending=()=>[1,2,3].find(n=>!done[n])||3;

 function summary(n){
  const f=form.elements;
  if(n===1)return cityLabel.value.trim();
  if(n===2)return [f.nombre.value.trim(),f.celular.value.trim()].filter(Boolean).join(' · ');
  return [f.direccion.value.trim(),f.indicaciones.value.trim()].filter(Boolean).join(' · ');
 }
 function fraction(n){
  if(n===1)return done[1]?1:(city.value?0.5:0);
  const r=required(n);
  return r.length?r.filter(isOk).length/r.length:0;
 }
 function updateBar(){
  if(!bar)return;
  const pct=Math.round(((fraction(1)+fraction(2)+fraction(3))/3)*100);
  bar.style.width=pct+'%';
  if(barBox)barBox.setAttribute('aria-valuenow',String(pct));
 }
 function render(){
  steps.forEach((el,i)=>{
   const n=i+1,open=unlocked(n),isDone=done[n]&&open;
   el.classList.toggle('is-active',n===active);
   el.classList.toggle('is-done',isDone);
   el.classList.toggle('is-locked',!open);
   const s=el.querySelector('.step-summary');
   if(s)s.textContent=isDone?summary(n):'';
  });
  pills.forEach(p=>{
   const n=Number(p.dataset.goto),open=unlocked(n);
   p.classList.toggle('is-active',n===active);
   p.classList.toggle('is-done',done[n]&&open);
   p.disabled=!open;
   if(n===active)p.setAttribute('aria-current','step');else p.removeAttribute('aria-current');
  });
  updateBar();
 }
 function focusFirst(n){
  const inputs=[...stepEl(n).querySelectorAll('input:not([type=hidden])')];
  const target=inputs.find(i=>i.required&&!isOk(i))||inputs[0];
  if(target)target.focus({preventScroll:true});
 }
 function open(n,opts){
  if(!unlocked(n))return;
  active=n;render();
  if(opts&&opts.focus){
   focusFirst(n);
   stepEl(n).scrollIntoView({behavior:reduce.matches?'auto':'smooth',block:'nearest'});
  }
 }

 function fieldState(input,force){
  const field=input.closest('.field');
  const ok=isOk(input);
  if(!field||!input.required)return ok;
  if(force)input.dataset.touched='1';
  const touched=input.dataset.touched==='1';
  const bad=touched&&!ok;
  field.classList.toggle('is-valid',ok);
  field.classList.toggle('has-error',bad);
  input.setAttribute('aria-invalid',bad?'true':'false');
  const msg=field.querySelector('.field-msg');
  if(msg)msg.textContent=bad?(input.dataset.error||'Revisa este dato.'):'';
  return ok;
 }
 function validateStep(n){
  let first=null;
  required(n).forEach(i=>{if(!fieldState(i,true)&&!first)first=i;});
  if(first){first.focus();return false;}
  return true;
 }
 function advanceFrom(n){
  if(!validateStep(n))return;
  done[n]=true;
  open(firstPending(),{focus:true});
 }

 pills.forEach(p=>p.addEventListener('click',()=>open(Number(p.dataset.goto),{focus:true})));
 form.addEventListener('click',e=>{
  const edit=e.target.closest('[data-edit]');
  if(edit){open(stepOf(edit),{focus:true});return;}
  const next=e.target.closest('[data-next]');
  if(next)advanceFrom(stepOf(next));
 });
 form.addEventListener('keydown',e=>{
  if(e.key!=='Enter'||!e.target.matches('input'))return;
  if(stepOf(e.target)===2){e.preventDefault();advanceFrom(2);}
 });
 form.addEventListener('input',e=>{
  const n=stepOf(e.target);
  if(e.target.required)fieldState(e.target,false);
  if(n===2)done[2]=false;
  if(n===3)done[3]=isOk(form.elements.direccion);
  render();
 });
 form.addEventListener('focusout',e=>{
  if(e.target.matches&&e.target.matches('input[required]')&&e.target.value.trim()!==''){
   e.target.dataset.touched='1';fieldState(e.target,false);
  }
 });

 cityLabel.addEventListener('input',()=>{done[1]=false;active=1;render();});
 document.addEventListener('checkout:shipping-ready',()=>{
  done[1]=true;render();
  if(active===1)setTimeout(()=>{if(active===1&&done[1])open(firstPending(),{focus:true});},450);
 });
 if(retry&&window.MutationObserver){
  new MutationObserver(()=>{
   if(!retry.hidden){done[1]=false;if(active!==1)open(1,{focus:false});else render();}
  }).observe(retry,{attributes:true,attributeFilter:['hidden']});
 }
 render();
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
})();
