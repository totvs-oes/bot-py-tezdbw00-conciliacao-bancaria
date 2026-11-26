import json
from datetime import date
from decimal import Decimal

from conciliacao.extratos.leitura import ler_resposta_api
from conciliacao.planejamento import documento, planejar
from tests.conftest import DIA, FIXTURES


def _transferencias(plano, origem, destino):
    return [t for t in plano.transferencias if t.origem.chave == origem and t.destino.chave == destino]


def _pendencias(plano, trecho):
    return [p for p in plano.pendencias if trecho in p.motivo]


def test_liberacao_de_caucao_lancada_uma_vez_e_pareada(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)

    bradesco = _transferencias(plano, "bradesco_caucao", "bradesco_cc")
    assert sorted(t.valor for t in bradesco) == [Decimal("359210.04"), Decimal("888537.02")]
    assert all(t.aviso is None for t in bradesco)  # crédito achado no extrato da CC
    assert all(t.historico == "TRANSF BRAD CAU P/ BRAD C/C" for t in bradesco)

    itau = _transferencias(plano, "itau_caucao", "itau_cc")
    assert len(itau) == 9 and all(t.aviso is None for t in itau)

    # Nenhuma contrapartida sobrou como pendência
    assert not _pendencias(plano, "sem o débito correspondente")


def test_consolidacao_santander(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)

    para_376 = _transferencias(plano, "santander_caucao_central", "santander_caucao_376")
    para_432 = _transferencias(plano, "santander_caucao_central", "santander_caucao_432")
    assert [t.valor for t in para_376] == [Decimal("492913.40")]
    assert [t.valor for t in para_432] == [Decimal("749258.58")]
    assert para_376[0].historico == "TRANSF SANT CAU P/ SANT CAU"

    # A caução central não tem extrato próprio; os valores batem com o SALDO VINCULADO LIBERADO do dia
    assert [t.valor for t in _transferencias(plano, "santander_caucao_376", "santander_cc")] == [Decimal("492913.40")]
    assert [t.valor for t in _transferencias(plano, "santander_caucao_432", "santander_cc")] == [Decimal("749258.58")]

    # Consolidação vem antes da liberação para a CC
    chaves = [t.origem.chave for t in plano.transferencias]
    assert chaves.index("santander_caucao_central") < chaves.index("santander_caucao_376")


