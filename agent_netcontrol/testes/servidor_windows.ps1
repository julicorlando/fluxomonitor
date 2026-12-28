# Testa o agente do Windows contra um receptor local (usado na verificação automática).
$ErrorActionPreference = 'Stop'
$agente = Join-Path $PSScriptRoot '..\..\netcontrol\static\netcontrol\host\gesti_servidor.ps1'
$recebidos = Join-Path $env:TEMP 'gesti-recebidos.txt'
$servidor = @'
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length'])).decode()
        open(sys.argv[1], 'a', encoding='utf-8').write(self.path + ' ' + self.headers['Authorization'] + ' ' + body + '\n')
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(b'{"ok":true}')
http.server.HTTPServer(('127.0.0.1', 8099), H).serve_forever()
'@
$arquivo = Join-Path $env:TEMP 'receptor.py'
Set-Content $arquivo $servidor -Encoding ASCII
$processo = Start-Process python -ArgumentList "`"$arquivo`" `"$recebidos`"" -PassThru -WindowStyle Hidden
try {
    Start-Sleep 3
    $env:GESTI_TOKEN = 'token-de-teste'
    powershell -NoProfile -ExecutionPolicy Bypass -File $agente -Instalar -Url http://127.0.0.1:8099
    if ($LASTEXITCODE -ne 0) { throw 'A instalação falhou' }
    Remove-Item Env:GESTI_TOKEN
    Start-Sleep 100
    $linhas = @(Get-Content $recebidos -Encoding UTF8)
    Write-Host $linhas[0]
    if ($linhas.Count -lt 2) { throw 'A tarefa agendada não enviou dados' }
    if ($linhas[-1] -notmatch '^/api/v1/netcontrol/host/ Bearer token-de-teste ') { throw 'Envio fora do formato' }
    $dados = $linhas[-1].Substring($linhas[-1].IndexOf('{')) | ConvertFrom-Json
    if (-not $dados.disks[0].total -or $null -eq $dados.memory_percent) { throw 'Dados incompletos' }
    (icacls "$env:ProgramData\GesTiServidor") | Write-Host
    powershell -NoProfile -ExecutionPolicy Bypass -File $agente -Remover
    if (Test-Path "$env:ProgramData\GesTiServidor") { throw 'A remoção falhou' }
    Write-Host 'Agente do Windows aprovado'
} finally { Stop-Process $processo -Force }
