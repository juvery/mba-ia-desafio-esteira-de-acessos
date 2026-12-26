import pytest
from conftest import VAZIO
from test_regressoes import MARCOS, admissao, desligamento, espera_dado


@pytest.mark.parametrize("nome_lido", ["Marco Vieira", "Marcos Vieira"])
def test_revisao_f886_correcao_de_identidade(amb, nome_lido):
    # Mesmo texto do RH, com leitura fiel ou repetição indevida do nome antigo.
    antes = amb.estado(MARCOS)
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    assert espera_dado(p)
    amb.reiniciar_api()
    texto = "Desligamento. O nome correto é Marco Vieira."
    r = amb.responder(p, {"texto": texto}, desligamento(nome_lido))
    assert r.status_code == 200
    p = r.json()
    assert espera_dado(p) and p["pedido"]["pessoa"] is None
    assert amb.estado(MARCOS) == antes and amb.escritas() == []
    # A resposta vaga não pode restaurar a pessoa descartada.
    r = amb.responder(p, {"texto": "É isso mesmo."}, {"pessoas": []})
    assert r.status_code == 200 and espera_dado(r.json())
    assert amb.estado(MARCOS) == antes and amb.escritas() == []
    assert "plano_da_politica" not in [i["etapa"] for i in amb.trilha(p)]


def test_revisao_f886_primeiro_nome(amb):
    texto = "Admissão de Na Young Kim, analista de produto júnior no time de Risco."
    p = amb.abrir(texto, admissao("Na Young Kim", "Risco", "analista de produto", "júnior"))
    assert p["situacao"] == "concluido"
    assert p["pedido"]["pessoa"] == "Na Young Kim"
    assert amb.estado("young.kim@nimbus.dev") == VAZIO
    assert amb.perfil("na.kim@nimbus.dev", "risco", "analista-de-produto", "junior") == 0
    assert len(p["acessos"]["criados"]) == 7


@pytest.mark.parametrize("time_lido", ["Risco Operacional", "Risco"])
def test_revisao_f886_time_composto(amb, time_lido):
    # Uma leitura truncada deve produzir a mesma pendência que a leitura fiel.
    texto = "Admissão de Nara Mota, analista de produto pleno no time de Risco Operacional."
    p = amb.abrir(texto, admissao("Nara Mota", time_lido, "analista de produto", "pleno"))
    assert espera_dado(p) and p["pedido"]["time"] is None
    assert amb.estado("nara.mota@nimbus.dev") == VAZIO and amb.escritas() == []
    r = amb.responder(p, {"texto": "É do time de Dados."}, {"time": "Dados"})
    assert r.status_code == 200 and r.json()["situacao"] == "concluido"
    assert amb.perfil("nara.mota@nimbus.dev", "dados", "analista-de-produto", "pleno") == 0
