# Process Definition Document (PDD) - ContaFacil BPO

## 1. Objetivo do Processo
Automatizar o ciclo de contas a pagar do ContaFacil BPO: validar lotes diários de pagamento, registrar lançamentos em aplicação desktop legada, coletar preços do catálogo de fornecedores, extrair dados de faturas em PDF com conversão cambial, enviar lançamentos idempotentes à API do ERP, aprovar faturas elegíveis no portal web dentro da alçada e consolidar o resumo final por e-mail.

## 2. Processo Atual (AS-IS)
Antes da automação, analistas realizavam manualmente as seguintes atividades:
1. **Lotes de pagamento:** abriam os CSVs (`lote_01.csv`, `lote_02.csv`, `lote_03.csv`) e conferiam manualmente CNPJs, formatação de valores, datas e limites de alçada/marketing contra a planilha `fornecedores.xlsx`, interrompendo o lote quando encontravam inconsistência crítica.
2. **ERP Desktop:** digitavam manualmente no sistema legado os pagamentos aprovados no lote, um a um, preenchendo campos e salvando.
3. **Catálogo:** navegavam página a página no catálogo web para consultar preços de referência por SKU.
4. **Faturas em PDF:** abriam cada PDF de fatura, copiavam número, documento, datas, valor e e-mail de contato, consultavam cotações de moeda estrangeira no navegador, calculavam o valor em BRL e montavam planilhas de controle, pendências e anomalias.
5. **ERP API / Portal Web:** lançavam faturas no sistema e acessavam o portal de pendências para aprovar itens dentro da alçada, selecionando centro de custo, preenchendo observação e salvando comprovantes.
6. **Fechamento:** compilavam números de lote, faturas, ERP e portal em um resumo e enviavam por e-mail ao gestor com o relatório em anexo.

## 3. Processo Automatizado (TO-BE)
O robô em Python organiza a execução em módulos independentes acionados via `main.py`:
- **`lote` (`modules/lote.py`):** lê os lotes, valida CNPJ e valores, aplica `LIMITE_ALCADA` e `LIMITE_MARKETING`, interrompe o lote em `ERRO_CRITICO` marcando as linhas seguintes como `NAO_PROCESSADO` e gera `saida/lote_resultado.csv`.
- **`desktop` (`modules/desktop.py`):** localiza/ativa `"ERP Legado - Contas a Pagar"`, captura evidências antes e depois, digita os itens `APROVADO` via `PyAutoGUI` (`TAB` + `ENTER`) com valor no formato `1234,56` e registra o total lançado.
- **`catalogo` (`modules/catalogo.py`):** raspa as páginas do catálogo respeitando o atraso configurado e gera `saida/catalogo.csv` ordenado por SKU.
- **`faturas` (`modules/faturas.py`):** lê os PDFs em `dados/faturas/`, extrai campos por regex, busca cotações em paralelo, calcula `valor_brl`, classifica pendências e anomalias e gera `saida/relatorio_faturas.xlsx` (`faturas`, `pendencias`, `resumo_fornecedor`, `anomalias`).
- **`erp` (`modules/erp.py`):** lê a aba `faturas`, envia em paralelo (`queue.Queue` + worker threads) com `Idempotency-Key`, aplica backoff exponencial apenas em `HTTP 503` ou falha de rede, trata `HTTP 409` como `JA_LANCADO`, grava `estado/estado.json` e gera `saida/lancamentos_erp.csv`.
- **`portal` (`modules/portal.py`):** autentica no portal via Selenium Edge, extrai `saida/portal_pendencias.csv`, marca itens acima de `LIMITE_ALCADA` como `AGUARDANDO_HUMANO` (com centro de custo e protocolo vazios), aprova itens elegíveis em `aprovar.html` (selecionando centro de custo após carregamento das opções, preenchendo observação no `iframe`, confirmando alerta e capturando protocolo na aba de comprovante), atualiza `estado/estado.json` e gera `saida/portal_aprovacoes.csv`.
- **`email` (`modules/email.py`):** consolida métricas das etapas, anexa `saida/relatorio_faturas.xlsx`, envia via SMTP quando configurado e salva `saida/resumo_execucao.txt`.

## 4. Matriz de Viabilidade por Etapa

