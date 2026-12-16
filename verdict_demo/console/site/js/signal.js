'use strict';
/* Ported from the approved prototype (Study/signal.js).
 *
 * A single continuous camera for the opening. Units 0, 1 and 2 are the
 * stack, the workstation, and the existing flight. Track the requested
 * shot independently of scroll velocity, including when reversing.
 */
let route=0, rolling=false, rate=0;
// Adapt the decorative drawing budget, never the length of a shot or
// the resolution of the underlying photo / video / text.
let lightMode=false,lateFrames=0;
function samplePace(ms){
 if(lightMode)return;
 if(ms>34)lateFrames++;else if(ms<24)lateFrames=Math.max(0,lateFrames-1);
 if(lateFrames>5)lightMode=true
}
function moveCamera(target,dt,snap){
 const aim=Math.min(target,2), diff=aim-route;
 if(snap || Math.abs(diff)<.00001){
  rate=0;route=aim;rolling=false;return
 }
 const seconds=dt*.001;
 // A jump straight to the film still travels the opening: the split and the
 // passage, a readable beat at Maya's desk, then the opening into the field.
 const speed=(target>2?(route<.86?1.1:route<1.14?.3:1.45):Math.abs(diff)>1.12?.80:target===2&&route>.878&&route<1.12?.21:route<1?.446:.501);
 rate=lerp(rate,Math.sign(diff)*speed,1-Math.exp(-seconds/.087));
 const step=rate*seconds;
 if(Math.sign(step)===Math.sign(diff)&&Math.abs(step)>=Math.abs(diff)){
  rate=0;route=aim
 }else route=clamp((route+step)/2)*2;
 rolling=route!==aim
}
function openingInk(){
 return 1-smooth(.015,.24,Math.abs(route-Math.round(route)))
}
function resetCamera(){
 const hero=$('openArt');
 hero.style.transform='';hero.classList.remove('separated');
 $('page').style.transform='';$('clear').style.transform='';
}
function setupLens(){
 const field=$('openArt').firstElementChild;
 const flap=field.firstElementChild.cloneNode(false);
 flap.className='under';field.append(flap)
}
// Project the seam in the source photograph through its actual responsive crop.
function splitStack(w,h,q){
 const hero=$('openArt'),field=hero.firstElementChild;
 const port=mobile();
 if(q>=.469)return {x:w*(.5+lookX*.048),y:h*(port?.36:.466),gap:h,sw:w,sh:h};
 const fw=field.offsetWidth,fh=field.offsetHeight;
 const left=port?w*.5-fw*.67:0;
 const top=port?hero.offsetTop+hero.offsetHeight*.52-fh*.5:(h-fh)*.5;
 const ax=left+.684*fw,ay=top+.582*fh;
 const zoom=smooth(0,.555,q),s=1+zoom*zoom*3.9;
 const x=lerp(ax,w*(.5+lookX*.048),smooth(.035,.57,q));
 const y=lerp(ay,h*(port?.36:.466),smooth(.02,.52,q));
 const gap=fh*.19*smooth(.028,.412,q);
 hero.style.transformOrigin=ax+'px '+(ay-hero.offsetTop)+'px';
 hero.style.transform='translate3d('+(x-ax)+'px,'+(y-ay)+'px,0) scale('+s+')';
 hero.classList.toggle('separated',gap>.05);
 hero.style.setProperty('--part',gap+'px');
 return {x,y,gap:gap*s,sw:fw*s,sh:fh*s}
}
function frameDesk(w,h,p,t,after=false){
 // Work in the 1672 x 941 portrait coordinates. Keep the glass, the
 // travelling highlight, and the reflection on the iris registered.
 const clear=after&&good(choice),port=mobile(),el=$(clear?'clear':'page'),ph=port?.65*h:h;
 const aspect=port?(clear?.862:.84):h<=570&&w>h?.75:clear&&w/h<=1.26?.79:.67;
 const f=Math.max(w/1672,ph/941),L=(w-1672*f)*aspect,T=(ph-941*f)/2;
 const baseX=L+994*f,baseY=T+396*f;
 const arriving=after?0:1-smooth(.55,1,route),exiting=after?0:smooth(1,1.68,route);
 const push=after?1-smooth(.86,.965,p):smooth(.033,.154,p),quiet=1-arriving-exiting;
 const s=1.032+.061*push+.37*arriving+.98*exiting+.006*sin(t*.71);
 const dx=lookX*.018*w*quiet+Math.sin(t*.23)*w*.004;
 const dy=lookY*.016*ph*quiet+Math.cos(t*.38)*ph*.004;
 const centerX=lerp(baseX+dx,w*.5,arriving+exiting);
 const centerY=lerp(baseY+dy,h*(port?.36:.461),arriving+exiting);
 const x=Math.max(w-(w-baseX)*s,Math.min(baseX*s,centerX));
 const y=Math.min(baseY*s,Math.max(h-(h-baseY)*s,centerY));
 el.style.transformOrigin=baseX+'px '+baseY+'px';
 el.style.transform='translate3d('+(x-baseX)+'px,'+(y-baseY)+'px,0) scale('+s+')';
 return {x,y,f:f*s}
}
function segment(c,x,y,X,Y,color,width){
 c.beginPath();c.moveTo(x,y);c.lineTo(X,Y);c.lineWidth=width;c.strokeStyle=color;c.stroke()
}
function spark(c,x,y,r,energy,blue=false){
 glow(c,x,y,Math.max(.1,r*6),energy,blue);
 dot(c,x,y,r*.65,blue?rgb(220,242,255,energy):rgb(255,235,199,energy))
}
function flare(c,x,y,r,a){
 pool(c,x,y,r*2.4,r*.038,[255,133,44],a*.67);
 pool(c,x,y,r*.54,r*.023,[255,230,157],a*.89);
 glow(c,x,y,r*.515,a*.76);glow(c,x,y,r*.16,a);
 dot(c,x,y,r*.014,rgb(255,248,232,a))
}
// A passage between two machined surfaces. Perspective is shared by the
// etched lanes, contacts and light packets. The lens passes through its end.
function channel(c,w,h,q,t,geom,desk){
 const port=mobile(),v=smooth(.1,.9,q),exit=smooth(.52,1,q);
 const {x:fromX,y:fromY,gap,sw,sh}=geom;
 const x=lerp(fromX,desk.x,exit),y=lerp(fromY,desk.y,exit);
 const size=Math.min(w,h),r=size*.33;
 c.save();
 if(q<.42){
  const a=gap+size*.004;
  c.beginPath();
  for(const d of [-1,1]){
   const flip=-d;
   for(const u of [-1.6,-.289,-.034,-.013,.017,.036,.254,1.6]){
    const pos=u*flip;
    const offset=Math.max(0,Math.abs(pos)-.012)*(pos>0?.53:.385);
    c.lineTo(x+pos*sw,y-offset*sh+a*d)
   }
  }
  c.closePath();c.clip()
 }
 // Once the camera clears the plates they pass behind the viewer.
 c.globalAlpha=smooth(.02,.25,q)*(1-smooth(.53,.87,q));
 let fog=c.createLinearGradient(0,0,0,h);
 fog.addColorStop(0,'#122235');fog.addColorStop(.39,'#060a11');fog.addColorStop(.56,'#0d0b0a');fog.addColorStop(1,'#161518');
 c.fillStyle=fog;c.fillRect(0,0,w,h);
 if(q<.42){
  // One amber trace runs along the seam, seen only through the gap, so it
  // passes behind the middle plate as the stack separates.
  const a=gap+size*.004,seamY=pos=>y-Math.max(0,Math.abs(pos)-.012)*(pos>0?.53:.385)*sh+a*.35;
  const k=((t*.17)%1)*1.3-.65,tail=k-.16,ink=smooth(.05,.2,q)*(1-smooth(.3,.42,q));
  const G=c.createLinearGradient(x+tail*sw,0,x+k*sw,0);G.addColorStop(0,rgb(...hotInk,0));G.addColorStop(1,rgb(...hotInk,.5*ink));
  c.save();c.globalCompositeOperation='lighter';c.beginPath();
  for(let i=0;i<=8;i++){const pos=lerp(tail,k,i/8);c.lineTo(x+pos*sw,seamY(pos))}
  c.strokeStyle=G;c.lineWidth=1.3;c.stroke();spark(c,x+k*sw,seamY(k),1.4,.8*ink);c.restore()
 }
 c.translate(x,y);c.rotate((-.16+.245*v+.04*lookX)*sin(q*PI));
 c.globalCompositeOperation='lighter';
 c.globalAlpha=smooth(.01,.16,q)*(1-smooth(.63,.96,q));
 pool(c,0,0,w*.74,h*.48,[188,67,14],.34);
 pool(c,0,0,w*.43,h*.15,[255,112,16],.51);
 pool(c,-w*.38,-h*.38,w*.42,h*.35,[51,99,154],.56);
 const tilt=lookX*.18+.05*sin(4*q),lift=exit*exit*.62;
 const count=lightMode?18:port?24:39,advance=2*v+.052*t;
 for(const side of [-1,1]){
  // Foreshortened graphite flutes with intermittent copper traces.
  for(let j=-count;j<=count;j++){
   const yaw=(j+.19*sin(4.2*j))*(lightMode?.143:.072)+tilt;
   const temp=j%5===0?coldInk:hotInk;
   const tick=Math.abs(sin(j*41.612+side*3.74));
   const k=.12+.72*tick*tick;
   const Y=side*(.24+lift+.018*cos(j*2.1));
   const end=3.65, start=.026+.056*tick+lift*1.16;
   const path=(l,b=0)=>[h*(yaw+b)*l,h*Y*l];
   const a=path(start),b=path(end),line=c.createLinearGradient(...a,...b);
   line.addColorStop(0,rgb(...temp,0));line.addColorStop(.075,rgb(...temp,.36*k));
   line.addColorStop(.32,rgb(...temp,.51*k));line.addColorStop(.78,rgb(...temp,.08));
   line.addColorStop(1,rgb(...temp,0));
   segment(c,...a,...b,line,.55+.75*tick);
   segment(c,...path(start,.018),...path(end,.018),rgb(144,186,231,.08),1.1);
   for(let i=0;i<4;i++){
    const d=(i+((advance+.9*tick+side*9+.09*j)%1))/4;
    const z=.062/(1.012-d)+lift;
    if(z<start||z>3.62)continue;
    const A=path(z),B=path(z*(1+.094+.18*tick));
    const gain=clamp((z-start)*9)*k;
    segment(c,...A,...B,rgb(...temp,.65*gain),.72+1.28*z);
    if((j+i)%3===0){
     const E=path(z*1.11,.045);
     segment(c,...B,...E,rgb(...temp,.4*gain),.84);
     segment(c,...E,...path(z*1.35,.045),rgb(...temp,.46*gain),.87);
     dot(c,...E,.56+1.55*z,rgb(234,219,186,.63*gain))
    }
    if(i===3&&j%3===0)spark(c,...A,1+2*z,gain,j%5===0)
   }
  }
 }
 // The suspended signal leaves the contact and moves towards the monitor.
 for(let j=1;j<(lightMode?62:121);j++){
  const z=(j*.61803399+v*1.49+t*.043)%1,theta=j*2.39;
  const K=.031/(1.012-z),px=cos(theta)*w*K,py=sin(theta)*h*K*.44;
  const cold=j%6===1;
  segment(c,px,py,px*(1+K*.35),py*(1+K*.35),cold?rgb(154,207,250,.7):warm(.62),.35+K);
  if(j%3===0)spark(c,px,py,.45+K,.76,cold)
 }
 c.restore();
 c.save();c.globalCompositeOperation='lighter';
 flare(c,x,y,r*(.48+sin(q*PI)*.55+.58*pulse(.48,.7,.73,.91,q)),pulse(0,.15,.71,1,q));
 c.restore()
}
// The desk is a lit environment. All local light sources and window
// details are placed in the same camera space as the monitor and face.
function nightShift(c,frame,t,closed,alpha,react=1){
 const {x,y,f}=frame;
 if(alpha<=.001)return;
 const beat=closed?.42+.2*sin(t*.91):.36+.27*sin(t*2.09)+.38*Math.pow(.5+.5*cos(t*4.18),5);
 const tint=closed?[116,202,255]:[255,136,43];
 c.save();c.translate(x,y);c.scale(f,f);c.translate(-994,-396);
 c.globalAlpha=alpha;c.globalCompositeOperation='lighter';
 const eye=closed?1377:1247,eyeY=closed?335:344;
 const lamp=closed?1543:1515;
 pool(c,eye-45,eyeY+18,209,149,[68,152,245],.105+.16*beat);
 pool(c,eye-62,eyeY+41,171,154,tint,.026+.13*beat);
 pool(c,lamp,230,161,253,hotInk,.058+.027*sin(.71*t));
 pool(c,1047,489,62,322,[52,138,210],.065+.12*beat);
 for(const [a,b] of [[eye,eyeY],closed?[1333,342]:[1179,353]]){
  glow(c,a,b,9,.25+.45*beat,true);
  segment(c,a-2,b+1,a+2,b+1,rgb(...tint,.27*beat),1.2)
 }
 // The alert is the cause of the action: it lands on the monitor rim, runs
 // along the rim, crosses her face and lifts the eye nearest the screen. The
 // verified check echoes the same path in cool light. Light only: the portrait
 // itself never warps.
 const land=sin(PI*clamp(react/.28)),run=smooth(.06,.62,react),face=pulse(.14,.42,.5,.9,react);
 const lift=closed?smooth(.2,.5,react)*(1-.55*smooth(.7,1,react)):pulse(.1,.3,.6,.95,react);
 if(land>.001){pool(c,994,396,48,48,tint,.62*land);glow(c,994,396,14,land,closed);dot(c,994,396,2.2,rgb(255,247,230,land))}
 if(run>.001&&run<.999){
  const yy=396+388*run,xx=995+.086*(yy-325),amp=sin(PI*run);
  pool(c,xx,yy,28,120,tint,.55*amp);segment(c,xx-1,yy-30,xx+3,yy+30,rgb(...tint,.95*amp),1.9)
 }
 if(face>.001)pool(c,(closed?1290:1150)+135*smooth(.14,.9,react),closed?400:415,70,150,tint,.11*face);
 const near=closed?[1333,342]:[1179,353];
 if(lift>.001){
  glow(c,near[0],near[1],12,.5*lift,closed);pool(c,near[0]-6,near[1]+30,110,120,tint,.09*lift);
  // The catchlight slides towards the screen: a glance, without warping the eye.
  segment(c,near[0]-2-2.5*lift,near[1]+1,near[0]+2-2.5*lift,near[1]+1,rgb(255,250,240,.5*lift),1.3)
 }
 const puff=closed?pulse(.3,.6,.7,1,react):0;
 if(puff>.001)pool(c,1307,525,40,30,tint,.12*puff);
 // Thin edge on the glass and a pulse climbing towards the alert.
 for(let j=0;j<2;j++){
  const step=(t*(closed?.17:.38)+j*.5)%1,yy=784-459*step;
  const xx=995+.086*(yy-325);
  const amp=Math.sin(step*PI);
  pool(c,xx,yy,23,99,tint,.35*amp);
  segment(c,xx,yy,xx+4,yy+46,rgb(...tint,.69*amp),1.55)
 }
 // Rain is confined to the window behind the monitor, away from her face.
 for(let i=0;i<99;i++){
  const a=seedPoints[i],z=a[2],X=690+a[0]*(closed?580:417)+lookX*14*z;
  const H=X>1020?(closed?506:388):310;
  const Y=(H*(a[1]+z)+t*(20+92*z))%H;
  const opacity=(.025+.096*z)*sin(Y/H*PI);
  segment(c,X,Y,X-1.7*z,Y+7+z*19,rgb(129,182,228,opacity),.5+z*.82)
 }
 // Reflections at three different distances beyond the window.
 for(let i=0;i<34;i++){
  const [x0,y0,z]=seedPoints[i],X=751+x0*(closed?507:332)+lookX*44*z;
  const Y=32+y0*238+lookY*28*z+sin(t*.23+z*26)*3;
  const bright=(.54+.4*sin(t*(.4+z)+i*4.71))*(.28+z*.69);
  const ink=i%3===1?hotInk:coldInk;
  pool(c,X,Y,11+22*z,11+22*z,ink,.14*bright);
  dot(c,X,Y,2+9*z,rgb(...ink,.078*bright))
 }
 if(closed){
  // A warm cup on the last shot. The wisps disperse as they rise.
  for(let i=0;i<19;i++){
   const lane=i%3,s=i*.317,offset=19*lane-17;
   c.beginPath();
   for(let k=0;k<32;k++){
    let u=k/31,A=t*.96-u*5+s*.37;
    const xx=1307+offset+5*sin(s)+u*(13*sin(A)+11*cos(1.61*A)+7*sin(3*A+s*.34)-21);
    c.lineTo(xx,525-u*(85+6*lane+sin(s)*12)*(1+.22*puff))
   }
   const steam=c.createLinearGradient(0,525,0,427);
   steam.addColorStop(0,rgb(209,236,255,0));steam.addColorStop(.32,rgb(209,236,255,.025*(1+2*puff)));steam.addColorStop(1,rgb(209,236,255,0));
   c.lineWidth=3+i%5;c.strokeStyle=steam;c.stroke()
  }
 }
 c.restore()
}
// Thin filaments approach from the foreground. The packets run along
// their exact paths so that the reflections arrive with the alert.
function feed(c,w,h,frame,t,closed,a){
 if(a<=.001)return;
 const {x,y}=frame,port=mobile(),r=Math.min(w*.48,h*.65);
 c.save();c.globalCompositeOperation='lighter';c.globalAlpha=a;
 const light=closed?[142,211,255]:hotInk;
 const rhythm=closed?.64+.12*sin(t):.65+.32*sin(t*2.09);
 pool(c,x,y,r*.48,r*.48,light,.21*rhythm);
 pool(c,x,y,r*.46,r*.035,light,.29*rhythm);
 for(let j=0;j<23;j+=lightMode?2:1){
  const k=(j-11)/11,blue=closed||j%5===2,angle=k*1.65+t*(closed?.17:.31);
  const density=(j%4===0?.55:.29)*(.6+.37*cos(j+t*.57));
  const color=blue?coldInk:hotInk;
  function point(u){
   const z=1/(1.12-.95*u),bend=u*(.83+.22*cos(t*.39));
   const sweep=port?.42:.64;
   const X=x-r*u*z*(sweep+k*.089+cos(angle+u*3.4)*.21)+lookX*44*u*z;
   const Y=y+r*(u*.83+sin(PI*u)*.12+(sin(angle+u*4.11)*.136+k*.094)*bend*z)+lookY*35*u*z;
   return [X,Y]
  }
  const grad=c.createLinearGradient(x,y,x-r*.48,y+r*.54);
  grad.addColorStop(0,rgb(...color,.47));grad.addColorStop(.36,rgb(...color,density));grad.addColorStop(1,rgb(...color,.018));
  c.strokeStyle=grad;c.lineWidth=j%4?.58:.96;
  c.beginPath();for(let i=0;i<=56;i++)c.lineTo(...point(i/56));c.stroke();
  for(let i=0;i<3;i++){
   const z=(i+((j*.618+t*(closed?.17:.48)*(1+.10*(j%4)))%1))/3,u=closed?z:1-z;
   const p=point(u),tail=point(u+(closed?-.021:.021));
   const lum=(1-smooth(.35,.77,u))*(j%3?.69:.97);
   if(lum<.02)continue;
   segment(c,...p,...tail,rgb(...color,lum*.7),.89+u);
   spark(c,...p,(1+u*2.3)*(.79+.21*sin(t*2+j)),lum,blue)
  }
 }
 // Tiny, defocused points drift through the foreground at different depths.
 for(let i=1;i<103;i++){
  const [x0,y0,z]=seedPoints[i],xx=(x0*w+lookX*49*z+w)%w;
  const yy=((y0*h-t*(2+8*z)+lookY*44*z)%h+h)%h;
  const gain=smooth(.34,.56,xx/w)*(1-smooth(.65,.78,xx/w))*(.5+.45*cos(i*11.7+t*.72));
  if(gain<.02)continue;
  if(i%7===0)pool(c,xx,yy,3+z*12,3+z*12,light,gain*.3);
  else dot(c,xx,yy,.35+z*.95,rgb(...(i%3?light:coldInk),gain*.7))
 }
 c.restore()
}
// A projected rotating bundle, aligned with the source of the alert. On
// the push in, the camera levels and passes through its open center.
function aperture(c,w,h,desk,t,u,alpha,closed,p){
 if(alpha<=.001)return;
 const port=mobile(),entry=smooth(.04,.73,u),open=smooth(.54,1,u);
 const step=range(.15,.3,p);
 const ox=w*(.5+.075*sin(step*6.2)),oy=h*((port?.354:.412)+.05*cos(step*6));
 const x=lerp(desk.x,ox,entry),y=lerp(desk.y,oy,entry);
 const R=Math.min(h,w),s=R*((port?.109:.093)+entry*.181+open*open*.91);
 const strength=closed?.6:1,spin=t*(closed?.135:.318)+3.5*u;
 const tilt=(1-entry)*(1.11+lookY*.36)+entry*.14;
 const roll=-.96+lookX*.37+u*1.76;
 const count=lightMode?13:mobile()?16:23;
 c.save();c.translate(x,y);c.rotate(roll);
 c.globalCompositeOperation='lighter';c.globalAlpha=alpha;
 const accent=closed?[169,217,255]:[255,159,65];
 pool(c,0,0,s*2.36,s*1.51,accent,.096*strength);
 if(!closed)flare(c,0,0,Math.min(R*.45,s*1.23),.65+.18*cos(t*2.09));
 else {pool(c,0,0,s*.8,s*.55,coldInk,.17);spark(c,0,0,3.75,.9,true)}
 const ct=cos(tilt),st=sin(tilt);
 for(let j=0;j<count;j++){
  const k=(j-(count-1)/2)/count,phase=k*PI*1.4;
  const col=closed||j%6===2?coldInk:hotInk;
  const radius=1+k*.41+sin(phase*4.3+spin)*.05;
  const focus=(.4+.59*(.5+.5*cos(phase*3.1+spin*1.87)));
  function vertex(theta){
   const wobble=sin(theta*3+phase*2+spin)*.059+cos(2*theta+spin*1.3)*.054;
   const r=radius+wobble,px=cos(theta)*r,py=sin(theta)*r;
   const pz=k*.45+.22*sin(2*theta+phase+spin)+.09*cos(5*theta-phase-spin);
   const depth=py*st+pz*ct;
   const mag=s/(1+.29*depth);
   return [px*mag,(py*ct-pz*st)*mag]
  }
  c.strokeStyle=rgb(...col,(j%4===2?.58:.24)*focus*strength);c.lineWidth=.45+focus*.46;
  c.beginPath();
  for(let i=0;i<=96;i+=lightMode?2:1){
   const point=vertex(i/96*TAU);
   if(i%3===1)dotOnCurve(c,point,.58+.38*entry,rgb(...col,.56*focus));
   c.lineTo(...point)
  }
  c.stroke();
  const theta=j*2.39+spin*(1.82+.12*(j%3));
  const P=vertex(theta);
  spark(c,...P,(1.21+entry)*focus,.82,col===coldInk);
  if(j%3===1)segment(c,...P,...vertex(theta-.098),rgb(...col,.8),.89)
 }
 // Four short-lived restart signals on the first alert. Verified runs
 // use the actual number of passed checks, settling into a quiet orbit.
 const n=closed?((runs[choice].checks||[]).length||1):(window.bridge.restarts[choice]||1);
 for(let i=0;i<n;i++){
   const a=i*TAU/n+spin*1.62,z=1+.29*sin(a)*st;
   const X=cos(a)*s/z,Y=sin(a)*s*ct/z;
   glow(c,X,Y,(closed?9:18+12*entry)/z,.83,closed);
   dot(c,X,Y,(closed?1.33:1.72+entry)/z,'#fff7e2')
 }
 c.restore()
}
function dotOnCurve(c,p,size,ink){
 c.fillStyle=ink;c.fillRect(p[0]-size/2,p[1]-size/2,size,size)
}
// The alert lands at route .94; the reaction runs with the camera or, when the
// camera rests at the desk, with time. Reversing below .9 arms it again.
let landedAt=-1,arrivedAt=-1;
function openingFrame(c,w,h,p,t){
 const u=clamp(route-1),desk=frameDesk(w,h,p,t);
 if(route<.995){
  const geom=splitStack(w,h,route);
  if(route>0)channel(c,w,h,route,t,geom,desk)
 }
 if(route<.57)return;
 const appear=smooth(.57,.94,route),remain=1-smooth(.14,.55,u);
 if(route>=.94){if(landedAt<0)landedAt=t}else if(route<.9)landedAt=-1;
 const react=clamp(Math.max((route-.94)/.46,landedAt<0?0:(t-landedAt)/1.3));
 nightShift(c,desk,t,false,appear*remain,react);
 const converge=smooth(.04,.73,u),arc=range(.15,.3,p);
 const joint={x:lerp(desk.x,w*(.5+.075*sin(arc*6.2)),converge),
              y:lerp(desk.y,h*((mobile()?.354:.412)+.05*cos(arc*6)),converge)};
 feed(c,w,h,joint,t,false,appear*(1-smooth(.23,.68,u)));
 if(u>.35){
  c.save();c.globalAlpha=smooth(.35,.85,u);
  topography(c,w,h,t,p);world(p,t,c,w,h,true);dust(c,w,h,t,.88);c.restore()
 }
 aperture(c,w,h,desk,t,u,smooth(.64,1,route)*(1-smooth(.68,1,u)),false,p)
}
function endFrame(c,w,h,p,t){
 const pass=good(choice),frame=frameDesk(w,h,p,t,true);
 if(arrivedAt<0)arrivedAt=t;
 nightShift(c,frame,t,pass,1,clamp((t-arrivedAt)/1.6));
 feed(c,w,h,frame,t,pass,.81);
 aperture(c,w,h,frame,t,0,.83,pass,p)
}
// Distant moving filaments and edge light continue in the hardware shots.
// Leave the surface and the lower caption area clear.
function horizon(c,w,h,p,t){
 const cool=good(choice)?smooth(.723,.81,p):0;
 const col=mixColor([255,156,65],[164,223,255],cool);
 const port=mobile(),ph=port?h*(.70-.26*smooth(.72,.809,p)):h;
 const o=good(choice)?smooth(.741,.814,p):0,x0=w*(.53+o*.153);
 const strength=.86+.18*cos(t*.5);
 c.save();c.globalCompositeOperation='lighter';
 pool(c,x0,ph*.034,w*.55,ph*.33,coldInk,.105);
 pool(c,w*.96,ph*.43,w*.27,ph*.54,col,.119*strength);
 pool(c,w*.06,ph*.58,w*.32,ph*.51,coldInk,.107*(1-.8*o));
 for(let j=0;j<26;j+=lightMode?2:1){
  const z=(j/26+t*.009+p*.31)%1;
  const side=j%2===0?1:-1,a=(.245+.11*sin(4*z+t*.22))*(1-.32*o);
  const ink=j%5===2?col:coldInk;
  const G=c.createLinearGradient(0,0,w,0);
  G.addColorStop(0,rgb(...ink,a));G.addColorStop(.37,rgb(...ink,a*.11));G.addColorStop(.7,rgb(...ink,a*.27));G.addColorStop(1,rgb(...ink,a));
  const at=q=>{
   const X=w*(q+.043*(z-.5)*lookX),edge=Math.pow(Math.abs(q*2-1),2);
   return [X,ph*(.066+.063*cos(3*q+2*z+t*.11)+(.11+edge*.38)*z*z+.035*side*sin(q*4+z+.23*t)-.041*z+lookY*.036*z),edge]
  };
  c.beginPath();c.strokeStyle=G;c.lineWidth=.6;
  for(let k=0;k<=66;k++){
   const [X,Y,edge]=at(k/66);
   c.lineTo(X,Y);
   if(k%3===1&&j%3===0)dotOnCurve(c,[X,Y],1.13,rgb(...ink,(.07+.4*edge)*strength));
  }
  c.stroke();
  // At verification, each passing check sends a soft reflection along the rim.
  if(cool>0&&cool<1&&j%5===2){
   const q=clamp(cool*1.35-.09*(j%4)),[X,Y]=at(q),lum=sin(PI*q)*.9;
   if(lum>.02){segment(c,...at(Math.max(0,q-.05)),X,Y,rgb(...coldInk,.6*lum),1.1);spark(c,X,Y,1.2,lum,true)}
  }
 }
 // The last cool check travels towards Maya's desk when the story settles.
 if(carryU>0){
  const e=carryU*carryU*(3-2*carryU),x=lerp(w*.8,w*(port?.36:.615),e),y=lerp(ph*.66,h*(port?.288:.42),e)-ph*.12*sin(PI*e);
  const ink=good(choice)?coldInk:hotInk;
  for(let i=1;i<6;i++){const b=Math.max(0,e-.03*i),bx=lerp(w*.8,w*(port?.36:.615),b),by=lerp(ph*.66,h*(port?.288:.42),b)-ph*.12*sin(PI*b);dot(c,bx,by,1.6-.2*i,rgb(...ink,.5-.08*i))}
  glow(c,x,y,16,.9,good(choice));spark(c,x,y,2.4,1,good(choice))
 }
 for(let i=0;i<119;i++){
  const [b,a,z]=seedPoints[i],edge=(i%2?.93:.07);
  const x=w*(edge+(b-.5)*.29+lookX*.031*z+.027*sin(a*12+t*.16)),y=ph*((a*1.16+t*(.008+.019*z))%1)*.77;
  const brightness=(.48+.41*sin(i+t*.84))*(i%2?1:1-.64*o);
  const cold=i%3!==1||cool>.6;
  if(i%6===3)spark(c,x,y,.7+z*1.31,brightness,cold);
  else dot(c,x,y,.38+z*.78,rgb(...(cold?coldInk:col),brightness*.7))
 }
 c.restore()
}
