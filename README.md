# LLM Failover Gateway

A small gateway between applications and language models. The goal is to keep applications running
when a model fails, and to prove it with numbers anyone can reproduce for free.

> **Work in progress.** There is no failover yet and there are no results yet. Today the gateway
> sends each request to a single model.

## The problem

A model can fail in two ways. It can be down, slow or out of quota. Or it can answer `200 OK` with
text that is empty, cut short or not the JSON that was requested. Without a gateway, every
application has to handle both.

## Status

| Stage | Result | |
|---|---|---|
| 1 | Single-target gateway, app keys, time limits and a provider that fails on demand | Built |
| 2 | Retry, failover and circuit breaker | Next |
| 3 | Answer checking and usage limits | |
| 4 | Experiment: four policies under six kinds of failure | |

Until stage 2, the gateway refuses to start if a route has more than one target. Accepting it
would suggest a protection that does not exist.

## Try it

You need Docker with Compose, and Make. No model and no API key.

```bash
make up

curl -i http://127.0.0.1:8200/v1/chat/completions \
  -H "Authorization: Bearer local-demo-only" \
  -H "Content-Type: application/json" \
  -d '{"model": "demo", "messages": [{"role": "user", "content": "Hello"}]}'
```

The headers say which provider and model answered. Now make the provider hang and send the same
request. The gateway gives up after 5 seconds with a `503`:

```bash
curl -X PUT http://127.0.0.1:8201/control/behavior \
  -H "Content-Type: application/json" -d '{"mode": "hang"}'
```

Bring the provider back:

```bash
curl -X POST http://127.0.0.1:8201/control/reset
```

`docker compose logs gateway` shows one JSON record per request, without its content.
`make down` stops everything.

## Use it with a local model

You need Python 3.12 and [Ollama](https://ollama.com) with `qwen2.5:7b`.

```bash
cp .env.example .env   # then fill in the key
make run
```

Any client that follows the OpenAI chat format works. Set its base URL to
`http://127.0.0.1:8200/v1`, its key to the one in `.env`, and its model to
`invoice-extraction-pinned`.

## How it behaves

- **Applications ask for a route, not a model.** Routes live in [`config/gateway.yaml`](config/gateway.yaml).
- **Data stays local unless a route allows otherwise.** Every provider must declare whether it is
  external. A route that uses one without `allow_external: true` stops the gateway from starting.
- **Time limits cover the whole call.** A provider that sends one byte at a time cannot get around them.
- **Logs never hold prompts, answers or keys.**

Not supported: streaming, and running several copies of the gateway together.

`make test` and `make lint` run the checks.

## Documentation

- [ADR 1](docs/adr/0001-routes-instead-of-models.md): applications ask for a route, not a model
- [Design](docs/design.md) (in Portuguese)
