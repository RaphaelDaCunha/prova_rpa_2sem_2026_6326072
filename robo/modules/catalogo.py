from __future__ import annotations

import csv
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

from config import Config
from modules.logger import setup_logger

COLUNAS_CATALOGO = ["sku", "nome", "fornecedor", "preco", "em_promocao"]


def _limpar_texto(texto: str | None) -> str:
    if not texto:
        return ""
    return re.sub(r"\s+", " ", texto).strip()


def _parse_preco(raw: str | None) -> float | None:
    texto = _limpar_texto(raw)
    if not texto:
        return None
    limpo = re.sub(r"R\$|US\$|EUR", "", texto, flags=re.IGNORECASE)
    limpo = re.sub(r"\s+", "", limpo)
    if not limpo:
        return None
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    m = re.search(r"[+-]?\d+(?:\.\d+)?", limpo)
    if not m:
        return None
    try:
        return round(float(m.group(0)), 2)
    except ValueError:
        return None


def _carregar_robot_parser(catalogo_url: str, timeout: float) -> RobotFileParser:
    parsed = urlparse(catalogo_url)
    base_origin = f"{parsed.scheme}://{parsed.netloc}"
    robots_url = f"{base_origin}/robots.txt"

    rp = RobotFileParser()
    rp.set_url(robots_url)
    try:
        resp = requests.get(robots_url, timeout=timeout)
        if resp.status_code == 200:
            rp.parse(resp.text.splitlines())
        else:
            rp.read()
    except Exception:
        rp.read()
    return rp


def _extrair_produtos_da_pagina(soup: BeautifulSoup) -> list[dict[str, str]]:
    produtos: list[dict[str, str]] = []

    cards = soup.select("[data-sku], .produto, .product-card, .card, article.produto, tr.produto")
    if not cards:
        # Fallback para tabelas ou blocos genéricos caso o HTML use outra classe
        for tr in soup.select("table tr"):
            cols = [_limpar_texto(td.get_text(" ", strip=True)) for td in tr.find_all(["td", "th"])]
            if len(cols) >= 4 and cols[0].lower() != "sku":
                preco_num = _parse_preco(cols[3])
                if preco_num is not None:
                    produtos.append(
                        {
                            "sku": cols[0],
                            "nome": cols[1],
                            "fornecedor": cols[2],
                            "preco": f"{preco_num:.2f}",
                            "em_promocao": "nao",
                        }
                    )
        return produtos

    for card in cards:
        sku = _limpar_texto(card.get("data-sku"))
        if not sku:
            sku_el = card.select_one("[class*='sku'], [data-campo='sku']")
            sku = _limpar_texto(sku_el.get_text(" ", strip=True) if sku_el else "")

        nome_el = card.select_one(
            "[data-campo='nome'], .nome, .titulo, .product-title, .card-title, h2, h3, h4"
        )
        nome = _limpar_texto(nome_el.get_text(" ", strip=True) if nome_el else "")

        forn_el = card.select_one(
            "[data-campo='fornecedor'], .fornecedor, .supplier, .marca, [class*='fornecedor']"
        )
        fornecedor = _limpar_texto(forn_el.get_text(" ", strip=True) if forn_el else "")

        promo_el = card.select_one(
            "[data-campo='preco_promo'], [data-campo='promocao'], .preco-promo, .preco-promocional, .promo, .promocao, ins"
        )
        regular_el = card.select_one(
            "[data-campo='preco'], [data-campo='preco_regular'], .preco-regular, .preco, .valor, del"
        )

        preco_promo = _parse_preco(promo_el.get_text(" ", strip=True) if promo_el else "")
        preco_regular = _parse_preco(regular_el.get_text(" ", strip=True) if regular_el else "")

        if not regular_el and not promo_el:
            # Tenta extrair preço de texto do card caso não haja classe específica
            card_txt = card.get_text(" ", strip=True)
            m_valor = re.search(r"R\$\s*[\d.,]+", card_txt)
            if m_valor:
                preco_regular = _parse_preco(m_valor.group(0))

        if preco_promo is not None and preco_promo > 0:
            preco_efetivo = preco_promo
            em_promocao = "sim"
        elif preco_regular is not None and preco_regular > 0:
            preco_efetivo = preco_regular
            em_promocao = "nao"
        else:
            continue

        if not sku:
            continue

        produtos.append(
            {
                "sku": sku,
                "nome": nome,
                "fornecedor": fornecedor,
                "preco": f"{preco_efetivo:.2f}",
                "em_promocao": em_promocao,
            }
        )

    return produtos


def _encontrar_link_proxima(soup: BeautifulSoup, current_url: str) -> str | None:
    candidatos = soup.select("a[rel='next'], a.next, a.proxima, .pagination a, nav a, a")
    for a in candidatos:
        texto = _limpar_texto(a.get_text(" ", strip=True)).lower()
        aria = _limpar_texto(a.get("aria-label")).lower()
        href = _limpar_texto(a.get("href"))
        if not href or href in {"#", "javascript:void(0)"}:
            continue
        if "próxima" in texto or "proxima" in texto or "next" in texto or "próxima" in aria or "proxima" in aria:
            return urljoin(current_url, href)
    return None


def raspar_catalogo(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    user_agent = f"ContaFacilBot/1.0 (RA {cfg.seu_ra})"
    headers = {"User-Agent": user_agent}

    rp = _carregar_robot_parser(cfg.catalogo_url, cfg.timeout_segundos)
    crawl_delay = rp.crawl_delay(user_agent)
    if crawl_delay is None:
        crawl_delay = rp.crawl_delay("*")
    delay_seg = float(crawl_delay) if crawl_delay is not None else 0.0

    logger.info("Iniciando raspagem do catálogo em '%s' (Crawl-delay=%s).", cfg.catalogo_url, delay_seg)

    visitadas: set[str] = set()
    itens_por_sku: dict[str, dict[str, str]] = {}
    url_atual: str | None = cfg.catalogo_url

    try:
        while url_atual and url_atual not in visitadas:
            visitadas.add(url_atual)

            if not rp.can_fetch(user_agent, url_atual):
                logger.warning("Caminho bloqueado pelo robots.txt: %s", url_atual)
                break

            resp = requests.get(url_atual, headers=headers, timeout=cfg.timeout_segundos)
            if resp.status_code != 200:
                logger.error("Falha HTTP %s ao acessar '%s'.", resp.status_code, url_atual)
                return 1

            soup = BeautifulSoup(resp.text, "html.parser")
            produtos_pagina = _extrair_produtos_da_pagina(soup)
            logger.info("Página '%s' retornou %d produto(s).", url_atual, len(produtos_pagina))

            for item in produtos_pagina:
                itens_por_sku[item["sku"]] = item

            proxima_url = _encontrar_link_proxima(soup, url_atual)
            url_atual = proxima_url

            if url_atual and delay_seg > 0:
                time.sleep(delay_seg)
    except Exception as exc:
        logger.exception("Erro durante a raspagem do catálogo: %s", exc)
        return 1

    ordenados = sorted(itens_por_sku.values(), key=lambda x: x["sku"])
    saida_csv = cfg.saida_dir / "catalogo.csv"
    cfg.saida_dir.mkdir(parents=True, exist_ok=True)

    with saida_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUNAS_CATALOGO, delimiter=",")
        writer.writeheader()
        writer.writerows(ordenados)

    logger.info("Arquivo '%s' gerado com %d produto(s) ordenados por SKU.", saida_csv.name, len(ordenados))
    return 0