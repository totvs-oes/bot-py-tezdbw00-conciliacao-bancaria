"""CLI do RPA de conciliação.

    python -m conciliacao planejar  [--data-movimento AAAA-MM-DD] [--pasta DIR | --extratos-json ARQ]
    python -m conciliacao executar  [--data-movimento AAAA-MM-DD] [--rotinas transferencia,tarifa,...] [--dry-run | --ensaio] [--limite N]
    python -m conciliacao mapear    [--data-movimento AAAA-MM-DD]   # abre o Protheus logado + Playwright Inspector
    python -m conciliacao api       [--host 0.0.0.0] [--port 5001]  # API HTTP para sistemas externos dispararem execuções
    python -m conciliacao verificar [--data-movimento AAAA-MM-DD]   # alerta se o relatório do dia não foi gerado

Códigos de saída: 0 ok | 1 dia com pendências ou conta não conciliada | 2 falha técnica no Protheus |
3 o dia não rodou (API de leitura fora, pasta vazia, feriado não cadastrado, configuração/YAML inválido, erro
inesperado) ou, no "verificar", relatório do dia ausente. Em 2 e 3 TI e operação recebem e-mail (exceto se o próprio
.env/Gerenciador de Credenciais estiver inválido: sem ele não há SMTP).
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date

from conciliacao.configuracao import Ambiente, Cadastro, carregar_ambiente, carregar_cadastro
from conciliacao.extratos.pastas import dia_util_anterior, eh_dia_util
from conciliacao.modelos import Rotina
from conciliacao.servico import (CODIGO_SAIDA, Desfecho, Modo, Pedido, avisar_falha, executar_dia,
                                 verificar_relatorio)

log = logging.getLogger("conciliacao")
SAIDA_ERRO = CODIGO_SAIDA[Desfecho.ERRO_EXECUCAO]


def _data(texto: str) -> date:
    return date.fromisoformat(texto)


def _pedido(args, modo: Modo) -> Pedido:
    return Pedido(
        data_movimento=args.data_movimento, modo=modo,
        rotinas={Rotina(r) for r in args.rotinas.split(",")} if getattr(args, "rotinas", None) else None,
        limite=getattr(args, "limite", None), data_pasta=args.data_pasta, pasta=args.pasta,
        extratos_json=args.extratos_json,
        refazer_conciliacao=getattr(args, "refazer_conciliacao", False),
    )


def comando_planejar(args, ambiente: Ambiente, cadastro: Cadastro) -> int:
    resultado = executar_dia(_pedido(args, Modo.PLANEJAR), ambiente, cadastro)
    return SAIDA_ERRO if resultado.desfecho == Desfecho.ERRO_EXECUCAO else 0


def _hoje() -> date:
    return date.today()


def comando_executar(args, ambiente: Ambiente, cadastro: Cadastro) -> int:
    # Sem data (execução agendada): em fim de semana/feriado a pasta do dia não existe -> nada a fazer
    if args.data_movimento is None and not eh_dia_util(_hoje(), ambiente.feriados):
        logging.getLogger("conciliacao").info("Hoje (%s) não é dia útil: nada a fazer.", _hoje().strftime("%d/%m/%Y"))
        return 0
    modo = Modo.PLANEJAR if args.dry_run else Modo.ENSAIO if args.ensaio else Modo.EXECUTAR
    return executar_dia(_pedido(args, modo), ambiente, cadastro).codigo_saida


def comando_verificar(args, ambiente: Ambiente, cadastro: Cadastro) -> int:
    """Alerta (TI e operação) se o relatório do movimento não foi gerado hoje: pega o que nenhum e-mail do robô avisa,
    como servidor desligado, tarefa desabilitada ou configuração inválida. Agendar depois de cada execução."""
    hoje = _hoje()
    if args.data_movimento is None and not eh_dia_util(hoje, ambiente.feriados):
        log.info("Hoje (%s) não é dia útil: nada a verificar.", hoje.strftime("%d/%m/%Y"))
        return 0
    movimento = args.data_movimento or dia_util_anterior(hoje, ambiente.feriados)
    if problema := verificar_relatorio(ambiente, movimento, hoje):
        log.error(problema)
        avisar_falha(ambiente, f"[Conciliação] ALERTA: sem relatório do movimento de {movimento:%d/%m/%Y}", problema)
        return SAIDA_ERRO
    log.info("Relatório do movimento de %s gerado hoje.", movimento.strftime("%d/%m/%Y"))
    return 0


def comando_mapear(args, ambiente: Ambiente, cadastro: Cadastro) -> int:
    """Abre o Protheus logado com o Playwright Inspector para calibrar seletores."""
    from conciliacao.protheus.sessao import SessaoProtheus

    ambiente.protheus_visivel = True
    data_base = args.data_movimento or dia_util_anterior(date.today(), ambiente.feriados)
    with SessaoProtheus(ambiente, data_base, cadastro.constantes["filial"], ambiente.pasta_saida / "mapear",
                        pausar_se_falhar_login=True, cdp_url=ambiente.protheus_cdp_url) as sessao:
        sessao.tela.page.pause()
    return 0


def comando_api(args, ambiente: Ambiente, cadastro: Cadastro) -> int:
    import uvicorn  # só carrega o servidor HTTP quando vai usar

    uvicorn.run("conciliacao.api:app", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="conciliacao", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="comando", required=True)

    def comum(p):
        p.add_argument("--data-movimento", type=_data, help="Data dos lançamentos (padrão: dia útil anterior a hoje)")
        p.add_argument("--data-pasta", type=_data, help="Data da pasta dos extratos (padrão: dia útil seguinte ao movimento)")
        p.add_argument("--pasta", help="Pasta exata com os PDFs (ignora a estrutura de Z:)")
        p.add_argument("--extratos-json", help="Usa uma resposta da API salva em vez de chamar a API")

    comum(p_planejar := sub.add_parser("planejar", help="Gera plano e relatório, sem tocar no Protheus"))
    comum(p_executar := sub.add_parser("executar", help="Lança e concilia no Protheus"))
    p_executar.add_argument("--rotinas", help="Lista separada por vírgula: " + ",".join(r.value for r in Rotina))
    p_executar.add_argument("--dry-run", action="store_true", help="Igual a 'planejar'")
    p_executar.add_argument("--ensaio", action="store_true",
                            help="Percorre as telas preenchendo e conferindo tudo, mas CANCELA em vez de gravar")
    p_executar.add_argument("--limite", type=int, help="No máximo N lançamentos nesta execução")
    p_executar.add_argument("--refazer-conciliacao", action="store_true",
                            help="Concilia de novo as contas já conciliadas no dia (pega o que ficou em 'Dados não "
                                 "Encontrados' depois; o que já foi conciliado não aparece lá e não é refeito)")
    p_mapear = sub.add_parser("mapear", help="Abre o Protheus com o Playwright Inspector")
    p_mapear.add_argument("--data-movimento", type=_data)
    p_api = sub.add_parser("api", help="Sobe a API HTTP (POST /execucoes) para sistemas externos")
    p_api.add_argument("--host", default="0.0.0.0")
    p_api.add_argument("--port", type=int, default=5001)
    p_verificar = sub.add_parser("verificar", help="Alerta se o relatório do dia não foi gerado (agendar após as execuções)")
    p_verificar.add_argument("--data-movimento", type=_data)

    args = parser.parse_args(argv)
    comandos = {"planejar": comando_planejar, "executar": comando_executar, "mapear": comando_mapear,
                "api": comando_api, "verificar": comando_verificar}
    try:
        ambiente = carregar_ambiente()
    except Exception:  # noqa: BLE001 — sem o ambiente não há SMTP: só o log e o código de saída (e o "verificar")
        log.exception("Configuração (.env / Gerenciador de Credenciais) inválida: nada foi executado")
        return SAIDA_ERRO
    try:
        return comandos[args.comando](args, ambiente, carregar_cadastro())
    except Exception as erro:  # noqa: BLE001 — ex.: config/*.yaml inválido; falha do dia já é tratada em executar_dia
        detalhe = f"{type(erro).__name__}: {erro}"
        log.exception("Comando '%s' interrompido: %s", args.comando, detalhe)
        if args.comando in ("executar", "verificar"):   # execuções agendadas; os demais são manuais
            avisar_falha(ambiente, f"[Conciliação] FALHA: comando '{args.comando}' interrompido", detalhe)
        return SAIDA_ERRO


if __name__ == "__main__":
    sys.exit(main())
