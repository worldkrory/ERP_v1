/* Ficha de producto · Densa Niebla
   Lógica de envío gratis: computeShipping() es una función pura (se puede probar sola). */

function computeShipping(opts) {
  const price = Number(opts.price);
  const qty = Math.max(1, Number(opts.qty) || 1);
  const base = Math.max(0, Number(opts.base) || 0);
  const threshold = Math.max(0, Number(opts.threshold) || 0);
  const max = Math.max(1, Number(opts.max) || 99);

  const hasPrice = Number.isFinite(price) && price > 0;
  const total = hasPrice ? price * qty : NaN;
  const grand = hasPrice ? base + total : NaN;
  const enabled = threshold > 0 && hasPrice;

  const alreadyFree = enabled && base >= threshold;
  const free = enabled && grand >= threshold;
  const remaining = enabled ? Math.max(0, threshold - grand) : 0;

  let needed = null;
  if (enabled) {
    needed = alreadyFree ? 1 : Math.max(1, Math.ceil((threshold - base) / price));
  }
  const reachable = needed !== null && needed <= max;

  const presets = [1, 2, 3];
  if (reachable && needed > 3) presets.push(needed);
  const list = Array.from(new Set(presets)).sort((a, b) => a - b);

  const best = enabled && !alreadyFree && reachable && list.includes(needed)
    ? needed
    : null;

  const pct = enabled ? Math.min(100, Math.round((grand / threshold) * 100)) : 0;

  return {
    enabled, hasPrice, total, grand, free, alreadyFree, remaining,
    needed, reachable, list, best, pct
  };
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { computeShipping };
}

