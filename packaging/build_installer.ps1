# GPU Gateway Windows 安装包构建脚本
#
#   .\packaging\build_installer.ps1                 # 前端 + PyInstaller + Inno Setup 全流程
#   .\packaging\build_installer.ps1 -SkipFrontend   # 复用已有 frontend\dist
#   .\packaging\build_installer.ps1 -SkipInstaller  # 只生成 dist\GPUGateway\GPUGateway.exe
#   .\packaging\build_installer.ps1 -SkipPyInstaller -SkipFrontend  # 只重新打安装包
#
# 产物：
#   dist\GPUGateway\GPUGateway.exe
#   dist\installer\GPU-Gateway-Setup-<version>.exe
#
# 需要：64 位 Python 3.10+、Node.js 18+（构建前端时需要）、网络（首次下载构建依赖）。
# Inno Setup 6 和 WebView2 离线安装引导程序如缺失会自动下载到 .build\tools / .build\redist；
# 也可通过 INNO_SETUP_ISCC 指定已有 ISCC.exe 路径。
[CmdletBinding()]
param(
    [switch]$SkipFrontend,
    [switch]$SkipPyInstaller,
    [switch]$SkipInstaller
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$ROOT       = Split-Path -Parent $PSScriptRoot
$PKG        = Join-Path $ROOT 'packaging'
$BACKEND    = Join-Path $ROOT 'backend'
$FRONTEND   = Join-Path $ROOT 'frontend'
$BUILD_DIR  = Join-Path $ROOT '.build'
$VENV_DIR   = Join-Path $BUILD_DIR 'venv'
$VENV_PY    = Join-Path $VENV_DIR 'Scripts\python.exe'
$TOOLS_DIR  = Join-Path $BUILD_DIR 'tools'
$REDIST_DIR = Join-Path $BUILD_DIR 'redist'
$DIST_DIR   = Join-Path $ROOT 'dist'
$APP_DIR    = Join-Path $DIST_DIR 'GPUGateway'
$SETUP_DIR  = Join-Path $DIST_DIR 'installer'
$ICON       = Join-Path $PKG 'assets\gpu-gateway.ico'
$VERSION_INFO = Join-Path $PKG 'version_info.txt'
$ISCC       = $null

function Fail([string]$Message) {
    Write-Host "`n[FAIL] $Message" -ForegroundColor Red
    exit 1
}

function Step([string]$Message) {
    Write-Host "`n==> $Message" -ForegroundColor Cyan
}

function Download-File([string]$Url, [string]$Target) {
    $parent = Split-Path -Parent $Target
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $old = $ProgressPreference
    $ProgressPreference = 'SilentlyContinue'
    try {
        Invoke-WebRequest -Uri $Url -OutFile $Target -UseBasicParsing -TimeoutSec 180
        return $true
    } catch {
        Write-Host "  下载失败: $Url`n  $($_.Exception.Message)" -ForegroundColor Yellow
        return $false
    } finally {
        $ProgressPreference = $old
    }
}

function Get-ProjectVersion {
    $pkg = Get-Content (Join-Path $FRONTEND 'package.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $pkg.version) { Fail '无法从 frontend\package.json 读取版本号' }
    return [string]$pkg.version
}

function Write-VersionInfo([string]$Version) {
    $nums = @($Version.Split('.')) + @('0', '0', '0', '0')
    $quad = "{0}, {1}, {2}, {3}" -f [int]$nums[0], [int]$nums[1], [int]$nums[2], [int]$nums[3]
    $text = @"
# UTF-8
# 由 packaging\build_installer.ps1 按 frontend\package.json 版本自动生成。
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=($quad),
    prodvers=($quad),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '080404b0',
          [
            StringStruct('CompanyName', 'GPU Gateway'),
            StringStruct('FileDescription', 'GPU Gateway 桌面应用'),
            StringStruct('FileVersion', '$Version'),
            StringStruct('InternalName', 'GPUGateway'),
            StringStruct('OriginalFilename', 'GPUGateway.exe'),
            StringStruct('ProductName', 'GPU Gateway'),
            StringStruct('ProductVersion', '$Version')
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"@
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($VERSION_INFO, $text, $utf8)
}

function Find-BasePython {
    if ($env:GPU_GATEWAY_BUILD_PYTHON) {
        return $env:GPU_GATEWAY_BUILD_PYTHON
    }
    foreach ($name in 'py', 'python') {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        if ($cmd.Source -like '*\WindowsApps\*') { continue }
        $info = & $cmd.Source -c "import struct,sys; print(sys.version_info[0]*100+sys.version_info[1]); print(struct.calcsize('P')*8)" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $info) { continue }
        $ver = [int]($info[0] -replace '\s', '')
        $bits = [int]($info[1] -replace '\s', '')
        if ($ver -ge 310 -and $bits -eq 64) { return $cmd.Source }
    }
    return $null
}

function Ensure-BuildPython {
    if (-not (Test-Path $VENV_PY)) {
        $base = Find-BasePython
        if (-not $base) {
            Fail '未找到 64 位 Python 3.10+。可设置 GPU_GATEWAY_BUILD_PYTHON 指向 python.exe。'
        }
        Write-Host "创建构建虚拟环境: $VENV_DIR (基于 $base)"
        & $base -m venv $VENV_DIR
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VENV_PY)) { Fail '创建构建虚拟环境失败' }
    }
    Write-Host '安装/校验构建依赖（PyInstaller、pywebview、aiohttp、psutil、Pillow）...'
    & $VENV_PY -m pip install -q --disable-pip-version-check -r (Join-Path $PKG 'requirements-build.txt') -r (Join-Path $BACKEND 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { Fail '安装构建依赖失败（检查网络或 pip 镜像）' }
}

function Build-Frontend {
    if ($SkipFrontend) {
        if (-not (Test-Path (Join-Path $FRONTEND 'dist\index.html'))) {
            Fail 'frontend\dist 不存在，不能使用 -SkipFrontend'
        }
        Write-Host '跳过前端构建，复用现有 frontend\dist'
        return
    }
    $npm = Get-Command 'npm.cmd' -ErrorAction SilentlyContinue
    if (-not $npm) { $npm = Get-Command 'npm' -ErrorAction SilentlyContinue }
    if (-not $npm) { Fail '未找到 npm，请安装 Node.js 18+（https://nodejs.org/）' }
    $node = Get-Command 'node' -ErrorAction SilentlyContinue
    if (-not $node) { Fail '未找到 node，请安装 Node.js 18+' }

    Push-Location $FRONTEND
    try {
        if (-not (Test-Path (Join-Path $FRONTEND 'node_modules'))) {
            Write-Host '安装前端依赖 (npm ci)...'
            & $npm.Source ci
            if ($LASTEXITCODE -ne 0) { Fail 'npm ci 失败，可尝试手动执行 npm install' }
        }
        Write-Host '构建前端 (VITE_API_MODE=http)...'
        $old = $env:VITE_API_MODE
        $env:VITE_API_MODE = 'http'
        try {
            & $npm.Source run build
            if ($LASTEXITCODE -ne 0) { Fail '前端构建失败' }
        } finally {
            $env:VITE_API_MODE = $old
        }
    } finally {
        Pop-Location
    }
}

function Build-Executable([string]$Version) {
    if ($SkipPyInstaller) {
        if (-not (Test-Path (Join-Path $APP_DIR 'GPUGateway.exe'))) {
            Fail 'dist\GPUGateway\GPUGateway.exe 不存在，不能使用 -SkipPyInstaller'
        }
        Write-Host '跳过 PyInstaller，复用现有 dist\GPUGateway'
        return
    }

    Write-Host '生成图标...'
    & $VENV_PY (Join-Path $PKG 'make_icon.py')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $ICON)) { Fail '生成图标失败' }

    if (Test-Path (Join-Path $BUILD_DIR 'pyinstaller.log')) {
        Remove-Item (Join-Path $BUILD_DIR 'pyinstaller.log') -Force -ErrorAction SilentlyContinue
    }
    $log = Join-Path $BUILD_DIR 'pyinstaller.log'
    $oldUtf8 = $env:PYTHONUTF8
    $env:PYTHONUTF8 = '1'
    try {
        & $VENV_PY -m PyInstaller (Join-Path $PKG 'gpu_gateway.spec') `
            --noconfirm --clean --distpath $DIST_DIR --workpath (Join-Path $ROOT 'build') *> $log
        $code = $LASTEXITCODE
    } finally {
        $env:PYTHONUTF8 = $oldUtf8
    }
    if ($code -ne 0) {
        if (Test-Path $log) { Get-Content $log -Tail 40 -Encoding UTF8 | ForEach-Object { Write-Host $_ } }
        Fail "PyInstaller 构建失败（完整日志: $log）"
    }
    if (-not (Test-Path (Join-Path $APP_DIR 'GPUGateway.exe'))) { Fail 'PyInstaller 未生成 dist\GPUGateway\GPUGateway.exe' }
    Write-Host "PyInstaller 构建完成: $APP_DIR"
}

function Ensure-InnoSetup {
    if ($env:INNO_SETUP_ISCC -and (Test-Path $env:INNO_SETUP_ISCC)) {
        return (Resolve-Path $env:INNO_SETUP_ISCC).Path
    }
    $candidates = @(
        (Join-Path $TOOLS_DIR 'InnoSetup6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe')
    )
    $cmd = Get-Command 'ISCC.exe' -ErrorAction SilentlyContinue
    if ($cmd) { $candidates = @($cmd.Source) + $candidates }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) { return (Resolve-Path $candidate).Path }
    }

    Write-Host '未找到 Inno Setup 6，下载到 .build\tools 并静默安装（仅当前用户）...'
    $installer = Join-Path $TOOLS_DIR 'innosetup-6.7.4.exe'
    if (-not (Test-Path $installer)) {
        $ok = Download-File 'https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe' $installer
        if (-not $ok) {
            Fail '无法下载 Inno Setup。请手动安装 Inno Setup 6 后重试，或设置 INNO_SETUP_ISCC 指向 ISCC.exe。'
        }
    }
    $target = Join-Path $TOOLS_DIR 'InnoSetup6'
    & $installer /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /NOICONS "/DIR=$target"
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $target 'ISCC.exe'))) {
        Fail 'Inno Setup 静默安装失败。请手动安装 Inno Setup 6 后重试。'
    }
    return (Join-Path $target 'ISCC.exe')
}

function Get-WebView2Installer {
    $target = Join-Path $REDIST_DIR 'MicrosoftEdgeWebview2Setup.exe'
    if (Test-Path $target) { return $target }
    Write-Host '下载 Microsoft Edge WebView2 安装引导程序（缺失时安装包会用它自动补齐运行时）...'
    $ok = Download-File 'https://go.microsoft.com/fwlink/p/?LinkId=2124703' $target
    if ($ok -and (Test-Path $target)) { return $target }
    Write-Host '  WebView2 引导程序未下载，安装包仍可构建（应用检测不到运行时会自动改用默认浏览器）。' -ForegroundColor Yellow
    return $null
}

function Build-Installer([string]$Version) {
    if ($SkipInstaller) {
        Write-Host '跳过安装包构建 (-SkipInstaller)'
        return
    }
    $iscc = Ensure-InnoSetup
    $webview2 = Get-WebView2Installer

    if (-not (Test-Path $SETUP_DIR)) { New-Item -ItemType Directory -Force -Path $SETUP_DIR | Out-Null }
    $oldSetups = @(Get-ChildItem $SETUP_DIR -Filter 'GPU-Gateway-Setup-*.exe' -ErrorAction SilentlyContinue)
    foreach ($item in $oldSetups) { Remove-Item $item.FullName -Force -ErrorAction SilentlyContinue }

    $argsList = @("/DAppVersion=$Version")
    if ($webview2) { $argsList += "/DWebView2Installer=$webview2" }
    $argsList += (Join-Path $PKG 'installer.iss')

    & $iscc @argsList
    if ($LASTEXITCODE -ne 0) { Fail 'Inno Setup 编译失败' }

    $setup = Join-Path $SETUP_DIR "GPU-Gateway-Setup-$Version.exe"
    if (-not (Test-Path $setup)) { Fail "未找到安装包产物: $setup" }
    Write-Host "安装包构建完成: $setup"
}

# -------------------------------------------------------------------------- main
if (-not (Test-Path $BUILD_DIR)) { New-Item -ItemType Directory -Force -Path $BUILD_DIR | Out-Null }
$version = Get-ProjectVersion
Write-Host "GPU Gateway 打包 v$version" -ForegroundColor Green

if (-not $SkipPyInstaller) {
    Step '准备构建环境'
    Ensure-BuildPython
    Write-VersionInfo $version
}

Step '构建前端'
Build-Frontend

if (-not $SkipPyInstaller) {
    Step '打包桌面程序 (PyInstaller)'
    Build-Executable $version
}

Step '制作安装包 (Inno Setup)'
Build-Installer $version

Write-Host "`n全部完成。" -ForegroundColor Green
Write-Host "  桌面程序: $(Join-Path $APP_DIR 'GPUGateway.exe')"
if (-not $SkipInstaller) {
    Write-Host "  安装包  : $(Join-Path $SETUP_DIR "GPU-Gateway-Setup-$version.exe")"
}
