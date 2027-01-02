import test from 'node:test';
import assert from 'node:assert/strict';

globalThis.document={
 addEventListener(){},
 createElement(tag){return {tag,textContent:'',className:'',dataset:{},children:[],append(...nodes){this.children.push(...nodes);}};},
};
globalThis.matchMedia=()=>({matches:false});
const {toastParts}=await import('../static/classic-remote.js');

test('classic jump toasts use friendly -해요 wording with 점프/간주 keys',()=>{
 const cases=[
  ['Skipped intro','점프','grn','전주점프','가사 시작 전으로 이동했어요 · Jumped to count-in'],
  ['Skipped break','점프','grn','간주점프','가사 시작 전으로 이동했어요 · Jumped to count-in'],
  ['Can’t skip while singing','간주','amb','노래 중에는 점프할 수 없어요','Only during intros & breaks'],
  ['Lyrics are about to start','간주','amb','곧 가사가 시작돼요','Lyrics starting soon'],
  ['No more lyrics in this song','간주','amb','남은 가사가 없어요','No more lyrics in this song'],
  ['No synced lyrics','간주','amb','싱크 가사가 없어요','No synced lyrics'],
 ];
 for(const [input,key,tone,main,sub] of cases){
  const parts=toastParts(input);
  assert.equal(parts.key,key);
  assert.equal(parts.tone,tone);
  const first=typeof parts.body[0]==='string'?parts.body[0]:parts.body[0].textContent;
  assert.equal(first,main);
  assert.equal(parts.body[1].textContent,sub);
 }
});
