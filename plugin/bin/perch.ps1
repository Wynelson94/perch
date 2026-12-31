# Perch for PowerShell: finds Python 3.9 or newer and runs Perch with it. The words travel as one
# piece of plain text, because Windows PowerShell breaks quotes and drops empty words when it starts
# a program. Only ASCII in here: it reads files without a mark in the code page of the country.

$main = Join-Path (Split-Path -Parent $PSScriptRoot) 'main.py'
$json = ConvertTo-Json -Compress -InputObject @($args | ForEach-Object { "$_" })
$words = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
try { [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false } catch { } # no console

foreach ($name in 'py', 'python3', 'python') {
    $python = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $python) { continue }
    $version = @(if ($name -eq 'py') { '-3' })
    & $python @version -E -s -S -X utf8 $main --words $words
    if ($LASTEXITCODE -in 0, 1) { exit $LASTEXITCODE } # anything else: too old, or not a Python
}
[Console]::Error.WriteLine('Perch needs Python 3.9 or newer.')
exit 1
