import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { logoutMutation, meQueryKey } from "@/api/@tanstack/react-query.gen";
import type { MeView } from "@/api/types.gen";
import { Button } from "@/components/ui/button";
import { Marquee } from "./marquee";
import { Wordmark } from "./wordmark";

const NAVIGATION = [
  { to: "/", label: "Upcoming" },
  { to: "/meetings", label: "Meetings" },
  { to: "/decisions", label: "Decisions" },
  { to: "/owner-model", label: "Owner model" },
  { to: "/setup", label: "Setup" },
  { to: "/settings", label: "Settings" },
] as const;

export function AppShell({ me, children }: { me: MeView; children: ReactNode }) {
  const queryClient = useQueryClient();
  const logout = useMutation({
    ...logoutMutation(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: meQueryKey() }),
  });
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="border-b-[3px] border-ink bg-paper">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
          <Link to="/" aria-label="FakeYou home">
            <Wordmark />
          </Link>
          <nav
            className="order-last flex w-full flex-wrap gap-1 sm:order-none sm:w-auto"
            aria-label="Main"
          >
            {NAVIGATION.map((item) => (
              <Link
                key={item.to}
                to={item.to}
                activeOptions={{ exact: item.to === "/", includeSearch: false }}
                className="rounded-sm px-2 py-1 font-mono text-sm font-bold tracking-wider uppercase hover:bg-shade data-[status=active]:bg-ink data-[status=active]:text-lime"
              >
                {item.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-3">
            <span className="hidden text-sm font-bold sm:inline">{me.account.display_name}</span>
            <Button
              variant="outline"
              size="sm"
              onClick={() => logout.mutate({})}
              disabled={logout.isPending}
            >
              Sign out
            </Button>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-4 py-8">{children}</main>
      <Marquee />
    </div>
  );
}
