"""Tela.esperar_servidor: depois do Tab, espera a resposta do Protheus à validação do campo (websocket), não um tempo
fixo. Produção, 01/12/2026: com o WebApp lento, a validação do campo anterior voltava depois que o robô já tinha
digitado o seguinte (valor sumia, foco preso). Página e relógio falsos."""
import pytest

from conciliacao.protheus import tela as modulo
from conciliacao.protheus.tela import Tela


class Relogio:
    def __init__(self):
        self.agora = 100.0

    def monotonic(self):
        return self.agora


class WebSocket:
    def __init__(self):
        self.eventos = {}

    def on(self, evento, funcao):
        self.eventos[evento] = funcao


class Pagina:
    def __init__(self, relogio, roteiro):
        """roteiro: {segundo_relativo: "enviado" | "recebido"}, contado a partir da criação da página."""
        self.relogio, self.inicio, self.roteiro = relogio, relogio.agora, dict(roteiro)
        self.eventos, self.ws = {}, WebSocket()

    def set_default_timeout(self, _):
        pass

    def on(self, evento, funcao):
        self.eventos[evento] = funcao

    def wait_for_timeout(self, ms):
        fim = self.relogio.agora + ms / 1000
        for instante in sorted(self.roteiro):
            if self.inicio + instante <= fim:
                self.relogio.agora = max(self.relogio.agora, self.inicio + instante)
                tipo = self.roteiro.pop(instante)
                self.ws.eventos["framesent" if tipo == "enviado" else "framereceived"]("q")
        self.relogio.agora = fim


@pytest.fixture
def relogio(monkeypatch):
    relogio = Relogio()
    monkeypatch.setattr(modulo, "time", relogio)
    return relogio


def _tela(relogio, tmp_path, roteiro, websocket=True):
    pagina = Pagina(relogio, roteiro)
    tela = Tela(pagina, tmp_path)
    if websocket:
        pagina.eventos["websocket"](pagina.ws)
    return tela, pagina


def test_espera_a_resposta_lenta_da_validacao(relogio, tmp_path):
    """Tab às 0,0 s (pedido enviado), resposta só aos 6 s: antes, o robô seguia em 0,5 s."""
    tela, pagina = _tela(relogio, tmp_path, {0.0: "enviado", 6.0: "recebido"})
    tela.esperar_servidor()
    assert 6.3 <= relogio.agora - pagina.inicio < 6.6   # resposta + 300 ms de silêncio


def test_resposta_rapida_custa_so_a_espera_minima(relogio, tmp_path):
    tela, pagina = _tela(relogio, tmp_path, {0.0: "enviado", 0.1: "recebido"})
    tela.esperar_servidor()
    assert relogio.agora - pagina.inicio <= 0.6


def test_resposta_em_varios_quadros_espera_o_trafego_parar(relogio, tmp_path):
    tela, pagina = _tela(relogio, tmp_path, {0.0: "enviado", 0.4: "recebido", 0.6: "recebido", 0.9: "recebido"})
    tela.esperar_servidor()
    assert 1.2 <= relogio.agora - pagina.inicio < 1.4


def test_servidor_que_nao_responde_tem_limite(relogio, tmp_path):
    tela, pagina = _tela(relogio, tmp_path, {0.0: "enviado"})
    tela.esperar_servidor()
    limite = modulo.ESPERA_VALIDACAO / 1000 + modulo.ESPERA_RESPOSTA_MAX / 1000
    assert limite <= relogio.agora - pagina.inicio < limite + 0.2


def test_sem_websocket_observado_so_a_espera_fixa(relogio, tmp_path):
    tela, pagina = _tela(relogio, tmp_path, {}, websocket=False)
    tela.esperar_servidor()
    assert relogio.agora - pagina.inicio == pytest.approx(modulo.ESPERA_VALIDACAO / 1000)


def test_confirmacao_do_navegador_depois_da_resposta_nao_faz_esperar(relogio, tmp_path):
    tela, pagina = _tela(relogio, tmp_path, {0.0: "enviado", 0.2: "recebido", 0.25: "enviado"})
    tela.esperar_servidor(pagina.inicio)
    assert relogio.agora - pagina.inicio <= 0.7


def test_trafego_continuo_depois_da_resposta_tem_limite_curto(relogio, tmp_path):
    roteiro = {0.0: "enviado"}
    roteiro.update({round(0.2 * i, 1): "recebido" for i in range(1, 100)})
    tela, pagina = _tela(relogio, tmp_path, roteiro)
    tela.esperar_servidor(pagina.inicio)
    assert relogio.agora - pagina.inicio < modulo.ESPERA_VALIDACAO / 1000 + modulo.ESPERA_QUIETO_MAX / 1000 + 0.2
