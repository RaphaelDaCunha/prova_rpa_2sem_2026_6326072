from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from selenium import webdriver
from selenium.common.exceptions import (
    NoAlertPresentException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from config import Config
from modules.logger import setup_logger
from modules.lote import limpar_texto, normalizar_data, normalizar_valor

COLUNAS_PENDENCIAS = ["numero", "fornecedor", "cnpj", "categoria", "valor", "vencimento"]
COLUNAS_APROVACOES = ["numero", "centro_custo", "status", "protocolo"]

MAPA_CENTRO_CUSTO = {
    "tecnologia": "CC-100",
    "ti": "CC-100",
    "infraestrutura": "CC-100",
    "limpeza": "CC-200",
    "zeladoria": "CC-200",
    "logistica": "CC-300",
    "logística": "CC-300",
    "operacoes": "CC-300",
    "operações": "CC-300",
    "escritorio": "CC-400",
    "escritório": "CC-400",
    "administrativo": "CC-400",
    "financeiro": "CC-400",
    "facilities": "CC-400",
    "marketing": "CC-500",
    "comercial": "CC-500",
    "vendas": "CC-500",
}


def _mapear_codigo_centro_custo(categoria: str) -> str:
    chave = limpar_texto(categoria).lower()
    if not chave:
        return ""
    if chave in MAPA_CENTRO_CUSTO:
        return MAPA_CENTRO_CUSTO[chave]
    for termo, codigo in MAPA_CENTRO_CUSTO.items():
        if termo in chave:
            return codigo
    return ""


def _carregar_estado_portal(estado_path: Path) -> dict[str, dict[str, Any]]:
    if not estado_path.exists() or not estado_path.is_file():
        return {}
    try:
        raw = json.loads(estado_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            portal_section = raw.get("portal")
            if isinstance(portal_section, dict):
                return portal_section
            aprovacoes = raw.get("portal_aprovacoes")
            if isinstance(aprovacoes, dict):
                return aprovacoes
    except Exception:
        return {}
    return {}


def _salvar_estado_portal(estado_path: Path, portal_estado: dict[str, dict[str, Any]]) -> None:
    estado_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if estado_path.exists() and estado_path.is_file():
        try:
            loaded = json.loads(estado_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["portal"] = portal_estado
    estado_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _criar_webdriver_edge(timeout: float) -> webdriver.Edge:
    options = EdgeOptions()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--window-size=1366,768")
    driver = webdriver.Edge(options=options)
    driver.set_page_load_timeout(max(timeout, 15.0))
    return driver


def _aguardar_carregamento(driver: webdriver.Edge, timeout: float) -> None:
    WebDriverWait(driver, max(timeout, 10.0)).until(
        lambda d: d.execute_script("return document.readyState") == "complete"
    )


def _obter_numeros_visiveis(driver: webdriver.Edge) -> list[str]:
    numeros: list[str] = []
    for td in driver.find_elements(
        By.XPATH, "//table//tbody//tr//td[contains(@class, 'numero') or position()=1]"
    ):
        try:
            txt = limpar_texto(td.text)
            if txt and txt.upper() != "NUMERO":
                numeros.append(txt)
        except StaleElementReferenceException:
            continue
    return numeros


def _aguardar_linhas_tabela(driver: webdriver.Edge, timeout: float) -> None:
    WebDriverWait(driver, max(timeout, 10.0)).until(
        lambda d: len(_obter_numeros_visiveis(d)) > 0
    )


def _realizar_login(driver: webdriver.Edge, cfg: Config, logger: Any) -> None:
    logger.info("Acessando tela de login do portal: %s", cfg.portal_login_url)
    driver.get(cfg.portal_login_url)
    _aguardar_carregamento(driver, cfg.timeout_segundos)

    wait = WebDriverWait(driver, max(cfg.timeout_segundos, 10.0))
    campo_usuario = wait.until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "#usuario, input[name='usuario']"))
    )
    campo_senha = wait.until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "#senha, input[name='senha']"))
    )
    botao_entrar = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[@id='entrar' or @type='submit' or contains(., 'Entrar')]")
        )
    )

    campo_usuario.clear()
    campo_usuario.send_keys(cfg.portal_usuario)
    campo_senha.clear()
    campo_senha.send_keys(cfg.portal_senha)
    botao_entrar.click()

    wait.until(lambda d: "login.html" not in d.current_url.lower())
    _aguardar_carregamento(driver, cfg.timeout_segundos)
    _aguardar_linhas_tabela(driver, cfg.timeout_segundos)
    logger.info("Login concluído e tabela carregada. URL atual: %s", driver.current_url)


