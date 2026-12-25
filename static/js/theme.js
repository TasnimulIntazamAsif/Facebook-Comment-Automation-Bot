// Load in <head> (not deferred) so the page never flashes the wrong theme.
// Light is the default; dark only when the user chose it. The OS setting is ignored on purpose.
(function () {
  var theme = null;
  try { theme = localStorage.getItem('theme'); } catch (e) {}
  document.documentElement.classList.toggle('dark', theme === 'dark');
})();

function isDark() {
  return document.documentElement.classList.contains('dark');
}

function setTheme(theme) {
  document.documentElement.classList.toggle('dark', theme === 'dark');
  try { localStorage.setItem('theme', theme); } catch (e) {}
  document.querySelectorAll('[data-theme-icon]').forEach(function (el) {
    el.textContent = theme === 'dark' ? '☀️' : '🌙';
  });
  document.querySelectorAll('[data-theme-toggle]').forEach(function (el) {
    el.title = theme === 'dark' ? 'Light mode' : 'Dark mode';
  });
}

function toggleTheme() {
  setTheme(isDark() ? 'light' : 'dark');
}

/** Markup for a theme switch button */
function themeButtonHtml(extraClass) {
  var dark = isDark();
  return '<button type="button" class="btn btn-ghost btn-icon ' + (extraClass || '') + '" data-theme-toggle ' +
    'onclick="toggleTheme()" title="' + (dark ? 'Light mode' : 'Dark mode') + '" aria-label="Toggle theme">' +
    '<span data-theme-icon>' + (dark ? '☀️' : '🌙') + '</span></button>';
}
