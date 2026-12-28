"""Avisos que não são queda: disco cheio e serviço parado."""
from .incidents import close_incident, notify, open_incident

FULL_DISK = 90


def issues(asset, now=None):
    found = []
    found += [f'porta {s["port"]} sem resposta' for s in asset.snapshot.get('services') or [] if not s['ok']]
    found += [f'disco {d["name"]} com {d["percent"]:.0f}% de uso' for d in asset.host_data(now).get('disks', []) if d['percent'] >= FULL_DISK]
    return found


def review(asset, at, now):
    """Abre após duas leituras seguidas; o chamador grava `attention_streak`."""
    found = issues(asset, now)
    if not found:
        asset.attention_streak = 0
        close_incident(asset, 'attention', at)
        return
    asset.attention_streak += 1
    if asset.attention_streak >= 2:
        detail = f'{asset.name}: {"; ".join(found)}.'[:250]
        item = open_incident(asset, 'attention', at, detail)
        if item.detail != detail:
            item.detail = detail
            item.save(update_fields=['detail'])
        notify(asset, 'attention', at, now, detail)
