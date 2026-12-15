from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl

from config import Config
from modules.logger import setup_logger

COLUNAS_SAIDA = ["lote", "id_pagamento", "cnpj", "valor", "vencimento", "status"]
ARQUIVOS_LOTE = ("lote_01.csv", "lote_02.csv", "lote_03.csv")


def limpar_texto(valor: Any) -> str:
    if valor is None:
        return ""
    return str(valor).strip()


def normalizar_valor(valor_raw: Any) -> float | None:
    """Normaliza valores como '1.250,00', 'R$ 12.500,00', '830.40' ou '450,9'.

    Retorna float se válido, ou None se vazio/não numérico.
    """
    texto = limpar_texto(valor_raw)
    if not texto:
        return None

    limpo = re.sub(r"R\$", "", texto, flags=re.IGNORECASE)
    limpo = re.sub(r"\s+", "", limpo)
    if not limpo:
        return None

    if "," in limpo:
        sem_milhar = limpo.replace(".", "")
        partes = sem_milhar.split(",")
        if len(partes) != 2:
            return None
        inteiro, decimal = partes
        if not decimal or not decimal.isdigit():
            return None
        if inteiro in {"", "+", "-"}:
            return None
        if not re.fullmatch(r"[+-]?\d+", inteiro):
            return None
        candidato = f"{inteiro}.{decimal}"
    else:
        if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", limpo):
            return None
        candidato = limpo

    try:
        numero = float(candidato)
    except ValueError:
        return None

    if numero != numero or numero in (float("inf"), float("-inf")):
        return None
    return round(numero, 2)


def _digito_verificador_cnpj(digitos_base: str) -> str:
    pesos_1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    pesos_2 = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]

    soma1 = sum(int(d) * p for d, p in zip(digitos_base, pesos_1))
    resto1 = soma1 % 11
    dv1 = 0 if resto1 < 2 else 11 - resto1

    base_com_dv1 = digitos_base + str(dv1)
    soma2 = sum(int(d) * p for d, p in zip(base_com_dv1, pesos_2))
    resto2 = soma2 % 11
    dv2 = 0 if resto2 < 2 else 11 - resto2

    return f"{dv1}{dv2}"


def validar_cnpj(cnpj_raw: Any) -> str | None:
    """Valida CNPJ (14 dígitos e 2 dígitos verificadores). Retorna 14 dígitos ou None."""
    texto = limpar_texto(cnpj_raw)
    if not texto:
        return None

    digitos = re.sub(r"\D", "", texto)
    if len(digitos) != 14:
        return None
    if len(set(digitos)) == 1:
        return None

    esperados = _digito_verificador_cnpj(digitos[:12])
    if digitos[12:] != esperados:
        return None
    return digitos


def formatar_cnpj(cnpj_14: str) -> str:
    d = re.sub(r"\D", "", cnpj_14)
    if len(d) != 14:
        return cnpj_14
    return f"{d[0:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:14]}"


def normalizar_data(data_raw: Any) -> str | None:
    """Aceita 'dd/mm/aaaa' ou 'aaaa-mm-dd' e retorna 'dd/mm/aaaa' ou None."""
    texto = limpar_texto(data_raw)
    if not texto:
        return None

    for formato in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(texto, formato)
            return dt.strftime("%d/%m/%Y")
        except ValueError:
            continue
    return None


def carregar_categorias_fornecedores(xlsx_path: Path) -> dict[str, str]:
    """Lê dados/fornecedores.xlsx e retorna {cnpj_14_digitos: categoria}."""
    categorias: dict[str, str] = {}
    if not xlsx_path.exists() or not xlsx_path.is_file():
        return categorias

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    try:
        ws = wb.active
        if ws is None:
            return categorias

        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return categorias

        headers = [limpar_texto(h).lower() for h in rows[0]]

        def _idx(candidatos: tuple[str, ...], fallback: int) -> int:
            for cand in candidatos:
                if cand in headers:
                    return headers.index(cand)
            return fallback

        idx_cnpj = _idx(("cnpj", "documento", "cnpj_fornecedor"), 0)
        idx_cat = _idx(("categoria", "segmento", "grupo"), 2)

        for row in rows[1:]:
            if not row or len(row) <= max(idx_cnpj, idx_cat):
                continue
            cnpj_limpo = validar_cnpj(row[idx_cnpj])
            cat_limpa = limpar_texto(row[idx_cat])
            if cnpj_limpo and cat_limpa:
                categorias[cnpj_limpo] = cat_limpa
    finally:
        wb.close()

    return categorias


