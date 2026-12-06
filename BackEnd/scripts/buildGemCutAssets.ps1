Add-Type -AssemblyName System.Drawing

$ErrorActionPreference = "Stop"
$catalogRoot = Join-Path $PSScriptRoot "..\public\images\catalog"
$outputRoot = Join-Path $PSScriptRoot "..\public\images\gems\cuts"
New-Item -ItemType Directory -Path $outputRoot -Force | Out-Null

$cutFiles = @{
  "diamond-round" = @{ Source = "diamond-round.png"; Crop = @(0, 0, 1254, 1254) }
  "diamond-oval" = @{ Source = "diamond-oval.png"; Crop = @(0, 0, 1254, 1254) }
  "diamond-princess" = @{ Source = "diamond-princess.png"; Crop = @(0, 0, 1254, 1254) }
  "diamond-pear" = @{ Source = "diamond-pear.png"; Crop = @(0, 0, 1254, 1254) }
}

$sheets = @{
  emerald = @{ Source = "emerald-cuts.png"; Width = 1254; Height = 1254;
    Crops = @{ round = @(70, 55, 530, 530); oval = @(650, 65, 560, 510); princess = @(75, 680, 520, 530); pear = @(675, 650, 550, 590) } }
  ruby = @{ Source = "ruby-cuts.png"; Width = 1230; Height = 1278;
    Crops = @{ round = @(35, 35, 565, 565); oval = @(635, 35, 565, 565); princess = @(35, 665, 565, 565); pear = @(635, 645, 565, 610) } }
  sapphire = @{ Source = "sapphire-cuts.png"; Width = 1312; Height = 1199;
    Crops = @{ round = @(35, 15, 600, 585); oval = @(670, 25, 610, 560); princess = @(35, 600, 610, 585); pear = @(670, 585, 610, 600) } }
}

function Save-Crop($sourcePath, $crop, $targetPath) {
  $source = [System.Drawing.Bitmap]::FromFile($sourcePath)
  $canvas = [System.Drawing.Bitmap]::new(640, 640)
  $graphics = [System.Drawing.Graphics]::FromImage($canvas)
  $graphics.Clear([System.Drawing.Color]::White)
  $graphics.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
  $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality

  $src = [System.Drawing.Rectangle]::new($crop[0], $crop[1], $crop[2], $crop[3])
  $scale = [Math]::Min(600.0 / $crop[2], 600.0 / $crop[3])
  $width = [int][Math]::Round($crop[2] * $scale)
  $height = [int][Math]::Round($crop[3] * $scale)
  $dest = [System.Drawing.Rectangle]::new([int]((640 - $width) / 2), [int]((640 - $height) / 2), $width, $height)
  $graphics.DrawImage($source, $dest, $src, [System.Drawing.GraphicsUnit]::Pixel)

  $encoder = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq "image/jpeg" }
  $parameters = [System.Drawing.Imaging.EncoderParameters]::new(1)
  $parameters.Param[0] = [System.Drawing.Imaging.EncoderParameter]::new([System.Drawing.Imaging.Encoder]::Quality, [long]94)
  $canvas.Save($targetPath, $encoder, $parameters)
  $parameters.Dispose(); $graphics.Dispose(); $canvas.Dispose(); $source.Dispose()
}

foreach ($entry in $cutFiles.GetEnumerator()) {
  $sourcePath = Join-Path $catalogRoot $entry.Value.Source
  Save-Crop $sourcePath $entry.Value.Crop (Join-Path $outputRoot ($entry.Key + ".jpg"))
}

foreach ($gem in $sheets.Keys) {
  $sheet = $sheets[$gem]
  $sourcePath = Join-Path $catalogRoot $sheet.Source
  foreach ($cut in $sheet.Crops.Keys) {
    Save-Crop $sourcePath $sheet.Crops[$cut] (Join-Path $outputRoot "$gem-$cut.jpg")
  }
}

Write-Output "Created per-cut gemstone image assets in $outputRoot"
