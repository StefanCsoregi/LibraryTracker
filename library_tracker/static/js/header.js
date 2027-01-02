(() => {
  "use strict";

  const topButton = document.getElementById("scroll-to-top");
  if (topButton) {
    const updateTopButton = () => {
      const scrollTop = Math.max(
        window.scrollY || 0,
        document.documentElement.scrollTop || 0,
        document.body?.scrollTop || 0
      );
      const threshold = window.matchMedia("(max-width: 640px)").matches ? 120 : 300;
      topButton.hidden = scrollTop < threshold;
    };

    window.addEventListener("scroll", updateTopButton, {passive: true});
    document.addEventListener("scroll", updateTopButton, {passive: true});
    window.addEventListener("resize", updateTopButton, {passive: true});
    updateTopButton();
    topButton.addEventListener("click", () => {
      window.scrollTo({
        top: 0,
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"
      });
      document.documentElement.scrollTop = 0;
      document.body.scrollTop = 0;
    });
  }

  // Games and Errors already manage the shared refresh button as part of their
  // page controllers. Movies and Admin use this common header controller.
  if (window.APP_BOOT || window.ERRORS_BOOT) return;

  const button = document.getElementById("refresh-data-btn");
  if (!button) return;

  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const timestamp = document.getElementById("last-refresh-value");
  let pollTimer = null;
  let wasRunning = false;

  function formatRefreshDate(iso) {
    if (!iso) return "Never";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    const parts = new Intl.DateTimeFormat("en-GB", {
      timeZone: "Europe/Bucharest",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23"
    }).formatToParts(date);
    const part = (type) => parts.find((item) => item.type === type)?.value || "";
    return `${part("day")} ${part("month")} ${part("hour")}:${part("minute")}`;
  }

  if (timestamp) {
    timestamp.textContent = formatRefreshDate(timestamp.dataset.iso);
  }
  document.querySelectorAll("[data-refresh-date]").forEach((element) => {
    element.textContent = formatRefreshDate(element.dataset.iso);
  });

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
