/* Presentation editor: slide list | live preview | settings. Progressive enhancement only. */
(function () {
  var layout = document.getElementById("editor-layout");
  var list = document.getElementById("slides-list");
  if (!layout || !list) return;
  layout.classList.add("is-enhanced");

  var stage = document.getElementById("preview-stage");
  var qEl = document.getElementById("preview-question");
  var typeEl = document.getElementById("preview-type");
  var optsEl = document.getElementById("preview-options");
  var hintEl = document.getElementById("preview-hint");
  var countEl = document.getElementById("preview-count");
  var editBtn = document.getElementById("preview-edit");
  var tabs = document.querySelectorAll("#editor-tabs button");
  var selected = null;

  function cards() {
    return Array.prototype.filter.call(list.querySelectorAll(".question-card"), function (c) { return !c.hidden; });
  }

  function render(card) {
    if (!stage || !card) return;
    var all = cards();
    qEl.textContent = (card.querySelector(".slide-question-title") || {}).textContent || "";
    var badge = card.querySelector(".question-meta .badge");
    typeEl.textContent = badge ? badge.textContent.trim() : "";
    countEl.textContent = "Question " + (all.indexOf(card) + 1) + " of " + all.length;
    optsEl.innerHTML = "";
    var items = card.querySelectorAll(".question-options li");
    Array.prototype.forEach.call(items, function (li, i) {
      var correct = li.querySelector(".badge.ok");
      var label = (li.childNodes[0] && li.childNodes[0].textContent || "").trim();
      var row = document.createElement("li");
      row.textContent = label;
      if (correct) { row.classList.add("is-correct"); row.setAttribute("aria-label", label + " (correct answer)"); }
      optsEl.appendChild(row);
    });
    var summary = card.querySelector(".question-summary");
    hintEl.textContent = items.length ? "" : (summary ? summary.textContent.trim() : "");
  }

  function select(card) {
    if (!card || card === selected) return;
    if (selected) selected.classList.remove("is-selected");
    selected = card;
    card.classList.add("is-selected");
    render(card);
  }

  function ensureSelection() {
    var all = cards();
    if (!all.length) { selected = null; return; }
    if (!selected || selected.hidden || !document.body.contains(selected)) { selected = null; select(all[0]); }
    else render(selected);
  }

  list.addEventListener("click", function (e) {
    var card = e.target.closest(".question-card");
    if (card) select(card);
  });
  list.addEventListener("focusin", function (e) {
    var card = e.target.closest(".question-card");
    if (card) select(card);
  });
  list.addEventListener("keydown", function (e) {
    if (e.target.classList.contains("question-card") && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      select(e.target);
      setPanel("preview");
    }
  });
  if (editBtn) editBtn.addEventListener("click", function () {
    var b = selected && selected.querySelector(".edit-slide-btn");
    if (b) b.click();
  });

  // keep the preview right after reorder / delete / undo
  new MutationObserver(function () { window.requestAnimationFrame(ensureSelection); })
    .observe(list, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });

  function setPanel(name) {
    layout.setAttribute("data-panel", name);
    Array.prototype.forEach.call(tabs, function (t) { t.setAttribute("aria-selected", String(t.dataset.panel === name)); });
  }
  Array.prototype.forEach.call(tabs, function (t) {
    t.addEventListener("click", function () { setPanel(t.dataset.panel); });
  });

  var addBtn = document.getElementById("add-slide-btn");
  if (addBtn) addBtn.addEventListener("click", function () {
    setPanel("settings");
    var q = document.getElementById("id_question");
    if (q) { q.scrollIntoView({ block: "center" }); q.focus(); }
  });

  ensureSelection();
})();
