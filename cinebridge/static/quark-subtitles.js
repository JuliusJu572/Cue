"use strict";

// One real TextTrack per player, so fullscreen, seeking and playback speed all
// follow the media clock. The server only offers tracks for this selected file.
(() => {
  const MAX_BYTES = 3 * 1024 * 1024;
  const markup = `<div class="q-cc q-line">
    <label class="q-line"><span class="drawer-sub">字幕</span>
      <select aria-label="播放字幕" class="select q-cc-menu"><option>查找中…</option></select>
    </label>
    <button type="button" class="q-cc-clock" aria-label="调整字幕时间" title="调整字幕时间" aria-expanded="false" hidden>
      <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><circle cx="10" cy="10" r="7.5"/><path d="M10 5.8V10l2.8 1.6"/></svg>
    </button>
    <input class="q-cc-file" type="file" accept=".srt,.vtt,.ass,.ssa" hidden>
  </div>`;
  const detail = `<div class="q-cc-tools" hidden>
    <span class="drawer-sub">字幕时间</span>
    <button type="button" class="text-link" data-shift="-0.5" aria-label="字幕提前半秒">提前</button>
    <output class="num">0.0 秒</output>
    <button type="button" class="text-link" data-shift="0.5" aria-label="字幕延后半秒">延后</button>
    <button type="button" class="text-link" data-shift="0">重置</button>
  </div><span class="q-cc-note help" role="status" hidden></span>`;

  function seconds(raw) {
    const m = /^(?:(\d{1,3}):)?(\d{1,2}):(\d{2})[.,](\d{1,3})$/.exec(raw.trim());
    if (!m || +m[2] > 59 || +m[3] > 59) return NaN;
    return Number(m[1] || 0)*3600 + (+m[2])*60 + (+m[3]) + Number("0."+m[4]);
  }

  function plain(text) {
    return text.slice(0,4096).replace(/\{\\[^}]*\}/g,"").replace(/\\[nN]/g,"\n").replace(/\\h/g," ")
      .replace(/<[^>\n]{0,512}>/g,"").replace(/&nbsp;/gi," ").replace(/\u0000/g,"").trim();
  }

  function parse(input) {
    const text = input.replace(/^\uFEFF/,"").replace(/\r\n?/g,"\n");
    const rows = [];
    function add(a,b,line) {
      const from = seconds(a), to = seconds(b);
      if (!(to > from) || to > 604800) return;
      const s = plain(line);
      if (s) rows.push([from,to,s]);
      if (rows.length > 30000) throw new Error("too many cues");
    }
    if (/^Dialogue\s*:/im.test(text) && !/-->/m.test(text)) {
      let format = ["layer","start","end","style","name","marginl","marginr","marginv","effect","text"];
      for (const row of text.split("\n")) {
        if (/^Format\s*:/i.test(row) && /\bstart\b.*\bend\b.*\btext\b/i.test(row)) {
          format = row.split(":").slice(1).join(":").toLowerCase().split(",").map(x=>x.trim());
        } else if (/^Dialogue\s*:/i.test(row)) {
          const parts = row.slice(row.indexOf(":")+1).split(",");
          if (parts.length < format.length) continue;
          const body = parts.slice(format.indexOf("text")).join(",");
          if (!/\{[^}]*\\p[1-9]/.test(body)) add(parts[format.indexOf("start")],parts[format.indexOf("end")],body);
        }
      }
    } else {
      // Permit numeric cue IDs, WebVTT positioning and missing empty lines.
      const stamp = /^[ \t]*((?:\d{1,3}:)?\d{1,2}:\d\d[.,]\d{1,3})[ \t]*-->[ \t]*((?:\d{1,3}:)?\d{1,2}:\d\d[.,]\d{1,3})/;
      const lines = text.split("\n");
      for (let i=0; i<lines.length; i++) {
        const m = stamp.exec(lines[i]);
        if (!m) continue;
        const parts = [];
        while (i+1<lines.length && lines[i+1].trim() && !stamp.test(lines[i+1])) {
          if (/^\s*\d+\s*$/.test(lines[i+1]) && stamp.test(lines[i+2] || "")) break;
          parts.push(lines[++i]);
        }
        add(m[1],m[2],parts.join("\n"));
      }
    }
    if (!rows.length) throw new Error("empty subtitles");
    return rows.sort((a,b)=>a[0]-b[0]);
  }

  async function localText(file) {
    if (file.size > MAX_BYTES || !/\.(srt|vtt|ass|ssa)$/i.test(file.name)) throw new Error("unsupported");
    const bytes = new Uint8Array(await file.arrayBuffer());
    const utf16 = bytes[0]===255 && bytes[1]===254 ? "utf-16le" : bytes[0]===254 && bytes[1]===255 ? "utf-16be" : "";
    for (const code of utf16 ? [utf16] : ["utf-8","gb18030","big5"]) {
      try { return new TextDecoder(code,{fatal:true}).decode(bytes); } catch { /* try next encoding */ }
    }
    throw new Error("encoding");
  }

  const bilingual=t=>/中英|英中|简英|繁英|雙語|双语|bilingual|ch[st][&+._-]*eng|eng[&+._-]*ch[st]/i.test(t.label||"");
  const chinese=t=>/^(?:zh|chi|zho)/i.test(t.language||"") || /中文|简中|简体|繁体|中字|中英/.test(t.label||"");
  const english=t=>/^(?:en|eng)\b/i.test(t.language||"") || /英文|英语|english/i.test(t.label||"");
  function languageName(t) {
    if (t.label && !/^[a-z]{2,3}([-_][a-z]{2,4})?$/i.test(t.label)) return t.label;
    if (chinese(t)) return "中文";
    if (english(t)) return "英语";
    const code=({cze:"cs",ger:"de",fre:"fr",dut:"nl",rum:"ro",jpn:"ja"})[t.language] || t.language;
    try { return new Intl.DisplayNames(["zh-CN"],{type:"language"}).of(code) || "片内字幕"; }
    catch { return code || "片内字幕"; }
  }

  // Split only at real cue boundaries. The two languages often have different
  // line counts, gaps and timing. Never pair by array position.
  function combine(zh,en) {
    const changes=[];
    for (const [i,rows] of [zh,en].entries()) {
      for (const row of rows) {
        changes.push([row[0],1,i,row],[row[1],0,i,row]);
      }
    }
    changes.sort((a,b)=>a[0]-b[0] || a[1]-b[1]);
    const active=[new Set(),new Set()];
    const result=[];
    let then=0;
    for (const [now,start,lang,row] of changes) {
      if (now>then && (active[0].size || active[1].size)) {
        const lines=[];
        for (const group of active) {
          let count=0;
          for (const r of group) {
            if (++count>3) break;
            lines.push(r[2].replace(/\s*\n\s*/g," "));
          }
        }
        const txt=lines.join("\n");
        if (txt) result.push([then,now,txt]);
      }
      if (start) active[lang].add(row);
      else active[lang].delete(row);
      then=now;
    }
    return result;
  }

  function mount({video,bar,signal,post}) {
    const menu=bar.querySelector(".q-cc-menu"), timing=bar.querySelector(".q-cc-clock");
    const tools=bar.querySelector(".q-cc-tools"), note=bar.querySelector(".q-cc-note");
    const file=bar.querySelector(".q-cc-file");
    if (!menu || !post || !video.addTextTrack) return;
    let own, token, local, current, discovery, reading;
    let options=[], manual="auto", offset=0, hard=false, busy=true, unavailable=false;
    const timed = new Map();
    let pair, menuKey="";
    const list=()=>Array.from(video.textTracks || []);
    const native=()=>list().filter(t=>t!==own && ["captions","subtitles"].includes(t.kind));
    const notice=s=>{ note.hidden=!s; note.textContent=s; };
    function panel(show) {
      tools.hidden=!show;
      timing.setAttribute("aria-expanded", String(show));
    }

    function erase(close=true) {
      if (own) {
        own.mode="hidden";
        const cues=Array.from(own.cues || []);
        for (const cue of cues) own.removeCue(cue);
        own.mode="disabled";
      }
      timing.hidden=true;
      if (close) panel(false);
    }

    function install(rows) {
      const expanded=!tools.hidden;
      erase(false);
      if (!own || !list().includes(own)) own=video.addTextTrack("subtitles","Cue 字幕",current?.language || "und");
      own.mode="hidden";
      for (const [from,to,text] of rows) {
        if (to+offset <= 0) continue;
        own.addCue(new VTTCue(Math.max(0,from+offset),to+offset,text));
      }
      own.mode="showing";
      timing.hidden=false;
      tools.querySelector("output").textContent=`${offset>0?"+":""}${offset.toFixed(1)} 秒`;
      panel(expanded);
    }

    function cancelRead() { reading?.abort(); reading=null; }

    async function read(t,pending) {
      if (t.rows) return t.rows;
      if (t.pair) {
        const [zh,en]=await Promise.all(t.pair.map(x=>read(x,pending)));
        return combine(zh,en);
      }
      const reply=await post("subtitles/read",{id:token,track:t.index},pending.signal);
      if (signal.aborted || pending.signal.aborted) return [];
      t.rows=parse(reply.text);
      return t.rows;
    }

    async function choose(t) {
      if (t===current && (reading || (own?.mode==="showing" && list().includes(own)))) return;
      if (t?.native && t.native===current?.native && t.native.mode==="showing") return;
      cancelRead();
      erase(!t || t.value!==current?.value);
      current=t;
      for (const track of native()) track.mode=track===t?.native?"showing":"disabled";
      if (!t || t.native) return;
      const pending=reading=new AbortController();
      try {
        const rows=await read(t,pending);
        if (signal.aborted || pending.signal.aborted) return;
        t.rows=rows;
        install(rows);
        notice("");
      } catch {
        if (pending.signal.aborted || signal.aborted) return;
        if (manual==="auto") {
          t.unavailable=true;
          render();
        } else notice("无法读取这条字幕，可选择其他字幕或载入本地文件。");
      } finally { if (reading===pending) reading=null; }
    }

    function embedded(tracks) {
      if (!tracks || signal.aborted) return;
      let changed=false;
      for (const code of ["zh","en"]) {
        if (!tracks[code]?.length) continue;
        const prev=timed.get(code);
        const cells=new Map();
        for (const row of prev?.rows || []) {
          if (row[1] > video.currentTime-45 && row[0] < video.currentTime+600) cells.set(row[0],row);
        }
        for (const [a,b,raw] of tracks[code]) {
          const text=plain(raw);
          if (b>a && text && !cells.has(a)) { cells.set(a,[a,b,text]); changed=true; }
        }
        if (cells.size && (changed || !prev)) {
          timed.set(code,{source:"timed",language:code,label:code==="zh"?"中文":"英语",value:"timed-"+code,
            rows:[...cells.values()].sort((a,b)=>a[0]-b[0])});
        }
      }
      if (changed) render();
    }

    function render() {
      if (signal.aborted) return;
      const inside=native().map((t,i)=>({label:languageName(t), language:t.language,
        native:t,value:"native"+i,source:"native"})).filter(t=>
        bilingual(t) || !(timed.has("zh") && chinese(t) || timed.has("en") && english(t)));
      const candidates=[...timed.values(),...options,...inside];
      const available=candidates.filter(t=>!t.unavailable);
      const textTracks=available.filter(t=>!t.native&&!bilingual(t));
      const zh=textTracks.find(chinese), en=textTracks.find(english);
      if (zh && en && zh!==en) {
        if (pair?.pair[0]!==zh || pair?.pair[1]!==en) {
          pair={value:"dual",source:zh.source==="timed" && en.source==="timed"?"timed":"merged",
            language:"zh",label:"中英双语",pair:[zh,en]};
        }
        candidates.unshift(pair);
        if (!pair.unavailable) available.push(pair);
      }
      const best=hard?null:available.find(bilingual) || available.find(chinese) || available[0];
      const autoLabel=hard?"画面自带":best?`自动 · ${best.label}`:busy?"查找中…":
        (unavailable || candidates.length)?"暂不可用":"无匹配字幕";
      const all=local?[...candidates,local]:candidates;
      const retry=unavailable || candidates.some(t=>t.unavailable);
      const key=JSON.stringify([autoLabel,retry,all.map(t=>[t.value,t.label,t.source,t.name])]);
      if (key!==menuKey) {
        menuKey=key;
        menu.replaceChildren(new Option(autoLabel,"auto"),new Option("关闭","off"));
        const names=new Map();
        for (const t of all) {
          const suffix = t.source==="local" ? "本地" : t.source==="folder" ? t.name.split(".").at(-1).toUpperCase() :
            t.source==="merged" ? "合显" : "片内";
          const label=`${t.label} · ${suffix}`;
          const n=(names.get(label)||0)+1;
          names.set(label,n);
          const opt = new Option(n===1?label:label+" "+n,t.value);
          opt.title=t.name || t.label;
          menu.add(opt);
        }
        if (retry) menu.add(new Option("重新查找字幕","retry"));
        menu.add(new Option("载入本地字幕…","file"));
      }
      const explicit=all.find(t=>t.value===manual);
      menu.value=manual==="off"||explicit ? manual : "auto";
      const target=manual==="off"?null:explicit || best;
      menu.title=target?.name || (hard?"该版本已压制字幕，关闭外挂字幕也不会隐藏画面内的文字":"优先选择原有双语，其次中英合显和中文字幕");
      if (manual==="auto" && !busy && !target && !hard && (unavailable || candidates.length)) {
        notice("字幕加载失败，可在字幕菜单里重试或载入本地文件。");
      }
      void choose(target);
    }

    async function discover(id) {
      discovery?.abort();
      cancelRead();
      if (token!==id) { timed.clear(); pair=null; }
      token=id;
      busy=true;
      unavailable=false;
      const pending=discovery=new AbortController();
      try {
        const data=id ? await post("subtitles",{id},pending.signal) : {tracks:[]};
        if (signal.aborted || pending.signal.aborted) return;
        hard=!!data.hard;
        options=data.tracks.map(t=>({...t,value:"remote"+t.index}));
      } catch {
        if (signal.aborted || pending.signal.aborted) return;
        options=[];
        unavailable=true;
      }
      if (pending.signal.aborted || signal.aborted) return;
      busy=false;
      render();
    }

    menu.addEventListener("change",()=>{
      const value=menu.value;
      if (value==="file") { menu.value=manual; file.value=""; file.click(); return; }
      notice("");
      if (value==="retry") { manual="auto"; void discover(token); return; }
      manual=value;
      render();
    },{signal});
    file.addEventListener("change",async()=>{
      const f=file.files?.[0];
      if (!f) return;
      try {
        const rows=parse(await localText(f));
        if (signal.aborted) return;
        local={name:f.name,label:"本地字幕",rows,value:"local",source:"local"};
        manual="local";
        offset=0;
        notice("");
        render();
      } catch { if (!signal.aborted) notice("请选用 3 MB 以内的 SRT、VTT、ASS 或 SSA 文本字幕。"); }
    },{signal});
    timing.addEventListener("click",()=>panel(tools.hidden),{signal});
    tools.addEventListener("click",e=>{
      const b=e.target.closest("[data-shift]");
      if (!b || !current?.rows) return;
      const delta=Number(b.dataset.shift);
      offset=delta?Math.min(120,Math.max(-120,offset+delta)):0;
      install(current.rows);
    },{signal});
    video.addEventListener("loadedmetadata",render,{signal});
    video.textTracks?.addEventListener("addtrack",e=>{ if (e.track!==own) render(); },{signal});
    video.textTracks?.addEventListener("removetrack",e=>{ if (e.track!==own) render(); },{signal});
    signal.addEventListener("abort",()=>{
      discovery?.abort(); cancelRead(); erase(); current=null; local=null; options=[];
    },{once:true});
    return {discover,embedded};
  }

  window.cueSubtitles={markup,detail,parse,combine,mount};
})();
