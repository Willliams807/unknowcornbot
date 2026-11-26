@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Build UnknowCornbot EXE

if not exist ".venv\Scripts\python.exe" (
    echo The project virtual environment was not found.
    echo Run: py -3 -m venv .venv
    pause
    exit /b 1
)

echo Installing runtime and EXE build dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -r requirements-build.txt
if errorlevel 1 goto build_failed

echo Running tests before packaging...
".venv\Scripts\python.exe" -m unittest discover -s tests -v
if errorlevel 1 goto build_failed

echo Building the self-contained Windows executable...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean UnknowCornbot.spec
if errorlevel 1 goto build_failed

echo Running the packaged executable self-test...
"dist\UnknowCornbot.exe" --self-test
if errorlevel 1 goto build_failed

echo Creating a clean portable release without local secrets or runtime data...
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference = 'Stop';" ^
  "$project = (Resolve-Path -LiteralPath '.').Path;" ^
  "$distExe = (Resolve-Path -LiteralPath 'dist\UnknowCornbot.exe').Path;" ^
  "$envExample = (Resolve-Path -LiteralPath '.env.example').Path;" ^
  "$readme = (Resolve-Path -LiteralPath 'README.md').Path;" ^
  "$sop = (Resolve-Path -LiteralPath 'SOP.md').Path;" ^
  "$trainingSetup = (Resolve-Path -LiteralPath 'SETUP_TRAINING.bat').Path;" ^
  "$trainingRequirements = (Resolve-Path -LiteralPath 'requirements-train.txt').Path;" ^
  "$training4BitRequirements = (Resolve-Path -LiteralPath 'requirements-train-4bit.txt').Path;" ^
  "$releaseCandidate = Join-Path $project 'release';" ^
  "New-Item -ItemType Directory -Path $releaseCandidate -Force | Out-Null;" ^
  "$release = (Resolve-Path -LiteralPath $releaseCandidate).Path;" ^
  "$projectPrefix = $project.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar;" ^
  "if (-not $release.StartsWith($projectPrefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe release directory.' };" ^
  "$stage = Join-Path $release 'UnknowCornbot';" ^
  "$zip = Join-Path $release 'UnknowCornbot-portable.zip';" ^
  "if (-not (Test-Path -LiteralPath $stage)) { New-Item -ItemType Directory -Path $stage -Force | Out-Null };" ^
  "$resolvedStage = (Resolve-Path -LiteralPath $stage).Path;" ^
  "$releasePrefix = $release.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar;" ^
  "if (-not $resolvedStage.StartsWith($releasePrefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe release staging path.' };" ^
  "New-Item -ItemType Directory -Path (Join-Path $stage 'data') -Force | Out-Null;" ^
  "Copy-Item -LiteralPath $distExe -Destination (Join-Path $stage 'UnknowCornbot.exe');" ^
  "Copy-Item -LiteralPath $envExample -Destination (Join-Path $stage '.env.example');" ^
  "Copy-Item -LiteralPath $readme -Destination (Join-Path $stage 'README.md');" ^
  "Copy-Item -LiteralPath $sop -Destination (Join-Path $stage 'SOP.md');" ^
  "Copy-Item -LiteralPath $trainingSetup -Destination (Join-Path $stage 'SETUP_TRAINING.bat');" ^
  "Copy-Item -LiteralPath $trainingRequirements -Destination (Join-Path $stage 'requirements-train.txt');" ^
  "Copy-Item -LiteralPath $training4BitRequirements -Destination (Join-Path $stage 'requirements-train-4bit.txt');" ^
  "$releaseFiles = @((Join-Path $stage 'UnknowCornbot.exe'), (Join-Path $stage '.env.example'), (Join-Path $stage 'README.md'), (Join-Path $stage 'SOP.md'), (Join-Path $stage 'SETUP_TRAINING.bat'), (Join-Path $stage 'requirements-train.txt'), (Join-Path $stage 'requirements-train-4bit.txt'));" ^
  "foreach ($file in $releaseFiles) { if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw ('Missing release file: ' + $file) } };" ^
  "if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force };" ^
  "Add-Type -AssemblyName System.IO.Compression;" ^
  "Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
  "$stream = [IO.File]::Open($zip, [IO.FileMode]::CreateNew, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None);" ^
  "$archive = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Create, $false);" ^
  "try {" ^
  "  [void]$archive.CreateEntry('UnknowCornbot/');" ^
  "  [void]$archive.CreateEntry('UnknowCornbot/data/');" ^
  "  foreach ($file in $releaseFiles) {" ^
  "    $relative = [IO.Path]::GetFileName($file);" ^
  "    [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file, ('UnknowCornbot/' + $relative), [IO.Compression.CompressionLevel]::Optimal);" ^
  "  };" ^
  "} finally { $archive.Dispose(); $stream.Dispose() };" ^
  "$check = [IO.Compression.ZipFile]::OpenRead($zip);" ^
  "try {" ^
  "  $names = @($check.Entries.FullName);" ^
  "  foreach ($required in @('UnknowCornbot/UnknowCornbot.exe', 'UnknowCornbot/.env.example', 'UnknowCornbot/README.md', 'UnknowCornbot/SOP.md', 'UnknowCornbot/SETUP_TRAINING.bat', 'UnknowCornbot/requirements-train.txt', 'UnknowCornbot/requirements-train-4bit.txt', 'UnknowCornbot/data/')) {" ^
  "    if ($names -notcontains $required) { throw ('Portable ZIP is missing ' + $required) };" ^
  "  };" ^
  "  if ($names -contains 'UnknowCornbot/.env') { throw 'Portable ZIP unexpectedly contains .env.' };" ^
  "  $privateData = @();" ^
  "  foreach ($entryName in $names) { if ($entryName -like 'UnknowCornbot/data/*' -and $entryName -ne 'UnknowCornbot/data/') { $privateData += $entryName } };" ^
  "  if ($privateData.Count -ne 0) { throw 'Portable ZIP unexpectedly contains runtime data.' };" ^
  "} finally { $check.Dispose() };" ^
  "Write-Host ('Verified portable ZIP: ' + $zip)"
if errorlevel 1 goto build_failed

echo.
echo Build complete:
echo   release\UnknowCornbot\UnknowCornbot.exe
echo   release\UnknowCornbot-portable.zip
echo.
echo The EXE embeds Python and project dependencies. Ollama and its model are
echo intentionally external because model files are several gigabytes.
pause
exit /b 0

:build_failed
echo.
echo Build failed. Review the error above.
pause
exit /b 1
