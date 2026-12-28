import "server-only";

import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";
import { cache } from "react";

import { ACCESS_COOKIE, apiHeaders, apiUrl } from "./session";
import type { Me } from "./types";

const TIMEOUT_MS = 10_000;

async function accessToken(): Promise<string | undefined> {
  return (await cookies()).get(ACCESS_COOKIE)?.value;
}

/** GET ke api atas nama user yang login (server component).
 *  401 → sesi dicabut → hapus cookie & ke /login · 404 → halaman not-found · lainnya → error boundary. */
export async function apiGet<T>(path: string): Promise<T> {
  const token = await accessToken();
  if (!token) redirect("/login");
  let r: Response;
  try {
    r = await fetch(apiUrl(path), {
      headers: apiHeaders({ authorization: `Bearer ${token}` }),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (e) {
    throw new Error(
      e instanceof Error && e.name === "TimeoutError" ? "API_TIMEOUT" : "API_UNAVAILABLE",
    );
  }
  if (r.status === 401) redirect("/api/auth/expired");
  if (r.status === 404) notFound();
  if (!r.ok) throw new Error(`API_ERROR_${r.status}`);
  return (await r.json()) as T;
}

export type MutateResult<T> = { ok: true; data: T } | { ok: false; status: number; error: string; detail?: unknown };

/** POST/PATCH dari server action. Tidak melempar: error api dikembalikan agar bisa ditampilkan di form. */
export async function apiMutate<T>(method: "POST" | "PATCH", path: string, body: unknown): Promise<MutateResult<T>> {
  const token = await accessToken();
  if (!token) return { ok: false, status: 401, error: "SESSION_EXPIRED" };
  let r: Response;
  try {
    r = await fetch(apiUrl(path), {
      method,
      headers: apiHeaders({ authorization: `Bearer ${token}`, "content-type": "application/json" }),
      body: JSON.stringify(body),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    return { ok: false, status: 503, error: "API_UNAVAILABLE" };
  }
  if (r.ok) return { ok: true, data: (await r.json()) as T };
  const j = (await r.json().catch(() => ({}))) as { detail?: { error?: string; detail?: unknown } | string };
  const d = typeof j.detail === "object" && j.detail ? j.detail : {};
  return {
    ok: false,
    status: r.status,
    error: r.status === 401 ? "SESSION_EXPIRED" : r.status === 403 ? "FORBIDDEN_ROLE" : (d.error ?? "API_ERROR"),
    detail: d.detail,
  };
}

/** Dipanggil layout DAN halaman; `cache` membuat api hanya dipanggil sekali per request. */
export const getMe = cache((): Promise<Me> => apiGet<Me>("/v1/me"));
