// Cutsmith editor: plain JS, no build step.
// Layout: tool rail + panel | live preview | multi-track timeline (video, text, color, audio).
// Edits made by hand go into a draft plan and play back instantly (WebGL grade, HTML text,
// virtual cuts over an ungraded proxy). "Render changes" turns the draft into a new version.
const $ = (id) => document.getElementById(id);
const api = async (path, opts = {}) => {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return res;
};
const json = (path, body) => api(path, body === undefined ? {} : {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
}).then((r) => r.json());
const put = (path, body) => api(path, { method: "PUT", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body) }).then((r) => r.json());
const clone = (x) => JSON.parse(JSON.stringify(x));
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (s) => (s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${(+s).toFixed(1)}s`);
const tc = (s) => { s = Math.max(0, s || 0); const m = Math.floor(s / 60); return `${String(m).padStart(2, "0")}:${(s - m * 60).toFixed(1).padStart(4, "0")}`; };

const LOOKS = {
  none: ["Original", "#6f7378", "#c4c7cc"], natural: ["Natural", "#5f7f64", "#e2cfae"],
  teal_orange: ["Teal & orange", "#1f6f78", "#f39c4a"], warm_film: ["Warm film", "#7d4f26", "#f2c88a"],
  cool_cinematic: ["Cool cinema", "#1d3557", "#a8c5da"], bleach_bypass: ["Bleach", "#45453f", "#cdc9be"],
  noir: ["Noir", "#050505", "#f0f0f0"], moody_green: ["Moody green", "#1e3b2f", "#8fa98a"],
  pastel_dream: ["Pastel", "#e9a8c4", "#b9e3f2"], vibrant_pop: ["Vibrant", "#ff3d7f", "#ffd23f"],
  vintage_fade: ["Vintage", "#8e7a6b", "#e8d8b8"], golden_hour: ["Golden hour", "#c4572a", "#ffd27a"],
};
const swatch = (l) => `linear-gradient(120deg, ${LOOKS[l]?.[1] || "#555"}, ${LOOKS[l]?.[2] || "#aaa"})`;
const SLIDERS = [ // field, label, min, max, step
  ["intensity", "Strength", 0, 1, 0.01], ["exposure", "Exposure", -2, 2, 0.05], ["contrast", "Contrast", 0.5, 1.6, 0.01],
  ["saturation", "Saturation", 0, 1.6, 0.01], ["temperature", "Warmth", -1, 1, 0.01], ["tint", "Tint", -1, 1, 0.01],
  ["gamma", "Midtones", 0.7, 1.4, 0.01], ["fade", "Fade", 0, 0.3, 0.01], ["vignette", "Vignette", 0, 1, 0.01], ["grain", "Grain", 0, 1, 0.01],
];
const ASPECTS = { original: null, "16:9": 16 / 9, "9:16": 9 / 16, "1:1": 1, "4:5": 4 / 5 };
const SUGGESTIONS = ["Turn this into a TikTok, cut the pauses", "Tell it as a story, go from cold to warm",
  "Cinematic teal & orange, fade in and out", "Black and white, gritty, with grain", "Make a 30 second highlight reel"];

const defaultLook = () => ({ base_look: "none", intensity: 1, auto_balance: true, exposure: 0, contrast: 1, saturation: 1,
  temperature: 0, tint: 0, lift: 0, gamma: 1, gain: 1, shadows: { hue: 0, amount: 0 }, highlights: { hue: 0, amount: 0 },
  fade: 0, vignette: 0, grain: 0 });
const defaultPlan = () => ({ title: "Manual edit", rationale: "Edited by hand in the timeline editor.", keep_segments: [],
  silence_removal: { enabled: false, min_silence_sec: 0.6, padding_sec: 0.12, threshold_db: -35 }, speed: 1,
  reframe: { aspect: "original", mode: "crop", focus_x: 0.5, focus_y: 0.5 }, look: defaultLook(), color_script: [], text_overlays: [],
  transitions: { fade_in: 0, fade_out: 0 }, audio: { normalize: false, target_lufs: -14, mute: false, volume: 1, denoise: false, enhance_voice: false },
  max_duration: null, captions: { enabled: false, position: "bottom", size: 0.055, color: "#ffffff", outline: true, box: false, max_words: 5, uppercase: false },
  images: [], effects: { zoom: 1, flip: false, sharpen: 0, stabilize: false, keyframes: [] }, music: { file: null, volume: 0.25, duck: true, fade_out: 2 } });
const normalize = (p) => { const d = defaultPlan(); return { ...d, ...p, look: { ...d.look, ...p.look },
  transitions: { ...d.transitions, ...p.transitions }, audio: { ...d.audio, ...p.audio },
  silence_removal: { ...d.silence_removal, ...p.silence_removal }, captions: { ...d.captions, ...p.captions },
  effects: { ...d.effects, ...p.effects, keyframes: p.effects?.keyframes || [] }, music: { ...d.music, ...p.music }, images: p.images || [],
  reframe: { ...d.reframe, ...p.reframe, mode: p.reframe?.mode || "crop" },
  text_overlays: (p.text_overlays || []).map((t) => ({ color: "#ffffff", font: "sans", outline: false, animation: "none", ...t })) }; };

const S = {
  project: null, versions: [], selected: null, base: null, draft: null, clips: [], bounds: [], pmap: [[0, 0, 0]],
  cutsChanged: false, saved: "", undo: [], redo: [], sel: null, textSel: null, mode: "edit", T: 0, pps: 40,
  busy: 0, compare: false, tool: "ai", scrubbing: false, planners: [], settings: null, assets: [], imgSel: null,
  exportOpts: { format: "mp4", height: null, fps: null, quality: "standard" },
};
const video = $("video"), canvas = $("canvas");
const svg = (d, w = 18) => `<svg viewBox="0 0 24 24" width="${w}" height="${w}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
const ICON_X = svg('<path d="M6 6l12 12M18 6L6 18"/>', 14);
const setPlayIcon = (playing) => ($("play").innerHTML = playing ? svg('<path d="M9 5v14M15 5v14"/>') : svg('<path d="M8 5l11 7-11 7z"/>'));

// ------------------------------------------------------------ status + toast
function toast(msg, err = false) {
  const t = $("toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), err ? 7000 : 3500);
}
function busy(on, text = "") {
  S.busy += on ? 1 : -1;
  $("status").hidden = S.busy <= 0;
  if (text) $("statusText").textContent = text;
  for (const id of ["renderBtn", "exportGo"]) $(id).disabled = S.busy > 0;
  const aiRunning = !!S.job?.ai;
  $("send").disabled = S.busy > 0 && !aiRunning;           // while the AI works, Generate becomes Stop
  $("send").textContent = aiRunning ? "Stop" : "Generate";
  $("send").classList.toggle("stopping", aiRunning);
}
async function waitJob(jid, label, { ai = false, stoppable = true } = {}) {
  const prev = S.job;
  S.job = { id: jid, ai };
  $("stopBtn").hidden = !stoppable; $("stopBtn").disabled = false;
  busy(true, label);
  try {
    for (;;) {
      const j = await json(`/api/jobs/${jid}`);
      if (j.message) $("statusText").textContent = j.message;
      if (j.status === "done") return j.result;
      if (j.status === "error") throw new Error(j.error);
      if (j.status === "cancelled") { const e = new Error("Stopped"); e.cancelled = true; throw e; }
      await new Promise((r) => setTimeout(r, S.job?.stopping ? 250 : 700));
    }
  } finally { S.job = prev; $("stopBtn").hidden = true; busy(false); }
}
async function stopJob() {
  if (!S.job || S.job.stopping) return;
  S.job.stopping = true;
  $("stopBtn").disabled = true; $("statusText").textContent = "Stopping…";
  try { await json(`/api/jobs/${S.job.id}/cancel`, {}); } catch (e) { toast(e.message, true); }
}
const stopped = (e) => e?.cancelled && (toast("Stopped. Nothing was changed."), true);

// ------------------------------------------------------------ time model
// Source seconds -> proxy seconds (the proxy is the rendered cut at 1x, uncropped, ungraded).
function srcToProxy(t) {
  for (const [s, e, p] of S.pmap) if (t >= s - 1e-3 && t <= e + 1e-3) return p + clamp(t, s, e) - s;
  return 0;
}
const speed = () => S.draft?.speed || 1;
// Clip timing: per-clip speed, speed ramps and overlapping transitions. Same math as render.py Timeline,
// so the live preview lines up with the render.
const RAMP_STEPS = 4;
const TRANSITIONS = { cut: "Cut", crossfade: "Crossfade", fade_black: "Fade through black", fade_white: "Fade through white",
  dissolve: "Dissolve", wipe_left: "Wipe left", wipe_right: "Wipe right", slide_left: "Slide left", slide_right: "Slide right",
  slide_up: "Slide up", zoom_in: "Zoom", circle: "Circle", blur: "Blur", pixelize: "Pixelate" };
const newClip = (s, e, o = {}) => ({ s, e, speed: 1, ramp: "none", transition: "cut", transition_sec: 0.5, ...o });
function clipPieces(c) {
  const base = speed(), target = base * clamp(c.speed ?? 1, 0.2, 5), ramp = c.ramp || "none";
  if (ramp === "none" || Math.abs(target - base) < 1e-3) return [[c.s, c.e, target]];
  const rl = Math.min(1, 0.3 * (c.e - c.s)) / RAMP_STEPS;
  const steps = [...Array(RAMP_STEPS)].map((_, j) => base + (target - base) * (j + 1) / (RAMP_STEPS + 1));
  const head = ramp === "in" || ramp === "both" ? steps.map((sp, j) => [c.s + j * rl, c.s + (j + 1) * rl, sp]) : [];
  const tail = ramp === "out" || ramp === "both" ? steps.map((sp, j) => [c.e - (j + 1) * rl, c.e - j * rl, sp]).reverse() : [];
  const a = head.length ? head[head.length - 1][1] : c.s, b = tail.length ? tail[0][0] : c.e;
  return [...head, ...(b - a > 1e-3 ? [[a, b, target]] : []), ...tail];
}
function layout() {
  const key = speed() + JSON.stringify(S.clips);
  if (layout.key === key) return layout.v;
  const pieces = S.clips.map(clipPieces), durs = pieces.map((p) => p.reduce((a, [s, e, sp]) => a + (e - s) / sp, 0));
  const ov = [], starts = [];
  let t = 0;
  S.clips.forEach((c, k) => {
    let o = 0;
    if (k && c.transition && c.transition !== "cut") {
      o = Math.min(c.transition_sec ?? 0.5, 0.45 * durs[k - 1], 0.45 * durs[k]);
      o = o >= 0.04 ? Math.round(o * 1000) / 1000 : 0;
    }
    t = t + (k ? durs[k - 1] : 0) - o; ov.push(o); starts.push(t);
  });
  const total = S.clips.length ? starts[starts.length - 1] + durs[durs.length - 1] : 0;
  layout.key = key; layout.v = { pieces, durs, ov, starts, total };
  return layout.v;
}
const total = () => layout().total;
const clipStarts = () => layout().starts;
const clipDurK = (k) => layout().durs[k];
// the part of the output where clip k is on screen (switches at the middle of each transition)
function win(k) {
  const L = layout(), n = S.clips.length;
  return [L.starts[k] + L.ov[k] / 2, k + 1 < n ? L.starts[k + 1] + L.ov[k + 1] / 2 : L.total];
}
function localToSrc(k, u) {         // output seconds from the start of clip k -> source seconds
  let acc = 0;
  for (const [s, e, sp] of layout().pieces[k]) { const d = (e - s) / sp; if (u <= acc + d) return s + Math.max(0, u - acc) * sp; acc += d; }
  return S.clips[k].e;
}
function srcToLocal(k, t) {
  let acc = 0;
  for (const [s, e, sp] of layout().pieces[k]) { if (t <= e) return acc + Math.max(t - s, 0) / sp; acc += (e - s) / sp; }
  return acc;
}
function speedAt(k, t) {
  for (const [, e, sp] of layout().pieces[k] || []) if (t <= e + 1e-3) return sp;
  return speed();
}
function draftToSrc(T) {
  const n = S.clips.length, L = layout();
  for (let k = 0; k < n; k++) {
    if (T < win(k)[1] || k === n - 1) return { k, src: clamp(localToSrc(k, T - L.starts[k]), S.clips[k].s, S.clips[k].e) };
  }
  return { k: 0, src: 0 };
}
function srcToDraft(t) {
  const L = layout();
  const k = S.clips.findIndex((c) => t >= c.s && t <= c.e);
  if (k >= 0) return L.starts[k] + srcToLocal(k, t);
  let best = -1;
  S.clips.forEach((c, i) => { if (c.s > t && (best < 0 || c.s < S.clips[best].s)) best = i; });
  return best >= 0 ? L.starts[best] : L.total;
}
// Where the proxy is relative to the clip being played: inside it, before it (jump), or past it (next clip).
function locateProxy(p) {
  const n = S.clips.length, L = layout();
  if (!n) return { k: 0, T: 0, end: true };
  const k = clamp(S.playK ?? draftToSrc(S.T).k, 0, n - 1);
  const [a, b] = win(k), ws = localToSrc(k, a - L.starts[k]), we = localToSrc(k, b - L.starts[k]);
  const ps = srcToProxy(ws), pe = srcToProxy(we);
  if (p < ps - 0.05) return { k, T: a, jump: ps };
  if (p < pe - 0.03) return { k, T: L.starts[k] + srcToLocal(k, clamp(ws + (p - ps), ws, we)), src: ws + (p - ps) };
  if (k + 1 >= n) return { k, T: L.total, end: true };
  const [na] = win(k + 1);
  return { k: k + 1, T: na, jump: srcToProxy(localToSrc(k + 1, na - L.starts[k + 1])) };
}
function seek(T) {
  S.T = clamp(T, 0, S.mode === "edit" ? total() : (video.duration || total()));
  if (S.mode === "edit") { const d = draftToSrc(S.T); S.playK = d.k; video.currentTime = srcToProxy(d.src); }
  else video.currentTime = S.T;
  showTime();
}

// ------------------------------------------------------------ projects
async function loadProjects() {
  const list = await json("/api/projects");
  const item = (p) => `<li data-id="${p.id}" class="${S.project?.id === p.id ? "on" : ""}"><span>${esc(p.name)}</span>
    <small class="muted">${p.versions} v</small><button data-del="${p.id}" title="Delete project">${ICON_X}</button></li>`;
  $("projects").innerHTML = list.map(item).join("") || `<li class="muted">No projects yet</li>`;
  $("projList").innerHTML = list.map((p) => `<li data-id="${p.id}" class="${S.project?.id === p.id ? "on" : ""}">
    <span>${esc(p.name)}</span><small class="muted">${p.versions} v</small></li>`).join("") || `<li class="muted">No projects yet</li>`;
  document.querySelectorAll("#projects li[data-id], #projList li[data-id]").forEach((li) => (li.onclick = (e) => {
    if (e.target.dataset.del) return deleteProject(e.target.dataset.del);
    $("projMenu").hidden = true;
    if (S.project?.id !== li.dataset.id && confirmDiscard()) openProject(li.dataset.id);
  }));
  return list;
}
async function deleteProject(id) {
  if (!confirm("Delete this project and all its versions?")) return;
  await api(`/api/projects/${id}`, { method: "DELETE" });
  if (S.project?.id === id) { S.project = null; showEmpty(); }
  loadProjects();
}
function showEmpty() {
  $("empty").hidden = false; $("frame").hidden = true; $("projName").textContent = "No project";
  $("exportBtn").disabled = true; $("verSel").disabled = true; video.removeAttribute("src");
  S.clips = []; S.draft = null; renderTimeline();
}

async function uploadChunked(file, project = null) {
  // Big files go up in pieces so tunnels/proxies with request-size limits don't reject them.
  const init = await json("/api/uploads", { filename: file.name, size: file.size });
  const mb = (n) => (n / 1048576).toFixed(0);
  for (let i = 0; i < init.chunks; i++) {
    const blob = file.slice(i * init.chunk_size, Math.min(file.size, (i + 1) * init.chunk_size));
    for (let attempt = 1; ; attempt++) {
      try {
        await api(`/api/uploads/${init.upload_id}/${i}`, { method: "PUT", body: blob, headers: { "Content-Type": "application/octet-stream" } });
        break;
      } catch (e) {
        if (attempt >= 4) throw new Error(`Upload failed at ${Math.round((i / init.chunks) * 100)}%: ${e.message}`);
        $("statusText").textContent = `Network hiccup, retrying (${attempt}/3)`;
        await new Promise((r) => setTimeout(r, 1000 * attempt));
      }
    }
    const done = Math.min(file.size, (i + 1) * init.chunk_size);
    $("statusText").textContent = `Uploading ${file.name}: ${Math.round((done / file.size) * 100)}% (${mb(done)} of ${mb(file.size)} MB)`;
  }
  $("statusText").textContent = "Finishing upload";
  return json(`/api/uploads/${init.upload_id}/complete${project ? `?project=${encodeURIComponent(project)}` : ""}`, {});
}
async function upload(file) {
  if (!file || !confirmDiscard()) return;
  $("projMenu").hidden = true;
  busy(true, `Uploading ${file.name}`);
  let res;
  try { res = await uploadChunked(file); } catch (e) { busy(false); return toast(e.message, true); }
  busy(false);
  await loadProjects();
  try { await waitJob(res.job, "Analyzing footage", { stoppable: false }); await openProject(res.id); openTool("ai"); $("prompt").focus(); toast("Ready. Describe your edit, or edit on the timeline."); }
  catch (e) { toast(e.message, true); }
}

async function addClips(files) {
  if (!S.project || !files.length) return;
  for (const file of files) {
    busy(true, `Uploading ${file.name}`);
    let res;
    try { res = await uploadChunked(file, S.project.id); } catch (e) { busy(false); return toast(e.message, true); }
    busy(false);
    let out;
    try { out = await waitJob(res.job, `Adding ${file.name}`); } catch (e) { if (!stopped(e)) toast(e.message, true); return; }
    const p = await json(`/api/projects/${S.project.id}`);
    Object.assign(S.project, { analysis: p.analysis, clips: p.clips, strips: p.strips, source: p.source });
    renderChips(p.analysis);
    // the joined footage plays in the live view, so the new clip can be edited right away
    const c = out.clip;
    edit(() => {
      if (!S.clips.length || !S.cutsChanged && !S.selected) S.clips = (p.clips || []).slice(0, -1).map((x) => newClip(x.start, x.end));
      S.clips.push(newClip(c.start, c.end));
      S.bounds = (p.clips || []).map((x) => [x.start, x.end]);
      S.cutsChanged = true;
    });
    S.pmap = [[0, p.analysis.duration, 0]];
    S.proxySrc = `/api/projects/${S.project.id}/source?v=${p.clips.length}`;
    setMode("edit", true); zoomFit();
    toast(`${c.name} added at the end${c.note ? ` (${c.note})` : ""}.`);
  }
}

async function openProject(id, selectN = null) {
  const p = await json(`/api/projects/${id}`);
  S.project = p; S.versions = p.versions;
  $("projName").textContent = p.name;
  renderChips(p.analysis);
  renderVersions();
  loadProjects();
  if (!p.analysis) { toast("This video is still being analyzed."); return; }
  $("empty").hidden = true; $("frame").hidden = false;
  await loadAssets();
  const pick = selectN ?? (p.versions.length ? p.versions[p.versions.length - 1].n : null);
  await loadVersion(pick);
}

function renderChips(a) {
  if (!a) { $("chips").innerHTML = `<span class="chip">Analyzing…</span>`; return; }
  const c = [["Length", fmt(a.duration)], ["Size", `${a.width}×${a.height}`], ["Scene cuts", a.scenes.length]];
  if (a.has_audio) c.push(["Pauses", fmt(a.silence_total_sec || 0)], ["Loudness", `${a.loudness_lufs ?? "?"} LUFS`]);
  if (a.color?.luma != null) c.push(["Brightness", `${Math.round(a.color.luma * 100)}%`]);
  $("chips").innerHTML = c.map(([k, v]) => `<span class="chip">${k} <b>${esc(v)}</b></span>`).join("");
}

// ------------------------------------------------------------ versions
const vbase = (n) => `/api/projects/${S.project.id}/versions/${n}`;
function renderVersions() {
  const vs = [...S.versions].reverse();
  $("verSel").disabled = !vs.length;
  $("verSel").innerHTML = vs.map((v) => `<option value="${v.n}" ${v.n === S.selected ? "selected" : ""}>v${v.n} · ${esc(v.title)}</option>`).join("")
    || `<option>No versions yet</option>`;
  $("versions").innerHTML = vs.map((v) => {
    const fb = v.feedback ? `<span class="tag">${v.feedback === "accepted" ? "Good" : "Bad"}</span>` : "";
    const cost = v.usage?.cost_usd ? ` · $${v.usage.cost_usd}` : "";
    const out = v.preview ? ` · ${fmt(v.preview.output_sec)} · ${v.preview.size}` : "";
    const notes = (v.warnings || []).filter((w) => w.startsWith("note: ")).map((w) => `<div class="warn">${esc(w.slice(6))}</div>`).join("");
    const fixes = (v.warnings || []).filter((w) => !w.startsWith("unchanged") && !w.startsWith("note: "));
    const warn = (fixes.length ? `<div class="warn">${fixes.length} fix${fixes.length > 1 ? "es" : ""} applied by checker</div>` : "")
      + ((v.warnings || []).some((w) => w.startsWith("unchanged")) ? `<div class="warn">No changes from the previous version</div>` : "") + notes;
    return `<div class="vcard ${S.selected === v.n ? "on" : ""}" data-n="${v.n}">
      <div class="t"><span>v${v.n} · ${esc(v.title)}</span>${fb}</div>
      <div class="meta">${esc(v.planner)}${out}${cost}${v.files["export.mp4"] ? " · exported" : ""}</div>
      ${v.prompt ? `<div class="why">“${esc(v.prompt.slice(0, 110))}”</div>` : ""}
      <div class="why">${esc(v.rationale)}</div>${warn}</div>`;
  }).join("") || `<p class="muted">No versions yet. Use AI edit, or edit on the timeline and press Render changes.</p>`;
  document.querySelectorAll(".vcard").forEach((el) => (el.onclick = () => { if (+el.dataset.n !== S.selected && confirmDiscard()) loadVersion(+el.dataset.n); }));
  $("verActions").hidden = !S.selected;
  $("exportBtn").disabled = !S.project;
}

async function loadVersion(n) {
  const a = S.project.analysis, dur = a.duration;
  const source = `/api/projects/${S.project.id}/source`;
  const clips = S.project.clips?.length > 1 ? S.project.clips : null;
  let plan = defaultPlan(), ranges = clips ? clips.map((c) => [c.start, c.end]) : [[0, dur]], src = source, pmap = [[0, dur, 0]];
  let attrs = [];
  S.selected = n;
  if (n) {
    const v = S.versions.find((x) => x.n === n);
    plan = await json(`${vbase(n)}/plan.json`);
    const tl = v.preview?.timeline;
    if (tl) { ranges = tl.ranges; attrs = tl.clips || []; }
    else if (plan.keep_segments?.length) { ranges = plan.keep_segments.map((s) => [s.start, s.end]); attrs = plan.keep_segments; }
    if (tl && v.files["proxy.mp4"]) {
      src = `${vbase(n)}/proxy.mp4`; let acc = 0;
      pmap = ranges.map(([s, e]) => { const m = [s, e, acc]; acc += e - s; return m; });
    }
    $("planJson").value = JSON.stringify(plan, null, 2);
  }
  S.base = normalize(plan); S.draft = clone(S.base); S.bounds = ranges; S.pmap = pmap; S.proxySrc = src;
  S.clips = ranges.map(([s, e], k) => { const a = attrs[k] || {};
    return newClip(s, e, { speed: a.speed ?? 1, ramp: a.ramp || "none", transition: a.transition || "cut", transition_sec: a.transition_sec ?? 0.5 }); });
  S.cutsChanged = !!(clips && !n);   // a fresh multi-clip project: the clips are the cut
  S.undo = []; S.redo = []; S.sel = null; S.textSel = null; S.saved = snapshot(); S.T = 0;
  renderVersions();
  setMode("edit", true);
  zoomFit();
  refresh();
}

function confirmDiscard() {
  return !isDirty() || confirm("You have unsaved changes on the timeline. Discard them?");
}

// ------------------------------------------------------------ draft + undo
const snapshot = () => JSON.stringify({ d: S.draft, c: S.clips, x: S.cutsChanged });
const isDirty = () => !!S.draft && snapshot() !== S.saved;
function restore(snap) { const o = JSON.parse(snap); S.draft = o.d; S.clips = o.c; S.cutsChanged = o.x; }
let lastKey = "", lastAt = 0;
function edit(fn, key = "") {
  if (!S.draft) return;
  const now = Date.now();
  if (!(key && key === lastKey && now - lastAt < 1200)) { S.undo.push(snapshot()); S.redo = []; if (S.undo.length > 200) S.undo.shift(); }
  lastKey = key; lastAt = now;
  fn();
  refresh();
}
function undo() { if (!S.undo.length) return; S.redo.push(snapshot()); restore(S.undo.pop()); lastKey = ""; refresh(); seek(Math.min(S.T, total())); }
function redo() { if (!S.redo.length) return; S.undo.push(snapshot()); restore(S.redo.pop()); lastKey = ""; refresh(); seek(Math.min(S.T, total())); }

function refresh() {
  if (!S.draft) return;
  if (S.T > total()) S.T = total();
  renderTimeline(); syncPanels(); renderTexts(); ensureLuts(); layoutFrame(); showTime();
  const dirty = isDirty();
  $("draftBar").hidden = !dirty;
  $("undo").disabled = !S.undo.length; $("redo").disabled = !S.redo.length;
  const at = draftToSrc(S.T);
  video.playbackRate = S.mode === "edit" && S.clips.length ? clamp(speedAt(at.k, at.src), 0.0625, 16) : 1;
  video.muted = S.mode === "edit" && S.draft.audio.mute;
  $("viewLabel").textContent = S.mode === "edit" ? (gl ? "Live preview of your edit" : "Live preview (grade needs WebGL2)")
    : `Rendered preview of v${S.selected}${dirty ? " (without unsaved changes)" : ""}`;
}

const clipSegments = () => S.clips.map((c, k) => ({ start: +c.s.toFixed(3), end: +c.e.toFixed(3), speed: c.speed ?? 1,
  ramp: c.ramp || "none", transition: k ? c.transition || "cut" : "cut", transition_sec: c.transition_sec ?? 0.5 }));
function buildPlan() {
  const p = clone(S.draft), T = total();
  if (S.cutsChanged) {
    p.keep_segments = clipSegments();
    p.silence_removal.enabled = false; p.max_duration = null;
  }
  p.text_overlays = p.text_overlays.filter((t) => t.start < T - 0.1).map((t) => ({ ...t, end: Math.min(t.end, T) }));
  if (S.selected) p.title = p.title.replace(/ \(edited\)$/, "") + " (edited)";
  return p;
}
async function renderChanges() {
  if (!S.project) return;
  try {
    const { job } = await json(`/api/projects/${S.project.id}/versions`, { plan: buildPlan(), parent: S.selected, note: "manual edit in timeline editor" });
    const res = await waitJob(job, "Rendering your changes");
    S.saved = snapshot(); // allow switching without the discard prompt
    await openProject(S.project.id, res.versions[0]);
    toast(`Saved as v${res.versions[0]}`);
    return res.versions[0];
  } catch (e) { if (!stopped(e)) toast(e.message, true); }
}

// ------------------------------------------------------------ AI edit
async function sendEdit() {
  const prompt = $("prompt").value.trim();
  if (!S.project) return toast("Upload a video first.", true);
  if (!prompt) return toast("Describe the edit you want first.", true);
  // Simple requests ("make the text red", "vertical", "2x speed") are applied instantly to the timeline, no AI.
  if (S.draft && ($("revise").checked || !S.versions.length)) {
    try {
      const q = await json("/api/quick", { prompt, plan: { ...S.draft, keep_segments: clipSegments() }, duration: total() });
      if (q.ok) {
        applyQuick(q);
        if (S.draft.captions.enabled && !transcriptWords().length) generateCaptions();
        return;
      }
      if (q.needs === "clips") { openTool("media"); return toast("Transitions go between clips: split the video (S) or add another clip first.", true); }
      if (q.needs === "music" && !S.assets.some((a) => a.kind === "audio")) {
        openTool("audio"); $("musicDrop").scrollIntoView({ block: "center" });
        return toast("Upload a music track here first, then ask again (or pick it in Track).", true);
      }
    } catch { /* fall through to the AI */ }
  }
  if (isDirty() && !confirm("The AI works from the last rendered version, so your unsaved timeline changes will be dropped. Continue?")) return;
  const choice = S.planners.find((p) => p.spec === $("planner").value);
  if (choice && choice.ready === false) {
    const name = choice.needs === "gemini_api_key" ? "Gemini" : "Claude";
    return showAlert(`${name} key needed`, `The ${choice.label.split(":")[0]} planner needs a ${name} API key. Add it in Settings, or pick another planner.`);
  }
  const body = { prompt, planner: $("planner").value || null, variants: +$("variants").value, parent: $("revise").checked ? S.selected : null };
  try {
    const { job } = await json(`/api/projects/${S.project.id}/edit`, body);
    const res = await waitJob(job, "Planning the edit", { ai: true });
    S.saved = snapshot();
    await openProject(S.project.id, res.versions[0]);
    const same = res.versions.filter((n) => S.versions.find((v) => v.n === n)?.warnings?.some((w) => w.startsWith("unchanged")));
    if (same.length === res.versions.length)
      toast(`Nothing changed: the planner didn't understand this request. Put text in quotes (title "WINTER"), or edit on the timeline.`, true);
    else {
      const note = S.versions.find((v) => v.n === res.versions[0])?.warnings?.find((w) => w.startsWith("note: "));
      toast(`Created ${res.versions.map((n) => "v" + n).join(", ")}${note ? ". " + note.slice(6, 7).toUpperCase() + note.slice(7) : ""}`, false);
    }
  } catch (e) { if (!stopped(e)) plannerError(e.message); }
}

function applyQuick(q) {
  const pausesChanged = q.plan.silence_removal.enabled !== S.draft.silence_removal.enabled || q.plan.max_duration !== S.draft.max_duration;
  edit(() => {
    const { title, rationale, keep_segments } = S.draft;
    const segs = q.plan.keep_segments || [];
    if (segs.length === S.clips.length && JSON.stringify(segs) !== JSON.stringify(clipSegments())) {
      segs.forEach((g, k) => Object.assign(S.clips[k], { speed: g.speed, ramp: g.ramp, transition: g.transition, transition_sec: g.transition_sec }));
      S.cutsChanged = true;
    }
    S.draft = { ...q.plan, title, rationale, keep_segments };
    if (pausesChanged) { S.clips = S.bounds.map(([s, e]) => newClip(s, e)); S.cutsChanged = false; }
    if (S.textSel != null && S.textSel >= S.draft.text_overlays.length) S.textSel = S.draft.text_overlays.length ? 0 : null;
  });
  toast(`Done: ${q.changes.join(", ")}. ${pausesChanged ? "Render to see the new cut." : "Click Render changes to save it."}`);
}

// Key, limit and planner problems get a dialog with a way to fix them; anything else is a toast.
function plannerError(msg) {
  const m = msg.replace(/^\w*Error: /, "");
  if (/limit reached|429|quota/i.test(m)) return showAlert("Free limit reached", m + "\n\nYou can also add another key or switch planner in Settings.");
  if (/key|credential|authenticat|401|403|permission/i.test(m)) return showAlert("API key problem", m);
  if (/ollama|gemini|claude|planner|unreachable|can't reach/i.test(m)) return showAlert("Planner problem", m);
  toast(msg, true);
}
function showAlert(title, msg, action = "Open Settings") {
  $("alertTitle").textContent = title; $("alertMsg").textContent = msg;
  $("alertAction").textContent = action; $("alertAction").hidden = !action;
  $("alertModal").hidden = false;
}

// ------------------------------------------------------------ settings
const SVC = { gemini: "gemini_api_key", anthropic: "anthropic_api_key" };
async function loadSettings() {
  S.settings = await json("/api/settings");
  const st = S.settings;
  document.querySelectorAll(".key-alert").forEach((el) => (el.hidden = !!st.ai_ready));
  return st;
}
async function loadPlanners() {
  S.planners = await json("/api/planners");
  const cur = $("planner").value;
  $("planner").innerHTML = S.planners.map((p) =>
    `<option value="${esc(p.spec)}">${esc(p.label)}${p.ready === false ? " (add key)" : ""}</option>`).join("");
  if (S.planners.some((p) => p.spec === cur)) $("planner").value = cur;
}
async function openSettings() {
  $("alertModal").hidden = true;
  const st = await loadSettings();
  for (const [svc, key] of Object.entries(SVC)) {
    const k = st[key];
    $("in-" + svc).value = "";
    $("in-" + svc).placeholder = k.set ? `Saved ${k.masked}${k.source === "environment" ? " (from server environment)" : ""}. Paste to replace` : "Paste key";
    badge(svc, k.set ? "Added" : "Not set", k.set);
  }
  $("in-ollama").value = st.ollama_host.value || "";
  badge("ollama", st.ollama_models.length ? `${st.ollama_models.length} model${st.ollama_models.length > 1 ? "s" : ""}` : "Not found", st.ollama_models.length > 0);
  for (const r of ["gemini", "anthropic", "ollama"]) setResult(r, "");
  const opts = [["", "Auto: Claude, else Gemini, else rules"], ["gemini", "Gemini"], ["claude", "Claude Opus"],
    ["claude:claude-sonnet-5-5", "Claude Sonnet"], ["rules", "Rules (no AI)"], ...st.ollama_models.map((m) => [`ollama:${m}`, `Ollama ${m}`])];
  const cur = st.default_planner.value || "";
  if (cur && !opts.some(([v]) => v === cur)) opts.push([cur, cur]);
  $("in-planner").innerHTML = opts.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join("");
  $("in-planner").value = cur;
  const warn = $("settingsWarn");
  warn.hidden = st.password_protected;
  warn.innerHTML = `<div><strong>No password set.</strong> Anyone who can open this address can use your keys. Set <code>CUTSMITH_PASSWORD</code> on the server before hosting it publicly.</div>`;
  $("settingsModal").hidden = false;
}
function badge(svc, text, on) { const b = $("st-" + svc); b.textContent = text; b.className = "badge" + (on ? " on" : ""); }
function setResult(svc, text, ok) { const r = $("res-" + svc); r.textContent = text; r.className = "result" + (ok === true ? " ok" : ok === false ? " bad" : ""); }
async function testService(svc) {
  setResult(svc, "Checking…");
  try {
    const r = await json("/api/settings/test", { service: svc, value: $("in-" + svc).value.trim() || null });
    setResult(svc, r.message, r.ok);
  } catch (e) { setResult(svc, e.message, false); }
}
async function saveSettings(extra = {}) {
  const body = { default_planner: $("in-planner").value, ollama_host: $("in-ollama").value.trim(), ...extra };
  for (const [svc, key] of Object.entries(SVC)) { const v = $("in-" + svc).value.trim(); if (v) body[key] = v; }
  try {
    await put("/api/settings", body);
    await loadSettings(); await loadPlanners();
    return true;
  } catch (e) { showAlert("Couldn't save settings", e.message, ""); return false; }
}

// ------------------------------------------------------------ timeline
function renderTimeline() {
  const inner = $("tlInner"), T = S.draft ? total() : 0, pps = S.pps;
  inner.style.width = `${Math.max(T * pps + 60, $("tlScroll").clientWidth)}px`;
  // ruler
  const steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
  const step = steps.find((s) => s * pps >= 70) || 600;
  let ticks = "";
  for (let t = 0; t <= T + step; t += step) {
    ticks += `<div class="tick" style="left:${t * pps}px">${tc(t).replace(/\.0$/, "")}</div>`;
    for (let m = 1; m < 4; m++) ticks += `<div class="tick minor" style="left:${(t + (m * step) / 4) * pps}px"></div>`;
  }
  $("ruler").innerHTML = ticks;
  if (!S.draft) { for (const id of ["trVideo", "trText", "trColor", "trAudio"]) $(id).innerHTML = ""; return; }

  const starts = clipStarts(), a = S.project.analysis, st = S.project.strips, L = layout();
  const bust = `?v=${a.duration}`;
  const film = st?.filmstrip ? `/api/projects/${S.project.id}/strip/filmstrip.jpg${bust}` : null;
  const wave = st?.waveform ? `/api/projects/${S.project.id}/strip/waveform.png${bust}` : null;
  // video clips with filmstrip thumbnails, transition badges and camera keyframes
  $("trVideo").innerHTML = S.clips.map((c, k) => {
    const x = starts[k] * pps, w = L.durs[k] * pps, sp = c.speed ?? 1;
    let thumbs = "";
    if (film) {
      const th = 50, tw = (st.w * th) / st.h, n = Math.min(200, Math.ceil(w / tw));
      for (let i = 0; i < n; i++) {
        const t = localToSrc(k, (i + 0.5) * tw / pps);
        const idx = clamp(Math.floor((t / a.duration) * st.frames), 0, st.frames - 1);
        thumbs += `<div style="width:${tw}px;background-image:url(${film});background-size:${st.frames * tw}px ${th}px;background-position:${-idx * tw}px 0"></div>`;
      }
    }
    const sel = S.sel?.kind === "clip" && S.sel.i === k;
    return `<div class="clip ${sel ? "sel" : ""}" data-k="${k}" style="left:${x}px;width:${Math.max(4, w - 2)}px">
      <div class="thumbs">${thumbs}</div><span class="lbl">${fmt(L.durs[k])}${sp !== 1 ? ` · ${+sp.toFixed(2)}×` : ""}</span>
      ${c.ramp && c.ramp !== "none" && sp !== 1 ? `<span class="ramp" title="Speed ramp">ramp</span>` : ""}
      <div class="handle l" data-h="l"></div><div class="handle r" data-h="r"></div></div>`;
  }).join("") + S.clips.map((c, k) => k ? `<div class="trbadge ${c.transition === "cut" || !L.ov[k] ? "cut" : ""}" data-tr="${k}"
      style="left:${(starts[k] + L.ov[k] / 2) * pps}px" title="${esc(TRANSITIONS[c.transition] || "Cut")}: click to change">${c.transition === "cut" || !L.ov[k] ? "+" : "⧉"}</div>` : "").join("")
    + (S.draft.effects.keyframes || []).map((kf) => `<div class="kfmark" style="left:${kf.time * pps}px" title="Camera keyframe"></div>`).join("");
  // text
  $("trText").innerHTML = S.draft.text_overlays.map((t, i) => `<div class="tclip ${S.textSel === i ? "sel" : ""}" data-t="${i}"
      style="left:${t.start * pps}px;width:${Math.max(6, (t.end - t.start) * pps)}px"><div class="handle l" data-h="l"></div>${esc(t.text)}<div class="handle r" data-h="r"></div></div>`).join("");
  // color: one block for the main look, or one per color-script beat
  const beats = beatsOut();
  const blocks = beats.length ? beats.map((b, i) => ({ x: b.t, w: (beats[i + 1]?.t ?? T) - b.t, look: b.look.base_look, label: b.mood }))
    : [{ x: 0, w: T, look: S.draft.look.base_look, label: LOOKS[S.draft.look.base_look]?.[0] || S.draft.look.base_look }];
  $("trColor").innerHTML = blocks.map((b) => `<div class="cblock" style="left:${b.x * pps}px;width:${Math.max(4, b.w * pps - 2)}px;background:${swatch(b.look)}">${esc(b.label)}</div>`).join("");
  // audio waveform, cut the same way as the video
  $("trAudio").innerHTML = S.clips.map((c, k) => {
    const x = starts[k] * pps, w = L.durs[k] * pps, sp = speed() * (c.speed ?? 1);
    if (!a.has_audio || !wave) return `<div class="aclip none" style="left:${x}px;width:${Math.max(4, w - 2)}px"></div>`;
    const full = (a.duration * pps) / sp;
    return `<div class="aclip ${S.draft.audio.mute ? "muted" : ""}" style="left:${x}px;width:${Math.max(4, w - 2)}px;background-image:url(${wave});background-size:${full}px 100%;background-position:${(-c.s * pps) / sp}px 0"></div>`;
  }).join("");
  const cuts = S.clips.length;
  $("tlInfo").textContent = `${cuts} clip${cuts > 1 ? "s" : ""} · ${fmt(T)}${S.cutsChanged ? " · manual cuts" : ""}`;
  movePlayhead();
}
function movePlayhead() { $("playhead").style.left = `${S.T * S.pps}px`; }
function showTime() {
  $("tcNow").textContent = tc(S.T);
  $("tcTotal").textContent = tc(S.mode === "edit" ? total() : video.duration || 0);
  movePlayhead();
  if (S.playing) { // keep the playhead in view
    const sc = $("tlScroll"), x = S.T * S.pps;
    if (x < sc.scrollLeft || x > sc.scrollLeft + sc.clientWidth - 40) sc.scrollLeft = x - 60;
  }
}
const fitPps = () => Math.max(2, ($("tlScroll").clientWidth - 70) / Math.max(total(), 0.5));
function zoomFit() { S.pps = fitPps(); $("zoom").value = 0; renderTimeline(); }
function setZoom(v) { // slider 0..100 maps fit .. 200 px/s (log scale)
  const lo = fitPps(), hi = Math.max(lo * 1.01, 200);
  S.pps = lo * Math.pow(hi / lo, v / 100);
  renderTimeline();
  const sc = $("tlScroll"); sc.scrollLeft = S.T * S.pps - sc.clientWidth / 2;
}

function timeAt(e) { return clamp((e.clientX - $("tlInner").getBoundingClientRect().left) / S.pps, 0, total()); }
function selectClip(k) {
  S.sel = k == null ? null : { kind: "clip", i: k }; S.textSel = null;
  if (k != null && ["ai", "media", "versions"].includes(S.tool)) openTool("speed");
  refresh();
}
function selectText(i) {
  S.textSel = i; S.sel = i == null ? null : { kind: "text", i };
  if (i != null && S.tool !== "text") openTool("text");
  refresh();
}

function onTimelineDown(e) {
  if (!S.draft || e.button !== 0) return;
  const clipEl = e.target.closest(".clip"), textEl = e.target.closest(".tclip"), handle = e.target.dataset.h;
  const x0 = e.clientX;
  if (e.target.closest(".cblock")) { openTool("color"); seek(timeAt(e)); return; }
  const badge = e.target.closest(".trbadge");
  if (badge) { selectClip(+badge.dataset.tr); openTool("speed"); $("cl_trans").focus(); return; }
  if (textEl) {
    const i = +textEl.dataset.t, o = clone(S.draft.text_overlays[i]);
    selectText(i);
    let pushed = false;
    drag(e, (ev) => {
      const dt = (ev.clientX - x0) / S.pps, T = total();
      if (!pushed && Math.abs(ev.clientX - x0) > 2) { S.undo.push(snapshot()); S.redo = []; pushed = true; }
      if (!pushed) return;
      const t = S.draft.text_overlays[i];
      if (handle === "l") t.start = clamp(o.start + dt, 0, t.end - 0.2);
      else if (handle === "r") t.end = clamp(o.end + dt, t.start + 0.2, T);
      else { const len = o.end - o.start; t.start = clamp(o.start + dt, 0, Math.max(0, T - len)); t.end = t.start + len; }
      t.start = +t.start.toFixed(2); t.end = +t.end.toFixed(2);
      refresh();
    });
    return;
  }
  if (clipEl) {
    const k = +clipEl.dataset.k;
    if (handle) {
      selectClip(k);
      const c = S.clips[k], o = { ...c }, sp = speed() * (c.speed ?? 1);
      const r = S.bounds.find(([s, en]) => c.s >= s - 1e-3 && c.e <= en + 1e-3) || [0, S.project.analysis.duration];
      const minS = r[0], maxE = r[1];
      let pushed = false;
      drag(e, (ev) => {
        const ds = ((ev.clientX - x0) / S.pps) * sp;
        if (!pushed) { S.undo.push(snapshot()); S.redo = []; pushed = true; }
        if (handle === "l") c.s = +clamp(o.s + ds, minS, c.e - 0.2).toFixed(3);
        else c.e = +clamp(o.e + ds, c.s + 0.2, maxE).toFixed(3);
        S.cutsChanged = true;
        refresh();
      }, () => { seek(Math.min(S.T, total())); });
      return;
    }
    selectClip(k);
    seek(timeAt(e));
    return;
  }
  // ruler or empty track: move the playhead (drag to scrub)
  selectClip(null); S.textSel = null;
  S.scrubbing = true; seek(timeAt(e));
  drag(e, (ev) => seek(timeAt(ev)), () => (S.scrubbing = false));
}
function drag(e, move, up) {
  e.preventDefault();
  const mm = (ev) => move(ev);
  const mu = () => { window.removeEventListener("pointermove", mm); window.removeEventListener("pointerup", mu); up && up(); };
  window.addEventListener("pointermove", mm); window.addEventListener("pointerup", mu);
}

function split() {
  if (!S.draft) return;
  const starts = clipStarts();
  const k = S.clips.findIndex((c, i) => S.T > win(i)[0] + 0.1 && S.T < win(i)[1] - 0.1);
  if (k < 0) return toast("Move the playhead inside a clip to split it.");
  edit(() => {
    const c = S.clips[k], at = +localToSrc(k, S.T - starts[k]).toFixed(3);
    const r = c.ramp || "none";
    S.clips.splice(k, 1, { ...c, e: at, ramp: r === "both" ? "in" : r === "out" ? "none" : r },
      { ...c, s: at, ramp: r === "both" ? "out" : r === "in" ? "none" : r, transition: "cut" });
    S.cutsChanged = true; S.sel = { kind: "clip", i: k + 1 };
  });
}
function deleteSelected() {
  if (!S.sel) return toast("Select a clip or a text first.");
  if (S.sel.kind === "text") {
    edit(() => { S.draft.text_overlays.splice(S.sel.i, 1); S.sel = null; S.textSel = null; });
    return;
  }
  if (S.clips.length < 2) return toast("This is the only clip left; trim it instead.");
  const k = S.sel.i, [a, b] = win(k), d = b - a;
  edit(() => {
    S.clips.splice(k, 1);
    // keep texts on the same moments: shift what came after the removed clip
    S.draft.text_overlays = S.draft.text_overlays.map((t) => {
      const s = t.start >= b ? t.start - d : t.start > a ? a : t.start;
      const en = t.end >= b ? t.end - d : t.end > a ? a : t.end;
      return { ...t, start: +s.toFixed(2), end: +en.toFixed(2) };
    }).filter((t) => t.end - t.start >= 0.2);
    S.cutsChanged = true; S.sel = null;
  });
  seek(Math.min(a, total()));
}

// ------------------------------------------------------------ panels
function openTool(name) {
  S.tool = name;
  document.querySelectorAll("#rail button").forEach((b) => b.classList.toggle("on", b.dataset.tool === name));
  document.querySelectorAll(".tool").forEach((t) => (t.hidden = t.dataset.tool !== name));
}

function buildPanels() {
  $("looks").innerHTML = Object.entries(LOOKS).map(([k, [label]]) =>
    `<button data-look="${k}" title="${label}"><div class="sw" style="background:${swatch(k)}"></div><span>${label}</span></button>`).join("");
  $("looks").querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => (S.draft.look.base_look = b.dataset.look))));
  $("sliders").innerHTML = SLIDERS.map(([f, label, min, max, step]) => `<div class="row"><label for="g_${f}">${label}</label>
    <input id="g_${f}" type="range" min="${min}" max="${max}" step="${step}"><output id="o_${f}"></output></div>`).join("");
  SLIDERS.forEach(([f]) => ($("g_" + f).oninput = (e) => edit(() => (S.draft.look[f] = +e.target.value), "look." + f)));
  $("resetGrade").onclick = () => edit(() => (S.draft.look = { ...defaultLook(), base_look: S.draft.look.base_look }));
  $("addBeat").onclick = addBeat;

  $("aspects").innerHTML = Object.keys(ASPECTS).map((k) => {
    const ar = ASPECTS[k] || 16 / 9, w = ar >= 1 ? 22 : 22 * ar, h = ar >= 1 ? 22 / ar : 22;
    return `<button data-ar="${k}"><i style="width:${w}px;height:${h}px"></i>${k === "original" ? "Original" : k}</button>`;
  }).join("");
  $("aspects").querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => (S.draft.reframe.aspect = b.dataset.ar))));
  const bind = (id, path, key, fmtv = (v) => v.toFixed(2)) => {
    $(id).oninput = (e) => edit(() => { const [o, k] = path(); o[k] = +e.target.value; }, key);
    bind.list.push([id, path, fmtv]);
  };
  bind.list = [];
  bind("focus_x", () => [S.draft.reframe, "focus_x"], "fx");
  bind("focus_y", () => [S.draft.reframe, "focus_y"], "fy");
  bind("fade_in", () => [S.draft.transitions, "fade_in"], "fi", (v) => v.toFixed(1) + "s");
  bind("fade_out", () => [S.draft.transitions, "fade_out"], "fo", (v) => v.toFixed(1) + "s");
  bind("sr_min", () => [S.draft.silence_removal, "min_silence_sec"], "srm", (v) => v.toFixed(2) + "s");

  $("speedPresets").innerHTML = [0.5, 0.75, 1, 1.25, 1.5, 2].map((v) => `<button data-sp="${v}">${v}×</button>`).join("");
  $("speedPresets").querySelectorAll("button").forEach((b) => (b.onclick = () => setSpeed(+b.dataset.sp)));
  $("speed").oninput = (e) => setSpeed(+e.target.value, "speed");

  $("a_mute").onchange = (e) => edit(() => (S.draft.audio.mute = e.target.checked));
  $("a_norm").onchange = (e) => edit(() => (S.draft.audio.normalize = e.target.checked));
  $("a_lufs").onchange = (e) => edit(() => (S.draft.audio.target_lufs = +e.target.value));
  $("sr_on").onchange = (e) => {
    edit(() => { S.draft.silence_removal.enabled = e.target.checked; S.clips = S.bounds.map(([s, en]) => newClip(s, en)); S.cutsChanged = false; });
    toast(e.target.checked ? "Pauses will be cut when you render." : "Pause removal off. Render to see the full takes.");
  };

  bind("cap_size", () => [S.draft.captions, "size"], "cs", (v) => v.toFixed(3));
  bind("cap_words", () => [S.draft.captions, "max_words"], "cw", (v) => String(v));
  bind("fx_zoom", () => [S.draft.effects, "zoom"], "zm", (v) => v.toFixed(2) + "×");
  bind("fx_sharpen", () => [S.draft.effects, "sharpen"], "sh");
  bind("a_vol", () => [S.draft.audio, "volume"], "av", (v) => Math.round(v * 100) + "%");
  bind("mu_vol", () => [S.draft.music, "volume"], "mv", (v) => Math.round(v * 100) + "%");
  bind("im_size", () => [S.draft.images[S.imgSel] || {}, "size"], "is" + S.imgSel);
  bind("im_opacity", () => [S.draft.images[S.imgSel] || {}, "opacity"], "io" + S.imgSel);
  S.binds = bind.list;
  const chk = (id, path) => ($(id).onchange = (e) => edit(() => { const [o, k] = path(); o[k] = e.target.checked; }));
  const seg = (id, path) => $(id).querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => { const [o, k] = path(); if (o) o[k] = b.dataset.v; })));
  const swatches = (id, path) => $(id).querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => { const [o, k] = path(); if (o) o[k] = b.dataset.c; })));
  // captions
  chk("cap_on", () => [S.draft.captions, "enabled"]); chk("cap_outline", () => [S.draft.captions, "outline"]);
  chk("cap_box", () => [S.draft.captions, "box"]); chk("cap_upper", () => [S.draft.captions, "uppercase"]);
  seg("cap_pos", () => [S.draft.captions, "position"]);
  swatches("cap_swatches", () => [S.draft.captions, "color"]);
  $("cap_color").oninput = (e) => edit(() => (S.draft.captions.color = e.target.value), "capc");
  $("capGen").onclick = generateCaptions;
  // format and picture
  seg("rf_mode", () => [S.draft.reframe, "mode"]);
  chk("fx_flip", () => [S.draft.effects, "flip"]); chk("fx_stab", () => [S.draft.effects, "stabilize"]);
  // voice and music
  chk("a_denoise", () => [S.draft.audio, "denoise"]); chk("a_enhance", () => [S.draft.audio, "enhance_voice"]);
  chk("mu_duck", () => [S.draft.music, "duck"]);
  $("mu_file").onchange = (e) => edit(() => (S.draft.music.file = e.target.value || null));
  $("musicInput").onchange = async (e) => { const f = e.target.files[0]; e.target.value = ""; const a = await uploadAsset(f); if (a) edit(() => (S.draft.music.file = a.name)); };
  // logos
  $("imgInput").onchange = async (e) => {
    const f = e.target.files[0]; e.target.value = "";
    const a = await uploadAsset(f);
    if (a) edit(() => { S.draft.images.push({ file: a.name, position: "top_right", size: 0.18, opacity: 1, start: 0, end: null }); S.imgSel = S.draft.images.length - 1; });
  };
  seg("im_pos", () => [S.draft.images[S.imgSel], "position"]);
  $("delImg").onclick = () => edit(() => { S.draft.images.splice(S.imgSel, 1); S.imgSel = S.draft.images.length ? 0 : null; });
  for (const id of ["imgDrop", "musicDrop"]) {
    const d = $(id), input = d.querySelector("input");
    d.ondragover = (e) => { e.preventDefault(); d.classList.add("over"); };
    d.ondragleave = () => d.classList.remove("over");
    d.ondrop = (e) => { e.preventDefault(); d.classList.remove("over"); const f = e.dataTransfer.files[0]; if (f) { const dt = new DataTransfer(); dt.items.add(f); input.files = dt.files; input.onchange({ target: input }); } };
  }
  // text style
  seg("tx_font", () => [S.draft.text_overlays[S.textSel], "font"]);
  chk("tx_outline", () => [S.draft.text_overlays[S.textSel] || {}, "outline"]);
  $("tx_anim").onchange = (e) => edit(() => { const t = S.draft.text_overlays[S.textSel]; if (t) t.animation = e.target.value; });

  // selected clip: speed, ramp, transition, order
  const selClip = () => (S.sel?.kind === "clip" ? S.clips[S.sel.i] : null);
  const clipEdit = (fn, key = "") => { const c = selClip(); if (!c) return; edit(() => { fn(c); S.cutsChanged = true; }, key); };
  $("clipSpeedPresets").innerHTML = [0.25, 0.5, 1, 1.5, 2, 4].map((v) => `<button data-sp="${v}">${v}×</button>`).join("");
  $("clipSpeedPresets").querySelectorAll("button").forEach((b) => (b.onclick = () => clipEdit((c) => (c.speed = +b.dataset.sp))));
  $("cl_speed").oninput = (e) => clipEdit((c) => (c.speed = +Math.pow(2, +e.target.value).toFixed(2)), "cls" + S.sel?.i);
  $("cl_ramp").querySelectorAll("button").forEach((b) => (b.onclick = () => clipEdit((c) => {
    c.ramp = b.dataset.v;
    if (c.ramp !== "none" && (c.speed ?? 1) === 1) c.speed = 0.5;       // a ramp needs a speed to ramp to
  })));
  $("cl_trans").innerHTML = Object.entries(TRANSITIONS).map(([k, l]) => `<option value="${k}">${l}</option>`).join("");
  $("cl_trans").onchange = (e) => clipEdit((c) => (c.transition = e.target.value));
  $("cl_tsec").oninput = (e) => clipEdit((c) => (c.transition_sec = +e.target.value), "clt" + S.sel?.i);
  $("transAll").onclick = () => { const c = selClip(); if (!c) return;
    edit(() => { S.clips.forEach((x, k) => { if (k) { x.transition = c.transition; x.transition_sec = c.transition_sec; } }); S.cutsChanged = true; });
    toast(`${TRANSITIONS[c.transition]} between all clips.`); };
  const moveClip = (dir) => {
    const k = S.sel?.i, j = k + dir;
    if (S.sel?.kind !== "clip" || j < 0 || j >= S.clips.length) return;
    edit(() => { [S.clips[k], S.clips[j]] = [S.clips[j], S.clips[k]]; S.sel = { kind: "clip", i: j }; S.cutsChanged = true; });
    seek(win(j)[0]);
  };
  $("clipLeft").onclick = () => moveClip(-1); $("clipRight").onclick = () => moveClip(1);
  $("clipDup").onclick = () => { const k = S.sel?.i; if (S.sel?.kind !== "clip") return;
    edit(() => { S.clips.splice(k + 1, 0, { ...clone(S.clips[k]), transition: "cut" }); S.sel = { kind: "clip", i: k + 1 }; S.cutsChanged = true; }); };
  // camera motion keyframes
  const kfs = () => S.draft.effects.keyframes;
  $("kfAdd").onclick = () => { if (!S.draft) return;
    edit(() => {
      const t = +S.T.toFixed(2), at = kfs().find((k) => Math.abs(k.time - t) < 0.05), cur = motionAt(S.T);
      if (!at) kfs().push({ time: t, zoom: +(kfs().length ? cur.zoom : 1.2).toFixed(2), x: +cur.x.toFixed(2), y: +cur.y.toFixed(2) });
      kfs().sort((a, b) => a.time - b.time);
    });
    if (!kfs().some((k) => k.time !== kfs()[0].time)) toast("Keyframe added. Move the playhead and add another to animate between them.");
  };
  const preset = (a, b) => () => { if (!S.draft) return; edit(() => (S.draft.effects.keyframes = [{ time: 0, zoom: a, x: 0.5, y: 0.5 }, { time: +total().toFixed(2), zoom: b, x: 0.5, y: 0.5 }])); };
  $("kfIn").onclick = preset(1, 1.25); $("kfOut").onclick = preset(1.25, 1);
  // add clips (Media panel)
  $("clipInput").onchange = (e) => { const files = [...e.target.files]; e.target.value = ""; addClips(files); };
  { const d = $("clipDrop");
    d.ondragover = (e) => { e.preventDefault(); d.classList.add("over"); };
    d.ondragleave = () => d.classList.remove("over");
    d.ondrop = (e) => { e.preventDefault(); d.classList.remove("over"); addClips([...e.dataTransfer.files]); }; }

  $("addText").onclick = $("tlText").onclick = addText;
  const tx = (f, conv = (v) => v) => (e) => edit(() => { const t = S.draft.text_overlays[S.textSel]; if (t) t[f] = conv(e.target.value); }, "tx." + f + S.textSel);
  $("tx_text").oninput = tx("text");
  $("tx_start").onchange = tx("start", (v) => clamp(+v, 0, total() - 0.2));
  $("tx_end").onchange = tx("end", (v) => clamp(+v, 0.2, total()));
  $("tx_size").oninput = tx("size", Number);
  $("tx_box").onchange = (e) => edit(() => (S.draft.text_overlays[S.textSel].box = e.target.checked));
  $("tx_color").oninput = tx("color");
  $("tx_swatches").querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => { const t = S.draft.text_overlays[S.textSel]; if (t) t.color = b.dataset.c; })));
  $("tx_pos").querySelectorAll("button").forEach((b) => (b.onclick = () => edit(() => (S.draft.text_overlays[S.textSel].position = b.dataset.v))));
  $("delText").onclick = () => { S.sel = { kind: "text", i: S.textSel }; deleteSelected(); };
}

