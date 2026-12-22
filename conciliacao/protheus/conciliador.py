"""Rotina 5: Novo Conciliador Backoffice (CTBA940, PO-UI), configuração 0024 - Conciliação Bancária Manual.

Calibrado em 02/10/2026 na homologação. A tela roda num iframe próprio (URL com "ctba940"):
  menu lateral "Conciliador" -> combo "Selecione uma configuração de conciliação" -> 0024
  -> "Ver Filtros" (painel lateral: Data Dispon. de/até, Banco/Agencia/Conta Banco igual a) -> Aplicar
  -> botões Exportar Dados / Saldos bancários / Sair da Conciliação (+ Aplicar Conciliação quando há match)
  -> abas "Dados da Conciliação" / "Dados não Encontrados" (grid FK5 com checkbox, botão "Ações").
"Saldos bancários" abre um modal com "Saldo atual (Bancário)" e "Saldo atual (Conciliado)".
"Sair da Conciliação" pede confirmação ("Deseja mesmo sair desta conciliação?" -> Ok) e volta ao combo.
"""
from __future__ import annotations

import logging
import re
import time
from decimal import Decimal
from typing import Optional

from playwright.sync_api import Frame

from conciliacao.modelos import Conciliacao, dinheiro, formatar_brl
from conciliacao.protheus import seletores as s
from conciliacao.protheus.sessao import SessaoProtheus
from conciliacao.protheus.tela import ErroDeTela, MensagemProtheus, Tela

log = logging.getLogger(__name__)

TENTATIVAS_FILTRO = 3   # vezes que a conta é filtrada de novo quando o Conciliador abre os saldos de outra


class ContaTrocada(ErroDeTela):
    """O Conciliador insistiu em mostrar os saldos de outra conta. Nada foi conciliado; só esta conta fica de fora."""


RE_VALOR = re.compile(r"-?\d{1,3}(?:\.\d{3})*,\d{2}")


def _valor_brl(texto: str) -> Optional[Decimal]:
    match = RE_VALOR.search(texto)
    return dinheiro(match.group().replace(".", "").replace(",", ".")) if match else None


def saldos_do_modal(texto: str) -> dict[str, Optional[Decimal]]:
    """Valores do modal "Saldos bancários" (texto já com espaços normalizados), por rótulo."""
    rotulos = (s.CONC_SALDO_ANTERIOR_BANCARIO, s.CONC_SALDO_ANTERIOR_CONCILIADO, s.CONC_SALDO_ATUAL,
               s.CONC_SALDO_CONCILIADO)
    return {r: _valor_brl(texto.split(r, 1)[1]) if r in texto else None for r in rotulos}


def conferir_conciliado(antes: dict[str, Optional[Decimal]], depois: dict[str, Optional[Decimal]],
                        soma_marcada: Decimal) -> Optional[str]:
    """Depois de aplicar: o Protheus registrou exatamente as linhas marcadas? None = sim; senão, o motivo.

    Conciliado depois = conciliado antes + soma das linhas marcadas. Não se compara com o extrato: em produção
    (15/10/2026) o conciliado acumulado carrega movimentos antigos nunca conciliados nesta rotina (ABC C/C:
    143.524,99 - 30.427,85 = 113.097,14, com extrato de 510,24)."""
    antes_valor, depois_valor = antes.get(s.CONC_SALDO_CONCILIADO), depois.get(s.CONC_SALDO_CONCILIADO)
    if antes_valor is None or depois_valor is None:
        return f"não consegui ler o '{s.CONC_SALDO_CONCILIADO}' no modal de saldos"
    if depois_valor != antes_valor + soma_marcada:
        return (f"'{s.CONC_SALDO_CONCILIADO}' foi de {antes_valor} para {depois_valor}, mas as linhas marcadas somam "
                f"{soma_marcada} (esperado {antes_valor + soma_marcada})")
    return None


