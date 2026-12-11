const $ = id => document.getElementById(id);
let trend = [];

async function api(path, method = "GET") {
  const res = await fetch(path, {method, cache: "no-store"});
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : "요청에 실패했습니다 (" + res.status + ")");
  }
  return res.json();
}

function notice(message) { $("notice").textContent = message; $("notice").hidden = !message; }

// 날씨 상태에 맞는 아이콘. 사용자 데이터는 섞지 않고 아래 고정된 그림만 쓴다.
const SUN = '<circle cx="32" cy="32" r="13" fill="#F5B83D"/><g stroke="#F5B83D" stroke-width="4" stroke-linecap="round"><path d="M32 6v6M32 52v6M6 32h6M52 32h6M13.6 13.6l4.3 4.3M46.1 46.1l4.3 4.3M13.6 50.4l4.3-4.3M46.1 17.9l4.3-4.3"/></g>';
const MOON = '<path d="M41 12a21 21 0 1 0 12 30A18 18 0 0 1 41 12z" fill="#6C7FC4"/>';
const cloud = (color, y = 0) => `<path transform="translate(0 ${y})" d="M18 50a12 12 0 0 1-1-24 16 16 0 0 1 30-2 13 13 0 0 1 1 26z" fill="${color}"/>`;
const RAIN = '<path d="M20 48l-3 9M32 48l-3 9M44 48l-3 9" stroke="#2a78d6" stroke-width="4" stroke-linecap="round"/>';
const SNOW = '<g fill="#5B9BE6"><circle cx="19" cy="52" r="3.5"/><circle cx="32" cy="57" r="3.5"/><circle cx="45" cy="52" r="3.5"/></g>';
const BOLT = '<path d="M34 40l-9 12h7l-3 10 11-14h-7l4-8z" fill="#F5B83D"/>';
const FOG = '<path d="M12 22h40M18 33h34M12 44h30" stroke="#8C97AD" stroke-width="5" stroke-linecap="round"/>';

function drawIcon(condition, hour) {
  const has = (...words) => words.some(word => condition.includes(word));
  const sky = hour >= 6 && hour < 19 ? SUN : MOON;
  let art = sky;
  if (has("뇌우")) art = cloud("#8C97AD", -6) + BOLT;
  else if (has("눈")) art = cloud("#A9B6CC", -6) + (has("비/", "빗방울/") ? RAIN : SNOW);
  else if (has("비", "빗방울", "소나기", "우박")) art = cloud("#8C97AD", -6) + RAIN;
  else if (has("안개")) art = FOG;
  else if (has("흐림")) art = cloud("#8C97AD");
  else if (has("구름", "대체로", "강수 없음"))
    art = `<g transform="translate(22 0) scale(.6)">${sky}</g>` + cloud("#A9B6CC", 6);
  $("icon").innerHTML = `<svg viewBox="0 0 64 64">${art}</svg>`;
}

function render(w) {
  for (const key of ["temperature", "feels_like", "humidity", "wind_speed", "precipitation", "condition"]) $(key).textContent = w[key] ?? "–";
  $("source").textContent = w.source + " · " + w.observed_at.slice(11, 16) + " 기준";
  $("place").textContent = w.location + " · " + w.fetched_at.slice(11, 16) + " 갱신";
  const [h, m, s] = w.fetched_at.slice(11, 19).split(":");
  const unit = (value, suffix) => value == null ? "–" : value + suffix;
  const list = {
    location: w.location, temperature: unit(w.temperature, "°C"), feels: unit(w.feels_like, "°C"),
    humidity: unit(w.humidity, "%"), wind: unit(w.wind_speed, " m/s"), condition: w.condition,
    updated: `${h}시 ${m}분 ${s}초`, source: w.source,
  };
  for (const [key, value] of Object.entries(list)) $("d-" + key).textContent = value;
  drawIcon(w.condition, Number(w.observed_at.slice(11, 13)));
  let text = "";
  if (w.trend.length) {
    const temps = w.trend.map(p => p.temperature);
    text = `전후 6시간 기온은 ${Math.min(...temps)}~${Math.max(...temps)}°C입니다.`;
  }
  $("summary").textContent = text;
  notice(w.stale ? "최신 데이터를 가져오지 못해 이전 데이터를 표시합니다." : "");
  trend = w.trend;
  drawChart();
  $("rows").replaceChildren(...trend.map(p => {
    const tr = document.createElement("tr");
    for (const v of [p.time.slice(5).replace("T", " "), p.temperature + "°C", p.forecast ? "예보" : "지난 시간"])
      tr.insertCell().textContent = v;
    return tr;
  }));
}

