# Etapa 1: base do gateway. Plano de implementação

**Goal:** uma aplicação faz um pedido no formato da OpenAI ao gateway, com sua própria chave, e recebe a resposta de um modelo real ou simulado.

**Architecture:** a API recebe e valida o pedido, o caso de uso escolhe o destino e controla o prazo, e um adaptador HTTP fala com o provedor. O caso de uso não conhece FastAPI nem httpx. O provedor simulado é outro serviço, que falha quando mandamos.

**Tech Stack:** Python 3.12, FastAPI, httpx, Pydantic 2, PyYAML, uvicorn; pytest e ruff; Docker Compose.

**Spec:** [`docs/design.md`](../design.md), seções 5.1, 5.2, 5.3 (prazo), 5.6 a 5.8, 6 e 7.1.

## Global Constraints

- Código, README, mensagens de erro e commits em inglês.
- Python `>=3.12`. Nenhum gasto com IA; os testes automáticos não usam modelo real.
- `llm_gateway.domain` e `llm_gateway.application` só importam a biblioteca padrão e um ao outro.
- Conteúdo de pedidos e respostas e chaves nunca aparecem em logs ou mensagens de erro do gateway.
- Portas publicadas só em `127.0.0.1`: gateway 8200, provedor simulado 8201.
- Nenhum `git push` sem pedido de Davi.

## O que fica para depois

Retry, segundo destino, circuit breaker e cancelamento quando a aplicação desconecta são da etapa 2. `check_answer` e limite de uso são da etapa 3. Nesta etapa, uma rota com mais de um destino ou uma opção ainda inexistente **impede o início**, com mensagem clara. Aceitá-las em silêncio daria uma proteção que não existe.

## Decisões que o design deixava em aberto

1. **O limite de cada tentativa vale para a chamada inteira.** O timeout do httpx recomeça a cada pedaço recebido, e um provedor que responde aos poucos nunca o atingiria. Por isso o prazo é controlado com `asyncio.timeout`.
2. **`external` é obrigatório em cada provedor**, sem valor padrão, para ninguém esquecer de declarar que os dados saem da máquina.
3. **Um 401 do provedor não chega à aplicação como 401**, porque ela pensaria que a chave errada é a dela. Vira 503, e o log mostra o motivo.
4. **A falha simulada depende da semente, do pedido e de quantas vezes ele já chegou**, não da ordem de chegada. Assim, pedidos simultâneos não mudam o resultado, e repetir um pedido pode ter outro desfecho.
5. **"Provedor fora do ar" é simulado parando o serviço**, não por um modo de falha. É a queda real, com conexão recusada.

## Review Focus

1. O provedor envia a resposta aos poucos, sem parar: o prazo ainda vale. (Tarefa 3)
2. O pedido traz campos que o gateway não conhece, como `tools`: chegam iguais ao provedor. (Tarefa 4)
3. O corpo não é um objeto JSON ou contém `NaN`: erro 400, não 500. (Tarefa 4)
4. A variável da chave existe, mas está vazia: o gateway não inicia. (Tarefa 1)
5. O provedor responde 200 com uma página HTML ou um redirecionamento: 503, sem seguir o endereço. (Tarefa 3)

## Ordem

```
1 configuração ───────┐
2 provedor simulado ──┼─ 4 caso de uso e API ─ 5 execução e documentação
3 cliente HTTP ───────┘
```

---

### Task 1: Projeto e configuração

**Files:** Create `pyproject.toml`, `Makefile`, `.gitignore`, `.github/workflows/ci.yml`, `src/llm_gateway/__init__.py`, `src/llm_gateway/domain/__init__.py`, `src/llm_gateway/domain/routes.py`, `src/llm_gateway/config.py`. Test `tests/test_config.py`, `tests/test_boundaries.py`.

**Interfaces, Produces:**

