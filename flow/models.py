from django.db import models
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator,MaxValueValidator
from decimal import Decimal
class DeviceGroup(models.Model):
    name=models.CharField(max_length=100,unique=True)
    def __str__(self):return self.name
class Camera(models.Model):
    name=models.CharField(max_length=100)
    ip=models.GenericIPAddressField()
    replica_slot=models.PositiveSmallIntegerField(default=0,editable=False)
    serial=models.CharField(max_length=100,unique=True,null=True,blank=True)
    enabled=models.BooleanField(default=True)
    last_seen=models.DateTimeField(null=True,blank=True)
    group=models.ForeignKey(DeviceGroup,null=True,blank=True,on_delete=models.SET_NULL)
    include_in_total=models.BooleanField(default=True)
    idle_alert_minutes=models.PositiveSmallIntegerField(default=60,help_text='Sem movimento durante o expediente configurado. 0 desativa; contato recente não comprova funcionamento do sensor.')
    expected_interval=models.PositiveIntegerField(default=60,help_text='Intervalo esperado em segundos')
    location=models.CharField(max_length=150,blank=True)
    manufacturer=models.CharField(max_length=100,blank=True)
    model=models.CharField(max_length=100,blank=True)
    api_url=models.URLField(blank=True,help_text='Endereço documentado da API web do equipamento; não consultado automaticamente.')
    def _assign_replica_slot(self):
        others=Camera.objects.filter(ip=self.ip).exclude(pk=self.pk)
        if self.ip=='192.168.1.237':
            used=set(others.values_list('replica_slot',flat=True))
            if len(used)>=2:raise ValidationError({'ip':'O IP 192.168.1.237 permite no máximo dois cadastros.'})
            if self.replica_slot in used:self.replica_slot=next(i for i in (0,1) if i not in used)
        else:
            self.replica_slot=0
            if others.exists():raise ValidationError({'ip':'Este IP já está cadastrado. Somente 192.168.1.237 permite dois cadastros.'})
    def clean(self):
        super().clean()
        self._assign_replica_slot()
    def save(self,*args,**kwargs):
        self._assign_replica_slot()
        if kwargs.get('update_fields') is not None and 'ip' in kwargs['update_fields']:
            kwargs['update_fields']=set(kwargs['update_fields'])|{'replica_slot'}
        super().save(*args,**kwargs)
    class Meta:
        constraints=[
            models.UniqueConstraint(fields=['ip','replica_slot'],name='unique_ip_replica_slot'),
            models.CheckConstraint(condition=models.Q(replica_slot=0)|(models.Q(ip='192.168.1.237')&models.Q(replica_slot=1)),name='only_237_second_slot'),
        ]
        verbose_name='Dispositivo'
        verbose_name_plural='Dispositivos'
    def __str__(self): return self.name
class ApiKey(models.Model):
    name=models.CharField(max_length=100)
    digest=models.CharField(max_length=64,unique=True)
    camera=models.ForeignKey(Camera,null=True,blank=True,on_delete=models.CASCADE)
    can_ingest=models.BooleanField(default=False)
    can_read=models.BooleanField(default=True)
    enabled=models.BooleanField(default=True)
    def __str__(self): return self.name
class RawDelivery(models.Model):
    camera=models.ForeignKey(Camera,on_delete=models.PROTECT)
    received_at=models.DateTimeField(auto_now_add=True)
    payload=models.JSONField()
    status=models.CharField(max_length=30,default='captured')
class Reading(models.Model):
    camera=models.ForeignKey(Camera,on_delete=models.PROTECT)
    event_id=models.CharField(max_length=128)
    timestamp=models.DateTimeField()
    entries=models.PositiveIntegerField()
    exits=models.PositiveIntegerField()
    mode=models.CharField(max_length=12,choices=[('delta','Intervalo'),('cumulative','Acumulado')])
    counter_epoch=models.CharField(max_length=80,blank=True)
    raw=models.ForeignKey(RawDelivery,on_delete=models.PROTECT)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['camera','event_id'],name='unique_camera_event')]
        indexes=[models.Index(fields=['camera','timestamp'])]
class DailyReport(models.Model):
    day=models.DateField(unique=True)
    data=models.JSONField()
    updated_at=models.DateTimeField(auto_now=True)

