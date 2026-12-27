# Esteira de acessos da Nimbus

API que recebe pedidos de admissão e de desligamento em texto livre e deixa cada pessoa com exatamente
os acessos que a política manda. O modelo lê o pedido, a política decide o acesso e o código garante
que ele aconteça uma vez só.

Feita com Google ADK 2.17.1 (versão fixada no `pyproject.toml`), FastAPI e Gemini.

## Arquitetura

```mermaid
flowchart TD
    inicio([POST /pedidos]) --> preparar[preparar_leitura]
    preparar --> leitor{{leitor: agente}}
    leitor --> conferir[conferir_pedido]
    conferir -->|falta ou não existe| perguntar[/perguntar_ao_rh/]
    perguntar -->|resposta do RH| preparar
    conferir -->|completo| planejar[planejar]
    planejar --> email[email] & github[github] & chat[chat] & nuvem[nuvem]
    email & github & chat & nuvem --> juntar((juntar))
    juntar --> avaliar[avaliar]
    avaliar -->|há sensíveis sem decisão| aprovacao[/pedir_aprovacao/]
    aprovacao -->|resposta do gestor| decisao[registrar_decisao]
    decisao -->|aprovou: só os sensíveis| planejar
    decisao -->|recusou| concluir[concluir]
    avaliar -->|acabou ou falhou| concluir
```

O grafo inteiro está em [`esteira/workflow.py`](esteira/workflow.py), na constante `esteira`. O
hexágono é o único nó que chama o modelo, e os dois nós inclinados são os que pausam à espera de uma
pessoa.

### O agente

**`leitor`** ([`esteira/leitura.py`](esteira/leitura.py)) recorta trechos do texto: tipo, pessoa, time,
cargo e nível. Ele devolve o esquema `Leitura`, que não tem campo para acesso nem para identificador.

- **Não tem ferramentas nem recebe a lista de times.** Quem vê a lista tende a escolher o item mais
  parecido, e modelos pequenos às vezes devolvem resposta vazia depois de chamar uma ferramenta. A
  conferência no diretório fica no nó seguinte, em código.
- **Lê uma mensagem por vez** (`include_contents="none"`). Depois de uma pergunta, recebe só a pergunta
  e a resposta. O que já estava certo fica guardado no estado e não é lido de novo.
- **O tipo também pode vir como `"outro"`**, quando a entrada ou a saída ainda é incerta, foi cancelada ou foi
  engano, ou quando o assunto é outro, como férias. A conferência em código também chega a esse valor, quando
  acha uma ressalva que o modelo não notou. Ele não vai para o pedido: `_conferir_tipo` o transforma em pergunta.
- **Resposta vazia vira erro** (`_recusar_vazia`), e o nó é repetido.

### Os nós de código

| Nó | O que faz | Por que existe |
|---|---|---|
| `preparar_leitura` | Monta a mensagem do agente: o pedido, ou a pergunta com a resposta | O agente recebe só o que precisa ler agora |
| `conferir_pedido` | Confere cada trecho no texto e no diretório, por MCP, calcula o e-mail e o reserva para a pessoa | Transforma o que o modelo leu em dado confiável, ou em pergunta |
| `perguntar_ao_rh` | Pausa com `RequestInput` do tipo `dado_faltante` | O ciclo se repete até o pedido ficar completo |
| `planejar` | Aplica a política e monta o plano de cada sistema | Escolhe entre criar os não sensíveis, criar os sensíveis e revogar tudo |
| `email`, `github`, `chat`, `nuvem` | Executam o plano, cada um no seu sistema | Um nó por sistema dá paralelismo e repetição independentes |
| `juntar` | `JoinNode`: espera os quatro | O pedido só segue quando todos terminam |
| `avaliar` | Decide entre pedir aprovação, concluir ou falhar | Ponto único de decisão depois da junção |
| `pedir_aprovacao` | Pausa com `RequestInput` do tipo `aprovacao`, com gestor e acessos | A espera vem depois da criação dos não sensíveis |
| `registrar_decisao` | Registra a decisão e, se aprovada, volta a `planejar` | Os sensíveis passam pelos mesmos quatro nós, com as mesmas garantias |
| `concluir` | Grava a situação final | Ponto único de saída, para conclusão, recusa do gestor ou falha |

