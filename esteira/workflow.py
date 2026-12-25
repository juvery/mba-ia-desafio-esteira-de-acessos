"""O grafo da esteira. O único nó que chama o modelo é o `leitor`; os demais são código."""

from collections.abc import AsyncIterator
from typing import Any

from google.adk.agents.context import Context
from google.adk.events import Event, RequestInput
from google.adk.workflow import START, FunctionNode, JoinNode, RetryConfig, Workflow
from google.genai import types

from . import leitura, politica, sistemas, titulares, trilha
from .diretorio import DiretorioIndisponivel
from .leitura import Leitura, Pedido, leitor

# Repetição da criação em cada sistema: espera de 0,5 s que cresce até 4 s, por cerca de três
# minutos. A revogação não usa este limite: ela insiste até concluir (sistemas.revogar_acessos).
REPETICAO = RetryConfig(
    max_attempts=40,
    initial_delay=0.5,
    backoff_factor=1.5,
    max_delay=4,
    jitter=0,
    exceptions=[sistemas.SistemaInstavel],
)


def preparar_leitura(ctx: Context, node_input: Any) -> Event:
    """Monta a mensagem do agente: o pedido inteiro ou, depois de uma pergunta, a resposta."""
    if isinstance(node_input, types.Content):
        texto = "".join(parte.text or "" for parte in node_input.parts or [])
        mensagem = f"PEDIDO: {texto}"
    else:
        texto = node_input["texto"]
        mensagem = f"PERGUNTA: {ctx.state['pergunta']}\nRESPOSTA: {texto}"
    return Event(output=mensagem, state={"texto": texto})


async def conferir_pedido(ctx: Context, node_input: Any) -> Event:
    """Confere a leitura no diretório e decide se dá para seguir ou se falta perguntar."""
    lido = Leitura.model_validate(node_input)
    anterior = Pedido.model_validate(ctx.state.get("pedido") or {})
    conferencia = await leitura.conferir(
        lido, ctx.state["texto"], anterior, ctx.state.get("pergunta") or ""
    )
    trilha.registrar(ctx.session.id, "leitura_do_agente", lido.model_dump())
    _conferir_titular(ctx.session.id, conferencia)
    pedido = conferencia.pedido.model_dump()
    estado = {"pedido": pedido, "email": conferencia.email, "gestor": conferencia.gestor}
    if conferencia.perguntas:
        pergunta = " ".join(conferencia.perguntas)
        return Event(output=pergunta, route="perguntar", state={**estado, "pergunta": pergunta})
    trilha.registrar(ctx.session.id, "pedido_estruturado", {**pedido, "email": conferencia.email})
    return Event(output=pedido, route="planejar", state=estado)


def _conferir_titular(pedido_id: str, conferencia: leitura.Conferencia) -> None:
    """Na admissão, impede que o endereço de uma pessoa receba os acessos de outra.

    O endereço só é reservado quando não falta mais nada, logo antes da primeira escrita.
    """
    pessoa, email = conferencia.pedido.pessoa, conferencia.email
    if conferencia.pedido.tipo != "admissao" or pessoa is None or email is None:
        return
    if conferencia.perguntas:
        titular = titulares.outro_titular(email, pessoa)
    else:
        titular = titulares.reservar(email, pessoa, pedido_id)
    if titular is None:
        return
    trilha.registrar(
        pedido_id, "email_em_uso", {"email": email, "titular": titular, "pessoa": pessoa}
    )
    conferencia.perguntas.insert(
        0, f"{email} já é de {titular}, e não pode ser também de {pessoa}. Quem está entrando?"
    )
    conferencia.pedido.pessoa = conferencia.email = None


async def perguntar_ao_rh(node_input: str) -> AsyncIterator[RequestInput]:
    yield RequestInput(message=node_input, payload={"tipo": "dado_faltante"})


def planejar(ctx: Context) -> dict[str, Any]:
    """Calcula, pela política, o que os quatro sistemas têm de fazer nesta passagem.

    Na admissão, a primeira passagem cria os não sensíveis; a segunda, que só existe se o gestor
    aprovar, cria os sensíveis.
    """
    pedido, email = ctx.state["pedido"], ctx.state["email"]
    if pedido["tipo"] == "desligamento":
        plano = {"acao": "revogar", "recursos": politica.recursos_conhecidos(email)}
    else:
        normais, sensiveis = politica.acessos_previstos(pedido["time"], pedido["nivel"], email)
        aprovado = ctx.state.get("aprovado")
        plano = {"acao": "criar", "recursos": sensiveis if aprovado else normais}
    trilha.registrar(ctx.session.id, "plano_da_politica", plano)
    return plano


