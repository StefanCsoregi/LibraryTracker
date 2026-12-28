/* LibraryTracker — Refresh Errors Client Logic */

(function () {
  'use strict';

  const boot = window.ERRORS_BOOT || {};
  const csrfToken = boot.csrfToken || '';

  const els = {
    list: document.getElementById('errors-list'),
    summary: document.getElementById('errors-summary'),
    unreadToggle: document.getElementById('unread-only-toggle'),
    markAllBtn: document.getElementById('mark-all-read-btn'),
    unreadBadge: document.getElementById('nav-unread-badge'),
    lastRefresh: document.getElementById('last-refresh-value'),
    toast: document.getElementById('toast'),
    refreshBtn: document.getElementById('refresh-data-btn'),
  };

  let toastTimer = null;
  let refreshPollTimer = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(message, isError = false) {
    if (!els.toast) return;
    els.toast.textContent = message;
    els.toast.classList.toggle('error', Boolean(isError));
    els.toast.classList.add('visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.classList.remove('visible');
    }, 2400);
  }

  function setRefreshRunning(running) {
    if (!els.refreshBtn) return;
    els.refreshBtn.disabled = Boolean(running);
    els.refreshBtn.classList.toggle('running', Boolean(running));
    els.refreshBtn.title = running ? 'Data refresh in progress' : 'Refresh data';
  }

  async function updateRefreshStatus() {
    if (!els.refreshBtn) return false;
    try {
      const resp = await fetch('/api/refresh/status');
      if (resp.status === 401) return false;
      if (!resp.ok) return false;
      const data = await resp.json();
      setRefreshRunning(data.in_progress);
      return Boolean(data.in_progress);
    } catch (_err) {
      return false;
    }
  }

  async function triggerRefresh() {
    if (!els.refreshBtn || els.refreshBtn.disabled) return;
    els.refreshBtn.disabled = true;
    try {
      const resp = await fetch('/api/refresh', {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrfToken },
      });
      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      const data = await resp.json();
      if (resp.status === 409) {
        setRefreshRunning(true);
        showToast(data.error || 'Data refresh is already in progress.', true);
        startRefreshPolling();
      } else if (!resp.ok) {
        throw new Error(data.error || 'Could not start data refresh.');
      } else {
        setRefreshRunning(true);
        showToast('Data refresh started.');
        startRefreshPolling();
      }
    } catch (err) {
      setRefreshRunning(false);
      showToast(err.message || 'Could not start data refresh.', true);
    }
  }

  function startRefreshPolling() {
    if (refreshPollTimer) window.clearInterval(refreshPollTimer);
    refreshPollTimer = window.setInterval(async () => {
      const stillRunning = await updateRefreshStatus();
      if (!stillRunning) {
        window.clearInterval(refreshPollTimer);
        refreshPollTimer = null;
        loadErrors();
      }
    }, 3000);
  }

  function formatDateTime(iso) {
    if (!iso) return 'Unknown';
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString(undefined, {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  function formatRomanianDateTime(iso) {
    if (!iso) return 'Never';
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString('ro-RO', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'Europe/Bucharest',
      timeZoneName: 'short',
    });
  }

  function updateUnreadUi(count) {
    const n = Number(count) || 0;
    if (els.unreadBadge) {
      els.unreadBadge.textContent = String(n);
      els.unreadBadge.classList.toggle('hidden', n <= 0);
    }
    if (els.markAllBtn) {
      els.markAllBtn.disabled = n <= 0;
    }
  }

  function renderErrorCard(item) {
    const isRead = Boolean(item.is_read);
    const card = el('article', `error-card ${isRead ? 'read' : 'unread'}`);
    card.dataset.errorId = String(item.id);

    const body = el('div', 'error-body');
    const meta = el('div', 'error-meta');
    meta.appendChild(el('span', 'stage-badge', item.stage || 'refresh'));
    meta.appendChild(el('span', null, formatDateTime(item.created_at)));
    if (item.run_id) meta.appendChild(el('span', null, `Run #${item.run_id}`));
    if (item.trigger_type) meta.appendChild(el('span', null, item.trigger_type));
    if (isRead && item.read_at) {
      meta.appendChild(el('span', null, `Read ${formatDateTime(item.read_at)}`));
    }
    body.appendChild(meta);
    body.appendChild(el('p', 'error-message', item.message || 'Unknown error'));
    if (item.details) {
      body.appendChild(el('pre', 'error-details', item.details));
    }
    card.appendChild(body);

    const actions = el('div', 'error-actions');
    if (isRead) {
      actions.appendChild(el('span', 'results-meta', 'Read'));
    } else {
      const btn = el('button', 'btn btn-sm', 'Mark as read');
      btn.type = 'button';
      btn.addEventListener('click', () => markOneRead(item.id, btn));
      actions.appendChild(btn);
    }
    card.appendChild(actions);
    return card;
  }

  async function markOneRead(errorId, btn) {
    btn.disabled = true;
    try {
      const resp = await fetch(`/api/errors/${encodeURIComponent(errorId)}/read`, {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrfToken },
      });
      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      if (!resp.ok) {
        throw new Error('Could not mark error as read.');
      }
      const data = await resp.json();
      updateUnreadUi(data.unread_count);
      showToast('Error marked as read.');
      loadErrors();
    } catch (err) {
      btn.disabled = false;
      showToast(err.message || 'Failed to update error.', true);
    }
  }

  async function markAllRead() {
    els.markAllBtn.disabled = true;
    try {
      const resp = await fetch('/api/errors/read-all', {
        method: 'POST',
        headers: { 'X-CSRF-Token': csrfToken },
      });
      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      if (!resp.ok) {
        throw new Error('Could not mark all errors as read.');
      }
      const data = await resp.json();
      updateUnreadUi(data.unread_count);
      showToast(`Marked ${data.marked_count} error(s) as read.`);
      loadErrors();
    } catch (err) {
      showToast(err.message || 'Failed to mark errors as read.', true);
      loadErrors();
    }
  }

  async function loadErrors() {
    const unreadOnly = Boolean(els.unreadToggle && els.unreadToggle.checked);
    const url = unreadOnly ? '/api/errors?unread_only=1' : '/api/errors';
    try {
      const resp = await fetch(url);
      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      if (!resp.ok) {
        throw new Error(`Request failed (${resp.status})`);
      }
      const data = await resp.json();
      updateUnreadUi(data.unread_count);

      els.summary.textContent = `${data.unread_count} unread • ${data.errors.length} shown`;
      els.list.innerHTML = '';

      if (!data.errors || data.errors.length === 0) {
        const empty = el('div', 'state-card');
        empty.appendChild(
          el('h2', null, unreadOnly ? 'No unread errors' : 'No refresh errors recorded')
        );
        empty.appendChild(
          el(
            'p',
            null,
            unreadOnly
              ? 'All refresh errors have been acknowledged.'
              : 'Errors encountered during scheduled or manual store refreshes will appear here.'
          )
        );
        els.list.appendChild(empty);
        return;
      }

      const frag = document.createDocumentFragment();
      data.errors.forEach((item) => frag.appendChild(renderErrorCard(item)));
      els.list.appendChild(frag);
    } catch (err) {
      els.summary.textContent = 'Error loading list';
      els.list.innerHTML = '';
      const errCard = el('div', 'state-card');
      errCard.appendChild(el('h2', null, 'Could not load refresh errors'));
      errCard.appendChild(el('p', null, err.message || 'Please try again.'));
      els.list.appendChild(errCard);
    }
  }

  if (els.lastRefresh && els.lastRefresh.dataset.iso) {
    els.lastRefresh.textContent = formatRomanianDateTime(els.lastRefresh.dataset.iso);
  }
  if (els.unreadToggle) {
    els.unreadToggle.addEventListener('change', loadErrors);
  }
  if (els.markAllBtn) {
    els.markAllBtn.addEventListener('click', markAllRead);
  }
  if (els.refreshBtn) {
    els.refreshBtn.addEventListener('click', triggerRefresh);
    updateRefreshStatus().then((running) => {
      if (running) startRefreshPolling();
    });
  }

  loadErrors();
})();
