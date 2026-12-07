# Run in the Windows project root. PowerShell 5.1 and 7 compatible (ASCII only).
# Writes only vendor/. No system install, PATH changes, or media directory writes.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$vendor = Join-Path $root 'vendor'
$stage = Join-Path $vendor '_download'
New-Item -ItemType Directory -Force -Path $stage | Out-Null
$release = Invoke-RestMethod -Uri 'https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest' -Headers @{ 'User-Agent'='TGL-media-prepare' }
$wanted = @(
  @{ source='shinchiro'; pattern='^mpv-x86_64-\d{8}-git-[0-9a-f]+\.7z$'; exe='mpv.exe' },
  @{ source='gyan'; exe='ffmpeg.exe' },
  @{ source='gyan'; exe='ffprobe.exe' }
)
$source = @{ mpv_release=$release.html_url; files=@() }
foreach ($item in $wanted) {
  if ($item.source -eq 'gyan') {
    # Verified ZIP directory: contains both bin/ffmpeg.exe and bin/ffprobe.exe.
    $asset = @{ name='ffmpeg-release-essentials.zip'; browser_download_url='https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' }
  } else {
    $asset = $release.assets | Where-Object { $_.name -match $item.pattern } | Select-Object -First 1
    if (-not $asset) { throw "Official release is missing $($item.pattern). Stop; do not use an unverified mirror." }
  }
  $archive = Join-Path $stage $asset.name
  if (-not (Test-Path $archive)) { Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $archive -UseBasicParsing }
  $hash = (Get-FileHash $archive -Algorithm SHA256).Hash.ToLowerInvariant()
  tar.exe -xf $archive -C $stage
  if ($LASTEXITCODE -ne 0) { throw "Archive extraction failed: $($asset.name). tar/7z support is required." }
  $found = Get-ChildItem -Path $stage -Recurse -Filter $item.exe | Select-Object -First 1
  if (-not $found) { throw "Executable not found in archive: $($item.exe)" }
  Copy-Item $found.FullName -Destination (Join-Path $vendor $item.exe) -Force
  if ($item.exe -eq 'mpv.exe') {
    Get-ChildItem $found.DirectoryName -Filter '*.dll' | ForEach-Object { Copy-Item $_.FullName -Destination $vendor -Force }
  }
  $source.files += @{ name=$asset.name; url=$asset.browser_download_url; sha256=$hash }
}
New-Item -ItemType Directory -Force -Path (Join-Path $vendor 'licenses') | Out-Null
Get-ChildItem -Path $stage -Recurse -File | Where-Object { $_.Name -match '^(LICENSE|COPYING|README)' } | ForEach-Object { Copy-Item $_.FullName -Destination (Join-Path $vendor 'licenses') -Force }
$source | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 (Join-Path $vendor 'SOURCES.json')
Remove-Item -Recurse -Force $stage
foreach ($name in @('mpv.exe','ffmpeg.exe','ffprobe.exe')) {
  if (-not (Test-Path (Join-Path $vendor $name))) { throw "Missing vendor/$name" }
}
Write-Host 'Media preparation completed. Sources and SHA256 are in vendor/SOURCES.json.'
