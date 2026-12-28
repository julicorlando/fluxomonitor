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
