from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _load_dotenv_if_exists(dotenv_path: Path) -> None:
    """Carrega variáveis de um arquivo .env sem sobrescrever variáveis já definidas no ambiente."""
    if not dotenv_path.exists() or not dotenv_path.is_file():
        return

    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()

        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]

        if key and key not in os.environ:
            os.environ[key] = value


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "t", "yes", "y", "sim", "s", "on"}:
        return True
    if normalized in {"0", "false", "f", "no", "n", "nao", "não", "off", ""}:
        return False
    return default


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _parse_float(raw: str | None, default: float) -> float:
    if raw is None or not raw.strip():
        return default
    cleaned = raw.strip().replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return default


def _parse_str(raw: str | None, default: str) -> str:
    if raw is None:
        return default
    return raw.strip()


@dataclass(frozen=True)
class Config:
    seu_ra: str
    bot_name: str
    max_retries: int
    timeout_segundos: float
    modo_producao: bool

    limite_alcada: float
    limite_marketing: float

    portal_login_url: str
    portal_usuario: str
    portal_senha: str

    catalogo_url: str
    cotacao_base_url: str
    erp_api_url: str
    erp_api_token: str

    smtp_host: str
    smtp_port: int
    smtp_use_tls: bool
    smtp_usuario: str
    smtp_senha: str
    email_remetente: str
    email_destinatario: str

    base_dir: Path
    repo_root: Path
    dados_dir: Path
    saida_dir: Path
    estado_dir: Path
    logs_dir: Path
    evidencias_dir: Path

    def as_display_dict(self) -> dict[str, tuple[Any, type]]:
        """Retorna campos configuráveis com valores (segredos mascarados) e seus tipos reais."""
        secret_fields = {"portal_senha", "erp_api_token", "smtp_senha"}
        skip_fields = {"base_dir", "repo_root", "dados_dir", "saida_dir", "estado_dir", "logs_dir", "evidencias_dir"}
        result: dict[str, tuple[Any, type]] = {}
        for field_name in self.__annotations__:
            if field_name in skip_fields:
                continue
            val = getattr(self, field_name)
            actual_type = type(val)
            if field_name in secret_fields:
                masked = "****" if val else ""
                result[field_name] = (masked, actual_type)
            else:
                result[field_name] = (val, actual_type)
        return result


def load_config(env_file: Path | None = None) -> Config:
    base_dir = Path(__file__).resolve().parent.parent
    repo_root = base_dir.parent

    target_env = env_file if env_file is not None else (base_dir / ".env")
    _load_dotenv_if_exists(target_env)

    return Config(
        seu_ra=_parse_str(os.getenv("SEU_RA"), "0000000"),
        bot_name=_parse_str(os.getenv("BOT_NAME"), "ContaFacilBot"),
        max_retries=_parse_int(os.getenv("MAX_RETRIES"), 3),
        timeout_segundos=_parse_float(os.getenv("TIMEOUT_SEGUNDOS"), 10.0),
        modo_producao=_parse_bool(os.getenv("MODO_PRODUCAO"), False),
        limite_alcada=_parse_float(os.getenv("LIMITE_ALCADA"), 10000.00),
        limite_marketing=_parse_float(os.getenv("LIMITE_MARKETING"), 5000.00),
        portal_login_url=_parse_str(os.getenv("PORTAL_LOGIN_URL"), "http://localhost:8000/portal/login.html"),
        portal_usuario=_parse_str(os.getenv("PORTAL_USUARIO"), ""),
        portal_senha=_parse_str(os.getenv("PORTAL_SENHA"), ""),
        catalogo_url=_parse_str(os.getenv("CATALOGO_URL"), "http://localhost:8000/catalogo/"),
        cotacao_base_url=_parse_str(os.getenv("COTACAO_BASE_URL"), "http://localhost:8000/api/cotacao"),
        erp_api_url=_parse_str(os.getenv("ERP_API_URL"), "http://localhost:8000/api/erp/lancamentos"),
        erp_api_token=_parse_str(os.getenv("ERP_API_TOKEN"), ""),
        smtp_host=_parse_str(os.getenv("SMTP_HOST"), "localhost"),
        smtp_port=_parse_int(os.getenv("SMTP_PORT"), 1025),
        smtp_use_tls=_parse_bool(os.getenv("SMTP_USE_TLS"), False),
        smtp_usuario=_parse_str(os.getenv("SMTP_USUARIO"), ""),
        smtp_senha=_parse_str(os.getenv("SMTP_SENHA"), ""),
        email_remetente=_parse_str(os.getenv("EMAIL_REMETENTE"), "robo@contafacil.local"),
        email_destinatario=_parse_str(os.getenv("EMAIL_DESTINATARIO"), "gestor@contafacil.local"),
        base_dir=base_dir,
        repo_root=repo_root,
        dados_dir=repo_root / "dados",
        saida_dir=base_dir / "saida",
        estado_dir=base_dir / "estado",
        logs_dir=base_dir / "saida" / "logs",
        evidencias_dir=base_dir / "saida" / "evidencias",
    )


def print_config(cfg: Config) -> None:
    print("=== Configuracao carregada ===")
    for name, (value, typ) in cfg.as_display_dict().items():
        print(f"{name.upper()}: {value!r} ({typ.__name__})")