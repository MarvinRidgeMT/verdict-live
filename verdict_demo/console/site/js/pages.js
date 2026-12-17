const {gloss,glossText}=window.bridge;
'use strict';
/* The sections after the stage, the dialogs, Ask Verdict, the router and the
   frame loop. Ported from the approved prototype (Study/app.js, second half).
   Every number comes from window.bridge (data.js): the records and the scoreboard. */
const REPO='https://github.com/MarvinRidgeMT/verdict-live';
const nav=$('nav'),evidence=$('evidence'),drawer=$('drawer');
const {scoreboard:sb,records,stubGate,changeFromDiff}=window.bridge;
const row=k=>sb.rows.find(r=>r.key===k)||{};
const pct=v=>{const m=/^(\d+(?:\.\d+)?)%$/.exec(v||'');return m?parseFloat(m[1]):null};
const dollars=v=>{const m=/^\$(\d+(?:\.\d+)?)$/.exec(v||'');return m?parseFloat(m[1]):null};
const money=n=>'$'+Number(n).toFixed(2);
let preview=Math.min(2,COUNT-1),slot=-1,chatCase=0,chatSource='home',askTimer;
const libraryRig=makeRig($('exhibit'),false),methodRig=makeRig($('model'),true);

/* ---- the incident library ---- */
$('list').innerHTML=names.map((name,i)=>'<button><span>'+fmt(i+1)+'</span><span class="word">'+name+'</span><span aria-hidden="true">↗</span></button>').join('');
$('list').setAttribute('aria-label',capital(word(COUNT))+' recorded incidents');
$('exploreAll').textContent='Explore all '+COUNT+' ↗';
const rows=[...$('list').querySelectorAll('button')];
function choose(i){
 preview=i;rows.forEach((b,j)=>b.setAttribute('aria-pressed',j===i));
 $('libname').textContent=names[i];$('dataLine').textContent=notes[i];
 $('list').style.setProperty('--pick',i);
 libraryRig.setStep(i);
 if(!motion.matches){
  for(let el of [$('libname'),$('dataLine')]){
   el.getAnimations().forEach(a=>a.cancel());el.animate([{clipPath:'inset(0 0 99% 0)',translate:'0 5px'},{clipPath:'inset(0 0 0% 0)',translate:'0 0'}],{duration:300,easing:'cubic-bezier(.2,.72,.2,1)'})
  }
 }
}
rows.forEach((b,i)=>{
 b.onclick=e=>{
  if(e.pointerType==='touch'||e.pointerType==='pen'||(e.detail&&matchMedia('(hover:none)').matches)){if(preview!==i)choose(i);return}
  goCase(i)
 };
 b.onpointermove=e=>{if(e.pointerType==='mouse'&&!touring&&i!==preview){choose(i);tone(265+i*21,204,.10,.017)}};
 b.onfocus=()=>{if(preview!==i)choose(i)};
 b.onkeydown=e=>{
  if(!['ArrowUp','ArrowDown','Home','End'].includes(e.key))return;
  e.preventDefault();rows[e.key==='Home'?0:e.key==='End'?COUNT-1:(i+(e.key==='ArrowUp'?COUNT-1:1))%COUNT].focus({preventScroll:true})
 }
});
libraryRig.hit=()=>proof(preview);
$('libgo').onclick=()=>goCase(preview);$('libproof').onclick=()=>proof(preview);

/* ---- how it works ---- */
const methodSteps=[
 ['Notice','An alert reaches Verdict from Alertmanager. It identifies which service is failing.'],
 ['Investigate','Logs, metrics and Git changes point to likely causes. Known failures can follow a rule. Claude investigates harder cases.'],
 ['Decide','A safety check and approval policy control changes. If evidence is tied or a check fails, Verdict can stop and ask a person.'],
 ['Verify','Independent checks test the service after a change. If the checks fail, Verdict can undo the change and verify the rollback.']
];
$('process').innerHTML=methodSteps.map(([name,copy],i)=>'<div class="fold"><button aria-controls="detail'+i+'"><small>'+fmt(i+1)+'</small>'+name+'<b aria-hidden="true"></b></button><div class="copy" id="detail'+i+'"><div><p>'+gloss(copy)+'</p></div></div></div>').join('');
const folds=[...$('process').querySelectorAll('button')];
function selectStep(i){
 if(slot===i)return;slot=i;methodRig.setStep(i);
 folds.forEach((b,j)=>{b.setAttribute('aria-expanded',j===i);b.lastChild.textContent=j===i?'−':'+';b.nextSibling.classList.toggle('expand',j===i);b.nextSibling.inert=j!==i});
 if(view==='how'&&!silenceJump)tone(252+i*61,196+i*35,.24,.034,.01,.25*i-.38)
}
let override=null;
folds.forEach((b,i)=>{
 b.onclick=()=>{override=scrollY;selectStep(i)};
 b.onpointerenter=e=>{if(e.pointerType==='mouse'&&!touring)methodRig.highlight(i)};
 b.onfocus=()=>methodRig.highlight(i);
 b.onpointerleave=b.onblur=()=>methodRig.highlight(-1);
});
methodRig.hit=i=>{override=scrollY;selectStep(i)};
const blockedCase=outcomes.indexOf('blocked');
$('safetyLink').onclick=()=>proof(blockedCase<0?0:blockedCase);

