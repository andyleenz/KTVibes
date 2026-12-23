import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {reorderKeys}=await import('../static/shared.js');

test('reorders queue items to exact target slot without double-moving',()=>{
 const base=['numb','husband','intheend'];
 assert.deepEqual(reorderKeys(base,'intheend',1),['numb','intheend','husband']);
 assert.deepEqual(reorderKeys(base,'intheend',0),['intheend','numb','husband']);
 assert.deepEqual(reorderKeys(base,'husband',2),['numb','intheend','husband']);
 assert.deepEqual(reorderKeys(base,'numb',1),['husband','numb','intheend']);
 assert.deepEqual(reorderKeys(base,'numb',2),['husband','intheend','numb']);
 // Original array is not mutated.
 assert.deepEqual(base,['numb','husband','intheend']);
});

test('missing key returns null and out-of-range target clamps safely',()=>{
 const base=['numb','husband','intheend'];
 assert.equal(reorderKeys(base,'removed',0),null);
 assert.deepEqual(reorderKeys(base,'intheend',-3),['intheend','numb','husband']);
 assert.deepEqual(reorderKeys(base,'numb',99),['husband','intheend','numb']);
});

test('endDrag sends computed order directly instead of calling move() after mutating state',()=>{
 const src=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 const start=src.indexOf('function endDrag()');
 assert.ok(start>=0,'endDrag found');
 const end=src.indexOf('\n// Songs already prepared',start);
 const body=src.slice(start,end>start?end:start+1200);
 assert.ok(body.includes("send({action:'reorder',keys:order})"));
 assert.ok(!body.includes('move('),'endDrag must not call move() on already-reordered state');
});
