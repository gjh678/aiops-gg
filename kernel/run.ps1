# kernel/run.ps1 —— 加载 kernel/.env 后运行内核命令
# 用法：
#   .\kernel\run.ps1 check          # 接线自检（不调模型、不联网）
#   .\kernel\run.ps1 demo           # 真实模型跑一次诊断
#   .\kernel\run.ps1 demo "订单服务超时"
#   .\kernel\run.ps1 tests          # 跑全部单元测试
#   .\kernel\run.ps1 team           # 离线三岗演示（不调模型）
#   .\kernel\run.ps1 team-approve   # 离线三岗 + 模拟审批闭环
#   .\kernel\run.ps1 eval           # 跑离线评测

param(
    [Parameter(Position=0)][string]$Action = "check",
    [Parameter(Position=1)][string]$Alert = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$EnvFile = Join-Path $Root "kernel\.env"
$Py = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Py)) { Write-Host "[错误] 找不到 $Py" -ForegroundColor Red; exit 1 }
if (-not (Test-Path $EnvFile)) { Write-Host "[错误] 找不到 kernel\.env（先复制 .env.example 并填值）" -ForegroundColor Red; exit 1 }

# 逐行加载 .env（忽略注释与空行）
Get-Content $EnvFile -Encoding UTF8 | ForEach-Object {
    $line = $_.Trim()
    if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
        $i = $line.IndexOf("=")
        $k = $line.Substring(0, $i).Trim()
        $v = $line.Substring($i + 1).Trim()
        [Environment]::SetEnvironmentVariable($k, $v, "Process")
    }
}

Push-Location $Root
try {
    switch ($Action) {
        "check"        { & $Py "kernel\demo.py" --check }
        "demo"         { if ($Alert) { & $Py "kernel\demo.py" --alert $Alert } else { & $Py "kernel\demo.py" } }
        "tests"        { & $Py "kernel\tests\run_tests.py" }
        "team"         { & $Py "kernel\team_demo.py" }
        "team-approve" { & $Py "kernel\team_demo.py" --approve }
        "eval"         { & $Py "kernel\eval_demo.py" }
        default        { Write-Host "未知动作：$Action（check|demo|tests|team|team-approve|eval）" -ForegroundColor Yellow; exit 2 }
    }
}
finally { Pop-Location }
