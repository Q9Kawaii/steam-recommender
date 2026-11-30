(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  var data = null, sel = null;
  function render() {
    var ul = $("pf-list"); ul.textContent = ""; ul.removeAttribute("aria-busy");
    var rows = data.patches.filter(function (p) { return sel == null || p.appid === sel; });
    $("pf-count").textContent = rows.length ? rows.length + " patch notes" : "No recent patch notes found.";
    rows.forEach(function (p) {
      var li = el("li", "pf-item");
      var im = document.createElement("img"); im.alt = p.game + " capsule"; im.width = 184; im.height = 69; im.loading = "lazy";
      im.src = "https://cdn.akamai.steamstatic.com/steam/apps/" + encodeURIComponent(p.appid) + "/capsule_184x69.jpg";
      li.appendChild(im);
      var d = el("div");
      var t = el("time", null, p.date); t.setAttribute("datetime", p.date); d.appendChild(t);
      d.appendChild(el("h2", null, p.game + " · " + p.title));
      if (p.excerpt) d.appendChild(el("p", null, p.excerpt));
      var links = el("div", "pf-links");
      var a = el("a", null, "Game page"); a.href = "/game/" + encodeURIComponent(p.appid); links.appendChild(a);
      if (/^https:\/\//i.test(p.url || "")) {
        var s = el("a", null, "Read on Steam"); s.href = p.url; s.target = "_blank"; s.rel = "noopener";
        s.setAttribute("aria-label", "Read " + p.title + " on Steam (opens in a new tab)"); links.appendChild(s);
      }
      d.appendChild(links); li.appendChild(d); ul.appendChild(li);
    });
  }
  function chips() {
    var ul = $("pf-chips"); ul.textContent = "";
    [{ appid: null, name: "All games" }].concat(data.games).forEach(function (g) {
      var li = el("li"); var b = el("button", "pill", g.name); b.type = "button";
      b.setAttribute("aria-pressed", String(sel === g.appid));
      b.addEventListener("click", function () { sel = g.appid; chips(); render(); });
      li.appendChild(b); ul.appendChild(li);
    });
  }
  fetch("/api/patch-feed", { credentials: "same-origin" }).then(function (r) {
    if (!r.ok) throw new Error("feed");
    return r.json();
  }).then(function (j) {
    data = j;
    $("pf-lead").textContent = j.personal ? "Newest updates for your most played games." : "Newest updates for popular games on sale. Sign in with Steam to see your own games.";
    chips(); render();
  }).catch(function () {
    var ul = $("pf-list"); ul.textContent = ""; ul.removeAttribute("aria-busy");
    $("pf-count").textContent = "Patch notes are not available right now. Please try again later.";
  });
})();
