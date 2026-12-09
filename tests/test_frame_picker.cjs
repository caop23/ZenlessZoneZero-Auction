const assert=require("node:assert/strict");
const {test}=require("node:test");
const {CandidateTracker,periodicCells,groupFlashes,analyzeFlashes,changedMarks,analysisIndices,latestCardReading,preferredGameWindow}=require("../ui/frame-picker.js");
const {extremeTargetNotes}=require("../ui/frame-picker.js");

test("an unlocated extreme uses only corroborated card text and evidence through the selected frame",()=>{
  const proof={readings:["随机显示1件最高品质藏品的轮廓。","随机显示1件最高品质藏品的轮廓"]};
  const first={kind:"extreme",metric:"rarity",text:proof.readings[0],revealed:["shape"],enabled:false,source:{phase:"purchase",card:2}};
  const card={...first,source:{...first.source,textEvidence:proof},live_status:"正文已确认，位置待识别"};
  const frame=(time,clue)=>({time,phase:"purchase",clues:[clue],analysisChanged:false});
  const a=frame(1,first), b=frame(2,card), c=frame(3,{...card,enabled:true,targets:[[2,1]]});
  const marks=[{row:1,col:1,rarity:"S"}], red={row:1,col:2,rarity:"Z"};
  const notes=(fs,ms)=>extremeTargetNotes(fs,ms,[]).map(r=>r.note);
  assert.deepEqual(notes([a],marks),[]);
  assert.deepEqual(notes([a,b],marks),["目标品质至少为S（金），位置待确认"]);
  assert.deepEqual(notes([a,b],[...marks,red]),["目标品质确定为Z（红），位置待确认"]);
  assert.deepEqual(notes([a,b,c],[...marks,red]),[]);
  assert.deepEqual(notes([frame(4,{...card,live_status:"待核对"})],[red]),[]);
  assert.deepEqual(notes([frame(4,{...card,kind:"reveal"})],[red]),[]);
  assert.deepEqual(analysisIndices([a,b],true),[]);
  const seen=new Map();
  assert.equal(latestCardReading([a],seen).time,1);
  assert.equal(latestCardReading([b],seen).time,2);
  assert.equal(latestCardReading([b],seen),undefined);
});

test("scoped extrema do not borrow unrelated grades, unverified shapes or a broader maximum as an exact value",()=>{
  const scope={categories:["工业物资"],areas:[3]};
  const src={kind:"extreme",metric:"rarity",revealed:["shape"],reviewed:true,where:scope,targets:[]};
  const rows=[{id:"L",rarity:"S",category:"工业物资",value:300,cells:[[0,0],[0,1],[1,0]]}];
  const marks=[{row:1,col:1,rarity:"Z",category:"收藏纪念",cells:[[0,0],[0,1],[1,0]]},
    {row:1,col:3,rarity:"Z",category:"工业物资",outline:"dashed",cells:[[0,0],[1,0],[2,0]]},
    {row:3,col:2,rarity:"Z",category:"工业物资",category_verified_at:20,cells:[[0,0],[0,1],[1,0]]}];
  const cap={kind:"extreme",metric:"rarity",maximum:"S",reviewed:true,where:{categories:["工业物资"]}};
  const results=(cs,ms=marks,at=10)=>extremeTargetNotes([{clues:cs,time:at}],ms,rows).map(r=>r.note);
  assert.deepEqual(results([src]),[]);
  assert.deepEqual(results([src,cap]),["目标品质至多为S（金），位置待确认"]);
  assert.deepEqual(results([src,cap],[...marks,{row:3,col:5,item_id:"L"}]),["目标品质确定为S（金），位置待确认"]);
  assert.deepEqual(results([src,{...cap,where:scope}]),["目标品质确定为S（金），位置待确认"]);
  assert.deepEqual(results([src],marks,21),["目标品质确定为Z（红），位置待确认"]);
  assert.deepEqual(results([src,{...cap,enabled:false}]),[]);
  const count={kind:"count",where:{...scope,rarities:["Z"]},value:2,reviewed:true};
  assert.deepEqual(results([src,count]),["目标品质确定为Z（红），位置待确认"]);
  assert.deepEqual(results([src,{...count,value:0}]),[]);
  assert.deepEqual(results([src,{...count,where:{rarities:["Z"]}}]),[]);
  assert.deepEqual(results([{...src,metric:"area",where:{} }],[{row:2,col:2,item_id:"L"}]),["目标占格至少为3 格，位置待确认"]);
  assert.deepEqual(results([{...src,metric:"value",where:{}}],[{row:2,col:2,item_id:"L"}]),["目标价值至少为300，位置待确认"]);
});

test("live capture selects the game even when Explorer or a browser with its name is listed first",()=>{
  const folder={id:4,title:"竞拍_绝区零 - 文件资源管理器"},browser={id:5,title:"绝区零 - Microsoft Edge"};
  const game={id:7,title:"绝区零"},english={id:8,title:"Zenless Zone Zero"};
  assert.equal(preferredGameWindow([folder,browser,game],""),game);
  assert.equal(preferredGameWindow([folder,browser],""),undefined);
  assert.equal(preferredGameWindow([folder,english],"7"),english);
  assert.equal(preferredGameWindow([folder,game],"4"),folder);
});

