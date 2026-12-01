$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    foreach ($version in '3.12', '3.13') {
        py "-$version" -m venv .venv
        if ($LASTEXITCODE -eq 0) { break }
    }
    if (-not (Test-Path -LiteralPath $venvPython)) { throw 'Install Python 3.12 or 3.13, then run start.ps1 again.' }
}
& $venvPython -B -c "import cv2, fastapi, imageio_ffmpeg, numpy, onnxruntime as ort, python_multipart, uvicorn, websockets, cryptography; assert 'DmlExecutionProvider' in ort.get_available_providers()"
if ($LASTEXITCODE -ne 0) {
    & $venvPython -m pip install -r requirements-lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
& $venvPython -B app.py @args
exit $LASTEXITCODE
