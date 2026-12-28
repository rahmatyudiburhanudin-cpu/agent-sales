import { notFound } from "next/navigation";

import { PageHeader } from "@/components/ui";
import { apiGet, getMe } from "@/lib/api";

import type { AdminUser } from "./actions";
import { CreateUserForm, UserRow } from "./user-ui";

export default async function UsersPage() {
  const me = await getMe();
  if (me.role !== "admin") notFound(); // halaman khusus admin (api juga menolak role lain)
  const { items } = await apiGet<{ items: AdminUser[] }>("/v1/admin/users");

  return (
    <div className="space-y-6">
      <PageHeader
        title="Users"
        desc="Tambah akun dashboard dan atur role. Admin: semua akses · Approver: setujui & kelola lead · Viewer: hanya melihat."
      />
      <CreateUserForm />
      <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white">
        <table className="w-full min-w-[42rem] text-sm">
          <thead className="bg-slate-50 text-left text-xs text-slate-500">
            <tr>
              <th className="px-4 py-2.5 font-medium">User</th>
              <th className="px-4 py-2.5 font-medium">Role</th>
              <th className="px-4 py-2.5 font-medium">Telegram ID</th>
              <th className="px-4 py-2.5 font-medium">Status</th>
              <th className="px-4 py-2.5" />
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {items.map((u) => (
              <UserRow key={u.id} u={u} isSelf={u.id === me.id} />
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-slate-400">
        Telegram ID diperlukan agar user bisa memakai bot (cari lewat @userinfobot). Perubahan role langsung berlaku.
      </p>
    </div>
  );
}
