"""Executa o Plano no Protheus, com idempotência (registro) e a política de erro da especificação:
falha técnica -> espera 5 min e tenta de novo uma vez -> se falhar, interrompe e notifica a TI.
"""
from __future__ import annotations

import json
import logging
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

from playwright.sync_api import Error as ErroPlaywright

from conciliacao import integracao
from conciliacao.configuracao import Ambiente, Cadastro
from conciliacao.modelos import ItemPlano, Plano, Rendimento, Rotina, Tarifa, Transferencia, formatar_brl
from conciliacao.protheus import conciliador, movimento_bancario
from conciliacao.protheus.rest import ClienteRest, ErroRest, SemConfirmacao
from conciliacao.protheus.sessao import ProtheusInacessivel, SessaoProtheus
from conciliacao.protheus.tela import TIMEOUT_PADRAO, ConexaoInterrompida, ErroDeTela, MensagemProtheus
from conciliacao.registro import (CONCLUIDO, ERRO, EXECUTANDO, INCERTO, PODE_EXECUTAR, SALVANDO, Registro)
from conciliacao.relatorio import ResultadoExecucao

log = logging.getLogger(__name__)

ESPERA_RETENTATIVA = 5 * 60  # segundos (spec v1.2: "tentar novamente após 5 minutos")
MAX_SESSOES = 5              # teto de sessões (login) por execução, mesmo com progresso entre as falhas
LOTE_REST = 10               # lançamentos por chamada: se cair no meio, só um lote fica incerto
# Recusa do REST que a tela aceita: em 22/12/2026 o resgate do Santander foi recusado 3 vezes pelo REST com "conta
# bloqueada" e gravado pela tela. SÓ esta: outra recusa (ex.: lançamento já existente) refeita na tela pode duplicar.
RECUSA_REFEITA_NA_TELA = "CCBLOCKED"
FALHAS_TECNICAS = (ErroDeTela, ErroPlaywright, TimeoutError, ConnectionError)

DIVERGENTE = "divergente"
ENSAIADO = "ensaiado"  # só existe dentro da simulação do registro (modo ensaio)
CONCILIADO = "conciliado"


def _funcao(item: ItemPlano) -> Callable:
    if isinstance(item, Transferencia):
        return movimento_bancario.incluir_transferencia
    if isinstance(item, Rendimento):
        return movimento_bancario.incluir_rendimento
    if isinstance(item, Tarifa):
        return movimento_bancario.incluir_tarifa
    raise TypeError(type(item))


