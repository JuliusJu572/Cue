"use strict";

// Results stay in this drawer. The public film gateway never sees a channel search.
window.createQuarkChannel = function ({query = "", address = "", telegram = null, gap = null, fallback = "", root, post, remove, run, draw, esc, button, current, preview}) {
  const get = selector => root.querySelector(selector);
  const terms = {query, page:1, source:telegram?.source || "", only:false, anchor:false, online:false};
  if (gap?.repair) { terms.repair = gap.spec; terms.only = true; }
  else if (gap) terms.gap = gap.spec;
  if (telegram?.before) terms.before=telegram.before;
  let direct = telegram?.post;
  let initial = telegram?.source ? telegram : null;
  let data, managing = Boolean(address), deleting = "", opened = false, timer, scroll = 0, revision = 0;
  const checked = new Map();
  function noteEpisode(ref,status) {
    if (ref && status && checked.get(ref)!=="found") checked.set(ref,status);
  }
  const source = () => data?.sources.find(x => x.name && x.name === terms.source);
  const count = () => data?.sources.reduce((n, x) => n + x.count, 0) || 0;
  const sources = () => data?.sources.filter(x => x.name) || [];
  const candidates = () => (data?.candidates || []).filter(c => !sources().some(s=>s.name.toLowerCase()===c.name.toLowerCase()));
  const running = () => data?.sources.some(x => x.running);
  const stop = () => { revision++; clearTimeout(timer); };
  const permalink = item => `https://t.me/${item.source}/${item.post}`;
  function link(item) {
    return `<a href="${esc(permalink(item))}" target="_blank" rel="noreferrer noopener" class="text-link muted">原帖 ↗</a>`;
  }

  function poll() {
    if (direct || !running() || terms.online || !current()) return;
    const id = revision;
    timer = setTimeout(async () => {
      if (id !== revision || !current()) return;
      try {
        const next = await post("channel/search", terms);
        if (id !== revision || !current()) return;
        const first = !sources().length || !data.total;
        const editing = root.contains(document.activeElement) &&
          document.activeElement.matches("input,select,textarea");
        if (editing || deleting || (!first && (terms.query || get(".drawer-body")?.scrollTop > 15))) {
          const span = get("#q-index-note");
          if (span && next.total!==data.total) span.textContent = `索引已更新 · ${next.total} 条，点搜索刷新`;
          else if (span && !next.sources.some(x=>x.running)) span.textContent = `本机索引 · ${data.total} 条 · ${data.quark_total} 条含夸克`;
          if (next.sources.some(x => x.running)) poll();
          return;
        }
        data = next;
        draw();
        poll();
      } catch { /* Manual refresh stays available. */ }
    }, 3000);
  }

  function load({page = 1, sync = false, add = "", drop = "", restore = false,
      candidate = "", forget = false, pause = "", resume = ""} = {}) {
    stop();
    terms.page = page;
    if (!terms.query) terms.online = false;
    const id = revision;
    run(direct ? "正在定位 Telegram 原帖…" : terms.online ? "正在搜索 Telegram 公开历史…" : "正在搜索频道…", async () => {
      if (direct) {
        data=null;
        const item = await post("channel/post",direct);
        return {sources:[],items:[item],total:1,errors:[],candidates:[],page:1};
      }
      if (drop) await remove(drop);
      if (candidate) await post("channel/candidates",{address:candidate,remove:forget});
      if (pause) await post("channel/"+encodeURIComponent(pause)+"/pause");
      if (resume) await post("channel/sync",{source:resume});
      if (id !== revision) return;
      if (add || sync || !opened) {
        await post("channel/sync", {address:add, automatic:!sync && !add, source:terms.source});
      }
      if (id !== revision) return;
      opened = true;
      return post("channel/search", terms);
    }, result => {
      if (id !== revision) return;
      if (add || drop || candidate) {
        address = deleting = "";
        managing = Boolean(candidate || drop);
      }
      data = result;
      if (initial) {
        const exact = sources().find(s=>s.name.toLowerCase()===initial.source.toLowerCase());
        if (exact) terms.source = exact.name;
        else { address=initial.address; managing=true; terms.source=""; delete terms.before; }
        initial = null;
      }
      draw();
      if (restore) get(".drawer-body").scrollTop = scroll;
      poll();
    });
  }

  function manageHtml() {
    const suggestions = candidates().map((s,index)=>`<li class="row-item q-tg-manage">
      <div class="row-main"><a class="text-link" href="https://t.me/s/${esc(s.name)}"
        target="_blank" rel="noreferrer noopener">@${esc(s.name)} ↗</a>
        <div class="row-sub">${esc(s.label || "尚未订阅")}</div></div>
      <div class="row-actions">${button("tg-use","添加","ghost btn-sm",`data-index="${index}"`)}
        ${button("tg-forget","移除","text-link muted",`data-index="${index}"`)}</div></li>`).join("");
    const rows = sources().map((s, index) => `<li class="row-item q-tg-manage">
      <div class="row-main">
        <div class="row-title">@${esc(s.name)}</div>
        <div class="row-sub num">${s.count} 条 · ${s.running ? "更新中" : s.paused ? "已暂停" : s.limited ? "达到容量上限" : s.more ? "可继续同步" : "已同步公开历史"}</div>
        <div class="row-sub num">${[s.oldest,s.latest].filter(Boolean).map(v=>esc(v)).join(" — ")}</div>
      </div>
      <div class="row-actions">
        ${deleting!==s.name && (s.running || s.more || s.paused) && !s.limited ?
          button(s.running?"tg-pause":"tg-resume",s.running?"暂停":"继续","text-link",`data-index="${index}"`) : ""}
        ${deleting === s.name
          ? button("tg-drop", "确认移除本机索引", "text-link", `data-index="${index}"`) + button("tg-keep", "取消", "text-link muted")
          : button("tg-remove", "移除", "text-link muted", `data-index="${index}"`)}
      </div>
    </li>`).join("");
    return `<div class="q-share stack">
      <div class="sheet-filter-top"><strong>Telegram 公开频道</strong>
        ${rows ? button("tg-done","‹ 返回搜索","drawer-back-btn") : ""}</div>
      <p class="help">仅索引公开消息和夸克分享，加密保存在本机。无需登录 Telegram。移除频道不会影响网盘文件。</p>
      <form class="q-line" id="q-tg-add" autocomplete="off">
        <input class="input" maxlength="160" aria-label="公开频道链接" id="q-tg-address"
          placeholder="https://t.me/s/… 或 @频道名" value="${esc(address)}" required>
        <button class="primary btn-sm" type="submit">添加频道</button>
      </form>
      <div class="sheet-filter-top">${button("tg-mark","先存为候选","text-link")}
        <span class="drawer-sub">已添加 ${sources().length} / ${data?.capacity || 12} 个</span></div>
      ${running() ? '<span class="drawer-sub" id="q-index-note">正在读取公开消息…</span>' : ""}
      <ul class="row-list">${rows}</ul>
      ${suggestions ? `<div><strong>候选频道</strong>
        <p class="help">仅保存在本机。点「添加」后才开始同步，请自行核对发布者及内容。</p>
        <ul class="row-list">${suggestions}</ul></div>` : ""}</div>`;
  }

  function row(item, index) {
    const shares = item.shares;
    const many = shares.length > 1;
    const matched = shares.filter(s=>s.matched).length;
    const external = item.providers?.length ? item.providers.join(" · ") : "无夸克直链";
    const buttons = shares.map((s, i) => `<div class="q-tg-link${s.matched?" q-tg-hit":""}">
      ${many ? `<span dir="auto" class="drawer-sub">${s.matched?"匹配":i+1} · ${esc(s.label)}</span>` : ""}
      ${checked.get(s.ref)==="found" ? `<span class="badge ok">含 ${esc(gap.code)}</span>` :
        checked.get(s.ref)==="absent" ? '<span class="drawer-sub">所查目录缺此集</span>' :
        s.preview===true ? '<span class="badge ok">已预览</span>' : s.preview===false ? '<span class="drawer-sub">上次预览失败</span>' : ""}
      ${s.imported ? '<span class="badge ok">曾转存</span>' : ""}
      ${button("tg-preview", gap?.repair?"比对缺集":"预览转存", many ? "text-link" : "primary btn-sm", `data-index="${index}" data-share="${i}"`)}
    </div>`);
    return `<li class="row-item q-tg-row">
      <div class="row-main">
        <div dir="auto" class="row-title">${esc(item.title)}</div>
        <div class="row-sub"><span>@${esc(item.source)}</span><span class="num">${esc(item.day)}</span>
          ${item.hint ? `<span class="q-tg-rank">${esc(item.hint)}</span>` : ""}
          ${!shares.length ? `<span>${esc(external)} · 仅原帖</span>` : ""}</div>
        ${item.excerpt ? `<div class="help q-excerpt" dir="auto">${esc(item.excerpt)}</div>` : ""}
        ${many && matched ? buttons.slice(0,matched).join("") : ""}
        ${many && shares.length>matched ? `<details><summary class="text-link">${matched?"同帖其他":""}${shares.length-matched} 个夸克分享</summary>${buttons.slice(matched).join("")}</details>` : ""}
      </div>
      <div class="row-actions">${many ? "" : buttons.join("")}${link(item)}</div>
    </li>`;
  }

  function html() {
    const errors = [...(data?.errors || []), ...(data?.sources || []).map(s => s.error)].filter(Boolean);
    const error = errors.length ? `<div role="alert" class="help error">${esc([...new Set(errors)].join(" · "))}</div>` : "";
    if (direct) return `<div class="sheet-filter-top q-tg-return">
      ${button("tg-list","‹ 频道搜索","drawer-back-btn")}<span class="drawer-sub">Telegram 公开消息</span></div>
      ${data?.items?.[0] ? `<ul class="row-list">${row(data.items[0],0)}</ul>` : '<p class="empty-row">无法定位此条公开消息</p>'}`;
    if (!data || !sources().length || managing) {
      const prompt = fallback && !sources().length ? '<p class="help">夸克中未找到匹配项。请先添加一个公开频道，或在主页粘贴具体帖子链接。</p>' : "";
      return error + prompt + (gap ? button("gap-link","粘贴夸克分享","text-link") : "") + manageHtml();
    }
    const options = sources().map(s => `<option value="${esc(s.name)}" ${s.name === terms.source ? "selected" : ""}>@${esc(s.name)}</option>`).join("");
    const note = terms.online ? "含在线历史" : running() ? "索引更新中" : "本机索引";
    const rows = data.items.map(row).join("");
    return `<div class="sheet-filter-bar q-tg-bar">
      ${fallback ? `<p class="q-lookup-note">${esc(fallback)}</p>` : ""}
      <form class="q-line" id="q-tg-search">
        <input id="q-query" class="input sheet-search-input" type="search" maxlength="100" autocomplete="off"
          aria-label="搜索频道消息" placeholder="片名、UP 主或 Telegram 链接" value="${esc(terms.query)}">
        <button class="primary btn-sm" type="submit">搜索</button>
        ${button("tg-refresh","更新","ghost btn-sm")}
      </form>
      <div class="sheet-filter-top q-tools">
        <div class="q-line q-tg-filter">
          <select class="select" id="q-tg-source" aria-label="筛选 Telegram 频道">
            <option value="">全部频道</option>${options}</select>
          <label><input type="checkbox" id="q-tg-only" ${terms.only ? "checked" : ""}>仅夸克</label>
          ${source()?.anchor ? `<label><input type="checkbox" id="q-tg-anchor" ${terms.anchor ? "checked" : ""}>从原链接往前</label>` : ""}
        </div>
        ${button("tg-manage", "管理频道", "text-link")}
      </div>
      <div class="sheet-filter-top q-tools">
        <span class="drawer-sub num" id="q-index-note">${note} · ${terms.query ? `${data.total} 条 · ${data.quark_total??0} 条含夸克` : `${data.total} / ${source()?.count || count()} 条`}</span>
        ${terms.query && !terms.online ? button("tg-online", "在线搜历史 ↗", "text-link", 'title="仅将当前关键词发给 Telegram"') : ""}
      </div>
      ${gap?.repair ? `<p class="help q-hole-list num">待补 · ${esc(gap.holes.slice(0,8).join("、"))}${gap.holes.length>8?" 等":""}</p>` : ""}
      ${gap ? `<div class="q-line q-gap-tools">
        ${terms.query!==gap.title ? button("tg-episode","按剧名找","text-link") : ""}
        ${gap.original && gap.original!==gap.title && gap.original!==terms.query ? button("tg-original","搜原名","text-link") : ""}
        ${button("gap-link","粘贴夸克分享","text-link")}
        ${data.related || terms.related ? button("tg-related",terms.related ? "隐藏相关消息" : `相关消息（${data.related}）`,
          "text-link", 'title="仅在正文提及剧名或特别篇"') : ""}</div>` : ""}
      ${terms.before ? button("tg-all-dates","清除原帖时间范围 ×","text-link") : ""}
      ${data.hidden ? button("tg-show-all",`显示其余 ${data.hidden} 条非夸克消息`,"text-link") : ""}
      ${terms.query && !terms.online ? '<span class="drawer-sub q-local-policy">仅在线搜索会将关键词发给 Telegram。</span>' : ""}
    </div>${error}
    ${rows ? `<ul class="row-list">${rows}</ul>` : `<div class="empty-row">${data.other_episodes || data.related ? `暂未找到${gap?.repair?"缺集所在季的资源":esc(gap?.code || "这一集")}，可尝试搜原名或在线搜历史。` : "没有匹配的消息，试试其他片名或在线搜历史。"}</div>`}
    ${data.has_more || data.page > 1 ? `<div class="q-pages">
      ${button("tg-prev","上一页","ghost btn-sm",data.page === 1 ? "disabled" : "")}
      <span class="help">第 ${data.page} 页</span>${button("tg-next","下一页","ghost btn-sm",data.has_more ? "" : "disabled")}</div>` : ""}
    <p class="help">仅转存有权使用的内容。频道信息由发布者提供，预览时会核对链接是否可用。</p>`;
  }

  function submit(form) {
    if (form === "q-tg-add") {
      address = get("#q-tg-address").value.trim();
      if (!address) return;
      const parsed=cueDiscovery.telegram(address);
      terms.before=parsed?.before || 0;
      Object.assign(terms,{source:parsed?.source || "",anchor:false, online:false});
      load({add:address});
    } else if (form === "q-tg-search") {
      fallback="";
      const value=get("#q-query").value.trim();
      const parsed=cueDiscovery.telegram(value);
      terms.related=false;
      if (parsed?.invalid) {
        const input=get("#q-query");
        input.setCustomValidity("请输入公开频道或消息链接");
        input.addEventListener("input",()=>input.setCustomValidity(""),{once:true});
        input.reportValidity();
        return;
      }
      if (parsed?.post) { direct=parsed.post; load(); return; }
      if (parsed?.source) {
        terms.anchor = false;
        initial=parsed;
        terms.source=parsed.source;
        terms.before=parsed.before || 0;
      }
      terms.query = parsed?.source ? parsed.query || "" : value;
      terms.online = false;
      load();
    }
  }

  function handle(action, index, number) {
    if (action==="tg-list") { direct=null; data=null; terms.online=false; return load(); }
    if (action==="tg-related") { terms.related=!terms.related; return load(); }
    if (action==="tg-all-dates") { delete terms.before; terms.online=false; return load(); }
    if (action==="tg-show-all") { terms.only=false; terms.online=false; return load(); }
    if (gap && ["tg-episode","tg-original"].includes(action)) {
      terms.related=false;
      terms.query=(action==="tg-original"?gap.original:gap.title).slice(0,100);
      terms.online=false;
      return load();
    }
    if (["tg-use","tg-forget","tg-mark","tg-pause","tg-resume"].includes(action)) {
      terms.online = false;
      if (action==="tg-pause") return load({pause:sources()[index].name});
      if (action==="tg-resume") return load({resume:sources()[index].name});
      if (action==="tg-mark") {
        const input = get("#q-tg-address");
        if (!input.reportValidity()) return;
        address = input.value.trim();
        if (address) load({candidate:address});
        return;
      }
      const c = candidates()[index];
      if (!c) return;
      if (action==="tg-forget") return load({candidate:"@"+c.name,forget:true});
      Object.assign(terms,{source:c.name, anchor:false,before:c.anchor||0,query:gap ? gap.title.slice(0,100) : ""});
      return load({add:`https://t.me/s/${c.name}`+(c.anchor?"?before="+c.anchor:"")});
    }
    if (action === "tg-preview") {
      const item = data.items[index];
      stop();
      scroll = get(".drawer-body").scrollTop;
      const share = item.shares[number];
      preview({ref:share.ref,title:item.shares.length>1 ? share.label : item.title,
        related:["仅正文提及","特别篇"].includes(item.hint),source:item.source,url:permalink(item)});
      return;
    }
    if (action === "tg-next" || action === "tg-prev") return load({page:terms.page + (action === "tg-next" ? 1 : -1)});
    if (action === "tg-online") {
      terms.query = get("#q-query").value.trim();
      if (cueDiscovery.telegram(terms.query)) return submit("q-tg-search");
      if (terms.query) { terms.online = true; load(); }
      return;
    }
    if (action === "tg-refresh") { terms.online = false; return load({sync:true}); }
    if (action === "tg-filter") {
      if (terms.source!==get("#q-tg-source").value) delete terms.before;
      terms.source = get("#q-tg-source").value;
      terms.anchor = Boolean(get("#q-tg-anchor")?.checked && source()?.anchor);
      terms.only = get("#q-tg-only").checked;
      terms.online = false;
      terms.query = get("#q-query").value.trim();
      return load();
    }
    if (action === "tg-drop" && deleting && deleting === sources()[index]?.name) {
      Object.assign(terms,{source:"",anchor:false,online:false,before:0});
      return load({drop:deleting});
    }
    deleting = action === "tg-remove" ? sources()[index].name : "";
    if (action === "tg-manage") {
      terms.online = false;
      managing = true;
    }
    if (action === "tg-done") managing = false;
    draw();
  }
  function back() {
    if (direct && opened) { direct=null; load(); return true; }
    if (managing && sources().length) { managing = false; deleting = ""; draw(); return true; }
    return false;
  }
  function fallbackTo(query,message) {
    terms.query=query; terms.online=false; fallback=message; direct=null;
    return load();
  }
  return {load, stop, html, submit, handle, back, fallbackTo, noteEpisode, restore:() => load({page:terms.page, restore:true})};
};
