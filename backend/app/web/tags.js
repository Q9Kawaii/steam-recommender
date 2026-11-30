(function () {
  "use strict";
  var fmt = new Intl.NumberFormat("en-IN");
  var data = { tags: [], signed_in: false };
  var $ = function (id) { return document.getElementById(id); };
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  var sorters = {
    count: function (a, b) { return b.count - a.count || a.name.localeCompare(b.name); },
    disc: function (a, b) { return b.avg_discount - a.avg_discount || b.count - a.count; },
    rev: function (a, b) { return (b.avg_review || 0) - (a.avg_review || 0) || b.count - a.count; },
    taste: function (a, b) { return b.taste - a.taste || b.count - a.count; }
  };
  function card(t) {
    var li = el("li");
    var a = el("a", "tg-card");
    a.href = "/sales?tag=" + encodeURIComponent(t.name);
    if (t.yours) a.appendChild(el("span", "tg-you", "Your taste " + t.taste + "%"));
    a.appendChild(el("strong", null, t.name));
    a.appendChild(el("span", "tg-meta", fmt.format(t.count) + " on sale · avg " + t.avg_discount + "% off" +
      (t.avg_review != null ? " · " + t.avg_review + "% positive" : "")));
    var th = el("div", "tg-thumbs");
    t.top.forEach(function (g) {
      var i = el("img"); i.src = g.image; i.alt = g.name; i.width = 460; i.height = 215; i.loading = "lazy"; th.appendChild(i);
    });
    a.appendChild(th); li.appendChild(a); return li;
  }
  function fill(ul, list) { ul.textContent = ""; list.forEach(function (t) { ul.appendChild(card(t)); }); }
  function render() {
    var q = $("t-q").value.trim().toLowerCase(), s = $("t-sort").value;
    var list = data.tags.filter(function (t) { return !q || t.name.toLowerCase().indexOf(q) >= 0; }).sort(sorters[s]);
    fill($("t-grid"), list);
    var mine = list.filter(function (t) { return t.yours; }).sort(sorters.taste).slice(0, 12);
    $("t-mine").classList.toggle("hidden", !(data.signed_in && mine.length));
    fill($("t-mine-grid"), mine);
    $("t-count").textContent = fmt.format(list.length) + " tags";
  }
  $("t-q").addEventListener("input", render);
  $("t-sort").addEventListener("change", render);
  fetch("/api/tags", { credentials: "same-origin" }).then(function (r) { if (!r.ok) throw new Error(); return r.json(); })
    .then(function (d) {
      data = d;
      if (d.signed_in) $("t-sort").value = "taste";
      render();
    }).catch(function () { $("t-count").textContent = "Could not load tags. Please try again."; });
})();
