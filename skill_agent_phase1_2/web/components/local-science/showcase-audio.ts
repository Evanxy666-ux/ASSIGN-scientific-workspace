import score from './showcase-score.json';

// All start times are relative to the movie, not to page load or the first gesture.
export class ShowcaseAudio {
  private context?:AudioContext;
  private master?:GainNode;
  private nodes:OscillatorNode[]=[];
  private muted=true;

  setMuted(value:boolean){
    this.muted=value;
    if(value){this.pause();return;}
    this.context??=new AudioContext({sampleRate:48000});
    void this.context.resume().catch(()=>{this.muted=true;});
  }
  pause(){
    const at=this.context?.currentTime??0;
    this.master?.gain.setTargetAtTime(0,at,.006);
    for(const n of this.nodes)n.stop(at+.035);
    this.nodes=[];
  }
  seek(ms:number,limit:number,playing:boolean){
    this.pause();
    if(playing)this.play(ms,limit);
  }
  play(ms:number,limit:number){
    const ac=this.context;
    if(!ac||this.muted)return;
    this.pause();
    const zero=ac.currentTime+.02,offset=ms/1000,end=zero+limit/1000-offset;
    const master=ac.createGain();
    this.master=master;
    master.connect(ac.destination);
    master.gain.setValueAtTime(0,zero);
    master.gain.linearRampToValueAtTime(.36,Math.min(zero+.035,end));
    master.gain.setValueAtTime(.36,Math.max(zero+.035,end-(limit===75000?1.6:.6)));
    master.gain.linearRampToValueAtTime(0,Math.max(zero+.036,end));
    const tone=(start:number,duration:number,note:number,level:number,pan:number,rise:number)=>{
      if(start>=limit/1000||start+duration<=offset)return;
      const begin=zero+Math.max(0,start-offset),elapsed=Math.max(0,offset-start);
      const node=ac.createOscillator(),gain=ac.createGain(),stereo=ac.createStereoPanner();
      stereo.pan.value=pan;
      node.frequency.value=440*Math.pow(2,(note-69)/12);
      const curve=Float32Array.from({length:128},(_,k)=>{
        const t=elapsed+(duration-elapsed)*k/127;
        const r=Math.max(0,(duration-t)/(duration-rise));
        return level*(t<rise? .5-.5*Math.cos(Math.PI*t/rise):rise<.1?r**4:.5-.5*Math.cos(Math.PI*r));
      });
      gain.gain.setValueCurveAtTime(curve,begin,duration-elapsed);
      node.connect(gain).connect(stereo).connect(master);
      node.start(begin);node.stop(Math.min(end+.04,begin+duration-elapsed));
      this.nodes.push(node);
    };
    [0,1,2,0,1,2,3,0,2,3,0,1,2,3,0].forEach((v,i)=>{
      const chord=score.chords[v],start=i*5;
      chord.forEach((n,j)=>{
        const pan=[-.08,.25,-.56,.68,-.34][j],vol=[.26,.13,.115,.085,.067][j];
        tone(start,6.45,n,vol,pan,.78);tone(start,6.55,n+.067,vol*.56,-pan,1.26);
        if(i>=11)tone(start,6.5,n+12,.036,-pan,1.55);
      });
      if(i>=3&&i<14)for(let k=0;k<16;k++){
        if(k%2&&![7,8,9,10,12].includes(i))continue;
        const t=start+k*.3125,n=chord[score.arpeggio[k%8]]+12,side=(-1)**Math.floor(k/2);
        tone(t,.8,n,k%4?.116:.18,side*.45,.009);tone(t+.234375,.6,n+12,.032,-side*.65,.012);
        if(!(k%4))tone(t,.57,chord[0]-12,.24,0,.02);
      }
    });
    score.cuts.forEach((t,i)=>{
      tone(t,1.48,i%2?33:38,.34,0,.027);
      if(i)([7.5,11,67,70.5].includes(t)?[74,81,88,93]:[69,81]).forEach((n,j)=>tone(t+j*.064,j<2?2.6:1.75,n,.145/(1+.3*j),(-1)**j*.36,.012));
    });
  }
  close(){this.pause();void this.context?.close();}
}
