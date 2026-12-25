// test_refresh.js: the photo list is re-read every 5 minutes and when the page comes back to the foreground, without a
// restart or a change of the photo on screen; a removed current photo moves on; a new build of the page reloads it.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SRC = fs.readFileSync(path.join(__dirname, "../snapframe/rootfs/usr/share/snapframe/static/app.js"), "utf8");

function load({ shuffle = false } = {}) {
  const els = {};
  const handlers = {};
  const intervals = [];
  const served = { config: { slideshow_seconds: 30, sleep_start: "", build: "b1" }, photos: ["a", "b", "c"], albums: [] };
  const shown = [];
  const el = (id) => els[id] || (els[id] = {
    id, style: {}, className: "", textContent: "", value: "", checked: false, files: [], children: [],
    addEventListener() {}, contains() { return false; }, appendChild() {},
  });
  el("shuffle").checked = shuffle;
  const document = {
    hidden: false, getElementById: el, createElement: () => el("x" + Math.random()), documentElement: {},
    addEventListener: (n, f) => { (handlers[n] = handlers[n] || []).push(f); },
  };
  const requests = [];
  function XHR() {
    this.open = (m, url) => { this.url = url; };
    this.setRequestHeader = () => {};
    this.send = () => {
      requests.push(this.url);
      const u = this.url.split("?")[0];
      const body = u === "config" ? served.config : u === "albums" ? { albums: served.albums }
        : u === "photos" ? (served.photos ? { photos: served.photos } : {}) : {};
      this.status = 200;
      this.responseText = JSON.stringify(body);
      setImmediate(() => this.onload());
    };
  }
  function Image() { Object.defineProperty(this, "src", { set: (v) => { shown.push(decodeURIComponent(v.split("?")[0].replace("photo/", ""))); setImmediate(() => this.onload && this.onload()); } }); }
  let reloads = 0;
  const win = { devicePixelRatio: 1, localStorage: {}, location: { reload() { reloads++; } } };
  const sandbox = { document, window: win, XMLHttpRequest: XHR, Image, FormData: function () {}, console,
    setTimeout: () => 1, clearTimeout() {}, clearInterval() {}, setInterval: (f, ms) => { intervals.push({ f, ms }); return intervals.length; } };
  vm.runInNewContext(SRC, sandbox);
  const fire = (name) => (handlers[name] || []).forEach((f) => f({ target: null }));
  return { served, shown, requests, intervals, fire, document, reloads: () => reloads };
}

const settle = async () => { for (let i = 0; i < 6; i++) { await new Promise((r) => setImmediate(r)); } };
const slide = (t) => t.intervals[0].f; // the slideshow's own timer is registered first

test("the list is refreshed every 5 minutes, not every 6 hours", async () => {
  const t = load();
  await settle();
  assert.ok(t.intervals.some((i) => i.ms === 5 * 60 * 1000));
  assert.ok(!t.intervals.some((i) => i.ms === 6 * 3600 * 1000));
});

test("a refresh adds new photos and keeps showing the current one", async () => {
  const t = load();
  await settle();
  assert.deepEqual(t.shown, ["c"]);              // newest first: the list is reversed
  t.served.photos = ["a", "b", "c", "d"];        // d is the newest
  t.fire("visibilitychange");
  await settle();
  assert.deepEqual(t.shown, ["c"]);              // nothing on screen changed
  slide(t)();                                    // the next slide is the one after c in the new list: b
  await settle();
  assert.deepEqual(t.shown, ["c", "b"]);
});

test("returning to the foreground refreshes; going to the background does not", async () => {
  const t = load();
  await settle();
  const before = t.requests.filter((u) => u.startsWith("photos")).length;
  t.document.hidden = true;
  t.fire("visibilitychange");
  await settle();
  assert.equal(t.requests.filter((u) => u.startsWith("photos")).length, before);
  t.document.hidden = false;
  t.fire("visibilitychange");
  await settle();
  assert.equal(t.requests.filter((u) => u.startsWith("photos")).length, before + 1);
});

test("a removed current photo moves on to the next", async () => {
  const t = load();
  await settle();
  assert.deepEqual(t.shown, ["c"]);
  t.served.photos = ["a", "b"];
  t.fire("visibilitychange");
  await settle();
  assert.equal(t.shown.length, 2);
  assert.ok(["a", "b"].includes(t.shown[1]));
});

test("an unreadable answer keeps the list", async () => {
  const t = load();
  await settle();
  t.served.photos = undefined;
  t.fire("visibilitychange");
  await settle();
  slide(t)();
  await settle();
  assert.deepEqual(t.shown, ["c", "b"]);
});

test("shuffled: the order is kept, removed photos drop out, new ones are slipped in", async () => {
  const t = load({ shuffle: true });
  await settle();
  const first = t.shown[0];
  t.served.photos = ["a", "b", "c", "z"];
  t.fire("visibilitychange");
  await settle();
  assert.deepEqual(t.shown, [first]);
  const seen = new Set([first]);
  for (let i = 0; i < 3; i++) { slide(t)(); await settle(); seen.add(t.shown[t.shown.length - 1]); }
  assert.ok(seen.has("z"));
});

test("a new build of the page reloads it; the same build does not", async () => {
  const t = load();
  await settle();
  t.fire("visibilitychange");
  await settle();
  assert.equal(t.reloads(), 0);
  t.served.config.build = "b2";
  t.fire("visibilitychange");
  await settle();
  assert.equal(t.reloads(), 1);
});
