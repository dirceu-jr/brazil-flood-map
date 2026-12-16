/* Brazil Live Flood Map — CAMELS-BR × ANA HidroWebService × Real DEM/HAND */

const t = (key, vars) => window.I18N.t(key, vars);
const fmtNum = (val, dec = 1) => window.I18N.fmtNum(val, dec);
const fmtDate = (iso, opts) => window.I18N.fmtDate(iso, opts);
const fmtAxisTick = (iso) => window.I18N.fmtAxisTick(iso);
const fmtShortDay = (isoDate) => window.I18N.fmtShortDay(isoDate);
const fmtFullDateTime = (iso) => window.I18N.fmtFullDateTime(iso);
const fmtRelative = (iso) => window.I18N.fmtRelative(iso);

const VALID_FILTERS = new Set(["flood", "forecast", "attention", "live", "all"]);
const FC_CODE_TO_SEV = { n: "normal", a: "attention", f: "flood", s: "severe" };
const PLAYBACK_STEP_MS = 950;
const AUTO_REFRESH_MS = 5 * 60 * 1000; // 5 minutes
const STALE_THRESHOLD_MS = 90 * 60 * 1000; // 90 minutes
const BRAZIL_CENTER = [-14.24, -54.39];
const BRAZIL_BOUNDS = [
  [-33.8, -74.0],
  [5.3, -34.8],
];

const STATE = {
  overview: null,
  catchmentsById: new Map(),
  geojsonData: null,
  filter: "live",
  searchQuery: "",
  selectedId: null,
  detail: null,
  handGrid: null, // Uint16Array in cm (65535 = outside catchment mask)
  waterLevelM: 3.0,
  liveWaterLevelM: 3.0,
  fullRelief: false,
  customTransect: null, // { pointA: [lat, lon], pointB: [lat, lon] }
  basemap: "light",
  lastOverviewFetchMs: 0,
  isRefreshingOverview: false,
  crossSectionPlot: null,
  hydrographPlot: null,
  forecastDayOffset: 0, // 0 = live today, 1..7 = forecast days +1..+7
  playbackTimer: null,
};

// Leaflet layers & handles
let map;
let tileLayers = {};
let overviewGeoLayer = null;
let overviewMarkersLayer = null;
let handImageOverlay = null;
let selectedBoundaryLayer = null;
let streamsLayer = null;
let gaugeMarker = null;
let transectLine = null;
let handleA = null;
let handleB = null;

// Reusable offscreen canvas for 60 FPS HAND flood rendering
const handCanvas = document.createElement("canvas");
const handCtx = handCanvas.getContext("2d");

const SEVERITY_STYLE = {
  severe: { fill: "#b91c1c", stroke: "#7f1d1d" },
  flood: { fill: "#d93b30", stroke: "#991b1b" },
  attention: { fill: "#f59e0b", stroke: "#b45309" },
  normal: { fill: "#428352", stroke: "#2e643c" },
  offline: { fill: "#94a3b8", stroke: "#64748b" },
};

function severityLabel(sev) {
  return t(`severity.${sev || "offline"}`);
}

// --- Bootstrap ---
document.addEventListener("DOMContentLoaded", () => {
  window.I18N.init();
  initMap();
  bindUI();
  window.I18N.onChange(onLanguageChange);
  window.addEventListener("popstate", handlePopState);
  loadInitialData();
  startAutoRefreshLoop();
});

function onLanguageChange() {
  updateHeaderKPIs();
  renderPlaybackBar();
  renderBasinList();
  renderOverviewLayers();
  if (STATE.detail) {
    updateSelectedBasinStaticLabels(STATE.detail);
    updateGaugeMarkerTooltip(STATE.detail.meta);
    updateDynamicFloodVisuals();
    renderHydrographAndBaselines(STATE.detail);
  } else {
    renderEmptyInspectorState();
  }
}

function readUrlState() {
  const params = new URLSearchParams(window.location.search);
  const basin = params.get("basin")?.trim() || null;
  const rawFilter = params.get("filter")?.trim() || null;
  const filter = rawFilter && VALID_FILTERS.has(rawFilter) ? rawFilter : null;
  const rawLevel = params.get("level");
  const parsedLevel = rawLevel != null && rawLevel.trim() !== "" ? Number(rawLevel) : NaN;
  const level = Number.isFinite(parsedLevel) && parsedLevel >= 0 && parsedLevel <= 45 ? parsedLevel : null;
  const rawDay = params.get("day");
  const parsedDay = rawDay != null && rawDay.trim() !== "" ? Number(rawDay) : NaN;
  const day = Number.isInteger(parsedDay) && parsedDay >= 1 && parsedDay <= 7 ? parsedDay : 0;
  return { basin, filter, level, day };
}

function syncUrlState({ push = false } = {}) {
  const url = new URL(window.location.href);
  if (STATE.selectedId) {
    url.searchParams.set("basin", STATE.selectedId);
  } else {
    url.searchParams.delete("basin");
  }

  const isSimulated =
    STATE.detail != null && Math.abs(STATE.waterLevelM - STATE.liveWaterLevelM) > 0.04;
  if (STATE.selectedId && isSimulated) {
    url.searchParams.set("level", STATE.waterLevelM.toFixed(2));
  } else {
    url.searchParams.delete("level");
  }

  if (STATE.filter && STATE.filter !== "live") {
    url.searchParams.set("filter", STATE.filter);
  } else {
    url.searchParams.delete("filter");
  }

  if (STATE.forecastDayOffset > 0) {
    url.searchParams.set("day", String(STATE.forecastDayOffset));
  } else {
    url.searchParams.delete("day");
  }

  const next = `${url.pathname}${url.search}${url.hash}`;
  const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  if (next === current) return;

  if (push) {
    window.history.pushState({ basin: STATE.selectedId }, "", next);
  } else {
    window.history.replaceState({ basin: STATE.selectedId }, "", next);
  }
}

function applyFilterUI(filterValue) {
  STATE.filter = VALID_FILTERS.has(filterValue) ? filterValue : "live";
  document.querySelectorAll(".kpi-pill").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.filter === STATE.filter));
  });
}

async function handlePopState() {
  if (!STATE.overview) return;
  const { basin, filter, level, day } = readUrlState();
  applyFilterUI(filter || "live");
  stopForecastPlayback();
  const fcLen = (STATE.overview.forecast_dates || []).length;
  STATE.forecastDayOffset = day > 0 && fcLen > 0 ? Math.min(day, fcLen) : 0;
  updateHeaderKPIs();
  renderPlaybackBar();
  renderBasinList();
  renderOverviewLayers();

  if (basin && STATE.catchmentsById.has(basin)) {
    if (basin !== STATE.selectedId) {
      await selectBasin(basin, { initialLevel: level, pushHistory: false });
    } else if (STATE.detail) {
      const targetWl = level != null ? level : STATE.liveWaterLevelM;
      STATE.waterLevelM = targetWl;
      document.getElementById("stage-slider").value = String(targetWl);
      updateDynamicFloodVisuals({ syncUrl: false });
    }
  } else if (STATE.selectedId) {
    clearSelectedBasinView({ syncUrl: false });
    map.flyToBounds(BRAZIL_BOUNDS, { padding: [18, 18], duration: 0.7 });
  }
}

function initMap() {
  map = L.map("map", {
    center: BRAZIL_CENTER,
    zoom: 4,
    preferCanvas: true,
    zoomControl: true,
  });
  map.fitBounds(BRAZIL_BOUNDS, { padding: [18, 18] });

  map.attributionControl.setPrefix(
    '<a href="https://leafletjs.com" title="A JavaScript library for interactive maps">Leaflet</a>'
  );

  tileLayers = {
    light: L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png?key=cb1_28w3_1_91e338b49cc6497d9db8b8f6", {
      attribution: "&copy; OpenStreetMap &copy; CARTO · DEM: AWS Terrarium · ANA &amp; CAMELS-BR",
      maxZoom: 18,
    }),
    terrain: L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap &copy; OpenTopoMap · ANA &amp; CAMELS-BR",
      maxZoom: 17,
    }),
    satellite: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      {
        attribution: "Tiles &copy; Esri · ANA &amp; CAMELS-BR",
        maxZoom: 18,
      }
    ),
  };

  tileLayers.light.addTo(map);
  overviewMarkersLayer = L.layerGroup().addTo(map);

  // Keep Leaflet tiles synced cleanly across responsive layout resizes
  const mapEl = document.getElementById("map");
  if (typeof ResizeObserver !== "undefined" && mapEl) {
    new ResizeObserver(() => map.invalidateSize({ animate: false })).observe(mapEl);
  }
}

function bindUI() {
  // Language switcher (PT | EN)
  document.querySelectorAll(".seg-btn[data-lang]").forEach((btn) => {
    btn.addEventListener("click", () => {
      window.I18N.setLang(btn.dataset.lang);
    });
  });

  // KPI filter pills
  document.querySelectorAll(".kpi-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyFilterUI(btn.dataset.filter);
      renderBasinList();
      renderOverviewLayers();
      syncUrlState({ push: false });
    });
  });

  // Info & Classification Criteria modals (<dialog>)
  const bindDialog = (dialogId, openTriggers, closeBtnIds) => {
    const dialog = document.getElementById(dialogId);
    if (!dialog) return;
    const openDialog = (scrollTargetId = null) => {
      if (!dialog.open) dialog.showModal();
      const body = dialog.querySelector(".info-dialog-body");
      const target = scrollTargetId ? document.getElementById(scrollTargetId) : null;
      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      } else if (body) {
        body.scrollTop = 0;
      }
    };
    const closeDialog = () => {
      if (dialog.open) dialog.close();
    };
    for (const trig of openTriggers) {
      const id = typeof trig === "string" ? trig : trig.id;
      const scrollTo = typeof trig === "string" ? null : trig.scrollTo || null;
      document.getElementById(id)?.addEventListener("click", () => openDialog(scrollTo));
    }
    for (const id of closeBtnIds) {
      document.getElementById(id)?.addEventListener("click", closeDialog);
    }
    // Backdrop light-dismiss fallback for browsers without closedby="any"
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) closeDialog();
    });
  };
  bindDialog(
    "info-dialog",
    ["btn-info-modal", { id: "hand-estimate-pill", scrollTo: "info-limitations" }],
    ["btn-info-close", "btn-info-ok"]
  );
  bindDialog(
    "criteria-dialog",
    ["btn-criteria-modal", "btn-classification-help"],
    ["btn-criteria-close", "btn-criteria-ok"]
  );

  // Search box
  document.getElementById("basin-search").addEventListener("input", (e) => {
    STATE.searchQuery = e.target.value.trim().toLowerCase();
    renderBasinList();
  });

  // Interactive hover tooltips for both charts (mouse + touch)
  const csSvg = document.getElementById("cross-section-svg");
  csSvg.addEventListener("pointermove", handleCrossSectionHover);
  csSvg.addEventListener("pointerdown", handleCrossSectionHover);
  csSvg.addEventListener("pointerleave", hideCrossSectionHover);
  csSvg.addEventListener("pointercancel", hideCrossSectionHover);

  const hySvg = document.getElementById("hydrograph-svg");
  hySvg.addEventListener("pointermove", handleHydrographHover);
  hySvg.addEventListener("pointerdown", handleHydrographHover);
  hySvg.addEventListener("pointerleave", hideHydrographHover);
  hySvg.addEventListener("pointercancel", hideHydrographHover);

  // All Brazil overview button (preserves filter/day) + topbar brand home link (full reset to /)
  const goToBrazilOverview = () => {
    clearSelectedBasinView({ syncUrl: true });
    map.flyToBounds(BRAZIL_BOUNDS, { padding: [18, 18], duration: 0.9 });
  };
  const resetToHome = () => {
    stopForecastPlayback();
    STATE.forecastDayOffset = 0;
    STATE.searchQuery = "";
    const searchEl = document.getElementById("basin-search");
    if (searchEl) searchEl.value = "";
    applyFilterUI("live");
    clearSelectedBasinView({ syncUrl: false });
    updateHeaderKPIs();
    renderPlaybackBar();
    renderOverviewLayers();
    renderBasinList();
    syncUrlState({ push: true });
    map.flyToBounds(BRAZIL_BOUNDS, { padding: [18, 18], duration: 0.9 });
  };
  document.getElementById("btn-overview").addEventListener("click", goToBrazilOverview);
  document.getElementById("brand-home-link").addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    resetToHome();
  });

  // Basemap switcher
  document.getElementById("btn-playback-toggle").addEventListener("click", toggleForecastPlayback);

  document.querySelectorAll(".seg-btn[data-basemap]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.basemap;
      if (target === STATE.basemap) return;
      map.removeLayer(tileLayers[STATE.basemap]);
      tileLayers[target].addTo(map);
      STATE.basemap = target;
      document.querySelectorAll(".seg-btn[data-basemap]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
    });
  });

  // Overlay toggles
  document.getElementById("toggle-terrain").addEventListener("change", () => renderHandOverlay());
  document.getElementById("toggle-streams").addEventListener("change", (e) => {
    if (!streamsLayer) return;
    if (e.target.checked) streamsLayer.addTo(map);
    else map.removeLayer(streamsLayer);
  });
  document.getElementById("toggle-transect").addEventListener("change", (e) => {
    setTransectVisibility(e.target.checked);
  });

  document.getElementById("btn-fit-basin").addEventListener("click", () => {
    if (STATE.detail?.hand?.bounds) {
      const [s, w, n, e] = STATE.detail.hand.bounds;
      map.flyToBounds(
        [
          [s, w],
          [n, e],
        ],
        { padding: [26, 26], duration: 0.7 }
      );
    }
  });

  // Stage / Flood depth slider (60 FPS client-side update!)
  const slider = document.getElementById("stage-slider");
  slider.addEventListener("input", (e) => {
    STATE.waterLevelM = parseFloat(e.target.value);
    updateDynamicFloodVisuals({ syncUrl: true });
  });

  document.getElementById("btn-reset-live").addEventListener("click", () => {
    STATE.waterLevelM = STATE.liveWaterLevelM;
    slider.value = String(STATE.waterLevelM);
    updateDynamicFloodVisuals({ syncUrl: true });
  });

  document.getElementById("btn-preview-forecast").addEventListener("click", () => {
    const fc = STATE.detail?.forecast;
    if (!fc || fc.peak_hand_m == null) return;
    const peakWl = Number(fc.peak_hand_m);
    const curMax = Number(slider.max) || 18;
    if (peakWl > curMax) slider.max = String(Math.min(35, Math.ceil(peakWl + 2)));
    STATE.waterLevelM = Math.min(Number(slider.max), peakWl);
    slider.value = String(STATE.waterLevelM);
    updateDynamicFloodVisuals({ syncUrl: true });
  });

  // Full relief vs valley zoom toggle
  document.getElementById("btn-zoom-relief").addEventListener("click", (e) => {
    STATE.fullRelief = !STATE.fullRelief;
    e.currentTarget.setAttribute("aria-pressed", String(STATE.fullRelief));
    renderCrossSection();
  });
}

