"use strict";
const $ = id => document.getElementById(id);
let state = {devices: []}, themes = [], selected = null;
let statusRequest = 0, previewFrame = -1, previewURL = "", previewVersion = 0;
let stopped = false, toastTimer;
let petBusy = false;
let rateHistory = new Map();
const chartWindow = 60000;

function device() { return state.devices[selected]; }
function message(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 4000);
}
async function api(path, body) {
  const headers = {"Content-Type":"application/json", "X-LCDMUSE-Token":document.querySelector('meta[name="lcdmuse-token"]').content};
  const response = await fetch("/api/" + path, body === undefined ? {cache:"no-store"} :
    {method:"POST", headers, body:JSON.stringify(body)});
  const result = await response.json();
  if (!response.ok || result.ok === false && !result.cancelled) throw Error(result.error || "请求失败");
  return result;
}
function action(element, handler, event = "click") {
  element.addEventListener(event, async e => {
    try { await handler(e); } catch (error) { message(error.message); }
  });
}
function resetPreview() {
  previewVersion++;
  previewFrame = -1;
  $("screen").textContent = device() ? "等待首帧…" : "没有连接的屏幕";
  $("expand").disabled = true;
  $("zoom").querySelector("img").removeAttribute("src");
  if (previewURL) URL.revokeObjectURL(previewURL);
  previewURL = "";
}
async function refreshPreview() {
  if (stopped) return;
  const d = device(), version = previewVersion, start = performance.now();
  let delay = 750;
  try {
    if (!document.hidden && d && d.frames > 0 && (d.running && !d.paused || d.frames !== previewFrame)) {
      delay = 1000 / Math.min(15, Math.max(2, (d.fps || 3) * 1.6));
      const response = await fetch("/api/preview?i=" + selected + "&format=jpeg&after=" + previewFrame, {cache:"no-store"});
      if (response.status === 200 && version === previewVersion) {
        const url = URL.createObjectURL(await response.blob());
        const image = new Image();
        image.alt = d.alias + "的当前画面";
        image.src = url;
        try { await image.decode(); } catch (error) { URL.revokeObjectURL(url); throw error; }
        if (version !== previewVersion) { URL.revokeObjectURL(url); return; }
        $("screen").replaceChildren(image);
        if ($("zoom").open) $("zoom").querySelector("img").src = url;
        if (previewURL) URL.revokeObjectURL(previewURL);
        previewURL = url;
        previewFrame = Number(response.headers.get("X-LCDMUSE-Frame"));
        $("expand").disabled = false;
      }
    }
  } catch { delay = 1000; }
  finally { if (!stopped) setTimeout(refreshPreview, Math.max(15, delay - (performance.now() - start))); }
}
function pushRate(d) { return d?.running && !d.paused ? d.fps || 0 : 0; }
function recordRates(devices) {
  const now = performance.now();
  const next = new Map();
  for (const d of devices) {
    let points = (rateHistory.get(d.plugin) || []).filter(p => p.time >= now - chartWindow);
    if (points.length && d.frames < points.at(-1).frames) points = [];
    if (!points.length || now - points.at(-1).time >= 900) {
      points.push({time:now, fps:pushRate(d), frames:d.frames});
    }
    next.set(d.plugin, points);
  }
  rateHistory = next;
}
function drawChart(d) {
  const now = performance.now();
  const samples = (rateHistory.get(d?.plugin) || []).filter(p => p.time >= now - chartWindow);
  const peak = Math.max(0, ...samples.map(s => s.fps)), scale = Math.max(1, peak);
  const first = samples[0], last = samples.at(-1);
  const average = samples.length > 1 ? ((last.frames - first.frames) * 1000 / (last.time - first.time)).toFixed(1) : "—";
  $("peak").textContent = samples.length ? "平均 " + average + " · 峰值 " + peak.toFixed(1) : "";
  const c = $("chart"), g = c.getContext("2d");
  g.clearRect(0, 0, c.width, c.height);
  g.strokeStyle = "#d7d8ce";
  g.beginPath(); g.moveTo(0, c.height-2); g.lineTo(c.width, c.height-2); g.stroke();
  g.strokeStyle = "#627853"; g.lineWidth = 2; g.beginPath();
  samples.forEach((s,i) => {
    const x = c.width * (1 - (now - s.time)/chartWindow), y = c.height-3 - s.fps/scale*(c.height-8);
    if (i === 0 || s.time - samples[i-1].time > 5000) g.moveTo(x,y); else g.lineTo(x,y);
  });
  g.stroke();
}
function render() {
  const devices = state.devices, d = device();
  const signature = JSON.stringify(devices.map(x => x.alias));
  if ($("device").dataset.list !== signature) {
    const options = devices.map((x,i) => new Option(x.alias || x.plugin, i));
    $("device").replaceChildren(...(options.length ? options : [new Option("未发现设备","")]));
    $("device").dataset.list = signature;
  }
  $("device").value = d ? String(selected) : "";
  $("device").disabled = !d;
  for (const id of ["pause","rate","rename"]) $(id).disabled = !d;
  $("ver").textContent = "v" + state.version;
  $("status").textContent = d?.error || (d?.paused ? "已暂停" : d?.running ? "正在推帧" : "未连接");
  $("status").dataset.paused = String(!d?.running || d.paused || !!d.error);
  $("previewtitle").textContent = d?.frames > 0 && (!d.running || d.paused) ? "最后推送的画面" : "屏幕预览";
  $("screen").title = "控制台预览最多每秒取样 15 次；下方数值统计驱动实际完成的写入";
  $("pause").textContent = d?.paused ? "继续推帧" : "暂停推帧";
  $("pet").setAttribute("aria-checked", String(!!d?.pet));
  $("pet").disabled = !d || petBusy;
  const picker = $("petChoice");
  picker.disabled = !d || petBusy || !picker.options[0]?.value;
  if (!petBusy) picker.value = d?.pet || state.default_pet || "";
  $("scene").textContent = d ? themes.find(t => t.id === d.theme)?.name || d.theme || "测试卡" : "—";
  $("geometry").textContent = d?.size?.[0] ? d.size.join(" × ") : "";
  $("screen").style.aspectRatio = d?.size?.[0] && d.size[1] ? d.size.join(" / ") : "2";
  $("fps").textContent = d ? pushRate(d).toFixed(1) : "—";
  drawChart(d);
  const rate = String(d?.target_fps ?? "auto");
  if (![...$("rate").options].some(o => o.value === rate)) $("rate").add(new Option(rate + " FPS", rate), $("rate").lastElementChild);
  $("rate").value = rate;
  $("bg").textContent = state.background?.split(/[\\/]/).pop() || "主题自带";
  $("config").textContent = state.config_path;
  $("drivers").textContent = state.user_drivers;
  $("frames").textContent = d ? d.frames.toLocaleString() + " 帧" : "—";
  $("driver").textContent = d?.plugin || "—";
  $("model").textContent = d?.device || "—";
  $("mcp").textContent = devices.length + " 台设备 · MCP " + (state.mcp.ready ? "就绪" : "未就绪");
  for (const b of $("choices").children) {
    const on = !!d && b.dataset.id === d.theme;
    b.disabled = !d;
    b.setAttribute("aria-pressed", String(on));
    b.querySelector(".check").hidden = !on;
  }
}
async function refresh() {
  const id = ++statusRequest;
  const update = await api("status");
  if (id !== statusRequest || stopped) return;
  const previous = device()?.plugin;
  state = update;
  recordRates(state.devices);
  const previousIndex = state.devices.findIndex(d => d.plugin === previous);
  selected = previousIndex >= 0 ? previousIndex : (state.devices[state.selected] ? state.selected : 0);
  if (previous !== device()?.plugin) resetPreview();
  render();
}
async function poll() {
  if (stopped) return;
  try { await refresh(); } catch { $("status").textContent = "本地服务已断开"; }
  if (!stopped) setTimeout(poll, document.hidden ? 3000 : 1000);
}
async function loadPets() {
  const {choices} = await api("pets");
  const options = Object.entries(choices).map(([id, label]) => new Option(label, id));
  $("petChoice").replaceChildren(...(options.length ? options : [new Option("未找到桌宠", "")]));
  if (state.version) render();
}
async function loadThemes() {
  const data = await api("themes");
  themes = [...data.themes, {id:"", name:"测试卡"}];
  $("choices").replaceChildren();
  for (const t of themes) {
    const b = document.createElement("button");
    b.className = "choice"; b.dataset.id = t.id;
    const thumbnail = document.createElement("span");
    thumbnail.className = "thumbnail";
    if (["deepsea","neon-harbor","bezel-mask"].includes(t.id)) {
      const img = new Image(); img.src = "thumb-" + t.id + ".png"; img.alt = ""; thumbnail.append(img);
    }
    const label = document.createElement("b"); label.textContent = t.name || t.id;
    const check = document.createElement("span"); check.className = "check"; check.textContent = "✓"; check.hidden = true;
    b.append(thumbnail, label, check); b.disabled = !device();
    action(b, async () => { await api("theme",{index:selected,id:t.id}); await refresh(); });
    $("choices").append(b);
  }
  if (state.version) render();
}
function show(title, contents) {
  $("dialogTitle").textContent = title; $("dialogBody").replaceChildren(...contents);
  $("dialog").showModal();
}
function dialogButton(label, fn) {
  const b = document.createElement("button"); b.type = "button"; b.className = "control"; b.textContent = label;
  action(b, async () => {
    b.disabled = true;
    try { await fn(); if (stopped) return; $("dialog").close(); await refresh(); } finally { b.disabled = false; }
  });
  return b;
}
function editValue(title, value, numeric, save) {
  const input = document.createElement("input"); input.type = numeric ? "number" : "text";
  input.value = value; input.setAttribute("aria-label",title);
  if (numeric) { input.min = "0"; input.step = "any"; input.required = true; }
  const submit = dialogButton("保存", async () => {
    if (numeric && (!Number.isFinite(input.valueAsNumber) || input.valueAsNumber <= 0)) throw Error("请输入大于零的帧率");
    await save(numeric ? input.valueAsNumber : input.value.trim());
  });
  input.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); submit.click(); } };
  show(title, [input,submit]); input.select();
}
action($("device"), async () => {
  selected = Number($("device").value);
  resetPreview(); render();
  await api("select",{index:selected}); await refresh();
}, "change");
action($("rate"), async () => {
  const index = selected, value = $("rate").value;
  const save = target_fps => api("rate",{index,target_fps});
  if (value === "custom") { render(); editValue("自定义推帧上限（FPS）", device().target_fps === "auto" ? 5 : device().target_fps, true, save); }
  else { try { await save(value === "auto" ? value : Number(value)); } finally { await refresh(); } }
}, "change");
action($("rename"), () => {
  const index = selected;
  editValue("重命名设备", device().alias, false, name => api("rename",{index,name}));
});
action($("pause"), async () => { await api("pause",{index:selected,paused:!device().paused}); await refresh(); });
async function changePet(body) {
  petBusy = true;
  render();
  try {
    await api("pet", body);
    if (body.pet) message("已切换桌宠，重启后继续使用");
  } finally {
    petBusy = false;
    await refresh();
  }
}
action($("pet"), () => changePet({index:selected,enabled:!device().pet}));
action($("petChoice"), () => changePet({pet:$("petChoice").value}), "change");
action($("import"), () => show("导入主题",["dir","zip"].map((mode,i) => dialogButton(i ? "选择 ZIP 压缩包" : "选择主题文件夹", async () => {
  const result = await api("install-theme",{mode}); if (!result.cancelled) await loadThemes();
}))));
action($("bg"), () => show("所有屏幕的底图",[
  dialogButton("使用主题自带底图", () => api("background",{path:""})),
  dialogButton("选择图片或视频", async () => { const file = await api("pick-file",{}); if (file.ok) await api("background",{path:file.path}); })
]));
for (const target of ["plugins","logs"]) action($(target), () => api("open",{target}));
action($("expand"), () => { $("zoom").querySelector("img").src = previewURL; $("zoom").showModal(); });
$("closezoom").onclick = () => $("zoom").close();
action($("quit"), () => show("退出并释放设备？",[dialogButton("退出程序", async () => {
  await api("quit",{}); stopped = true; $("dialog").close(); document.body.textContent = "已退出，设备已释放。";
})]));
loadPets().catch(e => message(e.message));
loadThemes().catch(e => message(e.message));
poll(); refreshPreview();
