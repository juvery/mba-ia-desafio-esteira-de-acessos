"""A API da esteira, no contrato do enunciado."""

from typing import Annotated, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from . import pedidos

app = FastAPI(title="Esteira de acessos da Nimbus")


class NovoPedido(BaseModel):
    texto: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Resposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


@app.exception_handler(pedidos.PedidoInexistente)
def _pedido_inexistente(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse({"erro": "Pedido não encontrado."}, 404)


@app.exception_handler(pedidos.PendenciaInexistente)
def _pendencia_inexistente(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse({"erro": "Não existe pendência com esse id nesse pedido."}, 409)


@app.exception_handler(pedidos.RespostaInvalida)
def _resposta_invalida(_: Request, erro: Exception) -> JSONResponse:
    return JSONResponse({"erro": str(erro)}, 422)


@app.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict[str, Any]:
    return await pedidos.abrir(corpo.texto)


@app.post("/pedidos/{pedido_id}/respostas")
async def responder_pendencia(pedido_id: str, corpo: Resposta) -> dict[str, Any]:
    return await pedidos.responder(pedido_id, corpo.pendencia_id, corpo.resposta)


@app.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> dict[str, Any]:
    return await pedidos.consultar(pedido_id)


@app.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    return await pedidos.listar_trilha(pedido_id)
