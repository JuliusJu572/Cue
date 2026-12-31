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
  const note={}, retry=new EventTarget(), length=new EventTarget();
  const bar={querySelector:k=>k==="select"?menu:k===".q-retry"?retry:k===".q-length-menu"?length:note};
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
  return {video,menu,storage,abort,mount,note,loaded,length};
}

test("buffer preference is numeric and stops on quality change or close",async()=>{
  const {video,menu,storage,abort,mount,loaded,length}=mockPlayer();
  const sent=[];
  const post=async(path,body)=>{sent.push({path,...body});return {bytes:0};};
  const request=async()=>({qualities:[1080,720].map(height=>({
    height,mime:"video/mp4",url:"/api/quark/media/q"+height,lookahead:true
  }))});
  mount({autoplay:true,post,request});
  await flush(); loaded();
  assert.equal(length.value,"180");
  assert.equal(sent[0].id,"q1080");
  assert.equal(sent[0].seconds,180);
  length.value="300";length.dispatchEvent(new Event("change"));
  await flush();
  assert.equal(sent.at(-1).seconds,300);
  video.pause();await flush();
  assert.equal(sent.at(-1).paused,true);
  menu.choose("720");await flush();
  assert.ok(sent.some(b=>b.id==="q1080" && b.seconds===0));
  assert.equal(sent.at(-1).id,"q720");
  assert.equal(sent.at(-1).seconds,300);
  assert.deepEqual([...storage.values()],["300","720"]);
  abort.abort();await flush();
  assert.equal(sent.at(-1).seconds,0);
});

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

require("../cinebridge/static/quark-discovery.js");
require("../cinebridge/static/quark-seasons.js");
require("../cinebridge/static/quark-batch.js");

test("public Telegram links select one exact post, a channel or an older archive",()=>{
  const parse=cueDiscovery.telegram;
  assert.deepEqual(parse("https://t.me/Example_Channel/100?single"),{post:{name:"Example_Channel",post:100}});
  assert.deepEqual(parse("t.me/s/Example_Channel/100"),{post:{name:"Example_Channel",post:100}});
  assert.deepEqual(parse("https://telegram.me/s/Example_Channel?before=10&q=Star%20Trek"),{
    address:"https://t.me/s/Example_Channel?before=10",source:"Example_Channel",before:10,query:"Star Trek",
  });
  assert.deepEqual(parse("@Example_Channel"),{address:"@Example_Channel",source:"Example_Channel"});
  for (const text of ["t.me/+private","https://t.me/c/123/43","t.me/name/0","https://t.me/Example/7/2",
                      "https://t.me/joinchat/secret","t.me/s/Example?before=-1","t.me/s/Example?q=x&before=0"]) {
    assert.ok(parse(text)?.invalid,text);
  }
  for (const text of ["film","t.me.bad.site/Example_Channel","https://example.net/foo","a@b.org"]) {
    assert.equal(parse(text),null,text);
  }
});

test("missing episodes are separate and sorted without changing the original playlist",()=>{
  const files=[{episode:4},{episode:2},{episode:0}];
  const view=cueDiscovery.episodeList(files,[1,3]);
  assert.deepEqual(view.map(x=>x.episode),[1,2,3,4,0]);
  assert.equal(view[0].missing,true);
  assert.equal(view[2].missing,true);
  assert.deepEqual(files.map(x=>x.episode),[4,2,0]);
  const show={id:"a".repeat(32),original:"Demo",title:"示例"};
  const gap=cueDiscovery.gap(show,3,7);
  assert.equal(gap.code,"S03E07");
  assert.deepEqual(gap.spec,{uid:show.id,season:3,episode:7});
});

