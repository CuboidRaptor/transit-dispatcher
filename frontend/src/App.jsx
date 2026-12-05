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
const DEMO_TRIP = {
  origin: { lat: 43.4443, lon: -79.6666, label: "Oakville Downtown", selected: true },
  destination: { lat: 43.448, lon: -79.6666, label: "Kerr Street", selected: true },
  mode: "walking",
  budget: 30,
  afterDark: false,
  badWeather: false,
};
const COMPACT_QUERY = "(max-width: 899px)";
const SAFE_COLOR = "#2f6e53";
const FAST_COLOR = "#e0705d";
const EARTH_RADIUS_M = 6_371_000;
const WALK_ALERT_RADIUS_M = 85;
const WALK_LOCATION_ACCURACY_M = 75;

const prefersReducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function distanceMeters(a, b) {
  const radians = (value) => (value * Math.PI) / 180;
  const lat1 = radians(a[0]);
  const lat2 = radians(b[0]);
  const dLat = lat2 - lat1;
  const dLon = radians(b[1] - a[1]);
  const hav = Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
  return EARTH_RADIUS_M * 2 * Math.atan2(Math.sqrt(hav), Math.sqrt(1 - hav));
}

function routeMetrics(coordinates = []) {
  const points = coordinates.map(([lon, lat]) => [lat, lon]);
  const cumulative = [0];
  for (let index = 1; index < points.length; index += 1) {
    cumulative.push(cumulative[index - 1] + distanceMeters(points[index - 1], points[index]));
  }
  return { points, cumulative, totalM: cumulative[cumulative.length - 1] || 0 };
}

function projectOntoRoute(point, metrics) {
  if (metrics.points.length < 2) {
    return {
      progressM: 0,
      distanceM: metrics.points.length ? distanceMeters(point, metrics.points[0]) : Infinity,
    };
  }
  const metersPerLat = Math.PI * EARTH_RADIUS_M / 180;
  const metersPerLon = metersPerLat * Math.cos((point[0] * Math.PI) / 180);
  let bestDistance = Infinity;
  let progressM = 0;
  for (let index = 0; index < metrics.points.length - 1; index += 1) {
    const start = metrics.points[index];
    const end = metrics.points[index + 1];
    const x1 = (start[1] - point[1]) * metersPerLon;
    const y1 = (start[0] - point[0]) * metersPerLat;
    const x2 = (end[1] - point[1]) * metersPerLon;
    const y2 = (end[0] - point[0]) * metersPerLat;
    const dx = x2 - x1;
    const dy = y2 - y1;
    const lengthSquared = dx * dx + dy * dy;
    const fraction = lengthSquared ? Math.max(0, Math.min(1, -(x1 * dx + y1 * dy) / lengthSquared)) : 0;
    const distance = Math.hypot(x1 + fraction * dx, y1 + fraction * dy);
    if (distance < bestDistance) {
      bestDistance = distance;
      progressM = metrics.cumulative[index] +
        (metrics.cumulative[index + 1] - metrics.cumulative[index]) * fraction;
    }
  }
  return { progressM, distanceM: bestDistance };
}

function pointAtFraction(metrics, fraction) {
  if (!metrics.points.length) return null;
  if (metrics.points.length === 1 || !metrics.totalM) return metrics.points[0];
  const target = metrics.totalM * Math.max(0, Math.min(1, fraction));
  let index = metrics.cumulative.findIndex((distance, i) => i > 0 && distance >= target);
  if (index < 0) index = metrics.points.length - 1;
  const startDistance = metrics.cumulative[index - 1];
  const segmentLength = metrics.cumulative[index] - startDistance;
  const t = segmentLength ? (target - startDistance) / segmentLength : 0;
  const start = metrics.points[index - 1];
  const end = metrics.points[index];
  return [start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t];
}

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
    const bottom = routes.length && !window.matchMedia(COMPACT_QUERY).matches ? 470 : 32;
    map.fitBounds(points, { paddingTopLeft: [32, 32], paddingBottomRight: [32, bottom], maxZoom: 16 });
  }, [map, routes, origin, destination]);
  return null;
}

