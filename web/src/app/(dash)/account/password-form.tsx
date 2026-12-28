"use client";

import { useActionState, useRef, useEffect } from "react";

import { changePasswordAction, type PwState } from "./actions";

const ERRORS: Record<string, string> = {
  MISMATCH: "Konfirmasi password baru tidak sama.",
  WRONG_PASSWORD: "Password lama salah.",
  PASSWORD_TOO_SHORT: "Password baru minimal 10 karakter.",
  PASSWORD_WEAK: "Password tidak boleh sama dengan email.",
  SAME_PASSWORD: "Password baru harus berbeda dari password lama.",
  TOO_MANY_ATTEMPTS: "Terlalu banyak percobaan salah. Coba lagi dalam 15 menit.",
  SESSION_EXPIRED: "Sesi habis. Muat ulang halaman lalu coba lagi.",
  API_UNAVAILABLE: "Server sedang tidak bisa dihubungi.",
};

export default function PasswordForm() {
  const [state, action, pending] = useActionState<PwState, FormData>(changePasswordAction, null);
  const formRef = useRef<HTMLFormElement>(null);
  useEffect(() => {
    if (state?.ok) formRef.current?.reset();
  }, [state]);
  const input = "mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm text-slate-900";

  return (
    <form ref={formRef} action={action} className="max-w-md space-y-3 rounded-xl border border-slate-200 bg-white p-5">
      <h2 className="font-semibold text-slate-900">Ganti password</h2>
      <label className="block text-sm text-slate-600">
        Password lama
        <input name="current" type="password" autoComplete="current-password" required className={input} />
      </label>
      <label className="block text-sm text-slate-600">
        Password baru <span className="text-slate-400">(min. 10 karakter)</span>
        <input name="next" type="password" autoComplete="new-password" required minLength={10} className={input} />
      </label>
      <label className="block text-sm text-slate-600">
        Ulangi password baru
        <input name="confirm" type="password" autoComplete="new-password" required minLength={10} className={input} />
      </label>
      <button
        type="submit"
        disabled={pending}
        className="w-full rounded-lg bg-slate-900 px-3 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-60"
      >
        {pending ? "Menyimpan…" : "Simpan password baru"}
      </button>
      {state?.ok && (
        <p className="rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">
          Password diganti. Perangkat lain yang memakai akun ini sudah dikeluarkan.
        </p>
      )}
      {state && !state.ok && (
        <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">
          {ERRORS[state.error ?? ""] ?? `Gagal: ${state.error}`}
        </p>
      )}
    </form>
  );
}
