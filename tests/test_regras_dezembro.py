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
    ("caixa_vinculada", "AP CDB 95 000001", "debito", "caixa_vinculada", "caixa_aplic", "TRANSF CEF VINC P/ CEF APLIC"),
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


@pytest.mark.parametrize("conta, historico, operacao, regra", [
    ("bradesco_cc", "RENTAB.INVEST FACILCRED* 181226", "credito", "rentabilidade_invest_facil"),   # nunca rendimento
    ("safra_cc", "DEBITO DE CAMBIO LIQUIDACAO DO CONTR 123456789 1234567", "debito", "cambio_safra"),
    ("safra_cc", "DEBITO DE CAMBIO IR SOBRE CONTRATO N 123456789 1234567", "debito", "cambio_safra"),
    ("santander_cc", "PREST. EMPREST/FINANC. C/ GARA NTIA PARC 001/010 123456", "debito", "emprestimo_santander"),
    ("santander_cc", "CREDITO DE COBRANCA EM DINHEI RO 0000/000000000 000000", "credito",
     "cobranca_em_dinheiro_santander"),
])
def test_baixa_manual_confirmada_pela_cliente(cadastro, conta, historico, operacao, regra):
    resultado = classificar(_lancamento(cadastro, conta, historico, operacao, INICIO), cadastro.regras)
    assert (resultado.categoria.value, resultado.regra) == ("acao_manual", regra)


def test_resgate_do_fundo_do_bb_vira_transferencia(cadastro):
    plano = _plano(cadastro, "bb_cc", "BB RF LP Empresa", "credito", date(2026, 12, 22))
    [t] = plano.transferencias
    assert (t.origem.chave, t.destino.chave, t.valor) == ("bb_aplic", "bb_cc", Decimal("100.00"))
    assert t.historico == "TRANSF BB RESGATE APLIC P/ BB CC"
    assert not plano.pendencias


@pytest.mark.parametrize("operacao, data", [("credito", INICIO), ("debito", date(2026, 12, 22))])
def test_fundo_do_bb_em_21_12_ou_a_debito_continua_pendencia(cadastro, operacao, data):
    plano = _plano(cadastro, "bb_cc", "BB RF LP Empresa", operacao, data)
    assert not list(plano.itens())
    assert len(plano.pendencias) == 1


def test_data_da_regra_invalida_para_o_robo():
    with pytest.raises(ValueError, match="a_partir_de"):
        _data_da_regra({"nome": "x", "a_partir_de": "2026-12-21"})


# --- Caixa vinculada: transferência do Itaú (reconhecida pelo par) e "ENVIO TEV" para a C/C
def _extrato(cadastro, conta, *linhas, data=INICIO):
    arquivo = f"{conta}.pdf"
    return ExtratoLido(arquivo=arquivo, conta=cadastro.conta(conta), eh_detalhe_tarifas=False, banco=None,
                       metodo="layout", aviso=None, conferencia_ok=True, saldo_anterior=Decimal("0"),
                       lancamentos=[LancamentoExtrato(conta=cadastro.conta(conta), arquivo=arquivo, indice=i, data=data,
                                                      historico=h, operacao=op, valor=Decimal(v))
                                    for i, (h, op, v) in enumerate(linhas)])


PAGAMENTO = "PAGAMENTOS A FORNECEDORES"


def _nao_lancados(plano):
    """Pendências de lançamento (sem as de saldo: o Itaú fictício não traz a linha de saldo do dia)."""
    return [p.historico for p in plano.pendencias if p.historico]


def test_pagamento_do_itau_com_credito_igual_na_vinculada_vira_uma_transferencia(cadastro):
    plano = planejar([
        _extrato(cadastro, "itau_cc", (PAGAMENTO, "debito", "750.00"), (PAGAMENTO, "debito", "3000.00")),
        _extrato(cadastro, "caixa_vinculada", ("CR PIX DM 101010", "credito", "3000.00")),
    ], cadastro, INICIO)
    [t] = plano.transferencias
    assert (t.origem.chave, t.destino.chave, t.valor) == ("itau_cc", "caixa_vinculada", Decimal("3000.00"))
    assert t.historico == "TRANSF ITAU C/C P/ CEF VINC"
    assert [l.valor for l in plano.fora_do_escopo] == [Decimal("750.00")]   # o outro pagamento não é tocado
    assert not _nao_lancados(plano)


@pytest.mark.parametrize("valor_itau, data", [("2999.99", INICIO), ("3000.00", ANTES)])
def test_credito_na_vinculada_sem_par_ou_antes_do_inicio_e_pendencia(cadastro, valor_itau, data):
    plano = planejar([
        _extrato(cadastro, "itau_cc", (PAGAMENTO, "debito", valor_itau), data=data),
        _extrato(cadastro, "caixa_vinculada", ("CR PIX DM 101010", "credito", "3000.00"), data=data),
    ], cadastro, data)
    assert not plano.transferencias
    assert _nao_lancados(plano) == ["CR PIX DM 101010"]


def test_um_debito_nao_serve_para_dois_creditos(cadastro):
    plano = planejar([
        _extrato(cadastro, "itau_cc", (PAGAMENTO, "debito", "3000.00")),
        _extrato(cadastro, "caixa_vinculada", ("CR PIX DM 1", "credito", "3000.00"), ("CR PIX DM 2", "credito", "3000.00")),
    ], cadastro, INICIO)
    assert len(plano.transferencias) == 1
    assert _nao_lancados(plano) == ["CR PIX DM 2"]


def test_envio_tev_da_vinculada_para_a_conta_corrente(cadastro):
    plano = planejar([
        _extrato(cadastro, "caixa_vinculada", ("ENVIO TEV 101010", "debito", "500.00")),
        _extrato(cadastro, "caixa_cc", ("CRED TEV 101010", "credito", "500.00")),
    ], cadastro, INICIO)
    [t] = plano.transferencias
    assert (t.origem.chave, t.destino.chave, t.historico) == ("caixa_vinculada", "caixa_cc", "TRANSF CEF VINC P/ CEF C/C")
    assert t.aviso is None and not plano.pendencias
