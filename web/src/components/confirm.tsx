import { Button } from "@/components/ui/button";

export function Confirm({
  legend,
  message,
  action,
  pending,
  onConfirm,
  onCancel,
}: {
  legend: string;
  message: string;
  action: string;
  pending: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <fieldset className="flex flex-wrap items-center gap-3">
      <legend className="sr-only">{legend}</legend>
      <p className="w-full font-bold">{message}</p>
      <Button variant="destructive" size="sm" disabled={pending} onClick={onConfirm}>
        {action}
      </Button>
      <Button variant="outline" size="sm" autoFocus onClick={onCancel}>
        Keep it
      </Button>
    </fieldset>
  );
}