function setSpeed(v, key = "") {
  const old = speed();
  if (Math.abs(v - old) < 1e-6) return;
  edit(() => {
    S.draft.speed = v; // texts stay on the same moments of the footage
    S.draft.text_overlays.forEach((t) => { t.start = +(t.start * old / v).toFixed(2); t.end = +(t.end * old / v).toFixed(2); });
  }, key);
  S.T = S.T * old / v;
  seek(S.T);
}
function addText() {
  if (!S.draft) return;
  const T = total(), start = Math.min(S.T, Math.max(0, T - 1));
  edit(() => {
    S.draft.text_overlays.push({ text: "Your text", start: +start.toFixed(2), end: +Math.min(T, start + 3).toFixed(2), position: "center", size: 0.07, box: true, color: "#ffffff", font: "sans", outline: false, animation: "none" });
    S.textSel = S.draft.text_overlays.length - 1; S.sel = { kind: "text", i: S.textSel };
  });
  openTool("text");
  $("tx_text").focus(); $("tx_text").select();
}
function addBeat() {
  if (!S.draft) return;
  const src = +draftToSrc(S.T).src.toFixed(2);
  edit(() => {
    const cs = S.draft.color_script;
    if (!cs.length) cs.push({ start: 0, mood: "opening", look: clone(S.draft.look), transition_sec: 1.5 });
    if (src > 0.3 && !cs.some((b) => Math.abs(b.start - src) < 0.3))
      cs.push({ start: src, mood: "new mood", look: { ...clone(S.draft.look), base_look: "warm_film" }, transition_sec: 1.5 });
    cs.sort((a, b) => a.start - b.start);
  });
}

