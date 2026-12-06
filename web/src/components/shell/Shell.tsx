"use client";
import { useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import ChatPanel from "@/components/chat/ChatPanel";
import { ShellProvider, useShell } from "./ShellContext";
import { TopBar } from "./Nav";
import { StatusBar } from "./StatusBar";
import { NetworkBanner } from "./NetworkBanner";
import { KillBanner } from "./KillSwitch";

function Frame({ children }: { children: ReactNode }) {
  const [chatOpen, setChatOpen] = useState(false);
  const { status } = useShell();
  const mainnet = status?.network === "mainnet";
  return (
    <div className={`flex min-h-screen flex-col ${mainnet ? "border-t-8 border-red-600" : ""}`}>
      <NetworkBanner />
      <KillBanner />
      <TopBar chatOpen={chatOpen} onToggleChat={() => setChatOpen((o) => !o)} />
      <StatusBar />
      <div className="flex min-h-0 flex-1">
        <main className="min-w-0 flex-1 p-3">{children}</main>
        {chatOpen && (
          <aside id="chat-drawer" aria-label="Chat copilot" className="sticky top-0 h-screen w-[380px] shrink-0 overflow-y-auto border-l border-zinc-800 bg-zinc-950">
            <ChatPanel />
          </aside>
        )}
      </div>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const bare = path === "/login";
  return (
    <ShellProvider enabled={!bare}>
      {bare ? children : <Frame>{children}</Frame>}
    </ShellProvider>
  );
}
