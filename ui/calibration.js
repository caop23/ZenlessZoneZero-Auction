"use strict";

const cardFields = {
  category:"品类文字", price:"价格文字", price_fallback:"价格备用区域", icon:"藏品缩略图",
  rarity_sample:"品质取色", glyph:"品类图标"
};
const calibrationTargets = {
  frame: {board:"棋盘", clues:"线索文字"},
  catalog: {first_card:"首张图鉴卡片", next_column:"右侧卡片起点", next_row:"下一行卡片起点",
    clip_top:"卡片区上界", clip_bottom:"卡片区下界", ...cardFields, shape_lattice:"轮廓取样格"},
  scroll: {start:"滑动起点", end:"滑动终点"}
};
const pointTargets = new Set(["next_column","next_row","start","end"]);
const lineTargets = new Set(["clip_top","clip_bottom"]);
const calibrationParameters = {
  frame: [
    ["board.enabled","识别棋盘","checkbox"], ["clues.enabled","识别线索","checkbox"],
    ["clues.stage_cards","按三个阶段识别卡片","checkbox"],
    ["board.grid.0","棋盘行数",1,10,1], ["board.grid.1","棋盘列数",1,12,1],
    ["board.fill_min","灰色底色阈值",0,255,1], ["board.color_fill_min","彩色底色阈值",0,255,1],
    ["board.gap_min","轮廓分隔阈值",0,255,1]
  ],
  catalog: [
    ["catalog.rows","最多扫描行数",1,30,1], ["catalog.cols","最多扫描列数",1,12,1],
    ["catalog.shape_lattice.4","轮廓取样边长",2,12,1]
  ],
  scroll: [
    ["capture.pages","默认扫描页数",1,30,1], ["capture.delay","切换窗口等待（秒）",0,10,0.1],
    ["capture.duration","单次拖动（秒）",0.08,2,0.01], ["capture.settle","每页停顿（秒）",0.1,6,0.05]
  ]
};

class CalibrationEditor {
  constructor() {
    const get = id => document.getElementById(id);
    this.stage = get("cal-stage");
    this.svg = get("cal-overlay");
    this.picture = get("cal-image");
    this.modeControl = get("cal-mode");
    this.targetControl = get("cal-target");
    this.redraw = get("cal-redraw");
    this.parameters = get("cal-params");
    this.result = get("cal-result");
    this.version = 0;
    this.targetByMode = {frame:"board", catalog:"first_card", scroll:"start"};
    this.modeControl.onchange = () => this.switchMode(this.modeControl.value);
    this.targetControl.onchange = () => {
      this.targetByMode[this.mode] = this.targetControl.value;
      this.resetRedraw();
      this.render();
    };
    get("cal-zoom").onchange = event => {
      this.stage.style.width = Number(event.target.value) * 100 + "%";
    };
    this.redraw.onclick = () => this.redraw.setAttribute("aria-pressed", String(!this.drawingNew));
    this.svg.addEventListener("pointerdown", event => this.begin(event));
    this.svg.addEventListener("pointermove", event => this.move(event));
    this.svg.addEventListener("pointerup", event => this.finish(event));
    this.svg.addEventListener("pointercancel", event => this.finish(event, true));
    this.svg.addEventListener("keydown", event => this.handleKey(event));
    for (const [id,key] of [["cal-tesseract","tesseract"],["cal-language","language"]]) {
      get(id).oninput = event => {
        this.draft[key] = event.target.value.trim();
        this.edited();
      };
    }
  }

  get mode() {return this.modeControl.value;}
  get target() {return this.targetByMode[this.mode];}
  get drawingNew() {return this.redraw.getAttribute("aria-pressed") === "true";}
  resetRedraw() {this.redraw.setAttribute("aria-pressed","false");}

  setProfile(profile) {
    if (profile === this.applied) return;
    this.applied = profile;
    this.draft = structuredClone(profile);
    const {catalog,board} = this.draft;
    catalog.price_fallback ||= [...catalog.price];
    board.color_fill_min ??= 31;
    board.gap_min ??= 15;
    document.getElementById("cal-tesseract").value = profile.tesseract || "";
    document.getElementById("cal-language").value = profile.language || "chi_sim+eng";
    this.edited();
    this.switchMode(this.mode);
  }