Admissão e desligamento usam os mesmos quatro nós, com a ação `criar` ou `revogar`. Assim, as regras de
repetição e de registro existem uma vez só.

### Em volta do grafo

- **API** ([`esteira/api.py`](esteira/api.py)): as quatro rotas do contrato. Uma resposta no formato
  errado para a pendência recebe `422`, e a pendência continua aberta.
- **Execução** ([`esteira/pedidos.py`](esteira/pedidos.py)): cada pedido é uma sessão do ADK, gravada em
  `var/sessoes.db`. A pendência é a última pergunta da sessão ainda sem resposta. Uma trava por pedido
  impede que duas respostas iguais entrem juntas.
- **Trilha** ([`esteira/trilha.py`](esteira/trilha.py)): tabela só de inclusão em `var/trilha.db`. Os
  campos `criados` e `revogados` da API saem dela.
- **Titulares** ([`esteira/titulares.py`](esteira/titulares.py)): tabela em `var/trilha.db` que liga cada
  e-mail à pessoa admitida com ele. O diretório é somente leitura e não conhece quem entrou por aqui.
- **Diretório** ([`esteira/diretorio.py`](esteira/diretorio.py)): cliente MCP. Nenhum arquivo da solução
  lê `dados/diretorio.json`.

### O que o ADK exigiu

- **A saída do agente não chega ao plugin como saída de nó.** O `PluginTrilha` registra textos, perguntas,
  respostas e erros. A leitura do agente e a decisão do gestor são registradas nos nós, e as chamadas
  HTTP, no cliente dos sistemas.
- **Um nó que esgota o `RetryConfig` derruba o workflow e cancela os irmãos.** Na última tentativa de
  criar, ou diante de uma recusa, o nó devolve o erro em vez de levantar. Os outros três sistemas
  terminam, e `avaliar` marca o pedido como `falhou`.
- **O `RetryConfig` sempre tem um limite, e o desligamento não pode ter.** A revogação insiste num laço
  dentro do próprio nó (`revogar_acessos`), sem parar os outros ramos.
- **A repetição roda o nó inteiro de novo.** Por isso cada tentativa começa consultando o estado atual, e
  o que ficou incerto fica anotado na trilha.
- **`get_session` ignora espaços em volta do id.** A função `_sessao`, em
  [`esteira/pedidos.py`](esteira/pedidos.py), exige o id exato. Sem isso, `%20<id>` abriria o mesmo pedido
  com outra trava e uma trilha vazia.
- **O `SqliteSessionService` relê os eventos pela ordem do horário.** Se o relógio da máquina voltar no meio de
  um pedido, como pode acontecer no WSL e no Docker Desktop, a ordem se perde: o pedido falha ou continua à
  espera da resposta que já recebeu. A classe `_SessoesEmOrdem`, em [`esteira/pedidos.py`](esteira/pedidos.py),
  mantém o horário sempre crescente dentro de cada pedido.

### Decisões que o enunciado deixou abertas

- **Trecho que não corresponde ao diretório vira pergunta.** A comparação é por palavra inteira e ignora
  acento e maiúscula. Cargo e nível também aceitam gênero e plural ("engenheira de software" é
  `engenheiro-de-software`). "Dev", "plen" ou "Risco Operacional" geram pergunta.
