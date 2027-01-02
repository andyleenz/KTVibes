import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={addEventListener(){}};
globalThis.matchMedia=()=>({matches:false});
const {SESSION_GAP,sungAgo,activeSessionSung,songSignature,sameSong,compileSession}=await import('../static/shared.js');

test('sungAgo formats Default and Classic relative times',()=>{
 assert.equal(sungAgo(0),'Sung just now');
 assert.equal(sungAgo(59),'Sung just now');
 assert.equal(sungAgo(300),'Sung 5m ago');
 assert.equal(sungAgo(3600),'Sung 1h ago');
 assert.equal(sungAgo(7260),'Sung 2h ago');
 assert.equal(sungAgo(0,true),'부른 곡 · 방금');
 assert.equal(sungAgo(300,true),'부른 곡 · 5분 전');
 assert.equal(sungAgo(3600,true),'부른 곡 · 1시간 전');
});

test('sameSong matches M/V, lyrics, reversed, and unhyphenated uploads',()=>{
 const mv={id:'mv000000001',artist:'BIGBANG',title:'거짓말(LIES)',raw:'BIGBANG - 거짓말(LIES) M/V'};
 const variants=[
  {id:'ly000000001',title:'Bigbang - Lie (Lyrics)',parsed:{artist:'Bigbang',title:'Lie'}},
  {id:'ly000000002',title:'BIGBANG - LIES (Color Coded Lyrics Eng/Rom/Han)',parsed:{artist:'BIGBANG',title:'LIES'}},
  {id:'ly000000003',title:'Lies - BIGBANG [Lyrics]',parsed:{artist:'Lies',title:'BIGBANG'}},
  {id:'ly000000004',title:'BIGBANG Lie Lyrics',parsed:{artist:'',title:'BIGBANG Lie'}},
 ];
 for(const candidate of variants){
  const match=sameSong(mv,candidate);
  assert.ok(match,`expected match for ${candidate.title}`);
  assert.equal(match.exact,false);
 }
 assert.deepEqual(sameSong(mv,{id:mv.id,artist:'Different',title:'Other'}),{exact:true});
});

test('sameSong handles bilingual names and collaborations',()=>{
 const bb={id:'a',artist:'BIGBANG(빅뱅)',title:'거짓말(LIES)'};
 assert.ok(sameSong(bb,{id:'b',artist:'빅뱅',title:'거짓말',raw:'빅뱅 - 거짓말 [가사]'}));
 const jay={id:'c',artist:'周杰倫 Jay Chou',title:'晴天 Sunny Day'};
 assert.ok(sameSong(jay,{id:'d',artist:'Jay Chou',title:'Sunny Day',raw:'Jay Chou - Sunny Day (Lyrics)'}));
 assert.ok(sameSong(jay,{id:'e',artist:'周杰倫',title:'晴天',raw:'周杰倫 - 晴天 (動態歌詞)'}));
 const iu={id:'f',artist:'IU',title:'Palette (feat. G-DRAGON)'};
 assert.ok(sameSong(iu,{id:'g',artist:'IU',title:'Palette',raw:'IU - Palette (Lyrics)'}));
 const iuArtist={id:'h',artist:'IU (feat. G-DRAGON)',title:'Palette'};
 assert.ok(sameSong(iuArtist,{id:'i',artist:'IU',title:'Palette',raw:'IU - Palette (Lyrics)'}));
});

