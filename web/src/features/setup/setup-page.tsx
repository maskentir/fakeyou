import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import {
  addTwinMutation,
  meOptions,
  meQueryKey,
  readCalendarQueryKey,
  setCalendarMutation,
} from "@/api/@tanstack/react-query.gen";
import type { CalendarView, MeView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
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
import { useCalendar } from "@/features/calendar/calendar-queries";
import { asApiError } from "@/lib/api-error";
import { RECONNECT_CALENDAR_PATH } from "@/lib/paths";
import { JoinProfileForm, useJoinProfile } from "./join-profile-form";

export function SetupPage() {
  const me = useQuery(meOptions());
  const { calendar, notConnected } = useCalendar();
  if (me.isPending || calendar.isPending) {
    return <LoadingPanel label="Laying out the panels" />;
  }
  if (me.isError) {
    return <ErrorPanel error={me.error} />;
  }
  if (calendar.isError && !notConnected) {
    return <ErrorPanel error={calendar.error} />;
  }
  return <Setup me={me.data} calendar={calendar.data} />;
}

export function Setup({ me, calendar }: { me: MeView; calendar: CalendarView | undefined }) {
  const firstTwin = calendar?.twin_id ?? me.twins[0]?.twin_id;
  const [twinId, setTwinId] = useState(firstTwin);
  const twin = me.twins.find((candidate) => candidate.twin_id === twinId);
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <p className="label-tag">Four panels</p>
        <h1 className="text-4xl">Set up your twin</h1>
      </header>
      <div className="grid gap-8 md:grid-cols-2">
        <CalendarStep calendar={calendar} />
        <TwinStep me={me} twinId={twinId} onPick={setTwinId} />
      </div>
      {twin ? (
        <Panel tag="Step three" title="How it joins">
          <JoinProfileForm
            key={twin.twin_id}
            owner={{
              ownerId: me.account.account_id,
              ownerName: me.account.display_name,
              twinId: twin.twin_id,
              twinName: twin.display_name,
              language: me.meeting_language,
            }}
          />
        </Panel>
      ) : null}
      <AutoJoinStep calendar={calendar} twinId={twin?.twin_id} />
    </div>
  );
}

function CalendarStep({ calendar }: { calendar: CalendarView | undefined }) {
  return (
    <Panel tag="Step one" title="Calendar">
      {calendar ? (
        <p>
          <span className="label-tag mr-2">Connected</span>
          {calendar.last_synced_at
            ? `Last read ${new Date(calendar.last_synced_at).toLocaleString()}.`
            : "Waiting for the first read."}
        </p>
      ) : (
        <div className="space-y-3">
          <p>Grant calendar access so the twin knows which meetings to join.</p>
          <Button asChild>
            <a href={RECONNECT_CALENDAR_PATH}>Connect Google Calendar</a>
          </Button>
        </div>
      )}
    </Panel>
  );
}

function TwinStep({
  me,
  twinId,
  onPick,
}: {
  me: MeView;
  twinId: string | undefined;
  onPick: (twinId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(`${me.account.display_name}'s twin`);
  const add = useMutation({
    ...addTwinMutation(),
    onSuccess: async (twin) => {
      await queryClient.invalidateQueries({ queryKey: meQueryKey() });
      onPick(twin.twin_id);
    },
  });
  return (
    <Panel tag="Step two" title="Twin">
      {me.twins.length > 0 ? (
        <div className="space-y-2">
          <Label htmlFor="twin">The twin that attends your calendar</Label>
          <Select value={twinId} onValueChange={onPick}>
            <SelectTrigger id="twin" className="w-full">
              <SelectValue placeholder="Pick a twin" />
            </SelectTrigger>
            <SelectContent>
              {me.twins.map((twin) => (
                <SelectItem key={twin.twin_id} value={twin.twin_id}>
                  {twin.display_name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      ) : (
        <form
          className="space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            add.mutate({ body: { display_name: name } });
          }}
        >
          <Label htmlFor="twin-name">Name your first twin</Label>
          <Input id="twin-name" value={name} onChange={(event) => setName(event.target.value)} />
          {add.error ? (
            <p role="alert" className="font-bold text-red-text">
              {asApiError(add.error).message}
            </p>
          ) : null}
          <Button type="submit" disabled={add.isPending}>
            Create twin
          </Button>
        </form>
      )}
    </Panel>
  );
}

function AutoJoinStep({
  calendar,
  twinId,
}: {
  calendar: CalendarView | undefined;
  twinId: string | undefined;
}) {
  const { profile } = useJoinProfile(twinId);
  const hasProfile = profile.isSuccess;
  const queryClient = useQueryClient();
  const save = useMutation({
    ...setCalendarMutation(),
    onSuccess: (updated) => queryClient.setQueryData(readCalendarQueryKey(), updated),
  });
  const enabled = calendar?.auto_join ?? false;
  const sameTwin = calendar?.twin_id === twinId;
  const ready = calendar !== undefined && twinId !== undefined && hasProfile;
  const on = enabled && sameTwin;
  return (
    <Panel tag="Step four" title="Auto-join" className={on && hasProfile ? "bg-lime" : ""}>
      <div className="flex flex-wrap items-center gap-4">
        <Switch
          id="auto-join"
          checked={on}
          disabled={(!ready && !on) || save.isPending}
          onCheckedChange={(checked) =>
            save.mutate({ body: { auto_join: checked, twin_id: twinId } })
          }
        />
        <Label htmlFor="auto-join" className="text-base font-bold">
          Send the twin to every accepted calendar meeting with a Meet link
        </Label>
      </div>
      {!ready ? (
        <p className="mt-3 text-sm font-bold">
          Connect the calendar, pick a twin and save its profile first.
        </p>
      ) : null}
      {enabled && !sameTwin ? (
        <p className="mt-3 text-sm font-bold">
          Auto-join uses another twin; switch it on to use this one.
        </p>
      ) : null}
      {save.error ? (
        <p role="alert" className="mt-3 font-bold text-red-text">
          {asApiError(save.error).message}
        </p>
      ) : null}
      {on && hasProfile ? (
        <p className="mt-4 font-bold">
          Your twin is on duty.{" "}
          <Link to="/" className="underline underline-offset-4">
            See what's coming up
          </Link>
        </p>
      ) : null}
    </Panel>
  );
}