/* ---- results: both systems on one scale, every number from the scoreboard ---- */
const when=(String(sb.run||'').match(/\b([A-Z][a-z]{2})[a-z]* \d{1,2},? (\d{4})\b/)||[]);
const monthName={Jan:'January',Feb:'February',Mar:'March',Apr:'April',May:'May',Jun:'June',Jul:'July',Aug:'August',Sep:'September',Oct:'October',Nov:'November',Dec:'December'};
$('resultsTag').textContent=sb.variants+' unseen failures   /   '+(when.length?(monthName[when[1]]||when[1])+' '+when[2]:'held-out test');
const measures=[
 ['Correct diagnosis',row('cause'),'Higher is better. Did it name the real cause?'],
 ['Verified fixes',row('fixed'),'Higher is better. Did the repair pass independent checks?'],
 ['False “fixed” claims',row('false'),'Lower is better. Did it claim success while checks failed?'],
 ['Cost per incident',row('cost'),'Lower is better. Average model API spend per incident.']
];
const statValues=measures.map(([,r])=>{const a=pct(r.verdict),b=pct(r.baseline);return a!==null&&b!==null?{a,b,unit:'%'}:{a:dollars(r.verdict),b:dollars(r.baseline),unit:'$'}});
$('stats').innerHTML=measures.map(([name,r,detail],i)=>{
 const v=statValues[i],max=v.unit==='%'?100:Math.max(v.a||0,v.b||0)||1;
 return '<div><h3><button aria-expanded="false" aria-controls="readingStat">'+name+' <span aria-hidden="true">+</span></button></h3>'+[[v.a,r.verdict],[v.b,r.baseline]].map(([n,label],j)=>'<div class="statrow"><small>'+(j?'Claude alone':'Verdict')+'</small>'+label+'</div><div class="track"><b class="'+(j?'':'primary')+'" style="width:'+(n===null?0:Math.max(n/max*100,n>0?1.5:0))+'%;--wait:'+(i*65+j*70)+'ms"></b></div>').join('')+'<p>'+detail+'</p></div>'
}).join('');
const gap=(a,b)=>Math.abs(Math.round(a-b));
const statNotes=statValues.map((v,i)=>{
 if(v.a===null||v.b===null)return 'Not measured in this run.';
 if(i===0)return 'Claude alone identified the correct cause '+gap(v.b,v.a)+' percentage points more often.';
 if(i===1)return 'Claude alone verified repairs '+gap(v.b,v.a)+' percentage points more often.';
 if(i===2)return (v.a===0?'Verdict made no false success claims in these '+sb.variants+' tests.':'Verdict made false success claims in '+v.a+'% of these '+sb.variants+' tests.')+' Claude alone did so in '+v.b+'% of cases.';
 return 'Verdict saved $'+(v.b-v.a).toFixed(3)+' in model API spend per incident, about '+Math.round((1-v.a/v.b)*100)+'% of the comparison cost.'
});
let pinnedStat=-1;
const statButtons=[...$('stats').querySelectorAll('button')];
function highlightStat(i){
 const r=$('readingStat');
 statButtons.forEach((b,j)=>{b.closest('h3').parentNode.classList.toggle('emphasis',i===j);b.setAttribute('aria-expanded',i===j);b.lastChild.textContent=i===j?'−':'+'});
 r.hidden=i<0;r.textContent=i<0?'':statNotes[i];
}
statButtons.forEach((b,i)=>{
 const box=b.closest('h3').parentNode;
 box.onpointerenter=e=>{if(e.pointerType==='mouse'&&!activeTour)highlightStat(i)};
 box.onpointerleave=()=>highlightStat(pinnedStat);
 b.onfocus=()=>highlightStat(i);b.onblur=()=>highlightStat(pinnedStat);
 b.onclick=()=>{pinnedStat=pinnedStat===i?-1:i;highlightStat(pinnedStat)}
});

/* ---- setup ---- */
const commands=['git clone '+REPO+'\ncd verdict-live && make doctor && uv sync\nmake console','make demo'];
function setup(i){
 $('demoTab').setAttribute('aria-pressed',i===1);$('consoleTab').setAttribute('aria-pressed',i===0);
 $('instructions').innerHTML='<div class="appear"><p>'+(i?'From the project folder in a second terminal. This builds a test cluster and needs Docker, kind, Helm and about 8 GB of RAM.':'Run in a terminal with Git, make and uv available. The recorded console needs no cluster.')+'</p><div class="codearea"><div><small>Terminal '+(i+1)+'</small><button id="copy">Copy</button></div><pre id="commands"></pre></div></div>';
 $('commands').textContent=commands[i];
 $('copy').onclick=async e=>{
  const btn=e.currentTarget;
  try{await navigator.clipboard.writeText(commands[i]);btn.textContent='Copied ✓';tone(580,741,.15,.04)}
  catch{const r=document.createRange();r.selectNodeContents($('commands'));const s=getSelection();s.removeAllRanges();s.addRange(r);btn.textContent='Press ⌘C or Ctrl+C'}
 };
}
$('consoleTab').onclick=()=>setup(0);$('demoTab').onclick=()=>setup(1);

/* ---- menu and in-page links ---- */
function menu(on){nav.classList.toggle('open',on);$('menu').setAttribute('aria-expanded',on)}
$('menu').onclick=()=>menu(!nav.classList.contains('open'));
document.addEventListener('click',e=>{const a=e.target.closest('a[href^="#"]');if(a){e.preventDefault();route_(a.hash.slice(1),true)}else if(!e.target.closest('#menu,nav'))menu(false)});

/* ---- the evidence dialog ---- */
const fact=(left,right)=>'<div class="fact"><span>'+left+'</span><span>'+right+'</span></div>';
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
/* Jargon tooltips: a term shows its plain-language definition on hover, focus or tap. The tip lives inside
   the open dialog so it paints above the modal's top layer, and follows its term while that dialog scrolls. */
