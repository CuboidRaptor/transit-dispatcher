import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownUp, Bike, Check, ChevronDown, CloudRain, Footprints, LocateFixed, MapPin, Moon,
  Navigation, ShieldCheck, TriangleAlert,
} from "lucide-react";
import { CircleMarker, MapContainer, Polyline, TileLayer, useMap } from "react-leaflet";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";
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
    // Leave room for the results card that sits over the bottom of the map.
    const bottom = routes.length ? 200 : 32;
    map.fitBounds(points, { paddingTopLeft: [32, 32], paddingBottomRight: [32, bottom], maxZoom: 16 });
  }, [map, routes, origin, destination]);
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
  const [origin, setOrigin] = useState({ label: "", selected: false });
  const [destination, setDestination] = useState({ label: "", selected: false });
  const [mode, setMode] = useState("walking");
  const [budget, setBudget] = useState(30);
  const [afterDark, setAfterDark] = useState(false);
  const [badWeather, setBadWeather] = useState(false);
  const [routes, setRoutes] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // True once a search has run for the current places and options; the slider then re-runs it,
  // even after a "doesn't fit your time limit" error.
  const [searched, setSearched] = useState(false);
  const latestRequest = useRef(0);

  const runRoute = async () => {
    if (!origin.selected || !destination.selected) {
      setError("Choose a start and destination from the search suggestions.");
      return;
    }
    const requestId = ++latestRequest.current;
    const isStale = () => requestId !== latestRequest.current;
    setSearched(true);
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
  const debounce = useRef();
  useEffect(() => {
    if (!searched) return;
    clearTimeout(debounce.current);
    debounce.current = setTimeout(runRoute, 650);
    return () => clearTimeout(debounce.current);
  }, [budget]);

  const routeLines = useMemo(() => routes ? [routes.fastest, routes.safest] : [], [routes]);
  const extraMinutes = routes ? Math.max(0, routes.safest.minutes - routes.fastest.minutes) : 0;
  const resetResults = () => {
    latestRequest.current += 1; // Drop any response still in flight for the old inputs.
    setRoutes(null);
    setSearched(false);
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
        <section className="map-area" aria-label="Route map">
          <MapContainer center={OAKVILLE} zoom={14} zoomControl={false} className="map">
            <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
            <FitRoutes routes={routeLines} origin={origin} destination={destination} />
            {routes?.fastest && <Polyline positions={routes.fastest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: FAST_COLOR, weight: 5, opacity: 0.85, dashArray: "8 10", lineCap: "round" }} />}
            {routes?.safest && <Polyline positions={routes.safest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: SAFE_COLOR, weight: 6, opacity: 0.95, lineCap: "round" }} />}
            {origin.selected && <CircleMarker center={[origin.lat, origin.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: SAFE_COLOR, fillOpacity: 1 }} />}
            {destination.selected && <CircleMarker center={[destination.lat, destination.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: FAST_COLOR, fillOpacity: 1 }} />}
            <div className="map-controls">
              <RecenterButton />
            </div>
          </MapContainer>
          {loading && <div className="map-status" role="status"><span className="loader" aria-hidden="true" /> Finding routes…</div>}
          {routes && (
            <section className="results" aria-label="Route results" aria-live="polite">
              <RouteRow kind="safe" title="Safer route" route={routes.safest}
                extra={extraMinutes ? `+${extraMinutes} min` : "no extra time"} />
              <RouteRow kind="fast" title="Fastest route" route={routes.fastest} />
              <p className="results-foot">{resultsNote(routes, budget)}</p>
            </section>
          )}
        </section>

        <aside className="planner">
          <div className="planner-intro">
            <h1>Plan a safer walk or ride</h1>
            <p>Trails and quiet streets first, big roads last, within your time limit.</p>
          </div>

          <form className="planner-form" onSubmit={(event) => { event.preventDefault(); runRoute(); }}>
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

            <button type="submit" className="primary-button" disabled={loading}>
              {loading ? <><span className="loader" aria-hidden="true" /> Finding routes…</> : <><ShieldCheck size={18} aria-hidden="true" /> Find route</>}
            </button>
            {error && <div className="alert" role="alert"><TriangleAlert size={18} aria-hidden="true" /><span>{error}</span></div>}
          </form>

          <details className="about">
            <summary>How routes are chosen <ChevronDown size={18} aria-hidden="true" /></summary>
            <p>
              The safer route prefers multi-use trails and paths, then sidewalks and quiet residential streets,
              and avoids arterial roads and large intersections. Fast, wide roads and unsignalled crossings
              of big roads count against a route. It never exceeds your time limit.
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
    </div>
  );
}
