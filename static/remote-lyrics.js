// Live lyrics on the remote: the playing song's words, filled word by word in step with the TV.
// remote.js calls lyricsState() on every state update; the view fetches lines itself (broadcasts leave them out).
import {$,el,api,clock,thumbnail,livePosition,REDUCED} from './shared.js';
import {cycleVoice,swapVoices,togglePinkAmber} from './voice-edit.js';

let state=null,send=null,lines=[],loaded='',frame=0,manual=0,lineEls=[],unitEls=[],shown=null,swiped=false,y=0,song='',second=-1,editing=null;
const view=$('lyrics-view'),list=$('lv-lines'),scroller=$('lv-scroll'),positionEl=$('lv-position'),fillEl=$('lv-fill');
const setY=v=>{const min=scroller.clientHeight&&list.offsetHeight?Math.min(0,scroller.clientHeight-list.offsetHeight*.85):-Infinity;y=Math.max(min,Math.min(0,v));list.style.transform=`translateY(${y}px)`;};

const startOf=i=>lines[i]?.units?.[0]?.[1]??lines[i]?.t??Infinity;
const endOf=i=>lines[i]?.units?.at(-1)?.[2]??startOf(i+1);

function setVoice(i,voice){
 if(!lines[i])return;
 if(voice&&lines[i].text){lines[i].voice=voice;if(lineEls[i])lineEls[i].dataset.voice=voice;}
 else{delete lines[i].voice;if(lineEls[i])delete lineEls[i].dataset.voice;}
}

function build(keepScroll=false){
 const prevY=y;
 lineEls=[];unitEls=[];shown=null;
 if(!lines.length){setY(0);const none=el('div',undefined,'lv-none');none.append(el('p','No lyrics'));if(state?.current&&!editing)none.append(el('button','Find lyrics','lv-find'));list.replaceChildren(none);return;}  // remote.js opens the picker
 list.replaceChildren(...lines.map((line,i)=>{
  const p=el('p',line.units?undefined:line.text||'♪');p.dir='auto';if(line.voice)p.dataset.voice=line.voice;if(!line.text)p.classList.add('empty');
  unitEls[i]=(line.units||[]).map(([text])=>{const span=el('span',text,'w');p.append(span);return span;});
  lineEls[i]=p;return p;
 }));
 setY(keepScroll?prevY:0);
}

async function load(){
 const c=state?.current,want=c?`${c.key}:${c.lyrics_rev||0}`:'';
 if(want===loaded)return;loaded=want;
 if(!c){lines=[];build();return;}
 try{const body=await api('/api/current/lyrics');if(loaded!==want)return;lines=body.key===c.key&&body.lines||[];}catch{if(loaded!==want)return;loaded='';lines=[];}  // '' retries on the next update
 build();
}

function header(){
 const c=state?.current;
 $('lv-play').classList.toggle('playing',!!state?.playing);$('lv-play').setAttribute('aria-label',state?.playing?'Pause':'Play');
 if((c?.key||'')===song)return;song=c?.key||'';
 $('lv-title').textContent=c?.title||'Nothing playing';$('lv-artist').textContent=c?.artist||'';
 $('lv-art').src=c?thumbnail(c.id):'';
}

function tick(){
 if(editing){frame=0;return;}
 frame=requestAnimationFrame(tick);
 const c=state?.current,at=c?livePosition(state):0,time=at+(state?.offset||0);  // lyric times run on the offset clock
 if(c&&Math.floor(at)!==second){second=Math.floor(at);positionEl.textContent=clock(at);fillEl.style.width=`${c.duration?Math.min(100,at/c.duration*100):0}%`;}
 if(!lines.length||editing)return;
 let place=-1;for(let i=0;i<lines.length;i++){if(startOf(i)<=time)place=i;else break;}
 // A sung line stays lit through a pause until the next one starts; only an instrumental break (4s past its last
 // word) dims it, and once dimmed it stays dim.
 const gap=place>=0&&time>endOf(place)+4;
 if(shown!==`${place}${gap}`){
  shown=`${place}${gap}`;
  lineEls.forEach((p,i)=>{p.className=i===place&&!gap?'now':i<=place?'past':i===place+1?'next':'';});
  if(Date.now()>manual&&lineEls[place])setY(scroller.clientHeight*.3-lineEls[place].offsetTop);
 }
 // Words: sung, the one being sung (filled left to right), and the rest dimmed.
 const range=[Math.max(0,place-1),Math.min(lines.length-1,place+1)];
 for(let i=range[0];i<=range[1];i++){
  const units=lines[i].units;if(!units)continue;
  units.forEach(([,from,to],n)=>{
   const span=unitEls[i][n],cls=to<=time?'w sung':from<=time?'w cur':'w';
   if(span.className!==cls)span.className=cls;
   if(cls==='w cur')span.style.setProperty('--f',`${Math.round((time-from)/Math.max(.05,to-from)*100)}%`);
  });
 }
}

