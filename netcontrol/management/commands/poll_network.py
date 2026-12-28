from django.core.management.base import BaseCommand

from netcontrol.collector import CentralCollector, run_forever
from netcontrol.management.commands.monitor_network import check_silence, prune
from netcontrol.models import NetworkAsset


def maintenance():
    check_silence()
    prune()


class Command(BaseCommand):
    help = 'Consulta, em modo somente leitura, os equipamentos de rede coletados pelo servidor.'

    def add_arguments(self, parser):
        parser.add_argument('--asset', type=int)
        parser.add_argument('--loop', action='store_true', help='Executa continuamente, no intervalo de cada equipamento.')

    def handle(self, *args, **options):
        if options.get('loop'):
            run_forever(self.stdout.write, maintenance)
        assets = NetworkAsset.objects.filter(enabled=True, collection_mode='central', ip__isnull=False).exclude(protocol='none')
        if options.get('asset'):
            assets = assets.filter(pk=options['asset'])
        assets = list(assets)
        results = CentralCollector().collect(assets)
        for asset in assets:
            self.stdout.write(f'{asset.name}: {results.get(asset.pk, "coleta interrompida")}')