def test_resgate_usa_conta_aplicacao_do_mesmo_banco(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    resgate = _transferencias(plano, "bradesco_aplic", "bradesco_cc")
    assert [t.valor for t in resgate] == [Decimal("56334010.74")]
    assert resgate[0].historico == "TRANSF BRAD RESGATE APLIC P/ BRAD CC"
    assert resgate[0].aviso is None


def test_tarifas_e_rendimentos(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    tarifas_bradesco = [t.valor for t in plano.tarifas if t.conta.chave == "bradesco_cc"]
    assert tarifas_bradesco == [Decimal(v) for v in ("630.00", "33.95", "67.90", "14.42", "589.40", "48.51")]
    assert all(len(t.historico) <= 40 for t in plano.tarifas)
    assert [r.valor for r in plano.rendimentos] == [Decimal("0.28"), Decimal("24.85")]
    assert all(r.conta.chave == "itau_cc" and r.historico == "REND APLIC" for r in plano.rendimentos)


def test_somente_lancamentos_da_data_do_movimento(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    assert all(i.data == DIA for i in plano.itens())
    # 10/09 tem tarifas no ABC que não podem entrar no plano de 09/09
    assert Decimal("766.29") not in [t.valor for t in plano.tarifas]


def test_nao_reconhecido_vira_pendencia_e_nao_lancamento(resposta_api, cadastro):
    """Histórico sem regra: pendência, nunca lançamento. (Até 09/10/2026 o exemplo real era o "DOC/TED INTERNET" do
    Bradesco, que a cliente definiu como tarifa de TED.)"""
    for extrato in resposta_api["banco_0237"]:
        for lancamento in extrato["lancamentos"]:
            if lancamento["historico"].startswith("DOC/TED INTERNET"):
                lancamento["historico"] = "LANCAMENTO SEM REGRA 1704220"
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)
    nao_reconhecidos = _pendencias(plano, "não reconhecido")
    assert {p.historico for p in nao_reconhecidos} == {"LANCAMENTO SEM REGRA 1704220"}
    assert not [t for t in plano.tarifas if t.historico.startswith("LANCAMENTO SEM REGRA")]


def test_doc_ted_internet_do_bradesco_e_tarifa(extratos, cadastro):
    """Cliente, 09/10/2026: "DOC/TED INTERNET" no Bradesco = tarifa de TED."""
    plano = planejar(extratos, cadastro, DIA)
    assert not _pendencias(plano, "não reconhecido")
    assert [t.valor for t in plano.tarifas if t.historico.startswith("DOC/TED INTERNET")] == [Decimal("48.51")]


def test_kg_vira_pendencia_de_baixa_manual_e_dev_pag_bol_e_ignorado(extratos, cadastro):
    """Respostas da cliente em 05/10/2026."""
    plano = planejar(extratos, cadastro, DIA)
    assert not [p for p in plano.pendencias if p.historico == "KG 3361823"]   # cliente, 09/11/2026: baixa manual não é pendência
    kg = [p for p in plano.baixa_manual if p.historico == "KG 3361823"]
    assert len(kg) == 1 and "Contas a Pagar" in kg[0].motivo and "baixa manual" in kg[0].acao
    assert Decimal("3822891.45") not in [i.valor for i in plano.itens()]
    assert not [p for p in plano.pendencias if (p.historico or "").startswith("DEV PAG BOL")]
    assert any(l.historico.startswith("DEV PAG BOL") for l in plano.fora_do_escopo)


def _daycoval():
    """Saída real da API (layout Daycoval) para os extratos de exemplo enviados pela cliente em 05/10/2026."""
    return json.loads((FIXTURES / "extratos_daycoval.json").read_text(encoding="utf-8"))


def test_daycoval_liberacao_de_caucao(cadastro):
    plano = planejar(ler_resposta_api(_daycoval(), cadastro), cadastro, date(2026, 9, 3))
    transf = _transferencias(plano, "daycoval_caucao", "daycoval_cc")
    assert [t.valor for t in transf] == [Decimal("704838.40")]
    assert transf[0].aviso is None and transf[0].historico == "TRANSF DAYC CAU P/ DAYC C/C"
    assert len(plano.itens()) == 1 and not plano.pendencias
    saldos = {c.conta.chave: c.saldo_extrato for c in plano.conciliacoes}
    assert saldos == {"daycoval_cc": Decimal("2240347.90"), "daycoval_caucao": Decimal("0.00")}


def test_daycoval_amortizacao_vira_pendencia(cadastro):
    plano = planejar(ler_resposta_api(_daycoval(), cadastro), cadastro, date(2026, 9, 1))
    assert [t.valor for t in plano.tarifas] == [Decimal("306.53")]
    assert not _pendencias(plano, "Amortização de contrato")
    amortizacao = [p for p in plano.baixa_manual if "Amortização de contrato" in p.motivo]
    assert [p.valor for p in amortizacao] == [Decimal("598944.22")] and "baixa manual" in amortizacao[0].acao
    assert not _pendencias(plano, "não reconhecido")


def test_tarifa_agrupada_sem_detalhe_vira_pendencia(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    pendencias = _pendencias(plano, "Tarifa agrupada")
    assert sorted((p.conta.chave, p.valor) for p in pendencias) == [
        ("bb_cc", Decimal("100.38")), ("itau_cc", Decimal("924.84")), ("itau_cc", Decimal("2399.32"))]
    assert not {Decimal("100.38"), Decimal("924.84"), Decimal("2399.32")} & {t.valor for t in plano.tarifas}


def test_tar_custas_itau_abre_pelo_relatorio_de_tarifas(resposta_api, cadastro):
    """Cliente (05/10/2026): TAR/CUSTAS do Itaú não é lançado direto; abre pelo relatório de tarifas, como o BB."""
    resposta_api["banco_0341"].append({
        "arquivo": "TARIFAS ITAU 09-09.pdf", "metodo": "ia", "aviso": None, "conta": None,
        "lancamentos": [{"data": "09/09/2026", "historico": h, "operacao": "debito", "valor": v}
                        for h, v in (("TARIFA DE COBRANCA", 2800.00), ("TARIFA MANUTENCAO TITULO VENCIDO", 524.16))],
        "conferencia": {"saldo_anterior": None, "saldo_final": None, "ok": None},
    })
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)
    detalhadas = [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS ITAU")]
    assert [t.valor for t in detalhadas] == [Decimal("2800.00"), Decimal("524.16")]  # soma = 924,84 + 2.399,32
    assert all(t.conta.chave == "itau_cc" for t in detalhadas)
    assert not [p for p in _pendencias(plano, "Tarifa agrupada") if p.conta.chave == "itau_cc"]


def test_relatorio_real_do_itau_lanca_tarifa_por_boleto_da_linha_que_ele_explica(resposta_api, cadastro):
    """Leitura real da API (layout "Tarifas Itaú") do relatório de 09/09: explica só a linha de R$ 2.399,32.
    Cliente (06/10/2026): uma tarifa por boleto. A linha de R$ 924,84, sem relatório, continua pendência."""
    resposta_api["banco_0341"] += json.loads((FIXTURES / "tarifas_itau_09-09.json").read_text(encoding="utf-8"))["banco_0341"]
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)

    detalhadas = [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS ITAU")]
    assert len(detalhadas) == 374 and sum(t.valor for t in detalhadas) == Decimal("2399.32")
    assert all(t.conta.chave == "itau_cc" for t in detalhadas)
    assert detalhadas[0].historico == "TAR COBRANCA 00118299-7"
    pendentes_itau = [p.valor for p in _pendencias(plano, "Tarifa agrupada") if p.conta.chave == "itau_cc"]
    assert pendentes_itau == [Decimal("924.84")]


def _com_detalhe_bb(resposta_api, valores, arquivo="TARIFAS BB 09-09 I.pdf"):
    resposta_api["banco_0001"].append({
        "arquivo": arquivo, "metodo": "ia", "aviso": None, "conta": None,
        "lancamentos": [{"data": "09/09/2026", "historico": f"Tarifa {i}", "operacao": "debito", "valor": v}
                        for i, v in enumerate(valores)],
        "conferencia": {"saldo_anterior": None, "saldo_final": None, "ok": None},
    })
    return resposta_api


def test_tarifa_agrupada_com_detalhe_que_bate(resposta_api, cadastro):
    extratos = ler_resposta_api(_com_detalhe_bb(resposta_api, [70.00, 30.38]), cadastro)
    plano = planejar(extratos, cadastro, DIA)
    individuais = [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS BB")]
    assert [t.valor for t in individuais] == [Decimal("70.00"), Decimal("30.38")]
    assert all(t.conta.chave == "bb_cc" for t in individuais)
    assert not [p for p in _pendencias(plano, "Tarifa agrupada") if p.conta.chave == "bb_cc"]


def test_tarifa_agrupada_com_detalhe_que_nao_bate(resposta_api, cadastro):
    extratos = ler_resposta_api(_com_detalhe_bb(resposta_api, [70.00, 30.31]), cadastro)
    plano = planejar(extratos, cadastro, DIA)
    assert not [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS BB")]
    assert "diferente do agrupado" in _pendencias(plano, "Tarifa agrupada")[0].motivo


def test_tarifa_agrupada_ignora_relatorio_antigo_que_sobra_na_pasta(resposta_api, cadastro):
    """BB 21/10/2026: "I" e "II" (versão da manhã) ficaram na pasta junto com "III" e "IV" (corretos, 14:32).
    Só III + IV somam o agrupado: lança esses e avisa quais foram ignorados."""
    for arquivo, valores in (("TARIFAS BB I.pdf", [14.14, 14.14]), ("TARIFAS BB II.pdf", [69.93]),
                             ("TARIFAS BB III.pdf", [70.00]), ("TARIFAS BB IV.pdf", [30.38])):
        _com_detalhe_bb(resposta_api, valores, arquivo)
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)

    individuais = [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS BB")]
    assert [t.valor for t in individuais] == [Decimal("70.00"), Decimal("30.38")]
    assert all("TARIFAS BB I.pdf, TARIFAS BB II.pdf" in t.aviso for t in individuais)
    assert not [p for p in _pendencias(plano, "Tarifa agrupada") if p.conta.chave == "bb_cc"]


def test_tarifa_agrupada_com_mais_de_um_conjunto_possivel_vira_pendencia_com_soma_por_relatorio(resposta_api, cadastro):
    # I + II e II + III somam 100,38: não dá para saber qual é o certo
    for arquivo, valores in (("TARIFAS BB I.pdf", [70.00]), ("TARIFAS BB II.pdf", [30.38]), ("TARIFAS BB III.pdf", [70.00])):
        _com_detalhe_bb(resposta_api, valores, arquivo)
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)
    assert not [t for t in plano.tarifas if t.origem_extrato.startswith("TARIFAS BB")]
    motivo = _pendencias(plano, "Tarifa agrupada")[0].motivo
    assert "diferente do agrupado" in motivo and "TARIFAS BB II.pdf: R$ 30,38" in motivo


def test_extrato_com_conferencia_falha_nao_gera_lancamentos(resposta_api, cadastro):
    resposta_api["banco_0237"][1]["conferencia"]["ok"] = False   # BRADESCO 61753-0
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)
    assert not [t for t in plano.tarifas if t.conta.chave == "bradesco_cc"]
    assert _pendencias(plano, "Conferência do extrato falhou")


def test_saldo_para_conciliacao(extratos, cadastro):
    plano = planejar(extratos, cadastro, DIA)
    saldos = {c.conta.chave: c.saldo_extrato for c in plano.conciliacoes}
    assert saldos["itau_caucao"] == Decimal("20606038.39")  # zerada no dia 10 pelo TEG de 20.606.038,39
    assert saldos["bradesco_caucao"] == Decimal("0.00")
    # Caixa: o extrato começa no dia útil seguinte; o saldo anterior é o saldo do dia
    assert "caixa_cc" in saldos
    # Safra não tem coluna de saldo (fixture da API antiga, sem saldos_informados): a C/C não concilia; a vinculada
    # concilia zerada porque os lançamentos do dia se anulam
    assert "safra_cc" not in saldos and _pendencias(plano, "não traz uma linha de saldo")
    assert saldos["safra_vinculada"] == Decimal("0")


def test_chaves_unicas_e_estaveis(extratos, cadastro):
    primeiro = planejar(extratos, cadastro, DIA)
    segundo = planejar(extratos, cadastro, DIA)
    chaves = [i.chave for i in primeiro.itens()]
    assert len(chaves) == len(set(chaves))
    assert chaves == [i.chave for i in segundo.itens()]


def test_documento():
    assert documento(DIA, 0) == "090926"
    assert documento(DIA, 3) == "0909263"


def test_chave_nao_depende_do_texto_do_historico(extratos, cadastro):
    """Ocorrência 0002 (MIT045): a leitura do PDF mudou o histórico (nome do pagador a mais; nosso número corrigido no
    boleto BAZAR) e o mesmo lançamento ganhava chave nova -> era gravado de novo."""
    from conciliacao.planejamento import _atribuir_chaves
    plano = planejar(extratos, cadastro, DIA)
    antes = [i.chave for i in plano.itens()]
    for item in plano.itens():
        item.historico = item.historico + " TEXTO DIFERENTE"
    _atribuir_chaves(plano)
    assert [i.chave for i in plano.itens()] == antes


def test_itens_iguais_continuam_com_chaves_distintas(resposta_api, cadastro):
    """Tarifas de mesmo valor na mesma conta e dia (R$ 0,89 por boleto do Itaú) são contadas uma a uma."""
    from collections import Counter
    resposta_api["banco_0341"] += json.loads((FIXTURES / "tarifas_itau_09-09.json").read_text(encoding="utf-8"))["banco_0341"]
    plano = planejar(ler_resposta_api(resposta_api, cadastro), cadastro, DIA)
    iguais = Counter((t.contas(), t.valor) for t in plano.tarifas)
    assert max(iguais.values()) > 300
    assert len({i.chave for i in plano.itens()}) == len(plano.itens())


def _safra(saldos_cc, lancamentos_vinculada=None):
    """Resposta da API no formato do Safra (sem coluna de saldo; saldos impressos como linhas)."""
    sem_conferencia = {"saldo_anterior": None, "saldo_final": None, "ok": None}
    vinculada = lancamentos_vinculada if lancamentos_vinculada is not None else [
        {"data": "09/09/2026", "historico": "LIBERACAO DE VINCULADA 6913867", "operacao": "debito", "valor": 251357.61},
        {"data": "09/09/2026", "historico": "CREDITO COBRANCA DISPONIVEL RESERVA", "operacao": "credito", "valor": 251357.61}]
    return {"banco_0422": [
        {"arquivo": "SAFRA 691386-7 10-09.pdf", "metodo": "layout Safra", "conta": "00691386-7",
         "conferencia": sem_conferencia, "saldos_informados": saldos_cc, "lancamentos": [
             {"data": "09/09/2026", "historico": "TAR LIQUIDACAO BOLETO COBRANCA", "operacao": "debito", "valor": 10.5},
             {"data": "09/09/2026", "historico": "LIBERACAO DE CONTA VINCULADA 4377241", "operacao": "credito",
              "valor": 251357.61}]},
        {"arquivo": "SAFRA 437724-1 10-09.pdf", "metodo": "layout Safra", "conta": "000000437724-1",
         "conferencia": sem_conferencia, "saldos_informados": [], "lancamentos": vinculada}]}


SALDOS_SAFRA = [{"data": "09/09/2026", "descricao": "SALDO TOTAL", "valor": 7108201.87},
                {"data": "09/09/2026", "descricao": "SALDO APLIC AUTOMATICA", "valor": 6853700.0},
                {"data": "09/09/2026", "descricao": "SALDO CONTA CORRENTE", "valor": 254501.87},
                {"data": "08/09/2026", "descricao": "SALDO CONTA CORRENTE", "valor": 3154.76}]


def test_safra_concilia_cc_pela_linha_saldo_conta_corrente_e_vinculada_zerada(cadastro):
    """Cliente, 14/10/2026: C/C pela linha "SALDO CONTA CORRENTE" do dia; vinculada sempre zerada."""
    plano = planejar(ler_resposta_api(_safra(SALDOS_SAFRA), cadastro), cadastro, DIA)
    saldos = {c.conta.chave: c.saldo_extrato for c in plano.conciliacoes}
    assert saldos == {"safra_cc": Decimal("254501.87"), "safra_vinculada": Decimal("0")}
    assert not _pendencias(plano, "sem saldo conferido")


def test_safra_cc_sem_a_linha_do_dia_ou_com_leitura_incompleta_vira_pendencia(cadastro):
    sem_a_do_dia = [s for s in SALDOS_SAFRA if s["data"] != "09/09/2026"]
    plano = planejar(ler_resposta_api(_safra(sem_a_do_dia), cadastro), cadastro, DIA)
    assert "safra_cc" not in {c.conta.chave for c in plano.conciliacoes}
    assert _pendencias(plano, "não traz uma linha de saldo")
    # saldo de 08/09 + lançamentos de 09/09 não dá o saldo informado de 09/09: algum lançamento não foi lido
    divergente = [dict(s, valor=252000.0) if s["descricao"] == "SALDO CONTA CORRENTE" and s["data"] == "09/09/2026"
                  else s for s in SALDOS_SAFRA]
    plano = planejar(ler_resposta_api(_safra(divergente), cadastro), cadastro, DIA)
    assert "safra_cc" not in {c.conta.chave for c in plano.conciliacoes}
    assert _pendencias(plano, "pode haver lançamento não lido")


def test_safra_vinculada_que_nao_zera_no_dia_vira_pendencia(cadastro):
    so_o_credito = [{"data": "09/09/2026", "historico": "CREDITO COBRANCA DISPONIVEL RESERVA", "operacao": "credito",
                     "valor": 251357.61}]
    plano = planejar(ler_resposta_api(_safra(SALDOS_SAFRA, so_o_credito), cadastro), cadastro, DIA)
    assert "safra_vinculada" not in {c.conta.chave for c in plano.conciliacoes}
    assert _pendencias(plano, "deve fechar o dia zerada")


def test_itau_cc_concilia_pelo_saldo_total_disponivel_do_dia(cadastro):
    """Cliente, 16/10/2026: Itaú C/C concilia pela linha "SALDO TOTAL DISPONÍVEL DIA" da data do movimento."""
    resposta = {"banco_0341": [{
        "arquivo": "ITAU 7907-9  15-10.pdf", "metodo": "layout Itaú", "conta": "07907-9",
        "conferencia": {"saldo_anterior": 3270810.48, "saldo_final": -688854.18, "ok": True},
        "lancamentos": [{"data": "14/10/2026", "historico": "TAR 30H INT EMPR PLUS", "operacao": "debito", "valor": 52.4}],
        "saldos_informados": [{"data": "14/10/2026", "descricao": "SALDO TOTAL DISPONÍVEL DIA", "valor": 4656035.58},
                              {"data": "14/10/2026", "descricao": "SALDO MOVIMENTAÇÃO CONTA", "valor": 1.0},
                              {"data": "15/10/2026", "descricao": "SALDO EM CONTA CORRENTE", "valor": -688854.18}]}]}
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 10, 14))
    assert {c.conta.chave: c.saldo_extrato for c in plano.conciliacoes} == {"itau_cc": Decimal("4656035.58")}


def _pix(arquivo, conta, lancamentos):
    return {"arquivo": arquivo, "metodo": "layout", "conta": conta,
            "conferencia": {"saldo_anterior": None, "saldo_final": None, "ok": None},
            "lancamentos": [{"data": "19/10/2026", "historico": h, "operacao": op, "valor": v} for h, op, v in lancamentos]}


def test_pix_entre_contas_da_aeroflex_vira_transferencia(cadastro):
    """Cliente, 20/10/2026 (movimento de 19/10): PIX de Bradesco, Santander e ABC para o Itaú C/C."""
    resposta = {
        "banco_0237": [_pix("BRADESCO 61753-0 20-10.pdf", "0061753-0",
                            [("PIX ENVIADO DES: AEROFLEX IND STRIA DE 19/10 1627421", "debito", 700000.0)])],
        "banco_0033": [_pix("SANTANDER 241129530 20-10.pdf", "24112953",
                            [("PAGFOR PIX OUTRA INST- MESMA T IT D - 000001 031019", "debito", 1000000.0)])],
        "banco_0246": [_pix("ABC 7710456-9 20-10.pdf", "7710456",
                            [("PAGAMENTO PIX", "debito", 1260000.0),
                             ("PAGAMENTO PIX", "debito", 5432.10)])],          # PIX a fornecedor: sem par
        "banco_0341": [_pix("ITAU 7907-9 20-10.pdf", "07907-9",
                            [("PIX RECEBIDO AEROFLE19/10", "credito", 1260000.0),
                             ("PIX RECEBIDO AEROFLE19/10", "credito", 700000.0),
                             ("PIX RECEBIDO AEROFLE19/10", "credito", 1000000.0)])],
    }
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 10, 19))
    transf = {(t.origem.chave, t.destino.chave, t.valor, t.historico) for t in plano.transferencias}
    assert transf == {("bradesco_cc", "itau_cc", Decimal("700000.00"), "TRANSF BRAD C/C P/ ITAU C/C"),
                      ("santander_cc", "itau_cc", Decimal("1000000.00"), "TRANSF SANT C/C P/ ITAU C/C"),
                      ("abc_cc", "itau_cc", Decimal("1260000.00"), "TRANSF ABC C/C P/ ITAU C/C")}
    assert [l.valor for l in plano.fora_do_escopo] == [Decimal("5432.10")]   # PIX comum continua fora do escopo
    assert not _pendencias(plano, "PIX")


