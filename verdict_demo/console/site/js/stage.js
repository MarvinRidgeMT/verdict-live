'use strict';
/* The home stage: the replay of one recorded run on a scroll-driven timeline.
   Two timed camera moves (stack → desk → flight), the hardware film, the four
   copy blocks, the guided tour, the review hold and the automatic return home.
   Ported from the approved prototype (Study/app.js, first half); every word
   about a run comes from window.bridge (data.js). */
const film=$('film'),intro=$('intro'),finish=$('finish'),cap=$('caption'),scene=$('scene');
let phase=0,goal=0,choice=0,view='home',inStory=true,silenceJump=false,touring=false,tourStart=0,tourPart=0;
let nowMode='',shot=-1,dirty=true,hard=true,travel=1,howDist=0,howTop=0,ready=false,want=0,pending=false;
const clock=t=>{let n=Math.round(t);return fmt(Math.floor(n/60))+':'+fmt(n%60)};
const spend=i=>runs[i].cost?'$'+runs[i].cost.toFixed(4):'$0';
const mayaLine=i=>good(i)?'Maya can<i>close it.</i>':outcomes[i]==='asked'?'Maya takes<i>over.</i>':'Maya sees<i>the risk.</i>';

const show=(el,a,dy=0)=>{el.style.opacity=a;el.style.translate='0 '+dy+'px';el.style.visibility=a<.001?'hidden':'visible';if(el.inert!==(a<.35))el.inert=a<.35};
// A seek that never completes (a host without Range support leaves the film
// unseekable) hands the stage back to the stills after SEEK_PATIENCE ms.
const SEEK_PATIENCE=1500;
function videoSeek(){
 if(pending&&performance.now()-pending>SEEK_PATIENCE){pending=false;ready=false;dirty=true;return}
 if(!ready||pending||motion.matches||Math.abs(film.currentTime-want)<.014)return;
 pending=performance.now();film.currentTime=Math.min(want,film.duration-.017)
}
film.onloadeddata=()=>{ready=film.seekable.length>0;videoSeek();dirty=true};
film.onseeked=()=>{pending=false;videoSeek()};
film.onerror=()=>{ready=false;dirty=true};
function media(){if(!motion.matches&&!film.hasAttribute('src')&&inStory)film.src='media/sequence.mp4'}
function frameAt(p){
 const keys=[[0,0],[.13,.11],[.27,.16],[.32,.19],[.405,.302],[.467,.347],[.543,.506],[.628,.61],[.73,.72],[.796,.93],[.88,1],[1,1]];
 let i=1;while(i<keys.length-1&&p>keys[i][0])i++;
 const [a,b]=keys[i-1],[x,y]=keys[i],u=range(a,x,p);
 return lerp(b,y,lerp(u,u*u*(3-2*u),.43))
}
// Timed camera moves lead to the flight. The remaining cuts retain the hardware
// sequence's timing. Mount at most one photographed subject at a time.
let take=0,shutter=0,insideFilm=false,writing='',express=false;
const sets=[$('openArt'),$('page'),null,$('lighting'),$('clear')];
const copyBlocks=[intro,scene,cap,finish];
const takeAt=p=>p<.003?0:p<.15?1:p<.285?2:p<.864?3:4;
function leaveStage(){
 stopTour();jumpProgress(.978);$('result').setAttribute('tabindex','-1');$('result').focus({preventScroll:true})
}
// Chapter moments on the outcome card; each seeks the stage to the chapter it names.
const momentPoints=i=>[.112,.355,.458,good(i)?.568:.692];
function refreshMoments(){
 const a=['Alert','Cause','Decision',good(choice)?'Repair':outcomes[choice]==='reverted'?'Rollback':'Review'];
 $('moments').replaceChildren(...a.map((name,i)=>{
  let b=document.createElement('button');b.textContent=name;b.ariaLabel='Revisit '+name;
  b.onclick=()=>{jumpProgress(momentPoints(choice)[i]);$('skip').focus({preventScroll:true})};return b
 }))
}
function revealCopy(node,key){
 if(writing===key)return;const first=!writing;writing=key;
 for(const b of copyBlocks){const lit=b===node;b.hidden=!lit;b.inert=!lit;b.style.visibility=lit?'visible':'hidden';b.style.opacity=lit?1:0;b.getAnimations().forEach(a=>a.cancel())}
 if(!first&&!motion.matches&&!hard&&shutter<.5&&(!rolling||take>2))node.animate([{opacity:.05,translate:'0 13px'},{opacity:1,translate:'0 0'}],{duration:410,easing:'cubic-bezier(.22,.76,.19,1)'})
}
function chromeForFilm(on){
 if(insideFilm===on)return;insideFilm=on;
 const stage=$('stage'),header=$('top');
 document.body.classList.toggle('immersed',on);stage.classList.toggle('cinema',on);
 for(let node of [header,$('tape'),document.querySelector('.bottom'),document.querySelector('.jump')]){node.inert=on;node.hidden=on}
 $('skip').hidden=!on;
 if(on){menu(false);if(document.activeElement?.closest('header,#tape,.bottom'))document.activeElement.blur()}
}
function render(p,snap=false,dt=16){
 const pass=good(choice),phone=mobile(),desired=takeAt(p),out=p>=.946;
 const jump=motion.matches||snap||!inStory;
 if(jump){
   moveCamera(desired,dt,true);take=desired;shutter=0;
   resetCamera()
 }else if(take<=2&&(desired<=2||desired===3&&route<2)){
   // The opening is one continuous camera: a jump to the film travels it in
   // a shorter version, the destination may change at any moment, and
   // reversing runs the camera back from wherever it is.
   express=desired===3;
   moveCamera(desired,dt,false);
   take=Math.round(route);
   if(route===0)resetCamera();
   shutter=Math.max(0,shutter-dt/355)
 }else{
   rolling=false;rate=0;
   if(take!==desired){
     // Return from a later chapter to the opening through a covered cut.
     const closing=desired===4||take===4;
     shutter=clamp(shutter+dt/(Math.abs(take-desired)>1?140:closing?464:express?360:276));
     if(shutter===1){take=desired;express=false;moveCamera(desired,0,true);resetCamera()}
   }else shutter=Math.max(0,shutter-dt/(take===4?620:355))
 }
 const finished=out&&take===4&&shutter===0;
 const sceneOn=!motion.matches&&inStory&&!finished&&(desired>0||take>0||route>0||shutter>.1);
 chromeForFilm(sceneOn);
 const dip=smooth(0,1,shutter),f=frameAt(p);
 const deck=take===4&&!pass?1:take;
 for(const id of [0,1,3,4]){
   const el=sets[id],lit=deck===id;
   if(el.hidden===lit)el.hidden=!lit;
   let visibility=1;
   if(take===0)visibility=1-smooth(.26,.47,route);
   if(take===1)visibility=smooth(.52,.86,route)*(1-smooth(1.16,1.495,route));
   el.style.opacity=lit?(1-dip)*visibility:0
 }
 $('passage').style.opacity=shutter>0?1:0;
 $('world').style.opacity=inStory&&!motion.matches?1-dip:0;
 $('shade').style.opacity=take===2||take===3?(1-dip)*(1-smooth(.745,.788,p))*smooth(1.5,1.92,route):0;
 const center=take===3&&p<.775;
 const srcTime=pass?f:Math.min(f,.548)-.275*smooth(.630,.795,p);
 want=Math.round(srcTime*300)/30;
 if(take===3||take===2&&p>.247)videoSeek();
 const alt=!pass&&p>=.765;
 const offset=!phone&&!pass?smooth(.668,.779,p):0;
 const twoUp=cases[choice][6]==='two';
 $('lighting').classList.toggle('offsetFinal',!ready&&alt&&!twoUp);
 film.style.translate=offset>0?(offset*18)+'% 0':'';
 $('lighting').style.setProperty('--darken',offset);
 let art=alt?cases[choice][6]:f<.156?'main':f<.42?'diag':f<.66?'fix':f<.83?'diag':pass?'done':'diag';
 if(!ready&&$('poster').dataset.img!==art){$('poster').dataset.img=art;$('poster').src=assets[art]}
 const useFilm=ready&&!motion.matches;
 film.style.opacity=useFilm?1:0;$('poster').hidden=useFilm;
 if(phone){
   const k=.448+.276*(1-smooth(.72,.80,p)),ww=$('stage').clientWidth,bw=Math.max(ww,$('stage').clientHeight*k*16/9);
   $('lighting').style.height=k*100+'%';
   const focus=.67-.16*pulse(.01,.19,.72,.916,srcTime)+.023*pulse(.33,.5,.66,.8,srcTime);
   const pos=(bw>ww?clamp((bw*focus-ww/2)/(bw-ww)):.5)*100+'% center';
   film.style.objectPosition=pos;$('poster').style.objectPosition=alt?'87% center':pos
 }else{$('lighting').style.height='';film.style.objectPosition='';$('poster').style.objectPosition=''}
 const cool=pass?smooth(.779,.888,srcTime):0;
 $('lighting').style.filter=cool>.001?'hue-rotate('+Math.round(cool*41)+'deg) saturate('+(1-.56*cool)+') brightness('+(1-.08*cool)+')':'';
 const mode=take===4?'after':take===3?'result':'before';
 if(mode!==nowMode){
   nowMode=mode;
   $('sceneTag').textContent='On call   /   Illustrated replay';
   $('chapterTitle').innerHTML='Maya gets<i>the alert.</i>';
   $('chapterCopy').textContent=details[choice][1];$('footnote').hidden=true;
   $('resultLabel').textContent=mode==='after'?'Recorded outcome   /   '+labels[choice]:labels[choice];
   $('result').innerHTML=mode==='after'?mayaLine(choice):cases[choice][4].replace(/ (\w+\.)/,'<i>$1</i>');
   $('outcome').textContent=mode==='after'?details[choice][5]:resultLines[choice];
 }
 const s=take===2?0:p<.408?1:p<.508?2:p<.638?3:4;
 if(shot!==s){
  shot=s;const d=details[choice],m=middle[choice],r=runs[choice],v=verifyLines[choice];
  const last=pass&&r.window!==null?['Verification',r.window+' seconds','Independent checks watch for another failure.']
   :Array.isArray(v)?['Verification',v[0],v[1]]
   :['Review',cases[choice][4],cases[choice][5]];
  const captions=[['Trace the alert',caption1[choice],d[2]],m.slice(0,3),['Decision',d[3],d[4]],m.slice(3,6),last];
  const lines=captions[s];
  $('tag').textContent=fmt(s+1)+'  /  '+lines[0];$('num').textContent=lines[1];$('explain').textContent=lines[2];
 }
 const block=take===0?intro:take===1?scene:take===2||center?cap:finish;
 revealCopy(block,[choice,take,block===cap?s:block.id].join('/'));
 const opacity=(1-smooth(.02,.83,shutter))*(take<=2?openingInk():1);
 block.style.opacity=String(opacity);
 block.style.translate=take<=2&&rolling?'0 '+((Math.round(route)-route)*52)+'px':'';
 block.inert=opacity<.52||take===0&&sceneOn;
 $('receipt').hidden=!finished;
 finish.classList.toggle('afterword',take===4);finish.classList.toggle('present',finished);$('receipt').inert=!finished;
 $('tour').hidden=activeTour;$('arrows').hidden=activeTour;
 const dockSound=scrollY>travel+5&&!activeTour,homeNode=dockSound?$('rightNav'):$('tape');
 if($('sound').parentElement!==homeNode){
  if(dockSound)homeNode.prepend($('sound'));else homeNode.append($('sound'))
 }
 $('tape').classList.toggle('atHome',take===0&&!activeTour);
 document.querySelector('.infoRow').hidden=take!==0;
 if(take===0)$('crumb').textContent=fmt(choice+1)+(innerWidth<414?'/'+fmt(COUNT):' / '+fmt(COUNT))+(innerWidth<=800?'':'　 '+names[choice]);
 $('tools').hidden=take!==0;
}
const {caption1,resultLines}=window.bridge;
function selectCase(i){
 choice=i;shot=-1;nowMode='';const c=cases[i];
 $('head').innerHTML=c[0]+'<i>'+c[1]+'</i>';
 const long=(c[0]+' '+c[1]).length>22;
 $('head').style.fontSize=!i?'':mobile()?'min(12vw,7svh)':long?'min(5.86vw,12vh)':'min(6.75vw,13vh)';
 $('lead').textContent=c[2];
 $('reading').innerHTML='<h2>'+names[i]+'</h2><p>'+c[3]+'</p><p>'+action[i]+'</p><p>'+c[5]+'</p><button class="cta" id="readProof">View evidence ↗</button>';
 $('readProof').onclick=()=>proof(i);refreshMoments();stirType($('head').querySelector('i'));render(phase,true);measure();
 if(view==='home')writeHash(i===0&&phase<.003?'home':'incident/'+runs[i].id)
}
$('prev').onclick=()=>selectCase((choice+COUNT-1)%COUNT);$('next').onclick=()=>selectCase((choice+1)%COUNT);
$('evidenceBtn').onclick=()=>proof(choice);
$('skip').onclick=leaveStage;
// Only explicit replay actions expand the hero into a scroll timeline.
let replaying=false;
function setReplay(on){
 if(replaying===on)return;
 replaying=on;
 $('home').classList.toggle('replaying',on);
 measure();
}
$('enter').onclick=()=>{
 if(motion.matches){$('reading').scrollIntoView();return}
 stopTour();setReplay(true);hard=false;
 window.scrollTo({top:travel*.104,behavior:'instant'})
};
function jumpProgress(p){stopTour();cut();setReplay(p>0&&!motion.matches);window.scrollTo({top:travel*p,behavior:'instant'});goal=phase=p;render(p,true);dirty=true}
let quietTimer;
function cut(){hard=true;silenceJump=true;carry=null;restAt=0;clearTimeout(quietTimer);quietTimer=setTimeout(()=>silenceJump=false,670)}
function jumpTo(id){
 stopTour();cut();menu(false);if(drawer.open)closeDrawer();if(evidence.open)evidence.close();
 const n=$(id); if(!n)return;
 setReplay(false);
 writeHash(id,true);
 n.scrollIntoView({behavior:'instant'});n.tabIndex=-1;n.focus({preventScroll:true});dirty=true;
}
function goCase(i){
 selectCase(i);choose(i);jumpTo('home');jumpProgress(0);$('head').focus({preventScroll:true});writeHash(i===0?'home':'incident/'+runs[i].id,true)
}
// Use ordinary DOM letters. The accessible word remains a single label.
function stirType(word){
 if(!word||word.dataset.split)return;
 const txt=word.textContent;word.dataset.split='yes';word.classList.add('living');
 const ink=document.createElement('span');ink.ariaHidden='true';ink.className='ink';
 const sr=document.createElement('span');sr.className='visuallyHidden';sr.textContent=txt;
 for(let i=0;i<txt.length;i++){
  let ch=document.createElement('span');ch.textContent=txt[i]===' '?' ':txt[i];ch.style.setProperty('--d',i*26+'ms');ink.append(ch);
 }
 word.replaceChildren(ink,sr);
 word.onpointerenter=()=>{
  if(motion.matches)return;
  if(word.closest('.finale'))energy=1;
  if(word.closest('.library'))libraryRig.spin(1);
  if(word.closest('.method'))methodRig.spin(-1);
  for(const [i,ch]of [...ink.children].entries()){
   ch.getAnimations().forEach(a=>a.cancel());
   ch.animate([{translate:'0 0'},{translate:'0 -.065em',color:'#ffd5a0',offset:.4},{translate:'0 0'}],{delay:22*i,duration:485,easing:'cubic-bezier(.3,0,.19,1)'})
  }
 }
}
const artwork=$('openArt').firstElementChild;
$('stage').addEventListener('pointermove',e=>{
 if(motion.matches||e.pointerType!=='mouse'||phase>.095)return;
 const x=e.clientX/innerWidth-.5,y=e.clientY/innerHeight-.5;
 artwork.style.setProperty('--look',x*10+'px '+y*7+'px')
});
$('stage').addEventListener('pointerleave',()=>artwork.style.removeProperty('--look'));

