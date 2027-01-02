// Runs the page's own script against a stand-in for the browser and checks what it draws. Started by test_live_flows.py.
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const page = fs.readFileSync(process.argv[2], "utf8");
const script = page.match(/<script>([^]*)<\/script>/)[1];

const nodes = {}, docOn = {};
const node = id => nodes[id] ||= { id, value: "", textContent: "", innerHTML: "", hidden: false, style: {}, clientWidth: 800, offsetWidth: 50, attrs: {},
  classList: { toggle() {}, contains: () => false }, setAttribute(k, v) { this.attrs[k] = v; }, addEventListener(t, f) { this["on" + t] = f; },
  contains: () => false, querySelectorAll: () => [], showModal() { this.open = true; }, close() { this.open = false; this.onclose(); },
  appendChild() {}, remove() {}, click() {} };
const document = { getElementById: node, addEventListener(t, f) { docOn[t] = f; }, querySelectorAll: () => [], createElement: node, body: node("body"), documentElement: node("html"), hidden: false };
// A browser whose OS is in light mode, with "night" saved earlier.
const os = { matches: false, addEventListener(t, f) { this.changed = f; } }, stored = { "flows-theme": "night" };
const localStorage = { getItem: k => stored[k] ?? null, setItem(k, v) { if (stored.blocked) throw new Error("blocked"); stored[k] = v; } };
const files = [], asked = [];
const ctx = vm.createContext({ document, window: { addEventListener() {}, matchMedia: () => os }, location: { hash: "", pathname: "/" }, history: { replaceState() {} }, localStorage,
  Blob: class { constructor(parts) { files.push(parts.join("")); } }, URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
  fetch: (url, options) => { asked.push([url, options]); return new Promise(() => {}); }, setInterval() {}, setTimeout() {}, clearTimeout() {}, AbortController, console });
vm.runInContext(script, ctx);
const run = code => vm.runInContext(code, ctx);
const show = (s, extra = "") => { ctx.given = s; run(`S = given; failed = 0; lastGood = Date.now(); ${extra}; render();`); };

const EVIL = `"><img src=x onerror=alert(1)>`, now = Date.now(), DAY = 864e5, today = Math.floor(now / DAY) * DAY;
const state = over => ({ ready: true, now, updated: now, history: [[now, 5]], to_viewers: 5, events: [
    { t: now, level: "good", text: "203.0.113.5 started Secret.Film.mkv" }, { t: now, level: "info", text: "203.0.113.5 made a new request (seek or reconnect)" },
    { t: now, level: "warn", text: "TorBox: Secret.Film deleted" }, { t: now, level: "info", text: "TorBox: Secret.Film renamed to Secret.Two" },
    { t: now, level: "info", text: "TorBox: added Secret.Film · Added" }, { t: now, level: "warn", text: "TorBox: API downtime" }],
  viewers: { ok: true, streams: [{ key: "k", source: EVIL, file: EVIL, ip: EVIL, user: EVIL, country: "no", activity: EVIL, size: 9, pos: 1, bps: 1, requests: EVIL }] },
  stats: { addons: [{ name: EVIL, requests: 5, errors: 2, error_rate: 40, latency_ms: 5 }], history: [{ source: EVIL, file: EVIL, ip: EVIL, user: EVIL, reason: EVIL }],
    bandwidth: { total: 2 ** 32, days: [[today, 2 ** 32]] } },
  torbox: { label: EVIL, checked: now, error: null, account: { plan: EVIL, expires: null, renews: true }, torrents: null,
    status: { issues: [{ name: EVIL, status: "maintenance" }], reports: [] } }, ...over });

// Nothing from outside becomes markup.
show(state());
for (const n of Object.values(nodes)) assert.ok(!n.innerHTML.includes("<img src=x"), "unescaped text in #" + n.id);
assert.ok(nodes.paths.innerHTML.includes("&quot;&gt;&lt;img src=x"));

