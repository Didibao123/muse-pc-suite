<#
Muse PC Suite Windows 打包脚本（在任意 Windows 上跑）
用法：powershell -ExecutionPolicy Bypass -File build_windows.ps1 [-SmokeTest]
产物：dist\MusePCSuite\（MusePCSuite.exe 启动器 + MusePCAgent.exe 代理
      + MusePCCenter.exe 控制中心 + MusePCWatchdog.exe 看门狗）
依赖决策（2026-12-30 审计 P0-5）：代理核心只用标准库；截图需 Pillow、
      OCR 需 Pillow+WinRT 绑定——两者打进 MusePCAgent.exe，干净环境
      双击即有截图/OCR。UI 控件树/按控件点击需外部 FlaUI 桥进程
      （127.0.0.1:8100，独立 .NET 组件、本仓库无源码），不打包、
      需另行部署；缺失时 ui_* 明确报错、其余功能不受影响，
      向导与 setup_gui_deps.py --check 会如实报告各档可用性。
      dist\MusePCSuite-portable.zip + dist\SHA256SUMS.txt
选型：onedir（非 onefile）——启动快、不每次解压到临时目录、杀软误报率
      明显低于 onefile；代价是文件夹体积大、要整包分发（zip 解决）。
      未签名 exe 会触发 SmartScreen「未知发布者」，README 已诚实说明。
#>
param([switch]$SmokeTest)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Fail($msg) { Write-Host "BUILD FAILED: $msg" -ForegroundColor Red; exit 1 }

