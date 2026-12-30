"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
require("../cinebridge/static/quark-deck.js");

function setup() {
  const film = (id,n) => ({id,title:id,shelf:"movie",year:2000+n,genres:[n%2?"喜剧":"动作"],
    languages:[n%2?"英语":"中文"],rating:7+n/5,quality:n%2?"4K":"1080p",duration:6000,
    directors:["Demo"],last:n===4?55:0});
  const data = {
    items:[
      ...Array.from({length:28},(_,n)=>film("m"+n,n)),
      {id:"s1",shelf:"series",languages:["德语","英语"],genres:["犯罪","剧情"],year:2017},
      {id:"s2",shelf:"series",languages:["德语"],genres:["历史"],year:2020},
      {id:"u1",shelf:"creator",title:"示例作者",topics:["1 航海 2025-02-01","2 旅行 2026-04-01"]},
    ],
    collections:[
      {id:"alpha",title:"三部曲",type:"saga",members:["m0","m1","m2"]},
      {id:"beta",title:"双片",type:"saga",members:["m3","m4"]},
      {id:"director",title:"导演作品",type:"director",members:["m0","m5","m6"]},
    ],
  };
  let seed=3937;
  const random=()=>{seed=(seed*16807)%2147483647;return seed/2147483647;};
  const deck = createCueDeck({data:()=>data,section:e=>e.shelf,random});
  const order=()=>deck.current().map(x=>x.id);
  return {data,deck,order};
}

test("each exploration contains every film exactly once, nested sets preserve release order",()=>{
  const {deck,data,order}=setup();
  deck.enter("movie");
  for (let i=0;i<120;i++) {
    const saved=order();
    const ids=deck.current().flatMap(e=>e.members||[e.id]);
    assert.deepEqual(ids.sort(),data.items.filter(e=>e.shelf==="movie").map(e=>e.id).sort());
    assert.equal(saved.filter(k=>["alpha","beta"].includes(k)).length,2);
    assert.equal(saved.indexOf("director"),-1);
    assert.equal(deck.current().slice(0,2).filter(e=>e.members).length,1);
    deck.focus("beta");
    deck.enter("movie/group/beta");
    assert.deepEqual(order(),["m3","m4"]);
    deck.focus("m4");
    deck.enter("movie");
    assert.deepEqual(order(),saved);
    assert.equal(order()[deck.index()],"beta");
    deck.remix();
    assert.notDeepEqual(order(),saved);
  }
});

test("new visit shuffles, background updates cannot randomly move the focused card",()=>{
  const {deck,data,order}=setup();
  deck.enter("");
  const view=order();
  deck.focus(view[6]);
  data.items=data.items.map(i=>({...i,rating:"8.1"}));
  deck.build();
  assert.deepEqual(order(),view);
  assert.equal(deck.index(),6);
  deck.leave();
  deck.enter("movie");
  assert.notDeepEqual(order(),view);
  deck.enter("movie/group/removed");
  assert.deepEqual(order(),[]);
});

test("genre, language, decade, rating and playback facets intersect without leaking between tabs",()=>{
  const {deck,order}=setup();
  deck.enter("series");
  deck.remix({genres:"犯罪",languages:"德语",decade:"2010年代"});
  assert.deepEqual(order(),["s1"]);
  deck.remix({genres:"犯罪",languages:"英语"});
  assert.deepEqual(order(),["s1"]);
  deck.remix({languages:"中文"});
  assert.deepEqual(order(),[]);
  deck.enter("movie");
  deck.remix({mode:"saga"});
  assert.deepEqual(order().sort(),["alpha","beta"]);
  deck.remix({mode:"director"});
  assert.deepEqual(order(),["director"]);
  deck.remix({watched:"seen"});
  assert.deepEqual(order(),["beta"]);
  deck.remix({quality:"4K 及以上",rating:"8",decade:"2000年代",length:"normal",directors:"Demo"});
  assert.deepEqual(order().sort(),["m5","m7","m9"]);
  deck.leave(true);
  deck.enter("series");
  assert.deepEqual(order().sort(),["s1","s2"]);
});

test("creator filter must match year and subject in the very same installment",()=>{
  const {deck,order}=setup();
  deck.enter("creator");
  assert.deepEqual(deck.options("date"),["2026","2025"]);
  deck.remix({date:"2025",topic:"旅行"});
  assert.deepEqual(order(),[]);
  deck.remix({date:"2026",topic:"旅行",creator:"示例作者"});
  assert.deepEqual(order(),["u1"]);
});