// LIVE only while figures are new, by the server's clock and by this page's.
assert.equal(nodes.fresh.textContent, "LIVE");
show(state({ updated: now - 31000 }));
assert.equal(nodes.fresh.textContent, "NO DATA");
assert.equal(nodes.vtext.textContent, "Live Flows has stopped updating");
show(state(), "lastGood = Date.now() - 16000");
assert.equal(nodes.fresh.textContent, "NO DATA");
assert.equal(nodes.vtext.textContent, "This page can't reach its server");
show(state());
assert.equal(nodes.fresh.textContent, "LIVE");

// Days are UTC days: this runs in New York's time zone, where midnight UTC is still the day before.
assert.notEqual(new Date().getTimezoneOffset(), 0);
const d = new Date(today), p = n => String(n).padStart(2, "0");
assert.ok(nodes.dsvg.innerHTML.includes(`text-anchor="end">${p(d.getUTCDate())}.${p(d.getUTCMonth() + 1)}</text>`));

// A day's bar is as high as its total. What the split leaves out is "Not split", never extra, whatever order the labels come in.
ctx.parts = (split, total) => { ctx.given = [split, total]; return JSON.parse(run(`dailySplit = { [${today}]: given[0] }; JSON.stringify((l => l.map((x, i) => [x.name, dayParts(${today}, given[1], l)[i]]))(dailyLabels()))`)); };
assert.deepEqual(ctx.parts({ "My debrid": 600, Other: 300 }, 1000), [["My debrid", 600], ["Other", 300], ["Not split", 100]]);
assert.deepEqual(ctx.parts({ Other: 300, "My debrid": 600 }, 1000), [["My debrid", 600], ["Other", 300], ["Not split", 100]]);
assert.deepEqual(ctx.parts({}, 1000), [["Not split", 1000]]);
run("dailySplit = {}");

// The TorBox tab, then the same with titles hidden.
ctx.tab = { controls: true, enabled: true, fetched: now / 1000, account: null, queued: [{ id: 1, name: "Secret.Queued" }], torrents: [
  { id: 7, name: "Secret.Film", state: "downloading", progress: .5, magnet: "magnet:?dn=Secret.Film", tracker_message: "Secret.Tracker", files: [{ id: 0, name: "Secret.File", size: 1 }], files_total: 1 },
  { id: 8, name: EVIL, state: EVIL, magnet: "", files: [{ id: 0, name: EVIL, size: 1 }], files_total: 1 }] };
run(`TB.data = tab; TB.open.add("7"); TB.open.add("8"); tbRender();`);
for (const w of ["Secret.Film", "Secret.File", "Secret.Queued", "data-act"]) assert.ok(nodes.tbList.innerHTML.includes(w), w);
assert.ok(!nodes.tbList.innerHTML.includes("<img src=x"));
nodes.anon.onclick();
assert.ok(!nodes.tbList.innerHTML.includes("Secret") && !nodes.tbList.innerHTML.includes("data-act"));
nodes.anon.onclick();
assert.ok(nodes.tbList.innerHTML.includes("Secret.Film"));

// Theme: the saved choice counts at start, the OS only while System is chosen, and blocked storage doesn't matter.
const themeNow = () => nodes.html.attrs["data-theme"];
assert.equal(themeNow(), "night");
assert.equal(nodes.themeLbl.textContent, "Night");
nodes.theme.onclick();
assert.deepEqual([themeNow(), stored["flows-theme"], nodes.themeColor.attrs.content, nodes.themeLbl.textContent], ["day", "system", "#F8FAFC", "System"]);
os.matches = true; os.changed();
assert.deepEqual([themeNow(), nodes.themeColor.attrs.content], ["night", "#06080F"]);
nodes.theme.onclick(); os.changed();
assert.deepEqual([themeNow(), stored["flows-theme"], nodes.themeLbl.textContent, nodes.themeIco.attrs.href], ["day", "day", "Day", "#i-day"]);
stored.blocked = true; nodes.theme.onclick();
assert.equal(themeNow(), "night");

