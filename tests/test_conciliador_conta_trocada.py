"""Produção, 22/12/2026: o Conciliador abriu os saldos com o banco da conta anterior e o dia parou com 7 contas sem
verificar. Agora o filtro é refeito e, se a troca persistir, só aquela conta fica de fora."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from conciliacao import executor as modulo
from conciliacao.executor import Executor
from conciliacao.modelos import Rotina
from conciliacao.planejamento import planejar
from conciliacao.protheus import conciliador, seletores as s
from conciliacao.protheus.conciliador import TENTATIVAS_FILTRO, ContaTrocada
from conciliacao.registro import ERRO, Registro
from tests.conftest import DIA


@pytest.fixture
def filtro(monkeypatch):
    """trocas: quantas leituras seguidas vêm com a conta errada."""
    def preparar(trocas):
        preparos, fechados = [], []

        def ler(*_):
            if len(preparos) <= trocas:
                raise ContaTrocada("Saldos bancários de outra conta")
            return {s.CONC_SALDO_ATUAL: Decimal("1.00")}
        monkeypatch.setattr(conciliador, "_preparar", lambda *_a, redigitar=False: preparos.append(redigitar))
        monkeypatch.setattr(conciliador, "ler_saldos", ler)
        monkeypatch.setattr(conciliador, "_fechar_modais", lambda *_: fechados.append(True))
        tela = SimpleNamespace(print=lambda _nome: None)
        conciliacao = SimpleNamespace(conta=SimpleNamespace(chave="itau_cc"))
        return (lambda: conciliador._filtrar_e_ler_saldos(tela, None, conciliacao)), preparos, fechados
    return preparar


def test_refaz_o_filtro_digitando_tudo_de_novo(filtro):
    ler, preparos, _ = filtro(trocas=1)
    assert ler()[s.CONC_SALDO_ATUAL] == Decimal("1.00")
    assert preparos == [False, True]


def test_troca_persistente_desiste_e_libera_a_tela(filtro):
    ler, preparos, fechados = filtro(trocas=99)
    with pytest.raises(ContaTrocada):
        ler()
    assert len(preparos) == TENTATIVAS_FILTRO and fechados == [True]


def test_conta_trocada_nao_impede_as_outras_contas(monkeypatch, tmp_path, extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    trocada = plano.conciliacoes[0].conta.chave
    visitadas = []

    def conciliar(_sessao, conciliacao, ensaio=False):
        visitadas.append(conciliacao.conta.chave)
        if conciliacao.conta.chave == trocada:
            raise ContaTrocada("Saldos bancários de outra conta")
        return True, conciliacao.saldo_extrato, None
    monkeypatch.setattr(modulo.conciliador, "conciliar", conciliar)
    registro = Registro(":memory:")
    executor = Executor(plano, cadastro, SimpleNamespace(protheus_cdp_url=None), registro, pasta_saida=tmp_path,
                        rotinas={Rotina.CONCILIACAO})
    monkeypatch.setattr(executor, "_contas_com_problema", set)
    executor._executar_conciliacoes(None)
    assert len(plano.conciliacoes) > 1 and visitadas == [c.conta.chave for c in plano.conciliacoes]
    assert registro.status_conciliacao(plano.conciliacoes[0]) == ERRO
    assert all(executor.resultado.conciliacoes[c][0] == "conciliado" for c in visitadas[1:])