def test_pix_da_aeroflex_sem_par_vira_pendencia(cadastro):
    resposta = {"banco_0237": [_pix("BRADESCO 61753-0 20-10.pdf", "0061753-0",
                                    [("PIX ENVIADO DES: AEROFLEX IND STRIA DE 19/10 1627421", "debito", 700000.0)])]}
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 10, 19))
    assert not plano.transferencias
    assert [p.valor for p in _pendencias(plano, "PIX entre contas da Aeroflex")] == [Decimal("700000.00")]


def test_caucao_central_do_santander_fora_da_automacao(cadastro):
    """Cliente, 21/10/2026: a 38111181-8 saiu da automação. Se o extrato dela vier na pasta, nada é lançado nem
    conciliado e não vira pendência (os créditos de cobrança ficam só como informação)."""
    extrato = _pix("SANTANDER 381111818 20-10.pdf", "381111818",
                   [("COBRANCA GARANTIA 000000", "credito", 30955.4), ("COBRANCA GARANTIA 000000", "credito", 8425.2)])
    extrato["conferencia"] = {"saldo_anterior": 2547469.75, "saldo_final": 2586850.35, "ok": True}
    plano = planejar(ler_resposta_api({"banco_0033": [extrato]}, cadastro), cadastro, date(2026, 10, 19))
    assert not plano.transferencias and len(plano.fora_do_escopo) == 2
    assert not plano.conciliacoes and not plano.pendencias