// Filters change the lists, never the figures.
const film = (key, file, source, activity) => ({ key, file, source, activity, ip: "203.0.113.5", user: "secretuser", country: "no", size: 100, pos: 50, bps: 1e6, requests: 3, started: now - 60000 });
const two = over => state({ torbox: undefined, viewers: { ok: true, streams: [film("a", "Secret.One.2160p.mkv", "Debrid", "streaming"), film("b", "Secret.Two.1080p.mkv", "nas.private.example", "paused")] },
  stats: { addons: [{ name: "one", requests: 90, errors: 9, error_rate: 10, latency_ms: 100 }, { name: "two", requests: 10, errors: 1, error_rate: 10, latency_ms: 1100 }], requests_24h: 1234,
    history: [{ key: "a", file: "Secret.Old.720p.mkv", source: "Debrid", ip: "203.0.113.5", user: "secretuser", reason: "idle" }], system: { cpu_pct: 5, uptime_s: 90061, recent: [[1, 5, 1], [2, 6, 1]], mem_total: 4 } }, ...over });
const shows = () => ["Secret.One", "Secret.Two"].filter(t => nodes.viewers.innerHTML.includes(t)).join();
const filter = (id, value) => { nodes[id].value = value; run("render()"); };
show(two());
assert.equal(shows(), "Secret.One,Secret.Two");
for (const [id, value, want] of [["fText", "one", "Secret.One"], ["fSource", "nas.private.example", "Secret.Two"], ["fRes", "4K", "Secret.One"], ["fState", "paused", "Secret.Two"], ["fText", "nothing", ""]]) {
  filter(id, value);
  assert.equal(shows(), want, id);
  assert.equal(nodes.sViewers.textContent, 2);
  nodes.fClear.onclick();
}
assert.equal(shows(), "Secret.One,Secret.Two");
assert.deepEqual([nodes.sReq.textContent, nodes.sLat.textContent, nodes.sErr.textContent, nodes.uptimeVal.textContent], ["1,234", "200", "10.0", "1 d 1 h"]);

// Hidden titles can't be found by searching, and a viewer keeps their number when others are filtered out.
nodes.anon.onclick();
filter("fText", "one");
assert.ok(nodes.viewers.innerHTML.includes("Viewer 1") && nodes.viewers.innerHTML.includes("Viewer 2") && nodes.fText.disabled);
filter("fState", "paused");
assert.ok(!nodes.viewers.innerHTML.includes("Viewer 1") && nodes.viewers.innerHTML.includes("Viewer 2"));

// The details drawer hides the same things, and follows the stream until it ends.
ctx.openDrawerFor = k => docOn.click({ target: { closest: q => q === "[data-open]" ? { dataset: { open: k } } : null } });
ctx.openDrawerFor("a");
assert.ok(nodes.drawer.open && nodes.dBody.innerHTML.includes("Debrid"));
assert.ok(!/Secret|203\.0\.113|secretuser|\bNO\b|4K/.test(nodes.dBody.innerHTML), nodes.dBody.innerHTML);
nodes.anon.onclick(); nodes.fClear.onclick();
assert.ok(nodes.dBody.innerHTML.includes("Secret.One") && nodes.dBody.innerHTML.includes("4K") && !nodes.dBody.innerHTML.includes("has ended"));
show(two({ viewers: { ok: true, streams: [] } }));
assert.ok(nodes.dBody.innerHTML.includes("Secret.One") && nodes.dBody.innerHTML.includes("has ended"));
nodes.drawer.close();
show(state());
for (const k of ["k", "end-undefined"]) { ctx.openDrawerFor(k); assert.ok(nodes.dBody.innerHTML.includes("&lt;img") && !nodes.dBody.innerHTML.includes("<img")); nodes.drawer.close(); }

// At most five finished streams, after filtering.
const ended = i => ({ key: "h" + i, file: `Old.${i}.${i > 2 ? "720p" : "1080p"}.mkv`, source: "Debrid", reason: "idle" });
show(two({ stats: { history: [1, 2, 3, 4, 5, 6, 7, 8].map(ended) } }));
assert.equal(nodes.history.innerHTML.match(/<tr /g).length, 5);
filter("fRes", "720p");
assert.ok(nodes.history.innerHTML.includes("Old.7.") && !nodes.history.innerHTML.includes("Old.8.") && !nodes.history.innerHTML.includes("Old.1."));
nodes.fClear.onclick();

