/* The lid, copper layer and base share the hero's 1672 × 941 photo coordinates.
   Draw a little of each hidden surface while open. Land on the actual DOM crop. */
(() => {
  'use strict';
  const boot = document.getElementById('replayBoot');
  if (!boot || boot.hidden) return;
  const end = () => boot.dispatchEvent(new Event('verdict-ready'));
  const canvas = boot.querySelector('canvas');
  const label = boot.querySelector('.bootLabel');
  const hero = document.querySelector('#openArt img');
  const c = canvas.getContext('2d');
  if (!c || !hero || !window.Path2D) { end(); return; }

  const smooth = (a, b, x) => {
    const k = Math.min(1, Math.max(0, (x - a) / (b - a)));
    return k * k * (3 - 2 * k);
  };
  const mix = (a,b,k) => a + (b-a)*k;
  const tau = 2 * Math.PI;
  const amber = '255,134,35', ice = '150,204,255';
  const lid = new Path2D('M665 394 Q663 382 691 375 L1070 273 Q1122 258 1186 272 L1548 345 Q1576 350 1574 365 L1573 395 Q1573 405 1556 411 L1221 536 Q1157 560 1080 541 L689 438 Q664 434 665 423 Z');
  const core = new Path2D('M665 469 Q665 456 692 449 L1076 346 Q1130 332 1190 347 L1550 419 Q1572 423 1571 438 L1570 460 Q1570 473 1545 481 L1221 611 Q1156 635 1080 615 L687 510 Q665 505 665 498 Z');
  const base = new Path2D('M665 539 Q665 524 692 517 L1076 414 Q1130 400 1190 415 L1547 486 Q1571 491 1569 504 L1568 527 Q1568 538 1544 546 L1221 673 Q1150 697 1080 678 L687 572 Q665 569 665 560 Z');
  const seam = new Path2D('M667 467 Q666 475 686 481 L1083 581 Q1158 600 1223 577 L1545 447 Q1571 439 1570 431');
  const face = new Path2D('M665 391 Q665 400 690 407 L1080 500 Q1154 517 1220 496 L1549 376 Q1572 369 1573 360');
  const mark = new Path2D('M1114 361 L1136 363 L1150 381 L1133 388 Z M1139 388 L1175 368 L1195 365 L1158 386 Z');
  const coreEdge = new Path2D('M650 423 L690 439 L1080 542 Q1157 561 1221 537 L1556 412 L1584 403 L1584 709 L650 709 Z');
  const baseEdge = new Path2D('M650 503 L687 511 L1080 616 Q1156 636 1221 612 L1545 482 L1580 467 L1580 709 L650 709 Z');
  function light(x, y, rx, ry, color, power) {
    if (power < .001) return;
    c.save();
    c.translate(x,y);
    c.scale(rx,ry);
    const g = c.createRadialGradient(0,0,0,0,0,1);
    g.addColorStop(0, 'rgba('+color+','+power+')');
    g.addColorStop(.28, 'rgba('+color+','+power*.49+')');
    g.addColorStop(1, 'rgba('+color+',0)');
    c.fillStyle = g;
    c.fillRect(-1,-1,2,2);
    c.restore();
  }
  function spark(x,y,r,color) {
    light(x,y,r*16,r*16,color,.33);
    light(x,y,r*5,r*5,color,.92);
    c.fillStyle = '#fff6e5';
    c.beginPath(); c.arc(x,y,r,0,tau); c.fill();
  }
  let w, h, scale, width, pixels;
  function measure() {
    w = boot.clientWidth;
    h = boot.clientHeight;
    width = label.offsetWidth;
    pixels = Math.min(2, devicePixelRatio || 1, Math.sqrt(3400000 / Math.max(1,w*h)));
    canvas.width = Math.round(w*pixels);
    canvas.height = Math.round(h*pixels);
    scale = width / 910;
  }
  // Pin-pricks have fixed positions in space, even when the viewport changes.
  function air(t, alpha) {
    c.save();
    c.globalAlpha = alpha;
    c.globalCompositeOperation = 'lighter';
    const x = w*.5, y = h*.42;
    light(x,y,width*1.04,width*.61,ice,.055);
    light(x+width*.09,y+width*.15,width*.7,width*.25,amber,.14);
    for (let i=1;i<124;i++) {
      const a = i*2.39996, depth = (i*.61803)%1;
      const r = width*(.31+depth*1.18);
      const px = x + r*Math.cos(a) + 5*Math.cos(t*.41+a*7);
      const py = y + r*.55*Math.sin(a) - depth*t*7;
      c.fillStyle = 'rgba('+(i%4?ice:amber)+','+(.13+.29*(.5+.5*Math.sin(2*t+i)))+')';
      const d = .45+(i%7)*.155;
      c.fillRect(px,py,d,d);
    }
    c.restore();
  }
  // Each arc is split at the horizon so its return passes in front of the plates.
  function arcs(t, front, alpha) {
    if (alpha < .001) return;
    c.save();
    c.globalAlpha = alpha;
    c.globalCompositeOperation = 'lighter';
    const start = front ? 0 : Math.PI;
    for (let i=0;i<3;i++) {
      c.save();
      c.rotate([-.31,-.316,.227][i] + .025*Math.sin(t+i));
      const a = [709,743,643][i], b = [274,283,301][i];
      const tint = i===0 ? amber : ice;
      const theta = (tau + [2.63,4.13,5.87][i] - t*(i===2 ? .73 : 1.67))%tau;
      c.beginPath();
      c.ellipse(0,0,a,b,0,start,start+Math.PI);
      c.lineWidth = i===0 ? 1.55 : 1.12;
      c.strokeStyle = 'rgba('+tint+','+(i===0?.39:.21)+')';
      c.setLineDash(i===1 ? [1.5,8] : []);
      c.stroke(); c.setLineDash([]);
      for (let j=0;j<32;j++) {
        const q = theta + j*.013;
        if ((Math.sin(q)>0)!==front) continue;
        c.beginPath();
        c.ellipse(0,0,a,b,0,q,q+.014);
        c.strokeStyle = 'rgba('+tint+','+(.84*(1-j/32)**2)+')';
        c.lineWidth = 2; c.stroke();
      }
      if ((theta < Math.PI) === front) spark(a*Math.cos(theta),b*Math.sin(theta),i===0?4.5:3,tint);
      c.restore();
    }
    c.restore();
  }
  function line(path, ink, thickness) {
    c.lineWidth = thickness;
    c.strokeStyle = ink;
    c.stroke(path);
  }
  function plates(t,gap,glow,photographed) {
    c.save();
    c.translate(-1120,-475);
    for (const [outline,dy,edge] of [[base,gap*.81,baseEdge],[core,0,coreEdge],[lid,-gap,null]]) {
      c.save(); c.translate(0,dy);
      c.clip(outline);
      const metal = c.createLinearGradient(690,0,1550,95);
      metal.addColorStop(0,'#16171c'); metal.addColorStop(.5,'#24252b');
      metal.addColorStop(.82,'#65748a'); metal.addColorStop(1,'#212733');
      c.fillStyle = metal; c.fillRect(648,240,960,470);
      // Use only the visible edge of each lower layer. Its far side is occluded
      // in the photograph, and appears as brushed metal when the layers open.
      if (photographed) {
        c.save();
        if (edge) c.clip(edge);
        c.drawImage(hero,0,0,1672,941);
        c.restore();
      }
      c.globalCompositeOperation = 'lighter';
      if (outline===core) {
        light(1120,475,440,125,amber,.16+.33*glow);
        light(1150,528,302,58,amber,.22+.29*glow);
        line(seam,'rgba(255,142,32,'+(.25+.34*glow)+')',4.5);
        line(seam,'#ffe5ada4',1.6);
      } else if (outline===lid) {
        const glint = c.createLinearGradient(675,365,1560,365);
        const center = .04+.92*smooth(.04,1.03,t);
        glint.addColorStop(0,'#b3d7ff00');
        glint.addColorStop(Math.max(.001,center-.26),'#b3d7ff00');
        glint.addColorStop(center,'#d6e7ff51');
        glint.addColorStop(Math.min(.999,center+.22),'#b3d7ff00');
        glint.addColorStop(1,'#b3d7ff00');
        c.fillStyle=glint; c.fillRect(660,254,925,300);
        line(face,'#d8e5ff8c',1.55);
        c.fillStyle='rgba(255,227,182,'+(.36+.57*glow)+')';
        c.fill(mark);
      } else {
        light(1142,580,422,86,amber,.14);
        c.translate(0,141); line(face,'#abc8e55a',1.7);
      }
      c.restore();
    }
    c.globalCompositeOperation='lighter';
    const q=smooth(.07,.94,t);
    const x=679+480*q, y=480+(x-679)*.25 - 12*smooth(.79,1,q);
    light(x,y,186,54,amber,.26+.18*glow);
    light(x,y,125,5,amber,.68);
    spark(x,y,4+3*glow,amber);
    c.restore();
  }

  const started = performance.now();
  let decoded = false, readyAt = Infinity;
  const dom = document.readyState === 'loading'
    ? new Promise(resolve => document.addEventListener('DOMContentLoaded',resolve,{once:true}))
    : Promise.resolve();
  const image = hero.decode ? hero.decode() : hero.complete ? Promise.resolve() :
    new Promise((ok, fail) => { hero.addEventListener('load',ok,{once:true}); hero.addEventListener('error',fail,{once:true}); });
  const type = document.fonts ? Promise.all([
    document.fonts.load('700 32px DM'), document.fonts.load('italic 400 32px Ser')
  ]).catch(()=>{}) : Promise.resolve();
  Promise.all([dom, type, image.then(()=>{ decoded=true; })]).then(()=>{
    readyAt = Math.max(1100, performance.now()-started);
  }).catch(end);

  function draw(now) {
    if (!boot.isConnected) return;
    if (scrollY || (location.hash && location.hash!=='#home')) { end(); return; }
    if (w!==boot.clientWidth || h!==boot.clientHeight) measure();
    const ms = Math.max(0,now-started), t=ms/1000;
    const exit = Math.max(0,ms-readyAt);
    if (exit>=870) { end(); return; }
    const aim = hero.getBoundingClientRect();
    const travel = smooth(10,655,exit);
    const dim = 1-smooth(0,400,exit);
    const reveal = smooth(650,850,exit);
    const lock = smooth(.26,1.04,t);
    const glow = Math.exp(-(((t-.92)/.19)**2)) + .12*(1+Math.sin(t*3));
    const gap = (1-lock)*124 + 3*(1-travel)*Math.cos(t*2);
    const zoom = scale*(.90+.10*smooth(0,1.1,t));
    const ax = aim.left+aim.width*1120/1672, ay = aim.top+aim.height*475/941;
    const x = mix(w*.5, ax, travel), y = mix(h*.42, ay, travel);
    const sx = mix(zoom,aim.width/1672,travel), sy = mix(zoom,aim.height/941,travel);
    label.style.opacity = dim;
    label.style.translate = '0 '+((1-dim)*13)+'px';
    // Reveal the page from the outside while the landing area stays covered.
    // From here its controls are visible, so a tap reaches them. It still ends the loader.
    if (exit>235) {
      boot.style.pointerEvents = 'none';
      const outside = 1-smooth(235,790,exit);
      boot.style.setProperty('--aperture',
        'radial-gradient(ellipse '+aim.width*.36+'px '+aim.height*.32+'px at '+ax+'px '+ay+'px, #000 92%, rgba(0,0,0,'+outside+') 142%)');
    }
    boot.style.setProperty('--curtain',1-reveal);
    canvas.style.opacity=1-smooth(710,860,exit);
    c.setTransform(pixels,0,0,pixels,0,0);
    c.clearRect(0,0,w,h);
    air(t,dim);
    c.save(); c.translate(x,y); c.scale(sx,sy);
    arcs(t,false,dim);
    c.save();
    c.globalAlpha = smooth(0,.25,t);
    plates(t,gap,glow,decoded || (hero.complete && hero.naturalWidth>0));
    c.restore();
    arcs(t,true,dim);
    c.restore();
    requestAnimationFrame(draw);
  }
  requestAnimationFrame(draw);
})();
