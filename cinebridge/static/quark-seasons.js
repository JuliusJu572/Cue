"use strict";

// The full library and the compact search drawer share one set of season cards.
globalThis.cueSeasons = (() => {
  const data = (item,n) => item.seasonInfo?.[n] || {};
  const label = n => n ? `第 ${n} 季` : "特别篇";
  const mark = n => n ? String(n).padStart(2,"0") : "SP";
  const number = value => /^(?:[0-9](?:\.[0-9])?|10(?:\.0)?)$/.test(value || "") && Number(value)>0 ? value : "";
  const audience = row => !row.rating && /^\/tv\/[a-z0-9_]{1,80}\/s\d{2}$/.test(row.rt || "") &&
    /^(?:[0-4](?:\.\d{1,2})?|5(?:\.0{1,2})?)$/.test(row.rtRating || "") && Number(row.rtRating)>0 ?
    row.rtRating+"/5" : "";
  const legend = item => {
    const results = Object.values(item.seasonInfo || {});
    const rt = results.some(audience);
    const db = results.some(row=>number(row.rating));
    return rt && db ? "豆瓣 10 分制 · RT 5 分制" : rt ? "RT 观众评分 · 5 分制" : db ? "豆瓣季评分" : "";
  };
  const missing = (item,n=0) => n ? item.gaps?.[n]?.length || 0 :
    Object.values(item.gaps || {}).reduce((a,v)=>a+v.length,0);
  const anchor = (url,body,title) => `<a class="season-link" target="_blank" rel="noreferrer noopener"
    href="${url}" aria-label="${title}">${body}</a>`;
  function rating(item,n=-1) {
    const series = n===-1;
    const entry = series ? item : data(item,n);
    const rt = !series && audience(entry);
    const primary = series && number(item.extra?.rating);
    const maze = series && !primary && item.ratingSource==="TVmaze";
    const value = primary || rt || number(entry.rating);
    const sid = series ? item.subject : entry.douban;
    const imdb = series && /^tt\d{7,10}$/.test(sid || "");
    // A manually selected Douban season is not a whole-series rating.
    if (series && !imdb || !series && !n) return "";
    const type = series ? "全剧" : "本季";
    if (maze && (!Number.isSafeInteger(item.tvmaze) || item.tvmaze<=0)) return "";
    const source = maze ? "TVmaze" : imdb ? "IMDb" : rt ? "RT 观众" : "豆瓣";
    if (!value) return entry.art || series ? `<span class="season-empty">${type}暂无评分</span>` : "";
    const text = `<span>${type} · ${source}</span> <b>★ ${value}</b>`;
    const url = maze ? `https://www.tvmaze.com/shows/${item.tvmaze}` :
      rt ? "https://www.rottentomatoes.com"+entry.rt : imdb ? `https://www.imdb.com/title/${sid}/` :
      /^\d{1,16}$/.test(sid || "") ? `https://movie.douban.com/subject/${sid}/` : "";
    return url ? anchor(url,text,`${type}评分 ${source} ${value}，查看来源`) : text;
  }
  function source(item) {
    const fromDouban=Object.values(item.seasonInfo || {}).some(i=>i.doubanArt);
    if (!Number.isSafeInteger(item.tvmaze) || item.tvmaze<=0)
      return fromDouban ? '<div class="season-credit">分季海报来自豆瓣</div>' : "";
    return `<div class="season-credit">海报与播出资料来自 ${anchor("https://www.tvmaze.com/shows/"+item.tvmaze,
      "TVmaze ↗","TVmaze 剧集资料")} · ${anchor("https://creativecommons.org/licenses/by-sa/4.0/",
      "CC BY-SA","CC BY-SA 许可协议")}${fromDouban?" · 部分海报来自豆瓣":""}</div>`;
  }
  function card(item,n,episodes,esc,poster,{href,selected=false}={}) {
    const info = data(item,n);
    const group = episodes.filter(f=>f.season===n);
    const seen = group.filter(f=>f.progress?.done).length;
    const gaps = n ? missing(item,n) : 0;
    const rt = audience(info);
    const value = rt || number(info.rating);
    const credit = rt ? "烂番茄本季观众评分" : "豆瓣本季评分";
    const tag = href ? "a" : "button";
    const attr = href ? `href="${esc(href)}"` :
      `type="button" data-wall="season" data-value="${n}" aria-pressed="${selected}"`;
    const year = Number.isInteger(info.year) ? info.year+" · " : "";
    const count = `${group.length} 集`;
    const subtitle = seen ? `已看 ${seen} / ${count}` : gaps ? "已收 "+count : count;
    const score = value ? `<b class="season-value${rt?" rt-value":""}" title="${credit} ${value}">${rt?"RT":"★"} ${value}</b>` :
      n ? `<span class="season-empty">${item.seasonsBusy ? "匹配中" : "暂无评分"}</span>` : "";
    const name = [label(n),year+subtitle,gaps && `缺 ${gaps} 集`,value && `${credit} ${value}`].filter(Boolean).join("，");
    const image = info.art ? poster({...item,art:info.art}) : "";
    return `<${tag} ${attr} class="season-card" aria-label="${esc(name)}">
      <span class="season-poster${info.landscape ? " still" : ""}" data-hue="${n%5}">
        <span aria-hidden="true" class="season-type">${mark(n)}</span>
        ${image ? `<img src="${esc(image)}" alt="" decoding="async" loading="lazy" data-season-art>` : ""}
        ${info.landscape ? `<span class="season-index" aria-hidden="true">S${mark(n)}</span>` : ""}
        ${gaps ? `<span class="season-missing">缺 ${gaps} 集</span>` : ""}
        ${seen ? `<i class="season-progress" style="width:${Math.round(100*seen/group.length)}%"></i>` : ""}
      </span>
      <span class="season-caption"><strong>${label(n)}</strong>${score}</span>
      <span class="season-meta num">${year}${subtitle}</span>
    </${tag}>`;
  }

  function listen(root) {
    root.addEventListener("error",e=>{
      if (e.target.hasAttribute?.("data-season-art")) e.target.remove();
    },true);
  }

  const incomplete = item => item.online && /^tt\d+$/.test(item.subject || "") &&
    (!number(item.rating || item.extra?.rating) || item.files.some(f=>f.season>0 &&
      (!data(item,f.season).art || data(item,f.season).landscape && data(item,f.season).douban ||
        !number(data(item,f.season).rating) && !audience(data(item,f.season)))));
  async function refresh(item,api,signal,paint,retry=false) {
    if (!item.online || !retry && !item.seasonsDue && !item.seasonsBusy) return;
    const url = "/api/quark/library/item/"+item.id+"/seasons";
    const next = async count=>{
      if (signal.aborted || count>=90) return;
      try {
        const reply = await api(url,{method:"POST",body:retry && !count?{retry:true}:{},signal});
        if (signal.aborted || item.id!==reply.id || item.subject!==reply.subject) return;
        const changed = JSON.stringify(item.seasonInfo)!==JSON.stringify(reply.seasonInfo) ||
          item.rating!==reply.rating || item.ratingSource!==reply.ratingSource ||
          item.seasonsBusy !== reply.seasonsBusy || JSON.stringify(item.gaps)!==JSON.stringify(reply.gaps);
        Object.assign(item,reply);
        item.missing = missing(item);
        if (changed || retry) paint();
        if (reply.seasonsBusy || reply.seasonsDue) setTimeout(()=>void next(count+1),count<5?1050:2300);
      } catch (err) {
        if (!signal.aborted && retry) paint(err.isHttpError ? err.message : "暂时无法获取分季资料");
      }
    };
    await next(0);
  }
  return {card,source,rating,legend,missing,refresh,listen,incomplete};
})();
