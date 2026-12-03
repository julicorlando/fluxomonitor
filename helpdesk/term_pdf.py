"""Termo de Responsabilidade de Equipamento (TRE) em PDF.

Layout baseado no modelo "SISTEMA DE GESTÃO DE IMOBILIZADO / TERMO DE
RESPONSABILIDADE DE EQUIPAMENTO" (código TRE, revisão 00) e na identidade
visual de cada marca:

* Shopping Carpina (SC, CM): manual do Estúdio Mola — azul-petróleo
  RGB 0/120/121, verde-água 52/159/144, azul-noite 20/31/57, amarelo 234/188/0.
  Títulos em fonte bold, textos longos em fonte condensada.
* Petribu (demais empresas): manual Petribu Desenvolvimento Urbano —
  Azul Prússia #102D40 e Verde Pera #CFD604, apoio #23628C.

Fontes de marca (Speak/Frutiger, Heebo/Lora) não acompanham o servidor;
usamos Helvetica, sans-serif equivalente disponível no ReportLab.

Este módulo não depende do Django: recebe dicionários simples, para poder ser
testado isoladamente.
"""
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from reportlab.lib.colors import Color, HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader, simpleSplit
from reportlab.pdfgen.canvas import Canvas

BRAND_DIR = Path(__file__).resolve().parent / 'static' / 'gesti' / 'brand'


@dataclass(frozen=True)
class Brand:
    key: str
    logo: str
    primary: Color      # títulos, bordas fortes
    accent: Color       # faixas de destaque
    tint: Color         # fundo de cabeçalhos de tabela
    text: Color
    footer: str = ''


SHOPPING_CARPINA = Brand(
    key='shopping_carpina', logo='shopping_carpina.png',
    primary=Color(0/255, 120/255, 121/255), accent=Color(234/255, 188/255, 0),
    tint=Color(52/255, 159/255, 144/255, alpha=0.14), text=Color(20/255, 31/255, 57/255),
)
PETRIBU = Brand(
    key='petribu', logo='petribu.png',
    primary=HexColor('#102D40'), accent=HexColor('#CFD604'),
    tint=Color(0x23/255, 0x62/255, 0x8C/255, alpha=0.12), text=HexColor('#102D40'),
    footer='Rodovia PE 41 · CEP 55.819-460 · +55 81 3622.0044 · petribudesenvolvimento.com.br',
)
SHOPPING_CODES = {'SC', 'CM'}


def brand_for(company_code):
    return SHOPPING_CARPINA if (company_code or '').upper() in SHOPPING_CODES else PETRIBU


CLAUSES = [
    'Se o equipamento for danificado ou inutilizado por emprego inadequado, mau uso, negligência ou extravio, '
    'a empresa me fornecerá novo equipamento e cobrará o valor de um equipamento da mesma marca ou equivalente ao da praça;',
    'Em caso de dano, inutilização ou extravio do equipamento deverei comunicar imediatamente ao setor competente;',
    'Terminando os serviços ou no caso de rescisão do contrato de trabalho, devolverei o equipamento completo '
    'e em perfeito estado de conservação;',
    'Estando os equipamentos em minha posse, estarei sujeito a inspeções sem prévio aviso;',
    'Não emprestarei, cederei ou transferirei o equipamento a terceiros, nem o retirarei das dependências da empresa '
    'sem autorização, exceto quando o uso externo for inerente à função;',
    'Não instalarei programas, não alterarei configurações e não removerei etiquetas de patrimônio sem autorização do setor de TI;',
    'Os dados e arquivos armazenados no equipamento são de propriedade da empresa e poderão ser acessados '
    'para fins de suporte, segurança e auditoria;',
    'Em caso de furto ou roubo, registrarei boletim de ocorrência e entregarei cópia ao setor competente.',
]


@dataclass
class TermData:
    company_code: str
    company_name: str
    issued_on: str                  # dd/mm/aaaa
    protocol: str
    legal_name: str = ''            # razão social; vazio = company_name
    cnpj: str = ''                  # vazio = linha para preenchimento
    holder: str = ''
    role: str = ''
    cpf: str = ''
    rg: str = ''
    admission: str = ''
    department: str = ''
    items: list = field(default_factory=list)   # dicts: item, brand, model, tag, serial
    revision: str = '00'
    code: str = 'TRE'


def _blank(value, size=28):
    return value if value else '_' * size


