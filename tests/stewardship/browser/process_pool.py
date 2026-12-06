"""Reuse expensive browser startup without sharing scenario contexts."""

from contextlib import contextmanager

# Firefox build 1572 (Playwright 1.65.x) crashes the page ("Page crashed")
# when ARIA element reflection, such as ariaLabelledByElements, is read both
# by the page and by Playwright: an axe scan followed by get_by_label() or a
# named get_by_role() is enough (microsoft/playwright#43967 and #44135,
# Mozilla bug 2090055). Neither product's scripts read these properties, and
# axe falls back to the aria-* attributes without them, so every Firefox
# context hides them from the page; Playwright's own isolated world still
# sees them. Test browsers only; nothing Stewardship serves changes. Remove
# this (and Sync's copy in tests/sync/browser/conftest.py) once the
# Playwright pin ships Firefox build 1575 or later, expected in 1.66 (#2473).
HIDE_ARIA_ELEMENT_REFLECTION = """
for (const name of Object.getOwnPropertyNames(Element.prototype)) {
  if (/^aria[A-Za-z]*Elements?$/.test(name)) delete Element.prototype[name];
}
"""


def hide_aria_element_reflection(browser):
    """Make every context ``browser`` opens hide ARIA element reflection.

    Wraps ``new_context`` on the cached Firefox browser, the one way the
    browser tests make contexts (see HIDE_ARIA_ELEMENT_REFLECTION).
    """
    new_context = browser.new_context

    def hiding_context(*args, **kwargs):
        """A new context whose pages cannot read ARIA element reflection."""
        context = new_context(*args, **kwargs)
        context.add_init_script(HIDE_ARIA_ELEMENT_REFLECTION)
        return context

    browser.new_context = hiding_context
    return browser


class BrowserProcesses:
    """Cache Chromium/Firefox only; preserve the known WebKit process workaround."""

    def __init__(self, factory):
        """Import/start Playwright only after the browser opt-in fixture admits it."""
        self.factory = factory
        self.runner = None
        self.browsers = {}

    def close(self):
        """Release cached processes before a fresh WebKit driver or session exit."""
        errors = []
        for browser in self.browsers.values():
            try:
                browser.close()
            except Exception as error:
                errors.append(error)
        self.browsers.clear()
        if self.runner is not None:
            try:
                self.runner.stop()
            except Exception as error:
                errors.append(error)
            finally:
                self.runner = None
        if errors:
            raise ExceptionGroup("Browser test resource cleanup failed", errors)

    @contextmanager
    def acquire(self, engine):
        """A test may reuse a process, never another test's cookies/routes/clock."""
        if engine not in {"chromium", "firefox", "webkit"}:
            raise ValueError("Unsupported test browser")
        if engine == "webkit":
            # Keep both driver and browser fresh for the documented 64th-case
            # navigation hang. Do not nest sync Playwright event loops.
            self.close()
            with self.factory() as runner:
                browser = runner.webkit.launch()
                try:
                    yield browser
                finally:
                    browser.close()
            return
        if self.runner is None:
            self.runner = self.factory().start()
        if engine not in self.browsers:
            browser = getattr(self.runner, engine).launch()
            if engine == "firefox":
                hide_aria_element_reflection(browser)
            self.browsers[engine] = browser
        browser = self.browsers[engine]
        try:
            yield browser
        finally:
            # Contexts are per scenario. A forgotten close must fail rather than
            # leave state available to later scenarios in this cached process.
            leaked = list(browser.contexts)
            for context in leaked:
                context.close()
            if leaked:
                raise AssertionError("Browser scenario leaked an isolated context")
