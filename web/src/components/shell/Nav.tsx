"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { post } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { useShell } from "./ShellContext";

const LINKS = [
  { href: "/", label: "Desk" },
  { href: "/runs", label: "Runs" },
  { href: "/approvals", label: "Approvals" },
  { href: "/history", label: "History" },
  { href: "/data", label: "Data" },
  { href: "/admin", label: "Admin" },
];

export function TopBar({ chatOpen, onToggleChat }: { chatOpen: boolean; onToggleChat: () => void }) {
  const path = usePathname();
  const router = useRouter();
  const { pending } = useShell();
  const logout = async () => {
    try { await post("/auth/logout"); } catch {}
    router.push("/login");
  };
  return (
    <header className="flex items-center gap-4 border-b border-zinc-800 bg-zinc-900 px-3 py-1.5">
      <Link href="/" className="text-sm font-bold tracking-tight text-zinc-100">perp-desk</Link>
      <nav aria-label="Main" className="flex items-center gap-1">
        {LINKS.map((l) => {
          const active = l.href === "/" ? path === "/" : path.startsWith(l.href);
          return (
            <Link key={l.href} href={l.href} aria-current={active ? "page" : undefined}
              className={`rounded px-2 py-1 text-sm ${active ? "bg-zinc-700 text-white" : "text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100"}`}>
              {l.label}
              {l.href === "/approvals" && pending != null && pending > 0 && (
                <span className="num ml-1.5 rounded bg-amber-500 px-1.5 text-[11px] font-bold text-black" aria-label={`${pending} pending`}>{pending}</span>
              )}
            </Link>
          );
        })}
      </nav>
      <div className="ml-auto flex items-center gap-2">
        <Button size="sm" onClick={onToggleChat} aria-expanded={chatOpen} aria-controls="chat-drawer">{chatOpen ? "Hide chat" : "Chat"}</Button>
        <Button size="sm" variant="ghost" onClick={logout}>Log out</Button>
      </div>
    </header>
  );
}
