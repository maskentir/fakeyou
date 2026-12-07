import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import {
  addOwnerModelItemMutation,
  meOptions,
  readOwnerModelOptions,
  readOwnerModelQueryKey,
} from "@/api/@tanstack/react-query.gen";
import type { MeView, OwnerModelRevisionView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useCalendar } from "@/features/calendar/calendar-queries";
import { asApiError } from "@/lib/api-error";
import { ItemCard } from "./item-card";
import { ItemForm } from "./item-form";
import { KIND_ORDER, KINDS } from "./owner-model-labels";
import { ProposalsPanel } from "./proposals-panel";

export function OwnerModelPage({ twin }: { twin?: string }) {
  const me = useQuery(meOptions());
  const { calendar } = useCalendar();
  if (me.isPending) {
    return <LoadingPanel label="Reading your views" />;
  }
  if (me.isError) {
    return <ErrorPanel error={me.error} />;
  }
  const chosen =
    me.data.twins.find((candidate) => candidate.twin_id === twin)?.twin_id ??
    me.data.twins.find((candidate) => candidate.twin_id === calendar.data?.twin_id)?.twin_id ??
    me.data.twins[0]?.twin_id;
  return (
    <div className="space-y-8">
      <header className="flex flex-wrap items-end gap-4">
        <div className="mr-auto space-y-2">
          <p className="label-tag">Owner model</p>
          <h1 className="text-4xl">What your twin stands behind</h1>
        </div>
        {me.data.twins.length > 1 && chosen ? <TwinPicker me={me.data} twinId={chosen} /> : null}
      </header>
      {chosen ? (
        <OwnerModel key={chosen} twinId={chosen} />
      ) : (
        <Panel title="No twin yet">
          <p>Create a twin in Setup first; its owner model lives here.</p>
        </Panel>
      )}
    </div>
  );
}

function TwinPicker({ me, twinId }: { me: MeView; twinId: string }) {
  const navigate = useNavigate({ from: "/owner-model" });
  return (
    <div className="space-y-1">
      <Label htmlFor="owner-model-twin" className="font-mono text-xs font-bold uppercase">
        Twin
      </Label>
      <Select
        value={twinId}
        onValueChange={(value) => navigate({ search: { twin: value }, replace: true })}
      >
        <SelectTrigger id="owner-model-twin" className="w-56">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {me.twins.map((candidate) => (
            <SelectItem key={candidate.twin_id} value={candidate.twin_id}>
              {candidate.display_name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

export function groupByKind(items: OwnerModelRevisionView[]) {
  return KIND_ORDER.map((kind) => ({
    kind,
    items: items
      .filter((item) => item.kind === kind)
      .sort((first, second) => first.topic.localeCompare(second.topic)),
  })).filter((group) => group.items.length > 0);
}

function OwnerModel({ twinId }: { twinId: string }) {
  const model = useQuery(readOwnerModelOptions({ path: { twin_id: twinId } }));
  return (
    <>
      <ProposalsPanel twinId={twinId} />
      <AddItem twinId={twinId} />
      {model.isPending ? <LoadingPanel label="Reading your views" /> : null}
      {model.isError ? <ErrorPanel error={model.error} /> : null}
      {model.data ? (
        model.data.items.length === 0 ? (
          <Panel title="Nothing yet" className="halftone">
            <p>
              Add what the twin may say on your behalf: where you stand, how you decide, what is
              true. Meetings also suggest items for you to approve.
            </p>
          </Panel>
        ) : (
          <div className="space-y-8">
            <p className="font-mono text-xs font-bold">Version {model.data.version}</p>
            {groupByKind(model.data.items).map((group) => (
              <section
                key={group.kind}
                className="space-y-3"
                aria-labelledby={`kind-${group.kind}`}
              >
                <div>
                  <h2 id={`kind-${group.kind}`} className="text-lg">
                    {KINDS[group.kind].many}
                  </h2>
                  <p className="text-sm text-muted-foreground">{KINDS[group.kind].hint}</p>
                </div>
                <ul className="space-y-3">
                  {group.items.map((item) => (
                    <li key={item.item_id}>
                      <ItemCard item={item} twinId={twinId} />
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>
        )
      ) : null}
    </>
  );
}

function AddItem({ twinId }: { twinId: string }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [round, setRound] = useState(0);
  const add = useMutation({
    ...addOwnerModelItemMutation(),
    onSuccess: () => {
      setRound((current) => current + 1);
      setOpen(false);
      void queryClient.invalidateQueries({
        queryKey: readOwnerModelQueryKey({ path: { twin_id: twinId } }),
      });
    },
  });
  if (!open) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={() => setOpen(true)}>Add to the owner model</Button>
        {add.isSuccess ? (
          <span role="status" className="label-tag">
            Added
          </span>
        ) : null}
      </div>
    );
  }
  return (
    <Panel tag="New" title="Add to the owner model">
      <ItemForm
        key={round}
        idPrefix="new-item"
        submitLabel="Add it"
        pending={add.isPending}
        error={add.error ? asApiError(add.error).message : undefined}
        onSubmit={(body) => add.mutate({ path: { twin_id: twinId }, body })}
        onCancel={() => setOpen(false)}
      />
    </Panel>
  );
}