test("follow just one season or wrapper; never assume a multi-page share is complete",()=>{
  const dir=match=>({kind:"folder",match});
  const file=match=>({kind:"video",match});
  const page = (...items)=>({items,trail:[],page:1,has_more:false});
  const f=dir("season");
  assert.equal(cueDiscovery.nextFolder(page(dir("other-season"),f)),f);
  const wrapper=dir("browse");
  assert.equal(cueDiscovery.nextFolder(page(wrapper)),wrapper);
  for (const p of [page(dir("other-season")),page(f,dir("season")),page(wrapper,dir("browse")),
                   page(f,file("exact")),{...page(f),has_more:true},{...page(f),page:2},{...page(f),trail:Array(6)}]) {
    assert.equal(cueDiscovery.nextFolder(p),null);
  }
  assert.equal(cueDiscovery.episodeStatus(page(file("different"))),"absent");
  assert.equal(cueDiscovery.episodeStatus({...page(file("different")),has_more:true}),"");
  assert.equal(cueDiscovery.episodeStatus(page(file("unknown"))),"");
  assert.equal(cueDiscovery.episodeStatus(page(f)),"");
  assert.equal(cueDiscovery.episodeStatus(page(file("exact"))),"found");
  assert.deepEqual(cueDiscovery.rankedFiles([file("different"),file("unknown"),file("number"),file("exact")])
    .map(f=>f.match),["exact","number","unknown","different"]);
});

function drawerFixture({files=[],failFiles=false,lastBatch=""}={}) {
  const listeners={}, requests=[], body={scrollTop:0}, window={};
  const document={querySelector:()=>null};
  const context=vm.createContext({window, document, AbortController, URL, setTimeout, clearTimeout});
  for(const src of ["quark-discovery","quark-batch","quark-channel","quark"]) {
    const source=fs.readFileSync(path.join(__dirname,"../cinebridge/static",src+".js"),"utf8");
    vm.runInContext(source,context);
  }
  const root={
    innerHTML:"",
    querySelector:s=>s===".drawer-body"?body:null,
    addEventListener:(k,action)=>{listeners[k]=action;},
  };
  const result={source:"Example_Channel",post:111,title:"示例剧",day:"2023-01-02",shares:[{label:"第一季",ref:"a".repeat(32)}]};
  const api=async(path,opts)=>{
    const key=path.replace("/api/quark/","");
    requests.push({key, input:opts.body&&JSON.parse(JSON.stringify(opts.body))});
    switch(key) {
      case "status": return {connected:true,account:"demo",pending:false,lastBatch,home:{folder:"0"}};
      case "files": if(failFiles)throw Error("offline");return {items:files,page:1,has_more:false};
      case "channel/sync": return {started:true};
      case "channel/search": return {sources:[{name:"Example_Channel",count:1}],items:[result],page:1,total:1,quark_total:1};
      case "channel/post": return result;
      case "library/destination":return {paths:[[{name:"剧",folder:"shows"},{name:"示例剧",folder:"serie"},{name:"第一季",folder:"local1"}]],automatic:true,ticket:"dest"};
      case "share/preview":return {items:[{kind:"folder",match:"season",fid:"remote1",name:"S01"}],trail:[],page:1,id:"start"};
      case "share/browse":return {items:[
        {kind:"video",name:"S01E01.mp4",fid:"clip",match:"exact"},
        {kind:"video",name:"S01E02.mp4",fid:"other",match:"different"},
      ],trail:[{name:"S01",folder:"remote1"}],id:"leaf",page:1};
      case "share/compare":return {id:"plan",title:"示例剧",season:0,existing:3,entries:[
        {season:1,episode:1,path:"剧 / 示例剧 / 第一季",options:[
          {key:"opaque",name:"示例剧.S01E01.mkv",size:300,review:false,subtitles:["示例剧.S01E01.srt"]}]},
        {season:2,episode:3,reason:"未匹配到独立视频",options:[]}
      ]};
      case "share/status":
      case "share/batch":return {status:"completed",fill:{id:"job",gap:{uid:"a".repeat(32),season:1,episode:1},
        batch:{title:"示例剧",total:1,results:[{gap:{season:1,episode:1},state:"completed",path:"剧 / 示例剧 / 第一季"}]}}};
      case "share/save":return {status:"completed",fill:{id:"job",gap:{uid:"a".repeat(32),season:1,episode:1}}};
      default: throw Error(key);
    }
  };
  let updates=0;
  const drawer=window.createQuarkLibrary({
    root,api,esc:String,formatBytes:()=>"100 MB",showToast:()=>{},active:()=>true,
    mount:html=>{root.innerHTML=html;},episodeReady:()=>{updates++;},close:()=>{},
  });
  const click=(q,fields={})=>listeners.click({target:{closest:()=>({dataset:{q,...fields}})}});
  return {drawer,root,requests,updates:()=>updates,click,flush:()=>new Promise(resolve=>setImmediate(resolve))};
}