/* ---- the guided tour, the review hold and the automatic return home ---- */
const sections=['home','incidents','how','results','setup','ask'];
let positions={},points=[],lastTick=0,lastMini=0,lastLarge=0,paused=false,activeTour=false;
function measure(){
 travel=Math.max(1,$('home').offsetHeight-$('stage').offsetHeight);
 howDist=Math.max(1,$('how').offsetHeight-$('method').offsetHeight);
 sections.forEach(id=>positions[id]=$(id).getBoundingClientRect().top+window.scrollY);
 howTop=positions.how;
 // The guided incident ends where the manual replay ends. The rest of the
 // page remains reachable through normal scrolling and navigation.
 points=[[0,0],[1.65,0],[4.45,.063],[8.45,.147],[11.15,.193],[13.1,.247],[15.4,.328],[17.2,.377],[19.5,.439],[22.2,.483],[24.5,.548],[27,.597],[29.5,.67],[32.1,.736],[34.7,.81],[36.1,.858],[38.6,.916],[40.4,.974]].map(([t,f])=>[t,travel*f]);
 dirty=hard=true
}
function tourUI(){
 $('pauseTour').hidden=!activeTour;$('pauseTour').textContent=paused?'▷ Resume':'Ⅱ Pause tour';$('tape').classList.toggle('touring',activeTour);dirty=true
}
function stopTour(){if(!activeTour)return;activeTour=touring=paused=false;tourPart=0;tourUI()}
function startTour(){
 if(motion.matches)return;
 setReplay(true);measure();tourStart=performance.now();activeTour=touring=true;paused=false;override=null;tourPart=0;tourUI()
}
$('tour').onclick=startTour;
$('pauseTour').onclick=()=>{
 if(paused){tourStart=performance.now()-tourPart*1000;paused=false;touring=true}
 else{paused=true;touring=false}
 tourUI()
};
// Any gesture of the visitor's ends the guided tour and the settling drift.
function interrupt(){stopTour();carry=null;restAt=0}
for(const eventName of ['touchstart','pointerdown','wheel']){
 addEventListener(eventName,e=>{if(e.target.closest?.('#tape'))return;interrupt()},{passive:true})
}
// Give Maya's outcome time to read. Scrolling beyond it, choosing Stay,
// opening evidence, or navigating the site cancels the automatic return.
let returning=false,remaining=0,seenOutcome=false,pinned=false,endStamp=0,settledAt=0;
const holdFor=3000;
// A stop on the final hardware result is the end of the story for many
// visitors. After an idle beat the last check is carried back to the desk:
// the page drifts into Maya's closing shot, then the usual settling and
// return take over. Scrolling, a control or a new section ends the drift.
let carry=null,restAt=0,carryU=0,carryTop=0;
function runCarry(now){
 if(Math.abs(scrollY-carryTop)>1.5){carry=null;carryU=0;return}
 const u=clamp((now-carry.start)/carry.duration);
 carryU=u;carryTop=Math.round(lerp(carry.from,carry.to,u*u*(3-2*u)));
 window.scrollTo({top:carryTop,behavior:'instant'});dirty=true;
 if(u>=1){carry=null;carryU=0}
}
function pinOutcome(){
 if(seenOutcome){
  pinned=true;$('stay').hidden=true;remaining=0
 }
}
$('stay').onclick=()=>{pinOutcome();$('result').tabIndex=-1;$('result').focus({preventScroll:true})};
document.addEventListener('visibilitychange',()=>{endStamp=settledAt=lastTick=0});
function checkOutcome(now){
 let elapsed=endStamp?now-endStamp:0;endStamp=now;
 const resting=take===3&&inStory&&!activeTour&&phase>=.775&&phase<.864&&shutter===0&&
   Math.abs(goal-phase)<.0003&&!evidence.open&&!drawer.open&&!motion.matches&&!carry&&!returning;
 if(!resting)restAt=0;
 else if(!restAt)restAt=now;
 else if(now-restAt>=3000){
   restAt=0;carryTop=scrollY;carry={from:scrollY,to:travel*.905,start:now,duration:1500}
 }
 // If the last portrait is the user's last scroll stop, let it settle
 // into the outcome on its own. Continuing to scroll remains native.
 const settled=take===4&&inStory&&!activeTour&&phase>=.864&&goal<.946&&
   shutter===0&&Math.abs(goal-phase)<.0003&&!evidence.open&&!drawer.open&&!motion.matches;
 if(!settled)settledAt=0;
 else if(!settledAt)settledAt=now;
 else if(now-settledAt>=2550){
   settledAt=0;window.scrollTo({top:travel*.972,behavior:'instant'});dirty=true
 }

 const end=inStory&&!motion.matches&&take===4&&!$('receipt').hidden&&!activeTour;
 if(!end){
  if(seenOutcome)$('stay').hidden=true;
  if(phase<.946||activeTour)seenOutcome=pinned=false;
  else if(!inStory&&phase>=.94)pinned=true;
  return
 }
 if(!seenOutcome){seenOutcome=true;remaining=holdFor;endStamp=now;elapsed=0}
 if(drawer.open||evidence.open||$('nav').classList.contains('open'))pinOutcome();
 if(pinned||returning)return;
 $('stay').hidden=false;
 remaining-=elapsed;
 $('stay').style.setProperty('--home',clamp(remaining/holdFor)*360+'deg');
 const left='Returning home in '+Math.max(1,Math.ceil(remaining/1000))+' s   ·   Stay here';
 if($('stayText').textContent!==left)$('stayText').textContent=left;
 if(remaining<=0)returnHome()
}
// Only an intentional interaction keeps the outcome: a control, a link, a
// dialog or the navigation. A click on empty background does not.
document.addEventListener('pointerdown',e=>{
 if(e.target.closest('#stay'))return;
 if(e.target.closest('button,a,input,select,textarea,summary,dialog,nav,header,#tape,.bottom,.jump'))pinOutcome()
},{passive:true});
document.addEventListener('keydown',e=>{if(e.key==='Tab'&&seenOutcome)pinOutcome()});
function returnHome(){
 if(returning||motion.matches||drawer.open||evidence.open)return;
 returning=true;stopTour();pinned=true;$('stay').hidden=true;
 const veil=$('homeFade');
 const fade=veil.animate([{opacity:0},{opacity:1}],{duration:440,fill:'forwards',easing:'ease-in-out'});
 fade.finished.then(()=>{
   cut();menu(false);override=null;setReplay(false);
   window.scrollTo({top:0,behavior:'instant'});
   writeHash(choice===0?'home':'incident/'+runs[choice].id);
   goal=phase=0;position();render(0,true);score(0,0,true);
   $('head').focus({preventScroll:true});dirty=hard=true;returning=false;
   seenOutcome=pinned=false;remaining=0;fade.cancel();
   veil.animate([{opacity:1},{opacity:0}],{duration:690,easing:'ease-out'})
 })
}
function runTour(now){
 const endTime=points[points.length-1][0];
 tourPart=Math.min(endTime,(now-tourStart)/1000);let n=1;
 while(n<points.length-1&&points[n][0]<tourPart)n++;
 const [a,b]=points[n-1],[d,e]=points[n],u=range(a,d,tourPart),g=lerp(u,smooth(a,d,tourPart),.64);
 const dest=lerp(b,e,g);if(Math.abs(dest-scrollY)>.49)window.scrollTo({top:dest,behavior:'instant'});
 if(tourPart>=endTime)stopTour()
}
