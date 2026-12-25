// test_controls.js: tap zones, pause, previous/next, the menu's seconds-per-photo choice. (Page: static/app.js.)
const test = require("node:test");
const assert = require("node:assert");

const { load, settle, SCREEN, DEFAULT_SECONDS } = require("./lib/page_harness.js");

const { w, h } = SCREEN;            // 900 x 1000: thirds at 300 and 600, top zone 150
const MID_Y = 500;
const LEFT = [100, MID_Y], MIDDLE = [450, MID_Y], RIGHT = [800, MID_Y];

// newest first, so the slideshow starts on "c"
async function started(opts) {
  const t = load(opts);
  await settle();
  return t;
}
const last = (t) => t.shown[t.shown.length - 1];

test("zones: the top 15 % opens the menu in every third; below it the thirds split at 300 and 600", async () => {
  for (const x of [0, 100, 299, 300, 450, 599, 600, 899]) {
    const t = await started();
    t.tap(x, 0);
    assert.equal(t.menuOpen(), true, "top tap at x=" + x);
  }
  const t = await started();
  t.tap(450, 149);                       // the last pixel row of the top zone
  assert.equal(t.menuOpen(), true);
  t.tap(450, 149);
  assert.equal(t.menuOpen(), false);
  const shownBefore = t.shown.length;
  for (const [x, expect] of [[0, "prev"], [299, "prev"], [300, "pause"], [599, "pause"], [600, "next"], [899, "next"]]) {
    const u = await started();
    u.tap(x, 150);                       // the first pixel row below the top zone
    await settle();
    assert.equal(u.menuOpen(), false);
    if (expect === "pause") { assert.equal(u.mark(), "show", "x=" + x); assert.equal(u.shown.length, 1); }
    else { assert.equal(u.shown.length, 2, expect + " at x=" + x); assert.equal(last(u), expect === "next" ? "b" : "a"); }
  }
  assert.equal(t.shown.length, shownBefore);
});

test("zones: on a short screen the top zone is at least 90 px", async () => {
  const t = await started();
  t.win.innerHeight = 400;               // 15 % would be 60
  t.tap(450, 89);
  assert.equal(t.menuOpen(), true);
  t.tap(450, 89);
  t.tap(450, 90);
  assert.equal(t.menuOpen(), false);
  assert.equal(t.mark(), "show");        // y = 90 is the middle third: pause
});

test("next and previous follow the list's order and wrap around", async () => {
  const t = await started();
  assert.deepEqual(t.shown, ["c"]);
  for (const want of ["b", "a", "c"]) { t.tap(...RIGHT); await settle(); assert.equal(last(t), want); }
  t.tap(...LEFT); await settle();
  assert.equal(last(t), "a");            // from the first photo back to the last
  t.tap(...LEFT); await settle();
  assert.equal(last(t), "b");
});

test("next and previous follow a shuffled order too", async () => {
  const t = await started({ shuffle: true });
  const order = [t.shown[0]];
  for (let i = 0; i < 3; i++) { t.tap(...RIGHT); await settle(); order.push(last(t)); }
  assert.equal(order[3], order[0]);      // three photos: the fourth is the first again
  assert.equal(new Set(order).size, 3);
  t.tap(...LEFT); await settle();
  assert.equal(last(t), order[2]);
});

test("a tap that moves the slideshow restarts the timer; tapping in a fade does not break it", async () => {
  const t = await started();
  const first = t.slide()[0];
  t.tap(...RIGHT); t.tap(...RIGHT);      // two taps before the first photo has loaded
  await settle();
  assert.equal(last(t), "a");
  assert.ok(first.cleared);
  assert.equal(t.slide().length, 1);
  assert.equal(t.slide()[0].ms, DEFAULT_SECONDS * 1000);
  t.slide()[0].f();                      // and the slideshow carries on from there
  await settle();
  assert.equal(last(t), "c");
});

test("the middle pauses and resumes, with a mark that fades", async () => {
  const t = await started();
  t.tap(...MIDDLE);
  assert.equal(t.mark(), "show");
  assert.match(t.el("pause").textContent, /\u275A/);
  t.runTimeouts();
  assert.equal(t.mark(), "");            // faded
  t.slide()[0].f(); await settle();
  assert.deepEqual(t.shown, ["c"]);      // paused: the timer does nothing
  t.tap(...MIDDLE);
  assert.match(t.el("pause").textContent, /\u25B6/);
  t.slide()[0].f(); await settle();
  assert.equal(last(t), "b");
});

test("paused stays paused across a list reload, and a removed current photo is not replaced", async () => {
  const t = await started();
  t.tap(...MIDDLE);
  t.served.photos = ["a", "b", "c", "d"];
  t.fire("visibilitychange"); await settle();
  t.slide()[0].f(); await settle();
  assert.deepEqual(t.shown, ["c"]);      // still paused, still showing c
  t.served.photos = ["a", "b"];          // c is gone
  t.fire("visibilitychange"); await settle();
  assert.deepEqual(t.shown, ["c"]);
  t.tap(...RIGHT); await settle();       // the next tap moves on from where it was, into the new list
  assert.ok(["a", "b"].includes(last(t)));
  t.slide()[0].f(); await settle();
  assert.equal(t.shown.length, 2);       // and it is still paused
});

test("with the menu open only the top and the menu answer", async () => {
  const t = await started();
  t.tap(450, 10);
  for (const [x, y] of [LEFT, MIDDLE, RIGHT]) { t.tap(x, y); }
  await settle();
  assert.equal(t.menuOpen(), true);
  assert.deepEqual(t.shown, ["c"]);
  assert.equal(t.mark(), "");
  t.fire("click", "inside", { clientX: 450, clientY: MID_Y });
  assert.equal(t.menuOpen(), true);
  t.tap(450, 10);
  assert.equal(t.menuOpen(), false);
});

test("the seconds menu offers 3, 5, 10 and 15, plus the add-on's default when it is another value", async () => {
  const t = await started();
  assert.deepEqual(t.el("seconds").options.map((o) => o.value), ["3", "5", "10", "15", String(DEFAULT_SECONDS)]);
  assert.equal(t.el("seconds").options[4].textContent, DEFAULT_SECONDS + " s (default)");
  assert.equal(t.el("seconds").value, String(DEFAULT_SECONDS));
  assert.equal(t.slide()[0].ms, DEFAULT_SECONDS * 1000);
  const u = await started({ seconds: 10 });
  assert.deepEqual(u.el("seconds").options.map((o) => o.value), ["3", "5", "10", "15"]);
  assert.equal(u.el("seconds").value, "10");
});

test("a choice takes effect at once, is remembered on the device, and wins over the default after a relaunch", async () => {
  const storage = {};
  const t = await started({ storage });
  t.el("seconds").value = "5";
  t.el("seconds").handlers.change();
  assert.equal(t.slide().length, 1);
  assert.equal(t.slide()[0].ms, 5000);
  assert.equal(storage.seconds, "5");
  const again = await started({ storage });  // the app is started again on the same device
  assert.equal(again.el("seconds").value, "5");
  assert.equal(again.slide()[0].ms, 5000);
  const bad = await started({ storage: { seconds: "7" } });   // not one of the choices: the default
  assert.equal(bad.slide()[0].ms, DEFAULT_SECONDS * 1000);
});
