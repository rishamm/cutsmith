// Cutsmith web client: plain JS, no build step.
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

const state = { project: null, versions: [], selected: null, plan: null, mode: "version", busy: 0 };

const LOOKS = ["none", "natural", "teal_orange", "warm_film", "cool_cinematic", "bleach_bypass", "noir",
  "moody_green", "pastel_dream", "vibrant_pop", "vintage_fade", "golden_hour"];
const SLIDERS = [ // field, label, min, max, step
  ["intensity", "Intensity", 0, 1, 0.01], ["exposure", "Exposure", -2, 2, 0.05],
  ["contrast", "Contrast", 0.5, 1.6, 0.01], ["saturation", "Saturation", 0, 1.6, 0.01],
  ["temperature", "Temperature", -1, 1, 0.01], ["tint", "Tint", -1, 1, 0.01],
  ["fade", "Fade", 0, 0.3, 0.01], ["vignette", "Vignette", 0, 1, 0.01], ["grain", "Grain", 0, 1, 0.01],
];
const SUGGESTIONS = ["Turn this into a TikTok, cut the pauses", "Tell it as a story, go from cold to warm",
  "Cinematic teal & orange, fade in and out", "Black and white, gritty, with grain", "Make a 30 second highlight reel"];

// ------------------------------------------------------------ UI helpers
function toast(msg, err = false) {
  const t = $("toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), err ? 7000 : 3500);
}
function busy(on, text = "") {
  state.busy += on ? 1 : -1;
  $("status").hidden = state.busy <= 0;
  if (text) $("statusText").textContent = text;
  $("send").disabled = state.busy > 0;
}
async function waitJob(jid, label) {
  busy(true, label);
  try {
    for (;;) {
      const j = await json(`/api/jobs/${jid}`);
      if (j.message) $("statusText").textContent = j.message;
      if (j.status === "done") return j.result;
      if (j.status === "error") throw new Error(j.error);
      await new Promise((r) => setTimeout(r, 700));
    }
  } finally { busy(false); }
}
const fmt = (s) => (s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${(+s).toFixed(1)}s`);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// ------------------------------------------------------------ projects
async function loadProjects() {
  const list = await json("/api/projects");
  $("projects").innerHTML = list.map((p) => `
    <li data-id="${p.id}" class="${state.project?.id === p.id ? "on" : ""}">
      <span>${esc(p.name)}</span><small>${p.versions} v</small></li>`).join("") ||
    `<li class="muted">No projects yet</li>`;
  document.querySelectorAll("#projects li[data-id]").forEach((li) => (li.onclick = () => openProject(li.dataset.id)));
}

async function uploadChunked(file) {
  // Big files go up in pieces so tunnels/proxies with request-size limits don't reject them.
  const init = await json("/api/uploads", { filename: file.name, size: file.size });
  const mb = (n) => (n / 1048576).toFixed(0);
  for (let i = 0; i < init.chunks; i++) {
    const blob = file.slice(i * init.chunk_size, Math.min(file.size, (i + 1) * init.chunk_size));
    for (let attempt = 1; ; attempt++) {
      try {
        await api(`/api/uploads/${init.upload_id}/${i}`, { method: "PUT", body: blob,
          headers: { "Content-Type": "application/octet-stream" } });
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
  return json(`/api/uploads/${init.upload_id}/complete`, {});
}

async function upload(file) {
  if (!file) return;
  busy(true, `Uploading ${file.name}`);
  let res;
  try { res = await uploadChunked(file); }
  catch (e) { busy(false); return toast(e.message, true); }
  busy(false);
  await loadProjects();
  await openProject(res.id);
  try { await waitJob(res.job, "Analyzing footage"); await openProject(res.id); toast("Ready. Describe your edit."); }
  catch (e) { toast(e.message, true); }
}

async function openProject(id, selectN = null) {
  const p = await json(`/api/projects/${id}`);
  state.project = p; state.versions = p.versions;
  $("empty").hidden = true; $("playerWrap").hidden = false; $("panel").hidden = false;
  $("projectTitle").textContent = p.name;
  renderChips(p.analysis);
  renderVersions();
  loadProjects();
  const pick = selectN ?? (p.versions.length ? p.versions[p.versions.length - 1].n : null);
  if (pick) await selectVersion(pick); else { state.selected = null; $("detail").hidden = true; setMode("live"); }
}

function renderChips(a) {
  if (!a) { $("chips").innerHTML = `<span class="chip">Analyzing…</span>`; return; }
  const c = [["Length", fmt(a.duration)], ["Size", `${a.width}×${a.height}`], ["Scene cuts", a.scenes.length]];
  if (a.has_audio) c.push(["Pauses", fmt(a.silence_total_sec || 0)], ["Loudness", `${a.loudness_lufs ?? "?"} LUFS`]);
  if (a.color?.luma != null) c.push(["Brightness", `${Math.round(a.color.luma * 100)}%`]);
  $("chips").innerHTML = c.map(([k, v]) => `<span class="chip">${k} <b>${esc(v)}</b></span>`).join("");
}

// ------------------------------------------------------------ versions
function renderVersions() {
  const vs = [...state.versions].reverse();
  $("versions").innerHTML = vs.map((v) => {
    const fb = v.feedback ? `<span class="badge ${v.feedback === "accepted" ? "good" : "bad"}">${v.feedback === "accepted" ? "👍" : "👎"}</span>` : "";
    const cost = v.usage?.cost_usd ? ` · $${v.usage.cost_usd}` : "";
    const out = v.preview ? ` · ${fmt(v.preview.output_sec)} · ${v.preview.size}` : "";
    const warn = v.warnings?.length ? `<div class="warn">⚠ ${v.warnings.length} fix${v.warnings.length > 1 ? "es" : ""} applied by checker</div>` : "";
    return `<div class="vcard ${state.selected === v.n ? "on" : ""}" data-n="${v.n}">
      <div class="t"><span>v${v.n} · ${esc(v.title)}</span>${fb}</div>
      <div class="meta">${esc(v.planner)}${out}${cost}${v.files["export.mp4"] ? " · exported" : ""}</div>
      ${v.prompt ? `<div class="why"><span class="muted">“${esc(v.prompt.slice(0, 110))}”</span></div>` : ""}
      <div class="why">${esc(v.rationale)}</div>${warn}</div>`;
  }).join("") || `<p class="muted">No versions yet. Describe an edit above.</p>`;
  document.querySelectorAll(".vcard").forEach((el) => (el.onclick = () => selectVersion(+el.dataset.n)));
}

async function selectVersion(n) {
  state.selected = n;
  const base = `/api/projects/${state.project.id}/versions/${n}`;
  state.plan = await json(`${base}/plan.json`);
  renderVersions();
  $("detail").hidden = false;
  $("planJson").value = JSON.stringify(state.plan, null, 2);
  fillGrade(state.plan.look);
  const v = state.versions.find((x) => x.n === n);
  $("dlVideo").href = v.files["export.mp4"] ? `${base}/export.mp4` : `${base}/preview.mp4`;
  $("dlVideo").textContent = v.files["export.mp4"] ? "⬇ Video (full)" : "⬇ Video (preview)";
  $("dlCube").href = `${base}/grade.cube`; $("dlPlan").href = `${base}/plan.json`;
  $("modeVersion").disabled = false;
  setMode("version");
}

// ------------------------------------------------------------ edit
async function sendEdit() {
  const prompt = $("prompt").value.trim();
  if (!prompt) return toast("Describe the edit you want first.", true);
  const body = { prompt, planner: $("planner").value || null, variants: +$("variants").value,
    parent: $("revise").checked ? state.selected : null };
  try {
    const { job } = await json(`/api/projects/${state.project.id}/edit`, body);
    const res = await waitJob(job, "Planning the edit");
    await openProject(state.project.id, res.versions[0]);
    toast(`Created ${res.versions.map((n) => "v" + n).join(", ")}`);
  } catch (e) { toast(e.message, true); }
}

function currentPlanFromUI() {
  if (!$("tab-plan").hidden) return JSON.parse($("planJson").value);
  const plan = structuredClone(state.plan);
  plan.look = { ...plan.look, ...readGrade() };
  return plan;
}

async function saveVersion() {
  let plan;
  try { plan = currentPlanFromUI(); } catch (e) { return toast("Plan JSON is not valid: " + e.message, true); }
  plan.title = plan.title.replace(/ \(adjusted\)$/, "") + " (adjusted)";
  try {
    const { job } = await json(`/api/projects/${state.project.id}/versions`,
      { plan, parent: state.selected, note: "manual adjustment in web editor" });
    const res = await waitJob(job, "Rendering your version");
    await openProject(state.project.id, res.versions[0]);
    toast(`Saved as v${res.versions[0]}`);
  } catch (e) { toast(e.message, true); }
}

async function exportVersion() {
  const n = state.selected;
  try {
    const { job } = await json(`/api/projects/${state.project.id}/versions/${n}/export`, {});
    await waitJob(job, "Exporting full quality");
    await openProject(state.project.id, n);
    toast("Export ready. Use ⬇ Video (full).");
  } catch (e) { toast(e.message, true); }
}

async function feedback(verdict) {
  try {
    await json(`/api/projects/${state.project.id}/versions/${state.selected}/feedback`, { verdict });
    await openProject(state.project.id, state.selected);
    toast(verdict === "accepted" ? "Thanks! Marked as a good edit." : "Noted. Marked as a bad edit.");
  } catch (e) { toast(e.message, true); }
}

async function savePreset() {
  const name = prompt("Preset name (e.g. My Brand Look):");
  if (!name) return;
  try {
    await json(`/api/projects/${state.project.id}/versions/${state.selected}/preset`, { name });
    toast(`Preset "${name}" saved. Mention it in a prompt to reuse it.`);
  } catch (e) { toast(e.message, true); }
}

// ------------------------------------------------------------ grade panel
function buildGradePanel() {
  $("g_base_look").innerHTML = LOOKS.map((l) => `<option value="${l}">${l.replace(/_/g, " ")}</option>`).join("");
  $("sliders").innerHTML = SLIDERS.map(([f, label, min, max, step]) => `
    <div class="row"><label for="g_${f}">${label}</label>
      <input id="g_${f}" type="range" min="${min}" max="${max}" step="${step}"><output id="o_${f}"></output></div>`).join("");
  const onChange = () => { SLIDERS.forEach(([f]) => ($("o_" + f).textContent = (+$("g_" + f).value).toFixed(2))); setMode("live"); queueLut(); };
  $("g_base_look").onchange = onChange;
  SLIDERS.forEach(([f]) => ($("g_" + f).oninput = onChange));
}
function fillGrade(look) {
  $("g_base_look").value = look.base_look;
  SLIDERS.forEach(([f]) => { $("g_" + f).value = look[f]; $("o_" + f).textContent = (+look[f]).toFixed(2); });
}
function readGrade() {
  const g = { base_look: $("g_base_look").value };
  SLIDERS.forEach(([f]) => (g[f] = +$("g_" + f).value));
  return g;
}

// ------------------------------------------------------------ player + live WebGL grade
const video = $("video"), canvas = $("canvas");
let gl, prog, vidTex, lutTex, lutSize = 33, vignette = 0, hasLut = false;

function setMode(mode) {
  state.mode = mode;
  $("modeVersion").classList.toggle("on", mode === "version");
  $("modeLive").classList.toggle("on", mode === "live");
  const pid = state.project.id;
  if (mode === "version" && state.selected) {
    canvas.hidden = true; video.hidden = false; $("liveControls").hidden = true;
    const src = `/api/projects/${pid}/versions/${state.selected}/preview.mp4`;
    if (!video.src.endsWith(src)) { video.src = src; }
    $("playerLabel").textContent = `Rendered preview of v${state.selected}`;
  } else {
    state.mode = "live";
    $("modeLive").classList.add("on"); $("modeVersion").classList.remove("on");
    const src = `/api/projects/${pid}/source`;
    if (!video.src.endsWith(src)) { video.src = src; }
    video.hidden = true; $("liveControls").hidden = false;
    $("playerLabel").textContent = "Original footage with the grade applied live (cuts and crop appear after saving)";
    if (!initGL()) { canvas.hidden = true; video.hidden = false; $("playerLabel").textContent = "Live preview needs WebGL2"; return; }
    canvas.hidden = false;
    queueLut();
  }
}

function initGL() {
  if (gl) return true;
  gl = canvas.getContext("webgl2", { preserveDrawingBuffer: true });
  if (!gl) return false;
  const vs = `#version 300 es
    in vec2 p; out vec2 uv;
    void main() { uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }`;
  const fs = `#version 300 es
    precision highp float; precision highp sampler3D;
    uniform sampler2D vid; uniform sampler3D lut; uniform float n; uniform float vig; uniform bool useLut;
    in vec2 uv; out vec4 o;
    void main() {
      vec3 c = texture(vid, uv).rgb;
      if (useLut) {
        c = texture(lut, (c * (n - 1.0) + 0.5) / n).rgb;
        float d = distance(uv, vec2(0.5)) * 1.41421;
        c *= 1.0 - vig * 0.75 * smoothstep(0.35, 1.05, d);
      }
      o = vec4(c, 1.0);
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
  vidTex = gl.createTexture(); gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, vidTex);
  for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
  lutTex = gl.createTexture(); gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_3D, lutTex);
  for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR],
    [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_R, gl.CLAMP_TO_EDGE]])
    gl.texParameteri(gl.TEXTURE_3D, k, v);
  gl.uniform1i(gl.getUniformLocation(prog, "vid"), 0);
  gl.uniform1i(gl.getUniformLocation(prog, "lut"), 1);
  requestAnimationFrame(draw);
  return true;
}

