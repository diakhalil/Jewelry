-- Run this with the same selected schema configured by BackEnd/.env DB_NAME.
-- The app reads photoURL from MySQL; lab-grown rows use their database colorHex
-- to tint the matching cut image.

UPDATE stone
SET photoURL = CASE
  WHEN stoneID LIKE 'B%' THEN CONCAT('/images/gems/cuts/sapphire-', LOWER(cut), '.jpg')
  WHEN gem IN ('Diamond', 'Emerald', 'Ruby', 'Sapphire')
    THEN CONCAT('/images/gems/cuts/', LOWER(gem), '-', LOWER(cut), '.jpg')
  ELSE photoURL
END
WHERE stoneID >= 'B000'
  AND stoneID <= 'S999'
  AND (stoneID LIKE 'S%' OR stoneID LIKE 'B%');

-- Style reference images are also read from the style rule stored in MySQL.
UPDATE design_catalog_rule
SET definition = JSON_SET(
  definition,
  '$.images', JSON_OBJECT(
    'Aurora Band', '/images/catalog/aurora-band.png',
    'Celeste Solitaire', '/images/catalog/celeste-solitaire.png',
    'Tennis Horizon', '/images/catalog/tennis-horizon.png'
  )
)
WHERE rule_key = 'style:{"jewelry_type":["ring"]}';