// Export never holds private text, also while the page shows it.
show(two());
nodes.export.onclick();
const out = JSON.parse(files.pop());
assert.ok(!/Secret|203\.0\.113|secretuser|private\.example/i.test(JSON.stringify(out)), JSON.stringify(out));
assert.deepEqual([out.simulated, out.requests_24h, out.streams.length, out.streams[1].source], [false, 1234, 2, "Source 1"]);
assert.deepEqual(out.addons, [{ name: "Addon 1", requests: 90, errors: 9, error_rate: 10, latency_ms: 100 }, { name: "Addon 2", requests: 10, errors: 1, error_rate: 10, latency_ms: 1100 }]);
assert.deepEqual([out.system.cpu_pct, out.system.recent.length, out.summary], [5, 2, "Addons have errors"]);

// The same with a marker in every text the server could pass on, also where a number or a known word belongs.
const M = "zzmark.private.example", exported = (s, extra) => {
  show(s, "log = []" + (extra ? "; " + extra : "")); nodes.export.onclick();
  const text = files.pop();
  assert.ok(!/zzmark|private\.example|203\.0\.113|198\.51\.100|2001:db8/i.test(text), text);
  return JSON.parse(text);
};
const marked = (viewers, over) => state({ version: M, to_viewers: M, demo: false, viewers, [M]: M, updated: now,
  events: [`203.0.113.5 started ${M} deleted`, `2001:db8::5 finished ${M}`, `198.51.100.7 made a new request (seek or reconnect)`, `TorBox: added ${M} · ${M}`, `TorBox: ${M} started x deleted`, `TorBox: ${M} renamed to ${M}`,
    `TorBox: ${M} downtime`, `TorBox error: ${M}`, `Collector error: ${M}`, `Couldn't read AIOStreams' viewers: ${M}`, `Couldn't read AIOStreams' ${M}: KeyError`, `AIOStreams feed is back ${M}`, M, "AIOStreams feed is back"]
    .map((text, i) => ({ t: now - i, level: i ? "info" : M, text, [M]: M })),
  stats: { addons: [{ name: M, requests: M, errors: M, error_rate: 40, latency_ms: M, [M]: M }], requests_24h: M, system: { cpu_pct: M, recent: [[M, M, M, M]], [M]: M }, bandwidth: null,
    history: [{ source: M, file: M, ip: "203.0.113.5", user: M, country: M, reason: M, requests: M, started: M, ended: 9e99 }] },
  torbox: { label: M, checked: now, error: null, account: { plan: M, expires: M, renews: true }, status: { issues: [{ name: M, status: M }, { name: "API", status: "downtime" }], reports: [{ title: M, ends: M }] } }, ...over });
const stream = activity => ({ key: M, source: M, file: M, ip: "203.0.113.5", user: M, country: M, activity, size: M, pos: M, bps: M, requests: M, started: M });
let safe = exported(marked({ ok: true, streams: [stream(M), stream("constructor"), stream("paused")] }));
assert.equal(safe.summary, "Addons failing");
assert.deepEqual([safe.aiostreams_version, safe.outgoing_mbit_s, safe.addons], [null, null, [{ name: "Addon 1", requests: null, errors: null, error_rate: 40, latency_ms: null }]]);
assert.deepEqual([safe.streams.map(v => v.state), safe.finished[0].how, safe.finished[0].ended], [["other", "other", "paused"], "other", null]);
assert.deepEqual(safe.torbox.issues, [{ part: "Other part", status: "other" }, { part: "API", status: "downtime" }]);
assert.deepEqual(safe.events.map(e => e.text), ["A viewer started a stream", "A viewer finished a stream", "A viewer made a new request", "A torrent was added to TorBox", "A TorBox torrent was changed", "A TorBox torrent was changed",
  "TorBox reported a problem", "TorBox reading failed", "Collector error", "Couldn't read AIOStreams' viewers", "Other event", "Other event", "Other event", "AIOStreams feed is back"]);
