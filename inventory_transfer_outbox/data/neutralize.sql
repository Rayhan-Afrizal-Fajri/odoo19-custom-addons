-- Inventory Transfer Outbox: jangan pernah mengirim ke endpoint produksi
-- dari database hasil neutralize (staging/dev).

-- matikan flag aktif
INSERT INTO ir_config_parameter (key, value)
VALUES ('inventory_transfer_outbox.active', 'False')
    ON CONFLICT (key) DO
       UPDATE SET value = 'False';

-- kosongkan endpoint dan token
DELETE FROM ir_config_parameter
 WHERE key IN ('inventory_transfer_outbox.endpoint_url',
               'inventory_transfer_outbox.token');
