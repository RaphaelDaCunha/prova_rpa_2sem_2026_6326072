from __future__ import annotations

import csv
import mimetypes
import smtplib
from collections import Counter
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import openpyxl

from config import Config
from modules.logger import setup_logger
from modules.lote import limpar_texto, normalizar_valor


def _contar_linhas_csv(csv_path: Path) -> int:
    if not csv_path.exists() or not csv_path.is_file():
        return 0
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if len(rows) <= 1:
        return 0
    return sum(1 for r in rows[1:] if any(limpar_texto(c) for c in r))


def _resumo_pagamentos_lote(csv_path: Path) -> tuple[int, Counter[str]]:
    contagem: Counter[str] = Counter()
    if not csv_path.exists() or not csv_path.is_file():
        return 0, contagem

    total = 0
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row or not any(limpar_texto(v) for v in row.values()):
                continue
            total += 1
            status = limpar_texto(row.get("status")).upper() or "SEM_STATUS"
            contagem[status] += 1
    return total, contagem


def _resumo_erp_csv(csv_path: Path) -> dict[str, int]:
    resumo = {"total": 0, "LANCADO": 0, "JA_LANCADO": 0, "FALHA": 0}
    if not csv_path.exists() or not csv_path.is_file():
        return resumo

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row or not any(limpar_texto(v) for v in row.values()):
                continue
            resumo["total"] += 1
            st = limpar_texto(row.get("status")).upper()
            if st in {"LANCADO", "JA_LANCADO", "FALHA"}:
                resumo[st] += 1
    return resumo


def _resumo_portal_aprovacoes_csv(csv_path: Path) -> dict[str, int]:
    resumo = {"total": 0, "APROVADA": 0, "AGUARDANDO_HUMANO": 0}
    if not csv_path.exists() or not csv_path.is_file():
        return resumo

    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row or not any(limpar_texto(v) for v in row.values()):
                continue
            resumo["total"] += 1
            st = limpar_texto(row.get("status")).upper()
            if st in {"APROVADA", "AGUARDANDO_HUMANO"}:
                resumo[st] += 1
    return resumo


def _resumo_faturas_xlsx(xlsx_path: Path) -> dict[str, Any]:
    resumo: dict[str, Any] = {
        "faturas_validas": 0,
        "pendencias": 0,
        "anomalias": 0,
        "valor_brl_total": 0.0,
    }
    if not xlsx_path.exists() or not xlsx_path.is_file():
        return resumo

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        if "faturas" in wb.sheetnames:
            ws = wb["faturas"]
            rows = list(ws.iter_rows(values_only=True))
            if rows:
                headers = [limpar_texto(h).lower() for h in rows[0]]
                idx_brl = headers.index("valor_brl") if "valor_brl" in headers else None
                for r in rows[1:]:
                    if not r or all(c is None or limpar_texto(c) == "" for c in r):
                        continue
                    resumo["faturas_validas"] += 1
                    if idx_brl is not None and idx_brl < len(r):
                        val = normalizar_valor(r[idx_brl])
                        if val is not None:
                            resumo["valor_brl_total"] += val

        if "pendencias" in wb.sheetnames:
            ws_p = wb["pendencias"]
            resumo["pendencias"] = sum(
                1
                for r in ws_p.iter_rows(min_row=2, values_only=True)
                if r and any(c is not None and limpar_texto(c) != "" for c in r)
            )

        if "anomalias" in wb.sheetnames:
            ws_a = wb["anomalias"]
            resumo["anomalias"] = sum(
                1
                for r in ws_a.iter_rows(min_row=2, values_only=True)
                if r and any(c is not None and limpar_texto(c) != "" for c in r)
            )
    finally:
        wb.close()

    resumo["valor_brl_total"] = round(resumo["valor_brl_total"], 2)
    return resumo