// Scrolling by hand pauses following the song for 4s.
const hold=()=>{manual=Date.now()+4000;};
scroller.addEventListener('wheel',e=>{hold();setY(y-e.deltaY);},{passive:true});
let touchY=null,touchStartY=null;
scroller.addEventListener('touchstart',e=>{touchY=touchStartY=e.touches[0].clientY;swiped=false;},{passive:true});
scroller.addEventListener('touchmove',e=>{if(touchY==null)return;hold();const cy=e.touches[0].clientY;if(Math.abs(cy-touchStartY)>8)swiped=true;const dy=cy-touchY;touchY=cy;list.classList.add('dragging');setY(y+dy);},{passive:true});
scroller.addEventListener('touchend',()=>{touchY=touchStartY=null;list.classList.remove('dragging');});

// Tapping a word jumps the song to that word; elsewhere on a line, to the line. In edit mode, tapping cycles its singer color.
list.addEventListener('click',e=>{
 const i=lineEls.indexOf(e.target.closest('p'));if(i<0||swiped)return;
 if(editing){
  if(editing.busy||!lines[i]?.text)return;
  setVoice(i,cycleVoice(lines[i].voice));
  editing.voicesEdited=true;
  navigator.vibrate?.(6);
  return;
 }
 if(!send||!state?.current)return;
 const word=unitEls[i].indexOf(e.target.closest('.w')),at=word>=0?lines[i].units[word][1]:startOf(i);if(!isFinite(at))return;
 manual=0;send({action:'seek',position:Math.max(0,at-(state.offset||0))});
});

function setEditBusy(busy,autoLabel='Auto'){
 if(editing)editing.busy=busy;
 for(const id of ['lv-swap','lv-palette','lv-auto','lv-clear','lv-cancel','lv-save'])$(id).disabled=busy;
 $('lv-auto').textContent=autoLabel;
}

function exitEdit(fromHistory=false){
 if(!editing)return;
 const {standalone}=editing;
 editing=null;
 view.classList.remove('editing');$('lv-edit').hidden=true;
 setEditBusy(false);
 if(standalone)closeLyrics(fromHistory);
 else{loaded='';song=null;shown=null;header();load();if(!view.hidden&&!frame)frame=requestAnimationFrame(tick);}
}

export async function editVoices(targetSong,sender,notify){
 if(!targetSong?.id)return;
 send=sender||send;
 const standalone=view.hidden||state?.current?.id!==targetSong.id;
 if(view.hidden){
  view.hidden=false;view.dataset.duet=state?.duet_mode||'auto';document.body.classList.add('lyrics-open');try{history.pushState({lyrics:true},'');}catch{}
 }
 if(frame){cancelAnimationFrame(frame);frame=0;}
 editing={id:targetSong.id,title:targetSong.title,artist:targetSong.artist,standalone,voicesEdited:true,busy:false,notify};
 view.classList.add('editing');$('lv-edit').hidden=false;
 $('lv-title').textContent=targetSong.title;$('lv-artist').textContent=targetSong.artist||'';
 $('lv-art').src=targetSong.thumbnail||thumbnail(targetSong.id);
 setEditBusy(true);
 const prevLen=lines.length;
 try{
  const body=await api(`/api/songs/${encodeURIComponent(targetSong.id)}/voices`);
  if(!editing||editing.id!==targetSong.id)return;
  lines=body.lines||[];
  editing.voicesEdited=!!body.voices_edited;
  build(!standalone&&lines.length===prevLen);
  setEditBusy(false);
 }catch(err){
  if(!editing||editing.id!==targetSong.id)return;
  notify?.(err.message||'Could not load lyrics',undefined,'err');
  exitEdit();
 }
}