// --- Data Loading & Auto-Refresh ---
async function loadInitialData() {
  setMapLoading(true, t("map.loadingInitial"));
  const urlState = readUrlState();
  if (urlState.filter) {
    applyFilterUI(urlState.filter);
  }

  try {
    const [ovResp, geoResp] = await Promise.all([
      fetch("/api/overview", { cache: "no-store" }),
      fetch("/data/catchments_simplified.geojson"),
    ]);
    if (!ovResp.ok) throw new Error("Failed to load overview");
    STATE.overview = await ovResp.json();
    STATE.lastOverviewFetchMs = Date.now();
    STATE.catchmentsById = new Map(STATE.overview.catchments.map((c) => [c.gauge_id, c]));

    if (geoResp.ok) {
      STATE.geojsonData = await geoResp.json();
    }

    const fcLen = (STATE.overview.forecast_dates || []).length;
    if (urlState.day > 0 && fcLen > 0) {
      STATE.forecastDayOffset = Math.min(urlState.day, fcLen);
    }

    updateHeaderKPIs();
    renderPlaybackBar();
    renderOverviewLayers();
    renderBasinList();

    // Honor ?basin=...&level=... deep link when explicitly provided; otherwise stay on the All Brazil overview
    if (urlState.basin && STATE.catchmentsById.has(urlState.basin)) {
      await selectBasin(urlState.basin, {
        initialLevel: urlState.level,
        pushHistory: false,
      });
    } else {
      renderEmptyInspectorState();
    }
  } catch (err) {
    console.error(err);
    document.getElementById("snapshot-time").textContent = t("topbar.errorSnapshot");
  } finally {
    setMapLoading(false);
  }
}

function updateSnapshotFreshness() {
  const el = document.getElementById("snapshot-time");
  const iso = STATE.overview?.fetched_at_utc;
  if (!iso) return;

  const dt = window.I18N.parseTimestamp(iso);
  if (!dt) return;

  const ageMs = Math.max(0, Date.now() - dt.getTime());
  const isStale = ageMs >= STALE_THRESHOLD_MS;
  const rel = fmtRelative(dt);
  const full = fmtFullDateTime(dt);

  el.dateTime = dt.toISOString();
  el.classList.toggle("is-stale", isStale);
  if (isStale) {
    el.textContent = t("topbar.snapshotStale", {
      date: fmtDate(dt),
      rel,
    });
    el.title = t("topbar.staleTitle", { full, rel });
  } else {
    el.textContent = t("topbar.snapshotMeta", { date: fmtDate(dt) });
    el.title = t("topbar.freshTitle", { full, rel });
  }
}

function updateHydrographSubtitle(live, forecast = null) {
  const el = document.getElementById("hydrograph-subtitle");
  if (!live || !live.timestamp) {
    el.textContent =
      forecast && Array.isArray(forecast.days) && forecast.days.length >= 2
        ? t("hydro.subtitleOfflineForecast")
        : t("hydro.subtitleOffline");
    el.removeAttribute("title");
    return;
  }
  const iso = window.I18N.toIso(live.timestamp);
  const formatted = fmtDate(live.timestamp);
  const rel = fmtRelative(live.timestamp);
  const full = fmtFullDateTime(live.timestamp);
  el.innerHTML = escapeHtml(
    t("hydro.subtitleLive", { ts: "__TS__", rel, n: live.n_readings_48h })
  ).replace(
    "__TS__",
    `<time datetime="${escapeHtml(iso)}" title="${escapeHtml(full)}">${escapeHtml(formatted)}</time>`
  );
  el.title = full;
}

async function refreshOverviewBackground() {
  if (STATE.isRefreshingOverview || !STATE.overview) return;
  STATE.isRefreshingOverview = true;
  try {
    const prevFetchedAt = STATE.overview.fetched_at_utc;
    const resp = await fetch("/api/overview", { cache: "no-store" });
    if (!resp.ok) return;
    const nextOverview = await resp.json();
    STATE.overview = nextOverview;
    STATE.lastOverviewFetchMs = Date.now();
    STATE.catchmentsById = new Map(nextOverview.catchments.map((c) => [c.gauge_id, c]));

    updateHeaderKPIs();
    renderPlaybackBar();
    renderOverviewLayers();
    renderBasinList();

    // If Cron produced a newer snapshot while a basin is open, silently refresh its live telemetry
    if (
      STATE.selectedId &&
      STATE.detail &&
      nextOverview.fetched_at_utc &&
      nextOverview.fetched_at_utc !== prevFetchedAt
    ) {
      const wasSimulated = Math.abs(STATE.waterLevelM - STATE.liveWaterLevelM) > 0.04;
      const dResp = await fetch(
        `/api/catchment/${encodeURIComponent(STATE.selectedId)}/detail`,
        { cache: "no-store" }
      );
      if (dResp.ok) {
        const freshDetail = await dResp.json();
        if (freshDetail.gauge_id === STATE.selectedId) {
          STATE.detail.live = freshDetail.live;
          STATE.detail.station_info = freshDetail.station_info;
          STATE.detail.forecast = freshDetail.forecast;
          const bankfull = STATE.detail.meta.bankfull_depth_m || 2.5;
          const nextLiveWl =
            freshDetail.live?.hand_water_level_m ?? Number((bankfull * 0.45).toFixed(2));
          STATE.liveWaterLevelM = nextLiveWl;
          if (!wasSimulated) {
            STATE.waterLevelM = nextLiveWl;
            const slider = document.getElementById("stage-slider");
            slider.value = String(Math.min(Number(slider.max) || 18, nextLiveWl));
          }
          updateDynamicFloodVisuals({ syncUrl: false });
          renderHydrographAndBaselines(STATE.detail);
        }
      }
    }
  } catch (err) {
    console.warn("Background overview refresh failed:", err);
    updateSnapshotFreshness();
  } finally {
    STATE.isRefreshingOverview = false;
  }
}

function startAutoRefreshLoop() {
  window.setInterval(() => {
    updateSnapshotFreshness();
    if (STATE.detail?.live) updateHydrographSubtitle(STATE.detail.live);
    if (!document.hidden && Date.now() - STATE.lastOverviewFetchMs >= AUTO_REFRESH_MS) {
      refreshOverviewBackground();
    }
  }, 60 * 1000);

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopForecastPlayback();
    } else {
      updateSnapshotFreshness();
      if (STATE.detail?.live) updateHydrographSubtitle(STATE.detail.live, STATE.detail.forecast);
      if (Date.now() - STATE.lastOverviewFetchMs >= AUTO_REFRESH_MS) {
        refreshOverviewBackground();
      }
    }
  });
}

function updateHeaderKPIs() {
  const ov = STATE.overview;
  if (!ov) return;
  const catchments = ov.catchments || [];
  const isForecastDay = STATE.forecastDayOffset > 0;

  let floodTotal = 0;
  let attentionTotal = 0;
  let activeTotal = 0;
  if (isForecastDay) {
    for (const c of catchments) {
      const sev = getDisplaySeverity(c);
      if (sev === "offline") continue;
      activeTotal += 1;
      if (sev === "flood" || sev === "severe") {
        floodTotal += 1;
      } else if (sev === "attention") {
        attentionTotal += 1;
      }
    }
  } else {
    const counts = ov.severity_counts || {};
    floodTotal = (counts.severe || 0) + (counts.flood || 0);
    attentionTotal = counts.attention || 0;
    activeTotal = ov.live_telemetric_count || 0;
  }

  const fcFloodTotal = catchments.filter(
    (c) => c.forecast_severity === "flood" || c.forecast_severity === "severe"
  ).length;
  document.getElementById("kpi-flood-count").textContent = String(floodTotal);
  document.getElementById("kpi-forecast-count").textContent = String(fcFloodTotal);
  document.getElementById("kpi-attention-count").textContent = String(attentionTotal);
  document.getElementById("kpi-live-count").textContent = String(activeTotal);
  const liveLbl = document.getElementById("kpi-live-label");
  if (liveLbl) {
    liveLbl.textContent = t(isForecastDay ? "kpi.forecasted" : "kpi.live");
  }
  document.getElementById("kpi-total-count").textContent = String(ov.total_catchments || 897);

  updateSnapshotFreshness();
}

function getDisplaySeverity(c) {
  if (!c) return "offline";
  const off = STATE.forecastDayOffset;
  if (off > 0) {
    if (typeof c.fc_days === "string" && off <= c.fc_days.length) {
      return FC_CODE_TO_SEV[c.fc_days[off - 1]] || "offline";
    }
    return "offline";
  }
  return c.severity || "offline";
}

function stopForecastPlayback({ syncUrl = false } = {}) {
  const wasPlaying = Boolean(STATE.playbackTimer);
  if (STATE.playbackTimer) {
    window.clearInterval(STATE.playbackTimer);
    STATE.playbackTimer = null;
  }
  const btn = document.getElementById("btn-playback-toggle");
  const playIcon = document.getElementById("icon-playback-play");
  const pauseIcon = document.getElementById("icon-playback-pause");
  if (btn) {
    btn.setAttribute("aria-pressed", "false");
    btn.setAttribute("aria-label", t("playback.playAria"));
  }
  if (playIcon) playIcon.toggleAttribute("hidden", false);
  if (pauseIcon) pauseIcon.toggleAttribute("hidden", true);
  if (syncUrl && wasPlaying) {
    syncUrlState({ push: false });
  }
}

function toggleForecastPlayback() {
  const dates = STATE.overview?.forecast_dates || [];
  if (!dates.length) return;
  if (STATE.playbackTimer) {
    stopForecastPlayback({ syncUrl: true });
    return;
  }
  const btn = document.getElementById("btn-playback-toggle");
  const playIcon = document.getElementById("icon-playback-play");
  const pauseIcon = document.getElementById("icon-playback-pause");
  if (btn) {
    btn.setAttribute("aria-pressed", "true");
    btn.setAttribute("aria-label", t("playback.pauseAria"));
  }
  if (playIcon) playIcon.toggleAttribute("hidden", true);
  if (pauseIcon) pauseIcon.toggleAttribute("hidden", false);

  const maxDay = dates.length;
  setForecastDayOffset((STATE.forecastDayOffset + 1) % (maxDay + 1), { syncUrl: false });
  STATE.playbackTimer = window.setInterval(() => {
    setForecastDayOffset((STATE.forecastDayOffset + 1) % (maxDay + 1), { syncUrl: false });
  }, PLAYBACK_STEP_MS);
}

