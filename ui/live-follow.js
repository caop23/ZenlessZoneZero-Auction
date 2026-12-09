"use strict";

// The live page has its own replay and selection. Its parent keeps the editable workspace.
if (liveOnly) {
  document.title="实时棋盘 · 拍卖回放实验台";
  $("live-feed-head").hidden=false;
  $("live-to-workspace").addEventListener("click",event=>{
    if (window.parent===window) return;
    event.preventDefault();
    window.parent.postMessage("auction-workspace",location.origin);
  });
  let run=null, round=null, seq=0, latest=true, timer, request, stopped=false;
  let status="idle", detail="", connectionError=null;
  let capture=null, lastCard=null, cardTargetNotes=[];
  const seenCards=new Map();
  let skill=null, editing=false, sending=null, feedback="";
  const labels={idle:"等待开始采集",waiting:"等待本局新线索",live:"正在跟随",review:"等待确认结算",
    settled:"本局已入库",stopped:"采集已结束"};

  function closeSkillEditor() {
    editing=false;
    $("ye-round").replaceChildren();
    $("ye-category").replaceChildren();
    $("ye-advance").checked=false;
  }

  function canReport() {
    return run && round && latest && ["waiting","live"].includes(status);
  }

  function renderSkill() {
    liveRosterContext=canReport() && replay.frames[selected] ? {run,round} : null;
    renderRosterAvailability();
    const visible=latest ? skill : yeSkillAtFrame();
    const allow=Boolean(canReport() && skill);
    displayYeSkill(visible,allow && !skill.active,latest && ["review","settled"].includes(status));
    $("ye-confirm-role").disabled=Boolean(sending);
    const missing=(skill?.rounds || []).filter(row=>!row.category && !(skill.endedAfterRound>0 && row.skillRound>skill.endedAfterRound));
    const canEdit=allow && skill.active && missing.length>0;
    if (!canEdit) closeSkillEditor();
    $("ye-edit").hidden=!canEdit;
    $("ye-edit").disabled=Boolean(sending);
    $("ye-edit").textContent=editing ? "收起补录" : "补录品类";
    $("ye-edit").setAttribute("aria-expanded",String(editing));
    $("ye-form").hidden=!editing;
    if (editing) {
      const roundSelect=$("ye-round"), categorySelect=$("ye-category");
      const numbers=missing.map(row=>String(row.skillRound));
      const former=roundSelect.value;
      if (Array.from(roundSelect.options,o=>o.value).join()!==numbers.join()) {
        roundSelect.replaceChildren(...numbers.map(n=>new Option("第 "+n+" 回合",n)));
        roundSelect.value=numbers.includes(former) ? former : numbers[0];
        if (former && roundSelect.value!==former) {
          categorySelect.value="";
          $("ye-advance").checked=false;
        }
      }
      const used=new Set((skill.rounds || []).map(row=>row.category).filter(Boolean));
      const available=["",...categories.filter(name=>!used.has(name))];
      if (Array.from(categorySelect.options,o=>o.value).join()!==available.join()) {
        const previously=categorySelect.value;
        categorySelect.replaceChildren(...available.map(name=>new Option(name || "选择品类",name)));
        categorySelect.value=available.includes(previously) ? previously : "";
      }
      const advance=Number(roundSelect.value)>skill.currentRound;
      $("ye-advance-wrap").hidden=!advance;
      $("ye-advance-wrap").querySelector("span").textContent="我确认游戏已到第 "+roundSelect.value+" 回合";
      if (!advance) $("ye-advance").checked=false;
      $("ye-submit").disabled=Boolean(sending) || !categorySelect.value || (advance && !$("ye-advance").checked);
      roundSelect.disabled=categorySelect.disabled=$("ye-advance").disabled=Boolean(sending);
    }
    $("ye-message").textContent=feedback;
    $("ye-message").hidden=!feedback || !latest;
  }

  async function reportAbility(fields) {
    if (!canReport() || sending) return;
    const id={run,round};
    const revision=seq;
    sending=id;
    feedback="正在保存…";
    renderSkill();
    try {
      const response=await api("live-ability",{...id,...fields});
      if (run!==id.run || round!==id.round || sending!==id) return;
      if (response.yeSkill && seq===revision) skill=response.yeSkill;
      closeSkillEditor();
      feedback=fields.category ? "已补录第 "+fields.skillRound+" 回合的"+fields.category+"。" : "本局已选择叶瞬光。";
    } catch(error) {
      if (run===id.run && round===id.round && sending===id) feedback=error.message;
    } finally {
      if (sending===id) {
        sending=null;
        renderSkill();
        poll();
      }
    }
  }

  $("ye-confirm-role").addEventListener("click",()=>reportAbility({character:"ye_shunguang"}));
  $("ye-edit").addEventListener("click",()=>{
    if (editing) closeSkillEditor();
    else editing=true;
    feedback="";
    renderSkill();
  });
  $("ye-form").addEventListener("change",event=>{
    if (event.target===$("ye-round")) {
      $("ye-advance").checked=false;
      $("ye-category").value="";
    }
    renderSkill();
  });
  $("ye-form").addEventListener("submit",event=>{
    event.preventDefault();
    if (!editing || $("ye-submit").disabled) return;
    reportAbility({skillRound:Number($("ye-round").value),category:$("ye-category").value,
      advance:!$("ye-advance-wrap").hidden && $("ye-advance").checked});
  });

  function showCapture() {
    const line=$("live-capture-status");
    line.hidden=!capture || status==="stopped" || status==="idle" || connectionError===true;
    if (line.hidden) return;
    const phases={...phaseNames,ability:"角色能力",opening:"开局",rush:"提前竞拍",final:"最终竞拍",settlement:"结算"};
    const state=capture.available ? "后台检测中" : "等待读取游戏画面";
    const phase=capture.available && phases[capture.phase];
    const summary=[state,`已读取 ${capture.samples} 帧`,phase].filter(Boolean).join(" · ");
    if (line.textContent!==summary) line.textContent=summary;
  }

  function showCardReading() {
    const line=$("live-card-reading");
    line.hidden=!lastCard;
    if (!lastCard) return;
    const cards=lastCard.cards.map(({card,text,accepted,detail})=>{
      const hint=latest && cardTargetNotes.find(row=>row.frame.time===lastCard.time && row.clue.source?.card===card &&
        (row.clue.text || row.clue.raw)===text);
      return `${card ? `第 ${card} 张 · ` : ""}${text}（${hint?.note || detail || (accepted ? "已采用" : "待核对")}）`;
    });
    const summary=`最近读到 · ${timeText(lastCard.time)} · ${sourceLabels[lastCard.phase]} · ${cards.join("；")}`;
    if (line.textContent!==summary) line.textContent=summary;
  }

  function showStatus(error,updateSkill=true) {
    connectionError=Boolean(error);
    showCapture();
    const at=selected+1, frames=replay.frames.length;
    $("live-return-latest").hidden=latest || !frames;
    const notes=[labels[status] || "实时采集"];
    if (frames) notes.push(latest ? "已同步 "+frames+" 帧" : "回看第 "+at+" 帧，最新第 "+frames+" 帧");
    if (detail) notes.push(detail);
    if (status==="idle") notes.push("在工作台的「对局回放 → 实时估价」中开始本局。");
    if (error) notes.push("连接中断，正在重试");
    const message=notes.join(" · ");
    if ($("live-feed-status").textContent!==message) $("live-feed-status").textContent=message;
    if (updateSkill) renderSkill();
  }

  function applyFeed(data) {
    const previousStatus=status;
    status=data.status;
    if ("capture" in data || run!==data.run) capture=data.capture ?? null;
    if (!data.run) {
      detail="";
      if (!run && connectionError===false && status===previousStatus) return;
      if (run) {
        run=round=null;
        setEvidenceRound(null);
        skill=sending=null;
        feedback="";
        seenCards.clear();
        lastCard=null;
        showCardReading();
        closeSkillEditor();
        seq=0;
        latest=true;
        takeReplay(defaults(),false,false);
      }
      showStatus();
      return;
    }
    if (!data.changed) {
      if (connectionError || previousStatus!==status) showStatus(false,previousStatus!==status);
      else showCapture();
      return;
    }
    const newRun=run!==data.run;
    if ((newRun && !data.config) || (!data.reset && data.from!==replay.frames.length)) {
      // A fresh snapshot repairs a dropped delta or reconnect to a restarted process.
      seq=0;
      return;
    }
    const newRound=Boolean(round && round!==data.round);
    const oldIndex=selected;
    const oldFrameId=replay.frames[oldIndex]?.id;
    const oldSettlement=replay.settlement;
    if (data.config) {
      profile=data.config.profile;
      templates=data.config.templates || {};
      const base=data.config.replay;
      replay={...defaults(),...base,settings:{...defaults().settings,...base.settings},frames:[]};
    }
    if (newRun || newRound) {
      // The first clue in a new match must not inherit the previous match's selection.
      selectedCell=undefined;
      jointMode=false;
      jointCells=[];
      latest=true;
      skill=sending=null;
      feedback="";
      closeSkillEditor();
    }
    if (data.reset || newRun) {
      replay.frames=[];
      results=new Map();
      seenCards.clear();
      lastCard=null;
    }
    const additions=data.frames || [];
    lastCard=FramePicker.latestCardReading(additions,seenCards) || lastCard;
    for (const frame of additions) replay.frames.push({...frame,marks:frame.marks || [],clues:frame.clues || []});
    if (data.reset || newRun || additions.some(f=>f.clues?.length || f.marks?.length)) {
      const extreme=lastCard && replay.frames.some(f=>f.time===lastCard.time && f.clues?.some(c=>c.kind==="extreme"));
      cardTargetNotes=extreme ? FramePicker.extremeTargetNotes(replay.frames,combineReviewMarks(replay.frames),replay.catalog) : [];
    }
    showCardReading();
    for (const [index,value] of Object.entries(data.results || {})) results.set(Number(index),value);
    replay.title=data.title || replay.title;
    replay.settlement=data.settlement;
    const skillChanged="yeSkill" in data && JSON.stringify(skill)!==JSON.stringify(data.yeSkill);
    if (skillChanged) skill=data.yeSkill;
    run=data.run;
    round=data.round;
    setEvidenceRound(round);
    seq=data.seq;
    detail=data.message || "";
    const settlementChanged=oldSettlement?.value!==data.settlement?.value ||
      oldSettlement?.frame_id!==data.settlement?.frame_id;
    const visible=timelineIndices();
    // Keep physical frame indices for the feed cursor, evidence and solver.
    // New background photographs leave the board and in-flight inspection alone.
    const last=visible.at(-1) ?? (replay.frames.length ? 0 : -1);
    let next=latest ? last : oldIndex;
    if (!latest && data.reset) {
      const historical=replay.frames.findIndex(frame=>frame.id===oldFrameId);
      next=historical>=0 ? historical : last;
    }
    const selectionChanged=next!==oldIndex || newRun || newRound || (data.reset && replay.frames[next]?.id!==oldFrameId);
    if (selectionChanged) {
      if (oldIndex===-1 && next===0 && !visible.length && !newRun && !newRound) {
        selected=next;
        if (replay.frames[next].image) setScreen("image",replay.frames[next].image);
        renderReplay();
      } else {
        epoch++;
        resetInspection();
        chooseFrame(next);
      }
    } else if (settlementChanged) {
      renderReplay();
    } else if (!latest && (data.reset || visible.at(-1)>=data.from)) {
      renderTimeline();
    }
    showStatus(false,selectionChanged || skillChanged || previousStatus!==status || settlementChanged);
  }

  async function poll() {
    if (stopped || request) return;
    clearTimeout(timer);
    if (window.frameElement?.closest("[hidden]")) {
      timer=setTimeout(poll,1500);
      return;
    }
    request=new AbortController();
    const timeout=setTimeout(()=>request?.abort(),12000);
    try {
      const query=new URLSearchParams({run:run || "",after:String(seq)});
      const data=await api("live-feed?"+query,undefined,request.signal);
      if (!stopped) applyFeed(data);
    } catch {
      if (!stopped && !connectionError) showStatus(true);
    } finally {
      clearTimeout(timeout);
      request=undefined;
      if (!stopped) timer=setTimeout(poll,document.hidden ? 1500 : 800);
    }
  }

  $("timeline").addEventListener("click",event=>{
    const item=event.target.closest("[data-index]");
    if (!item) return;
    latest=Number(item.dataset.index)===timelineIndices().at(-1);
    showCardReading();
    showStatus();
  });
  $("live-return-latest").addEventListener("click",()=>{
    latest=true;
    showCardReading();
    chooseFrame(timelineIndices().at(-1) ?? (replay.frames.length ? 0 : -1));
    showStatus();
    poll();
  });
  window.addEventListener("message",event=>{
    if (event.origin===location.origin && event.source===window.parent && event.data==="auction-live-visible") poll();
  });
  document.addEventListener("visibilitychange",()=>{if (!document.hidden) poll();});
  window.addEventListener("pagehide",()=>{stopped=true;clearTimeout(timer);request?.abort();resetInspection();});
  window.addEventListener("pageshow",()=>{stopped=false;poll();});
  renderReplay();
  poll();
} else {
  const view=$("live-view");
  window.addEventListener("message",event=>{
    if (event.origin===location.origin && event.source===view.contentWindow && event.data==="auction-workspace")
      showPage("replay");
  });
  let interacted=false;
  document.addEventListener("pointerdown",()=>{interacted=true;},{once:true});
  document.addEventListener("keydown",()=>{interacted=true;},{once:true});
  startup.then(async()=>{
    if (new URLSearchParams(location.search).has("workspace")) return;
    try {
      const probe=await api("live-feed?probe=1");
      if (!interacted && !review && activePage==="replay" && sessionClean && probe.run &&
          ["waiting","live","review","settled"].includes(probe.status)) showPage("live");
    } catch { /* Opening an offline replay does not depend on live capture. */ }
  });
}
