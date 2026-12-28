import { NextResponse, type NextRequest } from "next/server";

import {
  ACCESS_COOKIE,
  clearSessionCookies,
  REFRESH_COOKIE,
  refreshTokens,
  setSessionCookies,
} from "@/lib/session";

// Semua halaman butuh sesi kecuali /login. Access cookie berumur ±15 menit; bila sudah hilang tapi refresh
// cookie ada, token dirotasi di sini (server component tidak bisa menulis cookie).
export async function middleware(req: NextRequest) {
  const isLogin = req.nextUrl.pathname === "/login";
  const access = req.cookies.get(ACCESS_COOKIE)?.value;
  const refresh = req.cookies.get(REFRESH_COOKIE)?.value;

  if (access) {
    return isLogin ? NextResponse.redirect(new URL("/", req.url)) : NextResponse.next();
  }

  if (refresh) {
    const tokens = await refreshTokens(refresh);
    if (tokens) {
      // teruskan access token baru ke request ini juga, supaya server component langsung memakainya
      const headers = new Headers(req.headers);
      const others = (req.headers.get("cookie") ?? "")
        .split(";")
        .map((c) => c.trim())
        .filter((c) => c && !c.startsWith(`${ACCESS_COOKIE}=`) && !c.startsWith(`${REFRESH_COOKIE}=`));
      headers.set("cookie", [...others, `${ACCESS_COOKIE}=${tokens.access_token}`].join("; "));
      const res = isLogin
        ? NextResponse.redirect(new URL("/", req.url))
        : NextResponse.next({ request: { headers } });
      setSessionCookies(res.cookies, tokens);
      return res;
    }
  }

  if (isLogin) {
    const res = NextResponse.next();
    if (refresh) clearSessionCookies(res.cookies);
    return res;
  }
  const url = new URL("/login", req.url);
  if (req.nextUrl.pathname !== "/") url.searchParams.set("next", req.nextUrl.pathname);
  const res = NextResponse.redirect(url);
  if (refresh) clearSessionCookies(res.cookies);
  return res;
}

export const config = {
  // route handler auth, aset Next, dan file statis tidak melewati pemeriksaan sesi
  matcher: ["/((?!api/auth|_next/static|_next/image|favicon.ico).*)"],
};
