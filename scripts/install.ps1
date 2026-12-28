# Cue Windows One-Line Installer & Launcher (100% Pure ASCII, BOM-free, PS 5.1 & PS 7 compatible)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function _CueMsg([string]$b) {
    return [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($b))
}

function Test-CueHealth([string]$u) {
    try {
        $req = [System.Net.WebRequest]::Create("$u/healthz")
        $req.Proxy = $null
        $req.Timeout = 2000
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        return ($code -eq 200)
    } catch {
        return $false
    }
}

$ForceUpdate = ($env:CUE_UPDATE -eq "1") -or ($args -contains "--update") -or ($args -contains "-u")
$Port = if ($env:CUE_PORT) { $env:CUE_PORT } else { "8766" }
$MirrorBase = if ($env:CUE_MIRROR_BASE) { $env:CUE_MIRROR_BASE.TrimEnd("/") } else { "https://cue.mukicheung.com" }
$Url = "http://127.0.0.1:$Port"

if ((-not $ForceUpdate) -and (Test-CueHealth $Url)) {
    Write-Host (_CueMsg "Q3VlIOW3suWcqOi/kOihjO+8jOato+WcqOaJk+W8gOa1j+iniOWZqO+8mg==") $Url -ForegroundColor Green
    Start-Process $Url
    return
}

function Fetch-CueSource([string]$DestDir) {
    New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
    Push-Location -LiteralPath $DestDir
    try {
        $PkgName = "_cue_pkg.tar.gz"
        $Downloaded = $false
        foreach ($Src in @("$MirrorBase/cue-latest.tar.gz", "https://codeload.github.com/Mukicheung/Cue/tar.gz/refs/heads/main")) {
            try {
                Invoke-WebRequest -Uri $Src -OutFile $PkgName -UseBasicParsing -TimeoutSec 45
                if ((Test-Path $PkgName) -and ((Get-Item $PkgName).Length -gt 10000)) {
                    $Downloaded = $true
                    break
                }
            } catch {}
        }
        if (-not $Downloaded) {
            throw (_CueMsg "5LiL6L29IEN1ZSDlj5HooYzljIXlpLHotKXvvIzor7fmo4Dmn6XnvZHnu5zov57mjqXlkI7ph43or5XjgII=")
        }
        & tar.exe -xzf $PkgName --strip-components=1
        $tarCode = $LASTEXITCODE
        Remove-Item -Force $PkgName -ErrorAction SilentlyContinue
        if (($tarCode -ne 0) -or (-not (Test-Path ".\pyproject.toml"))) {
            throw (_CueMsg "6Kej5Y6LIEN1ZSDlj5HooYzljIXlpLHotKXvvIzor7fmo4Dmn6Xno4Hnm5jnqbrpl7TmiJbnm67lvZXmnYPpmZDjgII=")
        }
    } finally {
        Pop-Location
    }
}

