"""Pedidos da cliente de 21/12/2026: ABC (aplicação da caução, validação de recebíveis) e Bradesco Invest Fácil."""
from datetime import date
from decimal import Decimal

import pytest

from conciliacao.classificacao import classificar
from conciliacao.configuracao import _data_da_regra
from conciliacao.modelos import ExtratoLido, LancamentoExtrato
from conciliacao.planejamento import planejar

INICIO = date(2026, 12, 21)
ANTES = date(2026, 12, 18)

TRANSFERENCIAS = [   # conta do extrato, histórico, operação, origem, destino, histórico no Protheus
    ("abc_caucao", "APLICACAO", "debito", "abc_caucao", "abc_aplic", "TRANSF ABC CAU P/ ABC APLIC"),
    ("abc_caucao", "RESG.APLICACAO", "credito", "abc_aplic", "abc_caucao", "TRANSF ABC RESGATE APLIC P/ ABC CAU"),
    ("abc_cc", "RESG.APLICACAO", "credito", "abc_aplic", "abc_cc", "TRANSF ABC RESGATE APLIC P/ ABC C/C"),
    ("bradesco_cc", "APLIC.AUTOM.INVESTFACIL* 181226", "debito", "bradesco_cc", "bradesco_aplic",
     "TRANSF BRAD CC P/ BRAD APLIC"),
    ("bradesco_cc", "APLIC.INVEST FACIL 1234567", "debito", "bradesco_cc", "bradesco_aplic",
     "TRANSF BRAD CC P/ BRAD APLIC"),
    ("bradesco_cc", "RESG.AUTOM.INVEST FACIL* 181226", "credito", "bradesco_aplic", "bradesco_cc",
     "TRANSF BRAD RESGATE APLIC P/ BRAD CC"),
    ("bradesco_cc", "RESGATE INVEST FACIL 1234567", "credito", "bradesco_aplic", "bradesco_cc",
     "TRANSF BRAD RESGATE APLIC P/ BRAD CC"),
]


def _lancamento(cadastro, conta, historico, operacao, data):
    return LancamentoExtrato(conta=cadastro.conta(conta), arquivo="x.pdf", indice=0, data=data,
                             historico=historico, operacao=operacao, valor=Decimal("100.00"))


def _plano(cadastro, conta, historico, operacao, data):
    extrato = ExtratoLido(arquivo="x.pdf", conta=cadastro.conta(conta), eh_detalhe_tarifas=False, banco=None,
                          metodo="layout", aviso=None, conferencia_ok=True, saldo_anterior=Decimal("100.00"),
                          lancamentos=[_lancamento(cadastro, conta, historico, operacao, data)])
    return planejar([extrato], cadastro, data)


@pytest.mark.parametrize("conta, historico, operacao, origem, destino, no_protheus", TRANSFERENCIAS)
def test_aplicacao_e_resgate_viram_transferencia(cadastro, conta, historico, operacao, origem, destino, no_protheus):
    plano = _plano(cadastro, conta, historico, operacao, INICIO)
    [t] = plano.transferencias
    assert (t.origem.chave, t.destino.chave, t.valor, t.historico) == (origem, destino, Decimal("100.00"), no_protheus)
    assert not plano.pendencias


@pytest.mark.parametrize("conta, historico, operacao", [t[:3] for t in TRANSFERENCIAS[:-1]]
                         + [("abc_cc", "VALIDACAO RECEBIVEIS", "debito")])
def test_dia_anterior_ao_inicio_continua_pendencia(cadastro, conta, historico, operacao):
    # A equipe já lançou esses dias à mão: reprocessá-los (Safra ATUALIZADO) não pode lançar de novo
    plano = _plano(cadastro, conta, historico, operacao, ANTES)
    assert not list(plano.itens())
    assert len(plano.pendencias) == 1


@pytest.mark.parametrize("historico", ["VALIDACAO RECEBIVEIS", "Validação Recebíveis", "DESPESA REGISTRO RECEBIVEIS"])
def test_validacao_de_recebiveis_e_tarifa(cadastro, historico):
    assert classificar(_lancamento(cadastro, "abc_cc", historico, "debito", INICIO),
                       cadastro.regras).categoria.value == "tarifa"


def test_rentabilidade_do_invest_facil_continua_pendencia(cadastro):
    lancamento = _lancamento(cadastro, "bradesco_cc", "RENTAB.INVEST FACILCRED* 181226", "credito", INICIO)
    assert classificar(lancamento, cadastro.regras).categoria.value == "nao_reconhecido"


def test_data_da_regra_invalida_para_o_robo():
    with pytest.raises(ValueError, match="a_partir_de"):
        _data_da_regra({"nome": "x", "a_partir_de": "2026-12-21"})
