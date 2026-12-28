"use client";

import { useActionState, useState, useTransition } from "react";

import {
  createUserAction,
  resetPasswordAction,
  updateUserAction,
  type AdminUser,
  type UserActionState,
} from "./actions";

const ROLES = [
  { value: "admin", label: "Admin", hint: "semua akses, termasuk kelola user & budget" },
  { value: "approver", label: "Approver", hint: "setujui konten/balasan, kelola lead" },
  { value: "viewer", label: "Viewer", hint: "hanya melihat" },
] as const;

const ERRORS: Record<string, string> = {
  EMAIL_TAKEN: "Email sudah dipakai user lain.",
  TELEGRAM_TAKEN: "Telegram ID sudah dipakai user lain.",
  BAD_EMAIL: "Format email tidak valid.",
  BAD_ROLE: "Role tidak dikenal.",
  BAD_TELEGRAM: "Telegram ID harus angka.",
  CANNOT_DEMOTE_SELF: "Kamu tidak bisa menurunkan role atau menonaktifkan akunmu sendiri.",
  LAST_ADMIN: "Harus ada minimal satu admin aktif.",
  FORBIDDEN_ROLE: "Hanya admin yang bisa mengelola user.",
  SESSION_EXPIRED: "Sesi habis. Muat ulang halaman.",
  API_UNAVAILABLE: "Server sedang tidak bisa dihubungi.",
};
const errText = (e?: string) => ERRORS[e ?? ""] ?? `Gagal: ${e}`;

/** Password baru — tampil SEKALI. */
function PasswordBox({ email, password, onClose }: { email: string; password: string; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm">
      <p className="font-medium text-amber-900">Password untuk {email} — simpan sekarang, tidak ditampilkan lagi</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <code className="rounded-md bg-white px-3 py-1.5 font-mono text-base text-slate-900 ring-1 ring-amber-200">
          {password}
        </code>
        <button
          onClick={() => {
            navigator.clipboard.writeText(password).then(() => setCopied(true));
          }}
          className="rounded-lg bg-slate-900 px-3 py-1.5 text-white hover:bg-slate-800"
        >
          {copied ? "Tersalin ✓" : "Salin"}
        </button>
        <button onClick={onClose} className="rounded-lg px-3 py-1.5 text-slate-600 hover:bg-amber-100">
          Sudah disimpan
        </button>
      </div>
      <p className="mt-2 text-xs text-amber-800">Kirim ke orangnya lewat jalur pribadi (bukan grup). Login di halaman /login.</p>
    </div>
  );
}

export function CreateUserForm() {
  const [state, action, pending] = useActionState<UserActionState, FormData>(createUserAction, null);
  const [hidden, setHidden] = useState<string | null>(null);
  const showPw = state?.ok && state.password && hidden !== state.password;
  const input = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900";
  return (
    <div className="space-y-3">
      <form action={action} className="grid gap-3 rounded-xl border border-slate-200 bg-white p-4 sm:grid-cols-2 lg:grid-cols-5">
        <label className="text-sm text-slate-600 lg:col-span-1">
          Nama
          <input name="name" required maxLength={80} className={input} />
        </label>
        <label className="text-sm text-slate-600 lg:col-span-1">
          Email
          <input name="email" type="email" required className={input} />
        </label>
        <label className="text-sm text-slate-600">
          Role
          <select name="role" defaultValue="approver" className={input + " bg-white"}>
            {ROLES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm text-slate-600">
          Telegram ID <span className="text-slate-400">(opsional)</span>
          <input name="telegram_user_id" inputMode="numeric" placeholder="mis. 6119971404" className={input} />
        </label>
        <div className="flex items-end">
          <button
            type="submit"
            disabled={pending}
            className="w-full rounded-lg bg-slate-900 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-60"
          >
            {pending ? "Membuat…" : "+ Tambah user"}
          </button>
        </div>
      </form>
      {state && !state.ok && <p className="text-sm text-red-700">{errText(state.error)}</p>}
      {showPw && <PasswordBox email={state.email!} password={state.password!} onClose={() => setHidden(state.password!)} />}
    </div>
  );
}

export function UserRow({ u, isSelf }: { u: AdminUser; isSelf: boolean }) {
  const [pending, start] = useTransition();
  const [res, setRes] = useState<UserActionState>(null);

  function run(fn: () => Promise<UserActionState>, confirmMsg?: string) {
    if (confirmMsg && !confirm(confirmMsg)) return;
    setRes(null);
    start(async () => setRes(await fn()));
  }

  return (
    <>
      <tr className={u.active ? "" : "bg-slate-50 text-slate-400"}>
        <td className="px-4 py-2.5">
          <p className="font-medium text-slate-900">
            {u.name} {isSelf && <span className="text-xs font-normal text-slate-400">(kamu)</span>}
          </p>
          <p className="text-xs text-slate-500">{u.email}</p>
        </td>
        <td className="px-4 py-2.5">
          <select
            value={u.role}
            disabled={pending || isSelf}
            title={isSelf ? "Role sendiri tidak bisa diubah" : undefined}
            onChange={(e) => run(() => updateUserAction(u.id, { role: e.target.value }), `Ubah role ${u.name} menjadi ${e.target.value}?`)}
            className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm text-slate-900 disabled:opacity-60"
          >
            {ROLES.map((r) => (
              <option key={r.value} value={r.value}>
                {r.label}
              </option>
            ))}
          </select>
        </td>
        <td className="px-4 py-2.5 text-sm text-slate-600">{u.telegram_user_id ?? <span className="text-slate-400">—</span>}</td>
        <td className="px-4 py-2.5">
          <span
            className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${u.active ? "bg-emerald-50 text-emerald-800 ring-emerald-200" : "bg-slate-100 text-slate-600 ring-slate-200"}`}
          >
            {u.active ? "Aktif" : "Nonaktif"}
          </span>
        </td>
        <td className="px-4 py-2.5 text-right">
          <div className="flex justify-end gap-2">
            {!isSelf && (
              <button
                disabled={pending}
                onClick={() =>
                  run(
                    () => updateUserAction(u.id, { active: !u.active }),
                    u.active ? `Nonaktifkan ${u.name}? Semua sesinya langsung diputus.` : `Aktifkan kembali ${u.name}?`,
                  )
                }
                className="rounded-lg px-2.5 py-1 text-sm ring-1 ring-inset ring-slate-300 hover:bg-slate-50 disabled:opacity-60"
              >
                {u.active ? "Nonaktifkan" : "Aktifkan"}
              </button>
            )}
            <button
              disabled={pending}
              onClick={() =>
                run(() => resetPasswordAction(u.id), `Buat password baru untuk ${u.name}? Password lama & semua sesinya tidak berlaku lagi.`)
              }
              className="rounded-lg px-2.5 py-1 text-sm ring-1 ring-inset ring-slate-300 hover:bg-slate-50 disabled:opacity-60"
            >
              Reset password
            </button>
          </div>
        </td>
      </tr>
      {(res?.password || (res && !res.ok)) && (
        <tr>
          <td colSpan={5} className="px-4 pb-3">
            {res?.password ? (
              <PasswordBox email={res.email!} password={res.password} onClose={() => setRes(null)} />
            ) : (
              <p className="text-sm text-red-700">{errText(res?.error)}</p>
            )}
          </td>
        </tr>
      )}
    </>
  );
}
