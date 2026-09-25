/*
 * PlatRemo Application Shell
 * No manual collapse control. The rail is always available at rest,
 * expands on pointer hover, and hides while the user scrolls down.
 */
(() => {
  "use strict";

  const init = () => {
    const app = document.querySelector(".app, .container#app");
    const sidebar = app?.querySelector(":scope > .sidebar");
    if (!app || !sidebar) return;

    app.classList.add("platremo-shell");

    // The old UI used manual collapse buttons. The new shell is hover-driven.
    sidebar.querySelectorAll(".sidebar-toggle, .campaign-sidebar-toggle").forEach((el) => el.remove());
    app.classList.remove("collapsed");
    sidebar.classList.remove("collapsed");

    const scrollTarget =
      app.querySelector(":scope > .main") ||
      app.querySelector(":scope > .main-content") ||
      document.scrollingElement;

    let lastScrollTop = scrollTarget === document.scrollingElement
      ? window.scrollY
      : scrollTarget.scrollTop;

    let ticking = false;
    let revealTimer = null;

    const getScrollTop = () =>
      scrollTarget === document.scrollingElement ? window.scrollY : scrollTarget.scrollTop;

    const setHidden = (hidden) => {
      sidebar.classList.toggle("is-scroll-hidden", hidden);
      if (!hidden) sidebar.classList.remove("is-scroll-hidden");
    };

    const handleScroll = () => {
      const current = getScrollTop();
      const delta = current - lastScrollTop;

      if (current <= 8) {
        setHidden(false);
      } else if (delta > 4) {
        // Scrolling down: remove the rail completely.
        setHidden(true);
      } else if (delta < -4) {
        // Scrolling up: restore the rail.
        setHidden(false);
      }

      lastScrollTop = current;
      ticking = false;
    };

    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(handleScroll);
    };

    const onPointerEnter = () => {
      clearTimeout(revealTimer);
      if (getScrollTop() <= 8) sidebar.classList.remove("is-scroll-hidden");
    };

    if (scrollTarget === document.scrollingElement) {
      window.addEventListener("scroll", onScroll, { passive: true });
    } else {
      scrollTarget.addEventListener("scroll", onScroll, { passive: true });
    }

    sidebar.addEventListener("pointerenter", onPointerEnter, { passive: true });

    // If an old page script restores a collapsed state, normalize it back.
    const observer = new MutationObserver(() => {
      if (app.classList.contains("collapsed")) app.classList.remove("collapsed");
      if (sidebar.classList.contains("collapsed")) sidebar.classList.remove("collapsed");
    });

    observer.observe(app, { attributes: true, attributeFilter: ["class"] });
    observer.observe(sidebar, { attributes: true, attributeFilter: ["class"] });

    window.PlatRemoShell = {
      hideSidebar: () => setHidden(true),
      showSidebar: () => setHidden(false),
      getScrollTop
    };
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
