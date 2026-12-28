"""Cifragem das credenciais de equipamentos com chave derivada de SECRET_KEY.

A chave é derivada por HKDF com contexto próprio, portanto não é a mesma usada
pelo Django em sessões ou assinaturas. Trocar SECRET_KEY torna as credenciais
ilegíveis: elas precisam ser digitadas novamente no cadastro do equipamento.
"""
import base64
import json

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings

CONTEXT = b'gesti.netcontrol.credentials.v1'


class CredentialError(Exception):
    """Credencial ilegível. A mensagem nunca inclui o conteúdo."""


def _fernet():
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CONTEXT).derive(settings.SECRET_KEY.encode())
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(values):
    values = {name: value for name, value in values.items() if value}
    return _fernet().encrypt(json.dumps(values).encode()).decode() if values else ''


def decrypt(ciphertext):
    if not ciphertext:
        return {}
    try:
        return json.loads(_fernet().decrypt(ciphertext.encode()))
    except (InvalidToken, ValueError):
        # "from None": the original exception must not reach logs with context.
        raise CredentialError('Credencial ilegível. Cadastre-a novamente no equipamento.') from None