function draw() {
  if (state.mode === "live" && video.readyState >= 2 && video.videoWidth) {
    if (canvas.width !== video.videoWidth) { canvas.width = video.videoWidth; canvas.height = video.videoHeight; }
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.activeTexture(gl.TEXTURE0);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, video);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.uniform1f(gl.getUniformLocation(prog, "n"), lutSize);
    gl.uniform1f(gl.getUniformLocation(prog, "vig"), vignette);
    gl.uniform1i(gl.getUniformLocation(prog, "useLut"), hasLut && !$("compare").checked);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    if (video.duration) $("seekLive").value = Math.round((video.currentTime / video.duration) * 1000);
  }
  requestAnimationFrame(draw);
}

let lutTimer, lutSeq = 0;
function queueLut() { clearTimeout(lutTimer); lutTimer = setTimeout(fetchLut, 40); }
async function fetchLut() {
  if (!gl || !state.project) return;
  const seq = ++lutSeq;
  const look = state.plan ? { ...state.plan.look, ...readGrade() } : readGrade();
  try {
    const res = await api("/api/lut", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ look, project: state.project.id, size: 33 }) });
    const buf = new Uint8Array(await res.arrayBuffer());
    if (seq !== lutSeq) return; // a newer slider value is on its way
    lutSize = +res.headers.get("X-Lut-Size"); vignette = +res.headers.get("X-Vignette");
    gl.activeTexture(gl.TEXTURE1);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGB8, lutSize, lutSize, lutSize, 0, gl.RGB, gl.UNSIGNED_BYTE, buf);
    hasLut = true;
  } catch (e) { console.warn("LUT", e); }
}

