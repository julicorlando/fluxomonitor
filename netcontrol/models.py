from datetime import timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from . import crypto

class Site(models.Model):
    name = models.CharField(max_length=120, unique=True)
    description = models.CharField(max_length=250, blank=True)
    def __str__(self): return self.name

class NetworkAsset(models.Model):
    KINDS = [('router','Roteador/MikroTik'),('switch','Switch'),('ap','Access Point'),('camera','Câmera IP'),('printer','Impressora'),('nvr','NVR'),('server','Servidor'),('other','Outro')]
    PROTOCOLS = [('none','Sem coleta'),('snmp','SNMP v2c'),('routeros','RouterOS REST v7'),('ros_api','RouterOS API (8728/8729)'),('snmpv3','SNMP v3'),('http_icmp','HTTP / ICMP'),('rdp','Área de Trabalho Remota (RDP)'),
                 ('presence','Visto pelo MikroTik (não responde a ping)')]
    MODES = [('central','Servidor GesTi (exige rota até o equipamento)'),('agent','Agente coletor local')]
    CRITICALITIES = [('critical','Crítica'),('high','Alta'),('normal','Normal'),('low','Baixa')]
    SNMP_AUTH = [('','Sem autenticação'),('MD5','MD5'),('SHA','SHA-1'),('SHA256','SHA-256'),('SHA512','SHA-512')]
    SNMP_PRIV = [('','Sem criptografia'),('DES','DES'),('AES','AES-128'),('AES256','AES-256')]
    DEFAULT_PORTS = {'snmp':161,'snmpv3':161,'ros_api':8728,'routeros':443,'rdp':3389}
    SECRET_FIELDS = {'snmp':('community',),'snmpv3':('auth_key','priv_key'),'ros_api':('password',),'routeros':('password',)}
    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=KINDS, default='other')
    site = models.ForeignKey(Site, on_delete=models.PROTECT, related_name='assets', null=True, blank=True)
    company = models.ForeignKey('helpdesk.Company', on_delete=models.PROTECT, related_name='network_assets', null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    mac = models.CharField(max_length=17, blank=True)
    manufacturer = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=120, blank=True)
    location = models.CharField(max_length=180, blank=True)
    patrimony = models.CharField(max_length=100, blank=True)
    protocol = models.CharField(max_length=10, choices=PROTOCOLS, default='none')
    collection_mode = models.CharField(max_length=10, choices=MODES, default='central')
    port = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    web_port = models.PositiveIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(65535)])
    web_https = models.BooleanField(default=False)
    service_ports = models.CharField(max_length=60, blank=True)
    criticality = models.CharField(max_length=10, choices=CRITICALITIES, default='normal')
    expected_interval = models.PositiveIntegerField(default=60, validators=[MinValueValidator(30), MaxValueValidator(3600)])
    latency_alert_ms = models.PositiveIntegerField(default=100, validators=[MaxValueValidator(60000)])
    sla_target = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('99.50'), validators=[MinValueValidator(0), MaxValueValidator(100)])
    auto_link = models.BooleanField(default=True)
    # Empty means the device must be on all day; see netcontrol.schedule.
    work_open = models.TimeField(null=True, blank=True)
    work_close = models.TimeField(null=True, blank=True)
    sunday_open = models.TimeField(null=True, blank=True)
    sunday_close = models.TimeField(null=True, blank=True)
    snmp_auth = models.CharField(max_length=10, choices=SNMP_AUTH, blank=True)
    snmp_priv = models.CharField(max_length=10, choices=SNMP_PRIV, blank=True)
    # Ciphertext only (netcontrol.crypto). Never rendered, logged or audited.
    secret_ciphertext = models.TextField(blank=True, editable=False)
    secret_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Latest accepted sample, so that the live panel never scans the history.
    snapshot = models.JSONField(default=dict, blank=True, editable=False)
    failure_streak = models.PositiveIntegerField(default=0, editable=False)
    quality_streak = models.PositiveIntegerField(default=0, editable=False)
    attention_streak = models.PositiveIntegerField(default=0, editable=False)
    # Last report of the agent installed on the server itself.
    host = models.JSONField(default=dict, blank=True, editable=False)
    host_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Legacy central collector: name of an environment variable, not the secret itself.
    credential_env = models.CharField(max_length=100, blank=True, help_text='Nome da variável de ambiente com community SNMP ou senha RouterOS')
    username = models.CharField(max_length=80, blank=True)
    verify_tls = models.BooleanField(default=True)
    enabled = models.BooleanField(default=True)
    last_status = models.CharField(max_length=20, default='unknown')
    last_checked = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=240, blank=True)
    def __str__(self): return self.name
    class Meta:
        ordering = ['site__name','name']

    @property
    def has_schedule(self):
        return bool(self.work_open and self.work_close)

    @property
    def tolerance(self):
        """Mesmo critério dos contadores: três intervalos, mínimo de 180 s."""
        return timedelta(seconds=max(180, self.expected_interval * 3))

    @property
    def effective_port(self):
        return self.port or self.DEFAULT_PORTS.get(self.protocol)

    @property
    def has_secret(self):
        return bool(self.secret_ciphertext)

    @property
    def services(self):
        return [int(p) for p in self.service_ports.split(',') if p]

    def host_data(self, now=None):
        """Métricas do agente instalado no servidor, enquanto recentes."""
        return self.host if self.host_at and (now or timezone.now()) - self.host_at <= timedelta(minutes=5) else {}

    def set_credentials(self, values):
        self.secret_ciphertext = crypto.encrypt(values)
        self.secret_updated_at = timezone.now()

    def get_credentials(self):
        return crypto.decrypt(self.secret_ciphertext)

    def live_status(self, now=None):
        if not self.enabled or self.protocol == 'none':
            return 'disabled'
        if not self.last_checked:
            return 'unknown'
        if (now or timezone.now()) - self.last_checked > self.tolerance:
            return 'stale'
        return self.last_status

