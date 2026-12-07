import { useQuery } from "@tanstack/react-query";
import { readUsageOptions } from "@/api/@tanstack/react-query.gen";
import type { UsageItemView } from "@/api/types.gen";
import { Panel } from "@/components/panels";
import { asApiError } from "@/lib/api-error";
import { dayLabel, USAGE } from "./settings-labels";

export function UsagePanel() {
  const usage = useQuery(readUsageOptions());
  return (
    <Panel tag="Today" title="Today's usage">
      {usage.isPending ? <p className="font-mono text-xs">Counting today…</p> : null}
      {usage.isError ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(usage.error).message}
        </p>
      ) : null}
      {usage.data ? (
        usage.data.limited ? (
          <>
            <p className="mb-4 max-w-prose">
              Spent since midnight UTC against each daily allowance ({dayLabel(usage.data.day)}).
            </p>
            <ul className="space-y-3">
              {usage.data.items.map((item) => (
                <UsageRow key={item.kind} item={item} />
              ))}
            </ul>
          </>
        ) : (
          <p className="max-w-prose">
            Admin accounts are not metered, so nothing counts against a daily allowance.
          </p>
        )
      ) : null}
    </Panel>
  );
}

function UsageRow({ item }: { item: UsageItemView }) {
  const percent = item.limit > 0 ? Math.min(100, (item.used / item.limit) * 100) : 0;
  const full = item.used >= item.limit;
  return (
    <li>
      <div className="flex flex-wrap items-baseline gap-2">
        <p className="font-bold">{USAGE[item.kind]}</p>
        <p className="ml-auto font-mono text-sm font-bold">
          {item.used} of {item.limit}
        </p>
      </div>
      <div
        role="progressbar"
        aria-label={USAGE[item.kind]}
        aria-valuemin={0}
        aria-valuemax={item.limit}
        aria-valuenow={Math.min(item.used, item.limit)}
        className="mt-1 h-3 overflow-hidden rounded-sm border-2 border-ink bg-paper"
      >
        <div className={`h-full ${full ? "bg-red" : "bg-lime"}`} style={{ width: `${percent}%` }} />
      </div>
    </li>
  );
}
