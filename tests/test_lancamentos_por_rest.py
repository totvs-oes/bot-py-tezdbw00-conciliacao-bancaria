"""LANCAMENTOS_POR=rest: lança pelo REST do Protheus e depois concilia pela tela (REST e Protheus simulados)."""
import json
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from conciliacao import configuracao, executor as modulo, servico
from conciliacao.executor import CONCILIADO, DIVERGENTE, ENSAIADO, LOTE_REST, Executor
from conciliacao.modelos import Rotina
from conciliacao.planejamento import planejar
from conciliacao.protheus.rest import ClienteRest, NaoEnviado, SemConfirmacao
from conciliacao.protheus.sessao import SessaoProtheus
from conciliacao.protheus.tela import ErroDeTela, MensagemProtheus
from conciliacao.registro import CONCLUIDO, ERRO, INCERTO, PLANEJADO, Registro
from conciliacao.relatorio import gerar_markdown
from conciliacao.servico import Desfecho, Modo, Pedido
from tests.conftest import DIA

URL = "http://rest.exemplo.test:4170/rest/movimento-bancario"


def _cliente(responder):
    return ClienteRest(URL, "usuario", "segredo", httpx.MockTransport(responder))


def _aceitar(pedido):
    return httpx.Response(200, json={"lancamentos": [
        {"chave": l["chave"], "status": "sucesso", "mensagem": "ok"} for l in json.loads(pedido.content)["lancamentos"]]})


@pytest.fixture
def cenario(monkeypatch, tmp_path, extratos, cadastro):
    """executar(roteiro): cada item é o que o REST faz naquela chamada (função ou exceção); depois dele, aceita tudo."""
    plano = planejar(extratos, cadastro, DIA)
    c = SimpleNamespace(plano=plano, registro=Registro(":memory:"), enviados=[], eventos=[], esperas=[],
                        diferencas={}, pasta=tmp_path)
    tela = SimpleNamespace(page=SimpleNamespace(set_default_timeout=lambda _: None))

    def abrir(*_a, **_k):
        c.eventos.append("tela")
        return nullcontext(SimpleNamespace(tela=tela))

    def conciliar(_sessao, conciliacao, ensaio=False):
        c.eventos.append(conciliacao.conta.chave)
        diferenca = c.diferencas.get(conciliacao.conta.chave, Decimal("0"))
        return not diferenca and not ensaio, conciliacao.saldo_extrato + diferenca, None
    monkeypatch.setattr(modulo, "SessaoProtheus", abrir)
    monkeypatch.setattr(modulo.conciliador, "conciliar", conciliar)
    monkeypatch.setattr(modulo, "_funcao", lambda item: lambda *_a, **_k: c.eventos.append("lancou_pela_tela"))
    monkeypatch.setattr(modulo.time, "sleep", c.esperas.append)

    def executar(*roteiro, por_rest=True, ensaio=False, **opcoes):
        roteiro = list(roteiro)

        def responder(pedido):
            c.eventos.append("rest")
            c.enviados.append([l["chave"] for l in json.loads(pedido.content)["lancamentos"]])
            acao = roteiro.pop(0) if roteiro else _aceitar
            if isinstance(acao, Exception):
                raise acao
            return acao(pedido)
        return Executor(plano, cadastro, SimpleNamespace(protheus_cdp_url=None), c.registro, tmp_path,
                        opcoes.pop("rotinas", set(Rotina)), ensaio=ensaio, por_rest=por_rest,
                        cliente_rest=None if ensaio else _cliente(responder), **opcoes).executar()
    c.executar = executar
    c.status = lambda: [c.registro.status(i.chave) for i in plano.itens()]
    return c


