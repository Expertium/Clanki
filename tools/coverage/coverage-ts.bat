@echo off
setlocal

set "outdir=out\coverage\typescript"
set "YARN=out\extracted\node\yarn.cmd"

if not exist %outdir% mkdir %outdir%

rem Count every mapped line, blank ones included: skipping blank lines makes the
rem total depend on the source map of the installed Svelte compiler. See the
rem bash version of this script and docs/testing-coverage.md.
set "COVERAGE_ARGS=--coverage.enabled true --coverage.provider=v8 --coverage.ignoreEmptyLines=false --coverage.reporter=text-summary --coverage.reporter=lcov --coverage.reporter=json-summary"
if "%1"=="--html" set "COVERAGE_ARGS=%COVERAGE_ARGS% --coverage.reporter=html"

%YARN% vitest:once %COVERAGE_ARGS% --coverage.reportsDirectory=..\%outdir% --coverage.thresholds.lines=5 || exit /b 1

if "%1"=="--html" (
    echo TypeScript coverage report: %outdir%\index.html
)
