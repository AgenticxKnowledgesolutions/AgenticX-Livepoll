(function () {
  const hero = document.getElementById("home-hero");
  if (!hero) return;

  const slides = Array.from(hero.querySelectorAll(".hero-slide"));
  const tabs = Array.from(hero.querySelectorAll(".hero-rail-button"));
  const video = hero.querySelector(".hero-video");
  const motionButton = document.getElementById("hero-motion-toggle");
  const tint = document.getElementById("hero-tint");
  const nav = document.querySelector(".home-page > .topbar");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let activeIndex = 0;
  let timer = null;
  let manuallyPaused = reducedMotion;
  let inViewport = true;
  let scrollFrame = null;
  let wipeTimer = null;

  function canAdvance() {
    return !manuallyPaused && inViewport && document.visibilityState === "visible" &&
      !hero.matches(":hover") &&
      (!hero.contains(document.activeElement) || document.activeElement === motionButton);
  }

  function stopTimer() {
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
  }

  function scheduleNext() {
    stopTimer();
    if (!canAdvance()) return;
    timer = window.setTimeout(() => {
      setSlide((activeIndex + 1) % slides.length, false);
    }, 5200);
  }

  function setSlide(nextIndex, moveFocus) {
    const index = (nextIndex + slides.length) % slides.length;
    if (index === activeIndex) {
      scheduleNext();
      return;
    }

    activeIndex = index;
    slides.forEach((slide, slideIndex) => {
      const active = slideIndex === index;
      slide.classList.toggle("is-active", active);
      slide.classList.remove("is-entering");
      slide.setAttribute("aria-hidden", String(!active));
      tabs[slideIndex].classList.toggle("is-active", active);
      tabs[slideIndex].setAttribute("aria-selected", String(active));
      tabs[slideIndex].tabIndex = active ? 0 : -1;
    });

    if (moveFocus) tabs[index].focus({ preventScroll: true });
    hero.dataset.slide = String(index);
    tint.dataset.slide = String(index);
    hero.classList.remove("is-wiping");
    slides[index].classList.remove("is-entering");
    void hero.offsetWidth;
    hero.classList.add("is-wiping");
    hero.classList.toggle("motion-paused", manuallyPaused);
    slides[index].classList.add("is-entering");
    if (wipeTimer !== null) window.clearTimeout(wipeTimer);
    wipeTimer = window.setTimeout(() => {
      hero.classList.remove("is-wiping");
      slides[index].classList.remove("is-entering");
      wipeTimer = null;
    }, 1300);
    scheduleNext();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => setSlide(index, true));
    tab.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowRight") {
        event.preventDefault();
        setSlide((index + 1) % slides.length, true);
      } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
        event.preventDefault();
        setSlide((index + slides.length - 1) % slides.length, true);
      } else if (event.key === "Home") {
        event.preventDefault();
        setSlide(0, true);
      } else if (event.key === "End") {
        event.preventDefault();
        setSlide(slides.length - 1, true);
      }
    });
  });

  hero.addEventListener("pointerenter", stopTimer);
  hero.addEventListener("pointerleave", scheduleNext);
  hero.addEventListener("focusin", stopTimer);
  hero.addEventListener("focusout", () => window.setTimeout(scheduleNext, 0));
  document.addEventListener("visibilitychange", scheduleNext);

  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver(([entry]) => {
      inViewport = entry.isIntersecting;
      scheduleNext();
    }, { threshold: 0.2 });
    observer.observe(hero);
  }

  motionButton.addEventListener("click", () => {
    manuallyPaused = !manuallyPaused;
    hero.classList.toggle("motion-paused", manuallyPaused);
    motionButton.setAttribute("aria-pressed", String(manuallyPaused));
    motionButton.querySelector("span:last-child").textContent = manuallyPaused ? "Play motion" : "Pause motion";
    motionButton.querySelector("span:first-child").textContent = manuallyPaused ? "▶" : "Ⅱ";
    if (video) {
      if (manuallyPaused) video.pause();
      else video.play().catch(() => {
        motionButton.title = "Video playback is unavailable; the slideshow can still continue.";
      });
    }
    scheduleNext();
  });

  if (reducedMotion) {
    hero.classList.add("motion-paused");
    motionButton.disabled = true;
    motionButton.setAttribute("aria-pressed", "true");
    motionButton.querySelector("span:last-child").textContent = "Motion reduced";
    if (video) video.pause();
  } else {
    hero.classList.remove("motion-paused");
    scheduleNext();
  }

  function updateScrollEffects() {
    scrollFrame = null;
    const scrollY = Math.max(0, window.scrollY);
    const viewportHeight = window.innerHeight || 1;
    const progress = Math.min(scrollY / (viewportHeight * 0.45), 1);
    hero.style.setProperty("--hero-lag", (scrollY * 0.22) + "px");
    hero.style.setProperty("--cloud-rise", (scrollY * -0.3) + "px");
    hero.style.setProperty("--rail-shift", (scrollY * 0.18) + "px");
    hero.style.setProperty("--cloud-scale", String(1 + progress * 0.18));
    hero.style.setProperty("--scroll-progress", String(progress));
    if (nav) nav.classList.toggle("is-scrolled", scrollY > viewportHeight * 0.3);
  }

  window.addEventListener("scroll", () => {
    if (scrollFrame === null) scrollFrame = window.requestAnimationFrame(updateScrollEffects);
  }, { passive: true });
  updateScrollEffects();
})();
