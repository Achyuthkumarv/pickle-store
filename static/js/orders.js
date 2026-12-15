// Checkout (templates/orders/checkout.html) and invoice (templates/orders/invoice.html) helpers.
// Without JavaScript both pages still work: the server's totals decide what an order costs, and
// the browser's own print command prints the invoice.

// Order summary: closed to a bar on phones, always open next to the form on wider screens (the
// bar itself is hidden there by the CSS). This runs first, so anything focused below is not
// pushed under the sticky header when the summary closes.
(function () {
  "use strict";

  var summary = document.querySelector("[data-checkout-summary]");
  if (!summary) {
    return;
  }
  var wide = window.matchMedia("(min-width: 900px)");
  function sync() {
    summary.open = wide.matches;
  }
  sync();
  wide.addEventListener("change", sync);
})();

// Saved addresses (signed-in customers, templates/orders/checkout.html). Choosing one copies its
// recipient's name, mobile number and address into the fields and folds the address fields
// away. "A new address" opens them and clears what a saved address filled in, the name and
// mobile number too, but never a value the customer has typed or changed. Typing over any of the
// copied details turns them into a new address, kept as typed. The server applies the same rule
// to address_id, so without JavaScript the chosen card decides and the fields simply stay open.
(function () {
  "use strict";

  var group = document.querySelector("[data-saved-addresses]");
  var source = document.getElementById("saved-addresses-data");
  if (!group || !source) {
    return;
  }
  var saved = JSON.parse(source.textContent);
  var form = group.closest("form");
  var block = form.querySelector("[data-new-address]");
  var newValue = group.getAttribute("data-new-value");
  var copied = ["full_name", "phone", "line1", "line2", "city", "state", "pincode"];
  // {field name: the value a saved address put there}. A field whose value has changed since
  // was edited by the customer and is left alone.
  var filled = {};
  var filling = false;

  function field(name) {
    return form.querySelector('[name="' + name + '"]');
  }

  function chosen() {
    return group.querySelector('input[name="address_id"]:checked');
  }

  function setFolded(folded) {
    if (block) {
      block.classList.toggle("is-collapsed", folded);
    }
  }

  function fillFrom(address) {
    filling = true;
    filled = {};
    copied.forEach(function (name) {
      var input = field(name);
      if (input) {
        input.value = address[name] || "";
        filled[name] = input.value;
      }
    });
    filling = false;
  }

  function clearFilled() {
    filling = true;
    copied.forEach(function (name) {
      var input = field(name);
      if (input && Object.prototype.hasOwnProperty.call(filled, name) && input.value === filled[name]) {
        input.value = "";
      }
    });
    filled = {};
    filling = false;
  }

  // On load the server has filled the fields from the chosen saved address (if one is chosen);
  // those values count as filled in, unless they differ (the customer's own, sent back).
  var first = chosen();
  if (first && saved[first.value]) {
    copied.forEach(function (name) {
      var input = field(name);
      if (input && input.value === (saved[first.value][name] || "")) {
        filled[name] = input.value;
      }
    });
  }

  group.addEventListener("change", function (event) {
    if (event.target.name !== "address_id") {
      return;
    }
    var address = saved[event.target.value];
    if (address) {
      fillFrom(address);
      setFolded(true);
    } else {
      clearFilled();
      setFolded(false);
    }
  });

  function editedByHand() {
    var radio = chosen();
    if (filling || !radio || !saved[radio.value]) {
      return;
    }
    var fresh = group.querySelector('input[name="address_id"][value="' + newValue + '"]');
    if (fresh) {
      fresh.checked = true;
      setFolded(false);
    }
  }

  copied.forEach(function (name) {
    var input = field(name);
    if (input) {
      input.addEventListener("input", editedByHand);
      input.addEventListener("change", editedByHand);
    }
  });
})();

// Payment cards: show the totals block and the button text that belong to the chosen method.
// Every amount is a server-formatted string in a data attribute; nothing is calculated here.
(function () {
  "use strict";

  var form = document.querySelector("[data-checkout-form]");
  if (!form) {
    return;
  }
  var button = form.querySelector("[data-checkout-button]");
  var buttonText = form.querySelector("[data-button-text]");
  var summaryTotal = document.querySelector("[data-summary-total]");
  var blocks = document.querySelectorAll("[data-totals-for]");
  var submitting = false;

  function showChosenMethod() {
    var checked = form.querySelector('input[name="payment_method"]:checked');
    if (!checked) {
      return;
    }
    blocks.forEach(function (block) {
      block.hidden = block.getAttribute("data-totals-for") !== checked.value;
    });
    var option = checked.closest("[data-pay-option]");
    if (option && !submitting) {
      if (buttonText) {
        buttonText.textContent = option.getAttribute("data-button");
      }
      if (summaryTotal) {
        summaryTotal.textContent = option.getAttribute("data-total");
      }
    }
  }

  form.querySelectorAll('input[name="payment_method"]').forEach(function (radio) {
    radio.addEventListener("change", showChosenMethod);
  });
  showChosenMethod();

  // One order per click: a second press while the first is on its way does nothing.
  form.addEventListener("submit", function (event) {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    if (button) {
      button.setAttribute("aria-disabled", "true");
    }
    if (buttonText) {
      buttonText.textContent = "Placing your order…";
    }
  });

  // Coming back with the Back button (page cache): ready again, with the choice the browser kept.
  window.addEventListener("pageshow", function () {
    submitting = false;
    if (button) {
      button.removeAttribute("aria-disabled");
    }
    showChosenMethod();
  });

  // A field's message goes once it is edited, so corrected fields stop looking wrong (the server
  // checks everything again on submit).
  function clearError(event) {
    var wrapper = event.target.closest(".has-error");
    if (!wrapper || !form.contains(wrapper)) {
      return;
    }
    wrapper.classList.remove("has-error");
    var messages = wrapper.querySelector(".field-errors");
    if (messages) {
      messages.remove();
    }
    event.target.removeAttribute("aria-invalid");
  }
  form.addEventListener("input", clearError);
  form.addEventListener("change", clearError);

  // After a failed submit: start at the error summary (it lists every problem), scrolled clear of
  // the sticky header by its scroll-margin-top. Its links bring the field and its label into
  // view, then put the cursor in it.
  var errors = form.querySelector("[data-form-errors]");
  if (!errors) {
    return;
  }
  errors.scrollIntoView({ block: "start" });
  errors.focus({ preventScroll: true });
  errors.addEventListener("click", function (event) {
    var link = event.target.closest('a[href^="#"]');
    var field = link ? document.getElementById(link.getAttribute("href").slice(1)) : null;
    if (!field) {
      return;
    }
    event.preventDefault();
    (field.closest(".form-field, .checkout-step") || field).scrollIntoView({ block: "start" });
    field.focus({ preventScroll: true });
  });
})();

// Invoice: a "Print or save as PDF" button (hidden until this script can make it work).
(function () {
  "use strict";

  document.querySelectorAll("[data-print]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      window.print();
    });
  });
})();
