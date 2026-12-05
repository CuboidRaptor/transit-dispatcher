import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownUp, ArrowRight, Bike, Check, ChevronDown, Clock3, CloudRain, Footprints, Leaf,
  LocateFixed, MapPin, Moon, Navigation, Search, ShieldCheck, Sparkles,
  TriangleAlert, X,
} from "lucide-react";
import { CircleMarker, MapContainer, Polyline, TileLayer, useMap } from "react-leaflet";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";
const OAKVILLE = [43.4443, -79.6666];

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
    if (points.length) map.fitBounds(points, { padding: [55, 55], maxZoom: 16 });
  }, [map, routes, origin, destination]);
  return null;
}

function RecenterButton() {
  const map = useMap();
  return (
    <button title="Center on Oakville" onClick={() => map.setView(OAKVILLE, 14)}>
      <LocateFixed size={17} />
    </button>
  );
}

function PlaceField({ label, value, onChange, selected, onSelect, icon, placeholder }) {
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
      <label>{label}</label>
      <div className="field-control">
        <span className="field-icon">{icon}</span>
        <input
          value={value}
          placeholder={placeholder}
          onChange={(event) => onChange(event.target.value)}
          aria-label={label}
        />
        {busy && <span className="searching">Searching</span>}
        {selected && <Check size={15} className="selected-check" />}
      </div>
      {results.length > 0 && (
        <div className="suggestions">
          {results.map((result) => (
            <button key={`${result.lat}-${result.lon}`} onClick={() => onSelect(result)}>
              <MapPin size={15} />
              <span>{result.label}</span>
            </button>
          ))}
        </div>
      )}
      {searchError && !selected && <span className="search-error">Place search is unavailable</span>}
    </div>
  );
}