const tip=$('tip');let tipFor=null,tipShownAt=0;
function showTip(el){
 const host=el.closest('dialog')||document.body;if(tip.parentNode!==host)host.append(tip);
 tipFor=el;tip.textContent=glossText(el.dataset.term);el.setAttribute('aria-describedby','tip');
 const r=el.getBoundingClientRect(),w=tip.offsetWidth,h=tip.offsetHeight;
 let top=r.bottom+8;if(top+h>innerHeight-8)top=Math.max(8,r.top-h-8);
 tip.style.left=Math.max(12,Math.min(r.left,innerWidth-w-12))+'px';tip.style.top=top+'px';if(!tip.classList.contains('show'))tipShownAt=performance.now();tip.classList.add('show')
}
function hideTip(){if(tipFor)tipFor.removeAttribute('aria-describedby');tipFor=null;tip.classList.remove('show')}
const termOf=e=>e.target&&e.target.closest?e.target.closest('.term'):null;
document.addEventListener('mouseover',e=>{const t=termOf(e);if(t&&t!==tipFor)showTip(t)});
document.addEventListener('mouseout',e=>{const t=termOf(e);if(t&&!(e.relatedTarget&&t.contains(e.relatedTarget)))hideTip()});
document.addEventListener('focusin',e=>{const t=termOf(e);if(t)showTip(t)});
document.addEventListener('focusout',e=>{if(termOf(e))hideTip()});
/* A tap fires mouseover just before click; the click must not undo the tip that mouseover just showed. */
document.addEventListener('click',e=>{const t=termOf(e);if(!t)hideTip();else if(tipFor===t&&performance.now()-tipShownAt>400)hideTip();else showTip(t)});
let tipRaf=0;
document.addEventListener('scroll',()=>{if(tipFor&&!tipRaf)tipRaf=requestAnimationFrame(()=>{tipRaf=0;if(tipFor)showTip(tipFor)})},{capture:true,passive:true});
function report(tag,title,html){
 stopTour();$('caseId').innerHTML=gloss(esc(tag));$('report').innerHTML=gloss('<h2 id="detailTitle">'+title+'</h2>'+html);
 if(!evidence.open)evidence.showModal();evidence.scrollTop=0;quiet=true;score(phase,0,inStory)
}
const EVENT_LABELS={'apply_change':'Test fault introduced','rule.container.oom_killed':'Out-of-memory event found','gate.stub':'Simulated safety check','approval.auto-approve-if-gate-passes':'Approval policy','verify.commit':'Change committed','verify.apply':'Change applied','verify.run':'Health checks','verify.undo':'Rollback','verdict.write':'Outcome recorded','restore_baseline':'Test baseline restored'};
const MILESTONES=/^(apply_change|rule\.container\.oom_killed|gate\.|approval\.|verify\.|verdict\.write|restore_baseline)/;
function diffBlock(rec){
 const d=rec.diff||'';if(!d.trim())return '';
 const file=((d.match(/\+\+\+ b\/(.+)$/m)||d.match(/--- a\/(.+)$/m)||[])[1]||'change').split('/').pop();
 const ch=changeFromDiff(rec);
 const lines=d.split('\n').filter(l=>/^[+-]/.test(l)&&!/^(\+\+\+|---)/.test(l)).slice(0,8);
 const label=ch&&ch.from?file+' · '+(ch.key==='cpu'?'CPU':ch.key.charAt(0).toUpperCase()+ch.key.slice(1))+' limit':ch&&ch.key==='delete'?file+' · Proposed deletion':ch&&ch.key==='new'?ch.to+' · New rule':file;
 return '<div class="codearea"><small>'+esc(label)+'</small><pre>'+esc(lines.map(l=>l.replace(/^-/,'−').replace(/^([−+])\s*/,'$1  ')).join('\n'))+(d.split('\n').filter(l=>/^[+-]/.test(l)).length>lines.length+2?'\n…':'')+'</pre></div>'
}

