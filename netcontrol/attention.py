"""Avisos que não são queda: toner, papel, disco cheio e serviço parado."""
from .incidents import close_incident, notify, open_incident

LOW_SUPPLY = 10
FULL_DISK = 90
PRINTER_LABELS = {'low_paper': 'pouco papel', 'no_paper': 'sem papel', 'low_toner': 'toner baixo', 'no_toner': 'sem toner', 'door_open': 'tampa aberta',
                  'jammed': 'papel atolado', 'offline': 'fora de linha', 'service': 'pede manutenção', 'tray_missing': 'bandeja ausente',
                  'output_missing': 'bandeja de saída ausente', 'supply_missing': 'suprimento ausente', 'output_near_full': 'saída quase cheia',
                  'output_full': 'saída cheia', 'input_tray_empty': 'bandeja vazia', 'overdue_maintenance': 'manutenção vencida'}
# One empty tray of several is routine; these stop the printer.
PRINTER_ALERTS = ('no_paper', 'no_toner', 'door_open', 'jammed', 'service', 'supply_missing', 'output_full')


def issues(asset, now=None):
    found, printer = [], asset.snapshot.get('printer') or {}
    found += [PRINTER_LABELS[e] for e in printer.get('errors', []) if e in PRINTER_ALERTS]
    found += [f'{s["name"]} em {s["percent"]:.0f}%' for s in printer.get('supplies', []) if s['percent'] is not None and s['percent'] <= LOW_SUPPLY]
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
