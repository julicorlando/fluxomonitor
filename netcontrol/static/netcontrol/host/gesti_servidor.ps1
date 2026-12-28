<#
  Agente de servidor do GesTi para Windows (PowerShell 5.1 ou superior).
  Envia CPU, memória e discos uma vez por minuto, por HTTPS. Não recebe comandos.

  Instalar (como administrador):  .\gesti_servidor.ps1 -Instalar -Url https://endereco-do-gesti
  Remover  (como administrador):  .\gesti_servidor.ps1 -Remover
#>
param([switch]$Instalar, [switch]$Remover, [string]$Url, [string]$Pasta = "$env:ProgramData\GesTiServidor")
$ErrorActionPreference = 'Stop'
$Versao = '1.0.0'
$Tarefa = 'GesTi - Agente do servidor'
$Config = Join-Path $Pasta 'config.json'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Enviar($Destino, $Token) {
    $so = Get-CimInstance Win32_OperatingSystem
    $cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
    $discos = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Where-Object { $_.Size -gt 0 } | ForEach-Object {
        @{ name = $_.DeviceID; total = [int64]$_.Size; free = [int64]$_.FreeSpace } })
    $dados = @{
        version = $Versao; hostname = $env:COMPUTERNAME; os = $so.Caption
        cpu_percent = $(if ($null -eq $cpu) { $null } else { [math]::Round($cpu, 1) })
        memory_percent = [math]::Round(100 * ($so.TotalVisibleMemorySize - $so.FreePhysicalMemory) / $so.TotalVisibleMemorySize, 1)
        uptime_seconds = [int64]((Get-Date) - $so.LastBootUpTime).TotalSeconds
        disks = $discos
    }
    $corpo = [Text.Encoding]::UTF8.GetBytes((ConvertTo-Json $dados -Depth 4 -Compress))
    Invoke-RestMethod -Method Post -Uri "$Destino/api/v1/netcontrol/host/" -Headers @{ Authorization = "Bearer $Token" } `
        -ContentType 'application/json; charset=utf-8' -Body $corpo -TimeoutSec 30 -MaximumRedirection 0 | Out-Null
}

if ($Remover) {
    Unregister-ScheduledTask -TaskName $Tarefa -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item $Pasta -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host 'Agente removido.'
    exit 0
}

if ($Instalar) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { throw 'Abra o PowerShell como administrador.' }
    $Url = $Url.TrimEnd('/')
    if ($Url -notmatch '^https://' -and $Url -notmatch '^http://127\.0\.0\.1(:\d+)?$') { throw 'Informe -Url com https://' }
    $token = $env:GESTI_TOKEN
    if (-not $token) { $token = (Read-Host 'Cole o token mostrado no GesTi').Trim() }
    Enviar $Url $token
    New-Item -ItemType Directory -Path $Pasta -Force | Out-Null
    # Only SYSTEM and Administrators may read the token or change the script.
    icacls $Pasta /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    @{ url = $Url; token = $token } | ConvertTo-Json | Set-Content $Config -Encoding UTF8
    $script = Join-Path $Pasta 'gesti_servidor.ps1'
    Copy-Item $PSCommandPath $script -Force
    $acao = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`" -Pasta `"$Pasta`""
    $gatilho = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
    $opcoes = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $Tarefa -Action $acao -Trigger $gatilho -Settings $opcoes -User 'S-1-5-18' -RunLevel Highest -Force | Out-Null
    Write-Host 'Agente instalado. O primeiro envio foi aceito pelo GesTi.'
    exit 0
}

$c = Get-Content $Config -Raw -Encoding UTF8 | ConvertFrom-Json
Enviar $c.url $c.token