assert.equal(safe.events[0].level, "other");
// Every other state of the status line, and errors from outside.
const live = { ok: true, streams: [stream(M)] }, addon = rate => ({ stats: { addons: [{ name: M, requests: 5, errors: 1, error_rate: rate, latency_ms: 5 }] } });
assert.equal(exported(marked(live, addon(10)), "").summary, "TorBox has a problem");
assert.equal(exported(marked(live, { ...addon(10), torbox: null })).summary, "Addons have errors");
safe = exported(marked(live, { ...addon(0), torbox: { label: M, error: M, status: null, account: null } }));
assert.deepEqual([safe.summary, safe.torbox.error], ["TorBox has a problem", "Other error"]);
assert.equal(exported(marked(live, { ...addon(0), torbox: { label: M, error: null, status: { issues: [{ name: M, status: M }] }, account: null } })).summary, "TorBox needs attention");
assert.equal(exported(marked(live, { ...addon(0), torbox: null })).summary, "Everything is running");
assert.equal(exported(marked(live, { updated: now - 31000 })).summary, "Live Flows has stopped updating");
assert.equal(exported(marked(live), "lastGood = Date.now() - 16000").summary, "This page can't reach its server");
for (const [error, want] of [[M, "Other error"], [`AIOStreams ${M} answered in an unexpected way. Live Flows was tested with 2.37.0`, "AIOStreams answered in an unexpected way"], ["AIOStreams answered with status 502", "AIOStreams answered with status 502"],
  [`AIOStreams answered with status 502 ${M}`, "Other error"], ["Can't reach AIOStreams at AIOSTREAMS_URL", "Can't reach AIOStreams at AIOSTREAMS_URL"]]) {
  safe = exported(marked({ ok: false, error }, { stats: {} }));
  assert.deepEqual([safe.feed.error, safe.summary], [want, "Can't read AIOStreams"]);
}
for (const [version, want] of [["2.37.0", "2.37.0"], ["v2.38.1-" + M, "2.38.1"], ["203.0.113.5", null], [M + " 2.37.0", null]]) assert.equal(exported(marked(live, { version })).aiostreams_version, want);
show(two(), "log = []");

// What AIOStreams doesn't report shows only when the server sends it, which it does in the demo.
for (const id of ["telemetry", "pipeline", "kCache"]) assert.equal(nodes[id].hidden, true, id);
const flow = (key, title, status) => ({ key, t: now, title, resolution: "4K", addon: EVIL, source: "Debrid", status, total_ms: 9, stages: [{ name: EVIL, detail: EVIL, ms: 9, state: EVIL }], headers: { [EVIL]: EVIL } });
const tele = { requests_per_s: 1, cache_hit_pct: 70, latency_ms: 9, loop_lag_ms: 1, debrid_connections: 1, usenet_connections: 1, series: { "1h": [[now - 60000, 80, 60, 900], [now, 90, 70, 800]] },
  flows: [flow("f1", EVIL, "cached"), flow("f2", "Plain", "failed")] };
show(two({ telemetry: tele, demo: true }));
for (const id of ["telemetry", "pipeline", "kCache"]) assert.equal(nodes[id].hidden, false, id);
assert.ok(nodes.flows.innerHTML.includes("&lt;img") && !nodes.flows.innerHTML.includes("<img") && nodes.tsvg.innerHTML.includes("<path"));
ctx.openDrawerFor("f1");
assert.ok(nodes.dBody.innerHTML.includes("Response headers") && !nodes.dBody.innerHTML.includes("<img"));
nodes.drawer.close();
filter("fResult", "failed");
assert.ok(nodes.flows.innerHTML.includes("Plain") && !nodes.flows.innerHTML.includes("&quot;&gt;&lt;img src=x onerror=alert(1)&gt;</button>"));

