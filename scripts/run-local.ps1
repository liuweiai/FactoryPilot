param(
    [string]$JavaHome = '',
    [string]$Python = '',
    [switch]$SkipBuild,
    [switch]$Live,
    [switch]$FreshDemo,
    [switch]$CheckUI,
    [switch]$Check
)

$ErrorActionPreference = 'Stop'
if ($CheckUI) {
    if ($Live) { throw 'UI checks use the offline synthetic demo only.' }
    $Check = $FreshDemo = $true
}
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$processes = [System.Collections.Generic.List[System.Diagnostics.Process]]::new()
$logDirectory = Join-Path $projectRoot '.test-tmp/local-stack'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null

# Read configuration as data; never evaluate dotenv values as PowerShell code.
$dotenv = Join-Path $projectRoot '.env'
if (Test-Path -LiteralPath $dotenv) {
    foreach ($line in Get-Content -LiteralPath $dotenv -Encoding UTF8) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') {
            $configName = $Matches[1]
            $configValue = $Matches[2].Trim()
            if ($configValue.Length -ge 2 -and (($configValue.StartsWith('"') -and $configValue.EndsWith('"')) -or ($configValue.StartsWith("'") -and $configValue.EndsWith("'")))) {
                $configValue = $configValue.Substring(1, $configValue.Length - 2)
            }
            [Environment]::SetEnvironmentVariable($configName, $configValue, 'Process')
        }
    }
}

if (-not $JavaHome) {
    $commonJava = Join-Path $env:ProgramFiles 'Java/jdk-21'
    if (Test-Path -LiteralPath $commonJava) { $JavaHome = $commonJava }
    else { $JavaHome = $env:JAVA_HOME }
}
if (-not $JavaHome) { throw 'Install Java 21 and pass -JavaHome <JDK directory>.' }
$javaExecutable = Join-Path $JavaHome 'bin/java.exe'
$javaVersion = (& $javaExecutable -version 2>&1 | Out-String)
if ($javaVersion -notmatch 'version "21[.\"]') { throw 'This launcher requires Java 21.' }
$env:JAVA_HOME = $JavaHome
$env:PATH = (Join-Path $JavaHome 'bin') + ';' + $env:PATH
if (-not $Python) { $Python = Join-Path $projectRoot '.venv/Scripts/python.exe' }
if (-not (Test-Path -LiteralPath $Python)) { throw 'Create .venv and install agent-service[dev], or pass -Python <python.exe>.' }
$nodeExecutable = (Get-Command node -ErrorAction Stop).Source
if ([int]((& $nodeExecutable -v).TrimStart('v').Split('.')[0]) -lt 20 -and (Test-Path -LiteralPath 'C:/nodejs/node.exe')) {
    $nodeExecutable = 'C:/nodejs/node.exe'
}
if ([int]((& $nodeExecutable -v).TrimStart('v').Split('.')[0]) -lt 20) { throw 'Node.js 20+ is required.' }
$env:PATH = (Split-Path $nodeExecutable) + ';' + $env:PATH

if ($CheckUI) {
    if ([int]((& $nodeExecutable -v).TrimStart('v').Split('.')[0]) -lt 22) { throw 'Use Node 22+ for UI checks.' }
    $inUse = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
        Where-Object { $_.Port -in @(8000, 8080, 8082, 5173) }
    if ($inUse) { throw 'UI checks require free ports 8000, 8080, 8082 and 5173 for isolated services.' }
}

