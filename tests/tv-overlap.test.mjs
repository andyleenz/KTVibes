import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {isOverlapping,keepPrevShown,activeLineSet}=await import('../static/shared.js');

function helpers(lines,gap=4){
 const startOf=i=>lines[i]?(lines[i].start??lines[i].t):Infinity;
 const endOf=i=>lines[i]?.units?.at(-1)?.[2]??startOf(i+1);
 const breakAfter=i=>i>=0&&startOf(i+1)-endOf(i)>gap;
 return {startOf,endOf,breakAfter};
}

test('overlapping lines stay active and shown independently through end and grace hold',()=>{
 const lines=[
  {t:5,units:[['a',5,10]]},
  {t:9,units:[['b',9,14]]},
  {t:14.5,units:[['c',14.5,18]]},
 ];
 const {startOf,endOf,breakAfter}=helpers(lines);
 // At 9.5s both line 0 (still wiping 5..10) and line 1 (9..14) are active and kept shown.
 assert.equal(isOverlapping(1,9.5,endOf,breakAfter),true);
 assert.deepEqual(activeLineSet(lines,1,9.5,endOf,breakAfter),[0,1]);
 assert.equal(keepPrevShown(1,9.5,startOf,endOf,breakAfter,1.5,0.25),true);
 // At 10.1s line 0 finished wiping, still held briefly in two-line mode during 0.25s grace.
 assert.equal(isOverlapping(1,10.1,endOf,breakAfter),false);
 assert.deepEqual(activeLineSet(lines,1,10.1,endOf,breakAfter),[1]);
 assert.equal(keepPrevShown(1,10.1,startOf,endOf,breakAfter,1.5,0.25),true);
 // At 10.3s grace expired so line 2 can take line 0's slot.
 assert.equal(keepPrevShown(1,10.3,startOf,endOf,breakAfter,1.5,0.25),false);
});

test('grace hold yields when line after next needs warning time, but never cuts off an active wipe',()=>{
 const lines=[
  {t:5,units:[['a',5,10]]},
  {t:9,units:[['b',9,10.5]]},
  {t:11,units:[['c',11,14]]},
 ];
 const {startOf,endOf,breakAfter}=helpers(lines);
 // Line 2 wants 1.5s warning (9.5s), but line 0 is still wiping until 10.0s so keep it.
 assert.equal(keepPrevShown(1,9.8,startOf,endOf,breakAfter,1.5,0.25),true);
 // As soon as line 0 finishes wiping (10.05s), skip grace so line 2 appears immediately.
 assert.equal(keepPrevShown(1,10.05,startOf,endOf,breakAfter,1.5,0.25),false);
});

test('breaks prevent overlapping and backing vocals keep their lead line active',()=>{
 const lines=[
  {t:5,units:[['a',5,10]]},
  {t:16,units:[['b',16,20]]},
  {t:17,over:1,units:[['(echo)',17,19]]},
 ];
 const {startOf,endOf,breakAfter}=helpers(lines);
 assert.equal(isOverlapping(1,16.2,endOf,breakAfter),false);
 assert.equal(keepPrevShown(1,16.2,startOf,endOf,breakAfter,1.5,0.25),false);
 assert.deepEqual(activeLineSet(lines,2,17.5,endOf,breakAfter),[1,2]);
});