function setForecastDayOffset(offset, { syncUrl = true } = {}) {
  const dates = STATE.overview?.forecast_dates || [];
  const clamped = Math.max(0, Math.min(dates.length, offset));
  if (clamped === STATE.forecastDayOffset) {
    if (syncUrl) syncUrlState({ push: false });
    return;
  }
  STATE.forecastDayOffset = clamped;
  updateHeaderKPIs();
  renderPlaybackBar();
  renderOverviewLayers();
  renderBasinList();
  if (syncUrl) {
    syncUrlState({ push: false });
  }
}

function renderPlaybackBar() {
  const bar = document.getElementById("forecast-playback-bar");
  const daysEl = document.getElementById("playback-days");
  const dateLbl = document.getElementById("playback-date-label");
  if (!bar || !daysEl || !dateLbl) return;

  const dates = STATE.overview?.forecast_dates || [];
  if (!dates.length) {
    stopForecastPlayback();
    STATE.forecastDayOffset = 0;
    bar.hidden = true;
    return;
  }

  if (STATE.forecastDayOffset > dates.length) {
    STATE.forecastDayOffset = 0;
  }
  bar.hidden = false;

  const frag = document.createDocumentFragment();
  for (let i = 0; i <= dates.length; i++) {
    if (i === 1) {
      const divider = document.createElement("span");
      divider.className = "playback-divider";
      divider.setAttribute("aria-hidden", "true");
      frag.appendChild(divider);

      const fcLbl = document.createElement("span");
      fcLbl.className = "playback-forecast-label";
      fcLbl.setAttribute("aria-hidden", "true");
      fcLbl.textContent = t("playback.forecastLabel");
      frag.appendChild(fcLbl);
    }
    const b = document.createElement("button");
    b.type = "button";
    b.className = `playback-day-btn${i > 0 ? " is-forecast" : ""}`;
    b.setAttribute("aria-pressed", String(STATE.forecastDayOffset === i));
    if (i === 0) {
      b.textContent = t("playback.today");
    } else {
      b.textContent = `+${i}d`;
      b.title = fmtShortDay(dates[i - 1]);
    }
    b.addEventListener("click", () => {
      stopForecastPlayback();
      setForecastDayOffset(i);
    });
    frag.appendChild(b);
  }
  daysEl.replaceChildren(frag);

  if (STATE.forecastDayOffset > 0) {
    dateLbl.textContent = fmtShortDay(dates[STATE.forecastDayOffset - 1]);
    dateLbl.hidden = false;
  } else {
    dateLbl.textContent = "";
    dateLbl.hidden = true;
  }
}

function matchesActiveFilter(c) {
  if (!c) return false;
  if (c.gauge_id === STATE.selectedId) return true;
  const sev = getDisplaySeverity(c);
  if (STATE.filter === "flood") return sev === "flood" || sev === "severe";
  if (STATE.filter === "forecast") {
    return c.forecast_severity === "flood" || c.forecast_severity === "severe";
  }
  if (STATE.filter === "attention") return sev === "attention";
  if (STATE.filter === "live") {
    return STATE.forecastDayOffset > 0 ? sev !== "offline" : Boolean(c.has_live);
  }
  return true;
}

// --- Overview Map Layers (Area-Sorted Nested Catchments + Live Markers) ---
function renderOverviewLayers() {
  if (!STATE.overview) return;
  if (overviewGeoLayer) map.removeLayer(overviewGeoLayer);
  overviewMarkersLayer.clearLayers();

  if (STATE.geojsonData) {
    // Filter to active KPI view and sort largest -> smallest area so smaller nested
    // sub-basins are always drawn on top of enclosing downstream basins and stay clickable.
    const visibleFeatures = STATE.geojsonData.features
      .filter((f) => matchesActiveFilter(STATE.catchmentsById.get(f.properties.gauge_id)))
      .sort((a, b) => {
        const ca = STATE.catchmentsById.get(a.properties.gauge_id);
        const cb = STATE.catchmentsById.get(b.properties.gauge_id);
        const areaA = ca?.area_km2 ?? a.properties.area_km2 ?? 0;
        const areaB = cb?.area_km2 ?? b.properties.area_km2 ?? 0;
        return areaB - areaA;
      });

    overviewGeoLayer = L.geoJSON(
      { type: "FeatureCollection", features: visibleFeatures },
      {
        style: (feature) => styleOverviewFeature(feature.properties.gauge_id),
        onEachFeature: (feature, layer) => {
          const gid = feature.properties.gauge_id;
          layer.on({
            click: () => selectBasin(gid),
            mouseover: (e) => {
              const c = STATE.catchmentsById.get(gid);
              if (!c) return;
              const isMega = (c.area_km2 || 0) >= 50000;
              e.target.setStyle({ weight: 2.2, fillOpacity: isMega ? 0.22 : 0.38 });
              e.target
                .bindTooltip(buildTooltipHtml(c), { sticky: true, direction: "top" })
                .openTooltip();
            },
            mouseout: (e) => {
              overviewGeoLayer.resetStyle(e.target);
            },
          });
        },
      }
    ).addTo(map);
  }

  for (const c of STATE.overview.catchments) {
    if (!matchesActiveFilter(c)) continue;
    const sev = getDisplaySeverity(c);
    const showMarker =
      STATE.forecastDayOffset > 0
        ? sev !== "offline"
        : Boolean(c.has_live) || STATE.filter === "forecast";
    if (!showMarker) continue;
    const isFlood = sev === "flood" || sev === "severe";
    const isAttn = sev === "attention";
    const col = SEVERITY_STYLE[sev] || SEVERITY_STYLE.normal;

    const marker = L.circleMarker([c.gauge_lat, c.gauge_lon], {
      radius: isFlood ? 7 : isAttn ? 5 : 3.5,
      color: "#ffffff",
      weight: isFlood ? 2.2 : 1.2,
      fillColor: col.fill,
      fillOpacity: isFlood ? 0.96 : isAttn ? 0.85 : 0.65,
    });
    marker.bindTooltip(buildTooltipHtml(c), { direction: "top" });
    marker.on("click", () => selectBasin(c.gauge_id));
    marker.addTo(overviewMarkersLayer);
  }

  if (selectedBoundaryLayer) selectedBoundaryLayer.bringToFront();
}

function styleOverviewFeature(gid) {
  const c = STATE.catchmentsById.get(gid);
  const sev = getDisplaySeverity(c);
  const isSelected = gid === STATE.selectedId;
  const area = c?.area_km2 || 0;
  // Scale down fill opacity on large downstream basins so nested sub-basins stay crisp
  const sizeScale = area >= 100000 ? 0.28 : area >= 30000 ? 0.5 : area >= 10000 ? 0.75 : 1.0;

  if (isSelected) {
    return { color: "#111827", weight: 2, fillOpacity: 0.02, fillColor: "#ffffff" };
  }
  if (sev === "severe" || sev === "flood") {
    return { color: "#b91c1c", weight: 1.5, fillColor: "#ef4444", fillOpacity: Number((0.30 * sizeScale).toFixed(2)) };
  }
  if (sev === "attention") {
    return { color: "#d97706", weight: 1.0, fillColor: "#f59e0b", fillOpacity: Number((0.18 * sizeScale).toFixed(2)) };
  }
  if (sev === "normal") {
    return { color: "#428352", weight: 0.7, fillColor: "#6ba379", fillOpacity: Number((0.08 * sizeScale).toFixed(2)) };
  }
  return { color: "#94a3b8", weight: 0.45, fillColor: "#cbd5e1", fillOpacity: Number((0.04 * sizeScale).toFixed(2)) };
}

function refreshOverviewLayerStyles() {
  if (overviewGeoLayer) {
    overviewGeoLayer.setStyle((f) => styleOverviewFeature(f.properties.gauge_id));
  }
}

function buildTooltipHtml(c) {
  const river = c.rio_nome ? `${escapeHtml(c.rio_nome)} · ` : "";
  const loc = c.municipio_nome ? `${escapeHtml(c.municipio_nome)}/${escapeHtml(c.uf)}` : c.gauge_region;
  const off = STATE.forecastDayOffset;
  if (off > 0) {
    const dates = STATE.overview?.forecast_dates || [];
    const fcDate = dates[off - 1] ? fmtShortDay(dates[off - 1]) : `+${off}d`;
    const sev = getDisplaySeverity(c);
    return `
      <strong>${escapeHtml(c.gauge_name)}</strong> (${c.gauge_id})<br>
      <span>${river}${loc}</span><br>
      <span>${escapeHtml(t("map.forecastTooltip", { date: fcDate, n: off }))} · ${escapeHtml(severityLabel(sev))}</span>
    `;
  }
  const qStr = c.vazao_m3s != null ? `Q = ${fmtNum(c.vazao_m3s, 1)} m³/s` : t("map.noDischarge");
  const cotaStr = c.cota_m != null ? t("map.cotaLabel", { m: fmtNum(c.cota_m, 2) }) : "";
  return `
    <strong>${escapeHtml(c.gauge_name)}</strong> (${c.gauge_id})<br>
    <span>${river}${loc}</span><br>
    <span>${escapeHtml(severityLabel(c.severity))} · ${qStr}${cotaStr ? " · " + cotaStr : ""}</span>
  `;
}

