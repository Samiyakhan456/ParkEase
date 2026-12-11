// The header's Menu button (owner's choice at Gate 9a): on narrower screens the header's links
// move into a panel under the header. The button says whether the panel is open
// (aria-expanded); Escape, a click outside, following a link or widening the window close it.
export function initMenu(header) {
  const button = header && header.querySelector('[data-menu-button]');
  const panel = header && header.querySelector('[data-menu]');
  if (!button || !panel) return;

  const isOpen = () => button.getAttribute('aria-expanded') === 'true';

  function close({ focusButton = false } = {}) {
    if (!isOpen()) return;
    button.setAttribute('aria-expanded', 'false');
    panel.hidden = true;
    if (focusButton) button.focus();
  }

  function open() {
    button.setAttribute('aria-expanded', 'true');
    panel.hidden = false;
    const first = panel.querySelector('a, button');
    if (first) first.focus();
  }

  button.addEventListener('click', () => (isOpen() ? close() : open()));
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && isOpen()) close({ focusButton: true });
  });
  document.addEventListener('click', (event) => {
    if (isOpen() && !panel.contains(event.target) && !button.contains(event.target)) close();
  });
  panel.addEventListener('click', (event) => {
    if (event.target.closest('a')) close();
  });
  // Tabbing out of the panel closes it, so it never hangs open behind the page.
  panel.addEventListener('focusout', (event) => {
    if (event.relatedTarget && !panel.contains(event.relatedTarget) && event.relatedTarget !== button) close();
  });
  // Once the header has room for its links again, the panel is not needed.
  const wide = window.matchMedia(`(min-width: ${button.dataset.menuUntil || 1100}px)`);
  wide.addEventListener('change', () => {
    if (wide.matches) close();
  });
}
