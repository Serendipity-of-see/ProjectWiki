"use strict";

for (const radio of document.querySelectorAll('.preset input')) {
  radio.addEventListener('change', () => radio.form.requestSubmit());
}

const search = document.querySelector('#explore');
if (search) {
  const selected = () => search.querySelectorAll('[name="compare"]:checked, input[type="hidden"][name="compare"]');
  const applied = new URLSearchParams(location.search);
  // Updating .href converts relative links to absolute ones. Keep the initial set.
  const details = search.querySelectorAll('a[href^="/software/"]');
  const filters = search.querySelector('.filters');
  const fold = search.querySelector('.fold');
  function collapse(compact) {
    filters.hidden = compact;
    fold.setAttribute('aria-expanded', String(!compact));
  }
  collapse(!filters.querySelector('input:checked') || window.innerWidth <= 760);
  fold.addEventListener('click', () => collapse(!filters.hidden));
  for (const el of search.querySelectorAll('[name=category],[name=sort]')) {
    el.addEventListener('change', () => search.requestSubmit());
  }
  for (const remove of search.querySelectorAll('[data-remove]')) {
    remove.addEventListener('click', () => {
      for (const input of filters.querySelectorAll('input')) {
        if (input.value === remove.dataset.remove) input.checked = false;
      }
      search.requestSubmit();
    });
  }
  document.addEventListener('keydown', event => {
    if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey
        && !event.target.matches('input,select,textarea') && !document.querySelector('dialog[open]')) {
      event.preventDefault();
      search.elements.q.focus();
    }
  });
  search.querySelector('[data-clear]').addEventListener('click', () => {
    for (const input of selected()) {
      if (input.type === 'hidden') input.remove();
      else input.checked = false;
    }
    showCount();
    if (applied.has('compare')) search.requestSubmit();
  });
  function showCount() {
    const count = selected().length;
    document.querySelector('#chosen').textContent = count;
    document.querySelector('#picked').textContent = count;
    search.querySelector('.comparebar').classList.toggle('active', count > 0);
    for (const checkbox of search.querySelectorAll('.pick input')) {
      checkbox.disabled = count >= 4 && !checkbox.checked;
    }
    const params = new URLSearchParams(applied);
    params.delete('compare');
    for (const box of selected()) params.append('compare', box.value);
    const compare = document.querySelector('[data-compare]');
    compare.href = count ? '/?' + params : '/?compare_mode=1&' + params;
    for (const link of details) {
      const url = new URL(link.href);
      url.search = params.toString();
      link.href = url.href;
    }
  }
  search.addEventListener('change', ({ target }) => {
    if (target.name === 'compare') showCount();
    if (target.name === 'must' || target.name === 'prefer') {
      const choices = target.closest('.filter').querySelectorAll('input');
      if (target.checked) {
        for (const other of choices) if (other !== target) other.checked = false;
      }
    }
  });
  showCount();
  window.addEventListener('pageshow', showCount);

  const undo = search.querySelector('[data-back]');
  // Keep only public filter keys for one undo. Never cache the search or form text.
  const fields = ['must', 'prefer'];
  const snapshot = params => fields.map(key => params.getAll(key));
  const previous = 'projectwiki:lastFilters';
  try {
    const saved = JSON.parse(sessionStorage.getItem(previous));
    sessionStorage.removeItem(previous);
    if (saved && JSON.stringify(saved.after) === JSON.stringify(snapshot(applied))) {
      undo.hidden = false;
      undo.addEventListener('click', () => {
        for (const input of filters.querySelectorAll('input')) {
          input.checked = saved.before[fields.indexOf(input.name)].includes(input.value);
        }
        search.requestSubmit();
      });
    }
  } catch { undo.hidden = true; }
  search.addEventListener('submit', () => {
    const before = snapshot(applied);
    const after = snapshot(new FormData(search));
    if (JSON.stringify(before) !== JSON.stringify(after)) {
      try { sessionStorage.setItem(previous, JSON.stringify({ before, after })); }
      catch { undo.hidden = true; }
    }
  });
}


