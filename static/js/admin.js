/* Store admin (loaded on every admin page by templates/admin/base_site.html).
   - A form with data-confirm="question" asks the question before it is sent (the one-click
     steps on the order page: "Mark as shipped?", "Mark delivered?", ...).
   - A form with data-submit-once is sent once: a second tap while the page loads is ignored,
     so a double tap can't post the same step or refund twice. The server checks as well
     (orders/workflow.py); this only saves a confusing error message.
   Without JavaScript the forms still work, without the questions. */
(function () {
  "use strict";

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) {
      return;
    }
    var question = form.getAttribute("data-confirm");
    if (question && !window.confirm(question)) {
      event.preventDefault();
      return;
    }
    if (form.hasAttribute("data-submit-once")) {
      if (form.getAttribute("data-sent") === "1") {
        event.preventDefault();
        return;
      }
      form.setAttribute("data-sent", "1");
      form.classList.add("is-sending");
    }
  });

  // A page that is a new step (the refund confirmation) puts focus on its heading, so screen
  // readers announce it and keyboard users start there.
  document.addEventListener("DOMContentLoaded", function () {
    var heading = document.querySelector("[data-autofocus]");
    if (heading) {
      heading.focus();
    }
  });

  // Back/forward cache: a page shown again from history can be used again.
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) {
      return;
    }
    document.querySelectorAll("form[data-sent]").forEach(function (form) {
      form.removeAttribute("data-sent");
      form.classList.remove("is-sending");
    });
  });
})();

// Site configuration > Look and feel: choosing a style fills in its colours, fonts, corners,
// light/dark and animation (core/admin.py puts each style's values on the select). The owner can
// change any of them afterwards; nothing is saved until the form is.
(function () {
  "use strict";

  var select = document.querySelector("select[data-theme-presets]");
  if (!select) {
    return;
  }
  var presets = JSON.parse(select.getAttribute("data-theme-presets"));
  select.addEventListener("change", function () {
    var values = presets[select.value];
    if (!values) {
      return;
    }
    Object.keys(values).forEach(function (name) {
      var field = select.form.elements[name];
      if (field) {
        field.value = values[name];
        field.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
  });
})();
