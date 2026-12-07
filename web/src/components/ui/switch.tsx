"use client"

import * as React from "react"
import { cn } from "cn"
import { Switch as SwitchPrimitive } from "radix-ui"

function Switch({
  className,
  size = "default",
  ...props
}: React.ComponentProps<typeof SwitchPrimitive.Root> & {
  size?: "sm" | "default"
}) {
  return (
    <SwitchPrimitive.Root
      data-slot="switch"
      data-size={size}
      className={cn(
        "peer group/switch relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border-2 border-ink shadow-comic-sm transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/60 data-checked:bg-ink data-unchecked:bg-shade data-disabled:cursor-not-allowed data-disabled:opacity-50",
        className
      )}
      {...props}
    >
      <SwitchPrimitive.Thumb
        data-slot="switch-thumb"
        className="pointer-events-none block size-4 rounded-full border-2 border-ink transition-transform duration-150 ease-(--ease-kinetic) motion-reduce:transition-none data-checked:translate-x-[22px] data-checked:bg-lime data-unchecked:translate-x-0.5 data-unchecked:bg-paper"
      />
    </SwitchPrimitive.Root>
  )
}

export { Switch }
