"""Relatório geral do inventário de TI em Excel (.xlsx).

Uma aba de resumo, uma aba com uma linha por ativo e todos os seus dados
(cadastro, responsável, garantia, ficha técnica, chamados, manutenções,
inventários, movimentações, baixa e anexos) e uma aba para cada histórico.

O construtor não consulta o banco: recebe os ativos já com as relações
carregadas (ver ``prefetch_for_report``) para não fazer uma consulta por ativo.
"""
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# Cores do manual do Shopping Carpina (domínio do helpdesk).
PRIMARY = '007879'
DARK = '141F39'
TINT = 'E3F1EF'
ALERT = 'FCE4D6'

OPEN_TICKETS = {'open', 'working', 'waiting'}
DATE_FMT = 'DD/MM/YYYY'
DATETIME_FMT = 'DD/MM/YYYY HH:MM'
MONEY_FMT = '"R$" #,##0.00'


def prefetch_for_report(queryset):
    return queryset.select_related('company', 'contact', 'disposal').prefetch_related(
        'tickets', 'maintenance', 'checks', 'attachments',
        'movements__old_company', 'movements__new_company', 'movements__old_contact', 'movements__new_contact')


def _naive(value):
    """openpyxl não aceita datetime com fuso; converte para o horário local."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        from django.utils import timezone
        return timezone.localtime(value).replace(tzinfo=None)
    return value


def _flat(value):
    if isinstance(value, (dict, list)):
        import json
        return json.dumps(value, ensure_ascii=False)
    return value


def _disposal(asset):
    try:
        return asset.disposal
    except Exception:  # RelatedObjectDoesNotExist
        return None


def _display(obj, field):
    getter = getattr(obj, f'get_{field}_display', None)
    return getter() if getter else getattr(obj, field, '')


class Analysis:
    """Dados calculados uma vez e usados pelo Excel e pelo PDF."""

    def __init__(self, assets, today):
        self.today = today
        self.assets = list(assets)
        self.spec_keys = []
        self.records = []
        self.stats = defaultdict(Counter)
        self.totals = Counter()
        self.value_total = Decimal('0')
        self.maintenance_total = Decimal('0')
        self.alerts = []
        for a in self.assets:
            if isinstance(a.tech_specs, dict):
                for k in a.tech_specs:
                    if str(k) not in self.spec_keys:
                        self.spec_keys.append(str(k))
        for a in self.assets:
            self.records.append(self._record(a))

    def _record(self, a):
        today = self.today
        tickets = sorted(a.tickets.all(), key=lambda t: t.created_at)
        maint = sorted(a.maintenance.all(), key=lambda m: (m.date, m.pk))
        checks = sorted(a.checks.all(), key=lambda c: c.checked_at)
        moves = sorted(a.movements.all(), key=lambda m: m.created_at)
        attachments = sorted(a.attachments.all(), key=lambda f: f.created_at)
        files = Counter(f.kind for f in attachments)
        disposal = _disposal(a)
        maint_cost = sum((m.cost or Decimal('0')) for m in maint)
        last_maint = maint[-1] if maint else None
        next_date = last_maint.next_date if last_maint else None
        overdue = bool(next_date and next_date < today and a.state != 'retired')
        if a.warranty_expires_at is None:
            warranty = 'Não informada'
        elif a.warranty_expires_at < today:
            warranty = 'Vencida'
        elif (a.warranty_expires_at - today).days <= 90:
            warranty = 'Vence em até 90 dias'
        else:
            warranty = 'Vigente'
        rec = dict(
            asset=a, tickets=tickets, maint=maint, checks=checks, moves=moves, attachments=attachments,
            files=files, disposal=disposal, maint_cost=maint_cost, last_maint=last_maint, next_date=next_date,
            overdue=overdue, warranty=warranty,
            age=round((today - a.acquisition_date).days / 365.25, 1) if a.acquisition_date else None,
            open_count=sum(1 for t in tickets if t.status in OPEN_TICKETS),
            last_check=checks[-1] if checks else None, last_move=moves[-1] if moves else None,
            specs=a.tech_specs if isinstance(a.tech_specs, dict) else {},
            kind=_display(a, 'kind'), state=_display(a, 'state'),
        )
        contact = a.contact
        self.totals['ativos'] += 1
        self.stats['Empresa'][a.company.code] += 1
        self.stats['Situação'][rec['state']] += 1
        self.stats['Tipo'][rec['kind']] += 1
        self.stats['Garantia'][warranty] += 1
        self.value_total += a.purchase_value or Decimal('0')
        self.maintenance_total += maint_cost
        self.totals['sem_colaborador'] += 0 if contact else 1
        self.totals['sem_termo'] += 0 if (files.get('signed_term') or not contact) else 1
        self.totals['chamados_abertos'] += rec['open_count']
        self.totals['manut_vencida'] += overdue
        self.totals['sem_inventario'] += 0 if checks else 1
        if overdue:
            self.alerts.append((a.tag, a.name, f'Manutenção prevista para {next_date:%d/%m/%Y} vencida'))
        if warranty == 'Vence em até 90 dias':
            self.alerts.append((a.tag, a.name, f'Garantia vence em {a.warranty_expires_at:%d/%m/%Y}'))
        if rec['open_count']:
            self.alerts.append((a.tag, a.name, f"{rec['open_count']} chamado(s) em aberto"))
        if contact and not files.get('signed_term') and a.state == 'active':
            self.alerts.append((a.tag, a.name, f'Em uso por {contact.name} sem termo assinado anexado'))
        return rec

    def kpis(self):
        t = self.totals
        return [
            ('Ativos no relatório', t['ativos'], None),
            ('Valor total de aquisição', self.value_total, MONEY_FMT),
            ('Custo total de manutenção', self.maintenance_total, MONEY_FMT),
            ('Sem colaborador vinculado', t['sem_colaborador'], None),
            ('Com colaborador e sem termo assinado', t['sem_termo'], None),
            ('Chamados em aberto', t['chamados_abertos'], None),
            ('Manutenções vencidas', t['manut_vencida'], None),
            ('Nunca inventariados', t['sem_inventario'], None),
        ]


def build_asset_report(assets, *, today=None, generated_at=None, generated_by='', filter_label='Todos os ativos'):
    today = today or date.today()
    generated_at = generated_at or datetime.now()
    an = Analysis(assets, today)
    assets, spec_keys, alerts = an.assets, an.spec_keys, an.alerts

    wb = Workbook()
    summary = wb.active
    summary.title = 'Resumo'

    # ---------- Ativos ----------
    ws = wb.create_sheet('Ativos')
    headers = [
        'Empresa', 'Razão / nome da empresa', 'Patrimônio', 'Equipamento', 'Tipo', 'Situação',
        'Colaborador', 'Telefone', 'E-mail', 'Local / departamento', 'Nº de série', 'NF', 'CÓD PROD',
        'Data de aquisição', 'Idade (anos)', 'Valor de aquisição', 'Fim da garantia', 'Garantia',
        'Observações', 'Cadastrado em',
        'Chamados (total)', 'Chamados em aberto', 'Último chamado', 'Data do último chamado',
        'Manutenções (qtde)', 'Custo de manutenção', 'Última manutenção', 'Próxima manutenção', 'Manutenção vencida',
        'Último inventário', 'Encontrado no inventário', 'Local no inventário', 'Inventariado por',
        'Movimentações (qtde)', 'Última movimentação', 'Data da última movimentação',
        'Data da baixa', 'Motivo da baixa', 'Dados apagados', 'Baixa aprovada por',
        'Fotos', 'Termos assinados', 'Documentos', 'Tem termo assinado',
    ] + [f'Ficha: {k}' for k in spec_keys]
    ws.append(headers)

    for r in an.records:
        a = r['asset']
        tickets, maint, files, disposal = r['tickets'], r['maint'], r['files'], r['disposal']
        last_maint, last_check, last_move, contact = r['last_maint'], r['last_check'], r['last_move'], a.contact
        row = [
            a.company.code, a.company.name, a.tag, a.name, r['kind'], r['state'],
            contact.name if contact else '', contact.phone if contact else '', contact.email if contact else '',
            a.location, a.serial, a.invoice_number, a.product_code,
            a.acquisition_date, r['age'], a.purchase_value, a.warranty_expires_at, r['warranty'],
            a.notes, _naive(a.created_at),
            len(tickets), r['open_count'], tickets[-1].code if tickets else '', _naive(tickets[-1].created_at) if tickets else None,
            len(maint), r['maint_cost'] if maint else None, last_maint.date if last_maint else None, r['next_date'],
            'Sim' if r['overdue'] else ('Não' if r['next_date'] else ''),
            _naive(last_check.checked_at) if last_check else None,
            ('Sim' if last_check.found else 'Não') if last_check else '',
            last_check.location if last_check else '', last_check.checked_by if last_check else '',
            len(r['moves']), _display(last_move, 'action') if last_move else '', _naive(last_move.created_at) if last_move else None,
            disposal.disposed_on if disposal else None, disposal.reason if disposal else '',
            ('Sim' if disposal.data_sanitized else 'Não') if disposal else '', disposal.approved_by if disposal else '',
            files.get('photo', 0), files.get('signed_term', 0), files.get('document', 0),
            'Sim' if files.get('signed_term') else 'Não',
        ] + [_flat(r['specs'].get(k, '')) for k in spec_keys]
        ws.append(row)
        if r['overdue']:
            ws.cell(ws.max_row, headers.index('Manutenção vencida') + 1).fill = PatternFill('solid', fgColor=ALERT)

    formats = {
        'Data de aquisição': DATE_FMT, 'Fim da garantia': DATE_FMT, 'Última manutenção': DATE_FMT,
        'Próxima manutenção': DATE_FMT, 'Data da baixa': DATE_FMT, 'Cadastrado em': DATETIME_FMT,
        'Data do último chamado': DATETIME_FMT, 'Último inventário': DATETIME_FMT,
        'Data da última movimentação': DATETIME_FMT, 'Valor de aquisição': MONEY_FMT, 'Custo de manutenção': MONEY_FMT,
    }
    _style_table(ws, headers, formats)

    # ---------- Históricos ----------
    def history(title, columns, rows, fmts=None):
        sheet = wb.create_sheet(title)
        sheet.append(columns)
        for r in rows:
            sheet.append([_naive(v) for v in r])
        _style_table(sheet, columns, fmts or {})

    history('Manutenções', ['Empresa', 'Patrimônio', 'Equipamento', 'Data', 'Descrição', 'Custo', 'Próxima data', 'Responsável', 'Registrado em'],
            [(a.company.code, a.tag, a.name, m.date, m.description, m.cost, m.next_date, m.author, m.created_at)
             for a in assets for m in sorted(a.maintenance.all(), key=lambda m: (m.date, m.pk))],
            {'Data': DATE_FMT, 'Próxima data': DATE_FMT, 'Custo': MONEY_FMT, 'Registrado em': DATETIME_FMT})
    history('Movimentações', ['Empresa atual', 'Patrimônio', 'Equipamento', 'Data', 'Ação', 'Empresa anterior', 'Empresa nova',
                              'Colaborador anterior', 'Colaborador novo', 'Local anterior', 'Local novo', 'Motivo', 'Autor'],
            [(a.company.code, a.tag, a.name, m.created_at, _display(m, 'action'), m.old_company.code, m.new_company.code,
              m.old_contact.name if m.old_contact else '', m.new_contact.name if m.new_contact else '',
              m.old_location, m.new_location, m.reason, m.author)
             for a in assets for m in sorted(a.movements.all(), key=lambda m: m.created_at)],
            {'Data': DATETIME_FMT})
    history('Inventários', ['Empresa', 'Patrimônio', 'Equipamento', 'Data', 'Encontrado', 'Local', 'Observações', 'Conferido por'],
            [(a.company.code, a.tag, a.name, c.checked_at, 'Sim' if c.found else 'Não', c.location, c.notes, c.checked_by)
             for a in assets for c in sorted(a.checks.all(), key=lambda c: c.checked_at)],
            {'Data': DATETIME_FMT})
    history('Chamados', ['Empresa', 'Patrimônio', 'Equipamento', 'Chamado', 'Abertura', 'Situação', 'Categoria', 'Prioridade',
                         'Solicitante', 'Descrição', 'Resolvido em', 'Reaberturas'],
            [(a.company.code, a.tag, a.name, t.code, t.created_at, _display(t, 'status'), _display(t, 'category'),
              _display(t, 'priority'), t.requester_name, t.description, t.resolved_at, t.reopen_count)
             for a in assets for t in sorted(a.tickets.all(), key=lambda t: t.created_at)],
            {'Abertura': DATETIME_FMT, 'Resolvido em': DATETIME_FMT})
    history('Baixas', ['Empresa', 'Patrimônio', 'Equipamento', 'Data da baixa', 'Motivo', 'Dados apagados', 'Aprovado por', 'Registrado em'],
            [(a.company.code, a.tag, a.name, d.disposed_on, d.reason, 'Sim' if d.data_sanitized else 'Não', d.approved_by, d.created_at)
             for a in assets for d in [_disposal(a)] if d],
            {'Data da baixa': DATE_FMT, 'Registrado em': DATETIME_FMT})
    history('Anexos', ['Empresa', 'Patrimônio', 'Equipamento', 'Tipo', 'Arquivo', 'Tamanho (KB)', 'Enviado por', 'Enviado em'],
            [(a.company.code, a.tag, a.name, _display(f, 'kind'), f.original_name, round(f.size_bytes / 1024, 1), f.uploaded_by, f.created_at)
             for a in assets for f in sorted(a.attachments.all(), key=lambda f: f.created_at)],
            {'Enviado em': DATETIME_FMT})

    # ---------- Resumo ----------
    s = summary
    s['A1'] = 'Relatório geral do inventário de TI'
    s['A1'].font = Font(bold=True, size=16, color=PRIMARY)
    s['A2'] = f'Gerado em {generated_at:%d/%m/%Y %H:%M}' + (f' por {generated_by}' if generated_by else '') + f' · {filter_label}'
    s['A2'].font = Font(italic=True, color='666666')
    row = 4
    kpis = an.kpis()
    _section(s, row, 'Indicadores')
    row += 1
    for name, value, fmt in kpis:
        s.cell(row, 1, name)
        c = s.cell(row, 2, value)
        c.font = Font(bold=True, color=DARK)
        if fmt:
            c.number_format = fmt
        row += 1
    for group in ('Empresa', 'Situação', 'Tipo', 'Garantia'):
        row += 1
        _section(s, row, f'Por {group.lower()}')
        row += 1
        for name, count in sorted(an.stats[group].items(), key=lambda kv: (-kv[1], str(kv[0]))):
            s.cell(row, 1, name)
            s.cell(row, 2, count)
            row += 1
    row += 1
    _section(s, row, 'Pontos de atenção')
    row += 1
    if not alerts:
        s.cell(row, 1, 'Nenhum ponto de atenção.')
    for tag, name, msg in alerts[:500]:
        s.cell(row, 1, f'{tag} · {name}')
        s.cell(row, 2, msg)
        row += 1
    s.column_dimensions['A'].width = 48
    s.column_dimensions['B'].width = 60

    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _section(sheet, row, title):
    for col in (1, 2):
        sheet.cell(row, col).fill = PatternFill('solid', fgColor=PRIMARY)
    cell = sheet.cell(row, 1, title)
    cell.font = Font(bold=True, color='FFFFFF')


def _style_table(sheet, headers, formats):
    for col, title in enumerate(headers, 1):
        cell = sheet.cell(1, col)
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor=PRIMARY)
        cell.alignment = Alignment(vertical='center', wrap_text=True)
        fmt = formats.get(title)
        width = min(45, max(11, len(title) + 2))
        for (value,) in sheet.iter_rows(min_row=2, min_col=col, max_col=col, values_only=True):
            if value is not None:
                width = min(45, max(width, len(str(value)) + 2))
        sheet.column_dimensions[get_column_letter(col)].width = width
        if fmt:
            for (c,) in sheet.iter_rows(min_row=2, min_col=col, max_col=col):
                c.number_format = fmt
    sheet.row_dimensions[1].height = 30
    sheet.freeze_panes = 'D2' if sheet.title == 'Ativos' else 'A2'
    if sheet.max_row >= 1 and headers:
        sheet.auto_filter.ref = f'A1:{get_column_letter(len(headers))}{max(sheet.max_row, 1)}'
    for r in range(2, sheet.max_row + 1, 2):
        for c in range(1, len(headers) + 1):
            cell = sheet.cell(r, c)
            if cell.fill.fgColor.rgb in (None, '00000000'):
                cell.fill = PatternFill('solid', fgColor=TINT)
