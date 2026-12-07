export function LiveBars() {
  return (
    <span className="inline-flex items-end gap-0.5" aria-hidden="true">
      {[8, 14, 10, 16].map((height, index) => (
        <span
          key={height}
          className="w-1 origin-bottom rounded-full bg-current motion-safe:animate-pulse-bar"
          style={{ height, animationDelay: `${index * -0.2}s` }}
        />
      ))}
    </span>
  );
}
