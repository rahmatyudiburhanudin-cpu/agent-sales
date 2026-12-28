import { clearSessionCookies, redirectTo } from "@/lib/session";

// Dipanggil (redirect) oleh server component saat api menjawab 401 untuk access token yang masih ada di
// cookie (mis. user dinonaktifkan / logout dari perangkat lain). Hanya menghapus cookie milik sendiri.
export function GET() {
  const res = redirectTo("/login");
  clearSessionCookies(res.cookies);
  return res;
}
