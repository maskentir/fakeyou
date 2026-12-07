import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

export function CopyField({
  id,
  label,
  value,
  hint,
}: {
  id: string;
  label: string;
  value: string;
  hint: string;
}) {
  const input = useRef<HTMLInputElement | null>(null);
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, []);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
      input.current?.focus();
      input.current?.select();
    }
  };
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="font-mono text-xs font-bold tracking-widest uppercase">
        {label}
      </Label>
      <div className="flex flex-wrap items-center gap-3">
        <Input
          ref={input}
          id={id}
          readOnly
          value={value}
          aria-describedby={`${id}-hint`}
          className="min-w-56 flex-1 font-mono text-sm"
        />
        <Button type="button" size="sm" variant="outline" onClick={() => void copy()}>
          Copy
        </Button>
        <span role="status" className="label-tag empty:hidden">
          {state === "copied" ? "Copied" : state === "failed" ? "Not copied" : ""}
        </span>
      </div>
      <p id={`${id}-hint`} className="text-sm text-muted-foreground">
        {hint}
      </p>
      {state === "failed" ? (
        <p className="text-sm font-bold">
          Copying did not work; the text is selected, copy it by hand.
        </p>
      ) : null}
    </div>
  );
}
