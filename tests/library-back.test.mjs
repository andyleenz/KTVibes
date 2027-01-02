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

test('fullscreen lyrics Back closes synchronously before history.back() and isolates Escape layers',()=>{
 const lyricsSrc=fs.readFileSync(new URL('../static/remote-lyrics.js',import.meta.url),'utf8');
 const remoteSrc=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 assert.ok(lyricsSrc.includes('let lyricsHistory=false;'));
 const start=lyricsSrc.indexOf('export function closeLyrics(');
 const end=lyricsSrc.indexOf('\nexport function lyricsState(',start);
 const closeBody=lyricsSrc.slice(start,end);
 assert.ok(closeBody.indexOf('view.hidden=true')>=0&&closeBody.indexOf('history.back()')>closeBody.indexOf('view.hidden=true'));
 assert.ok(lyricsSrc.includes('e.stopImmediatePropagation();closeLyrics();'));
 assert.ok(remoteSrc.includes("document.body.classList.contains('sheet-open')&&!document.querySelector('.lyric-sheet')){e.stopImmediatePropagation();closeSheet();"));
 assert.ok(remoteSrc.includes("!document.body.classList.contains('lyrics-open')"));
 assert.ok(remoteSrc.includes('e.stopImmediatePropagation();shut();'));
});