def _extrair_linhas_pagina(driver: webdriver.Edge) -> list[dict[str, Any]]:
    itens: list[dict[str, Any]] = []
    linhas = driver.find_elements(By.XPATH, "//table//tbody//tr")
    for idx, linha in enumerate(linhas, start=1):
        try:
            celulas = linha.find_elements(By.TAG_NAME, "td")
            if not celulas:
                continue
            textos = [limpar_texto(c.text) for c in celulas]
            if not any(textos):
                continue

            numero = (
                limpar_texto(linha.get_attribute("data-numero"))
                or (textos[0] if len(textos) >= 1 and textos[0] else f"FT-{idx}")
            )
            fornecedor = textos[1] if len(textos) >= 2 else ""
            cnpj = textos[2] if len(textos) >= 3 else ""
            categoria = textos[3] if len(textos) >= 4 else ""
            valor_raw = textos[4] if len(textos) >= 5 else ""
            vencimento_raw = textos[5] if len(textos) >= 6 else ""

            valor_num = normalizar_valor(valor_raw)
            valor_fmt = f"{valor_num:.2f}" if valor_num is not None else limpar_texto(valor_raw)
            vencimento = normalizar_data(vencimento_raw) or limpar_texto(vencimento_raw)

            links_aprovar = linha.find_elements(
                By.XPATH,
                ".//a[contains(@href, 'aprovar') or contains(@class, 'aprovar')] | .//button[contains(@class, 'aprovar') or contains(., 'Aprovar')]",
            )
            href_aprovar = links_aprovar[0].get_attribute("href") if links_aprovar else None

            itens.append(
                {
                    "numero": numero,
                    "fornecedor": fornecedor,
                    "cnpj": cnpj,
                    "categoria": categoria,
                    "valor_num": valor_num,
                    "valor_fmt": valor_fmt,
                    "vencimento": vencimento,
                    "href_aprovar": href_aprovar,
                }
            )
        except StaleElementReferenceException:
            continue
    return itens


def _opcao_valida_centro_custo(texto: str, valor: str) -> bool:
    t = limpar_texto(texto).lower()
    v = limpar_texto(valor).lower()
    if not t and not v:
        return False
    if "carregando" in t or "loading" in t or "carregando" in v:
        return False
    if t in {"selecione", "selecione...", "escolha", "-- selecione --", "-"}:
        return False
    return True


def _selecionar_centro_custo(driver: webdriver.Edge, categoria: str, timeout: float) -> str:
    wait = WebDriverWait(driver, max(timeout, 10.0))
    locator = (By.CSS_SELECTOR, "select#centro_custo, select[name='centro_custo'], select")
    wait.until(EC.presence_of_element_located(locator))

    def _opcoes_carregadas(d: webdriver.Edge) -> list[Any]:
        try:
            el = d.find_element(*locator)
            opts = Select(el).options
            return [
                o
                for o in opts
                if _opcao_valida_centro_custo(o.text, o.get_attribute("value") or "")
            ]
        except StaleElementReferenceException:
            return []

    validas = wait.until(_opcoes_carregadas)
    select_el = driver.find_element(*locator)
    sel = Select(select_el)

    codigo_alvo = _mapear_codigo_centro_custo(categoria)
    cat_alvo = limpar_texto(categoria).lower()

    if codigo_alvo:
        for opt in validas:
            txt_opt = limpar_texto(opt.text)
            val_opt = limpar_texto(opt.get_attribute("value"))
            if codigo_alvo.lower() in txt_opt.lower() or codigo_alvo.lower() in val_opt.lower():
                sel.select_by_visible_text(opt.text)
                return codigo_alvo

    if cat_alvo:
        for opt in validas:
            txt_opt = limpar_texto(opt.text)
            val_opt = limpar_texto(opt.get_attribute("value"))
            if cat_alvo in txt_opt.lower() or cat_alvo in val_opt.lower():
                sel.select_by_visible_text(opt.text)
                m_cod = re.search(r"\bCC-\d+\b", txt_opt, re.IGNORECASE)
                return m_cod.group(0).upper() if m_cod else (codigo_alvo or txt_opt)

    primeira = validas[0]
    sel.select_by_visible_text(primeira.text)
    txt_sel = limpar_texto(primeira.text)
    m_cod = re.search(r"\bCC-\d+\b", txt_sel, re.IGNORECASE)
    return m_cod.group(0).upper() if m_cod else (codigo_alvo or txt_sel)