class OpeningHours(models.Model):
    weekday=models.PositiveSmallIntegerField(unique=True,choices=[(0,'Segunda'),(1,'Terça'),(2,'Quarta'),(3,'Quinta'),(4,'Sexta'),(5,'Sábado'),(6,'Domingo')])
    closed=models.BooleanField(default=False)
    opens=models.TimeField(default='00:00')
    closes=models.TimeField(default='23:59:59')
class CalendarException(models.Model):
    is_holiday=models.BooleanField(default=False,verbose_name="Feriado / dia especial (fluxo final às 21h)")
    day=models.DateField(unique=True)
    closed=models.BooleanField(default=True)
    description=models.CharField(max_length=150)
class FlowEvent(models.Model):
    title=models.CharField(max_length=150)
    day=models.DateField()
    group=models.ForeignKey(DeviceGroup,null=True,blank=True,on_delete=models.SET_NULL)
    notes=models.TextField(blank=True)
class AuditLog(models.Model):
    at=models.DateTimeField(auto_now_add=True)
    actor=models.CharField(max_length=150,default='sistema')
    action=models.CharField(max_length=60)
    object_type=models.CharField(max_length=80)
    object_id=models.CharField(max_length=80)
    changes=models.JSONField(default=dict)
class DeviceAlert(models.Model):
    kind=models.CharField(max_length=20,default='communication')
    camera=models.ForeignKey(Camera,on_delete=models.CASCADE)
    opened_at=models.DateTimeField()
    resolved_at=models.DateTimeField(null=True,blank=True)
    reason=models.CharField(max_length=150)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['camera','kind'],condition=models.Q(resolved_at__isnull=True),name='one_open_alert_per_kind')]
class ScheduledSummary(models.Model):
    kind=models.CharField(max_length=10)
    start=models.DateField()
    end=models.DateField()
    generated_at=models.DateTimeField(auto_now=True)
    data=models.JSONField()
    class Meta:
        constraints=[models.UniqueConstraint(fields=['kind','start','end'],name='unique_summary_period')]

class WhatsAppConfig(models.Model):
    error_margin_percent=models.DecimalField("Margem de erro (%)",max_digits=5,decimal_places=2,default=Decimal("0.00"),validators=[MinValueValidator(0),MaxValueValidator(100)],help_text="Desconto sobre a soma total de entradas enviada pelo WhatsApp. De 0 a 100%, com até duas casas decimais.")
    chat_ids=models.JSONField(default=list,blank=True)
    send_times=models.JSONField(default=list,blank=True)
    enabled=models.BooleanField(default=False)
    chat_id=models.CharField(max_length=100,blank=True)
    recipient_label=models.CharField(max_length=150,blank=True)
    metric=models.CharField(max_length=20,default='entries',choices=[('entries','Entradas'),('passages','Entradas + saídas')])
    send_at=models.TimeField(default='22:10')
class WhatsAppDelivery(models.Model):
    adjustment=models.JSONField(null=True,blank=True)
    scheduled_time=models.TimeField(default='22:10')
    day=models.DateField()
    chat_id=models.CharField(max_length=100)
    text=models.TextField()
    status=models.CharField(max_length=30)
    detail=models.CharField(max_length=250,blank=True)
    gateway_id=models.CharField(max_length=150,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['day','scheduled_time','chat_id'],name='unique_whatsapp_day_time_recipient')]

class WhatsAppFinalReplay(models.Model):
    manual_chat_id=models.CharField(max_length=100,blank=True)
    request_id=models.UUIDField(unique=True)
    requested_by=models.CharField(max_length=150)
    created_at=models.DateTimeField(default=timezone.now)
    snapshot=models.JSONField()
    text=models.TextField()

class WhatsAppFinalReplayRecipient(models.Model):
    replay=models.ForeignKey(WhatsAppFinalReplay,on_delete=models.CASCADE,related_name='deliveries')
    chat_id=models.CharField(max_length=100)
    status=models.CharField(max_length=20,default='pending')
    attempted_at=models.DateTimeField(null=True,blank=True)
    completed_at=models.DateTimeField(null=True,blank=True)
    gateway_id=models.CharField(max_length=150,blank=True)
    detail=models.CharField(max_length=250,blank=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['replay','chat_id'],name='unique_final_replay_recipient')]

class NativeWindow(models.Model):
    camera=models.ForeignKey(Camera,on_delete=models.PROTECT)
    start_time=models.BigIntegerField()
    end_time=models.BigIntegerField()
    version_time=models.BigIntegerField()
    payload=models.JSONField()
    reading=models.OneToOneField(Reading,on_delete=models.PROTECT)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['camera','end_time'],name='unique_native_window')]

