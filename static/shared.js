export const $ = id => document.getElementById(id);
export function el(tag, text, className) { const node=document.createElement(tag); if(text!==undefined)node.textContent=text; if(className)node.className=className; return node; }
// A page left open across a KTVibes update reloads once to pick up the new files.
let build;
function reloadIfUpdated(next){if(!next)return false;if(build===undefined)build=next;if(next===build)return false;location.reload();return true;}
// onEvent gets any other server message, such as a cheer for the TV.
export function connect(role, onState, onError, onOpen, onEvent) {
  let socket;
  function open(){
    socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/ws?role=${role}`);
    socket.onopen=()=>{$('connection').textContent='Connected';$('connection').classList.add('online');$('connection').classList.remove('lost');onOpen?.();};
    socket.onmessage=e=>{const data=JSON.parse(e.data);if(data.type==='state'){if(reloadIfUpdated(data.build))return;onState(data);}else if(data.type==='error')onError(data.message);else onEvent?.(data);};
    socket.onclose=e=>{$('connection').textContent='Disconnected';$('connection').classList.remove('online');$('connection').classList.add('lost');setTimeout(open,1500);};
  }
  open();
  return message=>{if(socket.readyState===WebSocket.OPEN)socket.send(JSON.stringify(message));else onError('Reconnecting. Please try again.');};
}
export async function api(path, options){
  const response=await fetch(path,options);let data;
  // A proxy or crash can answer with plain text; report the status rather than a JSON parse error.
  try{data=await response.json();}catch{throw new Error(`Server error (${response.status}). Please try again.`);}
  // retryAfter (seconds, from Retry-After) lets a caller wait out a busy or rate-limited service.
  if(!response.ok)throw Object.assign(new Error(typeof data.detail==='string'?data.detail:'Please check the song details.'),{retryAfter:Number(response.headers.get('Retry-After'))||0});
  return data;
}
export const REDUCED = matchMedia('(prefers-reduced-motion: reduce)');
export const thumbnail = (id, size='mqdefault') => `https://i.ytimg.com/vi/${id}/${size}.jpg`;
export const clock = seconds => `${Math.floor((seconds||0)/60)}:${String(Math.floor((seconds||0)%60)).padStart(2,'0')}`;
// Sliders fire many input events; send at most one every `ms`, always ending on the final value.
export function throttle(fn, ms=120){let last=0,timer;return value=>{clearTimeout(timer);const wait=last+ms-Date.now();if(wait<=0){last=Date.now();fn(value);}else timer=setTimeout(()=>{last=Date.now();fn(value);},wait);};}
// Preparation status, as both screens describe it.
// The step a song is on, by status and then step (the server's names for them).
const STEPS={queued:'Waiting',downloading:'Downloading',separating:'Separating vocals',syncing:'Finding lyrics',ready:'Ready',error:'Error preparing'};
const SUBSTEPS={timing:'Timing lyrics'};
export function prepLabel(item){const percent=item.progress?Math.round(item.progress*100):null;return {percent,text:SUBSTEPS[item.step]||STEPS[item.status]||'Preparing'};}
// Sliders paint their own filled track from --v (0–1); call after setting a value in code.
export function syncRanges(){for(const range of document.querySelectorAll('input[type=range]'))range.style.setProperty('--v',(range.value-range.min)/((range.max-range.min)||1));}
document.addEventListener('input',e=>{if(e.target.type==='range')syncRanges();});
// 신곡: songs prepared in the last week, newest first; the newest numbers when none are that recent.
export function newSongs(songs,now=Date.now()/1000){const week=songs.filter(s=>now-s.prepared<7*86400).sort((a,b)=>b.prepared-a.prepared);return (week.length?week:[...songs].sort((a,b)=>b.number-a.number)).slice(0,10);}
// Pronunciation guides: the glyph on the TV's badge and the Classic handset's key, and the badge's label.
export const GUIDE_BADGES={off:['–','Guide off'],latin:['Aa','Romanization'],jyutping:['粵','Jyutping'],hangul:['가','한글'],kana:['あ','Japanese kana']};
// The wording for a song that isn't ready yet, shared by the TV and the remote.
export function prepStatus(item){const {percent,text}=prepLabel(item);return percent==null||item.status==='error'?text:`${text} ${percent}%`;}
// The TV reports every two seconds. Other broadcasts repeat the last report, so keep
// advancing from our estimate. A late report can catch up without rewinding the lyrics.
export function syncPosition(s,previous,now=Date.now()/1000){
 s.received=now;
 s.anchor=s.floor=s.position;
 // Allow a second of jitter, then stop predicting if the TV stalls.
 s.limit=s.position+3*(s.speed||1);
 if(!s.current||s.current.key!==previous?.current?.key||s.seek_id!==previous.seek_id)return;
 s.floor=livePosition(previous,now);
 if(s.position===previous.position){
  s.anchor=predicted(previous,now);
  s.limit=previous.limit;
 }
}
function predicted(s,now){
 const run=s.playing&&s.position>0?(now-s.received)*(s.speed||1):0;
 return Math.min(s.limit,s.anchor+run);
}
export function livePosition(s,now=Date.now()/1000){
 if(!s.current)return 0;
 return Math.min(Math.max(s.floor,predicted(s,now)),s.current.duration||Infinity);
}
// Session play marks: a singing session stays active while consecutive plays are within 6 hours.
export const SESSION_GAP=6*3600;
export function serverNow(state,nowMs=Date.now()){
 return state?.server_time!=null&&state?.received!=null?state.server_time+(nowMs/1000-state.received):nowMs/1000;
}
export function sungAgo(seconds,classic=false){
 const s=Math.max(0,seconds);
 if(s<60)return classic?'부른 곡 · 방금':'Sung just now';
 if(s<3600){const m=Math.floor(s/60);return classic?`부른 곡 · ${m}분 전`:`Sung ${m}m ago`;}
 const h=Math.floor(s/3600);return classic?`부른 곡 · ${h}시간 전`:`Sung ${h}h ago`;
}
export function activeSessionSung(sung=[],now=Date.now()/1000){
 let prev=now;const active=[];
 for(const item of [...sung].sort((a,b)=>(b?.at||0)-(a?.at||0))){
  if(typeof item?.at!=='number'||!Number.isFinite(item.at))continue;
  if(prev-item.at>SESSION_GAP)break;
  active.push(item);prev=Math.min(prev,item.at);
 }
 return active;
}
const NOISE_BRACKET=/\s*[\[(（【][^\]）)】]*(?:official|music\s+video|lyrics?|lyric\s+video|color\s*coded|han[/\s]*rom|rom[/\s]*eng|eng\s*sub|pinyin|m[./]?v|audio|visualizer|special\s*clip|performance|4k|hd|hq|remaster(?:ed)?|clean|explicit|full\s*ver|官方|歌詞|歌词|字幕|動態歌詞|动态歌词|뮤직비디오|가사|자막|음원)[^\]）)】]*[\])）】]/gi;
const NOISE_TRAIL=/(?:\s*(?:[-–—|｜]|\/\/))?\s*(?:official\s+)?(?:music\s+video|m[./]?v|lyric\s*video|color\s*coded\s*lyrics?|lyrics?|audio|visualizer|가사|歌詞|歌词)\s*$/i;
const NOISE_TOKEN=/^(?:official|mv|musicvideo|lyrics?|lyricvideo|audio|visualizer|colorcoded|colorcodedlyrics|hanromeng|romeng|engsub|pinyin|4k|hd|hq|remaster|remastered|clean|explicit|fullver|officialvideo|officialmusicvideo|officialaudio|가사|자막|음원|뮤직비디오|歌詞|歌词|字幕|官方)$/;
const EDITION_PATTERNS=[
 ['remix',/\bremix\b|리믹스/i],
 ['acoustic',/\b(?:acoustic|unplugged)\b|어쿠스틱/i],
 ['cover',/\bcover(?:ed\s+by)?\b|커버/i],
 ['medley',/\bmedley\b/i],
 ['live',/(?:[\[(（【][^\]）)】]*\blive\b[^\]）)】]*[\])）】]|\blive\s+(?:ver(?:sion|\.)?|concert|tour|stage|at\b|in\b|session|clip))/i],
 ['ja',/\b(?:japanese|jpn|jp)\s*ver(?:sion|\.)?|일본어\s*(?:버전|ver)?/i],
 ['en',/\b(?:english|eng)\s*ver(?:sion|\.)?|영어\s*(?:버전|ver)?/i],
 ['ko',/\b(?:korean|kor)\s*ver(?:sion|\.)?|한국어\s*(?:버전|ver)?/i],
 ['zh',/\b(?:chinese|mandarin|cantonese|chn)\s*ver(?:sion|\.)?|중국어\s*(?:버전|ver)?/i],
 ['pt2',/\b(?:part|pt\.?)\s*(?:2|ii)\b/i],
 ['pt3',/\b(?:part|pt\.?)\s*(?:3|iii)\b/i],
];
const QUALIFIER_SEG=/^(?:taylor'?s\s+version|from\s+the\s+vault|remaster(?:ed)?(?:\s+\d{4})?|\d{4}\s+remaster(?:ed)?|deluxe(?:\s+edition)?|expanded(?:\s+edition)?|bonus\s+track|explicit|clean|mono|stereo|anniversary(?:\s+edition)?|radio\s+edit|single\s+version|album\s+version)$/i;
const HAS_CJK=/[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]/;
const HAS_LATIN=/[a-z]/i;
const CJK_RUN=/[\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]+/g;
const LATIN_RUN=/[a-z0-9][a-z0-9\s'&-]*/gi;
function stripNoise(text){
 let out=String(text||'').replace(NOISE_BRACKET,' ').replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F]/gu,' ');
 out=out.replace(/[\[(（]\s*(?:feat\.?|ft\.?|featuring|prod\.?)\s+[^\])）]+[\])）]/gi,' ').replace(/\s+(?:feat\.?|ft\.?|featuring|prod\.?)\s+.+$/i,' ');
 let prev;do{prev=out;out=out.replace(NOISE_TRAIL,'').trim();}while(out!==prev);
 return out.replace(/\s+/g,' ').trim();
}
function normKey(text,isArtist=false){
 let s=String(text||'').normalize('NFKD').replace(/\p{M}+/gu,'').toLowerCase().trim();
 if(isArtist)s=s.replace(/(?:\s*-\s*topic|vevo|official)$/,'').trim();
 return s.replace(/[^\p{L}\p{N}]+/gu,'').normalize('NFC');
}
function editionsOf(text){
 return EDITION_PATTERNS.filter(([,re])=>re.test(text)).map(([tag])=>tag).sort().join(',');
}
function addTitleKey(keys,raw,allowSingle=false){
 const k=normKey(raw);
 if(!k||NOISE_TOKEN.test(k))return;
 if(k.length>=2||allowSingle)keys.add(k);
 if(/^[a-z0-9]+$/.test(k)&&k.length>=4&&k.endsWith('s')&&!/(?:ss|us|is)$/.test(k))keys.add(k.slice(0,-1));
}
function extractTitleKeys(text,keys=new Set()){
 const clean=stripNoise(text);
 if(!clean)return keys;
 addTitleKey(keys,clean,true);
 for(const seg of clean.split(/[()（）[\]【】/]+/)){
  const t=seg.trim();if(!t||QUALIFIER_SEG.test(t))continue;
  addTitleKey(keys,t);
  if(HAS_CJK.test(t)&&HAS_LATIN.test(t)){
   const cjk=(t.match(CJK_RUN)||[]).join('');
   const latin=(t.match(LATIN_RUN)||[]).join(' ');
   if(cjk)addTitleKey(keys,cjk);
   if(latin)addTitleKey(keys,latin);
  }
 }
 return keys;
}
function extractArtist(artist){
 const base=String(artist||'').replace(/\s*-\s*topic$/i,'').trim();
 const keys=new Set(),raws=new Set();
 const push=part=>{
  const cleaned=part.replace(/(?:vevo|official)$/i,'').trim();
  const k=normKey(cleaned,true);
  if(k.length>=2){keys.add(k);raws.add(cleaned.toLowerCase());}
 };
 if(!base)return {keys,raws};
 push(base);
 const primary=base.split(/\s+\b(?:feat\.?|ft\.?|featuring|with|x)\b\s*|[×&,、]/i)[0];
 if(primary)push(primary);
 for(const seg of base.split(/[()（）[\]【】/]+/)){
  const t=seg.trim();if(!t)continue;
  push(t);
  if(HAS_CJK.test(t)&&HAS_LATIN.test(t)){
   const cjk=(t.match(CJK_RUN)||[]).join('');
   const latin=(t.match(LATIN_RUN)||[]).join(' ');
   if(cjk)push(cjk);
   if(latin)push(latin);
  }
 }
 return {keys,raws};
}
function intersects(a,b){for(const v of a)if(b.has(v))return true;return false;}
function matchesCombined(rawSide,knownSide){
 const hay=rawSide.lowerRaw??rawSide.cleanRaw.toLowerCase();
 if(!hay)return false;
 const isWord=ch=>/[a-z0-9]/i.test(ch||'');
 for(const art of knownSide.artistRaws){
  if(!art||art.length>=hay.length)continue;
  let rem=null;
  if(hay.startsWith(art)&&!(isWord(art.at(-1))&&isWord(hay[art.length])))rem=hay.slice(art.length);
  else if(hay.endsWith(art)&&!(isWord(art[0])&&isWord(hay[hay.length-art.length-1])))rem=hay.slice(0,hay.length-art.length);
  if(rem===null)continue;
  const trimmed=rem.replace(/^[\s\-–—|｜:：,]+|[\s\-–—|｜:：,]+$/g,'');
  if(trimmed&&intersects(extractTitleKeys(trimmed),knownSide.titles))return true;
 }
 return false;
}
export function songSignature(song){
 if(!song)return {id:'',editions:'',artists:new Set(),artistRaws:new Set(),titles:new Set(),cleanRaw:'',lowerRaw:''};
 const artist=song.parsed?.artist??song.artist??'';
 const title=song.parsed?.title??song.title??'';
 const raw=song.raw??(song.parsed?song.title:'')??'';
 const {keys:artists,raws:artistRaws}=extractArtist(artist);
 const titles=extractTitleKeys(title);
 const cleanRaw=stripNoise(raw||title);
 const bracketed=cleanRaw.match(/【([^】]+)】/);
 if(bracketed)extractTitleKeys(bracketed[1],titles);
 return {id:song.id||'',editions:editionsOf(`${title} ${raw}`),artists,artistRaws,titles,cleanRaw,lowerRaw:cleanRaw.toLowerCase()};
}
export function sameSong(a,b){
 const sigA=a?.titles instanceof Set?a:songSignature(a);
 const sigB=b?.titles instanceof Set?b:songSignature(b);
 if(sigA.id&&sigB.id&&sigA.id===sigB.id)return {exact:true};
 if(sigA.editions!==sigB.editions)return null;
 if(intersects(sigA.artists,sigB.artists)&&intersects(sigA.titles,sigB.titles))return {exact:false};
 if(intersects(sigA.artists,sigB.titles)&&intersects(sigA.titles,sigB.artists))return {exact:false};
 if(matchesCombined(sigA,sigB)||matchesCombined(sigB,sigA))return {exact:false};
 return null;
}
export function compileSession(state,now=serverNow(state)){
 const stage=state?.current&&state.current.status!=='error'?{item:state.current,sig:songSignature(state.current)}:null;
 const queue=(state?.upcoming||[]).map((item,i)=>({item,n:i+1,sig:songSignature(item)})).filter(x=>x.item.status!=='error');
 const sung=activeSessionSung(state?.sung||[],now).map(entry=>({entry,sig:songSignature(entry)}));
 if(!stage&&!queue.length&&!sung.length)return {lookup:()=>null};
 const queueById=new Map();for(const q of queue)if(q.sig.id&&!queueById.has(q.sig.id))queueById.set(q.sig.id,q);
 const sungById=new Map();for(const s of sung)if(s.sig.id&&!sungById.has(s.sig.id))sungById.set(s.sig.id,s);
 return {
  lookup(songOrSig){
   const sig=songOrSig?.titles instanceof Set?songOrSig:songSignature(songOrSig);
   if(sig.id){
    if(stage&&sig.id===stage.sig.id)return {kind:'stage',exact:true,item:stage.item};
    const exactQ=queueById.get(sig.id);
    if(exactQ)return {kind:'queue',exact:true,n:exactQ.n,item:exactQ.item};
   }
   if(stage&&sameSong(sig,stage.sig))return {kind:'stage',exact:false,item:stage.item};
   const fuzzyQ=queue.find(q=>sameSong(sig,q.sig));
   if(fuzzyQ)return {kind:'queue',exact:false,n:fuzzyQ.n,item:fuzzyQ.item};
   const hit=(sig.id&&sungById.get(sig.id))||sung.find(s=>sameSong(sig,s.sig));
   if(hit)return {kind:'sung',exact:!!(sig.id&&sig.id===hit.sig.id),at:hit.entry.at,label:sungAgo(now-hit.entry.at,false),labelKo:sungAgo(now-hit.entry.at,true)};
   return null;
  },
 };
}
