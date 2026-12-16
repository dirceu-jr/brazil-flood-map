/* Lightweight zero-dependency i18n (pt-BR default + en) for Brazil Live Flood Map */

const I18N_STORAGE_KEY = "brazil-flood-map-lang";

const TRANSLATIONS = {
  "pt-BR": {
    "meta.title": "Mapa de Áreas Inundadas do Brasil",
    "brand.title": "Mapa de Áreas Inundadas",
    "brand.homeAria": "Mapa de Áreas Inundadas — Ver todo o Brasil",

    "kpi.groupAria": "Filtrar bacias por situação de cheia ao vivo",
    "kpi.flood": "Inundação",
    "kpi.forecast": "Previsão 7d",
    "kpi.attention": "Vazão Alta",
    "kpi.live": "Ao Vivo",
    "kpi.forecasted": "Previstas",
    "kpi.all": "Todas",

    "topbar.loadingSnapshot": "Carregando dados da ANA…",
    "topbar.errorSnapshot": "Erro ao carregar dados",
    "topbar.snapshotMeta": "ANA · {date}",
    "topbar.snapshotStale": "ANA · {date} · Desatualizado ({rel})",
    "topbar.staleTitle": "Última coleta da ANA: {full} ({rel}) — acima de 90 min (possível instabilidade na API ANA).",
    "topbar.freshTitle": "Última coleta da ANA: {full} ({rel}). Atualização automática a cada 5 min.",
    "topbar.justNow": "agora",
    "rel.minAgo": "há {m} min",
    "rel.hourAgo": "há {h}h",
    "rel.hourMinAgo": "há {h}h{m}min",
    "rel.dayAgo": "há {d}d",
    "rel.dayHourAgo": "há {d}d {h}h",
    "topbar.info": "Info",
    "topbar.infoAria": "Sobre os dados e metodologia",
    "topbar.githubAria": "Abrir repositório do projeto no GitHub",
    "topbar.langAria": "Selecionar idioma",

    "sidebar.aria": "Navegador de bacias e estações",
    "sidebar.searchLabel": "Buscar rio, município, UF ou código da estação ANA",
    "sidebar.searchPlaceholder": "Buscar rio, cidade, UF ou código ANA…",
    "sidebar.loadingBasins": "Carregando bacias…",
    "sidebar.allBrazil": "Ver todo o Brasil",
    "sidebar.listAria": "Bacias ordenadas por severidade de cheia",
    "sidebar.countOne": "1 bacia",
    "sidebar.countMany": "{n} bacias",
    "sidebar.bfShort": "{pct}% calha",
    "sidebar.qMedianPrefix": "Mediana {q} m³/s",
    "sidebar.forecastFlood": "↗ Cheia 7d",

    "severity.severe": "Cheia Severa",
    "severity.flood": "Inundação",
    "severity.attention": "Atenção",
    "severity.normal": "Normal",
    "severity.offline": "Sem Telemetria",

    "rp.normal": "Normal",
    "rp.highFlow": "Vazão alta",
    "rp.flood2_5": "Cheia 2–5 anos",
    "rp.flood5_10": "Cheia 5–10 anos",
    "rp.flood10plus": "Cheia ≥ 10 anos",
    "rp.highStage": "Cota elevada",
    "rp.elevatedStage": "Cota em atenção",
    "rp.noTelemetry": "Sem telemetria",

    "map.title": "Área Inundada",
    "map.selectPrompt": "Selecione uma bacia para visualizar a inundação",
    "map.loadError": "Não foi possível carregar o relevo desta bacia.",
    "map.areaBadge": "{area} km² de bacia",
    "map.basemapAria": "Estilo do mapa base",
    "map.basemap.light": "Claro",
    "map.basemap.terrain": "Relevo",
    "map.basemap.satellite": "Satélite",
    "map.regionAria": "Mapa interativo mostrando bacias brasileiras e áreas inundadas",
    "map.loadingDefault": "Calculando relevo e área inundada…",
    "map.loadingInitial": "Carregando bacias e telemetria ANA ao vivo…",
    "map.loadingBasin": "Carregando relevo e calculando inundação…",
    "map.toggle.terrain": "Terreno",
    "map.toggle.streams": "Drenagem",
    "map.toggle.transect": "Corte A–A′",
    "map.fitBasin": "Enquadrar Bacia",
    "map.legendAria": "Legenda do mapa",
    "map.legend.water": "Lâmina d'água inundada",
    "map.legend.terrain": "Planície de inundação e relevo",
    "map.legend.gaugeDefault": "Estação ANA / Calha cheia",
    "map.legend.gaugeBankfull": "Estação ANA / Calha cheia ({m} m)",
    "map.legend.hint": "Arraste <strong>A</strong> ou <strong>A′</strong> no mapa para cortar qualquer vale",
    "map.gaugeTooltip": "<strong>Estação ANA {id}</strong><br>{name}",
    "map.noDischarge": "Sem vazão",
    "map.cotaLabel": "Cota {m} m",
    "map.forecastTooltip": "Previsão · {date} (+{n}d)",

    "playback.aria": "Reproduzir previsão de cheias para os próximos 7 dias",
    "playback.playAria": "Reproduzir previsão de 7 dias",
    "playback.pauseAria": "Pausar previsão de 7 dias",
    "playback.today": "Hoje",
    "playback.forecastLabel": "Previsão",

    "cs.title": "Perfil Transversal do Vale (A–A′)",
    "cs.dragHint": "Arraste os pontos A / A′ no mapa para reposicionar",
    "cs.emptyPrompt": "Selecione uma bacia no mapa ou na lista para visualizar o perfil e a inundação",
    "cs.meta": "Extensão {km} km{custom}",
    "cs.customSuffix": " · Corte A–A′ personalizado",
    "cs.unit": "Altura acima do rio (m)",
    "cs.fullRelief": "Relevo Total",
    "cs.svgTitle": "Perfil transversal do vale ao longo do corte A até A-linha",
    "cs.svgDesc": "Perfil do vale ao longo de {km} km com calha cheia em {bf} m e nível d'água em {wl} m.",
    "cs.bankfullLine": "Calha cheia {m} m",
    "cs.simCallout": "sim {m} m",
    "cs.cotaCallout": "cota {cota} m (+{wl} m do leito)",
    "cs.handCallout": "+{wl} m do leito",
    "cs.tipTerrain": "Terreno",
    "cs.tipWaterDepth": "Lâmina d'água",
    "cs.tipDry": "Seco",
    "cs.tipAboveWater": "+{m} m acima da água",

    "sim.label": "Nível acima do leito:",
    "sim.sliderAria": "Simular nível d'água em metros acima do canal do rio",
    "sim.resetLive": "Voltar ao valor ao vivo",
    "sim.previewPeak": "Pico 7d (~{m} m)",
    "sim.modeLive": "ANA ao Vivo",
    "sim.modeSim": "Simulado",
    "sim.modeForecast": "Previsão 7d",
    "sim.modeBaseline": "Referência",
    "sim.floodedArea": "Área Inundada",
    "sim.pctOfBasin": "{pct}% da bacia",
    "sim.overbankDepth": "Lâmina Fora da Calha",
    "sim.bankfullSub": "Calha cheia {m} m",
    "sim.liveDischarge": "Vazão ao Vivo",
    "sim.pctBankfullQ": "{pct}% da vazão de calha cheia",
    "sim.medianFallback": "Mediana histórica (sem telemetria)",
    "sim.cotaRain": "Cota / Chuva (24h)",
    "sim.rainSub": "Chuva 24h: {mm} mm",
    "sim.offlineSub": "Estação convencional / sem telemetria",
    "sim.popAtRisk": "População Estimada em Risco",
    "sim.popValue": "~{n} habitantes",
    "sim.popSubHand": "{pct}% de {total} habitantes · Estimativa",
    "sim.popSubDensity": "{pct}% de {total} habitantes · Estimativa",
    "sim.popUnavailable": "Dados populacionais indisponíveis",

    "hydro.title": "Telemetria ANA (48h) e Histórico",
    "hydro.subtitleDefault": "Cota, vazão e períodos de retorno históricos",
    "hydro.emptyPrompt": "Selecione uma bacia para ver a série telemétrica ANA (48h) e os limiares históricos",
    "hydro.subtitleLive": "Última leitura ANA: {ts} ({rel}) · {n} amostras em 48h",
    "hydro.subtitleOffline": "Estação sem transmissão telemétrica ativa; exibindo estatísticas históricas",
    "hydro.subtitleOfflineForecast": "Previsão modelada (7d) · sem estação telemétrica ativa",
    "hydro.noLiveSeries": "Sem leituras telemétricas nas últimas 48h para a estação {id}. Use o controle acima para simular a cheia.",
    "hydro.yDischarge": "Vazão (m³/s) + Barras de chuva",
    "hydro.yDischargeForecast": "Vazão (m³/s) · 48h ANA + Previsão 7d",
    "hydro.yForecastOnly": "Vazão prevista (m³/s) · 7 dias",
    "hydro.yStage": "Cota (m) + Barras de chuva",
    "hydro.nowTick": "Agora",
    "hydro.peakToday": "Pico hoje ({date})",
    "hydro.peakTomorrow": "Pico amanhã ({date})",
    "hydro.peakInDays": "Pico em {n}d ({date})",
    "hydro.peakTitle": "Pico previsto de {q} m³/s em {date}",
    "hydro.bankfullQ": "Calha cheia {q} m³/s",
    "hydro.contextTitle": "Histórico de Vazões",
    "hydro.years": "{min}–{max} ({n} anos)",
    "hydro.q50": "Mediana Histórica",
    "hydro.q90": "Vazão Alta",
    "hydro.qbf": "Calha Cheia (~2a)",
    "hydro.q10": "Cheia 10 anos",
    "hydro.tipDischarge": "Vazão",
    "hydro.tipStage": "Cota",
    "hydro.tipRain": "Chuva (1h)",
    "hydro.tipForecastHead": "Previsão · {date}",
    "hydro.tipExpected": "Esperada",
    "hydro.tipRange": "Faixa",
    "hydro.tipAnchored": "Ajustada à ANA",
    "hydro.tipModeled": "Modelada",

    "facts.code": "Código ANA",
    "facts.codeLinkTitle": "Abrir estação {id} no portal HidroWeb da ANA (nova aba)",
    "facts.river": "Rio",
    "facts.location": "Localização",
    "facts.operator": "Operadora",
    "facts.elev": "Alt. Estação",
    "facts.slope": "Decliv. Média",
    "facts.population": "População da Bacia",

    "info.title": "Sobre os Dados e Metodologia",
    "info.github": "Código-fonte no GitHub",
    "info.close": "Fechar",
    "info.closeAria": "Fechar janela de informações",
    "info.camelsTitle": "Bacias e Referências Históricas (CAMELS-BR)",
    "info.camelsDesc": "897 bacias hidrográficas brasileiras com séries históricas de vazão para cálculo da mediana (Q50), vazão alta (Q90), calha cheia (~2 anos) e cheia de 10 anos.",
    "info.anaTitle": "Telemetria ao Vivo (ANA)",
    "info.anaDesc": "Leituras de cota, vazão e chuva das últimas 48h coletadas automaticamente a cada 30 minutos via ANA HidroWebService. Todos os horários são exibidos no horário de Brasília (BRT).",
    "info.handTitle": "Modelo de Inundação (DEM / HAND ~30 m)",
    "info.handDesc": "Relevo derivado de tiles AWS Terrarium (~30 m) processado com drenagem D8 e algoritmo HAND (Height Above Nearest Drainage) para estimar a mancha de inundação e o perfil do vale (A–A′).",
    "info.popTitle": "População Estimada em Risco (WorldPop 2025)",
    "info.popDesc": "Grade populacional restrita de 1 km combinada com a elevação HAND para estimar moradores potencialmente expostos no nível observado ou simulado.",
    "info.forecastTitle": "Previsão Hidrológica de 7 Dias (Open-Meteo / GloFAS v4)",
    "info.forecastDesc": "Previsão diária por conjunto (faixa mínima–máxima) em grade de ~5 km atualizada diariamente. Quando há telemetria ANA ativa, a curva é ancorada à vazão observada mais recente. Dados sob licença CC BY 4.0.",
    "info.disclaimer": "Aviso: esta é uma estimativa topográfica e hidrológica informativa. Não substitui alertas oficiais da Defesa Civil, CEMADEN, ANA ou Serviço Geológico do Brasil (SGB).",
  },

  en: {
    "meta.title": "Brazil Live Flood Map",
    "brand.title": "Brazil Live Flood Map",
    "brand.homeAria": "Brazil Live Flood Map — All Brazil View",

    "kpi.groupAria": "Filter basins by live flood status",
    "kpi.flood": "Flooding",
    "kpi.forecast": "7d Forecast",
    "kpi.attention": "High Flow",
    "kpi.live": "Live Gauges",
    "kpi.forecasted": "Forecasted",
    "kpi.all": "All Basins",

    "topbar.loadingSnapshot": "Loading ANA snapshot…",
    "topbar.errorSnapshot": "Error loading data",
    "topbar.snapshotMeta": "ANA · {date}",
    "topbar.snapshotStale": "ANA · {date} · Stale ({rel})",
    "topbar.staleTitle": "Latest ANA Cron fetch: {full} ({rel}) — over 90 min old (ANA API may be experiencing downtime).",
    "topbar.freshTitle": "Latest ANA Cron fetch: {full} ({rel}). Auto-refreshes every 5 min.",
    "topbar.justNow": "just now",
    "rel.minAgo": "{m} min ago",
    "rel.hourAgo": "{h}h ago",
    "rel.hourMinAgo": "{h}h {m}m ago",
    "rel.dayAgo": "{d}d ago",
    "rel.dayHourAgo": "{d}d {h}h ago",
    "topbar.info": "Info",
    "topbar.infoAria": "About data sources and methodology",
    "topbar.githubAria": "Open project repository on GitHub",
    "topbar.langAria": "Select language",

    "sidebar.aria": "Catchment and gauge browser",
    "sidebar.searchLabel": "Search river, city, state, or ANA gauge code",
    "sidebar.searchPlaceholder": "Search river, city, UF, or gauge ID…",
    "sidebar.loadingBasins": "Loading basins…",
    "sidebar.allBrazil": "All Brazil View",
    "sidebar.listAria": "Catchments sorted by flood severity",
    "sidebar.countOne": "1 catchment",
    "sidebar.countMany": "{n} catchments",
    "sidebar.bfShort": "{pct}% bf",
    "sidebar.qMedianPrefix": "Median {q} m³/s",
    "sidebar.forecastFlood": "↗ 7d Flood",

    "severity.severe": "Severe Flood",
    "severity.flood": "Flooding",
    "severity.attention": "High Flow",
    "severity.normal": "Normal",
    "severity.offline": "No Telemetry",

    "rp.normal": "Normal",
    "rp.highFlow": "High flow",
    "rp.flood2_5": "2–5 yr flood",
    "rp.flood5_10": "5–10 yr flood",
    "rp.flood10plus": "≥ 10-yr flood",
    "rp.highStage": "High stage",
    "rp.elevatedStage": "Elevated stage",
    "rp.noTelemetry": "No telemetry",

    "map.title": "Flooded Area",
    "map.selectPrompt": "Select a basin to inspect inundation",
    "map.loadError": "Could not load elevation data for this basin.",
    "map.areaBadge": "{area} km² catchment",
    "map.basemapAria": "Basemap style",
    "map.basemap.light": "Light",
    "map.basemap.terrain": "Terrain",
    "map.basemap.satellite": "Satellite",
    "map.regionAria": "Interactive map showing Brazilian basins and flooded areas",
    "map.loadingDefault": "Computing terrain and flooded area…",
    "map.loadingInitial": "Loading basins and live ANA telemetry…",
    "map.loadingBasin": "Loading terrain and computing flood extent…",
    "map.toggle.terrain": "Terrain",
    "map.toggle.streams": "Streams",
    "map.toggle.transect": "A–A′ Line",
    "map.fitBasin": "Fit Basin",
    "map.legendAria": "Map legend",
    "map.legend.water": "Inundated water depth",
    "map.legend.terrain": "Floodplain & divide terrain",
    "map.legend.gaugeDefault": "ANA Gauge / Bankfull",
    "map.legend.gaugeBankfull": "ANA Gauge / Bankfull ({m} m)",
    "map.legend.hint": "Drag <strong>A</strong> or <strong>A′</strong> on map to slice any valley",
    "map.gaugeTooltip": "<strong>ANA Gauge {id}</strong><br>{name}",
    "map.noDischarge": "No discharge",
    "map.cotaLabel": "Stage {m} m",
    "map.forecastTooltip": "Forecast · {date} (+{n}d)",

    "playback.aria": "Play 7-day flood forecast on map",
    "playback.playAria": "Play 7-day forecast",
    "playback.pauseAria": "Pause 7-day forecast",
    "playback.today": "Today",
    "playback.forecastLabel": "Forecast",

    "cs.title": "Valley Cross-Section (A–A′)",
    "cs.dragHint": "Drag A / A′ handles on the map to relocate",
    "cs.emptyPrompt": "Select a basin on the map or sidebar to view the valley profile and inundation",
    "cs.meta": "Span {km} km{custom}",
    "cs.customSuffix": " · Custom A–A′",
    "cs.unit": "Height above river (m)",
    "cs.fullRelief": "Full Relief",
    "cs.svgTitle": "Valley Cross-Section along transect A to A-prime",
    "cs.svgDesc": "Valley profile across {km} km with bankfull at {bf} meters and water level at {wl} meters.",
    "cs.bankfullLine": "Bankfull {m} m",
    "cs.simCallout": "sim {m} m",
    "cs.cotaCallout": "stage {cota} m (+{wl} m above bed)",
    "cs.handCallout": "+{wl} m above bed",
    "cs.tipTerrain": "Terrain",
    "cs.tipWaterDepth": "Water depth",
    "cs.tipDry": "Dry",
    "cs.tipAboveWater": "+{m} m above water",

    "sim.label": "Height above riverbed:",
    "sim.sliderAria": "Simulate flood water level in meters above river channel",
    "sim.resetLive": "Reset to Live",
    "sim.previewPeak": "7d Peak (~{m} m)",
    "sim.modeLive": "Live ANA",
    "sim.modeSim": "Simulated",
    "sim.modeForecast": "7d Forecast",
    "sim.modeBaseline": "Baseline",
    "sim.floodedArea": "Flooded Area",
    "sim.pctOfBasin": "{pct}% of basin",
    "sim.overbankDepth": "Overbank Depth",
    "sim.bankfullSub": "Bankfull {m} m",
    "sim.liveDischarge": "Live Discharge",
    "sim.pctBankfullQ": "{pct}% of bankfull Q",
    "sim.medianFallback": "Historical median (no live telemetry)",
    "sim.cotaRain": "River Stage / Rain (24h)",
    "sim.rainSub": "24h rain {mm} mm",
    "sim.offlineSub": "Offline / conventional gauge",
    "sim.popAtRisk": "Estimated Population at Risk",
    "sim.popValue": "~{n} residents",
    "sim.popSubHand": "{pct}% of {total} residents · Estimate",
    "sim.popSubDensity": "{pct}% of {total} residents · Estimate",
    "sim.popUnavailable": "Population data unavailable",

    "hydro.title": "Live ANA 48h Telemetry & History",
    "hydro.subtitleDefault": "Observed stage, discharge, and historical return periods",
    "hydro.emptyPrompt": "Select a basin to view 48h ANA telemetry and historical thresholds",
    "hydro.subtitleLive": "Latest ANA reading: {ts} ({rel}) · {n} samples in 48h",
    "hydro.subtitleOffline": "Station has no active ANA telemetric feed; showing historical statistics",
    "hydro.subtitleOfflineForecast": "7-day modeled forecast · no active live gauge",
    "hydro.noLiveSeries": "No live 48h telemetric readings for station {id}. Use the slider above to simulate flood depth.",
    "hydro.yDischarge": "Discharge (m³/s) + Rain bars",
    "hydro.yDischargeForecast": "Discharge (m³/s) · 48h ANA + 7d Forecast",
    "hydro.yForecastOnly": "Forecast discharge (m³/s) · 7 days",
    "hydro.yStage": "Stage (m) + Rain bars",
    "hydro.nowTick": "Now",
    "hydro.peakToday": "Peak today ({date})",
    "hydro.peakTomorrow": "Peak tomorrow ({date})",
    "hydro.peakInDays": "Peak in {n}d ({date})",
    "hydro.peakTitle": "Forecast peak of {q} m³/s on {date}",
    "hydro.bankfullQ": "Bankfull {q} m³/s",
    "hydro.contextTitle": "Historical Flow Reference",
    "hydro.years": "{min}–{max} ({n} yrs)",
    "hydro.q50": "Historical Median",
    "hydro.q90": "High Flow",
    "hydro.qbf": "Bankfull (~2yr)",
    "hydro.q10": "10-yr Flood",
    "hydro.tipDischarge": "Discharge",
    "hydro.tipStage": "Stage",
    "hydro.tipRain": "Rain (1h)",
    "hydro.tipForecastHead": "Forecast · {date}",
    "hydro.tipExpected": "Expected",
    "hydro.tipRange": "Range",
    "hydro.tipAnchored": "ANA-anchored",
    "hydro.tipModeled": "Modeled",

    "facts.code": "ANA Code",
    "facts.codeLinkTitle": "Open station {id} on ANA HidroWeb portal (opens in new tab)",
    "facts.river": "River",
    "facts.location": "Location",
    "facts.operator": "Operator",
    "facts.elev": "Gauge Elev.",
    "facts.slope": "Mean Slope",
    "facts.population": "Basin Population",

    "info.title": "About Data & Methodology",
    "info.github": "Source code on GitHub",
    "info.close": "Close",
    "info.closeAria": "Close information dialog",
    "info.camelsTitle": "Catchments & Historical Baselines (CAMELS-BR)",
    "info.camelsDesc": "897 Brazilian catchments with historical streamflow records used to compute median flow (Q50), high flow (Q90), bankfull (~2-year), and 10-year flood thresholds.",
    "info.anaTitle": "Live Telemetry (ANA)",
    "info.anaDesc": "48-hour river stage, discharge, and rainfall readings fetched automatically every 30 minutes via ANA HidroWebService. All timestamps are shown in Brasília Time (BRT).",
    "info.handTitle": "Inundation Model (30m DEM / HAND)",
    "info.handDesc": "Terrain elevation from AWS Terrarium (~30 m) processed with D8 flow routing and HAND (Height Above Nearest Drainage) to map flooded extent and the A–A′ valley cross-section.",
    "info.popTitle": "Estimated Population at Risk (WorldPop 2025)",
    "info.popDesc": "1 km constrained population grid combined with the HAND elevation surface to estimate residents potentially exposed at observed or simulated water levels.",
    "info.forecastTitle": "7-Day Hydrological Forecast (Open-Meteo / GloFAS v4)",
    "info.forecastDesc": "Daily ensemble river discharge forecast (min–max spread) on a ~5 km grid updated daily. When live ANA telemetry is available, the curve is anchored to the latest observed discharge. Data licensed under CC BY 4.0.",
    "info.disclaimer": "Disclaimer: this is an informational topographic and hydrological estimate. It does not replace official warnings from Defesa Civil, CEMADEN, ANA, or the Geological Survey of Brazil (SGB).",
  },
};

