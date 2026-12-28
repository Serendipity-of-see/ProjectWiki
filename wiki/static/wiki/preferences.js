'use strict';

const sidebar = document.querySelector('.rail');
const mask = document.querySelector('.scrim');
const menu = document.querySelector('.toggle-nav');
const mobile = matchMedia('(max-width: 900px)');
function navigation(open) {
  document.body.classList.toggle('rail-open', open);
  menu.setAttribute('aria-expanded', String(open));
  mask.hidden = !mobile.matches || !open;
  sidebar.inert = !open;
  document.querySelector('.shell').inert = !mask.hidden;
}
menu.addEventListener('click', () => {
  navigation(menu.getAttribute('aria-expanded') !== 'true');
  if (!mask.hidden) sidebar.querySelector('.close-nav').focus();
});
function closeMenu() {
  navigation(false);
  menu.focus();
}
document.querySelector('.close-nav').addEventListener('click', closeMenu);
mask.addEventListener('click', closeMenu);
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && !mask.hidden) closeMenu();
});
mobile.addEventListener('change', () => navigation(!mobile.matches));
navigation(!mobile.matches);

const picker = document.querySelector('#appearance');
const styleForm = document.querySelector('#style-form');
const css = document.querySelector('#theme');
let savedCss = css.href;
let originalLayout = styleForm.elements.layout?.value;
const error = styleForm.querySelector('.error');

for (const button of document.querySelectorAll('[data-open]')) {
  button.addEventListener('click', () => {
    if (mobile.matches) closeMenu();
    error.hidden = true;
    document.getElementById(button.dataset.open).showModal();
  });
}
for (const button of document.querySelectorAll('[data-close]')) {
  button.addEventListener('click', () => button.closest('dialog').close());
}
styleForm.addEventListener('change', event => {
  if (event.target.name === 'theme') css.href = event.target.dataset.href;
});
picker.addEventListener('close', () => {
  css.href = savedCss;
  styleForm.reset();
});

let saving = false;
styleForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (saving) return;
  saving = true;
  const values = new FormData(styleForm);
  try {
    const response = await fetch(styleForm.action, {
      method: 'POST', body: values, headers: {Accept: 'application/json'},
      mode: 'same-origin', redirect: 'error'
    });
    if (!response.ok) throw new Error('Unable to save preferences');
    const result = await response.json();
    const theme = Array.from(styleForm.querySelectorAll('[name=theme]')).find(input => input.value === result.theme);
    savedCss = theme.dataset.href;
    document.documentElement.dataset.theme = result.theme;
    for (const radio of styleForm.querySelectorAll('[type=radio]')) {
      radio.defaultChecked = radio.value === result[radio.name];
    }
    const explore = document.querySelector('#explore');
    if (values.has('layout') && document.querySelector('.plugin-page') && originalLayout !== result.layout) {
      location.reload();
      return;
    }
    if (explore && originalLayout !== result.layout) {
      // Keep the filters, page and pending comparison across server-rendered views.
      const url = new URL(location.href);
      url.searchParams.delete('compare');
      for (const id of new FormData(explore).getAll('compare')) url.searchParams.append('compare', id);
      if (url.search === location.search) location.reload();
      else location.assign(url);
      return;
    }
    originalLayout = result.layout;
    css.href = savedCss;
    picker.close();
  } catch {
    if (!picker.open) picker.showModal();
    error.textContent = '外观保存失败，请重试。';
    error.hidden = false;
  } finally {
    saving = false;
  }
});
for (const button of document.querySelectorAll('[data-layout]')) {
  button.addEventListener('click', () => {
    if (saving || button.dataset.layout === originalLayout) return;
    styleForm.elements.layout.value = button.dataset.layout;
    styleForm.requestSubmit();
  });
}