test("combined search goes to local channels on a miss or network error; a drive hit stays local",async()=>{
  for(const options of [{},{failFiles:true},{files:[{name:"示例剧",kind:"folder",fid:"entry"}]}]) {
    const {drawer,root,requests,flush}=drawerFixture(options);
    drawer.open({query:"示例剧",fallback:true});
    await flush();
    assert.deepEqual(requests.map(x=>x.key),options.files?["status","files"]:["status","files","channel/sync","channel/search"]);
    if(!options.files) {
      const terms=requests.at(-1).input;
      assert.equal(terms.query,"示例剧");
      assert.equal(terms.online,false);
      assert.equal(terms.only,false);
      assert.match(root.innerHTML,options.failFiles?/暂时无法查询/:/夸克中没有找到/);
    } else assert.match(root.innerHTML,/在 Telegram 频道查找/);
    drawer.stop();
  }
});

test("a pasted permalink bypasses both the public magnet provider and keyword search",async()=>{
  const {drawer,requests,root,flush}=drawerFixture();
  drawer.open({channel:true,telegram:cueDiscovery.telegram("https://t.me/Example_Channel/111")});
  await flush();
  assert.deepEqual(requests.map(x=>x.key),["status","channel/post"]);
  assert.deepEqual(requests.at(-1).input,{name:"Example_Channel",post:111});
  assert.match(root.innerHTML,/Telegram 公开消息/);
  assert.match(root.innerHTML,/示例剧/);
  drawer.stop();
});

