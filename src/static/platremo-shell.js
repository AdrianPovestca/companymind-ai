/* PlatRemo shell — behaviour shared by every page:
   page class, identity + account menu, workspace switch, sign out.
   (Theme lives in platremo-theme.js; the sidebar markup lives in _sidebar.html.) */
(function () {
  "use strict";

  var PAGES = {
    "/": "dashboard", "/dashboard": "dashboard", "/history": "history", "/campaigns": "campaigns",
    "/review": "review", "/email-agent": "email-agent", "/email_agent": "email-agent",
    "/notifications": "notifications", "/settings": "settings", "/accounts": "accounts"
  };

  function $(id) { return document.getElementById(id); }
  function csrf() {
    var m = document.cookie.match(/(?:^|; )platremo_csrf=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }
  function initials(name) {
    return String(name || "U").trim().split(/\s+/).slice(0, 2).map(function (p) { return p[0]; }).join("").toUpperCase() || "U";
  }

  function markPage() {
    var key = PAGES[location.pathname.replace(/\/+$/, "") || "/"];
    if (key) document.body.classList.add("page-" + key);
    window.addEventListener("pageshow", function () { document.body.classList.remove("page-leaving"); });
  }

  /* Old per-page theme buttons and sidebar toggles are retired:
     theme is chosen in Settings, the sidebar opens on hover. */
  function retireLegacyControls() {
    document.querySelectorAll("#themeToggle, #themeBtn, .history-theme-toggle, .theme-toggle, .sidebar-toggle, .campaign-sidebar-toggle, .collapse-button")
      .forEach(function (el) { el.hidden = true; el.setAttribute("aria-hidden", "true"); el.style.setProperty("display", "none", "important"); });
    document.querySelectorAll(".app, .container#app").forEach(function (a) { a.classList.remove("collapsed"); a.classList.add("platremo-shell"); });
  }

  function renderWorkspaces(data) {
    var list = $("workspaceList");
    if (!list) return;
    list.textContent = "";
    (data.workspaces || []).forEach(function (w) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "account-menu-link" + (Number(w.workspace_id) === Number(data.workspace.id) ? " current" : "");
      var name = document.createElement("span");
      name.textContent = w.workspace_name;
      var role = document.createElement("small");
      role.textContent = w.role;
      btn.appendChild(name); btn.appendChild(role);
      btn.addEventListener("click", function () {
        fetch("/api/auth/workspaces/" + encodeURIComponent(w.workspace_id) + "/switch", {
          method: "POST", headers: { "X-CSRF-Token": csrf() }
        }).then(function (r) { if (!r.ok) throw new Error(); location.reload(); })
          .catch(function () { /* stay on page; nothing changed */ });
      });
      list.appendChild(btn);
    });
  }

  function loadIdentity() {
    fetch("/api/auth/me", { credentials: "same-origin" })
      .then(function (r) {
        if (r.status === 401) { if (location.pathname !== "/login") location.href = "/login"; throw new Error("auth"); }
        return r.json();
      })
      .then(function (data) {
        if (!data || !data.user) return;
        if ($("profileName")) $("profileName").textContent = data.user.name;
        if ($("profileWorkspace")) $("profileWorkspace").textContent = data.workspace.name + " · " + data.workspace.role;
        if ($("profileAvatar")) $("profileAvatar").textContent = initials(data.user.name);
        if ($("menuUserName")) $("menuUserName").textContent = data.user.name;
        if ($("menuUserEmail")) $("menuUserEmail").textContent = data.user.email;
        renderWorkspaces(data);
        document.dispatchEvent(new CustomEvent("platremo:identity", { detail: data }));
      })
      .catch(function () {});
  }

  function wireAccountMenu() {
    var trigger = $("profileSwitcher"), menu = $("accountMenu");
    if (!trigger || !menu) return;
    function setOpen(open) {
      menu.classList.toggle("open", open);
      trigger.setAttribute("aria-expanded", String(open));
    }
    trigger.addEventListener("click", function () { setOpen(!menu.classList.contains("open")); });
    trigger.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setOpen(!menu.classList.contains("open")); } });
    document.addEventListener("click", function (e) { if (!menu.contains(e.target) && !trigger.contains(e.target)) setOpen(false); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") setOpen(false); });
    if ($("settingsLink")) $("settingsLink").addEventListener("click", function () { location.href = "/settings"; });
    if ($("logoutButton")) $("logoutButton").addEventListener("click", function () { location.href = "/logout"; });
  }

  function init() {
    markPage();
    retireLegacyControls();
    wireAccountMenu();
    loadIdentity();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();

/* ---------------------------------------------------------------------------
   Bottom "paper plane" moment: when you keep scrolling past the END of a page, the
   page lifts a little, a paper plane shows for about a second, then the page slides
   back by itself. Only at the bottom — nothing happens at the top.
   --------------------------------------------------------------------------- */
(function () {
  "use strict";
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  var LIFT = 88;          // px the page lifts
  var NEED = 50;          // wheel/touch distance past the end that counts as intent
  var UP_MS = 320, HOLD_MS = 1000, DOWN_MS = 420, COOLDOWN_MS = 700;
  var PLANE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 3 3 10.5l7 2.5 2.5 7L21 3Z"/><path d="m10 13 11-10"/></svg>';

  var busy = false, until = 0, accum = 0, accumTimer = null, touchY = null;
  var mainEl = null, gap = null, plane = null;

  function ensure() {
    if (!mainEl) mainEl = document.querySelector(".main, .main-content");
    if (!gap) {
      gap = document.createElement("div");
      gap.className = "px-pull-gap bottom";
      gap.setAttribute("aria-hidden", "true");
      plane = document.createElement("div");
      plane.className = "px-plane";
      plane.innerHTML = PLANE;
      gap.appendChild(plane);
      document.body.appendChild(gap);
    }
    return !!mainEl;
  }
  function setMain(prop, value) {
    if (value === null) mainEl.style.removeProperty(prop); else mainEl.style.setProperty(prop, value, "important");
  }
  function atBottom() {
    var de = document.documentElement;
    return (window.scrollY || de.scrollTop) + window.innerHeight >= Math.max(de.scrollHeight, document.body.scrollHeight) - 1;
  }
  function innerCanScroll(el, dy) {
    while (el && el !== document.body && el !== document.documentElement) {
      var st = getComputedStyle(el);
      if (/(auto|scroll)/.test(st.overflowY) && el.scrollHeight > el.clientHeight + 1) {
        if (dy > 0 && el.scrollTop + el.clientHeight < el.scrollHeight - 1) return true;
      }
      el = el.parentElement;
    }
    return false;
  }

  function run() {
    if (busy || Date.now() < until || !ensure()) return;
    busy = true;
    document.body.classList.add("px-pulling");
    var ease = "cubic-bezier(.2,.8,.2,1)";
    setMain("transition", "transform " + UP_MS + "ms " + ease);
    gap.style.transition = "height " + UP_MS + "ms " + ease;
    requestAnimationFrame(function () {
      setMain("transform", "translateY(" + (-LIFT) + "px)");
      gap.style.height = LIFT + "px";
    });
    setTimeout(function () { gap.classList.add("launch"); }, UP_MS - 60);
    setTimeout(function () {
      var back = "cubic-bezier(.4,0,.2,1)";
      setMain("transition", "transform " + DOWN_MS + "ms " + back);
      gap.style.transition = "height " + DOWN_MS + "ms " + back;
      setMain("transform", "translateY(0)");
      gap.style.height = "0px";
    }, UP_MS + HOLD_MS - 320);
    setTimeout(finish, UP_MS + HOLD_MS - 320 + DOWN_MS + 40);
  }
  function finish() {
    setMain("transition", null); setMain("transform", null);
    gap.style.transition = ""; gap.style.height = "0px"; gap.classList.remove("launch");
    document.body.classList.remove("px-pulling");
    busy = false; until = Date.now() + COOLDOWN_MS; accum = 0;
  }
  function intent(dy, target) {
    if (busy || Date.now() < until) return;
    if (dy <= 0 || !atBottom() || innerCanScroll(target, dy)) { accum = 0; return; }
    accum += dy;
    clearTimeout(accumTimer);
    accumTimer = setTimeout(function () { accum = 0; }, 220);
    if (accum >= NEED) { accum = 0; run(); }
  }

  window.addEventListener("wheel", function (e) { if (!e.ctrlKey) intent(e.deltaY, e.target); }, { passive: true });
  window.addEventListener("touchstart", function (e) { touchY = e.touches.length === 1 ? e.touches[0].clientY : null; }, { passive: true });
  window.addEventListener("touchmove", function (e) {
    if (touchY === null) return;
    var y = e.touches[0].clientY; intent((touchY - y) * 2, e.target); touchY = y;
  }, { passive: true });
  window.addEventListener("touchend", function () { touchY = null; }, { passive: true });
})();
