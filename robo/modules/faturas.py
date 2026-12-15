from __future__ import annotations

import asyncio
import csv
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import openpyxl
import requests
from pypdf import PdfReader

from config import Config
from modules.logger import setup_logger
from modules.lote import limpar_texto, normalizar_data

COLUNAS_FATURAS = [
    "numero",
    "documento",
    "razao_social",
    "categoria",
    "emissao",
    "vencimento",
    "moeda",
    "valor_original",
    "cotacao",
    "valor_brl",
    "email_contato",
    "arquivo",
]
COLUNAS_PENDENCIAS = ["arquivo", "motivo"]
COLUNAS_RESUMO_FORNECEDOR = ["razao_social", "qtd_faturas", "total_brl"]
COLUNAS_ANOMALIAS = ["arquivo", "numero", "tipo", "detalhe"]


def _formatar_cnpj(digitos: str) -> str:
    return f"{digitos[:2]}.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-{digitos[12:]}"


def _normalizar_documento(bruto: Any) -> str:
    if bruto is None:
        return ""
    texto = limpar_texto(bruto)
    if not texto:
        return ""
    digitos = re.sub(r"\D", "", texto)
    if len(digitos) == 14:
        if len(set(digitos)) == 1:
            return ""
        return _formatar_cnpj(digitos)
    return texto.upper()


def _parse_numero_moeda(bruto: Any, moeda: str = "BRL") -> float | None:
    if bruto is None:
        return None
    if isinstance(bruto, (int, float)):
        val = float(bruto)
        return round(val, 2) if val > 0 else None

    texto = str(bruto).strip()
    if not texto:
        return None

    limpo = re.sub(
        r"(?i)\b(total|valor|liquido|líquido|bruto|usd|us\$|eur|brl|r\$)\b|[$€]",
        " ",
        texto,
    )
    limpo = re.sub(r"[^\d.,-]", "", limpo).strip()
    if not limpo or limpo in {"-", ".", ","}:
        return None

    if "." in limpo and "," in limpo:
        if limpo.rfind(".") > limpo.rfind(","):
            normalizado = limpo.replace(",", "")
        else:
            normalizado = limpo.replace(".", "").replace(",", ".")
    elif "," in limpo:
        partes = limpo.split(",")
        if len(partes) == 2 and len(partes[1]) == 2:
            normalizado = f"{partes[0].replace('.', '')}.{partes[1]}"
        elif len(partes) == 2 and len(partes[1]) == 3 and moeda.upper() in {"USD", "EUR"} and len(partes[0]) <= 3:
            normalizado = f"{partes[0]}{partes[1]}"
        else:
            normalizado = limpo.replace(",", ".")
    elif "." in limpo:
        partes = limpo.split(".")
        if moeda.upper() in {"USD", "EUR"}:
            if len(partes) > 2:
                normalizado = "".join(partes[:-1]) + "." + partes[-1]
            else:
                normalizado = limpo
        else:
            if len(partes) == 2 and len(partes[1]) == 3 and len(partes[0]) <= 3:
                normalizado = f"{partes[0]}{partes[1]}"
            elif len(partes) > 2:
                normalizado = "".join(partes)
            else:
                normalizado = limpo
    else:
        normalizado = limpo

    try:
        valor = float(normalizado)
    except ValueError:
        return None

    if valor != valor or valor <= 0:
        return None
    return round(valor, 2)


def _detectar_moeda(texto: str) -> str:
    t = texto.upper()
    if "EUR" in t or "€" in texto:
        return "EUR"
    if "USD" in t or "US$" in t or re.search(r"(?<![A-Z0-9R])\$(?!\s*BRL)", t):
        return "USD"
    return "BRL"


def _mascarar_email(email: str) -> str:
    email = limpar_texto(email)
    if "@" not in email:
        return email
    user, domain = email.split("@", 1)
    prefixo = (user[:1] if len(user) <= 3 else user[:3]) + "***"
    return f"{prefixo}@{domain}"


