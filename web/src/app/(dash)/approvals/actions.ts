"use server";

// Server Actions: Next memeriksa Origin otomatis (proteksi CSRF bawaan). Keputusan diteruskan ke api dengan
// access token user; api yang memeriksa role, status, hash_prefix, dan HMAC isi.
import { revalidatePath } from "next/cache";

import { apiMutate } from "@/lib/api";
import type { ApprovalDetail } from "@/lib/types";

export type ActionState = { ok: boolean; error?: string; detail?: unknown; newId?: number } | null;

export async function decideAction(
  approvalId: number,
  hashPrefix: string,
  decision: "approve" | "reject" | "revise",
  note: string | null,
): Promise<ActionState> {
  const r = await apiMutate<ApprovalDetail>("POST", `/v1/approvals/${approvalId}/decide`, {
    decision,
    hash_prefix: hashPrefix,
    note: note?.trim() || null,
  });
  revalidatePath("/approvals");
  revalidatePath(`/approvals/${approvalId}`);
  return r.ok ? { ok: true } : { ok: false, error: r.error, detail: r.detail };
}

export async function editApproveAction(approvalId: number, hashPrefix: string, text: string): Promise<ActionState> {
  const r = await apiMutate<ApprovalDetail>("POST", `/v1/approvals/${approvalId}/edit-approve`, {
    hash_prefix: hashPrefix,
    text,
  });
  revalidatePath("/approvals");
  revalidatePath(`/approvals/${approvalId}`);
  return r.ok ? { ok: true, newId: r.data.id } : { ok: false, error: r.error, detail: r.detail };
}