// --- Sidebar Basin List ---
function renderBasinList() {
  if (!STATE.overview) return;
  const ul = document.getElementById("basin-list");
  const q = STATE.searchQuery;

  const filtered = STATE.overview.catchments.filter((c) => {
    const sev = getDisplaySeverity(c);
    if (STATE.filter === "flood" && sev !== "flood" && sev !== "severe") return false;
    if (
      STATE.filter === "forecast" &&
      c.forecast_severity !== "flood" &&
      c.forecast_severity !== "severe"
    ) {
      return false;
    }
    if (STATE.filter === "attention" && sev !== "attention") return false;
    if (STATE.filter === "live" && (STATE.forecastDayOffset > 0 ? sev === "offline" : !c.has_live)) {
      return false;
    }
    if (q) {
      const hay = `${c.gauge_id} ${c.gauge_name} ${c.rio_nome} ${c.municipio_nome} ${c.uf} ${c.gauge_region}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  document.getElementById("list-count").textContent =
    filtered.length === 1 ? t("sidebar.countOne") : t("sidebar.countMany", { n: filtered.length });

  const slice = filtered.slice(0, 160);
  const frag = document.createDocumentFragment();

  for (const c of slice) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `basin-item${c.gauge_id === STATE.selectedId ? " active" : ""}`;
    btn.dataset.gid = c.gauge_id;

    const trendArrow = c.trend === "rising" ? "↗" : c.trend === "falling" ? "↘" : "→";
    const locStr = [c.rio_nome, c.municipio_nome ? `${c.municipio_nome}/${c.uf}` : c.gauge_region]
      .filter(Boolean)
      .join(" · ");

    const rightStat =
      c.q_ratio_bankfull != null
        ? `${t("sidebar.bfShort", { pct: Math.round(c.q_ratio_bankfull * 100) })} ${trendArrow}`
        : `${fmtNum(c.area_km2, 0)} km²`;

    const leftStat =
      c.vazao_m3s != null
        ? `Q ${fmtNum(c.vazao_m3s, 1)} m³/s${c.cota_m != null ? ` · ${fmtNum(c.cota_m, 2)}m` : ""}`
        : t("sidebar.qMedianPrefix", { q: c.q50 != null ? fmtNum(c.q50, 1) : "—" });

    const dispSev = getDisplaySeverity(c);
    const showFcAlert =
      STATE.forecastDayOffset === 0 &&
      (c.forecast_severity === "flood" || c.forecast_severity === "severe") &&
      c.severity !== "flood" &&
      c.severity !== "severe";
    const rightStatHtml = showFcAlert
      ? `<span class="forecast-pill-mini">${escapeHtml(t("sidebar.forecastFlood"))}</span>`
      : `<span class="mono">${escapeHtml(rightStat)}</span>`;

    btn.innerHTML = `
      <div class="basin-item-top">
        <span class="basin-name">${escapeHtml(c.gauge_name)}</span>
        <span class="severity-badge severity-${dispSev}">${escapeHtml(severityLabel(dispSev))}</span>
      </div>
      <div class="basin-loc">${escapeHtml(locStr)}</div>
      <div class="basin-item-stats">
        <span class="mono">${escapeHtml(leftStat)}</span>
        ${rightStatHtml}
      </div>
    `;
    btn.addEventListener("click", () => selectBasin(c.gauge_id));
    li.appendChild(btn);
    frag.appendChild(li);
  }

  ul.replaceChildren(frag);
}

// --- Select Basin & Compute/Display Real DEM/HAND Inundation ---
function updateSelectedBasinStaticLabels(detail) {
  const meta = detail.meta;
  const info = detail.station_info || {};
  const bankfull = meta.bankfull_depth_m || 2.5;
  document.getElementById("map-basin-subtitle").textContent = `${meta.gauge_name} · ${
    info.rio_nome || meta.gauge_region
  }${info.municipio_nome ? ` (${info.municipio_nome}/${info.uf})` : ""}`;
  const areaBadge = document.getElementById("map-area-badge");
  areaBadge.textContent = t("map.areaBadge", {
    area: fmtNum(meta.area_km2, 1),
  });
  areaBadge.hidden = false;
  document.getElementById("legend-bankfull-label").textContent = t("map.legend.gaugeBankfull", {
    m: fmtNum(bankfull, 1),
  });
  const estPill = document.getElementById("hand-estimate-pill");
  if (estPill) {
    const px = detail.hand?.pixel_size_m;
    estPill.title =
      px != null
        ? t("map.estimateNoteWithPx", { px: fmtNum(px, 0) })
        : t("map.estimateNoteTitle");
  }
}

async function selectBasin(gaugeId, { initialLevel = null, pushHistory = true } = {}) {
  stopForecastPlayback();
  const nextId = String(gaugeId);
  const changed = nextId !== STATE.selectedId;
  STATE.selectedId = nextId;
  STATE.customTransect = null;
  STATE.fullRelief = false;
  document.getElementById("btn-zoom-relief").setAttribute("aria-pressed", "false");
  highlightActiveListItem();
  refreshOverviewLayerStyles();

  const summary = STATE.catchmentsById.get(STATE.selectedId);
  if (summary) {
    document.getElementById("map-basin-subtitle").textContent = `${summary.gauge_name} · ${
      summary.rio_nome || summary.gauge_region
    }${summary.municipio_nome ? ` (${summary.municipio_nome}/${summary.uf})` : ""}`;
    const areaBadge = document.getElementById("map-area-badge");
    areaBadge.textContent = t("map.areaBadge", {
      area: fmtNum(summary.area_km2, 1),
    });
    areaBadge.hidden = false;
  }

  setMapLoading(true, t("map.loadingBasin"));
  try {
    const resp = await fetch(`/api/catchment/${encodeURIComponent(STATE.selectedId)}/detail`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const detail = await resp.json();
    STATE.detail = detail;
    STATE.handGrid = decodeUint16Base64(detail.hand.hand_u16_cm_b64);

    const bankfull = detail.meta.bankfull_depth_m || 2.5;
    const liveWl = detail.live?.hand_water_level_m ?? Number((bankfull * 0.45).toFixed(2));
    STATE.liveWaterLevelM = liveWl;

    const slider = document.getElementById("stage-slider");
    slider.disabled = false;
    const maxSlider = Math.max(12, Math.min(45, Math.ceil(bankfull * 3.5)));
    const targetWl =
      initialLevel != null ? Math.max(0, Math.min(maxSlider, initialLevel)) : liveWl;
    STATE.waterLevelM = targetWl;

    slider.max = String(maxSlider);
    slider.value = String(Math.min(maxSlider, targetWl));

    updateSelectedBasinStaticLabels(detail);
    document.getElementById("btn-fit-basin").hidden = false;
    document.getElementById("hand-estimate-pill").hidden = false;

    mountBasinMapLayers(detail);
    updateDynamicFloodVisuals({ syncUrl: false });
    renderHydrographAndBaselines(detail);
    syncUrlState({ push: pushHistory && changed });
  } catch (err) {
    console.error("Basin detail error:", err);
    document.getElementById("map-basin-subtitle").textContent = t("map.loadError");
  } finally {
    setMapLoading(false);
  }
}

function renderEmptyInspectorState() {
  STATE.fullRelief = false;
  STATE.customTransect = null;
  STATE.waterLevelM = 3.0;
  STATE.liveWaterLevelM = 3.0;

  const zoomBtn = document.getElementById("btn-zoom-relief");
  if (zoomBtn) zoomBtn.setAttribute("aria-pressed", "false");

  const slider = document.getElementById("stage-slider");
  slider.min = "0";
  slider.max = "18";
  slider.value = "3.0";
  slider.disabled = true;
  document.getElementById("stage-readout").textContent = "— m";
  const badge = document.getElementById("stage-mode-badge");
  badge.textContent = t("sim.modeBaseline");
  badge.className = "mode-pill mode-live";
  const fcBtn = document.getElementById("btn-preview-forecast");
  fcBtn.hidden = true;
  fcBtn.textContent = "";
  fcBtn.title = "";
  fcBtn.classList.remove("is-alert");
  document.getElementById("btn-reset-live").hidden = true;
  document.getElementById("transect-meta").textContent = t("cs.dragHint");
  document.getElementById("hydrograph-subtitle").textContent = t("hydro.subtitleDefault");

  const peakBadge = document.getElementById("forecast-peak-badge");
  if (peakBadge) {
    peakBadge.hidden = true;
    peakBadge.textContent = "";
    peakBadge.title = "";
    peakBadge.classList.remove("is-alert");
  }
  const sevBadge = document.getElementById("severity-badge");
  sevBadge.className = "severity-badge severity-offline";
  sevBadge.textContent = "—";
  sevBadge.removeAttribute("title");

  for (const id of [
    "metric-flood-area",
    "metric-flood-pct",
    "metric-overbank",
    "metric-bankfull",
    "metric-discharge",
    "metric-q-ratio",
    "metric-cota",
    "metric-rain",
    "metric-pop-risk",
    "metric-pop-sub",
    "baseline-years",
  ]) {
    const el = document.getElementById(id);
    if (el) {
      el.textContent = "—";
      el.style.color = "";
    }
  }
  document.getElementById("baseline-meter").innerHTML = "";
  document.getElementById("station-facts").innerHTML = "";

  STATE.crossSectionPlot = null;
  STATE.hydrographPlot = null;

  const csSvg = document.getElementById("cross-section-svg");
  csSvg.innerHTML = "";
  csSvg.classList.remove("is-interactive");
  hideCrossSectionHover();
  const csEmpty = document.getElementById("cross-section-empty");
  csEmpty.textContent = t("cs.emptyPrompt");
  csEmpty.hidden = false;

  const hySvg = document.getElementById("hydrograph-svg");
  hySvg.innerHTML = "";
  hySvg.classList.remove("is-interactive");
  hideHydrographHover();
  const hyEmpty = document.getElementById("hydrograph-empty");
  hyEmpty.textContent = t("hydro.emptyPrompt");
  hyEmpty.hidden = false;
}

function clearSelectedBasinView({ syncUrl = false } = {}) {
  STATE.selectedId = null;
  STATE.detail = null;
  STATE.handGrid = null;
  removeBasinMapLayers();
  refreshOverviewLayerStyles();
  highlightActiveListItem();
  document.getElementById("btn-fit-basin").hidden = true;
  const estPill = document.getElementById("hand-estimate-pill");
  if (estPill) {
    estPill.hidden = true;
    estPill.title = t("map.estimateNoteTitle");
  }
  document.getElementById("map-basin-subtitle").textContent = t("map.selectPrompt");
  const areaBadge = document.getElementById("map-area-badge");
  areaBadge.textContent = "";
  areaBadge.hidden = true;
  document.getElementById("legend-bankfull-label").textContent = t("map.legend.gaugeDefault");
  renderEmptyInspectorState();
  if (syncUrl) {
    syncUrlState({ push: true });
  }
}

function removeBasinMapLayers() {
  if (handImageOverlay) {
    map.removeLayer(handImageOverlay);
    handImageOverlay = null;
  }
  if (selectedBoundaryLayer) {
    map.removeLayer(selectedBoundaryLayer);
    selectedBoundaryLayer = null;
  }
  if (streamsLayer) {
    map.removeLayer(streamsLayer);
    streamsLayer = null;
  }
  if (gaugeMarker) {
    map.removeLayer(gaugeMarker);
    gaugeMarker = null;
  }
  if (transectLine) {
    map.removeLayer(transectLine);
    transectLine = null;
  }
  if (handleA) {
    map.removeLayer(handleA);
    handleA = null;
  }
  if (handleB) {
    map.removeLayer(handleB);
    handleB = null;
  }
}

function updateGaugeMarkerTooltip(meta) {
  if (!gaugeMarker) return;
  gaugeMarker.unbindTooltip();
  gaugeMarker.bindTooltip(
    t("map.gaugeTooltip", { id: meta.gauge_id, name: escapeHtml(meta.gauge_name) }),
    { direction: "right", offset: [10, 0] }
  );
}

function mountBasinMapLayers(detail) {
  removeBasinMapLayers();
  const hand = detail.hand;
  const meta = detail.meta;
  const [south, west, north, east] = hand.bounds;

  selectedBoundaryLayer = L.geoJSON(hand.boundary_geojson, {
    style: {
      color: "#111827",
      weight: 2.4,
      fillOpacity: 0,
    },
    interactive: false,
  }).addTo(map);

  streamsLayer = L.layerGroup(
    hand.streams.map((coords) =>
      L.polyline(coords, {
        color: "#2563eb",
        weight: 1.8,
        opacity: 0.82,
        interactive: false,
      })
    )
  );
  if (document.getElementById("toggle-streams").checked) {
    streamsLayer.addTo(map);
  }

  const gaugeIcon = L.divIcon({
    className: "",
    html: `<div class="ana-gauge-pin" title="${escapeHtml(meta.gauge_id)}"></div>`,
    iconSize: [18, 18],
    iconAnchor: [9, 9],
  });
  gaugeMarker = L.marker([meta.gauge_lat, meta.gauge_lon], {
    icon: gaugeIcon,
    zIndexOffset: 700,
  }).addTo(map);
  updateGaugeMarkerTooltip(meta);

  const ptA = hand.transect.point_a;
  const ptB = hand.transect.point_b;
  transectLine = L.polyline([ptA, ptB], {
    color: "#1f2937",
    weight: 2,
    dashArray: "6 5",
    opacity: 0.9,
  });

  const iconA = L.divIcon({
    className: "",
    html: `<div class="transect-handle">A</div>`,
    iconSize: [26, 26],
    iconAnchor: [13, 13],
  });
  const iconB = L.divIcon({
    className: "",
    html: `<div class="transect-handle">A&prime;</div>`,
    iconSize: [26, 26],
    iconAnchor: [13, 13],
  });

  handleA = L.marker(ptA, { icon: iconA, draggable: true, zIndexOffset: 800 });
  handleB = L.marker(ptB, { icon: iconB, draggable: true, zIndexOffset: 800 });

  const onDragTransect = () => {
    const a = handleA.getLatLng();
    const b = handleB.getLatLng();
    transectLine.setLatLngs([a, b]);
    STATE.customTransect = { pointA: [a.lat, a.lng], pointB: [b.lat, b.lng] };
    renderCrossSection();
  };

  handleA.on("drag", onDragTransect);
  handleB.on("drag", onDragTransect);

  if (document.getElementById("toggle-transect").checked) {
    transectLine.addTo(map);
    handleA.addTo(map);
    handleB.addTo(map);
  }

  map.flyToBounds(
    [
      [south, west],
      [north, east],
    ],
    { padding: [26, 26], duration: 0.85 }
  );
}

function setTransectVisibility(visible) {
  if (!transectLine || !handleA || !handleB) return;
  if (visible) {
    transectLine.addTo(map);
    handleA.addTo(map);
    handleB.addTo(map);
  } else {
    map.removeLayer(transectLine);
    map.removeLayer(handleA);
    map.removeLayer(handleB);
  }
}

// --- 60 FPS Client-Side HAND Flood Inundation Canvas Renderer ---
function renderHandOverlay() {
  if (!STATE.detail || !STATE.handGrid) return { floodedPixels: 0, pct: 0, areaKm2: 0 };

  const hand = STATE.detail.hand;
  const w = hand.width;
  const h = hand.height;
  const showTerrain = document.getElementById("toggle-terrain").checked;
  const wlCm = Math.round(STATE.waterLevelM * 100);
  const maxHandCm = Math.max(1000, Math.round((hand.hand_p50_m || 25) * 240));

  if (handCanvas.width !== w || handCanvas.height !== h) {
    handCanvas.width = w;
    handCanvas.height = h;
  }

  const imgData = handCtx.createImageData(w, h);
  const px = imgData.data;
  const grid = STATE.handGrid;

  let floodedPixels = 0;
  let totalValid = 0;

  for (let i = 0; i < grid.length; i++) {
    const v = grid[i];
    if (v === 65535) continue;
    totalValid++;
    const off = i * 4;

    if (v <= wlCm && wlCm > 0) {
      floodedPixels++;
      const depthNorm = Math.min(1, (wlCm - v) / Math.max(120, wlCm));
      const col = i % w;
      const row = (i - col) / w;
      // Subtle diagonal cartographic hatching signals modeled topographic estimate vs observed water
      const onHatch = (col + row) % 5 === 0;
      px[off] = Math.round((onHatch ? 148 : 88) - depthNorm * 52);
      px[off + 1] = Math.round((onHatch ? 194 : 150) - depthNorm * 48);
      px[off + 2] = Math.round(252 - depthNorm * 12);
      px[off + 3] = Math.round((onHatch ? 115 : 152) + depthNorm * 72);
    } else if (showTerrain) {
      const elevNorm = Math.min(1, (v - wlCm) / maxHandCm);
      px[off] = Math.round(174 - elevNorm * 32);
      px[off + 1] = Math.round(205 - elevNorm * 22);
      px[off + 2] = Math.round(176 - elevNorm * 28);
      px[off + 3] = Math.round(78 + elevNorm * 42);
    }
  }

  handCtx.putImageData(imgData, 0, 0);
  const dataUrl = handCanvas.toDataURL("image/png");
  const [south, west, north, east] = hand.bounds;

  if (!handImageOverlay) {
    handImageOverlay = L.imageOverlay(
      dataUrl,
      [
        [south, west],
        [north, east],
      ],
      { opacity: 0.94, interactive: false }
    ).addTo(map);
  } else {
    handImageOverlay.setUrl(dataUrl);
  }

  if (selectedBoundaryLayer) selectedBoundaryLayer.bringToFront();

  const pct = totalValid > 0 ? (floodedPixels / totalValid) * 100 : 0;
  const areaKm2 = (STATE.detail.meta.area_km2 * pct) / 100;
  return { floodedPixels, pct, areaKm2 };
}

function fmtPopCount(val) {
  if (val == null || Number.isNaN(Number(val))) return "—";
  const n = Math.max(0, Math.round(Number(val)));
  return new Intl.NumberFormat(window.I18N.lang, { maximumFractionDigits: 0 }).format(n);
}

function estimateExposedPopulation(meta, waterLevelM, floodedAreaKm2) {
  if (!meta || meta.pop_total == null) return null;
  const total = Math.max(0, Number(meta.pop_total));
  if (total === 0) return { count: 0, pct: 0, total: 0, method: "density" };

  const levels = meta.pop_hand_levels_m;
  const curve = meta.pop_by_hand;
  if (Array.isArray(levels) && Array.isArray(curve) && levels.length === curve.length && levels.length >= 2) {
    let est = curve[curve.length - 1];
    if (waterLevelM <= levels[0]) {
      est = curve[0];
    } else {
      for (let i = 1; i < levels.length; i++) {
        if (waterLevelM <= levels[i]) {
          const span = Math.max(1e-6, levels[i] - levels[i - 1]);
          const frac = (waterLevelM - levels[i - 1]) / span;
          est = curve[i - 1] + frac * (curve[i] - curve[i - 1]);
          break;
        }
      }
    }
    const count = Math.min(total, Math.max(0, Math.round(est)));
    return { count, pct: (count / total) * 100, total, method: "hand" };
  }

  const density = Number(meta.pop_density_km2) || 0;
  const count = Math.min(total, Math.max(0, Math.round(floodedAreaKm2 * density)));
  return { count, pct: (count / total) * 100, total, method: "density" };
}

function updateDynamicFloodVisuals({ syncUrl = false } = {}) {
  if (!STATE.detail) return;
  const stats = renderHandOverlay();
  renderCrossSection();

  const meta = STATE.detail.meta;
  const live = STATE.detail.live;
  const bankfull = meta.bankfull_depth_m || 2.5;
  const wl = STATE.waterLevelM;
  const isSimulated = Math.abs(wl - STATE.liveWaterLevelM) > 0.04;

  const fc = STATE.detail.forecast;
  const fcPeakWl = fc?.peak_hand_m != null ? Number(fc.peak_hand_m) : null;
  const isAtForecastPeak = fcPeakWl != null && Math.abs(wl - fcPeakWl) <= 0.04;

  document.getElementById("stage-readout").textContent = `${fmtNum(wl, 2)} m`;
  const badge = document.getElementById("stage-mode-badge");
  if (isSimulated && isAtForecastPeak) {
    badge.textContent = t("sim.modeForecast");
    badge.className = "mode-pill mode-forecast";
  } else {
    badge.textContent = isSimulated ? t("sim.modeSim") : live ? t("sim.modeLive") : t("sim.modeBaseline");
    badge.className = `mode-pill ${isSimulated ? "mode-sim" : "mode-live"}`;
  }
  document.getElementById("btn-reset-live").hidden = !isSimulated;

  const fcBtn = document.getElementById("btn-preview-forecast");
  if (fcPeakWl != null && !isAtForecastPeak) {
    fcBtn.hidden = false;
    fcBtn.textContent = t("sim.previewPeak", { m: fmtNum(fcPeakWl, 1) });
    fcBtn.title = fc.peak_date
      ? t("hydro.peakTitle", { q: fmtNum(fc.peak_q_m3s, 1), date: fmtShortDay(fc.peak_date) })
      : "";
    fcBtn.classList.toggle(
      "is-alert",
      fc.peak_severity === "flood" || fc.peak_severity === "severe"
    );
  } else {
    fcBtn.hidden = true;
  }

  document.getElementById("metric-flood-area").textContent = `~${fmtNum(stats.areaKm2, 1)} km²`;
  document.getElementById("metric-flood-pct").textContent = t("sim.pctOfBasin", {
    pct: fmtNum(stats.pct, 1),
  });

  const overbank = wl - bankfull;
  const obEl = document.getElementById("metric-overbank");
  obEl.textContent = overbank > 0 ? `+${fmtNum(overbank, 2)} m` : `${fmtNum(overbank, 2)} m`;
  obEl.style.color = overbank > 0 ? "var(--gauge-red)" : "var(--normal-green)";
  document.getElementById("metric-bankfull").textContent = t("sim.bankfullSub", {
    m: fmtNum(bankfull, 2),
  });

  if (live) {
    document.getElementById("metric-discharge").textContent =
      live.vazao_m3s != null ? `${fmtNum(live.vazao_m3s, 1)} m³/s` : "—";
    document.getElementById("metric-q-ratio").textContent =
      live.q_ratio_bankfull != null
        ? t("sim.pctBankfullQ", { pct: Math.round(live.q_ratio_bankfull * 100) })
        : window.I18N.tReturnPeriod(live.return_period_label);
    document.getElementById("metric-cota").textContent =
      live.cota_m != null ? `${fmtNum(live.cota_m, 2)} m` : "—";
    document.getElementById("metric-rain").textContent = t("sim.rainSub", {
      mm: fmtNum(live.chuva_24h_mm ?? 0, 1),
    });
  } else {
    document.getElementById("metric-discharge").textContent =
      meta.stats?.q50 != null ? `${fmtNum(meta.stats.q50, 1)} m³/s` : "—";
    document.getElementById("metric-q-ratio").textContent = t("sim.medianFallback");
    document.getElementById("metric-cota").textContent = "—";
    document.getElementById("metric-rain").textContent = t("sim.offlineSub");
  }

  const popEst = estimateExposedPopulation(meta, wl, stats.areaKm2);
  const popValEl = document.getElementById("metric-pop-risk");
  const popSubEl = document.getElementById("metric-pop-sub");
  if (popEst) {
    popValEl.textContent = t("sim.popValue", { n: fmtPopCount(popEst.count) });
    popValEl.style.color = popEst.count > 0 && overbank > 0 ? "var(--gauge-red)" : "var(--text-primary)";
    popSubEl.textContent = t(
      popEst.method === "hand" ? "sim.popSubHand" : "sim.popSubDensity",
      { pct: fmtNum(popEst.pct, 1), total: fmtPopCount(popEst.total) }
    );
  } else {
    popValEl.textContent = "—";
    popValEl.style.color = "var(--text-primary)";
    popSubEl.textContent = t("sim.popUnavailable");
  }

  if (syncUrl) {
    syncUrlState({ push: false });
  }
}

// --- Sample Real HAND Transect Client-Side (for draggable A–A') ---
function getActiveTransectProfile() {
  const hand = STATE.detail.hand;
  if (!STATE.customTransect) {
    return hand.transect;
  }

  const { pointA, pointB } = STATE.customTransect;
  const [south, west, north, east] = hand.bounds;
  const w = hand.width;
  const h = hand.height;
  const n = 120;

  const rA = ((north - pointA[0]) / (north - south)) * (h - 1);
  const cA = ((pointA[1] - west) / (east - west)) * (w - 1);
  const rB = ((north - pointB[0]) / (north - south)) * (h - 1);
  const cB = ((pointB[1] - west) / (east - west)) * (w - 1);

  const vals = [];
  for (let i = 0; i < n; i++) {
    const tFrac = i / (n - 1);
    const r = Math.max(0, Math.min(h - 1, Math.round(rA + (rB - rA) * tFrac)));
    const c = Math.max(0, Math.min(w - 1, Math.round(cA + (cB - cA) * tFrac)));
    const v = STATE.handGrid[r * w + c];
    vals.push(v === 65535 ? null : v / 100);
  }

  const validVals = vals.filter((x) => x != null);
  const fallback = validVals.length ? validVals[validVals.length - 1] : 0;
  const handM = vals.map((x) => (x != null ? Number(x.toFixed(2)) : fallback));

  let minIdx = 0;
  for (let i = 1; i < handM.length; i++) {
    if (handM[i] < handM[minIdx]) minIdx = i;
  }

  const midLat = ((pointA[0] + pointB[0]) / 2) * (Math.PI / 180);
  const dLatKm = (pointB[0] - pointA[0]) * 110.57;
  const dLonKm = (pointB[1] - pointA[1]) * 111.32 * Math.cos(midLat);
  const totalLenKm = Math.max(0.2, Math.hypot(dLatKm, dLonKm));

  const distKm = handM.map((_, i) =>
    Number((((i - minIdx) / Math.max(1, n - 1)) * totalLenKm).toFixed(2))
  );

  return {
    length_km: Number(totalLenKm.toFixed(2)),
    dist_km: distKm,
    hand_m: handM,
  };
}

// --- Valley Cross-Section SVG (Directly modeled after example-of-user-interface.png) ---
function renderCrossSection() {
  if (!STATE.detail) return;
  document.getElementById("cross-section-empty").hidden = true;
  const svg = document.getElementById("cross-section-svg");
  const tr = getActiveTransectProfile();
  const bankfull = STATE.detail.meta.bankfull_depth_m || 2.5;
  const wl = STATE.waterLevelM;
  const liveCota = STATE.detail.live?.cota_m;

  document.getElementById("transect-meta").textContent = t("cs.meta", {
    km: fmtNum(tr.length_km, 1),
    px: fmtNum(STATE.detail.hand.pixel_size_m, 0),
    custom: STATE.customTransect ? t("cs.customSuffix") : "",
  });

  const W = 640;
  const H = 270;
  const padL = 48;
  const padR = 22;
  const padT = 22;
  const padB = 34;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const dists = tr.dist_km;
  const heights = tr.hand_m;
  const minX = dists[0];
  const maxX = dists[dists.length - 1];
  const xSpan = Math.max(0.1, maxX - minX);

  const rawMaxH = Math.max(...heights, bankfull * 2, wl * 1.5);
  const yMax = STATE.fullRelief
    ? Math.max(20, Math.ceil(rawMaxH / 10) * 10)
    : Math.max(15, Math.ceil(Math.max(bankfull * 3.4, wl * 2.3) / 5) * 5);

  const sx = (d) => padL + ((d - minX) / xSpan) * plotW;
  const sy = (h) => padT + plotH - (Math.min(h, yMax) / yMax) * plotH;

  const terrainPts = dists.map((d, i) => [sx(d), sy(heights[i])]);
  const terrainLinePath = terrainPts
    .map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`)
    .join(" ");
  const terrainFillPath = `${terrainLinePath} L${sx(maxX).toFixed(1)},${sy(0).toFixed(1)} L${sx(minX).toFixed(
    1
  )},${sy(0).toFixed(1)} Z`;

  const waterPolys = [];
  const waterTopLines = [];
  let seg = [];

  for (let i = 0; i < dists.length; i++) {
    const hVal = heights[i];
    if (hVal < wl) {
      if (seg.length === 0 && i > 0) {
        const hPrev = heights[i - 1];
        const frac = (hPrev - wl) / Math.max(0.001, hPrev - hVal);
        const dCross = dists[i - 1] + (dists[i] - dists[i - 1]) * frac;
        seg.push([sx(dCross), sy(wl)]);
      }
      seg.push([sx(dists[i]), sy(hVal)]);
    } else if (seg.length > 0) {
      const hPrev = heights[i - 1];
      const frac = (wl - hPrev) / Math.max(0.001, hVal - hPrev);
      const dCross = dists[i - 1] + (dists[i] - dists[i - 1]) * frac;
      seg.push([sx(dCross), sy(wl)]);
      finalizeWaterSeg(seg, sy(wl), waterPolys, waterTopLines);
      seg = [];
    }
  }
  if (seg.length > 1) {
    finalizeWaterSeg(seg, sy(wl), waterPolys, waterTopLines);
  }

  let zeroIdx = 0;
  for (let i = 1; i < dists.length; i++) {
    if (Math.abs(dists[i]) < Math.abs(dists[zeroIdx])) zeroIdx = i;
  }
  const xZero = sx(dists[zeroIdx]);
  const yWater = sy(wl);
  const yThalweg = sy(heights[zeroIdx]);
  const yBankfull = sy(bankfull);

  const yStep = yMax <= 20 ? 5 : yMax <= 50 ? 10 : Math.ceil(yMax / 4 / 10) * 10;
  let yTicksHtml = "";
  for (let v = 0; v <= yMax; v += yStep) {
    const y = sy(v);
    yTicksHtml += `
      <line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#e5e7eb" stroke-width="1" />
      <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#6b7280" font-size="11" font-family="Inter, sans-serif">${v}m</text>
    `;
  }

  // Collision-aware X-axis ticks: always keep 0 km, then add endpoints & midpoints only if >= 58px apart
  const candidateXTicks = [
    { d: 0, txt: "0 km" },
    { d: minX, txt: fmtNum(minX, 1) },
    { d: maxX, txt: `+${fmtNum(maxX, 1)}` },
    { d: minX / 2, txt: fmtNum(minX / 2, 1) },
    { d: maxX / 2, txt: `+${fmtNum(maxX / 2, 1)}` },
  ];
  const placedXTicks = [];
  for (const cand of candidateXTicks) {
    if (cand.d < minX - 1e-6 || cand.d > maxX + 1e-6) continue;
    const cx = sx(cand.d);
    if (placedXTicks.some((p) => Math.abs(p.x - cx) < 58)) continue;
    let anchor = "middle";
    let drawX = cx;
    if (cx - padL < 24) {
      anchor = "start";
      drawX = Math.max(padL, cx - 4);
    } else if (W - padR - cx < 24) {
      anchor = "end";
      drawX = Math.min(W - padR, cx + 4);
    }
    placedXTicks.push({ x: cx, drawX, anchor, txt: cand.txt });
  }
  placedXTicks.sort((a, b) => a.x - b.x);
  const xTicksHtml = placedXTicks
    .map(
      (tk) =>
        `<text x="${tk.drawX.toFixed(1)}" y="${H - 10}" text-anchor="${tk.anchor}" fill="#6b7280" font-size="11.5" font-family="JetBrains Mono, monospace">${tk.txt}</text>`
    )
    .join("");

  const isSim = Math.abs(wl - STATE.liveWaterLevelM) > 0.04;
  const stageCallout = isSim
    ? t("cs.simCallout", { m: fmtNum(wl, 2) })
    : liveCota != null && liveCota < 35
    ? t("cs.cotaCallout", { cota: fmtNum(liveCota, 2), wl: fmtNum(wl, 1) })
    : t("cs.handCallout", { wl: fmtNum(wl, 2) });

  const svgTitle = escapeHtml(t("cs.svgTitle"));
  const svgDesc = escapeHtml(
    t("cs.svgDesc", { km: fmtNum(tr.length_km, 1), bf: fmtNum(bankfull, 1), wl: fmtNum(wl, 2) })
  );
  const bfRawText = t("cs.bankfullLine", { m: fmtNum(bankfull, 1) });
  const bfText = escapeHtml(bfRawText);

  // Dynamically size callout clamping so long labels never cross the left/right plot margins
  const halfCalloutW = Math.ceil((stageCallout.length * 7.6) / 2) + 8;
  const calloutX = Math.max(padL + halfCalloutW, Math.min(W - padR - halfCalloutW, xZero));
  let calloutY = Math.max(padT + 16, yWater - 12);

  // Place Bankfull label on the opposite side of the thalweg when possible to prevent overlap
  const bfOnLeft = xZero > padL + plotW * 0.58;
  const bfLabelX = bfOnLeft ? padL + 6 : W - padR - 4;
  const bfAnchor = bfOnLeft ? "start" : "end";
  const bfLabelY = Math.max(padT + 14, yBankfull - 6);
  const bfEstWidth = bfRawText.length * 6.6 + 10;
  const bfMinX = bfOnLeft ? bfLabelX : bfLabelX - bfEstWidth;
  const bfMaxX = bfOnLeft ? bfLabelX + bfEstWidth : bfLabelX;
  const horizOverlap = calloutX + halfCalloutW > bfMinX && calloutX - halfCalloutW < bfMaxX;
  if (horizOverlap && Math.abs(calloutY - bfLabelY) < 18) {
    calloutY = Math.max(padT + 16, bfLabelY - 18);
  }

  svg.innerHTML = `
    <title id="cross-section-svg-title">${svgTitle}</title>
    <desc id="cross-section-svg-desc">${svgDesc}</desc>
    <defs>
      <pattern id="cs-water-hatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(-45)">
        <rect width="7" height="7" fill="rgba(59, 120, 246, 0.24)" />
        <line x1="0" y1="0" x2="0" y2="7" stroke="rgba(37, 99, 235, 0.32)" stroke-width="2" />
      </pattern>
    </defs>
    ${yTicksHtml}

    ${waterPolys.map((p) => `<path d="${p}" fill="url(#cs-water-hatch)" />`).join("")}
    ${waterTopLines
      .map(
        ([x1, x2, y]) =>
          `<line x1="${x1.toFixed(1)}" y1="${y.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y.toFixed(
            1
          )}" stroke="#3b78f6" stroke-width="2.2" stroke-dasharray="5 3" stroke-linecap="round" />`
      )
      .join("")}

    <path d="${terrainFillPath}" fill="#c9d8cb" fill-opacity="0.88" />
    <path d="${terrainLinePath}" fill="none" stroke="#111827" stroke-width="2" stroke-linejoin="round" />

    <line x1="${padL}" y1="${sy(0).toFixed(1)}" x2="${W - padR}" y2="${sy(0).toFixed(
    1
  )}" stroke="#111827" stroke-width="1.6" />

    <line x1="${padL}" y1="${yBankfull.toFixed(1)}" x2="${W - padR}" y2="${yBankfull.toFixed(
    1
  )}" stroke="#d93b30" stroke-width="1.6" stroke-dasharray="6 5" />
    <text x="${bfLabelX.toFixed(1)}" y="${bfLabelY.toFixed(
    1
  )}" text-anchor="${bfAnchor}" fill="#d93b30" font-size="11.5" font-weight="600" font-family="Inter, sans-serif" paint-order="stroke" stroke="#f3f4f6" stroke-width="3.5" stroke-linejoin="round">${bfText}</text>

    ${
      wl > 0.05
        ? `
      <line x1="${xZero.toFixed(1)}" y1="${yWater.toFixed(1)}" x2="${xZero.toFixed(1)}" y2="${yThalweg.toFixed(
            1
          )}" stroke="#3b78f6" stroke-width="2.2" />
      <circle cx="${xZero.toFixed(1)}" cy="${yWater.toFixed(1)}" r="5" fill="#3b78f6" stroke="#ffffff" stroke-width="1.6" />
      <text x="${calloutX.toFixed(1)}" y="${calloutY.toFixed(
            1
          )}" text-anchor="middle" fill="#111827" font-size="12.5" font-weight="700" font-family="JetBrains Mono, monospace" paint-order="stroke" stroke="rgba(255,255,255,0.92)" stroke-width="4" stroke-linejoin="round">${escapeHtml(
            stageCallout
          )}</text>
    `
        : ""
    }

    <text x="${padL + 2}" y="${padT - 7}" fill="#4b5563" font-size="11" font-weight="700">A</text>
    <text x="${W - padR - 2}" y="${padT - 7}" text-anchor="end" fill="#4b5563" font-size="11" font-weight="700">A&prime;</text>

    ${xTicksHtml}
    <g id="cross-section-hover-layer" style="display:none;pointer-events:none"></g>
  `;

  svg.classList.add("is-interactive");
  STATE.crossSectionPlot = {
    W,
    H,
    padL,
    padR,
    padT,
    padB,
    plotW,
    plotH,
    dists,
    heights,
    minX,
    maxX,
    xSpan,
    yMax,
    wl,
    bankfull,
  };
  hideCrossSectionHover();
}

function finalizeWaterSeg(seg, yWater, polys, topLines) {
  if (seg.length < 2) return;
  const xStart = seg[0][0];
  const xEnd = seg[seg.length - 1][0];
  const bottom = seg.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  polys.push(`${bottom} L${xEnd.toFixed(1)},${yWater.toFixed(1)} L${xStart.toFixed(1)},${yWater.toFixed(1)} Z`);
  topLines.push([xStart, xEnd, yWater]);
}

function daysUntilDateBrt(isoDate) {
  if (!isoDate) return null;
  const todayBrt = new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Sao_Paulo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
  const t0 = Date.parse(`${todayBrt}T12:00:00Z`);
  const t1 = Date.parse(`${String(isoDate).slice(0, 10)}T12:00:00Z`);
  if (Number.isNaN(t0) || Number.isNaN(t1)) return null;
  return Math.round((t1 - t0) / 86400000);
}

// --- Live 48h Hydrograph & CAMELS-BR Baselines ---
function renderHydrographAndBaselines(detail) {
  const meta = detail.meta;
  const info = detail.station_info || {};
  const live = detail.live;
  const forecast = detail.forecast || null;
  const stats = meta.stats || {};

  const sev = live?.severity || "offline";
  const badge = document.getElementById("severity-badge");
  badge.className = `severity-badge severity-${sev}`;
  badge.textContent = live
    ? `${severityLabel(sev)} · ${window.I18N.tReturnPeriod(live.return_period_label)}`
    : t("severity.offline");
  if (live && live.vazao_m3s != null) {
    const yearsStr = stats.year_min
      ? t("hydro.years", { min: stats.year_min, max: stats.year_max, n: stats.n_years || 0 })
      : "CAMELS-BR";
    badge.title = t("hydro.sevTipDischarge", {
      q: fmtNum(live.vazao_m3s, 1),
      years: yearsStr,
      q90: stats.q90 != null ? fmtNum(stats.q90, 1) : "—",
      qbf: stats.q_bankfull != null ? fmtNum(stats.q_bankfull, 1) : "—",
      q10: stats.q10_yr != null ? fmtNum(stats.q10_yr, 1) : "—",
    });
  } else if (live && live.cota_m != null) {
    const dbf = Number(meta.bankfull_depth_m || 2.5);
    badge.title = t("hydro.sevTipStage", {
      cota: fmtNum(live.cota_m, 2),
      dbf: fmtNum(dbf, 1),
      dbf14: fmtNum(dbf * 1.4, 1),
    });
  } else {
    badge.title = t("hydro.sevTipOffline");
  }

  const peakBadge = document.getElementById("forecast-peak-badge");
  if (peakBadge) {
    if (forecast?.peak_date) {
      const daysAhead = daysUntilDateBrt(forecast.peak_date);
      const shortDate = fmtShortDay(forecast.peak_date);
      peakBadge.textContent =
        daysAhead != null && daysAhead <= 0
          ? t("hydro.peakToday", { date: shortDate })
          : daysAhead === 1
          ? t("hydro.peakTomorrow", { date: shortDate })
          : t("hydro.peakInDays", { n: Math.max(2, daysAhead ?? 2), date: shortDate });
      peakBadge.title = t("hydro.peakTitle", {
        q: fmtNum(forecast.peak_q_m3s, 1),
        date: shortDate,
      });
      peakBadge.classList.toggle(
        "is-alert",
        forecast.peak_severity === "flood" || forecast.peak_severity === "severe"
      );
      peakBadge.hidden = false;
    } else {
      peakBadge.hidden = true;
    }
  }

  updateHydrographSubtitle(live, forecast);

  const svg = document.getElementById("hydrograph-svg");
  const hyEmpty = document.getElementById("hydrograph-empty");
  const series = (live?.series || []).filter((p) => p.vazao_m3s != null || p.cota_m != null);
  const fcDays = Array.isArray(forecast?.days) && forecast.days.length >= 2 ? forecast.days : null;
  const hasObs = series.length >= 2;
  const useQ = hasObs ? series.some((p) => p.vazao_m3s != null) : Boolean(fcDays);
  const showForecast = Boolean(fcDays && useQ);

  if (hasObs || showForecast) {
    hyEmpty.hidden = true;
    const obsVals = hasObs
      ? series.map((p) => (useQ ? p.vazao_m3s : p.cota_m)).filter((v) => v != null)
      : [];
    const fcQVals = showForecast ? fcDays.map((d) => d.q).filter((v) => v != null) : [];
    const fcLoVals = showForecast ? fcDays.map((d) => d.lo).filter((v) => v != null) : [];
    const fcHiVals = showForecast ? fcDays.map((d) => d.hi).filter((v) => v != null) : [];
    const coreMax = Math.max(
      ...obsVals,
      ...fcQVals,
      useQ && stats.q_bankfull ? stats.q_bankfull * 1.15 : 1
    );
    const cappedHi = fcHiVals.length ? Math.min(Math.max(...fcHiVals), coreMax * 1.55) : 0;
    const maxV = Math.max(coreMax, cappedHi, 1) * 1.08;
    const minV = Math.max(0, Math.min(...obsVals, ...fcQVals, ...fcLoVals) * 0.85);
    const vSpan = Math.max(0.5, maxV - minV);
    const rains = hasObs ? series.map((p) => p.chuva_mm || 0) : [];
    const maxRain = Math.max(5, ...rains);

    const maxLbl = fmtNum(maxV, 0);
    const minLbl = fmtNum(minV, 0);
    const yLabelChars = Math.max(maxLbl.length, minLbl.length);

    const W = 560;
    const H = 145;
    const yGap = 8;
    const pL = Math.ceil(14 + yLabelChars * 6 + yGap);
    const pR = 18;
    const pT = 18;
    const pB = 24;
    const pw = W - pL - pR;
    const ph = H - pT - pB;

    const sy = (v) =>
      Math.max(pT, Math.min(pT + ph, pT + ph - ((v - minV) / vSpan) * ph));

    const splitX = hasObs && showForecast ? pL + pw * 0.46 : W - pR;
    const obsW = hasObs ? splitX - pL : 0;
    const fcStartX = hasObs ? splitX : pL;
    const fcW = showForecast ? W - pR - fcStartX : 0;

    let rainBars = "";
    let areaD = "";
    let lineD = "";
    let obsNowDot = "";
    const samples = [];

    if (hasObs) {
      const sxObs = (i) => pL + (i / (series.length - 1)) * obsW;
      const barW = Math.max(2.5, obsW / series.length - 1.6);
      rainBars = series
        .map((p, i) => {
          const r = p.chuva_mm || 0;
          if (r <= 0) return "";
          const bh = (r / maxRain) * (ph * 0.45);
          return `<rect x="${(sxObs(i) - barW / 2).toFixed(1)}" y="${(pT + ph - bh).toFixed(1)}" width="${barW.toFixed(
            1
          )}" height="${bh.toFixed(1)}" rx="1.5" fill="rgba(59, 120, 246, 0.28)" />`;
        })
        .join("");

      const pts = [];
      for (let i = 0; i < series.length; i++) {
        const p = series[i];
        const v = useQ ? p.vazao_m3s : p.cota_m;
        const x = sxObs(i);
        const y = v != null ? sy(v) : pT + ph * 0.5;
        if (v != null) pts.push([x, y]);
        samples.push({
          kind: "obs",
          x,
          y,
          hasVal: v != null,
          ts: p.ts,
          vazao_m3s: p.vazao_m3s,
          cota_m: p.cota_m,
          chuva_mm: p.chuva_mm || 0,
        });
      }

      if (pts.length >= 2) {
        lineD = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
        areaD = `${lineD} L${pts[pts.length - 1][0].toFixed(1)},${(pT + ph).toFixed(1)} L${pts[0][0].toFixed(
          1
        )},${(pT + ph).toFixed(1)} Z`;
        obsNowDot = `<circle cx="${pts[pts.length - 1][0].toFixed(1)}" cy="${pts[pts.length - 1][1].toFixed(
          1
        )}" r="3.8" fill="#d93b30" stroke="#ffffff" stroke-width="1.5" />`;
      }
    }

    let fcBandPath = "";
    let fcLinePath = "";
    let nowDivider = "";
    if (showForecast) {
      // When combined with live ANA, stitch forecast cleanly from the last observed point at splitX
      const fcPlotDays = hasObs ? fcDays.slice(1) : fcDays;
      const denom = hasObs ? Math.max(1, fcPlotDays.length) : Math.max(1, fcPlotDays.length - 1);
      const sxFc = (j) => fcStartX + ((hasObs ? j + 1 : j) / denom) * fcW;

      const fcUpper = [];
      const fcLower = [];
      const fcMain = [];

      if (hasObs && obsVals.length) {
        const yNow = sy(obsVals[obsVals.length - 1]);
        fcUpper.push([splitX, yNow]);
        fcLower.push([splitX, yNow]);
        fcMain.push([splitX, yNow]);
        nowDivider = `<line x1="${splitX.toFixed(1)}" y1="${pT}" x2="${splitX.toFixed(1)}" y2="${(
          pT + ph
        ).toFixed(1)}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3 3" />`;
      }

      for (let j = 0; j < fcPlotDays.length; j++) {
        const d = fcPlotDays[j];
        const x = sxFc(j);
        const yQ = sy(d.q);
        const yHi = sy(d.hi);
        const yLo = sy(d.lo);
        fcMain.push([x, yQ]);
        fcUpper.push([x, yHi]);
        fcLower.push([x, yLo]);
        samples.push({
          kind: "fc",
          x,
          y: yQ,
          hasVal: true,
          date: d.d,
          q: d.q,
          lo: d.lo,
          hi: d.hi,
          anchored: Boolean(forecast.anchored),
        });
      }

      if (fcMain.length >= 2) {
        fcLinePath = fcMain.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
        const topStr = fcUpper.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
        const botStr = fcLower
          .slice()
          .reverse()
          .map(([x, y]) => `L${x.toFixed(1)},${y.toFixed(1)}`)
          .join(" ");
        fcBandPath = `${topStr} ${botStr} Z`;
      }
    }

    const bfLine =
      useQ && stats.q_bankfull && stats.q_bankfull <= maxV && stats.q_bankfull >= minV
        ? `<line x1="${pL}" y1="${sy(stats.q_bankfull).toFixed(1)}" x2="${W - pR}" y2="${sy(
            stats.q_bankfull
          ).toFixed(1)}" stroke="#d93b30" stroke-width="1.3" stroke-dasharray="5 4" />
           <text x="${W - pR - 2}" y="${(sy(stats.q_bankfull) - 4).toFixed(
             1
           )}" text-anchor="end" fill="#d93b30" font-size="10" font-weight="600" paint-order="stroke" stroke="#f3f4f6" stroke-width="3" stroke-linejoin="round">${escapeHtml(
             t("hydro.bankfullQ", { q: fmtNum(stats.q_bankfull, 1) })
           )}</text>`
        : "";

    let xAxisLabels = "";
    if (hasObs && showForecast) {
      const firstTick = fmtAxisTick(series[0].ts);
      const firstLbl = firstTick ? `${firstTick} BRT` : "";
      const lastFcLbl = fmtShortDay(fcDays[fcDays.length - 1].d);
      xAxisLabels = `
        <text x="${pL}" y="${H - 6}" fill="#6b7280" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(firstLbl)}</text>
        <text x="${splitX.toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#4b5563" font-size="10" font-weight="600" font-family="Inter, sans-serif">${escapeHtml(t("hydro.nowTick"))}</text>
        <text x="${W - pR}" y="${H - 6}" text-anchor="end" fill="#6d28d9" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(lastFcLbl)}</text>
      `;
    } else if (hasObs) {
      const firstTick = fmtAxisTick(series[0].ts);
      const lastTick = fmtAxisTick(series[series.length - 1].ts);
      const firstLbl = firstTick ? `${firstTick} BRT` : "";
      const lastLbl = lastTick ? `${lastTick} BRT` : "";
      xAxisLabels = `
        <text x="${pL}" y="${H - 6}" fill="#6b7280" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(firstLbl)}</text>
        <text x="${W - pR}" y="${H - 6}" text-anchor="end" fill="#6b7280" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(lastLbl)}</text>
      `;
    } else {
      const firstFcLbl = fmtShortDay(fcDays[0].d);
      const lastFcLbl = fmtShortDay(fcDays[fcDays.length - 1].d);
      xAxisLabels = `
        <text x="${pL}" y="${H - 6}" fill="#6d28d9" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(firstFcLbl)}</text>
        <text x="${W - pR}" y="${H - 6}" text-anchor="end" fill="#6d28d9" font-size="10" font-family="JetBrains Mono, monospace">${escapeHtml(lastFcLbl)}</text>
      `;
    }

    const chartTitleLbl =
      hasObs && showForecast
        ? t("hydro.yDischargeForecast")
        : hasObs
        ? useQ
          ? t("hydro.yDischarge")
          : t("hydro.yStage")
        : t("hydro.yForecastOnly");

    svg.innerHTML = `
      <line x1="${pL}" y1="${pT}" x2="${W - pR}" y2="${pT}" stroke="#e5e7eb" />
      <line x1="${pL}" y1="${pT + ph}" x2="${W - pR}" y2="${pT + ph}" stroke="#cbd5e1" />
      ${rainBars}
      ${areaD ? `<path d="${areaD}" fill="rgba(59, 120, 246, 0.14)" />` : ""}
      ${fcBandPath ? `<path d="${fcBandPath}" fill="rgba(124, 58, 237, 0.14)" />` : ""}
      ${nowDivider}
      ${lineD ? `<path d="${lineD}" fill="none" stroke="#2563eb" stroke-width="2.2" stroke-linejoin="round" />` : ""}
      ${fcLinePath ? `<path d="${fcLinePath}" fill="none" stroke="#7c3aed" stroke-width="2.1" stroke-dasharray="5 3.5" stroke-linejoin="round" />` : ""}
      ${bfLine}
      ${obsNowDot}
      <text x="${pL - yGap}" y="${pT + 4}" text-anchor="end" fill="#6b7280" font-size="10" font-family="JetBrains Mono, monospace">${maxLbl}</text>
      <text x="${pL - yGap}" y="${pT + ph + 3}" text-anchor="end" fill="#6b7280" font-size="10" font-family="JetBrains Mono, monospace">${minLbl}</text>
      <text x="${pL}" y="${pT - 5}" fill="#4b5563" font-size="10.5" font-weight="600">${escapeHtml(chartTitleLbl)}</text>
      ${xAxisLabels}
      <g id="hydrograph-hover-layer" style="display:none;pointer-events:none"></g>
    `;

    svg.classList.add("is-interactive");
    STATE.hydrographPlot = { W, H, pL, pR, pT, pB, pw, ph, samples };
    hideHydrographHover();
  } else {
    svg.innerHTML = "";
    svg.classList.remove("is-interactive");
    STATE.hydrographPlot = null;
    hideHydrographHover();
    hyEmpty.textContent = t("hydro.noLiveSeries", { id: meta.gauge_id });
    hyEmpty.hidden = false;
  }

  document.getElementById("baseline-years").textContent = stats.year_min
    ? t("hydro.years", { min: stats.year_min, max: stats.year_max, n: stats.n_years || 0 })
    : "—";

  const liveQ = live?.vazao_m3s;
  const thresholds = [
    { key: "hydro.q50", tipKey: "hydro.q50Tip", val: stats.q50, isMedian: true },
    { key: "hydro.q90", tipKey: "hydro.q90Tip", val: stats.q90, isMedian: false },
    { key: "hydro.qbf", tipKey: "hydro.qbfTip", val: stats.q_bankfull, isMedian: false },
    { key: "hydro.q10", tipKey: "hydro.q10Tip", val: stats.q10_yr, isMedian: false },
  ];
  document.getElementById("baseline-meter").innerHTML = thresholds
    .map((th) => {
      const exceeded = !th.isMedian && liveQ != null && th.val != null && liveQ >= th.val;
      return `
        <div class="base-chip${exceeded ? " exceeded" : ""}" title="${escapeHtml(t(th.tipKey))}">
          <span>${escapeHtml(t(th.key))}</span>
          <strong>${th.val != null ? `${fmtNum(th.val, 1)} m³/s` : "—"}</strong>
        </div>
      `;
    })
    .join("");

  const anaStationUrl = `https://www.snirh.gov.br/hidroweb/serieshistoricas?codigoEstacao=${encodeURIComponent(
    meta.gauge_id
  )}`;
  const facts = [
    [
      t("facts.code"),
      {
        label: meta.gauge_id,
        href: anaStationUrl,
        title: t("facts.codeLinkTitle", { id: meta.gauge_id }),
      },
    ],
    [t("facts.river"), info.rio_nome || "—"],
    [t("facts.location"), info.municipio_nome ? `${info.municipio_nome} / ${info.uf}` : meta.gauge_region],
    [t("facts.operator"), info.operadora || "ANA"],
    [t("facts.elev"), meta.elev_gauge_m != null ? `${fmtNum(meta.elev_gauge_m, 0)} m` : "—"],
    [t("facts.slope"), meta.slope_mean_m_km != null ? `${fmtNum(meta.slope_mean_m_km, 1)} m/km` : "—"],
    [t("facts.population"), meta.pop_total != null ? fmtPopCount(meta.pop_total) : "—"],
  ];
  document.getElementById("station-facts").innerHTML = facts
    .map(([k, v]) => {
      const valHtml =
        v && typeof v === "object" && v.href
          ? `<a class="fact-link" href="${escapeHtml(v.href)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(
              v.title
            )}" aria-label="${escapeHtml(v.title)}"><span>${escapeHtml(
              v.label
            )}</span><svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true" focusable="false"><path d="M6.25 3.25H3.75A1.5 1.5 0 0 0 2.25 4.75v7.5a1.5 1.5 0 0 0 1.5 1.5h7.5a1.5 1.5 0 0 0 1.5-1.5v-2.5M9.5 2.25h4.25v4.25M8 8l5.75-5.75" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></a>`
          : escapeHtml(String(v));
      return `<div><dt>${escapeHtml(k)}</dt><dd>${valHtml}</dd></div>`;
    })
    .join("");
}

