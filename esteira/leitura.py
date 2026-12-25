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


# Comparação de texto: sem acento, sem maiúscula e sempre por palavra inteira. Nomes de pessoas e de
# times têm de bater por completo; só cargo e nível aceitam flexão, gerada a partir do diretório.

_LIGACOES = set(
    "a as o os e de da das do dos em na nas no nos para pra sr sra senhor senhora"
    " time equipe squad area setor cargo nivel".split()
)
_PARTICULAS = {"da", "das", "de", "do", "dos"}
# Podem vir com maiúscula antes de um nome sem fazer parte dele: "Solicito a Admissão Ana Lima".
_ANTES_DO_NOME = set(
    "admissao desligamento colaborador colaboradora funcionario funcionaria"
    " sr sra senhor senhora dr dra".split()
)
_USADO = "|"  # ocupa o lugar de um trecho já atribuído a um campo; não casa com palavra nenhuma


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _separar(texto: str) -> list[re.Match[str]]:
    return list(re.finditer(r"[^\W_]+", unicodedata.normalize("NFC", texto)))


def palavras(texto: str) -> list[str]:
    """As palavras do texto, sem acento e sem maiúscula."""
    return [_sem_acento(p.group()) for p in _separar(texto)]


def _uteis(termos: list[str]) -> list[str]:
    return [t for t in termos if t not in _LIGACOES]


def _achar(termos: list[str], padrao: list[set[str]]) -> int | None:
    """Onde começa a primeira sequência em que cada termo está no conjunto da sua posição."""
    for i in range(len(termos) - len(padrao) + 1 if padrao else 0):
        if all(termos[i + j] in formas for j, formas in enumerate(padrao)):
            return i
    return None


def _igual(termos: list[str], padrao: list[set[str]]) -> bool:
    return len(termos) == len(padrao) and _achar(termos, padrao) == 0


def _sem(termos: list[str], padrao: list[set[str]]) -> list[str]:
    """Os termos com todas as ocorrências do padrão marcadas como já usadas."""
    termos = termos[:]
    while (i := _achar(termos, padrao)) is not None:
        termos[i : i + len(padrao)] = [_USADO]
    return termos


def _literal(termos: list[str]) -> list[set[str]]:
    return [{t} for t in termos]


def _flexoes(nome: str) -> list[set[str]]:
    """Gênero e plural de um nome do diretório: "engenheiro" também vale "engenheira(s)".

    O gênero só varia na primeira palavra, que é a da pessoa: o "software" do cargo não muda.
    """
    padrao = []
    for i, termo in enumerate(_uteis(palavras(nome))):
        formas = {termo}
        if i == 0 and termo.endswith("o"):
            formas.add(termo[:-1] + "a")
        elif i == 0 and termo.endswith("or") and not termo.endswith("ior"):  # júnior não varia
            formas.add(termo + "a")
        formas |= {f + ("es" if f.endswith("r") else "s") for f in formas if f[-1] in "aeior"}
        padrao.append(formas)
    return padrao


def email_corporativo(pessoa: str) -> str | None:
    """Primeiro nome e último sobrenome, sem acento. None quando falta o sobrenome."""
    nomes = [re.sub(r"[^a-z0-9-]", "", _sem_acento(parte)) for parte in pessoa.split()]
    nomes = [nome for nome in nomes if nome and nome not in _LIGACOES]
    return f"{nomes[0]}.{nomes[-1]}@nimbus.dev" if len(nomes) > 1 else None


def _trecho_do_nome(texto: str, nome: list[str], alheias: set[str]) -> tuple[int, int] | None:
    """Início e fim, em palavras, do nome no texto, com o que mais fizer parte dele.

    Um trecho maior do que o nome lido quer dizer que a leitura cortou o nome: "Marcos Vieira" não
    serve para "Marcos Vieira Neto". `alheias` são palavras do time e do cargo, que podem vir
    coladas ao nome sem ser parte dele.
    """
    texto = unicodedata.normalize("NFC", texto)
    partes = _separar(texto)
    inicio = _achar(palavras(texto), _literal(nome))
    if inicio is None:
        return None
    fim = inicio + len(nome)

    def colada(i: int) -> bool:
        return 0 < i < len(partes) and texto[partes[i - 1].end() : partes[i].start()].isspace()

    def de_nome(i: int) -> bool:
        termo = partes[i].group()
        return termo.istitle() and _sem_acento(termo) not in alheias

    seguinte = fim
    if colada(seguinte) and partes[seguinte].group() in _PARTICULAS:
        seguinte += 1
    if colada(seguinte) and de_nome(seguinte):
        fim = seguinte + 1
    # Antes do nome, a maiúscula de começo de frase ("Desligamento Marcos Vieira") não conta.
    if colada(inicio) and colada(inicio - 1) and de_nome(inicio - 1):
        inicio -= 1
    return inicio, fim


