const WORDS = ["Join", "Listen", "Judge", "Speak", "Remember", "Debrief", "Record the decision"];

export function Marquee() {
  const run = WORDS.map((word) => `${word.toUpperCase()}   ✶   `).join("");
  return (
    <div className="overflow-hidden bg-ink py-1.5" aria-hidden="true">
      <p className="motion-safe:animate-[marquee_46s_linear_infinite] font-mono text-sm font-extrabold tracking-[0.2em] whitespace-pre text-cream">
        {run.repeat(4)}
      </p>
    </div>
  );
}
