import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import ts from 'typescript';
const read=name=>readFileSync(new URL('../components/local-science/showcase-'+name,import.meta.url),'utf8');
const code=ts.transpileModule(read('data.ts'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
const data=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
const theater=read('theater.tsx');

test('preserves the source title and scientific scope',()=>{
  assert.equal(data.LOCKED_ASSIGN_TITLE,'ASSIGN: Agent-aSsisted, Structure-Informed and reference-Guided computational screeNing of small molecules');
  const script=read('data.ts')+read('scene.ts')+theater;
  assert.doesNotMatch(script,/validated inhibitor|confirmed binder|confirmed off-target toxicity|实验证实|已验证抑制剂|实测活性|确认结合|确认脱靶毒性/i);
  for(const str of ['Predicted IC50-like: ','WORKFLOW_FIXTURE','Target Hypotheses Only','Pending Experimental Validation'])assert(script.includes(str));
  assert.equal(new Set(data.plateNames).size,24);
  assert(theater.includes('data-testid="showcase-title">{LOCKED_ASSIGN_TITLE}'));
});
test('home only, respects reduced motion, no replay after skip',()=>{
  const auto=search=>data.autoIntro('/',search,false,null);
  assert(auto(''));assert(auto('?lang=zh'));
  for(const search of ['?study=x','?study=','?research=x','?view=tools','?tools=1','?run=x','?version=x'])assert(!auto(search));
  assert(!data.autoIntro('/reports','',false,null));assert(!data.autoIntro('/','',true,null));
  assert(!data.autoIntro('/','',false,'1'));
  assert.equal(data.INTRO_SEEN,'assign.showcase.intro.seen.v4');
  assert(theater.includes("localStorage.setItem(INTRO_SEEN,'1')"));
  assert(theater.includes("e.key==='Escape'"));
});
test('frame sequence and seven act boundaries',()=>{
  assert.deepEqual(data.acts.map(([t])=>t),[0,15,24,34,46,56,67]);
  data.acts.forEach(([t],i)=>{
    assert.equal(data.actAt(t*1000),i);
    if(i)assert.equal(data.actAt(t*1000-1000/60),i-1);
  });
  assert.equal(data.duration('intro15')*.06,900);
  assert.equal(data.duration('full75')*.06,4500);
  for(let frame=0;frame<4500;frame++)assert.equal(Math.round((frame*1000/60)*.06),frame);
});

test('isolated and signed callouts cannot switch or invent facts',()=>{
  const local={parent:'89380218',child:'89380218-R1',ic50:'270.1',jaccard:'0.53571',reference:'9J0B',plip:'16',
    polished:false,rule:true,retention:null,childPlip:null,figures:[1,3,4],endpoints:41,columns:18,appendix:44};
  const real={...local,child:'89380218-SC1',ic50:'293.9',jaccard:'0.5517',reference:'9J0I',plip:'15',
    polished:true,rule:false,retention:'88.89',childPlip:'14',figures:[1,2,3,4],appendix:110};
  const captions=f=>[32,38,43,50,53,57,60,62,64,66].map(t=>{const s=data.shotAt(t,f);return [s.headline,...s.lines].join(' ');}).join(' ');
  for(const key of ['270.1 nM','16   PLIP','0.53571','9J0B','89380218-R1','44 rows','Figures 1 · 3 · 4'])assert(captions(local).includes(key));
  for(const key of ['Predicted IC50-like: 293.9 nM','0.5517','9J0I','15   PLIP','89380218-SC1','88.89%','14 PLIP','DeepSeek','fact_lock = PASSED','110 rows']){
    assert(!captions(local).includes(key)&&!captions().includes(key));assert(captions(real).includes(key));
  }
  assert(!data.shotAt(38,real).lines.includes('Predicted IC50-like'));
  for(let frame=900;frame<4020;frame++)assert.equal(data.shotAt(frame/60).act,data.actAt(frame*1000/60));
});

test('the score preserves all 22 cuts and both endings',()=>{
  const s=JSON.parse(read('score.json'));
  assert.equal(s.bpm,96);
  assert.deepEqual(s.rises,[15,24,34,46,56,67]);
  assert.deepEqual(s.cuts,[0,7.5,11,15,18.25,20.75,24,28.5,31.25,34,37.7,42,46,49.5,52.5,56,59,61,64,65.5,67,70.5]);
  assert(s.locks.every(t=>s.cuts.includes(t)));
  assert(s.introEnd.every(([t])=>t>=11&&t<15));
  assert(s.answer.at(-1)[0]>70);
});

test('clock follows master, supports seeking and abandons the old stream',async()=>{
  const source=read('audio.ts').replace(/^import score .*$/m,'const score='+read('score.json'))
    .replace(/^import \{VIDEO_ROOT\}.*$/m,"const VIDEO_ROOT='/api/v1/showcase';");
  const js=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}}).outputText;
  const {ShowcaseAudio}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
  const players=[];
  const old=globalThis.Audio;
  globalThis.Audio=class {
    readyState=4;
    constructor(){players.push(this);}
    async play(){this.running=true;}
    pause(){this.running=false;}
    removeAttribute(){this.src='';}
    load(){}
  };
  try{
    const a=new ShowcaseAudio();
    a.play(0,15000);assert.equal(players.length,0);
    a.setMuted(false);a.play(930,15000);
    const el=players[0],stale=el.onerror;
    assert.equal(el.src,'/api/v1/showcase/audio/intro');
    el.currentTime=3;assert.equal(a.time(3220),3000);
    a.seek(7000,15000,true);assert.equal(el.currentTime,7);
    a.play(0,75000);stale();
    assert(!el.running);assert.equal(a.source,'master');
    assert.equal(players[1].src,'/api/v1/showcase/audio/full');
    players[1].currentTime=41.33;
    a.setTrack('bgm');
    assert.equal(players[2].src,'/api/v1/showcase/audio/bgm');
    assert(players[2].muted);
    await Promise.resolve();
    assert(!players[2].muted&&!players[1].running);
    assert.equal(a.time(0),41330);
    a.setTrack('narrated');
    a.seek(47000,75000,true);
    await Promise.resolve();
    assert.equal(players[3].src,'/api/v1/showcase/audio/full');
    assert.equal(a.time(0),47000);
    a.setTrack('bgm');
    a.setMuted(true);await Promise.resolve();
    assert(players.every(item=>!item.running));
    a.close();assert.equal(a.source,'silent');
  }finally{globalThis.Audio=old;}
});

