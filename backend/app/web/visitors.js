(function () {
  var strip = document.getElementById("visitors");
  if (!strip) return;
  var fmt = new Intl.NumberFormat("en-IN");
  function fill(d) {
    ["live", "week", "month", "year", "unique"].forEach(function (k) {
      var el = strip.querySelector('[data-v="' + k + '"]');
      if (el && typeof d[k] === "number") el.textContent = fmt.format(d[k]);
    });
  }
  function ping() {
    if (document.visibilityState !== "visible") return;
    fetch("/api/ping", { method: "POST", credentials: "same-origin" })
      .then(function () { return fetch("/api/visitors", { credentials: "same-origin" }); })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) fill(d); })
      .catch(function () {});
  }
  ping();
  setInterval(ping, 60000);
  document.addEventListener("visibilitychange", ping);
})();