def test_ted_entre_contas_da_aeroflex_vira_transferencia_e_tarifa_de_ted_nao(cadastro):
    """Cliente, 21/10/2026 (movimento de 20/10): TED da Caixa C/C para o Itaú C/C. A tarifa do TED nunca é transferência."""
    resposta = {
        "banco_0104": [_pix("BANCO CAIXA 21-10.pdf", "0006870916",
                            [("ENVIO DE TED 07872967000102 AEROFLEX INDUSTRIA DE AEROSOL LTDA 123 11:49:29", "debito", 400000.0),
                             ("TARIFA TED GUICHE CAIXA 123 11:49:29", "debito", 25.0)])],
        "banco_0341": [_pix("ITAU 7907-9 21-10.pdf", "07907-9",
                            [("TED RECEBIDA 104.5377.AEROFLEX I", "credito", 400000.0),
                             ("TED RECEBIDA 237.1234.FORNECEDOR X", "credito", 25.0)])],
    }
    for extrato in resposta.values():
        extrato[0]["lancamentos"] = [dict(l, data="20/10/2026") for l in extrato[0]["lancamentos"]]
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 10, 20))
    assert {(t.origem.chave, t.destino.chave, t.valor, t.historico) for t in plano.transferencias} == \
        {("caixa_cc", "itau_cc", Decimal("400000.00"), "TRANSF CEF C/C P/ ITAU C/C")}
    assert [t.valor for t in plano.tarifas] == [Decimal("25.00")]
    assert not _pendencias(plano, "PIX entre contas")


