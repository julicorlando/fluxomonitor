"""Impressoras: textos, incidentes e páginas impressas a partir da última coleta SNMP."""
from datetime import timedelta

from django.utils import timezone

from flow.services import ZONE

from .incidents import close_incident, notify, open_incident

STATES = {'idle': 'Pronta', 'printing': 'Imprimindo', 'warmup': 'Aquecendo', 'unknown': 'Não informado'}
ERRORS = {'low_paper': 'Pouco papel', 'no_paper': 'Sem papel', 'low_toner': 'Toner baixo', 'no_toner': 'Sem toner',
          'door_open': 'Porta aberta', 'jammed': 'Papel atolado', 'offline': 'Fora de linha', 'service': 'Precisa de assistência',
          'no_input_tray': 'Bandeja de entrada ausente', 'no_output_tray': 'Bandeja de saída ausente',
          'no_supply': 'Suprimento ausente', 'output_near_full': 'Saída quase cheia', 'output_full': 'Saída cheia',
          'input_empty': 'Bandeja vazia', 'maintenance': 'Manutenção preventiva vencida'}
# One empty tray does not stop a printer that has another one with paper.
BLOCKING = ('no_paper', 'no_toner', 'door_open', 'jammed', 'offline', 'service', 'no_supply', 'output_full')
LOW_PERCENT = 10
# Refilling paper or clearing a jam takes minutes; only what persists becomes a message.
PATIENCE = timedelta(minutes=5)


def is_low(item):
    return item['status'] == 'empty' or (item['percent'] is not None and item['percent'] <= LOW_PERCENT)


TONES = {'cyan': ('cyan', 'ciano'), 'magenta': ('magenta',), 'yellow': ('yellow', 'amarelo'), 'black': ('black', 'preto')}


def tone(item):
    """Cor do suprimento, informada pela impressora ou presente no nome."""
    for text in (item.get('color', ''), item['name']):
        found = [key for key, words in TONES.items() if any(word in text.lower() for word in words)]
        if len(found) == 1:
            return found[0]
    return ''


def level_text(item):
    if item['percent'] is not None:
        return f'{item["percent"]:.0f}%'
    return {'some': 'Disponível, sem medida', 'empty': '0%'}.get(item['status'], 'Não informado')


def describe(data):
    def rows(key):
        # "Vazio" suits a tray; a waste container at 0% is the opposite of empty.
        return [{**item, 'text': 'Vazio' if key == 'trays' and item['status'] == 'empty' else level_text(item), 'low': is_low(item)}
                for item in data[key]]
    return {**data, 'state_label': STATES[data['state']], 'supplies': [{**item, 'tone': tone(item)} for item in rows('supplies')], 'trays': rows('trays'),
            'problems': [{'label': ERRORS[e], 'blocking': e in BLOCKING} for e in data['errors']]}


def update_incidents(asset, data, at, now):
    place = f'{asset.name} ({asset.ip})'
    low = [f'{s["name"]} {level_text(s).lower()}' for s in data['supplies'] if is_low(s)]
    if not low:
        low = [ERRORS[e] for e in ('low_toner',) if e in data['errors']]
    blocking = [ERRORS[e] for e in BLOCKING if e in data['errors']]
    for kind, found in (('supply', low), ('printer', blocking)):
        if not found:
            close_incident(asset, kind, at)
            continue
        reason = f'{place}: {", ".join(found)}.'[:250]
        incident = open_incident(asset, kind, at, reason)
        if incident.detail != reason:
            incident.detail = reason
            incident.save(update_fields=['detail'])
        if at - incident.opened_at >= PATIENCE:
            notify(asset, kind, at, now, reason)


def usage(asset, now=None):
    """Páginas de hoje e dos últimos 30 dias, pela diferença do contador entre coletas."""
    now = now or timezone.now()
    samples = asset.samples.filter(data__printer__pages__gte=0)
    last = samples.order_by('-collected_at').first()
    if not last:
        return None
    total, result = last.data['printer']['pages'], {}
    midnight = now.astimezone(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    for name, start in (('today', midnight), ('month', now - timedelta(days=30))):
        # The last reading before the period is the exact starting point, when there is one.
        first = (samples.filter(collected_at__lt=start).order_by('-collected_at').first()
                 or samples.order_by('collected_at').first())
        difference = total - first.data['printer']['pages']
        # A smaller counter means a replaced board or printer.
        result[name] = {'pages': difference if difference >= 0 else None, 'since': first.collected_at}
    return result
