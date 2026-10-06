"""TOTP do sentinela — segundo fator das ações totp/totp_duplo.

Propriedades: janela ±1 passo (30 s), anti-replay (passo usado morre),
throttle (5 erros seguidos travam aprovações por 15 min), normaliza
"482 913" -> "482913". Falha nunca quebra o alerta — só nega a ação.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

import pyotp

STEP = 30
WINDOW = 1


@dataclass
class TotpGate:
    max_errors: int = 5
    lock_s: int = 900
    _used_steps: set[int] = field(default_factory=set)
    _errors: deque[float] = field(default_factory=deque)
    _locked_until: float = 0.0

    def locked(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) < self._locked_until

    def verify(self, secret: str, code: str, now: float | None = None) -> tuple[bool, str]:
        now = now if now is not None else time.time()
        if self.locked(now):
            return False, "aprovacoes travadas por excesso de erros"
        digits = "".join(ch for ch in code if ch.isdigit())
        if len(digits) != 6:
            return False, "codigo deve ter 6 digitos"
        totp = pyotp.TOTP(secret)
        step = int(now // STEP)
        for delta in range(-WINDOW, WINDOW + 1):
            candidate = step + delta
            if candidate in self._used_steps:
                continue
            if totp.at(candidate * STEP) == digits:
                self._used_steps.add(candidate)
                self._errors.clear()
                # poda passos mortos para não crescer sem limite
                self._used_steps = {s for s in self._used_steps if s >= step - 2}
                return True, "ok"
        self._errors.append(now)
        while self._errors and now - self._errors[0] > self.lock_s:
            self._errors.popleft()
        if len(self._errors) >= self.max_errors:
            self._locked_until = now + self.lock_s
            return False, "5 erros: aprovacoes travadas por 15 min"
        return False, "codigo invalido"