const controlIcons = {
  signals: L.divIcon({
    className: "control-icon",
    iconSize: [14, 30],
    iconAnchor: [7, 15],
    tooltipAnchor: [0, -15],
    html: `<svg viewBox="0 0 14 30" width="14" height="30" aria-hidden="true">
      <rect x="0.75" y="0.75" width="12.5" height="28.5" rx="4" fill="#1d1d1b" stroke="#fff" stroke-width="1.5"/>
      <circle cx="7" cy="7.5" r="2.9" fill="#e5483a"/>
      <circle cx="7" cy="15" r="2.9" fill="#f5c400"/>
      <circle cx="7" cy="22.5" r="2.9" fill="#3fb56b"/>
    </svg>`,
  }),
  crossover: L.divIcon({
    className: "control-icon",
    iconSize: [22, 22],
    iconAnchor: [11, 11],
    tooltipAnchor: [0, -11],
    html: `<svg viewBox="0 0 22 22" width="22" height="22" aria-hidden="true">
      <rect x="0.75" y="0.75" width="20.5" height="20.5" rx="4" fill="#fff" stroke="#1d1d1b" stroke-width="1.5"/>
      <path d="M5 4.5v13M9 4.5v13M13 4.5v13M17 4.5v13" stroke="#1d1d1b" stroke-width="2.2"/>
    </svg>`,
  }),
};

