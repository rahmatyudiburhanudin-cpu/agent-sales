-- 0009_brief_read_images.sql — dua mode brief bergambar: tempel saja (default) atau AI membaca foto dulu.
ALTER TABLE briefs ADD COLUMN read_images boolean NOT NULL DEFAULT false;
