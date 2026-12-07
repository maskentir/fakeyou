import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Controller, useForm } from "react-hook-form";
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
  profileFrom,
} from "./join-profile-schema";

const MISSING = new Set(["twin.join_profile_missing", "twin.join_profile_stale"]);

type FormProps = {
  ownerId: string;
  ownerName: string;
  twinId: string;
  onSaved: () => void;
};

export function JoinProfileForm(props: FormProps) {
  const profile = useQuery(readJoinProfileOptions({ path: { twin_id: props.twinId } }));
  const missing = profile.error instanceof ApiError && MISSING.has(profile.error.code);
  if (profile.isPending) {
    return <LoadingPanel label="Reading the profile" />;
  }
  if (profile.isError && !missing) {
    return <ErrorPanel error={profile.error} />;
  }
  return <ProfileFields {...props} current={profile.data} />;
}

function ProfileFields({
  ownerId,
  ownerName,
  twinId,
  onSaved,
  current,
}: FormProps & { current: JoinProfileOutput | undefined }) {
  const queryClient = useQueryClient();
  const form = useForm<JoinProfileFields, unknown, JoinProfileValues>({
    resolver: zodResolver(joinProfileSchema),
    defaultValues: fieldsFrom(current, ownerName),
  });
  const save = useMutation({
    ...saveJoinProfileMutation(),
    onSuccess: (saved) => {
      queryClient.setQueryData(readJoinProfileQueryKey({ path: { twin_id: twinId } }), saved);
      form.reset(fieldsFrom(saved, ownerName));
      onSaved();
    },
  });
  const errors = form.formState.errors;
  const submit = form.handleSubmit((values) =>
    save.mutate({
      path: { twin_id: twinId },
      body: profileFrom(values, { owner_id: ownerId, twin_id: twinId }, current),
    }),
  );
  return (
    <form onSubmit={submit} className="grid gap-5 md:grid-cols-2" noValidate>
      <Field label="Name in the meeting" id="display_name" error={errors.display_name?.message}>
        <Input id="display_name" {...form.register("display_name")} />
      </Field>
      <Field label="Your name" id="owner_name" error={errors.owner_name?.message}>
        <Input id="owner_name" {...form.register("owner_name")} />
      </Field>
      <Field label="What it is there for" id="role" error={errors.role?.message} wide>
        <Textarea id="role" rows={2} {...form.register("role")} />
      </Field>
      <Field label="Meeting language" id="language">
        <Controller
          control={form.control}
          name="language"
          render={({ field }) => (
            <Select value={field.value} onValueChange={field.onChange}>
              <SelectTrigger id="language" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="en">English</SelectItem>
                <SelectItem value="id">Bahasa Indonesia</SelectItem>
              </SelectContent>
            </Select>
          )}
        />
      </Field>
      <Field label="Says it is an AI" id="ai_disclosure">
        <Controller
          control={form.control}
          name="ai_disclosure"
          render={({ field }) => (
            <Select value={field.value} onValueChange={field.onChange}>
              <SelectTrigger id="ai_disclosure" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="when_asked">When someone asks</SelectItem>
                <SelectItem value="upfront">Right when it joins</SelectItem>
              </SelectContent>
            </Select>
          )}
        />
      </Field>
      <Field
        label="Words it should hear right"
        id="vocabulary"
        hint="Names, products and jargon, separated by commas."
        error={errors.vocabulary?.message}
        wide
      >
        <Input
          id="vocabulary"
          placeholder="FakeYou, Postgres, Rani"
          {...form.register("vocabulary")}
        />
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
        hint="Off makes a silent notetaker."
      />
      <div className="flex flex-wrap items-center gap-4 md:col-span-2">
        <Button type="submit" size="lg" disabled={save.isPending}>
          {current ? "Save profile" : "Create profile"}
        </Button>
        {save.isSuccess && !form.formState.isDirty ? (
          <span className="label-tag motion-safe:animate-pop">Saved</span>
        ) : null}
        {save.error ? (
          <p role="alert" className="font-bold text-red">
            {asApiError(save.error).message}
          </p>
        ) : null}
      </div>
    </form>
  );
}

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
  children: React.ReactNode;
}) {
  return (
    <div className={`space-y-1.5 ${wide ? "md:col-span-2" : ""}`}>
      <Label htmlFor={id} className="font-mono text-xs font-bold tracking-widest uppercase">
        {label}
      </Label>
      {children}
      {hint ? <p className="text-sm text-muted-foreground">{hint}</p> : null}
      {error ? (
        <p role="alert" className="text-sm font-bold text-red">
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
  control: ReturnType<typeof useForm<JoinProfileFields, unknown, JoinProfileValues>>["control"];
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
          <Switch id={name} checked={field.value} onCheckedChange={field.onChange} />
          <div>
            <Label htmlFor={name} className="font-bold">
              {label}
            </Label>
            <p className="text-sm text-muted-foreground">{hint}</p>
          </div>
        </div>
      )}
    />
  );
}
