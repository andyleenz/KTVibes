import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {syncPosition,livePosition}=await import('../static/shared.js');

function report(previous,now,changes={}){
 const state={current:{key:'a',duration:180},playing:true,position:10,seek_id:0,...previous,...changes};
 syncPosition(state,previous,now);
 return state;
}

test('a volume update between TV reports keeps the new line active',()=>{
 const start=report(null,0);
 const volume=report(start,1.25,{music:.5});
 assert.equal(livePosition(volume,1.25),11.25);
 assert.equal(livePosition(volume,1.5),11.5);
});

test('a late progress report catches up without crossing back over the line boundary',()=>{
 const late=report(report(null,0),2.125,{position:11.875});
 assert.equal(livePosition(late,2.125),12.125);
 const update=report(late,2.25,{music:.5});
 assert.equal(livePosition(update,2.25),12.125);
 assert.equal(livePosition(update,2.5),12.25);
});

test('pause, resume and speed changes preserve elapsed time',()=>{
 const paused=report(report(null,0),1,{playing:false});
 assert.equal(livePosition(paused,20),11);
 const resumed=report(paused,20,{playing:true,speed:1.5});
 assert.equal(livePosition(resumed,21),12.5);
});

test('backward seeks and song changes reset the estimate',()=>{
 const start=report(null,0);
 assert.equal(livePosition(report(start,1,{seek_id:1,position:5}),1),5);
 assert.equal(livePosition(report(start,1,{current:{key:'b'},position:0}),2),0);
});

test('stale broadcasts cannot keep advancing a stalled TV',()=>{
 const stale=report(report(null,0),2);
 assert.equal(livePosition(stale,60),13);
});