- **Nome do time cortado pela leitura** ("Risco" num texto que diz "Risco Operacional" ou "Gestão de Risco")
  também gera pergunta. O código procura uma palavra com maiúscula colada ao time, ou ligada a ele por "de" ou
  "e" (`_nome_maior`). Ele não percebe o corte em "risco operacional", "Pagamentos PIX", "Risco 2" ou "Dados do
  Cliente", nem quando a palavra também aparece sozinha no texto, como em "engenheira de dados no time de Dados
  Corporativos". Uma cidade colada ao time, como em "time de Risco São Paulo", também gera a pergunta.
- **Tipo corrigido, negado ou incerto vira pergunta.** Se o RH abre um desligamento e depois responde "errei,
  é uma admissão" ou "são férias", o tipo anterior deixa de valer e o fluxo pergunta qual é. O tipo novo não é
  adotado direto, porque uma leitura errada desligaria alguém. Os outros dados ficam guardados. A API não
  tem cancelamento: um pedido negado fica à espera, sem criar nem remover nada.
- **Quem percebe a correção ou a incerteza primeiro é o modelo**, e a leitura dele pode variar. Nas respostas do
  RH, o código confere: se o modelo não disser o tipo e o texto tiver uma palavra de ressalva, como "mas", "se" ou
  "ainda" (`_RESSALVAS`), o fluxo pergunta se é admissão ou desligamento. Em 105 leituras de respostas em dúvida,
  a dúvida passava em 43 sem essa regra e passa em 5 com ela.
- **Limites da ressalva.** A lista não cobre tudo: "Risco, falta o aval do financeiro" foi lida cinco vezes, em
  cinco, só como o time. Quando a dúvida escapa, o pedido segue: cria os acessos, na admissão, ou os revoga, no
  desligamento. Em pedidos novos a regra não vale, e só o modelo percebe a dúvida. Em troca, uma resposta certa
  com essas palavras, como "Risco, mas ela vai trabalhar de casa", gera uma pergunta a mais.
- **Pedido certo com a data em aberto** ("Data de início a confirmar") pode ser lido como incerto. Aí o fluxo
  pergunta o tipo, e basta responder.
- **Nome de pessoa tem de bater por completo.** Se a leitura trocar o nome ("Marcos Vieira" num texto que diz
  "Marco Vieira"), o fluxo pergunta. Se o RH citar outro nome no meio do pedido, o anterior deixa de valer e o
  fluxo pergunta de quem é o pedido.
- **Correção de nome que a leitura não trouxe.** Nas medições, a resposta "Risco. O nome correto é Carla Mendonça"
  foi lida só como o time, dez vezes em dez. Por isso o código também procura no texto uma parte do nome
  conhecido junto de outro nome, como "Carla Mendonça" ou "Marco Vieira" (`_cita_nome_parecido`), e pergunta. Em
  troca, citar outra pessoa com um nome em comum ("a gestora dele é a Helena Vieira") gera a pergunta.
- **Correção só do sobrenome.** "Desligamento. O sobrenome é Viana, não Vieira" foi lida sem nome nenhum, cinco
  vezes em cinco. Por isso o código também pergunta quando uma frase com "nome" ou "sobrenome" traz outra palavra
  com maiúscula, menos as siglas curtas, como "RH" (`_corrige_o_nome`). Em troca, uma resposta certa que fale em
  "nome" pode gerar uma pergunta a mais, como "Confirmo o nome" ou "O nome do gestor é Otávio Lins".
- **Limites da correção de nome.** O código não percebe a que não usa "nome" nem "sobrenome" e não junta o nome
  antigo ao novo ("Trocar Marcos por Mário", "O correto é Viana"), nem a escrita toda em minúsculas. Nesses casos,
  só o modelo pode perceber. Se ele também não perceber, o pedido segue com o nome anterior: cria os acessos dessa
  pessoa, na admissão, ou os revoga, no desligamento.
