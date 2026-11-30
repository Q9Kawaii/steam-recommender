(function () {
  "use strict";
  var inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
  var dfmt = new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function day(s) { return new Date(s + "T00:00:00Z"); }
  function fmt(s) { return dfmt.format(day(s)); }
  function price(p) { return p > 0 ? inr.format(p) : "Free / TBA"; }

  function card(g, meta) {
    var li = el("li"), a = el("a"); a.href = "/game/" + g.appid;
    var img = el("img"); img.src = g.image || "data:,"; img.alt = ""; img.width = 460; img.height = 215; img.loading = "lazy";
    a.appendChild(img); a.appendChild(el("span", "t", g.name));
    var m = el("span", "m"); meta(m, g); a.appendChild(m); li.appendChild(a); return li;
  }
  function fill(id, list, meta, empty) {
    var ul = $(id); ul.textContent = "";
    if (!list.length) { ul.appendChild(el("li", "", empty)); return; }
    list.forEach(function (g) { ul.appendChild(card(g, meta)); });
  }
  function left(ms) {
    var d = Math.floor(ms / 864e5), h = Math.floor(ms % 864e5 / 36e5);
    return d > 0 ? d + " day" + (d === 1 ? "" : "s") + " " + h + " h" : h + " h " + Math.floor(ms % 36e5 / 6e4) + " min";
  }

  function renderEvents(ev) {
    var ul = $("events"), live = $("live"), now = Date.now(), cur = null, next = null;
    ul.textContent = "";
    ev.forEach(function (e) {
      var s = day(e.start).getTime(), end = day(e.end).getTime() + 864e5;
      var isLive = now >= s && now < end;
      if (isLive && !cur) cur = e;
      if (now < s && !next) next = e;
      var li = el("li", isLive ? "live" : "");
      li.appendChild(el("b", "", e.name + (isLive ? " (live now)" : "")));
      li.appendChild(el("span", "d", fmt(e.start) + " - " + fmt(e.end)));
      ul.appendChild(li);
    });
    if (!ev.length) ul.appendChild(el("li", "", "No announced events right now."));
    function tick() {
      var n = Date.now();
      live.textContent = "";
      if (cur) {
        live.appendChild(document.createTextNode(cur.name + " is live now. Ends in "));
        live.appendChild(el("b", "", left(day(cur.end).getTime() + 864e5 - n)));
      } else if (next) {
        live.appendChild(document.createTextNode("Next: " + next.name + " starts in "));
        live.appendChild(el("b", "", left(day(next.start).getTime() - n)));
      } else {
        live.textContent = "No upcoming events announced yet.";
      }
    }
    tick(); setInterval(tick, 60000);
  }

  fetch("/api/calendar").then(function (r) { return r.json(); }).then(function (d) {
    renderEvents(d.events || []);
    $("ev-note").textContent = (d.note || "") + (d.source ? " Source: " + d.source + " (fetched " + d.fetched + ")." : "");
    fill("soon", d.coming_soon || [], function (m, g) { m.textContent = g.price > 0 ? "Coming soon, " + price(g.price) : "Coming soon"; }, "Nothing to show right now.");
  }).catch(function () { $("live").textContent = "Could not load the calendar. Try again shortly."; });

  if (document.documentElement.getAttribute("data-auth") === "user") {
    fetch("/api/wishlist", { credentials: "same-origin" }).then(function (r) {
      if (r.status === 401) { $("w-msg").textContent = "Sign in to see your wishlist."; return null; }
      return r.json();
    }).then(function (d) {
      if (!d) return;
      if (!d.available) { $("w-msg").textContent = "No wishlist found. Make sure your Steam profile and game details are public and that you have wishlisted games."; return; }
      $("w-msg").textContent = d.count + " games on your wishlist.";
      fill("w-sale", d.on_sale, function (m, g) {
        m.appendChild(el("b", "", "-" + g.discount_pct + "%")); m.appendChild(document.createTextNode(" " + price(g.price) + " (was " + price(g.original) + ")"));
      }, "Nothing on your wishlist is on sale right now.");
      fill("w-rel", d.releasing, function (m, g) { m.textContent = "Releases " + fmt(g.release); }, "No dated releases on your wishlist.");
    }).catch(function () { $("w-msg").textContent = "Could not load your wishlist. Try again shortly."; });
  }
})();
