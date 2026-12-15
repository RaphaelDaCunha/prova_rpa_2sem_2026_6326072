from __future__ import annotations

import csv
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pyautogui

from config import Config
from modules.logger import setup_logger
from modules.lote import limpar_texto, normalizar_valor

TITULO_JANELA_ERP = "ERP Legado - Contas a Pagar"


def _ler_itens_lote_aprovados(csv_path: Path) -> list[dict[str, str]]:
    if not csv_path.exists() or not csv_path.is_file():
        return []
    itens: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row:
                continue
            status = limpar_texto(row.get("status")).upper()
            if status == "APROVADO":
                itens.append(
                    {
                        "lote": limpar_texto(row.get("lote")),
                        "id_pagamento": limpar_texto(row.get("id_pagamento")),
                        "cnpj": limpar_texto(row.get("cnpj")),
                        "valor": limpar_texto(row.get("valor")),
                        "vencimento": limpar_texto(row.get("vencimento")),
                    }
                )
    return itens


def _formatar_valor_desktop(valor_raw: str) -> str:
    num = normalizar_valor(valor_raw)
    if num is not None:
        return f"{num:.2f}".replace(".", ",")
    limpo = limpar_texto(valor_raw).replace(".", ",")
    return limpo


def _localizar_e_ativar_janela_erp(titulo: str, logger: Any) -> Any | None:
    try:
        janelas = pyautogui.getWindowsWithTitle(titulo)
    except Exception as exc:
        logger.error("Erro ao consultar janelas abertas para '%s': %s", titulo, exc)
        return None

    for win in janelas:
        if titulo.lower() in (win.title or "").lower():
            try:
                if win.isMinimized:
                    win.restore()
                    time.sleep(0.2)
                win.activate()
                time.sleep(0.3)
                return win
            except Exception as exc:
                logger.warning("Não foi possível ativar janela '%s': %s", win.title, exc)
                return win
    return None


def _salvar_screenshot(caminho: Path, logger: Any) -> None:
    try:
        img = pyautogui.screenshot()
        img.save(caminho)
    except Exception as exc:
        logger.warning("Falha ao salvar screenshot '%s': %s", caminho.name, exc)


def executar_desktop(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    lote_csv = cfg.saida_dir / "lote_resultado.csv"
    itens = _ler_itens_lote_aprovados(lote_csv)

    logger.info("Localizando janela '%s' para lançamento desktop.", TITULO_JANELA_ERP)
    janela = _localizar_e_ativar_janela_erp(TITULO_JANELA_ERP, logger)
    if janela is None:
        logger.error(
            "Janela '%s' não encontrada. Nenhuma digitação realizada.",
            TITULO_JANELA_ERP,
        )
        return 1

    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08

    evidencias_dir: Path = cfg.evidencias_dir
    evidencias_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    _salvar_screenshot(evidencias_dir / f"desktop_antes_{ts}.png", logger)

    lancados = 0
    for item in itens:
        id_pag = item["id_pagamento"]
        cnpj = item["cnpj"]
        valor_fmt = _formatar_valor_desktop(item["valor"])
        vencimento = item["vencimento"]

        # Ordem dos 4 campos da janela desktop: ID do pagamento -> CNPJ -> Valor -> Vencimento -> [Salvar/ENTER]
        pyautogui.write(id_pag, interval=0.01)
        pyautogui.press("tab")
        pyautogui.write(cnpj, interval=0.01)
        pyautogui.press("tab")
        pyautogui.write(valor_fmt, interval=0.01)
        pyautogui.press("tab")
        pyautogui.write(vencimento, interval=0.01)
        pyautogui.press("enter")

        lancados += 1
        logger.info(
            "Desktop lançado (%d/%d): id=%s | cnpj=%s | valor=%s | venc=%s",
            lancados,
            len(itens),
            id_pag,
            cnpj,
            valor_fmt,
            vencimento,
        )

    _salvar_screenshot(evidencias_dir / f"desktop_depois_{ts}.png", logger)

    log_resumo = evidencias_dir / f"desktop_resumo_{ts}.txt"
    log_resumo.write_text(
        f"Data/Hora: {datetime.now().isoformat(timespec='seconds')}\n"
        f"Janela: {TITULO_JANELA_ERP}\n"
        f"Registros lancados: {lancados}\n",
        encoding="utf-8",
    )

    msg_final = f"Etapa desktop concluída: {lancados} registro(s) lançado(s) no ERP desktop."
    logger.info(msg_final)
    print(msg_final)
    return 0