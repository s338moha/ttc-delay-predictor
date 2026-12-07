import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { fmtDateTime, fmtNum, fmtTime, usePoll } from "../lib";
import { Card, Empty, ErrorLine, Stat } from "./ui";

export default function PipelineView() {
  const { data: c, error } = usePoll(() => api.collection(), [], 30_000);
  const hourly = (c?.hourly_positions ?? []).map((h) => ({ hour: fmtTime(h.hour), count: h.count }));
  const conf = c?.actual_arrivals_by_confidence ?? {};
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="GPS positions stored" value={fmtNum(c?.positions_total)} hint={`${fmtNum(c?.positions_24h)} in the last 24 h`} />
        <Stat label="Inferred actual arrivals" value={fmtNum(c?.actual_arrivals)}
              hint={`high ${fmtNum(conf.high ?? 0)} · medium ${fmtNum(conf.medium ?? 0)} · low ${fmtNum(conf.low ?? 0)}`} />
        <Stat label="Prediction snapshots" value={fmtNum(c?.snapshots_total)} hint={`${fmtNum(c?.snapshots_labelled)} scored against actuals`} />
        <Stat label="Polls (24 h)" value={fmtNum(c?.polls_24h)}
              hint={`${fmtNum(c?.poll_errors_24h)} with errors · collecting since ${fmtDateTime(c?.first_observation)}`} />
      </div>

      <Card title="Positions ingested per hour" subtitle="Last 48 hours, Toronto time">
        {hourly.length ? (
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={hourly}>
              <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
              <XAxis dataKey="hour" tick={{ fontSize: 11 }} interval="preserveStartEnd" />
              <YAxis tick={{ fontSize: 11 }} />
              <Tooltip />
              <Bar dataKey="count" name="positions" fill="#da291c" radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        ) : <Empty>No data yet.</Empty>}
        <ErrorLine error={error} />
      </Card>

      <Card title="Recent ingestion runs" subtitle="Every poll is logged with counts and any rejected records">
        <div className="overflow-x-auto">
          <table className="tabular w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-slate-500 dark:text-slate-400">
                <th className="py-2 pr-3 font-medium">Time</th><th className="py-2 pr-3 font-medium">Status</th>
                <th className="py-2 pr-3 text-right font-medium">Vehicles</th><th className="py-2 pr-3 text-right font-medium">New fixes</th>
                <th className="py-2 pr-3 text-right font-medium">ETAs</th><th className="py-2 pr-3 text-right font-medium">Snapshots</th>
                <th className="py-2 pr-3 text-right font-medium">Rejected</th><th className="py-2 font-medium">Detail</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
              {(c?.recent_runs ?? []).map((r) => (
                <tr key={r.started_at}>
                  <td className="py-1.5 pr-3">{fmtTime(r.started_at)}</td>
                  <td className="py-1.5 pr-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${r.status === "ok"
                      ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                      : "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300"}`}>{r.status}</span>
                  </td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(r.n_vehicles)}</td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(r.n_new_positions)}</td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(r.n_etas)}</td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(r.n_snapshots)}</td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(r.n_rejected)}</td>
                  <td className="max-w-xs truncate py-1.5 text-xs text-slate-500" title={r.detail ?? ""}>{r.detail ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
