# Brazil Flood Map

Interactive flood monitoring and inundation mapping web application for Brazil, combining **CAMELS-BR v1.2** catchment baselines, live **ANA HidroWebService** river gauge telemetry, and on-demand **30 m DEM / HAND** (Height Above Nearest Drainage) modeling.

## Features

- **Nationwide Catchment Overview (897 Basins):** Browse, search (by river, municipality, state/UF, or ANA station code), and filter CAMELS-BR catchments by live flood severity (`Severe`, `Flood`, `Attention`, `Normal`, `Offline`).
- **Live ANA Telemetry:** Polls ANA HidroWebService (`HidroinfoanaSerieTelemetricaAdotada/v2`) in concurrent batches for live stage (`cota`), discharge (`vazão`), 24-hour rainfall (`chuva`), 6-hour trends, and 48-hour hydrographs. Supports in-app authentication via Bearer JWT or ANA OAuth (`Identificador` + `Senha`).
- **On-Demand 30 m DEM / HAND Inundation Engine:** Downloads and caches free AWS Open Data Terrarium elevation tiles, computes D8 flow direction, drainage networks, and HAND grids in pure Python (`NumPy`, `SciPy`, `Shapely`, `Pillow` — no GDAL/rasterio required).
- **Interactive Valley Cross-Section (A–A′):** Drag endpoints **A** and **A′** directly on the Leaflet map to slice terrain and water depth across any valley, with toggleable terrain, drainage, and basemap layers (`Light`, `Terrain`, `Satellite`).
- **Interactive Stage Simulator:** Adjust the HAND water-level slider to simulate inundation extent, flooded area (`km²` and `%`), and overbank depth against live telemetry and CAMELS-BR historical return periods (`Q50`, `Q90`, `Q95`, bankfull, `Q2yr`, `Q5yr`, `Q10yr`).
- **Bilingual Interface:** Built-in `pt-BR` (default) and `en` language toggle (`i18n.js`).

## Project Structure

```text
brazil-flood-map/
├── server.py                   # Async Starlette + Uvicorn API & static file server
├── hand_engine.py              # 30 m Terrarium DEM -> D8 -> HAND computation & disk cache
├── index.html                  # Single-page web UI (Leaflet + SVG charts)
├── script.js                   # Frontend map, transect, hydrograph & stage simulator logic
├── i18n.js                     # Zero-dependency pt-BR / en translations
├── style.css                   # UI styling
├── scripts/
│   ├── prepare_data.py         # Offline CAMELS-BR preprocessing (GeoJSON + flood thresholds)
│   └── fetch_ana_live.py       # Async CLI & library for polling ANA HidroWebService telemetry
├── data/                       # Preprocessed web-ready JSON & simplified GeoJSON (~4.4 MB)
│   ├── catchments_simplified.geojson
│   ├── catchments_metadata.json
│   ├── ana_station_info.json
│   └── live_snapshot.json
├── input-data/                 # (Git-ignored) Raw CAMELS-BR v1.2 datasets from Zenodo
├── cache/                      # (Git-ignored) Cached AWS Terrarium tiles & computed HAND JSONs
├── .env.example                # Environment variable template (ANA_TOKEN)
├── INITIAL-PROMPT.md           # Original project prompt & architecture notes
├── FUTURE-WORK.md              # Planned improvements & roadmap ideas
└── example-of-user-interface.png  # Initial UI concept reference
```

## Quick Start

### 1. Prerequisites