def test_envia_tudo_em_lotes_e_so_depois_concilia(cenario):
    resultado = cenario.executar()
    chaves = [i.chave for i in cenario.plano.itens()]
    assert [c for lote in cenario.enviados for c in lote] == chaves
    assert max(map(len, cenario.enviados)) == LOTE_REST < len(chaves)
    assert "lancou_pela_tela" not in cenario.eventos
    n = len(cenario.enviados)
    assert cenario.eventos[:n + 1] == ["rest"] * n + ["tela"]
    assert set(cenario.status()) == {CONCLUIDO}
    assert {s for s, _ in resultado.conciliacoes.values()} == {CONCILIADO} and not resultado.erro_geral
    assert "REST (rest.exemplo.test)" in gerar_markdown(cenario.plano, resultado, simulado=False)


def test_reprocessar_o_dia_ou_voltar_para_as_telas_nao_lanca_de_novo(cenario):
    cenario.executar()
    n = len(cenario.enviados)
    cenario.executar()
    cenario.executar(por_rest=False)
    assert len(cenario.enviados) == n and "lancou_pela_tela" not in cenario.eventos


def test_recusado_fica_erro_conta_nao_concilia_e_a_proxima_execucao_reenvia(cenario):
    item = cenario.plano.itens()[0]

    def recusar_o_primeiro(pedido):
        corpo = _aceitar(pedido).json()
        corpo["lancamentos"][0] |= {"status": "erro", "mensagem": "Calendário  Contábil Bloqueado. Tabela SE5 E5_X :="}
        return httpx.Response(200, json=corpo)
    resultado = cenario.executar(recusar_o_primeiro)
    assert cenario.registro.status(item.chave) == ERRO and cenario.esperas == []
    assert resultado.detalhes_itens[item.chave] == "Protheus recusou: Calendário Contábil Bloqueado."
    contas = set(item.contas().split(">")) & set(resultado.conciliacoes)
    assert contas and {resultado.conciliacoes[c][0] for c in contas} == {"não executada"}
    cenario.enviados.clear()
    cenario.executar()
    assert cenario.enviados == [[item.chave]]


def _recusar(indice, mensagem):
    def responder(pedido):
        corpo = _aceitar(pedido).json()
        corpo["lancamentos"][indice] |= {"status": "erro", "mensagem": mensagem}
        return httpx.Response(200, json=corpo)
    return responder


BLOQUEADA = "FINA100 rejeitou o lancamento: AJUDA:CCBLOCKED Conta corrente bloqueada para novas movimentações"


def test_conta_bloqueada_no_rest_e_lancada_pela_tela_antes_de_conciliar(cenario):
    """Produção, 22/12/2026: resgate do Santander recusado pelo REST e aceito pela tela."""
    item = cenario.plano.itens()[1]
    resultado = cenario.executar(_recusar(1, BLOQUEADA))
    assert cenario.eventos.count("lancou_pela_tela") == 1
    assert cenario.eventos[cenario.eventos.index("tela") + 1] == "lancou_pela_tela"
    assert set(cenario.status()) == {CONCLUIDO} and "pela tela" in resultado.detalhes_itens[item.chave]
    assert {s for s, _ in resultado.conciliacoes.values()} == {CONCILIADO}
    n = len(cenario.enviados)
    cenario.executar()   # rodar de novo não lança outra vez, nem pelo REST nem pela tela
    assert len(cenario.enviados) == n and cenario.eventos.count("lancou_pela_tela") == 1


def test_conta_bloqueada_vai_para_a_tela_mesmo_sem_a_rotina_de_conciliacao(cenario):
    cenario.executar(_recusar(0, BLOQUEADA), rotinas={Rotina.TRANSFERENCIA})
    assert cenario.eventos.count("lancou_pela_tela") == 1
    assert {cenario.registro.status(i.chave) for i in cenario.plano.transferencias} == {CONCLUIDO}


def test_tela_tambem_recusa_fica_erro_e_as_outras_contas_conciliam(cenario, monkeypatch):
    def recusar(*_a, **_k):
        raise MensagemProtheus("Conta corrente bloqueada")
    monkeypatch.setattr(modulo, "_funcao", lambda _item: recusar)
    monkeypatch.setattr(modulo.movimento_bancario, "descartar_formulario", lambda *_: True)
    item = cenario.plano.itens()[0]
    resultado = cenario.executar(_recusar(0, BLOQUEADA))
    assert cenario.registro.status(item.chave) == ERRO and not resultado.erro_geral
    assert CONCILIADO in {s for s, _ in resultado.conciliacoes.values()}


