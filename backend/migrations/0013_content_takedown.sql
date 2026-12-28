-- 0013_content_takedown.sql — batalkan posting terjadwal & hapus postingan yang sudah terbit (keputusan user
-- 2026-12-28: cukup 1 orang admin/approver yang menekan konfirmasi; HANYA konten buatan sistem).
--
-- Hapus = aksi keluar → tetap lewat approval (payload action 'delete_media', ditulis api_role atas nama user yang
-- menekan tombol) + publish_jobs write-ahead + hanya ig-gateway yang memanggil DELETE ke Instagram.
-- Batal (belum terbit) tidak menyentuh Instagram: api boleh mengubah status konten SCHEDULED → CANCELLED saja.
--
-- Komentar → DM otomatis (keputusan user 2026-12-28): balasan komentar dikirim sebagai Private Reply
-- (action 'private_reply', DM ke pemberi komentar) TANPA approval Telegram. Pertanyaan umum: jalur autopilot
-- (cek kode + verifier + cek ulang api). Penting/berisiko: teks serah-terima tetap (konstanta di kode, dicek api).
-- Spam: diabaikan. Sakelar darurat terpisah dari autopilot DM: autopilot_settings.comments_auto.

ALTER TABLE publish_jobs DROP CONSTRAINT IF EXISTS publish_jobs_action_check;
ALTER TABLE publish_jobs ADD CONSTRAINT publish_jobs_action_check
    CHECK (action IN ('publish_post', 'reply_comment', 'send_dm', 'delete_media', 'private_reply'));
ALTER TABLE publish_jobs DROP CONSTRAINT IF EXISTS publish_jobs_send_state_check;
ALTER TABLE publish_jobs ADD CONSTRAINT publish_jobs_send_state_check
    CHECK (send_state IN ('PENDING_SEND', 'CONTAINER_CREATED', 'QUOTA_WAIT', 'PUBLISHED', 'SENT', 'FAILED',
                          'SEND_UNKNOWN', 'DELETED'));

GRANT UPDATE (status) ON content_items TO api_role;

-- api_role hanya boleh SCHEDULED → CANCELLED. Worker yang mengambil konten untuk diposting memakai
-- UPDATE ... WHERE status IN ('SCHEDULED','PUBLISHING'), jadi batal dan posting tidak bisa terjadi bersamaan.
CREATE OR REPLACE FUNCTION content_items_api_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
        RETURN NEW;
    END IF;
    IF ara_is('api_role') AND NOT (OLD.status = 'SCHEDULED' AND NEW.status = 'CANCELLED') THEN
        RAISE EXCEPTION 'api hanya boleh membatalkan konten SCHEDULED (status sekarang %)', OLD.status
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER content_items_api_guard BEFORE UPDATE ON content_items
    FOR EACH ROW EXECUTE FUNCTION content_items_api_guard();

ALTER TABLE autopilot_settings ADD COLUMN IF NOT EXISTS comments_auto boolean NOT NULL DEFAULT true;
