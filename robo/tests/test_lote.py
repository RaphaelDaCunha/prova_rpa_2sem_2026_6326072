from __future__ import annotations

import pytest

from modules.lote import (
    avaliar_linha_lote,
    normalizar_data,
    normalizar_valor,
    validar_cnpj,
)


def _cnpj_valido_exemplo() -> str:
    return "11.222.333/0001-81"


def test_normalizar_valor_validos() -> None:
    assert normalizar_valor("1.250,00") == 1250.00
    assert normalizar_valor("R$ 12.500,00") == 12500.00
    assert normalizar_valor("830.40") == 830.40
    assert normalizar_valor("450,9") == 450.90
    assert normalizar_valor("  250,5  ") == 250.50


@pytest.mark.parametrize("bruto", ["", "   ", "R$", "abc", "12,34,56", "nan"])
def test_normalizar_valor_invalidos(bruto: str) -> None:
    assert normalizar_valor(bruto) is None


def test_validar_cnpj_validos_e_invalidos() -> None:
    cnpj_ok = _cnpj_valido_exemplo()
    assert validar_cnpj(cnpj_ok) == "11222333000181"
    assert validar_cnpj("11222333000181") == "11222333000181"

    assert validar_cnpj("11.222.333/0001-82") is None
    assert validar_cnpj("00.000.000/0000-00") is None
    assert validar_cnpj("123456") is None
    assert validar_cnpj("") is None


def test_normalizar_data_validos_e_invalidos() -> None:
    assert normalizar_data("15/08/2026") == "15/08/2026"
    assert normalizar_data("2026-08-15") == "15/08/2026"
    assert normalizar_data(" 2026-01-05 ") == "05/01/2026"

    assert normalizar_data("31/02/2026") is None
    assert normalizar_data("2026-13-01") is None
    assert normalizar_data("data-invalida") is None
    assert normalizar_data("") is None


def test_regras_lote_e_break_em_erro_critico() -> None:
    cnpj_ok = _cnpj_valido_exemplo()
    cnpj_mkt = "34.028.316/0001-03"
    categorias = {
        "34028316000103": "Marketing",
    }

    reg_aprov, quebrar = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-1",
        cnpj_raw=cnpj_ok,
        valor_raw="1.500,00",
        vencimento_raw="2026-10-20",
        limite_alcada=10000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert not quebrar
    assert reg_aprov["status"] == "APROVADO"
    assert reg_aprov["cnpj"] == "11.222.333/0001-81"
    assert reg_aprov["valor"] == "1500.00"
    assert reg_aprov["vencimento"] == "20/10/2026"

    reg_alcada, quebrar = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-2",
        cnpj_raw=cnpj_ok,
        valor_raw="10.001,00",
        vencimento_raw="20/10/2026",
        limite_alcada=10000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert not quebrar
    assert reg_alcada["status"] == "AUDITORIA"

    reg_alcada_ajustado, _ = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-2",
        cnpj_raw=cnpj_ok,
        valor_raw="10.001,00",
        vencimento_raw="20/10/2026",
        limite_alcada=20000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert reg_alcada_ajustado["status"] == "APROVADO"

    reg_mkt, quebrar = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-3",
        cnpj_raw=cnpj_mkt,
        valor_raw="6.000,00",
        vencimento_raw="20/10/2026",
        limite_alcada=10000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert not quebrar
    assert reg_mkt["status"] == "AUDITORIA"

    reg_cnpj_inv, quebrar = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-4",
        cnpj_raw="  99.999.999/0001-00  ",
        valor_raw="500,00",
        vencimento_raw="20/10/2026",
        limite_alcada=10000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert not quebrar
    assert reg_cnpj_inv["status"] == "REJEITADO_CADASTRO"
    assert reg_cnpj_inv["cnpj"] == "99.999.999/0001-00"

    reg_erro, quebrar = avaliar_linha_lote(
        lote_nome="lote_01",
        id_pagamento="PAG-5",
        cnpj_raw=cnpj_ok,
        valor_raw="0,00",
        vencimento_raw="20/10/2026",
        limite_alcada=10000.0,
        limite_marketing=5000.0,
        categorias_por_cnpj=categorias,
    )
    assert quebrar is True
    assert reg_erro["status"] == "ERRO_CRITICO"