`domain/routes.py`, dataclasses imutáveis:
- `Provider(name: str, base_url: str, api_key: str | None, external: bool)`; a chave não aparece no `repr`
- `Target(provider: Provider, model: str, timeout_seconds: float)`
- `Route(name: str, targets: tuple[Target, ...], deadline_seconds: float)`

`config.py`
- `ConfigError(ValueError)`
- `Settings(routes: Mapping[str, Route], app_keys: Mapping[str, str])`, com `app_keys` de nome da aplicação para chave, fora do `repr`
- `load_settings(path: Path, env: Mapping[str, str]) -> Settings`

**Formato:** o da seção 5.2 do design, mais as aplicações:

```yaml
apps:
  invoice-desk: { api_key_env: GATEWAY_KEY_INVOICE_DESK }
```

**Regras:** `timeout_seconds` é 60 e `deadline_seconds` é 110 quando omitidos; ambos maiores que zero. Campo desconhecido é erro. Toda mensagem de `ConfigError` diz onde está o problema, por exemplo `routes.invoice-extraction.targets[0].provider`, e nunca mostra o valor de uma chave.

- [ ] **Step 1: testes que falham:**

| Teste | Verifica |
|---|---|
| `test_loads_routes_and_keys` | rota, destino, padrões 60 e 110, chaves lidas do ambiente |
| `test_external_provider_needs_permission` | rota sem `allow_external` com provedor externo é recusada; com `true`, aceita |
| `test_external_must_be_declared` | provedor sem `external` é recusado |
| `test_rejects_more_than_one_target` | a mensagem contém `only one target is supported` |
| `test_rejects_unknown_option` | `check_answer` é recusado, com o caminho na mensagem |
| `test_rejects_missing_or_empty_key` | variável ausente e variável vazia, para provedor e aplicação |
| `test_rejects_shared_app_key` | duas aplicações com a mesma chave |
| `test_rejects_unknown_provider`, `test_rejects_empty_routes_or_apps`, `test_rejects_broken_yaml` | `ConfigError` em cada caso |
| `test_secrets_stay_out_of_repr` | nenhuma chave em `repr(settings)` |
| `test_core_does_not_import_frameworks` | verifica com `ast` os imports de `domain` e `application` |

- [ ] **Step 2:** `make install && .venv/bin/pytest -q`. Esperado: falha de importação.
- [ ] **Step 3:** implementar. Pydantic valida o arquivo, com `extra="forbid"`, e o resultado é convertido nas dataclasses.
- [ ] **Step 4:** `make test && make lint`. Esperado: passa.
- [ ] **Step 5:** commit `feat: load and validate gateway configuration`.

### Task 2: Provedor simulado

**Files:** Create `src/fake_provider/__init__.py`, `src/fake_provider/app.py`. Test `tests/fake_provider/test_app.py`.

**Interfaces, Produces:**
- `Mode(StrEnum)`: `ok, server_error, rate_limited, hang, empty, truncated, wrong_schema, not_json, refusal`
- `Behavior(BaseModel)`: `mode: Mode = ok`, `rate: float = 1.0` (de 0 a 1), `seed: int = 0`, `latency_ms: int = 0`, `retry_after: int | None = None`, `content: str = '{"status":"ok"}'`
- `create_app(name: str = "fake") -> FastAPI`, com `POST /v1/chat/completions`, `PUT /control/behavior`, `POST /control/reset`, `GET /control/stats` e `GET /health`

**Regras:**
- `rate` é a fração de pedidos que sofre a falha; os demais recebem `content`. A escolha compara `rate` com um número entre 0 e 1 tirado do SHA-256 de semente, corpo do pedido e número da vez em que ele chegou.
- `server_error` devolve 503. `rate_limited` devolve 429, com `Retry-After` se definido. `hang` espera até a conexão terminar. `truncated` corta `content` ao meio, com `finish_reason: "length"`. `wrong_schema` devolve `{"unexpected":true}`. `not_json` devolve `Sure! Here is the answer.`. `refusal` preenche `message.refusal`, com `content` nulo.
- A resposta traz `model` igual ao pedido e `usage` com números fixos: 10 de entrada e 5 de saída.
- `stats` devolve `{"calls": int, "by_mode": {modo: int}}`. `reset` volta ao comportamento padrão e zera as contagens. O corpo do último pedido fica em `app.state.last_request`, só para testes.

