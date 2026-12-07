import type { Arrival, Eta, StopArrivals } from "../api";
import { fmtMinutes, fmtTime, METHODS } from "../lib";
import { Empty } from "./ui";

function EtaCell({ eta, method, primary = false }: { eta: Eta | null; method: string; primary?: boolean }) {
  const m = METHODS[method];
  if (!eta) {
    return <div className="text-sm text-slate-400 dark:text-slate-600">—</div>;
  }
  const range =
    eta.lower && eta.upper
      ? `${Math.max(0, Math.round((new Date(eta.lower).getTime() - Date.now()) / 60000))}–${Math.round(
          (new Date(eta.upper).getTime() - Date.now()) / 60000,
        )} min`
      : null;
  return (
    <div>
      <div className={`tabular font-semibold ${primary ? "text-xl" : "text-base"}`} style={{ color: m.color }}>
        {fmtMinutes(eta.minutes)}
      </div>
      <div className="tabular text-xs text-slate-500 dark:text-slate-400">
        {fmtTime(eta.arrival)}
        {range && <span className="ml-1">({range})</span>}
      </div>
    </div>
  );
}

function Row({ a }: { a: Arrival }) {
  const late = a.scheduled ? a.official.minutes - a.scheduled.minutes : null;
  return (
    <li className="grid grid-cols-[1fr_repeat(3,minmax(0,92px))] items-center gap-3 px-1 py-3">
      <div className="min-w-0">
        <div className="truncate text-sm font-medium">{a.headsign?.replace(/^(East|West) - /, "") ?? "504 King"}</div>
        <div className="mt-0.5 flex flex-wrap gap-x-2 text-xs text-slate-500 dark:text-slate-400">
          {a.vehicle_id && <span>Car {a.vehicle_id}</span>}
          {a.stops_away != null && <span>{a.stops_away} stops away</span>}
          {a.dist_remaining_m != null && <span>{(a.dist_remaining_m / 1000).toFixed(1)} km</span>}
          {late != null && Math.abs(late) >= 1 && (
            <span className={late > 0 ? "text-amber-600 dark:text-amber-400" : "text-emerald-600 dark:text-emerald-400"}>
              {late > 0 ? `${Math.round(late)} min behind schedule` : `${Math.round(-late)} min ahead`}
            </span>
          )}
        </div>
      </div>
      <EtaCell eta={a.ml} method="ml" primary />
      <EtaCell eta={a.official} method="official_ttc" />
      <EtaCell eta={a.scheduled} method="scheduled" />
    </li>
  );
}

export default function ArrivalBoard({ data, hasModel }: { data: StopArrivals | null; hasModel: boolean }) {
  if (!data) return <Empty>Pick a stop on the map or in the list.</Empty>;
  return (
    <div>
      <div className="grid grid-cols-[1fr_repeat(3,minmax(0,92px))] gap-3 border-b border-slate-100 px-1 pb-2 text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:border-slate-800 dark:text-slate-400">
        <span>Next vehicles</span>
        <span style={{ color: METHODS.ml.color }}>ML model</span>
        <span style={{ color: METHODS.official_ttc.color }}>TTC</span>
        <span>Schedule</span>
      </div>
      {data.arrivals.length === 0 ? (
        <Empty>No vehicles currently predicted for this stop.</Empty>
      ) : (
        <ul className="divide-y divide-slate-100 dark:divide-slate-800">
          {data.arrivals.map((a) => (
            <Row key={a.trip_id} a={a} />
          ))}
        </ul>
      )}
      {!hasModel && (
        <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
          The ML column fills in once a model has been trained on collected data (see Accuracy).
        </p>
      )}
    </div>
  );
}
