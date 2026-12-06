-- Run this against the same selected database configured by BackEnd/.env DB_NAME.

-- =========================
-- 0) MATERIALS FIRST
-- =========================
INSERT INTO MATERIAL (materialID, metal, price) VALUES
('MT01', '14K Gold', 12.00),
('MT02', 'gold', 15.00),
('MT03', '14K Silver', 15.00),
('MT04', 'silver', 2.00),
('MT05', 'rose gold', 13.00)
ON DUPLICATE KEY UPDATE
metal=VALUES(metal),
price=VALUES(price);

-- =========================
-- 1) CHARMS
-- =========================
INSERT INTO CHARM (charmID, qty, price, color, design, photoURL) VALUES
('A001', 1, 63.21, 'Multicolor', 'shapes', '/images/Charms/colorful/A001.jpg'),
('A002', 1, 63.32, 'Multicolor', 'shapes', '/images/Charms/colorful/A002.jpg'),
('A003', 61, 60.29, 'Multicolor', 'shapes', '/images/Charms/colorful/A003.jpg'),
('A004', 46, 43.46, 'Multicolor', 'shapes', '/images/Charms/colorful/A004.jpg'),
('A005', 54, 66.20, 'Multicolor', 'shapes', '/images/Charms/colorful/A005.jpg'),
('A006', 101, 55.43, 'Multicolor', 'shapes', '/images/Charms/colorful/A006.jpg'),
('A007', 73, 56.01, 'Multicolor', 'shapes', '/images/Charms/colorful/A007.jpg'),
('A008', 90, 62.66, 'Multicolor', 'shapes', '/images/Charms/colorful/A008.jpg'),
('A009', 53, 66.46, 'Multicolor', 'shapes', '/images/Charms/colorful/A009.jpg'),
('A010', 38, 52.83, 'Multicolor', 'shapes', '/images/Charms/colorful/A010.jpg'),
('A011', 75, 49.41, 'Multicolor', 'shapes', '/images/Charms/colorful/A011.jpg'),
('A012', 100, 43.16, 'Multicolor', 'shapes', '/images/Charms/colorful/A012.jpg'),
('A013', 71, 67.33, 'Multicolor', 'shapes', '/images/Charms/colorful/A013.jpg'),
('A014', 105, 64.67, 'Multicolor', 'shapes', '/images/Charms/colorful/A014.jpg'),
('A015', 37, 64.74, 'Multicolor', 'shapes', '/images/Charms/colorful/A015.jpg'),
('A016', 80, 68.42, 'Multicolor', 'shapes', '/images/Charms/colorful/A016.jpg'),
('A017', 62, 67.30, 'Multicolor', 'shapes', '/images/Charms/colorful/A017.jpg'),
('A018', 25, 57.63, 'Multicolor', 'shapes', '/images/Charms/colorful/A018.jpg'),
('A019', 77, 55.92, 'Multicolor', 'shapes', '/images/Charms/colorful/A019.jpg'),
('A020', 21, 61.12, 'Multicolor', 'shapes', '/images/Charms/colorful/A020.jpg'),
('A021', 114, 62.91, 'Multicolor', 'shapes', '/images/Charms/colorful/A021.jpg'),
('A022', 62, 46.03, 'Multicolor', 'shapes', '/images/Charms/colorful/A022.jpg'),
('A023', 20, 62.27, 'Multicolor', 'shapes', '/images/Charms/colorful/A023.jpg'),
('A024', 108, 50.86, 'Multicolor', 'shapes', '/images/Charms/colorful/A024.jpg'),
('A025', 82, 51.96, 'Multicolor', 'shapes', '/images/Charms/colorful/A025.jpg'),
('A026', 73, 58.09, 'Multicolor', 'shapes', '/images/Charms/colorful/A026.jpg'),
('A027', 120, 64.02, 'Multicolor', 'shapes', '/images/Charms/colorful/A027.jpg'),
('A028', 67, 55.73, 'Multicolor', 'shapes', '/images/Charms/colorful/A028.jpg'),
('A029', 41, 68.78, 'Multicolor', 'shapes', '/images/Charms/colorful/A029.jpg'),
('A030', 45, 51.62, 'Multicolor', 'shapes', '/images/Charms/colorful/A030.jpg'),
('A031', 59, 68.73, 'Multicolor', 'shapes', '/images/Charms/colorful/A031.jpg'),
('A032', 44, 42.70, 'Multicolor', 'shapes', '/images/Charms/colorful/A032.jpg'),
('A033', 56, 44.69, 'Multicolor', 'shapes', '/images/Charms/colorful/A033.jpg'),
('A034', 90, 54.79, 'Multicolor', 'shapes', '/images/Charms/colorful/A034.jpg'),
('A035', 34, 42.05, 'Multicolor', 'shapes', '/images/Charms/colorful/A035.jpg'),
('A036', 85, 84.42, 'Gold', 'shapes', '/images/Charms/gold/A036.jpg'),
('A037', 87, 77.31, 'Gold', 'shapes', '/images/Charms/gold/A037.jpg'),
('A038', 83, 82.82, 'Gold', 'shapes', '/images/Charms/gold/A038.jpg'),
('A039', 114, 81.45, 'Gold', 'shapes', '/images/Charms/gold/A039.jpg'),
('A040', 98, 70.94, 'Gold', 'shapes', '/images/Charms/gold/A040.jpg'),
('A041', 47, 88.94, 'Gold', 'shapes', '/images/Charms/gold/A041.jpg'),
('A042', 36, 88.38, 'Gold', 'shapes', '/images/Charms/gold/A042.jpg'),
('A043', 104, 82.80, 'Gold', 'shapes', '/images/Charms/gold/A043.jpg'),
('A044', 83, 77.48, 'Gold', 'shapes', '/images/Charms/gold/A044.jpg'),
('A045', 44, 59.81, 'Gold', 'shapes', '/images/Charms/gold/A045.jpg'),
('A046', 87, 88.48, 'Gold', 'shapes', '/images/Charms/gold/A046.jpg'),
('A047', 62, 82.78, 'Gold', 'shapes', '/images/Charms/gold/A047.jpg'),
('A048', 51, 86.00, 'Gold', 'shapes', '/images/Charms/gold/A048.jpg'),
('A049', 62, 77.34, 'Gold', 'shapes', '/images/Charms/gold/A049.jpg'),
('A050', 38, 64.99, 'Gold', 'shapes', '/images/Charms/gold/A050.jpg'),
('A051', 106, 67.08, 'Gold', 'shapes', '/images/Charms/gold/A051.jpg'),
('A052', 94, 77.83, 'Gold', 'shapes', '/images/Charms/gold/A052.jpg'),
('A053', 89, 72.39, 'RoseGold', 'shapes', '/images/Charms/rosegold/A053.jpg'),
('A054', 116, 62.60, 'RoseGold', 'shapes', '/images/Charms/rosegold/A054.jpg'),
('A055', 25, 84.02, 'RoseGold', 'shapes', '/images/Charms/rosegold/A055.jpg'),
('A056', 74, 67.00, 'RoseGold', 'shapes', '/images/Charms/rosegold/A056.jpg'),
('A057', 110, 81.84, 'RoseGold', 'shapes', '/images/Charms/rosegold/A057.jpg'),
('A058', 91, 73.67, 'RoseGold', 'shapes', '/images/Charms/rosegold/A058.jpg'),
('A059', 86, 60.81, 'RoseGold', 'shapes', '/images/Charms/rosegold/A059.jpg'),
('A060', 50, 79.57, 'RoseGold', 'shapes', '/images/Charms/rosegold/A060.jpg'),
('A061', 56, 78.18, 'RoseGold', 'shapes', '/images/Charms/rosegold/A061.jpg'),
('A062', 96, 65.78, 'RoseGold', 'shapes', '/images/Charms/rosegold/A062.jpg'),
('A063', 90, 69.25, 'RoseGold', 'shapes', '/images/Charms/rosegold/A063.jpg'),
('A064', 108, 65.94, 'RoseGold', 'shapes', '/images/Charms/rosegold/A064.jpg'),
('A065', 93, 87.20, 'RoseGold', 'shapes', '/images/Charms/rosegold/A065.jpg'),
('A067', 112, 69.93, 'RoseGold', 'shapes', '/images/Charms/rosegold/A067.jpg'),
('A068', 54, 62.29, 'RoseGold', 'shapes', '/images/Charms/rosegold/A068.jpg'),
('A069', 29, 75.15, 'RoseGold', 'shapes', '/images/Charms/rosegold/A069.jpg'),
('A070', 75, 66.76, 'RoseGold', 'shapes', '/images/Charms/rosegold/A070.jpg'),
('A071', 96, 44.28, 'Silver', 'shapes', '/images/Charms/silver/A071.jpg'),
('A072', 83, 47.98, 'Silver', 'shapes', '/images/Charms/silver/A072.jpg'),
('A073', 59, 41.41, 'Silver', 'shapes', '/images/Charms/silver/A073.jpg'),
('A074', 60, 33.49, 'Silver', 'shapes', '/images/Charms/silver/A074.jpg'),
('A075', 44, 47.69, 'Silver', 'shapes', '/images/Charms/silver/A075.jpg'),
('A076', 92, 42.97, 'Silver', 'shapes', '/images/Charms/silver/A076.jpg'),
('A077', 103, 46.92, 'Silver', 'shapes', '/images/Charms/silver/A077.jpg'),
('A078', 47, 29.51, 'Silver', 'shapes', '/images/Charms/silver/A078.jpg'),
('A079', 59, 34.88, 'Silver', 'shapes', '/images/Charms/silver/A079.jpg'),
('A080', 94, 32.38, 'Silver', 'shapes', '/images/Charms/silver/A080.jpg'),
('A081', 64, 48.97, 'Silver', 'shapes', '/images/Charms/silver/A081.jpg'),
('A082', 90, 32.45, 'Silver', 'shapes', '/images/Charms/silver/A082.jpg'),
('A083', 110, 46.94, 'Silver', 'shapes', '/images/Charms/silver/A083.jpg'),
('A084', 30, 33.83, 'Silver', 'shapes', '/images/Charms/silver/A084.jpg'),
('A085', 65, 47.47, 'Silver', 'shapes', '/images/Charms/silver/A085.jpg'),
('A086', 96, 34.01, 'Silver', 'shapes', '/images/Charms/silver/A086.jpg'),
('A087', 44, 47.19, 'Silver', 'shapes', '/images/Charms/silver/A087.jpg'),
('A088', 118, 70.66, 'Silver', 'letter bubble', '/images/Charms/letter/bubble1.jpg'),
('A089', 74, 70.47, 'Silver', 'letter bubble', '/images/Charms/letter/bubble2.jpg'),
('A090', 91, 70.12, 'Silver', 'letter cursive', '/images/Charms/letter/cursive.jpg'),
('A091', 24, 91.06, 'Silver', 'letter spark', '/images/Charms/letter/letter sprak1.jpg'),
('A092', 55, 61.70, 'Silver', 'letter spark', '/images/Charms/letter/letterspark2.jpg')
ON DUPLICATE KEY UPDATE
qty=VALUES(qty), price=VALUES(price), color=VALUES(color), design=VALUES(design), photoURL=VALUES(photoURL);