- [ ] **Step 1: testes que falham:** cada modo devolve status e corpo acima; `rate: 0.2` com 1.000 pedidos diferentes falha entre 150 e 250; duas execuções com a mesma semente falham nos mesmos pedidos, mesmo em ordem inversa; o mesmo pedido repetido 50 vezes com `rate: 0.5` tem os dois desfechos; `reset` zera tudo; `rate: 1.5` recebe 422.
- [ ] **Step 2:** `.venv/bin/pytest tests/fake_provider -q`. Esperado: falha de importação.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** rodar de novo. Esperado: passa.
- [ ] **Step 5:** commit `feat: add fake provider that fails on demand`.

### Task 3: Cliente HTTP do provedor

**Files:** Create `src/llm_gateway/domain/results.py`, `src/llm_gateway/application/__init__.py`, `src/llm_gateway/application/ports.py`, `src/llm_gateway/adapters/__init__.py`, `src/llm_gateway/adapters/http_provider.py`. Test `tests/adapters/test_http_provider.py`.

**Consumes:** `Target` (Tarefa 1), `create_app` (Tarefa 2).

**Interfaces, Produces:**

`domain/results.py`
- `Answer(body: dict[str, Any], routed_via: str | None)`
- `Rejection(status: int, body: bytes, content_type: str | None, retry_after: float | None)`
- `FailureReason(StrEnum)`: `connection, timeout, malformed`
- `Failure(reason: FailureReason)`
- `ProviderResult = Answer | Rejection | Failure`

`application/ports.py`
- `ChatProvider(Protocol)`: `async complete(target: Target, payload: dict[str, Any], timeout_seconds: float) -> ProviderResult`

`adapters/http_provider.py`
- `HttpProvider(client: httpx.AsyncClient)`, que implementa `ChatProvider`
- `new_client() -> httpx.AsyncClient`, sem redirecionamentos, sem proxies do ambiente e com o timeout do httpx desligado

**Regras:** envia o `payload` com `model` trocado pelo do destino, sem alterar o original, e a chave do provedor, se houver. A chave da aplicação nunca é enviada. Status 200 com um objeto JSON que tenha `choices[0].message` vira `Answer`; outro 200, inclusive com `NaN`, 2xx ou 3xx vira `Failure(malformed)`; 4xx e 5xx viram `Rejection`. `Retry-After` aceita segundos ou data; valor inválido vira `None`. Se o corpo de uma `Rejection` repete a chave do provedor, ela é trocada por `[redacted]`.

- [ ] **Step 1: testes que falham:**

| Teste | Verifica |
|---|---|
| `test_returns_answer` | corpo intacto e `X-Routed-Via` em `routed_via` |
| `test_sends_target_model_and_key` | modelo e chave do destino; `payload` original igual |
| `test_connection_refused` | porta fechada vira `connection` |
| `test_hanging_provider` | modo `hang` com limite de 0,05 s vira `timeout` |
| `test_slow_drip_still_times_out` | servidor local que envia um byte a cada 0,02 s, com limite de 0,1 s, vira `timeout` em menos de 1 s |
| `test_html_and_redirect_are_malformed` | página HTML com 200, `{"choices":[]}`, corpo com `NaN` e 302; o endereço do redirecionamento não é chamado |
| `test_rejection_keeps_details` | 429 com `Retry-After: 7`; com data; com valor inválido |
| `test_provider_key_is_redacted` | chave ausente do corpo da `Rejection` |

