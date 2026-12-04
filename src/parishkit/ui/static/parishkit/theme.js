/*
 * Marks the page as running JavaScript before first paint (#2436).
 *
 * Loaded with a plain <script src> in <head>, before the stylesheet. The
 * colour scheme itself needs no script: the server renders
 * <html data-theme="light|dark"> from the signed-in administrator's
 * Appearance preference (no attribute means "Match this device"), so the
 * first paint is already right on every computer.
 */
document.documentElement.classList.add("js");
