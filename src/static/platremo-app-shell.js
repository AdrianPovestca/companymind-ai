/*
 * PlatRemo Application Shell
 * Hover rail + scroll-away sidebar + unified navigation/theme behavior.
 * This layer only normalizes presentation; application actions remain in the page scripts.
 */
(() => {
  "use strict";

  const ICONS = {
    dashboard: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="4" width="6" height="6" rx="1"></rect><rect x="14" y="4" width="6" height="6" rx="1"></rect><rect x="4" y="14" width="6" height="6" rx="1"></rect><rect x="14" y="14" width="6" height="6" rx="1"></rect></svg>',
    history: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16"></path><path d="M4 12h16"></path><path d="M4 17h10"></path><path d="M17 16v4"></path><path d="M15 18h4"></path></svg>',
    campaigns: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 5h14v14H5z"></path><path d="M8 9h8"></path><path d="M8 13h5"></path></svg>',
    review: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="8"></circle><path d="m8.7 12 2.2 2.2 4.5-4.5"></path></svg>',
    agent: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="5" width="16" height="14" rx="2"></rect><path d="M8 10h8"></path><path d="M8 14h5"></path></svg>',
    notifications: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 9a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9"></path><path d="M10 21h4"></path></svg>',
    settings: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"></circle><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1-1.5 1.5-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5v.2h-2.1v-.2a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1-1.5-1.5.1-.1A1.7 1.7 0 0 0 9 15a1.7 1.7 0 0 0-1.5-1H7.3v-2.1h.2a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1 1.5-1.5.1.1a1.7 1.7 0 0 0 1.9.3 1.7 1.7 0 0 0 1-1.5v-.2h2.1v.2a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1 1.5 1.5-.1.1a1.7 1.7 0 0 0-.3 1.9 1.7 1.7 0 0 0 1.5 1h.2V14h-.2a1.7 1.7 0 0 0-1.5 1Z"></path></svg>',
    accounts: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="3"></circle><path d="M5 20c.8-3.2 3.1-5 7-5s6.2 1.8 7 5"></path></svg>'
  };

  const routeMeta = (href) => {
    const path = (href || "").split("?")[0].replace(/\/+$/, "") || "/";
    const map = {
      "/": ["dashboard", "Overview"],
      "/dashboard": ["dashboard", "Overview"],
      "/history": ["history", "History"],
      "/campaigns": ["campaigns", "Campaigns"],
      "/review": ["review", "Human Review"],
      "/email-agent": ["agent", "Email Agent"],
      "/email_agent": ["agent", "Email Agent"],
      "/notifications": ["notifications", "Notifications"],
      "/settings": ["settings", "Settings"],
      "/accounts": ["accounts", "Accounts"]
    };
    return map[path] || null;
  };

  const normalizeNavigation = (sidebar) => {
    sidebar.querySelectorAll("a.nav-item, a.nav-link").forEach((link) => {
      const meta = routeMeta(link.getAttribute("href"));
      const icon = link.querySelector(":scope > .nav-icon") || (() => {
        const el = document.createElement("span");
        el.className = "nav-icon";
        link.insertBefore(el, link.firstChild);
        return el;
      })();

      if (meta) {
        icon.innerHTML = ICONS[meta[0]];
        link.setAttribute("aria-label", meta[1]);
        link.setAttribute("title", meta[1]);
      }

      // Some legacy pages used a direct text node after the icon. Wrap it so
      // the rail can hide the label without hiding the icon.
      Array.from(link.childNodes).forEach((node) => {
        if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) {
          const label = document.createElement("span");
          label.className = "nav-text";
          label.textContent = node.textContent.trim();
          node.replaceWith(label);
        }
      });

      link.querySelectorAll(":scope > span:not(.nav-icon):not(.nav-badge):not(.nav-text)").forEach((span) => {
        span.classList.add("nav-text");
      });
    });
  };

  // Adds a consistent class to status pills so every page styles them alike.
  const normalizeStatuses = () => {
    document.querySelectorAll(".status, .status-pill, .badge[data-status]").forEach((el) => {
      const value = (el.dataset.status || el.textContent || "").trim().toLowerCase().replace(/\s+/g, "-");
      if (value) el.classList.add("status-" + value);
    });
  };

  const applyTheme = (dark) => {
    document.documentElement.classList.toggle("dark", dark);
    document.body.classList.toggle("dark", dark);
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
    try { localStorage.setItem("platremo-theme", dark ? "dark" : "light"); } catch (_) {}

    const toggle = document.getElementById("themeToggle");
    if (toggle) {
      toggle.setAttribute("aria-pressed", dark ? "true" : "false");
      toggle.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
      toggle.setAttribute("title", dark ? "Switch to light mode" : "Switch to dark mode");
    }
  };

  const init = () => {
    const app = document.querySelector(".app, .container#app");
    const sidebar = app?.querySelector(":scope > .sidebar");
    if (!app || !sidebar) return;

    app.classList.add("platremo-shell");

    sidebar.querySelectorAll(".sidebar-toggle, .campaign-sidebar-toggle, .collapse-button").forEach((el) => el.remove());
    app.classList.remove("collapsed");
    sidebar.classList.remove("collapsed");

    normalizeNavigation(sidebar);
    normalizeStatuses();

    // One theme controller for every page. Capture phase prevents legacy page
    // handlers from toggling the theme a second time.
    const themeToggles = [
      document.getElementById("themeToggle"),
      document.getElementById("themeBtn")
    ].filter(Boolean);
    let savedTheme = null;
    try { savedTheme = localStorage.getItem("platremo-theme"); } catch (_) {}
    applyTheme(savedTheme === "dark");
    themeToggles.forEach((toggle) => {
      if (toggle.dataset.platremoThemeBound) return;
      toggle.dataset.platremoThemeBound = "1";
      toggle.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopImmediatePropagation();
        applyTheme(!document.body.classList.contains("dark"));
      }, true);
    });

    const scrollTarget =
      app.querySelector(":scope > .main") ||
      app.querySelector(":scope > .main-content") ||
      document.scrollingElement;

    let lastScrollTop = scrollTarget === document.scrollingElement ? window.scrollY : scrollTarget.scrollTop;
    let ticking = false;

    const getScrollTop = () => scrollTarget === document.scrollingElement ? window.scrollY : scrollTarget.scrollTop;
    const setHidden = (hidden) => sidebar.classList.toggle("is-scroll-hidden", hidden);

    const handleScroll = () => {
      const current = getScrollTop();
      const delta = current - lastScrollTop;
      if (current <= 8) setHidden(false);
      else if (delta > 4) setHidden(true);
      else if (delta < -4) setHidden(false);
      lastScrollTop = current;
      ticking = false;
    };

    const onScroll = () => {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(handleScroll);
    };

    if (scrollTarget === document.scrollingElement) window.addEventListener("scroll", onScroll, { passive: true });
    else scrollTarget.addEventListener("scroll", onScroll, { passive: true });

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

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();
