(function () {
  const reducedMotion = window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  document.body.classList.add("page-ready");

  document.querySelectorAll("[data-motion-video]").forEach((video) => {
    if (reducedMotion) {
      video.pause();
      video.removeAttribute("autoplay");
    }
  });

  const autoRevealSelector = [
    ".home-hero-copy",
    ".home-hero-visual",
    ".home-metrics > div",
    ".home-section-heading",
    ".home-format-card",
    ".home-remote-copy",
    ".remote-benefits > div",
    ".how-step",
    ".create-form-card",
    ".create-next-steps > li",
    ".editor-overview > div",
    ".editor-sidebar > *",
    ".report-slide-card",
    ".profile-layout > *",
    ".security-form-card",
    ".use-case-grid > article",
    ".templates-grid > .template-card",
    ".platform-metric-card",
    ".session-run-card",
    ".profile-card",
    ".security-card",
    ".report-kpi-grid > .kpi-card",
    ".auth-compact-card",
    ".auth-story",
    ".auth-panel-column",
    ".audience-card",
    ".remote-wrap > *",
  ].join(",");
  document.querySelectorAll(autoRevealSelector).forEach((item) => {
    if (!item.hasAttribute("data-motion")) item.dataset.motion = "rise";
  });

  const items = Array.from(document.querySelectorAll("[data-motion]"));
  if (reducedMotion || !("IntersectionObserver" in window)) {
    items.forEach((item) => item.classList.add("is-visible"));
  } else {
    document.body.classList.add("motion-enabled");
    const revealObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.12, rootMargin: "0px 0px -20px 0px" });

    items.forEach((item, index) => {
      item.style.setProperty("--motion-index", Math.min(index % 5, 4));
      revealObserver.observe(item);
    });
  }

  const topbar = document.querySelector(".topbar");
  if (topbar) {
    let scrollQueued = false;
    const updateTopbar = () => {
      const scrolled = window.scrollY > 12;
      topbar.classList.toggle("is-scrolled", scrolled);
      scrollQueued = false;
    };
    window.addEventListener("scroll", () => {
      if (!scrollQueued) {
        scrollQueued = true;
        window.requestAnimationFrame(updateTopbar);
      }
    }, { passive: true });
    updateTopbar();
  }

  const mobileNavToggle = document.querySelector(".mobile-nav-toggle");
  const mobileDrawer = document.getElementById("mobile-sidebar-drawer");
  const mobileBackdrop = document.getElementById("mobile-drawer-backdrop");
  const mobileDrawerClose = document.getElementById("mobile-drawer-close");
  const homeNav = document.getElementById("home-primary-nav");

  if (mobileNavToggle) {
    const setMobileDrawerOpen = (open) => {
      mobileNavToggle.setAttribute("aria-expanded", String(open));
      mobileNavToggle.setAttribute("aria-label", open ? "Close navigation menu" : "Open navigation menu");

      if (mobileDrawer && mobileBackdrop) {
        if (open) {
          mobileBackdrop.removeAttribute("hidden");
          mobileDrawer.removeAttribute("hidden");
          // Trigger reflow for CSS transition
          void mobileDrawer.offsetWidth;
          mobileBackdrop.classList.add("is-open");
          mobileDrawer.classList.add("is-open");
          document.body.style.overflow = "hidden";
        } else {
          mobileBackdrop.classList.remove("is-open");
          mobileDrawer.classList.remove("is-open");
          document.body.style.overflow = "";
          setTimeout(() => {
            if (!mobileDrawer.classList.contains("is-open")) {
              mobileBackdrop.setAttribute("hidden", "");
              mobileDrawer.setAttribute("hidden", "");
            }
          }, 290);
        }
      } else if (homeNav) {
        homeNav.classList.toggle("is-open", open);
      }
    };

    mobileNavToggle.addEventListener("click", () => {
      const isOpen = mobileNavToggle.getAttribute("aria-expanded") === "true";
      setMobileDrawerOpen(!isOpen);
    });

    if (mobileDrawerClose) {
      mobileDrawerClose.addEventListener("click", () => setMobileDrawerOpen(false));
    }

    if (mobileBackdrop) {
      mobileBackdrop.addEventListener("click", () => setMobileDrawerOpen(false));
    }

    if (mobileDrawer) {
      mobileDrawer.querySelectorAll("a").forEach((link) => {
        link.addEventListener("click", () => setMobileDrawerOpen(false));
      });
    }

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && mobileNavToggle.getAttribute("aria-expanded") === "true") {
        setMobileDrawerOpen(false);
        mobileNavToggle.focus();
      }
    });

    window.addEventListener("resize", () => {
      if (window.matchMedia("(min-width: 801px)").matches && mobileNavToggle.getAttribute("aria-expanded") === "true") {
        setMobileDrawerOpen(false);
      }
    }, { passive: true });
  }

  const countTargets = document.querySelectorAll("[data-countup]");
  const animateCount = (element) => {
    const target = Number(element.dataset.countup);
    if (reducedMotion || !Number.isSafeInteger(target) || target <= 0) return;

    const finalText = element.textContent;
    const duration = 560;
    const startedAt = performance.now();
    const tick = (now) => {
      const progress = Math.min((now - startedAt) / duration, 1);
      element.textContent = String(Math.round(target * (1 - Math.pow(1 - progress, 3))));
      if (progress < 1) {
        window.requestAnimationFrame(tick);
      } else {
        element.textContent = finalText;
      }
    };
    window.requestAnimationFrame(tick);
  };
  if (!reducedMotion && "IntersectionObserver" in window) {
    const countObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          animateCount(entry.target);
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.35 });
    countTargets.forEach((element) => countObserver.observe(element));
  }

  const closeTokens = new WeakMap();
  window.openAnimatedModal = (modal) => {
    if (!modal) return;
    closeTokens.set(modal, (closeTokens.get(modal) || 0) + 1);
    modal.classList.remove("is-closing");
    modal.inert = false;
    modal.removeAttribute("aria-hidden");
    modal.hidden = false;
  };
  window.closeAnimatedModal = (modal) => {
    if (!modal || modal.hidden || modal.classList.contains("is-closing")) return;
    const token = (closeTokens.get(modal) || 0) + 1;
    closeTokens.set(modal, token);
    modal.inert = true;
    modal.setAttribute("aria-hidden", "true");
    modal.classList.add("is-closing");
    const finish = () => {
      if (closeTokens.get(modal) !== token || !modal.classList.contains("is-closing")) return;
      modal.hidden = true;
      modal.classList.remove("is-closing");
      modal.inert = false;
      modal.removeAttribute("aria-hidden");
    };
    modal.addEventListener("animationend", (event) => {
      if (event.target === modal) finish();
    }, { once: true });
    window.setTimeout(finish, 220);
  };

  const detailCloseTokens = new WeakMap();
  document.querySelectorAll("details").forEach((detail) => {
    detail.addEventListener("toggle", () => {
      if (detail.open) {
        if (detail.classList.contains("is-closing")) return;
        detailCloseTokens.set(detail, (detailCloseTokens.get(detail) || 0) + 1);
        detail.classList.remove("is-closing");
        return;
      }
      if (detail.dataset.motionCloseDone === "true") {
        delete detail.dataset.motionCloseDone;
        return;
      }
      if (reducedMotion) return;
      if (detail.classList.contains("is-closing")) {
        detailCloseTokens.set(detail, (detailCloseTokens.get(detail) || 0) + 1);
        detail.classList.remove("is-closing");
        detail.open = true;
        return;
      }

      const token = (detailCloseTokens.get(detail) || 0) + 1;
      detailCloseTokens.set(detail, token);
      detail.open = true;
      detail.classList.add("is-closing");
      window.setTimeout(() => {
        if (detailCloseTokens.get(detail) !== token || !detail.classList.contains("is-closing")) return;
        detail.classList.remove("is-closing");
        detail.dataset.motionCloseDone = "true";
        detail.open = false;
      }, 160);
    });
  });

  document.querySelectorAll("form").forEach((form) => {
    form.addEventListener("submit", () => {
      const submit = form.querySelector('button[type="submit"], input[type="submit"]');
      if (submit && !submit.disabled) submit.setAttribute("aria-busy", "true");
    });
  });

  const rotatingWords = document.querySelector("[data-rotating-words]");
  if (!rotatingWords || reducedMotion) return;
  const word = rotatingWords.querySelector(".hero-rotating-word");
  const words = (rotatingWords.dataset.rotatingWords || "").split("|").filter(Boolean);
  if (!word || words.length < 2) return;

  let wordIndex = 0;
  let wordIsVisible = false;
  let wordTimer = null;
  let wordObserver = null;
  const rotateWord = () => {
    if (document.hidden) return;
    rotatingWords.classList.remove("is-entering");
    rotatingWords.classList.add("is-leaving");
    window.setTimeout(() => {
      wordIndex = (wordIndex + 1) % words.length;
      word.textContent = words[wordIndex];
      rotatingWords.classList.remove("is-leaving");
      rotatingWords.classList.add("is-entering");
      window.setTimeout(() => rotatingWords.classList.remove("is-entering"), 520);
    }, 180);
  };
  const startWordRotation = () => {
    if (!wordTimer && !document.hidden) wordTimer = window.setInterval(rotateWord, 3200);
  };
  const stopWordRotation = () => {
    if (wordTimer) window.clearInterval(wordTimer);
    wordTimer = null;
  };
  if ("IntersectionObserver" in window) {
    wordObserver = new IntersectionObserver((entries) => {
      wordIsVisible = entries[0].isIntersecting;
      if (wordIsVisible) startWordRotation();
      else stopWordRotation();
    });
    wordObserver.observe(rotatingWords);
  } else {
    startWordRotation();
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopWordRotation();
    else if (!wordObserver || wordIsVisible) startWordRotation();
  });
})();
