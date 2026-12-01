from types import SimpleNamespace

import pytest

from conciliacao import executor as modulo
from conciliacao.executor import MAX_SESSOES, Executor
from conciliacao.modelos import Rotina
from conciliacao.planejamento import planejar
from conciliacao.protheus.tela import ErroDeTela
from conciliacao.registro import CONCLUIDO, ERRO, INCERTO, Registro
from tests.conftest import DIA


class _Pagina:
    def set_default_timeout(self, _):
        pass


class _Sessao:
    abertas = 0

    def __init__(self, *_a, **_k):
        tela = SimpleNamespace(page=_Pagina(), print=lambda _nome: None, caiu="")
        tela.conexao_caiu = lambda: tela.caiu   # texto do ERR0032 quando a conexão caiu nesta sessão
        self.tela = tela

    def __enter__(self):
        _Sessao.abertas += 1
        return self

    def __exit__(self, *_):
        return False


@pytest.fixture
def cenario(monkeypatch, tmp_path, extratos, cadastro):
    """roteiro: o que acontece em cada chamada de lançamento, na ordem ("ok", "antes" = falha antes de gravar com a
    tela travada, "depois" = gravação não confirmada, "queda" / "queda_gravando" = conexão com o Protheus caiu (ERR0032)
    antes / depois do clique em gravar). Depois do roteiro, tudo "ok"."""
    _Sessao.abertas = 0
    esperas = []
    monkeypatch.setattr(modulo, "SessaoProtheus", _Sessao)
    monkeypatch.setattr(modulo.time, "sleep", esperas.append)

    descartes = []

    def descartar_travado(tela, _historico=None):   # o Cancelar não fecha o formulário
        descartes.append(tela)
        raise ErroDeTela("Formulário em branco não fechou com 'Cancelar'")
    monkeypatch.setattr(modulo.movimento_bancario, "descartar_formulario", descartar_travado)

    def preparar(roteiro, ensaio=False):
        chamadas = []

        def lancar(_sessao, item, _constantes, antes_de_salvar, ensaio=False):
            acao = roteiro[len(chamadas)] if len(chamadas) < len(roteiro) else "ok"
            chamadas.append((item.chave, acao))
            if acao == "antes":
                raise ErroDeTela("Campo 'Agencia' não recebeu o foco")
            if acao == "depois":
                antes_de_salvar()
                raise ErroDeTela("Gravação não confirmada em 90s")
            if acao.startswith("queda"):
                if acao == "queda_gravando":
                    antes_de_salvar()
                _sessao.tela.caiu = "ERR0032: Conexão entre TOTVS Webapp e TOTVS Application Server interrompida"
                raise TimeoutError("Locator.click: Timeout 30000ms exceeded.")
        monkeypatch.setattr(modulo, "_funcao", lambda _item: lancar)

        plano = planejar(extratos, cadastro, DIA)
        registro = Registro(":memory:")
        executor = Executor(plano, cadastro, SimpleNamespace(protheus_cdp_url=None), registro, pasta_saida=tmp_path,
                            rotinas={Rotina.TRANSFERENCIA, Rotina.TARIFA, Rotina.RENDIMENTO}, ensaio=ensaio)
        executor.descartes = descartes
        return executor, registro, chamadas, esperas
    return preparar


def _status(registro, executor):
    return [registro.status(i.chave) for i in executor.plano.itens()]


def test_falhas_com_lancamentos_entre_elas_nao_param_o_dia(cenario):
    """O caso de produção: falha depois de gravar (1ª sessão), tela travada 20 itens depois (2ª): a 3ª sessão segue."""
    executor, registro, chamadas, esperas = cenario(["ok", "depois"] + ["ok"] * 20 + ["antes"])
    resultado = executor.executar()
    assert resultado.erro_geral is None
    assert _Sessao.abertas == 3 and esperas == [modulo.ESPERA_RETENTATIVA] * 2
    status = _status(registro, executor)
    assert status.count(INCERTO) == 1                  # a gravação não confirmada nunca é refeita
    assert status.count(ERRO) == 0 and status.count(CONCLUIDO) == len(status) - 1
    travado = chamadas[22][0]                          # o item da tela travada é refeito na sessão seguinte
    assert [c for c, _ in chamadas].count(travado) == 2


def test_duas_falhas_seguidas_sem_progresso_param_e_avisam(cenario):
    """Spec: falha técnica -> nova tentativa em 5 min -> se falhar de novo, interrompe e notifica a TI."""
    executor, registro, _chamadas, esperas = cenario(["antes", "antes"])
    resultado = executor.executar()
    assert _Sessao.abertas == 2 and esperas == [modulo.ESPERA_RETENTATIVA]
    assert resultado.erro_geral.startswith("Falha técnica após 2 tentativa(s)")
    assert _status(registro, executor).count(ERRO) == 1


def test_progresso_seguido_de_falha_sem_progresso_tambem_para(cenario):
    executor, _registro, _chamadas, _esperas = cenario(["ok", "antes", "antes"])
    resultado = executor.executar()
    assert _Sessao.abertas == 2 and "após 2 tentativa(s)" in resultado.erro_geral


def test_teto_de_sessoes_por_execucao(cenario):
    """Cada sessão lança um item e trava: progresso sempre, mas no máximo MAX_SESSOES logins."""
    executor, _registro, _chamadas, esperas = cenario(["ok", "antes"] * (MAX_SESSOES + 2))
    resultado = executor.executar()
    assert _Sessao.abertas == MAX_SESSOES and len(esperas) == MAX_SESSOES - 1
    assert f"após {MAX_SESSOES} tentativa(s)" in resultado.erro_geral


def test_ensaio_continua_sem_nova_tentativa(cenario):
    executor, _registro, _chamadas, esperas = cenario(["ok", "antes"], ensaio=True)
    resultado = executor.executar()
    assert _Sessao.abertas == 1 and esperas == [] and resultado.erro_geral


def test_queda_de_conexao_nao_insiste_na_sessao_morta_e_continua_em_outra(cenario):
    """Ensaio de 01/12/2026: "Falha na comunicação... Reconectando" e ERR0032; antes, o robô tentava o Cancelar por
    30 s numa sessão que não respondia mais. Agora: sem descartar, item de volta para a fila, nova sessão."""
    executor, registro, chamadas, esperas = cenario(["ok", "queda"])
    resultado = executor.executar()
    assert resultado.erro_geral is None and _Sessao.abertas == 2 and esperas == [modulo.ESPERA_RETENTATIVA]
    assert executor.descartes == []                    # nenhuma tentativa de Cancelar na sessão morta
    assert [c for c, _ in chamadas].count(chamadas[1][0]) == 2
    assert set(_status(registro, executor)) == {CONCLUIDO}


def test_queda_de_conexao_depois_de_gravar_fica_incerta(cenario):
    executor, registro, _chamadas, _esperas = cenario(["queda_gravando"])
    resultado = executor.executar()
    assert resultado.erro_geral is None
    assert _status(registro, executor).count(INCERTO) == 1


def test_queda_de_conexao_explica_a_causa_no_aviso(cenario):
    executor, _registro, _chamadas, _esperas = cenario(["queda", "queda"])
    resultado = executor.executar()
    assert "Conexão com o Protheus caiu (ERR0032" in resultado.erro_geral
    assert "TimeoutError" not in resultado.erro_geral
