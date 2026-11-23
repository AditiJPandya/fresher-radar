/* Light/dark toggle. Loaded in <head> so a saved choice is applied before the page paints (no flash).
   No choice saved: the system setting decides (see style.css). Without JavaScript the toggle stays hidden. */
(function () {
  var KEY = "theme";
  var root = document.documentElement;

  function stored() {
    try {
      var v = localStorage.getItem(KEY);
      return v === "light" || v === "dark" ? v : null;
    } catch (e) {
      return null;  // storage blocked (private window, cleared site data): fall back to the system setting
    }
  }

  function systemDark() {
    return !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
  }

  function effective() {
    return root.getAttribute("data-theme") || (systemDark() ? "dark" : "light");
  }

  var saved = stored();
  if (saved) root.setAttribute("data-theme", saved);

  document.addEventListener("DOMContentLoaded", function () {
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;

    function paint() {
      var dark = effective() === "dark";
      btn.textContent = dark ? "☀" : "☾";  // sun when dark (switch to light), moon when light
      var label = dark ? "Switch to light mode" : "Switch to dark mode";
      btn.setAttribute("aria-label", label);
      btn.title = label;
    }

    btn.hidden = false;
    paint();
    btn.addEventListener("click", function () {
      var next = effective() === "dark" ? "light" : "dark";
      root.setAttribute("data-theme", next);
      try { localStorage.setItem(KEY, next); } catch (e) { /* not saved; applies for this page only */ }
      paint();
    });
  });
})();