Python **3.10+** and the following packages:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install starlette uvicorn aiohttp numpy scipy pandas geopandas shapely pillow requests
```

### 2. Configure ANA API Access (Optional for Offline Preview)

Request API credentials from the [ANA API Access Portal](https://www.snirh.gov.br/hidroweb/acesso-api), then either:

- Copy `.env.example` to `.env` and set `ANA_TOKEN`:

  ```bash
  cp .env.example .env
  # Edit .env and paste your ANA Bearer JWT into ANA_TOKEN=...
  ```

- Or export `ANA_TOKEN` in your shell, or sign in directly from the **ANA API** dialog in the web UI (supports both Bearer JWT and ANA `Identificador` + `Senha` OAuth).

> **Note:** ANA Bearer tokens expire every 60 minutes. Even without a live token, the app loads the pre-bundled snapshot in `data/live_snapshot.json`.

### 3. Download CAMELS-BR v1.2 Datasets (`input-data/`)

The repository includes preprocessed files in `data/` so the Brazil-wide map overview works immediately. However, **computing 30 m DEM/HAND inundation maps on demand** requires the full-resolution catchment boundaries in `input-data/`, and **re-running `scripts/prepare_data.py`** requires the attributes and streamflow archives as well.

Download and extract the [CAMELS-BR v1.2](https://zenodo.org/records/15025488) archives into `./input-data/`:

| Archive | Required for |
| --- | --- |
| [`12_CAMELS_BR_catchment_boundaries.zip`](https://zenodo.org/records/15025488/files/12_CAMELS_BR_catchment_boundaries.zip?download=1) | On-demand HAND computation (`hand_engine.py`) & preprocessing |
| [`01_CAMELS_BR_attributes.zip`](https://zenodo.org/records/15025488/files/01_CAMELS_BR_attributes.zip?download=1) | Re-running `scripts/prepare_data.py` |
| [`03_CAMELS_BR_streamflow_selected_catchments.zip`](https://zenodo.org/records/15025488/files/03_CAMELS_BR_streamflow_selected_catchments.zip?download=1) | Re-running `scripts/prepare_data.py` |
| [`13_CAMELS_BR_gauge_location.zip`](https://zenodo.org/records/15025488/files/13_CAMELS_BR_gauge_location.zip?download=1) | Reference gauge coordinates (optional) |

Expected path for HAND computation:

```text
input-data/12_CAMELS_BR_catchment_boundaries/camels_br_catchments.gpkg
```

### 4. Run the Server

```bash
python3 -m uvicorn server:app --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

## Data Pipelines (CLI)

### Rebuild CAMELS-BR Indices

Regenerates `data/catchments_metadata.json` (historical streamflow percentiles and Gumbel return periods) and `data/catchments_simplified.geojson`:

```bash
python3 scripts/prepare_data.py
```

### Refresh Live ANA Telemetry from CLI

Updates `data/live_snapshot.json` (and optionally `data/ana_station_info.json`):

```bash
# Poll active telemetric stations (~406 stations, default)
python3 scripts/fetch_ana_live.py --mode=telemetric

# Poll only recently live stations (~264 stations, fastest)
python3 scripts/fetch_ana_live.py --mode=live --skip-inventory

# Full scan across all 897 CAMELS-BR gauges
python3 scripts/fetch_ana_live.py --mode=all
```

## API Endpoints

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/api/health` | Service status, loaded catchment count, and JWT token validity |
| `GET` | `/api/overview` | Summary list of all 897 catchments sorted by live flood severity |
| `GET` | `/api/catchments.geojson` | Simplified GeoJSON polygons for the nationwide Leaflet overview |
| `GET` | `/api/catchment/{gauge_id}/detail` | Catchment metadata, 48 h telemetry (`?refresh_live=1` to re-poll), and computed DEM/HAND grid |
| `POST` | `/api/ana/token` | Configure active ANA token via `{ "token": "..." }` or `{ "identificador": "...", "senha": "..." }` |
| `POST` | `/api/ana/refresh?mode=telemetric` | Trigger a live ANA telemetry refresh (`live`, `telemetric`, or `all`) |

## Methodology & Caveats

- **Flood Classification:** Live ANA discharge (`vazão`) is compared against historical CAMELS-BR percentiles and Gumbel Type I return periods (`Q90`, bankfull / `Q2yr`, `Q5yr`, `Q10yr`). Overbank depth is estimated via regional hydraulic geometry scaling relative to estimated bankfull depth.
- **HAND Limitations:** HAND assumes a uniform water surface above the nearest drainage channel across each basin and does not model levees, urban drainage, reservoirs, or hydrodynamic backwater effects.
- **Gauge Extrapolation:** A single gauge reading is most representative near the station reach; across very large basins, upstream/downstream flood stages can differ substantially.
- **Not for Emergency Decision-Making:** This project is an exploratory hydrological visualization tool. For official flood warnings and civil defense alerts in Brazil, consult **ANA**, **SGB/CPRM**, and **CEMADEN**.

## Data Sources & References

- **CAMELS-BR v1.2:** Chagas et al. — Catchments, attributes, and daily streamflow ([Zenodo](https://zenodo.org/records/15025488))
- **ANA HidroWebService:** Agência Nacional de Águas e Saneamento Básico ([Swagger API](https://www.ana.gov.br/hidrowebservice/swagger-ui/index.html#/))
- **Elevation Data:** [Mapzen / AWS Open Data Terrarium Elevation Tiles](https://registry.opendata.aws/terrain-tiles/)
- **Project Notes:** See [INITIAL-PROMPT.md](INITIAL-PROMPT.md) and [FUTURE-WORK.md](FUTURE-WORK.md)