test('seen.v3 visitors see the new cut once and fallback reads both revised phrases',()=>{
  const store=new Map([['assign.showcase.intro.seen.v3','1']]);
  const firstVisit=()=>data.autoIntro('/','',false,store.get(data.INTRO_SEEN)??null);
  assert(firstVisit());
  store.set(data.INTRO_SEEN,'1');
  assert(!firstVisit());
  const score=JSON.parse(read('score.json'));
  assert.equal(score.chords.length,29);
  assert.deepEqual(score.introEnd,[[11,74],[11.625,81],[12.5,76],[13.125,74]]);
  for(const [end,tail] of [[15,score.introEnd],[75,score.answer]]){
    let last=-1;
    for(const [t,key] of [...score.melody,...tail]){
      assert(t>last&&t<end&&Number.isInteger(key)&&key>=0&&key<=127);
      last=t;
    }
  }
});

test('six caption windows follow the approved script and default to off',()=>{
  const {cues,voice}=JSON.parse(read('narration.json'));
  assert.equal(voice,'en-GB-RyanNeural');
  assert.deepEqual(cues.map(c=>c.start),[15.30,24.35,34.35,46.30,56.35,67.30]);
  for(const c of cues)assert(c.rate>=-4&&c.rate<=6&&c.en&&c.zh&&c.speechEnd<=c.end&&c.speechEnd>c.start);
  assert(theater.includes("import script from './showcase-narration.json'"));
  assert(theater.includes("track==='narrated'&&subtitle!==0"));
  for(const s of ['showcase-subtitles','showcase-track','showcase-subtitle-overlay','data-audio-track'])assert(theater.includes(s));
});

test('muted native video follows the master and has a canvas fallback',()=>{
  for(const marker of ['!renderOnly&&!!status?.videos[key]&&!failed[key]', 'data-testid="showcase-video"',
    'muted playsInline','Math.abs(drift)>23','sync(pos,true)','onError={()=>setFailed','data-testid="showcase-canvas"',
    '?download=1','el.pause()'])assert(theater.includes(marker),marker);
  const f={figures:[1,2,3,4,5,6,7],parent:'89380218'};
  assert.match(data.shotAt(46,f).lines.join(' '),/85 proteins/);
  assert.doesNotMatch(data.shotAt(46,f).lines.join(' '),/WORKFLOW_FIXTURE/);
});

test('the reviewer cut is English even offline and selects EN captions first',()=>{
  assert.doesNotMatch(JSON.stringify(data.acts),/[\u3400-\u9fff\uf900-\ufaff]/u);
  for(let frame=900;frame<4020;frame++)
    assert.doesNotMatch(JSON.stringify(data.shotAt(frame/60)),/[\u3400-\u9fff\uf900-\ufaff]/u);
  for(const marker of ['15s Concept Opener','75s Full Walkthrough','British Narration','Instrumental Score',
    'Download 1080p60 MP4','subtitle!==1','subtitle!==3',"'EN','EN+ZH'"])assert(theater.includes(marker),marker);
});
