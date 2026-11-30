(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var root = document.documentElement;
  var inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  var money = function (n) { return "₹" + inr.format(n); };
  var PAGE = 12;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function img(src, alt, w, h, lazy) {
    var i = el("img");
    i.src = src; i.alt = alt; i.width = w; i.height = h; i.decoding = "async";
    if (lazy) i.loading = "lazy";
    return i;
  }
  function ext(a, href) { a.href = href; a.target = "_blank"; a.rel = "noopener"; return a; }
  function chips(list, hitSet) {
    var ul = el("ul", "chips");
    (list || []).forEach(function (t) {
      var li = el("li", "chip" + (hitSet ? " hit" : ""), t);
      ul.appendChild(li);
    });
    return ul;
  }
  function reviewLine(r) {
    var p = el("p", "rv");
    if (r.review_percent == null) { p.textContent = "No review score yet"; return p; }
    var b = el("b", null, Math.round(r.review_percent) + "% positive");
    p.appendChild(b);
    if (r.review_label) p.appendChild(document.createTextNode(" · " + r.review_label));
    return p;
  }
  function priceRow(r, steamLink) {
    var p = el("div", "price");
    p.appendChild(el("span", "now", r.price_final === 0 ? "Free" : money(r.price_final)));
    if (r.discount_pct > 0) p.appendChild(el("s", null, money(r.price_original)));
    if (steamLink) {
      var a = ext(el("a", "stl", "On Steam ↗"), r.store_url);
      a.setAttribute("aria-label", "View " + r.name + " on Steam (opens in a new tab)");
      p.appendChild(a);
    }
    return p;
  }
  function gameLink(r) { var a = el("a", null, r.name); a.href = "/game/" + encodeURIComponent(r.appid); return a; }
  function discBadge(r) {
    if (!(r.discount_pct > 0)) return null;
    var d = el("span", "disc", "−" + r.discount_pct + "%");
    return d;
  }

  /* ---------- deals ---------- */
  function dealCard(d, i) {
    var li = el("li", "card");
    var m = el("div", "media");
    m.appendChild(img(d.header_image, "Steam header art for " + d.name, 460, 215, i > 5));
    var b = discBadge(d); if (b) m.appendChild(b);
    li.appendChild(m);
    var body = el("div", "body");
    var h = el("h3"); h.appendChild(gameLink(d));
    body.appendChild(h);
    body.appendChild(priceRow(d, true));
    body.appendChild(reviewLine(d));
    body.appendChild(chips((d.tags || []).slice(0, 3)));
    li.appendChild(body);
    return li;
  }

  function collage(deals) {
    var tilt = $("tilt");
    if (!tilt) return;
    var cols = [[], [], []];
    deals.slice(0, 24).forEach(function (d, i) { cols[i % 3].push(d); });
    cols.forEach(function (list) {
      var col = el("div", "col");
      [0, 1].forEach(function (pass) {
        list.forEach(function (d, i) {
          col.appendChild(img(d.header_image, "", 460, 215, pass === 1 || i > 3));
        });
      });
      tilt.appendChild(col);
    });
  }

  var dealsCache = null;
  function loadDeals() {
    var grid = $("deals-grid");
    fetch("/api/deals").then(function (r) { if (!r.ok) throw new Error("deals"); return r.json(); }).then(function (j) {
      var deals = dealsCache = j.deals || [];
      if (!deals.length) throw new Error("empty");
      grid.textContent = "";
      deals.forEach(function (d, i) { grid.appendChild(dealCard(d, i)); });
      if (root.getAttribute("data-auth") !== "user") collage(deals);
    }).catch(function () {
      grid.textContent = "";
      var li = el("li"); li.className = "msg err";
      li.appendChild(el("h3", null, "Deals are loading slowly"));
      li.appendChild(el("p", null, "We could not fetch today's deals. Try again in a moment."));
      var b = el("button", "btn", "Try again"); b.type = "button"; b.addEventListener("click", function () { location.reload(); });
      li.appendChild(b);
      grid.appendChild(li);
    });
  }

  var pauseBtn = $("pause");
  if (pauseBtn) pauseBtn.addEventListener("click", function () {
    var on = pauseBtn.getAttribute("aria-pressed") !== "true";
    pauseBtn.setAttribute("aria-pressed", String(on));
    $("collage").classList.toggle("paused", on);
  });

  /* ---------- profile ---------- */
  function renderProfile(p) {
    $("s-owned").textContent = inr.format(p.games_owned || 0);
    $("s-hours").textContent = inr.format(Math.round(p.total_hours || 0));
    $("s-back").textContent = Math.round(p.backlog_percent || 0) + "%";
    var v = p.value || {};
    $("s-full").textContent = money(v.value_full || 0);
    $("s-now").textContent = money(v.value_now || 0);
    $("s-cph").textContent = v.cost_per_hour == null ? "—" : money(v.cost_per_hour);
    $("s-note").textContent = "Steam doesn’t share purchase history, so these use current Steam India prices." +
      (v.unpriced_games > 0 ? " " + inr.format(v.unpriced_games) + " delisted game" + (v.unpriced_games === 1 ? "" : "s") + " not counted." : "");
    $("d-sub").textContent = inr.format(p.games_played || 0) + " of " + inr.format(p.games_owned || 0) + " games played. Here is what we learned.";
    var ol = $("top5"); ol.textContent = "";
    (p.top_games || []).slice(0, 5).forEach(function (g) {
      var li = el("li");
      var wrap = el("span", "img");
      wrap.appendChild(img(g.header_image, "Header art for " + g.name, 460, 215, false));
      li.appendChild(wrap);
      li.appendChild(gameLink(g));
      li.appendChild(el("small", null, inr.format(Math.round(g.hours)) + " h played"));
      ol.appendChild(li);
    });
    var bars = $("bars"); bars.textContent = "";
    (p.top_tags || []).slice(0, 8).forEach(function (t) {
      var li = el("li");
      var w = Math.max(2, Math.min(100, Math.round(t.weight)));
      li.setAttribute("aria-label", t.name + ": " + w + " out of 100");
      li.appendChild(el("span", "t", t.name));
      var tr = el("span", "tr"); tr.setAttribute("aria-hidden", "true");
      var fill = el("i"); fill.style.setProperty("--w", w + "%");
      tr.appendChild(fill); li.appendChild(tr);
      li.appendChild(el("span", "n", String(w)));
      bars.appendChild(li);
    });
  }

  function loadProfile() {
    return fetch("/api/profile", { credentials: "same-origin" }).then(function (r) {
      if (r.status === 403) { $("dash-body").classList.add("hidden"); $("d-sub").textContent = "Your game details are private."; return; }
      if (r.status === 401) { forget(); location.reload(); return; }
      if (!r.ok) throw new Error("profile");
      return r.json().then(function (p) { renderProfile(p); });
    }).catch(function () {
      $("dash-body").classList.add("hidden");
      $("d-sub").textContent = "We could not load your profile stats. Your picks are below.";
    });
  }

  /* ---------- filters + recommendations ---------- */
  var state = { sort: "match", max: "", disc: "" };
  var SORTS = { match: 1, price: 1, discount: 1, reviews: 1 };
  var list = [], shown = 0, ctrl = null;

  function readUrl() {
    var q = new URLSearchParams(location.search);
    state.sort = SORTS[q.get("sort")] ? q.get("sort") : "match";
    state.max = /^\d{1,6}$/.test(q.get("max_price") || "") ? q.get("max_price") : "";
    state.disc = /^\d{1,3}$/.test(q.get("min_discount") || "") ? q.get("min_discount") : "";
  }
  function writeUrl() {
    var q = new URLSearchParams();
    if (state.sort !== "match") q.set("sort", state.sort);
    if (state.max) q.set("max_price", state.max);
    if (state.disc) q.set("min_discount", state.disc);
    var s = q.toString();
    history.replaceState(null, "", location.pathname + (s ? "?" + s : "") + location.hash);
  }
  function syncUi() {
    $("f-sort").value = state.sort;
    [["max", state.max], ["disc", state.disc]].forEach(function (g) {
      var btns = document.querySelectorAll('[data-group="' + g[0] + '"] .pill');
      var hit = false;
      Array.prototype.forEach.call(btns, function (b) { if (b.getAttribute("data-val") === g[1]) hit = true; });
      Array.prototype.forEach.call(btns, function (b) {
        b.setAttribute("aria-pressed", String(hit ? b.getAttribute("data-val") === g[1] : b.getAttribute("data-val") === ""));
      });
    });
  }
  function setFilter(k, v) { state[k] = v; syncUi(); writeUrl(); loadRecs(); }

  function recCard(r, i) {
    var li = el("li", "card rec");
    var m = el("div", "media");
    var inn = el("div", "media-in");
    inn.appendChild(img(r.header_image, "Steam header art for " + r.name, 460, 215, i > 2));
    var b = discBadge(r); if (b) inn.appendChild(b);
    m.appendChild(inn);
    var ring = el("div", "ring"); ring.setAttribute("role", "img");
    ring.setAttribute("aria-label", r.match_percent + " percent match");
    ring.style.setProperty("--p", String(Math.max(0, Math.min(100, r.match_percent))));
    var sp = el("span", null, String(r.match_percent)); sp.appendChild(el("small", null, "%"));
    ring.appendChild(sp); m.appendChild(ring);
    li.appendChild(m);
    var body = el("div", "body");
    var h3 = el("h3"); h3.appendChild(gameLink(r));
    body.appendChild(h3);
    body.appendChild(priceRow(r));
    body.appendChild(reviewLine(r));
    var because = el("div", "because");
    var shared = r.shared_tags || [];
    because.appendChild(el("span", null, shared.length ? "Because you like" : "Tags"));
    because.appendChild(chips(shared.length ? shared : (r.tags || []).slice(0, 3), shared.length > 0));
    body.appendChild(because);
    body.appendChild(el("p", "why", r.why || ""));
    var a = ext(el("a", "btn sm"), r.store_url);
    a.appendChild(document.createTextNode("View on Steam"));
    a.setAttribute("aria-label", "View " + r.name + " on Steam (opens in a new tab)");
    body.appendChild(a);
    li.appendChild(body);
    return li;
  }

  function skeleton(n) {
    var g = $("recs"); g.textContent = "";
    for (var i = 0; i < n; i++) { var s = el("li", "sk rec-sk"); s.setAttribute("aria-hidden", "true"); g.appendChild(s); }
  }
  function clearMsg() { $("recs-msg").textContent = ""; }
  function showMsg(node) { clearMsg(); $("recs").textContent = ""; $("count").textContent = ""; $("more").classList.add("hidden"); $("recs-msg").appendChild(node); }
  function retryBtn() {
    var b = el("button", "btn", "Try again"); b.type = "button"; b.addEventListener("click", loadRecs); return b;
  }
  function msg(title, text, err, extra) {
    var d = el("div", "msg" + (err ? " err" : ""));
    d.appendChild(el("h3", null, title));
    if (text) d.appendChild(el("p", null, text));
    if (extra) d.appendChild(extra);
    return d;
  }
  function privateGuide() {
    var d = msg("Your Steam game details are private", "We can only read your library when it is public. It takes about a minute to fix:", true);
    var ol = el("ol");
    ["Open your Steam profile, click Edit Profile, then Privacy Settings.",
     "Set My profile to Public.",
     "Set Game details to Public.",
     "Untick “Always keep my total playtime private even if users can see my game details”.",
     "Come back here and press Try again."].forEach(function (t) { ol.appendChild(el("li", null, t)); });
    d.appendChild(ol);
    var p = el("p"); p.appendChild(ext(el("a", null, "Open Steam privacy settings"), "https://steamcommunity.com/my/edit/settings"));
    d.appendChild(p); d.appendChild(retryBtn());
    return d;
  }
  function emptyState() {
    var d = el("div", "msg");
    var tip = null;
    var steps = ["200", "500", "1000"];
    if (state.max && steps.indexOf(state.max) < steps.length - 1) {
      var nxt = steps[steps.indexOf(state.max) + 1];
      d.appendChild(el("h3", null, "No picks under " + money(+state.max) + (state.disc ? " with " + state.disc + "%+ off" : "")));
      d.appendChild(el("p", null, "Nothing on sale fits those filters right now. Try a higher budget."));
      tip = el("button", "btn", "Try " + money(+nxt)); tip.type = "button";
      tip.addEventListener("click", function () { setFilter("max", nxt); });
    } else {
      d.appendChild(el("h3", null, "No picks match these filters"));
      d.appendChild(el("p", null, "Nothing on sale fits right now. Loosen a filter, or check back after the next sale."));
    }
    if (tip) d.appendChild(tip);
    if (state.max || state.disc) {
      var c = el("button", "btn ghost", "Clear filters"); c.type = "button";
      c.addEventListener("click", function () { state.max = ""; state.disc = ""; syncUi(); writeUrl(); loadRecs(); });
      d.appendChild(document.createTextNode(" ")); d.appendChild(c);
    }
    return d;
  }

  function renderMore() {
    var g = $("recs");
    var end = Math.min(list.length, shown + PAGE);
    for (var i = shown; i < end; i++) g.appendChild(recCard(list[i], i));
    shown = end;
    $("more").classList.toggle("hidden", shown >= list.length);
    $("count").textContent = list.length + (list.length === 1 ? " pick" : " picks") + " · showing " + shown;
  }

  function loadRecs() {
    if (ctrl) ctrl.abort();
    ctrl = window.AbortController ? new AbortController() : null;
    var q = new URLSearchParams({ sort: state.sort });
    if (state.max) q.set("max_price", state.max);
    if (state.disc) q.set("min_discount", state.disc);
    clearMsg(); $("more").classList.add("hidden"); $("count").textContent = "Finding games for you…";
    skeleton(PAGE);
    var mine = ctrl;
    fetch("/api/recommendations?" + q.toString(), { credentials: "same-origin", signal: mine ? mine.signal : undefined }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, body: j }; });
    }).then(function (x) {
      if (x.status === 200) {
        list = x.body.recommendations || []; shown = 0; $("recs").textContent = "";
        if (!list.length) { showMsg(emptyState()); return; }
        renderMore(); return;
      }
      if (x.status === 401) { forget(); location.reload(); return; }
      if (x.status === 403 && x.body.error === "private_profile") { showMsg(privateGuide()); return; }
      if (x.status === 429) { showMsg(msg("Slow down a little", "You have made a lot of requests in a minute. Wait a moment, then try again.", true, retryBtn())); return; }
      if (x.status === 503) { showMsg(msg("Picks are unavailable right now", "Steam data is not available at the moment (no API key or the daily budget is used up). Please try again later.", true, retryBtn())); return; }
      showMsg(msg("Steam is not responding", "Something went wrong talking to Steam. Please try again in a moment.", true, retryBtn()));
    }).catch(function (e) {
      if (e && e.name === "AbortError") return;
      showMsg(msg("Connection problem", "We could not reach the server. Check your connection and try again.", true, retryBtn()));
    });
  }

  /* ---------- auth ---------- */
  function forget() {
    try { localStorage.removeItem("sr_user"); localStorage.removeItem("sr_me"); } catch (e) { /* ignore */ }
    document.cookie = "sr_hint=; Max-Age=0; Path=/; SameSite=Lax";
  }

  function loadSalesTotal() {
    fetch("/api/sales?per_page=1").then(function (r) { if (!r.ok) throw new Error("sales"); return r.json(); }).then(function (j) {
      if (j.total > 0) $("all-sales").textContent = "See all " + inr.format(j.total) + " games on sale →";
    }).catch(function () { /* keep the generic label */ });
  }

  function paintMe(me) {
    var name = me.name || "Steam user";
    if (me.avatar) { $("avatar").src = me.avatar; $("d-avatar").src = me.avatar; }
    $("uname").textContent = name;
    var h1 = $("h1"); h1.textContent = "Welcome back, " + name;
    $("h1-slot").appendChild(h1);
    document.title = name + " - Your picks - Steam Game Recommender";
  }

  /* Wire the filters and fire /api/profile + /api/recommendations in parallel (not chained behind /api/me). */
  var started = false;
  function startDashboard() {
    if (started) return;
    started = true;
    readUrl(); syncUi();
    $("f-sort").addEventListener("change", function () { setFilter("sort", this.value); });
    Array.prototype.forEach.call(document.querySelectorAll(".fg[data-group] .pill"), function (b) {
      b.addEventListener("click", function () { setFilter(b.parentNode.getAttribute("data-group"), b.getAttribute("data-val")); });
    });
    $("more").addEventListener("click", renderMore);
    loadProfile();
    loadRecs();
  }

  function init() {
    loadDeals();
    loadSalesTotal();
    if (root.getAttribute("data-auth") === "user") {  // signed-in hint (boot.js): paint the shell and start loading now
      try { var c = JSON.parse(localStorage.getItem("sr_me") || "null"); if (c) paintMe(c); } catch (e) { /* ignore */ }
      startDashboard();
    }
    fetch("/api/me", { credentials: "same-origin" }).then(function (r) {
      if (r.status !== 200) throw new Error("anon");
      return r.json();
    }).then(function (me) {
      root.setAttribute("data-auth", "user");
      try { localStorage.setItem("sr_user", "1"); localStorage.setItem("sr_me", JSON.stringify({ name: me.name, avatar: me.avatar })); } catch (e) { /* ignore */ }
      paintMe(me);
      startDashboard();
    }).catch(function () {
      forget(); root.setAttribute("data-auth", "anon");
      if (dealsCache && !$("tilt").firstChild) collage(dealsCache);
    });
  }
  init();
})();
