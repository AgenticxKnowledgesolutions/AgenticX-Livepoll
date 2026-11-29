/* Presentations list: status filter, sort and copy-code. Progressive enhancement; the page works without it. */
(function () {
  var table = document.getElementById("pres-table");
  if (!table) return;
  var body = table.tBodies[0];
  var filter = document.getElementById("status-filter");
  var sort = document.getElementById("sort-select");
  var empty = document.getElementById("filter-empty");

  function rows() { return Array.prototype.slice.call(body.rows); }

  function apply() {
    var status = filter ? filter.value : "";
    var visible = 0;
    rows().forEach(function (r) {
      var show = !status || r.dataset.status === status;
      r.hidden = !show;
      if (show) visible++;
    });
    if (empty) empty.hidden = visible > 0;
  }

  function order() {
    var key = sort ? sort.value : "latest";
    var num = function (r, k) { return Number(r.dataset[k]) || 0; };
    var cmp = {
      latest: function (a, b) { return num(b, "created") - num(a, "created"); },
      oldest: function (a, b) { return num(a, "created") - num(b, "created"); },
      title: function (a, b) { return a.dataset.title.localeCompare(b.dataset.title); },
      responses: function (a, b) { return num(b, "responses") - num(a, "responses"); },
      slides: function (a, b) { return num(b, "slides") - num(a, "slides"); }
    }[key];
    rows().sort(cmp).forEach(function (r) { body.appendChild(r); });
  }

  if (filter) filter.addEventListener("change", apply);
  if (sort) sort.addEventListener("change", order);

  table.addEventListener("click", function (e) {
    var btn = e.target.closest(".copy-code-btn");
    if (!btn) return;
    var text = btn.dataset.copy || "";
    var done = function () {
      var old = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(function () { btn.textContent = old; }, 1400);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text.replace(/\s/g, "")).then(done, done);
    } else { done(); }
  });

  // close an open row menu when clicking elsewhere
  document.addEventListener("click", function (e) {
    document.querySelectorAll(".row-more[open]").forEach(function (d) { if (!d.contains(e.target)) d.removeAttribute("open"); });
  });
})();
