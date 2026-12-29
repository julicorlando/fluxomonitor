# NetControl · Rede e periféricos

Monitoramento somente leitura de MikroTik e switches gerenciáveis: `/netcontrol/` (painel), `/netcontrol/devices/`, `/netcontrol/reports/` e `/netcontrol/agents/`.

## Quem coleta

- **Servidor** (`netcontrol_collector` no Compose): para equipamentos com rota a partir do servidor. Usa as mesmas leituras do agente, no intervalo de cada equipamento, e também RouterOS REST v7. O mesmo serviço detecta agentes parados e aplica a retenção.
- **Agente coletor local** (`agent_netcontrol/`): para redes que o servidor não alcança. Suporta RouterOS API, SNMP v2c/v3 e HTTP/ICMP.

O protocolo HTTP/ICMP não exige credencial. Se todos os equipamentos do servidor ficarem sem resposta ao mesmo tempo, só o roteador é dado como indisponível; os demais ficam com estado desconhecido.

Equipamentos anteriores a esta versão continuam no modo servidor e sem empresa. Até um administrador definir a empresa, só administradores os veem.

## Permissões

| Perfil | Acesso |
|---|---|
| Consulta | Vê painel, detalhes e relatórios das empresas liberadas |
| Operador | O mesmo, e cadastra ou edita equipamentos dessas empresas |
| Administrador | Todas as empresas, agentes, tokens e Django Admin |

As empresas são liberadas em **Suporte > Configuração e acessos**, também para o perfil consulta.

## Credenciais

Cifradas com Fernet e chave derivada de `SECRET_KEY` por HKDF. Não aparecem em telas, auditoria ou logs. Mudar IP, porta ou protocolo exige digitar a credencial novamente. **Trocar `SECRET_KEY` torna as credenciais ilegíveis**; será preciso cadastrá-las outra vez.

O agente só as recebe se o administrador permitir, e apenas por HTTPS. Quem tiver esse token consegue lê-las: use contas somente leitura e revogue o token se o computador for perdido.

Variáveis de ambiente continuam aceitas no modo servidor, somente com os prefixos `NETCONTROL_` e `CRED_`.

## Disponibilidade

Disponibilidade = tempo respondendo ÷ tempo com coleta. Um equipamento está disponível se responder a ping, página de gerência ou API/SNMP. Cada coleta vale até a próxima, com limite de três intervalos (mínimo de 180 s). O tempo sem coleta aparece como cobertura e não entra na conta.

Falha apenas de credencial aparece como “Online · coleta falhou” e não conta como queda.

## Alertas

Incidentes entram em `/alerts/` e `/audit/`. Se os avisos por WhatsApp estiverem ativos em `/alerts/`, também geram mensagem:

- equipamento indisponível, após a segunda coleta seguida sem resposta;
- queda de link em porta marcada como crítica;
- latência acima do limite ou perda de 20% ou mais, em três coletas seguidas;
- agente sem contato há mais de 5 minutos.

Quedas repostas pela fila do agente entram no histórico sem gerar mensagem atrasada.

## Impressoras

Cadastre com **Tipo: Impressora** e protocolo SNMP (v2c ou v3). A coleta usa o padrão Printer-MIB (RFC 3805), sem depender da marca: toner e demais suprimentos, bandejas, contador total, estado, erros e mensagens do painel. Quando o fabricante não mede um nível, aparece “Disponível, sem medida”.

- Toner ou outro suprimento com 10% ou menos abre o incidente **Suprimento baixo**.
- Sem papel, papel atolado, porta aberta, sem toner, fora de linha ou assistência abre **Impressora precisa de atenção**.
- O aviso por WhatsApp sai na primeira coleta em que o problema já dura 5 minutos.
- Páginas de hoje e dos últimos 30 dias vêm da diferença do contador entre coletas.

Um intervalo de 300 segundos basta para impressoras. O agente local precisa ser da versão 1.1.0 ou mais recente.

## Aparelhos que não respondem a ping

Muitos roteadores domésticos ignoram ping e página pela porta WAN. Para eles use o protocolo **Visto pelo MikroTik** e informe o **MAC**: o aparelho fica online enquanto o MikroTik o vê na bridge ou na tabela ARP. Exige um MikroTik com RouterOS API coletado pelo servidor. Uma queda leva cerca de 5 minutos para aparecer, e não há latência nem perda. Se o MikroTik estiver sem coleta, o estado fica desconhecido.

## Relatório para o síndico

Em **Relatórios de rede > Relatório para o síndico**: escolha o período, escreva os serviços realizados e as solicitações, marque falsos alertas e gere o PDF. O texto digitado não fica gravado. Falso alerta sai da conta por inteiro (nem funcionando, nem parado) e o PDF informa quantos foram desconsiderados. Páginas impressas dependem das coletas guardadas (`NETCONTROL_RAW_DAYS`).

