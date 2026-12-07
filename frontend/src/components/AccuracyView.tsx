import { useState } from "react";
import {
  Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api, type HorizonEval } from "../api";
import { fmtDateTime, fmtNum, fmtSecs, METHOD_ORDER, METHODS, usePoll } from "../lib";
import { Card, Empty, ErrorLine, Notice, Stat } from "./ui";

const MIN_N_FOR_CLAIMS = 300;

function horizonRows(rows: HorizonEval[]) {
  return rows.map((h) => {
    const r: Record<string, number | string | null> = { horizon: `${h.horizon_min} min`, n: h.n };
    for (const m of METHOD_ORDER) r[m] = h.methods[m]?.mae_s ?? null;
    return r;
  });
}

function MetricsTable({ rows }: { rows: HorizonEval[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="tabular w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-slate-500 dark:text-slate-400">
            <th className="py-2 pr-3 font-medium">Horizon</th>
            <th className="py-2 pr-3 font-medium">Method</th>
            <th className="py-2 pr-3 text-right font-medium">n</th>
            <th className="py-2 pr-3 text-right font-medium">MAE</th>
            <th className="py-2 pr-3 text-right font-medium">RMSE</th>
            <th className="py-2 pr-3 text-right font-medium">Bias</th>
            <th className="py-2 text-right font-medium">Within 1 min</th>
          </tr>
        </thead>
        <tbody>
          {rows.flatMap((h) =>
            METHOD_ORDER.filter((m) => h.methods[m]).map((m, i) => {
              const x = h.methods[m];
              return (
                <tr key={`${h.horizon_min}-${m}`} className={i === 0 ? "border-t border-slate-100 dark:border-slate-800" : ""}>
                  <td className="py-1.5 pr-3 text-slate-500">{i === 0 ? `${h.horizon_min} min` : ""}</td>
                  <td className="py-1.5 pr-3">
                    <span className="mr-2 inline-block h-2 w-2 rounded-full" style={{ background: METHODS[m].color }} />
                    {METHODS[m].label}
                  </td>
                  <td className="py-1.5 pr-3 text-right">{fmtNum(x.n)}</td>
                  <td className="py-1.5 pr-3 text-right font-medium">{fmtSecs(x.mae_s)}</td>
                  <td className="py-1.5 pr-3 text-right">{fmtSecs(x.rmse_s)}</td>
                  <td className="py-1.5 pr-3 text-right">{x.bias_s != null ? `${x.bias_s > 0 ? "+" : ""}${fmtSecs(x.bias_s)}` : "—"}</td>
                  <td className="py-1.5 text-right">{fmtNum(x.within_60s_pct, 0)}%</td>
                </tr>
              );
            }),
          )}
        </tbody>
      </table>
    </div>
  );
}

export default function AccuracyView({ routeId }: { routeId: string }) {
  const [days, setDays] = useState(30);
  const ev = usePoll(() => api.evaluation(routeId, days), [routeId, days], 60_000);
  const model = usePoll(() => api.model(), [], 60_000);
  const e = ev.data;
  const report = model.data?.report;
  const s = report?.summary;
  const five = e?.all_methods.find((h) => h.horizon_min === 5);
  const fiveMl = e?.with_ml.find((h) => h.horizon_min === 5);
  const enough = (e?.n_labelled ?? 0) >= MIN_N_FOR_CLAIMS;
  const hourly = (e?.by_hour ?? []).map((h) => {
    const r: Record<string, number | string | null> = { hour: `${h.hour}:00` };
    for (const m of METHOD_ORDER) r[m] = h.methods[m]?.mae_s ?? null;
    return r;
  });

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-3xl text-sm text-slate-600 dark:text-slate-300">
          Every method's prediction is frozen at the same instant — when the official TTC estimate says the vehicle is
          N minutes away — and later scored against the arrival time inferred from GPS. Lower error is better.
        </p>
        <label className="flex items-center gap-2 text-sm">
          Window
          <select value={days} onChange={(ev) => setDays(Number(ev.target.value))}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-1 dark:border-slate-700 dark:bg-slate-900">
            {[1, 7, 30, 90, 365].map((d) => <option key={d} value={d}>{d === 1 ? "24 hours" : `${d} days`}</option>)}
          </select>
        </label>
      </div>

      {!enough && (
        <Notice tone="warn">
          <b>Not enough data for conclusions yet.</b> {fmtNum(e?.n_labelled ?? 0)} labelled predictions so far (need at
          least {MIN_N_FOR_CLAIMS} for these numbers to mean much, and several weeks of service days for a robust claim).
          Figures below are live but preliminary.
        </Notice>
      )}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {METHOD_ORDER.map((m) => {
          const src = m === "ml" ? fiveMl : five;
          const x = src?.methods[m];
          return (
            <Stat key={m} label={`${METHODS[m].label} · MAE @ 5 min`} accent={METHODS[m].color}
                  value={x ? fmtSecs(x.mae_s) : "—"}
                  hint={x ? `n = ${fmtNum(x.n)} · ${fmtNum(x.within_60s_pct)}% within 1 min` : m === "ml" ? "no live ML predictions yet" : "no data yet"} />
          );
        })}
      </div>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card title="Mean absolute error by prediction horizon" subtitle="All labelled snapshots (ML: only snapshots where a live model prediction existed)">
          {e && e.all_methods.length ? (
            <ResponsiveContainer width="100%" height={280}>
              <BarChart data={horizonRows(e.all_methods.map((h) => ({
                ...h, methods: { ...h.methods, ml: e.with_ml.find((w) => w.horizon_min === h.horizon_min)?.methods.ml ?? h.methods.ml },
              })))}>
                <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                <XAxis dataKey="horizon" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} unit=" s" />
                <Tooltip formatter={(v: number) => fmtSecs(v)} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                {METHOD_ORDER.map((m) => (
                  <Bar key={m} dataKey={m} name={METHODS[m].label} fill={METHODS[m].color} radius={[4, 4, 0, 0]} />
                ))}
              </BarChart>
            </ResponsiveContainer>
          ) : <Empty>Waiting for the first trips to finish and be scored…</Empty>}
          <ErrorLine error={ev.error} />
        </Card>

        <Card title="Error by time of day" subtitle="MAE across all horizons, Toronto local time">
          {hourly.length ? (
            <ResponsiveContainer width="100%" height={280}>
              <LineChart data={hourly}>
                <CartesianGrid strokeDasharray="3 3" stroke="#94a3b833" vertical={false} />
                <XAxis dataKey="hour" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} unit=" s" />
                <Tooltip formatter={(v: number) => fmtSecs(v)} />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                {METHOD_ORDER.map((m) => (
                  <Line key={m} dataKey={m} name={METHODS[m].label} stroke={METHODS[m].color} strokeWidth={2} dot={hourly.length < 4} connectNulls />
                ))}
              </LineChart>
            </ResponsiveContainer>
          ) : <Empty>No scored predictions yet.</Empty>}
        </Card>
      </div>

      <Card title="Offline evaluation of the current model" subtitle="Chronological train / validation / test split; the test set is never seen during training or model selection">
        {s ? (
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <Stat label="Selected model" value={<span className="text-lg">{s.selected_model.replace(/_/g, " ")}</span>} hint={s.model_version} />
              <Stat label="Test MAE — ML vs TTC" value={`${fmtSecs(s.test_mae_s.ml)} vs ${fmtSecs(s.test_mae_s.official_ttc)}`}
                    hint={`${fmtNum(s.rows.test)} test rows · ${s.service_days.test} service days`} />
              <Stat label="Improvement vs TTC" accent={s.improvement_vs_official_pct > 0 ? "#16a34a" : "#dc2626"}
                    value={`${s.improvement_vs_official_pct > 0 ? "" : "−"}${fmtNum(Math.abs(s.improvement_vs_official_pct), 1)}%`}
                    hint={`95% CI ${fmtNum(s.improvement_vs_official_pct_ci95[0], 1)}% to ${fmtNum(s.improvement_vs_official_pct_ci95[1], 1)}% (trip-level bootstrap)`} />
              <Stat label="80% interval coverage" value={`${fmtNum(s.interval_coverage_80 * 100, 0)}%`}
                    hint={s.intervals_published ? "calibrated → ranges shown live" : "not calibrated → ranges hidden"} />
            </div>
            <Notice tone={s.claim_supported ? "ok" : "warn"}>
              {s.claim_supported
                ? <>Statistically supported: the model beats the official TTC estimate on held-out data from {s.date_range[0]} to {s.date_range[1]}, and the 95% confidence interval excludes zero.</>
                : <>Not yet a supported claim: either the confidence interval includes zero or the test set covers fewer than 3 service days. Keep collecting data and retrain.</>}
            </Notice>
            {report?.feature_importance?.length ? (
              <div>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">Permutation importance (MAE increase when shuffled)</h3>
                <ResponsiveContainer width="100%" height={Math.max(160, report.feature_importance.length * 22)}>
                  <BarChart data={report.feature_importance} layout="vertical" margin={{ left: 40 }}>
                    <XAxis type="number" tick={{ fontSize: 11 }} unit=" s" />
                    <YAxis type="category" dataKey="feature" width={150} tick={{ fontSize: 11 }} />
                    <Tooltip formatter={(v: number) => fmtSecs(v)} />
                    <Bar dataKey="mae_increase_s" fill={METHODS.ml.color} radius={[0, 4, 4, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : null}
            <p className="text-xs text-slate-500">Trained {fmtDateTime(model.data?.metadata?.trained_at)}.</p>
          </div>
        ) : (
          <Empty>
            No model trained yet. After a few days of collection run <code className="rounded bg-slate-100 px-1 dark:bg-slate-800">python -m app.cli train</code>.
          </Empty>
        )}
      </Card>

      {e && e.all_methods.length > 0 && (
        <Card title="Detailed metrics" subtitle={`Last ${days} day(s) · ${fmtNum(e.n_labelled)} labelled snapshots${e.model_versions.length ? ` · model versions: ${e.model_versions.join(", ")}` : ""}`}>
          <MetricsTable rows={e.all_methods.map((h) => ({
            ...h, methods: { ...h.methods, ml: e.with_ml.find((w) => w.horizon_min === h.horizon_min)?.methods.ml ?? h.methods.ml },
          }))} />
          <p className="mt-3 text-xs text-slate-500">
            Bias = mean(predicted − actual); positive means the method predicts arrivals later than they happen.
          </p>
        </Card>
      )}
    </div>
  );
}
