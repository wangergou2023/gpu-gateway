# GPU Gateway 启停脚本 (Windows PowerShell 5.1+ / PowerShell 7)
#
#   .\gateway.ps1 start              - 试跑模式（dev 配置，代理 11435/8189）
#   .\gateway.ps1 start -Prod        - 生产配置（%APPDATA%\gpu-gateway\config.json）
#   .\gateway.ps1 start -Foreground  - 前台运行，Ctrl+C 停止
#   .\gateway.ps1 stop | restart | status | logs | build | check
#
# 执行策略不允许运行脚本时，用同目录的 gateway.cmd，参数相同。
# 环境变量 GPU_GATEWAY_PYTHON 可指定解释器（跳过 venv）。
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('start','stop','restart','status','logs','build','check','help')]
    [string]$Command = 'start',
    [switch]$Prod,
    [string]$Config,
    [Alias('fg')][switch]$Foreground,
    [switch]$Build
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$ROOT     = Split-Path -Parent $PSCommandPath
$RUN_PY   = Join-Path $ROOT 'backend\run.py'
$BOOT_PY  = Join-Path $ROOT 'backend\bootstrap.py'
$VENV     = Join-Path $ROOT 'backend\.venv'
$PID_FILE = Join-Path $ROOT 'backend\.gateway.pid'
$LOG_FILE = Join-Path $ROOT 'backend\.gateway.log'
$DEV_CFG  = Join-Path $ROOT 'backend\config.dev.json'
$PROD_CFG = Join-Path $env:APPDATA 'gpu-gateway\config.json'

if     ($Config)                 { $CFG = [System.IO.Path]::GetFullPath($Config) }
elseif ($Prod)                   { $CFG = $PROD_CFG }
elseif ($env:GPU_GATEWAY_CONFIG) { $CFG = $env:GPU_GATEWAY_CONFIG }
else                             { $CFG = $DEV_CFG }

# --------------------------------------------------------------------------
function Show-Usage {
    Write-Host @"
用法: .\gateway.ps1 <命令> [选项]

命令:
  start        启动（默认后台，dist 不存在时自动构建前端）
  stop         停止
  restart      重启
  status       查看状态
  logs         跟踪日志
  build        手动构建前端
  check        只运行依赖/端口检查，不启动

选项:
  -Prod              使用生产配置 $PROD_CFG
  -Config <path>     指定配置文件
  -Foreground / -fg  前台运行
  -Build             启动前强制重新构建前端
"@
}

function Fail([string]$msg) { Write-Host "X $msg" -ForegroundColor Red; exit 1 }

function Write-Tag([string]$tag, [string]$color, [string]$rest) {
    Write-Host -NoNewline "  [$tag]" -ForegroundColor $color
    Write-Host "  $rest"
}
function Write-OK  ([string]$msg) { Write-Tag ' OK ' 'Green'   $msg }
function Write-Warn([string]$msg) { Write-Tag 'WARN' 'Yellow'  $msg }
function Write-Err ([string]$msg) { Write-Tag 'FAIL' 'Red'     $msg }
function Write-Hint([string]$msg) { Write-Host "         ^ $msg" -ForegroundColor DarkGray }

# -------------------------------------------------------------------------- python
function Get-PythonVersion([string]$exe) {
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $out = & $exe -c "import sys;print(sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        if ($out -match '\((\d+),\s*(\d+)\)') { return [int]$matches[1] * 100 + [int]$matches[2] }
        return $null
    } catch { return $null }
    finally { $ErrorActionPreference = $previousPreference }
}

function Resolve-PythonPath([string]$exe) {
    # py / WindowsApps 别名可能只是转发器，解析到真正的 python.exe，避免 venv 创建失败
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $out = & $exe -c "import sys;print(sys.executable)" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $path = (($out | Select-Object -First 1) -as [string])
        if (-not $path) { return $null }
        $path = $path.Trim()
        if ($path -and (Test-Path -LiteralPath $path)) { return $path }
        return $null
    } catch { return $null }
    finally { $ErrorActionPreference = $previousPreference }
}