// --- Interactive Chart Hover Tooltips ---
function positionChartTooltip(wrapEl, tipEl, svgEl, svgX, svgY, svgW, svgH) {
  const wrapRect = wrapEl.getBoundingClientRect();
  const svgRect = svgEl.getBoundingClientRect();
  if (!svgRect.width || !svgRect.height) return;

  const px = svgRect.left - wrapRect.left + (svgX / svgW) * svgRect.width;
  const py = svgRect.top - wrapRect.top + (svgY / svgH) * svgRect.height;

  tipEl.hidden = false;
  const tipW = tipEl.offsetWidth || 168;
  const tipH = tipEl.offsetHeight || 64;
  const pad = 6;
  const gap = 12;

  const preferRight = px < wrapRect.width * 0.56;
  let left = preferRight ? px + gap : px - tipW - gap;
  left = Math.max(pad, Math.min(wrapRect.width - tipW - pad, left));

  let top = py - tipH * 0.5;
  top = Math.max(pad, Math.min(wrapRect.height - tipH - pad, top));

  tipEl.style.left = `${left.toFixed(1)}px`;
  tipEl.style.top = `${top.toFixed(1)}px`;
}

function hideCrossSectionHover() {
  const tip = document.getElementById("cross-section-tooltip");
  if (tip) tip.hidden = true;
  const layer = document.getElementById("cross-section-hover-layer");
  if (layer) layer.style.display = "none";
}

