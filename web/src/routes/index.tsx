import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { logoutMutation, meOptions, meQueryKey } from "@/api/@tanstack/react-query.gen";
import type { MeView } from "@/api/types.gen";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api-error";

export const Route = createFileRoute("/")({
  component: Home,
});

export const SIGN_IN_PATH = "/v1/auth/google/start";

function Home() {
  const me = useQuery(meOptions());
  if (me.isPending) {
    return <p className="text-muted-foreground">Loading…</p>;
  }
  if (me.error instanceof ApiError && me.error.signedOut) {
    return <SignIn />;
  }
  if (me.isError) {
    return <p role="alert">{me.error.message}</p>;
  }
  return <Account me={me.data} />;
}

export function SignIn() {
  return (
    <section className="mx-auto max-w-sm space-y-4 pt-16 text-center">
      <h1 className="text-2xl font-semibold">Your engineering chief of staff</h1>
      <p className="text-muted-foreground">
        Sign in with Google so your twin can join your meetings and keep your decisions.
      </p>
      <Button asChild size="lg">
        <a href={SIGN_IN_PATH}>Sign in with Google</a>
      </Button>
    </section>
  );
}

export function Account({ me }: { me: MeView }) {
  const queryClient = useQueryClient();
  const logout = useMutation({
    ...logoutMutation(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: meQueryKey() }),
  });
  return (
    <section className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">{me.account.display_name}</h1>
          <p className="text-muted-foreground">{me.account.email}</p>
        </div>
        <Button variant="outline" onClick={() => logout.mutate({})} disabled={logout.isPending}>
          Sign out
        </Button>
      </div>
      <div>
        <h2 className="mb-2 font-medium">Twins</h2>
        <ul className="divide-y rounded-md border">
          {me.twins.map((twin) => (
            <li key={twin.twin_id} className="px-4 py-3">
              {twin.display_name}
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
