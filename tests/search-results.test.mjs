import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {inlineSearchLimit,shouldHideDock}=await import('../static/shared.js');

test('inlineSearchLimit adapts to 1-column phone heights and local matches',()=>{
 assert.equal(inlineSearchLimit({width:360,height:600,hasHero:true}),3);
 assert.equal(inlineSearchLimit({width:360,height:600,hasHero:true,localCount:3}),3);
 assert.equal(inlineSearchLimit({width:360,height:640,hasHero:true}),4);
 assert.equal(inlineSearchLimit({width:390,height:720,hasHero:true}),5);
 assert.equal(inlineSearchLimit({width:412,height:860,hasHero:true}),6);
});

test('inlineSearchLimit adapts to 2-column foldable and desktop viewports',()=>{
 assert.equal(inlineSearchLimit({width:712,height:680,hasHero:true}),6);
 assert.equal(inlineSearchLimit({width:712,height:680,hasHero:true,localCount:3}),4);
 assert.equal(inlineSearchLimit({width:1280,height:920,hasHero:true}),10);
});

test('shouldHideDock keeps dock visible under full-screen overlays on 1-column screens',()=>{
 assert.equal(shouldHideDock({heroVisible:true,overlayOpen:true,splitLayout:false}),false);
 assert.equal(shouldHideDock({heroVisible:true,overlayOpen:true,splitLayout:true}),true);
 assert.equal(shouldHideDock({heroVisible:false,overlayOpen:false,splitLayout:false}),false);
 assert.equal(shouldHideDock({heroVisible:true,overlayOpen:false,splitLayout:false}),true);
});

test('loadInitialSearch clears loading state before rendering inline results',()=>{
 const src=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 const loadStart=src.indexOf('async function loadInitialSearch()');
 const loadEnd=src.indexOf('\naddEventListener(\'resize\'',loadStart);
 assert.ok(loadStart>=0&&loadEnd>loadStart,'loadInitialSearch found');
 const loadBody=src.slice(loadStart,loadEnd);
 const clearedAt=loadBody.indexOf('current.loading=false;');
 const renderedAt=loadBody.indexOf('renderInlineResults(true)');
 assert.ok(clearedAt>=0&&renderedAt>clearedAt,'current.loading=false must run before renderInlineResults(true)');
 const renderStart=src.indexOf('function renderInlineResults(');
 const renderEnd=src.indexOf('\nfunction updateSearchSheetMore()',renderStart);
 assert.ok(renderStart>=0&&renderEnd>renderStart,'renderInlineResults found');
 const renderBody=src.slice(renderStart,renderEnd);
 assert.ok(renderBody.includes('search.loading'));
 assert.ok(!renderBody.includes("$('results').dataset.state==='loading'"));
});

test('search sheet Back button closes synchronously without waiting on history.back() (PiP compatibility)',()=>{
 const src=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 assert.ok(src.includes("$('search-back').onclick=dismissSearchSheet;"));
 const start=src.indexOf('function dismissSearchSheet()');
 const end=src.indexOf('\nfunction openLibrary()',start);
 assert.ok(start>=0&&end>start,'dismissSearchSheet found');
 const body=src.slice(start,end);
 const closeSearch=body.indexOf('closeSearchSheet()');
 const back=body.indexOf('history.back()');
 assert.ok(closeSearch>=0&&back>closeSearch,'closeSearchSheet() must run before history.back()');
});

test('delete clears buffered search row cache flags, resize ignores URL-bar jitter, and openSearchSheet avoids eager prefetch',()=>{
 const src=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 assert.ok(src.includes('[search.inlineRows,search.sheetRows]'),'delete updates inline and sheet rows');
 const openStart=src.indexOf('function openSearchSheet()');
 const openEnd=src.indexOf('\nfunction closeSearchSheet()',openStart);
 assert.ok(!src.slice(openStart,openEnd).includes('prefetchSearch()'),'openSearchSheet skips unconditional prefetch');
 assert.ok(src.includes('innerWidth===lastSearchW&&Math.abs(innerHeight-lastSearchH)<140'),'resize ignores mobile URL-bar jitter');
 assert.ok(src.includes("document.body.classList.contains('lyrics-open')"),'Escape respects open lyrics overlay');
});
