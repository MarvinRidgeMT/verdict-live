/* Check a local Verdict checkout. This reads the generated data as JSON and
   never executes it. Run after python3 verdict_demo/console/build.py:
   node verdict_demo/console/checks/check-console.cjs . */
'use strict';
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const root=process.argv[2];
if(!root)throw new Error('Pass the local verdict-live directory as the first argument.');
const file=path.join(root,'verdict_demo','console','site','data.js');
const raw=fs.readFileSync(file,'utf8').trim();
const match=raw.match(/^window\.VERDICT\s*=\s*(\{[\s\S]*\})\s*;?$/);
assert.ok(match,'Check the current generator. Expected a window.VERDICT JSON assignment.');
const {cases,scoreboard}=JSON.parse(match[1]);
assert.ok(Array.isArray(cases),'Missing cases');
assert.ok(scoreboard && Array.isArray(scoreboard.rows),'Missing scoreboard');
const byId=new Map(cases.map(c=>[c.id,c]));
assert.equal(byId.size,cases.length,'Duplicate case ID');
const expected=[
 ['oom','fixed',120,14],['cascade','asked'],['two','asked'],['blocked','blocked'],
 ['badfix','reverted',120,10],['live-oom','fixed',60,14],['live-netpol','blocked']
];
for(const [id,outcome,windowSec,passes] of expected){
 const c=byId.get(id);
 assert.ok(c,'Missing record '+id);
 assert.equal(c.outcome,outcome,id+' outcome differs from the reference');
 assert.ok(c.source && c.tab,id+' missing a source or display label');
 if(windowSec!==undefined){
   assert.equal(c.verify?.window_s,windowSec,id+' verification window');
   assert.equal(c.verify?.pass,outcome==='fixed',id+' verification result');
   assert.equal(c.verify.checks.length,14,id+' check count');
   assert.equal(c.verify.checks.filter(x=>x.pass===true).length,passes,id+' passed checks');
 } else assert.ok(!c.verify?.pass,id+' unexpected verification');
}
console.log('All seven reference cases and the scoreboard are present. Check the ported UI in a browser.');
