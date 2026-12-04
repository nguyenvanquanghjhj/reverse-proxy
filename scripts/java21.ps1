function Get-Java21Tools {
    $candidates = @()
    if ($env:JAVA_HOME) { $candidates += Join-Path $env:JAVA_HOME 'bin/javac.exe' }
    $onPath = Get-Command javac -ErrorAction SilentlyContinue
    if ($onPath) { $candidates += $onPath.Source }
    $portable = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../tools/jdk21'))
    if (Test-Path -LiteralPath $portable) {
        $candidates += @(Get-ChildItem -LiteralPath $portable -Directory | ForEach-Object { Join-Path $_.FullName 'bin/javac.exe' })
    }
    $compiler = $null
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (Test-Path -LiteralPath $candidate) {
            $version = & $candidate -version 2>&1
            if ($LASTEXITCODE -eq 0 -and "$version" -match '^javac 21(?:\.|\s|$)') { $compiler = $candidate; break }
        }
    }
    if (-not $compiler) { throw 'JDK 21 required. Set JAVA_HOME or install tools/jdk21.' }
    $jdkBin = Split-Path $compiler
    $tools = [pscustomobject]@{
        Javac = $compiler
        Java = Join-Path $jdkBin 'java.exe'
        Jar = Join-Path $jdkBin 'jar.exe'
    }
    $compilerVersion = & $tools.Javac -version 2>&1
    if ($LASTEXITCODE -ne 0 -or "$compilerVersion" -notmatch '^javac 21(?:\.|\s|$)') {
        throw "JDK 21 required; found $compilerVersion. Set JAVA_HOME and put its bin directory first in PATH."
    }
    $runtimeVersion = & $tools.Java --version
    if ($LASTEXITCODE -ne 0 -or "$runtimeVersion" -notmatch '^(openjdk|java) 21(?:\.|\s|-)') {
        throw "JDK 21 runtime required beside javac; found $runtimeVersion."
    }
    if (-not (Test-Path -LiteralPath $tools.Jar)) { throw "JDK jar tool missing: $($tools.Jar)" }
    return $tools
}

function Get-OwnedJavaProcesses([string]$RepoRoot) {
    $stateFile = Join-Path $RepoRoot '.shop/processes.json'
    if (-not (Test-Path -LiteralPath $stateFile)) { return }
    $records = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    foreach ($entry in $records.PSObject.Properties) {
        $process = Get-Process -Id $entry.Value.pid -ErrorAction SilentlyContinue
        if ($null -ne $process) {
            # PID reuse does not grant ownership; compare the OS creation timestamp too.
            if ($process.StartTime.ToFileTimeUtc().ToString() -eq $entry.Value.birth) { $entry.Name }
        }
    }
}
