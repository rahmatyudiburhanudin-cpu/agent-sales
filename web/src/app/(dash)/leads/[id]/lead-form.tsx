"use client";

import { useActionState } from "react";

import { ERROR_TEXT, STAGE_LABEL } from "@/lib/format";
import type { Assignable, LeadStage } from "@/lib/types";

import { updateLeadAction, type LeadActionState } from "../actions";

const STAGES: LeadStage[] = ["NEW", "ENGAGED", "QUALIFIED", "NURTURING", "WON", "LOST"];

export default function LeadForm({
  leadId,
  stage,
  assignedTo,
  users,
}: {
  leadId: number;
  stage: LeadStage;
  assignedTo: number | null;
  users: Assignable[];
}) {
  const [state, action, pending] = useActionState<LeadActionState, FormData>(updateLeadAction, null);
  return (
    <form action={action} className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-sm">
      <h2 className="font-medium text-slate-900">Kelola lead</h2>
      <input type="hidden" name="lead_id" value={leadId} />
      <label className="block text-slate-600">
        Stage
        <select
          name="stage"
          defaultValue={stage}
          className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2 py-1.5 text-slate-900"
        >
          {STAGES.map((s) => (
            <option key={s} value={s}>
              {STAGE_LABEL[s]}
            </option>
          ))}
        </select>
      </label>
      <label className="block text-slate-600">
        Ditugaskan ke
        <select
          name="assigned_to"
          defaultValue={assignedTo ?? ""}
          className="mt-1 w-full rounded-md border border-slate-300 bg-white px-2 py-1.5 text-slate-900"
        >
          <option value="">— belum ada —</option>
          {users.map((u) => (
            <option key={u.id} value={u.id}>
              {u.name}
            </option>
          ))}
        </select>
      </label>
      <button
        type="submit"
        disabled={pending}
        className="w-full rounded-md bg-slate-900 px-3 py-2 font-medium text-white hover:bg-slate-800 disabled:opacity-60"
      >
        {pending ? "Menyimpan…" : "Simpan"}
      </button>
      {state?.ok && <p className="text-emerald-700">Tersimpan.</p>}
      {state && !state.ok && (
        <p role="alert" className="rounded-md bg-red-50 px-3 py-2 text-red-700">
          {ERROR_TEXT[state.error ?? ""] ?? `Gagal: ${state.error}`}
        </p>
      )}
    </form>
  );
}