| Etapa | Regras Claras | Dados Estruturados | Volume / Repetição | Estabilidade | Decisão e Justificativa |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Lote** | Altas (CNPJ, valor, alçada, `ERRO_CRITICO`) | Alta (CSVs e Excel) | Recorrente por lote | Alta | **Automatizar:** regras objetivas e determinísticas, com ganho direto de velocidade e zero erro de digitação. |
| **Desktop** | Médias a altas (ordem de campos e formato) | Média (depende de janela ativa e foco) | Recorrente nos aprovados | Média | **Automatizar com cautela:** exige janela aberta e foco estável; falha de forma segura sem digitar se a janela não existir. |
| **Catálogo** | Altas (estrutura HTML paginada e SKU) | Média a alta (HTML web) | Periódica | Alta | **Automatizar:** coleta repetitiva e paginada com controle de intervalo entre requisições. |
| **Faturas** | Médias (regex, datas, moeda, fornecedor) | Baixa a média (PDFs e texto variado) | Recorrente por ciclo | Média | **Automatizar com triagem:** PDFs com campos faltantes, ilegíveis ou fornecedor ausente vão para `pendencias` para revisão humana. |
| **ERP API** | Altas (payload, códigos HTTP, idempotência) | Alta (JSON e Excel) | Recorrente | Alta | **Automatizar:** ideal para fila, concorrência controlada, retry em `503`/rede e chave de idempotência. |
| **Portal Web** | Altas (alçada e fluxo de aprovação) | Média (tabelas HTML, `select`, `iframe`, nova aba) | Recorrente | Média | **Automatizar com alçada:** itens acima do limite vão para `AGUARDANDO_HUMANO` por governança. |
| **E-mail** | Altas (consolidação e anexo) | Alta (CSVs/XLSX gerados) | Ao final de cada ciclo | Alta | **Automatizar:** resumo padronizado e anexo automático eliminam esquecimentos e erros manuais. |

## 5. Sistemas e Credenciais por Etapa
- **Lote & Faturas:** arquivos locais em `dados/` (`lotes/*.csv`, `fornecedores.xlsx`, `faturas/*.pdf`) e API externa de cotação (`COTACAO_BASE_URL`); sem credencial de usuário.
- **Desktop:** aplicação local `erp_desktop.py` (`ERP Legado - Contas a Pagar`) controlada via `PyAutoGUI`; sem credencial no módulo.
- **Catálogo:** endpoint web do catálogo (`CATALOGO_BASE_URL` / `http://localhost:8000/catalogo/`); sem autenticação.
- **ERP API:** `ERP_API_URL` autenticado por `ERP_API_TOKEN` (`Authorization: Bearer ...`) e identificação `SEU_RA`.
- **Portal Web:** `PORTAL_LOGIN_URL` autenticado com `PORTAL_USUARIO` e `PORTAL_SENHA`.
- **E-mail:** servidor SMTP (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USE_TLS`) autenticado com `SMTP_USUARIO` e `SMTP_SENHA`, remetente `EMAIL_REMETENTE` e destinatário `EMAIL_DESTINATARIO`.

## 6. Controles, Riscos e Contingências
- **Definição do limite de alçada:** `LIMITE_ALCADA` (e `LIMITE_MARKETING`) é definido por diretriz de governança/gestão financeira e configurado via variáveis de ambiente (`.env` / `Config`), evitando alteração arbitrária no código por execução.
- **Segregação de funções:** o robô separa lançamento/triagem de itens acima da alçada (`AUDITORIA` no lote e `AGUARDANDO_HUMANO` no portal) para que valores elevados exijam validação humana antes da liquidação final.
- **Duplicidade e reprocessamento:** o ERP utiliza `Idempotency-Key` (`{SEU_RA}:{numero}`), trata `HTTP 409` como `JA_LANCADO` e persiste o histórico em `estado/estado.json`; o portal também registra faturas já aprovadas em `estado/estado.json`.
- **Interrupção no meio da execução:** em lote, `ERRO_CRITICO` interrompe o lote atual e marca o restante como `NAO_PROCESSADO` sem derrubar os demais lotes; no fluxo `tudo`, a falha em uma etapa retorna código diferente de zero e registra no log.
- **Divergência entre `estado/estado.json` e o sistema:** se `estado.json` ficar desatualizado ou divergente do estado real do ERP/portal/servidor (por exemplo, após reset do ambiente de testes), a execução pode ser reiniciada de forma limpa com `--limpar-estado` (e reset do servidor de testes quando aplicável) para ressincronizar o estado local com o ambiente.