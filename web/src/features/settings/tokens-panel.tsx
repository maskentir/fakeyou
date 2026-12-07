import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useForm } from "react-hook-form";
import {
  issueTokenMutation,
  listTokensOptions,
  listTokensQueryKey,
  revokeTokenMutation,
} from "@/api/@tanstack/react-query.gen";
import type { IssuedTokenView, TokenView } from "@/api/types.gen";
import { Confirm } from "@/components/confirm";
import { Field } from "@/components/form-field";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { asApiError } from "@/lib/api-error";
import { CopyField } from "./copy-field";
import { dayLabel } from "./settings-labels";
import { type TokenValues, tokenSchema } from "./settings-schemas";

export function TokensPanel() {
  const tokens = useQuery(listTokensOptions());
  const queryClient = useQueryClient();
  const heading = useRef<HTMLHeadingElement | null>(null);
  const [issued, setIssued] = useState<IssuedTokenView | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: listTokensQueryKey() });
  };
  return (
    <Panel tag="Access" title="Personal tokens" headingRef={heading}>
      <p role="status" className="label-tag mb-3 empty:hidden">
        {announcement}
      </p>
      <p className="mb-4 max-w-prose">
        Tokens sign the CLI and API clients in as you. A new token's secret is shown once; after
        that, only its name and dates stay visible.
      </p>
      {tokens.isPending ? <p className="font-mono text-xs">Reading your tokens…</p> : null}
      {tokens.isError ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(tokens.error).message}
        </p>
      ) : null}
      {tokens.data ? (
        tokens.data.length === 0 ? (
          <p className="font-bold">No tokens yet.</p>
        ) : (
          <ul className="space-y-3">
            {tokens.data.map((token) => (
              <TokenRow
                key={token.token_id}
                token={token}
                onRevoked={(revoked) => {
                  setAnnouncement(`Revoked ${revoked.name}`);
                  requestAnimationFrame(() => heading.current?.focus());
                }}
                onSettled={refresh}
              />
            ))}
          </ul>
        )
      ) : null}
      {issued ? (
        <div className="comic-panel mt-5 space-y-3 bg-lime p-4">
          <CopyField
            key={issued.token.token_id}
            id="new-token-secret"
            label={`Secret for ${issued.token.name}`}
            value={issued.secret}
            hint="Save it now. It will not be shown again; if you lose it, revoke the token and make a new one."
          />
          <Button
            size="sm"
            onClick={() => {
              setIssued(null);
              requestAnimationFrame(() => heading.current?.focus());
            }}
          >
            I have saved it
          </Button>
        </div>
      ) : null}
      <NewToken
        onIssued={(token) => {
          refresh();
          setIssued(token);
        }}
      />
    </Panel>
  );
}

function NewToken({ onIssued }: { onIssued: (token: IssuedTokenView) => void }) {
  const form = useForm<TokenValues>({
    resolver: zodResolver(tokenSchema),
    defaultValues: { name: "" },
  });
  const issue = useMutation({
    ...issueTokenMutation(),
    onSuccess: (token) => {
      form.reset();
      onIssued(token);
      issue.reset();
    },
  });
  return (
    <form
      noValidate
      className="mt-5 flex flex-wrap items-start gap-3"
      onChange={() => {
        if (issue.error) {
          issue.reset();
        }
      }}
      onSubmit={form.handleSubmit((values) => issue.mutate({ body: { name: values.name } }))}
    >
      <div className="min-w-56 flex-1">
        <Field label="New token" id="new-token-name" error={form.formState.errors.name?.message}>
          {(aria) => <Input {...aria} placeholder="Laptop CLI" {...form.register("name")} />}
        </Field>
      </div>
      <Button type="submit" className="mt-6" disabled={issue.isPending}>
        Issue token
      </Button>
      {issue.error ? (
        <p role="alert" className="w-full font-bold text-red-text">
          {asApiError(issue.error).message}
        </p>
      ) : null}
    </form>
  );
}

function TokenRow({
  token,
  onRevoked,
  onSettled,
}: {
  token: TokenView;
  onRevoked: (token: TokenView) => void;
  onSettled: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const opener = useRef<HTMLButtonElement | null>(null);
  const revoke = useMutation({
    ...revokeTokenMutation(),
    onSuccess: (revoked) => {
      setConfirming(false);
      onRevoked(revoked);
    },
    onSettled,
  });
  const back = () => {
    revoke.reset();
    setConfirming(false);
    requestAnimationFrame(() => opener.current?.focus());
  };
  const dates = [
    `created ${dayLabel(token.created_at)}`,
    token.last_used_at ? `last used ${dayLabel(token.last_used_at)}` : "never used",
    token.revoked_at ? `revoked ${dayLabel(token.revoked_at)}` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <p className="font-bold">{token.name}</p>
        <span
          className={`rounded-sm border-2 border-ink px-1.5 font-mono text-xs font-bold uppercase ${token.revoked_at ? "bg-paper" : "bg-lime"}`}
        >
          {token.revoked_at ? "Revoked" : "Active"}
        </span>
        <p className="font-mono text-xs text-muted-foreground">{dates}</p>
        {!token.revoked_at && !confirming ? (
          <Button
            ref={opener}
            size="sm"
            variant="outline"
            className="ml-auto"
            onClick={() => {
              revoke.reset();
              setConfirming(true);
            }}
          >
            Revoke
          </Button>
        ) : null}
      </div>
      {confirming && !token.revoked_at ? (
        <Confirm
          legend="Confirm revoke"
          message="Anything signed in with this token is locked out at once."
          action="Revoke it"
          pending={revoke.isPending}
          onConfirm={() => revoke.mutate({ path: { token_id: token.token_id } })}
          onCancel={back}
        />
      ) : null}
      {revoke.error ? (
        <p role="alert" className="font-bold text-red-text">
          {asApiError(revoke.error).message}
        </p>
      ) : null}
    </li>
  );
}
