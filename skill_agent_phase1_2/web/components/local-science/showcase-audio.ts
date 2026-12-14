import score from './showcase-score.json';
import {VIDEO_ROOT} from './showcase-data';

export type AudioTrack='narrated'|'bgm';
type Kind='intro'|'full'|'bgm';
type Availability=Partial<Record<Kind,boolean>>;
const frequency=(key:number)=>440*2**((key-69)/12);

/** Sample clock comes from the selected master. Muted viewing needs no audio connection. */
export class ShowcaseAudio {
  private selection:AudioTrack='narrated';
  private pending?:HTMLAudioElement;
  private stream?:HTMLAudioElement;
  private context?:AudioContext;
  private since=0;
  private available:Availability={};
  private muted=true;
  private offset=0;
  private limit=15000;
  private playing=false;
  private generation=0;

  configure(available?:Availability){
    this.available=available??{};
    if(this.context&&this.available[this.kind])this.play(this.time(this.offset),this.limit);
  }
  private get kind():Kind{return this.limit===15000?'intro':this.selection==='bgm'?'bgm':'full';}
  get source(){return this.stream?'master':this.context?'fallback':'silent';}

  private discardPending(){
    const el=this.pending;
    this.pending=undefined;
    if(el){el.pause();el.removeAttribute('src');el.load();}
  }

  setTrack(track:AudioTrack){
    if(track===this.selection)return;
    this.selection=track;
    this.discardPending();
    if(this.limit!==75000||!this.playing||this.muted)return;
    const active=this.stream,url=VIDEO_ROOT+'/audio/'+this.kind;
    if(active?.src.endsWith(url))return;
    if(!active||this.available[this.kind]===false){
      this.play(this.time(this.offset),this.limit);
      return;
    }
    // Keep the audible clock running until the replacement is primed at the same position.
    const el=this.pending=new Audio();
    el.muted=true;el.preload='auto';el.src=url;
    const fail=()=>{
      if(this.pending===el)this.play(this.time(this.offset),this.limit);
    };
    try{
      el.currentTime=this.time(this.offset)/1000;
      void el.play().then(()=>{
        if(this.pending!==el||this.stream!==active)return;
        const pos=this.time(this.offset);
        if(Math.abs(el.currentTime*1000-pos)>8)el.currentTime=pos/1000;
        this.offset=pos;
        this.pending=undefined;
        this.disposeStream();
        this.stream=el;
        el.onerror=()=>{if(this.stream===el)this.recover(el);};
        el.onstalled=()=>{if(el.readyState<2)this.recover(el);};
        el.muted=false;
      }).catch(fail);
    }catch{fail();}
  }

  private recover(el:HTMLAudioElement){
    if(this.stream!==el)return;
    this.offset=this.time(this.offset);
    this.discardPending();
    this.disposeStream();
    this.fallback();
  }

  time(other:number){
    const el=this.stream;
    if(el){
      if(el.ended)return this.limit;
      if(el.readyState<1||el.seeking)return this.offset;
      return el.currentTime*1000;
    }
    if(this.context)return this.offset+1000*(this.context.currentTime-this.since);
    return other;
  }

  setMuted(value:boolean){
    this.muted=value;
    if(value)this.pause();
  }

  play(ms:number,limit:number){
    this.pause();
    this.limit=limit;
    this.offset=ms;
    if(this.muted||ms>=limit)return;
    this.playing=true;
    if(this.available[this.kind]===false){this.fallback();return;}
    const id=this.generation;
    const el=new Audio();
    this.stream=el;
    const fail=()=>{
      if(id!==this.generation||this.stream!==el)return;
      this.recover(el);
    };
    el.onerror=fail;
    el.onstalled=()=>{if(el.readyState<2)fail();};
    el.preload='auto';
    el.src=VIDEO_ROOT+'/audio/'+this.kind;
    try{
      el.currentTime=ms/1000;
      void el.play().catch(fail);
    }catch{fail();}
  }

