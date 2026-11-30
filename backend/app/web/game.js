(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var root = document.documentElement;
  var NS = "http://www.w3.org/2000/svg";
  var inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  var num = new Intl.NumberFormat("en-US");
  var compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
  var money = function (n) { return "₹" + inr.format(n); };
  var appid = (document.body.getAttribute("data-appid") || "").replace(/\D/g, "");
  var charts = [];

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function svg(tag, attrs, text) {
    var e = document.createElementNS(NS, tag);
    for (var k in attrs) if (Object.prototype.hasOwnProperty.call(attrs, k)) e.setAttribute(k, attrs[k]);
    if (text != null) e.textContent = text;
    return e;
  }
  function isHttps(u) { return typeof u === "string" && /^https:\/\//i.test(u); }
  function dayLabel(iso) { // "2026-11-30" -> "30 Nov 2026" (calendar date, no timezone shift)
    var p = String(iso).split("-");
    if (p.length !== 3) return String(iso);
    return new Date(Date.UTC(+p[0], +p[1] - 1, +p[2])).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  }
  function dayMs(iso) { var p = String(iso).split("-"); return Date.UTC(+p[0], +p[1] - 1, +p[2]); }
  function forget() { try { localStorage.removeItem("sr_user"); } catch (e) { /* ignore */ } }

  /* ---------- hand-rolled SVG chart ---------- */
  var H = 230, ML = 52, MR = 16, MT = 14, MB = 30;

  function niceMax(v) {
    if (!(v > 0)) return 1;
    var p = Math.pow(10, Math.floor(Math.log(v) / Math.LN10)), m = v / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
  }

  /* cfg: host, pts [{x(ms), y, ...}], step, area, x0, x1, yFmt, xFmt(ms), tip(pt), title, desc, label, mark (index|null), markText */
  function drawChart(cfg) {
    var host = cfg.host;
    var W = Math.max(240, Math.floor(host.clientWidth || 300));
    var pw = W - ML - MR, ph = H - MT - MB;
    var pts = cfg.pts;
    var ymax = niceMax(Math.max.apply(null, pts.map(function (p) { return p.y; })));
    var x0 = cfg.x0, x1 = cfg.x1 > cfg.x0 ? cfg.x1 : cfg.x0 + 1;
    var X = function (t) { return ML + pw * (t - x0) / (x1 - x0); };
    var Y = function (v) { return MT + ph * (1 - v / ymax); };
    var uid = cfg.id;

    var s = svg("svg", { width: W, height: H, viewBox: "0 0 " + W + " " + H, role: "img", "aria-labelledby": uid + "-t " + uid + "-d", "class": "ch" });
    s.appendChild(svg("title", { id: uid + "-t" }, cfg.title));
    s.appendChild(svg("desc", { id: uid + "-d" }, cfg.desc));
    [0, 0.5, 1].forEach(function (f) {
      var y = Y(ymax * f);
      s.appendChild(svg("line", { x1: ML, x2: W - MR, y1: y, y2: y, "class": "ch-grid" }));
      s.appendChild(svg("text", { x: ML - 8, y: y + 4, "text-anchor": "end", "class": "ch-t", "aria-hidden": "true" }, cfg.yFmt(ymax * f)));
    });
    [[x0, "start", ML], [(x0 + x1) / 2, "middle", ML + pw / 2], [x1, "end", ML + pw]].forEach(function (a) {
      s.appendChild(svg("text", { x: a[2], y: H - 8, "text-anchor": a[1], "class": "ch-t", "aria-hidden": "true" }, cfg.xFmt(a[0])));
    });
    var d = "";
    pts.forEach(function (p, i) {
      var x = X(p.x), y = Y(p.y);
      if (i === 0) d = "M" + x.toFixed(1) + " " + y.toFixed(1);
      else d += cfg.step ? " H" + x.toFixed(1) + " V" + y.toFixed(1) : " L" + x.toFixed(1) + " " + y.toFixed(1);
    });
    var last = pts[pts.length - 1];
    if (cfg.step) d += " H" + X(x1).toFixed(1);
    var endX = cfg.step ? X(x1) : X(last.x);
    if (cfg.area) s.appendChild(svg("path", { d: d + " V" + Y(0).toFixed(1) + " H" + X(pts[0].x).toFixed(1) + " Z", "class": "ch-area", "aria-hidden": "true" }));
    s.appendChild(svg("path", { d: d, "class": "ch-line", fill: "none", "aria-hidden": "true" }));
    if (pts.length === 1) s.appendChild(svg("circle", { cx: X(pts[0].x), cy: Y(pts[0].y), r: 3.5, "class": "ch-pt" }));
    var markEl = null;
    if (cfg.mark != null) {
      var mp = pts[cfg.mark], mx = X(mp.x), my = Y(mp.y);
      s.appendChild(svg("circle", { cx: mx, cy: my, r: 5, "class": "ch-low" }));
      var anchor = mx < ML + 90 ? "start" : mx > W - MR - 90 ? "end" : "middle";
      var ty = my > MT + 26 ? my - 11 : my + 20;
      s.appendChild(svg("text", { x: mx, y: ty, "text-anchor": anchor, "class": "ch-m", "aria-hidden": "true" }, cfg.markText));
    }
    var cur = svg("line", { x1: 0, x2: 0, y1: MT, y2: MT + ph, "class": "ch-cur hidden" });
    var dot = svg("circle", { cx: 0, cy: 0, r: 4.5, "class": "ch-dot hidden" });
    s.appendChild(cur); s.appendChild(dot);

    var tip = el("div", "tip hidden"); tip.setAttribute("aria-hidden", "true");
    var live = el("div", "sr"); live.setAttribute("aria-live", "polite");
    host.textContent = "";
    host.appendChild(s); host.appendChild(tip); host.appendChild(live);
    host.setAttribute("tabindex", "0");
    host.setAttribute("role", "group");
    host.setAttribute("aria-label", cfg.label + " Focus the chart, then use the left and right arrow keys to read values.");

    var idx = -1;
    function show(i, announce) {
      idx = Math.max(0, Math.min(pts.length - 1, i));
      var p = pts[idx], x = X(p.x), y = Y(p.y), txt = cfg.tip(p);
      cur.setAttribute("x1", x); cur.setAttribute("x2", x); dot.setAttribute("cx", x); dot.setAttribute("cy", y);
      cur.classList.remove("hidden"); dot.classList.remove("hidden");
      tip.textContent = txt; tip.classList.remove("hidden");
      var tw = tip.offsetWidth, left = Math.max(4, Math.min(W - tw - 4, x - tw / 2));
      tip.style.setProperty("--tx", left + "px");
      tip.style.setProperty("--ty", Math.max(0, y - 46) + "px");
      if (announce) live.textContent = txt;
    }
    function hide() { cur.classList.add("hidden"); dot.classList.add("hidden"); tip.classList.add("hidden"); idx = -1; }
    function nearest(clientX) {
      var r = s.getBoundingClientRect(), t = x0 + (x1 - x0) * ((clientX - r.left - ML) / pw), best = 0, bd = Infinity;
      for (var i = 0; i < pts.length; i++) { var dd = Math.abs(pts[i].x - t); if (dd < bd) { bd = dd; best = i; } }
      return best;
    }
    s.addEventListener("pointermove", function (e) { show(nearest(e.clientX), false); });
    s.addEventListener("pointerdown", function (e) { show(nearest(e.clientX), false); });
    host.addEventListener("pointerleave", function () { if (document.activeElement !== host) hide(); });
    host.addEventListener("focus", function () { show(idx < 0 ? pts.length - 1 : idx, true); });
    host.addEventListener("blur", hide);
    host.addEventListener("keydown", function (e) {
      var n = idx < 0 ? pts.length - 1 : idx;
      if (e.key === "ArrowLeft") n -= 1; else if (e.key === "ArrowRight") n += 1;
      else if (e.key === "Home") n = 0; else if (e.key === "End") n = pts.length - 1; else return;
      e.preventDefault(); show(n, true);
    });
  }

  function placeholder(host, text) {
    host.textContent = "";
    host.removeAttribute("tabindex"); host.removeAttribute("role"); host.removeAttribute("aria-label");
    host.appendChild(el("p", "chart-empty", text));
  }

  /* ---------- players ---------- */
  var tFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  var dFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });

  function renderPlayers(g) {
    var now = g.players, big = $("pl-now"), host = $("pl-chart"), sum = $("pl-sum");
    big.textContent = now ? num.format(now.current) : "—";
    var hist = g.player_history || [];
    var since = (g.tracking_since && g.tracking_since.players) || g.today;
    var src = now ? (now.source === "live" ? "playing right now" : "last recorded " + dayLabel(now.as_of)) : "no count available from Steam right now";
    if (hist.length < 6) {
      sum.textContent = (now ? "Players " + src + ". " : "Player count: " + src + ". ");
      placeholder(host, "Tracking since " + dayLabel(since) + " — the chart fills in over time.");
      return;
    }
    var pts = hist.map(function (h) { return { x: h.ts * 1000, y: h.players, peak: h.peak }; });
    var peak = pts.reduce(function (a, p) { return (p.peak || p.y) > (a.peak || a.y) ? p : a; });
    var low = pts.reduce(function (a, p) { return p.y < a.y ? p : a; });
    var span = Math.max(1, Math.round((pts[pts.length - 1].x - pts[0].x) / 86400000));
    var text = "Players " + src + ". Over the last " + span + " day" + (span === 1 ? "" : "s") + ": peak " + num.format(peak.peak || peak.y) +
      " on " + dFmt.format(new Date(peak.x)) + ", lowest " + num.format(low.y) + ". Tracking since " + dayLabel(since) + ".";
    sum.textContent = text;
    var cfg = {
      id: "plc", host: host, pts: pts, step: false, area: true, x0: pts[0].x, x1: pts[pts.length - 1].x,
      yFmt: function (v) { return compact.format(v); }, xFmt: function (t) { return dFmt.format(new Date(t)); },
      tip: function (p) { return tFmt.format(new Date(p.x)) + " · " + num.format(p.y) + " players"; },
      title: "Players over time for " + g.name, desc: text, label: "Line chart of concurrent players, last " + span + " days.", mark: null
    };
    charts.push(cfg); drawChart(cfg);
  }

  /* ---------- price ---------- */
  function renderPrice(g) {
    var big = $("pr-now"), host = $("pr-chart"), sum = $("pr-sum");
    big.textContent = !g.has_price && !g.is_free ? "—" : g.is_free || g.price_final === 0 ? "Free" : money(g.price_final);
    var hist = g.price_history || [];
    var since = (g.tracking_since && g.tracking_since.price) || g.today;
    if (!g.has_price || g.is_free || hist.length < 2) {
      sum.textContent = g.is_free ? "Free to play." : !g.has_price ? "No price listed for India." :
        (g.discount_pct > 0 ? "On sale, " + g.discount_pct + "% off the regular " + money(g.price_original) + "." : "Regular price.");
      placeholder(host, "Tracking since " + dayLabel(since) + " — the chart fills in over time.");
      return;
    }
    var pts = hist.map(function (h) { return { x: dayMs(h.date), y: h.price_final, orig: h.price_original, disc: h.discount_pct, date: h.date }; });
    var lo = 0;
    pts.forEach(function (p, i) { if (p.y < pts[lo].y) lo = i; });
    var regular = Math.max.apply(null, pts.map(function (p) { return p.orig; }));
    var text = "Now " + money(g.price_final) + (g.discount_pct > 0 ? " (" + g.discount_pct + "% off)" : "") + ". Lowest recorded " + money(pts[lo].y) +
      " on " + dayLabel(pts[lo].date) + ". Regular price " + money(regular) + ". Tracking since " + dayLabel(since) + ".";
    sum.textContent = text;
    var todayMs = dayMs(g.today), end = Math.max(todayMs, pts[pts.length - 1].x);
    var cfg = {
      id: "prc", host: host, pts: pts, step: true, area: false, x0: pts[0].x, x1: end,
      yFmt: function (v) { return money(v); }, xFmt: function (t) { return dayLabel(new Date(t).toISOString().slice(0, 10)); },
      tip: function (p) { return dayLabel(p.date) + " · " + money(p.y) + (p.disc > 0 ? " (−" + p.disc + "%)" : ""); },
      title: "Price history in rupees for " + g.name, desc: text, label: "Step chart of the price in rupees.",
      mark: lo, markText: "Lowest " + money(pts[lo].y)
    };
    charts.push(cfg); drawChart(cfg);
  }

  /* ---------- header, tags, lists ---------- */
  function setMeta(sel, val) { var m = document.querySelector(sel); if (m) m.setAttribute("content", val); }

  function renderHeader(g) {
    document.title = g.name + " - price history, players and patch notes | Steam Game Recommender";
    var desc = g.short_description || "Live player count, price history in rupees, patch notes and reviews for " + g.name + ".";
    setMeta('meta[name="description"]', desc.slice(0, 200)); setMeta("#og-title", document.title); setMeta("#og-desc", desc.slice(0, 200));
    $("h1").textContent = g.name;
    $("g-desc").textContent = g.short_description || "";
    var im = $("g-img");
    if (g.header_image && im.getAttribute("src") !== g.header_image) im.src = g.header_image;
    im.alt = "Steam header art for " + g.name;
    var steam = $("g-steam");
    steam.href = g.store_url;
    steam.setAttribute("aria-label", "View " + g.name + " on Steam (opens in a new tab)");
    var p = $("g-price"); p.textContent = "";
    if (!g.has_price && !g.is_free) p.appendChild(el("span", "now", "No price"));
    else {
      p.appendChild(el("span", "now", g.is_free || g.price_final === 0 ? "Free" : money(g.price_final)));
      if (g.discount_pct > 0) { p.appendChild(el("s", null, money(g.price_original))); p.appendChild(el("span", "disc inl", "−" + g.discount_pct + "%")); }
    }
    var rv = $("g-rev"); rv.textContent = "";
    if (g.review_percent == null) rv.textContent = "No review score yet";
    else {
      rv.appendChild(el("b", null, Math.round(g.review_percent) + "% positive"));
      rv.appendChild(document.createTextNode((g.review_label ? " · " + g.review_label : "") + (g.review_count ? " · " + num.format(g.review_count) + " reviews" : "")));
    }
    var b = $("g-badges"); b.textContent = "";
    if (g.owned) b.appendChild(el("li", "badge own", "Owned"));
    if (g.owned && g.hours != null) b.appendChild(el("li", "badge", inr.format(Math.round(g.hours * 10) / 10) + " h played"));
    if (!g.owned && g.match_percent != null) b.appendChild(el("li", "badge match", g.match_percent + "% match for you"));
  }

  function renderTags(g) {
    var ul = $("g-tags"); ul.textContent = "";
    var tags = g.tags || [];
    if (!tags.length) { $("tg-h").parentNode.classList.add("hidden"); return; }
    tags.forEach(function (t) {
      var li = el("li"), a = el("a", "tag", t);
      a.href = "/sales?tag=" + encodeURIComponent(t);
      li.appendChild(a); ul.appendChild(li);
    });
  }

  function renderList(ul, items, empty) {
    ul.textContent = "";
    if (!items.length) { ul.appendChild(el("li", "pempty", empty)); return; }
    items.forEach(function (n) {
      var li = el("li", "pitem");
      var t = el("time", null, dayLabel(n.date)); t.setAttribute("datetime", n.date);
      li.appendChild(t);
      li.appendChild(el("h3", null, n.title));
      if (n.excerpt) li.appendChild(el("p", null, n.excerpt));
      if (isHttps(n.url)) {
        var a = el("a", null, "Read on Steam"); a.href = n.url; a.target = "_blank"; a.rel = "noopener";
        a.setAttribute("aria-label", "Read “" + n.title + "” on Steam (opens in a new tab)");
        li.appendChild(a);
      }
      ul.appendChild(li);
    });
  }

  function render(g) {
    renderHeader(g); renderPlayers(g); renderPrice(g); renderTags(g);
    renderList($("g-patches"), g.patches || [], g.news_error ? "Patch notes could not be loaded right now. Try again later." : "No patch notes found on Steam for this game yet.");
    renderList($("g-news"), g.news || [], g.news_error ? "News could not be loaded right now." : "No recent news posts.");
  }

  function fail(status, retry) {
    $("g-charts").classList.add("hidden");
    document.querySelector(".gnews").classList.add("hidden");
    $("g-price").classList.add("hidden"); $("g-rev").classList.add("hidden"); $("g-steam").classList.add("hidden");
    var d = el("div", "msg err");
    if (status === 404) {
      $("h1").textContent = "Game not found";
      $("g-desc").textContent = "";
      document.title = "Game not found | Steam Game Recommender";
      var m = document.createElement("meta"); m.name = "robots"; m.content = "noindex"; document.head.appendChild(m);
      d.appendChild(el("h2", null, "We could not find that game"));
      d.appendChild(el("p", null, "It may not exist on Steam, or it is not a game (for example DLC or software)."));
      var a = el("a", "btn", "Browse games on sale"); a.href = "/sales"; d.appendChild(a);
    } else {
      d.appendChild(el("h2", null, status === 429 ? "Slow down a little" : "Steam is not responding"));
      d.appendChild(el("p", null, status === 429 ? "You have made a lot of requests in a minute. Wait a moment, then try again." : "We could not load this game right now. Please try again in a moment."));
      var b = el("button", "btn", "Try again"); b.type = "button"; b.addEventListener("click", retry); d.appendChild(b);
    }
    var c = $("g-msg"); c.textContent = ""; c.appendChild(d);
  }

  function load() {
    if (!appid) { fail(404); return; }
    fetch("/api/game/" + appid, { credentials: "same-origin" }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, body: j }; });
    }).then(function (x) {
      if (x.status === 200) { render(x.body); return; }
      fail(x.status, function () { location.reload(); });
    }).catch(function () { fail(0, function () { location.reload(); }); });
  }

  var rt = null;
  window.addEventListener("resize", function () { // redraw at the new width; the chart box height is fixed so nothing shifts
    clearTimeout(rt);
    rt = setTimeout(function () { charts.forEach(function (c) { if (c.host.querySelector("svg")) drawChart(c); }); }, 150);
  });

  function initAuth() {
    fetch("/api/me", { credentials: "same-origin" }).then(function (r) {
      if (r.status !== 200) throw new Error("anon");
      return r.json();
    }).then(function (me) {
      root.setAttribute("data-auth", "user");
      try { localStorage.setItem("sr_user", "1"); } catch (e) { /* ignore */ }
      if (me.avatar) $("avatar").src = me.avatar;
      $("uname").textContent = me.name || "Steam user";
    }).catch(function () { forget(); root.setAttribute("data-auth", "anon"); });
  }

  initAuth();
  load();
})();
