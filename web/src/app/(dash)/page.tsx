import { getMe } from "@/lib/api";

export default async function Home() {
  const me = await getMe();
  return (
    <div>
      <h1 className="text-xl font-semibold">Halo, {me.name}</h1>
      <p className="mt-2 text-sm text-slate-600">
        Approval utama tetap lewat Telegram. Halaman Approvals, Leads, dan Content sedang dibangun.
      </p>
    </div>
  );
}