def _carregar_fornecedores(fornecedores_path: Path) -> dict[str, dict[str, str]]:
    mapa: dict[str, dict[str, str]] = {}
    if not fornecedores_path.exists() or not fornecedores_path.is_file():
        return mapa

    wb = openpyxl.load_workbook(fornecedores_path, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return mapa
        headers = [limpar_texto(h).lower() for h in rows[0]]
        for r in rows[1:]:
            if not r:
                continue
            item = {
                headers[i]: limpar_texto(r[i])
                for i in range(min(len(headers), len(r)))
                if headers[i]
            }
            doc_raw = item.get("documento") or item.get("cnpj") or ""
            doc_norm = _normalizar_documento(doc_raw)
            if doc_norm:
                mapa[doc_norm] = item
    finally:
        wb.close()
    return mapa


def _extrair_texto_pdf(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    partes: list[str] = []
    for page in reader.pages:
        txt = page.extract_text() or ""
        if txt.strip():
            partes.append(txt)
    return "\n".join(partes).strip()


def _extrair_campos_fatura(texto: str, moeda: str) -> tuple[dict[str, Any], list[str]]:
    faltantes: list[str] = []

    m_nf = re.search(r"\b(NF[-_ ]?\d{4}[-_ ]?\d{3,6})\b", texto, re.IGNORECASE)
    numero = m_nf.group(1).upper().replace("_", "-").replace(" ", "-") if m_nf else ""
    if not numero:
        faltantes.append("numero")

    documento = ""
    for m_cnpj in re.finditer(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b", texto):
        cand = _normalizar_documento(m_cnpj.group(0))
        if cand:
            documento = cand
            break

    if not documento:
        m_sup_id = re.search(r"(?i)\bsupplier\s*id\s*[:#-]?\s*(\d{14})\b", texto)
        if m_sup_id:
            documento = _normalizar_documento(m_sup_id.group(1))

    if not documento:
        m_tax_id = re.search(r"(?i)\btax\s*id\s*[:#-]?\s*([A-Z0-9_-]{4,25})\b", texto)
        if m_tax_id:
            documento = _normalizar_documento(m_tax_id.group(1))

    if not documento:
        faltantes.append("documento")

    emissao = ""
    vencimento = ""
    for linha in texto.splitlines():
        if re.search(r"vencimento|venc\.|due\s*date|\bdue\b", linha, re.IGNORECASE):
            m_dt_v = re.search(r"\b(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})\b", linha)
            if m_dt_v and not vencimento:
                vencimento = normalizar_data(m_dt_v.group(1)) or ""
        if re.search(r"emiss[ãa]o|data\s+de\s+emiss[ãa]o|issue|\bdate\b", linha, re.IGNORECASE):
            m_dt_e = re.search(r"\b(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})\b", linha)
            if m_dt_e and not emissao:
                emissao = normalizar_data(m_dt_e.group(1)) or ""

    if not emissao:
        m_dt_any = re.search(r"\b(\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})\b", texto)
        if m_dt_any:
            emissao = normalizar_data(m_dt_any.group(1)) or ""

    m_email = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", texto)
    email_contato = m_email.group(0).strip() if m_email else ""

    valor_original: float | None = None
    padroes_valor = [
        r"(?im)^(?:total|valor\s*(?:total|l[íi]quido|da\s*fatura|fatura)?|amount\s*due|amount)\s*[:=]?\s*(?:R\$|US\$|USD|EUR|€)?\s*([0-9][0-9.,]*)",
        r"(?i)(?:R\$|US\$|USD|EUR|€)\s*([0-9][0-9.,]*)",
        r"(?i)([0-9][0-9.,]*)\s*(?:USD|EUR|BRL|€)",
    ]
    for pat in padroes_valor:
        for m_val in re.finditer(pat, texto):
            candidato_str = m_val.group(1) if m_val.lastindex else m_val.group(0)
            val_num = _parse_numero_moeda(candidato_str, moeda=moeda)
            if val_num is not None:
                valor_original = val_num
                break
        if valor_original is not None:
            break

    if valor_original is None:
        faltantes.append("valor_original")

    dados = {
        "numero": numero,
        "documento": documento,
        "emissao": emissao,
        "vencimento": vencimento,
        "moeda": moeda,
        "valor_original": valor_original,
        "email_contato": email_contato,
    }
    return dados, faltantes


def _data_para_tupla(data_br: str) -> tuple[int, int, int] | None:
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", limpar_texto(data_br))
    if not m:
        return None
    dia, mes, ano = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return (ano, mes, dia)


def _montar_url_cotacao(cfg: Config, moeda: str) -> str:
    par = f"{moeda.upper()}-BRL"
    base = limpar_texto(getattr(cfg, "cotacao_base_url", ""))
    if base:
        if "{par}" in base or "{moeda}" in base:
            return base.replace("{par}", par).replace("{moeda}", moeda.upper())
        if par in base.upper():
            return base
        return f"{base.rstrip('/')}/{par}"

    parsed = urlparse(cfg.erp_api_url)
    host = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else "http://localhost:8000"
    return f"{host}/api/cotacao/{par}"


def _buscar_cotacao_sync(url: str, moeda: str, timeout: float, logger: Any) -> tuple[str, float]:
    if moeda.upper() == "BRL":
        return "BRL", 1.0
    try:
        resp = requests.get(url, timeout=max(timeout, 5.0))
        resp.raise_for_status()
        payload = resp.json() if "application/json" in (resp.headers.get("Content-Type") or "") else {}
        if isinstance(payload, dict):
            for chave in ("cotacao", "taxa", "valor", "bid", "preco", "rate"):
                if chave in payload:
                    val = _parse_numero_moeda(payload[chave], moeda="BRL")
                    if val is not None:
                        return moeda.upper(), val
            for _, v in payload.items():
                if isinstance(v, dict) and "bid" in v:
                    val = _parse_numero_moeda(v["bid"], moeda="BRL")
                    if val is not None:
                        return moeda.upper(), val
                val = _parse_numero_moeda(v, moeda="BRL")
                if val is not None:
                    return moeda.upper(), val
        val_txt = _parse_numero_moeda(resp.text, moeda="BRL")
        if val_txt is not None:
            return moeda.upper(), val_txt
    except Exception as exc:
        logger.warning("Falha ao consultar cotação de %s em '%s': %s", moeda.upper(), url, exc)
    return moeda.upper(), 1.0


async def _obter_cotacoes_async(moedas: set[str], cfg: Config, logger: Any) -> dict[str, float]:
    loop = asyncio.get_running_loop()
    cotacoes: dict[str, float] = {"BRL": 1.0}
    externas = [m.upper() for m in sorted(moedas) if m.upper() != "BRL"]
    if not externas:
        return cotacoes

    tarefas = [
        loop.run_in_executor(
            None,
            _buscar_cotacao_sync,
            _montar_url_cotacao(cfg, m),
            m,
            cfg.timeout_segundos,
            logger,
        )
        for m in externas
    ]
    resultados = await asyncio.gather(*tarefas, return_exceptions=True)
    for res in resultados:
        if isinstance(res, tuple) and len(res) == 2:
            moeda, taxa = res
            cotacoes[moeda] = taxa
    return cotacoes


def _obter_cotacoes_paralelo(moedas: set[str], cfg: Config, logger: Any) -> dict[str, float]:
    try:
        return asyncio.run(_obter_cotacoes_async(moedas, cfg, logger))
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_obter_cotacoes_async(moedas, cfg, logger))
        finally:
            loop.close()


def _gravar_csv(caminho: Path, colunas: list[str], linhas: list[list[Any]]) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with caminho.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, delimiter=",")
        writer.writerow(colunas)
        writer.writerows(linhas)


def processar_faturas(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    faturas_dir = cfg.dados_dir / "faturas"
    fornecedores_path = cfg.dados_dir / "fornecedores.xlsx"
    saida_xlsx = cfg.saida_dir / "relatorio_faturas.xlsx"

    if not faturas_dir.exists() or not faturas_dir.is_dir():
        logger.error("Diretório de faturas não encontrado: %s", faturas_dir)
        return 1

    pdfs = sorted(faturas_dir.glob("*.pdf"), key=lambda p: p.name.lower())
    logger.info("Encontrados %d arquivo(s) PDF em '%s'.", len(pdfs), faturas_dir)

    fornecedores = _carregar_fornecedores(fornecedores_path)

    extraidas: list[dict[str, Any]] = []
    pendencias: list[list[str]] = []
    anomalias: list[list[str]] = []
    moedas_detectadas: set[str] = {"BRL"}

    for pdf_path in pdfs:
        try:
            texto = _extrair_texto_pdf(pdf_path)
        except Exception as exc:
            logger.warning("Arquivo '%s' ilegível ou com erro de leitura: %s", pdf_path.name, exc)
            pendencias.append([pdf_path.name, "ARQUIVO_ILEGIVEL"])
            continue

        if not texto:
            logger.warning("Arquivo '%s' ilegível ou sem texto extraível.", pdf_path.name)
            pendencias.append([pdf_path.name, "ARQUIVO_ILEGIVEL"])
            continue

        moeda = _detectar_moeda(texto)
        campos, faltantes = _extrair_campos_fatura(texto, moeda=moeda)

        if faltantes:
            for campo in faltantes:
                motivo = f"CAMPO_AUSENTE:{campo}"
                logger.warning("Arquivo '%s' com pendência (%s).", pdf_path.name, motivo)
                pendencias.append([pdf_path.name, motivo])
            continue

        doc_id = campos["documento"]
        fornecedor_info = fornecedores.get(doc_id)
        if not fornecedor_info:
            logger.warning(
                "Documento '%s' em '%s' não encontrado no cadastro de fornecedores.",
                doc_id,
                pdf_path.name,
            )
            pendencias.append([pdf_path.name, "FORNECEDOR_NAO_CADASTRADO"])
            continue

        razao_social = (
            fornecedor_info.get("razao_social")
            or fornecedor_info.get("fornecedor")
            or fornecedor_info.get("nome")
            or doc_id
        )
        categoria = fornecedor_info.get("categoria") or ""
        email_contato = campos["email_contato"] or fornecedor_info.get("email") or ""
        moedas_detectadas.add(moeda)

        extraidas.append(
            {
                "arquivo": pdf_path.name,
                "numero": campos["numero"],
                "documento": doc_id,
                "razao_social": razao_social,
                "categoria": categoria,
                "emissao": campos["emissao"],
                "vencimento": campos["vencimento"],
                "moeda": moeda,
                "valor_original": campos["valor_original"],
                "email_contato": email_contato,
            }
        )
        logger.info(
            "Fatura extraída: arquivo=%s | nf=%s | moeda=%s | email=%s",
            pdf_path.name,
            campos["numero"],
            moeda,
            _mascarar_email(email_contato),
        )

    t0 = time.perf_counter()
    cotacoes = _obter_cotacoes_paralelo(moedas_detectadas, cfg, logger)
    elapsed = time.perf_counter() - t0
    logger.info("Cotações (%s) obtidas em paralelo em %.2fs.", cotacoes, elapsed)

    contagem_numeros: dict[str, int] = defaultdict(int)
    for item in extraidas:
        contagem_numeros[item["numero"]] += 1

    faturas_rows: list[list[Any]] = []
    resumo_fornecedor: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"razao_social": "", "qtd_faturas": 0, "total_brl": 0.0}
    )

    for item in extraidas:
        moeda = item["moeda"]
        val_orig = float(item["valor_original"])
        cotacao = float(cotacoes.get(moeda, 1.0))
        valor_brl = round(val_orig * cotacao, 2)

        if valor_brl <= 0:
            anomalias.append(
                [item["arquivo"], item["numero"], "VALOR_BRL_INVALIDO", f"valor_brl={valor_brl:.2f}"]
            )
            continue

        if contagem_numeros[item["numero"]] > 1:
            anomalias.append(
                [
                    item["arquivo"],
                    item["numero"],
                    "NUMERO_DUPLICADO",
                    f"Número {item['numero']} aparece {contagem_numeros[item['numero']]} vezes",
                ]
            )

        dt_emissao = _data_para_tupla(item["emissao"])
        dt_vencimento = _data_para_tupla(item["vencimento"])
        if dt_emissao and dt_vencimento and dt_vencimento < dt_emissao:
            anomalias.append(
                [
                    item["arquivo"],
                    item["numero"],
                    "VENCIMENTO_ANTES_EMISSAO",
                    f"Vencimento {item['vencimento']} anterior à emissão {item['emissao']}",
                ]
            )

        if valor_brl > cfg.limite_alcada:
            anomalias.append(
                [
                    item["arquivo"],
                    item["numero"],
                    "VALOR_ACIMA_ALCADA",
                    f"valor_brl={valor_brl:.2f} excede limite_alcada={cfg.limite_alcada:.2f}",
                ]
            )

        faturas_rows.append(
            [
                item["numero"],
                item["documento"],
                item["razao_social"],
                item["categoria"],
                item["emissao"],
                item["vencimento"],
                moeda,
                round(val_orig, 2),
                cotacao,
                valor_brl,
                item["email_contato"],
                item["arquivo"],
            ]
        )

        razao = item["razao_social"]
        resumo_fornecedor[razao]["razao_social"] = razao
        resumo_fornecedor[razao]["qtd_faturas"] += 1
        resumo_fornecedor[razao]["total_brl"] = round(
            resumo_fornecedor[razao]["total_brl"] + valor_brl, 2
        )

    faturas_rows.sort(key=lambda r: str(r[0]))
    pendencias.sort(key=lambda r: (str(r[0]), str(r[1])))
    anomalias.sort(key=lambda r: (str(r[0]), str(r[2]), str(r[1])))
    resumo_rows = [
        [info["razao_social"], info["qtd_faturas"], info["total_brl"]]
        for info in sorted(
            resumo_fornecedor.values(),
            key=lambda x: (-float(x["total_brl"]), str(x["razao_social"])),
        )
    ]

    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    try:
        ws_faturas = wb.active
        ws_faturas.title = "faturas"
        ws_faturas.append(COLUNAS_FATURAS)
        for r in faturas_rows:
            ws_faturas.append(r)

        ws_pend = wb.create_sheet(title="pendencias")
        ws_pend.append(COLUNAS_PENDENCIAS)
        for r in pendencias:
            ws_pend.append(r)

        ws_res = wb.create_sheet(title="resumo_fornecedor")
        ws_res.append(COLUNAS_RESUMO_FORNECEDOR)
        for r in resumo_rows:
            ws_res.append(r)

        ws_anom = wb.create_sheet(title="anomalias")
        ws_anom.append(COLUNAS_ANOMALIAS)
        for r in anomalias:
            ws_anom.append(r)

        wb.save(saida_xlsx)
    finally:
        wb.close()

    _gravar_csv(cfg.saida_dir / "faturas_pendencias.csv", COLUNAS_PENDENCIAS, pendencias)
    _gravar_csv(cfg.saida_dir / "faturas_resumo_fornecedor.csv", COLUNAS_RESUMO_FORNECEDOR, resumo_rows)
    _gravar_csv(cfg.saida_dir / "faturas_anomalias.csv", COLUNAS_ANOMALIAS, anomalias)

    logger.info(
        "Relatório '%s' salvo (%d faturas, %d pendências, %d anomalias).",
        saida_xlsx.name,
        len(faturas_rows),
        len(pendencias),
        len(anomalias),
    )
    return 0