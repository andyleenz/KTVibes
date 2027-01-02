import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {lyricsBadge,prepLabel,prepStatus}=await import('../static/shared.js');

test('lyricsBadge maps synced, plain, instrumental, and none statuses',()=>{
 assert.deepEqual(lyricsBadge('synced'),{cls:'synced',text:'Lyrics',ko:'가사'});
 assert.deepEqual(lyricsBadge('plain'),{cls:'plain',text:'Unsynced',ko:'무싱크'});
 assert.deepEqual(lyricsBadge('instrumental'),{cls:'none',text:'Instrumental',ko:'연주곡'});
 assert.deepEqual(lyricsBadge('none'),{cls:'none',text:'No lyrics',ko:'가사 없음'});
 assert.equal(lyricsBadge('unknown'),null);
 assert.equal(lyricsBadge(null),null);
});

test('prepLabel and prepStatus report plain-lyrics alignment and AI transcription substeps',()=>{
 assert.deepEqual(prepLabel({status:'syncing',step:'aligning_plain',progress:0.42}),{percent:42,text:'Syncing plain lyrics'});
 assert.equal(prepStatus({status:'syncing',step:'aligning_plain',progress:0.42}),'Syncing plain lyrics 42%');
 assert.deepEqual(prepLabel({status:'syncing',step:'transcribing',progress:0.8}),{percent:80,text:'Transcribing vocals'});
});

test('remote.js wires lazy lyrics probing, unsynced option badges, and opt-in AI transcription',()=>{
 const remote=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 const classic=fs.readFileSync(new URL('../static/classic-remote.js',import.meta.url),'utf8');
 assert.ok(remote.includes("api('/api/search/lyrics-status'"),'remote lazily probes visible search results');
 assert.ok(remote.includes("api('/api/config')"),'remote reads GPU and transcription capabilities');
 assert.ok(remote.includes('lyricsBadge('),'remote uses shared lyricsBadge formatter');
 assert.ok(remote.includes('aligns to vocals'),'lyrics picker marks unsynced plainLyrics options');
 assert.ok(remote.includes("/lyrics/transcribe"),'lyrics picker calls opt-in AI transcription endpoint');
 assert.ok(classic.includes('Generated lyrics for'),'classic remote formats generated lyrics toast');
});

test('TV and remote no-lyrics screens expose a direct AI generate button',()=>{
 const tvHtml=fs.readFileSync(new URL('../static/tv.html',import.meta.url),'utf8');
 const tvJs=fs.readFileSync(new URL('../static/tv.js',import.meta.url),'utf8');
 const remoteLyrics=fs.readFileSync(new URL('../static/remote-lyrics.js',import.meta.url),'utf8');
 const remote=fs.readFileSync(new URL('../static/remote.js',import.meta.url),'utf8');
 const noLyricsStart=tvHtml.indexOf('id="no-lyrics"');
 const noLyricsClose=tvHtml.indexOf('</div>',noLyricsStart);
 assert.ok(noLyricsStart>=0&&noLyricsClose>noLyricsStart,'tv.html contains #no-lyrics container');
 assert.ok(tvHtml.slice(noLyricsStart,noLyricsClose).includes('id="tv-generate"'),'tv.html places #tv-generate inside #no-lyrics');
 assert.ok(tvJs.includes('can_transcribe'),'tv.js reads can_transcribe from /api/config');
 assert.ok(tvJs.includes("$('tv-generate').onclick"),'tv.js wires #tv-generate click handler');
 assert.ok(tvJs.includes('updateNoLyrics('),'tv.js updates no-lyrics generate button state');
 assert.ok(tvJs.includes('/lyrics/transcribe'),'tv.js calls /lyrics/transcribe endpoint');
 assert.ok(remoteLyrics.includes('.lv-generate'),'remote-lyrics.js manages .lv-generate button');
 assert.ok(remoteLyrics.includes('export function setLyricsCapabilities('),'remote-lyrics.js exports setLyricsCapabilities');
 assert.ok(remoteLyrics.includes('export function setLyricsGenerating('),'remote-lyrics.js exports setLyricsGenerating');
 assert.ok(remote.includes('setLyricsCapabilities(capabilities)'),'remote.js forwards capabilities to remote-lyrics.js');
 assert.ok(remote.includes("e.target.closest('.lv-generate')"),'remote.js handles .lv-generate clicks');
 assert.ok(remote.includes('auto_transcribe:!!c.auto_transcribe'),'remote.js reads auto_transcribe capability');
 assert.ok(remote.includes('may take a minute on CPU'),'remote.js notes slower CPU transcription time');
 assert.ok(remote.includes("o.source==='ai'")&&remote.includes('AI generated'),'remote.js renders active AI-generated lyrics card');
 assert.ok(remote.includes('!aiCurrent'),'remote.js avoids duplicating generate button when AI lyrics are active');
});
