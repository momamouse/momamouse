// Dark mode toggle. The <head> script sets the starting theme (saved choice, else the system's);
// clicking saves an explicit choice.
(function() {
  const darkIcon = document.getElementById('theme-toggle-dark-icon');
  const lightIcon = document.getElementById('theme-toggle-light-icon');
  const btn = document.getElementById('theme-toggle');
  if (!darkIcon || !lightIcon || !btn) return;

  const root = document.documentElement;

  function syncIcons() {
    const isDark = root.classList.contains('dark');
    lightIcon.classList.toggle('hidden', !isDark);
    darkIcon.classList.toggle('hidden', isDark);
  }

  syncIcons();

  btn.addEventListener('click', function() {
    const isDark = root.classList.toggle('dark');
    try { localStorage.setItem('color-theme', isDark ? 'dark' : 'light'); } catch (e) {}
    syncIcons();
  });

  // With no saved choice, keep following the system as it changes
  const mq = window.matchMedia('(prefers-color-scheme: dark)');
  mq.addEventListener('change', function(e) {
    let saved = null;
    try { saved = localStorage.getItem('color-theme'); } catch (err) {}
    if (saved) return;
    root.classList.toggle('dark', e.matches);
    syncIcons();
  });
})();