function syncPanels() {
  const d = S.draft, act = document.activeElement;
  const setv = (id, v, out) => { if ($(id) !== act) $(id).value = v; if (out) $(out).textContent = typeof v === "number" ? v.toFixed(2) : v; };
  document.querySelectorAll("#looks button").forEach((b) => b.classList.toggle("on", b.dataset.look === d.look.base_look));
  SLIDERS.forEach(([f]) => setv("g_" + f, d.look[f], "o_" + f));
  for (const [id, path, f] of S.binds) { const [o, k] = path(); if (o?.[k] == null) continue; if ($(id) !== act) $(id).value = o[k]; $(id + "_o").textContent = f(+o[k]); }
  const on = (id, v) => $(id).querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === v || b.dataset.c === v));
  // captions
  const cap = d.captions, words = transcriptWords();
  $("capBody").hidden = !words.length;
  $("capGen").textContent = words.length ? "Regenerate captions" : "Generate captions";
  $("capGen").className = words.length ? "small" : "primary wide";
  $("capStatus").textContent = words.length ? `Transcript: ${words.length} words. Captions follow your cuts automatically.`
    : "Subtitles made from the speech. They follow your cuts automatically.";
  $("cap_on").checked = cap.enabled; $("cap_outline").checked = cap.outline; $("cap_box").checked = cap.box; $("cap_upper").checked = cap.uppercase;
  on("cap_pos", cap.position); on("cap_swatches", cap.color); if ($("cap_color") !== act) $("cap_color").value = cap.color;
  renderCapLines();
  // format, picture, sound
  on("rf_mode", d.reframe.mode); $("fitField").hidden = d.reframe.aspect === "original";
  $("fx_flip").checked = d.effects.flip; $("fx_stab").checked = d.effects.stabilize;
  $("a_denoise").checked = d.audio.denoise; $("a_enhance").checked = d.audio.enhance_voice; $("mu_duck").checked = d.music.duck;
  const audios = S.assets.filter((a) => a.kind === "audio");
  $("mu_file").innerHTML = `<option value="">No music</option>` + audios.map((a) => `<option value="${esc(a.name)}">${esc(a.name)}</option>`).join("");
  $("mu_file").value = d.music.file || ""; $("muBody").hidden = !d.music.file;
  // logos
  if (S.imgSel != null && S.imgSel >= d.images.length) S.imgSel = d.images.length ? 0 : null;
  $("imgList").innerHTML = d.images.map((im, i) => `<div class="item ${S.imgSel === i ? "on" : ""}" data-i="${i}">
    <img src="${assetUrl(im.file)}" alt=""><span>${esc(im.file)}</span><small>${im.position.replace("_", " ")}</small></div>`).join("")
    || `<p class="hint">No logo yet. Uploaded images are placed in a corner; move and size them here.</p>`;
  $("imgList").querySelectorAll(".item").forEach((el) => (el.onclick = () => { S.imgSel = +el.dataset.i; refresh(); }));
  const im = d.images[S.imgSel];
  $("imgEdit").hidden = !im;
  if (im) on("im_pos", im.position);
  document.querySelectorAll("#aspects button").forEach((b) => b.classList.toggle("on", b.dataset.ar === d.reframe.aspect));
  $("focus").hidden = d.reframe.aspect === "original";
  setv("speed", d.speed); $("speed_o").textContent = d.speed.toFixed(2) + "×";
  document.querySelectorAll("#speedPresets button").forEach((b) => b.classList.toggle("on", +b.dataset.sp === d.speed));
  const kept = S.clips.reduce((a, c) => a + c.e - c.s, 0);
  $("speedInfo").textContent = `Length: ${fmt(kept)} of footage plays in ${fmt(total())}.`;
  $("a_mute").checked = d.audio.mute; $("a_norm").checked = d.audio.normalize; $("a_lufs").value = String(d.audio.target_lufs);
  $("sr_on").checked = d.silence_removal.enabled;
  // beats
  const beats = [...d.color_script].map((b, i) => ({ b, i })).sort((x, y) => x.b.start - y.b.start);
  $("beats").innerHTML = beats.length ? beats.map(({ b, i }) => `<div class="beat" data-i="${i}">
      <input value="${esc(b.mood)}" data-f="mood" title="Mood">
      <select data-f="look">${Object.entries(LOOKS).map(([k, [l]]) => `<option value="${k}" ${k === b.look.base_look ? "selected" : ""}>${l}</option>`).join("")}</select>
      <button data-f="del" title="Remove">${ICON_X}</button>
      <small>from ${tc(b.start)} of the footage · blend ${b.transition_sec}s</small></div>`).join("")
    : `<p class="hint">One look for the whole video. Add a mood at the playhead to change the grade along the story.</p>`;
  $("beats").querySelectorAll(".beat").forEach((el) => {
    const i = +el.dataset.i;
    el.querySelector("[data-f=mood]").onchange = (e) => edit(() => (S.draft.color_script[i].mood = e.target.value || "mood"));
    el.querySelector("[data-f=look]").onchange = (e) => edit(() => (S.draft.color_script[i].look.base_look = e.target.value));
    el.querySelector("[data-f=del]").onclick = () => edit(() => { S.draft.color_script.splice(i, 1); if (S.draft.color_script.length === 1) S.draft.color_script = []; });
  });
  // selected clip
  const ck = S.sel?.kind === "clip" ? S.sel.i : null, c = ck != null ? S.clips[ck] : null;
  $("clipNone").hidden = !!c; $("clipEdit").hidden = !c;
  if (c) {
    const csp = c.speed ?? 1;
    $("clipInfo").textContent = `Clip ${ck + 1} of ${S.clips.length} · ${fmt(c.e - c.s)} of footage plays in ${fmt(clipDurK(ck))}`;
    if ($("cl_speed") !== act) $("cl_speed").value = Math.log2(csp);
    $("cl_speed_o").textContent = `${+csp.toFixed(2)}×`;
    document.querySelectorAll("#clipSpeedPresets button").forEach((b) => b.classList.toggle("on", +b.dataset.sp === csp));
    on("cl_ramp", c.ramp || "none");
    $("cl_trans").value = ck ? c.transition || "cut" : "cut"; $("cl_trans").disabled = !ck;
    $("cl_tsec_row").hidden = !ck || c.transition === "cut";
    if ($("cl_tsec") !== act) $("cl_tsec").value = c.transition_sec ?? 0.5;
    $("cl_tsec_o").textContent = `${(+(c.transition_sec ?? 0.5)).toFixed(2)}s`;
    $("transAll").hidden = !ck || S.clips.length < 3;
    $("clipLeft").disabled = !ck; $("clipRight").disabled = ck >= S.clips.length - 1;
  }
  // project clips (Media)
  const pclips = S.project?.clips || [];
  $("clipsBox").hidden = !S.project?.analysis;
  $("clipList").innerHTML = pclips.length > 1 ? pclips.map((pc, i) => `<div class="item clipitem" data-i="${i}"><span>${i + 1}. ${esc(pc.name)}</span>
    <small>${fmt(pc.end - pc.start)}</small></div>`).join("") : `<p class="hint">One clip. Add more videos to edit them together.</p>`;
  $("clipList").querySelectorAll(".item").forEach((el) => (el.onclick = () => {
    const pc = pclips[+el.dataset.i], k = S.clips.findIndex((x) => x.e > pc.start + 0.05 && x.s < pc.end - 0.05);
    if (k >= 0) { selectClip(k); seek(win(k)[0]); } else toast("That clip isn't in the current cut.");
  }));
  // camera keyframes
  const kf = d.effects.keyframes || [];
  if (!$("kfList").contains(act)) {
    $("kfList").innerHTML = kf.map((k, i) => `<div class="kf" data-i="${i}"><button class="small" data-f="go" title="Go to keyframe">${tc(k.time)}</button><span></span>
      <button class="icon" data-f="del" title="Remove keyframe">${ICON_X}</button>
      <div class="sl"><span>Zoom</span><input type="range" min="1" max="3" step="0.01" data-f="zoom" value="${k.zoom}"><span>${(+k.zoom).toFixed(2)}×</span></div>
      <div class="sl"><span>Left–right</span><input type="range" min="0" max="1" step="0.01" data-f="x" value="${k.x}"><span>${Math.round(k.x * 100)}%</span></div>
      <div class="sl"><span>Up–down</span><input type="range" min="0" max="1" step="0.01" data-f="y" value="${k.y}"><span>${Math.round(k.y * 100)}%</span></div></div>`).join("");
    $("kfList").querySelectorAll(".kf").forEach((row) => {
      const i = +row.dataset.i;
      row.querySelector("[data-f=go]").onclick = () => seek(S.draft.effects.keyframes[i].time);
      row.querySelector("[data-f=del]").onclick = () => edit(() => S.draft.effects.keyframes.splice(i, 1));
      row.querySelectorAll("input").forEach((inp) => (inp.oninput = () => {
        edit(() => (S.draft.effects.keyframes[i][inp.dataset.f] = +inp.value), `kf${i}${inp.dataset.f}`);
        inp.nextElementSibling.textContent = inp.dataset.f === "zoom" ? `${(+inp.value).toFixed(2)}×` : `${Math.round(inp.value * 100)}%`;
      }));
    });
  }
  // texts
  $("textList").innerHTML = d.text_overlays.map((t, i) => `<div class="item ${S.textSel === i ? "on" : ""}" data-i="${i}">
    <span>${esc(t.text)}</span><small>${tc(t.start)}–${tc(t.end)}</small></div>`).join("") || `<p class="hint">No text yet.</p>`;
  $("textList").querySelectorAll(".item").forEach((el) => (el.onclick = () => { selectText(+el.dataset.i); seek(d.text_overlays[+el.dataset.i].start + 0.05); }));
  const t = d.text_overlays[S.textSel];
  $("textEdit").hidden = !t;
  if (t) {
    setv("tx_text", t.text); setv("tx_start", t.start); setv("tx_end", t.end); setv("tx_size", t.size, "tx_size_o"); $("tx_box").checked = t.box;
    $("tx_color").value = t.color || "#ffffff";
    $("tx_swatches").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.c === (t.color || "#ffffff")));
    $("tx_pos").querySelectorAll("button").forEach((b) => b.classList.toggle("on", b.dataset.v === t.position));
    on("tx_font", t.font || "sans"); $("tx_outline").checked = !!t.outline; $("tx_anim").value = t.animation || "none";
  }
}