-- =========================
-- 2) STONE (YOUR FULL LIST)
-- (NO DELETE, NO ALTER)
-- =========================
INSERT INTO STONE
(stoneID, certificationID, cut, gem, purity, rarity, price, color, weight, qty, photoURL, colorHex)
VALUES
('S001', 'CERT-DIA-ROU-001', 'round', 'Diamond', 'real gem', 'rare', 450.00, 'clear', 1.210, 157, '/images/gems/diamond.jpg',NULL),
('S002', 'CERT-DIA-OVA-002', 'oval', 'Diamond', 'real gem', 'rare', 471.00, 'clear', 1.290, 140, '/images/gems/diamond.jpg',NULL),
('S003', 'CERT-DIA-PRI-003', 'princess', 'Diamond', 'real gem', 'rare', 483.60, 'clear', 1.990, 47, '/images/gems/diamond.jpg',NULL),
('S004', 'CERT-DIA-PEA-004', 'pear', 'Diamond', 'real gem', 'rare', 484.20, 'clear', 1.530, 155, '/images/gems/diamond.jpg',NULL),
('S005', 'CERT-EME-ROU-005', 'round', 'Emerald', 'real gem', 'rare', 314.00, 'green', 1.090, 94, '/images/gems/emerald.jpg',NULL),
('S006', 'CERT-EME-OVA-006', 'oval', 'Emerald', 'real gem', 'rare', 306.00, 'green', 1.980, 109, '/images/gems/emerald.jpg',NULL),
('S007', 'CERT-EME-PRI-007', 'princess', 'Emerald', 'real gem', 'rare', 325.80, 'green', 1.750, 195, '/images/gems/emerald.jpg',NULL),
('S008', 'CERT-EME-PEA-008', 'pear', 'Emerald', 'real gem', 'rare', 295.10, 'green', 1.930, 160, '/images/gems/emerald.jpg',NULL),
('S009', 'CERT-RUB-ROU-009', 'round', 'Ruby', 'real gem', 'rare', 328.50, 'red', 0.860, 71, '/images/gems/ruby.jpg',NULL),
('S010', 'CERT-RUB-OVA-010', 'oval', 'Ruby', 'real gem', 'rare', 349.50, 'red', 2.140, 25, '/images/gems/ruby.jpg',NULL),
('S011', 'CERT-RUB-PRI-011', 'princess', 'Ruby', 'real gem', 'rare', 372.00, 'red', 0.980, 23, '/images/gems/ruby.jpg',NULL),
('S012', 'CERT-RUB-PEA-012', 'pear', 'Ruby', 'real gem', 'rare', 348.00, 'red', 1.530, 161, '/images/gems/ruby.jpg',NULL),
('S013', 'CERT-SAP-ROU-013', 'round', 'Sapphire', 'real gem', 'rare', 295.00, 'blue', 1.500, 91, '/images/gems/saphire.jpg',NULL),
('S014', 'CERT-SAP-OVA-014', 'oval', 'Sapphire', 'real gem', 'rare', 334.50, 'blue', 1.380, 66, '/images/gems/saphire.jpg',NULL),
('S015', 'CERT-SAP-PRI-015', 'princess', 'Sapphire', 'real gem', 'rare', 336.90, 'blue', 1.160, 78, '/images/gems/saphire.jpg',NULL),
('S016', 'CERT-SAP-PEA-016', 'pear', 'Sapphire', 'real gem', 'rare', 334.30, 'blue', 1.950, 22, '/images/gems/saphire.jpg',NULL),