def _montar_corpo_resumo(cfg: Config) -> tuple[str, str]:
    total_pagamentos, status_pagamentos = _resumo_pagamentos_lote(cfg.saida_dir / "lote_resultado.csv")
    qtd_catalogo = _contar_linhas_csv(cfg.saida_dir / "catalogo.csv")
    faturas_info = _resumo_faturas_xlsx(cfg.saida_dir / "relatorio_faturas.xlsx")
    erp_info = _resumo_erp_csv(cfg.saida_dir / "lancamentos_erp.csv")
    portal_info = _resumo_portal_aprovacoes_csv(cfg.saida_dir / "portal_aprovacoes.csv")

    if status_pagamentos:
        detalhe_status = ", ".join(f"{k}={v}" for k, v in sorted(status_pagamentos.items()))
    else:
        detalhe_status = "nenhum"

    assunto = (
        f"[RPA ContaFacil] Resumo da execucao - RA {cfg.seu_ra} "
        f"({datetime.now().strftime('%d/%m/%Y %H:%M')})"
    )
    corpo = (
        f"Resumo da execução - ContaFacil BPO (RA: {cfg.seu_ra})\n"
        f"Data/Hora: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}\n"
        f"Modo produção: {cfg.modo_producao}\n"
        f"--------------------------------------------------\n"
        f"Pagamentos em lote: {total_pagamentos} ({detalhe_status})\n"
        f"Itens no catálogo raspado: {qtd_catalogo}\n"
        f"Faturas PDF válidas: {faturas_info['faturas_validas']} "
        f"(Total BRL: R$ {faturas_info['valor_brl_total']:.2f} | "
        f"Pendências: {faturas_info['pendencias']} | "
        f"Anomalias: {faturas_info['anomalias']})\n"
        f"ERP ({erp_info['total']} item(ns)): {erp_info['LANCADO']} LANCADO, "
        f"{erp_info['JA_LANCADO']} JA_LANCADO, {erp_info['FALHA']} FALHA\n"
        f"Portal ({portal_info['total']} item(ns)): {portal_info['APROVADA']} APROVADA, "
        f"{portal_info['AGUARDANDO_HUMANO']} AGUARDANDO_HUMANO\n"
    )
    return assunto, corpo


def _anexar_arquivo_se_existir(msg: EmailMessage, caminho: Path) -> bool:
    if not caminho.exists() or not caminho.is_file():
        return False
    mime_type, _ = mimetypes.guess_type(str(caminho))
    if mime_type and "/" in mime_type:
        maintype, subtype = mime_type.split("/", 1)
    else:
        maintype, subtype = "application", "octet-stream"

    msg.add_attachment(
        caminho.read_bytes(),
        maintype=maintype,
        subtype=subtype,
        filename=caminho.name,
    )
    return True


def _smtp_esta_configurado(cfg: Config) -> bool:
    return bool(limpar_texto(cfg.smtp_host) and limpar_texto(cfg.email_destinatario))


def _enviar_smtp_se_configurado(
    cfg: Config, assunto: str, corpo: str, anexo_path: Path, logger: Any
) -> bool:
    smtp_host = limpar_texto(cfg.smtp_host)
    smtp_port = int(cfg.smtp_port or 0)
    smtp_usuario = limpar_texto(cfg.smtp_usuario)
    smtp_senha = cfg.smtp_senha or ""
    remetente = limpar_texto(cfg.email_remetente) or smtp_usuario or f"robo@{cfg.seu_ra.lower()}.local"
    destinatario = limpar_texto(cfg.email_destinatario)

    if not smtp_host or not destinatario:
        return False

    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = remetente
    msg["To"] = destinatario
    msg.set_content(corpo)

    anexou = _anexar_arquivo_se_existir(msg, anexo_path)

    with smtplib.SMTP(smtp_host, smtp_port or 587, timeout=cfg.timeout_segundos) as server:
        server.ehlo()
        if cfg.smtp_use_tls:
            try:
                server.starttls()
                server.ehlo()
            except Exception:
                pass
        if smtp_usuario and smtp_senha:
            server.login(smtp_usuario, smtp_senha)
        server.send_message(msg)

    logger.info(
        "E-mail de resumo enviado via SMTP para '%s'%s.",
        destinatario,
        f" com anexo '{anexo_path.name}'" if anexou else "",
    )
    return True


def enviar_resumo_email(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    assunto, corpo = _montar_corpo_resumo(cfg)
    resumo_txt = cfg.saida_dir / "resumo_execucao.txt"
    anexo_xlsx = cfg.saida_dir / "relatorio_faturas.xlsx"

    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    conteudo_arquivo = f"ASSUNTO: {assunto}\n\n{corpo}"
    resumo_txt.write_text(conteudo_arquivo, encoding="utf-8")
    print("\n" + conteudo_arquivo)

    if not _smtp_esta_configurado(cfg):
        logger.info(
            "Resumo consolidado salvo em '%s' (SMTP não configurado; modo local).",
            resumo_txt.name,
        )
        return 0

    try:
        _enviar_smtp_se_configurado(cfg, assunto, corpo, anexo_xlsx, logger)
        return 0
    except Exception as exc:
        logger.error("Falha ao enviar resumo via SMTP: %s", exc)
        return 1