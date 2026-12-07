import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { readJoinReliabilityOptions } from "@/api/@tanstack/react-query.gen";
import type { Percentiles } from "@/api/types.gen";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { formatRate, formatSeconds, reasonLabel } from "./settings-labels";

const WINDOWS = [7, 30, 90] as const;

export function ReliabilityPanel() {
  const [days, setDays] = useState<(typeof WINDOWS)[number]>(7);
  const report = useQuery(readJoinReliabilityOptions({ query: { days } }));
  const failed = report.data ? Object.entries(report.data.not_admitted) : [];
  return (
    <Panel tag="Joins" title="Join reliability">
      <fieldset className="mb-4 flex flex-wrap items-center gap-2">
        <legend className="sr-only">Window</legend>
        {WINDOWS.map((window) => (
          <Button
            key={window}
            size="sm"
            variant={window === days ? "default" : "outline"}
            aria-pressed={window === days}
            onClick={() => setDays(window)}
          >
            {window} days
          </Button>
        ))}
      </fieldset>
      {report.isPending ? <p className="font-mono text-xs">Counting joins…</p> : null}
      {report.isError ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(report.error).message}
        </p>
      ) : null}
      {report.data ? (
        report.data.attempts === 0 ? (
          <p className="font-bold">No joins were asked for in the last {days} days.</p>
        ) : (
          <div className="space-y-4">
            <div className="flex flex-wrap gap-2 font-mono text-xs font-bold uppercase">
              <span className="label-tag">{formatRate(report.data.admission_rate)}</span>
              <span className="rounded-sm border-2 border-ink bg-paper px-1.5">
                {report.data.admitted} of {report.data.attempts} attempts admitted
              </span>
              {report.data.waiting > 0 ? (
                <span className="rounded-sm border-2 border-ink bg-paper px-1.5">
                  {report.data.waiting} still waiting
                </span>
              ) : null}
              {report.data.withdrawn > 0 ? (
                <span className="rounded-sm border-2 border-ink bg-paper px-1.5">
                  {report.data.withdrawn} withdrawn by you
                </span>
              ) : null}
            </div>
            <Timing label="Join asked to let in" timing={report.data.time_to_admission} />
            <Timing
              label="After the scheduled start (calendar meetings)"
              timing={report.data.lateness_after_scheduled_start}
            />
            {failed.length > 0 ? (
              <div>
                <p className="mb-2 font-bold">Not let in</p>
                <ul className="space-y-1">
                  {failed.map(([reason, count]) => (
                    <li key={reason} className="flex flex-wrap gap-2">
                      <span>{reasonLabel(reason)}</span>
                      <span className="ml-auto font-mono text-sm font-bold">{count}</span>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        )
      ) : null}
    </Panel>
  );
}

function Timing({ label, timing }: { label: string; timing: Percentiles | null }) {
  if (timing === null) {
    return null;
  }
  return (
    <p>
      <span className="font-bold">{label}:</span> usually {formatSeconds(timing.p50_seconds)},
      slowest joins {formatSeconds(timing.p95_seconds)} (p95 of {timing.count}).
    </p>
  );
}
