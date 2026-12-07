import type { ReactNode } from "react";
import { Card } from "./ui";

function Step({ n, title, children }: { n: number; title: string; children: ReactNode }) {
  return (
    <li className="flex gap-4">
      <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-[#da291c] text-sm font-semibold text-white">{n}</span>
      <div>
        <h3 className="text-sm font-semibold">{title}</h3>
        <div className="mt-1 space-y-2 text-sm leading-relaxed text-slate-600 dark:text-slate-300">{children}</div>
      </div>
    </li>
  );
}

export default function Methodology() {
  return (
    <div className="grid gap-5 lg:grid-cols-[2fr_1fr]">
      <Card title="How it works">
        <ol className="space-y-6">
          <Step n={1} title="Collect">
            <p>A worker polls the TTC's GTFS-Realtime feeds every 20 seconds: <b>VehiclePositions</b> (GPS of every
              streetcar) and <b>TripUpdates</b> (the TTC's own arrival estimates). Records are validated (bounding box,
              timestamp sanity, duplicates), then stored in PostgreSQL. It runs independently of this website.</p>
          </Step>
          <Step n={2} title="Join to the schedule">
            <p>The static GTFS schedule comes from the City of Toronto Open Data portal. In the TTC's feeds, realtime
              <code> stop_id</code>s don't match the static ones, but <code>(trip_id, stop_sequence)</code> does, so
              that's the join key. Each GPS fix is projected onto the route shape to get distance-along-route.</p>
          </Step>
          <Step n={3} title="Establish ground truth">
            <p>The TTC doesn't publish when vehicles actually arrived, and scheduled times are never treated as actuals.
              Instead, an arrival is the moment the vehicle first comes within 20 m of the stop, interpolated between the
              two GPS fixes that bracket it. Confidence is graded by the gap between those fixes (≤45 s high, ≤90 s
              medium); only high and medium are used for scoring.</p>
          </Step>
          <Step n={4} title="Freeze predictions fairly">
            <p>When the official estimate says a vehicle is 1, 2, 3, 4, 5, 7, 10, 12, 15 or 20 minutes from a stop, the
              system records <i>every</i> method's prediction at that same instant: ML model, official TTC, schedule, and a
              distance ÷ historical-speed baseline. The ML features are stored alongside, so training later uses
              exactly what was knowable at that moment (no leakage, no train/serve skew).</p>
          </Step>
          <Step n={5} title="Train and evaluate">
            <p>Random Forest, HistGradientBoosting and XGBoost are compared on a <b>chronological</b> split (train on the
              past, validate, then test on the most recent days). The winner is chosen on validation MAE only. The test
              set is scored once, with a trip-level bootstrap confidence interval for the improvement over the TTC.</p>
          </Step>
        </ol>
      </Card>
      <div className="space-y-5">
        <Card title="Known limitations">
          <ul className="list-disc space-y-2 pl-4 text-sm text-slate-600 dark:text-slate-300">
            <li>Interpolating between fixes assumes constant speed. A car held at a red light just before a stop can be
              credited a few seconds early.</li>
            <li>Vehicles on diversions (far from the scheduled shape) are kept, but excluded from ground truth.</li>
            <li>Snapshots are triggered by the official estimate, so the comparison is "at the moment the TTC says N
              minutes", which is how riders see it.</li>
            <li>Weather and traffic aren't used: there was no reliable free source available both live and historically.</li>
          </ul>
        </Card>
        <Card title="Data & licence">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Contains information licensed under the Open Government Licence – Toronto. Realtime data from TTC BusTime
            GTFS-RT. Map data © OpenStreetMap contributors. This is an independent project, not affiliated with the TTC.
          </p>
        </Card>
      </div>
    </div>
  );
}
