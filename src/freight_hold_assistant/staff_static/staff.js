(() => {
  const counts = document.querySelectorAll("[data-count]");
  if (!counts.length) return;
  const refresh = async () => {
    try {
      const response = await fetch("/api/pending", { credentials: "same-origin", cache: "no-store" });
      if (!response.ok || response.redirected) return;
      const values = await response.json();
      for (const node of counts) {
        const count = values[node.dataset.count];
        if (Number.isInteger(count)) node.textContent = count;
      }
    } catch {
      // Keep the last successfully reported counts during a temporary interruption.
    }
  };
  refresh();
  window.setInterval(refresh, 15000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
})();
