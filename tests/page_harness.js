// Runs the page's own script against a stand-in for the browser and checks what it draws. Started by test_live_flows.py.
const assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const page = fs.readFileSync(process.argv[2], "utf8");
const script = page.match(/<script>([^]*)<\/script>/)[1];

const nodes = {};
const node = id => nodes[id] ||= { id, value: "", textContent: "", innerHTML: "", hidden: false, style: {}, clientWidth: 800, offsetWidth: 50,
  classList: { toggle() {}, contains: () => false }, setAttribute() {}, addEventListener(t, f) { this["on" + t] = f; } };
const document = { getElementById: node, addEventListener() {}, body: node("body"), hidden: false };
const ctx = vm.createContext({ document, window: { addEventListener() {} }, location: { hash: "", pathname: "/" }, history: { replaceState() {} },
  fetch: () => new Promise(() => {}), setInterval() {}, setTimeout() {}, clearTimeout() {}, AbortController, console });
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

// The panel's notice goes to the panel, not to the tab's note.
assert.ok(nodes.tbxNote.textContent.includes("maintenance") && !nodes.tbxNote.hidden);
assert.ok(!nodes.tbNote, "the tab note was written by the panel");

// Without a TorBox key the panel is hidden. .p sets display, which beats the hidden attribute unless a rule says otherwise.
assert.equal(nodes.torbox.hidden, false);
show(state({ torbox: undefined }));
assert.equal(nodes.torbox.hidden, true);
assert.match(page, /<section class="p" id="torbox"[^>]* hidden>/);
assert.match(page, /^\.p\[hidden\] \{ display: none; \}$/m);
show(state());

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

// The TorBox tab, then the same with titles hidden.
ctx.tab = { controls: true, enabled: true, fetched: now / 1000, account: null, queued: [{ id: 1, name: "Secret.Queued" }], torrents: [
  { id: 7, name: "Secret.Film", state: "downloading", progress: .5, magnet: "magnet:?dn=Secret.Film", tracker_message: "Secret.Tracker", files: [{ id: 0, name: "Secret.File", size: 1 }], files_total: 1 },
  { id: 8, name: EVIL, state: EVIL, magnet: "", files: [{ id: 0, name: EVIL, size: 1 }], files_total: 1 }] };
run(`TB.data = tab; TB.open.add("7"); TB.open.add("8"); tbRender();`);
for (const w of ["Secret.Film", "Secret.File", "Secret.Queued", "data-act"]) assert.ok(nodes.tbList.innerHTML.includes(w), w);
assert.ok(!nodes.tbList.innerHTML.includes("<img src=x"));
nodes.anon.onclick();
assert.ok(!nodes.tbList.innerHTML.includes("Secret") && !nodes.tbList.innerHTML.includes("data-act"));
assert.ok(!/Secret|203\.0\.113/.test(nodes.events.innerHTML), nodes.events.innerHTML);
assert.ok(nodes.events.innerHTML.includes("TorBox: API downtime"));
nodes.anon.onclick();
assert.ok(nodes.tbList.innerHTML.includes("Secret.Film"));
