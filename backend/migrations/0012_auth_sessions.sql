-- 0012_auth_sessions.sql — Login dashboard (ARCHITECTURE §7 Login, §8.4 Auth).
-- Access token = JWT HS256 berumur pendek (stateless). Refresh token = acak, disimpan sebagai HASH sha256,
-- dirotasi setiap dipakai. Satu "family" = satu login; refresh token lama yang dipakai ulang (tanda dicuri)
-- mencabut seluruh family. Logout/nonaktifkan user mencabut sesi.

CREATE TABLE auth_sessions (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id      bigint NOT NULL REFERENCES users(id),
    family_id    uuid NOT NULL,
    refresh_hash bytea NOT NULL UNIQUE,
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    rotated_at   timestamptz,          -- sudah ditukar dengan token baru (dipakai ulang → curi)
    revoked_at   timestamptz
);
CREATE INDEX auth_sessions_family ON auth_sessions (family_id);
CREATE INDEX auth_sessions_user ON auth_sessions (user_id) WHERE revoked_at IS NULL;

-- Pembatas tebak password: hanya hash email (bukan email asli) + waktu. Dibaca untuk menghitung
-- kegagalan 15 menit terakhir. Pembersihan baris lama: belum (dicatat di PROGRESS.md).
CREATE TABLE auth_login_failures (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email_hash bytea NOT NULL,
    at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX auth_login_failures_lookup ON auth_login_failures (email_hash, at);

GRANT SELECT, INSERT ON auth_sessions TO api_role;
GRANT UPDATE (rotated_at, revoked_at) ON auth_sessions TO api_role;
GRANT SELECT, INSERT ON auth_login_failures TO api_role;
