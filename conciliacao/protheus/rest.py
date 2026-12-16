"""Cliente do REST do Protheus que inclui os movimentos bancários (fonte AERMVBCO, POST .../movimento-bancario).

O REST não recusa lançamento repetido (homologação, 03/12/2026): reenviar duplica. Por isso quem chama precisa saber
se algo PODE ter sido gravado, e toda falha é de um de dois tipos:
- NaoEnviado: com certeza nada foi gravado (sem conexão, login recusado, endereço errado) -> pode reenviar;
- SemConfirmacao: o pedido saiu e não veio o resultado -> pode ter gravado, nunca reenviar sem conferir.
"""
from __future__ import annotations

import logging
from typing import Optional

import httpx

log = logging.getLogger(__name__)

# Homologação, 15 e 16/12/2026: 15 a 22 s para 2 ou 3 lançamentos. A folga evita desistir de um lote que está gravando
TIMEOUT = httpx.Timeout(connect=30, read=900, write=60, pool=30)
SEM_CONEXAO = (httpx.ConnectError, httpx.ConnectTimeout)
NAO_PROCESSADO = (301, 302, 307, 308, 401, 403, 404, 405)   # recusado antes de chegar ao fonte


class ErroRest(Exception):
    pass


class NaoEnviado(ErroRest):
    """Nada foi gravado."""


class SemConfirmacao(ErroRest):
    """Pode ter sido gravado."""


def mensagem_curta(mensagem: Optional[str]) -> str:
    """Sem o despejo dos campos da SE5 que o Protheus anexa ao erro."""
    return " ".join(str(mensagem or "").split("Tabela SE5")[0].split())


class ClienteRest:
    def __init__(self, url: str, usuario: str, senha: str, transporte: Optional[httpx.BaseTransport] = None):
        faltam = [nome for nome, valor in (("PROTHEUS_REST_URL", url), ("PROTHEUS_REST_USUARIO", usuario),
                                           ("PROTHEUS_REST_SENHA", senha)) if not valor]
        if faltam:
            raise ValueError(f"LANCAMENTOS_POR=rest, mas falta configurar: {', '.join(faltam)}")
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("PROTHEUS_REST_URL precisa ser o endereço completo, começando com http:// ou https://")
        self.url, self._auth, self._transporte = url, (usuario, senha), transporte
        self.servidor = httpx.URL(url).host

    def incluir(self, pedido: dict) -> dict[str, tuple[str, str]]:
        """Envia e devolve, por chave, (status, mensagem) como o REST respondeu."""
        try:
            with httpx.Client(timeout=TIMEOUT, transport=self._transporte) as cliente:
                resposta = cliente.post(self.url, json=pedido, auth=self._auth)
        except SEM_CONEXAO as erro:
            raise NaoEnviado(f"REST do Protheus fora de alcance em {self.servidor} (VPN/servidor?): {erro}") from erro
        except httpx.HTTPError as erro:
            raise SemConfirmacao(f"O REST do Protheus não respondeu ({type(erro).__name__}: {erro})") from erro
        if resposta.status_code in NAO_PROCESSADO:
            motivo = " (usuário ou senha do REST)" if resposta.status_code in (401, 403) else " (PROTHEUS_REST_URL)"
            raise NaoEnviado(f"REST do Protheus recusou a chamada: HTTP {resposta.status_code}{motivo}")
        try:
            itens = resposta.json()["lancamentos"]
            return {i["chave"]: (str(i.get("status") or "").lower(), mensagem_curta(i.get("mensagem"))) for i in itens}
        except (ValueError, KeyError, TypeError, AttributeError) as erro:
            raise SemConfirmacao(f"Resposta inesperada do REST do Protheus: HTTP {resposta.status_code} "
                                 f"{resposta.text[:200]!r}") from erro