def test_outra_recusa_do_rest_nunca_vai_para_a_tela(cenario):
    """Ex.: o REST passar a recusar lançamento já existente; pela tela, duplicaria."""
    cenario.executar(_recusar(0, "Lançamento já existente"))
    assert "lancou_pela_tela" not in cenario.eventos and cenario.status()[0] == ERRO


def test_sem_resposta_o_lote_fica_incerto_e_nunca_e_reenviado(cenario):
    cenario.executar(httpx.ReadTimeout("demorou"))
    perdido = cenario.enviados[0]
    assert {cenario.registro.status(c) for c in perdido} == {INCERTO}
    assert cenario.status().count(CONCLUIDO) == len(cenario.status()) - len(perdido)
    cenario.executar()
    assert all(not set(perdido) & set(lote) for lote in cenario.enviados[1:])
    assert cenario.esperas == [modulo.ESPERA_RETENTATIVA]


def test_chave_sem_resposta_ou_com_status_desconhecido_fica_incerta(cenario):
    def responder(pedido):
        itens = _aceitar(pedido).json()["lancamentos"]
        return httpx.Response(200, json={"lancamentos": [{**itens[0], "status": "ignorado"}, *itens[2:]]})
    cenario.executar(responder)
    assert cenario.status()[:3] == [INCERTO, INCERTO, CONCLUIDO]


def test_fora_do_ar_reenvia_o_mesmo_lote_depois_da_espera(cenario):
    resultado = cenario.executar(httpx.ConnectError("sem rota"))
    assert cenario.enviados[0] == cenario.enviados[1] and cenario.esperas == [modulo.ESPERA_RETENTATIVA]
    assert set(cenario.status()) == {CONCLUIDO} and not resultado.erro_geral


def test_duas_falhas_seguidas_param_antes_da_conciliacao(cenario):
    resultado = cenario.executar(_aceitar, httpx.ConnectError("x"), httpx.ConnectError("x"))
    assert "REST" in resultado.erro_geral and "tela" not in cenario.eventos and resultado.conciliacoes == {}
    assert cenario.status().count(CONCLUIDO) == LOTE_REST and INCERTO not in cenario.status()