def observacao_lista_do_dia(quantidade: Optional[int], dia, soma: Decimal, anterior: Decimal,
                            atual: Decimal) -> Optional[str]:
    """Observação para o relatório (não impede a conciliação, regra da cliente de 15/10/2026: saldo do Protheus = extrato
    -> concilia) quando os lançamentos listados no Conciliador não somam a variação do saldo da conta no dia."""
    variacao = atual - anterior
    if soma == variacao:
        return None
    qtde = f"{quantidade} " if quantidade else ""
    return (f"Conciliados os {qtde}lançamentos de {dia:%d/%m/%Y} (soma R$ {formatar_brl(soma)}). Observação: o saldo "
            f"da conta variou R$ {formatar_brl(variacao)} no dia (de R$ {formatar_brl(anterior)} para "
            f"R$ {formatar_brl(atual)}); R$ {formatar_brl(variacao - soma)} em lançamentos não apareceram na lista do "
            "dia (data de disponibilidade diferente ou já conciliados).")


def _frame(tela: Tela, timeout: int = 60) -> Frame:
    """O Conciliador (PO-UI) roda num iframe cuja URL contém "ctba940"."""
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        for frame in tela.page.frames:
            if s.CONC_FRAME_URL in frame.url:
                return frame
        tela.page.wait_for_timeout(1000)
    raise ErroDeTela("Iframe do Conciliador (ctba940) não apareceu")



def _esperar(tela: Tela, locator, descricao: str, timeout: int = 60):
    # O PO-UI mantém cópias escondidas de modais/botões: procurar o VISÍVEL entre todos os encontrados
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        if _carregando(tela):
            tela.page.wait_for_timeout(500)
            continue
        try:
            for i in range(locator.count()):
                if locator.nth(i).is_visible():
                    return locator.nth(i)
        except Exception:
            pass
        tela.page.wait_for_timeout(500)
    caminho = tela.diagnostico(f"conciliador_sem_{descricao}")
    raise ErroDeTela(f"Conciliador: '{descricao}' não apareceu. Diagnóstico: {caminho}")


def _carregando(tela: Tela) -> bool:
    """O PO-UI cobre a tela com um overlay "aria-busy" enquanto carrega; cliques nesse período falham."""
    for frame in tela.page.frames:
        if s.CONC_FRAME_URL not in frame.url:
            continue
        try:
            overlay = frame.locator(s.CONC_CARREGANDO)
            if any(overlay.nth(i).is_visible() for i in range(overlay.count())):
                return True
        except Exception:
            return True  # frame recarregando
    return False


def _aguardar_ocioso(tela: Tela, timeout: int = 180) -> None:
    limite = time.monotonic() + timeout
    while _carregando(tela):
        if time.monotonic() > limite:
            raise ErroDeTela(f"Conciliador continua carregando depois de {timeout}s")
        tela.page.wait_for_timeout(500)


def _modal(f: Frame, texto: str):
    """Conteúdo VISÍVEL do modal PO-UI que contém o texto (o host <po-modal> tem tamanho zero e há
    cópias escondidas; o que aparece é o div.po-modal-content)."""
    textos = f.get_by_text(texto, exact=False)
    for i in range(textos.count()):
        if textos.nth(i).is_visible():
            return textos.nth(i).locator("xpath=ancestor::div[contains(@class,'po-modal-content')][1]")
    return None


def _esperar_modal(tela: Tela, f: Frame, texto: str, timeout: int = 30):
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        _aguardar_ocioso(tela)
        if (modal := _modal(f, texto)) is not None:
            return modal
        tela.page.wait_for_timeout(500)
    caminho = tela.diagnostico(f"conciliador_sem_modal_{texto[:20]}")
    raise ErroDeTela(f"Conciliador: modal '{texto}' não apareceu. Diagnóstico: {caminho}")


def _fechar_modais(tela: Tela, f: Frame) -> None:
    """Fecha modais que tenham ficado abertos (execução anterior interrompida)."""
    if (modal := _modal(f, s.CONC_SAIR_PERGUNTA)) is not None:
        modal.get_by_role("button", name=s.CONC_OK).first.click()  # sair da conciliação não aplicada
        tela.page.wait_for_timeout(2000)
    if (modal := _modal(f, s.CONC_SALDO_ATUAL)) is not None:
        modal.get_by_role("button", name=s.CONC_FECHAR, exact=True).first.click()
        tela.page.wait_for_timeout(1000)


