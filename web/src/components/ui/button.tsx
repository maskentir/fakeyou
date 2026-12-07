import * as React from "react"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "cn"
import { Slot } from "radix-ui"

const buttonVariants = cva(
  "group/button inline-flex shrink-0 items-center justify-center rounded-md border-[3px] border-ink font-display text-sm tracking-wide whitespace-nowrap uppercase shadow-comic-sm transition-[transform,box-shadow] duration-150 motion-reduce:transition-none ease-(--ease-kinetic) outline-none select-none hover:-translate-x-px hover:-translate-y-px hover:shadow-comic focus-visible:ring-3 focus-visible:ring-ring/60 active:translate-x-[3px] active:translate-y-[3px] active:shadow-none disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-lime text-ink",
        outline: "bg-paper text-ink",
        secondary: "bg-ink text-lime",
        ghost:
          "border-transparent bg-transparent shadow-none hover:translate-0 hover:bg-shade hover:shadow-none active:translate-0",
        destructive: "bg-red text-paper",
        link: "border-transparent bg-transparent text-ink underline-offset-4 shadow-none hover:translate-0 hover:underline hover:shadow-none active:translate-0",
      },
      size: {
        default: "h-9 gap-1.5 px-3",
        xs: "h-7 gap-1 px-2 text-xs [&_svg:not([class*='size-'])]:size-3",
        sm: "h-8 gap-1 px-2.5 text-xs [&_svg:not([class*='size-'])]:size-3.5",
        lg: "h-11 gap-2 px-5 text-base",
        icon: "size-9",
        "icon-xs": "size-7 [&_svg:not([class*='size-'])]:size-3",
        "icon-sm": "size-8",
        "icon-lg": "size-11",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

function Button({
  className,
  variant = "default",
  size = "default",
  asChild = false,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean
  }) {
  const Comp = asChild ? Slot.Root : "button"

  return (
    <Comp
      data-slot="button"
      data-variant={variant}
      data-size={size}
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  )
}

export { Button, buttonVariants }