// ------------------------------------------------------------ assets, captions
const assetUrl = (name) => `/api/projects/${S.project.id}/assets/${encodeURIComponent(name)}`;
async function loadAssets() { S.assets = await json(`/api/projects/${S.project.id}/assets`).catch(() => []); }
async function uploadAsset(file) {
  if (!file || !S.project) return null;
  const fd = new FormData(); fd.append("file", file);
  busy(true, `Uploading ${file.name}`);
  try {
    const a = await api(`/api/projects/${S.project.id}/assets`, { method: "POST", body: fd }).then((r) => r.json());
    await loadAssets();
    toast(`${a.name} added.`);
    return a;
  } catch (e) { toast(e.message, true); return null; } finally { busy(false); }
}
const transcriptWords = () => S.project?.analysis?.transcript?.words || [];
function captionLines(words, maxWords = 5, maxGap = 0.8) {   // same grouping as the renderer
  const lines = []; let cur = [];
  for (const w of words) {
    if (cur.length && (cur.length >= maxWords || w.start - cur[cur.length - 1].end > maxGap || /[.!?]$/.test(cur[cur.length - 1].text))) { lines.push(cur); cur = []; }
    cur.push(w);
  }
  if (cur.length) lines.push(cur);
  return lines.map((l) => ({ start: l[0].start, end: l[l.length - 1].end, text: l.map((w) => w.text).join(" "), words: l }));
}
function renderCapLines() {
  const words = transcriptWords();
  if (!words.length) { $("capLines").innerHTML = ""; return; }
  const lines = captionLines(words, 10, 1.2), key = words.length + ":" + (S.capRev || 0);
  if ($("capLines").dataset.key === key) return;            // don't redraw while someone is typing
  $("capLines").dataset.key = key;
  $("capLines").innerHTML = lines.map((l, i) => `<div data-i="${i}"><small>${tc(l.start).slice(0, 5)}</small><span contenteditable="true" spellcheck="true">${esc(l.text)}</span></div>`).join("");
  $("capLines").querySelectorAll("div").forEach((row) => {
    const l = lines[+row.dataset.i];
    row.querySelector("small").onclick = () => seek(srcToDraft(l.start + 0.01));
    const span = row.querySelector("span");
    span.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); span.blur(); } };
    span.onblur = () => { const txt = span.textContent.trim(); if (txt !== l.text) saveLine(l, txt); };
  });
}
async function saveLine(line, text) {
  // replace the words of this line, sharing its time by word length
  const toks = text.split(/\s+/).filter(Boolean), all = transcriptWords();
  const first = all.indexOf(line.words[0]), n = line.words.length;
  const span = line.end - line.start, total = toks.reduce((a, t) => a + t.length + 1, 0) || 1;
  let t = line.start;
  const fresh = toks.map((tok) => { const d = span * (tok.length + 1) / total; const w = { start: +t.toFixed(3), end: +(t + d).toFixed(3), text: tok }; t += d; return w; });
  all.splice(first, n, ...fresh);
  S.capRev = (S.capRev || 0) + 1;
  try { await api(`/api/projects/${S.project.id}/transcript`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ words: all }) }); }
  catch (e) { toast(e.message, true); }
  refresh();
}
async function generateCaptions() {
  if (!S.project) return;
  try {
    const { job } = await json(`/api/projects/${S.project.id}/transcribe`, {});
    const res = await waitJob(job, "Making captions");
    const p = await json(`/api/projects/${S.project.id}`);
    S.project.analysis = p.analysis; S.capRev = (S.capRev || 0) + 1;
    if (S.draft && !S.draft.captions.enabled) edit(() => (S.draft.captions.enabled = true)); else refresh();
    toast(`Captions ready: ${res.words} words.`);
  } catch (e) { if (!stopped(e)) plannerError(e.message); }
}