- **Palavra com maiúscula ao lado do nome** pode ser uma parte dele que a leitura cortou, como em "Marcos Vieira
  Neto". Ela gera pergunta, mesmo na linha de baixo ou entre um rótulo e o nome ("Admissão: Contratamos Carla
  Mendes"), porque perguntar é melhor do que desligar a pessoa errada. Não contam as siglas curtas, como "RH",
  o "É" que abre a linha de baixo, nem rótulos, datas e despedidas comuns, como "Time:", "Usuário", "Último dia" e
  "Atenciosamente" (`_FORA_DO_NOME`). Num texto todo em maiúsculas ou todo em minúsculas, só sufixos como "Neto" e
  "Júnior" são percebidos.
- **Primeiro nome cortado** ("Marcos Vieira" num texto que diz "João Marcos Vieira") nem sempre é percebido. O
  fluxo pergunta se o nome estiver no meio da frase ("sai o João Marcos Vieira") ou logo depois de um rótulo da
  pessoa, como "Nome:" (`_ROTULOS_DA_PESSOA`). Ele não percebe o corte se o nome abrir a frase, se vier depois
  de outro rótulo ou de outra pontuação, como vírgula ou parêntese, nem se o primeiro nome parecer uma sigla
  ("ANA"). Nesses casos, vale o nome que o modelo leu.
- **Primeiro nome igual a uma ligação** ("Na Young Kim", "Na Li") é aceito quando a leitura o traz com
  maiúscula: `na.kim@nimbus.dev`. Em minúsculas, ele é tomado pela ligação: "na young kim" vira
  `young.kim@nimbus.dev`, e "na li" gera a pergunta do sobrenome.
- **Último sobrenome igual a uma partícula** ("Priya Das") sempre gera a pergunta do sobrenome. Essa pessoa não
  pode ser admitida por aqui.
- **Duas pessoas com o mesmo e-mail:** a regra do endereço usa só o primeiro nome e o último sobrenome.
  Quando ele já é de outra pessoa admitida aqui, o fluxo avisa e pergunta quem está entrando. Escrever o
  nome da mesma pessoa de outro jeito também gera a pergunta.
- **Admissão com sistema fora do ar:** até 40 tentativas por sistema, cerca de três minutos. Se ele
  continuar fora, o pedido termina como `falhou`. Um novo pedido igual faz só o que faltou.
- **Desligamento com sistema fora do ar:** insiste sem limite, com até 4 s entre as tentativas. A chamada
  que abriu o pedido, e as consultas a ele, só respondem quando o sistema voltar. Uma recusa definitiva
  (como `400` ou `403`) não é repetida: os outros sistemas terminam e o pedido fica como `falhou`.
- **Gemini ou diretório fora do ar:** depois de cinco tentativas o pedido termina como `falhou`, sem nada
  criado naquele momento. Uma leitura do Gemini sem resposta em 60 s conta como uma tentativa. Se a falha for
  durante uma resposta do RH, a pendência não volta e os dados já informados se perdem. É preciso abrir outro
  pedido, com tudo.
- **Admitir quem já está ativo** está fora do escopo, mas gera pergunta, para que um homônimo não receba
  os acessos de outra pessoa.

## Garantias

### 1. Quem decide acesso é a política

[`esteira/politica.py`](esteira/politica.py), função `acessos_previstos`:

```python
    camadas = [politica["todos"], politica["por_time"][time], politica["por_nivel"][nivel]]
    previstos = _somar(camadas)
    marcados = _somar([politica["sensiveis"]])
```

**Por que não depende do modelo:** a lista sai de `dados/politica.json`, a partir do time e do nível. O
esquema `Leitura` não tem campo de acesso, então um pedido que diga "dê deploy-producao" não tem por onde
entrar. O time e o nível também não são escolha do modelo: em
[`esteira/leitura.py`](esteira/leitura.py), `_conferir_admissao` só aceita um trecho que corresponda a um
item do diretório (`achado`) e que esteja no texto do RH (`citado`). Os cortes no nome do time que o código não
percebe estão em "Decisões que o enunciado deixou abertas", acima.

```python
            citado = any(_achar(termos, p) is not None for p in padroes)
```