const RETURN_PERIOD_MAP = {
  "Normal": "rp.normal",
  "High flow (>Q90)": "rp.highFlow",
  "2-5 yr flood": "rp.flood2_5",
  "5-10 yr flood": "rp.flood5_10",
  ">= 10-yr flood": "rp.flood10plus",
  "High stage": "rp.highStage",
  "Elevated stage": "rp.elevatedStage",
  "No telemetry": "rp.noTelemetry",
};

const I18N = {
  lang: "pt-BR",
  listeners: [],

  init() {
    const saved = localStorage.getItem(I18N_STORAGE_KEY);
    if (saved && TRANSLATIONS[saved]) {
      this.lang = saved;
    } else {
      this.lang = "pt-BR";
    }
    this.applyDom();
  },

  setLang(lang) {
    if (!TRANSLATIONS[lang] || lang === this.lang) return;
    this.lang = lang;
    localStorage.setItem(I18N_STORAGE_KEY, lang);
    this.applyDom();
    for (const fn of this.listeners) fn(lang);
  },

  onChange(fn) {
    this.listeners.push(fn);
  },

  t(key, vars = {}) {
    const dict = TRANSLATIONS[this.lang] || TRANSLATIONS["pt-BR"];
    let str = dict[key] ?? TRANSLATIONS["pt-BR"][key] ?? key;
    for (const [k, v] of Object.entries(vars)) {
      str = str.replaceAll(`{${k}}`, String(v));
    }
    return str;
  },

  tReturnPeriod(rawLabel) {
    const key = RETURN_PERIOD_MAP[rawLabel];
    return key ? this.t(key) : rawLabel || "";
  },

  fmtNum(val, decimals = 1) {
    if (val == null || Number.isNaN(Number(val))) return "—";
    return new Intl.NumberFormat(this.lang, {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(Number(val));
  },

  parseTimestamp(raw) {
    if (!raw) return null;
    if (raw instanceof Date) return Number.isNaN(raw.getTime()) ? null : raw;
    let s = String(raw).trim();
    if (!s) return null;
    // Normalize legacy naive ANA BRT strings ("YYYY-MM-DD HH:MM" or "YYYY-MM-DD HH:MM:SS") as UTC-3
    if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?$/.test(s)) {
      s = s.replace(" ", "T");
      if (s.length === 16) s += ":00";
      s += "-03:00";
    }
    const dt = new Date(s);
    return Number.isNaN(dt.getTime()) ? null : dt;
  },

  toIso(raw) {
    const dt = this.parseTimestamp(raw);
    return dt ? dt.toISOString() : "";
  },

  _brtParts(dt) {
    const parts = new Intl.DateTimeFormat(this.lang, {
      timeZone: "America/Sao_Paulo",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).formatToParts(dt);
    const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
    const month = (map.month || "").replace(/\.$/, "");
    return { day: map.day || "", month, hour: map.hour || "00", minute: map.minute || "00" };
  },

  fmtDate(raw, { includeTz = true } = {}) {
    const dt = this.parseTimestamp(raw);
    if (!dt) return "—";
    const { day, month, hour, minute } = this._brtParts(dt);
    const datePart = this.lang === "pt-BR" ? `${day} ${month}` : `${month} ${day}`;
    return `${datePart}, ${hour}:${minute}${includeTz ? " BRT" : ""}`;
  },

  fmtAxisTick(raw) {
    const dt = this.parseTimestamp(raw);
    if (!dt) return "";
    const { day, month, hour, minute } = this._brtParts(dt);
    const datePart = this.lang === "pt-BR" ? `${day} ${month}` : `${month} ${day}`;
    return `${datePart} ${hour}:${minute}`;
  },

  fmtShortDay(isoDate) {
    if (!isoDate) return "";
    const dt = new Date(`${String(isoDate).slice(0, 10)}T12:00:00Z`);
    if (Number.isNaN(dt.getTime())) return String(isoDate);
    const parts = new Intl.DateTimeFormat(this.lang, {
      timeZone: "UTC",
      day: "2-digit",
      month: "short",
    }).formatToParts(dt);
    const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
    const month = (map.month || "").replace(/\.$/, "");
    return this.lang === "pt-BR" ? `${map.day} ${month}` : `${month} ${map.day}`;
  },

  fmtFullDateTime(raw) {
    const dt = this.parseTimestamp(raw);
    if (!dt) return "—";
    const formatted = new Intl.DateTimeFormat(this.lang, {
      timeZone: "America/Sao_Paulo",
      year: "numeric",
      month: "long",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(dt);
    return `${formatted} BRT`;
  },

  fmtRelative(raw) {
    const dt = this.parseTimestamp(raw);
    if (!dt) return "";
    const diffSec = Math.round((Date.now() - dt.getTime()) / 1000);
    // Treat < 60 s (or minor client/server clock skew ahead) as "just now"
    if (diffSec < 60) {
      if (diffSec >= -300) return this.t("topbar.justNow");
      const rtf = new Intl.RelativeTimeFormat(this.lang, { numeric: "auto", style: "short" });
      return rtf.format(Math.round(-diffSec / 60), "minute");
    }
    const totalMin = Math.round(diffSec / 60);
    if (totalMin < 60) {
      return this.t("rel.minAgo", { m: totalMin });
    }
    const hours = Math.floor(totalMin / 60);
    const mins = totalMin % 60;
    if (hours < 24) {
      return mins > 0
        ? this.t("rel.hourMinAgo", { h: hours, m: mins })
        : this.t("rel.hourAgo", { h: hours });
    }
    const days = Math.floor(hours / 24);
    const remH = hours % 24;
    return remH > 0
      ? this.t("rel.dayHourAgo", { d: days, h: remH })
      : this.t("rel.dayAgo", { d: days });
  },

  applyDom() {
    document.documentElement.lang = this.lang;
    document.title = this.t("meta.title");

    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = this.t(el.dataset.i18n);
    });
    document.querySelectorAll("[data-i18n-html]").forEach((el) => {
      el.innerHTML = this.t(el.dataset.i18nHtml);
    });
    document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.setAttribute("placeholder", this.t(el.dataset.i18nPlaceholder));
    });
    document.querySelectorAll("[data-i18n-aria]").forEach((el) => {
      el.setAttribute("aria-label", this.t(el.dataset.i18nAria));
    });
    document.querySelectorAll(".seg-btn[data-lang]").forEach((btn) => {
      const active = btn.dataset.lang === this.lang;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  },
};

window.I18N = I18N;
