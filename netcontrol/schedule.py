"""Horário de funcionamento: fora dele, equipamento desligado não é indisponibilidade.

Sem horário cadastrado, o equipamento é cobrado 24 horas. Com horário, só o tempo
dentro dele entra nas contas (funcionando ou parado), sempre no fuso de Brasília.
"""
from datetime import datetime, timedelta

from flow.services import ZONE

FIELDS = ('work_open', 'work_close', 'sunday_open', 'sunday_close')


def windows(asset, begin, finish):
    """Trechos entre `begin` e `finish` em que o equipamento deve estar ligado."""
    if begin >= finish:
        return
    if not asset.has_schedule:
        yield begin, finish
        return
    day, last = begin.astimezone(ZONE).date(), finish.astimezone(ZONE).date()
    while day <= last:
        opens, closes = (asset.sunday_open, asset.sunday_close) if day.weekday() == 6 else (asset.work_open, asset.work_close)
        if opens and closes:
            start, end = max(begin, datetime.combine(day, opens, ZONE)), min(finish, datetime.combine(day, closes, ZONE))
            if start < end:
                yield start, end
        day += timedelta(days=1)


def seconds(asset, begin, finish):
    return sum((end - start).total_seconds() for start, end in windows(asset, begin, finish))


def is_open(asset, at):
    return any(windows(asset, at, at + timedelta(microseconds=1)))


def closing(asset, at):
    """Fim do expediente que contém `at`; o próprio `at` quando já estava fechado."""
    return next((end for start, end in windows(asset, at, at + timedelta(days=1)) if start == at), at)


def relevant(incidents, now):
    """Tira da lista as quedas ocorridas inteiramente fora do horário."""
    return [i for i in incidents if i.kind != 'offline' or not i.asset.has_schedule or seconds(i.asset, i.opened_at, max(i.resolved_at or now, i.opened_at + timedelta(seconds=1)))]