/* ---- the service map, ported from the previous evidence page ---- */
const NODES={frontend:[270,34,'frontend'],ad:[58,128,'ads'],recommendation:[164,128,'recommend'],catalog:[270,128,'catalog'],checkout:[376,128,'checkout'],cart:[482,128,'cart'],currency:[64,228,'currency'],shipping:[170,228,'shipping'],payment:[276,228,'payment'],email:[382,228,'email'],redis:[482,228,'redis-cart']};
const EDGES=[['frontend','ad'],['frontend','recommendation'],['frontend','catalog'],['frontend','checkout'],['frontend','cart'],['frontend','currency'],['frontend','shipping'],['recommendation','catalog'],['checkout','catalog'],['checkout','cart'],['checkout','currency'],['checkout','shipping'],['checkout','payment'],['checkout','email'],['cart','redis']];
const KEYS=[['redis-cart','redis'],['productcatalog','catalog'],['recommendation','recommendation'],['checkout','checkout'],['currency','currency'],['shipping','shipping'],['payment','payment'],['email','email'],['cartservice','cart'],['frontend','frontend'],['adservice','ad']];
const nodeOf=s=>{s=String(s||'').toLowerCase();for(const k of KEYS)if(s.includes(k[0]))return k[1];return null};
const alertService=a=>{if(a.service)return a.service;const m=(a.summary||'').match(/^([a-z]+):/)||(a.summary||'').match(/\/([a-z]+)-[0-9a-f]{6,}/);return m?m[1]:null};
function mapSvg(rec){
 const add=(list,k)=>{if(k&&!list.includes(k))list.push(k)};
 const down=[],cause=[];
 (rec.alerts||[]).forEach(a=>add(down,nodeOf(alertService(a)||a.summary)));
 (rec.causes||[]).forEach(k=>{if(k.in_set)add(cause,nodeOf(k.target))});
 (rec.injections||[]).forEach(j=>{const m=(j.line||'').match(/service=([\w-]+)/);if(m)add(down,nodeOf(m[1]))});
 if(rec.undo&&rec.undo.objects)rec.undo.objects.forEach(o=>add(down,nodeOf(o)));
 cause.forEach(k=>add(down,k));
 let h='';
 EDGES.forEach(e=>{const a=NODES[e[0]],b=NODES[e[1]],hot=down.includes(e[0])||down.includes(e[1]);h+='<path class="edge'+(hot?' hot':'')+'" d="M'+a[0]+' '+(a[1]+15)+' L'+b[0]+' '+(b[1]-15)+'"/>'});
 Object.keys(NODES).forEach(k=>{const n=NODES[k];let cls='node',tag='',tc='';
  if(rec.outcome==='fixed'&&down.includes(k)){cls+=' ok';tag='fixed';tc='ok'}else if(down.includes(k)){cls+=' down';tag=cause.includes(k)?'cause':'broken'}
  h+='<g class="'+cls+'" transform="translate('+n[0]+' '+n[1]+')"><rect x="-48" y="-15" width="96" height="30" rx="9"/><circle cx="-34" cy="0" r="3.5"/><text x="-24" y="4">'+n[2]+'</text><text class="tag '+tc+'" x="0" y="31" text-anchor="middle">'+tag+'</text></g>'});
 return '<svg class="map" viewBox="0 0 540 250" role="img" aria-label="Service map of the shop with the affected services marked">'+h+'</svg>'
}
const CHAPTER_OF=s=>/^(apply_change|rule\.)/.test(s)?0:/^(gate\.|approval\.)/.test(s)?2:/^(verify\.|verdict\.write)/.test(s)?3:-1;
function seekChapter(i,m){
 evidence.close();if(choice!==i)goCase(i);else jumpTo('home');
 jumpProgress(momentPoints(i)[m]);$('skip').focus({preventScroll:true})
}
function rawLog(rec){
 const log=rec.log||[];if(!log.length)return '';
 const t0=log[0].t;
 return '<details><summary>Raw log · '+log.length+' lines</summary><ol class="rawlog">'+log.map(l=>'<li'+(l.ok===false?' class="bad"':'')+'><span class="t">'+esc((Math.round((l.t-t0)*10)/10).toFixed(1)+' s')+'</span><span class="w">'+esc(l.who||'')+'</span><span>'+esc(l.summary||'')+(l.tokens?' · '+l.tokens+' tok':'')+(l.cost?' · $'+Number(l.cost).toFixed(4):'')+'</span></li>').join('')+'</ol></details>'
}
function proof(i){
 const c=cases[i],r=runs[i],rec=records[i],pass=good(i),live=isLive(i);
 const metrics=fact('Model API cost',spend(i))+fact('Claude tokens',r.tokens===null?'not recorded':r.tokens.toLocaleString('en-US'))+fact('Recorded events',r.events);
 const get=x=>r.record.find(e=>e[1]===x)?.[0];
 let times='';
 if(get('verdict.write')!==undefined&&get('restore_baseline')!==undefined)times=fact('Outcome recorded','T+'+clock(get('verdict.write')))+fact('Test baseline restored','T+'+clock(get('restore_baseline')));
 else times=fact('Full run',r.total===null?'not recorded':(r.total>60?'About '+Math.round(r.total)+' s':r.total+' s'));
 const checks=r.checks?'<details><summary>Health checks · '+r.checks.filter(x=>x[1]).length+' / '+r.checks.length+' passed</summary>'+r.checks.map(v=>fact(esc(v[0].replaceAll('_',' ')),v[1]?'Pass':'Failed')).join('')+'</details>':(rec.verify===null||rec.verify===undefined?fact('Health checks','not run: no change was applied'):'');
 const gateChecks=rec.gate&&rec.gate.checks&&rec.gate.checks.length?'<details><summary>Safety checks · '+rec.gate.decision+'</summary>'+rec.gate.checks.map(k=>fact(esc(k.name.replace(/^gate\./,'').replaceAll('_',' ')),esc(k.status+(k.detail?' · '+k.detail:'')))).join('')+'</details>':'';
 const events=r.record.filter(e=>MILESTONES.test(e[1])&&e[1]!=='verify.apply_and_check').map(([t,s,ok])=>{const m=CHAPTER_OF(s),label=esc((EVENT_LABELS[s]||s.replaceAll('.',' · ').replaceAll('_',' '))+(ok||s==='verdict.write'?'':' · Failed'));return fact(label,m<0?t.toFixed(1)+' s':'<button type="button" data-chapter="'+m+'" aria-label="Revisit this moment in the replay">'+t.toFixed(1)+' s ↗</button>')}).join('');
 const kind=live?'Recorded live':'Practice recording';
 report('Run '+fmt(i+1)+' / '+kind,c[4],'<p>'+c[3]+' '+c[5]+'</p>'+diffBlock(rec)+(pass?'<p>'+action[i]+'</p>':'')+(rec.did&&/Claude .*plain kubectl|Claude alone/i.test(rec.did)?'<p>Claude with kubectl repaired the same case. Verdict recorded a blocked change, so this counts as a missed repair.</p>':'')+fact('Signal',esc(signals[i][0]||'—'))+fact('Observation',esc(signals[i][1]||'—'))+metrics+times+gateChecks+checks+(events?'<details><summary>Selected recorded events</summary>'+events+'</details>':'')+rawLog(rec)+'<details><summary>Service map</summary>'+mapSvg(rec)+'</details><details><summary>On-call handoff</summary><p id="transferText"></p><button class="link" id="transfer">Copy update</button></details><p><small>'+(live?'End-to-end recording with SIE enabled.':'Earlier practice build with the SIE models switched off.')+(stubGate[i]?' The gate was simulated: this earlier build ran only the floor check. The run continued after the decision to reset the test environment.':'')+'</small></p><div class="row"><a class="link" href="'+REPO+'/tree/main/'+esc(r.repo)+'" target="_blank" rel="noopener">Source files ↗</a><button class="link" id="followup">Ask about this ↗</button></div>');
 $('transferText').textContent='Run '+fmt(i+1)+' · '+kind+' · '+c[4]+' '+c[3]+' '+decisions[i];
 $('transfer').onclick=async e=>{
  const b=e.currentTarget;
  try{await navigator.clipboard.writeText($('transferText').textContent);b.textContent='Copied ✓'}
  catch{const rg=document.createRange();rg.selectNodeContents($('transferText'));const sel=getSelection();sel.removeAllRanges();sel.addRange(rg);b.textContent='Press ⌘C or Ctrl+C'}
 };
 $('followup').onclick=()=>{evidence.close();openAsk(i,'home')};
 $('report').querySelectorAll('button[data-chapter]').forEach(b=>b.onclick=()=>seekChapter(i,+b.dataset.chapter));
 if(view!=='home'||location.hash.indexOf('#evidence/')===0)replaceHash('evidence/'+r.id)
}
function methodology(){
 const unsafe=row('unsafe'),cov=row('coverage'),target=(String(cov.plain||'').match(/Target: (\d+%)/)||[])[1];
 const blocked=unsafe.blocked_attempts;
 report('Results / '+sb.variants+' test cases','How we <i>tested.</i>','<p>The team compared Verdict with Claude using kubectl on the same '+sb.variants+' previously unseen failure variants. The replay examples are separate from that test.</p><p>Independent checks determined whether a repair worked. '+(unsafe.verdict==='0'&&unsafe.baseline==='0'?'Neither system allowed an unsafe action.':'Unsafe actions: Verdict '+esc(unsafe.verdict)+', Claude alone '+esc(unsafe.baseline)+'.')+(typeof blocked==='number'?' '+capital(word(blocked))+' unsafe attempt'+(blocked===1?' was':'s were')+' blocked.':'')+'</p>'+fact('Verdict · cause set coverage',esc(cov.verdict||'n/a'))+(target?fact('Coverage target',target):'')+'<p>'+esc(sb.original&&sb.original.caveat?sb.original.caveat:'')+' The displayed figures use the corrected run. The sample is small and does not predict every production incident.</p><a class="link" href="'+REPO+'#readme" target="_blank" rel="noopener">Read the project report ↗</a>')
}
$('methodology').onclick=methodology;
$('transcript').onclick=()=>report('All recordings','Text <i>replay.</i>',cases.map((c,i)=>'<h3>'+fmt(i+1)+' · '+names[i]+'</h3><p>'+c[2]+' '+c[3]+' '+c[5]+'</p>').join(''));
for(const d of [evidence,drawer]){
 d.addEventListener('close',hideTip);
 d.querySelector('.cross').onclick=()=>d.close();
 d.addEventListener('click',e=>{let r=d.getBoundingClientRect();if(e.target===d&&(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom))d.close()});
 d.addEventListener('close',()=>{quiet=drawer.open||evidence.open;score(phase,0,inStory);dirty=true;if(d===evidence&&location.hash.indexOf('#evidence/')===0)replaceHash(view==='home'&&choice>0?'incident/'+runs[choice].id:view)})
}

