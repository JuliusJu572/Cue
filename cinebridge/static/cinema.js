"use strict";
// The private library supplies cards to Cue's existing stage and owns only the drawer content.
window.createCueCinema = function ({
  root, stage, api, esc, formatBytes, showToast, makeFallbackPoster, mount, active, visible, connect, close, refresh, findChannel,
}) {

  const get = selector => root.querySelector(selector);
  const post = (path, body = {}, signal) => api("/api/quark/" + path, {method:"POST", body, signal});
  const pathFor = item => `library/item/${item.id}`;
  const button = (action, text, cls = "ghost btn-sm", value = "") =>
    `<button type="button" data-wall="${action}" data-value="${esc(value)}" class="${cls}">${esc(text)}</button>`;
  const dots = values => values.filter(Boolean).join(" · ");
  const message = err => err.isHttpError && err.status !== 422 ? err.message : "暂时无法连接，请稍后重试";
  const clock = sec => {
    const n = Math.floor(sec || 0);
    return [n >= 3600 ? Math.floor(n / 3600) : null, Math.floor(n / 60) % 60, n % 60]
      .filter(t => t !== null).map(t => String(t).padStart(2, "0")).join(":");
  };
  const poster = item => item.art ? `/api/quark/poster/${item.art}` : makeFallbackPoster(item.title, item.year);
  const sections = {all:"全部",movie:"电影",series:"剧集",documentary:"纪录片",creator:"UP 主"};
  const section = item => item.shelf || (item.section==="animation" ? item.kind : item.section || item.kind);
  const creator = item => section(item) === "creator";
  const pending = item => !creator(item) && !item.matched;
  const series = item => item.kind === "series";
  const scale = item => creator(item) ? `${item.episodes} 期` : series(item) ? dots([item.seasons > 1 && `${item.seasons} 季`, `${item.episodes} 集`])
    : item.duration ? `${Math.round(item.duration / 60)} 分钟` : "电影";
  const caption = item => dots([item.year, series(item) ? scale(item) : item.quality || scale(item),
    creator(item) ? "B站 UP 主" : !item.matched ? "待匹配" : item.rating ? `★ ${item.rating}` : "夸克网盘"]);
  const segment = (name, options, current, action) =>
    `<div role="group" class="segmented compact num" aria-label="${esc(name)}">${options.map(([id, label]) =>
      `<button type="button" data-wall="${action}" data-value="${esc(id)}" class="${id === current ? "active" : ""}"
        aria-pressed="${id === current}">${esc(label)}</button>`).join("")}</div>`;

  let data = null, request = null, timer = null, account = 0, cards = [];
  let disconnected = false, error = "", page = null, player = null;
  const busy = () => data?.status.state === "busy";
  const items = () => data?.items || [];
  const label = () => disconnected ? "连接夸克" : busy() ? "正在更新" : "夸克影视库";
  const tone = () => disconnected || error || data?.status.state === "error" ? "warn" : busy() ? "blue" : "ok";
  function status() {
    if (disconnected) return "扫码后即可在本机查看电影和剧集";
    if (error) return error;
    const s = data?.status;
    if (!s) return "正在读取影视库…";
    if (busy()) return s.phase === "metadata" ? `正在匹配影片资料 · ${s.processed} / ${s.total}`
      : `正在扫描 · ${s.folders} 个目录 · ${s.videos} 个视频`;
    if (s.message) return s.message;
    if (data.stats?.limited || data.stats?.errors) return "部分目录未读完，请重试或缩小扫描范围";
    if (!data.updated) return "首次打开将自动识别影视目录";
    const stamp = new Date(data.updated * 1000).toLocaleString("zh-CN",
      {month:"numeric", day:"numeric", hour:"2-digit", minute:"2-digit", hour12:false});
    const channels = items().filter(creator).length;
    return dots([`${items().filter(i => i.matched).length} 部已匹配`, channels && `${channels} 位 UP 主`, `${stamp} 更新`]);
  }

  const deck = createCueDeck({data:()=>data,section});
  const glyph = path => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`;
  const glyphs = {
    filters:glyph("M3 7h4m4 0h10M3 17h10m4 0h4M7 4h4v6H7zM13 14h4v6h-4z"),
    shuffle:glyph("M3 6h2c5 0 9 12 13 12h3m-3-3 3 3-3 3M3 18h2c2 0 3-2 5-4m4-5c1-2 2-3 4-3h3m-3-3 3 3-3 3"),
    channel:glyph("m3 11 18-8-5 18-5-6-4 3v-5zM7 13l9-6-5 8"),
    back:glyph("m15 5-7 7 7 7"),
  };
  function filters() {
    if (!items().length) return "";
    const category = deck.category(), child = deck.collection(), p = deck.filters();
    if (deck.nested()) return `<div id="cinema-filters" class="cine-inside">
      <a href="#library/movie" class="cine-action">${glyphs.back}返回电影</a>
      <h1 class="hero-title">${esc(child?.title || "此合集已更新")}</h1>
    </div>`;
    const menu = Object.entries(deck.labels).map(([key,label]) =>
      `<a href="#library/${key}" ${category===key?'aria-current="page"':""}>${label}</a>`).join("");
    const mode = p.mode==="director" ? "导演作品" : p.mode==="saga" ? "系列" : "";
    const selections = [mode,p.creator,p.topic,p.date,p.genres,p.languages,p.decade,p.quality,p.directors,
      p.rating && p.rating+" 分以上",p.watched && (p.watched==="seen"?"看过":"未看"),p.length && "片长"].filter(Boolean);
    const summary = dots(selections.slice(0,2))+(selections.length>2 ? " +"+(selections.length-2) : "");
    const select = (name, label, entries, disabled=false) => `<label class="cine-field"><span>${label}</span>
      <select aria-label="${label}" name="${name}"${disabled?" disabled":""}>${entries.map(([value,text]) =>
        `<option value="${esc(value)}"${p[name]===value ? " selected" : ""}>${esc(text)}</option>`).join("")}
      </select></label>`;
    const modes = [["","单片与系列"],["saga","只看系列"],["director","导演作品"]]
      .filter(([key])=>!key || deck.has(key));
    const missing = [];
    const field = (name,label,always=false) => {
      const values = deck.options(name);
      if (p[name] && !values.includes(p[name])) values.unshift(p[name]);
      if (!values.length && always) missing.push(label);
      if (!values.length) return always ? select(name,label,[["","暂无资料"]],true) : "";
      return select(name,label,[["",name==="quality" ? "全部画质" : "全部"+label],...values.map(value=>[value,value])]);
    };
    const up = category==="creator";
    const primary = up ? field("creator","作者") +
      `<label class="cine-field"><span>单期</span><input name="topic" aria-label="单期关键词" type="search"
        maxlength="80" autocomplete="off" value="${esc(p.topic||"")}" placeholder="主题、期号或日期"></label>` + field("date","年份") :
      (category==="movie" && modes.length>1 ? select("mode","浏览",modes) : "") +
      field("genres","类型",true) + field("languages","语言",true) + field("decade","年代",true);
    const more = field("quality","最高画质") +
      (up ? "" : select("rating","评分",[["","全部评分"],["9","9 分及以上"],["8","8 分及以上"],["7","7 分及以上"],["6","6 分及以上"]])) +
      select("watched","播放记录",[["","全部"],["unseen","未看过"],["seen","看过"]]) +
      (category==="movie" ? select("length","片长",[["","全部片长"],["short","90 分钟内"],["normal","90 至 119 分钟"],["long","120 分钟及以上"]]) : "") +
      (up ? "" : field("directors","导演"));
    const advanced = ["quality","rating","watched","length","directors"].filter(k=>p[k]).length;
    const guidance = !missing.length || !items().some(i=>section(i)===category) ? "" :
      (busy() || data.online && data.tagsDue) ? "正在匹配影片资料，可先使用其他条件。" :
      "暂缺"+missing.slice(0,10).join("、")+"资料。"+(!data.online ? "可在管理影视库中开启在线匹配。" :
        missing.some(v=>v!=="年代") ? "可在影片详情中编辑标签或重新匹配。" : "可在影片详情中重新匹配。");
    const picker = `<details class="cine-picker">
      <summary class="cine-action ${summary?"is-filtered":""}" aria-label="筛选" title="${esc(summary||"筛选")}">
        ${glyphs.filters}<span>${esc(summary || "筛选")}</span></summary>
      <form class="cine-fields" aria-label="筛选${deck.labels[category]}"><section class="cine-options">${primary}
        <p class="cine-guidance" role="status">${guidance}</p>
        <details class="cine-additional" ${advanced?"open":""}><summary>更多条件${advanced?" · "+advanced:""}</summary>${more}</details></section>
        <div><button type="button" class="text-link" data-wall="reset">清空筛选</button>
        <button type="submit" aria-live="polite" class="primary btn-sm">查看 ${cards.length} 项</button></div>
      </form></details>`;
    return `<div id="cinema-filters">
      <nav class="cine-tabs" aria-label="影视库分类">${menu}</nav>
      <div class="cine-tools">${picker}
        ${cards.length>1?`<button type="button" data-wall="shuffle" class="cine-action">${glyphs.shuffle}换一批</button>`:""}
        <button type="button" data-wall="channel" class="cine-action">${glyphs.channel}频道找片</button>
      </div></div>`;
  }

  function empty() {
    const refine = items().length && Object.values(deck.filters()).some(Boolean);
    const title = disconnected ? "连接夸克网盘" : !data || busy() ? "正在整理你的影视库"
      : refine ? "没有符合条件的影片" : items().length ? "这里暂时没有"+deck.labels[deck.category()] : "还没有找到影片";
    const hint = refine ? "可以换个类型、语言或年代再试试" :
      (items().length && !busy()) || (!items().length && data?.updated && !busy() && !data.status.message && !error)
      ? "可从根目录、下载或转存目录自动发现影片，也可以手动选择文件夹" : status();
    return `<div class="mine-empty-stage">
      <h2 class="mine-empty-title">${title}</h2>
      <p class="mine-empty-desc" role="status">${esc(hint)}</p>
      <div class="mine-empty-actions">${disconnected ? button("connect","扫码连接","primary btn-sm")
        : refine ? button("reset","清空筛选","primary btn-sm")
        : data ? button("manage","管理影视库","primary btn-sm") : error ? button("reload","重试") : ""}</div>
    </div>`;
  }

  function build() {
    deck.build();
    cards = deck.current().map((i,n) => {
      if (i.members) {
        const members = i.members.map(deck.byId).filter(Boolean);
        const covers = members.filter(m=>m.art).slice(0,3);
        const first = covers[0] || members[0];
        const years = [...new Set(members.map(m=>m.year).filter(Boolean))];
        const timespan = years.length>1 ? years[0]+" – "+years.at(-1) : years[0];
        return {
          key:`group:${i.id}:${covers.map(m=>m.art).join("-")}`, libraryId:i.id,
          target:"#library/movie/group/"+i.id, kind:"collection", title:i.title, year:first.year,
          metaText:dots([members.length+" 部",timespan]), statusTone:"",
          badge:i.type==="director" ? "导演作品" : "系列", count:members.length,
          collage:covers.slice(1).map(poster), get poster(){return poster(first);},
        };
      }
      const sequential = deck.collection()?.type==="saga";
      return {
        key: `cinema:${i.id}:${i.art}`, libraryId:i.id, title:i.title, kind:i.kind, section:section(i), year:i.year,
        target:series(i) && !creator(i) ? "#library/"+section(i)+"/"+i.id : "",
        metaText:caption(i), statusTone:pending(i) ? "" : "ok",
        badge:sequential ? "第 "+(n+1)+" 部" : "", get poster(){return poster(i);},
      };
    });
  }
  function openCard(card) {
    const p = deck.filters();
    const query = card.section==="creator" ? [p.date,p.topic].filter(Boolean).join(" ") : "";
    void open(card.libraryId,null,false,query);
  }
  function prepare() {
    if (!visible()) { deck.leave(); cards=[]; return; }
    deck.enter(location.hash.split("/").slice(1).join("/"));
    build();
  }
  function remix(conditions) {
    deck.remix(conditions);
    build();
    refresh(true);
  }
  const selectedFilters = form => Object.fromEntries(new FormData(form));
  function newFilterForm() {
    const template = document.createElement("template");
    template.innerHTML = filters();
    return template.content.querySelector(".cine-fields");
  }
  // Metadata often arrives while the user is choosing a filter. Enable any
  // newly populated fields without taking focus or discarding pending edits.
  function updateFilters() {
    const bar = stage.querySelector("#cinema-filters");
    if (!bar) return;
    const menu = bar.querySelector(".cine-picker[open]");
    if (!menu) { bar.outerHTML = filters(); return; }
    const next = newFilterForm();
    if (!next) return;
    for (const previous of menu.querySelectorAll("select:disabled")) {
      const field = next.elements.namedItem(previous.name);
      if (field && !field.disabled) previous.replaceWith(field);
    }
    menu.querySelector(".cine-guidance").textContent = next.querySelector(".cine-guidance").textContent;
    menu.dataset.changed = "1";
    showCount(menu.querySelector("form"));
  }
  function showCount(form) {
    if (!form) return;
    const count = deck.select(selectedFilters(form)).length;
    const submit = form.querySelector('[type="submit"]');
    submit.textContent = count ? `查看 ${count} 项` : "没有匹配";
    submit.disabled = !count;
  }
  const recount = e => showCount(e.target.closest(".cine-fields"));
  stage.addEventListener("change",recount);
  stage.addEventListener("input",recount);
  stage.addEventListener("submit",e=>{
    if (!e.target.matches(".cine-fields")) return;
    e.preventDefault();
    remix(selectedFilters(e.target));
  });
  // The narrow layout has two dock rows. Measure its real edge instead
  // of guessing from the window height or obscuring the confirmation button.
  function sizePicker() {
    const form = stage.querySelector(".cine-picker[open] .cine-fields");
    if (!form) return;
    const dockTop = document.querySelector(".dock-wrap")?.getBoundingClientRect().top;
    const bottom = Math.min(window.innerHeight,dockTop || window.innerHeight);
    const top = form.getBoundingClientRect().top;
    form.style.maxHeight = Math.max(110, Math.floor(bottom-top-12))+"px";
  }
  stage.addEventListener("toggle",e=>{
    if (e.target.classList?.contains("cine-picker") && e.target.open) {
      if (e.target.dataset.changed) {
        const form = newFilterForm();
        if (form) e.target.querySelector("form").replaceWith(form);
        delete e.target.dataset.changed;
      }
      sizePicker();
    }
    if (e.target.classList?.contains("cine-additional") && e.target.open) {
      sizePicker();
      const panel = e.target.closest(".cine-options");
      panel.scrollTop += e.target.getBoundingClientRect().top - panel.getBoundingClientRect().top;
    }
  },true);
  window.addEventListener("resize",sizePicker);
  function closePicker() {
    const menu = stage.querySelector(".cine-picker[open]");
    if (menu) {
      menu.open = false;
      menu.querySelector("form").reset();
      const submit=menu.querySelector('[type="submit"]');
      submit.textContent="查看 "+cards.length+" 项";
      submit.disabled=!cards.length;
    }
    return menu;
  }
  document.addEventListener("pointerdown",e=>{
    if (!e.target.closest(".cine-picker")) closePicker();
  });
  stage.addEventListener("keydown",e=>{
    if (e.key==="Escape" && closePicker()) {
      e.stopPropagation();
      stage.querySelector(".cine-picker summary")?.focus();
    }
  });


  function authChanged(connected) {
    account++;
    shelves.dispose(true);
    clearTimeout(timer);
    clearTimeout(tagTimer);
    request?.abort();
    request = null;
    disconnected = !connected;
    data = null;
    cards = [];
    deck.leave(true);
    error = "";
    if (active()) close();
    if (visible()) {
      refresh();
      if (connected) void load(true);
    } else if (connected) void load(false,true,true);
  }

  // Revision polling does not resend the full catalog while the scanner is walking folders.
  let tagTimer, tagging = false;
  async function collectTags(generation) {
    if (tagging || !visible() || busy() || !data?.online || generation!==account) return;
    tagging = true;
    try {
      const result = await post("library/tags");
      if (account!==generation) return;
      if (!result.unavailable && visible()) await load(false,false);
    } catch { /* Cached facets and manual edits remain available offline. */ }
    finally { tagging = false; }
  }

  async function load(automatic = false, force = false, background = false) {
    if ((request && !force) || (disconnected && !automatic)) return;
    if (!background && !visible() && !active()) return;
    clearTimeout(timer);
    request?.abort();
    const controller = request = new AbortController();
    const generation = account;
    try {
      const result = await api(`/api/quark/library?revision=${data?.revision || ""}`, {signal:controller.signal});
      if (request !== controller || account !== generation) return;
      const wasFilling = data?.filling;
      const wasBusy = busy(), changed = Boolean(result.items) || error || disconnected || wasBusy !== (result.status.state === "busy");
      disconnected = false;
      error = "";
      data = {...data, ...result};
      if (result.items) build();
      if (changed || !items().length) refresh();
      if (wasFilling && !data.filling && result.items && active() && page?.mode==="detail") {
        const currentItem = page.item;
        if (currentItem?.gaps && Object.keys(currentItem.gaps).length) {
          void open(currentItem.id,page.prev,false,"",page.season);
        }
      }
      if (automatic && result.refresh && !busy()) {
        const started = await post("library/scan", {automatic:true}, controller.signal);
        if (request !== controller || generation !== account) return;
        data.status = started;
        refresh();
      }
      if (visible() && data?.tagsDue && !busy() && data.online) {
        clearTimeout(tagTimer);
        tagTimer = setTimeout(() => void collectTags(generation),2000);
      }
      if (active() && page?.mode === "manage") {
        if (wasBusy && !busy() && page.form.auto) sourceRows();
        managementStatus();
      }
      if (active() && page?.mode === "list" && (result.items || wasBusy !== busy())) listRows();
    } catch (err) {
      if (request !== controller || err.name === "AbortError") return;
      if (err.status === 401) {
        if (!disconnected || data) authChanged(false);
        return;
      }
      error = message(err);
      refresh();
    } finally {
      if (request === controller) {
        request = null;
        if (data?.filling) timer = setTimeout(() => void load(false,false,true), 2400);
        else if (busy() && visible()) timer = setTimeout(() => void load(), 1800);
      }
    }
  }

  function stop() {
    releasePlayer();
    page?.controller.abort();
    page = null;
  }
  const current = owner => active() && owner === page;
  function show(mode, title, body, {prev = null, tools = "", state = {}} = {}) {
    if (page?.mode === "list" || page?.mode === "detail") page.scroll = get(".drawer-body")?.scrollTop || 0;
    stop();
    page = {mode, prev, ...state, controller:new AbortController()};
    mount(`<div class="drawer-head cinema-head">
      <div class="drawer-head-left">${prev ? button("back","‹ 返回","drawer-back-btn") :
        shelves.use() ? button("return-shelf","‹ 返回选集","drawer-back-btn") : ""}
        <h2 class="drawer-title" id="drawer-title" title="${esc(title)}">${esc(title)}</h2></div>
      ${tools ? `<div class="drawer-head-right">${tools}</div>` : ""}
      <button type="button" class="icon-close" data-action="close-drawer" aria-label="关闭影视库详情">×</button></div>
      <div class="drawer-body q-body cinema-body">${body}</div>`);
    get(".icon-close")?.focus({preventScroll:true});
    return page;
  }

  function back() {
    if (page?.mode === "folder" && page.trail.length > 1) {
      void pickFolder(page.prev,page.trail.slice(0,-1));
      return true;
    }
    const prev = page?.prev;
    if (!prev) return false;
    if (prev.mode === "list") list(prev.query, prev.tab, prev.scroll, prev.limit);
    else if (prev.mode === "manage") manage(prev.prev, prev.form);
    else if (prev.mode === "detail") {
      detail(prev.item, prev.prev, prev.season, prev.issueQuery);
      if (prev.scroll) get(".drawer-body").scrollTop = prev.scroll;
    }
    else return false;
    return true;
  }

  // Local filtering only. Never send a library search through Cue's public source gateway.
  function list(query = "", tab = "all", scroll = 0, limit = 50) {
    if (disconnected) return connect();
    show("list", "夸克影视库", `<div class="sheet-filter-bar">
      <input type="search" id="cinema-search" value="${esc(query)}" class="input sheet-search-input"
        placeholder="搜索片名、导演、标签或单期标题" aria-label="筛选影视库" autocomplete="off">
      <div class="sheet-filter-top">
        ${segment("片库列表", [["all","全部"],["recent","最近播放"],["editions","多版本"],["pending","待匹配"]],tab,"tab")}
        <span id="cinema-results" class="drawer-sub num"></span>
      </div></div>
      <div id="cinema-rows"></div>`,
      {state:{query, tab, limit}, tools:button("manage","管理","text-link")});
    listRows();
    get(".drawer-body").scrollTop = scroll;
    void load();
  }
  const normalized = text => String(text).normalize("NFKC").toLowerCase().replace(/[\s._·:：,，-]/g,"").replace(/(?:恶搞)?恶g之家/g,"恶搞之家").replace(/星海城|新海誠/g,"新海诚");
  const titleMatches = (item,q) => [item.title, item.localTitle, item.original, item.year || "", ...(item.aliases || []), ...(item.genres || []), ...(item.languages || []), ...(item.directors || [])]
    .some(v => normalized(v).includes(q));
  function find(title,year) {
    const q = normalized(title);
    if (!q) return null;
    const found = items().filter(i=>!creator(i) && (!year || Number(i.year)===Number(year)) &&
      [i.title,i.original,i.localTitle,...i.aliases||[]].some(t=>t && normalized(t)===q));
    return found.length===1 ? found[0] : null;
  }
  const topicMatch = (item,q) => q && creator(item) && !titleMatches(item,q)
    ? item.topics?.find(t => normalized(t).includes(q)) : "";
  function listRows() {
    const container = get("#cinema-rows");
    if (!container) return;
    const q = normalized(page.query);
    const rows = matching(page.query,page.tab);
    renderList(rows,container,q);
  }
  function matching(term,tab="all") {
    const words = term.trim().split(/\s+/).map(normalized).filter(Boolean);
    const collections = (data?.collections||[]).filter(c=>words.length && words.every(w=>normalized(c.title).includes(w)));
    const groupHits = new Set(collections.flatMap(c=>c.members));
    const rows = items().filter(i => (groupHits.has(i.id) || words.every(w=>titleMatches(i,w) || topicMatch(i,w))) &&
      (tab === "recent" ? i.last : tab === "pending" ? pending(i) : tab === "editions" ? i.editions > 0 : true));
    if (tab === "recent") rows.sort((a,b) => b.last-a.last);
    else if (collections.length===1) {
      const rank = new Map(collections[0].members.map((id,index)=>[id,index]));
      rows.sort((a,b)=>(rank.get(a.id)??Infinity)-(rank.get(b.id)??Infinity));
    }
    return rows;
  }
  function renderList(rows,container,q) {
    get("#cinema-results").textContent = `${rows.length} 项`;
    const extra = page.query.trim() && page.query.length<=100 ? `<div class="cinema-tg-next">
      ${button("also-search","在 Telegram 频道中查找 ›","text-link")}</div>` : "";
    // Bound canvas fallbacks and DOM size, even for a large offline library.
    const more = rows.length > page.limit ? button("more","查看更多","ghost btn-sm") : "";
    container.innerHTML = rows.length ? `<ul class="row-list q-list">${rows.slice(0,page.limit).map(item =>
      `<li class="q-line"><button type="button" class="q-file" data-wall="open" data-value="${item.id}">
       <img class="cinema-thumb" src="${esc(poster(item))}" loading="lazy" alt="" data-art="${item.id}">
       <span class="row-main"><span class="row-title">${esc(item.title)}</span>
       <span class="row-sub num">${esc(dots([sections[section(item)], caption(item), page.tab === "editions" && `${item.versions} 个文件`]))}</span>
       ${topicMatch(item,q) ? `<span class="row-sub cinema-match">${esc(topicMatch(item,q))}</span>` : ""}</span>
       <span class="drawer-sub">${creator(item) ? "选期" : series(item) ? "选集" : "播放"} ›</span></button>
       ${pending(item) && data.online ? button("fix","匹配","text-link",item.id) : ""}</li>`).join("")}</ul>
        ${more ? `<div class="q-pages"><span class="help">已显示 ${page.limit} 项</span>${more}</div>` : ""}`
      : `<p class="help q-center">${page.query ? "没有找到相关影片" : page.tab === "recent" ? "播放后，最近看过的影片会出现在这里" :
        page.tab === "pending" ? "没有待匹配的影片" : page.tab === "editions" ? "没有多版本的内容" : esc(status())}</p>`;
    if (extra) container.insertAdjacentHTML("beforeend",extra);
  }
  root.addEventListener("error", e => {
    const id = e.target.dataset?.art;
    const item = id && items().find(i => i.id === id);
    if (item) {
      delete e.target.dataset.art;
      e.target.src = makeFallbackPoster(item.title, item.year);
    }
  }, true);

  function fail(owner, err) {
    if (!current(owner) || err.name === "AbortError") return;
    if (err.status === 401) {
      authChanged(false);
      showToast("请重新连接夸克网盘");
    } else {
      const hint = get("#cinema-error");
      if (hint) hint.textContent = message(err);
      else showToast(message(err));
    }
  }

  async function open(id, prev = null, correction = false, issueQuery = "", season = undefined) {
    const summary = items().find(i => i.id === id);
    const owner = show("loading", summary?.title || "夸克影视库",
      `<div class="q-busy" role="status"><span></span>正在读取影片…</div>`, {prev});
    try {
      const item = await api(`/api/quark/library/item/${id}`, {signal:owner.controller.signal});
      if (!current(owner)) return;
      if (correction) matchForm({item,prev});
      else if (series(item)) detail(item, prev,season,issueQuery || undefined);
      else await preferredPlay(item, mostRecent(item.files) || item.files[0], prev);
    } catch (err) {
      if (current(owner)) get(".drawer-body").innerHTML = '<p id="cinema-error" class="help q-center" role="alert"></p>';
      fail(owner,err);
      void load();
    }
  }

  function metadata(item, showSeriesRating=false) {
    const x = item.extra || {};
    const source = item.subject?.startsWith("tt") ? "IMDb" : "豆瓣";
    const facts = dots([item.year, scale(item), item.genres?.join(" · ") || x.info, !series(item) && x.rating && `${source} ${x.rating}`]);
    return `<div class="cinema-facts">
      <img class="cinema-art" src="${esc(poster(item))}" alt="" data-art="${item.id}">
      <div class="row-main">
        <h3 class="row-title">${esc(item.title)}</h3>
        ${item.original && item.original !== item.title ? `<p class="row-sub">${esc(item.original)}</p>` : ""}
        <p class="row-sub num">${esc(facts)}</p>
        ${series(item) && showSeriesRating ? `<div class="season-summary num">${cueSeasons.rating(item)}</div>` : ""}
        ${item.languages?.length ? `<p class="row-sub">原声 ${esc(item.languages.join("、"))}</p>` : ""}
        ${x.director ? `<p class="row-sub">导演 ${esc(x.director)}</p>` : ""}
        ${x.cast ? `<p class="row-sub">主演 ${esc(x.cast)}</p>` : ""}
        ${pending(item) ? '<p class="row-sub">待匹配 · 可直接播放网盘文件</p>' : ""}
      </div></div>
      ${x.overview ? `<p class="help cinema-overview">${esc(x.overview)}</p>` : ""}`;
  }
  function detailsHtml(item, showSeriesRating=false) {
    return `<section id="cinema-info" aria-label="影片资料">${metadata(item,showSeriesRating)}</section>
      <div class="q-footer">
        <span class="drawer-sub">${esc(dots(["夸克网盘", item.versions > 1 ? `${item.versions} 个文件` : item.quality]))}</span>
        ${!creator(item) ? button("tags","编辑标签","text-link") : ""}
        ${item.wikidata && /^Q\d+$/.test(item.wikidata) ? `<a class="text-link muted" target="_blank" rel="noreferrer noopener" href="https://www.wikidata.org/wiki/${item.wikidata}">资料来源 ↗</a>` : ""}
        ${creator(item) ? '<span class="drawer-sub">本机整理</span>'  : item.online ? button("match",item.matched ? "重新匹配" : "匹配海报和资料","text-link")
          : button("manage","在线匹配已关闭","text-link")}
      </div>`;
  }
  async function fetchInfo(owner) {
    const item = owner.item;
    if (!item.matched || !item.online || Object.keys(item.extra || {}).length) return;
    try {
      const extra = await post(pathFor(item)+"/info",{},owner.controller.signal);
      if (current(owner) && get("#cinema-info")) {
        item.extra = extra;
        get("#cinema-info").innerHTML = metadata(item,owner.mode!=="detail");
        const ratings=get(".cinema-rating");
        if (ratings) ratings.innerHTML=cueSeasons.rating(item)+cueSeasons.rating(item,owner.season);
      }
    } catch (err) {
      if (err.status === 401) fail(owner,err);
    }
  }

  const mostRecent = files => files.filter(f => f.progress).sort((a,b) => b.progress.updated-a.progress.updated)[0];
  const seasonText = number => number ? `第 ${number} 季` : "特别篇";
  const episodeText = f => f.episode ? `第 ${f.episode} 集` : f.label || f.name;
  const issueTitle = f => dots([f.episode && `第 ${f.episode} 期`, f.topic]);
  const issueKey = f => normalized(dots([f.episode, f.topic, f.date, f.album]));
  const episodeId = f => `${f.season}:${f.slot || f.episode || f.fid}`;
  function orderedEpisodes(item) {
    const episodes = new Map();
    for (const file of item.files) {
      const existing = episodes.get(episodeId(file));
      if (!existing || (file.progress?.updated || 0) > (existing.progress?.updated || 0)) {
        episodes.set(episodeId(file),file);
      }
    }
    return [...episodes.values()];
  }
  function topicRows() {
    const {item,issueQuery} = page;
    const q = (issueQuery || "").trim();
    const terms = q.split(/\s+/).map(normalized).filter(Boolean);
    const files = orderedEpisodes(item);
    const rows = files.filter(f => terms.every(term=>issueKey(f).includes(term)));
    const editions = versionCounts(item);
    get("#issue-count").textContent = q ? `找到 ${rows.length} 期` : `共 ${rows.length} 期`;
    get("#cinema-issues").innerHTML = rows.length ? rows.map(f => {
      const count = editions.get(episodeId(f));
      const stamp = f.progress?.done ? "已看完" : f.progress?.at ? `看到 ${clock(f.progress.at)}` : "";
      return `<li class="q-line">
        <button type="button" data-wall="play" data-value="${esc(f.fid)}" class="q-file">
          <span class="row-main"><span class="row-title">${esc(issueTitle(f))}</span>
            <span class="row-sub num">${esc(dots([f.date && f.date !== f.topic && f.date, f.duration && clock(f.duration),
              f.quality, count > 1 && `${count} 个版本`, f.adjusted && "本机标注", stamp]))}</span></span>
          <span class="drawer-sub">${f.progress?.at ? "继续" : "播放"} ›</span>
        </button></li>`;
    }).join("") : '<li class="help q-center">没有找到相关视频</li>';
  }

  function channel(item, prev, selectedQuery) {
    const recent = selectedQuery ? null : mostRecent(item.files);
    const q = prev?.mode === "list" ? prev.query.trim() : "";
    const issueQuery = selectedQuery ?? q.split(/\s+/).filter(w=>!titleMatches(item,normalized(w))).join(" ");
    const start = recent?.progress?.at ? button("play","继续播放","primary btn-sm",recent.fid) : "";
    show("detail",item.title,`<div class="cinema-channel">${metadata(item)}</div>
      <div class="sheet-filter-bar">
        <input type="search" id="issue-query" value="${esc(issueQuery)}" class="input sheet-search-input"
          placeholder="搜索标题、期号或日期" aria-label="筛选单期视频" autocomplete="off">
        <div class="sheet-filter-top"><span class="drawer-sub num" id="issue-count"></span>${start}</div>
      </div><ul id="cinema-issues" class="row-list q-list"></ul>`,
      {prev, state:{item,season:1,issueQuery}});
    topicRows();
  }

  function versionCounts(item) {
    const editions = new Map();
    for (const f of item.files) editions.set(episodeId(f),(editions.get(episodeId(f)) || 0)+1);
    return editions;
  }

  function findGap(item,season,episode,owner=null) {
    if (!item.gaps?.[season]?.includes(episode)) return;
    const gap = cueDiscovery.gap(item,season,episode);
    const returnSeries = owner ? () => open(item.id,owner.prev,false,"",season) : null;
    findChannel(item.title.slice(0,100),{gap,returnSeries});
  }
  function findRepair(item,season=0,owner=null) {
    const repair = cueBatch.context(item,season);
    if (!repair) return;
    const returnSeries = owner ? () => open(item.id,owner.prev,false,"",owner.season) : null;
    findChannel(item.title.slice(0,100),{repair,returnSeries});
  }
  function numberingNote(files,missing) {
    const conflicts = files.filter(f => f.checkSeasons?.length).map(f => f.episode);
    const notes = [];
    if (missing.length) notes.push(`未找到第 ${missing.join("、")} 集的文件${missing.length > 10 ? "等" : ""}`);
    if (conflicts.length) notes.push(`第 ${conflicts.join("、")} 集与其他季的同集号文件大小和时长相同，已保留各季标注。`);
    return notes.length ? `<p class="help cinema-numbering">${esc(notes.join("。"))}</p>` : "";
  }
  function seasonStrip(item,episodes,seasons,season) {
    const cards = seasons.map(n=>cueSeasons.card(item,n,episodes,esc,poster,{selected:n===season})).join("");
    return `<div class="cinema-rating season-summary">
        ${cueSeasons.rating(item)}${cueSeasons.rating(item,season)}</div>
      ${seasons.length>1 ? `<div class="season-strip" role="group" aria-label="海报选季">${cards}</div>` : ""}`;
  }

  function detail(item, prev, selected, issueQuery) {
    releasePlayer();
    if (creator(item)) return channel(item,prev,issueQuery);
    const recent = mostRecent(item.files);
    const episodes = series(item) ? orderedEpisodes(item) : [recent || item.files[0]];
    const index = recent ? episodes.findIndex(f => episodeId(f) === episodeId(recent)) : -1;
    const suggested = recent?.progress.done && episodes[index+1] ? episodes[index+1] : recent || episodes[0];
    const season = selected ?? suggested.season;
    const seasons = [...new Set(episodes.map(f => f.season))];
    const inSeason = episodes.filter(f => f.season === season);
    const editions = versionCounts(item);
    const next = season === suggested.season ? suggested : mostRecent(inSeason) || inSeason[0] || suggested;
    const label = next.progress?.at ? `继续播放 ${clock(next.progress.at)}` :
      recent && recent !== next && next === suggested ? "播放下一集" : "播放";
    const start = series(item) && next.episode ? `${label} · ${seasons.length > 1 ? seasonText(next.season) + " " : ""}${episodeText(next)}` : label;
    function choices() {
      const missing = item.gaps?.[season] || [];
      const holes = cueSeasons.missing(item);
      const actions = holes ? `<div class="q-line cinema-repair">${button("repair",`补缺集 · ${holes} 集`,"secondary btn-sm","0")}
        ${missing.length && holes>missing.length ? button("repair","仅补本季","text-link",String(season)) : ""}</div>` : "";
      return `${seasonStrip(item,episodes,seasons,season)}${actions}${numberingNote(inSeason,missing)}<div class="cinema-episodes ${season === 0 ? "cinema-specials" : ""}" role="group" aria-label="${seasonText(season)}选集">
        ${cueDiscovery.episodeList(inSeason,missing).map(f => f.missing ?
          `<button type="button" data-wall="gap" data-value="${f.episode}" class="ghost btn-sm cinema-gap"
            aria-label="第 ${f.episode} 集，去 Telegram 补集">第 ${f.episode} 集 · 补集</button>` :
          `<button type="button" data-wall="play" data-value="${esc(f.fid)}" class="ghost btn-sm ${f.progress ? "seen" : ""}"
            title="${esc(f.name)}">${esc(episodeText(f))}${editions.get(episodeId(f)) > 1 ? `<small aria-label="${editions.get(episodeId(f))} 个版本">×${editions.get(episodeId(f))}</small>` : ""}${f.progress?.done ? " ✓" : f.progress?.at ? ` · ${clock(f.progress.at)}` : ""}</button>`
        ).join("")}</div>${cueSeasons.source(item)}`;
    }
    const owner = show("detail",item.title, `<div class="cinema-start">
      ${button("play",start,"primary btn-sm",next.fid)}
      ${series(item) ? `<select class="select" id="cinema-season" aria-label="选择季">
        ${seasons.map(n => `<option value="${n}" ${n === season ? "selected" : ""}>${seasonText(n)}</option>`).join("")}
        </select>` : ""}</div>
      ${series(item) ? `<div id="cinema-choices">${choices()}</div>` : ""}
      ${detailsHtml(item)}`, {prev, state:{item,season}});
    const strip = get(".season-strip"), chosen = strip?.querySelector('[aria-pressed="true"]');
    if (chosen) strip.scrollLeft = chosen.offsetLeft - (strip.clientWidth-chosen.offsetWidth)/2;
    void cueSeasons.refresh(item,api,owner.controller.signal,()=>{
      if (!current(owner) || !get("#cinema-choices")) return;
      const scroll = get(".season-strip")?.scrollLeft || 0;
      const focused = document.activeElement;
      const currentSeason = focused?.dataset?.wall==="season" ? focused.dataset.value : null;
      get("#cinema-choices").innerHTML = choices();
      if (get(".season-strip")) get(".season-strip").scrollLeft = scroll;
      if (currentSeason) get(`.season-card[data-value="${currentSeason}"]`)?.focus({preventScroll:true});
    });
    void fetchInfo(owner);
  }

  const pendingSaves = new Set();
  function remember(finished = false) {
    const p = player;
    if (!p?.started || p.ended) return;
    const {video,item,file} = p;
    const seconds = Math.floor(video.currentTime || 0);
    if (!finished && (seconds === p.saved || !seconds)) return;
    const duration = Math.floor(Number.isFinite(video.duration) ? video.duration : file.duration);
    p.ended = finished;
    p.saved = seconds;
    file.progress = {at:finished ? 0 : seconds, duration, done:finished, updated:Date.now()/1000};
    const summary = items().find(i => i.id === item.id);
    if (summary) summary.last = file.progress.updated;
    const save = api(`/api/quark/${pathFor(item)}/progress`, {
      method:"POST", body:{fid:file.fid, seconds, duration, done:finished}, keepalive:true,
    }).catch(() => {});
    pendingSaves.add(save);
    save.finally(() => pendingSaves.delete(save));
  }

  async function finishPlayback() {
    releasePlayer();
    await Promise.allSettled([...pendingSaves]);
  }

  function releasePlayer() {
    if (!player) return;
    remember(player.video.ended);
    const {video} = player;
    player = null;
    video.pause();
    video.removeAttribute("src");
    video.load();
  }
  window.addEventListener("pagehide", () => remember());
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) remember();
    else if (visible()) void load();
  });

  function localLabel(item, file) {
    if (!series(item)) return "";
    const topic = creator(item);
    const original = file.originalPosition;
    const source = topic ? file.originalTopic : original ? `${seasonText(original[0])} 第 ${original[1]} 集` : "";
    return `<details class="cinema-source cinema-local">
      <summary>${topic ? "修改本机标题" : "修正本机季集号"}${file.adjusted ? " · 已标注" : ""}</summary>
      <form id="local-label">
        ${topic ? `<label class="drawer-sub">本期标题
          <input type="text" name="topic" class="input" value="${esc(file.topic)}" maxlength="160" required></label>` :
          `<div class="q-line">
            <label class="drawer-sub">季号（0 为特别篇）<input class="input num" type="number" name="season" min="0" max="99" value="${file.season}" required></label>
            <label class="drawer-sub">集号<input class="input num" type="number" name="episode" min="1" max="9999" value="${file.episode || ""}" required></label>
          </div>`}
        <p class="help">${source ? `原标注为「${esc(source)}」。` : ""}${topic ? "应用于本期的所有版本" : "只修改当前版本"}，不改网盘文件。保存后返回${topic ? "选期" : "选集"}。</p>
        <div class="q-line"><button type="submit" class="secondary btn-sm">保存标注</button>
          ${file.adjusted ? button("restoreLabel","恢复自动识别","text-link") : ""}</div>
        <p class="help" role="alert" id="label-error"></p>
      </form></details>`;
  }

  async function saveLabel(owner, reset = false) {
    if (owner.waiting || owner.mode !== "play") return;
    const fields = new FormData(get("#local-label"));
    const {item,file,prev} = owner;
    const change = reset ? {} : creator(item) ? {topic:fields.get("topic").trim()} :
      {season:Number(fields.get("season")),episode:Number(fields.get("episode"))};
    owner.waiting = true;
    try {
      const updated = await post(pathFor(item)+"/annotate", {fid:file.fid,...change},owner.controller.signal);
      if (!current(owner)) return;
      releasePlayer();
      const next = updated.files.find(f => f.fid === file.fid);
      if (file.progress) next.progress = file.progress;
      detail(updated,prev?.mode === "detail" ? prev.prev : prev,next.season,"");
      showToast(reset ? "已恢复自动识别" : "已保存本机标注");
      void load(false,true);
    } catch (err) {
      if (current(owner)) get("#label-error").textContent = err.status === 422 ? "请核对填写的内容" : message(err);
    } finally { owner.waiting = false; }
  }

  function sameCut(item, file, other) {
    return !creator(item) && file.duration>0 && file.duration===other.duration &&
      file.quality && file.quality===other.quality && (!series(item) ||
        (file.episode && file.episode===other.episode && episodeId(file)===episodeId(other)));
  }

  async function preferredPlay(item, file, prev) {
    if (!file) return;
    const others=item.files.filter(f=>f.fid!==file.fid && sameCut(item,file,f));
    if (!others.length) return play(item,file,prev);
    const owner=show("loading",item.title,
      `<div class="q-busy" role="status"><span></span>正在匹配双语版本…</div>`,{prev});
    const probe=new AbortController();
    owner.controller.signal.addEventListener("abort",()=>probe.abort(),{once:true});
    const limit=setTimeout(()=>probe.abort(),5500);
    let selected=file;
    try {
      const result=await post(pathFor(item)+"/subtitle-versions",{fid:file.fid},probe.signal);
      if (!current(owner)) return;
      item.subtitleLabels={...item.subtitleLabels,...result.labels};
      selected=others.find(f=>f.fid===result.fid && result.labels?.[f.fid]==="中英双语") || file;
    } catch (err) {
      if (err.status===401) return fail(owner,err);
      // A timed-out or unsupported track probe must not block normal playback.
    } finally { clearTimeout(limit); }
    if (current(owner)) play(item,selected,prev,file.progress?.at || 0,selected!==file ? file : null);
  }

  function play(item, file, prev, initial=file?.progress?.at, fallback=null) {
    if (!file) return;
    const versions = series(item) ? item.files.filter(f => episodeId(f) === episodeId(file)) : item.files;
    const episodes = series(item) ? orderedEpisodes(item) : [];
    const index = episodes.findIndex(f => episodeId(f) === episodeId(file));
    const other = (f,label) => f ? button("play",label,"text-link",f.fid) : "";
    const owner = show("play", item.title, `<div class="q-content cinema-player">
        <video controls playsinline preload="metadata" controlslist="nodownload" aria-label="${esc(item.title)}"></video></div>
      ${window.cueQuarkPlayer.controls}
      ${series(item) ? `<div class="cinema-line"><span class="drawer-sub num">${esc(creator(item)
        ? file.episode ? `第 ${file.episode} 期` : item.title
        : dots([seasonText(file.season),file.episode && episodeText(file)]))}</span>
        <div class="q-line">${other(episodes[index-1],creator(item) ? "上一期" : "上一集")}${button("episodes",creator(item) ? "选期" : "选集","text-link")}${other(episodes[index+1],creator(item) ? "下一期" : "下一集")}</div>
      </div>` : ""}
      ${creator(item) ? `<p class="row-title cinema-playing">${esc(issueTitle(file))}</p>` : ""}
      ${versions.length > 1 ? `<label class="q-line cinema-version"><span class="drawer-sub">版本</span>
        <select class="select" aria-label="切换播放版本" id="cinema-version">
        ${versions.map((f,n) => `<option value="${esc(f.fid)}" ${file === f ? "selected" : ""}>
          ${esc(dots([`版本 ${n+1}`,f.quality,item.subtitleLabels?.[f.fid],formatBytes(f.size)]))}</option>`).join("")}</select></label>` : ""}
      <details class="cinema-source"><summary>网盘文件</summary><p class="help">${esc([file.folder,file.name].filter(Boolean).join(" / "))}</p></details>
      ${localLabel(item,file)}
      ${detailsHtml(item,true)}`, {prev, state:{item,file,season:file.season}});
    const video = get("video");
    const p = player = {video,item,file,started:false,ended:false,saved:-1,checkpoint:0};
    video.addEventListener("playing", () => {
      if (player !== p) return;
      p.started = true;
      p.ended = false;
    });
    video.addEventListener("pause", () => { if (player === p && !video.ended) remember(); });
    video.addEventListener("ended", () => { if (player === p) remember(true); });
    video.addEventListener("timeupdate", () => {
      if (player !== p || !p.started || video.paused) return;
      if (Date.now()-p.checkpoint > 15000) {
        p.checkpoint = Date.now();
        remember();
      }
    });
    const signal = owner.controller.signal;
    window.cueQuarkPlayer.mount({
      video, bar:get(".q-quality"), signal, autoplay:true, initial,
      post, request:() => post("play", {fid:file.fid,parent:file.parent},signal),
      onUnavailable:() => {
        if (!fallback || !current(owner) || p.started) return false;
        play(item,fallback,prev,initial);
        return true;
      },
      beforeChange:() => {
        if (player !== p) return;
        remember(video.ended);
        p.started = false;
        p.checkpoint = 0;
      },
      onAuth:err => fail(owner,err),
    });
    void fetchInfo(owner);
  }

  function asDetail(owner) {
    if (owner.mode === "detail") return owner;
    const source = owner.prev?.mode === "detail" ? owner.prev : null;
    return {mode:"detail", item:owner.item, prev:source ? source.prev : owner.prev, season:owner.season,
      issueQuery:source?.issueQuery, scroll:source?.scroll};
  }
  function matchForm(owner) {
    const item = owner.item;
    show("match","匹配影片",`<div class="sheet-filter-bar">
      <div class="row-sub">${esc(item.files[0].name)}</div>
      <form class="q-line" id="cinema-lookup">
        <input class="input" id="cinema-match" type="search" maxlength="60" required autocomplete="off"
          aria-label="影片名称" placeholder="输入中文名或原名" value="${esc(item.localTitle)}">
        <button class="primary btn-sm" type="submit">搜索</button>
      </form>
      <p class="help">只用片名查找。核对原名和年份后，选择正确的${series(item) ? "剧集" : "电影"}。</p>
      ${item.matched ? button("choose","取消当前匹配，保留网盘文件","text-link") : ""}
      </div>
      <div id="cinema-candidates" aria-live="polite"></div><p id="cinema-error" class="help" role="alert"></p>`,
      {prev:asDetail(owner), state:{item}});
    get("#cinema-match").focus();
    get("#cinema-match").select();
  }
  async function lookup(owner) {
    if (owner.waiting) return;
    const slot = get("#cinema-candidates");
    slot.innerHTML = '<div class="q-busy"><span></span>正在查找影片资料…</div>';
    get("#cinema-error").textContent = "";
    owner.waiting = true;
    try {
      const result = await post(pathFor(owner.item)+"/search", {title:get("#cinema-match").value.trim()}, owner.controller.signal);
      if (!current(owner)) return;
      slot.innerHTML = result.items.length ? `<ul class="row-list q-list">${result.items.map(r =>
        `<li><button type="button" class="q-file" data-wall="choose" data-value="${esc(r.token)}">
        <span class="row-main"><span class="row-title">${esc(r.title)}</span>
        <span class="row-sub">${esc(dots([r.year,r.original !== r.title && r.original,r.episodes && `${r.episodes} 集`,
          r.subject.startsWith("tt") ? "IMDb 条目" : "豆瓣"]))}</span></span><span class="drawer-sub">选用</span></button></li>`).join("")}</ul>`
        : '<p class="help q-center">未找到候选，可以换用原名搜索</p>';
    } catch (err) {
      slot.textContent = "";
      fail(owner,err);
    } finally { owner.waiting = false; }
  }
  async function choose(owner, token) {
    if (owner.waiting) return;
    owner.waiting = true;
    try {
      const item = await post(pathFor(owner.item)+"/match", {token}, owner.controller.signal);
      if (!current(owner)) return;
      detail(item,owner.prev.prev,owner.prev.season);
      showToast(token ? "已更新影片资料" : "已取消匹配");
      void load(false,true);
    } catch (err) { fail(owner,err); }
    finally { owner.waiting = false; }
  }

  function managementStatus() {
    const slot = get("#cinema-progress");
    if (!slot) return;
    slot.textContent = status();
    get("#cinema-update").innerHTML = busy() ? button("cancel","停止更新","secondary btn-sm")
      : button("scan","保存并更新","primary btn-sm");
    get("#cinema-config").disabled = busy();
  }

  const sourceList = form => form.auto ? form.pinned : form.sources;
  function sourceForm() {
    const copy = s=>({folder:s.folder,name:s.name,kind:s.kind || "auto"});
    return {auto:data.auto,online:data.online,sources:data.sources.map(copy),pinned:(data.pinned || []).map(copy)};
  }
  async function includeFolder(folder) {
    if (!data && !disconnected) await load(false,true,true);
    if (!data || disconnected) return showToast("请先打开影视库并连接夸克");
    const form = sourceForm();
    const dest = sourceList(form);
    if (!dest.some(s=>s.folder===folder.folder)) {
      if (dest.length>=40) return showToast("最多选择 40 个目录");
      dest.push({...folder,kind:"auto"});
    }
    manage(null,form);
  }
  function manage(prev = null, saved = null) {
    if (disconnected) return connect();
    if (!data) { void load(true); return; }
    const form = saved || sourceForm();
    show("manage","管理影视库",`<div class="sheet-filter-bar">
      <div class="sheet-filter-top"><span class="drawer-sub num" id="cinema-progress" role="status"></span>
      <div id="cinema-update"></div></div></div>
      <fieldset id="cinema-config">
        <label class="q-file"><input id="cinema-auto" type="checkbox" ${form.auto ? "checked" : ""}>
          <span class="row-main"><span class="row-title">自动发现影视目录</span>
          <span class="row-sub">查找影视目录、转存和下载目录及根目录视频。没有标准目录时也会发现其他文件夹中的影片。可额外指定目录，关闭后只读取所选目录。</span></span></label>
        <div id="cinema-roots"></div>
        <label class="q-file"><input id="cinema-online" type="checkbox" ${form.online ? "checked" : ""}>
          <span class="row-main"><span class="row-title">在线匹配海报和影片资料</span>
          <span class="row-sub">用提取的片名、原名或公开条目编号查询 Cinemeta、IMDb、豆瓣和 Wikidata。分季资料还会查询 TVmaze 和烂番茄。UP 主视频仅用网盘缩略图。关闭后沿用已有资料。</span></span></label>
      </fieldset>
      <p class="help">距上次更新满 12 小时后，再次打开影视库会自动扫描。索引、海报和播放进度加密保存在本机。扫描不会改动网盘文件。</p>
      <p id="cinema-error" class="help" role="alert"></p>`,{prev,state:{form}});
    sourceRows();
    managementStatus();
  }
  function sourceRows() {
    const {form} = page;
    const sources = sourceList(form);
    const scanned = form.auto && data.auto ? data.sources.filter(s=>!sources.some(p=>p.folder===s.folder)) : [];
    const overview = scanned.length ? `<details class="cinema-source"><summary>自动发现 ${scanned.length} 个目录</summary>
      <p class="help">${esc(scanned.map(s=>s.name).join("、"))}</p></details>` : "";
    get("#cinema-roots").innerHTML = overview+`<ul class="row-list">${sources.map((s,index) =>
      `<li class="row-item"><span class="row-title">${esc(s.name)}</span>
      <div class="q-line">
        <select data-source="${index}" aria-label="目录类型" class="select">
        ${[["auto","自动"],["movie","电影"],["series","剧集"],["documentary","纪录片"],["creator","UP 主"]].map(([k,v]) =>
          `<option value="${k}" ${s.kind === k ? "selected" : ""}>${v}</option>`).join("")}</select>
        ${button("remove","移除","text-link",index)}</div></li>`).join("")}</ul>
      ${button("picker",form.auto ? "额外添加目录" : "选择网盘文件夹","text-link")}`;
  }

  async function pickFolder(prev, trail = [{folder:"0",name:"全部文件"}], number = 1) {
    const last = trail[trail.length-1];
    const owner = show("folder","选择目录", `<div class="sheet-filter-bar"><div class="sheet-filter-top">
      ${trail.length > 1 ? button("up","上一级","text-link") : ""}
      <span class="row-title">${esc(last.name)}</span>
      ${trail.length > 1 ? button("add","添加此目录","primary btn-sm") : ""}</div></div>
      <div id="cinema-folders"><div class="q-busy"><span></span>正在读取目录…</div></div>
      <p id="cinema-error" class="help" role="alert"></p>`,{prev,state:{trail,number}});
    try {
      const result = await post("files",{folder:last.folder,page:number,reuse:true},owner.controller.signal);
      if (!current(owner)) return;
      owner.folders = result.items.filter(row => row.kind === "folder");
      get("#cinema-folders").innerHTML = `<ul class="row-list q-list">${owner.folders.map((row,i) =>
        `<li><button class="q-file" type="button" data-wall="down" data-value="${i}">
        <span class="row-main row-title">${esc(row.name)}</span><span class="drawer-sub">›</span></button></li>`).join("")}</ul>
        ${!owner.folders.length ? '<p class="help q-center">这页没有子文件夹</p>' : ""}
        ${number > 1 || result.has_more ? `<div class="q-pages">${number > 1 ? button("folderPage","上一页","text-link",number-1) : ""}
        <span class="drawer-sub">第 ${number} 页</span>${result.has_more ? button("folderPage","下一页","text-link",number+1) : ""}</div>` : ""}`;
    } catch (err) {
      if (current(owner)) get("#cinema-folders").textContent = "";
      fail(owner,err);
    }
  }

  async function scan(owner, cancel = false) {
    if (owner.waiting) return;
    const {form} = owner;
    if (!cancel && !form.auto && form.sources.length>40) return showToast("手动模式最多保留 40 个目录");
    if (!cancel && !form.auto && !form.sources.length) return showToast("请先选择影视目录");
    owner.waiting = true;
    try {
      const state = await post(cancel ? "library/stop" : "library/scan",
        cancel ? {} : {config:{...form,sources:form.auto ? [] : form.sources}},owner.controller.signal);
      if (!current(owner)) return;
      data.status = state;
      managementStatus();
      refresh();
      void load(false,true);
    } catch (err) { fail(owner,err); }
    finally { owner.waiting = false; }
  }

  stage.addEventListener("click", e => {
    const b = e.target.closest("[data-wall]");
    if (!visible() || !b) return;
    switch (b.dataset.wall) {
      case "shuffle": remix(); break;
      case "reset": remix({}); break;
      case "channel": findChannel(""); break;
      case "manage": manage(); break;
      case "reload": void load(true,true); break;
      case "connect": connect(); break;
    }
  });
  root.addEventListener("input", e => {
    if (active() && e.target.id === "issue-query") {
      page.issueQuery = e.target.value;
      topicRows();
    }
    if (active() && e.target.id === "cinema-search") {
      page.query = e.target.value;
      page.limit = 50;
      listRows();
    }
  });
  root.addEventListener("submit", e => {
    if (active() && e.target.id === "lib-tag-fields") {
      e.preventDefault();
      void saveTags(page);
      return;
    }
    if (active() && e.target.id === "local-label") {
      e.preventDefault();
      void saveLabel(page);
      return;
    }
    if (!active() || e.target.id !== "cinema-lookup") return;
    e.preventDefault();
    void lookup(page);
  });
  root.addEventListener("change", e => {
    if (!active() || !page) return;
    const input = e.target;
    const {item, prev, form} = page;
    if (input.dataset.source) sourceList(form)[Number(input.dataset.source)].kind = input.value;
    if (input.id === "cinema-auto") {
      if (!input.checked) {
        const union = new Map([...form.sources,...form.pinned].map(s=>[s.folder,s]));
        form.sources = [...union.values()];
      }
      form.auto = input.checked;
      sourceRows();
    }
    if (input.id === "cinema-online") form.online = input.checked;
    if (input.id === "cinema-season") detail(item,prev,Number(input.value));
    if (input.id === "cinema-version") {
      const file=item.files.find(f=>f.fid===input.value);
      const at=player?.started && file && sameCut(item,player.file,file) ? player.video.currentTime : undefined;
      play(item,file,prev,at);
    }
  });
  root.addEventListener("click", e => {
    const b = e.target.closest("[data-wall]");
    if (!active() || !page || !b) return;
    const {wall:action, value} = b.dataset;
    const {item,prev,trail,form} = page;
    switch (action) {
      case "back": back(); break;
      case "return-shelf": close(); break;
      case "season": detail(item,prev,Number(value)); break;
      case "repair": findRepair(item,Number(value),page); break;
      case "gap": findGap(item,page.season,Number(value),page); break;
      case "also-search": findChannel(page.query.trim()); break;
      case "tab": list(page.query,value); break;
      case "open": void open(value,page); break;
      case "fix": void open(value,page,true); break;
      case "more": page.limit += 50; listRows(); break;
      case "play": void preferredPlay(item,item.files.find(f => f.fid === value),asDetail(page)); break;
      case "restoreLabel": void saveLabel(page,true); break;
      case "episodes": detail(item,prev?.mode === "detail" ? prev.prev : prev,page.season,prev?.issueQuery); break;
      case "tags": editTags(item,asDetail(page)); break;
      case "match": matchForm(page); break;
      case "choose": void choose(page,value); break;
      case "manage": manage(page.mode === "list" ? page : asDetail(page)); break;
      case "scan": void scan(page); break;
      case "cancel": void scan(page,true); break;
      case "picker": void pickFolder(page); break;
      case "up": void pickFolder(prev,trail.slice(0,-1)); break;
      case "down": {
        const folder = page.folders[Number(value)];
        void pickFolder(prev,[...trail,{folder:folder.fid,name:folder.name}]);
        break;
      }
      case "folderPage": void pickFolder(prev,trail,Number(value)); break;
      case "add": {
        const selected = trail[trail.length-1];
        const dest = sourceList(prev.form);
        if (!dest.some(s => s.folder === selected.folder)) {
          if (dest.length >= 40) return showToast("最多选择 40 个目录");
          dest.push({...selected,kind:"auto"});
        }
        manage(prev.prev,prev.form); break;
      }
      case "remove": sourceList(form).splice(Number(value),1); sourceRows(); break;
    }
  });
  function editTags(item,prev=null) {
    const field = (key,name) => `<label class="field-label">${name}
      <input class="input" autocomplete="off" name="${key}" value="${esc((item.custom?.[key]||[]).join("、"))}" maxlength="250"
        placeholder="${esc(item[key]?.join("、") || "暂缺")}"></label>`;
    show("tags","编辑标签",`<form id="lib-tag-fields" class="q-share stack">
      <h3 class="row-title">${esc(item.title)}</h3>
      ${field("genres","影片类型")}${field("languages","原始语言")}
      <p class="help">用顿号或逗号分隔多个标签，每项最多 12 个。留空时使用公开资料。语言描述作品原声，实际音轨以网盘文件为准。</p>
      <p id="cinema-error" role="alert"></p>
      <div class="btn-row"><button type="submit" class="primary btn-sm">保存到本机</button></div></form>`,
      {prev,state:{item}});
  }
  async function saveTags(owner) {
    const split = k => get(`[name="${k}"]`).value.split(/[、,，]/).map(s=>s.trim()).filter(Boolean);
    const genres = split("genres"), languages = split("languages");
    if ([genres,languages].some(a=>a.length>12 || a.some(v=>v.length>24))) {
      get("#cinema-error").textContent="每个标签最多 24 个字，每项最多 12 个标签";
      return;
    }
    try {
      const result = await post(pathFor(owner.item)+"/tags",{genres,languages},owner.controller.signal);
      if (!current(owner)) return;
      Object.assign(owner.item,result);
      showToast("已更新本机标签");
      if (!back()) close();
      await load(false,true,true);
    } catch (err) { fail(owner,err); }
  }

  if (globalThis.cueSeasons) cueSeasons.listen(root);
  const shelves = window.createCueShelves({
    stage,visible,data:()=>data,empty,esc,api,poster,makeFallbackPoster,scale,play,open,
    findChannel,findGap,findRepair,episodeId,orderedEpisodes,episodeText,seasonText,clock,tags:editTags,
  });
  const stageLabel = () => (deck.collection()?.title || deck.labels[deck.category()])+"海报横向浏览";
  function search(term) {
    if (!data) return null;
    if (!matching(term).length) return false;
    list(term);
    return true;
  }
  async function missingShows() {
    if (!data && !disconnected) await load(false,false,true);
    return items().filter(i=>i.missing>0).sort((a,b)=>a.title.localeCompare(b.title,"zh-CN"));
  }
  return {finishPlayback,shelves,load,find,search,missingShows,includeFolder,openCard,prepare,position:deck.index,focus:deck.focus,deck:() => cards, label, tone, filters, updateFilters, stageLabel, empty, list, open, stop, back, manage, authChanged};
};
