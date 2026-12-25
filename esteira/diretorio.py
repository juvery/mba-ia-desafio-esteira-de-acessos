"""Cliente do diretório da empresa. Toda consulta passa pelo servidor MCP."""

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .config import URL_DIRETORIO


class DiretorioIndisponivel(Exception):
    """O servidor MCP não respondeu: vale tentar de novo."""


async def _consultar(ferramenta: str, **argumentos: str) -> dict[str, Any]:
    try:
        async with (
            streamablehttp_client(URL_DIRETORIO) as (leitura, escrita, _),
            ClientSession(leitura, escrita) as sessao,
        ):
            await sessao.initialize()
            resultado = await sessao.call_tool(ferramenta, argumentos)
            if resultado.isError:
                raise RuntimeError(resultado.content)
            return json.loads(resultado.content[0].text)
    except Exception as erro:
        raise DiretorioIndisponivel(f"{ferramenta}: {erro}") from erro


async def listar_times() -> list[dict[str, Any]]:
    """Times com id, nome e gestor."""
    return (await _consultar("listar_times"))["times"]


async def listar_cargos_e_niveis() -> tuple[list[dict[str, Any]], list[str]]:
    resposta = await _consultar("listar_cargos")
    return resposta["cargos"], resposta["niveis"]


async def buscar_colaborador(nome_ou_email: str) -> dict[str, Any] | None:
    """O colaborador ativo com esse nome completo ou e-mail, ou None."""
    achado = await _consultar("consultar_colaborador", nome_ou_email=nome_ou_email)
    return achado if achado["encontrado"] and achado["situacao"] == "ativo" else None