function Find-BasePython {
    $candidates = New-Object System.Collections.Generic.List[string]

    # 1. PATH 里所有 python / python3 / py（Get-Command 默认只返回第一个，
    #    Windows 上常先命中 WindowsApps 的商店别名，真正的 Python 排在后面）
    foreach ($name in 'py','python3','python') {
        foreach ($cmd in @(Get-Command $name -All -ErrorAction SilentlyContinue)) {
            if ($cmd -and $cmd.Source) { $candidates.Add($cmd.Source) }
        }
    }

    # 2. 常见安装位置（Python Manager / 官方安装包 / 系统根目录）
    $patterns = @()
    if ($env:LOCALAPPDATA) {
        $patterns += Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'
        $patterns += Join-Path $env:LOCALAPPDATA 'Python\pythoncore-*\python.exe'
        $patterns += Join-Path $env:LOCALAPPDATA 'Programs\Python\Python*\python.exe'
    }
    if ($env:ProgramFiles) {
        $patterns += Join-Path $env:ProgramFiles 'Python*\python.exe'
    }
    if (${env:ProgramFiles(x86)}) {
        $patterns += Join-Path ${env:ProgramFiles(x86)} 'Python*\python.exe'
    }
    $patterns += 'C:\Python3*\python.exe'
    foreach ($pattern in $patterns) {
        foreach ($file in @(Get-Item -Path $pattern -ErrorAction SilentlyContinue)) {
            if ($file -and $file.FullName) { $candidates.Add($file.FullName) }
        }
    }

    $seen = @{}
    foreach ($candidate in $candidates) {
        if (-not $candidate) { continue }
        $key = $candidate.ToLowerInvariant()
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $ver = Get-PythonVersion $candidate
        if (-not $ver -or $ver -lt 309) { continue }
        $resolved = Resolve-PythonPath $candidate
        if ($resolved) { return $resolved }
        return $candidate
    }
    return $null
}

function Get-Python {
    if ($env:GPU_GATEWAY_PYTHON) {
        $ver = Get-PythonVersion $env:GPU_GATEWAY_PYTHON
        if (-not $ver) { Fail "GPU_GATEWAY_PYTHON 指定的解释器无法运行: $env:GPU_GATEWAY_PYTHON" }
        if ($ver -lt 309) { Fail "GPU_GATEWAY_PYTHON 版本过低（需要 3.9+）" }
        return $env:GPU_GATEWAY_PYTHON
    }
    $vp = Join-Path $VENV 'Scripts\python.exe'
    if (Test-Path $vp) { return $vp }
    $base = Find-BasePython
    if (-not $base) {
        Write-Err '未找到 Python 3.9+'
        Write-Hint '方法一（推荐）: winget install Python.Python.3.12'
        Write-Hint '方法二: 到 https://www.python.org/downloads/ 下载，安装时勾选 "Add to PATH"'
        Write-Hint '方法三: 打开 设置 > 应用 > 高级应用设置 > 执行别名，关掉 python.exe 开关'
        Write-Hint '已装但找不到: set GPU_GATEWAY_PYTHON=C:\Path\to\python.exe'
        exit 1
    }
    Write-Host "> 创建 venv: $VENV"
    & $base -m venv $VENV
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $vp)) {
        Write-Err '创建 venv 失败'
        Write-Hint "手动运行: `"$base`" -m venv `"$VENV`""
        exit 1
    }
    Write-Host '> 安装依赖...'
    $req = Join-Path $ROOT 'backend\requirements.txt'
    & $vp -m pip install -q --disable-pip-version-check -r $req
    if ($LASTEXITCODE -ne 0) {
        Write-Warn '自动安装依赖失败（网络或镜像问题），继续检查'
    }
    return $vp
}

function Get-WindowlessPython([string]$py) {
    $pw = Join-Path (Split-Path -Parent $py) 'pythonw.exe'
    if (Test-Path $pw) { return $pw }
    return $py
}

