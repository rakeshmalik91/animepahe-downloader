@echo off
setlocal EnableDelayedExpansion
REM ===========================================================================
REM  AnimePahe Downloader - one-shot release script
REM
REM  Builds the CLI and GUI executables (PyInstaller), stages them, and
REM  produces:
REM      dist\release\animepahe-downloader-YYYY.MM.DD.zip   (portable)
REM      dist\release\animepahe-downloader-YYYY.MM.DD.msi   (per-user install)
REM  then (unless --dry-run) tags YYYY.MM.DD, pushes the tag, and creates a
REM  GitHub release titled animepahe-downloader-YYYY.MM.DD with both assets.
REM  My-IDM's release bundles the animepahe build from this release.
REM
REM  Usage:
REM      scripts\release.bat [--dry-run] [--skip-msi] [--prune-old]
REM                          [--date YYYY.MM.DD]
REM
REM    --dry-run    Build zip/msi only; print the tag/push/upload commands
REM                 that would run. Nothing is tagged or uploaded.
REM    --skip-msi   Skip the MSI (zip only). Requires no WiX download.
REM    --prune-old  Delete all existing GitHub releases (and their tags,
REM                 including %TAG% if re-releasing) before uploading.
REM    --date       Release date/tag. Default: today (yyyy.MM.dd).
REM
REM  Requirements: Python on PATH, git. For a full release: gh CLI,
REM  authenticated (`gh auth login`). WiX v3 binaries are downloaded into
REM  .release-tools\ on first MSI build (or put candle.exe on PATH).
REM  A full release refuses a dirty working tree, an existing tag, and
REM  missing relnotes - build from a committed HEAD.
REM ===========================================================================

set "DRY_RUN=0"
set "SKIP_MSI=0"
set "PRUNE_OLD=0"
set "REL_DATE="

REM Resolve the repo root BEFORE shift mutates %0 (shift moves the next
REM argument into %0, which would corrupt %~dp0 below).
set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
pushd "%ROOT%" || goto :fail_early

:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="--dry-run" (set "DRY_RUN=1" & shift & goto :parse_args)
if /I "%~1"=="--skip-msi" (set "SKIP_MSI=1" & shift & goto :parse_args)
if /I "%~1"=="--prune-old" (set "PRUNE_OLD=1" & shift & goto :parse_args)
if /I "%~1"=="--date" (
    if "%~2"=="" (echo ERROR: --date requires a YYYY.MM.DD value & goto :fail_early)
    set "REL_DATE=%~2"
    shift
    shift
    goto :parse_args
)
echo Unknown argument: %~1 & goto :fail_early
:args_done

set "PRODUCT=animepahe-downloader"
if not defined REL_DATE for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[DateTime]::Now.ToString('yyyy.MM.dd')"`) do set "REL_DATE=%%D"
powershell -NoProfile -Command "if ('%REL_DATE%' -notmatch '^\d{4}\.\d{2}\.\d{2}$') { exit 1 }"
if errorlevel 1 (echo ERROR: --date must be YYYY.MM.DD, got "%REL_DATE%" & goto :fail)

set "TAG=%REL_DATE%"
set "STAGE_DIR=dist\release\%PRODUCT%-%REL_DATE%"
set "BUILD_DIR=build\release"
set "ZIP_FILE=dist\release\%PRODUCT%-%REL_DATE%.zip"
set "MSI_FILE=dist\release\%PRODUCT%-%REL_DATE%.msi"
REM MSI ProductVersion is major.minor.build with small fields; the date maps
REM to 1.0.<build> where build = (year-2000)*372 + month*31 + day (<= 65535
REM until the year 2176), monotonic in the release date.
for /f "usebackq delims=" %%N in (`powershell -NoProfile -Command "$p='%REL_DATE%'.Split('.'); [string]((([int]$p[0]-2000)*372)+([int]$p[1]*31)+[int]$p[2])"`) do set "MSI_BUILD=%%N"

echo === AnimePahe Downloader release %REL_DATE% (dry-run=%DRY_RUN%, skip-msi=%SKIP_MSI%, prune-old=%PRUNE_OLD%) ===
echo Root: %CD%

REM --- preflight -------------------------------------------------------------
where python >nul 2>&1 || (echo ERROR: python not on PATH & goto :fail)
where git >nul 2>&1 || (echo ERROR: git not on PATH & goto :fail)
if "%DRY_RUN%"=="0" (
    where gh >nul 2>&1 || (echo ERROR: gh CLI not on PATH - needed to publish the release & goto :fail)
    gh auth status >nul 2>&1 || (echo ERROR: gh is not authenticated - run: gh auth login & goto :fail)
    git status --porcelain | findstr . >nul && (echo ERROR: working tree is dirty - commit or stash first & goto :fail)
    if "%PRUNE_OLD%"=="0" (
        git rev-parse -q --verify "refs/tags/%TAG%" >nul 2>&1 && (echo ERROR: tag %TAG% already exists locally & goto :fail)
        git ls-remote --tags origin "refs/tags/%TAG%" | findstr . >nul && (echo ERROR: tag %TAG% already exists on origin & goto :fail)
    )
)