def _preencher_observacao_no_iframe(driver: webdriver.Edge, texto_obs: str, timeout: float) -> None:
    wait = WebDriverWait(driver, max(timeout, 8.0))
    iframes = driver.find_elements(By.CSS_SELECTOR, "iframe")
    if not iframes:
        return

    wait.until(EC.frame_to_be_available_and_switch_to_it((By.CSS_SELECTOR, "iframe")))
    try:
        campo_obs = wait.until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "textarea, input[type='text'], #observacao, [contenteditable='true']")
            )
        )
        tag = campo_obs.tag_name.lower()
        if tag in {"textarea", "input"}:
            campo_obs.clear()
            campo_obs.send_keys(texto_obs)
        else:
            driver.execute_script(
                "arguments[0].innerText = arguments[1]; arguments[0].dispatchEvent(new Event('input', {bubbles:true}));",
                campo_obs,
                texto_obs,
            )
    finally:
        driver.switch_to.default_content()


def _aceitar_confirm_se_presente(driver: webdriver.Edge, timeout: float) -> None:
    try:
        alerta = WebDriverWait(driver, min(timeout, 3.0)).until(EC.alert_is_present())
        alerta.accept()
    except (TimeoutException, NoAlertPresentException):
        pass


def _extrair_codigo_protocolo(texto: str) -> str:
    m = re.search(
        r"(?:PROTOCOLO|PROT\.?|PRT|COMPROVANTE|C[ÓO]DIGO)[:\s#=-]*([A-Z0-9][A-Z0-9._-]{2,39})",
        texto,
        re.IGNORECASE,
    )
    if m:
        candidato = m.group(1).strip().rstrip(".,;")
        if candidato.upper() not in {"DE", "DO", "DA", "GERADO", "EMITIDO"}:
            return candidato.upper()
    return ""


def _capturar_protocolo_comprovante(driver: webdriver.Edge, janela_principal: str, timeout: float) -> str:
    wait = WebDriverWait(driver, max(timeout, 8.0))
    novas_janelas = [h for h in driver.window_handles if h != janela_principal]
    if not novas_janelas:
        corpo = driver.find_element(By.TAG_NAME, "body").text or ""
        return _extrair_codigo_protocolo(corpo)

    aba_comprovante = novas_janelas[-1]
    driver.switch_to.window(aba_comprovante)
    _aguardar_carregamento(driver, timeout)
    texto_doc = wait.until(EC.presence_of_element_located((By.TAG_NAME, "body"))).text or ""
    protocolo = _extrair_codigo_protocolo(texto_doc)
    if not protocolo:
        limpo = limpar_texto(texto_doc)
        if limpo:
            protocolo = limpo[:40]

    driver.close()
    driver.switch_to.window(janela_principal)
    return protocolo


