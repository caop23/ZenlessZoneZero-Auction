const assert=require("node:assert/strict");
const {test}=require("node:test");
const {CandidateTracker,periodicCells,groupFlashes,analyzeFlashes,changedMarks}=require("../ui/frame-picker.js");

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
