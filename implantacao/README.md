# Implantação no servidor da cliente (Windows, sem Docker)

O robô e a API de leitura rodam direto no Windows Server da cliente: sem Docker (a VM não tem virtualização
aninhada) e sem SFTP/VPN (`FONTE_EXTRATOS=local`). Pastas esperadas:

```
C:\RPA\bot-py-tezdbw00-conciliacao-bancaria      (este repositório, com .venv)
C:\RPA\svc-py-tezdbw00-leitura-extratos          (API de leitura, com venv)
```

Tudo abaixo é feito **logado como o usuário do robô** (`rpa.aeroflex`): as credenciais e as tarefas ficam no perfil dele.

## 0. Contas bancárias (`config/contas.yaml`, fora do git)

As contas reais da cliente não ficam no git: o repositório tem só `config/contas.exemplo.yaml` (números sintéticos).
Cada servidor tem o seu `config/contas.yaml` (nos dois repositórios, com o mesmo conteúdo). Sem ele, o robô e a API
param com "contas.yaml não encontrado" (código de saída 3 no robô).

**Primeiro `git pull` depois dessa mudança:** o commit remove `config/contas.yaml` do git, e o pull **apaga** o arquivo
do servidor. Guarde uma cópia antes e devolva depois, nos dois repositórios:

```
copy C:\RPA\bot-py-tezdbw00-conciliacao-bancaria\config\contas.yaml C:\RPA\contas.yaml.bak
cd C:\RPA\bot-py-tezdbw00-conciliacao-bancaria && git pull
copy C:\RPA\contas.yaml.bak C:\RPA\bot-py-tezdbw00-conciliacao-bancaria\config\contas.yaml
cd C:\RPA\svc-py-tezdbw00-leitura-extratos && git pull
copy C:\RPA\contas.yaml.bak C:\RPA\svc-py-tezdbw00-leitura-extratos\config\contas.yaml
```

Na Caixa vinculada, acrescente `numeros_no_extrato: ["<conta como vem no PDF>"]` (a API usa para achar a agência; o
modelo mostra onde). Depois disso o `.gitignore` protege o arquivo: os próximos pulls não mexem nele. Opcional:
`CONTAS_YAML` (variável de ambiente) aponta o arquivo em outro lugar.

## 1. Credenciais no Gerenciador de Credenciais do Windows

Os valores saem do `.env` e vão para o Gerenciador de Credenciais (credencial genérica `AEROFLEX RPA/<NOME>`).
No robô vai **tudo** (segredos e configurações: URLs, pastas, e-mails, feriados); na API, os segredos e o proxy/modelo de IA.

```
cd C:\RPA\bot-py-tezdbw00-conciliacao-bancaria
.venv\Scripts\python -m conciliacao.credenciais importar-env     # copia do .env para o Gerenciador e apaga do .env
.venv\Scripts\python -m conciliacao.credenciais listar           # onde está cada um (sem mostrar o valor)

cd C:\RPA\svc-py-tezdbw00-leitura-extratos
venv\Scripts\python -m services.credenciais importar-env
venv\Scripts\python -m services.credenciais listar
```

| Projeto | Segredos |
|---|---|
| Robô | segredos: `PROTHEUS_USUARIO`, `PROTHEUS_SENHA`, `SMTP_USUARIO`, `SMTP_SENHA`, `API_EXTRATOS_TOKEN`, `RPA_API_TOKEN`; configurações: todas as demais do `.env.example` (`PASTA_EXTRATOS`, `PROTHEUS_URL`, `FERIADOS`, `EMAIL_*`...) |
| API de leitura | segredos: `TOKEN`, `TOKEN_API_LLM`, `SFTP_USUARIO`, `SFTP_SENHA`; configurações: `LLM_BASE_API_URL`, `LLM_MODEL` |

Trocar um valor: `... -m conciliacao.credenciais definir PROTHEUS_SENHA` (segredo digitado sem eco; configuração,
ex. `definir FERIADOS`, digitada normalmente). Também dá para ver e editar
em Painel de Controle > Gerenciador de Credenciais > Credenciais do Windows > "AEROFLEX RPA/...".

Ordem de leitura no código: variável de ambiente / `.env` (se preenchido) e depois o Gerenciador. Por isso Docker e
desenvolvimento continuam funcionando com o `.env`.

## 2. Tarefas no Agendador de Tarefas

Importe os dois arquivos em **Agendador de Tarefas > Ação > Importar tarefa...** (ou
`schtasks /Create /XML implantacao\tarefa_robo.xml /TN "RPA Conciliacao AEROFLEX - Robo"`):

