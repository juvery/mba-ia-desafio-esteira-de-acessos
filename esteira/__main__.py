"""Sobe a API: uv run python -m esteira"""

import logging
import os

import uvicorn

from .config import HOST, PORTA
from .sistemas import SistemaInstavel


def _sem_falha_esperada(registro: logging.LogRecord) -> bool:
    """Tira do console o traceback das falhas que a repetição resolve; elas estão na trilha."""
    return not (registro.exc_info and isinstance(registro.exc_info[1], SistemaInstavel))


def main() -> None:
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit("GOOGLE_API_KEY não definida. Copie .env.example para .env e preencha.")
    from .api import app

    logging.getLogger("google_adk.google.adk.workflow._node_runner").addFilter(_sem_falha_esperada)
    # O limite no encerramento evita que um desligamento em andamento, que insiste sem prazo,
    # prenda o Ctrl+C.
    uvicorn.run(app, host=HOST, port=PORTA, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
