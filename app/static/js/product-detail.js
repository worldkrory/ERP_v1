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
  const ship = form.querySelector("[data-pd-ship]");
  const totalEls = document.querySelectorAll("[data-pd-total]");
  const totalCopies = document.querySelectorAll("[data-pd-total-copy]");
  const priceEl = document.querySelector("[data-pd-price]");
  const unitEl = document.querySelector("[data-pd-unit]");
  const cupsLine = document.querySelector("[data-pd-cups-line]");
  const cupsEl = document.querySelector("[data-pd-cups]");
  const stickyLabel = document.querySelector("[data-pd-sticky-label]");
  const threshold = Number(form.dataset.threshold) || 0;
  const cupDose = Number(form.dataset.cupDose) || 15;
  const PRESETS = [1, 2, 3];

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

  function renderPresets(radio, qty) {
    if (!presetsBox) return;
    const price = Number(radio && radio.dataset.price);
    const max = maxQty(radio);
    presetsBox.innerHTML = "";

    PRESETS.forEach((n) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "pd-preset" + (n === qty ? " is-active" : "");
      button.disabled = n > max;
      button.setAttribute("aria-pressed", String(n === qty));
      button.dataset.qty = String(n);

      const title = document.createElement("span");
      title.textContent = n === 1 ? "1 bolsa" : `${n} bolsas`;
      button.appendChild(title);

      if (Number.isFinite(price) && price > 0) {
        const small = document.createElement("small");
        small.textContent = formatCop(price * n);
        button.appendChild(small);
      }
      presetsBox.appendChild(button);
    });
  }

  function update(announceChange) {
    const radio = selected();
    if (!radio) return;

    const qty = clampQty(radio);
    const price = Number(radio.dataset.price);
    const hasPrice = Number.isFinite(price) && price > 0;
    const total = hasPrice ? price * qty : NaN;
    const weight = Number(radio.dataset.weightG);

    radios.forEach((item) => {
      const pill = item.closest(".pd-pill");
      if (pill) pill.classList.toggle("is-selected", item === radio);
    });

    totalEls.forEach((el) => { el.textContent = formatCop(total); });
    totalCopies.forEach((el) => { el.textContent = formatCop(total); });
    if (priceEl) priceEl.textContent = formatCop(price);
    if (unitEl) {
      unitEl.textContent = weight ? `por bolsa de ${weight} g` : "";
    }
    if (stickyLabel) {
      stickyLabel.textContent =
        `${radio.dataset.label || ""} × ${qty}`.trim();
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

    if (ship && threshold > 0) {
      if (!hasPrice) {
        ship.textContent = `Envío gratis desde ${formatCop(threshold)}.`;
        ship.classList.remove("is-complete");
      } else if (total >= threshold) {
        ship.textContent = "Con esta selección tu envío es gratis.";
        ship.classList.add("is-complete");
      } else {
        ship.textContent =
          `Con esta selección te faltan ${formatCop(threshold - total)} para el envío gratis.`;
        ship.classList.remove("is-complete");
      }
    }

    stepButtons.forEach((button) => {
      const step = Number(button.dataset.step);
      button.disabled = (step < 0 && qty <= 1) || (step > 0 && qty >= maxQty(radio));
    });

    renderPresets(radio, qty);

    if (announceChange) {
      announce(
        `${radio.dataset.label || "Presentación"}, ${qty} ` +
        `${qty === 1 ? "bolsa" : "bolsas"}. Total ${formatCop(total)}. ` +
        `${radio.dataset.stockLabel || ""}`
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
