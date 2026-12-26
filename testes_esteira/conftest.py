import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from processos import RAIZ, subir

VAZIO = {"email": False, "times_github": [], "canais": [], "papeis_nuvem": []}


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _esperar(url: str, processo: subprocess.Popen[bytes]) -> None:
    for _ in range(240):
        try:
            httpx.get(url, timeout=2)
            return
        except httpx.TransportError:
            assert processo.poll() is None, f"{url}: o processo terminou"
            time.sleep(0.25)
    raise AssertionError(f"{url} não respondeu")


class Ambiente:
    """Os dois simuladores e a API, em portas livres e com bancos numa pasta temporária."""

    def __init__(self, pasta: Path) -> None:
        self.pasta = pasta
        self.portas = [_porta_livre() for _ in range(3)]
        api, sistemas, diretorio = self.portas
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{api}", timeout=120)
        self.nimbus = httpx.Client(base_url=f"http://127.0.0.1:{sistemas}", timeout=30)
        self.simuladores = [
            subir("sistemas", pasta, sistemas),
            subir("diretorio", pasta, diretorio),
        ]
        self.api = subir("api", pasta, *self.portas)
        _esperar(f"http://127.0.0.1:{sistemas}/admin/falhas", self.simuladores[0])
        _esperar(f"http://127.0.0.1:{diretorio}/mcp", self.simuladores[1])
        _esperar(f"http://127.0.0.1:{api}/docs", self.api)

    def parar_api(self) -> None:
        self.api.kill()
        self.api.wait()

    def reiniciar_api(self) -> None:
        self.parar_api()
        self.api = subir("api", self.pasta, *self.portas)
        _esperar(f"{self.http.base_url}/docs", self.api)

    def encerrar(self) -> None:
        for processo in (self.api, *self.simuladores):
            processo.kill()
            processo.wait()

    def recuar_relogio(self) -> None:
        (self.pasta / "recuar").touch()

    def _roteirizar(self, leituras: tuple[dict[str, Any], ...]) -> None:
        (self.pasta / "leituras.json").write_text(json.dumps(leituras), encoding="utf-8")

    def abrir(self, texto: str, *leituras: dict[str, Any]) -> dict[str, Any]:
        self._roteirizar(leituras)
        resposta = self.http.post("/pedidos", json={"texto": texto})
        assert resposta.status_code == 201, resposta.text
        return resposta.json()

    def responder(
        self, pedido: dict[str, Any], resposta: dict[str, Any], *leituras: dict[str, Any], id_=None
    ) -> httpx.Response:
        self._roteirizar(leituras)
        corpo = {"pendencia_id": pedido["pendencia"]["id"], "resposta": resposta}
        return self.http.post(f"/pedidos/{id_ or pedido['pedido_id']}/respostas", json=corpo)

    def trilha(self, pedido: dict[str, Any]) -> list[dict[str, Any]]:
        return self.http.get(f"/pedidos/{pedido['pedido_id']}/trilha").json()

    def estado(self, email: str) -> dict[str, Any]:
        return self.nimbus.get("/admin/estado", params={"email": email}).json()

    def registro(self) -> list[dict[str, Any]]:
        return self.nimbus.get("/admin/registro").json()

    def escritas(self) -> list[dict[str, Any]]:
        return [c for c in self.registro() if c["efeito"] != "nenhum"]

    def falhas(self, **modos: tuple[str, int]) -> None:
        corpo = {s: {"modo": modo, "vezes": vezes} for s, (modo, vezes) in modos.items()}
        self.nimbus.post("/admin/falhas", json=corpo).raise_for_status()

    def verificar(self, email: str, *opcoes: str) -> int:
        codigo = "import sys; from nimbus.verificar import main; sys.exit(main())"
        argumentos = ["--pessoa", email, *opcoes, "--url", str(self.nimbus.base_url)]
        return subprocess.run(
            [sys.executable, "-c", codigo, *argumentos], cwd=RAIZ, capture_output=True, check=False
        ).returncode

    def perfil(self, email: str, time_: str, cargo: str, nivel: str, *opcoes: str) -> int:
        return self.verificar(email, "--time", time_, "--cargo", cargo, "--nivel", nivel, *opcoes)


@pytest.fixture(scope="session")
def _ambiente(tmp_path_factory: pytest.TempPathFactory):
    os.environ["NIMBUS_ESPERA_MS"] = "20"  # a escrita simulada leva 800 ms por padrão
    ambiente = Ambiente(tmp_path_factory.mktemp("esteira"))
    yield ambiente
    ambiente.encerrar()


@pytest.fixture
def amb(_ambiente: Ambiente) -> Ambiente:
    """Simuladores no estado inicial. Os bancos da API continuam: cada teste usa pessoas próprias."""
    _ambiente.nimbus.post("/admin/reset").raise_for_status()
    return _ambiente
