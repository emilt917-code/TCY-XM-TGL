# 在 Windows 项目根目录运行，下载已核实的 shinchiro x64 官方发布资产。
# 只写项目 vendor/；不安装系统软件，不改 PATH，不接触媒体目录。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$vendor = Join-Path $root 'vendor'
$stage = Join-Path $vendor '_download'
New-Item -ItemType Directory -Force -Path $stage | Out-Null
$release = Invoke-RestMethod -Uri 'https://api.github.com/repos/shinchiro/mpv-winbuild-cmake/releases/latest' -Headers @{ 'User-Agent'='TGL-media-prepare' }
$wanted = @(
  @{ pattern='^mpv-x86_64-\d{8}-git-[0-9a-f]+\.7z$'; exe='mpv.exe' },
  @{ pattern='^ffmpeg-x86_64-git-[0-9a-f]+\.7z$'; exe='ffmpeg.exe' },
  @{ pattern='^ffmpeg-x86_64-git-[0-9a-f]+\.7z$'; exe='ffprobe.exe' }
)
$source = @{ release=$release.html_url; files=@() }
foreach ($item in $wanted) {
  $asset = $release.assets | Where-Object { $_.name -match $item.pattern } | Select-Object -First 1
  if (-not $asset) { throw "官方发布缺少 $($item.pattern)，停止打包，不换未核实镜像" }
  $archive = Join-Path $stage $asset.name
  if (-not (Test-Path $archive)) { Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $archive -UseBasicParsing }
  $hash = (Get-FileHash $archive -Algorithm SHA256).Hash.ToLowerInvariant()
  tar.exe -xf $archive -C $stage
  if ($LASTEXITCODE -ne 0) { throw "解压失败：$($asset.name)，需要可用的 tar/7z" }
  $found = Get-ChildItem -Path $stage -Recurse -Filter $item.exe | Select-Object -First 1
  if (-not $found) { throw "压缩包内未找到 $($item.exe)" }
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
  if (-not (Test-Path (Join-Path $vendor $name))) { throw "缺少 vendor/$name" }
}
Write-Host '媒体程序已准备完成；来源与 SHA256 已写 vendor/SOURCES.json。'
