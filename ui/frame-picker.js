"use strict";

const FramePicker = (() => {
  const sampleWidth = 640;
  const sampleHeight = 360;
  const step = 0.5;
  const flashStep = 0.125;
  const titleBox = [347,13,52,15];
  // Yellow title masks cropped from the three stable stages of the reference recording.
  const titleMasks = {
    purchase:"AAAAAAAAAAAAAAAAAAAAAAAAAAARR/Pwf4ABHH8/4xgAP8/78jUAA5w0PyRAADvHw/5sAAGcfz/v+AAxx/P+HAAB/G8cJ/AAMOWSRmEAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    public:"AAAAAAAAAAAAAAAAAAAAAAAAAAAIgiEUfwAAiH8Rx/AAGMdz/P+AAQYyOcNAAAQH87x8AABIf7nH8AAMwCMcfwAB/GMfxvAAAEQDDlkAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    auction:"AAAAAAAAAAAAAAAAAAAAAAAAAAARR/EYPgABHH8f5/AAP4/74v+AA5w0GiPYADvHwf58AAOcfz9n4AAxx/Gi/4AB/G8aY/AAMOWTPmGAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    rush:"AAAAAAAAAAAAAAAAAAAAAAAAAAARhGOY/wADvH+7zNAAPm+P5vmAAf5o/A7YAB/H/qT/gAPk/+pO2AAWxo+k5wABYmnyT3AAM+z6ZM2AAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    final:"AAAAAAAAAAAAAAAAAAAAAAAAAAACAmOY/wABJG87zNAAEkeb5vmAAfzpPA/YAAMMsqT/gAAiSypO2AAyZLOk5wADdlsyT3AAH+USJM2AAAAAAAAAAAAAAAAAAAAAAAAAAAA="
  };
  function unpack(bits,size) {
    const bytes = atob(bits);
    return Uint8Array.from({length:size},(_,i)=>(bytes.charCodeAt(i>>3) >> (7-(i&7))) & 1);
  }
  const titles=Object.entries(titleMasks).map(([phase,bits])=>[phase,unpack(bits,titleBox[2]*titleBox[3])]);
  const abilityMasks=[
    ["线索窃取",unpack("AAAAAAAAAAACY+f38fn9zdRmNCN1GY4L3YZj5lcg+KiV/AEIIRgAAAAAAA==",340)],
    ["贵重检测",unpack("AAAAAAfvxM/h+/vI+P7+fv4fP7gPhQfN5+DB+RroQP5eAgAAAAAAAAAAAA==",340)]
  ];

  const yellow = (r,g,b)=>r>=130 && g>=98 && r-b>=45 && g-b>=29;
  const green = (r,g,b)=>g>=138 && g-r>=48 && g-b>=32;
  const bright = (r,g,b)=>Math.max(r,g,b)>=149;
  const whiteText=(r,g,b)=>Math.min(r,g,b)>155 && Math.max(r,g,b)-Math.min(r,g,b)<41;

  function pixelsIn(data, bounds, predicate) {
    const [x,y,w,h] = bounds.map(Math.round);
    const out = new Uint8Array(w*h);
    for (let i=0;i<out.length;i++) {
      const index = ((y+Math.floor(i/w))*sampleWidth+x+i%w)*4;
      out[i] = predicate(data[index],data[index+1],data[index+2]) ? 1 : 0;
    }
    return out;
  }

  function similarity(a,b) {
    let union=0, same=0;
    for (let i=0;i<a.length;i++) {
      union += a[i] | b[i];
      same += a[i] & b[i];
    }
    return union ? same/union : 1;
  }

  function phaseOf(data) {
    const present = pixelsIn(data,titleBox,yellow);
    if (present.reduce((sum,p)=>sum+p,0)<65) return "";
    const scores = titles.map(([phase,mask])=>[phase,similarity(present,mask)])
      .sort((a,b)=>b[1]-a[1]);
    return scores[0][1]>=0.52 && scores[0][1]-scores[1][1]>=0.075 ? scores[0][0] : "";
  }

  function abilityBanner(data) {
    const text=pixelsIn(data,[15,79,92,15],whiteText);
    const area=text.reduce((a,b)=>a+b,0);
    if (area<78 || area>440) return "";
    const scores=abilityMasks.map(([name,mask])=>{
      let best=0;
      for (let dy=0;dy<6;dy++) for (let dx=0;dx<=58;dx++) {
        let match=0, union=0;
        for (let i=0;i<340;i++) {
          const pixel=text[(dy+Math.floor(i/34))*92+dx+i%34];
          match+=pixel & mask[i];
          union+=pixel | mask[i];
        }
        if (match>=53) best=Math.max(best,match/union);
      }
      return {name,best};
    }).sort((a,b)=>b.best-a.best);
    const threshold=scores[0].name==="贵重检测" ? .68 : .48;
    return scores[0].best>=threshold && scores[0].best-scores[1].best>=.045 ? scores[0].name : "";
  }

  function recordsOpen(data) {
    const selected=pixelsIn(data,[345,13,70,15],(r,g,b)=>r>=111 && g>=131 && g-b>=55);
    const close=pixelsIn(data,[576,11,29,20],(r,g,b)=>r>=119 && r-g>=67 && r-b>=65);
    return selected.reduce((a,b)=>a+b,0)>.50*selected.length
      && close.reduce((a,b)=>a+b,0)>.15*close.length;
  }

  function boardSignature(data, board, scaleX, scaleY) {
    const [x,y,w,h] = board.region, [rows,cols] = board.grid;
    const stamps = [];
    for (let r=0;r<rows;r++) for (let c=0;c<cols;c++) {
      const col=Math.floor((x+(c+.22)*w/cols)*scaleX), row=Math.floor((y+(r+.23)*h/rows)*scaleY);
      const i=(row*sampleWidth+col)*4;
      const [red,green,blue]=data.subarray(i,i+3);
      const light=Math.max(red,green,blue);
      if (light<49) stamps.push(0);
      else if (light-Math.min(red,green,blue)<26) stamps.push(1);
      else stamps.push(red===light ? green>=red*.6 ? 2 : 3 : green===light ? 4 : 5);
    }
    return stamps.join("");
  }

  function boardEdges(data,board,reference) {
    const [x,y,w,h]=board.region;
    const outside=Math.min(w,h)*.025;
    const points=[.14,.33,.67,.86].flatMap(mark=>[
      [x-outside,y+mark*h],[x+w+outside,y+mark*h],[x+mark*w,y-outside],[x+mark*w,y+h+outside]]);
    return points.map(([px,py])=>{
      const col=Math.max(0,Math.min(sampleWidth-1,Math.floor(px*sampleWidth/reference[0])));
      const row=Math.max(0,Math.min(sampleHeight-1,Math.floor(py*sampleHeight/reference[1])));
      const i=(row*sampleWidth+col)*4;
      return (data[i]+data[i+1]+data[i+2])/3;
    });
  }

  function inspectPixels(data, profile) {
    const phase = phaseOf(data);
    const panelOpen=recordsOpen(data);
    const ability=abilityBanner(data);
    if (!phase && !panelOpen && !ability) return null;
    const [w,h] = profile.reference;
    const sx=sampleWidth/w, sy=sampleHeight/h;
    // A reaction sticker crosses the normally dark left edge of the board.
    // Its white speech bubble covers real tiles even after the ability banner closes.
    let boardObscured=false;
    if (profile.board.enabled) {
      const [bx,by,bw,bh]=profile.board.region;
      const gutter=pixelsIn(data,[(bx-bw*.014)*sx,by*sy,2,bh*sy],(r,g,b)=>Math.min(r,g,b)>208);
      boardObscured=gutter.reduce((sum,p)=>sum+p,0)>10;
    }
    const [x,y,width,height] = profile.clues.region;
    const panel = (left,top,dx,dy)=>[(x+left*width/446)*sx,(y+top*height/441)*sy,
      dx*width/446*sx,dy*height/441*sy];
    const cards=[];
    for (let slot=0;slot<(phase==="public"?1:["purchase","auction"].includes(phase)?3:0);slot++) {
      const top=slot*145;
      const check=pixelsIn(data,panel(358,top+53,84,87),green);
      if (check.reduce((sum,p)=>sum+p,0)/check.length<.115) continue;
      const body=pixelsIn(data,panel(136,top+14,300,41),bright);
      if (body.reduce((sum,p)=>sum+p,0)>35) cards.push({slot,body});
    }
    return {phase,cards,ability,panelOpen,boardObscured,board:profile.board.enabled && !panelOpen ?
      boardSignature(data,profile.board,sx,sy) : "",edges:profile.board.enabled && !panelOpen ?
      boardEdges(data,profile.board,profile.reference) : []};
  }

  function sameCards(a,b,threshold) {
    return a.length===b.length && a.every((card,i)=>
      card.slot===b[i].slot && similarity(card.body,b[i].body)>=threshold);
  }

  function sameBoard(a,b) {
    let difference=0;
    for(let i=0;i<a.length;i++) difference+=a[i]===b[i]?0:1;
    return difference<=3;
  }

  function occupied(board) {
    return [...board].filter(value=>value!=="0").length;
  }

  function boardLight(data, board, reference) {
    const [x,y,w,h]=board.region,[rows,cols]=board.grid;
    const sx=sampleWidth/reference[0],sy=sampleHeight/reference[1];
    const offsets=[.22,.40,.60,.78];
    return Array.from({length:rows*cols},(_,index)=>{
      const row=Math.floor(index/cols),col=index%cols;
      const channels=[[],[],[]];
      for (const dr of offsets) for (const dc of offsets) {
        const px=Math.floor((x+(col+dc)*w/cols)*sx);
        const py=Math.floor((y+(row+dr)*h/rows)*sy);
        const i=(py*sampleWidth+px)*4;
        for (let j=0;j<3;j++) channels[j].push(data[i+j]);
      }
      return Math.max(...channels.map(samples=>{
        samples.sort((a,b)=>a-b);
        return Math.round((samples[7]+samples[8])/2);
      }));
    });
  }

  function periodicCells(samples,grid) {
    const [,cols]=grid;
    if (samples.length<17) return [];
    return samples[0].flatMap((_,cell)=>{
      const values=samples.map(row=>row[cell]);
      const sorted=[...values].sort((a,b)=>a-b);
      const low=sorted[Math.floor(values.length*.15)],high=sorted[Math.floor(values.length*.84)];
      const amplitude=high-low;
      if (amplitude<(values.length<19?17:12)) return [];
      const center=(high+low)/2;
      const bands=values.map(value=>value>center+amplitude*.14 ? 1 : value<center-amplitude*.14 ? -1 : 0);
      let side=0, reversals=0;
      for (let i=0;i<bands.length-1;i++) {
        if (bands[i] && bands[i]===bands[i+1] && bands[i]!==side) {
          reversals+=side===0 ? 0 : 1;
          side=bands[i];
        }
      }
      if (reversals<3) return [];
      const agreement=Math.max(...[7,8,9].map(lag=>{
        const pairs=bands.slice(lag).map((band,i)=>[band,bands[i]]).filter(([a,b])=>a && b);
        return pairs.length<7 ? 0 : pairs.filter(([a,b])=>a===b).length/pairs.length;
      }));
      if (agreement<.80) return [];
      const bright=values.findIndex(value=>value>=high);
      const dim=values.findIndex(value=>value<=low);
      return [{row:Math.floor(cell/cols)+1,col:cell%cols+1,amplitude,reversals,
        agreement:Math.round(100*agreement),bright,dim}];
    });
  }

  function groupFlashes(cells,marks) {
    const claimed=new Set();
    const hits=[];
    const area=mark=>(mark.height || 1)*(mark.width || 1);
    for (const mark of [...marks].sort((a,b)=>area(b)-area(a))) {
      const within=cells.filter(cell=>!claimed.has(cell) && cell.row>=mark.row && cell.row<mark.row+(mark.height||1)
        && cell.col>=mark.col && cell.col<mark.col+(mark.width||1));
      if (!within.length || within.length<Math.ceil(area(mark)*.55)) continue;
      within.forEach(cell=>claimed.add(cell));
      const strongest=within.reduce((a,b)=>a.amplitude>=b.amplitude?a:b);
      const {row,col,width,height}=mark;
      hits.push({row,col,width,height,cells:within.length,amplitude:strongest.amplitude,
        reversals:strongest.reversals,agreement:strongest.agreement});
    }
    return {blink:hits,unmatched:cells.filter(cell=>!claimed.has(cell)).map(({row,col})=>({row,col}))};
  }

  function changedMarks(current,previous) {
    if (!previous) return [];
    const known=new Map(previous.map(mark=>[mark.row+","+mark.col,mark]));
    return current.filter(mark=>{
      const before=known.get(mark.row+","+mark.col);
      return !before || ["rarity","category","width","height","item_id"].some(key=>mark[key] && mark[key]!==before[key]);
    }).map(({row,col,width,height})=>({row,col,width,height}));
  }

  function mayPointToItems(scan) {
    return scan.clues.some(clue=>["extreme","all","reveal"].includes(clue.kind)) ||
      (scan.confirmed_cards || []).some(card=>/(?:显[示]|揭[示]|随机.{0,12}[件个])/.test(card.raw || card.text || "")) ||
      /(?:显[示]|揭[示]|随机.{0,12}[件个])/.test(scan.raw || "");
  }

  class CandidateTracker {
    constructor() {
      this.candidates = [];
      this.episode = 0;
      this.seen = [];
      this.match = 1;
      this.openings = [];
      this.abilities = [];
      this.boardViews = [];
    }

    observe(time, signal) {
      const previous=this.previous;
      const prior=this.prior;
      const previousTime=this.previousTime;
      this.prior=previous;
      this.previous=signal;
      this.previousTime=time;
      if (!signal) return;
      if (signal.phase==="final" && previous?.phase==="final") this.ended=true;
      if (signal.phase==="purchase" && previous?.phase==="purchase" && this.ended) {
        this.match++;
        this.hasAcquisition=false;
        this.firstStage=undefined;
        this.phase="";
        this.ended=false;
      }
      const recent=this.abilities.at(-1);
      if (signal.ability && (!recent || recent.name!==signal.ability || recent.match!==this.match || time-recent.time>12)) {
        this.abilities.push({time, phase:"ability", name:signal.ability, match:this.match, episode:this.episode});
      }
      const ability=this.abilities.at(-1);
      if (ability?.match===this.match && time-ability.time<=20 && ability.boardTime==null &&
          signal.phase && previous?.phase===signal.phase && !signal.ability && !previous.ability &&
          !signal.boardObscured && !previous.boardObscured && !signal.panelOpen && !previous.panelOpen &&
          signal.board && sameBoard(signal.board,previous.board)) {
        ability.boardTime=time;
        this.boardViews.push({time,phase:"board",match:this.match,name:ability.name,episode:this.episode});
      }
      if (ability?.name==="线索窃取" && ability.match===this.match && time-ability.time<=12 && signal.panelOpen && previous?.panelOpen) {
        // Wait for the new rows and their animation to settle, including when the panel is already open.
        if (time-ability.time>=1.5 && (!ability.panelTimes || time-ability.panelTimes.at(-1)>=1.5)) {
          ability.panelTimes ??= [];
          if (ability.panelTimes.length<3) ability.panelTimes.push(time);
        }
      }
      if (!signal.phase || previous?.phase!==signal.phase || !["purchase","public","auction"].includes(signal.phase)) return;
      if (signal.phase!==this.phase) {
        this.phase=signal.phase;
        this.episode++;
        this.seen=[];
      }
      if (this.firstStage==null) {
        this.firstStage=time;
        this.openingEpisode=this.episode;
      }
      if (signal.cards.length) this.hasAcquisition=true;
      if (!this.hasAcquisition && this.episode===this.openingEpisode && signal.phase==="purchase"
          && !this.openings[this.match-1] && !(ability?.match===this.match && ability.boardTime!=null) && !signal.ability && !previous.ability
          && !signal.boardObscured && occupied(signal.board)>0 && !previous.cards.length && sameBoard(signal.board,previous.board)
          && time<=this.firstStage+8) {
        this.openings[this.match-1]={time,phase:signal.phase,episode:this.episode,match:this.match,baseline:true};
      }
      if (!signal.cards.length || !sameCards(signal.cards,previous.cards,.84)) return;
      const steady=sameBoard(signal.board,previous.board);
      // Revealed pieces can blink at the sampling cadence. Check the preceding
      // cycle and keep the brighter of the two adjacent frames.
      if (!steady && !(prior?.phase===signal.phase && sameCards(signal.cards,prior.cards,.84)
          && sameBoard(signal.board,prior.board))) return;
      const usePrevious=!steady && occupied(previous.board)>occupied(signal.board);
      const chosen=usePrevious ? previous : signal;
      const obscured=Boolean(chosen.ability || chosen.boardObscured);
      const chosenTime=usePrevious ? previousTime : time;
      const known=this.seen.find(e=>sameCards(e.signal.cards,chosen.cards,.90));
      if (!known) {
        const frame={time:chosenTime,phase:chosen.phase,episode:this.episode,match:this.match,
          slots:chosen.cards.map(card=>card.slot),firstTime:previousTime,flashCards:chosen.cards,flashBoard:chosen.edges,
          obscured};
        this.seen.push({signal:chosen,frame});
        this.candidates.push(frame);
      } else if (!obscured && !known.frame.obscured &&
          !(ability?.match===this.match && ability.time>known.frame.time && ability.time<=chosenTime)
          && occupied(chosen.board)>occupied(known.signal.board)+3) {
        known.signal=chosen;
        known.frame.time=chosenTime;
        known.frame.obscured=false;
      }
    }

    frames() {
      return [...this.openings.filter(Boolean),...this.candidates,...this.abilities,...this.boardViews].sort((a,b)=>a.time-b.time);
    }
  }

  function nextVideoEvent(video,event,signal) {
    return new Promise((resolve,reject)=>{
      signal.throwIfAborted();
      const clean=()=>{
        clearTimeout(deadline);
        video.removeEventListener(event,done);
        video.removeEventListener("error",failed);
        signal.removeEventListener("abort",cancelled);
      };
      const done=()=>{clean();resolve();};
      const failed=()=>{clean();reject(Error("无法解码录屏选帧。"));};
      const cancelled=()=>{clean();reject(signal.reason);};
      const deadline=setTimeout(failed,10000);
      video.addEventListener(event,done,{once:true});
      video.addEventListener("error",failed,{once:true});
      signal.addEventListener("abort",cancelled,{once:true});
    });
  }

  async function seek(video,time,signal) {
    signal.throwIfAborted();
    if (Math.abs(video.currentTime-time)<.002 && video.readyState>=2) return;
    const ready=nextVideoEvent(video,"seeked",signal);
    video.currentTime=time;
    await ready;
  }

  function flashSample(pixels,candidate,profile,time) {
    const inspected=inspectPixels(pixels,profile);
    if (inspected?.panelOpen || inspected?.boardObscured || inspected?.ability || (inspected?.cards.length &&
        (inspected.phase!==candidate.phase || !sameCards(inspected.cards,candidate.flashCards,.82)))) return null;
    // A card can disappear while its cells are still flashing in the same board view.
    if (!inspected?.cards.length) {
      const shell=boardEdges(pixels,profile.board,profile.reference);
      const deviations=shell.map((value,i)=>Math.abs(value-candidate.flashBoard[i]));
      if (deviations.filter(value=>value>25).length>3 || deviations.reduce((a,b)=>a+b,0)>shell.length*15) return null;
    }
    return {time,light:boardLight(pixels,profile.board,profile.reference)};
  }

  function analyzeFlashes(samples,grid,marks) {
    let current=[], best=[];
    for (const sample of samples) {
      if (!sample) {
        current=[];
        continue;
      }
      current.push(sample);
      if (current.length>best.length) best=current;
    }
    const diagnostics={samples:best.length,start:best[0]?.time,end:best.at(-1)?.time};
    const periodic=periodicCells(best.map(entry=>entry.light),grid);
    if (!periodic.length) return diagnostics;
    const grouped=groupFlashes(periodic,marks);
    const strongest=periodic.reduce((a,b)=>a.amplitude>=b.amplitude?a:b);
    const comparison=[{mode:"bright",time:best[strongest.bright].time},{mode:"dim",time:best[strongest.dim].time}];
    return {...diagnostics,...grouped,comparison};
  }

  async function readFlashes(video, canvas, ctx, candidate, profile, marks, signal) {
    const {board,reference}=profile;
    if (!board.enabled) return null;
    canvas.width=sampleWidth;
    canvas.height=sampleHeight;
    const samples=[];
    const start=Math.max(0,candidate.firstTime-.375);
    for (let i=0;i<30 && start+i*flashStep<video.duration;i++) {
      const time=start+i*flashStep;
      await seek(video,time,signal);
      ctx.drawImage(video,0,0,sampleWidth,sampleHeight);
      samples.push(flashSample(ctx.getImageData(0,0,sampleWidth,sampleHeight).data,candidate,profile,time));
      if (!samples.at(-1) && samples.slice(-3).every(sample=>!sample) && samples.some(Boolean)) break;
    }
    const result=analyzeFlashes(samples,board.grid,marks);
    if (!result.comparison) return result;
    const crop=document.createElement("canvas");
    const [x,y,w,h]=board.region;
    crop.width=Math.round(w*sampleWidth/reference[0]);
    crop.height=Math.round(h*sampleHeight/reference[1]);
    const proof=crop.getContext("2d");
    for (const entry of result.comparison) {
      await seek(video,entry.time,signal);
      proof.drawImage(video,x/reference[0]*video.videoWidth,y/reference[1]*video.videoHeight,
        w/reference[0]*video.videoWidth,h/reference[1]*video.videoHeight,0,0,crop.width,crop.height);
      entry.image=crop.toDataURL("image/jpeg",.82);
    }
    return result;
  }

  async function pick(url, profile, signal, readFrame, progress) {
    const video=document.createElement("video");
    video.muted=true;
    video.preload="auto";
    const metadata=nextVideoEvent(video,"loadeddata",signal);
    video.src=url;
    const started=performance.now();
    try {
      await metadata;
      if (!Number.isFinite(video.duration) || Math.abs(video.videoWidth/video.videoHeight-16/9)>.04) {
        throw Error("自动选帧需要当前版本的 16:9 对局录屏。");
      }
      const tracker=new CandidateTracker();
      const canvas=document.createElement("canvas");
      canvas.width=sampleWidth;
      canvas.height=sampleHeight;
      const ctx=canvas.getContext("2d",{willReadFrequently:true});
      let samples=0;
      for (let time=0; time<video.duration; time+=step) {
        await seek(video,time,signal);
        ctx.drawImage(video,0,0,canvas.width,canvas.height);
        tracker.observe(time,inspectPixels(ctx.getImageData(0,0,canvas.width,canvas.height).data,profile));
        samples++;
        if (samples%4===0) progress({time,duration:video.duration,samples});
      }
      const frames=tracker.frames();
      canvas.width=Math.min(1280,video.videoWidth);
      canvas.height=Math.round(canvas.width*video.videoHeight/video.videoWidth);
      const output=[];
      const previousMarks=new Map();
      let recognized=0;
      for (const [index,candidate] of frames.entries()) {
        canvas.width=Math.min(1280,video.videoWidth);
        canvas.height=Math.round(canvas.width*video.videoHeight/video.videoWidth);
        let scan,image,evidenceTime=candidate.time;
        const times=candidate.phase==="ability" ? candidate.panelTimes || [] : [candidate.time];
        for (const time of times) {
          await seek(video,time,signal);
          ctx.drawImage(video,0,0,canvas.width,canvas.height);
          progress({index,total:frames.length,samples});
          scan=await readFrame(canvas.toDataURL("image/png"),signal,candidate);
          recognized++;
          image=canvas.toDataURL("image/jpeg",.87);
          evidenceTime=time;
          if (candidate.phase!=="ability" || scan.ability?.rows?.length) break;
        }
        if (candidate.phase==="ability") {
          if (!scan?.ability?.rows?.length) {
            await seek(video,candidate.time,signal);
            ctx.drawImage(video,0,0,canvas.width,canvas.height);
            image=canvas.toDataURL("image/jpeg",.87);
            evidenceTime=candidate.time;
            scan={phase:"ability",ability:{name:candidate.name,rows:[]},clues:[],marks:[],raw:"",
              warnings:[candidate.name==="贵重检测" ? "已识别发动横幅，请对照后续可见棋盘。" : "已识别发动横幅，能力结果待校对。"]};
          }
          if (candidate.boardTime!=null) scan.ability.boardTime=candidate.boardTime;
        } else if (scan.phase!==candidate.phase || (candidate.phase!=="board" && !candidate.baseline && !scan.confirmed_cards?.length)) continue;
        if (candidate.obscured) {
          scan.marks=[];
          scan.warnings.push("棋盘有遮挡，请对照后续棋盘帧。");
        }
        let targetEvidence;
        if (candidate.phase!=="ability") {
          if (!candidate.baseline && mayPointToItems(scan)) {
            progress({index,total:frames.length,samples,flash:true});
            const flashes=await readFlashes(video,canvas,ctx,candidate,profile,scan.marks,signal);
            targetEvidence={...flashes,changed:changedMarks(scan.marks,previousMarks.get(candidate.match))};
          }
          if (!candidate.obscured) previousMarks.set(candidate.match,scan.marks);
        }
        output.push({candidate,scan,image,evidenceTime,targetEvidence});
      }
      return {frames:output,matches:tracker.match,samples,ocr:recognized,elapsed_ms:Math.round(performance.now()-started)};
    } finally {
      video.removeAttribute("src");
      video.load();
    }
  }

  // Old live archives predate analysisChanged and contain repeated OCR reads.
  // Compare their accepted facts in order, never their screenshot, time or estimate.
  function analysisIndices(frames, live) {
    if (!live) return frames.map((_,i)=>i);
    const visible=[];
    if (frames.every(f=>typeof f.analysisChanged==="boolean" || f.phase==="settlement")) {
      frames.forEach((f,i)=>{if (f.analysisChanged || f.phase==="settlement") visible.push(i);});
      return visible;
    }
    const seen=new Set();
    const normalized=value=>Array.isArray(value) ? value.map(x=>JSON.stringify(x)).sort() : value;
    for (const [i,frame] of frames.entries()) {
      const count=seen.size;
      for (const mark of frame.marks || []) {
        if (!mark.row || !mark.col) continue;
        const pos=[mark.row,mark.col];
        seen.add(JSON.stringify(pos));
        for (const key of ["rarity","category","item_id","width","height","cells"]) {
          if (mark.outline==="dashed" && ["width","height","cells"].includes(key)) continue;
          if (mark[key]!=null && mark[key]!=="" && (!Array.isArray(mark[key]) || mark[key].length))
            seen.add(JSON.stringify([pos,key,normalized(mark[key])]));
        }
        for (const name of mark.excluded_categories || []) seen.add(JSON.stringify([pos,"exclude",name]));
      }
      for (const clue of frame.clues || []) {
        if (clue.enabled===false || clue.kind==="note" || clue.parse_status==="unparsed") continue;
        const groups=Object.entries(clue.where || {}).filter(([,v])=>v?.length)
          .sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,normalized(v)]);
        if (clue.excluded_anchors && groups.length===1 && groups[0][0]==="categories") {
          for (const pos of clue.excluded_anchors) for (const name of clue.where.categories)
            seen.add(JSON.stringify([pos,"exclude",name]));
        }
        if (clue.excluded_anchors && groups.length===1 && groups[0][0]==="rarities") {
          for (const pos of clue.excluded_anchors) for (const grade of clue.where.rarities)
            seen.add(JSON.stringify([pos,"exclude_grade",grade]));
        }
        const targets=normalized(clue.targets || []);
        if (clue.kind==="reveal" && !targets.length && !Array.isArray(clue.possible_anchors)) continue;
        if (clue.kind==="extreme" && !targets.length && !clue.sample_metric && clue.maximum==null && !groups.length) continue;
        if (clue.kind==="all" && !targets.length && clue.value==null) continue;
        const turn=clue.same_category && clue.source?.character==="叶瞬光" ? clue.source.skillRound : null;
        seen.add(JSON.stringify(["clue",clue.kind,groups,clue.metric,clue.sample_metric,
          clue.value==null ? null : Number(clue.value),clue.maximum ?? null,targets,normalized(clue.possible_anchors),!!clue.same_category,turn]));
      }
      const skill=frame.yeSkill;
      if (skill?.active) for (const row of skill.rounds || []) {
        if (row.status==="confirmed" && row.category && row.skillRound<=skill.currentRound &&
            (row.time==null || row.time<=frame.time+.005001))
          seen.add(JSON.stringify(["skill",row.skillRound,row.category]));
      }
      if (frame.phase==="settlement" || (frame.analysisChanged ?? (seen.size>count))) visible.push(i);
    }
    return visible;
  }

  function latestCardReading(frames,seen) {
    let latest;
    for (const frame of frames) {
      if (!["purchase","public","auction"].includes(frame.phase)) continue;
      const cards=[];
      for (const clue of frame.clues || []) {
        if (clue.source?.phase && clue.source.phase!==frame.phase) continue;
        const text=String(clue.text || clue.raw || "").trim();
        if (!text) continue;
        const card=clue.source?.card;
        const key=JSON.stringify([frame.phase,card,text.normalize("NFKC").replace(/\s+/g,"").replace(/[。.]+$/u,"")]);
        const accepted=clue.enabled!==false && clue.kind!=="note" && clue.parse_status!=="unparsed";
        // A clearer read can promote a card. A later, weaker read cannot undo it.
        const bound=accepted && Boolean(clue.targets?.length);
        const verified=clue.source?.textEvidence?.readings?.length>=2 && /^正文已确认[，,]位置待/.test(clue.live_status || "");
        const stage=bound ? 3 : accepted ? 2 : verified ? 1 : 0;
        if (seen.has(key) && seen.get(key)>=stage) continue;
        seen.set(key,stage);
        cards.push(clue.live_status ? {card,text,accepted,detail:clue.live_status} : {card,text,accepted});
      }
      if (cards.length) latest={time:frame.time,phase:frame.phase,cards};
    }
    return latest;
  }

  function extremeTargetNotes(frames, marks, catalog) {
    // Only corroborated card bodies can describe an unlocated target. A single
    // OCR suggestion and a card explicitly disabled after a conflict stay out.
    const seen=new Map(), bound=new Set(), evidence=[];
    const fields={ids:"id",categories:"category",rarities:"rarity",areas:"area",values:"value",widths:"width",heights:"height"};
    const grades=["C","B","A","S","Z"], colors=["绿","蓝","紫","金","红"];
    const supported=s=>Object.entries(s).every(([key,vs])=>Object.hasOwn(fields,key) && Array.isArray(vs) && vs.length);
    let turn=0;
    for (const frame of frames) {
      turn=Math.max(turn,frame.yeSkill?.currentRound || frame.purchaseEvidence?.boardChange?.round || frame.stageEvidence?.boardChange?.round || 0);
      for (const c of frame.clues || []) {
        if (c.kind==="note" || c.parse_status==="unparsed") continue;
        const readings=c.source?.textEvidence?.readings;
        const verified=c.reviewed===true || readings?.length>=2 && readings.every(s=>typeof s==="string" && s.trim());
        if (!verified || c.enabled===false && !/^正文已确认[，,]位置待/.test(c.live_status || "")) continue;
        if (c.enabled!==false) evidence.push(c);
        if (c.kind!=="extreme" || !(c.revealed?.length || c.sample_metric) || !["rarity","value","area"].includes(c.metric) ||
            !supported(c.where || {})) continue;
        const group=Object.entries(c.where || {}).sort().map(([k,v])=>[k,[...v].sort()]);
        const key=JSON.stringify([c.source?.round || turn,c.source?.phase || frame.phase,c.source?.card,
          c.metric,group,c.sample_metric,c.value,c.maximum,c.selection,[...(c.revealed || [])].sort(),c.reveal_count]);
        if (c.targets?.length) {bound.add(key);seen.delete(key);}
        else if (!bound.has(key)) seen.set(key,{clue:c,frame});
      }
    }
    if (!seen.size) return [];
    const catalogById=new Map(catalog.map(i=>[i.id,i]));
    const cutoff=frames.at(-1)?.time;
    const facts=marks.map(m=>{
      const i=catalogById.get(m.item_id);
      const shape=i?.cells || (m.outline!=="dashed" && m.cells);
      const attr={id:m.item_id,rarity:i?.rarity || m.rarity,
        category:i?.category || (m.category_verified_at>cutoff ? undefined : m.category),
        value:i?.value,area:shape?.length || (i?.width && i.height ? i.width*i.height : undefined),
        width:i?.width || (m.outline!=="dashed" ? m.width : undefined),
        height:i?.height || (m.outline!=="dashed" ? m.height : undefined)};
      return {attr,pos:"R"+m.row+"C"+m.col};
    });
    const subset=(a,b)=>Object.entries(b).every(([k,vs])=>fields[k] && Array.isArray(vs) &&
      Array.isArray(a[k]) && a[k].length && a[k].every(v=>vs.includes(v)));
    const notes=[];
    for (const row of seen.values()) {
      const c=row.clue, metric=c.metric, scope=c.where || {};
      const level=v=>metric==="rarity" ? (grades.includes(v) ? grades.indexOf(v) : undefined) :
        (Number.isSafeInteger(v) && v>=0 ? v : undefined);
      const label=n=>metric==="rarity" ? grades[n]+"（"+colors[n]+"）" : n.toLocaleString("zh-CN")+(metric==="area" ? " 格" : "");
      let low, high=metric==="rarity" ? grades.length-1 : undefined, reason="",capReason="";
      for (const {attr,pos} of facts) {
        if (!Object.entries(scope).every(([k,vs])=>vs.includes(attr[fields[k]]))) continue;
        const n=level(attr[metric]);
        if (n!=null && (low==null || n>low)) { low=n; reason=pos+" 已确认"; }
      }
      for (const other of evidence) {
        const group=other.where || {};
        if (!supported(group)) continue;
        const hasMember=(["count","cells","value","all"].includes(other.kind) && Number(other.value)>0) ||
          other.kind==="average" || other.kind==="extreme" || Boolean(other.targets?.length);
        const attribute={rarity:"rarities",area:"areas",value:"values"}[metric];
        if (hasMember && group[attribute]?.length && subset(group,scope)) {
          const levels=group[attribute].map(level);
          if (levels.every(n=>n!=null) && (low==null || Math.min(...levels)>low)) {
            low=Math.min(...levels);reason="已确认此范围内有藏品";
          }
        }
        if (other.kind!=="extreme" || other.metric!==metric || other.maximum==null) continue;
        const n=level(other.maximum);
        if (n==null) continue;
        if (subset(group,scope) && (low==null || n>low)) {low=n;reason="已采用的极值线索";}
        if (subset(scope,group) && (high==null || n<=high)) {high=n;capReason="已采用的极值线索";}
      }
      if (low==null && !capReason || low!=null && high!=null && low>high) continue;
      const noun={rarity:"品质",area:"占格",value:"价值"}[metric];
      const terms=low!=null && low===high ? "确定为"+label(low) :
        low!=null && capReason ? "在 "+label(low)+" 至 "+label(high)+" 之间" :
        low!=null ? "至少为"+label(low) : "至多为"+label(high);
      notes.push({...row,note:"目标"+noun+terms+"，位置待确认",basis:[...new Set([reason,capReason].filter(Boolean))].join("、")});
    }
    return notes;
  }

  function preferredGameWindow(windows,selectedId) {
    const selected=windows.find(row=>String(row.id)===selectedId);
    if (selected) return selected;
    const titles=/^(绝区零|絕區零|ゼンレスゾーンゼロ|Zenless Zone Zero)$/iu;
    return windows.find(row=>titles.test(row.title.trim()));
  }

  return {CandidateTracker,inspectPixels,pick,step,sampleWidth,sampleHeight,analysisIndices,latestCardReading,preferredGameWindow,extremeTargetNotes,
    periodicCells,groupFlashes,changedMarks,mayPointToItems,flashSample,analyzeFlashes};
})();

if (typeof module !== "undefined") module.exports = FramePicker;
