'use strict';
/* The drawing engine of the stage: helpers, the orb rings, the particle world and
   the Web Audio score. Ported from the approved prototype; the data arrays it drew
   from now come from bridge.js (window.bridge), built from data.js. */
const $=id=>document.getElementById(id);
const motionQuery=matchMedia('(prefers-reduced-motion: reduce)');
const STATIC=/[?&]static=1/.test(location.search);
if(STATIC)document.documentElement.classList.add("static");
// One switch for "do not animate": the OS preference or ?static=1 for review.
const motion={get matches(){return motionQuery.matches||STATIC},addEventListener:(t,f)=>motionQuery.addEventListener(t,f)};
const assets={main:'media/main.webp',two:'media/two.webp',diag:'media/diag.webp',fix:'media/fix.webp',done:'media/done.webp'};
const {runs,names,cases,middle,storyTitle,action,details,notes,signals,decisions,verifyLines,labels,outcomes,cap:capital,word}=window.bridge;
const COUNT=runs.length;
const good=i=>window.bridge.good(i);
const isLive=i=>window.bridge.isLive(i);
const clamp=x=>Math.min(1,Math.max(0,x));
const smooth=(a,b,p)=>{let x=clamp((p-a)/(b-a));return x*x*(3-2*x)};
const PI=Math.PI,TAU=2*PI,sin=Math.sin,cos=Math.cos;
const range=(a,b,x)=>clamp((x-a)/(b-a));
const pulse=(a,b,c,d,t)=>smooth(a,b,t)-smooth(c,d,t);
const mobile=()=>innerWidth<=800 && innerHeight>570;
const fmt=i=>String(i).padStart(2,'0');
const lerp=(a,b,x)=>a+(b-a)*x;
const rgb=(r,g,b,a)=>'rgba('+r+','+g+','+b+','+clamp(a)+')';
const warm=(a)=>rgb(255,159,64,a);
function fit(canvas,limit=1.65){
 const ctx=canvas.getContext('2d'),s=Math.min(devicePixelRatio||1,limit),w=canvas.clientWidth,h=canvas.clientHeight;
 if(canvas.width!==Math.round(w*s)||canvas.height!==Math.round(h*s)){canvas.width=Math.round(w*s);canvas.height=Math.round(h*s)}
 ctx.setTransform(s,0,0,s,0,0);ctx.clearRect(0,0,w,h);return [ctx,w,h];
}
function glow(c,x,y,r,a=1,cold=false){
 if(r<.1)return;
 const g=c.createRadialGradient(x,y,0,x,y,r);
 g.addColorStop(0,rgb(255,249,226,a));g.addColorStop(.09,cold?rgb(158,201,255,.86*a):warm(.94*a));
 g.addColorStop(.32,cold?rgb(70,137,204,.25*a):rgb(255,113,6,.29*a));
 g.addColorStop(1,cold?'#62769900':'#ff700000');c.fillStyle=g;c.fillRect(x-r,y-r,2*r,2*r)
}
function dot(c,x,y,r,col){c.fillStyle=col;c.beginPath();c.arc(x,y,Math.max(.15,r),0,TAU);c.fill()}
let energy=0, tx=0,ty=0, pointerX=0,pointerY=0,typing=false,thinking=false,turn=0,drive=0;
let orbDrag=false;
const orbs=[$('largeOrb'),$('chatOrb'),$('smallOrb')];
for(const el of orbs.slice(0,2)){
 let startX=0,base=0;
 el.onpointerdown=e=>{startX=e.clientX;base=drive;orbDrag=true;el.setPointerCapture(e.pointerId);energy=1};
 el.onpointermove=e=>{
  let r=el.getBoundingClientRect();
  tx=clamp((e.clientX-r.x)/r.width)*2-1;ty=clamp((e.clientY-r.y)/r.height)*2-1;
  if(el.hasPointerCapture(e.pointerId)){drive=base+(e.clientX-startX)*.013;energy=.95}
 };
 el.onpointerleave=()=>{tx=ty=0};el.onlostpointercapture=()=>{orbDrag=false;tx=ty=0};
}
$('launch').addEventListener('pointerenter',()=>energy=.66);
for(const e of [$('message'),$('askText')]){
 e.onfocus=()=>{typing=true;energy=.42};e.onblur=()=>typing=false;e.oninput=()=>energy=Math.min(1,energy+.33)
}
// A bundle of independently displaced, perspective-projected 3D curves.
function ring(el,time,mini=false){
 const [c,w,h]=fit(el,2);if(w<4||h<4)return;
 const r=Math.min(w*(mini?.37:.285),h*(mini?.423:.374)),x=w*.5,y=h*.49;
 const power=motion.matches?0:energy+(typing?.14:0)+(thinking?.5:0);
 const pitch=.09+.22*sin(.54*time)+pointerY*.60, yaw=.28*sin(.33*time)+pointerX*.65+(mini?0:turn);
 const sy=sin(yaw),cy=cos(yaw),sx=sin(pitch),cx=cos(pitch);
 c.globalCompositeOperation='lighter';c.lineCap='round';
 const threads=mini?7:52,points=mini?45:154;
 function proj(a,b,z){
   const q=a*cy+z*sy,d=z*cy-a*sy,v=b*cx-d*sx,dep=d*cx+b*sx,k=4.8/(4.8-dep);
   return [x+q*r*k,y+v*r*k,dep]
 }
 for(let j=0;j<threads;j++){
  const offs=j/threads*TAU, seed=sin(offs),cross=cos(offs),time1=time*.49+offs*.08;
  let grad=c.createLinearGradient(x-r,y-r,x+r,y+r);
  const a=mini?.5:.226+.072*sin(offs*3+time)+.04*power;
  grad.addColorStop(0,rgb(208,221,255,a*.43));grad.addColorStop(.24,rgb(255,153,57,a*1.4));grad.addColorStop(.5,rgb(249,238,210,a*.78));grad.addColorStop(.73,rgb(255,176,90,a*1.35));grad.addColorStop(1,rgb(222,233,255,a*.57));
  c.lineWidth=mini?.63:.54+.26*cross*cross;c.strokeStyle=grad;c.beginPath();
  for(let i=0;i<=points;i++){
   const b=i/points*TAU,f=b*3+time1,twist=2*b-.36*time;
   let R=.965+.072*sin(f)+.054*cos(b*2-time*.58)+(.167+.047*power)*cos(twist+.56)*seed+.024*cross*sin(f)+.06*power*sin(5*b+time*3);
   const z=.32*cos(f)+.19*sin(twist-.56)*seed+.076*cross+.09*power*sin(4*b-time*2);
   const [u,v]=proj(R*cos(b),R*sin(b),z);
   if(i)c.lineTo(u,v);else c.moveTo(u,v)
  }c.stroke();
 }
 if(!mini){
  const angle=-.28+.05*sin(time*.47)+.11*pointerY;
  c.save();c.translate(x,y);c.rotate(angle);
  const ra=Math.min(.456*w,r*1.83),rb=r*(.36+.06*sin(time*.52));
  c.beginPath();c.ellipse(0,0,ra,rb,0,0,TAU);c.strokeStyle=warm(.84);c.lineWidth=.9;c.setLineDash([1.6,1.15]);c.stroke();c.setLineDash([]);
  const t=time*.47+.64+power*.09,px=ra*cos(t),py=rb*sin(t);
  glow(c,px,py,Math.max(6,r*.193),1);dot(c,px,py,Math.max(1.5,r*.021),'#fffde5');c.restore();
  for(let j=0;j<4;j++){const b=TAU*j/4+.32*time,R=.947+.08*sin(b*3+time*.49);const [u,v,d]=proj(R*cos(b),R*sin(b),.32*cos(3*b+time*.49));glow(c,u,v,r*.16,.35+(.3+d)*.32,j===3)}
 }
 c.globalCompositeOperation='source-over'
}
function world(p,t,c,w,h,flying=take===2){
 const port=mobile(),f=want/10;
 // Match the camera in Render/scene.cpp, then compensate for the cinema crop.
 const ease=(a,b)=>{const u=range(a,b,f);return u*u*u*(10+u*(-15+6*u))};
 const follow=good(choice)?ease(.723,.910):0;
 const macro=ease(.318,.507)-ease(.625,.804);
 const lens=port?.5:innerWidth/innerHeight<=1.62?.55:.67;
 const full=Math.max(w,h*16/9);
 const cx=flying?.5:(1289-302*(1-follow)+32*macro)/1920;
 const x=port||flying?w*.5:full*cx-lens*(full-w);
 const y=h*(port?.354-.1*smooth(.72,.8,p):.412+.059*follow),r=Math.min(w*.36,h*.298);
 const flight=flying?1:0;
 const verify=pulse(.63,.687,.746,.808,p);
 const guard=pulse(.396,.437,.468,.513,p);
 c.globalCompositeOperation='lighter';
 if(flight>0){
  const u=range(.15,.3,p);
  const ox=x+sin(u*6.2)*w*.075,oy=y+.05*h*cos(6*u);
  glow(c,ox,oy,r*1.22,.24*flight);glow(c,ox,oy,r*.33,.47*flight);
  c.save();c.translate(ox,oy);c.rotate(-.44+.62*u);
  for(let j=0;j<78;j++){
   const a=j*2.399963+.15*sin(j+t*.124),b=sin(a),s=cos(a),cold=j%5===0;
   const amp=r*(.09+.095*(1+sin(j*13)));
   function pos(z){const inv=1/(.024+z),phase=2*z+u*4.8+.11*t;
    return [(amp*s+.34*amp*sin(phase+j*.32))*inv,(amp*b+.22*amp*cos(phase*2+j*.47))*inv*.73]}
   let grad=c.createLinearGradient(0,0,s*w*.42,b*h*.52);
   grad.addColorStop(0,warm(flight*.03));grad.addColorStop(.54,cold?rgb(176,213,255,flight*.26):warm(flight*(.19+.09*b)));grad.addColorStop(1,warm(.055*flight));
   c.strokeStyle=grad;c.lineWidth=.48+.74*(1+cos(j*71))*.5;c.beginPath();
   for(let k=0;k<=52;k++){let z=.01+3*k*k/2704;const q=pos(z);if(k===0)c.moveTo(...q);else c.lineTo(...q)}c.stroke();
   const z=1-((j*.618+t*(.045+.024*(j%3))+1.61*u)%1);
   const q=pos(z),v=pos(z+.008+.044*z);
   c.strokeStyle=cold?rgb(198,220,255,flight*.72):rgb(255,204,144,flight*.91);c.lineWidth=.45+1.05*(1-z);c.beginPath();c.moveTo(...v);c.lineTo(...q);c.stroke();glow(c,q[0],q[1],1.2+9*(1-z),flight*.7,cold);
  }
  c.restore()
 }
 if(guard>0||verify>0){
  const isV=verify>0,amt=isV?verify:guard,checks=isV?runs[choice].checks:null,nn=checks?checks.length:6,alpha=range(.643,.741,p);
  const rad=r*(isV?1.05-.172*follow:1.18);
  c.save();c.translate(x,y);c.scale(1,isV?1:.55);c.rotate(isV?-.02:-.29);c.setLineDash([1,5]);c.lineWidth=1;
  for(const n of [1,1.08]){c.strokeStyle=warm(.55*amt);c.beginPath();c.arc(0,0,n*rad,0,TAU);c.stroke()}
  c.setLineDash([]);
  for(let j=0;j<nn;j++){
    let a=j*TAU/nn-PI/2+(isV?0:t*.23),q=rad*cos(a),v=rad*sin(a),active=!!checks?.[j]?.[1]&&j<Math.floor(alpha*(nn+1));
    glow(c,q,v,amt*r*.097,amt,active);dot(c,q,v,1.4+1.45*amt,rgb(255,239,210,amt))
  }
  if(isV){c.strokeStyle=rgb(255,192,111,.84*amt);c.lineWidth=1.4;c.beginPath();c.arc(0,0,rad,-PI/2,alpha*TAU-PI/2);c.stroke()}
  c.restore()
 }
 c.globalCompositeOperation='source-over';
}
// Original stereo score. A held chord changes with scene, while motion excites filtered air.
let ac,bus,air,band,wind,beds=[],enabled=false,lastCue=-10,sonicIndex=0,quiet=false;
function panNode(p){
 if(!ac.createStereoPanner)return bus;
 let node=ac.createStereoPanner();node.pan.value=p;node.connect(bus);return node
}
function tone(f,to,dur,gain,delay=0,pan=0,type='sine'){
 if(!enabled||ac.state!=='running'||document.hidden||quiet)return;
 const o=ac.createOscillator(),g=ac.createGain(),at=ac.currentTime+delay;
 o.type=type;o.frequency.setValueAtTime(f,at);o.frequency.exponentialRampToValueAtTime(to,at+dur);
 g.gain.setValueAtTime(.00001,at);g.gain.exponentialRampToValueAtTime(gain,at+Math.min(.044,dur*.12));g.gain.exponentialRampToValueAtTime(.00001,at+dur);
 o.connect(g);g.connect(panNode(pan));o.start(at);o.stop(at+dur+.01)
}
function chime(base=392){tone(base,base,1.1,.079,0,-.21);tone(base*1.502,base*1.5,1.5,.048,.102,.38)}
function initSound(){
 ac=new (window.AudioContext||window.webkitAudioContext)();
 const comp=ac.createDynamicsCompressor();comp.connect(ac.destination);bus=ac.createGain();bus.gain.value=0;bus.connect(comp);
 for(const [f,pan] of [[65.4,-.18],[130.85,.23],[195.95,-.63],[261.6,.68],[329.6,-.29],[391.8,.52]]){
  const o=ac.createOscillator(),g=ac.createGain(),v=ac.createOscillator(),a=ac.createGain();
  o.frequency.value=f;v.frequency.value=.07+f/5900;a.gain.value=.16;v.connect(a);a.connect(o.frequency);v.start();g.gain.value=.001;o.connect(g);g.connect(panNode(pan));o.start();beds.push(g)
 }
 const n=ac.sampleRate*5,buf=ac.createBuffer(2,n,ac.sampleRate);
 for(let k=0;k<2;k++){const data=buf.getChannelData(k);for(let i=0;i<n;i++)data[i]=Math.random()*2-1}
 wind=ac.createBufferSource();wind.buffer=buf;wind.loop=true;
 air=ac.createGain();air.gain.value=0;band=ac.createBiquadFilter();band.type='bandpass';band.frequency.value=480;band.Q.value=.94;wind.connect(band);band.connect(air);air.connect(bus);wind.start();
}
const cuePoints=[.012,.172,.301,.415,.527,.651,.777,.887];
function score(p,delta,inside){
 if(!enabled||!ac||ac.state!=='running')return;
 const now=ac.currentTime,level=inside?(quiet?.18:1):0;
 let s=sonicIndex;
 while(s<cuePoints.length&&p>cuePoints[s]+.006)s++;
 while(s>0&&p<cuePoints[s-1]-.006)s--;
 const chords=[[5,3,1,0,0,0],[2,2,1,0,0,0],[7,4,3,2,1,0],[4,3,1,1,0,2],[4,1,2,0,2,0],[6,4,1,2,0,2],[3,2,3,1,2,0],[4,4,2,1,3,1],[2,2,1,1,1,0]];
 beds.forEach((g,i)=>g.gain.setTargetAtTime(level*chords[s][i]*.009,now,.45));
 const speed=clamp(Math.abs(delta)*168);
 band.frequency.setTargetAtTime(305+460*(s===2)+speed*1020,now,.071);
 air.gain.cancelScheduledValues(now);air.gain.setTargetAtTime(level*.108*speed,now,.056);air.gain.setTargetAtTime(0,now+.08,.19);
 if(s!==sonicIndex&&inside&&Math.abs(s-sonicIndex)===1&&now-lastCue>.32&&!silenceJump){
  if(s<sonicIndex)tone(329,86,.7,.068,0,-.3);
  else if(s===1){tone(523,490,.34,.075);tone(523,490,.47,.062,.22)}
  else if(s===2){tone(65,196,1.95,.123);tone(180,554,1.19,.044,.18,.53)}
  else if(s===3){tone(135,48,1.2,.21);tone(1001,740,.26,.04,.08,-.4)}
  else if(s===4){tone(331,330,.66,.056);tone(493,491,.71,.068,.12,.43)}
  else if(s===5&&!good(choice)){tone(293,164,.55,.062,0,-.24);tone(220,123,.65,.039,.1,.24)}
  else if(s===5){tone(1321,165,.17,.069);tone(155,51,.79,.19,.01)}
  else if(s===6&&!good(choice))tone(261,196,.7,.067);
  else if(s===6){for(let j=0;j<3;j++)tone(393+j*65,392+j*65,.69,.036,j*.17,j*.46-.46)}
  else if(s===7){if(good(choice))chime(392);else tone(294,220,.94,.079)}
  else tone(262,261,1.45,.053);
  lastCue=now
 }
 sonicIndex=s
}
$('sound').onclick=async()=>{
 try{
  if(!ac)initSound();
  if(enabled){enabled=false;bus.gain.setTargetAtTime(0,ac.currentTime,.033);setTimeout(()=>{if(!enabled)ac.suspend()},240)}
  else{await ac.resume();enabled=ac.state==='running';bus.gain.setTargetAtTime(.81,ac.currentTime,.045);sonicIndex=cuePoints.filter(t=>phase>t).length;chime(330);score(phase,0,inStory)}
  $('sound').setAttribute('aria-pressed',String(enabled));$('soundLabel').textContent=enabled?'Sound on':'Sound off'
 }catch{$('soundLabel').textContent='Unavailable'}
};
document.addEventListener('visibilitychange',()=>{if(document.hidden)stopTour();if(!enabled)return;if(document.hidden)ac.suspend();else ac.resume().then(()=>score(phase,0,inStory)).catch(()=>{})});