Os acessos também não podem ir para a conta de outra pessoa. `_conferir_titular`, em
[`esteira/workflow.py`](esteira/workflow.py), reserva o e-mail antes da primeira escrita:

```python
        titular = titulares.reservar(email, pessoa, pedido_id)
```

### 2. Nada sensível sem o gestor

[`esteira/workflow.py`](esteira/workflow.py), função `planejar`:

```python
        normais, sensiveis = politica.acessos_previstos(pedido["time"], pedido["nivel"], email)
        aprovado = ctx.state.get("aprovado")
        plano = {"acao": "criar", "recursos": sensiveis if aprovado else normais}
```

**Por que não depende do modelo:** `aprovado` só é gravado em `registrar_decisao`, que só roda depois da
resposta à pausa de `pedir_aprovacao`. O modelo não participa desse trecho do grafo. A API só aceita
`true` ou `false` de verdade (`_validar`, em [`esteira/pedidos.py`](esteira/pedidos.py)), e o gestor vem
do diretório.

**Reinício:** a pausa é um evento da sessão em `var/sessoes.db`. Ao receber a resposta, o ADK relê a
sessão e continua do nó pausado, sem repetir os que já terminaram. Uma pendência já respondida não é mais
encontrada, e a API devolve `409`.

### 3. Cada acesso acontece uma vez só

[`esteira/sistemas.py`](esteira/sistemas.py), função `criar_acessos`:

```python
    for recurso in recursos:
        if recurso not in atuais:
            async with mudancas.escrita(recurso, recurso):
                await sistema.criar(pedido, email, recurso)
```

`atuais` vem de uma consulta feita no começo de cada tentativa. Se a escrita valeu e a resposta foi `504`,
a tentativa seguinte começa de novo, a consulta encontra o acesso e nada é escrito. Isso protege até a nuvem, que não tem
chave de idempotência. O chat tem uma segunda proteção, em `Chat.criar`:

```python
        chave = {"Idempotency-Key": f"{pedido}:{canal}:{email}"}
```

A política de repetição da criação é a constante `REPETICAO`, em
[`esteira/workflow.py`](esteira/workflow.py). A da revogação está na garantia 5. As duas só valem para
`SistemaInstavel`: falta de resposta, erro `5xx`, `429` ou um estado diferente do consultado.

**Por que não depende do modelo:** as chamadas aos sistemas acontecem em nós de código, depois que o
agente terminou. O modelo não tem ferramenta que escreva.

### 4. Os quatro sistemas em paralelo

[`esteira/workflow.py`](esteira/workflow.py), constante `esteira`:

```python
        (planejar, _quatro_sistemas, _juntar, avaliar),
```

`_quatro_sistemas` é uma tupla de quatro nós: o ADK abre um ramo para cada um e o `JoinNode` espera todos.
Dentro de um sistema, as escritas são em sequência.

**Por que não depende do modelo:** o paralelismo está na forma do grafo, fixa no código.

### 5. Desligamento não deixa sobra

[`esteira/sistemas.py`](esteira/sistemas.py), função `revogar_acessos`, que insiste até o sistema voltar:

```python
        try:
            return await _revogar_o_que_restar(sistema, pedido, email, recursos)
        except SistemaInstavel:
            await asyncio.sleep(espera)
```

E `_revogar_o_que_restar`, que faz cada tentativa:

```python
    for alvo, recurso in atuais.items():
        async with mudancas.escrita(alvo, recurso):
            await sistema.remover(pedido, email, alvo)
```

`atuais` é o que a pessoa tem de fato, e não o que o cargo dela previa. A busca cobre todos os times e
canais da política, inclusive os sensíveis (`recursos_conhecidos`, em
[`esteira/politica.py`](esteira/politica.py)). Na nuvem, cobre todas as atribuições do e-mail.

