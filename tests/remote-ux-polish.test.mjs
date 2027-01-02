import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {nextStickyBarHidden}=await import('../static/shared.js');

test('nextStickyBarHidden stays visible in top zone and hides after scrolling down past threshold',()=>{
 assert.deepEqual(nextStickyBarHidden({scrollTop:12,lastTop:40,hidden:true,accum:0}),{hidden:false,accum:0,lastTop:12});
 const step1=nextStickyBarHidden({scrollTop:50,lastTop:20,hidden:false,accum:0});
 assert.equal(step1.hidden,false);
 assert.equal(step1.accum,30);
 const step2=nextStickyBarHidden({scrollTop:70,lastTop:step1.lastTop,hidden:step1.hidden,accum:step1.accum});
 assert.equal(step2.hidden,true);
 assert.equal(step2.accum,0);
});

test('nextStickyBarHidden reveals after scrolling up past threshold and resets on direction reversal',()=>{
 const rev=nextStickyBarHidden({scrollTop:120,lastTop:100,hidden:false,accum:-5});
 assert.equal(rev.hidden,false);
 assert.equal(rev.accum,20);
 const up1=nextStickyBarHidden({scrollTop:190,lastTop:200,hidden:true,accum:0});
 assert.equal(up1.hidden,true);
 assert.equal(up1.accum,-10);
 const up2=nextStickyBarHidden({scrollTop:185,lastTop:up1.lastTop,hidden:up1.hidden,accum:up1.accum});
 assert.equal(up2.hidden,false);
 assert.equal(up2.accum,0);
});

test('nextStickyBarHidden clamps negative and bottom overscroll without flipping',()=>{
 assert.deepEqual(nextStickyBarHidden({scrollTop:-20,lastTop:10,hidden:true,accum:0,maxScroll:300}),{hidden:false,accum:0,lastTop:0});
 assert.deepEqual(nextStickyBarHidden({scrollTop:340,lastTop:300,hidden:true,accum:0,maxScroll:300}),{hidden:true,accum:0,lastTop:300});
 assert.deepEqual(nextStickyBarHidden({scrollTop:295,lastTop:340,hidden:true,accum:0,maxScroll:300}),{hidden:true,accum:-5,lastTop:295});
});

test('remote wires Show less queue button, hides Ready to sing during search, and enables sticky overlay header',()=>{
 const js=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 const css=fs.readFileSync(new URL('../static/remote.css',import.meta.url),'utf8');
 assert.ok(js.includes("else if(count>FOLD&&queueOpen)"));
 assert.ok(js.includes("el('button','Show less','seeall default-only')"));
 assert.ok(js.includes("const isSearching=()=>Boolean($('query').value.trim()||$('results').children.length);"));
 assert.ok(js.includes("$('ready-block').hidden=!n||isSearching();"));
 assert.ok(js.includes("$('ready-block').hidden=!library.length||isSearching();"));
 assert.ok(js.includes("for(const sheet of document.querySelectorAll('.library'))wireStickyHeader(sheet);"));
 assert.ok(css.includes('.lib-top{position:sticky;'));
 assert.ok(css.includes('.library.top-hidden .lib-top{'));
 assert.ok(css.includes('body:not([data-theme=classic]) #more{'));
 assert.ok(css.includes('.library:not(.top-hidden) .letter{top:48px}'));
 assert.ok(js.includes('barOffset=!sheet.classList.contains(\'top-hidden\')'));
 assert.ok(js.includes("!$('query').value&&($('results').children.length||!$('more-head').hidden)"));
});
