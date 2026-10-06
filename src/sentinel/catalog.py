"""Catálogo de ações — o que o bot pode sugerir, nível de aprovação e porquê.

Andares:
  toque      — reversível, impacto mínimo (ban/desban de IP).
  totp       — impacto em disponibilidade (restart, isolar/reabrir).
  totp_duplo — mata o próprio bot junto (stop da EC2): TOTP + 2º toque.

SUGGESTIONS liga cada sinal detectado à ação sugerida (ou None = só informe).
"""
from __future__ import annotations

NIVEIS = ("toque", "totp", "totp_duplo")

ACTIONS: dict[str, dict] = {
    "ban_ip": {
        "nivel": "toque",
        "titulo": "Banir IP por 24h",
        "recomendado": "Scan ou brute force ativo: estanca na hora, é reversível.",
        "ignorar_quando": "IP com cara de legítimo (teu IP, CGNAT) ou scan já cessado.",
        "expira_min": 15,
    },
    "unban_ip": {
        "nivel": "toque",
        "titulo": "Desbanir IP",
        "recomendado": "Falso positivo: usuário legítimo preso no bloqueio.",
        "ignorar_quando": "O IP voltou a atacar após o desbanimento.",
        "expira_min": 15,
    },
    "restart_gateway": {
        "nivel": "totp",
        "titulo": "Reiniciar gateway",
        "recomendado": "Spike de 5xx com /health degradado: segundos fora do ar para recuperar.",
        "ignorar_quando": "5xx isolado em rota específica (é bug, não travamento).",
        "expira_min": 15,
    },
    "isolate": {
        "nivel": "totp",
        "titulo": "Isolar EC2 (revogar 443)",
        "recomendado": "Intrusão confirmada: cala entrada/saída, preserva forense, bot segue vivo.",
        "ignorar_quando": "Ataque já cessado ou origem identificada como benigna.",
        "expira_min": 15,
    },
    "reopen": {
        "nivel": "totp",
        "titulo": "Reabrir 443",
        "recomendado": "Isolamento cumprido e causa tratada: devolve a API ao ar.",
        "ignorar_quando": "Investigação ainda aberta.",
        "expira_min": 60,
    },
    "stop_instance": {
        "nivel": "totp_duplo",
        "titulo": "Desligar EC2 (stop)",
        "recomendado": "Último recurso: congela tudo. O bot morre junto; volta só pelo console.",
        "ignorar_quando": "O isolamento (revogar 443) já contém o quadro.",
        "expira_min": 15,
    },
}

# sinal -> ação sugerida (None = só informe, sem botão de ação)
SUGGESTIONS: dict[str, str | None] = {
    "scan_sistema": "ban_ip",
    "sqli": "ban_ip",
    "traversal": "ban_ip",
    "brute_force_otp": "ban_ip",
    "brute_force_login": "ban_ip",
    "hmac_invalido": "ban_ip",
    "falso_positivo_ban": "unban_ip",
    "spike_5xx": "restart_gateway",
    "intrusao_confirmada": "isolate",
    "pos_isolamento": "reopen",
    "emergencia": "stop_instance",
    "relatorio_diario": None,
    "bounce_8080": None,
}
