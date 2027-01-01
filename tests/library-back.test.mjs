import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

test('library Back button closes synchronously before calling history.back() (PiP compatibility)',()=>{
 const src=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 assert.ok(src.includes("$('library-back').onclick=dismissLibrary;"));
 const start=src.indexOf('function dismissLibrary()');
 const end=src.indexOf('\n$(\'ready-all\').onclick',start);
 assert.ok(start>=0&&end>start,'dismissLibrary found');
 const body=src.slice(start,end);
 const closedAt=body.indexOf('closeLibrary()');
 const backAt=body.indexOf('history.back()');
 assert.ok(closedAt>=0&&backAt>closedAt,'closeLibrary() must run before history.back()');
});
