# ContaFacil BPO - Automação de Contas a Pagar (RPA)

Robô em Python para validação de lotes de pagamento, automação desktop via `PyAutoGUI`, raspagem de catálogo, extração de faturas em PDF com conversão cambial, lançamento idempotente na API do ERP, aprovação de pendências no portal web via Selenium e emissão de resumo consolidado.

## Arquitetura e Fluxo

```text
dados/lotes/*.csv + dados/fornecedores.xlsx
  -> lote.py -> saida/lote_resultado.csv
  -> catalogo.py -> saida/catalogo.csv
  -> faturas.py -> saida/relatorio_faturas.xlsx
  -> erp.py -> saida/lancamentos_erp.csv + estado/estado.json
  -> portal.py -> saida/portal_pendencias.csv + saida/portal_aprovacoes.csv + estado/estado.json
  -> email.py -> saida/resumo_execucao.txt (e envio SMTP com relatorio_faturas.xlsx)

Etapa desktop (executada com o app desktop aberto):
  saida/lote_resultado.csv -> desktop.py -> saida/evidencias/
```

## Configuração e Execução

1. Crie/ative o ambiente virtual e instale as dependências:
   ```cmd
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Copie `.env.example` para `.env` e preencha as variáveis da sua execução.
3. Comandos disponíveis:
   ```cmd
   python main.py
   python main.py config
   python main.py lote
   python main.py desktop
   python main.py catalogo
   python main.py faturas
   python main.py erp
   python main.py portal
   python main.py email
   python main.py tudo
   python main.py tudo --limpar-estado
   ```
4. Testes unitários:
   ```cmd
   python -m pytest -v
   ```

## Decisões Técnicas e Limitações

### Decisões Técnicas
1. **Concorrência no ERP com `queue.Queue` + worker threads em vez de `ThreadPoolExecutor` ou execução puramente sequencial:** a fila explícita facilita o controle de tarefas pendentes (`task_done()`/`join()`), o isolamento por thread e o registro thread-safe do progresso, evitando chamadas síncronas lentas uma a uma sem introduzir complexidade de processos múltiplos.
2. **Idempotência persistida em `estado/estado.json` além da chave HTTP em vez de depender apenas do `HTTP 409` do servidor:** evita disparos desnecessários à API e reaprovações no portal em reexecuções; a alternativa de confiar só no servidor geraria tráfego repetido e não protegeria o fluxo do portal.
3. **Retry com backoff exponencial restrito a `HTTP 503` e falhas de rede em vez de repetir qualquer erro `4xx`/`5xx`:** erros de requisição/negócio (`400`, `404`, `422`) não se resolvem com nova tentativa imediata e só atrasariam o lote; o backoff exponencial reduz contenção em indisponibilidades temporárias.
4. **Aguardar opções válidas do `<select>` (sem `"Carregando..."`) e mapear categorias para `CC-100`–`CC-500` no portal em vez de selecionar imediatamente a primeira opção disponível:** evita race condition no carregamento assíncrono do formulário e garante centro de custo consistente em `portal_aprovacoes.csv`.
5. **Manter `desktop` fora da sequência automática de `tudo` (executável via `python main.py desktop` ou menu) em vez de forçá-lo dentro de `tudo`:** a automação desktop depende de janela GUI ativa (`ERP Legado - Contas a Pagar`); incluí-la em `tudo` faria o pipeline headless/CLI falhar quando a janela desktop não estivesse aberta.

### Limitações Conhecidas e Como Corrigir
1. **Extração de PDFs baseada em texto e regex sem OCR para PDFs digitalizados/imagem:** arquivos digitalizados sem camada de texto ou com layout muito fora do padrão caem em `ARQUIVO_ILEGIVEL` ou `CAMPO_AUSENTE`. **Como corrigir:** adicionar fallback de OCR (ex.: `pytesseract` + renderização de páginas) quando `extract_text()` retornar vazio e ampliar regras/heurísticas de layout.
2. **Automação desktop dependente de foco de janela e sequência de `TAB`:** alterações na ordem dos campos da tela desktop ou perda de foco durante a digitação podem deslocar valores entre campos. **Como corrigir:** validar o título/posição da janela antes de cada bloco, usar atalhos/seleção de campo mais resilientes quando disponível e revisar os screenshots `desktop_antes_*` e `desktop_depois_*`.