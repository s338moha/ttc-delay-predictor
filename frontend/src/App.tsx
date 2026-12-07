import { useEffect, useMemo, useState } from "react";
import { api, type Stop } from "./api";
import AccuracyView from "./components/AccuracyView";
import ArrivalBoard from "./components/ArrivalBoard";
import Methodology from "./components/Methodology";
import PipelineView from "./components/PipelineView";
import RouteMap from "./components/RouteMap";
import { Card, ErrorLine } from "./components/ui";
import { fmtTime, usePoll } from "./lib";

const ROUTE = "504";
const TABS = ["Live", "Accuracy", "Data pipeline", "How it works"] as const;
type Tab = (typeof TABS)[number];

function readHash(): { tab: Tab; stop: string | null } {
  const p = new URLSearchParams(window.location.hash.slice(1));
  const tab = (TABS as readonly string[]).includes(p.get("tab") ?? "") ? (p.get("tab") as Tab) : "Live";
  return { tab, stop: p.get("stop") };
}

function HealthDot() {
  const { data } = usePoll(() => api.health(), [], 20_000);
  const ok = data?.status === "ok";
  return (
    <div className="flex items-center gap-2 text-xs text-slate-300">
      <span className="relative flex h-2.5 w-2.5">
        {ok && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />}
        <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${ok ? "bg-emerald-400" : "bg-amber-400"}`} />
      </span>
      {data ? (ok ? `Live · updated ${fmtTime(data.last_poll_at)}` : "Ingestion delayed") : "Connecting…"}
    </div>
  );
}

function StopPicker({ stops, direction, setDirection, value, onChange }: {
  stops: Stop[]; direction: number; setDirection: (d: number) => void; value: string | null; onChange: (id: string) => void;
}) {
  const heads = useMemo(() => {
    const h: Record<number, string> = {};
    for (const s of stops) if (s.headsign && h[s.direction_id] == null) h[s.direction_id] = s.headsign;
    return h;
  }, [stops]);
  const list = stops.filter((s) => s.direction_id === direction);
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-1 rounded-xl bg-slate-100 p-1 dark:bg-slate-800">
        {[0, 1].map((d) => (
          <button key={d} onClick={() => setDirection(d)}
                  className={`truncate rounded-lg px-3 py-1.5 text-sm font-medium transition ${direction === d
                    ? "bg-white shadow-sm dark:bg-slate-950" : "text-slate-500 hover:text-slate-800 dark:hover:text-slate-200"}`}>
            {(heads[d] ?? (d ? "Westbound" : "Eastbound")).replace(/ - 504.*towards/, " → ")}
          </button>
        ))}
      </div>
      <select value={value ?? ""} onChange={(e) => onChange(e.target.value)}
              className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-900">
        <option value="" disabled>Choose a stop…</option>
        {list.map((s) => <option key={s.stop_id} value={s.stop_id}>{s.name}{s.stop_code ? ` (#${s.stop_code})` : ""}</option>)}
      </select>
    </div>
  );
}

function LiveView({ stopId, setStopId }: { stopId: string | null; setStopId: (s: string) => void }) {
  const stops = usePoll(() => api.stops(ROUTE), []);
  const shapes = usePoll(() => api.shape(ROUTE), []);
  const vehicles = usePoll(() => api.vehicles(ROUTE), [], 15_000);
  const arrivals = usePoll(() => (stopId ? api.arrivals(stopId, ROUTE) : Promise.resolve(null)), [stopId], 15_000);
  const model = usePoll(() => api.model(), [], 120_000);
  const [direction, setDirection] = useState(0);

  useEffect(() => {
    const s = stops.data?.find((x) => x.stop_id === stopId);
    if (s) setDirection(s.direction_id);
  }, [stopId, stops.data]);
  useEffect(() => {  // sensible default: King St W at Spadina, else the middle stop
    if (!stopId && stops.data?.length) {
      const pick = stops.data.find((s) => s.direction_id === 0 && /Spadina/i.test(s.name))
        ?? stops.data[Math.floor(stops.data.length / 4)];
      setStopId(pick.stop_id);
    }
  }, [stops.data, stopId, setStopId]);

  const v = vehicles.data ?? [];
  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
      <div className="h-[420px] overflow-hidden rounded-2xl border border-slate-200 shadow-sm lg:h-[640px] dark:border-slate-800">
        <RouteMap shapes={shapes.data ?? []} stops={stops.data ?? []} vehicles={v} selectedStop={stopId}
                  direction={direction} onSelectStop={setStopId} />
      </div>
      <div className="space-y-5">
        <Card title="Stop" subtitle={`${v.length} streetcars reporting · ${v.filter((x) => !x.on_route).length} off-shape`}>
          <StopPicker stops={stops.data ?? []} direction={direction} setDirection={setDirection} value={stopId} onChange={setStopId} />
          <ErrorLine error={stops.error} />
        </Card>
        <Card title={arrivals.data?.stop?.name ?? "Arrivals"}
              subtitle={arrivals.data ? `Updated ${fmtTime(arrivals.data.generated_at)}${arrivals.data.model_version ? ` · model ${arrivals.data.model_version}` : ""}` : undefined}>
          <ArrivalBoard data={arrivals.data} hasModel={!!model.data?.loaded} />
          <ErrorLine error={arrivals.error} />
        </Card>
      </div>
    </div>
  );
}

export default function App() {
  const initial = readHash();
  const [tab, setTab] = useState<Tab>(initial.tab);
  const [stopId, setStopId] = useState<string | null>(initial.stop);

  useEffect(() => {
    const p = new URLSearchParams();
    p.set("tab", tab);
    if (stopId) p.set("stop", stopId);
    window.history.replaceState(null, "", `#${p.toString()}`);
  }, [tab, stopId]);

  return (
    <div className="min-h-screen">
      <header className="bg-slate-900 text-white dark:bg-black">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-4 py-4 sm:px-6">
          <div className="flex items-center gap-3">
            <span className="rounded-lg bg-[#da291c] px-2.5 py-1 text-lg font-bold tracking-tight">504</span>
            <div>
              <h1 className="text-lg font-semibold leading-tight tracking-tight">TTC Delay Predictor</h1>
              <p className="text-xs text-slate-400">King streetcar · ML arrival predictions vs official TTC estimates</p>
            </div>
          </div>
          <HealthDot />
        </div>
        <nav className="mx-auto flex max-w-7xl gap-1 overflow-x-auto px-4 sm:px-6">
          {TABS.map((t) => (
            <button key={t} onClick={() => setTab(t)}
                    className={`whitespace-nowrap border-b-2 px-3 py-2.5 text-sm font-medium transition ${tab === t
                      ? "border-[#da291c] text-white" : "border-transparent text-slate-400 hover:text-slate-200"}`}>
              {t}
            </button>
          ))}
        </nav>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {tab === "Live" && <LiveView stopId={stopId} setStopId={setStopId} />}
        {tab === "Accuracy" && <AccuracyView routeId={ROUTE} />}
        {tab === "Data pipeline" && <PipelineView />}
        {tab === "How it works" && <Methodology />}
      </main>
      <footer className="mx-auto max-w-7xl px-4 pb-8 text-xs text-slate-500 sm:px-6">
        Contains information licensed under the Open Government Licence – Toronto. Not affiliated with the TTC.
      </footer>
    </div>
  );
}
