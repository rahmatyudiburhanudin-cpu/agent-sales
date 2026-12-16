-- 0010_iggw_register_account.sql — Unified login: ID akun IG baru diketahui SETELAH admin login & memilih akun
-- di dialog Meta, jadi ig-gateway (pemegang token) yang mendaftarkan baris ig_accounts saat OAuth selesai.
-- Hanya INSERT + ubah username/login_path; tidak bisa menghapus atau memindah brand.
GRANT INSERT ON ig_accounts TO iggw_role;
GRANT UPDATE (username, login_path) ON ig_accounts TO iggw_role;
GRANT SELECT ON brands TO iggw_role;   -- memilih brand tunggal saat mendaftarkan akun
