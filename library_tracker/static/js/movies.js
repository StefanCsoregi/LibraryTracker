(() => {
  "use strict";
  const boot = window.MOVIE_BOOT || {};
  const form = document.getElementById("filters-form");
  const searchInput = document.getElementById("show-search");
  const list = document.getElementById("shows-list");
  const count = document.getElementById("shows-count");
  const pageLabel = document.getElementById("shows-page");
  const previous = document.getElementById("shows-prev");
  const next = document.getElementById("shows-next");
  const panel = document.getElementById("filters-panel");
  const backdrop = document.getElementById("drawer-backdrop");
  const activeFilterCount = document.getElementById("active-filter-count");
  const toast = document.getElementById("toast");
  const ACTIONS = [
    { action: "Like", icon: "👍", label: "Like" },
    { action: "Private like", icon: "", label: "Like" },
    { action: "Dislike", icon: "👎", label: "Dislike" },
    { action: "Neutral", icon: "😐", label: "Neutral" },
    { action: "Save for later", icon: "🔖", label: "Later" },
    { action: "Seen", icon: "👁", label: "Seen" }
  ];
  let page = 1;
  let totalPages = 1;
  let actionTypes = ACTIONS;
  let filterOptionsLoaded = false;
  let searchTimer = null;
  let filterTimer = null;
  let toastTimer = null;
  let activeRequestController = null;
  let requestSequence = 0;
  const initialParams = new URLSearchParams(window.location.search);
  let reloadAfterOptions = false;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function createIncognitoIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "20");
    svg.setAttribute("height", "20");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const hat = document.createElementNS(svg.namespaceURI, "path");
    hat.setAttribute("d", "M4 13.5c.5-4.2 3.4-7 8-7s7.5 2.8 8 7H4Z M2.5 13.5h19");
    const glasses = document.createElementNS(svg.namespaceURI, "path");
    glasses.setAttribute("d", "M4 15h6l1 3h2l1-3h6 M4 15v2.5c0 1 1 1.5 3 1.5s3-.5 3-1.5V15 M14 15v2.5c0 1 1 1.5 3 1.5s3-.5 3-1.5V15");
    svg.append(hat, glasses);
    return svg;
  }

  function checkedValues(name) {
    return Array.from(form.querySelectorAll('input[name="' + name + '"]:checked')).map(input => input.value);
  }

  function allValues(name) {
    return Array.from(form.querySelectorAll('input[name="' + name + '"]')).map(input => input.value);
  }

  function addFilterGroup(containerId, name, options, providerMode = false) {
    const container = document.getElementById(containerId);
    container.replaceChildren();
    if (!options.length) {
      container.append(el("span", "results-meta", "No options indexed yet."));
      if (name === "genres" || name === "age_ratings") {
        const toolbar = document.querySelector('[data-filter-select="' + name + '"]')?.parentElement;
        if (toolbar) toolbar.hidden = true;
      }
      return;
    }
    for (const option of options) {
      const label = el("label", "check-item");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.name = name;
      input.value = option.value;
      input.checked = true;
      const text = el("span", providerMode ? "provider-filter-label" : "", "");
      if (providerMode && option.logo) {
        const logo = document.createElement("img");
        logo.src = option.logo;
        logo.alt = "";
        logo.loading = "lazy";
        logo.className = "provider-filter-logo";
        logo.onerror = () => logo.remove();
        text.append(logo);
      }
      text.append(document.createTextNode(option.name || option.value));
      label.append(input, text);
      container.append(label);
    }
    if (name === "genres" || name === "age_ratings") {
      const toolbar = document.querySelector('[data-filter-select="' + name + '"]')?.parentElement;
      if (toolbar) toolbar.hidden = !options.length;
    }
  }

  function hydrateFilterOptions(options) {
    if (filterOptionsLoaded) return;
    addFilterGroup("filter-genres", "genres", options.genres || []);
    addFilterGroup("filter-providers", "providers", options.providers || [], true);
    addFilterGroup("filter-age-ratings", "age_ratings", options.age_ratings || []);
    for (const name of ["genres", "providers", "age_ratings"]) {
      if (initialParams.has(name) || initialParams.get(name + "_explicit") === "1") {
        const selected = new Set(initialParams.getAll(name));
        form.querySelectorAll('input[name="' + name + '"]').forEach(input => {
          input.checked = selected.has(input.value);
        });
        reloadAfterOptions = true;
      }
    }
    filterOptionsLoaded = true;
  }

  function posterUrl(imageSet) {
    if (!imageSet || typeof imageSet !== "object") return "";
    const preferred = imageSet.verticalPoster || imageSet.horizontalPoster || imageSet;
    if (typeof preferred === "string") return preferred;
    if (preferred && typeof preferred === "object") {
      for (const value of Object.values(preferred)) {
        if (typeof value === "string" && /^https?:\/\//i.test(value)) return value;
        if (value && typeof value === "object") {
          const nested = posterUrl(value);
          if (nested) return nested;
        }
      }
    }
    return "";
  }

  function normalizeProviderKey(value) {
    return String(value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  }

  function getCountryProviders(show) {
    const streaming = show.streaming_options || {};
    const options = streaming[show.country || boot.defaultCountry] || [];
    const configured = new Set((boot.configuredProviders || []).map(normalizeProviderKey));
    const aliasToCanonical = new Map();
    for (const [canonical, aliases] of Object.entries(boot.providerAliases || {})) {
      for (const alias of [canonical, ...(aliases || [])]) aliasToCanonical.set(normalizeProviderKey(alias), canonical);
    }
    const seen = new Set();
    return (Array.isArray(options) ? options : []).filter(option => {
      const service = option && option.service;
      if (!service) return false;
      const serviceKey = normalizeProviderKey(service.name || service.id);
      const canonical = aliasToCanonical.get(serviceKey);
      if (configured.size && (!canonical || !configured.has(normalizeProviderKey(canonical)))) return false;
      const key = String(service.id || service.name || "");
      if (!key || seen.has(key)) return false;
      seen.add(key);
      option._providerLink = option.link || option.url || service.link || service.url || "";
      return true;
    }).map(option => ({ ...option.service, providerLink: option._providerLink }));
  }

  function normalizeAgeRating(value) {
    const raw = String(value || "").trim().toUpperCase();
    const compact = raw.replace(/[^A-Z0-9]/g, "");
    if (compact === "UNRATED") return "Unrated";
    if (compact === "AG") return "AG";
    if (compact === "AP") return "AP";
    const digits = raw.replace(/[^0-9]/g, "");
    return digits || raw.replace(/[^A-Z0-9]/g, "");
  }

  function getAgeRating(show) {
    const country = String(show.country || boot.defaultCountry || "").toUpperCase();
    for (const item of (Array.isArray(show.age_ratings) ? show.age_ratings : [])) {
      if (!item || String(item.country || "").toUpperCase() !== country) continue;
      if (item.rating) return normalizeAgeRating(item.rating);
      const releases = Array.isArray(item.releases) ? item.releases : [];
      const certification = releases.find(release => release && release.certification);
      if (certification) return normalizeAgeRating(certification.certification);
    }
    return "";
  }

  function tmdbUrl(show) {
    if (show.tmdb_id) {
      return "https://www.themoviedb.org/" + (show.show_type === "series" ? "tv/" : "movie/") + encodeURIComponent(show.tmdb_id);
    }
    return "https://www.themoviedb.org/search?query=" + encodeURIComponent(show.title || "");
  }

  function renderShows(shows) {
    list.replaceChildren();
    if (!shows.length) {
      const empty = el("div", "state-card");
      empty.append(el("h2", null, "No movies or series match your filters"));
      empty.append(el("p", null, "Try adjusting your search or filters."));
      const reset = el("button", "btn btn-primary btn-sm", "Reset Filters");
      reset.type = "button";
      reset.addEventListener("click", resetFilters);
      empty.append(reset);
      list.append(empty);
      return;
    }
    const fragment = document.createDocumentFragment();
    for (const show of shows) {
      const card = el("article", "show-card");
      const cardLink = document.createElement("a");
      cardLink.className = "show-card-link";
      cardLink.href = tmdbUrl(show);
      cardLink.target = "_blank";
      cardLink.rel = "noopener noreferrer";
      cardLink.setAttribute("aria-label", "View " + (show.title || "title") + " on TMDB");

      const media = el("div", "show-card-media");
      const poster = document.createElement("img");
      poster.className = "show-poster";
      poster.alt = "";
      poster.loading = "lazy";
      poster.src = posterUrl(show.image_set) || "/static/img/placeholder.svg";
      media.append(poster);

      const providers = el("div", "show-providers");
      const providerRows = getCountryProviders(show);
      if (providerRows.length) {
        for (const provider of providerRows) {
          if (provider.logo) {
            const logo = document.createElement("img");
            logo.src = provider.logo;
            logo.alt = provider.name || "Streaming provider";
            logo.title = provider.name || "";
            logo.loading = "lazy";
            logo.onerror = () => {
              const fallback = el("span", "provider-name", provider.name || provider.id);
              if (provider.providerLink) {
                const link = el("a", "provider-card-link");
                link.href = provider.providerLink;
                link.target = "_blank";
                link.rel = "noopener noreferrer";
                link.title = provider.name || "";
                link.append(fallback);
                logo.replaceWith(link);
              } else logo.replaceWith(fallback);
            };
            if (provider.providerLink) {
              const link = el("a", "provider-card-link");
              link.href = provider.providerLink;
              link.target = "_blank";
              link.rel = "noopener noreferrer";
              link.title = provider.name || "";
              link.append(logo);
              providers.append(link);
            } else providers.append(logo);
          } else {
            const fallback = el("span", "provider-name", provider.name || provider.id);
            if (provider.providerLink) {
              const link = el("a", "provider-card-link");
              link.href = provider.providerLink;
              link.target = "_blank";
              link.rel = "noopener noreferrer";
              link.title = provider.name || "";
              link.append(fallback);
              providers.append(link);
            } else providers.append(fallback);
          }
        }
      }
      if (providerRows.length) media.append(providers);

      const body = el("div", "show-card-body");
      const title = el("h2", "show-title", show.title || "Untitled");
      const year = show.show_type === "series"
        ? (show.first_air_year || show.release_year || "")
        : (show.release_year || "");
      const endYear = show.show_type === "series" && show.last_air_year && show.last_air_year !== year
        ? "–" + show.last_air_year : "";
      const runtime = Number(show.runtime);
      const details = [
        show.show_type === "series" ? "Series" : "Movie",
        year ? String(year) + endYear : "",
        Number.isFinite(runtime) && runtime > 0
          ? (show.show_type === "series" ? runtime + " min/episode" : runtime + " min") : ""
      ].filter(Boolean);
      const meta = el("div", "results-meta", details.join(" · "));
      const badges = el("div", "show-badges");
      if (!show.is_available) badges.append(el("span", "show-status off", "Unavailable"));
      const ageRating = getAgeRating(show);
      if (ageRating) badges.append(el("span", "show-age-rating", ageRating));

      const originalTitle = el("p", "results-meta");
      if (show.original_title && show.original_title !== show.title) {
        originalTitle.textContent = "Original title: " + show.original_title;
      }
      const genres = el("div", "show-genres");
      const genreNames = [...new Set((Array.isArray(show.genres) ? show.genres : [])
        .map(genre => typeof genre === "string" ? genre : genre && genre.name)
        .filter(Boolean))];
      for (const genre of genreNames) genres.append(el("span", "show-genre", genre));

      const overview = el("p", "show-overview", show.overview || "No description available.");
      const actions = el("div", "show-actions");
      const current = new Set((show.actions || []).map(item => item.action));
      for (const definition of actionTypes) {
        const button = el("button", "show-action" + (current.has(definition.action) ? " active" : ""));
        button.type = "button";
        button.dataset.showId = show.show_id;
        button.dataset.action = definition.action;
        button.title = definition.label;
        button.setAttribute("aria-label", definition.label);
        button.setAttribute("aria-pressed", current.has(definition.action) ? "true" : "false");
        const actionIcon = el("span", "show-action-icon");
        if (definition.action === "Private like") actionIcon.append(createIncognitoIcon());
        else actionIcon.textContent = definition.icon;
        button.append(actionIcon, el("span", "show-action-label", definition.label));
        actions.append(button);
      }

      body.append(title, meta);
      if (badges.childNodes.length) body.append(badges);
      if (originalTitle.textContent) body.append(originalTitle);
      if (genreNames.length) body.append(genres);
      body.append(overview, actions);
      card.append(cardLink, media, body);
      fragment.append(card);
    }
    list.append(fragment);
  }

  function buildParams() {
    const params = new URLSearchParams();
    if (searchInput.value.trim()) params.set("q", searchInput.value.trim());
    const groups = ["types", "availability", "actions", "genres", "providers", "age_ratings"];
    for (const name of groups) {
      const available = allValues(name);
      if (!available.length) continue;
      const selected = checkedValues(name);
      // Selecting every available option means this category is unrestricted.
      // Omitting it also keeps titles with missing metadata in the results.
      if (["genres", "providers", "age_ratings"].includes(name)
          && selected.length === available.length) continue;
      if (selected.length) selected.forEach(value => params.append(name, value));
      else params.set(name + "_explicit", "1");
    }
    params.set("page", String(page));
    return params;
  }

  function updateActiveFilterCount() {
    if (!activeFilterCount) return;
    let active = searchInput.value.trim() ? 1 : 0;
    const defaults = {
      types: boot.defaultTypes || ["movie"],
      availability: boot.defaultAvailability || ["available"],
      actions: boot.defaultActions || ["No action"]
    };
    for (const [name, values] of Object.entries(defaults)) {
      const selected = checkedValues(name).slice().sort().join("|");
      if (selected !== values.slice().sort().join("|")) active += 1;
    }
    for (const name of ["genres", "providers", "age_ratings"]) {
      if (checkedValues(name).length !== allValues(name).length) active += 1;
    }
    activeFilterCount.textContent = active ? "(" + active + ")" : "";
  }

  function resetFilters() {
    searchInput.value = "";
    const defaults = {
      types: boot.defaultTypes || ["movie"],
      availability: boot.defaultAvailability || ["available"],
      actions: boot.defaultActions || ["No action"]
    };
    for (const [name, values] of Object.entries(defaults)) {
      const selected = new Set(values);
      form.querySelectorAll('input[name="' + name + '"]').forEach(input => { input.checked = selected.has(input.value); });
    }
    for (const name of ["genres", "providers", "age_ratings"]) {
      form.querySelectorAll('input[name="' + name + '"]').forEach(input => { input.checked = true; });
    }
    page = 1;
    loadShows();
  }

  function openDrawer() {
    panel.classList.add("open");
    backdrop.classList.add("open");
    document.body.style.overflow = "hidden";
  }

  function closeDrawer() {
    panel.classList.remove("open");
    backdrop.classList.remove("open");
    document.body.style.overflow = "";
  }

  function showToast(message, isError = false) {
    toast.textContent = message;
    toast.classList.toggle("error", Boolean(isError));
    toast.classList.add("visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("visible"), 2500);
  }

  function scheduleLoadShows(delay = 140) {
    window.clearTimeout(filterTimer);
    filterTimer = window.setTimeout(() => {
      page = 1;
      loadShows();
    }, delay);
  }

  async function loadShows(scrollTop = false) {
    updateActiveFilterCount();
    const params = buildParams();
    window.history.replaceState(null, "", window.location.pathname + "?" + params.toString());
    count.textContent = "Loading...";
    if (activeRequestController) activeRequestController.abort();
    const controller = new AbortController();
    activeRequestController = controller;
    const sequence = ++requestSequence;
    try {
      const response = await fetch("/api/shows?" + params.toString(), {
        headers: { Accept: "application/json" },
        signal: controller.signal
      });
      if (sequence !== requestSequence) return;
      if (response.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await response.json();
      if (sequence !== requestSequence) return;
      if (!response.ok) throw new Error(data.error || "Unable to load streaming library.");
      actionTypes = ACTIONS;
      hydrateFilterOptions(data.filter_options || {});
      if (reloadAfterOptions) {
        reloadAfterOptions = false;
        loadShows(scrollTop);
        return;
      }
      renderShows(data.shows || []);
      totalPages = Math.max(1, Math.ceil((data.total || 0) / (data.page_size || boot.pageSize || 30)));
      const start = data.total ? (page - 1) * (data.page_size || boot.pageSize || 30) + 1 : 0;
      const end = Math.min(data.total || 0, page * (data.page_size || boot.pageSize || 30));
      count.textContent = data.total ? start + "–" + end + " of " + Number(data.total).toLocaleString() : "0 movies and series";
      pageLabel.textContent = "Page " + page + " of " + totalPages;
      previous.disabled = page <= 1;
      next.disabled = page >= totalPages;
      if (scrollTop) window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (error) {
      if (error.name === "AbortError" || sequence !== requestSequence) return;
      list.replaceChildren();
      count.textContent = error.message || "Unable to load streaming library.";
      pageLabel.textContent = "";
      previous.disabled = true;
      next.disabled = true;
    }
  }

  list.addEventListener("click", async event => {
    const button = event.target.closest("button[data-show-id]");
    if (!button) return;
    const showId = button.dataset.showId;
    const action = button.dataset.action;
    const showTitle = button.closest(".show-card")?.querySelector(".show-title")?.textContent || "Title";
    const active = !button.classList.contains("active");
    button.disabled = true;
    try {
      const response = await fetch("/api/shows/" + encodeURIComponent(showId) + "/actions", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": boot.csrfToken },
        body: JSON.stringify({ action, active })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Unable to update action.");
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
      showToast(active ? showTitle + ": marked as " + action : showTitle + ": " + action + " cleared");
      if (checkedValues("actions").length) loadShows();
    } catch (error) {
      showToast(error.message || "Unable to update action.", true);
    } finally {
      button.disabled = false;
    }
  });

  document.querySelectorAll("[data-filter-select], [data-filter-clear]").forEach(button => {
    button.addEventListener("click", () => {
      const name = button.dataset.filterSelect || button.dataset.filterClear;
      const selected = Boolean(button.dataset.filterSelect);
      form.querySelectorAll('input[name="' + name + '"]').forEach(input => { input.checked = selected; });
      page = 1;
      loadShows();
    });
  });

  form.addEventListener("submit", event => {
    event.preventDefault();
    page = 1;
    loadShows();
  });
  form.addEventListener("change", () => scheduleLoadShows(140));
  searchInput.addEventListener("input", () => {
    window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => { page = 1; loadShows(); }, 260);
  });
  document.getElementById("reset-filters-btn").addEventListener("click", resetFilters);
  document.getElementById("open-filters-btn").addEventListener("click", openDrawer);
  document.getElementById("filters-close").addEventListener("click", closeDrawer);
  document.getElementById("apply-close-btn").addEventListener("click", closeDrawer);
  backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && panel.classList.contains("open")) closeDrawer();
  });
  previous.addEventListener("click", () => { if (page > 1) { page -= 1; loadShows(true); } });
  next.addEventListener("click", () => { if (page < totalPages) { page += 1; loadShows(true); } });
  for (const name of ["types", "availability", "actions"]) {
    if (initialParams.has(name) || initialParams.get(name + "_explicit") === "1") {
      const selected = new Set(initialParams.getAll(name));
      form.querySelectorAll('input[name="' + name + '"]').forEach(input => {
        input.checked = selected.has(input.value);
      });
    }
  }
  if (initialParams.has("q")) searchInput.value = initialParams.get("q") || "";
  loadShows();
})();
