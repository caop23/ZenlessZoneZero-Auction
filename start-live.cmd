@echo off
setlocal
cd /d "%~dp0"
set "AUCTION_ENV_ROOT=%~dp0.runtime"
if not exist "%AUCTION_ENV_ROOT%\auction-env\Scripts\python.exe" set "AUCTION_ENV_ROOT=%~dp0..\..\work"
set "AUCTION_PYTHON=%AUCTION_ENV_ROOT%\auction-env\Scripts\python.exe"
if not exist "%AUCTION_PYTHON%" (
  echo Install Python 3.12 and the dependencies as described in README.md.
  pause
  exit /b 1
)
if exist "%AUCTION_ENV_ROOT%\ocr-data\chi_sim.traineddata" if exist "%AUCTION_ENV_ROOT%\ocr-data\eng.traineddata" set "TESSDATA_PREFIX=%AUCTION_ENV_ROOT%\ocr-data"
if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set "PATH=%PATH%;%ProgramFiles%\Tesseract-OCR"
"%AUCTION_PYTHON%" -B -m auction.server --port 18768 --state ".runtime\auction-lab-session.json" --reuse
if errorlevel 1 pause