| Arquivo | Tarefa | Quando | Estado |
|---|---|---|---|
| `tarefa_api_leitura.xml` | API de leitura em `127.0.0.1:5000`, sem janela (`executar_api.py`), log em `logs\api.log` | todo dia 07:50 (se já estiver no ar, não sobe outra); reinicia até 3x se cair | habilitada |
| `tarefa_robo.xml` | `python -m conciliacao executar` (movimento do dia útil anterior) | seg a sex 08:00 e 14:00 (reprocessamento) | **desabilitada** |
| `tarefa_verificacao.xml` | `python -m conciliacao verificar`: alerta por e-mail se o relatório do dia não foi gerado | seg a sex 14:30 e 17:00 (ajustar para depois dos horários do robô) | **desabilitada** |

Na importação, confira na aba Geral o usuário (`rpa.aeroflex`) e "Executar somente quando o usuário estiver conectado".
Os caminhos das ações são `C:\RPA\...`: ajuste na aba Ações se as pastas forem outras.

- Habilitar depois da homologação: botão direito na tarefa do robô > **Habilitar**.
- Testar agora: botão direito > **Executar**.
- Log do robô: `saida\AAAA-MM-DD\execucao.log`; o histórico de cada execução aparece na aba Histórico da tarefa.
- Fim de semana e feriados (`FERIADOS`): o robô termina em seguida, sem processar nada.
- Segunda-feira processa a sexta.
- Às 14:00 o robô roda de novo o mesmo movimento: pega extratos que chegaram depois das 08:00 e o que a equipe
  corrigiu. Não duplica nada (controle de idempotência) e não reconcilia contas já conciliadas. Para mudar o
  horário: propriedades da tarefa > Disparadores.

### Lançamentos pelo REST do Protheus

Com `LANCAMENTOS_POR=rest`, a mesma tarefa do robô faz tudo em sequência: lê os extratos, envia tarifas, rendimentos e
transferências ao REST (lotes de 10), espera as respostas, concilia pela tela e manda o e-mail. Para ligar:

```
.venv\Scripts\python -m conciliacao.credenciais definir PROTHEUS_REST_URL       # endereço completo, até /movimento-bancario
.venv\Scripts\python -m conciliacao.credenciais definir PROTHEUS_REST_USUARIO
.venv\Scripts\python -m conciliacao.credenciais definir PROTHEUS_REST_SENHA
.venv\Scripts\python -m conciliacao.credenciais definir LANCAMENTOS_POR         # rest
```

- **O fonte do Protheus não pode ter agendamento próprio**: ele e o robô lançariam o mesmo dia em dobro.
- O REST não recusa repetido; quem evita a duplicidade é o controle do robô (`saida\controle.sqlite`). Não apague esse
  arquivo, e use outra `PASTA_SAIDA` ao testar na homologação.
- Recusado pelo Protheus: fica `erro` e é reenviado na próxima execução. Sem resposta: fica `incerto`, nunca é
  reenviado, e alguém confere no Protheus. Nos dois casos as contas do lançamento não são conciliadas.
- REST recusou por conta bloqueada (`CCBLOCKED`): o robô lança esse item pela tela, na mesma execução, antes de conciliar
  (o relatório mostra na coluna Obs.). Qualquer outra recusa fica como erro.
- REST fora do ar: tenta de novo em 5 minutos; se falhar outra vez, para antes da conciliação e avisa TI + operação.
- `executar --ensaio` não chama o REST: grava o que enviaria em `saida\<data>\rest_ensaio.json` e só lê os saldos.
- Voltar para as telas: `LANCAMENTOS_POR=robo`. O controle é o mesmo, então nada é lançado de novo.

### Falhas e alertas

| Código de saída (aba Histórico, "Resultado da última execução") | Significado | E-mail |
|---|---|---|
| 0 | Tudo lançado e conciliado | operação (relatório do dia) |
| 1 | Dia com pendências ou conta não conciliada | operação (relatório do dia) |
| 2 | Falha técnica no Protheus (depois da nova tentativa) | TI + operação |
| 3 | O dia não rodou: API de leitura fora, pasta vazia (extratos não salvos ou feriado não cadastrado em `FERIADOS`), `config/*.yaml` inválido, erro inesperado; no `verificar`, relatório do dia ausente | TI + operação |

O `verificar` pega o que nenhum e-mail do robô avisa: tarefa desabilitada ou que não disparou, robô travado. Limites:
com o próprio `.env`/Gerenciador de Credenciais inválido não há SMTP, então nem o robô nem o `verificar` mandam e-mail
(o código 3 fica só no Histórico das tarefas); com o servidor desligado, nenhuma das tarefas roda.

`API_EXTRATOS_URL` do robô: `http://127.0.0.1:5000/extratos` (no Windows, `localhost` resolve primeiro para o
IPv6 `::1`, e a API escuta só no IPv4).

## Sessão do usuário

As tarefas rodam **só com a sessão do `rpa.aeroflex` aberta**: o TOTVS WebAgent e o Chrome precisam dela. Ao sair do
servidor, feche a janela da Área de Trabalho Remota (desconectar), **não faça logoff**. Confira também se o WebAgent
abre junto com o logon do usuário (ícone na bandeja).