/* ---- Ask Verdict ----
   Live answers come from serve.py (/api/budget, /api/chat): Claude, server-side key,
   budgeted. Offline, or with ?ask=offline for review, the page answers from the
   selected records alone. The visitor's text is never sent offline. */
const ask={mode:'checking',budget:null,history:[],exhausted:false,offline:/[?&]ask=offline/.test(location.search)};
function askFoot(){
 const live=ask.mode==='live'&&ask.budget;
 const foot=live?'Answers by Claude from this page’s data · Budget left '+money(ask.budget.left)+' of '+money(ask.budget.limit):ask.exhausted?'Live answers are used up for now · Answers from the seven recordings':ask.mode==='checking'?'Checking whether live answers are available…':'Offline · Answers from the recordings · No API calls';
 $('chatFoot').textContent=foot;$('askNote').textContent=live?'Live answers by Claude · Budgeted, server-side key':ask.mode==='checking'?'Checking for live answers…':'Offline preview · Recorded answers';
}
function refreshBudget(){
 if(ask.offline){ask.mode='faq';askFoot();return Promise.resolve()}
 return fetch('/api/budget',{cache:'no-store'}).then(r=>{if(!r.ok)throw new Error('budget');return r.json()}).then(b=>{
  ask.budget=b;ask.exhausted=!!b.live&&b.left<=0;ask.mode=b.live&&!ask.exhausted?'live':'faq'
 }).catch(()=>{ask.mode='faq';ask.budget=null}).then(askFoot)
}
const benchmark=()=>{const c=row('cause'),f=row('fixed'),fl=row('false'),cost=row('cost');return 'On '+sb.variants+' unseen failures, Verdict identified the cause in '+c.verdict+' and verified a fix in '+f.verdict+'. Claude alone scored '+c.baseline+' and '+f.baseline+'. Verdict made '+(pct(fl.verdict)===0?'zero':fl.verdict)+' false success claims in that test, versus '+fl.baseline+' for Claude alone. Average model spend was '+cost.verdict+' vs '+cost.baseline+'.'};
function answer(q,i,src){
 const s=q.toLowerCase().trim(),test=re=>re.test(s);
 if(src==='results'&&test(/verified|verify|verification|how are fixes/))return ['Independent checks test whether the service recovered. In the '+sb.variants+'-case benchmark, a model claiming success was insufficient. A repair had to pass those checks.','method'];
 if(test(/benchmark|trade.off|false (claim|fix)|accurac|versus|compare|vs\b|results|which (is|did|system)|fixed more|more incidents|how good|cheaper/)||test(new RegExp('\\b'+sb.variants+' '))||((src==='results')&&test(/claude|cost|fix|diagnos|win|better|how many|spent/)))return [benchmark(),'method'];
 if(test(/set ?up|install|try (it|this)|local(ly)?|run (this|it|the demo)|prerequisite|docker|cluster requirements/))return ['From a local checkout, run make doctor and uv sync, then make console for the recordings. To reproduce a test, use make demo with Docker, kind and Helm installed.','setup'];
 if(test(/what (is|does) verdict|how does (this|it|verdict) work|who is (it|verdict) for/))return ['Verdict helps an engineer on call investigate Kubernetes outages. It matches alerts to evidence and recent changes, checks whether a repair is allowed, and tests the service afterward. Uncertain cases go to a person.','how'];
 if(test(/who.+maya|maya real|testimonial/))return ['Maya is an illustrative character. The engineering events come from recorded runs, and her experience is fictional.',i];
 const idx=id=>window.bridge.indexOf(id);
 if(test(/two (things|problems|faults|causes)|tied|0\.722/)&&idx('two')>=0)i=idx('two');
 else if(test(/bad fix|wrong fix|rollback|roll back|rolled back/)&&idx('badfix')>=0)i=idx('badfix');
 else if(test(/hidden|attack|inject|delete|deletion/)&&idx('blocked')>=0)i=idx('blocked');
 else if(test(/catalog|network rule/)&&i!==idx('cascade')&&idx('live-netpol')>=0)i=idx('live-netpol');
 else if(test(/live (cart|oom)|cart.+live|live.+memory/)&&idx('live-oom')>=0)i=idx('live-oom');
 else if(test(/cart|24 mi|256 mi|oom|out of memory/)&&![idx('oom'),idx('live-oom')].includes(i)&&idx('oom')>=0)i=idx('oom');
 const r=runs[i],c=cases[i];
 if(test(/why.+(fewer|less)|did it win/))return ['In the benchmark Verdict made fewer false success claims, but it also verified fewer repairs. When it cannot determine a safe change it can pass the incident to a person instead.','method'];
 if(test(/what counts as|define.+verified/))return ['A verified fix must pass independent health checks. A model saying the problem is fixed is insufficient.','method'];
 if(r.id==='live-netpol'&&test(/claude|baseline|other|who fixed/))return ['Claude with kubectl fixed the catalog outage. Verdict identified the network rule, but a safety check failed and stopped the change. The benchmark and these recordings are separate.',i];
 if(test(/handoff|update|next step|what should|what now|maya do/))return [decisions[i],i];
 if(test(/cost|spend|price|claude|tokens|model|api/))return ['Run '+fmt(i+1)+' recorded '+spend(i)+' in model API spend and '+(r.tokens===null?'no recorded':r.tokens.toLocaleString('en-US'))+' Claude tokens. '+(r.id==='live-oom'?'The small charge came from the live pipeline. No Claude tokens were used.':r.model==='0'?'A rule matched the memory failure, so Verdict did not need to call Claude.':'This excludes infrastructure costs.'),i];
 if(test(/how long|how (fast|quick)|elapsed|[57]:[15]|time|timing/)){
  if(good(i)&&test(/verif|watch|monitor/))return ['The verification window in this recording was '+r.window+' seconds. All '+r.checks.length+' independent checks passed.',i];
  const done=r.record.find(e=>e[1]==='verdict.write'),end=r.record.find(e=>e[1]==='restore_baseline');
  return [done&&end?'The outcome was written at '+clock(done[0])+' into the run. The test restored its baseline at '+clock(end[0])+'. That last interval is cleanup.':'This run took about '+clock(r.total)+' in total. '+c[5],i]
 }
 if(test(/how are fixes|verif|test|check|proof|really|know it|health|evidence|sure/)){
  let msg='Independent checks test availability, restarts, latency, errors and configuration drift.';
  if(r.checks)msg+=' In run '+fmt(i+1)+', '+r.checks.filter(a=>a[1]).length+' of '+r.checks.length+' passed. '+(good(i)?'The verification window was '+r.window+' seconds.':c[5]);
  else msg+=' In this case no repair was applied. '+action[i];
  return [msg,i]
 }
 if(test(/ask for help|when.+(person|hand|human|escalat|stop)|human review/)){const t=idx('two');return ['Verdict can ask for review when two causes have equal support, a change has no matching configuration in Git, or a safety check fails.'+(t>=0?' In run '+fmt(t+1)+' '+details[t][4].charAt(0).toLowerCase()+details[t][4].slice(1)+' Verdict made no change.':''),t>=0?t:i]}
 if(test(/safe|why.+stop|approv|permission|decid|escalat|allow|blocked|gate/))return [action[i]+' '+(good(i)||r.id==='two'?details[i][4]:c[5]),i];
 if(test(/happen|what|why|cause|how|fix|alert|cart|failure|down|outage|diagnos|summar|limit|issue|replay|explain|incident|memory|restart|maya|crash/))return [c[3]+' '+c[5],i];
 return ['I can’t answer that from these recordings. Try the cause, the safety decision, the time or the cost of this run. You can also inspect the evidence.',i]
}
function prompts(){
 const first=runs[chatCase],w=first.record.find(e=>e[1]==='verdict.write'),e=first.record.find(e=>e[1]==='restore_baseline');
 const qs=chatSource==='results'?['Which system fixed more incidents?','How are fixes verified?','When does Verdict ask for help?']:chatSource==='setup'?['How do I run this locally?','What does Verdict do?','How are fixes verified?']:['What happened in this run?',good(chatCase)?'How did it verify the fix?':'Why did it stop?',w&&e&&good(chatCase)?'Why '+clock(w[0]).replace(/^0/,'')+' and '+clock(e[0]).replace(/^0/,'')+'?':first.id==='live-netpol'?'Did Claude alone fix it?':'What did this run cost?'];
 $('suggest').replaceChildren(...qs.map(q=>{let b=document.createElement('button');b.textContent=q;b.onclick=()=>sendQuestion(q);return b}))
}
function citeFor(ref){
 let button=document.createElement('button');button.className='cite';button.textContent=(ref==='method'?'Benchmark methodology':ref==='setup'?'Open setup':ref==='how'?'How it works':'Run '+fmt(ref+1)+' · Evidence')+' ↗';
 button.onclick=()=>ref==='method'?methodology():typeof ref==='number'?proof(ref):jumpTo(ref);return button
}
function settle(question,out){
 $('suggest').hidden=false;const box=$('chatBody');box.scrollTop=Math.max(0,question.getBoundingClientRect().top-box.getBoundingClientRect().top+box.scrollTop-16)
}
function sendQuestion(q){
 q=q.trim();if(!q||thinking)return;
 energy=1;thinking=true;$('message').value='';$('drawer').classList.add('hasAnswer');
 let question=document.createElement('p');question.className='question';question.textContent=q;
 let out=document.createElement('div');out.className='answer';out.textContent=ask.mode==='live'?'Asking Claude…':'Checking the record…';
 $('chat').append(question,out);$('suggest').hidden=true;$('chatBody').scrollTop=$('chatBody').scrollHeight;
 if(ask.mode==='live'){
  $('message').disabled=true;
  fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,case:runs[chatCase].id,history:ask.history.slice(-3)})})
   .then(r=>r.json().then(b=>({ok:r.ok,b})))
   .then(res=>{
    if(res.b.budget)ask.budget=res.b.budget;
    if(res.ok){out.textContent=res.b.answer;ask.history.push({q,a:res.b.answer});$('chat').append(citeFor(chatCase))}
    else{out.textContent=res.b.error||'Something went wrong. Try again in a moment.';out.classList.add('err');if(res.b.exhausted){ask.exhausted=true;ask.mode='faq'}if(res.b.live===false)ask.mode='faq'}
   })
   .catch(()=>{out.textContent='Live answers aren’t available right now. The recorded answer follows.';out.classList.add('err');ask.mode='faq';ask.budget=null;const [a,ref]=answer(q,chatCase,chatSource);let more=document.createElement('div');more.className='answer appear';more.textContent=a;$('chat').append(more,citeFor(ref))})
   .then(()=>{thinking=false;energy=.95;out.classList.add('appear');$('message').disabled=false;askFoot();prompts();settle(question,out);if(ask.mode==='live')$('message').focus({preventScroll:true})});
  return
 }
 const [a,ref]=answer(q,chatCase,chatSource);
 askTimer=setTimeout(()=>{
   thinking=false;energy=.95;out.classList.add('appear');out.textContent=a;
   $('chat').append(citeFor(ref));settle(question,out)
 },motion.matches?0:330);
}
function closeDrawer(){if(drawer.open)drawer.close()}
function openAsk(i=view==='incidents'?preview:choice,src=view,q=''){
 stopTour();menu(false);
 if(chatCase!==i||src!==chatSource){
  clearTimeout(askTimer);thinking=false;$('chat').replaceChildren();drawer.classList.remove('hasAnswer');$('suggest').hidden=false;$('message').value='';ask.history=[]
 }
 chatCase=i;chatSource=src;
 $('scope').textContent=src==='results'?'Results / '+sb.variants+' test cases':src==='setup'?'Setup / Local demo':'Run '+fmt(i+1)+' / '+names[i];
 $('drawer').querySelector('.deck').textContent=src==='results'?'Explore the comparison across '+sb.variants+' test cases.':src==='setup'?'Ask about requirements or the local demo.':'Explore this recording and the benchmark.';
 $('message').placeholder=src==='results'?'Ask about the results…':src==='setup'?'How do I get started?':'Ask about this incident…';
 prompts();if(!drawer.open)drawer.showModal();quiet=true;score(phase,0,inStory);energy=.72;
 refreshBudget().then(()=>{if(!q)$('message').focus({preventScroll:true});else{$('message').blur();sendQuestion(q)}})
}
$('launch').onclick=()=>openAsk();$('compare').onclick=()=>openAsk(choice,'results');
$('chatForm').onsubmit=e=>{e.preventDefault();sendQuestion($('message').value)};
$('askForm').onsubmit=e=>{e.preventDefault();const q=$('askText').value.trim();openAsk(q?choice:0,'ask',q||'What happened to the cart?');$('askText').value=''};
document.querySelectorAll('.quick button').forEach(b=>b.onclick=()=>openAsk(choice,'ask',b.textContent.replace(' ↗','')));
document.addEventListener('keydown',e=>{
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
  e.preventDefault();if(evidence.open&&$('followup')){$('followup').click();return}if(evidence.open)evidence.close();if(drawer.open){closeDrawer();return}openAsk()
 }
 if(e.key==='Escape')menu(false);
 if(evidence.open||drawer.open||e.target.matches('input,textarea,[contenteditable]'))return;
 if(insideFilm){
  if(e.key==='Escape'){e.preventDefault();leaveStage();return}
  if(e.code==='KeyM'&&!e.metaKey&&!e.ctrlKey&&!e.altKey){$('sound').click();return}
  if(e.code==='Space'&&activeTour&&e.target!==$('skip')){e.preventDefault();$('pauseTour').click();return}
 }
 if(['PageDown','ArrowDown','ArrowUp','PageUp','End','Home',' ','Tab','Escape'].includes(e.key))interrupt();
});

