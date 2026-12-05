import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownUp, Bike, Check, ChevronDown, CloudRain, Footprints, LocateFixed, MapPin, Moon,
  ExternalLink, Navigation, Share2, TriangleAlert, X,
} from "lucide-react";
import L from "leaflet";
import { CircleMarker, MapContainer, Marker, Polyline, TileLayer, Tooltip, useMap, useMapEvents } from "react-leaflet";

// Same origin in production builds (e.g. Vercel serves /api); the local API server in development.
const API = import.meta.env.VITE_API_URL ?? (import.meta.env.DEV ? "http://localhost:8000" : "");
const OAKVILLE = [43.4443, -79.6666];
const COMPACT_QUERY = "(max-width: 899px)";
const SAFE_COLOR = "#2f6e53";
const FAST_COLOR = "#e0705d";

const prefersReducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function FitRoutes({ routes, origin, destination }) {
  const map = useMap();
  useEffect(() => {
    const points = [];
    for (const route of routes) {
      if (route?.coordinates) points.push(...route.coordinates.map(([lon, lat]) => [lat, lon]));
    }
    if (origin?.selected && destination?.selected) {
      points.push([origin.lat, origin.lon], [destination.lat, destination.lon]);
    }
    if (!points.length) return;
    // On wide screens the results card covers the bottom-left of the map; leave room for it.
    const bottom = routes.length && !window.matchMedia(COMPACT_QUERY).matches ? 320 : 32;
    map.fitBounds(points, { paddingTopLeft: [32, 32], paddingBottomRight: [32, bottom], maxZoom: 16 });
  }, [map, routes, origin, destination]);
  return null;
}

const cautionIcons = new Map();

// Road-style caution sign; bigger with more reports, with a count badge once there are several.
function cautionIcon(reports) {
  const level = Math.min(reports, 5);
  if (!cautionIcons.has(level)) {
    const size = 24 + level * 2;
    const badge = reports > 1 ? `<span class="near-miss-count">${level === 5 ? "5+" : level}</span>` : "";
    cautionIcons.set(level, L.divIcon({
      className: "near-miss-icon",
      iconSize: [size, size],
      iconAnchor: [size / 2, size * 0.62],
      tooltipAnchor: [0, -size * 0.55],
      html: `<svg viewBox="0 0 24 24" width="${size}" height="${size}" aria-hidden="true">
        <path d="M12 2.2 23 21.2H1Z" fill="#f5c400" stroke="#1d1d1b" stroke-width="1.6" stroke-linejoin="round"/>
        <rect x="10.9" y="8.4" width="2.2" height="7" rx="1.1" fill="#1d1d1b"/>
        <circle cx="12" cy="18.1" r="1.3" fill="#1d1d1b"/>
      </svg>${badge}`,
    }));
  }
  return cautionIcons.get(level);
}
const LOCATION_ACCURACY_M = 75;

function NearMissLayer({ refreshKey }) {
  const map = useMap();
  const [spots, setSpots] = useState([]);
  const timer = useRef();
  const load = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      if (map.getZoom() < 13) {
        setSpots([]);
        return;
      }
      const bounds = map.getBounds();
      const query = new URLSearchParams({
        south: bounds.getSouth(), west: bounds.getWest(), north: bounds.getNorth(), east: bounds.getEast(),
      });
      try {
        const response = await fetch(`${API}/api/near-misses?${query}`);
        if (response.ok) setSpots(await response.json());
      } catch {
        // Markers are a nice-to-have; routing still accounts for reports server-side.
      }
    }, 300);
  };
  useMapEvents({ moveend: load });
  useEffect(() => {
    load();
    return () => clearTimeout(timer.current);
  }, [refreshKey]);
  return spots.map((spot) => (
    <Marker key={`${spot.lat},${spot.lon}`} position={[spot.lat, spot.lon]} icon={cautionIcon(spot.reports)}
      keyboard={false} alt={`${spot.reports} near misses reported`}>
      <Tooltip direction="top">
        {spot.reports} near miss{spot.reports === 1 ? "" : "es"} reported
      </Tooltip>
    </Marker>
  ));
}

