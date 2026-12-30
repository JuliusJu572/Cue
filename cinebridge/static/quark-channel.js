"use strict";

// Results stay in this drawer. The public film gateway never sees a channel search.
window.createQuarkChannel = function ({query = "", address = "", root, post, remove, run, draw, esc, button, current, preview}) {
  const get = selector => root.querySelector(selector);
  const terms = {query, page:1, source:"", only:true, anchor:false, online:false};
  let data, managing = Boolean(address), deleting = "", opened = false, timer, scroll = 0, revision = 0;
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
    if (!running() || terms.online || !current()) return;
    const id = revision;
    timer = setTimeout(async () => {
      if (id !== revision || !current()) return;
      try {
        const next = await post("channel/search", terms);
        if (id !== revision || !current()) return;
        const first = !sources().length || !data.total;
        const editing = root.contains(document.activeElement) &&
          document.activeElement.matches("input,select,textarea");
        if (editing || deleting || (!first && get(".drawer-body")?.scrollTop > 15)) {
          const span = get("#q-index-note");
          if (span) span.textContent = "有新消息可用，点搜索刷新";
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
    run(terms.online ? "正在搜索 Telegram 公开历史…" : "正在读取频道…", async () => {
      if (drop) await remove(drop);
      if (candidate) await post("channel/candidates",{address:candidate,remove:forget});
      if (pause) await post("channel/"+encodeURIComponent(pause)+"/pause");
      if (resume) await post("channel/sync",{source:resume});
      if (add || sync || !opened) {
        await post("channel/sync", {address:add, automatic:!sync && !add, source:terms.source});
      }
      opened = true;
      return post("channel/search", terms);
    }, result => {
      if (id !== revision) return;
      if (add || drop || candidate) {
        address = deleting = "";
        managing = Boolean(candidate || drop);
      }
      data = result;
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
        <span class="drawer-sub">已添加 ${sources().length} / 8 个</span></div>
      ${running() ? '<span class="drawer-sub" id="q-index-note">正在读取公开消息…</span>' : ""}
      <ul class="row-list">${rows}</ul>
      ${suggestions ? `<div><strong>候选频道</strong>
        <p class="help">仅保存在本机。点「添加」后才开始同步，请自行核对发布者及内容。</p>
        <ul class="row-list">${suggestions}</ul></div>` : ""}</div>`;
  }

  function row(item, index) {
    const shares = item.shares;
    const many = shares.length > 1;
    const buttons = shares.map((s, i) => `<div class="q-tg-link">
      ${many ? `<span dir="auto" class="drawer-sub">${i+1} · ${esc(s.label)}</span>` : ""}
      ${s.imported ? '<span class="badge ok">曾转存</span>' : ""}
      ${button("tg-preview", "预览转存", many ? "text-link" : "primary btn-sm", `data-index="${index}" data-share="${i}"`)}
    </div>`).join("");
    return `<li class="row-item q-tg-row">
      <div class="row-main">
        <div dir="auto" class="row-title">${esc(item.title)}</div>
        <div class="row-sub"><span>@${esc(item.source)}</span><span class="num">${esc(item.day)}</span>
          ${!shares.length ? '<span>无夸克直链</span>' : ""}</div>
        ${item.excerpt ? `<div class="help q-excerpt" dir="auto">${esc(item.excerpt)}</div>` : ""}
        ${many ? `<details><summary class="text-link">${shares.length} 个夸克分享</summary>${buttons}</details>` : ""}
      </div>
      <div class="row-actions">${many ? "" : buttons}${link(item)}</div>
    </li>`;
  }

  function html() {
    const errors = [...(data?.errors || []), ...(data?.sources || []).map(s => s.error)].filter(Boolean);
    const error = errors.length ? `<div role="alert" class="help error">${esc([...new Set(errors)].join(" · "))}</div>` : "";
    if (!data || !sources().length || managing) return error + manageHtml();
    const options = sources().map(s => `<option value="${esc(s.name)}" ${s.name === terms.source ? "selected" : ""}>@${esc(s.name)}</option>`).join("");
    const note = terms.online ? "含在线历史" : running() ? "索引更新中" : "本机索引";
    const rows = data.items.map(row).join("");
    return `<div class="sheet-filter-bar">
      <form class="q-line" id="q-tg-search">
        <input id="q-query" class="input sheet-search-input" type="search" maxlength="100" autocomplete="off"
          aria-label="搜索频道消息" placeholder="片名、UP 主、单期标题" value="${esc(terms.query)}">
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
        <span class="drawer-sub num" id="q-index-note">${note} · ${terms.query ? `匹配 ${data.total} 条` : `${data.total} / ${source()?.count || count()} 条`}</span>
        ${terms.query && !terms.online ? button("tg-online", "在线搜历史 ↗", "text-link", 'title="仅将当前关键词发给 Telegram"') : ""}
      </div>
      ${terms.query && !terms.online ? '<span class="drawer-sub">仅点「在线搜历史」时，将关键词发送给 Telegram。</span>' : ""}
    </div>${error}
    ${rows ? `<ul class="row-list">${rows}</ul>` : '<div class="empty-row">没有匹配的消息，试试简称、取消筛选或在线搜历史。</div>'}
    ${data.has_more || data.page > 1 ? `<div class="q-pages">
      ${button("tg-prev","上一页","ghost btn-sm",data.page === 1 ? "disabled" : "")}
      <span class="help">第 ${data.page} 页</span>${button("tg-next","下一页","ghost btn-sm",data.has_more ? "" : "disabled")}</div>` : ""}
    <p class="help">仅转存有权使用的内容。频道信息由发布者提供，预览时会核对链接是否可用。</p>`;
  }

  function submit(form) {
    if (form === "q-tg-add") {
      address = get("#q-tg-address").value.trim();
      if (!address) return;
      Object.assign(terms,{source:"", anchor:false, online:false});
      load({add:address});
    } else if (form === "q-tg-search") {
      terms.query = get("#q-query").value.trim();
      terms.online = false;
      load();
    }
  }

  function handle(action, index, number) {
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
      Object.assign(terms,{source:"", anchor:false,query:""});
      return load({add:`https://t.me/s/${c.name}`+(c.anchor?"?before="+c.anchor:"")});
    }
    if (action === "tg-preview") {
      const item = data.items[index];
      stop();
      scroll = get(".drawer-body").scrollTop;
      preview({ref:item.shares[number].ref, title:item.title, source:item.source, url:permalink(item)});
      return;
    }
    if (action === "tg-next" || action === "tg-prev") return load({page:terms.page + (action === "tg-next" ? 1 : -1)});
    if (action === "tg-online") {
      terms.query = get("#q-query").value.trim();
      if (terms.query) { terms.online = true; load(); }
      return;
    }
    if (action === "tg-refresh") { terms.online = false; return load({sync:true}); }
    if (action === "tg-filter") {
      terms.source = get("#q-tg-source").value;
      terms.anchor = Boolean(get("#q-tg-anchor")?.checked && source()?.anchor);
      terms.only = get("#q-tg-only").checked;
      terms.online = false;
      terms.query = get("#q-query").value.trim();
      return load();
    }
    if (action === "tg-drop" && deleting && deleting === sources()[index]?.name) {
      Object.assign(terms,{source:"",anchor:false,online:false});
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
    if (managing && sources().length) { managing = false; deleting = ""; draw(); return true; }
    return false;
  }
  return {load, stop, html, submit, handle, back, restore:() => load({page:terms.page, restore:true})};
};
