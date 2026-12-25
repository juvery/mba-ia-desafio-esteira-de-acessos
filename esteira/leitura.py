"""O agente que lê o pedido e a conferência, em código, do que ele leu.

O modelo só recorta trechos do texto. Quem decide se o trecho vale, e a que time, cargo, nível ou
pessoa ele corresponde, é este módulo, contra o diretório consultado por MCP.
"""

import re
import unicodedata
from typing import Any, Literal

from google.adk import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmResponse
from google.adk.workflow import RetryConfig
from pydantic import BaseModel, Field

from . import diretorio
from .config import MODELO_LEITOR

INSTRUCAO = """\
Você lê pedidos que o RH da Nimbus escreve em português e recorta os dados deles. Você não decide
acessos, não corrige e não completa nada.

Preencha cada campo só com o que está escrito na mensagem, copiando o trecho exato, no gênero e na
grafia em que aparece. O que não estiver escrito fica null.

- tipo: "admissao" quando alguém entra na empresa; "desligamento" quando alguém sai dela. Qualquer
  outra coisa (mudança de time, promoção, férias) ou dúvida: null.
- pessoas: o nome completo, ou o e-mail, de quem entra ou sai. Não inclua gestores, quem escreve o
  pedido nem outras pessoas citadas.
- time: só o nome do time, área ou squad em que a pessoa vai trabalhar, sem a palavra "time". O
  cargo não revela o time: "engenheira de dados" não quer dizer time de Dados.
- cargo: só o cargo, sem o nível ("engenheira de software", não "engenheira de software plena").
- nivel: só a senioridade (como "júnior", "plena" ou "sênior").

Exemplo: "A Joana Reis começa dia 5 como analista de produto sênior, com a Lia de gestora" vira
tipo "admissao", pessoas ["Joana Reis"], time null, cargo "analista de produto", nivel "sênior".

Quando a mensagem trouxer PERGUNTA e RESPOSTA, recorte apenas da RESPOSTA. A pergunta só serve para
entender respostas curtas: a "Qual é o time?", a resposta "Risco" preenche o campo time.
"""


class Leitura(BaseModel):
    """O que o modelo devolve: trechos citados, nunca identificadores nem acessos."""

    tipo: Literal["admissao", "desligamento"] | None = Field(None, description="Tipo do pedido")
    pessoas: list[str] = Field(default_factory=list, description="Quem entra ou sai")
    time: str | None = Field(None, description="Trecho que cita o time")
    cargo: str | None = Field(None, description="Trecho que cita o cargo, sem o nível")
    nivel: str | None = Field(None, description="Trecho que cita o nível")


class Pedido(BaseModel):
    """O pedido estruturado. Time, cargo e nível são ids do diretório."""

    tipo: Literal["admissao", "desligamento"] | None = None
    pessoa: str | None = None
    time: str | None = None
    cargo: str | None = None
    nivel: str | None = None


class Conferencia(BaseModel):
    """Resultado da conferência. Com `perguntas`, nada pode ser criado ainda."""

    pedido: Pedido
    email: str | None = None
    gestor: dict[str, Any] | None = None
    perguntas: list[str] = []


class RespostaVazia(Exception):
    """O modelo não devolveu texto: a exceção faz o RetryConfig repetir a chamada."""


def _recusar_vazia(callback_context: CallbackContext, llm_response: LlmResponse) -> None:
    partes = llm_response.content.parts if llm_response.content else None
    if not llm_response.partial and not any(p.text and not p.thought for p in partes or []):
        raise RespostaVazia(llm_response.error_message or "o modelo devolveu uma resposta vazia")


leitor = Agent(
    name="leitor",
    model=MODELO_LEITOR,
    instruction=INSTRUCAO,
    output_schema=Leitura,
    include_contents="none",  # cada leitura vê só a própria mensagem, montada por preparar_leitura
    after_model_callback=_recusar_vazia,
    retry_config=RetryConfig(max_attempts=5, initial_delay=2, max_delay=20, jitter=0),
)


# Comparação de texto: sem acento, sem maiúscula, sem gênero e sem plural.

_LIGACOES = set(
    "a as o os e de da das do dos em na nas no nos para pra sr sra senhor senhora"
    " time equipe squad area setor cargo nivel".split()
)


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _termos(texto: str) -> list[str]:
    palavras = re.findall(r"[a-z0-9]+", _sem_acento(texto))
    uteis = [p for p in palavras if p not in _LIGACOES]
    return [re.sub(r"(?<=\w{3})[oa]?s?$", "", p) for p in uteis]


def _sem_trecho(termos: list[str], trecho: list[str]) -> list[str] | None:
    """Os termos sem a primeira ocorrência seguida do trecho, ou None se ele não aparece."""
    for i in range(len(termos) - len(trecho) + 1 if trecho else 0):
        if termos[i : i + len(trecho)] == trecho:
            return [*termos[:i], "|", *termos[i + len(trecho) :]]
    return None


def _citado(trecho: str | None, termos: list[str]) -> bool:
    return trecho is not None and _sem_trecho(termos, _termos(trecho)) is not None


