"""Envio de e-mail (conciliacao.notificacao) com SMTP simulado: nenhum e-mail sai e não precisa de .env.

O envio real, para conferir o SMTP do servidor, fica em scripts/testar_smtp.py (manual)."""
import smtplib
from pathlib import Path

import pytest

from conciliacao import notificacao
from conciliacao.configuracao import Ambiente


class SmtpFalso:
    def __init__(self, registro, falha=None):
        self.registro, self.falha = registro, falha

    def __call__(self, host, porta, timeout):
        self.registro.append(("conectou", host, porta, timeout))
        if self.falha:
            raise self.falha
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.registro.append(("fechou",))

    def ehlo(self):
        self.registro.append(("ehlo",))

    def starttls(self):
        self.registro.append(("starttls",))

    def login(self, usuario, senha):
        self.registro.append(("login", usuario, senha))

    def send_message(self, mensagem):
        self.registro.append(("enviou", mensagem))


@pytest.fixture
def registro(monkeypatch):
    registro = []
    monkeypatch.setattr(notificacao.smtplib, "SMTP", SmtpFalso(registro))
    return registro


def _ambiente(**campos):
    """Ambiente montado à mão: não lê .env nem o Gerenciador de Credenciais."""
    obrigatorios = dict(pasta_extratos=Path("."), api_url="", api_token="", protheus_url="", protheus_ambiente="",
                        protheus_usuario="", protheus_senha="", protheus_visivel=False,
                        protheus_ignorar_certificado=False, protheus_navegador="", protheus_cdp_url="",
                        feriados=frozenset(), pasta_saida=Path("."))
    smtp = dict(smtp_host="smtp.exemplo.test", smtp_porta=587, smtp_usuario="robo@exemplo.test", smtp_senha="s")
    return Ambiente(**{**obrigatorios, **smtp, **campos})


def _mensagem(registro):
    return next(passo[1] for passo in registro if passo[0] == "enviou")


def test_envia_com_starttls_e_login(registro, tmp_path):
    anexo = tmp_path / "relatorio.md"
    anexo.write_text("# Relatório", encoding="utf-8")
    notificacao.enviar(_ambiente(), ["a@exemplo.test", "b@exemplo.test"], "Assunto", "Corpo", anexo)
    assert [p[0] for p in registro] == ["conectou", "ehlo", "starttls", "ehlo", "login", "enviou", "fechou"]
    assert registro[0] == ("conectou", "smtp.exemplo.test", 587, 60)
    assert registro[4] == ("login", "robo@exemplo.test", "s")
    mensagem = _mensagem(registro)
    assert (mensagem["Subject"], mensagem["From"], mensagem["To"]) == (
        "Assunto", "robo@exemplo.test", "a@exemplo.test, b@exemplo.test")
    assert [a.get_filename() for a in mensagem.iter_attachments()] == ["relatorio.md"]


def test_remetente_proprio_e_sem_login(registro):
    notificacao.enviar(_ambiente(smtp_usuario="", email_remetente="rpa@exemplo.test"), ["a@exemplo.test"], "A", "C")
    assert "login" not in [p[0] for p in registro]
    assert _mensagem(registro)["From"] == "rpa@exemplo.test"


@pytest.mark.parametrize("campos, destinos", [({"smtp_host": ""}, ["a@exemplo.test"]), ({}, [])])
def test_sem_smtp_ou_destinatario_so_registra_no_log(registro, caplog, campos, destinos):
    notificacao.enviar(_ambiente(**campos), destinos, "Assunto", "Corpo")
    assert registro == [] and "E-mail não enviado" in caplog.text


def test_falha_no_smtp_nao_derruba_o_robo(monkeypatch, caplog):
    registro = []
    monkeypatch.setattr(notificacao.smtplib, "SMTP", SmtpFalso(registro, smtplib.SMTPConnectError(421, "fora")))
    notificacao.enviar(_ambiente(), ["a@exemplo.test"], "Assunto", "Corpo")   # não levanta
    assert "Falha ao enviar e-mail 'Assunto'" in caplog.text