// The server decides about TorBox's controls. Without them there are no buttons and no links to ask for.
run(`tab.controls = false; TB.data = tab; tbRender();`);
assert.ok(nodes.tbList.innerHTML.includes("Secret.Film") && !/data-act|data-link/.test(nodes.tbList.innerHTML));
assert.ok(nodes.tbAddBtn.hidden && !nodes.tbNote.hidden && nodes.tbNote.textContent.includes("TORBOX_CONTROLS"));
run(`tab.controls = true; tbRender();`);
assert.ok(/data-act/.test(nodes.tbList.innerHTML) && /data-link/.test(nodes.tbList.innerHTML) && nodes.tbNote.hidden);
asked.length = 0;
docOn.click({ target: { closest: q => q === "[data-link]" ? { dataset: { link: "7", file: "0" }, parentElement: {} } : null } });
assert.deepEqual([asked[0][0], asked[0][1].method, asked[0][1].headers["X-Live-Flows"], JSON.parse(asked[0][1].body)], ["api/torbox/link", "POST", "1", { torrent: "7", file: "0" }]);

// A rename sends the ID and the new name. The name on the button is only for the message.
const wide = "\u{1F3AC}";
for (const [typed, sent] of [["  New: name ", "New: name"], ["x".repeat(199), "x".repeat(199)], [wide.repeat(199), wide.repeat(199)], ["ab", "ab"], ["x".repeat(200)], ["x"], ["x:"], ["<>"], ["  "], [""], [null], ["Secret.Film"]]) {
  asked.length = 0; run(`tbSay("")`); let question = "";
  ctx.window.prompt = q => { question = q; return typed; };
  ctx.pressed = { dataset: { act: "rename", id: "7", name: "Secret.Film" }, textContent: "Rename" };
  run("tbAct(pressed)");
  const changes = asked.filter(a => a[1]?.method === "POST").map(a => [a[0], JSON.parse(a[1].body)]);
  assert.deepEqual(changes, sent ? [["api/torbox/action", { op: "rename", id: "7", name: "Secret.Film", new_name: sent }]] : [], String(typed));
  assert.ok(question.includes("2 to 199 characters"));
  assert.equal((nodes.tbApiErr.textContent || "").includes("2 to 199"), !sent && !!typed?.trim() && typed !== "Secret.Film", String(typed));
}

// Told to wait or to log in again, the page stops asking, says why, and goes on by itself when the time is over.
let finished = false;
process.on("exit", code => { if (!code && !finished) { console.error("the last checks didn't finish"); process.exitCode = 1; } });
(async () => {
  let calls = 0, answer;
  ctx.fetch = async () => { calls++; return answer; };
  const say = (status, wait) => { answer = { ok: status === 200, status, headers: { get: k => k === "Retry-After" ? wait : null }, json: async () => state() }; };
  const poll = () => run("busy = false; refresh()");
  say(200); await poll();
  assert.equal(nodes.fresh.textContent, "LIVE");
  say(429, "120"); calls = 0; await poll(); await poll(); await run("tbLoad()"); await run("loadDaily()");
  assert.equal(calls, 1);
  assert.deepEqual([nodes.fresh.textContent, nodes.vsub.textContent.startsWith("Too many wrong passwords")], ["NO DATA", true]);
  assert.ok(run("holdUntil") - Date.now() > 110000 && run("holdUntil") - Date.now() <= 120000);
  run("holdUntil = Date.now() - 1"); say(200); await poll();
  assert.deepEqual([calls, nodes.fresh.textContent, run("held")], [2, "LIVE", ""]);
  // A button that has to wait doesn't stop the page.
  answer = { ok: false, status: 429, headers: { get: () => "60" }, json: async () => ({ error: "Too many TorBox changes" }) };
  await assert.rejects(run("tbPost({})"), /Too many TorBox changes/);
  say(200); calls = 0; await poll();
  assert.equal(calls, 1);
  say(401); calls = 0; await poll(); await poll();
  assert.deepEqual([calls, nodes.vsub.textContent], [1, "The page password is needed. Reload the page to enter it"]);
  finished = true;
})().catch(e => { console.error(e); process.exit(1); });