class PullCursor(models.Model):
    last_event=models.JSONField(null=True,blank=True)
    index_mode=models.CharField(max_length=10,default="offset")
    camera=models.OneToOneField(Camera,on_delete=models.CASCADE)
    offset=models.BigIntegerField(default=0)
    last_id=models.BigIntegerField(null=True,blank=True)
    initialized=models.BooleanField(default=False)
    last_success=models.DateTimeField(null=True,blank=True)
    last_error=models.CharField(max_length=250,blank=True)

class HistoryImport(models.Model):
    automatic=models.BooleanField(default=False)
    recovery_mode=models.CharField(max_length=10,default='full')
    checkpoint=models.JSONField(default=dict,blank=True)
    end_anchor=models.JSONField(default=dict,blank=True)
    fallback_reason=models.CharField(max_length=250,blank=True)
    rate_at=models.DateTimeField(null=True,blank=True)
    rate_offset=models.BigIntegerField(default=0)
    rate_per_second=models.FloatField(null=True,blank=True)

    snapshot_at=models.DateTimeField(null=True,blank=True)
    first_offset=models.BigIntegerField(null=True,blank=True)
    target_offset=models.BigIntegerField(null=True,blank=True)
    camera=models.ForeignKey(Camera,on_delete=models.PROTECT)
    start=models.DateField()
    end=models.DateField()
    status=models.CharField(max_length=20,default='pending')
    offset=models.BigIntegerField(default=0)
    index_mode=models.CharField(max_length=10,default='id')
    initialized=models.BooleanField(default=False)
    scanned=models.BigIntegerField(default=0)
    imported=models.BigIntegerField(default=0)
    last_timestamp=models.DateTimeField(null=True,blank=True)
    earliest_available=models.DateTimeField(null=True,blank=True)
    error=models.CharField(max_length=250,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    updated_at=models.DateTimeField(auto_now=True)
    @property
    def eta_seconds(self):
        if self.status!='running' or not self.rate_per_second or self.rate_per_second<=0 or self.target_offset is None:return None
        if (timezone.now()-self.updated_at).total_seconds()>60:return None
        return max(0,round((self.target_offset-self.offset)/self.rate_per_second))
    @property
    def recovery_label(self):return 'Trecho com validação de âncoras' if self.recovery_mode=='tail' else 'Varredura completa'
    @property
    def progress(self):
        if self.status=='completed':return 100
        if self.first_offset is None or self.target_offset is None:return None
        span=self.target_offset-self.first_offset
        if span<=0:return 0
        return round(max(0,min(99.9,100*(self.offset-self.first_offset)/span)),1)

class ImportCleanup(models.Model):
    created_at=models.DateTimeField(auto_now_add=True)
    actor=models.CharField(max_length=150)
    restored_at=models.DateTimeField(null=True,blank=True)
    affected_days=models.JSONField(default=list)
    data=models.JSONField(default=dict)

class PublicLink(models.Model):
    access_count=models.PositiveBigIntegerField(default=0)
    last_access_at=models.DateTimeField(null=True,blank=True)
    access_tracking_since=models.DateTimeField(default=timezone.now)
    label=models.CharField(max_length=100)
    digest=models.CharField(max_length=64,unique=True)
    camera=models.ForeignKey(Camera,null=True,blank=True,on_delete=models.PROTECT)
    start=models.DateField()
    end=models.DateField()
    expires_at=models.DateTimeField()
    revoked_at=models.DateTimeField(null=True,blank=True)
    created_at=models.DateTimeField(auto_now_add=True)
    actor=models.CharField(max_length=150)

class AccessMap(models.Model):
    positions=models.JSONField(default=dict)
    image=models.BinaryField(null=True,blank=True)
    image_type=models.CharField(max_length=30,blank=True)
    updated_at=models.DateTimeField(auto_now=True)

class CollectionGap(models.Model):
    checkpoint=models.JSONField(default=dict,blank=True)
    camera=models.ForeignKey(Camera,on_delete=models.PROTECT)
    started_at=models.DateTimeField()
    ended_at=models.DateTimeField(null=True,blank=True)
    state=models.CharField(max_length=20,default='open')
    job=models.ForeignKey(HistoryImport,null=True,blank=True,on_delete=models.SET_NULL)
    attempts=models.PositiveSmallIntegerField(default=0)
    next_retry=models.DateTimeField(default=timezone.now)
    detail=models.CharField(max_length=250,blank=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['camera'],condition=models.Q(state='open'),name='one_open_collection_gap')]

    @property
    def state_label(self):
        return {'open':'Sem comunicação','waiting':'Aguardando fila','queued':'Reexame em andamento','recovered':'Reexame concluído','review':'Revisão manual'}.get(self.state,self.state)

