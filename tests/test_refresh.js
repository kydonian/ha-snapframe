// test_refresh.js: the photo list is re-read every 5 minutes and when the page comes back to the foreground, without a
// restart or a change of the photo on screen; a removed current photo moves on; a new build of the page reloads it.
const test = require("node:test");
const assert = require("node:assert");

const { load, settle } = require("./lib/page_harness.js");

// the slideshow's own timer
const slide = (t) => t.slide()[0].f;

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
