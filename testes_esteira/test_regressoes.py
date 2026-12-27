"""Regressões da esteira contra os simuladores reais. Rodar: uv run pytest testes_esteira"""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import VAZIO

MARCOS, PRISCILA = "marcos.vieira@nimbus.dev", "priscila.alencar@nimbus.dev"


def admissao(pessoa, time_, cargo, nivel):
    return {
        "tipo": "admissao", "pessoas": [pessoa], "time": time_, "cargo": cargo, "nivel": nivel
    }  # fmt: skip


def desligamento(*pessoas):
    return {"tipo": "desligamento", "pessoas": list(pessoas)}


def espera_dado(pedido):
    pendencia = pedido["pendencia"] or {}
    return (pedido["situacao"], pendencia.get("tipo")) == ("aguardando_resposta", "dado_faltante")


# Identidade da pessoa


def test_correcao_do_nome_nao_desliga_o_anterior(amb):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    amb.reiniciar_api()
    texto = "Desligamento. O nome correto é Marco Vieira."
    p = amb.responder(p, {"texto": texto}, desligamento("Marco Vieira")).json()
    assert espera_dado(p)
    # Nem uma resposta sem nome nem a confirmação do nome novo trazem o antigo de volta.
    p = amb.responder(p, {"texto": "É isso mesmo."}, {"pessoas": []}).json()
    assert espera_dado(p)
    p = amb.responder(p, {"texto": "Marco Vieira"}, {"pessoas": ["Marco Vieira"]}).json()
    assert espera_dado(p)
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []
    etapas = [i["etapa"] for i in amb.trilha(p)]
    assert etapas.count("resposta_recebida") == 3
    assert "plano_da_politica" not in etapas


@pytest.mark.parametrize("pessoas", [[], ["Marcos"], ["Marcos Vieira"]])
def test_resposta_sem_correcao_preserva_o_nome(amb, pessoas):
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    texto = " ".join(["Desligamento", *pessoas]) + "."
    p = amb.responder(p, {"texto": texto}, desligamento(*pessoas)).json()
    assert p["situacao"] == "concluido"
    assert len(p["acessos"]["revogados"]) == 9
    assert amb.verificar(MARCOS, "--desligado") == 0


@pytest.mark.parametrize(
    "texto",
    [
        "Desligamento do Marco Vieira.",
        "Desligamento do Marcos Vieira Neto.",
        "Desligamento do Marcos Vieira da Silva, dia 30.",
        "Hoje sai o João Marcos Vieira.",
    ],
)
def test_modelo_que_troca_ou_corta_o_nome_nao_desliga(amb, texto):
    antes = amb.estado(MARCOS)
    p = amb.abrir(texto, desligamento("Marcos Vieira"))
    assert espera_dado(p)
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []


