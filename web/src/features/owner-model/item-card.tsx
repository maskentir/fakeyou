import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import {
  forgetOwnerModelItemMutation,
  ownerModelItemHistoryOptions,
  ownerModelItemHistoryQueryKey,
  readOwnerModelQueryKey,
  retireOwnerModelItemMutation,
  reviseOwnerModelItemMutation,
} from "@/api/@tanstack/react-query.gen";
import type { OwnerModelRevisionView } from "@/api/types.gen";
import { saidAt } from "@/components/evidence";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { ItemForm } from "./item-form";
import { CONFIDENCE, DISCLOSURE, SOURCES, STATUS } from "./owner-model-labels";

type Mode = "view" | "edit" | "retire" | "forget";

const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function ItemCard({
  item,
  twinId,
  onRemoved,
}: {
  item: OwnerModelRevisionView;
  twinId: string;
  onRemoved: () => void;
}) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<Mode>("view");
  const [history, setHistory] = useState(false);
  const opener = useRef<Record<Mode, HTMLButtonElement | null>>({
    view: null,
    edit: null,
    retire: null,
    forget: null,
  });
  const path = { twin_id: twinId, item_id: item.item_id };
  const refreshAll = () => {
    void queryClient.invalidateQueries({
      queryKey: readOwnerModelQueryKey({ path: { twin_id: twinId } }),
    });
    void queryClient.invalidateQueries({ queryKey: ownerModelItemHistoryQueryKey({ path }) });
  };
  const revise = useMutation({
    ...reviseOwnerModelItemMutation(),
    onSuccess: () => setMode("view"),
    onSettled: refreshAll,
  });
  const retire = useMutation({
    ...retireOwnerModelItemMutation(),
    onSuccess: onRemoved,
    onSettled: refreshAll,
  });
  const forget = useMutation({
    ...forgetOwnerModelItemMutation(),
    onSuccess: onRemoved,
    onSettled: refreshAll,
  });
  const failed = retire.error ?? forget.error;
  const open = (next: Mode) => {
    revise.reset();
    retire.reset();
    forget.reset();
    setMode(next);
  };
  const back = () => {
    const from = mode;
    open("view");
    requestAnimationFrame(() => opener.current[from]?.focus());
  };
  return (
    <article className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 font-mono text-xs font-bold uppercase">
        <span className="label-tag">{item.topic}</span>
        <span className="rounded-sm border-2 border-ink bg-paper px-1.5">
          {CONFIDENCE[item.confidence]}
        </span>
        <span
          className={`rounded-sm border-2 border-ink px-1.5 ${item.disclosure === "owner_only" ? "bg-ink text-lime" : "bg-lime"}`}
        >
          {DISCLOSURE[item.disclosure]}
        </span>
      </div>
      {mode === "edit" ? (
        <ItemForm
          idPrefix={`revise-${item.item_id}`}
          item={item}
          submitLabel="Save the change"
          pending={revise.isPending}
          error={revise.error ? asApiError(revise.error).message : undefined}
          onSubmit={(body) => revise.mutate({ path, body })}
          onCancel={back}
        />
      ) : (
        <>
          <p className="text-lg font-bold">{item.statement}</p>
          {item.reason && item.source !== "debrief" ? (
            <p className="text-sm">Because {item.reason}</p>
          ) : null}
          <p className="font-mono text-xs text-muted-foreground">
            {SOURCES[item.source]} · revision {item.revision}
            {item.valid_at ? ` · true since ${DAY.format(new Date(item.valid_at))}` : ""}
          </p>
        </>
      )}
      {mode === "view" ? (
        <div className="flex flex-wrap gap-2">
          {(
            [
              ["edit", "Change"],
              ["retire", "Retire"],
              ["forget", "Forget"],
            ] as const
          ).map(([next, label]) => (
            <Button
              key={next}
              ref={(button) => {
                opener.current[next] = button;
              }}
              size="sm"
              variant="outline"
              onClick={() => open(next)}
            >
              {label}
            </Button>
          ))}
          <Button
            size="sm"
            variant="outline"
            aria-expanded={history}
            onClick={() => setHistory(!history)}
          >
            {history ? "Hide history" : "History"}
          </Button>
        </div>
      ) : null}
      {mode === "retire" ? (
        <Confirm
          legend="Confirm retire"
          message="The twin stops using it. Its past revisions stay on record."
          action="Retire it"
          pending={retire.isPending}
          onConfirm={() => retire.mutate({ path })}
          onCancel={back}
        />
      ) : null}
      {mode === "forget" ? (
        <Confirm
          legend="Confirm forget"
          message="Erases what every revision said; only a marker that something was here remains. Meetings that already used it keep their record until you forget the meeting. This cannot be undone."
          action="Forget for good"
          pending={forget.isPending}
          onConfirm={() => forget.mutate({ path })}
          onCancel={back}
        />
      ) : null}
      {failed ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(failed).message}
        </p>
      ) : null}
      {history ? <History twinId={twinId} itemId={item.item_id} /> : null}
    </article>
  );
}

function Confirm({
  legend,
  message,
  action,
  pending,
  onConfirm,
  onCancel,
}: {
  legend: string;
  message: string;
  action: string;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <fieldset className="flex flex-wrap items-center gap-3">
      <legend className="sr-only">{legend}</legend>
      <p className="w-full font-bold">{message}</p>
      <Button variant="destructive" size="sm" disabled={pending} onClick={onConfirm}>
        {action}
      </Button>
      <Button variant="outline" size="sm" autoFocus onClick={onCancel}>
        Keep it
      </Button>
    </fieldset>
  );
}

function History({ twinId, itemId }: { twinId: string; itemId: string }) {
  const history = useQuery(
    ownerModelItemHistoryOptions({ path: { twin_id: twinId, item_id: itemId } }),
  );
  if (history.isPending) {
    return <p className="font-mono text-xs">Reading the history…</p>;
  }
  if (history.isError) {
    return (
      <p role="alert" className="font-bold text-red-text">
        {asApiError(history.error).message}
      </p>
    );
  }
  return (
    <ol className="space-y-2 border-l-4 border-ink pl-4">
      {[...history.data].reverse().map((revision) => (
        <li key={revision.revision_id} className="text-sm">
          <p className="font-mono text-xs font-bold uppercase">
            Revision {revision.revision} · {STATUS[revision.status]} · {saidAt(revision.created_at)}
          </p>
          <p>{revision.status === "forgotten" ? "Forgotten." : revision.statement}</p>
        </li>
      ))}
    </ol>
  );
}