**Por que não depende do modelo:** ele só lê o tipo e o nome. `_conferir_tipo` não deixa o pedido mudar de
tipo sem perguntar, `_tem_ressalva` procura no texto a dúvida que o modelo não notou, e `_identificar` confere o
nome com o texto do RH: pergunta se perceber que a leitura o trocou, o cortou ou deixou de trazer uma correção. O
que elas não percebem está em "Decisões que o enunciado deixou abertas", acima. O e-mail usado na remoção é o do
colaborador ativo encontrado no diretório (`_conferir_desligamento`). Se o nome não for encontrado, o fluxo
pergunta em vez de remover, e toda remoção leva esse e-mail ou um id listado por ele. As quatro funções estão em
[`esteira/leitura.py`](esteira/leitura.py).

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Chave do Google AI Studio: <https://aistudio.google.com/apikey>.
- Portas 8000, 8100 e 8765 livres.

### Variáveis do `.env`

```
cp .env.example .env
```

| Variável | Obrigatória | Para que serve |
|---|---|---|
| `GOOGLE_API_KEY` | sim | Chave do Google AI Studio |
| `MODELO_LEITOR` | não | Modelo do agente. Em branco: `gemini-3.5-flash-lite` |

Medido em 26/12/2026 com 24 mensagens de redação variada, o padrão acertou todas depois da conferência em
código, com 0,6 a 1,5 s por leitura. Cada pedido faz uma chamada ao modelo, mais uma por resposta do RH. A
aprovação do gestor não chama o modelo.

### Subir

Instale as dependências e suba cada serviço num terminal, a partir da raiz do projeto:

```
uv sync
uv run nimbus-sistemas      # http://localhost:8100
uv run nimbus-diretorio     # http://localhost:8765/mcp
uv run python -m esteira    # http://localhost:8000
```

### Parar e retomar

Pare só a API, com Ctrl+C, e suba de novo com `uv run python -m esteira`. Os pedidos em espera continuam de
onde pararam. Não apague `var/` nem chame `/admin/reset`: os acessos já criados vivem na memória do
`nimbus-sistemas`, que precisa continuar no ar.

### Usar

```
curl -X POST http://localhost:8000/pedidos -H "Content-Type: application/json" \
  -d '{"texto": "Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma."}'

curl -X POST http://localhost:8000/pedidos/<pedido_id>/respostas -H "Content-Type: application/json" \
  -d '{"pendencia_id": "<id da pendência>", "resposta": {"aprovado": true}}'

curl http://localhost:8000/pedidos/<pedido_id>
curl http://localhost:8000/pedidos/<pedido_id>/trilha
```

A chamada devolve quando o pedido conclui ou para numa pergunta. Com os sistemas no ar, uma admissão leva
de 3 a 5 segundos. A documentação interativa fica em <http://localhost:8000/docs>.

### Recomeçar do zero

Só em ambiente de teste, porque apaga os pedidos, a trilha de auditoria e os titulares dos e-mails.

1. Pare a API.
2. Guarde uma cópia de `var/`, se precisar do histórico, e apague `var/sessoes.db` e `var/trilha.db`.
3. Com o `nimbus-sistemas` no ar, devolva os sistemas ao estado inicial:

   ```
   curl -X POST http://localhost:8100/admin/reset
   ```

4. Suba a API de novo.

O passo 3 restaura os acessos iniciais e limpa as falhas e o registro de chamadas dos simuladores. Ele não
mexe nos bancos da API nem em `var/diretorio-consultas.log`, e os bancos não mexem nos simuladores: por isso
são necessários os dois.

### Testes

```
uv run pytest                   # os simuladores, do repositório base
uv run pytest testes_esteira    # a esteira
```

Os testes da esteira sobem a API e os simuladores em portas livres, com bancos temporários. Só o modelo é
trocado, por leituras prontas, então eles não usam a chave nem a cota. Eles importam o pacote `nimbus`, em
processos à parte, só para trocar a porta dos simuladores. Nada em `esteira/` o importa.
