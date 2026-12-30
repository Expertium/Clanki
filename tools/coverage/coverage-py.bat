@echo off
setlocal

if "%1"=="pylib" (
    set "PYTHONPATH=out/pylib"
    set "source=pylib/anki"
    set "outdir=out\coverage\python-pylib"
    set "tests=pylib/tests"
    set "threshold=63"
) else if "%1"=="qt" (
    set "PYTHONPATH=pylib;out/pylib;out/qt;qt/tools"
    set "source=qt/aqt,qt/tools"
    set "outdir=out\coverage\python-qt"
    set "tests=qt/tests"
    set "threshold=20"
) else (
    echo Usage: %0 [pylib^|qt] [--html]
    exit /b 1
)

set "ANKI_TEST_MODE=1"
set "exclude="
if defined COVERAGE_EXCLUDE_TEST set "exclude=--exclude-test=%COVERAGE_EXCLUDE_TEST%"
if not exist %outdir% mkdir %outdir%
if "%1"=="qt" (
    out\pyenv\Scripts\python tools\coverage\coverage-parallel.py --tests=%tests% --source=%source% --data-file=%outdir%\.coverage %exclude% || exit /b 1
) else (
    out\pyenv\Scripts\python -m coverage run --source=%source% --data-file=%outdir%\.coverage -m pytest -p no:cacheprovider %tests% || exit /b 1
)
out\pyenv\Scripts\python -m coverage json --data-file=%outdir%\.coverage -o %outdir%\coverage-summary.json || exit /b 1
out\pyenv\Scripts\python -m coverage xml --data-file=%outdir%\.coverage -o %outdir%\coverage.xml || exit /b 1
out\pyenv\Scripts\python -m coverage report --data-file=%outdir%\.coverage --fail-under=%threshold% || exit /b 1

if "%2"=="--html" (
    out\pyenv\Scripts\python -m coverage html --data-file=%outdir%\.coverage -d %outdir%\html --fail-under=%threshold% || exit /b 1
    echo Python %1 coverage report: %outdir%\html\index.html
)
