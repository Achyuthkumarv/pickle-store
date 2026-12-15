// Motion that needs a script (the rest is CSS: the motion layer of static/css/main.css).
// <html data-motion> holds the store's level: "off", "subtle" (confirmations only) or "lively"
// (also reveals on scroll). prefers-reduced-motion always wins. Nothing here hides content: a
// page without this script, or before it runs, shows everything in place.
window.Store = window.Store || {};
(function () {
  "use strict";

  var root = document.documentElement;
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");

  function still() {
    return reduce.matches || root.getAttribute("data-motion") === "off";
  }

  // A price counting up (or down) to its new amount, "₹1,299" style, in 320ms.
  window.Store.countTo = function (element, text) {
    var to = parseFloat(text.replace(/[^0-9.]/g, ""));
    var from = parseFloat(element.textContent.replace(/[^0-9.]/g, ""));
    if (still() || isNaN(to) || isNaN(from) || from === to) {
      element.textContent = text;
      return;
    }
    var prefix = text.match(/^[^0-9]*/)[0];
    var decimals = (text.split(".")[1] || "").length;
    var format = { minimumFractionDigits: decimals, maximumFractionDigits: decimals };
    var start = null;
    element.setAttribute("data-target", text);
    function frame(now) {
      if (element.getAttribute("data-target") !== text) {
        return; // another change started
      }
      start = start === null ? now : start;
      var progress = Math.min((now - start) / 320, 1);
      var eased = 1 - Math.pow(1 - progress, 3);
      element.textContent =
        progress < 1 ? prefix + (from + (to - from) * eased).toLocaleString("en-IN", format) : text;
      if (progress < 1) {
        window.requestAnimationFrame(frame);
      }
    }
    window.requestAnimationFrame(frame);
  };

  // Lively: headings and cards that start below the fold rise 12px into place as they scroll
  // into view, cards in a row 40ms apart. Anything already on screen is left alone.
  if (root.getAttribute("data-motion") !== "lively" || still() || !("IntersectionObserver" in window)) {
    return;
  }
  var observer = new IntersectionObserver(
    function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-revealed");
          observer.unobserve(entry.target);
        }
      });
    },
    { rootMargin: "0px 0px -6% 0px" }
  );
  var row = 0;
  var rowTop = null;
  document.querySelectorAll("main .section-head, main .product-card, main [data-reveal]").forEach(function (element) {
    var top = element.getBoundingClientRect().top;
    if (top < window.innerHeight) {
      return;
    }
    row = top === rowTop ? row + 1 : 0;
    rowTop = top;
    element.style.setProperty("--stagger", Math.min(row, 5));
    element.classList.add("will-reveal");
    observer.observe(element);
  });
})();