('S017', 'GIA-LG-SAP-YEL-RD-001', 'round',    'Sapphire', 'lab grown', NULL, 59.99, 'Yellow',     1.100, 140, NULL, '#F4D03F'),
('S018', 'GIA-LG-SAP-YEL-OV-002', 'oval',     'Sapphire', 'lab grown', NULL, 64.99, 'Yellow',     1.250, 120, NULL, '#F4D03F'),
('S019', 'GIA-LG-SAP-PNK-PR-003', 'princess', 'Sapphire', 'lab grown', NULL, 62.99, 'Pink',       1.050, 130, NULL, '#FFB6C1'),
('S020', 'GIA-LG-SAP-PNK-PE-004', 'pear',     'Sapphire', 'lab grown', NULL, 66.99, 'Pink',       1.200, 115, NULL, '#FFB6C1'),
('S021', 'GIA-LG-SAP-LAV-RD-005', 'round',    'Sapphire', 'lab grown', NULL, 61.99, 'Lavender',   1.100, 125, NULL, '#E6E6FA'),
('S022', 'GIA-LG-SAP-LAV-OV-006', 'oval',     'Sapphire', 'lab grown', NULL, 65.99, 'Lavender',   1.250, 110, NULL, '#E6E6FA'),
('S023', 'GIA-LG-SAP-ICE-PR-007', 'princess', 'Sapphire', 'lab grown', NULL, 58.99, 'Ice',        1.000, 150, NULL, '#E3F4FF'),
('S024', 'GIA-LG-SAP-ICE-PE-008', 'pear',     'Sapphire', 'lab grown', NULL, 63.99, 'Ice',        1.150, 130, NULL, '#E3F4FF'),
('S025', 'GIA-LG-SAP-PEA-RD-009', 'round',    'Sapphire', 'lab grown', NULL, 60.99, 'Peach',      1.100, 135, NULL, '#FFDAB9'),
('S026', 'GIA-LG-SAP-PEA-OV-010', 'oval',     'Sapphire', 'lab grown', NULL, 64.49, 'Peach',      1.250, 120, NULL, '#FFDAB9'),
('S027', 'GIA-LG-SAP-BLG-PR-011', 'princess', 'Sapphire', 'lab grown', NULL, 63.49, 'Blue Green', 1.050, 125, NULL, '#5F9EA0'),
('S028', 'GIA-LG-SAP-BLG-PE-012', 'pear',     'Sapphire', 'lab grown', NULL, 68.49, 'Blue Green', 1.200, 110, NULL, '#5F9EA0'),
('S029', 'GIA-LG-SAP-SAL-RD-013', 'round',    'Sapphire', 'lab grown', NULL, 62.49, 'Salmon',     1.100, 120, NULL, '#FA8072'),
('S030', 'GIA-LG-SAP-SAL-OV-014', 'oval',     'Sapphire', 'lab grown', NULL, 66.49, 'Salmon',     1.250, 105, NULL, '#FA8072'),
('S031', 'GIA-LG-SAP-ORG-PR-015', 'princess', 'Sapphire', 'lab grown', NULL, 64.99, 'Orange',     1.050, 115, NULL, '#FF8C00'),
('S032', 'GIA-LG-SAP-ORG-PE-016', 'pear',     'Sapphire', 'lab grown', NULL, 69.99, 'Orange',     1.200, 100, NULL, '#FF8C00'),
('S033', 'GIA-LG-SAP-WHT-RD-017', 'round',    'Sapphire', 'lab grown', NULL, 57.99, 'White',      1.000, 160, NULL, '#F5F5F5'),
('S034', 'GIA-LG-SAP-WHT-OV-018', 'oval',     'Sapphire', 'lab grown', NULL, 61.99, 'White',      1.150, 145, NULL, '#F5F5F5'),
('S035', 'GIA-LG-SAP-COG-PR-019', 'princess', 'Sapphire', 'lab grown', NULL, 66.99, 'Cognac',     1.100, 110, NULL, '#8B4513'),
('S036', 'GIA-LG-SAP-COG-PE-020', 'pear',     'Sapphire', 'lab grown', NULL, 71.99, 'Cognac',     1.250,  95, NULL, '#8B4513'),
('S037', 'GIA-LG-SAP-BLK-RD-021', 'round',    'Sapphire', 'lab grown', NULL, 65.49, 'Black',      1.200, 120, NULL, '#1C1C1C'),
('S038', 'GIA-LG-SAP-BLK-OV-022', 'oval',     'Sapphire', 'lab grown', NULL, 69.49, 'Black',      1.350, 100, NULL, '#1C1C1C'),
('S039', 'GIA-LG-SAP-TRD-PR-023', 'princess', 'Sapphire', 'lab grown', NULL, 67.99, 'Traditional',1.150, 110, NULL, '#1E3A8A'),
('S040', 'GIA-LG-SAP-TRD-PE-024', 'pear',     'Sapphire', 'lab grown', NULL, 72.99, 'Traditional',1.300,  95, NULL, '#1E3A8A'),
('S041', 'GIA-LG-SAP-FIR-RD-025', 'round',    'Sapphire', 'lab grown', NULL, 68.99, 'Fire',       1.200, 105, NULL, '#DC143C'),
('S042', 'GIA-LG-SAP-FIR-OV-026', 'oval',     'Sapphire', 'lab grown', NULL, 73.99, 'Fire',       1.350,  90, NULL, '#DC143C'),
('S043', 'GIA-LG-SAP-GRN-PR-027', 'princess', 'Sapphire', 'lab grown', NULL, 64.49, 'Green',      1.100, 120, NULL, '#228B22'),
('S044', 'GIA-LG-SAP-GRN-PE-028', 'pear',     'Sapphire', 'lab grown', NULL, 69.49, 'Green',      1.250, 105, NULL, '#228B22'),
('S045', 'GIA-LG-SAP-RAS-RD-029', 'round',    'Sapphire', 'lab grown', NULL, 66.49, 'Raspberry',  1.150, 115, NULL, '#E30B5C'),
('S046', 'GIA-LG-SAP-RAS-OV-030', 'oval',     'Sapphire', 'lab grown', NULL, 71.49, 'Raspberry',  1.300, 100, NULL, '#E30B5C'),
('S047', 'GIA-LG-SAP-KEN-PR-031', 'princess', 'Sapphire', 'lab grown', NULL, 63.99, 'Kentucky',   1.100, 125, NULL, '#0033A0'),
('S048', 'GIA-LG-SAP-KEN-PE-032', 'pear',     'Sapphire', 'lab grown', NULL, 68.99, 'Kentucky',   1.250, 110, NULL, '#0033A0'),