function drawChart() {
  const box = $("chart");
  if (trend.length < 2) { box.textContent = "표시할 온도 데이터가 없습니다."; return; }
  if (!box.clientWidth) return;  // 숨겨진 상태. 그래프 화면을 열 때 다시 그린다
  const W = box.clientWidth, H = 230, L = 34, R = 16, T = 30, B = 26;
  const temps = trend.map(p => p.temperature), last = trend.length - 1;
  const lo0 = Math.min(...temps), hi0 = Math.max(...temps);
  const step = [1, 2, 5, 10].find(s => (hi0 - lo0) / s <= 4) || 20;
  const lo = Math.floor(lo0 / step) * step, hi = Math.max(Math.ceil(hi0 / step) * step, lo + step);
  const x = i => L + i / last * (W - L - R), y = t => T + (hi - t) / (hi - lo) * (H - T - B);
  const path = (a, b) => trend.slice(a, b + 1).map((p, k) => (k ? "L" : "M") + x(a + k).toFixed(1) + " " + y(p.temperature).toFixed(1)).join("");
  const firstForecast = trend.findIndex(p => p.forecast);
  const now = firstForecast < 0 ? last : Math.max(0, firstForecast - 1);

  let g = "";
  for (let t = lo; t <= hi; t += step)
    g += `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="#E4DED1"/><text x="${L - 8}" y="${y(t) + 4}" text-anchor="end">${t}</text>`;
  const every = W < 480 ? 3 : 2;
  for (let i = 0; i <= last; i += every) g += `<text x="${x(i)}" y="${H - 6}" text-anchor="middle">${trend[i].time.slice(11, 13)}시</text>`;
  box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="전후 6시간 온도 추이. 좌우 화살표로 값을 확인할 수 있습니다.">${g}
    <g fill="none" stroke="#2a78d6" stroke-width="2" stroke-linejoin="round" stroke-linecap="round">
      <path d="${path(0, now)}"/><path d="${path(now, last)}" stroke-dasharray="2 5"/></g>
    <circle cx="${x(now)}" cy="${y(temps[now])}" r="5" fill="#2a78d6" stroke="#FFFDF8" stroke-width="2"/>
    <g class="cross" visibility="hidden"><line y1="${T}" y2="${H - B}" stroke="#646A7C"/><circle r="5" fill="#2a78d6" stroke="#FFFDF8" stroke-width="2"/></g>
    </svg><div class="tip" hidden></div>`;

  const svg = box.querySelector("svg"), cross = box.querySelector(".cross"), tip = box.querySelector(".tip");
  let at = now;
  const show = i => {
    at = Math.max(0, Math.min(last, i));
    const p = trend[at], line = cross.querySelector("line"), dot = cross.querySelector("circle");
    line.setAttribute("x1", x(at)); line.setAttribute("x2", x(at));
    dot.setAttribute("cx", x(at)); dot.setAttribute("cy", y(p.temperature));
    cross.setAttribute("visibility", "visible");
    tip.textContent = `${p.time.slice(11)} ${p.temperature}°C${p.forecast ? " 예보" : ""}`;
    tip.style.left = Math.max(65, Math.min(W - 65, x(at))) + "px";
    tip.hidden = false;
  };
  const hide = () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; };
  svg.onpointermove = e => show(Math.round((e.clientX - svg.getBoundingClientRect().left - L) / (W - L - R) * last));
  svg.onpointerleave = hide;
  svg.onfocus = () => show(at);
  svg.onblur = hide;
  svg.onkeydown = e => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault(); show(at + (e.key === "ArrowLeft" ? -1 : 1));
  };
}

async function loadLogs() {
  try {
    const items = await api("/api/logs");
    $("logs").replaceChildren(...items.reverse().map(l => {
      const li = document.createElement("li"), t = document.createElement("time"), b = document.createElement("b");
      li.className = l.level;
      t.textContent = l.time; b.textContent = l.agent;
      li.append(t, b, (l.level === "INFO" ? "" : l.level + " ") + l.message);
      return li;
    }));
    $("logstate").textContent = "5초마다 갱신";
  } catch { $("logstate").textContent = "서버 연결 끊김"; }
}

async function loadWeather() {
  try { render(await api("/api/weather")); }
  catch (e) { if (!trend.length) $("summary").textContent = "표시할 데이터가 없습니다."; notice(e.message); }
  loadLogs();
}

async function run(button, busy, task) {
  button.disabled = true;
  $("status").textContent = busy;
  try { $("status").textContent = await task(); }
  catch (e) { $("status").textContent = "실패: " + e.message; }
  button.disabled = false;
  loadLogs();
}

function showView(graph) {
  $("view-data").hidden = graph;
  $("view-graph").hidden = !graph;
  $("show-data").setAttribute("aria-pressed", !graph);
  $("show-graph").setAttribute("aria-pressed", graph);
  if (graph) drawChart();
}
$("show-data").onclick = () => showView(false);
$("show-graph").onclick = () => showView(true);

$("sync").onclick = e => run(e.currentTarget, "동기화하는 중…", async () => {
  const w = await api("/api/sync", "POST");
  render(w);
  return w.stale ? "갱신하지 못해 이전 데이터를 유지합니다." : "동기화 완료 (" + w.fetched_at.slice(11, 19) + ")";
});
$("report").onclick = e => run(e.currentTarget, "리포트를 만드는 중…", async () => {
  const r = await api("/api/report", "POST");
  const a = document.createElement("a"), url = URL.createObjectURL(new Blob([r.content], {type: "text/markdown"}));
  a.href = url; a.download = r.filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  return r.filename + " 저장을 시작했습니다.";
});

new ResizeObserver(() => trend.length && drawChart()).observe($("chart"));
loadLogs();
loadWeather();
setInterval(loadWeather, 5 * 60 * 1000);
setInterval(loadLogs, 5000);
