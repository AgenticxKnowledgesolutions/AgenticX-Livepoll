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
    // The canvas markup may omit some of these elements, so every write is guarded.
    if (qEl) qEl.textContent = (card.querySelector(".slide-question-title") || {}).textContent || "";
    var badge = card.querySelector(".question-meta .badge");
    if (typeEl) typeEl.textContent = badge ? badge.textContent.trim() : "";
    if (countEl) countEl.textContent = (all.indexOf(card) + 1) + " / " + all.length;
    if (optsEl) optsEl.innerHTML = "";
    var items = card.querySelectorAll(".question-options li");
    Array.prototype.forEach.call(items, function (li, i) {
      if (!optsEl) return;
      var correct = li.querySelector(".badge.ok");
      var label = (li.childNodes[0] && li.childNodes[0].textContent || "").trim();
      var row = document.createElement("li");
      row.textContent = label;
      if (correct) { row.classList.add("is-correct"); row.setAttribute("aria-label", label + " (correct answer)"); }
      optsEl.appendChild(row);
    });
    var summary = card.querySelector(".question-summary");
    if (hintEl) hintEl.textContent = items.length ? "" : (summary ? summary.textContent.trim() : "");
    var cq = document.getElementById("canvas-question-input");
    var qTitle = (card.querySelector(".slide-question-title") || {}).textContent || "";
    if (cq && document.activeElement !== cq) cq.value = qTitle;
    if (typeof window.renderCanvasPillars === "function") {
      window.renderCanvasPillars();
    }
    if (typeof window.updateDotsIndicator === "function") {
      window.updateDotsIndicator();
    }
  }

  var KEY = "editor-slide-" + location.pathname;

  function select(card, force) {
    if (!card || (card === selected && !force)) return;
    var changed = card !== selected;
    if (selected) selected.classList.remove("is-selected");
    selected = card;
    card.classList.add("is-selected");
    render(card);
    try { sessionStorage.setItem(KEY, card.dataset.slideId); } catch (e) {}
    if (changed) document.dispatchEvent(new CustomEvent("slideselect", { detail: card }));
  }

  function ensureSelection() {
    var all = cards();
    if (!all.length) { selected = null; return; }
    if (!selected || selected.hidden || !document.body.contains(selected)) {
      selected = null;
      var saved = null;
      try {
        // a slide was just created from the type picker: open the newest one
        var LAST = "editor-select-last-" + location.pathname;
        if (sessionStorage.getItem(LAST)) { sessionStorage.removeItem(LAST); saved = all[all.length - 1].dataset.slideId; }
        else saved = sessionStorage.getItem(KEY);
      } catch (e) {}
      var back = saved && all.filter(function (c) { return c.dataset.slideId === saved; })[0];
      select(back || all[0]);
    } else render(selected);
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

  function step(delta) {
    var all = cards();
    var i = all.indexOf(selected) + delta;
    if (i >= 0 && i < all.length) select(all[i]);
  }
  var prevBtn = document.getElementById("preview-prev");
  var nextBtn = document.getElementById("preview-next");
  if (prevBtn) prevBtn.addEventListener("click", function () { step(-1); });
  if (nextBtn) nextBtn.addEventListener("click", function () { step(1); });

  // live preview while editing: read the edit form, not the saved card
  function renderDraft() {
    var f = document.getElementById("edit-slide-form");
    if (!f || !stage || !selected) return;
    var q = document.getElementById("edit-slide-question");
    if (q) {
      if (qEl) qEl.textContent = q.value;
      var cq = document.getElementById("canvas-question-input");
      if (cq && document.activeElement !== cq) cq.value = q.value;
    }
    var og = document.getElementById("edit-group-options");
    if (og && !og.hidden) {
      optsEl.innerHTML = "";
      var rows = f.querySelectorAll("#edit-options-list .option-builder-row");
      var quiz = document.getElementById("edit-slide-type").value === "quiz";
      Array.prototype.forEach.call(rows, function (row) {
        var t = row.querySelector(".option-text-input");
        var r = row.querySelector(".quiz-radio");
        if (!t || !t.value.trim()) return;
        var li = document.createElement("li");
        li.textContent = t.value.trim();
        if (quiz && r && r.checked) li.classList.add("is-correct");
        optsEl.appendChild(li);
      });
      hintEl.textContent = "";
    }
    if (typeof window.renderCanvasPillars === "function") {
      window.renderCanvasPillars();
    }
  }
  var editFormEl = document.getElementById("edit-slide-form");
  if (editFormEl) {
    editFormEl.addEventListener("input", renderDraft);
    editFormEl.addEventListener("change", renderDraft);
    var ol = document.getElementById("edit-options-list");
    if (ol) new MutationObserver(function () { window.requestAnimationFrame(renderDraft); }).observe(ol, { childList: true });
  }

  window.EditorLayout = {
    select: select,
    renderDraft: renderDraft,
    showSettings: function () {
      setPanel("settings");
      if (typeof window.openEditSidebar === "function") window.openEditSidebar();
    }
  };

  ensureSelection();
})();
