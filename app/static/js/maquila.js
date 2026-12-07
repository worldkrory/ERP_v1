(() => {
  if (window.dnMaquila) return;
  window.dnMaquila = true;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');

  function animate(root) {
    if (window.gsap && !reduce.matches) {
      gsap.from(root.querySelectorAll('.dn-ui-panel,.mq-forecast'), {
        y: 12, opacity: 0, duration: .35, stagger: .05, clearProps: 'transform,opacity'
      });
    }
  }

  // Fase 1: líneas de pergamino ------------------------------------------
  function addLine() {
    const rows = document.querySelectorAll('.mq-line');
    if (!rows.length || rows.length >= 20) return;
    const row = rows[0].cloneNode(true);
    row.querySelectorAll('input,select').forEach(x => (x.value = ''));
    document.querySelector('#mq-lines').append(row);
  }

  // Fase 2: filas dinámicas a partir de <template> -------------------------
  function addRow(kind) {
    const tpl = document.getElementById('tpl-' + kind);
    const box = document.getElementById('rows-' + kind);
    if (!tpl || !box) return;
    const index = Number(box.dataset.next || 0);
    box.dataset.next = index + 1;
    box.insertAdjacentHTML('beforeend', tpl.innerHTML.replaceAll('__i__', index));
  }

  function syncKg(row) {
    const qty = parseFloat(row.querySelector('[data-qty]')?.value);
    const grams = parseFloat(row.querySelector('[data-grams]')?.value);
    const kg = row.querySelector('[data-kg]');
    if (kg && qty > 0 && grams > 0) kg.value = (qty * grams / 1000).toFixed(4).replace(/\.?0+$/, '');
  }

  function matchUnits() {
    let total = 0;
    document.querySelectorAll('#rows-outputs [data-qty]').forEach(x => (total += parseFloat(x.value) || 0));
    document.querySelectorAll('#rows-supplies [data-supply-qty]').forEach(x => (x.value = total || ''));
  }

  document.addEventListener('click', e => {
    if (e.target.closest('#mq-add')) addLine();
    const remove = e.target.closest('[data-remove]');
    if (remove && document.querySelectorAll('.mq-line').length > 1) remove.closest('.mq-line').remove();
    const add = e.target.closest('[data-add-row]');
    if (add) addRow(add.dataset.addRow);
    const removeRow = e.target.closest('[data-remove-row]');
    if (removeRow) removeRow.closest('.mq-row').remove();
    if (e.target.closest('#mq-match-units')) matchUnits();
  });

  document.addEventListener('input', e => {
    const row = e.target.closest('.mq-row[data-kind="outputs"]');
    if (row && e.target.matches('[data-qty],[data-grams]')) syncKg(row);
  });

  document.addEventListener('htmx:afterSwap', e => {
    if (['mq-forecast', 'mq-preview'].includes(e.detail.target.id)) animate(e.detail.target);
  });
  document.addEventListener('htmx:sendError', () => {
    const n = document.querySelector('#mq-error');
    if (n) {
      n.hidden = false;
      n.textContent = 'Sin conexión. No se registró nada desde la vista previa.';
    }
  });

  document.querySelectorAll('#mq-form,#mq-pickup').forEach(form =>
    form.addEventListener('submit', e => {
      const b = e.target.querySelector('button[type=submit]');
      if (b) b.disabled = true;
    })
  );

  // Fase 1: solo se muestran los lotes con saldo en la bodega elegida ------
  function updateLots() {
    const origin = document.querySelector('#mq-form [name="origin_id"]');
    if (!origin) return;
    document.querySelectorAll('#mq-lines select[name="batch_id"]').forEach(select => {
      const previous = select.value;
      [...select.options].forEach(option => {
        if (!option.value) {
          option.textContent = origin.value ? 'Selecciona un lote disponible' : 'Selecciona primero una bodega';
          return;
        }
        const here = option.dataset.location === origin.value;
        option.hidden = !here;
        option.disabled = !here;
      });
      const stillThere = [...select.options].some(o => o.value === previous && !o.disabled);
      if (!stillThere) select.value = '';
    });
  }
  document.addEventListener('change', e => {
    if (e.target.matches('#mq-form [name="origin_id"]')) updateLots();
  });
  const lines = document.getElementById('mq-lines');
  if (lines) new MutationObserver(updateLots).observe(lines, { childList: true });
  updateLots();

  if (document.getElementById('mq-pickup')) addRow('outputs');
  animate(document);
})();
