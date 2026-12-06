import { AdminScreen } from "@/components/admin/panels";

export default function AdminPage() {
  return (
    <main className="mx-auto max-w-[1280px] p-3 text-neutral-200">
      <h1 className="mb-2 text-lg font-semibold">Admin (operator)</h1>
      <AdminScreen />
    </main>
  );
}
