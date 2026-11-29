/* App shell: collapsible sidebar (hamburger drawer) for tablet and mobile. */
(function () {
  "use strict";
  var toggle = document.getElementById("sidebar-toggle");
  var sidebar = document.getElementById("app-sidebar");
  var backdrop = document.getElementById("sidebar-backdrop");
  var closeBtn = document.getElementById("sidebar-close");
  if (!toggle || !sidebar) return;

  var open = false;
  var lastFocus = null;

  function setOpen(next) {
    open = next;
    document.body.classList.toggle("sidebar-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "Close navigation menu" : "Open navigation menu");
    if (backdrop) backdrop.hidden = !open;
    if (open) {
      lastFocus = document.activeElement;
      var first = sidebar.querySelector("a, button");
      if (first) first.focus({ preventScroll: true });
    } else if (lastFocus && lastFocus.focus) {
      lastFocus.focus({ preventScroll: true });
    }
  }

  toggle.addEventListener("click", function () { setOpen(!open); });
  if (closeBtn) closeBtn.addEventListener("click", function () { setOpen(false); });
  if (backdrop) backdrop.addEventListener("click", function () { setOpen(false); });
  sidebar.addEventListener("click", function (e) {
    if (open && e.target.closest("a")) setOpen(false);
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && open) setOpen(false);
    // keep keyboard focus inside the open drawer
    if (e.key === "Tab" && open) {
      var items = sidebar.querySelectorAll("a[href], button:not([disabled])");
      if (!items.length) return;
      var first = items[0], last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  });
  // leaving mobile width closes the drawer so the desktop layout is never stuck open
  window.matchMedia("(min-width: 981px)").addEventListener("change", function (m) { if (m.matches && open) setOpen(false); });
})();
