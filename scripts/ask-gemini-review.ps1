<#
.SYNOPSIS
  Ask Gemini CLI to review local, not-yet-pushed changes before `git push`.

.DESCRIPTION
  Uses the same review prompt as the CI job (.github/gemini-review-prompt.md).
  Gemini runs headless and only receives the diff on stdin, from a temp folder.

  Default scope: everything not on the upstream yet = commits ahead of origin/<Base>
  plus staged and unstaged edits (git diff origin/<Base>).

.EXAMPLE
  .\scripts\ask-gemini-review.ps1                 # all local work vs origin/main
  .\scripts\ask-gemini-review.ps1 -Mode Working   # only uncommitted edits (git diff HEAD)
  .\scripts\ask-gemini-review.ps1 -Mode Staged    # only staged edits (git diff --cached)
  .\scripts\ask-gemini-review.ps1 -OutFile review.md

.NOTES
  Needs: git, Gemini CLI (`npm install -g @google/gemini-cli`) logged in or GEMINI_API_KEY set.
  Saved as UTF-8 with BOM so Windows PowerShell 5.1 reads the Arabic text correctly.
#>
[CmdletBinding()]
param(
    [ValidateSet('Unpushed', 'Working', 'Staged')]
    [string]$Mode = 'Unpushed',
    [string]$Base = 'main',
    [string]$Model,
    [string]$OutFile,
    [int]$MaxBytes = 300000
)

$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

if (-not (Get-Command gemini -ErrorAction SilentlyContinue)) {
    throw 'Gemini CLI غير مثبت: npm install -g @google/gemini-cli'
}
$root = (git rev-parse --show-toplevel 2>$null)
if (-not $root) { throw 'شغّل السكربت داخل مستودع titan-ai.' }
$root = $root.Trim()

$promptFile = Join-Path $root '.github/gemini-review-prompt.md'
if (-not (Test-Path $promptFile)) { throw "ملف التعليمات غير موجود: $promptFile" }

switch ($Mode) {
    'Unpushed' {
        git -C $root fetch -q origin $Base
        if ($LASTEXITCODE -ne 0) { throw "تعذر جلب origin/$Base" }
        $diffArgs = @('diff', "origin/$Base")
    }
    'Working' { $diffArgs = @('diff', 'HEAD') }
    'Staged'  { $diffArgs = @('diff', '--cached') }
}

# Read git output as UTF-8 bytes (PS 5.1 would otherwise mangle Arabic text).
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = 'git'
$psi.Arguments = (@('-C', "`"$root`"", '-c', 'core.quotepath=off') + $diffArgs) -join ' '
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.StandardOutputEncoding = $utf8
$p = [System.Diagnostics.Process]::Start($psi)
$diff = $p.StandardOutput.ReadToEnd()
$p.WaitForExit()
if ($p.ExitCode -ne 0) { throw "git $($diffArgs -join ' ') فشل (exit $($p.ExitCode))" }

if ([string]::IsNullOrWhiteSpace($diff)) {
    Write-Host "لا توجد تعديلات للمراجعة ($Mode)." -ForegroundColor Yellow
    exit 0
}

$bytes = $utf8.GetByteCount($diff)
$note = ''
if ($bytes -gt $MaxBytes) {
    $diff = $diff.Substring(0, [Math]::Min($diff.Length, $MaxBytes))
    $note = "`n`n> ⚠️ الفروقات $bytes بايت؛ رُوجع أول $MaxBytes فقط."
}

$stdinText = (Get-Content -Raw -Encoding UTF8 $promptFile) + "`n`n----- BEGIN DIFF -----`n" + $diff + "`n----- END DIFF -----`n"
$tmpIn = Join-Path $env:TEMP ("titan-gemini-" + [guid]::NewGuid().ToString('N') + '.txt')
$tmpErr = "$tmpIn.err"
[System.IO.File]::WriteAllText($tmpIn, $stdinText, $utf8)

$geminiArgs = '--skip-trust --approval-mode plan -o text -p "Review the diff above, following the instructions at the top. Answer in Arabic."'
if ($Model) { $geminiArgs = "-m $Model $geminiArgs" }

Write-Host "Gemini يراجع $bytes بايت من الفروقات ($Mode)..." -ForegroundColor Cyan
try {
    # Run from an empty dir so Gemini sees only stdin, not the repo files
    # (trusting an empty dir is safe and keeps read-only `plan` mode).
    # stderr goes to a file: PS 5.1 turns native stderr lines into errors.
    $cwd = Join-Path $env:TEMP 'titan-gemini-cwd'
    New-Item -ItemType Directory -Force $cwd | Out-Null
    Push-Location $cwd
    $review = cmd /c "gemini $geminiArgs < `"$tmpIn`" 2> `"$tmpErr`""
    $rc = $LASTEXITCODE
    $errText = if (Test-Path $tmpErr) { Get-Content -Raw -Encoding UTF8 $tmpErr } else { '' }
} finally {
    Pop-Location
    Remove-Item $tmpIn, $tmpErr -Force -ErrorAction SilentlyContinue
}
if ($rc -ne 0) { throw "Gemini CLI فشل (exit $rc): $errText" }

$text = ($review -join "`n") + $note
Write-Output $text
if ($OutFile) {
    $outPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutFile)
    [System.IO.File]::WriteAllText($outPath, $text, $utf8)
    Write-Host "حُفظ التقرير في $outPath" -ForegroundColor Green
}