def _preparar(tela: Tela, f: Frame, conciliacao: Conciliacao, redigitar: bool = False) -> None:
    """Sai de uma conciliação aberta (se houver), escolhe a 0024, filtra conta/data e aplica.
    redigitar=True: digita todos os filtros de novo, mesmo os que já mostram o valor certo."""
    tela.page.wait_for_timeout(1000)
    _aguardar_ocioso(tela)
    _fechar_modais(tela, f)
    _aguardar_ocioso(tela)
    sair = f.get_by_role("button", name=s.CONC_SAIR)
    if any(sair.nth(i).is_visible() for i in range(sair.count())):
        _esperar(tela, sair, "sair_da_conciliacao").click()
        _esperar_modal(tela, f, s.CONC_SAIR_PERGUNTA).get_by_role("button", name=s.CONC_OK).first.click()
        tela.page.wait_for_timeout(2000)

    combo = f.get_by_placeholder(s.CONC_CONFIGURACAO)
    if not (combo.count() and combo.first.is_visible()):
        f.locator("po-menu-item", has_text=s.CONC_MENU_CONCILIADOR).first.click()
    combo = _esperar(tela, combo, "combo_configuracao")
    if s.CONC_CONFIGURACAO_0024 not in combo.input_value():
        combo.click()
        _esperar(tela, f.get_by_text(s.CONC_CONFIGURACAO_0024, exact=True), "opcao_0024").click()

    banco = f.get_by_label(s.CONC_FILTRO_BANCO, exact=True)
    if not any(banco.nth(i).is_visible() for i in range(banco.count())):  # painel já aberto: clicar fecharia
        _esperar(tela, f.get_by_role("button", name=s.CONC_VER_FILTROS), "ver_filtros").click()
    _aguardar_ocioso(tela)
    data = conciliacao.data.strftime("%d/%m/%Y")
    conta = conciliacao.conta
    filtros = ((s.CONC_FILTRO_DATA_DE, data), (s.CONC_FILTRO_DATA_ATE, data),
               (s.CONC_FILTRO_BANCO, conta.banco), (s.CONC_FILTRO_AGENCIA, conta.agencia),
               (s.CONC_FILTRO_CONTA, conta.numero))
    _preencher_filtros(tela, f, filtros, redigitar=redigitar)
    _esperar(tela, f.get_by_role("button", name=s.CONC_APLICAR_FILTRO), "aplicar_filtro").click()
    _esperar(tela, f.get_by_role("button", name=s.CONC_SALDOS), "saldos_bancarios")
    tela.page.wait_for_timeout(2000)
    tela.print(f"conciliador_{conta.chave}_filtrado")


def _preencher_filtros(tela: Tela, f: Frame, filtros, tentativas: int = 3, redigitar: bool = False) -> None:
    """Preenche os filtros e CONFERE TODOS de novo logo antes do Aplicar. Ao abrir, o painel recarrega
    sozinho os filtros da última vez, com atraso: em 05/10/2026 o Banco mostrou "237" logo após digitar e
    depois voltou para "001" (conta anterior) — o saldo lido seria de outra conta."""
    for tentativa in range(1, tentativas + 1):
        for rotulo, valor in filtros:
            campo = _esperar(tela, f.get_by_label(rotulo, exact=True), f"filtro_{rotulo}")
            if campo.input_value().strip() == valor and not (redigitar and tentativa == 1):
                continue
            campo.click()
            campo.fill("")
            campo.type(valor, delay=30)
            campo.press("Tab")
            tela.page.wait_for_timeout(300)
        tela.page.wait_for_timeout(1500)  # tempo para o recarregamento atrasado aparecer, se vier
        _aguardar_ocioso(tela)
        errados = [(rotulo, valor, lido) for rotulo, valor in filtros
                   if (lido := _esperar(tela, f.get_by_label(rotulo, exact=True), f"filtro_{rotulo}")
                       .input_value().strip()) != valor]
        if not errados:
            return
        log.info("Filtros do Conciliador mudaram depois de preenchidos (tentativa %d): %s", tentativa, errados)
    caminho = tela.diagnostico("conciliador_filtros_divergentes")
    raise ErroDeTela(f"Conciliador: filtros não ficaram como esperado: {errados}. Diagnóstico: {caminho}")