def _executar_fluxo_aprovar(
    driver: webdriver.Edge,
    item: dict[str, Any],
    cfg: Config,
    logger: Any,
) -> tuple[str, str, str]:
    janela_principal = driver.current_window_handle
    janelas_antes = set(driver.window_handles)
    href_aprovar = item["href_aprovar"]
    numero = item["numero"]

    driver.get(href_aprovar)
    _aguardar_carregamento(driver, cfg.timeout_segundos)

    centro_custo = _selecionar_centro_custo(driver, item.get("categoria", ""), cfg.timeout_segundos)
    _preencher_observacao_no_iframe(
        driver,
        f"Aprovado pelo robo - RA {cfg.seu_ra}",
        cfg.timeout_segundos,
    )

    wait = WebDriverWait(driver, max(cfg.timeout_segundos, 8.0))
    botao_aprovar = wait.until(
        EC.element_to_be_clickable(
            (By.XPATH, "//button[contains(., 'Aprovar') or @id='aprovar'] | //input[@type='submit']")
        )
    )
    botao_aprovar.click()
    _aceitar_confirm_se_presente(driver, cfg.timeout_segundos)

    try:
        link_comprovante = WebDriverWait(driver, min(cfg.timeout_segundos, 5.0)).until(
            EC.element_to_be_clickable(
                (
                    By.XPATH,
                    "//a[contains(., 'Comprovante') or contains(., 'comprovante') or @target='_blank'] | //button[contains(., 'Comprovante') or contains(., 'comprovante')]",
                )
            )
        )
        link_comprovante.click()
        _aceitar_confirm_se_presente(driver, cfg.timeout_segundos)
        WebDriverWait(driver, max(cfg.timeout_segundos, 6.0)).until(
            lambda d: len(d.window_handles) > len(janelas_antes)
        )
    except TimeoutException:
        pass

    protocolo = _capturar_protocolo_comprovante(driver, janela_principal, cfg.timeout_segundos)
    if not protocolo:
        protocolo = f"PROT-{numero}"

    logger.info(
        "Fatura %s aprovada no portal (centro_custo=%s, protocolo=%s).",
        numero,
        centro_custo,
        protocolo,
    )
    return centro_custo, protocolo, "APROVADA"


def _clicar_proxima_pagina(driver: webdriver.Edge, timeout: float, logger: Any) -> bool:
    numeros_antes = _obter_numeros_visiveis(driver)
    primeiro_antes = numeros_antes[0] if numeros_antes else ""

    candidatos = driver.find_elements(
        By.XPATH,
        "//a[contains(translate(., 'PRÓXIMA PROXIMA NEXT»', 'proxima proxima next»'), 'proxima') or contains(., 'Próxima') or contains(., 'Next') or contains(., '»')] | //button[contains(., 'Próxima') or contains(., 'Proxima') or contains(., 'Next') or contains(., '»')]",
    )
    for el in candidatos:
        try:
            disabled_attr = el.get_attribute("disabled")
            aria_disabled = (el.get_attribute("aria-disabled") or "").lower()
            classes = (el.get_attribute("class") or "").lower()
            if disabled_attr is not None or aria_disabled == "true" or "disabled" in classes:
                return False
            if not el.is_enabled():
                return False

            el.click()
            WebDriverWait(driver, max(timeout, 8.0)).until(
                lambda d: bool(_obter_numeros_visiveis(d)) and _obter_numeros_visiveis(d)[0] != primeiro_antes
            )
            depois = _obter_numeros_visiveis(driver)
            logger.info("Avançou para próxima página do portal (primeiro item: %s).", depois[0])
            return True
        except (StaleElementReferenceException, TimeoutException, NoSuchElementException):
            continue
    return False


