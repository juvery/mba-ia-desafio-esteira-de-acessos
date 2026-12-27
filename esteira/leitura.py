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

- tipo: um destes valores:
  - "admissao": a mensagem confirma que alguém entra na empresa;
  - "desligamento": a mensagem confirma que alguém sai da empresa;
  - "outro": a entrada ou a saída ainda é incerta ("talvez ele saia", "espere a confirmação"), foi
    cancelada ou foi engano, ou o assunto é outro, como férias, promoção ou transferência de quem já
    trabalha aqui;
  - null: a mensagem não fala disso, ou só completa ou corrige um dado, como o nome ou o time
    ("mudou, agora é Risco").
- pessoas: o nome completo, ou o e-mail, de quem entra ou sai. Não inclua gestores, quem escreve o
  pedido nem outras pessoas citadas.
- time: só o nome do time, área ou squad em que a pessoa vai trabalhar, sem a palavra "time". O
  cargo não revela o time: "engenheira de dados" não quer dizer time de Dados.
- cargo: só o cargo, sem o nível ("engenheira de software", não "engenheira de software plena").
- nivel: só a senioridade (como "júnior", "plena" ou "sênior").

Exemplo: "A Joana Reis começa dia 5 como analista de produto sênior, com a Lia de gestora" vira
tipo "admissao", pessoas ["Joana Reis"], time null, cargo "analista de produto", nivel "sênior".

