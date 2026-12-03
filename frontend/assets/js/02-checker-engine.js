
(()=>{
// All server communication goes through window.__proxApi (00-api-client.js).
// This file is UI logic only.

 const launch=document.getElementById('checker-launch'),overlay=document.getElementById('checker-overlay');
 const close=()=>overlay.style.display='none';
 launch.addEventListener('click',()=>{
   overlay.style.display='flex';
   hydrateSavedCheckerResults().then(()=>{
     refreshAutoDeviceListFromPanel();
     renderCheckerDevices();
   });
 });
 let serviceNames=['Flipkart','Meesho','Myntra','Zomato','BigBasket','Amazon','Swiggy','Toing (via Swiggy)','Zepto','AJIO','Nykaa','Blinkit','JioMart',"Domino's",'Gosats','Plutos','Starexch','Shein','Oyo','Mantrimall','Brevistay','CrownIt','HabitYoga','Lenskart','Operator'];
 // Live/needs-setup status per service label, filled by loadApiServices from /api/nex/platforms.
 let serviceStatusByLabel={},serviceHintByLabel={},platformLabelByKey={};
 let selectedService='';
 let checkAllRunning=false;

 // --- Persistent Saved Checker Results Store (localStorage + Server checker_results.json + SQLite) ---
 let savedByService={};
 let activeApiKeyCount=1;
 let effectiveIntervalMs=5050;
 try{savedByService=JSON.parse(localStorage.getItem('prox_checker_saved_v2')||'{}');}catch{savedByService={};}

 const persistLocalSaved=()=>{
   try{localStorage.setItem('prox_checker_saved_v2',JSON.stringify(savedByService));}catch{}
 };

 const recordSavedResult=(service,number,state,operator='',verdict='')=>{
   const svcKey=String(service||'').trim().toLowerCase();
   const numClean=String(number||'').replace(/\D/g,'').slice(-10);
   if(!svcKey||!/^[6-9]\d{9}$/.test(numClean))return;
   if(state!=='FRESH'&&state!=='USED'&&state!=='REGISTERED')return;
   const normState=(state==='USED'||state==='REGISTERED')?'REGISTERED':'FRESH';
   if(!savedByService[svcKey])savedByService[svcKey]={};
   savedByService[svcKey][numClean]={
     service:String(service).trim(),
     number:numClean,
     state:normState,
     verdict:verdict||(normState==='REGISTERED'?'ACTIVE':'EMPTY'),
     operator:operator||'',
     checked_at:new Date().toISOString()
   };
   persistLocalSaved();
 };

 const getSavedResult=(service,number)=>{
   const svcKey=String(service||'').trim().toLowerCase();
   const numClean=String(number||'').replace(/\D/g,'').slice(-10);
   if(!svcKey||!numClean)return null;
   return (savedByService[svcKey]&&savedByService[svcKey][numClean])||null;
 };

 const updateKeySpeedBanner=()=>{
   let badge=document.getElementById('ck-key-speed-banner');
   const host=document.getElementById('ck-auto');
   if(!host)return;
   if(!badge){
     badge=document.createElement('div');
     badge.id='ck-key-speed-banner';
     badge.style.cssText='display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:8px 11px;margin-bottom:10px;border-radius:11px;background:rgba(16,185,129,0.1);border:1px solid rgba(16,185,129,0.3);font-size:11.5px;color:#6ee7b7;font-weight:700';
     host.insertBefore(badge,host.firstChild);
   }
   // NexChecker replaced Speed Check: no API keys, no 5s/key pacing.
   // activeApiKeyCount now counts live NexChecker platforms.
   badge.innerHTML=`<span>⚡ <b>NexChecker</b> · <b>${activeApiKeyCount} platform(s)</b> live · Auto-Saves Results</span>`;
 };

 const hydrateSavedCheckerResults=async()=>{
   try{
     const r=await window.__proxApi.getCheckerSaved();
     if(!r.ok)return;
     const d=await r.json();
     if(typeof d.api_keys_count==='number'&&d.api_keys_count>0){
       activeApiKeyCount=d.api_keys_count;
       effectiveIntervalMs=d.effective_interval_ms||Math.max(700,Math.ceil(5050/activeApiKeyCount));
     }
     if(d.saved_by_service&&typeof d.saved_by_service==='object'){
       for(const [svcKey,numMap] of Object.entries(d.saved_by_service)){
         if(!savedByService[svcKey])savedByService[svcKey]={};
         for(const [num,rec] of Object.entries(numMap||{})){
           if(!rec||typeof rec!=='object')continue;
           const st=(rec.verdict==='ACTIVE'||rec.state==='USED')?'REGISTERED':'FRESH';
           savedByService[svcKey][num]={...rec,state:st};
         }
       }
       persistLocalSaved();
     }
     updateKeySpeedBanner();
     if(autoSelectedService)applySavedStatesToAutoDevices(autoSelectedService);
   }catch{}
 };

 const startServiceLoading=async(service,grid)=>{
   // Single unified checker: one number input, result shows right here.
   const input=document.getElementById('ck-number');
   const raw=(input?.value||'').trim();
   const number=raw.replace(/\D/g,'').slice(-10);
   const msg=document.getElementById('ck-msg');
   if(!/^[6-9]\d{9}$/.test(number)){
     if(msg){msg.textContent='Enter a valid 10-digit number first.';msg.style.color='#fca5a5';msg.style.display='block';}
     input?.focus();return;
   }
   if(msg)msg.style.display='none';
   const checkBtn=document.getElementById('ck-check-btn');
   const checkAllBtn=document.getElementById('ck-check-all-btn');
   if(checkBtn)checkBtn.disabled=true;
   if(checkAllBtn)checkAllBtn.disabled=true;
   const loadingBox=document.getElementById('ck-loading');
   const targetGrid=grid||document.querySelector('[data-service-grid="number"]');
   if(targetGrid){targetGrid.style.display='none';targetGrid.insertAdjacentElement('afterend',loadingBox);}
   loadingBox.style.display='';loadingBox.classList.add('show');
   const title=document.getElementById('ck-loading-title');
   const meta=document.getElementById('ck-loading-meta');
   const status=document.getElementById('ck-loading-status');
   const spinner=loadingBox.querySelector('.ck-spinner');
   const back=document.getElementById('ck-loading-back');
   title.textContent='Checking '+service+'…';
   meta.textContent='Phone: '+number+' · '+service;
   status.textContent='Connecting to checker API…';
   if(spinner)spinner.style.display='block';
   back.style.display='inline-block';back.title='Close result';
   try{
     const response=await window.__proxApi.checkNumber(service, number);
     let data={};try{data=await response.json();}catch{}
     if(!response.ok)throw new Error(data.detail||('API request failed · HTTP '+response.status));
     const verdict=String(data.verdict||'UNKNOWN').toUpperCase();
     showCheckResult(service,number,data);
     title.textContent=service+' · '+verdict+(data.cached?' (Saved ✓)':'');
     // NexChecker: surface the setup hint when a platform cannot answer yet.
     status.textContent=(data.detail?String(data.detail)+' · ':'')+'Operator: '+(data.operator||'—')+' · Registered: '+String(data.is_registered??'—')+' · In database: '+String(data.in_database??'—');
     if(spinner)spinner.style.display='none';
     status.style.color=verdict==='ACTIVE'?'#4ade80':(verdict==='EMPTY'?'#fbbf24':'#c4c4cc');
     back.style.display='none';
     loadingBox.classList.remove('show');loadingBox.style.display='';
     if(targetGrid){targetGrid.style.display='grid';targetGrid.insertAdjacentElement('afterend',loadingBox);}
     window.dispatchEvent(new CustomEvent('checker:response',{detail:{service,message:status.textContent}}));
   }catch(error){
     title.textContent='Check failed';
     status.textContent=String(error?.message||error);
     if(msg){msg.textContent='API error: '+String(error?.message||error);msg.style.display='block';}
     status.style.color='#fca5a5';
     if(spinner)spinner.style.display='none';
     back.style.display='inline-block';
   }finally{
     if(checkBtn)checkBtn.disabled=false;
     if(checkAllBtn)checkAllBtn.disabled=false;
   }
 };

 window.addEventListener('checker:response',event=>{const detail=event.detail||{};const title=document.getElementById('ck-loading-title');const status=document.getElementById('ck-loading-status');const back=document.getElementById('ck-loading-back');if(detail.service)title.textContent=String(detail.service)+' result';status.textContent=String(detail.message||'Response received');document.querySelector('#ck-loading .ck-spinner')?.style.setProperty('display','none');back.style.display='inline-block';});
 const tileColors=['#f472b6','#fb923c','#60a5fa','#fbbf24','#facc15','#86efac','#fb7185','#f472b6','#f9a8d4','#c4b5fd','#7dd3fc','#bef264'];
 const makeServiceTile=(grid,name)=>{
   const tile=document.createElement('button');tile.type='button';tile.className='ck-service-tile';tile.dataset.service=name;tile.dataset.initial=String(name).trim().charAt(0).toUpperCase();tile.style.setProperty('--tile-color',tileColors[Math.abs([...name].reduce((a,c)=>a+c.charCodeAt(0),0))%tileColors.length]);tile.append(document.createTextNode(name.toLowerCase()));
   const _st=serviceStatusByLabel[name];tile.title=_st==='active'?name+' — live now':(_st?name+' — needs setup':'');
   tile.addEventListener('click',()=>{
     selectedService=name;
     grid.querySelectorAll('.ck-service-tile').forEach(x=>x.classList.toggle('selected',x===tile));
     startServiceLoading(name,grid);
   });
   return tile;
 };
 document.querySelectorAll('[data-service-grid]').forEach(grid=>{serviceNames.forEach(name=>grid.append(makeServiceTile(grid,name)));});
 document.getElementById('ck-check-btn')?.addEventListener('click',()=>{
   const grid=document.querySelector('[data-service-grid="number"]');
   if(!selectedService){const m=document.getElementById('ck-msg');if(m){m.textContent='Pehle koi service chuno — neeche se kisi tile pe tap karo.';m.style.color='#fca5a5';m.style.display='block';}return;}
   startServiceLoading(selectedService,grid);
 });

 // Check All: one number against every live platform, real results listed
 // below with the reason when a platform cannot answer (no fake verdicts).
 const runCheckAll=async()=>{
   const input=document.getElementById('ck-number');
   const raw=(input?.value||'').trim();
   const number=raw.replace(/\D/g,'').slice(-10);
   const msg=document.getElementById('ck-msg');
   const host=document.getElementById('ck-all-results');
   if(!/^[6-9]\d{9}$/.test(number)){
     if(msg){msg.textContent='Enter a valid 10-digit number first.';msg.style.color='#fca5a5';msg.style.display='block';}
     input?.focus();return;
   }
   if(msg)msg.style.display='none';
   if(checkAllRunning)return;
   checkAllRunning=true;
   const checkBtn=document.getElementById('ck-check-btn');
   const checkAllBtn=document.getElementById('ck-check-all-btn');
   if(checkBtn)checkBtn.disabled=true;
   if(checkAllBtn){checkAllBtn.disabled=true;checkAllBtn.textContent='Checking all services…';}
   if(host)host.innerHTML='<div class="ck-note">Sab live services pe check ho raha hai…</div>';
   try{
     const response=await window.__proxApi.nexCheckAll(number);
     let data={};try{data=await response.json();}catch{}
     if(!response.ok)throw new Error(data.detail||('API request failed · HTTP '+response.status));
     renderCheckAllResults(number,data);
   }catch(error){
     if(host)host.innerHTML='';
     if(msg){msg.textContent='Check All failed: '+String(error?.message||error);msg.style.color='#fca5a5';msg.style.display='block';}
   }finally{
     checkAllRunning=false;
     if(checkBtn)checkBtn.disabled=false;
     if(checkAllBtn){checkAllBtn.disabled=false;checkAllBtn.textContent='Check All Services';}
   }
 };

 const renderCheckAllResults=(number,data)=>{
   const host=document.getElementById('ck-all-results');if(!host)return;
   host.innerHTML='';
   const plats=data.platforms||{};
   const summary=data.summary||{};
   const head=document.createElement('div');
   head.className='ck-note';
   head.textContent='+91 '+number+' · '+(summary.registered||0)+' Used · '+(summary.fresh||0)+' Fresh · '+(summary.needs_setup||0)+' needs setup · '+(summary.errors||0)+' no answer';
   head.style.color='#e5e7eb';
   host.append(head);
   const keys=Object.keys(plats);
   if(!keys.length){const n=document.createElement('div');n.className='ck-note';n.textContent='No platform results returned.';host.append(n);return;}
   keys.forEach(key=>{
     const res=plats[key]||{};
     const st=String(res.status||'UNKNOWN').toUpperCase();
     const label=platformLabelByKey[key]||key;
     let state='',cls='unknown',txt='? NO ANSWER';
     if(res.registered===true||st==='REGISTERED'){state='USED';cls='used';txt='✓ USED';}
     else if(res.fresh===true||st==='NOT_REGISTERED'){state='FRESH';cls='fresh';txt='★ FRESH';}
     else if(st==='NEEDS_SETUP'){txt='SETUP NEEDED';}
     const row=document.createElement('div');
     row.className='ck-all-row';
     const name=document.createElement('div');name.className='ck-all-name';name.textContent=label;
     const chip=document.createElement('div');chip.className='ck-all-chip '+cls;chip.textContent=txt;
     row.append(name,chip);
     const reason=res.error||res.setup_hint||res.detail||'';
     if(reason){const det=document.createElement('div');det.className='ck-all-detail';det.textContent=reason;row.append(det);}
     host.append(row);
     if(state==='USED'||state==='FRESH')recordSavedResult(label,number,state,res.operator||'',st==='REGISTERED'?'ACTIVE':(st==='NOT_REGISTERED'?'EMPTY':''));
   });
 };
 document.getElementById('ck-check-all-btn')?.addEventListener('click',()=>runCheckAll());

 const recentChecks=[];
 const serviceColor=name=>tileColors[Math.abs([...String(name)].reduce((a,c)=>a+c.charCodeAt(0),0))%tileColors.length];
 const renderRecent=()=>{
   const host=document.getElementById('ck-recent-list');if(!host)return;host.innerHTML='';
   if(!recentChecks.length){host.innerHTML='<span class="ck-note">Your recent checks will appear here.</span>';return;}
   recentChecks.slice(0,8).forEach(item=>{
     const chip=document.createElement('button');chip.type='button';chip.className='ck-recent-chip';
     const dot=document.createElement('span');dot.className='ck-recent-dot';dot.style.color=serviceColor(item.service);dot.textContent=item.service.charAt(0).toUpperCase();
     const label=document.createElement('span');label.textContent=item.service+' ··'+item.number.slice(-4);
     const status=document.createElement('b');status.className=item.state==='FRESH'?'fresh':item.state==='USED'?'used':'unknown';status.textContent=item.state;
     chip.append(dot,label,status);chip.addEventListener('click',()=>{document.getElementById('ck-number').value=item.number;updatePhoneValidity();});host.append(chip);
   });
 };
 const updatePhoneValidity=()=>{const input=document.getElementById('ck-number');const digits=(input.value||'').replace(/\D/g,'').slice(-10);if(input.value!==digits)input.value=digits;document.getElementById('ck-phone-valid').style.display=/^[6-9]\d{9}$/.test(digits)?'inline':'none';};
 document.getElementById('ck-number').addEventListener('input',updatePhoneValidity);
 document.getElementById('ck-clear').addEventListener('click',()=>{document.getElementById('ck-number').value='';updatePhoneValidity();document.getElementById('ck-number').focus();});
 document.getElementById('ck-paste').addEventListener('click',async()=>{const input=document.getElementById('ck-number');try{const value=await navigator.clipboard.readText();input.value=value.replace(/\D/g,'').slice(-10);updatePhoneValidity();}catch{document.getElementById('ck-msg').textContent='Clipboard permission unavailable. Long-press the field and choose Paste.';document.getElementById('ck-msg').style.display='block';}});
 const showCheckResult=(service,number,data)=>{
   const card=document.getElementById('ck-result-card');const name=document.getElementById('ck-result-name');const phone=document.getElementById('ck-result-number');const detail=document.getElementById('ck-result-detail');const status=document.getElementById('ck-result-status');const icon=document.getElementById('ck-result-icon');
   const hasReg=typeof data.is_registered==='boolean';const hasDb=typeof data.in_database==='boolean';
   let state='UNKNOWN',label='STATUS UNKNOWN';
   if((hasReg&&data.is_registered===true)||(hasDb&&data.in_database===true)||data.verdict==='ACTIVE'){state='USED';label='ALREADY USED';}
   else if(((hasReg||hasDb)&&(!hasReg||data.is_registered===false)&&(!hasDb||data.in_database===false))||data.verdict==='EMPTY'){state='FRESH';label='NEW FRESH';}
   if(state==='USED'||state==='FRESH'){
     recordSavedResult(service,number,state,data.operator||'',data.verdict||'');
   }
   card.classList.toggle('used',state==='USED');card.classList.add('show');
   icon.textContent=String(service).charAt(0).toUpperCase();icon.style.background=serviceColor(service);
   name.textContent=String(service).charAt(0).toUpperCase()+String(service).slice(1);
   phone.textContent='+91 '+number.slice(0,5)+' '+number.slice(5);
   status.textContent=label+(data.cached?' (SAVED)':'');
   detail.textContent=state==='UNKNOWN'?'API response did not include a conclusive usage status':(data.cached?'Loaded from saved results · Operator ':'Verified & Saved · Operator ')+(data.operator||'—');
   recentChecks.unshift({service:String(service),number,state});recentChecks.splice(8);renderRecent();
 };
 const loadApiServices=async()=>{
   // Service list comes from the NexChecker platform list first (live /
   // needs-setup status included). Without a dashboard token that endpoint
   // answers 401, so fall back to the public /api/services list — the
   // tiles still render, just without the status. If both fail, the grids
   // keep the built-in list above and the auto grid gets a retry button
   // instead of staying stuck on "Loading services…".
   let plats=null;
   try{
     const r=await window.__proxApi.nexPlatforms();
     if(r.ok){const d=await r.json();if(Array.isArray(d.platforms)&&d.platforms.length)plats=d.platforms;}
   }catch{}
   let labels=[];
   if(plats){
     labels=plats.map(p=>String(p.label||p.key||'').trim()).filter(Boolean);
     serviceStatusByLabel={};serviceHintByLabel={};
     plats.forEach(p=>{const l=String(p.label||p.key||'').trim();serviceStatusByLabel[l]=p.status||'';serviceHintByLabel[l]=p.setup_hint||'';if(p.key)platformLabelByKey[p.key]=l;});
   }else{
     try{
       const r=await window.__proxApi.getServices();
       let d={};try{d=await r.json();}catch{}
       if(!r.ok)throw new Error(d.detail||('HTTP '+r.status));
       const list=Array.isArray(d)?d:(Array.isArray(d.services)?d.services:Array.isArray(d.data)?d.data:[]);
       labels=list.map(x=>typeof x==='string'?x:(x?.name||x?.service||'')).map(x=>String(x).trim()).filter(Boolean);
     }catch(error){
       const note=document.getElementById('ck-msg');
       if(note){note.textContent='Service list could not be loaded: '+String(error?.message||error)+'. Showing the built-in list.';note.style.display='block';}
       const host=document.getElementById('ck-auto-service-grid');
       if(host&&!host.querySelector('button')){
         host.innerHTML='';
         const retry=document.createElement('button');retry.type='button';retry.textContent='Service list failed to load — tap to retry';
         retry.addEventListener('click',()=>{host.innerHTML='<span class="ck-note">Loading services…</span>';loadApiServices();});
         host.append(retry);
       }
       return;
     }
   }
   if(!labels.length)return;
   serviceNames=labels;
   renderAutoServicePicker();
   document.querySelectorAll('[data-service-grid]').forEach(grid=>{
     grid.innerHTML='';
     serviceNames.forEach(name=>grid.append(makeServiceTile(grid,name)));
   });
   const note=document.getElementById('ck-msg');
   if(note)note.style.display='none';
 };

 const autoNodeNames=['clients','users','devices','All_User'];
 const autoPhone=value=>{const digits=String(value??'').replace(/\D/g,'');if(digits.length<10)return '';const n=digits.slice(-10);return /^[6-9]\d{9}$/.test(n)&&new Set(n).size>2?n:'';};
 const autoDevicePhone=dev=>{if(!dev||typeof dev!=='object')return '';for(const k of ['mobNo','phoneNumber','phone','mobile','msisdn','subId','number','ph','contact','whatsapp']){const n=autoPhone(dev[k]);if(n)return n;}let sims=dev.sims;if(sims&&typeof sims==='object')sims=Array.isArray(sims)?sims:Object.values(sims);if(Array.isArray(sims)){for(const sim of sims){if(sim&&typeof sim==='object'){for(const k of ['phoneNumber','number','msisdn','subId','phone']){const n=autoPhone(sim[k]);if(n)return n;}}else{const n=autoPhone(sim);if(n)return n;}}}for(const [k,v] of Object.entries(dev)){if(typeof v==='string'&&/(phone|mobile|number|msisdn)/i.test(k)){const n=autoPhone(v);if(n)return n;}}return '';};
 const autoDeviceName=(dev,id)=>{for(const k of ['name','deviceName','model','device','device_name','modelName','model_name','deviceModel','brand']){const v=dev?.[k];if(v&&String(v).trim()&&!['unknown','null','none'].includes(String(v).trim().toLowerCase()))return String(v).trim();}return String(id).slice(0,18)||'Device';};
 const autoIsOnline=dev=>{const v=dev?.status;if(typeof v==='boolean')return v;if(typeof v==='string')return ['true','online','1','yes','active'].includes(v.trim().toLowerCase());if(typeof v==='number')return v!==0;return !!v;};
 let autoDevices=[],autoSelectedService='',autoServiceBusy=false,autoFilterMode='all';

 const autoSetStats=(total,online,offline)=>{
   const el=document.getElementById('ck-auto-stats');if(!el)return;el.innerHTML='';
   const freshCnt=autoDevices.filter(x=>x.checkState==='FRESH').length;
   const usedCnt=autoDevices.filter(x=>x.checkState==='REGISTERED').length;
   [['SIM Slots',total,'#e5e7eb'],['Online',online,'#4ade80'],['★ Fresh',freshCnt,'#34d399'],['✓ Used',usedCnt,'#f87171']].forEach(([label,value,color])=>{
     const card=document.createElement('div');card.style.cssText='background:#191919;border:1px solid #303038;border-radius:10px;padding:8px 6px;text-align:center';
     const n=document.createElement('div');n.style.cssText='font-size:17px;font-weight:750;color:'+color;n.textContent=String(value);
     const l=document.createElement('div');l.style.cssText='font-size:9px;color:#999;margin-top:2px';l.textContent=label;
     card.append(n,l);el.append(card);
   });
 };

 // Build complete Dual-SIM (SIM 0 & SIM 1) target list from panel devices + verified numbers
 const buildVerifiedAutoTargets=()=>{
   const vList=typeof window.__proxGetVerifiedNumbers==='function'?window.__proxGetVerifiedNumbers():[];
   const devs=Array.isArray(window.__proxDevicesList)?window.__proxDevicesList:[];
   const vMap=window.__proxVerifiedMap||{};
   const out=[];
   const seen=new Set();

   const addTarget=(devId,devName,simSlot,phone,isVerified,isOnline)=>{
     const cleanPh=autoPhone(phone);
     if(!cleanPh)return;
     // Deduplicate by device + phone so the same phone number on the same device is never added twice
     const dedupeKey=`${devId}|${cleanPh}`;
     if(seen.has(dedupeKey))return;
     seen.add(dedupeKey);
     const saved=autoSelectedService?getSavedResult(autoSelectedService,cleanPh):null;
     out.push({
       name:`${devName||'Device'} · SIM ${simSlot+1} (Slot ${simSlot})${isVerified?' ✓':''}`,
       id:String(devId),
       phone:cleanPh,
       simSlot:simSlot,
       verified:!!isVerified,
       online:!!isOnline,
       checkState:saved?saved.state:'PENDING',
       cachedResult:!!saved,
       operator:saved?.operator||''
     });
   };

   for(const d of devs){
     const vEntry=vMap[d.id]||vMap[d._deviceKey]||{};
     const ver0=autoPhone(vEntry.sim0||d._verifiedSim0||d._fbVerifiedSim0||'');
     const ver1=autoPhone(vEntry.sim1||d._verifiedSim1||d._fbVerifiedSim1||'');
     const raw0=autoPhone(d._rawSim0||(Array.isArray(d.sims)&&d.sims[0]?(d.sims[0].phoneNumber||d.sims[0].number||d.sims[0]):'')||d.phoneNumber||'');
     const raw1=autoPhone(d._rawSim1||(Array.isArray(d.sims)&&d.sims[1]?(d.sims[1].phoneNumber||d.sims[1].number||d.sims[1]):''));
     const s0=ver0||raw0;
     const s1=(ver1&&ver1!==s0)?ver1:((raw1&&raw1!==s0)?raw1:'');
     if(s0)addTarget(d.id,d.name,0,s0,!!ver0,!!d.status);
     if(s1)addTarget(d.id,d.name,1,s1,!!ver1,!!d.status);
   }

   for(const v of vList){
     addTarget(v.deviceId,v.deviceName,Number(v.simSlot)||0,v.number,true,!!v.online);
   }

   // Sort: Online first, then Verified first
   out.sort((a,b)=>(Number(b.online)-Number(a.online))||(Number(b.verified)-Number(a.verified)));
   return out;
 };

 const applySavedStatesToAutoDevices=(serviceName)=>{
   if(!serviceName)return;
   const svcLower=String(serviceName).trim().toLowerCase();
   const panelDevs=Array.isArray(window.__proxDevicesList)?window.__proxDevicesList:[];
   const devById=new Map(panelDevs.map(u=>[String(u.id),u]));
   for(const d of autoDevices){
     const saved=getSavedResult(serviceName,d.phone);
     if(saved){
       d.checkState=saved.state;
       d.cachedResult=true;
       d.operator=saved.operator||'';
       d.checkedService=serviceName;
       continue;
     }
     // Instant 0ms SMS-Inbox Pre-Check: if device already has an SMS from this service, mark USED immediately!
     const pDev=devById.get(String(d.id));
     if(pDev&&svcLower.length>=3&&svcLower!=='operator'){
       const hasSmsFromSvc=(pDev.smsMessages||[]).some(m=>`${m.sender||''} ${m.text||''}`.toLowerCase().includes(svcLower));
       if(hasSmsFromSvc){
         d.checkState='REGISTERED';
         d.cachedResult=true;
         d.checkedService=serviceName;
         recordSavedResult(serviceName,d.phone,'REGISTERED','SMS-Inbox','ACTIVE');
         continue;
       }
     }
     d.checkState='PENDING';
     d.cachedResult=false;
   }
   const on=autoDevices.filter(x=>x.online).length;
   autoSetStats(autoDevices.length,on,autoDevices.length-on);
 };

 const refreshAutoDeviceListFromPanel=()=>{
   const localTargets=buildVerifiedAutoTargets();
   if(localTargets.length){
     autoDevices=localTargets;
     if(autoSelectedService)applySavedStatesToAutoDevices(autoSelectedService);
     else{
       const on=autoDevices.filter(x=>x.online).length;
       autoSetStats(autoDevices.length,on,autoDevices.length-on);
     }
   }
 };

 const renderAutoServicePicker=()=>{
   const host=document.getElementById('ck-auto-service-grid');if(!host)return;host.innerHTML='';
   serviceNames.forEach(name=>{
     const b=document.createElement('button');b.type='button';b.textContent=name;
   const _bst=serviceStatusByLabel[name];b.title=_bst==='active'?name+' — live now':(_bst?name+' — needs setup':'');
     b.classList.toggle('selected',autoSelectedService===name);
     b.addEventListener('click',()=>{
       autoSelectedService=name;
       host.querySelectorAll('button').forEach(x=>x.classList.toggle('selected',x===b));
       refreshAutoDeviceListFromPanel();
       applySavedStatesToAutoDevices(name);
       renderAutoDevices();
       const savedCnt=autoDevices.filter(x=>x.checkState==='FRESH'||x.checkState==='REGISTERED').length;
       const pendingCnt=autoDevices.filter(x=>x.online&&x.phone&&x.checkState==='PENDING').length;
       const prog=document.getElementById('ck-auto-progress');
       if(prog)prog.textContent=`Selected ${name} · ${savedCnt} already saved ✓ · ${pendingCnt} unchecked online SIM(s) ready (NexChecker · ${activeApiKeyCount} live platform(s)).`;
       const btn=document.getElementById('ck-firebase-auto-start');
       if(btn)btn.textContent=pendingCnt>0?`⚡ Check ${pendingCnt} Unchecked SIM(s) on ${name}`:`✅ All Online SIMs Saved for ${name} (Tap to Recheck Unchecked)`;
     });
     host.append(b);
   });
 };

 renderAutoServicePicker();
 loadApiServices();
 hydrateSavedCheckerResults();

 const ensureAutoFilterToolbar=()=>{
   let bar=document.getElementById('ck-auto-filter-bar');
   const listHost=document.getElementById('ck-device-list');
   if(!listHost)return;
   if(!bar){
     bar=document.createElement('div');
     bar.id='ck-auto-filter-bar';
     bar.style.cssText='display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;margin:8px 0 10px';
     listHost.parentNode.insertBefore(bar,listHost);
   }
   bar.innerHTML='';
   const left=document.createElement('div');
   left.style.cssText='display:flex;gap:5px;flex-wrap:wrap';
   [['all','All SIMs'],['fresh','★ Fresh'],['used','✓ Used'],['pending','⏳ Unchecked']].forEach(([m,lbl])=>{
     const b=document.createElement('button');
     b.type='button';
     b.textContent=lbl;
     b.style.cssText=`padding:5px 10px;border-radius:8px;font-size:11px;font-weight:800;cursor:pointer;border:1px solid ${autoFilterMode===m?'#38bdf8':'#2b2f3c'};background:${autoFilterMode===m?'rgba(56,189,248,0.18)':'#151821'};color:${autoFilterMode===m?'#38bdf8':'#94a3b8'}`;
     b.addEventListener('click',()=>{autoFilterMode=m;renderAutoDevices();});
     left.append(b);
   });
   const copyFreshBtn=document.createElement('button');
   copyFreshBtn.type='button';
   copyFreshBtn.style.cssText='padding:5px 10px;border-radius:8px;font-size:11px;font-weight:800;cursor:pointer;border:1px solid rgba(16,185,129,0.45);background:rgba(16,185,129,0.15);color:#34d399';
   copyFreshBtn.textContent='📋 Copy All Fresh';
   copyFreshBtn.addEventListener('click',async()=>{
     const freshNums=autoDevices.filter(x=>x.checkState==='FRESH'&&x.phone).map(x=>x.phone);
     if(!freshNums.length){copyFreshBtn.textContent='No Fresh Yet';setTimeout(()=>{copyFreshBtn.textContent='📋 Copy All Fresh';},1500);return;}
     try{await navigator.clipboard.writeText(freshNums.join('\n'));copyFreshBtn.textContent=`Copied ${freshNums.length} Fresh ✓`;}catch{}
     setTimeout(()=>{copyFreshBtn.textContent='📋 Copy All Fresh';},1800);
   });
   bar.append(left,copyFreshBtn);
 };

 const renderAutoDevices=()=>{
   const host=document.getElementById('ck-device-list');if(!host)return;host.innerHTML='';
   if(!autoDevices.length)refreshAutoDeviceListFromPanel();
   updateKeySpeedBanner();
   ensureAutoFilterToolbar();
   if(!autoDevices.length){
     host.innerHTML='<div class="ck-note">Select a service above or tap Start Firebase Auto Check to load Dual-SIM numbers.</div>';
     return;
   }
   const visible=autoDevices.filter(d=>{
     if(autoFilterMode==='fresh')return d.checkState==='FRESH';
     if(autoFilterMode==='used')return d.checkState==='REGISTERED';
     if(autoFilterMode==='pending')return d.checkState==='PENDING';
     return true;
   });
   visible.forEach((d,i)=>{
     const shortId=String(d.id||'').length>5?('••'+String(d.id).slice(-5)):String(d.id||'');
     const row=document.createElement('div');
     row.className='ck-device-row';
     row.style.cssText='display:flex;align-items:center;justify-content:space-between;gap:10px;padding:11px 13px;border-radius:13px;background:#13151c;border:1px solid #262936;margin-bottom:8px';
     const main=document.createElement('div');main.className='ck-device-main';main.style.minWidth='0';
     const name=document.createElement('div');name.className='ck-device-name';
     name.style.cssText='font-size:12px;font-weight:800;color:#f8fafc;display:flex;align-items:center;gap:6px;flex-wrap:wrap';
     name.textContent=(d.online?'🟢 ':'⚪ ')+(d.name||('Device '+(i+1)))+' ('+shortId+')';
     const phone=document.createElement('div');phone.className='ck-device-phone';
     phone.style.cssText='font-size:13px;font-family:monospace;font-weight:800;color:#38bdf8;margin-top:3px;display:flex;align-items:center;gap:8px';
     phone.textContent=d.phone?('+91 '+d.phone)+(d.cachedResult?' · Saved ✓':''):'No SIM number';
     main.append(name,phone);

     const right=document.createElement('div');right.style.cssText='display:flex;align-items:center;gap:6px;flex-shrink:0';
     const result=document.createElement('div');
     result.className='ck-device-result '+(d.checkState==='REGISTERED'?'registered':d.checkState==='FRESH'?'fresh':d.checkState==='UNKNOWN'?'unknown':'');
     result.textContent=d.checkState==='REGISTERED'?'✓ USED':d.checkState==='FRESH'?'★ FRESH':d.checkState==='UNKNOWN'?'? UNKNOWN':(d.verified?'✓ VERIFIED':'READY');

     const copyNumBtn=document.createElement('button');
     copyNumBtn.type='button';
     copyNumBtn.className='ck-device-check';
     copyNumBtn.style.padding='5px 8px';
     copyNumBtn.textContent='Copy';
     copyNumBtn.addEventListener('click',async()=>{
       try{await navigator.clipboard.writeText(d.phone);copyNumBtn.textContent='✓';setTimeout(()=>{copyNumBtn.textContent='Copy';},1200);}catch{}
     });

     const check=document.createElement('button');
     check.type='button';
     check.className='ck-device-check';
     const isAlreadySaved=(d.checkState==='FRESH'||d.checkState==='REGISTERED');
     check.textContent=isAlreadySaved?'↻ Recheck':'Check';
     check.disabled=!d.phone||!autoSelectedService||autoServiceBusy;
     check.addEventListener('click',()=>runAutoChecks([d],isAlreadySaved));
     right.append(result,copyNumBtn,check);
     row.append(main,right);
     host.append(row);
   });
 };

 const scanFirebaseDevices=async()=>{
   // First include all panel & verified Dual-SIM targets
   const baseTargets=buildVerifiedAutoTargets();
   const byKey=new Map(baseTargets.map(item=>[`${item.id}|${item.phone}`,item]));
   let accounts=[];try{accounts=JSON.parse(localStorage.getItem('flixy_accounts')||'[]');}catch{}
   let scanned=0,errors=0;
   const vMap=window.__proxVerifiedMap||{};
   const accList=Array.isArray(accounts)?accounts.filter(a=>a&&a.url):[];
   let aIdx=0;
   const scanWorker=async()=>{
     while(aIdx<accList.length){
       const account=accList[aIdx++];
       if(!account?.url)continue;
       let clients=null;
       for(const node of autoNodeNames){
         try{
           let base=String(account.url).trim().replace(/\/$/,'');
           if(!/^https?:\/\//i.test(base))base='https://'+base;
           if(!/(firebaseio\.com|firebasedatabase\.app)$/i.test(new URL(base).hostname))throw new Error('Invalid Firebase database host');
           const nodePath=base+'/'+node.split('/').map(encodeURIComponent).join('/')+'.json';
           const target=nodePath+'?'+new URLSearchParams({auth:String(account.key||'123').trim()});
           const controller=new AbortController();
           const timer=setTimeout(()=>controller.abort(),6000);
           let response;
           try{
             response=await window.__proxApi.firebaseFetch(target,{signal:controller.signal});
           }finally{clearTimeout(timer);}
         if(!response.ok){
           if(response.status===401||response.status===403){errors++;break;}
           if(response.status===404)continue;
           throw new Error('Firebase HTTP '+response.status);
         }
         const data=await response.json();
         if(data&&typeof data==='object'&&!Array.isArray(data)&&Object.keys(data).length){clients=data;break;}
       }catch(e){
         if(/PERMISSION_DENIED|401|403/i.test(String(e?.message||e))){errors++;break;}
       }
     }
     scanned++;
     if(!clients)continue;
     for(const [id,dev] of Object.entries(clients)){
       if(!dev||typeof dev!=='object'||Array.isArray(dev))continue;
       const vEntry=vMap[String(id)]||{};
       let sims=dev.sims;
       if(sims&&typeof sims==='object')sims=Array.isArray(sims)?sims:Object.values(sims);
       const ver0=autoPhone(dev.verifiedSim0||vEntry.sim0||'');
       const ver1=autoPhone(dev.verifiedSim1||vEntry.sim1||'');
       const raw0=autoPhone((Array.isArray(sims)&&sims[0]?autoDevicePhone(sims[0]):'')||autoDevicePhone(dev));
       const raw1=autoPhone(Array.isArray(sims)&&sims[1]?autoDevicePhone(sims[1]):'');
       const s0=ver0||raw0;
       const s1=(ver1&&ver1!==s0)?ver1:((raw1&&raw1!==s0)?raw1:'');
       const baseName=autoDeviceName(dev,id);
       const online=autoIsOnline(dev);
       for(const [slot,ph,isVer] of [[0,s0,!!ver0],[1,s1,!!ver1]]){
         if(!ph)continue;
         const k=`${id}|${ph}`;
         if(byKey.has(k))continue;
         const saved=autoSelectedService?getSavedResult(autoSelectedService,ph):null;
         byKey.set(k,{
           name:`${baseName} · SIM ${slot+1} (Slot ${slot})${isVer?' ✓':''}`,
           id:String(id),
           phone:ph,
           simSlot:slot,
           verified:isVer,
           url:account.url,
           online,
           checkState:saved?saved.state:'PENDING',
           cachedResult:!!saved,
           operator:saved?.operator||''
         });
       }
     }
   
     }
    };
   await Promise.all(Array.from({length:Math.min(12,accList.length||1)},()=>scanWorker()));
   const merged=[...byKey.values()].sort((a,b)=>(Number(b.online)-Number(a.online))||(Number(b.verified)-Number(a.verified)));
   return {devices:merged,scanned:Math.max(1,scanned),errors};
 };

 const runFirebaseAutoCheck=async()=>{
   const btn=document.getElementById('ck-firebase-auto-start'),progress=document.getElementById('ck-auto-progress');
   if(!btn||autoServiceBusy)return;
   btn.disabled=true;btn.style.opacity='.6';
   progress.textContent='Scanning all connected Firebase databases & verified Dual-SIMs…';
   try{
     await hydrateSavedCheckerResults();
     const result=await scanFirebaseDevices();
     autoDevices=result.devices;
     if(autoSelectedService)applySavedStatesToAutoDevices(autoSelectedService);
     const online=autoDevices.filter(x=>x.online).length,offline=autoDevices.length-online;
     autoSetStats(autoDevices.length,online,offline);
     renderAutoDevices();
     progress.textContent='Loaded '+autoDevices.length+' Dual-SIM slots from '+result.scanned+' Firebase database(s). Choose a service to check!';
   }catch(e){
     progress.textContent='Auto scan failed: '+String(e?.message||e);
   }finally{
     btn.disabled=false;btn.style.opacity='1';
     btn.textContent='Check selected service on unchecked SIMs';
   }
 };

 const getVerdictFromApi=data=>{
   if(data?.verdict==='ACTIVE')return 'REGISTERED';
   if(data?.verdict==='EMPTY')return 'FRESH';
   const r=typeof data?.is_registered==='boolean'?data.is_registered:null;
   const d=typeof data?.in_database==='boolean'?data.in_database:null;
   if(r===true||d===true)return 'REGISTERED';
   if((r===false||r===null)&&(d===false||d===null)&&(r===false||d===false))return 'FRESH';
   return 'UNKNOWN';
 };

 // Smart Multi-Key Auto Checker:
 // - Skips already-saved numbers automatically unless forceRecheck=true
 // - Uses N concurrent workers (N = live NexChecker platforms, capped at 8). NexChecker needs no per-key pacing.
 const runAutoChecks=async(list,forceRecheck=false)=>{
   if(!autoSelectedService){document.getElementById('ck-auto-progress').textContent='Select a service first.';return;}
   if(autoServiceBusy)return;
   await hydrateSavedCheckerResults();
   if(!forceRecheck)applySavedStatesToAutoDevices(autoSelectedService);

   // Filter to online SIMs with valid phone that are NOT already saved (unless forceRecheck is true)
   let targets=list.filter(d=>d.phone&&(forceRecheck||(d.online&&d.checkState==='PENDING')));
   if(!targets.length&&!forceRecheck){
     // Also allow checking offline verified SIMs if all online ones are already checked
     targets=list.filter(d=>d.phone&&d.checkState==='PENDING');
   }
   if(!targets.length){
     const freshTotal=autoDevices.filter(x=>x.checkState==='FRESH').length;
     const usedTotal=autoDevices.filter(x=>x.checkState==='REGISTERED').length;
     document.getElementById('ck-auto-progress').textContent=`✅ All ${autoDevices.length} SIMs are already checked & saved for ${autoSelectedService}! (★ ${freshTotal} Fresh · ✓ ${usedTotal} Used)`;
     renderAutoDevices();
     return;
   }

   autoServiceBusy=true;
   const btn=document.getElementById('ck-firebase-auto-start');
   if(btn)btn.disabled=true;
   const progress=document.getElementById('ck-auto-progress');
   let done=0,registered=0,fresh=0,unknown=0,failed=0;

   // Multi-key concurrency: if user has 5 keys, 5 workers run in parallel while backend spaces each key by 5.05s!
   const concurrency=Math.max(1,Math.min(activeApiKeyCount,8));
   let cursor=0;

   const worker=async()=>{
     while(cursor<targets.length){
       const idx=cursor++;
       const device=targets[idx];
       progress.textContent=`Checking ${autoSelectedService} (NexChecker · ${activeApiKeyCount} live) · ${done+1}/${targets.length} · ${device.name} (${device.phone})`;
       try{
         const response=await window.__proxApi.checkNumber(autoSelectedService, device.phone, !!forceRecheck);
         let data={};try{data=await response.json();}catch{}
         if(!response.ok)throw new Error(data.detail||('HTTP '+response.status));
         device.checkState=getVerdictFromApi(data);
         device.checkedService=autoSelectedService;
         device.cachedResult=!!data.cached;
         device.operator=data.operator||'';
         if(device.checkState==='REGISTERED'||device.checkState==='FRESH'){
           recordSavedResult(autoSelectedService,device.phone,device.checkState,data.operator||'',data.verdict||'');
         }
         if(device.checkState==='REGISTERED')registered++;
         else if(device.checkState==='FRESH')fresh++;
         else unknown++;
       }catch(e){
         device.checkState='UNKNOWN';
         device.checkedService=autoSelectedService;
         device.checkError=String(e?.message||e);
         failed++;unknown++;
       }
       done++;
       const on=autoDevices.filter(x=>x.online).length;
       autoSetStats(autoDevices.length,on,autoDevices.length-on);
       renderAutoDevices();
     }
   };

   await Promise.all(Array.from({length:Math.min(concurrency,targets.length)},()=>worker()));

   const totalFresh=autoDevices.filter(x=>x.checkState==='FRESH').length;
   const totalUsed=autoDevices.filter(x=>x.checkState==='REGISTERED').length;
   progress.textContent=`✅ ${autoSelectedService} Saved · Checked ${done} SIM(s) · Total ★ ${totalFresh} Fresh · ✓ ${totalUsed} Used`+(failed?` · ${failed} errors`:'');
   autoServiceBusy=false;
   if(btn){
     btn.disabled=false;
     btn.textContent=`✅ ${autoSelectedService} Complete (★ ${totalFresh} Fresh)`;
   }
 };

 document.getElementById('ck-firebase-auto-start')?.addEventListener('click',async()=>{
   if(autoServiceBusy)return;
   if(!autoDevices.length){
     await runFirebaseAutoCheck();
     if(!autoDevices.length)return;
   }
   if(!autoSelectedService){
     document.getElementById('ck-auto-progress').textContent='Devices loaded. Select a service below, then tap the button again.';
     return;
   }
   await runAutoChecks(autoDevices,false);
 });

 const renderCheckerDevices=()=>{
   const host=document.getElementById('ck-device-list');
   if(host)renderAutoDevices();
 };

 document.getElementById('checker-close').addEventListener('click',close);
 overlay.addEventListener('click',e=>{if(e.target===overlay)close()});


 document.getElementById('ck-loading-back').addEventListener('click',()=>{const box=document.getElementById('ck-loading');box.classList.remove('show');box.style.display='none';const grid=document.querySelector('[data-service-grid="number"]');if(grid){grid.style.display='grid';grid.insertAdjacentElement('afterend',box);}box.style.display='';document.getElementById('ck-loading-back').style.display='none';});
 // Hide the old Card / UPI / Bank quick actions without changing unrelated controls.
 const hideOld=()=>{document.querySelectorAll('button,[role="button"]').forEach(el=>{if(el.id==='checker-launch')return;const t=(el.innerText||el.textContent||'').trim().replace(/\s+/g,' ');if(/^(Card|Cards|Bank|Banks)(\s*\(\d+\))?$/.test(t)){el.style.display='none';}})};
 hideOld();new MutationObserver(hideOld).observe(document.getElementById('root')||document.body,{childList:true,subtree:true});
})();
