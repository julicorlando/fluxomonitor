"""Bloqueio temporário de tentativas de senha, em /login/ e /admin/.

O limite por endereço e usuário barra quem insiste; o limite por usuário barra o
ataque distribuído e não vale para a rede interna, para que ninguém de fora
consiga impedir a equipe de entrar.
"""
import hashlib
import ipaddress
from datetime import timedelta

from django.contrib.auth.forms import AuthenticationForm
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone

from .models import AuditLog, LoginThrottle

WINDOW = timedelta(minutes=15)
BLOCK = timedelta(minutes=15)
LIMITS = {'pair': 5, 'address': 20, 'user': 50}
MESSAGE = 'Muitas tentativas com senha incorreta. Aguarde 15 minutos e tente novamente.'


def client(request):
    """(endereço, veio da internet). A Cloudflare define CF-Connecting-IP e descarta o que o visitante enviar."""
    outside = request.META.get('HTTP_CF_CONNECTING_IP')
    raw = outside or (request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[-1] or request.META.get('REMOTE_ADDR', ''))
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        return 'desconhecido', True
    # One subscriber usually owns the whole /64.
    text = str(ipaddress.ip_network((address, 64), strict=False)) if address.version == 6 else str(address)
    return text, bool(outside) or not address.is_private


def keys(request, username):
    address, external = client(request)
    name = (username or '').strip().lower()[:150]
    parts = {'pair': f'{address}|{name}', 'address': address}
    if external:
        parts['user'] = name
    # Hashed: people sometimes type the password in the user field.
    return {kind: kind + ':' + hashlib.sha256(value.encode()).hexdigest() for kind, value in parts.items()}


def blocked(request, username):
    return request is not None and LoginThrottle.objects.filter(key__in=keys(request, username).values(), blocked_until__gt=timezone.now()).exists()


class LoginGuard:
    """Primeiro backend: interrompe a autenticação antes de conferir a senha.

    Sem get_user, para que nenhuma sessão fique vinculada a ele.
    """
    def authenticate(self, request, username=None, password=None, **kwargs):
        if blocked(request, username):
            raise PermissionDenied


@receiver(user_login_failed)
def failed(sender, credentials, request=None, **kwargs):
    username = credentials.get('username') or ''
    if request is None or blocked(request, username):
        return
    now = timezone.now()
    LoginThrottle.objects.filter(started_at__lt=now - timedelta(days=1)).delete()
    for kind, key in keys(request, username).items():
        with transaction.atomic():
            LoginThrottle.objects.get_or_create(key=key, defaults={'started_at': now})
            row = LoginThrottle.objects.select_for_update().get(key=key)
            if row.started_at < now - WINDOW:
                row.failures, row.started_at, row.blocked_until = 0, now, None
            row.failures += 1
            if row.failures >= LIMITS[kind]:
                row.failures, row.started_at, row.blocked_until = 0, now, now + BLOCK
                AuditLog.objects.create(actor='anônimo', action='login_blocked', object_type='Login', object_id=client(request)[0][:80], changes={'limite': kind, 'minutos': 15})
            row.save()


@receiver(user_logged_in)
def succeeded(sender, request, user, **kwargs):
    if request is not None:
        LoginThrottle.objects.filter(key=keys(request, user.get_username())['pair']).delete()


class GuardedMixin:
    def clean(self):
        if blocked(self.request, self.data.get('username')):
            raise ValidationError(MESSAGE, code='blocked')
        try:
            return super().clean()
        except ValidationError:
            if blocked(self.request, self.data.get('username')):
                raise ValidationError(MESSAGE, code='blocked') from None
            raise


class GuardedLoginForm(GuardedMixin, AuthenticationForm):
    pass


class GuardedAdminForm(GuardedMixin, AdminAuthenticationForm):
    pass
