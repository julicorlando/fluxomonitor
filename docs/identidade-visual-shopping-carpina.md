# Identidade visual — Shopping Carpina

O GesTi preserva o nome e as funcionalidades do sistema. A camada de apresentação utiliza a identidade do Shopping Carpina, conforme o manual fornecido (versão prioritária, padrão cromático, tipografia e elementos gráficos).

- Logotipo institucional: arquivo prioritário existente em `helpdesk/static/gesti/brand/shopping_carpina.png`, usado sem distorções ou recoloração em uma base branca. A marca Petribu continua disponível nos documentos das empresas correspondentes.
- Cores institucionais: verde-água `#349F90` e `#007879`; amarelo `#EABC00` e `#B48A00`; verde `#A2BF1A` e `#708C21`; azul `#003F5D` e `#141F39`; laranja/vermelho `#E74011` e `#AE0F0A`.
- Os tons derivados das superfícies e dos textos de estado favorecem a legibilidade em modo claro e escuro. As cores têm rótulos e não substituem os textos dos estados operacionais.
- Tipografia: Speak-TF Bold em títulos e Frutiger 57 Condensed em textos, quando instaladas no dispositivo. O PDF do manual incorpora apenas subconjuntos; os arquivos completos e o direito de distribuição web não foram fornecidos. Por isso a aplicação trabalha com substitutas de sistema, sem dependências externas. Para uniformidade entre dispositivos, instalar as fontes licenciadas para web, adicionar os arquivos autorizados em static e declarar os respectivos `@font-face` nos CSS.
- Ícones PWA: símbolo da marca na versão plana (página 3), mantendo a geometria original e área de proteção para máscaras do sistema operacional.
- Os estilos compartilhados estão em `flow/static/gesti/brand.css`; a tela administrativa Django tem tokens separados em `admin-brand.css`. O tema escolhido pelo usuário continua sendo respeitado.
- A faixa gráfica tem linhas diagonais de 30°, inspiradas nos elementos do manual, sem alterar o desenho da marca.

A mudança não exige migração de dados, nem alterará os cálculos, permissões, APIs ou configurações de integração. A versão dos recursos estáticos foi atualizada para prevenir uso de arquivos antigos em cache.
