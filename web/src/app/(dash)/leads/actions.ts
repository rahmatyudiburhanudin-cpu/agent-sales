"use server";

import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api";
import type { LeadDetail } from "@/lib/types";

export type LeadActionState = { ok: boolean; error?: string } | null;

/** Form ubah stage / sales (useActionState). Nilai assigned_to "" = lepas penugasan. */
export async function updateLeadAction(_prev: LeadActionState, form: FormData): Promise<LeadActionState> {
  const id = Number(form.get("lead_id"));
  if (!Number.isInteger(id) || id <= 0) return { ok: false, error: "BAD_REQUEST" };
  const stage = String(form.get("stage") ?? "");
  const assigned = String(form.get("assigned_to") ?? "");
  const body: Record<string, unknown> = { stage };
  if (assigned === "") body.unassign = true;
  else body.assigned_to = Number(assigned);

  const r = await apiMutate<LeadDetail>("PATCH", `/v1/leads/${id}`, body);
  revalidatePath("/leads");
  revalidatePath(`/leads/${id}`);
  return r.ok ? { ok: true } : { ok: false, error: r.error };
}
