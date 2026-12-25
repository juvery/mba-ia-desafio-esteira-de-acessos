"""Trilha de auditoria: uma tabela em SQLite, só de inclusão, com o que aconteceu em cada pedido."""

import json
import sqlite3
from datetime import datetime
from typing import Any

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins import BasePlugin
from google.genai import types

from .config import BANCO_TRILHA

_conexao: sqlite3.Connection | None = None


def _banco() -> sqlite3.Connection:
    global _conexao
    if _conexao is None:
        BANCO_TRILHA.parent.mkdir(exist_ok=True)
        _conexao = sqlite3.connect(BANCO_TRILHA, isolation_level=None)  # grava na hora
        _conexao.execute(
            "CREATE TABLE IF NOT EXISTS trilha ("
            " seq INTEGER PRIMARY KEY AUTOINCREMENT, pedido_id TEXT NOT NULL,"
            " horario TEXT NOT NULL, etapa TEXT NOT NULL, detalhe TEXT NOT NULL)"
        )
        _conexao.execute("CREATE INDEX IF NOT EXISTS trilha_pedido ON trilha (pedido_id, seq)")
    return _conexao


def registrar(pedido_id: str, etapa: str, detalhe: dict[str, Any]) -> None:
    horario = datetime.now().astimezone().isoformat(timespec="milliseconds")
    _banco().execute(
        "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
        (pedido_id, horario, etapa, json.dumps(detalhe, ensure_ascii=False)),
    )


def listar(pedido_id: str, etapa: str | None = None) -> list[dict[str, Any]]:
    """Os itens do pedido em ordem, de todas as etapas ou de uma só."""
    linhas = _banco().execute(
        "SELECT horario, etapa, detalhe FROM trilha"
        " WHERE pedido_id = ? AND (? IS NULL OR etapa = ?) ORDER BY seq",
        (pedido_id, etapa, etapa),
    )
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]


class PluginTrilha(BasePlugin):
    """Registra o que entra e sai do workflow: textos do RH, perguntas, respostas e erros.

    O que o plugin não enxerga é registrado onde acontece: a leitura do agente e a decisão do
    gestor nos nós (workflow.py) e as chamadas HTTP no cliente dos sistemas (sistemas.py).
    """

    def __init__(self) -> None:
        super().__init__(name="trilha")

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> None:
        pedido_id = invocation_context.session.id
        for parte in user_message.parts or []:
            if parte.function_response:
                resposta = parte.function_response
                detalhe = {"pendencia_id": resposta.id, "resposta": resposta.response}
                registrar(pedido_id, "resposta_recebida", detalhe)
            else:
                registrar(pedido_id, "pedido_recebido", {"texto": parte.text})

    async def on_event_callback(
        self, *, invocation_context: InvocationContext, event: Event
    ) -> None:
        for chamada in event.get_function_calls():
            if chamada.id in (event.long_running_tool_ids or ()):
                detalhe = {
                    "pendencia_id": chamada.id,
                    "mensagem": chamada.args["message"],
                    **chamada.args["payload"],
                }
                registrar(invocation_context.session.id, "pergunta_feita", detalhe)

    async def on_run_error_callback(
        self, *, invocation_context: InvocationContext, error: Exception
    ) -> None:
        detalhe = {"erro": f"{type(error).__name__}: {error}"}
        registrar(invocation_context.session.id, "falha_na_execucao", detalhe)