# ---- 前置检查 ----
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { Fail "未找到 python，请先装 Python 3.10+ 并勾选 Add to PATH" }
function Test-PyImport($code) {
    # PS 5.1 + ErrorActionPreference=Stop turns native stderr into a
    # terminating error; route probes through cmd so a missing module
    # is just a nonzero exit code we can act on (real-machine find).
    cmd /c "python -c `"$code`" >nul 2>nul"
    return $LASTEXITCODE -eq 0
}
$pyVer = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$pyVer -lt [version]"3.10") { Fail "Python $pyVer 太旧，需要 3.10+" }
Write-Host "Python $pyVer OK"

if (-not (Test-PyImport "import PyInstaller")) {
    Write-Host "安装 PyInstaller..."
    & python -m pip install --upgrade pyinstaller
    if ($LASTEXITCODE -ne 0) { Fail "PyInstaller 安装失败" }
}
if (-not (Test-PyImport "import PySide6")) {
    Write-Host "安装 PySide6（控制中心依赖）..."
    & python -m pip install PySide6
    if ($LASTEXITCODE -ne 0) { Fail "PySide6 安装失败" }
}
$piVer = & python -c "import PyInstaller; print(PyInstaller.__version__)"
Write-Host "PyInstaller $piVer OK"
# 截图/OCR 依赖打进代理 exe（与 first_run.GUI_PIP_PACKAGES 保持一致）
if (-not (Test-PyImport "import PIL; from winrt.windows.media.ocr import OcrEngine")) {
    Write-Host "安装 Pillow + WinRT OCR 绑定（打进 MusePCAgent.exe）..."
    & python -m pip install Pillow winrt-Windows.Media.Ocr winrt-Windows.Globalization winrt-Windows.Storage winrt-Windows.Graphics.Imaging
    if ($LASTEXITCODE -ne 0) { Fail "Pillow/WinRT 安装失败（截图/OCR 将不可用，拒绝打出残缺包）" }
}
Write-Host "Pillow + WinRT OCR OK"

# ---- 源码定位：兼容仓库布局与暂存布局 ----
$agentDir = if (Test-Path "agent\agent.py") { "agent" } elseif (Test-Path "agent.py") { "." } else { Fail "找不到 agent.py" }
$centerApp = if (Test-Path "center\app.py") { "center\app.py" } elseif (Test-Path "..\muse-pc-center\app.py") { "..\muse-pc-center\app.py" } elseif (Test-Path "..\pc-center\app.py") { "..\pc-center\app.py" } else { Fail "找不到控制中心 app.py" }
foreach ($f in @("$agentDir\launcher.py", "$agentDir\first_run.py", "$agentDir\wizard_qt.py", "$agentDir\agent.py", "$agentDir\watchdog.py", "$agentDir\setup_gui_deps.py", $centerApp)) {
    if (-not (Test-Path $f)) { Fail "缺少源文件 $f" }
}

# ---- 清理旧产物 ----
foreach ($d in @("build", "dist")) {
    if (Test-Path $d) { Remove-Item $d -Recurse -Force }
}
New-Item -ItemType Directory -Path "dist\MusePCSuite" -Force | Out-Null

$common = @("--noconfirm", "--onedir", "--distpath", "dist\_stage", "--workpath", "build")

Write-Host "::notice title=build::打包启动器"; Write-Host "打包启动器 MusePCSuite.exe ..."
& python -m PyInstaller @common --windowed --name MusePCSuite `
    --paths $agentDir --hidden-import wizard_qt --hidden-import core.pairing --hidden-import core.sandbox --hidden-import PySide6.QtWidgets --hidden-import PySide6.QtGui --hidden-import PySide6.QtCore --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtCharts --exclude-module PySide6.QtDataVisualization --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtPdf --exclude-module PySide6.QtSql --exclude-module PySide6.QtTest --exclude-module PySide6.QtDesigner --exclude-module PySide6.QtHelp --exclude-module PySide6.QtLocation --exclude-module PySide6.QtPositioning --exclude-module PySide6.QtSensors --exclude-module PySide6.QtSerialPort --exclude-module PySide6.QtBluetooth --exclude-module PySide6.QtNfc --exclude-module PySide6.QtWebChannel --exclude-module PySide6.QtWebSockets --exclude-module PySide6.QtRemoteObjects --exclude-module PySide6.QtScxml --exclude-module PySide6.QtStateMachine --exclude-module PySide6.QtTextToSpeech --exclude-module PySide6.QtNetworkAuth "$agentDir\launcher.py"
if ($LASTEXITCODE -ne 0) { Fail "启动器打包失败" }

Write-Host "::notice title=build::打包代理"; Write-Host "打包代理 MusePCAgent.exe ..."
& python -m PyInstaller @common --console --name MusePCAgent `
    --paths $agentDir `
    --hidden-import core.safety --hidden-import core.config --hidden-import core.ui_logic --hidden-import core.ops --hidden-import core.shell --hidden-import core.screen --hidden-import core.flaui --hidden-import core.pairing --hidden-import core.connector --hidden-import core.mcp_tools --hidden-import core.approval --hidden-import core.index --hidden-import core.update --hidden-import core.sandbox `
    --collect-all PIL --collect-all winrt `
    "$agentDir\agent.py"
if ($LASTEXITCODE -ne 0) { Fail "代理打包失败" }

Write-Host "::notice title=build::打包看门狗"; Write-Host "打包看门狗 MusePCWatchdog.exe ..."
& python -m PyInstaller @common --console --name MusePCWatchdog `
    --paths $agentDir --hidden-import core.ops "$agentDir\watchdog.py"
if ($LASTEXITCODE -ne 0) { Fail "看门狗打包失败" }

Write-Host "::notice title=build::打包控制中心"; Write-Host "打包控制中心 MusePCCenter.exe ..."
& python -m PyInstaller @common --windowed --name MusePCCenter --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQml --exclude-module PySide6.Qt3DCore --exclude-module PySide6.QtCharts --exclude-module PySide6.QtDataVisualization --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtPdf --exclude-module PySide6.QtSql --exclude-module PySide6.QtTest --exclude-module PySide6.QtDesigner --exclude-module PySide6.QtHelp --exclude-module PySide6.QtLocation --exclude-module PySide6.QtPositioning --exclude-module PySide6.QtSensors --exclude-module PySide6.QtSerialPort --exclude-module PySide6.QtBluetooth --exclude-module PySide6.QtNfc --exclude-module PySide6.QtWebChannel --exclude-module PySide6.QtWebSockets --exclude-module PySide6.QtRemoteObjects --exclude-module PySide6.QtScxml --exclude-module PySide6.QtStateMachine --exclude-module PySide6.QtTextToSpeech --exclude-module PySide6.QtNetworkAuth $centerApp
if ($LASTEXITCODE -ne 0) { Fail "控制中心打包失败" }

# ---- 合并为一个便携目录 ----
# Launcher at root; agent/center/watchdog each in own subdir with
# own _internal (merged onedir trees clobber each other).
Copy-Item "dist\_stage\MusePCSuite\*" "dist\MusePCSuite\" -Recurse -Force
foreach ($pair in @(@("MusePCAgent","agent"), @("MusePCCenter","center"), @("MusePCWatchdog","watchdog"))) {
    New-Item -ItemType Directory -Path "dist\MusePCSuite\$($pair[1])" -Force | Out-Null
    Copy-Item "dist\_stage\$($pair[0])\*" "dist\MusePCSuite\$($pair[1])\" -Recurse -Force
}
Remove-Item "dist\_stage" -Recurse -Force
foreach ($doc in @("README.md", "SKILL.md", "LICENSE")) {
    if (Test-Path $doc) { Copy-Item $doc "dist\MusePCSuite\" }
}
Copy-Item "$agentDir\setup_gui_deps.py" "dist\MusePCSuite\"

# ---- 校验产物 ----
$minSize = @{ "MusePCSuite.exe" = 1MB; "agent\MusePCAgent.exe" = 1MB; "center\MusePCCenter.exe" = 1MB; "watchdog\MusePCWatchdog.exe" = 1MB }
foreach ($exe in $minSize.Keys) {
    $p = "dist\MusePCSuite\$exe"
    if (-not (Test-Path $p)) { Fail "产物缺失 $p" }
    $size = (Get-Item $p).Length
    if ($size -lt $minSize[$exe]) { Fail "$exe 只有 $size 字节，疑似打包不完整" }
    Write-Host "$exe  $([math]::Round($size/1MB,1)) MB OK"
}

# ---- 便携 zip + 校验和 ----
Compress-Archive -Path "dist\MusePCSuite\*" -DestinationPath "dist\MusePCSuite-portable.zip" -Force
$lines = Get-ChildItem "dist\MusePCSuite\*.exe", "dist\MusePCSuite\*\*.exe", "dist\MusePCSuite-portable.zip" |
    ForEach-Object { "$((Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower())  $($_.Name)" }
$lines | Set-Content "dist\SHA256SUMS.txt" -Encoding ascii
Write-Host ""
Write-Host "打包完成：dist\MusePCSuite\MusePCSuite.exe（双击即用）" -ForegroundColor Green
Write-Host "便携包：dist\MusePCSuite-portable.zip；校验和：dist\SHA256SUMS.txt"
Write-Host "下一步实机验证：双击启动 -> 首次向导 -> 控制中心显示已连接 -> 只读调用 -> 确认拦截。"
if ($SmokeTest) {
    # 干净数据目录冒烟：启动器拉起代理+看门狗、健康检查、杀代理验自愈。
    Write-Host "::notice title=build::冒烟测试（干净数据目录）"; Write-Host "冒烟测试（干净数据目录）..."
    $smokeHome = Join-Path $env:TEMP ("MusePCSuite-smoke-" + [guid]::NewGuid().ToString("N"))
    $env:MUSE_PC_SUITE_HOME = $smokeHome
    $env:MUSE_PC_SUITE_SKIP_ACL = "1"
    try {
        # No diag direct-run of the agent exe here: PyInstaller
        # onedir bootloader Kill() orphans the real agent child,
        # which then holds port 8101 with a different key and
        # the smoke health check can never pass.
        $proc = Start-Process "dist\MusePCSuite\MusePCSuite.exe" -ArgumentList "--smoke" -PassThru -NoNewWindow
        $null = $proc.Handle  # cache handle or ExitCode reads $null after exit (PS quirk: smoke passed, script still failed)
        $smokeOk = $proc.WaitForExit(240000)
        $proc.Refresh()
        Write-Host "::notice title=smoke-exit::ok=$smokeOk code=$($proc.ExitCode)"
        if (-not $smokeOk) { $proc.Kill() }
        if (-not $smokeOk -or $proc.ExitCode -ne 0) {
            Get-ChildItem $smokeHome -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch 'key|config|pairing|bound' } | ForEach-Object {
                Write-Host "::notice title=smoke-file::$($_.Name) $($_.Length)"
                $tail = (Get-Content $_.FullName -Tail 20 -ErrorAction SilentlyContinue) -join "%0A"
                if ($tail) { Write-Host "::error title=smoke $($_.Name)::$tail" }
            }
            Fail "冒烟测试失败 ok=$smokeOk 退出码 $($proc.ExitCode)；日志在 $smokeHome"
        }
        Write-Host "冒烟测试通过（agent 健康 + 看门狗自愈）" -ForegroundColor Green
    } finally {
        Remove-Item Env:MUSE_PC_SUITE_HOME -ErrorAction SilentlyContinue
    }
}
