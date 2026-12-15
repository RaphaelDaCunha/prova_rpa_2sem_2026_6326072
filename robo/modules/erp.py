from __future__ import annotations

import csv
import json
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import requests

from config import Config
from modules.logger import setup_logger
from modules.lote import limpar_texto, normalizar_data, normalizar_valor

COLUNAS_ERP_CSV = ["numero", "status", "id_erp", "tentativas"]
STATUS_RETRY_PERMITIDOS = {503}


def _carregar_estado_erp(estado_path: Path, legado_path: Path | None = None) -> dict[str, dict[str, Any]]:
    for caminho in [estado_path, legado_path]:
        if caminho is None or not caminho.exists() or not caminho.is_file():
            continue
        try:
            raw = json.loads(caminho.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "erp" in raw and isinstance(raw["erp"], dict):
                    return dict(raw["erp"])
                if "lancamentos" in raw and isinstance(raw["lancamentos"], dict):
                    return dict(raw["lancamentos"])
        except Exception:
            continue
    return {}


def _salvar_estado_erp(estado_path: Path, erp_estado: dict[str, dict[str, Any]]) -> None:
    estado_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if estado_path.exists() and estado_path.is_file():
        try:
            loaded = json.loads(estado_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["erp"] = erp_estado
    estado_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _ler_aba_faturas(xlsx_path: Path) -> list[dict[str, Any]]:
    if not xlsx_path.exists() or not xlsx_path.is_file():
        raise FileNotFoundError(f"Arquivo de faturas não encontrado: {xlsx_path}")

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        if "faturas" not in wb.sheetnames:
            raise ValueError(f"Aba 'faturas' não encontrada em '{xlsx_path}'.")
        ws = wb["faturas"]
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []

        headers = [limpar_texto(h).lower() for h in rows[0]]
        registros: list[dict[str, Any]] = []
        for row in rows[1:]:
            if not row or all(cell is None or limpar_texto(cell) == "" for cell in row):
                continue
            item = {headers[i]: row[i] for i in range(min(len(headers), len(row)))}
            registros.append(item)
        return registros
    finally:
        wb.close()


def _formatar_data_br(data_raw: Any) -> str:
    if isinstance(data_raw, datetime):
        return data_raw.strftime("%d/%m/%Y")
    texto = limpar_texto(data_raw)
    norm = normalizar_data(texto)
    return norm if norm else texto


def _extrair_id_erp(resp: requests.Response, numero: str) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            for chave in ("id_erp", "id", "lancamento_id", "protocolo", "codigo"):
                val = body.get(chave)
                if val is not None and limpar_texto(val):
                    return limpar_texto(val)
    except Exception:
        pass
    txt = limpar_texto(resp.text)
    if txt and len(txt) <= 80 and not txt.startswith("{"):
        return txt
    return f"ERP-{numero}"


def _obter_numero_fatura(fatura: dict[str, Any]) -> str:
    return limpar_texto(
        fatura.get("numero")
        or fatura.get("numero_nf")
        or fatura.get("nf")
        or fatura.get("fatura")
        or ""
    ).upper()


def _montar_payload(fatura: dict[str, Any], seu_ra: str) -> tuple[str, dict[str, Any]]:
    numero = _obter_numero_fatura(fatura)
    documento = limpar_texto(
        fatura.get("documento") or fatura.get("cnpj") or fatura.get("fornecedor_cnpj") or ""
    )
    digitos_doc = re.sub(r"\D", "", documento)
    razao_social = limpar_texto(
        fatura.get("razao_social") or fatura.get("fornecedor") or fatura.get("nome") or ""
    )
    categoria = limpar_texto(fatura.get("categoria") or fatura.get("centro_custo") or "")
    emissao_br = _formatar_data_br(fatura.get("emissao") or fatura.get("data_emissao"))
    vencimento_br = _formatar_data_br(fatura.get("vencimento") or fatura.get("data_vencimento"))
    moeda = (limpar_texto(fatura.get("moeda")) or "BRL").upper()

    valor_orig = normalizar_valor(fatura.get("valor_original"))
    cotacao = normalizar_valor(fatura.get("cotacao"))
    valor_brl = normalizar_valor(fatura.get("valor_brl"))

    if valor_orig is None:
        valor_orig = 0.0
    if cotacao is None or cotacao <= 0:
        cotacao = 1.0
    if valor_brl is None:
        valor_brl = round(valor_orig * cotacao, 2)

    chave_idempotencia = f"{seu_ra}:{numero}" if seu_ra else numero

    payload: dict[str, Any] = {
        "numero": numero,
        "numero_nf": numero,
        "numero_nota": numero,
        "documento": documento,
        "cnpj": digitos_doc if len(digitos_doc) == 14 else "",
        "fornecedor": razao_social,
        "razao_social": razao_social,
        "categoria": categoria,
        "emissao": emissao_br,
        "data_emissao": emissao_br,
        "vencimento": vencimento_br,
        "moeda": moeda,
        "valor_original": round(float(valor_orig), 2),
        "cotacao": round(float(cotacao), 4),
        "valor_brl": round(float(valor_brl), 2),
        "valor": round(float(valor_brl), 2),
        "ra": seu_ra,
        "idempotency_key": chave_idempotencia,
    }
    return chave_idempotencia, payload


def _enviar_com_backoff(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float,
    max_retries: int,
    logger: Any,
) -> tuple[str, str, int, int | None, str]:
    max_tentativas = max(1, int(max_retries))
    ultimo_erro = ""
    ultimo_status: int | None = None
    numero = str(payload.get("numero") or "")

    for tentativa in range(1, max_tentativas + 1):
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
            ultimo_status = resp.status_code

            if 200 <= resp.status_code < 300:
                id_erp = _extrair_id_erp(resp, numero)
                return "LANCADO", id_erp, tentativa, resp.status_code, ""

            if resp.status_code == 409:
                id_erp = _extrair_id_erp(resp, numero)
                return "JA_LANCADO", id_erp, tentativa, resp.status_code, ""

            ultimo_erro = f"HTTP {resp.status_code}: {resp.text.strip()[:200]}"
            pode_tentar_novamente = (resp.status_code in STATUS_RETRY_PERMITIDOS) and (tentativa < max_tentativas)
            if pode_tentar_novamente:
                espera = min(0.5 * (2 ** (tentativa - 1)), 8.0)
                logger.warning(
                    "Falha temporária (%s) no lançamento da NF %s (tentativa %d/%d). Backoff em %.1fs.",
                    resp.status_code,
                    numero,
                    tentativa,
                    max_tentativas,
                    espera,
                )
                time.sleep(espera)
                continue

            return "FALHA", "", tentativa, ultimo_status, ultimo_erro

        except requests.RequestException as exc:
            ultimo_erro = f"Erro de conexão/rede: {exc}"
            if tentativa < max_tentativas:
                espera = min(0.5 * (2 ** (tentativa - 1)), 8.0)
                logger.warning(
                    "Erro de conexão ao lançar NF %s (tentativa %d/%d): %s. Backoff em %.1fs.",
                    numero,
                    tentativa,
                    max_tentativas,
                    exc,
                    espera,
                )
                time.sleep(espera)
                continue
            return "FALHA", "", tentativa, ultimo_status, ultimo_erro

    return "FALHA", "", max_tentativas, ultimo_status, ultimo_erro


def lancar_faturas_erp(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    relatorio_xlsx = cfg.saida_dir / "relatorio_faturas.xlsx"
    csv_saida = cfg.saida_dir / "lancamentos_erp.csv"
    estado_path = cfg.estado_dir / "estado.json"
    estado_legado = cfg.estado_dir / "erp_lancados.json"

    try:
        faturas = _ler_aba_faturas(relatorio_xlsx)
    except Exception as exc:
        logger.error("Não foi possível ler faturas para lançamento no ERP: %s", exc)
        return 1

    erp_estado = _carregar_estado_erp(estado_path, estado_legado)
    base_headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-RA": cfg.seu_ra,
    }
    if cfg.erp_api_token:
        base_headers["Authorization"] = f"Bearer {cfg.erp_api_token}"

    logger.info(
        "Iniciando lançamento de %d fatura(s) na API do ERP (%s) [modo_producao=%s].",
        len(faturas),
        cfg.erp_api_url,
        cfg.modo_producao,
    )

    fila: queue.Queue[tuple[int, str, str, dict[str, Any]]] = queue.Queue()
    resultados_por_indice: dict[int, dict[str, str]] = {}
    lock = threading.Lock()

    total_lancado = 0
    total_ja_lancado = 0
    total_falha = 0

    for idx, fatura in enumerate(faturas):
        numero = _obter_numero_fatura(fatura)
        if not numero:
            continue

        chave_idemp, payload = _montar_payload(fatura, cfg.seu_ra)
        registro_existente = erp_estado.get(numero) or erp_estado.get(chave_idemp)
        if isinstance(registro_existente, dict) and registro_existente.get("status") in {"LANCADO", "JA_LANCADO"}:
            id_erp_previo = limpar_texto(registro_existente.get("id_erp")) or f"ERP-{numero}"
            total_ja_lancado += 1
            resultados_por_indice[idx] = {
                "numero": numero,
                "status": "JA_LANCADO",
                "id_erp": id_erp_previo,
                "tentativas": "0",
            }
            logger.info("NF %s já registrada no estado (idempotência). Marcando como JA_LANCADO.", numero)
            continue

        fila.put((idx, numero, chave_idemp, payload))

    def _worker() -> None:
        nonlocal total_lancado, total_ja_lancado, total_falha
        while True:
            try:
                idx, numero, chave_idemp, payload = fila.get_nowait()
            except queue.Empty:
                return

            try:
                headers_item = dict(base_headers)
                headers_item["Idempotency-Key"] = chave_idemp

                status_final, id_erp, tentativas, status_http, detalhe = _enviar_com_backoff(
                    url=cfg.erp_api_url,
                    headers=headers_item,
                    payload=payload,
                    timeout=cfg.timeout_segundos,
                    max_retries=cfg.max_retries,
                    logger=logger,
                )

                with lock:
                    if status_final == "LANCADO":
                        total_lancado += 1
                        logger.info(
                            "NF %s lançada no ERP (id_erp=%s, tentativas=%d, HTTP %s).",
                            numero,
                            id_erp,
                            tentativas,
                            status_http,
                        )
                    elif status_final == "JA_LANCADO":
                        total_ja_lancado += 1
                        logger.info(
                            "NF %s já existia no ERP (HTTP 409, id_erp=%s, tentativas=%d).",
                            numero,
                            id_erp,
                            tentativas,
                        )
                    else:
                        total_falha += 1
                        logger.error(
                            "Falha ao lançar NF %s no ERP após %d tentativa(s): %s",
                            numero,
                            tentativas,
                            detalhe,
                        )

                    erp_estado[numero] = {
                        "numero": numero,
                        "idempotency_key": chave_idemp,
                        "status": "LANCADO" if status_final in {"LANCADO", "JA_LANCADO"} else "FALHA",
                        "resultado_csv": status_final,
                        "id_erp": id_erp,
                        "tentativas": tentativas,
                        "http_status": status_http,
                        "detalhe": detalhe,
                        "valor_brl": payload["valor_brl"],
                        "atualizado_em": datetime.now().isoformat(timespec="seconds"),
                    }
                    _salvar_estado_erp(estado_path, erp_estado)

                    resultados_por_indice[idx] = {
                        "numero": numero,
                        "status": status_final,
                        "id_erp": id_erp,
                        "tentativas": str(tentativas),
                    }
            finally:
                fila.task_done()

    num_workers = 2
    threads = [threading.Thread(target=_worker, name=f"erp-worker-{i + 1}") for i in range(num_workers)]
    for t in threads:
        t.start()

    fila.join()
    for t in threads:
        t.join()

    linhas_csv = [resultados_por_indice[i] for i in sorted(resultados_por_indice.keys())]
    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    with csv_saida.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUNAS_ERP_CSV, delimiter=",")
        writer.writeheader()
        writer.writerows(linhas_csv)

    logger.info(
        "Resumo ERP: %d LANCADO, %d JA_LANCADO, %d FALHA. CSV salvo em '%s'.",
        total_lancado,
        total_ja_lancado,
        total_falha,
        csv_saida.name,
    )
    return 1 if total_falha > 0 else 0