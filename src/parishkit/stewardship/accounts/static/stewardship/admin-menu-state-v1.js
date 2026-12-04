"use strict";

// The Admin sidebar's remembered scroll position (#620; admin-portal spec,
// "Menu groups"). admin-shell.html loads this file without defer right after
// the sidebar, so it runs once the menu is parsed but before the page content
// is, and the menu is in place before the first paint where the browser
// allows, rather than jumping after the page shows. The Admin portal requires
// JavaScript (#565), so there is no no-script fallback here. Storage can be
// unavailable (private windows, blocked site data); every access is guarded
// and the menu then just starts with the current page's entry in view.
(() => {
  const sidebar = document.getElementById("sidebar");
  if (!sidebar) return;

  // The Appearance radios at the sidebar's foot show the choice from the
  // first paint: admin-gate-v1.js, which ran in the head before they
  // existed, kept it as data-theme-choice, and checks them itself only once
  // the whole page is parsed.
  const chosen = document.documentElement.dataset.themeChoice;
  for (const radio of sidebar.querySelectorAll('input[name="pk-appearance"]')) {
    radio.checked = radio.value === chosen;
  }

  // On wide screens the sidebar is a sticky column of the window's height
  // that scrolls on its own (parishkit/shell.css). Following one of its
  // links saves, under one key in this tab's sessionStorage, the link's href
  // and its top edge on screen; the next page scrolls the menu so the same
  // link sits at the same height, so the entry just clicked stays under the
  // pointer. Matching the link's screen position, not the menu's scrollTop,
  // also holds when the menu's shape above the link changed (a count
  // appeared). The page content still starts at its top. The value is read
  // once and removed, and is used only on the page its link names, so a
  // page reached any other way (a reload, a new tab, a link from elsewhere,
  // a cancelled navigation) does not reuse a stale one. Below 60rem the
  // sidebar is the closed drawer: its scrollTop is set the same way, out of
  // sight, and the page itself is never scrolled.
  const SCROLL_KEY = "pk-admin-menu-scroll";
  // The value is removed before it is parsed, so a malformed one never
  // lingers, and the parse and the URL check stay inside the try, so a bad
  // value cannot stop this script before the click handler below attaches.
  let saved = null;
  try {
    const raw = window.sessionStorage.getItem(SCROLL_KEY);
    window.sessionStorage.removeItem(SCROLL_KEY);
    const value = JSON.parse(raw);
    if (
      value && typeof value.href === "string" && typeof value.top === "number" &&
      new URL(value.href, window.location.href).pathname === window.location.pathname
    ) {
      saved = value;
    }
  } catch (error) { /* Nothing saved without storage, or nothing usable. */ }
  if (saved) {
    // The clicked link, or the current page's entry if the page does not
    // list that exact href.
    const link =
      Array.from(sidebar.querySelectorAll("a[href]")).find(
        (node) => node.getAttribute("href") === saved.href
      ) || sidebar.querySelector("[aria-current]");
    if (link) sidebar.scrollTop += link.getBoundingClientRect().top - saved.top;
  }

  // The saved height cannot always be reached: nothing here can scroll the
  // menu past its end, so an entry near the end may land lower than it was.
  //
  // With nothing saved, or when the saved position cannot be reached (the
  // link would sit above the menu's visible top), bring the current page's
  // entry into view, but only if it is outside the visible part of the menu,
  // and only by scrolling the menu. This is scrollIntoView's "nearest" rule
  // written out, because scrollIntoView would also scroll the page on narrow
  // screens. The visible part ends at the window's bottom edge.
  const current = sidebar.querySelector("[aria-current]");
  if (current && current.getClientRects().length) {
    const view = sidebar.getBoundingClientRect();
    const box = current.getBoundingClientRect();
    const bottom = Math.min(view.bottom, window.innerHeight);
    if (box.top < view.top) sidebar.scrollTop -= view.top - box.top;
    else if (box.bottom > bottom) sidebar.scrollTop += box.bottom - bottom;
  }

  // Save on a plain activation of a menu link: a click, or Enter, which
  // clicks it too. A modified click opens another tab or window and leaves
  // this page in place, so it saves nothing. Unavailable entries have no
  // href and the Sign out button is a form, so neither saves.
  sidebar.addEventListener("click", (event) => {
    const link = event.target.closest("a[href]");
    if (
      !link || event.defaultPrevented || event.button !== 0 ||
      event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
    ) {
      return;
    }
    try {
      window.sessionStorage.setItem(SCROLL_KEY, JSON.stringify({
        href: link.getAttribute("href"),
        top: link.getBoundingClientRect().top,
      }));
    } catch (error) { /* The next page shows its own entry instead. */ }
  });
})();