class Interface(models.Model):
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='interfaces')
    index = models.PositiveIntegerField()
    name = models.CharField(max_length=120)
    status = models.CharField(max_length=20, default='unknown')
    speed_bps = models.BigIntegerField(null=True, blank=True)
    mac = models.CharField(max_length=32, blank=True)
    vlan = models.CharField(max_length=120, blank=True)
    last_seen = models.DateTimeField(auto_now=True)
    physical = models.BooleanField(default=True)
    critical = models.BooleanField(default=False)
    rx_bps = models.BigIntegerField(null=True, blank=True)
    tx_bps = models.BigIntegerField(null=True, blank=True)
    changed_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset','index'], name='netcontrol_unique_asset_interface')]
    def __str__(self): return f'{self.asset}: {self.name}'

class NetworkLink(models.Model):
    EVIDENCE = [('manual','Cadastrada manualmente'),('lldp','Informada pelo equipamento (LLDP)'),('detected','Detectada automaticamente'),('inferred','Suposta, falta conferir')]
    source = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='links_out')
    target = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='links_in')
    source_interface = models.ForeignKey(Interface, null=True, blank=True, on_delete=models.SET_NULL)
    target_interface = models.ForeignKey(Interface, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    evidence = models.CharField(max_length=20, choices=EVIDENCE, default='manual')
    notes = models.CharField(max_length=180, blank=True)
    # Owned by netcontrol.autolink; becomes manual when a person edits it.
    automatic = models.BooleanField(default=False)
    class Meta:
        verbose_name = 'conexão de rede'
        verbose_name_plural = 'conexões de rede'
    def __str__(self): return f'{self.source} → {self.target}'

class PollHistory(models.Model):
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='checks')
    created_at = models.DateTimeField(auto_now_add=True)
    successful = models.BooleanField(default=False)
    detail = models.CharField(max_length=240, blank=True)
    class Meta:
        ordering = ['-created_at']


class CollectorAgent(models.Model):
    """Escopo NetControl de uma ApiKey existente.

    A ApiKey continua responsável por digest e revogação. O escopo fica aqui para
    que o token do agente não acesse as contagens de fluxo, e vice-versa.
    """
    name = models.CharField(max_length=100, unique=True)
    api_key = models.OneToOneField('flow.ApiKey', on_delete=models.CASCADE, related_name='netcontrol_agent')
    companies = models.ManyToManyField('helpdesk.Company', related_name='collector_agents')
    can_ingest = models.BooleanField(default=True)
    can_read = models.BooleanField(default=False)
    deliver_credentials = models.BooleanField(default=False)
    # Token of a server agent: reports only this device and reads nothing.
    device = models.OneToOneField(NetworkAsset, null=True, blank=True, on_delete=models.CASCADE, related_name='host_agent')
    credentials_fingerprint = models.CharField(max_length=64, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    version = models.CharField(max_length=30, blank=True)
    hostname = models.CharField(max_length=100, blank=True)
    queue_depth = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['name']

    def __str__(self): return self.name


class DeviceSample(models.Model):
    """Uma coleta. Base do SLA; removida após a retenção (os consolidados ficam)."""
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='samples')
    agent = models.ForeignKey(CollectorAgent, null=True, blank=True, on_delete=models.SET_NULL)
    event_id = models.UUIDField()
    digest = models.CharField(max_length=64)
    collected_at = models.DateTimeField()
    received_at = models.DateTimeField(default=timezone.now)
    state = models.CharField(max_length=8, choices=[('up','Disponível'),('down','Indisponível'),('unknown','Não conclusivo')])
    latency_ms = models.FloatField(null=True, blank=True)
    packet_loss = models.FloatField(null=True, blank=True)
    rx_bps = models.BigIntegerField(null=True, blank=True)
    tx_bps = models.BigIntegerField(null=True, blank=True)
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset','event_id'], name='netcontrol_unique_sample')]
        indexes = [models.Index(fields=['asset','collected_at'], name='netcontrol_sample_time'),
                   models.Index(fields=['collected_at'], name='netcontrol_sample_retention')]