// ------------------------------------------------------------ preview: frame, text, WebGL grade
const isFit = () => !!ASPECTS[S.draft.reframe.aspect] && S.draft.reframe.mode !== "crop";
function cropRect() {   // the part of the source shown (crop + zoom), like the renderer
  const a = S.project.analysis, W = a.width, H = a.height, ar = ASPECTS[S.draft.reframe.aspect];
  const z = clamp(S.draft.effects?.zoom || 1, 1, 3), fx = S.draft.reframe.focus_x, fy = S.draft.reframe.focus_y;
  let cw = W, ch = H;
  if (ar && S.draft.reframe.mode === "crop") { if (W / H > ar) { cw = H * ar; ch = H; } else { cw = W; ch = W / ar; } }
  cw /= z; ch /= z;
  return { x: (W - cw) * fx, y: (H - ch) * fy, w: cw, h: ch, W, H };
}
const frameAR = () => (isFit() ? ASPECTS[S.draft.reframe.aspect] : (() => { const c = cropRect(); return c.w / c.h; })());
function layoutFrame() {
  if (!S.project?.analysis || !S.draft) return;
  const scr = $("screen"), sw = scr.clientWidth - 24, sh = scr.clientHeight - 24;
  let ar;
  if (S.mode === "edit") ar = frameAR();
  else ar = video.videoWidth ? video.videoWidth / video.videoHeight : 16 / 9;
  let w = sw, h = w / ar;
  if (h > sh) { h = sh; w = h * ar; }
  $("frame").style.width = `${Math.floor(w)}px`; $("frame").style.height = `${Math.floor(h)}px`;
  // whole frame on a background: the picture sits centred inside
  const fit = S.mode === "edit" && isFit(), cs = canvas.style;
  $("frame").classList.toggle("fit", fit);
  $("bgcanvas").style.display = fit && S.draft.reframe.mode === "blur" ? "block" : "none";
  if (fit) {
    const c = cropRect(), car = c.w / c.h;
    let iw = w, ih = w / car;
    if (ih > h) { ih = h; iw = h * car; }
    Object.assign(cs, { width: `${iw}px`, height: `${ih}px`, left: `${(w - iw) / 2}px`, top: `${(h - ih) / 2}px` });
  } else Object.assign(cs, { width: "", height: "", left: "", top: "" });
  const flip = S.mode === "edit" && S.draft.effects?.flip ? "scaleX(-1)" : "";
  cs.transform = flip; $("bgcanvas").style.transform = flip;
}
const FONTS = { sans: "'DejaVu Sans',Arial,sans-serif", serif: "'DejaVu Serif',Georgia,serif", mono: "'DejaVu Sans Mono',Menlo,monospace" };
const CAP_POS = { top: "top:8%", center: "top:50%;transform:translateY(-50%)", lower_third: "bottom:26%", bottom: "bottom:12%" };
// caption lines on the output timeline, per clip, switching at the middle of transitions (like render.py)
function outCaptionLines() {
  const words = transcriptWords(), mw = S.draft.captions.max_words;
  const key = layout.key + "|" + words.length + ":" + mw + ":" + (S.capRev || 0);
  if (S.outCapKey === key) return S.outCapCache;
  const L = layout(), lines = [];
  S.clips.forEach((c, k) => {
    const [lo, hi] = win(k), kept = [];
    for (const w of words) {
      if ((w.start + w.end) / 2 < c.s || (w.start + w.end) / 2 > c.e) continue;
      const a = Math.max(L.starts[k] + srcToLocal(k, Math.max(w.start, c.s)), lo), b = Math.min(L.starts[k] + srcToLocal(k, Math.min(w.end, c.e)), hi);
      if (b - a > 0.03) kept.push({ start: a, end: b, text: w.text });
    }
    lines.push(...captionLines(kept.sort((x, y) => x.start - y.start), mw));
  });
  S.outCapKey = key; S.outCapCache = lines.sort((x, y) => x.start - y.start);
  return S.outCapCache;
}
function drawCaptions() {
  const cap = S.draft.captions, el = $("caps");
  if (!cap.enabled || !transcriptWords().length || S.mode !== "edit") { if (el.innerHTML) el.innerHTML = ""; return; }
  const line = outCaptionLines().find((l) => S.T >= l.start && S.T < l.end + 0.05);
  const key = line ? line.start + JSON.stringify(cap) : "";
  if (el.dataset.key === key) return;
  el.dataset.key = key;
  if (!line) { el.innerHTML = ""; return; }
  const text = cap.uppercase ? line.text.toUpperCase() : line.text;
  el.innerHTML = `<div style="${CAP_POS[cap.position]};font-size:${cap.size * 100}cqh;color:${esc(cap.color)}"><span class="${cap.outline && !cap.box ? "outline-text" : ""}" style="${cap.box ? "background:#00000099" : ""}">${esc(text)}</span></div>`;
}
// camera keyframes: eased zoom/pan of the whole frame (same smoothstep as render.motion_expr)
function motionAt(T) {
  const ks = S.draft?.effects?.keyframes || [];
  if (!ks.length) return { zoom: 1, x: 0.5, y: 0.5 };
  if (T <= ks[0].time) return { ...ks[0] };
  for (let i = 0; i < ks.length - 1; i++) {
    const a = ks[i], b = ks[i + 1];
    if (T < b.time && b.time - a.time > 1e-3) {
      const u = (T - a.time) / (b.time - a.time), e = u * u * (3 - 2 * u);
      return { zoom: a.zoom + (b.zoom - a.zoom) * e, x: a.x + (b.x - a.x) * e, y: a.y + (b.y - a.y) * e };
    }
  }
  return { ...ks[ks.length - 1] };
}
function drawMotion() {
  const st = $("stage"), fx = $("transfx");
  if (S.mode !== "edit" || !S.draft) { st.style.transform = ""; fx.style.opacity = 0; return; }
  const m = motionAt(S.T), z = Math.max(1, m.zoom);
  st.style.transformOrigin = `${clamp(m.x, 0, 1) * 100}% ${clamp(m.y, 0, 1) * 100}%`;
  st.style.transform = z > 1.0005 ? `scale(${z.toFixed(4)})` : "";
  // transitions preview as a quick dip around the switch point (the render has the real effect)
  const L = layout();
  let op = 0, white = false;
  for (let k = 1; k < S.clips.length; k++) {
    if (!L.ov[k]) continue;
    const mid = L.starts[k] + L.ov[k] / 2, h = L.ov[k] / 2, d = Math.abs(S.T - mid);
    if (d < h) { op = Math.max(op, (1 - d / h) * (S.clips[k].transition.startsWith("fade_") ? 1 : 0.55)); white = S.clips[k].transition === "fade_white"; }
  }
  fx.style.background = white ? "#fff" : "#000";
  fx.style.opacity = op.toFixed(3);
}
let musicFile = null;
function syncMusic() {
  const a = $("music"), mu = S.draft.music, want = S.mode === "edit" && mu.file ? assetUrl(mu.file) : null;
  if (want !== musicFile) { musicFile = want; if (want) a.src = want; else { a.pause(); a.removeAttribute("src"); } }
  if (!want) return;
  a.volume = clamp(mu.volume, 0, 1);
  if (!video.paused) {
    const t = a.duration ? S.T % a.duration : S.T;
    if (Math.abs(a.currentTime - t) > 0.3) a.currentTime = t;
    if (a.paused) a.play().catch(() => {});
  } else if (!a.paused) a.pause();
}
function animateTexts() {
  if (!S.textEls) return;
  S.draft.text_overlays.forEach((t, i) => {
    const el = S.textEls[i]; if (!el) return;
    const vis = S.T >= t.start && S.T < t.end; el.hidden = !vis;
    if (!vis) return;
    const a = t.animation || "none", p = clamp((S.T - t.start) / 0.35, 0, 1), q = clamp((t.end - S.T) / 0.35, 0, 1);
    el.style.opacity = a === "none" ? "" : Math.min(p, q);
    let extra = "";
    if (a === "slide_up") extra = ` translateY(${(1 - p) * 0.6}em)`;
    if (a === "pop") extra = ` scale(${0.55 + 0.45 * clamp((S.T - t.start) / 0.22, 0, 1)})`;
    el.style.transform = el.dataset.base + extra;
  });
  if (S.imgEls) S.draft.images.forEach((im, i) => { const el = S.imgEls[i]; if (el) el.hidden = !(S.T >= im.start && (im.end == null || S.T < im.end)); });
}
let bgctx = null;
function drawBlurBg() {
  if (S.mode !== "edit" || !isFit() || S.draft.reframe.mode !== "blur") return;
  const bg = $("bgcanvas"), fr = $("frame");
  const w = Math.max(32, Math.round(fr.clientWidth / 4)), h = Math.max(32, Math.round(fr.clientHeight / 4));
  if (bg.width !== w || bg.height !== h) { bg.width = w; bg.height = h; bgctx = null; }
  bgctx = bgctx || bg.getContext("2d");
  if (!canvas.width) return;
  const k = Math.max(w / canvas.width, h / canvas.height), dw = canvas.width * k, dh = canvas.height * k;
  bgctx.filter = "blur(4px) brightness(0.9)";
  bgctx.drawImage(canvas, (w - dw) / 2, (h - dh) / 2, dw, dh);
}
const POS = { top: "top:8%", center: "top:50%;transform:translate(-50%,-50%)", lower_third: "top:72%", bottom: "bottom:15%" };
function renderTexts() {
  if (!S.draft) return;
  $("texts").innerHTML = S.draft.text_overlays.map((t, i) => `<div data-i="${i}" class="${t.box ? "box" : ""} ${t.outline ? "outline-text" : ""} ${S.textSel === i ? "sel" : ""}"
    style="${POS[t.position] || POS.bottom};font-size:${t.size * 100}cqh;color:${esc(t.color || "#ffffff")};font-family:${FONTS[t.font] || FONTS.sans}">${esc(t.text)}</div>`).join("");
  S.textEls = [...$("texts").children];
  S.textEls.forEach((el, i) => (el.dataset.base = (POS[S.draft.text_overlays[i].position] || "").includes("translate(-50%,-50%)") ? "translate(-50%,-50%)" : "translateX(-50%)"));
  // logos
  $("imgs").innerHTML = S.draft.images.map((im) => {
    const m = 4, pos = { top_left: `left:${m}%;top:${m}%`, top_right: `right:${m}%;top:${m}%`, bottom_left: `left:${m}%;bottom:${m}%`,
      bottom_right: `right:${m}%;bottom:${m}%`, center: "left:50%;top:50%;transform:translate(-50%,-50%)" }[im.position];
    return `<img src="${assetUrl(im.file)}" style="${pos};width:${im.size * 100}%;opacity:${im.opacity}" alt="">`;
  }).join("");
  S.imgEls = [...$("imgs").children];
}

