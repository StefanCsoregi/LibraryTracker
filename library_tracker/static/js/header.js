(() => {
  "use strict";

  // Games and Errors already manage the shared refresh button as part of their
  // page controllers. Movies and Admin use this common header controller.
  if (window.APP_BOOT || window.ERRORS_BOOT) return;

  const button = document.getElementById("refresh-data-btn");
  if (!button) return;

  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const timestamp = document.getElementById("last-refresh-value");
  let pollTimer = null;
  let wasRunning = false;

  if (timestamp && timestamp.dataset.iso) {
    const date = new Date(timestamp.dataset.iso);
    if (!Number.isNaN(date.getTime())) {
      timestamp.textContent = date.toLocaleString();
    }
  }

  function setRefreshRunning(running) {
    const active = Boolean(running);
    button.disabled = active;
    button.classList.toggle("running", active);
    button.title = active ? "Data refresh in progress" : "Refresh data";
  }

  function startPolling() {
    if (pollTimer !== null) return;
    pollTimer = window.setInterval(checkRefreshStatus, 3000);
  }

  async function checkRefreshStatus() {
    try {
      const response = await fetch("/api/refresh/status");
      if (response.status === 401) {
        window.location.href = "/login";
        return false;
      }
      if (!response.ok) return false;

      const data = await response.json();
      const running = Boolean(data.in_progress);
      setRefreshRunning(running);

      if (running) {
        wasRunning = true;
        startPolling();
      } else if (wasRunning) {
        window.clearInterval(pollTimer);
        pollTimer = null;
        window.location.reload();
      }
      return running;
    } catch (_) {
      return false;
    }
  }

  button.addEventListener("click", async () => {
    if (button.disabled) return;
    setRefreshRunning(true);
    wasRunning = true;

    try {
      const response = await fetch("/api/refresh", {
        method: "POST",
        headers: {"X-CSRF-Token": csrf}
      });
      const data = await response.json();

      if (!response.ok && response.status !== 409) {
        throw new Error(data.error || "Could not start refresh.");
      }

      startPolling();
      await checkRefreshStatus();
    } catch (error) {
      wasRunning = false;
      setRefreshRunning(false);
      window.alert(error.message);
    }
  });

  checkRefreshStatus();
})();
