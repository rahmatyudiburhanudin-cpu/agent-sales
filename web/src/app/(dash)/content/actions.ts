"use server";

// Batalkan posting terjadwal / hapus postingan terbit. api memeriksa role, status, dan bahwa konten buatan sistem.
import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api";

export type ContentActionState = { ok: boolean; error?: string } | null;

async function run(path: string): Promise<ContentActionState> {
  const r = await apiMutate<unknown>("POST", path, {});
  revalidatePath("/content");
  revalidatePath("/");
  return r.ok ? { ok: true } : { ok: false, error: r.error };
}

export async function cancelContentAction(id: number): Promise<ContentActionState> {
  if (!Number.isInteger(id) || id <= 0) return { ok: false, error: "BAD_REQUEST" };
  return run(`/v1/content/${id}/cancel`);
}

export async function deleteContentAction(id: number): Promise<ContentActionState> {
  if (!Number.isInteger(id) || id <= 0) return { ok: false, error: "BAD_REQUEST" };
  return run(`/v1/content/${id}/delete`);
}