function ScoreRing({ score }) {
  return (
    <div className="score-ring" style={{ "--score": `${score * 3.6}deg` }}>
      <span>{score}</span><small>/100</small>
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
  const [notice, setNotice] = useState("");
  const [panelOpen, setPanelOpen] = useState(true);

  const runRoute = async () => {
    if (!origin || !destination) {
      setError("Choose a start and destination from the search suggestions.");
      return;
    }
    if (!origin.selected || !destination.selected) {
      setError("Select a matching place from the search suggestions before finding a route.");
      return;
    }
    setLoading(true);
    setError("");
    setNotice("");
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
      if (!response.ok) throw new Error(data.detail || "Could not calculate routes.");
      setRoutes(data);
    } catch (reason) {
      setError(reason.message || "Could not reach the routing service.");
      setRoutes(null);
    } finally {
      setLoading(false);
    }
  };
  const debounce = useRef();
  useEffect(() => {
    if (!routes) return;
    clearTimeout(debounce.current);
    debounce.current = setTimeout(runRoute, 650);
    return () => clearTimeout(debounce.current);
  }, [budget]);

  const routeLines = useMemo(() => routes ? [routes.fastest, routes.safest] : [], [routes]);
  const minutesSaved = routes ? Math.max(0, routes.safest.minutes - routes.fastest.minutes) : 0;
  const editPlace = (setter, text) => {
    setter({ label: text, selected: false });
    setRoutes(null);
    setError("");
  };
  const selectPlace = (setter, place) => {
    setter({ ...place, selected: true });
    setRoutes(null);
    setError("");
  };

  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="#" aria-label="Better Intersections home">
          <span className="brand-mark"><Navigation size={19} fill="currentColor" /></span>
          <span>better<span className="brand-light">intersections</span></span>
        </a>
        <div className="topbar-meta"><span className="live-dot" /> OAKVILLE, ONTARIO <span className="topbar-divider">/</span> ROUTE PLANNER</div>
        <button className="how-button" onClick={() => setNotice("Safety estimates use OpenStreetMap tags for paths, bike lanes, road type, speed limits, lighting and surfaces.")}>
          <Sparkles size={15} /> How it works
        </button>
      </header>

      <section className="workspace">
        <aside className={`planner ${panelOpen ? "" : "planner-collapsed"}`}>
          <button className="panel-toggle" onClick={() => setPanelOpen(!panelOpen)} aria-label="Toggle route planner">
            {panelOpen ? <X size={16} /> : <ChevronDown size={16} />}
          </button>
          {panelOpen && <>
            <div className="eyebrow"><span className="eyebrow-line" /> A LITTLE MORE PEACE OF MIND</div>
            <h1>Take the safer<br />way <span>there.</span></h1>
            <p className="intro">Find a route that makes the most of your time—and looks out for you along the way.</p>

            <div className="places">
              <div className="route-connector"><i /><i /><i /></div>
              <PlaceField label="STARTING POINT" value={origin.label} selected={origin.selected} icon={<span className="start-dot" />} placeholder="Search a place or address"
                onChange={(text) => editPlace(setOrigin, text)} onSelect={(place) => selectPlace(setOrigin, place)} />
              <button className="swap-button" aria-label="Swap start and destination" onClick={() => { setOrigin(destination); setDestination(origin); setRoutes(null); }}><ArrowDownUp size={15} /></button>
              <PlaceField label="DESTINATION" value={destination.label} selected={destination.selected} icon={<MapPin size={16} />} placeholder="Where are you headed?"
                onChange={(text) => editPlace(setDestination, text)} onSelect={(place) => selectPlace(setDestination, place)} />
            </div>

            <div className="mode-row">
              <span className="section-label">I'M</span>
              <div className="mode-switch">
                <button className={mode === "walking" ? "active" : ""} onClick={() => { setMode("walking"); setRoutes(null); }}><Footprints size={16} /> Walking</button>
                <button className={mode === "biking" ? "active" : ""} onClick={() => { setMode("biking"); setRoutes(null); }}><Bike size={17} /> Biking</button>
              </div>
            </div>

            <div className="budget-block">
              <div className="budget-heading"><span className="section-label">I HAVE UP TO</span><strong>{budget}<small> min</small></strong></div>
              <input aria-label="Maximum travel time in minutes" type="range" min="10" max="60" step="1" value={budget} onChange={(event) => setBudget(Number(event.target.value))} style={{ "--progress": `${((budget - 10) / 50) * 100}%` }} />
              <div className="range-labels"><span>10 min</span><span>60 min</span></div>
            </div>

            <div className="conditions">
              <span className="section-label">PLAN FOR</span>
              <button className={`condition-pill ${afterDark ? "on" : ""}`} onClick={() => { setAfterDark(!afterDark); setRoutes(null); }}><Moon size={14} /> After dark</button>
              <button className={`condition-pill ${badWeather ? "on" : ""}`} onClick={() => { setBadWeather(!badWeather); setRoutes(null); }}><CloudRain size={14} /> Rain / snow</button>
            </div>
            {(afterDark || badWeather) && <p className="condition-note">
              {afterDark && "After dark: known-unlit paths get a larger penalty; unknown OSM lighting gets a smaller uncertainty penalty. Oakville lighting data was not found. "}
              {badWeather && "Weather scoring uses Oakville trail/sidewalk surface and winter-maintenance fields, not live plowing or weather."}
            </p>}

            <button className="find-button" onClick={runRoute} disabled={loading}>
              {loading ? <span className="loader" /> : <><ShieldCheck size={18} /> Find my safer route <ArrowRight size={17} /></>}
            </button>
            {error && <div className="error-box"><TriangleAlert size={16} /><span>{error}</span></div>}
            {notice && <div className="notice-box">{notice}<button onClick={() => setNotice("")}><X size={14} /></button></div>}
            <div className="map-credit">Thoughtful routes, powered by <strong>OpenStreetMap</strong></div>
          </>}
        </aside>

        <section className="map-area" aria-label="Route map">
          <MapContainer center={OAKVILLE} zoom={14} zoomControl={false} className="map">
            <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
            <FitRoutes routes={routeLines} origin={origin} destination={destination} />
            {routes?.fastest && <Polyline positions={routes.fastest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: "#e47765", weight: 5, opacity: 0.78, dashArray: "9 10", lineCap: "round" }} />}
            {routes?.safest && <Polyline positions={routes.safest.coordinates.map(([lon, lat]) => [lat, lon])} pathOptions={{ color: "#39785e", weight: 6, opacity: 0.94, lineCap: "round" }} />}
            {origin.selected && <CircleMarker center={[origin.lat, origin.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: "#39785e", fillOpacity: 1 }} />}
            {destination.selected && <CircleMarker center={[destination.lat, destination.lon]} radius={8} pathOptions={{ color: "#fff", weight: 3, fillColor: "#e47765", fillOpacity: 1 }} />}
            <div className="map-controls">
              <RecenterButton />
            </div>
          </MapContainer>
          <div className="map-label"><span className="map-label-dot" /> LIVE MAP <span>·</span> OAKVILLE</div>
          {routes && (
            <>
              <div className="route-legend">
                <div><i className="legend-safe" /> Safest within budget</div>
                <div><i className="legend-fast" /> Fastest route</div>
              </div>
              <div className="route-cards">
                <article className="route-card recommended">
                  <div className="route-card-top"><span className="route-kicker"><ShieldCheck size={14} /> YOUR SAFER PICK</span><span className="route-tag">WITHIN {budget} MIN</span></div>
                  <div className="route-info"><ScoreRing score={routes.safest.safety_score} /><div><h2>Safest within budget</h2><p><strong>{routes.safest.minutes} min</strong><span>·</span>{routes.safest.distance_km} km</p></div><div className="route-extra"><Clock3 size={14} /> +{minutesSaved} min</div></div>
                  <div className="route-card-foot"><span>Safer streets, selected for you</span><span><Leaf size={14} /> {routes.sustainability.calories_burned} cal</span></div>
                </article>
                <article className="route-card fastest">
                  <div className="route-card-top"><span className="route-kicker"><Navigation size={13} /> FASTEST</span><span className="route-tag">BASELINE</span></div>
                  <div className="route-info"><div className="mini-score">{routes.fastest.safety_score}<small>/100</small></div><div><h2>Fastest route</h2><p><strong>{routes.fastest.minutes} min</strong><span>·</span>{routes.fastest.distance_km} km</p></div></div>
                  <div className="route-card-foot"><span>Direct, familiar streets</span><span>{routes.sustainability.co2_saved_kg} kg CO₂ avoided*</span></div>
                </article>
              </div>
              <div className="data-provenance">
                <span>LIVE OAKVILLE DATA</span>
                {routes.data_sources?.routing_network?.includes("unavailable") && (
                  <strong className="network-fallback">Using city network (OSM unavailable)</strong>
                )}
                {routes.data_sources?.sources?.map((source) => (
                  <a
                    key={source.name}
                    href={source.url}
                    target="_blank"
                    rel="noreferrer"
                    className={source.status === "available" ? "" : "source-unavailable"}
                    title={`${source.features} features queried; ${source.matched_route_segments} route links matched`}
                  >
                    {source.name.replace("Oakville ", "")}
                    {source.status === "available" ? ` · ${source.matched_route_segments} links` : " · unavailable"}
                  </a>
                ))}
                <a
                  href="https://www.oakville.ca/town-hall/plans-strategies/open-data/open-data-licence/"
                  target="_blank"
                  rel="noreferrer"
                  title={routes.data_sources?.attribution}
                >
                  Data licence
                </a>
              </div>
              <div className="data-disclaimer">{routes.data_note} *Estimated versus driving; calories and emissions are approximate.</div>
            </>
          )}
          {!routes && !loading && <div className="map-hint"><div className="hint-icon"><Search size={17} /></div><div><strong>Your next route, rethought.</strong><span>Choose your time budget, then find a calmer way across town.</span></div><ArrowRight size={17} /></div>}
          {loading && <div className="map-loading"><span className="loader" /> Finding your routes in OpenStreetMap…</div>}
        </section>
      </section>
      <footer className="footer"><span>BETTER INTERSECTIONS <i>·</i> MAKING EVERY JOURNEY A LITTLE SAFER</span><span>Map data © OpenStreetMap contributors</span></footer>
    </main>
  );
}