def processar_portal(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    pendencias_csv = cfg.saida_dir / "portal_pendencias.csv"
    aprovacoes_csv = cfg.saida_dir / "portal_aprovacoes.csv"
    estado_path = cfg.estado_dir / "estado.json"

    estado_portal = _carregar_estado_portal(estado_path)
    driver: webdriver.Edge | None = None
    pendencias_rows: list[dict[str, str]] = []
    aprovacoes_rows: list[dict[str, str]] = []
    vistos: set[str] = set()

    try:
        driver = _criar_webdriver_edge(cfg.timeout_segundos)
        _realizar_login(driver, cfg, logger)

        num_pagina = 1
        while True:
            _aguardar_linhas_tabela(driver, cfg.timeout_segundos)
            itens_pagina = _extrair_linhas_pagina(driver)

            for item in itens_pagina:
                numero = item["numero"]
                if numero in vistos:
                    continue
                vistos.add(numero)

                pendencias_rows.append(
                    {
                        "numero": numero,
                        "fornecedor": item["fornecedor"],
                        "cnpj": item["cnpj"],
                        "categoria": item["categoria"],
                        "valor": item["valor_fmt"],
                        "vencimento": item["vencimento"],
                    }
                )

                registro_previo = estado_portal.get(numero)
                if isinstance(registro_previo, dict) and registro_previo.get("status") == "APROVADA":
                    cc_previo = limpar_texto(registro_previo.get("centro_custo")) or _mapear_codigo_centro_custo(
                        item.get("categoria", "")
                    )
                    prot_previo = limpar_texto(registro_previo.get("protocolo")) or f"PROT-{numero}"
                    aprovacoes_rows.append(
                        {
                            "numero": numero,
                            "centro_custo": cc_previo,
                            "status": "APROVADA",
                            "protocolo": prot_previo,
                        }
                    )
                    logger.info("Fatura %s já aprovada anteriormente no portal (idempotência).", numero)
                    continue

                valor_num = item["valor_num"]
                excede_alcada = valor_num is not None and valor_num > cfg.limite_alcada

                if excede_alcada or not item["href_aprovar"]:
                    aprovacoes_rows.append(
                        {
                            "numero": numero,
                            "centro_custo": "",
                            "status": "AGUARDANDO_HUMANO",
                            "protocolo": "",
                        }
                    )
                    estado_portal[numero] = {
                        "numero": numero,
                        "centro_custo": "",
                        "status": "AGUARDANDO_HUMANO",
                        "protocolo": "",
                        "atualizado_em": datetime.now().isoformat(timespec="seconds"),
                    }
                    _salvar_estado_portal(estado_path, estado_portal)
                    logger.warning(
                        "Fatura %s (%s) valor=%s encaminhada para AGUARDANDO_HUMANO (limite_alcada=%.2f).",
                        numero,
                        item["fornecedor"],
                        item["valor_fmt"],
                        cfg.limite_alcada,
                    )
                    continue

                url_tabela = driver.current_url
                try:
                    centro_custo, protocolo, status_aprov = _executar_fluxo_aprovar(driver, item, cfg, logger)
                except Exception as exc:
                    logger.error("Erro ao aprovar fatura %s no portal: %s", numero, exc)
                    centro_custo = ""
                    protocolo = ""
                    status_aprov = "AGUARDANDO_HUMANO"

                aprovacoes_rows.append(
                    {
                        "numero": numero,
                        "centro_custo": centro_custo,
                        "status": status_aprov,
                        "protocolo": protocolo,
                    }
                )
                estado_portal[numero] = {
                    "numero": numero,
                    "centro_custo": centro_custo,
                    "status": status_aprov,
                    "protocolo": protocolo,
                    "atualizado_em": datetime.now().isoformat(timespec="seconds"),
                }
                _salvar_estado_portal(estado_path, estado_portal)

                if driver.current_url != url_tabela:
                    driver.get(url_tabela)
                    _aguardar_carregamento(driver, cfg.timeout_segundos)
                    _aguardar_linhas_tabela(driver, cfg.timeout_segundos)
                    for _ in range(num_pagina - 1):
                        if not _clicar_proxima_pagina(driver, cfg.timeout_segundos, logger):
                            break

            if not _clicar_proxima_pagina(driver, cfg.timeout_segundos, logger):
                break
            num_pagina += 1

    except Exception as exc:
        logger.exception("Erro na automação web do portal: %s", exc)
        return 1
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass

    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    with pendencias_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUNAS_PENDENCIAS, delimiter=",")
        writer.writeheader()
        writer.writerows(pendencias_rows)

    with aprovacoes_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUNAS_APROVACOES, delimiter=",")
        writer.writeheader()
        writer.writerows(aprovacoes_rows)

    logger.info(
        "Arquivos '%s' (%d item(ns)) e '%s' (%d registro(s)) gerados.",
        pendencias_csv.name,
        len(pendencias_rows),
        aprovacoes_csv.name,
        len(aprovacoes_rows),
    )
    return 0