  async setImage(data, mode) {
    const check = new Image();
    check.src = data;
    await check.decode();
    this.image = data;
    this.picture.src = data;
    document.getElementById("cal-empty").hidden = true;
    document.getElementById("cal-scroll").hidden = false;
    this.edited();
    this.switchMode(mode || this.mode);
  }

  switchMode(mode) {
    this.modeControl.value = mode;
    const entries = Object.entries(calibrationTargets[mode]);
    if (mode === "frame" && this.draft?.clues.stage_cards) entries[1][1] = "三张线索卡片外框";
    this.targetControl.replaceChildren(...entries.map(([key,label]) => new Option(label,key)));
    this.targetControl.value = this.target;
    this.resetRedraw();
    this.edited();
    this.renderParameters();
    this.render();
  }

  edited() {
    this.version++;
    this.detections = [];
    this.result.textContent = "点击「试识别」检查当前配置。";
  }

  renderParameters() {
    this.parameters.replaceChildren(...calibrationParameters[this.mode].map(([path,label,min,max,step]) => {
      const pieces = path.split(".");
      const key = pieces.pop();
      const group = pieces.reduce((value, part) => value[part], this.draft);
      const wrapper = document.createElement("label");
      const input = document.createElement("input");
      if (min === "checkbox") {
        input.type = "checkbox";
        input.checked = group[key];
        wrapper.append(input, label);
      } else {
        input.type = "number";
        input.min = min;
        input.max = max;
        input.step = step;
        input.value = group[key];
        wrapper.append(label,input);
      }
      input.onchange = () => {
        if (input.type === "checkbox") group[key] = input.checked;
        else if (input.value !== "" && input.checkValidity()) group[key] = Number(input.value);
        else input.value = group[key];
        if (path === "clues.stage_cards") this.switchMode("frame");
        else {
          this.edited();
          this.render();
        }
      };
      return wrapper;
    }));
  }

  geometry(key, profile = this.draft) {
    const {catalog, capture} = profile;
    const [x,y] = catalog.first_card;
    if (key === "board" || key === "clues") return profile[key].region;
    if (key === "first_card") return catalog.first_card;
    if (key === "next_column") return [x + catalog.stride[0], y];
    if (key === "next_row") return [x, y + catalog.stride[1]];
    if (lineTargets.has(key)) return [0,catalog[key]];
    if (key === "start" || key === "end") return capture[key];
    if (key === "shape_lattice") {
      const [dx,dy,sx,sy,n] = catalog.shape_lattice;
      return [x+dx,y+dy,sx*(n-1),sy*(n-1)];
    }
    const [dx,dy,w,h] = catalog[key];
    return [x+dx,y+dy,w,h];
  }

  putGeometry(key, bounds, original) {
    const {catalog, capture} = this.draft;
    const [x,y,w,h] = bounds;
    const [left,top,width,height] = catalog.first_card;
    if (key === "board" || key === "clues") {
      this.draft[key].region = bounds;
    } else if (key === "first_card") {
      const prior = original.catalog;
      const sx = w / prior.first_card[2], sy = h / prior.first_card[3];
      catalog.first_card = bounds;
      for (const field of Object.keys(cardFields)) {
        catalog[field] = prior[field].map((n,i) => Math.round(n * (i % 2 ? sy : sx)));
        catalog[field][2] = Math.max(1,catalog[field][2]);
        catalog[field][3] = Math.max(1,catalog[field][3]);
      }
      const previous = prior.shape_lattice;
      catalog.shape_lattice = [previous[0]*sx,previous[1]*sy,previous[2]*sx,previous[3]*sy,previous[4]];
    } else if (key === "next_column") catalog.stride[0] = Math.max(1,x-left);
    else if (key === "next_row") catalog.stride[1] = Math.max(1,y-top);
    else if (lineTargets.has(key)) catalog[key] = y;
    else if (key === "start" || key === "end") capture[key] = bounds;
    else if (key === "shape_lattice") {
      const n = catalog.shape_lattice[4];
      catalog.shape_lattice = [x-left,y-top,w/(n-1),h/(n-1),n];
    } else {
      catalog[key] = [x-left,y-top,Math.min(w,width),Math.min(h,height)];
    }
  }

