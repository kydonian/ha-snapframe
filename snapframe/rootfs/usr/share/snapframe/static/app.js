// app.js: slideshow, album picker, upload and night mode. Plain ES5 for old iPad Safari.
(function () {
  // Tap zones (README, "Controls"). The top zone opens and closes the menu and wins over the thirds below it: the top
  // TOP_ZONE of the screen's height, at least TOP_ZONE_MIN_PX. The rest is split into thirds: left = previous,
  // middle = pause or resume, right = next.
  var TOP_ZONE = 0.15, TOP_ZONE_MIN_PX = 90;
  var LEFT_THIRD = 1 / 3, RIGHT_THIRD = 2 / 3;
  // Seconds per photo the menu offers; the add-on's slideshow_seconds is the default, and is listed too if it is not one.
  var SECONDS = [3, 5, 10, 15];
  // How long the pause mark stays before it fades.
  var PAUSE_MARK_MS = 700;
  var cfg = { slideshow_seconds: 30, sleep_start: "", sleep_end: "" };
  var photos = [], idx = 0, timer = null, front = 0, loadId = 0, current = "";
  var REFRESH_MS = 5 * 60 * 1000;
  var paused = false, seconds = 30, markTimer = null;
  var layers = [document.getElementById("layer-a"), document.getElementById("layer-b")];
  var $ = function (id) { return document.getElementById(id); };
  var menuTimer = null;

  function store(key, val) {
    try { if (val === undefined) { return window.localStorage.getItem(key); } window.localStorage.setItem(key, val); }
    catch (e) { return null; }
  }
  function getJSON(url, cb) {
    var x = new XMLHttpRequest();
    x.open("GET", url);
    x.onload = function () {
      if (x.status === 401) { return say("Not signed in. Open the one-time link (/?token=…) once."); }
      if (x.status !== 200) { return cb(null); }
      try { cb(JSON.parse(x.responseText)); } catch (e) { cb(null); }
    };
    x.onerror = function () { cb(null); };
    x.send();
  }
  function say(text) { var m = $("message"); m.textContent = text; m.style.display = text ? "block" : "none"; }
  function enc(rel) { return rel.split("/").map(encodeURIComponent).join("/"); }

  function minutes(hhmm) {
    var m = /^(\d{1,2}):(\d{2})$/.exec(hhmm || "");
    return m ? parseInt(m[1], 10) * 60 + parseInt(m[2], 10) : null;
  }
  function sleeping() {
    var s = minutes(cfg.sleep_start), e = minutes(cfg.sleep_end);
    if (s === null || e === null || s === e) { return false; }
    var d = new Date(), now = d.getHours() * 60 + d.getMinutes();
    return s < e ? (now >= s && now < e) : (now >= s || now < e);
  }
  function checkSleep() {
    var asleep = sleeping();
    $("sleep").style.display = asleep ? "block" : "none";
    return asleep;
  }

  function show(rel) {
    current = rel;
    var id = ++loadId, url = "photo/" + enc(rel) + "?w=" + (window.devicePixelRatio > 1 ? 2048 : 1600);
    var img = new Image();
    img.onload = function () {
      if (id !== loadId) { return; }
      var next = layers[1 - front], prev = layers[front];
      next.style.backgroundImage = "url('" + url.replace(/'/g, "%27").replace(/\(/g, "%28").replace(/\)/g, "%29") + "')";
      next.className = "layer on";
      prev.className = "layer";
      front = 1 - front;
      say("");
    };
    img.onerror = function () { if (id === loadId) { advance(); } };
    img.src = url;
    getJSON("meta/" + enc(rel), function (m) { if (id === loadId) { $("date").textContent = m ? m.date : ""; } });
  }
  function advance() {
    if (!photos.length) { return; }
    idx = (idx + 1) % photos.length;
    show(photos[idx]);
  }
  function previous() {
    if (!photos.length) { return; }
    idx = idx <= 0 ? photos.length - 1 : idx - 1;
    show(photos[idx]);
  }
  function tick() {
    if (!paused && !checkSleep()) { advance(); }
  }
  function startTimer() {
    clearInterval(timer);
    timer = setInterval(tick, seconds * 1000);
  }
  // A tap that moves the slideshow: the next photo's time starts now.
  function step(fn) { fn(); startTimer(); }
  function mark(text) {
    var m = $("pause");
    m.textContent = text;
    m.className = "show";
    clearTimeout(markTimer);
    markTimer = setTimeout(function () { m.className = ""; }, PAUSE_MARK_MS);
  }
  function togglePause() {
    paused = !paused;
    mark(paused ? "\u275A\u275A" : "\u25B6");
    if (!paused) { startTimer(); }
  }
  // "top", "prev", "pause" or "next" for a tap at x, y on a screen w by h.
  function zoneFor(x, y, w, h) {
    if (y < Math.max(TOP_ZONE * h, TOP_ZONE_MIN_PX)) { return "top"; }
    if (x < w * LEFT_THIRD) { return "prev"; }
    return x >= w * RIGHT_THIRD ? "next" : "pause";
  }
  // The choices: the four, and the default if it is not one of them; the device's own pick if it is still one of those.
  function buildSeconds() {
    var sel = $("seconds"), def = Math.round(cfg.slideshow_seconds) || 30, list = SECONDS.slice(), i;
    if (list.indexOf(def) < 0) { list.push(def); list.sort(function (a, b) { return a - b; }); }
    sel.innerHTML = "";
    for (i = 0; i < list.length; i++) {
      var o = document.createElement("option");
      o.value = String(list[i]);
      o.textContent = list[i] + " s" + (list[i] === def && SECONDS.indexOf(def) < 0 ? " (default)" : "");
      sel.appendChild(o);
    }
    var kept = parseInt(store("seconds"), 10);
    seconds = list.indexOf(kept) >= 0 ? kept : def;
    sel.value = String(seconds);
  }
  function shuffle(a) {
    for (var i = a.length - 1; i > 0; i--) {
      var j = Math.floor(Math.random() * (i + 1)), t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a;
  }
  function loadPhotos() {
    var album = $("album").value;
    getJSON("photos" + (album ? "?album=" + encodeURIComponent(album) : ""), function (r) {
      if (!r) { return; }
      photos = $("shuffle").checked ? shuffle(r.photos.slice()) : r.photos.slice().reverse();
      idx = -1;
      if (!photos.length) { say("No photos yet. Tap the top of the screen, then Upload."); return; }
      advance();
    });
  }
  // Pick up photos added or removed since the list was loaded, without a restart, a flash or a change of the photo on
  // screen: the list is swapped underneath. A removed current photo moves on to the next. The page's own code is
  // checked too: a new build (the add-on was updated) reloads the page.
  function refreshPhotos() {
    getJSON("config", function (c) {
      if (c && c.build && cfg.build && c.build !== cfg.build) { window.location.reload(); }
    });
    var album = $("album").value;
    getJSON("photos" + (album ? "?album=" + encodeURIComponent(album) : ""), function (r) {
      if (!r || !r.photos) { return; }
      if (!photos.length) { loadPhotos(); return; }
      var fresh = r.photos, i, pos;
      if ($("shuffle").checked) {
        var have = {}, kept = [], later = [];
        for (i = 0; i < fresh.length; i++) { have[fresh[i]] = true; }
        for (i = 0; i < photos.length; i++) { if (have[photos[i]]) { kept.push(photos[i]); } }
        var known = {};
        for (i = 0; i < kept.length; i++) { known[kept[i]] = true; }
        for (i = 0; i < fresh.length; i++) { if (!known[fresh[i]]) { later.push(fresh[i]); } }
        var at = Math.max(0, kept.indexOf(current) + 1);
        for (i = 0; i < later.length; i++) {
          pos = at + Math.floor(Math.random() * (kept.length - at + 1));
          kept.splice(pos, 0, later[i]);
        }
        photos = kept;
      } else {
        photos = fresh.slice().reverse();
      }
      var where = photos.indexOf(current);
      if (where >= 0) { idx = where; return; }
      if (!photos.length) { photos = []; say("No photos yet. Tap the top of the screen, then Upload."); return; }
      if (paused) { idx = Math.min(idx, photos.length) - 1; return; }  // keep the picture; the next tap moves on
      idx = -1;
      advance();
    });
  }
  function loadAlbums(cb) {
    getJSON("albums", function (r) {
      var sel = $("album"), keep = store("album") || "";
      sel.innerHTML = "";
      var all = document.createElement("option"); all.value = ""; all.textContent = "All photos"; sel.appendChild(all);
      ((r && r.albums) || []).forEach(function (a) {
        var o = document.createElement("option"); o.value = a; o.textContent = a; sel.appendChild(o);
      });
      sel.value = keep;
      if (sel.value !== keep) { sel.value = ""; }
      cb();
    });
  }

  function menuOpen() { return $("menu").style.display === "block"; }
  function openMenu() {
    $("menu").style.display = "block";
    clearTimeout(menuTimer);
    menuTimer = setTimeout(closeMenu, 20000);
  }
  function closeMenu() { $("menu").style.display = "none"; }

  function upload(files) {
    var queue = Array.prototype.slice.call(files), ok = 0, failed = 0, album = $("album").value;
    function next() {
      if (!queue.length) {
        $("status").textContent = "Uploaded " + ok + (failed ? ", failed " + failed : "");
        loadPhotos();
        return;
      }
      var f = queue.shift(), form = new FormData(), x = new XMLHttpRequest();
      form.append("file", f);
      form.append("album", album);
      x.open("POST", "upload");
      x.setRequestHeader("X-Requested-With", "snapframe");
      x.onload = function () { if (x.status === 200) { ok++; } else { failed++; } next(); };
      x.onerror = function () { failed++; next(); };
      $("status").textContent = "Uploading " + f.name + " (" + queue.length + " more)";
      x.send(form);
    }
    next();
  }

  // No bounce, pinch or double-tap zoom: the page is a fixed frame. Only the menu may take touches.
  document.addEventListener("touchmove", function (e) {
    if (!$("menu").contains(e.target)) { e.preventDefault(); }
  }, { passive: false });
  ["gesturestart", "gesturechange", "gestureend"].forEach(function (n) {
    document.addEventListener(n, function (e) { e.preventDefault(); });
  });

  // Full screen: the first tap after launch, after returning to the foreground, or after leaving full
  // screen asks the browser for it (it needs a tap), and also does its zone action. If there is no Fullscreen API
  // or the browser refuses, nothing else changes: the tap is still a tap.
  var fsArmed = true;
  function fsActive() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
  function fsRequest(done) {
    try {
      var el = document.documentElement, fn = el.requestFullscreen || el.webkitRequestFullscreen;
      if (!fn || document.fullscreenEnabled === false || document.webkitFullscreenEnabled === false) { return false; }
      var r = fn.call(el);
      if (r && r.then) { r.then(function () { done(true); }, function () { done(false); }); }
      else { setTimeout(function () { done(fsActive()); }, 400); }
      return true;
    } catch (err) { return false; }
  }
  function fsRearm() { if (!fsActive()) { fsArmed = true; } }
  document.addEventListener("fullscreenchange", fsRearm);
  document.addEventListener("webkitfullscreenchange", fsRearm);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { fsRearm(); refreshPhotos(); } });

  document.addEventListener("click", function (e) {
    if ($("menu").contains(e.target)) { return; }
    if (fsArmed && !fsActive()) {
      fsArmed = false;
      fsRequest(function () {});
    }
    var zone = zoneFor(e.clientX, e.clientY, window.innerWidth, window.innerHeight);
    if (zone === "top") { if (menuOpen()) { closeMenu(); } else { openMenu(); } return; }
    if (menuOpen()) { return; }  // with the menu open only the top and the menu itself answer: no stray taps
    if (zone === "prev") { step(previous); } else if (zone === "next") { step(advance); } else { togglePause(); }
  });
  $("close").addEventListener("click", closeMenu);
  $("seconds").addEventListener("change", function () {
    seconds = parseInt($("seconds").value, 10) || seconds;
    store("seconds", String(seconds));
    startTimer();
  });
  $("album").addEventListener("change", function () { store("album", $("album").value); loadPhotos(); });
  $("shuffle").addEventListener("change", function () { store("shuffle", this.checked ? "1" : "0"); loadPhotos(); });
  $("file").addEventListener("change", function () { if (this.files.length) { upload(this.files); } });

  $("shuffle").checked = store("shuffle") === "1";
  getJSON("config", function (c) {
    if (!c) { return; }
    cfg = c;
    checkSleep();
    loadAlbums(loadPhotos);
    buildSeconds();
    startTimer();
    setInterval(checkSleep, 30000);
    setInterval(refreshPhotos, REFRESH_MS);
  });
})();
