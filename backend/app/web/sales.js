(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var root = document.documentElement;
  var inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  var money = function (n) { return "₹" + inr.format(n); };
  var PER_PAGE = 48;
  var SORTS = { discount: 1, price: 1, reviews: 1, newest: 1, match: 1 };
  var KEYS = ["max_price", "min_discount", "min_reviews_pct"];

  var state = { q: "", sort: "discount", max_price: "", min_discount: "", min_reviews_pct: "", tag: "", hide_owned: false, page: 1 };
  var personal = false, ctrl = null, lastFacets = [], timer = null;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  /* ---------- URL <-> state ---------- */
  function readUrl() {
    var q = new URLSearchParams(location.search);
    state.q = (q.get("q") || "").slice(0, 100);
    state.sort = SORTS[q.get("sort")] ? q.get("sort") : "discount";
    state.max_price = /^\d{1,6}$/.test(q.get("max_price") || "") ? q.get("max_price") : "";
    state.min_discount = /^\d{1,3}$/.test(q.get("min_discount") || "") ? q.get("min_discount") : "";
    state.min_reviews_pct = /^\d{1,3}$/.test(q.get("min_reviews_pct") || "") ? q.get("min_reviews_pct") : "";
    state.tag = (q.get("tag") || "").slice(0, 60);
    state.hide_owned = q.get("hide_owned") === "1";
    var p = parseInt(q.get("page") || "1", 10);
    state.page = p >= 1 && p <= 10000 ? p : 1;
  }
  function params(forApi, page) {
    var q = new URLSearchParams();
    if (state.q) q.set("q", state.q);
    if (state.sort !== "discount") q.set("sort", state.sort);
    KEYS.forEach(function (k) { if (state[k]) q.set(k, state[k]); });
    if (state.tag) q.set("tag", state.tag);
    if (state.hide_owned) q.set("hide_owned", forApi ? "true" : "1");
    if (page > 1) q.set("page", String(page));
    if (forApi) q.set("per_page", String(PER_PAGE));
    return q.toString();
  }
  function href(page) {
    var s = params(false, page);
    return location.pathname + (s ? "?" + s : "");
  }
  function writeUrl(push) {
    var h = href(state.page);
    if (h === location.pathname + location.search) return;
    if (push) history.pushState(null, "", h); else history.replaceState(null, "", h);
  }
  function filterCount() {
    var n = KEYS.filter(function (k) { return state[k]; }).length;
    if (state.tag) n++;
    if (state.hide_owned) n++;
    return n;
  }
  function anyFilter() { return filterCount() > 0 || !!state.q; }

  /* ---------- controls ---------- */
  function syncUi() {
    $("s-q").value = state.q;
    $("s-sort").value = state.sort;
    KEYS.forEach(function (k) {
      var btns = document.querySelectorAll('[data-key="' + k + '"] .pill');
      var hit = Array.prototype.some.call(btns, function (b) { return b.getAttribute("data-val") === state[k]; });
      Array.prototype.forEach.call(btns, function (b) {
        b.setAttribute("aria-pressed", String(hit ? b.getAttribute("data-val") === state[k] : b.getAttribute("data-val") === ""));
      });
    });
    $("s-own").checked = state.hide_owned;
    var n = filterCount();
    $("fcount").textContent = n ? " (" + n + ")" : "";
    $("fclear").classList.toggle("hidden", !anyFilter());
    renderTagOptions();
  }
  function renderTagOptions() {
    var sel = $("s-tag");
    var names = lastFacets.map(function (f) { return f.name; });
    if (state.tag && names.indexOf(state.tag) < 0) lastFacets = lastFacets.concat([{ name: state.tag, count: null }]);
    sel.textContent = "";
    var all = el("option", null, "All tags"); all.value = ""; sel.appendChild(all);
    lastFacets.forEach(function (f) {
      var o = el("option", null, f.name + (f.count == null ? "" : " (" + inr.format(f.count) + ")"));
      o.value = f.name; sel.appendChild(o);
    });
    sel.value = state.tag;
  }
  function setPersonal(p) {
    personal = p;
    $("own-wrap").classList.toggle("hidden", !p);
    var sort = $("s-sort");
    var has = !!sort.querySelector('option[value="match"]');
    if (p && !has) { var o = el("option", null, "Best match for me"); o.value = "match"; sort.insertBefore(o, sort.firstChild); }
    if (!p && has) sort.removeChild(sort.querySelector('option[value="match"]'));
    sort.value = state.sort;
  }
  function change(k, v) {
    state[k] = v; state.page = 1;
    syncUi(); writeUrl(true); load(false);
  }

  /* ---------- rendering ---------- */
  function badge(cls, text) { return el("span", "mb " + cls, text); }
  function card(g, i) {
    var li = el("li", "card sale");
    var m = el("div", "media");
    var im = el("img"); im.src = g.header_image; im.alt = "Steam header art for " + g.name;
    im.width = 460; im.height = 215; im.decoding = "async";
    if (i >= 4) im.loading = "lazy";
    m.appendChild(im);
    if (g.discount_pct > 0) m.appendChild(el("span", "disc", "−" + g.discount_pct + "%"));
    if (g.owned) m.appendChild(badge("own", "Owned"));
    else if (g.match_percent != null) m.appendChild(badge("match", g.match_percent + "% match"));
    li.appendChild(m);
    var body = el("div", "body");
    var h = el("h3"); var a = el("a", null, g.name);
    a.href = "/game/" + encodeURIComponent(g.appid);
    h.appendChild(a); body.appendChild(h);
    var p = el("div", "price");
    p.appendChild(el("span", "now", g.price_final === 0 ? "Free" : money(g.price_final)));
    if (g.discount_pct > 0) p.appendChild(el("s", null, money(g.price_original)));
    var sl = el("a", "stl", "On Steam ↗"); sl.href = g.store_url; sl.target = "_blank"; sl.rel = "noopener";
    sl.setAttribute("aria-label", "View " + g.name + " on Steam (opens in a new tab)");
    p.appendChild(sl);
    body.appendChild(p);
    var rv = el("p", "rv");
    if (g.review_percent == null) rv.textContent = "No review score yet";
    else {
      rv.appendChild(el("b", null, Math.round(g.review_percent) + "% positive"));
      if (g.review_label) rv.appendChild(document.createTextNode(" · " + g.review_label));
    }
    body.appendChild(rv);
    var ul = el("ul", "chips");
    (g.tags || []).slice(0, 3).forEach(function (t) { ul.appendChild(el("li", "chip", t)); });
    body.appendChild(ul);
    li.appendChild(body);
    return li;
  }

  function skeletons(n) {
    var g = $("sgrid"); g.textContent = "";
    for (var i = 0; i < n; i++) { var s = el("li", "sk sale-sk"); s.setAttribute("aria-hidden", "true"); g.appendChild(s); }
  }
  function clearMsg() { $("s-msg").textContent = ""; }
  function showMsg(node) { var m = $("s-msg"); m.textContent = ""; m.appendChild(node); }
  function message(title, text, isErr, action) {
    var d = el("div", "msg" + (isErr ? " err" : ""));
    d.appendChild(el("h2", null, title));
    d.appendChild(el("p", null, text));
    if (action) d.appendChild(action);
    return d;
  }
  function button(label, ghost, fn) {
    var b = el("button", "btn" + (ghost ? " ghost" : ""), label); b.type = "button";
    b.addEventListener("click", fn); return b;
  }
  function clearAll() {
    state.q = ""; state.tag = ""; state.hide_owned = false; state.page = 1;
    KEYS.forEach(function (k) { state[k] = ""; });
    syncUi(); writeUrl(true); load(false);
  }

  function pageList(cur, last) {
    var out = [], seen = {};
    [1, cur - 2, cur - 1, cur, cur + 1, cur + 2, last].forEach(function (p) {
      if (p >= 1 && p <= last && !seen[p]) { seen[p] = 1; out.push(p); }
    });
    out.sort(function (a, b) { return a - b; });
    return out;
  }
  function renderPager(total) {
    var nav = $("pager"); nav.textContent = "";
    var last = Math.max(1, Math.ceil(total / PER_PAGE));
    if (last <= 1) return;
    var cur = state.page;
    function link(page, label, extra, aria) {
      var a = el("a", "pg" + (extra ? " " + extra : ""), label);
      a.href = href(page); a.setAttribute("data-page", String(page));
      if (aria) a.setAttribute("aria-label", aria);
      if (page === cur && !extra) a.setAttribute("aria-current", "page");
      return a;
    }
    var ul = el("ul");
    function add(node) { var li = el("li"); li.appendChild(node); ul.appendChild(li); }
    if (cur > 1) add(link(cur - 1, "Previous", "wide", "Previous page"));
    var prev = 0;
    pageList(cur, last).forEach(function (p) {
      if (prev && p - prev > 1) { var gap = el("span", "gap", "…"); gap.setAttribute("aria-hidden", "true"); add(gap); }
      add(link(p, String(p), "", "Page " + p)); prev = p;
    });
    if (cur < last) add(link(cur + 1, "Next", "wide", "Next page"));
    nav.appendChild(ul);
  }

  function render(j) {
    personal = !!j.personalized;
    setPersonal(personal);
    if (!personal && state.sort === "match") { state.sort = j.sort || "discount"; }
    if (!personal && state.hide_owned) { state.hide_owned = false; }
    lastFacets = j.facets || [];
    syncUi(); writeUrl(false);
    var g = $("sgrid"); g.textContent = ""; g.setAttribute("aria-busy", "false");
    var total = j.total || 0;
    $("count").textContent = inr.format(total) + (total === 1 ? " game " : " games ") + (anyFilter() ? "match your filters" : "on sale");
    clearMsg();
    if (!(j.items || []).length) {
      var e = total > 0
        ? message("That page is empty", "There are fewer pages than that for these filters.", false, button("Go to the first page", false, function () { state.page = 1; syncUi(); writeUrl(true); load(true); }))
        : message("No games match these filters", "Nothing on sale fits right now. Loosen a filter or clear them all.", false, anyFilter() ? button("Clear filters", false, clearAll) : null);
      showMsg(e); $("pager").textContent = ""; return;
    }
    j.items.forEach(function (it, i) { g.appendChild(card(it, i)); });
    renderPager(total);
  }

  function failure(title, text) {
    $("sgrid").textContent = ""; $("sgrid").setAttribute("aria-busy", "false"); $("pager").textContent = "";
    $("count").textContent = "Could not load sales";
    showMsg(message(title, text, true, button("Try again", false, function () { load(false); })));
  }

  /* ---------- data ---------- */
  var first = true;
  function load(scroll) {
    if (ctrl) ctrl.abort();
    ctrl = window.AbortController ? new AbortController() : null;
    var mine = ctrl;
    var g = $("sgrid");
    g.setAttribute("aria-busy", "true");
    if (first) skeletons(12); else g.classList.add("busy");
    $("count").textContent = "Loading sales…";
    clearMsg();
    fetch("/api/sales?" + params(true, state.page), { credentials: "same-origin", signal: mine ? mine.signal : undefined }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, body: j }; });
    }).then(function (x) {
      first = false; g.classList.remove("busy");
      if (x.status === 200) {
        render(x.body);
        if (scroll) { $("count").scrollIntoView({ block: "start" }); $("count").focus({ preventScroll: true }); }
        return;
      }
      if (x.status === 422) { clearAll(); return; }
      if (x.status === 503) { failure("Sales are unavailable right now", "Steam data is not available at the moment. Please try again later."); return; }
      failure("Steam is not responding", "Something went wrong talking to Steam. Please try again in a moment.");
    }).catch(function (e) {
      if (e && e.name === "AbortError") return;
      first = false; g.classList.remove("busy");
      failure("Connection problem", "We could not reach the server. Check your connection and try again.");
    });
  }

  /* ---------- auth header ---------- */
  function forget() { try { localStorage.removeItem("sr_user"); } catch (e) { /* ignore */ } }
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

  /* ---------- wiring ---------- */
  function init() {
    readUrl();
    syncUi();
    $("s-q").addEventListener("input", function () {
      var v = this.value.trim();
      clearTimeout(timer);
      timer = setTimeout(function () {
        if (v === state.q) return;
        state.q = v; state.page = 1; syncUi(); writeUrl(false); load(false);
      }, 300);
    });
    $("s-sort").addEventListener("change", function () { change("sort", this.value); });
    $("s-tag").addEventListener("change", function () { change("tag", this.value); });
    $("s-own").addEventListener("change", function () { change("hide_owned", this.checked); });
    $("fclear").addEventListener("click", clearAll);
    KEYS.forEach(function (k) {
      Array.prototype.forEach.call(document.querySelectorAll('[data-key="' + k + '"] .pill'), function (b) {
        b.addEventListener("click", function () { change(k, b.getAttribute("data-val")); });
      });
    });
    var tg = $("ftoggle"), panel = $("fpanel");
    tg.addEventListener("click", function () {
      var open = tg.getAttribute("aria-expanded") !== "true";
      tg.setAttribute("aria-expanded", String(open));
      panel.classList.toggle("open", open);
    });
    $("pager").addEventListener("click", function (e) {
      var a = e.target.closest ? e.target.closest("a[data-page]") : null;
      if (!a || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
      e.preventDefault();
      state.page = parseInt(a.getAttribute("data-page"), 10) || 1;
      writeUrl(true); load(true);
    });
    window.addEventListener("popstate", function () { readUrl(); syncUi(); load(false); });
    initAuth();
    load(false);
  }
  init();
})();
