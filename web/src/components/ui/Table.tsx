import type { ReactNode } from "react";
import { cn } from "./cn";

export function Table({ children, className, caption }: { children: ReactNode; className?: string; caption?: string }) {
  return (
    <div className="overflow-x-auto">
      <table className={cn("w-full border-collapse text-sm", className)}>
        {caption && <caption className="sr-only">{caption}</caption>}
        {children}
      </table>
    </div>
  );
}
export const THead = ({ children }: { children: ReactNode }) => (
  <thead className="border-b border-zinc-800 text-left text-[11px] uppercase tracking-wider text-zinc-500">{children}</thead>
);
export const TBody = ({ children }: { children: ReactNode }) => <tbody className="divide-y divide-zinc-800/70">{children}</tbody>;
export const TR = ({ children, className }: { children: ReactNode; className?: string }) => (
  <tr className={cn("hover:bg-zinc-800/40", className)}>{children}</tr>
);
export const TH = ({ children, right, className }: { children?: ReactNode; right?: boolean; className?: string }) => (
  <th scope="col" className={cn("px-2 py-1.5 font-medium", right && "text-right", className)}>{children}</th>
);
export const TD = ({ children, right, num, className, colSpan }: {
  children?: ReactNode; right?: boolean; num?: boolean; className?: string; colSpan?: number;
}) => (
  <td colSpan={colSpan} className={cn("px-2 py-1.5", (right || num) && "text-right", num && "num", className)}>{children}</td>
);
