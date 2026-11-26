"""Cliente da API de extratos: um arquivo com erro vira "não lido"; só falha geral (API fora, token, SFTP) aborta o dia."""
import json
from pathlib import PurePosixPath

import httpx
import pytest

from conciliacao.extratos.cliente_api import ErroApiExtratos, transcrever, transcrever_sftp

URL = "http://api:5000/extratos"


def _extrato(nome):
    return {"banco_0341": [{"arquivo": nome, "metodo": "layout Itaú", "conta": "07907-9", "lancamentos": [],
                            "conferencia": {"saldo_anterior": 0, "saldo_final": 0, "ok": True}}]}


def _api(status_por_arquivo: dict[str, object]):
    """Responde por nome de arquivo: um status HTTP ou uma exceção do httpx."""
    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/extratos/sftp":
            nome = json.loads(request.content)["arquivos"][0].rsplit("/", 1)[-1]
        else:
            nome = next(n for n in status_por_arquivo if n.encode() in request.content)
        status = status_por_arquivo[nome]
        if isinstance(status, Exception):
            raise status
        if status == 200:
            return httpx.Response(200, json=_extrato(nome))
        return httpx.Response(status, json={"detail": f"erro {status}"})
    return httpx.MockTransport(responder)


def _pdfs(tmp_path, nomes):
    arquivos = []
    for nome in nomes:
        (arquivo := tmp_path / nome).write_bytes(b"%PDF-1.4")
        arquivos.append(arquivo)
    return arquivos


def test_upload_com_erro_num_arquivo_segue_com_os_outros(tmp_path):
    """Antes, um 500 ou 503 num arquivo abortava o dia e descartava até os extratos já lidos."""
    status = {"ITAU 7907-9 11-11.pdf": 200, "CORROMPIDO 11-11.pdf": 500, "BANCO NOVO 11-11.pdf": 503,
              "GRANDE 11-11.pdf": httpx.ReadTimeout("demorou"), "SAFRA 691386-7 11-11.pdf": 200}
    resposta = transcrever(_pdfs(tmp_path, status), URL, "tk", transporte=_api(status))
    assert [e["arquivo"] for e in resposta["banco_0341"]] == ["ITAU 7907-9 11-11.pdf", "SAFRA 691386-7 11-11.pdf"]
    nao_lidos = {e["arquivo"]: e for e in resposta["banco_desconhecido"]}
    assert set(nao_lidos) == {"CORROMPIDO 11-11.pdf", "BANCO NOVO 11-11.pdf", "GRANDE 11-11.pdf"}
    assert all(e["metodo"] == "nenhum" for e in nao_lidos.values())
    assert "HTTP 500" in nao_lidos["CORROMPIDO 11-11.pdf"]["aviso"]
    assert "ReadTimeout" in nao_lidos["GRANDE 11-11.pdf"]["aviso"]


@pytest.mark.parametrize("falha", [401, 403, httpx.ConnectError("recusada")])
def test_upload_aborta_so_em_falha_geral(tmp_path, falha):
    status = {"ITAU 7907-9 11-11.pdf": falha}
    with pytest.raises(ErroApiExtratos):
        transcrever(_pdfs(tmp_path, status), URL, "tk", transporte=_api(status))


def test_sftp_com_erro_num_arquivo_segue_com_os_outros():
    status = {"ITAU 7907-9 11-11.pdf": 200, "CORROMPIDO 11-11.pdf": 500, "SAFRA 691386-7 11-11.pdf": 200}
    arquivos = [PurePosixPath("2026 AEROFLEX/11 - NOVEMBRO/11-11") / n for n in status]
    resposta = transcrever_sftp(arquivos, URL, "tk", transporte=_api(status))
    assert len(resposta["banco_0341"]) == 2
    assert [e["arquivo"] for e in resposta["banco_desconhecido"]] == ["CORROMPIDO 11-11.pdf"]


@pytest.mark.parametrize("falha", [401, 502, 503, httpx.ConnectError("recusada")])
def test_sftp_aborta_so_em_falha_geral(falha):
    status = {"ITAU 7907-9 11-11.pdf": falha}
    with pytest.raises(ErroApiExtratos):
        transcrever_sftp([PurePosixPath("dia/ITAU 7907-9 11-11.pdf")], URL, "tk", transporte=_api(status))


def test_arquivo_nao_lido_vira_pendencia_e_nao_lancamento(tmp_path, cadastro):
    """O "não lido" do cliente entra no plano como pendência (o dia segue com os outros extratos)."""
    from datetime import date
    from conciliacao.extratos.leitura import ler_resposta_api
    from conciliacao.planejamento import planejar
    status = {"ITAU 7907-9 11-11.pdf": 500}
    resposta = transcrever(_pdfs(tmp_path, status), URL, "tk", transporte=_api(status))
    plano = planejar(ler_resposta_api(resposta, cadastro), cadastro, date(2026, 11, 10))
    assert not plano.itens()
    assert [p.arquivo for p in plano.pendencias if "não conseguiu ler" in p.motivo] == ["ITAU 7907-9 11-11.pdf"]
