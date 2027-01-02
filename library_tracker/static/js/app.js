/* LibraryTracker — Main Library Client Logic */

(function () {
  'use strict';

  const boot = window.APP_BOOT || {};
  const csrfToken = boot.csrfToken || '';
  const pageSize = Number(boot.pageSize) || 25;
  const defaultSystems = Array.isArray(boot.defaultSystems)
    ? boot.defaultSystems
    : ['Nintendo Switch 2', 'Nintendo Switch'];
  const defaultActions = Array.isArray(boot.defaultActions)
    ? boot.defaultActions
    : ['Liked', 'Neutral', 'No action'];
  const defaultAvailability = Array.isArray(boot.defaultAvailability)
    ? boot.defaultAvailability
    : ['Available'];
  const defaultGameTypes = Array.isArray(boot.defaultGameTypes)
    ? boot.defaultGameTypes
    : [];
  const placeholderImg = boot.placeholderImg || '';

  const ACTION_META = {
    Liked: { emoji: '👍', label: 'Like' },
    Disliked: { emoji: '👎', label: 'Dislike' },
    Neutral: { emoji: '🤔', label: 'Neutral' },
    Bought: { emoji: '🛒', label: 'Bought' },
  };
  const ACTION_ORDER = ['Liked', 'Disliked', 'Neutral', 'Bought'];

  const els = {
    form: document.getElementById('filters-form'),
    search: document.getElementById('filter-search'),
    discounted: document.getElementById('filter-discounted'),
    demo: document.getElementById('filter-demo'),
    coop: document.getElementById('filter-coop'),
    localMp: document.getElementById('filter-local-mp'),
    addedAfter: document.getElementById('filter-added-after'),
    clearAddedAfter: document.getElementById('clear-added-after'),
    sort: document.getElementById('sort-select'),
    list: document.getElementById('games-list'),
    pagination: document.getElementById('pagination'),
    resultsMeta: document.getElementById('results-meta'),
    lastRefresh: document.getElementById('last-refresh-value'),
    unreadBadge: document.getElementById('nav-unread-badge'),
    resetBtn: document.getElementById('reset-filters-btn'),
    panel: document.getElementById('filters-panel'),
    backdrop: document.getElementById('drawer-backdrop'),
    openFiltersBtn: document.getElementById('open-filters-btn'),
    closeFiltersBtn: document.getElementById('filters-close'),
    applyCloseBtn: document.getElementById('apply-close-btn'),
    activeFilterCount: document.getElementById('active-filter-count'),
    toast: document.getElementById('toast'),
    refreshBtn: document.getElementById('refresh-data-btn'),
  };

  let currentPage = 1;
  let searchTimer = null;
  let toastTimer = null;
  let fetchController = null;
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
        loadGames();
      }
    }, 3000);
  }

  function formatDateTime(iso) {
    if (!iso) return 'Never';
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

  function formatShortDate(iso) {
    if (!iso) return '';
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleDateString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    });
  }

  function formatPrice(value, currency) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return null;
    const num = Number(value);
    const code = currency || 'EUR';
    try {
      return new Intl.NumberFormat(undefined, {
        style: 'currency',
        currency: code,
      }).format(num);
    } catch (_err) {
      return `${num.toFixed(2)} ${code}`;
    }
  }

  function formatCategory(cat) {
    return String(cat || '')
      .replace(/_/g, ' ')
      .replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function formatRefreshDateTime(iso) {
    if (!iso) return 'Never';
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Europe/Bucharest',
      day: '2-digit',
      month: 'short',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(dt);
    const part = (type) => parts.find((item) => item.type === type)?.value || '';
    return `${part('day')} ${part('month')} ${part('hour')}:${part('minute')}`;
  }

  function updateLastRefreshDisplay(iso) {
    if (!els.lastRefresh) return;
    els.lastRefresh.dataset.iso = iso || '';
    els.lastRefresh.textContent = formatRefreshDateTime(iso);
  }

  function updateUnreadBadge(count) {
    if (!els.unreadBadge) return;
    const n = Number(count) || 0;
    els.unreadBadge.textContent = String(n);
    els.unreadBadge.classList.toggle('hidden', n <= 0);
  }

  function getCheckedValues(name) {
    return Array.from(
      els.form.querySelectorAll(`input[name="${name}"]:checked`)
    ).map((input) => input.value);
  }

  function setCheckedValues(name, values) {
    const allowed = new Set(values);
    els.form.querySelectorAll(`input[name="${name}"]`).forEach((input) => {
      input.checked = allowed.has(input.value);
    });
  }

  function hasAnyCheckboxes(name) {
    return els.form.querySelectorAll(`input[name="${name}"]`).length > 0;
  }

  function buildParams() {
    const params = new URLSearchParams();
    const q = els.search.value.trim();
    if (q) params.set('q', q);

    if (els.discounted.checked) params.set('discounted', '1');
    if (els.demo.checked) params.set('demo', '1');
    if (els.coop.checked) params.set('coop', '1');
    if (els.localMp.checked) params.set('local_mp', '1');
    if (els.addedAfter.value) params.set('added_after', els.addedAfter.value);

    if (hasAnyCheckboxes('systems')) {
      const systems = getCheckedValues('systems');
      if (systems.length > 0) {
        systems.forEach((s) => params.append('systems', s));
      } else {
        params.set('systems_explicit', '1');
      }
    }

    const genres = getCheckedValues('genres');
    genres.forEach((g) => params.append('genres', g));

    if (hasAnyCheckboxes('game_types')) {
      const gameTypes = getCheckedValues('game_types');
      if (gameTypes.length === 0) {
        params.set('game_types_explicit', '1');
      } else {
        const selected = gameTypes.slice().sort().join('|');
        const defaults = defaultGameTypes.slice().sort().join('|');
        if (selected !== defaults) {
          gameTypes.forEach((gameType) => params.append('game_types', gameType));
        }
      }
    }

    const actions = getCheckedValues('actions');
    if (actions.length > 0) {
      actions.forEach((a) => params.append('actions', a));
    } else {
      params.set('actions_explicit', '1');
    }

    const availability = getCheckedValues('availability');
    if (availability.length > 0) {
      availability.forEach((value) => params.append('availability', value));
    } else {
      params.set('availability_explicit', '1');
    }

    params.set('sort', els.sort.value || 'discount_desc');
    params.set('page', String(currentPage));
    params.set('page_size', String(pageSize));
    return params;
  }

  function updateMobileFilterBadge() {
    if (!els.activeFilterCount) return;
    let count = 0;
    if (els.search.value.trim()) count += 1;
    if (els.addedAfter.value) count += 1;
    if (els.discounted.checked) count += 1;
    if (els.demo.checked) count += 1;
    if (els.coop.checked) count += 1;
    if (els.localMp.checked) count += 1;
    count += getCheckedValues('genres').length;

    const gameTypes = getCheckedValues('game_types').slice().sort().join('|');
    const defGameTypes = defaultGameTypes.slice().sort().join('|');
    if (hasAnyCheckboxes('game_types') && gameTypes !== defGameTypes) count += 1;

    const systems = getCheckedValues('systems').slice().sort().join('|');
    const defSys = defaultSystems.slice().sort().join('|');
    if (hasAnyCheckboxes('systems') && systems !== defSys) count += 1;

    const actions = getCheckedValues('actions').slice().sort().join('|');
    const defAct = defaultActions.slice().sort().join('|');
    if (actions !== defAct) count += 1;

    const availability = getCheckedValues('availability').slice().sort().join('|');
    const defAvailability = defaultAvailability.slice().sort().join('|');
    if (availability !== defAvailability) count += 1;

    els.activeFilterCount.textContent = count > 0 ? `(${count})` : '';
  }

  function hydrateFromUrl() {
    const params = new URLSearchParams(window.location.search);
    if (params.has('q')) els.search.value = params.get('q') || '';
    if (params.get('discounted') === '1') els.discounted.checked = true;
    if (params.get('demo') === '1') els.demo.checked = true;
    if (params.get('coop') === '1') els.coop.checked = true;
    if (params.get('local_mp') === '1') els.localMp.checked = true;
    if (params.has('added_after')) els.addedAfter.value = params.get('added_after') || '';

    if (params.has('systems')) {
      setCheckedValues('systems', params.getAll('systems'));
    } else if (params.get('systems_explicit') === '1') {
      setCheckedValues('systems', []);
    }

    if (params.has('genres')) {
      setCheckedValues('genres', params.getAll('genres'));
    }

    if (params.has('game_types')) {
      setCheckedValues('game_types', params.getAll('game_types'));
    } else if (params.get('game_types_explicit') === '1') {
      setCheckedValues('game_types', []);
    }

    if (params.has('actions')) {
      setCheckedValues('actions', params.getAll('actions'));
    } else if (params.get('actions_explicit') === '1') {
      setCheckedValues('actions', []);
    }

    if (params.has('availability')) {
      setCheckedValues('availability', params.getAll('availability'));
    } else if (params.get('availability_explicit') === '1') {
      setCheckedValues('availability', []);
    }

    if (params.has('sort')) {
      const sortVal = params.get('sort');
      if (Array.from(els.sort.options).some((opt) => opt.value === sortVal)) {
        els.sort.value = sortVal;
      }
    }

    const pageParam = parseInt(params.get('page') || '1', 10);
    if (!Number.isNaN(pageParam) && pageParam > 0) currentPage = pageParam;
    if (els.clearAddedAfter) {
      els.clearAddedAfter.disabled = !els.addedAfter.value;
    }
  }

  function resetFilters() {
    els.search.value = '';
    els.discounted.checked = false;
    els.demo.checked = false;
    els.coop.checked = false;
    els.localMp.checked = false;
    els.addedAfter.value = '';
    if (els.clearAddedAfter) els.clearAddedAfter.disabled = true;
    setCheckedValues('systems', defaultSystems);
    setCheckedValues('genres', []);
    setCheckedValues('game_types', defaultGameTypes);
    setCheckedValues('actions', defaultActions);
    setCheckedValues('availability', defaultAvailability);
    els.sort.value = 'discount_desc';
    currentPage = 1;
    loadGames();
  }

  function openDrawer() {
    els.panel.classList.add('open');
    els.backdrop.classList.add('open');
    document.body.style.overflow = 'hidden';
  }

  function closeDrawer() {
    els.panel.classList.remove('open');
    els.backdrop.classList.remove('open');
    document.body.style.overflow = '';
  }

  function renderGameCard(game) {
    const card = el('article', 'game-card');
    card.dataset.fsId = game.fs_id;

    // Artwork
    const media = el('button', 'game-media');
    media.type = 'button';
    media.setAttribute('aria-label', `Show extra information for ${game.title}`);
    media.setAttribute('aria-expanded', 'false');
    const img = el('img');
    img.src = game.image_url || placeholderImg;
    img.alt = game.title;
    img.loading = 'lazy';
    img.addEventListener('error', () => {
      if (placeholderImg && img.src !== placeholderImg) {
        img.src = placeholderImg;
      }
    });
    media.appendChild(img);
    card.appendChild(media);

    // Content column
    const content = el('div', 'game-content');

    // Top: title (the card link opens the game in the store)
    const top = el('div', 'game-top');
    const titleGroup = el('div', 'game-title-group');
    const titleHeading = el('h2', 'game-title');
    const cardLink = el('a', 'game-card-link', game.title);
    cardLink.href = game.store_url || '#';
    cardLink.target = '_blank';
    cardLink.rel = 'noopener noreferrer';
    titleHeading.appendChild(cardLink);
    titleGroup.appendChild(titleHeading);
    top.appendChild(titleGroup);
    content.appendChild(top);

    // Row 1: Playable on (Switch 2 distinguished) | Launch date | Categories
    const row1 = el('div', 'meta-row platform-date-row');
    const platformDateGroup = el('div', 'platform-date-group');
    if (Array.isArray(game.systems) && game.systems.length > 0) {
      const sysItem = el('div', 'meta-item');
      sysItem.classList.add('platform-item');
      const badges = el('div', 'system-badges');
      game.systems.forEach((sys) => {
        let cls = 'sys-badge';
        if (sys === 'Nintendo Switch 2') cls += ' switch2';
        else if (sys === 'Nintendo Switch') cls += ' switch';
        badges.appendChild(el('span', cls, sys));
      });
      if (game.game_type === 'DLC') {
        badges.appendChild(el('span', 'sys-badge dlc', 'DLC'));
      }
      sysItem.appendChild(badges);
      platformDateGroup.appendChild(sysItem);
    }

    if (game.launch_date) {
      const dateItem = el('div', 'meta-item');
      dateItem.classList.add('launch-date-item');
      dateItem.appendChild(el('span', null, game.launch_date));
      platformDateGroup.appendChild(dateItem);
    }

    if (platformDateGroup.childNodes.length > 0) row1.appendChild(platformDateGroup);
    if (Array.isArray(game.categories) && game.categories.length > 0) {
      const catItem = el('div', 'meta-item');
      catItem.classList.add('categories-item');
      catItem.appendChild(el('span', 'cat-list', game.categories.map(formatCategory).join(', ')));
      row1.appendChild(catItem);
    }
    if (row1.childNodes.length > 0) content.appendChild(row1);

    // Price block (bold and larger than other fields)
    const priceRow = el('div', 'price-row');
    if (game.has_active_discount && game.discount_price !== null) {
      if (game.regular_price !== null) {
        priceRow.appendChild(
          el('span', 'price-regular-strike', formatPrice(game.regular_price, game.price_currency))
        );
      }
      priceRow.appendChild(
        el('span', 'price-current discounted', formatPrice(game.discount_price, game.price_currency))
      );
      if (game.discount_percent !== null && game.discount_percent !== undefined) {
        const pctRounded = Math.round(Number(game.discount_percent));
        priceRow.appendChild(el('span', 'discount-badge', `-${pctRounded}%`));
      }
      if (game.discount_end_at) {
        const untilText = `Until ${formatShortDate(game.discount_end_at)}`;
        const untilNode = el('span', 'discount-until', untilText);
        untilNode.title = `Discount ends: ${formatDateTime(game.discount_end_at)}`;
        priceRow.appendChild(untilNode);
      }
    } else if (game.regular_price !== null) {
      priceRow.appendChild(
        el('span', 'price-current', formatPrice(game.regular_price, game.price_currency))
      );
    } else if (game.current_price !== null) {
      priceRow.appendChild(
        el('span', 'price-current', formatPrice(game.current_price, game.price_currency))
      );
    } else {
      priceRow.appendChild(el('span', 'price-current unavailable', 'Price unavailable'));
    }
    content.appendChild(priceRow);

    // Description (product_catalog_description_s)
    if (game.description) {
      content.appendChild(el('p', 'game-description', game.description));
    }

    // Row 2: Publisher | PEGI X | Co-op | Single System (X-Y) | Local Wireless (X-Y) | Online (X-Y)
    const row2 = el('div', 'meta-row');
    if (game.is_available === false) {
      row2.appendChild(el('span', 'meta-pill unavailable', 'Unavailable at source'));
    }
    if (game.publisher) {
      const pubItem = el('div', 'meta-item');
      pubItem.appendChild(el('span', null, game.publisher));
      row2.appendChild(pubItem);
    }
    if (game.pegi) {
      row2.appendChild(el('span', 'meta-pill pegi', game.pegi));
    }
    if (game.coop_play) {
      row2.appendChild(el('span', 'meta-pill coop', 'Co-op'));
    }
    if (game.single_system) {
      row2.appendChild(el('span', 'meta-pill', game.single_system));
    }
    if (game.local_wireless) {
      row2.appendChild(el('span', 'meta-pill', game.local_wireless));
    }
    if (game.online) {
      row2.appendChild(el('span', 'meta-pill', game.online));
    }
    if (row2.childNodes.length > 0) content.appendChild(row2);

    // Demo indicator
    if (game.demo_available) {
      const demoRow = el('div', 'meta-row');
      demoRow.appendChild(el('span', 'meta-pill demo', 'Demo available'));
      content.appendChild(demoRow);
    }

    // Bottom: clickable action buttons (above stretched link) + store link hint
    const bottom = el('div', 'game-bottom');
    const actionBar = el('div', 'action-bar');
    actionBar.setAttribute('role', 'group');
    actionBar.setAttribute('aria-label', `Actions for ${game.title}`);

    ACTION_ORDER.forEach((actionKey) => {
      const meta = ACTION_META[actionKey];
      const btn = el('button', 'action-btn', `${meta.emoji} ${meta.label}`);
      btn.type = 'button';
      btn.dataset.action = actionKey;
      const isActive = actionKey === 'Bought' ? Boolean(game.bought) : game.user_action === actionKey;
      if (isActive) btn.classList.add('active');
      btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
      btn.addEventListener('click', (event) => {
        event.preventDefault();
        event.stopPropagation();
        handleActionClick(game, actionKey, card);
      });
      actionBar.appendChild(btn);
    });

    bottom.appendChild(actionBar);
    bottom.appendChild(el('span', 'store-hint', 'Open in Store ↗'));
    content.appendChild(bottom);

    const infoPanel = el('div', 'game-info-panel');
    infoPanel.hidden = true;
    infoPanel.id = `game-info-${game.fs_id}`;
    media.setAttribute('aria-controls', infoPanel.id);
    const infoList = el('dl', 'game-info-list');
    const addInfoItem = (label, value) => {
      if (value === undefined || value === null || value === '') return;
      const item = el('div', 'game-info-item');
      item.appendChild(el('dt', null, label));
      item.appendChild(el('dd', null, value));
      infoList.appendChild(item);
    };

    addInfoItem('Added to library', formatRomanianDateTime(game.added_at));
    addInfoItem(
      'Lowest recorded price',
      formatPrice(game.lowest_price, game.price_currency) || 'Not recorded'
    );
    if (game.price_checked_at) {
      addInfoItem('Last price check', formatRomanianDateTime(game.price_checked_at));
    }
    if (game.nsuid) addInfoItem('Store ID', game.nsuid);
    if (game.developer) addInfoItem('Developer', game.developer);
    if (game.game_type) addInfoItem('Game type', game.game_type);
    if (game.source_change_date) {
      addInfoItem('Source last changed', formatRomanianDateTime(game.source_change_date));
    }
    if (game.digital_version !== null) {
      addInfoItem('Digital version', game.digital_version ? 'Yes' : 'No');
    }
    if (game.physical_version !== null) {
      addInfoItem('Physical version', game.physical_version ? 'Yes' : 'No');
    }
    if (game.is_available !== undefined) {
      addInfoItem(
        'Availability',
        game.is_available ? 'Available at source' : 'Unavailable at source'
      );
    }
    infoPanel.appendChild(infoList);
    media.addEventListener('click', (event) => {
      event.preventDefault();
      event.stopPropagation();
      infoPanel.hidden = !infoPanel.hidden;
      const isExpanded = !infoPanel.hidden;
      media.setAttribute('aria-expanded', String(isExpanded));
      media.setAttribute(
        'aria-label',
        `${isExpanded ? 'Hide' : 'Show'} extra information for ${game.title}`
      );
    });
    content.appendChild(infoPanel);

    card.appendChild(content);
    return card;
  }

  async function handleActionClick(game, clickedAction, card) {
    const buttons = card.querySelectorAll('.action-btn');
    buttons.forEach((b) => {
      b.disabled = true;
    });

    const isActive = clickedAction === 'Bought' ? Boolean(game.bought) : game.user_action === clickedAction;
    const nextAction = isActive ? null : clickedAction;

    try {
      const resp = await fetch(`/api/games/${encodeURIComponent(game.fs_id)}/action`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrfToken,
        },
        body: JSON.stringify({ action: nextAction, action_key: clickedAction }),
      });

      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.error || 'Could not save action.');
      }

      const data = await resp.json();
      game.user_action = data.user_action;
      game.bought = Boolean(data.bought);

      buttons.forEach((b) => {
        const active = b.dataset.action === 'Bought'
          ? game.bought
          : b.dataset.action === game.user_action;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', active ? 'true' : 'false');
      });

      const currentAction = clickedAction === 'Bought'
        ? (game.bought ? 'Bought' : null)
        : game.user_action;
      showToast(
        currentAction
          ? `${game.title}: marked as ${currentAction}`
          : `${game.title}: action cleared`
      );

      // Refresh the list if the updated game no longer satisfies the action filter.
      const selectedActions = getCheckedValues('actions');
      const resultingActions = [
        game.user_action,
        game.bought ? 'Bought' : null,
      ].filter(Boolean);
      if (resultingActions.length === 0) resultingActions.push('No action');
      const stillMatchesActionFilter = selectedActions.length > 0
        && resultingActions.some((action) => selectedActions.includes(action));
      if (!stillMatchesActionFilter) {
        loadGames();
      }
    } catch (err) {
      showToast(err.message || 'Failed to update action.', true);
    } finally {
      buttons.forEach((b) => {
        b.disabled = false;
      });
    }
  }

  function renderPagination(page, totalPages, total) {
    els.pagination.innerHTML = '';
    if (total === 0 || totalPages <= 1) return;

    const firstBtn = el('button', 'btn btn-sm', '« First');
    firstBtn.type = 'button';
    firstBtn.disabled = page <= 1;
    firstBtn.addEventListener('click', () => {
      currentPage = 1;
      loadGames(true);
    });

    const prevBtn = el('button', 'btn btn-sm', '‹ Prev');
    prevBtn.type = 'button';
    prevBtn.disabled = page <= 1;
    prevBtn.addEventListener('click', () => {
      currentPage = Math.max(1, page - 1);
      loadGames(true);
    });

    const info = el('span', 'page-info', `Page ${page} of ${totalPages}`);

    const nextBtn = el('button', 'btn btn-sm', 'Next ›');
    nextBtn.type = 'button';
    nextBtn.disabled = page >= totalPages;
    nextBtn.addEventListener('click', () => {
      currentPage = Math.min(totalPages, page + 1);
      loadGames(true);
    });

    const lastBtn = el('button', 'btn btn-sm', 'Last »');
    lastBtn.type = 'button';
    lastBtn.disabled = page >= totalPages;
    lastBtn.addEventListener('click', () => {
      currentPage = totalPages;
      loadGames(true);
    });

    els.pagination.append(firstBtn, prevBtn, info, nextBtn, lastBtn);
  }

  async function loadGames(scrollTop = false) {
    updateMobileFilterBadge();
    const params = buildParams();

    // Persist filters/sort/page cleanly in URL
    const shareUrl = `${window.location.pathname}?${params.toString()}`;
    window.history.replaceState(null, '', shareUrl);

    if (fetchController) fetchController.abort();
    fetchController = new AbortController();

    els.resultsMeta.textContent = 'Loading...';

    try {
      const resp = await fetch(`/api/games?${params.toString()}`, {
        signal: fetchController.signal,
      });

      if (resp.status === 401) {
        window.location.href = '/login';
        return;
      }
      if (!resp.ok) {
        throw new Error(`Request failed (${resp.status})`);
      }

      const data = await resp.json();
      currentPage = data.page;
      updateLastRefreshDisplay(data.last_games_refresh_at);
      updateUnreadBadge(data.unread_errors);

      const startIdx = data.total === 0 ? 0 : (data.page - 1) * data.page_size + 1;
      const endIdx = Math.min(data.total, data.page * data.page_size);
      els.resultsMeta.textContent =
        data.total === 0
          ? '0 games match'
          : `${startIdx}–${endIdx} of ${data.total.toLocaleString()}`;

      els.list.innerHTML = '';
      if (!data.games || data.games.length === 0) {
        const empty = el('div', 'state-card');
        empty.appendChild(el('h2', null, 'No games match your filters'));
        empty.appendChild(
          el(
            'p',
            null,
            'Try adjusting your search, platforms, genres, game types, or action checkboxes.'
          )
        );
        const btn = el('button', 'btn btn-primary btn-sm', 'Reset Filters');
        btn.type = 'button';
        btn.addEventListener('click', resetFilters);
        empty.appendChild(btn);
        els.list.appendChild(empty);
      } else {
        const frag = document.createDocumentFragment();
        data.games.forEach((game) => frag.appendChild(renderGameCard(game)));
        els.list.appendChild(frag);
      }

      renderPagination(data.page, data.total_pages, data.total);
      if (scrollTop) window.scrollTo({ top: 0, behavior: 'smooth' });
    } catch (err) {
      if (err.name === 'AbortError') return;
      els.resultsMeta.textContent = 'Error loading games';
      els.list.innerHTML = '';
      const errCard = el('div', 'state-card');
      errCard.appendChild(el('h2', null, 'Could not load games'));
      errCard.appendChild(el('p', null, err.message || 'Please refresh the page and try again.'));
      els.list.appendChild(errCard);
    }
  }

  // Event bindings
  if (els.lastRefresh && els.lastRefresh.dataset.iso) {
    updateLastRefreshDisplay(els.lastRefresh.dataset.iso);
  }

  els.form.addEventListener('submit', (event) => {
    event.preventDefault();
    currentPage = 1;
    loadGames();
  });

  els.form.addEventListener('change', (event) => {
    if (event.target === els.search) return;
    if (event.target === els.addedAfter && els.clearAddedAfter) {
      els.clearAddedAfter.disabled = !els.addedAfter.value;
    }
    currentPage = 1;
    loadGames();
  });

  if (els.clearAddedAfter) {
    els.clearAddedAfter.addEventListener('click', () => {
      els.addedAfter.value = '';
      els.clearAddedAfter.disabled = true;
      currentPage = 1;
      loadGames();
    });
  }

  els.search.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      currentPage = 1;
      loadGames();
    }, 260);
  });

  els.sort.addEventListener('change', () => {
    currentPage = 1;
    loadGames();
  });

  els.resetBtn.addEventListener('click', resetFilters);
  if (els.refreshBtn) {
    els.refreshBtn.addEventListener('click', triggerRefresh);
  }

  if (els.openFiltersBtn) els.openFiltersBtn.addEventListener('click', openDrawer);
  if (els.closeFiltersBtn) els.closeFiltersBtn.addEventListener('click', closeDrawer);
  if (els.applyCloseBtn) els.applyCloseBtn.addEventListener('click', closeDrawer);
  if (els.backdrop) els.backdrop.addEventListener('click', closeDrawer);

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && els.panel.classList.contains('open')) {
      closeDrawer();
    }
  });

  hydrateFromUrl();
  loadGames();
  if (els.refreshBtn) {
    updateRefreshStatus().then((running) => {
      if (running) startRefreshPolling();
    });
  }
})();
