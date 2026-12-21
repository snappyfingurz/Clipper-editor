# setup.ps1 - installs everything Clip Watcher needs on Windows.
# Run it from this folder in PowerShell:
#     powershell -ExecutionPolicy Bypass -File .\setup.ps1
# Safe to run again; it skips anything already installed.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # makes Invoke-WebRequest much faster
Set-Location $PSScriptRoot

function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }

Write-Host "== 1/3  streamlink, ffmpeg, python (via winget)" -ForegroundColor Cyan
if (-not (Have "streamlink")) { winget install -e --id Streamlink.Streamlink --accept-source-agreements --accept-package-agreements } else { Write-Host "streamlink already installed" }
if (-not (Have "ffmpeg"))     { winget install -e --id Gyan.FFmpeg          --accept-source-agreements --accept-package-agreements } else { Write-Host "ffmpeg already installed" }
$py = (Have "python") -and ((& python --version 2>&1) -match "Python 3\.(1[1-9])")
if (-not $py)                 { winget install -e --id Python.Python.3.12   --accept-source-agreements --accept-package-agreements } else { Write-Host "python already installed" }

Write-Host "== yt-dlp (for clipping ended YouTube streams)" -ForegroundColor Cyan
if (-not (Have "yt-dlp")) { winget install -e --id yt-dlp.yt-dlp --accept-source-agreements --accept-package-agreements } else { Write-Host "yt-dlp already installed; updating it (YouTube changes often)"; winget upgrade -e --id yt-dlp.yt-dlp --accept-source-agreements --accept-package-agreements }

Write-Host "== laugh/scream detection + on-screen game events (optional, ~60 MB)" -ForegroundColor Cyan
& python -m pip install --upgrade numpy onnxruntime rapidocr
$sdir = Join-Path $PSScriptRoot "tools\sound-model"
if (-not (Get-ChildItem $sdir -Recurse -Filter "model.int8.onnx" -ErrorAction SilentlyContinue)) {
    New-Item -ItemType Directory -Force $sdir | Out-Null
    # CED-tiny sound classifier (AudioSet classes: laughter, screaming, music...), from the sherpa-onnx project
    $tb = Join-Path $env:TEMP "ced-tiny.tar.bz2"
    Invoke-WebRequest "https://github.com/k2-fsa/sherpa-onnx/releases/download/audio-tagging-models/sherpa-onnx-ced-tiny-audio-tagging-2024-04-19.tar.bz2" -OutFile $tb
    tar -xjf $tb -C $sdir
    Remove-Item $tb
} else { Write-Host "sound model already downloaded" }

Write-Host "== 2/3  whisper.cpp (whisper-cli.exe)" -ForegroundColor Cyan
$wdir = Join-Path $PSScriptRoot "tools\whisper"
New-Item -ItemType Directory -Force $wdir | Out-Null
if (-not (Test-Path (Join-Path $wdir "whisper-cli.exe"))) {
    $rel = Invoke-RestMethod "https://api.github.com/repos/ggml-org/whisper.cpp/releases/latest" -Headers @{ "User-Agent" = "clipwatcher" }
    # Asset names change between releases, so pick the plain CPU build for 64-bit Windows:
    # a .zip with "x64" in the name and no GPU/accelerator words.
    $zips = $rel.assets | Where-Object { $_.name -match '\.zip$' -and $_.name -match 'x64|win64|amd64' -and $_.name -notmatch 'arm|xcframework|jar|macos|linux' }
    $asset = $zips | Where-Object { $_.name -notmatch 'cublas|cuda|blas|vulkan|openvino|sycl|hip|clblast|opencl' } | Sort-Object { $_.name.Length } | Select-Object -First 1
    if (-not $asset) { $asset = $zips | Where-Object { $_.name -match 'blas' -and $_.name -notmatch 'cublas|cuda' } | Select-Object -First 1 }
    if (-not $asset) {
        Write-Host "Assets in $($rel.tag_name):"; $rel.assets | ForEach-Object { Write-Host "   $($_.name)" }
        throw "Couldn't pick a Windows x64 whisper build automatically - send Claude the list above."
    }
    Write-Host "downloading $($asset.name) from $($rel.tag_name)..."
    $zip = Join-Path $env:TEMP "whisper-bin-x64.zip"
    Invoke-WebRequest $asset.browser_download_url -OutFile $zip
    $tmp = Join-Path $env:TEMP "whisper-unzip"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive $zip $tmp
    # the exe and its DLLs sit together somewhere inside the zip; copy that folder flat
    $exe = Get-ChildItem $tmp -Recurse -Filter "whisper-cli.exe" | Select-Object -First 1
    if (-not $exe) { throw "whisper-cli.exe not found inside the zip" }
    Copy-Item (Join-Path $exe.DirectoryName "*") $wdir -Recurse -Force
    Remove-Item -Recurse -Force $tmp, $zip
} else { Write-Host "whisper-cli.exe already present" }

Write-Host "== 3/3  whisper model ggml-small.en.bin (~470 MB)" -ForegroundColor Cyan
$mdir = Join-Path $wdir "models"
New-Item -ItemType Directory -Force $mdir | Out-Null
$model = Join-Path $mdir "ggml-small.en.bin"
if (-not (Test-Path $model) -or (Get-Item $model).Length -lt 400MB) {
    Invoke-WebRequest "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin" -OutFile $model
} else { Write-Host "model already downloaded" }

Write-Host ""
Write-Host "== Check (open a NEW PowerShell window if streamlink/ffmpeg/python say 'not recognized')" -ForegroundColor Cyan
foreach ($c in "streamlink --version", "ffmpeg -version", "python --version") {
    try { $out = (Invoke-Expression "$c 2>&1" | Select-Object -First 1); Write-Host "OK   $out" -ForegroundColor Green }
    catch { Write-Host "MISSING  $c  (open a new PowerShell window and try again)" -ForegroundColor Yellow }
}
& (Join-Path $wdir "whisper-cli.exe") --help *> $null
if ($LASTEXITCODE -eq 0) { Write-Host "OK   whisper-cli.exe" -ForegroundColor Green } else { Write-Host "whisper-cli.exe did not run (exit $LASTEXITCODE). You may need the VC++ runtime: winget install Microsoft.VCRedist.2015+.x64" -ForegroundColor Yellow }
Write-Host "OK   model: $model ($([math]::Round((Get-Item $model).Length/1MB)) MB)" -ForegroundColor Green
