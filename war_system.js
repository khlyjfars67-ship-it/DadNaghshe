// Injected UI for Dad Naghshe province warfare.
(function(){
 const tokenKey='dadNaghsheAccountToken_v1', serverKey='dadNaghsheActiveServer_v1';
 const auth=()=>({'Content-Type':'application/json','Authorization':'Bearer '+(localStorage.getItem(tokenKey)||'')});
 const fa=n=>new Intl.NumberFormat('fa-IR').format(n);
 function addPanel(){
  if(document.getElementById('provinceWarAddon'))return;
  const panel=document.createElement('section');panel.className='panel';panel.id='provinceWarAddon';
  panel.innerHTML=`<h2>⚔️ فرماندهی جنگ استان‌به‌استان</h2>
   <p class="muted">کشور خودت و کشور هدف را وارد کن. نام استان را از نقشه یا پنل استان انتخاب کن.</p>
   <input id="warMyCountry" class="btn" placeholder="کشور خودم">
   <input id="warEnemyCountry" class="btn" placeholder="کشور هدف">
   <input id="warProvince" class="btn" placeholder="نام استان هدف">
   <div class="market-grid">
    <label class="market-item">پیاده‌نظام<input id="warInfantry" class="btn" type="number" min="0" value="20"></label>
    <label class="market-item">تانک<input id="warTanks" class="btn" type="number" min="0" value="2"></label>
    <label class="market-item">هواپیما<input id="warAir" class="btn" type="number" min="0" value="0"></label>
    <label class="market-item">پهپاد<input id="warDrones" class="btn" type="number" min="0" value="0"></label>
   </div>
   <button class="btn" id="warClaim">ثبت کشور من</button>
   <button class="btn" id="warDeclare">اعلان جنگ</button>
   <button class="btn gold" id="warAttack">حمله به استان</button>
   <button class="btn" id="warAI">اجرای نوبت ربات‌ها</button>
   <div id="warAddonStatus" class="war-status">برای شروع، کشور خودت را ثبت کن.</div>`;
  const old=document.getElementById('warPanel');
  if(old&&old.parentNode)old.parentNode.insertBefore(panel,old.nextSibling);
  else document.querySelector('main')?.prepend(panel);
  const val=id=>document.getElementById(id).value.trim();
  async function call(path,body){
   const r=await fetch('/api/war/'+path,{method:body?'POST':'GET',headers:auth(),...(body?{body:JSON.stringify(body)}:{})});
   const d=await r.json();if(!r.ok)throw Error(d.detail||'خطا در ارتباط با سرور');return d;
  }
  const status=document.getElementById('warAddonStatus');
  document.getElementById('warClaim').onclick=async()=>{try{let d=await call('claim',{country:val('warMyCountry'),provinces:[]});status.textContent='کشور ثبت شد؛ کنترل بازیکن فعال است.'}catch(e){status.textContent=e.message}};
  document.getElementById('warDeclare').onclick=async()=>{try{await call('declare',{attacker:val('warMyCountry'),defender:val('warEnemyCountry')});status.textContent='اعلان جنگ ثبت شد.'}catch(e){status.textContent=e.message}};
  document.getElementById('warAttack').onclick=async()=>{try{
    let d=await call('attack',{attacker:val('warMyCountry'),defender:val('warEnemyCountry'),province:val('warProvince'),units:{
      infantry:Number(val('warInfantry')),tanks:Number(val('warTanks')),air:Number(val('warAir')),drones:Number(val('warDrones'))}});
    status.innerHTML=`${d.message}<br>تلفات مهاجم: ${fa(d.attacker_losses)} | تلفات مدافع: ${fa(d.defender_losses)}<br>آسیب زیرساخت: ${fa(d.infrastructure_damage)}٪<br>کنترل استان: ${d.province_owner}`;
  }catch(e){status.textContent=e.message}};
  document.getElementById('warAI').onclick=async()=>{try{let d=await call('ai/turn',{});status.textContent='نوبت ربات‌ها اجرا شد؛ کشورهای ربات: '+fa(d.bot_countries)}catch(e){status.textContent=e.message}};
  const province=document.getElementById('pname');if(province){const input=document.getElementById('warProvince');input.value=province.textContent;new MutationObserver(()=>input.value=province.textContent).observe(province,{childList:true,subtree:true,characterData:true})}
  const country=document.getElementById('cname');if(country){document.getElementById('warMyCountry').value=country.textContent}
 }
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',addPanel);else addPanel();
})();