## Horário de funcionamento

Na edição do equipamento, informe quando ele deve estar ligado (ex.: PDV de segunda a sábado 09:00–23:00 e domingo 12:00–21:00). Fora do horário ele aparece como "Fora do horário", não abre ocorrência, não avisa e não entra na disponibilidade. Ao salvar, as horas com coletas guardadas são recalculadas.

## Conexões automáticas

A cada leitura das tabelas de MAC (MikroTik e switches por SNMP), cada equipamento é ligado à porta em que aparece. Sozinho na porta: "Detectada automaticamente". Com outros aparelhos na mesma porta: "Suposta", pois há algo no meio do caminho. Conexão cadastrada ou editada por uma pessoa tem prioridade. Remover uma conexão automática desliga a detecção naquele equipamento. Roteadores e switches entre si continuam manuais; cadastrar essas ligações melhora a detecção.

## Provedores de internet

Em **Provedores** informe o nome e o IP fixo de cada link. A cada coleta do MikroTik (RouterOS API) o GesTi procura esse IP nos endereços do roteador:

- **Conectado**: o IP está em uma interface ativa. "Saída de internet em uso" indica que há rota padrão ativa por ela.
- **Fora**: o IP já foi visto e sumiu, ou a interface caiu. Abre o incidente **Provedor de internet fora**; o aviso por WhatsApp sai na segunda coleta seguida.
- **IP não encontrado**: nunca foi visto no roteador; confira o número. Não gera aviso.

O IP precisa estar no próprio MikroTik. Se ele ficar no modem do provedor, use o endereço que o MikroTik recebe do modem. A verificação não detecta provedor conectado mas sem navegação. Se todos os links caírem, o aviso só sai quando a internet voltar; o painel continua acessível pela rede interna.

## Retenção

Coletas brutas: `NETCONTROL_RAW_DAYS` (padrão 35, mínimo 32). Consolidados por hora e por dia, usados nos relatórios, não são removidos.

## Conexões entre equipamentos

`/netcontrol/links/` registra qual porta está ligada em qual (operadores, nas empresas liberadas). O estado, a velocidade e o tráfego vêm da última coleta das portas informadas; o cadastro não altera os equipamentos. Cada porta aceita uma conexão, e dois cabos entre os mesmos equipamentos exigem portas diferentes. Os endereços antigos em `/admin/netcontrol/networklink/` abrem esta tela. O mapa também aparece no painel de rede.

## Servidor em nuvem (RDP)

O protocolo **Área de Trabalho Remota (RDP)** faz ping e o primeiro contato do RDP (porta 3389 por padrão), sem abrir sessão nem usar credencial. A disponibilidade segue a resposta do RDP; ping bloqueado não conta como falha. Endereços públicos aceitam somente este protocolo ou HTTP / ICMP. Se o próprio GesTi estiver sem internet, o estado fica desconhecido em vez de offline.

## Aplicativo Android (GesTi Rede)

`android/` tem o aplicativo: mostra `/netcontrol/` com navegação própria e consulta os incidentes a cada 15 minutos, com a sessão do usuário. O servidor reconhece `GesTiRede/` no User-Agent e troca o menu. O instalador assinado fica em `static/netcontrol/app/gesti-rede.apk` e é oferecido em `/netcontrol/app/`. Para uma versão nova: aumente `versionCode`, rode o workflow **GesTi Rede**, baixe o APK do branch `build/app-rede` e assine com a mesma chave, que não fica no repositório.

## Descoberta, impressoras, servidores e câmeras

- **Descoberta** (`/netcontrol/discovery/`): ARP, DHCP e vizinhos do MikroTik, lidos a cada 5 minutos pela RouterOS API. MAC aleatório (celulares) fica oculto. Registros sem contato por 30 dias são apagados. **Buscar na rede** pede a leitura na hora aos equipamentos coletados pelo servidor.
- **Porta de origem:** vem da tabela de MACs dos switches (SNMP) e das bridges do MikroTik, lida junto com a descoberta. Vale a porta com menos MACs, fora as usadas em **Conexões de rede** entre roteador e switches; cadastrar essas conexões melhora o resultado. Vários aparelhos na mesma porta indicam switch comum ou ponto de acesso no caminho.
- **Servidores:** o agente em `static/netcontrol/host/` envia CPU, memória e discos para `/api/v1/netcontrol/host/`. O token vale para um único servidor e não lê nada.
- **Câmeras, NVR e Access Points:** HTTP / ICMP com portas de serviço (ex.: 554).
- O incidente **Precisa de atenção** cobre disco com 90% ou mais e porta de serviço sem resposta, após duas leituras seguidas.
