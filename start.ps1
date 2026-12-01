$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$alphaPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $alphaPython)) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12, then run start.ps1 again.' }
}
& $alphaPython -B -c "import cv2, fastapi, imageio_ffmpeg, numpy, onnxruntime as ort, python_multipart, uvicorn; assert 'DmlExecutionProvider' in ort.get_available_providers()"
if ($LASTEXITCODE -ne 0) {
    & $alphaPython -m pip install -r requirements-lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
& $alphaPython -B app.py @args
exit $LASTEXITCODE
