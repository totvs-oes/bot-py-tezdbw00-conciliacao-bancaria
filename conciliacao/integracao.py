"""Lançamento do plano no formato do REST do Protheus (fonte AERMVBCO, rotina FINA100).

Mesmo contrato de POST /lancamentos da API de leitura (svc-py-tezdbw00-leitura-extratos, lancamentos/integracao.py), com
os mesmos valores que o robô preenche nas telas. Mudou lá, mude aqui.
"""
from __future__ import annotations

from conciliacao.modelos import Conta, ItemPlano, Rendimento, Tarifa, Transferencia

# Opções da rotina Movimentação Bancária (FINA100)
OPCAO_PAGAR = (3, "Movimentação Bancária a Pagar (saída)")
OPCAO_RECEBER = (4, "Movimentação Bancária a Receber (entrada)")
OPCAO_TRANSFERENCIA = (7, "Transferência entre contas ou caixas")


def _conta(conta: Conta) -> dict:
    return {"banco": conta.banco, "agencia": conta.agencia, "conta": conta.numero}


def lancamento(item: ItemPlano, constantes: dict) -> dict:
    """`item.documento` já definido pelo Registro."""
    base = {"chave": item.chave, "data": item.data.isoformat(), "valor": str(item.valor),
            "historico": item.historico, "documento": item.documento, "filial": constantes["filial"]}
    if isinstance(item, Transferencia):
        opcao = OPCAO_TRANSFERENCIA
        campos = {"natureza": constantes["natureza_transferencia"], "origem": _conta(item.origem),
                  "destino": _conta(item.destino), "tipo_mov": constantes["tipo_mov_transferencia"],
                  "beneficiario": constantes["beneficiario_transferencia"]}
    elif isinstance(item, Rendimento):   # antes de Tarifa: Rendimento é subclasse de Tarifa
        opcao = OPCAO_RECEBER
        campos = {"natureza": constantes["natureza_rendimento"], **_conta(item.conta),
                  "numerario": constantes["numerario"], "beneficiario": constantes["beneficiario_rendimento"]}
    elif isinstance(item, Tarifa):
        opcao = OPCAO_PAGAR
        campos = {"natureza": item.natureza or constantes["natureza_tarifa"], **_conta(item.conta),
                  "numerario": constantes["numerario"]}
    else:
        raise TypeError(f"Item de plano sem opção na Movimentação Bancária: {type(item).__name__}")
    return {"rotina": item.rotina.value, "opcao": opcao[0], "descricao_opcao": opcao[1], **base, **campos,
            "origem_extrato": item.origem_extrato, "aviso": item.aviso}


def pedido(data_movimento, lancamentos: list[dict]) -> dict:
    return {"data_movimento": data_movimento.isoformat(), "lancamentos": lancamentos, "pendencias": [],
            "baixa_manual": [], "fora_do_escopo": [], "extratos": []}
