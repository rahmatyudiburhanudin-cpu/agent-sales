import { Card, PageHeader } from "@/components/ui";
import { getMe } from "@/lib/api";

import PasswordForm from "./password-form";

const ROLE_LABEL = { admin: "Admin", approver: "Approver", viewer: "Viewer" } as const;

export default async function AccountPage() {
  const me = await getMe();
  return (
    <div className="space-y-6">
      <PageHeader title="Akun saya" />
      <Card className="max-w-md text-sm">
        <dl className="space-y-1.5 text-slate-600">
          <div className="flex justify-between gap-3">
            <dt className="text-slate-400">Nama</dt>
            <dd>{me.name}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-slate-400">Email</dt>
            <dd>{me.email}</dd>
          </div>
          <div className="flex justify-between gap-3">
            <dt className="text-slate-400">Role</dt>
            <dd>{ROLE_LABEL[me.role]}</dd>
          </div>
        </dl>
        <p className="mt-3 text-xs text-slate-400">Nama, email, dan role diubah oleh admin di menu Users.</p>
      </Card>
      <PasswordForm />
    </div>
  );
}
