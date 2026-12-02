// Guider-We dashboard client. Polls /api/state and drives the UI.
const $ = (id) => document.getElementById(id);
let lastChatT = null, lastCueT = null, simInit = false, destInit = false;

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}) });
  return r.json().catch(() => ({}));
}
function cmd(c, arg) { return post("/api/command", { cmd: c, arg: arg ?? "" }); }
function haptic(cue) { return post("/api/haptic", { cue }); }
function sim() { return post("/api/sim", { obstacle: $("simObstacle").checked, dropoff: $("simDropoff").checked }); }
async function sendChat(text, source) {
  const t = (text ?? $("chatInput").value).trim();
  if (!t) return;
  $("chatInput").value = "";
  await post("/api/chat", { text: t, source: source || "web" });
}
async function startStudy() {
  const r = await post("/api/study/start", { participant: $("participant").value || "P00",
    condition: $("condition").value });
  if (r.file) alert("Logging to " + r.file);
}
function mark(kind) { return post("/api/study/mark", { kind }); }

// ---- browser speech: recognition (mic) and synthesis (speak replies) ----
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let rec = null, listening = false;
function toggleMic() {
  if (!SR) { alert("This browser has no speech recognition. Use Chrome or Edge, or type instead."); return; }
  if (listening) { rec.stop(); return; }
  rec = new SR(); rec.lang = "en-US"; rec.interimResults = false; rec.continuous = false;
  rec.onresult = (e) => sendChat(e.results[0][0].transcript, "browser-mic");
  rec.onend = () => { listening = false; $("micBtn").classList.remove("listening"); };
  rec.start(); listening = true; $("micBtn").classList.add("listening");
}
function speak(text) {
  if (!$("speakBrowser").checked || !window.speechSynthesis) return;
  const u = new SpeechSynthesisUtterance(text); u.rate = 1.05; speechSynthesis.speak(u);
}

// ---- haptic visualisation (client-side replay of the pattern) ----
const PATTERNS = {
  turn_left: [["L"]], turn_right: [["R"]], stop: [["L", "R"], ["L", "R"]],
  unsure: [["L", "R"], ["L", "R"], ["L", "R"]], on_track: [["T"]], waypoint: [["L"], ["R"]],
  arrived: [["L"], ["R"], ["L"], ["R"]], ack: [["L", "R"]], alert: [["A"], ["A"]],
  decision: [["A"]], emergency: [["A", "L", "R"], ["A", "L", "R"], ["A"], ["A"], ["A"], ["A"]],
};
const ACT = { L: "actLeft", R: "actRight", T: "actTop", A: "actAlert" };
function animateCue(cue) {
  const steps = PATTERNS[cue] || [];
  const on = cue === "decision" ? 600 : cue === "unsure" ? 200 : 140;
  const gap = cue === "unsure" ? 400 : 120;
  steps.forEach((acts, i) => {
    setTimeout(() => acts.forEach((a) => $(ACT[a]).classList.add("on")), i * (on + gap));
    setTimeout(() => acts.forEach((a) => $(ACT[a]).classList.remove("on")), i * (on + gap) + on);
  });
}

// ---- render ----
function fmt(v, unit = "m") { return v === null || v === undefined ? "clear" : v.toFixed(1) + unit; }
function sectorClass(v) { return v === null ? "clear" : v < 1.2 ? "danger" : v < 2.5 ? "caution" : "clear"; }
function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

