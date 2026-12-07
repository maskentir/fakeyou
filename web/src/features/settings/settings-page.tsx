import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { meOptions } from "@/api/@tanstack/react-query.gen";
import { ErrorPanel, LoadingPanel } from "@/components/panels";
import { AdminPanel } from "./admin-panel";
import { DangerPanel } from "./danger-panel";
import { ReliabilityPanel } from "./reliability-panel";
import { TokensPanel } from "./tokens-panel";
import { TwinsPanel } from "./twins-panel";
import { UsagePanel } from "./usage-panel";

export function SettingsPage() {
  const me = useQuery(meOptions());
  const title = useRef<HTMLHeadingElement | null>(null);
  const wasAdmin = useRef(false);
  const isAdmin = me.data?.account.is_admin ?? false;
  useEffect(() => {
    if (wasAdmin.current && !isAdmin) {
      title.current?.focus();
    }
    wasAdmin.current = isAdmin;
  }, [isAdmin]);
  if (me.isPending) {
    return <LoadingPanel label="Opening your settings" />;
  }
  if (me.isError) {
    return <ErrorPanel error={me.error} />;
  }
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <p className="label-tag">Account</p>
        <h1 ref={title} tabIndex={-1} className="text-4xl">
          Settings
        </h1>
        <p className="font-bold">
          {me.data.account.display_name} · {me.data.account.email}
          {me.data.account.is_admin ? <span className="label-tag ml-2">Admin</span> : null}
        </p>
      </header>
      <TwinsPanel />
      <TokensPanel />
      <UsagePanel />
      <ReliabilityPanel />
      {me.data.account.is_admin ? <AdminPanel /> : null}
      <DangerPanel />
    </div>
  );
}
