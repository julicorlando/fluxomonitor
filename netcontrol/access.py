"""Quem pode ver e alterar cada equipamento.

administrador (is_superuser): todas as empresas, inclusive itens sem empresa.
operador (is_staff): vê e altera as empresas concedidas em AgentGrant.
consulta: somente vê as empresas concedidas em AgentGrant.
"""
from helpdesk.models import AgentGrant, Company

from .models import NetworkAsset


def companies(user):
    if not user.is_authenticated or not user.is_active:
        return Company.objects.none()
    if user.is_superuser:
        return Company.objects.all()
    return Company.objects.filter(pk__in=AgentGrant.objects.filter(user=user).values('company_id'))


def visible_assets(user):
    assets = NetworkAsset.objects.select_related('company', 'site')
    if user.is_active and user.is_superuser:
        return assets
    return assets.filter(company__in=companies(user))


def can_edit(user):
    return user.is_active and user.is_staff
