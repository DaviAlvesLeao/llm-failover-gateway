# LLM Failover Gateway: design

- **Data:** 2026-12-28
- **Status:** aprovado por Davi em 2026-12-28
- **Marcação:** itens com **[proposta]** são sugestões e podem ser mudados. Os demais já estão decididos.

## 1. Intenção

Terceiro projeto do portfólio de Davi, voltado a vagas de Forward Deployed Engineer (FDE) e AI Engineer, com público internacional. Os anteriores mostram busca com IA e integração em uma operação de negócio. Este mostra **confiabilidade**: manter aplicações de IA funcionando quando os modelos falham, com números que comprovem.

Também serve de estudo. Davi precisa conseguir explicar cada decisão em uma entrevista.

## 2. Problema e usuário

**Usuário:** quem desenvolve ou opera aplicações que dependem de modelos de IA. O primeiro cliente real é o Invoice Exception Desk.

Um modelo pode falhar de duas formas:
- **Falha técnica:** está fora do ar, demora demais ou ficou sem cota.
- **Resposta inválida:** devolve "200 OK", mas o texto está vazio, cortado ou fora do formato JSON pedido. Um failover comum não percebe.

Sem o gateway, cada aplicação precisa resolver isso sozinha. Com ele, a aplicação faz um pedido no formato da OpenAI, e o gateway tenta os modelos configurados até obter uma resposta utilizável ou esgotar o prazo.

## 3. Objetivos e limites

**Objetivos**
1. Continuar respondendo quando o provedor principal falha.
2. Detectar respostas inválidas e tentar outro modelo.
3. Medir o ganho e o custo de cada proteção, em testes que qualquer pessoa possa repetir sem gastar nada.
4. Atender o Invoice Desk só com mudança de configuração: endereço, chave e modelo.

**Fora da versão 1**
- Streaming, cache, painel e várias cópias do gateway rodando juntas.
- Outros formatos de API, embeddings e imagens. **[proposta]**
- Escolha automática por preço ou qualidade; a ordem dos modelos é definida na configuração. **[proposta]**
- Pedidos em paralelo ao mesmo modelo ou a modelos diferentes.

**O que seria fracasso, mesmo funcionando**
- Parecer uma cópia menor de LiteLLM ou FreeLLMAPI, sem evidência própria.
- Publicar só os cenários favoráveis.
- Sugerir que a checagem garante uma resposta correta. Ela confere o formato, não os fatos.
- Enviar dados a um serviço externo sem que isso tenha sido permitido.
- Davi não conseguir explicar o código.

## 4. Abordagens consideradas

| Abordagem | A favor | Contra |
|---|---|---|
| A. Troca só em falhas técnicas | Mais simples | Deixa passar respostas inválidas; parecida com o que já existe |
| **B. A + checagem da resposta (escolhida)** | Resolve um problema real do Invoice Desk; o ganho pode ser medido | Mais regras, e cada nova tentativa soma espera |
| C. Pedidos em paralelo | Reduz as esperas longas | Gasta mais cota e complica o código |

Davi escolheu B. **A checagem pode ser desligada na configuração**, para comparar A e B com o mesmo código.

## 5. Como funciona

```
aplicação → chave e limite → rota → modelo 1 → resposta serve? ── sim → aplicação
                                       ↑              │ não
                                       └── próximo modelo, se houver prazo
```

### 5.1 API **[proposta]**
- `POST /v1/chat/completions`: formato da OpenAI, sem streaming. `stream: true` recebe erro 400 com explicação.
- `GET /v1/models`: lista as rotas disponíveis.
- `GET /health`: indica se o gateway está de pé, sem chamar os modelos.

Campos que o gateway não usa são repassados sem mudança, inclusive ferramentas (`tools`), de que o agente do Invoice Desk vai precisar.

### 5.2 Rotas **[proposta]**
A aplicação não pede um modelo específico: pede uma **rota**, pelo campo `model`. A rota é uma lista ordenada de destinos (provedor + modelo).

```yaml
providers:
  ollama:     { base_url: http://localhost:11434/v1, external: false }
  freellmapi: { base_url: http://localhost:3001/v1, api_key_env: FREELLMAPI_KEY, external: true }

routes:
  invoice-extraction:
    allow_external: true          # só dados sintéticos
    check_answer: true
    deadline_seconds: 110
    targets:
      - { provider: ollama, model: "qwen2.5:7b", timeout_seconds: 60 }
      - { provider: freellmapi, model: "<modelo fixo>", timeout_seconds: 40 }

  invoice-extraction-pinned:      # para avaliações: nunca troca de modelo
    targets:
      - { provider: ollama, model: "qwen2.5:7b", timeout_seconds: 110 }
```

- Uma rota com um só destino nunca troca de modelo. É assim que se desliga o failover em uma avaliação.
- **Dados externos:** o padrão é `allow_external: false`. Se uma rota assim incluir um provedor externo, o gateway não inicia. Sem isso, uma queda do modelo local mandaria os dados para fora sem ninguém perceber.
- Configuração inválida impede o início, com uma mensagem que aponta o erro. Chaves ficam em variáveis de ambiente, nunca no arquivo.
- Rota desconhecida recebe 404.