# Use local synthetic-data backends, preserving .env and existing MySQL services.
$env:APP_ENV = 'development'
$env:DATA_BACKEND = 'sqlite'
$env:DATABASE_PATH = Join-Path $projectRoot 'data/local-agent.db'
$env:CHECKPOINT_PATH = Join-Path $projectRoot 'data/local-checkpoints.db'
$env:REDIS_ENABLED = 'false'
$env:AGENT_ADMISSION_ENABLED = 'false'
$env:CORE_ENFORCE_EXECUTION_FENCE = 'false'
$env:TASK_QUEUE_BACKEND = 'local'
$env:KNOWLEDGE_BACKEND = 'lexical'
$env:NEO4J_ENABLED = 'false'
$env:A2A_ENABLED = 'false'
$env:TOOL_TRANSPORT = 'inprocess'
$env:REQUIRE_GATEWAY_AUTH = 'true'
$env:VITE_AUTH_ENABLED = 'true'
$env:VITE_API_BASE = ''
$env:WORK_ORDER_BACKEND = 'java'
$env:MES_CORE_URL = 'http://localhost:8082'
$env:AGENT_SERVICE_URL = 'http://localhost:8000'
$env:CORE_DATABASE_URL = 'jdbc:h2:file:' + ($projectRoot.Replace('\','/')) + '/data/mes-core;MODE=MySQL;DB_CLOSE_ON_EXIT=FALSE;WRITE_DELAY=0'
if ($FreshDemo) {
    $demoDirectory = Join-Path $projectRoot ('.test-tmp/demo-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $demoDirectory | Out-Null
    $env:DATABASE_PATH = Join-Path $demoDirectory 'agent.db'
    $env:CHECKPOINT_PATH = Join-Path $demoDirectory 'checkpoints.db'
    $env:CORE_DATABASE_URL = 'jdbc:h2:file:' + ($demoDirectory.Replace('\','/')) + '/mes-core;MODE=MySQL;DB_CLOSE_ON_EXIT=FALSE;WRITE_DELAY=0'
    Write-Host "Fresh isolated demo data: $demoDirectory"
}
$env:CORE_DATABASE_USER = 'sa'
$env:CORE_DATABASE_PASSWORD = ''
$env:TASK_DISPATCH_POLL_SECONDS = '0.5'
$env:TASK_RECOVERY_SECONDS = '10'
$env:PYTHONPATH = Join-Path $projectRoot 'agent-service/src'
$env:AGENT_MODE = if ($Live) { 'llm' } else { 'demo' }
$env:CORE_DEMO_INSPECTIONS = if ($FreshDemo -and -not $Live) { 'true' } else { 'false' }
$env:VITE_DEMO_INSPECTIONS = $env:CORE_DEMO_INSPECTIONS
if (-not $Live) { $env:LANGSMITH_TRACING = 'false'; $env:LANGCHAIN_TRACING_V2 = 'false' }

function Start-LocalService([string]$Name, [string]$Executable, [string[]]$Arguments, [string]$Directory) {
    $started = Start-Process -FilePath $Executable -ArgumentList $Arguments -WorkingDirectory $Directory `
        -RedirectStandardOutput (Join-Path $logDirectory "$Name.out.log") `
        -RedirectStandardError (Join-Path $logDirectory "$Name.err.log") -WindowStyle Hidden -PassThru
    $processes.Add($started)
}

Push-Location $projectRoot
try {
    if (-not $SkipBuild) {
        & mvn -B -f mes-core/pom.xml -DskipTests package
        if ($LASTEXITCODE -ne 0) { throw 'mes-core build failed.' }
        & mvn -B -f mes-gateway/pom.xml -DskipTests package
        if ($LASTEXITCODE -ne 0) { throw 'mes-gateway build failed.' }
    }
    Push-Location (Join-Path $projectRoot 'frontend')
    try {
        if (-not $SkipBuild -or -not (Test-Path 'node_modules/vite/bin/vite.js')) {
            & npm ci
            if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
        }
    } finally { Pop-Location }

    Start-LocalService 'core' $javaExecutable @('-jar', ('"' + (Join-Path $projectRoot 'mes-core/target/mes-core-0.2.0.jar') + '"'), '--server.port=8082') $projectRoot
    Start-LocalService 'agent' $Python @('-m','uvicorn','factorypilot.main:app','--host','127.0.0.1','--port','8000') $projectRoot
    Start-LocalService 'gateway' $javaExecutable @('-jar', ('"' + (Join-Path $projectRoot 'mes-gateway/target/mes-gateway-0.1.0.jar') + '"'), '--server.port=8080') $projectRoot
    Start-LocalService 'frontend' $nodeExecutable @('node_modules/vite/bin/vite.js','--host','127.0.0.1','--port','5173','--strictPort') (Join-Path $projectRoot 'frontend')
    Write-Host 'Local stack: http://localhost:5173/?view=console'
    Write-Host 'Demo login: supervisor / supervisor123; operator / operator123'
    Write-Host "Logs: $logDirectory"
    Write-Host 'Press Ctrl+C in this terminal to stop the processes started by this script.'
    if ($Check) {
        $ready = $false
        for ($attempt = 0; $attempt -lt 45; $attempt++) {
            foreach ($process in $processes) {
                if ($process.HasExited) { throw "A local service exited. Inspect logs at $logDirectory" }
            }
            try {
                foreach ($uri in @('http://127.0.0.1:8082/actuator/health', 'http://127.0.0.1:8000/health', 'http://127.0.0.1:8080/actuator/health', 'http://127.0.0.1:5173/')) {
                    Invoke-WebRequest -UseBasicParsing -Uri $uri -TimeoutSec 5 | Out-Null
                }
                $ready = $true
                break
            } catch { $lastReadyError = "${uri}: $($_.Exception.Message)"; if ($attempt % 10 -eq 0) { Write-Host "Waiting: $lastReadyError" }; Start-Sleep -Seconds 1 }
        }
        if (-not $ready) { throw "Local stack readiness timed out. $lastReadyError" }
        if ($CheckUI) {
            & $nodeExecutable (Join-Path $projectRoot 'scripts/verify_console.mjs') $demoDirectory
            if ($LASTEXITCODE -ne 0) { throw 'Browser workflow failed.' }
        }
        Write-Host 'PASS: all four local services are ready; stopping startup-check processes.'
        return
    }
    while ($true) {
        foreach ($process in $processes) {
            if ($process.HasExited) { throw "A local service exited. Inspect logs at $logDirectory" }
        }
        Start-Sleep -Seconds 2
    }
} finally {
    foreach ($process in $processes) {
        if (-not $process.HasExited) { Stop-Process -Id $process.Id -ErrorAction SilentlyContinue }
    }
    Pop-Location
}
