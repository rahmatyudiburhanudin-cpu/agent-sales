"use server";

// Ganti password sendiri. Sukses → api mencabut semua sesi lama & menerbitkan sesi baru; cookie perangkat ini
// diganti dengan token baru supaya tetap login (perangkat lain logout).
import { cookies } from "next/headers";

import { apiMutate } from "@/lib/api";
import { setSessionCookies, type TokenPair } from "@/lib/session";

export type PwState = { ok: boolean; error?: string } | null;

export async function changePasswordAction(_prev: PwState, form: FormData): Promise<PwState> {
  const current = String(form.get("current") ?? "");
  const next = String(form.get("next") ?? "");
  const confirm = String(form.get("confirm") ?? "");
  if (next !== confirm) return { ok: false, error: "MISMATCH" };
  const r = await apiMutate<TokenPair>("POST", "/v1/auth/change-password", {
    current_password: current,
    new_password: next,
  });
  if (!r.ok) return { ok: false, error: r.error };
  setSessionCookies(await cookies(), r.data);
  return { ok: true };
}
