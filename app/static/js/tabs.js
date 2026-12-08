export function initTabs() {
  const buttons = Array.from(document.querySelectorAll('.tabbtn[data-tab]'));
  const panels = Array.from(document.querySelectorAll('.tabpanel'));

  function activate(tabName) {
    if (!tabName) return;

    buttons.forEach((btn) => {
      const isMatch = btn.dataset.tab === tabName;
      btn.classList.toggle('active', isMatch);
      btn.setAttribute('aria-selected', isMatch ? 'true' : 'false');
    });

    panels.forEach((panel) => {
      const isMatch = panel.id === `panel-${tabName}` || panel.dataset.tabPanel === tabName;
      panel.classList.toggle('active', isMatch);
      panel.hidden = !isMatch;
    });
  }

  buttons.forEach((btn) => {
    btn.addEventListener('click', () => activate(btn.dataset.tab));
  });

  const initialTab =
    buttons.find((btn) => btn.classList.contains('active'))?.dataset.tab ||
    buttons[0]?.dataset.tab;
  if (initialTab) {
    activate(initialTab);
  }

  return { activate };
}