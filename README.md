# Allons

A React + Leaflet route-planning demo with a Python/FastAPI backend. It compares a fastest walk/bike route with the lowest estimated-risk route that fits a time budget. Street geometry and tags are fetched from OpenStreetMap (Overpass); place search uses Nominatim.

## Run locally (Windows)

Requirements: Python 3.10+ with the Python Launcher (`py`), and Node.js 18+ (`npm`).

From the project root, run setup once:

```powershell
.\setup.ps1
```

Then start both the API and frontend together:

```powershell
npm run dev
```

Open `http://localhost:5173`. The API is available at `http://localhost:8000`; interactive API docs are at `http://localhost:8000/docs`. Press `Ctrl+C` to stop both services. Run `npm test` for a frontend production build and the backend test suite. Set `OSM_CONTACT_EMAIL` to a monitored contact address when using public OpenStreetMap services.

If PowerShell script execution is restricted, use `npm run setup` instead. For a different deployment, set `VITE_API_URL` in the frontend environment and `CORS_ORIGINS` in the backend environment.

## Data sources actually used

When Overpass is available, the backend fetches the routable street graph from OpenStreetMap and spatially matches the following live Town of Oakville ArcGIS layers to route edges. If Overpass is down, it builds the route graph directly from those real Oakville road, trail, sidewalk, and cycling geometries instead. Place search still uses Nominatim. Each response reports source URLs, queried feature counts, matched graph-link counts, and unavailable layers. For example, a live route-area query around Oakville GO returned 245 trails, 1,512 sidewalks, 30 cycling-facility features, and 413 road segments; the Oakville-only walking and biking graph both found routes. Counts vary with the selected area. No production route is seeded from sample coordinates or a mock dataset.

| Dataset | Oakville source | Use in scoring |
|---|---|---|
| Trails | [Trails feature layer](https://maps.oakville.ca/oakgis/rest/services/ArcGISOnline/AGO_Accessibility/MapServer/6) | Asset type, mapped surface, and winter-maintenance responsibility |
| Sidewalks | [Sidewalks feature layer](https://maps.oakville.ca/oakgis/rest/services/ArcGISOnline/AGO_OpenData/MapServer/23) | Mapped sidewalk presence, surface, and maintenance responsibility |
| Cycling facilities | [Transport Cycling Facilities feature layer](https://maps.oakville.ca/oakgis/rest/services/SBS/Transport_Cycling_Facilities/FeatureServer/2) | Bike lane, buffered bike lane, paved shoulder, sharrow, and signed-route type |
| Road network | [Road segments feature layer](https://maps.oakville.ca/oakgis/rest/services/SBS/Road_Segments/FeatureServer/21) | Posted speed limit and street name |
Oakville's official [Trails and Cycleways map](https://experience.arcgis.com/experience/7b1c865685a04b64a2fa8cdf585c7108) describes the cycleways as consultant-captured in 2023 and maintained by Active Transportation. The Town's [open data licence](https://www.oakville.ca/town-hall/plans-strategies/open-data/open-data-licence/) permits reuse with attribution. This app attributes reused local data as “Contains information licensed under the Open Government Licence — Town of Oakville.”

The Town also publishes [Snow Maintenance Zones](https://services5.arcgis.com/QJebCdoMf4PF8fJP/arcgis/rest/services/Snow_Maintenance_Zones/FeatureServer) (40 zone polygons when checked). These boundaries are not live plow traces or proof that a route is currently cleared, so the router does not treat them as such. Crossing risk is discounted at the Town's traffic signals and existing pedestrian crossovers (SBS/Traffic_Assets layers 2 and 10). These layers are publicly viewable, but their catalog records do not state an open-data reuse licence; confirm permission before relying on them beyond a demo.

## Community safety report for planners

Download `/api/planning-report.csv` for intersection-level near-miss counts from the previous 365 days and nearby Town road, trail, sidewalk, and cycling-facility attributes when those GIS layers are cached. It includes rounded intersection coordinates and aggregated counts, but excludes reporter identifiers and individual report timestamps. Only intersections within 50 m of a mapped Town road are included. GIS proximity is context, not evidence that an asset caused a report or that infrastructure is absent when no nearby match is shown.

Near-miss reports are voluntary, unverified, and self-selected. They are community signals for further investigation, not collision records, representative survey results, or a substitute for municipal safety analysis.

## Walk companion and demo

The preset Oakville walking route loads by default, so **Start live walk** is available without enabling Demo mode. Live walking also works for any other planned walking route. Allow browser location access to see route progress and hear safety or sustained-behind-pace alerts. Tracking uses foreground browser location and stops when the walk ends or the route is changed.

Demo mode is available at `/?demo=1`, which loads the preset walk and reveals **Play walk demo** without showing a mode switch in the normal planner. Use **Exit demo** or change the trip to leave demo mode. The replay uses scripted locations, a clearly labeled generated near-miss report, and an accelerated clock so both warning types can be shown quickly. It moves quickly between warnings, slows or holds during their voice sequences, then speeds up again. The generated location/report is not sent to the API, stored, or included in the city report.

## What the data does not establish

Safety scores are transparent heuristics, not validated collision-risk ratings. A search of the public Oakville ArcGIS catalog did not locate an authoritative collision-history layer or municipal street-lighting layer, so neither is used as if it existed. The after-dark option uses OpenStreetMap `lit` tags (missing tags mean unknown, not necessarily unlit). The weather option uses mapped trail/sidewalk surface and Oakville's maintenance-responsibility fields; it does not provide live weather, current plow positions, or guaranteed winter service. Traffic volume, slope/blind-hill risk, and pedestrian signal timing are also not established by the layers currently queried. CO₂ and calorie numbers are rough estimates, not measured outcomes.

Public Overpass/Nominatim and ArcGIS services can rate-limit or be temporarily unavailable. The route response marks unavailable city layers instead of silently presenting them as applied; public-instance reliability is not suitable for a high-volume deployment.