def avaliar_linha_lote(
    lote_nome: str,
    id_pagamento: str,
    cnpj_raw: str,
    valor_raw: str,
    vencimento_raw: str,
    limite_alcada: float,
    limite_marketing: float,
    categorias_por_cnpj: dict[str, str],
) -> tuple[dict[str, str], bool]:
    """Avalia uma linha de lote aplicando as regras na ordem estrita.

    Retorna (registro_saida, interromper_lote).
    """
    id_pag = limpar_texto(id_pagamento)
    cnpj_trim = limpar_texto(cnpj_raw)
    valor_num = normalizar_valor(valor_raw)

    if valor_num is None or valor_num <= 0:
        return (
            {
                "lote": lote_nome,
                "id_pagamento": id_pag,
                "cnpj": "",
                "valor": "",
                "vencimento": "",
                "status": "ERRO_CRITICO",
            },
            True,
        )

    valor_fmt = f"{valor_num:.2f}"
    venc_fmt = normalizar_data(vencimento_raw) or limpar_texto(vencimento_raw)

    cnpj_14 = validar_cnpj(cnpj_trim)
    if cnpj_14 is None:
        return (
            {
                "lote": lote_nome,
                "id_pagamento": id_pag,
                "cnpj": cnpj_trim,
                "valor": valor_fmt,
                "vencimento": venc_fmt,
                "status": "REJEITADO_CADASTRO",
            },
            False,
        )

    cnpj_fmt = formatar_cnpj(cnpj_14)

    if valor_num > limite_alcada:
        return (
            {
                "lote": lote_nome,
                "id_pagamento": id_pag,
                "cnpj": cnpj_fmt,
                "valor": valor_fmt,
                "vencimento": venc_fmt,
                "status": "AUDITORIA",
            },
            False,
        )

    categoria = categorias_por_cnpj.get(cnpj_14, "")
    if categoria.strip().lower() == "marketing" and valor_num > limite_marketing:
        return (
            {
                "lote": lote_nome,
                "id_pagamento": id_pag,
                "cnpj": cnpj_fmt,
                "valor": valor_fmt,
                "vencimento": venc_fmt,
                "status": "AUDITORIA",
            },
            False,
        )

    return (
        {
            "lote": lote_nome,
            "id_pagamento": id_pag,
            "cnpj": cnpj_fmt,
            "valor": valor_fmt,
            "vencimento": venc_fmt,
            "status": "APROVADO",
        },
        False,
    )


def processar_lotes(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    lotes_dir = cfg.dados_dir / "lotes"
    fornecedores_xlsx = cfg.dados_dir / "fornecedores.xlsx"
    saida_csv = cfg.saida_dir / "lote_resultado.csv"

    categorias = carregar_categorias_fornecedores(fornecedores_xlsx)
    resultados: list[dict[str, str]] = []
    erros_arquivo = 0

    for nome_arquivo in ARQUIVOS_LOTE:
        lote_nome = Path(nome_arquivo).stem
        caminho_lote = lotes_dir / nome_arquivo
        logger.info("Iniciando processamento do lote '%s' (%s).", lote_nome, caminho_lote.name)

        linhas_restantes: list[dict[str, str]] = []
        try:
            with caminho_lote.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f, delimiter=";")
                if not reader.fieldnames:
                    raise ValueError("Arquivo CSV sem cabeçalho.")

                quebrou_no_lote = False
                for linha in reader:
                    id_pag = limpar_texto(linha.get("id_pagamento") or linha.get("id") or "")
                    registro, quebrar = avaliar_linha_lote(
                        lote_nome=lote_nome,
                        id_pagamento=id_pag,
                        cnpj_raw=linha.get("cnpj_fornecedor") or linha.get("cnpj") or "",
                        valor_raw=linha.get("valor") or "",
                        vencimento_raw=linha.get("vencimento") or "",
                        limite_alcada=cfg.limite_alcada,
                        limite_marketing=cfg.limite_marketing,
                        categorias_por_cnpj=categorias,
                    )
                    resultados.append(registro)
                    status = registro["status"]

                    if status in {"AUDITORIA", "REJEITADO_CADASTRO"}:
                        logger.warning(
                            "Lote=%s | id=%s | valor=%s | status=%s",
                            lote_nome,
                            id_pag,
                            registro["valor"],
                            status,
                        )
                    else:
                        logger.info(
                            "Lote=%s | id=%s | valor=%s | status=%s",
                            lote_nome,
                            id_pag,
                            registro["valor"],
                            status,
                        )

                    if quebrar:
                        quebrou_no_lote = True
                        logger.error(
                            "ERRO_CRITICO no lote '%s' (id=%s). Interrompendo lote atual.",
                            lote_nome,
                            id_pag,
                        )
                        break

                if quebrou_no_lote:
                    for linha_nao_proc in reader:
                        id_pag_np = limpar_texto(
                            linha_nao_proc.get("id_pagamento") or linha_nao_proc.get("id") or ""
                        )
                        linhas_restantes.append(
                            {
                                "lote": lote_nome,
                                "id_pagamento": id_pag_np,
                                "cnpj": "",
                                "valor": "",
                                "vencimento": "",
                                "status": "NAO_PROCESSADO",
                            }
                        )
                        logger.info("Lote=%s | id=%s | status=NAO_PROCESSADO", lote_nome, id_pag_np)

            resultados.extend(linhas_restantes)
        except Exception as exc:
            erros_arquivo += 1
            logger.error("Falha ao processar arquivo de lote '%s': %s", caminho_lote, exc)
        finally:
            logger.info("Fim da tentativa de processamento do lote '%s'.", lote_nome)

    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    with saida_csv.open("w", encoding="utf-8", newline="") as f_out:
        writer = csv.DictWriter(f_out, fieldnames=COLUNAS_SAIDA, delimiter=",")
        writer.writeheader()
        writer.writerows(resultados)

    logger.info("Arquivo '%s' gerado com %d registros.", saida_csv.name, len(resultados))
    return 1 if erros_arquivo > 0 and not resultados else 0