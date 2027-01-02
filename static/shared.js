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
// Two-line display selection: keep the finished previous line in its swiped state before a break or song end,
// and clear the screen HOLD seconds after the final line (or backing vocal + its lead) finishes.
export function twoLinesPair(lyrics,firstLine,index,time,startOf,endOf,breakAfter,{hold=1,lead=1.5,countIn=3,keepPrev=false}={}){
 if(firstLine<0)return [];
 const over=index>=0?lyrics[index]?.over:null;
 const groupEnd=index>=0?Math.max(endOf(index),over!=null?endOf(over):-Infinity):0;
 let shown;
 if(index<0)shown=[firstLine,firstLine+1];
 else if(breakAfter(index)&&time>groupEnd+hold)shown=time<startOf(index+1)-countIn?[]:[index+1,index+2];
 else if(over!=null)shown=[over,index];
 else if(keepPrev)shown=[index-1,index];
 else if(lyrics[index].continues&&time<Math.min(endOf(index),startOf(index+1)-lead))shown=[index-1,index];
 else shown=breakAfter(index)?(index>0&&!breakAfter(index-1)?[index-1,index]:[index]):[index,index+1];
 return shown.filter(i=>i>=0&&i<lyrics.length&&(i===shown.at(-1)||!breakAfter(i)));
}