// ------------------------------------------------------------ wiring
async function init() {
  buildGradePanel();
  const planners = await json("/api/planners");
  $("planner").innerHTML = planners.map((p) => `<option value="${p.spec}">${esc(p.label)}</option>`).join("");
  $("suggest").innerHTML = SUGGESTIONS.map((s) => `<button>${esc(s)}</button>`).join("");
  $("suggest").querySelectorAll("button").forEach((b) => (b.onclick = () => { $("prompt").value = b.textContent; $("prompt").focus(); }));
  $("fileInput").onchange = (e) => upload(e.target.files[0]);
  const drop = $("drop");
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); upload(e.dataTransfer.files[0]); };
  $("send").onclick = sendEdit;
  $("prompt").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) sendEdit(); };
  $("saveVersion").onclick = saveVersion; $("export").onclick = exportVersion;
  $("up").onclick = () => feedback("accepted"); $("down").onclick = () => feedback("rejected");
  $("preset").onclick = savePreset;
  $("modeVersion").onclick = () => setMode("version"); $("modeLive").onclick = () => setMode("live");
  $("playLive").onclick = () => { if (video.paused) { video.play(); $("playLive").textContent = "❚❚ Pause"; } else { video.pause(); $("playLive").textContent = "▶ Play"; } };
  $("seekLive").oninput = (e) => { if (video.duration) video.currentTime = (e.target.value / 1000) * video.duration; };
  document.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => {
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
    $("tab-grade").hidden = b.dataset.tab !== "grade"; $("tab-plan").hidden = b.dataset.tab !== "plan";
    if (b.dataset.tab === "plan" && state.plan) {
      const p = structuredClone(state.plan); p.look = { ...p.look, ...readGrade() };
      $("planJson").value = JSON.stringify(p, null, 2);
    }
  }));
  await loadProjects();
}
init().catch((e) => toast(e.message, true));