def ler_saldos(tela: Tela, f: Frame, conciliacao: Conciliacao) -> dict[str, Optional[Decimal]]:
    """Os quatro saldos do modal "Saldos bancários", conferindo que é a conta pedida."""
    _esperar(tela, f.get_by_role("button", name=s.CONC_SALDOS), "botao_saldos").click()
    modal = _esperar_modal(tela, f, s.CONC_SALDO_ATUAL)
    texto = " ".join(modal.inner_text().split())
    conta_tela = re.search(r"Conta:\s*([\d\s-]+?)\s+Quantidade", texto)
    esperado = f"{conciliacao.conta.banco} - {conciliacao.conta.agencia} - {conciliacao.conta.numero}"
    if not conta_tela or conta_tela.group(1).strip() != esperado:
        raise ContaTrocada(f"Saldos bancários de outra conta: tela {conta_tela and conta_tela.group(1)!r}, esperado {esperado!r}")
    saldos = saldos_do_modal(texto)
    if saldos[s.CONC_SALDO_ATUAL] is None:
        raise ErroDeTela(f"Não consegui ler o '{s.CONC_SALDO_ATUAL}' em: {texto[:300]}")
    tela.print(f"conciliador_{conciliacao.conta.chave}_saldos")
    modal.get_by_role("button", name=s.CONC_FECHAR, exact=True).first.click()
    return saldos


def _filtrar_e_ler_saldos(tela: Tela, f: Frame, conciliacao: Conciliacao) -> dict[str, Optional[Decimal]]:
    """Filtra a conta e lê os saldos, refazendo o filtro se o Conciliador abrir outra conta.

    Produção, 22/12/2026: os filtros mostravam 341/4685/06896, mas os saldos vieram de 707/4685/06896 (banco da conta
    anterior), e o dia parou com 7 contas sem verificar. É intermitente (a mesma sequência leu certo minutos depois)."""
    for tentativa in range(1, TENTATIVAS_FILTRO + 1):
        _preparar(tela, f, conciliacao, redigitar=tentativa > 1)
        try:
            return ler_saldos(tela, f, conciliacao)
        except ContaTrocada as erro:
            log.warning("%s (tentativa %d de %d)", erro, tentativa, TENTATIVAS_FILTRO)
            tela.print(f"conciliador_{conciliacao.conta.chave}_conta_trocada")
            if tentativa == TENTATIVAS_FILTRO:
                _fechar_modais(tela, f)   # a próxima conta começa com a tela livre
                raise
    raise AssertionError("inalcançável")


def conciliar(sessao: SessaoProtheus, conciliacao: Conciliacao,
              ensaio: bool = False) -> tuple[bool, Decimal, Optional[str]]:
    """Lê o Saldo atual (Bancário) da conta no Conciliador e só concilia se for EXATAMENTE igual ao do extrato
    (regra confirmada pela cliente em 15/10/2026). Os lançamentos do dia que não fecham com a variação do saldo
    não impedem: viram observação no relatório.
    Retorna (conciliou, saldo_protheus, observação). ensaio=True: só lê e compara, nunca concilia.
    """
    tela = sessao.abrir_rotina(s.ROTINA_CONCILIADOR)
    f = _frame(tela)
    saldos = _filtrar_e_ler_saldos(tela, f, conciliacao)
    saldo_protheus = saldos[s.CONC_SALDO_ATUAL]
    log.info("Conta %s: saldo Protheus %s x extrato %s", conciliacao.conta, saldo_protheus, conciliacao.saldo_extrato)
    if saldo_protheus != conciliacao.saldo_extrato:
        return False, saldo_protheus, None
    tem_linhas, soma, observacao = _movimentos_a_conciliar(tela, f, conciliacao, saldos)
    if ensaio:
        return False, saldo_protheus, observacao
    _aplicar_conciliacao(tela, f, conciliacao, tem_linhas, soma, saldos)
    return True, saldo_protheus, observacao