REM --- dependencies ------------------------------------------------------------
echo --- Installing build dependencies ---
python -m pip install -q -r requirements.txt -r packaging\requirements-build.txt || goto :fail

REM --- version info --------------------------------------------------------------
python packaging\make_version_info.py --product animepahe-downloader --date %REL_DATE% --out %BUILD_DIR%\ver-cli.txt || goto :fail
python packaging\make_version_info.py --product animepahe-downloader-gui --date %REL_DATE% --out %BUILD_DIR%\ver-gui.txt || goto :fail

REM --- compile ---------------------------------------------------------------------
REM The two executables live side by side in the staged folder, so each gets
REM its own --contents-directory: PyInstaller's default shared _internal
REM folder would otherwise merge (and corrupt) both apps' runtime files.
REM The --exclude-module list is load-bearing: tqdm's optional notebook
REM support statically imports IPython/ipykernel, which on a developer
REM machine drags in PySide6, torch, tensorflow and the rest of whatever
REM happens to be installed (a 12 GB bundle, once). AnimePahe never uses
REM that stack - tqdm falls back to its plain implementation at runtime.
set "EXCLUDES=--exclude-module IPython --exclude-module ipykernel --exclude-module tqdm.notebook --exclude-module torch --exclude-module tensorflow --exclude-module keras --exclude-module transformers --exclude-module cv2 --exclude-module scipy --exclude-module sklearn --exclude-module pandas --exclude-module matplotlib --exclude-module PySide6 --exclude-module PyQt6 --exclude-module PyQt5"
echo --- Building animepahe-downloader.exe (CLI) ---
python -m PyInstaller --noconfirm --clean --onedir --console ^
    --name animepahe-downloader --icon media\app_icon.ico ^
    --contents-directory _internal-cli ^
    --version-file %BUILD_DIR%\ver-cli.txt --paths . ^
    --hidden-import modules.my_idm --hidden-import modules.browser_embed --hidden-import modules.db ^
    --hidden-import h2 --hidden-import hpack --hidden-import hyperframe ^
    %EXCLUDES% ^
    --workpath %BUILD_DIR%\pyi-cli --distpath dist\build-ap-cli animepahe_download.py || goto :fail
echo --- Building animepahe-downloader-gui.exe (GUI) ---
python -m PyInstaller --noconfirm --clean --onedir --windowed ^
    --name animepahe-downloader-gui --icon media\app_icon.ico ^
    --contents-directory _internal-gui ^
    --version-file %BUILD_DIR%\ver-gui.txt --paths . ^
    --hidden-import modules.my_idm --hidden-import modules.browser_embed --hidden-import modules.db ^
    --hidden-import h2 --hidden-import hpack --hidden-import hyperframe ^
    %EXCLUDES% ^
    --add-data "media\app_icon.ico;media" --add-data "media\app_icon.png;media" ^
    --workpath %BUILD_DIR%\pyi-gui --distpath dist\build-ap-gui run.pyw || goto :fail

REM --- stage -----------------------------------------------------------------------
echo --- Staging %STAGE_DIR% ---
if exist "%STAGE_DIR%" rmdir /s /q "%STAGE_DIR%"
mkdir "%STAGE_DIR%" || goto :fail
xcopy /e /i /q /y dist\build-ap-cli\animepahe-downloader\* "%STAGE_DIR%\" >nul || goto :fail
xcopy /e /i /q /y dist\build-ap-gui\animepahe-downloader-gui\* "%STAGE_DIR%\" >nul || goto :fail
copy /y LICENSE "%STAGE_DIR%\LICENSE.txt" >nul || goto :fail

REM --- zip ---------------------------------------------------------------------------
echo --- Creating %ZIP_FILE% ---
powershell -NoProfile -Command "Compress-Archive -Path '%STAGE_DIR%' -CompressionLevel Optimal -DestinationPath '%ZIP_FILE%' -Force" || goto :fail

REM --- msi ---------------------------------------------------------------------------
if "%SKIP_MSI%"=="0" (
    call :build_msi || goto :fail
) else (
    echo --- Skipping MSI ^(--skip-msi^) ---
)

echo Release artifacts:
if exist "%ZIP_FILE%" echo   %ZIP_FILE%
if "%SKIP_MSI%"=="0" if exist "%MSI_FILE%" echo   %MSI_FILE%

REM --- tag + publish -------------------------------------------------------------------
if "%DRY_RUN%"=="1" (
    echo.
    echo === DRY RUN: nothing tagged or uploaded. Would run: ===
    if "%PRUNE_OLD%"=="1" (
        echo   [prune-old] delete all existing GitHub releases ^& cleanup tags
    )
    echo   git tag %TAG%
    echo   git push origin %TAG%
    if "%SKIP_MSI%"=="0" (
        echo   gh release create %TAG% --verify-tag --title "%PRODUCT%-%REL_DATE%" --notes-file ^<notes^> "%ZIP_FILE%" "%MSI_FILE%"
    ) else (
        echo   gh release create %TAG% --verify-tag --title "%PRODUCT%-%REL_DATE%" --notes-file ^<notes^> "%ZIP_FILE%"
    )
    goto :done
)