def _dia(resposta, dia="05/11/2026"):
    for extratos in resposta.values():
        extratos[0]["lancamentos"] = [dict(l, data=dia) for l in extratos[0]["lancamentos"]]
    return resposta


def test_ted_do_bradesco_para_o_itau_sem_recebida_no_historico_vira_transferencia(cadastro):
    """09/09 (R$ 2.000.000) e 13/10/2026 (R$ 1.500.000): o Itaú mostra "TED 237.7450.AEROFLEX I", sem "RECEBIDA"."""
    resposta = _dia({
        "banco_0237": [_pix("BRADESCO 61753-0 14-10.pdf", "0061753-0",
                            [("TED D CC HBANK* DEST. AEROFLEX INDUSTRIA D 1596653", "debito", 1500000.0)])],
        "banco_0341": [_pix("ITAU 7907-9 14-10.pdf", "07907-9", [("TED 237.7450.AEROFLEX I", "credito", 1500000.0)])],
    })
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 11, 5))
    assert [(t.origem.chave, t.destino.chave, t.valor) for t in plano.transferencias] == [
        ("bradesco_cc", "itau_cc", Decimal("1500000.00"))]
    assert not _pendencias(plano, "entre contas") and not _pendencias(plano, "não reconhecido")


def test_transferencia_entre_contas_da_aeroflex_pelo_historico_transferencia(cadastro):
    """Cliente, 09/11/2026: a transferência entre bancos também vem como "TRANSF" / "TRANSFERÊNCIA"."""
    resposta = _dia({
        "banco_0001": [_pix("BANCO DO BRASIL 523004 06-11.pdf", "52300-4",
                            [("Transferência enviada 05/11 10:17 AEROFLEX INDUSTRIA DE AER", "debito", 50000.0)])],
        "banco_0341": [_pix("ITAU 7907-9 06-11.pdf", "07907-9", [("PIX RECEBIDO AEROFLE05/11", "credito", 50000.0)])],
        "banco_0237": [_pix("BRADESCO 61753-0 06-11.pdf", "0061753-0",
                            [("TRANSF ENVIADA AEROFLEX", "debito", 7000.0)])],
        "banco_0246": [_pix("ABC 7710456-9 06-11.pdf", "0077104569",
                            [("Transferência recebida 05/11 AEROFLEX INDUSTRIA", "credito", 7000.0)])],
    })
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 11, 5))
    assert {(t.origem.chave, t.destino.chave, t.valor) for t in plano.transferencias} == {
        ("bb_cc", "itau_cc", Decimal("50000.00")), ("bradesco_cc", "abc_cc", Decimal("7000.00"))}
    assert not _pendencias(plano, "entre contas") and not _pendencias(plano, "não reconhecido")


