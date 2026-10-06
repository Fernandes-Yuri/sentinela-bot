"""Assinaturas leves de scan/ataque conhecido (camada 1, barata, na hora).

Tudo aqui é correspondência sobre linha de request já normalizada
(método + path + query keys + UA) — nunca sobre corpo/PHI.
Retorna (nivel, motivo) ou None.
"""
from __future__ import annotations

import re

_CRIT_PATHS = re.compile(
    r"(\.env|\.git/HEAD|wp-admin|phpmyadmin|phpinfo|actuator|"
    r"\.aws/credentials|id_rsa|\.DS_Store)",
    re.IGNORECASE,
)
_TRAVERSAL = re.compile(r"(\.\./|\.\.%2f|%2e%2e)", re.IGNORECASE)
_SQLI = re.compile(
    r"(union\s+select|select\s+\*\s+from|drop\s+table|"
    r"information_schema|--|';\s*--)",
    re.IGNORECASE,
)
_XSS = re.compile(r"(<script|javascript:|onerror\s*=|onload\s*=)", re.IGNORECASE)
_TPL = re.compile(r"(\{\{\s*7\s*\*\s*7\s*\}\}|\$\{.*\})")
_SCANNER_UA = re.compile(
    r"(sqlmap|nikto|gobuster|masscan|nuclei|dirbuster|hydra|medusa)",
    re.IGNORECASE,
)


def match_signature(path: str, query: str = "", user_agent: str = "") -> tuple[str, str] | None:
    blob = f"{path}?{query}"
    if _CRIT_PATHS.search(blob):
        return ("CRIT", f"varredura de arquivo/sistema: {path[:120]}")
    if _TRAVERSAL.search(blob):
        return ("WARN", f"path traversal: {path[:120]}")
    if _SQLI.search(blob):
        return ("CRIT", f"padrão SQLi: {path[:120]}")
    if _XSS.search(blob):
        return ("WARN", f"padrão XSS: {path[:120]}")
    if _TPL.search(blob):
        return ("WARN", f"padrão template-injection: {path[:120]}")
    if user_agent and _SCANNER_UA.search(user_agent):
        return ("WARN", f"UA de scanner: {user_agent[:80]}")
    if not user_agent and path not in ("/health", "/api/app/latest"):
        return ("INFO", "sem UA fora de rota pública de versão")
    return None
