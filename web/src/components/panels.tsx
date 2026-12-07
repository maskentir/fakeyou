import type { ReactNode, Ref } from "react";
import { asApiError } from "@/lib/api-error";

export function LoadingPanel({ label }: { label: string }) {
  return (
    <div className="grid min-h-60 place-items-center" role="status">
      <div className="flex items-end gap-1.5" aria-hidden="true">
        {[14, 30, 20, 38, 24].map((height, index) => (
          <span
            key={height}
            className="w-2 origin-bottom motion-safe:animate-pulse-bar rounded-full bg-ink"
            style={{ height, animationDelay: `${index * -0.17}s` }}
          />
        ))}
      </div>
      <p className="label-tag mt-3">{label}</p>
    </div>
  );
}

export function ErrorPanel({ error }: { error: unknown }) {
  const { code, message } = asApiError(error);
  return (
    <div role="alert" className="comic-panel motion-safe:animate-pop border-red bg-paper p-5">
      <p className="label-tag bg-red text-ink">{code}</p>
      <p className="mt-2 font-bold">{message}</p>
    </div>
  );
}

export function Panel({
  title,
  tag,
  children,
  className = "",
  headingRef,
}: {
  title: string;
  tag?: string;
  children: ReactNode;
  className?: string;
  headingRef?: Ref<HTMLHeadingElement>;
}) {
  return (
    <section className={`comic-panel motion-safe:animate-drop p-5 ${className}`}>
      {tag ? <p className="label-tag mb-2">{tag}</p> : null}
      <h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined} className="mb-4 text-xl">
        {title}
      </h2>
      {children}
    </section>
  );
}
