"""Demonstração da integração por REST (só HOMOLOGAÇÃO): JSON da /lancamentos -> movimento bancário no Protheus.

    .venv\\Scripts\\python scripts\\demonstracao_rest.py --data-movimento 2026-11-26            # só mostra
    .venv\\Scripts\\python scripts\\demonstracao_rest.py --data-movimento 2026-11-26 --enviar   # envia (pede SIM)

Por padrão escolhe UM lançamento de cada tipo (tarifa, rendimento e transferência); --chaves a,b escolhe outros.
--tudo escolhe todos os do dia que ainda não foram, em lotes de 10 (--limite N: no máximo N). Para no primeiro lote
sem resposta: só ele fica em dúvida, e rodar de novo continua do lote seguinte.
O JSON vem de saida/demonstracao_rest/lancamentos_<data>.json; --api busca na API de leitura e o grava ali.

O REST de homologação não recusa lançamento repetido: cada chave fica em enviados.json ANTES do envio e não é
reenviada, mesmo que a resposta não chegue (nesse caso, confira no Protheus de teste). Só volta a ficar livre o que
o Protheus respondeu com "erro", porque aí nada foi incluído (ex.: calendário contábil bloqueado).
Usuário e senha: Gerenciador de Credenciais, "AEROFLEX RPA/PROTHEUS_REST_USUARIO" e ".../PROTHEUS_REST_SENHA".
Código de saída: 0 ok, 1 nada enviado ou houve erro.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import httpx

# Fixa de propósito: este script grava de verdade e não pode apontar para a produção
URL = "http://restteste.aeroflex.ind.br:4170/rest/aermvbco/api/financeiro/movimento-bancario"
PASTA = Path(__file__).resolve().parent.parent / "saida" / "demonstracao_rest"
ROTINAS = ("tarifa", "rendimento", "transferencia")
LOTE = 10


def ler_enviados(pasta: Path) -> dict[str, dict]:
    arquivo = pasta / "enviados.json"
    return json.loads(arquivo.read_text(encoding="utf-8")) if arquivo.exists() else {}


def travada(chave: str, enviados: dict[str, dict]) -> bool:
    return chave in enviados and enviados[chave].get("status") != "erro"


def mensagem_curta(mensagem: str | None) -> str:
    """Sem o despejo dos campos da SE5 que o Protheus anexa ao erro (a íntegra fica na evidência)."""
    return " ".join((mensagem or "").split("Tabela SE5")[0].split())


def gravar(arquivo: Path, dados) -> None:
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")


def escolher(lancamentos: list[dict], enviados: dict[str, dict], chaves: list[str] | None = None,
             tudo: bool = False) -> list[dict]:
    """Os lançamentos das chaves pedidas, todos os ainda não enviados (tudo) ou o primeiro deles de cada rotina."""
    if chaves:
        por_chave = {l["chave"]: l for l in lancamentos}
        for chave in dict.fromkeys(chaves):
            if chave not in por_chave:
                raise ValueError(f"Chave {chave} não está no JSON do dia.")
            if travada(chave, enviados):
                raise ValueError(f"Chave {chave} já foi enviada: reenviar duplicaria o lançamento.")
        return [por_chave[c] for c in dict.fromkeys(chaves)]
    livres = [l for l in lancamentos if not travada(l["chave"], enviados)]
    if tudo:
        return livres
    return [l for r in ROTINAS if (l := next((x for x in livres if x["rotina"] == r), None))]


def _conta(c: dict) -> str:
    return f"{c['banco']}/{c['agencia']}/{c['conta']}"


def em_reais(valor) -> str:
    return "R$ " + f"{Decimal(str(valor)):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def resumir(escolhidos: list[dict]) -> str:
    linhas = []
    for rotina in ROTINAS:
        valores = [Decimal(str(l["valor"])) for l in escolhidos if l["rotina"] == rotina]
        if valores:
            linhas.append(f"  {rotina}: {len(valores)} lançamento(s), total {em_reais(sum(valores))}")
    return "\n".join(linhas)


def descrever(l: dict) -> str:
    contas = f"{_conta(l['origem'])} -> {_conta(l['destino'])}" if l["rotina"] == "transferencia" else _conta(l)
    return (f"[{l['rotina'].upper()}] {em_reais(l['valor'])}  {l['historico']}\n"
            f"    conta: {contas}\n"
            f"    data: {date.fromisoformat(l['data']):%d/%m/%Y}  documento: {l['documento']}  natureza: {l['natureza']}\n"
            f"    veio do extrato: {l['origem_extrato']}  chave: {l['chave']}")


def buscar_na_api(data_movimento: date) -> dict:
    from conciliacao import credenciais
    from conciliacao.configuracao import carregar_ambiente
    carregar_ambiente()  # carrega o .env
    url = (credenciais.obter("API_EXTRATOS_URL") or "http://127.0.0.1:5000/extratos").rsplit("/", 1)[0] + "/lancamentos"
    r = httpx.post(url, json={"data_movimento": data_movimento.isoformat()}, timeout=900,
                   headers={"Authorization": f"Bearer {credenciais.obter('API_EXTRATOS_TOKEN')}"})
    r.raise_for_status()
    return r.json()


def enviar(plano: dict, escolhidos: list[dict], pasta: Path, auth: tuple[str, str], cliente=httpx) -> dict:
    """Grava as chaves como enviadas, faz o POST e devolve a resposta do REST."""
    corpo = {**plano, "lancamentos": escolhidos, "pendencias": [], "baixa_manual": [], "fora_do_escopo": [],
             "extratos": []}
    momento = datetime.now()
    enviados = ler_enviados(pasta)
    enviados.update({l["chave"]: {"em": momento.isoformat(timespec="seconds"), "status": "sem resposta"}
                     for l in escolhidos})
    gravar(pasta / "enviados.json", enviados)
    r = cliente.post(URL, json=corpo, auth=auth, timeout=180)
    gravar(pasta / f"evidencia_{momento:%Y%m%d_%H%M%S_%f}.json",
           {"url": URL, "http": r.status_code, "enviado": corpo, "resposta": r.text})
    r.raise_for_status()
    resposta = r.json()
    for item in resposta.get("lancamentos", []):
        if item.get("chave") in enviados:
            enviados[item["chave"]]["status"] = item.get("status")
    gravar(pasta / "enviados.json", enviados)
    return resposta


def main(argumentos: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Demonstração do REST de homologação da AEROFLEX")
    p.add_argument("--data-movimento", type=date.fromisoformat, required=True)
    p.add_argument("--api", action="store_true", help="busca o JSON na API de leitura")
    p.add_argument("--chaves", help="chaves separadas por vírgula (padrão: um de cada tipo)")
    p.add_argument("--tudo", action="store_true", help="todos os lançamentos do dia ainda não enviados")
    p.add_argument("--limite", type=int, help="com --tudo, no máximo N lançamentos")
    p.add_argument("--enviar", action="store_true", help="grava no Protheus de homologação")
    args = p.parse_args(argumentos)
    if args.tudo and args.chaves:
        p.error("use --tudo ou --chaves, não os dois")
    if args.limite is not None and (not args.tudo or args.limite < 1):
        p.error("--limite só vale com --tudo e precisa ser 1 ou mais")
    sys.stdout.reconfigure(encoding="utf-8")

    arquivo = PASTA / f"lancamentos_{args.data_movimento}.json"
    if args.api:
        print("Lendo os extratos na API...")
        try:
            gravar(arquivo, buscar_na_api(args.data_movimento))
        except httpx.HTTPError as erro:
            print(f"A API de leitura falhou (ela está no ar, com o mesmo token?): {erro}", file=sys.stderr)
            return 1
    if not arquivo.exists():
        print(f"Não existe {arquivo}. Use --api para gerar.", file=sys.stderr)
        return 1
    plano = json.loads(arquivo.read_text(encoding="utf-8"))
    lancamentos = plano["lancamentos"]
    totais = ", ".join(f"{sum(l['rotina'] == r for l in lancamentos)} {r}(s)" for r in ROTINAS)
    print(f"\nMovimento de {args.data_movimento:%d/%m/%Y}: {len(plano['extratos'])} extratos lidos, "
          f"{len(lancamentos)} lançamentos ({totais}), {len(plano['pendencias'])} pendência(s) para conferência.\n")
    try:
        escolhidos = escolher(lancamentos, ler_enviados(PASTA), args.chaves.split(",") if args.chaves else None,
                              args.tudo)[:args.limite]
    except ValueError as erro:
        print(erro, file=sys.stderr)
        return 1
    if not escolhidos:
        print("Nada para enviar: tudo deste dia já foi enviado.")
        return 1
    if args.tudo:
        print(f"A enviar ({len(lancamentos) - len(escolhidos)} ficam de fora: já enviados ou além do limite):")
        print(resumir(escolhidos))
    else:
        print("\n\n".join(descrever(l) for l in escolhidos))
    if not args.enviar:
        print("\nNada foi enviado. Para gravar na homologação, acrescente --enviar.")
        return 0

    from conciliacao import credenciais
    auth = tuple(credenciais.do_gerenciador(n) or "" for n in ("PROTHEUS_REST_USUARIO", "PROTHEUS_REST_SENHA"))
    if not all(auth):
        print("Faltam as credenciais PROTHEUS_REST_* no Gerenciador de Credenciais.", file=sys.stderr)
        return 1
    if input(f"\nGravar {len(escolhidos)} lançamento(s) no Protheus de HOMOLOGAÇÃO? Digite SIM: ").strip() != "SIM":
        print("Cancelado. Nada foi enviado.")
        return 1
    try:
        # Sem conexão nada chega ao Protheus: testa antes de marcar as chaves como enviadas
        # (pela raiz: um GET no endpoint, que só aceita POST, às vezes derruba a conexão)
        httpx.get(URL.split("aermvbco")[0], timeout=10)
    except httpx.HTTPError as erro:
        print(f"REST de homologação fora de alcance (VPN conectada?): {erro}. Nada foi enviado.", file=sys.stderr)
        return 1
    sucesso = tratados = 0
    inicio = time.monotonic()
    print("\nResposta do Protheus:")
    for n in range(0, len(escolhidos), LOTE):
        lote = escolhidos[n:n + LOTE]
        try:
            resposta = enviar(plano, lote, PASTA, auth)
        except (httpx.HTTPError, ValueError) as erro:
            print(f"Falha no envio: {erro}\n{sucesso} lançamento(s) confirmado(s) antes disso. Confira no Protheus de "
                  f"teste se estes {len(lote)} entraram (o script não os reenvia):", file=sys.stderr)
            print("\n".join(descrever(l) for l in lote), file=sys.stderr)
            return 1
        tratados += len(lote)
        for item in resposta.get("lancamentos", []):
            sucesso += item.get("status") == "sucesso"
            if not args.tudo or item.get("status") != "sucesso":
                print(f"  {item.get('rotina')}: {em_reais(item.get('valor') or 0)}  {item.get('status')} - "
                      f"{mensagem_curta(item.get('mensagem'))}")
        if args.tudo:
            print(f"  {tratados}/{len(escolhidos)} enviados, {sucesso} com sucesso", flush=True)
    print(f"  Resumo: {sucesso} de {len(escolhidos)} incluído(s) em {time.monotonic() - inicio:.0f} s")
    return 0 if sucesso == len(escolhidos) else 1


if __name__ == "__main__":
    raise SystemExit(main())
