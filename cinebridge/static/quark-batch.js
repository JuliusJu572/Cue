"use strict";

// A plan contains display fields plus opaque, server-issued keys. It never
// carries a Quark transfer token, a destination id or a user-supplied write path.
globalThis.cueBatch = (() => {
  const code = row => "S"+String(row.season).padStart(2,"0")+"E"+String(row.episode).padStart(2,"0");
  const checked = flag => flag ? "checked" : "";
  const clean = s => (s||"").normalize("NFKC").toLowerCase().replace(/[^\p{Letter}\p{Number}]/gu,"");
  function context(item,season=0) {
    const gaps = Object.entries(item.gaps || {}).filter(([sn])=>!season || Number(sn)===season);
    const names = gaps.flatMap(([sn,list])=>list.map(n=>code({season:sn,episode:n})));
    if (!names.length) return null;
    const scope = season ? `第 ${season} 季` : "全剧";
    return {repair:true,spec:{uid:item.id,season},title:item.title,original:item.original||"",
      code:`${scope} · 缺 ${names.length} 集`,holes:names};
  }
  function picker(q,esc,button) {
    if (!q.shows?.length || q.gap || q.repair) return "";
    const hint = [q.source?.title,...q.share.trail.map(d=>d.name),...q.share.items.slice(0,12).map(d=>d.name)]
      .map(clean).join("|");
    const fits = q.shows.filter(i=>[i.title,i.localTitle,i.original,...(i.aliases||[])].some(t=>
      clean(t).length>=2 && hint.includes(clean(t))));
    const uid = fits.length===1 && fits[0].id;
    return `<div class="q-batch-pick"><select id="q-repair-show" class="select" aria-label="选择需要补集的剧集">
      <option value="">选择缺集的剧集</option>${q.shows.map(i=>`<option value="${esc(i.id)}" ${i.id===uid?"selected":""}>
        ${esc(i.title)}${i.year?` (${i.year})`:""} · 缺 ${i.missing} 集</option>`).join("")}</select>
      ${button("compare","只补缺集","secondary btn-sm")}</div>`;
  }
  function prepare(plan) {
    let left = 50;
    return {...plan,entries:plan.entries.map(row=>{
      const option = row.options[0];
      const selected = Boolean(option && !option.review && left>0);
      if (selected) left--;
      return {...row,option:0,selected,subtitles:false};
    })};
  }
  function picks(plan) {
    return plan.entries.filter(row=>row.selected && row.options[row.option]).map(row=>{
      const f = row.options[row.option];
      return {key:f.key,reviewed:Boolean(f.review),subtitles:row.subtitles && Boolean(f.subtitles.length)};
    });
  }
  function adjust(plan,idx,field,value) {
    const row = plan.entries[idx];
    if (!row?.options.length) return;
    if (field==="version") {
      if (!row.options[value]) return;
      row.option = Number(value);
      if (row.options[row.option].review) row.selected=false;
      row.subtitles=false;
    } else if (field==="selected") row.selected=Boolean(value);
    else if (field==="subtitles") row.subtitles=Boolean(value);
  }

  function preview(q,esc,formatBytes,button) {
    const plan = q.plan;
    const available = plan.entries.filter(r=>r.options.length);
    const count = picks(plan).length;
    const groups = new Map();
    for (const [idx,row] of plan.entries.entries()) {
      if (!groups.has(row.season)) groups.set(row.season,[]);
      groups.get(row.season).push([idx,row]);
    }
    const versionLabel = (f,i) => [`版本 ${i+1}`,f.quality,formatBytes(f.size),f.name].filter(Boolean).join(" · ");
    function option([idx,row]) {
      const id=code(row), f=row.options[row.option];
      if (!f) return `<li class="q-batch-miss"><b class="num">${id}</b> ${esc(row.reason)}</li>`;
      const change = (field) => `data-pick="${field}" data-index="${idx}"`;
      const size = [f.quality,formatBytes(f.size)].filter(Boolean).join(" · ");
      return `<li class="q-batch-option">
        <label class="q-line"><input type="checkbox" ${change("selected")} ${checked(row.selected)}
          aria-label="${f.review?"核对剧名和季号并选择":"选择"} ${id}"><strong class="num">${id}</strong>
          ${f.review?'<span class="q-batch-review">请核对剧名与季号后勾选</span>':""}
          <span class="drawer-sub num">${esc(size)}</span></label>
        <div class="q-batch-file">
          ${row.options.length>1 ? `<select class="select" aria-label="选择 ${id} 版本" ${change("version")}>
            ${row.options.map((v,i)=>`<option value="${i}" ${i===row.option?"selected":""}>${esc(versionLabel(v,i))}</option>`).join("")}</select>` : ""}
          <span dir="auto">${esc(f.name)}</span>
          ${f.source ? `<span class="drawer-sub" dir="auto">来源 · ${esc(f.source)}</span>` : ""}
          ${f.subtitles.length ? `<label class="q-line"><input type="checkbox" aria-label="带上 ${id} 字幕"
            ${change("subtitles")} ${checked(row.subtitles)} ${row.selected?"":"disabled"}>同时转存 ${f.subtitles.length} 份同名字幕</label>
            ${row.subtitles && row.selected ? `<span class="drawer-sub">${f.subtitles.map(esc).join("、")}</span>` : ""}` : ""}
        </div></li>`;
    }
    const sections = [...groups].map(([sn,list])=>{
      const dest=list.find(([,r])=>r.path)?.[1].path;
      return `<section class="q-batch-group"><h4>第 ${sn} 季</h4>
        ${dest?`<p class="help">保存到 <b dir="auto">${esc(dest)}</b></p>`:""}
        <ul>${list.map(option).join("")}</ul></section>`;
    }).join("");
    return `<div class="q-batch">
      <div class="q-batch-top"><h3>只补缺集 · ${esc(plan.title)}</h3>
        <p class="help num">全剧已收 ${plan.existing} 集 · ${plan.season?"本季":"全剧"}缺 ${plan.entries.length} 集 · 本次可选 ${available.length} 集</p></div>
      ${plan.limited?'<p class="help q-batch-review">分享较大，未读完所有子目录。这里只列出已核对的文件。</p>':""}
      ${!available.length?'<p class="help">没有可直接补齐的独立视频。可以换一条分享，或返回选集逐集核对。</p>':""}
      ${sections}
      <div class="q-batch-bottom">
        <p class="help">${count>50?"一次最多确认 50 集，请减少选择。":"只保存勾选的文件。已有集会跳过，成功后自动更新片库。"}</p>
        <div class="btn-row">
          ${q.repair ? button(q.source?"tg-return":"gap-link",q.source?"换一条分享":"更换链接") : button("close-plan","返回分享")}
          ${available.length ? button("save-batch",`确认转存 ${count} 集`,"primary btn-sm",count>0&&count<=50?"":"disabled"):""}
        </div>
      </div></div>`;
  }
  function progress(q,esc,button) {
    const batch=q.fill.batch, results=batch.results;
    const status={completed:"已入库",skipped:"已跳过，请核对目录",unverified:"入库待核对",failed:"转存失败",
      uncertain:"请核对网盘",expired:"确认已过期",stopped:"未提交"};
    const n=results.filter(r=>r.state==="completed").length;
    const running=q.progress==="pending";
    const title=running?"正在补集":q.progress==="completed"?"影视库已更新":n?"部分已入库":"补集未完成";
    const showHere=(q.repair || q.gap)?.spec?.uid===q.fill.gap.uid;
    const paths=[...new Set(results.filter(r=>r.state==="completed" && r.path).map(r=>r.path))];
    const help=running?"可关闭此页，Cue 会在后台继续。":q.progress==="uncertain"?
      "转存结果不明确，已停止提交。请先检查网盘，避免重复转存。":"已跳过的集数可在刷新片库后重新核对。";
    return `<div class="q-batch" role="status"><div class="q-batch-top"><h3>${title}</h3>
      <p class="help">${esc(batch.title)} · 已入库 ${n} / ${batch.total} 集${running?" · 正在处理 "+code(q.fill.gap):""}</p>
      <progress aria-label="已处理集数" value="${results.length}" max="${batch.total}"></progress></div>
      ${paths.map(path=>`<p class="help" dir="auto">已保存到 ${esc(path)}</p>`).join("")}
      <ul>${results.map(r=>`<li class="q-line"><b>${code(r.gap)}</b>${status[r.state]||"待核对"}</li>`).join("")}</ul>
      ${n===batch.total?"":`<p class="help">${help}</p>`}
      <div class="btn-row">${running?button("check","刷新进度"):""}
        ${!running && !q.repair && !q.gap ? button(q.source?"tg-return":"close-batch",q.source?"返回频道":"返回分享") : ""}
        ${showHere?button("return-series","回到剧集","primary btn-sm"):button("batch-series","查看剧集","primary btn-sm")}</div></div>`;
  }
  return {context,picker,prepare,picks,adjust,preview,progress};
})();
