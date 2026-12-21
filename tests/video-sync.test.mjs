import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {shouldResyncVideo}=await import('../static/shared.js');

test('never resyncs video while seeking even with large drift',()=>{
 assert.equal(shouldResyncVideo(10,30,true,2000,0),false);
});

test('respects cooldown after the previous video seek/resync',()=>{
 assert.equal(shouldResyncVideo(10,15,false,1500,1000),false);
 assert.equal(shouldResyncVideo(10,15,false,1599,1000),false);
 assert.equal(shouldResyncVideo(10,15,false,1600,1000),true);
});

test('ignores small drift within threshold and resyncs when exceeded',()=>{
 assert.equal(shouldResyncVideo(10,10.2,false,2000,0),false);
 assert.equal(shouldResyncVideo(10,10.35,false,2000,0),false);
 assert.equal(shouldResyncVideo(10,10.36,false,2000,0),true);
 assert.equal(shouldResyncVideo(10.5,10,false,2000,0),true);
});