function handleCrossSectionHover(e) {
  const plot = STATE.crossSectionPlot;
  if (!plot || !plot.dists.length) return;

  const svg = document.getElementById("cross-section-svg");
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return;

  const rawSvgX = ((e.clientX - rect.left) / rect.width) * plot.W;
  if (rawSvgX < plot.padL - 8 || rawSvgX > plot.W - plot.padR + 8) {
    hideCrossSectionHover();
    return;
  }

  const clampedX = Math.max(plot.padL, Math.min(plot.W - plot.padR, rawSvgX));
  const targetDist = plot.minX + ((clampedX - plot.padL) / plot.plotW) * plot.xSpan;

  let bestIdx = 0;
  let bestDiff = Math.abs(plot.dists[0] - targetDist);
  for (let i = 1; i < plot.dists.length; i++) {
    const diff = Math.abs(plot.dists[i] - targetDist);
    if (diff < bestDiff) {
      bestDiff = diff;
      bestIdx = i;
    }
  }

  const d = plot.dists[bestIdx];
  const h = plot.heights[bestIdx];
  const sx = plot.padL + ((d - plot.minX) / plot.xSpan) * plot.plotW;
  const sy = (val) => plot.padT + plot.plotH - (Math.min(val, plot.yMax) / plot.yMax) * plot.plotH;
  const yTerrain = sy(h);
  const depth = plot.wl - h;
  const isFlooded = depth > 0.02;
  const yWater = sy(plot.wl);

  const layer = document.getElementById("cross-section-hover-layer");
  if (layer) {
    layer.style.display = "";
    layer.innerHTML = `
      <line x1="${sx.toFixed(1)}" y1="${plot.padT}" x2="${sx.toFixed(1)}" y2="${(
      plot.padT + plot.plotH
    ).toFixed(1)}" stroke="#64748b" stroke-width="1" stroke-dasharray="3 3" />
      ${
        isFlooded
          ? `<line x1="${sx.toFixed(1)}" y1="${yWater.toFixed(1)}" x2="${sx.toFixed(
              1
            )}" y2="${yTerrain.toFixed(1)}" stroke="#2563eb" stroke-width="2.4" />
             <circle cx="${sx.toFixed(1)}" cy="${yWater.toFixed(
              1
            )}" r="3.6" fill="#3b78f6" stroke="#ffffff" stroke-width="1.4" />`
          : ""
      }
      <circle cx="${sx.toFixed(1)}" cy="${yTerrain.toFixed(
      1
    )}" r="4" fill="#111827" stroke="#ffffff" stroke-width="1.6" />
    `;
  }

  const distStr =
    Math.abs(d) < 0.05 ? "0 km" : `${d > 0 ? "+" : ""}${fmtNum(d, 1)} km`;
  const statusRow = isFlooded
    ? `<div class="chart-tooltip-row">
         <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#3b78f6"></span>${escapeHtml(
           t("cs.tipWaterDepth")
         )}</span>
         <span class="chart-tooltip-v is-water">${fmtNum(depth, 1)} m</span>
       </div>`
    : `<div class="chart-tooltip-row">
         <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#94a3b8"></span>${escapeHtml(
           t("cs.tipDry")
         )}</span>
         <span class="chart-tooltip-v is-dry">${escapeHtml(
           t("cs.tipAboveWater", { m: fmtNum(Math.max(0, h - plot.wl), 1) })
         )}</span>
       </div>`;

  const tip = document.getElementById("cross-section-tooltip");
  tip.innerHTML = `
    <div class="chart-tooltip-head">${escapeHtml(distStr)}</div>
    <div class="chart-tooltip-row">
      <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#428352"></span>${escapeHtml(
        t("cs.tipTerrain")
      )}</span>
      <span class="chart-tooltip-v">${fmtNum(h, 1)} m</span>
    </div>
    ${statusRow}
  `;

  positionChartTooltip(
    svg.parentElement,
    tip,
    svg,
    sx,
    isFlooded ? (yWater + yTerrain) / 2 : yTerrain,
    plot.W,
    plot.H
  );
}

function hideHydrographHover() {
  const tip = document.getElementById("hydrograph-tooltip");
  if (tip) tip.hidden = true;
  const layer = document.getElementById("hydrograph-hover-layer");
  if (layer) layer.style.display = "none";
}

function handleHydrographHover(e) {
  const plot = STATE.hydrographPlot;
  if (!plot || !plot.samples || plot.samples.length < 2) return;

  const svg = document.getElementById("hydrograph-svg");
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return;

  const rawSvgX = ((e.clientX - rect.left) / rect.width) * plot.W;
  if (rawSvgX < plot.pL - 8 || rawSvgX > plot.W - plot.pR + 8) {
    hideHydrographHover();
    return;
  }

  const clampedX = Math.max(plot.pL, Math.min(plot.W - plot.pR, rawSvgX));
  let best = plot.samples[0];
  let bestDiff = Math.abs(best.x - clampedX);
  for (let i = 1; i < plot.samples.length; i++) {
    const diff = Math.abs(plot.samples[i].x - clampedX);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = plot.samples[i];
    }
  }

  const sx = best.x;
  const sy = best.y;
  const dotColor = best.kind === "fc" ? "#7c3aed" : "#2563eb";

  const layer = document.getElementById("hydrograph-hover-layer");
  if (layer) {
    layer.style.display = "";
    layer.innerHTML = `
      <line x1="${sx.toFixed(1)}" y1="${plot.pT}" x2="${sx.toFixed(1)}" y2="${(
      plot.pT + plot.ph
    ).toFixed(1)}" stroke="#64748b" stroke-width="1" stroke-dasharray="3 3" />
      ${
        best.hasVal
          ? `<circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(
              1
            )}" r="4.2" fill="${dotColor}" stroke="#ffffff" stroke-width="1.6" />`
          : ""
      }
    `;
  }

  const tip = document.getElementById("hydrograph-tooltip");
  if (best.kind === "fc") {
    const head = t("hydro.tipForecastHead", { date: fmtShortDay(best.date) });
    const note = best.anchored ? t("hydro.tipAnchored") : t("hydro.tipModeled");
    tip.innerHTML = `
      <div class="chart-tooltip-head">${escapeHtml(head)}</div>
      <div class="chart-tooltip-row">
        <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#a78bfa"></span>${escapeHtml(
          t("hydro.tipExpected")
        )}</span>
        <span class="chart-tooltip-v is-forecast">${fmtNum(best.q, 1)} m³/s</span>
      </div>
      <div class="chart-tooltip-row">
        <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#7c3aed"></span>${escapeHtml(
          t("hydro.tipRange")
        )}</span>
        <span class="chart-tooltip-v">${fmtNum(best.lo, 0)}–${fmtNum(best.hi, 0)} m³/s</span>
      </div>
      <div class="chart-tooltip-note">${escapeHtml(note)}</div>
    `;
  } else {
    const rows = [];
    if (best.vazao_m3s != null) {
      rows.push(
        `<div class="chart-tooltip-row">
           <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#3b78f6"></span>${escapeHtml(
             t("hydro.tipDischarge")
           )}</span>
           <span class="chart-tooltip-v">${fmtNum(best.vazao_m3s, 1)} m³/s</span>
         </div>`
      );
    }
    if (best.cota_m != null) {
      rows.push(
        `<div class="chart-tooltip-row">
           <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#60a5fa"></span>${escapeHtml(
             t("hydro.tipStage")
           )}</span>
           <span class="chart-tooltip-v">${fmtNum(best.cota_m, 2)} m</span>
         </div>`
      );
    }
    rows.push(
      `<div class="chart-tooltip-row">
         <span class="chart-tooltip-k"><span class="chart-tooltip-dot" style="background:#93c5fd"></span>${escapeHtml(
           t("hydro.tipRain")
         )}</span>
         <span class="chart-tooltip-v is-water">${fmtNum(best.chuva_mm || 0, 1)} mm</span>
       </div>`
    );
    tip.innerHTML = `
      <div class="chart-tooltip-head">${escapeHtml(fmtDate(best.ts))}</div>
      ${rows.join("")}
    `;
  }

  positionChartTooltip(svg.parentElement, tip, svg, sx, sy, plot.W, plot.H);
}

// --- Helpers ---
function highlightActiveListItem() {
  document.querySelectorAll(".basin-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.gid === STATE.selectedId);
  });
}

function setMapLoading(show, text) {
  const el = document.getElementById("map-loading");
  if (text) document.getElementById("map-loading-text").textContent = text;
  el.hidden = !show;
}

function decodeUint16Base64(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return new Uint16Array(bytes.buffer);
}

function escapeHtml(str) {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}
