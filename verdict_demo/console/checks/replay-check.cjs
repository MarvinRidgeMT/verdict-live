// Exercise the real stage selector and caption code with a small DOM model, on the
// real data.js. From the repository root: node verdict_demo/console/checks/replay-check.cjs
// No browser package needed. Ported from the design kit's Build/replay-check.cjs to the
// split files of this build (bridge.js, engine.js, signal.js, stage.js).
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),assert=require('node:assert/strict');
const site=path.join(__dirname,'..','site');
const get=file=>fs.readFileSync(path.join(site,file),'utf8');
const stage=get('js/stage.js'),eng=get('js/engine.js');
const group=new Map();
function node(id){
 if(!group.has(id))group.set(id,{id,hidden:id==='skip'||id==='receipt',inert:false,
  classList:{toggle(){},contains(){return false},remove(){}},style:{setProperty(){}},dataset:{},animate(){},getAnimations(){return []},
  setAttribute(){},append(){},prepend(){},replaceChildren(){},focus(){},querySelector(){return null},querySelectorAll(){return []},clientWidth:390,clientHeight:844});
 return group.get(id)
}
const ctx=vm.createContext({document:{getElementById:node,body:node('body'),querySelector:node,addEventListener(){},fonts:{ready:Promise.resolve()}},matchMedia:()=>({matches:false,addEventListener(){}}),location:{search:'',hash:''},scrollY:0,innerWidth:1512,innerHeight:761,menu(){},activeTour:false,evidence:{open:false},drawer:{open:false},assert,setTimeout(){},clearTimeout(){},performance:{now:()=>0},writeHash(){},stopTour(){}});
ctx.window=ctx;ctx.globalThis=ctx;
const part=(s,a,b)=>s.slice(s.indexOf(a),s.indexOf(b,s.indexOf(a)));
vm.runInContext(get('data.js'),ctx);
vm.runInContext(get('js/bridge.js'),ctx);
const code=get('js/signal.js')+'\n'+eng.slice(0,eng.indexOf('function fit('))+'\n'+stage.slice(0,stage.indexOf('function videoSeek()'))+'\nfunction videoSeek(){}\n'+part(stage,'function frameAt(','function selectCase(')+'\n'+part(stage,'let returning=', 'function returnHome(');
vm.runInContext(code,ctx);
vm.runInContext(`
let count=0,homeReturns=0;
function returnHome(){homeReturns++}

function check(p,dt,snap=false){
 render(p,snap,dt);count++;
 const shown=sets.filter(x=>x&&!x.hidden);
 assert.equal(shown.length,take===2?0:1,'Multiple images at '+p);
 assert.equal(copyBlocks.filter(x=>!x.hidden).length,1);
 assert.equal($('skip').hidden,!insideFilm);
 if(insideFilm){
  for(const id of ['top','tape','.bottom','.jump','receipt'])assert.equal($(id).hidden,true,id+' in replay')
 }
 if(p>=.946&&take===4&&!shutter){assert.ok(!$('receipt').hidden);assert.equal($('skip').hidden,true)}
 if(take===3&&ready)assert.equal($('poster').hidden,true);
}
for(let width of [390,1512]){
 innerWidth=width;
 for(let i=0;i<7;i++){
  choice=i;nowMode='';shot=-1;
  for(let mode of [true,false]){
   ready=mode;
   check(0,16,true);
   for(let n=1;n<=665;n++)check(n/665,n%6===0?55:16);
   for(let n=665;n>=0;n--)check(n/665,12);
   for(let p of [0,.004,.006,0,.39,.18,.84,.845,.89,.06,.284,.286,.119,.957,.776,.005,.949,0]){
    for(let n=0;n<270;n++)check(p,16);
    assert.equal(take,takeAt(p));assert.equal(shutter,0);assert.equal(route,Math.min(2,take));assert.ok(!rolling);if(p>=.946)assert.ok(!$('receipt').hidden)
   }
  }
 }
}
// Validate deceleration, interruption mid-move, parked shots, and the two handoffs.
choice=0;check(0,16,true);
for(const [target,length] of [[.095,69],[0,32],[.11,155],[.233,79],[.133,140],[.23,200],[.103,208],[0,190]]){
 for(let k=0;k<length;k++){
  const prior=route;check(target,16);
  assert.ok(Math.abs(route-prior)<.025);
  assert.ok(route>=0&&route<=2);
  assert.ok(!shutter)
 }
}
assert.equal(route,0);assert.equal(insideFilm,false);
choice=0;nowMode='';goal=phase=.978;check(phase,16,true);
assert.ok(!$('clear').hidden);assert.ok($('page').hidden);assert.match($('outcome').textContent,/14 passing/);
checkOutcome(100);checkOutcome(2900);assert.equal(homeReturns,0);
checkOutcome(3200);assert.equal(homeReturns,1);
pinOutcome();checkOutcome(18500);assert.equal(homeReturns,1);
goal=phase=0;check(0,16,true);checkOutcome(19500);
choice=2;nowMode='';goal=phase=.98;check(phase,16,true);checkOutcome(21000);
assert.ok($('clear').hidden);assert.ok(!$('page').hidden);
evidence.open=true;checkOutcome(22000);evidence.open=false;checkOutcome(31500);assert.equal(homeReturns,1);
// Play the actual guided track against a mock scroll surface. A run
// must finish at the desk, including on a busy browser, then head home.
window.scrollTo=({top})=>{scrollY=top};
let points;
travel=10560;
${part(stage,' points=[[0,0]',' dirty=hard=true')}
${stage.slice(stage.indexOf('function runTour(now)'))}
function stopTour(){touring=activeTour=false}
for(const interval of [16,80,172]){
 let chapters=new Set();
 check(0,16,true);phase=goal=scrollY=0;choice=0;nowMode='';shot=-1;
 homeReturns=0;tourStart=0;touring=activeTour=true;
 for(let time=0;time<49000&&!homeReturns;time+=interval){
  if(touring)runTour(time);
  goal=phase=scrollY/travel;check(phase,interval);checkOutcome(time);
  if(!shutter&&!rolling)chapters.add(take)
 }
 assert.deepEqual([...chapters],[0,1,2,3,4]);
 assert.equal(homeReturns,1);assert.equal(activeTour,false);
 assert.ok(!$('clear').hidden);assert.ok(!$('receipt').hidden);
 assert.ok(phase>=.946&&phase<1);
}
motion.matches=true;check(0,16,true);checkOutcome(54500);
assert.equal(insideFilm,false);assert.equal(route,0);
Object.defineProperty(motion,'matches',{value:true});check(0,16,true);checkOutcome(54500);
assert.equal(insideFilm,false);assert.equal(route,0);
`,ctx);
console.log(vm.runInContext('count',ctx),'scene states passed for all seven incidents at two viewport sizes with video and poster modes.');
