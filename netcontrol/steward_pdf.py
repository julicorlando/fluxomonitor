"""PDF do relatório para o síndico (A4 retrato), com a marca da empresa."""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle

from flow.services import ZONE
from helpdesk.term_pdf import BRAND_DIR, SHOPPING_CARPINA, brand_for

from .steward import number, ratio

W, H = A4
M = 42
GRID, SOFT, MUTED = HexColor('#C9D2D8'), HexColor('#F2F6F6'), HexColor('#5A6570')
EVENTS = 15


def printable(value):
    """As fontes padrão do PDF não têm emoji nem outros alfabetos."""
    return str(value).encode('cp1252', 'ignore').decode('cp1252')


class Numbered(Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.states = []

    def showPage(self):
        self.states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        for state in self.states:
            self.__dict__.update(state)
            self.setFont('Helvetica', 8)
            self.setFillColor(white)
            self.drawRightString(W - M, 9, f'Página {self._pageNumber} de {len(self.states)}')
            super().showPage()
        super().save()


def render_pdf(data, values, generated_at):
    brand = brand_for(values['company'].code) if values.get('company') else SHOPPING_CARPINA
    base = ParagraphStyle('base', fontName='Helvetica', fontSize=10.5, leading=14.5, textColor=brand.text)
    cell = ParagraphStyle('cell', parent=base, fontSize=10, leading=12.5)
    right = ParagraphStyle('right', parent=cell, alignment=2)
    head = ParagraphStyle('head', parent=cell, fontName='Helvetica-Bold', textColor=white)
    head_right = ParagraphStyle('headr', parent=head, alignment=2)
    title = ParagraphStyle('title', parent=base, fontName='Helvetica-Bold', fontSize=20, leading=25, textColor=brand.primary)
    h2 = ParagraphStyle('h2', parent=base, fontName='Helvetica-Bold', fontSize=13, leading=17, textColor=brand.primary, spaceBefore=11, spaceAfter=5)
    big = ParagraphStyle('big', parent=base, fontName='Helvetica-Bold', fontSize=19, leading=23)
    note = ParagraphStyle('note', parent=base, fontSize=9, leading=12, textColor=MUTED)
    bullet = ParagraphStyle('bullet', parent=base, leftIndent=12, bulletIndent=2, spaceAfter=3)
    width = W - 2 * M

    def p(value, style=base, **kwargs):
        return Paragraph(escape(printable(value)), style, **kwargs)

    def table(headers, rows, shares, numeric=()):
        body = [[p(h, head_right if i in numeric else head) for i, h in enumerate(headers)]]
        body += [[p(v, right if i in numeric else cell) for i, v in enumerate(row)] for row in rows]
        result = Table(body, colWidths=[width * s for s in shares], repeatRows=1)
        result.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), brand.primary), ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LINEBELOW', (0, 1), (-1, -1), .4, GRID),
            ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6), ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]))
        return result

    def section(name, *content):
        # The heading never stays alone at the foot of a page.
        story.extend([KeepTogether([p(name, h2), content[0]]), *content[1:]])

    def bullets(text):
        return [p(line.strip(' -•\t'), bullet, bulletText='•') for line in text.splitlines() if line.strip(' -•\t')]

    def frame(canvas, doc):
        canvas.saveState()
        path = BRAND_DIR / brand.logo
        if path.exists():
            image = ImageReader(str(path))
            iw, ih = image.getSize()
            canvas.drawImage(image, M, H - 58, iw * 32 / ih, 32, mask='auto')
        canvas.setFillColor(MUTED)
        canvas.setFont('Helvetica', 9)
        canvas.drawRightString(W - M, H - 46, f'Relatório de TI · {data["start"]:%d/%m/%Y} a {data["end"]:%d/%m/%Y}')
        canvas.setStrokeColor(brand.accent)
        canvas.setLineWidth(1.5)
        canvas.line(M, H - 68, W - M, H - 68)
        canvas.setFillColor(brand.primary)
        canvas.rect(0, 0, W, 24, stroke=0, fill=1)
        canvas.setFillColor(white)
        canvas.setFont('Helvetica', 8)
        canvas.drawString(M, 9, f'GesTi · Emitido em {generated_at:%d/%m/%Y %H:%M}')
        canvas.restoreState()

    story = [p('Relatório de Tecnologia da Informação', title)]
    company = values.get('company')
    story.append(p(f'Período: {data["start"]:%d/%m/%Y} a {data["end"]:%d/%m/%Y}' + (f' · {company.name}' if company else '')))
    if values.get('recipient'):
        story.append(p(f'Ao síndico: {values["recipient"]}'))
    story.append(Spacer(1, 10))
    cards = [('Funcionamento da rede', ratio(data['availability'])), ('Paradas de equipamentos', number(data['falls'])),
             ('Quedas de internet', number(sum(x['falls'] for x in data['providers'])) if data['providers'] else '—')]
    cards.append(('Chamados resolvidos', number(data['support']['resolved'])) if data['support'] else ('Páginas impressas', '—' if data['pages'] is None else number(data['pages'])))
    grid = Table([[p(v, big) for _, v in cards], [p(n, note) for n, _ in cards]], colWidths=[width / 4] * 4)
    grid.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), SOFT), ('LINEAFTER', (0, 0), (-2, -1), 4, white), ('LINEABOVE', (0, 0), (-1, 0), 2, brand.primary),
                              ('LEFTPADDING', (0, 0), (-1, -1), 10), ('TOPPADDING', (0, 0), (-1, 0), 8), ('BOTTOMPADDING', (0, 1), (-1, 1), 9)]))
    story.append(grid)

    section('Resumo', *[p(line, bullet, bulletText='•') for line in data['summary']])
    if data['since']:
        story.append(p(f'O monitoramento começou em {data["since"].astimezone(ZONE):%d/%m/%Y}; os números valem a partir dessa data, e não para o período inteiro.', note))
    if data['attention']:
        section('Pontos de atenção', table(['Situação', 'O que é'], data['attention'], (.24, .76)))
    else:
        section('Pontos de atenção', p('Nenhum ponto de atenção no momento.'))
    for name, key in (('Serviços realizados', 'done'), ('Solicitações para aprovação', 'requests')):
        lines = bullets(values.get(key) or '')
        if lines:
            section(name, *lines)
    if data['providers']:
        section('Internet', table(['Provedor', 'Quedas', 'Tempo fora', 'Situação hoje'], [(x['name'], x['falls'], x['downtime'], x['state']) for x in data['providers']], (.4, .15, .22, .23), (1, 2)))
    if data['groups']:
        section('Equipamentos', table(['Tipo', 'Qtde.', 'Funcionamento', 'Paradas', 'Tempo parado'],
                [(g['label'], g['count'], ratio(g['availability']), g['falls'], g['downtime']) for g in data['groups']], (.36, .11, .2, .13, .2), (1, 2, 3, 4)))
    if data['printers']:
        section('Impressoras', table(['Impressora', 'Páginas', 'Suprimentos com 20% ou menos'],
                [(x['name'], '—' if x['pages'] is None else number(x['pages']), x['supplies']) for x in data['printers']], (.34, .14, .52), (1,)))
    if data['support']:
        s = data['support']
        rows = [('Recebidos no período', number(s['opened'])), ('Resolvidos no período', number(s['resolved'])), ('Em andamento hoje', number(s['pending']))]
        section('Suporte aos usuários', table(['Chamados', 'Quantidade'], rows + [(f'Assunto: {n}', number(v)) for n, v in s['categories'][:6]], (.75, .25), (1,)))
    if data['events']:
        rows = [(f'{i.opened_at.astimezone(ZONE):%d/%m/%Y %H:%M}', i.title, i.duration if i.resolved_at else f'{i.duration} (em aberto)') for i in data['events'][:EVENTS]]
        section('Paradas registradas', table(['Quando', 'O que parou', 'Duração'], rows, (.27, .45, .28), (2,)))
        if len(data['events']) > EVENTS:
            story.append(p(f'Mostrando as {EVENTS} mais recentes de {len(data["events"])}.', note))
    if data['skipped']:
        story.append(Spacer(1, 6))
        story.append(p(f'{data["skipped"]} {"ocorrência foi classificada" if data["skipped"] == 1 else "ocorrências foram classificadas"} pela TI como falso alerta do monitoramento e não {"entrou" if data["skipped"] == 1 else "entraram"} nas contas.', note))
    story.append(Spacer(1, 8))
    hours = 'Equipamentos com horário de funcionamento, como os PDVs, são medidos só dentro dele. ' if data['scheduled'] else ''
    closing = p('Funcionamento é o tempo em que o equipamento respondeu, dividido pelo tempo em que foi medido. ' + hours + 'Suprimentos e situação dos provedores são do momento da emissão.', note)
    signature = Table([['', '', ''], [p(values.get('author') or 'Responsável', cell), '', p(values.get('recipient') or 'Síndico', cell)],
                       [p(values.get('role') or '', note), '', p('Recebido em ____/____/________', note)]], colWidths=[width * .45, width * .1, width * .45], rowHeights=[40, None, None])
    signature.setStyle(TableStyle([('LINEABOVE', (0, 1), (0, 1), .7, brand.text), ('LINEABOVE', (2, 1), (2, 1), .7, brand.text), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    story.append(KeepTogether([closing, signature]))

    buffer = BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=A4, title='Relatório de TI para o síndico', author=printable(values.get('author') or 'GesTi'))
    doc.addPageTemplates([PageTemplate(id='p', frames=[Frame(M, 36, width, H - 36 - 80, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)], onPage=frame)])
    doc.build(story, canvasmaker=Numbered)
    return buffer.getvalue()
