// AMC Showtimes Grabber — runs inside your own browser tab on amctheatres.com.
// Enter a ZIP and date, tick theatres, and it downloads one file
// (amc_showtimes_<date>.json) with each theatre's showtimes page for the
// A-List planner. Requests are same-origin, one at a time, with a pause between.
(function () {
  if (!/(^|\.)amctheatres\.com$/.test(location.hostname)) {
    alert("Open any page on amctheatres.com first, then click this bookmark again.");
    location.href = "https://www.amctheatres.com/movie-theatres";
    return;
  }
  var old = document.getElementById("alist-grabber");
  if (old) old.remove();

  function get(url) {
    return new Promise(function (res, rej) {
      var x = new XMLHttpRequest();
      x.open("GET", url);
      x.onload = function () { x.status === 200 ? res(x.responseText) : rej(new Error("HTTP " + x.status + " for " + url)); };
      x.onerror = function () { rej(new Error("Network error for " + url)); };
      x.send();
    });
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  var d = new Date(), today = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  var box = document.createElement("div");
  box.id = "alist-grabber";
  box.style.cssText = "position:fixed;top:16px;right:16px;z-index:2147483647;width:360px;max-height:85vh;overflow:auto;" +
    "background:#fff;color:#111;font:14px/1.4 system-ui,sans-serif;border-radius:10px;box-shadow:0 8px 30px rgba(0,0,0,.35);padding:14px";
  box.innerHTML =
    '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
    '<b>A-List planner: get showtimes</b><button id="ag-x" style="border:0;background:none;font-size:18px;cursor:pointer">×</button></div>' +
    '<label>ZIP <input id="ag-zip" value="60660" maxlength="5" style="width:70px"></label> ' +
    '<label>Date <input id="ag-date" type="date" value="' + today + '"></label> ' +
    '<button id="ag-find" style="margin-top:8px">Find theatres</button>' +
    '<div id="ag-list" style="margin-top:10px"></div><div id="ag-status" style="margin-top:8px;color:#555"></div>';
  document.body.appendChild(box);
  var $ = function (id) { return box.querySelector("#" + id); };
  $("ag-x").onclick = function () { box.remove(); };

  var theatres = [];
  $("ag-find").onclick = async function () {
    var zip = $("ag-zip").value.trim();
    $("ag-status").textContent = "Searching…";
    try {
      var data = JSON.parse(await get("/api/theatres/search?q=" + encodeURIComponent(zip)));
      var blocks = Array.isArray(data) ? data : [data];
      theatres = [];
      blocks.forEach(function (b) { ((b && b.theatres && b.theatres.edges) || []).forEach(function (e) { if (e.node && e.node.slug) theatres.push(e.node); }); });
      if (!theatres.length) { $("ag-status").textContent = "No theatres found for " + zip + "."; return; }
      $("ag-list").innerHTML = theatres.map(function (t, i) {
        return '<label style="display:block;margin:3px 0"><input type="checkbox" data-i="' + i + '"' + (i < 3 ? " checked" : "") + "> " +
          esc(t.longName || t.name) + ' <span style="color:#777">· ' + esc(t.distance) + " mi</span></label>";
      }).join("") + '<button id="ag-go" style="margin-top:8px;font-weight:bold">Get showtimes &amp; download file</button>';
      $("ag-status").textContent = "Tick the theatres you want (up to 10).";
      $("ag-go").onclick = go;
    } catch (err) { $("ag-status").textContent = "Search failed: " + err.message; }
  };

  async function go() {
    var day = $("ag-date").value;
    var picked = Array.prototype.slice.call(box.querySelectorAll("input[type=checkbox]:checked"))
      .map(function (c) { return theatres[+c.dataset.i]; }).slice(0, 10);
    if (!picked.length) { $("ag-status").textContent = "Tick at least one theatre."; return; }
    var bundle = { kind: "amc-alist-showtimes", version: 1, date: day, zip: $("ag-zip").value.trim(), saved: new Date().toISOString(), theatres: [] };
    for (var i = 0; i < picked.length; i++) {
      var t = picked[i];
      $("ag-status").textContent = "Fetching " + (i + 1) + " of " + picked.length + ": " + (t.longName || t.name) + "…";
      try {
        var html = await get("/movie-theatres/" + t.marketSlug + "/" + t.slug + "/showtimes?date=" + day);
        bundle.theatres.push({ name: t.longName || t.name, slug: t.slug, marketSlug: t.marketSlug, distance: t.distance,
          address: [t.addressLine1, t.city, t.state].filter(Boolean).join(", "), postalCode: t.postalCode,
          latitude: t.latitude, longitude: t.longitude, html: html });
      } catch (err) {
        bundle.theatres.push({ name: t.longName || t.name, slug: t.slug, marketSlug: t.marketSlug, error: err.message });
      }
      if (i < picked.length - 1) await sleep(1200);
    }
    var blob = new Blob([JSON.stringify(bundle)], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "amc_showtimes_" + day + ".json";
    document.body.appendChild(a); a.click(); a.remove();
    $("ag-status").innerHTML = "Done. Saved <b>amc_showtimes_" + esc(day) + ".json</b>. Drop it into the planner.";
  }
})();
