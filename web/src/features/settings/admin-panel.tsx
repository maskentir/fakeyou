import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Controller, useForm } from "react-hook-form";
import {
  inviteAccountMutation,
  listAccountsOptions,
  listAccountsQueryKey,
  meQueryKey,
  setAccountAdminMutation,
} from "@/api/@tanstack/react-query.gen";
import type { AccountView, InvitationView } from "@/api/types.gen";
import { Confirm } from "@/components/confirm";
import { Field } from "@/components/form-field";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { asApiError } from "@/lib/api-error";
import { CopyField } from "./copy-field";
import { dayLabel, momentLabel } from "./settings-labels";
import { type InviteValues, inviteSchema } from "./settings-schemas";

export function AdminPanel() {
  const accounts = useQuery(listAccountsOptions());
  const queryClient = useQueryClient();
  const heading = useRef<HTMLHeadingElement | null>(null);
  const [invitation, setInvitation] = useState<InvitationView | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: listAccountsQueryKey() });
    void queryClient.invalidateQueries({ queryKey: meQueryKey() });
  };
  return (
    <Panel tag="Admins" title="Accounts" headingRef={heading}>
      <p className="mb-4 max-w-prose">
        Invite design partners and decide who administers FakeYou. The last admin always keeps the
        flag.
      </p>
      {accounts.isPending ? <p className="font-mono text-xs">Reading the accounts…</p> : null}
      {accounts.isError ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(accounts.error).message}
        </p>
      ) : null}
      {accounts.data ? (
        <ul className="space-y-3">
          {accounts.data.map((account) => (
            <AccountRow key={account.account_id} account={account} onSettled={refresh} />
          ))}
        </ul>
      ) : null}
      {invitation ? (
        <div className="comic-panel mt-5 space-y-3 bg-lime p-4">
          <CopyField
            key={invitation.account.account_id}
            id="invite-url"
            label={`Invite for ${invitation.account.email}`}
            value={invitation.invite_url}
            hint={`Send this link to them yourself; it can be spent once and expires ${momentLabel(invitation.expires_at)}. They sign in with the Google account on this email.`}
          />
          <Button
            size="sm"
            onClick={() => {
              setInvitation(null);
              requestAnimationFrame(() => heading.current?.focus());
            }}
          >
            Done
          </Button>
        </div>
      ) : null}
      <InviteForm
        onInvited={(created) => {
          refresh();
          setInvitation(created);
        }}
      />
    </Panel>
  );
}

function AccountRow({ account, onSettled }: { account: AccountView; onSettled: () => void }) {
  const [intended, setIntended] = useState<boolean | null>(null);
  const setAdmin = useMutation({
    ...setAccountAdminMutation(),
    onSuccess: () => setIntended(null),
    onSettled,
  });
  const back = () => {
    setAdmin.reset();
    setIntended(null);
    requestAnimationFrame(() => document.getElementById(`admin-${account.account_id}`)?.focus());
  };
  const details = [
    account.signed_in ? "signed in" : "not signed in yet",
    `joined ${dayLabel(account.created_at)}`,
    account.last_login_at ? `last in ${dayLabel(account.last_login_at)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-48">
          <p className="font-bold">{account.display_name}</p>
          <p className="text-sm">{account.email}</p>
          <p className="font-mono text-xs text-muted-foreground">{details}</p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <Switch
            id={`admin-${account.account_id}`}
            checked={account.is_admin}
            disabled={setAdmin.isPending || intended !== null}
            onCheckedChange={(next) => {
              setAdmin.reset();
              setIntended(next);
            }}
          />
          <Label htmlFor={`admin-${account.account_id}`} className="font-bold">
            Admin
          </Label>
        </div>
      </div>
      {intended !== null ? (
        <Confirm
          legend="Confirm admin change"
          message={
            intended
              ? `${account.display_name} can then invite and promote other accounts.`
              : `${account.display_name} stops being an admin.`
          }
          action={intended ? "Make admin" : "Remove admin"}
          pending={setAdmin.isPending}
          onConfirm={() =>
            setAdmin.mutate({
              path: { account_id: account.account_id },
              body: { is_admin: intended },
            })
          }
          onCancel={back}
        />
      ) : null}
      {setAdmin.error ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(setAdmin.error).message}
        </p>
      ) : null}
    </li>
  );
}

function InviteForm({ onInvited }: { onInvited: (invitation: InvitationView) => void }) {
  const form = useForm<InviteValues>({
    resolver: zodResolver(inviteSchema),
    defaultValues: { email: "", displayName: "", isAdmin: false },
  });
  const invite = useMutation({
    ...inviteAccountMutation(),
    onSuccess: (invitation) => {
      form.reset();
      onInvited(invitation);
      invite.reset();
    },
  });
  const errors = form.formState.errors;
  return (
    <form
      noValidate
      className="mt-5 grid gap-4 md:grid-cols-2"
      onChange={() => {
        if (invite.error) {
          invite.reset();
        }
      }}
      onSubmit={form.handleSubmit((values) =>
        invite.mutate({
          body: { email: values.email, display_name: values.displayName, is_admin: values.isAdmin },
        }),
      )}
    >
      <Field label="Email" id="invite-email" error={errors.email?.message}>
        {(aria) => (
          <Input {...aria} type="email" placeholder="cto@example.com" {...form.register("email")} />
        )}
      </Field>
      <Field label="Name" id="invite-name" error={errors.displayName?.message}>
        {(aria) => <Input {...aria} placeholder="Rani" {...form.register("displayName")} />}
      </Field>
      <Controller
        control={form.control}
        name="isAdmin"
        render={({ field }) => (
          <div className="flex items-start gap-3 rounded-md border-2 border-ink bg-cream p-3 md:col-span-2">
            <Switch
              id="invite-admin"
              checked={field.value}
              onCheckedChange={field.onChange}
              aria-describedby="invite-admin-hint"
            />
            <div>
              <Label htmlFor="invite-admin" className="font-bold">
                Admin
              </Label>
              <p id="invite-admin-hint" className="text-sm text-muted-foreground">
                Admins invite and promote other accounts.
              </p>
            </div>
          </div>
        )}
      />
      <div className="flex flex-wrap items-center gap-3 md:col-span-2">
        <Button type="submit" disabled={invite.isPending}>
          Create the invite
        </Button>
        {invite.error ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(invite.error).message}
          </p>
        ) : null}
      </div>
    </form>
  );
}
