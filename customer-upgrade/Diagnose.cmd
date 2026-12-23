@echo off
setlocal
set "PLC_DIAG_DIR=%~dp0"
set "PLC_DIAG_REPORT=%TEMP%\PLC-BMS-Data-Console-Diagnostics-%RANDOM%-%RANDOM%.txt"
powershell.exe -NoLogo -NoProfile -NonInteractive -Command ^
  "& {" ^
  "$started = Get-Date;" ^
  "$exe = Join-Path $env:PLC_DIAG_DIR 'PLC-BMS-Data-Console.exe';" ^
  "'PLC BMS Data Console startup diagnosis';" ^
  "'Time: ' + $started.ToString('o');" ^
  "'Windows version: ' + [Environment]::OSVersion.Version;" ^
  "'64-bit OS: ' + [Environment]::Is64BitOperatingSystem;" ^
  "'Architecture: ' + $env:PROCESSOR_ARCHITECTURE + ' ' + $env:PROCESSOR_ARCHITEW6432;" ^
  "'Executable: ' + $exe;" ^
  "foreach ($name in 'PLC-BMS-Data-Console.exe','_internal\python312.dll','_internal\index.html') {" ^
  "$file = Join-Path $env:PLC_DIAG_DIR $name;" ^
  "if (Test-Path -LiteralPath $file -PathType Leaf) { 'Found: ' + $name + ' (' + (Get-Item -LiteralPath $file).Length + ' bytes)' }" ^
  "else { 'Missing: ' + $name }" ^
  "};" ^
  "if (Test-Path -LiteralPath $exe -PathType Leaf) {" ^
  "try { $hash = [Security.Cryptography.SHA256]::Create(); try { $stream = [IO.File]::OpenRead($exe); try { 'SHA-256: ' + [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') } finally { $stream.Dispose() } } finally { $hash.Dispose() } } catch { 'Hash unavailable: ' + $_.Exception.Message };" ^
  "try { 'Signature: ' + (Get-AuthenticodeSignature -LiteralPath $exe -ErrorAction Stop).Status } catch { 'Signature unavailable: ' + $_.Exception.Message };" ^
  "$zone = Get-Content -LiteralPath $exe -Stream Zone.Identifier -ErrorAction SilentlyContinue;" ^
  "$zoneId = $zone -match '^ZoneId=';" ^
  "if ($zoneId) { 'Download zone: ' + $zoneId } else { 'Download zone: unavailable or not present' };" ^
  "'File permissions:'; & icacls.exe $exe;" ^
  "'Starting the packaged executable in diagnostic mode:';" ^
  "$process = New-Object System.Diagnostics.Process;" ^
  "$process.StartInfo.FileName = $exe;" ^
  "$process.StartInfo.Arguments = '--startup-check';" ^
  "$process.StartInfo.WorkingDirectory = $env:PLC_DIAG_DIR;" ^
  "$process.StartInfo.UseShellExecute = $false;" ^
  "$process.StartInfo.RedirectStandardOutput = $true;" ^
  "$process.StartInfo.RedirectStandardError = $true;" ^
  "try {" ^
  "[void]$process.Start();" ^
  "$out = $process.StandardOutput.ReadToEndAsync();" ^
  "$err = $process.StandardError.ReadToEndAsync();" ^
  "if (-not $process.WaitForExit(20000)) { 'Startup did not finish within 20 seconds.'; $process.Kill(); $process.WaitForExit() };" ^
  "'Exit code: ' + $process.ExitCode + (' (0x{0:X8})' -f $process.ExitCode);" ^
  "if ($out.Result) { 'Output: ' + $out.Result.Trim() };" ^
  "if ($err.Result) { 'Errors: ' + $err.Result.Trim() };" ^
  "} catch {" ^
  "for ($cause = $_.Exception; $null -ne $cause; $cause = $cause.InnerException) {" ^
  "'Launch error: ' + $cause.Message;" ^
  "if ($cause -is [ComponentModel.Win32Exception]) { 'Win32 error: ' + $cause.NativeErrorCode }" ^
  "}" ^
  "} finally { $process.Dispose() }" ^
  "};" ^
  "'Application startup log:';" ^
  "$log = Join-Path $env:LOCALAPPDATA 'PLC-BMS-Data-Console\startup.log';" ^
  "$logFile = Get-Item -LiteralPath $log -ErrorAction SilentlyContinue;" ^
  "if ($logFile -and $logFile.LastWriteTime -ge $started.AddSeconds(-2)) { Get-Content -LiteralPath $log -Encoding UTF8 -Tail 60 }" ^
  "else { 'No startup log was written by this attempt.' };" ^
  "'Related Windows events from the last 30 minutes:';" ^
  "foreach ($channel in 'Microsoft-Windows-CodeIntegrity/Operational','Microsoft-Windows-AppLocker/EXE and DLL','Microsoft-Windows-Windows Defender/Operational','Application') {" ^
  "'Channel: ' + $channel;" ^
  "try {" ^
  "$events = Get-WinEvent -FilterHashtable @{LogName=$channel; StartTime=$started.AddMinutes(-30)} -MaxEvents 150 -ErrorAction Stop;" ^
  "$eventsForTool = $events | Where-Object { $_.Message -match 'PLC-BMS-Data-Console|python312\.dll' };" ^
  "if ($eventsForTool) { $eventsForTool | Select-Object -First 10 TimeCreated,Id,ProviderName,Message | Format-List }" ^
  "else { 'No matching events.' }" ^
  "} catch { 'Event log unavailable or empty: ' + $_.Exception.Message }" ^
  "}" ^
  "} *>&1 | Out-File -LiteralPath $env:PLC_DIAG_REPORT -Encoding utf8 -Width 200"
if not exist "%PLC_DIAG_REPORT%" (
    echo Could not create the diagnostic report.
    pause
    exit /b 1
)
echo Diagnostic report: "%PLC_DIAG_REPORT%"
if /I not "%~1"=="--no-open" notepad.exe "%PLC_DIAG_REPORT%"