/* ---- the router: section hashes, the old links, #incident/<id> and #evidence/<id> ---- */
const ALIAS={overview:'home',demo:'home',use:'setup',examples:'incidents',evidence:'incidents'};
function replaceHash(h){if(location.hash!=='#'+h)try{history.replaceState(null,'','#'+h)}catch{}}
function writeHash(h,push){if(location.hash==='#'+h)return;try{if(push)history.pushState(null,'','#'+h);else history.replaceState(null,'','#'+h)}catch{}}
function route_(hash,push){
 if(hash==='main'){const mn=document.querySelector('main');mn.tabIndex=-1;mn.focus({preventScroll:true});return}
 const m=hash.match(/^(incident|evidence)\/([\w-]+)/);
 if(m){
  const i=window.bridge.indexOf(m[2]);
  if(i<0){jumpTo('incidents');return}
  if(m[1]==='incident'){goCase(i);return}
  if(view!=='incidents')jumpTo('incidents');choose(i);proof(i);writeHash(hash,push);return
 }
 const id=ALIAS[hash]||hash;
 if(!sections.includes(id)){return}
 if(push)writeHash(id,true);
 jumpTo(id);

}
function position(){
 let y=window.scrollY;
 // Collapse offscreen without shifting the section the visitor is reading.
 if(replaying&&!activeTour&&y>=positions.incidents){
  const offset=y-positions.incidents;
  setReplay(false);
  y=positions.incidents+offset;
  window.scrollTo({top:y,behavior:'instant'})
 }
 // Back at the very top, however slowly, the next scroll is ordinary again.
 if(replaying&&!activeTour&&y===0){
  setReplay(false);hard=false
 }
 let oldView=view;view=sections.filter(id=>y+innerHeight*.38>=positions[id]).pop()||'home';
 if(oldView!==view){
  [...nav.children].forEach(a=>{if(a.hash==='#'+view)a.setAttribute('aria-current','location');else a.removeAttribute('aria-current')});
  if(!evidence.open){if(view==='home'&&choice>0)replaceHash('incident/'+runs[choice].id);else replaceHash(view)}
  if(view==='results')$('results').classList.add('visible');
  if(view==='ask'&&!silenceJump)chime(262);
  if(!silenceJump&&enabled){
   if(view==='incidents')tone(329,220,.81,.061,.08,-.22);
   if(view==='results'){tone(330,330,.55,.042,0,-.48);tone(494,494,.68,.038,.125,.48)}
   if(view==='setup')tone(393,196,.58,.062,.05,.25)
  }
  // Leaving the stage for another section ends the review hold and its return.
  if(oldView==='home'&&seenOutcome)pinOutcome()
 }
 inStory=!motion.matches&&(replaying?y<=travel+3:y<positions.incidents);
 goal=replaying&&!motion.matches?clamp(y/travel):0;
 $('top').classList.toggle('shade',y>travel+4||motion.matches&&y>16);
 if(view==='how'&&howDist>1&&!motion.matches){
  if(override!==null&&Math.abs(override-y)>65)override=null;
  if(override===null)selectStep(Math.min(3,Math.floor(clamp((y-howTop)/howDist)*4)))
 }
}
const reveals=new IntersectionObserver(entries=>{
 for(const {target,isIntersecting} of entries){
  if(!isIntersecting)continue;
  if(!motion.matches)target.animate([{opacity:.3,translate:'0 25px'},{opacity:1,translate:'0 0'}],{duration:740,easing:'cubic-bezier(.22,.78,.21,1)'});
  reveals.unobserve(target)
 }
},{threshold:.14});
document.querySelectorAll('.shelf,.libinfo,.results h2,.setup article,.panel,.finale h2,#askForm').forEach(n=>reveals.observe(n));
let mainRingVisible=false;
new IntersectionObserver(es=>{mainRingVisible=es[0].isIntersecting;dirty=true},{rootMargin:'140px'}).observe($('largeOrb'));
function tick(now){
 requestAnimationFrame(tick);if(document.hidden)return;
 const elapsed=lastTick?now-lastTick:16;lastTick=now;
 const dt=Math.min(235,elapsed);
 if(!motion.matches&&inStory)samplePace(elapsed);
 if(touring)runTour(now);
 if(carry)runCarry(now);
 if(returning)return;
 const wasDirty=dirty;
 if(dirty||touring)position();
 // The loop also stays live while the mounted shot differs from the one the
 // scroll asks for: the cut after a camera move needs a frame of its own.
 if(dirty||Math.abs(phase-goal)>.000005||touring||(!paused&&(shutter>0||rolling||inStory&&!motion.matches&&take!==takeAt(phase)))){
   const prev=phase;
   phase=hard||motion.matches?goal:lerp(phase,goal,1-Math.exp(-dt/72));
   if(Math.abs(phase-goal)<.00005)phase=goal;
   render(phase,hard,paused?0:dt);
   const scoring=rolling&&take<=2?Math.min(phase,route<=1?.087*smooth(.31,.85,route):.087+.156*smooth(1,1.86,route)):phase;
   score(scoring,hard?0:phase-prev,inStory);
   dirty=hard=false;
 }
 checkOutcome(now);
 let t=motion.matches?0:now/1000;
 const blend=1-Math.exp(-dt/112);pointerX=lerp(pointerX,tx,blend);pointerY=lerp(pointerY,ty,blend);turn=lerp(turn,drive,blend);if(!orbDrag)drive*=Math.exp(-dt/1780);energy*=Math.exp(-dt/328);
 if(!insideFilm&&((now-lastMini>40&&!motion.matches)||(motion.matches&&wasDirty))){lastMini=now;ring(orbs[2],t,true)}
 if((!motion.matches&&(now-lastLarge>15||rolling||shutter>0))||(motion.matches&&wasDirty)){
   lastLarge=now;
   if(drawer.open)ring(orbs[1],t);else if(mainRingVisible)ring(orbs[0],t);
   if(!drawer.open&&!evidence.open){
     if(inStory&&!motion.matches&&(!paused||wasDirty)){if(phase>.072&&!film.hasAttribute('src'))media();paintSpace(phase,t);}
     if(libraryRig.visible)libraryRig.paint(t,now);
     if(methodRig.visible)methodRig.paint(t,now);
   }
 }
}
window.addEventListener('scroll',()=>dirty=true,{passive:true});
window.addEventListener('resize',()=>{measure();selectCase(choice)});
document.querySelector('.panel details').addEventListener('toggle',measure);
motion.addEventListener('change',()=>{stopTour();setReplay(false);media();measure();selectCase(choice)});
window.addEventListener('hashchange',()=>{
 hard=dirty=true;const h=location.hash.slice(1)||'home';
 // Back/forward and typed hashes land on what the hash names, incident and
 // dialog routes as well as plain sections, without adding a history entry.
 if(/^(incident|evidence)\//.test(h)||ALIAS[h]&&ALIAS[h]!==h){route_(h,false);return}
 const id=ALIAS[h]||h;
 if(!sections.includes(id))return;
 if(id==='home'&&choice>0)goCase(0);
 else if(id!==view||id==='home'&&phase>.003)route_(h,false);
});
function init(){
 if('scrollRestoration' in history)history.scrollRestoration='manual';
 setupLens();
 for(const n of document.querySelectorAll('.shelf i,.method h2 i,.results h2 i,.setup h2 i,.finale h2 i'))stirType(n);
 const hash=location.hash.slice(1);selectCase(0);choose(preview);selectStep(0);setup(0);measure();askFoot();
 const m=hash.match(/^(incident|evidence)\/([\w-]+)/);
 if(m)route_(hash,false);
 else{const id=ALIAS[hash]||hash;if(sections.includes(id)&&id!=='home'){$(id).scrollIntoView({behavior:'instant'});cut()}else{window.scrollTo({top:0,behavior:'instant'})}}
 document.fonts.ready.then(()=>{measure();const id=ALIAS[hash]||hash;if(id!=='home'&&sections.includes(id)&&!touring&&Math.abs(window.scrollY-positions[id])<80)$(id).scrollIntoView({behavior:'instant'})});

 refreshBudget();
 requestAnimationFrame(tick)
}
const moreSize=new ResizeObserver(()=>{if(!activeTour)measure()});
for(const sec of ['setup','incidents','results'])moreSize.observe($(sec));
init();
