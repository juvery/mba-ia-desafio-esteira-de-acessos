"""Caminhos, endereços e variáveis de ambiente."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

CAMINHO_POLITICA = RAIZ / "dados" / "politica.json"
PASTA_VAR = RAIZ / "var"  # fora do Git
BANCO_SESSOES = PASTA_VAR / "sessoes.db"
BANCO_TRILHA = PASTA_VAR / "trilha.db"

# O "or" cobre a variável que existe no .env, mas está em branco.
MODELO_LEITOR = os.getenv("MODELO_LEITOR") or "gemini-3.5-flash-lite"

# 127.0.0.1, e não localhost: no Windows, localhost tenta o IPv6 antes e custa ~2 s por chamada.
URL_SISTEMAS = "http://127.0.0.1:8100"
URL_DIRETORIO = "http://127.0.0.1:8765/mcp"
HOST = "127.0.0.1"
PORTA = 8000