  seek(ms:number,limit:number,playing:boolean){
    if(!playing){this.pause();this.offset=ms;return;}
    if(this.stream&&limit===this.limit&&!this.stream.ended){
      this.offset=ms;
      this.stream.currentTime=ms/1000;
    }else this.play(ms,limit);
  }
  private disposeStream(){
    const el=this.stream;
    this.stream=undefined;
    if(el){
      el.onstalled=el.onerror=null;
      el.pause();
      el.removeAttribute('src');
      el.load();
    }
  }
  pause(){
    this.generation++;
    this.discardPending();
    this.playing=false;
    this.disposeStream();
    const context=this.context;
    this.context=undefined;
    if(context)void context.close().catch(()=>{});
  }
  close(){this.pause();}

  /** A compact polyphonic arrangement, only for a missing local file. */
  private fallback(){
    if(!this.playing||this.muted)return;
    try{
      const ctx=this.context=new AudioContext();
      this.since=ctx.currentTime;
      const base=this.since-this.offset/1000,end=base+this.limit/1000;
      const bus=ctx.createGain(),filter=ctx.createBiquadFilter();
      filter.type='lowpass';
      filter.frequency.setValueAtTime(900,this.since);
      filter.frequency.linearRampToValueAtTime(3200,Math.min(end,this.since+5));
      filter.Q.value=.9;
      filter.connect(bus);
      bus.gain.setValueAtTime(.72,this.since);
      bus.gain.linearRampToValueAtTime(.72,Math.max(this.since,end-1));
      bus.gain.linearRampToValueAtTime(0,end);
      bus.connect(ctx.destination);
      for(const pan of [-1,1]){
        const delay=ctx.createDelay(),send=ctx.createGain(),p=ctx.createStereoPanner();
        delay.delayTime.value=(pan===1 ? .75:.5)*60/score.bpm;
        send.gain.value=.19;
        p.pan.value=pan;
        filter.connect(delay).connect(send).connect(p).connect(bus);
      }
      const glass=ctx.createPeriodicWave(new Float32Array(8),new Float32Array([0,1,.22,.45,.16,0,.08,.05]));
      const note=(t:number,n:number,duration:number,amp:number,pan:number,pad=false)=>{
        const from=base+t,to=Math.min(end,from+duration),start=Math.max(from,this.since);
        if(to<=start+.01)return;
        const osc=ctx.createOscillator(),env=ctx.createGain(),p=ctx.createStereoPanner();
        if(pad){osc.type='sawtooth';osc.detune.value=pan*11;}else osc.setPeriodicWave(glass);
        osc.frequency.value=frequency(n);
        p.pan.value=pan;
        osc.connect(env).connect(p).connect(filter);
        env.gain.setValueAtTime(.00001,start);
        env.gain.linearRampToValueAtTime(amp*(to-start)/duration,Math.min(to,start+(pad ? .27:.014)));
        if(pad&&to-start>.72)env.gain.linearRampToValueAtTime(amp,to-.45);
        env.gain.exponentialRampToValueAtTime(.00001,to);
        osc.start(start);
        osc.stop(to);
      };
      const short=this.kind==='intro';
      const chords=short?score.chords.slice(0,5):score.chords.slice(0,-1);
      [...chords,score.cadence].forEach((chord,i)=>{
        const t=i===chords.length?(short?11:70.5):i*240/score.bpm;
        const length=i===chords.length?this.limit/1000-t:i===chords.length-1?(short?1.3:3.3):2.85;
        chord.forEach((n,k)=>note(t,n,length,k ? .024:.049,k%2?-.54:.54,true));
      });
      for(const [t,n] of [...score.melody,...(short?score.introEnd:score.answer)]){
        note(t,n,1.96,.17,-.09);
        if(t>=34&&t<56)note(t+.01,n-12,1.33,.08,.39);
      }
      void ctx.resume().catch(()=>{if(ctx===this.context)this.pause();});
    }catch{this.pause();}
  }
}
