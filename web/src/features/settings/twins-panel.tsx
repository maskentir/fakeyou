import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useForm } from "react-hook-form";
import {
  addTwinMutation,
  listTwinsOptions,
  listTwinsQueryKey,
  meQueryKey,
  readCalendarQueryKey,
  retireTwinMutation,
} from "@/api/@tanstack/react-query.gen";
import type { TwinView } from "@/api/types.gen";
import { Confirm } from "@/components/confirm";
import { Field } from "@/components/form-field";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { asApiError } from "@/lib/api-error";
import { dayLabel } from "./settings-labels";
import { type TwinValues, twinSchema } from "./settings-schemas";

export function TwinsPanel() {
  const twins = useQuery(listTwinsOptions());
  const queryClient = useQueryClient();
  const heading = useRef<HTMLHeadingElement | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: listTwinsQueryKey() });
    void queryClient.invalidateQueries({ queryKey: meQueryKey() });
    void queryClient.invalidateQueries({ queryKey: readCalendarQueryKey() });
  };
  const announce = (message: string) => {
    setAnnouncement(message);
    requestAnimationFrame(() => heading.current?.focus());
  };
  return (
    <Panel tag="Twins" title="Your twins" headingRef={heading}>
      <p role="status" className="label-tag mb-3 empty:hidden">
        {announcement}
      </p>
      {twins.isPending ? <p className="font-mono text-xs">Reading your twins…</p> : null}
      {twins.isError ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(twins.error).message}
        </p>
      ) : null}
      {twins.data ? (
        twins.data.length === 0 ? (
          <p className="font-bold">No twins yet. Create the first one below.</p>
        ) : (
          <ul className="space-y-3">
            {twins.data.map((twin) => (
              <TwinRow
                key={twin.twin_id}
                twin={twin}
                onRetired={(retired) => announce(`Retired ${retired.display_name}`)}
                onSettled={refresh}
              />
            ))}
          </ul>
        )
      ) : null}
      <NewTwin
        onCreated={(twin) => {
          refresh();
          setAnnouncement(`Created ${twin.display_name}`);
        }}
      />
    </Panel>
  );
}

function NewTwin({ onCreated }: { onCreated: (twin: TwinView) => void }) {
  const form = useForm<TwinValues>({
    resolver: zodResolver(twinSchema),
    defaultValues: { displayName: "" },
  });
  const add = useMutation({
    ...addTwinMutation(),
    onSuccess: (twin) => {
      form.reset();
      onCreated(twin);
    },
  });
  return (
    <form
      noValidate
      className="mt-5 flex flex-wrap items-start gap-3"
      onChange={() => {
        if (add.error) {
          add.reset();
        }
      }}
      onSubmit={form.handleSubmit((values) =>
        add.mutate({ body: { display_name: values.displayName } }),
      )}
    >
      <div className="min-w-56 flex-1">
        <Field
          label="New twin"
          id="new-twin-name"
          error={form.formState.errors.displayName?.message}
        >
          {(aria) => <Input {...aria} placeholder="Sales twin" {...form.register("displayName")} />}
        </Field>
      </div>
      <Button type="submit" className="mt-6" disabled={add.isPending}>
        Create twin
      </Button>
      {add.error ? (
        <p role="alert" className="w-full font-bold text-red-text">
          {asApiError(add.error).message}
        </p>
      ) : null}
    </form>
  );
}

function TwinRow({
  twin,
  onRetired,
  onSettled,
}: {
  twin: TwinView;
  onRetired: (twin: TwinView) => void;
  onSettled: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const opener = useRef<HTMLButtonElement | null>(null);
  const retire = useMutation({
    ...retireTwinMutation(),
    onSuccess: onRetired,
    onSettled,
  });
  const back = () => {
    retire.reset();
    setConfirming(false);
    requestAnimationFrame(() => opener.current?.focus());
  };
  return (
    <li className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-lg font-bold">{twin.display_name}</p>
        <p className="font-mono text-xs text-muted-foreground">
          {twin.twin_id} · created {dayLabel(twin.created_at)}
        </p>
        {!confirming ? (
          <Button
            ref={opener}
            size="sm"
            variant="outline"
            className="ml-auto"
            onClick={() => {
              retire.reset();
              setConfirming(true);
            }}
          >
            Retire
          </Button>
        ) : null}
      </div>
      {confirming ? (
        <Confirm
          legend="Confirm retire"
          message="A retired twin takes no new meetings, and a meeting it is in now is stopped. Its owner model stays readable."
          action="Retire it"
          pending={retire.isPending}
          onConfirm={() => retire.mutate({ path: { twin_id: twin.twin_id } })}
          onCancel={back}
        />
      ) : null}
      {retire.error ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(retire.error).message}
        </p>
      ) : null}
    </li>
  );
}
