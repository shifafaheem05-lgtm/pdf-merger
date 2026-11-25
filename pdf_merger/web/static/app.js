/* Progressive enhancement only: every page also works without JavaScript. No inline JS (strict CSP). */
(function () {
  "use strict";

  // Mobile menu
  var toggle = document.querySelector("[data-nav-toggle]");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var nav = document.getElementById("nav");
      var open = nav.classList.toggle("open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  // Show times in the visitor's own time zone (the HTML text is UTC and stays as the fallback)
  Array.prototype.forEach.call(document.querySelectorAll("time[data-local]"), function (t) {
    var d = new Date(t.getAttribute("datetime"));
    if (isNaN(d.getTime())) { return; }
    t.title = t.textContent;
    t.textContent = d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  });

  // Escape closes the mobile menu
  document.addEventListener("keydown", function (e) {
    var nav = document.getElementById("nav");
    if (e.key === "Escape" && toggle && nav && nav.classList.contains("open")) {
      nav.classList.remove("open");
      toggle.setAttribute("aria-expanded", "false");
      toggle.focus();
    }
  });

  // Confirm before destructive actions
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); }
  });

  // Upload form: busy state, size check, and ordered file list for merge
  var form = document.querySelector("[data-upload-form]");
  if (!form) { return; }
  var input = form.querySelector("input[type=file]");
  var list = document.getElementById("file-list");
  var multi = form.getAttribute("data-multi") === "true";
  var maxFiles = parseInt(form.getAttribute("data-max-files"), 10) || 20;
  var maxBytes = parseInt(form.getAttribute("data-max-bytes"), 10) || 0;
  var files = [];   // [{file, range}]

  function syncInput() {
    var dt = new DataTransfer();
    files.forEach(function (f) { dt.items.add(f.file); });
    input.files = dt.files;
  }

  function render() {
    list.innerHTML = "";
    list.hidden = files.length === 0;
    files.forEach(function (item, i) {
      var li = document.createElement("li");
      var name = document.createElement("span");
      name.className = "fname";
      name.textContent = (i + 1) + ". " + item.file.name;
      var ctl = document.createElement("span");
      ctl.className = "ctl";
      [["↑", -1, "Move up"], ["↓", 1, "Move down"], ["✕", 0, "Remove"]].forEach(function (d) {
        var b = document.createElement("button");
        b.type = "button"; b.className = "btn btn-small"; b.textContent = d[0];
        b.setAttribute("aria-label", d[2] + " " + item.file.name);
        b.disabled = (d[1] === -1 && i === 0) || (d[1] === 1 && i === files.length - 1);
        b.addEventListener("click", function () {
          if (d[1] === 0) { files.splice(i, 1); }
          else { var j = i + d[1]; var t = files[i]; files[i] = files[j]; files[j] = t; }
          syncInput(); render();
        });
        ctl.appendChild(b);
      });
      var range = document.createElement("input");
      range.type = "text"; range.name = "ranges"; range.className = "range"; range.maxLength = 200;
      range.placeholder = "Pages to use from this file (optional, e.g. 1-3,7)";
      range.setAttribute("aria-label", "Pages from " + item.file.name);
      range.value = item.range;
      range.addEventListener("input", function () { item.range = range.value; });
      li.appendChild(name); li.appendChild(ctl); li.appendChild(range);
      list.appendChild(li);
    });
  }

  if (multi && list && window.DataTransfer) {
    input.addEventListener("change", function () {
      var skipped = 0;
      Array.prototype.forEach.call(input.files, function (f) {
        if (files.length < maxFiles) { files.push({ file: f, range: "" }); } else { skipped++; }
      });
      if (skipped) { window.alert("At most " + maxFiles + " files can be merged at once. " + skipped + " file(s) were not added."); }
      syncInput(); render();
    });
  }

  // Going "Back" to this page (browser cache) must not leave the button stuck on "Processing..."
  window.addEventListener("pageshow", function () {
    var b = form.querySelector("button[type=submit]");
    if (b && b.disabled) { b.disabled = false; b.textContent = b.getAttribute("data-label") || b.textContent; }
  });

  form.addEventListener("submit", function (e) {
    var total = 0;
    Array.prototype.forEach.call(input.files, function (f) { total += f.size; });
    if (maxBytes && total > maxBytes) {
      e.preventDefault();
      window.alert("These files are too large (" + Math.round(total / 1048576) + " MB). The limit is " + Math.round(maxBytes / 1048576) + " MB.");
      return;
    }
    var btn = form.querySelector("button[type=submit]");
    if (btn) { btn.setAttribute("data-label", btn.textContent); btn.disabled = true; btn.textContent = btn.getAttribute("data-busy-text") || "Working…"; }
  });
})();
