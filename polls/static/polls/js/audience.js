(function () {
  const app = document.getElementById("app");
  const code = app.dataset.code;
  const $ = (id) => document.getElementById(id);
  const els = {
    status: $("status"), poll: $("poll"), question: $("question"), body: $("body"),
    message: $("message"), nameCard: $("name-card"), nameInput: $("name-input"),
    connection: $("connection-state"),
    timerBar: $("audience-timer-bar"), timerClock: $("audience-timer-clock"),
    timerFill: $("audience-timer-fill"),
    sessionEndedCard: $("session-ended-card"), endedScore: $("ended-total-score"),
    footnote: $("audience-footnote"),
  };

  let ws = null;
  let state = null;
  let notice = "";
  let draft = "";
  let rankingOrder = null;
  let audTimerInterval = null;
  let audTimerRemaining = 0;
  let audTimerTotal = 0;
  let renderedSlideId = null;
  let lastRenderedMessage = null;
  let pendingOptionId = null;
  let editingVote = false;
  const reducedMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const ERRORS = {
    closed: "Voting is closed for this question.",
    already_voted: "You have already answered this question.",
    not_current: "The presenter moved on to another question.",
    no_session: "Please enable cookies and reload the page.",
    limit: "You have reached the maximum number of answers.",
    duplicate: "You already sent that answer.",
    slow_down: "You're going too fast. Please wait a few seconds.",
    ip_limit: "Too many people have already answered from your network.",
    bad_request: "Something went wrong. Please try again.",
    bad_total: "Your points must add up to exactly 100.",
  };

  function mine() {
    return (state && state.mine) || {
      vote: null, count: 0, points: 0, total_points: 0, nickname: null,
      upvoted_qa: [], ranking: []
    };
  }

  function send(obj) {
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
  }

  function answer(slide, fields) {
    notice = "";
    send(Object.assign({ type: "answer", slide_id: slide.id }, fields));
  }

  // ----------------------------------------------------------- timer sync
  function updateAudTimerUI() {
    if (els.timerClock) {
      const m = Math.floor(audTimerRemaining / 60);
      const s = audTimerRemaining % 60;
      els.timerClock.textContent = (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
    }
    if (els.timerFill && audTimerTotal > 0) {
      const pct = (audTimerRemaining / audTimerTotal) * 100;
      els.timerFill.style.width = pct + "%";
      if (pct <= 20) els.timerFill.style.backgroundColor = "var(--danger)";
      else els.timerFill.style.backgroundColor = "var(--primary)";
    }
  }

  function handleTimerMessage(msg) {
    if (msg.action === "start") {
      if (audTimerInterval) clearInterval(audTimerInterval);
      audTimerTotal = msg.duration;
      audTimerRemaining = msg.duration;
      if (els.timerBar) els.timerBar.hidden = false;
      updateAudTimerUI();
      audTimerInterval = setInterval(() => {
        audTimerRemaining -= 1;
        updateAudTimerUI();
        if (audTimerRemaining <= 0) {
          clearInterval(audTimerInterval);
          audTimerInterval = null;
        }
      }, 1000);
    } else if (msg.action === "stop") {
      if (audTimerInterval) {
        clearInterval(audTimerInterval);
        audTimerInterval = null;
      }
    } else if (msg.action === "reset") {
      if (audTimerInterval) {
        clearInterval(audTimerInterval);
        audTimerInterval = null;
      }
      if (els.timerBar) els.timerBar.hidden = true;
    }
  }

  // ---------------------------------------------------------------- render
  function render() {
    if (state && state.ended) {
      els.poll.hidden = true;
      els.nameCard.hidden = true;
      els.status.hidden = true;
      if (els.timerBar) els.timerBar.hidden = true;
      if (els.sessionEndedCard) {
        els.sessionEndedCard.hidden = false;
        if (els.endedScore) els.endedScore.textContent = (mine().total_points || 0) + " pts";
        renderFinal();
      }
      return;
    }
    if (els.sessionEndedCard) els.sessionEndedCard.hidden = true;

    const needsName = state && state.has_quiz && !mine().nickname;
    els.nameCard.hidden = !needsName;
    if (needsName) {
      els.poll.hidden = true;
      els.status.hidden = true;
      return;
    }
    const slide = state && state.slide;
    if (!slide) {
      renderedSlideId = null;
      els.poll.hidden = true;
      els.status.hidden = false;
      els.status.classList.remove("is-reconnecting");
      els.status.textContent = state && state.waiting ? "You are in! Waiting for the presenter to start…" : "Waiting for the presenter…";
      return;
    }
    els.status.hidden = true;
    els.status.classList.remove("is-reconnecting");
    els.poll.hidden = false;
    if (slide.id !== renderedSlideId) {
      renderedSlideId = slide.id;
      pendingOptionId = null;
      editingVote = false;
      if (!reducedMotion) {
        els.poll.classList.remove("question-transition");
        void els.poll.offsetWidth;
        els.poll.classList.add("question-transition");
      }
    }
    els.question.textContent = slide.question;
    applyQuestionStyle(els.question, slide.style);
    els.body.replaceChildren();
    els.message.textContent = "";

    const imgWrap = $("audience-image-wrap");
    const imgEl = $("audience-image");
    if (slide.image_url && imgWrap && imgEl) {
      imgEl.src = slide.image_url;
      imgWrap.style.display = "block";
    } else if (imgWrap) {
      imgWrap.style.display = "none";
    }

    if (slide.type === "poll" || slide.type === "quiz" || slide.type === "truefalse") renderOptions(slide);
    else if (slide.type === "scale") renderScale(slide);
    else if (slide.type === "ranking") renderRanking(slide);
    else if (slide.type === "points100") renderPoints100(slide);
    else if (slide.type === "qa") renderQA(slide);
    else if (slide.type === "content") renderContent(slide);
    else if (slide.type === "pin") renderPin(slide);
    else renderText(slide);
    updateMessageFeedback();
  }

  const ORD = ["th", "st", "nd", "rd"];
  function ordinal(n) { const v = n % 100; return n + (ORD[(v - 20) % 10] || ORD[v] || ORD[0]); }
  function renderFinal() {
    const strip = $("ended-stats-strip");
    if (!strip) return;
    const hasQuiz = Boolean(state && state.has_quiz);
    strip.hidden = !hasQuiz;
    if (!hasQuiz) return;
    const m = mine();
    const rank = $("ended-rank");
    if (rank) {
      rank.hidden = !m.rank;
      if (m.rank) rank.textContent = m.rank === 1 ? "🏆 You won! 1st of " + m.players : "You finished " + ordinal(m.rank) + " of " + m.players;
    }
    const pod = $("ended-podium");
    if (pod) {
      pod.replaceChildren();
      (state.podium || []).forEach((p, i) => {
        const li = document.createElement("li");
        li.className = "podium-" + (i + 1);
        const place = document.createElement("span"); place.className = "place"; place.textContent = ["🥇", "🥈", "🥉"][i] || String(i + 1);
        const name = document.createElement("span"); name.className = "name"; name.textContent = p.name;
        const pts = document.createElement("span"); pts.className = "points"; pts.textContent = p.points + " pts";
        li.append(place, name, pts);
        pod.appendChild(li);
      });
      pod.hidden = !(state.podium || []).length;
    }
  }

  function updateMessageFeedback() {
    const message = els.message.textContent.trim();
    if (message === lastRenderedMessage) return;
    lastRenderedMessage = message;
    els.message.classList.remove("message-arrive", "is-success", "is-error");
    if (!message) return;
    if (message.startsWith("✓")) els.message.classList.add("is-success");
    if (message.startsWith("✕")) els.message.classList.add("is-error");
    if (!reducedMotion) els.message.classList.add("message-arrive");
  }

  function ordinalRank(n) { return n === 1 ? "1st" : n === 2 ? "2nd" : n === 3 ? "3rd" : n + "th"; }
  function renderBoard(slide) {
    const board = slide.leaderboard;
    if (!board || !board.length) return;
    const m = mine();
    const wrap = document.createElement("section");
    wrap.className = "audience-board";
    wrap.setAttribute("aria-label", "Leaderboard");
    const h = document.createElement("h2");
    h.textContent = "Leaderboard";
    wrap.appendChild(h);
    if (m.rank) {
      const you = document.createElement("p");
      you.className = "audience-board-you";
      let text = "You are " + ordinalRank(m.rank) + " of " + m.players;
      if (m.rank_delta > 0) text += " · ▲ " + m.rank_delta + " place" + (m.rank_delta === 1 ? "" : "s");
      else if (m.rank_delta < 0) text += " · ▼ " + Math.abs(m.rank_delta);
      you.textContent = text;
      wrap.appendChild(you);
    }
    const list = document.createElement("ol");
    list.className = "leaderboard";
    board.slice(0, 5).forEach((row) => {
      const li = document.createElement("li");
      li.className = row.rank <= 3 ? "podium-" + row.rank : "";
      const place = document.createElement("span"); place.className = "place"; place.textContent = row.rank <= 3 ? ["🥇", "🥈", "🥉"][row.rank - 1] : String(row.rank);
      const name = document.createElement("span"); name.className = "name"; name.textContent = row.name;
      const mv = document.createElement("span"); mv.className = "lb-delta";
      if (row.delta > 0) { mv.textContent = "▲" + row.delta; mv.classList.add("is-up"); }
      else if (row.delta < 0) { mv.textContent = "▼" + Math.abs(row.delta); mv.classList.add("is-down"); }
      const pts = document.createElement("span"); pts.className = "points"; pts.textContent = row.points + " pts";
      li.append(place, name, mv, pts);
      list.appendChild(li);
    });
    wrap.appendChild(list);
    els.body.appendChild(wrap);
  }

  function renderOptions(slide) {
    const m = mine();
    const revealed = slide.correct_option_id != null;
    const locked = !slide.voting_open || (slide.type === "quiz" && revealed);

    // Mentimeter-style confirmation screen after submitting (until revealed or slide changes)
    if (m.vote !== null && !revealed && !editingVote) {
      const card = document.createElement("div");
      card.className = "audience-submitted-card";

      const ring = document.createElement("div");
      ring.className = "submitted-check-ring";
      ring.setAttribute("aria-hidden", "true");
      ring.textContent = "✓";

      const heading = document.createElement("h2");
      heading.className = "submitted-title";
      heading.textContent = "Thanks for your response";

      const sub = document.createElement("p");
      sub.className = "submitted-sub muted";
      sub.textContent = slide.voting_open
        ? "Waiting for the presenter to continue."
        : "Voting is closed. Waiting for the presenter to continue.";

      card.append(ring, heading, sub);

      if (slide.type === "poll" && slide.voting_open) {
        const changeBtn = document.createElement("button");
        changeBtn.type = "button";
        changeBtn.className = "btn secondary small submitted-change-btn";
        changeBtn.textContent = "Change response";
        changeBtn.onclick = () => {
          editingVote = true;
          pendingOptionId = m.vote;
          render();
        };
        card.appendChild(changeBtn);
      }

      els.body.appendChild(card);
      els.message.textContent = "";
      return;
    }

    const activeSelection = pendingOptionId !== null ? pendingOptionId : m.vote;
    const wrap = document.createElement("div");
    wrap.className = "options";
    let submitBtn = null;

    slide.options.forEach((option) => {
      const btn = document.createElement("button");
      btn.type = "button";
      let cls = "option-btn";
      if (option.id === activeSelection) cls += " chosen";
      if (revealed && option.id === slide.correct_option_id) cls += " correct";
      if (revealed && option.id === m.vote && option.id !== slide.correct_option_id) cls += " wrong";
      btn.className = cls;

      const textSpan = document.createElement("span");
      textSpan.className = "option-text";
      textSpan.textContent = option.text;
      btn.appendChild(textSpan);

      if (revealed && option.id === slide.correct_option_id) {
        const label = document.createElement("span");
        label.className = "option-result-label";
        label.textContent = "✓ Correct answer";
        btn.appendChild(label);
      } else if (revealed && option.id === m.vote) {
        const label = document.createElement("span");
        label.className = "option-result-label";
        label.textContent = "✕ Your answer";
        btn.appendChild(label);
      } else if (!revealed) {
        const radio = document.createElement("span");
        radio.className = "option-radio";
        radio.setAttribute("aria-hidden", "true");
        btn.appendChild(radio);
      }

      btn.disabled = locked;
      btn.onclick = () => {
        if (locked) return;
        pendingOptionId = option.id;
        wrap.querySelectorAll(".option-btn").forEach((b) => b.classList.remove("chosen"));
        btn.classList.add("chosen");
        if (submitBtn) submitBtn.disabled = false;
      };
      wrap.appendChild(btn);
    });
    els.body.appendChild(wrap);

    if (!locked) {
      submitBtn = document.createElement("button");
      submitBtn.type = "button";
      submitBtn.className = "btn audience-submit-btn";
      submitBtn.textContent = "Submit";
      submitBtn.disabled = activeSelection === null;
      submitBtn.onclick = () => {
        if (pendingOptionId === null && m.vote === null) return;
        const chosenId = pendingOptionId !== null ? pendingOptionId : m.vote;
        submitBtn.disabled = true;
        submitBtn.textContent = "Submitting…";
        answer(slide, { option_id: chosenId, allow_change: true });
      };
      els.body.appendChild(submitBtn);
    }

    if (revealed) {
      if (slide.explanation) {
        const ex = document.createElement("p");
        ex.className = "explain-box";
        ex.textContent = "💡 " + slide.explanation;
        els.body.appendChild(ex);
      }
      if (slide.type === "quiz") renderBoard(slide);
    }
    if (revealed) {
      if (m.vote === null) els.message.textContent = "Time's up! No answer from you.";
      else if (m.vote === slide.correct_option_id) {
        els.message.textContent = slide.type === "quiz"
          ? "✓ Correct! +" + m.points + " points earned · " + m.total_points + " total"
          : "✓ Correct answer!";
      } else {
        els.message.textContent = slide.type === "quiz"
          ? "✕ Incorrect answer · " + m.total_points + " total points"
          : "✕ Incorrect answer";
      }
    } else if (!slide.voting_open) {
      els.message.textContent = "Voting is closed for this question.";
    } else {
      els.message.textContent = notice;
    }
  }

  function renderScale(slide) {
    const m = mine();
    const locked = !slide.voting_open;
    const row = document.createElement("div");
    row.className = "scale-row";
    for (let v = slide.scale.min; v <= slide.scale.max; v++) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "scale-btn" + (v === m.vote ? " chosen" : "");
      btn.textContent = v;
      btn.disabled = locked;
      btn.onclick = () => {
        if (!locked) answer(slide, { value: v, allow_change: true });
      };
      row.appendChild(btn);
    }
    els.body.appendChild(row);
    if (slide.scale.min_label || slide.scale.max_label) {
      const labels = document.createElement("div");
      labels.className = "scale-labels";
      const a = document.createElement("span");
      a.textContent = slide.scale.min_label;
      const b = document.createElement("span");
      b.textContent = slide.scale.max_label;
      labels.append(a, b);
      els.body.appendChild(labels);
    }
    if (m.vote !== null) {
      els.message.textContent = slide.voting_open
        ? "✓ Score recorded (" + m.vote + "). Tap any number to change."
        : "Voting is closed for this question.";
    } else if (!slide.voting_open) {
      els.message.textContent = "Voting is closed for this question.";
    } else {
      els.message.textContent = notice;
    }
  }

  function renderRanking(slide) {
    const m = mine();
    const locked = !slide.voting_open;

    // Use participant's existing ranking or slide options order
    if (!rankingOrder || rankingOrder.slideId !== slide.id) {
      if (Array.isArray(m.vote) && m.vote.length) {
        rankingOrder = {
          slideId: slide.id,
          items: m.vote.map((id) => slide.options.find((o) => o.id === Number(id))).filter(Boolean)
        };
      } else {
        rankingOrder = {
          slideId: slide.id,
          items: slide.options.slice()
        };
      }
    }

    const wrap = document.createElement("div");
    wrap.className = "ranking-builder-wrap";

    const hint = document.createElement("p");
    hint.className = "ranking-hint muted small-text";
    hint.textContent = "Use ▲ and ▼ to prioritize items from 1st (highest) to last:";
    wrap.appendChild(hint);

    const list = document.createElement("div");
    list.className = "ranking-list";

    rankingOrder.items.forEach((item, index) => {
      const row = document.createElement("div");
      row.className = "ranking-item-row";

      const pos = document.createElement("span");
      pos.className = "ranking-pos-badge";
      pos.textContent = "#" + (index + 1);

      const title = document.createElement("span");
      title.className = "ranking-item-text";
      title.textContent = item.text;

      const btnGroup = document.createElement("div");
      btnGroup.className = "ranking-btn-group";

      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "icon-button";
      upBtn.textContent = "▲";
      upBtn.disabled = locked || index === 0;
      upBtn.onclick = () => {
        const temp = rankingOrder.items[index - 1];
        rankingOrder.items[index - 1] = rankingOrder.items[index];
        rankingOrder.items[index] = temp;
        renderRanking(slide);
      };

      const downBtn = document.createElement("button");
      downBtn.type = "button";
      downBtn.className = "icon-button";
      downBtn.textContent = "▼";
      downBtn.disabled = locked || index === rankingOrder.items.length - 1;
      downBtn.onclick = () => {
        const temp = rankingOrder.items[index + 1];
        rankingOrder.items[index + 1] = rankingOrder.items[index];
        rankingOrder.items[index] = temp;
        renderRanking(slide);
      };

      btnGroup.append(upBtn, downBtn);
      row.append(pos, title, btnGroup);
      list.appendChild(row);
    });
    wrap.appendChild(list);

    const submitBtn = document.createElement("button");
    submitBtn.type = "button";
    submitBtn.className = "btn full-width";
    submitBtn.style.marginTop = "16px";
    submitBtn.textContent = m.vote !== null ? "Update Ranking" : "Submit Ranking";
    submitBtn.disabled = locked;
    submitBtn.onclick = () => {
      const ids = rankingOrder.items.map((it) => it.id);
      answer(slide, { ranking: ids });
    };
    wrap.appendChild(submitBtn);

    els.body.replaceChildren(wrap);

    if (m.vote !== null) {
      els.message.textContent = slide.voting_open
        ? "✓ Ranking saved! You can adjust and resubmit anytime."
        : "Voting is closed for this question.";
    } else if (!slide.voting_open) {
      els.message.textContent = "Voting is closed for this question.";
    } else {
      els.message.textContent = notice;
    }
  }

  let allocDraft = null;
  function renderPoints100(slide) {
    const m = mine();
    const locked = !slide.voting_open;
    if (!allocDraft || allocDraft.slideId !== slide.id) {
      const saved = (m.vote && typeof m.vote === "object" && !Array.isArray(m.vote)) ? m.vote : {};
      allocDraft = { slideId: slide.id, values: {} };
      slide.options.forEach((o) => { allocDraft.values[o.id] = Number(saved[o.id] || 0); });
    }
    const total = () => Object.values(allocDraft.values).reduce((a, b) => a + b, 0);
    const wrap = document.createElement("div");
    wrap.className = "alloc-wrap";
    const hint = document.createElement("p");
    hint.className = "muted small-text";
    hint.textContent = "Spread exactly 100 points across the options. Give more points to what matters most.";
    wrap.appendChild(hint);
    const remaining = document.createElement("p");
    remaining.className = "alloc-remaining";
    wrap.appendChild(remaining);
    const submit = document.createElement("button");
    submit.type = "button";
    submit.className = "btn full-width";
    const refresh = () => {
      const left = 100 - total();
      remaining.textContent = left === 0 ? "✓ 100 of 100 points used" : (left > 0 ? left + " points left to give" : Math.abs(left) + " points over the limit");
      remaining.classList.toggle("is-ok", left === 0);
      remaining.classList.toggle("is-bad", left < 0);
      submit.disabled = locked || left !== 0;
    };
    slide.options.forEach((o) => {
      const row = document.createElement("div");
      row.className = "alloc-row";
      const label = document.createElement("label");
      label.textContent = o.text;
      const num = document.createElement("input");
      num.type = "number"; num.min = "0"; num.max = "100"; num.inputMode = "numeric";
      num.value = allocDraft.values[o.id]; num.disabled = locked;
      num.setAttribute("aria-label", "Points for " + o.text);
      const range = document.createElement("input");
      range.type = "range"; range.min = "0"; range.max = "100"; range.value = allocDraft.values[o.id]; range.disabled = locked;
      range.setAttribute("aria-hidden", "true"); range.tabIndex = -1;
      const set = (v) => {
        v = Math.max(0, Math.min(100, parseInt(v, 10) || 0));
        allocDraft.values[o.id] = v; num.value = v; range.value = v; refresh();
      };
      num.addEventListener("input", () => set(num.value));
      range.addEventListener("input", () => set(range.value));
      row.append(label, range, num);
      wrap.appendChild(row);
    });
    submit.textContent = m.vote ? "Update my points" : "Submit my points";
    submit.onclick = () => answer(slide, { allocation: allocDraft.values });
    wrap.appendChild(submit);
    refresh();
    els.body.replaceChildren(wrap);
    if (m.vote && typeof m.vote === "object") {
      els.message.textContent = slide.voting_open ? "✓ Points saved! You can adjust and resubmit anytime." : "Voting is closed for this question.";
    } else if (!slide.voting_open) {
      els.message.textContent = "Voting is closed for this question.";
    } else {
      els.message.textContent = notice;
    }
  }

  function renderQA(slide) {
    const m = mine();
    const locked = !slide.voting_open;
    const wrap = document.createElement("div");
    wrap.className = "audience-qa-wrap";

    // Question input box
    const full = (m.count || 0) >= slide.max_entries;
    const formBox = document.createElement("div");
    formBox.className = "audience-qa-form";

    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = 280;
    input.placeholder = full ? "Question limit reached" : "Ask a question to the presenter…";
    input.disabled = locked || full;

    const sendBtn = document.createElement("button");
    sendBtn.type = "button";
    sendBtn.className = "btn small";
    sendBtn.textContent = "Ask";
    sendBtn.disabled = locked || full;

    function submitQuestion() {
      const txt = input.value.trim();
      if (!txt) return;
      input.value = "";
      answer(slide, { text: txt });
    }
    sendBtn.onclick = submitQuestion;
    input.onkeydown = (e) => { if (e.key === "Enter") submitQuestion(); };

    formBox.append(input, sendBtn);
    wrap.appendChild(formBox);

    // List of existing questions
    const qList = (slide.results && slide.results.questions) || [];
    const questionsContainer = document.createElement("div");
    questionsContainer.className = "audience-qa-list";

    if (qList.length) {
      qList.forEach((q) => {
        const card = document.createElement("div");
        card.className = "audience-qa-item" + (q.answered ? " is-answered" : "");

        const textSpan = document.createElement("span");
        textSpan.className = "audience-qa-text";
        textSpan.textContent = q.text;

        const upBtn = document.createElement("button");
        upBtn.type = "button";
        const hasUpvoted = (m.upvoted_qa || []).includes(q.id);
        upBtn.className = "audience-upvote-btn" + (hasUpvoted ? " chosen" : "");
        upBtn.textContent = "▲ " + q.upvotes;
        upBtn.title = hasUpvoted ? "Remove upvote" : "Upvote question";
        upBtn.disabled = locked;
        upBtn.onclick = () => {
          answer(slide, { qa_action: "upvote", question_id: q.id });
        };

        card.append(textSpan, upBtn);
        questionsContainer.appendChild(card);
      });
    } else {
      const emptyNote = document.createElement("p");
      emptyNote.className = "muted small-text";
      emptyNote.style.textAlign = "center";
      emptyNote.textContent = "No questions submitted yet. Be the first to ask!";
      questionsContainer.appendChild(emptyNote);
    }
    wrap.appendChild(questionsContainer);

    els.body.replaceChildren(wrap);
    els.message.textContent = notice || ((m.count || 0) + " of " + slide.max_entries + " questions asked");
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

  function renderContent(slide) {
    const wrap = document.createElement("div");
    wrap.className = "audience-content-card";

    const bullets = slide.bullets || (slide.options && slide.options.map((o) => o.text)) || [];
    if (bullets.length) {
      const ul = document.createElement("ul");
      ul.className = "content-bullets-list";
      bullets.forEach((b) => {
        const li = document.createElement("li");
        li.textContent = b;
        ul.appendChild(li);
      });
      wrap.appendChild(ul);
    } else if (!["heading", "image"].includes((slide.style || {}).variant)) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "Informational presentation slide.";
      wrap.appendChild(p);
    }
    els.body.replaceChildren(wrap);
    els.message.textContent = "Please direct your attention to the presenter screen.";
  }

  function renderText(slide) {
    const m = mine();
    const full = m.count >= slide.max_entries;
    const locked = full || !slide.voting_open;
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = slide.type === "wordcloud" ? 60 : 200;
    input.placeholder = slide.type === "wordcloud" ? "Type a word or short phrase" : "Type your answer";
    input.value = draft;
    input.disabled = locked;
    input.oninput = () => { draft = input.value; };
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn";
    btn.textContent = "Send";
    btn.disabled = locked;
    function submit() {
      const text = input.value.trim();
      if (!text) return;
      draft = "";
      input.value = "";
      answer(slide, { text: text });
    }
    btn.onclick = submit;
    input.onkeydown = (e) => { if (e.key === "Enter") submit(); };
    const row = document.createElement("div");
    row.className = "text-row";
    row.append(input, btn);
    els.body.appendChild(row);

    if (!slide.voting_open) els.message.textContent = "Voting is closed for this question.";
    else if (notice) els.message.textContent = notice;
    else els.message.textContent = m.count + " of " + slide.max_entries + " sent";
    if (!locked) input.focus();
  }

  function renderPin(slide) {
    const wrap = document.createElement("div");
    wrap.className = "audience-pin-container";
    wrap.style.position = "relative";
    wrap.style.display = "block";
    wrap.style.cursor = "crosshair";
    wrap.style.userSelect = "none";
    wrap.style.touchAction = "none";

    const img = document.createElement("img");
    img.src = slide.image_url;
    img.alt = "Pin on image target";
    img.style.width = "100%";
    img.style.borderRadius = "12px";
    img.style.display = "block";
    img.style.pointerEvents = "none";
    wrap.appendChild(img);

    const marker = document.createElement("div");
    marker.className = "audience-pin-marker";
    marker.style.position = "absolute";
    marker.style.transform = "translate(-50%, -50%)";
    marker.style.display = "none";
    marker.innerHTML = "📍";
    marker.style.fontSize = "26px";
    marker.style.pointerEvents = "none";
    wrap.appendChild(marker);

    wrap.onpointerdown = (e) => {
      if (!slide.voting_open) return;
      const rect = wrap.getBoundingClientRect();
      const x = Math.round(((e.clientX - rect.left) / rect.width) * 1000) / 10;
      const y = Math.round(((e.clientY - rect.top) / rect.height) * 1000) / 10;
      marker.style.left = x + "%";
      marker.style.top = y + "%";
      marker.style.display = "block";
      answer(slide, { coords: { x: x, y: y }, change: true });
      notice = "✓ Pin placed! Tap elsewhere to move it.";
      els.message.textContent = notice;
    };

    els.body.replaceChildren(wrap);
    if (!slide.voting_open) els.message.textContent = "Voting is closed for this question.";
    else els.message.textContent = notice || "Tap anywhere on the image to place your pin.";
  }

  // ------------------------------------------------------------ nickname
  function saveName(name) { send({ type: "set_nickname", nickname: name }); }
  $("name-save").onclick = () => saveName(els.nameInput.value.trim() || "Guest");
  $("name-skip").onclick = () => saveName("Guest");
  els.nameInput.onkeydown = (e) => { if (e.key === "Enter") saveName(els.nameInput.value.trim() || "Guest"); };

  // ----------------------------------------------------------- websocket
  let heartbeatTimer = null;
  let reconnectTimer = null;

  function connect() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(proto + "://" + location.host + "/ws/p/" + code + "/");

    ws.onopen = () => {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      heartbeatTimer = setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping" }));
        }
      }, 20000);
      els.connection.classList.remove("is-offline");
      els.connection.textContent = "CONNECTED";
    };

    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "pong") return;
      if (msg.type === "state") {
        state = msg;
        notice = "";
        draft = "";
        render();
      } else if (msg.type === "answered" && state && state.slide && state.slide.id === msg.slide_id) {
        state.mine = msg.mine;
        editingVote = false;
        pendingOptionId = null;
        render();
      } else if (msg.type === "nickname" && state) {
        state.mine = Object.assign({}, state.mine, { nickname: msg.nickname });
        render();
      } else if (msg.type === "timer") {
        handleTimerMessage(msg);
      } else if (msg.type === "toggle_leaderboard") {
        if (msg.visible && state && state.slide) {
          state.slide.leaderboard = msg.leaderboard;
          render();
        }
      } else if (msg.type === "ended") {
        state = Object.assign({}, state, { ended: true });
        render();
      } else if (msg.type === "error") {
        notice = ERRORS[msg.code] || ERRORS.bad_request;
        render();
      }
      // "results" messages are for the presenter screen; the audience ignores them.
    };

    ws.onclose = () => {
      if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null; }
      els.status.hidden = false;
      els.status.classList.add("is-reconnecting");
      els.status.textContent = "Reconnecting…";
      els.connection.classList.add("is-offline");
      els.connection.textContent = "RECONNECTING";
      if (!reconnectTimer) {
        reconnectTimer = setTimeout(() => { reconnectTimer = null; connect(); }, 1500);
      }
    };
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (!ws || ws.readyState === WebSocket.CLOSED)) {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      connect();
    }
  });
  window.addEventListener("online", () => {
    if (!ws || ws.readyState === WebSocket.CLOSED) {
      if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
      connect();
    }
  });

  connect();

  // Floating Emoji Live Reactions Toolbar
  document.querySelectorAll(".reaction-tap-btn").forEach((btn) => {
    btn.onclick = () => {
      const emoji = btn.dataset.emoji;
      send({ type: "reaction", emoji: emoji });
      btn.style.transform = "scale(1.3)";
      setTimeout(() => { btn.style.transform = ""; }, 180);
    };
  });
})();
