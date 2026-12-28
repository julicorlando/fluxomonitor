from django import template

from netcontrol.reports import duration, rate

register = template.Library()
register.filter('bitrate', rate)


@register.filter
def elapsed(seconds):
    return '—' if seconds in (None, '') else duration(seconds)


@register.filter
def dash(value):
    return '—' if value in (None, '') else value


@register.filter
def thousands(value):
    return '—' if value is None else f'{value:,}'.replace(',', '.')


@register.filter
def short_port(name):
    """“port 12: Gigabit Copper” ocupa duas linhas na tabela; o número basta."""
    return str(name or '').split(':')[0]
