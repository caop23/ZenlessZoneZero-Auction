"use strict";

const $ = id => document.getElementById(id);
const liveOnly = new URLSearchParams(location.search).get("view")==="live";
document.body.classList.toggle("feed-view",liveOnly);
const categories = ["战术装备", "工业物资", "珠宝饰品", "音像文件", "收藏纪念", "日用服饰"];
const categoryIcons = {"战术装备":"tactical","工业物资":"industrial","珠宝饰品":"jewelry",
  "音像文件":"media","收藏纪念":"memorabilia","日用服饰":"apparel"};
const rarities = ["C", "B", "A", "S", "Z"];
const kinds = {note:"备注 / 随机揭示", count:"件数", cells:"占格数", value:"总价值",
  average:"平均单件价值", all:"全量揭示", extreme:"极值揭示", reveal:"指定范围揭示"};
const phaseNames = {purchase:"个人线索购买",public:"公共线索公示",auction:"珍贵线索拍卖",board:"棋盘观察"};
const defaults = () => ({
  title:"新对局", catalog:[], complete:false, frames:[], settings:{rows:10, cols:12, prefix:true, min_items:1, exclude:{}}
});
let replay = defaults(), profile, factoryProfile, templates = {}, selected = -1, selectedCell;
let review, scans = [], catalogDraft = [], results = new Map(), epoch = 0, noticeTimer, videoUrl, solving=false;
let captureMode = "empty", frameImage = "", activePage = "replay", cellResult;
let cellRequest, cellLimit = 20, catalogLimit = 48, catalogMode = "browse";
let jointMode=false, jointCells=[], jointResult, jointTimer, cellSeconds=2, jointSeconds=2, jointLimit=40, jointVisible=20;
const cellCache = new Map();
const cellArtCache=new Map();
let cellArt;
let rosterDraft, liveRosterContext;
let factoryClueTerms;
let autoFrameRun, autoFrames = [], autoReport, autoMatch=1;
let videoKey, videoSource, draftPreview, activeArchive, archiveDirty=false, archiveWrite;
const indexedMatches = new Map();
let libraryRequest=0, openingArchive=false, sessionClean=true;
const sourceKey = source => [source.name,source.bytes,source.modified].join("|");
const calibration = new CalibrationEditor();
const ruleFilters = {ids:"图鉴 ID",categories:"品类",rarities:"品质",areas:"占格",values:"价值",widths:"宽度",heights:"高度"};

const esc = v => String(v ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[ch]));
const num = value => Number.isFinite(value) ? value.toLocaleString("zh-CN") : "—";
const compactMoney = new Intl.NumberFormat("zh-CN",{notation:"compact",maximumSignificantDigits:4});
const estimateMoney = value => Number.isFinite(value) && value >= 100000 ? compactMoney.format(value) : num(value);
const uid = () => crypto.randomUUID();
const working = () => results.get(selected);
const timeText = value => {
  const seconds = Math.max(0, Number(value || 0));
  return String(Math.floor(seconds / 60)).padStart(2,"0") + ":" + (seconds % 60).toFixed(2).padStart(5,"0");
};
const imageData = value => /^data:image\/(png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\s]+$/i.test(value || "") ? value : "";

function notify(message, error = false) {
  clearTimeout(noticeTimer);
  $("notice").textContent = message;
  $("notice").classList.toggle("error",error);
  $("notice").hidden = false;
  noticeTimer = setTimeout(() => $("notice").hidden = true,error ? 11000 : 5700);
}

async function api(path, data, signal) {
  if (liveOnly && data!==undefined && !["inspect","combinations","art-match","live-ability","hidden-grade","distribution"].includes(path))
    throw Error("请返回工作台编辑或保存对局。");
  const req = data === undefined ? {} : {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)};
  const res = await fetch("/api/" + path,{...req,signal});
  const json = await res.json();
  if (!res.ok) throw Error(json.error || res.statusText);
  return json;
}

function bind(id, handler, finish=button=>{button.disabled=false;}) {
  $(id).addEventListener("click",async event => {
    const button = event.currentTarget;
    try {
      button.disabled = true;
      await handler(event);
    } catch (error) {
      notify(error.message,true);
    } finally {
      finish(button);
    }
  });
}

function file(id, handler) {
  $(id).addEventListener("change",async event => {
    const files = [...event.currentTarget.files];
    event.currentTarget.value = "";
    if (!files.length) return;
    try { await handler(files); } catch (error) { notify(error.message,true); }
  });
}

function download(data, name) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
  const link = Object.assign(document.createElement("a"),{href:url,download:name});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url),2000);
}

