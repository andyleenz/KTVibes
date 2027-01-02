import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {videoSyncAction}=await import('../static/shared.js');

test('never seeks or changes rate while buffering or seeking even with large drift',()=>{
 assert.deepEqual(videoSyncAction(10,18,2,false,5000,0,1),{seek:false,rate:1});
 assert.deepEqual(videoSyncAction(10,18,0,false,5000,0,1.1),{seek:false,rate:1.1});
 assert.deepEqual(videoSyncAction(10,18,4,true,5000,0,1),{seek:false,rate:1});
});

test('uses smooth playbackRate nudge for moderate drift without seeking',()=>{
 const behind=videoSyncAction(10,10.5,4,false,5000,0,1);
 assert.equal(behind.seek,false);
 assert.ok(Math.abs(behind.rate-1.06)<1e-9);
 const ahead=videoSyncAction(10.5,10,4,false,5000,0,1);
 assert.equal(ahead.seek,false);
 assert.ok(Math.abs(ahead.rate-0.94)<1e-9);
});

test('keeps exact baseSpeed within deadband',()=>{
 assert.deepEqual(videoSyncAction(10,10.14,4,false,5000,0,1),{seek:false,rate:1});
 assert.deepEqual(videoSyncAction(10.1,10,4,false,5000,0,1.25),{seek:false,rate:1.25});
});

test('hard-seeks only for large drift after 3s cooldown',()=>{
 const cooling=videoSyncAction(10,14,4,false,2999,0,1);
 assert.equal(cooling.seek,false);
 assert.ok(Math.abs(cooling.rate-1.06)<1e-9);
 assert.deepEqual(videoSyncAction(10,14,4,false,3000,0,1),{seek:true,rate:1});
 assert.deepEqual(videoSyncAction(14,10,4,false,5000,1000,1),{seek:true,rate:1});
 assert.deepEqual(videoSyncAction(0,10,4,false,500,-Infinity,1),{seek:true,rate:1});
});

test('uses hysteresis to hold playbackRate nudge down to 0.04s without chattering',()=>{
 const holding=videoSyncAction(10,10.12,4,false,5000,0,1,1.06);
 assert.equal(holding.seek,false);
 assert.ok(Math.abs(holding.rate-1.06)<1e-9);
 assert.deepEqual(videoSyncAction(10,10.04,4,false,5000,0,1,1.06),{seek:false,rate:1});
 assert.deepEqual(videoSyncAction(10.12,10,4,false,5000,0,1,1.06),{seek:false,rate:1});
});
