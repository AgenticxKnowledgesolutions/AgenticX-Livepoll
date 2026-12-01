(function () {
  const app = document.getElementById("app");
  const code = app.dataset.code;
  const pk = app.dataset.pk;
  const csrf = app.dataset.csrf;
  const $ = (id) => document.getElementById(id);

  const els = {
    question: $("question"), counter: $("slide-counter"), total: $("vote-total"),
    plural: $("vote-plural"), toggle: $("toggle"), chartWrap: $("view-chart"),
    cloud: $("view-cloud"), entries: $("view-entries"), qa: $("view-qa"),
    content: $("view-content"), pin: $("view-pin"), pinImg: $("pin-base-image"),
    pinDots: $("pin-overlay-dots"), bannerWrap: $("slide-image-banner-wrap"),
    bannerImg: $("slide-image-banner"), avg: $("scale-avg"),
    hiddenNote: $("hidden-note"), lbCard: $("leaderboard-card"), lb: $("leaderboard"),
    aiGroup: $("ai-group"), aiOut: $("ai-output"), quizNote: $("quiz-note"),
    progress: $("slide-progress"),
    lbStage: $("live-leaderboard-stage"), btnLiveLb: $("btn-live-leaderboard"), lbStageClose: $("lb-stage-close"),
  };
  const reducedMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let ws = null;
  let state = null;

  function setLiveValue(element, value) {
    const text = String(value);
    if (!element || element.textContent === text) return;
    element.textContent = text;
    if (reducedMotion) return;
    element.classList.remove("live-value-changing");
    void element.offsetWidth;
    element.classList.add("live-value-changing");
  }

  // Colours come from the presentation's theme (CSS variables --c1 ... --c8).
  // Only the slide canvas is themed: read chart colours from it, not from the page.
  const css = getComputedStyle(document.getElementById("slide-canvas") || document.body);
  const COLORS = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => css.getPropertyValue("--c" + n).trim() || "#4f46e5");
  const MODERN_PALETTE = ["#3B82F6", "#10B981", "#F59E0B", "#8B5CF6", "#EC4899", "#06B6D4", "#F97316", "#6366F1"];
  Chart.defaults.color = css.getPropertyValue("--text").trim() || "#14213D";
  Chart.defaults.borderColor = "rgba(0, 0, 0, 0.06)";

  const TICK_SIZE = window.innerWidth < 640 ? 12 : 15;

  const chart = new Chart($("chart"), {
    type: "bar",
    data: { labels: [], datasets: [{ data: [], backgroundColor: MODERN_PALETTE, borderRadius: 10, maxBarThickness: 34, barPercentage: 0.8, categoryPercentage: 0.85 }] },
    options: {
      indexAxis: "y",
      maintainAspectRatio: false,
      animation: { duration: 300 },
      plugins: { legend: { display: false } },
      scales: {
        x: { beginAtZero: true, grid: { color: "rgba(0, 0, 0, 0.05)" }, ticks: { precision: 0, font: { size: TICK_SIZE, weight: "600" } } },
        y: { beginAtZero: true, grid: { display: false }, ticks: { precision: 0, font: { size: TICK_SIZE, weight: "600" } } },
      },
    },
  });

  function updateChart() {
    if (reducedMotion) chart.update("none");
    else chart.update();
  }

  function slide() { return state && state.slide; }

  function showView(name) {
    els.chartWrap.hidden = name !== "chart";
    els.cloud.hidden = name !== "cloud";
    els.entries.hidden = name !== "entries";
    if (els.qa) els.qa.hidden = name !== "qa";
    if (els.content) els.content.hidden = name !== "content";
    if (els.pin) els.pin.style.display = name === "pin" ? "inline-block" : "none";
  }

  function postForm(url, fields) {
    const body = new FormData();
    Object.entries(fields || {}).forEach(([k, v]) => body.append(k, v));
    return fetch(url, { method: "POST", headers: { "X-CSRFToken": csrf }, body: body })
      .then((r) => r.json().then((data) => ({ ok: r.ok, data: data })));
  }

  // ---------------------------------------------------------------- render
  let lastNotes = { id: null, text: "" };
  function renderNotes(s) {
    const card = $("notes-card");
    if (!card) return;
    let text = s ? (s.notes || "") : "";
    // an update built without notes (e.g. after clearing answers) must not erase what is on screen
    if (s && s.notes_known === false && lastNotes.id === s.id) text = lastNotes.text;
    else if (s) lastNotes = { id: s.id, text: text };
    $("notes-text").textContent = text;
    card.hidden = !text;
  }

  function renderHeader() {
    const s = slide();
    renderNotes(s);
    if (!s) {
      els.question.textContent = "No questions yet";
      els.counter.textContent = "";
      return;
    }
    if (els.question.textContent !== s.question) {
      els.question.textContent = s.question;
      els.question.classList.remove("question-arrive");
      void els.question.offsetWidth;
      els.question.classList.add("question-arrive");
    }
    applyQuestionStyle(els.question, s.style);
    els.counter.textContent = "Question " + (state.index + 1) + " of " + state.total;
    setLiveValue(els.total, s.results.total);
    els.plural.textContent = s.results.total === 1 ? "" : "s";
    // Wording follows the slide type: a Q&A slide collects questions, not votes; quiz slides reveal the answer.
    const isQA = s.type === "qa";
    const isQuiz = s.type === "quiz";
    const noun = $("vote-noun");
    if (noun) noun.textContent = isQA ? "question" : "answer";
    const lockText = isQA
      ? (s.voting_open ? "Lock questions" : "Unlock questions")
      : isQuiz
        ? (s.voting_open ? "Reveal Answer" : "Hide Answer / Reopen")
        : (s.voting_open ? "Lock voting" : "Unlock voting");
    els.toggle.textContent = lockText;
    els.toggle.setAttribute("aria-label", lockText);
    els.toggle.classList.toggle("is-reveal-btn", isQuiz && s.voting_open);

    const prevBtn = $("prev");
    const nextBtn = $("next");
    const isFirst = state.index <= 0;
    const isLast = state.total > 0 && state.index >= state.total - 1;
    if (prevBtn) prevBtn.disabled = isFirst;
    if (nextBtn) {
      if (isLast) {
        nextBtn.innerHTML = 'End presentation <span aria-hidden="true">✓</span>';
        nextBtn.classList.add("is-finish");
        nextBtn.setAttribute("aria-label", "End presentation");
      } else {
        nextBtn.innerHTML = 'Next <span aria-hidden="true">→</span>';
        nextBtn.classList.remove("is-finish");
        nextBtn.setAttribute("aria-label", "Next slide");
      }
    }
    els.progress.style.width = ((state.index + 1) / state.total * 100) + "%";
    if (els.aiGroup) els.aiGroup.hidden = !(s.type === "wordcloud" || s.type === "text");
    if (s.image_url && els.bannerImg && els.bannerWrap) {
      els.bannerImg.src = s.image_url;
      els.bannerWrap.style.display = "block";
    } else if (els.bannerWrap) {
      els.bannerWrap.style.display = "none";
    }
  }

  function renderResults() {
    const s = slide();
    if (!s) return;
    const r = s.results;
    els.avg.hidden = true;
    const hasReveal = s.correct_option_id != null;
    els.quizNote.hidden = !hasReveal;
    if (hasReveal) {
      const correctOpt = (s.options || []).find((o) => o.id === s.correct_option_id);
      const correctName = correctOpt ? correctOpt.text : "";
      const totalVotes = Number(r.total || 0);
      const correctCount = Number((r.counts || {})[String(s.correct_option_id)] || 0);
      if (totalVotes > 0) {
        const pct = Math.round((correctCount / totalVotes) * 100);
        els.quizNote.textContent = (correctName ? "✓ Correct answer: " + correctName : "✓ Correct answer highlighted in green") + " · " + correctCount + " / " + totalVotes + " correct (" + pct + "%)";
      } else {
        els.quizNote.textContent = correctName ? ("✓ Correct answer: " + correctName) : "✓ The correct answer is highlighted in green.";
      }
    }
    const explain = $("quiz-explain");
    if (explain) {
      const showExplain = hasReveal && Boolean(s.explanation);
      explain.hidden = !showExplain;
      explain.textContent = showExplain ? "💡 " + s.explanation : "";
    }
    els.hiddenNote.hidden = !r.hidden;
    if (r.hidden) els.hiddenNote.textContent = r.hidden + " answer(s) held back by moderation or hidden by you.";

    if (r.kind === "pins") {
      showView("pin");
      if (els.pinImg && (s.image_url || r.image_url)) {
        els.pinImg.src = s.image_url || r.image_url;
      }
      if (els.pinDots) {
        els.pinDots.innerHTML = "";
        const pins = r.pins || [];
        pins.forEach((p) => {
          const dot = document.createElement("span");
          dot.className = "pin-dot-marker";
          dot.style.left = p.x + "%";
          dot.style.top = p.y + "%";
          els.pinDots.appendChild(dot);
        });
      }
      return;
    }

    if (r.kind === "options") {
      showView("chart");
      chart.options.indexAxis = "y";
      if (chart.options.scales && chart.options.scales.x && chart.options.scales.y) {
        chart.options.scales.x.grid.display = true;
        chart.options.scales.x.grid.color = "rgba(0, 0, 0, 0.05)";
        chart.options.scales.y.grid.display = false;
        chart.options.scales.y.ticks.color = (ctx) => {
          const opt = s.options[ctx.index];
          if (s.correct_option_id != null && opt && opt.id === s.correct_option_id) return "#16a34a";
          return "#14213D";
        };
      }
      chart.data.labels = s.options.map((o) =>
        (s.correct_option_id != null && o.id === s.correct_option_id) ? ("✓ " + o.text) : o.text
      );
      chart.data.datasets[0].data = s.options.map((o) => (r.counts || {})[o.id] || 0);
      chart.data.datasets[0].backgroundColor = s.options.map((o, idx) => {
        if (s.correct_option_id == null) return MODERN_PALETTE[idx % MODERN_PALETTE.length];
        return o.id === s.correct_option_id ? "#16a34a" : "#94A3B8"; // quiz reveal
      });
      chart.data.datasets[0].borderRadius = 10;
      chart.data.datasets[0].maxBarThickness = 34;
      updateChart();
    } else if (r.kind === "ranking") {
      showView("chart");
      chart.options.indexAxis = "y";
      if (chart.options.scales && chart.options.scales.x && chart.options.scales.y) {
        chart.options.scales.x.grid.display = true;
        chart.options.scales.x.grid.color = "rgba(0, 0, 0, 0.05)";
        chart.options.scales.y.grid.display = false;
      }
      const sortedOpts = s.options.slice().sort((a, b) => ((r.scores || {})[b.id] || 0) - ((r.scores || {})[a.id] || 0));
      chart.data.labels = sortedOpts.map((o) => o.text);
      chart.data.datasets[0].data = sortedOpts.map((o) => (r.scores || {})[o.id] || 0);
      chart.data.datasets[0].backgroundColor = sortedOpts.map((_, idx) => ["#FFB020", "#94A3B8", "#D97706", "#3B82F6", "#10B981"][idx % 5]);
      chart.data.datasets[0].borderRadius = 10;
      chart.data.datasets[0].maxBarThickness = 34;
      updateChart();
    } else if (r.kind === "allocation") {
      showView("chart");
      chart.options.indexAxis = "y";
      if (chart.options.scales && chart.options.scales.x && chart.options.scales.y) {
        chart.options.scales.x.grid.display = true;
        chart.options.scales.x.grid.color = "rgba(0, 0, 0, 0.05)";
        chart.options.scales.y.grid.display = false;
      }
      const av = r.averages || {};
      const sorted = s.options.slice().sort((a, b) => (av[b.id] || 0) - (av[a.id] || 0));
      chart.data.labels = sorted.map((o) => o.text);
      chart.data.datasets[0].data = sorted.map((o) => av[o.id] || 0);
      chart.data.datasets[0].backgroundColor = sorted.map((_, idx) => MODERN_PALETTE[idx % MODERN_PALETTE.length]);
      chart.data.datasets[0].borderRadius = 10;
      chart.data.datasets[0].maxBarThickness = 34;
      updateChart();
      els.avg.hidden = false;
      els.avg.textContent = "Average points given (out of 100)";
    } else if (r.kind === "qa") {
      showView("qa");
      renderQA(r.questions || []);
    } else if (r.kind === "content") {
      showView("content");
      renderContent(s.bullets || s.options.map((o) => o.text));
    } else if (r.kind === "scale") {
      showView("chart");
      const keys = Object.keys(r.counts || {}).sort((a, b) => Number(a) - Number(b));
      chart.options.indexAxis = "x";
      if (chart.options.scales && chart.options.scales.x && chart.options.scales.y) {
        chart.options.scales.x.grid.display = false;
        chart.options.scales.y.grid.display = true;
        chart.options.scales.y.grid.color = "rgba(0, 0, 0, 0.05)";
      }
      chart.data.labels = keys.map((k, i) => {
        let lbl = String(k);
        if (i === 0 && s.scale && s.scale.min_label) {
          const raw = s.scale.min_label.replace(/^\d+[\s\-\:\.]*/, "").trim();
          lbl = raw ? `${k} (${raw})` : k;
        } else if (i === keys.length - 1 && s.scale && s.scale.max_label) {
          const raw = s.scale.max_label.replace(/^\d+[\s\-\:\.]*/, "").trim();
          lbl = raw ? `${k} (${raw})` : k;
        }
        return lbl;
      });
      chart.data.datasets[0].data = keys.map((k) => (r.counts || {})[k]);
      chart.data.datasets[0].backgroundColor = keys.map((_, i) => MODERN_PALETTE[i % MODERN_PALETTE.length]);
      chart.data.datasets[0].borderRadius = 10;
      chart.data.datasets[0].maxBarThickness = 42;
      updateChart();
      els.avg.hidden = r.average == null;
      els.avg.textContent = "Average rating: ⭐ " + (r.average != null ? Number(r.average).toFixed(1) : "—");
    } else if (r.kind === "words") {
      showView("cloud");
      renderCloud(r.words);
    } else {
      showView("entries");
      renderEntries(r.entries);
    }
    renderLeaderboard();
  }

  function renderQA(questions) {
    if (!els.qa) return;
    els.qa.replaceChildren();
    if (!questions.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "Waiting for audience questions…";
      els.qa.appendChild(empty);
      return;
    }
    const grid = document.createElement("div");
    grid.className = "qa-cards-grid";
    questions.forEach((q) => {
      const card = document.createElement("div");
      card.className = "qa-card" + (q.answered ? " is-answered" : "");

      const upWrap = document.createElement("div");
      upWrap.className = "qa-upvote-badge";
      upWrap.textContent = "▲ " + q.upvotes;
      card.appendChild(upWrap);

      const content = document.createElement("div");
      content.className = "qa-content-wrap";
      const p = document.createElement("p");
      p.className = "qa-question-text";
      p.textContent = q.text;
      content.appendChild(p);

      if (q.answered) {
        const tag = document.createElement("span");
        tag.className = "badge ok";
        tag.textContent = "✓ Answered";
        content.appendChild(tag);
      }
      card.appendChild(content);

      const actions = document.createElement("div");
      actions.className = "qa-actions-row";

      const ansBtn = document.createElement("button");
      ansBtn.type = "button";
      ansBtn.className = "btn secondary small";
      ansBtn.textContent = q.answered ? "Unmark" : "✓ Answer";
      ansBtn.onclick = () => {
        sendObj({
          type: "qa_action",
          slide_id: slide().id,
          question_id: q.id,
          action: "answered",
        });
      };

      const hideBtn = document.createElement("button");
      hideBtn.type = "button";
      hideBtn.className = "btn secondary small";
      hideBtn.textContent = "✕ Hide";
      hideBtn.onclick = () => {
        sendObj({
          type: "qa_action",
          slide_id: slide().id,
          question_id: q.id,
          action: "hide",
        });
      };

      actions.append(ansBtn, hideBtn);
      card.appendChild(actions);
      grid.appendChild(card);
    });
    els.qa.appendChild(grid);
  }

  // Slide text formatting chosen in the editor (size, bold, italic, underline, alignment, colour).
  function applyQuestionStyle(el, st) {
    if (!el) return;
    st = st || {};
    const scale = { sm: 0.8, md: 1, lg: 1.25, xl: 1.55 }[st.size] || 1;
    el.style.zoom = scale === 1 ? "" : String(scale);
    el.style.textAlign = st.align || "";
    el.style.fontStyle = st.italic ? "italic" : "";
    el.style.textDecoration = st.underline ? "underline" : "";
    el.style.fontWeight = st.bold ? "900" : "";
    if (st.color) {
      el.style.setProperty("color", st.color, "important");
      el.style.setProperty("-webkit-text-fill-color", st.color, "important");
    } else {
      el.style.removeProperty("color");
      el.style.removeProperty("-webkit-text-fill-color");
    }
  }

  function renderContent(bullets) {
    if (!els.content) return;
    els.content.replaceChildren();
    const box = document.createElement("div");
    box.className = "content-slide-box";
    if (bullets && bullets.length) {
      const ul = document.createElement("ul");
      ul.className = "content-bullets-list";
      bullets.forEach((b) => {
        const li = document.createElement("li");
        li.textContent = b;
        ul.appendChild(li);
      });
      box.appendChild(ul);
    } else if (!["heading", "image"].includes(((slide() || {}).style || {}).variant)) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "Informational presentation slide.";
      box.appendChild(p);
    }
    els.content.appendChild(box);
  }

  function renderCloud(words) {
    els.cloud.replaceChildren();
    if (!words.length) {
      els.cloud.textContent = "Waiting for answers…";
      return;
    }
    const max = Math.max.apply(null, words.map((w) => w.count));
    words.forEach((w, i) => {
      const span = document.createElement("span");
      span.className = "cloud-word";
      span.textContent = w.word;
      span.title = w.count + "×";
      span.style.fontSize = 16 + Math.round(48 * (w.count / max)) + "px";
      span.style.color = COLORS[i % COLORS.length];
      els.cloud.appendChild(span);
    });
  }

  function entryCard(entry) {
    const card = document.createElement("div");
    card.className = "entry";
    const text = document.createElement("span");
    text.textContent = entry.text;
    const btn = document.createElement("button");
    btn.className = "entry-hide";
    btn.type = "button";
    btn.title = "Hide this answer";
    btn.setAttribute("aria-label", "Hide this answer");
    btn.textContent = "✕";
    btn.onclick = () => postForm("/responses/" + entry.id + "/hide/");
    card.append(text, btn);
    return card;
  }

  function renderEntries(entries) {
    els.entries.replaceChildren();
    if (!entries.length) {
      els.entries.textContent = "Waiting for answers…";
      return;
    }
    const grouped = entries.some((e) => e.group);
    if (!grouped) {
      entries.forEach((e) => els.entries.appendChild(entryCard(e)));
      return;
    }
    const groups = {};
    entries.forEach((e) => { (groups[e.group || "Other"] = groups[e.group || "Other"] || []).push(e); });
    Object.keys(groups).forEach((name) => {
      const col = document.createElement("div");
      col.className = "entry-group";
      const h = document.createElement("h4");
      h.textContent = name + " (" + groups[name].length + ")";
      col.appendChild(h);
      groups[name].forEach((e) => col.appendChild(entryCard(e)));
      els.entries.appendChild(col);
    });
  }

  function movement(row) {
    const el = document.createElement("span");
    el.className = "lb-delta";
    if (row.delta == null) { el.textContent = ""; return el; }
    if (row.delta > 0) { el.textContent = "▲" + row.delta; el.classList.add("is-up"); el.setAttribute("aria-label", "Moved up " + row.delta); }
    else if (row.delta < 0) { el.textContent = "▼" + Math.abs(row.delta); el.classList.add("is-down"); el.setAttribute("aria-label", "Moved down " + Math.abs(row.delta)); }
    else { el.textContent = "–"; el.setAttribute("aria-label", "Same place"); }
    return el;
  }

  function renderLeaderboard() {
    const s = slide();
    const board = s && s.leaderboard;
    els.lbCard.hidden = !board;
    if (!board) return;
    // while voting is open the board shows the standings BEFORE this question, so it never gives the answer away
    const live = Boolean(s.leaderboard_live);
    const eyebrow = $("lb-eyebrow"), title = $("lb-title");
    if (eyebrow) eyebrow.textContent = live ? "STANDINGS BEFORE THIS QUESTION" : "UPDATED AFTER THIS QUESTION";
    if (title) title.textContent = "Leaderboard";
    els.lb.replaceChildren();
    if (!board.length) {
      const li = document.createElement("li");
      li.textContent = live ? "Points appear here once the first quiz question is answered." : "No points yet.";
      els.lb.appendChild(li);
    }
    board.forEach((row, index) => {
      const li = document.createElement("li");
      li.className = index < 3 ? "podium podium-" + (index + 1) : "";
      const name = document.createElement("span");
      name.textContent = row.name;
      const pts = document.createElement("strong");
      pts.textContent = row.points + " pts";
      const place = document.createElement("span");
      place.className = "leaderboard-place";
      place.setAttribute("aria-label", "Place " + row.rank);
      place.textContent = row.rank <= 3 ? ["🥇", "🥈", "🥉"][row.rank - 1] : String(row.rank);
      li.append(place, name, movement(row), pts);
      els.lb.appendChild(li);
    });
  }

  function updateLeaderboardButtonVisibility() {
    const s = slide();
    const isQuiz = Boolean(s && s.type === "quiz");
    if (els.btnLiveLb) {
      els.btnLiveLb.hidden = !isQuiz;
      els.btnLiveLb.style.display = isQuiz ? "inline-flex" : "none";
      const lbClosed = !els.lbStage || els.lbStage.style.display === "none";
      els.btnLiveLb.classList.toggle("lb-pulse", isQuiz && !s.voting_open && lbClosed);
    }
    if (!isQuiz && els.lbStage && els.lbStage.style.display !== "none") {
      els.lbStage.style.display = "none";
      if (els.btnLiveLb) els.btnLiveLb.classList.remove("is-active");
    }
  }

  function renderAll() {
    renderHeader();
    renderResults();
    updateLeaderboardButtonVisibility();
    if (els.aiOut) els.aiOut.textContent = "";
  }

  // ------------------------------------------------------------ websocket
  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(proto + "://" + location.host + "/ws/p/" + code + "/");
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "state") {
        state = msg;
        renderAll();
        renderStatus();
      } else if (msg.type === "results" && slide() && slide().id === msg.slide_id) {
        slide().results = msg.results;
        renderHeader();
        renderResults();
      } else if (msg.type === "presence") {
        const el = $("presence-count");
        if (el) setLiveValue(el, msg.count || 1);
        setJoined(msg.count);
      } else if (msg.type === "toggle_results") {
        resultsHidden = Boolean(msg.hidden);
        const tr = $("toggle-results");
        if (tr) tr.textContent = resultsHidden ? "Show results" : "Hide results";
        const stage = $("results-stage");
        if (stage) stage.style.visibility = resultsHidden ? "hidden" : "visible";
      } else if (msg.type === "reaction") {
        spawnReaction(msg.emoji);
      } else if (msg.type === "toggle_leaderboard") {
        if (msg.visible) {
          renderLeaderboardStage(msg.leaderboard);
          if (els.lbStage) els.lbStage.style.display = "flex";
          if (els.btnLiveLb) els.btnLiveLb.classList.add("is-active");
          playFanfare();
        } else {
          if (els.lbStage) els.lbStage.style.display = "none";
          if (els.btnLiveLb) els.btnLiveLb.classList.remove("is-active");
        }
      }
    };
    ws.onclose = () => {
      els.counter.textContent = "Reconnecting…";
      setTimeout(connect, 1500);
    };
  }

  function sendObj(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
  }
  function send(type) {
    sendObj({ type: type });
  }
  $("next").onclick = () => {
    if (state && state.total > 0 && state.index >= state.total - 1) {
      const modal = $("end-session-modal");
      if (modal) modal.hidden = false;
      else send("end_presentation");
    } else {
      send("next");
    }
  };
  $("prev").onclick = () => send("prev");
  els.toggle.onclick = () => send("toggle_voting");

  // ----------------------------------------------------------- Countdown Timer
  let timerDuration = 30;
  let timerRemaining = 30;
  let timerInterval = null;
  const timerCountdown = $("timer-countdown");
  const timerToggleBtn = $("timer-toggle-btn");
  const timerResetBtn = $("timer-reset-btn");
  const timerProgressWrap = $("timer-progress-wrap");
  const timerProgressFill = $("timer-progress-fill");

  function formatTimer(sec) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
  }

  function updateTimerUI() {
    if (timerCountdown) timerCountdown.textContent = formatTimer(timerRemaining);
    if (timerProgressFill) {
      const pct = (timerRemaining / timerDuration) * 100;
      timerProgressFill.style.width = pct + "%";
      if (pct <= 20) timerProgressFill.style.backgroundColor = "var(--danger)";
      else timerProgressFill.style.backgroundColor = "var(--primary)";
    }
  }

  function stopTimer() {
    if (timerInterval) {
      clearInterval(timerInterval);
      timerInterval = null;
    }
    if (timerToggleBtn) timerToggleBtn.textContent = "▶ Start timer";
  }

  function startTimer() {
    stopTimer();
    if (timerRemaining <= 0) timerRemaining = timerDuration;
    if (timerProgressWrap) timerProgressWrap.hidden = false;
    if (timerToggleBtn) timerToggleBtn.textContent = "⏸ Pause";
    updateTimerUI();
    sendObj({ type: "timer", action: "start", duration: timerRemaining });

    timerInterval = setInterval(() => {
      timerRemaining -= 1;
      updateTimerUI();
      if (timerRemaining <= 0) {
        stopTimer();
        showToast("Time's up!");
        if (slide() && slide().voting_open) {
          send("toggle_voting");
        }
      }
    }, 1000);
  }

  if (timerToggleBtn) {
    timerToggleBtn.onclick = () => {
      if (timerInterval) {
        stopTimer();
        sendObj({ type: "timer", action: "stop" });
      } else {
        startTimer();
      }
    };
  }

  if (timerResetBtn) {
    timerResetBtn.onclick = () => {
      stopTimer();
      timerRemaining = timerDuration;
      updateTimerUI();
      if (timerProgressWrap) timerProgressWrap.hidden = true;
      sendObj({ type: "timer", action: "reset", duration: timerDuration });
    };
  }

  document.querySelectorAll(".timer-preset-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".timer-preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      timerDuration = parseInt(btn.dataset.time, 10);
      timerRemaining = timerDuration;
      stopTimer();
      if (timerProgressWrap) timerProgressWrap.hidden = true;
      updateTimerUI();
      sendObj({ type: "timer", action: "reset", duration: timerDuration });
    };
  });

  // ------------------------------------------------ End Presentation Session
  const endModal = $("end-session-modal");
  const endBtn = $("btn-end-session");
  const endConfirmBtn = $("end-modal-confirm-btn");
  const endCancelBtn = $("end-modal-cancel-btn");
  const endCloseBtn = $("end-modal-close-btn");

  if (endBtn && endModal) {
    endBtn.onclick = () => { endModal.hidden = false; };
    if (endCancelBtn) endCancelBtn.onclick = () => { endModal.hidden = true; };
    if (endCloseBtn) endCloseBtn.onclick = () => { endModal.hidden = true; };
    endModal.onclick = (e) => { if (e.target === endModal) endModal.hidden = true; };
    if (endConfirmBtn) {
      endConfirmBtn.onclick = () => {
        endModal.hidden = true;
        send("end_presentation");
        showToast("Presentation concluded.");
      };
    }
  }

  // Toggle Results visibility
  let resultsHidden = false;
  const toggleResults = $("toggle-results");
  if (toggleResults) {
    toggleResults.onclick = () => {
      resultsHidden = !resultsHidden;
      toggleResults.textContent = resultsHidden ? "Show results" : "Hide results";
      const stage = $("results-stage");
      if (stage) stage.style.visibility = resultsHidden ? "hidden" : "visible";
      sendObj({ type: "toggle_results", hidden: resultsHidden });
    };
  }

  // Reset votes for current slide
  const resetVotesBtn = $("presenter-reset-votes");
  if (resetVotesBtn) {
    resetVotesBtn.onclick = () => {
      const s = slide();
      if (!s) return;
      if (confirm("Clear all answers for this question?")) {
        postForm("/slides/" + s.id + "/reset/").then((r) => {
          if (r.ok) {
            s.results.total = 0;
            renderHeader();
            renderResults();
          }
        });
      }
    };
  }

  // Share Modal on Presenter Screen
  const toast = $("toast-notice");
  function showToast(msg) {
    if (!toast) return;
    toast.textContent = msg || "Copied to clipboard!";
    toast.classList.add("is-active");
    setTimeout(() => toast.classList.remove("is-active"), 2200);
  }
  const shareBtn = $("presenter-share-btn");
  const shareModal = $("share-modal");
  if (shareBtn && shareModal) {
    const fullUrl = window.location.origin + "/v/" + code + "/";
    $("modal-share-url").value = fullUrl;
    const shareText = "Join my live session on LivePoll: " + fullUrl + " (Join code: " + $("modal-share-code").textContent.trim() + ")";
    $("share-whatsapp").href = "https://api.whatsapp.com/send?text=" + encodeURIComponent(shareText);
    $("share-email").href = "mailto:?subject=" + encodeURIComponent("LivePoll Presentation") + "&body=" + encodeURIComponent(shareText);
    $("share-x").href = "https://twitter.com/intent/tweet?text=" + encodeURIComponent(shareText);
    $("share-device").onclick = () => {
      if (navigator.share) {
        navigator.share({ title: "LivePoll", text: "Join live presentation", url: fullUrl }).catch(() => {});
      } else {
        navigator.clipboard.writeText(fullUrl).then(() => showToast("Direct link copied!"));
      }
    };
    shareBtn.onclick = () => { shareModal.hidden = false; };
    $("share-close-btn").onclick = () => { shareModal.hidden = true; };
    shareModal.onclick = (e) => { if (e.target === shareModal) shareModal.hidden = true; };
    $("modal-copy-code-btn").onclick = () => {
      navigator.clipboard.writeText($("modal-share-code").textContent.trim()).then(() => showToast("Join code copied!"));
    };
    $("modal-copy-url-btn").onclick = () => {
      navigator.clipboard.writeText(fullUrl).then(() => showToast("Direct link copied!"));
    };
  }

  // Smartphone Remote Controller Modal
  const remoteBtn = $("presenter-remote-btn");
  const remoteModal = $("remote-modal");
  if (remoteBtn && remoteModal) {
    const remoteQrImg = $("modal-remote-qr");
    let remoteUrl = "";
    if (remoteQrImg && remoteQrImg.src) {
      const parsed = new URL(remoteQrImg.src, window.location.origin);
      const token = parsed.searchParams.get("token") || "";
      remoteUrl = window.location.origin + "/presentations/" + pk + "/remote/?token=" + encodeURIComponent(token);
    }
    const remoteInput = $("modal-remote-url");
    if (remoteInput) remoteInput.value = remoteUrl;

    remoteBtn.onclick = () => { remoteModal.hidden = false; };
    const closeRemote = $("remote-close-btn");
    if (closeRemote) closeRemote.onclick = () => { remoteModal.hidden = true; };
    remoteModal.onclick = (e) => { if (e.target === remoteModal) remoteModal.hidden = true; };
    const copyRemoteBtn = $("modal-copy-remote-btn");
    if (copyRemoteBtn) {
      copyRemoteBtn.onclick = () => {
        navigator.clipboard.writeText(remoteUrl).then(() => showToast("Remote link copied!"));
      };
    }
  }

  // ---------------------------------------- Ready screen / ended screen / join panel
  const ready = $("ready-overlay");
  let joinOnly = false;
  function setJoined(count) {
    const n = Math.max((Number(count) || 1) - 1, 0); // the presenter's own screen is not an attendee
    const el = $("ready-presence");
    if (el) el.textContent = n;
    const lab = $("ready-presence-label");
    if (lab) lab.textContent = n === 1 ? "person has joined" : "people have joined";
  }
  function showReady(mode) {
    if (!ready) return;
    ready.dataset.mode = mode;
    const lead = $("ready-lead"), eyebrow = $("ready-eyebrow");
    if (mode === "ended") {
      eyebrow.textContent = "SESSION ENDED";
      lead.textContent = "Your audience has seen the thank-you screen. Save this run or open the results.";
    } else if (mode === "join") {
      eyebrow.textContent = "JOIN THE CONVERSATION";
      lead.textContent = "Show this to anyone who joins late.";
    } else {
      eyebrow.textContent = "READY TO PRESENT";
      lead.textContent = "Your audience can join now and will wait until you press Start.";
    }
    const pod = $("ready-podium");
    if (pod) {
      pod.replaceChildren();
      const winners = mode === "ended" && state && state.podium ? state.podium : [];
      winners.forEach((p, i) => {
        const li = document.createElement("li");
        li.className = "podium-" + (i + 1);
        const place = document.createElement("span"); place.className = "place"; place.textContent = ["🥇", "🥈", "🥉"][i];
        const name = document.createElement("span"); name.className = "name"; name.textContent = p.name;
        const pts = document.createElement("span"); pts.className = "points"; pts.textContent = p.points + " pts";
        li.append(place, name, pts);
        pod.appendChild(li);
      });
      pod.hidden = !winners.length;
      if (winners.length) lead.textContent = "And the winner is " + winners[0].name + "! Save this run or open the results.";
    }
    ready.querySelectorAll("[data-when]").forEach((el) => {
      el.hidden = el.dataset.when.split(" ").indexOf(mode) === -1;
    });
    $("ready-close").hidden = mode !== "join";
    ready.hidden = false;
    const focusTarget = mode === "lobby" ? $("ready-start") : (mode === "join" ? $("ready-close") : ready.querySelector("a.btn"));
    if (focusTarget && !focusTarget.hidden) focusTarget.focus({ preventScroll: true });
  }
  function renderStatus() {
    if (!ready || !state) return;
    if (state.status === "lobby" || state.status === "ended") {
      joinOnly = false;
      showReady(state.status);
    } else if (!joinOnly) {
      ready.hidden = true;
    }
    if (state.presence != null) setJoined(state.presence);
  }
  if (ready) {
    $("ready-link").value = window.location.origin + "/v/" + code + "/";
    $("ready-copy").onclick = () => navigator.clipboard.writeText($("ready-link").value).then(() => showToast("Join link copied!"));
    $("ready-start").onclick = () => send("start");
    $("ready-again").onclick = () => location.reload();
    $("ready-archive").onclick = () => { const b = $("presenter-archive-btn"); if (b) b.click(); };
    const closeJoin = () => { joinOnly = false; ready.hidden = true; $("join-pill").focus({ preventScroll: true }); };
    $("ready-close").onclick = closeJoin;
    const pill = $("join-pill");
    pill.onclick = () => { joinOnly = true; showReady("join"); };
    document.addEventListener("keydown", (e) => {
      if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape" && joinOnly) closeJoin();
      if ((e.key === "j" || e.key === "J") && state && state.status === "live") {
        if (joinOnly) closeJoin(); else pill.click();
      }
    });
    setInterval(() => sendObj({ type: "presence" }), 5000); // keeps the "joined" counter fresh
  }

  // ----------------------------------------------------- More menu + optional timer
  const moreMenu = $("more-menu");
  if (moreMenu) {
    moreMenu.addEventListener("click", (e) => { if (e.target.closest(".more-menu-list button")) moreMenu.open = false; });
    document.addEventListener("click", (e) => { if (!moreMenu.contains(e.target)) moreMenu.open = false; });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") moreMenu.open = false; });
  }
  const timerOpen = $("timer-open-btn");
  const timerStrip = $("stage-timer-strip");
  if (timerOpen && timerStrip) {
    timerOpen.onclick = () => {
      timerStrip.hidden = !timerStrip.hidden;
      timerOpen.lastChild.textContent = timerStrip.hidden ? " Timer" : " Hide timer";
    };
  }

  const fullscreenButton = $("fullscreen");
  function updateFullscreenLabel() {
    const active = Boolean(document.fullscreenElement);
    fullscreenButton.setAttribute("aria-label", active ? "Exit full screen" : "Enter full screen");
    fullscreenButton.querySelector("span").textContent = active ? "Exit full screen" : "Full screen";
  }
  fullscreenButton.onclick = () => {
    if (document.fullscreenElement) {
      document.exitFullscreen();
      return;
    }
    document.documentElement.requestFullscreen().catch(() => {
      fullscreenButton.title = "Full screen is unavailable in this browser.";
    });
  };
  document.addEventListener("fullscreenchange", updateFullscreenLabel);
  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (state && state.status !== "live") return;
    if (e.key === "ArrowRight") {
      if (!(state && state.total > 0 && state.index >= state.total - 1)) send("next");
    }
    if (e.key === "ArrowLeft") send("prev");
  });

  // -------------------------------------------------------------- AI tools
  function aiCall(button, url, fields, onDone) {
    els.aiOut.textContent = "Working…";
    button.disabled = true;
    postForm(url, fields)
      .then((res) => onDone(res))
      .catch(() => { els.aiOut.textContent = "Network error. Please try again."; })
      .finally(() => { button.disabled = false; });
  }

  if (els.aiGroup) {
    els.aiGroup.onclick = () => {
      if (!slide()) return;
      aiCall(els.aiGroup, "/slides/" + slide().id + "/ai/group/", {}, (res) => {
        els.aiOut.textContent = res.ok ? "Answers grouped." : res.data.error;
      });
    };
    $("ai-summary").onclick = () => {
      if (!slide()) return;
      aiCall($("ai-summary"), "/presentations/" + pk + "/ai/summary/", { slide_id: slide().id }, (res) => {
        els.aiOut.textContent = res.ok ? res.data.summary : res.data.error;
      });
    };
    $("ai-summary-all").onclick = () => {
      aiCall($("ai-summary-all"), "/presentations/" + pk + "/ai/summary/", {}, (res) => {
        els.aiOut.textContent = res.ok ? res.data.summary : res.data.error;
      });
    };
  }

  // --------------------------------------------------- Audio Effects Synthesizer
  let audioCtx = null;
  let soundEnabled = false;
  function getAudioContext() {
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
    return audioCtx;
  }
  function playTone(freq, type, duration, gainVal = 0.12) {
    if (!soundEnabled) return;
    try {
      const ctx = getAudioContext();
      if (!ctx) return;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, ctx.currentTime);
      gain.gain.setValueAtTime(gainVal, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + duration);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + duration);
    } catch (e) {}
  }
  function playTick() { playTone(780, "sine", 0.08, 0.08); }
  function playChime() {
    playTone(523.25, "sine", 0.2, 0.12);
    setTimeout(() => playTone(659.25, "sine", 0.35, 0.15), 120);
  }
  function playFanfare() {
    [523.25, 659.25, 783.99, 1046.5].forEach((f, i) => {
      setTimeout(() => playTone(f, "triangle", 0.45, 0.15), i * 140);
    });
  }

  const soundBtn = $("presenter-sound-btn");
  if (soundBtn) {
    soundBtn.onclick = () => {
      soundEnabled = !soundEnabled;
      const icon = $("sound-icon");
      if (icon) icon.textContent = soundEnabled ? "🔊" : "🔈";
      soundBtn.classList.toggle("active", soundEnabled);
      if (soundEnabled) playChime();
    };
  }

  // Floating Emoji Live Reactions Stream
  function spawnReaction(emoji) {
    const stream = $("reaction-stream");
    if (!stream) return;
    const el = document.createElement("span");
    el.className = "reaction-bubble";
    el.textContent = emoji;
    const offset = Math.floor(Math.random() * 80) + 10;
    el.style.left = offset + "px";
    stream.appendChild(el);
    setTimeout(() => el.remove(), 2100);
  }

  // Archive Session Run Modal
  const archiveBtn = $("presenter-archive-btn");
  const archiveModal = $("archive-session-modal");
  if (archiveBtn && archiveModal) {
    archiveBtn.onclick = () => { archiveModal.hidden = false; };
    const closeArchive = $("archive-close-btn");
    const cancelArchive = $("archive-cancel-btn");
    if (closeArchive) closeArchive.onclick = () => { archiveModal.hidden = true; };
    if (cancelArchive) cancelArchive.onclick = () => { archiveModal.hidden = true; };
    archiveModal.onclick = (e) => { if (e.target === archiveModal) archiveModal.hidden = true; };
  }

  // Live Leaderboard Stage Overlay
  let leaderboardVisible = false;

  function renderLeaderboardStage(board) {
    if (!els.lbStage) return;
    board = board || [];
    
    const p1 = board[0] || null;
    const p2 = board[1] || null;
    const p3 = board[2] || null;

    const name1 = $("podium-name-1"), score1 = $("podium-score-1");
    const name2 = $("podium-name-2"), score2 = $("podium-score-2");
    const name3 = $("podium-name-3"), score3 = $("podium-score-3");

    if (name1) name1.textContent = p1 ? p1.name : "—";
    if (score1) score1.textContent = p1 ? (p1.points + " pts") : "0 pts";
    
    if (name2) name2.textContent = p2 ? p2.name : "—";
    if (score2) score2.textContent = p2 ? (p2.points + " pts") : "0 pts";
    
    if (name3) name3.textContent = p3 ? p3.name : "—";
    if (score3) score3.textContent = p3 ? (p3.points + " pts") : "0 pts";

    const subtitle = $("lb-stage-subtitle");
    if (subtitle) {
      subtitle.textContent = board.length ? ("Top " + board.length + " participants") : "No quiz points yet. Run a quiz question to see live rankings!";
    }

    const list = $("lb-runners-up-list");
    if (list) {
      list.replaceChildren();
      const runners = board.slice(3);
      if (!runners.length && !p1) {
        const empty = document.createElement("li");
        empty.className = "lb-empty-item";
        empty.textContent = "Answer quiz questions to earn points and climb the podium!";
        list.appendChild(empty);
      } else {
        runners.forEach((row, i) => {
          const rank = row.rank || (i + 4);
          const li = document.createElement("li");
          li.className = "lb-runner-item";
          
          const rankSpan = document.createElement("span");
          rankSpan.className = "lb-runner-rank";
          rankSpan.textContent = "#" + rank;

          const nameSpan = document.createElement("span");
          nameSpan.className = "lb-runner-name";
          nameSpan.textContent = row.name;

          const deltaSpan = document.createElement("span");
          deltaSpan.className = "lb-runner-delta";
          if (row.delta > 0) {
            deltaSpan.textContent = "▲ +" + row.delta;
            deltaSpan.className += " is-up";
          } else if (row.delta < 0) {
            deltaSpan.textContent = "▼ " + row.delta;
            deltaSpan.className += " is-down";
          } else {
            deltaSpan.textContent = "•";
          }

          const ptsSpan = document.createElement("span");
          ptsSpan.className = "lb-runner-pts";
          ptsSpan.textContent = row.points + " pts";

          li.append(rankSpan, nameSpan, deltaSpan, ptsSpan);
          list.appendChild(li);
        });
      }
    }
  }

  function fetchAndShowLeaderboard() {
    fetch("/presentations/" + pk + "/leaderboard/")
      .then((r) => r.json())
      .then((data) => {
        renderLeaderboardStage(data.leaderboard);
      })
      .catch(() => {
        const s = slide();
        renderLeaderboardStage((s && s.leaderboard) || []);
      });
  }

  function toggleLiveLeaderboard(forceState) {
    const s = slide();
    if (!s || s.type !== "quiz") return; // Leaderboard is strictly for quiz slides
    if (!els.lbStage) return;
    leaderboardVisible = forceState !== undefined ? forceState : (els.lbStage.style.display === "none");
    if (leaderboardVisible) {
      fetchAndShowLeaderboard();
      els.lbStage.style.display = "flex";
      if (els.btnLiveLb) els.btnLiveLb.classList.add("is-active");
      playFanfare();
    } else {
      els.lbStage.style.display = "none";
      if (els.btnLiveLb) els.btnLiveLb.classList.remove("is-active");
    }
    sendObj({ type: "toggle_leaderboard", visible: leaderboardVisible });
  }

  if (els.btnLiveLb) {
    els.btnLiveLb.onclick = () => toggleLiveLeaderboard();
  }
  if (els.lbStageClose) {
    els.lbStageClose.onclick = () => toggleLiveLeaderboard(false);
  }

  document.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
    if (e.key === "l" || e.key === "L") {
      const s = slide();
      if (!s || s.type !== "quiz") return; // Leaderboard is strictly for quiz slides
      e.preventDefault();
      toggleLiveLeaderboard();
    }
  });

  connect();
})();