def test_robo_interrompido_no_meio_do_envio_nao_reenvia(cenario):
    with pytest.raises(KeyboardInterrupt):
        cenario.executar(lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
    cenario.executar()
    assert cenario.status()[:LOTE_REST] == [INCERTO] * LOTE_REST
    assert not set(cenario.enviados[0]) & {c for lote in cenario.enviados[1:] for c in lote}


def test_rotinas_e_limite(cenario):
    cenario.executar(rotinas={Rotina.TARIFA}, limite=3)
    assert [len(l) for l in cenario.enviados] == [3] and "tela" not in cenario.eventos
    tarifas = {i.chave for i in cenario.plano.tarifas}
    assert set(cenario.enviados[0]) <= tarifas and cenario.status().count(PLANEJADO) == len(cenario.status()) - 3


def test_saldo_diferente_nao_concilia(cenario):
    conta = cenario.plano.conciliacoes[0].conta.chave
    cenario.diferencas[conta] = Decimal("0.01")
    assert cenario.executar().conciliacoes[conta][0] == DIVERGENTE


def test_ensaio_nao_chama_o_rest_nem_altera_o_controle(cenario):
    resultado = cenario.executar(ensaio=True)
    assert cenario.enviados == [] and cenario.registro.itens_do_dia(DIA) == []
    assert set(resultado.status_itens.values()) == {ENSAIADO}
    assert {s for s, _ in resultado.conciliacoes.values()} == {"pronta para conciliar"}
    arquivo = json.loads((cenario.pasta / "rest_ensaio.json").read_text(encoding="utf-8"))
    assert len(arquivo["lancamentos"]) == len(cenario.plano.itens())


def test_formato_do_pedido(cenario):
    cenario.executar(ensaio=True)
    pedido = json.loads((cenario.pasta / "rest_ensaio.json").read_text(encoding="utf-8"))
    assert pedido["data_movimento"] == "2026-09-09"
    por_rotina = {l["rotina"]: l for l in pedido["lancamentos"]}
    assert {r: l["opcao"] for r, l in por_rotina.items()} == {"transferencia": 7, "tarifa": 3, "rendimento": 4}
    assert {"origem", "destino", "tipo_mov", "beneficiario"} <= set(por_rotina["transferencia"])
    assert {"banco", "agencia", "conta", "numerario"} <= set(por_rotina["tarifa"])
    assert all(l["documento"].startswith("090926") and l["filial"] and isinstance(l["valor"], str)
               for l in pedido["lancamentos"])


# --- cliente -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("codigo, erro", [(401, NaoEnviado), (404, NaoEnviado), (500, SemConfirmacao), (200, SemConfirmacao)])
def test_falha_http_separa_o_que_pode_ter_gravado(codigo, erro):
    with pytest.raises(erro) as info:
        _cliente(lambda _: httpx.Response(codigo, text="<html>")).incluir({})
    assert "segredo" not in str(info.value)


def test_cliente_recusa_configuracao_incompleta():
    with pytest.raises(ValueError, match="PROTHEUS_REST_SENHA"):
        ClienteRest(URL, "u", "")
    with pytest.raises(ValueError, match="http"):
        ClienteRest("rest.exemplo.test/rest", "u", "s")


def test_sem_configuracao_do_rest_o_dia_nao_roda_e_avisa(monkeypatch, tmp_path, cadastro, extratos):
    avisos = []
    monkeypatch.setattr(servico, "pedido_retroativo", lambda *_: None)
    monkeypatch.setattr(servico, "montar_plano", lambda *_: (planejar(extratos, cadastro, DIA), tmp_path))
    monkeypatch.setattr(servico, "avisar_falha", lambda *a: avisos.append(a))
    ambiente = SimpleNamespace(lancamentos_por_rest=True, pasta_saida=tmp_path, protheus_rest_url="",
                               protheus_rest_usuario="", protheus_rest_senha="")
    resultado = servico.executar_dia(Pedido(data_movimento=DIA, modo=Modo.EXECUTAR), ambiente, cadastro)
    assert resultado.desfecho == Desfecho.ERRO_EXECUCAO and "PROTHEUS_REST_URL" in resultado.erro and avisos


# --- configuração --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("valor, esperado", [("", "robo"), ("robo", "robo"), (" REST ", "rest")])
def test_configuracao(monkeypatch, valor, esperado):
    monkeypatch.setattr(configuracao.credenciais, "obter",
                        lambda nome, padrao="": valor if nome == "LANCAMENTOS_POR" else padrao)
    assert configuracao.carregar_ambiente().lancamentos_por == esperado


def test_configuracao_invalida(monkeypatch):
    monkeypatch.setattr(configuracao.credenciais, "obter",
                        lambda nome, padrao="": "api" if nome == "LANCAMENTOS_POR" else padrao)
    with pytest.raises(ValueError, match="LANCAMENTOS_POR"):
        configuracao.carregar_ambiente()


def test_data_base_recusada_mostra_a_mensagem_do_protheus(monkeypatch):
    monkeypatch.setattr("conciliacao.protheus.sessao.ESPERA_DATA_BASE_S", 0)
    sessao = SessaoProtheus.__new__(SessaoProtheus)
    sessao.data_base = DIA
    nada = lambda *_a, **_k: None
    sessao.tela = SimpleNamespace(
        botao=lambda *_a, **_k: SimpleNamespace(inner_text=lambda: "16/12/2026", click=nada), campo=nada,
        preencher_data=nada, confirmar=nada, page=SimpleNamespace(wait_for_timeout=nada), diagnostico=lambda _: "x.json",
        texto_do_aviso=lambda: "O usuário não pode retroceder mais do que 5 dias.")
    with pytest.raises(ErroDeTela, match="retroceder mais do que 5 dias"):
        sessao.definir_data_base()