function render(s) {
  const e = s.engine;
  $("statePill").textContent = e.state + (e.state === "GUIDING" ? " · " + e.direction : "");
  $("statePill").className = "pill state-" + e.state;
  $("metaMode").textContent = `mode: ${s.mode} / ${s.detail}`;
  $("metaCam").textContent = `camera: ${s.camera.source}${s.camera.depth ? " (depth)" : ""}`;
  $("metaModel").textContent = `model: ${s.model}`;
  $("metaFps").textContent = `${s.loop_fps} Hz`;
  $("reason").textContent = e.reason || "";
  $("modeWheel").classList.toggle("active", s.mode === "wheel");
  $("modeBag").classList.toggle("active", s.mode === "bag");
  $("detQuiet").classList.toggle("active", s.detail === "quiet");
  $("detDetailed").classList.toggle("active", s.detail === "detailed");
  $("ttsInfo").textContent = `Robot voice: ${s.tts}`;

  const al = s.emergency_alert;
  $("emergencyBanner").classList.toggle("hidden", !al);
  if (al) $("emergencyReason").textContent = al.reason;

  if (e.route) {
    const wp = e.route.waypoints[e.route.index];
    const t = e.target ? ` · seen ${fmt(e.target.distance_m)} at ${e.target.bearing_deg}°` : " · not in view";
    $("routeInfo").textContent = `Route: ${e.route.name} (${e.route.index + 1}/${e.route.waypoints.length}: ${wp ? wp.name : "-"})${t}`;
  } else $("routeInfo").textContent = e.exploring ? "Exploring the clearest path" : "No route";

  if (!destInit && s.destinations) {
    destInit = true;
    $("destButtons").innerHTML = s.destinations.map((d) =>
      `<button class="btn small" onclick="cmd('goto', '${esc(d).replace(/'/g, "\\'")}')">${esc(d)}</button>`).join("");
  }

  const p = s.perception;
  if (p) {
    const sec = p.sectors;
    [["secL", "L", sec.left], ["secC", "Ahead", sec.center], ["secR", "R", sec.right]].forEach(([id, n, v]) => {
      $(id).textContent = `${n} ${fmt(v)}`; $(id).className = "sector " + sectorClass(v);
    });
    $("hazards").innerHTML = p.hazards.map((h) =>
      `<li class="sev-${h.severity}">[${h.severity}${h.uncertain ? " ?" : ""}] ${esc(h.message)}</li>`).join("") || "<li class='muted'>none</li>";
    $("detections").innerHTML = p.detections.map((d) =>
      `<li>${esc(d.label)} ${(d.confidence * 100).toFixed(0)}% · ${fmt(d.distance_m)} · ${d.bearing_deg}°${d.attributes.light ? " · " + d.attributes.light : ""}</li>`).join("")
      + p.landmarks.map((l) => `<li>${l.kind} ${esc(l.id)} · ${fmt(l.distance_m)} · ${l.bearing_deg}°</li>`).join("")
      || "<li class='muted'>none</li>";
    $("latency").textContent = `(${p.latency_ms} ms)`;
  }

  const dr = s.drive;
  [["wheelL", dr.left], ["wheelR", dr.right]].forEach(([id, v]) => {
    const el = $(id); const w = Math.abs(v) * 50;
    el.style.width = w + "%"; el.style.left = v >= 0 ? "50%" : (50 - w) + "%";
    el.style.background = v >= 0 ? "var(--accent)" : "var(--warn)";
  });
  $("driveInfo").textContent = `driver: ${dr.driver}${s.mode === "bag" ? " (bag mode: wheels off, taps only)" : ""}`;

  // haptics
  const hist = s.haptics.history;
  if (lastCueT === null) lastCueT = hist.length ? hist[hist.length - 1].t : 0;
  for (const h of hist) if (h.t > lastCueT) { lastCueT = h.t; animateCue(h.cue); }
  $("cueHistory").innerHTML = s.haptics.history.slice().reverse().map((h) =>
    `<li>${new Date(h.t * 1000).toLocaleTimeString()} · ${h.cue.replace("_", " ")}</li>`).join("");

  // conversation
  const conv = s.conversation;
  const newest = conv.length ? conv[conv.length - 1].t : 0;
  if (newest !== lastChatT) {
    const fresh = lastChatT === null ? [] : conv.filter((m) => m.t > lastChatT);
    lastChatT = newest;
    $("chatLog").innerHTML = conv.map((m) =>
      `<div class="msg ${m.role}"><span class="src">${m.role === "user" ? "You" : "Gigi"}${m.source ? " · " + m.source : ""}</span>${esc(m.text)}</div>`).join("");
    $("chatLog").scrollTop = $("chatLog").scrollHeight;
    fresh.filter((m) => m.role === "gigi").forEach((m) => speak(m.text));
  }

  // simulation
  $("simControls").classList.toggle("hidden", !s.camera.sim);
  if (s.camera.sim && !simInit) {
    simInit = true; $("simObstacle").checked = !!s.camera.sim_obstacle; $("simDropoff").checked = !!s.camera.sim_dropoff;
  }

  // study
  const st = s.study;
  const rows = [["Participant", st.participant], ["Condition", st.condition], ["Duration (s)", st.duration_s],
    ["Stops", st.stops], ["Unsure cues", st.unsure_cues], ["Decisions", st.decisions],
    ["Emergencies", st.emergencies], ["Arrivals", st.arrivals], ["False alarms (marked)", st.false_alarms_marked],
    ["Near misses (marked)", st.near_misses_marked], ["Collisions (marked)", st.collisions_marked]];
  $("studyTable").innerHTML = rows.map(([k, v]) => `<tr><td>${k}</td><td>${esc(v)}</td></tr>`).join("");
}

async function poll() {
  try { render(await (await fetch("/api/state")).json()); } catch (e) { $("statePill").textContent = "OFFLINE"; }
  setTimeout(poll, 300);
}
// Keyboard shortcuts: Space = STOP, G = GO (not while typing).
document.addEventListener("keydown", (e) => {
  if (["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
  if (e.code === "Space") { e.preventDefault(); cmd("stop"); }
  if (e.key === "g") cmd("go");
});
poll();
