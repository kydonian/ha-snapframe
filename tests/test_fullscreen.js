// test_fullscreen.js: the first tap asks for full screen; a missing, refused or throwing API falls back to the menu.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SRC = fs.readFileSync(path.join(__dirname, "../snapframe/rootfs/usr/share/snapframe/static/app.js"), "utf8");

function load(docExtras) {
  const els = {};
  const handlers = {};
  const el = (id) => els[id] || (els[id] = {
    id, style: {}, className: "", textContent: "", value: "", checked: false, files: [], children: [],
    addEventListener() {}, contains() { return false; }, appendChild() {},
  });
  const document = Object.assign({
    hidden: false,
    getElementById: el,
    createElement: () => el("x" + Math.random()),
    addEventListener: (n, f) => { (handlers[n] = handlers[n] || []).push(f); },
    documentElement: {},
  }, docExtras);
  el("menu").contains = (t) => t === "inside";
  function XHR() { this.open = () => {}; this.send = () => {}; this.setRequestHeader = () => {}; }
  const sandbox = { document, window: { devicePixelRatio: 1, localStorage: {} }, XMLHttpRequest: XHR,
    setTimeout: (f, ms) => { if (ms < 1000) { f(); } return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
    Image: function () {}, FormData: function () {}, console };
  vm.runInNewContext(SRC, sandbox);
  const fire = (name, target) => (handlers[name] || []).forEach((f) => f({ target }));
  return { document, el, fire, menuOpen: () => els.menu.style.display === "block" };
}

const settle = () => new Promise((r) => setImmediate(r));

test("first tap enters full screen and does not open the menu", async () => {
  let calls = 0;
  const t = load({});
  t.document.documentElement.requestFullscreen = () => { calls++; t.document.fullscreenElement = {}; return Promise.resolve(); };
  t.fire("click", "photo");
  await settle();
  assert.equal(calls, 1);
  assert.equal(t.menuOpen(), false);
  t.fire("click", "photo");  // now in full screen: an ordinary tap
  assert.equal(calls, 1);
  assert.equal(t.menuOpen(), true);
});

test("webkit-prefixed API is used when the standard one is missing", async () => {
  let calls = 0;
  const t = load({});
  t.document.documentElement.webkitRequestFullscreen = () => { calls++; };
  t.fire("click", "photo");
  await settle();
  assert.equal(calls, 1);
});

test("a refused request opens the menu and is not retried on every tap", async () => {
  let calls = 0;
  const t = load({});
  t.document.documentElement.requestFullscreen = () => { calls++; return Promise.reject(new Error("denied")); };
  t.fire("click", "photo");
  await settle();
  assert.equal(t.menuOpen(), true);
  t.fire("click", "photo");
  assert.equal(calls, 1);
});

test("no API: the tap opens the menu", () => {
  const t = load({});
  t.fire("click", "photo");
  assert.equal(t.menuOpen(), true);
});

test("a throwing API never throws out of the tap", () => {
  const t = load({});
  t.document.documentElement.requestFullscreen = () => { throw new Error("boom"); };
  assert.doesNotThrow(() => t.fire("click", "photo"));
  assert.equal(t.menuOpen(), true);
});

test("taps inside the menu are left to the menu", () => {
  let calls = 0;
  const t = load({});
  t.document.documentElement.requestFullscreen = () => { calls++; return Promise.resolve(); };
  t.fire("click", "inside");
  assert.equal(calls, 0);
});

test("returning to the foreground re-arms the request", async () => {
  let calls = 0;
  const t = load({});
  t.document.documentElement.requestFullscreen = () => { calls++; return Promise.reject(new Error("x")); };
  t.fire("click", "photo");
  await settle();
  t.fire("visibilitychange");
  t.fire("click", "photo");
  assert.equal(calls, 2);
});
