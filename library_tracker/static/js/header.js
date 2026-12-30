(() => {
  "use strict";
  // Games currently owns its richer refresh flow in app.js; other pages use this shared handler.
  if (window.APP_BOOT) return;
  const button = document.getElementById("refresh-data-btn");
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const timestamp = document.getElementById("last-refresh-value");
  if (timestamp && timestamp.dataset.iso) {
    const date = new Date(timestamp.dataset.iso);
    if (!Number.isNaN(date.getTime())) timestamp.textContent = date.toLocaleString();
  }
  if (!button) return;
  let poll = null;
  async function status() {
    try {
      const response = await fetch("/api/refresh/status");
      if (!response.ok) return false;
      const data = await response.json();
      button.disabled = Boolean(data.in_progress);
      return Boolean(data.in_progress);
    } catch (_) { return false; }
  }
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const response = await fetch("/api/refresh", {method:"POST", headers:{"X-CSRF-Token":csrf}});
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not start refresh.");
      poll = window.setInterval(async () => {
        if (!(await status())) {
          window.clearInterval(poll);
          window.location.reload();
        }
      }, 3000);
    } catch (error) {
      button.disabled = false;
      window.alert(error.message);
    }
  });
  status();
})();
