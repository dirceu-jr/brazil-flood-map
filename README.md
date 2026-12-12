## Initial prompt:
It would be possible to use data about basins in CAMELS-BR with data from ANA (https://www.ana.gov.br/hidrowebservice/swagger-ui/index.html#/) to plot in a map interface the flooded area?

## Gemini response:

**Not directly.** Combining **CAMELS-BR** with the **ANA HidroWebService API** lets you map *basin-level flood alerts* and *live gauge status*, but it cannot plot the actual **flooded area (inundation polygon)** on its own. To map where water physically spreads across the terrain, you must add a **Digital Elevation Model (DEM)** and a terrain or hydraulic model in between.

## Why These Two Sources Alone Aren't Enough

Both datasets share ANA's station codes—CAMELS-BR's streamflow records come directly from ANA's HidroWeb—so joining them is straightforward. The gap is spatial: neither source describes the 3D shape of the floodplain.

| Source | What it provides | What's missing |
| --- | --- | --- |
| **CAMELS-BR v1.2** | Outer basin polygons ([12_CAMELS_BR_catchment_boundaries.zip](https://zenodo.org/records/15025488/files/12_CAMELS_BR_catchment_boundaries.zip?download=1)), gauge coordinates ([13_CAMELS_BR_gauge_location.zip](https://zenodo.org/records/15025488/files/13_CAMELS_BR_gauge_location.zip?download=1)), historical daily streamflow ([02_CAMELS_BR_streamflow_all_catchments.zip](https://zenodo.org/records/15025488/files/02_CAMELS_BR_streamflow_all_catchments.zip?download=1), [03_CAMELS_BR_streamflow_selected_catchments.zip](https://zenodo.org/records/15025488/files/03_CAMELS_BR_streamflow_selected_catchments.zip?download=1)), and 65 basin attributes ([01_CAMELS_BR_attributes.zip](https://zenodo.org/records/15025488/files/01_CAMELS_BR_attributes.zip?download=1)). | Gridded elevation, river channel bathymetry, and floodplain geometry. |
| **ANA HidroWebService** | Real-time/telemetric and historical point series for water level (`cota`, cm), streamflow (`vazão`, m³/s), and rainfall (`chuva`, mm) via OAuth-authenticated REST endpoints ([API manual](https://www.gov.br/ana/pt-br/assuntos/monitoramento-e-eventos-criticos/monitoramento-hidrologico/orientacoes-manuais/manuais/manual-hidrowebservice_publica.pdf)). | 2D flood extent polygons or lateral inundation depth away from the gauge. |

* **What you CAN plot with just CAMELS-BR + ANA:** Color-code each of the 897 catchment polygons by **flood severity**—for example, comparing ANA's live `vazão` or `cota` against historical percentiles or return periods calculated from CAMELS-BR's multi-decade streamflow series. That shows *which basins are flooding*, not *which neighborhoods or lowlands are underwater*.
* **What you MUST add to plot flooded areas:** Bare-earth elevation data (such as **FABDEM** at 30 m resolution, Copernicus GLO-30, or local LiDAR) paired with either a **HAND (Height Above Nearest Drainage)** model or pre-simulated **2D hydraulic flood maps** (e.g., HEC-RAS, LISFLOOD-FP, or SGB/CPRM official *manchas de inundação*).

---

## How to Build a Flooded-Area Map Pipeline

For a responsive web map (Leaflet, Mapbox GL, or MapLibre), the most practical architecture pairs CAMELS-BR and ANA with precomputed **HAND rasters** or a **precomputed flood-polygon library**:

1. **Extract basin polygons and historical baselines from CAMELS-BR:**
Load the GeoPackage geometries from [12_CAMELS_BR_catchment_boundaries.zip](https://zenodo.org/records/15025488/files/12_CAMELS_BR_catchment_boundaries.zip?download=1) and [13_CAMELS_BR_gauge_location.zip](https://zenodo.org/records/15025488/files/13_CAMELS_BR_gauge_location.zip?download=1). Use the historical daily discharge in [03_CAMELS_BR_streamflow_selected_catchments.zip](https://zenodo.org/records/15025488/files/03_CAMELS_BR_streamflow_selected_catchments.zip?download=1) to precompute flood thresholds (such as the 95th percentile or 2-, 10-, and 50-year return-period flows) for each gauge ID.


2. **Authenticate and poll live stage data from ANA:** Requires ANA API credentials; tokens expire every 60 minutes.
Request access through the [ANA API access portal](https://www.snirh.gov.br/hidroweb/acesso-api), obtain a bearer token via the `/OAUth/v1` endpoint, and fetch recent telemetric water levels (`cota`) and discharge (`vazão`) for your target station codes (libraries like [HydroBr](https://github.com/wallissoncarvalho/hydrobr) wrap this workflow in Python).


3. **Generate a HAND raster or precomputed flood library per basin:** Offline preprocessing step.
Clip a bare-earth DEM (e.g., FABDEM) to each CAMELS-BR catchment polygon and compute **Height Above Nearest Drainage (HAND)**—the vertical elevation of every pixel relative to the nearest stream channel. For higher engineering accuracy in urban areas, run a 2D hydrodynamic model (like HEC-RAS) offline across discrete stage increments (every 0.5 m of `cota`) instead.


4. **Convert ANA gauge stage into an inundation mask:**
Translate the live ANA `cota` reading into depth above normal channel water level (accounting for the gauge's local datum/zero-elevation reference). Select all pixels where the HAND value is less than or equal to the flood depth—or look up the matching precomputed hydraulic polygon for that stage—and polygonize/clip the result inside the catchment boundary.


5. **Serve and render layers in your map interface:**
Publish the CAMELS-BR basin boundaries, live gauge markers, and generated flood-extent GeoJSON or vector tiles (PMTiles/MVT) to your frontend. Display the full basin outline for context and overlay the flooded-area polygon on top with depth styling and alert metadata.


---

## Practical Caveats to Watch For

* **Gauge datum alignment:** ANA's `cota` is measured relative to the local staff gauge zero, not mean sea level—you must reference it against the bankfull stage (or gauge datum elevation) before comparing it to a DEM or HAND grid.
* **Spatial extrapolation limits:** A single gauge reading accurately represents water height near that reach, not 150 km upstream in a large CAMELS-BR basin. For large catchments, interpolate stage across multiple gauges from ANA's full 4,025-station network or run a distributed hydrological model (like MGB).
* **HAND vs. hydraulics:** HAND is fast enough for nationwide Brazil-scale mapping, but it assumes flat water surfaces across sub-reaches and misses levees, urban drainage structures, and backwater effects—validate outputs against **SGB/CPRM** flood hazard maps or Sentinel-1 SAR flood imagery where available.

---

## ANA API

### Documentation URL

https://www.ana.gov.br/hidrowebservice/swagger-ui/index.html#/

### Token

eyJhbGciOiJIUzUxMiJ9.eyJleHAiOjE3OTcwMzE5MzcsImlhdCI6MTc5NzAyODMzN30.tBBN9mzxb4FDLYHAO5eQlBLPjQ923XdJI-pDrmejCH4EQKwEvn2cw3XaPomzDwPlUSPD9ZLnK8-Sqs4Bw8KwxA

--

## Example of User Interface

example-of-user-interface.png

--

## Observation

I had downloaded some CAMELS-BR datasets and extracted then to `./input-data`.
