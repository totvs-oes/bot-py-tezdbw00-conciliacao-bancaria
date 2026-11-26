"""Contas reais da cliente fora do git: config/contas.yaml é local (.gitignore); o git só tem contas.exemplo.yaml."""
import pytest

from conciliacao.configuracao import ARQUIVO_EXEMPLO, PASTA_CONFIG, arquivo_contas, carregar_cadastro


def test_testes_usam_o_modelo_sintetico():
    assert arquivo_contas() == PASTA_CONFIG / ARQUIVO_EXEMPLO


def test_sem_contas_yaml_explica_o_que_fazer(monkeypatch, tmp_path):
    monkeypatch.delenv("CONTAS_YAML")
    with pytest.raises(FileNotFoundError, match=r"contas\.yaml não encontrado\. As contas reais da cliente não ficam no git"):
        carregar_cadastro(tmp_path)


def test_contas_yaml_da_pasta_quando_nao_ha_variavel(monkeypatch, tmp_path):
    monkeypatch.delenv("CONTAS_YAML")
    (tmp_path / "contas.yaml").write_text((PASTA_CONFIG / ARQUIVO_EXEMPLO).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "regras.yaml").write_text((PASTA_CONFIG / "regras.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    cadastro = carregar_cadastro(tmp_path)
    assert cadastro.conta("caixa_vinculada").numeros_no_extrato == ("683956639",)
