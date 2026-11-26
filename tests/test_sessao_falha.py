"""Login que falha (VPN/Protheus fora) fecha navegador e Playwright: a nova tentativa do executor, 5 min depois, falhava
sempre com "Sync API inside the asyncio loop" e o e-mail à TI trazia isso em vez da causa. Sem navegador de verdade."""
from datetime import date

import pytest
from playwright.sync_api import Error as PlaywrightError

from conciliacao.configuracao import carregar_ambiente
from conciliacao.protheus import sessao as modulo
from conciliacao.protheus.sessao import ProtheusInacessivel, SessaoProtheus


class Pagina:
    def __init__(self, erro_no_goto):
        self.erro_no_goto = erro_no_goto

    def set_default_timeout(self, _):
        pass

    def on(self, *_):
        pass

    def goto(self, *_a, **_k):
        raise self.erro_no_goto


class Navegador:
    def __init__(self, registro, erro_no_goto, erro_ao_fechar=None):
        self.registro, self.erro_no_goto, self.erro_ao_fechar = registro, erro_no_goto, erro_ao_fechar

    def new_context(self, **_):
        return self

    def new_page(self):
        return Pagina(self.erro_no_goto)

    def close(self):
        self.registro.append("navegador fechado")
        if self.erro_ao_fechar:
            raise self.erro_ao_fechar


class Playwright:
    def __init__(self, registro, navegador):
        self.registro, self.chromium = registro, self
        self.navegador = navegador

    def launch(self, **_):
        return self.navegador

    def stop(self):
        self.registro.append("playwright parado")


@pytest.fixture
def ambiente():
    amb = carregar_ambiente()
    amb.protheus_url, amb.protheus_usuario, amb.protheus_senha = "https://erp.exemplo:8800/webapp/", "u", "s"
    return amb


def _instalar(monkeypatch, erro_no_goto, erro_ao_fechar=None):
    registro = []
    playwright = Playwright(registro, Navegador(registro, erro_no_goto, erro_ao_fechar))
    monkeypatch.setattr(modulo, "sync_playwright", lambda: type("SP", (), {"start": lambda self: playwright})())
    return registro


@pytest.mark.parametrize("erro, causa", [
    (PlaywrightError("net::ERR_CONNECTION_TIMED_OUT at https://erp.exemplo:8800/webapp/"), "net::ERR_CONNECTION_TIMED_OUT"),
    (PlaywrightError("net::ERR_NAME_NOT_RESOLVED at https://erp.exemplo:8800/webapp/"), "net::ERR_NAME_NOT_RESOLVED"),
    (modulo.PlaywrightError("Timeout 120000ms exceeded."), "Timeout 120000ms exceeded."),
])
def test_protheus_fora_fecha_tudo_e_explica_a_causa(monkeypatch, ambiente, tmp_path, erro, causa):
    registro = _instalar(monkeypatch, erro)
    with pytest.raises(ProtheusInacessivel) as falha:
        with SessaoProtheus(ambiente, date(2026, 11, 10), "010101", tmp_path):
            pytest.fail("não deveria entrar no with")
    assert str(falha.value) == (f"Protheus inacessível em https://erp.exemplo:8800/webapp/ ({causa}). "
                                "Verifique a VPN e se o Protheus está no ar.")
    assert registro == ["navegador fechado", "playwright parado"]


def test_qualquer_falha_no_enter_fecha_tudo(monkeypatch, ambiente, tmp_path):
    registro = _instalar(monkeypatch, KeyError("inesperado"))
    with pytest.raises(KeyError):
        SessaoProtheus(ambiente, date(2026, 11, 10), "010101", tmp_path).__enter__()
    assert registro == ["navegador fechado", "playwright parado"]


def test_navegador_que_ja_caiu_nao_impede_o_playwright_de_parar(monkeypatch, ambiente, tmp_path):
    registro = _instalar(monkeypatch, PlaywrightError("net::ERR_CONNECTION_RESET"),
                         erro_ao_fechar=PlaywrightError("Target closed"))
    with pytest.raises(ProtheusInacessivel):
        SessaoProtheus(ambiente, date(2026, 11, 10), "010101", tmp_path).__enter__()
    assert registro == ["navegador fechado", "playwright parado"]