let gl, prog, vidTex, U = {};
const luts = new Map(); // look JSON -> {tex, size, vig} (null while loading)
function initGL() {
  if (gl !== undefined) return !!gl;
  gl = canvas.getContext("webgl2") || null;
  if (!gl) return false;
  const vs = `#version 300 es
    in vec2 p; out vec2 uv;
    void main() { uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }`;
  const fs = `#version 300 es
    precision highp float; precision highp sampler3D;
    uniform sampler2D vid; uniform sampler3D lutA; uniform sampler3D lutB;
    uniform float nA, nB, mixf, vig, fade, grain, seed; uniform bool useLut; uniform vec4 crop;
    in vec2 uv; out vec4 o;
    float hash(vec2 q) { return fract(sin(dot(q, vec2(12.9898, 78.233))) * 43758.5453); }
    void main() {
      vec3 c = texture(vid, crop.xy + uv * crop.zw).rgb;
      if (useLut) {
        vec3 a = texture(lutA, (c * (nA - 1.0) + 0.5) / nA).rgb;
        vec3 b = texture(lutB, (c * (nB - 1.0) + 0.5) / nB).rgb;
        c = mix(a, b, mixf);
        float d = distance(uv, vec2(0.5)) * 1.41421;
        c *= 1.0 - vig * 0.75 * smoothstep(0.35, 1.05, d);
        c += (hash(uv * 977.0 + seed) - 0.5) * grain * 0.12;
      }
      o = vec4(c * fade, 1.0);
    }`;
  const sh = (type, src) => {
    const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  };
  prog = gl.createProgram();
  gl.attachShader(prog, sh(gl.VERTEX_SHADER, vs)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(prog); gl.useProgram(prog);
  const buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const loc = gl.getAttribLocation(prog, "p"); gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
  for (const n of ["vid", "lutA", "lutB", "nA", "nB", "mixf", "vig", "fade", "grain", "seed", "useLut", "crop"]) U[n] = gl.getUniformLocation(prog, n);
  vidTex = gl.createTexture(); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, vidTex);
  for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
  gl.uniform1i(U.vid, 0); gl.uniform1i(U.lutA, 1); gl.uniform1i(U.lutB, 2);
  return true;
}
function ensureLuts() {
  if (!S.draft || !gl) return;
  for (const look of [S.draft.look, ...S.draft.color_script.map((b) => b.look)]) {
    const key = JSON.stringify(look);
    if (!luts.has(key)) { luts.set(key, null); fetchLut(key, look); }
  }
}
async function fetchLut(key, look) {
  try {
    const res = await api("/api/lut", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ look, project: S.project.id, size: 33 }) });
    const buf = new Uint8Array(await res.arrayBuffer()), n = +res.headers.get("X-Lut-Size");
    const tex = gl.createTexture();
    gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_3D, tex);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE],
      [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_R, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_3D, k, v);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGB8, n, n, n, 0, gl.RGB, gl.UNSIGNED_BYTE, buf);
    luts.set(key, { tex, size: n, vig: +res.headers.get("X-Vignette") });
    while (luts.size > 40) { const [k0, v0] = luts.entries().next().value; if (v0) gl.deleteTexture(v0.tex); luts.delete(k0); }
  } catch (e) { luts.delete(key); console.warn("LUT", e); }
}
let lastMain = null;
const lutFor = (look) => luts.get(JSON.stringify(look)) || null;
// Color-script beats in draft time, matching the renderer (blend centred on the beat).
function beatsOut() {
  const T = total(), bs = [...S.draft.color_script].sort((a, b) => a.start - b.start), out = [];
  bs.forEach((b, i) => {
    const t = i ? srcToDraft(b.start) : 0;
    if (i && t >= T - 0.05) return;
    const ramp = i ? Math.min(Math.max(b.transition_sec, 0), Math.max(T - t, 0.04)) : 0;
    out.push({ t, start: i ? Math.max(0, t - ramp / 2) : 0, ramp, look: b.look, mood: b.mood });
  });
  return out;
}
function drawGL() {
  if (!gl || video.readyState < 2 || !video.videoWidth) return;
  const c = cropRect(), cw = Math.round(video.videoWidth * c.w / c.W), ch = Math.round(video.videoHeight * c.h / c.H);
  if (canvas.width !== cw || canvas.height !== ch) { canvas.width = cw; canvas.height = ch; }
  gl.viewport(0, 0, cw, ch);
  gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, vidTex);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, video);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.uniform4f(U.crop, c.x / c.W, 1 - (c.y + c.h) / c.H, c.w / c.W, c.h / c.H);
  // pick the LUT(s): main look, or the two beats being blended
  const main = lutFor(S.draft.look) || lastMain;
  if (lutFor(S.draft.look)) lastMain = main;
  let A = main, B = main, mixf = 0;
  const beats = beatsOut();
  if (beats.length) {
    let k = 0;
    beats.forEach((b, i) => { if (b.start <= S.T) k = i; });
    const cur = beats[k], prev = beats[Math.max(0, k - 1)];
    mixf = cur.ramp ? clamp((S.T - cur.start) / cur.ramp, 0, 1) : 1;
    A = lutFor(prev.look) || main; B = lutFor(cur.look) || main;
  }
  const useLut = !!(A && B) && !S.compare;
  if (useLut) {
    gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_3D, A.tex);
    gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_3D, B.tex);
    gl.uniform1f(U.nA, A.size); gl.uniform1f(U.nB, B.size);
  }
  gl.uniform1i(U.useLut, useLut);
  gl.uniform1f(U.mixf, mixf);
  gl.uniform1f(U.vig, main?.vig || 0);
  gl.uniform1f(U.grain, S.draft.look.grain * S.draft.look.intensity);
  gl.uniform1f(U.seed, video.paused ? 1 : performance.now() % 1000);
  const tr = S.draft.transitions, T = total();
  let f = 1;
  if (tr.fade_in > 0) f = Math.min(f, S.T / tr.fade_in);
  if (tr.fade_out > 0) f = Math.min(f, (T - S.T) / tr.fade_out);
  gl.uniform1f(U.fade, clamp(f, 0, 1));
  gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
}

