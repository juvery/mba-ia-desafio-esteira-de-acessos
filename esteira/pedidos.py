"""Executa e retoma os pedidos. Cada pedido é uma sessão do ADK, gravada em SQLite."""

import asyncio
import logging
import uuid
from collections import defaultdict
from typing import Any

from google.adk.apps import App
from google.adk.events import Event
from google.adk.runners import Runner
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from . import trilha
from .config import BANCO_SESSOES, PASTA_VAR
from .workflow import esteira

APP, USUARIO = "esteira", "rh"

PASTA_VAR.mkdir(exist_ok=True)


class _SessoesEmOrdem(SqliteSessionService):
    """Mantém crescente o horário dos eventos de cada pedido.

    O ADK relê a sessão pela ordem do horário. Se o relógio da máquina recuar no meio do pedido, como
    pode acontecer no WSL, a resposta pode aparecer antes da pergunta, e a retomada falha.
    """

    async def append_event(self, session: Session, event: Event) -> Event:
        event.timestamp = max(event.timestamp, session.last_update_time + 1e-6)
        return await super().append_event(session, event)


_sessoes = _SessoesEmOrdem(str(BANCO_SESSOES))
_runner = Runner(
    app=App(name=APP, root_agent=esteira, plugins=[trilha.PluginTrilha()]),
    session_service=_sessoes,
)
# Uma execução por vez em cada pedido: a segunda resposta igual só entra depois da primeira.
_travas: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_log = logging.getLogger("esteira")


class PedidoInexistente(Exception):
    pass


class PendenciaInexistente(Exception):
    pass


class RespostaInvalida(Exception):
    pass


async def _sessao(pedido_id: str) -> Session:
    """A sessão com exatamente esse id. O ADK também acha " id ", que aqui é outro pedido."""
    sessao = await _sessoes.get_session(app_name=APP, user_id=USUARIO, session_id=pedido_id)
    if sessao is None or sessao.id != pedido_id:
        raise PedidoInexistente
    return sessao


def _pendencia(eventos: list[Event]) -> dict[str, Any] | None:
    """A última pergunta do workflow que ainda não tem resposta na sessão."""
    abertas: dict[str, dict[str, Any]] = {}
    for evento in eventos:
        for chamada in evento.get_function_calls():
            if chamada.id in (evento.long_running_tool_ids or ()):
                args = chamada.args
                abertas[chamada.id] = {
                    "id": chamada.id,
                    "tipo": args["payload"]["tipo"],
                    "mensagem": args["message"],
                    **args["payload"],
                }
        for resposta in evento.get_function_responses():
            abertas.pop(resposta.id, None)
    return next(reversed(abertas.values()), None)


async def _executar(pedido_id: str, parte: types.Part) -> None:
    """Roda o workflow até ele concluir ou parar numa pergunta."""
    mensagem = types.Content(role="user", parts=[parte])
    try:
        async for _ in _runner.run_async(
            user_id=USUARIO, session_id=pedido_id, new_message=mensagem
        ):
            pass
    except Exception:
        # O plugin já pôs o erro na trilha; sem situação gravada, o pedido aparece como falhou.
        _log.exception("O pedido %s parou por um erro", pedido_id)


async def _montar(pedido_id: str) -> dict[str, Any]:
    sessao = await _sessao(pedido_id)
    pendencia = _pendencia(sessao.events)
    acessos = {
        nome: [
            {"sistema": item["detalhe"]["sistema"], "recurso": item["detalhe"]["recurso"]}
            for item in trilha.listar(pedido_id, etapa)
        ]
        for nome, etapa in (("criados", "acesso_criado"), ("revogados", "acesso_revogado"))
    }
    return {
        "pedido_id": pedido_id,
        "situacao": "aguardando_resposta" if pendencia else sessao.state.get("situacao", "falhou"),
        "pendencia": pendencia,
        "pedido": sessao.state.get("pedido"),
        "acessos": acessos,
    }


async def abrir(texto: str) -> dict[str, Any]:
    pedido_id = uuid.uuid4().hex
    async with _travas[pedido_id]:
        await _sessoes.create_session(app_name=APP, user_id=USUARIO, session_id=pedido_id)
        await _executar(pedido_id, types.Part(text=texto))
        return await _montar(pedido_id)


async def consultar(pedido_id: str) -> dict[str, Any]:
    await _sessao(pedido_id)
    async with _travas[pedido_id]:  # o contrato não tem "em andamento": espera a execução parar
        return await _montar(pedido_id)


async def responder(pedido_id: str, pendencia_id: str, resposta: dict[str, Any]) -> dict[str, Any]:
    """Devolve a resposta humana ao nó que a espera, como a FunctionResponse da pausa dele."""
    await _sessao(pedido_id)
    async with _travas[pedido_id]:
        pendencia = _pendencia((await _sessao(pedido_id)).events)
        if pendencia is None or pendencia["id"] != pendencia_id:
            raise PendenciaInexistente
        parte = types.Part(
            function_response=types.FunctionResponse(
                id=pendencia_id,
                name="adk_request_input",
                response=_validar(pendencia["tipo"], resposta),
            )
        )
        await _executar(pedido_id, parte)
        return await _montar(pedido_id)


def _validar(tipo: str, resposta: dict[str, Any]) -> dict[str, Any]:
    if tipo == "aprovacao":
        if isinstance(resposta.get("aprovado"), bool):  # "false" ou 1 não valem como decisão
            return {"aprovado": resposta["aprovado"]}
        raise RespostaInvalida('Esta pendência espera {"aprovado": true} ou {"aprovado": false}.')
    texto = resposta.get("texto")
    if isinstance(texto, str) and texto.strip():
        return {"texto": texto}
    raise RespostaInvalida('Esta pendência espera {"texto": "..."}.')


async def listar_trilha(pedido_id: str) -> list[dict[str, Any]]:
    await _sessao(pedido_id)
    return trilha.listar(pedido_id)
