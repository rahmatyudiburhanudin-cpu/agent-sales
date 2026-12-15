-- 0008_knowledge_hash.sql — `kb sync` (§6.6) mendeteksi perubahan knowledge lewat hash isi.
-- pricing_sha256: hash file harga (selalu material; --minor ditolak bila berubah).
ALTER TABLE knowledge_versions ADD COLUMN pack_sha256 text;
ALTER TABLE knowledge_versions ADD COLUMN pricing_sha256 text;
