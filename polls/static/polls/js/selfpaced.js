/* Self-paced mode: every question on one page, answers sent over plain HTTP.
   Quiz questions show their explanation after you answer; a results screen reviews what you missed. */
(function () {
  "use strict";
  var app = document.getElementById("sp-app");
  if (!app) return;
  var allSlides = JSON.parse(document.getElementById("sp-data").textContent);
  var url = app.dataset.answerUrl;
  var restartUrl = app.dataset.restartUrl;
  var CODE = app.dataset.code;
  var csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
  var root = document.getElementById("sp-slides");
  var open = window.SP_OPEN;
  var cards = {};
  var answered = {};
  var quizState = {};   // slide id -> {picked, correctId, explanation, points, question, options}
  var KEY_PICK = "sp-pick-" + CODE, KEY_ORDER = "sp-order-" + CODE;
  var ERR = {
    closed: "This question is closed.", already_voted: "You already answered this one.",
    slow_down: "Too many answers too fast. Please wait a moment.", limit: "You reached the answer limit.",
    duplicate: "You already sent that.", bad_total: "Your points must add up to exactly 100.",
    bad_request: "Something went wrong. Please try again.", ip_limit: "Too many people answered from your network."
  };

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function load(key) { try { return JSON.parse(localStorage.getItem(key)); } catch (e) { return null; } }
  function save(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) { /* private mode */ } }
  function shuffle(a) {
    a = a.slice();
    for (var i = a.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)); var t = a[i]; a[i] = a[j]; a[j] = t; }
    return a;
  }

  // ---- which questions this person gets (random subset, kept across reloads)
  function pickSlides(all) {
    var limit = parseInt(window.SP_LIMIT, 10) || 0;
    if (!limit) return all;
    var pool = all.filter(function (s) { return s.type !== "content"; });
    var want = Math.min(limit, pool.length);
    var byId = {};
    pool.forEach(function (s) { byId[s.id] = s; });
    var saved = (load(KEY_PICK) || []).filter(function (id) { return byId[id]; });
    if (saved.length !== want) {
      // anything this person already answered stays in their set
      var done = pool.filter(function (s) { return s.answered; }).map(function (s) { return s.id; });
      var rest = shuffle(pool.map(function (s) { return s.id; }).filter(function (id) { return done.indexOf(id) === -1; }));
      saved = shuffle(done.concat(rest).slice(0, want));
      save(KEY_PICK, saved);
    }
    return saved.map(function (id) { return byId[id]; });
  }
  var slides = pickSlides(allSlides);

  // ---- option order (shuffled once per browser when the presenter turned shuffling on)
  function orderedOptions(slide) {
    if (!window.SP_SHUFFLE || (slide.type !== "poll" && slide.type !== "quiz")) return slide.options;
    var orders = load(KEY_ORDER) || {};
    var ids = orders[slide.id];
    var byId = {};
    slide.options.forEach(function (o) { byId[o.id] = o; });
    if (!ids || ids.length !== slide.options.length || ids.some(function (id) { return !byId[id]; })) {
      ids = shuffle(slide.options.map(function (o) { return o.id; }));
      orders[slide.id] = ids;
      save(KEY_ORDER, orders);
    }
    return ids.map(function (id) { return byId[id]; });
  }

  function post(slide, fields, msgEl, onOk) {
    msgEl.className = "audience-message";
    msgEl.textContent = "Saving…";
    var body = Object.assign({ slide_id: slide.id }, fields);
    fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        if (!res.ok) {
          msgEl.className = "audience-message is-error";
          msgEl.textContent = "✕ " + (ERR[res.j.error] || ERR.bad_request);
          return;
        }
        msgEl.className = "audience-message is-success";
        msgEl.textContent = "✓ Answer saved";
        answered[slide.id] = true;
        cards[slide.id].classList.add("is-answered");
        if (onOk) onOk(res.j);
        updateProgress();
      }).catch(function () {
        msgEl.className = "audience-message is-error";
        msgEl.textContent = "✕ Connection problem. Please try again.";
      });
  }

  function explainBox(card, text) {
    var old = card.querySelector(".explain-box");
    if (old) old.remove();
    if (!text) return;
    var ex = el("p", "explain-box", "💡 " + text);
    card.querySelector(".sp-body").appendChild(ex);
  }

  function buildOptions(slide, body, msg) {
    var wrap = el("div", "options");
    var chosen = slide.vote;
    var correct = slide.correct_option_id;
    var btns = [];
    var opts = orderedOptions(slide);
    function paint() {
      btns.forEach(function (b) {
        var id = Number(b.dataset.id);
        b.classList.toggle("chosen", id === chosen);
        b.classList.toggle("correct", correct != null && id === correct);
        b.classList.toggle("wrong", correct != null && id === chosen && id !== correct);
      });
    }
    function remember(points, explanation) {
      if (slide.type !== "quiz" || correct == null) return;
      quizState[slide.id] = { picked: chosen, correctId: correct, explanation: explanation || "", points: points || 0,
                              question: slide.question, options: slide.options };
    }
    opts.forEach(function (o) {
      var b = el("button", "option-btn", o.text);
      b.type = "button"; b.dataset.id = o.id; b.disabled = !open;
      b.addEventListener("click", function () {
        post(slide, { option_id: o.id, change: slide.type !== "quiz" }, msg, function (j) {
          chosen = o.id;
          if (j.correct_option_id != null) {
            correct = j.correct_option_id;
            msg.textContent = chosen === correct
              ? "✓ Correct! +" + (j.mine.points || 0) + " points"
              : "✕ Not quite — the correct answer is highlighted";
            btns.forEach(function (x) { x.disabled = true; });
            remember(j.mine.points, j.explanation);
            explainBox(cards[slide.id], j.explanation);
          }
          paint();
        });
      });
      btns.push(b); wrap.appendChild(b);
    });
    if (correct != null) {
      btns.forEach(function (x) { x.disabled = true; });
      remember(slide.points, slide.explanation);
    }
    paint();
    body.appendChild(wrap);
    if (correct != null && slide.explanation) {
      body.appendChild(el("p", "explain-box", "💡 " + slide.explanation));
    }
  }

  function buildScale(slide, body, msg) {
    var wrap = el("div", "sp-scale");
    var row = el("div", "sp-scale-row");
    for (var v = slide.scale.min; v <= slide.scale.max; v++) {
      (function (val) {
        var b = el("button", "option-btn sp-scale-btn", String(val));
        b.type = "button"; b.disabled = !open;
        if (slide.vote === val) b.classList.add("chosen");
        b.addEventListener("click", function () {
          post(slide, { value: val, change: true }, msg, function () {
            row.querySelectorAll(".sp-scale-btn").forEach(function (x) { x.classList.toggle("chosen", x === b); });
          });
        });
        row.appendChild(b);
      })(v);
    }
    wrap.appendChild(row);
    if (slide.scale.min_label || slide.scale.max_label) {
      var labels = el("div", "sp-scale-labels");
      labels.append(el("span", null, slide.scale.min_label), el("span", null, slide.scale.max_label));
      wrap.appendChild(labels);
    }
    body.appendChild(wrap);
  }

  function buildText(slide, body, msg) {
    var multi = slide.type === "qa";
    var input = multi ? el("textarea") : el("input");
    if (!multi) input.type = "text";
    input.maxLength = slide.type === "wordcloud" ? 60 : (multi ? 280 : 200);
    input.rows = 3;
    input.disabled = !open;
    input.placeholder = slide.type === "wordcloud" ? "Type a word or short phrase" : (multi ? "Type your question" : "Type your answer");
    input.setAttribute("aria-label", slide.question);
    var send = el("button", "btn full-width", multi ? "Send question" : "Send");
    send.type = "button";
    send.disabled = !open;
    send.addEventListener("click", function () {
      var text = input.value.trim();
      if (!text) {
        msg.className = "audience-message is-error";
        msg.textContent = "✕ Please type something first.";
        return;
      }
      post(slide, { text: text }, msg, function () { input.value = ""; });
    });
    body.append(input, send);
  }

  function buildPoints(slide, body, msg) {
    var vals = {};
    var saved = (slide.vote && typeof slide.vote === "object") ? slide.vote : {};
    slide.options.forEach(function (o) { vals[o.id] = Number(saved[o.id] || 0); });
    var remaining = el("p", "alloc-remaining");
    var submit = el("button", "btn full-width", "Submit my points");
    submit.type = "button";
    function total() { return Object.keys(vals).reduce(function (a, k) { return a + vals[k]; }, 0); }
    function refresh() {
      var left = 100 - total();
      remaining.textContent = left === 0 ? "✓ 100 of 100 points used"
        : (left > 0 ? left + " points left to give" : Math.abs(left) + " points over the limit");
      remaining.classList.toggle("is-ok", left === 0);
      remaining.classList.toggle("is-bad", left < 0);
      submit.disabled = !open || left !== 0;
    }
    body.appendChild(el("p", "muted small-text", "Spread exactly 100 points across the options."));
    body.appendChild(remaining);
    slide.options.forEach(function (o) {
      var row = el("div", "alloc-row");
      var label = el("label", null, o.text);
      var num = document.createElement("input");
      num.type = "number"; num.min = 0; num.max = 100; num.value = vals[o.id]; num.disabled = !open;
      num.setAttribute("aria-label", "Points for " + o.text);
      var range = document.createElement("input");
      range.type = "range"; range.min = 0; range.max = 100; range.value = vals[o.id]; range.disabled = !open;
      range.setAttribute("aria-hidden", "true"); range.tabIndex = -1;
      function set(v) {
        v = Math.max(0, Math.min(100, parseInt(v, 10) || 0));
        vals[o.id] = v; num.value = v; range.value = v; refresh();
      }
      num.addEventListener("input", function () { set(num.value); });
      range.addEventListener("input", function () { set(range.value); });
      row.append(label, range, num);
      body.appendChild(row);
    });
    submit.addEventListener("click", function () { post(slide, { allocation: vals }, msg); });
    body.appendChild(submit);
    refresh();
  }

  function buildRanking(slide, body, msg) {
    var order = slide.options.slice();
    if (Array.isArray(slide.vote) && slide.vote.length) {
      order = slide.vote.map(function (id) {
        return slide.options.find(function (o) { return o.id === Number(id); });
      }).filter(Boolean);
    }
    var list = el("div", "ranking-list");
    function draw() {
      list.replaceChildren();
      order.forEach(function (item, i) {
        var row = el("div", "ranking-item-row");
        var grp = el("div", "ranking-btn-group");
        var up = el("button", "icon-button", "▲");
        var dn = el("button", "icon-button", "▼");
        up.type = dn.type = "button";
        up.setAttribute("aria-label", "Move up");
        dn.setAttribute("aria-label", "Move down");
        up.disabled = !open || i === 0;
        dn.disabled = !open || i === order.length - 1;
        up.onclick = function () { var t = order[i - 1]; order[i - 1] = order[i]; order[i] = t; draw(); };
        dn.onclick = function () { var t = order[i + 1]; order[i + 1] = order[i]; order[i] = t; draw(); };
        grp.append(up, dn);
        row.append(el("span", "ranking-pos-badge", "#" + (i + 1)), el("span", "ranking-item-text", item.text), grp);
        list.appendChild(row);
      });
    }
    draw();
    var submit = el("button", "btn full-width", "Submit ranking");
    submit.type = "button";
    submit.disabled = !open;
    submit.style.marginTop = "14px";
    submit.addEventListener("click", function () {
      post(slide, { ranking: order.map(function (o) { return o.id; }) }, msg);
    });
    body.append(el("p", "muted small-text", "Use ▲ and ▼ to put the items in order, 1st = highest."), list, submit);
  }

  function buildPin(slide, body, msg) {
    var wrap = el("div", "sp-pin");
    wrap.style.position = "relative";
    var img = document.createElement("img");
    img.src = slide.image_url;
    img.alt = "Click to place your pin";
    img.style.cssText = "max-width:100%;display:block;border-radius:12px;cursor:crosshair;margin:0 auto";
    var dot = el("span", "pin-dot-marker");
    dot.hidden = true;
    dot.style.position = "absolute";
    wrap.append(img, dot);
    img.addEventListener("click", function (e) {
      if (!open) return;
      var r = img.getBoundingClientRect();
      var x = ((e.clientX - r.left) / r.width) * 100;
      var y = ((e.clientY - r.top) / r.height) * 100;
      post(slide, { coords: { x: x, y: y }, change: true }, msg, function () {
        dot.hidden = false; dot.style.left = x + "%"; dot.style.top = y + "%";
      });
    });
    body.append(el("p", "muted small-text", "Tap the image where you would place your pin."), wrap);
  }

  slides.forEach(function (slide, idx) {
    var c = el("section", "card audience-card slide-canvas sp-slide");
    c.setAttribute("data-slide-theme", window.SP_THEME);
    if (window.SP_STYLE) c.setAttribute("style", window.SP_STYLE);
    if (window.SP_BG) c.setAttribute("data-bg", "");
    c.setAttribute("aria-labelledby", "sp-q" + slide.id);
    if (window.SP_LOGO) {
      var logo = el("img", "slide-brand-logo");
      logo.src = window.SP_LOGO;
      logo.alt = "";
      c.appendChild(logo);
    }
    c.appendChild(el("span", "eyebrow", "QUESTION " + (idx + 1) + " OF " + slides.length));
    var h = el("h2", "sp-question", slide.question);
    h.id = "sp-q" + slide.id;
    c.appendChild(h);
    if (slide.image_url && slide.type !== "pin") {
      var im = document.createElement("img");
      im.src = slide.image_url;
      im.alt = "";
      im.style.cssText = "max-height:220px;max-width:100%;border-radius:12px;display:block;margin:10px auto";
      c.appendChild(im);
    }
    var body = el("div", "sp-body");
    var msg = el("p", "audience-message");
    msg.setAttribute("aria-live", "polite");
    var t = slide.type;
    if (t === "content") {
      var ul = el("ul", "sp-bullets");
      slide.bullets.forEach(function (b) { ul.appendChild(el("li", null, b)); });
      body.appendChild(ul);
    } else if (t === "poll" || t === "truefalse" || t === "quiz") buildOptions(slide, body, msg);
    else if (t === "scale") buildScale(slide, body, msg);
    else if (t === "points100") buildPoints(slide, body, msg);
    else if (t === "ranking") buildRanking(slide, body, msg);
    else if (t === "pin") buildPin(slide, body, msg);
    else buildText(slide, body, msg);
    if (slide.answered && t !== "content") {
      answered[slide.id] = true;
      c.classList.add("is-answered");
    }
    c.append(body, msg);
    cards[slide.id] = c;
    root.appendChild(c);
  });

  // ---- results screen
  function optionText(state, id) {
    var o = state.options.find(function (x) { return x.id === id; });
    return o ? o.text : "(no answer)";
  }
  function showResults() {
    var done = document.getElementById("sp-done");
    done.replaceChildren();
    var quizzes = slides.filter(function (s) { return s.type === "quiz"; });
    var states = quizzes.map(function (s) { return quizState[s.id]; }).filter(Boolean);
    if (quizzes.length && states.length === quizzes.length) {
      var right = states.filter(function (q) { return q.picked === q.correctId; });
      var pct = Math.round(right.length / quizzes.length * 100);
      var points = states.reduce(function (a, q) { return a + (q.points || 0); }, 0);
      var tier = pct >= 90 ? ["🏆", "Champion", "Outstanding. You know this material."]
        : pct >= 70 ? ["🥇", "Strong result", "Great work. Polish the few you missed."]
        : pct >= 50 ? ["📊", "Getting there", "Good start. Read the explanations below and try again."]
        : ["🌱", "Keep practising", "Review the explanations and give it another go."];
      done.appendChild(el("span", "ended-icon", tier[0]));
      done.appendChild(el("h2", null, tier[1]));
      done.appendChild(el("div", "sp-score", pct + "%"));
      done.appendChild(el("p", "muted", tier[2]));
      var stats = el("div", "sp-stats");
      [[right.length + "/" + quizzes.length, "Correct"], [String(points), "Points"]].forEach(function (p) {
        var s = el("div", "sp-stat"); s.append(el("b", null, p[0]), el("span", null, p[1])); stats.appendChild(s);
      });
      done.appendChild(stats);
      var missed = states.filter(function (q) { return q.picked !== q.correctId; });
      if (missed.length) {
        var review = el("div", "sp-review");
        review.appendChild(el("h3", null, "Review what you missed"));
        missed.forEach(function (q) {
          var item = el("div", "sp-review-item");
          item.appendChild(el("p", "q", q.question));
          item.appendChild(el("p", "a", "✓ " + optionText(q, q.correctId)));
          if (q.explanation) item.appendChild(el("p", "why", q.explanation));
          review.appendChild(item);
        });
        done.appendChild(review);
      }
    } else {
      done.appendChild(el("span", "ended-icon", "🎉"));
      done.appendChild(el("h2", null, "Thank you!"));
      done.appendChild(el("p", "muted", "All your answers have been saved."));
    }
    var actions = el("div", "sp-actions");
    var again = el("button", "btn", "Play again");
    again.type = "button";
    again.addEventListener("click", function () {
      again.disabled = true;
      fetch(restartUrl, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf } })
        .then(function () {
          try { localStorage.removeItem(KEY_PICK); localStorage.removeItem(KEY_ORDER); } catch (e) { /* ignore */ }
          location.reload();
        }).catch(function () { again.disabled = false; });
    });
    actions.appendChild(again);
    done.appendChild(actions);
    done.hidden = false;
  }

  function updateProgress() {
    var need = slides.filter(function (s) { return s.type !== "content"; });
    var done = need.filter(function (s) { return answered[s.id]; }).length;
    var pct = need.length ? Math.round(done / need.length * 100) : 100;
    document.getElementById("sp-progress-fill").style.width = pct + "%";
    document.querySelector(".sp-progress").setAttribute("aria-valuenow", pct);
    document.getElementById("sp-progress-label").textContent = done + " of " + need.length + " answered";
    var finished = need.length && done === need.length;
    if (finished && document.getElementById("sp-done").hidden) showResults();
    if (!finished) document.getElementById("sp-done").hidden = true;
  }
  if (!slides.length) root.appendChild(el("p", "muted", "There are no questions yet."));
  updateProgress();
})();
