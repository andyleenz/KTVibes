import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {isOverlapping,keepPrevShown,activeLineSet}=await import('../static/shared.js');

function helpers(lines,gap=4){
 const startOf=i=>lines[i]?(lines[i].start??lines[i].t):Infinity;
 const endOf=i=>lines[i]?.units?.at(-1)?.[2]??(lines[i]?.text?startOf(i+1):startOf(i));
 const lineEnd=i=>{const lead=lines[i]?.over;return Math.max(endOf(i),lead!=null?endOf(lead):-Infinity);};
 const breakAfter=i=>i>=0&&startOf(i+1)-lineEnd(i)>gap;
 return {startOf,endOf,lineEnd,breakAfter};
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
  {t:5,text:'a',units:[['a',5,10]]},
  {t:16,text:'b',units:[['b',16,20]]},
  {t:17,text:'(echo)',over:1,units:[['(echo)',17,19]]},
 ];
 const {startOf,endOf,breakAfter}=helpers(lines);
 assert.equal(isOverlapping(1,16.2,endOf,breakAfter),false);
 assert.equal(keepPrevShown(1,16.2,startOf,endOf,breakAfter,1.5,0.25),false);
 assert.deepEqual(activeLineSet(lines,2,17.5,endOf,breakAfter),[1,2]);
});

test('empty break-marker lines end immediately and short echoes respect their lead line end',()=>{
 const lines=[
  {t:5,text:'a',units:[['a',5,8]]},
  {t:8,text:''},
  {t:20,text:'b',units:[['b',20,26]]},
  {t:20.5,text:'(yeah)',over:2,units:[['(yeah)',20.5,21.5]]},
  {t:28.5,text:'c',units:[['c',28.5,32]]},
 ];
 const {endOf,breakAfter}=helpers(lines,5);
 assert.equal(endOf(1),8);
 assert.equal(breakAfter(1),true);
 assert.equal(isOverlapping(2,20.2,endOf,breakAfter),false);
 // Echo line 3 ends at 21.5 (7s before line 4), but lead line 2 runs until 26.0 (2.5s before line 4).
 assert.equal(breakAfter(3),false);
});