function PickSpot({ active, onPick }) {
  useMapEvents({
    click(event) {
      if (active) onPick(event.latlng.lat, event.latlng.lng);
    },
  });
  return null;
}

function RecenterButton() {
  const map = useMap();
  return (
    <button type="button" className="icon-button" aria-label="Center map on Oakville" title="Center on Oakville"
      onClick={() => map.setView(OAKVILLE, 14)}>
      <LocateFixed size={18} />
    </button>
  );
}

function PlaceField({ id, label, value, onChange, selected, onSelect, icon, placeholder }) {
  const [results, setResults] = useState([]);
  const [busy, setBusy] = useState(false);
  const [searchError, setSearchError] = useState(false);
  const timer = useRef();
  useEffect(() => {
    if (selected || value.trim().length < 3) {
      setResults([]);
      setSearchError(false);
      return;
    }
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      setBusy(true);
      setSearchError(false);
      try {
        const response = await fetch(`${API}/api/search?q=${encodeURIComponent(value)}`);
        if (!response.ok) throw new Error("Place search is unavailable");
        setResults(await response.json());
      } catch {
        setResults([]);
        setSearchError(true);
      } finally {
        setBusy(false);
      }
    }, 450);
    return () => clearTimeout(timer.current);
  }, [value, selected]);
  return (
    <div className="place-field">
      <label htmlFor={id}>{label}</label>
      <div className={`field-control ${selected ? "is-selected" : ""}`}>
        <span className="field-icon" aria-hidden="true">{icon}</span>
        <input
          id={id}
          value={value}
          placeholder={placeholder}
          autoComplete="off"
          enterKeyHint="search"
          onChange={(event) => onChange(event.target.value)}
        />
        {busy && <span className="field-status">Searching…</span>}
        {selected && <Check size={18} className="field-check" aria-label="Place selected" />}
      </div>
      {results.length > 0 && (
        <ul className="suggestions" aria-label={`${label} suggestions`}>
          {results.map((result) => (
            <li key={`${result.lat}-${result.lon}`}>
              <button type="button" onClick={() => onSelect(result)}>
                <MapPin size={16} aria-hidden="true" />
                <span>{result.label}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {searchError && !selected && <p className="field-error">Place search is unavailable. Try again in a moment.</p>}
    </div>
  );
}

function scoreLevel(score) {
  return score >= 80 ? "good" : score >= 60 ? "fair" : "poor";
}

function resultsNote(routes, budget) {
  const unlimited = routes.safest_without_limit;
  if (unlimited && unlimited.safety_score > routes.safest.safety_score && unlimited.minutes > budget) {
    return `A safer route (score ${unlimited.safety_score}) takes about ${unlimited.minutes} min. Raise the time limit to use it.`;
  }
  if (unlimited && routes.safest.minutes < budget) {
    return "This is the safest route; more time won't change it.";
  }
  return `About ${routes.sustainability.calories_burned} kcal · ${routes.sustainability.co2_saved_kg} kg CO₂ saved vs driving`;
}

// Google Maps directions URLs accept up to 9 waypoints; keep one spare for safety.
const GOOGLE_MAPS_WAYPOINTS = 8;

/**
 * Directions link that makes Google Maps follow our route: points spread evenly along it are passed
 * as waypoints, since Google would otherwise pick its own (usually fastest) path.
 */
function googleMapsUrl(route, origin, destination, mode) {
  const coords = route.coordinates; // [lon, lat]
  const along = [0];
  for (let i = 1; i < coords.length; i += 1) {
    const [x1, y1] = coords[i - 1];
    const [x2, y2] = coords[i];
    const dx = (x2 - x1) * Math.cos((y1 * Math.PI) / 180);
    along.push(along[i - 1] + Math.hypot(dx, y2 - y1));
  }
  const total = along[along.length - 1];
  const waypoints = [];
  for (let k = 1; k <= GOOGLE_MAPS_WAYPOINTS && total > 0; k += 1) {
    const target = (total * k) / (GOOGLE_MAPS_WAYPOINTS + 1);
    const index = along.findIndex((distance) => distance >= target);
    const [lon, lat] = coords[index];
    waypoints.push(`${lat.toFixed(6)},${lon.toFixed(6)}`);
  }
  const params = new URLSearchParams({
    api: "1",
    origin: `${origin.lat},${origin.lon}`,
    destination: `${destination.lat},${destination.lon}`,
    travelmode: mode === "biking" ? "bicycling" : "walking",
  });
  if (waypoints.length) params.set("waypoints", waypoints.join("|"));
  return `https://www.google.com/maps/dir/?${params}`;
}

function readSharedTrip() {
  const params = new URLSearchParams(window.location.search);
  const point = (prefix) => {
    const latText = params.get(`${prefix}Lat`);
    const lonText = params.get(`${prefix}Lon`);
    const label = params.get(`${prefix}Label`)?.trim();
    const lat = Number(latText);
    const lon = Number(lonText);
    if (
      latText === null || latText.trim() === "" || lonText === null || lonText.trim() === "" || !label ||
      !Number.isFinite(lat) || lat < -90 || lat > 90 ||
      !Number.isFinite(lon) || lon < -180 || lon > 180
    ) return null;
    return { lat, lon, label, selected: true };
  };
  const origin = point("from");
  const destination = point("to");
  const budget = Number(params.get("budget"));
  return {
    origin: origin && destination ? origin : { label: "", selected: false },
    destination: origin && destination ? destination : { label: "", selected: false },
    mode: params.get("mode") === "biking" ? "biking" : "walking",
    budget: Number.isInteger(budget) && budget >= 10 && budget <= 60 ? budget : 30,
    afterDark: params.get("dark") === "1",
    badWeather: params.get("weather") === "1",
  };
}

function RouteRow({ kind, title, route, extra }) {
  return (
    <div className={`route-row route-row-${kind}`}>
      <span className="route-swatch" aria-hidden="true" />
      <div className="route-text">
        <span className="route-title">{title}</span>
        <span className="route-meta">
          <strong>{route.minutes} min</strong> · {route.distance_km} km{extra ? ` · ${extra}` : ""}
        </span>
      </div>
      <span className={`score score-${scoreLevel(route.safety_score)}`} title="Estimated safety score out of 100">
        {route.safety_score}
        <span className="visually-hidden"> out of 100 safety score</span>
      </span>
    </div>
  );
}

export default function App() {
  const [initialTrip] = useState(readSharedTrip);
  const [origin, setOrigin] = useState(initialTrip.origin);
  const [destination, setDestination] = useState(initialTrip.destination);
  const [mode, setMode] = useState(initialTrip.mode);
  const [budget, setBudget] = useState(initialTrip.budget);
  const [afterDark, setAfterDark] = useState(initialTrip.afterDark);
  const [badWeather, setBadWeather] = useState(initialTrip.badWeather);
  const [routes, setRoutes] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const latestRequest = useRef(0);
  const ready = origin.selected && destination.selected;
  const [reportState, setReportState] = useState("idle"); // idle | locating | picking | sending
  const [toast, setToast] = useState(null);
  const [nearMissVersion, setNearMissVersion] = useState(0);
  const toastTimer = useRef();

  const runRoute = async () => {
    if (!ready) return;
    const requestId = ++latestRequest.current;
    const isStale = () => requestId !== latestRequest.current;
    setLoading(true);
    setError("");
    try {
      const response = await fetch(`${API}/api/route`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          origin, destination, mode, budget_minutes: budget,
          after_dark: afterDark, bad_weather: badWeather,
        }),
      });
      const data = await response.json();
      if (isStale()) return;
      if (!response.ok) throw new Error(data.detail || "Could not calculate routes.");
      setRoutes(data);
      if (window.matchMedia(COMPACT_QUERY).matches) {
        // On phones the map sits above the form; bring it back into view to show the result.
        window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
      }
    } catch (reason) {
      if (isStale()) return;
      setError(reason.message || "Could not reach the routing service.");
      setRoutes(null);
    } finally {
      if (!isStale()) setLoading(false);
    }
  };
  // Route as soon as both places are chosen, and again whenever a setting changes.
  const debounce = useRef();
  const lastBudget = useRef(budget);
  useEffect(() => {
    if (!ready) return;
    // Slider drags fire many changes; wait for it to settle. Other changes route right away.
    const delay = lastBudget.current !== budget ? 650 : 0;
    lastBudget.current = budget;
    clearTimeout(debounce.current);
    debounce.current = setTimeout(runRoute, delay);
    return () => clearTimeout(debounce.current);
  }, [ready, origin.lat, origin.lon, destination.lat, destination.lon, mode, afterDark, badWeather, budget]);

  const routeLines = useMemo(() => routes ? [routes.fastest, routes.safest] : [], [routes]);
  const extraMinutes = routes ? Math.max(0, routes.safest.minutes - routes.fastest.minutes) : 0;
  const showToast = (next) => {
    clearTimeout(toastTimer.current);
    setToast(next);
    toastTimer.current = setTimeout(() => setToast(null), next.undoId ? 10000 : 6000);
  };
  const shareRoute = async () => {
    const url = new URL(window.location.href);
    url.search = "";
    url.hash = "";
    for (const [key, value] of Object.entries({
      fromLat: origin.lat,
      fromLon: origin.lon,
      fromLabel: origin.label,
      toLat: destination.lat,
      toLon: destination.lon,
      toLabel: destination.label,
      mode,
      budget,
      dark: afterDark ? "1" : "0",
      weather: badWeather ? "1" : "0",
    })) {
      url.searchParams.set(key, String(value));
    }
    const data = {
      title: "My safer route",
      text: `${origin.label} to ${destination.label}. This link includes both trip locations; the route is recalculated when opened.`,
      url: url.toString(),
    };
    try {
      if (navigator.share) {
        await navigator.share(data);
        showToast({ message: "Route shared." });
      } else if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(data.url);
        showToast({ message: "Route link copied. It includes both trip locations." });
      } else {
        throw new Error("Sharing isn't available in this browser.");
      }
    } catch (reason) {
      if (reason.name === "AbortError") return;
      showToast({ message: reason.message || "Could not share this route.", tone: "error" });
    }
  };
  const afterReportChange = () => {
    setNearMissVersion((version) => version + 1);
    // Reports change intersection risk, so refresh the shown routes.
    if (ready) runRoute();
  };
  const sendReport = async (lat, lon, fromLocation = false) => {
    setReportState("sending");
    try {
      const response = await fetch(`${API}/api/near-misses`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lat, lon }),
      });
      const data = await response.json();
      if (response.status === 422 && fromLocation) {
        // Not standing at an intersection (e.g. reporting after walking on): let them tap it.
        setReportState("picking");
        showToast({ message: "No intersection right here. Tap the one where it happened." });
        return;
      }
      if (!response.ok) throw new Error(data.detail || "Could not save the report.");
      showToast({
        message: data.reports > 1
          ? `Near miss reported. ${data.reports} reports at this intersection.`
          : "Near miss reported at this intersection.",
        undoId: data.id,
      });
      afterReportChange();
    } catch (reason) {
      showToast({ message: reason.message || "Could not reach the server.", tone: "error" });
    }
    setReportState((state) => (state === "sending" ? "idle" : state));
  };
  const startReport = () => {
    if (!("geolocation" in navigator)) {
      setReportState("picking");
      return;
    }
    setReportState("locating");
    navigator.geolocation.getCurrentPosition(
      (position) => {
        if (position.coords.accuracy > LOCATION_ACCURACY_M) {
          setReportState("picking");
          showToast({ message: "Your location isn't precise enough. Tap the intersection on the map." });
          return;
        }
        sendReport(position.coords.latitude, position.coords.longitude, true);
      },
      () => setReportState("picking"), // Denied, unavailable or timed out: let them tap the map.
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 30000 },
    );
  };
  const undoReport = async (id) => {
    setToast(null);
    try {
      const response = await fetch(`${API}/api/near-misses/${id}`, { method: "DELETE" });
      if (!response.ok) throw new Error();
      showToast({ message: "Report removed." });
      afterReportChange();
    } catch {
      showToast({ message: "This report can no longer be undone.", tone: "error" });
    }
  };

  const resetResults = () => {
    latestRequest.current += 1; // Drop any response still in flight for the old inputs.
    setRoutes(null);
    setLoading(false);
  };
  const editPlace = (setter, text) => {
    setter({ label: text, selected: false });
    resetResults();
    setError("");
  };
  const selectPlace = (setter, place) => {
    setter({ ...place, selected: true });
    resetResults();
    setError("");
  };
  const changeOption = (apply) => {
    apply();
    resetResults();
    setError("");
  };
  const usingFallback = routes?.data_sources?.routing_network?.includes("unavailable");

  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Better Intersections home">
          <span className="brand-mark" aria-hidden="true"><Navigation size={16} fill="currentColor" /></span>
          Better Intersections
        </a>
        <span className="topbar-area">Oakville, Ontario</span>
      </header>

      <main className="workspace">
        <section className={`map-area ${reportState === "picking" ? "is-picking" : ""}`} aria-label="Route map">
          <MapContainer center={OAKVILLE} zoom={14} zoomControl={false} className="map">
            <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
            <FitRoutes routes={routeLines} origin={origin} destination={destination} />
            {routes?.fastest && <Polyline positions={routes.fastest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: FAST_COLOR, weight: 5, opacity: 0.85, dashArray: "8 10", lineCap: "round" }} />}
            {routes?.safest && <Polyline positions={routes.safest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: SAFE_COLOR, weight: 6, opacity: 0.95, lineCap: "round" }} />}
            {origin.selected && <CircleMarker center={[origin.lat, origin.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: SAFE_COLOR, fillOpacity: 1 }} />}
            {destination.selected && <CircleMarker center={[destination.lat, destination.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: FAST_COLOR, fillOpacity: 1 }} />}
            <NearMissLayer refreshKey={nearMissVersion} />
            <PickSpot active={reportState === "picking"} onPick={sendReport} />
            <div className="map-controls">
              <RecenterButton />
            </div>
          </MapContainer>
          {reportState === "picking" ? (
            <div className="pick-banner" role="status">
              <span>Tap the intersection where it happened</span>
              <button type="button" className="text-button" onClick={() => setReportState("idle")}>Cancel</button>
            </div>
          ) : (
            <button type="button" className="report-button" onClick={startReport} disabled={reportState !== "idle"}>
              <TriangleAlert size={18} aria-hidden="true" />
              {reportState === "locating" ? "Locating…" : reportState === "sending" ? "Saving…" : "Report near miss"}
            </button>
          )}
          {loading && <div className="map-status" role="status"><span className="loader" aria-hidden="true" /> Finding routes…</div>}
          {routes && (
            <section className="results" aria-label="Route results" aria-live="polite">
              <RouteRow kind="safe" title="Safer route" route={routes.safest}
                extra={extraMinutes ? `+${extraMinutes} min` : "no extra time"} />
              <RouteRow kind="fast" title="Fastest route" route={routes.fastest} />
              <p className="results-foot">{resultsNote(routes, budget)}</p>
              <a className="maps-link" href={googleMapsUrl(routes.safest, origin, destination, mode)}
                target="_blank" rel="noopener noreferrer">
                <ExternalLink size={16} aria-hidden="true" /> Open safer route in Google Maps
              </a>
              <button type="button" className="share-link" onClick={shareRoute} disabled={loading}>
                <Share2 size={16} aria-hidden="true" /> Share safer route
              </button>
            </section>
          )}
        </section>

        <aside className="planner">
          <div className="planner-intro">
            <h1>Plan a safer walk or ride</h1>
            <p>Trails and quiet streets first, big roads last, within your time limit.</p>
          </div>

          <form className="planner-form" onSubmit={(event) => event.preventDefault()}>
            <div className="places">
              <PlaceField id="origin" label="From" value={origin.label} selected={origin.selected}
                icon={<span className="start-dot" />} placeholder="Search a place or address"
                onChange={(text) => editPlace(setOrigin, text)} onSelect={(place) => selectPlace(setOrigin, place)} />
              <button type="button" className="icon-button swap-button" aria-label="Swap start and destination"
                onClick={() => { setOrigin(destination); setDestination(origin); resetResults(); }}>
                <ArrowDownUp size={18} />
              </button>
              <PlaceField id="destination" label="To" value={destination.label} selected={destination.selected}
                icon={<MapPin size={18} />} placeholder="Where are you headed?"
                onChange={(text) => editPlace(setDestination, text)} onSelect={(place) => selectPlace(setDestination, place)} />
            </div>

            <fieldset className="field-group">
              <legend>Travel by</legend>
              <div className="segmented">
                <button type="button" aria-pressed={mode === "walking"} onClick={() => changeOption(() => setMode("walking"))}>
                  <Footprints size={18} aria-hidden="true" /> Walking
                </button>
                <button type="button" aria-pressed={mode === "biking"} onClick={() => changeOption(() => setMode("biking"))}>
                  <Bike size={18} aria-hidden="true" /> Biking
                </button>
              </div>
            </fieldset>

            <div className="field-group">
              <div className="budget-heading">
                <label htmlFor="budget">Time limit</label>
                <output htmlFor="budget">{budget} min</output>
              </div>
              <input id="budget" type="range" min="10" max="60" step="1" value={budget}
                onChange={(event) => setBudget(Number(event.target.value))}
                style={{ "--progress": `${((budget - 10) / 50) * 100}%` }} />
              <div className="range-labels" aria-hidden="true"><span>10 min</span><span>60 min</span></div>
            </div>

            <fieldset className="field-group">
              <legend>Plan for</legend>
              <div className="toggles">
                <button type="button" className="toggle" aria-pressed={afterDark} onClick={() => changeOption(() => setAfterDark(!afterDark))}>
                  <Moon size={16} aria-hidden="true" /> After dark
                </button>
                <button type="button" className="toggle" aria-pressed={badWeather} onClick={() => changeOption(() => setBadWeather(!badWeather))}>
                  <CloudRain size={16} aria-hidden="true" /> Rain or snow
                </button>
              </div>
              {(afterDark || badWeather) && (
                <p className="hint">
                  {afterDark && "Unlit paths are avoided; paths with unknown lighting get a small penalty. "}
                  {badWeather && "Unpaved surfaces are avoided and town-maintained paths are favoured. This is not live weather or plowing data."}
                </p>
              )}
            </fieldset>

            {error && <div className="alert" role="alert"><TriangleAlert size={18} aria-hidden="true" /><span>{error}</span></div>}
          </form>

          <details className="about">
            <summary>How routes are chosen <ChevronDown size={18} aria-hidden="true" /></summary>
            <p>
              The safer route prefers multi-use trails and paths, then sidewalks and quiet residential streets,
              and avoids arterial roads and large intersections. Fast, wide roads and unsignalled crossings
              of big roads count against a route. It never exceeds your time limit.
            </p>
            <p>
              Had a close call? Tap “Report near miss” at the intersection. Each report makes routes avoid
              that intersection a little more; older reports count less over time. Reports are anonymous
              and can be undone for 10 minutes.
            </p>
            {routes?.data_note && <p>{routes.data_note}</p>}
            {routes?.data_sources?.sources && (
              <>
                <p className="about-label">Data used for this route{usingFallback ? " (OpenStreetMap unavailable, using town data)" : ""}</p>
                <ul className="sources">
                  {routes.data_sources.sources.map((source) => (
                    <li key={source.name}>
                      <a href={source.url} target="_blank" rel="noreferrer">{source.name.replace("Oakville ", "")}</a>
                      <span className={source.status === "available" ? "" : "source-unavailable"}>
                        {source.status === "available" ? `${source.matched_route_segments} links` : "unavailable"}
                      </span>
                    </li>
                  ))}
                </ul>
              </>
            )}
            <p className="fine-print">Safety scores, calories and CO₂ are estimates, not measured outcomes.</p>
          </details>

          <p className="credits">
            Map data © OpenStreetMap contributors. Contains information licensed under the{" "}
            <a href="https://www.oakville.ca/town-hall/plans-strategies/open-data/open-data-licence/" target="_blank" rel="noreferrer">
              Open Government Licence — Town of Oakville
            </a>.
          </p>
        </aside>
      </main>

      {toast && (
        <div className={`toast ${toast.tone === "error" ? "toast-error" : ""}`} role="status" aria-live="polite">
          <span>{toast.message}</span>
          {toast.undoId && (
            <button type="button" className="text-button" onClick={() => undoReport(toast.undoId)}>Undo</button>
          )}
          <button type="button" className="toast-close" aria-label="Dismiss" onClick={() => setToast(null)}>
            <X size={16} />
          </button>
        </div>
      )}
    </div>
  );
}