  limits() {
    const [w,h] = this.draft.reference;
    return this.target in cardFields || this.target === "shape_lattice" ? this.draft.catalog.first_card :
      [0,0,w,h];
  }

  element(name, attrs, parent = this.svg) {
    const node = document.createElementNS("http://www.w3.org/2000/svg",name);
    for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
    parent.append(node);
    return node;
  }

  rectangle(bounds, css, action) {
    const [x,y,w,h] = bounds;
    const shape = this.element("rect",{x,y,width:w,height:h,class:css});
    if (action) shape.dataset.action = action;
    return shape;
  }

  line(x1,y1,x2,y2,css) {
    return this.element("line",{x1,y1,x2,y2,class:css});
  }

  render() {
    if (!this.draft) return;
    const [width,height] = this.draft.reference;
    this.svg.setAttribute("viewBox",`0 0 ${width} ${height}`);
    this.svg.replaceChildren();
    const available = Boolean(this.image);
    const shape = this.geometry(this.target);
    const isRect = shape.length === 4;
    this.redraw.hidden = !isRect;
    this.redraw.disabled = !available;
    const preview = document.getElementById("cal-preview");
    preview.disabled = !available;
    preview.textContent = this.mode === "scroll" ? "检查轨迹" : "试识别";
    document.getElementById("cal-position").textContent = available ?
      (isRect ? `(${Math.round(shape[0])}, ${Math.round(shape[1])}) · ${Math.round(shape[2])} × ${Math.round(shape[3])}` :
        lineTargets.has(this.target) ? `纵坐标 ${shape[1]}` : `(${shape.join(", ")})`) : "";
    document.getElementById("cal-help").textContent = !available ? "导入截图后即可标定。" :
      this.target === "shape_lattice" ? "框选轮廓网格的左上取样点到右下取样点，可放大后微调。" :
      isRect ? "拖动框内移动，拖动四角缩放。点「重画选区」可从头框选。" :
      lineTargets.has(this.target) ? "在截图上点击或拖动，指定完整图鉴卡片的可见边界。" :
      "在截图上点击或拖动，设置此点。方向键可微调。";
    if (!available) return;
    const {catalog,board,capture} = this.draft;
    if (this.mode === "frame") {
      for (const target of ["board","clues"]) {
        if (this.draft[target].enabled || target === this.target) this.rectangle(this.geometry(target),"roi");
      }
      if (board.enabled || this.target === "board") {
        const [x,y,w,h] = board.region, [rows,cols] = board.grid;
        for (let r=1;r<rows;r++) this.line(x,y+h*r/rows,x+w,y+h*r/rows,"board-grid");
        for (let c=1;c<cols;c++) this.line(x+w*c/cols,y,x+w*c/cols,y+h,"board-grid");
      }
    }
    if (this.mode === "catalog") {
      const [x,y,w,h] = catalog.first_card, [dx,dy] = catalog.stride;
      this.line(x,catalog.clip_top,Math.min(width,x+dx*(catalog.cols-1)+w),catalog.clip_top,"guide");
      this.line(x,catalog.clip_bottom,Math.min(width,x+dx*(catalog.cols-1)+w),catalog.clip_bottom,"guide");
      for (let r=0;r<catalog.rows;r++) for (let c=0;c<catalog.cols;c++) {
        const left=x+c*dx, top=y+r*dy;
        if (left+w<=width && top>=catalog.clip_top && top+h<=catalog.clip_bottom) this.rectangle([left,top,w,h],"roi");
      }
      if (this.target in cardFields || this.target === "shape_lattice") this.rectangle(catalog.first_card,"roi");
    }
    if (this.mode === "scroll") {
      this.line(...capture.start,...capture.end,"guide");
      for (const [label,[x,y]] of [["起点",capture.start],["终点",capture.end]]) {
        this.element("circle",{cx:x,cy:y,r:5,class:"pin"});
        this.element("text",{x:x+9,y:y-8}).textContent = label;
      }
    }
    if (isRect) {
      this.rectangle(shape,"active","move");
      const [x,y,w,h] = shape;
      for (const [a,b,side] of [[x,y,"nw"],[x+w,y,"ne"],[x,y+h,"sw"],[x+w,y+h,"se"]]) {
        const handle = this.element("circle",{cx:a,cy:b,r:5,class:"grip"});
        handle.dataset.action = side;
      }
      if (this.target === "shape_lattice") {
        const [, ,sx,sy,n] = catalog.shape_lattice;
        for (let r=0;r<n;r++) for (let c=0;c<n;c++)
          this.element("circle",{cx:x+c*sx,cy:y+r*sy,r:2,class:"pin","pointer-events":"none"});
      }
    } else if (lineTargets.has(this.target)) this.line(0,shape[1],width,shape[1],"active");
    else this.element("circle",{cx:shape[0],cy:shape[1],r:7,class:"pin"});
    for (const shape of this.detections || []) this.rectangle(shape,"detected");
  }