# Textos visíveis do rodapé da grade: "311 Registro(s) Selecionado(s)", "Total Movimentos 197.889,30" (selecionados),
# "Total Movimentos-Geral 197.889,30" (todas as linhas do filtro)
_JS_RODAPE = r"""() => [...document.querySelectorAll('*')].filter(e => e.checkVisibility() && e.children.length === 0
    && /Total Movimentos|Registro\(s\) Selecionado/.test(e.textContent)).map(e => (e.parentElement || e).innerText.replace(/\s+/g, ' '))"""
RE_SELECIONADOS = re.compile(r"(\d+)\s+Registro\(s\) Selecionado")


def rodape_da_grade(textos: list[str]) -> dict[str, Optional[Decimal | int]]:
    """Rodapé da grade -> {"selecionados": 311, "total": 197889.30 (selecionados), "geral": 197889.30 (filtro)}."""
    resultado: dict[str, Optional[Decimal | int]] = {"selecionados": None, "total": None, "geral": None}
    for texto in textos:
        if (m := RE_SELECIONADOS.search(texto)) and resultado["selecionados"] is None:
            resultado["selecionados"] = int(m.group(1))
        if s.CONC_TOTAL_GERAL in texto and resultado["geral"] is None:
            resultado["geral"] = _valor_brl(texto.split(s.CONC_TOTAL_GERAL, 1)[1])
        for trecho in re.findall(r"Total Movimentos(?!-Geral)\s*(-?[\d.]+,\d{2})", texto):
            if resultado["total"] is None:
                resultado["total"] = _valor_brl(trecho)
    return resultado


def _rodape(f: Frame) -> dict:
    return rodape_da_grade(f.evaluate(_JS_RODAPE))


def _linhas_visiveis(f: Frame) -> list:
    # Há outras tabelas escondidas na página: considerar só as linhas VISÍVEIS com caixa de seleção
    linhas = f.locator("tbody tr").filter(has=f.locator(s.CONC_CHECKBOX_LINHA))
    return [linhas.nth(i) for i in range(linhas.count()) if linhas.nth(i).is_visible()]


def _movimentos_a_conciliar(tela: Tela, f: Frame, conciliacao: Conciliacao,
                            saldos: dict) -> tuple[bool, Decimal, Optional[str]]:
    """Aba "Dados não Encontrados". A grade é virtual (cdk-virtual-scroll, produção 15/10/2026): só ~28 linhas existem
    no HTML por vez e são recicladas ao rolar (Itaú C/C de 14/10 tinha 311). Por isso nada de linha a linha: as linhas
    visíveis servem de amostra (conta e dia) e o total vem do rodapé ("Total Movimentos-Geral" = todas as do filtro).
    Devolve (tem linhas, total do filtro, observação se o total não for a variação do saldo do dia)."""
    chave = conciliacao.conta.chave
    _esperar(tela, f.get_by_text(s.CONC_ABA_NAO_ENCONTRADOS, exact=True), "aba_nao_encontrados").click()
    tela.page.wait_for_timeout(1500)
    _aguardar_ocioso(tela)
    visiveis = _linhas_visiveis(f)
    if not visiveis:
        return False, Decimal("0"), None
    for linha in visiveis:  # amostra: as linhas são desta conta e deste dia (o filtro garante o resto)
        texto = linha.inner_text()
        if conciliacao.conta.numero not in texto or conciliacao.data.strftime("%d/%m/%Y") not in texto:
            raise ErroDeTela(f"Linha de outra conta/data em 'Dados não Encontrados' ({chave}): {texto[:150]}")
    geral = _rodape(f)["geral"]
    if geral is None:
        raise ErroDeTela(f"Não consegui ler o '{s.CONC_TOTAL_GERAL}' do rodapé da grade ({chave})")
    anterior = saldos[s.CONC_SALDO_ANTERIOR_BANCARIO]
    observacao = None
    if anterior is not None:
        observacao = observacao_lista_do_dia(None, conciliacao.data, geral, anterior, saldos[s.CONC_SALDO_ATUAL])
    if observacao:
        log.info("Conta %s: %s", conciliacao.conta, observacao)
    return True, geral, observacao


