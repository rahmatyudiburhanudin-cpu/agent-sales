-- 0016_deletion_reminders.sql — (1) callback penghapusan data Meta diproses sungguhan (§5.2, syarat App Review); (2) pengingat approval.
-- Alur: webhook-receiver → stream meta_events (kind=data_deletion) → worker mencatat permintaan di sini
-- → worker (sebagai app_retention) menganonimkan lead yang identitasnya cocok → status COMPLETED.
-- Halaman /data-deletion?code=… (api) menampilkan status dari tabel ini.
-- ID pengguna Meta TIDAK disimpan mentah: hanya sha256 hex (cukup untuk mencocokkan lead_identities).

CREATE TABLE data_deletion_requests (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code            text NOT NULL UNIQUE CHECK (code ~ '^[0-9a-f]{16}$'),
    user_id_sha256  text NOT NULL CHECK (user_id_sha256 ~ '^[0-9a-f]{64}$'),
    status          text NOT NULL DEFAULT 'RECEIVED' CHECK (status IN ('RECEIVED', 'COMPLETED')),
    leads_anonymized integer NOT NULL DEFAULT 0,
    received_at     timestamptz NOT NULL DEFAULT now(),
    completed_at    timestamptz,
    CHECK ((status = 'COMPLETED') = (completed_at IS NOT NULL))
);
CREATE INDEX data_deletion_requests_open ON data_deletion_requests (id) WHERE status = 'RECEIVED';

GRANT SELECT, INSERT ON data_deletion_requests TO worker_role;
GRANT SELECT ON data_deletion_requests TO api_role, retention_role;
GRANT UPDATE (status, leads_anonymized, completed_at) ON data_deletion_requests TO retention_role;

-- Pengingat approval (ARCHITECTURE.md §7): sisa < 2 jam dan masih PENDING → satu kali notifikasi Telegram ulang
-- (dengan tombol). Tabel terpisah supaya worker tidak perlu hak UPDATE pada approvals.
CREATE TABLE approval_reminders (
    approval_id bigint PRIMARY KEY REFERENCES approvals(id) ON DELETE CASCADE,
    sent_at     timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON approval_reminders TO worker_role;