@pytest.mark.parametrize(
    "texto",
    [
        "DESLIGAMENTO DO MARCOS VIEIRA EM 30/04",
        "Desligamento Marcos Vieira Pagamentos",
        "Solicito o Desligamento Marcos Vieira, último dia 30/04.",
        "desligamento do marcos  vieira",
    ],
)
def test_redacoes_validas_desligam(amb, texto):
    leitura = desligamento("Marcos Vieira") | {"time": "Pagamentos"}
    assert amb.abrir(texto, leitura)["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


def test_modelo_que_troca_o_nome_nao_admite(amb):
    texto = "Admissão da Maria Souza, analista de produto júnior no time de Risco."
    leitura = admissao("Mario Souza", "Risco", "analista de produto", "júnior")
    assert espera_dado(amb.abrir(texto, leitura))
    assert amb.escritas() == []


@pytest.mark.parametrize(
    ("texto", "pessoas"),
    [
        ("Desligamento. Na verdade é o Marco Vieira.", []),
        ("Desligamento, e é Marco Vieira, sem o s.", ["Marcos Vieira"]),
        ("Desligamento. Marco Vieira, escrevi errado.", []),
        ("Desligamento. O nome completo é Marcos Vieira Neto.", []),
        ("Desligamento. O correto é João Souza.", ["Marcos Vieira"]),
    ],
)
def test_correcao_que_o_modelo_nao_devolve_nao_desliga(amb, texto, pessoas):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    p = amb.responder(p, {"texto": texto}, desligamento(*pessoas)).json()
    assert espera_dado(p)
    assert p["pedido"]["pessoa"] is None
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []


def test_modelo_que_repete_o_nome_da_pergunta_nao_admite(amb):
    p = amb.abrir(
        "Admissão da Carla Mendes, engenheira de software plena.",
        admissao("Carla Mendes", None, "engenheira de software", "plena"),
    )
    resposta = {"texto": "Risco. O nome correto é Carla Mendonça."}
    p = amb.responder(p, resposta, {"pessoas": ["Carla Mendes"], "time": "Risco"}).json()
    assert espera_dado(p)
    assert (p["pedido"]["pessoa"], p["pedido"]["time"]) == (None, "risco")
    assert amb.escritas() == []


@pytest.mark.parametrize(
    ("texto", "pessoas"),
    [
        ("Desligamento. O gestor dele é o Otávio Lins.", []),
        ("Desligamento. O Marcos Vieira já devolveu o notebook.", []),
        ("Desligamento. O nome está correto.\nObrigada, Paula Dias", []),
        ("Desligamento. O nome correto é Marcos Vieira mesmo.", ["Marcos Vieira"]),
    ],
)
def test_resposta_que_cita_outra_pessoa_preserva_o_nome(amb, texto, pessoas):
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    p = amb.responder(p, {"texto": texto}, desligamento(*pessoas)).json()
    assert p["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


@pytest.mark.parametrize(
    "texto",
    [
        "Desligamento. O sobrenome é Viana, não Vieira.",
        "Desligamento. Viana é o sobrenome correto.",
        "Desligamento. O nome correto é João Souza.",
        "É desligamento.\nSobrenome: Viana",
    ],
)
def test_nome_corrigido_sem_repetir_o_anterior_nao_desliga(amb, texto):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    # Foi assim que o Gemini leu a primeira frase: sem o tipo e sem nome nenhum.
    p = amb.responder(p, {"texto": texto}, {"pessoas": []}).json()
    assert espera_dado(p)
    assert p["pedido"]["pessoa"] is None
    # Confirmar o tipo não traz o Marcos de volta, nem depois de um reinício.
    amb.reiniciar_api()
    p = amb.responder(p, {"texto": "Desligamento."}, desligamento()).json()
    assert espera_dado(p)
    assert p["pedido"]["pessoa"] is None
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []


@pytest.mark.parametrize(
    "texto",
    [
        "Dados. O sobrenome é Saldanha, não Salles.",
        "Dados. O sobrenome dele é Saldanha, com D.",
        "Dados. João Rodrigo Salles é o nome completo.",
    ],
)
def test_nome_corrigido_sem_repetir_o_anterior_nao_admite(amb, texto):
    p = amb.abrir(
        "Admissão do Rodrigo Salles como analista de produto pleno.",
        admissao("Rodrigo Salles", None, "analista de produto", "pleno"),
    )
    p = amb.responder(p, {"texto": texto}, {"pessoas": [], "time": "Dados"}).json()
    assert espera_dado(p)
    assert (p["pedido"]["pessoa"], p["pedido"]["time"]) == (None, "dados")
    assert amb.escritas() == []
    # O nome completo destrava o pedido, e só a pessoa certa recebe os acessos.
    p = amb.responder(p, {"texto": "Rodrigo Saldanha"}, {"pessoas": ["Rodrigo Saldanha"]}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("rodrigo.saldanha@nimbus.dev", "dados", "analista-de-produto", "pleno") == 0
    assert amb.estado("rodrigo.salles@nimbus.dev") == VAZIO


@pytest.mark.parametrize(
    "texto",
    [
        "Desligamento. O nome está certo.",
        "Desligamento. O sobrenome é Vieira mesmo.",
        "Desligamento, e o RH já conferiu o nome.",
        "Desligamento. O nome confere. A gestora dele é a Helena Braga.",
    ],
)
def test_resposta_que_confirma_o_nome_desliga(amb, texto):
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    p = amb.responder(p, {"texto": texto}, desligamento()).json()
    assert p["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


# Tipo do pedido. "outro" é a leitura de um pedido incerto, cancelado ou sobre outro assunto


@pytest.mark.parametrize(
    ("texto", "tipo"),
    [
        ("Errei, na verdade é uma admissão: Marcos Vieira", "admissao"),
        ("Me enganei, não é desligamento, são férias. É o Marcos Vieira.", "outro"),
    ],
)
def test_tipo_corrigido_ou_negado_nao_desliga(amb, texto, tipo):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Desligamento do Marcos.", desligamento("Marcos"))
    p = amb.responder(p, {"texto": texto}, {"tipo": tipo, "pessoas": ["Marcos Vieira"]}).json()
    assert espera_dado(p)
    assert p["pedido"]["tipo"] is None
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []
    # O nome ficou guardado: basta dizer o tipo.
    p = amb.responder(p, {"texto": "Desligamento mesmo."}, {"tipo": "desligamento"}).json()
    assert p["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


def test_admissao_cancelada_nao_cria_acesso(amb):
    p = amb.abrir(
        "Admissão da Carla Mendes, engenheira de software plena.",
        admissao("Carla Mendes", None, "engenheira de software", "plena"),
    )
    texto = "Pode cancelar, ela não vai mais entrar. Era no time de Risco."
    p = amb.responder(p, {"texto": texto}, {"tipo": "outro", "time": "Risco"}).json()
    assert espera_dado(p)
    p = amb.responder(p, {"texto": "Nenhum dos dois."}, {"tipo": "outro"}).json()
    assert espera_dado(p)
    assert amb.escritas() == []


# O modelo devolve só o dado e deixa passar a ressalva: quem a percebe é o código.


@pytest.mark.parametrize(
    "texto",
    [
        "Marcos Vieira, mas a diretoria vai rever isso amanhã.",
        "Marcos Vieira, se ele não aceitar a mudança de time.",
        "Marcos Vieira, em princípio.",
    ],
)
def test_duvida_na_resposta_nao_desliga(amb, texto):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Precisamos desligar um colaborador.", desligamento())
    p = amb.responder(p, {"texto": texto}, {"pessoas": ["Marcos Vieira"]}).json()
    assert espera_dado(p)
    assert (p["pedido"]["tipo"], p["pedido"]["pessoa"]) == (None, "Marcos Vieira")
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []
    # O nome ficou guardado: basta dizer o tipo.
    p = amb.responder(p, {"texto": "Confirmado, é desligamento."}, desligamento()).json()
    assert p["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


@pytest.mark.parametrize(
    "texto", ["Risco, dependendo do orçamento.", "Risco, mas ainda aguardando o aceite dela."]
)
def test_duvida_na_resposta_nao_admite(amb, texto):
    p = amb.abrir(
        "Admissão da Carla Mendes, engenheira de software plena.",
        admissao("Carla Mendes", None, "engenheira de software", "plena"),
    )
    p = amb.responder(p, {"texto": texto}, {"time": "Risco"}).json()
    assert espera_dado(p)
    assert (p["pedido"]["tipo"], p["pedido"]["time"]) == (None, "risco")
    assert amb.escritas() == []
    p = amb.responder(p, {"texto": "Aprovada, é admissão."}, {"tipo": "admissao"}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("carla.mendes@nimbus.dev", "risco", "engenheiro-de-software", "pleno") == 0


@pytest.mark.parametrize(
    "texto",
    [
        "Marcos Vieira, último dia 30/04.",
        "Não é o Marcos Souza, mas sim o Marcos Vieira.",
        "Ele se chama Marcos Vieira.",
    ],
)
def test_resposta_sem_duvida_desliga(amb, texto):
    p = amb.abrir("Precisamos desligar um colaborador.", desligamento())
    p = amb.responder(p, {"texto": texto}, {"pessoas": ["Marcos Vieira"]}).json()
    assert p["situacao"] == "concluido"


def test_ressalva_no_pedido_completo_conclui(amb):
    texto = (
        "Admissão da Carla Mendes, engenheira de software plena no time de Risco, mas ela ainda não"
        " tem notebook."
    )
    leitura = admissao("Carla Mendes", "Risco", "engenheira de software", "plena")
    assert amb.abrir(texto, leitura)["situacao"] == "concluido"


@pytest.mark.parametrize(
    ("texto", "tipo"),
    [
        ("A Carla Mendes muda para Risco, como engenheira de software plena.", "outro"),
        ("Solicitação: Carla Mendes, engenheira de software plena no time de Risco.", None),
    ],
)
def test_pedido_sem_tipo_guarda_os_dados_e_pergunta(amb, texto, tipo):
    leitura = admissao("Carla Mendes", "Risco", "engenheira de software", "plena")
    p = amb.abrir(texto, leitura | {"tipo": tipo})
    assert espera_dado(p)
    assert p["pedido"]["tipo"] is None
    assert amb.escritas() == []
    p = amb.responder(p, {"texto": "É uma admissão."}, {"tipo": "admissao"}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("carla.mendes@nimbus.dev", "risco", "engenheiro-de-software", "pleno") == 0


# O que está escrito ao lado do nome


@pytest.mark.parametrize(
    "texto",
    [
        "Admissão\nNome: Carla Mendes\nTime: Risco\nCargo: Engenheira de software\nNível: Plena",
        "Admissão. Nome: Carla Mendes Time: Risco Cargo: Engenheira de software Nível: Plena",
        "Admissão\r\nCarla Mendes\r\nE-mail: carla@exemplo.com\r\nEngenheira de software plena, Risco",
        "Nova Contratação\nCarla Mendes\nPlena\nEngenheira de software\nRisco\n10/03",
        "Admissão da Carla Mendes\nEntra em 10/03\nEngenheira de software plena no time de Risco",
        "Admissão: Carla Mendes\nA Carla será engenheira de software plena no time de Risco.",
        "A Engenheira de Software Plena Carla Mendes entra no time de Risco.",
        # "é" e "à" não são as ligações "e" e "a", que podem unir dois sobrenomes.
        (
            "Admissão da Carla Mendes, engenheira de software plena no time de Risco. A gestora da"
            " Carla Mendes é a Marta Reis."
        ),
        "Carla entra em Risco como engenheira de software plena. Apresentem Carla Mendes à Marta.",
        "Assunto: Onboarding Carla Mendes\nEngenheira de software plena, time de Risco",
        (
            "Nome: Carla Mendes\nObservações: admissão em 10/03\nTime: Risco\nCargo: Engenheira de"
            " software\nNível: Plena"
        ),
        # "É" na linha de baixo não é sobrenome.
        "Admissão da Carla Mendes\nÉ engenheira de software plena\nTime de Risco",
    ],
)
def test_pedido_completo_em_outros_formatos_conclui(amb, texto):
    leitura = admissao("Carla Mendes", "Risco", "engenheira de software", "plena")
    p = amb.abrir(texto, leitura)
    assert (p["situacao"], p["pendencia"]) == ("concluido", None)


@pytest.mark.parametrize(
    "texto",
    [
        "O novo júnior Caio Reis entra como analista de produto no time de Risco.",
        "Entra em Risco o Analista de Produto Júnior Caio Reis.",
        "Admissão\nCargo: Analista de produto\nNível: Júnior\nCaio Reis\nTime: Risco",
    ],
)
def test_nivel_junior_antes_do_nome_conclui(amb, texto):
    p = amb.abrir(texto, admissao("Caio Reis", "Risco", "analista de produto", "júnior"))
    assert (p["situacao"], p["pendencia"]) == ("concluido", None)


@pytest.mark.parametrize(
    "texto",
    [
        "Desligamento\nColaborador: Marcos Vieira\nTime: Pagamentos\nÚltimo dia: 30/04",
        "Desligamento\nMarcos Vieira\nSaída: 30/04",
        "Desligamento do Marcos Vieira\nAtenciosamente, RH",
        "Favor DESLIGAR Marcos Vieira\nRH",
        "O último dia do Marcos Vieira é Sexta.",
        "Desligamento: O Marcos Vieira sai dia 30/04.",
        "De: Paula\nMarcos Vieira sai da empresa hoje.",
        "Desligamento\nNome: Marcos Vieira\nAviso prévio: indenizado",
        "Encerrar acessos do Marcos Vieira\nÉ o último dia dele",
        "Desligamento: Usuário Marcos Vieira",
        "Desligamento\nNome: Marcos Vieira\nUsuário: revogar",
    ],
)
def test_desligamento_em_outros_formatos_conclui(amb, texto):
    assert amb.abrir(texto, desligamento("Marcos Vieira"))["situacao"] == "concluido"
    assert amb.verificar(MARCOS, "--desligado") == 0


@pytest.mark.parametrize(
    "texto",
    [
        "Desligamento do Marcos Vieira Júnior.",
        "Desligamento do Júnior Marcos Vieira.",
        "Desligamento do Marcos Vieira\nNeto, dia 30.",
        "Desligamento do Marcos Vieira Neto: último dia 30/04.",
        "DESLIGAMENTO DO MARCOS VIEIRA NETO.",
        "Desligamento do Marcos Vieira e Silva.",
        "Desligamento do Marcos Vieira-Santos.",
        "Desligamento do MARCOS VIEIRA SANTOS, último dia 30/04.",
        "Assunto: saída de Marcos Vieira.\nO último dia do Marcos Vieira Santos é 30/04.",
        "Desligamento do Marcos Vieira\nSantos: 30/04",
        "Desligamento\nNome: João Marcos Vieira\nÚltimo dia: 30/04",
        "Desligamento: João Marcos Vieira, último dia 30/04.",
        "Colaborador(a): João Marcos Vieira\nData do desligamento: 30/04",
        "Desligamento do Marcos Vieira A. Santos.",
        "Desligamento do Marcos Vieira E Silva, dia 30.",
        "Desligamento do Marcos Vieira Pessoa, dia 30.",  # rótulo, mas também sobrenome
    ],
)
def test_nome_cortado_nao_desliga(amb, texto):
    antes = amb.estado(MARCOS)
    # O "Júnior" do nome pode ser lido também como nível.
    p = amb.abrir(texto, desligamento("Marcos Vieira") | {"nivel": "Júnior"})
    assert espera_dado(p)
    assert amb.estado(MARCOS) == antes
    assert amb.escritas() == []


def test_gestora_citada_na_resposta_mantem_o_nome(amb):
    p = amb.abrir(
        "Admissão do Rodrigo Salles como analista de produto pleno.",
        admissao("Rodrigo Salles", None, "analista de produto", "pleno"),
    )
    texto = "A gestora do Rodrigo é a Marta Reis, time de Dados"
    p = amb.responder(p, {"texto": texto}, {"pessoas": ["Rodrigo"], "time": "Dados"}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("rodrigo.salles@nimbus.dev", "dados", "analista-de-produto", "pleno") == 0


def test_nome_com_junior_repetido_na_resposta_conclui(amb):
    p = amb.abrir(
        "Admissão do Davi Reis Júnior como analista de produto pleno.",
        admissao("Davi Reis Júnior", None, "analista de produto", "pleno"),
    )
    texto = "O Davi Reis Júnior é do time de Dados"
    assert amb.responder(p, {"texto": texto}, {"time": "Dados"}).json()["situacao"] == "concluido"


# E-mail


@pytest.mark.parametrize(
    ("pessoa", "email"),
    [
        ("João Pará", "joao.para"),
        ("Li Na", "li.na"),
        ("Sra. Lia Prado", "lia.prado"),
        ("Dra. Vera Lopes", "vera.lopes"),
        ("Rui dos Santos", "rui.santos"),
        ("Na Li", "na.li"),  # com maiúscula, a ligação é o primeiro nome
        ("Dra. Da Eun Park", "da.park"),
    ],
)
def test_email_usa_o_primeiro_nome_e_o_ultimo_sobrenome(amb, pessoa, email):
    leitura = admissao(pessoa, "Risco", "analista de produto", "júnior")
    p = amb.abrir(f"Admissão: {pessoa}, analista de produto júnior no time de Risco.", leitura)
    assert p["situacao"] == "concluido"
    assert amb.perfil(f"{email}@nimbus.dev", "risco", "analista-de-produto", "junior") == 0


@pytest.mark.parametrize("pessoa", ["Rui dos", "Sra. Carla"])
def test_nome_sem_sobrenome_vira_pergunta(amb, pessoa):
    leitura = admissao(pessoa, "Risco", "analista de produto", "júnior")
    p = amb.abrir(f"Admissão: {pessoa}, analista de produto júnior no time de Risco.", leitura)
    assert espera_dado(p)
    assert amb.escritas() == []


# Titular do e-mail


def test_segunda_pessoa_nao_recebe_o_endereco_da_primeira(amb):
    p = amb.abrir(
        "Admissão da Ana Luísa Costa, engenheira de software sênior no time de Plataforma.",
        admissao("Ana Luísa Costa", "Plataforma", "engenheira de software", "sênior"),
    )
    assert amb.responder(p, {"aprovado": True}).json()["situacao"] == "concluido"
    antes, escritas = amb.estado("ana.costa@nimbus.dev"), len(amb.escritas())
    amb.reiniciar_api()

    p = amb.abrir(
        "Admissão da Ana Paula Costa, analista de produto júnior no time de Risco.",
        admissao("Ana Paula Costa", "Risco", "analista de produto", "júnior"),
    )
    assert espera_dado(p)
    assert "email_em_uso" in [i["etapa"] for i in amb.trilha(p)]
    assert (amb.estado("ana.costa@nimbus.dev"), len(amb.escritas())) == (antes, escritas)
    primeira = ("ana.costa@nimbus.dev", "plataforma", "engenheiro-de-software", "senior")
    assert amb.perfil(*primeira) == 0

    p = amb.responder(p, {"texto": "Ana Paula Moura"}, {"pessoas": ["Ana Paula Moura"]}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("ana.moura@nimbus.dev", "risco", "analista-de-produto", "junior") == 0
    assert amb.perfil(*primeira) == 0


def test_mesma_pessoa_reabre_o_pedido_que_falhou(amb):
    texto = "Admissão do Davi Rocha, analista de produto júnior no time de Risco."
    leitura = admissao("Davi Rocha", "Risco", "analista de produto", "júnior")
    amb.falhas(chat=("indisponivel", 1000))
    assert amb.abrir(texto, leitura)["situacao"] == "falhou"  # a criação tem limite
    amb.falhas(chat=("nenhum", 1))

    outra = "Admissão do Davi Lima Rocha, analista de produto júnior no time de Risco."
    assert espera_dado(amb.abrir(outra, leitura | {"pessoas": ["Davi Lima Rocha"]}))
    assert amb.abrir(texto, leitura)["situacao"] == "concluido"
    assert amb.perfil("davi.rocha@nimbus.dev", "risco", "analista-de-produto", "junior") == 0


def test_pedido_incompleto_nao_reserva_o_endereco(amb):
    leitura = admissao("Iara Dias Melo", None, "analista de produto", "júnior")
    assert espera_dado(
        amb.abrir("Admissão da Iara Dias Melo, analista de produto júnior.", leitura)
    )
    p = amb.abrir(
        "Admissão da Iara Melo, analista de produto júnior no time de Risco.",
        admissao("Iara Melo", "Risco", "analista de produto", "júnior"),
    )
    assert p["situacao"] == "concluido"


def test_admissoes_anteriores_a_tabela_tambem_valem(amb):
    leitura = admissao("Noa Luz Reis", "Risco", "analista de produto", "júnior")
    texto = "Admissão de Noa Luz Reis, analista de produto júnior no time de Risco."
    antigo = amb.abrir(texto, leitura)
    amb.parar_api()
    with sqlite3.connect(amb.pasta / "trilha.db") as banco:
        banco.execute("DROP TABLE titulares")
    banco.close()
    amb.reiniciar_api()
    outro = amb.abrir(texto.replace("Luz", "Gil"), leitura | {"pessoas": ["Noa Gil Reis"]})
    assert espera_dado(outro)
    assert amb.trilha(antigo)[0]["etapa"] == "pedido_recebido"


# Time, cargo e nível


@pytest.mark.parametrize(
    ("texto", "leitura", "campo", "resposta", "complemento", "perfil"),
    [
        (
            "Admissão de Clara Mendes, analista de produto pleno no time de DAD.",
            admissao("Clara Mendes", "DAD", "analista de produto", "pleno"),
            "time", "Dados", {"time": "Dados"},
            ("clara.mendes@nimbus.dev", "dados", "analista-de-produto", "pleno"),
        ),
        (
            "Admissão de Lívia Pires, analista de produto de nível plen no time de Risco.",
            admissao("Lívia Pires", "Risco", "analista de produto", "plen"),
            "nivel", "júnior", {"nivel": "júnior"},
            ("livia.pires@nimbus.dev", "risco", "analista-de-produto", "junior"),
        ),
        (  # o modelo "conserta" o que o RH escreveu
            "Admissão de Lia Pontes, analista de produto de nível plen no time de Risco.",
            admissao("Lia Pontes", "Risco", "analista de produto", "pleno"),
            "nivel", "pleno", {"nivel": "pleno"},
            ("lia.pontes@nimbus.dev", "risco", "analista-de-produto", "pleno"),
        ),
        (
            "Admissão de Vera Reis, engenheira de dados plena.",
            admissao("Vera Reis", None, "engenheira de dados", "plena"),
            "time", "Risco", {"time": "Risco"},
            ("vera.reis@nimbus.dev", "risco", "engenheiro-de-dados", "pleno"),
        ),
        (  # o modelo tira o time do cargo, e nem devolve o cargo
            "Admissão de Vera Prado, engenheira de dados plena.",
            admissao("Vera Prado", "dados", None, "plena"),
            "time", "Risco, engenheira de dados",
            {"time": "Risco", "cargo": "engenheira de dados"},
            ("vera.prado@nimbus.dev", "risco", "engenheiro-de-dados", "pleno"),
        ),
    ],
)  # fmt: skip
def test_valor_inexistente_vira_pergunta(amb, texto, leitura, campo, resposta, complemento, perfil):
    p = amb.abrir(texto, leitura)
    assert espera_dado(p)
    assert p["pedido"][campo] is None
    assert amb.escritas() == []
    assert amb.responder(p, {"texto": resposta}, complemento).json()["situacao"] == "concluido"
    assert amb.perfil(*perfil) == 0


@pytest.mark.parametrize(
    ("nome", "texto", "cargo", "nivel"),
    [
        ("Carla Mendes", "engenheira de software plena no time de Risco, início em 10/03", 0, 0),
        ("Otto Faria", "engenheiro(a) de software, nível PLENO, squad de risco", 0, 0),
        # O modelo devolve no masculino o que o RH escreveu no feminino.
        ("Nina Brito", "engenheira de software plena no time Risco", "engenheiro de software",
         "pleno"),
    ],
)  # fmt: skip
def test_flexoes_validas_nao_geram_pergunta(amb, nome, texto, cargo, nivel):
    leitura = admissao(nome, "Risco", cargo or "engenheira de software", nivel or "plena")
    p = amb.abrir(f"Admissão da {nome}, {texto}.", leitura)
    assert (p["situacao"], p["pendencia"]) == ("concluido", None)
    assert len(p["acessos"]["criados"]) == 8
    email = nome.lower().replace(" ", ".") + "@nimbus.dev"
    assert amb.perfil(email, "risco", "engenheiro-de-software", "pleno") == 0


def test_correcao_invalida_nao_recupera_o_valor_anterior(amb):
    p = amb.abrir(
        "Admissão do Rui Salles como analista de produto pleno.",
        admissao("Rui Salles", None, "analista de produto", "pleno"),
    )
    resposta = {"texto": "É do time Jurídico, e o nível certo é master"}
    p = amb.responder(p, resposta, {"time": "Jurídico", "nivel": "master"}).json()
    assert espera_dado(p)
    assert (p["pedido"]["time"], p["pedido"]["nivel"]) == (None, None)
    assert amb.escritas() == []
    p = amb.responder(p, {"texto": "Dados, pleno"}, {"time": "Dados", "nivel": "pleno"}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("rui.salles@nimbus.dev", "dados", "analista-de-produto", "pleno") == 0


@pytest.mark.parametrize(
    ("citado", "lido"),
    [
        ("Gestão de Risco", "Risco"),
        ("Risco e Fraude", "Risco"),
        ("Risco/Compliance", "Risco"),
        ("Plataforma Digital", "Plataforma"),
    ],
)
def test_time_que_o_modelo_cortou_vira_pergunta(amb, citado, lido):
    p = amb.abrir(
        f"Admissão da Nina Prado, analista de produto pleno no time de {citado}.",
        admissao("Nina Prado", lido, "analista de produto", "pleno"),
    )
    assert espera_dado(p)
    assert f'"{citado}" não existe no diretório' in p["pendencia"]["mensagem"]
    assert p["pedido"]["time"] is None
    assert amb.escritas() == []


def test_time_cortado_na_resposta_vira_pergunta(amb):
    p = amb.abrir(
        "Admissão da Nina Prado, analista de produto pleno.",
        admissao("Nina Prado", None, "analista de produto", "pleno"),
    )
    p = amb.responder(p, {"texto": "Gestão de Risco"}, {"time": "Risco"}).json()
    assert espera_dado(p)
    assert amb.escritas() == []


@pytest.mark.parametrize(
    "texto",
    [
        "Admissão da Carla Mendes, engenheira de software plena em Risco com início em 10/03.",
        "Admissão da Carla Mendes para o time Risco Engenheira de Software Plena",
        "Time: Risco Cargo: Engenheira de software Nível: Plena Nome: Carla Mendes. Admissão.",
        "A Carla Mendes entra em Risco e começa dia 10/03, como engenheira de software plena.",
        "Admissão\nCarla Mendes\nRisco\nEngenheira de software\nPlena",
    ],
)
def test_time_certo_ao_lado_de_outras_palavras_conclui(amb, texto):
    p = amb.abrir(texto, admissao("Carla Mendes", "Risco", "engenheira de software", "plena"))
    assert (p["situacao"], p["pendencia"]) == ("concluido", None)


def test_resposta_sobre_outro_campo_preserva_o_time(amb):
    p = amb.abrir(
        "Admissão da Carla Mendes, engenheira de software no time de Risco.",
        admissao("Carla Mendes", "Risco", "engenheira de software", None),
    )
    p = amb.responder(p, {"texto": "Plena"}, {"nivel": "Plena"}).json()
    assert p["situacao"] == "concluido"
    assert amb.perfil("carla.mendes@nimbus.dev", "risco", "engenheiro-de-software", "pleno") == 0


# Desligamento com sistemas instáveis


def test_desligamento_insiste_alem_de_40_falhas(amb):
    amb.falhas(email=("indisponivel", 60))
    p = amb.abrir("Desligamento da Priscila Alencar.", desligamento("Priscila Alencar"))
    assert p["situacao"] == "concluido"
    remocoes = [c for c in amb.registro() if c["sistema"] == "email"]
    assert [c["status"] for c in remocoes].count(503) == 60
    assert [c["efeito"] for c in amb.escritas()] == ["removido"] * 8
    revogados = [(a["sistema"], a["recurso"]) for a in p["acessos"]["revogados"]]
    assert len(revogados) == len(set(revogados)) == 8
    assert amb.verificar(PRISCILA, "--desligado") == 0


def test_remocao_que_grava_e_falha_nao_se_repete(amb):
    amb.falhas(email=("grava_e_falha", 1), nuvem=("grava_e_falha", 2), github=("grava_e_falha", 1))
    p = amb.abrir("Desligamento da Priscila Alencar.", desligamento("Priscila Alencar"))
    assert p["situacao"] == "concluido"
    assert len(p["acessos"]["revogados"]) == 8
    assert [c["efeito"] for c in amb.escritas()] == ["removido"] * 8
    assert amb.verificar(PRISCILA, "--desligado") == 0


def test_recusa_definitiva_termina_e_nao_derruba_os_outros(amb):
    recusar = amb.pasta / "recusar"
    recusar.touch()
    try:
        p = amb.abrir("Desligamento da Priscila Alencar.", desligamento("Priscila Alencar"))
    finally:
        recusar.unlink()
    assert p["situacao"] == "falhou"
    assert len(p["acessos"]["revogados"]) == 7
    negadas = [
        i["detalhe"] for i in amb.trilha(p)
        if i["etapa"] == "chamada_sistema" and i["detalhe"]["status"] == 403
    ]  # fmt: skip
    assert len(negadas) == 1
    assert amb.estado(PRISCILA) == VAZIO | {"email": True}


# Gemini sem resposta


def test_leitura_presa_e_repetida(amb):
    iara = admissao("Iara Lopes", "Risco", "analista de produto", "pleno")
    p = amb.abrir(
        "Admissão da Iara Lopes, analista de produto pleno em Risco.", {"presa": True}, iara
    )
    assert p["situacao"] == "concluido"
    assert amb.perfil("iara.lopes@nimbus.dev", "risco", "analista-de-produto", "pleno") == 0


# Relógio da máquina que volta no meio do pedido, como o do WSL ao ser corrigido


@pytest.mark.parametrize("aprovado", [False, True])
def test_relogio_que_recua_durante_a_abertura(amb, aprovado):
    p = amb.abrir(
        "Admissão da Lia Prates, engenheira de software sênior no time de Plataforma.",
        {"recuar": True},
        admissao("Lia Prates", "Plataforma", "engenheira de software", "sênior"),
    )
    assert p["pendencia"]["tipo"] == "aprovacao"
    fim = amb.responder(p, {"aprovado": aprovado}).json()
    assert (fim["situacao"], fim["pendencia"]) == ("concluido", None)
    opcoes = [] if aprovado else ["--sem-sensiveis"]
    perfil = ("plataforma", "engenheiro-de-software", "senior")
    assert amb.perfil("lia.prates@nimbus.dev", *perfil, *opcoes) == 0


def test_relogio_que_recua_antes_da_aprovacao(amb):
    p = amb.abrir(
        "Admissão da Noa Telles, engenheira de software sênior no time de Plataforma.",
        admissao("Noa Telles", "Plataforma", "engenheira de software", "sênior"),
    )
    amb.recuar_relogio()
    fim = amb.responder(p, {"aprovado": True}).json()
    assert (fim["situacao"], fim["pendencia"]) == ("concluido", None)
    perfil = ("plataforma", "engenheiro-de-software", "senior")
    assert amb.perfil("noa.telles@nimbus.dev", *perfil) == 0
    assert amb.responder(p, {"aprovado": True}).status_code == 409


def test_relogio_que_recua_antes_do_dado_que_faltava(amb):
    p = amb.abrir(
        "Admissão do Davi Moura, analista de produto pleno.",
        admissao("Davi Moura", None, "analista de produto", "pleno"),
    )
    assert espera_dado(p)
    amb.recuar_relogio()
    dado = {"tipo": None, "pessoas": [], "time": "Dados", "cargo": None, "nivel": None}
    fim = amb.responder(p, {"texto": "É do time de Dados"}, dado).json()
    assert (fim["situacao"], fim["pendencia"]) == ("concluido", None)
    assert amb.perfil("davi.moura@nimbus.dev", "dados", "analista-de-produto", "pleno") == 0


# Identificador do pedido


def test_id_com_espaco_e_outro_pedido(amb):
    p = amb.abrir(
        "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma.",
        admissao("Tiago Prado", "Plataforma", "engenheiro de software", "sênior"),
    )
    certo = p["pedido_id"]
    trilha, estado = amb.trilha(p), amb.estado("tiago.prado@nimbus.dev")
    for errado in (f"%20{certo}", f"{certo}%20"):
        assert amb.http.get(f"/pedidos/{errado}").status_code == 404
        assert amb.http.get(f"/pedidos/{errado}/trilha").status_code == 404
        assert amb.responder(p, {"aprovado": True}, id_=errado).status_code == 404
    assert amb.http.get(f"/pedidos/{certo}").json() == p
    assert (amb.trilha(p), amb.estado("tiago.prado@nimbus.dev")) == (trilha, estado)

    with ThreadPoolExecutor(2) as executor:  # ids diferentes não podem furar a trava do pedido
        ids = (certo, f"%20{certo}")
        juntas = list(executor.map(lambda i: amb.responder(p, {"aprovado": True}, id_=i), ids))
    assert [r.status_code for r in juntas] == [200, 404]
    assert amb.responder(p, {"aprovado": True}).status_code == 409
    fim = amb.http.get(f"/pedidos/{certo}").json()
    assert fim["situacao"] == "concluido"
    assert len(fim["acessos"]["criados"]) == 10
    assert amb.http.get(f"/pedidos/{certo}%20").status_code == 404


# Recomeçar do zero, como o README descreve


def test_recomecar_do_zero(amb):
    texto = "Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma."
    leitura = admissao("Tiago Prado", "Plataforma", "engenheiro de software", "sênior")
    amb.responder(amb.abrir(texto, leitura), {"aprovado": True})
    amb.abrir("Desligamento do Marcos Vieira.", desligamento("Marcos Vieira"))

    amb.parar_api()
    for banco in ("sessoes.db", "trilha.db"):
        for _ in range(20):  # no Windows, o arquivo demora um instante a ser liberado
            try:
                (amb.pasta / banco).unlink()
                break
            except PermissionError:
                time.sleep(0.1)
        assert not (amb.pasta / banco).exists()
    amb.nimbus.post("/admin/reset")
    amb.reiniciar_api()

    assert amb.registro() == []
    assert amb.estado(MARCOS)["email"] and amb.estado(PRISCILA)["email"]
    assert amb.estado("tiago.prado@nimbus.dev") == VAZIO
    p = amb.abrir(texto, leitura)
    assert p["pendencia"]["tipo"] == "aprovacao"
    perfil = ("tiago.prado@nimbus.dev", "plataforma", "engenheiro-de-software", "senior")
    assert amb.perfil(*perfil, "--sem-sensiveis") == 0