test('sameSong guards against false positives across artists, editions, and short names',()=>{
 assert.equal(sameSong({id:'a',artist:'BIGBANG',title:'거짓말(LIES)'},{id:'b',artist:'티아라',title:'거짓말'}),null);
 assert.equal(sameSong({id:'a',artist:'BIGBANG',title:'Lies'},{id:'b',artist:'BIGBANG',title:'Lies (Remix)'}),null);
 assert.equal(sameSong({id:'a',artist:"Girls' Generation",title:'Genie'},{id:'b',artist:"Girls' Generation",title:'Genie (Japanese Ver.)'}),null);
 assert.equal(sameSong({id:'a',artist:'Oasis',title:'Live Forever'},{id:'b',artist:'Oasis',title:'Live Forever (Live at Maine Road)'}),null);
 assert.ok(sameSong({id:'a',artist:'Oasis',title:'Live Forever',raw:'Oasis - Live Forever (Official Video)'},{id:'b',artist:'Oasis',title:'Live Forever',raw:'Oasis - Live Forever (Lyrics)'}));
 assert.equal(sameSong({id:'a',artist:'IU',title:'Love'},{id:'b',artist:'',title:'Stadium Love',raw:'Stadium Love'}),null);
 assert.ok(sameSong({id:'a',artist:'Taylor Swift',title:"Love Story (Taylor's Version)"},{id:'b',artist:'Taylor Swift',title:'Love Story'}));
 assert.equal(sameSong({id:'a',artist:'Taylor Swift',title:"Love Story (Taylor's Version)"},{id:'b',artist:'Taylor Swift',title:"All Too Well (Taylor's Version)"}),null);
 assert.equal(sameSong({id:'a',artist:'BTS',title:'Intro: Persona'},{id:'b',artist:'BTS',title:'Intro: Singularity'}),null);
 assert.equal(sameSong({id:'a',artist:'APRIL',title:'Oh! My Mistake'},{id:'b',artist:'APRIL',title:'Oh, Pretty Woman'}),null);
 assert.equal(sameSong({id:'a',artist:'바비킴',title:'사랑, 그놈'},{id:'b',artist:'바비킴',title:'안녕 내 사랑'}),null);
});

test('activeSessionSung enforces 6h idle gap client-side',()=>{
 const now=100000;
 const plays=[
  {id:'old',at:now-14*3600},
  {id:'s1',at:now-5*3600},
  {id:'s2',at:now-1*3600},
 ];
 assert.deepEqual(activeSessionSung(plays,now).map(p=>p.id),['s2','s1']);
 const overnight=[
  {id:'o1',at:now-8*3600},
  {id:'o2',at:now-4*3600},
  {id:'o3',at:now-1*3600},
 ];
 assert.deepEqual(activeSessionSung(overnight,now).map(p=>p.id),['o3','o2','o1']);
 assert.deepEqual(activeSessionSung([{id:'expired',at:now-SESSION_GAP-1}],now),[]);
});

test('compileSession prioritizes exact stage/queue over fuzzy matches and sung marks',()=>{
 const now=50000;
 const state={
  current:{id:'stage1',artist:'BIGBANG',title:'거짓말(LIES)',status:'ready'},
  upcoming:[{id:'queue1',artist:'IU',title:'좋은 날',status:'ready'}],
  sung:[
   {id:'sung1',artist:'BIGBANG',title:'거짓말(LIES)',at:now-3600},
   {id:'sung2',artist:'Oasis',title:'Live Forever',at:now-1800},
  ],
 };
 const session=compileSession(state,now);
 assert.deepEqual(session.lookup(songSignature({id:'stage1',artist:'BIGBANG',title:'거짓말(LIES)'})),{kind:'stage',exact:true,item:state.current});
 assert.deepEqual(session.lookup({id:'stageAlt',artist:'BIGBANG',title:'Lie',raw:'BIGBANG - Lie (Lyrics)'}),{kind:'stage',exact:false,item:state.current});
 assert.deepEqual(session.lookup({id:'queue1',artist:'IU',title:'좋은 날'}),{kind:'queue',exact:true,n:1,item:state.upcoming[0]});
 assert.deepEqual(session.lookup({id:'queueAlt',artist:'IU',title:'좋은 날',raw:'IU - 좋은 날 [가사]'}),{kind:'queue',exact:false,n:1,item:state.upcoming[0]});
 const oasis=session.lookup({id:'oasisAlt',artist:'Oasis',title:'Live Forever',raw:'Oasis - Live Forever (Lyrics)'});
 assert.equal(oasis.kind,'sung');
 assert.equal(oasis.exact,false);
 assert.equal(oasis.label,'Sung 30m ago');
 assert.equal(oasis.labelKo,'부른 곡 · 30분 전');
 assert.equal(session.lookup({id:'fresh',artist:'Queen',title:'Bohemian Rhapsody'}),null);
});
