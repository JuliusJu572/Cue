"use strict";
// Local Quark drawer. Never send its queries, links or filenames to the public search gateway.
window.createQuarkLibrary = function ({ root, api, esc, formatBytes, showToast, mount, active, authChanged, showLibrary, includeFolder, episodeReady, missingShows, showSeries, close }) {
  const HOME = { folder: "0", name: "全部文件" };
  const paths = {
    cloud: "M6.5 18a4.5 4.5 0 1 1 .2-9A6 6 0 0 1 18 10a4 4 0 0 1 0 8Z",
    folder: "M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18",
    video: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM10 8l6 4-6 4Z",
    audio: "M9 17V5l11-2v12M9 9l11-2M9 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0M20 15a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    image: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2ZM3 16l5-5 4 4 4-5 5 6M14 7h.1",
    file: "M5 3h9l5 5v13H5ZM13 3v6h6M9 13h6M9 17h4",
    subtitle: "M3 5h18v14H3ZM6 12h4m3 0h5M6 15h8m2 0h2",
    arrow: "m9 6 6 6-6 6",
    refresh: "M20 10a8 8 0 1 0-1 7M20 4v6h-6",
    star: "M12 3l3 6 6 .9-4.5 4.4 1 6.2L12 17.6l-5.5 2.9 1-6.2L3 9.9 9 9Z",
    link: "m9 15 6-6M7 11l-2 2a4.2 4.2 0 0 0 6 6l2-2M17 13l2-2a4.2 4.2 0 0 0-6-6l-2 2",
  };
  const titles = { folder: "文件夹", video: "视频", audio: "音频", image: "图片", document: "文档", subtitle: "字幕", file: "文件" };
  const icon = name => `<svg aria-hidden="true" viewBox="0 0 24 24" class="q-icon"><path d="${paths[name] || paths.file}"/></svg>`;
  const button = (action, label, cls = "ghost btn-sm", attr = "") =>
    `<button type="button" data-q="${action}" class="${cls}" ${attr}>${label}</button>`;
  const get = selector => root.querySelector(selector);
  const current = () => q.trail[q.trail.length - 1];
  const post = (route, body = {}) => api("/api/quark/" + route, { method: "POST", body, signal: q.controller.signal });
  let q = null;

  function stop() {
    if (!q) return;
    q.playback?.abort();
    q.feed?.stop();
    get("video,audio")?.pause();
    clearTimeout(q.timer);
    q.controller.abort();
    q = null;
  }

  function open({ query = "", link = "", channel = false, address = "", telegram = null,
      gap = null, repair = null, returnSeries = null, fallback = false } = {}) {
    stop();
    q = {
      controller: new AbortController(), timer: null, auth: null, qr: null, busy: "", error: "",
      trail: [HOME], parents: [], page: 1, listing: null, filter: "all", query:channel ? "" : query, view: link ? "share" : channel ? "channel" : "files",
      gap, repair, plan:null, shows:[], returnSeries, fallback, fill:null, targets:null, seasonTicket:"", manual:false,
      link, passcode: "", share: null, chosen: new Set(), preview: null, prompt: "", progress: "",
    };
    const owner = q;
    q.feed = window.createQuarkChannel({
      query:channel ? query : "", address, telegram, gap:gap||repair, root, post, run, draw, esc, button,
      current:() => q === owner && q.view === "channel" && active() && !q.busy,
      remove:name => api("/api/quark/channel/" + encodeURIComponent(name), {method:"DELETE",signal:q.controller.signal}),
      preview:source => {
        q.plan = null;
        q.source = source;
        q.view = "share";
        q.prompt = q.link = q.passcode = "";
        if (q.progress === "pending") { check(5); draw(); return; }
        q.progress = "";
        previewShare();
      },
    });
    mount(header() + '<div class="drawer-body"></div>');
    void loadAccount();
  }

  function header() {
    const context = q.gap || q.repair;
    if (context) return `<div class="drawer-head q-head q-gap-head">
      ${button("return-series",q.repair && !q.repair.spec.season?"‹ 返回剧集":"‹ 返回选集","drawer-back-btn")}
      <h2 class="drawer-title" id="drawer-title"><span dir="auto">补集 · ${esc(context.title)}</span>
        <small class="num">${esc(q.fill?.batch && q.progress?`本次 ${q.fill.batch.total} 集`:context.code)}</small></h2>
      <button type="button" class="icon-close" data-action="close-drawer" aria-label="关闭补集">×</button>
    </div>`;
    const connected = q.auth?.connected;
    return `<div class="drawer-head q-head">
      <div class="drawer-head-left">
        <h2 id="drawer-title" class="drawer-title">${icon("cloud")}夸克网盘</h2>
        ${connected ? `<span class="drawer-sub q-account">${esc(q.auth.account)}</span>` : ""}
      </div>
      ${connected ? `<div class="segmented compact" role="group" aria-label="夸克网盘功能">
        ${[["files", "我的文件"], ["share", "转存分享"], ["channel", "频道"]].map(([id, label]) =>
          button(id, label, q.view === id ? "active" : "", `aria-pressed="${q.view === id}"`)).join("")}
      </div>` : ""}
      <button type="button" class="icon-close" data-action="close-drawer" aria-label="关闭夸克网盘">×</button>
    </div>`;
  }

  function draw() {
    if (!q || !active()) return;
    let body;
    if (q.busy) body = `<div class="q-busy" role="status"><span></span>${esc(q.busy)}</div>`;
    else if (!q.auth) body = button("status", "重新连接");
    else if (!q.auth.connected) body = loginHtml();
    else if (q.prompt === "disconnect") body = `<div class="q-center">
      <h3>断开夸克网盘？</h3>
      <p class="help">清除本机的夸克登录信息、常用目录、影视库、播放进度、频道与候选索引。网盘文件、已提交的转存任务不会被删除。</p>
      <div class="btn-row">${button("cancel", "取消")}${button("disconnect", "确认断开", "secondary btn-sm")}</div>
    </div>`;
    else if (q.preview) body = previewHtml();
    else if (q.view === "channel") body = q.feed.html();
    else if (q.view === "share") body = (q.source || q.gap || q.repair ? `<div class="sheet-filter-top q-tg-return">
      ${button("tg-return", "‹ 返回频道", "drawer-back-btn")}
      <span class="drawer-sub" dir="auto">${esc(q.source?.title || "夸克分享")}</span>
      ${q.source ? `<a class="text-link muted" href="${esc(q.source.url)}" target="_blank" rel="noreferrer noopener">原帖 ↗</a>` : ""}
    </div>` : "") + shareHtml();
    else body = filesHtml();
    q.playback?.abort();
    root.innerHTML = header() + `<div class="drawer-body q-body">
      ${q.error ? `<p class="help error q-error" role="alert">${esc(q.error)}</p>` : ""}${body}</div>`;
    if (q.preview && !q.busy) {
      const video = get("video");
      if (video && q.preview.file.kind === "video") {
        q.playback = new AbortController();
        const signal = q.playback.signal;
        const {fid,parent} = q.preview.file;
        window.cueQuarkPlayer.mount({
          video, bar:get(".q-quality"), signal,
          post:(route,body,s) => api("/api/quark/"+route,{method:"POST",body,signal:s}),
          request:() => api("/api/quark/play",{method:"POST", body:{fid,parent}, signal}),
          onAuth:() => { authChanged(false); open(); },
        });
      }
      get("audio,img")?.addEventListener("error", () => {
        const hint = get("#q-playback-note");
        if (hint) hint.textContent = "浏览器无法预览该格式或链接已过期，请重新打开或在夸克客户端查看。";
      });
    }
    if (q.prompt === "folder") get("#q-folder")?.focus();
    else if (!q.busy && !document.querySelector("dialog[open]")) {
      get(".q-head .icon-close")?.focus({ preventScroll: true });
    }
    const crumbs = get(".q-path");
    if (crumbs) crumbs.scrollLeft = crumbs.scrollWidth;
  }

  // A late reply from a closed drawer must not replace a new view or revive a login.
  async function run(message, work, complete) {
    if (!q || q.busy) return;
    const owner = q;
    clearTimeout(q.timer);
    q.busy = message;
    q.error = "";
    draw();
    try {
      const result = await work();
      if (owner !== q || !active()) return;
      q.busy = "";
      complete(result);
    } catch (err) {
      if (owner !== q || !active() || err.name === "AbortError") return;
      q.busy = "";
      if (err.status === 401) {
        authChanged(false);
        q.auth = { connected: false };
        q.trail = [HOME];
        q.parents = [];
        q.chosen.clear();
        q.listing = q.share = q.preview = q.plan = null;
        q.shows = [];
        q.query = q.link = q.passcode = q.prompt = "";
        q.progress = "";
        q.picking = q.targets = q.fill = null;
        q.seasonTicket = "";
        q.manual = false;
      }
      q.error = err.isHttpError ? err.message : "连接中断，请稍后重试";
      draw();
    }
  }

  function loadAccount() {
    return run("正在读取连接状态…", () => api("/api/quark/status", { signal: q.controller.signal }), auth => {
      q.auth = auth;
      if (!auth.connected) return draw();
      if (q.gap) resolveDestination();
      else q.trail = auth.home.folder === "0" ? [HOME] : [HOME, auth.home];
      if (auth.pending) q.progress = "pending";
      if (q.view === "channel") return q.feed.load();
      if (q.view === "share") {
        draw();
        if (auth.pending) check(5);
      } else loadFiles();
    });
  }

  function useTarget(index) {
    const path = q.targets?.paths[index];
    if (!path?.length) return;
    q.trail = [HOME, ...path];
    q.seasonTicket = q.targets.ticket;
    q.manual = false;
  }

  // Resolve the destination in parallel with channel search, without creating any folders.
  function resolveDestination() {
    const owner = q;
    q.targetPromise = post("library/destination", q.gap.spec).then(targets => {
      if (q !== owner || q.manual) return;
      q.targets = targets;
      if (targets.automatic && !q.picking) useTarget(0);
    }).catch(err => {
      if (q === owner) q.destError = err.isHttpError ? err.message : "未能读取季目录";
    }).finally(() => {
      if (owner === q && !q.busy && q.view === "share") {
        const node = get("#q-destination");
        if (node) node.outerHTML = destinationHtml();
        updateSelection();
      }
    });
  }

  function loginHtml() {
    if (q.qr) return `<div class="qr-panel q-login">
      <div class="qr-frame"><img class="qr-img" src="${esc(q.qr.image)}" alt="夸克网盘登录二维码"></div>
      <div class="qr-info">
        <div class="qr-status">用夸克 App 扫码并确认登录</div>
        <div class="qr-hint">二维码仅供本人使用，3 分钟内有效。关闭窗口会停止等待。</div>
        ${button("qr", "刷新二维码", "text-link")}
      </div></div>`;
    return `<div class="q-center">
      <div class="q-hero">${icon("cloud")}</div>
      <h3>打开你的夸克网盘</h3>
      <p class="help">浏览文件、搜索已存影片，或把夸克分享转存到指定目录。</p>
      ${button("qr", "扫码连接夸克", "primary")}
      <small>仅限本机访问 · 登录信息加密保存在本机</small>
    </div>`;
  }

  function qr() {
    q.qr = null;
    run("正在获取二维码…", () => post("qr/start"), data => {
      q.qr = data;
      draw();
      const owner = q;
      const poll = async () => {
        if (owner !== q || q.qr !== data) return;
        try {
          const result = await post("qr/poll", { id: data.id });
          if (owner !== q || q.qr !== data) return;
          if (result.status === "connected") {
            q.qr = null;
            authChanged(true);
            showToast("已连接夸克网盘");
            loadAccount();
          } else q.timer = setTimeout(poll, 2200);
        } catch (err) {
          if (owner !== q || q.qr !== data) return;
          q.qr = null;
          q.error = err.isHttpError ? err.message : "等待扫码时连接中断，请重新获取二维码";
          draw();
        }
      };
      q.timer = setTimeout(poll, 2000);
    });
  }

  // Keep browsing positions only for this drawer. No personal names go in browser history.
  function position() {
    return { trail: q.trail, page: q.page, query: q.query, filter: q.filter,
      scroll: get(".drawer-body").scrollTop };
  }

  function returnTo(index = q.parents.length - 1) {
    const prior = q.parents[index];
    if (prior) {
      q.parents.length = index;
      q.trail = prior.trail;
      q.query = prior.query;
      q.filter = prior.filter;
      loadFiles(prior.page, prior.scroll);
    } else {
      if (!q.query && q.trail.length > 1) q.trail = q.trail.slice(0, -1);
      q.query = "";
      q.filter = "all";
      loadFiles();
    }
  }

  function searchChannels(message) {
    const query = q.query;
    q.query = "";
    q.view = "channel";
    q.feed.fallbackTo(query, message);
  }

  function loadFiles(page = 1, scroll = 0, reuse = true) {
    q.page = page;
    q.prompt = "";
    q.preview = q.listing = null;
    q.view = "files";
    const fallback = q.fallback && q.query && page === 1;
    q.fallback = false;
    run(q.query ? "正在搜索夸克网盘…" : "正在读取目录…", async () => {
      try {
        return await post("files", { folder: current().folder, page, query: q.query, reuse });
      } catch (err) {
        if (!fallback || err.status === 401 || err.name === "AbortError") throw err;
        return null;
      }
    }, listing => {
      if (!listing) return searchChannels("夸克暂时无法查询，已搜索 Telegram 频道");
      if (fallback && !listing.items.length) return searchChannels("夸克中没有找到，已搜索 Telegram 频道");
      q.listing = listing;
      draw();
      if (scroll) get(".drawer-body").scrollTop = scroll;
    });
  }

  function metadata(f) {
    const parts = [];
    const date = new Date(f.updated < 1e12 ? f.updated * 1000 : f.updated);
    if (f.kind !== "folder") {
      const size = f.size >= 1024 ** 2 && f.size < 1024 ** 3 ? `${(f.size / 1024 ** 2).toFixed(1)} MB` : formatBytes(f.size);
      parts.push(size || "—");
    }
    if (f.updated && !isNaN(date)) parts.push(date.toLocaleDateString("zh-CN"));
    if (f.duration > 0) {
      const h = Math.floor(f.duration / 3600);
      const m = Math.floor(f.duration / 60) % 60;
      parts.push(`${h ? h + ":" : ""}${String(m).padStart(2, "0")}:${String(f.duration % 60).padStart(2, "0")}`);
    }
    if (f.width && f.height) parts.push(`${f.width} × ${f.height}`);
    const uhd = f.kind === "video" && (f.height >= 2160 || /(?:\b4k\b|2160p)/i.test(f.name));
    return `<span class="row-sub">${uhd ? '<span class="badge gold">4K</span>' : ""}
      <span class="num">${esc(parts.join(" · ") || titles[f.kind])}</span></span>`;
  }

  function row(f, index, share = false) {
    const folder = f.kind === "folder";
    const hint = share && q.gap && ({
      exact:"季集号匹配", number:"仅集号匹配", unknown:"需核对", different:"其他季集",
      season:"目标季", "other-season":"其他季", blocked:"不可选",
    })[f.match];
    const badge = hint ? `<span class="badge ${f.match==="exact" ? "ok" : ""}">${hint}</span>` : "";
    const label = `<span class="q-type q-${esc(f.kind)}">${icon(f.kind)}</span>
      <span class="row-main"><span class="row-title" dir="auto">${esc(f.name)}</span>${metadata(f)}</span>`;
    if (!share) return `<li>${button("item", label + (folder ? icon("arrow") : `<span class="badge">${esc(titles[f.kind])}</span>`),
      "q-file", `data-index="${index}"`)}</li>`;
    if (folder && q.gap) return `<li>${button("share-open",label + badge + icon("arrow"),"q-file",`data-index="${index}"`)}</li>`;
    const blocked = q.gap && !["exact","number","unknown"].includes(f.match);
    return `<li class="q-share-file">
      <label class="q-file${blocked?" q-disabled":""}">${label}${badge}<input type="checkbox" value="${esc(f.fid)}"
         data-q-select aria-label="选择 ${esc(f.name)}" ${blocked?"disabled":""} ${q.chosen.has(f.fid) ? "checked" : ""}></label>
      ${folder ? button("share-open","打开 ›","text-link",`data-index="${index}"`) : ""}
    </li>`;
  }

  function pages(list, shared = false) {
    if (!list || (list.page === 1 && !list.has_more)) return "";
    const prefix = shared ? "share-" : "";
    return `<div class="q-pages">
      ${button(prefix + "prev", "上一页", "ghost btn-sm", list.page === 1 ? "disabled" : "")}
      <span class="help">第 ${list.page} 页</span>
      ${button(prefix + "next", "下一页", "ghost btn-sm", list.has_more ? "" : "disabled")}
    </div>`;
  }

  function filesHtml() {
    const list = q.listing;
    const rows = list?.items.map((f, i) => {
      if (q.filter !== "all" && f.kind !== q.filter) return "";
      return row(f, i);
    }).join("");
    const trail = q.trail.map((part, index) => button("crumb", esc(part.name), "text-link",
      `data-index="${index}" title="${esc(part.name)}"`)).join(icon("arrow"));
    const pinned = current().folder === q.auth.home.folder;
    const previous = q.parents.at(-1);
    const empty = q.filter !== "all" ? "本页没有匹配的文件" : q.query ? "网盘里没有找到匹配的文件" : "这个文件夹是空的";
    return `<div class="sheet-filter-bar">
      <form id="q-search" class="q-line">
        <input id="q-query" class="input sheet-search-input" type="search" maxlength="100" value="${esc(q.query)}"
          placeholder="搜索夸克网盘中的文件或文件夹" aria-label="搜索夸克网盘" autocomplete="off">
        <button class="primary btn-sm" type="submit">搜索</button>
        ${button("refresh", icon("refresh"), "ghost q-square", 'aria-label="刷新目录" title="刷新目录"')}
      </form>
      <div class="sheet-filter-top">
        ${q.query ? `<div class="q-line">${button("clear", "‹ 返回目录", "drawer-back-btn")}
          <span class="drawer-sub">全盘搜索${list?.total != null ? ` · ${list.total} 项` : ""}</span></div>` :
          `<div class="q-path">${trail}</div>`}
        <div class="segmented compact" role="group" aria-label="筛选本页文件">
          ${[["all", "全部"], ["video", "视频"], ["subtitle", "字幕"]].map(([type, label]) =>
            button("filter", label, q.filter === type ? "active" : "", `data-filter="${type}" aria-pressed="${q.filter === type}"`)).join("")}
        </div>
      </div>
      ${q.query && !q.picking ? button("search-channel","在 Telegram 频道查找 ›","text-link q-lookup") : ""}
      ${!q.query && list ? `<div class="sheet-filter-top q-tools">
        <div class="q-line">
          ${previous || q.trail.length > 1 ? button("up", previous?.query ? "‹ 返回搜索" : "‹ 上一级", "drawer-back-btn") : ""}
          <span class="drawer-sub">${list.total != null ? `共 ${list.total} 项` : `本页 ${list.items.length} 项`}</span>
        </div>
        <div class="q-line">
          ${button("pin", icon("star") + (pinned ? "默认目录" : "设为默认"), "text-link" + (pinned ? " q-pinned" : ""), pinned ? "disabled" : "")}
          ${current().folder!=="0" && !q.picking ? button("include","加入影视库","text-link") : ""}
          ${button("new", "新建文件夹", "text-link")}
        </div>
      </div>` : ""}
      ${q.picking ? `<div class="sheet-filter-top q-dest">
        ${button("cancel", "取消选择", "text-link muted")}
        ${button("picked", "保存到此目录", "primary btn-sm", (!list || q.query || (q.gap && current().folder==="0")) ? "disabled" : "")}
      </div>` : ""}
      ${q.prompt === "folder" ? `<form class="q-line" id="q-create">
        <input class="input" id="q-folder" placeholder="文件夹名称" aria-label="文件夹名称" maxlength="255" required>
        ${button("cancel", "取消")}<button class="primary btn-sm" type="submit">创建</button></form>` : ""}
    </div>
    ${q.progress === "pending" ? button("share", "查看转存进度 ›", "text-link") : ""}
    ${list ? (rows ? `<ul class="row-list q-list">${rows}</ul>` : `<div class="empty-row">${empty}</div>`) :
      `<div class="empty-row">${button("root", "返回全部文件")}${button("refresh", "重新读取")}</div>`}
    ${pages(list)}
    <div class="q-footer">
      ${button("library","打开影视库","text-link")}
      <a href="https://pan.quark.cn/" target="_blank" rel="noopener noreferrer" class="text-link muted">夸克网页版 ↗</a>
      ${button("unlink", "断开连接", "text-link muted")}
    </div>`;
  }

  function previewHtml() {
    const { file, url, mime, text } = q.preview;
    let content = '<p class="help">该格式需要下载后用本地应用打开。</p>';
    if (file.kind === "video") content = `<video controls playsinline controlslist="nodownload" preload="metadata" aria-label="${esc(file.name)}"></video>`;
    else if (mime.startsWith("audio/")) content = `<audio controls src="${esc(url)}" preload="metadata"></audio>`;
    else if (mime.startsWith("image/")) content = `<img src="${esc(url)}" alt="${esc(file.name)}">`;
    else if (text !== undefined) content = `<pre dir="auto">${esc(text)}</pre>`;
    else if (mime === "text/plain") content = '<p class="help">文本超过 2 MB，请下载后查看。</p>';
    return `<div class="q-preview">
      <div class="q-line">${button("back", "‹ 返回列表", "drawer-back-btn")}
        ${file.kind === "video" ?
          `<span class="badge blue">在线播放</span>` :
          `<a href="${esc(url)}?download=1" download class="primary btn-sm">下载原文件</a>`}</div>
      <h3 class="row-title" dir="auto">${esc(file.name)}</h3>${metadata(file)}
      <div class="q-content">${content}</div>
      ${file.kind === "video" ? window.cueQuarkPlayer.controls : '<div id="q-playback-note" class="help"></div>'}
    </div>`;
  }

  function inspect(file) {
    const scroll = get(".drawer-body").scrollTop;
    if (file.kind === "video") {
      q.preview = {file, scroll, mime:"video/preview"};
      draw();
      return;
    }
    run("正在打开文件…", async () => {
      const signal = q.controller.signal;
      const info = await post("open", { fid: file.fid });
      const limit = 2 * 1024 * 1024;
      if (info.mime === "text/plain" && file.size <= limit) {
        const response = await fetch(info.url, { signal, headers: { Range: `bytes=0-${limit}` } });
        if (!response.ok) throw new Error("read");
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let bytes = 0, text = "";
        while (true) {
          const { value, done } = await reader.read();
          if (done) { info.text = text + decoder.decode(); break; }
          bytes += value.length;
          if (bytes > limit) { await reader.cancel(); break; }
          text += decoder.decode(value, { stream: true });
        }
      }
      return { ...info, file, scroll };
    }, data => { q.preview = data; draw(); });
  }

  function destinationHtml() {
    const resolved = !q.gap || q.manual || q.seasonTicket;
    const target = resolved ? q.trail.map(x => x.name).join(" / ") :
      q.destError || (q.targets ? "请选择本季的保存目录" : "正在查找对应的季目录…");
    const candidates = q.gap && !resolved && q.targets?.paths || [];
    return `<div id="q-destination">
      <div class="sheet-filter-top q-dest"><span class="q-line">${icon("folder")}
        <span>保存到</span><strong dir="auto">${esc(target)}</strong></span>
        ${button("pick", resolved ? "更改目录" : "选择目录", "text-link")}</div>
      ${candidates.map((parts,index) => button("use-target",esc(parts.map(p=>p.name).join(" / ")),
        "text-link q-target",`data-index="${index}"`)).join("")}
    </div>`;
  }

  function selection() {
    return q.share?.items.filter(f=>q.chosen.has(f.fid)) || [];
  }
  function readyToSave() {
    if (!q.gap) return Boolean(q.chosen.size);
    return (q.manual || q.seasonTicket) && current().folder!=="0" &&
      selection().filter(f=>f.kind==="video").length === 1;
  }
  function selectionLabel() {
    return q.gap ? "核对并转存" : `转存所选（${q.chosen.size}）`;
  }
  function updateSelection() {
    const proceed = get('[data-q="confirm"]');
    if (!proceed) return;
    proceed.disabled = !readyToSave();
    proceed.textContent = selectionLabel();
    const all = get('[data-q="all"]');
    if (all) all.textContent = q.chosen.size === q.share.items.length ? "取消全选" : "全选本页";
  }

  function taskHtml() {
    if (q.fill?.batch) return cueBatch.progress(q,esc,button);
    const task = q.progress;
    const activeGap = q.gap && q.fill && ["uid","season","episode"].every(k=>q.fill.gap[k]===q.gap.spec[k]);
    const indexing = ["scanning","indexing"].includes(q.fill?.state);
    const messages = {
      pending: indexing ? ["正在更新影视库", "已转存，正在核对季目录中的新文件。可关闭此页，Cue 会在后台继续。"]
        : ["正在转存", "夸克正在云端处理，可以稍后再查看进度。"],
      completed: q.fill ? ["影视库已更新", activeGap ? `${esc(q.gap.title)} · ${esc(q.gap.code)} 已入库。` : "已补齐这一集。"]
        : ["转存完成", "请在我的文件中查看已保存的内容。"],
      unverified: ["已转存，入库待核对", "暂未识别出新视频，请检查目标目录和文件名，避免重复转存。"],
      failed: ["转存未完成", "请检查分享权限及网盘剩余空间。"],
      idle: ["没有进行中的任务", "请在夸克网盘中确认文件是否已保存。"],
      uncertain: ["未能确认转存结果", "请先检查目标目录，避免重复转存。"],
    };
    const [title, note] = messages[task] || messages.uncertain;
    const update = (task==="completed" && !q.fill) || task==="unverified";
    return `<div class="q-center" role="status"><div class="q-hero">${icon("cloud")}</div><h3>${title}</h3>
      <p class="help">${note}</p><div class="btn-row">
        ${update ? button("update-library","更新影视库","secondary btn-sm") : ""}
        ${task==="pending" ? button("check","刷新进度","secondary btn-sm")
          : !q.gap ? button("another","转存其他分享") : ""}
        ${q.gap ? button("return-series",activeGap && task==="completed"?"查看这一集":"回到剧集","primary btn-sm")
          : button("files","查看我的文件","primary btn-sm")}</div></div>`;
  }

  function shareHtml() {
    if (q.progress) return taskHtml();
    if (q.plan) return cueBatch.preview(q,esc,formatBytes,button);
    const selected = q.chosen.size;
    const dest = q.repair ? "" : destinationHtml();
    if (q.prompt === "save") {
      const files = selection();
      const review = q.gap && (q.source?.related || files.some(f=>f.match!=="exact"));
      return `<div class="q-confirm"><h3>${q.gap ? `确认补齐 ${esc(q.gap.title)} · ${esc(q.gap.code)}？` : `确认转存 ${selected} 项？`}</h3>
        <ul class="q-chosen">${files.map(f =>
          `<li>${icon(f.kind)}<span dir="auto">${esc(f.name)}</span></li>`).join("")}</ul>
        ${files.some(f => f.kind === "folder") ?
          '<p class="help">所选文件夹会连同其中的内容一起保存。</p>' : ""}
        ${dest}
        ${review ? `<label class="q-review"><input type="checkbox" id="q-reviewed">我已核对剧名和集号，所选文件是 ${esc(q.gap.title)} · ${esc(q.gap.code)}</label>` : ""}
        ${q.gap ? '<p class="help">确认后仅保存所选文件，成功后自动更新影视库。</p>' : ""}
        <div class="btn-row">${button("cancel", "返回选择")}${button("save", "确认转存", "primary btn-sm",review || !readyToSave()?"disabled":"")}</div>
      </div>`;
    }
    if (!q.share) return `<form class="q-share stack" id="q-preview" autocomplete="off">
      ${q.source ? '<p class="help">可在原帖核对分享。如需提取码，请输入后重试。</p>' : `<label class="field-label" for="q-link">夸克分享链接</label>
      <textarea id="q-link" class="textarea" maxlength="2048" placeholder="粘贴 https://pan.quark.cn/s/… 或整段分享文案" required>${esc(q.link)}</textarea>`}
      <div class="q-line"><input class="input" id="q-code" type="password" autocomplete="off" maxlength="16"
         value="${esc(q.passcode)}" placeholder="提取码（如有）" aria-label="提取码">
         <button type="submit" class="primary">${q.repair?"比对缺集":"预览分享"}</button></div>${dest}
      <p class="help">${q.repair?"先按季比对缺集，确认后只转存勾选的文件。":"仅预览分享内容，确认后才会转存。磁力片源可在搜索结果中选择「下载到」。"}</p>
      ${q.auth?.lastBatch && !q.source && !q.gap && !q.repair ?
        `<div>${button("last-batch","查看上次补集结果","text-link")}</div>` : ""}
    </form>`;
    const trail = q.share.trail;
    const absent = q.gap && cueDiscovery.episodeStatus(q.share)==="absent";
    return `${q.shows.length?cueBatch.picker(q,esc,button):""}<div class="q-select">${dest}
        ${trail.length ? `<div class="q-line q-shared-trail">${button("share-up","‹ 上一级","drawer-back-btn")}
          <span class="drawer-sub" dir="auto">${esc(trail.map(v=>v.name).join(" / "))}</span></div>` : ""}
        ${absent ? `<div class="sheet-filter-top q-absent">
          <span>此目录未找到 ${esc(q.gap.code)}，可查看其他版本。</span>
          ${button("tg-return","换一条分享","ghost btn-sm")}</div>` : `<div class="sheet-filter-top">
          <div class="q-line">${q.source ? "" : button("edit", "‹ 更换链接", "drawer-back-btn")}
            ${q.gap ? '<span class="drawer-sub">选择 1 个视频，可附带字幕</span>' :
              button("all", selected === q.share.items.length ? "取消全选" : "全选本页", "text-link")}</div>
          ${button("confirm", selectionLabel(), "primary btn-sm", readyToSave() ? "" : "disabled")}
        </div>`}
      </div>
      ${q.share.items.length ? `<ul class="row-list q-list">${q.share.items.map((f, i) => row(f, i, true)).join("")}</ul>` :
        '<div class="empty-row">此分享没有可转存的文件</div>'}
      ${q.share.has_more || q.share.page > 1 ? '<p class="help">按页选择文件，翻页会清空当前选择。</p>' : ""}
      ${pages(q.share, true)}`;
  }

  function previewShare(folder = null, page = 1, descend = true) {
    const owner = q;
    const previous = q.share;
    q.plan = null;
    run(q.repair ? "正在比对分享和网盘中的缺集…" : "正在读取分享…", async () => {
      let data = await (folder === null ? post("share/preview", {
        link:q.link, channel_ref:q.source?.ref || "", passcode:q.passcode, page, gap:q.gap?.spec, repair:q.repair?.spec,
      }) : post("share/browse", {id:previous.id, folder, page}));
      if (owner!==q) return;
      if (q.repair) return post("share/compare",{id:data.id,...q.repair.spec});
      if (!q.gap && missingShows) {
        try { owner.shows=await missingShows(); } catch { owner.shows=[]; }
      }
      while (owner===q && q.gap && descend) {
        const next = cueDiscovery.nextFolder(data);
        if (!next) break;
        try {
          data = await post("share/browse",{id:data.id,folder:next.fid});
        } catch (err) {
          if (owner!==q || err.status===401 || err.name==="AbortError") throw err;
          q.error = "未能自动打开子目录，请手动选择";
          break;
        }
      }
      return data;
    }, data => {
      q.chosen.clear();
      if (q.repair) {
        q.plan = cueBatch.prepare(data);
        return draw();
      }
      if (q.gap) {
        data.items = cueDiscovery.rankedFiles(data.items);
        q.feed.noteEpisode(q.source?.ref,cueDiscovery.episodeStatus(data));
        const videos = data.items.filter(f=>f.kind==="video" && f.match==="exact");
        if (!q.source?.related && videos.length===1 && !data.has_more && page===1) q.chosen.add(videos[0].fid);
      }
      q.share = data;
      draw();
    });
  }

  function compare() {
    const uid=get("#q-repair-show")?.value;
    if (!uid) { get("#q-repair-show")?.focus(); return showToast("请先选择要补集的剧"); }
    run("正在比对分享和网盘中的缺集…",()=>post("share/compare",{id:q.share.id,uid,season:0}),result=>{
      q.plan=cueBatch.prepare(result);
      draw();
    });
  }

  function saveBatch() {
    const owner=q;
    const picks=cueBatch.picks(q.plan);
    if (!picks.length || picks.length>50) return;
    const request={id:q.plan.id,picks};
    run("正在提交选中的缺集…",async()=>{
      try {
        const result = await post("share/batch",request);
        void episodeReady();
        return result;
      } catch (err) {
        if (owner===q) {
          q.plan=q.share=null;
          if (!err.isHttpError) { q.progress="uncertain"; void episodeReady(); }
        }
        throw err;
      }
    },result=>{
      q.share=q.plan=null;
      q.chosen.clear();
      q.progress=result.status;
      q.fill=result.fill;
      q.auth.lastBatch=q.fill?.id || "";
      q.link=q.passcode="";
      draw();
      if (q.progress==="pending") q.timer=setTimeout(()=>check(450),700);
    });
  }

  function lastBatch() {
    const job=q.auth.lastBatch;
    if (!job || q.progress==="pending") return;
    q.link=get("#q-link")?.value || "";
    q.passcode=get("#q-code")?.value || "";
    run("正在读取上次补集结果…",()=>post("share/status",{job}),data=>{
      q.fill=data.fill;
      q.progress=data.status;
      draw();
    });
  }

  function returnToEpisodes() {
    if (q.returnSeries) q.returnSeries();
    else close();
  }

  async function check(remaining = 0) {
    const owner = q;
    if (!q || q.checking || q.progress !== "pending") return;
    clearTimeout(q.timer);
    q.checking = true;
    try {
      const data = await post("share/status",{job:q.fill?.id || ""});
      if (owner !== q) return;
      q.progress = data.status;
      q.fill = data.fill || null;
      if (q.fill?.batch) q.auth.lastBatch=q.fill.id;
      if (q.fill && (data.status==="completed" || (q.fill.batch && data.status!=="pending"))) void episodeReady();
      if (q.view !== "share") {
        if (data.status === "completed") showToast("夸克转存完成");
        if (data.status === "failed") showToast("转存未完成，请在夸克中查看");
        return;
      }
      q.error = "";
      draw();
      if (data.status === "pending" && remaining > 0) q.timer = setTimeout(() => check(remaining - 1), 2000);
    } catch (err) {
      if (owner !== q || q.view !== "share") return;
      if (err.status === 401) { open(); return; }
      q.error = err.isHttpError ? err.message : "请稍后刷新进度";
      draw();
    } finally {
      owner.checking = false;
    }
  }

  function save() {
    const body = { id: q.share.id, folder: current().folder, fids: [...q.chosen] };
    if (!readyToSave() || q.prompt !== "save") return;
    if (q.gap) {
      body.season_ticket = q.seasonTicket;
      body.manual_path = q.manual ? q.trail.slice(1).map(x=>x.name).join(" / ") : "";
      body.reviewed = Boolean(get("#q-reviewed")?.checked);
      if ((q.source?.related || selection().some(f=>f.match!=="exact")) && !body.reviewed) return;
    }
    const owner = q;
    q.prompt = "";
    q.progress = "uncertain";
    run("正在提交转存任务…", async () => {
      try {
        const result = await post("share/save",body);
        if (result.fill) void episodeReady();
        return result;
      } catch (err) {
        if (owner===q && err.status===409) {
          // Preflight rejected this selection before submitting anything to Quark.
          q.progress = "";
          if (q.gap && !q.manual && q.seasonTicket) resolveDestination();
        } else if (owner.gap) void episodeReady();
        throw err;
      }
    }, data => {
      q.link = q.passcode = "";
      q.share = null;
      q.chosen.clear();
      q.progress = data.status;
      q.fill = data.fill || null;
      if (q.fill) q.auth.lastBatch="";
      draw();
      if (data.status === "pending") q.timer = setTimeout(() => check(data.fill ? 120 : 12), 1200);
    });
  }

  function feed(restore = false) {
    if (q.picking) cancelPick();
    q.view = "channel"; q.preview = q.source = q.share = q.plan = null;
    q.prompt = q.error = q.link = q.passcode = "";
    q.chosen.clear();
    if (q.progress !== "pending") q.progress = "";
    if (restore) q.feed.restore();
    else q.feed.load();
  }

  function back() {
    if (!q || q.busy) return false;
    const scroll = q.preview?.scroll;
    if (q.view === "channel") {
      if (q.feed.back()) return true;
      if (q.returnSeries) { returnToEpisodes(); return true; }
      return false;
    }
    if (q.prompt) q.prompt = "";
    else if (q.preview) q.preview = null;
    else if (q.plan && !q.repair) q.plan=null;
    else if (q.view === "share" && q.share?.trail.length) {
      previewShare(q.share.trail.at(-2)?.folder || "0",1,false);
      return true;
    }
    else if (q.view === "share" && (q.source || q.gap || q.repair)) { feed(true); return true; }
    else if (q.view === "share" && q.share) { q.share = null; q.chosen.clear(); }
    else if (q.picking) { cancelPick(); }
    else if (q.view === "files" && (q.query || q.parents.length || q.trail.length > 1)) {
      returnTo();
      return true;
    }
    else return false;
    q.error = "";
    draw();
    if (scroll) get(".drawer-body").scrollTop = scroll;
    return true;
  }

  function cancelPick() {
    Object.assign(q, q.picking);
    q.picking = null;
    q.view = "share";
  }

  root.addEventListener("input", e => {
    if (!q || !active()) return;
    if (e.target.id === "q-link") q.link = e.target.value;
    if (e.target.id === "q-code") q.passcode = e.target.value;
    if (e.target.id==="q-reviewed") {
      get('[data-q="save"]').disabled = !e.target.checked || !readyToSave();
      return;
    }
    if (!e.target.matches("[data-q-select]")) return;
    if (q.gap && e.target.checked && q.share.items.some(f=>f.fid===e.target.value && f.kind==="video")) {
      for (const file of selection()) if (file.kind==="video") q.chosen.delete(file.fid);
      for (const other of root.querySelectorAll("[data-q-select]:checked")) {
        if (other!==e.target && !q.chosen.has(other.value)) other.checked=false;
      }
    }
    if (e.target.checked) q.chosen.add(e.target.value);
    else q.chosen.delete(e.target.value);
    updateSelection();
  });

  root.addEventListener("change", e => {
    if (q?.plan && active() && !q.busy && e.target.dataset.pick) {
      const {pick,index}=e.target.dataset;
      cueBatch.adjust(q.plan,Number(index),pick,pick==="version" ? e.target.value : e.target.checked);
      const y=get(".drawer-body").scrollTop;
      draw();
      get(".drawer-body").scrollTop=y;
      get(`[data-pick="${pick}"][data-index="${index}"]`)?.focus({preventScroll:true});
      return;
    }
    if (q && active() && !q.busy && e.target.matches("#q-tg-source,#q-tg-only,#q-tg-anchor")) q.feed.handle("tg-filter");
  });

  root.addEventListener("submit", e => {
    if (!q || !active()) return;
    e.preventDefault();
    if (q.busy) return;
    if (e.target.id.startsWith("q-tg-")) return q.feed.submit(e.target.id);
    if (e.target.id === "q-search") {
      const term = get("#q-query").value.trim();
      if (!q.picking && /pan\.quark\.cn\/s\//i.test(term)) {
        q.source = null;
        q.link = term;
        q.view = "share";
        q.share = null;
        q.prompt = q.passcode = "";
        q.chosen.clear();
        draw();
        return;
      }
      if (!term && q.query) { returnTo(); return; }
      if (term && !q.query) q.parents.push(position());
      q.query = term;
      q.filter = "all";
      loadFiles();
    } else if (e.target.id === "q-create") {
      const name = get("#q-folder").value.trim();
      if (!name) return;
      q.prompt = "";
      run("正在新建文件夹…", () => post("folder", { name, folder: current().folder }),
        () => { showToast("已创建文件夹"); loadFiles(); });
    } else if (e.target.id === "q-preview") {
      q.link = get("#q-link")?.value.trim() || "";
      q.passcode = get("#q-code").value.trim();
      previewShare();
    }
  });

  root.addEventListener("click", e => {
    const item = e.target.closest("[data-q]");
    if (!item || !q || !active()) return;
    if (item.dataset.q === "return-series") { returnToEpisodes(); return; }
    if (q.busy) return;
    const index = Number(item.dataset.index);
    q.error = "";
    if (item.dataset.q === "channel" || item.dataset.q === "tg-return") {
      feed(item.dataset.q === "tg-return"); return;
    }
    if (item.dataset.q.startsWith("tg-")) return q.feed.handle(item.dataset.q,index,Number(item.dataset.share));
    q.feed.stop();
    switch (item.dataset.q) {
      case "search-channel": searchChannels(""); return;
      case "use-target": useTarget(index); break;
      case "compare": compare(); return;
      case "close-plan": q.plan=null; break;
      case "save-batch": saveBatch(); return;
      case "last-batch": lastBatch(); return;
      case "close-batch": q.fill=null; q.progress=""; break;
      case "batch-series": if (q.fill?.gap) showSeries(q.fill.gap.uid); return;
      case "gap-link":
        q.view = "share"; q.plan = q.source = q.share = null; q.link = q.passcode = "";
        if (q.progress==="pending") check(5);
        else q.progress="";
        break;
      case "include": includeFolder({...current()}); return;
      case "library": void showLibrary(false); return;
      case "update-library": void showLibrary(true); return;
      case "qr": qr(); return;
      case "status": loadAccount(); return;
      case "files": q.picking = null; q.filter = "all"; loadFiles(); return;
      case "share":
        if (q.picking) cancelPick();
        q.view = "share"; q.preview = null; q.prompt = "";
        if (q.progress === "pending") check(5);
        break;
      case "cancel": case "back": back(); return;
      case "refresh": loadFiles(q.page, 0, false); return;
      case "filter": q.filter = item.dataset.filter; break;
      case "up": case "clear": returnTo(); return;
      case "root": q.parents = []; q.trail = [HOME]; q.query = ""; q.filter = "all"; loadFiles(); return;
      case "crumb": {
        const id = q.trail[index].folder;
        const prior = q.parents.findLastIndex(p => !p.query && p.trail.at(-1).folder === id);
        if (prior >= 0 && id !== current().folder) { returnTo(prior); return; }
        if (id !== current().folder) q.parents = [];
        q.trail = q.trail.slice(0, index + 1);
        q.filter = "all";
        loadFiles();
        return;
      }
      case "pin": run("正在设置默认目录…", () => post("home", current()),
        data => { q.auth.home = data; showToast("下次打开将进入这个目录"); draw(); }); return;
      case "new": q.prompt = "folder"; break;
      case "item": {
        const file = q.listing.items[index];
        if (file.kind !== "folder") { inspect(file); return; }
        q.parents.push(position());
        q.trail = [...(q.query ? [HOME] : q.trail), { name: file.name, folder: file.fid }];
        q.query = ""; q.filter = "all"; loadFiles(); return;
      }
      case "prev": loadFiles(q.page - 1); return;
      case "next": loadFiles(q.page + 1); return;
      case "unlink": q.prompt = "disconnect"; break;
      case "disconnect":
        run("正在清除本机登录信息…", () => api("/api/quark", { method: "DELETE" }),
          () => { authChanged(false); showToast("已断开夸克网盘"); open(); }); return;
      case "pick":
        q.picking = { trail: q.trail, parents: q.parents, query: q.query, filter: q.filter };
        q.parents = []; q.query = ""; q.filter = "all"; loadFiles(); return;
      case "picked":
        if (q.gap) {
          if (current().folder==="0") return;
          q.manual=true;
          q.seasonTicket="";
        }
        q.picking = null; q.view = "share"; break;
      case "share-open": previewShare(q.share.items[index].fid); return;
      case "share-up": previewShare(q.share.trail.at(-2)?.folder || "0",1,false); return;
      case "share-next": case "share-prev":
        previewShare(q.share.trail.at(-1)?.folder || "0",q.share.page+(item.dataset.q==="share-next"?1:-1),false);
        return;
      case "all":
        if (q.chosen.size === q.share.items.length) q.chosen.clear();
        else q.chosen = new Set(q.share.items.map(f => f.fid));
        break;
      case "edit": q.share = null; q.chosen.clear(); break;
      case "confirm": if (readyToSave()) q.prompt = "save"; break;
      case "save": save(); return;
      case "another": q.plan = q.source = q.fill = q.share = null; q.chosen.clear(); q.progress = q.link = q.passcode = ""; break;
      case "check": check(5); return;
      default: return;
    }
    draw();
  });

  return { open, stop, back };
};