  cursor(event) {
    const area = this.svg.getBoundingClientRect();
    const [w,h] = this.draft.reference;
    const [left,top,width,height] = this.limits();
    return [Math.round(Math.max(left,Math.min(left+width,(event.clientX-area.left)*w/area.width))),
      Math.round(Math.max(top,Math.min(top+height,(event.clientY-area.top)*h/area.height)))];
  }

  begin(event) {
    if (!this.image || event.button !== 0 || this.drag) return;
    event.preventDefault();
    this.svg.focus({preventScroll:true});
    const original = structuredClone(this.draft), shape = this.geometry(this.target), origin = this.cursor(event);
    const action = shape.length === 2 ? "point" : this.drawingNew ? "draw" : event.target.dataset.action || "draw";
    this.drag = {id:event.pointerId, original, shape:[...shape], origin, action};
    this.svg.setPointerCapture(event.pointerId);
    this.edited();
    if (action === "point") this.move(event);
  }

  move(event) {
    if (this.drag?.id !== event.pointerId) return;
    const {origin,shape,action,original} = this.drag;
    const [a,b] = this.cursor(event);
    const [left,top,width,height] = this.limits();
    const right=left+width, bottom=top+height;
    const [x,y,w,h] = shape;
    const minSize = this.target === "board" ? 60 : this.target === "first_card" ? 12 : 2;
    const clamp = (value,lo,hi) => Math.min(Math.max(value,lo),hi);
    let updated;
    if (action === "point") {
      updated = [Math.min(a,right-1),lineTargets.has(this.target)?b:Math.min(b,bottom-1)];
    } else if (action === "move") {
      updated = [clamp(x+a-origin[0],left,right-w),clamp(y+b-origin[1],top,bottom-h),w,h];
    } else if (action === "draw") {
      const newX = Math.min(a,origin[0]), newY = Math.min(b,origin[1]);
      if (Math.abs(a-origin[0]) < minSize || Math.abs(b-origin[1]) < minSize) return;
      updated = [newX,newY,Math.abs(a-origin[0]),Math.abs(b-origin[1])];
    } else {
      const west=action.endsWith("w"), north=action.startsWith("n");
      const newX=west?Math.min(a,x+w-minSize):x, newY=north?Math.min(b,y+h-minSize):y;
      updated = [newX,newY,(west?x+w:Math.max(x+minSize,a))-newX,
        (north?y+h:Math.max(y+minSize,b))-newY];
    }
    this.putGeometry(this.target,updated,original);
    this.render();
  }

  finish(event, cancelled = false) {
    if (this.drag?.id !== event.pointerId) return;
    if (cancelled) this.draft = this.drag.original;
    else this.move(event);
    this.drag = undefined;
    this.resetRedraw();
    if (cancelled) this.renderParameters();
    this.render();
  }

  handleKey(event) {
    const vectors = {ArrowLeft:[-1,0], ArrowRight:[1,0], ArrowUp:[0,-1], ArrowDown:[0,1]};
    if (!vectors[event.key] || !this.image || this.drag) return;
    event.preventDefault();
    const delta = event.shiftKey ? 10 : 1, [dx,dy] = vectors[event.key];
    const [left,top,width,height] = this.limits();
    const [x,y,w,h] = this.geometry(this.target);
    const changed = [Math.max(left,Math.min(left+width-(w||1),x+dx*delta)),
      Math.max(top,Math.min(top+height-(h||1),y+dy*delta))];
    if (w !== undefined) changed.push(w,h);
    this.putGeometry(this.target,changed,structuredClone(this.draft));
    this.edited();
    this.render();
  }

