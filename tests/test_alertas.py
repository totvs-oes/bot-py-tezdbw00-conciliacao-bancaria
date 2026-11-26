"""Falha fora do Protheus (API de leitura fora, pasta vazia, YAML inválido...) avisa TI e operação e sai com código 3;
o "verificar" alerta quando o relatório do dia não foi gerado."""
import dataclasses
import os
import time
from datetime import date

import pytest

from conciliacao import __main__ as cli
from conciliacao import servico
from conciliacao.configuracao import carregar_ambiente
from conciliacao.extratos.cliente_api import ErroApiExtratos
from conciliacao.servico import Desfecho, Modo, Pedido, executar_dia, verificar_relatorio

MOVIMENTO = date(2026, 11, 10)   # terça; a pasta do dia é a de 11/11
HOJE = date(2026, 11, 11)


@pytest.fixture
def ambiente(tmp_path):
    return dataclasses.replace(carregar_ambiente(), pasta_saida=tmp_path / "saida", pasta_extratos=tmp_path / "extratos",
                               fonte_extratos="local", feriados=frozenset(), email_ti=["ti@teste"],
                               email_operacao=["operacao@teste"], smtp_host="smtp.teste")


@pytest.fixture
def emails(monkeypatch):
    enviados = []
    monkeypatch.setattr(servico.notificacao, "enviar",
                        lambda _amb, destinos, assunto, corpo, anexo=None: enviados.append((destinos, assunto, corpo)))
    return enviados


def _pasta_do_dia(ambiente):
    pasta = ambiente.pasta_extratos / "2026 AEROFLEX" / "11 - NOVEMBRO" / "11-11"
    pasta.mkdir(parents=True)
    (pasta / "ITAU 7907-9 11-11.pdf").write_bytes(b"%PDF-1.4")
    return pasta


def test_pasta_vazia_avisa_ti_e_operacao_e_sai_com_codigo_3(ambiente, emails):
    """Também é o caso do feriado não cadastrado: o robô procura a pasta do dia útil errado."""
    resultado = executar_dia(Pedido(data_movimento=MOVIMENTO), ambiente, None)
    assert resultado.desfecho == Desfecho.ERRO_EXECUCAO and resultado.codigo_saida == 3
    assert resultado.relatorio is None and "Nenhum PDF" in resultado.erro and "FERIADOS" in resultado.erro
    [(destinos, assunto, corpo)] = emails
    assert destinos == ["ti@teste", "operacao@teste"]
    assert assunto == "[Conciliação] FALHA: movimento de 10/11/2026 não processado" and "Nenhum PDF" in corpo
    log = (ambiente.pasta_saida / "2026-11-10" / "execucao.log").read_text(encoding="utf-8")
    assert "não foi processado" in log and "Traceback" in log


def test_api_de_leitura_fora_avisa_e_sai_com_codigo_3(ambiente, emails, monkeypatch, cadastro):
    _pasta_do_dia(ambiente)

    def api_fora(*_):
        raise ErroApiExtratos("Sem conexão com a API de extratos (Connection refused)")
    monkeypatch.setattr(servico.cliente_api, "transcrever", api_fora)
    resultado = executar_dia(Pedido(data_movimento=MOVIMENTO), ambiente, cadastro)
    assert resultado.codigo_saida == 3 and "Sem conexão com a API" in resultado.erro
    assert len(emails) == 1 and "Sem conexão com a API" in emails[0][2]


def test_planejar_com_falha_sai_com_3_sem_email(ambiente, emails):
    resultado = executar_dia(Pedido(data_movimento=MOVIMENTO, modo=Modo.PLANEJAR), ambiente, None)
    assert resultado.codigo_saida == 3 and not emails


def test_cli_yaml_invalido_avisa_e_sai_com_codigo_3(ambiente, emails, monkeypatch):
    def yaml_invalido():
        raise ValueError("config/regras.yaml: mapping values are not allowed here (linha 42)")
    monkeypatch.setattr(cli, "carregar_ambiente", lambda: ambiente)
    monkeypatch.setattr(cli, "carregar_cadastro", yaml_invalido)
    assert cli.main(["executar", "--data-movimento", "2026-11-10"]) == 3
    [(destinos, assunto, corpo)] = emails
    assert "ti@teste" in destinos and "comando 'executar' interrompido" in assunto and "regras.yaml" in corpo


def test_cli_ambiente_invalido_sai_com_codigo_3(monkeypatch, emails):
    def env_invalido():
        raise ValueError("FONTE_EXTRATOS inválida: 'ftp'")
    monkeypatch.setattr(cli, "carregar_ambiente", env_invalido)
    assert cli.main(["executar"]) == 3 and not emails   # sem ambiente não há SMTP


def test_cli_executar_pasta_vazia_sai_com_codigo_3(ambiente, emails, monkeypatch):
    monkeypatch.setattr(cli, "carregar_ambiente", lambda: ambiente)
    assert cli.main(["executar", "--data-movimento", "2026-11-10"]) == 3
    assert len(emails) == 1


def _relatorio(ambiente, texto="# Conciliação bancária — movimento de 10/11/2026\n", dias_atras=0):
    caminho = ambiente.pasta_saida / "2026-11-10" / "relatorio.md"
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(texto, encoding="utf-8")
    instante = time.time() - dias_atras * 86400
    os.utime(caminho, (instante, instante))
    return caminho


def test_verificar_relatorio(ambiente):
    hoje = date.today()
    assert "não foi gerado" in verificar_relatorio(ambiente, MOVIMENTO, hoje)
    _relatorio(ambiente, dias_atras=2)
    assert "não foi atualizado hoje" in verificar_relatorio(ambiente, MOVIMENTO, hoje)
    _relatorio(ambiente, texto="> **Simulação (dry-run)**: nada foi lançado no Protheus.\n")
    assert "simulação" in verificar_relatorio(ambiente, MOVIMENTO, hoje)
    _relatorio(ambiente)
    assert verificar_relatorio(ambiente, MOVIMENTO, hoje) is None


def test_cli_verificar(ambiente, emails, monkeypatch):
    monkeypatch.setattr(cli, "carregar_ambiente", lambda: ambiente)
    monkeypatch.setattr(cli, "_hoje", lambda: HOJE)
    assert cli.main(["verificar"]) == 3                      # movimento de 10/11 sem relatório
    [(destinos, assunto, _)] = emails
    assert destinos == ["ti@teste", "operacao@teste"] and "sem relatório do movimento de 10/11/2026" in assunto

    emails.clear()
    monkeypatch.setattr(servico, "verificar_relatorio", lambda *_: None)
    monkeypatch.setattr(cli, "verificar_relatorio", lambda *_: None)
    assert cli.main(["verificar"]) == 0 and not emails

    monkeypatch.setattr(cli, "_hoje", lambda: date(2026, 11, 14))   # sábado
    assert cli.main(["verificar"]) == 0 and not emails