def test_transferencia_de_terceiro_e_pagfor_de_outra_titularidade_nao_viram_transferencia(cadastro):
    """Mesmo com um crédito da Aeroflex de valor igual: ARES é de terceiro e DIFEREN TIT é pagamento (baixa manual).
    Cliente, 09/11/2026: baixa manual não fica em pendência, só na lista informativa."""
    resposta = _dia({
        "banco_0001": [_pix("BANCO DO BRASIL 523004 06-11.pdf", "52300-4",
                            [("Transferência enviada 05/11 10:02 ARES ASSESSORIA EM COMER", "debito", 100.0),
                             ("Transferência recebida 05/11 09:27 ARES ASSESSORIA EM COMER", "credito", 200.0),
                             ("Transferência enviada 05/11 16:00 CESCONETTO ATACADO DE PA", "debito", 6.48)])],
        "banco_0033": [_pix("SANTANDER 241129530 06-11.pdf", "24112953",
                            [("PAGFOR PIX OUTRA INST- DIFEREN TIT 000000", "debito", 300.0)])],
        "banco_0341": [_pix("ITAU 7907-9 06-11.pdf", "07907-9", [("PIX RECEBIDO AEROFLE05/11", "credito", 300.0)])],
        "banco_0237": [_pix("BRADESCO 61753-0 06-11.pdf", "0061753-0",
                            [("RECEBIMENTO FORNECEDOR BOTICA COML FARMACEUTICA LTDA 3007450", "credito", 5196.73),
                             ("RECEBIMENTO FORNECEDOR GLOBAL SOLUCOES FINANCEIRAS LTDA 507450", "credito", 19705.42),
                             ("PARCELAMENTO DE DARF PARCELAMENTO DE DARF-10318 2840303", "debito", 62120.73)])],
    })
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 11, 5))
    assert not plano.itens()
    assert {b.valor for b in plano.baixa_manual} == {
        Decimal(v) for v in ("100.00", "200.00", "300.00", "5196.73", "19705.42", "62120.73")}
    # O que a cliente não confirmou como baixa manual continua avisando
    assert [p.historico for p in _pendencias(plano, "não reconhecido")] == [
        "Transferência enviada 05/11 16:00 CESCONETTO ATACADO DE PA"]
    assert not {b.historico for b in plano.baixa_manual} & {p.historico for p in plano.pendencias}
    assert "PAGFOR PIX OUTRA INST- DIFEREN TIT 000000" in {b.historico for b in plano.baixa_manual}


def test_ted_recebida_da_propria_aeroflex_com_cnpj_na_frente_vira_transferencia(cadastro):
    """Cliente, 09/11/2026: TED RECEBIDA do Santander fica sem ação, salvo se for transferência entre bancos da Aeroflex."""
    resposta = _dia({
        "banco_0237": [_pix("BRADESCO 61753-0 06-11.pdf", "0061753-0",
                            [("TED D CC HBANK* DEST. AEROFLEX INDUSTRIA D 1596653", "debito", 80000.0)])],
        "banco_0033": [_pix("SANTANDER 241129530 06-11.pdf", "24112953",
                            [("07872967000102 TED RECEBIDA 000000", "credito", 80000.0),
                             ("02777131000105 TED RECEBIDA 000000", "credito", 151151.56)])],
    })
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 11, 5))
    assert [(t.origem.chave, t.destino.chave, t.valor) for t in plano.transferencias] == [
        ("bradesco_cc", "santander_cc", Decimal("80000.00"))]
    assert [l.valor for l in plano.fora_do_escopo] == [Decimal("151151.56")]