class ReportRevision(models.Model):
    day=models.DateField(db_index=True)
    at=models.DateTimeField(auto_now_add=True)
    before=models.JSONField()
    after=models.JSONField()
    reason=models.CharField(max_length=150)

class BackupRun(models.Model):
    created_at=models.DateTimeField(default=timezone.now)
    finished_at=models.DateTimeField(null=True,blank=True)
    status=models.CharField(max_length=20,default='pending')
    actor=models.CharField(max_length=150,default='system')
    filename=models.CharField(max_length=120,blank=True)
    size_bytes=models.BigIntegerField(default=0)
    checksum=models.CharField(max_length=64,blank=True)
    verified_at=models.DateTimeField(null=True,blank=True)
    manifest=models.JSONField(default=dict)
    error=models.CharField(max_length=250,blank=True)

    @property
    def status_label(self):
        return {'pending':'Aguardando execução','running':'Em execução','verified':'Restaurado e conferido','failed':'Não concluído','retained_log':'Cópia expirada; registro mantido'}.get(self.status,self.status)

class NotificationConfig(models.Model):
    last_digest_at=models.DateTimeField(null=True,blank=True)
    digest_minutes=models.PositiveSmallIntegerField(default=30)
    enabled=models.BooleanField(default=False)
    recipient=models.CharField(max_length=15,blank=True)
    activated_at=models.DateTimeField(null=True,blank=True)

class ServicePulse(models.Model):
    name=models.CharField(max_length=40,unique=True)
    checked_at=models.DateTimeField(default=timezone.now)

class SystemNotice(models.Model):
    recovery_status=models.CharField(max_length=20,blank=True)
    recovery_notified_at=models.DateTimeField(null=True,blank=True)
    key=models.CharField(max_length=180,unique=True)
    title=models.CharField(max_length=150)
    reason=models.CharField(max_length=700)
    first_seen=models.DateTimeField(default=timezone.now)
    last_seen=models.DateTimeField(default=timezone.now)
    resolved_at=models.DateTimeField(null=True,blank=True)
    status=models.CharField(max_length=20,default='pending')
    attempted_at=models.DateTimeField(null=True,blank=True)
    next_attempt=models.DateTimeField(default=timezone.now)
    accepted_at=models.DateTimeField(null=True,blank=True)
    attempts=models.PositiveIntegerField(default=0)
    recipient=models.CharField(max_length=30,blank=True)
    text=models.TextField(blank=True)
    delivery_detail=models.CharField(max_length=250,blank=True)

class CommunicationCheck(models.Model):
    ip=models.GenericIPAddressField(unique=True)
    started_at=models.DateTimeField(default=timezone.now)
    finished_at=models.DateTimeField(null=True,blank=True)
    result=models.JSONField(default=dict)

class NoticeBatch(models.Model):
    created_at=models.DateTimeField(default=timezone.now)
    accepted_at=models.DateTimeField(null=True,blank=True)
    phase=models.CharField(max_length=15)
    references=models.JSONField(default=list)
    recipient=models.CharField(max_length=30)
    text=models.TextField()
    status=models.CharField(max_length=20,default='sending')
    detail=models.CharField(max_length=250,blank=True)

class PreflightCheck(models.Model):
    day=models.DateField()
    scheduled_time=models.TimeField()
    checked_at=models.DateTimeField(default=timezone.now)
    status=models.CharField(max_length=20,default='checking')
    reason=models.CharField(max_length=300,blank=True)
    original_entries=models.BigIntegerField(null=True,blank=True)
    class Meta:
        constraints=[models.UniqueConstraint(fields=['day','scheduled_time'],name='unique_preflight_slot')]

class MonitorSnapshot(models.Model):
    checked_at=models.DateTimeField(default=timezone.now)
    healthy=models.BooleanField(default=False)

class LoginThrottle(models.Model):
    """Senhas incorretas recentes. A chave é um resumo, sem usuário nem endereço em claro."""
    key=models.CharField(max_length=80,unique=True)
    failures=models.PositiveIntegerField(default=0)
    started_at=models.DateTimeField()
    blocked_until=models.DateTimeField(null=True,blank=True)
