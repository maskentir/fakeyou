import { zodResolver } from "@hookform/resolvers/zod";
import { useEffect } from "react";
import { Controller, useForm } from "react-hook-form";
import type { OwnerModelItemBody, OwnerModelRevisionView } from "@/api/types.gen";
import { Field } from "@/components/form-field";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { bodyFrom, fieldsFrom, type ItemFields, type ItemValues, itemSchema } from "./item-schema";
import { CONFIDENCE, KIND_ORDER, KINDS } from "./owner-model-labels";

export function ItemForm({
  idPrefix,
  item,
  submitLabel,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  idPrefix: string;
  item?: OwnerModelRevisionView;
  submitLabel: string;
  pending: boolean;
  error?: string;
  onSubmit: (body: OwnerModelItemBody) => void;
  onCancel?: () => void;
}) {
  const form = useForm<ItemFields, unknown, ItemValues>({
    resolver: zodResolver(itemSchema),
    defaultValues: fieldsFrom(item),
  });
  const { setFocus } = form;
  useEffect(() => {
    setFocus("topic");
  }, [setFocus]);
  const kind = form.watch("kind");
  const errors = form.formState.errors;
  const id = (name: string) => `${idPrefix}-${name}`;
  return (
    <form
      noValidate
      className="grid gap-4 md:grid-cols-2"
      onSubmit={form.handleSubmit((values) =>
        onSubmit(
          bodyFrom(
            values,
            item !== undefined && !form.formState.dirtyFields.validAt ? item.valid_at : undefined,
          ),
        ),
      )}
    >
      <Field label="Kind" id={id("kind")} hint={KINDS[kind].hint}>
        {(aria) => (
          <Controller
            control={form.control}
            name="kind"
            render={({ field }) => (
              <Select value={field.value} onValueChange={field.onChange}>
                <SelectTrigger {...aria} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {KIND_ORDER.map((value) => (
                    <SelectItem key={value} value={value}>
                      {KINDS[value].one}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          />
        )}
      </Field>
      <Field label="Topic" id={id("topic")} error={errors.topic?.message}>
        {(aria) => <Input {...aria} placeholder="Database choice" {...form.register("topic")} />}
      </Field>
      <Field label="Statement" id={id("statement")} error={errors.statement?.message} wide>
        {(aria) => (
          <Textarea
            {...aria}
            rows={3}
            placeholder="New services start on Postgres unless the team shows why not."
            {...form.register("statement")}
          />
        )}
      </Field>
      <Field label="Why (optional)" id={id("reason")} error={errors.reason?.message} wide>
        {(aria) => <Textarea {...aria} rows={2} {...form.register("reason")} />}
      </Field>
      <Field label="Confidence" id={id("confidence")}>
        {(aria) => (
          <Controller
            control={form.control}
            name="confidence"
            render={({ field }) => (
              <Select value={field.value} onValueChange={field.onChange}>
                <SelectTrigger {...aria} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(CONFIDENCE).map(([value, label]) => (
                    <SelectItem key={value} value={value}>
                      {label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          />
        )}
      </Field>
      {kind === "fact" ? (
        <Field label="True since (optional)" id={id("valid-at")} error={errors.validAt?.message}>
          {(aria) => <Input {...aria} type="datetime-local" {...form.register("validAt")} />}
        </Field>
      ) : null}
      <Controller
        control={form.control}
        name="ownerOnly"
        render={({ field }) => (
          <div className="flex items-start gap-3 rounded-md border-2 border-ink bg-cream p-3 md:col-span-2">
            <Switch
              id={id("owner-only")}
              checked={field.value}
              onCheckedChange={field.onChange}
              aria-describedby={id("owner-only-hint")}
            />
            <div>
              <Label htmlFor={id("owner-only")} className="font-bold">
                Only for me
              </Label>
              <p id={id("owner-only-hint")} className="text-sm text-muted-foreground">
                The twin keeps it in mind but never says it in a meeting.
              </p>
            </div>
          </div>
        )}
      />
      <div className="flex flex-wrap items-center gap-3 md:col-span-2">
        <Button type="submit" disabled={pending || (item !== undefined && !form.formState.isDirty)}>
          {submitLabel}
        </Button>
        {onCancel ? (
          <Button type="button" variant="outline" onClick={onCancel}>
            Cancel
          </Button>
        ) : null}
        {error ? (
          <p role="alert" className="font-bold text-red-text">
            {error}
          </p>
        ) : null}
      </div>
    </form>
  );
}
