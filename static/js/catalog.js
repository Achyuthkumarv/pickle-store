// Shop and product pages. Everything here is an enhancement: without JavaScript the filter and
// sort forms submit normally, gallery thumbnails open the full photo, every size shows its own
// price and the quantity box is a plain number input.
(function () {
  "use strict";

  // Sort menus submit as soon as another option is picked (the "Sort" button is for no-JS).
  document.querySelectorAll("select[data-autosubmit]").forEach(function (select) {
    select.addEventListener("change", function () {
      select.form.submit();
    });
  });

  // Leave empty fields out of shop URLs: /shop/?veg=1 rather than /shop/?q=&veg=1&spice=.
  document.querySelectorAll("form[data-skip-empty]").forEach(function (shopForm) {
    var skipped = [];
    shopForm.addEventListener("submit", function () {
      Array.prototype.forEach.call(shopForm.elements, function (field) {
        if (field.name && !field.value && !field.disabled) {
          field.disabled = true;
          skipped.push(field);
        }
      });
    });
    // A page restored by the Back button must not keep those fields disabled.
    window.addEventListener("pageshow", function () {
      skipped.forEach(function (field) {
        field.disabled = false;
      });
      skipped = [];
    });
  });

  // Filters: an open sidebar on wide screens, collapsed behind "Filters" on phones.
  // (An inline script in shop.html opens it before the first paint; this follows resizes.)
  var filters = document.querySelector("[data-filters]");
  if (filters) {
    var wide = window.matchMedia("(min-width: 900px)");
    wide.addEventListener("change", function (event) {
      filters.open = event.matches;
    });
  }

  // "Search" in the header and the phone tab bar links to /shop/#search: open the filters and
  // put the cursor in the search box.
  var search = document.getElementById("shop-q");
  if (search && window.location.hash === "#search") {
    if (filters) {
      filters.open = true;
    }
    search.focus();
  }

  // Product gallery: thumbnails swap the main photo.
  var mainImage = document.querySelector("[data-gallery-main]");
  var thumbs = document.querySelectorAll("[data-gallery-thumb]");
  thumbs.forEach(function (thumb) {
    thumb.addEventListener("click", function (event) {
      if (!mainImage) {
        return;
      }
      event.preventDefault();
      var srcset = thumb.getAttribute("data-srcset");
      if (srcset) {
        mainImage.srcset = srcset;
      } else {
        mainImage.removeAttribute("srcset");
      }
      // Cross-fade: the old photo dims (motion layer) until the new one has loaded.
      mainImage.classList.add("is-swapping");
      mainImage.addEventListener(
        "load",
        function () {
          mainImage.classList.remove("is-swapping");
        },
        { once: true }
      );
      mainImage.src = thumb.getAttribute("href");
      mainImage.width = parseInt(thumb.getAttribute("data-width"), 10) || mainImage.width;
      mainImage.height = parseInt(thumb.getAttribute("data-height"), 10) || mainImage.height;
      mainImage.alt = thumb.getAttribute("data-alt") || "";
      thumbs.forEach(function (other) {
        if (other === thumb) {
          other.setAttribute("aria-current", "true");
        } else {
          other.removeAttribute("aria-current");
        }
      });
    });
  });

  // Arrows over the main photo step through the thumbnails, round and round.
  var arrows = document.querySelector("[data-gallery-arrows]");
  if (arrows && thumbs.length > 1) {
    arrows.hidden = false;
    arrows.addEventListener("click", function (event) {
      var button = event.target.closest("[data-gallery-step]");
      if (!button) {
        return;
      }
      var list = Array.prototype.slice.call(thumbs);
      var current = list.findIndex(function (thumb) {
        return thumb.getAttribute("aria-current") === "true";
      });
      var step = parseInt(button.getAttribute("data-gallery-step"), 10);
      list[(Math.max(current, 0) + step + list.length) % list.length].click();
    });
  }

  // Size picker: show the chosen size's price, MRP, discount and stock; cap the quantity.
  var form = document.querySelector("[data-product-form]");
  if (!form) {
    return;
  }
  var priceNow = form.querySelector("[data-price-now]");
  var priceWas = form.querySelector("[data-price-was]");
  var priceWasAmount = form.querySelector("[data-price-was-amount]");
  var priceOff = form.querySelector("[data-price-off]");
  var stockStatus = form.querySelector("[data-stock-status]");
  var quantity = form.querySelector('input[name="quantity"]');
  var stepButtons = form.querySelectorAll("[data-qty-step]");

  function quantityBounds() {
    var min = parseInt(quantity.min, 10) || 1;
    var max = quantity.max ? parseInt(quantity.max, 10) : Infinity;
    return { min: min, max: Math.max(min, max) };
  }

  function syncStepper() {
    if (!quantity) {
      return;
    }
    var bounds = quantityBounds();
    var value = parseInt(quantity.value, 10) || bounds.min;
    stepButtons.forEach(function (button) {
      var step = parseInt(button.getAttribute("data-qty-step"), 10);
      button.disabled = quantity.disabled || (step < 0 ? value <= bounds.min : value >= bounds.max);
    });
  }

  var priceCopy = document.querySelector("[data-price-now-copy]");

  function showVariant(radio) {
    var data = radio.dataset;
    if (window.Store && window.Store.countTo && priceNow.textContent !== data.price) {
      window.Store.countTo(priceNow, data.price);
    } else {
      priceNow.textContent = data.price;
    }
    if (priceCopy) {
      priceCopy.textContent = data.price;
    }
    priceWasAmount.textContent = data.was;
    priceWas.hidden = !data.was;
    var off = parseInt(data.off, 10) || 0;
    priceOff.textContent = off > 0 ? off + "% off" : "";
    priceOff.hidden = off <= 0;
    stockStatus.textContent = data.stockLabel;
    stockStatus.setAttribute("data-state", data.stockState);
    if (quantity) {
      quantity.max = data.stock;
      if ((parseInt(quantity.value, 10) || 1) > parseInt(data.stock, 10)) {
        quantity.value = data.stock;
      }
      syncStepper();
    }
  }

  if (quantity) {
    quantity.addEventListener("input", syncStepper);
  }

  form.addEventListener("change", function (event) {
    if (event.target.name === "variant_id") {
      showVariant(event.target);
    } else if (event.target === quantity) {
      syncStepper();
    }
  });

  stepButtons.forEach(function (button) {
    button.addEventListener("click", function () {
      var bounds = quantityBounds();
      var step = parseInt(button.getAttribute("data-qty-step"), 10);
      var value = (parseInt(quantity.value, 10) || bounds.min) + step;
      quantity.value = Math.min(Math.max(value, bounds.min), bounds.max);
      syncStepper();
    });
  });

  // Phones: the sticky bar appears once the buy buttons have scrolled up out of view. A scroll
  // check rather than an IntersectionObserver: a jump (a fling, a link to #reviews) can take the
  // buttons from below the screen to above it without ever "intersecting".
  var bar = document.querySelector("[data-buy-bar]");
  var actions = form.querySelector(".buy-actions");
  if (bar && actions) {
    var queued = false;
    var update = function () {
      queued = false;
      bar.hidden = actions.getBoundingClientRect().bottom > 0;
    };
    window.addEventListener(
      "scroll",
      function () {
        if (!queued) {
          queued = true;
          window.requestAnimationFrame(update);
        }
      },
      { passive: true }
    );
    update();
  }

  // The browser may restore another checked size when the visitor comes back to the page.
  var checked = form.querySelector('input[name="variant_id"]:checked');
  if (checked) {
    showVariant(checked);
  } else {
    syncStepper();
  }
})();
