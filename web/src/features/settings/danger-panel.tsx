import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { revokeCredentialsMutation } from "@/api/@tanstack/react-query.gen";
import { Confirm } from "@/components/confirm";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";

export function DangerPanel() {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const opener = useRef<HTMLButtonElement | null>(null);
  const revoke = useMutation({
    ...revokeCredentialsMutation(),
    onSuccess: () => {
      setConfirming(false);
      void queryClient.invalidateQueries();
    },
  });
  const back = () => {
    revoke.reset();
    setConfirming(false);
    requestAnimationFrame(() => opener.current?.focus());
  };
  return (
    <Panel tag="Danger" title="Revoke everything" className="border-red">
      <p className="mb-4 max-w-prose">
        For a leaked token: every personal token stops working, every browser session ends
        (including this one) and the calendar connection is forgotten. You sign back in with Google
        and issue fresh tokens.
      </p>
      <p role="status" className="label-tag mb-3 empty:hidden">
        {revoke.isSuccess ? "Revoked. Signing you out…" : ""}
      </p>
      {confirming && !revoke.isSuccess ? (
        <Confirm
          legend="Confirm revoke everything"
          message="All tokens, browser sessions and the calendar connection, gone at once."
          action="Revoke everything"
          pending={revoke.isPending}
          onConfirm={() => revoke.mutate({})}
          onCancel={back}
        />
      ) : (
        <Button
          ref={opener}
          variant="destructive"
          disabled={revoke.isSuccess}
          onClick={() => {
            revoke.reset();
            setConfirming(true);
          }}
        >
          Revoke everything
        </Button>
      )}
      {revoke.error ? (
        <p role="alert" className="mt-3 font-bold text-red-text">
          {asApiError(revoke.error).message}
        </p>
      ) : null}
    </Panel>
  );
}
