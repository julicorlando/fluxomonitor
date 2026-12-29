import re
import ipaddress

from django import forms

from helpdesk.models import Company

from . import access
from .credentials import CREDENTIAL_ENV
from .models import CollectorAgent, NetworkAsset
from .rdp import is_public
from .schedule import FIELDS as SCHEDULE

def private_address(value):
    address = ipaddress.ip_address(value)
    return address.is_private and not (address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified)


def secret(label, help_text='', **kwargs):
    # render_value=False: a stored or rejected value never returns to the page.
    return forms.CharField(label=label, required=False, strip=False, help_text=help_text, max_length=200,
                           widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}), **kwargs)


class NetworkAssetForm(forms.ModelForm):
    password = secret('Senha da API MikroTik')
    community = secret('Community SNMP', 'Use uma community somente leitura.')
    auth_key = secret('Senha de autenticação SNMPv3', min_length=8)
    priv_key = secret('Senha de criptografia SNMPv3', min_length=8)
    clear_secret = forms.BooleanField(label='Apagar a credencial salva', required=False)

    class Meta:
        model = NetworkAsset
        fields = ('name', 'kind', 'company', 'location', 'criticality', 'site', 'manufacturer', 'model', 'patrimony', 'mac',
                  'ip', 'collection_mode', 'protocol', 'port', 'web_port', 'web_https', 'service_ports', 'expected_interval',
                  'latency_alert_ms', 'sla_target', 'enabled', 'auto_link', *SCHEDULE,
                  'username', 'verify_tls', 'snmp_auth', 'snmp_priv', 'credential_env')
        labels = {
            'name': 'Nome', 'kind': 'Tipo', 'company': 'Empresa', 'location': 'Local físico', 'criticality': 'Criticidade',
            'site': 'Unidade (opcional)', 'manufacturer': 'Fabricante', 'model': 'Modelo', 'patrimony': 'Patrimônio', 'mac': 'MAC',
            'ip': 'Endereço IP', 'collection_mode': 'Quem coleta', 'protocol': 'Protocolo', 'port': 'Porta da API / SNMP / RDP',
            'web_port': 'Porta da página de gerência', 'web_https': 'A página de gerência usa HTTPS',
            'service_ports': 'Portas de serviço a verificar',
            'expected_interval': 'Intervalo esperado de coleta (segundos)', 'latency_alert_ms': 'Alertar latência a partir de (ms)',
            'sla_target': 'Meta de disponibilidade (%)', 'enabled': 'Monitoramento ativo', 'username': 'Usuário de leitura',
            'verify_tls': 'Exigir certificado válido na API', 'snmp_auth': 'Autenticação SNMPv3', 'snmp_priv': 'Criptografia SNMPv3',
            'auto_link': 'Detectar a porta e criar a conexão sozinho',
            'work_open': 'Segunda a sábado: liga às', 'work_close': 'Segunda a sábado: desliga às',
            'sunday_open': 'Domingo: liga às', 'sunday_close': 'Domingo: desliga às',
            'credential_env': 'Variável de ambiente (alternativa do coletor central)',
        }
        help_texts = {
            'sunday_close': 'Domingo vazio, com o resto preenchido, significa fechado.',
            'port': 'Vazio usa o padrão: 8728 na API MikroTik, 161 no SNMP, 3389 no RDP. Informe 8729 para a API com TLS.',
            'web_port': 'Ex.: 80 ou 443. Vazio não verifica a página.',
            'service_ports': 'Ex.: 554 (vídeo da câmera), 8000. Até 5, separadas por vírgula. Avisa se uma delas parar de responder.',
            'latency_alert_ms': '0 desativa. O alerta abre após três coletas seguidas acima do limite.',
            'verify_tls': 'Desmarque se a API com TLS (8729) usa certificado autoassinado.',
            'credential_env': 'Nome da variável, não o segredo. Prefixos aceitos: NETCONTROL_ e CRED_.',
        }
        widgets = {
            **{name: forms.TimeInput(attrs={'type': 'time'}, format='%H:%M') for name in SCHEDULE},
            'name': forms.TextInput(attrs={'placeholder': 'Ex.: Switch principal - Bloco A'}),
            'ip': forms.TextInput(attrs={'placeholder': '192.168.0.1'}),
            'location': forms.TextInput(attrs={'placeholder': 'Prédio, andar, sala ou rack'}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['company'].queryset = access.companies(user)
        self.fields['company'].required = True
        self.fields['ip'].required = True
        if not user.is_superuser:
            # Environment variables are shared by the server, outside company scope.
            del self.fields['credential_env']
        if not self.instance.pk:
            self.fields['collection_mode'].initial = 'agent'
            self.fields['protocol'].initial = 'snmp'

    def clean_ip(self):
        value = self.cleaned_data['ip']
        if value and not private_address(value) and not is_public(value):
            raise forms.ValidationError('Este endereço não pode ser monitorado.')
        return value

    def clean_service_ports(self):
        ports = self.cleaned_data.get('service_ports', '').replace(';', ',').replace(' ', ',').split(',')
        ports = list(dict.fromkeys(p for p in ports if p))
        if len(ports) > 5 or not all(p.isascii() and p.isdigit() and len(p) <= 5 and 1 <= int(p) <= 65535 for p in ports):
            raise forms.ValidationError('Informe até 5 portas entre 1 e 65535, separadas por vírgula.')
        return ','.join(str(int(p)) for p in ports)

    def clean_credential_env(self):
        name = self.cleaned_data.get('credential_env', '').strip()
        if name and not CREDENTIAL_ENV.fullmatch(name):
            raise forms.ValidationError('Use uma variável em maiúsculas iniciada por NETCONTROL_ ou CRED_.')
        return name

    def clean(self):
        data = super().clean()
        for opens, closes in (SCHEDULE[:2], SCHEDULE[2:]):
            start, end = data.get(opens), data.get(closes)
            if bool(start) != bool(end):
                self.add_error(closes if start else opens, 'Informe os dois horários.')
            elif start and start >= end:
                self.add_error(closes, 'Deve ser depois do horário de ligar. Para meia-noite, use 23:59.')
        if data.get('sunday_open') and not data.get('work_open'):
            self.add_error('work_open', 'Informe também o horário de segunda a sábado.')
        protocol, central = data.get('protocol'), data.get('collection_mode') == 'central'
        if not central and protocol == 'routeros':
            self.add_error('protocol', 'RouterOS REST é coletado pelo servidor. No agente local use RouterOS API.')
        if data.get('service_ports') and (protocol != 'http_icmp' or not central):
            self.add_error('service_ports', 'Disponível com HTTP / ICMP e coleta pelo servidor GesTi.')
        if not central and protocol == 'rdp':
            self.add_error('collection_mode', 'A Área de Trabalho Remota é verificada pelo servidor GesTi.')
        if protocol == 'presence':
            if not central:
                self.add_error('collection_mode', 'Este modo usa o MikroTik lido pelo servidor GesTi.')
            if not re.fullmatch(r'(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}', data.get('mac', '').strip()):
                self.add_error('mac', 'Informe o MAC: é por ele que o MikroTik reconhece o aparelho. Ex.: 40:ED:00:00:00:00')
        # Credentials and management protocols never leave the internal network.
        if data.get('ip') and is_public(data['ip']) and protocol not in ('rdp', 'http_icmp', 'none'):
            self.add_error('ip', 'Endereço público aceita somente Área de Trabalho Remota (RDP) ou HTTP / ICMP.')
        if protocol in ('routeros', 'ros_api', 'snmpv3') and not data.get('username'):
            self.add_error('username', 'Informe o usuário de leitura.')
        if protocol == 'snmpv3' and data.get('snmp_priv') and not data.get('snmp_auth'):
            self.add_error('snmp_auth', 'A criptografia SNMPv3 exige autenticação.')
        names = [n for n in NetworkAsset.SECRET_FIELDS.get(protocol, ())
                 if not (n == 'auth_key' and not data.get('snmp_auth')) and not (n == 'priv_key' and not data.get('snmp_priv'))]
        typed = {n: data[n] for n in names if data.get(n)}
        old = NetworkAsset.objects.get(pk=self.instance.pk) if self.instance.pk else None
        # Otherwise editing the IP would send the stored credential to another host.
        keep = bool(old and old.secret_ciphertext and not data.get('clear_secret') and old.protocol == protocol
                    and all(getattr(old, f) == data.get(f) for f in ('ip', 'port', 'collection_mode', 'snmp_auth', 'snmp_priv')))
        uses_env = central and len(names) == 1 and data.get('credential_env', old.credential_env if old else '')
        if uses_env and 'credential_env' not in self.fields and data.get('ip') and data['ip'] != old.ip:
            self.add_error('ip', 'Este equipamento usa credencial do servidor. Peça a um administrador para mudar o endereço.')
        if names and not uses_env and len(typed) != len(names) and not (keep and not typed):
            moved = old and old.secret_ciphertext and not data.get('clear_secret')
            for name in names:
                if name not in typed and name not in self.errors:
                    self.add_error(name, 'Digite novamente: endereço, protocolo ou parte da credencial mudou.' if moved else 'Informe a credencial de leitura.')
        self.new_credentials = typed if typed else (None if keep else {})
        return data

    def save(self, commit=True):
        if self.new_credentials is not None and (self.new_credentials or self.instance.secret_ciphertext):
            self.instance.set_credentials(self.new_credentials)
        return super().save(commit)


class AgentForm(forms.ModelForm):
    companies = forms.ModelMultipleChoiceField(label='Empresas atendidas', queryset=Company.objects.all(), widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = CollectorAgent
        fields = ('name', 'companies', 'can_ingest', 'deliver_credentials', 'can_read')
        labels = {'name': 'Nome do agente', 'can_ingest': 'Enviar coletas', 'can_read': 'Consultar o estado atual (Power BI, integrações)',
                  'deliver_credentials': 'Receber as credenciais dos equipamentos por HTTPS'}
        help_texts = {'deliver_credentials': 'Sem esta opção, as credenciais precisam ser digitadas no arquivo de configuração do agente.'}

    def clean(self):
        data = super().clean()
        if not data.get('can_ingest') and not data.get('can_read'):
            raise forms.ValidationError('Selecione uma permissão.')
        if data.get('deliver_credentials') and not data.get('can_ingest'):
            self.add_error('deliver_credentials', 'Somente agentes que enviam coletas recebem credenciais.')
        return data
