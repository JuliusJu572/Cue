"use strict";

// No private links, directory identifiers or search strings in the browser's URL.
globalThis.cueDiscovery = (() => {
  const channelName = /^[A-Za-z][A-Za-z0-9_]{3,31}$/;
  function telegram(value) {
    const text = value.trim();
    if (text.startsWith("@") && channelName.test(text.slice(1))) return {address:text, source:text.slice(1)};
    if (!/^(?:(?:https?:)?\/\/)?(?:www\.)?(?:t\.me|telegram\.me)(?:[/?#]|$)/i.test(text)) return null;
    const invalid = {invalid:true};
    try {
      const url = new URL(text.replace(/^(?:(?:https?:)?\/\/)?(?:www\.)?(?:t\.me|telegram\.me)/i,"https://t.me"));
      const parts = url.pathname.replace(/^\/(?:s\/)?/,"").replace(/\/$/,"").split("/");
      const name = parts[0];
      if (!channelName.test(name) || /^(?:joinchat|addstickers|share|login|proxy|socks|confirmphone|addlist)$/i.test(name)) return invalid;
      if (parts.length>2 || (parts.length===2 && !/^[1-9]\d{0,10}$/.test(parts[1]))) return invalid;
      if (parts[1]) return {post:{name,post:Number(parts[1])}};
      const before = url.searchParams.get("before");
      if (before && !/^[1-9]\d{0,10}$/.test(before)) return invalid;
      return {source:name, address:"https://t.me/s/"+name+(before ? "?before="+before : ""),
        before:Number(before)||0, query:(url.searchParams.get("q")||"").trim().slice(0,100)};
    } catch { return invalid; }
  }

  const code = (season,episode) => "S"+String(season).padStart(2,"0")+"E"+String(episode).padStart(2,"0");
  function gap(item,season,episode) {
    return {spec:{uid:item.id,season,episode},title:item.title,original:item.original||"",
      code:code(season,episode)};
  }

  function episodeList(files, missing=[]) {
    const rows = [...files,...missing.map(episode=>({episode,missing:true}))];
    return rows.sort((a,b)=>(a.episode||10000)-(b.episode||10000));
  }

  // Walk an unambiguous wrapper folder or the one matching season only.
  // Never pick a release, submit a transfer or enter an unrelated season.
  function nextFolder(page) {
    if (page.has_more || page.page!==1 || page.trail.length>=6) return null;
    if (page.items.some(f=>f.kind==="video" && f.match!=="different")) return null;
    const folders = page.items.filter(f=>f.kind==="folder" && f.match!=="other-season");
    const target = folders.filter(f=>f.match==="season");
    return target.length===1 ? target[0] : folders.length===1 && page.items.length===1 ? folders[0] : null;
  }
  function episodeStatus(page) {
    if (page.items.some(f=>f.kind==="video" && f.match==="exact")) return "found";
    if (page.page!==1 || page.has_more ||
        page.items.some(f=>f.kind==="folder" || (f.kind==="video" && f.match!=="different"))) return "";
    return "absent";
  }
  function rankedFiles(rows) {
    const rank = f=>({exact:0,number:2,season:4,browse:5,unknown:6,different:8,"other-season":9,blocked:10}[f.match]??10)
      + (f.kind==="subtitle"?1:0);
    return [...rows].sort((a,b)=>rank(a)-rank(b));
  }

  return {telegram,code,gap,episodeList,nextFolder,episodeStatus,rankedFiles};
})();
