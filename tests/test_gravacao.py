"""Confirmação da gravação no Protheus (movimento_bancario._gravar), com uma tela falsa e um relógio falso.

Regras: espera até TIMEOUT_GRAVACAO; só conta como gravado com prova (tela contábil, ou formulário em branco depois de
ESPERA_POS_GRAVAR); só clica de novo com prova de que o clique não chegou ao servidor; na dúvida, erro ("incerto")."""
import pytest

from conciliacao.protheus import movimento_bancario
from conciliacao.protheus.tela import ErroDeTela

HISTORICO = "TRANSF BB C/C P/ ITAU C/C"


class Relogio:
    def __init__(self):
        self.agora = 0.0

    def monotonic(self):
        return self.agora


class _Contabil:
    """Diálogo "Lancamentos Contabeis" (aparece quando o cenário manda)."""

    def __init__(self, tela):
        self.tela = tela
        self.first = self

    def count(self):
        return 1 if self.tela.cenario(self.tela).get("contabil") else 0

    def is_visible(self):
        return True

    def get_by_role(self, *_a, **_k):
        return self

    def click(self):
        self.tela.salvou_contabil = True


class _Pagina:
    def __init__(self, tela, relogio):
        self.tela, self.relogio = tela, relogio

    def wait_for_timeout(self, ms):
        self.relogio.agora += ms / 1000
        self.tela.quadros += self.tela.cenario(self.tela).get("quadros_por_segundo", 0)

    def locator(self, _seletor):
        return _Contabil(self.tela)


class TelaFalsa:
    def __init__(self, relogio, cenario, websocket=True):
        """cenario(tela) -> {"valor": Histórico lido, "contabil": bool, "quadros_por_segundo": int}; tela.cliques e
        relogio.agora dizem em que momento estamos."""
        self.relogio, self.cenario = relogio, cenario
        self.cliques, self.diagnosticos, self.salvou_contabil = 0, [], False
        self.quadros = 0
        self.websocket = websocket
        self.inicio_do_clique = 0.0
        self.page = _Pagina(self, relogio)

    def botao(self, _nome, _descricao):
        tela = self

        class _Botao:
            def click(self):
                tela.cliques += 1
                tela.inicio_do_clique = tela.relogio.agora
                if tela.cenario(tela).get("clique_chega_ao_servidor", True):
                    tela.quadros += 1
        return _Botao()

    def quadros_enviados(self):
        return self.quadros if self.websocket else None

    def verificar_mensagem(self):
        pass

    def print(self, _nome):
        pass

    def valor_do_campo(self, _rotulo):
        return self.cenario(self).get("valor", HISTORICO)

    def diagnostico(self, nome):
        self.diagnosticos.append(nome)
        return f"{nome}.json"

    def desde_o_clique(self):
        return self.relogio.agora - self.inicio_do_clique


@pytest.fixture
def relogio(monkeypatch):
    relogio = Relogio()
    monkeypatch.setattr(movimento_bancario, "time", relogio)
    monkeypatch.setattr(movimento_bancario, "_esperar_sumir", lambda *_: None)
    return relogio


@pytest.fixture
def fechados(monkeypatch):
    fechados = []
    monkeypatch.setattr(movimento_bancario, "_fechar_em_branco", lambda _t, _r, cancelar: fechados.append(cancelar))
    monkeypatch.setattr(movimento_bancario, "_cancelar_formulario_em_branco",
                        lambda _t, _r, cancelar: fechados.append(f"depois da contábil: {cancelar}"))
    return fechados


def _gravar(tela):
    movimento_bancario._gravar(tela, "Ok", "Histórico", HISTORICO, "Cancelar")


def test_protheus_lento_que_grava_depois_de_60s_nao_leva_segundo_clique(relogio, fechados):
    """O caso do pedido: formulário preenchido por mais de 8 s com o servidor processando. Antes: clicava de novo."""
    def cenario(tela):
        if tela.desde_o_clique() >= 60:
            return {"contabil": True, "quadros_por_segundo": 1}
        return {"valor": HISTORICO, "quadros_por_segundo": 1}   # servidor trabalhando: há tráfego
    tela = TelaFalsa(relogio, cenario)
    _gravar(tela)
    assert tela.cliques == 1 and tela.salvou_contabil and fechados == ["depois da contábil: Cancelar"]


