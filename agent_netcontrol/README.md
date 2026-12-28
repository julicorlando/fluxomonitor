# Agente coletor local do GesTi

Roda em um PC ou servidor da rede `192.168.0.x`, consulta MikroTik e switches em modo somente leitura e envia as coletas ao GesTi por HTTPS. Não abre portas e não altera equipamentos.

## 1. Preparar no GesTi

1. Em **Equipamentos de rede**, cadastre cada equipamento com **Quem coleta: Agente coletor local**.
2. Em **Agentes coletores**, crie o agente, marque as empresas e copie o token. Para usar as credenciais cadastradas no GesTi, marque **Receber as credenciais dos equipamentos por HTTPS**. Sem essa opção, preencha `DEVICE_ID_...` no `config.env`.

## 2. Preparar os equipamentos

- **MikroTik**: crie um usuário exclusivo no grupo com `read,api` e restrinja o serviço ao IP do agente:

  ```
  /user group add name=gesti policy=read,api
  /user add name=gesti group=gesti address=IP_DO_AGENTE password=SENHA_FORTE
  /ip service set api address=IP_DO_AGENTE/32 disabled=no
  ```

  A porta 8728 trafega sem criptografia. Prefira a 8729 (`api-ssl`) quando houver certificado no roteador. Leases DHCP com `critico` no comentário são acompanhados individualmente.
- **Switches**: habilite SNMP somente leitura e limite ao IP do agente. Prefira SNMP v3 se o modelo oferecer.

- **Impressoras**: habilite SNMP somente leitura, cadastre com **Tipo: Impressora** e intervalo de 300 segundos. Exige o agente 1.1.0 ou mais recente.

## 3. Windows (.exe)

1. Com Python 3.10 ou mais recente instalado, execute `build_windows.bat`. O resultado fica em `dist\agent_netcontrol.exe`. O executável precisa ser gerado no Windows.
2. Copie o `.exe` para `C:\GesTi\` e crie `C:\GesTi\config.env` a partir de `config.example.env`.
3. Teste: `C:\GesTi\agent_netcontrol.exe --check`
4. Em um Prompt como administrador, restrinja a pasta e crie a tarefa que inicia com o computador:

   ```
   icacls C:\GesTi /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F
   schtasks /create /tn "GesTi NetControl" /tr "C:\GesTi\agent_netcontrol.exe" /sc onstart /ru SYSTEM /rl HIGHEST
   powershell -Command "Set-ScheduledTask -TaskName 'GesTi NetControl' -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)"
   schtasks /run /tn "GesTi NetControl"
   ```

   O terceiro comando é necessário: por padrão, o Windows encerra tarefas após 72 horas. Desative também a suspensão do computador.

## 4. Linux (systemd)

```
sudo useradd --system --home /opt/gesti-agent gesti-agent
sudo mkdir -p /opt/gesti-agent && sudo cp agent_netcontrol.py requirements.txt /opt/gesti-agent/
sudo cp config.example.env /opt/gesti-agent/config.env   # preencha
sudo python3 -m venv /opt/gesti-agent/.venv
sudo /opt/gesti-agent/.venv/bin/pip install -r /opt/gesti-agent/requirements.txt
sudo chown -R gesti-agent: /opt/gesti-agent && sudo chmod 600 /opt/gesti-agent/config.env
sudo cp gesti-netcontrol.service /etc/systemd/system/
sudo systemctl enable --now gesti-netcontrol
```

## Como se comporta

- **Sem internet**: guarda as coletas em SQLite por até `QUEUE_DAYS` e reenvia em ordem. O servidor reconhece repetições pelo `event_id`.
- **Credenciais do servidor**: ficam somente na memória. Se o agente reiniciar sem internet, faz apenas ping e verificação da página até reconectar.
- **Computador sem rede**: se todos os equipamentos e o GesTi falharem juntos, o estado é enviado como desconhecido, sem contar como queda.
- **Relógio errado**: os horários são corrigidos pela hora do servidor.
- **Log**: `agent_netcontrol.log`, com rotação, sem senhas nem token.
- A primeira coleta após iniciar não tem tráfego nem erros, que dependem da diferença entre duas leituras.