class HourlyStat(models.Model):
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='hours')
    hour = models.DateTimeField()
    up_seconds = models.FloatField(default=0)
    down_seconds = models.FloatField(default=0)
    samples = models.PositiveIntegerField(default=0)
    latency_sum = models.FloatField(default=0)
    latency_count = models.PositiveIntegerField(default=0)
    latency_max = models.FloatField(null=True, blank=True)
    loss_sum = models.FloatField(default=0)
    loss_count = models.PositiveIntegerField(default=0)
    rx_peak = models.BigIntegerField(null=True, blank=True)
    tx_peak = models.BigIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset','hour'], name='netcontrol_unique_hour')]


class InterfaceDaily(models.Model):
    interface = models.ForeignKey(Interface, on_delete=models.CASCADE, related_name='days')
    day = models.DateField(db_index=True)
    rx_peak = models.BigIntegerField(null=True, blank=True)
    tx_peak = models.BigIntegerField(null=True, blank=True)
    errors = models.BigIntegerField(default=0)
    crc_errors = models.BigIntegerField(default=0)
    drops = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['interface','day'], name='netcontrol_unique_interface_day')]


class Provider(models.Model):
    """Link de internet: o IP fixo do provedor, procurado no MikroTik a cada coleta."""
    STATES = [('waiting','Aguardando coleta'),('missing','IP não encontrado'),('up','Conectado'),('down','Fora')]
    name = models.CharField(max_length=80)
    router = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='providers')
    ip = models.GenericIPAddressField(protocol='IPv4')
    support = models.CharField(max_length=120, blank=True)
    # Kept when the address disappears: that is how a drop differs from a wrong IP.
    port = models.ForeignKey(Interface, null=True, blank=True, on_delete=models.SET_NULL, related_name='providers', editable=False)
    state = models.CharField(max_length=10, choices=STATES, default='waiting', editable=False)
    active = models.BooleanField(default=False, editable=False)
    changed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ['name', 'pk']
        constraints = [models.UniqueConstraint(fields=['router','ip'], name='netcontrol_unique_provider')]

    def __str__(self): return self.name


class NetworkIncident(models.Model):
    KINDS = [('offline','Equipamento indisponível'),('port_down','Queda de link'),
             ('quality','Latência ou perda elevada'),('attention','Precisa de atenção'),('no_data','Sem dados da coleta'),
             ('supply','Suprimento baixo'),('printer','Impressora precisa de atenção'),
             ('provider','Provedor de internet fora')]
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='incidents')
    interface = models.ForeignKey(Interface, null=True, blank=True, on_delete=models.CASCADE, related_name='incidents')
    kind = models.CharField(max_length=10, choices=KINDS)
    opened_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    detail = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ['-opened_at','-id']
        constraints = [
            models.UniqueConstraint(fields=['asset','kind'], condition=Q(resolved_at__isnull=True, interface__isnull=True), name='netcontrol_one_open_asset'),
            models.UniqueConstraint(fields=['interface','kind'], condition=Q(resolved_at__isnull=True, interface__isnull=False), name='netcontrol_one_open_port'),
        ]

    @property
    def seconds(self):
        return max(0, ((self.resolved_at or timezone.now()) - self.opened_at).total_seconds())


class DiscoveredHost(models.Model):
    """Aparelho visto pelo roteador (ARP, DHCP e vizinhos), ainda sem cadastro."""
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='discovered')
    mac = models.CharField(max_length=17)
    ip = models.GenericIPAddressField()
    name = models.CharField(max_length=80, blank=True)
    interface = models.CharField(max_length=80, blank=True)
    platform = models.CharField(max_length=80, blank=True)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField(db_index=True)
    ignored = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['asset','mac'], name='netcontrol_unique_host')]


class MacTable(models.Model):
    """Em qual porta de cada switch ou roteador os MACs aparecem. Só a última leitura."""
    asset = models.OneToOneField(NetworkAsset, on_delete=models.CASCADE, related_name='mac_table')
    macs = models.JSONField(default=dict, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    # Set by the search button and cleared by the server collector.
    requested_at = models.DateTimeField(null=True, blank=True)


class DeviceLog(models.Model):
    asset = models.ForeignKey(NetworkAsset, on_delete=models.CASCADE, related_name='logs')
    digest = models.CharField(max_length=64)
    logged_at = models.DateTimeField()
    topics = models.CharField(max_length=80, blank=True)
    message = models.CharField(max_length=250)

    class Meta:
        ordering = ['-logged_at','-id']
        constraints = [models.UniqueConstraint(fields=['asset','digest'], name='netcontrol_unique_log')]
