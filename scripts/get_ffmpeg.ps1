# Downloads a full FFmpeg build (with NVENC / QuickSync / AMF GPU encoders) into ..\bin
# Optional: without it the app uses the FFmpeg that comes with the imageio-ffmpeg package (CPU only).
#
# Phase 26: a fixed, tested FFmpeg release (8.0.1 "essentials" by Gyan, from its GitHub mirror) is downloaded and
# installed ONLY if its SHA-256 matches the value below (computed from the release file on 7 Oct 2026). Before,
# "whatever is newest" (a nightly build) was installed without any check. To move to a newer FFmpeg: change
# $url and $sha256 together after testing it.
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$root = Split-Path -Parent $PSScriptRoot
$bin  = Join-Path $root "bin"
New-Item -ItemType Directory -Force -Path $bin | Out-Null
$tmp  = Join-Path $env:TEMP ("udp_ffmpeg_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$url    = "https://github.com/GyanD/codexffmpeg/releases/download/8.0.1/ffmpeg-8.0.1-essentials_build.zip"
$sha256 = "e2aaeaa0fdbc397d4794828086424d4aaa2102cef1fb6874f6ffd29c0b88b673"
try {
  Write-Host "  Downloading $url"
  $zip = Join-Path $tmp "ffmpeg.zip"
  Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
  $got = (Get-FileHash -Algorithm SHA256 -Path $zip).Hash.ToLower()
  if ($got -ne $sha256) {
    Write-Host "  [!] The download isn't the tested FFmpeg build (SHA-256 $got) - not installed."
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    exit 1
  }
  Expand-Archive -Path $zip -DestinationPath $tmp -Force
  $exe = Get-ChildItem -Path $tmp -Recurse -Filter ffmpeg.exe | Select-Object -First 1
  if ($exe) {
    Copy-Item $exe.FullName (Join-Path $bin "ffmpeg.exe") -Force
    $probe = Join-Path $exe.DirectoryName "ffprobe.exe"
    if (Test-Path $probe) { Copy-Item $probe (Join-Path $bin "ffprobe.exe") -Force }
    # Phase 37: FFmpeg's licence and the build's list of libraries go with it (the GPL asks for both)
    $top = Split-Path -Parent $exe.DirectoryName
    if (Test-Path (Join-Path $top "LICENSE")) { Copy-Item (Join-Path $top "LICENSE") (Join-Path $bin "FFmpeg-LICENSE.txt") -Force }
    if (Test-Path (Join-Path $top "README.txt")) { Copy-Item (Join-Path $top "README.txt") (Join-Path $bin "FFmpeg-README.txt") -Force }
    Write-Host "  FFmpeg 8.0.1 installed to $bin"
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    exit 0
  }
} catch {
  Write-Host "  Failed: $($_.Exception.Message)"
}
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
exit 1
