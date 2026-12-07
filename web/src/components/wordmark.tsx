export function Wordmark({ className = "" }: { className?: string }) {
  return (
    <span
      className={`font-display text-2xl tracking-tight uppercase ${className}`}
      style={{ textShadow: "3px 3px 0 var(--red)" }}
    >
      Fake
      <span className="text-red" style={{ textShadow: "3px 3px 0 var(--ink)" }}>
        you
      </span>
    </span>
  );
}
