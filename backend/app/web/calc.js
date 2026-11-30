(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var root = document.documentElement;
  var inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  var money = function (n) { return "₹" + inr.format(Math.round(n)); };
  var PAGE = 100;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function img(src, w, h) {
    var i = el("img"); i.src = src; i.alt = ""; i.width = w; i.height = h; i.loading = "lazy"; i.decoding = "async";
    return i;
  }
  function link(g) {
    var a = el("a", null, g.name); a.href = "/game/" + encodeURIComponent(g.appid);
    return a;
  }
  function forget() { try { localStorage.removeItem("sr_user"); } catch (e) { /* ignore */ } }
  function showMsg(title, text, err) {
    var d = el("div", "msg" + (err ? " err" : ""));
    d.appendChild(el("h3", null, title));
    if (text) d.appendChild(el("p", null, text));
    var c = $("c-msg"); c.textContent = ""; c.appendChild(d);
    $("c-body").classList.add("hidden");
    $("c-lead").textContent = "";
  }

  /* ---------- tiles + panels ---------- */
  function fmtCell(g, k) {
    if (k === "hours") return g.hours > 0 ? inr.format(Math.round(g.hours * 10) / 10) + " h" : "0 h";
    if (g.is_free) return "Free";
    if (g.unpriced) return "Not sold";
    if (k === "cost_per_hour") return g.cost_per_hour == null ? "–" : money(g.cost_per_hour);
    return money(g[k]);
  }

  function renderTiles(t) {
    $("t-full").textContent = money(t.value_full);
    $("t-now").textContent = money(t.value_now);
    $("t-hours").textContent = inr.format(Math.round(t.total_hours));
    $("t-cph").textContent = t.cost_per_hour == null ? "–" : money(t.cost_per_hour);
    $("t-never").textContent = t.never_played_pct + "%";
    $("t-avg").textContent = t.avg_price == null ? "–" : money(t.avg_price);
    var extra = [];
    if (t.free_games) extra.push(inr.format(t.free_games) + " free");
    if (t.unpriced_games) extra.push(inr.format(t.unpriced_games) + " not sold on Steam India");
    $("c-note").textContent = "Steam doesn’t share purchase history, so these use current Steam India prices." +
      (extra.length ? " Left out of the totals: " + extra.join(", ") + "." : "");
    $("c-lead").textContent = inr.format(t.games) + " games, " + inr.format(t.priced_games) +
      " with a price. Here is what your library is worth.";
    $("backlog").textContent = money(t.backlog_value);
    $("backlog-sub").textContent = t.backlog_games
      ? inr.format(t.backlog_games) + " unplayed game" + (t.backlog_games === 1 ? "" : "s") + " at full price."
      : "No unplayed priced games. Nice.";
  }

  function renderTags(by) {
    var ul = $("tag-bars"); ul.textContent = "";
    if (!by.length) { $("tag-sum").textContent = "No tagged, priced games to chart yet."; return; }
    var max = by[0].value || 1;
    $("tag-sum").textContent = "Top tag: " + by[0].name + " (" + money(by[0].value) + ", " + by[0].pct + "% of library value).";
    by.forEach(function (t) {
      var li = el("li");
      li.appendChild(el("span", "t", t.name));
      var tr = el("span", "tr"); tr.setAttribute("aria-hidden", "true");
      var fill = el("i"); fill.style.setProperty("--w", Math.max(2, Math.round(100 * t.value / max)) + "%");
      tr.appendChild(fill); li.appendChild(tr);
      li.appendChild(el("span", "n", money(t.value) + " · " + t.pct + "%"));
      ul.appendChild(li);
    });
  }

  function rank(ol, rows, empty) {
    ol.textContent = "";
    if (!rows.length) { var e = el("li", "note", empty); ol.appendChild(e); return; }
    rows.forEach(function (g) {
      var li = el("li");
      li.appendChild(img(g.header_image, 460, 215));
      var mid = el("div");
      mid.appendChild(link(g));
      mid.appendChild(el("small", null, inr.format(Math.round(g.hours * 10) / 10) + " h · paid " + money(g.price_full)));
      li.appendChild(mid);
      li.appendChild(el("span", "v", money(g.cost_per_hour) + "/h"));
      ol.appendChild(li);
    });
  }

  /* ---------- table ---------- */
  var all = [], view = [], shown = 0;
  var sort = { key: "name", dir: "ascending" };

  function cmpVal(g, k) {
    if (k === "name") return g.name.toLowerCase();
    if (k === "hours") return g.hours;
    var v = g[k];
    return v == null ? null : v;
  }
  function applyView() {
    var q = $("q").value.trim().toLowerCase();
    view = all.filter(function (g) { return !q || g.name.toLowerCase().indexOf(q) !== -1; });
    var k = sort.key, d = sort.dir === "ascending" ? 1 : -1;
    view.sort(function (a, b) {
      var x = cmpVal(a, k), y = cmpVal(b, k);
      if (x == null && y == null) return a.name.localeCompare(b.name);
      if (x == null) return 1;     // unpriced / free / never played always sink to the bottom
      if (y == null) return -1;
      if (x < y) return -d;
      if (x > y) return d;
      return a.name.localeCompare(b.name);
    });
    shown = 0; $("rows").textContent = "";
    renderMore();
    $("t-count").textContent = view.length === all.length
      ? inr.format(all.length) + " games"
      : view.length + " of " + inr.format(all.length) + " games match";
    Array.prototype.forEach.call(document.querySelectorAll(".vt th[data-key]"), function (th) {
      th.setAttribute("aria-sort", th.getAttribute("data-key") === sort.key ? sort.dir : "none");
    });
    var sm = $("sm"), want = sort.key + ":" + sort.dir;
    if (sm && Array.prototype.some.call(sm.options, function (o) { return o.value === want; })) sm.value = want;
  }
  function row(g) {
    var tr = el("tr");
    var a = el("td", "g"); var wrap = el("div", "vi");
    wrap.appendChild(img(g.header_image, 460, 215)); wrap.appendChild(link(g)); a.appendChild(wrap); tr.appendChild(a);
    [["hours", "Hours"], ["price_now", "Price now"], ["price_full", "Full price"], ["cost_per_hour", "₹/hour"]].forEach(function (c) {
      var td = el("td", "num"); td.setAttribute("data-label", c[1]);
      var txt = fmtCell(g, c[0]);
      var lab = c[0] !== "hours" && (g.is_free || g.unpriced);
      var span = el("span", lab ? "lab" : null, txt); td.appendChild(span);
      if (c[0] === "price_now" && g.discount_pct > 0 && !lab) span.appendChild(el("span", "dc", "−" + g.discount_pct + "%"));
      tr.appendChild(td);
    });
    return tr;
  }
  function renderMore() {
    var tb = $("rows"), end = Math.min(view.length, shown + PAGE);
    for (var i = shown; i < end; i++) tb.appendChild(row(view[i]));
    shown = end;
    $("t-more").classList.toggle("hidden", shown >= view.length);
  }
  function setSort(key, dir) {
    if (!dir) dir = (sort.key === key && sort.dir === "ascending") || (sort.key !== key && key !== "name") ? "descending" : "ascending";
    sort = { key: key, dir: dir };
    applyView();
  }

  function render(j) {
    all = j.games || [];
    renderTiles(j.totals);
    renderTags(j.by_tag || []);
    var played = all.filter(function (g) { return g.cost_per_hour != null; });
    rank($("best"), played.filter(function (g) { return g.hours >= 2; })
      .sort(function (a, b) { return a.cost_per_hour - b.cost_per_hour; }).slice(0, 5), "Play a priced game for 2 hours to see it here.");
    rank($("worst"), played.slice().sort(function (a, b) { return b.cost_per_hour - a.cost_per_hour; }).slice(0, 5),
      "No played, priced games yet.");
    applyView();
  }

  function load() {
    fetch("/api/library-value", { credentials: "same-origin" }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (b) { return { s: r.status, b: b }; });
    }).then(function (x) {
      if (x.s === 200) { render(x.b); return; }
      if (x.s === 401) { forget(); location.reload(); return; }
      if (x.s === 403) { showMsg("Your Steam game details are private", "We can only read your library when Game details is set to Public in your Steam privacy settings. Fix it, then reload this page.", true); return; }
      if (x.s === 429) { showMsg("Slow down a little", "Too many requests in a minute. Wait a moment and reload.", true); return; }
      showMsg("Could not load your library", "Steam data is unavailable right now. Please try again in a moment.", true);
    }).catch(function () { showMsg("Connection problem", "We could not reach the server. Check your connection and reload.", true); });
  }

  function init() {
    fetch("/api/me", { credentials: "same-origin" }).then(function (r) {
      if (r.status !== 200) throw new Error("anon");
      return r.json();
    }).then(function (me) {
      root.setAttribute("data-auth", "user");
      try { localStorage.setItem("sr_user", "1"); } catch (e) { /* ignore */ }
      if (me.avatar) $("avatar").src = me.avatar;
      $("uname").textContent = me.name || "Steam user";
      Array.prototype.forEach.call(document.querySelectorAll(".vt th[data-key] button"), function (b) {
        b.addEventListener("click", function () { setSort(b.parentNode.getAttribute("data-key")); });
      });
      $("q").addEventListener("input", applyView);
      $("t-more").addEventListener("click", renderMore);
      $("sm").addEventListener("change", function () { var p = this.value.split(":"); setSort(p[0], p[1]); });
      load();
    }).catch(function () { forget(); root.setAttribute("data-auth", "anon"); });
  }
  init();
})();
