(() => {
  "use strict";
  const boot = window.MOVIE_BOOT || {};
  const searchInput = document.getElementById("show-search");
  const countrySelect = document.getElementById("show-country");
  const typeSelect = document.getElementById("show-type");
  const availabilitySelect = document.getElementById("show-availability");
  const actionSelect = document.getElementById("show-action");
  const list = document.getElementById("shows-list");
  const count = document.getElementById("shows-count");
  const pageLabel = document.getElementById("shows-page");
  const previous = document.getElementById("shows-prev");
  const next = document.getElementById("shows-next");
  let page = 1;
  let totalPages = 1;

  let actionTypes = [];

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

  function renderShows(shows) {
    list.replaceChildren();
    if (!shows.length) {
      const empty = document.createElement("p");
      empty.className = "results-meta";
      empty.textContent = "No movies or series found for these filters.";
      list.append(empty);
      return;
    }
    for (const show of shows) {
      const card = document.createElement("article");
      card.className = "show-card";
      const poster = document.createElement("img");
      poster.className = "show-poster";
      poster.alt = "";
      poster.loading = "lazy";
      poster.src = posterUrl(show.image_set) || "/static/img/placeholder.svg";
      const body = document.createElement("div");
      body.className = "show-card-body";
      const title = document.createElement("h2");
      title.textContent = show.title || "Untitled";
      const meta = document.createElement("div");
      meta.className = "results-meta";
      const year = show.show_type === "series"
        ? (show.first_air_year || show.release_year || "")
        : (show.release_year || "");
      const endYear = show.show_type === "series" && show.last_air_year && show.last_air_year !== year
        ? "–" + show.last_air_year : "";
      const runtime = Number(show.runtime);
      const details = [
        show.show_type === "series" ? "Series" : "Movie",
        year ? String(year) + endYear : "",
        Number.isFinite(runtime) && runtime > 0 ? (show.show_type === "series" ? runtime + " min/episode" : runtime + " min") : ""
      ].filter(Boolean);
      meta.textContent = details.join(" · ");
      const originalTitle = document.createElement("p");
      originalTitle.className = "results-meta";
      if (show.original_title && show.original_title !== show.title) {
        originalTitle.textContent = "Original title: " + show.original_title;
      }
      const genres = document.createElement("p");
      genres.className = "results-meta";
      const genreNames = (Array.isArray(show.genres) ? show.genres : [])
        .map(genre => typeof genre === "string" ? genre : genre && genre.name)
        .filter(Boolean);
      genres.textContent = genreNames.length ? "Genres: " + [...new Set(genreNames)].join(", ") : "";
      const status = document.createElement("span");
      status.className = "show-status" + (show.is_available ? "" : " off");
      status.textContent = show.is_available ? "Available" : "Unavailable";
      const services = document.createElement("p");
      services.className = "results-meta";
      const streaming = show.streaming_options || {};
      const countryOptions = streaming[show.country] || Object.values(streaming).flat();
      const names = [...new Set((Array.isArray(countryOptions) ? countryOptions : [])
        .map(option => option && option.service && (option.service.name || option.service.id))
        .filter(Boolean))];
      services.textContent = names.length ? "Watch on: " + names.join(", ") : "Streaming options unavailable.";
      const added = document.createElement("p");
      added.className = "results-meta";
      if (show.added_at) {
        const addedDate = new Date(show.added_at);
        added.textContent = "Added to library: " + (Number.isNaN(addedDate.getTime())
          ? show.added_at
          : addedDate.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }));
      } else {
        added.textContent = "Added to library: date unavailable";
      }
      const overview = document.createElement("p");
      overview.textContent = show.overview || "No description available.";
      const actions = document.createElement("div");
      actions.className = "show-actions";
      const current = new Set((show.actions || []).map(x => x.action));
      for (const definition of actionTypes) {
        const action = definition.action;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "show-action" + (current.has(action) ? " active" : "");
        button.textContent = action;
        button.dataset.showId = show.show_id;
        button.dataset.action = action;
        button.setAttribute("aria-pressed", current.has(action) ? "true" : "false");
        actions.append(button);
      }
      body.append(title, meta);
      if (originalTitle.textContent) body.append(originalTitle);
      body.append(status, added, services);
      if (genres.textContent) body.append(genres);
      body.append(overview, actions);
      card.append(poster, body);
      list.append(card);
    }
  }

  async function loadShows() {
    count.textContent = "Loading...";
    const params = new URLSearchParams({
      country: countrySelect.value,
      q: searchInput.value.trim(),
      type: typeSelect.value,
      availability: availabilitySelect.value,
      action: actionSelect.value,
      page: String(page)
    });
    try {
      const response = await fetch("/api/shows?" + params.toString(), { headers: { Accept: "application/json" } });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Unable to load streaming library.");
      actionTypes = data.action_types || [];
      const selectedAction = actionSelect.value;
      actionSelect.replaceChildren();
      const allOption = document.createElement("option");
      allOption.value = "";
      allOption.textContent = "All actions";
      actionSelect.append(allOption);
      const noneOption = document.createElement("option");
      noneOption.value = "none";
      noneOption.textContent = "No action";
      actionSelect.append(noneOption);
      for (const definition of actionTypes) {
        const option = document.createElement("option");
        option.value = definition.action;
        option.textContent = definition.action + (definition.scope === "global" ? " · global" : " · personal");
        actionSelect.append(option);
      }
      actionSelect.value = selectedAction;
      renderShows(data.shows || []);
      totalPages = Math.max(1, Math.ceil((data.total || 0) / (data.page_size || boot.pageSize || 30)));
      count.textContent = (data.total || 0) + " movies and series";
      pageLabel.textContent = "Page " + page + " of " + totalPages;
      previous.disabled = page <= 1;
      next.disabled = page >= totalPages;
    } catch (error) {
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
    const active = !button.classList.contains("active");
    button.disabled = true;
    try {
      const response = await fetch("/api/shows/" + encodeURIComponent(showId) + "/actions", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": boot.csrfToken
        },
        body: JSON.stringify({ action, active })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Unable to update action.");
      button.classList.toggle("active", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
      if (actionSelect.value) loadShows();
    } catch (error) {
      window.alert(error.message || "Unable to update action.");
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("show-search-btn").addEventListener("click", () => { page = 1; loadShows(); });
  searchInput.addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); page = 1; loadShows(); }
  });
  [countrySelect, typeSelect, availabilitySelect, actionSelect].forEach(el => el.addEventListener("change", () => { page = 1; loadShows(); }));
  previous.addEventListener("click", () => { if (page > 1) { page -= 1; loadShows(); } });
  next.addEventListener("click", () => { if (page < totalPages) { page += 1; loadShows(); } });
  loadShows();
})();
