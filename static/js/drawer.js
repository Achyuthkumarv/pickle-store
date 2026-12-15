// The cart drawer: a modal <dialog> (templates/base.html) filled from /cart/drawer/.
// - The header and tab bar cart links open it instead of the cart page (a modified click, such
//   as Ctrl+click, still opens the page; so does the link on the cart page itself).
// - Add-to-cart forms (data-add-to-cart) and the drawer's own quantity and remove forms
//   (data-drawer-form) post in the background with "X-Cart-Drawer: 1"; cart/views.py then
//   answers with the drawer's HTML instead of a redirect. "Buy now" posts normally.
// - showModal() keeps the keyboard inside the drawer and Escape closes it; focus goes back to
//   whatever opened it. Without JavaScript, or without <dialog>, every link and form works as a
//   plain page.
(function () {
  "use strict";

  var drawer = document.querySelector("[data-drawer]");
  if (!drawer || typeof drawer.showModal !== "function" || !window.fetch) {
    return;
  }
  var body = drawer.querySelector("[data-drawer-body]");
  var url = drawer.getAttribute("data-drawer-url");
  var root = document.documentElement;
  var reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var opener = null;
  var HEADERS = { "X-Cart-Drawer": "1" };
  var SKELETON =
    '<div class="drawer-skeleton" aria-hidden="true"><span class="skeleton"></span><span class="skeleton"></span><span class="skeleton"></span></div><p class="visually-hidden" role="status">Loading your cart</p>';

  function slideTime() {
    return root.getAttribute("data-motion") === "off" || reduce.matches ? 0 : 320;
  }

  function announce(text) {
    var status = document.getElementById("announce-status");
    if (status && text) {
      status.textContent = "";
      window.setTimeout(function () {
        status.textContent = text;
      }, 50);
    }
  }

  function setCount(count) {
    document.querySelectorAll("#cart-count, [data-cart-count]").forEach(function (badge) {
      var changed = badge.textContent !== String(count);
      badge.textContent = count > 99 ? "99+" : String(count);
      badge.hidden = !count;
      if (changed && count) {
        badge.classList.remove("bump");
        void badge.offsetWidth; // restart the animation
        badge.classList.add("bump");
      }
    });
    document
      .querySelectorAll(".cart-link > .visually-hidden, .tabbar-cart > .visually-hidden")
      .forEach(function (said) {
        said.textContent = count ? ", " + count + " item" + (count === 1 ? "" : "s") : ", empty";
      });
  }

  function render(html) {
    body.innerHTML = html;
    var state = body.querySelector("[data-cart-state]");
    if (state) {
      setCount(parseInt(state.getAttribute("data-count"), 10) || 0);
    }
  }

  function open(trigger) {
    opener = trigger || document.activeElement;
    if (!drawer.open) {
      drawer.showModal();
      window.requestAnimationFrame(function () {
        drawer.classList.add("is-open");
      });
    }
  }

  function close() {
    drawer.classList.remove("is-open");
    window.setTimeout(function () {
      if (drawer.open) {
        drawer.close();
      }
    }, slideTime());
  }

  drawer.addEventListener("close", function () {
    drawer.classList.remove("is-open");
    if (opener && document.contains(opener)) {
      opener.focus();
    }
  });
  // Escape: slide out instead of vanishing.
  drawer.addEventListener("cancel", function (event) {
    event.preventDefault();
    close();
  });
  // A click on the dimmed page beside the panel lands on the <dialog> itself.
  drawer.addEventListener("click", function (event) {
    if (event.target === drawer) {
      close();
    }
  });
  drawer.querySelector("[data-drawer-close]").addEventListener("click", close);

  function load() {
    return window
      .fetch(url, { credentials: "same-origin", headers: HEADERS })
      .then(function (response) {
        if (!response.ok) {
          throw new Error(response.status);
        }
        return response.text();
      })
      .then(render);
  }

  // Cart links in the header, the tab bar and "View cart" in a toast.
  document.addEventListener("click", function (event) {
    var link = event.target.closest(".cart-link, [data-cart-trigger], .toast .message-link");
    if (
      !link ||
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      link.pathname === window.location.pathname
    ) {
      return;
    }
    event.preventDefault();
    body.innerHTML = SKELETON;
    open(link);
    load().catch(function () {
      window.location.href = link.href;
    });
  });

  // The button that was pressed, shown as a tick for a moment (motion layer: .is-added).
  function confirmAdded(button) {
    if (!button || button.classList.contains("is-added")) {
      return;
    }
    var label = button.innerHTML;
    var width = button.offsetWidth;
    button.style.minWidth = width + "px";
    button.classList.add("is-added");
    button.innerHTML =
      '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg><span>Added</span>';
    window.setTimeout(function () {
      button.innerHTML = label;
      button.classList.remove("is-added");
      button.style.minWidth = "";
    }, 1600);
  }

  // Which button of a drawer form had focus, to put it back after the drawer is redrawn.
  function focusAfter(action, index) {
    var form = body.querySelector('form[action="' + action + '"]');
    var buttons = form ? form.querySelectorAll("button") : [];
    var target = buttons[index] || buttons[0];
    if (target && !target.disabled) {
      target.focus();
    } else {
      drawer.querySelector("[data-drawer-close]").focus();
    }
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    var submitter = event.submitter;
    var adding = form.matches("[data-add-to-cart]");
    if (!adding && !form.matches("[data-drawer-form]")) {
      return;
    }
    if (submitter && submitter.name === "buy_now") {
      return;
    }
    event.preventDefault();
    if (form.getAttribute("data-busy")) {
      return;
    }
    form.setAttribute("data-busy", "1");
    var data = new FormData(form);
    if (submitter && submitter.name) {
      data.append(submitter.name, submitter.value);
    }
    var index = submitter ? Array.prototype.indexOf.call(form.querySelectorAll("button"), submitter) : 0;
    var action = form.getAttribute("action");
    window
      .fetch(form.action, { method: "POST", body: data, credentials: "same-origin", headers: HEADERS })
      .then(function (response) {
        return response.text().then(function (html) {
          return { ok: response.ok, status: response.status, html: html };
        });
      })
      .then(function (result) {
        if (result.status >= 500 || result.status === 403) {
          throw new Error(result.status);
        }
        var holder = document.createElement("div");
        holder.innerHTML = result.html;
        var notice = holder.querySelector("[data-notice]");
        var text = notice ? notice.textContent.trim() : "";
        if (!result.ok && !drawer.open) {
          window.Store.toast(text || "Sorry, that didn't work. Please try again.", "error");
          announce(text);
          return;
        }
        render(result.html);
        announce(text);
        if (adding) {
          confirmAdded(submitter || form.querySelector('[type="submit"]'));
          open(submitter || form.querySelector('[type="submit"]'));
        } else {
          focusAfter(action, index);
        }
      })
      .catch(function () {
        // Fall back to the ordinary post (and its page) when the background one fails. submit()
        // sends no button, so the pressed one's value goes in a hidden field.
        if (submitter && submitter.name) {
          var field = document.createElement("input");
          field.type = "hidden";
          field.name = submitter.name;
          field.value = submitter.value;
          form.appendChild(field);
        }
        HTMLFormElement.prototype.submit.call(form);
      })
      .then(function () {
        form.removeAttribute("data-busy");
      });
  });
})();
