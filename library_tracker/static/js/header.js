(() => {
  "use strict";

  const topButton = document.getElementById("scroll-to-top");
  if (topButton) {
    let activeScrollElement = null;

    const getDocumentScrollTop = () => Math.max(
      window.scrollY || 0,
      document.scrollingElement?.scrollTop || 0,
      document.documentElement.scrollTop || 0,
      document.body?.scrollTop || 0
    );

    const updateTopButton = (scrollTarget = null) => {
      const targetIsElement = scrollTarget && scrollTarget.nodeType === 1;
      const targetScrollTop = targetIsElement ? scrollTarget.scrollTop || 0 : getDocumentScrollTop();
      const scrollTop = Math.max(targetScrollTop, getDocumentScrollTop());
      const threshold = window.matchMedia("(max-width: 640px)").matches ? 80 : 300;

      if (targetIsElement && scrollTarget.scrollHeight > scrollTarget.clientHeight + 1) {
        activeScrollElement = scrollTarget;
      } else if (scrollTop === getDocumentScrollTop()) {
        activeScrollElement = null;
      }

      topButton.hidden = scrollTop < threshold;
    };

    // Capture scroll events because element scroll events do not bubble.
    document.addEventListener("scroll", (event) => updateTopButton(event.target), {passive: true, capture: true});
    window.addEventListener("scroll", () => updateTopButton(), {passive: true});
    window.addEventListener("resize", () => updateTopButton(), {passive: true});
    window.addEventListener("pageshow", () => updateTopButton(), {passive: true});
    updateTopButton();

    topButton.addEventListener("click", () => {
      const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
      if (activeScrollElement && activeScrollElement.isConnected) {
        activeScrollElement.scrollTo({top: 0, behavior});
        activeScrollElement.scrollTop = 0;
      }
      window.scrollTo({top: 0, behavior});
      if (document.scrollingElement) document.scrollingElement.scrollTop = 0;
      document.documentElement.scrollTop = 0;
      document.body.scrollTop = 0;
      topButton.hidden = true;
      activeScrollElement = null;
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
