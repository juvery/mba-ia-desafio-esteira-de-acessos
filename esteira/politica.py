"""Garantia 1: a lista de acessos sai de dados/politica.json, calculada em código."""

import json
from typing import Any

from .config import CAMINHO_POLITICA

# Sistema que atende cada chave da política. O e-mail é um booleano e fica à parte.
CHAVES = {"github": "times_github", "chat": "canais", "nuvem": "papeis_nuvem"}
SISTEMAS = ("email", *CHAVES)

Recursos = dict[str, list[str]]  # sistema -> recursos


def _politica() -> dict[str, Any]:
    return json.loads(CAMINHO_POLITICA.read_text(encoding="utf-8"))


def _somar(camadas: list[dict[str, Any]]) -> Recursos:
    """União das camadas, sem repetir e na ordem da política."""
    return {
        sistema: list(dict.fromkeys(r for camada in camadas for r in camada.get(chave, [])))
        for sistema, chave in CHAVES.items()
    }


def acessos_previstos(time: str, nivel: str, email: str) -> tuple[Recursos, Recursos]:
    """Acessos de um time e um nível, separados em (não sensíveis, sensíveis).

    Time ou nível fora da política levanta KeyError: é melhor parar do que criar a menos.
    """
    politica = _politica()
    camadas = [politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel]]
    previstos = _somar(camadas)
    marcados = _somar([politica["sensiveis"]])
    normais = {s: [r for r in rs if r not in marcados[s]] for s, rs in previstos.items()}
    sensiveis = {s: [r for r in rs if r in marcados[s]] for s, rs in previstos.items()}
    normais["email"] = [email] if any(c.get("email") for c in camadas) else []
    sensiveis["email"] = []
    return normais, sensiveis


def recursos_conhecidos(email: str) -> Recursos:
    """Tudo o que a política cita, inclusive o sensível: onde o desligamento procura sobras."""
    politica = _politica()
    camadas = [
        politica["todos"],
        *politica["por_time"].values(),
        *politica["por_nivel"].values(),
        politica["sensiveis"],
    ]
    return {"email": [email], **_somar(camadas)}
