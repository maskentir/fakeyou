import type { ReactNode } from "react";
import { Label } from "@/components/ui/label";

export type FieldAria = {
  id: string;
  "aria-invalid": boolean;
  "aria-describedby": string | undefined;
};

export function Field({
  label,
  id,
  hint,
  error,
  wide = false,
  children,
}: {
  label: string;
  id: string;
  hint?: string;
  error?: string;
  wide?: boolean;
  children: (aria: FieldAria) => ReactNode;
}) {
  const described = [hint ? `${id}-hint` : "", error ? `${id}-error` : ""].filter(Boolean);
  return (
    <div className={`space-y-1.5 ${wide ? "md:col-span-2" : ""}`}>
      <Label htmlFor={id} className="font-mono text-xs font-bold tracking-widest uppercase">
        {label}
      </Label>
      {children({
        id,
        "aria-invalid": error !== undefined,
        "aria-describedby": described.length > 0 ? described.join(" ") : undefined,
      })}
      {hint ? (
        <p id={`${id}-hint`} className="text-sm text-muted-foreground">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={`${id}-error`} className="text-sm font-bold text-red-text">
          {error}
        </p>
      ) : null}
    </div>
  );
}
