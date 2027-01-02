import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {twoLinesPair}=await import('../static/shared.js');

function helpers(lines,gap=5){
 const startOf=i=>lines[i]?(lines[i].start??lines[i].t):Infinity;
 const endOf=i=>lines[i]?.units?.at(-1)?.[2]??(lines[i]?.text?startOf(i+1):startOf(i));
 const lineEnd=i=>{const lead=lines[i]?.over;return Math.max(endOf(i),lead!=null?endOf(lead):-Infinity);};
 const breakAfter=i=>i>=0&&startOf(i+1)-lineEnd(i)>gap;
 return {startOf,endOf,lineEnd,breakAfter};
}

test('keeps the previous finished line up before a break or song end, then clears both after HOLD',()=>{
 const lines=[
  {t:10,units:[['a',10,12]]},
  {t:12.5,units:[['b',12.5,15]]},
  {t:25,units:[['c',25,27]]},
  {t:27.5,units:[['d',27.5,30]]},
 ];
 const h=helpers(lines);
 // Singing the line before a 10 s break: line 0 stays up in its already-swiped state.
 assert.deepEqual(twoLinesPair(lines,0,1,13,h.startOf,h.endOf,h.breakAfter), [0,1]);
 // After HOLD (1 s), screen clears until count-in (COUNT_IN = 3 s before line 2).
 assert.deepEqual(twoLinesPair(lines,0,1,16.5,h.startOf,h.endOf,h.breakAfter), []);
 assert.deepEqual(twoLinesPair(lines,0,1,21.5,h.startOf,h.endOf,h.breakAfter), []);
 assert.deepEqual(twoLinesPair(lines,0,1,22.5,h.startOf,h.endOf,h.breakAfter), [2,3]);
 // A 4.5 s pause (<= GAP = 5) keeps [1, 2] up calmly instead of clearing to an empty screen.
 const shortPause=[
  {t:10,units:[['a',10,12]]},
  {t:12.5,units:[['b',12.5,15]]},
  {t:19.5,units:[['c',19.5,22]]},
 ];
 const hsp=helpers(shortPause);
 assert.deepEqual(twoLinesPair(shortPause,0,1,16.5,hsp.startOf,hsp.endOf,hsp.breakAfter), [1,2]);
 // Final line of the song: keeps line 2 up, then clears both after HOLD.
 assert.deepEqual(twoLinesPair(lines,0,3,28.5,h.startOf,h.endOf,h.breakAfter), [2,3]);
 assert.deepEqual(twoLinesPair(lines,0,3,31.5,h.startOf,h.endOf,h.breakAfter), []);
 // Standalone 1-line section after a break shows only itself, then clears after HOLD.
 const solo=[
  {t:10,units:[['a',10,12]]},
  {t:20,units:[['b',20,22]]},
 ];
 const hs=helpers(solo);
 assert.deepEqual(twoLinesPair(solo,0,1,21,hs.startOf,hs.endOf,hs.breakAfter), [1]);
 assert.deepEqual(twoLinesPair(solo,0,1,23.5,hs.startOf,hs.endOf,hs.breakAfter), []);
});

test('keeps overlapping or wrapped continuation line paired until finished',()=>{
 const lines=[
  {t:10,units:[['a',10,14]]},
  {t:13,continues:true,units:[['b',13,16]]},
 ];
 const h=helpers(lines);
 assert.deepEqual(twoLinesPair(lines,0,1,13.5,h.startOf,h.endOf,h.breakAfter,{keepPrev:true}), [0,1]);
 assert.deepEqual(twoLinesPair(lines,0,1,15,h.startOf,h.endOf,h.breakAfter,{keepPrev:false}), [0,1]);
 assert.deepEqual(twoLinesPair(lines,0,1,17.2,h.startOf,h.endOf,h.breakAfter,{keepPrev:false}), []);
});

test('keeps backing vocal paired with its lead before a break, then clears both after HOLD',()=>{
 const lines=[
  {t:10,units:[['lead',10,13]]},
  {t:12,over:0,units:[['(echo)',12,16]]},
 ];
 const h=helpers(lines);
 // Both stay paired while either is active or within HOLD of finishing.
 assert.deepEqual(twoLinesPair(lines,0,1,13.5,h.startOf,h.endOf,h.breakAfter), [0,1]);
 assert.deepEqual(twoLinesPair(lines,0,1,15.5,h.startOf,h.endOf,h.breakAfter), [0,1]);
 // Both finished over 1 s ago: clear screen.
 assert.deepEqual(twoLinesPair(lines,0,1,17.2,h.startOf,h.endOf,h.breakAfter), []);
 // When the lead outlasts the echo, both stay until lead + HOLD passes.
 const leadLong=[
  {t:10,units:[['lead',10,16]]},
  {t:12,over:0,units:[['(echo)',12,14]]},
 ];
 const hl=helpers(leadLong);
 assert.deepEqual(twoLinesPair(leadLong,0,1,15.5,hl.startOf,hl.endOf,hl.breakAfter), [0,1]);
 assert.deepEqual(twoLinesPair(leadLong,0,1,17.2,hl.startOf,hl.endOf,hl.breakAfter), []);
});

test('pairs consecutive backing vocals with their shared lead and handles empty break markers',()=>{
 const multiEcho=[
  {t:10,text:'lead',units:[['lead',10,16]]},
  {t:11,text:'(e1)',over:0,units:[['(e1)',11,12.5]]},
  {t:13,text:'(e2)',over:0,units:[['(e2)',13,14]]},
  {t:25,text:'next',units:[['next',25,28]]},
 ];
 const hm=helpers(multiEcho);
 assert.deepEqual(twoLinesPair(multiEcho,0,2,15.5,hm.startOf,hm.endOf,hm.breakAfter), [0,2]);
 assert.deepEqual(twoLinesPair(multiEcho,0,2,17.2,hm.startOf,hm.endOf,hm.breakAfter), []);
 const withBlank=[
  {t:10,text:'a',units:[['a',10,12]]},
  {t:12,text:''},
  {t:25,text:'b',units:[['b',25,28]]},
 ];
 const hb=helpers(withBlank);
 assert.equal(hb.endOf(1),12);
 assert.equal(hb.breakAfter(1),true);
 assert.deepEqual(twoLinesPair(withBlank,0,1,14,hb.startOf,hb.endOf,hb.breakAfter), []);
});
