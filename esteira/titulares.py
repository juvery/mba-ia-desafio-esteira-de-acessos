"""De quem é cada e-mail corporativo criado pela esteira.

O endereço usa só o primeiro nome e o último sobrenome, então duas pessoas podem chegar ao mesmo. O
diretório é somente leitura e não conhece quem foi admitido por aqui: esta tabela conhece. O vínculo
nunca é desfeito, porque um pedido que falhou no meio pode já ter criado acessos.
"""

import json
import sqlite3

from . import trilha
from .leitura import palavras

_pronto: sqlite3.Connection | None = None


def _banco() -> sqlite3.Connection:
    global _pronto
    banco = trilha.banco()
    if _pronto is not banco:
        _criar_tabela(banco)
        _pronto = banco
    return banco


def _criar_tabela(banco: sqlite3.Connection) -> None:
    """Cria a tabela. Na primeira vez, traz as admissões que já estavam na trilha."""
    banco.execute("BEGIN IMMEDIATE")
    try:
        existe = banco.execute("SELECT 1 FROM sqlite_master WHERE name = 'titulares'").fetchone()
        if not existe:
            banco.execute(
                "CREATE TABLE titulares ("
                " email TEXT PRIMARY KEY, identidade TEXT NOT NULL,"
                " pessoa TEXT NOT NULL, pedido_id TEXT NOT NULL)"
            )
            antigos = banco.execute(
                "SELECT pedido_id, detalhe FROM trilha WHERE etapa = 'pedido_estruturado'"
                " ORDER BY seq"
            ).fetchall()
            for pedido_id, detalhe in antigos:
                pedido = json.loads(detalhe)
                if pedido["tipo"] == "admissao":
                    _inserir(banco, pedido["email"], pedido["pessoa"], pedido_id)
        banco.execute("COMMIT")
    except BaseException:
        banco.execute("ROLLBACK")
        raise


def _identidade(pessoa: str) -> str:
    return " ".join(palavras(pessoa))


def _inserir(banco: sqlite3.Connection, email: str, pessoa: str, pedido_id: str) -> None:
    banco.execute(
        "INSERT INTO titulares (email, identidade, pessoa, pedido_id) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (email) DO NOTHING",
        (email, _identidade(pessoa), pessoa, pedido_id),
    )


def outro_titular(email: str, pessoa: str) -> str | None:
    """O nome de quem já tem o endereço, se for outra pessoa."""
    dono = (
        _banco()
        .execute("SELECT identidade, pessoa FROM titulares WHERE email = ?", (email,))
        .fetchone()
    )
    return dono[1] if dono and dono[0] != _identidade(pessoa) else None


def reservar(email: str, pessoa: str, pedido_id: str) -> str | None:
    """Vincula o endereço à pessoa e devolve None, ou devolve o nome do outro titular.

    A chave única decide quem chegou primeiro, e a mesma pessoa pode reservar de novo.
    """
    _inserir(_banco(), email, pessoa, pedido_id)
    return outro_titular(email, pessoa)
