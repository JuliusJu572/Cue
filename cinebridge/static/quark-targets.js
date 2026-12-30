"use strict";

// An explicit, per-result destination. No changes to the default 115 queue.
window.createCueTargets = function ({root, api, esc, open, close, data, reload, showToast,
  resolveMagnet, extractMagnetHash, copy, library, quark, backToSettings}) {
  const path = "/api/quark/targets";
  const macClient = window.webkit?.messageHandlers?.cueQuark;
  const error = err => err.isHttpError && err.status !== 422 ? err.message : "请求未完成，请检查连接";
  const find = selector => root.querySelector(selector);
  const heading = title => `<div class="dialog-head">
    <h2 class="dialog-title" id="dialog-title">${title}</h2>
    <button type="button" class="icon-close" data-action="close-dialog" aria-label="关闭">×</button></div>`;
  const action = (id, label, cls = "secondary btn-sm") =>
    `<button type="button" data-target-action="${id}" class="${cls}">${label}</button>`;
  const row = (title, help, button) => `<section class="setting-group q-destination">
    <div class="row-main"><h3 class="setting-title">${title}</h3>
    <p class="help">${esc(help)}</p></div>${button}</section>`;
  const alert = '<p class="help error" id="destination-error" role="alert"></p>';
  let selected = null;

  function settings(d) {
    if (!d.quark_available) return "";
    return `<div class="q-setting">
      <div class="row-main"><h4 class="setting-title">夸克网盘</h4>
        <p class="help">${d.quark_connected ? "云端影视库已连接，可转存分享或将片源交给夸克下载。" :
          "连接后自动整理海报、选集和续播，保留当前影片去向。"}</p></div>
      <button type="button" class="secondary btn-sm" data-action="open-quark">${d.quark_connected ? "打开网盘" : "连接夸克"}</button>
    </div>
    <div class="q-setting">
      <div class="row-main"><h4 class="setting-title">NAS 下载器</h4>
        <p class="help">${d.nas_ready ? "已连接 qBittorrent，可从片源结果直接添加任务。" :
          "可选。将选中的磁力提交给家中运行的 qBittorrent。"}</p></div>
      ${action("configure", d.nas_ready ? "管理下载器" : "连接 NAS")}
    </div>`;
  }

  function configure(returnTo = null) {
    const connected = data().nas_ready;
    selected = returnTo;
    open(heading("NAS 下载器") + `<div class="dialog-body">
      <form id="q-nas" class="setting-group stack" autocomplete="off">
        <p class="help">填写家中 qBittorrent 的 Web UI 地址。保存前将验证连接。仅在可信网络中使用，优先选择 HTTPS。</p>
        <label class="field-label">Web UI 地址
          <input class="input" type="url" name="endpoint" placeholder="http://192.168.1.10:8080" required maxlength="240"></label>
        <div class="q-line">
          <label class="field-label">用户名<input class="input" name="username" required maxlength="128"></label>
          <label class="field-label">密码<input class="input" type="password" name="password" required maxlength="512" autocomplete="new-password"></label>
        </div>
        <label class="field-label">下载目录（可选）
          <input class="input" name="path" placeholder="留空使用下载器默认目录" maxlength="512"></label>
        <p class="help">使用下载器能访问的路径，例如 /downloads/Movies。配置加密保存在 Cue 所在设备。</p>
        <div class="btn-row"><button class="primary btn-sm" type="submit">验证并保存</button>
          ${action("return","返回","ghost btn-sm")}${connected ? action("forget","断开 NAS","text-link danger") : ""}</div>
        ${alert}
      </form></div>`);
  }

  function mismatch(item, queryYear) {
    const text = item.name || item.raw_title || item.title || "";
    const years = new Set([...text.matchAll(/(?:^|[^0-9])(19\d\d|20[0-3]\d)(?![0-9p])/gi)].map(m => +m[1]));
    if (+item.year) years.add(+item.year);
    if (queryYear && years.size && !years.has(+queryYear)) return "片源年份与海报不一致，请核对片名和文件内容。";
    if (years.size > 1 || /合集|collection/i.test(text)) return "此条目可能包含多部影片或不同年份，请核对内容再下载。";
    return "";
  }

  async function choose(item, year) {
    const owner = selected = {item, year};
    const title = item.name || item.raw_title || item.title;
    const warning = mismatch(item, year);
    open(heading("下载到") + `<div class="dialog-body">
      <section class="setting-group">
        <h3 class="row-title">${esc(title)}</h3>
        ${warning ? `<p class="help q-caution">${esc(warning)}</p>` : ""}
        <p class="help">仅处理有权使用的资源。一次选择只影响当前片源。</p>
      </section>
      <div id="q-destinations"><p class="help">正在读取下载选项…</p></div>${alert}</div>`);
    const slot = find("#q-destinations");
    try {
      const status = await api(path);
      if (!slot.isConnected || owner !== selected) return;
      const desktop = status.desktop || macClient;
      slot.innerHTML = row("夸克网盘",desktop
        ? "交给本机夸克。在客户端核对文件、选择网盘目录并确认下载。"
        : "复制链接后，打开夸克「传输 → BT/磁力链下载」，粘贴并确认保存位置。",
        desktop ? action("quark","用夸克下载","primary btn-sm") : action("copy","复制给夸克")) +
        row("NAS · qBittorrent",status.nas ? `保存到 ${status.path || "下载器的默认目录"}` : "先连接家中运行的 qBittorrent。",
          status.nas ? action("nas","提交到 NAS") : action("connect","连接 NAS")) +
        (data().has_115 ? row("115 网盘","使用现有 115 入库任务和保存目录。",action("115","存 115")) : "");
    } catch (err) {
      if (slot.isConnected) slot.textContent = error(err);
    }
  }

  async function goBack() {
    if (selected) await choose(selected.item,selected.year);
    else backToSettings();
  }
  root.addEventListener("submit", async event => {
    const form = event.target;
    if (form.id !== "q-nas") return;
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    if (button.disabled) return;
    button.disabled = true;
    const body = Object.fromEntries(new FormData(form));
    form.elements.password.value = "";
    try {
      await api(path + "/nas", {method:"POST",body});
      await reload();
      if (form.isConnected && root.closest("dialog")?.open) await goBack();
      showToast("已连接 NAS 下载器");
    } catch (err) {
      if (form.isConnected) form.querySelector("[role=alert]").textContent = error(err);
    } finally { button.disabled = false; }
  });

  root.addEventListener("click", async event => {
    const button = event.target.closest("[data-target-action]");
    if (!button || button.disabled) return;
    const key = button.dataset.targetAction;
    if (key === "configure") return configure();
    if (key === "return") return goBack();
    if (key === "connect") return configure(selected);
    if (key === "library") { close(); return library(); }
    if (key === "drive") { close(); return quark(); }
    const owner = selected;
    const slot = find("#q-destinations");
    const info = find("#destination-error");
    if (!info) return;
    info.textContent = "";
    const label = button.textContent;
    if (key === "forget") {
      button.textContent = "确认断开";
      button.dataset.targetAction = "remove";
      return;
    }
    if (key === "copy" && button.dataset.magnet) {
      copy(button.dataset.magnet, "已复制，请在夸克客户端中确认保存", button);
      return;
    }
    const buttons = root.querySelectorAll("[data-target-action]");
    for (const b of buttons) b.disabled = true;
    button.textContent = "处理中…";
    try {
      if (key === "remove") {
        await api(path+"/nas",{method:"DELETE"});
        await reload();
        if (button.isConnected) await goBack();
        showToast("已断开 NAS，已有任务不受影响");
        return;
      }
      if (!owner || !slot) return;
      const resource_id = owner.item.id;
      if (key === "copy") {
        const magnet = await resolveMagnet(resource_id);
        if (button.isConnected) {
          button.dataset.magnet = magnet;
          button.textContent = label;
          copy(magnet,"已复制，请在夸克客户端中确认保存",button);
        }
        return;
      }
      if (key === "115") {
        await api("/api/tasks",{method:"POST",body:{resource_id}});
        await reload();
        if (slot.isConnected) slot.innerHTML = row("已提交到 115","打开列表与任务查看进度。","");
        return;
      }
      let result;
      if (key === "quark" && macClient) {
        // The guest cannot open macOS apps. Only hand off a canonical v1 ID
        // after the user's click, never a path, tracker URL or command.
        if (!event.isTrusted) return;
        const hash = extractMagnetHash(await resolveMagnet(resource_id));
        if (!slot.isConnected || owner !== selected) return;
        if (!/^[a-f0-9]{40}$/.test(hash)) {
          info.textContent = "片源缺少有效磁力，请换一个版本。";
          return;
        }
        try { result = await macClient.postMessage(hash); }
        catch {
          info.textContent = "无法打开夸克，请复制磁力到夸克客户端。";
          return;
        }
      } else {
        result = await api(path+"/send",{method:"POST",body:{target:key,resource_id,confirm:true}});
      }
      if (!slot.isConnected || owner !== selected) return;
      if (key === "quark") {
        const title = result.status === "recent" ? "刚刚已交给夸克" : "已交给夸克客户端";
        slot.innerHTML = row(title, "请在夸克确认保存位置并查看进度。下载完成后，可在这里更新影视库。",
          data().quark_connected ? action("library","更新影视库") : action("drive","连接夸克"));
      } else {
        const names = {added:"NAS 已收到任务",exists:"NAS 已有相同任务",recent:"刚刚已提交过此任务",pending:"等待下载器确认"};
        slot.innerHTML = row(names[result.status] || "请核对任务","请在 qBittorrent 中查看下载进度。","");
      }
    } catch (err) {
      if (info.isConnected) info.textContent = error(err);
    } finally {
      for (const b of buttons) b.disabled = false;
      if (button.textContent === "处理中…") button.textContent = label;
    }
  });
  return {settings, choose};
};
