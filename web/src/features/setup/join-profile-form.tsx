import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { type Control, Controller, useForm } from "react-hook-form";
import {
  readJoinProfileOptions,
  readJoinProfileQueryKey,
  saveJoinProfileMutation,
} from "@/api/@tanstack/react-query.gen";
import type { JoinProfileOutput } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel } from "@/components/panels";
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
import { ApiError, asApiError } from "@/lib/api-error";
import {
  fieldsFrom,
  type JoinProfileFields,
  type JoinProfileValues,
  joinProfileSchema,
  type ProfileOwner,
  profileFrom,
} from "./join-profile-schema";

export const PROFILE_MISSING = "twin.join_profile_missing";
export const PROFILE_STALE = "twin.join_profile_stale";

const LANGUAGES = { en: "English", id: "Bahasa Indonesia" } as const;

type FieldsControl = Control<JoinProfileFields, unknown, JoinProfileValues>;

export function useJoinProfile(twinId: string | undefined) {
  const profile = useQuery({
    ...readJoinProfileOptions({ path: { twin_id: twinId ?? "" } }),
    enabled: twinId !== undefined,
  });
  const code = profile.error instanceof ApiError ? profile.error.code : undefined;
  return {
    profile,
    missing: code === PROFILE_MISSING,
    stale: code === PROFILE_STALE,
  };
}

export function JoinProfileForm({ owner }: { owner: ProfileOwner }) {
  const { profile, missing, stale } = useJoinProfile(owner.twinId);
  if (profile.isPending) {
    return <LoadingPanel label="Reading the profile" />;
  }
  if (profile.isError && !missing && !stale) {
    return <ErrorPanel error={profile.error} />;
  }
  return <ProfileFields owner={owner} current={profile.data} stale={stale} />;
}

function ProfileFields({
  owner,
  current,
  stale,
}: {
  owner: ProfileOwner;
  current: JoinProfileOutput | undefined;
  stale: boolean;
}) {
  const queryClient = useQueryClient();
  const form = useForm<JoinProfileFields, unknown, JoinProfileValues>({
    resolver: zodResolver(joinProfileSchema),
    defaultValues: fieldsFrom(current, owner),
  });
  const save = useMutation({
    ...saveJoinProfileMutation(),
    onSuccess: (saved) => {
      queryClient.setQueryData(readJoinProfileQueryKey({ path: { twin_id: owner.twinId } }), saved);
      form.reset(fieldsFrom(saved, owner));
    },
  });
  const errors = form.formState.errors;
  const submit = form.handleSubmit((values) =>
    save.mutate({
      path: { twin_id: owner.twinId },
      body: profileFrom(values, owner, current),
    }),
  );
  return (
    <form onSubmit={submit} className="grid gap-5 md:grid-cols-2" noValidate>
      {stale ? (
        <p role="status" className="rounded-sm bg-ink px-3 py-2 font-bold text-lime md:col-span-2">
          The saved profile no longer fits this version of FakeYou. Check the fields and save it
          again.
        </p>
      ) : null}
      <Field label="Name in the meeting" id="display_name" error={errors.display_name?.message}>
        {(aria) => <Input {...aria} {...form.register("display_name")} />}
      </Field>
      <Field label="Your name" id="owner_name" error={errors.owner_name?.message}>
        {(aria) => <Input {...aria} {...form.register("owner_name")} />}
      </Field>
      <Field label="What it is there for" id="role" error={errors.role?.message} wide>
        {(aria) => <Textarea {...aria} rows={2} {...form.register("role")} />}
      </Field>
      <div className="space-y-1.5">
        <p className="font-mono text-xs font-bold tracking-widest uppercase">Meeting language</p>
        <p className="flex h-9 items-center font-bold">{LANGUAGES[owner.language]}</p>
        <p className="text-sm text-muted-foreground">Set for every twin on this FakeYou.</p>
      </div>
      <Field label="Says it is an AI" id="ai_disclosure">
        {(aria) => (
          <Controller
            control={form.control}
            name="ai_disclosure"
            render={({ field }) => (
              <Select value={field.value} onValueChange={field.onChange}>
                <SelectTrigger {...aria} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="when_asked">When someone asks</SelectItem>
                  <SelectItem value="upfront">Right when it joins</SelectItem>
                </SelectContent>
              </Select>
            )}
          />
        )}
      </Field>
      <Field
        label="Words it should hear right"
        id="vocabulary"
        hint="Names, products and jargon, separated by commas."
        error={errors.vocabulary?.message}
        wide
      >
        {(aria) => (
          <Input {...aria} placeholder="FakeYou, Postgres, Rani" {...form.register("vocabulary")} />
        )}
      </Field>
      <Toggle
        control={form.control}
        name="remember"
        label="Remember meetings"
        hint="Keep transcripts as memory so decisions and debriefs can quote them."
      />
      <Toggle
        control={form.control}
        name="conversation"
        label="Speak when addressed"
        hint="Off makes a silent notetaker. On, it can also answer from what it remembers."
      />
      <div className="flex flex-wrap items-center gap-4 md:col-span-2">
        <Button type="submit" size="lg" disabled={save.isPending}>
          {current ? "Save profile" : "Create profile"}
        </Button>
        {save.isSuccess && !form.formState.isDirty ? (
          <span className="label-tag motion-safe:animate-pop">Saved</span>
        ) : null}
        {save.error ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(save.error).message}
          </p>
        ) : null}
      </div>
    </form>
  );
}

type FieldAria = {
  id: string;
  "aria-invalid": boolean;
  "aria-describedby": string | undefined;
};

function Field({
  label,
  id,
  hint,
  error,
  wide = false,
  children,
}: {
  label: string;
  id: string;
  hint?: string;
  error?: string;
  wide?: boolean;
  children: (aria: FieldAria) => ReactNode;
}) {
  const described = [hint ? `${id}-hint` : "", error ? `${id}-error` : ""].filter(Boolean);
  return (
    <div className={`space-y-1.5 ${wide ? "md:col-span-2" : ""}`}>
      <Label htmlFor={id} className="font-mono text-xs font-bold tracking-widest uppercase">
        {label}
      </Label>
      {children({
        id,
        "aria-invalid": error !== undefined,
        "aria-describedby": described.length > 0 ? described.join(" ") : undefined,
      })}
      {hint ? (
        <p id={`${id}-hint`} className="text-sm text-muted-foreground">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-error`} className="text-sm font-bold text-red-text">
          {error}
        </p>
      ) : null}
    </div>
  );
}

function Toggle({
  control,
  name,
  label,
  hint,
}: {
  control: FieldsControl;
  name: "remember" | "conversation";
  label: string;
  hint: string;
}) {
  return (
    <Controller
      control={control}
      name={name}
      render={({ field }) => (
        <div className="flex items-start gap-3 rounded-md border-2 border-ink bg-cream p-3">
          <Switch
            id={name}
            checked={field.value}
            onCheckedChange={field.onChange}
            aria-describedby={`${name}-hint`}
          />
          <div>
            <Label htmlFor={name} className="font-bold">
              {label}
            </Label>
            <p id={`${name}-hint`} className="text-sm text-muted-foreground">
              {hint}
            </p>
          </div>
        </div>
      )}
    />
  );
}
