// page_harness.js: runs the page's app.js in a vm with a fake DOM, a fake server and a fake clock, for the node tests.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SRC = fs.readFileSync(path.join(__dirname, "../../snapframe/rootfs/usr/share/snapframe/static/app.js"), "utf8");

// A 900 x 1000 screen: thirds are 300 px wide, and the top zone (15 % of 1000) is 150 px.
const SCREEN = { w: 900, h: 1000 };
// The default `slideshow_seconds` of the fake add-on: 20, which is not one of the menu's four and does not clash with
// the page's other timers (30 s sleep check, 5 min list refresh).
const DEFAULT_SECONDS = 20;

function load({ shuffle = false, storage = {}, photos = ["a", "b", "c"], seconds = DEFAULT_SECONDS } = {}) {
  const els = {};
  const handlers = {};
  const intervals = [];
  const timeouts = [];
  const served = { config: { slideshow_seconds: seconds, sleep_start: "", sleep_end: "", build: "b1" }, photos, albums: [] };
  const shown = [];
  const requests = [];
  let reloads = 0;
  const el = (id) => els[id] || (els[id] = {
    id, style: {}, className: "", textContent: "", value: "", checked: false, files: [], children: [], options: [],
    addEventListener(n, f) { (this.handlers = this.handlers || {})[n] = f; }, contains() { return false; },
    appendChild(c) { this.options.push(c); if (this.value === "" && this.options.length === 1) { this.firstOption = c; } },
    set innerHTML(v) { this.options = []; },
  });
  el("shuffle").checked = shuffle;
  const document = {
    hidden: false, getElementById: el, createElement: () => ({ style: {}, value: "", textContent: "" }), documentElement: {},
    addEventListener: (n, f) => { (handlers[n] = handlers[n] || []).push(f); },
  };
  el("menu").contains = (t) => t === "inside";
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
  function Image() {
    Object.defineProperty(this, "src", {
      set: (v) => { shown.push(decodeURIComponent(v.split("?")[0].replace("photo/", ""))); setImmediate(() => this.onload && this.onload()); },
    });
  }
  const win = {
    devicePixelRatio: 1, innerWidth: SCREEN.w, innerHeight: SCREEN.h, location: { reload() { reloads++; } },
    localStorage: { getItem: (k) => (k in storage ? storage[k] : null), setItem: (k, v) => { storage[k] = String(v); } },
  };
  const sandbox = {
    document, window: win, XMLHttpRequest: XHR, Image, FormData: function () {}, console,
    setTimeout: (f, ms) => { timeouts.push({ f, ms, done: false }); return timeouts.length; },
    clearTimeout: (id) => { if (timeouts[id - 1]) { timeouts[id - 1].done = true; } },
    setInterval: (f, ms) => { intervals.push({ f, ms, cleared: false }); return intervals.length; },
    clearInterval: (id) => { if (intervals[id - 1]) { intervals[id - 1].cleared = true; } },
  };
  vm.runInNewContext(SRC, sandbox);
  const fire = (name, target, props) => (handlers[name] || []).forEach((f) => f(Object.assign({ target }, props)));
  return {
    served, shown, requests, intervals, storage, document, win, el, fire,
    reloads: () => reloads,
    tap: (x, y) => fire("click", "photo", { clientX: x, clientY: y }),
    // the running timers: the slideshow's is the one that is neither the 30 s sleep check nor the 5 min refresh
    slide: () => intervals.filter((i) => !i.cleared && i.ms !== 30000 && i.ms !== 300000),
    menuOpen: () => el("menu").style.display === "block",
    mark: () => el("pause").className,
    runTimeouts: () => timeouts.filter((t) => !t.done).forEach((t) => { t.done = true; t.f(); }),
  };
}

const settle = async () => { for (let i = 0; i < 6; i++) { await new Promise((r) => setImmediate(r)); } };

module.exports = { load, settle, SCREEN, DEFAULT_SECONDS };