// Traffic lights and pedestrian crossovers the shown routes pass (both routes, without repeats).
function RouteControls({ routes }) {
  const seen = new Set();
  const controls = [];
  for (const route of routes) {
    for (const control of route?.controls || []) {
      const key = `${control.lat},${control.lon}`;
      if (!seen.has(key)) {
        seen.add(key);
        controls.push(control);
      }
    }
  }
  return controls.map((control) => (
    <Marker key={`${control.lat},${control.lon}`} position={[control.lat, control.lon]}
      icon={controlIcons[control.kind] || controlIcons.signals} keyboard={false} zIndexOffset={-500}
      alt={control.kind === "crossover" ? "Pedestrian crossover" : "Traffic light"}>
      <Tooltip direction="top">{control.kind === "crossover" ? "Pedestrian crossover" : "Traffic light"}</Tooltip>
    </Marker>
  ));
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
  if (params.get("demo") === "1" || !params.toString()) {
    return {
      ...DEMO_TRIP,
      origin: { ...DEMO_TRIP.origin },
      destination: { ...DEMO_TRIP.destination },
    };
  }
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
  const [demoMode, setDemoMode] = useState(
    () => new URLSearchParams(window.location.search).get("demo") === "1",
  );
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
  const [walk, setWalk] = useState(null);
  const [walkError, setWalkError] = useState("");
  const [voiceEnabled, setVoiceEnabled] = useState(true);
  const walkRef = useRef(null);
  const walkControlsRef = useRef(null);
  const watchId = useRef(null);
  const replayTimer = useRef(null);
  const voiceEnabledRef = useRef(true);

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

  useEffect(() => {
    if (!routes || loading || !window.matchMedia(COMPACT_QUERY).matches) return;
    if (mode === "walking") {
      walkControlsRef.current?.scrollIntoView({
        block: "start",
        behavior: "auto",
      });
    } else {
      window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? "auto" : "smooth" });
    }
  }, [routes, loading, mode]);

  const routeLines = useMemo(() => routes ? [routes.fastest, routes.safest] : [], [routes]);
  const walkMetrics = useMemo(() => routeMetrics(routes?.safest?.coordinates), [routes]);
  const extraMinutes = routes ? Math.max(0, routes.safest.minutes - routes.fastest.minutes) : 0;
  const publishWalk = (active) => {
    setWalk({
      mode: active.mode,
      position: active.position,
      demoAlert: active.mode === "demo" ? active.alerts[0] : null,
      progressFraction: active.metrics.totalM
        ? Math.min(1, active.progressM / active.metrics.totalM)
        : 0,
      elapsedMinutes: Math.floor(Math.max(0, active.lastTimestamp - active.startedAt) / 60_000),
      message: active.message,
      messageKind: active.messageKind,
      completed: active.completed,
    });
  };
  const announceWalk = (message, kind = "info", afterSpeech) => {
    const active = walkRef.current;
    if (!active) return;
    active.message = message;
    active.messageKind = kind;
    publishWalk(active);
    if (!voiceEnabledRef.current || !("speechSynthesis" in window)) {
      if (afterSpeech) {
        active.safetyResumeTimer = setTimeout(afterSpeech, 1_800);
      }
      return;
    }
    if (voiceEnabledRef.current && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(message);
      utterance.rate = 0.95;
      if (afterSpeech) {
        let resumed = false;
        const resume = () => {
          if (resumed) return;
          resumed = true;
          clearTimeout(active.safetyResumeTimer);
          active.safetyResumeTimer = null;
          afterSpeech();
        };
        active.safetyResumeTimer = setTimeout(resume, 7_000);
        utterance.onend = resume;
        utterance.onerror = resume;
      }
      window.speechSynthesis.speak(utterance);
    }
  };
  const updateWalkPosition = (point, timestamp, accuracy = 0) => {
    const active = walkRef.current;
    if (!active) return;
    if (accuracy > WALK_LOCATION_ACCURACY_M) {
      if (!active.accuracyWarning) {
        active.accuracyWarning = true;
        announceWalk("GPS accuracy is low. Waiting for a clearer location fix.");
      }
      return;
    }
    active.accuracyWarning = false;
    active.lastTimestamp = timestamp;
    active.position = point;
    const match = projectOntoRoute(point, active.metrics);
    active.progressM = Math.max(
      active.progressM,
      Math.min(active.metrics.totalM, match.progressM),
    );
    const fraction = active.metrics.totalM ? active.progressM / active.metrics.totalM : 0;
    const elapsedMinutes = Math.max(0, (timestamp - active.startedAt) / 60_000);
    let message;
    let messageKind = "info";
    const alertRadius = active.mode === "demo" ? 10 : WALK_ALERT_RADIUS_M;
    for (const alert of active.alerts) {
      const key = `${alert.lat.toFixed(5)},${alert.lon.toFixed(5)}`;
      if (!active.alerted.has(key) && distanceMeters(point, [alert.lat, alert.lon]) <= alertRadius) {
        active.alerted.add(key);
        message = "A community near-miss report is nearby. Use extra caution here.";
        messageKind = "safety";
        if (active.mode === "demo") {
          active.paused = true;
          active.behindSince = null;
        }
        break;
      }
    }
    if (!message && !active.paceAlerted && match.distanceM <= WALK_ALERT_RADIUS_M && fraction >= 0.2) {
      const projectedMinutes = elapsedMinutes / fraction;
      if (projectedMinutes > active.routeMinutes + 3) {
        active.behindSince ??= Date.now();
        if (Date.now() - active.behindSince >= 8_000) {
          active.paceAlerted = true;
          const delay = Math.ceil(projectedMinutes - active.routeMinutes);
          message = active.mode === "demo"
            ? "You're falling behind your planned arrival time. No need to hurry; continue at a comfortable pace."
            : `You're falling behind your planned arrival time by about ${delay} minutes. No need to hurry; continue at a comfortable pace.`;
          messageKind = "pace";
          if (active.mode === "demo") {
            active.behindSince = null;
            active.phase = "pace-warning";
            active.phaseFrom = fraction;
            active.phaseTo = 1;
            active.phaseStarted = performance.now();
            active.phaseDuration = Math.max(
              2_000,
              14_000 * (1 - fraction) / (1 - 0.28) * 4,
            );
          }
        }
      } else {
        active.behindSince = null;
      }
    } else if (match.distanceM > WALK_ALERT_RADIUS_M || fraction < 0.2) {
      active.behindSince = null;
    }
    if (message) {
      const afterSpeech = active.mode === "demo" &&
        (messageKind === "safety" || messageKind === "pace")
        ? active.resumeDemo
        : undefined;
      announceWalk(message, messageKind, afterSpeech);
    }
    else publishWalk(active);
  };
  const stopWalk = () => {
    if (watchId.current !== null && "geolocation" in navigator) {
      navigator.geolocation.clearWatch(watchId.current);
      watchId.current = null;
    }
    clearTimeout(walkRef.current?.safetyResumeTimer);
    clearTimeout(replayTimer.current);
    replayTimer.current = null;
    walkRef.current = null;
    setWalk(null);
    setWalkError("");
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  };
  const startLiveWalk = () => {
    if (!routes?.safest || !walkMetrics.totalM) return;
    if (!("geolocation" in navigator)) {
      setWalkError("This browser does not support location tracking.");
      return;
    }
    setWalkError("");
    const startedAt = Date.now();
    const active = {
      mode: "live",
      startedAt,
      lastTimestamp: startedAt,
      metrics: walkMetrics,
      routeMinutes: routes.safest.minutes,
      alerts: routes.safest.near_miss_alerts || [],
      alerted: new Set(),
      progressM: 0,
      position: null,
      behindSince: null,
      paceAlerted: false,
      message: "Walk started. Location stays on while this screen is open.",
      messageKind: "info",
    };
    walkRef.current = active;
    publishWalk(active);
    announceWalk(active.message);
    watchId.current = navigator.geolocation.watchPosition(
      ({ coords, timestamp }) => updateWalkPosition(
        [coords.latitude, coords.longitude],
        timestamp || Date.now(),
        coords.accuracy,
      ),
      () => announceWalk("Location is unavailable. Check your location permission and signal.", "error"),
      { enableHighAccuracy: true, maximumAge: 2_000, timeout: 15_000 },
    );
  };
  const startDemoWalk = () => {
    if (!routes?.safest || !walkMetrics.totalM) return;
    stopWalk();
    const startedAt = Date.now();
    const startedPerf = performance.now();
    const samplePoint = pointAtFraction(walkMetrics, 0.28);
    const active = {
      mode: "demo",
      startedAt,
      lastTimestamp: startedAt,
      metrics: walkMetrics,
      routeMinutes: routes.safest.minutes,
      alerts: samplePoint ? [{ lat: samplePoint[0], lon: samplePoint[1], reports: 2 }] : [],
      alerted: new Set(),
      progressM: 0,
      position: null,
      behindSince: null,
      paceAlerted: false,
      message: "Walk started. I'll keep you updated about nearby reports and your estimated arrival.",
      messageKind: "info",
      completed: false,
      phase: "approach",
      phaseFrom: 0,
      phaseTo: 0.28,
      phaseStarted: startedPerf,
      phaseDuration: 8_000,
      startedPerf,
      lastFrameAt: 0,
      paused: false,
    };
    active.resumeDemo = () => {
      if (walkRef.current !== active || (!active.paused && active.phase !== "pace-warning")) return;
      active.paused = false;
      active.phase = "exit";
      active.phaseFrom = active.metrics.totalM
        ? Math.min(1, active.progressM / active.metrics.totalM)
        : 0.28;
      active.phaseTo = 1;
      active.phaseStarted = performance.now();
      active.phaseDuration = Math.max(1_500, 14_000 * (1 - active.phaseFrom) / (1 - 0.28));
      active.lastFrameAt = 0;
      replayTimer.current = setTimeout(animate, 0);
    };
    walkRef.current = active;
    publishWalk(active);
    announceWalk(active.message);
    const easeInOut = (value) => value < 0.5
      ? 4 * value ** 3
      : 1 - ((-2 * value + 2) ** 3) / 2;
    const animate = () => {
      replayTimer.current = null;
      if (walkRef.current !== active || active.paused) return;
      const now = performance.now();
      if (now - active.lastFrameAt < 1000 / 30) {
        replayTimer.current = setTimeout(animate, 1000 / 30);
        return;
      }
      active.lastFrameAt = now;
      const phaseProgress = Math.min(1, (now - active.phaseStarted) / active.phaseDuration);
      const easing = active.phase === "approach"
        ? easeInOut(phaseProgress)
        : active.phase === "pace-warning" ? phaseProgress : phaseProgress ** 3;
      const fraction = active.phaseFrom + (active.phaseTo - active.phaseFrom) * easing;
      const point = pointAtFraction(walkMetrics, fraction);
      updateWalkPosition(point, startedAt + (now - startedPerf) * 180);
      if (active.paused) {
        return;
      }
      if (phaseProgress >= 1) {
        if (active.phase === "approach") {
          active.phase = "exit";
          active.phaseFrom = 0.28;
          active.phaseTo = 1;
          active.phaseStarted = now;
          active.phaseDuration = 14_000;
        } else {
          active.completed = true;
          if (!active.paceAlerted) {
            active.message = "Walk complete.";
            active.messageKind = "info";
          }
          publishWalk(active);
          return;
        }
      }
      replayTimer.current = setTimeout(animate, 1000 / 30);
    };
    updateWalkPosition(pointAtFraction(walkMetrics, 0), startedAt);
    replayTimer.current = setTimeout(animate, 0);
  };
  useEffect(() => () => {
    if (watchId.current !== null && "geolocation" in navigator) {
      navigator.geolocation.clearWatch(watchId.current);
    }
    clearTimeout(walkRef.current?.safetyResumeTimer);
    clearTimeout(replayTimer.current);
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  }, []);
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
    stopWalk();
    setRoutes(null);
    setLoading(false);
  };
  const exitDemoMode = () => {
    if (walkRef.current?.mode === "demo") stopWalk();
    setDemoMode(false);
    const url = new URL(window.location.href);
    if (url.searchParams.has("demo")) {
      url.searchParams.delete("demo");
      window.history.replaceState(null, "", url);
    }
  };
  const editPlace = (setter, text) => {
    setter({ label: text, selected: false });
    exitDemoMode();
    resetResults();
    setError("");
  };
  const selectPlace = (setter, place) => {
    setter({ ...place, selected: true });
    exitDemoMode();
    resetResults();
    setError("");
  };
  const changeOption = (apply) => {
    apply();
    exitDemoMode();
    resetResults();
    setError("");
  };
  const usingFallback = routes?.data_sources?.routing_network?.includes("unavailable");

  return (
    <div className="app">
      <header className="topbar">
        <a className="brand" href="/" aria-label="Allons home">
          <span className="brand-mark" aria-hidden="true"><Navigation size={16} fill="currentColor" /></span>
          Allons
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
            <RouteControls routes={routeLines} />
            {walk?.demoAlert && <CircleMarker center={[walk.demoAlert.lat, walk.demoAlert.lon]} radius={9}
              pathOptions={{ color: "#fff", weight: 2, fillColor: "#b8503d", fillOpacity: 0.95 }}>
              <Tooltip direction="top">Simulated report</Tooltip>
            </CircleMarker>}
            {walk?.position && <CircleMarker center={walk.position} radius={8}
              pathOptions={{ color: "#fff", weight: 3, fillColor: "#2866b2", fillOpacity: 1 }}>
              <Tooltip direction="top">Your location</Tooltip>
            </CircleMarker>}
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
            <section className="results" aria-label="Route results">
              <RouteRow kind="safe" title="Safer route" route={routes.safest}
                extra={extraMinutes ? `+${extraMinutes} min` : "no extra time"} />
              <RouteRow kind="fast" title="Fastest route" route={routes.fastest} />
              <p className="results-foot" aria-live="polite">{resultsNote(routes, budget)}</p>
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

          {demoMode && (
            <div className="demo-mode-control">
              <p className="hint">
                Preset Oakville walk loaded.{" "}
                <button type="button" className="text-button" onClick={exitDemoMode}>Exit demo</button>
              </p>
            </div>
          )}

          {routes && mode === "walking" && <section className="walk-controls" ref={walkControlsRef} aria-label="Walk companion">
            {walk ? (
              <div className={`walk-panel ${walk.mode === "demo" ? "walk-panel-demo" : ""}`}>
                <div className="walk-panel-heading">
                  <strong>{walk.mode === "demo" ? "DEMO WALK" : "LIVE WALK"}</strong>
                  <button type="button" className="text-button" onClick={() => {
                    const enabled = !voiceEnabled;
                    voiceEnabledRef.current = enabled;
                    setVoiceEnabled(enabled);
                    if (!enabled) {
                      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
                      walkRef.current?.resumeDemo?.();
                    }
                  }}>{voiceEnabled ? "Mute voice" : "Enable voice"}</button>
                </div>
                {walk.mode === "demo" && (
                  <p className="walk-demo-note">Simulated GPS and accelerated time; nothing is saved.</p>
                )}
                <p className={`walk-message ${walk.messageKind === "safety" ? "walk-message-safety" : ""} ${walk.messageKind === "pace" ? "walk-message-pace" : ""}`}
                  role="status" aria-live="polite">{walk.message}</p>
                <progress className="walk-progress" value={walk.progressFraction} max="1" aria-label="Walk route progress" />
                <div className="walk-progress-label">
                  <span>{Math.round(walk.progressFraction * 100)}% complete</span>
                  {walk.mode !== "demo" && <span>Elapsed: {walk.elapsedMinutes} min</span>}
                </div>
                <button type="button" className="walk-stop" onClick={stopWalk}>
                  {walk.mode === "demo" && walk.completed ? "Close demo" : "End walk"}
                </button>
              </div>
            ) : (
              <div className="walk-launch">
                <p>
                  {routes.safest.near_miss_alerts?.length
                    ? `${routes.safest.near_miss_alerts.length} community-reported near-miss location${routes.safest.near_miss_alerts.length === 1 ? "" : "s"} on this route.`
                    : "No reported near misses detected along this route; report coverage may be incomplete."}
                  {" "}Pace alerts are based on the route estimate and never ask you to hurry.
                </p>
                {walkError && <p className="walk-error" role="alert">{walkError}</p>}
                <div className="walk-launch-actions">
                  <button type="button" className="walk-start" onClick={startLiveWalk}>Start live walk</button>
                  {demoMode && <button type="button" className="walk-demo-button" onClick={startDemoWalk}>Play walk demo</button>}
                </div>
                {demoMode && <span className="walk-demo-note">Demo location and report are simulated; nothing is saved.</span>}
              </div>
            )}
          </section>}

          <form className="planner-form" onSubmit={(event) => event.preventDefault()}>
            <div className="places">
              <PlaceField id="origin" label="From" value={origin.label} selected={origin.selected}
                icon={<span className="start-dot" />} placeholder="Search a place or address"
                onChange={(text) => editPlace(setOrigin, text)} onSelect={(place) => selectPlace(setOrigin, place)} />
              <button type="button" className="icon-button swap-button" aria-label="Swap start and destination"
                onClick={() => { exitDemoMode(); setOrigin(destination); setDestination(origin); resetResults(); }}>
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
                onChange={(event) => { exitDemoMode(); setBudget(Number(event.target.value)); }}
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
          <p className="credits">
            <a href={`${API}/api/planning-report.csv`}>
              Download community safety report for planners (CSV)
            </a>
            {" "}· Community reports are voluntary and self-selected; coverage may be incomplete.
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