if ((Test-Path ".\pyproject.toml") -and (Select-String -Path ".\pyproject.toml" -Pattern "name = `"cinebridge`"" -Quiet)) {
    $InstallDir = (Get-Location).Path
    if ($ForceUpdate) {
        Write-Host (_CueMsg "5q2j5Zyo5pu05pawIEN1ZSDliLDmnIDmlrDniYjmnKwuLi4=") -ForegroundColor Cyan
        Fetch-CueSource $InstallDir
    }
} else {
    $InstallDir = if ($env:CUE_INSTALL_DIR) { $env:CUE_INSTALL_DIR } else { Join-Path $HOME "Cue" }
    if ($ForceUpdate -or (-not (Test-Path (Join-Path $InstallDir "pyproject.toml")))) {
        Write-Host (_CueMsg "5q2j5Zyo5LiL6L29IEN1ZSDmnIDmlrDmraPlvI/niYguLi4=") -ForegroundColor Cyan
        Fetch-CueSource $InstallDir
    }
}

Set-Location -LiteralPath $InstallDir
$VenvDir = Join-Path $InstallDir ".venv-cue"
$CueExe = Join-Path $VenvDir "Scripts\cinebridge.exe"

function Find-Python311 {
    foreach ($cmd in @("python", "python3", "py")) {
        $bin = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($bin -and $bin.Source -and ($bin.Source -notmatch "WindowsApps")) {
            try {
                $ok = & $bin.Source -c "import sys; print(1 if sys.version_info >= (3, 11) else 0)" 2>$null
                if (($LASTEXITCODE -eq 0) -and ($ok -match "1")) { return $bin.Source }
            } catch {}
        }
    }
    return $null
}

if ($ForceUpdate -or (-not (Test-Path $CueExe))) {
    $PyBin = Find-Python311
    if ($PyBin) {
        Write-Host (_CueMsg "WzEvMl0g5qOA5rWL5Yiw5pys5py6IFB5dGhvbu+8jOato+WcqOWHhuWkh+eLrOeri+i/kOihjOeOr+Wigy4uLg==") -ForegroundColor Cyan
        if (-not (Test-Path (Join-Path $VenvDir "Scripts\python.exe"))) {
            & $PyBin -m venv $VenvDir
            if ($LASTEXITCODE -ne 0) { throw "Python venv creation failed" }
        }
        $PipBin = Join-Path $VenvDir "Scripts\pip.exe"
        Write-Host (_CueMsg "WzIvMl0g5q2j5Zyo6YCa6L+H5Zu95YaF6auY6YCf6ZWc5YOP5a6J6KOFIEN1ZSDnu4Tku7bvvIjnuqYgMjAg56eS77yJLi4u") -ForegroundColor Cyan
        $Installed = $false
        foreach ($Mirror in @("https://pypi.tuna.tsinghua.edu.cn/simple", "https://mirrors.aliyun.com/pypi/simple/", "https://pypi.org/simple")) {
            & $PipBin install --disable-pip-version-check -i $Mirror -e $InstallDir
            if ($LASTEXITCODE -eq 0) { $Installed = $true; break }
        }
        if (-not $Installed) { throw (_CueMsg "5L6d6LWW5a6J6KOF5aSx6LSl77yM6K+35qOA5p+l572R57uc6L+e5o6l44CC") }
    } else {
        Write-Host (_CueMsg "5pys5py65pyq5qOA5rWL5YiwIFB5dGhvbiAzLjExK++8jOato+WcqOiHquWKqOS4i+i9vei9u+mHj+e7v+iJsui/kOihjOeOr+Wig++8iOaXoOmcgOaJi+WKqOWuieijhSBQeXRob27vvIkuLi4=") -ForegroundColor Cyan
        $UvDir = Join-Path $env:LOCALAPPDATA "Cue\bin"
        New-Item -ItemType Directory -Force -Path $UvDir | Out-Null
        $UvExe = Join-Path $UvDir "uv.exe"
        if (-not (Test-Path $UvExe)) {
            $env:UV_UNMANAGED_INSTALL = $UvDir
            try {
                Invoke-RestMethod "$MirrorBase/uv-install.ps1" | Invoke-Expression
            } catch {
                Invoke-RestMethod "https://astral.sh/uv/install.ps1" | Invoke-Expression
            }
        }
        if (-not (Test-Path $UvExe)) { throw (_CueMsg "5peg5rOV6Ieq5Yqo5LiL6L296L+Q6KGM5byV5pOO77yM6K+35qOA5p+l572R57uc44CC") }
        $env:UV_PYTHON_INSTALL_MIRROR = "https://mirror.nju.edu.cn/github-release/indygreg/python-build-standalone"
        & $UvExe venv --python 3.12 $VenvDir
        if ($LASTEXITCODE -ne 0) {
            Remove-Item Env:UV_PYTHON_INSTALL_MIRROR -ErrorAction SilentlyContinue
            & $UvExe venv --python 3.12 $VenvDir
            if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }
        }
        $VenvPy = Join-Path $VenvDir "Scripts\python.exe"
        & $UvExe pip install --python $VenvPy --index-url https://pypi.tuna.tsinghua.edu.cn/simple --extra-index-url https://mirrors.aliyun.com/pypi/simple/ -e $InstallDir
        if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }
    }
}

Write-Host ""
Write-Host (_CueMsg "5q2j5Zyo5ZCv5YqoIEN1ZSDmnI3liqHvvIjlsLHnu6rlkI7oh6rliqjlvLnlh7rnvZHpobXvvIzml6XluLjkv53mjIHmnKznqpflj6PmnIDlsI/ljJbljbPlj6/vvInvvJo=") $Url -ForegroundColor Green

$PollerCmd = "for(`$i=0;`$i -lt 60;`$i++){try{`$r=[Net.WebRequest]::Create($Url/healthz);`$r.Proxy=`$null;`$r.Timeout=1500;`$w=`$r.GetResponse();`$w.Close();Start-Process $Url;break}catch{};Start-Sleep -Milliseconds 500}"
Start-Process powershell.exe -WindowStyle Hidden -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $PollerCmd | Out-Null

& $CueExe serve --host 0.0.0.0 --port $Port
