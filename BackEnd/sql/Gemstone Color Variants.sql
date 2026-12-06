UPDATE STONE
SET colorHex = CASE gem
  WHEN 'Diamond' THEN '#F8F8FF'
  WHEN 'Emerald' THEN '#50C878'
  WHEN 'Ruby' THEN '#E0115F'
  WHEN 'Sapphire' THEN '#0F52BA'
  ELSE colorHex
END,
photoURL = CONCAT('/images/gems/cuts/', LOWER(gem), '-', LOWER(cut), '.jpg')
WHERE stoneID BETWEEN 'S001' AND 'S016';

INSERT INTO STONE
(stoneID, certificationID, cut, gem, purity, rarity, price, color, weight, qty, photoURL, colorHex)
VALUES
('S049','LG-DIA-YEL-ROU-049','round','Diamond','lab grown',NULL,72.00,'Yellow',0.35,100,'/images/gems/cuts/diamond-round.jpg','#F4D03F'),
('S050','LG-DIA-YEL-OVA-050','oval','Diamond','lab grown',NULL,74.00,'Yellow',0.35,100,'/images/gems/cuts/diamond-oval.jpg','#F4D03F'),
('S051','LG-DIA-YEL-PRI-051','princess','Diamond','lab grown',NULL,76.00,'Yellow',0.35,100,'/images/gems/cuts/diamond-princess.jpg','#F4D03F'),
('S052','LG-DIA-YEL-PEA-052','pear','Diamond','lab grown',NULL,78.00,'Yellow',0.35,100,'/images/gems/cuts/diamond-pear.jpg','#F4D03F'),
('S053','LG-DIA-PNK-ROU-053','round','Diamond','lab grown',NULL,73.00,'Pink',0.35,100,'/images/gems/cuts/diamond-round.jpg','#FFB6C1'),
('S054','LG-DIA-PNK-OVA-054','oval','Diamond','lab grown',NULL,75.00,'Pink',0.35,100,'/images/gems/cuts/diamond-oval.jpg','#FFB6C1'),
('S055','LG-DIA-PNK-PRI-055','princess','Diamond','lab grown',NULL,77.00,'Pink',0.35,100,'/images/gems/cuts/diamond-princess.jpg','#FFB6C1'),
('S056','LG-DIA-PNK-PEA-056','pear','Diamond','lab grown',NULL,79.00,'Pink',0.35,100,'/images/gems/cuts/diamond-pear.jpg','#FFB6C1'),
('S057','LG-DIA-BLU-ROU-057','round','Diamond','lab grown',NULL,74.00,'Blue',0.35,100,'/images/gems/cuts/diamond-round.jpg','#4169E1'),
('S058','LG-DIA-BLU-OVA-058','oval','Diamond','lab grown',NULL,76.00,'Blue',0.35,100,'/images/gems/cuts/diamond-oval.jpg','#4169E1'),
('S059','LG-DIA-BLU-PRI-059','princess','Diamond','lab grown',NULL,78.00,'Blue',0.35,100,'/images/gems/cuts/diamond-princess.jpg','#4169E1'),
('S060','LG-DIA-BLU-PEA-060','pear','Diamond','lab grown',NULL,80.00,'Blue',0.35,100,'/images/gems/cuts/diamond-pear.jpg','#4169E1'),
('S061','LG-EME-MIN-ROU-061','round','Emerald','lab grown',NULL,58.00,'Mint Green',0.35,100,'/images/gems/cuts/emerald-round.jpg','#98FF98'),
('S062','LG-EME-MIN-OVA-062','oval','Emerald','lab grown',NULL,60.00,'Mint Green',0.35,100,'/images/gems/cuts/emerald-oval.jpg','#98FF98'),
('S063','LG-EME-MIN-PRI-063','princess','Emerald','lab grown',NULL,62.00,'Mint Green',0.35,100,'/images/gems/cuts/emerald-princess.jpg','#98FF98'),
('S064','LG-EME-MIN-PEA-064','pear','Emerald','lab grown',NULL,64.00,'Mint Green',0.35,100,'/images/gems/cuts/emerald-pear.jpg','#98FF98'),
('S065','LG-EME-BLG-ROU-065','round','Emerald','lab grown',NULL,59.00,'Blue Green',0.35,100,'/images/gems/cuts/emerald-round.jpg','#0D8A75'),
('S066','LG-EME-BLG-OVA-066','oval','Emerald','lab grown',NULL,61.00,'Blue Green',0.35,100,'/images/gems/cuts/emerald-oval.jpg','#0D8A75'),
('S067','LG-EME-BLG-PRI-067','princess','Emerald','lab grown',NULL,63.00,'Blue Green',0.35,100,'/images/gems/cuts/emerald-princess.jpg','#0D8A75'),
('S068','LG-EME-BLG-PEA-068','pear','Emerald','lab grown',NULL,65.00,'Blue Green',0.35,100,'/images/gems/cuts/emerald-pear.jpg','#0D8A75'),
('S069','LG-EME-YGR-ROU-069','round','Emerald','lab grown',NULL,60.00,'Yellow Green',0.35,100,'/images/gems/cuts/emerald-round.jpg','#9ACD32'),
('S070','LG-EME-YGR-OVA-070','oval','Emerald','lab grown',NULL,62.00,'Yellow Green',0.35,100,'/images/gems/cuts/emerald-oval.jpg','#9ACD32'),
('S071','LG-EME-YGR-PRI-071','princess','Emerald','lab grown',NULL,64.00,'Yellow Green',0.35,100,'/images/gems/cuts/emerald-princess.jpg','#9ACD32'),
('S072','LG-EME-YGR-PEA-072','pear','Emerald','lab grown',NULL,66.00,'Yellow Green',0.35,100,'/images/gems/cuts/emerald-pear.jpg','#9ACD32'),
('S073','LG-RUB-PNK-ROU-073','round','Ruby','lab grown',NULL,61.00,'Pink',0.35,100,'/images/gems/cuts/ruby-round.jpg','#FF69B4'),
('S074','LG-RUB-PNK-OVA-074','oval','Ruby','lab grown',NULL,63.00,'Pink',0.35,100,'/images/gems/cuts/ruby-oval.jpg','#FF69B4'),
('S075','LG-RUB-PNK-PRI-075','princess','Ruby','lab grown',NULL,65.00,'Pink',0.35,100,'/images/gems/cuts/ruby-princess.jpg','#FF69B4'),
('S076','LG-RUB-PNK-PEA-076','pear','Ruby','lab grown',NULL,67.00,'Pink',0.35,100,'/images/gems/cuts/ruby-pear.jpg','#FF69B4'),
('S077','LG-RUB-RAS-ROU-077','round','Ruby','lab grown',NULL,62.00,'Raspberry',0.35,100,'/images/gems/cuts/ruby-round.jpg','#E30B5C'),
('S078','LG-RUB-RAS-OVA-078','oval','Ruby','lab grown',NULL,64.00,'Raspberry',0.35,100,'/images/gems/cuts/ruby-oval.jpg','#E30B5C'),
('S079','LG-RUB-RAS-PRI-079','princess','Ruby','lab grown',NULL,66.00,'Raspberry',0.35,100,'/images/gems/cuts/ruby-princess.jpg','#E30B5C'),
('S080','LG-RUB-RAS-PEA-080','pear','Ruby','lab grown',NULL,68.00,'Raspberry',0.35,100,'/images/gems/cuts/ruby-pear.jpg','#E30B5C'),
('S081','LG-RUB-DRE-ROU-081','round','Ruby','lab grown',NULL,63.00,'Deep Red',0.35,100,'/images/gems/cuts/ruby-round.jpg','#8B0000'),
('S082','LG-RUB-DRE-OVA-082','oval','Ruby','lab grown',NULL,65.00,'Deep Red',0.35,100,'/images/gems/cuts/ruby-oval.jpg','#8B0000'),
('S083','LG-RUB-DRE-PRI-083','princess','Ruby','lab grown',NULL,67.00,'Deep Red',0.35,100,'/images/gems/cuts/ruby-princess.jpg','#8B0000'),
('S084','LG-RUB-DRE-PEA-084','pear','Ruby','lab grown',NULL,69.00,'Deep Red',0.35,100,'/images/gems/cuts/ruby-pear.jpg','#8B0000')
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
photoURL=VALUES(photoURL),
colorHex=VALUES(colorHex);