def email_corporativo(pessoa: str) -> str | None:
    """Primeiro nome e último sobrenome, sem acento. None quando falta o sobrenome."""
    nomes = [re.sub(r"[^a-z0-9-]", "", _sem_acento(parte)) for parte in pessoa.split()]
    nomes = [nome for nome in nomes if nome and nome not in _LIGACOES]
    return f"{nomes[0]}.{nomes[-1]}@nimbus.dev" if len(nomes) > 1 else None


async def conferir(leitura: Leitura, texto: str, anterior: Pedido) -> Conferencia:
    """Junta o que foi lido agora ao que já se sabia e confere tudo no diretório.

    Trecho que não está no texto é tratado como não citado: é o que impede um valor inventado.
    """
    termos = _termos(texto)
    pedido = anterior.model_copy(update={"tipo": anterior.tipo or leitura.tipo})
    perguntas: list[str] = []

    pessoas = [p.strip() for p in leitura.pessoas if _citado(p, termos)]
    for pessoa in pessoas:
        termos = _sem_trecho(termos, _termos(pessoa)) or termos
    if anterior.pessoa and all(_citado(p, _termos(anterior.pessoa)) for p in pessoas):
        pessoas = [anterior.pessoa]
    elif anterior.pessoa:
        pessoas = [anterior.pessoa, *pessoas]
    pedido.pessoa = pessoas[0] if len(pessoas) == 1 else None
    if len(pessoas) > 1:
        nomes = " e ".join(pessoas)
        perguntas.append(f"Cada pedido trata de uma pessoa só, e este cita {nomes}. De quem ele é?")
    elif not pessoas:
        perguntas.append("Qual é o nome completo da pessoa?")

    if pedido.tipo == "desligamento":
        pedido.time = pedido.cargo = pedido.nivel = None
        return await _conferir_desligamento(pedido, perguntas)
    if pedido.tipo is None:
        # Guarda o que já deu para ler e pergunta só o tipo: o resto depende dele.
        parcial = await _conferir_admissao(pedido.model_copy(), leitura, termos, [])
        pedido = parcial.pedido.model_copy(update={"pessoa": pedido.pessoa})
        perguntas.append("O pedido é uma admissão ou um desligamento?")
        return Conferencia(pedido=pedido, perguntas=perguntas)
    return await _conferir_admissao(pedido, leitura, termos, perguntas)


async def _conferir_desligamento(pedido: Pedido, perguntas: list[str]) -> Conferencia:
    if pedido.pessoa is None:
        return Conferencia(pedido=pedido, perguntas=perguntas)
    colaborador = await diretorio.buscar_colaborador(pedido.pessoa)
    if colaborador is None:
        perguntas.append(
            f"Não encontrei {pedido.pessoa} entre os colaboradores ativos do diretório."
            " Qual é o nome completo ou o e-mail de quem está saindo?"
        )
        pedido.pessoa = None
        return Conferencia(pedido=pedido, perguntas=perguntas)
    pedido.pessoa = colaborador["nome"]
    return Conferencia(pedido=pedido, email=colaborador["email"], perguntas=perguntas)


async def _conferir_admissao(
    pedido: Pedido, leitura: Leitura, termos: list[str], perguntas: list[str]
) -> Conferencia:
    times = await diretorio.listar_times()
    cargos, niveis = await diretorio.listar_cargos_e_niveis()

    email = None
    if pedido.pessoa:
        email = email_corporativo(pedido.pessoa)
        if email is None:
            perguntas.append(f"Qual é o nome completo de {pedido.pessoa}, com o sobrenome?")
            pedido.pessoa = None
        elif await diretorio.buscar_colaborador(email):
            perguntas.append(
                f"{email} já é de um colaborador ativo. Quem está entrando, com nome e sobrenome?"
            )
            pedido.pessoa = email = None

    nomes_niveis = [{"id": nivel, "nome": nivel} for nivel in niveis]
    de_quem = f" de {pedido.pessoa}" if pedido.pessoa else ""
    # O cargo vem antes e sai dos termos: "engenheira de dados" não pode responder pelo time.
    for campo, nome, opcoes in (
        ("cargo", "o cargo", cargos),
        ("nivel", "o nível", nomes_niveis),
        ("time", "o time", times),
    ):
        trecho = getattr(leitura, campo)
        problema = None
        if _citado(trecho, termos):
            achado = next((o for o in opcoes if _termos(o["nome"]) == _termos(trecho)), None)
            setattr(pedido, campo, achado["id"] if achado else None)
            problema = None if achado else f' "{trecho}" não existe no diretório.'
            if campo == "cargo":
                termos = _sem_trecho(termos, _termos(trecho)) or termos
        if getattr(pedido, campo) is None:
            validos = ", ".join(o["nome"] for o in opcoes)
            perguntas.append(f"Qual é {nome}{de_quem}?{problema or ''} Opções: {validos}.")

    gestor = next((t["gestor"] for t in times if t["id"] == pedido.time), None)
    return Conferencia(pedido=pedido, email=email, gestor=gestor, perguntas=perguntas)