def build_term_pdf(data: TermData) -> bytes:
    brand = brand_for(data.company_code)
    buf = BytesIO()
    pdf = Canvas(buf, pagesize=A4)
    pdf.setTitle(f'Termo de Responsabilidade de Equipamento - {data.protocol}')
    pdf.setAuthor(data.legal_name or data.company_name)
    W, H = A4
    L, R = 34, W - 34
    grey = Color(.55, .58, .62)

    def cell(x0, y0, x1, y1, fill=None):
        pdf.setStrokeColor(grey)
        pdf.setLineWidth(.6)
        if fill is not None:
            pdf.setFillColor(fill)
            pdf.rect(x0, y1, x1 - x0, y0 - y1, stroke=1, fill=1)
        else:
            pdf.rect(x0, y1, x1 - x0, y0 - y1, stroke=1, fill=0)

    def label(x, y, title, value='', size=8):
        pdf.setFillColor(brand.text)
        pdf.setFont('Helvetica-Bold', size)
        pdf.drawString(x, y, title)
        pdf.setFont('Helvetica', size)
        pdf.drawString(x + pdf.stringWidth(title + ' ', 'Helvetica-Bold', size), y, value)

    # Faixa de marca no topo
    pdf.setFillColor(brand.primary)
    pdf.rect(0, H - 10, W, 10, stroke=0, fill=1)
    pdf.setFillColor(brand.accent)
    pdf.rect(0, H - 13, W, 3, stroke=0, fill=1)

    # Cabeçalho: logo | títulos | código/revisão/data
    top, bottom = H - 30, H - 104
    c1, c2 = L + 150, R - 92
    cell(L, top, R, bottom)
    pdf.line(c1, top, c1, bottom)
    pdf.line(c2, top, c2, bottom)
    third = (top - bottom) / 3
    for i in (1, 2):
        pdf.line(c1, top - third * i, R, top - third * i)
    logo = BRAND_DIR / brand.logo
    if logo.exists():
        img = ImageReader(str(logo))
        iw, ih = img.getSize()
        box_w, box_h = c1 - L - 20, top - bottom - 20
        scale = min(box_w / iw, box_h / ih)
        dw, dh = iw * scale, ih * scale
        pdf.drawImage(img, L + (c1 - L - dw) / 2, bottom + (top - bottom - dh) / 2, dw, dh, mask='auto')
    pdf.setFillColor(brand.primary)
    pdf.setFont('Helvetica-Bold', 11)
    mid = (c1 + c2) / 2
    pdf.drawCentredString(mid, top - third + 8, 'SISTEMA DE GESTÃO DE IMOBILIZADO')
    pdf.drawCentredString(mid, top - 2 * third + 8, 'TERMO DE RESPONSABILIDADE DE EQUIPAMENTO')
    pdf.setFillColor(brand.text)
    pdf.setFont('Helvetica', 8.5)
    pdf.drawCentredString(mid, bottom + 9, (data.legal_name or data.company_name)[:70])
    for i, (t, v) in enumerate([('CÓDIGO:', data.code), ('REVISÃO:', data.revision), ('DATA:', data.issued_on)]):
        label(c2 + 6, top - third * i - 16, t, v, size=7.5)

    # Data / protocolo
    y = bottom - 6
    cell(L, y, R, y - 20)
    pdf.line(L + 255, y, L + 255, y - 20)
    label(L + 6, y - 13, 'DATA:', data.issued_on)
    label(L + 261, y - 13, 'PROTOCOLO:', data.protocol)

    # Conteúdo do termo
    y -= 26
    cell(L, y, R, y - 16, fill=brand.tint)
    pdf.setFillColor(brand.primary)
    pdf.setFont('Helvetica-Bold', 8.5)
    pdf.drawString(L + 6, y - 11, 'CONTEÚDO DO TERMO')
    y -= 16
    text_w = R - L - 14
    cnpj = data.cnpj or '___.___.___/____-___'
    intro = (f'Recebi da {data.legal_name or data.company_name}, CNPJ nº {cnpj}, a título de empréstimo, '
             'para uso exclusivo a trabalho, conforme determinado em lei, o(s) equipamento(s) especificado(s) neste '
             'termo de responsabilidade, comprometendo-me a mantê-lo(s) em perfeito estado de conservação, '
             'ficando ciente de que:')
    lines = [(l, 0) for l in simpleSplit(intro, 'Helvetica', 8.3, text_w)]
    lines.append(('', 0))
    for n, clause in enumerate(CLAUSES, 1):
        prefix = f'{n}. '
        parts = simpleSplit(clause, 'Helvetica', 8.3, text_w - 12)
        lines.append((prefix + parts[0], 0))
        lines.extend((p, 12) for p in parts[1:])
    box_h = len(lines) * 10.4 + 12
    cell(L, y, R, y - box_h)
    pdf.setFillColor(brand.text)
    pdf.setFont('Helvetica', 8.3)
    ty = y - 13
    for text, indent in lines:
        pdf.drawString(L + 7 + indent, ty, text)
        ty -= 10.4
    y -= box_h

    # Identificação do colaborador (três linhas como no modelo)
    rows = [
        [('NOME:', data.holder, 2 / 3), ('CARGO:', data.role, 1 / 3)],
        [('CPF:', data.cpf, 1 / 3), ('RG:', data.rg, 1 / 3), ('ADMISSÃO:', data.admission, 1 / 3)],
        [('DEPARTAMENTO / LOCAL:', data.department, 1)],
    ]
    y -= 6
    for row in rows:
        x = L
        for title, value, frac in row:
            x1 = x + (R - L) * frac
            cell(x, y, x1, y - 22)
            label(x + 6, y - 14, title, value[:60])
            x = x1
        y -= 22

    # Descrição dos produtos
    y -= 6
    cell(L, y, R, y - 16, fill=brand.primary)
    pdf.setFillColor(white)
    pdf.setFont('Helvetica-Bold', 8.5)
    pdf.drawCentredString(W / 2, y - 11, 'DESCRIÇÃO DOS PRODUTOS')
    y -= 16
    cols = [('ITEM', .21), ('MARCA', .17), ('MODELO', .25), ('TOMBO', .13), ('SERIAL / IMEI', .24)]
    xs = [L]
    for _, frac in cols:
        xs.append(xs[-1] + (R - L) * frac)
    xs[-1] = R
    cell(L, y, R, y - 15, fill=brand.tint)
    pdf.setFillColor(brand.primary)
    pdf.setFont('Helvetica-Bold', 7.8)
    for i, (title, _) in enumerate(cols):
        pdf.drawString(xs[i] + 5, y - 10.5, title)
    for x in xs[1:-1]:
        pdf.line(x, y, x, y - 15)
    y -= 15
    keys = ['item', 'brand', 'model', 'tag', 'serial']
    min_rows = 8
    row_h = 21
    items = list(data.items)[:14]
    for r in range(max(min_rows, len(items))):
        cell(L, y, R, y - row_h)
        for x in xs[1:-1]:
            pdf.line(x, y, x, y - row_h)
        if r < len(items):
            pdf.setFillColor(brand.text)
            pdf.setFont('Helvetica', 7.6)
            for i, key in enumerate(keys):
                parts = simpleSplit(str(items[r].get(key) or ''), 'Helvetica', 7.6, xs[i + 1] - xs[i] - 9)[:2]
                for j, part in enumerate(parts):
                    pdf.drawString(xs[i] + 5, y - 9 - j * 8.5, part)
        y -= row_h

    # Ciente / recebimento
    y -= 6
    cell(L, y, R, y - 16, fill=brand.tint)
    pdf.setFillColor(brand.primary)
    pdf.setFont('Helvetica-Bold', 8.5)
    pdf.drawCentredString(W / 2, y - 11, 'CIENTE / RECEBIMENTO')
    y -= 16
    sig_h = 92
    cell(L, y, R, y - sig_h)
    pdf.setStrokeColor(brand.text)
    line_y = y - 46
    halves = [(L + 18, W / 2 - 18), (W / 2 + 18, R - 18)]
    for x0, x1 in halves:
        pdf.line(x0, line_y, x1, line_y)
    pdf.setFillColor(brand.text)
    pdf.setFont('Helvetica-Bold', 8)
    pdf.drawCentredString(sum(halves[0]) / 2, line_y - 11, data.holder or 'Colaborador(a)')
    pdf.drawCentredString(sum(halves[1]) / 2, line_y - 11, 'Responsável pela entrega (TI)')
    pdf.setFont('Helvetica', 7.5)
    pdf.drawCentredString(sum(halves[0]) / 2, line_y - 21, f'CPF: {_blank(data.cpf, 16)}   RG: {_blank(data.rg, 12)}')
    pdf.drawCentredString(sum(halves[1]) / 2, line_y - 21, 'Nome: ______________________________')
    pdf.drawCentredString(W / 2, y - sig_h + 8, 'Data de recebimento: ____/____/________')

    # Rodapé
    pdf.setFillColor(brand.primary)
    pdf.rect(0, 0, W, 20, stroke=0, fill=1)
    pdf.setFillColor(brand.accent)
    pdf.rect(0, 20, W, 2, stroke=0, fill=1)
    pdf.setFillColor(white)
    pdf.setFont('Helvetica', 7)
    pdf.drawString(L, 7, brand.footer or (data.legal_name or data.company_name))
    pdf.drawRightString(R, 7, f'{data.code} · Rev. {data.revision} · Protocolo {data.protocol}')
    pdf.showPage()
    pdf.save()
    return buf.getvalue()