- [ ] **Step 2:** `.venv/bin/pytest tests/adapters -q`. Esperado: falha de importação.
- [ ] **Step 3:** implementar.
- [ ] **Step 4:** rodar de novo. Esperado: passa.
- [ ] **Step 5:** commit `feat: call providers with a hard time limit`.

### Task 4: Caso de uso e API

**Files:** Create `src/llm_gateway/application/answer_chat.py`, `src/llm_gateway/api.py`. Test `tests/application/test_answer_chat.py`, `tests/test_api.py`.

**Consumes:** `Settings`, `Route`, `ChatProvider`, `ProviderResult`.

**Interfaces, Produces:**

`application/answer_chat.py`
- `Outcome(StrEnum)`: `answered, rejected, unavailable, deadline_exceeded`
- `Attempt(target: Target, result: str, duration_ms: float)`, com `result` igual a `answer`, `http_<status>` ou o motivo da falha
- `ChatOutcome(outcome: Outcome, attempts: tuple[Attempt, ...], answer: Answer | None = None, rejection: Rejection | None = None, retry_after: float | None = None)`
- `async answer_chat(payload: dict[str, Any], route: Route, provider: ChatProvider, clock: Callable[[], float] = time.monotonic) -> ChatOutcome`

`api.py`
- `create_app(settings: Settings, provider: ChatProvider) -> FastAPI`

**Do resultado à resposta:**

| Resultado do provedor | `Outcome` | Resposta HTTP |
|---|---|---|
| `Answer` | `answered` | 200 com o corpo original |
| `Rejection` 401, 403, 404, 408, 429 ou 5xx | `unavailable` | 503, com `Retry-After` se o provedor informou |
| Outra `Rejection` 4xx | `rejected` | mesmo status e corpo |
| `Failure` | `unavailable` | 503 |
| `Failure(timeout)` com o prazo da rota esgotado | `deadline_exceeded` | 504 |

**Regras:**
- A tentativa recebe o menor valor entre seu limite e o prazo da rota.
- Ordem das verificações: chave (401), corpo que é objeto JSON sem `NaN` ou infinito (400), `stream` diferente de `true` (400), `model` em texto (400), rota existente (404). Só depois disso o provedor é chamado.
- Erros do gateway seguem o formato da OpenAI: `{"error": {"message": str, "type": str, "code": str}}`. Os códigos são `invalid_api_key`, `invalid_request`, `streaming_not_supported`, `route_not_found`, `providers_unavailable` e `deadline_exceeded`.
- Chaves são comparadas em tempo constante. `/v1/models` exige chave; `/health` não.
- Cabeçalhos: os da seção 5.7 do design. `X-Request-Id` é sempre gerado pelo gateway.
- Um registro JSON por pedido de chat, no logger `llm_gateway.requests`: `request_id`, `app`, `route`, `outcome`, `status`, `attempts` (provedor, modelo, resultado e duração), `duration_ms`, `prompt_tokens` e `completion_tokens`, nulos se o provedor não informar.

- [ ] **Step 1: testes do caso de uso que falham**, com provedor e relógio falsos: uma linha da tabela por teste; destino de 60 s em rota de 10 s recebe 10 s; `timeout` antes do fim do prazo é `unavailable`.
- [ ] **Step 2: testes da API que falham**, com o provedor simulado:

| Teste | Verifica |
|---|---|
| `test_chat_round_trip` | 200, corpo original e cabeçalhos de provedor, modelo e tentativas |
| `test_unknown_fields_reach_the_provider` | `tools`, `response_format` e `temperature` iguais em `last_request` |
| `test_missing_or_wrong_key` | 401, e `calls` do provedor continua 0 |
| `test_bad_bodies` | `[]`, texto que não é JSON, `NaN`, `model` ausente: 400 |
| `test_streaming_is_refused` | `stream: true` recebe 400; `false` funciona |
| `test_unknown_route` | 404, sem chamar o provedor |
| `test_provider_401_becomes_503` | a aplicação não vê o 401 |
| `test_models_lists_routes` | formato `{"object": "list", "data": [...]}`, com chave obrigatória |
| `test_log_has_no_content_or_keys` | textos marcados no pedido, na resposta e nas chaves não aparecem em nenhum log |