### 5.3 O que fazer com cada resultado **[proposta]**

| Resultado do modelo | Repete no mesmo? | Troca? | Conta para o circuit breaker? |
|---|---|---|---|
| Falha de conexão ou erro 5xx | Uma vez, após uma espera curta | Sim | Sim |
| Tempo esgotado ou 408 | Não | Sim | Sim |
| 429 (sem cota) | Não | Sim | Abre na hora, pelo tempo de `Retry-After`, se houver |
| 401, 403 ou 404 (chave ou modelo errado) | Não | Sim, com registro de erro | Sim |
| Outros 4xx (pedido recusado) | Não | Depende; ver abaixo | Não |
| 200 que não é uma resposta no formato da OpenAI | Não | Sim | Sim |
| 200 com resposta inválida (5.4) | Não | Sim | Não; zera a contagem |
| 200 com resposta válida | – | – | Não; zera a contagem |

**Circuito e resposta inválida:** o circuito mede se o provedor está de pé, não se a resposta é boa. Uma resposta inválida mostra que ele está de pé e pode ser culpa do pedido.

**Outros 4xx:** se nenhum destino anterior falhou nem foi pulado, o erro volta à aplicação, porque o pedido deve estar errado. Caso contrário, só aquele destino é descartado: o reserva pode apenas não suportar o pedido, e o gateway segue para o próximo ou para a regra 5.6. Assim, uma queda temporária do principal não chega à aplicação como erro definitivo.

**Prazo:** cada tentativa tem seu limite, e o pedido inteiro tem outro. Uma tentativa nunca passa do tempo que resta. O prazo total deve ser menor que o da aplicação; o Invoice Desk espera 120 s, por isso 110 s.

**Aplicação desconectada:** o gateway cancela a tentativa em andamento e não inicia outras.

### 5.4 Resposta inválida **[proposta para as regras]**
1. **Vazia:** sem texto e sem chamada de ferramenta. Uma resposta só com chamada de ferramenta é válida.
2. **Cortada:** `finish_reason` igual a `length`. Exceção: se a aplicação definiu um limite de tokens e não pediu JSON, o corte é esperado e a resposta é aceita.
3. **Fora do formato:** a aplicação pediu JSON e o texto não é JSON, ou pediu um esquema e a resposta não o segue.

Recusas do modelo e bloqueios por filtro de conteúdo são **devolvidos à aplicação sem troca**. O gateway não deve servir para contornar a segurança de um provedor. Isso vale para recusas sinalizadas pela API (campo `refusal` ou motivo `content_filter`) e é verificado antes das três regras. Uma recusa escrita como texto comum não é reconhecida: se a aplicação pediu JSON, conta como fora do formato e causa a troca. O README deve citar esse limite.

O gateway não corrige respostas. Um esquema inválido enviado pela aplicação recebe 400, e referências a esquemas externos não são buscadas.

### 5.5 Circuit breaker **[proposta]**
Um por destino (provedor + modelo), em memória:

```
fechado ── 5 falhas seguidas ──→ aberto ── 30 s ──→ teste ── sucesso ──→ fechado
                                    ↑                 └── falha ──┐
                                    └────────────────────────────┘
```

Aberto, o destino é pulado sem espera. No teste, só um pedido passa por vez; os demais seguem para o próximo destino. Qualquer 200 no formato da OpenAI fecha o circuito, mesmo com resposta inválida. Se esse pedido terminar sem dizer nada sobre a saúde do provedor, por exemplo porque a aplicação desconectou, a vaga de teste é liberada. Os números são configuráveis.

### 5.6 Quando nada funciona **[proposta]**
- **Pelo menos um modelo respondeu, mas de forma inválida:** o gateway devolve a primeira dessas respostas, com `X-Gateway-Answer: invalid`. A aplicação fica como estaria sem o gateway e ainda pode usar suas próprias regras.
- **Nenhuma resposta, nem inválida:** 503, com `Retry-After` quando houver uma previsão. Se o prazo acabou, 504.

O Invoice Desk já trata 5xx como falha temporária e respostas inválidas como tentativa a refazer. Nenhuma mudança é necessária nele.

### 5.7 Transparência **[proposta]**
Toda resposta de chat traz `X-Request-Id` e `X-Gateway-Attempts`. Quando um modelo respondeu, traz também `X-Gateway-Provider` e `X-Gateway-Model`.

O FreeLLMAPI pode trocar de modelo por conta própria. Por isso, o `X-Routed-Via` que ele envia é repassado, e a rota deve pedir um modelo fixo.

Cada pedido gera um registro em JSON: aplicação, rota, tentativas, motivo de cada troca, duração e tokens. **O conteúdo dos pedidos e das respostas nunca é registrado**, nem as chaves.

