"use strict";

// Library navigation is separate from the public discovery deck. Routes contain
// opaque local IDs only. Search words and filter choices stay in this tab.
window.createCueShelves = function ({
  stage, visible, data, empty, esc, api, poster, makeFallbackPoster, scale, play, open,
  findChannel, findGap, findRepair, episodeId, orderedEpisodes, episodeText, seasonText, clock, tags,
}) {
  const labels = {movie:"电影",series:"剧集",documentary:"纪录片",creator:"UP 主"};
  const rows = () => data()?.items || [];
  const shelf = item => item.shelf || (item.section === "animation" ? item.kind : item.section || item.kind);
  const dots = a => a.filter(Boolean).join(" · ");
  const href = path => "#library"+(path ? "/" + path : "");
  const route = () => location.hash.startsWith("#library/") ? location.hash.slice(9) : "";
  const use = () => visible() && /^(?:series|documentary)\/[a-z0-9-]+(?:\/s\d+)?$/i.test(route());
  const find = id => rows().find(item => item.id === id);
  const chevron = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m7 4 6 6-6 6"/></svg>';
  const icon = path => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${path}"/></svg>`;
  const icons = {
    channel:icon("M3 5h18v12H11l-5 4v-4H3zM7 9h10M7 13h6"),
    play:icon("M7 4v16l13-8z"),
  };
  const button = (action, text, value="", cls="text-link") =>
    `<button type="button" class="${cls}" data-lib="${action}" data-key="${esc(value)}">${text}</button>`;
  const img = (item,priority=false) => `<img alt="" data-lib-img="${esc(item.id)}" src="${esc(poster(item))}"
    decoding="async" ${priority ? "" : 'loading="lazy"'}>`;
  const positions = new Map();
  let path = null, selected = null, controller = null, activeId = "", error = false;
  function dispose(reset = false) {
    controller?.abort();
    controller = selected = null;
    activeId = "";
    if (reset) { positions.clear(); path = null; }
  }
  function parentBar(key,item=null,season=null) {
    const showSeasons = item && season!==null;
    const target = showSeasons ? key+"/"+item.id : key;
    const back = showSeasons ? "返回选季" : "返回"+labels[key];
    const note = showSeasons ? dots([item.title,seasonText(season)]) : "";
    return `<nav class="lib-parent" aria-label="影视库目录">
      <a class="lib-back" href="${esc(href(target))}">${icon("M19 12H5m6-6-6 6 6 6")}${back}</a>
      ${note ? `<span class="lib-where">${esc(note)}</span><a class="lib-up" href="${esc(href(key))}">${labels[key]}</a>` : ""}
    </nav>`;
  }
  function header(title,key) {
    return parentBar(key)+`<header class="lib-header"><h1 tabindex="-1">${esc(title)}</h1></header>`;
  }
  const channel = (term="") => button("channel",icons.channel+"频道找片",term,"ghost btn-sm");
  const repair = (item,n=0) => {
    const count=cueSeasons.missing(item,n);
    return count ? button("repair",`${n?"补本季":"补缺集"} · ${count} 集`,String(n),"secondary btn-sm lib-repair") : "";
  };
  function numbers(item, seas) {
    const episodes = orderedEpisodes(item).filter(f=>f.season===seas);
    const byId = new Map();
    for (const f of item.files) {
      if (f.season !== seas) continue;
      const key = episodeId(f);
      byId.set(key, (byId.get(key)||0)+1);
    }
    const missing = item.gaps?.[seas] || [];
    const ordered = cueDiscovery.episodeList(episodes,missing);
    return {episodes,byId,ordered,missing};
  }
  function episodeCard(f, count, season) {
    if (f.missing) return `<button type="button" class="lib-episode lib-gap" data-lib="gap" data-season="${season}"
      data-key="${f.episode}" aria-label="第 ${f.episode} 集，去 Telegram 补集">
      <strong>第 ${f.episode} 集</strong><small>${icon("M21 21l-5-5M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0")}频道补集</small></button>`;
    const title = episodeText(f);
    const p = f.progress;
    const progress = p?.done ? 100 : p?.duration ? Math.min(100,Math.round(p.at/p.duration*100)) : 0;
    const note = p?.done ? "已看完" : p?.at ? "看至 "+clock(p.at) : f.duration ? Math.floor(f.duration/60)+" 分钟" : f.quality;
    return button("episode",`<strong>${esc(title)}</strong>
      <small>${esc(dots([note,count>1 && count+" 个版本"]))}</small>
      ${progress ? `<i style="width:${progress}%"></i>` : ""}`,f.fid,"lib-episode");
  }
  function credits(item) {
    const retry = cueSeasons.incomplete(item) ? item.seasonsBusy ?
      '<span class="season-empty" role="status">正在匹配分季资料…</span>' :
      button("refresh-seasons","重试缺失的分季资料") : "";
    return `<div class="season-sources">${cueSeasons.source(item)}${retry}
      <span class="season-empty" role="status" data-season-note></span></div>`;
  }
  function seriesPage(item, mode) {
    const key = shelf(item);
    const episodes = orderedEpisodes(item);
    const seasons = [...new Set(episodes.map(e=>e.season))].sort((a,b)=>(a||999)-(b||999));
    const base = key+"/"+item.id;
    const chosen = /^s\d+$/.test(mode || "") ? Number(mode.slice(1)) : -1;
    const pick = seasons.includes(chosen) ? chosen : seasons.length===1 ? seasons[0] : -1;
    const localEpisodes = pick<0 ? episodes : episodes.filter(f=>f.season===pick);
    const last = localEpisodes.filter(f=>f.progress).sort((a,b)=>b.progress.updated-a.progress.updated)[0];
    const next = last?.progress.done ? localEpisodes[localEpisodes.indexOf(last)+1] || last : last || localEpisodes[0];
    const synopsis = item.extra?.overview || "";
    const resume = next && button("episode",icons.play+esc(dots([
      next.progress?.at ? "继续播放" : last && last!==next ? "播放下一集" : "播放",
      seasonText(next.season),episodeText(next)])),next.fid,"primary btn-sm");
    const info = item.seasonInfo?.[pick];
    const cover = info?.landscape && seasons.length===1 && item.art ? item.art : info?.art;
    const seasonItem = cover ? {...item,art:cover} : item;
    const fullRating = cueSeasons.rating(item);
    const localRating = pick>0 ? cueSeasons.rating(item,pick) : "";
    const intro = parentBar(key,item,pick>=0 && seasons.length>1 ? pick : null)+`<section class="lib-intro">
      <span class="lib-portrait">${img(seasonItem,true)}</span><div>
      <h1 tabindex="-1">${esc(item.title)}</h1>
      <div class="lib-sub num season-summary"><span>${esc(dots([item.year,scale(item)]))}</span>${fullRating}${localRating}</div>
      <p class="lib-sub">${esc(dots([...(item.genres||[]),...(item.languages||[])]))}</p>
      ${synopsis ? `<details><summary>剧情简介</summary><p>${esc(synopsis)}</p></details>` : ""}
      <div class="lib-actions">${resume || ""}${button("tag","编辑标签",item.id)}
        ${item.online ? button("correct",item.matched?"重新匹配":"匹配资料",item.id) : ""}</div></div>
    </section>`;
    if (pick<0) {
      const tiles = seasons.map(n=>cueSeasons.card(item,n,episodes,esc,poster,{href:href(base+"/s"+n)})).join("");
      return intro + `<div class="lib-line"><h2>选择季 <small>${cueSeasons.legend(item)}</small></h2>
        <div class="lib-actions">${repair(item)}${channel(item.title)}</div></div>
        <div class="season-grid" role="group" aria-label="选择季">${tiles}</div>${credits(item)}`;
    }
    const {episodes:local,byId,ordered,missing} = numbers(item,pick);
    const dropdown = seasons.length>1 ? `<label class="lib-select">
      <select data-lib-filter="season" aria-label="选择季">${seasons.map(n=>
        `<option value="${n}"${n===pick?" selected":""}>${seasonText(n)}</option>`).join("")}</select>${chevron}</label>` : "";
    return intro + `<div class="lib-line"><h2>${seasonText(pick)} <small>${local.length} 集</small></h2>
      <div class="lib-actions">${dropdown}${pick>0?repair(item,pick):""}${channel(item.title+" "+seasonText(pick))}</div></div>
      ${missing.length ? `<p class="lib-sub">网盘未找到第 ${missing.slice(0,10).join("、")} 集${missing.length>10?"等":""}的独立文件。点虚线卡片去频道查找。</p>` : ""}
      <div class="lib-episodes" role="group" aria-label="${seasonText(pick)}选集">
        ${ordered.map(f=>episodeCard(f,byId.get(episodeId(f)),pick)).join("")}
      </div>${credits(item)}`;
  }

  function fetchSeries(item) {
    dispose();
    activeId = item.id;
    error = false;
    const request = controller = new AbortController();
    api("/api/quark/library/item/"+item.id,{signal:request.signal}).then(detail=>{
      if (controller !== request || !use()) return;
      selected = detail;
      render();
      const update = () => {
        if (controller===request && use() && selected===detail) render();
      };
      void cueSeasons.refresh(detail,api,request.signal,update);
      if (detail.online && detail.matched && !Object.keys(detail.extra || {}).length) {
        void api("/api/quark/library/item/"+detail.id+"/info",
          {method:"POST",body:{},signal:request.signal}).then(extra=>{
            if (controller!==request) return;
            detail.extra = extra;
            detail.rating = extra.rating || detail.rating;
            update();
          }).catch(()=>{});
      }
    }).catch(err=>{
      if (request.signal.aborted || !use()) return;
      error = true;
      render();
    });
  }
  function render() {
    if (!use()) return;
    const before = stage.querySelector(".lib-scroll");
    if (before && path!==null) positions.set(path,before.scrollTop);
    const focused = before?.contains(document.activeElement) ? document.activeElement : null;
    const expanded = before?.querySelector("details[open]");
    const prev = path;
    path = route();
    const [key,mode,part] = path.split("/");
    const item = mode && find(mode);
    const show = item && item.kind==="series" && shelf(item)===key && key!=="creator";
    if (!show && activeId) dispose();
    let html;
    if (!rows().length) html = parentBar(key)+empty();
    else if (show) {
      if (item.id !== activeId) fetchSeries(item);
      html = selected ? seriesPage(selected,part) : header(item.title,key)+
        (error ? button("retry","读取失败，重新加载",item.id,"ghost btn-sm") : '<div class="q-busy" role="status"><span></span>正在整理分集…</div>');
    } else html = header("这部作品已更新",key);
    stage.innerHTML = `<div class="lib-scroll"><div class="lib-main">${html}</div></div>`;
    const scroller = stage.querySelector(".lib-scroll");
    if (prev!==path) scroller.querySelector("h1")?.focus({preventScroll:true});
    else {
      if (expanded && scroller.querySelector("details")) scroller.querySelector("details").open = true;
      if (focused) {
        const target = [...scroller.querySelectorAll("a,button,select,summary")].find(el=>
          el.tagName===focused.tagName && (el.href ? el.href===focused.href :
          el.dataset.lib===focused.dataset.lib && el.dataset.key===focused.dataset.key));
        target?.focus({preventScroll:true});
      }
    }
    scroller.scrollTop = positions.get(path) || 0;
  }
  function repaint() {
    if (!use()) return;
    if (selected) {
      const info = find(selected.id);
      if (info && (info.versions!==selected.versions || info.episodes!==selected.episodes ||
                   info.updated!==selected.updated)) {
        fetchSeries(info);
        return;
      }
      if (info) Object.assign(selected,info);
    }
    render();
  }
  cueSeasons.listen(stage);
  stage.addEventListener("error",e=>{
    const item = find(e.target.dataset?.libImg);
    if (!item) return;
    delete e.target.dataset.libImg;
    e.target.src = makeFallbackPoster(item.title,item.year);
  },true);
  stage.addEventListener("change",e=>{
    const field = e.target.dataset.libFilter;
    if (!use() || !field) return;
    if (field==="season") {
      location.hash = href(path.split("/").slice(0,2).join("/")+"/s"+e.target.value);
      return;
    }
  });
  stage.addEventListener("click",e=>{
    const control = e.target.closest("[data-lib]");
    if (!use() || !control) return;
    const {lib:action,key} = control.dataset;
    switch (action) {
      case "channel": findChannel(key); break;
      case "refresh-seasons": {
        if (!selected || !controller) break;
        control.disabled=true;
        control.textContent="正在重新匹配…";
        const request=controller;
        void cueSeasons.refresh(selected,api,request.signal,message=>{
          if (!use() || request!==controller) return;
          render();
          const note=stage.querySelector("[data-season-note]");
          if (note) note.textContent=message || (selected.seasonsBusy ? "" : "已核对分季资料");
        },true);
        break;
      }
      case "repair": if (selected) findRepair(selected, Number(key)); break;
      case "gap": if (selected) findGap(selected,Number(control.dataset.season),Number(key)); break;
      case "correct": void open(key,null,true); break;
      case "tag": tags(selected); break;
      case "episode": play(selected,selected.files.find(f=>f.fid===key),null); break;
      case "retry": activeId=""; render(); break;
    }
  });
  return {use,render,repaint,dispose};
};
