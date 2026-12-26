import sqlite3
from contextlib import closing

from conftest import VAZIO
from test_regressoes import MARCOS, admissao, desligamento, espera_dado


def reservas(amb, pedido):
    uri = (amb.pasta / "trilha.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return db.execute(
            "SELECT email, pessoa FROM titulares WHERE pedido_id = ? ORDER BY email",
            (pedido["pedido_id"],),
        ).fetchall()


def test_nome_omitido_apos_correcao(amb):
    antes = amb.estado(MARCOS)
    p = amb.abrir("Solicitação para Marcos Vieira.", {"tipo": None, "pessoas": ["Marcos Vieira"]})
    assert espera_dado(p)
    amb.reiniciar_api()
    texto = "Desligamento. O nome correto é Marco Vieira."
    for mensagem, leitura in [(texto, desligamento()), ("É isso mesmo.", {"pessoas": []})]:
        r = amb.responder(p, {"texto": mensagem}, leitura)
        assert r.status_code == 200
        p = r.json()
        assert espera_dado(p) and p["pedido"]["pessoa"] is None
        assert amb.estado(MARCOS) == antes and amb.escritas() == []
        assert "plano_da_politica" not in [i["etapa"] for i in amb.trilha(p)]
        if mensagem == texto:
            amb.reiniciar_api()


def test_titulares_distintos(amb):
    def admitir(nome, time):
        texto = f"Admissão de {nome}, analista de produto júnior no time de {time}."
        return amb.abrir(texto, admissao(nome, time, "analista de produto", "júnior"))

    na, young = "na.kim@nimbus.dev", "young.kim@nimbus.dev"
    a = admitir("Na Young Kim", "Risco")
    assert a["situacao"] == "concluido"
    assert amb.estado(young) == VAZIO
    assert amb.perfil(na, "risco", "analista-de-produto", "junior") == 0
    amb.reiniciar_api()
    b = admitir("Young Kim", "Dados")
    assert b["situacao"] == "concluido"
    assert amb.perfil(young, "dados", "analista-de-produto", "junior") == 0
    assert amb.perfil(na, "risco", "analista-de-produto", "junior") == 0
    assert reservas(amb, b) == [(young, "Young Kim")]
    uri = (amb.pasta / "trilha.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute("SELECT pessoa FROM titulares WHERE email = ?", (na,)).fetchall() == [
            ("Na Young Kim",)
        ]


def test_outro_time_truncado(amb):
    texto = "Admissão de Rita Luz, analista de produto júnior no time de Dados Corporativos."
    p = amb.abrir(texto, admissao("Rita Luz", "Dados", "analista de produto", "júnior"))
    assert espera_dado(p) and p["pedido"]["time"] is None
    assert amb.estado("rita.luz@nimbus.dev") == VAZIO and amb.escritas() == []
    assert reservas(amb, p) == []
    assert "plano_da_politica" not in [i["etapa"] for i in amb.trilha(p)]
    r = amb.responder(p, {"texto": "É do time de Dados."}, {"time": "Dados"})
    assert r.status_code == 200 and r.json()["situacao"] == "concluido"
    assert amb.perfil("rita.luz@nimbus.dev", "dados", "analista-de-produto", "junior") == 0
