"use strict";
// Rebuild the preview using text nodes. Editing invalidates an earlier confirmation.
const compose = document.getElementById('compose');
if (compose) {
  const preview = compose.querySelector('#preview dl');
  const confirmed = compose.elements.namedItem('confirmed');
  function renderPreview() {
    preview.replaceChildren();
    const data = new FormData(compose);
    for (const [key, value] of data) {
      if (['csrfmiddlewaretoken', 'request_id', 'confirmed'].includes(key) || !value) continue;
      const field = compose.querySelector('[name="' + key + '"]');
      const title = document.createElement('dt');
      const detail = document.createElement('dd');
      title.textContent = field.labels?.[0]?.textContent || '基准修订';
      if (field.type === 'checkbox') {
        title.textContent = '依据';
        const input = Array.from(compose.elements).find(el => el.name === key && el.value === value);
        detail.textContent = input?.labels[0]?.textContent || value;
      } else {
        detail.textContent = field.selectedOptions?.[0]?.textContent || value;
      }
      preview.append(title, detail);
    }
  }
  compose.addEventListener('input', event => {
    if (event.target !== confirmed) confirmed.checked = false;
    renderPreview();
  });
  renderPreview();
}