# -------------------------------------------------------------------------- node
function Refresh-Path {
    $env:Path = (@($env:Path -split ';') +
        @([Environment]::GetEnvironmentVariable('Path','Machine') -split ';') +
        @([Environment]::GetEnvironmentVariable('Path','User') -split ';') |
        Where-Object { $_ } | Select-Object -Unique) -join ';'
}

function Find-Npm {
    # npm 在 PowerShell 里是 npm.cmd / npm.ps1；用 npm.cmd 避开执行策略
    foreach ($name in 'npm.cmd','npm') {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Assert-Node {
    Refresh-Path
    $node = Get-Command node -ErrorAction SilentlyContinue
    $npm  = Find-Npm
    if (-not $node -or -not $npm) {
        Write-Err '未找到 Node.js / npm（构建前端需要 Node.js 18+）'
        Write-Hint '方法一（推荐）: winget install OpenJS.NodeJS.LTS'
        Write-Hint '方法二: 到 https://nodejs.org/ 下载 LTS 安装包'
        Write-Hint '安装后关闭此窗口，重新双击 gateway.cmd'
        exit 1
    }
    $nodeVer = (& node --version 2>&1) -replace '^v',''
    if ($nodeVer -and [int]($nodeVer.Split('.')[0]) -lt 18) {
        Write-Err "Node.js 版本过低（需要 18+，当前 $nodeVer）"
        Write-Hint 'winget upgrade OpenJS.NodeJS.LTS'
        exit 1
    }
    return $npm
}

# -------------------------------------------------------------------------- config
function Ensure-Config([string]$py) {
    if (Test-Path $CFG) { return }
    if ($CFG -ne $DEV_CFG) {
        Write-Host "> 配置不存在，首次启动会按默认值生成: $CFG"
        return
    }
    Write-Host "> 生成 dev 配置: $CFG"
    & $py $BOOT_PY dev-config $CFG
    if ($LASTEXITCODE -ne 0) { Fail '生成 dev 配置失败' }
}

function Read-Cfg {
    if (-not (Test-Path $CFG)) { return $null }
    try { return Get-Content -Raw -Encoding UTF8 $CFG | ConvertFrom-Json } catch { return $null }
}

function Get-UiUrl {
    $c = Read-Cfg
    if (-not $c) { return 'http://127.0.0.1:9000' }
    $h = $c.ui.host; if (-not $h -or $h -eq '0.0.0.0') { $h = '127.0.0.1' }
    return "http://${h}:$($c.ui.port)"
}

function Show-Summary {
    $c = Read-Cfg; if (-not $c) { return }
    Write-Host "  管理界面  $(Get-UiUrl)"
    foreach ($s in $c.services) {
        Write-Host ('  {0,-7}  {1}:{2}  ->  {3}' -f $s.name, $s.listen.host, $s.listen.port, $s.backend)
    }
}

function Test-Api([string]$url) {
    try { Invoke-RestMethod -Uri "$url/api/state" -TimeoutSec 1 -UseBasicParsing | Out-Null; return $true }
    catch { return $false }
}

# -------------------------------------------------------------------------- preflight
function Invoke-Preflight([string]$py, [bool]$forBuild = $false) {
    $fails = 0

    # 1. Python 版本
    $ver = Get-PythonVersion $py
    if ($ver -and $ver -ge 309) {
        $dotver = "$([math]::Floor($ver/100)).$($ver%100)"
        Write-OK "Python $dotver  ($py)"
    } else {
        Write-Err 'Python 版本不足（需要 3.9+）'
        Write-Hint 'winget install Python.Python.3.12  或  https://www.python.org/downloads/'
        $fails++
    }

    # 2. Python 依赖
    $depsOut = & $py $BOOT_PY deps (Join-Path $ROOT 'backend\requirements.txt') 2>&1
    if ($LASTEXITCODE -notin @(0, 3)) { Fail "依赖检查执行失败: $depsOut" }
    $missingPkgs = @()
    foreach ($line in $depsOut) {
        $text = "$line"
        if ($text -match '^OK (.+)') {
            Write-OK "pkg  $($matches[1])"
        } elseif ($text -match '^MISSING (.+)') {
            $pkg = ($text -split ' ',2)[1]
            $pkgName = ($pkg -split ' ',2)[0]
            Write-Err "缺少依赖: $pkg"
            $missingPkgs += $pkgName
            $fails++
        } elseif ($text -match '^OLD (.+)') {
            $pkg = ($text -split ' ',3)[1]
            Write-Err "依赖版本过旧: $($matches[1])"
            $missingPkgs += $pkg
            $fails++
        }
    }
    if ($missingPkgs.Count -gt 0) {
        $req = Join-Path $ROOT 'backend\requirements.txt'
        Write-Hint "修复: & `"$py`" -m pip install --upgrade -r `"$req`""
        Write-Hint "国内镜像: & `"$py`" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --upgrade -r `"$req`""
    }

    # 3. nvidia-smi（缺失只降级，不算 fail）
    $fallbacks = @(
        'C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe',
        'C:\Windows\System32\nvidia-smi.exe'
    )
    $nvsmiCmd = Get-Command 'nvidia-smi' -ErrorAction SilentlyContinue
    $found = if ($nvsmiCmd) { $nvsmiCmd.Source } else { $null }
    if (-not $found) { $found = $fallbacks | Where-Object { Test-Path $_ } | Select-Object -First 1 }
    if ($found) {
        $smiOut = & $found --query-gpu=index,name --format=csv,noheader,nounits 2>&1
        if ($LASTEXITCODE -eq 0) {
            foreach ($g in ($smiOut | Where-Object { "$_" -match '\S' })) {
                Write-OK "GPU    $($g.ToString().Trim())"
            }
        } else {
            Write-Warn 'nvidia-smi 运行失败（驱动异常？）'
            Write-Hint '运行 nvidia-smi 查看详情'
        }
    } else {
        Write-Warn '未找到 nvidia-smi（管理界面可运行，显存校验与安全调度不可用）'
        Write-Hint '确认已安装 NVIDIA 驱动，并将 NVSMI 目录加入 PATH:'
        Write-Hint '  C:\Program Files\NVIDIA Corporation\NVSMI'
    }

    # 4. 前端 dist（缺失时根据 Node.js 是否可用给出对应提示）
    $distIndex = Join-Path $ROOT 'frontend\dist\index.html'
    if (Test-Path $distIndex) {
        Write-OK '前端 dist 已构建'
    } elseif ($forBuild) {
        Write-OK '前端 dist（本次将自动构建）'
    } else {
        Refresh-Path
        $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
        if ($nodeCmd) {
            Write-OK '前端 dist 缺失，启动时将自动构建'
        } else {
            Write-Warn '前端 dist 未构建，管理界面将返回 503'
            Write-Hint '安装 Node.js 后再启动即可自动构建'
            Write-Hint '方法: winget install OpenJS.NodeJS.LTS  或  https://nodejs.org/'
        }
    }

    # 已有本项目实例时，不将自己的监听端口报告为冲突。
    if (Get-GatewayPid) {
        Write-OK '网关已在运行，跳过端口空闲检查（可用 status 检查健康状态）'
        return $fails
    }
    # 5. 端口占用
    $portsOut = & $py $BOOT_PY ports $CFG 2>&1
    if ($LASTEXITCODE -notin @(0, 4)) { Fail "端口检查执行失败: $portsOut" }
    foreach ($line in $portsOut) {
        $text = "$line"
        $parts = $text -split ' ', 5
        if ($parts[0] -eq 'FREE') {
            Write-OK "port  $($parts[1])  $($parts[2]):$($parts[3])"
        } elseif ($parts[0] -eq 'BUSY') {
            $detail = if ($parts.Count -gt 4) { $parts[4] } else { '' }
            Write-Err "端口占用: $($parts[1])  $($parts[2]):$($parts[3])  [$detail]"
            $pidMatch = [regex]::Match($detail, 'pid=(\d+)')
            if ($pidMatch.Success) {
                Write-Hint "查看: Get-Process -Id $($pidMatch.Groups[1].Value)"
                Write-Hint "停止: Stop-Process -Id $($pidMatch.Groups[1].Value) -Force"
            }
            Write-Hint "或者在配置文件中换一个端口: $CFG"
            $fails++
        }
    }
    return $fails
}

function Assert-Preflight([string]$py) {
    Write-Host "`n  依赖检查" -ForegroundColor Cyan
    $fails = Invoke-Preflight $py $Build.IsPresent
    Write-Host ''
    if ($fails -gt 0) {
        Write-Host "  $fails 项检查未通过，请按上方提示修复后重试。" -ForegroundColor Red
        Write-Host "  单独运行检查: .\gateway.ps1 check`n" -ForegroundColor DarkGray
        exit 1
    }
}

# -------------------------------------------------------------------------- process
function Get-GatewayProcs {
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($RUN_PY, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
}

function Get-GatewayPid {
    if (Test-Path $PID_FILE) {
        $s = (Get-Content $PID_FILE -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($s -match '^\d+$' -and (Get-GatewayProcs | Where-Object { $_.ProcessId -eq [int]$s })) { return [int]$s }
        Remove-Item $PID_FILE -ErrorAction SilentlyContinue
    }
    $f = Get-GatewayProcs | Sort-Object CreationDate | Select-Object -First 1
    if ($f) { return [int]$f.ProcessId }
    return $null
}

function Append-Log([string]$line) {
    [System.IO.File]::AppendAllText($LOG_FILE, "$line`r`n", (New-Object System.Text.UTF8Encoding($false)))
}

# -------------------------------------------------------------------------- commands
function Do-Build {
    $npm = Assert-Node
    if (-not (Test-Path (Join-Path $ROOT 'frontend\node_modules'))) {
        Write-Host '> 安装前端依赖 (npm install)...'
        Push-Location (Join-Path $ROOT 'frontend')
        try { & $npm install } finally { Pop-Location }
        if ($LASTEXITCODE -ne 0) {
            Write-Err 'npm install 失败'
            Write-Hint '国内镜像: npm config set registry https://registry.npmmirror.com'
            exit 1
        }
    }
    Write-Host '> 构建前端 (VITE_API_MODE=http)...'
    Push-Location (Join-Path $ROOT 'frontend')
    $prev = $env:VITE_API_MODE
    try {
        $env:VITE_API_MODE = 'http'
        & $npm run build
        if ($LASTEXITCODE -ne 0) { Fail '前端构建失败' }
    } finally {
        $env:VITE_API_MODE = $prev
        Pop-Location
    }
}

function Do-Check {
    $py = Get-Python
    Ensure-Config $py
    Write-Host "`n  依赖检查" -ForegroundColor Cyan
    $fails = Invoke-Preflight $py $false
    Write-Host ''
    if ($fails -gt 0) {
        Write-Host "  $fails 项检查未通过，请按上方提示修复。" -ForegroundColor Red
        exit 1
    }
    Write-Host "  全部检查通过，可以启动。" -ForegroundColor Green
}

function Do-Start {
    $py = Get-Python
    Ensure-Config $py

    Refresh-Path
    $distIndex = Join-Path $ROOT 'frontend\dist\index.html'
    $autoBuild = (-not (Test-Path $distIndex)) -and (Get-Command node -ErrorAction SilentlyContinue)
    $needsBuild = $Build -or $autoBuild
    $existing = Get-GatewayPid
    if ($existing) {
        if (-not $needsBuild) {
            Write-Host "OK 已在运行 (pid $existing)"
            Show-Summary
            return
        }
        # 先构建成功再停止旧进程；重新启动后才能挂载新增的静态资源。
        Do-Build
        Do-Stop
        $needsBuild = $false
    }

    Assert-Preflight $py
    if ($needsBuild) { Do-Build }

    $url = Get-UiUrl
    Write-Host '> 启动网关...'
    Append-Log "===== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') start ($CFG) ====="

    if ($Foreground) {
        & $py $RUN_PY --config $CFG
        return
    }

    $wpython = Get-WindowlessPython $py
    $args_list = "`"$RUN_PY`" --config `"$CFG`" --log `"$LOG_FILE`""
    $proc = Start-Process -FilePath $wpython -ArgumentList $args_list `
        -WorkingDirectory (Join-Path $ROOT 'backend') -WindowStyle Hidden -PassThru
    Set-Content -Path $PID_FILE -Value $proc.Id -Encoding Ascii

    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 250
        if ($proc.HasExited) {
            Write-Host 'X 启动失败，最近日志：' -ForegroundColor Red
            if (Test-Path $LOG_FILE) { Get-Content $LOG_FILE -Tail 20 -Encoding UTF8 }
            Remove-Item $PID_FILE -ErrorAction SilentlyContinue
            exit 1
        }
        if (Test-Api $url) {
            Write-Host "OK 已启动 (pid $($proc.Id))"
            Show-Summary
            Write-Host "  日志  $LOG_FILE"
            return
        }
    }
    Fail "进程在跑但 $url 未就绪，查看日志: .\gateway.ps1 logs"
}

function Do-Stop {
    $ids = @()
    $s = Get-GatewayPid; if ($s) { $ids += $s }
    $ids += @(Get-GatewayProcs | ForEach-Object { [int]$_.ProcessId })
    $ids = @($ids | Select-Object -Unique)
    if ($ids.Count -eq 0) {
        Write-Host '未运行'
        Remove-Item $PID_FILE -ErrorAction SilentlyContinue
        return
    }
    Write-Host "停止 (pid $($ids -join ', '))..."
    foreach ($id in $ids) {
        if (Get-Process -Id $id -ErrorAction SilentlyContinue) {
            # 进程可能在检查后自行退出；由最终存活检查判断停止是否成功。
            $previousPreference = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                & taskkill.exe /PID $id /T /F 2>&1 | Out-Null
            } finally { $ErrorActionPreference = $previousPreference }
        }
    }
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-GatewayProcs)) { break }
        Start-Sleep -Milliseconds 250
    }
    Remove-Item $PID_FILE -ErrorAction SilentlyContinue
    if (Get-GatewayProcs) { Fail '仍有进程未退出，请检查任务管理器' }
    Write-Host 'OK 已停止'
}

function Do-Status {
    $id = Get-GatewayPid
    if (-not $id) {
        Write-Host '未运行'
        Show-Summary
        exit 1
    }
    $proc = Get-Process -Id $id -ErrorAction SilentlyContinue
    $uptime = if ($proc) { ((Get-Date) - $proc.StartTime).ToString('hh\:mm\:ss') } else { '?' }
    Write-Host "OK 运行中  pid=$id  已运行 $uptime"
    Show-Summary
    $url = Get-UiUrl
    try {
        $st = Invoke-RestMethod -Uri "$url/api/state" -TimeoutSec 2 -UseBasicParsing
    } catch { Fail '健康检查失败' }
    Write-Host '  健康检查  正常'
    $holder = if ($st.lease.holder) { $st.lease.holder } else { '空闲' }
    Write-Host "  当前持有  $holder"
    foreach ($svc in $st.services) {
        $online = if ($svc.online) { '在线' } else { '离线' }
        Write-Host ('  {0,-7}  {1}  {2}  显存 {3} MiB' -f $svc.id, $online, $svc.state, $svc.vramMiB)
    }
}

function Do-Logs {
    if (-not (Test-Path $LOG_FILE)) { New-Item -ItemType File -Path $LOG_FILE | Out-Null }
    Get-Content $LOG_FILE -Tail 50 -Wait -Encoding UTF8
}

# --------------------------------------------------------------------------
switch ($Command) {
    'start'   { Do-Start }
    'stop'    { Do-Stop }
    'restart' { Do-Stop; Do-Start }
    'status'  { Do-Status }
    'logs'    { Do-Logs }
    'build'   { Do-Build }
    'check'   { Do-Check }
    'help'    { Show-Usage }
}