export function openLyrics(sender){
 send=sender;if(!view.hidden)return;
 view.hidden=false;view.dataset.duet=state?.duet_mode||'auto';document.body.classList.add('lyrics-open');try{history.pushState({lyrics:true},'');}catch{}
 song=null;second=-1;header();load();shown=null;manual=0;cancelAnimationFrame(frame);tick();
}
export function closeLyrics(fromHistory){
 if(view.hidden)return;
 if(editing){exitEdit(fromHistory);return;}
 cancelAnimationFrame(frame);frame=0;view.hidden=true;document.body.classList.remove('lyrics-open');
 if(!fromHistory&&history.state?.lyrics){try{history.back();}catch{}}
}
export function lyricsState(next){
 const seeked=state&&next.seek_id!==state.seek_id;state=next;view.dataset.duet=state?.duet_mode||'auto';
 if(view.hidden||editing)return;
 header();load();if(seeked)manual=0,shown=null;
}

$('lv-swap').onclick=()=>{
 if(!editing||editing.busy)return;
 const swapped=swapVoices(lines.map(l=>l.voice??null));
 swapped.forEach((v,i)=>{if(lines[i]?.text)setVoice(i,v);});
 editing.voicesEdited=true;
 navigator.vibrate?.(6);
};
$('lv-palette').onclick=()=>{
 if(!editing||editing.busy)return;
 const next=togglePinkAmber(lines.map(l=>l.voice??null));
 next.forEach((v,i)=>{if(lines[i]?.text)setVoice(i,v);});
 editing.voicesEdited=true;
 navigator.vibrate?.(6);
};
$('lv-clear').onclick=()=>{
 if(!editing||editing.busy)return;
 lines.forEach((_,i)=>setVoice(i,null));
 editing.voicesEdited=true;
 navigator.vibrate?.(6);
};
$('lv-auto').onclick=async()=>{
 if(!editing||editing.busy)return;
 const current=editing;
 setEditBusy(true,'Detecting…');
 try{
  const body=await api(`/api/songs/${encodeURIComponent(current.id)}/voices?detect=true`);
  if(editing!==current)return;
  const fresh=body.lines||[];
  if(fresh.length===lines.length)fresh.forEach((l,i)=>setVoice(i,l.voice||null));
  current.voicesEdited=false;
  current.notify?.('Auto-detected singer colors');
 }catch(err){
  if(editing!==current)return;
  current.notify?.(err.message||'Auto-detection failed',undefined,'err');
 }finally{
  if(editing===current)setEditBusy(false);
 }
};
$('lv-cancel').onclick=()=>exitEdit();
$('lv-save').onclick=async()=>{
 if(!editing||editing.busy)return;
 const current=editing;
 const voices=lines.map(l=>(l.text?l.voice||null:null));
 setEditBusy(true);
 try{
  await api(`/api/songs/${encodeURIComponent(current.id)}/voices`,{
   method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({voices,voices_edited:current.voicesEdited}),
  });
  if(editing!==current)return;
  current.notify?.('Saved singer colors');
  exitEdit();
 }catch(err){
  if(editing!==current)return;
  current.notify?.(err.message||'Could not save colors',undefined,'err');
  setEditBusy(false);
 }
};

$('lv-close').onclick=()=>closeLyrics();
$('lv-play').onclick=()=>$('hero-play').click();
$('lv-skip').onclick=()=>$('skip').click();
$('lv-settings').onclick=()=>$('open-controls').click();
addEventListener('popstate',()=>{if(!history.state?.lyrics)closeLyrics(true);});
addEventListener('keydown',e=>{if(e.key==='Escape'&&!view.hidden&&!document.body.classList.contains('sheet-open')&&!document.querySelector('.lyric-sheet')){e.stopImmediatePropagation();closeLyrics();}});
if(REDUCED.matches)list.classList.add('still');