### 5.8 Acesso e limite de uso **[proposta]**
Cada aplicação tem sua chave e um limite de pedidos por minuto, com uma pequena folga para rajadas (token bucket). Acima do limite, recebe 429 com `Retry-After`, e nenhum modelo é chamado. Chave ausente ou errada recebe 401. Por padrão, o gateway só aceita conexões da própria máquina.

## 6. Arquitetura

```
API (FastAPI) → caso de uso: responder um pedido → cliente HTTP → provedores
                     │
                     └─ regras: classificação, breaker, checagem, limite
```

- **Tecnologia:** Python e FastAPI.
- **Fronteira:** as regras não dependem de FastAPI, HTTP ou configuração em arquivo. O relógio é recebido de fora, para testar esperas sem esperar de verdade. **[proposta]**
- **Estado em memória, um processo só.** Reiniciar zera limites e circuitos. Várias cópias exigiriam estado compartilhado, como Redis; isso fica documentado como limite da versão 1. **[proposta]**

## 7. Provedores simulados e experimento

### 7.1 Provedores simulados
Um serviço à parte, no formato da OpenAI, que falha quando mandamos: cai, trava, devolve 429 ou 5xx, ou responde vazio, cortado ou fora do esquema. A semente é fixa, para as falhas se repetirem.

### 7.2 O que é comparado

| Política | O que faz |
|---|---|
| Direto | Aplicação fala com o modelo principal, sem proteção |
| Retry | Só repete no principal |
| Failover (A) | Retry + troca em falhas técnicas + circuit breaker |
| Failover + checagem (B) | Tudo do A + troca em respostas inválidas |

As quatro recebem a mesma carga e as mesmas falhas programadas. Em "Direto", o gateway fica fora do caminho; nas outras três, é o mesmo código com configurações diferentes. **[proposta]**

### 7.3 Cenários **[proposta]**
1. Tudo saudável: quanto o gateway atrasa um pedido.
2. O principal cai no meio da carga e volta depois.
3. O principal trava, sem recusar a conexão.
4. O principal fica sem cota (429).
5. O principal devolve 20% de respostas inválidas.
6. Os dois modelos caem: mostra o limite da solução.

### 7.4 Métricas **[proposta]**
- **Respostas utilizáveis:** porcentagem de pedidos com resposta válida dentro do prazo. É a métrica principal. Quem confere é o próprio teste, não o gateway.
- **Latência:** p50, p95 e p99, com os pedidos que falharam mostrados à parte.
- **Custo:** chamadas aos modelos por pedido.
- **Recuperação:** tempo até voltar a usar o principal depois que ele retorna.

Os pedidos chegam em ritmo constante, mesmo que os anteriores ainda não tenham terminado; esperar por eles esconderia a lentidão. Cada combinação roda três vezes.

**Metas:** no cenário 2, pelo menos 99% de respostas utilizáveis com B; no cenário 1, até 10 ms a mais no p95. O resultado é publicado **mesmo que as metas não sejam atingidas**.

**Limite do experimento:** os modelos simulados respondem em milissegundos, e os prazos são reduzidos na mesma proporção. Os números mostram o comportamento do gateway, não a velocidade ou a qualidade de modelos reais. O README deve dizer isso.

### 7.5 Demonstração real **[proposta]**
O Invoice Desk extrai faturas sintéticas pelo gateway, com Ollama como principal e FreeLLMAPI como reserva. O Ollama é desligado no meio, e o processamento continua. A demonstração é gravada para o README e não entra nas métricas. O FreeLLMAPI é opcional: quem clonar o repositório reproduz o experimento só com os provedores simulados.

### 7.6 Testes automáticos
Cobrem cada linha da tabela 5.3, as regras de 5.4, as mudanças do circuito com pedidos simultâneos, prazos, desconexão, limite de uso e a proteção de dados externos. Rodam na CI, sem modelo real. O experimento completo roda sob comando.

## 8. Etapas **[proposta]**

| Etapa | Entrega | Conceitos |
|---|---|---|
| 1 | Gateway com um destino, configuração, chaves e provedores simulados | Fronteiras (Arquitetura limpa) |
| 2 | Retry, failover, prazos e circuit breaker | Falhas parciais e tempos de espera (DDIA) |
| 3 | Checagem da resposta e limite de uso | Saída estruturada e gateway de modelos (AI Engineering) |
| 4 | Experimento, demonstração e README em inglês | Medição e trade-offs (Fundamentos da arquitetura) |

As quatro etapas formam a versão 1.

## 9. Idioma e documentação

Código, README e ADRs em inglês. Este design fica em português, para a aprovação. O README abre com o resultado do experimento e compara o projeto, com honestidade, a LiteLLM e FreeLLMAPI: eles são mais completos; este é menor, explicável e medido.

## 10. O que fica com quem constrói

Bibliotecas, estrutura de pastas, nomes internos, tempo de espera do retry, volume e duração da carga, formato dos gráficos e valores dos prazos reduzidos.