('B001', NULL, 'round',    'January',   'lab grown', NULL, 55.99, 'Garnet Red',        1.00,  1, NULL, '#9A2A2A'),
('B002', NULL, 'oval',     'January',   'lab grown', NULL, 55.99, 'Garnet Red',        1.10, 45, NULL, '#9A2A2A'),
('B003', NULL, 'pear',     'January',   'lab grown', NULL, 55.99, 'Garnet Red',        1.20, 40, NULL, '#9A2A2A'),
('B004', NULL, 'princess', 'January',   'lab grown', NULL, 55.99, 'Garnet Red',        1.25, 35, NULL, '#9A2A2A'),
('B005', NULL, 'round',    'February',  'lab grown', NULL, 52.99, 'Amethyst Purple',   1.00,  2, NULL, '#9966CC'),
('B006', NULL, 'oval',     'February',  'lab grown', NULL, 52.99, 'Amethyst Purple',   1.10, 45, NULL, '#9966CC'),
('B007', NULL, 'pear',     'February',  'lab grown', NULL, 52.99, 'Amethyst Purple',   1.20, 40, NULL, '#9966CC'),
('B008', NULL, 'princess', 'February',  'lab grown', NULL, 52.99, 'Amethyst Purple',   1.25, 35, NULL, '#9966CC'),
('B009', NULL, 'round',    'March',     'lab grown', NULL, 54.99, 'Aquamarine Blue',   1.00, 50, NULL, '#7FDBFF'),
('B010', NULL, 'oval',     'March',     'lab grown', NULL, 54.99, 'Aquamarine Blue',   1.10, 45, NULL, '#7FDBFF'),
('B011', NULL, 'pear',     'March',     'lab grown', NULL, 54.99, 'Aquamarine Blue',   1.20, 40, NULL, '#7FDBFF'),
('B012', NULL, 'princess', 'March',     'lab grown', NULL, 54.99, 'Aquamarine Blue',   1.25, 35, NULL, '#7FDBFF'),
('B013', NULL, 'round',    'April',     'lab grown', NULL, 65.99, 'Diamond Clear',     1.00, 50, NULL, '#F0F8FF'),
('B014', NULL, 'oval',     'April',     'lab grown', NULL, 65.99, 'Diamond Clear',     1.10, 45, NULL, '#F0F8FF'),
('B015', NULL, 'pear',     'April',     'lab grown', NULL, 65.99, 'Diamond Clear',     1.20, 40, NULL, '#F0F8FF'),
('B016', NULL, 'princess', 'April',     'lab grown', NULL, 65.99, 'Diamond Clear',     1.25, 35, NULL, '#F0F8FF'),
('B017', NULL, 'round',    'May',       'lab grown', NULL, 62.99, 'Emerald Green',     1.00, 50, NULL, '#50C878'),
('B018', NULL, 'oval',     'May',       'lab grown', NULL, 62.99, 'Emerald Green',     1.10, 45, NULL, '#50C878'),
('B019', NULL, 'pear',     'May',       'lab grown', NULL, 62.99, 'Emerald Green',     1.20, 40, NULL, '#50C878'),
('B020', NULL, 'princess', 'May',       'lab grown', NULL, 62.99, 'Emerald Green',     1.25, 35, NULL, '#50C878'),
('B021', NULL, 'round',    'June',      'lab grown', NULL, 50.99, 'Pearl White',       1.00, 50, NULL, '#FAF0E6'),
('B022', NULL, 'oval',     'June',      'lab grown', NULL, 50.99, 'Pearl White',       1.10, 45, NULL, '#FAF0E6'),
('B023', NULL, 'pear',     'June',      'lab grown', NULL, 50.99, 'Pearl White',       1.20, 40, NULL, '#FAF0E6'),
('B024', NULL, 'princess', 'June',      'lab grown', NULL, 50.99, 'Pearl White',       1.25, 35, NULL, '#FAF0E6'),
('B025', NULL, 'round',    'July',      'lab grown', NULL, 63.99, 'Ruby Red',          1.00, 50, NULL, '#E0115F'),
('B026', NULL, 'oval',     'July',      'lab grown', NULL, 63.99, 'Ruby Red',          1.10, 45, NULL, '#E0115F'),
('B027', NULL, 'pear',     'July',      'lab grown', NULL, 63.99, 'Ruby Red',          1.20, 40, NULL, '#E0115F'),
('B028', NULL, 'princess', 'July',      'lab grown', NULL, 63.99, 'Ruby Red',          1.25, 35, NULL, '#E0115F'),
('B029', NULL, 'round',    'August',    'lab grown', NULL, 58.99, 'Peridot-Light Green',1.00, 50, NULL, '#B5E61D'),
('B030', NULL, 'oval',     'August',    'lab grown', NULL, 58.99, 'Peridot-Light Green',1.10, 45, NULL, '#B5E61D'),
('B031', NULL, 'pear',     'August',    'lab grown', NULL, 58.99, 'Peridot-Light Green',1.20, 40, NULL, '#B5E61D'),
('B032', NULL, 'princess', 'August',    'lab grown', NULL, 58.99, 'Peridot-Light Green',1.25, 35, NULL, '#B5E61D'),
('B033', NULL, 'round',    'September', 'lab grown', NULL, 62.99, 'Sapphire-Blue',     1.00, 50, NULL, '#0F52BA'),
('B034', NULL, 'oval',     'September', 'lab grown', NULL, 62.99, 'Sapphire-Blue',     1.10, 45, NULL, '#0F52BA'),
('B035', NULL, 'pear',     'September', 'lab grown', NULL, 62.99, 'Sapphire-Blue',     1.20, 40, NULL, '#0F52BA'),
('B036', NULL, 'princess', 'September', 'lab grown', NULL, 62.99, 'Sapphire-Blue',     1.25, 35, NULL, '#0F52BA'),
('B037', NULL, 'round',    'October',   'lab grown', NULL, 57.99, 'Opal-Multi',        1.00, 50, NULL, '#A8C3BC'),
('B038', NULL, 'oval',     'October',   'lab grown', NULL, 57.99, 'Opal-Multi',        1.10, 45, NULL, '#A8C3BC'),
('B039', NULL, 'pear',     'October',   'lab grown', NULL, 57.99, 'Opal-Multi',        1.20, 40, NULL, '#A8C3BC'),
('B040', NULL, 'princess', 'October',   'lab grown', NULL, 57.99, 'Opal-Multi',        1.25, 35, NULL, '#A8C3BC'),
('B041', NULL, 'round',    'November',  'lab grown', NULL, 59.99, 'Topaz-Yellow',      1.00, 50, NULL, '#FFD700'),
('B042', NULL, 'oval',     'November',  'lab grown', NULL, 59.99, 'Topaz-Yellow',      1.10, 45, NULL, '#FFD700'),
('B043', NULL, 'pear',     'November',  'lab grown', NULL, 59.99, 'Topaz-Yellow',      1.20, 40, NULL, '#FFD700'),
('B044', NULL, 'princess', 'November',  'lab grown', NULL, 59.99, 'Topaz-Yellow',      1.25, 35, NULL, '#FFD700'),
('B045', NULL, 'round',    'December',  'lab grown', NULL, 61.99, 'Blue Topaz',        1.00, 50, NULL, '#4682B4'),
('B046', NULL, 'oval',     'December',  'lab grown', NULL, 61.99, 'Blue Topaz',        1.10, 45, NULL, '#4682B4'),
('B047', NULL, 'pear',     'December',  'lab grown', NULL, 61.99, 'Blue Topaz',        1.20, 40, NULL, '#4682B4'),
('B048', NULL, 'princess', 'December',  'lab grown', NULL, 61.99, 'Blue Topaz',        1.25, 35, NULL, '#4682B4'),
('B049', NULL, 'round',    'December',  'lab grown', NULL, 61.99, 'Zircon Cyan',       1.00, 50, NULL, '#00CED1'),
('B050', NULL, 'oval',     'December',  'lab grown', NULL, 61.99, 'Zircon Cyan',       1.10, 45, NULL, '#00CED1'),
('B051', NULL, 'pear',     'December',  'lab grown', NULL, 61.99, 'Zircon Cyan',       1.20, 40, NULL, '#00CED1'),
('B052', NULL, 'princess', 'December',  'lab grown', NULL, 61.99, 'Zircon Cyan',       1.25, 35, NULL, '#00CED1')
ON DUPLICATE KEY UPDATE
certificationID=VALUES(certificationID),
cut=VALUES(cut),
gem=VALUES(gem),
purity=VALUES(purity),
rarity=VALUES(rarity),
price=VALUES(price),
color=VALUES(color),
weight=VALUES(weight),
qty=VALUES(qty),
photoURL=COALESCE(VALUES(photoURL), STONE.photoURL),
colorHex=VALUES(colorHex);

