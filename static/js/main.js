// Mobile navigation toggle. Without JavaScript the menu is simply shown (see <noscript> in base.html).
(function () {
  "use strict";

  var toggle = document.querySelector(".nav-toggle");
  var nav = document.getElementById("site-nav");
  var account = document.querySelector("[data-account-menu]");
  if (!toggle || !nav) {
    return;
  }

  function setOpen(open) {
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    nav.classList.toggle("is-open", open);
    if (open && account) {
      account.open = false; // one panel under the header at a time
    }
  }

  toggle.addEventListener("click", function () {
    setOpen(toggle.getAttribute("aria-expanded") !== "true");
  });

  if (account) {
    account.addEventListener("toggle", function () {
      if (account.open) {
        setOpen(false);
      }
    });
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
      setOpen(false);
      toggle.focus();
    }
  });

  // Reset the menu when the window grows to the desktop layout.
  var desktop = window.matchMedia("(min-width: 768px)");
  desktop.addEventListener("change", function (event) {
    if (event.matches) {
      setOpen(false);
    }
  });
})();

// The Shop menu's categories: hover shows them on wide screens (CSS); this button opens them for
// keyboards and touch, and in the phone menu. Escape, a click elsewhere or focus moving past
// closes them; after Escape the hover panel stays shut until the pointer leaves (WCAG 1.4.13).
(function () {
  "use strict";

  var toggle = document.querySelector("[data-submenu-toggle]");
  var menu = toggle && document.getElementById(toggle.getAttribute("aria-controls"));
  if (!menu) {
    return;
  }
  var item = toggle.parentNode;

  function setOpen(open) {
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    menu.classList.toggle("is-open", open);
  }

  toggle.addEventListener("click", function () {
    menu.classList.remove("is-dismissed");
    setOpen(toggle.getAttribute("aria-expanded") !== "true");
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape" || !item.contains(document.activeElement) && !item.matches(":hover")) {
      return;
    }
    if (toggle.getAttribute("aria-expanded") === "true") {
      toggle.focus();
    }
    setOpen(false);
    menu.classList.add("is-dismissed");
  });
  item.addEventListener("mouseleave", function () {
    menu.classList.remove("is-dismissed");
  });
  document.addEventListener("click", function (event) {
    if (!item.contains(event.target)) {
      setOpen(false);
    }
  });
  item.addEventListener("focusout", function (event) {
    if (event.relatedTarget && !item.contains(event.relatedTarget)) {
      setOpen(false);
    }
  });
})();

// Toasts: short notes after an action, stacked at the bottom of a phone screen or the top right
// of a wide one. Errors stay until closed; the rest close themselves after six seconds, but not
// while the pointer or the keyboard focus is on them. They are not live regions: the messages
// are read out through #announce-status / #announce-alert, once.
window.Store = window.Store || {};
(function () {
  "use strict";

  var stack = document.querySelector("[data-toasts]");
  window.Store.toast = function (text, level, link) {
    if (!stack) {
      return;
    }
    var toast = document.createElement("div");
    toast.className = "toast is-" + (level || "success");
    var body = document.createElement("p");
    body.textContent = text;
    if (link) {
      body.appendChild(link);
    }
    var close = document.createElement("button");
    close.type = "button";
    close.className = "icon-btn";
    close.innerHTML =
      '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg><span class="visually-hidden">Close this message</span>';
    toast.appendChild(body);
    toast.appendChild(close);
    stack.appendChild(toast);

    var timer = null;
    function dismiss() {
      if (toast.contains(document.activeElement)) {
        document.body.focus({ preventScroll: true });
      }
      toast.remove();
    }
    function schedule() {
      if (level !== "error") {
        timer = window.setTimeout(dismiss, 6000);
      }
    }
    function pause() {
      window.clearTimeout(timer);
    }
    close.addEventListener("click", dismiss);
    toast.addEventListener("mouseenter", pause);
    toast.addEventListener("focusin", pause);
    toast.addEventListener("mouseleave", schedule);
    toast.addEventListener("focusout", function (event) {
      if (!toast.contains(event.relatedTarget)) {
        schedule();
      }
    });
    schedule();
  };
})();

