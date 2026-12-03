"""Relatório geral do inventário de TI em PDF para impressão (A4 paisagem).

Mesmos dados do Excel (``Analysis``), com logo e cores da marca:
* filtro de uma empresa -> marca dessa empresa (Shopping Carpina ou Petribu);
* várias empresas -> logos Shopping Carpina e Petribu, cores do Shopping Carpina.

Conteúdo: resumo (indicadores, distribuição, pontos de atenção), lista geral
de ativos e, opcionalmente, a ficha completa de cada ativo com seus históricos.
"""
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (BaseDocTemplate, Frame, KeepTogether, PageBreak, PageTemplate, Paragraph,
                                Spacer, Table, TableStyle)

from .asset_report import Analysis, _display, _naive
from .term_pdf import BRAND_DIR, PETRIBU, SHOPPING_CARPINA, brand_for

PAGE = landscape(A4)
M = 28  # margem lateral


def _fmt(value):
    if value is None or value == '':
        return '—'
    if isinstance(value, datetime):
        return _naive(value).strftime('%d/%m/%Y %H:%M')
    if isinstance(value, date):
        return value.strftime('%d/%m/%Y')
    if isinstance(value, Decimal):
        return 'R$ ' + f'{value:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return str(value)


class _NumberedCanvas(Canvas):
    """Canvas em duas passadas para escrever "Página X de Y"."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont('Helvetica', 7.5)
            self.setFillColor(white)
            self.drawRightString(PAGE[0] - M, 8, f'Página {self._pageNumber} de {total}')
            super().showPage()
        super().save()


def build_asset_report_pdf(assets, *, today=None, generated_at=None, generated_by='',
                           filter_label='Todos os ativos', company_code=None, include_sheets=True):
    today = today or date.today()
    generated_at = generated_at or datetime.now()
    an = Analysis(assets, today)
    if company_code:
        brands = [brand_for(company_code)]
    else:
        codes = {r['asset'].company.code for r in an.records}
        brands = [brand_for(c) for c in sorted(codes)] or [SHOPPING_CARPINA]
        brands = [b for b in (SHOPPING_CARPINA, PETRIBU) if b in brands] or [SHOPPING_CARPINA]
    main = brands[0]
    primary, accent, text = main.primary, main.accent, main.text
    tint = HexColor('#EEF4F4') if main is SHOPPING_CARPINA else HexColor('#EAF0F4')
    zebra = HexColor('#F6F8F9')
    grid = HexColor('#C9D2D8')

    base = ParagraphStyle('base', fontName='Helvetica', fontSize=7.6, leading=9.4, textColor=text)
    small = ParagraphStyle('small', parent=base, fontSize=7, leading=8.6)
    head = ParagraphStyle('head', parent=base, fontName='Helvetica-Bold', textColor=white, fontSize=7.4, leading=8.8)
    h1 = ParagraphStyle('h1', parent=base, fontName='Helvetica-Bold', fontSize=18, leading=22, textColor=primary)
    h2 = ParagraphStyle('h2', parent=base, fontName='Helvetica-Bold', fontSize=11.5, leading=15, textColor=primary,
                        spaceBefore=8, spaceAfter=5)
    h3 = ParagraphStyle('h3', parent=base, fontName='Helvetica-Bold', fontSize=9.5, leading=12, textColor=white)
    label = ParagraphStyle('label', parent=base, fontName='Helvetica-Bold', fontSize=7.2, textColor=primary)
    kpi_value = ParagraphStyle('kpiv', parent=base, fontName='Helvetica-Bold', fontSize=15, leading=18, textColor=text)
    kpi_label = ParagraphStyle('kpil', parent=base, fontSize=7.2, leading=8.8, textColor=HexColor('#5A6570'))

    P = lambda v, st=base: Paragraph(escape(_fmt(v)).replace('\n', '<br/>'), st)

    def table(headers, rows, widths, repeat=True, zebra_rows=True, style=None):
        data = [[Paragraph(escape(h), head) for h in headers]] + [[P(c, style or base) for c in r] for r in rows]
        t = Table(data, colWidths=widths, repeatRows=1 if repeat else 0)
        style = [
            ('BACKGROUND', (0, 0), (-1, 0), primary),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LINEBELOW', (0, 0), (-1, -1), .3, grid),
            ('BOX', (0, 0), (-1, -1), .4, grid),
            ('LEFTPADDING', (0, 0), (-1, -1), 3.5), ('RIGHTPADDING', (0, 0), (-1, -1), 3.5),
            ('TOPPADDING', (0, 0), (-1, -1), 2.5), ('BOTTOMPADDING', (0, 0), (-1, -1), 2.5),
        ]
        if zebra_rows:
            style += [('BACKGROUND', (0, i), (-1, i), zebra) for i in range(2, len(data), 2)]
        t.setStyle(TableStyle(style))
        return t

    W = PAGE[0] - 2 * M

    def on_page(canvas, doc):
        w, h = PAGE
        canvas.saveState()
        canvas.setFillColor(primary)
        canvas.rect(0, h - 8, w, 8, stroke=0, fill=1)
        canvas.setFillColor(accent)
        canvas.rect(0, h - 10.5, w, 2.5, stroke=0, fill=1)
        x = M
        for b in brands:
            path = BRAND_DIR / b.logo
            if path.exists():
                img = ImageReader(str(path))
                iw, ih = img.getSize()
                lh = 26
                lw = iw * lh / ih
                canvas.drawImage(img, x, h - 46, lw, lh, mask='auto')
                x += lw + 18
        canvas.setFillColor(primary)
        canvas.setFont('Helvetica-Bold', 11)
        canvas.drawRightString(w - M, h - 30, 'RELATÓRIO GERAL DO INVENTÁRIO DE TI')
        canvas.setFillColor(text)
        canvas.setFont('Helvetica', 7.5)
        canvas.drawRightString(w - M, h - 41, filter_label)
        canvas.setStrokeColor(grid)
        canvas.line(M, h - 54, w - M, h - 54)
        canvas.setFillColor(primary)
        canvas.rect(0, 0, w, 22, stroke=0, fill=1)
        canvas.setFillColor(accent)
        canvas.rect(0, 22, w, 2, stroke=0, fill=1)
        canvas.setFillColor(white)
        canvas.setFont('Helvetica', 7.5)
        by = f' por {generated_by}' if generated_by else ''
        canvas.drawString(M, 8, f'GesTi · Inventário de TI · Gerado em {generated_at:%d/%m/%Y %H:%M}{by}')
        canvas.restoreState()

    buf = BytesIO()
    doc = BaseDocTemplate(buf, pagesize=PAGE, leftMargin=M, rightMargin=M, topMargin=62, bottomMargin=34,
                          title='Relatório geral do inventário de TI', author=generated_by or 'GesTi')
    frame = Frame(M, 34, W, PAGE[1] - 62 - 34, id='f', leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id='p', frames=[frame], onPage=on_page)])
    story = []

    # ---------- Resumo ----------
    story.append(Paragraph('Relatório geral do inventário de TI', h1))
    story.append(Paragraph(escape(f'{filter_label} · situação em {today:%d/%m/%Y}'), kpi_label))
    story.append(Spacer(1, 10))
    cards = []
    for name, value, fmt in an.kpis():
        shown = _fmt(value) if isinstance(value, Decimal) else str(value)
        cards.append([Paragraph(escape(shown), kpi_value), Paragraph(escape(name), kpi_label)])
    cw = W / 4
    rows = [[Table([[c[0]], [c[1]]], colWidths=[cw - 12]) for c in cards[i:i + 4]] for i in (0, 4)]
    kt = Table(rows, colWidths=[cw] * 4)
    kt.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), tint), ('BOX', (0, 0), (-1, -1), .4, grid),
        ('INNERGRID', (0, 0), (-1, -1), 3, white), ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('LINEBEFORE', (0, 0), (0, -1), 3, accent),
    ]))
    story.append(kt)
    story.append(Spacer(1, 10))
    dist = []
    for group in ('Empresa', 'Situação', 'Tipo', 'Garantia'):
        items = sorted(an.stats[group].items(), key=lambda kv: (-kv[1], str(kv[0])))
        dist.append(table([f'Por {group.lower()}', 'Qtde'], items, [W / 4 - 52, 36], repeat=False))
    dt = Table([dist], colWidths=[W / 4] * 4)
    dt.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    story.append(dt)
    story.append(Paragraph('Pontos de atenção', h2))
    if an.alerts:
        story.append(table(['Patrimônio · equipamento', 'Ocorrência'],
                           [(f'{t} · {n}', msg) for t, n, msg in an.alerts], [W * .38, W * .62]))
    else:
        story.append(Paragraph('Nenhum ponto de atenção.', base))

    # ---------- Lista geral ----------
    story.append(PageBreak())
    story.append(Paragraph(f'Lista geral de ativos ({len(an.records)})', h2))
    cols = [('Patrimônio', 52), ('Emp.', 28), ('Equipamento', 74), ('Tipo', 58), ('Situação', 60),
            ('Colaborador', 92), ('Local', 64), ('Nº de série', 60), ('Aquisição', 50), ('Valor', 58),
            ('Garantia', 60), ('Cham. abertos/ total', 40), ('Próx. manut.', 50), ('Últ. invent.', 50),
            ('Termo', 32)]
    scale = W / sum(w for _, w in cols)
    rows = []
    for r in an.records:
        a = r['asset']
        rows.append([
            a.tag, a.company.code, a.name, r['kind'], r['state'], a.contact.name if a.contact else '',
            a.location, a.serial, a.acquisition_date, a.purchase_value, r['warranty'],
            f"{r['open_count']}/{len(r['tickets'])}", r['next_date'],
            r['last_check'].checked_at.date() if r['last_check'] else None,
            'Sim' if r['files'].get('signed_term') else 'Não',
        ])
    lt = table([c for c, _ in cols], rows, [w * scale for _, w in cols], style=small)
    overdue_rows = [i + 1 for i, r in enumerate(an.records) if r['overdue']]
    if overdue_rows:
        lt.setStyle(TableStyle([('BACKGROUND', (12, i), (12, i), HexColor('#FCE4D6')) for i in overdue_rows]))
    story.append(lt)

    # ---------- Fichas ----------
    if include_sheets:
        story.append(PageBreak())
        story.append(Paragraph('Fichas completas dos ativos', h2))
        for r in an.records:
            story.extend(_sheet(r, W, primary, accent, tint, grid, base, small, label, h3, table))

    doc.build(story, canvasmaker=_NumberedCanvas)
    return buf.getvalue()


def _sheet(r, W, primary, accent, tint, grid, base, small, label, h3, table):
    a = r['asset']
    contact = a.contact
    title = Table([[Paragraph(escape(f'{a.tag} · {a.name} · {a.company.code} — {a.company.name}'), h3)]], colWidths=[W])
    title.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), primary), ('LINEBELOW', (0, 0), (-1, -1), 2, accent),
                               ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4)]))
    last_check, disposal, files = r['last_check'], r['disposal'], r['files']
    fields = [
        ('Tipo', r['kind']), ('Situação', r['state']), ('Colaborador', contact.name if contact else ''),
        ('Telefone', contact.phone if contact else ''), ('E-mail', contact.email if contact else ''),
        ('Local / departamento', a.location), ('Nº de série', a.serial), ('NF', a.invoice_number),
        ('CÓD PROD', a.product_code), ('Aquisição', a.acquisition_date),
        ('Idade', f"{r['age']} anos" if r['age'] is not None else ''), ('Valor de aquisição', a.purchase_value),
        ('Fim da garantia', a.warranty_expires_at), ('Garantia', r['warranty']),
        ('Chamados', f"{r['open_count']} em aberto de {len(r['tickets'])}"),
        ('Manutenções', f"{len(r['maint'])} · custo {_fmt(r['maint_cost'])}" if r['maint'] else 'Nenhuma'),
        ('Próxima manutenção', f"{_fmt(r['next_date'])}{' (vencida)' if r['overdue'] else ''}" if r['next_date'] else ''),
        ('Último inventário', f"{_fmt(last_check.checked_at)} · {'encontrado' if last_check.found else 'NÃO encontrado'} · {last_check.checked_by}" if last_check else 'Nunca inventariado'),
        ('Anexos', f"{files.get('photo', 0)} foto(s), {files.get('signed_term', 0)} termo(s) assinado(s), {files.get('document', 0)} documento(s)"),
        ('Cadastrado em', a.created_at),
    ]
    fields += [(f'Ficha: {k}', v if not isinstance(v, (dict, list)) else str(v)) for k, v in r['specs'].items()]
    if disposal:
        fields += [('Baixa em', disposal.disposed_on), ('Motivo da baixa', disposal.reason),
                   ('Dados apagados', 'Sim' if disposal.data_sanitized else 'Não'), ('Baixa aprovada por', disposal.approved_by)]
    if a.notes:
        fields.append(('Observações', a.notes))
    per_row = 3
    cw = W / per_row
    grid_rows = []
    for i in range(0, len(fields), per_row):
        chunk = fields[i:i + per_row]
        chunk += [('', '')] * (per_row - len(chunk))
        grid_rows.append([Table([[Paragraph(escape(k), label), Paragraph(escape(_fmt(v)) if k else '', base)]],
                                colWidths=[cw * .38, cw * .62 - 6]) for k, v in chunk])
    ft = Table(grid_rows, colWidths=[cw] * per_row)
    ft.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 0), (-1, -1), .3, grid),
                            ('LEFTPADDING', (0, 0), (-1, -1), 0), ('TOPPADDING', (0, 0), (-1, -1), 1),
                            ('BOTTOMPADDING', (0, 0), (-1, -1), 1)]))
    block = [title, Spacer(1, 3), ft]
    hist = []
    if r['maint']:
        hist += [Spacer(1, 4), table(['Manutenção', 'Descrição', 'Custo', 'Próxima', 'Responsável'],
                 [(m.date, m.description, m.cost, m.next_date, m.author) for m in r['maint']],
                 [W * .1, W * .52, W * .12, W * .1, W * .16])]
    if r['tickets']:
        hist += [Spacer(1, 4), table(['Chamado', 'Abertura', 'Situação', 'Solicitante', 'Descrição', 'Resolvido em'],
                 [(t.code, t.created_at, _display(t, 'status'), t.requester_name, t.description, t.resolved_at) for t in r['tickets']],
                 [W * .12, W * .12, W * .1, W * .14, W * .4, W * .12])]
    if r['moves']:
        hist += [Spacer(1, 4), table(['Movimentação', 'Data', 'De', 'Para', 'Motivo', 'Autor'],
                 [(_display(m, 'action'), m.created_at,
                   f"{m.old_company.code} · {m.old_contact.name if m.old_contact else '—'} · {m.old_location or '—'}",
                   f"{m.new_company.code} · {m.new_contact.name if m.new_contact else '—'} · {m.new_location or '—'}",
                   m.reason, m.author) for m in r['moves']],
                 [W * .1, W * .11, W * .2, W * .2, W * .27, W * .12])]
    if r['checks']:
        hist += [Spacer(1, 4), table(['Inventário', 'Encontrado', 'Local', 'Observações', 'Conferido por'],
                 [(c.checked_at, 'Sim' if c.found else 'Não', c.location, c.notes, c.checked_by) for c in r['checks']],
                 [W * .13, W * .09, W * .2, W * .42, W * .16])]
    if r['attachments']:
        hist += [Spacer(1, 4), table(['Anexo', 'Arquivo', 'Enviado por', 'Enviado em'],
                 [(_display(f, 'kind'), f.original_name, f.uploaded_by, f.created_at) for f in r['attachments']],
                 [W * .15, W * .5, W * .17, W * .18])]
    return [KeepTogether(block), *hist, Spacer(1, 12)]