class Executor:
    def __init__(self, plano: Plano, cadastro: Cadastro, ambiente: Ambiente, registro: Registro,
                 pasta_saida: Path, rotinas: set[Rotina], ensaio: bool = False, limite: Optional[int] = None,
                 refazer_conciliacao: bool = False, refazer_conciliacao_contas: frozenset[str] = frozenset(),
                 por_rest: bool = False, cliente_rest: Optional[ClienteRest] = None):
        """ensaio: percorre as telas preenchendo e conferindo tudo, mas CANCELA em vez de gravar; o registro
        não é alterado. limite: no máximo N lançamentos (útil para homologar aos poucos).
        por_rest: lança pelo REST do Protheus antes de abrir a tela, que fica só para a conciliação (cliente_rest é
        obrigatório fora do ensaio; o ensaio não chama o REST, só grava em arquivo o que enviaria)."""
        if por_rest and not ensaio and cliente_rest is None:
            raise ValueError("Lançamento por REST sem o cliente do REST")
        self.plano = plano
        self.cadastro = cadastro
        self.ambiente = ambiente
        self.registro = registro
        self.pasta_prints = pasta_saida / ("prints_ensaio" if ensaio else "prints")
        self.rotinas = rotinas
        self.ensaio = ensaio
        self.limite = limite
        self.por_rest = por_rest
        self.cliente_rest = cliente_rest
        self.pasta_saida = pasta_saida
        # Conta já conciliada no controle é pulada; com refazer_conciliacao, concilia de novo o que ainda estiver em
        # "Dados não Encontrados" (15/10/2026: usuário sem acesso a todas as filiais não via parte dos lançamentos)
        self.refazer_conciliacao = refazer_conciliacao
        self.refazer_conciliacao_contas = refazer_conciliacao_contas   # Safra retroativo: só as contas do ATUALIZADO
        self.refazer_na_tela: set[str] = set()   # chaves que o REST recusou por conta bloqueada (não gravou)
        self.resultado = ResultadoExecucao()

    def executar(self) -> ResultadoExecucao:
        if self.ensaio:
            with self.registro.simulacao():
                return self._executar(tentativas=1)
        return self._executar(tentativas=2)

    def _executar(self, tentativas: int) -> ResultadoExecucao:
        interrompidos = self.registro.recuperar_interrompidos()
        if interrompidos:
            log.warning("%d item(ns) de execução anterior interrompida", interrompidos)
        self.registro.registrar_plano(self.plano)

        if self.por_rest:
            self.resultado.canal = f"REST ({self.cliente_rest.servidor})" if self.cliente_rest else "REST"
            # Só abre a tela com o REST terminado: conciliar no meio dos lançamentos compararia saldo incompleto
            if not self._lancar_por_rest() or not (self.refazer_na_tela or Rotina.CONCILIACAO in self.rotinas):
                self._coletar_status()
                return self.resultado

        falhas_seguidas = 0
        for sessao_numero in range(1, MAX_SESSOES + 1):
            feitos_antes = self._progresso()
            try:
                with SessaoProtheus(self.ambiente, self.plano.data_movimento, self.cadastro.constantes["filial"],
                                    self.pasta_prints, cdp_url=self.ambiente.protheus_cdp_url) as sessao:
                    if not self.por_rest or self.refazer_na_tela:   # antes de conciliar: entra no saldo lido
                        self._executar_itens(sessao)
                    self._executar_conciliacoes(sessao)
                self.resultado.erro_geral = None
                break
            except FALHAS_TECNICAS as erro:
                # Protheus inacessível (VPN/servidor) ou conexão caída (ERR0032): a mensagem já diz a causa; a
                # SessaoProtheus fechou navegador e Playwright, então a nova tentativa abre uma sessão limpa
                detalhe = (str(erro) if isinstance(erro, (ProtheusInacessivel, ConexaoInterrompida))
                           else f"{type(erro).__name__}: {erro}")
                progresso = self._progresso() - feitos_antes
                falhas_seguidas = 1 if progresso else falhas_seguidas + 1
                log.error("Falha técnica (tentativa %d, %d item(ns) concluído(s) nela): %s\n%s",
                          sessao_numero, progresso, detalhe, traceback.format_exc())
                self.resultado.erro_geral = f"Falha técnica após {sessao_numero} tentativa(s) — {detalhe}"
                if falhas_seguidas >= tentativas or sessao_numero == MAX_SESSOES:
                    break
                log.info("Nova tentativa em %d minutos", ESPERA_RETENTATIVA // 60)
                time.sleep(ESPERA_RETENTATIVA)

        self._coletar_status()
        return self.resultado

    def _progresso(self) -> int:
        """Itens concluídos (ou ensaiados) e contas conciliadas até agora: mede se a sessão avançou."""
        feitos = (CONCLUIDO, ENSAIADO)
        return (sum(self.registro.status(item.chave) in feitos for item in self.plano.itens())
                + sum(self.registro.status_conciliacao(c) == CONCILIADO for c in self.plano.conciliacoes))

    # ------------------------------------------------------------------
    def _lancar_por_rest(self) -> bool:
        """Envia ao REST, em lotes, o que ainda pode ser lançado. False = falha técnica que interrompe o dia."""
        fila = [i for i in self.plano.itens()
                if i.rotina in self.rotinas and self.registro.status(i.chave) in PODE_EXECUTAR][:self.limite]
        if self.ensaio:
            self._ensaiar_rest(fila)
            return True
        total, falhas, falhas_seguidas = len(fila), 0, 0
        while fila:
            lote = fila[:LOTE_REST]
            for item in lote:
                self.registro.marcar(item.chave, SALVANDO)   # se o robô cair agora, viram incertos, nunca reenviados
            try:
                respostas = self.cliente_rest.incluir(self._pedido_rest(lote))
            except ErroRest as erro:
                incerto = isinstance(erro, SemConfirmacao)
                for item in lote:
                    self.registro.marcar(item.chave, INCERTO if incerto else ERRO, str(erro))
                if incerto:
                    del fila[:LOTE_REST]
                falhas, falhas_seguidas = falhas + 1, falhas_seguidas + 1
                log.error("Falha no envio ao REST (%d de %d enviados): %s", total - len(fila), total, erro)
                self.resultado.erro_geral = f"Falha no envio dos lançamentos ao REST — {erro}"
                if falhas_seguidas >= 2 or falhas >= MAX_SESSOES:
                    return False
                if fila:
                    log.info("Nova tentativa em %d minutos", ESPERA_RETENTATIVA // 60)
                    time.sleep(ESPERA_RETENTATIVA)
                continue
            falhas_seguidas = 0
            for item in lote:
                self._registrar_resposta(item, *respostas.get(item.chave, ("", "")))
            del fila[:LOTE_REST]
            log.info("REST: %d de %d lançamentos enviados", total - len(fila), total)
        self.resultado.erro_geral = None
        return True

    def _pedido_rest(self, itens: list[ItemPlano]) -> dict:
        return integracao.pedido(self.plano.data_movimento,
                                 [integracao.lancamento(i, self.cadastro.constantes) for i in itens])

    def _registrar_resposta(self, item: ItemPlano, status: str, mensagem: str) -> None:
        if status == "sucesso":
            self.registro.marcar(item.chave, CONCLUIDO)
        elif status == "erro":   # o REST garante que não incluiu
            self._falhou(item, f"Protheus recusou: {mensagem}", recusado=True)
            if RECUSA_REFEITA_NA_TELA in mensagem:
                self.refazer_na_tela.add(item.chave)
                log.info("%s %s: será lançado pela tela", item.rotina.value, item.chave)
        else:                    # sem resposta para a chave ou status novo (ex.: "ignorado"): conferir no Protheus
            self._falhou(item, f"REST não confirmou o lançamento (status '{status or 'ausente'}'). {mensagem}".strip())

    def _ensaiar_rest(self, itens: list[ItemPlano]) -> None:
        arquivo = self.pasta_saida / "rest_ensaio.json"
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        arquivo.write_text(json.dumps(self._pedido_rest(itens), ensure_ascii=False, indent=1), encoding="utf-8")
        for item in itens:
            self.registro.marcar(item.chave, ENSAIADO)
        log.info("[ENSAIO] %d lançamento(s) iriam para o REST; nada enviado -> %s", len(itens), arquivo)

    def _executar_itens(self, sessao: SessaoProtheus) -> None:
        feitos = 0
        for item in self.plano.itens():
            if item.rotina not in self.rotinas or (self.por_rest and item.chave not in self.refazer_na_tela):
                continue
            status = self.registro.status(item.chave)
            if status not in PODE_EXECUTAR:
                continue  # concluído ou incerto: nunca refazer
            if self.limite is not None and feitos >= self.limite:
                break
            feitos += 1

            log.info("%s%s %s R$ %s doc %s", "[ENSAIO] " if self.ensaio else "", item.rotina.value,
                     item.contas(), formatar_brl(item.valor), item.documento)
            try:
                self._executar_item(sessao, item)
                if self.por_rest and self.registro.status(item.chave) == CONCLUIDO:
                    self.registro.marcar(item.chave, CONCLUIDO, "REST recusou (conta bloqueada); lançado pela tela.")
            finally:
                sessao.tela.page.set_default_timeout(TIMEOUT_PADRAO)

    def _executar_item(self, sessao: SessaoProtheus, item: ItemPlano) -> None:
        for tentativa in (1, 2):
            self.registro.marcar(item.chave, EXECUTANDO)
            try:
                _funcao(item)(sessao, item, self.cadastro.constantes,
                              antes_de_salvar=lambda: self.registro.marcar(item.chave, SALVANDO),
                              ensaio=self.ensaio)
                self.registro.marcar(item.chave, ENSAIADO if self.ensaio else CONCLUIDO)
                return
            except MensagemProtheus as mensagem:
                # Regra de negócio recusada pelo Protheus (ex.: conta não cadastrada): segue para o próximo item.
                # Formulário ainda aberto com o nosso lançamento = recusado antes de gravar -> erro, não incerto.
                # Antes do gravar (EXECUTANDO) o formulário é nosso mesmo sem histórico: o Help pode vir num campo
                # anterior (ex.: 100DOCEXIS no Número Doc.). Depois do gravar, só se o histórico for o nosso.
                antes_de_gravar = self.registro.status(item.chave) == EXECUTANDO
                recusado = movimento_bancario.descartar_formulario(
                    sessao.tela, None if antes_de_gravar else item.historico)
                self._falhou(item, f"Protheus recusou: {mensagem}", recusado)
                return
            except FALHAS_TECNICAS as erro:
                sessao.tela.print(f"erro_{item.chave}")
                # Conexão com o Protheus caiu (ERR0032): a sessão morreu, nada mais responde (nem o Cancelar).
                # Não insiste nela: marca o item (erro, ou incerto se já clicou em gravar) e o executor abre outra
                if not isinstance(erro, ConexaoInterrompida) and (texto := sessao.tela.conexao_caiu()):
                    erro = ConexaoInterrompida(texto)
                if isinstance(erro, ConexaoInterrompida):
                    self._falhou(item, str(erro))
                    raise erro
                # Falhou ANTES de gravar (preenchimento/conferência): descarta o formulário e refaz o item na hora
                if tentativa == 1 and self.registro.status(item.chave) == EXECUTANDO and self._descartar(sessao):
                    log.warning("Falha antes de gravar (%s: %s); formulário descartado, refazendo o item",
                                type(erro).__name__, erro)
                    continue
                self._falhou(item, f"{type(erro).__name__}: {erro}")
                raise

    @staticmethod
    def _descartar(sessao: SessaoProtheus) -> bool:
        try:
            movimento_bancario.descartar_formulario(sessao.tela)
            return True
        except FALHAS_TECNICAS:
            log.exception("Não consegui descartar o formulário")
            return False

    def _falhou(self, item: ItemPlano, detalhe: str, recusado: bool = False) -> None:
        depois_de_salvar = self.registro.status(item.chave) == SALVANDO and not recusado
        self.registro.marcar(item.chave, INCERTO if depois_de_salvar else ERRO, detalhe)
        log.error("%s %s: %s", item.rotina.value, item.chave, detalhe)

    def _contas_com_problema(self) -> set[str]:
        # No ensaio nada é gravado: lançamento ensaiado conta como concluído só para LER o saldo no Conciliador
        # (o ensaio nunca aplica a conciliação)
        concluidos = (CONCLUIDO, ENSAIADO) if self.ensaio else (CONCLUIDO,)
        problemas = set()
        for item in self.plano.itens():
            if self.registro.status(item.chave) not in concluidos:
                problemas.update(item.contas().split(">"))
        return problemas

    def _executar_conciliacoes(self, sessao: SessaoProtheus) -> None:
        if Rotina.CONCILIACAO not in self.rotinas:
            return
        com_problema = self._contas_com_problema()
        for conciliacao in self.plano.conciliacoes:
            chave = conciliacao.conta.chave
            refazer = self.refazer_conciliacao or chave in self.refazer_conciliacao_contas
            if self.registro.status_conciliacao(conciliacao) == CONCILIADO and not refazer:
                self.resultado.conciliacoes[chave] = (CONCILIADO, "já conciliada em execução anterior")
                continue
            if chave in com_problema:
                self.resultado.conciliacoes[chave] = ("não executada", "há lançamentos da conta não concluídos")
                continue
            try:
                conciliou, saldo_protheus, observacao = conciliador.conciliar(sessao, conciliacao, ensaio=self.ensaio)
            except (MensagemProtheus, conciliador.ContaTrocada) as mensagem:   # só esta conta; segue para a próxima
                self.registro.marcar_conciliacao(conciliacao, ERRO, detalhe=str(mensagem))
                self.resultado.conciliacoes[chave] = (ERRO, str(mensagem))
                continue
            if conciliou:
                self.registro.marcar_conciliacao(conciliacao, CONCILIADO, saldo_protheus, observacao)
                self.resultado.conciliacoes[chave] = (CONCILIADO, observacao)
            elif self.ensaio and saldo_protheus == conciliacao.saldo_extrato:
                self.resultado.conciliacoes[chave] = (
                    "pronta para conciliar", " ".join(filter(None, [
                        f"Saldo Protheus = extrato = R$ {formatar_brl(saldo_protheus)} (ensaio).", observacao])))
            else:
                gap = saldo_protheus - conciliacao.saldo_extrato
                detalhe = (f"Saldo Protheus R$ {formatar_brl(saldo_protheus)} × extrato "
                           f"R$ {formatar_brl(conciliacao.saldo_extrato)} (diferença R$ {formatar_brl(gap)}). "
                           "Investigar no Contas a Receber.")
                self.registro.marcar_conciliacao(conciliacao, DIVERGENTE, saldo_protheus, detalhe)
                self.resultado.conciliacoes[chave] = (DIVERGENTE, detalhe)

    def _coletar_status(self) -> None:
        for linha in self.registro.itens_do_dia(self.plano.data_movimento):
            self.resultado.status_itens[linha["chave"]] = linha["status"]
            if linha["detalhe"]:
                self.resultado.detalhes_itens[linha["chave"]] = linha["detalhe"]
