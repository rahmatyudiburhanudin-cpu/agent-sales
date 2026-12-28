"use server";

// Kelola user (khusus admin). api memeriksa role admin + pengaman (tidak bisa menurunkan diri sendiri,
// minimal satu admin aktif). Password baru dikembalikan SEKALI ke browser admin dan tidak disimpan di web.
import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api";

export type AdminUser = {
  id: number;
  name: string;
  email: string;
  role: "admin" | "approver" | "viewer";
  telegram_user_id: number | null;
  active: boolean;
  created_at: string | null;
};

export type UserActionState = { ok: boolean; error?: string; password?: string; email?: string } | null;

export async function createUserAction(_prev: UserActionState, form: FormData): Promise<UserActionState> {
  const tg = String(form.get("telegram_user_id") ?? "").trim();
  if (tg && !/^\d{1,15}$/.test(tg)) return { ok: false, error: "BAD_TELEGRAM" };
  const r = await apiMutate<{ user: AdminUser; password: string }>("POST", "/v1/admin/users", {
    name: String(form.get("name") ?? "").trim(),
    email: String(form.get("email") ?? "").trim(),
    role: String(form.get("role") ?? ""),
    telegram_user_id: tg ? Number(tg) : null,
  });
  revalidatePath("/users");
  return r.ok ? { ok: true, password: r.data.password, email: r.data.user.email } : { ok: false, error: r.error };
}

export async function updateUserAction(
  id: number,
  patch: { role?: string; active?: boolean },
): Promise<UserActionState> {
  const r = await apiMutate<AdminUser>("PATCH", `/v1/admin/users/${id}`, patch);
  revalidatePath("/users");
  return r.ok ? { ok: true } : { ok: false, error: r.error };
}

export async function resetPasswordAction(id: number): Promise<UserActionState> {
  const r = await apiMutate<{ user: AdminUser; password: string }>("POST", `/v1/admin/users/${id}/reset-password`, {});
  revalidatePath("/users");
  return r.ok ? { ok: true, password: r.data.password, email: r.data.user.email } : { ok: false, error: r.error };
}
