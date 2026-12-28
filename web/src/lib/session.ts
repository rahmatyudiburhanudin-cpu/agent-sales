// Sesi dashboard (BFF). Token dari api disimpan di cookie HttpOnly milik web; browser tidak pernah
// melihat token (ARCHITECTURE §8.4). Dipakai oleh middleware (Edge) dan route handler/server component.

import { NextResponse } from "next/server";

const PROD = process.env.NODE_ENV === "production";

// Prefix __Host- = browser memaksa Secure + Path=/ + tanpa Domain (host-only), jadi cookie tidak ikut ke
// hooks.agentsales… / media.agentsales…. Tidak bisa dipakai di http://localhost saat dev.
export const ACCESS_COOKIE = PROD ? "__Host-ara_at" : "ara_at";
export const REFRESH_COOKIE = PROD ? "__Host-ara_rt" : "ara_rt";
export const REFRESH_MAX_AGE = 7 * 24 * 3600;

export function apiUrl(path: string): string {
  // URL api di jaringan internal (Railway: http://api.railway.internal:8000, server: http://api:8000).
  const base = process.env.API_URL ?? "http://127.0.0.1:8000";
  return base.replace(/\/$/, "") + path;
}

/** Header untuk setiap panggilan ke api. BFF_TOKEN hanya diperlukan bila web di-host di luar jaringan privat
 *  (mis. Vercel); api lalu menerima /v1/* dari internet hanya dengan token ini. Hanya dibaca di server. */
export function apiHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const h: Record<string, string> = { ...extra };
  if (process.env.BFF_TOKEN) h["x-bff-token"] = process.env.BFF_TOKEN;
  return h;
}

export type User = { id: number; name: string; email: string; role: "admin" | "approver" | "viewer" };

export type TokenPair = {
  access_token: string;
  refresh_token: string;
  expires_in: number;
  user: User;
};

type CookieSetter = {
  set: (name: string, value: string, opts: Record<string, unknown>) => unknown;
};

const base = { httpOnly: true, secure: PROD, sameSite: "lax" as const, path: "/" };

export function setSessionCookies(cookies: CookieSetter, t: TokenPair): void {
  // access cookie kedaluwarsa 30 dtk sebelum JWT → middleware me-refresh sebelum api menolak
  cookies.set(ACCESS_COOKIE, t.access_token, { ...base, maxAge: Math.max(t.expires_in - 30, 30) });
  cookies.set(REFRESH_COOKIE, t.refresh_token, { ...base, maxAge: REFRESH_MAX_AGE });
}

export function clearSessionCookies(cookies: CookieSetter): void {
  cookies.set(ACCESS_COOKIE, "", { ...base, maxAge: 0 });
  cookies.set(REFRESH_COOKIE, "", { ...base, maxAge: 0 });
}

export async function refreshTokens(refreshToken: string): Promise<TokenPair | null> {
  try {
    const r = await fetch(apiUrl("/v1/auth/refresh"), {
      method: "POST",
      headers: apiHeaders({ "content-type": "application/json" }),
      body: JSON.stringify({ refresh_token: refreshToken }),
      cache: "no-store",
    });
    return r.ok ? ((await r.json()) as TokenPair) : null;
  } catch {
    return null;
  }
}

/** Redirect dengan Location RELATIF. `req.url` di route handler memakai alamat bind server (mis. localhost:8080
 *  di container), bukan domain publik — URL absolut dari situ akan salah di balik proxy. */
export function redirectTo(path: string): NextResponse {
  return new NextResponse(null, { status: 303, headers: { location: path } });
}

/** POST dari halaman lain (CSRF): Origin wajib sama dengan host dashboard. SameSite=Lax lapis pertama. */
export function sameOrigin(req: Request): boolean {
  const origin = req.headers.get("origin");
  const host = req.headers.get("x-forwarded-host") ?? req.headers.get("host");
  if (!origin || !host) return false;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}