Quando a mensagem trouxer PERGUNTA e RESPOSTA, recorte apenas da RESPOSTA. A pergunta só serve para
entender respostas curtas: a "Qual é o time?", a resposta "Risco" preenche o campo time, e o tipo
fica null.
"""


class Leitura(BaseModel):
    """O que o modelo devolve: trechos citados, nunca identificadores nem acessos."""

    tipo: Literal["admissao", "desligamento", "outro"] | None = Field(
        None, description="Tipo do pedido"
    )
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
    timeout=60,  # o cliente do Gemini não tem limite: uma chamada presa vira falha e é repetida
    retry_config=RetryConfig(max_attempts=5, initial_delay=2, max_delay=20, jitter=0),
)


# Comparação de texto: sem acento, sem maiúscula e sempre por palavra inteira. Nomes de pessoas e de
# times têm de bater por completo; só cargo e nível aceitam flexão, gerada a partir do diretório.

_LIGACOES = set(
    "a as o os e de da das do dos em na nas no nos para pra sr sra senhor senhora"
    " time equipe squad area setor cargo nivel".split()
)
_PARTICULAS = {"da", "das", "de", "do", "dos"}
_TRATAMENTOS = {"sr", "sra", "senhor", "senhora", "dr", "dra", "eng", "prof", "profa"}
_ARTIGOS = {"a", "as", "o", "os"}
# Sem o acento, parecem as ligações "e" e "a"; com ele, nunca são parte de um nome.
_VERBOS_CURTOS = {"é", "à", "às"}
# Entre dois nomes: "Vieira da Silva", "Vieira e Silva", "Vieira A Santos".
_ENTRE_NOMES = _PARTICULAS | {"a", "o", "e", "di", "del", "la", "van", "von"}
# Fazem parte do nome mesmo sem a maiúscula: "marcos vieira neto", "MARCOS VIEIRA NETO".
_SUFIXOS = {"filho", "filha", "neto", "neta", "junior", "jr", "sobrinho", "sobrinha"}
# Podem vir com maiúscula ao lado de um nome, e nenhuma é sobrenome: rótulos e títulos, datas e
# começos de linha, saudações e despedidas. Qualquer outra palavra ali gera pergunta.
_FORA_DO_NOME = _TRATAMENTOS.union(
    "nome email mail colaborador colaboradora funcionario funcionaria admissao admitir contratacao"
    " contratar desligamento desligar demissao demitir rescisao solicitacao pedido cadastro ficha"
    " acesso acessos github tipo motivo observacao obs urgente time equipe squad area setor"
    " departamento unidade cargo funcao posicao vaga nivel senioridade gestor gestora gerente lider"
    " responsavel matricula telefone celular documento contrato regime modalidade salario".split(),
    "observacoes comentario comentarios justificativa aviso local empresa filial centro equipamento"
    " equipamentos solicitante mentor mentora buddy supervisor supervisora coordenador coordenadora"
    " substitui substituto substituta jornada turno horario endereco".split(),
    "data dia inicio previsao entrada saida primeiro ultimo hoje amanha ela ele entra entrara comeca"
    " comecara inicia iniciara assume atuara trabalhara ficara vai vem sai saira deixa sera precisa"
    " precisamos solicito solicitamos remover revogar retirar favor por como com no na em".split(),
    "tarde noite pessoal senhores obrigado obrigada grato grata att atenciosamente cordialmente abs"
    " abraco abracos recursos humanos nimbus".split(),
)
# Rótulos que apresentam a pessoa: "Nome: João Marcos Vieira", "Quem sai: João Marcos Vieira".
_ROTULOS_DA_PESSOA = set(
    "nome completo pessoa titular colaborador colaboradora funcionario funcionaria a o empregado"
    " empregada usuario usuaria admissao contratacao desligamento demissao rescisao entrada saida"
    " entra entrar entrando sai sair saindo admitido admitida contratado contratada desligado"
    " desligada demitido demitida".split()
)
# "Usuário Marcos Vieira": o rótulo colado ao nome não é parte dele. "Pessoa" também é sobrenome.
_FORA_DO_NOME |= _ROTULOS_DA_PESSOA - _LIGACOES - {"pessoa"}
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
    """Primeiro nome e último sobrenome, sem acento. None quando falta o sobrenome.

    Só o começo é filtrado ("da Ana Lima", "Sra. Ana Lima"). Com maiúscula, a ligação é o primeiro
    nome ("Na Young Kim"). A última palavra é sempre sobrenome, mesmo que sem acento pareça uma
    ligação ("João Pará"), menos a partícula de um nome incompleto ("Rui dos").
    """
    partes = [(re.sub(r"[^a-z0-9-]", "", _sem_acento(p)), p.islower()) for p in pessoa.split()]
    nomes = [nome for nome, _ in partes if nome]
    ligacoes = {nome for nome, minuscula in partes if minuscula} & _LIGACOES
    while nomes and nomes[0] in _TRATAMENTOS | _ARTIGOS | ligacoes:
        del nomes[0]
    completo = len(nomes) > 1 and nomes[-1] not in _PARTICULAS
    return f"{nomes[0]}.{nomes[-1]}@nimbus.dev" if completo else None


def _trecho_do_nome(
    texto: str, nome: list[str], alheias: set[str], funcao: list[str], sobrenome: bool = False
) -> tuple[int, int] | None:
    """Início e fim, em palavras, do nome no texto, com o que mais fizer parte dele.

    Um trecho maior do que o nome lido quer dizer que a leitura cortou o nome: "Marcos Vieira" não
    serve para "Marcos Vieira Neto". Se o nome se repete no texto, vale o trecho mais longo.

    `alheias` são as palavras que podem vir coladas ao nome sem ser parte dele. `funcao` é o cargo
    seguido do nível: só depois dela um "Júnior" antes do nome é o nível, e não o primeiro nome.
    `sobrenome` diz que `nome` não é um começo de nome: o que vem colado antes dele sempre conta.
    """
    texto = unicodedata.normalize("NFC", texto)
    partes, termos = _separar(texto), palavras(texto)
    grafias = [p.group().casefold() for p in partes]  # com o acento: "é" não é a ligação "e"
    alheias = alheias.union(nome)

    def vao(i: int) -> str:
        """O que há no texto entre esta palavra e a anterior."""
        return texto[partes[i - 1].end() : partes[i].start()] if 0 < i < len(partes) else ""

    def colada(i: int) -> bool:
        """Entre esta palavra e a anterior só há espaço, quebra de linha ou um hífen."""
        return vao(i).isspace() or vao(i) == "-"

    def apos_rotulo(i: int) -> bool:
        """A palavra abre o valor de um rótulo da pessoa, sem ser artigo, e segue na mesma linha."""
        rotulo = ":" in vao(i) and termos[i - 1] in _ROTULOS_DA_PESSOA
        return rotulo and termos[i] not in _LIGACOES and "\n" not in vao(i + 1)

    def de_nome(i: int) -> bool:
        """A maiúscula indica um nome, menos em sigla ("RH") ou se o texto todo está em maiúsculas."""
        termo = partes[i].group()
        sigla = termo.isupper() and 1 < len(termo) < 4
        maiuscula = termo[0].isupper() and not sigla and not texto.isupper()
        return maiuscula and termos[i] not in alheias and grafias[i] not in _VERBOS_CURTOS

    def trecho(inicio: int) -> tuple[int, int]:
        fim = seguinte = inicio + len(nome)
        while colada(seguinte) and colada(seguinte + 1) and grafias[seguinte] in _ENTRE_NOMES:
            seguinte += 1
        # Sem a maiúscula, o sufixo só vale depois do nome: "o novo júnior Rui Lima" fala do nível.
        if colada(seguinte) and (de_nome(seguinte) or termos[seguinte] in _SUFIXOS):
            fim = seguinte + 1
        # Antes do nome, a maiúscula de começo de frase ("Desligamento Marcos Vieira") não conta.
        depois_da_funcao = bool(funcao) and termos[max(0, inicio - len(funcao)) : inicio] == funcao
        ligada = sobrenome or colada(inicio - 1) or apos_rotulo(inicio - 1)
        if colada(inicio) and ligada and de_nome(inicio - 1) and not depois_da_funcao:
            inicio -= 1
        return inicio, fim

    inicios = [i for i in range(len(termos)) if termos[i : i + len(nome)] == nome]
    return max(map(trecho, inicios), key=lambda t: t[1] - t[0], default=None)


def _cita_nome_parecido(texto: str, conhecido: list[str], alheias: set[str]) -> bool:
    """O texto junta uma parte do nome conhecido a outro nome: "Marco Vieira", "Marcos Viana".

    É a correção que a leitura não trouxe. Não depende das palavras que o RH usou para corrigir.
    """
    termos, alheias = palavras(texto), alheias.union(conhecido, _LIGACOES)
    for i, parte in enumerate(conhecido):
        trecho = _trecho_do_nome(texto, [parte], alheias, [], sobrenome=i > 0)
        if parte not in _LIGACOES and trecho and set(termos[slice(*trecho)]) - alheias:
            return True
    return False


def _corrige_o_nome(texto: str, conhecido: list[str], alheias: set[str]) -> bool:
    """Uma frase fala do nome e traz outra palavra com maiúscula: "O sobrenome é Viana, não Vieira".

    Siglas curtas, como "RH", não contam.
    """
    alheias = alheias.union(conhecido, _LIGACOES)
    for frase in re.split(r"[.;!?\n]", texto):
        termos = palavras(frase)
        if {"nome", "sobrenome"}.isdisjoint(termos):
            continue
        for parte, termo in zip(_separar(frase), termos, strict=True):
            sigla = parte.group().isupper() and 1 < len(termo) < 4
            if parte.group()[0].isupper() and not sigla and termo not in alheias:
                return True
    return False


def _identificar(
    leitura: Leitura, texto: str, anterior: str | None, pergunta: str
) -> tuple[str | None, str | None, list[str]]:
    """De quem é o pedido: (pessoa, pergunta a fazer, palavras do texto que sobram).

    Só um nome completo, escrito nesta mensagem, define a pessoa. Um nome diferente do que já se
    sabia derruba o anterior: é preferível perguntar a desligar quem o RH acabou de corrigir.
    """
    termos = palavras(texto)
    conhecido = palavras(anterior or "")
    citadas = palavras(f"{leitura.time or ''} {leitura.cargo or ''} {leitura.nivel or ''}")
    alheias = _FORA_DO_NOME.union(citadas) - _SUFIXOS
    funcao = palavras(f"{leitura.cargo} {leitura.nivel}") if leitura.cargo and leitura.nivel else []
    novos: dict[str, str] = {}
    duvida = False
    for nome in leitura.pessoas:
        lido = palavras(nome)
        if not lido:
            continue
        trecho = _trecho_do_nome(texto, lido, alheias, funcao)
        if trecho is None:
            # Repetir o nome que estava na pergunta não é citar ninguém; trazer outro, é erro. Só a
            # pergunta vale: o modelo não vê o nome já conhecido em nenhum outro lugar.
            repetido = _achar(palavras(pergunta), _literal(lido)) is not None
            duvida = duvida or not repetido
            continue
        inicio, fim = trecho
        termos[inicio:fim] = [_USADO] * (fim - inicio)
        inteiro = fim - inicio == len(lido)
        if inteiro and (lido == conhecido or (len(lido) == 1 and lido[0] in conhecido)):
            continue  # a mesma pessoa, pelo nome completo ou só pelo primeiro nome
        novos[" ".join(lido)] = " ".join(nome.split())
        duvida = duvida or not inteiro

    if anterior and not novos:
        duvida = duvida or _cita_nome_parecido(texto, conhecido, alheias)
        duvida = duvida or _corrige_o_nome(texto, conhecido, alheias)
    if len(novos) > 1 or (novos and anterior):
        nomes = " e ".join([*([anterior] if anterior else []), *novos.values()])
        aviso = f"Cada pedido trata de uma pessoa só, e este cita {nomes}. De quem ele é?"
        return None, aviso, termos
    if duvida or not (novos or anterior):
        return None, "Qual é o nome completo da pessoa?", termos
    return next(iter(novos.values()), anterior), None, termos


def _nome_maior(texto: str, nomes: list[list[str]], alheias: set[str]) -> str | None:
    """O nome composto de que o time citado é só uma parte, como "Risco Operacional", ou None.

    Conta a palavra com maiúscula colada ao time, ou ligada a ele por "de" ou "e" ("Gestão de
    Risco"). Se o time também aparece sozinho no texto, vale ele.
    """
    texto = unicodedata.normalize("NFC", texto)
    partes, termos = _separar(texto), palavras(texto)

    def colada(i: int) -> bool:
        vao = texto[partes[i - 1].end() : partes[i].start()] if 0 < i < len(partes) else ""
        return vao in ("-", "/", " & ") or (vao.isspace() and "\n" not in vao)

    def de_nome(i: int) -> bool:
        termo = partes[i].group()
        sigla = termo.isupper() and len(termo) < 4
        comum = termos[i] in alheias or termo.casefold() in _VERBOS_CURTOS
        return termo[0].isupper() and not (sigla or comum or texto.isupper())

    maior = None
    for nome in nomes:
        for inicio in (i for i in range(len(termos)) if termos[i : i + len(nome)] == nome):
            fim = inicio + len(nome)
            depois = fim + (colada(fim) and colada(fim + 1) and termos[fim] in {"de", "e"})
            ligado = colada(inicio) and colada(inicio - 1) and termos[inicio - 1] in {"de", "e"}
            antes = inicio - 1 - ligado
            if colada(depois) and de_nome(depois):
                maior = texto[partes[inicio].start() : partes[depois].end()]
            # Sem o "de", a maiúscula de começo de frase ("Confirmado Risco") não conta.
            elif (ligado or (colada(inicio) and colada(antes))) and de_nome(antes):
                maior = texto[partes[antes].start() : partes[fim - 1].end()]
            else:
                return None
    return maior


def _conferir_tipo(anterior: str | None, lido: str | None) -> str | None:
    """O tipo do pedido, ou None quando é preciso perguntar.

    Como no nome, um tipo diferente do que já se sabia derruba o anterior: adotar o novo direto
    faria uma leitura errada desligar alguém. "outro" também derruba, e nunca sai daqui.
    """
    if lido is None:
        return anterior
    return lido if lido != "outro" and anterior in (None, lido) else None


# Numa resposta, indicam que a entrada ou a saída pode não estar certa: "Risco, se for aprovada".
_RESSALVAS = {"mas", "se", "ainda", "talvez", "aguardando", "dependendo", "principio"}
_SEM_RESSALVA = re.compile(r"\bmas sim\b|\bse chama\b", re.IGNORECASE)


def _tem_ressalva(texto: str) -> bool:
    return not _RESSALVAS.isdisjoint(palavras(_SEM_RESSALVA.sub("", texto)))


async def conferir(
    leitura: Leitura, texto: str, anterior: Pedido, pergunta: str = ""
) -> Conferencia:
    """Junta o que foi lido agora ao que já se sabia e confere tudo no diretório.

    Trecho que não está no texto é tratado como não citado: é o que impede um valor inventado.
    """
    tipo = leitura.tipo
    if tipo is None and pergunta and _tem_ressalva(texto):
        tipo = "outro"  # o modelo não notou a ressalva: é melhor perguntar do que revogar
    pedido = anterior.model_copy(update={"tipo": _conferir_tipo(anterior.tipo, tipo)})
    pedido.pessoa, falta_pessoa, termos = _identificar(leitura, texto, anterior.pessoa, pergunta)
    perguntas = [falta_pessoa] if falta_pessoa else []

    if pedido.tipo == "desligamento":
        pedido.time = pedido.cargo = pedido.nivel = None
        return await _conferir_desligamento(pedido, perguntas)
    if pedido.tipo is None:
        # Guarda o que já deu para ler e pergunta só o tipo: o resto depende dele.
        parcial = await _conferir_admissao(pedido.model_copy(), leitura, texto, termos, [])
        pedido = parcial.pedido.model_copy(update={"pessoa": pedido.pessoa})
        perguntas.append("O pedido é uma admissão ou um desligamento?")
        return Conferencia(pedido=pedido, perguntas=perguntas)
    return await _conferir_admissao(pedido, leitura, texto, termos, perguntas)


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
    pedido: Pedido, leitura: Leitura, texto: str, termos: list[str], perguntas: list[str]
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
    ao_lado = palavras(f"{pedido.pessoa or ''} {leitura.cargo or ''} {leitura.nivel or ''}")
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
            trecho = getattr(leitura, campo)
            if citado and campo == "time" and lido:
                # A leitura pode ter cortado o time: "Risco" num texto que diz "Risco Operacional".
                maior = _nome_maior(texto, [lido], _FORA_DO_NOME.union(ao_lado))
                achado, trecho = (None, maior) if maior else (achado, trecho)
            if citado and achado is None:
                problema = f' "{trecho}" não existe no diretório.'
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
