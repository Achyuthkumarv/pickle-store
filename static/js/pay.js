// The pay page (templates/orders/pay.html): Razorpay Standard Checkout.
// https://razorpay.com/docs/payments/payment-gateway/web-integration/standard/build-integration/
// The options come from the server (json_script); this file only adds the handler and
// modal.ondismiss, which are functions. On success the handler posts the three razorpay_* values
// to our verify endpoint, which checks the signature on the server; nothing is trusted here.
// Checkout opens once by itself when the page loads (unless the page shows an error message) and
// again from the Pay button. Without JavaScript the page shows a <noscript> note instead.
(function () {
  "use strict";

  var data = document.getElementById("rzp-options");
  var button = document.querySelector("[data-pay-button]");
  var buttonText = document.querySelector("[data-pay-button-text]");
  var form = document.querySelector("[data-verify-form]");
  var alertBox = document.querySelector("[data-pay-alert]");
  if (!data || !button || !form || !alertBox) {
    return;
  }

  // Coming back with the Back button (page cache): ask the server again, the order may be paid.
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      window.location.reload();
    }
  });

  // Show a message by the button and read it out (the alert region in base.html exists from the
  // start, so screen readers announce the change).
  function tell(text) {
    alertBox.textContent = text;
    alertBox.hidden = !text;
    var region = document.getElementById("announce-alert");
    if (region) {
      region.textContent = "";
      window.setTimeout(function () {
        region.textContent = text;
      }, 100);
    }
  }

  // Razorpay's descriptions don't always end with a full stop ("Payment failed").
  function sentence(text) {
    text = String(text || "").trim();
    return !text || /[.!?]$/.test(text) ? text : text + ".";
  }

  function setBusy(label) {
    button.disabled = true;
    button.setAttribute("aria-disabled", "true");
    buttonText.textContent = label;
  }

  var options = JSON.parse(data.textContent);
  if (typeof window.Razorpay !== "function") {
    tell("We couldn't load the payment window. Please check your internet connection and reload this page.");
    buttonText.textContent = "Reload page";
    button.addEventListener("click", function () {
      window.location.reload();
    });
    return;
  }

  var failure = "";
  var submitting = false;

  options.handler = function (response) {
    if (submitting) {
      return;
    }
    submitting = true;
    tell("");
    setBusy("Confirming your payment…");
    form.elements.razorpay_order_id.value = response.razorpay_order_id || "";
    form.elements.razorpay_payment_id.value = response.razorpay_payment_id || "";
    form.elements.razorpay_signature.value = response.razorpay_signature || "";
    form.submit();
  };
  options.modal = {
    ondismiss: function () {
      if (submitting) {
        return;
      }
      tell(failure ? failure + " You can try again." : "Payment not completed. You can try again.");
      button.focus();
    },
  };

  var checkout;
  try {
    checkout = new window.Razorpay(options);
  } catch (error) {
    tell("We couldn't open the payment window. Please reload this page and try again.");
    return;
  }
  // A declined or failed attempt: Checkout stays open for another try; the reason stays here too.
  checkout.on("payment.failed", function (response) {
    var description = sentence(response && response.error && response.error.description);
    failure = description && !/^payment failed\.$/i.test(description) ? "Payment failed: " + description : "Payment failed.";
    tell(failure + " You can try again.");
  });

  function open() {
    if (submitting) {
      return;
    }
    failure = "";
    tell("");
    checkout.open();
  }

  button.addEventListener("click", open);
  if (button.hasAttribute("data-auto-open")) {
    open();
  }
})();
