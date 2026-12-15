-- 0007_cost_settings.sql — pengaturan biaya yang bisa diubah admin tanpa deploy (§6.2, §6.8).
-- fx_markup: markup kurs USD→IDR (default 0,03). Hanya cost-gateway yang menulis (lewat endpoint admin + audit_log).
CREATE TABLE cost_settings (
    key        text PRIMARY KEY CHECK (key IN ('fx_markup')),
    value      numeric(8,4) NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO cost_settings (key, value) VALUES ('fx_markup', 0.03);

GRANT SELECT, INSERT, UPDATE ON cost_settings TO costgw_role;
GRANT SELECT ON cost_settings TO api_role;
