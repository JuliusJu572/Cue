"use strict";

// Keep feeds separate from the stage physics. Catalog updates can replace
// objects while a touch gesture or playback is in progress.
globalThis.createCueDeck = function ({data, section, random = Math.random}) {
  const labels = {movie:"电影",series:"剧集",documentary:"纪录片",creator:"UP 主"};
  const ids = new Map();
  const sessions = new Map();
  const years = item => item.year ? Math.floor(item.year / 10)*10+"年代" : "";
  const normalize = q => String(q||"").normalize("NFKC").toLowerCase().replace(/[\s._·:：,，-]/g,"");
  const creatorDates = item => [...new Set((item.topics || []).flatMap(t=>t.match(/\b20\d\d(?=-\d\d-\d\d\b)/g)||[]))];
  const quality = item => {
    if (!item.quality) return "";
    if (/^(?:8k|4k|2160p|4320p)/i.test(item.quality)) return "4K 及以上";
    if (/^1080/i.test(item.quality)) return "1080p";
    if (/^720/i.test(item.quality)) return "720p";
    return "其他画质";
  };
  const all = () => data()?.items || [];
  const groups = () => data()?.collections || [];
  const key = entry => entry.id;
  let active = null;
  let source = null;
  let opened = "";
  let child = null;
  let current = [];
  let fresh = true;

  function shuffle(values) {
    const result = [...values];
    for (let n = result.length-1; n>0; n--) {
      const pick = Math.floor(random()*(n+1));
      [result[pick],result[n]] = [result[n],result[pick]];
    }
    return result;
  }

  // Space collections out so a small number of series do not disappear in
  // a large library. The first pair can contain a series on either side.
  function mix(entries, avoid) {
    const films = shuffle(entries.filter(e => !e.members));
    const sets = shuffle(entries.filter(e => e.members));
    const output = [...films];
    if (sets.length) {
      const spacing = entries.length / sets.length;
      const start = Math.min(spacing-1, random()<.5 ? 0 : 1);
      sets.forEach((set,i) => output.splice(Math.floor(i * spacing + start),0,set));
    }
    if (output.length>1 && output[0].id===avoid) [output[0],output[1]] = [output[1],output[0]];
    return output;
  }

  function base() {
    return all().filter(item => section(item)===active.category);
  }
  function options(name) {
    const counts = new Map();
    for (const item of base()) {
      const values = name==="decade" ? [years(item)] : name==="quality" ? [quality(item)] :
        name==="creator" ? [item.title] : name==="date" ? creatorDates(item) : item[name] || [];
      for (const value of values) {
        if (value) counts.set(value,(counts.get(value)||0)+1);
      }
    }
    return [...counts.keys()].sort((a,b) => ["decade","date"].includes(name) ? b.localeCompare(a) :
      counts.get(b)-counts.get(a) || a.localeCompare(b,"zh"));
  }
  function select(p) {
    const terms = [p.date, ...(p.topic || "").trim().split(/\s+/)].map(normalize).filter(Boolean);
    const matched = base().filter(i => (!p.genres || i.genres?.includes(p.genres)) &&
      (!p.languages || i.languages?.includes(p.languages)) && (!p.decade || years(i)===p.decade) &&
      (!p.quality || quality(i)===p.quality) && (!p.rating || Number(i.rating)>=Number(p.rating)) &&
      (!p.creator || i.title===p.creator) && (!p.directors || i.directors?.includes(p.directors)) &&
      (!terms.length || i.topics?.some(t=>terms.every(k=>normalize(t).includes(k)))) &&
      (!p.watched || (p.watched==="seen" ? i.last : !i.last)) &&
      (!p.length || (p.length==="short" ? i.duration>0 && i.duration<5400 :
        p.length==="normal" ? i.duration>=5400 && i.duration<7200 : i.duration>=7200)));
    if (active.category!=="movie") return matched;
    const wanted = new Set(matched.map(key));
    const sets = groups().filter(g => g.type===(p.mode==="director" ? "director" : "saga") &&
      g.members.some(id => wanted.has(id)) && g.members.filter(id=>ids.has(id)).length>1);
    if (p.mode) return sets;
    const nested = new Set(sets.flatMap(g => g.members));
    return [...matched.filter(i => !nested.has(i.id)), ...sets];
  }
  function build() {
    if (!active) return;
    const catalog = all();
    if (source !== catalog) {
      ids.clear();
      for (const item of catalog) ids.set(item.id,item);
      source = catalog;
    }
    child = opened && groups().find(g => g.id===opened);
    if (opened) {
      current = child ? child.members.map(id=>ids.get(id)).filter(Boolean) : [];
      return;
    }
    const entries = select(active.filters);
    if (fresh && entries.length) {
      current = mix(entries,active.center || active.order[0]);
      active.center = "";
      fresh = false;
    } else {
      const rank = new Map(active.order.map((id,index)=>[id,index]));
      current = entries.sort((a,b)=>(rank.get(a.id)??Infinity)-(rank.get(b.id)??Infinity));
    }
    if (entries.length) active.order = current.map(key);
  }
  function enter(path) {
    const [name,mode,id] = path.split("/");
    const category = Object.hasOwn(labels,name) ? name : "movie";
    const next = category==="movie" && mode==="group" ? id : "";
    const session = sessions.get(category) || {category,order:[],center:"",filters:{}};
    if (!sessions.has(category)) sessions.set(category,session);
    if (active!==session) {
      fresh = true;
      if (category==="movie" && ["saga","director"].includes(mode)) session.filters = {mode};
    }
    active = session;
    opened = next;
    build();
  }
  function leave(reset = false) {
    active = child = source = null;
    opened = "";
    current = [];
    ids.clear();
    if (reset) sessions.clear();
  }
  function focus(id) {
    if (active && !opened && id) active.center = id;
  }
  function index() {
    return opened || !active ? 0 : Math.max(0,current.findIndex(e=>e.id===active.center));
  }
  function remix(filters) {
    if (!active || opened) return;
    if (filters) active.filters = filters;
    fresh = true;
    build();
  }
  return {
    labels, enter, leave, build, remix, focus, index, select, options,
    byId:id=>ids.get(id), current:()=>current, filters:()=>active?.filters || {},
    category:()=>active?.category || "movie", collection:()=>child, nested:()=>Boolean(opened),
    has:type=>groups().some(g=>g.type===type),
  };
};
