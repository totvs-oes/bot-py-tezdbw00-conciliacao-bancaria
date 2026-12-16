"""scripts/demonstracao_rest.py: escolha dos lançamentos e trava contra reenvio (REST simulado, dados sintéticos)."""
import importlib.util
import json
from pathlib import Path

import httpx
import pytest

_spec = importlib.util.spec_from_file_location(
    "demonstracao_rest", Path(__file__).parent.parent / "scripts" / "demonstracao_rest.py")
demo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo)

LANCAMENTOS = [{"chave": c, "rotina": r} for c, r in
               (("t1", "tarifa"), ("t2", "tarifa"), ("r1", "rendimento"), ("x1", "transferencia"))]
PLANO = {"data_movimento": "2026-09-09", "lancamentos": LANCAMENTOS, "pendencias": [{"motivo": "x"}],
         "baixa_manual": [], "fora_do_escopo": [], "extratos": []}


def _cliente(resposta):
    return httpx.Client(transport=httpx.MockTransport(resposta))


def test_so_aponta_para_homologacao():
    assert httpx.URL(demo.URL).host == "restteste.aeroflex.ind.br"


def test_um_de_cada_tipo_pulando_os_ja_enviados():
    assert [l["chave"] for l in demo.escolher(LANCAMENTOS, {})] == ["t1", "r1", "x1"]
    assert [l["chave"] for l in demo.escolher(LANCAMENTOS, {"t1": {}, "r1": {}})] == ["t2", "x1"]


@pytest.mark.parametrize("chave", ["t1", "inexistente"])
def test_recusa_chave_enviada_ou_desconhecida(chave):
    with pytest.raises(ValueError):
        demo.escolher(LANCAMENTOS, {"t1": {}}, [chave])


def test_envia_so_os_escolhidos_e_registra(tmp_path):
    def responder(pedido):
        corpo = json.loads(pedido.content)
        assert [l["chave"] for l in corpo["lancamentos"]] == ["t1"] and corpo["pendencias"] == []
        return httpx.Response(200, json={"lancamentos": [{"chave": "t1", "status": "sucesso"}]})

    demo.enviar(PLANO, LANCAMENTOS[:1], tmp_path, ("u", "segredo"), _cliente(responder))
    assert demo.ler_enviados(tmp_path)["t1"]["status"] == "sucesso"
    assert "segredo" not in next(tmp_path.glob("evidencia_*.json")).read_text(encoding="utf-8")


def test_sem_resposta_a_chave_continua_travada(tmp_path):
    def cair(pedido):
        raise httpx.ReadTimeout("caiu")

    with pytest.raises(httpx.ReadTimeout):
        demo.enviar(PLANO, LANCAMENTOS[:1], tmp_path, ("u", "s"), _cliente(cair))
    assert demo.ler_enviados(tmp_path)["t1"]["status"] == "sem resposta"


def test_recusado_pelo_protheus_pode_ser_reenviado():
    assert demo.escolher(LANCAMENTOS, {"t1": {"status": "erro"}}, ["t1"])[0]["chave"] == "t1"


def test_mensagem_de_erro_sem_os_campos_da_se5():
    assert demo.mensagem_curta("Calendário  Bloqueado.  Tabela SE5 E5_FILIAL := ") == "Calendário Bloqueado."


def _preparar_main(monkeypatch, tmp_path, responder, quantidade=25):
    conta = {"banco": "999", "agencia": "1", "conta": "2"}
    plano = {**PLANO, "lancamentos": [
        {"chave": f"k{i}", "rotina": "tarifa", "valor": "1.00", "historico": "TAR", "data": "2026-09-09",
         "documento": "090926", "natureza": "1", "origem_extrato": "x.pdf", **conta} for i in range(quantidade)]}
    demo.gravar(tmp_path / "lancamentos_2026-09-09.json", plano)
    monkeypatch.setattr(demo, "PASTA", tmp_path)
    monkeypatch.setattr("builtins.input", lambda _: "SIM")
    monkeypatch.setattr("conciliacao.credenciais.do_gerenciador", lambda _: "x")
    monkeypatch.setattr(demo.httpx, "get", lambda *_a, **_k: None)
    original, lotes = demo.enviar, []

    def enviar(plano, lote, pasta, auth):
        lotes.append([l["chave"] for l in lote])
        return original(plano, lote, pasta, auth, _cliente(lambda pedido: responder(len(lotes), pedido)))
    monkeypatch.setattr(demo, "enviar", enviar)
    return lotes


def _tudo_certo(_n, pedido):
    return httpx.Response(200, json={"lancamentos": [
        {**l, "status": "sucesso"} for l in json.loads(pedido.content)["lancamentos"]]})


ARGS = ["--data-movimento", "2026-09-09", "--tudo", "--enviar"]


def test_tudo_vai_em_lotes_e_nao_repete(monkeypatch, tmp_path):
    lotes = _preparar_main(monkeypatch, tmp_path, _tudo_certo)
    assert demo.main(ARGS) == 0 and [len(l) for l in lotes] == [10, 10, 5]
    assert len(list(tmp_path.glob("evidencia_*.json"))) == 3
    assert demo.main(ARGS) == 1 and len(lotes) == 3   # nada mais para enviar


def test_tudo_com_limite(monkeypatch, tmp_path):
    lotes = _preparar_main(monkeypatch, tmp_path, _tudo_certo)
    assert demo.main([*ARGS, "--limite", "3"]) == 0 and [len(l) for l in lotes] == [3]


def test_queda_no_meio_para_e_a_proxima_continua_sem_o_lote_em_duvida(monkeypatch, tmp_path):
    def cair_no_segundo(n, pedido):
        if n == 2:
            raise httpx.ReadTimeout("caiu")
        return _tudo_certo(n, pedido)
    lotes = _preparar_main(monkeypatch, tmp_path, cair_no_segundo)
    assert demo.main(ARGS) == 1 and len(lotes) == 2
    assert demo.main(ARGS) == 0 and lotes[2] == [f"k{i}" for i in range(20, 25)]