async function dataUrl(blob) {
  return new Promise((resolve,reject) => {
    const reader = new FileReader();
    reader.onload = () => imageData(reader.result) ? resolve(reader.result) : reject(Error("请选择 PNG、JPEG、WebP 或 GIF 截图"));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

function showPage(name) {
  if (liveOnly && name!=="replay") return;
  activePage = name;
  for (const page of ["replay","catalog","setup","templates","library","live"]) $(page+"-page").hidden = name !== page;
  document.body.classList.toggle("live-host",name==="live");
  if (name==="live") {
    const view=$("live-view");
    if (view.hasAttribute("src")) view.contentWindow?.postMessage("auction-live-visible",location.origin);
    else view.src="/?view=live";
  }
  document.querySelectorAll(".nav").forEach(button => button.classList.toggle("active",button.dataset.page === name));
  if (name === "catalog") renderCatalog();
  if (name === "setup") renderSetup();
  if (name === "replay") {
    renderReplay();
    if (jointMode && !jointResult || !jointMode && selectedCell && !cellResult) refreshInspection();
  }
  if (name === "templates") renderClueTemplates();
  if (name === "library") renderLibrary();
}

function setScreen(mode, image = "") {
  captureMode = mode;
  frameImage = imageData(image);
  $("video").hidden = mode !== "video";
  $("still").hidden = mode !== "image" || !frameImage;
  if (frameImage && mode === "image") $("still").src = frameImage;
  $("screen-empty").hidden = mode === "video" || Boolean(frameImage);
  $("video-controls").hidden = mode !== "video";
  $("show-video").hidden = !videoUrl || mode === "video";
  $("auto-pick-frames").hidden = !videoUrl;
  if (mode !== "video") $("video").pause();
}

function mediaSeek(seconds) {
  const video = $("video");
  if (!Number.isFinite(video.duration)) throw Error("视频尚未解码");
  video.pause();
  video.currentTime = Math.min(video.duration,Math.max(0,Number(seconds)));
}

async function currentImage(lossless = false) {
  if (captureMode === "image" && frameImage) return frameImage;
  if (captureMode !== "video" || !$("video").videoWidth) throw Error("请先导入截图或浏览器可以解码的视频");
  const video = $("video");
  video.pause();
  if (video.seeking) await new Promise(resolve => video.addEventListener("seeked",resolve,{once:true}));
  const canvas = document.createElement("canvas");
  const scale = Math.min(1,1920 / video.videoWidth);
  canvas.width = Math.round(video.videoWidth * scale);
  canvas.height = Math.round(video.videoHeight * scale);
  canvas.getContext("2d").drawImage(video,0,0,canvas.width,canvas.height);
  return lossless ? canvas.toDataURL("image/png") : canvas.toDataURL("image/jpeg",0.91);
}

function invalidate(from = 0) {
  if (activeArchive) archiveDirty=true;
  sessionClean=false;
  epoch++;
  results = new Map([...results].filter(([i])=>i<from && from>0));
  resetInspection();
}

function resetInspection() {
  cellRequest?.abort();
  clearTimeout(jointTimer);
  jointResult=undefined;
  cellCache.clear();
  cancelCellArt();
  cellArtCache.clear();
  cellResult = undefined;
}

function refreshInspection() {
  if (jointMode) scheduleJoint();
  else if (selectedCell) queryCell();
  else renderCell();
}

let timelineCache;
function timelineIndices() {
  const frames=replay.frames;
  if (timelineCache?.frames!==frames || timelineCache.length!==frames.length || timelineCache.epoch!==epoch) {
    const liveArchive=liveOnly || Boolean(replay.boardEvidenceVersion) || /^实时(?:采集|对局)/.test(replay.title || "") ||
      frames.some(frame=>typeof frame.analysisChanged==="boolean" || frame.yeSkill?.active);
    timelineCache={frames,length:frames.length,epoch,indices:FramePicker.analysisIndices(frames,liveArchive)};
  }
  return timelineCache.indices;
}

function takeReplay(value, keepVideo = false, navigate = true) {
  if (!value || !Array.isArray(value.catalog) || !Array.isArray(value.frames)) throw Error("回放文件缺少 catalog 或 frames 列表");
  activeArchive=undefined;
  archiveDirty=false;
  replay = {...defaults(),...value};
  replay.settings = {...defaults().settings,...value.settings};
  replay.frames = value.frames.map(frame=>({...frame,marks:frame.marks||[],clues:frame.clues||[]}));
  catalogDraft = structuredClone(replay.catalog);
  catalogLimit = 48;
  selected = timelineIndices()[0] ?? (replay.frames.length ? 0 : -1);
  selectedCell = undefined;
  jointCells=[];
  jointMode=false;
  review = undefined;
  if (!keepVideo) {
    clearAutoFrames();
    videoSource=videoKey=undefined;
    indexedMatches.clear();
  }
  $("editor").hidden = true;
  if (videoUrl && !keepVideo) {
    $("video").removeAttribute("src");
    $("video").load();
    URL.revokeObjectURL(videoUrl);
    videoUrl = undefined;
  }
  invalidate();
  renderSettlementForm();
  chooseFrame(selected);
  if (navigate) showPage("replay");
}

function chooseFrame(index) {
  draftPreview=undefined;
  selected = index;
  cellRequest?.abort();
  clearTimeout(jointTimer);
  jointResult=undefined;
  jointSeconds=cellSeconds=2;
  jointLimit=40;
  cellResult = undefined;
  const frame = replay.frames[index];
  if (frame?.image) setScreen("image",frame.image);
  else if (videoUrl) {
    setScreen("video");
    if (Number.isFinite($("video").duration) && frame) mediaSeek(frame.time);
  } else setScreen("empty");
  renderReplay();
  refreshInspection();
}

function compositeMarks() {
  return combineReviewMarks(replay.frames.slice(0,selected + 1));
}

function yeSkillAtFrame() {
  for (let index=selected; index>=0; index--) {
    if (replay.frames[index].yeSkill) return replay.frames[index].yeSkill;
  }
  if (selected>=0 && selected===replay.frames.length-1) return replay.yeSkill;
}

function displayYeSkill(skill,chooseRole=false,finished=false) {
  $("ye-panel").hidden=!skill?.active && !chooseRole;
  $("ye-title").textContent=skill?.active ? "叶瞬光 · 品类揭示" : "本局角色待识别";
  $("ye-confirm-role").hidden=!chooseRole || Boolean(skill?.active);
  const sourceLabels={manual:"手动补录",announcement:"技能提示",record:"能力记录",
    board_activation:"技能横幅与棋盘图标",board_delta:"技能前后棋盘变化",opening_board:"首轮购买前棋盘推断"};
  $("ye-rounds").innerHTML=(skill?.active ? skill.rounds || [] : []).map(row=>{
    const n=row.skillRound, category=row.category;
    const anchors=row.evidence?.anchors || [];
    const possible=row.evidence?.categories || [];
    const catalogCategories=row.evidence?.catalogCategories;
    const hasPositions=anchors.length>0;
    const isPast=n<skill.currentRound || (finished && n===skill.currentRound);
    const skipped=Number.isInteger(skill.endedAfterRound) && skill.endedAfterRound>0 && n>skill.endedAfterRound;
    const title=category || (hasPositions ? "已识别位置，品类待定" : skipped ? "本局未触发" : isPast ? "漏读品类" : finished ? "未取得该回合记录" :
      !skill.currentRound ? "等待回合画面" : n===skill.currentRound ? "等待本轮棋盘变化" : "尚未到本回合");
    const notes=[];
    if (sourceLabels[row.source]) notes.push(sourceLabels[row.source]);
    if (hasPositions) notes.push("变化位置 "+anchors.map(cellText).join("、"));
    if (hasPositions && !category) {
      const otherTurns=(skill.rounds || []).filter(other=>other.skillRound!==n &&
        other.skillRound<=skill.currentRound && other.status==="confirmed" && categories.includes(other.category));
      if (otherTurns.length) notes.push("品类不重复，排除"+otherTurns.map(other=>
        "第"+other.skillRound+"回合的"+other.category).join("、"));
    }
    if (!category && possible.length) notes.push("可能品类 "+possible.join("、"));
    if (!category && Array.isArray(catalogCategories) && catalogCategories.length<possible.length &&
        catalogCategories.every(name=>possible.includes(name))) {
      notes.push(catalogCategories.length ? "按当前图鉴可匹配 "+catalogCategories.join("、") : "当前图鉴没有匹配品类");
    }
    if (category) {
      const excludedStarts=new Set();
      let allowedStarts=null;
      for (const frame of replay.frames.slice(0,selected+1)) for (const clue of frame.clues || []) {
        if (clue.enabled!==false && clue.source?.character==="叶瞬光" && clue.source.skillRound===n &&
            clue.where?.categories?.includes(category)) {
          if (Array.isArray(clue.possible_anchors)) {
            const current=new Set(clue.possible_anchors.map(String));
            allowedStarts=allowedStarts===null ? current : new Set([...allowedStarts].filter(p=>current.has(p)));
          }
          for (const pos of clue.excluded_anchors || []) excludedStarts.add(String(pos));
        }
      }
      if (allowedStarts!==null) notes.push("可能起点 "+[...allowedStarts].filter(p=>!excludedStarts.has(p)).length+" 处");
      else if (row.board_status==="complete" && Number.isInteger(row.possible_count))
        notes.push("可能起点 "+row.possible_count+" 处");
      else if (excludedStarts.size) notes.push("已排除 "+excludedStarts.size+" 个藏品起点");
      else if (row.board_status==="partial") notes.push("已按可见轮廓筛选");
      else notes.push("品类已确认，全部起点待核对");
    }
    return '<li data-status="'+(category ? 'confirmed' : isPast && !hasPositions ? 'missing' : 'waiting')+'">'+
      '<span>第 '+esc(n)+' 回合</span><strong>'+esc(title)+'</strong>'+
      (notes.length ? '<small>'+esc(notes.join(" · "))+'</small>' : '')+'</li>';
  }).join("");
}

function referenceValue(result) {
  if (!result || [result.lower,result.upper].some(end => end?.status === "INFEASIBLE")) return null;
  const low = result.lower?.outer ?? -Infinity, high = result.upper?.outer ?? Infinity;
  if (low > high) return null;
  if (Number.isFinite(low) && low === high && [result.lower,result.upper].some(end => end?.value === low)) {
    return {value:low,low,high,exact:true};
  }
  const estimate = result.estimate;
  if (!Number.isFinite(estimate?.value)) return null;
  const clip = value => Number.isFinite(value) ? Math.max(low,Math.min(high,value)) : undefined;
  return {value:clip(estimate.value),low:clip(estimate.low),high:clip(estimate.high)};
}

function estimateLabel(estimate, reference) {
  if (reference?.exact) return "硬界锁定";
  if (estimate?.status === "CLUE_TOTAL") return "总值线索 · 盘面待证";
  if (Number.isFinite(reference?.low) && reference.low === reference.high) return "情景范围收敛";
  if (Number.isFinite(reference?.low) && Number.isFinite(reference?.high)) {
    return `情景范围 ${estimateMoney(reference.low)} – ${estimateMoney(reference.high)}`;
  }
  if (reference) return "已估价 · 情景范围待解";
  if (estimate?.status === "INFEASIBLE") return "线索或图鉴无可行解";
  if (estimate?.status === "SIZE_LIMIT") return "候选规模超出快速估价预算";
  if (estimate?.status === "NUMERIC_LIMIT") return "价格跨度过大 · 可计算硬界";
  if (estimate?.status === "UNKNOWN") return "估价达到时限";
  return "等待计算";
}

let evidenceRound=null, evidenceReplay, evidencePreview, evidenceRequest=0;
const captureRoles={before:"触发前",trigger:"触发时",after:"触发后"};
function setEvidenceRound(round) {
  if (evidenceRound===round) return;
  evidenceRound=round;
  resetEvidenceView();
  $("event-evidence").hidden=!round && !replay.eventEvidence?.events?.length;
  $("evidence-reload").hidden=!round;
}
function resetEvidenceView() {
  evidenceRequest++;
  evidencePreview=null;
  $("event-evidence").open=false;
  $("evidence-event").replaceChildren();
  $("evidence-samples").replaceChildren();
  if ($("evidence-picture").open) $("evidence-picture").close();
  $("evidence-picture").querySelector("img").removeAttribute("src");
}
function evidenceLabel(event) {
  const turn=Number.isInteger(event.round) ? "第"+event.round+"回合" : "回合待核对";
  const name={ye_skill:"叶瞬光",public:"公共公示",auction:"线索获拍"}[event.kind] || (event.slot ? "买第"+event.slot+"张卡" : "买卡");
  return timeText(event.time)+" · "+turn+" · "+name+(event.confirmed===false ? "（待核实）" : "");
}
function showEventSamples() {
  const slot=$("evidence-event"), samples=$("evidence-samples");
  const ev=evidencePreview?.events?.find(e=>e.id===slot.value);
  samples.replaceChildren();
  if (!ev) { $("evidence-status").textContent="本局暂无已保存的事件画面。"; return; }
  const frames=(ev.samples || []).filter(s=>imageData(evidencePreview.images?.[s.imageId]));
  const missing=(ev.missing || []).map(key=>captureRoles[key] || key);
  $("evidence-status").textContent=frames.length+" 张留存画面"+(missing.length ? "，缺少"+missing.join("、")+"可核对的棋盘" : "")+"。"+[ev.beforeReason,ev.note].filter(Boolean).join(" ");
  for (const sample of frames) {
    const label=[(captureRoles[sample.role] || "采集画面")+" "+timeText(sample.time),
      sample.boardVisible===false && "棋盘未完整显示",sample.baselineUsable===false && "不能作为发动前底图",
      sample.overlaps?.length && "跨过另一条线索"].filter(Boolean).join(" · ");
    const button=document.createElement("button"), img=document.createElement("img"), title=document.createElement("span");
    button.type="button"; img.loading="lazy"; img.alt=label; img.src=evidencePreview.images[sample.imageId]; title.textContent=label;
    button.append(img,title); samples.append(button);
    button.onclick=()=>{
      const dialog=$("evidence-picture");
      dialog.querySelector("span").textContent=evidenceLabel(ev)+" · "+label;
      dialog.querySelector("img").src=img.src;
      dialog.showModal();
    };
  }
}
async function loadEventEvidence() {
  if (!$("event-evidence").open) return;
  const request=++evidenceRequest;
  $("evidence-status").textContent="正在读取留存画面…";
  try {
    const data=liveOnly && evidenceRound ? (await api("live-event-evidence?round="+encodeURIComponent(evidenceRound))).eventEvidence : replay.eventEvidence;
    if (request!==evidenceRequest) return;
    evidencePreview=data;
    const select=$("evidence-event"), previous=select.value;
    const events=(data?.events || []).slice().sort((a,b)=>b.time-a.time);
    select.replaceChildren(...events.map(e=>new Option(evidenceLabel(e),e.id)));
    select.disabled=!events.length;
    if (events.some(e=>e.id===previous)) select.value=previous;
    showEventSamples();
  } catch (error) {
    if (request===evidenceRequest) $("evidence-status").textContent=error.message;
  }
}
$("event-evidence").ontoggle=()=>{if ($("event-evidence").open) loadEventEvidence();};
$("evidence-event").onchange=showEventSamples;
$("evidence-reload").onclick=loadEventEvidence;
function renderReplay() {
  if (evidenceReplay!==replay) { evidenceReplay=replay; resetEvidenceView(); }
  $("event-evidence").hidden=!(replay.eventEvidence?.events?.length || liveOnly && evidenceRound);
  $("evidence-reload").hidden=!(liveOnly && evidenceRound);
  if (!liveOnly) displayYeSkill(yeSkillAtFrame(),false,replay.frames[selected]?.phase==="settlement");
  $("round-title").textContent = replay.title || "新对局";
  const settlement = replay.settlement;
  $("round-subtitle").textContent = replay.demo ? "合成示例 · 三个线索阶段和一个结算阶段" :
    replay.frames.length ? timelineIndices().length+" 条时间轴记录" +
      (Number.isFinite(settlement?.value) ? " · 结算真值 "+num(settlement.value) : "") :
      "导入录屏并选择关键帧，校对棋盘标记和线索。";
  const result = working();
  const low = result?.lower, high = result?.upper;
  const reference = referenceValue(result);
  $("estimate").textContent = reference?.exact ? num(reference.value) : estimateMoney(reference?.value);
  $("estimate").title = Number.isFinite(reference?.value) ? num(reference.value) : "";
  $("estimate-hint").textContent = [low,high].some(end=>end?.status === "INFEASIBLE") ?
    "硬约束无解" : estimateLabel(result?.estimate,reference);
  $("lower").textContent = num(low?.outer);
  $("upper").textContent = num(high?.outer);
  $("lower-hint").textContent = endpointLabel(low);
  $("upper-hint").textContent = endpointLabel(high);
  $("catalog-count").textContent = num(replay.catalog.length);
  $("catalog-status").textContent = !replay.catalog.length ? "尚无图鉴" : replay.complete ?
    (replay.demo ? "合成图鉴 · 完整" : "用户已确认完整") : "局部图鉴 · 结果仅适用于已录入候选";
  const frame = draftPreview || replay.frames[selected];
  const suggestedCount = captureMode==="image" && frame?.image===frameImage ? frame.boardSuggestions?.length : 0;
  $("read-board-items").textContent=suggestedCount ? "核对 "+num(suggestedCount)+" 件物品轮廓" : "读取物品轮廓";
  const caption=frame && captureMode!=="video" ? frameCaption(frame) : null;
  $("source-title").innerHTML=caption ?
    tag(timeText(frame.time)) + frameTypeTag(caption.type) + (draftPreview ? tag("候选定帧","proof-wait") : "") : "原始画面";
  $("source-caption").hidden=!caption?.lines.length;
  $("source-caption").innerHTML=caption ? frameCopy(caption.lines) : "";
  const abilityRows=caption && frame?.ability?.rows;
  const sourceNote=$("source-note");
  if (abilityRows?.length) {
    sourceNote.innerHTML=tag("能力结果 "+timeText(frame.evidenceTime ?? frame.time))+
      abilityRows.map(row=>`<span class="ability-outcome">${inlineClue(row)}</span>`).join("");
  } else {
    sourceNote.textContent = suggestedCount ? "识别出的轮廓待核对。确认定帧后，物品尺寸和品质会参与候选筛选。" : frame && captureMode !== "video" ?
      (frame.timing_ms ? "识别耗时 "+num(frame.timing_ms.total)+" ms" : "定帧可从线索时间轴重新校对。") :
      "视频在本机浏览器解码。";
  }
  $("screen-empty").querySelector("strong").textContent = replay.demo ? "合成演示盘面" : "选择一段录屏或截图";
  $("screen-empty").querySelector("span").textContent = replay.demo ? "计算结果与已揭示轮廓会随选中的定帧切换。" : "也可载入演示，查看线索如何逐步收紧区间。";
  if (liveOnly) {
    const clues=frame?.clues || [];
    const used=clues.filter(c=>c.enabled!==false && c.kind!=="note").length;
    if (frame) {
      const marks=frame.marks?.length || 0;
      const notes=[`本帧采用 ${used} 条线索，更新 ${marks} 处棋盘标记。当前棋盘累计标出 ${compositeMarks().length} 件物品。`];
      if (clues.length>used) notes.push(`${clues.length-used} 条线索留待核对。`);
      if (suggestedCount) notes.push(`${suggestedCount} 处轮廓待核对。`);
      sourceNote.textContent=notes.join(" ");
    } else {
      sourceNote.textContent="采到棋盘或线索后会显示对应游戏画面。";
    }
    $("screen-empty").querySelector("strong").textContent="等待采集画面";
    $("screen-empty").querySelector("span").textContent="";
  }
  const evidence=frame?.stageEvidence || frame?.purchaseEvidence;
  if (captureMode==="image" && frame?.image===frameImage) {
    for (const clue of frame?.clues || []) {
      const proof=clue.source?.textEvidence;
      if (!proof?.readings?.length) continue;
      const details=document.createElement("details"), summary=document.createElement("summary");
      summary.textContent=(clue.source.card ? "第 "+clue.source.card+" 张卡 · " : "")+
        (clue.live_status || "正文读数");
      details.append(summary);
      proof.readings.forEach((reading,i)=>{
        const line=document.createElement("div"), at=proof.times?.[i];
        line.textContent=(Number.isFinite(at) ? timeText(at) : "读数 "+(i+1))+"　"+reading;
        details.append(line);
      });
      sourceNote.append(details);
    }
  }
  if (evidence && captureMode==="image" && frame.image===frameImage) {
    const receipt=imageData(evidence.receipt);
    const action={public:"公示",auction:"获拍"}[evidence.phase] || "购卡";
    const change=evidence.boardChange;
    if (change) {
      const line=document.createElement("div");
      const positions=(change.targets || []).map(cellText).join("、");
      line.textContent=change.status==="bound" ? `第 ${evidence.slot} 张${action}线索已关联 ${positions}` :
        `第 ${evidence.slot} 张${action}线索的位置待核对。${change.reason || ""}`;
      sourceNote.append(line);
    }
    if (receipt) {
      const details=document.createElement("details"), label=document.createElement("summary"), img=new Image();
      label.textContent=`${action}回看 · 第 ${evidence.slot} 张 · 标记 ${timeText(evidence.time)} · 正文 ${timeText(evidence.textTime)}`;
      img.src=receipt;
      img.alt=action+"时的卡片";
      img.style.maxWidth="100%";
      details.append(label,img);
      for (const snapshot of evidence.boardFrames || []) {
        const src=imageData(snapshot.image);
        if (!src) continue;
        const fig=document.createElement("figure"),caption=document.createElement("figcaption"),pic=new Image();
        caption.textContent=action+(snapshot.side==="before" ? "前 " : "后 ")+timeText(snapshot.time);
        pic.loading="lazy";
        pic.alt=caption.textContent+"的棋盘";
        pic.style.maxWidth="100%";
        pic.src=src;
        fig.append(caption,pic);
        details.append(fig);
      }
      sourceNote.append(details);
    }
  }
  renderTimeline();
  renderBoard();
  renderCell();
  renderDiagnostics();
}

function endpointLabel(endpoint) {
  if (!endpoint) return "等待计算";
  if (endpoint.status === "NOT_REQUESTED") return "可勾选计算";
  if (endpoint.status === "OPTIMAL") return "已证明最优";
  if (endpoint.status === "INFEASIBLE") return "约束无解";
  if (Number.isFinite(endpoint.outer) && endpoint.outer === endpoint.value) return "已证明最优";
  if (endpoint.bound_source === "inventory") return "数量推导界";
  if (endpoint.bound_source === "linear") return "线性松弛证明界";
  if (endpoint.bound_source === "cp_sat") return "求解证明界 · 限时";
  if (endpoint.bound_source === "total_clue") return "总值线索 · 盘面待证";
  if (endpoint.bound_source === "earlier") return "沿用前阶段证明界";
  if (endpoint.witness_source === "other_endpoint") return "外界 · 沿用另一端可行盘面";
  return endpoint.value == null ? "限时外界" : "可行值 " + num(endpoint.value);
}

function renderTimeline() {
  const indices=timelineIndices();
  $("timeline").innerHTML = indices.map(i => {
    const frame=replay.frames[i];
    const result = results.get(i);
    const ref = referenceValue(result);
    const showProof = $("chart-mode").value === "proof";
    let summary = "待计算";
    if (result?.lower?.status === "INFEASIBLE" || result?.estimate?.status === "INFEASIBLE") summary = "无解";
    else if (ref && !showProof) summary = ref.exact ? num(ref.value) : estimateMoney(ref.value);
    else if (result?.lower?.outer != null && result?.upper?.outer != null) {
      summary = num(result.lower.outer)+" – "+num(result.upper.outer);
    } else if (!showProof && result?.estimate?.status === "UNKNOWN") summary = "估价超时";
    else if (!showProof && result?.estimate?.status === "SIZE_LIMIT") summary = "规模超限";
    const {type,lines}=frameCaption(frame);
    return `<li><button class="frame-select ${i === selected ? "current":""}" data-index="${i}">
      <span class="frame-meta"><time class="frame-time">${timeText(frame.time)}</time>${frameTypeTag(type)}</span>
      <span class="result tag">${esc(summary)}</span>
      <span class="timeline-copy">${lines.map(line=>inlineClue(line)).join("；")}</span>
    </button><button data-edit="${i}" aria-label="校对第 ${i+1} 帧">编辑</button></li>`;
  }).join("") || '<li class="empty">'+(liveOnly ? "等待游戏中出现线索。" : "确认第一个定帧后，线索会出现在这里。")+'</li>';
  $("timeline").querySelectorAll("[data-index]").forEach(button => button.addEventListener("click",() => chooseFrame(+button.dataset.index)));
  $("timeline").querySelectorAll("[data-edit]").forEach(button => button.addEventListener("click",() => {
    const i = +button.dataset.edit;
    chooseFrame(i);
    openEditor(structuredClone(replay.frames[i]),i);
  }));
  const evidence=$("observation-history");
  evidence.hidden=liveOnly || replay.frames.length===indices.length;
  if (!evidence.hidden) {
    const visible=new Set(indices);
    evidence.querySelector("summary").textContent="复核画面（"+(replay.frames.length-indices.length)+"）";
    const list=evidence.querySelector(".actions");
    list.replaceChildren(...replay.frames.flatMap((frame,i)=>{
      if (visible.has(i)) return [];
      const button=document.createElement("button");
      button.textContent=timeText(frame.time)+" "+(frame.label || phaseNames[frame.phase] || "观察");
      button.onclick=()=>openEditor(structuredClone(frame),i);
      return [button];
    }));
  }
  drawChart();
}

function drawChart() {
  const canvas = $("chart"), rect = canvas.getBoundingClientRect(), ratio = devicePixelRatio || 1;
  if (!rect.width) return;
  canvas.width = Math.round(rect.width * ratio);
  canvas.height = Math.round(rect.height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio,ratio);
  const showProof = $("chart-mode").value === "proof";
  $("legend-proof").hidden = !showProof;
  $("legend-reference").hidden = showProof;
  canvas.setAttribute("aria-label",showProof ? "各定帧硬上下界" : "各定帧参考估价及情景范围");
  const visible=timelineIndices();
  const rows = visible.map((index,slot) => {
      const result=results.get(index);
      if (!result) return [slot,null];
      if (!showProof) return [slot,referenceValue(result)];
      const low = result.lower?.outer, high = result.upper?.outer;
      return [slot,Number.isFinite(low) && Number.isFinite(high) && low <= high ? {low,high} : null];
    });
  const points = rows.filter(([,point]) => point);
  const settlement = !showProof && points.length && Number.isFinite(replay.settlement?.value) ?
    replay.settlement.value : null;
  $("legend-settlement").hidden = settlement == null;
  const width = rect.width, height = rect.height, left = 65, right = width - 22, bottom = height - 18, top = 17;
  ctx.font = `11px ${getComputedStyle(canvas).fontFamily}`;
  ctx.fillStyle = "#bfb7a8";
  if (!points.length) {
    ctx.textAlign = "center";
    ctx.fillText(showProof ? "勾选「计算硬上下界」后运行" : "计算后显示估价变化",width/2,height/2+4);
    return;
  }
  const min = Math.min(...points.map(([,r]) => r.low ?? r.value),settlement ?? Infinity);
  const max = Math.max(...points.map(([,r]) => r.high ?? r.value),settlement ?? -Infinity,min+1);
  const selectedSlot=visible.indexOf(selected);
  const x = i => visible.length <= 1 ? (left+right)/2 : left + i*(right-left)/(visible.length-1);
  const y = v => bottom - (v-min)/(max-min)*(bottom-top);
  for (let i=0;i<=2;i++) {
    const v = min+(max-min)*i/2, at = y(v);
    ctx.strokeStyle = "#444036";
    ctx.beginPath(); ctx.moveTo(left-4,at); ctx.lineTo(right,at); ctx.stroke();
    ctx.fillText(Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1}).format(v),12,at+3);
  }
  if (selectedSlot >= 0 && points.some(([i])=>i===selectedSlot)) {
    ctx.strokeStyle = "#817458";
    ctx.beginPath(); ctx.moveTo(x(selectedSlot),top); ctx.lineTo(x(selectedSlot),bottom); ctx.stroke();
  }
  if (!showProof) {
    ctx.fillStyle = "#8dcadb33";
    for (const [n,[i,p]] of rows.entries()) {
      if (p?.low == null || p.high == null || p.exact) continue;
      const next = rows[n+1]?.[0] === i+1 ? rows[n+1][1] : null;
      if (next?.low != null && next?.high != null) {
        ctx.beginPath(); ctx.moveTo(x(i),y(p.low)); ctx.lineTo(x(i+1),y(next.low));
        ctx.lineTo(x(i+1),y(next.high)); ctx.lineTo(x(i),y(p.high)); ctx.fill();
      }
      ctx.fillRect(x(i)-2,y(p.high),4,Math.max(1,y(p.low)-y(p.high)));
    }
  }
  if (settlement != null) {
    ctx.strokeStyle = "#dfb2ec";
    ctx.setLineDash([4,3]);
    ctx.beginPath(); ctx.moveTo(left,y(settlement)); ctx.lineTo(right,y(settlement)); ctx.stroke();
    ctx.setLineDash([]);
  }
  const lines = showProof ? [["low","#86d6a1"],["high","#f5c45c"]] : [["value","#8dcadb"]];
  for (const [mode,color] of lines) {
    ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 2;
    ctx.beginPath();
    points.forEach(([i,p],n) => points[n-1]?.[0] === i-1 ?
      ctx.lineTo(x(i),y(p[mode])) : ctx.moveTo(x(i),y(p[mode])));
    ctx.stroke();
    for (const [i,p] of points) {
      ctx.beginPath(); ctx.arc(x(i),y(p[mode]),i===selectedSlot?4:2.5,0,Math.PI*2); ctx.fill();
    }
  }
}

function renderSettlementBoard(frame) {
  const figure = $("settlement-board");
  const visible = frame?.phase === "settlement";
  figure.hidden = !visible;
  if (!visible) return;
  const value = replay.settlement?.value;
  const label = "盲盒价值 " + (Number.isFinite(value) ? num(value) : "待核对");
  const canvas = figure.querySelector("canvas");
  const caption = figure.querySelector("figcaption");
  const layout = frame.boardLayout;
  canvas.hidden = true;
  caption.textContent = label + " · 缺少可读取的整仓画面";
  if (!frame.image || !layout?.region || !layout.reference) return;
  const [x,y,w,h] = layout.region;
  const [rw,rh] = layout.reference;
  const photo = new Image();
  photo.onload = () => {
    if (replay.frames[selected] !== frame) return;
    canvas.width = Math.max(1,Math.round(w * photo.width / rw));
    canvas.height = Math.max(1,Math.round(h * photo.height / rh));
    canvas.getContext("2d").drawImage(photo,x*photo.width/rw,y*photo.height/rh,
      w*photo.width/rw,h*photo.height/rh,0,0,canvas.width,canvas.height);
    canvas.hidden = false;
    caption.textContent = label + " · 结算原图";
  };
  photo.src = frame.image;
}

let warehouseRequest = null;
function currentWarehouseRequest(request) {
  return request && request.replay === replay && request.index === selected && request.epoch === epoch;
}

function renderBoard() {
  if (!currentWarehouseRequest(warehouseRequest)) {
    warehouseRequest = null;
    $("warehouse-result").textContent = "";
  }
  $("hidden-grade-result").textContent = "";
  renderSettlementBoard(replay.frames[selected]);
  const {rows=10,cols=12} = replay.settings;
  const board = $("board");
  board.style.gridTemplate = `repeat(${rows},minmax(0,1fr)) / repeat(${cols},minmax(0,1fr))`;
  board.style.aspectRatio = `${cols} / ${rows}`;
  const mode = $("board-mode").value;
  const layout = mode === "observed" ? compositeMarks() : working()?.[mode]?.layout || [];
  const anchors=mode==="observed" ? new Set(layout.filter(mark=>!hasKnownFootprint(mark)).map(positionKey)) : new Set();
  const blank = anchors.size ? "虚线标出物品左上角，点击可查看可能占几格。" :
    mode === "observed" ? "点击格子，查看该位置的候选藏品。" :
    layout.length ? "这是可行盘面中的一个例子，点击格子可查询其他可能。" : "当前帧尚未找到可行盘面。";
  const estimate = mode === "observed" ? working()?.estimate : null;
  const extent = Number.isFinite(estimate?.value) && ["packed","clue"].includes(estimate.extent_basis)
    && Number.isInteger(estimate.cells) && estimate.cells >= 0 && estimate.cells < rows*cols ? estimate.cells : null;
  const packed = estimate?.extent_basis === "packed";
  const note = extent !== null ? (packed ?
    `前 ${extent} 格连续占满，暂估到 R${Math.ceil(extent/cols)} C${(extent-1)%cols+1}。斜纹区 ${rows*cols-extent} 格暂不计价，仍可查候选。` :
    `线索确定共占 ${extent} 格，斜纹区 ${rows*cols-extent} 格为空。`) :
    (activeArchive && estimate?.hidden_value > 0 && !("extent_basis" in estimate) ?
      "这是旧版保存的估价。点击「计算当前帧」可按新仓位规则重算。" : blank);
  $("board-note").textContent = jointMode ? "点击棋格加入组合，再点一次移除。最多可选 6 格。" : note;
  let cells = "";
  for (let r=1;r<=rows;r++) for(let c=1;c<=cols;c++) {
    const key = r+","+c;
    const order=jointMode ? jointCells.findIndex(cell=>cell.join(",")===key) : -1;
    const active = jointMode ? order>=0 : selectedCell?.join(",") === key;
    const outside = extent !== null && (r-1)*cols+c > extent;
    const tailLabel = outside ? (packed ? "，暂不计价" : "，线索确定为空") : "";
    cells += `<button class="grid-cell ${outside?"warehouse-tail ":""}${active?"selected":""}" data-cell="${key}" aria-label="第 ${r} 行第 ${c} 列${tailLabel}${anchors.has(key)?"，轮廓未知的物品左上角":""}" aria-pressed="${active}">${order<0?"":`<span class="pin-number">${order+1}</span>`}</button>`;
  }
  const pieces = layout.map(item => {
    const known = replay.catalog.find(entry=>entry.id===(item.item_id || item.id));
    const offsets=mode==="observed" ? item.cells || known?.cells :
      item.cells?.map(([r,c])=>[r-item.row,c-item.col]);
    const width=item.width || known?.width || (offsets?.length ? Math.max(...offsets.map(p=>p[1]))+1 : 1);
    const height=item.height || known?.height || (offsets?.length ? Math.max(...offsets.map(p=>p[0]))+1 : 1);
    const grade=item.rarity || known?.rarity;
    const rarity=rarities.includes(grade) ? grade : "";
    const main = known?.icon && /^[A-Za-z0-9+/=]+$/.test(known.icon) ?
      `<img class="board-art" src="data:image/png;base64,${known.icon}" alt="${esc(known.category || "藏品")}">` :
      categoryIcon(item.category || known?.category,true) || rarity || "·";
    const extra=item.value ?? known?.value;
    const content=`<div>${main}<small>${esc(extra!=null ? num(extra) : rarity)}</small></div>`;
    const piece=(dy,dx,w,h,label)=>`<div class="piece ${esc(rarity.toLowerCase())} ${anchors.has(positionKey(item))?"partial":""} ${known?.icon?"identified":""}"
      style="left:${(item.col-1+dx)*100/cols}%;top:${(item.row-1+dy)*100/rows}%;width:calc(${w*100/cols}% - 2px);height:calc(${h*100/rows}% - 2px)">${label}</div>`;
    if (offsets?.length && offsets.length<width*height)
      return offsets.map(([dy,dx])=>piece(dy,dx,1,1,dy===0 && dx===0 ? content : "")).join("");
    return piece(0,0,width,height,content);
  }).join("");
  board.innerHTML = cells + pieces;
  board.querySelectorAll("[data-cell]").forEach(button => button.addEventListener("click",event => {
    const point=button.dataset.cell.split(",").map(Number);
    if (jointMode) toggleJointCell(point);
    else {
      selectedCell=point;
      cellSeconds=2;
      renderBoard();
      queryCell();
    }
    if (event.detail===0) board.querySelector(`[data-cell="${point}"]`)?.focus({preventScroll:true});
  }));
  renderRosterAvailability();
}

async function queryCell(verify = false) {
  if (!selectedCell || jointMode) return;
  const [row,col] = selectedCell, index = selected, generation = epoch;
  const key = [index,row,col].join(",");
  clearTimeout(jointTimer);
  cellRequest?.abort();
  const request = cellRequest = new AbortController();
  if (!replay.catalog.length) {
    cellResult={error:"先导入本场图鉴，再查看候选藏品。"};
    renderCell();
    return;
  }
  const cached = cellCache.get(key);
  if (!verify) cellLimit = 20;
  if (!verify && cached && !cached.preview) {
    cellResult = cached;
    renderCell();
    return;
  }
  cellResult = verify && cellResult ? {...cellResult,verifying:true,error:undefined} : {loading:true};
  renderCell();
  try {
    const continuation=verify && cached?.preview===false && (cached.unresolved.length || cached.empty==="unknown")
      ? {remaining_ids:cached.unresolved.map(item=>item.id),check_empty:cached.empty==="unknown"} : undefined;
    const answer = !verify && cached ? cached : await api("inspect", {
      replay:{...solverInput(),settlement:replay.settlement},index,row,col,
      mode:verify ? "verify" : "preview",seconds:cellSeconds,...continuation}, request.signal);
    if (request.signal.aborted || epoch !== generation) return;
    if (continuation) {
      const proven=new Map([...cached.proven,...answer.proven].map(item=>[item.id,item]));
      const excluded=new Set([...cached.excluded,...answer.excluded]);
      answer.proven=[...proven.values()];
      answer.excluded=[...excluded];
      answer.excluded_count=excluded.size;
      answer.unresolved=answer.unresolved.filter(item=>!proven.has(item.id) && !excluded.has(item.id));
      if (!continuation.check_empty) answer.empty=cached.empty;
      if (proven.size || answer.empty==="possible") answer.board_status="possible";
      else if (!answer.unresolved.length && answer.empty==="excluded") answer.board_status="infeasible";
    }
    if (!cached && cellCache.size >= 36) cellCache.delete(cellCache.keys().next().value);
    cellCache.set(key,answer);
    cellResult = answer;
    if (!verify && replay.catalog.length) {
      cellResult={...answer,verifying:true};
      jointTimer=setTimeout(()=>{if(!request.signal.aborted && epoch===generation) queryCell(true);},200);
    }
  } catch (error) {
    if (request.signal.aborted || epoch !== generation) return;
    cellResult = {...(cached || {}),error:error.message};
  }
  renderCell();
}

const tag = (text, css = "") => `<span class="tag ${css}">${esc(text)}</span>`;
function categoryIcon(category, standAlone = false) {
  if (!categories.includes(category)) return "";
  return `<img class="category-icon" src="/icons/${categoryIcons[category]}.png" alt="${standAlone ? esc(category) : ""}">`;
}
const categoryTag = value => `<span class="tag">${categoryIcon(value)}${esc(value)}</span>`;
const sourceLabels={ability:"角色能力",purchase:"购买线索",public:"公共线索",auction:"竞拍线索"};

function inlineClue(text) {
  const tokens=/(战术装备|工业物资|珠宝饰品|音像文件|收藏纪念|日用服饰|服饰日用|音像档案|[CBASZ](?=级|品质)|[0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)/g;
  const aliases={"服饰日用":"日用服饰","音像档案":"音像文件"};
  let html="",end=0;
  for (const match of String(text).matchAll(tokens)) {
    const symbol=match[0], category=aliases[symbol] || symbol;
    html+=esc(text.slice(end,match.index));
    if (categories.includes(category)) html+=`<span class="inline-category" title="${esc(category)}">${categoryIcon(category,true)}</span>`;
    else if (rarities.includes(symbol)) html+=rarityBadge(symbol);
    else html+=`<strong class="clue-number">${esc(symbol)}</strong>`;
    end=match.index+symbol.length;
  }
  return html+esc(text.slice(end));
}

function clueTitle(clue) {
  const metric={count:"件数",cells:"总占格",value:"总价值",average:clue.metric==="per_cell" ? "每格均价" : "平均单件价值"}[clue.kind];
  if (metric && clue.value != null) {
    const group=clue.where || {};
    const scope=[group.categories?.length ? group.categories.join("、")+"类" : "",
      group.rarities?.length ? group.rarities.join("、")+"级" : "",
      group.areas?.length ? "占格恰好为"+group.areas.join("、")+"格的" : ""].join("");
    const unit={count:"件",cells:"格"}[clue.kind] || "";
    return (scope || "所有")+"藏品的"+metric+"为"+num(Number(clue.value))+unit;
  }
  const text=(clue.text || kinds[clue.kind] || "").replace(/\s+/g,"").replaceAll("轮廊","轮廓");
  if (clue.kind==="reveal" && Array.isArray(clue.possible_anchors)) {
    return text+" · 可能起点 "+clue.possible_anchors.length+" 处";
  }
  if (clue.kind==="reveal" && Array.isArray(clue.excluded_anchors))
    return text+" · 已排除起点 "+clue.excluded_anchors.length+" 处";
  if (clue.kind==="all") {
    const count=new Set((clue.targets || []).map(String)).size;
    if (clue.enabled!==false && clue.value!=null && clue.value!=="" && Number(clue.value)===count)
      return text+" · 已确认 "+count+" 处";
    if (count) return text+" · 已标出 "+count+" 处，名单待核对";
    return text+" · 位置待核对";
  }
  return text;
}

function frameCaption(frame) {
  const label=String(frame.label || "").trim();
  if (frame.phase==="settlement" && Number.isFinite(replay.settlement?.value))
    return {type:"结算",lines:["已确认盲盒价值 "+num(replay.settlement.value)]};
  if (frame.ability?.name) return {type:sourceLabels.ability,lines:[frame.ability.name]};
  if (frame.phase==="board") return {type:"棋盘观察",lines:[label]};
  if (frame.observation==="opening") return {type:"开局",lines:[label.replace(/^开局\s*[·：:]?\s*/,"") || "棋盘基线"]};
  const prefix=label.match(/^(角色能力(?:发动后)?|竞拍线索|购买线索|公共线索|结算|开局)\s*[·：:]\s*(.*)$/);
  const type=prefix?.[1]?.startsWith("角色能力") ? "角色能力" : sourceLabels[frame.phase] || prefix?.[1] || "定帧";
  const clues=frame.clues?.map(clueTitle).filter(Boolean) || [];
  if (clues.length) return {type,lines:clues};
  const original=String(frame.raw || "").split(/\n\s*\n/).map(line=>line.replace(/\s+/g," ").trim()).filter(Boolean);
  const fallback=prefix ? prefix[2] : label;
  return {type,lines:original.length ? original : fallback && fallback!==type ? [fallback] : []};
}

const frameTypeTag=type=>tag(type,"frame-kind");
const frameCopy=lines=>lines.map(line=>`<p>${inlineClue(line)}</p>`).join("");
const rarityBadge = value => rarities.includes(value) ? `<span class="rarity-badge ${value.toLowerCase()}">${value}</span>` : "";
const tagList = entries => `<div class="tag-list">${entries.join("")}</div>`;
const factsGrid = entries => `<dl class="fact-grid">${entries.map(([label,value])=>
  `<div><dt>${esc(label)}</dt><dd>${value}</dd></div>`).join("")}</dl>`;

function miniatureShape(item) {
  if (!Array.isArray(item.cells) || !item.cells.length) return "";
  const w = Math.max(...item.cells.map(p=>p[1]))+1, h = Math.max(...item.cells.map(p=>p[0]))+1;
  if (!(w>0 && w<=12 && h>0 && h<=10)) return "";
  const filled = new Set(item.cells.map(String));
  const cols=Math.max(5,w), rows=Math.max(5,h);
  const cells = Array.from({length:cols*rows},(_,i)=>`<i class="${filled.has([Math.floor(i/cols),i%cols].join(","))?"filled":""}"></i>`);
  return `<span class="shape-mini" style="--dots:${cols}" role="img" aria-label="占 ${filled.size} 格">${cells.join("")}</span><span class="shape-size">${w}×${h}</span>`;
}

function itemTitle(item) {
  if (!item) return "未识别藏品";
  return item.name || (!/^(scan-|item-[0-9a-f]{7}$)/i.test(item.id) && item.id) || item.category || "未填品类";
}

function itemCard(item, status = "", action = "", similar = false) {
  const safeIcon = item.icon && /^[A-Za-z0-9+/=]+$/.test(item.icon);
  const rarity = rarities.includes(item.rarity) ? item.rarity.toLowerCase() : "";
  const value = typeof item.value === "number" ? num(item.value) : "—";
  return `<article class="item-card ${rarity}">
    <div class="item-image">${safeIcon ? `<img src="data:image/png;base64,${item.icon}" loading="lazy" alt="">` : miniatureShape(item)}${rarityBadge(item.rarity)}</div>
    <div class="item-name" title="${esc(item.category)}">${categoryIcon(item.category)}${esc(itemTitle(item))}</div>
    <div class="item-price-line"><strong>${value}</strong>${safeIcon ? `<span>${miniatureShape(item)}</span>` : ""}</div>
    ${action || item.id===itemTitle(item) ? "" : `<div class="item-id-label" title="${esc(item.id)}">图鉴编号 ${esc(item.id)}</div>`}
    ${status ? tag(status,status === "已证可行" ? "proof-ok" : "proof-wait") : ""}
    ${similar ? tag("图像相似") : ""}
    ${item.witness ? `<small class="timing">可从 R${item.witness.row} C${item.witness.col} 摆放</small>` : ""}
    ${action}
  </article>`;
}

const cellText = ([r,c]) => `R${r} C${c}`;

function setInspectionMode(joint, cells) {
  clearTimeout(jointTimer);
  cellRequest?.abort();
  jointMode=joint;
  if (cells) jointCells=cells;
  else if (joint && !jointCells.length && selectedCell) jointCells=[selectedCell];
  else if (!joint && !selectedCell && jointCells.length) selectedCell=jointCells[0];
  renderBoard();
  if (joint) scheduleJoint();
  else {
    renderCell();
    if (selectedCell) queryCell();
  }
}

function toggleJointCell(point) {
  const index=jointCells.findIndex(cell=>cell.join(",")===point.join(","));
  if (index>=0) jointCells.splice(index,1);
  else if (jointCells.length<6) jointCells.push(point);
  else { notify("一次可推演 6 格，请先移除一个位置。");return; }
  renderBoard();
  scheduleJoint();
}

function scheduleJoint() {
  clearTimeout(jointTimer);
  cellRequest?.abort();
  jointSeconds=2;
  jointLimit=40;
  jointVisible=20;
  jointResult=undefined;
  renderCell();
  if (jointMode && jointCells.length>=2 && replay.catalog.length) {
    jointTimer=setTimeout(()=>queryJoint(),200);
  }
}

async function queryJoint(extend=false) {
  if (!jointMode || jointCells.length<2) return;
  cellRequest?.abort();
  const request=cellRequest=new AbortController(), generation=epoch;
  const previous=extend ? jointResult?.combinations || [] : [];
  const cursor=extend ? jointResult?.cursor : undefined;
  if (extend) {
    jointSeconds=Math.min(20,jointSeconds*2);
    jointLimit=Math.min(200,jointLimit*2);
  }
  jointResult={...jointResult,loading:true,error:undefined};
  renderCell();
  try {
    const result=await api("combinations",{replay:{...solverInput(),settlement:replay.settlement},
      index:selected,cells:jointCells,seconds:jointSeconds,limit:jointLimit,cursor},request.signal);
    if (request.signal.aborted || epoch!==generation) return;
    if (previous.length) {
      const unique=new Map([...previous,...result.combinations].map(combo=>[
        JSON.stringify(combo.picks.map(p=>p ? [p.id,p.row,p.col] : null)),combo]));
      result.combinations=[...unique.values()];
      result.board_status="possible";
    }
    jointResult=result;
  } catch(error) {
    if (request.signal.aborted || epoch!==generation) return;
    jointResult={...jointResult,loading:false,error:error.message};
  }
  renderCell();
}

function relatedPositions() {
  const panel=$("related-positions");
  panel.hidden=true;
  panel.replaceChildren();
  if (jointMode || !selectedCell) return;
  const marks=compositeMarks(), groups=new Map();
  const covering=markAt(marks,...selectedCell);
  const selectedKey=covering ? [covering.row,covering.col].join(",") : selectedCell.join(",");
  for (const frame of replay.frames.slice(0,selected+1)) for (const clue of frame.clues || []) {
    if (clue.enabled===false || clue.kind==="note") continue;
    let points=clue.targets || [];
    // A category/grade-wide statistic also links separately revealed items of that kind.
    if (!points.length && ["count","cells","average","value"].includes(clue.kind)) {
      const fields=Object.entries(clue.where || {});
      if (!fields.length || fields.some(([k])=>!["categories","rarities"].includes(k))) continue;
      points=marks.filter(m=>{
        const info=replay.catalog.find(item=>item.id===m.item_id);
        return fields.every(([k,vs])=>vs.includes(k==="categories" ? m.category||info?.category : m.rarity||info?.rarity));
      }).map(m=>[m.row,m.col]);
    }
    const unique=[...new Map(points.map(pos=>[pos.join(","),pos])).values()];
    if (!unique.some(pos=>pos.join(",")===selectedKey)) continue;
    if (!clue.targets?.length && (unique.length<2 || unique.length>6)) continue;
    const key=unique.map(pos=>pos.join(",")).sort().join(";");
    const group=groups.get(key) || {points:unique,labels:new Set()};
    const source=clue.source?.character || sourceLabels[clue.source?.phase || frame.phase];
    const title=clueTitle(clue);
    const evidence=clue.source?.association;
    const observed=Number.isFinite(evidence?.beforeTime) && Number.isFinite(evidence?.afterTime) ?
      timeText(evidence.beforeTime)+"–"+timeText(evidence.afterTime) : timeText(frame.time);
    group.labels.add([observed,source && !title.startsWith(source) ? source : "",title].filter(Boolean).join(" · "));
    groups.set(key,group);
  }
  if (!groups.size) return;
  panel.hidden=false;
  for (const {points,labels} of groups.values()) {
    const label=[...labels].join(" · ");
    const row=document.createElement("div");
    const text=document.createElement("span");
    text.textContent=label;
    row.append(text);
    if (points.length>=2 && points.length<=6) {
      const action=document.createElement("button");
      action.textContent="联查 "+points.map(cellText).join("、");
      action.title=label;
      action.onclick=()=>setInspectionMode(true,[...points]);
      row.append(action);
    }
    panel.append(row);
  }
}

function comboRow(combo,items) {
  const grouped=new Map();
  combo.picks.forEach((pick,i)=>{
    const key=pick ? [pick.row,pick.col].join(",") : "empty";
    if (!grouped.has(key)) grouped.set(key,{pick,positions:[]});
    grouped.get(key).positions.push(i+1);
  });
  const choices=[...grouped.values()].map(({pick,positions})=>{
    const item=items.get(pick?.id);
    const icon=item?.icon && /^[A-Za-z0-9+/=]+$/.test(item.icon) ?
      `<img src="data:image/png;base64,${item.icon}" alt="" loading="lazy">` : "";
    return `<div class="combo-item"><span class="combo-slots">${positions.join("+")}</span>${icon}
      <span title="${esc(pick?.id || "")}">${esc(pick ? itemTitle(item) : "空格")}
      <small>${pick ? esc(item?.rarity||"")+" · "+num(item?.value)+" · 左上 "+cellText([pick.row,pick.col]) : "未占用"}</small></span></div>`;
  }).join("");
  return `<tr><td>${choices}</td><td class="combo-total">${num(combo.selected_value)}</td><td>${num(combo.board_value)}</td></tr>`;
}

function renderJoint() {
  const panel=$("cell-result"), selection=$("joint-selection");
  $("cell-label").textContent=`已选 ${jointCells.length} / 6 格`;
  selection.replaceChildren();
  jointCells.forEach((cell,i)=>{
    const chip=document.createElement("button");
    chip.textContent=`${i+1} · ${cellText(cell)} ×`;
    chip.setAttribute("aria-label","移除 "+cellText(cell));
    chip.onclick=()=>toggleJointCell(cell);
    selection.append(chip);
  });
  if (!replay.catalog.length || jointCells.length<2) {
    panel.innerHTML='<p class="muted">'+(!replay.catalog.length ? "先导入本场图鉴。" : "点击两个或更多棋格，查看能出现在同一盘的组合。")+"</p>";
    return;
  }
  const data=jointResult;
  const combos=data?.combinations || [];
  const items=new Map(replay.catalog.map(item=>[item.id,item]));
  const reason = data?.board_status==="infeasible" ? "当前线索下整盘无解，请核对已采用的线索和标记。" :
    data?.complete ? "已穷尽所选位置的组合。" : data?.stop_reason==="limit" ? "已达本次搜索上限，组合尚未列全。" :
    data?.stop_reason==="timeout" ? "已到搜索时限，其他组合仍待核验。" : "";
  panel.innerHTML=`<div class="proof-strip">${tag("已证可行 "+num(combos.length)+" 组","proof-ok")}
    ${data?.loading || !data ? tag("正在联合验证…","proof-wait") : ""}
    ${data && !data.loading && !data.complete ? '<button id="extend-joint">继续搜索</button>' : ""}</div>
    ${data?.error ? `<p role="alert">${esc(data.error)}</p>` : ""}
    ${reason ? `<p class="muted">${reason}</p>` : ""}
    ${combos.length ? `<p class="muted">同一件藏品只计一次。整盘示例包含其余位置的藏品，总价可能随摆法变化。</p>
      <div class="joint-table"><table><thead><tr><th>位置与藏品</th><th>所选合计</th><th>整盘示例</th></tr></thead>
      <tbody>${combos.slice(0,jointVisible).map(combo=>comboRow(combo,items)).join("")}</tbody></table></div>` : ""}
    ${combos.length>jointVisible ? `<button id="more-joint">更多已验证组合（${num(combos.length-jointVisible)}）</button>` : ""}`;
  $("extend-joint")?.addEventListener("click",()=>queryJoint(true));
  $("more-joint")?.addEventListener("click",()=>{jointVisible+=20;renderJoint();});
}

function footprintFacts(data) {
  const confirmed=new Set(data.proven.map(item=>item.area));
  const waiting=new Set(data.unresolved.map(item=>item.area).filter(area=>!confirmed.has(area)));
  const list=areas=>[...areas].sort((a,b)=>a-b).join("、")+" 格";
  const facts=[];
  if (confirmed.size) facts.push(["已证可行占格",list(confirmed)]);
  if (waiting.size) facts.push([data.preview?"位置筛选后的占格":"待验证占格",list(waiting)]);
  const byArea=new Map();
  for (const item of [...data.proven,...data.unresolved]) {
    if (!byArea.has(item.area)) byArea.set(item.area,new Set());
    byArea.get(item.area).add(item.width+"×"+item.height);
  }
  const sizes=[...byArea.keys()].sort((a,b)=>a-b).map(area=>
    `<div><dt>${area} 格</dt><dd>${[...byArea.get(area)].sort().join("、")}</dd></div>`);
  return {facts, detail:sizes.length ? `<details class="footprint-options"><summary>查看候选宽高</summary>
    <dl class="fact-grid">${sizes.join("")}</dl></details>` : ""};
}

function categoryRevealsAt(mark,frames) {
  const allowed=[], excluded=new Set(mark.excluded_categories || []);
  const position=positionKey(mark);
  for (const frame of frames) for (const clue of frame.clues || []) {
    const where=clue.where || {};
    if (clue.enabled===false || !where.categories?.length ||
        Object.entries(where).some(([key,values])=>key!=="categories" && values?.length)) continue;
    if (clue.kind==="reveal" && (
        (Array.isArray(clue.possible_anchors) && !clue.possible_anchors.some(pos=>String(pos)===position)) ||
        clue.excluded_anchors?.some(pos=>String(pos)===position))) {
      for (const category of where.categories) excluded.add(category);
    }
    if (clue.kind!=="all") continue;
    const targets=new Set((clue.targets || []).map(String));
    if (targets.has(position)) allowed.push(where.categories);
    else if (clue.value!=null && clue.value!=="" && targets.size===Number(clue.value))
      for (const category of where.categories) excluded.add(category);
  }
  return {allowed,excluded};
}

function sameCategoryScope(clue,category) {
  const where=clue.where || {};
  return clue.enabled!==false && where.categories?.length===1 && where.categories[0]===category &&
    Object.entries(where).every(([key,values])=>key==="categories" || !values?.length);
}

function exactCategoryRoster(frames,category) {
  for (const frame of frames) for (const clue of frame.clues || []) {
    if (!sameCategoryScope(clue,category)) continue;
    const targets=new Set((clue.targets || []).map(String));
    if (clue.kind==="all" && clue.value!=null && clue.value!=="" && targets.size===Number(clue.value)) return targets;
    if (clue.kind==="reveal" && Array.isArray(clue.possible_anchors) &&
        clue.possible_anchors.every(pos=>targets.has(String(pos)))) return targets;
  }
}

function rosterChoices(category,marks,frames,catalog) {
  const items=new Map(catalog.map(item=>[item.id,item]));
  const exact=exactCategoryRoster(frames,category);
  return marks.map(mark=>{
    const key=positionKey(mark), known=mark.category || items.get(mark.item_id)?.category;
    const rules=categoryRevealsAt(mark,frames);
    const required=known===category || Boolean(exact?.has(key)) ||
      rules.allowed.some(names=>names.length===1 && names[0]===category);
    const excluded=Boolean((known && known!==category) || rules.excluded.has(category) ||
      rules.allowed.some(names=>!names.includes(category)) || (exact && !exact.has(key)));
    return {row:mark.row,col:mark.col,required,excluded,rarity:mark.rarity,category:known};
  }).sort((a,b)=>a.row-b.row || a.col-b.col);
}

function renderRosterAvailability() {
  const panel=$("category-roster"), frame=replay.frames[selected];
  panel.hidden=!frame || (liveOnly && !liveRosterContext) || !replay.catalog.length;
  if (!panel.hidden) {
    const frames=replay.frames.slice(0,selected+1);
    const status=[];
    for (const category of categories) {
      const exact=exactCategoryRoster(frames,category);
      if (exact) {status.push(category+" "+exact.size+" 件已核对");continue;}
      const rules=frames.flatMap(f=>f.clues || []).filter(c=>sameCategoryScope(c,category));
      const bounded=rules.filter(c=>c.kind==="reveal" && Array.isArray(c.possible_anchors));
      if (bounded.length) {
        const possible=bounded.map(c=>new Set(c.possible_anchors.map(String)));
        const count=[...possible[0]].filter(pos=>possible.every(set=>set.has(pos))).length;
        status.push(category+" 已限于 "+count+" 个可能起点");
      } else if (rules.some(c=>c.kind==="all" || c.selection==="all") ||
          yeSkillAtFrame()?.rounds?.some(r=>r.category===category)) {
        status.push(category+" 全部位置待核对");
      }
    }
    $("roster-status").textContent=status.join(" · ");
  }
  if (rosterDraft && (rosterDraft.frame!==frame || panel.hidden || rosterDraft.replay!==replay)) {
    panel.open=false;
    rosterDraft=undefined;
  }
}

function renderRosterChoices() {
  const frame=replay.frames[selected];
  if (!frame || $("category-roster").hidden) return;
  const category=$("roster-category").value;
  $("roster-anchors").replaceChildren();
  $("roster-confirm").disabled=true;
  $("roster-hint").textContent="";
  rosterDraft=undefined;
  if (!category) return;
  const frames=replay.frames.slice(0,selected+1);
  const exact=exactCategoryRoster(frames,category);
  if (exact) {
    $("roster-hint").textContent=`已核对全部 ${category}，共 ${exact.size} 件。`+
      [...exact].map(key=>cellText(key.split(","))).join("、");
    return;
  }
  const choices=rosterChoices(category,compositeMarks(),frames,replay.catalog);
  const required=choices.filter(m=>m.required), conflict=required.find(m=>m.excluded);
  if (conflict) {
    $("roster-hint").textContent=cellText([conflict.row,conflict.col])+" 的品类证据有冲突，请先核对该帧。";
    return;
  }
  const available=choices.filter(m=>!m.excluded);
  rosterDraft={frame,replay,category};
  $("roster-hint").textContent="请对照游戏核对所有左上角。已确定的同品类位置已勾选，漏读的位置可先在工作台补标。";
  for (const mark of available) {
    const label=document.createElement("label"), input=document.createElement("input");
    input.type="checkbox";
    input.value=positionKey(mark);
    input.checked=input.disabled=mark.required;
    label.append(input,cellText([mark.row,mark.col])+" "+(mark.rarity || "")+(mark.required?" · 已确定":""));
    $("roster-anchors").append(label);
  }
  updateRosterCount();
}

function updateRosterCount() {
  const count=$("roster-anchors").querySelectorAll("input:checked").length;
  $("roster-confirm").textContent=count ? `确认全部 ${count} 件的位置` : "确认该品类共 0 件";
  $("roster-confirm").disabled=!rosterDraft;
}

$("category-roster").addEventListener("toggle",()=>{
  if (!$("category-roster").open) {rosterDraft=undefined;return;}
  $("roster-category").innerHTML=optionList(categories,"","选择品类");
  renderRosterChoices();
});
$("roster-category").addEventListener("change",renderRosterChoices);
$("roster-anchors").addEventListener("change",updateRosterCount);
bind("roster-confirm",async()=>{
  const draft=rosterDraft, index=selected;
  if (!draft || draft.frame!==replay.frames[index] || draft.replay!==replay) throw Error("画面已切换，请重新核对位置。");
  const targets=[...$("roster-anchors").querySelectorAll("input:checked")].map(input=>input.value.split(",").map(Number));
  const category=draft.category;
  if (!targets.length && !confirm(`确认本局没有${category}？所有位置都会排除该品类。`)) return;
  if (liveOnly) {
    if (!liveRosterContext) throw Error("请在实时棋盘的最新一帧核对。");
    await api("live-ability",{...liveRosterContext,action:"confirm_category_positions",frameId:draft.frame.id,category,targets});
  } else {
    const revision=epoch;
    const {clue}=await api("category-roster",{replay:solverInput(),index,frameId:draft.frame.id,category,targets});
    if (revision!==epoch || selected!==index || replay!==draft.replay || replay.frames[index]!==draft.frame)
      throw Error("画面已切换，请重新核对位置。");
    draft.frame.clues.push(clue);
    invalidate(index);
    chooseFrame(index);
    await persistArchive();
  }
  $("category-roster").open=false;
  notify(`已核对 ${targets.length} 件${category}，其余物品起点已排除该品类。`);
},()=>{$("roster-confirm").disabled=!rosterDraft;});

function renderCell() {
  $("inspect-single").setAttribute("aria-pressed",String(!jointMode));
  $("inspect-joint").setAttribute("aria-pressed",String(jointMode));
  $("joint-selection").hidden=!jointMode;
  const scope=$("inspection-scope");
  scope.hidden=replay.complete || !replay.catalog.length;
  scope.textContent=scope.hidden ? "" : `本场图鉴尚未确认完整。候选与组合仅在已导入的 ${num(replay.catalog.length)} 条藏品中核验。`;
  relatedPositions();
  if (jointMode) {
    cancelCellArt();
    $("verify-cell").hidden=true;
    renderJoint();
    return;
  }
  $("cell-label").textContent = selectedCell ? cellText(selectedCell) : "未选位置";
  const data = cellResult;
  const verify = $("verify-cell");
  verify.hidden = !data?.unresolved || data.verifying || (!data.preview && !data.unresolved.length && data.empty !== "unknown");
  verify.disabled = Boolean(data?.verifying);
  verify.textContent = cellSeconds<20 ? "延长验证" : "重新验证";
  if (!data?.unresolved) {
    cancelCellArt();
    $("cell-result").innerHTML = `<p class="muted">${esc(data?.error || (data?.loading?"正在筛选位置候选…":"点击棋盘格子，查看该位置的候选藏品。"))}</p>`;
    return;
  }
  const possible = [...data.proven,...data.unresolved];
  const ids = new Map(replay.catalog.map(item=>[item.id,item]));
  const scores=inspectionArtScores(data,ids);
  if (scores?.size) possible.sort((a,b)=>(scores.get(b.id)||0)-(scores.get(a.id)||0));
  const values = possible.map(x=>x.value);
  const low=Math.min(...values), high=Math.max(...values);
  const valueRange = values.length ? (low===high ? num(low) : `${num(low)}–${num(high)}`) : "—";
  const empty = data.board_status==="infeasible" ? "整盘无解" :
    {possible:"可为空",unknown:"空格待验证",excluded:"该格必有占用"}[data.empty];
  const proven = new Set(data.proven.map(item=>item.id));
  const grades = rarities.filter(grade=>possible.some(item=>item.rarity === grade));
  const categoriesHere = [...new Set(possible.map(item=>item.category))];
  const covering=selectedCell && markAt(compositeMarks(),...selectedCell);
  const atAnchor=covering && positionKey(covering)===String(selectedCell) && covering;
  const identity=covering && ids.get(covering.item_id);
  const identityLabel=identity && covering.identity_source==="board_art"
    ? "实物图已匹配" : "已绑定图鉴";
  const unknownShape=atAnchor && !hasKnownFootprint(atAnchor);
  const shape=unknownShape ? footprintFacts(data) : {facts:[],detail:""};
  // A footprint can have holes. An exclusion for its origin may only be shown
  // on an interior cell when no remaining item of that category covers it.
  const inspectedOrigin=covering || (selectedCell && {row:selectedCell[0],col:selectedCell[1]});
  const exclusions=inspectedOrigin ? [...categoryRevealsAt(inspectedOrigin,replay.frames.slice(0,selected+1)).excluded]
    .filter(category=>!categoriesHere.includes(category)) : [];
  const cards = possible.slice(0,cellLimit).map(item=>itemCard({...ids.get(item.id),...item},
    proven.has(item.id) ? "已证可行" : "待验证","",scores?.has(item.id))).join("");
  $("cell-result").innerHTML = `${factsGrid([
    ["位置",unknownShape?"藏品左上角 · 轮廓未揭示":data.coverage==="anchor"?"已揭示藏品左上角":"覆盖选中格"],
    ...(identity ? [["藏品身份",tag(identityLabel,"proof-ok")+" "+esc(itemTitle(identity))+" · "+num(identity.value)]] : []),
    ...shape.facts,
    [data.unresolved.length ? "候选价格（含待证）" : "可行价格",valueRange],
    ["品质",grades.length ? tagList(grades.map(rarityBadge)) : "—"],
    ["品类",categoriesHere.length ? tagList(categoriesHere.map(categoryTag)) : "—"],
    ...(exclusions.length ? [["已排除品类",tagList(exclusions.map(categoryTag))]] : [])
  ])}${shape.detail}
  <div class="proof-strip">
    ${Number.isInteger(data.local_excluded_count) ? tag("位置与线索排除 "+num(data.local_excluded_count),"proof-no") : ""}
    ${data.preview ? tag("位置筛选 · "+num(possible.length),"proof-wait") :
      tag("已证可行 "+num(data.proven.length),"proof-ok")+tag("待证 "+num(data.unresolved.length),"proof-wait")+tag("整盘验证另排除 "+num(Math.max(0,data.excluded_count-(data.local_excluded_count||0))),"proof-no")}
    ${tag(empty)}
    ${data.timing_ms ? `<span class="timing">本机计算 ${num(data.timing_ms.total)} ms</span>` : ""}
  </div>
  ${data.error ? `<p class="muted">${esc(data.error)}</p>` : ""}
  ${data.verifying ? '<p class="muted">正在用截至本帧的线索核验整盘…</p>' : ""}
  ${!data.preview && data.unresolved.length ? '<p class="muted">尚未判定的条目保留在「待验证」中。</p>' : ""}
  ${cards ? `<div class="item-grid">${cards}</div>` : data.board_status==="infeasible" ? '<p class="muted">当前整盘无解，请核对本帧及此前采用的线索、棋盘标记和图鉴。</p>' : '<p class="muted">这个位置没有符合条件的藏品。</p>'}
  ${possible.length > cellLimit ? `<button id="more-cell-items">更多候选（${num(possible.length - cellLimit)}）</button>` : ""}`;
  $("more-cell-items")?.addEventListener("click",()=>{cellLimit+=20;renderCell();});
}

function selectorTags(where) {
  const tags = [];
  for (const [key,values] of Object.entries(where || {})) {
    if (!Array.isArray(values)) continue;
    for (const value of values) {
      if (key === "rarities" && rarities.includes(value)) tags.push(rarityBadge(value));
      else if (key === "categories") tags.push(categoryTag(value));
      else tags.push(tag((ruleFilters[key] || key)+" "+value));
    }
  }
  return tagList(tags.length ? tags : [tag("全部藏品")]);
}

function clueDisplay(clue) {
  if (["count","cells","value","average","all"].includes(clue.kind) && clue.value != null && clue.value !== "") {
    const unit = {count:" 件",cells:" 格",average:clue.metric==="per_cell" ? " / 格" : " / 件",all:" 件"}[clue.kind] || "";
    return `<strong>${num(Number(clue.value))}${unit}</strong>`;
  }
  if (clue.kind === "extreme") {
    const label=({area:"占格最多",rarity:"品质最高",value:"价值最高"})[clue.metric] || "极值";
    if (clue.maximum!=null) return tag(label+" "+clue.maximum);
    if (clue.sample_metric) return tag(label)+tag("其中一件"+(clue.sample_metric==="area" ? "占 "+num(clue.value)+" 格" : "价值 "+num(clue.value)));
    return tag(label);
  }
  if (clue.kind==="reveal" && Array.isArray(clue.possible_anchors)) return tag("可能起点 "+clue.possible_anchors.length+" 处");
  if (clue.kind==="reveal" && Array.isArray(clue.excluded_anchors)) return tag("已排除起点 "+clue.excluded_anchors.length+" 处");
  if (clue.kind === "note") return `<span class="muted">${esc(clue.text || "备注")}</span>`;
  return clue.targets?.length ? "" : "待补充";
}

function renderDiagnostics() {
  const result = working();
  const {rows,cols,prefix,min_items:minimum,exclude} = replay.settings;
  const frames = replay.frames.slice(0,selected+1);
  const targetNotes = FramePicker.extremeTargetNotes(frames,combineReviewMarks(frames),replay.catalog);
  const constraints = new Map();
  for (const frame of frames) for (const c of frame.clues || []) {
    if (c.enabled !== false && c.kind !== "note") constraints.set(c.id || c,{clue:c,frame});
  }
  const pairs = new Map((result?.mean_tables || []).map(group=>[group.id,group.pairs]));
  $("constraint-caption").textContent = constraints.size ? constraints.size+" 条已采用线索" : "当前帧没有数值或揭示约束";
  const rowsHtml = [...constraints.values()].map(({clue,frame})=>{
    const quantities = pairs.get(clue.id);
    const denominator = clue.metric==="per_cell" ? "占格数" : "件数";
    const targets = (clue.targets || []).map(([r,c])=>tag(`R${r} C${c}`));
    return `<tr>
      <td><time>${timeText(frame.time)}</time><div class="timing">${esc(phaseNames[clue.source?.phase || frame.phase] || frame.label)}</div></td>
      <td>${tag(clue.kind==="average" && clue.metric==="per_cell" ? "每格均价" : kinds[clue.kind] || clue.kind)}</td>
      <td>${selectorTags(clue.where)}</td>
      <td>${clueDisplay(clue)}${targets.length ? tagList(targets) : ""}
      ${clue.live_status ? `<div class="timing">${esc(clue.live_status)}</div>` : ""}
      ${quantities?.length ? `<details><summary>${quantities.length} 组${denominator}与总价</summary><div class="mini-table"><table>
        <thead><tr><th>${denominator}</th><th>总价</th></tr></thead><tbody>${quantities.map(([n,v])=>`<tr><td>${num(n)}</td><td>${num(v)}</td></tr>`).join("")}</tbody>
      </table></div></details>` : ""}</td>
    </tr>`;
  }).join("");
  const pending = targetNotes.map(({clue,frame,note,basis})=>
    `<p><time>${timeText(frame.time)}</time> · ${inlineClue(clueTitle(clue))}<br><strong>${esc(note)}</strong> · ${esc(basis)}</p>`).join("");
  $("constraint-view").innerHTML = `${pending}${factsGrid([
    ["棋盘",`${rows} 行 × ${cols} 列`],
    ["摆放",prefix ? "不重叠、连续填充" : "不重叠"],
    ["最少藏品",num(minimum)+" 件"],
    ["开局排除",Object.values(exclude || {}).some(v=>v?.length) ? selectorTags(exclude) : "无"]
  ])}${rowsHtml ? `<div class="table-scroll constraint-table"><table><thead><tr><th>生效时间／来源</th><th>线索</th><th>筛选条件</th><th>读数／目标</th></tr></thead><tbody>${rowsHtml}</tbody></table></div>` : ""}`;
  const estimate = result?.estimate;
  const proof = result && result.lower.status !== "NOT_REQUESTED";
  const duration = seconds => Number.isFinite(seconds) ? num(Math.round(seconds*1000))+" ms" : "—";
  const priorLabels = {rich_item:"富豪场逐件校准", rich_split:"富豪场整仓分项估价", rich_layout:"富豪场可行整仓"};
  const priorLabel = priorLabels[replay.settings?.valuation_prior] || "富豪场实录";
  const prior = estimate?.prior_rounds > 0 ? `${priorLabel} ${num(estimate.prior_rounds)} 局与图鉴` : "等权图鉴";
  const fitShown = referenceValue(result) && Number.isFinite(estimate?.value);
  const split = fitShown && Number.isFinite(estimate.known_value) ? factsGrid([
    ["已揭示部分估价",estimateMoney(estimate.known_value)],["未知部分估价",estimateMoney(estimate.hidden_value)]
  ]) : "";
  const groups = fitShown && Array.isArray(estimate.by_rarity) && estimate.by_rarity.length ? `<div class="table-scroll"><table>
    <thead><tr><th>品质</th><th>估计件数</th><th>估计占格</th><th>估计价值</th></tr></thead>
    <tbody>${estimate.by_rarity.filter(Boolean).map(row=>`<tr><td>${rarityBadge(row.rarity)}</td>
      <td>${num(row.items)}</td><td>${num(row.cells)}</td><td>${estimateMoney(row.value)}</td></tr>`).join("")}</tbody>
    </table></div>` : "";
  const estimationNotes = estimate ? `${factsGrid([
    ["估价先验",prior],["估计占格",num(estimate.cells)],["估计件数",num(estimate.items)],
    ["估价耗时",estimate.cached ? "复用相同线索的估价" : duration(estimate.build_seconds+estimate.search_seconds)]
  ])}${split}${groups}<p class="muted">${estimate.method==="feasible_warehouse" ? (estimate.composition_fallback ? "参考件数和占格无法同时满足，此金额为一张仅按硬线索求出的示例仓总价。" : estimate.layout ? "金额为估价盘面内全部藏品单价之和。其他摆法也可能满足线索。" : "尚未取得完整摆法。") : "估价以数量和已知锚点拟合线索。情景范围反映先验与线索约束下的价格变动。"}</p>` : "";
  const proofNotes = proof ? `${factsGrid([
    ["摆放变量",num(result.placements)],["模型约束",num(result.constraints)],
    ["构建模型",duration(result.build_seconds)],["求解总耗时",duration(result.total_seconds)]
  ])}<div class="endpoint-grid">${[["硬下界",result.lower],["硬上界",result.upper]].map(([label,end])=>
    factsGrid([[label,num(end.outer)],["端点状态",esc(endpointLabel(end))],["搜索分支",num(end.branches)]])).join("")}</div>` : "";
  $("solver-metrics").innerHTML = estimationNotes+proofNotes ||
    '<p class="muted">计算当前帧后可查看估价假设和求解状态。</p>';
  $("diagnostics").textContent = result ? JSON.stringify({...result,
    lower:{...result.lower,layout:result.lower.layout.length+" 件"},
    upper:{...result.upper,layout:result.upper.layout.length+" 件"}},null,2) : "暂无计算数据。";
}

function budget() {return +( $("budget").value || 2);}

function solverInput() {
  const {title,catalog,frames,settings,complete,demo,videoMatch} = replay;
  const archiveMatch = activeArchive && sourceKey(activeArchive.source)+"|"+activeArchive.source.match;
  return {title,catalog:catalog.map(({id,category,rarity,value,width,height,cells}) =>
    ({id,category,rarity,value,width,height,cells})),settings,complete,demo,videoMatch:archiveMatch || videoMatch,
    frames:frames.map(({id,time,phase,complete_board,marks,clues,yeSkill})=>({id,time,phase,complete_board,
      yeSkill:yeSkill?.active ? {active:true,character:yeSkill.character,currentRound:yeSkill.currentRound,
        rounds:(yeSkill.rounds || []).map(({skillRound,status,category,time})=>({skillRound,status,category,time}))} : undefined,
      marks:marks.map(visibleMark).map(({row,col,rarity,category,width,height,item_id,cells,outline,excluded_categories})=>
        ({row,col,rarity,category,width,height,item_id,cells,outline,excluded_categories})),
      clues:clues.map(({id,kind,where,metric,sample_metric,maximum,value,targets,possible_anchors,excluded_anchors,same_category,source,selection,revealed,reveal_count,enabled,text})=>
        ({id,kind,where,metric,sample_metric,maximum,value,targets,possible_anchors,excluded_anchors,same_category,selection,revealed,reveal_count,enabled,
          source:source && (same_category || source.character==="叶瞬光") ?
            {phase:source.phase,character:source.character,skillRound:source.skillRound,origin:source.origin,
              association:source.association?.method==="opening_board" ? source.association : undefined} :
            source?.origin==="manual_category_roster" ? {origin:source.origin} : undefined,
          text:kind==="note" ? text : undefined}))
    }))};
}

function renderSettlementForm() {
  const settlement = replay.settlement;
  $("settlement-value").value = Number.isFinite(settlement?.value) ? settlement.value : "";
  $("settlement-sample").checked = Boolean(settlement?.use_for_prior);
  $("settlement-sample").disabled = !activeArchive || Boolean(replay.demo);
  const error = activeArchive?.valuationSampleError;
  $("settlement-status").textContent = error ? error :
    activeArchive ? (settlement?.use_for_prior ? "本局已纳入富豪场样本，回看本局估价时会自动扣除。" :
      "加入样本需要完整的最后一帧，并为每件藏品绑定图鉴。") :
      "盲盒价值用于回放对照。归档后可采用已核对的完整盘面作为估价样本。";
}

async function recordSettlement() {
  const value = $("settlement-value").valueAsNumber;
  if (!Number.isSafeInteger(value) || value < 0) throw Error("请填写结算画面中的非负整数盲盒价值。");
  const record = replay, generation = epoch;
  const previous = replay.settlement;
  const frame = replay.frames.at(-1);
  const use_for_prior = !($("settlement-sample").disabled) && $("settlement-sample").checked;
  const settlement = {...previous,value,use_for_prior};
  if (use_for_prior) {
    settlement.frame_id = frame?.id;
    settlement.time = frame?.time;
    const check = await api("verify-settlement",{replay:{...solverInput(),settlement}});
    if (!check.verified) throw Error("尚未核对完整的结算盘面。");
  }
  if (record !== replay || generation !== epoch) return;
  replay.settlement = settlement;
  resetInspection();
  refreshInspection();
  if (activeArchive) {
    archiveDirty = true;
    try { await persistArchive(); }
    catch (error) {
      if (replay === record && replay.settlement === settlement) {
        replay.settlement = previous;
        resetInspection();
        refreshInspection();
      }
      throw error;
    }
  } else sessionClean = false;
  if (record !== replay) return;
  renderSettlementForm();
  renderReplay();
  notify(activeArchive ? "结算已保存到对局库。" : "已记录结算，点击「保存本机」可留存。");
}

async function solveIndices(indices) {
  if (solving) return;
  if (!replay.catalog.length) throw Error("请先载入或采集求解所用图鉴");
  const input = solverInput(), count = indices.length, generation = epoch;
  const mode = $("solve-proof").checked ? "proof" : "reference";
  const seconds = budget();
  solving = true;
  $("solve-all").disabled = $("solve-one").disabled = true;
  $("chart-mode").value = mode;
  try {
    for (const [n,index] of indices.entries()) {
      notify(`正在计算 ${n+1} / ${count}…`);
      const result = await api("solve",{replay:{...input,frames:input.frames.slice(0,index+1)},index,seconds,mode});
      if (generation !== epoch) return;
      const cached = results.get(index);
      results.set(index,mode === "reference" && cached && cached.lower.status !== "NOT_REQUESTED" ?
        {...cached,estimate:result.estimate} : result);
      if (activeArchive) archiveDirty=true;
      else sessionClean=false;
      let previous;
      for (const [,current] of [...results].sort(([a],[b])=>a-b)) {
        for (const [key,choose] of [["lower",Math.max],["upper",Math.min]]) {
          const end = current[key], earlier = previous?.[key].outer;
          if (end.outer == null || earlier == null) continue;
          const best = choose(end.outer,earlier);
          if (best !== end.outer) Object.assign(end,{independent_outer:end.outer,outer:best,bound_source:"earlier"});
        }
        if (current.lower.outer != null && current.upper.outer != null) previous = current;
      }
      renderReplay();
    }
    if (activeArchive && archiveDirty) await persistArchive();
    notify("计算完成。");
  } finally {
    solving = false;
    $("solve-all").disabled = $("solve-one").disabled = false;
  }
}

function optionList(list,current,empty) {
  const options = Array.isArray(list) ? Object.fromEntries(list.map(x=>[x,x])) : {...list};
  if (current && !(current in options)) options[current]=current;
  return (empty == null ? "" : `<option value="">${esc(empty)}</option>`) +
    Object.entries(options).map(([v,label]) => `<option value="${esc(v)}" ${v === current?"selected":""}>${esc(label)}</option>`).join("");
}

function openEditor(frame, index = -1, autoDraft = null) {
  frame.marks=frame.marks.map(visibleMark);
  review = {frame,index,autoDraft,tab:frame.clues.length || frame.ability ? "clues" : "marks",
    markIndex:0,view:"picture",activeClue:null};
  $("confirm-frame").textContent = autoDraft ? "保留校对结果" : "确认定帧";
  $("editor").hidden = false;
  $("delete-frame").hidden = index < 0;
  $("frame-label").value = frame.label || "";
  $("frame-time").value = frame.time || 0;
  $("raw-ocr").textContent = frame.raw || frame.ability?.rows?.join("\n") || "没有 OCR 文本。";
  const timing = frame.timing_ms;
  const timingText = timing ? `本机识别 ${num(timing.total)} ms（卡片 ${num(timing.cards)} ms，棋盘 ${num(timing.board)} ms）` : "";
  $("editor-note").textContent = [...(frame.warnings || []),timingText].filter(Boolean).join(" · ") || "校对后，确认的内容才会影响计算。";
  renderEditor();
  $("editor").scrollIntoView({block:"nearest",behavior:"smooth"});
}

const coordinate = (row,col) => `第 ${row} 行 · 第 ${col} 列`;
const targetKinds = new Set(["extreme","all","reveal"]);
const positionKey = ({row,col}) => row+","+col;

function reviewTargets(clue) {
  if (clue?.targetText !== undefined) return clue.targetText.split(/[;；]+/).map(value=>
    value.trim().split(/[,，]/).map(Number)).filter(pair=>pair.length===2 && pair.every(Number.isInteger) &&
    pair[0]>=1 && pair[0]<=replay.settings.rows && pair[1]>=1 && pair[1]<=replay.settings.cols);
  return clue?.targets || [];
}

function setReviewTargets(clue, positions) {
  clue.targets=[...new Map(positions.map(position=>[position.join(","),position])).values()]
    .sort(([r,c],[otherR,otherC])=>r-otherR || c-otherC);
  delete clue.targetText;
}

function markAt(marks,row,col) {
  return marks.find(m=>m.row===row && m.col===col) || marks.find(mark=>{
    const dr=row-mark.row, dc=col-mark.col;
    if (dr<0 || dc<0) return false;
    const bound=mark.item_id && replay.catalog.find(item=>item.id===mark.item_id);
    const cells=mark.cells || bound?.cells;
    return cells ? cells.some(([y,x])=>dr===y && dc===x) :
      dr<(mark.height||bound?.height||1) && dc<(mark.width||bound?.width||1);
  });
}

function reviewMarks(includeCurrent=true) {
  return combineReviewMarks(beforeReview(),includeCurrent ? review.frame : undefined);
}

function beforeReview() {
  return review.index<0 ? replay.frames.filter(f=>f.time<=+$("frame-time").value) : replay.frames.slice(0,review.index);
}
function hasKnownFootprint(mark) {
  return Boolean(mark.item_id || mark.cells?.length || (mark.width && mark.height));
}

function visibleMark(mark) {
  if (mark.outline!=="dashed") return mark;
  const {width,height,cells,...anchor}=mark;
  return anchor;
}

function mergeVisibleMarks(prior,delta) {
  const mark=visibleMark(delta);
  const fields=Object.fromEntries(Object.entries(mark).filter(([,v])=>v!=="" && v!=null));
  const combined={...prior,...fields};
  if (mark.item_id && prior?.item_id && mark.item_id!==prior.item_id && !mark.identity_source)
    delete combined.identity_source;
  if (prior?.excluded_categories && mark.excluded_categories)
    combined.excluded_categories=[...new Set([...prior.excluded_categories,...mark.excluded_categories])];
  if (combined.outline==="dashed" && hasKnownFootprint(combined)) delete combined.outline;
  return combined;
}

function combineReviewMarks(previous,frame) {
  const marks=new Map();
  for (const entry of frame ? [...previous,frame] : previous) {
    if (entry.phase==="settlement" && entry.complete_board===true) marks.clear();
    for (const raw of entry.marks || []) {
      if (!raw.row || !raw.col) continue;
      const key=positionKey(raw);
      marks.set(key,mergeVisibleMarks(marks.get(key),raw));
    }
  }
  return [...marks.values()];
}

const readingKinds=new Set(["count","cells","value","average","all"]);
const readoutPattern=kind=>kind==="average" ? /^\d+(?:\.\d{1,2})?$/ : /^\d+$/;
const revealAttributes={shape:"轮廓",rarity:"品质",category:"品类",identity:"藏品身份"};

function reviewDiagnostics(frame,marks=frame.marks || []) {
  const frameIssues=[];
  const markIssues=new Map();
  const byAnchor=new Map(marks.map(mark=>[positionKey(mark),mark]));
  function markIssue(key,label) {
    if (!markIssues.has(key)) markIssues.set(key,new Set());
    markIssues.get(key).add(label);
  }
  if (frame.ability && !frame.ability.rows?.length && !frame.clues.length &&
      (frame.ability.name==="线索窃取" || !frame.marks.length && frame.ability.boardTime==null)) {
    frameIssues.push("能力发动已识别，结果画面待补");
  }
  if (!frame.clues.length && frame.raw?.trim() && !frame.ability) frameIssues.push("已有 OCR 原文，尚未生成线索事件");
  if (!frame.clues.length && !frame.raw && frame.warnings?.some(warning=>/正文|卡片|恢复/.test(warning))) {
    frameIssues.push("线索正文未读出，可查看原图或 OCR 原文");
  }
  for (const mark of frame.marks || []) {
    const key=positionKey(mark), combined=byAnchor.get(key) || mark;
    if (mark.art_match?.matches?.length && !combined.item_id) {
      markIssue(key,mark.art_match.matches.length>1 ? "同图候选有多件，待按规格或价值区分" : "已有图像候选，待确认藏品身份");
    }
  }
  const reasons=frame.clues.map(clue=>{
    if (clue.parse_status==="unparsed") return ["正文待校对"];
    const issues=[];
    const measured=clue.kind==="extreme" && clue.sample_metric;
    if ((measured || readingKinds.has(clue.kind)) && !readoutPattern(clue.kind).test(String(clue.value ?? "").replace(/[,，]/g,""))) {
      issues.push(clue.kind==="all" ? "待核对全量揭示件数" : "待核对数值");
    }
    if (!targetKinds.has(clue.kind)) return issues;
    const targets=reviewTargets(clue);
    if (!targets.length && !measured && clue.maximum==null && !Array.isArray(clue.possible_anchors) && !Array.isArray(clue.excluded_anchors) &&
        !(clue.kind==="all" && Number(clue.value)===0 && clue.value!=="" && clue.value!=null)) {
      issues.push("待关联揭示位置");
    }
    if (measured && targets.length>1) issues.push("单件样本的目标超过一个");
    if (clue.reveal_count && targets.length && targets.length!==clue.reveal_count) {
      issues.push(`线索写明 ${clue.reveal_count} 件，目前关联 ${targets.length} 件`);
    }
    const fields=clue.revealed || (/完整信息/.test(clue.text || "") ? ["identity"] : []);
    for (const [row,col] of targets) {
      const key=row+","+col, mark=byAnchor.get(key);
      if (!mark && fields.length) {
        issues.push(`R${row} · C${col} 待补棋盘标记`);
        continue;
      }
      if (!mark || mark.item_id) continue;
      const known={shape:Boolean((mark.width && mark.height) || mark.cells?.length),
        rarity:Boolean(mark.rarity),category:Boolean(mark.category),identity:false};
      for (const field of fields.filter(field=>field in known && !known[field])) {
        const label="待确认"+revealAttributes[field];
        issues.push(`R${row} · C${col} ${label}`);
        markIssue(key,label);
      }
    }
    return issues;
  });
  const clueIssues=reasons.flat();
  const groups=[...markIssues].flatMap(([key,issues])=>{
    const at="R"+key.replace(",", " · C");
    return clueIssues.some(issue=>issue.startsWith(at+" ")) ? [] : [`${at} ${[...issues].join("、")}`];
  });
  const summary=[...new Set([...frameIssues,...clueIssues,...groups])];
  return {frameIssues,reasons,markIssues,summary};
}

const reviewIssueList=issues=>issues.length ? `<ul class="review-issue-list">${issues.map(issue=>`<li>${esc(issue)}</li>`).join("")}</ul>` : "";

function refreshEditorReviewStatus(diagnostics=reviewDiagnostics(review.frame,reviewMarks())) {
  const {frame}=review;
  const status=$("editor-review-status");
  status.innerHTML=tagList([
    tag(`线索事件 ${frame.clues.length}`),
    diagnostics.summary.length ? tag(`${diagnostics.summary.length} 项待核对`,"proof-wait") :
      tag(!frame.clues.length && frame.marks.length ? "棋盘观测" : "当前没有待核对项","proof-ok")
  ])+reviewIssueList(diagnostics.frameIssues);
  const selected=frame.marks[review.markIndex];
  if ($("mark-review-issues")) $("mark-review-issues").innerHTML=reviewIssueList(
    selected ? [...(diagnostics.markIssues.get(positionKey(selected)) || [])] : []);
  $("mark-editor").querySelectorAll("[data-mark]").forEach(button=>{
    const mark=frame.marks[+button.dataset.mark];
    const flagged=diagnostics.markIssues.has(positionKey(mark));
    button.classList.toggle("review-issue-mark",flagged);
    button.querySelector(".mark-review-badge").hidden=!flagged;
  });
  $("clue-editor").querySelectorAll("[data-clue]").forEach(card=>{
    const i=+card.dataset.clue;
    const issues=diagnostics.reasons[i];
    card.classList.toggle("review-issue-card",Boolean(issues.length));
    card.querySelector(".clue-review-check").innerHTML=issues.length ? reviewIssueList(issues) :
      tag(frame.clues[i].enabled===false ? "已识别 · 未采用" : "已识别","proof-ok");
  });
}

function renderReviewPicture() {
  const {frame,view,tab,markIndex,activeClue}=review;
  const {rows,cols}=replay.settings;
  const marks=reviewMarks();
  const clue=frame.clues[activeClue ?? -1];
  const targets=new Set(reviewTargets(clue).map(pair=>pair.join(",")));
  const flashes=new Set((frame.targetEvidence?.blink || []).map(positionKey));
  const flashCells=new Set((frame.targetEvidence?.unmatched || []).map(positionKey));
  const showMarks=review.showMarks!==false;
  const zoom=view!=="picture";
  const comparison=frame.targetEvidence?.comparison || [];
  const sample=comparison.find(entry=>entry.mode===view);
  const snapshot=imageData(sample?.image || frame.image);
  const layout=frame.boardLayout || {region:profile?.board?.region,reference:profile?.reference};
  const hasPictureBoard=snapshot && !frame.ability && layout.region?.length===4 && layout.reference?.length===2;
  const abstract=zoom && !hasPictureBoard && !sample;
  const overlay=hasPictureBoard || abstract || sample;
  const [x,y,w,h]=hasPictureBoard && !sample ? layout.region : [0,0,cols,rows];
  const [rw,rh]=hasPictureBoard && !sample ? layout.reference : [cols,rows];
  const pane=$("editor-picture-wrap");
  pane.classList.toggle("zoom",zoom);
  pane.classList.toggle("empty",!snapshot && !zoom);
  pane.style.aspectRatio=zoom ? w+"/"+h : "";
  const fit=zoom ? `width:${rw/w*100}%;height:${rh/h*100}%;left:${-x/w*100}%;top:${-y/h*100}%` : "";
  const box=zoom ? "inset:0" : `left:${x/rw*100}%;top:${y/rh*100}%;width:${w/rw*100}%;height:${h/rh*100}%`;
  const valid=mark=>mark && Number.isInteger(mark.row) && Number.isInteger(mark.col) &&
    mark.row>=1 && mark.row<=rows && mark.col>=1 && mark.col<=cols;
  const extent=mark=>`left:${(mark.col-1)/cols*100}%;top:${(mark.row-1)/rows*100}%;width:${Math.min(mark.width||1,cols-mark.col+1)/cols*100}%;height:${Math.min(mark.height||1,rows-mark.row+1)/rows*100}%`;
  const atAnchor=key=>{
    const [row,col]=key.split(",").map(Number);
    return marks.find(mark=>positionKey(mark)===key) || {row,col};
  };
  const point=review.position?.every(Number.isInteger) ? {row:review.position[0],col:review.position[1]} : null;
  const focus=tab==="marks" && frame.marks[markIndex] ||
    point && (markAt(marks,point.row,point.col) || point);
  const focal=showMarks && valid(focus) ? extent(focus) : "";
  const highlight=(positions,type,whole=true)=>[...positions].map(key=>{
    if (whole) return atAnchor(key);
    const [row,col]=key.split(",").map(Number);
    return {row,col};
  }).filter(valid)
    .map(mark=>`<span class="editor-highlight ${type}" style="${extent(mark)}" aria-hidden="true"></span>`).join("");
  const grid=overlay ? `<div class="editor-overlay ${abstract?"abstract":""}" style="${box};grid-template:repeat(${rows},minmax(0,1fr)) / repeat(${cols},minmax(0,1fr))">
    ${Array.from({length:rows*cols},(_,i)=>{
      const row=Math.floor(i/cols)+1,col=i%cols+1,key=row+","+col;
      const mark=markAt(marks,row,col);
      return `<button type="button" class="grid-cell" data-review-cell="${key}" aria-label="${coordinate(row,col)}" title="${coordinate(row,col)}${mark?.category ? " · "+esc(mark.category) : ""}"></button>`;
    }).join("")}
    ${(showMarks || abstract ? marks.filter(valid) : []).map(mark=>{
      const rarity=rarities.includes(mark.rarity) ? mark.rarity.toLowerCase() : "";
      return `<span class="piece ${rarity} ${hasKnownFootprint(mark)?"":"partial"}" style="${extent(mark)}">${abstract?categoryIcon(mark.category,true):""}</span>`;
    }).join("")}
    ${focal ? `<span class="editor-board-mask" style="${focal}" aria-hidden="true"></span>` : ""}
    ${showMarks ? highlight(flashes,"suggested")+highlight(flashCells,"suggested",false)+highlight(targets,"targeted") : ""}
    ${focal ? `<span class="editor-highlight focused ${targets.has(positionKey(focus))?"confirmed-focus":""}" style="${focal}" aria-hidden="true"></span>` : ""}
  </div>` : "";
  pane.innerHTML=(snapshot && !abstract ?
    `<img class="evidence-image" src="${snapshot}" alt="待校对的定帧原图" style="${fit}">` :
    !zoom ? '<p class="muted">此帧无原图，可切到棋盘选格。</p>' : "")+grid;
  pane.querySelectorAll("[data-review-cell]").forEach(button=>button.onclick=()=>{
    const at=button.dataset.reviewCell.split(",").map(Number);
    review.position=at;
    if (tab==="clues" && targetKinds.has(clue?.kind)) {
      const mark=markAt(reviewMarks(),...at);
      const anchor=mark ? [mark.row,mark.col] : at;
      const positions=reviewTargets(clue);
      setReviewTargets(clue,positions.some(pair=>String(pair)===String(anchor)) ?
        positions.filter(pair=>String(pair)!==String(anchor)) : [...positions,anchor]);
    } else if (tab==="marks") {
      const mark=markAt(frame.marks,...at);
      selectReviewMark(mark ? frame.marks.indexOf(mark) : -1);
    }
    renderEditor();
    pane.querySelector(`[data-review-cell="${at.join(",")}"]`)?.focus({preventScroll:true});
  });
  $("editor-picture").setAttribute("aria-pressed",String(!zoom));
  $("editor-zoom").setAttribute("aria-pressed",String(view==="zoom"));
  $("editor-mark-overlay").hidden=!overlay;
  $("editor-mark-overlay").setAttribute("aria-pressed",String(showMarks));
  for (const mode of ["bright","dim"]) {
    const button=$("editor-"+mode);
    const proof=comparison.find(entry=>entry.mode===mode);
    button.hidden=!proof;
    button.title=proof?timeText(proof.time):"";
    button.setAttribute("aria-pressed",String(view===mode));
  }
  $("editor-board-status").innerHTML=review.position ? tag(coordinate(...review.position)) : "";
  if (sample) $("editor-board-status").insertAdjacentHTML("beforeend",tag(timeText(sample.time)));
  if (tab==="clues" && targetKinds.has(clue?.kind)) {
    $("editor-board-status").append("点击格子添加或取消目标。已识别轮廓会取左上格。");
  } else {
    $("editor-board-status").append(tab==="marks" ? "点击轮廓选中标记，或先选空格再添加标记。" :
      frame.ability ? "角色能力结果" : "选中一条位置线索后可点棋盘关联。");
  }
  if (showMarks && (flashes.size || flashCells.size)) {
    $("editor-board-status").insertAdjacentHTML("beforeend",tag("青框 · 闪烁候选","flash-chip"));
  }
  if (showMarks && targets.size) $("editor-board-status").insertAdjacentHTML("beforeend",tag("紫框 · 已关联","target-chip"));
}

function selectReviewMark(index, showPicker=false) {
  if (index!==review.markIndex) {
    review.pickerPrice="";
    review.pickerLimit=12;
  }
  review.markIndex=index;
  if (showPicker) review.pickerOpen=true;
}

function openMarkPicker(row,col) {
  const current=markAt(review.frame.marks,row,col);
  const earlier=markAt(reviewMarks(false),row,col);
  const anchor=current || earlier || {row,col};
  const index=current ? review.frame.marks.indexOf(current) :
    review.frame.marks.push({row:anchor.row,col:anchor.col})-1;
  review.tab="marks";
  review.position=[anchor.row,anchor.col];
  selectReviewMark(index,true);
  renderEditor();
}

function itemFootprint(item) {
  if (Array.isArray(item.cells)) return item.cells;
  const width=Number(item.width),height=Number(item.height);
  if (!Number.isInteger(width) || !Number.isInteger(height) || width<1 || width>12 || height<1 || height>10) return [];
  return Array.from({length:width*height},(_,i)=>[Math.floor(i/width),i%width]);
}

const footprintKey = cells => [...new Set(cells.map(String))].sort().join(";");
function iconKey(item) {
  return item.icon_key || item.id?.match(/^scan-([a-f\d]{16})(?:-|$)/i)?.[1] || item.icon || "";
}

function catalogAttributes(item) {
  const cells=itemFootprint(item);
  if (!cells.length || cells.length>120 || !cells.every(pair=>Array.isArray(pair) && pair.length===2 &&
      pair.every(Number.isInteger) && pair[0]>=0 && pair[0]<10 && pair[1]>=0 && pair[1]<12)) return null;
  const width=Math.max(...cells.map(pair=>pair[1]))+1;
  const height=Math.max(...cells.map(pair=>pair[0]))+1;
  return {...item,cells,width,height,area:cells.length,value:Number(item.value)};
}

function fitsPickerScope(item, scope, settings) {
  const {row,col}=scope;
  if (!Number.isInteger(row) || !Number.isInteger(col) || row<1 || col<1 ||
      row+item.height-1>settings.rows || col+item.width-1>settings.cols) return false;
  if (["rarity","category","width","height"].some(key=>scope[key] && scope[key]!==item[key])) return false;
  if (scope.excluded_categories?.includes(item.category)) return false;
  if (scope.cells?.length && footprintKey(scope.cells)!==footprintKey(item.cells)) return false;
  const keys={ids:"id",categories:"category",rarities:"rarity",areas:"area",values:"value",widths:"width",heights:"height"};
  const exclusions=Object.entries(settings.exclude || {});
  return !exclusions.length || !exclusions.every(([key,values])=>values.includes(item[keys[key]]));
}

function occupiedByNeighbors(marks,catalog,settings) {
  const occupied=new Set(marks.map(positionKey));
  for (const mark of marks) {
    let shapes=[];
    if (mark.cells?.length) shapes=[mark.cells];
    else if (mark.item_id) shapes=catalog.filter(item=>item.id===mark.item_id).map(item=>item.cells);
    else if (mark.width && mark.height)
      shapes=catalog.filter(item=>fitsPickerScope(item,mark,settings)).map(item=>item.cells);
    // A known bounding box may contain holes. Only block cells filled by every remaining shape.
    for (const [dy,dx] of shapes[0] || []) {
      if (shapes.every(shape=>shape.some(([r,c])=>r===dy && c===dx))) occupied.add([mark.row+dy,mark.col+dx].join(","));
    }
  }
  return occupied;
}

function pickerBinding(mark, earlier) {
  const id=mark.item_id || earlier?.item_id;
  const item=id && replay.catalog.find(item=>item.id===id);
  if (!id) return tag("身份待确认");
  if (!item) return tag("图鉴缺少当前条目","proof-wait");
  return tag(mark.item_id ? "已选藏品" : "沿用此前确认","proof-ok")+
    categoryTag(item.category)+rarityBadge(item.rarity)+tag(num(Number(item.value)));
}

async function cropItemArt(frame, mark) {
  const layout=frame.boardLayout || {region:profile.board.region,reference:profile.reference};
  const image=new Image();
  image.src=imageData(frame.image);
  await image.decode();
  const [x,y,w,h]=layout.region;
  const [rw,rh]=layout.reference;
  const [rows,cols]=layout.grid || profile.board.grid;
  const cellW=w/cols,cellH=h/rows;
  const width=cellW*mark.width,height=cellH*mark.height;
  const canvas=document.createElement("canvas");
  const scale=Math.min(1,512/Math.max(width,height));
  canvas.width=Math.round(width*scale);
  canvas.height=Math.round(height*scale);
  canvas.getContext("2d").drawImage(image,(x+(mark.col-1)*cellW)/rw*image.width,
    (y+(mark.row-1)*cellH)/rh*image.height,width/rw*image.width,height/rh*image.height,0,0,canvas.width,canvas.height);
  return canvas.toDataURL("image/png");
}

async function matchPickerArt(state, mark, candidates, key) {
  const controller=new AbortController();
  state.artRequest?.abort();
  Object.assign(state,{artKey:key,artRequest:controller,artResult:null});
  try {
    const patch=await cropItemArt(state.frame,mark);
    if (controller.signal.aborted) return;
    const result=await api("art-match",{image:patch,candidates},controller.signal);
    if (review===state && state.artKey===key) {
      state.artResult={...result,patch};
      renderMarkPicker(state.frame.marks[state.markIndex]);
    }
  } catch (error) {
    if (!controller.signal.aborted && review===state && state.artKey===key) {
      state.artResult={status:"unavailable",message:error.message,matches:[]};
      renderMarkPicker(state.frame.marks[state.markIndex]);
    }
  }
}

const artCandidates=items=>items.filter(item=>item.icon && /^[A-Za-z0-9+/=]+$/.test(item.icon))
  .map(({id,icon,icon_key})=>({id,icon,icon_key}));

function cancelCellArt() {
  if (!cellArt) return;
  clearTimeout(cellArt.timer);
  cellArt.controller.abort();
  cellArt=undefined;
}

function inspectedArtMark(frame) {
  const layout=frame.boardLayout;
  const {rows,cols}=replay.settings;
  if (layout?.grid?.[0]!==rows || layout.grid[1]!==cols || layout.reference?.length!==2 ||
      layout.region?.length!==4 || ![...layout.reference,...layout.region].every(Number.isFinite)) return;
  const [x,y,w,h]=layout.region, [rw,rh]=layout.reference;
  if (x<0 || y<0 || w<=0 || h<=0 || x+w>rw || y+h>rh) return;
  const marks=compositeMarks(), mark=markAt(marks,...selectedCell);
  if (!mark) return;
  const identifiedHere=frame.clues.some(clue=>clue.enabled!==false && clue.revealed?.includes("identity") &&
    reviewTargets(clue).some(([r,c])=>r===mark.row && c===mark.col));
  if (frame.phase!=="settlement" && !identifiedHere) return;
  const bound=mark.item_id && replay.catalog.find(item=>item.id===mark.item_id);
  const cells=mark.cells || bound?.cells;
  const width=mark.width || bound?.width || (cells?.length && Math.max(...cells.map(p=>p[1]))+1);
  const height=mark.height || bound?.height || (cells?.length && Math.max(...cells.map(p=>p[0]))+1);
  if (![mark.row,mark.col,width,height].every(n=>Number.isInteger(n) && n>=1) ||
      mark.row+height-1>rows || mark.col+width-1>cols || (cells && cells.length!==width*height)) return;
  if (marks.some(m=>m!==mark && m.row>=mark.row && m.row<mark.row+height &&
      m.col>=mark.col && m.col<mark.col+width)) return;
  const cropW=w*width/cols, cropH=h*height/rows;
  if (Math.min(cropW,cropH)*Math.min(1,512/Math.max(cropW,cropH))<18) return;
  return {...mark,width,height};
}

function inspectionArtScores(data,items) {
  const frame=replay.frames[selected];
  if (!selectedCell || !frame?.image || frame.ability || draftPreview || captureMode!=="image" || frame.image!==frameImage) {
    cancelCellArt();
    return;
  }
  const observed=markAt(compositeMarks(),...selectedCell);
  if (observed?.item_id || observed?.art_match?.matches?.length) {
    cancelCellArt();
    return new Map((observed.art_match?.matches || []).map(match=>[match.id,match.score]));
  }
  if (cellArt?.frame===frame && cellArt.cell===selectedCell && cellArt.proven===data.proven &&
      cellArt.unresolved===data.unresolved) return cellArt.scores;
  const mark=inspectedArtMark(frame);
  const pool=mark && [...data.proven,...data.unresolved].filter(item=>items.get(item.id)?.icon &&
    (!mark.item_id || item.id===mark.item_id) && fitsPickerScope(item,mark,replay.settings));
  if (!pool?.length || pool.length>500) {cancelCellArt();return;}
  const key=JSON.stringify([selected,mark.row,mark.col,mark.width,mark.height,pool.map(item=>item.id).sort()]);
  const binding={frame,cell:selectedCell,proven:data.proven,unresolved:data.unresolved};
  if (cellArt?.key===key) {Object.assign(cellArt,binding);return cellArt.scores;}
  cancelCellArt();
  const state=cellArt={...binding,key,controller:new AbortController(),scores:cellArtCache.get(key)};
  if (state.scores) return state.scores;
  state.timer=setTimeout(async()=>{
    try {
      const candidates=artCandidates(pool.map(item=>items.get(item.id)));
      if (!candidates.length) return;
      const image=await cropItemArt(frame,mark);
      if (state.controller.signal.aborted) return;
      const result=await api("art-match",{image,candidates},state.controller.signal);
      if (cellArt!==state || frame!==replay.frames[selected] || frame.image!==frameImage || draftPreview || jointMode) return;
      state.scores=new Map(result.matches.map(match=>[match.id,match.score]));
      if (cellArtCache.size>=36) cellArtCache.delete(cellArtCache.keys().next().value);
      cellArtCache.set(key,state.scores);
      renderCell();
    } catch {
      // Icon matching is advisory; all hard-constraint results stay visible.
    }
  },180);
}

async function observeFrameArt(frame, signal) {
  if (frame.ability || !frame.boardLayout || !frame.clues.some(clue=>clue.revealed?.includes("identity"))) return;
  const known=replay.catalog.map(catalogAttributes).filter(Boolean);
  const evidence=frame.targetEvidence;
  const suggested=new Set([...(evidence?.blink || []),...(evidence?.changed || [])].map(positionKey));
  const marks=frame.marks.filter(mark=>mark.rarity && mark.width && mark.height);
  const nearby=marks.filter(mark=>suggested.has(positionKey(mark)));
  for (const mark of nearby.length ? nearby : marks) {
    const candidates=artCandidates(known.filter(item=>fitsPickerScope(item,mark,replay.settings)));
    if (!candidates.length || candidates.length>500) continue;
    try {
      const image=await cropItemArt(frame,mark);
      const visual=await api("art-match",{image,candidates},signal);
      if (visual.matches.length) mark.art_match=visual;
    } catch (error) {
      if (signal?.aborted) throw error;
      frame.warnings=[...new Set([...(frame.warnings || []),"藏品图比较失败，可在校对面板重试。"])];
    }
  }
}

function renderMarkPicker(mark) {
  const panel=$("mark-picker");
  if (!panel || !mark) return;
  const earlier=reviewMarks(false).find(other=>positionKey(other)===positionKey(mark));
  const marks=reviewMarks(), keyHere=positionKey(mark);
  const merged=marks.find(other=>positionKey(other)===keyHere) || mark;
  const inherited=earlier?.item_id;
  $("mark-picker-binding").innerHTML=pickerBinding(mark,earlier);
  $("clear-mark-item").hidden=!mark.item_id;
  panel.hidden=!review.pickerOpen;
  if (!review.pickerOpen || review.tab!=="marks") return;
  const catalog=replay.catalog.map(catalogAttributes).filter(Boolean);
  const variants=new Map();
  for (const item of catalog) {
    const key=iconKey(item);
    if (!key) continue;
    if (!variants.has(key)) variants.set(key,new Set());
    variants.get(key).add(JSON.stringify([footprintKey(item.cells),item.value]));
  }
  const occupied=occupiedByNeighbors(marks.filter(other=>positionKey(other)!==keyHere),catalog,replay.settings);
  const {allowed,excluded}=categoryRevealsAt(merged,[...beforeReview(),review.frame]);
  const within=catalog.filter(item=>(!inherited || inherited===item.id) && fitsPickerScope(item,merged,replay.settings) &&
    !excluded.has(item.category) && allowed.every(group=>group.includes(item.category)) &&
    item.cells.every(([dy,dx])=>!occupied.has([merged.row+dy,merged.col+dx].join(","))));
  const visual=artCandidates(within);
  const available=!review.frame.ability && imageData(review.frame.image) &&
    Number.isInteger(merged.width) && Number.isInteger(merged.height) && visual.length>0 && visual.length<=500 &&
    (review.frame.boardLayout?.region || profile?.board?.region);
  const key=available ? JSON.stringify([positionKey(mark),merged.width,merged.height,visual.map(item=>item.id)]) : "";
  if (available && review.artKey!==key) matchPickerArt(review,merged,visual,key);
  const art=key && review.artKey===key ? review.artResult : null;
  const scores=new Map((art?.matches || []).map(match=>[match.id,match.score]));
  const message=art?.status==="matched" ? "找到相似图像候选" : art?.status==="ambiguous" ?
    "有多个图像候选，请核对占格或价值" : art?.status==="weak" ?
    "图像特征不足，保留属性筛选的候选" : art?.status==="unavailable" ?
    "本帧图像未能比较，仍可按属性选择" : available ? "正在比较藏品图…" :
    "有藏品图和已知轮廓时可比较图像";
  $("mark-picker-art").innerHTML=(imageData(art?.patch) ?
    `<img src="${imageData(art.patch)}" alt="盘面藏品图裁剪">` : "")+
    `<span>${esc(message)}</span>`;
  const price=String(review.pickerPrice || "").replace(/[,，\s]/g,"");
  const possible=within.filter(item=>!price || /^\d+$/.test(price) && Number(price)===item.value)
    .sort((a,b)=>(scores.get(b.id)||0)-(scores.get(a.id)||0));
  const limit=review.pickerLimit || 12;
  const selectedItem=catalog.find(item=>item.id===(mark.item_id || inherited));
  const invalid=selectedItem && !within.some(item=>item.id===selectedItem.id);
  const tags=[tag(`R${mark.row ?? "?"} · C${mark.col ?? "?"}`),merged.category?categoryTag(merged.category):"",
    merged.rarity ? rarityBadge(merged.rarity) : "",
    merged.width && merged.height ? tag(`${merged.width}×${merged.height}`) : ""];
  $("mark-picker-scope").innerHTML=tagList(tags)+
    `<p class="muted">${possible.length} / ${within.length} 件符合范围${inherited?" · 身份在较早的时间轴定帧确认":""}</p>
    ${invalid?'<p class="muted">当前绑定与筛选范围冲突，请校对格子属性或取消绑定。</p>':""}`;
  $("mark-picker-list").innerHTML=possible.length ? possible.slice(0,limit).map((item,index)=>{
    const same=(variants.get(iconKey(item))?.size || 0)>1;
    const picked=item.id===(mark.item_id || inherited);
    const action=`<button data-pick-item="${index}" aria-pressed="${picked}" title="${esc(item.id)}"
      aria-label="${picked?"当前藏品":"选用"} ${esc(item.category)} ${item.width}×${item.height} ${num(item.value)}"
      ${inherited ? "disabled" : ""}>${picked?"当前藏品":"选择"}</button>`;
    const status=scores.has(item.id) ? (art.status==="ambiguous" ? "图像候选 · 待区分" : "图像候选") :
      same ? "同图 · 多条目" : "";
    return itemCard(item,status,action);
  }).join("") : '<p class="muted">当前范围内没有图鉴藏品。可核对标记的品类、品质、轮廓或价值筛选。</p>';
  panel.querySelectorAll("[data-pick-item]").forEach(button=>button.onclick=()=>{
    const id=possible[+button.dataset.pickItem].id;
    if (mark.item_id!==id) delete mark.identity_source;
    mark.item_id=id;
    renderMarkPicker(mark);
    refreshEditorReviewStatus();
  });
  const more=$("more-mark-items");
  more.hidden=possible.length<=limit;
  more.textContent=`更多候选（${Math.max(0,possible.length-limit)}）`;
  more.onclick=()=>{review.pickerLimit=limit+12;renderMarkPicker(mark);};
}

function renderEditor() {
  const {frame,tab,markIndex}=review;
  const occupied=frame.clues.find(entry=>entry.source?.origin==="settlement_grid");
  $("board-occupied-choice").hidden=!Number.isInteger(frame.detectedOccupied);
  $("board-occupied-use").checked=Boolean(occupied && occupied.enabled!==false);
  if (Number.isInteger(frame.detectedOccupied))
    $("board-occupied-label").textContent="采用结算棋盘总占格 "+num(occupied?.value ?? frame.detectedOccupied)+" 格";
  $("editor-clues-tab").textContent=frame.clues.length ? `线索事件 ${frame.clues.length}` : "线索事件";
  $("editor-marks-tab").textContent=`棋盘标记 ${frame.marks.length}`;
  $("editor-clues-tab").setAttribute("aria-pressed",String(tab==="clues"));
  $("editor-marks-tab").setAttribute("aria-pressed",String(tab==="marks"));
  $("mark-editor").hidden=$("add-mark").hidden=tab!=="marks";
  $("clue-editor").hidden=$("add-clue").hidden=tab!=="clues";
  const mark=frame.marks[markIndex];
  $("mark-editor").innerHTML=mark ? `<div class="mark-options">${frame.marks.map((item,i)=>
    `<button data-mark="${i}" aria-pressed="${i===markIndex}" title="${esc(coordinate(item.row,item.col))}">
      <span>R${esc(item.row)} · C${esc(item.col)}</span>${rarityBadge(item.rarity)}${categoryIcon(item.category,true)}
      <span class="mark-review-badge tag proof-wait" hidden>待核对</span></button>`).join("")}</div>
    <div class="editor-form">
      ${[["row","行"],["col","列"],["width","轮廓宽"],["height","轮廓高"]].map(([key,label])=>
        `<label>${label}<input type="number" min="1" value="${esc(mark[key])}" data-key="${key}"></label>`).join("")}
      <label>品质<select data-key="rarity">${optionList(rarities,mark.rarity,"未知")}</select></label>
      <label>品类<select data-key="category">${optionList(categories,mark.category,"未知")}</select></label>
    </div><div id="mark-review-issues"></div><div class="actions">${mark.width>0 && mark.height>0 && mark.width<=replay.settings.cols && mark.height<=replay.settings.rows ?
      miniatureShape({cells:Array.from({length:mark.width*mark.height},(_,i)=>[Math.floor(i/mark.width),i%mark.width])}) : tag("轮廓未知")}
    ${mark.glyph?`<button data-teach>学习品类图标</button>`:""}<button data-delete>删除标记</button></div>` :
    '<p class="muted">本帧暂无棋盘标记。可点击画面中的格子，再添加标记。</p>';
  if (mark) $("mark-editor").insertAdjacentHTML("beforeend",`
    <section class="mark-picker" aria-label="图鉴候选">
      <div class="subhead mark-picker-head"><h3>藏品身份</h3><div class="actions" id="mark-picker-binding"></div>
        <div class="actions"><button id="toggle-mark-picker" aria-expanded="${Boolean(review.pickerOpen)}" aria-controls="mark-picker">${review.pickerOpen?"收起候选":"从图鉴选择"}</button>
        <button id="clear-mark-item" ${mark.item_id?"":"hidden"}>取消绑定</button></div></div>
      <div id="mark-picker" hidden>
        <div class="mark-picker-tools"><div id="mark-picker-scope"></div><label>按价值筛选
          <input id="mark-picker-price" type="text" inputmode="numeric" placeholder="精确价值" value="${esc(review.pickerPrice)}"></label></div>
        <div id="mark-picker-art" class="mark-picker-art" aria-live="polite"></div>
        <div id="mark-picker-list" class="item-grid"></div><button id="more-mark-items" hidden></button>
      </div>
    </section>`);
  $("mark-editor").querySelectorAll("[data-mark]").forEach(button=>button.onclick=()=>{
    selectReviewMark(+button.dataset.mark);
    const current=frame.marks[review.markIndex];
    review.position=[current.row,current.col];
    renderEditor();
  });
  $("mark-editor").querySelectorAll("[data-key]").forEach(input => input.addEventListener("input",() => {
    const key = input.dataset.key;
    mark[key] = input.type === "number" ? input.value === "" ? undefined : +input.value : input.value;
    if ((key==="width" || key==="height") && mark.width && mark.height && mark.outline==="dashed") delete mark.outline;
    if (key==="row" || key==="col") review.position=[mark.row,mark.col];
    renderReviewPicture();
    renderMarkPicker(mark);
    refreshEditorReviewStatus();
  }));
  const remove=$("mark-editor").querySelector("[data-delete]");
  if (remove) remove.onclick=()=>{
    frame.marks.splice(markIndex,1);
    selectReviewMark(Math.max(0,Math.min(markIndex,frame.marks.length-1)));
    renderEditor();
  };
  const teach=$("mark-editor").querySelector("[data-teach]");
  if (teach) teach.onclick=()=>{
    if (!mark.category) return notify("请先选择品类。",true);
    addGlyph(mark.category,mark.glyph);notify("已保存 "+mark.category+" 的图标模板。");
  };
  if (mark) {
    $("toggle-mark-picker").onclick=()=>{review.pickerOpen=!review.pickerOpen;renderEditor();};
    $("clear-mark-item").onclick=()=>{delete mark.item_id;delete mark.identity_source;renderMarkPicker(mark);refreshEditorReviewStatus();};
    $("mark-picker-price").oninput=event=>{
      review.pickerPrice=event.target.value;
      review.pickerLimit=12;
      renderMarkPicker(mark);
    };
    renderMarkPicker(mark);
  }
  renderClueEditor();
  renderReviewPicture();
  refreshEditorReviewStatus();
}

function renderClueEditor() {
  const {frame,activeClue}=review;
  const evidence=frame.targetEvidence;
  const validMark=mark=>Number.isInteger(mark.row) && Number.isInteger(mark.col) &&
    mark.row>=1 && mark.row<=replay.settings.rows && mark.col>=1 && mark.col<=replay.settings.cols;
  const flashes=(evidence?.blink || []).filter(validMark), changed=(evidence?.changed || []).filter(validMark);
  const ability=frame.ability ? `<div class="clue-row"><h3>${inlineClue(frame.ability.name)}</h3>${
    frame.ability.rows?.length ? frame.ability.rows.map(row=>`<p class="muted">${inlineClue(row)}</p>`).join("") :
      frame.ability.name!=="线索窃取" && frame.ability.boardTime!=null ?
        `<p class="muted">棋盘证据见 ${timeText(frame.ability.boardTime)} 的观察帧。</p>` :
      frame.ability.name!=="线索窃取" && frame.marks.length ?
        '<p class="muted">此能力记录棋盘标记，无线索卡片正文。</p>' :
        '<p class="muted">能力结果待校对。</p>'}</div>` : "";
  $("clue-editor").innerHTML = frame.clues.map((c,i) => {
    const category=c.where?.categories?.[0], rarity=c.where?.rarities?.[0], area=c.where?.areas?.[0];
    const measured=c.kind==="extreme" && Boolean(c.sample_metric);
    const hasValue=measured || ["count","cells","value","average","all"].includes(c.kind);
    const targets=targetKinds.has(c.kind) && c.maximum==null;
    const positions=reviewTargets(c);
    const taken=new Set(positions.map(String));
    const flashKeys=new Set(flashes.map(positionKey));
    const preliminary=[...flashes,...changed.filter(mark=>!flashKeys.has(positionKey(mark)))];
    const suggested=preliminary.filter(mark=>!taken.has(positionKey(mark)));
    const selecting=activeClue===i;
    const picks=positions.map(([r,col])=>`<button class="target-chip" data-drop-target="${r},${col}"
      aria-label="取消目标 ${coordinate(r,col)}">R${r} · C${col} ×</button>`).join("");
    const identifications=(c.revealed?.includes("identity") || /完整信息/.test(c.text || "")) ? positions.map(([r,col])=>
      `<button class="target-chip" data-identity-at="${r},${col}">核对 R${r} · C${col} 的藏品</button>`).join("") : "";
    const hints=suggested.map(mark=>{
      const flash=flashKeys.has(positionKey(mark)), type=flash?"闪烁":"盘面变化";
      const detail=flash ? ` · 亮度差 ${num(mark.amplitude)} · ${num(mark.reversals)} 次反转` : "";
      return `<button class="target-chip ${flash?"flash-chip":""}" data-target-suggestion="${positionKey(mark)}"
        title="${type} · ${coordinate(mark.row,mark.col)}${detail}" aria-label="采用${type}建议 ${coordinate(mark.row,mark.col)}">
        ${type} R${mark.row} · C${mark.col}</button>`;
    }).join("");
    return `<article class="clue-row" data-clue="${i}">
      <div class="editor-clue-head"><h3>${inlineClue(clueTitle(c))}</h3>
      <div class="actions"><label><input type="checkbox" data-key="enabled" ${c.enabled!==false?"checked":""}>采用</label>
        <button data-remove aria-label="删除这条线索">删除</button></div></div>
      <div class="clue-review-check"></div>
      <div class="editor-form"><label>线索类型<select data-key="kind">${optionList(kinds,c.kind)}</select></label>
        ${c.kind!=="note"?`<label>品类<select data-key="category">${optionList(categories,category,"不限")}</select></label>
        <label>品质<select data-key="rarity">${optionList(rarities,rarity,"不限")}</select></label>
        <label>占格数<input type="number" min="1" placeholder="不限" value="${esc(area)}" data-key="area"></label>`:""}
        ${hasValue?`<label>${measured ? (c.sample_metric==="value" ? "样本价值" : "样本占格数") : "线索读数"}<input placeholder="填入读数" inputmode="decimal" value="${esc(c.value)}" data-key="value"></label>`:""}
        ${c.kind==="average" ? `<label>均价单位<select data-key="average-unit">${optionList({per_item:"每件",per_cell:"每格"},c.metric==="per_cell" ? "per_cell" : "per_item")}</select></label>` : ""}
        ${c.kind==="extreme"?`<label>极值指标<select data-key="metric">${optionList({area:"占格最多",rarity:"品质最高",value:"价值最高"},c.metric||"area")}</select></label>`:""}
        ${c.kind==="extreme" && c.maximum!=null ? `<label>正文给定的最高值${c.metric==="rarity"
          ? `<select data-key="maximum">${optionList(rarities,c.maximum)}</select>`
          : `<input type="number" min="0" data-key="maximum" value="${esc(c.maximum)}">`}</label>` : ""}
        <label class="editor-wide">线索原文<input value="${esc(c.text)}" placeholder="原文或备注" data-key="text"></label>
      </div>
      ${targets?`<div class="clue-targets">
        <div class="actions"><button data-pick-target aria-pressed="${selecting}">${selecting?"正在棋盘选格":"在棋盘选格"}</button>
          ${c.kind==="all"?'<button data-count>按已揭示标记计数</button>':""}
          ${picks || (Array.isArray(c.excluded_anchors) || Array.isArray(c.possible_anchors) ? clueDisplay(c) : tag("尚未关联"))}${identifications}</div>
        ${hints?`<div class="actions">${hints}</div>`:""}
        <details ${c.targetText!==undefined?"open":""}><summary>编辑坐标</summary>
          <input aria-label="目标坐标" data-key="targetText" placeholder="行,列; 行,列" value="${esc(c.targetText ?? positions.map(pair=>pair.join(",")).join("; "))}"></details>
      </div>` : ""}
      ${c.kind==="note" && !frame.ability && /显示|揭示/.test(c.text||"")?
        '<button data-convert>关联这条线索的位置</button>':""}
    </article>`;
  }).join("") || (ability ? "" : '<p class="muted">本帧未添加线索事件。</p>');
  if (ability) $("clue-editor").insertAdjacentHTML("afterbegin",ability);
  if (!ability && !frame.clues.length && frame.marks.length && !frame.raw) {
    $("clue-editor").innerHTML='<p class="muted">此帧记录棋盘标记，无线索卡片正文。</p>';
  }
  if ((flashes.length || changed.length) && frame.clues.length>1) {
    $("clue-editor").insertAdjacentHTML("afterbegin",'<p class="muted">本帧有多条线索。棋盘证据来自同一画面，请分别核对归属。</p>');
  }
  $("clue-editor").querySelectorAll("[data-clue]").forEach(div => {
    const index=+div.dataset.clue;
    const clue=frame.clues[index];
    div.querySelectorAll("[data-key]").forEach(input=>input.addEventListener("input",() => {
      const k=input.dataset.key,v=input.value;
      const field={category:"categories",rarity:"rarities",area:"areas"}[k];
      if(field) {
        clue.where ||= {};
        if(v) clue.where[field]=[k==="area"?+v:v]; else delete clue.where[field];
      } else if (k==="average-unit") {
        if (v==="per_cell") clue.metric=v;
        else delete clue.metric;
      } else clue[k]=k==="enabled"?input.checked:v;
      if (k==="kind") {
        delete clue.parse_status;
        delete clue.possible_anchors;
        delete clue.excluded_anchors;
        delete clue.maximum;
        delete clue.sample_metric;
        delete clue.metric;
        if (targetKinds.has(clue.kind)) review.activeClue=index;
        renderEditor();
      } else if (k==="metric" && clue.maximum!=null) {
        clue.maximum=v==="rarity" ? rarities[0] : "";
        renderEditor();
      } else if (k==="targetText") {
        review.activeClue=index;
        renderReviewPicture();
        refreshEditorReviewStatus();
      } else {
        div.querySelector("h3").innerHTML=inlineClue(clueTitle(clue));
        refreshEditorReviewStatus();
      }
    }));
    div.querySelector("[data-remove]").onclick=()=>{
      frame.clues.splice(index,1);
      if (index===review.activeClue) review.activeClue=null;
      else if (review.activeClue>index) review.activeClue--;
      renderEditor();
    };
    const syncTarget=(position,add)=>{
      review.activeClue=index;
      review.position=position;
      const positions=reviewTargets(clue);
      setReviewTargets(clue,add?[...positions,position]:positions.filter(pair=>String(pair)!==String(position)));
      renderEditor();
    };
    div.querySelectorAll("[data-target-suggestion]").forEach(button=>
      button.onclick=()=>syncTarget(button.dataset.targetSuggestion.split(",").map(Number),true));
    div.querySelectorAll("[data-drop-target]").forEach(button=>
      button.onclick=()=>syncTarget(button.dataset.dropTarget.split(",").map(Number),false));
    div.querySelectorAll("[data-identity-at]").forEach(button=>
      button.onclick=()=>openMarkPicker(...button.dataset.identityAt.split(",").map(Number)));
    const pick=div.querySelector("[data-pick-target]");
    if (pick) pick.onclick=()=>{
      review.activeClue=review.activeClue===index ? null : index;
      if (review.activeClue!==null) review.view="zoom";
      renderEditor();
    };
    const convert=div.querySelector("[data-convert]");
    if (convert) convert.onclick=()=>{
      clue.kind="reveal";
      clue.enabled=false;
      review.activeClue=index;
      review.view="zoom";
      renderEditor();
    };
    const count=div.querySelector("[data-count]");
    if(count) count.onclick=()=>{
      const categories=clue.where?.categories;
      if(!categories?.length) return notify("请先选择品类。",true);
      const applicable=reviewMarks().filter(m=>categories.includes(m.category) &&
        (!clue.where.rarities||clue.where.rarities.includes(m.rarity)) &&
        (!clue.where.areas||clue.where.areas.includes(m.width*m.height)));
      setReviewTargets(clue,applicable.map(m=>[m.row,m.col]));
      clue.value=applicable.length;
      review.activeClue=index;
      renderEditor();
    };
  });
}

function normalizeFrame(frame) {
  const {rows,cols}=replay.settings;
  const positive = (value,max) => Number.isInteger(value) && value>=1 && value<=max;
  for (const m of frame.marks) {
    if(!positive(m.row,rows)||!positive(m.col,cols)) throw Error("标记行列超出棋盘");
    if(Boolean(m.width)!==Boolean(m.height)||m.width&&(!positive(m.width,cols-m.col+1)||!positive(m.height,rows-m.row+1))) {
      throw Error("轮廓的宽和高必须都留空，或同时填写合法整数");
    }
    const selected=m.item_id && replay.catalog.find(item=>item.id===m.item_id);
    const scoped=selected && catalogAttributes(selected);
    if (selected && (!scoped || !fitsPickerScope(scoped,m,replay.settings))) {
      throw Error(coordinate(m.row,m.col)+" 的已选藏品与当前标记冲突，请重新选择或取消绑定。");
    }
  }
  for (const c of frame.clues) {
    c.id ||= uid();
    if (c.enabled===false) continue;
    const measured=c.kind==="extreme" && c.sample_metric;
    if (measured || readingKinds.has(c.kind)) {
      const v=String(c.value??"").replace(/[,，]/g,"");
      if(!readoutPattern(c.kind).test(v)) throw Error("请填写所采用线索的有效整数或两位小数读数");
      c.value=c.kind==="average"?v:Number(v);
    }
    if (["extreme","all","reveal"].includes(c.kind)) {
      if (c.targetText !== undefined) c.targets=c.targetText.split(/[;；]+/).filter(x=>x.trim()).map(value=>{
        const p=value.trim().split(/[,，]+/).map(Number);
        if(p.length!==2||!positive(p[0],rows)||!positive(p[1],cols)) throw Error("线索目标用「行,列; 行,列」表示");
        return p;
      });
      if (c.kind === "extreme") {
        c.metric ||= "area";
        if (measured && c.targets?.length>1) throw Error("单件极值样本最多关联一个位置。");
        if (c.maximum!=null && c.metric==="rarity" && !rarities.includes(c.maximum)) throw Error("请核对正文中的最高品质。");
        if (c.maximum!=null && c.metric!=="rarity") {
          if (!/^\d+$/.test(String(c.maximum))) throw Error("请填写有效的最高值。");
          c.maximum=Number(c.maximum);
        }
        if (!measured && c.maximum==null && !c.targets?.length && !c.revealed?.length)
          throw Error("请核对极值读数或其揭示的物品位置。");
      }
    }
  }
}

function frameFromScan(output,image,time) {
  const matches=output.marks.map(m=>({...m}));
  const clues=output.clues.map(c=>({...c,enabled:c.enabled ?? (["note","average","count","value","cells"].includes(c.kind) ||
    c.kind==="extreme" && (Boolean(c.sample_metric) || c.maximum!=null))}));
  const label=output.ability?.name ? "角色能力："+output.ability.name :
    clues.length ? (sourceLabels[output.phase] || "线索")+"："+clueTitle(clues[0]) :
    phaseNames[output.phase] || "定帧 "+(replay.frames.length+1);
  return {id:uid(),label,time,marks:matches,clues,raw:output.raw,warnings:output.warnings,phase:output.phase,
    ability:output.ability,timing_ms:output.timing_ms,image};
}

function clearAutoFrames() {
  autoFrameRun?.abort();
  autoFrameRun=undefined;
  autoReport=undefined;
  autoFrames=[];
  autoMatch=1;
  $("auto-completed").open=false;
  $("auto-scan-details").open=false;
  renderAutoFrames();
}

function clueKeys(frame) {
  return (frame.clues || []).map(({kind,where,value,metric,sample_metric,maximum,targets,text,revealed,reveal_count})=>JSON.stringify([
    kind,Object.entries(where || {}).sort(([a],[b])=>a.localeCompare(b)),
    value == null ? null : String(value),metric || "",sample_metric || "",maximum ?? null,targets || [],revealed || [],reveal_count || 0,
    kind==="note" ? (text || "").replace(/\s+/g,"") : ""
  ])).sort();
}

function markKey(frame) {
  return JSON.stringify((frame.marks || []).map(m=>[
    m.row,m.col,m.rarity||"",m.category||"",m.width||0,m.height||0
  ]).sort((a,b)=>a[0]-b[0] || a[1]-b[1]));
}

function timelineMatch(frame, baseline) {
  if (videoKey && replay.videoMatch!==videoKey+"|"+frame.match && (activeArchive || autoReport?.matches>1)) return -1;
  const exact=frame.id ? replay.frames.findIndex(existing=>existing.id===frame.id) : -1;
  if (exact>=0) return exact;
  const fingerprint=JSON.stringify(clueKeys(frame));
  return replay.frames.findIndex(existing=>{
    if (Math.abs(existing.time-frame.time)>8) return false;
    if (frame.ability) return existing.ability?.name===frame.ability.name;
    if (baseline) return !existing.clues?.length && markKey(existing)===markKey(frame);
    return frame.clues?.length && existing.phase===frame.phase &&
      JSON.stringify(clueKeys(existing))===fingerprint && markKey(existing)===markKey(frame);
  });
}

const alreadyOnTimeline=(frame,baseline)=>timelineMatch(frame,baseline)>=0;

function renderAutoFrames() {
  const busy=Boolean(autoFrameRun);
  $("auto-frame-title").textContent=autoReport?.archived ? "归档定帧候选" : "自动选帧";
  $("auto-frame-review").hidden=!busy && !autoReport;
  $("cancel-auto-frames").hidden=!busy;
  $("auto-frame-progress").hidden=!busy;
  $("auto-match-control").hidden=busy || autoReport?.archived || (autoReport?.matches || 0)<2;
  const visible=autoFrames.filter(entry=>entry.match===autoMatch).sort((a,b)=>a.frame.time-b.frame.time);
  const rows=busy ? [] : visible.map(entry=>{
    const timelineIndex=timelineMatch(entry.frame,entry.baseline);
    const duplicate=timelineIndex>=0;
    const frame=duplicate ? replay.frames[timelineIndex] : entry.frame;
    const previous=duplicate ? replay.frames.slice(0,timelineIndex) :
      videoKey && replay.videoMatch===videoKey+"|"+entry.match ? replay.frames.filter(item=>item.time<frame.time) : [];
    return {entry,duplicate,timelineIndex,frame,issues:reviewDiagnostics(frame,combineReviewMarks(previous,frame)).summary};
  });
  const pending=rows.filter(({entry,duplicate})=>!entry.reviewed && !duplicate);
  const completed=rows.filter(({entry,duplicate})=>entry.reviewed || duplicate);
  const needsReview=pending.filter(row=>row.issues.length).length;
  const updateSelection=()=>{
    const count=rows.filter(({entry,duplicate})=>entry.chosen && !duplicate).length;
    const add=$("apply-auto-frames");
    add.hidden=busy || !rows.some(({duplicate})=>!duplicate);
    add.disabled=!count;
    add.textContent=count ? `加入选中帧（${count}）` : "加入选中帧";
    if (!busy && autoReport) {
      $("auto-frame-status").innerHTML=autoReport.error ? esc(autoReport.error) : rows.length ? tagList([
        needsReview ? tag(`待核对 ${needsReview} 帧`,"proof-wait") : "",
        pending.length>needsReview ? tag(`已识别 ${pending.length-needsReview} 帧`,"proof-ok") : "",
        count ? tag(`已选 ${count}`) : ""
      ]) : "本局没有候选定帧。";
    }
  };
  updateSelection();
  renderAutoRows($("auto-frame-list"),pending,updateSelection);
  const folded=$("auto-completed");
  const added=completed.filter(({duplicate})=>duplicate).length;
  folded.hidden=!completed.length;
  const unresolved=completed.filter(row=>row.issues.length).length;
  $("auto-completed-summary").textContent=[
    completed.length>added ? `已校对 ${completed.length-added} 帧` : "",
    added ? `时间轴已有 ${added} 帧` : "",
    unresolved ? `${unresolved} 帧仍有待核对项` : ""
  ].filter(Boolean).join(" · ");
  folded.ontoggle=()=>{
    renderAutoRows($("auto-completed-list"),folded.open ? completed : [],updateSelection);
  };
  folded.ontoggle();
  $("auto-scan-details").hidden=busy || !autoReport || Boolean(autoReport.error);
  if (autoReport && !busy && !autoReport.error) {
    $("auto-scan-stats").innerHTML=tagList([
      tag(`整段录屏 · ${autoReport.matches} 局`),tag(`扫描 ${autoReport.samples} 帧`),
      tag(`识别 ${autoReport.ocr} 次`),tag(`${num(autoReport.elapsed_ms/1000)} 秒`)]);
  }
}

function renderAutoRows(list, rows, updateSelection) {
  list.innerHTML=rows.map(({entry,duplicate,frame,issues},index)=>{
    const {chosen,reviewed}=entry;
    const {type,lines}=frameCaption(frame);
    const screenshot=imageData(frame.image);
    return `<article class="auto-frame" data-auto-row="${index}">
      <input type="checkbox" data-auto-chosen aria-label="加入 ${timeText(frame.time)} 的定帧" ${chosen && !duplicate?"checked":""} ${duplicate?"disabled":""}>
      ${screenshot ? `<img class="auto-frame-thumb" src="${screenshot}" alt="" loading="lazy">` : '<span class="auto-frame-thumb" aria-hidden="true"></span>'}
      <div class="auto-frame-content">
        <div class="frame-meta"><time class="frame-time">${timeText(frame.time)}</time>${frameTypeTag(type)}
          ${duplicate ? tag("时间轴已有","proof-ok") : reviewed ? tag("已校对","proof-ok") : ""}
          ${issues.length ? tag("待核对","proof-wait") : !duplicate && !reviewed ? tag("已识别","proof-ok") : ""}</div>
        <div class="frame-copy">${frameCopy(lines)}</div>
        ${reviewIssueList(issues)}
        ${frame.ability?.rows?.length ? `<div class="frame-evidence-copy">${frameCopy(frame.ability.rows)}</div>` : ""}
        ${tagList([frame.marks.some(mark=>mark.art_match?.matches?.length) ? tag("有图像候选","proof-ok") : "",
          frame.targetEvidence?.blink?.length ? tag(frame.targetEvidence.blink.length+" 件闪烁候选","flash-chip") : "",
          frame.ability?.boardTime!=null ? tag("棋盘观察 "+timeText(frame.ability.boardTime)) : "",
          frame.ability?.rows?.length ? tag("能力结果 "+timeText(frame.evidenceTime ?? frame.time)) :
          frame.ability && (frame.ability.name==="线索窃取" || frame.ability.boardTime==null) ? tag("能力结果待核对","proof-wait") :
          frame.marks.length ? tag(frame.marks.length+" 处棋盘标记") : ""])}
      </div>
      <div class="actions"><button data-auto-seek>${videoUrl ? "定位" : "查看截图"}</button>
        <button data-auto-edit>${duplicate ? "编辑定帧" : issues.length ? "校对" : "查看结果"}</button></div>
    </article>`;
  }).join("");
  list.querySelectorAll("[data-auto-row]").forEach(row=>{
    const {entry,frame,timelineIndex}=rows[+row.dataset.autoRow];
    row.querySelector("[data-auto-chosen]").onchange=event=>{
      entry.chosen=event.target.checked;
      if (activeArchive?.source.match===entry.match && sourceKey(activeArchive.source)===videoKey) archiveDirty=true;
      updateSelection();
    };
    row.querySelector("[data-auto-seek]").onclick=()=>{
      if (!videoUrl) return previewCandidate(frame,true);
      try {setScreen("video");mediaSeek(frame.evidenceTime ?? frame.time);renderReplay();}
      catch (error) {notify(error.message,true);}
    };
    row.querySelector("[data-auto-edit]").onclick=()=>{
      if (timelineIndex>=0) {
        chooseFrame(timelineIndex);
        openEditor(structuredClone(frame),timelineIndex);
      } else openEditor(structuredClone(entry.frame),-1,entry);
    };
  });
}

function previewCandidate(frame, scroll=false) {
  draftPreview=frame;
  setScreen("image",frame.image);
  renderReplay();
  if (scroll) $("screen").scrollIntoView({block:"nearest"});
}

async function autoSelectFrames() {
  if (!videoUrl) throw Error("请先导入一段 16:9 对局录屏。");
  if (!profile?.clues?.stage_cards || !profile.clues.enabled) {
    throw Error("请在识别配置启用三阶段线索卡片识别，并标定面板范围。");
  }
  if (activeArchive && archiveDirty) await persistArchive();
  clearAutoFrames();
  const run=autoFrameRun=new AbortController();
  const snapshot=structuredClone(profile), iconTemplates=structuredClone(templates);
  $("auto-frame-status").textContent="正在打开录屏…";
  $("auto-frame-progress").value=0;
  renderAutoFrames();
  try {
    const report=await FramePicker.pick(videoUrl,snapshot,run.signal,
      (image,signal,candidate)=>api("frame",{image,profile:snapshot,templates:iconTemplates,
        board_only:candidate.phase==="board",
        ability_record:candidate.phase==="ability" ? candidate.name : undefined},signal),
      update=>{
        if (run!==autoFrameRun) return;
        const recognizing=update.total!==undefined;
        $("auto-frame-status").innerHTML=recognizing ?
          tag(update.flash?"正在比较格子亮暗":"正在识别","proof-wait")+tag(`${update.index+1} / ${update.total}`) :
          tag("正在扫描","proof-wait")+tag(`${timeText(update.time)} / ${timeText(update.duration)}`);
        $("auto-frame-progress").value=recognizing ? (update.index/update.total) :
          (update.time/update.duration);
      });
    if (run!==autoFrameRun) return;
    const seen=new Set();
    for (const {candidate,scan,image,evidenceTime,targetEvidence} of report.frames) {
      const frame=frameFromScan(scan,image,candidate.time);
      frame.match=candidate.match;
      if (snapshot.board?.enabled && candidate.phase!=="ability") {
        frame.boardLayout={region:snapshot.board.region,reference:snapshot.reference,grid:snapshot.board.grid};
      }
      if (targetEvidence) frame.targetEvidence=targetEvidence;
      if (evidenceTime!==candidate.time) frame.evidenceTime=evidenceTime;
      if (candidate.phase==="board") {
        frame.label=candidate.name+"发动后的可见棋盘";
      } else if (candidate.baseline) {
        if (!frame.marks.length) continue;
        frame.label="开局 · 棋盘基线";
        frame.observation="opening";
      } else {
        const key=[candidate.episode,frame.ability?.name || frame.phase,
          clueKeys(frame).join("|"),markKey(frame),frame.clues.length ? "" : frame.raw].join(";");
        if (seen.has(key)) continue;
        seen.add(key);
      }
      const chosen=candidate.baseline || candidate.phase==="board" || Boolean(frame.ability) ||
        frame.clues.some(c=>c.parse_status!=="unparsed" &&
          (["count","cells","value","average","note","reveal"].includes(c.kind) || c.sample_metric));
      if (frame.clues.some(clue=>clue.revealed?.includes("identity")) && !frame.ability) {
        $("auto-frame-status").innerHTML=tag("正在比较藏品图","proof-wait");
        await observeFrameArt(frame,run.signal);
      }
      autoFrames.push({frame,chosen,baseline:candidate.baseline,match:candidate.match});
    }
    autoReport={samples:report.samples,ocr:report.ocr,elapsed_ms:report.elapsed_ms,matches:report.matches};
    $("auto-match").replaceChildren(...Array.from({length:report.matches},(_,i)=>new Option(
      `第 ${i+1} 局 · ${autoFrames.filter(entry=>entry.match===i+1).length} 帧`,i+1)));
    try {
      const count=await indexScan(videoSource,autoReport,snapshot,iconTemplates,run.signal);
      if (run===autoFrameRun && count) notify("已归档 "+count+" 局，可在「对局库」直接回看。");
    } catch (error) {
      if (run===autoFrameRun && !run.signal.aborted) notify("候选仍在本页。对局归档失败："+error.message,true);
    }
  } catch (error) {
    if (run!==autoFrameRun) return;
    autoReport={error:run.signal.aborted ? "已取消自动选帧。" : error.message};
  } finally {
    if (run===autoFrameRun) {
      autoFrameRun=undefined;
      renderAutoFrames();
    }
  }
}

function addGlyph(category,glyph) {
  if(!category||!glyph) return;
  const known=templates[category] ||= [];
  if(!known.includes(glyph)&&known.length<16) known.push(glyph);
}

function shapeText(item) {
  if(!item.cells?.length) return item.width&&item.height?item.width+"×"+item.height:"";
  const w=Math.max(...item.cells.map(x=>x[1]))+1,h=Math.max(...item.cells.map(x=>x[0]))+1;
  return w*h===item.cells.length?w+"×"+h:JSON.stringify(item.cells);
}

function readShape(input) {
  const rect=input.trim().match(/^(\d+)\s*[×xX*]\s*(\d+)$/);
  let cells;
  if(rect) {
    const w=+rect[1],h=+rect[2];
    if(w<1||w>12||h<1||h>10) throw Error("格形宽高超出 12 × 10");
    cells=Array.from({length:w*h},(_,i)=>[Math.floor(i/w),i%w]);
  } else cells=JSON.parse(input);
  const pairsValid=Array.isArray(cells)&&cells.length&&cells.every(p=>Array.isArray(p)&&p.length===2&&
      p.every(v=>Number.isInteger(v)&&v>=0)&&p[0]<10&&p[1]<12);
  if(!pairsValid||!cells.some(p=>p[0]===0&&p[1]===0)||new Set(cells.map(String)).size!==cells.length) {
    throw Error("格形请使用「宽×高」或包含左上角 [0,0] 的无重复偏移列表");
  }
  return cells;
}

function validateItems(items) {
  const seen=new Set();
  return items.map(item=>{
    const id=String(item.id||"").trim(),price=String(item.value??"").replace(/,/g,""),category=String(item.category||"").trim();
    if(!id||seen.has(id)) throw Error("图鉴 ID 为空或重复 "+id);
    if(!/^\d+$/.test(price)||+price>1e10||!category||!rarities.includes(item.rarity)) throw Error("请检查 "+id+" 的价格、品类和品质");
    const cells=readShape(item.shape ?? shapeText(item));
    seen.add(id);
    return {id,name:item.name,category,rarity:item.rarity,value:+price,cells,glyph:item.glyph,icon:item.icon,icon_key:item.icon_key};
  });
}

function assignScanIds(items, existing) {
  const itemId = item => String(item.id || "").trim();
  const used = new Set(existing.map(itemId));
  const reserved = new Set([...used, ...items.map(itemId)]);
  return items.map(item => {
    const id = itemId(item);
    if (!id || !used.has(id)) {
      used.add(id);
      return item;
    }
    let suffix = 2;
    while (reserved.has(id + "-" + suffix)) suffix++;
    const replacement = id + "-" + suffix;
    used.add(replacement);
    reserved.add(replacement);
    return {...item, id: replacement};
  });
}

function catalogTable(container, rows, scan) {
  $(container).innerHTML = '<table><thead><tr><th>'+ (scan?"采用":"操作") +
    '</th><th>卡片</th><th>条目 ID</th><th>品类</th><th>品质</th><th>价格</th><th>格形 宽×高</th>'+
    (scan?"<th>识别记录</th>":"")+'</tr></thead><tbody>'+ rows.map((item,i) => {
      const icon = item.icon && /^[A-Za-z0-9+/=]+$/.test(item.icon) ? `<img alt="" src="data:image/png;base64,${item.icon}">` : "—";
      const priceCrop = item.price_crop && /^[A-Za-z0-9+/=]+$/.test(item.price_crop) ?
        `<img class="price-crop" alt="价格原图" src="data:image/png;base64,${item.price_crop}">` : "";
      return `<tr data-item="${i}"><td>${scan?`<input type="checkbox" aria-label="采用条目" data-key="chosen" ${item.chosen?"checked":""}>`:'<button data-drop>删除</button>'}</td>
        <td>${icon}</td><td><input aria-label="条目 ID" class="item-id" data-key="id" value="${esc(item.id)}"></td>
        <td><select aria-label="品类" data-key="category">${optionList(categories,item.category,"未识别")}</select></td>
        <td><select aria-label="品质" data-key="rarity">${optionList(rarities,item.rarity,"未识别")}</select></td>
        <td><input aria-label="价格" class="price" data-key="value" inputmode="numeric" value="${esc(item.value)}"></td>
        <td><input aria-label="格形" class="shape" data-key="shape" value="${esc(item.shape ?? shapeText(item))}"></td>
        ${scan?`<td>${priceCrop}<span class="muted">${esc([item.page?"第 "+item.page+" 屏":"",item.raw_category,item.raw_price,...(item.warnings||[])].filter(Boolean).join(" · "))}</span></td>`:""}</tr>`;
    }).join("") + '</tbody></table>' + (rows.length ? "" : '<p class="capture-controls">尚无条目。</p>');
  $(container).querySelectorAll("[data-item]").forEach(tr=>{
    const i=+tr.dataset.item;
    tr.querySelectorAll("[data-key]").forEach(input=>input.addEventListener("input",()=>{
      rows[i][input.dataset.key]=input.type==="checkbox"?input.checked:input.value;
    }));
    const drop=tr.querySelector("[data-drop]");
    if(drop) drop.onclick=()=>{rows.splice(i,1);renderCatalog();};
  });
}

function renderCatalog() {
  $("scan-review").hidden = !scans.length;
  $("catalog-complete").checked=Boolean(replay.complete);
  const editing = catalogMode === "edit";
  $("catalog-gallery").hidden = editing;
  $("catalog-table").hidden = !editing;
  $("add-item").hidden = $("apply-catalog").hidden = !editing;
  $("catalog-browse").setAttribute("aria-pressed",String(!editing));
  $("catalog-edit").setAttribute("aria-pressed",String(editing));
  if (editing) catalogTable("catalog-table",catalogDraft,false);
  else renderCatalogCards();
  if(scans.length) catalogTable("scan-table",scans,true);
}

function renderCatalogCards() {
  const category = $("catalog-category").value, rarity = $("catalog-rarity").value;
  const query = $("catalog-query").value.trim().toLowerCase();
  const items = catalogDraft.filter(item=>(!category || category===item.category) &&
    (!rarity || rarity===item.rarity) &&
    [item.id,item.category,item.value].some(value=>String(value ?? "").toLowerCase().includes(query)));
  $("catalog-matches").textContent = `${num(items.length)} / ${num(catalogDraft.length)} 件`;
  $("catalog-cards").innerHTML = items.length ? items.slice(0,catalogLimit).map(item=>itemCard(item)).join("") :
    '<p class="muted">没有符合筛选条件的藏品。</p>';
  $("catalog-more").hidden = items.length <= catalogLimit;
}

function scanCardKey(row) {
  const icon=iconKey(row);
  const shape=footprintKey(itemFootprint(row));
  if (!icon || !shape || !row.category || !row.rarity || row.value==null || row.value==="") return "";
  return JSON.stringify([icon,row.category,row.rarity,shape,Number(row.value)]);
}

function addScan(records,warnings,elapsedMs) {
  const seen = new Set([...replay.catalog,...scans].map(scanCardKey).filter(Boolean));
  for (const row of records) {
    const key=scanCardKey(row);
    const repeated=Boolean(key && seen.has(key));
    scans.push({...row,chosen:!repeated&&!row.warnings.length,
      warnings:[...row.warnings,...(repeated?["同图标且属性一致，疑似重复截图"]:[])]});
    if (key) seen.add(key);
  }
  renderCatalog();
  const summary = "已生成 "+records.length+" 条卡片草稿" +
    (Number.isFinite(elapsedMs) ? " · 识别 "+(elapsedMs/1000).toFixed(2)+" 秒" : "");
  notify([summary,...(warnings || [])].join("\n"));
}

const clueTemplateExamples = {
  average:["平均价值","工业物资藏品的平均单件价值为94,750。"],
  value:["总价值","所有A级藏品的总价值为544,500。"],
  cells:["总占格","珠宝饰品类藏品的总占格数为13格。"],
  count:["件数","所有S级藏品的总数量为5件。"],
  extreme_area:["最多占格","随机显示1件占格最多藏品的轮廓。"],
  extreme_rarity:["最高品质","随机显示2件最高品质藏品的轮廓。"],
  extreme_value:["最高价值","随机显示1件价值最高藏品的轮廓。"],
  all:["全量揭示","已揭示珠宝饰品类下全部藏品的品质和轮廓。"],
  note:["随机揭示","随机显示3件藏品的品质和品类。"]
};

function renderClueTemplates(terms = {...factoryClueTerms,...profile?.clues.match_terms}) {
  const panel = $("clue-template-fields");
  panel.innerHTML = Object.entries(clueTemplateExamples).map(([key,[label]])=>
    `<div class="template-rule">
      <div class="rule-title"><label for="rule-${key}"><strong>${label}</strong></label><button data-example="${key}">填入示例</button></div>
      <textarea id="rule-${key}" data-template-key="${key}" rows="${Math.max(2,Math.min(4,terms[key]?.length || 0))}">${esc((terms[key] || []).join("\n"))}</textarea>
      ${key==="all" ? '<span class="timing">这些词需要同时出现</span>' : key.startsWith("extreme_") ? '<span class="timing">还需出现「显示」，坐标在定帧中确认</span>' : ""}
    </div>`).join("");
  panel.querySelectorAll("[data-example]").forEach(button=>button.addEventListener("click",()=>{
    $("clue-example").value = clueTemplateExamples[button.dataset.example][1];
    tryClueTemplates().catch(error=>notify(error.message,true));
  }));
  if (!$("clue-example").value) $("clue-example").value = clueTemplateExamples.value[1];
  $("clue-example-output").innerHTML = '<p class="muted">运行匹配可查看筛选对象、线索类型和读数。</p>';
}

async function tryClueTemplates() {
  const fields = $("clue-template-fields").querySelectorAll("[data-template-key]");
  const terms = Object.fromEntries([...fields].map(input=>[input.dataset.templateKey,
    input.value.split(/[\n，；]/).map(value=>value.trim()).filter(Boolean)]));
  const output = $("clue-example-output");
  output.textContent = "正在匹配…";
  let result;
  try { result = await api("clue-templates",{terms,sample:$("clue-example").value}); }
  catch (error) {
    output.textContent = error.message;
    throw error;
  }
  output.innerHTML = result.clues.length ? result.clues.map(clue=>
    `<article class="clue-match"><div>${tag(kinds[clue.kind] || clue.kind)}</div>
    ${selectorTags(clue.where)}<div>${clueDisplay(clue)}</div></article>`).join("") :
    '<p class="muted">未匹配到可录入的线索。请检查统计对象、关键词和读数。</p>';
  return result.terms;
}

function renderSetup() {
  calibration.setProfile(profile);
  const {rows,cols,min_items,prefix,exclude={},valuation_prior="auto"} = replay.settings;
  $("rule-rows").value = rows;
  $("rule-cols").value = cols;
  $("rule-min").value = min_items;
  $("rule-prefix").checked = prefix;
  $("rule-valuation-prior").value = valuation_prior;
  $("rule-exclusions").replaceChildren(...Object.entries(ruleFilters).map(([key,label]) => {
    const container = document.createElement("label"), input = document.createElement("input");
    input.dataset.filter = key;
    input.value = (exclude[key] || []).join(", ");
    container.append(label,input);
    return container;
  }));
  const glyphs=Object.entries(templates);
  $("glyph-info").innerHTML=glyphs.length ?
    tagList(glyphs.map(([type,arr])=>`<span class="tag">${categoryIcon(type)}${esc(type)} <small>${num(arr.length)}</small></span>`)) :
    "暂无模板。校对棋盘标记后点击「学习」，或在采集图鉴时确认有图标的条目。";
}

async function openCalibration(image, mode) {
  if (!image) throw Error("请先导入或截取一张画面");
  if (activePage !== "setup") showPage("setup");
  await calibration.setImage(image,mode);
}

function savePayload() {
  return {replay,profile,templates,results:Object.fromEntries(results)};
}

function addMissingEvidence(frame, drafts) {
  if (frame.ability || frame.targetEvidence?.comparison?.length) return false;
  const text=raw=>String(raw || "").replace(/[\s，,。.!！:：]/g,"");
  const matches=drafts.map(entry=>entry.frame).filter(candidate=>
    candidate.targetEvidence && candidate.phase===frame.phase && Math.abs(candidate.time-frame.time)<=2 &&
    text(candidate.raw)===text(frame.raw));
  if (matches.length!==1) return false;
  const {targetEvidence,boardLayout}=matches[0];
  if (frame.targetEvidence && !targetEvidence.comparison?.length) return false;
  // A corrected outline can differ from this scan. Keep its anchor and only
  // borrow the flash evidence where the new observation still has that anchor.
  const marks=new Set(frame.marks.map(positionKey));
  const blink=(targetEvidence.blink || []).filter(mark=>marks.has(positionKey(mark)));
  const removed=(targetEvidence.blink || []).filter(mark=>!marks.has(positionKey(mark)));
  frame.targetEvidence={...targetEvidence,blink,
    unmatched:[...(targetEvidence.unmatched || []),...removed.map(({row,col})=>({row,col}))],
    changed:(frame.targetEvidence?.changed || targetEvidence.changed || []).filter(mark=>marks.has(positionKey(mark)))};
  frame.boardLayout ||= boardLayout;
  return true;
}

function sameObservation(a,b) {
  if (Math.abs(a.time-b.time)>8) return false;
  if (a.ability || b.ability) return a.ability?.name===b.ability?.name;
  if (a.phase!==b.phase) return false;
  if (a.phase==="board") return a.label===b.label;
  if (a.observation || b.observation) return a.observation===b.observation;
  const cards=frame=>(frame.clues || []).map(c=>c.source?.card).filter(Number.isInteger).join(",");
  const slots=cards(a);
  return Boolean(slots && slots===cards(b)) || JSON.stringify(clueKeys(a))===JSON.stringify(clueKeys(b));
}

function mergeScanDrafts(stored,fresh,confirmed) {
  const remaining=new Set(fresh);
  const drafts=stored.map(old=>{
    const matches=[...remaining].filter(next=>sameObservation(old.frame,next.frame));
    if (matches.length!==1) return old;
    const [next]=matches;
    if (stored.some(other=>other!==old && sameObservation(other.frame,next.frame))) return old;
    remaining.delete(next);
    if (old.reviewed || confirmed.some(f=>f.id===old.frame.id || sameObservation(f,old.frame))) return old;
    if (next.frame.clues.some(c=>c.parse_status==="unparsed") && old.frame.clues.every(c=>c.parse_status!=="unparsed")) return old;
    const frame={...next.frame,id:old.frame.id};
    addMissingEvidence(frame,[old]);
    return {...next,chosen:old.chosen,frame};
  });
  for (const next of remaining) {
    if (stored.some(old=>sameObservation(old.frame,next.frame))) continue;
    const matches=confirmed.filter(frame=>sameObservation(frame,next.frame));
    const linked=matches.length===1 && fresh.filter(row=>sameObservation(matches[0],row.frame)).length===1;
    drafts.push(linked ? {...next,frame:{...next.frame,id:matches[0].id}} : next);
  }
  return drafts.sort((a,b)=>a.frame.time-b.frame.time);
}

async function indexScan(source, report, scanProfile, scanTemplates, signal) {
  if (!source) return 0;
  const scans = new Map();
  for (const draft of autoFrames) {
    if (!scans.has(draft.match)) scans.set(draft.match,[]);
    scans.get(draft.match).push(draft);
  }
  const {catalog,settings,complete}=replay;
  for (const [match,drafts] of scans) {
    const videoMatch=sourceKey(source)+"|"+match;
    const title=source.name.replace(/\.[^.]+$/,"")+" · 第 "+match+" 局";
    const payload={replay:{...defaults(),catalog,settings,complete,title,videoMatch},
      profile:scanProfile,templates:scanTemplates,results:{}};
    const saved=await api("library",{source:{...source,match},payload,drafts,report},signal);
    indexedMatches.set(videoMatch,saved.id);
    if (!saved.created) {
      const stored=await api("library/"+saved.id,undefined,signal);
      const frames=[...stored.drafts.map(entry=>entry.frame),...stored.payload.replay.frames];
      const enriched=frames.filter(frame=>addMissingEvidence(frame,drafts));
      stored.drafts=mergeScanDrafts(stored.drafts,drafts,stored.payload.replay.frames);
      const updated=await api("library/"+saved.id,{source:stored.source,revision:stored.revision,
        payload:stored.payload,drafts:stored.drafts,report},signal);
      if (activeArchive?.id===saved.id && activeArchive.revision===stored.revision) {
        const byId=new Map(enriched.map(frame=>[frame.id,frame]));
        for (const frame of replay.frames) {
          const updatedFrame=byId.get(frame.id);
          if (updatedFrame) {
            frame.targetEvidence=updatedFrame.targetEvidence;
            frame.boardLayout ||= updatedFrame.boardLayout;
          }
        }
        Object.assign(activeArchive,{revision:updated.revision,drafts:stored.drafts,report});
      }
      if (stored.drafts.length) autoFrames=[...autoFrames.filter(entry=>entry.match!==match),...stored.drafts];
    }
  }
  return scans.size;
}

async function persistArchive() {
  while (archiveWrite) await archiveWrite;
  if (!activeArchive) return;
  const record=activeArchive;
  const sameSource=videoKey===sourceKey(record.source);
  const drafts=sameSource && autoReport && !autoReport.error ?
    autoFrames.filter(entry=>entry.match===record.source.match) : record.drafts;
  const report=sameSource && autoReport && !autoReport.error ? autoReport : record.report;
  const wasDirty=archiveDirty;
  archiveDirty=false;
  archiveWrite=api("library/"+record.id,{source:record.source,revision:record.revision,payload:savePayload(),drafts,report});
  try {
    const saved=await archiveWrite;
    Object.assign(record,{revision:saved.revision,drafts,report,valuationSampleError:saved.valuation_sample_error});
  } catch (error) {
    archiveDirty ||= wasDirty;
    throw error;
  } finally {
    archiveWrite=undefined;
  }
}

async function persistReviewedCandidate(entry) {
  if (activeArchive?.source.match===entry.match && sourceKey(activeArchive.source)===videoKey) {
    archiveDirty=true;
    await persistArchive();
    return;
  }
  const id=indexedMatches.get(videoKey+"|"+entry.match);
  if (!id) return;
  const {source,payload,drafts,report,revision}=await api("library/"+id);
  const index=drafts.findIndex(draft=>draft.frame.id===entry.frame.id);
  if (index<0) return;
  drafts[index]=entry;
  await api("library/"+id,{source,payload,drafts,report,revision});
}

async function renderLibrary() {
  const request=++libraryRequest;
  const list=$("library-list");
  list.innerHTML='<p class="muted">正在读取对局库…</p>';
  try {
    await startup;
    const records=await api("library");
    if (request!==libraryRequest) return;
    const groups=new Map();
    for (const record of records) {
      const key=sourceKey(record.source);
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(record);
    }
    list.innerHTML=[...groups.values()].map(rows=>`
      <section class="panel"><div class="panel-head"><h2>${esc(rows[0].source.name)}</h2>
      ${tag(rows.length+" 局")}</div>${rows.sort((a,b)=>a.source.match-b.source.match).map(row=>`
        <div class="library-row"><div><h3>第 ${row.source.match} 局</h3>
        ${tagList([tag(row.confirmed+" 个已确认",row.confirmed ? "proof-ok" : ""),
          Number.isFinite(row.settlement_value) ? tag("盲盒价值 "+num(row.settlement_value)) : "",
          row.candidates ? tag(row.candidates+" 个归档候选","proof-wait") : "",
          activeArchive?.id===row.id ? tag("当前回放") : ""])}</div>
        <button class="primary" data-library-id="${esc(row.id)}" aria-label="回看 ${esc(row.title)}">回看</button></div>`).join("")}</section>`
    ).join("") || '<p class="muted">对局库为空。实时采集确认结算或录屏完成自动选帧后，可以在这里回看。</p>';
    list.querySelectorAll("[data-library-id]").forEach(button=>button.onclick=async()=>{
      if (openingArchive) return;
      openingArchive=true;
      button.disabled=true;
      try { await openArchived(button.dataset.libraryId); }
      catch (error) { notify(error.message,true); }
      finally { button.disabled=false;openingArchive=false; }
    });
  } catch (error) {
    if (request===libraryRequest) list.textContent=error.message;
  }
}

async function openArchived(id, {keepVideo=false,navigate=true}={}) {
  if (review && !confirm("当前校对尚未确认，切换对局会关闭编辑器。继续？")) return false;
  if (autoFrameRun && !confirm("当前自动选帧正在进行，切换对局会中止扫描。继续？")) return false;
  if (activeArchive?.id===id && !keepVideo) {
    if (navigate) showPage("replay");
    return true;
  }
  if (activeArchive && (archiveDirty || archiveWrite)) await persistArchive();
  if (!activeArchive && !sessionClean && replay.frames.length &&
      !confirm("当前回放有未保存的定帧或修改。切换对局？")) return false;
  const record=await api("library/"+id);
  const {payload,source,drafts,report}=record;
  profile=payload.profile || profile;
  templates=payload.templates || {};
  takeReplay(payload.replay,keepVideo,navigate);
  restoreResults(payload.results);
  activeArchive={id,source,drafts,report,revision:record.revision,valuationSampleError:record.meta?.valuation_sample_error};
  videoKey=sourceKey(source);
  autoMatch=source.match;
  $("auto-completed").open=false;
  $("auto-scan-details").open=false;
  if (!keepVideo) autoFrames=drafts;
  autoReport=report && {...report,archived:!keepVideo};
  if (report) $("auto-match").value=String(autoMatch);
  if (!replay.frames.length && drafts.length) {
    const first=[...drafts].sort((a,b)=>Number(Boolean(a.reviewed))-Number(Boolean(b.reviewed)) || a.frame.time-b.frame.time)[0];
    previewCandidate(first.frame);
  }
  renderSettlementForm();
  renderAutoFrames();
  sessionClean=true;
  return true;
}

function restoreResults(value) {
  const entries = Object.entries(value || {}).filter(([i,r]) =>
    +i>=-1 && +i<replay.frames.length && r && r.lower && Array.isArray(r.lower.layout) && r.upper && Array.isArray(r.upper.layout));
  results = new Map(entries.map(([i,r])=>[+i,r]));
  renderReplay();
}

function safeToReplace() {
  return !replay.catalog.length && !replay.frames.length || confirm("替换当前工作台内容？已保存或导出的回放文件仍然保留。");
}

function replaceCatalog(items) {
  replay.catalog=items;
  replay.complete=false;
  catalogDraft=structuredClone(items);
  invalidate();
  renderCatalog();
}

document.querySelectorAll(".nav").forEach(b=>b.onclick=()=>showPage(b.dataset.page));
for(const [button,input] of [["import-replay","replay-file"],["import-video","video-file"],["import-frame","frame-file"],
  ["import-catalog","catalog-json"],["upload-catalog","catalog-file"]]) bind(button,() => $(input).click());
bind("load-demo",async()=>{if(safeToReplace())takeReplay(await api("demo"));});
bind("new-round",()=>{
  if(replay.frames.length&&!confirm("清空本局定帧和计算结果，并继续使用当前图鉴？"))return;
  const {catalog,settings,complete} = replay;
  takeReplay({...defaults(),catalog,settings,complete});
});
bind("save",async()=>{
  await persistArchive();
  await api("session",{...savePayload(),libraryId:activeArchive?.id});
  sessionClean=true;
  notify(activeArchive ? "对局和当前工作区已保存。" : "已保存到本机工作区。");
});
bind("export",()=>download(savePayload(),"auction-replay.json"));
bind("export-catalog",()=>download(replay.catalog,"auction-catalog.json"));
file("replay-file",async([f])=>{
  if(!safeToReplace())return;
  const data=JSON.parse(await f.text());
  if(data.profile) profile=data.profile;
  if(data.templates) templates=data.templates;
  takeReplay(data.replay||data);
  restoreResults(data.results);
});
file("catalog-json",async([f])=>{
  const data=JSON.parse(await f.text());
  if(replay.catalog.length&&!confirm("替换求解所用图鉴？"))return;
  replaceCatalog(validateItems(data.catalog||data));
});
file("video-file",async([f])=>{
  const video=$("video");
  if (activeArchive && archiveDirty) await persistArchive();
  clearAutoFrames();
  draftPreview=undefined;
  indexedMatches.clear();
  videoSource={name:f.name,bytes:f.size,modified:f.lastModified};
  videoKey=sourceKey(videoSource);
  if(videoUrl)URL.revokeObjectURL(videoUrl);
  videoUrl=URL.createObjectURL(f);
  video.src=videoUrl;
  setScreen("video");
  if(!replay.frames.length&&!replay.catalog.length)replay.title=f.name;
  renderReplay();
});
file("frame-file",async([f])=>{draftPreview=undefined;setScreen("image",await dataUrl(f));renderReplay();});
file("cal-file",async([f])=>openCalibration(await dataUrl(f)));
file("catalog-file",async files=>{
  notify("正在识别图鉴卡片…");
  for (const f of files) {
    const image=await dataUrl(f);
    $("catalog-preview").src=image;
    $("catalog-preview").hidden=false;
    $("calibrate-catalog").hidden=false;
    const scanned=await api("catalog",{image,profile});
    addScan(scanned.records,scanned.warnings,scanned.elapsed_ms);
  }
});
$("video").addEventListener("timeupdate",()=>{if(document.activeElement!==$("seek-time"))$("seek-time").value=$("video").currentTime.toFixed(2);});
$("video").addEventListener("error",()=>{if(videoUrl)notify("浏览器无法解码该视频。可使用常见的 H.264 MP4 或 WebM，也可导入截图。",true);});
bind("show-video",()=>setScreen("video"));
async function listLiveWindows() {
  const select = $("live-window"), selectedId = select.value;
  const windows = await api("windows");
  select.replaceChildren(new Option("选择游戏窗口", ""));
  for (const row of windows) select.add(new Option(row.title, String(row.id)));
  const preferred = FramePicker.preferredGameWindow(windows,selectedId);
  select.value = preferred ? String(preferred.id) : "";
}
bind("live-mode",async()=>{
  const controls = $("live-controls");
  controls.hidden = !controls.hidden;
  if (!controls.hidden) {
    const prior=replay.settings.valuation_prior;
      $("live-prior").value = ["rich","rich_item","rich_split","rich_layout"].includes(prior) ? prior : "catalog";
    await listLiveWindows();
  }
});
bind("live-refresh",listLiveWindows);
bind("live-start",async()=>{
  if (!$("live-window").value) throw Error("请选择游戏窗口");
  const backend=await api("live-feed?probe=1");
  if (!backend.qualityOrigins) throw Error("此页面仍连接旧版求解器。请双击 start-live.cmd 打开新版工作台，已有采集可在新版实时棋盘中继续查看。");
  const {catalog, complete} = replay;
  const settings = {...replay.settings, valuation_prior:$("live-prior").value};
  await api("live",{window:Number($("live-window").value),character:$("live-character").value,profile,templates,replay:{catalog,settings,complete,frames:[]}});
  showPage("live");
  notify("实时小窗已启动，请切回游戏。");
});
bind("prev-frame",()=>mediaSeek($("video").currentTime-0.1));
bind("next-frame",()=>mediaSeek($("video").currentTime+0.1));
bind("jump",()=>mediaSeek($("seek-time").value));
bind("capture-frame",async()=>{
  const fromVideo = captureMode === "video";
  const image = await currentImage();
  const time = fromVideo ? $("video").currentTime : replay.frames[selected]?.time || 0;
  const recognitionImage = fromVideo ? await currentImage(true) : image;
  notify("正在读取棋盘和线索…");
  const draft=frameFromScan(await api("frame",{image:recognitionImage,profile,templates}),image,time);
  if (profile.board.enabled) {
    draft.boardLayout={region:profile.board.region,reference:profile.reference,grid:profile.board.grid};
    await observeFrameArt(draft);
  }
  openEditor(draft);
});
bind("auto-pick-frames",autoSelectFrames);
bind("cancel-auto-frames",()=>autoFrameRun?.abort());
$("auto-match").onchange=()=>{
  autoMatch=+$("auto-match").value;
  $("auto-completed").open=false;
  renderAutoFrames();
};
bind("apply-auto-frames",async()=>{
  const videoMatch=videoKey+"|"+autoMatch;
  const archiveId=indexedMatches.get(videoMatch);
  if (activeArchive && !archiveId && replay.videoMatch!==videoMatch) {
    throw Error("这局尚未归档。请重新扫描录屏后再加入定帧。");
  }
  if (archiveId && activeArchive?.id!==archiveId) {
    if (!await openArchived(archiveId,{keepVideo:true})) return;
  } else if (!archiveId && !activeArchive && autoReport?.matches>1 && replay.frames.length && replay.videoMatch!==videoMatch) {
    if (!confirm("载入第 "+autoMatch+" 局并替换当前时间轴？可先导出当前回放。")) return;
    const {catalog,settings,complete}=replay;
    takeReplay({...defaults(),catalog,settings,complete,title:"录屏 · 第 "+autoMatch+" 局"},true);
  }
  if (!activeArchive && autoReport?.matches>1 && replay.videoMatch!==videoMatch) {
    replay.videoMatch=videoMatch;
    replay.title="录屏 · 第 "+autoMatch+" 局";
  }
  const additions=autoFrames.filter(entry=>entry.match===autoMatch && entry.chosen &&
    !alreadyOnTimeline(entry.frame,entry.baseline)).map(entry=>structuredClone(entry.frame));
  if (!additions.length) return;
  if (replay.frames.length+additions.length>300) throw Error("每局最多保留 300 个定帧。");
  additions.forEach(normalizeFrame);
  replay.frames.push(...additions);
  replay.frames.sort((a,b)=>a.time-b.time);
  const first=Math.min(...additions.map(frame=>replay.frames.indexOf(frame)));
  invalidate(first);
  chooseFrame(first);
  $("auto-completed").open=false;
  renderAutoFrames();
  await persistArchive();
  notify("已加入 "+additions.length+" 个定帧。");
},renderAutoFrames);
bind("manual-frame",async()=>{
  const time=captureMode==="video"?$("video").currentTime:(replay.frames.at(-1)?.time??-1)+1;
  const image=captureMode==="empty"?"":await currentImage();
  openEditor(frameFromScan({marks:[],clues:[],raw:"",warnings:[]},image,time));
});
bind("cancel-frame",()=>{review=undefined;$("editor").hidden=true;});
bind("delete-frame",async()=>{
  if(review.index<0||!confirm("移除这个定帧及它记录的线索？"))return;
  const index=review.index;
  replay.frames.splice(index,1);
  for (const later of replay.frames.slice(index)) delete later.analysisChanged;
  review=undefined;$("editor").hidden=true;
  invalidate(index);chooseFrame(Math.min(index,replay.frames.length-1));
  renderAutoFrames();
  await persistArchive();
});
bind("confirm-frame",async()=>{
  const frame=review.frame;
  frame.label=$("frame-label").value.trim()||"定帧 "+(replay.frames.length+1);
  frame.time=+$("frame-time").value;
  if(!Number.isFinite(frame.time)||frame.time<0)throw Error("时间必须是非负秒数");
  normalizeFrame(frame);
  if (review.autoDraft) {
    const entry=review.autoDraft;
    const previous={...entry};
    Object.assign(entry,{frame,chosen:true,reviewed:true});
    try { await persistReviewedCandidate(entry); }
    catch (error) { Object.assign(entry,{...previous,reviewed:previous.reviewed});throw error; }
    review=undefined;
    $("editor").hidden=true;
    $("auto-completed").open=false;
    renderAutoFrames();
    notify("已校对的候选已收起，可在折叠区重新打开。");
    return;
  }
  const oldIndex=review.index;
  if(oldIndex>=0)replay.frames[oldIndex]=frame;
  else replay.frames.push(frame);
  replay.frames.sort((a,b)=>a.time-b.time);
  review=undefined;$("editor").hidden=true;
  const newIndex=replay.frames.indexOf(frame);
  for (const later of replay.frames.slice(oldIndex>=0 ? Math.min(oldIndex,newIndex) : newIndex)) delete later.analysisChanged;
  invalidate(oldIndex>=0 ? Math.min(oldIndex,newIndex) : newIndex);
  chooseFrame(newIndex);
  renderAutoFrames();
  await persistArchive();
  notify("定帧已确认。");
});
bind("add-mark",()=>{
  const [row,col]=review.position || selectedCell || [1,1];
  const known=markAt(review.frame.marks,row,col);
  const previous=markAt(reviewMarks(false),row,col);
  const anchor=known || previous || {row,col};
  const index=known ? review.frame.marks.indexOf(known) : review.frame.marks.push({row:anchor.row,col:anchor.col})-1;
  selectReviewMark(index);
  review.position=[anchor.row,anchor.col];
  renderEditor();
});
bind("add-clue",()=>{review.frame.clues.push({kind:"note",where:{}});renderEditor();});
bind("editor-picture",()=>{review.view="picture";renderReviewPicture();});
bind("editor-zoom",()=>{review.view="zoom";renderReviewPicture();});
bind("editor-bright",()=>{review.view="bright";renderReviewPicture();});
bind("editor-dim",()=>{review.view="dim";renderReviewPicture();});
bind("editor-mark-overlay",()=>{review.showMarks=review.showMarks===false;renderReviewPicture();});
bind("editor-clues-tab",()=>{review.tab="clues";renderEditor();});
bind("editor-marks-tab",()=>{review.tab="marks";renderEditor();});
$("frame-time").addEventListener("change",()=>{if (review) renderReviewPicture();});
bind("solve-all",()=>solveIndices(timelineIndices().length ? timelineIndices() : [replay.frames.length ? 0 : -1]));
bind("solve-one",()=>solveIndices([selected]));
bind("settlement-save",recordSettlement);
$("solve-proof").onchange=()=>{$("proof-budget").hidden = !$("solve-proof").checked;};
$("chart-mode").onchange=renderTimeline;
bind("verify-cell",()=>{
  cellSeconds=Math.min(20,Math.max(cellSeconds,budget())*2);
  return queryCell(true);
});
$("inspect-single").onclick=()=>{if(jointMode) setInspectionMode(false);};
$("inspect-joint").onclick=()=>{if(!jointMode) setInspectionMode(true);};
$("board-mode").onchange=renderBoard;
bind("sample-warehouses", async () => {
  const output = $("warehouse-result");
  if (currentWarehouseRequest(warehouseRequest) && warehouseRequest.completed) return;
  const request = warehouseRequest = {replay, index:selected, epoch};
  output.textContent = "正在核验摆法…";
  try {
    const result = await api("distribution", {replay:solverInput(), index:selected, seconds:6});
    if (request !== warehouseRequest || !currentWarehouseRequest(request)) return;
    if (result.status !== "SAMPLED") {
      output.textContent = result.status === "INFEASIBLE" ? "当前图鉴与已采用线索无可行摆法，请核对线索。" :
        result.status === "SIZE_LIMIT" ? "当前图鉴和线索超出计算规模。" : "本次未算出可行仓，可重试。";
      return;
    }
    const prices = result.count === 1 ? "仅找到 1 张仓，总价 " + num(result.min) :
      `去重后 ${result.count} 张仓 · 中位价 ${num(result.p50)} · 中间一半 ${num(result.p25)} – ${num(result.p75)} · 样本范围 ${num(result.min)} – ${num(result.max)}`;
    const diversity = result.seeds === 1 && result.count > 1 ? "。只解出一种摆法，价格差来自可互换的藏品" : "";
    const scope = result.extent_basis === "packed" ? "以连续占满的区域为估价范围。" : "";
    output.textContent = scope + prices + diversity + (result.composition_fallback ? "。参考件数与占格无法同时满足，已仅按硬线索取样。" : "");
    request.completed = true;
  } catch (error) {
    if (request === warehouseRequest && currentWarehouseRequest(request)) output.textContent = error.message;
  }
});

bind("hidden-grade-check", async () => {
  const frame = selected, generation = epoch, current = replay;
  const grade = $("hidden-grade").value;
  const result = await api("hidden-grade", {replay:solverInput(),index:frame,grade,seconds:4});
  if (frame !== selected || current !== replay || generation !== epoch || grade !== $("hidden-grade").value) return;
  function verdict(row) {
    if (row.layout) return `可行（整仓 ${num(row.value)}）`;
    return row.status === "INFEASIBLE" ? "已证明不可行" : "限时内未判定";
  }
  $("hidden-grade-result").textContent = `未定位区有 ${grade} 级：${verdict(result.present)}。没有 ${grade} 级：${verdict(result.absent)}。`;
});
$("hidden-grade").onchange = () => { $("hidden-grade-result").textContent = ""; };
bind("refresh-windows",async()=>{
  const windows=await api("windows");
  $("windows").innerHTML=optionList(Object.fromEntries(windows.map(w=>[w.id,w.title])),"","选择窗口");
});
async function captureWindow(mode) {
  const feedback = $("capture-feedback");
  feedback.hidden = false;
  const windowId=+$("windows").value;
  const active=structuredClone(profile);
  active.capture.pages=+$("pages").value;
  const show = message => {feedback.textContent = message;};
  let returned;
  let poll;
  try {
    if(!windowId)throw Error("请先刷新并选择窗口。");
    if(mode==="catalog" && active.capture.pages<2)throw Error("多页扫描至少需要 2 页。诊断时可点「测试拖动一次」。");
    show("请在倒计时内切换到选中的游戏窗口。");
    notify(feedback.textContent);
    if (mode==="wheel_catalog") {
      $("stop-wheel").hidden=false;
      poll=setInterval(async()=>{
        try {
          const status = await api("catalog-progress");
          if (status.message && poll!==undefined) show(status.message);
        } catch {}
      },700);
    }
    returned=await api("capture",{window:windowId,profile:active,mode});
  } catch (error) {
    show(error.message);
    throw error;
  } finally {
    clearInterval(poll);
    poll=undefined;
    $("stop-wheel").hidden=true;
  }
  showCatalogCapture(returned.image);
  const summary = ["已截图 "+returned.screenshots+" 张"];
  const lastScroll=returned.scrolls?.at(-1);
  if (lastScroll) summary.push("滚轮 "+returned.scrolls.length+" 次 · 图鉴区内坐标 "+lastScroll.position.join(", "));
  if (mode==="wheel_catalog") summary.push(returned.warnings.at(-1));
  for (const [index,drag] of (returned.drags || []).entries()) {
    const method = {screen_position:"屏幕坐标",relative_input:"相对移动"}[drag.movement] || "绝对鼠标输入";
    summary.push(`拖动 ${index+1} · ${method} · Windows 回读 (${drag.start.join(", ")}) → (${drag.end.join(", ")}) · 图鉴区域变化 ${drag.changed_percent}%`);
  }
  show(summary.join("\n"));
  if (mode==="test_drag") {
    notify("拖动测试完成，详情见采集诊断。");
    return;
  }
  if(mode==="catalog" || mode==="wheel_catalog")addScan(returned.records,returned.warnings,returned.elapsed_ms);
  else {
    const result=await api("catalog",{image:returned.image,profile:active});
    addScan(result.records,result.warnings,result.elapsed_ms);
  }
}

function showCatalogCapture(encoded) {
  const image=imageData(encoded);
  if (!image) return;
  $("catalog-preview").src=image;
  $("catalog-preview").hidden=false;
  $("calibrate-catalog").hidden=false;
  $("download-capture").hidden=false;
}

bind("capture-window",()=>captureWindow("image"));
bind("test-drag",()=>captureWindow("test_drag"));
bind("scan-window",()=>captureWindow("catalog"));
bind("scan-wheel",()=>captureWindow("wheel_catalog"));
bind("stop-wheel",async()=>{
  await api("catalog-stop",{});
  notify("已请求停止，正在保留已采集的卡片。");
});
bind("last-catalog-scan",async()=>{
  const previous=await api("last-catalog-scan");
  if (!previous) throw Error("还没有自动滚轮采集结果。");
  showCatalogCapture(previous.image);
  addScan(previous.records,previous.warnings,previous.elapsed_ms);
});
bind("download-capture",()=>{
  const link = Object.assign(document.createElement("a"),{href:$("catalog-preview").src,download:"auction-capture.png"});
  link.click();
});
bind("clear-scan",()=>{scans=[];renderCatalog();});
bind("apply-scan",()=>{
  const chosen=scans.filter(s=>s.chosen);
  if(!chosen.length)throw Error("请先勾选校对后的条目。");
  const combined=validateItems([...catalogDraft,...assignScanIds(chosen,catalogDraft)]);
  const add=combined.slice(catalogDraft.length);
  add.forEach(item=>addGlyph(item.category,item.glyph));
  scans=scans.filter(s=>!s.chosen);
  replaceCatalog(combined);
  notify("已加入 "+add.length+" 件图鉴条目。");
});
bind("add-item",()=>{
  catalogDraft.push({id:"item-"+uid().slice(0,7)});renderCatalog();
});
bind("catalog-browse",()=>{catalogMode="browse";renderCatalog();});
bind("catalog-edit",()=>{catalogMode="edit";renderCatalog();});
bind("catalog-more",()=>{catalogLimit+=48;renderCatalogCards();});
for(const id of ["catalog-category","catalog-rarity","catalog-query"]) {
  $(id).oninput=()=>{catalogLimit=48;renderCatalogCards();};
}
$("catalog-category").innerHTML=optionList(categories,"","全部品类");
$("catalog-rarity").innerHTML=optionList(rarities,"","全部品质");
bind("apply-catalog",()=>{replaceCatalog(validateItems(catalogDraft));notify("图鉴修改已应用。");});
$("catalog-complete").onchange=()=>{
  replay.complete=$("catalog-complete").checked;
  if (activeArchive) archiveDirty=true;
  sessionClean=false;
};
bind("upload-calibration",()=>$("cal-file").click());
bind("calibrate-frame",async()=>openCalibration(await currentImage(true),"frame"));
bind("use-replay-image",async()=>openCalibration(await currentImage(true),"frame"));
function openCatalogCalibration() {
  return openCalibration(imageData($("catalog-preview").src),"catalog");
}
bind("calibrate-catalog",openCatalogCalibration);
bind("use-catalog-image",openCatalogCalibration);
bind("cal-preview",()=>calibration.preview(api,templates));
bind("apply-config",()=>{
  profile = calibration.validated();
  calibration.applied = profile;
  $("pages").value = profile.capture.pages;
  notify("已应用识别配置。点击「保存本机」可保留到下次启动。");
});
bind("apply-rules",()=>{
  const rows = $("rule-rows").valueAsNumber, cols = $("rule-cols").valueAsNumber;
  const min_items = $("rule-min").valueAsNumber;
  if (!Number.isInteger(rows) || !Number.isInteger(cols) || rows<1 || cols<1 || rows*cols>120)
    throw Error("棋盘必须为正整数尺寸，且最多 120 格");
  if (!Number.isInteger(min_items) || min_items<0 || min_items>rows*cols) throw Error("最少件数须在棋盘容量以内");
  const exclude = {};
  for (const input of $("rule-exclusions").querySelectorAll("[data-filter]")) {
    const key = input.dataset.filter;
    const parts = input.value.split(/[,，]/).map(value=>value.trim()).filter(Boolean);
    if (!parts.length) continue;
    const numeric = ["areas","values","widths","heights"].includes(key);
    if (numeric && parts.some(value=>!/^[0-9]+$/.test(value))) throw Error(ruleFilters[key]+"请填写整数");
    if (key==="rarities" && parts.some(value=>!rarities.includes(value))) throw Error("品质须为 C、B、A、S 或 Z");
    exclude[key] = numeric ? parts.map(Number) : parts;
  }
  replay.settings = {...replay.settings,rows,cols,min_items,prefix:$("rule-prefix").checked,exclude,
    valuation_prior:$("rule-valuation-prior").value};
  const inside=([r,c])=>r<=rows && c<=cols;
  if (selectedCell && !inside(selectedCell)) selectedCell=undefined;
  jointCells=jointCells.filter(inside);
  invalidate();
  notify("已应用求解规则。");
});
bind("reset-config",()=>{calibration.setProfile(structuredClone(factoryProfile));notify("已载入识别预设，应用后生效。");});
bind("reset-glyphs",()=>{templates={};renderSetup();});
bind("reset-clue-templates",()=>renderClueTemplates(factoryClueTerms));
bind("try-clue-template",()=>tryClueTemplates());
bind("apply-clue-templates",async()=>{
  const terms=await tryClueTemplates();
  profile.clues.match_terms=terms;
  if (calibration.draft) calibration.draft.clues.match_terms=structuredClone(terms);
  notify("线索模板已应用。点击「保存本机」可保留到下次启动。");
});
window.addEventListener("resize",()=>{if(activePage==="replay")drawChart();});
document.fonts.ready.then(()=>{if(activePage==="replay")drawChart();});

const startup = (async function start() {
  try {
    if (liveOnly) return;
    const [config,saved,matchingTerms]=await Promise.all([api("config"),api("session"),api("clue-templates")]);
    factoryProfile=config;
    factoryClueTerms=matchingTerms;
    profile=saved?.profile||structuredClone(config);
    templates=saved?.templates||{};
    $("pages").value=profile.capture.pages;
    const requestedArchive=new URLSearchParams(location.search).get("archive");
    if (/^[0-9a-f]{24}$/.test(requestedArchive || "")) {
      if (await openArchived(requestedArchive)) return;
    }
    if(saved?.replay) {
      if (saved.libraryId) {
        try { if (await openArchived(saved.libraryId,{navigate:false})) return; }
        catch (error) { notify(error.message,true); }
      }
      takeReplay(saved.replay,false,false);
      restoreResults(saved.results);
      sessionClean=true;
    }
    else renderReplay();
  } catch(error) {notify(error.message,true);}
})();
