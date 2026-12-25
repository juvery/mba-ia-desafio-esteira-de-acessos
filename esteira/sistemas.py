"""Garantia 3: cada acesso é criado ou revogado uma vez só, mesmo com os sistemas falhando.

A regra é a mesma nos quatro sistemas: consultar o estado atual antes de escrever e escrever só o
que falta. Depois de um erro, ninguém presume se a escrita valeu ou não: a tentativa seguinte começa
pela consulta, e ela responde. A criação é repetida pelo nó do workflow, com limite; a revogação
insiste aqui mesmo, até o sistema voltar.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

import httpx

from . import trilha
from .config import URL_SISTEMAS

# Folgado de propósito: desistir cedo de uma escrita lenta só gera uma nova consulta à toa.
_http = httpx.AsyncClient(base_url=URL_SISTEMAS, timeout=30)


# Espera entre as tentativas de um desligamento, em segundos: começa curta e cresce até o teto.
ESPERA_INICIAL, ESPERA_MAXIMA = 0.5, 4.0


class SistemaInstavel(Exception):
    """Falha passageira ou de efeito incerto: vale repetir, começando por uma nova consulta."""


class SistemaRecusou(Exception):
    """O sistema rejeitou o conteúdo da chamada: repetir não adianta."""


async def _chamar(
    pedido_id: str, sistema: str, metodo: str, caminho: str, *esperados: int, **opcoes: Any
) -> httpx.Response:
    """Faz uma chamada e registra o resultado na trilha, qualquer que seja ele."""
    detalhe = {"sistema": sistema, "chamada": f"{metodo} {caminho}"}
    if corpo := opcoes.get("json"):
        detalhe["corpo"] = corpo
    comeco = time.perf_counter()
    try:
        resposta = await _http.request(metodo, caminho, **opcoes)
    except httpx.TransportError as erro:
        detalhe |= {"status": None, "resultado": f"sem resposta ({type(erro).__name__})"}
        raise SistemaInstavel(f"{sistema} não respondeu") from erro
    else:
        detalhe |= {
            "status": resposta.status_code,
            "resultado": "ok" if resposta.status_code in esperados else resposta.text,
        }
    finally:
        detalhe["duracao_ms"] = round((time.perf_counter() - comeco) * 1000)
        trilha.registrar(pedido_id, "chamada_sistema", detalhe)
    if resposta.status_code in esperados:
        return resposta
    # 409 na criação e 404 na remoção: o estado não era o da consulta. Consultar de novo resolve.
    if resposta.status_code >= 500 or resposta.status_code in (404, 409, 429):
        raise SistemaInstavel(f"{sistema} respondeu {resposta.status_code}")
    raise SistemaRecusou(f"{sistema} respondeu {resposta.status_code}: {resposta.text}")


def _url(*partes: str) -> str:
    return "/" + "/".join(quote(parte, safe="@") for parte in partes)


# Cada sistema sabe três coisas: quais acessos a pessoa tem, como criar e como remover. A consulta
# devolve {alvo: recurso}; o alvo é o que a remoção recebe, e só na nuvem ele difere do recurso.


class Email:
    nome = "email"

    async def consultar(self, pedido: str, email: str, _: list[str]) -> dict[str, str]:
        contas = (await _chamar(pedido, self.nome, "GET", "/email/contas", 200)).json()["contas"]
        return {email: email} if email in contas else {}

    async def criar(self, pedido: str, email: str, _: str) -> None:
        await _chamar(pedido, self.nome, "POST", "/email/contas", 201, json={"email": email})

    async def remover(self, pedido: str, email: str, _: str) -> None:
        await _chamar(pedido, self.nome, "DELETE", _url("email", "contas", email), 204)


class GitHub:
    nome = "github"

    async def consultar(self, pedido: str, email: str, times: list[str]) -> dict[str, str]:
        achados = {}
        for time_ in times:
            caminho = _url("github", "times", time_, "membros")
            membros = (await _chamar(pedido, self.nome, "GET", caminho, 200)).json()["membros"]
            if email in membros:
                achados[time_] = time_
        return achados

    async def criar(self, pedido: str, email: str, time_: str) -> None:
        caminho = _url("github", "times", time_, "membros", email)
        await _chamar(pedido, self.nome, "PUT", caminho, 200)

    async def remover(self, pedido: str, email: str, time_: str) -> None:
        caminho = _url("github", "times", time_, "membros", email)
        await _chamar(pedido, self.nome, "DELETE", caminho, 204)


class Chat:
    nome = "chat"

    async def consultar(self, pedido: str, email: str, canais: list[str]) -> dict[str, str]:
        achados = {}
        for canal in canais:
            caminho = _url("chat", "canais", canal, "membros")
            registros = (await _chamar(pedido, self.nome, "GET", caminho, 200)).json()["registros"]
            if any(registro["email"] == email for registro in registros):
                achados[canal] = canal
        return achados

    async def criar(self, pedido: str, email: str, canal: str) -> None:
        # A chave só depende do pedido e do acesso: a repetição devolve o registro anterior.
        chave = {"Idempotency-Key": f"{pedido}:{canal}:{email}"}
        caminho = _url("chat", "canais", canal, "membros")
        corpo = {"email": email}
        await _chamar(pedido, self.nome, "POST", caminho, 200, 201, json=corpo, headers=chave)

    async def remover(self, pedido: str, email: str, canal: str) -> None:
        caminho = _url("chat", "canais", canal, "membros", email)
        await _chamar(pedido, self.nome, "DELETE", caminho, 204)


class Nuvem:
    """Sem chave de idempotência: o que evita o repetido é só a consulta antes da escrita."""

    nome = "nuvem"

    async def consultar(self, pedido: str, email: str, _: list[str]) -> dict[str, str]:
        resposta = await _chamar(
            pedido, self.nome, "GET", "/nuvem/papeis", 200, params={"email": email}
        )
        return {a["id"]: a["papel"] for a in resposta.json()["atribuicoes"]}

    async def criar(self, pedido: str, email: str, papel: str) -> None:
        corpo = {"email": email, "papel": papel}
        await _chamar(pedido, self.nome, "POST", "/nuvem/papeis", 201, json=corpo)

    async def remover(self, pedido: str, _: str, id_atribuicao: str) -> None:
        await _chamar(pedido, self.nome, "DELETE", _url("nuvem", "papeis", id_atribuicao), 204)


Sistema = Email | GitHub | Chat | Nuvem
TODOS: tuple[Sistema, ...] = (Email(), GitHub(), Chat(), Nuvem())


async def criar_acessos(sistema: Sistema, pedido: str, email: str, recursos: list[str]) -> None:
    """Cria só o que a pessoa ainda não tem. Pode rodar quantas vezes for preciso."""
    if not recursos:
        return
    mudancas = _Mudancas(pedido, sistema.nome, "acesso_criado")
    atuais = set((await sistema.consultar(pedido, email, recursos)).values())
    for alvo, recurso in mudancas.incertas().items():
        if recurso in atuais:
            mudancas.confirmar(alvo, recurso, "nova consulta depois do erro")
    for recurso in recursos:
        if recurso not in atuais:
            async with mudancas.escrita(recurso, recurso):
                await sistema.criar(pedido, email, recurso)


async def revogar_acessos(sistema: Sistema, pedido: str, email: str, recursos: list[str]) -> None:
    """Remove tudo o que a pessoa tem hoje e insiste enquanto o sistema estiver instável.

    Não há limite de tentativas: desistir deixaria um ex-funcionário com acesso. `SistemaRecusou` e
    erros de programação não são repetidos.
    """
    espera = ESPERA_INICIAL
    while True:
        try:
            return await _revogar_o_que_restar(sistema, pedido, email, recursos)
        except SistemaInstavel:
            await asyncio.sleep(espera)
            espera = min(espera * 1.5, ESPERA_MAXIMA)


async def _revogar_o_que_restar(
    sistema: Sistema, pedido: str, email: str, recursos: list[str]
) -> None:
    mudancas = _Mudancas(pedido, sistema.nome, "acesso_revogado")
    atuais = await sistema.consultar(pedido, email, recursos)
    for alvo, recurso in mudancas.incertas().items():
        if alvo not in atuais:
            mudancas.confirmar(alvo, recurso, "nova consulta depois do erro")
    for alvo, recurso in atuais.items():
        async with mudancas.escrita(alvo, recurso):
            await sistema.remover(pedido, email, alvo)


class _Mudancas:
    """As escritas deste pedido num sistema: as confirmadas e as que falharam sem dizer se valeram.

    Fica na trilha, e não em memória, porque cada repetição do nó começa do zero. É o que separa
    "o acesso já existia" de "a minha escrita valeu, mas a resposta foi um erro".
    """

    def __init__(self, pedido: str, sistema: str, etapa: str) -> None:
        self.pedido, self.sistema, self.etapa = pedido, sistema, etapa

    def _alvos(self, etapa: str) -> dict[str, str]:
        itens = [item["detalhe"] for item in trilha.listar(self.pedido, etapa)]
        return {i["alvo"]: i["recurso"] for i in itens if i["sistema"] == self.sistema}

    def incertas(self) -> dict[str, str]:
        confirmadas = self._alvos(self.etapa)
        return {a: r for a, r in self._alvos("escrita_incerta").items() if a not in confirmadas}

    def confirmar(self, alvo: str, recurso: str, como: str) -> None:
        self._registrar(self.etapa, alvo, recurso, confirmado_por=como)

    @asynccontextmanager
    async def escrita(self, alvo: str, recurso: str) -> AsyncIterator[None]:
        try:
            yield
        except SistemaInstavel:
            self._registrar("escrita_incerta", alvo, recurso)
            raise
        self.confirmar(alvo, recurso, "resposta do sistema")

    def _registrar(self, etapa: str, alvo: str, recurso: str, **extra: str) -> None:
        detalhe = {"sistema": self.sistema, "recurso": recurso, "alvo": alvo, **extra}
        trilha.registrar(self.pedido, etapa, detalhe)
