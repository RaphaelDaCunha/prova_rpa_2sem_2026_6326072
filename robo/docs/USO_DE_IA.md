# Registro de Uso de IA - ContaFacil BPO

## Como a IA Foi Utilizada
- Apoio na revisão estrutural dos módulos em Python (`lote`, `catalogo`, `faturas`, `erp`, `portal`, `email`, `desktop` e `config`).
- Alinhamento de formatos de saída (`CSV` e `XLSX`), regras de idempotência (`estado/estado.json`), concorrência com `queue.Queue`/`threading` e automação web com Selenium.
- Elaboração de documentação técnica (`README.md`, `PDD.md`) e organização dos comandos de teste (`pytest`).

## Validação e Revisão Humana
- Todos os trechos gerados foram revisados e testados no ambiente local (`.venv`), verificando logs, arquivos gerados em `saida/`, persistência em `estado/` e execução dos testes automatizados.
- Credenciais reais e dados sensíveis não são versionados em `.env.example` nem no código-fonte.