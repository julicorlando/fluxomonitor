"""Auditoria do inventário de rede no mesmo AuditLog usado pelo GesTi."""
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from flow.audit import actor
from flow.models import AuditLog

from .models import NetworkAsset

# Telemetry changes on every poll and is not an administrative change.
VOLATILE = {'last_status', 'last_checked', 'last_error', 'snapshot', 'failure_streak', 'quality_streak', 'attention_streak', 'host', 'host_at',
            'secret_updated_at'}


def record(action, obj, changes, who=None):
    AuditLog.objects.create(actor=str(who or actor.get())[:150], action=action[:60], object_type=type(obj).__name__[:80],
                            object_id=str(obj.pk)[:80], changes=changes)


def values(asset):
    return {f.attname: str(getattr(asset, f.attname)) for f in asset._meta.concrete_fields
            if f.name not in VOLATILE and f.name != 'secret_ciphertext'}


@receiver(pre_save, sender=NetworkAsset)
def before(sender, instance, update_fields=None, **kwargs):
    instance._audit_skip = update_fields is not None and set(update_fields) <= VOLATILE
    if instance._audit_skip:
        return
    old = sender.objects.filter(pk=instance.pk).first() if instance.pk else None
    instance._audit_previous = values(old) if old else {}
    instance._audit_secret = old.secret_ciphertext if old else ''


@receiver(post_save, sender=NetworkAsset)
def after(sender, instance, created, **kwargs):
    if instance._audit_skip:
        return
    old = instance._audit_previous
    changes = {k: {'before': old.get(k), 'after': v} for k, v in values(instance).items() if old.get(k) != v}
    if instance._audit_secret != instance.secret_ciphertext:
        changes['credencial'] = 'alterada (conteúdo não registrado)' if instance.secret_ciphertext else 'removida'
    if changes:
        record('create' if created else 'update', instance, changes)


@receiver(post_delete, sender=NetworkAsset)
def deleted(sender, instance, **kwargs):
    record('delete', instance, {'name': instance.name})
