"""Envia UM e-mail de teste com a configuração do robô (.env / Gerenciador de Credenciais). Uso manual, fora do pytest:

    .venv\\Scripts\\python scripts\\testar_smtp.py            # para EMAIL_DESTINO_OPERACAO
    .venv\\Scripts\\python scripts\\testar_smtp.py --ti       # para EMAIL_DESTINO_TI

Usa o mesmo envio do robô (conciliacao.notificacao.enviar). Código de saída: 0 enviado, 1 falhou ou não configurado.
"""
from __future__ import annotations

import logging
import sys

from conciliacao import notificacao
from conciliacao.configuracao import carregar_ambiente


class _Falhas(logging.Handler):
    """notificacao.enviar nunca levanta exceção (não derruba o robô): a falha só vai para o log."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.mensagens: list[str] = []

    def emit(self, registro):
        self.mensagens.append(registro.getMessage())


def main(argumentos: list[str]) -> int:
    ambiente = carregar_ambiente()
    destinos = ambiente.email_ti if "--ti" in argumentos else ambiente.email_operacao
    falhas = _Falhas()
    logging.getLogger(notificacao.__name__).addHandler(falhas)
    notificacao.enviar(ambiente, destinos, "Teste do robô", "Se você recebeu isto, o envio funciona.")
    if falhas.mensagens:
        print("\n".join(falhas.mensagens), file=sys.stderr)
        return 1
    print(f"Enviado com sucesso para {', '.join(destinos)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