function setMode(mode, force = false) {
  if (mode === "final" && !S.selected) return toast("Render a version first.");
  if (mode === S.mode && !force) return;
  S.mode = mode; S.playing = false; video.pause(); setPlayIcon(false);
  document.querySelectorAll("#viewSeg button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
  const src = mode === "edit" ? S.proxySrc : `${vbase(S.selected)}/preview.mp4`;
  if (video.getAttribute("src") !== src) video.src = src;
  const live = mode === "edit" && initGL();
  canvas.hidden = !live; video.hidden = live;
  for (const id of ["texts", "imgs", "caps"]) $(id).hidden = mode !== "edit";
  $("compare").hidden = mode !== "edit";
  video.addEventListener("loadeddata", () => { seek(Math.min(S.T, mode === "edit" ? total() : video.duration)); layoutFrame(); }, { once: true });
  refresh();
}

// ------------------------------------------------------------ playback loop
function togglePlay() {
  if (!S.draft) return;
  if (video.paused) {
    if (S.mode === "edit" && S.T >= total() - 0.05) seek(0);
    video.play(); S.playing = true; setPlayIcon(true);
  } else { video.pause(); S.playing = false; setPlayIcon(false); }
}
function tick() {
  requestAnimationFrame(tick);
  if (!S.draft || !S.project) return;
  if (S.mode === "edit") {
    if (!video.seeking) {
      const loc = locateProxy(video.currentTime);
      if (!video.paused) {
        if (loc.end) { video.pause(); S.playing = false; setPlayIcon(false); S.T = total(); }
        else if (loc.jump != null) { video.currentTime = loc.jump; S.T = loc.T; S.playK = loc.k; }   // next clip
        else { S.T = loc.T; S.playK = loc.k; }
        const rate = clamp(speedAt(loc.k, loc.src ?? S.clips[loc.k]?.s ?? 0), 0.0625, 16);
        if (Math.abs(video.playbackRate - rate) > 1e-3) video.playbackRate = rate;     // clip speed and ramps
      } else if (!S.scrubbing && loc.jump == null && !loc.end) S.T = Math.abs(loc.T - S.T) < 0.08 ? S.T : loc.T;
    }
    drawGL(); drawBlurBg(); animateTexts(); drawCaptions(); drawMotion();
  } else if (!video.seeking) {
    drawMotion();
    S.T = video.currentTime;
    if (video.ended) { S.playing = false; setPlayIcon(false); }
  }
  syncMusic();
  showTime();
}

// ------------------------------------------------------------ export
function openExport() {
  if (!S.project) return;
  const v = S.versions.find((x) => x.n === S.selected), dirty = isDirty();
  let body = "";
  if (!v) body = `<p>Nothing rendered yet. ${dirty ? "Render your timeline edit first." : "Use AI edit or make changes on the timeline, then render."}</p>`;
  else {
    const pv = v.preview || {};
    body = `<div class="kv"><span>Version</span><span>v${v.n} · ${esc(v.title)}</span>
      <span>Length</span><span>${pv.output_sec != null ? fmt(pv.output_sec) : "?"}</span>
      <span>Quality</span><span>Full resolution, H.264 MP4</span></div>`;
    const o = S.exportOpts;
    const sel = (id, opts, cur) => `<select id="${id}">${opts.map(([v, l]) => `<option value="${v}" ${String(v) === String(cur) ? "selected" : ""}>${l}</option>`).join("")}</select>`;
    body += `<div class="exportopts">
      <label>Format</label>${sel("ex_format", [["mp4", "MP4 (H.264)"], ["webm", "WebM (VP9)"], ["gif", "GIF (no sound, max 480p)"]], o.format)}
      <label>Resolution</label>${sel("ex_height", [["", "Full"], [2160, "4K (2160p)"], [1080, "1080p"], [720, "720p"], [480, "480p"]], o.height ?? "")}
      <label>Frame rate</label>${sel("ex_fps", [["", "Same as source"], [24, "24 fps"], [25, "25 fps"], [30, "30 fps"], [60, "60 fps"]], o.fps ?? "")}
      <label>Quality</label>${sel("ex_quality", [["high", "High (bigger file)"], ["standard", "Standard"], ["small", "Small file"]], o.quality)}</div>`;
    if (dirty) body += `<div class="note">You have unsaved changes. Export renders them first as a new version.</div>`;
    const done = ["export.mp4", "export.webm", "export.gif"].filter((f) => v.files[f]);
    if (done.length && !dirty) body += `<div class="downloads">
      ${done.map((f, i) => `<a class="btn ${i === 0 ? "primary" : ""}" href="${vbase(v.n)}/${f}" download>Download ${f.split(".")[1].toUpperCase()}</a>`).join("")}
      <a class="btn" href="${vbase(v.n)}/grade.cube" download>LUT (.cube)</a>
      <a class="btn" href="${vbase(v.n)}/plan.json" download>Edit plan</a></div>`;
  }
  $("exportBody").innerHTML = body;
  $("exportGo").hidden = !v && !dirty;
  $("exportGo").textContent = dirty ? "Render & export" : "Export";
  $("exportModal").hidden = false;
  for (const [id, k, num] of [["ex_format", "format"], ["ex_height", "height", 1], ["ex_fps", "fps", 1], ["ex_quality", "quality"]])
    if ($(id)) $(id).onchange = (e) => (S.exportOpts[k] = num ? (e.target.value ? +e.target.value : null) : e.target.value);
}
async function doExport() {
  let n = S.selected;
  if (isDirty()) { n = await renderChanges(); if (!n) return; }
  $("exportGo").disabled = true;
  try {
    const { job } = await json(`${vbase(n)}/export`, S.exportOpts);
    await waitJob(job, "Exporting full quality");
    await openProject(S.project.id, n);
    openExport();
    toast("Export ready.");
  } catch (e) { if (!stopped(e)) toast(e.message, true); } finally { $("exportGo").disabled = S.busy > 0; }
}

async function feedback(verdict) {
  try {
    await json(`${vbase(S.selected)}/feedback`, { verdict });
    S.versions.find((x) => x.n === S.selected).feedback = verdict; renderVersions();
    toast(verdict === "accepted" ? "Thanks! Marked as a good edit." : "Noted. Marked as a bad edit.");
  } catch (e) { toast(e.message, true); }
}
async function savePreset() {
  const name = prompt("Preset name (e.g. My Brand Look):");
  if (!name) return;
  try { await json(`${vbase(S.selected)}/preset`, { name }); toast(`Preset "${name}" saved. Mention it in a prompt to reuse it.`); }
  catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------ wiring
async function init() {
  buildPanels();
  setPlayIcon(false);
  await Promise.all([loadPlanners(), loadSettings()]);
  $("settingsBtn").onclick = openSettings;
  document.querySelectorAll(".key-alert-btn").forEach((b) => (b.onclick = openSettings));
  $("settingsX").innerHTML = ICON_X;
  $("settingsX").onclick = $("settingsClose").onclick = () => ($("settingsModal").hidden = true);
  $("settingsSave").onclick = async () => { if (await saveSettings()) { $("settingsModal").hidden = true; toast("Settings saved."); } };
  document.querySelectorAll("[data-test]").forEach((b) => (b.onclick = () => testService(b.dataset.test)));
  document.querySelectorAll("[data-clear]").forEach((b) => (b.onclick = async () => {
    const svc = b.closest(".set").querySelector("[data-test]").dataset.test;
    $("in-" + svc).value = "";
    if (await saveSettings({ [b.dataset.clear]: "" })) { await openSettings(); setResult(svc, "Removed.", true); }
  }));
  $("alertClose").onclick = () => ($("alertModal").hidden = true);
  $("alertAction").onclick = openSettings;
  $("suggest").innerHTML = SUGGESTIONS.map((s) => `<button>${esc(s)}</button>`).join("");
  $("suggest").querySelectorAll("button").forEach((b) => (b.onclick = () => { $("prompt").value = b.textContent; $("prompt").focus(); }));
  for (const id of ["fileInput", "fileInput2", "fileInput3"]) $(id).onchange = (e) => { upload(e.target.files[0]); e.target.value = ""; };
  for (const id of ["drop", "drop2"]) {
    const d = $(id);
    d.ondragover = (e) => { e.preventDefault(); d.classList.add("over"); };
    d.ondragleave = () => d.classList.remove("over");
    d.ondrop = (e) => { e.preventDefault(); d.classList.remove("over"); upload(e.dataTransfer.files[0]); };
  }
  document.querySelectorAll("#rail button").forEach((b) => (b.onclick = () => openTool(b.dataset.tool)));
  document.querySelectorAll("#viewSeg button").forEach((b) => (b.onclick = () => setMode(b.dataset.mode)));
  $("projBtn").onclick = (e) => { e.stopPropagation(); $("projMenu").hidden = !$("projMenu").hidden; };
  document.addEventListener("click", (e) => { if (!e.target.closest(".proj")) $("projMenu").hidden = true; });
  $("verSel").onchange = (e) => { if (confirmDiscard()) loadVersion(+e.target.value); else e.target.value = S.selected; };
  $("send").onclick = () => (S.job?.ai ? stopJob() : sendEdit());
  $("stopBtn").onclick = stopJob;
  $("prompt").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) sendEdit(); };
  $("renderBtn").onclick = renderChanges;
  $("discard").onclick = () => { if (confirm("Discard unsaved changes?")) loadVersion(S.selected); };
  $("undo").onclick = undo; $("redo").onclick = redo;
  $("exportBtn").onclick = openExport; $("exportClose").onclick = () => ($("exportModal").hidden = true); $("exportGo").onclick = doExport;
  $("exportModal").onclick = (e) => { if (e.target.id === "exportModal") $("exportModal").hidden = true; };
  $("up").onclick = () => feedback("accepted"); $("down").onclick = () => feedback("rejected"); $("preset").onclick = savePreset;
  $("applyJson").onclick = () => {
    try { const p = normalize(JSON.parse($("planJson").value)); edit(() => (S.draft = p)); toast("Applied. Cuts in the JSON take effect when you render."); }
    catch (e) { toast("Plan JSON is not valid: " + e.message, true); }
  };
  $("play").onclick = togglePlay;
  $("toStart").onclick = () => seek(0);
  $("stepBack").onclick = () => seek(S.T - 1 / 30); $("stepFwd").onclick = () => seek(S.T + 1 / 30);
  const cmp = $("compare");
  cmp.onpointerdown = () => (S.compare = true); cmp.onpointerup = cmp.onpointerleave = () => (S.compare = false);
  $("splitBtn").onclick = split; $("delBtn").onclick = deleteSelected;
  $("zoom").oninput = (e) => setZoom(+e.target.value);
  $("zoomIn").onclick = () => { $("zoom").value = Math.min(100, +$("zoom").value + 15); setZoom(+$("zoom").value); };
  $("zoomOut").onclick = () => { $("zoom").value = Math.max(0, +$("zoom").value - 15); setZoom(+$("zoom").value); };
  $("zoomFit").onclick = zoomFit;
  $("tlInner").addEventListener("pointerdown", onTimelineDown);
  window.addEventListener("resize", () => { layoutFrame(); if (+$("zoom").value === 0) zoomFit(); else renderTimeline(); });
  window.addEventListener("beforeunload", (e) => { if (isDirty()) e.preventDefault(); });
  document.addEventListener("keydown", (e) => {
    if (e.target.closest("input, textarea, select") && e.key !== "Escape") return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); redo(); return; }
    if (mod) return;
    const k = e.key;
    if (k === " ") { e.preventDefault(); togglePlay(); }
    else if (k === "s" || k === "S") split();
    else if (k === "t" || k === "T") addText();
    else if (k === "Delete" || k === "Backspace") { e.preventDefault(); deleteSelected(); }
    else if (k === "ArrowLeft") seek(S.T - (e.shiftKey ? 1 : 1 / 30));
    else if (k === "ArrowRight") seek(S.T + (e.shiftKey ? 1 : 1 / 30));
    else if (k === "Home") seek(0);
    else if (k === "End") seek(total());
    else if (k === "Escape") { for (const m of ["exportModal", "settingsModal", "alertModal"]) $(m).hidden = true; selectClip(null); }
  });
  renderTimeline();
  requestAnimationFrame(tick);
  const list = await loadProjects();
  if (list.length) await openProject(list[0].id); else openTool("media");
}
init().catch((e) => toast(e.message, true));