def _no_do_sistema(sistema: sistemas.Sistema) -> FunctionNode:
    executar = {"criar": sistemas.criar_acessos, "revogar": sistemas.revogar_acessos}

    async def atender(ctx: Context, node_input: dict[str, Any]) -> dict[str, Any]:
        recursos = node_input["recursos"][sistema.nome]
        try:
            await executar[node_input["acao"]](
                sistema, ctx.session.id, ctx.state["email"], recursos
            )
        except (sistemas.SistemaInstavel, sistemas.SistemaRecusou) as erro:
            if REPETICAO.should_retry(erro, ctx.attempt_count):
                raise
            # Esgotou ou foi recusado: devolve o erro em vez de levantar, para não derrubar os
            # outros três ramos.
            return {"erro": str(erro)}
        return {"erro": None}

    return FunctionNode(func=atender, name=sistema.nome, retry_config=REPETICAO)


def avaliar(ctx: Context, node_input: dict[str, dict[str, Any]]) -> Event:
    """Depois da junção: falhou, falta o gestor ou acabou."""
    erros = [saida["erro"] for saida in node_input.values() if saida.get("erro")]
    if erros:
        return Event(output={"situacao": "falhou", "erros": erros}, route="concluir")
    pedido = ctx.state["pedido"]
    if pedido["tipo"] == "admissao" and ctx.state.get("aprovado") is None:
        _, sensiveis = politica.acessos_previstos(
            pedido["time"], pedido["nivel"], ctx.state["email"]
        )
        acessos = [{"sistema": s, "recurso": r} for s, rs in sensiveis.items() for r in rs]
        if acessos:
            return Event(output=acessos, route="pedir_aprovacao")
    return Event(output={"situacao": "concluido"}, route="concluir")


async def pedir_aprovacao(
    ctx: Context, node_input: list[dict[str, str]]
) -> AsyncIterator[RequestInput]:
    gestor, pessoa = ctx.state["gestor"], ctx.state["pedido"]["pessoa"]
    nomes = ", ".join(f"{a['recurso']} ({a['sistema']})" for a in node_input)
    yield RequestInput(
        message=f"{gestor['nome']}, você aprova estes acessos sensíveis de {pessoa}: {nomes}?",
        payload={"tipo": "aprovacao", "gestor": gestor, "acessos": node_input},
    )


def registrar_decisao(ctx: Context, node_input: dict[str, bool]) -> Event:
    aprovado = node_input["aprovado"]
    detalhe = {"aprovado": aprovado, "gestor": ctx.state["gestor"]}
    trilha.registrar(ctx.session.id, "decisao_do_gestor", detalhe)
    if aprovado:
        return Event(output=detalhe, route="planejar", state={"aprovado": True})
    return Event(output={"situacao": "concluido"}, route="concluir", state={"aprovado": False})


def concluir(ctx: Context, node_input: dict[str, Any]) -> Event:
    trilha.registrar(ctx.session.id, "fim", node_input)
    return Event(output=node_input, state={"situacao": node_input["situacao"]})


_conferir = FunctionNode(
    func=conferir_pedido,
    retry_config=RetryConfig(max_attempts=5, max_delay=5, exceptions=[DiretorioIndisponivel]),
)
_quatro_sistemas = tuple(_no_do_sistema(sistema) for sistema in sistemas.TODOS)
_juntar = JoinNode(name="juntar")

esteira = Workflow(
    name="esteira",
    edges=[
        (START, preparar_leitura, leitor, _conferir),
        (_conferir, {"perguntar": perguntar_ao_rh, "planejar": planejar}),
        (perguntar_ao_rh, preparar_leitura),
        (planejar, _quatro_sistemas, _juntar, avaliar),
        (avaliar, {"pedir_aprovacao": pedir_aprovacao, "concluir": concluir}),
        (pedir_aprovacao, registrar_decisao),
        (registrar_decisao, {"planejar": planejar, "concluir": concluir}),
    ],
)
