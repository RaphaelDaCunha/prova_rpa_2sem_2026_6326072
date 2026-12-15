from __future__ import annotations

import argparse
import shutil
import sys
from typing import Callable

from config import Config, load_config, print_config
from modules.catalogo import raspar_catalogo
from modules.desktop import executar_desktop
from modules.email import enviar_resumo_email
from modules.erp import lancar_faturas_erp
from modules.faturas import processar_faturas
from modules.logger import setup_logger
from modules.lote import processar_lotes
from modules.portal import processar_portal

COMANDOS_VALIDOS = ("config", "lote", "desktop", "catalogo", "faturas", "erp", "portal", "email", "tudo")


def run_command(comando: str, cfg: Config, limpar_estado: bool = False) -> int:
    logger = setup_logger(cfg.logs_dir)

    if limpar_estado and cfg.estado_dir.exists():
        shutil.rmtree(cfg.estado_dir)
        logger.info("Estado anterior removido em '%s'.", cfg.estado_dir)

    cfg.saida_dir.mkdir(parents=True, exist_ok=True)
    cfg.estado_dir.mkdir(parents=True, exist_ok=True)
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    cfg.evidencias_dir.mkdir(parents=True, exist_ok=True)

    handlers: dict[str, Callable[[Config], int]] = {
        "config": lambda c: (print_config(c), 0)[1],
        "lote": processar_lotes,
        "desktop": executar_desktop,
        "catalogo": raspar_catalogo,
        "faturas": processar_faturas,
        "erp": lancar_faturas_erp,
        "portal": processar_portal,
        "email": enviar_resumo_email,
    }

    if comando == "tudo":
        sequencia = ("lote", "catalogo", "faturas", "erp", "portal", "email")
        for etapa in sequencia:
            logger.info("Iniciando etapa '%s' do fluxo 'tudo'.", etapa)
            rc = handlers[etapa](cfg)
            if rc != 0:
                logger.error("Etapa '%s' falhou com código %s. Interrompendo fluxo 'tudo'.", etapa, rc)
                return rc
        logger.info("Fluxo 'tudo' concluído com sucesso.")
        return 0

    handler = handlers.get(comando)
    if handler is None:
        logger.error("Comando desconhecido: %s", comando)
        return 1

    return handler(cfg)


def interactive_menu(cfg: Config) -> int:
    logger = setup_logger(cfg.logs_dir)
    opcoes = {
        "1": ("config", "Mostrar configuração carregada"),
        "2": ("lote", "Processar lotes de pagamento"),
        "3": ("desktop", "Lançar no ERP desktop (PyAutoGUI)"),
        "4": ("catalogo", "Raspar catálogo de preços"),
        "5": ("faturas", "Ler PDFs e gerar relatório Excel"),
        "6": ("erp", "Lançar faturas na API do ERP"),
        "7": ("portal", "Extrair pendências e aprovar no portal"),
        "8": ("email", "Enviar resumo por e-mail"),
        "9": ("tudo", "Executar fluxo completo (lote, catalogo, faturas, erp, portal, email)"),
    }

    while True:
        print("\n=== ContaFacil BPO - Robô de Contas a Pagar ===")
        for chave, (_, descricao) in opcoes.items():
            print(f"{chave} - {descricao}")
        print("0 - Sair")

        escolha = input("Escolha uma opção: ").strip()
        if escolha == "0":
            logger.info("Encerrando menu interativo.")
            return 0

        if escolha not in opcoes:
            print("Opção inválida. Tente novamente.")
            continue

        comando, _ = opcoes[escolha]
        limpar = False
        if comando == "tudo":
            resp = input("Deseja limpar o estado anterior antes de executar? (s/N): ").strip().lower()
            limpar = resp in {"s", "sim", "y", "yes"}

        try:
            rc = run_command(comando, cfg, limpar_estado=limpar)
            print(f"Comando '{comando}' finalizado com código de saída: {rc}")
        except Exception as exc:
            logger.exception("Erro inesperado ao executar '%s': %s", comando, exc)
            print(f"Erro ao executar '{comando}': {exc}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Robô de Contas a Pagar - ContaFacil BPO")
    parser.add_argument("comando", nargs="?", choices=COMANDOS_VALIDOS, help="Comando a executar")
    parser.add_argument("--limpar-estado", action="store_true", help="Apaga robo/estado antes de executar")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = load_config()
    except Exception as exc:
        print(f"Falha ao carregar configuração: {exc}", file=sys.stderr)
        return 1

    try:
        if not args.comando:
            return interactive_menu(cfg)
        return run_command(args.comando, cfg, limpar_estado=args.limpar_estado)
    except KeyboardInterrupt:
        print("\nExecução interrompida pelo usuário.")
        return 130
    except Exception as exc:
        logger = setup_logger(cfg.logs_dir)
        logger.exception("Falha fatal na execução: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())