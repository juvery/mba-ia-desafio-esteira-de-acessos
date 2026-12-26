"""Processos usados pelos testes. Uso: python processos.py <sistemas|diretorio|api> <pasta> <portas>

A API é a de verdade, com o ADK, os bancos e as chamadas reais. Só o modelo é trocado: cada leitura
sai de <pasta>/leituras.json, e {"presa": true} é uma chamada que nunca responde. Assim os testes
não gastam cota nem dependem do que o Gemini responde. O arquivo <pasta>/recuar, ou uma leitura
{"recuar": true} antes da verdadeira, faz o relógio da API voltar 5 segundos.
"""

import asyncio
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

# Os simuladores rodam em processos à parte, só com a porta e o log trocados. A pasta nimbus/ não
# muda, e a esteira continua sem importar nada dela.
SIMULADORES = {
    "sistemas": "import nimbus.sistemas as s; s.PORTA = {porta}; s.main()",
    "diretorio": (
        "import pathlib, nimbus.diretorio_mcp as d; d.mcp.settings.port = {porta};"
        " d.CAMINHO_LOG = pathlib.Path({log!r}); d.main()"
    ),
}


def comando(nome: str, pasta: Path, porta: int, *outras: int) -> list[str]:
    if nome in SIMULADORES:
        codigo = SIMULADORES[nome].format(porta=porta, log=str(pasta / "consultas.log"))
        return [sys.executable, "-c", codigo]
    return [sys.executable, __file__, str(pasta), str(porta), *map(str, outras)]


def subir(nome: str, pasta: Path, porta: int, *outras: int) -> subprocess.Popen[bytes]:
    with (pasta / f"{nome}.log").open("ab") as log:
        return subprocess.Popen(
            comando(nome, pasta, porta, *outras), cwd=RAIZ, stdout=log, stderr=log
        )


def _relogio_que_recua(sinal: Path) -> None:
    """Troca time.time() deste processo: cada vez que o arquivo aparece, a hora volta 5 segundos."""
    hora_certa, atraso = time.time, 0

    def hora() -> float:
        nonlocal atraso
        if sinal.exists():
            with contextlib.suppress(OSError):  # o arquivo pode ainda estar aberto no teste
                sinal.unlink()
                atraso += 5
        return hora_certa() - atraso

    time.time = hora


def _api(pasta: Path, porta: int, sistemas_: int, diretorio: int) -> None:
    _relogio_que_recua(pasta / "recuar")  # antes do ADK, que guarda a função ao ser importado

    from esteira import config

    config.PASTA_VAR = pasta
    config.BANCO_SESSOES, config.BANCO_TRILHA = pasta / "sessoes.db", pasta / "trilha.db"
    config.URL_SISTEMAS = f"http://127.0.0.1:{sistemas_}"
    config.URL_DIRETORIO = f"http://127.0.0.1:{diretorio}/mcp"

    import httpx
    import uvicorn
    from google.adk.models import BaseLlm, LlmResponse
    from google.genai import types

    from esteira import leitura

    class Roteiro(BaseLlm):
        async def generate_content_async(self, llm_request, stream=False):
            arquivo = pasta / "leituras.json"
            proxima, *resto = json.loads(arquivo.read_text(encoding="utf-8"))
            if "recuar" in proxima:
                (pasta / "recuar").touch()
                proxima, *resto = resto
            arquivo.write_text(json.dumps(resto), encoding="utf-8")
            if "presa" in proxima:
                await asyncio.sleep(3600)
            parte = types.Part(text=json.dumps(proxima))
            yield LlmResponse(content=types.Content(role="model", parts=[parte]))

    leitura.leitor.model = Roteiro(model="roteiro")
    if leitura.leitor.timeout:  # só encolhe o limite que a aplicação tiver
        leitura.leitor.timeout = 3
    from esteira import sistemas, workflow  # depois da troca: o grafo copia o agente ao ser montado

    class Recusa(httpx.AsyncHTTPTransport):
        """Com o arquivo <pasta>/recusar, as remoções de e-mail são negadas. Os simuladores não têm
        esse modo de falha."""

        async def handle_async_request(self, request):
            remocao = request.method == "DELETE" and request.url.path.startswith("/email")
            if remocao and (pasta / "recusar").exists():
                return httpx.Response(403, text="remoção negada", request=request)
            return await super().handle_async_request(request)

    sistemas._http = httpx.AsyncClient(base_url=config.URL_SISTEMAS, transport=Recusa(), timeout=30)
    # Só o tempo de espera encolhe; o número de tentativas é o da aplicação.
    sistemas.ESPERA_INICIAL = sistemas.ESPERA_MAXIMA = 0.02
    workflow.REPETICAO.initial_delay = workflow.REPETICAO.max_delay = 0.02

    from esteira.api import app

    uvicorn.run(app, host="127.0.0.1", port=porta)


if __name__ == "__main__":
    _api(Path(sys.argv[1]), *map(int, sys.argv[2:]))