test("an older library with only a year still exposes the full picker as metadata arrives", async()=>{
  const window = Object.assign(new EventTarget(), {createCueShelves:()=>({})});
  const context = {window,document:new EventTarget(),location:{hash:"#library/series"},
    createCueDeck,AbortController,setTimeout,clearTimeout};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../cinebridge/static/cinema.js"),"utf8"),context);
  const row = {id:"test",shelf:"series",kind:"series",title:"Demo",year:2017,episodes:1};
  let response = {status:{state:"done"},online:false,items:[row],collections:[]};
  const cinema = window.createCueCinema({stage:new EventTarget(),root:new EventTarget(),
    api:async()=>response, visible:()=>true,active:()=>false,esc:String,refresh:()=>cinema.prepare()});
  await cinema.load();
  const empty = cinema.filters();
  assert.match(empty,/aria-label="类型" name="genres" disabled/);
  assert.match(empty,/aria-label="语言" name="languages" disabled/);
  assert.match(empty,/2010年代/);
  assert.match(empty,/开启在线匹配/);
  assert.match(empty,/播放记录/);
  assert.equal(cinema.stageLabel(),"剧集海报横向浏览");
  response = {...response,online:true,items:[{...row,genres:["犯罪"],languages:["德语","英语"]}]};
  await cinema.load();
  const updated = cinema.filters();
  assert.doesNotMatch(updated,/暂无资料|开启在线匹配/);
  for (const label of ["犯罪","德语","英语","2010年代"]) assert.ok(updated.includes(">"+label+"</option>"));
  assert.match(updated,/查看 1 项/);
});

const flush=()=>new Promise(resolve=>setImmediate(resolve));
function mockPlayer() {
  const video=Object.assign(new EventTarget(),{
    canPlayType:()=> "probably",paused:true,ended:false,duration:7200,currentTime:0,readyState:4,playbackRate:1,
    buffered:{length:0},pause(){this.paused=true;this.dispatchEvent(new Event("pause"));},
    play(){this.paused=false;this.dispatchEvent(new Event("play"));this.dispatchEvent(new Event("playing"));return Promise.resolve();},
    load(){this.currentTime=0;},removeAttribute(attr){delete this[attr];},
  });
  const menu=Object.assign(new EventTarget(),{
    replaceChildren(o){this.options=[o];},add(o){this.options.push(o);},
    choose(value){this.value=value;this.dispatchEvent(new Event("change"));},
  });
  const note={}, retry=new EventTarget(), bar={querySelector:k=>k==="select"?menu:k===".q-retry"?retry:note};
  const storage=new Map();
  const locals={getItem:k=>storage.get(k),setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)};
  const context={window:{},localStorage:locals,navigator:{},AbortController,setTimeout,clearTimeout,
    Option:class{constructor(label,value){this.label=label;this.value=value;}}};
  const js=fs.readFileSync(path.join(__dirname,"../cinebridge/static/quark-player.js"),"utf8");
  vm.runInNewContext(js,context);
  const abort=new AbortController();
  const request=async()=>({qualities:[
    ...[360,1080,720].map(height=>({height,mime:"video/mp4",url:"/api/quark/media/q"+height})),
    {height:2160,mime:"video/mp4",url:"https://external.invalid/test"},
  ]});
  const mount=fields=>context.window.cueQuarkPlayer.mount({video,bar,signal:abort.signal,request,...fields});
  const loaded=()=>video.dispatchEvent(new Event("loadedmetadata"));
  return {video,menu,storage,abort,mount,note,loaded};
}

test("changing quality preserves playhead, speed and pause, and stores only height",async()=>{
  const {video,menu,storage,abort,mount,loaded}=mockPlayer();
  mount({autoplay:true,initial:86});
  await flush();loaded();
  assert.equal(video.currentTime,86);
  assert.equal(menu.options.length,4);
  assert.equal(video.src,"/api/quark/media/q1080");
  video.currentTime=322.4; video.playbackRate=1.5;video.pause();
  menu.choose("720");
  await flush();loaded();
  assert.equal(video.src,"/api/quark/media/q720");
  assert.equal(video.currentTime,322.4);
  assert.equal(video.playbackRate,1.5);
  assert.equal(video.paused,true);
  assert.deepEqual([...storage.values()],["720"]);
  menu.choose("auto");await flush();loaded();
  assert.equal(storage.size,0);
  assert.equal(video.paused,true);
  abort.abort();
  assert.equal(video.src,undefined);
});

test("automatic fallback on decode error and late replies after closing",async()=>{
  const {video,abort,mount,loaded}=mockPlayer();
  mount({autoplay:true});
  await flush();loaded();
  video.error={code:3};
  video.dispatchEvent(new Event("error"));
  await flush();
  assert.equal(video.src,"/api/quark/media/q720");
  abort.abort();
  const other=mockPlayer();
  other.mount({autoplay:true});
  other.abort.abort();
  await flush();
  assert.equal(other.video.src,undefined);
  assert.equal(other.video.paused,true);
});
