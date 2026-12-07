import { useEffect, useRef, useState } from "react";

/** Fetch on mount and every `intervalMs` (0 = once). Keeps the last good data on transient errors. */
export function usePoll<T>(fn: () => Promise<T>, deps: unknown[], intervalMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    let alive = true;
    setLoading(true);
    const run = () =>
      fnRef.current()
        .then((d) => alive && (setData(d), setError(null)))
        .catch((e: Error) => alive && setError(e.message))
        .finally(() => alive && setLoading(false));
    run();
    const id = intervalMs ? window.setInterval(run, intervalMs) : undefined;
    return () => {
      alive = false;
      if (id) window.clearInterval(id);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, error, loading };
}

const TZ = "America/Toronto";
const timeFmt = new Intl.DateTimeFormat("en-CA", { timeZone: TZ, hour: "numeric", minute: "2-digit" });
const dateTimeFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: TZ, month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
});

export const fmtTime = (iso: string | null | undefined) => (iso ? timeFmt.format(new Date(iso)) : "—");
export const fmtDateTime = (iso: string | null | undefined) => (iso ? dateTimeFmt.format(new Date(iso)) : "—");
export const fmtNum = (n: number | null | undefined, digits = 0) =>
  n == null || Number.isNaN(n) ? "—" : n.toLocaleString("en-CA", { maximumFractionDigits: digits, minimumFractionDigits: digits });
export const fmtSecs = (s: number | null | undefined) => {
  if (s == null || Number.isNaN(s)) return "—";
  const a = Math.abs(s);
  return a < 90 ? `${Math.round(s)} s` : `${(s / 60).toFixed(1)} min`;
};
export const fmtMinutes = (m: number) => (m < 0.5 ? "Due" : `${Math.round(m)} min`);

/** One colour per prediction method, used everywhere (cards, board, charts). */
export const METHODS: Record<string, { label: string; short: string; color: string }> = {
  ml: { label: "ML model", short: "ML", color: "#4f46e5" },
  official_ttc: { label: "Official TTC", short: "TTC", color: "#da291c" },
  historical_speed_eta: { label: "Distance ÷ historical speed", short: "Speed", color: "#d97706" },
  scheduled: { label: "Schedule", short: "Sched", color: "#64748b" },
};
export const METHOD_ORDER = ["ml", "official_ttc", "historical_speed_eta", "scheduled"];
