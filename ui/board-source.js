"use strict";

bind("read-live-board", async () => {
  if (review) throw Error("请先确认或取消正在校对的定帧。");
  const generation=epoch;
  const payload=await api("latest-live-board");
  if (generation!==epoch || review) return;
  if (payload?.archiveId) {
    if (await openArchived(payload.archiveId)) chooseFrame(replay.frames.length-1);
    return;
  }
  if (!payload?.replay?.frames?.length) throw Error("实时草稿还没有线索帧。");
  if (activeArchive && (archiveDirty || archiveWrite)) await persistArchive();
  if (!activeArchive && !sessionClean && !confirm("打开最近采集的棋盘会替换当前未保存的工作区。继续？")) return;
  profile=payload.profile || profile;
  templates=payload.templates || {};
  takeReplay(payload.replay);
  restoreResults(payload.results);
  chooseFrame(replay.frames.length-1);
  sessionClean=true;
  notify("已打开实时草稿的最新一帧。可读取画面中的物品轮廓。");
});

bind("read-board-items", async () => {
  if (review || draftPreview) throw Error("请先确认当前候选定帧，或选择时间轴上的一帧。");
  const owner=replay, index=selected, generation=epoch, frame=replay.frames[index];
  const image=await currentImage(true);
  const existing=frame?.image===image;
  const time=captureMode==="video" ? $("video").currentTime : (replay.frames.at(-1)?.time ?? -1)+1;
  const draft=existing ? structuredClone(frame) : frameFromScan({marks:[],clues:[],raw:"",warnings:[]},image,time);
  notify("正在读取棋盘轮廓…");
  const output=existing && !replay.catalog.length && frame.boardLayout && Array.isArray(frame.boardSuggestions)
    ? {boardLayout:frame.boardLayout,marks:frame.boardSuggestions,warnings:frame.warnings || [],
       detectedOccupied:frame.detectedOccupied}
    : await api("board-image",{image,profile,templates,catalog:replay.catalog,phase:existing ? frame.phase : ""});
  if (owner!==replay || index!==selected || generation!==epoch || review || (captureMode==="image" && image!==frameImage)) return;
  if (!output.boardLayout) throw Error(output.warnings?.join(" ") || "无法定位棋盘，请检查识别选区。");
  const {grid}=output.boardLayout;
  if (grid[0]!==replay.settings.rows || grid[1]!==replay.settings.cols)
    throw Error("识别区域的行列数与对局设置不符，请先核对棋盘尺寸。");
  draft.boardLayout=output.boardLayout;
  if (Number.isInteger(output.detectedOccupied)) draft.detectedOccupied=output.detectedOccupied;
  if (output.phase==="settlement") {
    draft.phase="settlement";
    if (!existing) draft.label="结算 · 物品轮廓";
  }
  const previous=existing ? replay.frames.slice(0,index) : replay.frames.filter(f=>f.time<=time);
  const known=combineReviewMarks(previous,draft);
  const merged=new Map(draft.marks.map(m=>[positionKey(m),m]));
  let conflicts=0;
  for (const raw of output.marks) {
    const suggestion=visibleMark(raw);
    const key=positionKey(suggestion);
    const earlier=markAt(known,suggestion.row,suggestion.col);
    const overlap=known.some(m=>positionKey(m)!==key && markAt([suggestion],m.row,m.col));
    if (overlap || (earlier && positionKey(earlier)!==key)) {
      conflicts++;
      continue;
    }
    const confirmed=mergeVisibleMarks(earlier,merged.get(key) || {});
    merged.set(key,mergeVisibleMarks(suggestion,confirmed));
  }
  draft.marks=[...merged.values()];
  delete draft.boardSuggestions;
  draft.warnings=[...new Set([...(draft.warnings || []),...output.warnings])];
  if (conflicts) draft.warnings.push(conflicts+" 处建议与已有标记重叠，已保留原标记供核对。");
  openEditor(draft,existing ? index : -1);
  review.tab="marks";
  renderEditor();
  notify("请对照原图核对物品位置和轮廓，再点「确认定帧」。");
});

$("board-occupied-use").addEventListener("change", event=>{
  if (!review || !Number.isInteger(review.frame.detectedOccupied)) return;
  const frame=review.frame;
  const clue=frame.clues.find(entry=>entry.source?.origin==="settlement_grid");
  if (clue) clue.enabled=event.target.checked;
  else if (event.target.checked) frame.clues.push({id:uid(),kind:"cells",where:{},value:frame.detectedOccupied,
    enabled:true,source:{origin:"settlement_grid",phase:"settlement"},text:"已核对结算棋盘的总占格"});
  renderEditor();
});

// The still image uses object-fit:contain; the black letterbox is outside the grid.
$("still").addEventListener("click", event => {
  const frame=replay.frames[selected], img=event.currentTarget, layout=frame?.boardLayout;
  if (draftPreview || !frame || captureMode!=="image" || frame.image!==frameImage) return;
  if (!layout) {
    notify("先点「读取物品轮廓」并确认定帧，即可在原图上点选物品。");
    return;
  }
  if (layout.grid?.[0]!==replay.settings.rows || layout.grid?.[1]!==replay.settings.cols) return;
  const rect=img.getBoundingClientRect();
  const scale=Math.min(rect.width/img.naturalWidth,rect.height/img.naturalHeight);
  if (!(scale>0) || !Number.isFinite(scale)) return;
  const width=img.naturalWidth*scale, height=img.naturalHeight*scale;
  const [x,y,w,h]=layout.region, [rows,cols]=layout.grid;
  const px=(event.clientX-rect.left-(rect.width-width)/2)*layout.reference[0]/width;
  const py=(event.clientY-rect.top-(rect.height-height)/2)*layout.reference[1]/height;
  if (px<x || py<y || px>=x+w || py>=y+h) return;
  const row=Math.floor((py-y)*rows/h)+1, col=Math.floor((px-x)*cols/w)+1;
  $("board").querySelector(`[data-cell="${row},${col}"]`)?.click();
  document.querySelector(".inspection").scrollIntoView({block:"nearest",behavior:"smooth"});
});
