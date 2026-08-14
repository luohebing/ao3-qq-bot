$ErrorActionPreference = "Stop"
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env"; Write-Host "Created .env; fill in local values before starting." }
$python = $null
$pythonVersion = $null
foreach ($version in @("3.12", "3.11")) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & py "-$version" -c "import sys; print(sys.executable)" 2>$null | Out-Null
    $ErrorActionPreference = $previousPreference
    if ($LASTEXITCODE -eq 0) {
        $python = @("py", "-$version")
        $pythonVersion = $version
        break
    }
}
if ($null -eq $python) { throw 'Python 3.11 or 3.12 is required. Install one and rerun this script.' }
if ($pythonVersion -ne '3.12') { Write-Warning 'Python 3.12 is not installed; using compatible Python 3.11 for this isolated environment.' }
& $python[0] $python[1] -m venv .venv-bot
& .\.venv-bot\Scripts\python -m pip install --upgrade pip
& .\.venv-bot\Scripts\python -m pip install -e '.[dev]'
Write-Host 'Base setup complete. Local translation packages and model weights were not installed; configure DeepL/Azure tokens in .env first.'