if (typeof document !== "undefined") {
document.addEventListener("DOMContentLoaded", () => {
  const announcement = document.getElementById("storefront-announcements");
  const mainImage = document.getElementById("product-main-image");
  const thumbnailButtons = document.querySelectorAll(".thumbnail-button");
  const temperatureTabs = document.querySelectorAll(".temperature-tab");
  const temperatureStory = document.getElementById("temperature-story");
  const form = document.getElementById("pd-buy-form");

  function formatCop(value) {
    const amount = Number(value);
    if (!Number.isFinite(amount)) return "Consultar";
    return `$ ${amount.toLocaleString("es-CO", { maximumFractionDigits: 0 })}`;
  }

  function announce(text) {
    if (announcement) announcement.textContent = text;
  }

  function bags(n) {
    return n === 1 ? "1 bolsa" : `${n} bolsas`;
  }

  /* ---------- Galería ---------- */
  thumbnailButtons.forEach((button) => {
    button.addEventListener("click", () => {
      if (!mainImage) return;
      mainImage.src = button.dataset.imageSrc;
      mainImage.alt = button.dataset.imageAlt || "";
      thumbnailButtons.forEach((item) => {
        item.classList.toggle("is-active", item === button);
      });
    });
  });

  /* ---------- Temperatura (el texto viene del servidor) ---------- */
  temperatureTabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      temperatureTabs.forEach((item) => {
        const isActive = item === tab;
        item.classList.toggle("is-active", isActive);
        item.setAttribute("aria-selected", String(isActive));
      });
      if (temperatureStory && tab.dataset.text) {
        temperatureStory.textContent = tab.dataset.text;
      }
      announce(`Explorando el perfil en temperatura ${tab.textContent.trim()}.`);
    });
  });

  if (!form) return;

  /* ---------- Compra ---------- */
  const radios = Array.from(form.querySelectorAll("input[name='product_id']"));
  const qtyInput = document.getElementById("pd-qty");
  const stepButtons = Array.from(form.querySelectorAll(".pd-step"));
  const presetsBox = form.querySelector("[data-pd-presets]");
  const shipBlock = form.querySelector("[data-pd-ship-block]");
  const shipText = form.querySelector("[data-pd-ship-text]");
  const progress = form.querySelector("[data-pd-progress]");
  const progressBar = form.querySelector("[data-pd-progress-bar]");
  const nudge = form.querySelector("[data-pd-nudge]");
  const totalBox = form.querySelector("[data-pd-total-box]");
  const freeBadge = form.querySelector("[data-pd-free-badge]");
  const shipWas = form.querySelector("[data-pd-ship-was]");
  const saveLine = form.querySelector("[data-pd-save-line]");
  const shipPending = form.querySelector("[data-pd-ship-pending]");
  const ctaFree = form.querySelector("[data-pd-cta-free]");
  const totalEls = document.querySelectorAll("[data-pd-total]");
  const totalCopies = document.querySelectorAll("[data-pd-total-copy]");
  const priceEl = document.querySelector("[data-pd-price]");
  const unitEl = document.querySelector("[data-pd-unit]");
  const cupsLine = document.querySelector("[data-pd-cups-line]");
  const cupsEl = document.querySelector("[data-pd-cups]");
  const stickyLabel = document.querySelector("[data-pd-sticky-label]");
  const stickyFree = document.querySelector("[data-pd-sticky-free]");

  const threshold = Number(form.dataset.threshold) || 0;
  const cartSubtotal = Number(form.dataset.cartSubtotal) || 0;
  const shipRef = Number(form.dataset.shipRef) || 0;
  const cupDose = Number(form.dataset.cupDose) || 15;
  const preselect = form.dataset.preselect === "1";

  const TRUCK =
    '<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" focusable="false">' +
    '<path fill="currentColor" d="M3 6h11v9H3z M14 9h4l3 3v3h-7z"/></svg>';

  let wasFree = null;

  function selected() {
    return radios.find((radio) => radio.checked) || null;
  }

  function maxQty(radio) {
    const units = Number(radio && radio.dataset.availableUnits);
    return Number.isFinite(units) && units > 0 ? Math.min(units, 99) : 99;
  }

  function clampQty(radio) {
    let value = parseInt(qtyInput.value, 10);
    if (!Number.isFinite(value) || value < 1) value = 1;
    const max = maxQty(radio);
    if (value > max) value = max;
    qtyInput.value = String(value);
    qtyInput.max = String(max);
    return value;
  }

  function renderPresets(radio, qty, calc) {
    if (!presetsBox) return;
    const price = Number(radio && radio.dataset.price);
    const max = maxQty(radio);
    presetsBox.innerHTML = "";

    calc.list.forEach((n) => {
      const button = document.createElement("button");
      button.type = "button";
      const isBest = calc.best === n;
      button.className =
        "pd-preset" + (n === qty ? " is-active" : "") + (isBest ? " is-best" : "");
      button.disabled = n > max;
      button.setAttribute("aria-pressed", String(n === qty));
      button.dataset.qty = String(n);

      if (isBest) {
        const ribbon = document.createElement("span");
        ribbon.className = "pd-ribbon";
        ribbon.innerHTML = TRUCK + " Mejor opción · envío gratis";
        button.appendChild(ribbon);
      }

      const title = document.createElement("span");
      title.className = "pd-preset-title";
      title.textContent = bags(n);
      button.appendChild(title);

      if (Number.isFinite(price) && price > 0) {
        const small = document.createElement("small");
        small.textContent = formatCop(price * n);
        button.appendChild(small);
      }
      presetsBox.appendChild(button);
    });
  }

  function renderShipping(radio, qty, calc) {
    if (!shipBlock) return;

    if (!calc.enabled) {
      shipBlock.hidden = true;
    } else {
      shipBlock.hidden = false;
      shipBlock.classList.toggle("is-complete", calc.free);

      let message;
      if (calc.alreadyFree) {
        message = "Tu pedido ya tiene envío gratis.";
      } else if (calc.free) {
        message = "¡Listo! Con esta selección el envío es gratis.";
      } else if (calc.reachable) {
        const extra = Math.max(1, calc.needed - qty);
        message =
          `Te faltan ${formatCop(calc.remaining)} para el envío gratis. ` +
          `Agrega ${bags(extra)} más y listo.`;
      } else {
        message =
          `Te faltan ${formatCop(calc.remaining)} para el envío gratis. ` +
          "Súmale otro café a tu taza para alcanzarlo.";
      }
      if (shipText) shipText.textContent = message;

      if (progress && progressBar) {
        progress.setAttribute("aria-valuenow", String(calc.pct));
        progressBar.style.width = `${calc.pct}%`;
      }

      if (nudge) {
        const show = !calc.free && calc.reachable && calc.needed > qty;
        nudge.hidden = !show;
        if (show) {
          nudge.textContent = `Llevar ${bags(calc.needed)}`;
          nudge.dataset.qty = String(calc.needed);
        }
      }
    }

    const showFree = calc.enabled && calc.free;
    if (totalBox) totalBox.classList.toggle("is-free", showFree);
    if (freeBadge) freeBadge.hidden = !showFree;
    if (ctaFree) ctaFree.hidden = !showFree;
    if (stickyFree) stickyFree.hidden = !showFree;
    if (shipPending) shipPending.hidden = showFree;

    if (shipWas && saveLine) {
      if (showFree) {
        if (shipRef > 0) {
          shipWas.textContent = formatCop(shipRef);
          shipWas.hidden = false;
          saveLine.textContent = `Ahorras ≈ ${formatCop(shipRef)} de envío.`;
        } else {
          shipWas.hidden = true;
          saveLine.textContent = "Ahorras el costo del envío.";
        }
        const perBag = calc.total / qty;
        if (qty > 1 && Number.isFinite(perBag)) {
          saveLine.textContent += ` Cada bolsa te sale a ${formatCop(perBag)} con envío incluido.`;
        }
        saveLine.hidden = false;
      } else {
        shipWas.hidden = true;
        saveLine.hidden = true;
      }
    }

    if (wasFree === false && showFree) {
      announce("Tu envío es gratis con esta selección.");
      if (totalBox) {
        totalBox.classList.remove("just-unlocked");
        void totalBox.offsetWidth;
        totalBox.classList.add("just-unlocked");
      }
    }
    wasFree = showFree;
  }

  function update(announceChange) {
    const radio = selected();
    if (!radio) return;

    const qty = clampQty(radio);
    const price = Number(radio.dataset.price);
    const hasPrice = Number.isFinite(price) && price > 0;
    const weight = Number(radio.dataset.weightG);

    const calc = computeShipping({
      price, qty, base: cartSubtotal, threshold, max: maxQty(radio)
    });

    radios.forEach((item) => {
      const pill = item.closest(".pd-pill");
      if (pill) pill.classList.toggle("is-selected", item === radio);
    });

    totalEls.forEach((el) => { el.textContent = formatCop(calc.total); });
    totalCopies.forEach((el) => { el.textContent = formatCop(calc.total); });
    if (priceEl) priceEl.textContent = formatCop(price);
    if (unitEl) unitEl.textContent = weight ? `por bolsa de ${weight} g` : "";
    if (stickyLabel) {
      stickyLabel.textContent = `${radio.dataset.label || ""} × ${qty}`.trim();
    }

    if (cupsLine && cupsEl) {
      const cups = weight ? Math.floor(weight / cupDose) : 0;
      if (cups > 0) {
        const perCup = hasPrice ? ` · ≈ ${formatCop(price / cups)} por taza` : "";
        cupsEl.textContent = `≈ ${cups} tazas por bolsa${perCup}`;
        cupsLine.hidden = false;
      } else {
        cupsLine.hidden = true;
      }
    }

    stepButtons.forEach((button) => {
      const step = Number(button.dataset.step);
      button.disabled = (step < 0 && qty <= 1) || (step > 0 && qty >= maxQty(radio));
    });

    renderPresets(radio, qty, calc);
    renderShipping(radio, qty, calc);

    if (announceChange) {
      announce(
        `${radio.dataset.label || "Presentación"}, ${bags(qty)}. ` +
        `Total ${formatCop(calc.total)}. ${radio.dataset.stockLabel || ""}`
      );
    }
  }

  radios.forEach((radio) => {
    radio.addEventListener("change", () => update(true));
  });

  if (qtyInput) {
    qtyInput.addEventListener("input", () => update(false));
    qtyInput.addEventListener("change", () => update(true));
  }

  stepButtons.forEach((button) => {
    button.hidden = false;
    button.addEventListener("click", () => {
      const current = parseInt(qtyInput.value, 10) || 1;
      qtyInput.value = String(current + Number(button.dataset.step));
      update(true);
    });
  });

  if (presetsBox) {
    presetsBox.hidden = false;
    presetsBox.addEventListener("click", (event) => {
      const button = event.target.closest(".pd-preset");
      if (!button || button.disabled) return;
      qtyInput.value = button.dataset.qty;
      update(true);
    });
  }

  if (nudge) {
    nudge.addEventListener("click", () => {
      if (!nudge.dataset.qty) return;
      qtyInput.value = nudge.dataset.qty;
      update(true);
    });
  }

  if (preselect) {
    const radio = selected();
    if (radio) {
      const first = computeShipping({
        price: Number(radio.dataset.price), qty: 1, base: cartSubtotal,
        threshold, max: maxQty(radio)
      });
      if (first.enabled && !first.alreadyFree && first.reachable) {
        qtyInput.value = String(first.needed);
      }
    }
  }

  update(false);

  /* ---------- Barra inferior móvil ---------- */
  const sticky = document.querySelector("[data-pd-sticky]");
  const cta = document.getElementById("pd-cta");

  if (sticky && cta && "IntersectionObserver" in window) {
    const observer = new IntersectionObserver(
      ([entry]) => {
        const show = !entry.isIntersecting;
        sticky.classList.toggle("is-visible", show);
        sticky.setAttribute("aria-hidden", String(!show));
        const button = sticky.querySelector("button");
        if (button) button.tabIndex = show ? 0 : -1;
      },
      { threshold: 0 }
    );
    observer.observe(cta);
  }
});
}