test("preview opens the season and never writes until the final confirmation",async()=>{
  const {drawer,root,requests,click,flush,updates}=drawerFixture();
  const gap=cueDiscovery.gap({id:"a".repeat(32),title:"示例剧"},1,1);
  drawer.open({channel:true,query:gap.title,gap});
  await flush();
  assert.deepEqual(requests.find(x=>x.key==="channel/search").input.gap,gap.spec);
  click("tg-preview",{index:"0",share:"0"});
  await flush();
  assert.match(root.innerHTML,/全部文件 \/ 剧 \/ 示例剧 \/ 第一季/);
  assert.match(root.innerHTML,/选择 S01E01.mp4"\s+checked/);
  assert.match(root.innerHTML,/选择 S01E02.mp4"\s+disabled/);
  assert.doesNotMatch(root.innerHTML,/全选本页/);
  click("confirm");
  assert.match(root.innerHTML,/确认补齐 示例剧 · S01E01/);
  assert.doesNotMatch(root.innerHTML,/S01E02.mp4/);
  assert.equal(requests.filter(x=>x.key==="share/save").length,0);
  click("cancel");
  assert.equal(requests.filter(x=>x.key==="share/save").length,0);
  click("confirm"); click("save"); click("save");
  await flush();
  const saves=requests.filter(x=>x.key==="share/save");
  assert.equal(saves.length,1);
  assert.deepEqual(saves[0].input,{id:"leaf",folder:"local1",fids:["clip"],season_ticket:"dest",manual_path:"",reviewed:false});
  assert.equal(updates(),1);
  assert.match(root.innerHTML,/影视库已更新/);
  drawer.stop();
});


test("season cards display independent ratings, artwork and missing counts without using episode scores",()=>{
  const item={subject:"tt1234567",rating:"8.4",tvmaze:102,seasonInfo:{
    1:{year:2020,art:"p1",douban:"123456",rating:"8.9"},
    2:{year:2021,art:"p2",rt:"/tv/postcards/s02",rtRating:"4.4"},
    3:{year:2022,art:"p3",rt:"//unknown.invalid/tv/test/s03",rtRating:"5"},
  },gaps:{2:[3,5]}};
  const episodes=[{season:1,episode:1,rating:"4.7",progress:{done:true}},{season:2,episode:1,rating:"2.2"}];
  assert.match(cueSeasons.rating(item),/全剧 · IMDb.*8\.4/);
  assert.match(cueSeasons.rating(item),/www.imdb.com\/title\/tt1234567\//);
  const fallback={...item,rating:"6.7",ratingSource:"TVmaze"};
  assert.match(cueSeasons.rating(fallback),/www.tvmaze.com\/shows\/102[\s\S]*全剧 · TVmaze.*6\.7/);
  assert.match(cueSeasons.rating({...fallback,extra:{rating:"8.4"}}),/全剧 · IMDb.*8\.4/);
  assert.doesNotMatch(cueSeasons.rating({...fallback,tvmaze:"spoof"}),/IMDb|spoof|TVmaze/);
  assert.match(cueSeasons.rating(item,1),/本季 · 豆瓣.*8\.9/);
  assert.match(cueSeasons.rating(item,2),/本季 · RT 观众.*4\.4\/5/);
  assert.equal(cueSeasons.rating({...item,subject:"123456"}),"");
  assert.equal(cueSeasons.rating(item,0),"");
  assert.doesNotMatch(cueSeasons.rating(item,3),/href|unknown|★/);
  assert.match(cueSeasons.legend(item),/豆瓣 10 分制 · RT 5 分制/);
  assert.match(cueSeasons.source(item),/tvmaze\.com\/shows\/102/);
  const card = (n,opts)=>cueSeasons.card(item,n,episodes,String,x=>"/poster/"+x.art,opts);
  assert.match(card(1,{href:"#s1"}),/href="#s1"[\s\S]*src="\/poster\/p1"[\s\S]*已看 1 \/ 1 集/);
  assert.match(card(2,{selected:true}),/aria-pressed="true"[\s\S]*src="\/poster\/p2"[\s\S]*缺 2 集/);
  assert.doesNotMatch(card(2,{}),/2\.2|8\.4|4\.7|p1/);
});

test("late season data cannot overwrite the next match and retry is explicit",async()=>{
  const start={online:true,id:"uid",subject:"tt1234567",seasonInfo:{},gaps:{},files:[{season:1}]};
  const item={...start}, controller=new AbortController(), requests=[];
  let updates=0;
  const reply={id:item.id,subject:item.subject,rating:"8.0",ratingSource:"IMDb",seasonInfo:{1:{rating:"9.0",art:"pic"}},gaps:{1:[1,2]}};
  const run=(data,retry=false)=>cueSeasons.refresh(item,async(url,opts)=>{
    requests.push(opts.body);return data;
  },controller.signal,()=>updates++,retry);
  assert.equal(cueSeasons.incomplete(item),true);
  await run(reply);
  assert.equal(requests.length,0);
  await run({...reply,subject:"tt0000001"},true);
  assert.equal(updates,0);
  await run(reply,true);
  assert.deepEqual(requests,[{retry:true},{retry:true}]);
  assert.equal(item.missing,2);
  assert.equal(cueSeasons.incomplete(item),false);
  controller.abort();
  await run({...start},true);
  assert.equal(updates,1);
  assert.deepEqual(item.seasonInfo,reply.seasonInfo);
});

test("missing-only picker chooses one version, requires explicit review and keeps subtitles optional",()=>{
  const show={id:"a".repeat(32),title:"示例剧",gaps:{1:[1,4],2:[7]}};
  assert.deepEqual(cueBatch.context(show).holes,["S01E01","S01E04","S02E07"]);
  assert.deepEqual(cueBatch.context(show,2).spec,{uid:show.id,season:2});
  assert.equal(cueBatch.context(show,3),null);
  const exact={key:"right",review:false,subtitles:["字幕.srt"]};
  const other={key:"alternate",review:true,subtitles:[]};
  const plan=cueBatch.prepare({entries:[{options:[exact,other]},{options:[other]},{options:[]}]});
  assert.deepEqual(cueBatch.picks(plan),[{key:"right",reviewed:false,subtitles:false}]);
  cueBatch.adjust(plan,0,"subtitles",true);
  assert.equal(cueBatch.picks(plan)[0].subtitles,true);
  cueBatch.adjust(plan,0,"version","1");
  assert.deepEqual(cueBatch.picks(plan),[]);
  cueBatch.adjust(plan,0,"selected",true);
  assert.deepEqual(cueBatch.picks(plan),[{key:"alternate",reviewed:true,subtitles:false}]);
  const noPath=cueBatch.prepare({entries:[{reason:"季目录不唯一",options:[]}]});
  assert.deepEqual(cueBatch.picks(noPath),[]);
  const large=cueBatch.prepare({entries:Array.from({length:75},()=>({options:[exact]}))});
  assert.equal(cueBatch.picks(large).length,50);
});

test("channel repair previews without writing and submits only one confirmed plan on double click",async()=>{
  const {drawer,root,requests,click,flush,updates}=drawerFixture();
  const repair=cueBatch.context({id:"a".repeat(32),title:"示例剧",gaps:{1:[1],2:[3]}});
  drawer.open({channel:true,query:repair.title,repair});
  await flush();
  const args=requests.find(x=>x.key==="channel/search").input;
  assert.deepEqual(args.repair,repair.spec);
  assert.equal(args.only,true);
  assert.match(root.innerHTML,/待补 · S01E01、S02E03/);
  click("tg-preview",{index:"0",share:"0"});
  await flush();
  assert.deepEqual(requests.at(-1),{key:"share/compare",input:{id:"start",...repair.spec}});
  assert.equal(requests.some(x=>x.key==="share/batch"||x.key==="share/save"),false);
  assert.match(root.innerHTML,/剧 \/ 示例剧 \/ 第一季/);
  assert.match(root.innerHTML,/未匹配到独立视频/);
  assert.match(root.innerHTML,/确认转存 1 集/);
  click("save-batch");click("save-batch");
  await flush();
  assert.deepEqual(requests.filter(x=>x.key==="share/batch").map(x=>x.input),
    [{id:"plan",picks:[{key:"opaque",reviewed:false,subtitles:false}]}]);
  assert.equal(updates(),1);
  assert.match(root.innerHTML,/已入库 1 \/ 1 集/);
  drawer.stop();
});

test("a closed batch drawer can reopen the last receipt without resubmitting",async()=>{
  const {drawer,root,requests,click,flush}=drawerFixture({lastBatch:"job"});
  drawer.open();
  await flush();
  click("share");
  assert.match(root.innerHTML,/查看上次补集结果/);
  click("last-batch");
  await flush();
  assert.deepEqual(requests.at(-1),{key:"share/status",input:{job:"job"}});
  assert.match(root.innerHTML,/已保存到 剧 \/ 示例剧 \/ 第一季/);
  assert.match(root.innerHTML,/S01E01/);
  click("close-batch");
  assert.match(root.innerHTML,/查看上次补集结果/);
  assert.equal(requests.some(r=>r.key==="share/batch"||r.key==="share/save"),false);
  drawer.stop();
});

function destinationSheet({native=true, hash="a".repeat(40)}={}) {
  const handlers = {}, posted = [], copied = [], requests = [];
  const button = {dataset:{targetAction:native?"quark":"copy"}, isConnected:true, textContent:"继续"};
  const slot = {isConnected:true, innerHTML:""}, info = {isConnected:true, textContent:""};
  const root = {
    addEventListener(name, fn) { handlers[name] = fn; },
    querySelector: id => ({"#q-destinations":slot, "#destination-error":info})[id],
    querySelectorAll: () => [button],
  };
  const cueQuark = {async postMessage(value) { posted.push(value); return {status:"opened"}; }};
  const window = native ? {webkit:{messageHandlers:{cueQuark}}} : {};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../cinebridge/static/quark-targets.js"),"utf8"), {window});
  const magnet = "magnet:?xt=urn:btih:" + hash + "&dn=Demo";
  const sheet = window.createCueTargets({
    root, esc:String, open(){}, data:()=>({quark_connected:true}),
    async api(url) { requests.push(url); return {desktop:false,nas:false}; },
    async resolveMagnet(id) { assert.equal(id,"sample"); return magnet; },
    extractMagnetHash(value) { assert.equal(value,magnet); return hash; },
    copy(value) { copied.push(value); },
  });
  return {slot,info,posted,copied,requests,magnet,button,
    choose: () => sheet.choose({id:"sample",title:"Demo"},2020),
    click: isTrusted => handlers.click({target:{closest:()=>button},isTrusted})};
}

test("Mac hand-off requires a user click and only sends a canonical ID to the native client",async()=>{
  const d = destinationSheet();
  await d.choose();
  assert.match(d.slot.innerHTML,/用夸克下载/);
  await d.click(false);
  assert.deepEqual(d.posted,[]);
  await d.click(true);
  assert.deepEqual(d.posted,["a".repeat(40)]);
  assert.deepEqual(d.requests,["/api/quark/targets"]);
  assert.match(d.slot.innerHTML,/已交给夸克客户端/);
  assert.equal(d.button.disabled,false);
  const invalid = destinationSheet({hash:"a".repeat(40)+"&dn=Demo"});
  await invalid.choose();
  await invalid.click(true);
  assert.match(invalid.info.textContent,/缺少有效磁力/);
  assert.deepEqual(invalid.posted,[]);
});

test("browser without a native bridge keeps the existing copy-only Quark option",async()=>{
  const d = destinationSheet({native:false});
  await d.choose();
  assert.match(d.slot.innerHTML,/复制给夸克/);
  assert.doesNotMatch(d.slot.innerHTML,/用夸克下载/);
  await d.click(true);
  assert.deepEqual(d.copied,[d.magnet]);
  assert.deepEqual(d.requests,["/api/quark/targets"]);
  assert.deepEqual(d.posted,[]);
});

function captions() {
  const js=fs.readFileSync(path.join(__dirname,"../cinebridge/static/quark-subtitles.js"),"utf8");
  const context={window:{},AbortController,Intl,TextDecoder,
    VTTCue:class{constructor(startTime,endTime,text){Object.assign(this,{startTime,endTime,text});}},
    Option:class{constructor(label,value){this.label=label;this.value=value;}}};
  vm.runInNewContext(js,context);
  return context.window.cueSubtitles;
}

test("SRT, WebVTT and ASS preserve timing and remove markup",()=>{
  const {parse}=captions();
  const rows=s=>JSON.parse(JSON.stringify(parse(s)));
  assert.deepEqual(rows("\ufeff1\r\n00:02:21,000 --> 00:02:22,400\r\n<i>示例</i>\r\nExample\r\n"),
    [[141,142.4,"示例\nExample"]]);
  assert.deepEqual(rows("WEBVTT\n\n00:01.500 --> 00:03.600 align:center\n<b>测试</b>\n"),[[1.5,3.6,"测试"]]);
  assert.deepEqual(rows("[Events]\nFormat: Layer, Start, End, Text\nDialogue: 0,0:00:03.00,0:00:06.30,{\\b1}中文\\NHello, world"),
    [[3,6.3,"中文\nHello, world"]]);
  assert.throws(()=>parse("00:03.000 --> 00:02.000\nbad"),/empty/);
});

test("bilingual output follows real overlaps with Chinese above English",()=>{
  const {combine}=captions();
  const out=combine([[1,4,"甲"],[4,6,"乙"]],[[2,3,"A"],[3.5,5,"B"]]);
  assert.deepEqual(JSON.parse(JSON.stringify(out)),
    [[1,2,"甲"],[2,3,"甲\nA"],[3,3.5,"甲"],[3.5,4,"甲\nB"],[4,5,"乙\nB"],[5,6,"乙"]]);
});

function subtitlePlayer(rows, {hard=false,read}={}) {
  const menu=Object.assign(new EventTarget(),{
    replaceChildren(...options){this.options=options;},add(opt){this.options.push(opt);},
    choose(value){this.value=value;this.dispatchEvent(new Event("change"));},
  });
  const output={};
  const tools=Object.assign(new EventTarget(),{hidden:true,querySelector:()=>output});
  const clock=Object.assign(new EventTarget(),{setAttribute(name,value){this[name]=value;}});
  const widgets={".q-cc-menu":menu,".q-cc-clock":clock,".q-cc-file":new EventTarget(),
    ".q-cc-tools":tools,".q-cc-note":{}};
  const bar={querySelector:s=>widgets[s]};
  const video=Object.assign(new EventTarget(),{
    textTracks:Object.assign([],{addEventListener(){}}),currentTime:1,
    addTextTrack(kind,label,language){
      const track={kind,label,language,cues:[],addCue(cue){this.cues.push(cue);},
        removeCue(cue){this.cues.splice(this.cues.indexOf(cue),1);}};
      this.textTracks.push(track);return track;
    },
  });
  const calls=[];
  const post=async(path,{track})=>{
    if (path==="subtitles") return {tracks:rows,hard};
    calls.push(track);
    return {text:read?await read(track):"1\n00:00:01,000 --> 00:00:02,500\n"+(track?"Hello":"你好")};
  };
  const abort=new AbortController();
  const controls=captions().mount({video,bar,signal:abort.signal,post});
  return {menu,clock,tools,calls,video,controls,abort};
}

test("one native bilingual file wins, failure falls back to Chinese and hard subs suppress overlays",async()=>{
  const tracks=[{language:"zh-Hans",label:"简体中文",index:0},{language:"zh",label:"中英双语",index:1}];
  const p=subtitlePlayer(tracks);
  await p.controls.discover("id");await flush();
  assert.deepEqual(p.calls,[1]);
  assert.equal(p.menu.options[0].label,"自动 · 中英双语");
  p.abort.abort();
  const failed=subtitlePlayer(tracks,{read:async i=>i?"bad":"00:01.000 --> 00:02.000\n替代"});
  await failed.controls.discover("id");await flush();
  assert.deepEqual(failed.calls,[1,0]);
  assert.equal(failed.video.textTracks[0].cues[0].text,"替代");
  failed.abort.abort();
  const hard=subtitlePlayer(tracks,{hard:true});
  await hard.controls.discover("id");await flush();
  assert.deepEqual(hard.calls,[]);
  assert.equal(hard.menu.options[0].label,"画面自带");
  hard.abort.abort();
});

test("embedded windows combine, keep sync panel and respect an explicit off choice",async()=>{
  const p=subtitlePlayer([]);
  await p.controls.discover("id");
  p.controls.embedded({zh:[[1,3,"甲"]],en:[[1,3,"Hello"]]});
  await flush();
  assert.equal(p.video.textTracks[0].cues[0].text,"甲\nHello");
  p.clock.dispatchEvent(new Event("click"));
  assert.equal(p.tools.hidden,false);
  p.controls.embedded({zh:[[3,5,"乙"]],en:[[3,5,"Test"]]});
  await flush();
  assert.equal(p.tools.hidden,false);
  assert.equal(p.video.textTracks.length,1);
  assert.equal(p.video.textTracks[0].cues.length,2);
  p.menu.choose("timed-en");await flush();
  assert.equal(p.video.textTracks[0].cues[0].text,"Hello");
  p.menu.choose("off");
  p.controls.embedded({zh:[[5,7,"丙"]],en:[[5,7,"C"]]});
  await flush();
  assert.equal(p.video.textTracks[0].mode,"disabled");
  assert.equal(p.menu.value,"off");
  p.abort.abort();
});

test("late caption read never overrides manual off or a closed drawer",async()=>{
  for (const exit of ["off","abort"]) {
    let release;
    const p=subtitlePlayer([{language:"zh",label:"中文",index:0}],{
      read:()=>new Promise(resolve=>{release=resolve;}),
    });
    await p.controls.discover("id");
    if (exit==="abort") p.abort.abort();else p.menu.choose("off");
    release("00:01.000 --> 00:02.000\n测试");
    await flush();
    assert.equal(p.video.textTracks.length,0);
    p.abort.abort();
  }
});