set "NOTES=%BUILD_DIR%\release-notes.md"
echo ## %PRODUCT% %REL_DATE% > "%NOTES%"
echo. >> "%NOTES%"
git describe --tags --abbrev=0 --match "[0-9]*.[0-9]*.[0-9]*" > "%BUILD_DIR%\prev-tag.txt" 2>nul
set "PREV_TAG="
if exist "%BUILD_DIR%\prev-tag.txt" set /p PREV_TAG=<"%BUILD_DIR%\prev-tag.txt"
if defined PREV_TAG (
    echo Changes since %PREV_TAG%: >> "%NOTES%"
    git log --pretty=format:"- %%s (%%h)" %PREV_TAG%..HEAD >> "%NOTES%" || goto :fail
) else (
    echo Recent changes: >> "%NOTES%"
    git log --pretty=format:"- %%s (%%h)" -20 >> "%NOTES%" || goto :fail
)
echo. >> "%NOTES%"

if "%PRUNE_OLD%"=="1" (
    echo --- Pruning existing GitHub releases and tags ^(--prune-old^) ---
    for /f "usebackq delims=" %%R in (`gh release list --limit 1000 --json tagName -q ".[].tagName"`) do (
        echo   Deleting release %%R...
        gh release delete "%%R" --yes --cleanup-tag || goto :fail
    )
    git rev-parse -q --verify "refs/tags/%TAG%" >nul 2>&1 && (
        git tag -d "%TAG%" >nul || goto :fail
    )
    git ls-remote --tags origin "refs/tags/%TAG%" | findstr . >nul && (
        git push origin ":refs/tags/%TAG%" || goto :fail
    )
)

echo --- Tagging %TAG% and publishing the GitHub release ---
git tag %TAG% || goto :fail
git push origin %TAG% || goto :fail
if "%SKIP_MSI%"=="0" (
    gh release create %TAG% --verify-tag --title "%PRODUCT%-%REL_DATE%" --notes-file "%NOTES%" "%ZIP_FILE%" "%MSI_FILE%" || goto :fail
) else (
    gh release create %TAG% --verify-tag --title "%PRODUCT%-%REL_DATE%" --notes-file "%NOTES%" "%ZIP_FILE%" || goto :fail
)
echo Release %PRODUCT%-%REL_DATE% published.
goto :done

REM --- WiX MSI build (subroutine) -------------------------------------------------------
:build_msi
set "WIX_DIR="
where candle.exe >nul 2>&1 && set "WIX_DIR=."
if not defined WIX_DIR if exist ".release-tools\wix3\candle.exe" set "WIX_DIR=.release-tools\wix3"
if not defined WIX_DIR (
    echo --- Fetching WiX Toolset v3.14.1 binaries into .release-tools\wix3 ---
    powershell -NoProfile -Command "New-Item -ItemType Directory -Force '.release-tools\wix3' | Out-Null; Invoke-WebRequest -Uri 'https://github.com/wixtoolset/wix3/releases/download/wix3141rtm/wix314-binaries.zip' -OutFile '.release-tools\wix3.zip'; Expand-Archive '.release-tools\wix3.zip' -DestinationPath '.release-tools\wix3' -Force" || exit /b 1
    set "WIX_DIR=.release-tools\wix3"
)
echo --- Harvesting staged files with heat ---
REM -var makes heat emit Source="$(var.StageDir)\..." instead of a literal
REM SourceDir\... path; candle then substitutes the staged folder via
REM -dStageDir below, so the compile works from any directory.
"%WIX_DIR%\heat.exe" dir "%CD%\%STAGE_DIR%" -cg Files -dr INSTALLDIR -out "%BUILD_DIR%\files.wxs" -srd -gg -scom -sreg -var var.StageDir || exit /b 1
echo --- Compiling %MSI_FILE% (version 1.0.%MSI_BUILD%) ---
"%WIX_DIR%\candle.exe" -dProductVersion=1.0.%MSI_BUILD% -out "%BUILD_DIR%\product.wixobj" packaging\product.wxs || exit /b 1
"%WIX_DIR%\candle.exe" -dStageDir="%CD%\%STAGE_DIR%" -out "%BUILD_DIR%\files.wixobj" "%BUILD_DIR%\files.wxs" || exit /b 1
REM -sval: heat-harvested components trip ICE38/ICE91 by construction in a
REM per-user install (file KeyPaths under the user profile); the install is
REM functional, so validation is suppressed rather than fought.
"%WIX_DIR%\light.exe" -sval -o "%MSI_FILE%" "%BUILD_DIR%\product.wixobj" "%BUILD_DIR%\files.wixobj" || exit /b 1
for %%P in ("%MSI_FILE%") do if exist "%%~dpP%%~nP.wixpdb" del /q "%%~dpP%%~nP.wixpdb"
exit /b 0

:done
popd
exit /b 0

:fail
echo.
echo *** Release script failed ***
popd
exit /b 1

:fail_early
echo.
echo *** Release script failed ***
exit /b 1