def test_protheus_lento_sem_confirmacao_vira_incerto_sem_segundo_clique(relogio, fechados):
    tela = TelaFalsa(relogio, lambda _t: {"valor": HISTORICO, "quadros_por_segundo": 1})
    with pytest.raises(ErroDeTela, match="Gravação não confirmada em 90s"):
        _gravar(tela)
    assert tela.cliques == 1 and relogio.agora >= 90 and tela.diagnosticos == ["gravacao_nao_confirmada"]


def test_clique_que_nao_chegou_ao_servidor_e_repetido(relogio, fechados):
    """Prova de clique ignorado: formulário intacto e nenhum quadro enviado desde o clique (30/10/2026)."""
    def cenario(tela):
        if tela.cliques == 1:
            return {"valor": HISTORICO, "clique_chega_ao_servidor": False}
        return {"contabil": tela.desde_o_clique() >= 10}
    tela = TelaFalsa(relogio, cenario)
    _gravar(tela)
    assert tela.cliques == 2 and tela.salvou_contabil


def test_sem_websocket_observado_nunca_clica_de_novo(relogio, fechados):
    """Aba já logada via CDP: sem como provar que o clique foi ignorado -> espera e, sem confirmação, incerto."""
    tela = TelaFalsa(relogio, lambda _t: {"valor": HISTORICO, "clique_chega_ao_servidor": False}, websocket=False)
    with pytest.raises(ErroDeTela, match="não confirmada"):
        _gravar(tela)
    assert tela.cliques == 1


def test_tres_cliques_ignorados_param(relogio, fechados):
    tela = TelaFalsa(relogio, lambda _t: {"valor": HISTORICO, "clique_chega_ao_servidor": False})
    with pytest.raises(ErroDeTela, match="3 vezes sem chegar ao servidor"):
        _gravar(tela)
    assert tela.cliques == 3 and tela.diagnosticos == ["gravar_sem_efeito"]


def test_historico_ilegivel_o_tempo_todo_nao_conta_como_gravado(relogio, fechados):
    """06/11/2026: Histórico ilegível (None) o tempo todo; o robô dava "concluido" e os R$ 900.000,00 não gravaram."""
    tela = TelaFalsa(relogio, lambda _t: {"valor": None})
    with pytest.raises(ErroDeTela, match="Gravação não confirmada"):
        _gravar(tela)
    assert tela.cliques == 1 and tela.diagnosticos == ["gravacao_nao_confirmada"]


def test_formulario_reaberto_em_branco_depois_de_45s_confirma_a_gravacao(relogio, fechados):
    tela = TelaFalsa(relogio, lambda tela: {"valor": "" if tela.desde_o_clique() >= 30 else HISTORICO,
                                            "quadros_por_segundo": 1})
    _gravar(tela)
    assert fechados == ["Cancelar"] and tela.cliques == 1 and 45 <= relogio.agora < 47


def test_usa_o_timeout_de_gravacao_da_tela(relogio, fechados, monkeypatch):
    monkeypatch.setattr(movimento_bancario, "TIMEOUT_GRAVACAO", 120_000)
    tela = TelaFalsa(relogio, lambda _t: {"valor": HISTORICO, "quadros_por_segundo": 1})
    with pytest.raises(ErroDeTela, match="em 120s"):
        _gravar(tela)
    assert 120 <= relogio.agora < 122


def test_tela_conta_os_quadros_enviados_pelo_websocket(tmp_path):
    """A prova de clique ignorado depende da contagem: websockets abertos depois da Tela (login feito por ela)."""
    from conciliacao.protheus.tela import Tela

    class Pagina:
        def __init__(self):
            self.eventos = {}

        def set_default_timeout(self, _):
            pass

        def on(self, evento, funcao):
            self.eventos[evento] = funcao

    class WebSocket:
        def __init__(self):
            self.eventos = {}

        def on(self, evento, funcao):
            self.eventos[evento] = funcao

    pagina = Pagina()
    tela = Tela(pagina, tmp_path)
    assert tela.quadros_enviados() is None                 # nenhum websocket ainda: sem prova possível
    primeiro, segundo = WebSocket(), WebSocket()
    pagina.eventos["websocket"](primeiro)
    assert tela.quadros_enviados() == 0
    primeiro.eventos["framesent"]("a")
    pagina.eventos["websocket"](segundo)
    segundo.eventos["framesent"]("b")
    assert tela.quadros_enviados() == 2