# Rola a área virtual da grade até o fim; devolve a altura total (cresce enquanto o PO-UI busca mais linhas)
_JS_ROLAR_ATE_O_FIM = r"""() => {
  const areas = [...document.querySelectorAll('cdk-virtual-scroll-viewport')].filter(e => e.checkVisibility());
  if (!areas.length) return -1;
  const area = areas[0];
  area.scrollTop = area.scrollHeight;
  area.dispatchEvent(new Event('scroll'));
  return area.scrollHeight;
}"""


def _carregar_grade_inteira(tela: Tela, f: Frame, estabilidade: int = 3, maximo: int = 300) -> None:
    """A grade busca os dados em lotes conforme é rolada (produção, 15/10/2026: sem rolar, o "marcar todos" pegou 30
    de 311). Rola até o fim e repete até a altura parar de crescer; o rodapé confere depois."""
    anterior, sem_mudar = None, 0
    for _ in range(maximo):
        altura = f.evaluate(_JS_ROLAR_ATE_O_FIM)
        sem_mudar = sem_mudar + 1 if altura == anterior else 0
        if altura == -1 or sem_mudar >= estabilidade:
            break
        anterior = altura
        tela.page.wait_for_timeout(800)
        _aguardar_ocioso(tela)


def _marcar_todos(tela: Tela, f: Frame, conciliacao: Conciliacao, geral: Decimal) -> int:
    """Marca TODAS as linhas pelo checkbox do cabeçalho e confere no rodapé que o total selecionado é o do filtro.
    Não fechou -> desmarca e MensagemProtheus (nada foi conciliado)."""
    chave = conciliacao.conta.chave
    _carregar_grade_inteira(tela, f)
    cabecalho = f.locator("thead po-checkbox [role=checkbox]")   # o do cabeçalho não tem o name das linhas
    caixa = _esperar(tela, cabecalho, "marcar_todos")
    if caixa.get_attribute("aria-checked") != "true":
        caixa.click()
    limite = time.monotonic() + 30
    while (rodape := _rodape(f))["total"] != geral and time.monotonic() < limite:
        tela.page.wait_for_timeout(500)
    tela.print(f"conciliador_{chave}_selecionados")
    if not rodape["selecionados"] or rodape["total"] != geral:
        if caixa.get_attribute("aria-checked") == "true":
            caixa.click()
        raise MensagemProtheus(
            f"Ao marcar todos os lançamentos de {conciliacao.data:%d/%m/%Y}, o total selecionado "
            f"({rodape['selecionados']} registros, R$ {formatar_brl(rodape['total']) if rodape['total'] is not None else '?'}) "
            f"não ficou igual ao total do filtro (R$ {formatar_brl(geral)}). Nada foi conciliado; conciliar manualmente.")
    return rodape["selecionados"]


def _toast(tela: Tela, f: Frame, texto: str, timeout: int = 120) -> None:
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        mensagens = f.locator(s.CONC_TOAST).evaluate_all(
            "es => es.filter(e => e.checkVisibility()).map(e => e.innerText.replace(/\\s+/g, ' '))")
        if any(texto in m for m in mensagens):
            return
        # Recusa do Conciliador (ex.: "Conciliação não realizada, não existem informações para gravação", produção
        # 15/10/2026): é resposta do Protheus, não falha de tela -> relatório, sem nova tentativa
        if erros := [m for m in mensagens if any(p in m.lower() for p in ("erro", "falha", "não realizada"))]:
            raise MensagemProtheus(f"Conciliador: {erros[0][:300]}")
        tela.page.wait_for_timeout(500)
    caminho = tela.diagnostico(f"conciliador_sem_toast_{texto[:15]}")
    raise ErroDeTela(f"Conciliador: mensagem '{texto}' não apareceu. Diagnóstico: {caminho}")


