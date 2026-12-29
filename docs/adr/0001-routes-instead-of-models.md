# 1. Applications ask for a route, not a model

- Status: accepted
- Date: 2026-12-28

## Context

The OpenAI format has a `model` field. If applications put a real model name there, each of them
decides where its data goes and has to change when a model is replaced. The gateway would also have
to guess which other models are acceptable when the first one fails.

## Decision

`model` holds the name of a route. A route is an ordered list of targets, each one a provider and a
model, together with its time limits and whether external providers are allowed. The response
headers say which provider and model answered.

## Alternatives

- **Real model names, with a global list of replacements.** Familiar, but the right replacement
  depends on the task. An evaluation, for example, must never change models.
- **A custom header to control failover.** More flexible per request, but every client would need
  code changes, and a forgotten header would go unnoticed.

## Consequences

- Any OpenAI client can use the gateway by changing its address, key and model name.
- A route with a single target never changes models, which is what evaluations need.
- Permission to send data outside is reviewed in one file, not in every application.
- Adding a model requires a configuration change and a restart.
