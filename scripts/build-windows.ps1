param(
    [string]$Python = "python",
    [string]$DistPath = "dist",
    [switch]$DesktopOnly
)
$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$previousCacheDir = $env:PYINSTALLER_CONFIG_DIR
Push-Location -LiteralPath $projectRoot
try {
    # Pin the SDK, verify its bytes on every build, and only ship the x64
    # .NET Framework controls, their loader, and the accompanying notices.
    $version = "1.0.4443.33"
    $expected = "A570CB0767DB31C525040C4F889AA32CEDBD71FF92D5FC2E0E98B85F9530D44B"
    $sdk = (New-Item -ItemType Directory -Path "build/windows-sdk" -Force).FullName
    $desktop = (New-Item -ItemType Directory -Path "build/desktop" -Force).FullName
    $package = Join-Path $sdk "Microsoft.Web.WebView2.$version.nupkg"
    $compiler = Join-Path $env:SystemRoot "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if (-not (Test-Path -LiteralPath $compiler)) { throw "Install the x64 .NET Framework 4.8 compiler." }
    if (-not (Test-Path -LiteralPath $package)) {
        $uri = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
        Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile "$package.part"
        if ((Get-FileHash -LiteralPath "$package.part" -Algorithm SHA256).Hash -ne $expected) {
            throw "The downloaded WebView2 SDK did not match the expected SHA-256."
        }
        Move-Item -LiteralPath "$package.part" -Destination $package
    }
    if ((Get-FileHash -LiteralPath $package -Algorithm SHA256).Hash -ne $expected) {
        throw "The WebView2 SDK did not match the expected SHA-256."
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($package)
    $extras = @()
    try {
        foreach ($part in @("lib/net462/Microsoft.Web.WebView2.Core.dll",
                            "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
                            "runtimes/win-x64/native/WebView2Loader.dll", "LICENSE.txt", "NOTICE.txt")) {
            $entry = $zip.GetEntry($part)
            $dest = Join-Path $desktop $entry.Name
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $dest, $true)
            if ($entry.Name.EndsWith(".dll")) { $extras += @("--add-data", "${dest}:quotahawk/desktop") }
        }
    } finally {
        $zip.Dispose()
    }
    $window = Join-Path $desktop "QuotaHawk.Window.exe"
    & $compiler /nologo /target:winexe /optimize+ /platform:x64 /codepage:65001 "/out:$window" `
        "/win32icon:$projectRoot\quotahawk\static\quotahawk.ico" "/win32manifest:$projectRoot\windows\QuotaHawk.manifest" `
        /reference:System.Windows.Forms.dll /reference:System.Drawing.dll `
        "/reference:$desktop\Microsoft.Web.WebView2.Core.dll" `
        "/reference:$desktop\Microsoft.Web.WebView2.WinForms.dll" "$projectRoot\windows\QuotaHawk.cs"
    if ($LASTEXITCODE -ne 0) { throw "QuotaHawk window build failed." }
    if ($DesktopOnly) { Write-Output $window; return }

    $reader = & $Python -B -c "from quotahawk.index import zstd; print(zstd.__name__ if zstd else '')"
    if ($LASTEXITCODE -ne 0 -or -not $reader) { throw "Install the archive reader with python -m pip install -r requirements.txt." }
    $inputs = (& $Python -B scripts/release.py --prepare-windows | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or -not $inputs.version) { throw "Version or dependency notices are missing." }
    foreach ($notice in $inputs.notices) {
        $extras += @("--add-data", "${projectRoot}/build/notices/${notice}:quotahawk/notices")
    }
    foreach ($asset in $inputs.assets) {
        $extras += @("--add-data", "${projectRoot}/quotahawk/static/${asset}:quotahawk/static")
    }

    $env:PYINSTALLER_CONFIG_DIR = Join-Path $projectRoot "build/pyinstaller-cache"
    & $Python -m PyInstaller --noconfirm --onefile --noupx --name QuotaHawk --console `
        --hide-console hide-early --workpath build/work --specpath build --distpath $DistPath `
        @extras --add-data "${window}:quotahawk/desktop" `
        --icon "${projectRoot}/quotahawk/static/quotahawk.ico" --version-file "${projectRoot}/build/windows-version.txt" `
        --add-data "${projectRoot}/LICENSE:quotahawk/notices" monitor.py
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
    $exe = (Resolve-Path -LiteralPath (Join-Path $DistPath "QuotaHawk.exe")).ProviderPath
    if ((Get-Item -LiteralPath $exe).VersionInfo.ProductVersion -ne $inputs.version) {
        throw "The EXE product version does not match the source."
    }
    $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText("$exe.sha256", "$hash  QuotaHawk.exe`n")
    Write-Output $exe
} finally {
    [Environment]::SetEnvironmentVariable("PYINSTALLER_CONFIG_DIR", $previousCacheDir, "Process")
    Pop-Location
}