// Messages after a redirect (base.html). A message about one cart line or one product card is
// moved into that element, which the redirect scrolled to (#line-12, #product-7), so it is not
// left out of view at the top of the page. Then every message is read out: live regions only
// announce changes, so the text goes into the empty regions a moment after the page has loaded.
// Without JavaScript the messages simply stay at the top of the page.
(function () {
  "use strict";

  var region = document.querySelector("[data-messages]");
  if (!region) {
    return;
  }
  var polite = [];
  var urgent = [];

  region.querySelectorAll("li").forEach(function (item) {
    var id = item.getAttribute("data-target");
    var host = id ? document.getElementById(id) : null;
    var slot = host ? host.querySelector("[data-message-slot]") : null;
    if (slot) {
      slot.appendChild(item);
      slot.hidden = false;
    }
    var text = Array.prototype.map
      .call(item.children, function (part) {
        return part.textContent.trim();
      })
      .join(" ");
    (item.classList.contains("error") ? urgent : polite).push(text);
  });
  // The rest become toasts (window.Store.toast below); the list at the top goes.
  region.querySelectorAll("li").forEach(function (item) {
    var link = item.querySelector(".message-link");
    var level = ["error", "warning", "info"].filter(function (name) {
      return item.classList.contains(name);
    })[0];
    window.Store.toast(item.firstElementChild.textContent, level || "success", link);
    item.remove();
  });
  region.hidden = true;

  window.setTimeout(function () {
    var status = document.getElementById("announce-status");
    var alert = document.getElementById("announce-alert");
    if (status && polite.length) {
      status.textContent = polite.join(" ");
    }
    if (alert && urgent.length) {
      alert.textContent = urgent.join(" ");
    }
  }, 300);
})();

// The account menu in the header (a <details> element, so it works without JavaScript): closed
// again by Escape, by a click or tap anywhere else, and when the keyboard focus moves on past
// it (open, its panel would cover the next things focused on a phone: WCAG 2.4.11).
(function () {
  "use strict";

  var menu = document.querySelector("[data-account-menu]");
  if (!menu) {
    return;
  }
  var summary = menu.querySelector("summary");

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && menu.open) {
      menu.open = false;
      summary.focus();
    }
  });

  document.addEventListener("click", function (event) {
    if (menu.open && !menu.contains(event.target)) {
      menu.open = false;
    }
  });

  // relatedTarget is where the focus went; null when it left the page (another window), which
  // is no reason to close.
  menu.addEventListener("focusout", function (event) {
    if (menu.open && event.relatedTarget && !menu.contains(event.relatedTarget)) {
      menu.open = false;
    }
  });
})();

// Forms sent once (data-one-submit: log in, sign up, passwords, profile, addresses). A second
// press while the first is on its way does nothing, so a double tap can't send the form twice;
// the button looks unavailable meanwhile. Coming back with the Back button makes it ready
// again. Checkout does the same in orders.js.
(function () {
  "use strict";

  document.querySelectorAll("form[data-one-submit]").forEach(function (form) {
    var sending = false;

    function setBusy(busy) {
      form.querySelectorAll('button[type="submit"]').forEach(function (button) {
        if (busy) {
          button.setAttribute("aria-disabled", "true");
        } else {
          button.removeAttribute("aria-disabled");
        }
      });
    }

    form.addEventListener("submit", function (event) {
      if (sending) {
        event.preventDefault();
        return;
      }
      sending = true;
      setBusy(true);
    });

    window.addEventListener("pageshow", function () {
      sending = false;
      setBusy(false);
    });
  });
})();

// Error summaries (templates/includes/error_summary.html) on forms that came back with mistakes:
// the summary is focused once the page has loaded, scrolled clear of the sticky header by its
// scroll-margin-top, so keyboard and screen reader users start at the list of problems. Each of
// its links brings the field and its label into view, then puts the cursor in the field.
// Checkout has its own in orders.js, which first closes the order summary on phones.
(function () {
  "use strict";

  var summary = document.querySelector("[data-error-summary]");
  if (!summary) {
    return;
  }
  summary.scrollIntoView({ block: "start" });
  summary.focus({ preventScroll: true });
  summary.addEventListener("click", function (event) {
    var link = event.target.closest('a[href^="#"]');
    var field = link ? document.getElementById(link.getAttribute("href").slice(1)) : null;
    if (!field) {
      return;
    }
    event.preventDefault();
    (field.closest(".form-field, .form-check") || field).scrollIntoView({ block: "start" });
    field.focus({ preventScroll: true });
  });
})();
