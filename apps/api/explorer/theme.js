(() => {
  const key = "codegraph-theme";
  const root = document.documentElement;
  let theme = "system";
  try {
    const saved = localStorage.getItem(key);
    if (saved === "light" || saved === "dark") theme = saved;
  } catch {
    // Storage can be blocked; the picker still works for the current page.
  }
  root.dataset.theme = theme;
  document.addEventListener("DOMContentLoaded", () => {
    const select = document.getElementById("theme");
    select.value = theme;
    select.addEventListener("change", () => {
      root.dataset.theme = select.value;
      try {
        localStorage.setItem(key, select.value);
      } catch {
        // Keep the in-page selection when storage is unavailable.
      }
    });
  });
})();