def _identificar(
    leitura: Leitura, texto: str, anterior: str | None, pergunta: str
) -> tuple[str | None, str | None, list[str]]:
    """De quem é o pedido: (pessoa, pergunta a fazer, palavras do texto que sobram).

    Só um nome completo, escrito nesta mensagem, define a pessoa. Um nome diferente do que já se
    sabia derruba o anterior: é preferível perguntar a desligar quem o RH acabou de corrigir.
    """
    termos = palavras(texto)
    conhecido = palavras(anterior or "")
    alheias = _ANTES_DO_NOME.union(palavras(f"{leitura.time or ''} {leitura.cargo or ''}"))
    novos: dict[str, str] = {}
    duvida = False
    for nome in leitura.pessoas:
        lido = palavras(nome)
        if not lido:
            continue
        trecho = _trecho_do_nome(texto, lido, alheias)
        if trecho is None:
            # Repetir o nome que estava na pergunta não é citar ninguém; trazer outro, é erro.
            repetido = lido == conhecido or _achar(palavras(pergunta), _literal(lido)) is not None
            duvida = duvida or not repetido
            continue
        inicio, fim = trecho
        termos[inicio:fim] = [_USADO] * (fim - inicio)
        inteiro = fim - inicio == len(lido)
        if inteiro and (lido == conhecido or (len(lido) == 1 and lido[0] in conhecido)):
            continue  # a mesma pessoa, pelo nome completo ou só pelo primeiro nome
        novos[" ".join(lido)] = " ".join(nome.split())
        duvida = duvida or not inteiro

    if len(novos) > 1 or (novos and anterior):
        nomes = " e ".join([*([anterior] if anterior else []), *novos.values()])
        aviso = f"Cada pedido trata de uma pessoa só, e este cita {nomes}. De quem ele é?"
        return None, aviso, termos
    if duvida or not (novos or anterior):
        return None, "Qual é o nome completo da pessoa?", termos
    return next(iter(novos.values()), anterior), None, termos


async def conferir(
    leitura: Leitura, texto: str, anterior: Pedido, pergunta: str = ""
) -> Conferencia:
    """Junta o que foi lido agora ao que já se sabia e confere tudo no diretório.

    Trecho que não está no texto é tratado como não citado: é o que impede um valor inventado.
    """
    pedido = anterior.model_copy(update={"tipo": anterior.tipo or leitura.tipo})
    pedido.pessoa, falta_pessoa, termos = _identificar(leitura, texto, anterior.pessoa, pergunta)
    perguntas = [falta_pessoa] if falta_pessoa else []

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

    # Cada opção vira os padrões de palavras que a citam no texto.
    campos = (
        ("cargo", "o cargo", [(c["id"], c["nome"], [_flexoes(c["nome"])]) for c in cargos]),
        ("nivel", "o nível", [(n, n, [_flexoes(n)]) for n in niveis]),
        (
            "time",
            "o time",
            [
                (t["id"], t["nome"], [_literal(_uteis(palavras(t[c]))) for c in ("nome", "id")])
                for t in times
            ],
        ),
    )
    termos = _uteis(termos)
    de_quem = f" de {pedido.pessoa}" if pedido.pessoa else ""
    # O cargo vem antes e sai dos termos: "engenheira de dados" não pode responder pelo time.
    for campo, nome, opcoes in campos:
        problema = ""
        lido = _uteis(palavras(getattr(leitura, campo) or ""))
        if lido:
            # O trecho lido aponta a opção; quem a confirma é o texto do RH, com a flexão dele.
            achado, padroes = next(
                ((o, ps) for o, _, ps in opcoes if any(_igual(lido, p) for p in ps)),
                (None, [_literal(lido)]),
            )
            citado = any(_achar(termos, p) is not None for p in padroes)
            if citado and achado is None:
                problema = f' "{getattr(leitura, campo)}" não existe no diretório.'
            if citado or achado != getattr(pedido, campo):
                setattr(pedido, campo, achado if citado else None)
        if campo == "cargo":
            for padrao in [_literal(lido), *(p for _, _, ps in opcoes for p in ps)]:
                termos = _sem(termos, padrao)
        if getattr(pedido, campo) is None:
            validos = ", ".join(o for _, o, _ in opcoes)
            perguntas.append(f"Qual é {nome}{de_quem}?{problema} Opções: {validos}.")

    gestor = next((t["gestor"] for t in times if t["id"] == pedido.time), None)
    return Conferencia(pedido=pedido, email=email, gestor=gestor, perguntas=perguntas)
