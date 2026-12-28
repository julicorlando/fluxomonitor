"""Credenciais usadas pela coleta do servidor."""
import os
import re

# The collector container also holds SECRET_KEY and the database URL.
# Only variables with these prefixes may be sent to a device as a credential.
CREDENTIAL_ENV = re.compile(r'(?:NETCONTROL|CRED)_[A-Z0-9_]{1,80}')


def credentials_for(asset):
    """Credencial cifrada no banco ou, em cadastros antigos, variável do servidor."""
    if asset.secret_ciphertext:
        return asset.get_credentials()
    names = asset.SECRET_FIELDS.get(asset.protocol, ())
    if len(names) != 1:
        return {}
    if not asset.credential_env:
        raise ValueError('Credencial de leitura não cadastrada.')
    if not CREDENTIAL_ENV.fullmatch(asset.credential_env):
        raise ValueError('Variável de ambiente não permitida: use os prefixos NETCONTROL_ ou CRED_.')
    value = os.getenv(asset.credential_env)
    if not value:
        raise ValueError('Variável de ambiente da credencial não disponível no coletor.')
    return {names[0]: value}
