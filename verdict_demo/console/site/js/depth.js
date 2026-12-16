'use strict';
/* Ported from the approved prototype (Study/depth.js): the particle field, the
   passage canvas and the drawn two- and four-plate models. */
const mixColor=(a,b,k)=>a.map((v,i)=>Math.round(lerp(v,b[i],k)));
const coldInk=[156,198,249],hotInk=[255,146,43];
function pool(ctx,x,y,w,h,col,alpha){
 if(alpha<.001||w<.25||h<.25)return;
 ctx.save();ctx.translate(x,y);ctx.scale(w,h);let g=ctx.createRadialGradient(0,0,0,0,0,1);
 for(let [p,m] of [[0,1],[.27,.57],[.6,.17],[1,0]])g.addColorStop(p,rgb(...col,m*alpha));
 ctx.fillStyle=g;ctx.fillRect(-1,-1,2,2);ctx.restore();
}
const seedPoints=Array.from({length:190},(_,i)=>[(i*.618033988)%1,(.5+.5*sin(i*44.473)),(i*317.91)%1]);
let lookX=0,lookY=0,palmX=0,palmY=0;
addEventListener('pointermove',e=>{if(e.pointerType!=='mouse')return;palmX=e.clientX/innerWidth-.5;palmY=e.clientY/innerHeight-.5},{passive:true});
function dust(c,w,h,t,str=1){
 for(let i=0;i<seedPoints.length;i++){
  const [x,y,z]=seedPoints[i];
  const k=(i%5===0?1:.7)*str*(.4+.37*sin(t*.53+x*34+y*25));
  const X=x*w+sin(t*.15+y*45)*14+lookX*36*z,Y=(h*(.06+.9*y)-t*2.3*(z+.26)+h*12)%h+lookY*z*33;
  if(k>.006){c.fillStyle=i%4?rgb(176,210,251,k*.81):rgb(255,172,96,k);const r=.55+z*1.27;c.fillRect(X,Y,r,r)}
 }
}
function beam(c,w,h,a,hi,tilt,time){
 const cx=w*(.55+tilt*.22),cy=h*hi;
 c.save();c.translate(cx,cy);c.rotate(-.12+tilt*.063);
 c.globalCompositeOperation='lighter';
 pool(c,0,0,w*.74,h*.27,hotInk,a*.14);
 pool(c,0,0,w*.72,h*.071,[255,121,16],a*.63);
 pool(c,0,0,w*.19,h*.014,[255,203,136],a*.94);
 for(let j=-14;j<=14;j++){
  const s=j/14;
  c.lineWidth=j?.7:1.7;
  let stroke=c.createLinearGradient(-w*.76,0,w*.58,0);
  stroke.addColorStop(0,warm(0));stroke.addColorStop(.56,rgb(255,214,162,(j?.12:.93)*a));stroke.addColorStop(1,warm(0));
  c.strokeStyle=stroke;c.beginPath();
  for(let n=0;n<=80;n++){
   const dx=(n/80-.56)*1.65,dy=(.135+.21*s)*dx*dx+.009*s+.029*s*sin(dx*7+time*.44);
   c.lineTo(w*dx,h*dy)
  }c.stroke();
 }
 glow(c,0,0,Math.min(w,h)*.14,a);c.restore()
}
function topography(c,w,h,t,p){
 const pt=mobile(),u=range(.145,.303,p),base=pt?.354:.426;
 const x0=.5+.06*sin(u*5)+lookX*.053,y0=base+.026*cos(u*TAU)+lookY*.066;
 c.save();c.globalCompositeOperation='lighter';
 pool(c,w*.27,h*.2,w*.73,h*.63,[22,54,93],.71);
 pool(c,w*.86,h*.5,w*.47,h*.65,[88,42,18],.62);
 pool(c,w*x0,h*y0,.26*w,.22*h,[255,125,34],.31);
 for(let j=0;j<31;j++){
  let z=(j/31+t*.010+u*.36)%1,scale=.05+z*z*1.27;
  const strength=Math.min(1,(1-z)*9);
  let xs=[],ys=[];
  for(let k=0;k<=92;k++){
   const q=k/92,xx=(q-.5)*1.13;
   const rack=.128+.15*sin(6*xx+.4+t*.20)+.107*cos(xx*9-z*2.3+t*.31)+.049*sin(xx*17+z*6+t*.18);
   const y=y0+(.39+ rack)*scale-.13*xx;
   xs.push(w*(x0+xx*(.12+1.57*z)));ys.push(h*y)
  }
  const cold=j%6===2;
  c.strokeStyle=rgb(...(cold?coldInk:hotInk),strength*(.043+.14*z));c.lineWidth=.65;
  c.beginPath();for(let k=0;k<xs.length;k++)c.lineTo(xs[k],ys[k]);c.stroke();
  for(let k=1;k<xs.length;k+=2){
   let lum=(.4+.4*cos(t*.86+j*.44+k*.47))*strength;
   c.fillStyle=rgb(...(k%6===3?coldInk:hotInk),lum*.95);
   let size=1.15*z+.52;c.fillRect(xs[k],ys[k],size,size);
  }
 }
 c.restore()
}
let lastPaint=-1,lastSpace=0;
function paintSpace(p,t){
 const stamp=t*1000;
 if(!shutter&&!rolling&&lastPaint===take&&take===0&&stamp-lastSpace<40)return;
 lastPaint=take;lastSpace=stamp;
 lookX+=(palmX-lookX)*.06;lookY+=(palmY-lookY)*.06;
 if(shutter>0){
  const [c,w,h]=fit($('passage'),1.24),k=(take===takeAt(p)?1:-1)*(1-shutter);
  if(take===4||takeAt(p)===4){
   // Carry the last check across the cut, onto the glass at Maya's desk.
   const pass=good(choice),y=h*(mobile()?.288:.42),x=w*(mobile()?.36:.615);
   const radius=Math.min(w,h)*(.205+.18*k);
   c.globalCompositeOperation='lighter';
   pool(c,x,y,w*.67,h*.64,pass?coldInk:hotInk,.12*shutter);
   for(let i=0;i<75;i++){
    const angle=i*2.4+t*.53,rr=radius*(.95+.12*sin(i*36+t*1.27));
    spark(c,x+rr*cos(angle),y+rr*sin(angle)*.72,.51+i%4*.37,shutter*.9,pass)
   }
   glow(c,x,y,radius*.88,.56*shutter,pass)
  }else beam(c,w,h,shutter*shutter,.45+k*.19,k,t)
 }
 const [c,w,h]=fit($('world'),lightMode?(mobile()?.95:.77):1.24);
 if(take<=2&&route>0&&route<2){openingFrame(c,w,h,p,t);return}
 if(take===2){topography(c,w,h,t,p);world(p,t,c,w,h);dust(c,w,h,t,.88)}
 if(take===3){
  c.save();c.globalCompositeOperation='lighter';pool(c,w*.1,0,w*.9,h*.84,coldInk,.098);
  pool(c,w*.89,h*.63,w*.43,h*.37,hotInk,.063);c.restore();
  horizon(c,w,h,p,t);dust(c,w,h,t,.51);world(p,t,c,w,h)
 }
 if(take===0){
   const k=mobile()?.31:.66;
   dust(c,w,h,t,k*.28);
   if(!mobile()){
    const u=.5+.5*sin(t*.34),x=w*(.405+.539*u),y=h*(.881-.334*u*u+.002*sin(u*4));
    glow(c,x,y,20,.6);dot(c,x,y,1.6,'#ffdaa2')
   }
 }
 if(take===4)endFrame(c,w,h,p,t);else arrivedAt=-1
}
// A movable, perspective-projected solid. All corners, edges, paths and hits use
// the same camera. Rebuild only the selected objects. No 2-D card rotation.
function rounded(x,y,r,n=8){
 const path=[];
 for(let j=0;j<4;j++){
  const xx=(j===0||j===3?1:-1)*(x-r),yy=(j<2?1:-1)*(y-r);
  for(let a=0;a<=n;a++){
   const t=PI/2*(j+a/n);path.push([xx+r*cos(t),yy+r*sin(t)])
  }
 }
 return path
}
const shell=rounded(1.09,.866,.144),edgeIn=rounded(1.065,.841,.134),seam=rounded(.95,.724,.118),die=rounded(.365,.29,.042);
function linePath(pts,close=true){
 let curve=new Path2D();curve.moveTo(...pts[0]);
 for(let n=1;n<pts.length;n++)curve.lineTo(...pts[n]);if(close)curve.closePath();return curve
}
function solidGradient(c,p,q,colors){
 const g=c.createLinearGradient(...p,...q);
 colors.forEach(([s,col])=>g.addColorStop(s,col));return g
}
function stripe(c,path,col,w){c.strokeStyle=col;c.lineWidth=w;c.stroke(path)}
function wash(c,path,col){c.fillStyle=col;c.fill(path)}
function makeFinish(){
 const mat=document.createElement('canvas');mat.width=512;mat.height=512;
 const c=mat.getContext('2d'),data=c.createImageData(512,512);let a=3;
 const next=()=>{a=(a*16807)%2147483647;return a/2147483647};
 for(let j=0;j<512;j++){
  const bias=next()*3;for(let x=0;x<512;x++){
   const i=4*(512*j+x);data.data[i]=data.data[i+1]=data.data[i+2]=next()>.53?245:12;data.data[i+3]=next()*10+bias
  }
 }
 c.putImageData(data,0,0);
 return mat
}
const brushed=makeFinish();
const fluting=document.createElement('canvas');
fluting.width=4;fluting.height=8;
{
 const c=fluting.getContext('2d');
 c.fillStyle='#ffffff17';c.fillRect(0,0,1,8);
 c.fillStyle='#02040a35';c.fillRect(2,0,1,8)
}
function makeRig(canvas,method){
 const ctx=canvas.getContext('2d',{alpha:true});
 const aim={x:0,y:0,spin:0},drag={id:null,x:0,y:0,moved:false,spin:0};
 let active=method?0:2,hot=-1,lastTime=0,x=0,y=0,spin=0,force=0,current=0,heat=[1,0,0,0],track=[],boxes=[],anchor=null,grad=null,groove=null;
 let visible=false,forcePaint=true;
 // lid displacement, lift, twist, lateral offset, front light, internal crystal
 const compositions=[[0,.425,-.10,.03,1,1],[.12,.62,.46,.22,.97,.23],[.14,.57,.48,.457,.92,0],[-.13,.455,-.39,.1,.65,.31],[.15,.72,-.43,-.24,.87,.17],[0,.275,.13,.013,.34,.98],[.04,.69,-.16,.39,.75,0]];
 let pose=[...compositions[active]];
 const api={
  visible:false,hit:()=>{},
  setStep(i){if(i!==active){active=i;hot=-1;force=1;forcePaint=true}if(motion.matches&&api.visible)api.paint(0,0,true)},
  highlight(i){hot=i;forcePaint=true;if(motion.matches&&api.visible)api.paint(0,0,true)},
  spin(k){aim.spin+=k*.48;force=1},
  paint(t,when,instant=false){
   if(!ctx)return;
   const still=motion.matches;
   if(still&&!forcePaint&&!instant)return;
   const activeMotion=force>.02||Math.abs(aim.spin-spin)>.003||Math.abs(aim.x-x)+Math.abs(aim.y-y)>.012||Math.abs(current-(hot<0?active:hot))>.003;
   if(!still&&!forcePaint&&when-lastTime<(activeMotion?(mobile()?24:14):32))return;
   const dt=lastTime?Math.min(68,when-lastTime):60;
   lastTime=when;forcePaint=false;
   const mix=still||instant?1:1-Math.exp(-dt/148),ease=still||instant?1:1-Math.exp(-dt/196);
   x=lerp(x,still?0:aim.x,mix);y=lerp(y,still?0:aim.y,mix);spin=lerp(spin,still?0:aim.spin,mix);
   if(drag.id===null)aim.spin*=Math.exp(-dt/910);
   if(still)t=0;
   force=still?0:force*Math.exp(-dt/417);
   let [c,w,h]=fit(canvas,lightMode?.88:(mobile()?1.64:1.5));if(!w||!h)return;
   const pick=hot<0?active:hot;
   current=lerp(current,pick,ease);
   pose=pose.map((v,i)=>lerp(v,compositions[active][i],ease));
   heat=heat.map((v,i)=>lerp(v,i===pick?1:0,mix));
   const box=Math.min(w,h),cx=w*.50+x*.017*w,cy=h*(method?.498:.477)+y*.021*h+sin(.74*t)*box*.006;
   const u=method?Math.min(w*.281,h*.242):Math.min(w*.24,h*.337);
   if(!grad){grad=c.createPattern(brushed,'repeat');groove=c.createPattern(fluting,'repeat')}
   c.save();c.globalCompositeOperation='lighter';
   pool(c,cx+.67*u,cy-.87*u,u*1.78,u*1.82,[70,99,145],.365);
   pool(c,cx-.17*u,cy+u*1.12,u*1.62,u*.53,[239,89,10],.23);
   pool(c,cx-.06*u,cy+1.13*u,u*.73,u*.147,[255,129,34],.30);
   pool(c,cx+u*.98,cy+1.07*u,u*.84,u*.15,[106,149,223],.18);
   c.restore();
   dust(c,w,h,t,.29);
   const yaw=.735+.041*sin(t*.40)+.186*x+spin+.052*current;
   const pitch=(method?.244:.315)+.061*y+.014*sin(t*.33);
   const orbitAngle=-.403+.029*sin(t*.28)+y*.06;
   let rx=Math.min(w*.483,method?1.79*u:2.04*u), ry=u*(method?.751:.68);
   function orbit(front){
    c.save();c.translate(cx,cy);c.rotate(orbitAngle);
    const line=new Path2D();line.ellipse(0,0,rx,ry,0,front?0:PI,front?PI:TAU);
    c.setLineDash([.52,3.3]);c.lineCap='round';
    stripe(c,line,front?'#e09552bc':'#d1a66f94',front?1.02:.83);c.setLineDash([]);
    const angle=(t*.27+2.48+current*.42)%(TAU);
    if((angle<PI)===front){
     let p=rx*cos(angle),q=ry*sin(angle);glow(c,p,q,Math.max(8,u*.123),1);dot(c,p,q,Math.max(1.4,u*.0106),'#fff9e9')
    }
    c.restore()
   }
   orbit(false);
   boxes=[];anchor=[];
   const count=method?4:2;
   function plate(k){
    const high=k===0,sign=high?1:-1;
    const light=method?heat[k]:high?0:pose[4];
    const vertical=method?(.605*(1.5-k)+.079*light):sign*pose[1];
    const xoff=method?.07*light+sin(t*.6+k)*.009:sign*pose[3];
    const rotation=yaw+(method?.046*(k-1.5)+.09*light:high?-pose[2]*.9:.12);
    const az=pitch+(method?.032*light:high?pose[0]*.46:0);
    const tilt=method?-.031+.026*x:high?-.48*pose[2]+.023*x:.097*pose[2];
    const cs=cos(rotation),ss=sin(rotation),ch=cos(az),sh=sin(az),ct=cos(tilt),st=sin(tilt);
    const scale=method?1:high?1-(pose[3]*.32):1.025;
    function project(a,b,d=0){
     const q=(a*cs-b*ss),f=(a*ss+b*cs),Z=f*ch+d*sh;
     const ratio=scale*(7.4/(7.4-Z)),v=f*sh-d*ch;
     return [cx+u*(xoff+ratio*(q*ct-v*st)),cy+u*(-vertical+ratio*(v*ct+q*st))]
    }
    function shape(profile,z){return profile.map(([a,b])=>project(a,b,z))}
    const depth=method?.119:.137;
    let top=shape(shell,0),base=shape(shell,-depth),path=linePath(top),bottom=linePath(base);
    const inn=linePath(shape(edgeIn,.002));
    const bodyCenter=project(0,0),X=bodyCenter[0],Y=bodyCenter[1];
    const ice=(!method&&high&&pose[3]>.1);
    const key=ice?coldInk:[255,111,12];
    const x0=X-1.41*u,x1=X+1.41*u;
    const edge=solidGradient(c,[x0,Y],[x1,Y],[[0,'#141218'],[.08,'#5a5560'],[.18,'#1d1d25'],[.38,'#272629'],[.53,'#797b87'],[.591,'#c7ccda'],[.65,'#747889'],[.735,'#272b35'],[.855,'#10131b'],[1,'#383d49']]);
    pool(c,X,Y+u*.21,u*1.43,u*.64,[0,0,0],.75);
    // A cut edge is always solid. Light only leaks around the active seam.
    c.save();c.globalCompositeOperation='lighter';
    pool(c,X,Y+u*.34,1.27*u,.46*u,key,light*.56);
    if(!method&&high)pool(c,X+u*.59,Y+.25*u,.89*u,.22*u,coldInk,.43);
    c.restore();
    c.save();c.lineJoin='round';c.shadowColor=rgb(...key,.24+.67*light);c.shadowBlur=light>.08?light*12:0;
    stripe(c,bottom,rgb(...key,.22+.77*light),1+u*.019*light);
    c.restore();
    wash(c,bottom,edge);
    // Join visible faces of the smoothly rounded box.
    const side=new Path2D();
    for(let n=0;n<base.length;n++){
     let j=(n+1)%base.length;
     if(top[j][0]>top[n][0])continue;
     side.moveTo(...top[n]);side.lineTo(...top[j]);side.lineTo(...base[j]);side.lineTo(...base[n]);side.closePath()
    }
    wash(c,side,edge);
    wash(c,side,groove);
    const band=solidGradient(c,[x0,Y],[x1,Y],[[0,'#807570'],[.18,'#383847'],[.5,'#d7dce7'],[.65,'#f9f4ee'],[.79,'#6a6c78'],[1,'#c6d6fc']]);
    if(light>.025||ice){
     const strength=ice?.63:light;
     c.save();c.globalCompositeOperation='lighter';
     stripe(c,linePath(shape(shell,-depth*.84)),rgb(...key,.82*strength),.86+2.3*strength);
     stripe(c,linePath(shape(shell,-depth*.835)),rgb(255,184,81,.73*strength),.4+strength*.7);
     c.restore()
    }
    const v=(.04*sin(t*.7+k)+.12*x);
    const face=solidGradient(c,[X-1.04*u,Y-u*.47],[X+1.22*u,Y+.12*u],[[0,'#13161e'],[.21,'#1b1e28'],[.51+v*.4,'#303647'],[.74+v*.48,'#69778d'],[.84+v*.50,'#3a4557'],[1,'#171d29']]);
    wash(c,path,face);
    c.save();c.clip(path);
    wash(c,path,grad);
    pool(c,X+.54*u+v*u,Y-.19*u,u*.79,u*.29,[211,231,255],.67);
    if(!high)pool(c,X-.24*u,Y-.22*u,u*1.023,.424*u,[0,0,2],.72);
    if(light>.01){
     pool(c,X-u*.32,Y+u*.26,u*1.43,u*.47,[255,106,20],light*.61);
     pool(c,X+u*.27,Y+.39*u,u*.73,u*.23,[255,186,86],light*.4)
    }
    c.restore();
    stripe(c,path,band,Math.max(.92,u*.009));
    stripe(c,inn,'#ffffff43',.56);
    if(light>.03||ice){
     c.save();c.globalCompositeOperation='lighter';
     const amt=ice?.5:light;
     stripe(c,path,rgb(...key,.43*amt),2.3);
     const pin=project(.934,.854,-depth*.71);glow(c,...pin,Math.max(7,u*.135),amt,ice);
     if(light>.16){
      c.setLineDash([u*.34,u*1.66]);c.lineDashOffset=-t*u*.154;stripe(c,linePath(shape(seam,.006)),warm(.77*light),1.2)
     }
     c.restore()
    }
    if(!method||high){
      let mark=[[-.156,-.068],[-.077,-.066],[0,.04],[.077,-.066],[.16,-.073],[.035,.115],[-.035,.115]];
      let glyph=linePath(shape(mark,.002));stripe(c,glyph,'#f1edf25a',1.4);wash(c,glyph,'#0c111cce');
    }
    if(method&&light>.12){
     c.save();c.globalCompositeOperation='lighter';
     for(let j=0;j<26;j++)for(let b=0;b<10;b++){
      const z=(.5+.5*sin(j*.41-b*.17+1.67*t));
      const q=project(j*.070-.886,b*.045+.218,.008);
      if(z>.22){c.fillStyle=rgb(248,186,107,z*light*.85);c.fillRect(q[0],q[1],.8+z,.8+z)}
     }
     c.restore()
    }
    boxes.push({path,bottom,side,k,project});
    anchor[k]=project(.859,.75,-depth*.64)
   }
   for(let i=count-1;i>=0;i--){
     plate(i);
     if(!method&&i===1&&pose[5]>.03){
      const build=pose[5],proj=boxes[0].project,thick=build*Math.min(.34,pose[1]*.82);
      let a=die.map(([m,n])=>proj(m,n,.015)),b=die.map(([m,n])=>proj(m,n,thick+.015));
      const origin=proj(0,0,.1);
      pool(c,...origin,.92*u,.42*u,[250,114,9],build*.67);
      const bodyGrad=solidGradient(c,[origin[0]-.4*u,0],[origin[0]+.38*u,0],[[0,'#ed6a0d'],[.36,'#8f2900'],[.52,'#ffb234'],[.84,'#e47300'],[1,'#82320d']]);
      c.save();c.globalAlpha=build;wash(c,linePath(a),bodyGrad);
      for(let j=0;j<a.length;j++){
       const m=(j+1)%a.length;if(a[m][0]>a[j][0])continue;
       let q=linePath([a[j],a[m],b[m],b[j]]);wash(c,q,bodyGrad);stripe(c,q,bodyGrad,.6)
      }
      wash(c,linePath(b),'#f29214');stripe(c,linePath(b),'#ffe8b1',1.55);stripe(c,linePath(a),'#ffb548',1);c.restore()
     }
   }
   if(method&&anchor.length===4){
    const mass=heat.reduce((a,q)=>a+q,0);
    const q=[0,1].map(d=>anchor.reduce((a,P,i)=>a+P[d]*heat[i],0)/Math.max(.01,mass));
    glow(c,q[0],q[1],u*.146,1);dot(c,...q,1.85,'#fff8d5')
   }
   orbit(true);
  }
 };
 function hitTest(e){
  if(!boxes.length)return -1;
  const r=canvas.getBoundingClientRect(),px=(e.clientX-r.left)*canvas.width/r.width,py=(e.clientY-r.top)*canvas.height/r.height;
  for(let i=boxes.length-1;i>=0;i--){let b=boxes[i];if([b.path,b.bottom,b.side].some(p=>ctx.isPointInPath(p,px,py)))return b.k}
  return -1
 }
 canvas.addEventListener('pointermove',e=>{
   const r=canvas.getBoundingClientRect();
   aim.x=clamp((e.clientX-r.x)/r.width)*2-1;aim.y=clamp((e.clientY-r.y)/r.height)*2-1;
   if(drag.id===e.pointerId){aim.spin=drag.spin+(e.clientX-drag.x)*.008;drag.moved||=Math.hypot(e.clientX-drag.x,e.clientY-drag.y)>7}
   else if(e.pointerType==='mouse'&&method){
    let i=hitTest(e);if(i!==hot)api.highlight(i);canvas.style.cursor=i<0?'grab':'pointer';
    folds.forEach((b,k)=>b.classList.toggle('previewStep',k===i))
   }
 });
 canvas.addEventListener('pointerleave',()=>{aim.x=aim.y=0;if(method){api.highlight(-1);folds.forEach(b=>b.classList.remove('previewStep'))}});
 canvas.addEventListener('pointerdown',e=>{
  drag.id=e.pointerId;drag.moved=false;drag.x=e.clientX;drag.y=e.clientY;drag.spin=aim.spin;canvas.setPointerCapture(e.pointerId)
 });
 canvas.addEventListener('pointerup',e=>{
  if(drag.id===e.pointerId&&!drag.moved){const i=hitTest(e);if(i!==-1)api.hit(i)}drag.id=null
 });
 canvas.onlostpointercapture=()=>drag.id=null;
 new IntersectionObserver(es=>{api.visible=es[0].isIntersecting;if(api.visible){forcePaint=true;api.paint(motion.matches?0:performance.now()/1000,performance.now(),true)}},{rootMargin:'80px'}).observe(canvas);
 new ResizeObserver(()=>{forcePaint=true;if(motion.matches&&api.visible)api.paint(0,0,true)}).observe(canvas);
 motion.addEventListener('change',()=>{forcePaint=true;if(api.visible)api.paint(0,0,true)});
 return api
}
