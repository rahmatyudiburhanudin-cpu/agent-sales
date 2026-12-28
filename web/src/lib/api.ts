import "server-only";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { ACCESS_COOKIE, apiUrl, type User } from "./session";

/** GET ke api atas nama user yang login (server component). 401 → sesi dicabut → hapus cookie & ke /login. */
export async function apiGet<T>(path: string): Promise<T> {
  const token = (await cookies()).get(ACCESS_COOKIE)?.value;
  if (!token) redirect("/login");
  const r = await fetch(apiUrl(path), {
    headers: { authorization: `Bearer ${token}` },
    cache: "no-store",
  });
  if (r.status === 401) redirect("/api/auth/expired");
  if (!r.ok) throw new Error(`api ${path} → ${r.status}`);
  return (await r.json()) as T;
}

export function getMe(): Promise<User> {
  return apiGet<User>("/v1/me");
}