def _aplicar_conciliacao(tela: Tela, f: Frame, conciliacao: Conciliacao, tem_linhas: bool, soma: Decimal,
                         saldos_antes: dict) -> None:
    """Calibrado em 02/10/2026 (caução Santander 38111376, homologação):

        aba "Dados não Encontrados" -> marcar todos (checkbox do cabeçalho) -> Ações > Conciliar
        -> toast "Conciliar - Execução realizada com sucesso!" (cria o match, ainda reversível)
        -> "Aplicar Conciliação" -> "Deseja mesmo aplicar todos os dados da Conciliação?" Ok
        -> toast "Conciliação realizada com sucesso" (efetiva: status N -> S)
        -> confere "Saldo atual (Conciliado)" = antes + soma das linhas marcadas -> Sair da Conciliação.
    O filtro (conta + data) garante que só os movimentos desta conta/dia estão na tela.
    """
    chave = conciliacao.conta.chave
    if tem_linhas:
        selecionados = _marcar_todos(tela, f, conciliacao, soma)
        log.info("Conta %s: %d lançamentos marcados (R$ %s)", conciliacao.conta, selecionados, formatar_brl(soma))
        _esperar(tela, f.locator("po-dropdown").filter(has_text=s.CONC_ACOES), "acoes").click()
        _esperar(tela, f.get_by_text(s.CONC_CONCILIAR, exact=True), "acao_conciliar").click()
        _toast(tela, f, s.CONC_MATCH_SUCESSO)
        _aguardar_ocioso(tela)

    # "Aplicar Conciliação" só aparece na aba "Dados da Conciliação" (onde ficam os matches)
    _esperar(tela, f.get_by_text(s.CONC_ABA_CONCILIACAO, exact=True), "aba_conciliacao").click()
    tela.page.wait_for_timeout(1500)
    _aguardar_ocioso(tela)
    aplicar = f.get_by_role("button", name=s.CONC_APLICAR)
    # Em produção o botão "Aplicar Conciliação" fica visível mesmo sem nada a aplicar (15/10/2026: o clique deu
    # "Conciliação não realizada, não existem informações para gravação"). Match pendente = linha com "Cancelar Match".
    matches = f.get_by_text(s.CONC_CANCELAR_MATCH, exact=True)
    tem_match = any(matches.nth(i).is_visible() for i in range(matches.count()))
    if not tem_linhas and not tem_match:
        # Saldo = extrato e nada a marcar nem a aplicar: os lançamentos do dia já estão conciliados
        tela.print(f"conciliador_{chave}_ja_conciliada")
        log.info("Conta %s: nada a conciliar em %s (lançamentos já conciliados)", conciliacao.conta, conciliacao.data)
        return
    _esperar(tela, aplicar, "aplicar_conciliacao").click()
    _esperar_modal(tela, f, s.CONC_APLICAR_PERGUNTA).get_by_role("button", name=s.CONC_OK).first.click()
    _toast(tela, f, s.CONC_SUCESSO)
    _aguardar_ocioso(tela)
    tela.print(f"conciliador_{chave}_aplicado")

    depois = _ler_saldos_do_modal(tela, f, f"conciliador_{chave}_saldos_depois")
    _esperar(tela, f.get_by_role("button", name=s.CONC_SAIR), "sair").click()
    _esperar_modal(tela, f, s.CONC_SAIR_PERGUNTA).get_by_role("button", name=s.CONC_OK).first.click()
    _aguardar_ocioso(tela)
    # A conciliação JÁ foi aplicada: problema aqui não é falha técnica (repetir não adianta); vai para o relatório.
    # Com match pendente de execução anterior (sem linhas novas), a soma das linhas não é conhecida: não confere.
    if tem_linhas and (motivo := conferir_conciliado(saldos_antes, depois, soma)):
        raise MensagemProtheus(f"Conciliação aplicada, mas a conferência não fechou: {motivo}")


def _ler_saldos_do_modal(tela: Tela, f: Frame, print_nome: str) -> dict[str, Optional[Decimal]]:
    _esperar(tela, f.get_by_role("button", name=s.CONC_SALDOS), "botao_saldos").click()
    modal = _esperar_modal(tela, f, s.CONC_SALDO_ATUAL)
    saldos = saldos_do_modal(" ".join(modal.inner_text().split()))
    tela.print(print_nome)
    modal.get_by_role("button", name=s.CONC_FECHAR, exact=True).first.click()
    return saldos
