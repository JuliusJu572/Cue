"use strict";

// Shared by the poster wall and file previews. Only the numeric quality preference
// is saved in the browser, never a file identifier or a provider URL.
(() => {
  const HLS = "application/vnd.apple.mpegurl";
  const PREF = "cue.quark.playback.height";
  const controls = `<div class="q-quality">
    <label class="q-line"><span class="drawer-sub">画质</span>
      <select class="select num" aria-label="播放画质" disabled><option>自动</option></select>
    </label>
    <span class="drawer-sub num q-buffer">正在连接夸克…</span>
    <button class="text-link q-retry" type="button" hidden>重试</button>
  </div>`;

  function preference() {
    try {
      const n = Number(localStorage.getItem(PREF));
      if (Number.isInteger(n) && n > 0 && n <= 16384) return n;
    } catch { /* Private browsing may deny storage. */ }
    return 0;
  }
  function save(height) {
    try {
      if (height) localStorage.setItem(PREF, String(height));
      else localStorage.removeItem(PREF);
    } catch { /* The current playback selection still works. */ }
  }
  function pixels(q) {
    if (!q.height) return "默认";
    return `${q.height}p` + (q.height === 2160 && q.width >= 3800 ? " · 4K" : "");
  }
  function choices(video, stream) {
    const items = (stream.qualities || [stream]).filter(q =>
      /^\/api\/quark\/media\/[\w-]+$/.test(q.url) &&
      [HLS, "video/mp4", "video/webm"].includes(q.mime) &&
      Number.isInteger(q.height) && q.height >= 0 && q.height <= 16384);
    const supported = items.filter(q => {
      if (q.mime === HLS) return true;
      if (["h265","hevc"].includes(q.codec)) return video.canPlayType('video/mp4; codecs="hvc1"');
      if (q.codec === "av1") return video.canPlayType('video/mp4; codecs="av01.0.05M.08"');
      return video.canPlayType(q.mime);
    });
    return (supported.length ? supported : items).sort((a,b) => b.height-a.height);
  }

  function preferred(list, fixed) {
    const net = navigator.connection;
    const limit = fixed || (net?.saveData || /2g/.test(net?.effectiveType) ? 360 :
      net?.effectiveType === "3g" ? 540 : 1080);
    // Downlink, when available, is in Mbit/s. Keep headroom for bitrate peaks.
    const budget = fixed || !net?.downlink ? Infinity : net.downlink * 650;
    return list.find(q => q.height && q.height <= limit && (!q.bitrate || q.bitrate <= budget)) || list.at(-1);
  }

  let pending;
  function library() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (!pending) pending = new Promise((resolve,reject) => {
      const script = document.createElement("script");
      script.src = "/static/hls.light.min.js?v=1.7.5";
      script.integrity = "sha256-9+IRm2ILnka3Zen7hcTvimKVsHzym4eQdCUQPXZRin8=";
      script.onload = () => resolve(window.Hls);
      script.onerror = () => { pending = null; reject(new Error("HLS")); };
      document.head.appendChild(script);
    });
    return pending;
  }

  async function attach(video, q, at, start, signal, fail) {
    if (q.mime !== HLS || video.canPlayType(q.mime)) {
      video.src = q.url;
      return;
    }
    const Hls = await library();
    if (signal.aborted) return;
    if (!Hls?.isSupported()) throw new Error("HLS");
    const player = new Hls({
      enableWorker: false, lowLatencyMode: false, emeEnabled: false,
      maxBufferLength: 50, maxMaxBufferLength: 65, maxBufferSize: 40 * 1024 * 1024,
      backBufferLength: 25, startPosition: at, autoStartLoad: start,
    });
    signal.addEventListener("abort", () => player.destroy(), {once:true});
    if (!start) {
      // For a file preview, wait for the user before downloading media segments.
      video.addEventListener("play", () => player.startLoad(at), {once:true, signal});
    }
    player.on(Hls.Events.ERROR, (_event, info) => {
      if (info.fatal && !signal.aborted) {
        player.stopLoad();
        fail("分段加载失败，请切换画质或重试");
      }
    });
    player.loadSource(q.url);
    player.attachMedia(video);
  }

  function ahead(video) {
    for (let i = 0; i < video.buffered.length; i++) {
      if (video.buffered.start(i) <= video.currentTime + .15 && video.buffered.end(i) > video.currentTime) {
        return Math.floor(video.buffered.end(i) - video.currentTime);
      }
    }
    return 0;
  }
  function mount({video, bar, request, signal, autoplay = false, initial = 0,
    beforeChange = () => {}, onAuth = () => {}}) {
    const menu = bar.querySelector("select");
    const note = bar.querySelector(".q-buffer");
    const retry = bar.querySelector(".q-retry");
    let list = [], selected, fixed = preference(), stream, timer, loading = false;
    let at = Math.max(0, initial || 0), speed = video.playbackRate, wantsPlay = autoplay;
    let ready = false, failed = false, lastStall = 0, playing = false, lastCheck = 0;
    const rejected = new Set();
    const say = text => { if (note.textContent !== text) note.textContent = text; };
    const nextLower = () => list.find(q => q.height < selected.height && !rejected.has(q.url));
    const clear = () => { clearTimeout(timer); timer = null; };
    const unload = () => {
      clear();
      stream?.abort();
      video.pause();
      video.removeAttribute("src");
      video.load();
    };
    signal.addEventListener("abort", unload, {once:true});

    function renderMenu() {
      menu.replaceChildren(new Option(fixed ? "自动" : `自动 · ${pixels(selected)}`, "auto"));
      for (const q of list) {
        if (q.height) menu.add(new Option(pixels(q), String(q.height)));
      }
      menu.value = fixed && selected.height ? String(selected.height) : "auto";
      menu.disabled = menu.options.length < 2;
      menu.title = fixed ? "在此浏览器记住画质，选自动可恢复按网络调整" : "网络较慢时自动降低画质";
    }

    function status() {
      if (timer || failed || loading || signal.aborted) return;
      if (video.ended) return say("已播放完");
      if (video.paused) return say(ready && video.currentTime > 0 ? "已暂停" : "点击播放开始观看");
      if (!ready || !playing) return say("正在加载…");
      const seconds = ahead(video);
      // Some native HLS engines expose the seekable VOD window as buffered.
      // Do not present the entire film duration as already downloaded.
      say(seconds && (selected.mime !== HLS || seconds <= 90) ? `已缓冲 ${seconds} 秒` : "正在播放");
    }

    function waitForBuffer() {
      if (timer || failed || !wantsPlay || video.paused || video.ended) return;
      say(playing ? "正在缓冲…" : "正在加载…");
      const now = Date.now();
      const repeated = playing && lastStall && now - lastStall < 30000 && !video.seeking;
      if (playing && !video.seeking) lastStall = now;
      timer = setTimeout(() => {
        timer = null;
        if (signal.aborted || failed || !wantsPlay || video.paused || video.ended) return;
        if (video.readyState >= 3 && !video.seeking) return status();
        const lower = nextLower();
        if (!fixed && lower) {
          void switchTo(lower, true);
        } else {
          say(lower ? "缓冲较慢，可降低画质" : "正在缓冲，可重试");
          retry.hidden = false;
        }
      }, !playing ? 8000 : repeated ? 1800 : 4500);
    }

    function problem(text) {
      if (signal.aborted || failed) return;
      clear();
      failed = true;
      say(text);
      retry.hidden = false;
    }

    async function switchTo(q, automatic = false) {
      if (signal.aborted) return;
      if (selected) {
        if (ready) at = video.ended ? 0 : video.currentTime;
        speed = video.playbackRate || speed;
        beforeChange();
        unload();
      }
      stream = new AbortController();
      const token = stream.signal;
      const listen = (name, fn) => video.addEventListener(name, fn, {signal:token});
      selected = q;
      ready = failed = playing = false;
      lastStall = 0;
      retry.hidden = true;
      renderMenu();
      say(automatic ? `正在切换至 ${pixels(q)}…` : "正在加载…");
      const fail = reason => {
        if (token.aborted || failed) return;
        rejected.add(q.url);
        const fallback = nextLower() || list.find(v => !rejected.has(v.url));
        if (!fixed && fallback) void switchTo(fallback, true);
        else problem(reason);
      };
      listen("loadedmetadata", () => {
        if (ready) return;
        ready = true;
        if (at > 0 && (!Number.isFinite(video.duration) || at < video.duration - .5) &&
          Math.abs(video.currentTime - at) > .25) video.currentTime = at;
        video.playbackRate = speed;
        if (!wantsPlay) status();
      });
      listen("ratechange", () => { if (ready) speed = video.playbackRate; });
      listen("error", () => { if (video.error) fail("当前画质无法播放，请切换画质或重试"); });
      listen("play", () => {
        if (video.paused) return;
        wantsPlay = true;
        if (video.readyState < 3) waitForBuffer();
      });
      listen("playing", () => {
        clear();
        playing = true;
        failed = false;
        retry.hidden = true;
        status();
      });
      listen("pause", () => {
        if (!video.paused || video.error || failed) return;
        clear();
        wantsPlay = false;
        status();
      });
      listen("ended", () => { clear(); wantsPlay = false; status(); });
      listen("waiting", waitForBuffer);
      listen("seeking", () => { clear(); if (wantsPlay) waitForBuffer(); });
      listen("seeked", () => { if (video.readyState >= 3 || video.paused) { clear(); status(); } });
      listen("timeupdate", () => {
        if (Date.now() - lastCheck < 1000) return;
        lastCheck = Date.now();
        status();
      });
      video.preload = wantsPlay ? "auto" : "metadata";
      video.defaultPlaybackRate = speed;
      try {
        await attach(video, q, at, wantsPlay || at > 0, token, fail);
      } catch {
        return fail("此浏览器无法播放分段视频，请切换画质或重试");
      }
      if (token.aborted) return;
      if (!wantsPlay) return status();
      try { await video.play(); }
      catch (err) {
        if (token.aborted || err.name === "AbortError") return;
        if (err.name === "NotAllowedError") {
          clear();
          wantsPlay = false;
          say("点击播放开始观看");
        } else fail("无法起播，请切换画质或重试");
      }
    }

    async function open() {
      if (loading || signal.aborted) return;
      loading = true;
      menu.disabled = retry.hidden = true;
      clear();
      say("正在连接夸克…");
      try {
        const reply = await request();
        if (signal.aborted) return;
        list = choices(video, reply);
        if (!list.length) throw new Error("media");
        rejected.clear();
        loading = false;
        void switchTo(preferred(list, fixed));
      } catch (err) {
        if (signal.aborted || err.name === "AbortError") return;
        if (err.status === 401) return onAuth(err);
        failed = false;
        menu.disabled = !list.length;
        problem(err.isHttpError && err.status !== 422 ? err.message : "连接失败，请稍后重试");
      } finally { loading = false; }
    }

    menu.addEventListener("change", () => {
      fixed = Number(menu.value) || 0;
      save(fixed);
      rejected.clear();
      const q = preferred(list, fixed);
      if (q === selected && !failed) {
        renderMenu();
        if (timer) { clear(); waitForBuffer(); }
        else status();
      } else void switchTo(q);
    }, {signal});
    retry.addEventListener("click", () => { wantsPlay = true; void open(); }, {signal});
    void open();
  }

  window.cueQuarkPlayer = {controls, mount};
})();