test("an acquired card appears at first reading and once on promotion without adding a timeline row",()=>{
  const seen=new Map();
  const evidence=(time,text,enabled=false)=>({time,phase:"purchase",analysisChanged:enabled,
    clues:[{source:{phase:"purchase",card:3},kind:"extreme",text,enabled}]});
  const text="随机显示1件最高品质的藏品的完整信息";
  const pending=evidence(49.05,text+"。"),repeat=evidence(52.44,text),confirmed=evidence(54,text,true);
  assert.deepEqual(latestCardReading([pending,repeat],seen),{time:49.05,phase:"purchase",cards:[{card:3,text:text+"。",accepted:false}]});
  assert.deepEqual(analysisIndices([pending,repeat],true),[]);
  assert.equal(latestCardReading([repeat],seen),undefined);
  assert.equal(latestCardReading([confirmed],seen).cards[0].accepted,true);
  assert.equal(latestCardReading([pending,confirmed],seen),undefined);
  assert.deepEqual(analysisIndices([pending,repeat,confirmed],true),[2]);
  assert.equal(latestCardReading([{...pending,phase:"board"}],new Map()),undefined);
  assert.equal(latestCardReading([evidence(3,"平均单价1.5"),evidence(4,"平均单价15")],new Map()).time,4);
});

test("live evidence and repeated facts do not create updates; new anchors, attributes and exclusions do",()=>{
  const dashed={row:1,col:2,outline:"dashed",width:1,height:1};
  const rejected={kind:"reveal",where:{categories:["工业物资"]},excluded_anchors:[[1,2],[1,3]]};
  const frames=[
    {marks:[],boardSuggestions:[dashed]}, {marks:[dashed]},
    {marks:[{...dashed,confidence:.99}]}, {marks:[{row:1,col:2,width:2,height:1}]},
    {clues:[{...rejected,enabled:false}]}, {clues:[rejected]},
    {clues:[{...rejected,id:"second",excluded_anchors:[[1,3]]}]},
    {marks:[{row:1,col:2,excluded_categories:["工业物资"]}]},
    {analysisChanged:false,ability:{name:"重复技能"}}, {phase:"settlement",analysisChanged:false}
  ];
  assert.deepEqual(analysisIndices(frames,true),[1,3,5,9]);
  assert.equal(analysisIndices(frames,false).length,frames.length);
});

test("skill confirmations, numeric constraints and targetless scope restrictions become effective once",()=>{
  const numeric={kind:"count",where:{rarities:["A","S"]},value:2};
  const role={active:true,currentRound:2,rounds:[{skillRound:2,category:"工业物资",time:10,status:"confirmed"}]};
  const frames=[{clues:[numeric]}, {clues:[{...numeric,where:{rarities:["S","A"]},value:"2",id:"other"}]},
    {time:8,yeSkill:role}, {time:10,yeSkill:role}, {time:11,yeSkill:role},
    {clues:[{kind:"extreme",metric:"rarity",where:{categories:["工业物资"]}}]},
    {analysisChanged:true},{analysisChanged:false}];
  assert.deepEqual(analysisIndices(frames,true),[0,3,5,6]);
});

const cycles=Array.from({length:25},(_,i)=>[i%8<4?80:24,i<9?24:80,45,i===8?140:35]);

test("a repeated flash is distinguished from a static cell, a reveal, and a transient",()=>{
  const hits=periodicCells(cycles,[2,2]);
  assert.deepEqual(hits.map(({row,col,amplitude})=>[row,col,amplitude]),[[1,1,56]]);
  assert.deepEqual(periodicCells(cycles.slice(0,8),[2,2]),[]);
});

test("flashing cells merge to an observed outline and loose cells stay unassigned",()=>{
  const cells=[{row:1,col:1,amplitude:30},{row:1,col:2,amplitude:34},{row:2,col:2,amplitude:29}];
  const grouped=groupFlashes(cells,[{row:1,col:1,width:2,height:1}]);
  assert.deepEqual(grouped.blink.map(({row,col,cells})=>[row,col,cells]),[[1,1,2]]);
  assert.deepEqual(grouped.unmatched,[{row:2,col:2}]);
});

test("a discontinuous panel view cannot combine unrelated partial flashes",()=>{
  const samples=cycles.map((light,i)=>i===12?null:{time:i/8,light});
  assert.equal(analyzeFlashes(samples,[2,2],[]).comparison,undefined);
  const stable=analyzeFlashes(cycles.map((light,i)=>({time:i/8,light})),[2,2],[]);
  const times=Object.fromEntries(stable.comparison.map(({mode,time})=>[mode,time]));
  assert.equal(times.bright,0);
  assert.equal(times.dim,.5);
});

test("static differences only include a new position or added information",()=>{
  const changes=changedMarks(
    [{row:1,col:1,width:1},{row:1,col:2,rarity:"S"},{row:2,col:1}],
    [{row:1,col:1,width:1},{row:1,col:2}]);
  assert.deepEqual(changes.map(({row,col})=>[row,col]),[[1,2],[2,1]]);
});

test("an ability keeps its activation time and waits for an unobstructed board",()=>{
  const tracker=new CandidateTracker();
  const view={phase:"public",cards:[],board:"11100",edges:[]};
  tracker.observe(9,view);
  tracker.observe(9.5,{...view,ability:"线索窃取"});
  tracker.observe(10,{...view,boardObscured:true});
  tracker.observe(10.5,{...view,panelOpen:true});
  tracker.observe(11,view);
  tracker.observe(11.5,view);
  const [ability,board]=tracker.frames();
  assert.deepEqual([ability.time,ability.boardTime,board.time,board.phase],[9.5,11.5,11.5,"board"]);
});

test("a later ability cannot move a purchased clue past its activation",()=>{
  const tracker=new CandidateTracker();
  const view={phase:"purchase",cards:[{slot:0,body:Uint8Array.of(1)}],board:"100000",edges:[]};
  tracker.observe(0,view);
  tracker.observe(.5,view);
  tracker.observe(1,{...view,ability:"线索窃取"});
  tracker.observe(1.5,{...view,board:"111111"});
  tracker.observe(2,{...view,board:"111111"});
  assert.equal(tracker.frames().find(c=>c.phase==="purchase").time,.5);
});
