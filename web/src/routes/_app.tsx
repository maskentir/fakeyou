import { useQuery } from "@tanstack/react-query";
import { createFileRoute, Outlet } from "@tanstack/react-router";
import { meOptions } from "@/api/@tanstack/react-query.gen";
import { AppShell } from "@/components/app-shell";
import { ErrorPanel, LoadingPanel } from "@/components/panels";
import { SignIn } from "@/components/sign-in";
import { ApiError } from "@/lib/api-error";

export const Route = createFileRoute("/_app")({
  component: SignedIn,
});

function SignedIn() {
  const me = useQuery(meOptions());
  if (me.isPending) {
    return <LoadingPanel label="Opening your desk" />;
  }
  if (me.error instanceof ApiError && me.error.signedOut) {
    return <SignIn />;
  }
  if (me.isError) {
    return <ErrorPanel error={me.error} />;
  }
  return (
    <AppShell me={me.data}>
      <Outlet />
    </AppShell>
  );
}