  validated() {
    const config = structuredClone(this.draft);
    const [w,h] = config.reference;
    function checkRect(name, values, width, height, min = 1) {
      const [x,y,dx,dy] = values;
      if (![x,y,dx,dy].every(Number.isFinite) || x < 0 || y < 0 ||
          dx < min || dy < min || x+dx > width || y+dy > height) throw Error(name+"超出画面，或选区太小");
    }
    if (config.board.enabled) checkRect("棋盘",config.board.region,w,h,60);
    if (config.clues.enabled) checkRect("线索文字",config.clues.region,w,h);
    const c = config.catalog, [left, ,cw,ch] = c.first_card;
    checkRect("首张图鉴卡片",c.first_card,w,h);
    for (const [key,name] of Object.entries(cardFields)) checkRect(name,c[key],cw,ch);
    if (left+c.stride[0]*(c.cols-1)+cw>w) throw Error("图鉴卡片列超出截图，请校对列数和右侧卡片起点");
    if (c.clip_top<0 || c.clip_bottom>h || c.clip_top>=c.clip_bottom) throw Error("图鉴卡片可见区的上下界无效");
    const [lx,ly,sx,sy,n] = c.shape_lattice;
    checkRect("轮廓取样格",[lx,ly,sx*(n-1),sy*(n-1)],cw,ch);
    for (const [x,y] of [config.capture.start,config.capture.end]) {
      if (x<0 || y<0 || x>=w || y>=h) throw Error("滑动点超出截图");
    }
    return config;
  }

  async preview(api, templates) {
    if (!this.image) throw Error("请先选择标定截图");
    if (this.mode === "scroll") {
      const {start,end} = this.draft.capture;
      this.showResult("滑动轨迹 "+start.join(", ")+" → "+end.join(", ")+"。");
      return;
    }
    const config = this.validated(), version = this.version;
    this.showResult("正在识别…");
    let out;
    try {
      out = await api(this.mode === "catalog" ? "catalog" : "frame",{image:this.image,profile:config,templates});
    } catch (error) {
      if (this.version === version) this.showResult(error.message);
      throw error;
    }
    if (this.version !== version) return;
    const lines = [...(out.warnings || [])];
    if (this.mode === "catalog") {
      const unconfirmed = out.records.filter(item=>item.value==null).length;
      lines.push("图鉴卡片 "+out.records.length+" 张" +
        (unconfirmed ? " · "+unconfirmed+" 张价格待校对" : "") +
        (Number.isFinite(out.elapsed_ms) ? " · 识别 "+(out.elapsed_ms/1000).toFixed(2)+" 秒" : ""));
      const [iw,ih] = out.reference || config.reference, [cw,ch] = config.reference;
      this.detections = out.records.map(item=>{
        const [x,y,w,h] = item.bounds;
        return [x*cw/iw,y*ch/ih,w*cw/iw,h*ch/ih];
      });
      for (const item of out.records) {
        const price = item.value==null ? "" : "  "+item.value.toLocaleString("zh-CN");
        lines.push(`第 ${item.row} 行第 ${item.column} 列  ${item.category || "品类未知"}  ${item.rarity || "品质未知"}${price}${item.warnings.length?" · "+item.warnings.join("、"):""}`);
      }
    } else {
      if (out.phase_text) lines.push("阶段标题 OCR · "+out.phase_text);
      lines.push("棋盘标记 "+out.marks.length+" 处 · 线索候选 "+out.clues.length+" 条");
      const timing = out.timing_ms;
      if (timing) lines.push(`总耗时 ${timing.total} ms · 标题 ${timing.phase ?? "—"} · 卡片 ${timing.cards} · 棋盘 ${timing.board}`);
      const [x,y,w,h] = config.board.region, [rows,cols] = config.board.grid;
      this.detections = out.marks.map(m=>[x+(m.col-1)*w/cols,y+(m.row-1)*h/rows,(m.width||1)*w/cols,(m.height||1)*h/rows]);
      if (out.raw) lines.push("",out.raw);
    }
    this.showResult(lines.join("\n"));
    this.render();
  }

  showResult(text) {
    this.result.textContent = text;
    this.result.closest("details").open = true;
  }
}
