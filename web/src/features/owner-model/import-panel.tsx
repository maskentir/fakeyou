import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { importOwnerModelMutation, readOwnerModelQueryKey } from "@/api/@tanstack/react-query.gen";
import type { OwnerModelImportView } from "@/api/types.gen";
import { Field } from "@/components/form-field";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { asApiError } from "@/lib/api-error";
import {
  type ImportFields,
  type ImportValues,
  importSchema,
  knowledgeFields,
} from "./import-schema";

export function ImportPanel({ twinId }: { twinId: string }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [result, setResult] = useState<OwnerModelImportView | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  const imported = useRef<HTMLDivElement | null>(null);
  const close = () => {
    setOpen(false);
    requestAnimationFrame(() => opener.current?.focus());
  };
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        {!open ? (
          <Button
            ref={opener}
            variant="outline"
            onClick={() => {
              setResult(null);
              setOpen(true);
            }}
          >
            Add many at once
          </Button>
        ) : null}
        <span role="status" className="label-tag empty:hidden">
          {result && !open
            ? `Added ${result.added.length}${result.skipped.length > 0 ? `, skipped ${result.skipped.length}` : ""}`
            : ""}
        </span>
      </div>
      {result && !open ? (
        <div ref={imported} tabIndex={-1} className="comic-panel space-y-3 bg-lime p-4">
          <p className="font-bold">
            Added {result.added.length} {result.added.length === 1 ? "item" : "items"}
            {result.skipped.length > 0
              ? `; ${result.skipped.length} already there and skipped.`
              : "."}
          </p>
          {result.skipped.length > 0 ? (
            <details>
              <summary className="cursor-pointer py-1 text-xs font-bold underline underline-offset-4">
                Skipped lines
              </summary>
              <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">
                {result.skipped.map((entry) => (
                  <li key={`${entry.kind}:${entry.statement}`}>{entry.statement}</li>
                ))}
              </ul>
            </details>
          ) : null}
          <Button
            size="sm"
            onClick={() => {
              setResult(null);
              requestAnimationFrame(() => opener.current?.focus());
            }}
          >
            Done
          </Button>
        </div>
      ) : null}
      {open ? (
        <Panel tag="Bulk add" title="Start with a list">
          <ImportForm
            twinId={twinId}
            onCancel={close}
            onImported={(view) => {
              void queryClient.invalidateQueries({
                queryKey: readOwnerModelQueryKey({ path: { twin_id: twinId } }),
              });
              setResult(view);
              setOpen(false);
              requestAnimationFrame(() => imported.current?.focus());
            }}
          />
        </Panel>
      ) : null}
    </div>
  );
}

function ImportForm({
  twinId,
  onCancel,
  onImported,
}: {
  twinId: string;
  onCancel: () => void;
  onImported: (view: OwnerModelImportView) => void;
}) {
  const form = useForm<ImportFields, unknown, ImportValues>({
    resolver: zodResolver(importSchema),
    defaultValues: { facts: "", preferences: "" },
  });
  const [fileError, setFileError] = useState<string | null>(null);
  const importing = useMutation({
    ...importOwnerModelMutation(),
    onSuccess: (view) => {
      form.reset();
      onImported(view);
      importing.reset();
    },
  });
  const errors = form.formState.errors;
  const loadFile = async (file: File | undefined) => {
    if (file === undefined) {
      return;
    }
    setFileError(null);
    try {
      const fields = knowledgeFields(JSON.parse(await file.text()), twinId);
      if (fields.facts !== undefined) {
        form.setValue("facts", fields.facts, { shouldDirty: true });
      }
      if (fields.preferences !== undefined) {
        form.setValue("preferences", fields.preferences, { shouldDirty: true });
      }
    } catch (error) {
      setFileError(
        error instanceof SyntaxError
          ? "That file is not valid JSON."
          : error instanceof Error
            ? error.message
            : "That file could not be read.",
      );
    }
  };
  return (
    <form
      noValidate
      className="grid gap-4 md:grid-cols-2"
      onChange={() => {
        if (importing.error) {
          importing.reset();
        }
      }}
      onSubmit={form.handleSubmit((values) =>
        importing.mutate({ path: { twin_id: twinId }, body: values }),
      )}
    >
      <p className="max-w-prose md:col-span-2">
        One per line. Each line becomes an approved item the twin may say in meetings, marked as
        imported; edit any item afterwards to change its topic, confidence or keep it only for you.
        Lines already in the model are skipped.
      </p>
      <Field
        label="Facts it may rely on"
        id="import-facts"
        hint="Dates, owners, numbers: what is true."
        error={errors.facts?.message}
      >
        {(aria) => (
          <Textarea
            {...aria}
            rows={6}
            placeholder={
              "The beta launch is planned for 14 October\nBudget decisions need my written approval"
            }
            {...form.register("facts")}
          />
        )}
      </Field>
      <Field
        label="Preferences and goals"
        id="import-preferences"
        hint="How you like things done and what you are aiming for."
        error={errors.preferences?.message}
      >
        {(aria) => (
          <Textarea
            {...aria}
            rows={6}
            placeholder={
              "Keep the weekly sync on schedule\nCollect open questions for me after the meeting"
            }
            {...form.register("preferences")}
          />
        )}
      </Field>
      <Field
        label="Or load a persona knowledge file"
        id="import-file"
        hint="A JSON file with verified_facts and goals, as the CLI imports. Its lines fill the boxes for you to check first."
        error={fileError ?? undefined}
        wide
      >
        {(aria) => (
          <Input
            {...aria}
            type="file"
            accept="application/json,.json"
            onChange={(event) => {
              void loadFile(event.target.files?.[0]);
              event.target.value = "";
            }}
          />
        )}
      </Field>
      <div className="flex flex-wrap items-center gap-3 md:col-span-2">
        <Button type="submit" disabled={importing.isPending}>
          Import the list
        </Button>
        <Button type="button" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        {importing.error ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(importing.error).message}
          </p>
        ) : null}
      </div>
    </form>
  );
}
