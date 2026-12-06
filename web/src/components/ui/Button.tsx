import type { ButtonHTMLAttributes } from "react";
import { cn } from "./cn";

type Variant = "default" | "primary" | "danger" | "ghost";
const variants: Record<Variant, string> = {
  default: "border-zinc-600 bg-zinc-800 text-zinc-100 hover:bg-zinc-700",
  primary: "border-sky-600 bg-sky-700 text-white hover:bg-sky-600",
  danger: "border-red-600 bg-red-700 text-white hover:bg-red-600",
  ghost: "border-transparent bg-transparent text-zinc-300 hover:bg-zinc-800",
};
export function Button({ variant = "default", size = "md", className, type = "button", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md" }) {
  return (
    <button
      type={type}
      className={cn(
        "inline-flex items-center justify-center gap-1 rounded border font-medium disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "px-2 py-0.5 text-xs" : "px-3 py-1 text-sm",
        variants[variant], className,
      )}
      {...rest}
    />
  );
}
