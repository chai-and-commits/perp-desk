"use client";
import { Suspense, useRef } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { AuditTab, CostsTab, DecisionsTab, FillsTab, LatencyTab, OrdersTab, RunsTab } from "@/components/history/tabs";

const TABS = [
  { id: "runs", label: "Runs", C: RunsTab },
  { id: "decisions", label: "Decisions", C: DecisionsTab },
  { id: "orders", label: "Orders", C: OrdersTab },
  { id: "fills", label: "Fills", C: FillsTab },
  { id: "audit", label: "Audit trail", C: AuditTab },
  { id: "costs", label: "Costs", C: CostsTab },
  { id: "latency", label: "Latency", C: LatencyTab },
] as const;

function History() {
  const sp = useSearchParams();
  const router = useRouter();
  const path = usePathname();
  const cur = TABS.find((t) => t.id === sp.get("tab")) ?? TABS[0];
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const idx = TABS.findIndex((t) => t.id === cur.id);
  const go = (i: number) => {
    const j = (i + TABS.length) % TABS.length;
    router.replace(`${path}?tab=${TABS[j].id}`);
    refs.current[j]?.focus();
  };
  return (
    <main className="mx-auto max-w-[1280px] p-3 text-neutral-200">
      <h1 className="mb-2 text-lg font-semibold">History</h1>
      <div
        role="tablist"
        aria-label="History sections"
        className="flex flex-wrap border-b border-neutral-700"
        onKeyDown={(e) => {
          if (e.key === "ArrowRight") { e.preventDefault(); go(idx + 1); }
          else if (e.key === "ArrowLeft") { e.preventDefault(); go(idx - 1); }
          else if (e.key === "Home") { e.preventDefault(); go(0); }
          else if (e.key === "End") { e.preventDefault(); go(TABS.length - 1); }
        }}
      >
        {TABS.map((t, i) => (
          <button
            key={t.id}
            ref={(el) => { refs.current[i] = el; }}
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={t.id === cur.id}
            aria-controls="tabpanel"
            tabIndex={t.id === cur.id ? 0 : -1}
            onClick={() => router.replace(`${path}?tab=${t.id}`)}
            className={`px-3 py-1.5 text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-sky-400 ${t.id === cur.id ? "border-b-2 border-sky-400 font-semibold text-white" : "text-neutral-400 hover:text-neutral-200"}`}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="tabpanel" aria-labelledby={`tab-${cur.id}`} className="overflow-x-auto">
        <cur.C key={cur.id} />
      </div>
    </main>
  );
}

export default function Page() {
  return (
    <Suspense fallback={<p className="p-4 text-sm">Loading…</p>}>
      <History />
    </Suspense>
  );
}
