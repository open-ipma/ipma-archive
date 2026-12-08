// Enhances the plain fancyindex listing; the page works without it.
(function () {
  "use strict";
  var listing = document.getElementById("listing");
  var h1 = listing && listing.querySelector("h1");
  var table = document.getElementById("list");
  if (!h1 || !table) return;
  var path = h1.textContent.trim();
  var site = location.host || "ipma-archive";
  document.title = path + " · ipma-archive";

  // What each part of the layout is (see the README's "Layout" section).
  // Keys are regular expressions matched against the whole path.
  var about = [
    [/^\/$/, {
      "raw/": "Responses saved in the last few days, one folder per UTC day of fetching",
      "archive/": "Finished days, one .tar.zst each (the raw/ tree of that day)"
    }],
    [/^\/raw\/$/, { "*/": "Responses first fetched on this day (UTC)" }],
    [/^\/raw\/\d{4}-\d\d-\d\d\/$/, {
      "manifest.jsonl": "One line per saved response: key, URL, fetch time, hashes, issue time, headers",
      "public-data/": "Undocumented endpoints used by ipma.pt",
      "open-data/": "IPMA's documented open-data endpoints"
    }],
    [/^\/raw\/[^/]+\/public-data\/$/, {
      "aggregate/": "Full forecast of each location, by globalIdLocal",
      "locations/": "The list of forecast locations",
      "warnings/": "Weather warnings, with issue times"
    }],
    [/^\/raw\/[^/]+\/open-data\/$/, {
      "observations/": "Hourly station readings, last 24 hours",
      "stations/": "Weather stations",
      "warnings/": "Weather warnings",
      "distrits-islands/": "District capitals and islands",
      "hp-daily-forecast-day0/": "Daily forecast for the district capitals: today",
      "hp-daily-forecast-day1/": "… tomorrow",
      "hp-daily-forecast-day2/": "… the day after"
    }],
    [/\/$/, { "*.json": "Fetch time (UTC) and the start of the body's SHA-256" }]
  ];
  var notes = {};
  for (var k = 0; k < about.length; k++) {
    if (about[k][0].test(path)) { notes = about[k][1]; break; }
  }

  // Breadcrumbs.
  var parts = path.replace(/^\/|\/$/g, "").split("/").filter(Boolean);
  h1.textContent = "";
  var root = document.createElement("a");
  root.href = "/";
  root.textContent = site;
  h1.append(root);
  var href = "/";
  parts.forEach(function (p, i) {
    href += p + "/";
    var sep = document.createElement("span");
    sep.className = "sep";
    sep.textContent = "/";
    h1.append(sep);
    if (i < parts.length - 1) {
      var a = document.createElement("a");
      a.href = href;
      a.textContent = p;
      h1.append(a);
    } else {
      h1.append(p);
    }
  });

  // Rows: hide "Parent directory", add descriptions, count entries.
  var rows = table.tBodies[0] ? table.tBodies[0].rows : [];
  var count = 0;
  for (var i = 0; i < rows.length; i++) {
    var a = rows[i].cells[0] && rows[i].cells[0].querySelector("a");
    if (!a) continue;
    var name = a.getAttribute("href");
    if (name === "../") { rows[i].className = "parent"; continue; }
    count++;
    var size = rows[i].cells[1];
    if (size && size.textContent.trim() === "-") size.textContent = "";
    var note = notes[name] ||
      (/\/$/.test(name) && notes["*/"]) ||
      (/\.json$/.test(name) && notes["*.json"]);
    // Only describe the first file of a long run of snapshots.
    if (note && note === notes["*.json"] && count > 1) note = null;
    if (note) {
      var d = document.createElement("span");
      d.className = "desc";
      d.textContent = note;
      rows[i].cells[0].append(d);
    }
  }
  var c = document.createElement("span");
  c.className = "count";
  c.textContent = count + (count === 1 ? " entry" : " entries");
  h1.append(c);

  // Header: drop the arrow links, make the column names toggle the order.
  var q = new URLSearchParams(location.search);
  var col = q.get("C") || "N", order = q.get("O") || "A";
  Array.prototype.forEach.call(table.tHead.rows[0].cells, function (th) {
    var links = th.querySelectorAll("a");
    if (!links.length) return;
    var a = links[0];
    var key = new URLSearchParams(a.search).get("C");
    var label = a.textContent.replace(/^File /, "");
    th.textContent = "";
    a.textContent = label;
    if (key === col) {
      a.className = "on";
      a.textContent += order === "D" ? " ↓" : " ↑";
      a.search = "?C=" + key + "&O=" + (order === "D" ? "A" : "D");
    }
    th.append(a);
  });
})();
