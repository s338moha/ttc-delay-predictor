import L from "leaflet";
import { useEffect, useMemo } from "react";
import { CircleMarker, MapContainer, Marker, Polyline, TileLayer, Tooltip, useMap } from "react-leaflet";
import type { Shape, Stop, Vehicle } from "../api";

const DIR_COLORS = ["#da291c", "#2563eb"];

function vehicleIcon(v: Vehicle) {
  const color = v.on_route ? DIR_COLORS[v.direction_id ?? 0] : "#94a3b8";
  const rot = v.bearing ?? 0;
  const html = `
    <div class="vehicle-icon" style="transform: rotate(${rot}deg); width:26px; height:26px;">
      <svg viewBox="0 0 26 26" width="26" height="26">
        <circle cx="13" cy="13" r="9" fill="${color}" stroke="white" stroke-width="2.5"/>
        <path d="M13 1 L17.5 7 H8.5 Z" fill="${color}" stroke="white" stroke-width="1.5"/>
      </svg>
    </div>`;
  return L.divIcon({ html, className: "", iconSize: [26, 26], iconAnchor: [13, 13] });
}

function FitBounds({ shapes }: { shapes: Shape[] }) {
  const map = useMap();
  useEffect(() => {
    const pts = shapes.flatMap((s) => s.points);
    if (pts.length) map.fitBounds(L.latLngBounds(pts), { padding: [24, 24] });
  }, [shapes, map]);
  return null;
}

function PanTo({ stop }: { stop: Stop | undefined }) {
  const map = useMap();
  useEffect(() => {
    if (stop) map.panTo([stop.lat, stop.lon], { animate: true });
  }, [stop, map]);
  return null;
}

export default function RouteMap({ shapes, stops, vehicles, selectedStop, direction, onSelectStop }: {
  shapes: Shape[]; stops: Stop[]; vehicles: Vehicle[]; selectedStop: string | null; direction: number;
  onSelectStop: (id: string) => void;
}) {
  const dirStops = useMemo(() => stops.filter((s) => s.direction_id === direction), [stops, direction]);
  const sel = stops.find((s) => s.stop_id === selectedStop);
  return (
    <MapContainer center={[43.648, -79.39]} zoom={13} scrollWheelZoom className="h-full w-full rounded-2xl" zoomControl>
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
      />
      <FitBounds shapes={shapes} />
      <PanTo stop={sel} />
      {shapes.map((s) => (
        <Polyline
          key={s.shape_id}
          positions={s.points}
          pathOptions={{ color: DIR_COLORS[s.direction_id] ?? "#da291c", weight: s.direction_id === direction ? 5 : 3,
                         opacity: s.direction_id === direction ? 0.85 : 0.35 }}
        />
      ))}
      {dirStops.map((s) => {
        const active = s.stop_id === selectedStop;
        return (
          <CircleMarker
            key={`${s.direction_id}-${s.stop_id}`}
            center={[s.lat, s.lon]}
            radius={active ? 8 : 4.5}
            pathOptions={{ color: active ? "#111827" : "#ffffff", weight: active ? 3 : 1.5,
                           fillColor: active ? "#facc15" : DIR_COLORS[direction], fillOpacity: 1 }}
            eventHandlers={{ click: () => onSelectStop(s.stop_id) }}
          >
            <Tooltip direction="top" offset={[0, -6]}>{s.name}</Tooltip>
          </CircleMarker>
        );
      })}
      {vehicles.map((v) => (
        <Marker key={v.vehicle_id} position={[v.lat, v.lon]} icon={vehicleIcon(v)} zIndexOffset={1000}>
          <Tooltip direction="top" offset={[0, -12]}>
            <div className="text-xs">
              <div className="font-semibold">Vehicle {v.vehicle_id}</div>
              <div>{v.headsign ?? "—"}</div>
              <div>{v.speed_kmh != null ? `${v.speed_kmh} km/h` : "speed n/a"} · fix {Math.round(v.age_s)} s ago</div>
              {!v.on_route && <div className="text-amber-600">Off the scheduled shape (diversion?)</div>}
            </div>
          </Tooltip>
        </Marker>
      ))}
    </MapContainer>
  );
}