- [ ] **Step 3:** `.venv/bin/pytest tests/application tests/test_api.py -q`. Esperado: falha de importação.
- [ ] **Step 4:** implementar.
- [ ] **Step 5:** `make test && make lint`. Esperado: passa.
- [ ] **Step 6:** commit `feat: answer chat requests through a configured route`.

### Task 5: Execução e documentação

**Files:** Create `src/llm_gateway/__main__.py`, `src/fake_provider/__main__.py`, `config/gateway.yaml`, `config/simulated.yaml`, `.env.example`, `.dockerignore`, `Dockerfile`, `docker-compose.yml`, `README.md`, `docs/adr/0001-routes-instead-of-models.md`. Modify `Makefile`. Test `tests/test_main.py`, `tests/test_shipped_configs.py`.

**Interfaces, Produces:**
- `python -m llm_gateway`, com `GATEWAY_CONFIG` (padrão `config/gateway.yaml`), `GATEWAY_HOST` (padrão `127.0.0.1`) e `GATEWAY_PORT` (padrão 8200). Erro de configuração sai com código 2 e uma linha em stderr, sem traceback.
- `python -m fake_provider`, com `FAKE_HOST` (padrão `127.0.0.1`) e `FAKE_PORT` (padrão 8201).
- `make up` sobe gateway e provedor simulado, com `config/simulated.yaml`; `make down` para os dois; `make run` usa Ollama, com `config/gateway.yaml` e as variáveis de `.env`.

**Configurações:** `simulated.yaml` tem a rota `demo`. `gateway.yaml` tem só `invoice-extraction-pinned`, com Ollama e `qwen2.5:7b`; o FreeLLMAPI entra na etapa 2, junto com o failover. A chave usada pelo Compose serve só para a demonstração local e é identificada assim.

- [ ] **Step 1: testes que falham:** as duas configurações carregam; configuração inexistente sai com código 2, sem traceback; o endereço padrão é `127.0.0.1`.
- [ ] **Step 2:** `.venv/bin/pytest tests/test_main.py tests/test_shipped_configs.py -q`. Esperado: falha.
- [ ] **Step 3:** implementar. No contêiner, os serviços escutam em `0.0.0.0`, e o Compose publica só em `127.0.0.1`. O contêiner não roda como root.
- [ ] **Step 4:** `make up` e um pedido com `curl` à rota `demo`. Esperado: 200 com `X-Gateway-Provider`. Parar o provedor simulado e repetir. Esperado: 503.
- [ ] **Step 5:** com `make run`, extrair uma fatura sintética do Invoice Desk, mudando só `LLM_BASE_URL`, `LLM_API_KEY` e `LLM_MODEL`. Nenhum arquivo do Invoice Desk é alterado. Esperado: a extração termina, e o log mostra a rota e os tokens. Se falhar, comparar com a mesma fatura direto no Ollama antes de culpar o gateway.
- [ ] **Step 6:** escrever README e ADR. O README diz o que já funciona, o que ainda não existe (failover incluído) e não promete resultados.
- [ ] **Step 7:** `make test && make lint` e revisão independente de toda a etapa.
- [ ] **Step 8:** commit `feat: run the gateway locally and with Docker Compose`.

## Pronto quando

- `make up` funciona em uma máquina sem modelo de IA, e o `curl` do README responde.
- O Invoice Desk extrai uma fatura pelo gateway só com mudança de configuração.
- Um provedor parado, travado ou lento nunca prende a aplicação além do prazo da rota.
- Uma rota não autorizada a usar provedor externo impede o início.
- O autor consegue explicar, sem consultar o código, por que a aplicação pede uma rota e não um modelo.