-- Use one per-cut database image path, never a shared gemstone contact sheet.
UPDATE STONE
SET photoURL = CASE
  WHEN stoneID LIKE 'B%' THEN CONCAT('/images/gems/cuts/sapphire-', LOWER(cut), '.jpg')
  WHEN gem IN ('Diamond', 'Emerald', 'Ruby', 'Sapphire')
    THEN CONCAT('/images/gems/cuts/', LOWER(gem), '-', LOWER(cut), '.jpg')
  ELSE photoURL
END
WHERE stoneID LIKE 'S%' OR stoneID LIKE 'B%';

-- =========================
-- 3) SUPPLIER
-- =========================
INSERT INTO supplier
(supplierID, name, location, email, countryCode, phoneNb, description)
VALUES
('SU01',
 'Jewelry Supply Co.',
 'Zahle, Lebanon',
 'sup001@jewls.com',
 '+961',
 '03456789',
 'Main Warehouse of jewels')
ON DUPLICATE KEY UPDATE
name=VALUES(name),
location=VALUES(location),
email=VALUES(email),
countryCode=VALUES(countryCode),
phoneNb=VALUES(phoneNb),
description=VALUES(description);

-- =========================
-- 4) LINK SUPPLIER
-- (no UPDATE joins needed)
-- =========================

-- All materials -> SU01
INSERT IGNORE INTO supplier_material (supplierID, materialID)
SELECT 'SU01', m.materialID
FROM material m;

-- All stones -> SU01 (include qty)
INSERT IGNORE INTO supplier_stone (supplierID, stoneID, qty)
SELECT 'SU01', s.stoneID, s.qty
FROM stone s;

-- All charms -> SU01 (include qty)
INSERT IGNORE INTO supplier_charm (supplierID, charmID, qty)
SELECT 'SU01', c.charmID, c.qty
FROM charm c;
